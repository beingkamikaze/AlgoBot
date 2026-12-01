"""The six gold strategies added on 30 Nov 2026: no look-ahead, sane stops, and research-only ones never scanned live."""

from __future__ import annotations

import datetime as dt

import numpy as np
import pytest

from app.global_markets import scanner
from app.global_markets.clock import session_name
from app.global_markets.data.bars import Ohlcv
from app.global_markets.strategies.base import Frame, lookahead_violations
from app.global_markets.strategies.library import STRATEGIES, describe, make
from app.global_markets.strategies.more import MORE

NEW = [s.id for s in MORE]


def walk(days: int = 22, seed: int = 7) -> Ohlcv:
    """1-minute mid bars on gold's open hours: a random walk with slow trends, so every rule has something to find."""
    rng = np.random.RandomState(seed)
    start = dt.datetime(2024, 3, 3, 23, 0, tzinfo=dt.timezone.utc)          # Sunday 18:00 New York
    t, price, drift = [], 2000.0, 0.0
    o, h, lo, c, v = [], [], [], [], []
    for m in range(days * 24 * 60):
        when = start + dt.timedelta(minutes=m)
        if session_name(when) is None:
            continue
        if m % 600 == 0:
            drift = rng.normal(0, 0.06)
        step = drift + rng.normal(0, 0.6)
        op, cl = price, price + step
        t.append(int(when.timestamp()))
        o.append(op); c.append(cl); h.append(max(op, cl) + abs(rng.normal(0, 0.3))); lo.append(min(op, cl) - abs(rng.normal(0, 0.3)))
        v.append(float(rng.randint(5, 50)))
        price = cl
    a = lambda x: np.array(x, dtype=float)  # noqa: E731
    return Ohlcv(np.array(t, dtype=np.int64), a(o), a(h), a(lo), a(c), a(v))


@pytest.fixture(scope="module")
def m1():
    return walk()


@pytest.mark.parametrize("sid", NEW)
def test_no_strategy_reads_the_future(sid, m1):
    s = make(sid)
    f = Frame.from_m1("XAUUSD", s.timeframe, m1)
    assert lookahead_violations(s, f, every=40) == []


@pytest.mark.parametrize("sid", NEW)
def test_signals_have_stops_on_the_right_side_and_a_target(sid, m1):
    s = make(sid)
    f = Frame.from_m1("XAUUSD", s.timeframe, m1)
    found = [c for i in range(len(f)) if (c := s.check(f, i))]
    for c in found:
        ref = f.c[c.signal_index]
        assert (c.stop < ref) if c.side == "buy" else (c.stop > ref)
        assert c.target_r > 0 and c.rule and c.conditions


def test_at_least_most_of_them_fire_on_three_weeks_of_prices(m1):
    fired = set()
    for sid in NEW:
        s = make(sid)
        f = Frame.from_m1("XAUUSD", s.timeframe, m1)
        if any(s.check(f, i) for i in range(len(f))):
            fired.add(sid)
    assert len(fired) >= 4, fired


def test_the_vwap_pullback_is_research_only_and_the_scanner_skips_it(monkeypatch):
    assert {d["id"]: d["auto_scan"] for d in describe()}["vwap-pullback"] is False
    seen = []
    monkeypatch.setattr(scanner, "make", lambda sid, params=None: seen.append(sid) or make(sid, params))
    monkeypatch.setattr(scanner, "_approved", lambda: [])
    monkeypatch.setattr(scanner, "market_status", lambda now: type("M", (), {"is_open": True, "trading_day": dt.date(2026, 11, 3)})())
    monkeypatch.setattr(scanner, "day_window", lambda day, w: type("W", (), {"entry_start": dt.datetime(2026, 11, 3, 8, tzinfo=dt.timezone.utc),
                                                                            "entry_end": dt.datetime(2026, 11, 3, 16, tzinfo=dt.timezone.utc)})())
    monkeypatch.setattr(scanner, "db", lambda: type("D", (), {"select": lambda *a, **k: []})())
    monkeypatch.setattr(scanner.feed, "default_source", lambda: "spot")
    scanner.scan(dt.datetime(2026, 11, 3, 9, tzinfo=dt.timezone.utc), bars_by_tf={"5m": [], "15m": [], "1m": []})
    assert "vwap-pullback" not in seen and "ema-pullback" in seen and len(STRATEGIES) == 13


def _sig(i, sid, side, minute, state="new"):
    return {"id": str(i), "strategy_id": sid, "side": side, "state": state,
            "signal_ts": (dt.datetime(2026, 12, 1, 9, 0, tzinfo=dt.timezone.utc) + dt.timedelta(minutes=minute)).isoformat(),
            "explanation": {"confidence": "low"}}


def test_signals_are_ranked_by_agreement_and_conflicts_are_marked():
    rows = [_sig(1, "supertrend", "buy", 0), _sig(2, "ema-pullback", "buy", 10), _sig(3, "asia-breakout", "buy", 20),
            _sig(4, "range-fade", "sell", 25), _sig(5, "pdh-breakout", "buy", 120), _sig(6, "failed-break", "sell", -60, state="expired")]
    out = {r["id"]: r for r in scanner.with_agreement(rows)}
    assert out["2"]["agree_with"] == ["asia-breakout", "supertrend"] and out["2"]["conflicts_with"] == ["range-fade"]
    assert out["5"]["agree_with"] == [] and out["5"]["conflicts_with"] == []                     # two hours later: alone
    order = [r["id"] for r in scanner.with_agreement(rows)]
    assert order[-1] == "6"                                                                     # expired last
    assert order.index("1") < order.index("5")                                                  # 2 agree, 1 conflict beats alone
