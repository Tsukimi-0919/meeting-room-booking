"""DB 接続。

接続は autocommit（1文ごとに確定するモード）で開く。
予約の処理は、自分で conn.transaction() を使い、成功なら確定、失敗なら取り消す。
DB とは UTC でやり取りし、日本時間への変換はアプリ側で行う。
"""

from __future__ import annotations

import os

import psycopg
from dotenv import load_dotenv


def database_url(env_var: str = "DATABASE_URL") -> str:
    """.env と環境変数から接続先を読む。値は画面やログに出さない。"""
    load_dotenv()
    url = os.environ.get(env_var)
    if not url:
        raise RuntimeError(f"{env_var} が設定されていません（.env を確かめてください）")
    return url


def connect(url: str) -> psycopg.Connection:
    return psycopg.connect(url, autocommit=True, options="-c TimeZone=UTC")
