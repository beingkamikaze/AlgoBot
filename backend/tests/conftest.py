"""Tests never reach the real Kite: no Kite login unless a test installs a fake (tests/fakes.py FakeKiteConnect)."""

import pytest

from app.market import feed, kite, ticks


@pytest.fixture(autouse=True)
def no_real_kite(monkeypatch):
    monkeypatch.setattr(kite, "resolver", lambda: None)
    kite.forget()
    feed.clear_caches()
    monkeypatch.setattr(ticks, "builder", ticks.BarBuilder())
    yield
    kite.forget()


@pytest.fixture(autouse=True)
def no_live_gold_price(monkeypatch):
    """No test asks Twelve Data for a price: a paper close waits for the next bar unless a test supplies a quote."""
    from app.global_markets.data import feed as gold_feed
    monkeypatch.setattr(gold_feed, "quote", lambda symbol, source=None: None)
    from app.global_markets.data import twelvedata as gold_td

    def no_price(*a, **k):
        raise gold_td.TwelveDataError("no live prices in tests")
    monkeypatch.setattr(gold_td, "price", no_price)               # feed.watch_quote too (a test can supply its own)


@pytest.fixture(autouse=True)
def private_twelvedata_count(monkeypatch, tmp_path):
    """Tests count Twelve Data calls in a temporary file, never in the app's own."""
    from app.global_markets.data import twelvedata
    monkeypatch.setattr(twelvedata, "COUNT_FILE", tmp_path / "twelvedata_calls.json")
    monkeypatch.setattr(twelvedata, "_calls", {"day": None, "counts": {}})
    monkeypatch.setattr(twelvedata, "_out", {"day": None, "keys": set()})


@pytest.fixture(autouse=True)
def no_real_gold_lab(monkeypatch):
    """The gold scanner asks the Lab for approved versions: tests get none unless they supply some."""
    from app.global_markets import lab
    monkeypatch.setattr(lab, "approved", lambda: [])


@pytest.fixture(autouse=True)
def private_agent_control(monkeypatch, tmp_path):
    """Tests keep the agent's pause and extra looks in a temporary file, never in the app's own."""
    from app.global_markets.agent import desk
    monkeypatch.setattr(desk, "CONTROL_FILE", tmp_path / "agent_control.json")
