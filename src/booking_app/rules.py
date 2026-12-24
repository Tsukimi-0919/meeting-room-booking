"""予約の決まりの判定（設計書 7章・8章・12章）。

ここには DB を使わない判定だけを置く。現在時刻も自分では読まず、呼ぶ側から受け取る。
予約を作る・変える・取り消すときの決まりがある。重なる決まりは、同じ関数で調べる。

時刻はタイムゾーン付きの datetime。日付と30分単位は、日本時間に直してから判定する。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from enum import StrEnum

from booking_app.clock import JST
from booking_app.errors import (
    BlankTitleError,
    BookingCancelledError,
    BookingEndedError,
    BookingInProgressError,
    CrossesDayError,
    EndInPastError,
    EndNotAfterStartError,
    NotHalfHourUnitError,
    StartInPastError,
)

# 予約の1枠の長さ（8章）。画面の枠や選択肢も、この値から作る
SLOT = timedelta(minutes=30)


@dataclass(frozen=True)
class BookingContent:
    """予約のうち、変更できる項目。変更前と変更後を比べるために使う。"""

    room_id: int
    start_at: datetime
    end_at: datetime
    title: str


class BookingState(StrEnum):
    """今の時刻から見た、予約の状態。DB には「予約中」と「取り消し済み」しか残さない（7章）。"""

    UPCOMING = "upcoming"  # 開始前
    IN_PROGRESS = "in_progress"  # 会議中
    ENDED = "ended"  # 終わった
    CANCELLED = "cancelled"  # 取り消し済み


def booking_state(
    *, now: datetime, cancelled: bool, start_at: datetime, end_at: datetime
) -> BookingState:
    """開始時刻ちょうどからを「会議中」、終了時刻ちょうどからを「終わった」とする（7章）。"""
    if cancelled:
        return BookingState.CANCELLED
    if end_at <= now:
        return BookingState.ENDED
    if start_at <= now:
        return BookingState.IN_PROGRESS
    return BookingState.UPCOMING


def check_new_booking(*, now: datetime, start_at: datetime, end_at: datetime, title: str) -> None:
    """予約を作るときの決まりを調べ、破っていれば、その理由のエラーを出す。

    複数の決まりを破っているときは、先に調べたもののエラーだけを出す。
    """
    _check_title(title)
    _check_times(start_at, end_at)
    _check_start_slot_not_over(now, start_at)


def check_change(
    *, now: datetime, cancelled: bool, before: BookingContent, after: BookingContent
) -> None:
    """予約を変えるときの決まりを調べ、破っていれば、その理由のエラーを出す。

    before と同じ値の項目は「変えていない」とみなし、その項目の決まりは調べない。
    ただし、取り消し済みの予約と終わった予約は、すべて同じ値でも断る。
    """
    state = booking_state(
        now=now, cancelled=cancelled, start_at=before.start_at, end_at=before.end_at
    )
    _check_not_cancelled_or_ended(state)

    start_changed = after.start_at != before.start_at
    end_changed = after.end_at != before.end_at

    if state is BookingState.IN_PROGRESS:
        if start_changed:
            raise BookingInProgressError("会議中の予約は、開始時刻を変更できません")
        if after.room_id != before.room_id:
            raise BookingInProgressError("会議中の予約は、会議室を変更できません")
    if after.title != before.title:
        _check_title(after.title)
    if start_changed or end_changed:
        _check_times(after.start_at, after.end_at)
    if start_changed:
        _check_start_slot_not_over(now, after.start_at)
    if end_changed:
        _check_end_not_past(now, after.end_at)


def check_cancel(*, now: datetime, cancelled: bool, start_at: datetime, end_at: datetime) -> None:
    """予約を取り消すときの決まりを調べ、破っていれば、その理由のエラーを出す。"""
    state = booking_state(now=now, cancelled=cancelled, start_at=start_at, end_at=end_at)
    _check_not_cancelled_or_ended(state)
    if state is BookingState.IN_PROGRESS:
        raise BookingInProgressError("会議中の予約は、取り消せません")


def _check_not_cancelled_or_ended(state: BookingState) -> None:
    if state is BookingState.CANCELLED:
        raise BookingCancelledError("この予約は、取り消し済みです")
    if state is BookingState.ENDED:
        raise BookingEndedError("この予約は、もう終わっています")


def _check_times(start_at: datetime, end_at: datetime) -> None:
    """開始と終了の組み合わせの決まり（8章・12章）。現在時刻には関係しない。"""
    _check_half_hour_unit(start_at, end_at)
    _check_end_after_start(start_at, end_at)
    _check_same_day(start_at, end_at)


def _check_title(title: str) -> None:
    # strip() は、半角の空白のほか、全角の空白・タブ・改行も取り除く（12章）
    if not title.strip():
        raise BlankTitleError("件名を入力してください")


def _check_half_hour_unit(start_at: datetime, end_at: datetime) -> None:
    for value in (start_at, end_at):
        local = value.astimezone(JST)
        day_start = datetime.combine(local.date(), time(0), tzinfo=JST)
        if (local - day_start) % SLOT != timedelta(0):
            raise NotHalfHourUnitError("開始と終了は、30分単位で指定してください")


def _check_end_after_start(start_at: datetime, end_at: datetime) -> None:
    if end_at <= start_at:
        raise EndNotAfterStartError("終了は、開始より後にしてください")


def _check_same_day(start_at: datetime, end_at: datetime) -> None:
    """終了が、開始日の 24:00（翌日の 0:00）までなら同じ日とみなす（12章）。

    終了が開始より後であることを、先に確かめておくこと。
    """
    start_day = start_at.astimezone(JST).date()
    end_of_day = datetime.combine(start_day, time(0, 0), tzinfo=JST) + timedelta(days=1)
    if end_at > end_of_day:
        raise CrossesDayError("日をまたぐ予約はできません")


def _check_start_slot_not_over(now: datetime, start_at: datetime) -> None:
    # 今やっている枠は、途中からでも予約できる。枠の終わりちょうどからは「もう終わった」とする（7章）
    if start_at + SLOT <= now:
        raise StartInPastError("開始時刻の枠がもう終わっているため、予約できません")


def _check_end_not_past(now: datetime, end_at: datetime) -> None:
    # 今と同じ時刻への短縮はできる（7章）
    if end_at < now:
        raise EndInPastError("終了を、今より前の時刻には変更できません")
