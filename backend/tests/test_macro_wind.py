"""Real yields and the dollar: published-before-the-day values only, the filter study's rules, and the agent's macro facts."""

from __future__ import annotations

import numpy as np

from app.global_markets import macro_filter
from app.global_markets.agent import snapshot
from app.global_markets.data import fred

from .test_global_agent import NOW, market


def series(values, start="2024-01-01"):
    days = np.arange(np.datetime64(start, "D"), np.datetime64(start, "D") + np.timedelta64(len(values), "D"))
    return fred.Series(days, np.array(values, dtype=float))


def test_values_dated_on_or_after_the_day_are_never_used():
    s = series([1.0, 2.0, 3.0, 4.0])                      # 1 Jan .. 4 Jan
    assert s.as_of("2024-01-03") == ("2024-01-02", 2.0)
    assert s.change("2024-01-04", 2) == 2.0 and s.change("2024-01-02", 2) is None


def test_the_filters_take_buys_with_the_wind_and_sells_against_it():
    w = macro_filter.Wind.__new__(macro_filter.Wind)
    w.real = series([2.0 - 0.01 * i for i in range(40)])   # real yields falling
    w.dollar = series([100.0 + 0.1 * i for i in range(40)])  # dollar rising
    day = "2024-02-05"
    assert w.ok("real yields", "buy", day) is True and w.ok("real yields", "sell", day) is False
    assert w.ok("dollar", "buy", day) is False and w.ok("dollar", "sell", day) is True
    assert w.ok("both", "buy", day) is False and w.ok("both", "sell", day) is False
    assert w.ok("real yields", "buy", "2024-01-10") is None                # under 20 days of history: no judgement


def test_the_agent_sees_the_macro_wind_in_plain_words():
    lots = {"DFII10": series([2.0 - 0.01 * i for i in range(40)], "2026-09-25"),
            "DTWEXBGS": series([100.0 + 0.1 * i for i in range(40)], "2026-09-25"),
            "DGS10": series([4.0] * 40, "2026-09-25")}
    f = snapshot.build(NOW, market(NOW), source="spot", headlines=[], macro_series=lots)
    m = f["macro"]
    assert m["us_10y_real_yield_pct"]["change_20_days"] == -0.2 and m["us_dollar_broad_index"]["change_20_days"] == 2.0
    assert "real yields fell over 20 days (usually good for gold)" in m["reading"]
    assert "the dollar rose over 20 days (usually bad for gold)" in m["reading"] and "did not make" in m["reading"]
    assert "macro" not in snapshot.build(NOW, market(NOW), source="spot", headlines=[])          # no data: no macro section
