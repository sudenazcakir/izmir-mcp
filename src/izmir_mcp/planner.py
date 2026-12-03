"""plan_transit_trip: iki nokta arasında aktarmasız toplu taşıma seçeneklerini hesaplar.

Seçenekler (hepsi aktarmasız; en hızlısı başta):
- Metro: uçlara en yakın istasyonlar, istasyon sayısı × ortalama süre, sefer sıklığı tarifeden (canlı veri yok).
- İZBAN: iki istasyon arasındaki gerçek kalkış/varış saatleri (tarife).
- Vapur: iki iskele arasındaki o günün seferleri (tarife, iptaller atlanır).
- Otobüs: başlangıca yakın duraklara yaklaşan ESHOT otobüsleri (canlı). Hat varışa gidiyor mu? Aynı otobüs varış
  durağına da yaklaşıyorsa kesin (kalan durak farkı = yolculuk), yoksa hat adının "nereye" kısmında varış adı geçiyorsa.
- Yürüme: 10 km'den kısa yollarda karşılaştırma için.

Her kaynak bağımsızdır: biri çökerse ya da süre bütçesini aşarsa o seçenek düşer, `unavailable` ve notta söylenir.
"""

import asyncio
import logging
import math
from datetime import UTC, datetime, timedelta, timezone

from .config import get_settings
from .geo import haversine_km
from .http import SourceFailure
from .models import ErrorCode, Meta, NearbyStation, SourceError, TransitPlan, TripOption, TripPoint
from .sources import eshot, schedules, transit_static
from .text import norm, parse_float
from .tools import USER_WORDS, _resolve_place, estimate_eta, transit_maps_url

log = logging.getLogger(__name__)

IZMIR_TZ = timezone(timedelta(hours=3))  # Türkiye 2016'dan beri yaz saati uygulamıyor: sabit UTC+3
MAX_WALK_KM = 1.5  # bir uçtan istasyona/iskeleye en fazla bu kadar kuş uçuşu yürüme
MAX_WALK_OPTION_KM = 10.0
BUS_STOP_RADIUS_M = 600
MAX_BUS_STOPS_PER_END = 3  # uç başına 3 durak: sorgu başına en fazla 6 ESHOT isteği (ESHOT 429 sınırı)
ESHOT_CONCURRENCY = 3  # aynı anda en fazla 3 istek: 429 riskini azaltır, 6 istek yine 12 sn bütçeye sığar
MAX_BUS_OPTIONS = 3
DEPARTURES_SHOWN = 3
SERVICE_DAY_START_HOUR = 4  # 00:00-03:59 arası kalkışlar bir önceki günün tarifesine ait
GENERIC_WORDS = {"metro", "izban", "iskele", "iskelesi", "istasyonu", "istasyon", "aktarma", "akt", "meydan",
                 "meydani", "vapur", "gar", "terminal", "merkez", "universitesi", "universite", "hastanesi",
                 "hastane", "mahallesi", "mahalle", "caddesi", "cad", "sokak", "kampus", "kampusu", "carsi",
                 "carsisi", "parki", "park", "sitesi", "sanayi", "koyu", "mah"}


def _now_local() -> datetime:
    return datetime.now(UTC).astimezone(IZMIR_TZ)


def walk_min(km: float) -> int:
    s = get_settings()
    return max(1, round(km * s.road_factor / s.walk_speed_kmh * 60)) if km > 0.05 else 0


def _parse_hm(v) -> tuple[int, int] | None:
    try:
        h, m = str(v).split(":")[:2]
        return int(h), int(m)
    except (ValueError, AttributeError):
        return None


def _service_day(now: datetime) -> datetime:
    """Tarifenin ait olduğu gün: gece 04:00'ten önce hâlâ bir önceki günün seferleri sürüyor."""
    d = now - timedelta(days=1) if now.hour < SERVICE_DAY_START_HOUR else now
    return d.replace(hour=0, minute=0, second=0, microsecond=0)


def _at(day: datetime, hm: tuple[int, int]) -> datetime:
    """Servis gününe göre saat: 00:20 gibi gece yarısından sonraki saatler ertesi takvim gününe düşer."""
    h, m = hm
    extra = 1 if h < SERVICE_DAY_START_HOUR else 0
    return day + timedelta(days=extra, hours=h, minutes=m)


