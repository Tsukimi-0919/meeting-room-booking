"""会議室のロックを確かめる（設計書 4章「会議室のロック」）。

4章：ロックは、空きを確認する前にかけ、保存が終わるまで離さない。予約だけでなく、時間の変更でも同じ。

8章 #12（10件同時）は、ロックを入れ忘れてもほとんど合格してしまう（デッドロックはたまにしか起きない）。
そこで、ロックを入れたかどうかを直接確かめる。

確かめ方：
1. 別の接続（ロックを持つ側）で、会議室A の行をロックしたままにする
2. 別のスレッドで book / change を呼ぶ
3. その呼び出しが、ロックを持つ側を待って止まっていることを、DB の pg_blocking_pids
   （ある接続が、どの接続を待っているかを返す関数）で確かめる。待たずに終わったら不合格
4. ロックを離すと、呼び出しが終わり、成功していること

ロックを持つ側は FOR UPDATE ではなく FOR NO KEY UPDATE を使う。
FOR UPDATE だと、予約を保存するときの外部キーの確認（会議室が本当にあるかの確認）でも待たされる。
そのため、ロックを忘れた book でも「待った」ように見えて、見逃してしまう。
FOR NO KEY UPDATE は外部キーの確認とはぶつからず、アプリが会議室の行にかけるロックとだけぶつかる。

待つ時間には上限を付け、止まったままにならないようにする。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import psycopg
import pytest

from booking_app import service

# ロック待ちに入るまで待つ上限（秒）
LOCK_WAIT_LIMIT = 5.0
# ロックを離してから、呼び出しが終わるまで待つ上限（秒）
FINISH_LIMIT = 10.0
# ロック待ちに入ったかを確かめる間隔（秒）
POLL_INTERVAL = 0.05


class Worker:
    """別のスレッド・別の接続で、予約の処理を1回呼ぶ。"""

    def __init__(self, env, call: Callable[[psycopg.Connection], object]) -> None:
        self.conn = env.open_connection()
        self.pid = self.conn.info.backend_pid  # DB 側での、この接続の番号
        self.value: object = None
        self.error: BaseException | None = None
        self._call = call
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        try:
            self.value = self._call(self.conn)
        except BaseException as e:
            self.error = e
        finally:
            self.conn.close()

    def start(self) -> None:
        self.thread.start()

    def is_done(self) -> bool:
        return not self.thread.is_alive()


def lock_room(holder: psycopg.Connection, room_id: int) -> None:
    """会議室の行をロックする。トランザクションが終わるまで離さない。"""
    holder.execute("SELECT id FROM rooms WHERE id = %s FOR NO KEY UPDATE", (room_id,))


def wait_until_blocked(env, worker: Worker, holder_pid: int) -> None:
    """worker がロックを持つ側を待って止まるまで待つ。待たずに終わったら不合格。"""
    deadline = time.monotonic() + LOCK_WAIT_LIMIT
    while time.monotonic() < deadline:
        if worker.is_done():
            pytest.fail(
                "会議室がロックされているのに、待たずに終わりました"
                f"（結果：{worker.value!r}、エラー：{worker.error!r}）"
            )
        blocked = env.conn.execute(
            "SELECT %s = ANY(pg_blocking_pids(%s))", (holder_pid, worker.pid)
        ).fetchone()[0]
        if blocked:
            return
        time.sleep(POLL_INTERVAL)
    pytest.fail(f"{LOCK_WAIT_LIMIT} 秒たっても、会議室のロック待ちに入りませんでした")


def wait_until_finished(worker: Worker) -> None:
    worker.thread.join(timeout=FINISH_LIMIT)
    assert worker.is_done(), f"ロックを離してから {FINISH_LIMIT} 秒たっても終わりません"
    assert worker.error is None, f"エラーで終わりました：{worker.error!r}"


def run_while_room_locked(env, room_id: int, call: Callable[[psycopg.Connection], object]) -> Worker:
    """会議室をロックしたまま call を呼び、待つことを確かめてからロックを離す。終わった worker を返す。"""
    holder = env.open_connection()
    worker = None
    try:
        with holder.transaction():
            lock_room(holder, room_id)
            worker = Worker(env, call)
            worker.start()
            wait_until_blocked(env, worker, holder.info.backend_pid)
            assert not worker.is_done()
        # ここでトランザクションが終わり、ロックが離れる
        wait_until_finished(worker)
        return worker
    finally:
        # 失敗したときも、ロックを離して、待っているスレッドを終わらせる
        holder.close()
        if worker is not None:
            worker.thread.join(timeout=FINISH_LIMIT)


def test_book_は会議室のロックを待つ(env):
    """4章：予約するとき、空きを確認する前に会議室をロックする"""
    start_at, end_at = env.at(13, 0), env.at(14, 0)

    worker = run_while_room_locked(
        env,
        env.room_a,
        lambda conn: service.book(
            conn,
            env.clock,
            actor_id=env.user_b,
            room_id=env.room_a,
            start_at=start_at,
            end_at=end_at,
            title="ロックの確認（架空）",
        ),
    )

    assert isinstance(worker.value, int)
    booking = env.get_booking(worker.value)
    assert booking["status"] == "active"
    assert (booking["start_at"], booking["end_at"]) == (start_at, end_at)


def test_change_は会議室のロックを待つ(env, base_booking):
    """4章：時間を変更するときも、空きを確認する前に会議室をロックする"""
    run_while_room_locked(
        env,
        env.room_a,
        lambda conn: service.change(
            conn,
            env.clock,
            actor_id=env.user_a,
            booking_id=base_booking,
            end_at=env.at(10, 30),
        ),
    )

    booking = env.get_booking(base_booking)
    assert booking["status"] == "active"
    assert (booking["start_at"], booking["end_at"]) == (env.at(10, 0), env.at(10, 30))
