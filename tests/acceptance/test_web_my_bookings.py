"""画面の受入条件：自分の予約・変更・取り消し・ログアウト（設計書 docs/design.md v1.4）

対象：9.4 の #3〜#7、9.1 の #2, #3, #6（番号を直接送る・開く）、3章 #2（変更のとき）、11章（CSRF 対策）。
      変更と取り消しの決まりそのものは test_change_cancel_rules.py で確かめる。
      ここでは、画面から送ったときの受け取り方と伝え方を確かめる。
入口：画面と同じ通り道（HTTP）で送る（9.3）。
時計：ふだんは試験日の前日 9:00（開始前）。会議中や終わった後のテストだけ進める。

画面との約束（設計書にないので、このテストで決めた案。test_web_booking.py の約束に足すもの）：
- GET  /my-bookings             自分の予約の一覧。空き状況の画面から、リンクで開ける
- GET  /bookings/<番号>         予約の画面。変更の入力欄も同じ画面に置く
- POST /bookings/<番号>/change  変更する。room_id, date, start_time, end_time, title, csrf_token
                                （会議中の画面の入力欄は end_time と title だけ。送られない項目は変えない）
- GET  /bookings/<番号>/cancel  取り消しの確認の画面。予約の画面から、リンクで開く
- POST /bookings/<番号>/cancel  取り消す。csrf_token
- POST /logout                  ログアウトする。csrf_token。ログイン中のどの画面にも、送るボタンを置く
- 空き状況の「あなたの予約」の枠の中に、予約の画面へのリンクを置く
- 一覧の予約1件ごとの要素に data-booking-id="番号" を付け、その中に、会議室・日付・開始・終了・件名・
  予約の画面へのリンクと、今の状態を書いた要素（data-state="upcoming / in_progress / ended / cancelled"）を置く
- 予約の画面にも、今の状態を書いた要素（data-state）を1つ置く
- 日付は 2027-01-15、時刻は 10:00 の形で書く。翌日の 0:00 に終わる予約の終了は 24:00 と書く
- 変更・取り消しができたら別の画面へ移し、role="status" の要素で一度だけ伝える
- 他人の予約と、ない番号は 404。埋まっているときは 409。それ以外の断る理由は 400
"""

from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urlsplit

import pytest

# 使っていないように見える app, anonymous, as_b は、pytest が名前で探す準備（fixture）
from test_web_booking import (  # noqa: F401
    LOGIN_B,
    PASSWORD_B,
    SECRETS_OF_A,
    SECRETS_OF_B,
    all_bookings,
    anonymous,
    app,
    as_b,
    assert_asked_to_log_in,
    assert_no_secrets,
    assert_no_secrets_of_a,
    assert_room_slots,
    availability_path,
    csrf_token,
    log_in,
    read_page,
    test_day,
)

TITLE_B = SECRETS_OF_B["件名"]
NEW_TITLE = "企画打ち合わせ（架空）"
CHANGED = "変更しました"
CANCELLED = "取り消しました"
MY_BOOKINGS = "/my-bookings"
NO_SUCH_BOOKING = 999_999
# A の予約の番号。返ってきたデータの中で、ほかの数字と見分けられるように、目立つ番号にする
ID_OF_A = 7_654_321


def booking_path(booking_id: int) -> str:
    return f"/bookings/{booking_id}"


def change_path(booking_id: int) -> str:
    return f"/bookings/{booking_id}/change"


def cancel_path(booking_id: int) -> str:
    return f"/bookings/{booking_id}/cancel"


# ---------------------------------------------------------------- 返ってきた HTML を読む部品


@dataclass
class Node:
    """HTML の要素1つ。"""

    tag: str
    attrs: dict[str, str]
    children: list[Node | str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "".join(c if isinstance(c, str) else c.text for c in self.children)

    def all(self, *tags: str, attr: str | None = None) -> list[Node]:
        """中にある要素を、上から順に返す。tags を渡さなければ、どのタグでもよい。"""
        found = []
        for child in self.children:
            if isinstance(child, Node):
                if (not tags or child.tag in tags) and (attr is None or attr in child.attrs):
                    found.append(child)
                found += child.all(*tags, attr=attr)
        return found


class _TreeParser(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}

    def __init__(self) -> None:
        super().__init__()
        self.root = Node("", {})
        self._open = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, {k: v or "" for k, v in attrs})
        self._open[-1].children.append(node)
        if tag not in self.VOID:
            self._open.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self._open) - 1, 0, -1):
            if self._open[i].tag == tag:
                del self._open[i:]
                return

    def handle_data(self, data):
        self._open[-1].children.append(data)


def read_tree(response) -> Node:
    parser = _TreeParser()
    parser.feed(response.get_data(as_text=True))
    parser.close()
    return parser.root


def open_page(client, path: str) -> Node:
    response = client.get(path)
    assert response.status_code == 200, f"{path} が開けません"
    return read_tree(response)


