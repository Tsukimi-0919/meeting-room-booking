"""受入条件：変更と取り消しの決まり（設計書 docs/design.md v1.4）

対象：9.1 の #2, #3（予約の処理の部分だけ。画面からは別に確かめる）、
      9.2 の #5〜#8, #11〜#14, #16, #17, #19, #21, #22（変更だけ）, #24〜#27、
      7章・8章・12章の決まりのうち、変更にも当てはまるもの。
入口：予約の処理（service.change と service.cancel）を直接呼ぶ。
前提：会議室A に 10:00〜11:00 の「予約中」の予約がある。
時計：ふだんは試験日の前日 9:00（開始前）。会議中や終わった後のテストだけ進める。
「断る」：その理由のエラーが出て、すべての予約が操作の前と同じであること。
「通す」：変えた項目だけが変わり、ほかの項目とほかの予約は操作の前と同じであること。
各テストの入力は、破る決まりを1つだけにする（どの決まりを先に調べても、結果が変わらないように）。
例外は、他人の予約と、取り消し済みの予約の取り消し。ほかの理由より先に伝えることが、設計から決まるため。

管理者が他人の予約を操作する機能（5章）は後で作る。それまでは、管理者にも「見つかりません」を返す。
「本人・管理者とも」の決まりは、管理者については、管理者が自分の予約を操作するときだけを確かめる。
"""

from __future__ import annotations

from datetime import timezone

import pytest

from booking_app import service
from booking_app.clock import JST
from booking_app.errors import (
    BlankTitleError,
    BookingCancelledError,
    BookingEndedError,
    BookingError,
    BookingInProgressError,
    BookingNotFoundError,
    CrossesDayError,
    EndInPastError,
    EndNotAfterStartError,
    NotHalfHourUnitError,
    SlotTakenError,
    StartInPastError,
)

NEW_TITLE = "企画打ち合わせ（架空）"
OTHER_TITLE = "別の打ち合わせ（架空）"
NO_SUCH_BOOKING = 999_999


# ---------------------------------------------------------------- 準備


@pytest.fixture
def admin(env) -> int:
    """架空の管理者。"""
    return env.conn.execute(
        """
        INSERT INTO users (login_name, display_name, password_hash, role)
        VALUES ('test_admin', 'テスト管理者', '!unusable', 'admin')
        RETURNING id
        """
    ).fetchone()[0]


@pytest.fixture(params=["一般の利用者", "管理者"])
def owner(request, env) -> int:
    """自分の予約を操作する人。「本人・管理者とも」のテストで使う。"""
    return env.user_a if request.param == "一般の利用者" else request.getfixturevalue("admin")


@pytest.fixture
def own_booking(env, owner) -> int:
    """owner 本人の、会議室A 10:00〜11:00 の予約。"""
    return insert(env, user_id=owner)


def insert(env, *, user_id: int, room_id=None, start=(10, 0), end=(11, 0), status="active") -> int:
    return env.insert_booking(
        room_id=env.room_a if room_id is None else room_id,
        user_id=user_id,
        start_at=env.at(*start),
        end_at=env.at(*end),
        title=OTHER_TITLE,
        status=status,
    )


def set_clock(env, hour: int, minute: int = 0, second: int = 0) -> None:
    """時計を、試験日の時刻にする。"""
    env.clock.set(env.at(hour, minute).replace(second=second))


# ---------------------------------------------------------------- 操作と確認の部品


def change(env, actor_id: int, booking_id: int, **changes) -> None:
    service.change(env.conn, env.clock, actor_id=actor_id, booking_id=booking_id, **changes)


def cancel(env, actor_id: int, booking_id: int, **options) -> None:
    service.cancel(env.conn, env.clock, actor_id=actor_id, booking_id=booking_id, **options)


def all_bookings(env) -> dict[int, dict]:
    """部屋や状態に関係なく、すべての予約を、番号ごとに返す。"""
    ids = env.conn.execute("SELECT id FROM bookings ORDER BY id").fetchall()
    return {id_: env.get_booking(id_) for (id_,) in ids}


def assert_rejected(env, error: type[BookingError], operation, *args, **kwargs) -> BookingError:
    """その理由で断られ、すべての予約が元のままであること。出たエラーを返す。"""
    before = all_bookings(env)
    with pytest.raises(error) as caught:
        operation(env, *args, **kwargs)
    assert all_bookings(env) == before
    return caught.value


