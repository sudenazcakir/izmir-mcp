import httpx
import pytest

from izmir_mcp import http
from izmir_mcp.config import get_settings
from izmir_mcp.http import SourceFailure, get_json
from izmir_mcp.sources import eshot


@pytest.fixture
def seq(fake, monkeypatch):
    """Sırayla verilen durum kodlarını döndüren transport (fake fixture'ı ayarları ve önbelleği sıfırlıyor)."""
    monkeypatch.setattr(get_settings(), "rate_limit_retry_seconds", 0)
    calls: list[str] = []
    statuses: list[int] = []

    def handler(request):
        calls.append(request.url.path)
        code = statuses.pop(0) if statuses else 200
        return httpx.Response(code, json=[] if code == 200 else {"message": "API rate limit exceeded"})

    http.set_client(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return statuses, calls


async def test_eshot_429_is_retried_once(seq):
    statuses, calls = seq
    statuses[:] = [429, 200]
    assert await eshot.approaching_buses("40035", retries=0) == []
    assert len(calls) == 2


async def test_eshot_429_twice_fails(seq):
    statuses, calls = seq
    statuses[:] = [429, 429]
    with pytest.raises(SourceFailure) as e:
        await eshot.approaching_buses("40036", retries=0)
    assert e.value.error.code == "source_unavailable" and "429" in e.value.error.message
    assert len(calls) == 2


async def test_other_sources_do_not_retry_429_by_default(seq):
    statuses, calls = seq
    statuses[:] = [429, 200]
    with pytest.raises(SourceFailure):
        await get_json("https://example.test/x", source="Open-Meteo", retries=0)
    assert len(calls) == 1


async def test_eshot_429_does_not_open_breaker(seq):
    from izmir_mcp.breaker import breakers

    statuses, calls = seq
    statuses[:] = [429] * 10  # eşiği (3) aşacak kadar art arda sınır
    for i in range(4):
        with pytest.raises(SourceFailure):
            await eshot.approaching_buses(f"4100{i}", retries=0)
    assert breakers.allow("ESHOT")  # ESHOT ayakta sayılır; canlı harita vb. kapanmaz
    assert len(calls) == 8


async def test_other_source_429_still_counts_for_breaker(seq):
    from izmir_mcp.breaker import breakers

    statuses, _ = seq
    statuses[:] = [429] * 3
    for _ in range(3):
        with pytest.raises(SourceFailure):
            await get_json("https://example.test/y", source="Open-Meteo", retries=0)
    assert not breakers.allow("Open-Meteo")


async def test_eshot_probe_429_does_not_open_breaker(seq):
    from izmir_mcp import tools
    from izmir_mcp.breaker import breakers

    statuses, _ = seq
    statuses[:] = [429] * 8
    probe = tools._probes()["ESHOT"]
    for _ in range(4):
        with pytest.raises(SourceFailure):
            await probe()
    assert breakers.allow("ESHOT")


async def test_eshot_429_is_visible_in_source_status(seq):
    from izmir_mcp import tools

    statuses, _ = seq
    statuses[:] = [200, 429, 429]
    probe = tools._probes()["ESHOT"]
    await probe()  # önce ayakta
    with pytest.raises(SourceFailure):
        await probe()  # sonra iki kez 429
    st = tools._status_of("ESHOT")
    assert st.state == "degraded" and "429" in (st.last_error or "")
    assert st.consecutive_failures == 0


async def test_429_during_half_open_trial_closes_breaker(seq, monkeypatch):
    from izmir_mcp import breaker
    from izmir_mcp.breaker import breakers

    statuses, _ = seq
    for _ in range(3):
        breakers.record_failure("ESHOT", "boom")
    assert not breakers.allow("ESHOT")
    t = breaker._monotonic() + get_settings().breaker_cooldown_seconds + 1
    monkeypatch.setattr(breaker, "_monotonic", lambda: t)
    statuses[:] = [429, 429]
    with pytest.raises(SourceFailure):
        await eshot.approaching_buses("41100", retries=0)
    assert breakers.allow("ESHOT") and breakers.allow("ESHOT")  # kapandı: birden çok isteğe izin var
