"""Research only: does exiting when the monitor says "thesis broken" beat holding to the stop or target? Research days only.

Asked on 1 Dec 2026 after the user closed a New York open-range sell at -0.40R on "thesis broken" instead of waiting for the stop.

THE RULE, fixed before the first run, exactly the monitor's "thesis broken" (`monitor.py`): after entry, at the first CLOSED
5-minute bar whose close is back on the wrong side of the level the trade relies on, while the trade is losing at that close,
get out at the next minute's open (a long sells at the bid, a short buys at the ask, plus $0.10 slippage). Otherwise the trade is
unchanged: same entry, stop, target and flat-by, and if those come first they stand. The levels, as the monitor reads them:
  - ny-open-range: the broken edge of the 08:20-08:50 New York range;
  - asia-breakout: the broken edge of the Asian range;
  - failed-break: yesterday's high (a sell) or low (a buy): broken again means the failure did not hold.
Both versions run on the same trades; the comparison is per trade in R after costs, overall and by year.

Run by hand: python -m app.global_markets.thesis_exit
"""

from __future__ import annotations

from collections import defaultdict

import numpy as np

from app.global_markets import research
from app.global_markets.backtest import Execution, Trade, from_columns, run
from app.global_markets.instruments import resolve
from app.global_markets.strategies.base import Frame
from app.global_markets.strategies.library import make, ny_open_range

SLIPPAGE = 0.10
STRATEGIES = ("ny-open-range", "asia-breakout", "failed-break")


def edges(sid: str, f: Frame) -> tuple[np.ndarray, np.ndarray]:
    """(level a long relies on staying above, level a short relies on staying below), per bar."""
    if sid == "asia-breakout":
        hi, lo = f.ind("asia")
        return hi, lo
    if sid == "ny-open-range":
        hi, lo = ny_open_range(f)
        return hi, lo
    ph, pl, _ = f.ind("pdl")
    return pl, ph                              # a failed-break buy relies on staying above yesterday's low, a sell below its high


def thesis_exit(t: Trade, f: Frame, ex: Execution, long_lvl: np.ndarray, short_lvl: np.ndarray) -> tuple[float, int] | None:
    """(exit price, exit time) if the thesis breaks before the trade's own exit, else None."""
    long = t.side == "buy"
    idx = np.searchsorted(f.t, t.signal_t)
    if idx >= len(f) or f.t[idx] != t.signal_t:
        return None
    lvl = float(long_lvl[idx] if long else short_lvl[idx])
    if np.isnan(lvl):
        return None
    for k in range(idx + 1, len(f)):
        close_t = int(f.t[k]) + f.bar_seconds
        if close_t <= t.entry_t:
            continue
        if close_t >= t.exit_t:
            return None                            # the trade's own exit came first
        c = float(f.c[k])
        broken = (c < lvl) if long else (c > lvl)
        losing = (c < t.entry) if long else (c > t.entry)
        if broken and losing:
            j = int(np.searchsorted(ex.t, close_t))
            if j >= len(ex) or int(ex.t[j]) >= t.exit_t:
                return None
            px = float(ex.bo[j]) - SLIPPAGE if long else float(ex.ao[j]) + SLIPPAGE
            return px, int(ex.t[j])
    return None


def compare(sid: str, columns: dict) -> dict:
    s = make(sid)
    f, ex = from_columns("XAUUSD", s.timeframe, columns)
    trades = run(s, f, ex)
    inst = resolve("XAUUSD")
    long_lvl, short_lvl = edges(sid, f)
    hold, cut, by_year = [], [], defaultdict(lambda: ([], []))
    switched = {"stop": 0, "target": 0, "time": 0, "session-end": 0, "time-stop": 0}
    saved, given_up = [], []
    for t in trades:
        units = inst.units(t.lots)
        risk = t.risk_per_unit * units
        got = thesis_exit(t, f, ex, long_lvl, short_lvl)
        if got is None:
            r_cut = t.r
        else:
            px = got[0]
            net = (px - t.entry) * units if t.side == "buy" else (t.entry - px) * units
            r_cut = net / risk if risk else 0.0
            switched[t.exit_reason] = switched.get(t.exit_reason, 0) + 1
            (saved if t.exit_reason == "stop" else given_up).append(r_cut - t.r)
        hold.append(t.r)
        cut.append(r_cut)
        y = t.session[:4]
        by_year[y][0].append(t.r)
        by_year[y][1].append(r_cut)
    mean = lambda x: round(float(np.mean(x)), 3) if x else None  # noqa: E731
    win = lambda x: round(float(np.mean([v > 0 for v in x])), 3) if x else None  # noqa: E731
    return {"trades": len(trades), "hold_to_stop_or_target": {"avg_r": mean(hold), "win_rate": win(hold)},
            "exit_on_thesis_broken": {"avg_r": mean(cut), "win_rate": win(cut)},
            "thesis_exits": sum(switched.values()),
            "those_trades_would_have_ended": {k: v for k, v in switched.items() if v},
            "avg_r_saved_on_would_be_stops": mean(saved), "avg_r_given_up_on_others": mean(given_up),
            "by_year": {y: {"hold": mean(a), "thesis_exit": mean(b)} for y, (a, b) in sorted(by_year.items())}}


def main() -> None:
    columns = research.research_columns("XAUUSD")
    if columns is None:
        raise SystemExit("no research days stored")
    for sid in STRATEGIES:
        print(sid, compare(sid, columns))


if __name__ == "__main__":
    main()
