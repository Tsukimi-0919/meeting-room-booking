"""画面の受入条件：ログイン・1日の空き状況・予約の作成（設計書 docs/design.md）

対象：9.1 の #1, #4, #5 と、3章 #2、6章（誰の操作かはログイン情報から判断する）、
      11章（ログイン、ほかのサイトから勝手に操作を送らせる攻撃＝CSRF への対策）。
      9.4 の #1, #2（自分の予約の見分け方と、予約したことの伝え方）。
      9.2 の #4, #15, #22, #23 は、画面から送ったときの受け取り方と伝え方だけ
      （決まりそのものは test_booking_create_rules.py で確かめる）。
入口：画面と同じ通り道（HTTP）で送る（9.3）。
時計：ふだんは試験日の前日 9:00。過去の日のテストだけ、試験日の7日後に進める。

画面との約束（設計書にないので、このテストで決めた案）：
- GET  /login                  ログイン画面
- POST /login                  login_name, password, csrf_token
- GET  /?date=2027-01-15       1日の空き状況。予約の入力欄も同じ画面に置く
- POST /bookings               room_id, date, start_time, end_time, title, csrf_token
- start_time と end_time は選ぶ形（select）。開始は 00:00〜23:30、終了は 00:30〜24:00 の30分ごと
- 空き状況の枠は、部屋ごとに 0:00 から30分ずつ48個。それぞれの要素に次の目印を付ける
    data-room-id="1" data-date="2027-01-15" data-start="10:00" data-status="taken"（空きは "free"）
  自分の予約の枠も "taken" で、枠の文字は、自分の予約が「あなたの予約」、他人の予約が「予約あり」
- 断る理由は、role="alert" を付けた要素に書く
- 「予約しました」と会議室・開始・終了は、role="status" を付けた要素に書く
- 入力の間違いは 400、埋まっているときは 409 を返す。ログインしていないときは /login へ移す
"""

from __future__ import annotations

import html
import json
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

import pytest
from werkzeug.security import generate_password_hash

from booking_app import create_app

# すべて、このテストの中だけで使う架空の値
PASSWORD_A = "fictional-password-a"
PASSWORD_B = "fictional-password-b"
SECRET_KEY = "fictional-secret-key-for-tests"

LOGIN_A = "test_user_a"
LOGIN_B = "test_user_b"
# 利用者A の、B に見えてはいけない情報（conftest.py の架空データ）
SECRETS_OF_A = {
    "名前": "テスト利用者A",
    "ログイン名": "test_user_a",
    "件名": "定例ミーティング（架空）",
}
# 利用者B の、A に見えてはいけない情報
SECRETS_OF_B = {
    "名前": "テスト利用者B",
    "ログイン名": "test_user_b",
    "件名": "読書会（架空）",
}
TITLE = "企画打ち合わせ（架空）"

ALL_STARTS = [f"{h:02}:{m:02}" for h in range(24) for m in (0, 30)]
ALL_ENDS = ALL_STARTS[1:] + ["24:00"]


# ---------------------------------------------------------------- 返ってきた HTML を読む部品


@dataclass
class Slot:
    room_id: int
    date: str
    start: str
    status: str
    text: str = ""


@dataclass
class Option:
    """選ぶ形の入力欄の、選択肢1つ。"""

    value: str | None  # 送られる値。書かれていなければ、画面の文字がそのまま送られる
    text: str = ""


@dataclass
class Page:
    """テストで見る部分だけを、HTML から取り出したもの。"""

    slots: list[Slot] = field(default_factory=list)
    alert: str = ""
    notice: str = ""  # 予約したことを伝える要素（role="status"）の文字
    inputs: dict[str, str] = field(default_factory=dict)  # 入力欄の名前 → 値
    options: dict[str, list[Option]] = field(default_factory=dict)  # 選ぶ形の入力欄の名前 → 選択肢
    text: str = ""


