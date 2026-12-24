"""予約・変更・取り消しの処理。

守っていること：
- 二重予約を防ぐ（設計書 4章・8章）：book と change
- 予約を作る・変える・取り消すときの決まり（7章・8章・12章・9.2）：判定は rules.py にある
- 権限（6章・9.1）：change と cancel は、必ず _read_own_booking で予約を読む。
  本人の予約でなければ、ほかのことを調べる前に「見つかりません」で断る

まだないもの（後の作業で作る）：
- 管理者による、他人の予約の変更・取り消しと、その理由・操作の記録（5章・9.2）。
  今は、管理者にも他人の予約は「見つかりません」と断る。reason は受け取るだけで、使っていない

共通の約束：
- conn は booking_app.db.connect() で開いた接続（autocommit）。
  各関数は自分でトランザクションを始め、成功なら確定、断るときは取り消してからエラーを出す。
- actor_id は操作する人の利用者 ID。画面から呼ぶときは、ログイン情報から決める（設計書 6章）。
- 現在時刻は clock から受け取る（設計書 9.3）。必要なロックをすべて取った後に、1度だけ読む。
  ロックを待っている間に、会議が始まったり終わったりすることがあるため。
- 時刻はタイムゾーン付きの datetime。

ロックの順番（全員が同じ順番で取ることで、お互いを待って動けなくなるのを防ぐ）：
  会議室（番号の小さい順）→ 予約
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg.errors import ExclusionViolation

from booking_app.clock import Clock
from booking_app.errors import BookingError, BookingNotFoundError, SlotTakenError
from booking_app.rules import BookingContent, check_cancel, check_change, check_new_booking

_SLOT_TAKEN = "その時間は埋まっています"


@dataclass(frozen=True)
class _Booking:
    """DB から読んだ予約。"""

    content: BookingContent
    cancelled: bool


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

    予約を作るときの決まりを破っていれば、その理由のエラー（errors.py）を出す。
    重なる予約があれば SlotTakenError を出す。
    """
    try:
        with conn.transaction():
            _lock_rooms(conn, {room_id})
            check_new_booking(now=clock.now(), start_at=start_at, end_at=end_at, title=title)
            _ensure_free(conn, room_id, start_at, end_at)
            row = conn.execute(
                """
                INSERT INTO bookings (room_id, user_id, title, start_at, end_at)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id
                """,
                (room_id, actor_id, title, start_at, end_at),
            ).fetchone()
            return row[0]
    except ExclusionViolation as e:
        # アプリのチェックをすり抜けても、DB の制約が2件目を断る（4章）
        raise SlotTakenError(_SLOT_TAKEN) from e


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
    """自分の予約の内容を変える。None の項目と、今と同じ値の項目は「変えていない」とみなす。

    断るときは、元の予約のまま残す。
    本人の予約でなければ、予約がないときと同じ BookingNotFoundError を出す。
    変えるときの決まりを破っていれば、その理由のエラー（errors.py）を出す。
    重なる予約があれば SlotTakenError を出す。
    reason は、管理者が他人の予約を変える機能のためのもの。今は使っていない。
    """
    try:
        # ロックを待つ間に予約が別の部屋へ移されていたら、ロックを離して最初からやり直す。
        # 足りない部屋をその場で追加でロックすると、「番号の小さい順」が崩れるため
        while not _try_change(
            conn, clock, actor_id, booking_id, room_id, start_at, end_at, title
        ):
            pass
    except ExclusionViolation as e:
        raise SlotTakenError(_SLOT_TAKEN) from e


def cancel(
    conn: psycopg.Connection,
    clock: Clock,
    *,
    actor_id: int,
    booking_id: int,
    reason: str | None = None,
) -> None:
    """自分の予約を取り消し済みにする。

    本人の予約でなければ、予約がないときと同じ BookingNotFoundError を出す。
    取り消すときの決まりを破っていれば、その理由のエラー（errors.py）を出す。
    reason は、管理者が他人の予約を取り消す機能のためのもの。今は使っていない。
    """
    # 枠を空けるだけで空きの確認をしないので、会議室はロックしない。
    # 同じ予約への変更とは、予約の行のロックで順番に処理される
    with conn.transaction():
        booking = _read_own_booking(conn, actor_id, booking_id, lock=True)
        check_cancel(
            now=clock.now(),
            cancelled=booking.cancelled,
            start_at=booking.content.start_at,
            end_at=booking.content.end_at,
        )
        conn.execute("UPDATE bookings SET status = 'cancelled' WHERE id = %s", (booking_id,))


