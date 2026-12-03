"""The NSE agent desk: when to look, the two agents, storing what they said, turning an idea into a paper ticket (the index
future or the at-the-money option), and keeping score.

You chose this on 3 Dec 2026: an agent that makes up trades on NIFTY and BANKNIFTY from the live market, on paper, with your
confirmation, after every tested rule strategy lost after charges. Its ideas cannot be backtested (GPT-5 has read about
past index prices, so a test on history would be a test it has seen the answers to). So every idea grades low, its only
evidence is its own forward record kept here, and nothing it does is used to choose settings for the tested strategies.

Flow: watcher (code, Kite bars) -> trigger -> strategist (GPT-5) -> rule check (code) -> reviewer (GPT-5) -> idea on the
NSE agent page -> you press "Paper ticket" (future or option) -> the risk engine sizes it -> you confirm. Nothing trades
by itself, and agents never size, approve or place orders.

Hours: looks from 09:20 to 14:45 IST on NSE trading days, nothing new after that; the paper loop closes every intraday
trade by 15:15.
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
from app.core.calendar import IST, market_status
from app.core.instruments import resolve
from app.db import db, eq
from app.nse_agent import brain, snapshot

log = logging.getLogger("nse.agent")
TABLE = "nse_agent_ideas"
UNDERLYINGS = ["NIFTY", "BANKNIFTY"]     # stocks can join later (e.g. the scanner's picks): each is one more "market"
LOOK_START = dt.time(9, 20)
ENTRY_END = dt.time(14, 45)
FLAT_BY = dt.time(15, 15)
IDEA_MINUTES = 10                  # an idea not turned into a ticket by then is gone: its moment has passed
MAX_DRIFT_R = 0.3                  # a ticket is refused if the index moved more than this share of the idea's risk
STALE_PRICE_SECONDS = 420          # no look while the latest closed 5-minute bar is older than this
SLIPPAGE_POINTS = {"NIFTY": 1.0, "BANKNIFTY": 3.0}   # per side, in index points, for the scorekeeper
CHAIN_SECONDS = 180
SIGNALS_SECONDS = 600
CONFIDENCE = {"grade": "low", "why": "An idea the agent made up from the live market. It has no backtest and cannot have "
                                     "one (the model has read about past index prices), so it grades low until its own "
                                     "paper record on the NSE agent page says otherwise."}

_lock = threading.Lock()
state: dict = {"last_facts": None, "last_look": None, "status": "not started", "error": None, "looks_today": 0}
_cache: dict = {}


class AgentError(Exception):
    pass


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).isoformat()


def _day_start(now: dt.datetime) -> dt.datetime:
    return dt.datetime.combine(now.astimezone(IST).date(), dt.time(0, 0), IST)


def in_hours(now: dt.datetime) -> bool:
    t = now.astimezone(IST).time()
    return market_status(now).is_open and LOOK_START <= t < ENTRY_END


def hours_text() -> str:
    return f"{LOOK_START:%H:%M} to {ENTRY_END:%H:%M} IST, out by {FLAT_BY:%H:%M}"


# ---------------------------------------------------------------- your controls

CONTROL_FILE = Path(__file__).resolve().parents[2] / "data" / "nse_agent" / "control.json"
MORE_STEP = 4
MAX_EXTRA = 40


def control() -> dict:
    """Your manual controls, saved so a restart keeps them: {"paused": bool, "extra": {"<day>": n}}."""
    try:
        c = json.loads(CONTROL_FILE.read_text())
        return {"paused": bool(c.get("paused")), "extra": dict(c.get("extra") or {})}
    except (OSError, ValueError):
        return {"paused": False, "extra": {}}


def extra_looks(now: dt.datetime) -> int:
    return int(control()["extra"].get(now.astimezone(IST).date().isoformat(), 0))


def set_control(action: str, now: dt.datetime | None = None) -> dict:
    """pause: no automatic looks until you resume ("Ask the agent now" still works). resume: back to watching.
    more: MORE_STEP extra automatic looks for today."""
    now = now or _now()
    c = control()
    if action == "pause":
        c["paused"] = True
    elif action == "resume":
        c["paused"] = False
    elif action == "more":
        today = now.astimezone(IST).date().isoformat()
        c["extra"] = {today: min(MAX_EXTRA, int(c["extra"].get(today, 0)) + MORE_STEP)}       # older days are gone
    else:
        raise AgentError(f"unknown action {action!r}: pause, resume or more")
    CONTROL_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONTROL_FILE.write_text(json.dumps(c))
    return {**c, "extra_now": extra_looks(now)}


def cap(now: dt.datetime) -> int:
    return get_settings().nse_agent_looks_per_day + extra_looks(now)


def looks_today(now: dt.datetime) -> int:
    return len(db().select(TABLE, {"created_at": f"gte.{_iso(_day_start(now))}"}, columns="id"))


# ---------------------------------------------------------------- the market data for one look

def _cached(key: str, ttl: float, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        val = fn()
    except Exception as e:  # noqa: BLE001 - a look without this piece of background is still a look
        log.info("nse agent: %s unavailable: %s", key, e)
        val = None
    _cache[key] = (time.time(), val)
    return val


def _chain(u: str, now: dt.datetime) -> dict | None:
    from app.options import chain as ch

    def get():
        c = ch.chain(u, ch.nearest_expiry(u, now.astimezone(IST).date()), allow_modeled=False)   # Kite first, NSE fallback
        return snapshot.chain_facts(c, now)
    return _cached(f"chain:{u}", CHAIN_SECONDS, get)


def _vix() -> dict | None:
    from app.market import feed

    def get():
        q = feed.quotes(["INDIAVIX"])
        return {"last": round(q[0].last, 2), "change_pct": q[0].change_pct, "prev_close": q[0].prev_close} if q else None
    return _cached("vix", 60, get)


def _rule_signals() -> list[dict]:
    """Today's signals from the tested rule strategies on the index futures, as background facts only."""
    from app.signals.scan import scan
    from app.strategies.library import describe

    def get():
        out = []
        for s in describe():
            if s["market"] == "index_options" or not s.get("auto_scan", True):
                continue
            try:
                res = scan(s["id"], {}, [f"{u}-FUT" for u in UNDERLYINGS])
            except Exception as e:  # noqa: BLE001 - one strategy failing leaves the others
                log.info("nse agent: %s scan failed: %s", s["id"], e)
                continue
            for sig in res["signals"]:
                pl = sig["explanation"]["plan"]
                out.append({"strategy": s["name"], "underlying": sig["symbol"].removesuffix("-FUT"), "side": sig["side"],
                            "time_ist": dt.datetime.fromisoformat(str(sig["created_at"])).astimezone(IST).strftime("%H:%M"),
                            "entry": pl.get("entry"), "stop": pl.get("stop"), "target": pl.get("target"),
                            "grade": sig["explanation"].get("confidence")})
        return sorted(out, key=lambda x: x["time_ist"])[-10:]
    return _cached("signals", SIGNALS_SECONDS, get) or []