def links_to(node: Node, path: str) -> list[Node]:
    return [a for a in node.all("a", attr="href") if urlsplit(a.attrs["href"]).path == path]


def form_values(tree: Node, path: str) -> dict[str, str] | None:
    """path へ POST で送る入力欄の、名前 → 今入っている値。なければ None。

    ブラウザが送らない、使えない状態（disabled）の入力欄は含めない。
    """
    forms = [
        f
        for f in tree.all("form")
        if f.attrs.get("method", "").lower() == "post"
        and urlsplit(f.attrs.get("action", "")).path == path
    ]
    if not forms:
        return None
    assert len(forms) == 1, f"{path} へ送る入力欄が、2つ以上あります"
    assert forms[0].all("button") or [
        i for i in forms[0].all("input") if i.attrs.get("type") == "submit"
    ], f"{path} へ送るボタンがありません"

    values = {}
    for item in forms[0].all("input", "select", "textarea", attr="name"):
        if "disabled" in item.attrs:
            continue
        if item.tag == "select":
            options = item.all("option")
            chosen = [o for o in options if "selected" in o.attrs]
            assert len(chosen) <= 1, "選ばれている選択肢が、2つ以上あります"
            # どれも選ばれていなければ、ブラウザは最初の選択肢を選ぶ
            option = (chosen or options)[0]
            value = option.attrs.get("value", option.text.strip())
        elif item.tag == "textarea":
            value = item.text
        else:
            value = item.attrs.get("value", "")
        values[item.attrs["name"]] = value
    return values


def inputs_of(tree: Node, path: str) -> dict[str, str] | None:
    """CSRF の印を除いた、入力欄の名前 → 値。"""
    values = form_values(tree, path)
    if values is None:
        return None
    assert values.pop("csrf_token", ""), f"{path} へ送る入力欄に csrf_token がありません"
    return values


def state_of(node: Node) -> tuple[str, str]:
    """今の状態の（目印, 画面の文字）。"""
    states = node.all(attr="data-state")
    assert len(states) == 1, "今の状態を書いた要素が、1つではありません"
    return states[0].attrs["data-state"], states[0].text.strip()


# ---------------------------------------------------------------- 準備と操作の部品


def insert(
    env, user_id: int, *, room_id=None, start=(10, 0), end=(11, 0), day=0, title=None, status="active"
) -> int:
    """予約を直接入れる。終了の (24, 0) は、翌日の 0:00 とする。"""
    if title is None:
        title = SECRETS_OF_A["件名"] if user_id == env.user_a else TITLE_B
    return env.insert_booking(
        room_id=env.room_a if room_id is None else room_id,
        user_id=user_id,
        start_at=env.at(*start, day_offset=day),
        end_at=env.at(0, 0, day_offset=day + 1) if end == (24, 0) else env.at(*end, day_offset=day),
        title=title,
        status=status,
    )


def insert_of_a(env, **options) -> int:
    """A の予約を、目立つ番号で入れる。"""
    booking_id = insert(env, env.user_a, **options)
    env.conn.execute("UPDATE bookings SET id = %s WHERE id = %s", (ID_OF_A, booking_id))
    return ID_OF_A


@pytest.fixture
def booking_of_b(env) -> int:
    """B の、会議室A 10:00〜11:00 の予約。"""
    return insert(env, env.user_b)


def day_text(env, day_offset: int = 0) -> str:
    return env.at(0, day_offset=day_offset).date().isoformat()


def original_inputs(env) -> dict[str, str]:
    """booking_of_b の変更画面に、初めに入っているはずの値。"""
    return {
        "room_id": str(env.room_a),
        "date": day_text(env),
        "start_time": "10:00",
        "end_time": "11:00",
        "title": TITLE_B,
    }


def new_inputs(env) -> dict[str, str]:
    """すべての項目が original_inputs と違う、正しい入力。"""
    return {
        "room_id": str(env.room_b),
        "date": day_text(env, 1),
        "start_time": "14:00",
        "end_time": "15:30",
        "title": NEW_TITLE,
    }


def send_form(client, page_path: str, form_path: str, changes: dict[str, str] | None = None):
    """画面を開き、入力欄のうち changes の項目だけを直して送る。画面にない項目も足して送る。"""
    values = form_values(open_page(client, page_path), form_path)
    assert values is not None, f"{page_path} の画面に、{form_path} へ送る入力欄がありません"
    return client.post(form_path, data=values | (changes or {}))


def send_change(client, booking_id: int, changes: dict[str, str]):
    return send_form(client, booking_path(booking_id), change_path(booking_id), changes)


def send_cancel(client, booking_id: int):
    return send_form(client, cancel_path(booking_id), cancel_path(booking_id))


def row(env, booking_id: int) -> tuple:
    """予約の（部屋, 予約した人, 件名, 開始, 終了, 状態）。"""
    return next(r[1:] for r in all_bookings(env) if r[0] == booking_id)


