"""予約の処理が「断る」ときに出すエラー。"""


class BookingError(Exception):
    """予約の処理で断るときのエラーの元。"""


class SlotTakenError(BookingError):
    """同じ部屋・同じ時間に、予約中の予約がある（「埋まっています」）。"""
