"""Research only: do gold's volatility, speculators' positioning or fund flows pick out the better trades of the three intraday
strategies? Research days only; nothing here trades or scans.

Why (review of 30 Nov 2026, point 5): breakouts are said to work better when volatility is expanding; crowded positioning is
said to make moves in the crowd's direction harder; fund flows show where long-term money is going.

THE TEST, fixed on 30 Nov 2026 before the first run. Every result is reported:
  - trades: the three strategies at their fixed settings, backtested on the stored 1-minute research days, cut before
    6 Feb 2025 (the same trades as `macro_filter.py`);
  - four filters, each applied to those trades as they are:
      volatility rising: GVZ (gold volatility index) up over its last 5 published days (both sides);
      volatility high: GVZ above the median of its previous 252 published days (both sides);
      not crowded: no buy when managed money's net position (% of open interest) is at or above the 80th percentile of the
        previous 3 years; no sell at or below the 20th;
      fund flows: a buy only if GLD's tonnes rose over the last 20 published days (a sell only if they fell);
  - no look-ahead: GVZ and GLD values dated D-2 or earlier for a trade on trading day D; a CFTC report only from the day after
    the Friday it is published (`positioning.usable_from`);
  - 3 strategies x 4 filters = 12 results, each next to its unfiltered version.

Run by hand: python -m app.global_markets.positioning_filter
"""

from __future__ import annotations

import numpy as np

from app.global_markets import research
from app.global_markets.data import positioning
from app.global_markets.macro_filter import trades_for
from app.global_markets.report import summary
from app.global_markets.strategies.library import STRATEGIES

FILTERS = ("volatility rising", "volatility high", "not crowded", "fund flows")


class Context:
    def __init__(self, gvz=None, cot=None, gld=None):
        self.gvz = gvz or positioning.read_gvz()
        self.cot = cot or positioning.Cot.read()
        self.gld = gld or positioning.read_gld()
        if self.gvz is None or self.cot is None or self.gld is None:
            raise SystemExit("missing data: run python -m app.global_markets.data.positioning")

    @staticmethod
    def _cut(day: str) -> np.datetime64:
        return np.datetime64(day, "D") - np.timedelta64(1, "D")      # values dated before D-1

    def ok(self, f: str, side: str, day: str) -> bool | None:
        buy = side == "buy"
        cut = self._cut(day)
        if f == "volatility rising":
            c = self.gvz.change(cut, 5)
            return None if c is None else c > 0
        if f == "volatility high":
            i = self.gvz._index(cut)
            if i < 252:
                return None
            return bool(self.gvz.values[i] > np.median(self.gvz.values[i - 252:i]))
        if f == "not crowded":
            c = self.cot.as_of(np.datetime64(day, "D") - np.timedelta64(1, "D"))
            if c is None or c["percentile_3y"] is None:
                return None
            return c["percentile_3y"] < 80 if buy else c["percentile_3y"] > 20
        c = self.gld.change(cut, 20)
        if c is None:
            return None
        return c > 0 if buy else c < 0


def compare(trades, ctx: Context) -> dict:
    keep = ("trades", "expectancy_r", "win_rate", "profit_factor", "net_pnl")
    base = summary(trades)
    out = {"unfiltered": {k: base.get(k) for k in keep}}
    for f in FILTERS:
        kept = [t for t in trades if ctx.ok(f, t.side, t.session)]
        s = summary(kept)
        out[f] = {**{k: s.get(k) for k in keep}, "kept_pct": round(len(kept) / len(trades) * 100) if trades else 0}
    return out


def main() -> None:
    columns = research.research_columns("XAUUSD")
    if columns is None:
        raise SystemExit("no research days stored")
    ctx = Context()
    for sid in STRATEGIES:
        print(sid)
        for k, v in compare(trades_for(sid, columns), ctx).items():
            print(f"   {k:18s} {v}")


if __name__ == "__main__":
    main()
