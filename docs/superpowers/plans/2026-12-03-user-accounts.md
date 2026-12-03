# Kullanıcı hesapları ve bulutta kayıt — uygulama planı

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Girişi zorunlu e-posta/şifre hesapları; favoriler ve sohbetler kullanıcıya bağlı olarak Supabase Postgres'te.

**Architecture:** `web.py` kayıt/girişi Supabase Auth REST API'sine `httpx` ile iletir, başarılı olunca kendi
`izm_session` çerezini verir (sha256'sı `app_sessions` tablosunda). Veri uçları `accounts.py` içindeki
`AccountStore` (Postgres; testte bellek) üzerinden çalışır. `index.html` `localStorage` yerine bu uçları kullanır.

**Tech Stack:** Python 3.12, Starlette, httpx, psycopg 3, pytest; düz JS (yeni kütüphane yok).

**Spec:** `docs/superpowers/specs/2026-12-03-user-accounts-design.md`

## Global Constraints

- Yeni Python ya da JS bağımlılığı yok. CSP değişmez.
- Çerez adı `izm_session`; `HttpOnly; SameSite=Lax; Path=/`; herkese açık ortamda `Secure`; `Max-Age = SESSION_DAYS gün` (varsayılan 14).
- Şifre 8–72 karakter; e-posta küçük harf, ≤254 karakter.
- Favori türleri `stops, lines, pharmacies, weather`, tür başına ≤30; sohbet ≤20; sohbet başına ≤40 mesaj; sohbet JSON ≤256 KB; istek gövdesi ≤300 KB.
- Sohbet kimliği `^[a-z0-9]{1,40}$`.
- `AUTH_RATE_LIMIT` = 10 (IP başına, 10 dk). Sohbet sınırı kullanıcı kimliğine göre.
- Supabase anahtarı, jetonlar, e-posta ve şifre loglara ve hata mesajlarına girmez.
- `user_id` yalnız oturumdan alınır. `/mcp` davranışı değişmez.
- Hesap ayarlarından biri (`SUPABASE_URL`, `SUPABASE_ANON_KEY`, `DATABASE_URL`) eksikse hesap uçları 503.
- Commit mesajları İngilizce; Claude atıf satırı yok.

## Review Focus

1. Oturum çerezi geçerli ama oturum satırı silinmiş (başka cihazda çıkış değil; yalnız bu cihaz) → bu cihazda bellek önbelleği temizlenmiş olmalı, istek 401.
2. Aynı sohbet iki cihazdan kaydedildi → son yazan kazanır, ikinci satır oluşmaz (upsert).
3. Supabase'e ulaşılamıyor (zaman aşımı) → giriş 503 "Hesap sistemine şu an ulaşılamıyor", 500 değil; devre kesici açılır.
4. Bozuk/eksik alanlı sohbet mesajı (ör. `content` sayı) → 400, veritabanına yazılmaz.
5. Sayfada oturum ortasında süresi dolar → herhangi bir 401'de giriş ekranı açılır, yazılmamış favori kaybolduğu söylenir.

Her biri aşağıdaki görevlerde testle bağlandı (1 → Görev 2, 2 → Görev 2, 3 → Görev 3, 4 → Görev 1, 5 → Görev 5 elle kontrol).

---

### Görev 1: Doğrulama fonksiyonları, ayarlar, migration

**Files:**
- Create: `src/izmir_mcp/accounts.py` (bu görevde yalnız doğrulama kısmı)
- Create: `supabase/migrations/0002_accounts.sql` (spec'teki SQL aynen)
- Modify: `src/izmir_mcp/config.py` (`supabase_url: str | None = None`, `supabase_anon_key: str | None = None`, `session_days: int = 14`, `auth_rate_limit: int = 10`; `accounts_configured` özelliği: üçü de doluysa True)
- Test: `tests/test_accounts.py`

**Interfaces:**
- Produces: `clean_email(raw) -> str | None`, `valid_password(raw) -> bool`, `clean_favs(raw) -> dict[str, list[dict]] | None`, `clean_chat(chat_id, raw) -> dict | None` (dönen: `{"id","title","at","msgs"}`), `CHAT_ID_RE`, sabitler `FAV_MAX=30, CHAT_MAX=20, CHAT_MSGS=40, MAX_CHAT_BYTES=256_000, MAX_BODY_BYTES=300_000`.

- [ ] **Step 1: Testleri yaz**

```python
def test_clean_email():
    assert clean_email("  Bahar@Example.COM ") == "bahar@example.com"
    assert clean_email("no-at") is None and clean_email(5) is None and clean_email("a@b." + "c" * 260) is None

def test_valid_password():
    assert valid_password("12345678") and not valid_password("1234567") and not valid_password("x" * 73)

def test_clean_favs_drops_bad_and_caps():
    raw = {"stops": [{"key": "40010", "lat": 38.4}] + [{"key": str(i)} for i in range(40)], "lines": [{"key": 5}], "evil": [{"key": "x"}]}
    out = clean_favs(raw)
    assert set(out) == {"stops", "lines", "pharmacies", "weather"}
    assert len(out["stops"]) == 30 and out["lines"] == [] and out["stops"][0]["lat"] == 38.4
    assert clean_favs("nope") is None

def test_clean_chat_rules():
    ok = {"title": "t", "at": 1, "msgs": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "x", "places": []}]}
    assert clean_chat("abc123", ok)["msgs"][1]["places"] == []
    assert clean_chat("ABC", ok) is None and clean_chat("a" * 41, ok) is None
    assert clean_chat("a", {**ok, "msgs": [{"role": "user", "content": 5}]}) is None          # Review Focus 4
    assert clean_chat("a", {**ok, "msgs": [{"role": "system", "content": "x"}]}) is None
    assert len(clean_chat("a", {**ok, "msgs": ok["msgs"] * 30})["msgs"]) == 40              # son 40 tutulur
    assert clean_chat("a", {**ok, "msgs": [{"role": "user", "content": "x" * 300_000}]}) is None
```

- [ ] **Step 2:** `uv run pytest tests/test_accounts.py -q` → import hatasıyla FAIL.
- [ ] **Step 3:** Fonksiyonları yaz. Favori alanları `key,name,address,phone` (str, 200 karaktere kısalt), `lat,lon` (sonlu sayı, değilse None); aynı `key` tekrar etmez. Başlık 60 karaktere kısaltılır; `at` sonlu sayı olmalı.
- [ ] **Step 4:** Testler PASS; `uv run ruff check`.
- [ ] **Step 5:** Commit `Add account validation, settings and accounts migration`.

### Görev 2: AccountStore (oturum + veri)

**Files:**
- Modify: `src/izmir_mcp/accounts.py`
- Test: `tests/test_accounts.py`, `tests/test_accounts_pg.py` (yerel Postgres varsa çalışır, yoksa `pytest.skip`)

**Interfaces:**
- Consumes: Görev 1'in `clean_*` çıktıları (store doğrulanmış veri alır).
- Produces:
  - `@dataclass Session: user_id: str; email: str`
  - `class AccountStore(Protocol)`: `async create_session(user_id, email, days) -> str` (ham jeton döner), `async get_session(token) -> Session | None`, `async delete_session(token) -> None`, `async get_data(user_id) -> dict` (`{"favs": ..., "chats": [...]}` `at` azalan), `async put_favs(user_id, favs) -> None`, `async put_chat(user_id, chat) -> None` (upsert, sonra 20'den fazlasını en eski `at`'a göre siler), `async delete_chat(user_id, chat_id) -> None`, `async wipe(user_id, what: Literal["chats","favs","all"]) -> None`
  - `MemoryAccountStore`, `PgAccountStore(database_url)`
  - `class SessionCache` (60 sn): `get(token)`, `put(token, Session)`, `drop(token)`; `get_session` önce buna bakar.
  - `token_hash(token) -> bytes` (sha256)

- [ ] **Step 1: Testleri yaz** (`MemoryAccountStore` ile; aynı testler `test_accounts_pg.py`'de `PgAccountStore` için parametrelenir)

```python
async def test_session_roundtrip_and_logout(store):
    tok = await store.create_session("u1", "a@b.co", 14)
    assert (await store.get_session(tok)).user_id == "u1"
    await store.delete_session(tok)
    assert await store.get_session(tok) is None                  # Review Focus 1 (önbellek de düşer)

async def test_expired_session(store, monkeypatch): ...          # süre 0 gün → None

async def test_chat_upsert_and_cap(store):
    for i in range(22):
        await store.put_chat("u1", {"id": f"c{i}", "title": "t", "at": i, "msgs": []})
    await store.put_chat("u1", {"id": "c21", "title": "yeni", "at": 99, "msgs": []})   # Review Focus 2
    chats = (await store.get_data("u1"))["chats"]
    assert len(chats) == 20 and chats[0]["title"] == "yeni" and {c["id"] for c in chats} >= {"c21"}

async def test_users_isolated(store):
    await store.put_chat("u1", {"id": "x", "title": "t", "at": 1, "msgs": []})
    await store.delete_chat("u2", "x")
    assert (await store.get_data("u2"))["chats"] == [] and len((await store.get_data("u1"))["chats"]) == 1

async def test_wipe_favs_only(store): ...                        # wipe("favs") sohbetlere dokunmaz
```

- [ ] **Step 2:** FAIL doğrula.
- [ ] **Step 3:** Uygula. `PgAccountStore` her çağrıda `db.py` gibi kısa bağlantı açar (`connect_timeout=5`); `create_session` aynı kullanıcının süresi dolmuş satırlarını siler. Pg testi için: `initdb` ile geçici küme, `create schema auth; create table auth.users(id uuid primary key);` sonra `0002_accounts.sql`.
- [ ] **Step 4:** İki test dosyası PASS.
- [ ] **Step 5:** Commit `Add account store with hashed sessions`.

### Görev 3: Supabase Auth istemcisi

**Files:**
- Modify: `src/izmir_mcp/accounts.py`
- Test: `tests/test_accounts.py`

**Interfaces:**
- Produces: `SOURCE_AUTH = "Supabase Auth"`, `class AuthUnavailable(Exception)`, `class SupabaseAuth(url, anon_key, client: httpx.AsyncClient | None = None)`:
  - `async sign_in(email, password) -> tuple[str, str] | None` (user_id, email; yanlış bilgi → None)
  - `async sign_up(email, password) -> tuple[str, str] | Literal["confirm", "exists"]`
  - Supabase 429, 5xx, zaman aşımı → `AuthUnavailable`; devre açıkken istek atmadan `AuthUnavailable`.

- [ ] **Step 1: Testleri yaz** (`httpx.MockTransport` ile)

```python
async def test_sign_in_ok_and_wrong():   # 200 {"user":{"id":"u1","email":"a@b.co"}} / 400 → None; apikey başlığı gider
async def test_sign_up_variants():       # session var → (id,email); session null → "confirm"; 422 user_already_exists → "exists"
async def test_auth_down_opens_breaker():   # Review Focus 3
    # 3 kez httpx.ConnectTimeout → her biri AuthUnavailable; 4. çağrıda transport hiç çağrılmaz
async def test_wrong_password_does_not_trip_breaker():  # 5 kez 400 → breaker kapalı kalır
```

- [ ] **Step 2:** FAIL. **Step 3:** Uygula (`breakers.allow / record_success / record_failure / release`, `cache.py`'deki Redis deseni). **Step 4:** PASS. **Step 5:** Commit `Add Supabase Auth client behind circuit breaker`.

### Görev 4: Web uçları ve sohbet/canlı kapısı

**Files:**
- Modify: `src/izmir_mcp/web.py` (`create_app(settings, client, *, auth=None, accounts=None)`; verilmezse ayarlardan kurulur)
- Modify: `tests/test_web.py` (mevcut `/api/chat` ve `/api/live` testleri giriş yapılmış istemciyle: yardımcı `logged_in(tc)` çerez koyar)
- Test: `tests/test_web_accounts.py`

**Interfaces:**
- Consumes: Görev 1–3.
- Produces: spec'teki uç tablosu aynen; `401` gövdesi `{"error": ..., "auth": true}`; `current_session(request) -> Session | None`; `same_origin(request) -> bool`.

- [ ] **Step 1: Testleri yaz**

```python
def test_register_sets_cookie_and_me():          # 200 {"email"}; Set-Cookie HttpOnly, SameSite=Lax, Secure; /api/me 200
def test_register_confirm_and_exists():           # 202 {"confirm": true}; 409
def test_login_wrong_is_generic_401():            # mesaj "E-posta ya da şifre hatalı"
def test_logout_kills_cookie():                   # çıkıştan sonra eski çerezle /api/data 401
def test_chat_and_live_require_login():           # 401 {"auth": true}, Claude çağrılmaz
def test_data_roundtrip_two_devices():            # iki TestClient, aynı hesap: biri PUT favs+chat, diğeri GET görür
def test_cannot_touch_other_users_chat():         # B, A'nın sohbet kimliğiyle DELETE → A'nınki durur
def test_foreign_origin_rejected():               # Origin: https://evil.example → 403
def test_bad_payloads_400():                      # büyük gövde, kötü id, kötü favs
def test_login_rate_limited():                    # 11. deneme 429
def test_accounts_not_configured_503():           # supabase_url yok → /api/auth/login 503, /api/chat 503
def test_auth_unavailable_503():                  # AuthUnavailable → 503, gövdede iç bilgi yok
def test_chat_rate_limit_per_user():              # aynı IP iki kullanıcı: biri sınırı doldurunca diğeri sorabilir
```

- [ ] **Step 2:** FAIL. **Step 3:** Uygula; durum değiştiren uçlarda sıra: Origin → oturum → gövde boyutu (`Content-Length` ve okunan bayt) → JSON → doğrulama. Supabase ham hatası yalnız `log.warning("auth failed: %s", status)` olarak loglanır.
- [ ] **Step 4:** `uv run pytest -q` tamamı PASS, `uv run ruff check` temiz.
- [ ] **Step 5:** Commit `Require login for chat and add account/data endpoints`.

### Görev 5: Sayfa (giriş ekranı ve bulut kaydı)

**Files:**
- Modify: `src/izmir_mcp/static/index.html`
- Test: `tests/test_web.py` içinde sayfa içeriği için küçük kontroller (giriş formu var, `izm:favs` yazılmıyor)

**Interfaces:**
- Consumes: Görev 4 uçları.
- Produces: `api(path, opts)` yardımcı fonksiyonu (401'de `showAuth()`), `account = {email, favs, chats}` bellek durumu.

- [ ] **Step 1:** `test_page_has_login_form_and_no_device_store`: sayfada `id="auth"` formu, `autocomplete="current-password"`, `"izm:favs"` için `setItem` yok.
- [ ] **Step 2:** FAIL. **Step 3:** Uygula:
  - Giriş kartı: e-posta, şifre, "Giriş yap" / "Hesap oluştur" geçişi, hata satırı (`aria-live`), dil seçici; TR/EN metinleri `I18N`'e.
  - `loadFavs` / `loadChats` `account`'tan okur; `toggleFav` → `PUT /api/favs`; sohbet silme → `DELETE /api/chats/{id}`; `saveChat` → `PUT /api/chats/{id}`; "sil" düğmeleri → `DELETE /api/data?what=`. Yazma hatasında kısa uyarı + `GET /api/data`.
  - Açılışta `izm:favs`, `izm:chats` silinir; `storage` dinleyicisinde favori/sohbet kısmı kalkar, `visibilitychange` ile yenileme eklenir.
  - Menü altına e-posta + "Çıkış yap"; "bu cihazda" metinleri "hesabında" olur.
- [ ] **Step 4:** Testler PASS; sayfayı yerelde sahte auth ile açıp (Görev 6'daki geliştirme komutu) Playwright ekran görüntüsüyle giriş → favori → çıkış → tekrar giriş akışı kontrol edilir; Review Focus 5 için oturum satırı silinip yıldıza basılır, giriş ekranı açılmalı.
- [ ] **Step 5:** Commit `Add login screen and cloud-backed favorites/chats to the page`.

### Görev 6: Belgeler ve dağıtım ayarları

**Files:**
- Modify: `README.md` (yeni "Kullanıcı hesapları" bölümü: spec'teki 4 kurulum adımı), `.env.example` (`SUPABASE_URL=`, `SUPABASE_ANON_KEY=`, `SESSION_DAYS=14`, `AUTH_RATE_LIMIT=10`, açıklamalı), `render.yaml` (iki `sync: false` değişken)

- [ ] **Step 1:** Düzenle. **Step 2:** `uv run pytest -q` ve `uv run ruff check` son kez. **Step 3:** Commit `Document account setup`.
- [ ] **Step 4:** Dalı it, İngilizce PR aç (Claude atıf satırı yok), Sude'yi reviewer olarak öner.