def gather(now: dt.datetime) -> tuple[dict, dict]:
    """Live bars for every underlying from the Kite-first feed: {u: {"5m": bars, ...}}, plus {u: extras}."""
    from app.market import feed, ticks
    socket_live = ticks.status().get("status") == "live"
    bars, extra = {}, {}
    for u in UNDERLYINGS:
        c5 = feed.candles(u, "5m")
        bars[u] = {"5m": c5.bars, "15m": feed.candles(u, "15m").bars, "1h": feed.candles(u, "1h").bars}
        fut = None
        if not c5.delayed:
            try:
                fut = feed.candles(resolve(f"{u}-FUT", now.astimezone(IST).date()).tradingsymbol, "5m", "1d").bars
            except Exception as e:  # noqa: BLE001 - no VWAP this look
                log.info("nse agent: %s futures bars unavailable: %s", u, e)
        last, at = _now_price(u, c5.delayed)
        extra[u] = {"source": c5.source, "delayed": c5.delayed, "socket_live": socket_live, "fut_m5": fut, "chain": _chain(u, now),
                    "last_price": last, "last_price_at": at}
    return bars, extra


def _now_price(u: str, delayed: bool) -> tuple[float | None, float | None]:
    """The index right now: the last tick while Kite's socket streams it, else Kite's quote call (one call a look). None on
    delayed (Yahoo) data: the look then uses the last 5-minute close and says how old it is."""
    import time

    from app.market import feed
    tick = feed.live_price(u)
    if tick is not None:
        return tick, time.time()
    if delayed:
        return None, None
    try:
        q = feed.quotes([u])
    except Exception as e:  # noqa: BLE001 - the 5-minute close stands in
        log.info("nse agent: no %s quote: %s", u, e)
        return None, None
    return (q[0].last, float(q[0].as_of or time.time())) if q else (None, None)


