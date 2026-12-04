"""The gold agent: the watcher's facts and triggers, the strategist / rules / reviewer chain, the look budget, tickets that
still need the risk check and your confirmation, and the scorekeeper. GPT-5 is replaced by a scripted fake."""

from __future__ import annotations

import datetime as dt
import inspect
from types import SimpleNamespace

import pytest

from app.global_markets import paper
from app.global_markets.agent import brain, desk, snapshot
from app.market.models import Bar

from .fakes import FakeDB

UTC = dt.timezone.utc
SUN = dt.datetime(2026, 11, 1, 23, 0, tzinfo=UTC)      # Monday's trading day opens (winter: New York is UTC-5)
TUE_OPEN = dt.datetime(2026, 11, 2, 23, 0, tzinfo=UTC)  # Tuesday's trading day opens
LONDON = dt.datetime(2026, 11, 3, 8, 0, tzinfo=UTC)
NOW = dt.datetime(2026, 11, 3, 8, 30, tzinfo=UTC)        # inside the entry window


def path(t: dt.datetime) -> float:
    """Flat near 4000 until London opens on Tuesday, then rising 0.10 a minute."""
    if t < LONDON:
        return 4000.0
    return round(4000.0 + 0.1 * (t - LONDON).total_seconds() / 60, 2)


def one_minute(until: dt.datetime) -> list[Bar]:
    out, t = [], SUN
    while t < until:
        p = path(t)
        if not (dt.datetime(2026, 11, 2, 22, 0, tzinfo=UTC) <= t < TUE_OPEN):   # the daily break
            out.append(Bar(int(t.timestamp()), p, p + 1.0, p - 1.0, p, 0, True))
        t += dt.timedelta(minutes=1)
    return out


def group(m1: list[Bar], secs: int) -> list[Bar]:
    out: dict[int, list] = {}
    for b in m1:
        k = b.t - b.t % secs
        if k not in out:
            out[k] = [b.o, b.h, b.l, b.c]
        else:
            g = out[k]
            g[1], g[2], g[3] = max(g[1], b.h), min(g[2], b.l), b.c
    return [Bar(k, *v, 0, True) for k, v in sorted(out.items())]


def market(until: dt.datetime) -> dict:
    m1 = one_minute(until)
    return {"1m": m1, "5m": group(m1, 300), "15m": group(m1, 900), "1h": group(m1, 3600)}


class FakeModel:
    """Scripted GPT-5: the strategist's and reviewer's answers, and a record of the calls."""

    def __init__(self, strategist: dict | None = None, reviewer: dict | None = None):
        self.answers = {"global_agent_strategist": strategist or PASS, "global_agent_reviewer": reviewer or OK}
        self.calls: list[str] = []

    def __call__(self, system, user, schema, *, name, purpose, **kw):
        self.calls.append(name)
        return dict(self.answers[name])


PASS = {"decision": "pass", "side": "none", "setup": "other", "stop": 0, "target": 0, "why": [], "wrong_if": "", "wrong_if_level": 0,
        "pass_reason": "Nothing clear yet: price is drifting."}
OK = {"verdict": "ok", "concerns": [], "summary": "No serious problem found."}


def buy(price: float, stop_off: float = 4.0, target_off: float = 8.0, why=None) -> dict:
    return {"decision": "trade", "side": "buy", "setup": "breakout", "stop": price - stop_off, "target": price + target_off,
            "why": why or ["Price has risen above the Asian high since London opened", "The 5m trend is up"],
            "wrong_if": "A close back inside the Asian range", "wrong_if_level": price - stop_off, "pass_reason": ""}


@pytest.fixture
def fdb(monkeypatch):
    d = FakeDB()
    monkeypatch.setattr(desk, "db", lambda: d)
    monkeypatch.setattr(desk, "get_settings", lambda: SimpleNamespace(
        global_agent_enabled=True, llm_configured=True, global_agent_looks_per_day=16, global_agent_cooldown_minutes=30,
        global_agent_fast_cooldown_minutes=5,
        global_agent_asia_looks=8, global_agent_late_looks=0))
    monkeypatch.setattr(desk, "chat_model", lambda: "gpt-5")
    monkeypatch.setattr(desk.feed, "default_source", lambda: "spot")
    desk.state.update(last_facts=None, last_look=None, status="", error=None, restored=True)   # tests opt in to the restart restore
    return d