def assert_told_once(client, response, message: str, *contents: str) -> None:
    """別の画面へ移り、そこで message と内容を伝えること。開き直すと、もう出ないこと。"""
    assert response.status_code in (302, 303)

    first = client.get(response.location)
    assert first.status_code == 200
    notice = read_page(first).notice
    assert message in notice
    for content in contents:
        assert content in notice

    again = client.get(response.location)
    assert again.status_code == 200
    assert message not in again.get_data(as_text=True)


def assert_refused(client, env, response, *reasons: str, status: int = 400) -> None:
    """断られ、理由が出ること。できたという知らせが、その画面にも、次の画面にも出ないこと。"""
    assert response.status_code == status
    alert = read_page(response).alert
    for reason in reasons:
        assert reason in alert
    after = client.get(availability_path(env))
    assert after.status_code == 200
    for page in (response, after):
        assert CHANGED not in page.get_data(as_text=True)
        assert CANCELLED not in page.get_data(as_text=True)


# ---------------------------------------------------------------- 空き状況から開く（9.4 #3）


def test_9_4_03_自分の枠からだけ予約の画面を開ける(env, as_b, booking_of_b):
    """9.4 #3：「あなたの予約」を押す → その予約の画面が開き、変更と取り消しを選べる。
    A の「予約あり」は押せず、A の予約の番号も、返ってきたデータにない"""
    insert_of_a(env, room_id=env.room_b)  # 同じ時刻の、別の部屋
    other = insert(env, env.user_b, room_id=env.room_b, start=(13, 0), end=(14, 0))

    response = as_b.get(availability_path(env))

    assert response.status_code == 200
    slots = {
        (int(s.attrs["data-room-id"]), s.attrs["data-start"]): s
        for s in read_tree(response).all(attr="data-status")
    }
    for room_id, start, booking_id in [
        (env.room_a, "10:00", booking_of_b),
        (env.room_a, "10:30", booking_of_b),
        (env.room_b, "13:00", other),
        (env.room_b, "13:30", other),
    ]:
        links = links_to(slots[room_id, start], booking_path(booking_id))
        assert [a.text.strip() for a in links] == ["あなたの予約"]
    for start in ("10:00", "10:30"):
        slot = slots[env.room_b, start]
        assert slot.text.strip() == "予約あり"
        assert slot.all("a", "button", "form", "input") == [], "A の枠が押せます"
    assert str(ID_OF_A) not in str(response.headers) + response.get_data(as_text=True)
    assert_no_secrets_of_a(response)

    tree = open_page(as_b, booking_path(booking_of_b))
    for content in ("会議室A", day_text(env), "10:00", "11:00", "開始前"):
        assert content in tree.text
    assert inputs_of(tree, change_path(booking_of_b)) == original_inputs(env)
    assert links_to(tree, cancel_path(booking_of_b)), "取り消しを選べません"


# ---------------------------------------------------------------- 自分の予約の一覧（9.4 #4）


def test_9_4_04_自分の予約だけが状態と一緒に並ぶ(env, as_b):
    """9.4 #4：「自分の予約」を開く → B の予約だけが並ぶ。終わった予約と取り消し済みの予約も、
    それと分かるように出る。開始・終了ちょうどの扱いは7章と同じ"""
    insert_of_a(env, room_id=env.room_b)
    insert_kwargs = {
        "ended": {"start": (9, 0), "end": (10, 0), "title": "終わった会（架空）"},
        "in_progress": {"start": (10, 0), "end": (11, 0), "title": "今の会（架空）"},
        "upcoming": {"start": (23, 0), "end": (24, 0), "title": "これからの会（架空）"},
        "cancelled": {"start": (12, 0), "end": (13, 0), "title": "やめた会（架空）", "status": "cancelled"},
    }
    ids = {state: insert(env, env.user_b, **kwargs) for state, kwargs in insert_kwargs.items()}
    # 取り消し済みの予約は、時刻が過ぎても「取り消し済み」のまま
    old_cancelled = insert(env, env.user_b, start=(8, 0), end=(9, 0), status="cancelled")
    env.clock.set(env.at(10, 0))

    # 画面のリンクからたどれること
    assert links_to(open_page(as_b, availability_path(env)), MY_BOOKINGS)
    response = as_b.get(MY_BOOKINGS)

    assert response.status_code == 200
    items = {int(n.attrs["data-booking-id"]): n for n in read_tree(response).all(attr="data-booking-id")}
    assert items.keys() == {*ids.values(), old_cancelled}
    assert {i: state_of(n)[0] for i, n in items.items()} == {
        **{booking_id: state for state, booking_id in ids.items()},
        old_cancelled: "cancelled",
    }
    # 目印だけでなく、画面の文字でも見分けられること
    labels = {state: state_of(items[booking_id])[1] for state, booking_id in ids.items()}
    assert "終わ" in labels["ended"]
    assert "会議中" in labels["in_progress"]
    assert "開始前" in labels["upcoming"]
    assert "取り消し済み" in labels["cancelled"]
    assert state_of(items[old_cancelled])[1] == labels["cancelled"]

    for state, start, end in [
        ("ended", "09:00", "10:00"),
        ("in_progress", "10:00", "11:00"),
        ("upcoming", "23:00", "24:00"),
        ("cancelled", "12:00", "13:00"),
    ]:
        item = items[ids[state]]
        for content in ("会議室A", day_text(env), start, end, insert_kwargs[state]["title"]):
            assert content in item.text
        assert links_to(item, booking_path(ids[state])), "一覧から、予約の画面を開けません"

    assert str(ID_OF_A) not in response.get_data(as_text=True)
    assert_no_secrets_of_a(response)