def facts_for(now: dt.datetime, bars: dict, extra: dict, vix: dict | None, signals: list[dict]) -> dict | None:
    markets = {u: snapshot.market(now, u, bars[u], source=extra[u]["source"], fut_m5=extra[u].get("fut_m5"),
                                  chain=extra[u].get("chain"), last_price=extra[u].get("last_price"),
                                  last_price_at=extra[u].get("last_price_at"))
               for u in bars}
    return snapshot.build(now, markets, vix=vix, rule_signals=signals, entry_end=ENTRY_END, flat_by=FLAT_BY)


def _restore(now: dt.datetime) -> None:
    """The last look of today from the database, so a backend restart does not count as the day's first look."""
    state["restored"] = True
    try:
        rows = db().select(TABLE, {"created_at": f"gte.{_iso(_day_start(now))}"}, order="created_at.desc", limit=1)
    except Exception:  # noqa: BLE001 - no history: the next look is the day's first
        return
    if rows and rows[0].get("facts"):
        state.update(last_facts=rows[0]["facts"], last_look=dt.datetime.fromisoformat(rows[0]["created_at"]))


# ---------------------------------------------------------------- one look

def think(now: dt.datetime | None = None, *, force: bool = False, data: tuple[dict, dict] | None = None,
          vix: dict | None = None, signals: list[dict] | None = None, call=chat_json) -> dict | None:
    """Look at the market if something happened (or if `force`). Returns the stored look, or None if it did not look.
    Tests pass `data` (bars and extras), `vix`, `signals` and a fake `call`."""
    now = now or _now()
    s = get_settings()
    with _lock:
        if not s.nse_agent_enabled:
            state.update(status="off: NSE_AGENT_ENABLED is false in backend/.env")
            return None
        if not s.llm_configured:
            state.update(status="off: no language model is set up in backend/.env")
            return None
        m = market_status(now)
        if not m.is_open:
            state.update(status=f"waiting: {m.reason or 'the market is closed'}")
            if force:
                raise AgentError(f"the market is closed ({m.reason or 'closed'}): there is nothing to trade")
            return None
        t = now.astimezone(IST).time()
        if t >= ENTRY_END:
            state.update(status=f"done for today: no new ideas after {ENTRY_END:%H:%M} (every trade is out by {FLAT_BY:%H:%M})")
            if force:
                raise AgentError(f"it is past {ENTRY_END:%H:%M}: no new trades today")
            return None
        if t < LOOK_START and not force:
            state.update(status=f"waiting: the first look is at {LOOK_START:%H:%M}, after the opening rush")
            return None
        if not force and control()["paused"]:
            state.update(status="paused by you: no automatic looks until you resume (Ask the agent now still works)")
            return None
        bars, extra = data if data is not None else gather(now)
        late = [u for u, x in extra.items() if x.get("delayed")]
        if late:
            state.update(status="waiting: no Kite login today, so prices are Yahoo's, about 15 minutes late: log in to Kite")
            if force:
                raise AgentError("prices are delayed (no Kite login today): log in to Kite on the Live page first")
            return None
        waiting = [u for u, x in extra.items() if x.get("socket_live") and x.get("source") != "kite_live"]
        if waiting and not force:      # the tick socket is up but has not ticked these yet (e.g. just after a restart)
            state.update(status=f"waiting: no live ticks for {', '.join(waiting)} yet (the Kite tick stream is connected)")
            return None
        facts = facts_for(now, bars, extra, vix if data is not None else _vix(),
                          signals if signals is not None else ([] if data is not None else _rule_signals()))
        if facts is None:
            state.update(status="waiting: no closed 5-minute bars today yet")
            if force:
                raise AgentError("there are no closed 5-minute bars today yet")
            return None
        age = max(m_["price"].get("bar_age_seconds", m_["price"]["age_seconds"]) for m_ in facts["markets"].values())
        if age > STALE_PRICE_SECONDS:
            mins = round(age / 60)
            state.update(status=f"waiting: the latest bar is {mins} minutes old (after a sleep or a network drop)")
            if force:
                raise AgentError(f"the latest bar is {mins} minutes old: wait for fresh prices, then ask again")
            return None
        if state["last_facts"] is None and not state.get("restored"):
            _restore(now)
        why = snapshot.triggers(state["last_facts"], facts, state["last_look"], now)
        if force:
            why = ["you asked the agent to look now"] + why
        if not why:
            state.update(status="watching: nothing new since the last look")
            return None
        fast = any(snapshot.important(w) for w in why)
        wait = s.nse_agent_fast_cooldown_minutes if fast else s.nse_agent_cooldown_minutes
        if not force and state["last_look"] and now - state["last_look"] < dt.timedelta(minutes=wait):
            state.update(status=f"watching: cooling down ({'an important trigger' if fast else 'routine triggers'}: "
                                f"one look every {wait} minutes)")
            return None
        used = looks_today(now)
        state["error"] = None
        limit = cap(now)
        if used >= limit and not force:                # a look you ask for is never refused for the allowance
            state.update(status=f"resting: today's {limit} looks are used (press +{MORE_STEP} looks, or Ask the agent now)",
                         looks_today=used)
            return None
        state.update(last_facts=facts, last_look=now)
        try:
            idea = _decide(now, facts, why, call)
        except AIError as e:
            state.update(status="error", error=str(e)[:300])
            log.warning("nse agent look failed: %s", e)
            if force:
                raise AgentError(str(e))
            return None
        state.update(status="watching", error=None, looks_today=used + 1)
        return idea


