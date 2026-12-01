"""Code-measured chart patterns for the gold agent: swings, structure, candles, the London fix, and closed bars only."""

from __future__ import annotations

import datetime as dt

from app.global_markets import patterns as pt
from app.global_markets.agent import snapshot
from app.market.models import Bar

from .test_global_agent import NOW, market

UTC = dt.timezone.utc


def hl(highs, lows, start=1_800_000_000):
    return [Bar(start + i * 900, (h + lo) / 2, h, lo, (h + lo) / 2, 0, True) for i, (h, lo) in enumerate(zip(highs, lows))]


def test_swings_need_two_lower_bars_on_each_side_and_make_a_structure():
    highs = [10, 11, 13, 12, 11, 12, 14, 16, 15, 14, 16, 18, 17, 16]
    lows = [8, 7, 9, 10, 9, 8, 10, 12, 13, 12, 11, 13, 15, 14]
    up = hl(highs, lows)
    h, lo = pt.swings(up)
    assert [p for _, p in h] == [13, 16, 18] and [p for _, p in lo] == [8, 11]
    assert pt.structure(h, lo) == "up: higher highs and higher lows"
    down = hl([30 - x for x in lows], [30 - x for x in highs])       # the mirror image
    assert pt.structure(*pt.swings(down)) == "down: lower highs and lower lows"
    assert pt.swings(up[:4]) == ([], [])                              # the last 2 bars can never be a swing
    tie = hl([10, 11, 12, 12, 11, 10], [5, 5, 5, 5, 5, 5])
    assert pt.swings(tie)[0] == []                                    # two equal highs: neither is a swing


def test_candle_names():
    prev = Bar(0, 100, 106, 98, 104, 0, True)
    assert any("inside bar" in x for x in pt.candle(prev, Bar(1, 103, 105, 99, 101, 0, True)))
    assert any("bearish engulfing" in x for x in pt.candle(prev, Bar(1, 105, 106.5, 97, 99, 0, True)))
    assert any("long lower wick" in x for x in pt.candle(prev, Bar(1, 103, 104, 95, 103.5, 0, True)))
    assert any("doji" in x for x in pt.candle(prev, Bar(1, 101, 104, 98, 101.2, 0, True)))


def test_the_next_london_fix_skips_weekends():
    fri_evening = dt.datetime(2026, 11, 6, 16, 0, tzinfo=UTC)          # after Friday's PM fix
    f = pt.next_fix(fri_evening)
    assert f["name"] == "London gold fix AM" and f["minutes_away"] == round((dt.datetime(2026, 11, 9, 10, 30, tzinfo=UTC)
                                                                               - fri_evening).total_seconds() / 60)
    assert pt.next_fix(dt.datetime(2026, 11, 3, 12, 0, tzinfo=UTC))["name"] == "London gold fix PM"


def test_the_agent_gets_patterns_from_closed_bars_only():
    b = market(NOW)
    f = snapshot.build(NOW, b, source="spot", headlines=[])
    p = f["patterns"]
    assert "structure_15m" in p and p["last_5m_candle"] and p["next_london_fix"]["name"].startswith("London gold fix")
    forming = dict(b)
    last = b["5m"][-1]
    forming["5m"] = b["5m"] + [Bar(last.t + 300, last.c, last.c + 50, last.c - 50, last.c, 0, False)]
    assert snapshot.build(NOW, forming, source="spot", headlines=[])["patterns"] == p    # a forming bar changes nothing


def _bar(i, o, h, lo, c):
    return Bar(1_800_000_000 + i * 900, o, h, lo, c, 0, True)


def _quiet(n, start=0, at=100.0):
    # decisive bars (body 1.6 of a 2.0 range, alternating), so only the base we add counts as indecision; ATR about 2
    return [_bar(start + i, at - 0.8 if i % 2 else at + 0.8, at + 1.0, at - 1.0, at + 0.8 if i % 2 else at - 0.8) for i in range(n)]


def test_a_base_left_by_a_strong_candle_is_a_zone_until_price_closes_through_it():
    bars = _quiet(20)
    bars += [_bar(20, 100.0, 100.8, 99.6, 100.1),                    # indecision: body 0.1 of a 1.2 range
             _bar(21, 100.1, 106.5, 100.0, 106.3)]                    # strong candle up: range 6.5, body 6.2
    bars += _quiet(5, start=22, at=107.0)
    (z,) = pt.zones(bars)
    assert (z["kind"], z["top"], z["bottom"], z["touches"]) == ("demand", 100.8, 99.6, 0)
    near = pt.nearest_zones(bars, 107.0, 2.0)
    assert near["demand_zone_below"]["freshness"] == "fresh (untouched)" and near["demand_zone_below"]["typical_moves_away"] == 3.1
    back = bars + [_bar(27, 106.0, 106.2, 100.5, 101.0)]             # comes back into the zone: tested once
    assert pt.zones(back)[0]["touches"] == 1
    broken = back + [_bar(28, 101.0, 101.2, 98.5, 99.0)]             # closes below its bottom: the zone failed
    assert pt.zones(broken) == []


def test_a_strong_candle_down_makes_a_supply_zone_and_weak_candles_make_none():
    bars = _quiet(20) + [_bar(20, 100.0, 100.6, 99.4, 99.9), _bar(21, 99.9, 100.0, 93.5, 93.7)] + _quiet(3, start=22, at=93.0)
    (z,) = pt.zones(bars)
    assert z["kind"] == "supply" and pt.nearest_zones(bars, 93.0, None)["supply_zone_above"]["bottom"] == 99.4
    weak = _quiet(20) + [_bar(20, 100.0, 100.6, 99.4, 99.9), _bar(21, 99.9, 103.0, 97.0, 100.5)] + _quiet(3, start=22)
    assert pt.zones(weak) == []                                       # a big range but a small body is not a departure