class _PageParser(HTMLParser):
    # 終わりのタグがない要素
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}

    def __init__(self) -> None:
        super().__init__()
        self.page = Page()
        # 今いる要素を、外側から順に並べたもの：(タグ, 枠, role の値)
        self._open: list[tuple[str, Slot | None, str]] = []
        self._select: list[Option] | None = None  # 今いる「選ぶ形の入力欄」の選択肢
        self._option: Option | None = None  # 今いる選択肢

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag in {"input", "select", "textarea"} and "name" in a:
            self.page.inputs[a["name"]] = a.get("value", "")
        if tag == "select":
            self._select = self.page.options.setdefault(a.get("name", ""), [])
        if tag == "option" and self._select is not None:
            self._option = Option(a.get("value"))
            self._select.append(self._option)
        slot = None
        if "data-status" in a:
            slot = Slot(int(a["data-room-id"]), a["data-date"], a["data-start"], a["data-status"])
            self.page.slots.append(slot)
        if tag not in self.VOID:
            self._open.append((tag, slot, a.get("role", "")))

    def handle_endtag(self, tag):
        if tag in {"option", "select"}:
            self._option = None
        if tag == "select":
            self._select = None
        for i in range(len(self._open) - 1, -1, -1):
            if self._open[i][0] == tag:
                del self._open[i:]
                return

    def handle_data(self, data):
        if any(tag in {"script", "style"} for tag, _, _ in self._open):
            return
        self.page.text += data
        if self._option is not None:
            self._option.text += data
        if any(role == "alert" for _, _, role in self._open):
            self.page.alert += data
        if any(role == "status" for _, _, role in self._open):
            self.page.notice += data
        for _, slot, _ in self._open:
            if slot is not None:
                slot.text += data


def read_page(response) -> Page:
    parser = _PageParser()
    parser.feed(response.get_data(as_text=True))
    parser.close()
    parser.page.alert = parser.page.alert.strip()
    parser.page.notice = parser.page.notice.strip()
    return parser.page


# ---------------------------------------------------------------- 操作と確認の部品


@pytest.fixture
def app(env):
    """テスト用の時計・DB・鍵を渡したアプリ。利用者A・B に架空のパスワードを付けておく。"""
    for user_id, password in [(env.user_a, PASSWORD_A), (env.user_b, PASSWORD_B)]:
        env.conn.execute(
            "UPDATE users SET password_hash = %s WHERE id = %s",
            (generate_password_hash(password), user_id),
        )
    app = create_app(clock=env.clock, database_url=env.url, secret_key=SECRET_KEY)
    app.testing = True  # アプリの中のエラーを、500 の画面にせず、そのままテストに伝える
    return app


@pytest.fixture
def anonymous(app):
    """ログインしていないブラウザ。"""
    return app.test_client()


def csrf_token(client, path: str) -> str:
    """画面を開き、入力欄に埋め込まれた印（CSRF トークン）を読む。"""
    response = client.get(path)
    assert response.status_code == 200
    token = read_page(response).inputs.get("csrf_token")
    assert token, f"{path} の画面に csrf_token がありません"
    return token


def log_in(client, login_name: str, password: str):
    return client.post(
        "/login",
        data={
            "login_name": login_name,
            "password": password,
            "csrf_token": csrf_token(client, "/login"),
        },
    )


@pytest.fixture
def as_b(app, env):
    """利用者B としてログインしたブラウザ。"""
    client = app.test_client()
    log_in(client, LOGIN_B, PASSWORD_B)
    assert client.get(availability_path(env)).status_code == 200, "B でログインできていません"
    return client


@pytest.fixture
def as_a(app, env):
    """利用者A としてログインしたブラウザ。"""
    client = app.test_client()
    log_in(client, LOGIN_A, PASSWORD_A)
    assert client.get(availability_path(env)).status_code == 200, "A でログインできていません"
    return client


