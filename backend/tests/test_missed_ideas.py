"""3 Dec 2026: agent ideas that passed the checks but were not taken, sorted by why, and what they would have done."""

import pytest

from app.global_markets.agent import desk, missed

from .fakes import FakeDB

AT = "2026-12-03T10:00:00+00:00"


@pytest.fixture
def fdb(monkeypatch):
    d = FakeDB()
    monkeypatch.setattr(desk, "db", lambda: d)
    for i, (state, r) in enumerate([("expired", 1.5), ("expired", -1.0), ("expired", 2.0), ("expired", -1.05),
                                    ("expired", 1.0), ("expired", 0.5), ("vetoed", 3.0), ("new", None)]):
        d.insert("global_agent_ideas", {"id": f"i{i}", "kind": "trade", "state": state, "side": "buy", "created_at": AT,
                                        "outcome": {"status": "done", "r": r} if r is not None else None})
    order = lambda oid, idea, state, approved=None, made="2026-12-03T10:01:00+00:00": d.insert(  # noqa: E731
        "global_orders", {"id": oid, "user_id": "u1", "leg": "entry", "state": state, "created_at": made, "approved_at": approved,
                          "params": {"idea_id": idea}})
    order("o0", "i0", "filled", "2026-12-03T10:01:30+00:00")            # taken
    order("o1", "i1", "expired", "2026-12-03T10:01:30+00:00")           # confirmed, never filled
    order("o2", "i2", "rejected")                                       # ticket not confirmed
    d.insert("risk_events", {"user_id": "u1", "kind": desk.REFUSED, "detail": {"idea_id": "i3", "kind": "late"}})
    d.insert("risk_events", {"user_id": "u1", "kind": desk.REFUSED, "detail": {"idea_id": "i4", "kind": "failed"}})
    return d


def test_each_missed_idea_is_counted_once_under_why_it_was_not_taken(fdb):
    led = missed.ledger("u1")
    by = {x["id"]: x for x in led["reasons"]}
    assert led["ideas"] == 6                                             # turned-down and still-open ideas are left out
    assert led["taken"]["ideas"] == 1 and led["missed"]["ideas"] == 5
    assert by["late_fill"]["ideas"] == 1 and by["late_fill"]["would_have_lost"] == 1
    assert by["not_confirmed"]["ideas"] == 1 and by["not_confirmed"]["r_missed"] == 2.0
    assert by["refused_late"]["ideas"] == 1 and by["refused_late"]["r_avoided"] == 1.05
    assert by["refused_broken"]["ideas"] == 1 and by["never_tried"]["ideas"] == 1
    assert led["missed"]["would_have_won"] == 3 and led["missed"]["net_r"] == round(-1.0 + 2.0 - 1.05 + 1.0 + 0.5, 2)
    assert led["delays"]["idea_to_ticket_min"] == 1.0 and led["delays"]["ticket_to_confirm_min"] == 0.5


def test_a_refusal_is_recorded_with_its_reason():
    assert desk.refusal_kind("price has moved +5.13 since the idea") == "late"
    assert desk.refusal_kind("price has run past the most this idea is worth") == "late"
    assert desk.refusal_kind("this idea has already failed: its stop was reached") == "failed"
    assert desk.refusal_kind("something new") == "other"
