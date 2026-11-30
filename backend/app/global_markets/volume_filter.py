"""Research only: do the three intraday strategies do better when their signal bar has high volume? Research days only.

Why (review of 30 Nov 2026, point 6): "trust breakouts on high volume" is common advice. Spot gold has no central volume; the
stored Dukascopy bars carry tick volume (how many times the price changed), which is the usual stand-in.

THE TEST, fixed on 30 Nov 2026 before the first run:
  - relative volume (RVOL) of a trade's 5-minute signal bar = its tick volume over the average of the same 5-minute slot of the
    day on the previous 20 trading days (at least 10 of them with data), so the time of day does not decide it;
  - the three strategies' research trades (as in `macro_filter.py`), split into RVOL >= 1.5 (high volume) and RVOL < 1.0 (quiet),
    each next to all trades.
There is no live spot volume to act on (GoldAPI and Twelve Data send none; COMEX futures volume from Yahoo is ~10 minutes late),
so a filter would only be worth a paid feed if this showed a clear gain.

Run by hand: python -m app.global_markets.volume_filter
"""

from __future__ import annotations

import numpy as np

from app.global_markets import research
from app.global_markets.macro_filter import trades_for
from app.global_markets.report import summary
from app.global_markets.strategies.base import day_labels
from app.global_markets.strategies.library import STRATEGIES

LOOKBACK_DAYS = 20
MIN_DAYS = 10


def relative_volume(t: np.ndarray, v: np.ndarray) -> dict[int, float]:
    """{5-minute bar start: RVOL} from 1-minute times and tick volumes."""
    start5 = t - t % 300
    keys, inv = np.unique(start5, return_inverse=True)
    vol5 = np.bincount(inv, weights=v)
    days = day_labels(keys)
    order = {d: i for i, d in enumerate(dict.fromkeys(days.tolist()))}
    di = np.array([order[d] for d in days])
    slot = (keys % 86400) // 300
    table = {(int(d), int(s)): float(x) for d, s, x in zip(di, slot, vol5)}
    out = {}
    for k, d, s, x in zip(keys, di, slot, vol5):
        past = [table[(int(d) - j, int(s))] for j in range(1, LOOKBACK_DAYS + 1) if table.get((int(d) - j, int(s)))]
        if len(past) >= MIN_DAYS:
            out[int(k)] = float(x) / float(np.mean(past))
    return out


def compare(trades, rvol: dict[int, float]) -> dict:
    keep = ("trades", "expectancy_r", "win_rate", "profit_factor", "net_pnl")
    known = [(x, rvol[int(x.signal_t)]) for x in trades if int(x.signal_t) in rvol]
    out = {}
    for name, sel in (("all", lambda r: True), ("high volume (RVOL >= 1.5)", lambda r: r >= 1.5), ("quiet (RVOL < 1.0)", lambda r: r < 1.0)):
        s = summary([x for x, r in known if sel(r)])
        out[name] = {k: s.get(k) for k in keep}
    return out


def main() -> None:
    c = research.research_columns("XAUUSD")
    if c is None:
        raise SystemExit("no research days stored")
    rvol = relative_volume(c["t"], c["v"])
    for sid in STRATEGIES:
        print(sid)
        for k, v in compare(trades_for(sid, c), rvol).items():
            print(f"   {k:28s} {v}")


if __name__ == "__main__":
    main()
