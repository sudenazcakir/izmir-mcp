"""Metro, İZBAN ve İZDENİZ tarifeleri (openapi.izmir.bel.tr, anahtarsız).

Bu üç sistem için canlı veri yok; "sıradaki sefer" tarifeden hesaplanır.
- Metro: yalnız saat aralığı başına sefer sıklığı (Aralik, dk) veriyor, sefer listesi yok.
- İZBAN: iki istasyon arasındaki kalkış/varış saatleri. Gün parametresi yok.
- İZDENİZ: iki iskele arasındaki seferler, gün bazında (1 = Pazartesi … 7 = Pazar), iptal bilgisiyle.
"""

from ..config import get_settings
from ..http import get_json_cached
from .transit_static import SOURCE_IZBAN, SOURCE_IZDENIZ, SOURCE_METRO

SCHEDULE_TTL = 6 * 3600


async def metro_headways() -> list[dict]:
    """[{TarifeId, BaslangicSaati 'HH:MM:SS', BitisSaati, Aralik (dk)}]. TarifeId 1 hafta içi, 2 Cumartesi, 3 Pazar."""
    base = get_settings().izmir_api_base
    data, _, _ = await get_json_cached(f"{base}/api/metro/sefersaatleri", source=SOURCE_METRO, ttl=SCHEDULE_TTL)
    return data if isinstance(data, list) else []


async def izban_trips(from_id: int, to_id: int) -> list[dict]:
    """[{HareketSaati 'HH:MM:SS', VarisSaati}]. Boş liste: iki istasyon arasında aktarmasız sefer yok."""
    base = get_settings().izmir_api_base
    data, _, _ = await get_json_cached(f"{base}/api/izban/sefersaatleri/{int(from_id)}/{int(to_id)}",
                                       source=SOURCE_IZBAN, ttl=SCHEDULE_TTL)
    return data if isinstance(data, list) else []


async def ferry_trips(from_id: int, to_id: int, day_id: int) -> list[dict]:
    """Seferler: [{dep 'HH:MM:SS', arr 'HH:MM:SS' | None, cancelled}]. day_id 1 = Pazartesi … 7 = Pazar."""
    base = get_settings().izmir_api_base
    data, _, _ = await get_json_cached(
        f"{base}/api/izdeniz/vapursaatleri/{int(from_id)}/{int(to_id)}/{int(day_id)}/0",
        source=SOURCE_IZDENIZ, ttl=SCHEDULE_TTL)
    out: list[dict] = []
    for line in data if isinstance(data, list) else []:
        for row in (line.get("seferSatirlari") or []) if isinstance(line, dict) else []:
            times = row.get("seferSaatleri") or []
            if len(times) < 2:
                continue
            dep, arr = times[0].get("KalkisSaati"), times[-1].get("VarisSaati")
            if dep:
                out.append({"dep": dep, "arr": arr, "cancelled": bool(row.get("IptalMi"))})
    return out