def _decide(now: dt.datetime, facts: dict, why: list[str], call) -> dict:
    facts = {**facts, "looked_because": why}
    started = time.monotonic()
    p = brain.strategist(facts, call)
    srcs = sorted({m["price"]["source"] for m in facts["markets"].values()})
    row = {"symbol": None, "price_source": ",".join(srcs), "triggers": why, "facts": facts, "proposal": p, "model": chat_model()}
    if p["decision"] != "trade" or p["side"] == "none" or p.get("underlying") in (None, "none"):
        row.update(kind="pass", state="passed")
        return db().insert(TABLE, row)[0]
    u = p["underlying"]
    row.update(kind="trade", symbol=u, side=p["side"], setup=p["setup"], stop=round(p["stop"], 2),
               target=round(p["target"], 2))
    bad = brain.rule_check(facts, p)
    if bad:
        row.update(state="vetoed", review={"by": "rules", "verdict": "reject", "concerns": bad,
                                           "summary": "The app's own checks turned this idea down."})
        if u in facts["markets"]:
            row["ref_price"] = facts["markets"][u]["price"]["last"]
            row["proposal"] = {**p, "plan": brain.plan(facts, p)}
    else:
        p = {**p, "plan": brain.plan(facts, p)}
        r = brain.reviewer(facts, p, call)
        row.update(ref_price=p["plan"]["entry"], proposal=p, review={"by": "reviewer", **r},
                   state="vetoed" if r["verdict"] == "reject" else "new")
    # the idea's 10 minutes start when it appears on the page, not when the look began: the two model calls take a minute
    # or two, and that time is not yours to lose
    shown = now + dt.timedelta(seconds=time.monotonic() - started)
    row["expires_at"] = _iso(shown + dt.timedelta(minutes=IDEA_MINUTES))
    stored = db().insert(TABLE, row)[0]
    log.info("nse agent idea %s %s (%s)", p["side"], u, stored["state"])
    return stored


# ---------------------------------------------------------------- ideas

def expire(now: dt.datetime | None = None) -> int:
    now = now or _now()
    d = db()
    old = d.select(TABLE, {"state": eq("new"), "expires_at": f"lt.{_iso(now)}"})
    for r in old:
        d.update(TABLE, {"id": eq(r["id"])}, {"state": "expired"})
    return len(old)


def recent(limit: int = 40) -> list[dict]:
    rows = db().select(TABLE, {}, order="created_at.desc", limit=limit)
    for r in rows:
        r.pop("facts", None)                 # large; the page asks for one idea's facts when you open it
    return rows


