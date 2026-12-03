"""The XAUUSD paper rulebook (3 Dec 2026, the user's request): the app does not block these rules, it counts every time one
is broken and tells you at once (on the page and on Telegram), so the paper test shows how closely it was followed.

What the app can see:
  agent_only     rule 3: a confirmed ticket that did not come from a gold agent idea (a rule signal or your own);
  override       rule 6: a ticket confirmed with the paper override;
  reentry        rule 8: a second confirmed ticket for the same agent idea;
  manual_exit    rule 9: a position closed by hand (the kill switch, the stop, the target and the flat-by are not);
  limits_changed rule 16: your limits changed during the test;
  skipped        rule 4: an idea that qualified (passed the checks, inside your entry window, still worth taking at the
                 price it was made at) with no ticket from you. Counted only, never alerted: most come while you sleep.

Breaks are stored in risk_events (kind "gold_rulebook"); nothing here trades or blocks.
"""

from __future__ import annotations

import datetime as dt
import logging

from app.db import eq

log = logging.getLogger("global.rulebook")


def db():
    """The paper module's database handle, so the rulebook reads and writes wherever paper trading does (tests swap it)."""
    from app.global_markets import paper
    return paper.db()

KIND = "gold_rulebook"
START = dt.datetime(2026, 12, 3, tzinfo=dt.timezone.utc)      # the test began with the rulebook, 3 Dec 2026

RULES: dict[str, tuple[int, str]] = {
    "agent_only": (3, "Take only gold agent ideas: no rule-signal or own trades"),
    "skipped": (4, "Take every idea that qualifies, not the ones you like"),
    "override": (6, "Never use the override"),
    "reentry": (8, "Never re-enter an idea by hand after its order"),
    "manual_exit": (9, "Don't touch an open trade: stop, target and flat-by only"),
    "limits_changed": (16, "Don't change your limits during the test"),
}
ALERTED = ("agent_only", "override", "reentry", "manual_exit", "limits_changed")

listeners: list = []          # fn(user_id, brk): Telegram registers here; a failing one never stops the action


def _iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).isoformat()


def broke(user_id: str, rule: str, detail: str, ref: str | None = None, now: dt.datetime | None = None) -> dict:
    """Record one break, count it, tell the listeners. Returns what the page shows."""
    now = now or dt.datetime.now(dt.timezone.utc)
    n, text = RULES[rule]
    try:
        before = len(db().select("risk_events", {"user_id": eq(user_id), "kind": eq(KIND), "ts": f"gte.{_iso(START)}"},
                                 columns="detail"))
    except Exception:  # noqa: BLE001 - a missing count does not stop the record
        before = 0
    brk = {"rule": rule, "number": n, "text": text, "detail": detail, "ref": ref, "at": _iso(now), "total": before + 1}
    try:
        db().insert("risk_events", {"user_id": user_id, "kind": KIND, "ts": _iso(now), "detail": brk})
    except Exception as e:  # noqa: BLE001 - the action itself already happened
        log.warning("rulebook break not stored: %s", e)
    for fn in listeners:
        try:
            fn(user_id, brk)
        except Exception as e:  # noqa: BLE001
            log.warning("rulebook listener failed: %s", e)
    return brk


def on_confirm(user_id: str, order: dict, now: dt.datetime | None = None) -> list[dict]:
    """A ticket was confirmed: which rules that broke."""
    p = order.get("params") or {}
    out = []
    if p.get("override"):
        out.append(broke(user_id, "override", "taken anyway over: " + "; ".join(p["override"].get("reasons") or []),
                         order.get("id"), now))
    idea = p.get("idea_id")
    if not idea:
        what = "a rule signal" if p.get("signal_id") else "your own ticket"
        out.append(broke(user_id, "agent_only", f"this trade came from {what}, not a gold agent idea", order.get("id"), now))
    else:
        earlier = [o for o in db().select("global_orders", {"user_id": eq(user_id), "leg": eq("entry")}, columns="id,params,approved_at")
                   if o["id"] != order.get("id") and o.get("approved_at") and (o.get("params") or {}).get("idea_id") == idea]
        if earlier:
            out.append(broke(user_id, "reentry", "a second ticket for an idea you had already confirmed once", order.get("id"), now))
    return out


def on_close(user_id: str, trade_id: str, reason: str, now: dt.datetime | None = None) -> list[dict]:
    if reason != "manual":
        return []
    return [broke(user_id, "manual_exit", "you closed an open trade by hand", trade_id, now)]


def on_limits(user_id: str, values: dict, now: dt.datetime | None = None) -> list[dict]:
    if not values:
        return []
    shown = ", ".join(f"{k} {v}" for k, v in values.items())
    return [broke(user_id, "limits_changed", f"changed: {shown}", None, now)]


def _skipped(user_id: str, lim_row: dict | None) -> list[dict]:
    """Ideas since the test began that qualified and were never ticketed by you."""
    from app.global_markets import paper
    ideas = [i for i in db().select("global_agent_ideas", {"kind": eq("trade"), "created_at": f"gte.{_iso(START)}"},
                                    columns="id,side,ref_price,stop,target,created_at,state,symbol") if i["state"] != "vetoed"]
    taken = {(o.get("params") or {}).get("idea_id")
             for o in db().select("global_orders", {"user_id": eq(user_id), "leg": eq("entry")}, columns="params")}
    lim = paper.Limits.from_row(lim_row or {})
    out = []
    for i in ideas:
        if i["id"] in taken or i["state"] == "new":    # taken, or still open: not skipped (yet)
            continue
        if paper._outside_window(i.get("created_at"), lim):
            continue
        n = paper.idea_now({**i, "kind": "trade"}, lim_row, float(i["ref_price"]))
        if n and n["worth_it"]:
            out.append({"id": i["id"], "at": i["created_at"], "side": i["side"]})
    return out


def scorecard(user_id: str) -> dict:
    """Breaks per rule since the test began and today, the latest ones, and the ideas you skipped."""
    rows = db().select("risk_events", {"user_id": eq(user_id), "kind": eq(KIND), "ts": f"gte.{_iso(START)}"},
                       order="ts.desc", columns="ts,detail")
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    lim_row = (db().select("global_limits", {"user_id": eq(user_id)}) or [None])[0]
    try:
        skipped = _skipped(user_id, lim_row)
    except Exception as e:  # noqa: BLE001 - the rest of the card stands
        log.warning("skipped ideas not counted: %s", e)
        skipped = []
    confirmed = [o for o in db().select("global_orders", {"user_id": eq(user_id), "leg": eq("entry"),
                                                           "approved_at": f"gte.{_iso(START)}"}, columns="id")]
    broken_orders = {r["detail"].get("ref") for r in rows if r["detail"].get("rule") in ("agent_only", "override", "reentry")}
    rules = []
    for rid, (n, text) in RULES.items():
        if rid == "skipped":
            count, now_ = len(skipped), sum(1 for s in skipped if s["at"][:10] == today)
        else:
            mine = [r for r in rows if r["detail"].get("rule") == rid]
            count, now_ = len(mine), sum(1 for r in mine if r["ts"][:10] == today)
        rules.append({"id": rid, "number": n, "text": text, "count": count, "today": now_, "alerted": rid in ALERTED})
    return {"since": START.date().isoformat(), "rules": rules,
            "recent": [{"at": r["ts"], **r["detail"]} for r in rows[:10]],
            "confirmed": len(confirmed), "confirmed_clean": len([o for o in confirmed if o["id"] not in broken_orders]),
            "note": "Nothing here blocks you. It counts what you do against the rulebook, so the test shows how closely "
                    "it was followed."}
