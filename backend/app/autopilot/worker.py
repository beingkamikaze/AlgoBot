"""The autopilot loop. Every few seconds it looks for gold agent ideas that passed the checks and are still open, and for each
one it has not handled: makes the ticket exactly as you would (desk.ticket: priced now, capped at the most the idea is worth,
sized by the risk check) and confirms it, never with the override. A refused or blocked idea is recorded and not retried.

It never calls a model: the ideas come from the one gold agent in the main backend. Fills, stops, targets and the flat-by
are done by the main backend's paper loop, as for every paper order."""

from __future__ import annotations

import collections
import datetime as dt
import json
import logging
import threading
import time

from app.autopilot import config
from app.db import eq

log = logging.getLogger("autopilot")
EVERY = 5.0
CONTROL = config.FILE.with_name("autopilot_control.json")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def paused() -> bool:
    try:
        return bool(json.loads(CONTROL.read_text()).get("paused"))
    except Exception:  # noqa: BLE001
        return False


def set_paused(value: bool) -> None:
    CONTROL.write_text(json.dumps({"paused": value, "at": _now().isoformat()}))


def setup() -> dict:
    """The autopilot's paper account and limits, made once: Rs 20,000 in dollars, leverage modelled, the agreed limits."""
    from app.global_markets import paper
    uid = config.user_id()
    if not uid:
        raise RuntimeError("no autopilot user: backend/data/autopilot.json is missing")
    acct, lim = paper.ensure_account(uid)
    d = paper.db()
    if float(acct.get("starting_capital") or 0) != config.capital_usd():
        d.update("global_accounts", {"user_id": eq(uid)}, {"starting_capital": config.capital_usd()})
    want = {k: v for k, v in config.LIMITS.items() if str(lim.get(k)) != str(v) and not
            (isinstance(v, (int, float)) and lim.get(k) is not None and float(lim[k]) == float(v))}
    if want:
        d.update("global_limits", {"user_id": eq(uid)}, want)
    return {"user_id": uid, "capital_usd": config.capital_usd(), "leverage": config.leverage(), "limits": config.LIMITS}


class Autopilot:
    def __init__(self):
        self.started = _now()
        self.decisions: collections.deque = collections.deque(maxlen=100)
        self.handled: set[str] = set()
        self.last_pass: str | None = None
        self.error: str | None = None
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, daemon=True, name="gold-autopilot")
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                if not paused():
                    self.step()
                self.error = None
            except Exception as e:  # noqa: BLE001 - keep the loop alive (a network blip, a missing table)
                if str(e) != self.error:
                    log.warning("autopilot pass failed: %s", e)
                self.error = str(e)
            self.last_pass = _now().isoformat()
            self._stop.wait(EVERY)

    def step(self, now: dt.datetime | None = None) -> list[dict]:
        """One pass: every open idea not yet handled gets a ticket and a confirm. Returns what it did."""
        from app.global_markets import paper
        from app.global_markets.agent import desk
        now = now or _now()
        uid = config.user_id()
        d = desk.db()
        ideas = d.select("global_agent_ideas", {"kind": eq("trade"), "state": eq("new"), "expires_at": f"gt.{now.isoformat()}",
                                                "created_at": f"gte.{self.started.isoformat()}"},
                         order="created_at", columns="id,side,ref_price,created_at")
        mine = {(o.get("params") or {}).get("idea_id") for o in d.select("global_orders", {"user_id": eq(uid), "leg": eq("entry")},
                                                                         columns="params")}
        done = []
        for i in ideas:
            if i["id"] in self.handled or i["id"] in mine:
                continue
            self.handled.add(i["id"])
            row = {"at": now.isoformat(), "idea_id": i["id"], "side": i["side"], "idea_at": i["created_at"],
                   "seen": i["ref_price"], "seconds_after_idea": round((now - dt.datetime.fromisoformat(i["created_at"])).total_seconds())}
            try:
                o = desk.ticket(uid, i["id"], now)
            except desk.AgentError as e:
                row.update(result="refused", why=str(e))
            else:
                if o["state"] != "proposed":
                    row.update(result=o["state"], why="a ticket for this idea already existed")
                else:
                    out = paper.approve(uid, o["id"], now=now)            # never the override: blocks stay blocked
                    v = out.get("risk_verdict") or {}
                    row.update(result=out["state"], order_id=o["id"], limit=(out.get("params") or {}).get("limit"),
                               lots=out.get("lots"), why="; ".join(v.get("reasons") or []) if out["state"] == "rejected" else "")
            log.info("autopilot %s idea %s: %s %s", i["side"], i["id"][:8], row["result"], row.get("why", "")[:120])
            self.decisions.appendleft(row)
            done.append(row)
        return done
