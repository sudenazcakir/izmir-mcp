# İzmir Open Data MCP

İzmir Büyükşehir Belediyesi açık verisini (ESHOT, Metro, İZBAN, İZDENİZ, eczaneler) **MCP araçları**
olarak sunan sunucu ve bu araçları kullanan bir **web sohbet sitesi**: kullanıcı siteye sorusunu yazar,
Claude API araçlarımızı çağırarak cevaplar. Yaşar Üniversitesi, Güz 2026 dönem projesi
(Proje 09). Ekip: Sude Naz Çakır, Bahar Dokur.

> "Bornova Metro durağına sıradaki otobüs ne zaman?"  
> "Buca'da nöbetçi eczane hangisi?"

## Araçlar

| Araç | Ne yapar | Kaynak |
|---|---|---|
| `get_stop_arrivals(stop, limit=8)` | Durağa yaklaşan otobüsler ve **tahmini** varış dakikası. `stop` durak numarası (`40010`) ya da ad (`Bornova Metro`) olabilir. | ESHOT canlı, İBB CBS yakın duraklar |
| `plan_transit_trip(origin, destination, origin_lat?, origin_lon?)` | İki yer arasında **aktarmasız** Metro, İZBAN, vapur ve otobüs seçenekleri; yürüme + bekleme + yolculuk süresiyle en hızlısı başta, sıradaki kalkış saatleri ve Google Haritalar bağlantısı (aktarmalı rotalar için). | Metro/İZBAN/İZDENİZ tarifeleri, ESHOT canlı |
| `find_pharmacies(district, on_duty=True, limit=5, lat?, lon?)` | İlçedeki nöbetçi (ya da tüm) eczaneler, ilçe merkezine uzaklığa göre sıralı. | İzmir Eczacı Odası / İBB |
| `get_air_quality(district, lat?, lon?, hours=12)` | Şu anki Avrupa Hava Kalitesi İndeksi ve düzeyi, kirletici değerleri, önümüzdeki saatlerin tahmini ve en yakın belediye istasyonunun son günlük ölçümü. | Open-Meteo Air Quality (model, saatlik), İBB hava kalitesi istasyonları (ölçüm, günlük) |
| `get_announcements(line?, include_upcoming=True, limit=20)` | ESHOT hat duyuruları (geçici güzergah değişikliği gibi tarihli duyurular, aktif ve ileri tarihli) ve hattın kalıcı notları. Hat verilmezse tüm güncel duyurular, aynı duyuru tek kayıtta birleşik. | ESHOT hat duyuruları CSV'si (openfiles), ESHOT HatlariGetir |
| `get_source_status(probe=True)` | Her veri kaynağının durumu: `up`, `degraded`, `down`, `recovering`, `unknown`. Art arda hata veren kaynak devre kesiciyle bir süre denenmez. | Tüm kaynaklar |

Her araç aynı zarfı döndürür: veri + `meta` (kaynak, zaman, önbellek, notlar) + kaynak çökerse `error`
(`source_unavailable`, `timeout`, `not_found`, `invalid_input`, `bad_response`, `circuit_open`). Araçlar hata durumunda
istisna fırlatmaz, açıklamalı bir hata nesnesi döndürür; böylece Claude "kaynak şu an cevap vermiyor" diyebilir.

**Varış süresi nasıl hesaplanıyor?** ESHOT dakika vermiyor, sadece kalan durak sayısı ve otobüsün konumunu
veriyor. Tahmin = (kalan durak × 1,5 dk + otobüsün durağa yol mesafesi ÷ 18 km/sa) / 2. Katsayılar
`.env` içinden ayarlanabilir.

**Rota planı nasıl hesaplanıyor?** Uçlar ilçe, istasyon, iskele ya da durak adından koordinata çevrilir.
Metro, İZBAN ve vapur için uçlara 1,5 km'den yakın istasyon/iskele aranır; bu üç sistemde canlı veri yok:
Metro'da tarifedeki sefer sıklığı (bekleme = yarım aralık) ve istasyon başına ~2 dk, İZBAN ve vapurda iki nokta
arasındaki gerçek kalkış/varış saatleri kullanılır (vapurda iptal seferler atlanır). Otobüs için başlangıca yakın
duraklara yaklaşan ESHOT otobüslerine bakılır: aynı otobüs varış tarafındaki bir durağa da yaklaşıyorsa yolculuk
kalan durak farkından, yoksa hat adı varış yönünü gösteriyorsa (ör. `TINAZTEPE - KONAK`) mesafeden hesaplanır.
ESHOT çökerse otobüs seçenekleri düşer, sonuçta `unavailable: ["ESHOT"]` yazar ve raylı/vapur seçenekleri yine verilir.
Her kaynak en fazla 12 sn beklenir. ESHOT istek sınırı koyuyor (429): sorgu başına en fazla 6 durağa
bakılır, 429 dönen istek yaklaşık 1,5–2,3 sn sonra bir kez yeniden denenir (429 devre kesiciyi açmaz); yine de cevap vermeyen durak
olursa sonuçta "otobüs seçenekleri eksik olabilir" notu yer alır. Aktarmalı rotalar şimdilik yok; onlar için Google
Haritalar bağlantısı.

