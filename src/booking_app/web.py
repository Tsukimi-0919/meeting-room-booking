"""画面：ログイン・1日の空き状況・予約の作成。

- 誰の操作かは、ログイン情報（セッション）だけから決める。送られてきた利用者の番号は見ない（設計書 6章）
- 空き状況は、DB から部屋・時刻と「本人のものか」だけを読む。予約した人の番号・名前や件名は、
  そもそも読み出さない（6章・9.1）
- 管理者にも、今は一般の利用者と同じ画面を見せる
- 変更と取り消しの画面は、まだない（後の作業で作る）。処理は service.py の change と cancel にある
- HTML は templates/ のファイルで作る。拡張子が .html なので、文字は自動でエスケープされる
"""

from __future__ import annotations

import os
import re
import secrets
import traceback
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
from booking_app.errors import BookingError, SlotTakenError
from booking_app.rules import SLOT

_SLOT_MINUTES = SLOT // timedelta(minutes=1)
START_TIMES = [f"{m // 60:02}:{m % 60:02}" for m in range(0, 24 * 60, _SLOT_MINUTES)]
END_TIMES = START_TIMES[1:] + ["24:00"]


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

    def day_page(
        user: tuple[int, str], day: date, *, notices=(), errors=(), form=None, status: int = 200
    ):
        """1日の空き状況と、予約の入力欄。

        notices は、予約したことの知らせ。form は、断ったときに入力を残すためのもの。
        """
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
            notices=notices,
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

    @app.get("/")
    def show_day():
        user = current_user()
        if user is None:
            return redirect(url_for("login"))
        # 予約したことの知らせは、読み出すと消えるので、一度だけ出る（9.4）
        notices = get_flashed_messages()
        if "date" not in request.args:
            return day_page(user, today(), notices=notices)
        day = _parse_day(request.args["date"])
        if day is None:
            return day_page(user, today(), notices=notices, errors=[_BAD_DAY], status=400)
        return day_page(user, day, notices=notices)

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
        room = next((r for r in _rooms(connection()) if str(r[0]) == form.get("room_id")), None)
        if room is None:
            errors.append("会議室を選び直してください")
        start_at = _parse_time(day, form.get("start_time", ""))
        if start_at is None:
            errors.append("開始時刻を選び直してください")
        end_at = _parse_time(day, form.get("end_time", ""), allow_24=True)
        if end_at is None:
            errors.append("終了時刻を選び直してください")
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

    @app.errorhandler(CSRFError)
    def bad_csrf_token(_error):
        message = "送信を確認できませんでした。画面を開き直して、もう一度送ってください"
        return render_template("error.html", message=message), 400

    @app.errorhandler(500)
    def unexpected_error(_error):
        return render_template("error.html", message="処理できませんでした"), 500

    return app


_BAD_DAY = "日付を選び直してください"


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


def _rooms(conn: psycopg.Connection) -> list[tuple[int, str]]:
    return conn.execute("SELECT id, name FROM rooms ORDER BY id").fetchall()


def _slot_rows(
    conn: psycopg.Connection, rooms: list[tuple[int, str]], day: date, user_id: int
) -> list[tuple[str, list[tuple[int, bool | None]]]]:
    """その日のすべての枠を、（開始時刻, 部屋ごとの（部屋の番号, 予約））の並びで返す。

    予約は、user_id の人のものなら True、他人のものなら False、空いていれば None。
    """
    day_start = datetime.combine(day, time(0), tzinfo=JST)
    bookings = conn.execute(
        """
        SELECT room_id, start_at, end_at, user_id = %s AS is_mine FROM bookings
        WHERE status = 'active' AND start_at < %s AND end_at > %s
        """,
        (user_id, day_start + timedelta(days=1), day_start),
    ).fetchall()

    rows = []
    for i, label in enumerate(START_TIMES):
        slot_start = day_start + SLOT * i
        slot_end = slot_start + SLOT
        is_mine_by_room = {
            room_id: is_mine
            for room_id, start, end, is_mine in bookings
            if start < slot_end and end > slot_start
        }
        rows.append((label, [(room_id, is_mine_by_room.get(room_id)) for room_id, _ in rooms]))
    return rows
