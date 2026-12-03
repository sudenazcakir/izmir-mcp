-- Kullanıcı hesapları: oturumlar, favoriler ve sohbetler.
-- Kullanıcılar Supabase Auth'ta (auth.users). Supabase SQL Editor'de çalıştır ya da:
--   psql "$DATABASE_URL" -f supabase/migrations/0002_accounts.sql
-- Tekrar çalıştırılabilir (idempotent).

create table if not exists app_sessions (
    token_hash  bytea primary key,                 -- sha256(çerezdeki jeton); jetonun kendisi saklanmaz
    user_id     uuid not null references auth.users(id) on delete cascade,
    email       text not null,
    created_at  timestamptz not null default now(),
    expires_at  timestamptz not null
);
create index if not exists app_sessions_user on app_sessions (user_id);

create table if not exists user_favorites (
    user_id     uuid primary key references auth.users(id) on delete cascade,
    data        jsonb not null,                    -- {stops:[], lines:[], pharmacies:[], weather:[]}
    updated_at  timestamptz not null default now()
);

create table if not exists user_chats (
    user_id     uuid not null references auth.users(id) on delete cascade,
    id          text not null,                     -- sayfanın ürettiği sohbet kimliği
    title       text not null,
    at          bigint not null,                   -- ms, sayfadaki `at`
    msgs        jsonb not null,
    updated_at  timestamptz not null default now(),
    primary key (user_id, id)
);

-- RLS açık, politika yok: Supabase'in herkese açık REST ucundan (anon anahtar) bu tablolara erişilemez.
-- Sunucu DATABASE_URL ile bağlanır.
alter table app_sessions   enable row level security;
alter table user_favorites enable row level security;
alter table user_chats     enable row level security;
