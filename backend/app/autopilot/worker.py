"""The autopilot loop. Every few seconds it looks for gold agent ideas that passed the checks and are still open, and for each
one it has not handled: makes the ticket exactly as you would (desk.ticket: priced now, capped at the most the idea is worth,
sized by the risk check) and confirms it, never with the override. A refused or blocked idea is recorded and not retried.

It never calls a model: the ideas come from the one gold agent in the main backend. Fills, stops, targets and the flat-by
are done by the main backend's paper loop, as for every paper order.

Prices (3 Dec 2026, the user's choice): with AUTOPILOT_TWELVEDATA_API_KEY set it prices tickets with its own Twelve Data key and
never the backend's, and with AUTOPILOT_GOLDAPI_WS_KEY it has its own GoldAPI stream as the backup. It needs a price only for the
seconds it takes to make and confirm a ticket, so the stream runs only when an idea is waiting and its own Twelve Data key is out
of credits today; the idea then waits up to STREAM_WAIT seconds for the stream. At 22:09 IST on 3 Dec its only source was the
shared Twelve Data key, which had run out, and it priced a ticket at the last stored bar, 16 hours old (the risk check blocked it)."""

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
STREAM_WAIT = 90.0          # seconds an idea waits for the autopilot's own GoldAPI stream when its Twelve Data key is out
STREAM_WANTED = 300.0       # how long a waiting idea keeps asking for the stream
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


def use_own_keys() -> dict:
    """This process's price keys: its own when set, so the backend's credits and tokens are never spent here."""
    from app.config import get_settings
    from app.global_markets.data import twelvedata
    key = get_settings().autopilot_twelvedata_api_key
    if key:
        twelvedata.use_only([key])
    return {"twelvedata": "own key" if key else "shared with the backend",
            "goldapi": "own key" if get_settings().autopilot_goldapi_ws_key else "none"}


def start_stream(pilot: "Autopilot"):
    """The autopilot's own GoldAPI stream (its own key and token count), wanted only while an idea waits for a price."""
    from app.config import get_settings
    from app.global_markets.data import goldstream, twelvedata
    key = get_settings().autopilot_goldapi_ws_key
    if not key:
        return None
    budget = goldstream.TokenBudget(goldstream.STATE_FILE.with_name(f"goldapi_tokens_{twelvedata.fp(key)}.json"))
    st = goldstream.stream = goldstream.GoldStream(key, budget=budget, wanted=pilot.wants_stream)
    st.start()
    return st


class Autopilot:
    def __init__(self):
        self.started = _now()
        self.decisions: collections.deque = collections.deque(maxlen=100)
        self.handled: set[str] = set()
        self.waiting: dict[str, float] = {}           # idea id -> when it began waiting for the GoldAPI stream
        self.stream_wanted_until = 0.0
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

    def wants_stream(self) -> bool:
        return time.time() < self.stream_wanted_until

    def _wait_for_stream(self, idea_id: str, now: dt.datetime) -> bool:
        """True while this idea should wait for the GoldAPI stream: the stream is set up but has no fresh price, the
        autopilot's Twelve Data key is out today, and the idea has waited less than STREAM_WAIT."""
        from app.global_markets.data import goldstream, twelvedata
        st = goldstream.stream
        if st is None or st.quote() is not None or not twelvedata.out_of_credits(now):
            return False
        first = self.waiting.setdefault(idea_id, now.timestamp())
        if now.timestamp() - first >= STREAM_WAIT:
            return False
        self.stream_wanted_until = time.time() + STREAM_WANTED
        return True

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
            if self._wait_for_stream(i["id"], now):
                continue                                                  # handled on a later pass, with a live price
            self.waiting.pop(i["id"], None)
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