def _fmt(t: datetime) -> str:
    return t.strftime("%H:%M")


def _mins(a: datetime, b: datetime) -> int:
    return max(0, math.ceil((b - a).total_seconds() / 60))


def _nearest(items, pt: TripPoint):
    best = min(((haversine_km(pt.lat, pt.lon, x.lat, x.lon), x) for x in items if getattr(x, "active", True)),
               default=None, key=lambda t: t[0])
    return best if best and best[0] <= MAX_WALK_KM else None


# ---------------------------------------------------------------- metro


METRO_TARIFF = {5: 2, 6: 3}  # Cumartesi -> 2, Pazar -> 3, diğer günler 1 (hafta içi)


def _metro_spans(rows: list[dict], day: datetime) -> list[tuple[datetime, datetime, float]]:
    """O servis gününün tarifesi (hafta içi / Cumartesi / Pazar) için (başlangıç, bitiş, sıklık) aralıkları."""
    tariff = METRO_TARIFF.get(day.weekday(), 1)
    spans = []
    for r in rows:
        if r.get("TarifeId") != tariff:
            continue
        a, b = _parse_hm(r.get("BaslangicSaati")), _parse_hm(r.get("BitisSaati"))
        if a is None or b is None or not isinstance(r.get("Aralik"), int | float):
            continue
        start, end = _at(day, a), _at(day, b)
        if end <= start:
            end += timedelta(days=1)
        spans.append((start, end, float(r["Aralik"])))
    return sorted(spans)


def _metro_headway(rows: list[dict], now: datetime) -> tuple[float | None, datetime | None]:
    """(sıklık dk, servis kapalıysa sıradaki seferin zamanı)."""
    day = _service_day(now)
    spans = _metro_spans(rows, day)
    if not spans:
        return None, None
    for start, end, gap in spans:
        if start <= now < end:
            # Aralığın sonuna ortalama bekleme kadar kala (ör. 00:18, son sefer 00:20) bitişik bir aralık yoksa
            # bu trene yetişildiği varsayılamaz: kapalı servis gibi sıradaki sefere geç.
            if now + timedelta(minutes=gap / 2) <= end or any(s0 == end for s0, _, _ in spans):
                return gap, None
            break
    upcoming = next((sp for sp in spans if sp[0] > now), None)
    if upcoming is not None:  # ilk seferden önce ya da iki tarife aralığı arasındaki boşlukta
        return upcoming[2], upcoming[0]
    # günün son seferi geçti: ertesi servis gününün kendi tarifesindeki ilk sefer (Cumartesi -> Pazar gibi)
    nxt = _metro_spans(rows, day + timedelta(days=1))
    if nxt:
        return nxt[0][2], nxt[0][0]
    return spans[0][2], spans[0][0] + timedelta(days=1)


async def metro_option(o: TripPoint, d: TripPoint, now: datetime) -> TripOption | None:
    stations = await transit_static.stations_or_snapshot("metro")
    a, b = _nearest(stations, o), _nearest(stations, d)
    if not a or not b or a[1].name == b[1].name or a[1].seq is None or b[1].seq is None:
        return None
    toward = max(stations, key=lambda s: s.seq or 0) if b[1].seq > a[1].seq else min(stations, key=lambda s: s.seq or 0)
    n = abs(b[1].seq - a[1].seq)
    ride = round(n * get_settings().metro_minutes_per_station)
    walk_to, walk_from = walk_min(a[0]), walk_min(b[0])
    note = "Metro için canlı veri yok; sıklık tarifeden, bekleme ortalama yarım aralık."
    try:
        gap, first = _metro_headway(await schedules.metro_headways(), now + timedelta(minutes=walk_to))
    except SourceFailure:
        gap, first = None, None
        note = "Metro sefer sıklığı şu an alınamadı; bekleme süresi tahmini."
    if first is not None:
        wait = _mins(now + timedelta(minutes=walk_to), first)
        note = f"Metro şu an çalışmıyor; sıradaki sefer {_fmt(first)}."
    else:
        wait = math.ceil((gap or 6) / 2)
    return TripOption(
        mode="metro", title=f"Metro: {a[1].name} → {b[1].name}", line_name=f"{toward.name} yönü",
        board=a[1].name, alight=b[1].name, walk_to_min=walk_to, wait_min=wait, ride_min=ride,
        walk_from_min=walk_from, total_min=walk_to + wait + ride + walk_from, headway_min=gap, stops=n,
        departs_in_min=walk_to + wait if first is not None else None,
        departure_times=[_fmt(first)] if first is not None else [], data="tarife", note=note,
    )


