"""3 Dec 2026: entries planned ahead. The agent may say "buy only if price rises to X" (stop) or "dips to X" (limit); you
confirm the order in advance and it fills only if price gets there within 60 minutes, so the delay before you can click
stops mattering. Ideas to enter now work exactly as before."""

import datetime as dt

import pytest

from app.global_markets import paper, paper_sim as sim
from app.global_markets.agent import brain, desk

from .test_global_paper import _flat, at, bar, world  # noqa: F401 - world is a fixture

FACTS = {"price": {"last": 4000.0}, "typical_5m_move": 4.0, "levels": {"asia_low": 3999.0}}


def idea(entry="stop", price=4005.0, stop=3998.0, target=4025.0, level=3999.0):
    return {"decision": "trade", "side": "buy", "setup": "breakout", "stop": stop, "target": target, "why": ["x"],
            "entry": entry, "entry_price": price, "wrong_if": "", "wrong_if_level": level, "pass_reason": ""}


def test_the_checks_measure_a_planned_entry_from_its_own_price():
    assert brain.rule_check(FACTS, idea()) == []
    n = brain.plan(FACTS, idea())
    assert n["entry_type"] == "stop" and n["trigger"] == 4005.0 and n["fill"] == 4005.3 and n["entry"] == 4000.0
    assert "must be above the last price" in brain.rule_check(FACTS, idea(price=3999.0))[0]       # a buy-stop sits above
    assert "must be below the last price" in brain.rule_check(FACTS, idea(entry="limit", price=4001.0, stop=3990.0, level=3995.0))[0]
    far = brain.rule_check(FACTS, idea(price=4020.0, stop=4012.0, target=4060.0, level=4013.0))
    assert any("typical 5-minute moves" in x for x in far)                                        # 20 away is 5 typical moves
    thin = brain.rule_check(FACTS, idea(target=4012.0))
    assert any("reward is only" in x for x in thin)                                               # 1.5 is measured from 4005


def test_a_buy_stop_fills_at_its_trigger_or_the_gap_and_never_past_the_cap():
    q = sim.Quotes(0.6, 0.1)
    t = int(at(14).timestamp())
    up = [bar(14, 0, 4001, 4003, 4000, 4002), bar(14, 1, 4002, 4006, 4001, 4005)]
    f = sim.stop_entry_fill("buy", 4005.0, 4008.0, t, up, q)
    assert (f.price, f.reason) == (4005.1, "entry") and f.t == up[1].t
    gap = [bar(14, 0, 4006.5, 4007, 4006, 4007)]                                    # opens beyond: fills at the open
    assert sim.stop_entry_fill("buy", 4005.0, 4008.0, t, gap, q).price == round(4006.5 + 0.3 + 0.1, 2)
    assert sim.stop_entry_fill("buy", 4005.0, 4006.0, t, gap, q).reason == "beyond cap"
    assert sim.stop_entry_fill("buy", 4005.0, 4008.0, t, up[:1], q) is None


def test_a_planned_ticket_waits_after_you_confirm_and_fills_when_price_comes(world):
    fdb, mkt = world
    _flat(mkt, at(13, 50), 10, 4000.0)
    o = paper.propose("u1", symbol="XAUUSD", side="buy", stop=3998, target=4025, cap=4008.0,
                      planned={"type": "stop", "price": 4005.0})
    p = o["params"]
    assert (p["type"], p["planned"], p["trigger"], p["limit"], p["expire_seconds"]) == ("STOP", "stop", 4005.0, 4005.0, 3600)
    mkt.now = at(14, 0, 30)
    assert paper.approve("u1", o["id"])["state"] == "working"                     # no fill at the confirm: price is below it
    _flat(mkt, at(14, 0), 20, 4001.0)
    mkt.now = at(14, 21)
    assert paper.tick()["filled"] == 0                                            # 20 quiet minutes: still waiting
    mkt.all.append(bar(14, 21, 4002, 4006, 4001.5, 4005.5))
    mkt.now = at(14, 22, 5)
    assert paper.tick()["filled"] == 1
    t = fdb.tables["global_trades"][0]
    assert t["entry"] == 4005.1 and t["entry_context"]["stop"] == 3998


def test_a_planned_stop_already_reached_is_refused_and_the_order_expires_after_an_hour(world):
    fdb, mkt = world
    _flat(mkt, at(13, 50), 10, 4000.0)
    with pytest.raises(paper.PaperError, match="already reached the planned entry"):
        paper.propose("u1", symbol="XAUUSD", side="buy", stop=3990, target=4025, planned={"type": "stop", "price": 4000.2})
    o = paper.propose("u1", symbol="XAUUSD", side="buy", stop=3998, target=4025, planned={"type": "stop", "price": 4005.0})
    mkt.now = at(14, 0, 30)
    paper.approve("u1", o["id"])
    _flat(mkt, at(14, 0), 62, 4001.0)
    mkt.now = at(15, 2, 5)
    assert paper.tick()["expired"] == 1
    assert "within 60 minutes" in fdb.tables["global_orders"][0]["params"]["expired_because"]


