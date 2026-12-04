"""The agent desk: when to look, the two agents, storing what they said, turning an idea into a paper ticket, and keeping
score.

You chose this on 22 Nov 2026: an agent that makes up trades from the live market, on paper, with your confirmation. Its
ideas cannot be backtested (GPT-5 has read about past gold prices, so a test on history would be a test it has seen the
answers to). So every idea grades low, its only evidence is its own forward record kept here, and nothing it does is used
to choose settings for the tested strategies.

Flow: watcher (code) -> trigger -> strategist (GPT-5) -> rule check (code) -> reviewer (GPT-5) -> idea on the Agent desk
-> you press "Make paper ticket" -> risk check sizes it -> you confirm. Nothing trades by itself.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
from pathlib import Path

from app.ai.client import AIError, chat_json, chat_model
from app.config import get_settings
from app.db import db, eq
from app.global_markets import macro, news, news_tags, paper
from app.global_markets.agent import brain, snapshot
from app.global_markets.clock import IST, NEW_YORK, TradingWindow, day_window, market_status, session_bounds, trading_day
from app.global_markets.costs import DEFAULT_SPREAD, CostModel
from app.global_markets.data import feed, fred, positioning

log = logging.getLogger("global.agent")
TABLE = "global_agent_ideas"
SYMBOL = "XAUUSD"
IDEA_MINUTES = 10                  # an idea not turned into a ticket by then is gone: its moment has passed
HALF_SPREAD = DEFAULT_SPREAD / 2
SLIPPAGE = CostModel().slippage
CONFIDENCE = {"grade": "low", "why": "An idea the agent made up from the live market. It has no backtest and cannot have "
                                     "one (the model has read about past gold prices), so it grades low until its own paper "
                                     "record on the Agent desk says otherwise."}

_lock = threading.Lock()
state: dict = {"last_facts": None, "last_look": None, "status": "not started", "error": None, "looks_today": 0}
listeners: list = []               # called with each stored idea (Telegram registers here); a failing one never stops a look


class AgentError(Exception):
    pass


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).isoformat()


def _day_start(day: dt.date) -> dt.datetime:
    b = session_bounds(day)
    return b[0] if b else dt.datetime.combine(day, dt.time(0, 0), dt.timezone.utc)


MAIN_END = dt.time(11, 0)          # New York: the end of the main window (London and New York's busy hours)


def watch_window() -> TradingWindow:
    """The agent's hours on a trading day: entries from 08:00 London to 11:00 New York, or to 16:00 New York (flat by 16:30)
    when it also watches the late hours. The Asian hours before 08:00 London come on top (see `part`)."""
    if get_settings().global_agent_late_looks > 0:
        return TradingWindow(entry_start=dt.time(8, 0), entry_end=dt.time(16, 0), flat_by=dt.time(16, 30))
    return TradingWindow()


def part(now: dt.datetime) -> tuple[str, dt.datetime, dt.datetime] | None:
    """Which part of the trading day `now` is in: "asia" (reopen to 08:00 London), "main" (to 11:00 New York) or "late"
    (to 16:00 New York), with its start and end. None outside them."""
    day = trading_day(now)
    w = day_window(day, watch_window())
    if w is None:
        return None
    start = _day_start(day)
    main_end = min(dt.datetime.combine(day, MAIN_END, NEW_YORK), w.entry_end)
    for name, a, b in (("asia", start, w.entry_start), ("main", w.entry_start, main_end), ("late", main_end, w.entry_end)):
        if a <= now < b:
            return name, a, b
    return None


def hours_text() -> str:
    s = get_settings()
    start = "the 18:00 New York reopen" if s.global_agent_asia_looks > 0 else "08:00 London"
    end = "16:00 New York" if s.global_agent_late_looks > 0 else "11:00 New York"
    return f"{start} to {end}"


CONTROL_FILE = Path(__file__).resolve().parents[3] / "data" / "global" / "agent_control.json"
MORE_STEP = 4
MAX_EXTRA = 40                     # extra looks you can add to one part of one day


def control() -> dict:
    """Your manual controls, saved so a restart keeps them: {"paused": bool, "extra": {"<trading day>|<part>": n}}."""
    try:
        c = json.loads(CONTROL_FILE.read_text())
        return {"paused": bool(c.get("paused")), "extra": dict(c.get("extra") or {})}
    except (OSError, ValueError):
        return {"paused": False, "extra": {}}


def _save_control(c: dict) -> None:
    CONTROL_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONTROL_FILE.write_text(json.dumps(c))


def _extra_key(now: dt.datetime) -> str | None:
    p = part(now)
    return f"{trading_day(now).isoformat()}|{p[0]}" if p else None


def extra_looks(now: dt.datetime) -> int:
    key = _extra_key(now)
    return int(control()["extra"].get(key, 0)) if key else 0


def set_control(action: str, now: dt.datetime | None = None) -> dict:
    """pause: no automatic looks until you resume ("Ask the agent now" still works). resume: back to watching.
    more: MORE_STEP extra automatic looks for the part of today you are in (Asian, main or late hours)."""
    now = now or _now()
    c = control()
    if action == "pause":
        c["paused"] = True
    elif action == "resume":
        c["paused"] = False
    elif action == "more":
        key = _extra_key(now)
        if key is None:
            raise AgentError("outside the agent's hours: extra looks are for the part of the day you are in")
        today = trading_day(now).isoformat()
        c["extra"] = {k: v for k, v in c["extra"].items() if k.startswith(today)}       # older days are gone
        c["extra"][key] = min(MAX_EXTRA, int(c["extra"].get(key, 0)) + MORE_STEP)
    else:
        raise AgentError(f"unknown action {action!r}: pause, resume or more")
    _save_control(c)
    return {**c, "extra_now": extra_looks(now)}


def cap_for(name: str, now: dt.datetime) -> int:
    return allowance(name) + extra_looks(now)


def allowance(name: str) -> int:
    s = get_settings()
    return {"asia": s.global_agent_asia_looks, "main": s.global_agent_looks_per_day, "late": s.global_agent_late_looks}[name]


def looks_today(now: dt.datetime) -> int:
    """Looks in the part of the day `now` is in: the Asian hours, the main window and the late hours each have their own
    allowance, so quiet hours never use up London's and New York's looks."""
    p = part(now)
    if p is None:
        return 0
    _, lo, hi = p
    rows = db().select(TABLE, {"symbol": eq(SYMBOL), "created_at": f"gte.{_iso(lo)}"}, columns="id,created_at")
    return sum(1 for r in rows if dt.datetime.fromisoformat(r["created_at"]) < hi)


def _market(symbol: str, source: str) -> dict:
    return {tf: feed.series(symbol, tf, source).bars for tf in ("1m", "5m", "15m", "1h")}


STALE_PRICE_SECONDS = 300          # no look (and no look spent) while the latest closed bar is older than this (3 Dec 2026)
IMPORTANT = ("rose through", "fell through", "a big 5-minute bar", "pulled back", "was rejected at", "a high-level release", "session began", "first look of the trading day")


def important(trigger: str) -> bool:
    """A trigger worth a quick look: a key level crossed (Asian or yesterday's high, low or close), a big bar, a possible turn
    (a pullback of 3 typical moves from the day's high or low, a bar rejected at a key level), a high-level release
    just out, a new session, the day's first look. Headlines, trend changes, a new high or low for the day (it can happen bar after
    bar in a trending market), low and medium releases and the 15-minute check are routine and wait for the longer cooldown."""
    return any(k in trigger for k in IMPORTANT)


def _restore(now: dt.datetime) -> None:
    """The last look of this trading day from the database (its facts and time), so a backend restart does not count as the
    day's first look and spend a look on it."""
    state["restored"] = True
    try:
        rows = db().select(TABLE, {"symbol": eq(SYMBOL), "created_at": f"gte.{_iso(_day_start(trading_day(now)))}"},
                           order="created_at.desc", limit=1)
    except Exception:  # noqa: BLE001 - no history: the next look is the day's first
        return
    if rows and rows[0].get("facts"):
        state.update(last_facts=rows[0]["facts"], last_look=dt.datetime.fromisoformat(rows[0]["created_at"]))


def _positioning() -> dict | None:
    try:
        return positioning.fresh()
    except Exception:  # noqa: BLE001 - a look without positioning facts is still a look
        return None


def _macro() -> dict | None:
    try:
        return fred.fresh()
    except Exception:  # noqa: BLE001 - a look without macro facts is still a look
        return None


def _headlines(symbol: str) -> list[dict]:
    """The latest gold headlines, each tagged by what it means for gold (new ones only: tags are saved)."""
    try:
        return news_tags.tag(news.headlines(symbol)["headlines"])
    except Exception:  # noqa: BLE001 - a look without headlines is still a look
        return []


# ---------------------------------------------------------------- one look

def _live(source: str) -> tuple[float, float, str] | None:
    """The live gold price for a look: GoldAPI's stream, else Twelve Data's latest price (at most one call a minute, and only
    when the agent is about to look, so it costs a few calls a day). None for futures or with no fresh price."""
    if source != "spot":
        return None
    q = feed.watch_quote(SYMBOL)
    return (q.price, q.at, q.provider) if q else None


def think(now: dt.datetime | None = None, *, force: bool = False, bars_by_tf: dict | None = None,
          headlines: list[dict] | None = None, call=chat_json, live: tuple[float, float, str] | None = None) -> dict | None:
    """Look at the market if something happened (or if `force`). Returns the stored idea, or None if it did not look."""
    now = now or _now()
    s = get_settings()
    with _lock:
        if not s.global_agent_enabled:
            state.update(status="off: GLOBAL_AGENT_ENABLED is false in backend/.env")
            return None
        if not s.llm_configured:
            state.update(status="off: no language model is set up in backend/.env")
            return None
        m = market_status(now)
        here = part(now) if m.is_open else None
        if here and cap_for(here[0], now) <= 0:
            here = None
        if not m.is_open:
            state.update(status=f"waiting: {m.reason or 'the market is closed'}")
            if force:
                raise AgentError(f"the market is closed ({m.reason or 'closed'}): there is nothing to trade")
            return None
        if here is None and not force:
            state.update(status="waiting: outside the agent's hours (" + hours_text() + ")")
            return None
        if not force and control()["paused"]:
            state.update(status="paused by you: no automatic looks until you resume (Ask the agent now still works)")
            return None
        source = feed.default_source()
        market = bars_by_tf if bars_by_tf is not None else _market(SYMBOL, source)
        facts = snapshot.build(now, market, source=source, window=watch_window(), macro_series=_macro() if bars_by_tf is None else None,
                               positioning_data=_positioning() if bars_by_tf is None else None,
                               headlines=headlines if headlines is not None else _headlines(SYMBOL), symbol=SYMBOL)
        if facts is None:
            state.update(status="waiting: no closed bars yet")
            if force:
                raise AgentError("there are no closed price bars to look at yet")
            return None
        age = (facts.get("price") or {}).get("age_seconds")
        if age is not None and age > STALE_PRICE_SECONDS:
            mins = round(age / 60)
            state.update(status=f"waiting: the latest price is {mins} minutes old (after a sleep or a network drop): no look until fresh prices arrive")
            if force:
                raise AgentError(f"the latest price is {mins} minutes old: wait a minute or two for fresh prices, then ask again")
            return None
        if state["last_facts"] is None and not state.get("restored"):
            _restore(now)                     # after a restart: carry on from today's last look, not a fresh "first look"
        why = snapshot.triggers(state["last_facts"], facts, state["last_look"], now)
        if force:
            why = ["you asked the agent to look now"] + why
        if not why:
            state.update(status="watching: nothing new since the last look")
            return None
        wait = s.global_agent_fast_cooldown_minutes if any(important(w) for w in why) else s.global_agent_cooldown_minutes
        if not force and state["last_look"] and now - state["last_look"] < dt.timedelta(minutes=wait):
            kind = "an important trigger" if wait == s.global_agent_fast_cooldown_minutes else "routine triggers"
            state.update(status=f"watching: cooling down ({kind}: one look every {wait} minutes)")
            return None
        used = looks_today(now)
        state["error"] = None                 # the database answered: an earlier failure (e.g. a dropped connection) is over
        name = here[0] if here else "main"
        cap = cap_for(name, now)
        label = {"asia": "the Asian hours'", "main": "today's", "late": "the late hours'"}[name]
        if used >= cap and not force:                  # a look you ask for is never refused for the allowance
            state.update(status=f"resting: {label} {cap} looks are used (press +{MORE_STEP} looks for more, or Ask the agent now)",
                         looks_today=used)
            return None
        q = live if live is not None or bars_by_tf is not None else _live(source)
        if q is not None and q[1] > now.timestamp() - STALE_PRICE_SECONDS:
            behind = snapshot.lagging(facts, q[0])
            if behind:                        # 4 Dec 2026: no look spent reasoning on a market that has moved on
                state.update(status=f"waiting: {behind}; looking again once the bars catch up")
                if force:
                    raise AgentError(f"{behind}. Ask again in a minute, once the bars catch up")
                return None
            state.update(last_facts=facts, last_look=now)
            facts = snapshot.with_live(facts, q[0], q[1], now, q[2])
        else:
            state.update(last_facts=facts, last_look=now)
        try:
            idea = _decide(now, facts, why, source, call)
        except AIError as e:
            state.update(status="error", error=str(e)[:300])
            log.warning("agent look failed: %s", e)
            if force:
                raise AgentError(str(e))
            return None
        state.update(status={"asia": "watching the Asian session", "late": "watching the late hours"}.get(name, "watching"),
                     error=None, looks_today=used + 1)
        return idea


def _decide(now: dt.datetime, facts: dict, why: list[str], source: str, call) -> dict:
    facts = {**facts, "looked_because": why}           # what made the watcher call the agent now
    started = time.monotonic()
    p = brain.strategist(facts, call)
    row = {"symbol": SYMBOL, "price_source": source, "ref_price": facts["price"]["last"], "triggers": why, "facts": facts,
           "proposal": p, "model": chat_model()}
    if p["decision"] != "trade" or p["side"] == "none":
        row.update(kind="pass", state="passed")
        return db().insert(TABLE, row)[0]
    row.update(kind="trade", side=p["side"], setup=p["setup"], stop=round(p["stop"], 2), target=round(p["target"], 2))
    bad = brain.rule_check(facts, p)
    if bad:
        row.update(state="vetoed", review={"by": "rules", "verdict": "reject", "concerns": bad,
                                           "summary": "The app's own checks turned this idea down."})
    else:
        p["plan"] = brain.plan(facts, p)
        r = brain.reviewer(facts, p, call)
        row.update(review={"by": "reviewer", **r}, state="vetoed" if r["verdict"] == "reject" else "new")
    row["proposal"] = {**p, "plan": brain.plan(facts, p)}
    # the idea's minutes start when it appears (after both model calls, 3 Dec 2026), not when the look began
    shown = now + dt.timedelta(seconds=time.monotonic() - started)
    row["expires_at"] = _iso(shown + dt.timedelta(minutes=IDEA_MINUTES))
    stored = db().insert(TABLE, row)[0]
    log.info("agent idea %s %s (%s)", p["side"], SYMBOL, stored["state"])
    _tell(stored)
    return stored


def _tell(idea: dict) -> None:
    for fn in listeners:
        try:
            fn(idea)
        except Exception as e:  # noqa: BLE001 - the idea is stored and on the page whatever happens here
            log.warning("idea listener failed: %s", e)


# ---------------------------------------------------------------- ideas

def expire(now: dt.datetime | None = None) -> int:
    now = now or _now()
    d = db()
    old = d.select(TABLE, {"state": eq("new"), "expires_at": f"lt.{_iso(now)}"})
    for r in old:
        d.update(TABLE, {"id": eq(r["id"])}, {"state": "expired"})
    return len(old)


def recent(limit: int = 40) -> list[dict]:
    rows = db().select(TABLE, {"symbol": eq(SYMBOL)}, order="created_at.desc", limit=limit)
    for r in rows:
        r.pop("facts", None)                 # large; the page asks for one idea's facts when you open it
    return rows


def get(idea_id: str) -> dict | None:
    rows = db().select(TABLE, {"id": eq(idea_id)})
    return rows[0] if rows else None


def card_source(idea: dict) -> dict:
    """What a ticket made from this idea says about where it came from."""
    return {"strategy": f"Gold agent idea ({idea.get('setup') or 'other'}, untested)", "confidence": CONFIDENCE}


RELEASE_BLACKOUT = dt.timedelta(minutes=60)   # no gold agent entry in the hour before a top-tier US release (4 Dec 2026)
MIN_PLANNED_SECONDS = 5 * 60                   # a planned order cut shorter than this by a blackout is not worth placing


def release_blackout(now: dt.datetime) -> str | None:
    """Why a gold agent entry may not happen now: a "high" release (CPI, jobs, Fed decision) within the next hour.

    4 Dec 2026, the user's choice: a buy filled at 17:52 IST and was stopped at 18:34 by the sell-off before the 19:00 jobs
    report; the reviewer had named the release, but nothing could refuse on it. Desks stay flat before these. A risk rule for
    agent tickets only (they cannot be backtested); no strategy's settings change."""
    for e in macro.between(now, now + RELEASE_BLACKOUT):
        if e.level == "high":
            mins = max(0, round((e.at - now).total_seconds() / 60))
            return (f"a major US release is close: {e.name} at {e.at.astimezone(IST):%H:%M} IST, in {mins} min. Gold agent "
                    f"entries are refused in the {int(RELEASE_BLACKOUT.total_seconds() // 60)} minutes before it, when "
                    "price often jumps through stops")
    return None


def planned_life(now: dt.datetime) -> int:
    """How long a planned order may wait: its usual hour, cut so it cannot fill inside a coming release blackout."""
    life = paper.PLANNED_SECONDS
    for e in macro.between(now, now + RELEASE_BLACKOUT + dt.timedelta(seconds=life)):
        if e.level == "high":
            life = min(life, int((e.at - RELEASE_BLACKOUT - now).total_seconds()))
    return life


REFUSED = "gold_idea_refused"      # risk_events kind: why an idea's ticket was refused (3 Dec 2026, the missed-ideas count)
REFUSAL_KINDS = (                  # (start of the message, kind): "late" kinds are the market moving on before you could act
    ("price has moved", "late"), ("price has run past the most", "late"), ("this idea has already failed", "failed"),
    ("price is only", "too_close"), ("this idea has expired", "expired"), ("this idea was turned down", "vetoed"),
    ("a major US release is close", "news"),
)


def refusal_kind(message: str) -> str:
    return next((k for start, k in REFUSAL_KINDS if message.startswith(start)), "other")


def ticket(user_id: str, idea_id: str, now: dt.datetime | None = None) -> dict:
    """An idea -> an ordinary paper ticket, priced now. Refused if the idea is not live or price has moved on; every refusal
    is recorded with its reason, so the missed-ideas count can say why an idea was not taken."""
    try:
        return _ticket(user_id, idea_id, now)
    except AgentError as e:
        try:
            db().insert("risk_events", {"user_id": user_id, "kind": REFUSED,
                                        "detail": {"idea_id": idea_id, "kind": refusal_kind(str(e)), "why": str(e)[:300]}})
        except Exception as err:  # noqa: BLE001 - the refusal stands either way
            log.warning("idea refusal not recorded: %s", err)
        raise


def _ticket(user_id: str, idea_id: str, now: dt.datetime | None = None) -> dict:
    now = now or _now()
    idea = get(idea_id)
    if not idea or idea["kind"] != "trade":
        raise AgentError("no such trade idea")
    if idea["state"] == "vetoed":
        raise AgentError("this idea was turned down by the checks: it cannot become a ticket")
    if idea["state"] != "new" or (idea.get("expires_at") and idea["expires_at"] < _iso(now)):
        raise AgentError(f"this idea has expired: ideas last {IDEA_MINUTES} minutes")
    if blocked := release_blackout(now):
        raise AgentError(blocked)
    px = paper.live_price_info(idea["symbol"], idea["price_source"], now)
    if px.last is None:
        raise AgentError("no price right now")
    stop = float(idea["stop"])
    prop = idea.get("proposal") or {}
    planned = prop.get("entry") in ("stop", "limit") and prop.get("entry_price")
    # No fixed drift limit (4 Dec 2026, the user's choice): the old "moved more than 0.3 of the risk" was an untested number
    # that refused a sell $3.79 against it, less than one ordinary 5-minute bar, while every grounded check passed. Three
    # checks tied to the idea's own levels stand instead: already failed (its stop or wrong-if reached), too close to the
    # stop (inside ordinary noise), and the max-entry cap in paper.propose (chasing never fills below 1.5 times the risk).
    failed = paper.idea_failed({**idea, "wrong_if_level": prop.get("wrong_if_level")}, paper.bars(idea["symbol"], idea["price_source"]),
                               feed.series(SYMBOL, "5m", idea["price_source"]).bars)
    if failed:
        raise AgentError(f"this idea has already failed: {failed}")
    typical = (idea.get("facts") or {}).get("typical_5m_move")
    ask = px.last + paper.QUOTES.half if idea["side"] == "buy" else px.last - paper.QUOTES.half
    if not planned and typical and abs(ask - stop) < paper.IDEA_MIN_STOP_TYPICAL * float(typical):
        raise AgentError(f"price is only {abs(ask - stop):.2f} from the stop, inside ordinary noise (the agent's own nearest "
                         f"stop is {paper.IDEA_MIN_STOP_TYPICAL:g} of a typical 5-minute move, "
                         f"{paper.IDEA_MIN_STOP_TYPICAL * float(typical):.2f})")
    why = "; ".join(prop.get("why") or [])[:300]
    target = float(idea["target"])
    life = planned_life(now)
    if planned and life < MIN_PLANNED_SECONDS:
        e = next(x for x in macro.between(now, now + RELEASE_BLACKOUT * 2) if x.level == "high")
        raise AgentError(f"a major US release is close: {e.name} at {e.at.astimezone(IST):%H:%M} IST. A planned order could "
                         "only fill inside the hour before it, when gold agent entries are refused")
    try:     # capped where the target still pays 1.5 times the risk, on the agent's own levels (3 Dec 2026)
        return paper.propose(user_id, symbol=idea["symbol"], side=idea["side"], stop=stop, target=target, why=why, now=now,
                             idea=idea, cap=paper.max_entry(idea["side"], stop, target, brain.MIN_REWARD_RISK),
                             planned={"type": prop["entry"], "price": float(prop["entry_price"]),
                                      "expire_seconds": life} if planned else None)
    except paper.PaperError as e:
        raise AgentError(str(e))


# ---------------------------------------------------------------- scorekeeper

SCORER = 2               # bumped whenever the scorekeeper's rules change: every idea scored by an older version is scored again
START_GAP = 10 * 60      # the first bar must start this soon after the idea, or its first minutes are missing
MAX_GAP = 75 * 60        # bars further apart than this (more than gold's one-hour daily break) leave a hole: not judged


def outcome(idea: dict, bars: list, now: dt.datetime, bar_seconds: int = 60) -> dict | None:
    """What the idea would have done if taken the moment it appeared: the stop, the target or the flat-by exit, with the same
    assumed spread and slippage as paper trading. None while it is still running. Every result carries the SCORER version.

    Only on bars that cover the idea's whole life (3 Dec 2026): a 26 Nov idea was scored +12.24R because its own minutes
    were missing and the first bar found, three days later, was taken as its flat-by exit. A hole now means "no prices".

    Version 2 (4 Dec 2026, after an outside review), as strict as the paper engine:
      - a market idea enters at the open of the first bar that starts after the idea appeared, at the ask (bid for a sell)
        plus slippage. Version 1 entered at ref_price, the last bar the agent saw before thinking, up to 5 minutes earlier:
        75 ideas scored +15.0R that way and -1.2R from the first real price, which had already moved a median $0.94 their way;
      - an idea whose price was already past its stop, or past the most it was worth (as a ticket would be refused), is
        "not taken": it has no R;
      - a bar that opens through the stop exits at that open, not at the stop; a target needs price to trade through it."""
    made = dt.datetime.fromisoformat(idea["created_at"])
    res = _outcome(idea, bars, now, bar_seconds, made)
    return None if res is None else {**res, "scorer": SCORER}


def _outcome(idea: dict, bars: list, now: dt.datetime, bar_seconds: int, made: dt.datetime) -> dict | None:
    flat = ((idea.get("facts") or {}).get("window") or {}).get("flat_by_ny")      # the flat-by the agent planned for
    w = day_window(trading_day(made), TradingWindow(flat_by=dt.time.fromisoformat(flat)) if flat else TradingWindow())
    if w is None:
        return {"status": "no trading day"}
    long = idea["side"] == "buy"
    stop, target = float(idea["stop"]), float(idea["target"])
    sign = 1 if long else -1
    start, from_bar = made.timestamp(), None
    hole = {"status": "no prices", "note": "the bars have a gap during the idea's life, so it cannot be judged"}
    prop = idea.get("proposal") or {}
    if prop.get("entry") in ("stop", "limit") and prop.get("entry_price"):
        # a planned entry (3 Dec 2026): judged only from the bar where price reached it, within the hour it waits
        got = _planned_fill(prop["entry"], long, float(prop["entry_price"]), stop, target, bars, made, bar_seconds)
        if got is None:
            if now > made + dt.timedelta(minutes=brain.PLANNED_MINUTES + 5):
                return {"status": "not triggered", "note": "price never reached the planned entry while it waited"}
            return None
        if isinstance(got, str):
            return {"status": "not triggered", "note": got}
        entry, from_bar = got
        start = from_bar
        risk = abs(float(prop["entry_price"]) - stop)
    else:
        first = next((b for b in bars if b.complete and b.t >= start), None)
        if first is None:
            if now > w.flat_by + dt.timedelta(hours=36):
                return {"status": "no prices", "note": "no bars came in to judge it"}
            return None
        if first.t - start > START_GAP:
            return hole
        mid = first.o
        if (mid <= stop) if long else (mid >= stop):
            return {"status": "not taken", "note": f"price was already past the stop when the idea appeared ({mid:,.2f})"}
        cap = paper.max_entry(idea["side"], stop, target, brain.MIN_REWARD_RISK)
        side_px = mid + HALF_SPREAD * sign                                    # the ask for a buy, the bid for a sell
        if (side_px > cap) if long else (side_px < cap):
            return {"status": "not taken", "note": f"price had already run past the most the idea was worth "
                                                   f"({side_px:,.2f} against {cap:,.2f})"}
        entry = side_px + SLIPPAGE * sign
        risk = abs(mid - stop)
        from_bar = start = first.t
    exit_px = reason = at = None
    prev_t = None
    for b in bars:
        if not b.complete or (b.t < from_bar if from_bar is not None else b.t + bar_seconds <= start):
            continue
        if prev_t is None and b.t - start > START_GAP:
            return hole
        if prev_t is not None and b.t - prev_t > MAX_GAP:
            return hole
        prev_t = b.t
        if b.t + bar_seconds > w.flat_by.timestamp():
            if b.t - w.flat_by.timestamp() > MAX_GAP:
                return hole
            exit_px, reason, at = b.o - sign * (HALF_SPREAD + SLIPPAGE), "flat-by", b.t
            break
        # the side you would close at: a long sells at the bid, a short buys at the ask
        op, lo, hi = (b.o - HALF_SPREAD, b.l - HALF_SPREAD, b.h - HALF_SPREAD) if long else (b.o + HALF_SPREAD, b.l + HALF_SPREAD, b.h + HALF_SPREAD)
        if (lo <= stop) if long else (hi >= stop):
            base = (min(op, stop) if long else max(op, stop))                 # a bar opening through the stop fills at its open
            exit_px, reason, at = base - sign * SLIPPAGE, "stop", b.t
            break
        if (hi > target) if long else (lo < target):
            exit_px, reason, at = target, "target", b.t
            break
    if exit_px is None:
        if now > w.flat_by + dt.timedelta(hours=36):
            return {"status": "no prices", "note": "no bars came in to judge it"}
        return None
    r = sign * (exit_px - entry) / risk if risk else 0.0
    return {"status": "done", "entry": round(entry, 2), "exit": round(exit_px, 2), "reason": reason, "r": round(r, 2),
            "exit_at": dt.datetime.fromtimestamp(at, dt.timezone.utc).isoformat()}


def _planned_fill(kind: str, long: bool, trig: float, stop: float, target: float, bars: list, made: dt.datetime,
                  bar_seconds: int) -> tuple[float, float] | str | None:
    """Where a planned entry would have filled: (entry price, the bar's start) on the first bar within the hour that reaches
    it, the way paper fills it; a string when price jumped past the most the idea is worth; None when not reached."""
    until = made.timestamp() + brain.PLANNED_MINUTES * 60
    cap = paper.max_entry("buy" if long else "sell", stop, target, brain.MIN_REWARD_RISK)
    for b in bars:
        if not b.complete or b.t + bar_seconds <= made.timestamp() or b.t >= until:
            continue
        o, h, lo = (b.o + HALF_SPREAD, b.h + HALF_SPREAD, b.l + HALF_SPREAD) if long else (b.o - HALF_SPREAD, b.h - HALF_SPREAD, b.l - HALF_SPREAD)
        if kind == "stop":
            if (h >= trig) if long else (lo <= trig):
                px = (max(o, trig) + SLIPPAGE) if long else (min(o, trig) - SLIPPAGE)
            else:
                continue
        else:
            if (lo <= trig) if long else (h >= trig):
                px = min(o + SLIPPAGE, trig) if long and o <= trig else (max(o - SLIPPAGE, trig) if not long and o >= trig else trig)
            else:
                continue
        if (px > cap) if long else (px < cap):
            return f"price jumped to {px:,.2f}, past the most this idea is worth ({cap:,.2f})"
        return px, float(b.t)
    return None


def score(now: dt.datetime | None = None, bars_for=None) -> int:
    """Fill in outcomes for trade ideas that have finished, and score again every idea an older SCORER version judged.
    Returns how many it filled."""
    now = now or _now()
    d = db()
    rows = [r for r in d.select(TABLE, {"kind": eq("trade")}, columns="id,created_at,side,ref_price,stop,target,proposal,facts,"
                                                                    "price_source,outcome")
            if r.get("stop") is not None and (r.get("outcome") is None or (r["outcome"] or {}).get("scorer") != SCORER)]
    done = 0
    cache: dict = {}
    get = bars_for or (lambda s, tf="1m": feed.series(SYMBOL, tf, s).bars)
    for r in rows:
        src = r["price_source"]
        if src not in cache:
            cache[src] = get(src)
        o = outcome(r, cache[src], now)
        if o is not None and o.get("status") == "no prices" and bars_for is None and src == "spot":
            # the chart's 1-minute bars reach back five days: an older idea is judged on the stored 1-minute history
            if (src, "stored") not in cache:
                since = min(int(dt.datetime.fromisoformat(x["created_at"]).timestamp()) for x in rows) - 86400
                cache[(src, "stored")] = feed.stored_minutes(SYMBOL, since)
            o = outcome(r, cache[(src, "stored")], now)
        if o is not None and o.get("status") == "no prices" and bars_for is None:
            # no 1-minute bars at all (futures, or history not downloaded yet): 5-minute bars (stop first when a bar
            # touches both, as always)
            if (src, "5m") not in cache:
                cache[(src, "5m")] = get(src, "5m")
            o = outcome(r, cache[(src, "5m")], now, bar_seconds=300)
        if o is not None:
            d.update(TABLE, {"id": eq(r["id"])}, {"outcome": o})
            done += 1
    return done


def one_at_a_time(rows: list[dict]) -> list[dict]:
    """The judged ideas a one-position account could have taken: an idea that appeared while an earlier one was still open is
    left out (4 Dec 2026: 58 of 96 ideas overlapped another, so one trend could be counted several times)."""
    out, busy_until = [], None
    for r in sorted((r for r in rows if (r.get("outcome") or {}).get("status") == "done"), key=lambda r: r["created_at"]):
        made = dt.datetime.fromisoformat(r["created_at"])
        if busy_until is not None and made < busy_until:
            continue
        out.append(r)
        busy_until = dt.datetime.fromisoformat(r["outcome"]["exit_at"]) if r["outcome"].get("exit_at") else made
    return out


def _group(rows: list[dict]) -> dict:
    rs = [r["outcome"]["r"] for r in rows if (r.get("outcome") or {}).get("status") == "done"]
    if not rs:
        return {"ideas": len(rows), "judged": 0}
    return {"ideas": len(rows), "judged": len(rs), "avg_r": round(sum(rs) / len(rs), 2),
            "win_rate": round(sum(1 for x in rs if x > 0) / len(rs), 2), "total_r": round(sum(rs), 2)}


def record(taken_ids: set[str] | None = None) -> dict:
    """The agent's forward record, the only evidence it has. Grouped by what the checks said, and by what you did."""
    rows = db().select(TABLE, {"symbol": eq(SYMBOL), "kind": eq("trade")}, order="created_at.desc", limit=1000)
    looks = db().select(TABLE, {"symbol": eq(SYMBOL)}, columns="id", limit=5000)
    taken_ids = taken_ids or set()
    return {
        "looks": len(looks),
        "all": _group(rows),
        "passed_checks": _group([r for r in rows if r["state"] != "vetoed"]),
        "one_at_a_time": _group(one_at_a_time([r for r in rows if r["state"] != "vetoed"])),
        "vetoed": _group([r for r in rows if r["state"] == "vetoed"]),
        "you_took": _group([r for r in rows if r["id"] in taken_ids]),
        "note": "R is measured as if each idea were taken the moment it appeared (the next minute's open), with the paper "
                "spread and slippage. One at a time leaves out ideas that came while an earlier one was still open. A few "
                "dozen ideas say little: luck alone moves the average by several tenths of an R.",
    }


# ---------------------------------------------------------------- background loop

class AgentLoop:
    """Every 30 s: expire old ideas, score finished ones, and look at the market if something happened."""

    def __init__(self, every: float = 30.0):
        self.every, self._stop = every, threading.Event()
        self.thread: threading.Thread | None = None
        self._last_score = 0.0

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, daemon=True, name="global-agent-loop")
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                expire()
                if time.monotonic() - self._last_score > 300:
                    score()
                    self._last_score = time.monotonic()
                think()
            except Exception as e:  # noqa: BLE001 - keep watching; say why on the page
                msg = str(e)[:300]
                if msg != state.get("error"):
                    log.warning("agent loop failed: %s", msg)
                state.update(status="error", error=msg)
            self._stop.wait(self.every)
