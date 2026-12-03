import asyncio
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import pytest

from izmir_mcp import planner
from izmir_mcp.config import get_settings
from izmir_mcp.planner import IZMIR_TZ, plan_transit_trip
from izmir_mcp.sources import eshot

WED_EVENING = datetime(2026, 12, 2, 20, 24, tzinfo=IZMIR_TZ)  # Çarşamba akşamı

METRO_HEADWAYS = [
    {"TarifeId": 2, "BaslangicSaati": "06:00:00", "BitisSaati": "20:00:00", "Aralik": 6},
    {"TarifeId": 2, "BaslangicSaati": "20:00:00", "BitisSaati": "00:20:00", "Aralik": 10},
    {"TarifeId": 1, "BaslangicSaati": "06:00:00", "BitisSaati": "06:30:00", "Aralik": 7.5},
    {"TarifeId": 1, "BaslangicSaati": "06:30:00", "BitisSaati": "20:00:00", "Aralik": 5},
    {"TarifeId": 1, "BaslangicSaati": "20:00:00", "BitisSaati": "00:20:00", "Aralik": 10},
    {"TarifeId": 3, "BaslangicSaati": "06:00:00", "BitisSaati": "20:00:00", "Aralik": 7.5},
    {"TarifeId": 3, "BaslangicSaati": "20:00:00", "BitisSaati": "00:20:00", "Aralik": 12},
]
IZBAN_CIGLI_ALSANCAK = [
    {"HareketSaati": "00:07:00", "VarisSaati": "00:38:00"},
    {"HareketSaati": "05:16:00", "VarisSaati": "05:47:00"},
    {"HareketSaati": "20:13:00", "VarisSaati": "20:44:00"},
    {"HareketSaati": "20:26:00", "VarisSaati": "20:57:00"},
    {"HareketSaati": "20:39:00", "VarisSaati": "21:10:00"},
]


def ferry_rows(*trips):
    return [{"hatAdi": "Tüm hatlar", "iskeleler": ["2", "5"], "seferSatirlari": [
        {"IptalMi": cancelled, "seferSaatleri": [{"KalkisSaati": dep, "VarisSaati": None},
                                                {"KalkisSaati": None, "VarisSaati": arr}]}
        for dep, arr, cancelled in trips]}]


@pytest.fixture
def no_buses(monkeypatch):
    async def nearby(lat, lon):
        return []
    monkeypatch.setattr(eshot, "nearby_stops", nearby)


@pytest.fixture
def schedules(fake):
    fake.routes["/api/metro/sefersaatleri"] = (200, METRO_HEADWAYS)
    fake.routes["/api/izban/sefersaatleri/9/34"] = (200, IZBAN_CIGLI_ALSANCAK)
    fake.routes["/api/izban/sefersaatleri*"] = (200, [])
    fake.routes["/api/izdeniz/vapursaatleri*"] = (200, [])
    return fake


async def test_bornova_konak_metro(schedules, no_buses):
    r = await plan_transit_trip("Bornova", "Konak", now=WED_EVENING)
    assert r.error is None and r.now == "20:24"
    best = r.options[0]
    assert best.mode == "metro" and best.board == "Bornova" and best.alight == "Konak"
    assert best.stops == 8 and best.ride_min == 16 and best.headway_min == 10
    assert best.wait_min == 5 and best.total_min == 21 and best.data == "tarife"
    assert best.line_name == "Kaymakamlık yönü"
    walk = [o for o in r.options if o.mode == "walk"]
    assert walk and walk[0].total_min > 100
    q = parse_qs(urlparse(r.maps_url).query)
    assert q["travelmode"] == ["transit"]
    assert ("metro", "origin") in {(n.system, n.end) for n in r.nearby_stations}
    assert r.unavailable == []


async def test_metro_sunday_tariff_and_direction(schedules, no_buses):
    sunday = datetime(2026, 12, 6, 21, 0, tzinfo=IZMIR_TZ)
    r = await plan_transit_trip("Konak", "Bornova", now=sunday)
    best = r.options[0]
    assert best.mode == "metro" and best.headway_min == 12 and best.line_name == "Evka - 3 yönü"


async def test_metro_closed_at_night_waits_for_first_train(schedules, no_buses):
    night = datetime(2026, 12, 3, 2, 0, tzinfo=IZMIR_TZ)  # Perşembe 02:00
    r = await plan_transit_trip("Bornova", "Konak", now=night)
    m = next(o for o in r.options if o.mode == "metro")
    assert m.wait_min == 240 and m.departure_times == ["06:00"] and "çalışmıyor" in m.note