def test_the_scorekeeper_judges_a_planned_idea_only_once_price_reached_it():
    made = dt.datetime(2026, 11, 3, 14, 0, tzinfo=dt.timezone.utc)
    row = {"created_at": made.isoformat(), "side": "buy", "ref_price": 4000.0, "stop": 3998.0, "target": 4025.0,
           "proposal": {"entry": "stop", "entry_price": 4005.0}}
    quiet = [bar(14 + i // 60, i % 60, 4000, 4001, 3999.5, 4000) for i in range(70)]
    assert desk.outcome(row, quiet, made + dt.timedelta(hours=2))["status"] == "not triggered"
    run = quiet[:5] + [bar(14, 5, 4002, 4006, 4001.5, 4005.5)] + [bar(14, 6 + i, 4006 + 3 * i, 4008 + 3 * i, 4005 + 3 * i, 4007 + 3 * i) for i in range(10)]
    o = desk.outcome(row, run, made + dt.timedelta(hours=2))
    assert o["reason"] == "target" and o["r"] == round((4025.0 - (4005.0 + 0.1)) / 7.0, 2)


def test_a_working_order_fills_on_the_live_price_between_bars_but_never_on_one_from_before_you_confirmed(world, monkeypatch):
    """3 Dec 2026: a buy-limit at 3,722.06 missed a dip to 3,721.35 that came in the very minute it was confirmed."""
    from app.global_markets.data import feed
    fdb, mkt = world
    _flat(mkt, at(13, 50), 10, 4000.0)
    o = paper.propose("u1", symbol="XAUUSD", side="buy", stop=3990, target=4025, planned={"type": "limit", "price": 3998.0})
    mkt.now = at(14, 0, 30)
    assert paper.approve("u1", o["id"])["state"] == "working"
    before = feed.Quote(3997.0, at(14, 0, 20).timestamp(), "test")                 # a dip seen before the confirm: ignored
    monkeypatch.setattr(feed, "stream_quote", lambda: before)
    mkt.now = at(14, 0, 32)
    assert paper.tick()["filled"] == 0
    dip = feed.Quote(3997.5, at(14, 0, 40).timestamp(), "test")                   # ask 3997.80, after the confirm: fills
    monkeypatch.setattr(feed, "stream_quote", lambda: dip)
    mkt.now = at(14, 0, 45)
    assert paper.tick()["filled"] == 1
    t = fdb.tables["global_trades"][0]
    assert t["entry"] == round(3997.8 + 0.1, 2)                                   # the ask plus slippage, within the limit


def test_a_working_stop_fills_on_the_live_price_once_it_reaches_the_trigger(world, monkeypatch):
    from app.global_markets.data import feed
    fdb, mkt = world
    _flat(mkt, at(13, 50), 10, 4000.0)
    o = paper.propose("u1", symbol="XAUUSD", side="buy", stop=3998, target=4025, cap=4008.0,
                      planned={"type": "stop", "price": 4005.0})
    mkt.now = at(14, 0, 30)
    paper.approve("u1", o["id"])
    monkeypatch.setattr(feed, "stream_quote", lambda: feed.Quote(4004.0, at(14, 0, 40).timestamp(), "test"))
    mkt.now = at(14, 0, 45)
    assert paper.tick()["filled"] == 0                                            # ask 4004.30: not there yet
    monkeypatch.setattr(feed, "stream_quote", lambda: feed.Quote(4005.0, at(14, 0, 50).timestamp(), "test"))
    mkt.now = at(14, 0, 55)
    assert paper.tick()["filled"] == 1 and fdb.tables["global_trades"][0]["entry"] == round(4005.3 + 0.1, 2)


def test_a_breakout_stop_must_sit_a_quarter_typical_move_beyond_the_level_it_breaks():
    """3 Dec 2026: a buy-stop $0.61 above the day's high (3,755.59) filled on a bare touch, then nearly stopped out."""
    facts = {"price": {"last": 4000.0}, "typical_5m_move": 4.0, "levels": {"asia_low": 3999.0, "today_high": 4004.5}}
    thin = brain.rule_check(facts, idea(price=4005.0))                 # 0.50 above today's high; needs 1.00
    assert any("only 0.50 above today's high (4004.5)" in x for x in thin)
    assert brain.rule_check(facts, idea(price=4005.6)) == []           # 1.10 beyond: fine
    assert brain.rule_check({**facts, "levels": {"asia_low": 3999.0, "today_high": 4008.0}}, idea()) == []  # below it: not breaking it


def test_a_planned_limit_further_than_a_quarter_percent_away_is_not_blocked_as_an_unfair_fill(world):
    """3 Dec 2026: a planned buy-limit 0.41% below the price was blocked as "too far to be a fair fill"; gold then dipped
    through it and rallied $30. A planned entry is meant to wait away from the price."""
    fdb, mkt = world
    _flat(mkt, at(13, 50), 10, 4000.0)
    o = paper.propose("u1", symbol="XAUUSD", side="buy", stop=3975, target=4040, planned={"type": "limit", "price": 3985.0})
    assert not any("fair fill" in r for r in o["risk_verdict"]["reasons"]), o["risk_verdict"]
    plain = paper.propose("u1", symbol="XAUUSD", side="buy", stop=3975, target=4041, lots=0.01)
    assert plain["params"]["limit"] > 3999                                   # an ordinary ticket is still priced at the market
