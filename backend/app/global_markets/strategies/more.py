"""Six more XAUUSD strategies, written on 30 Nov 2026 with every setting fixed BEFORE any of them ran on any price data (the
review that day: give gold a strategy library like NSE's, and test the two ideas from the user's ChatGPT plan). Each is judged
the same way as the first three: research days only, real bid and ask, costs, the fixed confidence rule. Every result is kept.

Higher-timeframe values come from `Frame.ind("htf", tf, what, n)`: only higher-timeframe bars that had CLOSED by the signal bar's
close, so a forming hour is never read.
"""

from __future__ import annotations

import numpy as np

from app.domain.signal import Condition
from app.global_markets.strategies.base import Candidate, Frame, Strategy


def _m(x: float) -> str:
    return f"{x:,.2f}"


def _nan(*xs) -> bool:
    return any(x is None or np.isnan(x) for x in xs)


class EmaPullback(Strategy):
    """The user's ChatGPT plan, primary strategy (VWAP left out: spot gold has no live volume)."""
    id = "ema-pullback"
    version = "1"
    name = "EMA trend pullback (1h/15m/5m)"
    description = ("Trades with the 1-hour trend (price above its 200 EMA) when the 15-minute EMA 20 is above EMA 50 and making "
                   "higher highs and lows: after a 5-minute pullback to EMA 20, enters on a rising bar that closes above the "
                   "previous bar's high. Mirror image for sells.")
    timeframe = "5m"
    defaults = {"h1_ema": 200, "m15_fast": 20, "m15_slow": 50, "m5_ema": 20, "pullback_bars": 3, "swing_bars": 6,
                "stop_buffer_atr": 0.2, "min_stop_atr": 0.8, "atr_n": 14, "target_r": 1.5}
    param_help = {"h1_ema": "1-hour trend EMA", "m15_fast": "15-minute fast EMA", "m15_slow": "15-minute slow EMA",
                  "m5_ema": "5-minute pullback EMA", "pullback_bars": "the pullback must touch the EMA within this many bars",
                  "swing_bars": "the stop goes beyond the lowest low (highest high) of this many bars",
                  "stop_buffer_atr": "extra stop distance in ATRs", "min_stop_atr": "the stop is at least this many ATRs away",
                  "atr_n": "ATR length", "target_r": "target in R"}

    def check(self, f: Frame, i: int) -> Candidate | None:
        p = self.params
        if i < max(p["swing_bars"], p["pullback_bars"]) + 1:
            return None
        h1c, h1e = f.ind("htf", "1h", "close")[i], f.ind("htf", "1h", "ema", p["h1_ema"])[i]
        f15, s15 = f.ind("htf", "15m", "ema", p["m15_fast"])[i], f.ind("htf", "15m", "ema", p["m15_slow"])[i]
        e5, a = f.ind("ema", p["m5_ema"]), f.ind("atr", p["atr_n"])
        if _nan(h1c, h1e, f15, s15, e5[i], a[i]):
            return None
        hh, hl, lh, ll = self._structure(f, i)
        k = slice(i - p["pullback_bars"], i)
        up = (h1c > h1e and f15 > s15 and hh and hl and np.any(f.l[k] <= e5[k]) and f.c[i] > f.o[i] and f.c[i] > f.h[i - 1])
        dn = (h1c < h1e and f15 < s15 and lh and ll and np.any(f.h[k] >= e5[k]) and f.c[i] < f.o[i] and f.c[i] < f.l[i - 1])
        if not (up or dn):
            return None
        side = "buy" if up else "sell"
        sw = slice(i - p["swing_bars"] + 1, i + 1)
        extreme = float(f.l[sw].min()) if up else float(f.h[sw].max())
        stop = extreme - p["stop_buffer_atr"] * a[i] if up else extreme + p["stop_buffer_atr"] * a[i]
        if abs(f.c[i] - stop) < p["min_stop_atr"] * a[i]:
            stop = f.c[i] - p["min_stop_atr"] * a[i] if up else f.c[i] + p["min_stop_atr"] * a[i]
        word = "above" if up else "below"
        return Candidate(
            side=side, signal_index=i, stop=round(float(stop), 2), target_r=p["target_r"],
            rule=f"{'Rising' if up else 'Falling'} 5-minute bar closed {word} the previous bar's {'high' if up else 'low'} after a "
                 f"pullback to EMA {p['m5_ema']}, with the 1-hour and 15-minute trend {'up' if up else 'down'}.",
            conditions=[Condition(name="1-hour trend", met=True, detail=f"close {_m(h1c)} {word} EMA {p['h1_ema']} {_m(h1e)}"),
                        Condition(name="15-minute trend", met=True, detail=f"EMA {p['m15_fast']} {_m(f15)} {word} EMA {p['m15_slow']} {_m(s15)}"),
                        Condition(name="15-minute structure", met=True, detail="higher highs and lows" if up else "lower highs and lows"),
                        Condition(name="Pullback and turn", met=True, detail=f"touched EMA {p['m5_ema']}, closed {_m(f.c[i])}")],
            invalidation=f"Price goes back beyond the pullback's {'low' if up else 'high'} of {_m(extreme)}.",
            stop_reason=f"beyond the last {p['swing_bars']} bars' {'low' if up else 'high'} plus {p['stop_buffer_atr']:g} ATR "
                        f"(at least {p['min_stop_atr']:g} ATR)",
            features={"atr": round(float(a[i]), 2)})

    @staticmethod
    def _structure(f: Frame, i: int) -> tuple[bool, bool, bool, bool]:
        """15-minute higher highs/lows: the last 4 CLOSED 15-minute bars against the 4 before them."""
        hi, lo = f.ind("htf", "15m", "high"), f.ind("htf", "15m", "low")
        # one value per closed 15-minute bar: take the distinct values in order up to bar i
        seen_h, seen_l, last = [], [], None
        j = i
        while j >= 0 and len(seen_h) < 8:
            key = (hi[j], lo[j])
            if not _nan(hi[j], lo[j]) and key != last:
                seen_h.append(hi[j])
                seen_l.append(lo[j])
                last = key
            j -= 1
        if len(seen_h) < 8:
            return False, False, False, False
        rh, ph = max(seen_h[:4]), max(seen_h[4:8])
        rl, pl = min(seen_l[:4]), min(seen_l[4:8])
        return rh > ph, rl > pl, rh < ph, rl < pl


