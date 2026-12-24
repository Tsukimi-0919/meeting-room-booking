"""テストの準備。

テスト用 DB の扱い：
- 接続先は .env の TEST_DATABASE_URL から読む
- テーブルを消す・空にする前に、接続先の DB 名が「_test」で終わることを確かめる。
  違ったら何もせずに止まる
- テスト全体の初めに、このアプリが作ったテーブルだけを消し、マイグレーションを流し直す。
  スキーマごとは消さない（前もって有効にした btree_gist を残すため）
- 各テストの前に、データを空にして、架空の利用者と会議室を入れ直す
  （8章 #12 は本当に確定させるため、取り消しで後始末する方式は使えない）

時刻：
- 試験日は架空の未来の日（TEST_DAY）。時計はふだん「試験日の前日 9:00」に止めておく。
  こうしないと、9:00 開始の予約が「開始時刻が過去」で断られてしまう
"""

from __future__ import annotations

import importlib.util
import os
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path

import psycopg
import pytest
from dotenv import load_dotenv
from psycopg import sql

from booking_app.clock import JST, FixedClock
from booking_app.db import connect

ROOT = Path(__file__).resolve().parent.parent

# このアプリが作ったテーブル。消す順（ほかから参照されるものを後に）に並べる
OWN_TABLES = ["booking_logs", "bookings", "users", "rooms", "schema_migrations"]
DATA_TABLES = ["booking_logs", "bookings", "users", "rooms"]

TEST_DAY = date(2027, 1, 15)


# ---------------------------------------------------------------- DB の準備


def _load_migrate_module():
    spec = importlib.util.spec_from_file_location("migrate", ROOT / "scripts" / "migrate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _stop_unless_test_db(conn: psycopg.Connection) -> None:
    name = conn.execute("SELECT current_database()").fetchone()[0]
    if not name.endswith("_test"):
        pytest.exit(
            "接続先の DB 名が「_test」で終わっていません。テーブルには触らずに止めます",
            returncode=1,
        )


@pytest.fixture(scope="session")
def test_db_url() -> str:
    load_dotenv(ROOT / ".env")
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.exit("TEST_DATABASE_URL が設定されていません（.env を確かめてください）", returncode=1)

    with connect(url) as conn:
        _stop_unless_test_db(conn)
        for table in OWN_TABLES:
            conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(table)))
        _load_migrate_module().apply_migrations(conn)
    return url


# ---------------------------------------------------------------- テストの場


@dataclass
class Env:
    """1つのテストで使う、DB 接続・時計・架空の利用者と会議室。"""

    url: str = field(repr=False)  # パスワードを含むので、失敗の表示に出さない
    conn: psycopg.Connection
    clock: FixedClock
    user_a: int  # 前提の予約をしている一般の利用者
    user_b: int  # 新しく予約する一般の利用者
    user_c: int  # 前提とは別の予約をしている一般の利用者
    room_a: int
    room_b: int

    @staticmethod
    def at(hour: int, minute: int = 0, *, day_offset: int = 0) -> datetime:
        """試験日（から day_offset 日ずらした日）の、日本時間の時刻。"""
        day = TEST_DAY + timedelta(days=day_offset)
        return datetime.combine(day, time(hour, minute), tzinfo=JST)

    def open_connection(self) -> psycopg.Connection:
        """同時に送るテストのために、別の接続を開く。閉じるのは呼んだ側。"""
        return connect(self.url)

    # 以下は、予約の処理を通さずに、SQL で直接読み書きする（準備と確認のため）

    def insert_booking(
        self,
        *,
        room_id: int,
        user_id: int,
        start_at: datetime,
        end_at: datetime,
        title: str,
        status: str = "active",
    ) -> int:
        row = self.conn.execute(
            """
            INSERT INTO bookings (room_id, user_id, title, start_at, end_at, status)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (room_id, user_id, title, start_at, end_at, status),
        ).fetchone()
        return row[0]

    def get_booking(self, booking_id: int) -> dict:
        row = self.conn.execute(
            """
            SELECT id, room_id, user_id, title, start_at, end_at, status
            FROM bookings WHERE id = %s
            """,
            (booking_id,),
        ).fetchone()
        assert row is not None, f"予約 {booking_id} が見つかりません"
        keys = ["id", "room_id", "user_id", "title", "start_at", "end_at", "status"]
        return dict(zip(keys, row))

    def active_bookings(self, room_id: int) -> list[tuple]:
        """その部屋の「予約中」の予約を、(id, 予約した人, 開始, 終了, 件名) の並びで返す。"""
        return self.conn.execute(
            """
            SELECT id, user_id, start_at, end_at, title
            FROM bookings
            WHERE room_id = %s AND status = 'active'
            ORDER BY start_at, id
            """,
            (room_id,),
        ).fetchall()


def _seed(conn: psycopg.Connection) -> dict[str, int]:
    """架空の利用者と会議室を入れる。テストではログインしないので、パスワードは使えない値にする。"""
    ids: dict[str, int] = {}
    for key, login_name, display_name in [
        ("user_a", "test_user_a", "テスト利用者A"),
        ("user_b", "test_user_b", "テスト利用者B"),
        ("user_c", "test_user_c", "テスト利用者C"),
    ]:
        ids[key] = conn.execute(
            """
            INSERT INTO users (login_name, display_name, password_hash, role)
            VALUES (%s, %s, '!unusable', 'general')
            RETURNING id
            """,
            (login_name, display_name),
        ).fetchone()[0]
    for key, name in [("room_a", "会議室A"), ("room_b", "会議室B")]:
        ids[key] = conn.execute(
            "INSERT INTO rooms (name) VALUES (%s) RETURNING id", (name,)
        ).fetchone()[0]
    return ids


@pytest.fixture
def env(test_db_url: str):
    conn = connect(test_db_url)
    try:
        _stop_unless_test_db(conn)
        conn.execute(
            sql.SQL("TRUNCATE {} RESTART IDENTITY").format(
                sql.SQL(", ").join(sql.Identifier(t) for t in DATA_TABLES)
            )
        )
        ids = _seed(conn)
        clock = FixedClock(Env.at(9, 0, day_offset=-1))
        yield Env(url=test_db_url, conn=conn, clock=clock, **ids)
    finally:
        conn.close()


@pytest.fixture
def base_booking(env: Env) -> int:
    """8章の前提：会議室A に 10:00〜11:00 の「予約中」の予約がある（利用者A の予約）。"""
    return env.insert_booking(
        room_id=env.room_a,
        user_id=env.user_a,
        start_at=env.at(10, 0),
        end_at=env.at(11, 0),
        title="定例ミーティング（架空）",
    )
