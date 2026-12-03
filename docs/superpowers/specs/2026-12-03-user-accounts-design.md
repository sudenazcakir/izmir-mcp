# Kullanıcı hesapları ve bulutta kayıt — tasarım

Tarih: 2026-12-03 · Sorumlu: Bahar · İnceleyen: Sude

## Neden

Hoca, favorilerin ve kayıtlı sohbetlerin cihazda değil, kullanıcı hesabına bağlı olarak bulutta tutulmasını istedi.
Bugün `static/index.html` bunları `localStorage`'da (`izm:favs`, `izm:chats`) tutuyor; hesap yok, sunucuya hiçbir
şey gitmiyor.

**Bitti sayılır:** aynı hesapla başka bir cihazdan girince favoriler ve sohbetler görünüyor; PR Sude tarafından
onaylandı.

## Hedefler

- E-posta + şifre ile kayıt ve giriş. **Giriş zorunlu:** girişsiz kullanıcı yalnız giriş/kayıt ekranını görür.
- Favoriler ve sohbetler kullanıcıya bağlı olarak Supabase Postgres'te saklanır, her cihazda aynı görünür.
- Çıkış yap. Menüde giriş yapan e-posta görünür.
- TR/EN dil desteği giriş ekranında da çalışır.

## Hedef olmayanlar (bu PR'da yok)

- Şifremi unuttum / şifre değiştirme, hesap silme, Google vb. ile giriş.
- E-posta doğrulaması (Supabase panelinde **kapalı**; kod açık olduğu durumu da karşılar, bkz. Kayıt).
- Cihazdaki eski `izm:favs` / `izm:chats` verisini hesaba aktarmak (proje henüz yayında değil; eski kayıt silinir).
- Çevrimdışı çalışma.

## Olmaması gerekenler (çalışsa bile başarısızlık sayılır)

- Supabase anahtarlarının ya da oturum jetonunun sayfaya, JS'e, loglara veya hata mesajlarına sızması.
- Bir kullanıcının başka bir kullanıcının verisini okuyabilmesi/yazabilmesi.
- Girişsiz birinin `/api/chat` üzerinden Claude harcaması yaptırabilmesi.
- `/mcp` (Claude Desktop) bağlantısının bozulması.
- Supabase'in herkese açık REST ucunun (anon anahtarla) tablolarımıza erişebilir hale gelmesi.

## Yaklaşımlar

1. **Kendi girişimiz** (scrypt + kendi kullanıcı tablomuz). Bağımlılık yok, her şey bizde; ama şifre saklamayı biz
   yazarız, ileride doğrulama/sıfırlama için e-posta altyapısı da bizde olur.
2. **Supabase Auth, sunucu üzerinden** — *seçilen.* Kullanıcı kaydı ve şifre doğrulaması Supabase'te (`auth.users`);
   `web.py` Supabase Auth REST API'sini `httpx` ile çağırır, başarılı girişten sonra kendi oturum çerezini verir.
   Şifreyi biz saklamayız; ileride doğrulama ve sıfırlama Supabase'ten hazır gelir. Yeni Python bağımlılığı yok.