class SweepTrend(Strategy):
    """The user's ChatGPT plan, second strategy: a liquidity sweep in the direction of the 4-hour trend."""
    id = "sweep-trend"
    version = "1"
    name = "Liquidity sweep with the 4-hour trend"
    description = ("In a 4-hour uptrend (price above its 50 and 200 EMA) while the 1-hour price has pulled back near its 50 EMA, a "
                   "15-minute bar sweeps below the lowest low of the previous 20 bars and closes back above it and above the "
                   "previous bar's high: buy. Mirror image for sells.")
    timeframe = "15m"
    defaults = {"h4_fast": 50, "h4_slow": 200, "h1_ema": 50, "h1_atr_n": 14, "near_h1_atr": 1.0, "lookback": 20,
                "stop_buffer_atr": 0.25, "atr_n": 14, "target_r": 2.0}
    param_help = {"h4_fast": "4-hour fast EMA", "h4_slow": "4-hour slow EMA", "h1_ema": "1-hour pullback EMA",
                  "h1_atr_n": "1-hour ATR length", "near_h1_atr": "the 1-hour close is within this many 1-hour ATRs of its EMA",
                  "lookback": "the swept level is the lowest low (highest high) of this many bars before",
                  "stop_buffer_atr": "stop this many ATRs beyond the sweep", "atr_n": "ATR length", "target_r": "target in R"}

    def check(self, f: Frame, i: int) -> Candidate | None:
        p = self.params
        if i < p["lookback"] + 2:
            return None
        h4c = f.ind("htf", "4h", "close")[i]
        e4f, e4s = f.ind("htf", "4h", "ema", p["h4_fast"])[i], f.ind("htf", "4h", "ema", p["h4_slow"])[i]
        h1c, h1e, h1a = (f.ind("htf", "1h", "close")[i], f.ind("htf", "1h", "ema", p["h1_ema"])[i],
                         f.ind("htf", "1h", "atr", p["h1_atr_n"])[i])
        a = f.ind("atr", p["atr_n"])[i]
        if _nan(h4c, e4f, e4s, h1c, h1e, h1a, a):
            return None
        near = abs(h1c - h1e) <= p["near_h1_atr"] * h1a
        prior = slice(i - p["lookback"] - 1, i - 1)
        low_lvl, high_lvl = float(f.l[prior].min()), float(f.h[prior].max())
        swept_low = min(f.l[i - 1], f.l[i]) < low_lvl
        swept_high = max(f.h[i - 1], f.h[i]) > high_lvl
        up = h4c > e4f and h4c > e4s and near and swept_low and f.c[i] > low_lvl and f.c[i] > f.h[i - 1] and f.c[i] > f.o[i]
        dn = h4c < e4f and h4c < e4s and near and swept_high and f.c[i] < high_lvl and f.c[i] < f.l[i - 1] and f.c[i] < f.o[i]
        if not (up or dn):
            return None
        extreme = float(min(f.l[i - 1], f.l[i])) if up else float(max(f.h[i - 1], f.h[i]))
        stop = extreme - p["stop_buffer_atr"] * a if up else extreme + p["stop_buffer_atr"] * a
        lvl = low_lvl if up else high_lvl
        return Candidate(
            side="buy" if up else "sell", signal_index=i, stop=round(float(stop), 2), target_r=p["target_r"],
            rule=f"Swept the {p['lookback']}-bar {'low' if up else 'high'} of {_m(lvl)} and closed back {'above' if up else 'below'} it "
                 f"at {_m(f.c[i])}, in a 4-hour {'up' if up else 'down'}trend with the 1-hour price near its EMA {p['h1_ema']}.",
            conditions=[Condition(name="4-hour trend", met=True, detail=f"close {_m(h4c)} vs EMA {p['h4_fast']} {_m(e4f)} and {p['h4_slow']} {_m(e4s)}"),
                        Condition(name="1-hour pullback", met=True, detail=f"close {_m(h1c)} within {p['near_h1_atr']:g} ATR of EMA {_m(h1e)}"),
                        Condition(name="Sweep and reclaim", met=True, detail=f"beyond {_m(lvl)}, then a close back {'above' if up else 'below'} it")],
            invalidation=f"Price goes back beyond the sweep's {'low' if up else 'high'} of {_m(extreme)}.",
            stop_reason=f"{p['stop_buffer_atr']:g} ATR beyond the sweep's extreme",
            features={"atr": round(float(a), 2)})


