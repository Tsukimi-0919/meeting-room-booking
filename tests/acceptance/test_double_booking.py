"""8章 受入条件：二重予約（設計書 docs/design.md）

入口：予約の処理（booking_app.service）を直接呼ぶ（9.3）。
前提：会議室A に 10:00〜11:00 の「予約中」の予約がある（fixture: base_booking、利用者A の予約）。
時計：ふだんは試験日の前日 9:00。会議中のテスト（#13, #14）だけ試験日の 10:20 に進める。
「断る」：SlotTakenError が出て、その部屋の予約中の予約が操作の前と同じであること。
"""

from __future__ import annotations

import threading
from datetime import datetime

import pytest

from booking_app import service
from booking_app.errors import SlotTakenError

TITLE = "企画打ち合わせ（架空）"


def book_as_b(env, room_id: int, start_at: datetime, end_at: datetime) -> int:
    """利用者B として予約する。"""
    return service.book(
        env.conn,
        env.clock,
        actor_id=env.user_b,
        room_id=room_id,
        start_at=start_at,
        end_at=end_at,
        title=TITLE,
    )


def assert_booked(env, booking_id: int, room_id: int, start_at: datetime, end_at: datetime) -> None:
    booking = env.get_booking(booking_id)
    assert booking["status"] == "active"
    assert booking["room_id"] == room_id
    assert booking["user_id"] == env.user_b
    assert booking["start_at"] == start_at
    assert booking["end_at"] == end_at


def assert_rejected(env, room_id: int, start_at: datetime, end_at: datetime) -> None:
    before = env.active_bookings(room_id)
    with pytest.raises(SlotTakenError):
        book_as_b(env, room_id, start_at, end_at)
    assert env.active_bookings(room_id) == before


# ---------------------------------------------------------------- 新しい予約（#1〜#8）


def test_8_01_直前の枠は予約できる(env, base_booking):
    """8章 #1：会議室A 9:00〜10:00 を予約 → 通す"""
    new_id = book_as_b(env, env.room_a, env.at(9, 0), env.at(10, 0))

    assert_booked(env, new_id, env.room_a, env.at(9, 0), env.at(10, 0))
    assert [b[0] for b in env.active_bookings(env.room_a)] == [new_id, base_booking]


def test_8_02_前半が重なる予約は断る(env, base_booking):
    """8章 #2：会議室A 9:30〜10:30 を予約 → 断る"""
    assert_rejected(env, env.room_a, env.at(9, 30), env.at(10, 30))


def test_8_03_同じ時間の予約は断る(env, base_booking):
    """8章 #3：会議室A 10:00〜11:00 を予約 → 断る"""
    assert_rejected(env, env.room_a, env.at(10, 0), env.at(11, 0))


def test_8_04_内側に入る予約は断る(env, base_booking):
    """8章 #4：会議室A 10:30〜11:00 を予約 → 断る"""
    assert_rejected(env, env.room_a, env.at(10, 30), env.at(11, 0))


def test_8_05_直後の枠は予約できる(env, base_booking):
    """8章 #5：会議室A 11:00〜12:00 を予約 → 通す"""
    new_id = book_as_b(env, env.room_a, env.at(11, 0), env.at(12, 0))

    assert_booked(env, new_id, env.room_a, env.at(11, 0), env.at(12, 0))
    assert [b[0] for b in env.active_bookings(env.room_a)] == [base_booking, new_id]


def test_8_06_外側から包む予約は断る(env, base_booking):
    """8章 #6：会議室A 9:30〜11:30 を予約 → 断る"""
    assert_rejected(env, env.room_a, env.at(9, 30), env.at(11, 30))


def test_8_07_後半が重なる予約は断る(env, base_booking):
    """8章 #7：会議室A 10:30〜11:30 を予約 → 断る"""
    assert_rejected(env, env.room_a, env.at(10, 30), env.at(11, 30))


def test_8_08_別の部屋なら同じ時間でも予約できる(env, base_booking):
    """8章 #8：会議室B 10:00〜11:00 を予約 → 通す"""
    room_a_before = env.active_bookings(env.room_a)

    new_id = book_as_b(env, env.room_b, env.at(10, 0), env.at(11, 0))

    assert_booked(env, new_id, env.room_b, env.at(10, 0), env.at(11, 0))
    assert env.active_bookings(env.room_a) == room_a_before


# ---------------------------------------------------------------- 取り消し・短縮のあと（#9〜#11）


def test_8_09_取り消した後なら同じ枠を予約できる(env, base_booking):
    """8章 #9：前提の予約を取り消した後に、会議室A 10:00〜11:00 を予約 → 通す"""
    service.cancel(env.conn, env.clock, actor_id=env.user_a, booking_id=base_booking)

    new_id = book_as_b(env, env.room_a, env.at(10, 0), env.at(11, 0))

    assert env.get_booking(base_booking)["status"] == "cancelled"
    assert_booked(env, new_id, env.room_a, env.at(10, 0), env.at(11, 0))
    assert [b[0] for b in env.active_bookings(env.room_a)] == [new_id]


