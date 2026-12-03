"""Hesap sistemi: doğrulama, oturum/veri deposu ve Supabase Auth istemcisi."""

from izmir_mcp.accounts import clean_chat, clean_email, clean_favs, valid_password


def test_clean_email():
    assert clean_email("  Bahar@Example.COM ") == "bahar@example.com"
    assert clean_email("no-at") is None
    assert clean_email(5) is None
    assert clean_email("a@b." + "c" * 260) is None
    assert clean_email("a b@c.co") is None


def test_valid_password():
    assert valid_password("12345678")
    assert not valid_password("1234567")
    assert not valid_password("x" * 73)
    assert not valid_password(12345678)


def test_clean_favs_drops_bad_and_caps():
    raw = {
        "stops": [{"key": "40010", "lat": 38.4, "lon": "x"}] + [{"key": str(i)} for i in range(40)],
        "lines": [{"key": 5}],
        "evil": [{"key": "x"}],
    }
    out = clean_favs(raw)
    assert set(out) == {"stops", "lines", "pharmacies", "weather"}
    assert len(out["stops"]) == 30
    assert out["lines"] == []
    assert out["stops"][0]["lat"] == 38.4 and out["stops"][0]["lon"] is None
    assert clean_favs("nope") is None


def test_clean_favs_dedupes_and_trims_text():
    out = clean_favs({"pharmacies": [{"key": "A|1", "name": "n" * 500}, {"key": "A|1"}]})
    assert len(out["pharmacies"]) == 1
    assert len(out["pharmacies"][0]["name"]) == 200


def test_clean_chat_rules():
    ok = {"title": "t", "at": 1, "msgs": [{"role": "user", "content": "hi"},
                                          {"role": "assistant", "content": "x", "places": []}]}
    assert clean_chat("abc123", ok)["msgs"][1]["places"] == []
    assert clean_chat("abc123", ok)["id"] == "abc123"
    assert clean_chat("ABC", ok) is None
    assert clean_chat("a" * 41, ok) is None
    assert clean_chat("a", {**ok, "msgs": [{"role": "user", "content": 5}]}) is None
    assert clean_chat("a", {**ok, "msgs": [{"role": "system", "content": "x"}]}) is None
    assert clean_chat("a", {**ok, "at": "dün"}) is None
    assert len(clean_chat("a", {**ok, "msgs": ok["msgs"] * 30})["msgs"]) == 40
    assert clean_chat("a", {**ok, "msgs": [{"role": "user", "content": "x" * 300_000}]}) is None
    assert len(clean_chat("a", {**ok, "title": "t" * 100})["title"]) == 60


# ---- oturum ve veri deposu ----

import pytest  # noqa: E402

from izmir_mcp.accounts import MemoryAccountStore, Session, token_hash  # noqa: E402


@pytest.fixture
def store():
    return MemoryAccountStore()


def chat(i, at=None, title="t"):
    return {"id": f"c{i}", "title": title, "at": i if at is None else at, "msgs": []}


async def test_session_roundtrip_and_logout(store):
    tok = await store.create_session("u1", "a@b.co", 14)
    assert len(tok) >= 40
    assert await store.get_session(tok) == Session("u1", "a@b.co")
    await store.delete_session(tok)
    assert await store.get_session(tok) is None


async def test_session_cache_dropped_on_logout(store):
    tok = await store.create_session("u1", "a@b.co", 14)
    await store.get_session(tok)  # önbelleğe girer
    store.sessions.clear()  # satır başka yoldan silindi (ör. süresi doldu ve temizlendi)
    store.cache.drop(tok)
    assert await store.get_session(tok) is None


async def test_expired_session(store):
    tok = await store.create_session("u1", "a@b.co", 0)
    assert await store.get_session(tok) is None


async def test_unknown_or_bad_token(store):
    assert await store.get_session("nope") is None
    assert await store.get_session("") is None


def test_token_hash_is_sha256():
    assert len(token_hash("x")) == 32 and token_hash("x") != token_hash("y")


async def test_only_hash_is_stored(store):
    tok = await store.create_session("u1", "a@b.co", 14)
    assert tok.encode() not in store.sessions and token_hash(tok) in store.sessions


async def test_chat_upsert_and_cap(store):
    for i in range(22):
        await store.put_chat("u1", chat(i))
    await store.put_chat("u1", chat(21, at=99, title="yeni"))
    chats = (await store.get_data("u1"))["chats"]
    assert len(chats) == 20
    assert chats[0]["id"] == "c21" and chats[0]["title"] == "yeni"
    assert [c["at"] for c in chats] == sorted((c["at"] for c in chats), reverse=True)
    assert "c0" not in {c["id"] for c in chats}


async def test_users_isolated(store):
    await store.put_chat("u1", chat(1))
    await store.put_favs("u1", {"stops": [{"key": "1"}]})
    await store.delete_chat("u2", "c1")
    await store.wipe("u2", "all")
    assert await store.get_data("u2") == {"favs": None, "chats": []}
    d = await store.get_data("u1")
    assert len(d["chats"]) == 1 and d["favs"] == {"stops": [{"key": "1"}]}


async def test_wipe_variants(store):
    await store.put_chat("u1", chat(1))
    await store.put_favs("u1", {"stops": []})
    await store.wipe("u1", "favs")
    assert await store.get_data("u1") == {"favs": None, "chats": [chat(1)]}
    await store.put_favs("u1", {"stops": []})
    await store.wipe("u1", "chats")
    assert await store.get_data("u1") == {"favs": {"stops": []}, "chats": []}
    await store.put_chat("u1", chat(2))
    await store.wipe("u1", "all")
    assert await store.get_data("u1") == {"favs": None, "chats": []}
