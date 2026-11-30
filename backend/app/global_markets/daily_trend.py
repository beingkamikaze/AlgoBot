"""Research only: does gold trend on DAILY bars well enough to pay for spreads, slippage and overnight swaps? Research days only.

Why (review of 30 Nov 2026): intraday, costs take 10-20 % of a typical stop; on daily bars about 2 %. Trend-following on daily
bars is the best-documented behaviour of gold and other commodities (published "time-series momentum" and channel-breakout
rules). This tests the classic, published versions as they are; nothing here trades or scans.

Data: Dukascopy daily bid and ask from 2004 (`data/daily.py`), cut before the held-back line (6 Feb 2025) before anything is
computed. Indicators use closed days only; a signal on day t's close enters at day t+1's open.

THE GRID, fixed on 30 Nov 2026 before the first run. Every setting is reported, good or bad:
  - donchian 20/10 and 55/20: a close above the N-day high goes long (below the N-day low, short); out on a close beyond the
    M-day low (high); a stop 2 x ATR(20) from the entry, checked on each day's range (the Turtles' rules);
  - ma200: long while the close is above the 200-day average (short below); ma50/200: long while the 50-day average is above the
    200-day; out when that flips; no stop;
  - tsmom 12m and 3m: on the first trading day of each month, long if the last 252 (63) days' return is positive, short if
    negative; held to the next month's check; no stop;
  - each as long only and as long and short: 12 settings.
Costs and sizing:
  - entries and exits at the real bid or ask (open of the day), plus $0.10 slippage; a stop fills at the stop or a worse open;
  - swap every calendar night held (`data/rates.py`: the Fed Funds rate plus 2.5 % for a long, 2.5 % minus it for a short,
    never a credit);
  - each trade risks $100 (1 % of $10,000) at 2 x ATR(20) for the Donchian, 3 x ATR(20) for the others (they have no stop: this
    only sets the size), in whole ounces (0.01 lot), at least 1, and never more than $10,000 of gold (no leverage);
  - R is a trade's net result over that money at risk.
Judged against holding $10,000 of gold over the same days.

Run by hand: python -m app.global_markets.daily_trend
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

import numpy as np

from app.global_markets.data.daily import Daily, research_days
from app.global_markets.data.rates import Rates, swap_cost

SLIPPAGE = 0.10
RISK = 100.0
CAPITAL = 10_000.0
ATR_N = 20


@dataclass(frozen=True)
class Setting:
    family: str                 # "donchian", "ma", "tsmom"
    a: int                      # donchian entry days / fast average (1 = the close itself) / momentum lookback
    b: int                      # donchian exit days / slow average / unused
    shorts: bool

    @property
    def name(self) -> str:
        side = "long+short" if self.shorts else "long only"
        if self.family == "donchian":
            return f"donchian {self.a}/{self.b} {side}"
        if self.family == "ma":
            return f"{'ma200' if self.a == 1 else f'ma{self.a}/{self.b}'} {side}"
        return f"tsmom {self.a // 21}m {side}"


GRID = [Setting(f, a, b, sh) for (f, a, b), sh in itertools.product(
    (("donchian", 20, 10), ("donchian", 55, 20), ("ma", 1, 200), ("ma", 50, 200), ("tsmom", 252, 0), ("tsmom", 63, 0)),
    (False, True))]


def _sma(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if n <= 1:
        return x.astype(float).copy()
    c = np.cumsum(np.insert(x, 0, 0.0))
    out[n - 1:] = (c[n:] - c[:-n]) / n
    return out


def _atr(h: np.ndarray, lo: np.ndarray, c: np.ndarray, n: int) -> np.ndarray:
    prev = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum(h - lo, np.maximum(abs(h - prev), abs(lo - prev)))
    out = np.full(len(c), np.nan)
    if len(c) > n:
        out[n] = tr[1:n + 1].mean()
        for i in range(n + 1, len(c)):
            out[i] = (out[i - 1] * (n - 1) + tr[i]) / n         # Wilder's smoothing
    return out


def _rolling(x: np.ndarray, n: int, fn) -> np.ndarray:
    """fn over the n days BEFORE each day (today excluded)."""
    out = np.full(len(x), np.nan)
    for i in range(n, len(x)):
        out[i] = fn(x[i - n:i])
    return out


def wanted(d: Daily, s: Setting) -> np.ndarray:
    """The position each setting wants after day i's close: +1, -1 or 0 (Donchian handled in `run`)."""
    c = d.mid_c
    want = np.zeros(len(d))
    if s.family == "ma":
        fast, slow = _sma(c, s.a), _sma(c, s.b)
        ok = ~np.isnan(slow) & ~np.isnan(fast)
        want[ok] = np.where(fast[ok] > slow[ok], 1, -1)
    elif s.family == "tsmom":
        months = d.date.astype("datetime64[M]")
        first = np.concatenate([[False], months[1:] != months[:-1]])
        hold = 0.0
        for i in range(len(d)):
            if first[i] and i >= s.a:
                hold = 1.0 if c[i] > c[i - s.a] else -1.0
            want[i] = hold
    if not s.shorts:
        want = np.maximum(want, 0)
    return want


