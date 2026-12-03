"""PgAccountStore'u gerçek bir Postgres'te dener. Yalnız TEST_DATABASE_URL verilirse çalışır (boş bir test
veritabanı olmalı; içine auth.users taklidi ve 0002 migration'ı kurulur). Örnek:
    TEST_DATABASE_URL=postgresql://postgres@localhost:5432/izmir_test uv run pytest tests/test_accounts_pg.py
"""

import os
from pathlib import Path

import pytest

from izmir_mcp.accounts import PgAccountStore, Session

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL yok")
U1, U2 = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
MIGRATION = Path(__file__).parent.parent / "supabase/migrations/0002_accounts.sql"


@pytest.fixture
async def store():
    import psycopg

    async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
        await conn.execute("drop table if exists app_sessions, user_favorites, user_chats")
        await conn.execute("create schema if not exists auth")
        await conn.execute("create table if not exists auth.users (id uuid primary key)")
        await conn.execute(f"insert into auth.users values ('{U1}'), ('{U2}') on conflict do nothing")
        await conn.execute(MIGRATION.read_text("utf-8"))
    return PgAccountStore(URL)


async def test_pg_session_and_data(store):
    tok = await store.create_session(U1, "a@b.co", 14)
    assert await store.get_session(tok) == Session(U1, "a@b.co")
    await store.delete_session(tok)
    assert await store.get_session(tok) is None
    assert await store.get_session(await store.create_session(U1, "a@b.co", 0)) is None

    await store.put_favs(U1, {"stops": [{"key": "1"}]})
    for i in range(22):
        await store.put_chat(U1, {"id": f"c{i}", "title": "t", "at": i, "msgs": [{"role": "user", "content": "ğ"}]})
    await store.delete_chat(U2, "c21")
    d = await store.get_data(U1)
    assert d["favs"] == {"stops": [{"key": "1"}]}
    assert len(d["chats"]) == 20 and d["chats"][0]["id"] == "c21" and d["chats"][0]["msgs"][0]["content"] == "ğ"
    await store.wipe(U1, "all")
    assert await store.get_data(U1) == {"favs": None, "chats": []}
