"""The market watcher: plain code that turns live gold bars into a snapshot of facts, and decides when something happened
that is worth the agent's attention.

The snapshot is the only thing the agent sees. Every number in it is measured here from closed bars, so the agent cannot
quote a price or level that was not on the screen (the grounding check holds it to that).
"""

from __future__ import annotations

import datetime as dt
import math

import numpy as np

from app.global_markets import macro, news_tags, patterns, signals
from app.global_markets.data import fred, positioning
from app.global_markets.clock import IST, NEW_YORK, TradingWindow, day_window, market_status, session_name
from app.indicators import core
from app.market.models import Bar

TIMEFRAMES = ("5m", "15m", "1h")
RECENT_5M = 12                     # the last hour of 5-minute bars, written out
BIG_BAR_ATR = 2.0                  # a 5-minute bar this many typical moves long is news in itself
HEARTBEAT_MINUTES = 15             # look at least this often inside the window, even if nothing happened (60 until 2 Dec 2026)
PULLBACK_ATR = 3.0                 # price this many typical moves back from the day's high (low) is a possible turn (2 Dec 2026)


def _r(x) -> float | None:
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), 2)


def _ny(t: int | dt.datetime) -> str:
    if isinstance(t, int):
        t = dt.datetime.fromtimestamp(t, dt.timezone.utc)
    return t.astimezone(NEW_YORK).strftime("%H:%M")


def trend(bars: list[Bar]) -> dict | None:
    """Closed bars of one timeframe -> where price sits against its 20 and 50 EMAs, RSI 14, ATR 14 and the last 12 bars'
    range. "up" needs close > EMA20 > EMA50 with EMA20 rising; "down" the mirror; anything else is "mixed"."""
    done = [b for b in bars if b.complete]
    if len(done) < 52:
        return None
    c = np.array([b.c for b in done])
    h = np.array([b.h for b in done])
    lo = np.array([b.l for b in done])
    e20, e50 = core.ema(c, 20), core.ema(c, 50)
    rsi, atr = core.rsi(c, 14), core.atr(h, lo, c, 14)
    rising = e20[-1] > e20[-4]
    if c[-1] > e20[-1] > e50[-1] and rising:
        direction = "up"
    elif c[-1] < e20[-1] < e50[-1] and not rising:
        direction = "down"
    else:
        direction = "mixed"
    return {"direction": direction, "close": _r(c[-1]), "ema20": _r(e20[-1]), "ema50": _r(e50[-1]),
            "ema20_rising": bool(rising), "rsi14": _r(rsi[-1]), "atr14": _r(atr[-1]),
            "last_12_high": _r(h[-12:].max()), "last_12_low": _r(lo[-12:].min()), "last_bar_closed_ny": _ny(done[-1].t)}


def build(now: dt.datetime, bars_by_tf: dict[str, list[Bar]], *, source: str, headlines: list[dict] | None = None,
          symbol: str = "XAUUSD", window: TradingWindow | None = None, macro_series: dict | None = None,
          positioning_data: dict | None = None) -> dict | None:
    """The facts for one look, or None when there are no closed bars to look at."""
    m1 = [b for b in bars_by_tf.get("1m", []) if b.complete and b.t + 60 <= now.timestamp()]
    m5 = [b for b in bars_by_tf.get("5m", []) if b.complete and b.t + 300 <= now.timestamp()]
    if not m1 and not m5:
        return None
    last = m1[-1] if m1 else m5[-1]
    last_close_t = last.t + (60 if m1 else 300)
    status = market_status(now)
    w = day_window(status.trading_day, window or TradingWindow())
    price = last.c
    lv = signals.levels(m1, now, bars_by_tf.get("5m")) if m1 else {}
    atr5 = signals.atr_5m(m1) if m1 else None
    frames = {tf: trend(bars_by_tf.get(tf, [])) for tf in TIMEFRAMES}
    if atr5 is None and frames.get("5m"):
        atr5 = frames["5m"]["atr14"]
    events = macro.between(now - macro.WARN_AFTER, w.flat_by) if w else macro.near(now)
    facts: dict = {
        "symbol": symbol,
        "price_source": ("COMEX futures (GC=F), about 10 minutes late: levels differ a little from spot XAUUSD"
                         if source == "futures" else "spot XAUUSD"),
        "now": {"ist": now.astimezone(IST).strftime("%H:%M"), "new_york": _ny(now),
                "session": session_name(now) or "closed", "trading_day": status.trading_day.isoformat()},
        "price": {"last": _r(price), "bar_closed_ny": _ny(last_close_t),
                  "age_seconds": max(0, int(now.timestamp()) - last_close_t)},
        "typical_5m_move": atr5,
        "levels": {k: _r(v) if isinstance(v, float) else v for k, v in lv.items()},
        "trend": {tf: f for tf, f in frames.items() if f},
        "recent_5m_bars": [{"closed_ny": _ny(b.t + 300), "open": _r(b.o), "high": _r(b.h), "low": _r(b.l), "close": _r(b.c)}
                           for b in m5[-RECENT_5M:]],
        "us_releases": [e.to_dict(now) for e in events],
        "headlines": [{"ist": h.get("ist"), "title": h.get("title"),
                       **({"model_tags": {k: h["tags"][k] for k in ("gold", "drivers", "fed_speaker")}} if h.get("tags") else {})}
                      for h in (headlines or [])[:8]],
    }
    tagged_news = news_tags.summary(headlines or [], now)
    if tagged_news:
        facts["news_reading"] = tagged_news
    if m5:
        pat = patterns.measure(m5, bars_by_tf.get("15m", []), now, atr5)
        if pat:
            facts["patterns"] = pat
    if macro_series is not None:
        wind = fred.wind_facts(macro_series, now.date())
        if wind:
            facts["macro"] = wind
    if positioning_data is not None:
        crowd = positioning.facts(positioning_data, now.date())
        if crowd:
            facts["positioning"] = crowd
    if w:
        facts["window"] = {"new_entries_until_ny": _ny(w.entry_end), "flat_by_ny": _ny(w.flat_by),
                           "flat_by_ist": w.flat_by.astimezone(IST).strftime("%H:%M"),
                           "minutes_to_flat_by": max(0, round((w.flat_by - now).total_seconds() / 60))}
    return facts


