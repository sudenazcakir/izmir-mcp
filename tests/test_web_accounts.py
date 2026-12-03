"""Hesap uçları: kayıt/giriş/çıkış, kullanıcı verisi ve sohbet/canlı harita kapısı."""

from types import SimpleNamespace as NS

import pytest
from starlette.testclient import TestClient

from izmir_mcp.accounts import AuthUnavailable, MemoryAccountStore
from izmir_mcp.config import Settings
from izmir_mcp.web import create_app

ORIGIN = {"Origin": "https://testserver"}


class FakeAuth:
    def __init__(self):
        self.users: dict[str, tuple[str, str]] = {}  # e-posta -> (id, şifre)
        self.confirm = False
        self.down = False

    async def sign_up(self, email, password):
        if self.down:
            raise AuthUnavailable("down")
        if email in self.users:
            return "exists"
        self.users[email] = (f"u{len(self.users) + 1}", password)
        return "confirm" if self.confirm else (self.users[email][0], email)

    async def sign_in(self, email, password):
        if self.down:
            raise AuthUnavailable("down")
        u = self.users.get(email)
        return (u[0], email) if u and u[1] == password else None


def settings(**kw) -> Settings:
    base = dict(anthropic_api_key="test", public_base_url="https://example.onrender.com", mcp_api_key="s3cret")
    base.update(kw)
    return Settings(_env_file=None, **base)


class FakeMessages:
    def __init__(self):
        self.calls = []

    async def create(self, **kw):
        self.calls.append(kw)
        return NS(content=[NS(type="text", text="tamam")], stop_reason="end_turn")


@pytest.fixture
def env():
    auth, store, msgs = FakeAuth(), MemoryAccountStore(), FakeMessages()
    client = NS(beta=NS(messages=msgs))

    def app(**kw):
        return create_app(settings(**kw), client, auth=auth, accounts=store)

    def make(**kw):
        return TestClient(app(**kw), base_url="https://testserver")

    return NS(auth=auth, store=store, msgs=msgs, make=make, app=app)


def register(tc, email="bahar@example.com", password="gizli-sifre-1"):
    return tc.post("/api/auth/register", json={"email": email, "password": password}, headers=ORIGIN)


def login(tc, email="bahar@example.com", password="gizli-sifre-1"):
    return tc.post("/api/auth/login", json={"email": email, "password": password}, headers=ORIGIN)


ASK = {"messages": [{"role": "user", "content": "selam"}]}
CHAT = {"title": "Bornova", "at": 5, "msgs": [{"role": "user", "content": "selam"},
                                              {"role": "assistant", "content": "tamam", "places": []}]}


def test_register_sets_cookie_and_me(env):
    with env.make() as tc:
        r = register(tc, email="  Bahar@Example.com ")
        assert r.status_code == 200 and r.json() == {"email": "bahar@example.com"}
        cookie = r.headers["set-cookie"].lower()
        assert "izm_session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie and "secure" in cookie
        assert "max-age=1209600" in cookie
        assert tc.get("/api/me").json() == {"email": "bahar@example.com"}


def test_register_validation_confirm_and_exists(env):
    with env.make() as tc:
        assert register(tc, email="nope").status_code == 400
        assert register(tc, password="kisa").status_code == 400
        assert register(tc).status_code == 200
    with env.make() as tc:
        r = register(tc)
        assert r.status_code == 409 and "giriş" in r.json()["error"]
        env.auth.confirm = True
        r = register(tc, email="yeni@example.com")
        assert r.status_code == 202 and r.json()["confirm"] is True
        assert tc.get("/api/me").status_code == 401


def test_login_wrong_is_generic_401(env):
    with env.make() as tc:
        register(tc)
    with env.make() as tc:
        for r in (login(tc, password="yanlis-sifre"), login(tc, email="yok@example.com")):
            assert r.status_code == 401
            assert r.json()["error"] == "E-posta ya da şifre hatalı."
        assert login(tc).status_code == 200
        assert tc.get("/api/me").status_code == 200


