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
    """画面（Flask アプリ）を作って返す。まだ名前だけで、中身は次の作業で作る。

    clock：現在時刻を返す部品（設計書 9.3）。テストでは止まった時計を渡す
    database_url：DB の接続先
    secret_key：ログイン情報と CSRF 対策の印に署名する鍵
    """
    raise NotImplementedError("画面はまだ作っていません")