def look(now: dt.datetime, model: FakeModel, force: bool = False):
    return desk.think(now, force=force, bars_by_tf=market(now), headlines=[], call=model)


# ---------------------------------------------------------------- the watcher

def test_the_snapshot_uses_only_closed_bars_and_measures_levels_and_trends():
    bars = market(NOW + dt.timedelta(minutes=30))                     # bars beyond "now" must be ignored
    f = snapshot.build(NOW, bars, source="spot", headlines=[{"ist": "13:55 IST", "title": "Gold firms"}])
    assert f["price"]["last"] == path(NOW - dt.timedelta(minutes=1)) == 4002.9
    assert f["price"]["bar_closed_ny"] == "03:30" and f["now"]["session"] == "london"
    assert f["levels"]["asia_high"] == 4001.0 and f["levels"]["yesterday_high"] == 4001.0
    assert f["trend"]["5m"]["direction"] == "up" and f["typical_5m_move"] > 0
    assert f["recent_5m_bars"][-1]["closed_ny"] == "03:30" and len(f["recent_5m_bars"]) == 12
    assert f["window"]["flat_by_ny"] == "13:00" and f["headlines"][0]["title"] == "Gold firms"


def test_triggers_fire_on_news_in_the_market_and_stay_quiet_otherwise():
    a = snapshot.build(NOW, market(NOW), source="spot", headlines=[])
    assert snapshot.triggers(None, a, None, NOW) == ["first look of the trading day"]
    assert snapshot.triggers(a, a, NOW, NOW + dt.timedelta(minutes=5)) == []
    assert "routine check" in snapshot.triggers(a, a, NOW, NOW + dt.timedelta(minutes=61))[0]
    b = {**a, "price": {**a["price"], "last": 4010.0}, "levels": {**a["levels"], "asia_high": 4005.0}}
    assert "price rose through the Asian high (4005.0)" in snapshot.triggers(a, b, NOW, NOW)
    c = {**a, "headlines": [{"ist": "x", "title": "Fed surprises markets"}]}
    assert snapshot.triggers(a, c, NOW, NOW) == ["new headline: Fed surprises markets"]


# ---------------------------------------------------------------- the agents and the rules

def test_a_pass_is_stored_with_its_reason_and_the_reviewer_is_not_called(fdb):
    model = FakeModel()
    idea = look(NOW, model)
    assert model.calls == ["global_agent_strategist"]
    assert (idea["kind"], idea["state"], idea["triggers"]) == ("pass", "passed", ["first look of the trading day"])
    assert idea["proposal"]["pass_reason"].startswith("Nothing clear")


def test_a_good_idea_is_reviewed_and_lives_for_ten_minutes(fdb):
    model = FakeModel(strategist=buy(4002.9))
    idea = look(NOW, model)
    assert model.calls == ["global_agent_strategist", "global_agent_reviewer"]
    assert (idea["kind"], idea["state"], idea["side"], idea["stop"], idea["target"]) == ("trade", "new", "buy", 3998.9, 4010.9)
    assert idea["expires_at"].startswith("2026-11-03T08:40")
    assert idea["proposal"]["plan"] == {"entry": 4002.9, "fill": 4003.2, "stop": 3998.9, "target": 4010.9, "risk": 4.3, "reward": 7.7,
                                        "reward_risk": 1.79}
    assert idea["review"]["by"] == "reviewer" and idea["facts"]["price"]["last"] == 4002.9
    assert desk.expire(NOW + dt.timedelta(minutes=11)) == 1


def test_the_rules_veto_bad_stops_thin_rewards_and_made_up_numbers_without_asking_the_reviewer(fdb):
    f = snapshot.build(NOW, market(NOW), source="spot", headlines=[])
    assert brain.rule_check(f, buy(4002.9, stop_off=-1)) == ["for a buy the stop must be below the price and the target above it"]
    assert "inside ordinary noise" in brain.rule_check(f, buy(4002.9, stop_off=0.5, target_off=2))[0]
    assert "reward is only 0.86 times the risk from the ask (4003.20)" in brain.rule_check(f, buy(4002.9, stop_off=4, target_off=4))[0]
    made_up = buy(4002.9, why=["Gold usually bounces from 4321.5"])
    assert "not in the facts: 4321.5" in brain.rule_check(f, made_up)[0]
    model = FakeModel(strategist=made_up)
    idea = look(NOW, model)
    assert model.calls == ["global_agent_strategist"]
    assert idea["state"] == "vetoed" and idea["review"]["by"] == "rules"