def get(idea_id: str) -> dict | None:
    rows = db().select(TABLE, {"id": eq(idea_id)})
    return rows[0] if rows else None


def _live_index(u: str) -> float | None:
    from app.paper import service
    return service.last_price(u)


def ticket(user_id: str, email: str | None, idea_id: str, kind: str, now: dt.datetime | None = None,
           price_now=None) -> dict:
    """An idea -> an ordinary paper ticket, priced now: the index future (levels moved by the basis) or the at-the-money
    option (bought, exited when the index crosses the idea's stop or target). Refused if the idea is not live or the
    index has moved on. The risk engine sizes and checks it; you still confirm it."""
    from app.paper import service
    from app.signals import fno_plan
    now = now or _now()
    if kind not in ("future", "option"):
        raise AgentError("a ticket is for the future or the option")
    idea = get(idea_id)
    if not idea or idea["kind"] != "trade":
        raise AgentError("no such trade idea")
    if idea["state"] == "vetoed":
        raise AgentError("this idea was turned down by the checks: it cannot become a ticket")
    if idea["state"] != "new" or (idea.get("expires_at") and idea["expires_at"] < _iso(now)):
        raise AgentError(f"this idea has expired: ideas last {IDEA_MINUTES} minutes")
    if now.astimezone(IST).time() >= ENTRY_END:
        raise AgentError(f"it is past {ENTRY_END:%H:%M}: no new trades today")
    u, side = idea["symbol"], idea["side"]
    ref, stop, target = float(idea["ref_price"]), float(idea["stop"]), float(idea["target"])
    last = (price_now or _live_index)(u)
    if last is None:
        raise AgentError(f"no {u} price right now")
    risk = abs(ref - stop)
    moved = last - ref
    if risk and abs(moved) > MAX_DRIFT_R * risk:
        raise AgentError(f"{u} has moved {moved:+.2f} points since the idea ({last:,.2f} now against {ref:,.2f}), more than "
                         f"{MAX_DRIFT_R:g} of its {risk:.2f}-point risk: the idea no longer fits")
    why = "; ".join((idea.get("proposal") or {}).get("why") or [])[:300]
    extra = {"idea_id": idea_id, "strategy": "nse_agent", "agent": {"setup": idea.get("setup"), "why": why,
                                                                    "confidence": CONFIDENCE}}
    try:
        if kind == "future":
            return service.propose(user_id, email, symbol=f"{u}-FUT", side=side, stop=stop, target=target,
                                   source="agent", extra=extra)
        opt = fno_plan._option(u, side, stop, target, None, now.astimezone(IST))
    except service.PaperError as e:
        raise AgentError(str(e))
    except Exception as e:  # noqa: BLE001 - the chain or the contract could not be read
        raise AgentError(f"the option could not be priced: {e}")
    if opt.get("setup_failed"):
        raise AgentError(f"{u} is already beyond the idea's stop: the setup has failed")
    t = opt["ticket"]
    try:
        out = service.propose_structure(user_id, email, underlying=u, template=t["template"], params=t["params"],
                                        expiry=dt.date.fromisoformat(t["expiry"]), exit_overrides=t["exits"],
                                        source="agent", extra=extra)
    except service.PaperError as e:
        raise AgentError(str(e))
    return {**out, "option_warnings": opt.get("warnings") or []}


# ---------------------------------------------------------------- scorekeeper

def _cost_points(u: str, ref: float, made: dt.datetime) -> float:
    """Round-trip charges of one futures lot, in index points, plus slippage on both sides."""
    inst = resolve(f"{u}-FUT", made.astimezone(IST).date())
    q = inst.lot_size
    return inst.charges(ref * q, ref * q).total / q + 2 * SLIPPAGE_POINTS.get(u, 1.0)


