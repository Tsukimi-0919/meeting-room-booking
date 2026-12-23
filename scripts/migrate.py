"""db/migrations/ の SQL ファイルを、番号順に DB へ流す。

使い方：
    python scripts/migrate.py                       # 開発用 DB（DATABASE_URL）
    python scripts/migrate.py --env TEST_DATABASE_URL  # テスト用 DB

流したファイルは schema_migrations テーブルに記録し、2回目からは飛ばす。
接続情報は画面に出さない。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = ROOT / "db" / "migrations"


def apply_migrations(conn: psycopg.Connection, migrations_dir: Path = MIGRATIONS_DIR) -> list[str]:
    """まだ流していない SQL ファイルを番号順に流し、流したファイル名の一覧を返す。

    1ファイルを1つのトランザクション（まとめて成功か、まとめて取り消しになる処理の単位）で流す。
    """
    with conn.transaction():
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                filename   text PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
    applied = {row[0] for row in conn.execute("SELECT filename FROM schema_migrations")}

    done: list[str] = []
    for path in sorted(migrations_dir.glob("*.sql")):
        if path.name in applied:
            continue
        sql = path.read_text(encoding="utf-8")
        with conn.transaction():
            conn.execute(sql)
            conn.execute("INSERT INTO schema_migrations (filename) VALUES (%s)", (path.name,))
        done.append(path.name)
    return done


def main() -> int:
    parser = argparse.ArgumentParser(description="DB にマイグレーションを流す")
    parser.add_argument(
        "--env",
        default="DATABASE_URL",
        help="接続先を読む環境変数の名前（既定：DATABASE_URL）",
    )
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    url = os.environ.get(args.env)
    if not url:
        print(f"{args.env} が設定されていません（.env を確かめてください）", file=sys.stderr)
        return 1

    with psycopg.connect(url, autocommit=True) as conn:
        db_name = conn.execute("SELECT current_database()").fetchone()[0]
        done = apply_migrations(conn)

    if done:
        print(f"{db_name} に流しました：{', '.join(done)}")
    else:
        print(f"{db_name} は最新です。流すものはありません")
    return 0


if __name__ == "__main__":
    sys.exit(main())
