"""会議室予約アプリ（設計書：docs/design.md）"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from flask import Flask

    from booking_app.clock import Clock


def create_app(
    *,
    clock: Clock | None = None,
    database_url: str | None = None,
    secret_key: str | None = None,
) -> Flask:
    """画面（Flask アプリ）を作って返す。中身は web.py にある。

    clock：現在時刻を返す部品（設計書 9.3）。テストでは止まった時計を渡す
    database_url：DB の接続先。渡さなければ .env の DATABASE_URL
    secret_key：ログイン情報と CSRF 対策の印に署名する鍵。渡さなければ .env の SECRET_KEY
    """
    # 画面を使わない処理（予約だけを呼ぶテストなど）で Flask を読み込まないよう、ここで読む
    from booking_app import web

    return web.create_app(clock=clock, database_url=database_url, secret_key=secret_key)