def test_day(env) -> str:
    return env.at(0).date().isoformat()


test_day.__test__ = False  # 名前が test で始まるが、テストではない


def availability_path(env) -> str:
    return f"/?date={test_day(env)}"


def booking_form(env, **changes) -> dict:
    """会議室A 10:00〜11:00 の正しい入力。変えたい項目だけを渡す。"""
    return {
        "room_id": str(env.room_a),
        "date": test_day(env),
        "start_time": "10:00",
        "end_time": "11:00",
        "title": TITLE,
    } | changes


def send_booking(client, env, *, path: str = "/bookings", **changes):
    """空き状況の画面を開き、正しい印を付けて予約を送る。"""
    token = csrf_token(client, availability_path(env))
    return client.post(path, data=booking_form(env, **changes) | {"csrf_token": token})


def all_bookings(env) -> list[tuple]:
    return env.conn.execute(
        "SELECT id, room_id, user_id, title, start_at, end_at, status FROM bookings ORDER BY id"
    ).fetchall()


def assert_room_slots(page: Page, env, room_id: int, taken: set[str]) -> None:
    """その部屋の試験日の48枠がそろっていて、taken の枠だけが埋まっていること。"""
    slots = [s for s in page.slots if s.room_id == room_id]
    assert [s.start for s in slots] == ALL_STARTS
    assert {s.date for s in slots} == {test_day(env)}
    assert {s.start: s.status for s in slots} == {
        start: "taken" if start in taken else "free" for start in ALL_STARTS
    }
    # 目印だけでなく、画面の文字でも見分けられること
    taken_texts = {s.text.strip() for s in slots if s.status == "taken"}
    free_texts = {s.text.strip() for s in slots if s.status == "free"}
    assert "" not in taken_texts, "埋まっている枠に、何も書かれていません"
    assert not taken_texts & free_texts, "埋まっている枠と空いている枠の文字が同じです"


def assert_no_secrets_of_a(response) -> None:
    """画面に見える部分だけでなく、返ってきたデータ全体に A の情報がないこと。"""
    assert_no_secrets(response, "A", SECRETS_OF_A)


def assert_no_secrets(response, owner: str, secrets: dict[str, str]) -> None:
    raw = str(response.headers) + response.get_data(as_text=True)
    for label, secret in secrets.items():
        # HTML や JavaScript のデータとして、別の書き方で入っている場合も見つける
        escaped = json.dumps(secret)[1:-1]
        found = secret in raw or secret in html.unescape(raw) or escaped.lower() in raw.lower()
        assert not found, f"返ってきたデータに、{owner} の{label}が入っています"


def assert_asked_to_log_in(client, response) -> None:
    """空き状況を返さずにログイン画面へ移し、移った先にログインの入力欄があること。"""
    assert response.status_code in (302, 303)
    assert urlsplit(response.location).path == "/login"
    assert read_page(response).slots == []
    assert_no_secrets_of_a(response)

    login = client.get(response.location)
    assert login.status_code == 200
    page = read_page(login)
    assert {"login_name", "password"} <= page.inputs.keys()
    assert page.slots == []
    assert_no_secrets_of_a(login)


# ---------------------------------------------------------------- 空き状況（9.1 #1, #4, #5）


def assert_shows_only_taken_slots(as_b, env) -> None:
    response = as_b.get(availability_path(env))

    # 先に、正しい空き状況の画面が返ったことを確かめる（エラーの画面で合格にしない）
    assert response.status_code == 200
    page = read_page(response)
    assert "会議室A" in page.text and "会議室B" in page.text
    assert_room_slots(page, env, env.room_a, taken={"10:00", "10:30"})
    assert_room_slots(page, env, env.room_b, taken=set())

    assert_no_secrets_of_a(response)


