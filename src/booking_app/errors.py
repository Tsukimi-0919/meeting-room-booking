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


class BookingNotFoundError(BookingError):
    """予約が見つからない。他人の予約のときも、あることを教えないために、これを出す（6章）。"""


class BookingInProgressError(BookingError):
    """会議中なので、取り消し・開始時刻の変更・部屋の変更ができない（7章）。"""


class BookingEndedError(BookingError):
    """もう終わった予約なので、変更・取り消しができない（7章）。"""


class BookingCancelledError(BookingError):
    """取り消し済みの予約なので、変更できず、もう一度取り消すこともできない（7章）。"""


class EndInPastError(BookingError):
    """変更後の終了が、今より前（7章）。今と同じ時刻なら断らない。"""