async def test_after_last_train_uses_next_day(schedules, no_buses):
    late = datetime(2026, 12, 2, 23, 50, tzinfo=IZMIR_TZ)
    r = await plan_transit_trip("Bornova", "Konak", now=late)
    m = next(o for o in r.options if o.mode == "metro")
    assert m.headway_min == 10 and m.departure_times == []  # 00:20'ye kadar sefer var
    later = datetime(2026, 12, 3, 0, 30, tzinfo=IZMIR_TZ)
    m = next(o for o in (await plan_transit_trip("Bornova", "Konak", now=later)).options if o.mode == "metro")
    assert m.departure_times == ["06:00"]


async def test_cigli_alsancak_izban_next_departures(schedules, no_buses):
    r = await plan_transit_trip("Çiğli", "Alsancak", now=WED_EVENING)
    best = r.options[0]
    assert best.mode == "izban" and best.board == "Çiğli" and best.alight == "Alsancak"
    assert best.departure_times[0] == "20:26" and best.wait_min == 2 and best.ride_min == 31
    assert best.total_min == 33 and best.departs_in_min == 2


async def test_izban_wraps_to_tomorrow(schedules, no_buses):
    r = await plan_transit_trip("Çiğli", "Alsancak", now=datetime(2026, 12, 2, 21, 0, tzinfo=IZMIR_TZ))
    best = next(o for o in r.options if o.mode == "izban")
    # 21:00'den sonra bugün yalnız gece yarısı seferi (00:07) kalıyor, sonra yarının 05:16'sı
    assert best.departure_times[:2] == ["00:07", "05:16"]


async def test_ferry_skips_cancelled(schedules, no_buses):
    schedules.routes["/api/izdeniz/vapursaatleri/2/5/3/0"] = (200, ferry_rows(
        ("20:20:00", "20:35:00", False), ("20:50:00", "21:05:00", True), ("21:20:00", "21:35:00", False)))
    schedules.routes["/api/izdeniz/vapursaatleri*"] = schedules.routes.pop("/api/izdeniz/vapursaatleri*")  # en sona
    r = await plan_transit_trip("Karşıyaka İskele", "Alsancak İskele", now=WED_EVENING)
    f = next(o for o in r.options if o.mode == "ferry")
    assert f.board == "Karşıyaka" and f.alight == "Alsancak"
    assert f.departure_times[0] == "21:20" and f.ride_min == 15 and f.data == "tarife"


def _bus(line, name, bus_id, remaining, direction=1):
    return {"HatNumarasi": line, "HatAdi": name, "OtobusId": bus_id, "KalanDurakSayisi": remaining,
            "HattinYonu": direction, "KoorX": None, "KoorY": None}


@pytest.fixture
def buca_konak_buses(monkeypatch):
    origin = [{"id": "40035", "name": "Dokuz Eylül Eğitim Fakültesi", "lat": 38.3865, "lon": 27.1705, "distance_m": 50}]
    dest = [{"id": "10036", "name": "Konak", "lat": 38.4180, "lon": 27.1290, "distance_m": 150}]

    async def nearby(lat, lon):
        return origin if lat < 38.40 else dest

    arrivals = {
        # Gerçek akıştaki gibi: hat adı yöne göre ters çevrilmiş (yön 2 Tınaztepe'ye gidiyor).
        "40035": [_bus("304", "TINAZTEPE-KONAK", 1, 3, 1), _bus("304", "Konak-Tınaztepe", 4, 1, 2),
                  _bus("470", "LOZAN MEYDANI - TINAZTEPE", 2, 1), _bus("555", "BUCA - HALKAPINAR", 3, 2),
                  # adı yönle değişmeyen bir hat: ada güvenilmez
                  _bus("777", "BUCA - KONAK", 5, 1, 1), _bus("777", "BUCA - KONAK", 6, 2, 2)],
        "10036": [_bus("555", "BUCA - HALKAPINAR", 3, 12)],
    }

    async def approaching(stop_id, retries=None):
        return arrivals.get(stop_id, [])

    monkeypatch.setattr(eshot, "nearby_stops", nearby)
    monkeypatch.setattr(eshot, "approaching_buses", approaching)
    planner._AMBIGUOUS_LINES.clear()
    yield arrivals
    planner._AMBIGUOUS_LINES.clear()


