import pytest
from app.search.gate import should_search

pytestmark = pytest.mark.asyncio

async def test_should_search_kelsier():
    res = await should_search("Who is Kelsier from Mistborn?")
    assert res is True

async def test_should_not_search_gravity():
    res = await should_search("Explain how gravity works")
    assert res is False


async def test_should_search_defaults_yes_when_no_models(monkeypatch):
    from app.search import gate
    monkeypatch.setattr(gate, "get_cached_config", lambda _fn: _async_val({}))
    assert await should_search("anything") is True


async def test_should_search_defaults_yes_on_error(monkeypatch):
    from types import SimpleNamespace
    from app.search import gate

    async def boom(**_kwargs):
        raise RuntimeError("timeout")

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=boom)))
    monkeypatch.setattr(gate, "get_cached_config", lambda _fn: _async_val({"search_gate_model": {"nim": "m1", "cloudflare": "m2"}}))
    monkeypatch.setattr(gate, "is_production", lambda _cfg: False)
    monkeypatch.setattr(gate, "get_client", lambda _p: fake_client)
    assert await should_search("anything") is True


async def _async_val(val):
    return val