def test_the_reviewer_can_veto_but_never_approve(fdb):
    idea = look(NOW, FakeModel(strategist=buy(4002.9), reviewer={"verdict": "reject", "concerns": ["chasing"],
                                                                   "summary": "Too late."}))
    assert idea["state"] == "vetoed"
    with pytest.raises(desk.AgentError, match="turned down"):
        desk.ticket("u1", idea["id"], NOW)
    assert "approve" not in REVIEWER_WORDS


REVIEWER_WORDS = brain.REVIEWER_SCHEMA["properties"]["verdict"]["enum"]


def test_the_agent_looks_only_when_something_happened_and_keeps_to_its_budget(fdb, monkeypatch):
    model = FakeModel()
    assert look(NOW, model) is not None                                        # first look of the day
    assert look(NOW + dt.timedelta(minutes=5), model) is None                  # nothing new
    assert look(NOW + dt.timedelta(minutes=5), model, force=True) is not None  # you asked
    assert len(model.calls) == 2
    assert look(dt.datetime(2026, 11, 3, 7, 30, tzinfo=UTC), FakeModel()) is None   # before London: outside the window
    with pytest.raises(desk.AgentError, match="closed"):
        look(dt.datetime(2026, 11, 7, 12, 0, tzinfo=UTC), FakeModel(), force=True)  # Saturday
    monkeypatch.setattr(desk, "looks_today", lambda now: 16)
    desk.state.update(last_facts=None, last_look=None)                         # something to look at: a fresh day
    assert look(NOW + dt.timedelta(minutes=40), FakeModel()) is None and "looks are used" in desk.state["status"]
    assert look(NOW + dt.timedelta(minutes=41), FakeModel(), force=True) is not None   # a look you ask for is never refused


def test_the_agent_code_never_sizes_or_places_a_trade():
    src = inspect.getsource(desk) + inspect.getsource(brain)
    assert "approve(" not in src and "max_lots" not in src and "lots=" not in src
    assert "paper.propose(" in inspect.getsource(desk._ticket)                # a ticket only: you still confirm it


# ---------------------------------------------------------------- tickets

@pytest.fixture
def both(fdb, monkeypatch):
    clock = {"now": NOW}
    bars = market(NOW + dt.timedelta(minutes=30))
    monkeypatch.setattr(paper, "db", lambda: fdb)
    monkeypatch.setattr(paper, "bars", lambda s, src: [b for b in bars["1m"] if b.t + 60 <= clock["now"].timestamp()])
    monkeypatch.setattr(paper, "_now", lambda: clock["now"])
    monkeypatch.setattr(paper.feed, "default_source", lambda: "spot")
    monkeypatch.setattr(paper, "_headlines", lambda symbol: [])
    return fdb, clock


def test_an_idea_becomes_an_ordinary_ticket_that_says_it_is_untested(both):
    fdb, clock = both
    idea = look(NOW, FakeModel(strategist=buy(4002.9)))
    o = desk.ticket("u1", idea["id"], NOW + dt.timedelta(minutes=1))
    p = o["params"]
    assert o["state"] == "proposed" and p["idea_id"] == idea["id"]           # still needs your confirmation
    assert (p["stop"], p["target"]) == (3998.9, 4010.9) and p["lots"] > 0     # sized by the risk engine, not the agent
    assert p["card"]["source"] == "Gold agent idea (breakout, untested)" and p["card"]["confidence"]["grade"] == "low"


def test_a_ticket_is_refused_once_price_has_run_past_what_the_idea_is_worth(both):
    fdb, clock = both
    idea = look(NOW, FakeModel(strategist=buy(4002.9, stop_off=2.5, target_off=5)))
    clock["now"] = NOW + dt.timedelta(minutes=9)          # price now 4003.8: the ask 4004.1 is past the 1.5R cap 4003.4
    with pytest.raises(desk.AgentError, match="run past the most"):
        desk.ticket("u1", idea["id"], clock["now"])
    with pytest.raises(desk.AgentError, match="expired"):
        desk.ticket("u1", idea["id"], NOW + dt.timedelta(minutes=11))


