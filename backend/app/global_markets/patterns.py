"""Chart patterns measured by code, for the gold agent (review of 30 Nov 2026, point 7). The agent used to read patterns from raw
bars itself, which models do poorly and nobody can check; here plain rules measure them on CLOSED bars, and the agent is told to
use these facts. None of these patterns is a tested edge: they describe the chart, they do not predict it.

  - swing highs and lows: a bar whose high (low) is above (below) the highs (lows) of the 2 bars on each side; only confirmed
    swings, so the last 2 bars can never be one;
  - structure from the last two swing highs and lows: higher highs and higher lows (an up structure), lower highs and lower
    lows (down), or mixed;
  - candles on the last closed bar: inside bar (range inside the previous bar's), engulfing (body covers the previous body,
    opposite colour), pin bar (one wick at least twice the body and two thirds of the range), doji (body under a tenth of the
    range);
  - the London gold fix (LBMA auctions at 10:30 and 15:00 London): big orders often meet there, so minutes to the next one;
  - the nearest swing high above and swing low below the price, in typical 5-minute moves;
  - supply and demand zones (`zones`): a base of 1 to 3 indecision 15-minute candles that price left with one strong candle; the nearest
    live demand zone below and supply zone above, how fresh they are and how far away (added 1 Dec 2026).
"""

from __future__ import annotations

import datetime as dt

from app.global_markets.clock import IST, LONDON
from app.market.models import Bar

SIDE = 2
FIXES = (dt.time(10, 30), dt.time(15, 0))


def swings(bars: list[Bar], side: int = SIDE) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
    """(highs, lows) as (bar start, price), oldest first."""
    highs, lows = [], []
    for i in range(side, len(bars) - side):
        around = bars[i - side:i] + bars[i + 1:i + side + 1]
        if all(bars[i].h > b.h for b in around):
            highs.append((bars[i].t, bars[i].h))
        if all(bars[i].l < b.l for b in around):
            lows.append((bars[i].t, bars[i].l))
    return highs, lows


def structure(highs: list, lows: list) -> str:
    if len(highs) < 2 or len(lows) < 2:
        return "not enough swings"
    hh, hl = highs[-1][1] > highs[-2][1], lows[-1][1] > lows[-2][1]
    lh, ll = highs[-1][1] < highs[-2][1], lows[-1][1] < lows[-2][1]
    if hh and hl:
        return "up: higher highs and higher lows"
    if lh and ll:
        return "down: lower highs and lower lows"
    return "mixed: no clear structure"


def candle(prev: Bar, cur: Bar) -> list[str]:
    """Names for the last closed bar against the one before it."""
    out = []
    rng = cur.h - cur.l
    body = abs(cur.c - cur.o)
    if rng <= 0:
        return out
    if cur.h < prev.h and cur.l > prev.l:
        out.append("inside bar (a pause: its range sits inside the previous bar's)")
    up, prev_up = cur.c > cur.o, prev.c > prev.o
    if up != prev_up and max(cur.o, cur.c) >= max(prev.o, prev.c) and min(cur.o, cur.c) <= min(prev.o, prev.c) and body > abs(prev.c - prev.o):
        out.append(f"{'bullish' if up else 'bearish'} engulfing (its body covers the previous bar's)")
    upper, lower = cur.h - max(cur.o, cur.c), min(cur.o, cur.c) - cur.l
    if lower >= 2 * body and lower >= rng * 2 / 3:
        out.append("pin bar with a long lower wick (sellers pushed down and were rejected)")
    elif upper >= 2 * body and upper >= rng * 2 / 3:
        out.append("pin bar with a long upper wick (buyers pushed up and were rejected)")
    if body < rng / 10:
        out.append("doji (open and close nearly equal: indecision)")
    return out


def next_fix(now: dt.datetime) -> dict:
    ldn = now.astimezone(LONDON)
    for add in range(0, 4):
        day = (ldn + dt.timedelta(days=add)).date()
        if day.weekday() >= 5:
            continue
        for t in FIXES:
            at = dt.datetime.combine(day, t, LONDON)
            if at > now:
                return {"name": f"London gold fix {'AM' if t.hour == 10 else 'PM'}", "london": t.strftime("%H:%M"),
                        "ist": at.astimezone(IST).strftime("%H:%M"), "minutes_away": round((at - now).total_seconds() / 60)}
    return {}


ZONE_BASE_BODY = 0.5           # a base bar is an indecision candle: its body is at most half its range
ZONE_DEPART_ATR = 1.5          # the departure bar's range is at least this many 15-minute ATRs ...
ZONE_DEPART_BODY = 0.6         # ... and it is a strong candle: its body is at least 60 % of its range
ZONE_MAX_BASE = 3              # bars in a base
ZONE_LOOKBACK = 192            # 15-minute bars searched: about two trading days


