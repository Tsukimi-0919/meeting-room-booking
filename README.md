# meeting-room-booking

会議室の予約アプリです。AI エージェントを使った開発を、設計から順を追って進めています。

> **練習用のアプリです。** 公民館のような公共の会議室を想定していますが、実在の施設とは関係ありません。
> データはすべて架空のものです。自分の PC で動かすことを前提にしていて、ログイン失敗の回数制限など、公開して使うための守りは入れていません。実際の予約には使わないでください。

## 今の状態
ログインとログアウト、1日の空き状況、予約の作成、自分の予約の一覧・変更・取り消しまで動きます。管理者が他人の予約を扱う機能はこれからです。

## 大事にしていること
- 同じ部屋・同じ時間の予約は、同時に押されても1件だけ通す（アプリのチェックと DB の制約の両方で守る）
- 他人の予約は「埋まっているかどうか」だけを見せる
- 設計・テスト・ソースコードは、直すタイミングを分ける

詳しくは [設計書](docs/design.md) を見てください。

## 使う技術
Python、PostgreSQL

## 動かし方
Windows の PowerShell で、このフォルダから実行します。Python 3.12 以上と PostgreSQL が必要です。

前もって、PostgreSQL の管理用の利用者で、このアプリ専用の利用者と開発用の DB を作り、その DB で `CREATE EXTENSION btree_gist;` と `GRANT CREATE ON SCHEMA public TO アプリ専用の利用者;` を実行しておきます。

1. ライブラリを入れる
   ```powershell
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -e ".[dev]"
   ```
2. `.env.example` を写して `.env` を作り、値を書く（`.env` はコミットしない。すでに `.env` があるときは、足りない項目だけを書き足す）
   - `SECRET_KEY` には、次のコマンドで作った文字列を使う
     ```powershell
     .venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
     ```
3. テーブルを作り、初期データを入れる（どちらも、何度動かしてもよい）
   ```powershell
   .venv\Scripts\python.exe scripts\migrate.py
   .venv\Scripts\python.exe scripts\seed.py
   ```
4. 起動して、ブラウザで http://127.0.0.1:5000/ を開く（止めるときは Ctrl+C）
   ```powershell
   .venv\Scripts\python.exe -m booking_app
   ```

ログイン名は `user1`、`user2`（一般の利用者）、`admin`（管理者）です。パスワードは `.env` に書いたものを使います。

テストは次のコマンドで動かします。テスト用の DB（名前が `_test` で終わるもの）が別に必要です。テスト用の DB の中身は消えます。
```powershell
.venv\Scripts\python.exe -m pytest
```