def assert_changed(env, actor_id: int, booking_id: int, **changes) -> None:
    """変更が通り、渡した項目だけが変わること。"""
    expected = all_bookings(env)
    expected[booking_id] |= changes
    change(env, actor_id, booking_id, **changes)
    assert all_bookings(env) == expected


def assert_cancelled(env, actor_id: int, booking_id: int) -> None:
    """取り消しが通り、状態だけが変わること。"""
    expected = all_bookings(env)
    expected[booking_id] |= {"status": "cancelled"}
    cancel(env, actor_id, booking_id)
    assert all_bookings(env) == expected


# ---------------------------------------------------------------- 他人の予約（9.1 #2, #3）


def assert_same_as_missing(env, operation, actor_id: int, booking_id: int, **kwargs) -> None:
    """「見つかりません」で断られ、ない番号のときと、エラーの種類も文も同じであること。"""
    others = assert_rejected(env, BookingNotFoundError, operation, actor_id, booking_id, **kwargs)
    missing = assert_rejected(
        env, BookingNotFoundError, operation, actor_id, NO_SUCH_BOOKING, **kwargs
    )
    assert "見つかりません" in str(others)
    assert type(others) is type(missing)
    assert str(others) == str(missing)


@pytest.fixture(params=["一般の利用者", "管理者", "理由を書いた管理者"])
def stranger(request, env) -> tuple[int, dict]:
    """予約した本人ではない人の（番号, 操作に付ける理由）。"""
    if request.param == "一般の利用者":
        return env.user_b, {}
    reason = {"reason": "設備の点検のため（架空）"} if request.param == "理由を書いた管理者" else {}
    return request.getfixturevalue("admin"), reason


def test_9_1_02_他人の予約の取り消しは見つからないと断る(env, base_booking, stranger):
    """9.1 #2：A の予約を、ほかの人が取り消す → 「見つかりません」。ない番号のときと同じ"""
    actor_id, reason = stranger

    assert_same_as_missing(env, cancel, actor_id, base_booking, **reason)


@pytest.mark.parametrize("item", ["件名", "開始", "終了", "部屋"])
def test_9_1_03_他人の予約の変更は見つからないと断る(env, base_booking, stranger, item):
    """9.1 #3：A の予約を、ほかの人が変更する → 「見つかりません」。ない番号のときと同じ"""
    actor_id, reason = stranger
    changes = {
        "件名": {"title": NEW_TITLE},
        "開始": {"start_at": env.at(10, 30)},
        "終了": {"end_at": env.at(11, 30)},
        "部屋": {"room_id": env.room_b},
    }[item]

    assert_same_as_missing(env, change, actor_id, base_booking, **changes, **reason)


@pytest.mark.parametrize("state", ["会議中", "終わった", "取り消し済み"])
def test_9_1_関連_他人の予約はどの状態でも見つからないと断る(env, state):
    """9.1 #2, #3 に関連：会議中・終わった・取り消し済みの A の予約を、B が操作する
    → どれも「見つかりません」（状態を伝えると、その番号の予約があると分かってしまう。6章）"""
    booking_id = insert(
        env, user_id=env.user_a, status="cancelled" if state == "取り消し済み" else "active"
    )
    if state == "会議中":
        set_clock(env, 10, 20)
    elif state == "終わった":
        set_clock(env, 11, 0)

    assert_same_as_missing(env, cancel, env.user_b, booking_id)
    assert_same_as_missing(env, change, env.user_b, booking_id, room_id=env.room_b)


def test_9_1_03_関連_他人の予約を埋まっている枠へ変えても見つからないと断る(env, base_booking):
    """9.1 #3 に関連：A の予約を、B が埋まっている部屋へ移す → 「埋まっています」ではなく「見つかりません」"""
    insert(env, user_id=env.user_c, room_id=env.room_b)

    assert_same_as_missing(env, change, env.user_b, base_booking, room_id=env.room_b)


# ---------------------------------------------------------------- 取り消し（9.2 #5, #6, #11, #27）


@pytest.mark.parametrize(
    "now", [pytest.param((9, 0, 0), id="1時間前"), pytest.param((9, 59, 59), id="開始の1秒前")]
)
def test_7章_開始前なら自分の予約を取り消せる(env, own_booking, owner, now):
    """7章：開始前に、自分の予約を取り消す（管理者も理由なしで） → 通す"""
    set_clock(env, *now)

    assert_cancelled(env, owner, own_booking)


