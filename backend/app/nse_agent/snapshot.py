"""The NSE market watcher: plain code that turns live Kite bars into a snapshot of facts for each underlying, and decides
when something happened that is worth the agent's attention.

The snapshot is the only thing the agent sees. Every number in it is measured here from closed bars (and Kite's quotes
and option chain), so the agent cannot quote a level that was not on the screen: the grounding check holds it to that.

Prices are index levels (NIFTY, BANKNIFTY). A futures ticket moves the idea's levels onto the contract by the basis;
an option ticket buys the at-the-money call or put and exits when the index crosses the idea's stop or target.
"""

from __future__ import annotations

import datetime as dt
import math

import numpy as np

from app.core.calendar import IST
from app.indicators import core
from app.market.models import Bar

TIMEFRAMES = ("5m", "15m", "1h")
TF_SECONDS = {"5m": 300, "15m": 900, "1h": 3600}
RECENT_5M = 12                     # the last hour of 5-minute bars, written out
BIG_BAR_ATR = 2.0                  # a 5-minute bar this many typical moves long is news in itself
HEARTBEAT_MINUTES = 15             # look at least this often inside the window, even if nothing happened
PULLBACK_ATR = 3.0                 # price this many typical moves back from the day's high (low) is a possible turn
VIX_JUMP_PCT = 5.0                 # India VIX up this much since the last look: fear is rising
OPENING_RANGE_END = dt.time(9, 30)
SESSION_OPEN = dt.time(9, 15)
ATM_STRIKES = 2                    # strikes each side of the money in the open-interest table


def _r(x) -> float | None:
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), 2)


def _ist(t: int | dt.datetime) -> dt.datetime:
    if isinstance(t, int):
        t = dt.datetime.fromtimestamp(t, dt.timezone.utc)
    return t.astimezone(IST)


def _hm(t: int | dt.datetime) -> str:
    return _ist(t).strftime("%H:%M")


def closed(bars: list[Bar], tf: str, now: dt.datetime) -> list[Bar]:
    secs = TF_SECONDS.get(tf, 300)
    return [b for b in bars if b.complete and b.t + secs <= now.timestamp()]


def trend(bars: list[Bar]) -> dict | None:
    """Closed bars of one timeframe -> where price sits against its 20 and 50 EMAs, RSI 14, ATR 14 and the last 12 bars'
    range. "up" needs close > EMA20 > EMA50 with EMA20 rising; "down" the mirror; anything else is "mixed"."""
    if len(bars) < 52:
        return None
    c = np.array([b.c for b in bars])
    h = np.array([b.h for b in bars])
    lo = np.array([b.l for b in bars])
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
            "last_12_high": _r(h[-12:].max()), "last_12_low": _r(lo[-12:].min()), "last_bar_closed_ist": _hm(bars[-1].t)}


def _day(b: Bar) -> dt.date:
    return _ist(b.t).date()


def levels(m5: list[Bar], day: dt.date) -> dict:
    """Today's open, high and low, the opening range (09:15 to 09:30), yesterday's high, low and close, and the gap."""
    today = [b for b in m5 if _day(b) == day]
    before = [b for b in m5 if _day(b) < day]
    out: dict = {}
    if before:
        last_day = _day(before[-1])
        prev = [b for b in before if _day(b) == last_day]
        out.update(yesterday_high=_r(max(b.h for b in prev)), yesterday_low=_r(min(b.l for b in prev)),
                   yesterday_close=_r(prev[-1].c))
    if today:
        out.update(today_open=_r(today[0].o), today_high=_r(max(b.h for b in today)), today_low=_r(min(b.l for b in today)))
        orb = [b for b in today if _ist(b.t).time() < OPENING_RANGE_END]
        if orb and _ist(orb[-1].t + 300).time() >= OPENING_RANGE_END:      # the range is complete once 09:25's bar closed
            out.update(opening_range_high=_r(max(b.h for b in orb)), opening_range_low=_r(min(b.l for b in orb)))
        if out.get("yesterday_close"):
            gap = today[0].o - out["yesterday_close"]
            out.update(gap_points=_r(gap), gap_pct=_r(gap / out["yesterday_close"] * 100))
    return out


