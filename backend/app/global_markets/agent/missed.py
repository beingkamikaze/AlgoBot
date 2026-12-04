"""Missed gold agent ideas (3 Dec 2026, the user's request): every trade idea that passed the checks but was not taken, sorted
by why, and how many of them would have made money.

Why an idea was not taken, first match wins:
  late_fill        you confirmed a ticket, but price ran away before the limit filled (execution delay);
  not_confirmed    a ticket was made but not confirmed, or the risk check blocked it at confirm (your approval);
  refused_late     the app refused the ticket because price had already moved on (past the most the idea was worth;
                   before 4 Dec 2026 also a fixed drift limit): the delay between the idea and your click;
  refused_broken   the app refused it because the idea had already failed, was too close to its stop, had expired, or
                   came in the hour before a major US release (from 4 Dec 2026);
  never_tried      no ticket was asked for at all.

"Would have made money" is the scorekeeper's result: the idea taken at the next minute's open after it appeared, with the
paper spread and slippage, to its stop, target or flat-by (scorer version 2, 4 Dec 2026; version 1 entered at the price the
agent saw before thinking, which flattered every idea). Missed losers are counted too: a missed idea that lost is a loss
avoided. Taken ideas are scored the same way, so this ledger cannot measure your delay: compare your fills for that.

Refusal reasons are recorded from 3 Dec 2026, 16:30 IST; refusals before that were backfilled from the server log without
their reason (kind "unrecorded"), and count as refused_late.
"""

from __future__ import annotations

import datetime as dt
import statistics

from app.db import eq

START = dt.datetime(2026, 11, 25, tzinfo=dt.timezone.utc)     # the gold agent's first ideas

REASONS: dict[str, tuple[str, str]] = {          # id -> (label, whose delay)
    "late_fill": ("Confirmed, but price ran away before it filled", "execution"),
    "not_confirmed": ("Ticket made, not confirmed (or blocked at confirm)", "your approval"),
    "refused_late": ("Refused: price had already moved on", "the delay before you could act"),
    "refused_broken": ("Refused: the idea had failed, sat on its stop, expired or met a release blackout", "the idea itself"),
    "never_tried": ("No ticket asked for", "your approval"),
}


def _db():
    from app.global_markets.agent import desk
    return desk.db()


def _why(idea_id: str, orders: list[dict], refusals: list[dict]) -> str | None:
    """None when the idea was taken; otherwise the reason it was not."""
    mine = [o for o in orders if (o.get("params") or {}).get("idea_id") == idea_id]
    if any(o["state"] == "filled" for o in mine):
        return None
    if any(o.get("approved_at") for o in mine):
        return None if any(o["state"] == "working" for o in mine) else "late_fill"
    if mine:
        return "not_confirmed"
    kinds = [r["kind"] for r in refusals if r.get("idea_id") == idea_id]
    if kinds:
        return "refused_late" if kinds[-1] in ("late", "unrecorded") else "refused_broken"
    return "never_tried"


def _mins(a: str, b: str) -> float:
    return (dt.datetime.fromisoformat(b) - dt.datetime.fromisoformat(a)).total_seconds() / 60


def ledger(user_id: str) -> dict:
    d = _db()
    ideas = [i for i in d.select("global_agent_ideas", {"kind": eq("trade"), "created_at": f"gte.{START.isoformat()}"},
                                 order="created_at", columns="id,created_at,state,side,outcome")
             if i["state"] not in ("vetoed", "new")]                  # passed the checks, and its time is over
    orders = d.select("global_orders", {"user_id": eq(user_id), "leg": eq("entry")},
                      columns="id,state,params,created_at,approved_at")
    refusals = [r["detail"] for r in d.select("risk_events", {"user_id": eq(user_id), "kind": eq("gold_idea_refused")},
                                              order="ts", columns="detail")]
    rows: dict[str, list[float | None]] = {k: [] for k in REASONS}
    taken: list[float | None] = []
    for i in ideas:
        r = (i.get("outcome") or {}).get("r")
        why = _why(i["id"], orders, refusals)
        (taken if why is None else rows[why]).append(r)

    def group(rs: list[float | None]) -> dict:
        judged = [x for x in rs if x is not None]
        wins, losses = [x for x in judged if x > 0], [x for x in judged if x <= 0]
        return {"ideas": len(rs), "judged": len(judged), "would_have_won": len(wins), "would_have_lost": len(losses),
                "r_missed": round(sum(wins), 2), "r_avoided": round(-sum(losses), 2), "net_r": round(sum(judged), 2)}

    created = {i["id"]: i["created_at"] for i in ideas}
    to_ticket = [_mins(created[p["idea_id"]], o["created_at"]) for o in orders
                 if (p := o.get("params") or {}).get("idea_id") in created]
    to_confirm = [_mins(o["created_at"], o["approved_at"]) for o in orders
                  if o.get("approved_at") and (o.get("params") or {}).get("idea_id") in created]
    missed = [x for k in REASONS for x in rows[k]]
    return {
        "since": START.date().isoformat(),
        "ideas": len(ideas), "taken": group(taken), "missed": group(missed),
        "reasons": [{"id": k, "label": REASONS[k][0], "delay": REASONS[k][1], **group(rows[k])} for k in REASONS],
        "delays": {"idea_to_ticket_min": round(statistics.median(to_ticket), 1) if to_ticket else None,
                   "ticket_to_confirm_min": round(statistics.median(to_confirm), 1) if to_confirm else None,
                   "agent_thinking_min": 1.5},
        "note": "'Would have won' means the idea, taken at its own price the moment it appeared, reached its target or closed "
                "in profit at the flat-by (paper spread and slippage counted). Missed losers are losses avoided, so the "
                "net is what being instantly on time would have added. Refusal reasons are recorded from 3 Dec 2026.",
    }
