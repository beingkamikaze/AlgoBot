"""Global paper trading in dollars (XAUUSD first): account, tickets, your confirmation, fills, exits and the kill switch.

Flow (assisted, like NSE): ticket -> risk check -> you confirm -> working -> filled -> open trade watched for its stop,
target and flat-by time -> closed. Nothing here talks to a broker (plan phase X8).

A trade is priced from one source for its whole life: real spot (Twelve Data) when the key is set, otherwise COMEX
futures (`GC=F`), labelled as such. Both give mid prices, so the bid and ask use an assumed spread (`costs.DEFAULT_SPREAD`).
Kept apart from the NSE tables: `global_accounts`, `global_limits`, `global_orders`, `global_trades` (migration 0006).
"""

from __future__ import annotations

import datetime as dt
import logging
import threading
import time
from dataclasses import dataclass

from app.db import db, eq
from app.global_markets import journal, macro, news, rulebook, signals
from app.global_markets import paper_sim as sim
from app.global_markets.clock import IST, day_window, market_status, session_bounds, trading_day
from app.global_markets.costs import DEFAULT_SPREAD, CostModel
from app.global_markets.data import feed
from app.global_markets.instruments import resolve
from app.global_markets.risk import (AccountState, Limits, OpenPosition, OrderRequest, PriceInfo, check, is_hard,
                                     max_lots, money)

log = logging.getLogger("global.paper")
COSTS = CostModel()
QUOTES = sim.Quotes(spread=DEFAULT_SPREAD, slippage=COSTS.slippage)


def entry_buffer() -> float:
    """Dollars beyond the ask (a long) or bid (a short) that the entry limit sits, so it still fills when price ticks a little
    against you (GLOBAL_ENTRY_BUFFER; $0.30 until 3 Dec 2026, then $1.00 at the user's choice after a limit missed by 54 cents).
    It is the order's real limit: a broker would fill it too, and the risk check judges the trade at that price."""
    from app.config import get_settings
    return float(get_settings().global_entry_buffer)


EXPIRE_SECONDS = 10 * 60
PLANNED_SECONDS = 60 * 60       # an entry planned ahead (buy-stop / buy-limit from an agent idea) waits this long
STARTING_CAPITAL = 10_000.0      # dollars: about your NSE paper capital
TICKET_MINUTES = 15             # an unconfirmed ticket expires: its price has moved on
STALE_EXIT_SECONDS = 45 * 60    # no bars for this long after flat-by, with the market shut: close at the last price
QUOTE_MAX_AGE = 15             # seconds: a paper close fills at once only on a price this fresh
_lock = threading.RLock()


class PaperError(Exception):
    pass


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(t: dt.datetime | int | float) -> str:
    if isinstance(t, (int, float)):
        t = dt.datetime.fromtimestamp(t, dt.timezone.utc)
    return t.astimezone(dt.timezone.utc).isoformat()


listeners: list = []           # called as fn(kind, user_id, data) for "filled", "closed" and "expired" (Telegram registers here)


def _tell(kind: str, user_id: str, data: dict) -> None:
    for fn in listeners:
        try:
            fn(kind, user_id, data)
        except Exception as e:  # noqa: BLE001 - trading never waits on a notification
            log.warning("paper listener failed: %s", e)


def audit(user_id: str | None, action: str, detail: dict, actor: str = "user") -> None:
    try:
        db().insert("audit_log", {"user_id": user_id, "actor": actor, "action": f"global_{action}", "detail": detail})
    except Exception as e:  # noqa: BLE001 - the audit log must never break trading
        log.warning("audit log failed: %s", e)


# ---------------------------------------------------------------- prices

def bars(symbol: str, source: str) -> list:
    """1-minute bars from one source (cached by the feed, so the loop and the chart share Twelve Data calls)."""
    return feed.series(symbol, "1m", source).bars


def live_price_info(symbol: str, source: str, now: dt.datetime | None = None) -> PriceInfo:
    """The price a ticket, its confirm, the drift check and the "If you enter now" line go by: for spot, GoldAPI's stream or
    Twelve Data's latest price at most a minute old (`feed.watch_quote`); otherwise the last 1-minute close. 3 Dec 2026: a
    ticket refused ten times for drift was allowed on a 1-minute close 95 seconds old, while the market was $3 lower."""
    if source == "spot":
        try:
            q = feed.watch_quote(symbol)
        except Exception as e:  # noqa: BLE001 - the bars still give a price
            log.info("no live %s quote: %s", symbol, e)
            q = None
        if q is not None:
            return PriceInfo(q.price, max(0.0, (now or _now()).timestamp() - q.at), source)
    return price_info(symbol, source, now)


def price_info(symbol: str, source: str, now: dt.datetime | None = None) -> PriceInfo:
    try:
        bs = [b for b in bars(symbol, source) if b.complete]
    except Exception as e:  # noqa: BLE001 - no price is a reason on the ticket, not a crash
        log.warning("no %s price for %s: %s", source, symbol, e)
        bs = []
    if not bs:
        return PriceInfo(None, None, source)
    now_s = (now or _now()).timestamp()
    return PriceInfo(bs[-1].c, max(0.0, now_s - (bs[-1].t + 60)), source)


def _headlines(symbol: str) -> list[dict]:
    try:
        return news.headlines(symbol)["headlines"]
    except Exception:  # noqa: BLE001 - a card without headlines is still a card
        return []


def _from_signal(signal: dict | None) -> dict:
    """The strategy name and its fixed-rule confidence, when a ticket comes from a live signal."""
    if not signal:
        return {}
    card = (signal.get("explanation") or {}).get("card") or {}
    return {"strategy": card.get("source") or signal["strategy_id"], "confidence": card.get("confidence")}


def _from_idea(idea: dict) -> dict:
    """An agent idea: named as untested, graded low (see `agent/desk.py`)."""
    from app.global_markets.agent.desk import card_source
    return card_source(idea)


def on_trade_closed(trade_id: str) -> None:
    """Write the trade's post-mortem in the background (replaced in tests)."""
    journal.schedule(trade_id)


def _flat_by_dt(now: dt.datetime, lim: Limits) -> dt.datetime | None:
    w = day_window(trading_day(now), lim.window())
    return w.flat_by if w else None


def _with_releases(v: dict, now: dt.datetime, lim: Limits) -> dict:
    """Add US release warnings (CPI, jobs, Fed) to a verdict. They warn; they never block."""
    extra = [w for w in macro.warnings_for(now, _flat_by_dt(now, lim)) if w not in v.get("warnings", [])]
    return {**v, "warnings": extra + list(v.get("warnings", []))} if extra else v


# ---------------------------------------------------------------- account

def _leverage_of(user_id: str) -> float:
    """1 for your own paper account (no leverage); the autopilot account's modelled broker leverage (3 Dec 2026)."""
    try:
        from app.autopilot import config
        return config.leverage() if config.user_id() == user_id else 1.0
    except Exception:  # noqa: BLE001 - no autopilot set up: no leverage
        return 1.0


def ensure_account(user_id: str) -> tuple[dict, dict]:
    d = db()
    acct = d.select("global_accounts", {"user_id": eq(user_id)})
    if not acct:
        acct = d.insert("global_accounts", {"user_id": user_id, "currency": "USD", "starting_capital": STARTING_CAPITAL},
                        upsert_on="user_id")
    lim = d.select("global_limits", {"user_id": eq(user_id)})
    if not lim:
        lim = d.insert("global_limits", {"user_id": user_id}, upsert_on="user_id")
    return acct[0], lim[0]