# ---------------------------------------------------------------- İZBAN / vapur (sefer saatli)


def _next_trips(rows: list[tuple[tuple[int, int], tuple[int, int] | None]], day: datetime, ready: datetime,
                ) -> list[tuple[datetime, datetime | None]]:
    """ready anından sonra kalkan seferler (kalkış, varış), sıralı."""
    out = []
    for dep_hm, arr_hm in rows:
        dep = _at(day, dep_hm)
        arr = _at(day, arr_hm) if arr_hm else None
        if arr is not None and arr < dep:
            arr += timedelta(days=1)
        if dep >= ready:
            out.append((dep, arr))
    return sorted(out, key=lambda t: t[0])


def _timetable_option(mode: str, label: str, a, b, rows_today, rows_tomorrow, now: datetime,
                      note: str) -> TripOption | None:
    walk_to, walk_from = walk_min(a[0]), walk_min(b[0])
    ready = now + timedelta(minutes=walk_to)
    day = _service_day(ready)
    trips = _next_trips(rows_today, day, ready)
    if len(trips) < DEPARTURES_SHOWN and rows_tomorrow:
        trips += _next_trips(rows_tomorrow, day + timedelta(days=1), ready)
    if not trips:
        return None
    dep, arr = trips[0]
    ride = _mins(dep, arr) if arr else None
    if ride is None:
        return None
    wait = _mins(ready, dep)
    if dep - ready > timedelta(hours=3):
        note += f" Şu an sefer yok; sıradaki sefer {_fmt(dep)}."
    return TripOption(
        mode=mode, title=f"{label}: {a[1].name} → {b[1].name}", board=a[1].name, alight=b[1].name,
        walk_to_min=walk_to, wait_min=wait, ride_min=ride, walk_from_min=walk_from,
        total_min=walk_to + wait + ride + walk_from, departs_in_min=_mins(now, dep),
        departure_times=[_fmt(t[0]) for t in trips[:DEPARTURES_SHOWN]], data="tarife", note=note,
    )


async def izban_option(o: TripPoint, d: TripPoint, now: datetime) -> TripOption | None:
    stations = await transit_static.stations_or_snapshot("izban")
    a, b = _nearest(stations, o), _nearest(stations, d)
    if not a or not b or a[1].name == b[1].name:
        return None
    raw = await schedules.izban_trips(a[1].source_id, b[1].source_id)
    rows = [(dep, _parse_hm(r.get("VarisSaati"))) for r in raw if (dep := _parse_hm(r.get("HareketSaati")))]
    return _timetable_option("izban", "İZBAN", a, b, rows, rows, now,
                             "İZBAN için canlı veri yok; saatler tarifeden (tarife gün ayrımı yapmıyor).")


async def ferry_option(o: TripPoint, d: TripPoint, now: datetime) -> TripOption | None:
    piers = await transit_static.stations_or_snapshot("piers")
    a, b = _nearest(piers, o), _nearest(piers, d)
    if not a or not b or a[1].name == b[1].name:
        return None
    day = _service_day(now + timedelta(minutes=walk_min(a[0])))
    day_id = day.weekday() + 1
    today, tomorrow = await asyncio.gather(
        schedules.ferry_trips(a[1].id, b[1].id, day_id), schedules.ferry_trips(a[1].id, b[1].id, day_id % 7 + 1))

    def rows(trips):
        return [(dep, _parse_hm(t["arr"])) for t in trips if not t["cancelled"] and (dep := _parse_hm(t["dep"]))]

    return _timetable_option("ferry", "Vapur", a, b, rows(today), rows(tomorrow), now,
                             "Vapur için canlı veri yok; saatler İZDENİZ tarifesinden, iptal edilen seferler atlandı.")


# ---------------------------------------------------------------- otobüs (ESHOT canlı)


# İki yönü aynı adla görülen hatlar (süreç boyunca hatırlanır): bu hatlarda adın "nereye" kısmına güvenilmez.
_AMBIGUOUS_LINES: set[str] = set()