def test_9_4_04_並び順はこれからを近い順に_済んだものを新しい順に(env, as_b):
    """並び順（開発者の決定）：会議中とこれからの予約を先に近い順で、その後に、終わった予約と
    取り消し済みを新しい順で並べる。「新しい」は、開始時刻が後のもの"""
    env.clock.set(env.at(10, 20))
    expected = [
        ("会議中", {"start": (10, 0), "end": (11, 0)}),
        ("次", {"start": (11, 0), "end": (12, 0)}),
        ("明日", {"day": 1, "start": (9, 0), "end": (10, 0)}),
        ("取り消し済み・明後日", {"day": 2, "status": "cancelled"}),
        ("終わった・今日", {"start": (9, 0), "end": (10, 0)}),
        ("取り消し済み・今日", {"start": (8, 0), "end": (9, 0), "status": "cancelled"}),
        ("終わった・昨日", {"day": -1, "start": (15, 0), "end": (16, 0)}),
    ]
    # 作った順（番号の順）に並べただけでは合格しないように、混ぜて入れる
    ids = {}
    for i in (4, 2, 6, 0, 5, 3, 1):
        name, kwargs = expected[i]
        ids[insert(env, env.user_b, **kwargs)] = name

    items = open_page(as_b, MY_BOOKINGS).all(attr="data-booking-id")

    assert [ids[int(n.attrs["data-booking-id"])] for n in items] == [name for name, _ in expected]


# ---------------------------------------------------------------- できない操作は選べない（9.4 #6）


@pytest.mark.parametrize(
    ("now", "status", "state", "can_change", "can_cancel"),
    [
        pytest.param(
            (9, 59, 59), "active", "upcoming",
            {"room_id", "date", "start_time", "end_time", "title"}, True, id="開始の1秒前",
        ),
        pytest.param((10, 0, 0), "active", "in_progress", {"end_time", "title"}, False, id="開始ちょうど"),
        pytest.param((10, 59, 59), "active", "in_progress", {"end_time", "title"}, False, id="終了の1秒前"),
        pytest.param((11, 0, 0), "active", "ended", None, False, id="終了ちょうど"),
        pytest.param((9, 0, 0), "cancelled", "cancelled", None, False, id="取り消し済み"),
    ],
)
def test_9_4_06_そのときにできる操作だけを選べる(
    env, as_b, now, status, state, can_change, can_cancel
):
    """9.4 #6：会議中は終了と件名だけを入力でき、取り消しは選べない。
    終わった予約と取り消し済みの予約は、内容は見られるが、どの操作も選べない"""
    booking_id = insert(env, env.user_b, status=status)
    env.clock.set(env.at(*now[:2]).replace(second=now[2]))

    tree = open_page(as_b, booking_path(booking_id))

    # 正しい予約の画面が返ったこと
    assert state_of(tree)[0] == state
    for content in ("会議室A", day_text(env), "10:00", "11:00"):
        assert content in tree.text
    inputs = inputs_of(tree, change_path(booking_id))
    if can_change is None:
        assert inputs is None, "変更の入力欄が出ています"
        assert TITLE_B in tree.text
    else:
        assert inputs == {k: v for k, v in original_inputs(env).items() if k in can_change}
    assert bool(links_to(tree, cancel_path(booking_id))) == can_cancel
    assert form_values(tree, cancel_path(booking_id)) is None, "確認なしで取り消せます"


@pytest.mark.parametrize(
    ("hour", "status", "reason"),
    [
        pytest.param(10, "active", "会議中", id="会議中"),
        pytest.param(11, "active", "終わ", id="終わった"),
        pytest.param(9, "cancelled", "取り消し済み", id="取り消し済み"),
    ],
)
def test_9_4_06_取り消せない予約は確認の画面を直接開いても選べない(env, as_b, hour, status, reason):
    """9.4 #6：取り消せない予約の、確認の画面を直接開く → 理由を伝え、取り消しのボタンは出さない"""
    booking_id = insert(env, env.user_b, status=status)
    env.clock.set(env.at(hour))

    response = as_b.get(cancel_path(booking_id))

    assert_refused(as_b, env, response, reason)
    assert form_values(read_tree(response), cancel_path(booking_id)) is None


