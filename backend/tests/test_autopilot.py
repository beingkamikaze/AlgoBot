"""3 Dec 2026: the gold paper autopilot confirms each open agent idea once, never with the override, on its own account,
and makes no model calls."""

import datetime as dt
import subprocess
import sys

import pytest

from app.autopilot import config, worker
from app.global_markets import paper
from app.global_markets.agent import desk
from app.global_markets.risk import AccountState

from .fakes import FakeDB

NOW = dt.datetime(2026, 12, 3, 15, 0, tzinfo=dt.timezone.utc)


@pytest.fixture
def setup(monkeypatch):
    d = FakeDB()
    monkeypatch.setattr(desk, "db", lambda: d)
    monkeypatch.setattr(config, "user_id", lambda: "auto")
    calls = {"ticket": [], "approve": []}

    def ticket(uid, idea_id, now=None):
        calls["ticket"].append((uid, idea_id))
        if idea_id == "late":
            raise desk.AgentError("price has moved +5.13 since the idea")
        return d.insert("global_orders", {"id": f"o-{idea_id}", "user_id": uid, "leg": "entry", "state": "proposed",
                                          "params": {"idea_id": idea_id}})[0]

    def approve(uid, order_id, override=False, reason="", now=None):
        calls["approve"].append((uid, order_id, override))
        return {"state": "working", "lots": 0.01, "params": {"limit": 3760.0}, "risk_verdict": {"verdict": "PASS", "reasons": []}}

    monkeypatch.setattr(desk, "ticket", ticket)
    monkeypatch.setattr(paper, "approve", approve)
    for i, made in (("old", NOW - dt.timedelta(minutes=30)), ("a", NOW - dt.timedelta(seconds=20)), ("late", NOW - dt.timedelta(seconds=10))):
        d.insert("global_agent_ideas", {"id": i, "kind": "trade", "state": "new", "side": "buy", "ref_price": 3760.0,
                                        "created_at": made.isoformat(), "expires_at": (NOW + dt.timedelta(minutes=5)).isoformat()})
    pilot = worker.Autopilot()
    pilot.started = NOW - dt.timedelta(minutes=5)                       # ideas from before it started are left alone
    return pilot, calls


def test_each_open_idea_is_confirmed_once_and_never_with_the_override(setup):
    pilot, calls = setup
    done = pilot.step(NOW)
    assert [r["result"] for r in done] == ["working", "refused"]
    assert calls["ticket"] == [("auto", "a"), ("auto", "late")] and calls["approve"] == [("auto", "o-a", False)]
    assert done[0]["seconds_after_idea"] == 20 and "price has moved" in done[1]["why"]
    assert pilot.step(NOW) == []                                         # handled: never twice


def test_leverage_lets_a_small_account_hold_one_ounce_and_yours_stays_without():
    from app.global_markets.instruments import resolve
    from app.global_markets.risk import Limits, OrderRequest, PriceInfo, check
    from app.global_markets.costs import CostModel
    o = OrderRequest(resolve("XAUUSD"), "buy", 0.01, 3760.0, 3745.0, 3790.0)
    px = PriceInfo(3759.7, 5, "spot")
    when = dt.datetime(2026, 12, 3, 9, 0, tzinfo=dt.timezone.utc)
    small = AccountState(capital=235.29)
    assert any("no leverage on paper" in r for r in check(o, Limits(), small, when, px, CostModel()).reasons)
    levered = AccountState(capital=235.29, leverage=100)
    v = check(o, Limits(), levered, when, px, CostModel())
    assert not any("capital" in r or "margin" in r for r in v.reasons) and v.numbers["margin"] == 37.6


def test_the_autopilot_process_loads_no_model_client_and_no_loops():
    code = ("import sys; import app.autopilot.main; "
            "print([m for m in ('app.ai.client', 'app.main', 'app.telegram.service') if m in sys.modules])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
    assert out == "[]"


def test_own_twelvedata_key_replaces_the_shared_ones(monkeypatch):
    """3 Dec 2026: with AUTOPILOT_TWELVEDATA_API_KEY the autopilot spends only its own key, whatever a caller passes."""
    from app.config import get_settings
    from app.global_markets.data import twelvedata
    monkeypatch.setattr(twelvedata, "_only", [])
    s = get_settings()
    monkeypatch.setattr(s, "twelvedata_api_key", "shared-main")
    monkeypatch.setattr(s, "twelvedata_extra_keys", "shared-extra")
    monkeypatch.setattr(s, "autopilot_twelvedata_api_key", "pilot-own")
    monkeypatch.setattr(s, "autopilot_goldapi_ws_key", "")
    assert twelvedata.keys() == ["shared-main", "shared-extra"]
    assert worker.use_own_keys() == {"twelvedata": "own key", "goldapi": "none"}
    assert twelvedata.keys() == ["pilot-own"] and twelvedata.keys("shared-main") == ["pilot-own"]


class _Stream:
    def __init__(self, live=None):
        self.live = live

    def quote(self):
        return self.live


def test_an_idea_waits_for_the_stream_only_while_twelve_data_is_out(setup, monkeypatch):
    from app.global_markets.data import goldstream, twelvedata
    pilot, calls = setup
    out = {"v": True}
    monkeypatch.setattr(twelvedata, "out_of_credits", lambda now=None: out["v"])
    monkeypatch.setattr(goldstream, "stream", _Stream())
    assert pilot.step(NOW) == [] and calls["ticket"] == []                # no price yet: the ideas wait, and ask for the stream
    assert pilot.wants_stream()
    monkeypatch.setattr(goldstream, "stream", _Stream({"mid": 3760.0}))  # the stream is live: now they are handled
    assert [r["result"] for r in pilot.step(NOW + dt.timedelta(seconds=10))] == ["working", "refused"]


def test_an_idea_does_not_wait_forever_or_when_twelve_data_has_credits(setup, monkeypatch):
    from app.global_markets.data import goldstream, twelvedata
    pilot, _ = setup
    monkeypatch.setattr(goldstream, "stream", _Stream())
    out = {"v": False}
    monkeypatch.setattr(twelvedata, "out_of_credits", lambda now=None: out["v"])
    assert not pilot._wait_for_stream("x", NOW)                          # Twelve Data has credits: no wait
    out["v"] = True
    assert pilot._wait_for_stream("y", NOW)
    assert not pilot._wait_for_stream("y", NOW + dt.timedelta(seconds=worker.STREAM_WAIT))   # waited long enough: go ahead
