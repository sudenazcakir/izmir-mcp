"""Gerçek İzmir API'sine karşı duman testi: `pytest -m live`"""

import pytest

from izmir_mcp import tools

pytestmark = pytest.mark.live


async def test_live_bornova_metro():
    r = await tools.get_stop_arrivals("Bornova Metro")
    assert r.error is None, r.error
    assert any(s.name == "Bornova Metro" for s in r.stops)


async def test_live_buca_pharmacies():
    r = await tools.find_pharmacies("Buca")
    assert r.error is None, r.error
    assert r.pharmacies


# Demo a): beş rota, her biri beklenen türde aktarmasız bir seçenek vermeli (gece servis yoksa da ilk sefer verilir).
@pytest.mark.parametrize("origin,destination,mode", [
    ("Bornova", "Konak", "metro"),
    ("Karşıyaka İskele", "Alsancak İskele", "ferry"),
    ("Buca", "Konak", "bus"),
    ("Narlıdere", "Bornova", "metro"),
    ("Çiğli", "Alsancak", "izban"),
])
async def test_live_demo_routes(origin, destination, mode):
    from izmir_mcp import planner

    r = await planner.plan_transit_trip(origin, destination)
    assert r.error is None, r.error
    if mode == "bus" and "ESHOT" in r.unavailable:
        pytest.skip("ESHOT şu an cevap vermiyor")
    assert any(o.mode == mode for o in r.options), [o.title for o in r.options]