def test_24時終了の予約の変更画面では24時が選ばれている(env, as_b):
    """12章：24:00 終了の予約の変更画面 → 終了に 24:00 が選ばれている。
    件名だけを変えて送ると、日付と時刻は変わらない"""
    booking_id = insert(env, env.user_b, start=(23, 0), end=(24, 0))

    inputs = inputs_of(open_page(as_b, booking_path(booking_id)), change_path(booking_id))
    assert inputs == original_inputs(env) | {"start_time": "23:00", "end_time": "24:00"}

    response = send_change(as_b, booking_id, {"title": NEW_TITLE})

    assert row(env, booking_id) == (
        env.room_a, env.user_b, NEW_TITLE, env.at(23, 0), env.at(0, 0, day_offset=1), "active"
    )
    assert_told_once(as_b, response, CHANGED, "23:00", "24:00")


# ---------------------------------------------------------------- 変更する


@pytest.mark.parametrize(
    ("end_time", "title"),
    [
        pytest.param("15:30", NEW_TITLE, id="ふつうの変更"),
        pytest.param("24:00", "<b>強調</b> & 記号（架空）", id="24時終了と記号入りの件名"),
    ],
)
def test_変更できたら一度だけ新しい内容を伝える(env, as_b, booking_of_b, end_time, title):
    """開始前に、部屋・日付・開始・終了・件名を変える
    → 変わり、「変更しました」と新しい内容が、一度だけ出る"""
    response = send_change(
        as_b, booking_of_b, new_inputs(env) | {"end_time": end_time, "title": title}
    )

    end_at = env.at(0, 0, day_offset=2) if end_time == "24:00" else env.at(15, 30, day_offset=1)
    assert row(env, booking_of_b) == (
        env.room_b, env.user_b, title, env.at(14, 0, day_offset=1), end_at, "active"
    )
    assert len(all_bookings(env)) == 1
    assert_told_once(
        as_b, response, CHANGED, "会議室B", day_text(env, 1), "14:00", end_time, title
    )


def test_会議中は画面から終了と件名を変えられる(env, as_b, booking_of_b):
    """7章：会議中に、画面にある入力欄（終了と件名）だけを送る → 変わり、新しい内容が一度だけ出る"""
    env.clock.set(env.at(10, 40))  # 開始の枠は、もう終わっている

    response = send_change(as_b, booking_of_b, {"end_time": "11:30", "title": NEW_TITLE})

    assert row(env, booking_of_b) == (
        env.room_a, env.user_b, NEW_TITLE, env.at(10, 0), env.at(11, 30), "active"
    )
    assert_told_once(
        as_b, response, CHANGED, "会議室A", day_text(env), "10:00", "11:30", NEW_TITLE
    )


def test_開始前に開いた画面から会議中に送っても終了と件名は変えられる(env, as_b, booking_of_b):
    """7章：開始前に開いた画面から、会議中に、開始と部屋を変えずに送る → 通す
    （今と同じ値は「変えていない」とみなす）"""
    values = form_values(open_page(as_b, booking_path(booking_of_b)), change_path(booking_of_b))
    assert {"room_id", "date", "start_time"} <= values.keys()
    env.clock.set(env.at(10, 40))

    response = as_b.post(
        change_path(booking_of_b), data=values | {"end_time": "11:30", "title": NEW_TITLE}
    )

    assert row(env, booking_of_b) == (
        env.room_a, env.user_b, NEW_TITLE, env.at(10, 0), env.at(11, 30), "active"
    )
    assert_told_once(as_b, response, CHANGED, "11:30", NEW_TITLE)


# ---------------------------------------------------------------- 変更を断られたとき


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        pytest.param({"title": "\u3000"}, "件名", id="件名が空白だけ"),
        pytest.param({"end_time": "13:30"}, "終了", id="終了が開始より前"),
        pytest.param({"day": 0, "start_time": "08:30"}, "終わって", id="もう終わった枠"),
    ],
)
def test_変更を断られたら理由と入力した内容が残る(env, as_b, booking_of_b, bad, reason):
    """変更を断られた → 理由と、入力した内容が残った画面が出る。予約は元のまま"""
    env.clock.set(env.at(9, 0))
    before = all_bookings(env)
    sent = new_inputs(env) | bad
    if "day" in sent:
        sent["date"] = day_text(env, sent.pop("day"))

    response = send_change(as_b, booking_of_b, sent)

    assert all_bookings(env) == before
    assert inputs_of(read_tree(response), change_path(booking_of_b)) == sent
    assert_refused(as_b, env, response, reason)