def _day_start(day: dt.date) -> str:
    bounds = session_bounds(day)
    start = bounds[0] if bounds else dt.datetime.combine(day, dt.time(0, 0), dt.timezone.utc)
    return _iso(start)


def account_state(user_id: str, account: dict, now: dt.datetime | None = None) -> tuple[AccountState, dict]:
    now = now or _now()
    d = db()
    trades = d.select("global_trades", {"user_id": eq(user_id), "mode": "in.(paper,demo)"}, order="entry_ts")
    working = d.select("global_orders", {"user_id": eq(user_id), "state": eq("working")})
    day = trading_day(now)
    month = day.strftime("%Y-%m")
    closed = [t for t in trades if t.get("exit_ts")]
    open_ = [t for t in trades if not t.get("exit_ts")]
    today = sorted((t for t in closed if t.get("trading_day") == day.isoformat()), key=lambda t: t.get("exit_ts"))
    streak = 0
    for t in reversed(today):
        if float(t["net_pnl"] or 0) < 0:
            streak += 1
        else:
            break
    entries = [o for o in working if o["leg"] == "entry"]
    kill = d.select("risk_events", {"user_id": eq(user_id), "kind": eq("global_kill_switch"), "ts": f"gte.{_day_start(day)}"},
                    limit=1)
    st = AccountState(
        leverage=float(account.get("leverage") or _leverage_of(user_id)),
        capital=round(float(account.get("starting_capital") or 0) + sum(float(t["net_pnl"] or 0) for t in closed), 2),
        open_positions=[OpenPosition(t["symbol"], t["side"], float(t["units"]), float(t["entry"]),
                                     float((t["entry_context"] or {}).get("stop") or t["entry"])) for t in open_],
        working_value=round(sum(float(o["params"]["units"]) * float(o["params"]["limit"]) for o in entries), 2),
        entries_today=sum(1 for t in trades if t.get("trading_day") == day.isoformat()) + len(entries),
        realized_today=round(sum(float(t["net_pnl"] or 0) for t in today), 2),
        realized_week=round(sum(float(t["net_pnl"] or 0) for t in closed if t.get("trading_day")
                                and dt.date.fromisoformat(t["trading_day"]).isocalendar()[:2] == day.isocalendar()[:2]), 2),
        realized_month=round(sum(float(t["net_pnl"] or 0) for t in closed if (t.get("trading_day") or "").startswith(month)), 2),
        consecutive_losses=streak,
        kill_switch=bool(kill),
    )
    return st, {"trades": trades, "working": working}


# ---------------------------------------------------------------- tickets

def idea_estimate(idea: dict, limits_row: dict | None) -> dict | None:
    """What an agent idea would risk and make if you took it now at the price it saw, sized the way the ticket would be: the
    most lots inside your max loss per trade and position cap, after slippage and commission. The ticket prices it again."""
    if idea.get("kind") != "trade" or idea.get("stop") is None or idea.get("target") is None:
        return None
    inst, lim = resolve(idea.get("symbol") or "XAUUSD"), Limits.from_row(limits_row or {})
    long = idea["side"] == "buy"
    plan_ = planned_entry(idea)
    entry = inst.round_price(plan_[1], up=long) if plan_ else \
        inst.round_price(float(idea["ref_price"]) + (QUOTES.half + entry_buffer()) * (1 if long else -1), up=long)
    stop, target = float(idea["stop"]), float(idea["target"])
    if not (stop < entry < target if long else target < entry < stop):
        return {"lots": 0.0, "note": "the entry would already be past the stop or target"}
    lots = max_lots(inst, entry, stop, lim, COSTS)
    if lots <= 0:
        return {"lots": 0.0, "note": f"the stop is too far for your max loss of ${lim.max_loss_per_trade:,.2f}: even the "
                                     "smallest lot would lose more"}
    m = money(inst, lots, entry, stop, target, COSTS)
    out = {"lots": lots, "entry": entry, "loss_at_stop": m["loss_at_stop"], "gain_at_target": m["gain_at_target"],
           "costs": m["costs"], "max_loss_limit": lim.max_loss_per_trade}
    note = _outside_window(idea.get("created_at"), lim)
    return {**out, "window_note": note} if note else out


def _outside_window(made: str | None, lim: Limits) -> str | None:
    """Ideas from the Asian session come before most people's entry window: say what taking one means."""
    if not made:
        return None
    t = dt.datetime.fromisoformat(made)
    w = day_window(trading_day(t), lim.window())
    if w is None or t >= w.entry_start:
        return None
    return (f"made before your entry window opens ({w.entry_start.astimezone(IST):%H:%M} IST): its ticket is blocked by that "
            "rule, and on paper you can only take it with an override on the app, recorded as rules not followed")


def ticket_from_signal(user_id: str, signal_id: str) -> dict:
    """Turn a live signal into a paper ticket: the strategy's stop and its target in R from the ticket's own entry. It still
    needs the risk check and your confirmation. Used by the Signals page and Telegram."""
    rows = db().select("global_signals", {"id": eq(signal_id)})
    if not rows:
        raise PaperError("no such signal")
    s = rows[0]
    if s["state"] != "new":
        raise PaperError("this signal has expired: the moment it was tested for has passed")
    e = s.get("explanation") or {}
    return propose(user_id, symbol=s["symbol"], side=s["side"], stop=float(s["stop"]), target_r=float(s["target_r"]),
                   why=e.get("rule") or "", signal=s)


def signal_estimate(signal: dict, limits_row: dict | None) -> dict | None:
    """The same for a live strategy signal. Its ticket puts the target `target_r` times the risk from the ticket's own
    entry, so the estimate does too."""
    if signal.get("stop") is None or signal.get("target_r") is None:
        return None
    inst, long = resolve(signal.get("symbol") or "XAUUSD"), signal["side"] == "buy"
    entry = inst.round_price(float(signal["ref_price"]) + (QUOTES.half + entry_buffer()) * (1 if long else -1), up=long)
    risk = abs(entry - float(signal["stop"]))
    target = entry + float(signal["target_r"]) * risk * (1 if long else -1)
    return idea_estimate({"kind": "trade", "symbol": signal.get("symbol"), "side": signal["side"],
                          "ref_price": signal["ref_price"], "stop": signal["stop"], "target": round(target, 2)}, limits_row)


IDEA_MIN_REWARD_RISK = 1.5      # the agent's own floor (agent/brain.py MIN_REWARD_RISK): an idea's ticket keeps it


def max_entry(side: str, stop: float, target: float, min_rr: float = IDEA_MIN_REWARD_RISK) -> float:
    """The worst entry at which the target still pays `min_rr` times the risk to the stop, with the stop and target left
    where they are: |target - e| = min_rr * |e - stop|, the same formula for a buy and a sell."""
    return (target + min_rr * stop) / (1 + min_rr)


def planned_entry(idea: dict) -> tuple[str, float] | None:
    """("stop" | "limit", price) when the agent planned the entry ahead (3 Dec 2026), else None."""
    p = idea.get("proposal") or {}
    kind, price = p.get("entry") or idea.get("entry"), p.get("entry_price") or idea.get("entry_price")
    return (kind, float(price)) if kind in ("stop", "limit") and price else None