def test_9_1_01_他人の予約は埋まっていることだけが分かる(env, base_booking, as_b):
    """9.1 #1：B で空き状況を見る → 埋まっている枠は分かるが、A の名前・ログイン名・件名はない"""
    assert_shows_only_taken_slots(as_b, env)


def test_9_1_04_過去の日も見られるが他人の情報はない(env, base_booking, as_b):
    """9.1 #4：過去の日の空き状況を見る → 見られるが、A の名前・ログイン名・件名はない"""
    env.clock.set(env.at(9, 0, day_offset=7))

    assert_shows_only_taken_slots(as_b, env)


def test_9_1_05_ログインしていないと空き状況は見えない(env, base_booking, anonymous):
    """9.1 #5：ログインせずに空き状況を取得する → 返らず、ログインを求められる"""
    response = anonymous.get(availability_path(env))

    assert_asked_to_log_in(anonymous, response)


def test_9_1_05_関連_ログインしていないと予約を送っても作られない(env, anonymous):
    """9.1 #5 に関連：ログインせずに予約を送る → 作られず、ログインを求められる
    （印は正しいものを付ける。CSRF 対策で断られただけ、を合格にしないため）"""
    token = csrf_token(anonymous, "/login")

    response = anonymous.post("/bookings", data=booking_form(env) | {"csrf_token": token})

    assert all_bookings(env) == []
    assert_asked_to_log_in(anonymous, response)


# ---------------------------------------------------------------- 自分の予約の見分け方（9.4 #1）


@pytest.fixture
def bookings_of_a_and_b(env, base_booking) -> None:
    """A：会議室A 10:00〜11:00 と 会議室B 13:00〜14:00 ／ B：会議室A 13:00〜14:00
    同じ時刻に、別の部屋で A と B の予約を置く（時刻だけで見分ける間違いを見つけるため）"""
    for room_id, user_id, title in [
        (env.room_b, env.user_a, SECRETS_OF_A["件名"]),
        (env.room_a, env.user_b, SECRETS_OF_B["件名"]),
    ]:
        env.insert_booking(
            room_id=room_id,
            user_id=user_id,
            start_at=env.at(13, 0),
            end_at=env.at(14, 0),
            title=title,
        )


def assert_slot_texts(env, response, *, text_for_a: str, text_for_b: str) -> None:
    """A の予約の枠には text_for_a、B の予約の枠には text_for_b だけが出ていること。"""
    assert response.status_code == 200
    page = read_page(response)
    assert_room_slots(page, env, env.room_a, taken={"10:00", "10:30", "13:00", "13:30"})
    assert_room_slots(page, env, env.room_b, taken={"13:00", "13:30"})
    assert {(s.room_id, s.start): s.text.strip() for s in page.slots if s.status == "taken"} == {
        (env.room_a, "10:00"): text_for_a,
        (env.room_a, "10:30"): text_for_a,
        (env.room_b, "13:00"): text_for_a,
        (env.room_b, "13:30"): text_for_a,
        (env.room_a, "13:00"): text_for_b,
        (env.room_a, "13:30"): text_for_b,
    }


def test_9_4_01_自分の予約と他人の予約を見分けられる(env, bookings_of_a_and_b, as_b):
    """9.4 #1：B で見る → B の枠は「あなたの予約」、A の枠は「予約あり」。A の名前・ログイン名・件名はない"""
    response = as_b.get(availability_path(env))

    assert_slot_texts(env, response, text_for_a="予約あり", text_for_b="あなたの予約")
    assert_no_secrets_of_a(response)


def test_9_4_01_別の人でログインすると逆に見える(env, bookings_of_a_and_b, as_a):
    """9.4 #1：同じ予約を A で見る → A の枠は「あなたの予約」、B の枠は「予約あり」。B の情報はない"""
    response = as_a.get(availability_path(env))

    assert_slot_texts(env, response, text_for_a="あなたの予約", text_for_b="予約あり")
    assert_no_secrets(response, "B", SECRETS_OF_B)