def vwap(fut_m5: list[Bar], index_last: float | None, day: dt.date) -> dict | None:
    """Today's volume-weighted average price, from the futures contract's volume (an index has none), moved onto the index
    by the basis (futures minus index) so it compares with the index levels."""
    today = [b for b in fut_m5 if _day(b) == day and b.v]
    if not today or index_last is None:
        return None
    pv = sum((b.h + b.l + b.c) / 3 * b.v for b in today)
    vol = sum(b.v for b in today)
    if not vol:
        return None
    v_fut = pv / vol
    basis = today[-1].c - index_last
    v = v_fut - basis
    return {"index_level": _r(v), "futures_vwap": _r(v_fut), "basis": _r(basis),
            "price_vs_vwap": "above" if index_last > v else "below", "distance": _r(index_last - v),
            "from": "futures volume, moved onto the index by the basis"}


def chain_facts(c, now: dt.datetime) -> dict | None:
    """Option-chain facts for the nearest expiry: put-call ratio, max pain, ATM implied volatility, and open interest with
    today's change at the strikes nearest the money. `c` is an app.options.chain.Chain (Kite first, NSE fallback)."""
    if c is None or not c.rows:
        return None
    strikes = c.strikes()
    atm = c.atm()
    i = strikes.index(atm)
    near = strikes[max(0, i - ATM_STRIKES): i + ATM_STRIKES + 1]
    table = []
    for k in near:
        ce, pe = c.quote(k, "CE"), c.quote(k, "PE")
        table.append({"strike": _r(k), "call_oi": ce.oi if ce else None, "call_oi_change": ce.chg_oi if ce else None,
                      "put_oi": pe.oi if pe else None, "put_oi_change": pe.chg_oi if pe else None})
    has_change = any(r["call_oi_change"] is not None or r["put_oi_change"] is not None for r in table)
    if not has_change:                    # Kite's chain gives open interest but not its change since yesterday
        for r in table:
            r.pop("call_oi_change"), r.pop("put_oi_change")
        return {"expiry": c.expiry.isoformat(), "source": c.source, "as_of": c.as_of, "spot": _r(c.spot), "atm_strike": _r(atm),
                "put_call_ratio": c.pcr(), "max_pain": _r(c.max_pain()), "atm_iv_pct": c.atm_iv(), "near_the_money": table,
                "oi_change_near_money": {"reading": "not available: this chain gives open interest but not today's change"}}
    ce_add = sum(r["call_oi_change"] or 0 for r in table)
    pe_add = sum(r["put_oi_change"] or 0 for r in table)
    read = ("puts added faster than calls near the money (writers lean toward support below)" if pe_add > ce_add * 1.2 else
            "calls added faster than puts near the money (writers lean toward resistance above)" if ce_add > pe_add * 1.2 else
            "calls and puts added about evenly near the money")
    return {"expiry": c.expiry.isoformat(), "source": c.source, "as_of": c.as_of, "spot": _r(c.spot), "atm_strike": _r(atm),
            "put_call_ratio": c.pcr(), "max_pain": _r(c.max_pain()), "atm_iv_pct": c.atm_iv(), "near_the_money": table,
            "oi_change_near_money": {"calls": ce_add, "puts": pe_add, "reading": read}}


