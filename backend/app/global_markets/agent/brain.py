"""The two GPT-5 agents and the code checks between them.

  strategist: reads the snapshot and proposes one trade (side, stop, target, why) or passes. Passing is the normal answer.
  rules:      plain code. The stop must be on the right side, 0.8 to 4 typical 5-minute moves away; reward at least 1.5x
              risk; every number in the reasons must come from the facts. A failure vetoes the idea.
  reviewer:   argues against the idea and can veto it. It can never approve: only you can, on the ticket.

Neither agent sizes a trade, sees your account, or places anything. The risk engine sizes the ticket from your max loss and
can block it; you confirm it.
"""

from __future__ import annotations

import json

from app.ai.client import chat_json, strict_object
from app.ai.grounding import ungrounded
from app.config import get_settings
from app.global_markets.costs import DEFAULT_SPREAD

SETUPS = ["breakout", "pullback", "reversal", "range edge", "other"]
ENTRIES = ["now", "stop", "limit"]     # "stop" / "limit": an entry planned ahead, taken only if price gets there (3 Dec 2026)
PLANNED_ATR = (0.25, 3.0)             # how far a planned entry may be from the last price, in typical 5-minute moves
PLANNED_MINUTES = 60                  # how long a planned entry waits
STRATEGIST_MAX_TOKENS = 16_000        # thinking plus answer per look (8,000 until 3 Dec 2026: a 19:23 look used it all thinking
                                      # and wrote nothing). Only tokens used are paid for; the daily cap still bounds the total
BREAK_BUFFER_ATR = 0.25               # a stop entry sits at least this many typical moves beyond the high / low it breaks
MIN_REWARD_RISK = 1.5
HALF_SPREAD = DEFAULT_SPREAD / 2    # the agent's reward to risk is measured from the ask (buy) or bid (sell)
# numbers that name how the facts were measured, not prices: "last 12 bars", "EMA 20 / 50", "RSI 14", "5m / 15m / 1h"
DEFINITIONS = {"recent_bars": 12, "ema": [20, 50], "rsi": 14, "atr": 14, "timeframes": ["1m", "5m", "15m", "1h"],
               "timeframe_minutes": [1, 5, 15, 60]}
STOP_ATR = (0.8, 4.0)

