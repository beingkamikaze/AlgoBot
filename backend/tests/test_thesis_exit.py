"""The thesis-exit study: it only ever ends a trade earlier, from closed bars, and reports both versions on the same trades."""

from __future__ import annotations

from app.global_markets import thesis_exit as te
from app.global_markets.backtest import from_columns, run
from app.global_markets.strategies.library import make

from .test_global_strategies import walk_columns


def test_both_versions_cover_the_same_trades_and_the_exit_is_never_later():
    columns = walk_columns(days=30)
    out = te.compare("ny-open-range", columns)
    assert out["trades"] > 0 and out["thesis_exits"] <= out["trades"]
    s = make("ny-open-range")
    f, ex = from_columns("XAUUSD", s.timeframe, columns)
    lo_hi = te.edges("ny-open-range", f)
    for t in run(s, f, ex):
        got = te.thesis_exit(t, f, ex, *lo_hi)
        if got is not None:
            assert t.entry_t < got[1] < t.exit_t                       # strictly between its entry and its own exit