def _atr15(bars: list[Bar], n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(bars)
    trs = []
    for i, b in enumerate(bars):
        prev = bars[i - 1].c if i else b.c
        trs.append(max(b.h - b.l, abs(b.h - prev), abs(b.l - prev)))
        if i >= n:
            out[i] = sum(trs[i - n + 1:i + 1]) / n
    return out


def zones(bars: list[Bar]) -> list[dict]:
    """Supply and demand zones from closed 15-minute bars, by the common textbook definition: a base of 1 to 3 indecision candles
    (body at most half the bar's range) followed by a strong candle (range at least 1.5 ATR, body at least 60 % of it) that
    closes beyond the base. (A first version asked for base bars under 0.5 ATR; on gold's 15-minute bars that found none.) Leaving up makes a demand zone, leaving down a supply zone. Each zone
    counts the later bars that came back into it (0 = fresh) and is dropped once a bar closes through its far side."""
    bars = bars[-ZONE_LOOKBACK:]
    atr = _atr15(bars)
    out: list[dict] = []
    for d in range(1, len(bars)):
        a = atr[d - 1]
        dep = bars[d]
        rng = dep.h - dep.l
        if a is None or rng < ZONE_DEPART_ATR * a or abs(dep.c - dep.o) < ZONE_DEPART_BODY * rng:
            continue
        k = d - 1
        while k >= 0 and d - k <= ZONE_MAX_BASE and bars[k].h > bars[k].l \
                and abs(bars[k].c - bars[k].o) <= ZONE_BASE_BODY * (bars[k].h - bars[k].l):
            k -= 1
        base = bars[k + 1:d]
        if not base:
            continue
        top, bottom = max(b.h for b in base), min(b.l for b in base)
        if dep.c > top:
            kind = "demand"
        elif dep.c < bottom:
            kind = "supply"
        else:
            continue
        touches, broken = 0, False
        for b in bars[d + 1:]:
            if (kind == "demand" and b.c < bottom) or (kind == "supply" and b.c > top):
                broken = True
                break
            if b.l <= top and b.h >= bottom:
                touches += 1
        if not broken:
            out.append({"kind": kind, "top": round(top, 2), "bottom": round(bottom, 2), "formed_t": base[0].t, "touches": touches})
    return out


def nearest_zones(bars: list[Bar], price: float, atr5: float | None) -> dict:
    """The nearest live demand zone below the price and supply zone above it."""
    zs = zones(bars)
    stamp = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).astimezone(IST).strftime("%d %b %H:%M IST")  # noqa: E731
    out: dict = {}
    below = [z for z in zs if z["kind"] == "demand" and z["top"] < price]
    above = [z for z in zs if z["kind"] == "supply" and z["bottom"] > price]
    for key, pick, edge in (("demand_zone_below", max(below, key=lambda z: z["top"], default=None), "top"),
                            ("supply_zone_above", min(above, key=lambda z: z["bottom"], default=None), "bottom")):
        if pick is None:
            continue
        dist = abs(pick[edge] - price)
        out[key] = {"top": pick["top"], "bottom": pick["bottom"], "formed": stamp(pick["formed_t"]),
                    "freshness": "fresh (untouched)" if pick["touches"] == 0 else f"tested {pick['touches']} time(s)",
                    "distance": round(dist, 2), **({"typical_moves_away": round(dist / atr5, 1)} if atr5 else {})}
    return out


def measure(m5: list[Bar], m15: list[Bar], now: dt.datetime, typical_5m_move: float | None) -> dict:
    """The patterns fact block, from closed bars only."""
    done5 = [b for b in m5 if b.complete and b.t + 300 <= now.timestamp()]
    done15 = [b for b in m15 if b.complete and b.t + 900 <= now.timestamp()]
    out: dict = {}
    if len(done15) >= 10:
        highs, lows = swings(done15[-96:])                      # the last day of 15-minute bars
        out["structure_15m"] = structure(highs, lows)
        stamp = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).astimezone(IST).strftime("%H:%M IST")  # noqa: E731
        out["swing_highs_15m"] = [{"price": round(p, 2), "at": stamp(t)} for t, p in highs[-3:]]
        out["swing_lows_15m"] = [{"price": round(p, 2), "at": stamp(t)} for t, p in lows[-3:]]
        price = (done5 or done15)[-1].c
        above = [p for _, p in highs if p > price]
        below = [p for _, p in lows if p < price]
        if above:
            out["nearest_swing_high_above"] = _level(min(above), price, typical_5m_move)
        if below:
            out["nearest_swing_low_below"] = _level(max(below), price, typical_5m_move)
        out.update(nearest_zones(done15, price, typical_5m_move))
    for tf, bars in (("5m", done5), ("15m", done15)):
        if len(bars) >= 2:
            names = candle(bars[-2], bars[-1])
            out[f"last_{tf}_candle"] = names or ["ordinary bar"]
    fix = next_fix(now)
    if fix:
        out["next_london_fix"] = fix
    return out


def _level(level: float, price: float, atr: float | None) -> dict:
    d = {"price": round(level, 2), "distance": round(abs(level - price), 2)}
    if atr:
        d["typical_moves_away"] = round(abs(level - price) / atr, 1)
    return d