@pytest.mark.parametrize(
    "now",
    [
        pytest.param((10, 0, 0), id="11_開始ちょうど"),
        pytest.param((10, 20, 0), id="05_会議中"),
        pytest.param((10, 59, 59), id="05_終了の1秒前"),
    ],
)
def test_9_2_05_11_会議中の取り消しは断る(env, own_booking, owner, now):
    """9.2 #5, #11：開始時刻ちょうどから終了の前までに取り消す → 断る（会議中）"""
    set_clock(env, *now)

    assert_rejected(env, BookingInProgressError, cancel, owner, own_booking)


ENDED_TIMES = pytest.mark.parametrize(
    "now", [pytest.param((11, 0), id="終了ちょうど"), pytest.param((11, 1), id="終了の1分後")]
)


@ENDED_TIMES
def test_9_2_06_終わった予約の取り消しは断る(env, own_booking, owner, now):
    """9.2 #6：終わった予約を取り消す → 断る"""
    set_clock(env, *now)

    assert_rejected(env, BookingEndedError, cancel, owner, own_booking)


@pytest.mark.parametrize(
    "now",
    [
        pytest.param((9, 0), id="開始前"),
        pytest.param((10, 0), id="開始ちょうど"),
        pytest.param((11, 0), id="終了ちょうど"),
    ],
)
def test_9_2_27_取り消し済みの予約をもう一度取り消すと断る(env, owner, now):
    """9.2 #27：取り消し済みの予約を、もう一度取り消す → 断り、取り消し済みだと伝える（いつでも同じ）"""
    booking_id = insert(env, user_id=owner, status="cancelled")
    set_clock(env, *now)

    error = assert_rejected(env, BookingCancelledError, cancel, owner, booking_id)

    assert "取り消し済み" in str(error)


# ---------------------------------------------------------------- 開始前の変更（9.2 #14, #19, #21, #24, #25）


def test_9_2_19_25_開始前なら自分の予約の部屋を変えられる(env, own_booking, owner):
    """9.2 #19, #25：開始前に、自分の予約の部屋を変える（管理者も理由なしで） → 通す"""
    set_clock(env, 9, 59, 59)

    assert_changed(env, owner, own_booking, room_id=env.room_b)


def test_7章_開始前なら開始時刻を変えられる(env, own_booking, owner):
    """7章：開始の1秒前に、開始時刻を変える → 通す（#5 の境目の手前）"""
    set_clock(env, 9, 59, 59)

    assert_changed(env, owner, own_booking, start_at=env.at(10, 30))


def test_9_2_21_開始前なら別の日へ移せる(env, base_booking):
    """9.2 #21：開始前に、予約を別の日へ移す → 通す"""
    assert_changed(
        env,
        env.user_a,
        base_booking,
        start_at=env.at(14, 0, day_offset=3),
        end_at=env.at(15, 0, day_offset=3),
    )


def test_9_2_14_もう終わった枠への開始時刻の変更は断る(env):
    """9.2 #14：10:00 ちょうどに、11:00 開始の予約を 9:30 開始に変える → 断る（もう終わった枠）"""
    booking_id = insert(env, user_id=env.user_a, start=(11, 0), end=(12, 0))
    set_clock(env, 10, 0)

    assert_rejected(
        env, StartInPastError, change, env.user_a, booking_id, start_at=env.at(9, 30)
    )


@pytest.mark.parametrize(
    "now",
    [
        pytest.param((9, 30, 0), id="枠の始まりちょうど"),
        pytest.param((9, 50, 0), id="枠の途中"),
        pytest.param((9, 59, 59), id="枠の終わりの1秒前"),
    ],
)
def test_9_2_24_今やっている枠への開始時刻の変更は通す(env, base_booking, now):
    """9.2 #24：9:50 に、10:00 開始の予約を 9:30 開始に変える → 通す（今やっている枠）"""
    set_clock(env, *now)

    assert_changed(env, env.user_a, base_booking, start_at=env.at(9, 30))


# ---------------------------------------------------------------- 会議中の変更（9.2 #5, #7, #8, #13, #26）


IN_PROGRESS_TIMES = pytest.mark.parametrize(
    "now",
    [
        pytest.param((10, 0, 0), id="開始ちょうど"),
        pytest.param((10, 20, 0), id="会議中"),
    ],
)


@IN_PROGRESS_TIMES
def test_9_2_05_会議中の開始時刻の変更は断る(env, own_booking, owner, now):
    """9.2 #5：会議中に、開始時刻を 10:30 に変える → 断る（10:30 の枠は、まだ終わっていない）"""
    set_clock(env, *now)

    assert_rejected(
        env, BookingInProgressError, change, owner, own_booking, start_at=env.at(10, 30)
    )