IDEA_MIN_STOP_TYPICAL = 0.8      # the agent's own nearest stop (agent/brain.py STOP_ATR[0]), in typical 5-minute moves


def idea_failed(idea: dict, bars: list | None = None, m5: list | None = None) -> str | None:
    """Why an idea has already failed since it appeared, or None: its stop was reached (on the bid for a buy, the ask for a
    sell, as a paper stop is), or a 5-minute close went beyond its "wrong if" price. Closed bars only."""
    made = dt.datetime.fromisoformat(idea["created_at"]).timestamp() if idea.get("created_at") else None
    if made is None:
        return None
    long, stop = idea["side"] == "buy", float(idea["stop"])
    for b in bars or []:
        if b.complete and b.t + 60 > made and ((b.l - QUOTES.half <= stop) if long else (b.h + QUOTES.half >= stop)):
            return f"its stop was reached at {dt.datetime.fromtimestamp(b.t, IST).strftime('%H:%M')} IST"
    level = idea.get("wrong_if_level")
    if level:
        for b in m5 or []:
            if b.complete and b.t + 300 > made and ((b.c < float(level)) if long else (b.c > float(level))):
                at = dt.datetime.fromtimestamp(b.t + 300, IST).strftime("%H:%M")
                return f"a 5-minute close ({b.c:,.2f} at {at} IST) went {'below' if long else 'above'} its wrong-if price {float(level):,.2f}"
    return None


def idea_now(idea: dict, limits_row: dict | None, last: float | None, age_seconds: float | None = None, *,
             bars: list | None = None, m5: list | None = None, typical: float | None = None) -> dict | None:
    """An agent idea if you entered at the price right now, on the agent's own stop and target (3 Dec 2026, the user's
    request: not to miss a move over a dollar or two, without the agent thinking again or its levels moving). Every dollar
    of a late entry comes off the reward and adds to the risk; `max_entry` is the most you can pay before the reward falls
    under 1.5 times the risk, and an idea's ticket is capped there."""
    if idea.get("kind") != "trade" or idea.get("stop") is None or idea.get("target") is None or last is None:
        return None
    inst, lim = resolve(idea.get("symbol") or "XAUUSD"), Limits.from_row(limits_row or {})
    long = idea["side"] == "buy"
    stop, target, ref = float(idea["stop"]), float(idea["target"]), float(idea["ref_price"])
    entry = round(last + QUOTES.half if long else last - QUOTES.half, 2)          # the ask for a buy, the bid for a sell
    cap = inst.round_price(max_entry(idea["side"], stop, target), up=not long)

    def rr(e: float) -> float | None:
        risk, reward = (e - stop, target - e) if long else (stop - e, e - target)
        return round(reward / risk, 2) if risk > 0 and reward > 0 else None

    plan_ = planned_entry(idea)
    if plan_:                     # a planned entry: nothing to chase; it waits for price to come to it
        kind, trig = plan_
        failed = idea_failed(idea, bars, m5)
        reached = kind == "stop" and ((entry >= trig) if long else (entry <= trig))
        out = {"price": round(last, 2), "price_age_seconds": round(age_seconds) if age_seconds is not None else None,
               "entry": entry, "planned": kind, "trigger": round(trig, 2), "distance": round(abs(trig - entry), 2),
               "reward_risk": rr(trig), "reward_risk_seen": rr(trig), "max_entry": cap, "failed": failed, "reached": reached,
               "worth_it": not failed and not reached, "min_reward_risk": IDEA_MIN_REWARD_RISK, "too_close": False}
        if out["worth_it"]:
            lots = max_lots(inst, trig, stop, lim, COSTS)
            if lots > 0:
                m = money(inst, lots, trig, stop, target, COSTS)
                out.update(limit=round(trig, 2), lots=lots, loss_at_stop=m["loss_at_stop"], gain_at_target=m["gain_at_target"])
        return out
    out = {"price": round(last, 2), "price_age_seconds": round(age_seconds) if age_seconds is not None else None,
           "entry": entry, "reward_risk": rr(entry), "reward_risk_seen": rr(ref + QUOTES.half if long else ref - QUOTES.half),
           "max_entry": cap,
           "worth_it": entry <= cap if long else entry >= cap, "min_reward_risk": IDEA_MIN_REWARD_RISK}
    # 3 Dec 2026: an idea stopped out at 15:58 still showed "worth it" (reward 8.55 times a $3.65 risk) a minute later
    failed = idea_failed(idea, bars, m5)
    risk_now = (entry - stop) if long else (stop - entry)
    near = typical is not None and risk_now < IDEA_MIN_STOP_TYPICAL * typical
    out.update(failed=failed, too_close=bool(near and not failed), stop_distance=round(risk_now, 2),
               min_stop_distance=round(IDEA_MIN_STOP_TYPICAL * typical, 2) if typical else None)
    if failed or near:
        out["worth_it"] = False
    if out["worth_it"]:
        limit = min(inst.round_price(entry + entry_buffer(), up=True), cap) if long else \
            max(inst.round_price(entry - entry_buffer(), up=False), cap)
        lots = max_lots(inst, limit, stop, lim, COSTS)
        if lots > 0:
            m = money(inst, lots, limit, stop, target, COSTS)
            out.update(limit=limit, lots=lots, loss_at_stop=m["loss_at_stop"], gain_at_target=m["gain_at_target"])
    return out


def _waiting_twin(d, user_id: str, params: dict) -> dict | None:
    since = _iso(_now() - dt.timedelta(minutes=TICKET_MINUTES))
    for o in d.select("global_orders", {"user_id": eq(user_id), "state": eq("proposed"), "created_at": f"gte.{since}"}):
        if all(o["params"].get(k) == params.get(k) for k in ("symbol", "side", "stop", "target", "lots", "source")):
            return o
    return None


