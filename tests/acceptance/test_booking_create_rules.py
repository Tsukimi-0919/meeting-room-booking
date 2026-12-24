"""9.2 受入条件：予約を作るときの決まり（設計書 docs/design.md）

対象：9.2 の #4, #9, #10, #15, #20, #22, #23（#22 は作成だけ）と、8章「最短は30分」、12章「日は日本時間で数える」。
入口：予約の処理（service.book）を直接呼ぶ。
時計：ふだんは試験日の前日 9:00。#4 と #20 と #23 だけ、試験日の 10:00 以降に進める。
「断る」：その理由のエラーが出て、予約が1件も増えていないこと。
各テストの入力は、破る決まりを1つだけにする（どの決まりを先に調べても、結果が変わらないように）。
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from booking_app import service
from booking_app.clock import JST
from booking_app.errors import (
    BlankTitleError,
    BookingError,
    CrossesDayError,
    EndNotAfterStartError,
    NotHalfHourUnitError,
    StartInPastError,
)

TITLE = "企画打ち合わせ（架空）"

# 同じ時刻を、日本時間で渡しても UTC で渡しても、結果は同じはず
both_timezones = pytest.mark.parametrize(
    "tz", [pytest.param(JST, id="日本時間で渡す"), pytest.param(timezone.utc, id="UTCで渡す")]
)


def book_as_b(env, start_at: datetime, end_at: datetime, title: str = TITLE) -> int:
    """利用者B として、会議室A を予約する。"""
    return service.book(
        env.conn,
        env.clock,
        actor_id=env.user_b,
        room_id=env.room_a,
        start_at=start_at,
        end_at=end_at,
        title=title,
    )


def count_bookings(env) -> int:
    """部屋や状態に関係なく、すべての予約を数える。"""
    return env.conn.execute("SELECT count(*) FROM bookings").fetchone()[0]


def assert_accepted(env, start_at: datetime, end_at: datetime) -> None:
    new_id = book_as_b(env, start_at, end_at)

    assert count_bookings(env) == 1
    assert env.get_booking(new_id) == {
        "id": new_id,
        "room_id": env.room_a,
        "user_id": env.user_b,
        "title": TITLE,
        "start_at": start_at,
        "end_at": end_at,
        "status": "active",
    }


def assert_rejected(
    env,
    error: type[BookingError],
    start_at: datetime,
    end_at: datetime,
    title: str = TITLE,
) -> None:
    before = count_bookings(env)
    with pytest.raises(error):
        book_as_b(env, start_at, end_at, title)
    assert count_bookings(env) == before


# ---------------------------------------------------------------- 開始時刻と現在時刻（#4, #20, #23）


@pytest.mark.parametrize(
    "now",
    [
        pytest.param((10, 30), id="枠の終わりちょうど"),
        pytest.param((10, 31), id="枠の終わりの1分後"),
        pytest.param((11, 30), id="予約の終了も過ぎた後"),
    ],
)
def test_9_2_04_もう終わった枠からの予約は断る(env, now):
    """9.2 #4：10:30 ちょうどに、10:00 開始の予約を作る → 断る（10:00〜10:30 の枠は、もう終わった）。
    10:30 より後も同じ"""
    env.clock.set(env.at(*now))

    assert_rejected(env, StartInPastError, env.at(10, 0), env.at(11, 0))


@pytest.mark.parametrize(
    "now",
    [
        pytest.param((10, 1, 0), id="開始の1分後"),
        pytest.param((10, 29, 0), id="枠の終わりの1分前"),
        pytest.param((10, 29, 59), id="枠の終わりの1秒前"),
    ],
)
def test_9_2_23_今やっている枠は途中からでも予約できる(env, now):
    """9.2 #23：10:01 と 10:29 に、10:00 開始の予約を作る → 通す（10:00〜10:30 の枠は、まだ終わっていない）"""
    env.clock.set(env.at(*now[:2]).replace(second=now[2]))

    assert_accepted(env, env.at(10, 0), env.at(11, 0))


def test_9_2_20_開始時刻ちょうどなら予約できる(env):
    """9.2 #20：10:00 ちょうどに、10:00 開始の予約を作る → 通す"""
    env.clock.set(env.at(10, 0))

    assert_accepted(env, env.at(10, 0), env.at(11, 0))