@IN_PROGRESS_TIMES
def test_9_2_26_会議中の部屋の変更は断る(env, own_booking, owner, now):
    """9.2 #26：会議中に、部屋を変える（移す先は空いている） → 断る"""
    set_clock(env, *now)

    assert_rejected(env, BookingInProgressError, change, owner, own_booking, room_id=env.room_b)


@pytest.mark.parametrize(
    "now", [pytest.param((10, 20), id="07_終了より前"), pytest.param((10, 30), id="13_終了ちょうど")]
)
def test_9_2_07_13_今以後の時刻へは短縮できる(env, base_booking, now):
    """9.2 #7, #13：10:20 と 10:30 ちょうどに、10:30 終了に短縮する → 通す"""
    set_clock(env, *now)

    assert_changed(env, env.user_a, base_booking, end_at=env.at(10, 30))


@pytest.mark.parametrize(
    "now", [pytest.param((10, 30, 1), id="1秒後"), pytest.param((10, 40, 0), id="10分後")]
)
def test_9_2_08_今より前の時刻への短縮は断る(env, base_booking, now):
    """9.2 #8：10:40 に、10:30 終了に短縮する → 断る。10:30 を1秒過ぎたときも同じ"""
    set_clock(env, *now)

    assert_rejected(env, EndInPastError, change, env.user_a, base_booking, end_at=env.at(10, 30))


@pytest.mark.parametrize(
    "tz", [pytest.param(JST, id="日本時間で渡す"), pytest.param(timezone.utc, id="UTCで渡す")]
)
@pytest.mark.parametrize("item", ["延長", "件名", "延長と件名"])
@pytest.mark.parametrize(
    "now",
    [
        pytest.param((10, 0, 0), id="開始ちょうど"),
        pytest.param((10, 40, 0), id="開始の枠が終わった後"),
        pytest.param((10, 59, 59), id="終了の1秒前"),
    ],
)
def test_7章_会議中に同じ開始と部屋を送っても終了と件名は変えられる(
    env, base_booking, now, item, tz
):
    """7章：会議中に、全部の項目を送り、終了や件名だけを違う値にする
    → 通す（今と同じ値は「変えていない」とみなす。開始の枠が終わっていても、開始時刻を理由に断らない）"""
    set_clock(env, *now)
    changes = {}
    if "延長" in item:
        changes["end_at"] = env.at(11, 30).astimezone(tz)
    if "件名" in item:
        changes["title"] = NEW_TITLE
    now_values = env.get_booking(base_booking)
    same = {
        "room_id": now_values["room_id"],
        "start_at": now_values["start_at"].astimezone(tz),
        "end_at": now_values["end_at"].astimezone(tz),
        "title": now_values["title"],
    }

    assert_changed(env, env.user_a, base_booking, **(same | changes))


# ---------------------------------------------------------------- 終わった予約・取り消し済みの予約（9.2 #6, #12, #16）


@ENDED_TIMES
@pytest.mark.parametrize("item", ["件名", "延長"])
def test_9_2_06_12_終わった予約の変更は断る(env, own_booking, owner, now, item):
    """9.2 #6, #12：11:00 ちょうどと、その後に、10:00〜11:00 の予約を変更する → 断る"""
    set_clock(env, *now)
    changes = {"件名": {"title": NEW_TITLE}, "延長": {"end_at": env.at(11, 30)}}[item]

    assert_rejected(env, BookingEndedError, change, owner, own_booking, **changes)


@pytest.mark.parametrize("item", ["件名", "開始", "終了", "部屋"])
def test_9_2_16_取り消し済みの予約の変更は断る(env, item):
    """9.2 #16：取り消し済みの予約を、開始前の時刻に変更する → 断る"""
    booking_id = insert(env, user_id=env.user_a, status="cancelled")
    changes = {
        "件名": {"title": NEW_TITLE},
        "開始": {"start_at": env.at(10, 30)},
        "終了": {"end_at": env.at(11, 30)},
        "部屋": {"room_id": env.room_b},
    }[item]

    assert_rejected(env, BookingCancelledError, change, env.user_a, booking_id, **changes)


# ---------------------------------------------------------------- 件名（9.2 #17, #22）


@pytest.mark.parametrize(
    "now",
    [
        pytest.param((9, 0, 0), id="開始前"),
        pytest.param((10, 0, 0), id="開始ちょうど"),
        pytest.param((10, 59, 59), id="終了の1秒前"),
    ],
)
def test_9_2_17_開始前と会議中は件名を変えられる(env, base_booking, now):
    """9.2 #17：本人が、開始前・会議中に件名を変える → 通す"""
    set_clock(env, *now)

    assert_changed(env, env.user_a, base_booking, title=NEW_TITLE)