def run(d: Daily, s: Setting, rates: Rates) -> list[dict]:
    c, h, lo = d.mid_c, d.mid_h, d.mid_l
    atr = _atr(h, lo, c, ATR_N)
    if s.family == "donchian":
        hi_in, lo_in = _rolling(h, s.a, np.max), _rolling(lo, s.a, np.min)
        hi_out, lo_out = _rolling(h, s.b, np.max), _rolling(lo, s.b, np.min)
    else:
        target = wanted(d, s)
    trades: list[dict] = []
    pos = None                                  # {"dir", "units", "entry", "entry_i", "stop", "risk"}
    pending = 0                                 # the position decided at yesterday's close, to act on today's open
    for i in range(1, len(d)):
        # 1. act on yesterday's decision at today's open
        if pos is not None and pending != pos["dir"]:
            trades.append(_close(d, pos, i, d.bo[i] - SLIPPAGE if pos["dir"] > 0 else d.ao[i] + SLIPPAGE, "signal", rates))
            pos = None
        if pos is None and pending != 0 and not math.isnan(atr[i - 1]):
            long = pending > 0
            entry = d.ao[i] + SLIPPAGE if long else d.bo[i] - SLIPPAGE
            dist = (2.0 if s.family == "donchian" else 3.0) * atr[i - 1]
            units = max(1, math.floor(RISK / dist))
            units = min(units, math.floor(CAPITAL / entry))
            if units >= 1:
                pos = {"dir": pending, "units": units, "entry": entry, "entry_i": i, "risk": dist * units,
                       "stop": (entry - dist if long else entry + dist) if s.family == "donchian" else None}
        # 2. a Donchian stop inside today's range
        if pos is not None and pos["stop"] is not None:
            long = pos["dir"] > 0
            if long and d.bl[i] <= pos["stop"]:
                fill = min(pos["stop"], d.bo[i]) - SLIPPAGE
                trades.append(_close(d, pos, i, fill, "stop", rates))
                pos = None
            elif not long and d.ah[i] >= pos["stop"]:
                fill = max(pos["stop"], d.ao[i]) + SLIPPAGE
                trades.append(_close(d, pos, i, fill, "stop", rates))
                pos = None
        # 3. decide at today's close
        if s.family == "donchian":
            cur = pos["dir"] if pos else 0
            if np.isnan(hi_in[i]):
                pending = 0
            elif cur > 0:
                pending = 0 if c[i] < lo_out[i] else 1
            elif cur < 0:
                pending = 0 if c[i] > hi_out[i] else -1
            else:
                pending = 1 if c[i] > hi_in[i] else (-1 if s.shorts and c[i] < lo_in[i] else 0)
        else:
            pending = int(target[i])
    if pos is not None:                         # still open on the last research day: closed there, at its close
        last = len(d) - 1
        trades.append(_close(d, pos, last, d.bc[last] - SLIPPAGE if pos["dir"] > 0 else d.ac[last] + SLIPPAGE, "end of data", rates))
    return trades


def _close(d: Daily, pos: dict, i: int, price: float, reason: str, rates: Rates) -> dict:
    long = pos["dir"] > 0
    gross = (price - pos["entry"]) * pos["units"] * (1 if long else -1)
    swap = swap_cost(long, pos["entry"] * pos["units"], d.date[pos["entry_i"]], d.date[i], rates)
    net = gross - swap
    return {"side": "buy" if long else "sell", "entry_day": str(d.date[pos["entry_i"]]), "exit_day": str(d.date[i]),
            "days": int((d.date[i] - d.date[pos["entry_i"]]).astype(int)), "units": pos["units"], "entry": round(pos["entry"], 2),
            "exit": round(price, 2), "reason": reason, "gross": round(gross, 2), "swap": round(swap, 2), "net": round(net, 2),
            "r": round(net / pos["risk"], 3)}