# ---------------------------------------------------------------- ログイン（11章）


def test_ログイン_正しければ入れる(env, anonymous):
    """名前とパスワードが正しい → 空き状況の画面へ移り、見られるようになる"""
    response = log_in(anonymous, LOGIN_B, PASSWORD_B)

    assert response.status_code in (302, 303)
    assert urlsplit(response.location).path == "/"
    after = anonymous.get(availability_path(env))
    assert after.status_code == 200
    assert_room_slots(read_page(after), env, env.room_a, taken=set())


def test_ログイン_違えば入れずどちらが違うかは教えない(env, app):
    """パスワードだけが違う・名前がない → どちらも入れず、返ってくる画面も同じ"""
    results = []
    for login_name, password in [
        (LOGIN_B, "wrong-password"),
        (LOGIN_B, PASSWORD_A),  # ほかの利用者のパスワード
        ("no_such_user", PASSWORD_B),
    ]:
        client = app.test_client()
        response = log_in(client, login_name, password)

        page = read_page(response)
        assert response.status_code == 400
        assert page.alert, "入れなかったことが伝えられていません"
        assert {"login_name", "password"} <= page.inputs.keys()
        assert_asked_to_log_in(client, client.get(availability_path(env)))

        # 毎回変わる印と、自分で入力した名前は、違っていてよい
        body = response.get_data(as_text=True)
        body = body.replace(page.inputs.get("csrf_token") or "\0", "[印]").replace(login_name, "[名前]")
        results.append((page.alert.replace(login_name, "[名前]"), body))

    assert results[0] == results[1] == results[2]


# ---------------------------------------------------------------- 予約の作成（6章・12章）


def assert_created_as_b(env, response) -> None:
    """会議室A 10:00〜11:00 の予約が、B の名義で1件だけ作られたこと。"""
    rows = all_bookings(env)
    assert [r[1:] for r in rows] == [
        (env.room_a, env.user_b, TITLE, env.at(10, 0), env.at(11, 0), "active")
    ]
    assert response.status_code in (302, 303)


def test_予約を送ると本人の名義で作られる(env, as_b):
    """画面から予約を送る → 作られ、予約した人は B になる。その日の空き状況に戻り、枠が埋まっている"""
    response = send_booking(as_b, env)

    assert_created_as_b(env, response)
    location = urlsplit(response.location)
    assert location.path == "/"
    assert parse_qs(location.query)["date"] == [test_day(env)]
    after = as_b.get(response.location)
    assert after.status_code == 200
    assert_room_slots(read_page(after), env, env.room_a, taken={"10:00", "10:30"})


def test_他人の番号を混ぜて送っても本人の予約になる(env, as_b):
    """6章：A の番号や名前を「予約した人」として混ぜて送る → B の予約になる"""
    a = str(env.user_a)
    response = send_booking(
        as_b,
        env,
        path=f"/bookings?user_id={a}&actor_id={a}",
        user_id=a,
        actor_id=a,
        booked_by=a,
        login_name="test_user_a",
    )

    assert_created_as_b(env, response)


@pytest.mark.parametrize("value", [
    pytest.param("", id="空"),
    pytest.param("abc", id="文字"),
    pytest.param("25:00", id="ない時"),
    pytest.param("10:99", id="ない分"),
])
@pytest.mark.parametrize(("name", "label", "other_label"), [
    pytest.param("start_time", "開始", "終了", id="開始"),
    pytest.param("end_time", "終了", "開始", id="終了"),
])
def test_時刻として読めない入力は断り直すところを伝える(env, as_b, name, label, other_label, value):
    """開始・終了が空、または時刻として読めない → 断り、直すほうの項目を伝える。予約は増えない"""
    response = send_booking(as_b, env, **{name: value})

    assert all_bookings(env) == []
    assert response.status_code == 400
    alert = read_page(response).alert
    assert label in alert
    assert other_label not in alert, "間違っていない項目まで、直すように書かれています"