def test_8_10_自分自身とは重ならないので短縮できる(env, base_booking):
    """8章 #10：前提の予約そのものを 10:00〜10:30 に短縮 → 通す"""
    service.change(
        env.conn, env.clock, actor_id=env.user_a, booking_id=base_booking, end_at=env.at(10, 30)
    )

    booking = env.get_booking(base_booking)
    assert booking["status"] == "active"
    assert booking["start_at"] == env.at(10, 0)
    assert booking["end_at"] == env.at(10, 30)


def test_8_11_短縮して空いた枠は予約できる(env, base_booking):
    """8章 #11：#10 の後に、会議室A 10:30〜11:00 を予約 → 通す"""
    service.change(
        env.conn, env.clock, actor_id=env.user_a, booking_id=base_booking, end_at=env.at(10, 30)
    )

    new_id = book_as_b(env, env.room_a, env.at(10, 30), env.at(11, 0))

    assert_booked(env, new_id, env.room_a, env.at(10, 30), env.at(11, 0))
    assert [b[0] for b in env.active_bookings(env.room_a)] == [base_booking, new_id]


# ---------------------------------------------------------------- 同時に送る（#12）


def test_8_12_同時に10件送っても1件だけ通る(env):
    """8章 #12：予約がない枠に、同じ内容を10件同時に送る
    → 1件だけ通す。残りの9件は「埋まっています」で断り、ほかのエラーを出さない

    10個のスレッド（同時に動く処理の流れ）が、それぞれ別の DB 接続で、
    合図（Barrier）に合わせて一斉に予約を送る。
    """
    count = 10
    start_at, end_at = env.at(13, 0), env.at(14, 0)
    barrier = threading.Barrier(count)
    results: list[object] = [None] * count

    def send(i: int) -> None:
        try:
            conn = env.open_connection()
        except Exception as e:  # 接続できなかったことも結果として残す
            results[i] = e
            barrier.abort()
            return
        try:
            barrier.wait(timeout=30)
            results[i] = service.book(
                conn,
                env.clock,
                actor_id=env.user_b,
                room_id=env.room_a,
                start_at=start_at,
                end_at=end_at,
                title=TITLE,
            )
        except BaseException as e:
            results[i] = e
        finally:
            conn.close()

    threads = [threading.Thread(target=send, args=(i,), daemon=True) for i in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads), "終わらないスレッドがあります（待ち合いで止まった可能性）"

    succeeded = [r for r in results if isinstance(r, int)]
    rejected = [r for r in results if isinstance(r, SlotTakenError)]
    others = [r for r in results if not isinstance(r, (int, SlotTakenError))]

    assert others == [], f"「埋まっています」以外の結果があります：{others!r}"
    assert len(succeeded) == 1
    assert len(rejected) == count - 1

    active = env.active_bookings(env.room_a)
    assert len(active) == 1
    assert active[0][0] == succeeded[0]
    assert (active[0][2], active[0][3]) == (start_at, end_at)


# ---------------------------------------------------------------- 会議中の延長（#13, #14）


def test_8_13_会議中に後ろが空いていれば延長できる(env, base_booking):
    """8章 #13：会議中に、前提の予約を 11:30 まで延長（11:00〜11:30 は空き）→ 通す"""
    env.clock.set(env.at(10, 20))  # 会議中

    service.change(
        env.conn, env.clock, actor_id=env.user_a, booking_id=base_booking, end_at=env.at(11, 30)
    )

    booking = env.get_booking(base_booking)
    assert booking["status"] == "active"
    assert booking["start_at"] == env.at(10, 0)
    assert booking["end_at"] == env.at(11, 30)


def test_8_14_会議中でも後ろが埋まっていれば延長を断る(env, base_booking):
    """8章 #14：会議中に、前提の予約を 11:30 まで延長（11:00〜12:00 に別の予約がある）
    → 断る。元の 11:00 終了のまま"""
    env.insert_booking(
        room_id=env.room_a,
        user_id=env.user_c,
        start_at=env.at(11, 0),
        end_at=env.at(12, 0),
        title="別の打ち合わせ（架空）",
    )
    env.clock.set(env.at(10, 20))  # 会議中
    before = env.active_bookings(env.room_a)

    with pytest.raises(SlotTakenError):
        service.change(
            env.conn, env.clock, actor_id=env.user_a, booking_id=base_booking, end_at=env.at(11, 30)
        )

    assert env.get_booking(base_booking)["end_at"] == env.at(11, 0)
    assert env.active_bookings(env.room_a) == before