**Durak adı nasıl bulunuyor?** Önce veritabanındaki `stops` tablosuna bakılır. Tablo boşsa ya da
veritabanı yoksa, addaki metro/İZBAN istasyonu, iskele ya da ilçe adının koordinatı bulunur ve o noktaya
yakın duraklar arasından ada göre seçilir. Bornova Metro gibi aktarma merkezlerinde aynı adlı 10 perona
birden bakılır.

## Kurulum

Gereken: Python 3.11+ ve [uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
git clone https://github.com/sudenazcakir/izmir-mcp.git
cd izmir-mcp
uv sync --extra dev
cp .env.example .env        # DATABASE_URL'yi doldur (isteğe bağlı)
uv run pytest               # çevrimdışı testler
uv run pytest -m live       # gerçek İzmir API'sine karşı duman testi
```

Veritabanı olmadan da iki araç çalışır; veritabanı durak adı aramasını hızlandırır ve 3. haftadaki API
anahtarları ile kullanım kayıtları için gerekir.

## Veritabanı (Supabase)

1. Supabase projesinde **Connect > Direct (Connection string) > Session pooler** adresini kopyala, şifreyi yerleştir,
   `.env` içine `DATABASE_URL=` olarak yaz. (Direct connection yalnız IPv6, Render'dan bağlanamaz.)
2. Şemayı kur: Supabase **SQL Editor**'e `supabase/migrations/0001_init.sql` dosyasını yapıştırıp çalıştır,
   ya da `psql "$DATABASE_URL" -f supabase/migrations/0001_init.sql`. Dosya tekrar çalıştırılabilir.
3. Statik verileri yükle:

```bash
uv run python jobs/ingest_static.py --dry-run   # önce yazmadan dene
uv run python jobs/ingest_static.py             # districts, stations, piers, pharmacies, stops, lines
```

Tablolar: `districts` (30 ilçe), `stops`, `bus_lines`, `stations` (metro + İZBAN), `piers`, `pharmacies`,
`api_keys`, `usage_logs`. Tüm tablolarda RLS açık ve politika yok: Supabase'in herkese açık REST ucundan
okunamazlar, sunucu doğrudan Postgres bağlantısıyla erişir.

## MCP Inspector ile deneme

```bash
npx @modelcontextprotocol/inspector uv run izmir-mcp
```

Tarayıcıda açılan arayüzde **Connect > Tools > List Tools**, sonra `find_pharmacies` için `district=Buca`.
Arayüzsüz:

```bash
npx @modelcontextprotocol/inspector --cli uv run izmir-mcp --method tools/call \
  --tool-name get_stop_arrivals --tool-arg "stop=Bornova Metro"
```

## Claude Desktop'a bağlama (stdio)

Claude Desktop > **Settings > Developer > Edit Config** ile `claude_desktop_config.json` dosyasını aç ve
şunu ekle (yolu kendi bilgisayarına göre değiştir):

macOS:

```json
{
  "mcpServers": {
    "izmir": {
      "command": "/Users/KULLANICI/.local/bin/uv",
      "args": ["--directory", "/Users/KULLANICI/izmir-mcp", "run", "izmir-mcp"]
    }
  }
}
```

Windows:

```json
{
  "mcpServers": {
    "izmir": {
      "command": "C:\\Users\\KULLANICI\\.local\\bin\\uv.exe",
      "args": ["--directory", "C:\\Users\\KULLANICI\\izmir-mcp", "run", "izmir-mcp"]
    }
  }
}
```

`uv`'nin tam yolunu `which uv` (macOS) ya da `where uv` (Windows) ile bulabilirsin; Claude Desktop
terminalin PATH'ini görmediği için tam yol gerekiyor. Kaydedip Claude Desktop'ı **tamamen kapatıp** yeniden
aç. Sohbet kutusundaki araç simgesinde `izmir` görünmeli. Sorun olursa log: macOS
`~/Library/Logs/Claude/mcp-server-izmir.log`, Windows `%APPDATA%\Claude\logs\mcp-server-izmir.log`.

## Web sitesi (sohbet sayfası)

Kullanıcılar hiçbir şey kurmadan sitedeki sohbet kutusuna sorusunu yazar. Akış:

```
tarayıcı ──► /api/chat ──► Claude API (Haiku 5.5, MCP connector) ──► /mcp (bu sunucu) ──► İzmir açık veri
```

Sayfa, `/api/chat` ve MCP sunucusu tek uygulamada (`izmir-mcp-web`), Render'da tek servis olarak çalışır:

| Yol | Ne |
|---|---|
| `/` | sohbet sayfası (`src/izmir_mcp/static/index.html`) |
| `/api/chat` | konuşmayı Claude API'ye gönderir, cevabı ve kullanılan araçları döndürür |
| `/mcp` | MCP sunucusu (Streamable HTTP). `MCP_API_KEY` ayarlıysa `Authorization: Bearer` ister |
| `/health` | sağlık kontrolü; demodan önce açıp Render'ı uyandır |

Claude API, araçları çağırmak için sunucumuza **internetten** bağlanır. Bu yüzden sohbet uçtan uca yalnız
herkese açık bir adreste (Render) çalışır. Yerelde `uv run izmir-mcp-web` ile sayfa ve `/mcp` açılır, ama
`PUBLIC_BASE_URL` olmadan `/api/chat` "yapılandırılmadı" der.

Güvenlik ve maliyet: `ANTHROPIC_API_KEY` yalnız sunucuda (Render ortam değişkeni) durur, tarayıcıya gitmez.
Sohbet için giriş gerekir; kullanıcı başına 10 dakikada `CHAT_RATE_LIMIT` soru (varsayılan 20), tüm kullanıcılar toplamında `CHAT_GLOBAL_RATE_LIMIT` (varsayılan 200), IP başına bunun `CHAT_IP_FACTOR` katı (varsayılan 3; giriş/kayıt denemeleri de aynı katsayıyla; okul Wi-Fi'ında bütün sınıf tek IP olduğundan demo günü Render'dan artırılabilir), soru başına en fazla 1000 karakter, Claude'a giden geçmiş toplamda en fazla 8000 karakter. Herkese açık ortamda `MCP_API_KEY` girilmemişse `/mcp` kapalı kalır (503). Anthropic
Console'da aylık harcama sınırı $5. Haiku 5.5 ile bir soru yaklaşık $0.001–0.002.

### Render'a kurulum

1. Render'da **New > Blueprint**, bu repoyu seç. `render.yaml` servisi (Frankfurt, ücretsiz) kendisi tanımlar.
2. Sorulan gizli değerleri gir: `ANTHROPIC_API_KEY`, `DATABASE_URL` (Supabase Session pooler),
   `MCP_API_KEY` (uzun rastgele bir metin, ör. `openssl rand -hex 32`), `SUPABASE_URL`, `SUPABASE_ANON_KEY`
   (bkz. Kullanıcı hesapları). `PUBLIC_BASE_URL` gerekmez,
   Render adresi `RENDER_EXTERNAL_URL` olarak kendisi verir.
3. Kurulum bitince `https://<servis>.onrender.com/health` → `"chat": true` görmelisin, sonra ana sayfadan soru sor.

Claude Desktop'tan canlı sunucuya bağlanmak (yedek demo):
`npx mcp-remote https://<servis>.onrender.com/mcp --header "Authorization: Bearer <MCP_API_KEY>"`

Yalnız MCP sunucusu (sayfasız) gerekirse: `uv run izmir-mcp --http` (`/mcp`, `PORT`).

### Kullanıcı hesapları

Sitede giriş zorunlu: favoriler ve sohbetler kullanıcıya bağlı olarak Supabase'te tutulur, her cihazda aynı görünür.
Kayıt ve şifre doğrulaması Supabase Auth'ta; sunucu Supabase'in jetonlarını saklamaz, kendi oturum çerezini
(`izm_session`, HttpOnly, 14 gün) verir ve veritabanında yalnız jetonun sha256'sını tutar.

1. Supabase > **Authentication > Sign In / Providers > Email**: **Confirm email kapalı** (ücretsiz e-posta servisi
   saatte birkaç e-posta gönderebiliyor; açık olursa sayfa "e-postana gelen bağlantıya tıkla" der).
2. Supabase **SQL Editor**'de `supabase/migrations/0002_accounts.sql` dosyasını çalıştır (tekrar çalıştırılabilir).
   Tablolar: `app_sessions`, `user_favorites`, `user_chats`; RLS açık, politika yok.
3. Supabase > **Project Settings > API**: Project URL'i `SUPABASE_URL`, publishable (anon) anahtarı
   `SUPABASE_ANON_KEY` olarak Render'a ve yerelde `.env`'e gir. Değerleri sohbete ya da commit'e yapıştırma.
4. `SUPABASE_URL`, `SUPABASE_ANON_KEY` ya da `DATABASE_URL`'den biri eksikse giriş ve sohbet 503 döner
   ("Hesap sistemi yapılandırılmadı").

Supabase giriş/kayıt isteklerini IP başına sınırlar ve tüm istekler Render'ın tek adresinden gider (varsayılan
5 dakikada ~30). Sınır aşılırsa sayfa "biraz sonra tekrar dene" der; gerekirse Supabase > Authentication >
Rate Limits'ten artırılır. Üretimde e-posta doğrulaması açılır ve özel SMTP kullanılır.

