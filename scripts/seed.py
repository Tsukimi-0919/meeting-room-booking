"""初期データ（会議室と、用意済みの利用者）を DB に入れる。名前はすべて架空のもの。

使い方（先に scripts/migrate.py でテーブルを作っておく）：
    python scripts/seed.py                          # 開発用 DB（DATABASE_URL）
    python scripts/seed.py --env TEST_DATABASE_URL  # テスト用 DB

何度動かしても、会議室と利用者は増えず、予約も消えない。
もう一度動かすと、利用者の名前・役割・パスワードを、このファイルと .env の内容に合わせ直す。
パスワードと接続情報は画面に出さない。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parent.parent

ROOMS = ["会議室A", "会議室B", "会議室C"]

# ログイン名, 画面に出す名前, 役割, パスワードを読む .env の項目名
USERS = [
    ("user1", "サンプル利用者1", "general", "SEED_PASSWORD_USER1"),
    ("user2", "サンプル利用者2", "general", "SEED_PASSWORD_USER2"),
    ("admin", "サンプル管理者", "admin", "SEED_PASSWORD_ADMIN"),
]


def seed(conn: psycopg.Connection, passwords: dict[str, str]) -> None:
    """会議室と利用者を入れる。passwords は、.env の項目名 → パスワード。"""
    with conn.transaction():
        for name in ROOMS:
            conn.execute("INSERT INTO rooms (name) VALUES (%s) ON CONFLICT (name) DO NOTHING", (name,))
        for login_name, display_name, role, env_name in USERS:
            conn.execute(
                """
                INSERT INTO users (login_name, display_name, password_hash, role)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (login_name) DO UPDATE
                SET display_name = EXCLUDED.display_name,
                    password_hash = EXCLUDED.password_hash,
                    role = EXCLUDED.role
                """,
                (login_name, display_name, generate_password_hash(passwords[env_name]), role),
            )


def main() -> int:
    parser = argparse.ArgumentParser(description="DB に初期データを入れる")
    parser.add_argument(
        "--env",
        default="DATABASE_URL",
        help="接続先を読む環境変数の名前（既定：DATABASE_URL）",
    )
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    names = [args.env] + [env_name for *_, env_name in USERS]
    values = {name: os.environ.get(name, "") for name in names}
    missing = [name for name in names if not values[name].strip()]
    if missing:
        print(f"{'、'.join(missing)} が設定されていません（.env を確かめてください）", file=sys.stderr)
        return 1

    try:
        with psycopg.connect(values[args.env], autocommit=True) as conn:
            seed(conn, values)
    except psycopg.Error as e:
        # エラーの文には接続先が入ることがあるので、種類だけを出す
        print(
            f"DB に入れられませんでした（{type(e).__name__}）。"
            f"{args.env} の接続先と、scripts/migrate.py を流したかを確かめてください",
            file=sys.stderr,
        )
        return 1

    print(f"初期データを入れました：会議室 {len(ROOMS)}、利用者 {len(USERS)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