def test_logout_kills_cookie(env):
    with env.make() as tc:
        register(tc)
        token = tc.cookies.get("izm_session")
        r = tc.post("/api/auth/logout", headers=ORIGIN)
        assert r.status_code == 204 and "izm_session=" in r.headers["set-cookie"]
    with env.make() as tc:
        tc.cookies.set("izm_session", token)
        assert tc.get("/api/data").status_code == 401


def test_chat_and_live_require_login(env):
    with env.make() as tc:
        r = tc.post("/api/chat", json=ASK, headers=ORIGIN)
        assert r.status_code == 401 and r.json()["auth"] is True
        assert tc.post("/api/live", json={"token": "x"}, headers=ORIGIN).status_code == 401
        assert env.msgs.calls == []
        register(tc)
        assert tc.post("/api/chat", json=ASK, headers=ORIGIN).status_code == 200


def test_data_roundtrip_two_devices(env):
    with env.make() as phone:
        register(phone)
        assert phone.get("/api/data").json() == {"favs": None, "chats": []}
        assert phone.put("/api/favs", json={"favs": {"stops": [{"key": "40010"}]}}, headers=ORIGIN).status_code == 204
        assert phone.put("/api/chats/abc1", json=CHAT, headers=ORIGIN).status_code == 204
    with env.make() as laptop:
        login(laptop)
        d = laptop.get("/api/data").json()
        assert d["favs"]["stops"][0]["key"] == "40010"
        assert d["chats"][0]["id"] == "abc1" and d["chats"][0]["msgs"][1]["places"] == []
        assert laptop.delete("/api/chats/abc1", headers=ORIGIN).status_code == 204
        assert laptop.delete("/api/data?what=favs", headers=ORIGIN).status_code == 204
        assert laptop.get("/api/data").json() == {"favs": None, "chats": []}
        assert laptop.delete("/api/data?what=everything", headers=ORIGIN).status_code == 400


def test_cannot_touch_other_users_chat(env):
    with env.make() as a:
        register(a, email="a@example.com")
        a.put("/api/chats/abc1", json=CHAT, headers=ORIGIN)
    with env.make() as b:
        register(b, email="b@example.com")
        assert b.get("/api/data").json()["chats"] == []
        assert b.delete("/api/chats/abc1", headers=ORIGIN).status_code == 204
        b.delete("/api/data?what=all", headers=ORIGIN)
    with env.make() as a:
        login(a, email="a@example.com")
        assert [c["id"] for c in a.get("/api/data").json()["chats"]] == ["abc1"]


def test_foreign_origin_rejected(env):
    with env.make() as tc:
        evil = {"Origin": "https://evil.example"}
        assert tc.post("/api/auth/register", json={"email": "a@b.co", "password": "12345678"},
                       headers=evil).status_code == 403
        register(tc)
        assert tc.put("/api/favs", json={"favs": {}}, headers=evil).status_code == 403
        assert tc.delete("/api/data?what=all", headers=evil).status_code == 403
        assert tc.post("/api/chat", json=ASK, headers=evil).status_code == 403
        assert tc.post("/api/auth/logout", headers=evil).status_code == 403
        assert tc.get("/api/me").status_code == 200


def test_bad_payloads_400(env):
    with env.make() as tc:
        register(tc)
        assert tc.put("/api/chats/BAD", json=CHAT, headers=ORIGIN).status_code == 400
        assert tc.put("/api/chats/abc", json={**CHAT, "msgs": [{"role": "user", "content": 5}]},
                      headers=ORIGIN).status_code == 400
        assert tc.put("/api/favs", json={"favs": "x"}, headers=ORIGIN).status_code == 400
        assert tc.put("/api/favs", content=b"not json", headers={**ORIGIN, "Content-Type": "application/json"}
                      ).status_code == 400
        big = {"favs": {"stops": [{"key": "x" * 400_000}]}}
        assert tc.put("/api/favs", json=big, headers=ORIGIN).status_code == 413
        assert tc.put("/api/favs", content=b'{"favs":{}}', headers={**ORIGIN, "Content-Type": "text/plain"}
                      ).status_code == 415


