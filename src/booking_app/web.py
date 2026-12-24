"""画面：ログイン・ログアウト・1日の空き状況・予約の作成・自分の予約・変更・取り消し。

- 誰の操作かは、ログイン情報（セッション）だけから決める。送られてきた利用者の番号は見ない（設計書 6章）
- 空き状況は、DB から部屋・時刻と「本人のものか」だけを読む。予約した人の番号・名前や件名は、
  そもそも読み出さない（6章・9.1）
- 予約の内容を読むときは、必ず「本人の予約」を条件に入れる（_own_bookings）。他人の予約と、ない番号は、
  読んだ結果が同じになるので、区別できない
- 管理者にも、今は一般の利用者と同じ画面を見せる
- 変更と取り消しができるかは、service.py の change と cancel が判定する。
  画面でできない操作を隠すのは、見せ方だけ
- HTML は templates/ のファイルで作る。拡張子が .html なので、文字は自動でエスケープされる
"""

from __future__ import annotations

import os
import re
import secrets
import traceback
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import psycopg
from dotenv import load_dotenv
from flask import (
    Flask,
    flash,
    g,
    get_flashed_messages,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_wtf import CSRFProtect
from flask_wtf.csrf import CSRFError
from psycopg.conninfo import conninfo_to_dict
from werkzeug.security import check_password_hash, generate_password_hash

from booking_app import db, service
from booking_app.clock import JST, Clock, SystemClock
from booking_app.errors import BookingError, BookingNotFoundError, SlotTakenError
from booking_app.rules import SLOT, BookingState, booking_state, check_cancel

_SLOT_MINUTES = SLOT // timedelta(minutes=1)
START_TIMES = [f"{m // 60:02}:{m % 60:02}" for m in range(0, 24 * 60, _SLOT_MINUTES)]
END_TIMES = START_TIMES[1:] + ["24:00"]

STATE_LABELS = {
    BookingState.UPCOMING: "開始前",
    BookingState.IN_PROGRESS: "会議中",
    BookingState.ENDED: "終わりました",
    BookingState.CANCELLED: "取り消し済み",
}


@dataclass(frozen=True)
class OwnBooking:
    """ログインしている本人の予約。日付と時刻は、日本時間で画面に出す形にする。"""

    id: int
    room_id: int
    room_name: str
    start_at: datetime
    end_at: datetime
    title: str
    cancelled: bool
    state: BookingState

    @property
    def state_label(self) -> str:
        return STATE_LABELS[self.state]

    @property
    def date(self) -> str:
        return self.start_at.astimezone(JST).date().isoformat()

    @property
    def start_time(self) -> str:
        return f"{self.start_at.astimezone(JST):%H:%M}"

    @property
    def end_time(self) -> str:
        """翌日の 0:00 に終わる予約は、24:00 とする（設計書 12章）。"""
        end = self.end_at.astimezone(JST)
        return "24:00" if end.date().isoformat() != self.date else f"{end:%H:%M}"

    @property
    def form_values(self) -> dict[str, str]:
        """変更の入力欄に、初めに入れておく値。"""
        return {
            "room_id": str(self.room_id),
            "date": self.date,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "title": self.title,
        }


@dataclass(frozen=True)
class SlotCell:
    """空き状況の1枠。他人の予約なら、taken が True で own_booking_id が None。"""

    room_id: int
    taken: bool
    own_booking_id: int | None


class BookingApp(Flask):
    def log_exception(self, exc_info) -> None:
        """想定外のエラーの種類と場所だけを記録する。

        エラーの文には、接続先や予約の件名が入ることがあるので、記録しない。
        """
        error_type, _, tb = exc_info
        self.logger.error(
            "想定外のエラー：%s\n%s", error_type.__name__, "".join(traceback.format_tb(tb))
        )


def create_app(
    *,
    clock: Clock | None = None,
    database_url: str | None = None,
    secret_key: str | None = None,
) -> Flask:
    clock = SystemClock() if clock is None else clock
    url = db.database_url() if database_url is None else database_url
    _check_database_url(url)

    app = BookingApp(__name__)
    app.config.update(
        SECRET_KEY=_secret_key_from_env() if secret_key is None else secret_key,
        SESSION_COOKIE_HTTPONLY=True,  # JavaScript から読めない
        SESSION_COOKIE_SAMESITE="Lax",  # ほかのサイトからの送信には付かない
        # 印の期限はログインと同じにする（既定の1時間だと、開いたままの画面から予約できなくなる）
        WTF_CSRF_TIME_LIMIT=None,
    )
    CSRFProtect(app)

    # ない名前でも、同じだけ時間をかけてパスワードを調べるための、誰のものでもない値
    dummy_hash = generate_password_hash(secrets.token_hex())

    def connection() -> psycopg.Connection:
        """この通信で使う DB 接続。初めて使うときに開き、通信の終わりに閉じる。"""
        if "conn" not in g:
            g.conn = db.connect(url)
        return g.conn

    @app.teardown_appcontext
    def close_connection(_error) -> None:
        conn = g.pop("conn", None)
        if conn is not None:
            conn.close()

    def current_user() -> tuple[int, str] | None:
        """ログインしている人の（番号, 名前）。ログインしていなければ None。"""
        if "user_id" not in session:
            return None
        return connection().execute(
            "SELECT id, display_name FROM users WHERE id = %s", (session["user_id"],)
        ).fetchone()

    def today() -> date:
        return clock.now().astimezone(JST).date()

    def notices() -> list[str]:
        """できたことの知らせ。読み出すと消えるので、一度だけ出る（9.4）。"""
        texts = []
        for category, message in get_flashed_messages(with_categories=True):
            if category == _CHANGED:
                # 件名の長さには上限がなく、Cookie に入りきらないことがあるので、番号だけを覚えておく
                booking = own_booking(session["user_id"], int(message))
                if booking is None:
                    continue
                message = (
                    f"変更しました：{booking.room_name} {booking.date} "
                    f"{booking.start_time}〜{booking.end_time} {booking.title}"
                )
            texts.append(message)
        return texts

    def own_booking(user_id: int, booking_id: int) -> OwnBooking | None:
        """本人の予約。ない番号のときも、他人の予約のときも None。"""
        found = _own_bookings(connection(), user_id, clock.now(), booking_id=booking_id)
        return found[0] if found else None

    def not_found_page(user: tuple[int, str]):
        message = "予約が見つかりません"
        return render_template("error.html", user_name=user[1], message=message), 404

    def booking_page(
        user: tuple[int, str],
        booking_id: int,
        *,
        errors=(),
        sent: dict[str, str] | None = None,
        slots: dict | None = None,
        status: int = 200,
    ):
        """予約の画面。内容と状態は、いつも DB から読み直す。

        sent は、断ったときに入力を残すためのもの。slots は、埋まっていたときに見せる空き状況。
        """
        booking = own_booking(user[0], booking_id)
        if booking is None:
            return not_found_page(user)
        page = render_template(
            "booking.html",
            user_name=user[1],
            booking=booking,
            form=booking.form_values | (sent or {}),
            rooms=_rooms(connection()),
            start_times=START_TIMES,
            end_times=END_TIMES,
            slots=slots,
            notices=notices() if status == 200 else (),
            errors=errors,
        )
        return page, status

    def day_page(
        user: tuple[int, str], day: date, *, errors=(), form=None, status: int = 200
    ):
        """1日の空き状況と、予約の入力欄。form は、断ったときに入力を残すためのもの。"""
        rooms = _rooms(connection())
        page = render_template(
            "day.html",
            user_name=user[1],
            day=day,
            previous_day=day - timedelta(days=1),
            next_day=day + timedelta(days=1),
            rooms=rooms,
            rows=_slot_rows(connection(), rooms, day, user[0]),
            start_times=START_TIMES,
            end_times=END_TIMES,
            notices=notices() if request.method == "GET" else (),
            errors=errors,
            form=form or {},
        )
        return page, status

    @app.get("/login")
    def login():
        return render_template("login.html", error=None, login_name="")

    @app.post("/login")
    def log_in():
        session.clear()  # 前のログイン情報を消してから始める
        login_name = request.form.get("login_name", "")
        row = connection().execute(
            "SELECT id, password_hash FROM users WHERE login_name = %s", (login_name,)
        ).fetchone()
        user_id, password_hash = (None, dummy_hash) if row is None else row
        password_ok = check_password_hash(password_hash, request.form.get("password", ""))
        if user_id is None or not password_ok:
            # どちらが違うかは教えない
            error = "ログイン名かパスワードが違います"
            return render_template("login.html", error=error, login_name=login_name), 400
        session["user_id"] = user_id
        return redirect(url_for("show_day"), 303)

    @app.post("/logout")
    def log_out():
        session.clear()  # まだ出していない知らせも含めて、すべて消す
        return redirect(url_for("login"), 303)

    @app.get("/")
    def show_day():
        user = current_user()
        if user is None:
            return redirect(url_for("login"))
        if "date" not in request.args:
            return day_page(user, today())
        day = _parse_day(request.args["date"])
        if day is None:
            return day_page(user, today(), errors=[_BAD_DAY], status=400)
        return day_page(user, day)

    @app.post("/bookings")
    def create_booking():
        user = current_user()
        if user is None:
            return redirect(url_for("login"), 303)

        form = request.form
        day = _parse_day(form.get("date", ""))
        if day is None:
            return day_page(user, today(), errors=[_BAD_DAY], form=form, status=400)

        errors = []
        room = _find_room(_rooms(connection()), form.get("room_id", ""))
        if room is None:
            errors.append(_BAD_ROOM)
        start_at, end_at, time_errors = _parse_times(
            day, form.get("start_time", ""), form.get("end_time", "")
        )
        errors += time_errors
        if errors:
            return day_page(user, day, errors=errors, form=form, status=400)

        room_id, room_name = room
        try:
            service.book(
                connection(),
                clock,
                actor_id=user[0],
                room_id=room_id,
                start_at=start_at,
                end_at=end_at,
                title=form.get("title", ""),
            )
        except SlotTakenError as e:
            return day_page(user, day, errors=[str(e)], form=form, status=409)
        except BookingError as e:
            return day_page(user, day, errors=[str(e)], form=form, status=400)
        # 次に開く画面で一度だけ伝える。時刻は、上で読めることを確かめた入力をそのまま使う（24:00 も）
        flash(f"予約しました：{room_name} {form['start_time']}〜{form['end_time']}")
        return redirect(url_for("show_day", date=day.isoformat()), 303)

    @app.get("/my-bookings")
    def my_bookings():
        user = current_user()
        if user is None:
            return redirect(url_for("login"))
        bookings = _in_list_order(_own_bookings(connection(), user[0], clock.now()))
        return render_template(
            "my_bookings.html", user_name=user[1], bookings=bookings, notices=notices()
        )

    @app.get("/bookings/<int:booking_id>")
    def show_booking(booking_id: int):
        user = current_user()
        if user is None:
            return redirect(url_for("login"))
        return booking_page(user, booking_id)

    @app.post("/bookings/<int:booking_id>/change")
    def change_booking(booking_id: int):
        user = current_user()
        if user is None:
            return redirect(url_for("login"), 303)
        # 入力の間違いより先に調べる。他人の予約に、ほかの理由を返さないため（6章）
        booking = own_booking(user[0], booking_id)
        if booking is None:
            return not_found_page(user)

        # 会議中の画面からは、終了と件名しか送られない。足りない項目は、今の値で補って読む
        sent = {name: request.form[name] for name in booking.form_values if name in request.form}
        values = booking.form_values | sent
        errors = []
        room = _find_room(_rooms(connection()), values["room_id"])
        if room is None:
            errors.append(_BAD_ROOM)
        day = _parse_day(values["date"])
        if day is None:
            errors.append(_BAD_DAY)
        else:
            start_at, end_at, time_errors = _parse_times(
                day, values["start_time"], values["end_time"]
            )
            errors += time_errors
        if errors:
            return booking_page(user, booking_id, errors=errors, sent=sent, status=400)

        try:
            # 送られていない項目は None（変えない）にする
            service.change(
                connection(),
                clock,
                actor_id=user[0],
                booking_id=booking_id,
                room_id=room[0] if "room_id" in sent else None,
                start_at=start_at if sent.keys() & {"date", "start_time"} else None,
                end_at=end_at if sent.keys() & {"date", "end_time"} else None,
                title=sent.get("title"),
            )
        except BookingNotFoundError:
            return not_found_page(user)
        except SlotTakenError as e:
            # 移す先の部屋の、その日の最新の空き状況を見せる（3章）
            slots = {
                "day": day,
                "rooms": [room],
                "rows": _slot_rows(connection(), [room], day, user[0]),
            }
            return booking_page(
                user, booking_id, errors=[str(e)], sent=sent, slots=slots, status=409
            )
        except BookingError as e:
            return booking_page(user, booking_id, errors=[str(e)], sent=sent, status=400)
        flash(str(booking_id), _CHANGED)
        return redirect(url_for("show_booking", booking_id=booking_id), 303)

    @app.get("/bookings/<int:booking_id>/cancel")
    def confirm_cancel(booking_id: int):
        """取り消しの確認の画面。ここでは取り消さない。"""
        user = current_user()
        if user is None:
            return redirect(url_for("login"))
        booking = own_booking(user[0], booking_id)
        if booking is None:
            return not_found_page(user)
        try:
            # 取り消せない予約で確認を求めないため。送られたときは、service.cancel がもう一度調べる
            check_cancel(
                now=clock.now(),
                cancelled=booking.cancelled,
                start_at=booking.start_at,
                end_at=booking.end_at,
            )
        except BookingError as e:
            return booking_page(user, booking_id, errors=[str(e)], status=400)
        return render_template("cancel.html", user_name=user[1], booking=booking)

    @app.post("/bookings/<int:booking_id>/cancel")
    def cancel_booking(booking_id: int):
        user = current_user()
        if user is None:
            return redirect(url_for("login"), 303)
        try:
            service.cancel(connection(), clock, actor_id=user[0], booking_id=booking_id)
        except BookingNotFoundError:
            return not_found_page(user)
        except BookingError as e:
            return booking_page(user, booking_id, errors=[str(e)], status=400)
        flash("取り消しました")
        return redirect(url_for("my_bookings"), 303)

    @app.errorhandler(CSRFError)
    def bad_csrf_token(_error):
        message = "送信を確認できませんでした。画面を開き直して、もう一度送ってください"
        user = current_user()
        user_name = None if user is None else user[1]
        return render_template("error.html", user_name=user_name, message=message), 400

    @app.errorhandler(500)
    def unexpected_error(_error):
        return render_template("error.html", message="処理できませんでした"), 500

    return app


_BAD_DAY = "日付を選び直してください"
_BAD_ROOM = "会議室を選び直してください"
# 変更したことの知らせに付ける種類。中身は予約の番号
_CHANGED = "changed"


def _secret_key_from_env() -> str:
    load_dotenv()
    key = os.environ.get("SECRET_KEY")
    if not key:
        raise RuntimeError("SECRET_KEY が設定されていません（.env を確かめてください）")
    return key


def _check_database_url(url: str) -> None:
    """接続先の書き方を起動時に確かめる。元のエラーの文には接続先が入るので、見せない。"""
    try:
        conninfo_to_dict(url)
    except psycopg.Error:
        raise RuntimeError("DB の接続先の書き方が正しくありません") from None


def _parse_day(value: str) -> date | None:
    """「2027-01-15」の形の日付を読む。読めなければ None。"""
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    # 前後の日を計算できない、Python で扱える最初と最後の日も断る
    if day.isoformat() != value or day in (date.min, date.max):
        return None
    return day


def _parse_time(day: date, value: str, *, allow_24: bool = False) -> datetime | None:
    """「10:00」の形の時刻を、その日の日本時間として読む。読めなければ None。

    allow_24 のときだけ、24:00 を翌日の 0:00 として読む（設計書 12章）。
    """
    if allow_24 and value == "24:00":
        return datetime.combine(day + timedelta(days=1), time(0), tzinfo=JST)
    match = re.fullmatch(r"([0-9]{2}):([0-9]{2})", value)
    if match is None:
        return None
    try:
        return datetime.combine(day, time(int(match[1]), int(match[2])), tzinfo=JST)
    except ValueError:
        return None


def _parse_times(
    day: date, start_time: str, end_time: str
) -> tuple[datetime | None, datetime | None, list[str]]:
    """開始と終了を読み、（開始, 終了, 直してほしいこと）を返す。"""
    errors = []
    start_at = _parse_time(day, start_time)
    if start_at is None:
        errors.append("開始時刻を選び直してください")
    end_at = _parse_time(day, end_time, allow_24=True)
    if end_at is None:
        errors.append("終了時刻を選び直してください")
    return start_at, end_at, errors


def _find_room(rooms: list[tuple[int, str]], value: str) -> tuple[int, str] | None:
    """送られてきた番号の会議室。なければ None。"""
    return next((room for room in rooms if str(room[0]) == value), None)


def _own_bookings(
    conn: psycopg.Connection, user_id: int, now: datetime, *, booking_id: int | None = None
) -> list[OwnBooking]:
    """user_id 本人の予約を、開始の早い順に返す。booking_id を渡すと、その番号のものだけ。

    予約の内容を画面に出すときは、必ずここから読む。
    """
    rows = conn.execute(
        """
        SELECT b.id, b.room_id, r.name, b.start_at, b.end_at, b.title, b.status = 'cancelled'
        FROM bookings b JOIN rooms r ON r.id = b.room_id
        WHERE b.user_id = %(user_id)s
          AND (%(booking_id)s::numeric IS NULL OR b.id = %(booking_id)s::numeric)
        ORDER BY b.start_at, b.id
        """,
        {"user_id": user_id, "booking_id": booking_id},
    ).fetchall()
    return [
        OwnBooking(
            id=id_,
            room_id=room_id,
            room_name=room_name,
            start_at=start_at,
            end_at=end_at,
            title=title,
            cancelled=cancelled,
            state=booking_state(now=now, cancelled=cancelled, start_at=start_at, end_at=end_at),
        )
        for id_, room_id, room_name, start_at, end_at, title, cancelled in rows
    ]


def _in_list_order(bookings: list[OwnBooking]) -> list[OwnBooking]:
    """会議中とこれからの予約を近い順に、その後に、終わった予約と取り消し済みを新しい順に並べる。

    「近い」「新しい」は、開始時刻で比べる。
    """
    ordered = sorted(bookings, key=lambda b: b.start_at)
    active_states = {BookingState.UPCOMING, BookingState.IN_PROGRESS}
    active = [b for b in ordered if b.state in active_states]
    done = [b for b in ordered if b.state not in active_states]
    return active + done[::-1]


def _rooms(conn: psycopg.Connection) -> list[tuple[int, str]]:
    return conn.execute("SELECT id, name FROM rooms ORDER BY id").fetchall()


def _slot_rows(
    conn: psycopg.Connection, rooms: list[tuple[int, str]], day: date, user_id: int
) -> list[tuple[str, list[SlotCell]]]:
    """その日のすべての枠を、（開始時刻, 部屋ごとの枠）の並びで返す。

    予約の番号は、user_id の人のものだけを読む。他人の予約は、埋まっていることだけが分かる。
    """
    day_start = datetime.combine(day, time(0), tzinfo=JST)
    bookings = conn.execute(
        """
        SELECT room_id, start_at, end_at, CASE WHEN user_id = %s THEN id END FROM bookings
        WHERE status = 'active' AND start_at < %s AND end_at > %s
        """,
        (user_id, day_start + timedelta(days=1), day_start),
    ).fetchall()

    rows = []
    for i, label in enumerate(START_TIMES):
        slot_start = day_start + SLOT * i
        slot_end = slot_start + SLOT
        own_id_by_room = {
            room_id: own_id
            for room_id, start, end, own_id in bookings
            if start < slot_end and end > slot_start
        }
        cells = [
            SlotCell(room_id, room_id in own_id_by_room, own_id_by_room.get(room_id))
            for room_id, _ in rooms
        ]
        rows.append((label, cells))
    return rows