def test_price_moving_against_an_idea_is_not_refused_while_it_holds(both, monkeypatch):
    """4 Dec 2026: a sell refused for moving $3.79 against it (over a fixed 0.3 of its risk), less than one ordinary
    5-minute bar, while it had not failed and was not near its stop. The fixed limit is gone."""
    from app.global_markets.data import feed as gold_feed
    fdb, clock = both
    idea = look(NOW, FakeModel(strategist=buy(4002.9, stop_off=4, target_off=8)))     # stop 3998.9, target 4010.9
    clock["now"] = NOW + dt.timedelta(minutes=5)
    monkeypatch.setattr(gold_feed, "watch_quote", lambda symbol="XAUUSD": gold_feed.Quote(4001.5, clock["now"].timestamp() - 2, "test"))
    monkeypatch.setattr(paper, "idea_failed", lambda *a, **k: None)
    o = desk.ticket("u1", idea["id"], clock["now"])           # moved -1.40, over the old 0.3 x 4.00 = 1.20
    assert o["params"]["last_price"] == 4001.5 and o["params"]["stop"] == 3998.9


# ---------------------------------------------------------------- the scorekeeper

def _bar(t: dt.datetime, o, h, lo, c) -> Bar:
    return Bar(int(t.timestamp()), o, h, lo, c, 0, True)


