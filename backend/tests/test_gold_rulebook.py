"""3 Dec 2026: the gold paper rulebook is counted, never enforced. Each break is stored, counted and told at once."""

import datetime as dt

import pytest

from app.global_markets import paper, rulebook

from .test_global_paper import _flat, at, world  # noqa: F401 - world is a fixture


@pytest.fixture
def heard(monkeypatch, world):
    monkeypatch.setattr(rulebook, "START", dt.datetime(2026, 11, 1, tzinfo=dt.timezone.utc))
    got = []
    monkeypatch.setattr(rulebook, "listeners", [lambda uid, brk: got.append((uid, brk))])
    return got


def test_your_own_ticket_is_counted_and_told_but_still_goes_through(world, heard):
    fdb, mkt = world
    _flat(mkt, at(13, 50), 10, 4000.0)
    o = paper.propose("u1", symbol="XAUUSD", side="buy", stop=3990, target=4020)
    mkt.now = at(14, 0, 30)
    out = paper.approve("u1", o["id"])
    assert out["state"] == "working"                                   # not blocked
    assert [b["rule"] for b in out["rule_breaks"]] == ["agent_only"] and out["rule_breaks"][0]["number"] == 3
    assert heard[0][0] == "u1" and "your own ticket" in heard[0][1]["detail"]
    ev = [r for r in fdb.tables["risk_events"] if r["kind"] == rulebook.KIND]
    assert len(ev) == 1 and ev[0]["detail"]["total"] == 1


def test_an_idea_ticket_taken_by_the_rules_breaks_nothing(world, heard):
    fdb, mkt = world
    _flat(mkt, at(13, 50), 10, 4000.0)
    o = paper.propose("u1", symbol="XAUUSD", side="buy", stop=3990, target=4020, idea={"id": "idea-1"})
    mkt.now = at(14, 0, 30)
    assert paper.approve("u1", o["id"])["rule_breaks"] == [] and heard == []
    paper.cancel("u1", o["id"])
    again = paper.propose("u1", symbol="XAUUSD", side="buy", stop=3990, target=4020, idea={"id": "idea-1"})
    assert [b["rule"] for b in paper.approve("u1", again["id"])["rule_breaks"]] == ["reentry"]


def test_closing_by_hand_and_changing_limits_are_counted_the_kill_switch_is_not(world, heard):
    fdb, mkt = world
    _flat(mkt, at(13, 50), 10, 4000.0)
    o = paper.propose("u1", symbol="XAUUSD", side="buy", stop=3990, target=4020, idea={"id": "idea-2"})
    mkt.now = at(14, 0, 30)
    paper.approve("u1", o["id"])
    _flat(mkt, at(14, 0), 3, 4000.0)
    mkt.now = at(14, 3, 5)
    paper.tick()
    t = fdb.tables["global_trades"][0]
    out = paper.close_position("u1", t["id"])
    assert [b["rule"] for b in out["rule_breaks"]] == ["manual_exit"]
    assert [b["rule"] for b in paper.update_limits("u1", {"max_loss_per_trade": 30})["rule_breaks"]] == ["limits_changed"]
    assert rulebook.on_close("u1", "t", "kill switch") == [] and rulebook.on_close("u1", "t", "flat-by") == []
    card = rulebook.scorecard("u1")
    counts = {r["id"]: r["count"] for r in card["rules"]}
    assert counts["manual_exit"] == 1 and counts["limits_changed"] == 1 and counts["override"] == 0
    assert card["confirmed"] == 1 and card["confirmed_clean"] == 1 and card["recent"][0]["rule"] == "limits_changed"


def test_a_break_never_undoes_the_action(world, monkeypatch):
    fdb, mkt = world
    monkeypatch.setattr(rulebook, "on_confirm", lambda *a: 1 / 0)
    _flat(mkt, at(13, 50), 10, 4000.0)
    o = paper.propose("u1", symbol="XAUUSD", side="buy", stop=3990, target=4020)
    mkt.now = at(14, 0, 30)
    out = paper.approve("u1", o["id"])
    assert out["state"] == "working" and out["rule_breaks"] == []