def propose(user_id: str, *, symbol: str, side: str, stop: float, target: float | None = None, lots: float | None = None,
            why: str = "", now: dt.datetime | None = None, target_r: float | None = None, signal: dict | None = None,
            idea: dict | None = None, cap: float | None = None, planned: dict | None = None) -> dict:
    """Make a ticket: price, size and the risk verdict. Nothing is placed until approve().

    `cap` is the most a buy may pay (the least a sell may take): an agent idea's `max_entry`. The limit is never past it,
    and the ticket is refused when the ask (bid) is already beyond it.

    `target_r` sets the target from the ticket's own entry (a strategy's "2R"); `signal` is the live signal it came from;
    `idea` is the gold agent's idea it came from (graded low: untested)."""
    if side not in ("buy", "sell"):
        raise PaperError("side must be buy or sell")
    try:
        inst = resolve(symbol)
    except ValueError as e:
        raise PaperError(str(e))
    now = now or _now()
    with _lock:
        acct, lim_row = ensure_account(user_id)
        lim = Limits.from_row(lim_row)
        st, _ = account_state(user_id, acct, now)
        source = feed.default_source()
        px = live_price_info(inst.symbol, source, now)
        if px.last is None:
            raise PaperError(f"no {source} price for {inst.symbol} right now")
        long = side == "buy"
        limit = inst.round_price(px.last + (QUOTES.half + entry_buffer()) * (1 if long else -1), up=long)
        quote = px.last + QUOTES.half if long else px.last - QUOTES.half
        if planned:
            # an entry planned ahead (3 Dec 2026): {"type": "stop" | "limit", "price": p}. A stop order waits for price to
            # come up to it (a buy) and a limit for price to come back to it; either waits up to PLANNED_SECONDS
            trig = inst.round_price(float(planned["price"]), up=long)
            if planned["type"] == "stop" and ((quote >= trig) if long else (quote <= trig)):
                raise PaperError(f"price has already reached the planned entry ({trig:,.2f}; the {'ask' if long else 'bid'} "
                                 f"is {quote:,.2f}): the order is no longer needed, and buying now would be a late entry")
            if cap is not None and ((trig > cap) if long else (trig < cap)):
                raise PaperError(f"the planned entry {trig:,.2f} is beyond the most this idea is worth ({cap:,.2f})")
            limit = trig
        elif cap is not None:
            if (quote > cap) if long else (quote < cap):
                raise PaperError(f"price has run past the most this idea is worth: the {'ask' if long else 'bid'} is "
                                 f"{quote:,.2f}, and beyond {cap:,.2f} the target pays less than {IDEA_MIN_REWARD_RISK:g} "
                                 "times the risk to the agent's stop")
            limit = min(limit, cap) if long else max(limit, cap)
        stop = inst.round_price(float(stop), up=not long)
        if target_r is not None:
            target = limit + target_r * (limit - stop)
        target = inst.round_price(float(target), up=not long) if target is not None else None
        sized = lots is None
        if sized:
            lots = max_lots(inst, limit, stop, lim, COSTS) if (stop < limit if long else stop > limit) else 0.0
        lots = round(float(lots), 8)
        if lots <= 0:
            v = {"verdict": "BLOCK", "reasons": ["the stop is too far for your max loss per trade: even "
                                                 f"{inst.min_lot:g} lot would lose more"] if sized else ["lots must be above zero"],
                 "warnings": [], "numbers": {}, "hard": [], "overridable": False}
        else:
            v = check(OrderRequest(inst, side, lots, limit, stop, target, planned=bool(planned)), lim, st, now, px, COSTS).to_dict()
        v = _with_releases(v, now, lim)
        params = {"symbol": inst.symbol, "side": side, "lots": lots, "units": inst.units(lots), "type": "LIMIT", "limit": limit,
                  "stop": stop, "target": target, "leg": "entry", "source": source, "last_price": px.last,
                  "price_age_seconds": round(px.age_seconds or 0), "spread": QUOTES.spread, "slippage": QUOTES.slippage,
                  "sized_by_app": sized, "why": why.strip()[:300]}
        if planned:
            params.update(type="STOP" if planned["type"] == "stop" else "LIMIT", planned=planned["type"], trigger=limit,
                          max_fill=cap, expire_seconds=int(planned.get("expire_seconds") or PLANNED_SECONDS))
        if signal:
            params["signal_id"] = signal["id"]
        if idea:
            params["idea_id"] = idea["id"]
        d = db()
        same = _waiting_twin(d, user_id, params)
        if same:
            return same
        try:
            params["card"] = signals.card(
                symbol=inst.symbol, side=side, lots=lots, units=inst.units(lots), limit=limit, stop=stop, target=target,
                why=why, max_loss=(v.get("numbers") or {}).get("max_loss"), source=source, bars=bars(inst.symbol, source),
                history=feed.series(inst.symbol, "5m", source).bars,
                now=now, flat_by=_flat_by_dt(now, lim), headlines=_headlines(inst.symbol), warnings=v.get("warnings"),
                **(_from_idea(idea) if idea else _from_signal(signal)))
        except Exception as e:  # noqa: BLE001 - the ticket stands without its card; the card says why it is missing
            log.warning("why card failed: %s", e)
            params["card"] = {"title": f"{'Buy' if side == 'buy' else 'Sell'} {inst.symbol}", "why": why.strip(),
                              "error": "the card could not be built from the latest bars"}
        o = d.insert("global_orders", {"user_id": user_id, "symbol": inst.symbol, "side": side, "lots": lots, "leg": "entry",
                                       "state": "proposed", "params": params, "risk_verdict": v})[0]
        audit(user_id, "propose", {"order_id": o["id"], "verdict": v["verdict"], "lots": lots, "limit": limit, "stop": stop})
        return o


def approve(user_id: str, order_id: str, override: bool = False, reason: str = "", now: dt.datetime | None = None) -> dict:
    """Your confirmation. The risk check runs again on a fresh price. `override` (paper only) takes a ticket blocked by one
    of YOUR limits; hard blocks are never lifted. It is recorded as rules not followed and still counts toward your losses."""
    now = now or _now()
    with _lock:
        d = db()
        rows = d.select("global_orders", {"id": eq(order_id), "user_id": eq(user_id)})
        if not rows:
            raise PaperError("no such order")
        o = rows[0]
        if o["state"] != "proposed":
            raise PaperError(f"this order is {o['state']}, not waiting for your confirmation")
        p = o["params"]
        acct, lim_row = ensure_account(user_id)
        to_mt5 = acct.get("route") == "mt5_demo"
        if to_mt5 and p.get("planned"):
            raise PaperError("a planned entry (stop or limit at a price ahead) is for the simulator only for now: switch "
                             "confirmed tickets back to Paper to use it")
        if to_mt5 and override:
            raise PaperError("a risk override is for the simulator only: confirmed tickets go to MT5 demo, which needs a "
                             "PASS. Switch them back to Paper to override")
        st, _ = account_state(user_id, acct, now)
        px = live_price_info(p["symbol"], p["source"], now)
        v = check(OrderRequest(resolve(p["symbol"]), p["side"], float(p["lots"]), float(p["limit"]), float(p["stop"]),
                               float(p["target"]) if p.get("target") is not None else None, planned=bool(p.get("planned"))),
                  Limits.from_row(lim_row), st, now, px, COSTS).to_dict()
        v = _with_releases(v, now, Limits.from_row(lim_row))
        if v["verdict"] != "PASS":
            hard = [r for r in v["reasons"] if is_hard(r)]
            if override and hard:
                raise PaperError("cannot take this even on paper: " + "; ".join(hard))
            if not override:
                out = d.update("global_orders", {"id": eq(order_id)}, {"state": "rejected", "risk_verdict": v, "updated_at": _iso(now)})
                audit(user_id, "blocked_at_approval", {"order_id": order_id, "reasons": v["reasons"]}, actor="system")
                return out[0]
            p = {**p, "override": {"reasons": v["reasons"], "note": reason.strip()[:300], "at": _iso(now)}}
            v = {**v, "overridden": True}
            audit(user_id, "risk_override", {"order_id": order_id, "reasons": v["reasons"], "note": reason.strip()[:300]})
        p = {**p, "placed_t": int(now.timestamp())}
        if to_mt5:
            from app.global_markets.mt5 import desk as mt5
            w = day_window(trading_day(now), Limits.from_row(lim_row).window())
            try:
                p = mt5.send(o, p, mt5.window_expiry(now, w.entry_end if w else None, EXPIRE_SECONDS), now)
            except mt5.Mt5Error as e:
                out = d.update("global_orders", {"id": eq(order_id)}, {"state": "rejected", "risk_verdict": v, "updated_at": _iso(now),
                                                                      "params": {**p, "broker": "mt5", "mt5_error": str(e)}})
                audit(user_id, "mt5_refused", {"order_id": order_id, "why": str(e)}, actor="system")
                return out[0]
        out = d.update("global_orders", {"id": eq(order_id)}, {"state": "working", "params": p, "risk_verdict": v,
                                                              "approved_at": _iso(now), "updated_at": _iso(now)})
        audit(user_id, "approve", {"order_id": order_id})
        now_fill = None if to_mt5 or p.get("type") == "STOP" else _entry_now(p, now)
        if now_fill is not None:
            fill, q, seen = now_fill
            p = {**p, "fill_from": "live price", "quote": seen}
            d.update("global_orders", {"id": eq(order_id), "state": eq("working")}, {"params": p})
            _open_trade(d, {**out[0], "params": p}, p, fill, q, now)
            out = d.select("global_orders", {"id": eq(order_id)})
        return {**out[0], "rule_breaks": _counted(rulebook.on_confirm, user_id, {**out[0], "params": p}, now)}