class SupertrendGold(Strategy):
    """NSE's Supertrend flip, ported as it is."""
    id = "supertrend"
    version = "1"
    name = "Supertrend flip with trend filter"
    description = "Enters when Supertrend (ATR 10 x 3) flips, only in the direction of the 50-bar EMA; stop at the Supertrend line."
    timeframe = "15m"
    defaults = {"n": 10, "mult": 3.0, "trend_ema": 50, "target_r": 2.0}
    param_help = {"n": "ATR length", "mult": "ATR multiple", "trend_ema": "only trade in this EMA's direction", "target_r": "target in R"}

    def check(self, f: Frame, i: int) -> Candidate | None:
        p = self.params
        if i < 1:
            return None
        line, d = f.ind("supertrend", p["n"], p["mult"])
        ema = f.ind("ema", p["trend_ema"])
        if _nan(d[i], d[i - 1], ema[i], line[i]) or d[i] == d[i - 1]:
            return None
        up, dn = d[i] > 0 and f.c[i] > ema[i], d[i] < 0 and f.c[i] < ema[i]
        if not (up or dn):
            return None
        return Candidate(
            side="buy" if up else "sell", signal_index=i, stop=round(float(line[i]), 2), target_r=p["target_r"],
            rule=f"Supertrend({p['n']}, {p['mult']:g}) flipped {'up' if up else 'down'} with price {'above' if up else 'below'} "
                 f"its {p['trend_ema']}-bar EMA.",
            conditions=[Condition(name="Supertrend flip", met=True, detail=f"turned {'up' if up else 'down'}, line {_m(line[i])}"),
                        Condition(name="Trend filter", met=True, detail=f"close {_m(f.c[i])} vs EMA {_m(ema[i])}")],
            invalidation=f"Supertrend flipping back beyond {_m(line[i])} ends the idea.",
            stop_reason="the Supertrend line")


