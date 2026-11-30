"""Research only: do the forces that move gold (US real yields, the dollar, gold's own 12-month trend) pick out the better trades
of the three intraday strategies? Research days only; nothing here trades or scans.

Why (review of 30 Nov 2026): gold tends to rise when US real yields and the dollar fall, and vice versa. The three strategies
trade both ways blind to that. A filter that only takes trades with the macro wind might lift them above costs.

THE TEST, fixed on 30 Nov 2026 before the first run. Every result is reported:
  - trades: the three strategies at their fixed settings (`strategies/library.py`), backtested on the stored 1-minute research
    days (`research.research_columns`, cut before 6 Feb 2025), exactly as the Backtests page does;
  - four filters, each applied to those trades as they are (no other change):
      real yields: a buy only if the 10-year real yield fell over its last 20 published days (a sell only if it rose);
      dollar: the same with the Fed's broad dollar index;
      both: real yields and the dollar agree;
      gold trend: a buy only if gold's close is above its close 252 trading days earlier (a sell only if below);
  - no look-ahead: a trade on trading day D uses values dated D-2 or earlier (FRED publishes a day after the date it shows);
  - 3 strategies x 4 filters = 12 results, each next to its unfiltered version.
Read the result as a small sample: research days for intraday bars only run from mid 2021 to early 2025.

Run by hand: python -m app.global_markets.macro_filter
"""

from __future__ import annotations

import numpy as np

from app.global_markets import research
from app.global_markets.backtest import Trade, from_columns, run
from app.global_markets.data.daily import research_days
from app.global_markets.data.fred import Series
from app.global_markets.report import summary
from app.global_markets.strategies.library import STRATEGIES, make

LOOKBACK = 20
TREND_DAYS = 252
FILTERS = ("real yields", "dollar", "both", "gold trend")


class Wind:
    """Which way the macro wind blew for gold on a trading day, from data published before it."""

    def __init__(self):
        self.real = Series.read("DFII10")
        self.dollar = Series.read("DTWEXBGS")
        self.gold = research_days()
        if self.real is None or self.dollar is None or self.gold is None:
            raise SystemExit("missing data: run python -m app.global_markets.data.fred and python -m app.global_markets.data.daily")

    def _cut(self, day: str) -> np.datetime64:
        return np.datetime64(day, "D") - np.timedelta64(1, "D")      # values dated before D-1, i.e. D-2 or earlier

    def ok(self, f: str, side: str, day: str) -> bool | None:
        """True if the filter lets a trade on `side` through on `day`; None if there is no data to judge."""
        cut = self._cut(day)
        buy = side == "buy"
        if f in ("real yields", "dollar", "both"):
            r, u = self.real.change(cut, LOOKBACK), self.dollar.change(cut, LOOKBACK)
            if r is None or u is None:
                return None
            real_ok = r <= 0 if buy else r >= 0
            usd_ok = u <= 0 if buy else u >= 0
            return {"real yields": real_ok, "dollar": usd_ok, "both": real_ok and usd_ok}[f]
        c = self.gold.mid_c
        i = int(np.searchsorted(self.gold.date, cut, side="left")) - 1
        if i - TREND_DAYS < 0:
            return None
        up = c[i] > c[i - TREND_DAYS]
        return up if buy else not up


def trades_for(strategy_id: str, columns: dict) -> list[Trade]:
    s = make(strategy_id)
    f, ex = from_columns("XAUUSD", s.timeframe, columns)
    return run(s, f, ex)


def compare(trades: list[Trade], wind: Wind) -> dict:
    keep = ("trades", "expectancy_r", "win_rate", "profit_factor", "net_pnl")
    base = summary(trades)
    out = {"unfiltered": {k: base.get(k) for k in keep}}
    for f in FILTERS:
        kept = [t for t in trades if wind.ok(f, t.side, t.session)]
        s = summary(kept)
        out[f] = {k: s.get(k) for k in keep}
        out[f]["kept_pct"] = round(len(kept) / len(trades) * 100) if trades else 0
    return out


def main() -> None:
    columns = research.research_columns("XAUUSD")
    if columns is None:
        raise SystemExit("no research days stored")
    wind = Wind()
    for sid in STRATEGIES:
        result = compare(trades_for(sid, columns), wind)
        print(sid)
        for k, v in result.items():
            print(f"   {k:12s} {v}")


if __name__ == "__main__":
    main()