## Demo: kaynak kapalı senaryosu

Belediyenin API'sini çökertmeden "kaynak kapalı" durumunu göstermek için `.env`'e kaynak adını yaz:

```
DEMO_DOWN_SOURCES=ESHOT
```

Claude Desktop'ı yeniden başlat (Cmd+Q) ve "Bornova Metro'dan sıradaki otobüs ne zaman?" diye sor:

1. İlk sorularda araç `source_unavailable` döndürür; Claude veri uydurmadan "ESHOT şu an cevap vermiyor" der.
2. Art arda 3 hatadan sonra devre kesici açılır; araç `circuit_open` döndürür ve ESHOT'a 60 sn hiç istek atılmaz.
3. "Veri kaynakları çalışıyor mu?" sorusunda `get_source_status` ESHOT'u `down` gösterir, diğerleri ayakta kalır.

Bitince satırı boşalt (`DEMO_DOWN_SOURCES=`) ve yeniden başlat. Kaynak adları `get_source_status`
çıktısındaki adlarla aynı olmalı (büyük/küçük harf önemsiz). Canlı sunucuda bu ayar boş olmalı.

## Klasör yapısı

```
src/izmir_mcp/
  server.py            MCP sunucusu, araç tanımları
  web.py               web uygulaması: sohbet sayfası + /api/chat + hesap uçları + /mcp + /health
  accounts.py          kullanıcı hesapları: Supabase Auth, oturumlar, favori/sohbet deposu
  static/index.html    sohbet sayfası
  tools.py             araçların iş mantığı
  planner.py           plan_transit_trip: aktarmasız Metro/İZBAN/vapur/otobüs seçenekleri
  models.py            ortak Pydantic modelleri (Arrival, Pharmacy, AirReading, Meta, SourceError…)
  http.py, cache.py    zaman aşımı + tekrar deneme; iki katmanlı önbellek (bellek + REDIS_URL varsa Upstash Redis), son iyi değer
  sources/             kaynak başına adaptör (eshot, pharmacy, transit_static, schedules, air, announcements, weather)
  breaker.py           kaynak başına devre kesici (get_source_status bunu raporlar)
  districts.py         30 ilçe ve merkez koordinatı
  ingest.py            gece yükleme işinin mantığı
  data/                API çökerse kullanılacak istasyon/iskele anlık görüntüsü
jobs/ingest_static.py  gece yükleme işi
supabase/migrations/   veritabanı şeması
docs/sources.md        denenmiş veri kaynakları ve uç noktalar
tests/                 çevrimdışı testler (+ `-m live` ile canlı testler)
```