def market(now: dt.datetime, underlying: str, bars_by_tf: dict[str, list[Bar]], *, source: str,
           fut_m5: list[Bar] | None = None, chain: dict | None = None, last_price: float | None = None,
           last_price_at: float | None = None) -> dict | None:
    """The facts for one underlying, or None when there are no closed 5-minute bars today."""
    m5 = closed(bars_by_tf.get("5m", []), "5m", now)
    day = now.astimezone(IST).date()
    if not m5 or _day(m5[-1]) != day:
        return None
    last = m5[-1]
    last_close_t = last.t + 300
    price = last_price if last_price is not None else last.c
    bar_age = max(0, int(now.timestamp()) - last_close_t)
    # the price right now (a tick or Kite's quote) when there is one; the last 5-minute close was up to 5 minutes old, which
    # put a BANKNIFTY idea 94 points behind the market on 3 Dec 2026
    age = max(0, int(now.timestamp() - last_price_at)) if last_price is not None and last_price_at is not None else bar_age
    frames = {tf: trend(closed(bars_by_tf.get(tf, []), tf, now)) for tf in TIMEFRAMES}
    atr5 = (frames.get("5m") or {}).get("atr14")
    if atr5 is None and len(m5) >= 15:
        atr5 = _r(core.atr(np.array([b.h for b in m5]), np.array([b.l for b in m5]), np.array([b.c for b in m5]), 14)[-1])
    facts: dict = {
        "underlying": underlying,
        "price": {"last": _r(price), "age_seconds": age, "last_5m_close": _r(last.c), "bar_closed_ist": _hm(last_close_t),
                  "bar_age_seconds": bar_age, "source": source if last_price is None else f"{source}, live quote"},
        "typical_5m_move": atr5,
        "levels": levels(m5, day),
        "trend": {tf: f for tf, f in frames.items() if f},
        "recent_5m_bars": [{"closed_ist": _hm(b.t + 300), "open": _r(b.o), "high": _r(b.h), "low": _r(b.l), "close": _r(b.c)}
                           for b in m5[-RECENT_5M:]],
    }
    v = vwap(closed(fut_m5 or [], "5m", now), price, day)
    facts["vwap"] = v or {"note": "not available: the index has no volume and the futures bars did not load"}
    if chain:
        facts["options"] = chain
    return facts


def build(now: dt.datetime, markets: dict[str, dict | None], *, vix: dict | None = None,
          rule_signals: list[dict] | None = None, entry_end: dt.time, flat_by: dt.time) -> dict | None:
    """One look's facts: every underlying's market, India VIX, today's rule signals (background only), and the clock."""
    have = {u: m for u, m in markets.items() if m}
    if not have:
        return None
    now_ist = now.astimezone(IST)
    end = dt.datetime.combine(now_ist.date(), entry_end, IST)
    flat = dt.datetime.combine(now_ist.date(), flat_by, IST)
    facts: dict = {
        "now": {"ist": now_ist.strftime("%H:%M"), "trading_day": now_ist.date().isoformat()},
        "window": {"new_entries_until_ist": entry_end.strftime("%H:%M"), "flat_by_ist": flat_by.strftime("%H:%M"),
                   "minutes_to_flat_by": max(0, round((flat - now).total_seconds() / 60)),
                   "minutes_to_last_entry": max(0, round((end - now).total_seconds() / 60))},
        "markets": have,
    }
    if vix:
        facts["india_vix"] = vix
    facts["rule_signals_today"] = {
        "note": "Signals from the app's tested rule strategies today. Every one of them loses after charges in backtests, "
                "so they are background, not a reason to trade.",
        "signals": rule_signals or [],
    }
    return facts


# ---------------------------------------------------------------- triggers

def _crosses(name: str, level, p, c) -> str | None:
    if level is None or p is None or c is None:
        return None
    if p <= level < c:
        return f"rose through {name} ({level})"
    if p >= level > c:
        return f"fell through {name} ({level})"
    return None