STRATEGIST = """You are the strategist on a paper-trading desk for gold (XAUUSD). You are shown a snapshot of the live market
and either propose ONE intraday trade or pass.

Rules:
- Passing is the normal answer. Most looks should pass. Propose a trade only when the facts show a clear setup AND a clear
  price where the idea is proven wrong.
- Use only the facts given. Every number you write must appear in the facts, except the stop and target you choose.
  Quote each number exactly as it appears in the facts (rounding it is fine). Do not write ranges or approximations such as
  "~3736-3737", and do not write ratios or counts you worked out yourself (reward to risk, "1.2 typical moves"): code works
  those out. Code checks every number in your reasons and turns the idea down if one is not in the facts.
- Put the stop where the idea is proven wrong, beyond a level from the facts, between 1 and 3 typical 5-minute moves
  (typical_5m_move) from the last price.
- price.last is the live price when price.live is true; price.last_bar_close is the last closed 1-minute bar. Levels, trends
  and recent bars come from closed bars, so in a fast market price.last can already be away from them: judge from price.last.
- The target must be at least 1.5 times as far as the stop, both measured from the price a trade would actually fill at:
  the last price plus half the spread for a buy (the ask), minus half for a sell (the bid). The spread is about $0.60, so
  half is $0.30. Leave some room above that 1.5: price often moves on while the user reads the idea. The target must also
  be reachable before the flat-by time.
- US releases in the facts carry a level. Be careful from 30 minutes before to 15 minutes after a "high" one (CPI, the jobs
  report, a Fed decision): they can jump price past a stop. Mention a "medium" one (PPI, PCE and GDP, retail sales) if it is
  close. A "low" one (weekly jobless claims, ISM surveys, Fed minutes) rarely moves gold much: it is not a reason to pass.
- facts.looked_because says what made the watcher call you now. A possible turn ("pulled back ... from today's high", "a
  5-minute bar was rejected at ...") is a reason to look, not to trade against the trend by itself: a failed break of a key
  level is a known setup that has not made money on its own in this desk's tests. Propose a trade on it only with the same
  clear setup and stop as any other idea.
- If the prices are COMEX futures about 10 minutes late, a fast setup may already be gone: prefer to pass.
- facts.patterns are measured by code on closed bars (swing highs and lows, the 15-minute structure, candle patterns, the
  next London gold fix, the nearest swing levels, and the nearest supply and demand zones with how fresh they are: a fresh zone
  has not been revisited since price left it). Use them instead of reading patterns from the raw bars yourself, and name
  the one you rely on. They describe the chart; none is a tested edge.
- Headlines carry model_tags and facts.news_reading counts them (which way each headline says gold is pushed, which drivers it
  names, Fed speakers). They are a model's reading of titles, leads not facts: never the only reason for a trade.
- Gold usually moves against US real yields and the US dollar (facts.macro, daily data). A trade against both deserves a clear
  reason in the price action. These are background, not a signal on their own: the facts say how they tested.
- facts.positioning (gold volatility, speculators' positioning from the weekly CFTC report, GLD fund holdings) is background
  too: crowded positioning can make a move in the crowd's direction harder. Say so if it matters to the idea.
- In the Asian session (the facts' session is "asia") trading is thinner and spreads are wider. A research test on past years
  found that a big move in the first 30 to 60 minutes after the 18:00 New York reopen did not keep going more often than it
  did: do not chase such a move just because it is big.
- After 11:00 New York (the late hours) trading thins out until the 17:00 close: moves are smaller and stalls are common, and
  the flat-by time is close. Prefer to pass unless the setup and the target fit the time left.
- Entry: "now" (buy or sell at the current price) is the usual answer. When price is moving fast and an entry now would
  already be late, or when the better entry is a pullback that has not come yet, you may instead plan the entry ahead:
  "stop" means buy only if price rises to entry_price (sell only if it falls to it), to join a move that continues;
  "limit" means buy only if price dips to entry_price (sell only if it rises to it), to enter on a pullback. entry_price
  must be between a quarter of a typical 5-minute move and 3 typical moves from the last price, and the stop, the target,
  the 1.5 reward to risk and the wrong-if price are then measured from entry_price, not from the last price. A planned
  entry waits up to 60 minutes and is never taken if price does not get there. A "stop" entry that breaks a high (a low for
  a sell) must sit at least a quarter of a typical 5-minute move beyond it, so a bare touch of the old level does not fill.
- You never choose the size and never place orders. Code sizes every trade from the user's max loss, and the user decides.
- Write for someone who is not an expert: short plain sentences, and explain any trading word you use.

Answer with: decision ("trade" or "pass"); side ("buy", "sell", or "none" when passing); setup (one of: breakout, pullback,
reversal, range edge, other; "other" when passing); stop and target (prices; 0 when passing); why (2 to 5 short reasons,
each tied to a fact); entry ("now", "stop" or "limit"; "now" when passing); entry_price (the planned entry for "stop" or
"limit"; 0 for "now" and when passing); wrong_if (what would show the idea is wrong; "" when passing); wrong_if_level (the one price from the
facts that proves the idea wrong, judged on a 5-minute close: a close below it for a buy, above it for a sell; it lies between
the price and the stop, and the stop sits at or just beyond it; 0 when passing); pass_reason (why there is no trade now; ""
when trading)."""

REVIEWER = """You are the risk reviewer on a paper-trading desk for gold (XAUUSD). The strategist has proposed a trade. Your job
is to find reasons NOT to take it. You cannot approve anything: only the user can.

A planned entry (proposal.entry "stop" or "limit") is taken only if price reaches proposal.entry_price within 60 minutes:
judge the trade as entered there.

Look for: chasing a move that has already run (price far from where the setup started); a stop inside ordinary noise; a
target that needs more time than is left before flat-by; a high-level US release (level "high") about to come out (low ones are not a reason to object); going against the 1h trend without a
good reason; reasons that the facts do not support; late futures prices that make the setup stale.

Verdict: "ok" when you found no serious problem, "caution" when there are problems the user should weigh, "reject" when there
is a clear reason it should not be taken. Use only numbers from the facts and the proposal. Write plain short sentences.

Answer with: verdict, concerns (0 to 4 short points), summary (one sentence for the user)."""