def test_login_rate_limited(env):
    with env.make(auth_rate_limit=3) as tc:
        codes = [login(tc, password="yanlis-sifre").status_code for _ in range(4)]
    assert codes == [401, 401, 401, 429]


def test_accounts_not_configured_503():
    with TestClient(create_app(settings(), NS(beta=NS(messages=FakeMessages()))),
                    base_url="https://testserver") as tc:
        assert login(tc).status_code == 503
        assert tc.post("/api/chat", json=ASK, headers=ORIGIN).status_code == 503
        assert tc.get("/api/me").status_code == 503


def test_auth_unavailable_503(env):
    env.auth.down = True
    with env.make() as tc:
        r = login(tc)
        assert r.status_code == 503 and set(r.json()) == {"error", "code"}
        assert "supabase" not in r.text.lower()


def test_store_down_503(env, monkeypatch):
    async def boom(*a, **k):
        raise OSError("db down: postgresql://user:pw@host")

    with env.make() as tc:
        register(tc)
        monkeypatch.setattr(env.store, "get_data", boom)
        r = tc.get("/api/data")
        assert r.status_code == 503 and "pw" not in r.text


def test_chat_rate_limit_per_user(env):
    with env.make(chat_rate_limit=1) as tc:  # aynı sunucu, aynı IP, iki kullanıcı
        register(tc, email="a@example.com")
        a = tc.cookies.get("izm_session")
        tc.cookies.clear()
        register(tc, email="b@example.com")
        b = tc.cookies.get("izm_session")
        tc.cookies.clear()

        def ask(token):
            return tc.post("/api/chat", json=ASK, headers={**ORIGIN, "Cookie": f"izm_session={token}"}).status_code

        assert [ask(a), ask(a), ask(b)] == [200, 429, 200]


def test_chat_rate_limit_per_ip(env):
    """Tek IP çok hesap açarak toplam bütçeyi tüketemez: IP başına kullanıcı sınırının CHAT_IP_FACTOR katı."""
    from izmir_mcp.web import CHAT_IP_FACTOR

    with env.make(chat_rate_limit=1) as tc:
        tokens = []
        for i in range(CHAT_IP_FACTOR + 1):
            tc.cookies.clear()
            register(tc, email=f"u{i}@example.com")
            tokens.append(tc.cookies.get("izm_session"))
        tc.cookies.clear()

        def ask(token, ip="203.0.113.7"):
            headers = {**ORIGIN, "Cookie": f"izm_session={token}", "X-Forwarded-For": ip}
            return tc.post("/api/chat", json=ASK, headers=headers).status_code

        codes = [ask(t) for t in tokens]
        assert codes == [200] * CHAT_IP_FACTOR + [429]
        assert ask(tokens[-1], ip="198.51.100.9") == 200  # başka IP'den aynı kullanıcı sorabilir


def test_deeply_nested_json_is_400(env):
    with env.make() as tc:
        body = "[" * 100_000 + "]" * 100_000
        r = tc.post("/api/auth/login", content=body, headers={**ORIGIN, "Content-Type": "application/json"})
        assert r.status_code == 400