def outcome(idea: dict, bars: list, now: dt.datetime) -> dict | None:
    """What the idea would have done if taken at its index level when it was made: the stop, the target or the 15:15 exit,
    on 5-minute index bars (stop first when a bar touches both), less one futures lot's charges and slippage. None while
    it is still running."""
    made = dt.datetime.fromisoformat(idea["created_at"])
    flat = dt.datetime.combine(made.astimezone(IST).date(), FLAT_BY, IST)
    long = idea["side"] == "buy"
    sign = 1 if long else -1
    ref, stop, target = float(idea["ref_price"]), float(idea["stop"]), float(idea["target"])
    risk = abs(ref - stop)
    exit_px = reason = at = None
    for b in bars:
        if not b.complete or b.t < made.timestamp():
            continue
        if b.t + 300 > flat.timestamp():
            exit_px, reason, at = b.o, "15:15 exit", b.t
            break
        if (b.l <= stop) if long else (b.h >= stop):
            exit_px, reason, at = stop, "stop", b.t
            break
        if (b.h >= target) if long else (b.l <= target):
            exit_px, reason, at = target, "target", b.t
            break
    if exit_px is None:
        if now > flat + dt.timedelta(hours=36):
            return {"status": "no prices", "note": "no bars came in to judge it"}
        return None
    cost = _cost_points(idea["symbol"], ref, made)
    r = (sign * (exit_px - ref) - cost) / risk if risk else 0.0
    return {"status": "done", "exit": round(exit_px, 2), "reason": reason, "r": round(r, 2),
            "cost_points": round(cost, 2), "exit_at": dt.datetime.fromtimestamp(at, dt.timezone.utc).isoformat()}


def score(now: dt.datetime | None = None, bars_for=None) -> int:
    """Fill in outcomes for trade ideas that have finished. Returns how many it filled."""
    now = now or _now()
    d = db()
    rows = [r for r in d.select(TABLE, {"kind": eq("trade"), "outcome": "is.null"})
            if r.get("stop") is not None and r.get("ref_price") is not None]
    done = 0
    cache: dict = {}
    for r in rows:
        u = r["symbol"]
        if u not in cache:
            if bars_for:
                cache[u] = bars_for(u)
            else:
                from app.market import feed
                cache[u] = feed.candles(u, "5m").bars
        o = outcome(r, cache[u], now)
        if o is not None:
            d.update(TABLE, {"id": eq(r["id"])}, {"outcome": o})
            done += 1
    return done


def _group(rows: list[dict]) -> dict:
    rs = [r["outcome"]["r"] for r in rows if (r.get("outcome") or {}).get("status") == "done"]
    if not rs:
        return {"ideas": len(rows), "judged": 0}
    return {"ideas": len(rows), "judged": len(rs), "avg_r": round(sum(rs) / len(rs), 2),
            "win_rate": round(sum(1 for x in rs if x > 0) / len(rs), 2), "total_r": round(sum(rs), 2)}


def record(taken_ids: set[str] | None = None) -> dict:
    """The agent's forward record, the only evidence it has. Grouped by what the checks said, and by what you did."""
    rows = db().select(TABLE, {"kind": eq("trade")}, order="created_at.desc", limit=1000)
    looks = db().select(TABLE, {}, columns="id", limit=5000)
    taken_ids = taken_ids or set()
    return {
        "looks": len(looks),
        "all": _group(rows),
        "passed_checks": _group([r for r in rows if r["state"] != "vetoed"]),
        "vetoed": _group([r for r in rows if r["state"] == "vetoed"]),
        "you_took": _group([r for r in rows if r["id"] in taken_ids]),
        "by_underlying": {u: _group([r for r in rows if r.get("symbol") == u]) for u in UNDERLYINGS},
        "note": "R is measured on the index as if each idea were taken at its level when made, less one futures lot's "
                "charges and slippage. A few dozen ideas say little: luck alone moves the average by several tenths of an R.",
    }


# ---------------------------------------------------------------- background loop

class AgentLoop:
    """Every 30 s: expire old ideas, score finished ones, and look at the market if something happened."""

    def __init__(self, every: float = 30.0):
        self.every, self._stop = every, threading.Event()
        self.thread: threading.Thread | None = None
        self._last_score = 0.0

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, daemon=True, name="nse-agent-loop")
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                now = _now()
                expire(now)
                if time.monotonic() - self._last_score > 300:
                    score(now)
                    self._last_score = time.monotonic()
                think(now)
            except Exception as e:  # noqa: BLE001 - keep watching; say why on the page
                msg = str(e)[:300]
                if msg != state.get("error"):
                    log.warning("nse agent loop failed: %s", msg)
                state.update(status="error", error=msg)
            self._stop.wait(self.every)