def _to_part(line_name: str) -> str:
    """'TINAZTEPE - KONAK' -> 'konak'.

    ESHOT canlı verisi hat adını o yönün 'nereden - nereye' sırasıyla veriyor (2 Aralık 2026'da 9 hatta iki yön
    karşılaştırıldı: 304 yön 1 'TINAZTEPE-KONAK', yön 2 'Konak-Tınaztepe'). Bir hatta iki yön aynı adla gelirse
    bus_options o hat için ada güvenmez.
    """
    s = line_name.replace("–", "-")
    sep = " - " if " - " in s else "-"  # 'KONAK - EVKA-3' -> 'EVKA-3'; boşluksuz 'TINAZTEPE-KONAK' -> 'KONAK'
    parts = [p for p in s.split(sep) if p.strip()]
    return norm(parts[-1]) if len(parts) > 1 else ""


def _dest_tokens(d: TripPoint) -> set[str]:
    """Varış adının ayırt edici kelimeleri: 'Ege Üniversitesi' -> {'ege'}, 'Evka - 3' -> {'evka', '3'}.

    Hat adının "nereye" kısmı bunların HEPSİNİ içermeli.
    """
    n = norm(d.name)
    if not n or n in USER_WORDS:
        return set()
    return {w for w in n.split() if (len(w) >= 2 or w.isdigit()) and w not in GENERIC_WORDS}


async def _stops_with_buses(pt: TripPoint) -> tuple[list[tuple[dict, list[dict]]], int]:
    """(cevap veren duraklar ve otobüsleri, cevap vermeyen durak sayısı). Hiçbiri cevap vermezse hata fırlatır."""
    stops = [s for s in await eshot.nearby_stops(pt.lat, pt.lon)
             if s.get("id") and s.get("lat") is not None and (s.get("distance_m") or 0) <= BUS_STOP_RADIUS_M]
    stops = sorted(stops, key=lambda s: s.get("distance_m") or 0)[:MAX_BUS_STOPS_PER_END]
    sem = asyncio.Semaphore(ESHOT_CONCURRENCY)

    async def fetch(s):
        async with sem:
            return s, await eshot.approaching_buses(s["id"], retries=0)

    res = await asyncio.gather(*(fetch(s) for s in stops), return_exceptions=True)
    ok = [r for r in res if not isinstance(r, BaseException)]
    if stops and not ok:
        fail = next((r for r in res if isinstance(r, SourceFailure)), None)
        if fail is not None:
            raise fail
        raise res[0]
    return ok, len(stops) - len(ok)