def _counted(fn, *args) -> list[dict]:
    """Rulebook breaks for an action that already happened; a failure here never undoes or blocks it."""
    try:
        return fn(*args)
    except Exception as e:  # noqa: BLE001
        log.warning("rulebook check failed: %s", e)
        return []


def cancel(user_id: str, order_id: str) -> dict:
    with _lock:
        d = db()
        rows = d.select("global_orders", {"id": eq(order_id), "user_id": eq(user_id)})
        if not rows or rows[0]["state"] not in ("proposed", "working") or rows[0]["leg"] != "entry":
            raise PaperError("nothing to cancel")
        state = "rejected" if rows[0]["state"] == "proposed" else "cancelled"
        if state == "cancelled" and (rows[0].get("params") or {}).get("broker") == "mt5":
            from app.global_markets.mt5 import desk as mt5
            try:
                mt5.cancel(rows[0])
            except mt5.Mt5Error as e:
                raise PaperError(str(e)) from None
        out = d.update("global_orders", {"id": eq(order_id)}, {"state": state, "updated_at": _iso(_now())})
        audit(user_id, state, {"order_id": order_id})
        return out[0]


def close_position(user_id: str, trade_id: str, reason: str = "manual", now: dt.datetime | None = None) -> dict:
    """An exit for an open trade: never blocked. It fills at once at the live price, or at the next 1-minute bar's open
    when no fresh price can be read. An MT5 demo trade is closed at the broker."""
    now = now or _now()
    with _lock:
        d = db()
        rows = d.select("global_trades", {"id": eq(trade_id), "user_id": eq(user_id)})
        if not rows or rows[0].get("exit_ts"):
            raise PaperError("no such open position")
        t = rows[0]
        if any(o["trade_id"] == trade_id for o in d.select("global_orders", {"user_id": eq(user_id), "state": eq("working"),
                                                                              "leg": eq("exit")})):
            raise PaperError("an exit for this position is already working")
        params = {"symbol": t["symbol"], "side": "sell" if t["side"] == "buy" else "buy", "lots": float(t["lots"]),
                  "units": float(t["units"]), "type": "MARKET-SIM", "leg": "exit", "source": t["price_source"], "reason": reason,
                  "placed_t": int(now.timestamp())}
        if t["mode"] == "demo":                    # out at MT5 now; the sync records the broker's fill
            from app.global_markets.mt5 import desk as mt5
            params.update(type="MARKET", broker="mt5")
            d.update("global_trades", {"id": eq(trade_id)}, {"entry_context": {**(t["entry_context"] or {}), "closing_reason": reason}})
            try:
                mt5.close(t, reason)
            except mt5.Mt5Error as e:
                if not e.ambiguous:
                    raise PaperError(f"MT5 did not close it: {e}") from None
        fill = None if t["mode"] == "demo" else _fill_now(t, reason, now)
        if fill is not None:
            params.update(fill_from="live price", price=fill.price, quote=fill.quote)
        o = d.insert("global_orders", {"user_id": user_id, "symbol": t["symbol"], "side": params["side"], "lots": t["lots"],
                                       "leg": "exit", "state": "filled" if fill else "working", "params": params,
                                       "trade_id": trade_id, "approved_at": _iso(now),
                                       "risk_verdict": {"verdict": "PASS", "reasons": [], "warnings": ["exits are never blocked"],
                                                        "numbers": {}}})[0]
        audit(user_id, "close_position", {"trade_id": trade_id, "reason": reason,
                                          "filled": "now at the live price" if fill else "at the next 1-minute bar's open"})
        if fill is not None:
            _close(d, t, fill.fill, dict(t["entry_context"] or {}))
        return {**o, "rule_breaks": _counted(rulebook.on_close, user_id, trade_id, reason, now)}


@dataclass(frozen=True)
class _NowFill:
    fill: sim.Fill
    price: float
    quote: float


def _fill_now(t: dict, reason: str, now: dt.datetime) -> _NowFill | None:
    """A paper close at the price right now, like a market order: closing a buy sells at the bid, closing a sell buys at
    the ask, plus the usual slippage. With no fresh price it returns None and the close waits for the next bar's open."""
    q = feed.quote(t["symbol"], t["price_source"])
    if q is None or now.timestamp() - q.at > QUOTE_MAX_AGE:
        return None
    ctx = t["entry_context"] or {}
    half = float(ctx.get("spread") or QUOTES.spread) / 2
    long = t["side"] == "buy"
    px = round(q.price - half - QUOTES.slippage if long else q.price + half + QUOTES.slippage, 2)
    return _NowFill(sim.Fill(int(now.timestamp()), px, reason, QUOTES.slippage), px, q.price)


def kill_switch(user_id: str, now: dt.datetime | None = None) -> dict:
    """Cancel every ticket and working entry, close every open position, and no new entries until the next trading day
    (it rolls at 17:00 New York). This switch covers the global setup only; the NSE pages have their own."""
    now = now or _now()
    with _lock:
        d = db()
        d.insert("risk_events", {"user_id": user_id, "kind": "global_kill_switch", "ts": _iso(now), "detail": {"by": "user"}})
        cancelled = 0
        for o in d.select("global_orders", {"user_id": eq(user_id), "state": "in.(proposed,working)", "leg": eq("entry")}):
            if o["state"] == "working" and (o.get("params") or {}).get("broker") == "mt5":
                from app.global_markets.mt5 import desk as mt5
                try:
                    mt5.cancel(o)
                except mt5.Mt5Error as e:          # it filled meanwhile: the sync records it and the close below follows
                    log.warning("kill switch: MT5 cancel failed: %s", e)
                    continue
            d.update("global_orders", {"id": eq(o["id"])}, {"state": "cancelled", "updated_at": _iso(now)})
            cancelled += 1
        closing = 0
        for t in d.select("global_trades", {"user_id": eq(user_id), "exit_ts": "is.null"}):
            try:
                close_position(user_id, t["id"], reason="kill switch", now=now)
                closing += 1
            except PaperError:
                pass
        audit(user_id, "kill_switch", {"cancelled": cancelled, "closing": closing})
        return {"cancelled_orders": cancelled, "closing_positions": closing}


# ---------------------------------------------------------------- the loop's work

def _flat_by_t(day: dt.date, lim: Limits) -> int:
    w = day_window(day, lim.window())
    return int(w.flat_by.timestamp()) if w else 0


