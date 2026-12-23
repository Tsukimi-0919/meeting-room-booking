"""予約・変更・取り消しの処理（まだ中身はない）。

共通の約束：
- conn は booking_app.db.connect() で開いた接続（autocommit）。
  各関数は自分でトランザクションを始め、成功なら確定、断るときは取り消してからエラーを出す。
- actor_id は操作する人の利用者 ID。画面から呼ぶときは、ログイン情報から決める（設計書 6章）。
- 現在時刻は clock から受け取る（設計書 9.3）。
- 時刻はタイムゾーン付きの datetime。
"""

from __future__ import annotations

from datetime import datetime

import psycopg

from booking_app.clock import Clock


def book(
    conn: psycopg.Connection,
    clock: Clock,
    *,
    actor_id: int,
    room_id: int,
    start_at: datetime,
    end_at: datetime,
    title: str,
) -> int:
    """予約を作り、その予約の ID を返す。予約した人は actor_id 本人になる。

    重なる予約があれば SlotTakenError を出す。
    """
    raise NotImplementedError


def change(
    conn: psycopg.Connection,
    clock: Clock,
    *,
    actor_id: int,
    booking_id: int,
    room_id: int | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    title: str | None = None,
    reason: str | None = None,
) -> None:
    """予約の内容を変える。None の項目は変えない。

    重なる予約があれば SlotTakenError を出し、元の予約のまま残す。
    reason は、管理者が他人の予約を変えるときに使う。
    """
    raise NotImplementedError


def cancel(
    conn: psycopg.Connection,
    clock: Clock,
    *,
    actor_id: int,
    booking_id: int,
    reason: str | None = None,
) -> None:
    """予約を取り消し済みにする。

    reason は、管理者が他人の予約を取り消すときに使う。
    """
    raise NotImplementedError