_num = {"type": "number"}
_txt = {"type": "string"}
_list = {"type": "array", "items": _txt}
STRATEGIST_SCHEMA = strict_object({
    "decision": {"type": "string", "enum": ["trade", "pass"]},
    "side": {"type": "string", "enum": ["buy", "sell", "none"]},
    "setup": {"type": "string", "enum": SETUPS},
    "stop": _num, "target": _num, "why": _list, "entry": {"type": "string", "enum": ENTRIES}, "entry_price": _num,
    "wrong_if": _txt, "wrong_if_level": _num, "pass_reason": _txt,
})
REVIEWER_SCHEMA = strict_object({
    "verdict": {"type": "string", "enum": ["ok", "caution", "reject"]},
    "concerns": _list, "summary": _txt,
})


def _dump(x) -> str:
    return json.dumps(x, default=str, ensure_ascii=False)


EFFORTS = ("minimal", "low", "medium", "high")


def strategist_effort() -> str:
    """How hard GPT-5 thinks before an idea (GLOBAL_AGENT_EFFORT, "medium"). It takes 60-90 s a look. On 3 Dec 2026 the user
    chose not to lower it for speed: a faster trade is not a more profitable one, so idea quality comes first."""
    e = str(get_settings().global_agent_effort).strip().lower()
    return e if e in EFFORTS else "medium"


def strategist(facts: dict, call=chat_json) -> dict:
    return call(STRATEGIST, _dump(facts), STRATEGIST_SCHEMA, name="global_agent_strategist", purpose="global_agent",
                effort=strategist_effort(), max_tokens=STRATEGIST_MAX_TOKENS)


def reviewer(facts: dict, proposal: dict, call=chat_json) -> dict:
    return call(REVIEWER, _dump({"facts": facts, "proposal": proposal}), REVIEWER_SCHEMA, name="global_agent_reviewer",
                purpose="global_agent", effort="low", max_tokens=5000)


def plan(facts: dict, p: dict) -> dict:
    """The idea's numbers. `entry` is the last price the agent saw; risk and reward are measured from `fill`, the ask for a
    buy and the bid for a sell, the price you would actually pay (3 Dec 2026: measured from the middle price, an idea could
    pass the 1.5 rule and still be past it at the ask the moment it appeared)."""
    price = facts["price"]["last"]
    kind, base = entry_of(facts, p)
    fill = round(base + HALF_SPREAD if p["side"] == "buy" else base - HALF_SPREAD, 2)
    risk = abs(fill - p["stop"])
    reward = abs(p["target"] - fill)
    out = {"entry": price, "fill": fill, "stop": round(p["stop"], 2), "target": round(p["target"], 2), "risk": round(risk, 2),
           "reward": round(reward, 2), "reward_risk": round(reward / risk, 2) if risk else None}
    if kind != "now":
        out.update(entry_type=kind, trigger=round(base, 2))
    return out


LEVEL_NAMES = {"today_high": "today's high", "today_low": "today's low", "asia_high": "the Asian high", "asia_low": "the Asian low",
               "yesterday_high": "yesterday's high", "yesterday_low": "yesterday's low", "yesterday_close": "yesterday's close"}


def _broken_level(facts: dict, trigger: float, long: bool, buffer: float) -> tuple[str, float] | None:
    """The key level a stop entry breaks too narrowly: one at or just behind the trigger, less than `buffer` away (a high or
    close for a buy-stop, a low or close for a sell-stop), from facts.levels and the 15-minute swing levels."""
    lv = facts.get("levels") or {}
    pts = {LEVEL_NAMES.get(k, k.replace("_", " ")): v for k, v in lv.items()
           if isinstance(v, (int, float)) and (("high" in k or "close" in k) if long else ("low" in k or "close" in k))}
    pat = facts.get("patterns") or {}
    for k in ("nearest_swing_high", "nearest_swing_low"):
        v = pat.get(k)
        v = v.get("price") if isinstance(v, dict) else v
        if isinstance(v, (int, float)) and (k.endswith("high") == long):
            pts[k.replace("_", " ")] = v
    close = [(n, float(v)) for n, v in pts.items() if 0 <= ((trigger - v) if long else (v - trigger)) < buffer]
    return min(close, key=lambda x: abs(trigger - x[1])) if close else None