class PrevDayBreakout(Strategy):
    """The opposite bet to the failed break: yesterday's high or low breaks and keeps going."""
    id = "pdh-breakout"
    version = "1"
    name = "Previous-day high/low breakout"
    description = "The day's first 5-minute close beyond yesterday's high (or low), in the direction of the break, once a day."
    timeframe = "5m"
    defaults = {"atr_n": 14, "stop_atr": 2.0, "target_r": 2.0}
    param_help = {"atr_n": "ATR length for the stop", "stop_atr": "stop distance in ATRs", "target_r": "target in R"}

    def check(self, f: Frame, i: int) -> Candidate | None:
        p = self.params
        ph, pl, _ = f.ind("pdl")
        a = f.ind("atr", p["atr_n"])[i]
        if _nan(ph[i], pl[i], a):
            return None
        start = int(np.searchsorted(f.day, f.day[i], side="left"))
        earlier = f.c[start:i]
        if np.any(earlier > ph[i]) or np.any(earlier < pl[i]):
            return None
        up, dn = f.c[i] > ph[i], f.c[i] < pl[i]
        if not (up or dn):
            return None
        lvl = ph[i] if up else pl[i]
        return Candidate(
            side="buy" if up else "sell", signal_index=i, stop=round(float(f.c[i] - p["stop_atr"] * a if up else f.c[i] + p["stop_atr"] * a), 2),
            target_r=p["target_r"],
            rule=f"First 5-minute close {'above' if up else 'below'} yesterday's {'high' if up else 'low'} of {_m(lvl)}.",
            conditions=[Condition(name=f"Close beyond yesterday's {'high' if up else 'low'}", met=True, detail=f"{_m(f.c[i])} vs {_m(lvl)}"),
                        Condition(name="First break of the day", met=True, detail=f"yesterday {_m(pl[i])} to {_m(ph[i])}")],
            invalidation=f"Price falls back inside yesterday's range ({_m(pl[i])} to {_m(ph[i])}) and reaches the stop.",
            stop_reason=f"{p['stop_atr']:g} x ATR({p['atr_n']}) of {_m(a)} from the close",
            features={"atr": round(float(a), 2)})


class AsiaRangeFade(Strategy):
    """NSE's opening-range fade, on gold's Asian range: the opposite bet to the Asian range breakout."""
    id = "range-fade"
    version = "1"
    name = "Asian range fade (failed breakout)"
    description = ("After London opens, a 5-minute close outside the Asian range followed within 6 bars by a close back inside: "
                   "trade back toward the middle of the range, with the stop beyond the failed move.")
    timeframe = "5m"
    defaults = {"max_bars_outside": 6, "stop_buffer_atr": 0.25, "atr_n": 14, "min_target_r": 0.75, "latest_london_hour": 12}
    param_help = {"max_bars_outside": "the most closes outside before coming back", "stop_buffer_atr": "stop this many ATRs beyond the failed move",
                  "atr_n": "ATR length", "min_target_r": "skip when the middle of the range is less than this many R away",
                  "latest_london_hour": "no signal from this hour on, London time"}

    def check(self, f: Frame, i: int) -> Candidate | None:
        p = self.params
        if i < 1 or f.london_hour[i] >= p["latest_london_hour"] or f.day[i] != f.day[i - 1]:
            return None
        highs, lows = f.ind("asia")
        a = f.ind("atr", p["atr_n"])[i]
        if _nan(highs[i], lows[i], a):
            return None
        hi, lo = float(highs[i]), float(lows[i])
        inside = lo < f.c[i] < hi
        if not inside or lo < f.c[i - 1] < hi:
            return None
        above = f.c[i - 1] > hi
        j = i - 1
        while j > 0 and f.day[j - 1] == f.day[i] and (f.c[j - 1] > hi if above else f.c[j - 1] < lo):
            j -= 1
        if i - j > p["max_bars_outside"]:
            return None
        start = int(np.searchsorted(f.day, f.day[i], side="left"))
        first = [k for k in range(start, j) if not np.isnan(highs[k]) and (f.c[k] > hi or f.c[k] < lo)]
        if first:
            return None                                       # only the day's first failed break
        extreme = float(f.h[j:i + 1].max()) if above else float(f.l[j:i + 1].min())
        stop = extreme + p["stop_buffer_atr"] * a if above else extreme - p["stop_buffer_atr"] * a
        mid = (hi + lo) / 2
        risk = abs(f.c[i] - stop)
        target_r = abs(f.c[i] - mid) / risk if risk else 0.0
        if target_r < p["min_target_r"]:
            return None
        side = "sell" if above else "buy"
        return Candidate(
            side=side, signal_index=i, stop=round(float(stop), 2), target_r=round(target_r, 2),
            rule=f"Broke {'above' if above else 'below'} the Asian range ({_m(lo)} to {_m(hi)}) for {i - j} bar(s), then closed back "
                 f"inside at {_m(f.c[i])}: trade back toward its middle {_m(mid)}.",
            conditions=[Condition(name="Failed break", met=True, detail=f"{i - j} close(s) {'above' if above else 'below'} {_m(hi if above else lo)}"),
                        Condition(name="Back inside", met=True, detail=f"{_m(f.c[i])} inside {_m(lo)} to {_m(hi)}")],
            invalidation=f"Price goes back beyond the failed move's extreme of {_m(extreme)}.",
            stop_reason=f"{p['stop_buffer_atr']:g} ATR beyond the failed move's extreme",
            features={"target_r": round(target_r, 2)})