@pytest.mark.parametrize(
    ("name", "value", "label"),
    [
        pytest.param("room_id", "999", "会議室", id="ない会議室"),
        pytest.param("room_id", "abc", "会議室", id="会議室が文字"),
        pytest.param("date", "", "日付", id="日付が空"),
        pytest.param("date", "2027-02-30", "日付", id="ない日付"),
        pytest.param("start_time", "25:00", "開始", id="ない開始時刻"),
        pytest.param("end_time", "", "終了", id="終了が空"),
    ],
)
def test_読めない入力への変更は直すところを伝える(env, as_b, booking_of_b, name, value, label):
    """読めない値を送る → 断り、直す項目を伝える。ほかの項目は、入力した内容が残る。予約は元のまま"""
    before = all_bookings(env)
    sent = new_inputs(env) | {name: value}

    response = send_change(as_b, booking_of_b, sent)

    assert all_bookings(env) == before
    assert_refused(as_b, env, response, label)
    alert = read_page(response).alert
    for other in {"会議室", "日付", "開始", "終了", "件名"} - {label}:
        assert other not in alert, "間違っていない項目まで、直すように書かれています"
    inputs = inputs_of(read_tree(response), change_path(booking_of_b))
    assert inputs is not None and inputs.keys() == sent.keys()
    del inputs[name], sent[name]  # 選択肢にない値は、画面に残せない
    assert inputs == sent


def test_3章_埋まっている枠への変更は断り最新の空き状況を見せる(env, as_b, booking_of_b):
    """3章 #2・4章：A の予約がある枠へ変える → 「埋まっています」と断り、入力した内容と、
    移す先の部屋の、その日の最新の空き状況を見せる。予約は元のまま。A の情報は見せない"""
    insert_of_a(env, room_id=env.room_b, start=(14, 30), end=(15, 0))
    before = all_bookings(env)
    sent = new_inputs(env) | {"date": day_text(env)}

    response = send_change(as_b, booking_of_b, sent)

    assert all_bookings(env) == before
    assert_refused(as_b, env, response, "埋まっています", status=409)
    assert inputs_of(read_tree(response), change_path(booking_of_b)) == sent
    assert_room_slots(read_page(response), env, env.room_b, taken={"14:30"})
    assert_no_secrets_of_a(response)
    assert str(ID_OF_A) not in response.get_data(as_text=True)


@pytest.mark.parametrize("item", ["開始", "部屋"])
def test_会議中に開始や部屋を無理に送っても断る(env, as_b, booking_of_b, item):
    """9.2 #5, #26：会議中に、画面にない開始や部屋を足して送る
    → 会議中だと伝えて断る。一緒に送った件名と終了も変わらず、入力した内容は残る"""
    env.clock.set(env.at(10, 20))
    before = all_bookings(env)
    allowed = {"end_time": "11:30", "title": NEW_TITLE}
    forced = {"開始": {"start_time": "10:30"}, "部屋": {"room_id": str(env.room_b)}}[item]

    response = send_change(as_b, booking_of_b, allowed | forced)

    assert all_bookings(env) == before
    assert_refused(as_b, env, response, "会議中")
    assert inputs_of(read_tree(response), change_path(booking_of_b)) == allowed


def test_会議中に今より前へ短縮すると理由と入力した内容が残る(env, as_b, booking_of_b):
    """9.2 #8：10:40 に、10:30 終了に短縮する → 断る。予約は元のまま"""
    env.clock.set(env.at(10, 40))
    before = all_bookings(env)
    sent = {"end_time": "10:30", "title": NEW_TITLE}

    response = send_change(as_b, booking_of_b, sent)

    assert all_bookings(env) == before
    assert_refused(as_b, env, response, "終了", "今より前")
    assert inputs_of(read_tree(response), change_path(booking_of_b)) == sent


@pytest.mark.parametrize("operation", ["変更", "取り消し"])
@pytest.mark.parametrize(
    ("state", "reason"),
    [("会議中", "会議中"), ("終わった", "終わ"), ("取り消し済み", "取り消し済み")],
)
def test_画面を開いた後にできなくなった操作は断る(
    env, as_b, booking_of_b, operation, state, reason
):
    """9.2 #5, #6, #16, #27：開始前に開いた画面から、会議中・終わった・取り消し済みになった後に送る
    → 理由を伝えて断る。予約は元のまま"""
    if operation == "変更":
        page_path, form_path = booking_path(booking_of_b), change_path(booking_of_b)
    else:
        page_path = form_path = cancel_path(booking_of_b)
    values = form_values(open_page(as_b, page_path), form_path)
    assert values is not None
    if state == "取り消し済み":
        env.conn.execute("UPDATE bookings SET status = 'cancelled'")
    else:
        env.clock.set(env.at(10 if state == "会議中" else 11))
    before = all_bookings(env)

    response = as_b.post(form_path, data=values | (new_inputs(env) if operation == "変更" else {}))

    assert all_bookings(env) == before
    assert_refused(as_b, env, response, reason)


# ---------------------------------------------------------------- 取り消す（9.4 #5）