def _one(u: str, prev: dict | None, cur: dict) -> list[str]:
    if prev is None:
        return []
    out: list[str] = []
    p, c = prev["price"]["last"], cur["price"]["last"]
    lv = cur.get("levels") or {}
    names = {"yesterday_high": "yesterday's high", "yesterday_low": "yesterday's low",
             "yesterday_close": "yesterday's close", "opening_range_high": "the opening range high",
             "opening_range_low": "the opening range low"}
    for key, name in names.items():
        hit = _crosses(name, lv.get(key), p, c)
        if hit:
            out.append(f"{u} {hit}")
    pv, cv = (prev.get("vwap") or {}).get("price_vs_vwap"), (cur.get("vwap") or {}).get("price_vs_vwap")
    if pv and cv and pv != cv:
        out.append(f"{u} crossed {'above' if cv == 'above' else 'below'} VWAP ({cur['vwap']['index_level']})")
    plv = prev.get("levels") or {}
    if c is not None and plv.get("today_high") is not None and c > plv["today_high"]:
        out.append(f"{u} made a new high for the day, above {plv['today_high']}")
    if c is not None and plv.get("today_low") is not None and c < plv["today_low"]:
        out.append(f"{u} made a new low for the day, below {plv['today_low']}")
    atr = cur.get("typical_5m_move")
    bars = cur.get("recent_5m_bars") or []
    if bars and atr and bars[-1] != (prev.get("recent_5m_bars") or [None])[-1]:
        rng = bars[-1]["high"] - bars[-1]["low"]
        if rng >= BIG_BAR_ATR * atr:
            out.append(f"a big 5-minute bar on {u}: {rng:.2f} points from high to low, about {rng / atr:.1f} typical moves")
    if c is not None and p is not None and atr:
        far = PULLBACK_ATR * atr
        hi, lo = lv.get("today_high"), lv.get("today_low")
        if hi is not None and hi - c >= far > hi - p:
            out.append(f"{u} pulled back {hi - c:.2f} points from today's high ({hi}), about {(hi - c) / atr:.1f} typical moves")
        if lo is not None and c - lo >= far > p - lo:
            out.append(f"{u} bounced {c - lo:.2f} points from today's low ({lo}), about {(c - lo) / atr:.1f} typical moves")
    for tf in ("15m", "1h"):
        a, b = (prev.get("trend") or {}).get(tf), (cur.get("trend") or {}).get(tf)
        if a and b and a["direction"] != b["direction"]:
            out.append(f"the {u} {tf} trend changed from {a['direction']} to {b['direction']}")
    return out


def triggers(prev: dict | None, cur: dict, last_look: dt.datetime | None, now: dt.datetime) -> list[str]:
    """Why the agent should look now, in plain words. Empty means nothing happened since the last look."""
    if prev is None or prev["now"]["trading_day"] != cur["now"]["trading_day"]:
        return ["first look of the trading day"]
    out: list[str] = []
    for u, m in cur["markets"].items():
        out += _one(u, (prev.get("markets") or {}).get(u), m)
    a, b = (prev.get("india_vix") or {}).get("last"), (cur.get("india_vix") or {}).get("last")
    if a and b and (b / a - 1) * 100 >= VIX_JUMP_PCT:
        out.append(f"India VIX jumped from {a} to {b} since the last look")
    seen = {(s["strategy"], s["underlying"], s["side"], s["time_ist"]) for s in (prev.get("rule_signals_today") or {}).get("signals", [])}
    fresh = [s for s in (cur.get("rule_signals_today") or {}).get("signals", [])
             if (s["strategy"], s["underlying"], s["side"], s["time_ist"]) not in seen]
    if fresh:
        s = fresh[0]
        out.append(f"a rule signal: {s['strategy']} says {s['side']} {s['underlying']}")
    if not out and last_look and (now - last_look) >= dt.timedelta(minutes=HEARTBEAT_MINUTES):
        out.append(f"routine check: {HEARTBEAT_MINUTES} minutes since the last look")
    return out


IMPORTANT = ("rose through", "fell through", "crossed above VWAP", "crossed below VWAP", "a big 5-minute bar", "pulled back",
             "bounced", "India VIX jumped", "first look of the trading day")


def important(trigger: str) -> bool:
    """A trigger worth a quick look: a key level or VWAP crossed, a big bar, a possible turn, a VIX jump, the day's first
    look. A new day high or low (it can happen bar after bar in a trend), trend changes, rule signals and the 15-minute check
    are routine and wait for the longer cooldown."""
    return any(k in trigger for k in IMPORTANT)