# ---------------------------------------------------------------- 30分単位・最短30分（#9）


@pytest.mark.parametrize(
    ("start", "end"),
    [
        pytest.param((10, 15, 0), (11, 0, 0), id="開始だけ"),
        pytest.param((10, 0, 0), (11, 15, 0), id="終了だけ"),
        pytest.param((10, 15, 0), (11, 15, 0), id="両方（長さは60分）"),
        pytest.param((10, 0, 1), (11, 0, 0), id="開始の秒だけ"),
        pytest.param((10, 0, 0), (11, 0, 1), id="終了の秒だけ"),
    ],
)
def test_9_2_09_30分単位でない予約は断る(env, start, end):
    """9.2 #9：10:15 開始など、30分単位でない予約を作る → 断る"""
    start_at = env.at(*start[:2]).replace(second=start[2])
    end_at = env.at(*end[:2]).replace(second=end[2])

    assert_rejected(env, NotHalfHourUnitError, start_at, end_at)


@pytest.mark.parametrize(
    "end",
    [
        pytest.param((10, 0), id="開始と同じ"),
        pytest.param((9, 30), id="開始より前"),
    ],
)
def test_9_2_09_関連_終了が開始以前の予約は断る(env, end):
    """9.2 #9 に関連（8章「最短は30分」）：終了が開始と同じ、または開始より前の予約を作る → 断る"""
    assert_rejected(env, EndNotAfterStartError, env.at(10, 0), env.at(*end))


# ---------------------------------------------------------------- 日をまたぐ・日本時間（#10, #15, 12章）


@both_timezones
def test_9_2_10_日をまたぐ予約は断る(env, tz):
    """9.2 #10：日をまたぐ予約を作る → 断る（23:30〜翌 0:30。UTC では同じ日の中）"""
    assert_rejected(
        env,
        CrossesDayError,
        env.at(23, 30).astimezone(tz),
        env.at(0, 30, day_offset=1).astimezone(tz),
    )


@both_timezones
def test_9_2_10_翌々日の0時に終わる予約は断る(env, tz):
    """9.2 #10：日をまたぐ予約を作る → 断る（23:30〜翌々日 0:00）
    「終了が 0:00 なら同じ日」とだけ判定する間違いを見つける。同じ日として扱うのは、開始日の 24:00 だけ"""
    assert_rejected(
        env,
        CrossesDayError,
        env.at(23, 30).astimezone(tz),
        env.at(0, 0, day_offset=2).astimezone(tz),
    )


@both_timezones
def test_9_2_15_24時終了の予約はできる(env, tz):
    """9.2 #15：23:30〜24:00 の予約を作る → 通す（24:00 は、翌日の 0:00 として渡す）"""
    assert_accepted(
        env,
        env.at(23, 30).astimezone(tz),
        env.at(0, 0, day_offset=1).astimezone(tz),
    )


@both_timezones
def test_12章_UTCで日をまたいでも日本時間で同じ日なら予約できる(env, tz):
    """12章「日は日本時間で数える」：日本時間 8:30〜9:30 の予約を作る → 通す
    （UTC では前日 23:30〜当日 0:30 で、日をまたぐ。9.2 #10 で断ってはいけない例）"""
    assert_accepted(env, env.at(8, 30).astimezone(tz), env.at(9, 30).astimezone(tz))


# ---------------------------------------------------------------- 件名（#22）


@pytest.mark.parametrize(
    "title",
    [
        pytest.param("", id="空"),
        pytest.param(" ", id="半角の空白"),
        pytest.param("\u3000", id="全角の空白"),
        pytest.param(" \u3000 ", id="半角と全角の空白"),
        pytest.param("\t", id="タブだけ"),
        pytest.param("\n", id="改行だけ"),
    ],
)
def test_9_2_22_件名が空か空白だけの予約は断る(env, title):
    """9.2 #22：件名が空、または空白だけの予約を作る → 断る（件名の変更は、このファイルでは扱わない）"""
    assert_rejected(env, BlankTitleError, env.at(10, 0), env.at(11, 0), title)
