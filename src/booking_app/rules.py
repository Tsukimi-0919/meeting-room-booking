"""予約の決まりの判定（設計書 7章・8章・12章）。

ここには DB を使わない判定だけを置く。現在時刻も自分では読まず、呼ぶ側から受け取る。
今あるのは、予約を作るときの決まりだけ。

時刻はタイムゾーン付きの datetime。日付と30分単位は、日本時間に直してから判定する。
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

from booking_app.clock import JST
from booking_app.errors import (
    BlankTitleError,
    CrossesDayError,
    EndNotAfterStartError,
    NotHalfHourUnitError,
    StartInPastError,
)


def check_new_booking(*, now: datetime, start_at: datetime, end_at: datetime, title: str) -> None:
    """予約を作るときの決まりを調べ、破っていれば、その理由のエラーを出す。

    複数の決まりを破っているときは、先に調べたもののエラーだけを出す。
    """
    _check_title(title)
    _check_half_hour_unit(start_at, end_at)
    _check_end_after_start(start_at, end_at)
    _check_same_day(start_at, end_at)
    _check_start_not_past(now, start_at)


def _check_title(title: str) -> None:
    # strip() は、半角の空白のほか、全角の空白・タブ・改行も取り除く（12章）
    if not title.strip():
        raise BlankTitleError("件名を入力してください")


def _check_half_hour_unit(start_at: datetime, end_at: datetime) -> None:
    for value in (start_at, end_at):
        local = value.astimezone(JST)
        if local.minute % 30 != 0 or local.second != 0 or local.microsecond != 0:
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


def _check_start_not_past(now: datetime, start_at: datetime) -> None:
    # 開始時刻ちょうどなら予約できる（7章）
    if start_at < now:
        raise StartInPastError("開始時刻を過ぎているため、予約できません")