def test_開始と終了は30分ごとの選択肢から選ぶ(env, as_b):
    """開始は 00:00〜23:30、終了は 00:30〜24:00 から選ぶ。画面の文字と、送られる値が同じ"""
    page = read_page(as_b.get(availability_path(env)))

    for name, expected in [("start_time", ALL_STARTS), ("end_time", ALL_ENDS)]:
        assert name in page.options, f"{name} が選ぶ形（select）になっていません"
        options = page.options[name]
        assert [o.text.strip() for o in options] == expected
        assert [o.text.strip() if o.value is None else o.value for o in options] == expected


def test_9_2_15_画面から24時終了の予約を送れる(env, as_b):
    """9.2 #15：開始 23:30・終了 24:00 を送る → 23:30〜24:00（翌日の 0:00）の予約が作られる"""
    response = send_booking(as_b, env, start_time="23:30", end_time="24:00")

    assert [r[1:] for r in all_bookings(env)] == [
        (env.room_a, env.user_b, TITLE, env.at(23, 30), env.at(0, 0, day_offset=1), "active")
    ]
    assert response.status_code in (302, 303)
    after = as_b.get(response.location)
    assert after.status_code == 200
    assert_room_slots(read_page(after), env, env.room_a, taken={"23:30"})


def test_9_2_22_件名が空なら断り件名を直すことを伝える(env, as_b):
    """9.2 #22：件名を空で送る → 断り、件名を直すことを伝える。予約は増えない"""
    response = send_booking(as_b, env, title="")

    assert all_bookings(env) == []
    assert response.status_code == 400
    alert = read_page(response).alert
    assert "件名" in alert
    assert "開始" not in alert and "終了" not in alert, "間違っていない項目まで、直すように書かれています"


def test_9_2_04_もう終わった枠なら断り終わっていることを伝える(env, as_b):
    """9.2 #4：10:30 ちょうどに、10:00 開始の予約を送る
    → 断り、開始時刻の枠がもう終わっていることを伝える。予約は増えない"""
    env.clock.set(env.at(10, 30))

    response = send_booking(as_b, env)

    assert all_bookings(env) == []
    assert response.status_code == 400
    alert = read_page(response).alert
    assert "開始時刻" in alert
    assert "枠" in alert and "終わっ" in alert, "開始時刻の枠が終わっていることが伝えられていません"


def test_9_2_23_画面から今やっている枠を途中からでも予約できる(env, as_b):
    """9.2 #23：10:01 に、10:00 開始の予約を送る → 予約できる"""
    env.clock.set(env.at(10, 1))

    response = send_booking(as_b, env)

    assert_created_as_b(env, response)


# ---------------------------------------------------------------- 予約したことの伝え方（9.4 #2）

BOOKED = "予約しました"


@pytest.mark.parametrize(
    ("room_name", "other_room_name", "start_time", "end_time"),
    [
        pytest.param("会議室A", "会議室B", "10:00", "11:00", id="ふつうの予約"),
        pytest.param("会議室B", "会議室A", "23:30", "24:00", id="24時終了"),
    ],
)
def test_9_4_02_予約した後に一度だけ予約の内容を伝える(
    env, as_b, room_name, other_room_name, start_time, end_time
):
    """9.4 #2：予約する → 「予約しました」と、会議室・開始・終了が出る。画面を開き直すと、もう出ない"""
    room_id = {"会議室A": env.room_a, "会議室B": env.room_b}[room_name]
    response = send_booking(
        as_b, env, room_id=str(room_id), start_time=start_time, end_time=end_time
    )
    assert len(all_bookings(env)) == 1
    assert response.status_code in (302, 303)

    first = as_b.get(response.location)
    assert first.status_code == 200
    notice = read_page(first).notice
    assert BOOKED in notice
    assert room_name in notice and other_room_name not in notice
    assert start_time in notice and end_time in notice
    assert notice.index(start_time) < notice.index(end_time), "開始と終了の順が逆です"

    again = as_b.get(response.location)
    assert again.status_code == 200
    assert_room_slots(read_page(again), env, room_id, taken=slots_between(start_time, end_time))
    assert BOOKED not in again.get_data(as_text=True)