LAG_TYPICAL = 2.0     # the bars are "behind" when the live price is this many typical 5-minute moves from the last bar's close


def with_live(facts: dict, price: float, at: float, now: dt.datetime, source: str) -> dict:
    """The facts with the live price as the price the agent reasons on (4 Dec 2026). Before, `price.last` was the last closed
    1-minute bar's close: at 19:02 IST, two minutes after the jobs report, the agent reasoned on 3,637.70, a bar from 18:58,
    while gold was near 3,700. The bar's close stays in the facts as `last_bar_close`; levels, trends and bars are unchanged."""
    p = facts["price"]
    return {**facts, "price": {"last": _r(price), "live": True, "source": source,
                               "age_seconds": max(0, int(now.timestamp() - at)),
                               "last_bar_close": p["last"], "bar_closed_ny": p["bar_closed_ny"],
                               "bar_age_seconds": p["age_seconds"],
                               "note": "last is the live price; levels, trends and bars are from closed bars up to bar_closed_ny"}}


def lagging(facts: dict, price: float) -> str | None:
    """Why the bars do not describe the market right now: the live price is far from the last bar's close."""
    p, atr = facts["price"], facts.get("typical_5m_move")
    gap = abs(price - p["last"])
    if not atr or gap <= LAG_TYPICAL * atr:
        return None
    return (f"the bars are behind the live price: live {price:,.2f}, last closed bar {p['last']:,.2f} "
            f"({p['bar_closed_ny']} New York), {gap:,.2f} apart, about {gap / atr:.1f} typical moves")


def _turns(prev: dict, cur: dict, p: float | None, c: float | None, atr: float | None) -> list[str]:
    """Possible turns, added 2 Dec 2026 after a $33 fall from the day's high drew no look: a steady slide crosses no level,
    makes no new low and has no single big bar.
      - a pullback: price is now PULLBACK_ATR typical moves or more back from today's high (low), and was not at the last look;
      - a rejection: a 5-minute bar closed since the last look traded beyond a key level (yesterday's or the Asian high or low,
        the edge of the nearest supply or demand zone) and closed back on this side of it: a failed break."""
    out: list[str] = []
    lv = cur.get("levels") or {}
    if c is not None and p is not None and atr:
        far = PULLBACK_ATR * atr
        hi, lo = lv.get("today_high"), lv.get("today_low")
        if hi is not None and hi - c >= far > hi - p:
            out.append(f"price pulled back {hi - c:.2f} from today's high ({hi}), about {(hi - c) / atr:.1f} typical moves")
        if lo is not None and c - lo >= far > p - lo:
            out.append(f"price pulled back {c - lo:.2f} from today's low ({lo}), about {(c - lo) / atr:.1f} typical moves")
    last_seen = ((prev.get("recent_5m_bars") or [None])[-1] or {}).get("closed_ny")
    bars = cur.get("recent_5m_bars") or []
    seen_at = next((i for i, b in enumerate(bars) if b["closed_ny"] == last_seen), None)
    fresh = bars[seen_at + 1:] if seen_at is not None else bars[-1:]
    pat = prev.get("patterns") or {}
    above = [("yesterday's high", lv.get("yesterday_high")), ("the Asian high", lv.get("asia_high")),
             ("the supply zone", (pat.get("supply_zone_above") or {}).get("bottom"))]
    below = [("yesterday's low", lv.get("yesterday_low")), ("the Asian low", lv.get("asia_low")),
             ("the demand zone", (pat.get("demand_zone_below") or {}).get("top"))]
    for b in fresh:
        for name, level in above:
            if level is not None and b["high"] > level > b["close"]:
                out.append(f"a 5-minute bar was rejected at {name} ({level}): it traded to {b['high']} and closed back below at {b['close']}")
        for name, level in below:
            if level is not None and b["low"] < level < b["close"]:
                out.append(f"a 5-minute bar was rejected at {name} ({level}): it traded to {b['low']} and closed back above at {b['close']}")
    return list(dict.fromkeys(out))