def test_rejected_user_does_not_use_ip_budget(env):
    """Kendi sınırına takılan kullanıcının tekrar denemeleri aynı IP'deki başkalarının hakkını yemez."""
    from izmir_mcp.web import CHAT_IP_FACTOR

    with env.make(chat_rate_limit=1) as tc:
        register(tc, email="a@example.com")
        a = tc.cookies.get("izm_session")
        tc.cookies.clear()
        register(tc, email="b@example.com")
        b = tc.cookies.get("izm_session")
        tc.cookies.clear()

        def ask(token):
            headers = {**ORIGIN, "Cookie": f"izm_session={token}", "X-Forwarded-For": "203.0.113.7"}
            return tc.post("/api/chat", json=ASK, headers=headers).status_code

        assert ask(a) == 200
        assert [ask(a) for _ in range(CHAT_IP_FACTOR * 2)] == [429] * (CHAT_IP_FACTOR * 2)
        assert ask(b) == 200


def test_account_header_mismatch_is_409(env):
    """Başka sekmede hesap değiştiyse eski sekmenin yazması yeni hesaba gitmez."""
    with env.make() as tc:
        register(tc, email="b@example.com")
        r = tc.put("/api/favs", json={"favs": {}}, headers={**ORIGIN, "X-Account": "a%40example.com"})
        assert r.status_code == 409
        assert r.json()["code"] == "account_changed"
        assert tc.get("/api/data", headers={"X-Account": "a%40example.com"}).status_code == 409
        ok = tc.put("/api/favs", json={"favs": {}}, headers={**ORIGIN, "X-Account": "B%40example.com"})
        assert ok.status_code == 204


def test_logout_clears_cookie_even_if_db_fails(env, monkeypatch):
    """Veritabanı hatasında bile çerez silinir: ortak bilgisayarda sonraki kişi hesaba giremez."""
    with env.make() as tc:
        register(tc)
        assert tc.cookies.get("izm_session")

        async def boom(token):
            raise RuntimeError("db down")

        monkeypatch.setattr(env.store, "delete_session", boom)
        r = tc.post("/api/auth/logout", headers=ORIGIN)
        assert r.status_code == 503
        assert "izm_session=" in r.headers.get("set-cookie", "")
        assert not tc.cookies.get("izm_session")


def test_successful_logins_do_not_use_auth_limit(env):
    """Aynı IP'den (ör. okul Wi-Fi'ı) birçok kişi kayıt olup giriş yapabilir; yalnız başarısız denemeler sayılır."""
    with env.make(auth_rate_limit=3) as tc:  # başarısız: 3, hepsi: 9 / 10 dk
        for i in range(3):
            tc.cookies.clear()
            assert register(tc, email=f"s{i}@example.com").status_code == 200
            tc.cookies.clear()
            assert login(tc, email=f"s{i}@example.com").status_code == 200
        codes = [login(tc, password="yanlis-sifre").status_code for _ in range(4)]
    assert codes == [401, 401, 401, 429]


def test_successful_auth_loop_is_still_limited(env):
    """Başarılı girişler de sınırsız değil: döngü Supabase kotasını (sunucu IP'si) tüketmesin."""
    from izmir_mcp.web import CHAT_IP_FACTOR

    with env.make(auth_rate_limit=2) as tc:
        register(tc)
        codes = [login(tc).status_code for _ in range(2 * CHAT_IP_FACTOR + 1)]
    assert codes[: 2 * CHAT_IP_FACTOR - 1] == [200] * (2 * CHAT_IP_FACTOR - 1)
    assert codes[-1] == 429


def test_chat_ip_factor_is_configurable(env):
    """CHAT_IP_FACTOR ortam değişkeniyle IP sınırı artırılabilir (demo günü tek Wi-Fi'daki sınıf için)."""
    with env.make(chat_rate_limit=1, chat_ip_factor=5) as tc:
        tokens = []
        for i in range(6):
            tc.cookies.clear()
            register(tc, email=f"f{i}@example.com")
            tokens.append(tc.cookies.get("izm_session"))
        tc.cookies.clear()
        headers = {**ORIGIN, "X-Forwarded-For": "203.0.113.7"}
        codes = [tc.post("/api/chat", json=ASK, headers={**headers, "Cookie": f"izm_session={t}"}).status_code
                 for t in tokens]
    assert codes == [200] * 5 + [429]