async def test_buca_konak_bus_lines(schedules, buca_konak_buses):
    r = await plan_transit_trip("Buca", "Konak", now=WED_EVENING)
    buses = {o.line: o for o in r.options if o.mode == "bus"}
    assert set(buses) == {"304", "555"}  # 470 Tınaztepe yönüne gidiyor, Konak'a değil
    assert buses["304"].data == "canlı" and buses["304"].alight == "Konak" and buses["304"].stops is None
    # aynı otobüs varış durağına da yaklaşıyor: 12 - 2 = 10 durak, 15 dk
    assert buses["555"].stops == 10 and buses["555"].ride_min == 15 and buses["555"].alight == "Konak"
    # yön 2'deki 304 (1 durak kala, daha yakın) seçilmedi: Konak'a değil Tınaztepe'ye gidiyor
    assert buses["304"].departs_in_min == round(3 * get_settings().avg_minutes_per_stop)
    assert r.options == sorted(r.options, key=lambda o: o.total_min)


async def test_eshot_down_keeps_rail_and_says_so(schedules, monkeypatch):
    monkeypatch.setattr(get_settings(), "demo_down_sources", "ESHOT")

    async def nearby(lat, lon):
        return [{"id": "1", "name": "X", "lat": lat, "lon": lon, "distance_m": 10}]
    monkeypatch.setattr(eshot, "nearby_stops", nearby)
    r = await plan_transit_trip("Bornova", "Konak", now=WED_EVENING)
    assert r.error is None
    assert r.unavailable == ["ESHOT"]
    assert r.options[0].mode == "metro"
    assert any("ESHOT canlı otobüs verisi şu an alınamıyor" in n for n in r.meta.notes)


async def test_slow_source_is_dropped_after_budget(schedules, monkeypatch):
    monkeypatch.setattr(get_settings(), "trip_time_budget_seconds", 0.05)

    async def nearby(lat, lon):
        await asyncio.sleep(5)
        return []
    monkeypatch.setattr(eshot, "nearby_stops", nearby)
    r = await plan_transit_trip("Bornova", "Konak", now=WED_EVENING)
    assert "ESHOT" in r.unavailable and r.options[0].mode == "metro"


async def test_metro_schedule_down_still_gives_metro_option(fake, no_buses):
    fake.routes["/api/metro/sefersaatleri"] = (503, {})
    r = await plan_transit_trip("Bornova", "Konak", now=WED_EVENING)
    m = next(o for o in r.options if o.mode == "metro")
    assert m.headway_min is None and "alınamadı" in m.note


async def test_user_location_as_origin(schedules, no_buses):
    r = await plan_transit_trip("konumum", "Alsancak", 38.39, 27.17, now=WED_EVENING)
    assert r.origin.kind == "user" and r.origin.lat == 38.39
    assert "origin=38.390000,27.170000" in r.maps_url


async def test_named_origin_wins_over_location(schedules, no_buses):
    r = await plan_transit_trip("Bornova", "Konak", 38.0, 27.0, now=WED_EVENING)
    assert r.origin.name == "Bornova"


async def test_iskele_prefers_pier(schedules, no_buses):
    r = await plan_transit_trip("Bornova Metro", "Karşıyaka İskele", now=WED_EVENING)
    assert r.origin.kind == "metro"
    assert r.destination.kind == "pier" and r.destination.name == "Karşıyaka"


async def test_unknown_place(schedules):
    r = await plan_transit_trip("Narnia", "Konak", now=WED_EVENING)
    assert r.error is not None and r.error.code == "not_found" and "Narnia" in r.error.message
    assert r.maps_url is None and r.options == []


async def test_far_trip_has_no_walk_option(schedules, no_buses):
    r = await plan_transit_trip("Aliağa", "Konak", now=WED_EVENING)
    assert all(o.mode != "walk" for o in r.options)


def test_to_part():
    assert planner._to_part("TINAZTEPE - KONAK") == "konak"
    assert planner._to_part("TINAZTEPE-KONAK") == "konak"
    assert planner._to_part("KONAK - EVKA-3") == "evka 3"
    assert planner._to_part("TINAZTEPE LOZAN MEYDANI") == ""


async def test_destination_side_failure_falls_back_to_line_name(schedules, buca_konak_buses, monkeypatch):
    from izmir_mcp.http import SourceFailure
    from izmir_mcp.models import ErrorCode, SourceError

    real = eshot.approaching_buses

    async def approaching(stop_id, retries=None):
        if stop_id == "10036":
            raise SourceFailure(SourceError(code=ErrorCode.SOURCE_UNAVAILABLE, source="ESHOT", message="429"))
        return await real(stop_id, retries)
    monkeypatch.setattr(eshot, "approaching_buses", approaching)
    r = await plan_transit_trip("Buca", "Konak", now=WED_EVENING)
    assert {o.line for o in r.options if o.mode == "bus"} == {"304"} and r.unavailable == []