def test_outcomes_count_costs_and_take_the_stop_first():
    made = NOW
    idea = {"created_at": made.isoformat(), "side": "buy", "ref_price": 4000.0, "stop": 3996.0, "target": 4008.0}
    up = [_bar(made + dt.timedelta(minutes=i), 4000, 4000.5 + i, 3999.5, 4000 + i) for i in range(12)]
    o = desk.outcome(idea, up, made + dt.timedelta(minutes=15))
    assert o["reason"] == "target" and o["r"] == round((4008.0 - 4000.4) / 4.0, 2)      # entry pays half spread + slippage
    both_ways = [_bar(made, 4000, 4010, 3990, 4000)]
    assert desk.outcome(idea, both_ways, made)["reason"] == "stop"
    assert desk.outcome(idea, [_bar(made, 4000, 4001, 3999, 4000)], made) is None         # still running
    flat = dt.datetime(2026, 11, 3, 18, 0, tzinfo=UTC)                                   # 13:00 New York
    quiet = [_bar(made + dt.timedelta(minutes=i), 4000.2, 4001, 3999, 4000.2)
             for i in range(int((flat - made).total_seconds() // 60) + 1)]
    o = desk.outcome(idea, quiet, flat + dt.timedelta(minutes=5))
    assert o["reason"] == "flat-by" and o["exit"] == 3999.8 and o["scorer"] == desk.SCORER


def test_an_idea_enters_at_the_first_price_after_it_appeared_not_the_price_the_agent_saw():
    """4 Dec 2026 (version 2): the agent saw 4000, but by the time the idea appeared price was 4003.5 and then ran to target.
    Version 1 scored +1.92R from 4000; from the real price it is (4010 - 4003.9) / 8.5 = +0.72R."""
    made = NOW + dt.timedelta(seconds=40)
    idea = {"created_at": made.isoformat(), "side": "buy", "ref_price": 4000.0, "stop": 3995.0, "target": 4020.0}
    before = _bar(NOW, 4000, 4004, 3999.8, 4003.5)                     # the minute the agent was thinking in: not counted
    after = [_bar(NOW + dt.timedelta(minutes=1 + i), 4003.5 + i, 4004.5 + 2 * i, 4003 + i, 4004 + i) for i in range(12)]
    o = desk.outcome(idea, [before, *after], NOW + dt.timedelta(minutes=30))
    assert o["entry"] == 4003.9 and o["reason"] == "target" and o["r"] == round((4020 - 4003.9) / 8.5, 2)


def test_an_idea_already_past_its_stop_or_its_worth_is_not_taken():
    idea = {"created_at": NOW.isoformat(), "side": "buy", "ref_price": 4000.0, "stop": 3995.0, "target": 4010.0}
    gone = desk.outcome(idea, [_bar(NOW, 3994, 3996, 3990, 3992)], NOW + dt.timedelta(hours=1))
    assert gone["status"] == "not taken" and "past the stop" in gone["note"] and "r" not in gone
    ran = desk.outcome(idea, [_bar(NOW, 4003, 4004, 4002, 4003)], NOW + dt.timedelta(hours=1))   # most it is worth: 4001
    assert ran["status"] == "not taken" and "most the idea was worth" in ran["note"]


def test_a_bar_opening_through_the_stop_exits_at_its_open_and_a_target_needs_a_trade_through():
    idea = {"created_at": NOW.isoformat(), "side": "buy", "ref_price": 4000.0, "stop": 3995.0, "target": 4010.0}
    gap = [_bar(NOW, 4000, 4000.5, 3999.5, 4000), _bar(NOW + dt.timedelta(minutes=1), 3985, 3986, 3984, 3985)]
    o = desk.outcome(idea, gap, NOW + dt.timedelta(minutes=5))
    assert o["reason"] == "stop" and o["exit"] == round(3985 - 0.3 - 0.1, 2) and o["r"] < -3
    touch = [_bar(NOW, 4000, 4000.5, 3999.5, 4000), _bar(NOW + dt.timedelta(minutes=1), 4005, 4010.3, 4004, 4006)]
    assert desk.outcome(idea, touch, NOW + dt.timedelta(minutes=5)) is None        # the bid touched 4010.0: not filled


def test_scoring_again_replaces_outcomes_from_an_older_scorer(fdb):
    fdb.tables.setdefault("global_agent_ideas", []).append(
        {"id": "old", "symbol": "XAUUSD", "kind": "trade", "state": "expired", "created_at": NOW.isoformat(), "side": "buy",
         "ref_price": 4000.0, "stop": 3995.0, "target": 4010.0, "price_source": "spot",
         "outcome": {"status": "done", "r": 1.92, "reason": "target"}})          # version 1: no "scorer"
    gone = [_bar(NOW, 3994, 3996, 3990, 3992)]
    assert desk.score(NOW + dt.timedelta(hours=1), bars_for=lambda src, tf="1m": gone) == 1
    assert fdb.tables["global_agent_ideas"][0]["outcome"]["status"] == "not taken"
    assert desk.score(NOW + dt.timedelta(hours=1), bars_for=lambda src, tf="1m": gone) == 0    # current version: left alone


def test_an_idea_whose_own_minutes_are_missing_is_not_judged():
    """26 Nov 2026: the bars had a hole from the idea to three days later, and the first bar found was taken as the flat-by
    exit: +12.24R for an idea whose target was +1.6R. A hole now means "no prices"; an old idea is judged on 5m bars."""
    made = NOW
    idea = {"created_at": made.isoformat(), "side": "buy", "ref_price": 4000.0, "stop": 3996.0, "target": 4008.0}
    later = made + dt.timedelta(days=3)
    o = desk.outcome(idea, [_bar(later, 4080, 4081, 4079, 4080)], later + dt.timedelta(minutes=5))
    assert o["status"] == "no prices"
    holed = [_bar(made, 4000, 4001, 3999, 4000), _bar(made + dt.timedelta(hours=2), 4001, 4002, 4000, 4001)]
    assert desk.outcome(idea, holed, made + dt.timedelta(hours=3))["status"] == "no prices"
    five = [_bar(made + dt.timedelta(minutes=5 * i), 4000, 4001 + 2 * i, 3999.5, 4000 + 2 * i) for i in range(6)]
    o = desk.outcome(idea, five, made + dt.timedelta(minutes=40), bar_seconds=300)
    assert o["reason"] == "target"


def test_the_record_groups_ideas_by_what_the_checks_said_and_what_you_did(fdb):
    rows = [("a", "new", 2.0), ("b", "vetoed", -1.0), ("c", "expired", -1.0)]
    for i, st, r in rows:
        fdb.tables.setdefault("global_agent_ideas", []).append(
            {"id": i, "symbol": "XAUUSD", "kind": "trade", "state": st, "created_at": NOW.isoformat(),
             "outcome": {"status": "done", "r": r}})
    rec = desk.record({"a"})
    assert rec["all"] == {"ideas": 3, "judged": 3, "avg_r": 0.0, "win_rate": 0.33, "total_r": 0.0}
    assert rec["passed_checks"]["avg_r"] == 0.5 and rec["vetoed"]["avg_r"] == -1.0 and rec["you_took"]["total_r"] == 2.0


def _turn_facts(price, bars, today_high=3678.36, today_low=3571.3, zone=None):
    return {"now": {"trading_day": "2026-12-02", "session": "new_york"}, "price": {"last": price},
            "levels": {"today_high": today_high, "today_low": today_low, "yesterday_high": 3677.49, "yesterday_low": 3587.46,
                       "asia_high": 3619.81, "asia_low": 3571.3},
            "typical_5m_move": 8.7, "recent_5m_bars": bars, "patterns": {"supply_zone_above": zone} if zone else {}}


def _b(ny, o, h, lo, c):
    return {"closed_ny": ny, "open": o, "high": h, "low": lo, "close": c}


def test_a_bar_rejected_at_yesterdays_high_and_a_pullback_from_the_days_high_trigger_looks():
    from app.global_markets.agent import desk
    now = dt.datetime(2026, 12, 2, 14, 0, tzinfo=dt.timezone.utc)
    prev = _turn_facts(3672.98, [_b("08:50", 3668.8, 3675.1, 3668.8, 3672.98)])
    cur = _turn_facts(3674.91, [_b("08:50", 3668.8, 3675.1, 3668.8, 3672.98), _b("08:55", 3668.8, 3678.36, 3668.8, 3674.91)])
    why = snapshot.triggers(prev, cur, now - dt.timedelta(minutes=2), now)
    assert any("rejected at yesterday's high (3677.49)" in w for w in why) and all(desk.important(w) for w in why if "rejected" in w)
    # the same bar seen again at the next look is not news twice
    assert not any("rejected" in w for w in snapshot.triggers(cur, cur, now, now))
    # a slide of 3 typical moves (26.10) from the day's high fires once, when it is crossed
    slid = _turn_facts(3649.07, [_b("09:15", 3651.0, 3652.0, 3648.5, 3649.07)])
    why = snapshot.triggers(_turn_facts(3667.83, [_b("08:55", 3668.8, 3678.36, 3668.8, 3674.91)]), slid, now, now)
    assert any("pulled back 29.29 from today's high (3678.36)" in w for w in why)
    assert not any("pulled back" in w for w in snapshot.triggers(slid, _turn_facts(3647.0, slid["recent_5m_bars"]), now, now))


def test_a_bar_closing_through_a_level_is_a_cross_not_a_rejection():
    prev = _turn_facts(3672.0, [_b("08:50", 3670, 3673, 3669, 3672)])
    cur = _turn_facts(3679.0, [_b("08:50", 3670, 3673, 3669, 3672), _b("08:55", 3672, 3680, 3671, 3679)], today_high=3680)
    assert not any("rejected" in w for w in snapshot._turns(prev, cur, 3672.0, 3679.0, 8.7))
    zone = {"top": 3678.36, "bottom": 3659.79}
    prev = _turn_facts(3650.0, [_b("08:50", 3650, 3652, 3649, 3650)], zone=zone)
    cur = _turn_facts(3655.0, [_b("08:50", 3650, 3652, 3649, 3650), _b("08:55", 3651, 3661, 3650, 3655)], zone=zone)
    assert any("rejected at the supply zone (3659.79)" in w for w in snapshot._turns(prev, cur, 3650.0, 3655.0, 8.7))


def test_no_look_is_spent_on_stale_prices_after_a_sleep(fdb):
    later = NOW + dt.timedelta(hours=6)                                # the bars stop at NOW: six hours old
    model = FakeModel(strategist=buy(4002.9))
    assert desk.think(later, bars_by_tf=market(NOW), headlines=[], call=model) is None
    assert "minutes old" in desk.state["status"] and fdb.tables.get("global_agent_ideas", []) == []
    with pytest.raises(desk.AgentError, match="minutes old"):
        desk.think(later, force=True, bars_by_tf=market(NOW), headlines=[], call=model)


def test_the_idea_minutes_start_when_it_appears_not_when_the_look_began(fdb, monkeypatch):
    clock = iter([1000.0, 1090.0])                                     # the two model calls took 90 seconds
    monkeypatch.setattr(desk.time, "monotonic", lambda: next(clock))
    idea = look(NOW, FakeModel(buy(path(NOW - dt.timedelta(minutes=1)))))
    assert dt.datetime.fromisoformat(idea["expires_at"]) == NOW + dt.timedelta(minutes=desk.IDEA_MINUTES, seconds=90)


def test_the_wrong_if_must_be_a_price_between_the_price_and_the_stop():
    """3 Dec 2026: the agent's "wrong if" is a price code can watch, not only words."""
    facts = {"price": {"last": 4000.0}, "typical_5m_move": 4.0, "levels": {"asia_low": 3997.0}}
    good = {**buy(4000.0), "wrong_if_level": 3997.0}
    assert brain.rule_check(facts, good) == []
    assert any("no price that proves" in x for x in brain.rule_check(facts, {**good, "wrong_if_level": 0}))
    assert any("between the price and the stop" in x for x in brain.rule_check(facts, {**good, "wrong_if_level": 3990.0}))
    assert any("not in the facts" in x for x in brain.rule_check(facts, {**good, "wrong_if_level": 3998.37}))


def test_the_cap_goes_by_the_live_price_not_an_old_1_minute_close(both, monkeypatch):
    """3 Dec 2026: refused ten times, a ticket was allowed on a 1-minute close 95 seconds old while gold was $3 lower."""
    from app.global_markets.data import feed as gold_feed
    fdb, clock = both
    idea = look(NOW, FakeModel(strategist=buy(4002.9, stop_off=2.5, target_off=5)))
    clock["now"] = NOW + dt.timedelta(minutes=9)                              # the last 1-minute close 4003.8 is past the cap
    live = gold_feed.Quote(4003.0, clock["now"].timestamp() - 5, "test")       # but the live price 4003.0 is not
    monkeypatch.setattr(gold_feed, "watch_quote", lambda symbol="XAUUSD": live)
    assert desk.ticket("u1", idea["id"], clock["now"])["params"]["last_price"] == 4003.0
    monkeypatch.setattr(gold_feed, "watch_quote", lambda symbol="XAUUSD": gold_feed.Quote(4004.0, live.at, "test"))
    with pytest.raises(desk.AgentError, match="run past the most"):
        desk.ticket("u1", idea["id"], clock["now"])


def test_a_planned_idea_becomes_a_waiting_order(both):
    """3 Dec 2026: "buy only if price rises to X" waits for price; moving towards it is the point, not a reason to refuse."""
    fdb, clock = both
    planned = {**buy(4002.9, stop_off=4, target_off=14), "entry": "stop", "entry_price": 4004.9}
    idea = look(NOW, FakeModel(strategist=planned))
    assert idea["state"] == "new" and idea["proposal"]["plan"]["trigger"] == 4004.9
    clock["now"] = NOW + dt.timedelta(minutes=9)                              # price 4003.8: past a "now" idea's cap
    p = desk.ticket("u1", idea["id"], clock["now"])["params"]
    assert (p["type"], p["trigger"], p["planned"]) == ("STOP", 4004.9, "stop")


# ---------------------------------------------------------------- no entries before a major US release (4 Dec 2026)

def _release_at(monkeypatch, at: dt.datetime, level: str = "high"):
    from app.global_markets import macro
    ev = macro.Event("US jobs report (NFP)", at, "the monthly jobs report", level)
    monkeypatch.setattr(macro, "EVENTS", [ev])


def test_the_real_calendar_blacks_out_the_hour_before_the_4_dec_jobs_report():
    """19:00 IST jobs report: the losing buy filled at 17:52 (68 minutes before, outside the hour) and was stopped at 18:34."""
    assert desk.release_blackout(dt.datetime(2026, 12, 4, 12, 22, tzinfo=UTC)) is None              # 17:52 IST
    msg = desk.release_blackout(dt.datetime(2026, 12, 4, 12, 31, tzinfo=UTC))                        # 18:01 IST
    assert msg.startswith("a major US release is close") and "19:00 IST, in 59 min" in msg
    assert desk.planned_life(dt.datetime(2026, 12, 4, 11, 43, tzinfo=UTC)) == 47 * 60                # 17:13 IST: until 18:00


def test_a_ticket_is_refused_in_the_hour_before_a_major_release_and_the_reason_is_recorded(both, monkeypatch):
    fdb, clock = both
    idea = look(NOW, FakeModel(strategist=buy(4002.9)))
    _release_at(monkeypatch, NOW + dt.timedelta(minutes=41))
    with pytest.raises(desk.AgentError, match="major US release is close: US jobs report"):
        desk.ticket("u1", idea["id"], NOW + dt.timedelta(minutes=1))
    assert fdb.select("risk_events")[-1]["detail"]["kind"] == "news"


def test_a_medium_release_does_not_block(both, monkeypatch):
    fdb, clock = both
    idea = look(NOW, FakeModel(strategist=buy(4002.9)))
    _release_at(monkeypatch, NOW + dt.timedelta(minutes=20), level="medium")
    assert desk.ticket("u1", idea["id"], NOW + dt.timedelta(minutes=1))["state"] == "proposed"


def test_a_release_over_an_hour_away_does_not_block(both, monkeypatch):
    fdb, clock = both
    idea = look(NOW, FakeModel(strategist=buy(4002.9)))
    _release_at(monkeypatch, NOW + dt.timedelta(minutes=63))
    assert desk.ticket("u1", idea["id"], NOW + dt.timedelta(minutes=1))["state"] == "proposed"


PLANNED = {**buy(4002.9, stop_off=4, target_off=14), "entry": "stop", "entry_price": 4004.9}


def test_a_planned_order_stops_waiting_where_the_blackout_starts(both, monkeypatch):
    fdb, clock = both
    idea = look(NOW, FakeModel(strategist=PLANNED))
    _release_at(monkeypatch, NOW + dt.timedelta(minutes=91))         # blackout from NOW + 31
    assert desk.ticket("u1", idea["id"], NOW + dt.timedelta(minutes=1))["params"]["expire_seconds"] == 30 * 60


def test_a_planned_order_that_could_only_wait_minutes_is_refused(both, monkeypatch):
    fdb, clock = both
    idea = look(NOW, FakeModel(strategist=PLANNED))
    _release_at(monkeypatch, NOW + dt.timedelta(minutes=64))         # it could only wait 3 minutes
    with pytest.raises(desk.AgentError, match="could only fill inside the hour before it"):
        desk.ticket("u1", idea["id"], NOW + dt.timedelta(minutes=1))


# ---------------------------------------------------------------- the live price (4 Dec 2026)

def test_the_agent_reasons_on_the_live_price_and_keeps_the_bar_close(fdb):
    model = FakeModel(strategist=buy(4003.4))
    live = (4003.4, NOW.timestamp() - 3, "GoldAPI")                     # the last 1-minute close is 4002.9
    idea = desk.think(NOW, force=True, bars_by_tf=market(NOW), headlines=[], call=model, live=live)
    p = idea["facts"]["price"]
    assert (p["last"], p["live"], p["last_bar_close"], p["age_seconds"]) == (4003.4, True, 4002.9, 3)
    assert idea["ref_price"] == 4003.4


def test_no_look_is_spent_while_the_bars_are_behind_a_fast_market(fdb):
    """19:02 IST: the agent reasoned on 3,637.70 from 18:58 while gold was near 3,700 after the jobs report."""
    model = FakeModel(strategist=buy(4002.9))
    far = (4002.9 + 40, NOW.timestamp() - 2, "GoldAPI")
    assert desk.think(NOW, bars_by_tf=market(NOW), headlines=[], call=model, live=far) is None
    assert "bars are behind the live price" in desk.state["status"] and fdb.tables.get("global_agent_ideas", []) == []
    with pytest.raises(desk.AgentError, match="bars are behind"):
        desk.think(NOW, force=True, bars_by_tf=market(NOW), headlines=[], call=model, live=far)
    assert desk.state["last_look"] is None                               # nothing spent: the next pass may look


def test_the_live_price_comes_from_the_feed_s_quote(monkeypatch):
    from app.global_markets.data import feed as gold_feed
    monkeypatch.setattr(gold_feed, "watch_quote", lambda symbol="XAUUSD": gold_feed.Quote(4003.1, 1000.0, "GoldAPI"))
    assert desk._live("spot") == (4003.1, 1000.0, "GoldAPI") and desk._live("futures") is None