def slots_between(start_time: str, end_time: str) -> set[str]:
    return {start for start in ALL_STARTS if start_time <= start < end_time}


@pytest.mark.parametrize("reason", ["件名が空", "もう終わった枠", "埋まっている枠"])
def test_9_4_02_断られたときは予約しましたと出さない(env, as_b, reason):
    """9.4 #2 に関連：断られた → 返ってきた画面にも、その後に開いた画面にも「予約しました」は出ない"""
    changes = {}
    if reason == "件名が空":
        changes = {"title": ""}
    elif reason == "もう終わった枠":
        env.clock.set(env.at(10, 30))
    else:
        env.insert_booking(
            room_id=env.room_a,
            user_id=env.user_a,
            start_at=env.at(10, 0),
            end_at=env.at(11, 0),
            title=SECRETS_OF_A["件名"],
        )
    before = all_bookings(env)

    response = send_booking(as_b, env, **changes)

    assert all_bookings(env) == before
    assert response.status_code == (409 if reason == "埋まっている枠" else 400)
    assert read_page(response).alert
    assert BOOKED not in response.get_data(as_text=True)
    after = as_b.get(availability_path(env))
    assert after.status_code == 200
    assert BOOKED not in after.get_data(as_text=True)


def test_3章_埋まっている枠は断り最新の空き状況を見せる(env, as_b):
    """3章 #2：空いて見えた枠に送ったが、その間に埋まっていた
    → 断り、同じ日のその部屋の最新の空き状況を見せる。A の情報は見せない"""
    token = csrf_token(as_b, availability_path(env))  # B が画面を開いたときは、まだ空いている
    for start_at, end_at in [
        (env.at(10, 0), env.at(11, 0)),
        (env.at(13, 0), env.at(13, 30)),  # 送った枠以外も最新になっているか
        (env.at(15, 0, day_offset=1), env.at(16, 0, day_offset=1)),  # 別の日は混ざらないか
    ]:
        env.insert_booking(
            room_id=env.room_a,
            user_id=env.user_a,
            start_at=start_at,
            end_at=end_at,
            title=SECRETS_OF_A["件名"],
        )
    before = all_bookings(env)

    response = as_b.post("/bookings", data=booking_form(env) | {"csrf_token": token})

    assert all_bookings(env) == before
    assert response.status_code == 409
    page = read_page(response)
    assert "埋まっています" in page.alert
    assert_room_slots(page, env, env.room_a, taken={"10:00", "10:30", "13:00"})
    assert_no_secrets_of_a(response)


# ---------------------------------------------------------------- CSRF 対策（11章）


@pytest.mark.parametrize("kind", ["印がない", "でたらめな印", "別のブラウザの印"])
def test_CSRF_正しい印のない予約は断る(env, app, as_b, kind):
    """ログインしていても、正しい印のない予約の送信は断る。同じ内容でも、正しい印を付ければ通る"""
    good_token = csrf_token(as_b, availability_path(env))
    bad = {
        "印がない": {},
        "でたらめな印": {"csrf_token": "not-a-valid-token"},
        "別のブラウザの印": {"csrf_token": csrf_token(app.test_client(), "/login")},
    }[kind]

    response = as_b.post("/bookings", data=booking_form(env) | bad)

    assert response.status_code == 400
    assert all_bookings(env) == []

    # 断られた理由が印だけだったことを確かめる
    response = as_b.post("/bookings", data=booking_form(env) | {"csrf_token": good_token})
    assert_created_as_b(env, response)
