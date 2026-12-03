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