## Bilinen sınırlar

- Varış süreleri tahmindir, ESHOT'un resmî dakikası değildir.
- Nöbet bölgeleri (ör. `BUCA 1`, `ŞİRİNYER`) ilçe sınırıyla birebir örtüşmez; ilçe adıyla eşleşenler ve ilçe
  merkezine 5 km'den yakın olanlar birlikte gösterilir.
- ESHOT durak ve hat listesi `acikveriwapi.izmir.bel.tr` üzerinden geliyor; alan adları belgelerde net
  olmadığı için yükleyici birkaç olası yazımı dener. İlk gerçek çalıştırmada `stops` ve `lines` adımlarının
  sonucunu kontrol edin.
- `pharmacies.district_id` en yakın ilçe merkezine göre atanır (yaklaşık).
- Belediye hava kalitesi API'si yalnızca PM10 ve SO2'nin **günlük** ortalamasını veriyor ve genelde 1-3 gün
  geriden geliyor; istasyon koordinatı da vermiyor (konumlar `sources/air.py` içinde, yaklaşık). Anlık ve
  saatlik değerler Open-Meteo'nun CAMS modelinden gelir: ölçüm değil, tahmindir. İlçe merkezine 30 km'den
  uzak istasyon gösterilmez.
- Hat duyurularında yalnızca başlık ve tarih var, ayrıntılı metin yok. `HatlariGetir`'in `Duyuru` alanı
  tarihsiz, kalıcı notlar içeriyor; bunlar "hat notları" olarak ayrı gösterilir.

## Lisans

MIT
