"""DB の制約だけで、二重予約を防げることを確かめる（設計書 4章「DB の制約：何があっても2件目を通さない」）。

アプリの処理を通さず、SQL で直接書き込む。
8章の受入条件のうち、DB だけで確かめられるものを、同じ番号で対応させている。
"""

from __future__ import annotations

import psycopg
import pytest


def insert_room_a(env, start_at, end_at, user_id=None, status="active") -> int:
    return env.insert_booking(
        room_id=env.room_a,
        user_id=user_id or env.user_b,
        start_at=start_at,
        end_at=end_at,
        title="制約の確認（架空）",
        status=status,
    )


@pytest.mark.parametrize(
    ("start", "end"),
    [
        pytest.param((9, 30), (10, 30), id="8章#2 相当 9:30-10:30"),
        pytest.param((10, 0), (11, 0), id="8章#3 相当 10:00-11:00"),
        pytest.param((10, 30), (11, 0), id="8章#4 相当 10:30-11:00"),
        pytest.param((9, 30), (11, 30), id="8章#6 相当 9:30-11:30"),
        pytest.param((10, 30), (11, 30), id="8章#7 相当 10:30-11:30"),
    ],
)
def test_重なる予約中の予約はDBが断る(env, base_booking, start, end):
    before = env.active_bookings(env.room_a)

    with pytest.raises(psycopg.errors.ExclusionViolation):
        insert_room_a(env, env.at(*start), env.at(*end))

    assert env.active_bookings(env.room_a) == before


@pytest.mark.parametrize(
    ("start", "end"),
    [
        pytest.param((9, 0), (10, 0), id="8章#1 相当 9:00-10:00"),
        pytest.param((11, 0), (12, 0), id="8章#5 相当 11:00-12:00"),
    ],
)
def test_終了と開始が同じ時刻なら重ならない(env, base_booking, start, end):
    insert_room_a(env, env.at(*start), env.at(*end))

    assert len(env.active_bookings(env.room_a)) == 2


def test_8章8相当_別の部屋なら同じ時間でも入る(env, base_booking):
    env.insert_booking(
        room_id=env.room_b,
        user_id=env.user_b,
        start_at=env.at(10, 0),
        end_at=env.at(11, 0),
        title="制約の確認（架空）",
    )

    assert len(env.active_bookings(env.room_b)) == 1


def test_8章9相当_取り消し済みは数えない(env, base_booking):
    env.conn.execute("UPDATE bookings SET status = 'cancelled' WHERE id = %s", (base_booking,))

    new_id = insert_room_a(env, env.at(10, 0), env.at(11, 0))

    assert [b[0] for b in env.active_bookings(env.room_a)] == [new_id]


def test_取り消し済みの予約が新しく入っても数えない(env, base_booking):
    insert_room_a(env, env.at(10, 0), env.at(11, 0), status="cancelled")

    assert [b[0] for b in env.active_bookings(env.room_a)] == [base_booking]


def test_取り消し済みを予約中に戻すときも重なりを断る(env, base_booking):
    cancelled_id = insert_room_a(env, env.at(10, 0), env.at(11, 0), status="cancelled")

    with pytest.raises(psycopg.errors.ExclusionViolation):
        env.conn.execute("UPDATE bookings SET status = 'active' WHERE id = %s", (cancelled_id,))

    assert env.get_booking(cancelled_id)["status"] == "cancelled"


def test_8章10相当_自分自身とは比べないので短縮できる(env, base_booking):
    env.conn.execute(
        "UPDATE bookings SET end_at = %s WHERE id = %s", (env.at(10, 30), base_booking)
    )

    assert env.get_booking(base_booking)["end_at"] == env.at(10, 30)


def test_8章14相当_延長して後ろと重なるならDBが断る(env, base_booking):
    insert_room_a(env, env.at(11, 0), env.at(12, 0), user_id=env.user_c)

    with pytest.raises(psycopg.errors.ExclusionViolation):
        env.conn.execute(
            "UPDATE bookings SET end_at = %s WHERE id = %s", (env.at(11, 30), base_booking)
        )

    assert env.get_booking(base_booking)["end_at"] == env.at(11, 0)
