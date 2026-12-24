"""予約・変更・取り消しの処理。

今あるのは、次の2つ：
- 二重予約を防ぐ処理（設計書 4章・8章）：book と change
- 予約を作るときの決まり（7章・8章・12章・9.2）：book だけ。判定は rules.py にある

change と cancel がまだ守れていない決まり（次の作業で作る。それまで、この2つは画面から呼ばないこと）：
- 権限（6章・9.1）：actor_id を確かめていないので、誰の予約でも操作できる。
  一般の利用者による部屋の変更も断らない
- 時間の決まり（7章・8章・12章・9.2）：clock を使っていない。もう終わった枠への開始時刻の変更、会議中の
  取り消し・開始時刻や部屋の変更、終わった予約の操作、今より前への短縮、30分単位でない時刻への変更、
  日をまたぐ変更を断らない。変更後の終了が開始以前のときは、DB のエラーがそのまま出る
- 取り消し済みの予約の変更（7章・9.2）：断らない（「予約中」に戻ることはない）
- 変更するときの件名と、管理者の理由の、空や空白だけの入力（12章・9.2）：断らない
- 管理者の理由と操作の記録（5章・9.2）：reason は受け取るだけで、必須にも記録もしていない

共通の約束：
- conn は booking_app.db.connect() で開いた接続（autocommit）。
  各関数は自分でトランザクションを始め、成功なら確定、断るときは取り消してからエラーを出す。
- actor_id は操作する人の利用者 ID。画面から呼ぶときは、ログイン情報から決める（設計書 6章）。
- 現在時刻は clock から受け取る（設計書 9.3）。
- 時刻はタイムゾーン付きの datetime。

ロックの順番（全員が同じ順番で取ることで、お互いを待って動けなくなるのを防ぐ）：
  会議室（番号の小さい順）→ 予約
"""

from __future__ import annotations

from datetime import datetime

import psycopg
from psycopg.errors import ExclusionViolation

from booking_app.clock import Clock
from booking_app.errors import BookingError, SlotTakenError
from booking_app.rules import check_new_booking

_SLOT_TAKEN = "その時間は埋まっています"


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
            # 現在時刻は、ロックした後に1度だけ読む。待っている間に枠が終わることがあるため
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
    """予約の内容を変える。None の項目は変えない。

    重なる予約があれば SlotTakenError を出し、元の予約のまま残す。
    reason は、管理者が他人の予約を変えるときに使う。
    """
    try:
        # ロックを待つ間に予約が別の部屋へ移されていたら、ロックを離して最初からやり直す。
        # 足りない部屋をその場で追加でロックすると、「番号の小さい順」が崩れるため
        while not _try_change(conn, booking_id, room_id, start_at, end_at, title):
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
    """予約を取り消し済みにする。

    reason は、管理者が他人の予約を取り消すときに使う。
    """
    # 枠を空けるだけで空きの確認をしないので、会議室はロックしない。
    # 同じ予約への変更とは、予約の行のロックで順番に処理される
    with conn.transaction():
        row = conn.execute(
            "UPDATE bookings SET status = 'cancelled' WHERE id = %s RETURNING id",
            (booking_id,),
        ).fetchone()
        if row is None:
            raise BookingError("予約が見つかりません")


def _try_change(
    conn: psycopg.Connection,
    booking_id: int,
    room_id: int | None,
    start_at: datetime | None,
    end_at: datetime | None,
    title: str | None,
) -> bool:
    """変更を1回試す。変更できたら True、部屋が移されていてやり直しが必要なら False。"""
    with conn.transaction():
        # 1. 予約を読む（どの部屋をロックするかを知るため）
        row = conn.execute(
            "SELECT room_id FROM bookings WHERE id = %s", (booking_id,)
        ).fetchone()
        if row is None:
            raise BookingError("予約が見つかりません")
        first_room = row[0]

        # 2. 会議室をロックする（部屋を移すときは、今の部屋と移す先の両方）
        _lock_rooms(conn, {first_room, first_room if room_id is None else room_id})

        # 3. 予約の行もロックして読み直す（待っている間に変わったかもしれないため）
        row = conn.execute(
            "SELECT room_id, start_at, end_at, title FROM bookings WHERE id = %s FOR UPDATE",
            (booking_id,),
        ).fetchone()
        if row is None:
            raise BookingError("予約が見つかりません")
        current_room, current_start, current_end, current_title = row
        if current_room != first_room:
            return False

        new_room = current_room if room_id is None else room_id
        new_start = current_start if start_at is None else start_at
        new_end = current_end if end_at is None else end_at
        new_title = current_title if title is None else title

        # 4. 判定（変更する予約そのものは、比べる相手から外す）
        _ensure_free(conn, new_room, new_start, new_end, exclude_booking_id=booking_id)

        # 5. 保存
        conn.execute(
            """
            UPDATE bookings SET room_id = %s, start_at = %s, end_at = %s, title = %s
            WHERE id = %s
            """,
            (new_room, new_start, new_end, new_title, booking_id),
        )
        return True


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