def _close(d, t: dict, fill: sim.Fill, ctx: dict) -> None:
    res = sim.pnl(t["side"], float(t["entry"]), fill.price, float(t["units"]), float(ctx.get("entry_slippage") or 0),
                  fill.slippage, sim.Quotes(float(ctx.get("spread") or QUOTES.spread), QUOTES.slippage))
    risk = float(ctx.get("risk_amount") or 0)
    d.update("global_trades", {"id": eq(t["id"])}, {
        **res, "exit_ts": _iso(fill.t), "exit": fill.price, "exit_reason": fill.reason,
        "r_multiple": round(res["net_pnl"] / risk, 3) if risk else None, "mae": ctx.get("mae"), "mfe": ctx.get("mfe"),
        "entry_context": ctx})
    audit(t["user_id"], "trade_closed", {"trade_id": t["id"], "reason": fill.reason, "net": res["net_pnl"]}, actor="system")
    _tell("closed", t["user_id"], {"symbol": t["symbol"], "side": t["side"], "price": fill.price, "reason": fill.reason,
                                   "net": res["net_pnl"], "r": round(res["net_pnl"] / risk, 2) if risk else None})
    try:
        on_trade_closed(t["id"])
    except Exception as e:  # noqa: BLE001 - the trade is closed whatever happens to its post-mortem
        log.warning("post-mortem not scheduled for %s: %s", t["id"], e)


def _positions_full(d, user_id: str, symbol: str) -> str | None:
    """Why a waiting entry may not fill now, or None. The position limits are checked when you confirm, but a planned order
    can wait an hour: on 4 Dec 2026 the autopilot confirmed two sell limits 9 minutes apart, both filled in the same minute
    at $3,721 and it held two positions (one allowed), losing $25.93 instead of about $13. So they are checked again at the
    fill. An order confirmed with the paper override keeps its override."""
    open_now = d.select("global_trades", {"user_id": eq(user_id), "mode": "in.(paper,demo)", "exit_ts": "is.null"})
    if not open_now:
        return None
    rows = d.select("global_limits", {"user_id": eq(user_id)})
    lim = Limits.from_row(rows[0] if rows else {})
    if len(open_now) >= lim.max_open_positions:
        return (f"a position was already open when it would have filled ({len(open_now)} open, your limit is "
                f"{lim.max_open_positions})")
    if any(t["symbol"] == symbol for t in open_now):
        return f"you already had an open {symbol} position when it would have filled"
    return None


def _open_trade(d, o: dict, p: dict, fill: sim.Fill, q: sim.Quotes, now: dt.datetime) -> bool:
    """A working entry filled: record the trade and tell the listeners. False when the fill would already be past the stop
    (the order expires instead), or when another process filled or closed the order first.

    The order is claimed first with one conditional update (working -> filled, which only one caller can win), then the trade
    is written. 4 Dec 2026 (an outside review): the autopilot (its own process, port 8200) confirms and may fill at once while
    the main backend's loop fills working orders every 10 s; a process lock cannot see the other process, so both could
    open a trade for one order."""
    stop = float(p["stop"])
    working = {"id": eq(o["id"]), "state": eq("working")}
    if (p["side"] == "buy" and fill.price <= stop) or (p["side"] == "sell" and fill.price >= stop):
        d.update("global_orders", working, {"state": "expired", "updated_at": _iso(now),
                                            "params": {**p, "expired_because": "price was already past the stop"}})
        return False
    if not d.update("global_orders", working, {"state": "filled", "updated_at": _iso(now)}):
        log.info("order %s was already filled or closed elsewhere: no second trade", o["id"])
        return False
    full = None if p.get("override") else _positions_full(d, o["user_id"], p["symbol"])
    if full:
        p = {**p, "expired_because": full}
        d.update("global_orders", {"id": eq(o["id"])}, {"state": "expired", "params": p, "updated_at": _iso(now)})
        audit(o["user_id"], "expired", {"order_id": o["id"], "why": full}, actor="system")
        _tell("expired", o["user_id"], {"symbol": p["symbol"], "why": full})
        return False
    units = float(p["units"])
    risk = units * (abs(fill.price - stop) + COSTS.round_trip_per_unit(resolve(p["symbol"]).contract_size))
    try:
        t = d.insert("global_trades", {
            "user_id": o["user_id"], "mode": "paper", "symbol": p["symbol"], "side": p["side"], "lots": p["lots"],
            "units": units, "price_source": p["source"], "entry_ts": _iso(fill.t), "entry": fill.price,
            "rules_followed": not p.get("override"), "trading_day": trading_day(dt.datetime.fromtimestamp(fill.t, dt.timezone.utc)).isoformat(),
            "entry_context": {"order_id": o["id"], "stop": stop, "target": p.get("target"), "limit": p["limit"],
                              "spread": q.spread, "entry_slippage": fill.slippage, "risk_amount": round(risk, 2),
                              "why": p.get("why"), "override": p.get("override"), "card": p.get("card"),
                              "last_checked": fill.t - fill.t % 60 - 60,
                              "mae": 0, "mfe": 0}})[0]
    except Exception:
        d.update("global_orders", {"id": eq(o["id"])}, {"state": "working", "updated_at": _iso(now)})   # not filled after all
        raise
    d.update("global_orders", {"id": eq(o["id"])}, {"trade_id": t["id"], "updated_at": _iso(now)})
    audit(o["user_id"], "entry_filled", {"order_id": o["id"], "trade_id": t["id"], "price": fill.price}, actor="system")
    _tell("filled", o["user_id"], {"symbol": p["symbol"], "side": p["side"], "lots": float(p["lots"]),
                                   "price": fill.price, "stop": stop, "target": p.get("target")})
    return True


def _entry_now(p: dict, now: dt.datetime) -> tuple[sim.Fill, sim.Quotes, float] | None:
    """A confirmed paper entry filled at once, like a marketable limit order: at the live ask for a buy (bid for a sell)
    plus slippage, never worse than your limit. None when there is no fresh price or the price is beyond the limit; the
    order then waits for the 1-minute bars as before."""
    quote = feed.quote(p["symbol"], p["source"])
    if quote is None or now.timestamp() - quote.at > QUOTE_MAX_AGE:
        return None
    q = sim.Quotes(float(p.get("spread") or QUOTES.spread), float(p.get("slippage") or QUOTES.slippage))
    limit = float(p["limit"])
    if p["side"] == "buy":
        ask = quote.price + q.half
        if ask > limit:
            return None
        price = min(ask + q.slippage, limit)
        return sim.Fill(int(now.timestamp()), round(price, 2), "entry", round(price - ask, 2)), q, quote.price
    bid = quote.price - q.half
    if bid < limit:
        return None
    price = max(bid - q.slippage, limit)
    return sim.Fill(int(now.timestamp()), round(price, 2), "entry", round(bid - price, 2)), q, quote.price


