"""予約の処理が「断る」ときに出すエラー。"""


class BookingError(Exception):
    """予約の処理で断るときのエラーの元。"""


class SlotTakenError(BookingError):
    """同じ部屋・同じ時間に、予約中の予約がある（「埋まっています」）。"""


class StartInPastError(BookingError):
    """開始時刻の枠が、もう終わっている（7章）。今やっている枠なら、開始時刻を過ぎていても断らない。"""


class NotHalfHourUnitError(BookingError):
    """開始か終了が、30分単位の時刻でない（8章）。"""


class EndNotAfterStartError(BookingError):
    """終了が、開始と同じか、開始より前（8章「最短は30分」）。"""


class CrossesDayError(BookingError):
    """日本時間で日をまたいでいる（12章）。24:00 終了は同じ日として扱う。"""


class BlankTitleError(BookingError):
    """件名が空、または空白だけ（12章）。"""
