-- 001: 最初のテーブル
--
-- btree_gist は、開発者が管理用の postgres で前もって有効にしておく。
-- ここでは、有効になっていることを確かめるだけ（すでにあれば何もしない）。
CREATE EXTENSION IF NOT EXISTS btree_gist;

-- 利用者（用意済みのテスト用の利用者だけ。新規登録はしない）
CREATE TABLE users (
    id            serial PRIMARY KEY,
    login_name    text NOT NULL UNIQUE,
    display_name  text NOT NULL,
    password_hash text NOT NULL,
    role          text NOT NULL CHECK (role IN ('general', 'admin'))
);

-- 会議室（初期データで固定する）
CREATE TABLE rooms (
    id   serial PRIMARY KEY,
    name text NOT NULL UNIQUE
);

-- 予約（設計書 12章の項目 ＋ 状態）
CREATE TABLE bookings (
    id       serial PRIMARY KEY,
    room_id  int  NOT NULL REFERENCES rooms(id),
    user_id  int  NOT NULL REFERENCES users(id),
    title    text NOT NULL,
    start_at timestamptz NOT NULL,
    end_at   timestamptz NOT NULL,
    status   text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled')),

    CHECK (start_at < end_at),

    -- 二重予約を DB で防ぐ（設計書 4章）
    --   部屋が同じ（=）で、時間が重なる（&&）「予約中」の予約を、2件置けない。
    --   '[)' は「開始を含み、終了を含まない」。終了と開始が同じ時刻なら重ならない（8章のルール）。
    --   「取り消し済み」は数えない。
    CONSTRAINT bookings_no_double_booking EXCLUDE USING gist (
        room_id WITH =,
        tstzrange(start_at, end_at, '[)') WITH &&
    ) WHERE (status = 'active')
);

-- 管理者が他人の予約に行った操作の記録（設計書 5章）
--   誰が：actor_user_id ／ いつ：acted_at ／ 何を：action と変更前・変更後 ／ なぜ：reason
--   取り消しのときは、変更後の列を空（NULL）にする。
CREATE TABLE booking_logs (
    id              serial PRIMARY KEY,
    booking_id      int  NOT NULL REFERENCES bookings(id),
    actor_user_id   int  NOT NULL REFERENCES users(id),
    acted_at        timestamptz NOT NULL,
    action          text NOT NULL CHECK (action IN ('update', 'cancel')),
    reason          text NOT NULL,
    before_room_id  int  REFERENCES rooms(id),
    before_start_at timestamptz,
    before_end_at   timestamptz,
    before_title    text,
    after_room_id   int  REFERENCES rooms(id),
    after_start_at  timestamptz,
    after_end_at    timestamptz,
    after_title     text
);