def _entry_live(p: dict, placed: int, now: dt.datetime) -> sim.Fill | None:
    """A working spot entry filled on the live price, checked on every pass of the loop (about every 10 seconds), as a broker
    fills on any tick: GoldAPI's stream (it runs while an order is working) or Twelve Data's latest price. Only a price seen
    after you confirmed and at most QUOTE_MAX_AGE old. A limit fills at the ask (bid for a sell) plus slippage, never worse
    than the limit; a stop fills once the ask reaches its trigger, never past the most the idea is worth. 3 Dec 2026: a
    buy-limit missed a dip in the very minute it was confirmed, since 1-minute bars cannot say when inside the minute the
    low came."""
    quote = feed.stream_quote()
    if quote is None:
        try:
            quote = feed.watch_quote(p["symbol"])
        except Exception:  # noqa: BLE001 - the bars still fill it
            quote = None
    if quote is None or quote.at < placed or now.timestamp() - quote.at > QUOTE_MAX_AGE:
        return None
    q = sim.Quotes(float(p.get("spread") or QUOTES.spread), float(p.get("slippage") or QUOTES.slippage))
    long = p["side"] == "buy"
    side_px = quote.price + q.half if long else quote.price - q.half          # the ask for a buy, the bid for a sell
    if p.get("type") == "STOP":
        trig = float(p["trigger"])
        if (side_px < trig) if long else (side_px > trig):
            return None
        price = side_px + q.slippage if long else side_px - q.slippage
        cap = p.get("max_fill")
        if cap is not None and ((price > cap) if long else (price < cap)):
            return None
        return sim.Fill(int(quote.at), round(price, 2), "entry", q.slippage)
    limit = float(p["limit"])
    if (side_px > limit) if long else (side_px < limit):
        return None
    price = min(side_px + q.slippage, limit) if long else max(side_px - q.slippage, limit)
    return sim.Fill(int(quote.at), round(price, 2), "entry", round(abs(price - side_px), 2))


def tick(now: dt.datetime | None = None) -> dict:
    """One pass: expire old tickets, fill or expire working orders, then manage open trades. Fetches prices only when
    there is something to watch, so Twelve Data's daily allowance is not spent on an idle account."""
    now = now or _now()
    d = db()
    stats = {"filled": 0, "expired": 0, "closed": 0}
    with _lock:
        cutoff = _iso(now - dt.timedelta(minutes=TICKET_MINUTES))
        for o in d.select("global_orders", {"state": eq("proposed"), "created_at": f"lt.{cutoff}"}):
            d.update("global_orders", {"id": eq(o["id"])}, {"state": "expired", "updated_at": _iso(now)})
            stats["expired"] += 1
        working = [o for o in d.select("global_orders", {"state": eq("working")}, order="created_at")
                   if (o.get("params") or {}).get("broker") != "mt5"]                 # MT5 demo orders: mt5/desk.py
        open_trades = d.select("global_trades", {"mode": eq("paper"), "exit_ts": "is.null"})
        if not working and not open_trades:
            return stats
        cache: dict[tuple[str, str], list] = {}
        limits: dict[str, Limits] = {}

        def bars_for(symbol: str, source: str) -> list:
            if (symbol, source) not in cache:
                try:
                    cache[(symbol, source)] = [b for b in bars(symbol, source) if b.complete]
                except Exception as e:  # noqa: BLE001 - try again on the next pass
                    log.warning("no %s bars for %s: %s", source, symbol, e)
                    cache[(symbol, source)] = []
            return cache[(symbol, source)]

        def limits_of(uid: str) -> Limits:
            if uid not in limits:
                rows = d.select("global_limits", {"user_id": eq(uid)})
                limits[uid] = Limits.from_row(rows[0] if rows else {})
            return limits[uid]

        for o in working:
            p = o["params"]
            bs = bars_for(p["symbol"], p["source"])
            q = sim.Quotes(float(p.get("spread") or QUOTES.spread), float(p.get("slippage") or QUOTES.slippage))
            if o["leg"] == "exit":
                trades = d.select("global_trades", {"id": eq(o["trade_id"])})
                if not trades or trades[0].get("exit_ts"):
                    d.update("global_orders", {"id": eq(o["id"])}, {"state": "cancelled", "updated_at": _iso(now)})
                    continue
                t = trades[0]
                fill = sim.exit_now(t["side"], int(p["placed_t"]), bs, q, p.get("reason", "manual"))
                if fill is None:
                    continue
                d.update("global_orders", {"id": eq(o["id"])}, {"state": "filled", "updated_at": _iso(now)})
                _close(d, t, fill, dict(t["entry_context"] or {}))
                stats["closed"] += 1
                continue
            placed = int(p["placed_t"])
            day = trading_day(dt.datetime.fromtimestamp(placed, dt.timezone.utc))
            w = day_window(day, limits_of(o["user_id"]).window())
            end_t = int(w.entry_end.timestamp()) if w else placed
            if p.get("override") and placed >= end_t and w:
                end_t = int(w.flat_by.timestamp())      # you overrode the entry window: it may fill until flat-by
            # only bars inside the order's life can fill it: a delayed feed can deliver later bars in the same batch
            life = int(p.get("expire_seconds") or EXPIRE_SECONDS)
            live = [b for b in bs if b.t < min(end_t, placed + life)]
            if p.get("type") == "STOP":
                fill = sim.stop_entry_fill(p["side"], float(p["trigger"]), p.get("max_fill"), placed, live, q)
            else:
                fill = sim.entry_fill(p["side"], float(p["limit"]), placed, live, q)
            why = None
            if fill is not None and fill.reason == "beyond cap":
                fill, why = None, (f"price jumped to {fill.price:,.2f}, past the most this idea is worth "
                                   f"({float(p['max_fill']):,.2f})")
            if fill is None and why is None and p.get("source") == "spot" and now.timestamp() < min(end_t, placed + life):
                fill = _entry_live(p, placed, now)
            if fill is None:
                why = why or sim.entry_expired(placed, bs, life, end_t)
                if why is None and now.timestamp() - placed > life + STALE_EXIT_SECONDS:
                    why = "no new prices arrived"
                if why:
                    d.update("global_orders", {"id": eq(o["id"])}, {"state": "expired", "updated_at": _iso(now),
                                                                    "params": {**p, "expired_because": why}})
                    audit(o["user_id"], "expired", {"order_id": o["id"], "why": why}, actor="system")
                    _tell("expired", o["user_id"], {"symbol": p["symbol"], "why": why})
                    stats["expired"] += 1
                continue
            if _open_trade(d, o, p, fill, q, now):
                stats["filled"] += 1
            else:
                stats["expired"] += 1

        exiting = {o["trade_id"] for o in d.select("global_orders", {"state": eq("working"), "leg": eq("exit")})}
        for t in d.select("global_trades", {"mode": eq("paper"), "exit_ts": "is.null"}):
            if t["id"] in exiting:
                continue
            ctx = dict(t["entry_context"] or {})
            bs = bars_for(t["symbol"], t["price_source"])
            q = sim.Quotes(float(ctx.get("spread") or QUOTES.spread), QUOTES.slippage)
            flat_t = _flat_by_t(dt.date.fromisoformat(t["trading_day"]), limits_of(t["user_id"]))
            ec = sim.exit_check(t["side"], float(t["entry"]), float(ctx["stop"]),
                                float(ctx["target"]) if ctx.get("target") is not None else None,
                                int(ctx.get("last_checked") or 0), bs, flat_t, q, float(ctx.get("mae") or 0),
                                float(ctx.get("mfe") or 0))
            ctx.update(last_checked=ec.last_t, mae=round(ec.mae, 2), mfe=round(ec.mfe, 2))
            fill = ec.fill
            if fill is None and bs and now.timestamp() > flat_t + STALE_EXIT_SECONDS and not market_status(now).is_open:
                last = bs[-1]          # the day ended without a bar at flat-by in the data: close at the last price
                long = t["side"] == "buy"
                fill = sim.Fill(last.t, round(last.c - q.half - q.slippage if long else last.c + q.half + q.slippage, 2),
                                "session-end", q.slippage)
            if fill is not None:
                _close(d, t, fill, ctx)
                stats["closed"] += 1
            else:
                d.update("global_trades", {"id": eq(t["id"])}, {"entry_context": ctx, "mae": ctx["mae"], "mfe": ctx["mfe"]})
    return stats