def summary(trades: list[dict], d: Daily) -> dict:
    if not trades:
        return {"trades": 0}
    net = np.array([t["net"] for t in trades])
    r = np.array([t["r"] for t in trades])
    years = (d.date[-1] - d.date[0]).astype(int) / 365.25
    wins, losses = r[r > 0], r[r <= 0]
    eq = np.cumsum(net)
    halves = {}
    mid = d.date[len(d) // 2]
    for name, sel in (("first half", [t for t in trades if np.datetime64(t["entry_day"]) < mid]),
                      ("second half", [t for t in trades if np.datetime64(t["entry_day"]) >= mid])):
        halves[name] = round(float(np.mean([t["r"] for t in sel])), 3) if sel else None
    return {"trades": len(trades), "expectancy_r": round(float(r.mean()), 3), "win_rate": round(float((r > 0).mean()), 3),
            "avg_win_r": round(float(wins.mean()), 2) if len(wins) else None,
            "avg_loss_r": round(float(losses.mean()), 2) if len(losses) else None,
            "profit_factor": round(float(net[net > 0].sum() / -net[net < 0].sum()), 2) if (net < 0).any() else None,
            "net": round(float(net.sum()), 2), "per_year_pct": round(float(net.sum()) / years / CAPITAL * 100, 2),
            "swap_paid": round(float(sum(t["swap"] for t in trades)), 2),
            "max_drawdown": round(float((np.maximum.accumulate(eq) - eq).max()), 2),
            "days_in_market_pct": round(sum(t["days"] for t in trades) / ((d.date[-1] - d.date[0]).astype(int)) * 100, 1),
            "by_half_r": halves}


def buy_and_hold(d: Daily, rates: Rates) -> dict:
    """$10,000 of gold bought on the first day and held, paying the same long swap: what a trend rule must beat."""
    units = math.floor(CAPITAL / d.ao[0])
    gross = (d.bc[-1] - d.ao[0]) * units
    swap = swap_cost(True, d.ao[0] * units, d.date[0], d.date[-1], rates)
    years = (d.date[-1] - d.date[0]).astype(int) / 365.25
    path = (d.bc - d.ao[0]) * units
    return {"units": units, "gross": round(gross, 2), "swap": round(swap, 2), "net": round(gross - swap, 2),
            "per_year_pct": round((gross - swap) / years / CAPITAL * 100, 2),
            "max_drawdown_before_swap": round(float((np.maximum.accumulate(path) - path).max()), 2)}


def positions(trades: list[dict], d: Daily) -> np.ndarray:
    """+1 / -1 / 0 held through each day's close, from the trades (a trade's exit day is flat at the close)."""
    pos = np.zeros(len(d))
    idx = {str(x): i for i, x in enumerate(d.date)}
    for t in trades:
        a, b = idx[t["entry_day"]], idx[t["exit_day"]]
        pos[a:b] = 1 if t["side"] == "buy" else -1
    return pos


def exposure(d: Daily, pos: np.ndarray, rates: Rates, start: int) -> dict:
    """The same rule with a constant $10,000 of gold whenever it is in (rebalanced daily, the usual way trend rules are compared):
    daily returns after half the spread plus slippage on each change of position and the swap for each night held.
    Return a year, risk-adjusted return (Sharpe, no risk-free rate taken off) and the worst fall from a high."""
    c = d.mid_c
    ret = np.zeros(len(d))
    for i in range(max(start, 1), len(d)):
        held = pos[i - 1]
        ret[i] = held * (c[i] / c[i - 1] - 1)
        if held:
            nights = int((d.date[i] - d.date[i - 1]).astype(int))
            yearly = (rates.on(d.date[i - 1]) + 0.025) if held > 0 else max(0.0, 0.025 - rates.on(d.date[i - 1]))
            ret[i] -= yearly / 360 * nights
        change = abs(pos[i] - pos[i - 1])
        if change:
            ret[i] -= change * ((d.ac[i] - d.bc[i]) / 2 + SLIPPAGE) / c[i]
    r = ret[start:]
    years = len(r) / 252
    eq = np.cumprod(1 + r)
    dd = float((1 - eq / np.maximum.accumulate(eq)).max())
    return {"per_year_pct": round(float((eq[-1] ** (1 / years) - 1) * 100), 2),
            "sharpe": round(float(r.mean() / r.std() * np.sqrt(252)), 2) if r.std() else None,
            "worst_fall_pct": round(dd * 100, 1), "in_market_pct": round(float((pos[start:] != 0).mean() * 100), 1)}


def main() -> None:
    d = research_days()
    if d is None:
        raise SystemExit("no daily data: run python -m app.global_markets.data.daily")
    rates = Rates.read()
    print(f"{len(d)} research days, {d.date[0]} to {d.date[-1]} (held back from 2025-02-06)")
    start = 252                                 # the longest look-back: every rule can act from here, so all are compared alike
    print("buy and hold:", buy_and_hold(d, rates))
    print(f"always long $10,000 (from {d.date[start]}):", exposure(d, np.ones(len(d)), rates, start))
    for s in GRID:
        tr = run(d, s, rates)
        print(f"{s.name:24s}", summary(tr, d))
        print(f"{'':24s} $10,000 when in:", exposure(d, positions(tr, d), rates, start))


if __name__ == "__main__":
    main()