def test_9_4_05_確認の画面でもう一度選ぶと取り消される(env, as_b, booking_of_b):
    """9.4 #5：取り消しを選ぶ → 確認の画面が出る（開いただけでは取り消されない）。
    もう一度選ぶ → 取り消され、「取り消しました」と一度だけ出る。空き状況でも空きに戻る"""
    path = availability_path(env)
    assert_room_slots(read_page(as_b.get(path)), env, env.room_a, taken={"10:00", "10:30"})
    before = all_bookings(env)

    link = links_to(open_page(as_b, booking_path(booking_of_b)), cancel_path(booking_of_b))[0]
    confirm = open_page(as_b, link.attrs["href"])

    assert all_bookings(env) == before, "確認の画面を開いただけで、予約が変わりました"
    for content in ("会議室A", day_text(env), "10:00", "11:00", TITLE_B):
        assert content in confirm.text, "どの予約を取り消すのかが、確認の画面で分かりません"
    values = form_values(confirm, cancel_path(booking_of_b))
    assert values is not None, "確認の画面に、取り消しのボタンがありません"

    response = as_b.post(cancel_path(booking_of_b), data=values)

    assert row(env, booking_of_b) == (*before[0][1:-1], "cancelled")
    assert_told_once(as_b, response, CANCELLED)
    after = as_b.get(path)
    assert after.status_code == 200
    assert_room_slots(read_page(after), env, env.room_a, taken=set())


# ---------------------------------------------------------------- 他人の予約（9.1 #2, #3, #6）


def comparable(response) -> tuple:
    """返ってきたもののうち、毎回変わる CSRF の印を除いた部分。"""
    body = response.get_data(as_text=True)
    for item in read_tree(response).all("input", attr="name"):
        if item.attrs["name"] == "csrf_token":
            body = body.replace(item.attrs["value"], "[印]")
    return response.status_code, response.content_type, response.location, body


def assert_same_as_missing(client, env, request) -> None:
    """request(番号) が「見つかりません」と返り、ない番号のときと同じで、A の情報もないこと。"""
    before = all_bookings(env)

    others, missing = request(ID_OF_A), request(NO_SUCH_BOOKING)

    assert all_bookings(env) == before
    assert others.status_code == 404
    assert "見つかりません" in read_page(others).alert
    assert comparable(others) == comparable(missing)
    assert str(ID_OF_A) not in str(others.headers) + others.get_data(as_text=True)
    assert_no_secrets_of_a(others)
    # 断った後の画面にも、できたという知らせや A の情報が出ないこと
    after = client.get(MY_BOOKINGS)
    assert after.status_code == 200
    assert read_page(after).notice == ""
    assert_no_secrets_of_a(after)


@pytest.mark.parametrize(
    "operation",
    [
        pytest.param("予約の画面", id="06_予約の画面を開く"),
        pytest.param("確認の画面", id="06_確認の画面を開く"),
        pytest.param("変更", id="03_変更を送る"),
        pytest.param("取り消し", id="02_取り消しを送る"),
    ],
)
@pytest.mark.parametrize("state", ["開始前", "会議中", "終わった", "取り消し済み"])
def test_9_1_他人の予約はどの状態でもない番号と同じに見える(env, as_b, state, operation):
    """9.1 #2, #3, #6：A の予約の番号を直接開く・送る → 「見つかりません」。ない番号のときと、
    画面も状態コードも同じ。予約は元のままで、A の情報はない（印は正しいものを付ける）"""
    insert_of_a(env, status="cancelled" if state == "取り消し済み" else "active")
    env.clock.set(env.at({"会議中": 10, "終わった": 11}.get(state, 9)))
    token = {"csrf_token": csrf_token(as_b, availability_path(env))}
    request = {
        "予約の画面": lambda i: as_b.get(booking_path(i)),
        "確認の画面": lambda i: as_b.get(cancel_path(i)),
        "変更": lambda i: as_b.post(change_path(i), data=new_inputs(env) | token),
        "取り消し": lambda i: as_b.post(cancel_path(i), data=token),
    }[operation]

    assert_same_as_missing(as_b, env, request)


@pytest.mark.parametrize("kind", ["件名が空", "読めない時刻", "埋まっている枠", "何も送らない"])
def test_9_1_03_他人の予約は入力が間違っていても見つからないと断る(env, as_b, kind):
    """9.1 #3・6章：A の予約へ、間違った入力の変更を送る → 入力の間違いより先に「見つかりません」と断る"""
    insert_of_a(env)
    insert(env, env.user_b, room_id=env.room_b, start=(14, 0), end=(15, 0))
    token = {"csrf_token": csrf_token(as_b, availability_path(env))}
    data = {
        "件名が空": new_inputs(env) | {"title": ""},
        "読めない時刻": new_inputs(env) | {"start_time": "25:00"},
        "埋まっている枠": new_inputs(env) | {"date": day_text(env)},
        "何も送らない": {},
    }[kind]

    assert_same_as_missing(as_b, env, lambda i: as_b.post(change_path(i), data=data | token))