# ---------------------------------------------------------------- the page

def overview(user_id: str) -> dict:
    acct, lim_row = ensure_account(user_id)
    now = _now()
    st, raw = account_state(user_id, acct, now)
    d = db()
    orders = d.select("global_orders", {"user_id": eq(user_id)}, order="created_at.desc", limit=50)
    lim = Limits.from_row(lim_row)
    positions = []
    exiting = {o["trade_id"] for o in orders if o.get("leg") == "exit" and o["state"] == "working"}
    for t in raw["trades"]:
        if t.get("exit_ts"):
            continue
        ctx = t["entry_context"] or {}
        px = price_info(t["symbol"], t["price_source"], now)
        live = feed.watch_quote(t["symbol"]) if t["price_source"] == "spot" else None   # GoldAPI's price, else Twelve Data's each minute
        if live is not None:
            px = PriceInfo(live.price, max(0.0, now.timestamp() - live.at), t["price_source"])
        long = t["side"] == "buy"
        close_at = (px.last - QUOTES.half if long else px.last + QUOTES.half) if px.last is not None else None
        unreal = None if close_at is None else round(((close_at - float(t["entry"])) if long else (float(t["entry"]) - close_at))
                                                     * float(t["units"]), 2)
        positions.append({**t, "closing": t["id"] in exiting, "last": px.last, "price_age_seconds": round(px.age_seconds) if px.age_seconds is not None else None,
                          "unrealized": unreal, "stop": ctx.get("stop"), "target": ctx.get("target")})
    closed = sorted((t for t in raw["trades"] if t.get("exit_ts")), key=lambda t: t.get("exit_ts"), reverse=True)[:100]
    m = market_status(now)
    w = day_window(m.trading_day, lim.window())
    source = feed.default_source()
    now_px = price_info("XAUUSD", source, now)
    live_px = (feed.watch_quote() if positions else feed.stream_quote()) if source == "spot" else None
    if live_px is not None:
        now_px = PriceInfo(live_px.price, max(0.0, now.timestamp() - live_px.at), source)
    return {
        "account": {"currency": acct.get("currency", "USD"), "starting_capital": float(acct["starting_capital"]),
                    "capital": st.capital, "realized_today": st.realized_today, "realized_week": st.realized_week,
                    "realized_month": st.realized_month,
                    "open_risk": round(st.open_risk, 2), "entries_today": st.entries_today,
                    "consecutive_losses": st.consecutive_losses, "kill_switch": st.kill_switch},
        "limits": lim.to_dict(),
        "window": {"entry_start": w.entry_start.astimezone(IST).isoformat(), "entry_end": w.entry_end.astimezone(IST).isoformat(),
                   "flat_by": w.flat_by.astimezone(IST).isoformat()} if w else None,
        "market": {"is_open": m.is_open, "phase": m.phase, "reason": m.reason, "session": m.session,
                   "trading_day": m.trading_day.isoformat()},
        "price_source": source,
        "price": {"symbol": "XAUUSD", "last": now_px.last,
                  "age_seconds": round(now_px.age_seconds) if now_px.age_seconds is not None else None},
        "assumed": {"spread": QUOTES.spread, "slippage": QUOTES.slippage},
        "positions": positions,
        "orders": orders,
        "trades": closed,
        "loop": loop_state,
        "route": acct.get("route") or "paper",
        "mt5": _mt5_summary(),
    }


def _mt5_summary() -> dict:
    from app.global_markets.mt5 import desk as mt5
    return {"configured": mt5.configured(), **{k: mt5.state.get(k) for k in ("status", "error", "mismatches", "last_sync")}}


def set_route(user_id: str, route: str) -> dict:
    """Where your confirmed tickets go: "paper" (the simulator) or "mt5_demo". MT5 demo needs the bridge set up and a demo
    account connected now. Orders and trades already at MT5 keep being followed whichever you choose."""
    if route not in ("paper", "mt5_demo"):
        raise PaperError("route must be paper or mt5_demo")
    ensure_account(user_id)
    if route == "mt5_demo":
        from app.global_markets.mt5 import desk as mt5
        if not mt5.configured():
            raise PaperError("MT5 is not set up: put MT5_BRIDGE_URL and MT5_BRIDGE_TOKEN in backend/.env")
        try:
            mt5.broker().connect()                 # refuses a real account
        except mt5.Mt5Error as e:
            raise PaperError(f"cannot use MT5 demo: {e}") from None
    db().update("global_accounts", {"user_id": eq(user_id)}, {"route": route})
    audit(user_id, "route", {"route": route})
    return {"route": route}


def update_limits(user_id: str, values: dict) -> dict:
    allowed = set(Limits().to_dict())
    bad = set(values) - allowed
    if bad:
        raise PaperError(f"unknown limit(s): {', '.join(sorted(bad))}")
    ensure_account(user_id)
    for k, v in values.items():
        if k.endswith(("_london", "_new_york")):
            try:
                dt.time.fromisoformat(str(v)[:5])
            except ValueError:
                raise PaperError(f"{k} must be a time like 08:00")
        elif k in ("news_block_minutes", "reopen_quiet_minutes"):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 120:
                raise PaperError(f"{k} must be 0 (off) to 120 minutes")
        elif isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
            raise PaperError(f"{k} must be a positive number")
    merged = Limits.from_row({**Limits().to_dict(), **db().select("global_limits", {"user_id": eq(user_id)})[0], **values})
    if not (dt.time(1, 0) <= merged.flat_by_new_york <= dt.time(16, 30)):
        raise PaperError("flat-by must be between 01:00 and 16:30 New York (the market closes at 17:00)")
    out = db().update("global_limits", {"user_id": eq(user_id)}, {**values, "updated_at": _iso(_now())})
    audit(user_id, "update_limits", values)
    return {**out[0], "rule_breaks": _counted(rulebook.on_limits, user_id, values)}


# ---------------------------------------------------------------- background loop

loop_state: dict = {}


class Loop:
    """Runs tick() every `every` seconds. The global market is open nearly all week, so it runs whenever the app does;
    a pass with nothing to watch costs two small queries and no price calls."""

    def __init__(self, every: float = 10.0):
        self.every, self._stop = every, threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, daemon=True, name="global-paper-loop")
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                result = tick()
                loop_state.clear()
                loop_state.update(at=_iso(_now()), **result)
            except Exception as e:  # noqa: BLE001 - keep the loop alive (e.g. before migration 0006 is run)
                if str(e) != loop_state.get("error"):     # say it once, not every 20 seconds
                    log.warning("global paper tick failed: %s", e)
                loop_state.clear()
                loop_state.update(at=_iso(_now()), error=str(e))
            self._stop.wait(max(1.0, self.every - (time.monotonic() - started)))