def triggers(prev: dict | None, cur: dict, last_look: dt.datetime | None, now: dt.datetime) -> list[str]:
    """Why the agent should look now, in plain words. Empty means nothing happened since the last look."""
    out: list[str] = []
    if prev is None or prev["now"]["trading_day"] != cur["now"]["trading_day"]:
        return ["first look of the trading day"]
    p, c = prev["price"]["last"], cur["price"]["last"]
    lv = cur.get("levels") or {}
    names = {"asia_high": "the Asian high", "asia_low": "the Asian low", "yesterday_high": "yesterday's high",
             "yesterday_low": "yesterday's low", "yesterday_close": "yesterday's close"}
    for key, name in names.items():
        level = lv.get(key)
        if level is None or p is None or c is None:
            continue
        if p <= level < c:
            out.append(f"price rose through {name} ({level})")
        elif p >= level > c:
            out.append(f"price fell through {name} ({level})")
    plv = prev.get("levels") or {}                        # today's range as it was at the last look: beyond it is a new high or low
    if c is not None and plv.get("today_high") is not None and c > plv["today_high"]:
        out.append(f"price made a new high for the day, above {plv['today_high']}")
    if c is not None and plv.get("today_low") is not None and c < plv["today_low"]:
        out.append(f"price made a new low for the day, below {plv['today_low']}")
    bars = cur.get("recent_5m_bars") or []
    atr = cur.get("typical_5m_move")
    if bars and atr and bars[-1] != (prev.get("recent_5m_bars") or [None])[-1]:
        rng = bars[-1]["high"] - bars[-1]["low"]
        if rng >= BIG_BAR_ATR * atr:
            out.append(f"a big 5-minute bar: {rng:.2f} from high to low, about {rng / atr:.1f} typical moves")
    out += _turns(prev, cur, p, c, atr)
    for tf in ("15m", "1h"):
        a, b = (prev.get("trend") or {}).get(tf), (cur.get("trend") or {}).get(tf)
        if a and b and a["direction"] != b["direction"]:
            out.append(f"the {tf} trend changed from {a['direction']} to {b['direction']}")
    if cur["now"]["session"] != prev["now"]["session"]:
        out.append(f"the {cur['now']['session'].replace('_', ' ')} session began")
    seen = {h["title"] for h in prev.get("headlines") or []}

    def matters(h: dict) -> bool:                # a tagged headline counts only if it says which way, or a Fed official speaks
        t = h.get("model_tags")
        return t is None or t["gold"] != "unclear" or t["fed_speaker"]
    fresh = [h["title"] for h in cur.get("headlines") or [] if h["title"] not in seen and matters(h)]
    if fresh:
        out.append(f"new headline: {fresh[0]}")
    just = {e["name"]: e.get("level", "high") for e in cur.get("us_releases") or [] if -15 <= e.get("minutes_away", 99) <= 0}
    for name in {e["name"] for e in prev.get("us_releases") or [] if -15 <= e.get("minutes_away", 99) <= 0}:
        just.pop(name, None)
    out += [(f"a high-level release: {name} was just released" if lvl == "high" else f"{name} was just released")
            for name, lvl in sorted(just.items())]
    if not out and last_look and (now - last_look) >= dt.timedelta(minutes=HEARTBEAT_MINUTES):
        out.append(f"routine check: {HEARTBEAT_MINUTES} minutes since the last look")
    return out