def _try_change(
    conn: psycopg.Connection,
    clock: Clock,
    actor_id: int,
    booking_id: int,
    room_id: int | None,
    start_at: datetime | None,
    end_at: datetime | None,
    title: str | None,
) -> bool:
    """変更を1回試す。変更できたら True、部屋が移されていてやり直しが必要なら False。"""
    with conn.transaction():
        # 1. 予約を読む（権限を確かめ、どの部屋をロックするかを知るため）
        first_room = _read_own_booking(conn, actor_id, booking_id).content.room_id

        # 2. 会議室をロックする（部屋を移すときは、今の部屋と移す先の両方）
        _lock_rooms(conn, {first_room, first_room if room_id is None else room_id})

        # 3. 予約の行もロックして読み直す（待っている間に変わったかもしれないため）
        booking = _read_own_booking(conn, actor_id, booking_id, lock=True)
        before = booking.content
        if before.room_id != first_room:
            return False

        after = BookingContent(
            room_id=before.room_id if room_id is None else room_id,
            start_at=before.start_at if start_at is None else start_at,
            end_at=before.end_at if end_at is None else end_at,
            title=before.title if title is None else title,
        )

        # 4. 判定（空きの確認では、変更する予約そのものを、比べる相手から外す）
        check_change(now=clock.now(), cancelled=booking.cancelled, before=before, after=after)
        _ensure_free(
            conn, after.room_id, after.start_at, after.end_at, exclude_booking_id=booking_id
        )

        # 5. 保存
        conn.execute(
            """
            UPDATE bookings SET room_id = %s, start_at = %s, end_at = %s, title = %s
            WHERE id = %s
            """,
            (after.room_id, after.start_at, after.end_at, after.title, booking_id),
        )
        return True


def _read_own_booking(
    conn: psycopg.Connection, actor_id: int, booking_id: int, *, lock: bool = False
) -> _Booking:
    """actor_id 本人の予約を読む。権限の判定は、ここだけで行う（6章・9.1）。

    予約がないときと、他人の予約のときは、区別せずに同じエラーを出す。管理者でも同じ。
    本人かどうかを SQL の条件に入れるのは、他人の予約の行をロックしたり、待ったりしないため。
    lock=True のときは、予約の行を、トランザクションが終わるまでロックする。
    """
    row = conn.execute(
        """
        SELECT room_id, start_at, end_at, title, status FROM bookings
        WHERE id = %s AND user_id = %s
        """
        + ("FOR UPDATE" if lock else ""),
        (booking_id, actor_id),
    ).fetchone()
    if row is None:
        raise BookingNotFoundError("予約が見つかりません")
    room_id, start_at, end_at, title, status = row
    return _Booking(
        content=BookingContent(room_id=room_id, start_at=start_at, end_at=end_at, title=title),
        cancelled=status == "cancelled",
    )


def _lock_rooms(conn: psycopg.Connection, room_ids: set[int]) -> None:
    """会議室を番号の小さい順にロックする。ロックはトランザクションが終わるまで離れない（4章）。"""
    for room_id in sorted(room_ids):
        # FOR NO KEY UPDATE：同じロックどうしは待たせるが、外部キーの確認は待たせない
        row = conn.execute(
            "SELECT id FROM rooms WHERE id = %s FOR NO KEY UPDATE", (room_id,)
        ).fetchone()
        if row is None:
            raise BookingError("会議室が見つかりません")


def _ensure_free(
    conn: psycopg.Connection,
    room_id: int,
    start_at: datetime,
    end_at: datetime,
    *,
    exclude_booking_id: int | None = None,
) -> None:
    """重なる「予約中」の予約があれば SlotTakenError を出す（8章のルール）。

    必ず、会議室をロックした後に呼ぶ。
    """
    taken = conn.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM bookings
            WHERE room_id = %s
              AND status = 'active'
              AND start_at < %s
              AND end_at > %s
              AND id IS DISTINCT FROM %s::int
        )
        """,
        (room_id, end_at, start_at, exclude_booking_id),
    ).fetchone()[0]
    if taken:
        raise SlotTakenError(_SLOT_TAKEN)