async def test_izban_after_midnight_says_no_service(schedules, no_buses):
    r = await plan_transit_trip("Çiğli", "Alsancak", now=datetime(2026, 12, 3, 1, 30, tzinfo=IZMIR_TZ))
    best = next(o for o in r.options if o.mode == "izban")
    assert best.departure_times[0] == "05:16" and "sıradaki sefer 05:16" in best.note


async def test_metro_gap_between_spans_uses_next_span(fake, no_buses):
    fake.routes["/api/metro/sefersaatleri"] = (200, [
        {"TarifeId": 1, "BaslangicSaati": "06:00:00", "BitisSaati": "10:00:00", "Aralik": 5},
        {"TarifeId": 1, "BaslangicSaati": "10:30:00", "BitisSaati": "00:20:00", "Aralik": 8},
    ])
    r = await plan_transit_trip("Bornova", "Konak", now=datetime(2026, 12, 2, 10, 15, tzinfo=IZMIR_TZ))
    m = next(o for o in r.options if o.mode == "metro")
    assert m.departure_times == ["10:30"] and m.wait_min == 15


async def test_metro_after_saturday_last_train_uses_sunday_timetable(schedules, no_buses):
    r = await plan_transit_trip("Bornova", "Konak", now=datetime(2026, 12, 6, 2, 0, tzinfo=IZMIR_TZ))  # Pazar 02:00
    m = next(o for o in r.options if o.mode == "metro")
    assert m.departure_times == ["06:00"] and m.headway_min == 7.5  # Pazar tarifesi (3), Cumartesi'nin değil


async def test_overlapping_stop_sets_use_next_destination_stop(schedules, buca_konak_buses):
    # Otobüs 3 önce başlangıç durağından (2 durak kala) geçiyor; varış tarafında hem o durak hem 12 durak sonrası var
    buca_konak_buses["10036"].append(_bus("555", "BUCA - HALKAPINAR", 3, 2))
    r = await plan_transit_trip("Buca", "Konak", now=WED_EVENING)
    assert next(o for o in r.options if o.line == "555").stops == 10


async def test_line_seen_ambiguous_earlier_is_not_trusted_later(schedules, buca_konak_buses):
    await plan_transit_trip("Buca", "Konak", now=WED_EVENING)  # 777 iki yönde aynı adla görüldü
    buca_konak_buses["40035"][:] = [_bus("777", "BUCA - KONAK", 6, 2, 2)]
    r = await plan_transit_trip("Buca", "Konak", now=WED_EVENING)
    assert all(o.line != "777" for o in r.options)


async def test_bus_seen_reaching_destination_first_is_dropped(schedules, buca_konak_buses):
    # Adı "KONAK" ile bitiyor ama canlı veri bu otobüsün Konak'a başlangıç durağından önce vardığını gösteriyor
    buca_konak_buses["40035"].append(_bus("888", "TINAZTEPE - KONAK", 9, 8))
    buca_konak_buses["10036"].append(_bus("888", "TINAZTEPE - KONAK", 9, 2))
    r = await plan_transit_trip("Buca", "Konak", now=WED_EVENING)
    assert all(o.line != "888" for o in r.options)


def test_dest_tokens_need_every_distinctive_word():
    from izmir_mcp.models import TripPoint

    ege = TripPoint(query="Ege Üniversitesi", name="Ege Üniversitesi", kind="metro", lat=38.46, lon=27.23)
    tokens = planner._dest_tokens(ege)
    assert tokens == {"ege"}
    assert not tokens <= set(planner._to_part("BORNOVA - DOKUZ EYLÜL ÜNİVERSİTESİ").split())
    assert tokens <= set(planner._to_part("KONAK - EGE ÜNİVERSİTESİ").split())
    deu = TripPoint(query="x", name="Dokuz Eylül Üniversitesi Hastanesi", kind="metro", lat=38.39, lon=27.04)
    assert not planner._dest_tokens(deu) <= set(planner._to_part("KONAK - TEPECİK HASTANESİ").split())


