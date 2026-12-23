"""現在時刻を返す部品（設計書 9.3）。

予約の処理は、現在時刻をこの部品から受け取る。
本番では SystemClock、テストでは止まった時計 FixedClock を渡す。
本番で時刻を変えられる入口（URL など）は作らない。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol

# 日本時間。夏時間がないので、固定の時差（+9時間）で表す
JST = timezone(timedelta(hours=9), "JST")


class Clock(Protocol):
    def now(self) -> datetime:
        """タイムゾーン付きの現在時刻を返す。"""
        ...


class SystemClock:
    """本物の現在時刻を返す。"""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class FixedClock:
    """止まった時計。テストで使う。"""

    def __init__(self, now: datetime) -> None:
        self._check(now)
        self._now = now

    def now(self) -> datetime:
        return self._now

    def set(self, now: datetime) -> None:
        self._check(now)
        self._now = now

    @staticmethod
    def _check(now: datetime) -> None:
        if now.tzinfo is None:
            raise ValueError("タイムゾーン付きの時刻を渡してください")