def entry_of(facts: dict, p: dict) -> tuple[str, float]:
    """("now", last price), or a planned entry ("stop" / "limit", its price). Ideas before 3 Dec 2026 are all "now"."""
    kind = p.get("entry") or "now"
    if kind in ("stop", "limit") and p.get("entry_price"):
        return kind, float(p["entry_price"])
    return "now", facts["price"]["last"]


def rule_check(facts: dict, p: dict) -> list[str]:
    """Plain-code checks on a proposed trade. Each failure is a reason in plain words; empty means it passes."""
    last = facts["price"]["last"]
    side, stop, target = p["side"], p["stop"], p["target"]
    if side not in ("buy", "sell"):
        return ["a trade must be a buy or a sell"]
    long = side == "buy"
    bad: list[str] = []
    if (p.get("entry") or "now") in ("stop", "limit") and not p.get("entry_price"):
        return [f"a {p['entry']} entry needs its entry_price"]
    kind, price = entry_of(facts, p)          # the entry the levels are measured from: the last price, or the planned one
    if kind != "now":
        up = (kind == "stop") == long         # a buy-stop and a sell-limit sit above the last price
        if (price <= last) if up else (price >= last):
            return [f"a {side} {kind} entry must be {'above' if up else 'below'} the last price ({last:g})"]
        atr = facts.get("typical_5m_move")
        if kind == "stop" and atr:
            # 3 Dec 2026: a buy-stop $0.61 above the day's high filled on a bare touch, then nearly stopped out on a false break
            near = _broken_level(facts, price, long, BREAK_BUFFER_ATR * atr)
            if near:
                name, lvl = near
                bad.append(f"the {side}-stop at {price:g} is only {abs(price - lvl):.2f} {'above' if long else 'below'} "
                           f"{name} ({lvl:g}); a breakout entry must be at least {BREAK_BUFFER_ATR:g} typical 5-minute moves "
                           f"({BREAK_BUFFER_ATR * atr:.2f}) beyond the level it breaks")
        if atr and not (PLANNED_ATR[0] * atr <= abs(price - last) <= PLANNED_ATR[1] * atr):
            bad.append(f"the planned entry is {abs(price - last):.2f} from the last price; it must be {PLANNED_ATR[0]:g} to "
                       f"{PLANNED_ATR[1]:g} typical 5-minute moves ({atr:.2f}) away")
    if not (stop < price < target if long else target < price < stop):
        bad.append(f"for a {side} the stop must be {'below' if long else 'above'} the price and the target "
                   f"{'above' if long else 'below'} it")
        return bad
    n = plan(facts, p)
    atr = facts.get("typical_5m_move")
    if atr:
        lo, hi = STOP_ATR
        if n["risk"] < lo * atr:
            bad.append(f"the stop is {n['risk']:.2f} away, inside ordinary noise (a typical 5-minute move is {atr:.2f})")
        elif n["risk"] > hi * atr:
            bad.append(f"the stop is {n['risk']:.2f} away, more than {hi:g} typical 5-minute moves ({atr:.2f})")
    if n["reward_risk"] is not None and n["reward_risk"] < MIN_REWARD_RISK:
        bad.append(f"reward is only {n['reward_risk']:.2f} times the risk from the {'ask' if long else 'bid'} "
                   f"({n['fill']:.2f}); at least {MIN_REWARD_RISK:g} is needed")
    # the "wrong if" as a price code can watch (3 Dec 2026): between the price and the stop, and from the facts
    level = float(p.get("wrong_if_level") or 0)
    if not level:
        bad.append("there is no price that proves the idea wrong (wrong_if_level)")
    elif not (stop <= level < price if long else price < level <= stop):
        bad.append(f"the price that proves the idea wrong ({level:g}) must lie between the {'planned entry' if kind != 'now' else 'price'} and the stop")
    allowed = {"facts": facts, "plan": n, "definitions": DEFINITIONS}
    wrong = ungrounded(" ".join([*p["why"], p["wrong_if"], f"{level:g}" if level else ""]), allowed)
    if wrong:
        bad.append("the reasons quote numbers that are not in the facts: " + ", ".join(f"{x:g}" for x in wrong[:4]))
    return bad