@pytest.mark.parametrize("operation", ["変更", "取り消し"])
def test_6章_Aだと名乗って送っても他人の予約は操作できない(env, as_b, operation):
    """6章：「私は A です」と混ぜて、A の予約の変更・取り消しを送る → 信用せず「見つかりません」"""
    insert_of_a(env)
    a = str(env.user_a)
    claim = {"user_id": a, "actor_id": a, "booked_by": a, "login_name": SECRETS_OF_A["ログイン名"]}
    data = claim | {"csrf_token": csrf_token(as_b, availability_path(env))}
    if operation == "変更":
        path_of, data = change_path, data | new_inputs(env)
    else:
        path_of = cancel_path

    assert_same_as_missing(
        as_b, env, lambda i: as_b.post(f"{path_of(i)}?user_id={a}&actor_id={a}", data=data)
    )


# ---------------------------------------------------------------- ログアウト（9.4 #7）


def pages(env, booking_id: int) -> list[str]:
    """ログインしている人だけが開ける画面。"""
    return [availability_path(env), MY_BOOKINGS, booking_path(booking_id), cancel_path(booking_id)]


def assert_needs_login(client, env, booking_id: int) -> None:
    """どの画面も開けず、変更・取り消しもできず、ログインを求められること。

    送るときは正しい印を付ける。CSRF 対策で断られただけ、を合格にしないため。
    """
    before = all_bookings(env)
    token = {"csrf_token": csrf_token(client, "/login")}
    responses = [client.get(path) for path in pages(env, booking_id)]
    responses.append(client.post(change_path(booking_id), data=new_inputs(env) | token))
    responses.append(client.post(cancel_path(booking_id), data=token))

    assert all_bookings(env) == before
    for response in responses:
        assert_asked_to_log_in(client, response)
        assert_no_secrets(response, "B", SECRETS_OF_B)


def test_ログインしていなければ画面も変更も取り消しも使えない(env, anonymous, booking_of_b):
    """9.1 #5 に関連：ログインせずに、画面を開く・変更や取り消しを送る → ログインを求められる"""
    assert_needs_login(anonymous, env, booking_of_b)


def test_9_4_07_ログアウトするとログインし直すまで見えない(env, as_b, booking_of_b):
    """9.4 #7：ログアウトのボタンを押す → ログイン画面に移る。その後は、ログインし直すまで、
    空き状況も自分の予約も見えない。予約は元のまま"""
    before = all_bookings(env)

    response = send_form(as_b, MY_BOOKINGS, "/logout")

    assert_asked_to_log_in(as_b, response)
    assert_needs_login(as_b, env, booking_of_b)
    assert all_bookings(env) == before

    log_in(as_b, LOGIN_B, PASSWORD_B)
    for path in pages(env, booking_of_b):
        open_page(as_b, path)


def test_ログアウトはどの画面でもボタンで送る形にする(env, as_b, booking_of_b):
    """ログイン中のどの画面にも、ログアウトのボタンがある。リンクにはしない"""
    for path in pages(env, booking_of_b):
        tree = open_page(as_b, path)
        assert inputs_of(tree, "/logout") == {}, f"{path} に、ログアウトのボタンがありません"
        assert links_to(tree, "/logout") == [], f"{path} のログアウトが、リンクになっています"


def test_ログアウトはリンクを開くだけではできない(env, as_b):
    """GET で /logout を開く → 断る（送る形だけを受け付ける）。ログインしたまま"""
    response = as_b.get("/logout")

    assert response.status_code == 405
    open_page(as_b, availability_path(env))


# ---------------------------------------------------------------- CSRF 対策（11章）


@pytest.mark.parametrize("kind", ["印がない", "でたらめな印", "別のブラウザの印"])
@pytest.mark.parametrize("operation", ["変更", "取り消し", "ログアウト"])
def test_CSRF_正しい印のない操作は断る(env, app, as_b, booking_of_b, operation, kind):  # noqa: F811
    """ログインしていても、正しい印のない変更・取り消し・ログアウトは断る。
    同じ内容でも、正しい印を付ければ通る"""
    path, data = {
        "変更": (change_path(booking_of_b), new_inputs(env)),
        "取り消し": (cancel_path(booking_of_b), {}),
        "ログアウト": ("/logout", {}),
    }[operation]
    good = {"csrf_token": csrf_token(as_b, availability_path(env))}
    bad = {
        "印がない": {},
        "でたらめな印": {"csrf_token": "not-a-valid-token"},
        "別のブラウザの印": {"csrf_token": csrf_token(app.test_client(), "/login")},
    }[kind]
    before = all_bookings(env)

    response = as_b.post(path, data=data | bad)

    assert all_bookings(env) == before
    assert_refused(as_b, env, response, "送信を確認できませんでした")  # ログインしたままなことも確かめる

    # 断られた理由が印だけだったことを確かめる
    response = as_b.post(path, data=data | good)
    assert response.status_code in (302, 303)
    if operation == "ログアウト":
        assert_asked_to_log_in(as_b, as_b.get(availability_path(env)))
    else:
        assert all_bookings(env) != before