async def bus_options(o: TripPoint, d: TripPoint, now: datetime) -> tuple[list[TripOption], int]:
    """(otobüs seçenekleri, başlangıç tarafında cevap vermeyen durak sayısı)."""
    s = get_settings()
    origin_side, dest_side = await asyncio.gather(_stops_with_buses(o), _stops_with_buses(d), return_exceptions=True)
    if isinstance(origin_side, BaseException):
        raise origin_side
    origin_side, origin_failed = origin_side
    if isinstance(dest_side, BaseException):  # varış tarafı yalnız doğrulama için: yoksa hat adına bakılır
        log.info("plan_transit_trip: destination stops unavailable: %r", dest_side)
        dest_side = []
    else:
        dest_side = dest_side[0]
    tokens = _dest_tokens(d)
    # aynı otobüs varış tarafındaki bir durağa da yaklaşıyor mu: bus_id -> en küçük kalan durak ve durak
    at_dest: dict[tuple, list[tuple[int, dict]]] = {}
    for stop, buses in dest_side:
        for b in buses:
            key = (b.get("OtobusId"), str(b.get("HatNumarasi")))
            rem = int(b.get("KalanDurakSayisi") or 0)
            if key[0] is not None:
                at_dest.setdefault(key, []).append((rem, stop))

    # Hat adı yöne göre değişmiyorsa (iki yön aynı adla görünüyorsa) adın "nereye" kısmı yön söylemez.
    names_by_line: dict[str, dict[str, set]] = {}
    for _, buses in [*origin_side, *dest_side]:
        for b in buses:
            nm = norm(b.get("HatAdi"))
            names_by_line.setdefault(str(b.get("HatNumarasi")), {}).setdefault(nm, set()).add(b.get("HattinYonu"))
    _AMBIGUOUS_LINES.update(ln for ln, names in names_by_line.items() if any(len(dirs) > 1 for dirs in names.values()))
    ambiguous = _AMBIGUOUS_LINES

    best: dict[str, TripOption] = {}
    for stop, buses in origin_side:
        walk_to = walk_min((stop.get("distance_m") or 0) / 1000)
        for b in buses:
            line, name = str(b.get("HatNumarasi")), " ".join(str(b.get("HatAdi") or "").split())
            rem = int(b.get("KalanDurakSayisi") or 0)
            key = (b.get("OtobusId"), line)
            ride_stops = None
            # Bu duraktan SONRA uğradığı ve varışa binilen duraktan daha yakın olan varış tarafı durakları
            # (uç kümeleri kesişebilir: yakın uçlarda ters yöndeki otobüs de "sonraki" bir durağa uğrayabilir).
            board_km = haversine_km(stop["lat"], stop["lon"], d.lat, d.lon)
            seen = at_dest.get(key, [])
            later = [x for x in seen if x[0] > rem and (x[1].get("distance_m") or 0) / 1000 < board_km]

            def cost(x, rem=rem):  # yolculuk + inişten sonra yürüme: en uygun iniş durağı
                return (x[0] - rem) * s.avg_minutes_per_stop + walk_min((x[1].get("distance_m") or 0) / 1000)

            after = min(later, default=None, key=cost)
            if after is None and seen:
                continue  # canlı veri bu otobüsü varış tarafında gördü ama varışa yaklaşırken değil: ters yönde
            if after is not None:
                ride_stops, alight_stop = after[0] - rem, after[1]
                alight = alight_stop.get("name")
                walk_from = walk_min((alight_stop.get("distance_m") or 0) / 1000)
                ride = round(ride_stops * s.avg_minutes_per_stop)
            elif line not in ambiguous and tokens and (to := _to_part(name)) and tokens <= set(to.split()):
                km = haversine_km(stop["lat"], stop["lon"], d.lat, d.lon)
                ride = max(1, round(km * s.road_factor / s.avg_bus_speed_kmh * 60))
                walk_from = 0 if d.kind in ("district", "stop") else walk_min(0.3)
                alight = d.name
            else:
                continue
            bl, bo = parse_float(b.get("KoorX")), parse_float(b.get("KoorY"))
            dist = haversine_km(bl, bo, stop["lat"], stop["lon"]) if bl is not None and bo is not None else None
            eta, _ = estimate_eta(rem, dist)
            if eta < walk_to:  # yürüyerek yetişilemez
                continue
            total = eta + ride + walk_from
            opt = TripOption(
                mode="bus", title=f"Otobüs {line}: {stop.get('name')} → {alight}", line=line, line_name=name,
                board=stop.get("name"), alight=alight, walk_to_min=walk_to, wait_min=eta - walk_to, ride_min=ride,
                walk_from_min=walk_from, total_min=total, departs_in_min=eta, stops=ride_stops, data="canlı",
                note=("Otobüsün durağa gelişi ESHOT canlı verisinden tahmin; yolculuk süresi "
                      + ("kalan durak farkından." if ride_stops else "mesafeden tahmin (hat adı varışa gidiyor).")),
            )
            if line not in best or opt.total_min < best[line].total_min:
                best[line] = opt
    return sorted(best.values(), key=lambda x: x.total_min)[:MAX_BUS_OPTIONS], origin_failed


# ---------------------------------------------------------------- araç


async def _resolve_ends(origin: str, destination: str, origin_lat, origin_lon):
    points = []
    for label, q in (("Başlangıç", origin), ("Varış", destination)):
        if label == "Başlangıç" and origin_lat is not None and origin_lon is not None and (
            not (q or "").strip() or norm(q) in USER_WORDS
        ):
            points.append(TripPoint(query=q or "konumum", name="Konumun", kind="user", lat=origin_lat, lon=origin_lon))
            continue
        p = await _resolve_place(q or "")
        if p is None:
            return None, SourceError(
                code=ErrorCode.NOT_FOUND, message=f"{label} noktası '{q}' bulunamadı.",
                hint="İlçe, semt, metro/İZBAN istasyonu, iskele ya da durak adı yaz (ör. 'Bornova Metro', 'Konak İskele').",
            )
        points.append(p)
    return points, None