def test_numbered_places_do_not_match_each_other():
    from izmir_mcp.models import TripPoint

    evka3 = planner._dest_tokens(TripPoint(query="Evka 3", name="Evka - 3", kind="metro", lat=38.47, lon=27.23))
    assert evka3 == {"evka", "3"}
    assert not evka3 <= set(planner._to_part("KONAK - EVKA-1").split())
    assert evka3 <= set(planner._to_part("KONAK - EVKA-3").split())
    assert evka3 <= set(planner._to_part("Tınaztepe - Evka 3 Metro").split())


async def test_metro_just_before_service_ends_uses_next_morning(schedules, no_buses):
    r = await plan_transit_trip("Bornova", "Konak", now=datetime(2026, 12, 3, 0, 18, tzinfo=IZMIR_TZ))  # Perş. 00:18
    m = next(o for o in r.options if o.mode == "metro")
    assert m.departure_times == ["06:00"] and "çalışmıyor" in m.note


async def test_metro_near_end_of_contiguous_span_keeps_running(schedules, no_buses):
    r = await plan_transit_trip("Bornova", "Konak", now=datetime(2026, 12, 2, 19, 59, tzinfo=IZMIR_TZ))
    m = next(o for o in r.options if o.mode == "metro")
    assert m.departure_times == [] and m.headway_min == 5


async def test_bus_alights_at_best_destination_stop(schedules, buca_konak_buses, monkeypatch):
    far = {"id": "10099", "name": "Uzak Durak", "lat": 38.4220, "lon": 27.1290, "distance_m": 550}
    near = {"id": "10036", "name": "Konak", "lat": 38.4180, "lon": 27.1290, "distance_m": 50}
    real_nearby = eshot.nearby_stops

    async def nearby(lat, lon):
        return await real_nearby(lat, lon) if lat < 38.40 else [far, near]
    monkeypatch.setattr(eshot, "nearby_stops", nearby)
    buca_konak_buses["10099"] = [_bus("555", "BUCA - HALKAPINAR", 3, 10)]
    buca_konak_buses["10036"][:] = [_bus("555", "BUCA - HALKAPINAR", 3, 11)]
    r = await plan_transit_trip("Buca", "Konak", now=WED_EVENING)
    o = next(o for o in r.options if o.line == "555")
    assert o.alight == "Konak" and o.stops == 9


async def test_bus_moving_away_on_overlapping_ends_is_dropped(schedules, buca_konak_buses, monkeypatch):
    # Varış tarafındaki tek "sonraki" durak varışa binilen duraktan daha uzak: otobüs varıştan uzaklaşıyor
    # Binilen durak varışa ~200 m (uçlar yakın); otobüsün sonraki durağı varışa 590 m
    board = {"id": "40035", "name": "Yakın", "lat": 38.4180, "lon": 27.1305, "distance_m": 50}
    away = {"id": "10077", "name": "Ötede", "lat": 38.4200, "lon": 27.1350, "distance_m": 590}

    async def nearby(lat, lon):
        return [board] if lat < 38.40 else [away]
    monkeypatch.setattr(eshot, "nearby_stops", nearby)
    buca_konak_buses["10077"] = [_bus("555", "BUCA - HALKAPINAR", 3, 3)]
    r = await plan_transit_trip("Buca", "Konak", now=WED_EVENING)
    assert all(o.line != "555" for o in r.options)


async def test_partial_origin_failure_is_reported(schedules, buca_konak_buses, monkeypatch):
    from izmir_mcp.http import SourceFailure
    from izmir_mcp.models import ErrorCode, SourceError

    origin = [{"id": "40035", "name": "A", "lat": 38.3865, "lon": 27.1705, "distance_m": 50},
              {"id": "40036", "name": "B", "lat": 38.3866, "lon": 27.1706, "distance_m": 60}]
    dest = [{"id": "10036", "name": "Konak", "lat": 38.4180, "lon": 27.1290, "distance_m": 150}]

    async def nearby(lat, lon):
        return origin if lat < 38.40 else dest
    real = eshot.approaching_buses

    async def approaching(stop_id, retries=None):
        if stop_id == "40036":
            raise SourceFailure(SourceError(code=ErrorCode.SOURCE_UNAVAILABLE, source="ESHOT", message="429"))
        return await real(stop_id, retries)
    monkeypatch.setattr(eshot, "nearby_stops", nearby)
    monkeypatch.setattr(eshot, "approaching_buses", approaching)
    r = await plan_transit_trip("Buca", "Konak", now=WED_EVENING)
    assert r.unavailable == [] and any(o.line == "304" for o in r.options)
    assert any("1 durak için şu an cevap vermedi" in n for n in r.meta.notes)
