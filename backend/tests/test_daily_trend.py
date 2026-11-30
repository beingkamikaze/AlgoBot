"""Daily gold trend research: next-day entries, Donchian stops, overnight swaps, research days only."""

from __future__ import annotations

import inspect
import subprocess
import sys

import numpy as np
import pytest

from app.global_markets import daily_trend as dtr
from app.global_markets.data import daily, rates

SPREAD = 0.4


def days(mids: list[float], start="2010-01-04", rng=1.0) -> daily.Daily:
    m = np.array(mids, dtype=float)
    o = np.concatenate([[m[0]], m[:-1]])
    h, lo = np.maximum(o, m) + rng, np.minimum(o, m) - rng
    half = SPREAD / 2
    return daily.Daily(date=np.arange(np.datetime64(start, "D"), np.datetime64(start, "D") + np.timedelta64(len(m), "D")), bo=o - half, bh=h - half, bl=lo - half,
                       bc=m - half, ao=o + half, ah=h + half, al=lo + half, ac=m + half, v=np.ones(len(m)))


ZERO = rates.Rates.flat(0.0)


def test_swap_is_charged_every_night_and_a_short_never_earns_one():
    r = rates.Rates.flat(0.05)
    assert rates.swap_cost(True, 3600.0, "2024-01-01", "2024-01-11", r) == pytest.approx(3600 * 0.075 / 360 * 10)
    assert rates.swap_cost(False, 3600.0, "2024-01-01", "2024-01-11", r) == 0.0          # 2.5 % markup minus 5 %: no credit
    assert rates.swap_cost(False, 3600.0, "2024-01-01", "2024-01-11", rates.Rates.flat(0.01)) == pytest.approx(3600 * 0.015 / 36)


def test_ma200_goes_long_at_the_next_open_after_the_close_crosses_and_pays_the_ask():
    mids = [1000.0] * 210 + [1000.0 + 2 * i for i in range(1, 60)]
    d = days(mids)
    (t,) = dtr.run(d, dtr.Setting("ma", 1, 200, False), ZERO)
    assert t["side"] == "buy" and t["entry_day"] == str(d.date[211])                  # crossed on day 210's close
    assert t["entry"] == round(d.ao[211] + dtr.SLIPPAGE, 2) and t["reason"] == "end of data" and t["r"] > 0


def test_a_donchian_long_is_stopped_at_two_atr_below_the_entry():
    mids = [1000.0 + (i % 2) for i in range(60)] + [1010.0, 1020.0, 990.0, 960.0]
    d = days(mids)
    tr = dtr.run(d, dtr.Setting("donchian", 20, 10, False), ZERO)
    stopped = [t for t in tr if t["reason"] == "stop"]
    assert stopped and stopped[0]["side"] == "buy" and stopped[0]["r"] < -0.9


def test_long_only_never_sells_and_shorts_appear_when_allowed():
    mids = [1000.0] * 260 + [1000.0 - 3 * i for i in range(1, 80)]
    d = days(mids)
    assert dtr.run(d, dtr.Setting("tsmom", 63, 0, False), ZERO) == []
    tr = dtr.run(d, dtr.Setting("tsmom", 63, 0, True), ZERO)
    assert tr and all(t["side"] == "sell" for t in tr)


def test_daily_research_cannot_read_a_held_back_day(tmp_path):
    p = daily.path("XAUUSD", tmp_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = ["date,bo,bh,bl,bc,ao,ah,al,ac,v"] + [f"{d},1,2,0.5,1.5,1.1,2.1,0.6,1.6,1" for d in
                                                 ("2025-02-04", "2025-02-05", "2025-02-06", "2025-02-07")]
    p.write_text("\n".join(rows))
    r = daily.research_days("XAUUSD", tmp_path)
    assert [str(x) for x in r.date] == ["2025-02-04", "2025-02-05"]
    assert "research_days()" in inspect.getsource(dtr.main)


def test_it_loads_no_nse_code():
    code = ("import sys; import app.global_markets.daily_trend; "
            "bad = ['app.core.calendar', 'app.market.yahoo', 'app.swing', 'app.paper.service', 'app.risk.engine']; "
            "print([m for m in bad if any(k == m or k.startswith(m + '.') for k in sys.modules)])")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip() == "[]"


def test_sunday_joins_monday_and_a_too_narrow_spread_is_widened(tmp_path):
    p = daily.path("XAUUSD", tmp_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("date,bo,bh,bl,bc,ao,ah,al,ac,v\n"
                 "2010-01-03,100,105,99,104,100,105,99,104,1\n"        # Sunday evening, bid = ask
                 "2010-01-04,104,110,103,108,104.6,110.6,103.6,108.6,9\n")
    d = daily.read("XAUUSD", tmp_path)
    assert [str(x) for x in d.date] == ["2010-01-04"]
    assert d.bo[0] == pytest.approx(99.75) and d.ao[0] == pytest.approx(100.25)       # Sunday's open, widened to $0.50
    assert d.bl[0] == pytest.approx(98.75) and d.bh[0] == 110 and d.v[0] == 10
    assert d.ac[0] - d.bc[0] == pytest.approx(0.6)                              # a real spread wider than the floor is kept


def test_exposure_charges_the_swap_and_the_spread_on_each_change():
    mids = [1000.0 + i for i in range(300)]
    d = days(mids)
    always = dtr.exposure(d, np.ones(len(d)), rates.Rates.flat(0.0), 10)
    flat = dtr.exposure(d, np.zeros(len(d)), rates.Rates.flat(0.0), 10)
    assert always["per_year_pct"] > 0 and always["in_market_pct"] == 100.0 and flat["per_year_pct"] == 0.0
    costly = dtr.exposure(d, np.ones(len(d)), rates.Rates.flat(0.05), 10)
    assert costly["per_year_pct"] < always["per_year_pct"]                     # 7.5 % a year of swap comes off