3. **Supabase Auth, tarayıcıdan (supabase-js).** Harici JS kütüphanesi (CSP'yi gevşetir ya da kopyalanmalı), anon
   anahtar sayfada ve tablolar için RLS politikaları gerekir. Bugünkü "RLS açık, politika yok" duruşunu bozduğu için
   elendi.

Bahar 2'yi seçti; giriş zorunlu (C), e-posta doğrulaması kapalı.

## Mimari

```
tarayıcı ──(e-posta, şifre)──> /api/auth/login ──httpx──> Supabase Auth (/auth/v1/token?grant_type=password)
         <──Set-Cookie: izm_session (HttpOnly)──           <── user.id, user.email
tarayıcı ──(çerez)──> /api/data, /api/favs, /api/chats/{id} ──psycopg──> Supabase Postgres (user_favorites, user_chats)
tarayıcı ──(çerez)──> /api/chat, /api/live   (oturum yoksa 401)
Claude Desktop ──Bearer MCP_API_KEY──> /mcp   (değişmez)
```

Supabase'in döndürdüğü access/refresh jetonları **saklanmaz**; yalnız kimliği doğrulamak için kullanılır. Oturum
bizim `app_sessions` tablomuzdadır, böylece çıkış gerçekten oturumu bitirir.

### Yeni ayarlar (`config.py`, `.env.example`, `render.yaml` — `sync: false`)

| Ad | Açıklama |
|----|----------|
| `SUPABASE_URL` | `https://<proje>.supabase.co` (Project Settings > API) |
| `SUPABASE_ANON_KEY` | publishable/anon anahtar. Yalnız sunucuda durur, sayfaya gönderilmez. |
| `SESSION_DAYS` | oturum süresi, varsayılan 14 |
| `AUTH_RATE_LIMIT` | IP başına 10 dakikada giriş+kayıt denemesi, varsayılan 10 |

`DATABASE_URL` zaten var. Hesap sistemi için `SUPABASE_URL`, `SUPABASE_ANON_KEY` ve `DATABASE_URL` üçü de gerekir.
Biri eksikse hesap uçları 503 "Hesap sistemi yapılandırılmadı" döner ve giriş ekranı bunu gösterir (fail closed);
herkese açık ortamda başlangıçta log'a hata yazılır (bugünkü `MCP_API_KEY` uyarısı gibi).

### Veritabanı — `supabase/migrations/0002_accounts.sql` (tekrar çalıştırılabilir)

```sql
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

alter table app_sessions   enable row level security;  -- politika yok: REST ucundan erişilemez
alter table user_favorites enable row level security;
alter table user_chats     enable row level security;
```

Favoriler kullanıcı başına tek belge (küçük, hep birlikte değişir). Sohbetler satır satır: iki cihazda açılan
farklı sohbetler birbirinin üstüne yazmaz. Süresi dolan oturumlar her girişte o kullanıcı için temizlenir.

### Sunucu — yeni modül `src/izmir_mcp/accounts.py`

- `SupabaseAuth` (httpx; testte `MockTransport`):
  - `sign_up(email, password)` → `POST /auth/v1/signup`. Yanıtta oturum varsa kullanıcı döner; yoksa (doğrulama
    açık) "e-postanı doğrula" durumu döner.
  - `sign_in(email, password)` → `POST /auth/v1/token?grant_type=password` → `(user_id, email)` ya da `None`.
  - Supabase'e giden çağrılar `http.get_json` değil; devre kesiciye `Supabase Auth` kaynağı olarak kaydedilir
    (art arda hata → kısa süre 503, Supabase'i boşuna yormaz). Yanlış şifre / var olan e-posta gibi 4xx cevaplar
    hata sayılmaz; yalnız 5xx, zaman aşımı ve bağlantı hataları sayılır.
  - Supabase'in kendi IP başı sınırı var ve tüm istekler Render'ın tek IP'sinden gider: giriş/kayıt için toplamda
    5 dakikada ~30 deneme. Supabase 429 dönerse kullanıcıya "Şu an çok fazla deneme var, biraz sonra tekrar dene"
    (503) gösterilir. Gerekirse Supabase > Authentication > Rate Limits'ten artırılır. *(Claude'un kararı)*
- `AccountStore` arayüzü; `PgAccountStore` (psycopg, `db.py` deseni) ve testler için `MemoryAccountStore`:
  `create_session / get_session / delete_session / get_data / put_favs / put_chat / delete_chat / wipe`.
- Doğrulama (sayfadaki `loadFavs` / `loadChats` kurallarının sunucu karşılığı): favori türleri
  `stops, lines, pharmacies, weather`, tür başına ≤30, alanlar `key,name,address,phone` (str, kısaltılır) ve
  `lat,lon` (sayı); sohbet ≤20 (fazlası en eski `at`'a göre silinir), sohbet başına ≤40 mesaj, `role` user/assistant,
  `content` str; asistan mesajındaki ek alanlar (`places, trip, live, weather, nearMe`) olduğu gibi saklanır ama
  sohbet başına JSON boyutu ≤256 KB, istek gövdesi ≤300 KB. Biçimi tutmayan istek 400.

### Uçlar (`web.py`)

| Uç | Girdi | Çıktı |
|----|-------|-------|
| `POST /api/auth/register` | `{email, password}` | 200 `{email}` + çerez · 202 `{confirm: true}` · 400 geçersiz · 409 "kayıt yapılamadı, hesabın varsa giriş yap" |
| `POST /api/auth/login` | `{email, password}` | 200 `{email}` + çerez · 401 "E-posta ya da şifre hatalı" (hangi alanın yanlış olduğu söylenmez) |
| `POST /api/auth/logout` | — | 204, oturum satırı silinir, çerez silinir |
| `GET /api/me` | — | 200 `{email}` · 401 |
| `GET /api/data` | — | `{favs, chats}` (sohbetler `at`'a göre yeniden eskiye) |
| `PUT /api/favs` | `{favs}` | 204 (tamamı değişir) |
| `PUT /api/chats/{id}` | `{title, at, msgs}` | 204 (yoksa ekler, varsa günceller) |
| `DELETE /api/chats/{id}` | — | 204 |
| `DELETE /api/data?what=chats\|favs\|all` | — | 204 |

- `/api/chat` ve `/api/live` oturum ister; yoksa 401 `{"error": ..., "auth": true}`. Sohbet hız sınırı IP yerine
  **kullanıcı kimliğine** göre (`CHAT_RATE_LIMIT`); toplam sınır (`CHAT_GLOBAL_RATE_LIMIT`) aynen kalır.
- Giriş/kayıt: IP başına `AUTH_RATE_LIMIT` (10 dk). E-posta küçük harfe çevrilir, ≤254 karakter, basit biçim
  kontrolü. Şifre 8–72 karakter (sunucu ve sayfa aynı kuralı uygular).

### Oturum ve güvenlik

- Çerez `izm_session` = `secrets.token_urlsafe(32)`; `HttpOnly; SameSite=Lax; Path=/; Max-Age=SESSION_DAYS gün`;
  herkese açık ortamda `Secure`. Veritabanında yalnız sha256'sı durur.
- Doğrulanmış oturumlar 60 sn bellekte tutulur (her istekte DB'ye bağlanmamak için); çıkışta bellekten de silinir.
  Render tek örnek çalıştığı için bu yeterli.
- CSRF: `SameSite=Lax` + durum değiştiren her `/api/*` isteğinde `Origin` başlığı varsa sitenin kendi kökenine eşit
  olmalı (değilse 403) + gövde `application/json` olmalı.
- Hata mesajları iç bilgi göstermez: Supabase'in ham hatası yalnız log'a (e-posta ve şifre olmadan) yazılır.
- Kullanıcı verisi sorgularında `user_id` her zaman oturumdan gelir, istekten asla alınmaz.
- Sohbet kimliği (`{id}`) yalnız `[a-z0-9]`, en fazla 40 karakter; değilse 400. *(Claude'un kararı)*

### Sayfa (`static/index.html`)

- Açılışta `GET /api/me`: 401 ise tam ekran giriş/kayıt kartı (e-posta, şifre, "Giriş yap", "Hesap oluştur" geçişi,
  hata satırı, dil seçici). Başarılıysa `GET /api/data` ile favoriler ve sohbetler belleğe alınır.
- `loadFavs` / `loadChats` bellekteki hesap verisini okur; `toggleFav`, sohbet silme ve `saveChat` sunucuya yazar
  (iyimser: ekran hemen güncellenir, yazma başarısızsa kısa uyarı gösterilir ve veri yeniden çekilir).
- Herhangi bir istek 401 dönerse (oturum bitti) giriş ekranı açılır.
- Menünün altında e-posta ve "Çıkış yap". "🔒 Yalnız bu cihazda saklanır" gibi metinler "Hesabında saklanır" olur;
  silme onay metinlerinden "bu cihazdaki" kalkar.
- Sekmeler arası `storage` olayı favoriler/sohbetler için kalkar; yerine sekme tekrar görünür olduğunda
  (`visibilitychange`) `GET /api/data` ile yenilenir.
- `localStorage`'daki `izm:favs` ve `izm:chats` açılışta bir kez silinir. `izm:lang`, `izm:ui`, `izm:city` ve
  `sessionStorage`'daki açık sohbet cihazda kalır.
- CSP değişmez (`connect-src 'self'` yeterli), yeni JS kütüphanesi yok.

## Testler (`tests/test_accounts.py`)

Sahte Supabase (`httpx.MockTransport`) + `MemoryAccountStore` ile: kayıt (oturumlu / doğrulama bekleyen / var olan
e-posta), giriş doğru/yanlış, çıkıştan sonra çerezin işe yaramaması, süresi dolan oturum, `/api/chat` ve `/api/live`
girişsiz 401, kullanıcı A'nın B'nin sohbetini silememesi/görememesi, favori ve sohbet doğrulama sınırları, yabancı
`Origin` 403, giriş hız sınırı, hesap ayarları eksikken 503, sohbet hız sınırının kullanıcıya göre işlemesi.
Mevcut `test_web.py` sohbet testleri oturum açılmış istemciyle çalışacak şekilde güncellenir.

## Kurulum adımları (README'ye girer)

1. Supabase > Authentication > Sign In / Providers > Email: **Confirm email kapalı**.
2. SQL Editor'de `0002_accounts.sql` çalıştırılır.
3. Render'a `SUPABASE_URL`, `SUPABASE_ANON_KEY` eklenir (değerler sohbete/commit'e yapıştırılmaz).
4. Teknik rapora not: üretimde e-posta doğrulaması açılır ve özel SMTP kullanılır.

## Geliştiriciye bırakılanlar

- Giriş kartının görsel ayrıntıları (mevcut tema değişkenleri ve buton stilleriyle).
- Kısa uyarı ("kaydedilemedi") için mevcut hata/bildirim öğelerinden hangisinin kullanılacağı.

## Not

Sude `index.html` üzerinde aktif çalışıyor (#15, #16). Bu iş sürerken onun `index.html`'de büyük değişiklik
yapmaması ya da önce onunkinin birleştirilmesi conflict'i azaltır.
