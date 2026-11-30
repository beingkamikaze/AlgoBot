"""The opening-drive study: pessimistic fills on made-up minutes, research days only, and no NSE code."""

from __future__ import annotations

import datetime as dt
import inspect
import subprocess
import sys

import numpy as np

from app.global_markets import asia_open as ao
from app.global_markets.clock import session_bounds

SPREAD = 0.4


def columns(paths: list[list[float]]) -> tuple[dict, list[ao.Session]]:
    """One session per path of 1-minute mid closes; each minute's high/low is its open and close +/- $0.10."""
    t, mids, sess = [], [], []
    day = dt.date(2024, 3, 4)                       # a Monday
    for path in paths:
        while session_bounds(day) is None:
            day += dt.timedelta(days=1)
        start = int(session_bounds(day)[0].timestamp())
        a = len(t)
        t += [start + 60 * i for i in range(len(path))]
        mids += path
        exit_t = int(dt.datetime.combine(day, ao.EXIT_NY, ao.NEW_YORK).timestamp())
        sess.append(ao.Session(day.isoformat(), day.weekday() == 0, a, len(t), start, exit_t))
        day += dt.timedelta(days=1)
    m = np.array(mids, dtype=float)
    prev = np.concatenate([[m[0]], m[:-1]])
    for x in sess:
        prev[x.a] = m[x.a]                          # each session opens at its own first price
    hi, lo = np.maximum(prev, m) + 0.1, np.minimum(prev, m) - 0.1
    h = SPREAD / 2
    c = {"t": np.array(t, dtype=np.int64), "bo": prev - h, "bh": hi - h, "bl": lo - h, "bc": m - h,
         "ao": prev + h, "ah": hi + h, "al": lo + h, "ac": m + h}
    return c, sess


def quiet(n=600):
    return [2000.0 + 0.5 * np.sin(i) for i in range(n)]       # a drive of about $0.5 a session


def test_a_big_drive_that_keeps_going_hits_the_2r_target_and_one_that_reverses_is_stopped():
    rally = [2000.0 + 0.2 * i for i in range(31)] + [2006.0 + 0.1 * i for i in range(569)]   # +$6 in 30 minutes, then more
    fade = [2000.0 + 0.2 * i for i in range(31)] + [2006.0 - 0.2 * i for i in range(569)]
    c, sess = columns([quiet()] * 20 + [rally, fade])
    tr = ao.run(c, ao.Setting(30, 2.0, False, "momentum"), sess)
    assert [x["side"] for x in tr] == ["buy", "buy"]
    win, loss = tr
    assert win["reason"] == "target" and win["entry"] == round(2005.8 + SPREAD / 2 + ao.SLIPPAGE, 2)   # next minute's ask + slippage
    assert loss["reason"] == "stop" and loss["exit"] < loss["stop"] and loss["r"] < -1                # the bid, minus slippage


def test_the_fade_sells_a_rally_and_aims_for_the_open():
    fade = [2000.0 + 0.2 * i for i in range(31)] + [2006.0 - 0.2 * i for i in range(569)]
    c, sess = columns([quiet()] * 20 + [fade])
    (x,) = ao.run(c, ao.Setting(30, 2.0, False, "fade"), sess)
    assert x["side"] == "sell" and x["target"] == 2000.0 and x["reason"] == "target" and x["r"] > 0


def test_mondays_only_skips_other_days_and_small_drives_are_ignored():
    rally = [2000.0 + i for i in range(31)] + [2030.0] * 569
    c, sess = columns([quiet()] * 20 + [rally])
    only_mondays = ao.run(c, ao.Setting(30, 2.0, True, "momentum"), sess)
    assert all(x["monday"] for x in only_mondays)
    c, sess = columns([quiet()] * 21)
    assert ao.run(c, ao.Setting(30, 2.0, False, "momentum"), sess) == []


def test_it_reads_research_days_only_and_loads_no_nse_code():
    assert "research.research_columns" in inspect.getsource(ao.main)
    code = ("import sys; import app.global_markets.asia_open; "
            "bad = ['app.core.calendar', 'app.market.yahoo', 'app.backtest.engine', 'app.paper.service', 'app.risk.engine']; "
            "print([m for m in bad if m in sys.modules])")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip() == "[]"