@pytest.mark.parametrize(
    "now", [pytest.param((9, 0), id="開始前"), pytest.param((10, 20), id="会議中")]
)
@pytest.mark.parametrize(
    "title",
    [
        pytest.param("", id="空"),
        pytest.param(" ", id="半角の空白"),
        pytest.param("\u3000", id="全角の空白"),
        pytest.param("\t", id="タブだけ"),
        pytest.param("\n", id="改行だけ"),
    ],
)
def test_9_2_22_件名を空か空白だけに変えるのは断る(env, base_booking, now, title):
    """9.2 #22：件名を、空または空白だけに変える → 断る"""
    set_clock(env, *now)

    assert_rejected(env, BlankTitleError, change, env.user_a, base_booking, title=title)


# ---------------------------------------------------------------- 変更後の時刻の決まり（8章・12章）


@pytest.mark.parametrize(
    ("item", "time"),
    [
        pytest.param("start_at", (10, 15, 0), id="開始"),
        pytest.param("end_at", (11, 15, 0), id="終了"),
        pytest.param("start_at", (10, 0, 1), id="開始の秒"),
        pytest.param("end_at", (11, 0, 1), id="終了の秒"),
    ],
)
def test_8章_30分単位でない時刻への変更は断る(env, base_booking, item, time):
    """8章「予約は30分単位」：30分単位でない時刻に変える → 断る"""
    value = env.at(*time[:2]).replace(second=time[2])

    assert_rejected(
        env, NotHalfHourUnitError, change, env.user_a, base_booking, **{item: value}
    )


@pytest.mark.parametrize(
    ("item", "time"),
    [
        pytest.param("end_at", (10, 0), id="終了を開始と同じに"),
        pytest.param("end_at", (9, 30), id="終了を開始より前に"),
        pytest.param("start_at", (11, 0), id="開始を終了と同じに"),
        pytest.param("start_at", (11, 30), id="開始を終了より後に"),
    ],
)
def test_8章_終了が開始以前になる変更は断る(env, base_booking, item, time):
    """8章「最短は30分」：終了が、開始と同じか、開始より前になるように変える → 断る"""
    assert_rejected(
        env, EndNotAfterStartError, change, env.user_a, base_booking, **{item: env.at(*time)}
    )


@pytest.mark.parametrize(
    "now", [pytest.param((9, 0), id="開始前"), pytest.param((10, 20), id="会議中")]
)
def test_12章_日をまたぐ変更は断る(env, base_booking, now):
    """12章「同じ日の中だけ」：終了を、翌日の 0:30 に変える → 断る"""
    set_clock(env, *now)

    assert_rejected(
        env,
        CrossesDayError,
        change,
        env.user_a,
        base_booking,
        end_at=env.at(0, 30, day_offset=1),
    )


@pytest.mark.parametrize(
    "now", [pytest.param((9, 0), id="開始前"), pytest.param((10, 20), id="会議中")]
)
def test_12章_24時終了への変更は通す(env, base_booking, now):
    """12章「24:00 終了は同じ日」：終了を 24:00（翌日の 0:00）に変える → 通す"""
    set_clock(env, *now)

    assert_changed(env, env.user_a, base_booking, end_at=env.at(0, 0, day_offset=1))


# ---------------------------------------------------------------- 部屋の変更と二重予約（4章・8章）


def test_4章_埋まっている部屋への変更は断り元の部屋に残る(env, base_booking):
    """4章：同じ時間に予約がある会議室B へ移す → 断る。元の会議室A の予約のまま残る"""
    insert(env, user_id=env.user_c, room_id=env.room_b, start=(10, 30), end=(11, 30))

    assert_rejected(env, SlotTakenError, change, env.user_a, base_booking, room_id=env.room_b)

    assert [b[0] for b in env.active_bookings(env.room_a)] == [base_booking]


def test_8章_前後が埋まっていても重ならなければ部屋を変えられる(env, base_booking):
    """8章のルール：会議室B の 9:00〜10:00 と 11:00〜12:00 の間へ移す → 通す（終了と開始が同じ時刻）"""
    insert(env, user_id=env.user_c, room_id=env.room_b, start=(9, 0), end=(10, 0))
    insert(env, user_id=env.user_c, room_id=env.room_b, start=(11, 0), end=(12, 0))

    assert_changed(env, env.user_a, base_booking, room_id=env.room_b)