async def plan_transit_trip(origin: str, destination: str, origin_lat: float | None = None,
                            origin_lon: float | None = None, now: datetime | None = None) -> TransitPlan:
    now = (now or _now_local()).astimezone(IZMIR_TZ)
    meta = Meta(sources=["İzmir Metro", "İZBAN", "İZDENİZ", "ESHOT"], fetched_at=datetime.now(UTC))
    points, err = await _resolve_ends(origin, destination, origin_lat, origin_lon)
    if err is not None:
        return TransitPlan(meta=meta, error=err, now=_fmt(now))
    o, d = points
    straight = haversine_km(o.lat, o.lon, d.lat, d.lon)

    near: list[NearbyStation] = []
    for kind, system in (("metro", "metro"), ("izban", "izban"), ("piers", "ferry")):
        items = await transit_static.stations_or_snapshot(kind)
        for end, pt in (("origin", o), ("destination", d)):
            hit = _nearest(items, pt)
            if hit:
                near.append(NearbyStation(system=system, name=hit[1].name, distance_km=round(hit[0], 2), end=end))

    budget = get_settings().trip_time_budget_seconds
    jobs = {
        "İzmir Metro": metro_option(o, d, now),
        "İZBAN": izban_option(o, d, now),
        "İZDENİZ": ferry_option(o, d, now),
        "ESHOT": bus_options(o, d, now),
    }
    results = await asyncio.gather(*(asyncio.wait_for(j, budget) for j in jobs.values()), return_exceptions=True)

    options: list[TripOption] = []
    unavailable: list[str] = []
    bus_partial = 0
    for source, r in zip(jobs, results, strict=True):
        if isinstance(r, SourceFailure | TimeoutError):
            unavailable.append(source)
            log.info("plan_transit_trip: %s unavailable: %r", source, r)
        elif isinstance(r, BaseException):
            log.exception("plan_transit_trip: %s failed", source, exc_info=r)
            unavailable.append(source)
        elif isinstance(r, tuple):  # otobüs: (seçenekler, cevap vermeyen başlangıç durağı sayısı)
            options += r[0]
            bus_partial = r[1]
        elif r is not None:
            options.append(r)

    if straight <= MAX_WALK_OPTION_KM:
        w = walk_min(straight)
        options.append(TripOption(mode="walk", title=f"Yürüyerek: {o.name} → {d.name}", board=o.name, alight=d.name,
                                  ride_min=w, total_min=w, data="tahmin",
                                  note=f"Kuş uçuşu {straight:.1f} km, yol payıyla tahmini yürüme süresi."))
    options.sort(key=lambda x: x.total_min)

    if "ESHOT" in unavailable:
        meta.notes.append("ESHOT canlı otobüs verisi şu an alınamıyor; otobüs seçenekleri gösterilemedi. Metro, İZBAN ve "
                          "vapur seçenekleri tarifeden hesaplandı. Otobüs için Google Haritalar bağlantısına bakılabilir.")
    if bus_partial:
        meta.notes.append(f"ESHOT, başlangıca yakın {bus_partial} durak için şu an cevap vermedi (yoğunluk); otobüs "
                          "seçenekleri eksik olabilir.")
    other = [u for u in unavailable if u != "ESHOT"]
    if other:
        meta.notes.append(f"Şu an cevap vermeyen kaynaklar: {', '.join(other)}; bu seçenekler listede yok.")
    meta.notes.append("Seçenekler aktarmasızdır ve toplam süreye göre sıralıdır (yürüme + bekleme + yolculuk). Metro, "
                      "İZBAN ve vapur için canlı veri yok, süreler tarifeden; otobüs gelişi ESHOT canlı verisinden "
                      "tahmin. Aktarmalı rotalar için maps_url (Google Haritalar).")
    if not [x for x in options if x.mode != "walk"]:
        meta.notes.append("Aktarmasız toplu taşıma seçeneği bulunamadı; aktarmalı rota için maps_url'e bakılmalı.")
    return TransitPlan(
        origin=o, destination=d, straight_km=round(straight, 1), nearby_stations=near,
        maps_url=transit_maps_url(o, d), meta=meta, now=_fmt(now), options=options, unavailable=unavailable,
    )