class VwapPullbackGold(Strategy):
    """NSE's VWAP pullback on Dukascopy tick volume. Research only: the live feeds carry no volume."""
    id = "vwap-pullback"
    version = "1"
    name = "VWAP pullback in a trend (tick volume, research only)"
    description = ("In an intraday uptrend (EMA 20 above EMA 50), buy when a pullback touches the day's VWAP (tick-volume weighted) "
                   "and the bar closes back above it; mirror image for sells. Never scanned live: no live volume.")
    timeframe = "5m"
    auto_scan = False
    defaults = {"fast": 20, "slow": 50, "stop_atr": 1.0, "atr_n": 14, "target_r": 1.5}
    param_help = {"fast": "fast EMA", "slow": "slow EMA", "stop_atr": "stop this many ATRs beyond the pullback bar",
                  "atr_n": "ATR length", "target_r": "target in R"}

    def check(self, f: Frame, i: int) -> Candidate | None:
        p = self.params
        if i < 1 or f.day[i] != f.day[i - 1]:
            return None
        start = int(np.searchsorted(f.day, f.day[i], side="left"))
        if f.v[start:i + 1].sum() == 0:
            return None
        fast, slow, vw, a = f.ind("ema", p["fast"]), f.ind("ema", p["slow"]), f.ind("vwap"), f.ind("atr", p["atr_n"])
        if _nan(fast[i], slow[i], vw[i], vw[i - 1], a[i]):
            return None
        up = fast[i] > slow[i] and f.l[i] <= vw[i] < f.c[i] and f.c[i - 1] > vw[i - 1]
        dn = fast[i] < slow[i] and f.h[i] >= vw[i] > f.c[i] and f.c[i - 1] < vw[i - 1]
        if not (up or dn):
            return None
        stop = f.l[i] - p["stop_atr"] * a[i] if up else f.h[i] + p["stop_atr"] * a[i]
        return Candidate(
            side="buy" if up else "sell", signal_index=i, stop=round(float(stop), 2), target_r=p["target_r"],
            rule=f"Pullback to the day's VWAP {_m(vw[i])} and a close back {'above' if up else 'below'} it at {_m(f.c[i])}, "
                 f"with EMA {p['fast']} {'above' if up else 'below'} EMA {p['slow']}.",
            conditions=[Condition(name="Trend", met=True, detail=f"EMA {p['fast']} {_m(fast[i])} vs EMA {p['slow']} {_m(slow[i])}"),
                        Condition(name="Pullback to VWAP", met=True, detail=f"touched {_m(vw[i])}, closed {_m(f.c[i])}")],
            invalidation=f"A close back {'below' if up else 'above'} VWAP ({_m(vw[i])}) breaks the idea.",
            stop_reason=f"{p['stop_atr']:g} ATR beyond the pullback bar")


MORE = (EmaPullback, SweepTrend, SupertrendGold, PrevDayBreakout, AsiaRangeFade, VwapPullbackGold)
