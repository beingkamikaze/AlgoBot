"""The NSE agent: the watcher's facts and triggers, the strategist / rules / reviewer chain, its hours and look budget,
tickets (index future or ATM option) that still need the risk check and your confirmation, and the scorekeeper.
GPT-5 is replaced by a scripted fake; no real Kite (conftest) and no real database (FakeDB)."""

from __future__ import annotations

import datetime as dt
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.calendar import IST, is_trading_day
from app.market.models import Bar
from app.nse_agent import brain, desk, snapshot

from .fakes import FakeDB

TODAY = dt.date(2026, 12, 3)                                # a Thursday
NOW = dt.datetime(2026, 12, 3, 10, 30, tzinfo=IST)


def _days(n: int) -> list[dt.date]:
    out, d = [], TODAY
    while len(out) < n:
        if is_trading_day(d)[0]:
            out.append(d)
        d -= dt.timedelta(days=1)
    return sorted(out)


def level(day: dt.date, t: dt.time) -> float:
    """Flat at 24000 on earlier days; today opens at 24020 (a gap up of 20) and rises 3 points a bar after 09:30."""
    if day < TODAY:
        return 24000.0
    if t < dt.time(9, 30):
        return 24020.0
    k = (dt.datetime.combine(day, t) - dt.datetime.combine(day, dt.time(9, 30))).seconds // 300
    return 24020.0 + 3 * (k + 1)


def five_minute(until: dt.datetime, shift: float = 0.0, volume: int = 0) -> list[Bar]:
    out = []
    for d in _days(10):
        t = dt.datetime.combine(d, dt.time(9, 15), IST)
        end = dt.datetime.combine(d, dt.time(15, 30), IST)
        while t < end and t < until:
            p = level(d, t.time()) + shift
            out.append(Bar(int(t.timestamp()), p, p + 10, p - 10, p, volume, True))
            t += dt.timedelta(minutes=5)
    return out


def group(m5: list[Bar], secs: int) -> list[Bar]:
    g: dict[int, list] = {}
    for b in m5:
        k = b.t - b.t % secs
        if k not in g:
            g[k] = [b.o, b.h, b.l, b.c]
        else:
            x = g[k]
            x[1], x[2], x[3] = max(x[1], b.h), min(x[2], b.l), b.c
    return [Bar(k, *v, 0, True) for k, v in sorted(g.items())]


def data(now: dt.datetime, delayed: bool = False) -> tuple[dict, dict]:
    bars, extra = {}, {}
    for u, off in (("NIFTY", 0.0), ("BANKNIFTY", 30000.0)):
        m5 = five_minute(now + dt.timedelta(minutes=30), off)          # bars beyond "now" must be ignored
        bars[u] = {"5m": m5, "15m": group(m5, 900), "1h": group(m5, 3600)}
        extra[u] = {"source": "yahoo" if delayed else "kite_live", "delayed": delayed,
                    "fut_m5": five_minute(now + dt.timedelta(minutes=30), off + 50, volume=1000), "chain": None,
                    "last_price": None}
    return bars, extra


class FakeModel:
    def __init__(self, strategist: dict | None = None, reviewer: dict | None = None):
        self.answers = {"nse_agent_strategist": strategist or PASS, "nse_agent_reviewer": reviewer or OK}
        self.calls: list[tuple[str, str]] = []

    def __call__(self, system, user, schema, *, name, purpose, **kw):
        self.calls.append((name, purpose))
        return dict(self.answers[name])


PASS = {"decision": "pass", "underlying": "none", "side": "none", "setup": "other", "stop": 0, "target": 0, "why": [],
        "wrong_if": "", "pass_reason": "Nothing clear yet."}
OK = {"verdict": "ok", "concerns": [], "summary": "No serious problem found."}


def buy(price: float, stop_off: float = 25.0, target_off: float = 50.0, u: str = "NIFTY") -> dict:
    return {"decision": "trade", "underlying": u, "side": "buy", "setup": "breakout", "stop": price - stop_off,
            "target": price + target_off, "why": ["Price is above the opening range high", "The 5m trend is up"],
            "wrong_if": "A close back below the opening range high", "pass_reason": ""}


@pytest.fixture
def fdb(monkeypatch, tmp_path):
    d = FakeDB()
    monkeypatch.setattr(desk, "db", lambda: d)
    monkeypatch.setattr(desk, "CONTROL_FILE", tmp_path / "control.json")
    monkeypatch.setattr(desk, "get_settings", lambda: SimpleNamespace(
        nse_agent_enabled=True, llm_configured=True, nse_agent_looks_per_day=3, nse_agent_cooldown_minutes=15,
        nse_agent_fast_cooldown_minutes=5))
    monkeypatch.setattr(desk, "chat_model", lambda: "gpt-5")
    desk.state.update(last_facts=None, last_look=None, status="", error=None, restored=True)
    return d


def look(now: dt.datetime, model: FakeModel, force: bool = False, delayed: bool = False):
    return desk.think(now, force=force, data=data(now, delayed), vix={"last": 13.2, "change_pct": 1.1}, signals=[], call=model)


def facts(now: dt.datetime = NOW) -> dict:
    bars, extra = data(now)
    return desk.facts_for(now, bars, extra, {"last": 13.2}, [])


# ---------------------------------------------------------------- the watcher

def test_the_snapshot_measures_levels_vwap_and_trend_from_closed_bars_only():
    f = facts()
    n = f["markets"]["NIFTY"]
    assert n["price"]["bar_closed_ist"] == "10:30" and n["price"]["last"] == 24020 + 3 * 12   # the 10:25 bar, the last closed
    lv = n["levels"]
    assert lv["yesterday_high"] == 24010 and lv["yesterday_low"] == 23990 and lv["yesterday_close"] == 24000
    assert lv["opening_range_high"] == 24030 and lv["opening_range_low"] == 24010
    assert lv["gap_points"] == 20 and lv["gap_pct"] == pytest.approx(0.08, abs=0.01)
    assert n["trend"]["5m"]["direction"] == "up" and n["typical_5m_move"] > 0
    assert n["vwap"]["basis"] == 50 and n["vwap"]["price_vs_vwap"] == "above"
    assert f["window"] == {"new_entries_until_ist": "14:45", "flat_by_ist": "15:15", "minutes_to_flat_by": 285,
                           "minutes_to_last_entry": 255}
    assert set(f["markets"]) == {"NIFTY", "BANKNIFTY"} and f["india_vix"]["last"] == 13.2
    assert "loses after charges" in f["rule_signals_today"]["note"]


def test_the_opening_range_waits_until_09_30():
    f = facts(dt.datetime(2026, 12, 3, 9, 26, tzinfo=IST))
    assert "opening_range_high" not in f["markets"]["NIFTY"]["levels"]


def test_triggers_fire_on_levels_vwap_and_vix_and_stay_quiet_otherwise():
    a = facts()
    assert snapshot.triggers(None, a, None, NOW) == ["first look of the trading day"]
    assert snapshot.triggers(a, a, NOW, NOW + dt.timedelta(minutes=5)) == []
    assert "routine check" in snapshot.triggers(a, a, NOW, NOW + dt.timedelta(minutes=16))[0]
    n = a["markets"]["NIFTY"]
    below = {**a, "markets": {**a["markets"], "NIFTY": {**n, "price": {**n["price"], "last": 24005.0},
                                                         "vwap": {**n["vwap"], "price_vs_vwap": "below"}}}}
    why = snapshot.triggers(below, a, NOW, NOW)
    assert any("NIFTY rose through yesterday's high (24010.0)" in w for w in why)
    assert any("NIFTY crossed above VWAP" in w for w in why)
    assert all(snapshot.important(w) for w in why if "rose through" in w or "VWAP" in w)
    scared = {**a, "india_vix": {"last": 14.0}}
    assert "India VIX jumped from 13.2 to 14.0 since the last look" in snapshot.triggers(a, scared, NOW, NOW)
    sig = {**a, "rule_signals_today": {"signals": [{"strategy": "ORB", "underlying": "NIFTY", "side": "buy", "time_ist": "10:20"}]}}
    assert "a rule signal: ORB says buy NIFTY" in snapshot.triggers(a, sig, NOW, NOW)


# ---------------------------------------------------------------- the agents and the code checks

def test_a_pass_is_stored_with_the_facts_and_counts_as_a_look(fdb):
    m = FakeModel()
    row = look(NOW, m)
    assert row["kind"] == "pass" and row["state"] == "passed" and row["triggers"] == ["first look of the trading day"]
    assert row["facts"]["markets"]["NIFTY"]["price"]["last"] == 24056 and row["price_source"] == "kite_live"
    assert m.calls == [("nse_agent_strategist", "nse_agent")]              # ai_usage records it under "nse_agent"
    assert look(NOW + dt.timedelta(minutes=1), m) is None                    # nothing new


def test_a_good_trade_goes_to_the_reviewer_and_is_live_for_ten_minutes(fdb):
    m = FakeModel(buy(24056))
    row = look(NOW, m)
    assert [c[0] for c in m.calls] == ["nse_agent_strategist", "nse_agent_reviewer"]
    assert row["kind"] == "trade" and row["state"] == "new" and row["symbol"] == "NIFTY" and row["side"] == "buy"
    assert row["ref_price"] == 24056 and row["stop"] == 24031 and row["target"] == 24106
    assert row["proposal"]["plan"]["reward_risk"] == 2.0
    exp = dt.datetime.fromisoformat(row["expires_at"])
    assert NOW + dt.timedelta(minutes=10) <= exp < NOW + dt.timedelta(minutes=10, seconds=5)


def test_the_ten_minutes_start_when_the_idea_appears_not_when_the_look_began(fdb, monkeypatch):
    clock = iter([1000.0, 1090.0])                                     # the two model calls took 90 seconds
    monkeypatch.setattr(desk.time, "monotonic", lambda: next(clock))
    row = look(NOW, FakeModel(buy(24056)))
    assert dt.datetime.fromisoformat(row["expires_at"]) == NOW + dt.timedelta(minutes=11, seconds=30)


def test_the_reviewer_can_veto_but_never_approve(fdb):
    row = look(NOW, FakeModel(buy(24056), {"verdict": "reject", "concerns": ["chasing"], "summary": "Too late."}))
    assert row["state"] == "vetoed" and row["review"]["by"] == "reviewer"
    assert set(brain.REVIEWER_SCHEMA["properties"]["verdict"]["enum"]) == {"ok", "caution", "reject"}


@pytest.mark.parametrize("p, why", [
    (buy(24056, stop_off=-5), "stop must be below"),
    (buy(24056, stop_off=2, target_off=10), "inside ordinary noise"),
    (buy(24056, stop_off=200, target_off=400), "more than 4 typical"),
    (buy(24056, stop_off=25, target_off=30), "at least 1.5"),
    ({**buy(24056), "why": ["Nifty will hit 24321 by noon"]}, "not in the facts: 24321"),
    ({**buy(24056), "underlying": "FINNIFTY"}, "not one of the markets"),
])
def test_the_rule_check_vetoes_bad_ideas_without_asking_the_reviewer(fdb, p, why):
    m = FakeModel(p)
    row = look(NOW, m)
    assert row["state"] == "vetoed" and row["review"]["by"] == "rules", row
    assert why in " ".join(row["review"]["concerns"])
    assert [c[0] for c in m.calls] == ["nse_agent_strategist"]


def test_hours_09_20_to_14_45_on_trading_days_only(fdb):
    m = FakeModel()
    assert look(dt.datetime(2026, 12, 3, 9, 18, tzinfo=IST), m) is None and "09:20" in desk.state["status"]
    assert look(dt.datetime(2026, 12, 3, 14, 50, tzinfo=IST), m) is None and "14:45" in desk.state["status"]
    with pytest.raises(desk.AgentError, match="past 14:45"):
        look(dt.datetime(2026, 12, 3, 14, 50, tzinfo=IST), m, force=True)
    with pytest.raises(desk.AgentError, match="closed"):
        look(dt.datetime(2026, 12, 5, 11, 0, tzinfo=IST), m, force=True)          # a Saturday
    assert m.calls == []


def test_no_look_on_delayed_prices(fdb):
    m = FakeModel()
    assert look(NOW, m, delayed=True) is None and "Kite" in desk.state["status"]
    with pytest.raises(desk.AgentError, match="delayed"):
        look(NOW, m, force=True, delayed=True)
    assert m.calls == []


def test_with_the_tick_stream_up_it_waits_for_live_ticks_on_every_index(fdb):
    m = FakeModel()
    bars, extra = data(NOW)
    for x in extra.values():
        x["socket_live"] = True
    extra["NIFTY"]["source"] = "kite"                                           # BANKNIFTY ticked, NIFTY not yet
    assert desk.think(NOW, data=(bars, extra), vix=None, signals=[], call=m) is None
    assert "no live ticks for NIFTY" in desk.state["status"] and m.calls == []
    for x in extra.values():
        x["socket_live"] = False                                                # socket down: Kite's history will do
    assert desk.think(NOW, data=(bars, extra), vix=None, signals=[], call=m)["kind"] == "pass"


def test_the_daily_allowance_cooldowns_pause_and_more(fdb):
    m = FakeModel()
    t = NOW
    assert look(t, m)                                                              # 1: first look
    assert look(t + dt.timedelta(minutes=10), m) is None                           # heartbeat not due
    assert look(t + dt.timedelta(minutes=16), m)                                   # 2: routine check
    assert look(t + dt.timedelta(minutes=32), m)                                   # 3
    assert look(t + dt.timedelta(minutes=48), m) is None and "3 looks are used" in desk.state["status"]
    assert look(t + dt.timedelta(minutes=49), m, force=True)                       # asking is never refused for the allowance
    desk.set_control("more", t)
    assert desk.extra_looks(t) == desk.MORE_STEP
    assert look(t + dt.timedelta(minutes=66), m)
    desk.set_control("pause", t)
    assert look(t + dt.timedelta(minutes=90), m) is None and "paused" in desk.state["status"]


# ---------------------------------------------------------------- tickets

@pytest.fixture
def live_idea(fdb):
    return look(NOW, FakeModel(buy(24056)))


def test_a_future_ticket_is_an_ordinary_paper_ticket_that_still_needs_you(fdb, live_idea, monkeypatch):
    from app.paper import service
    monkeypatch.setattr(service, "db", lambda: fdb)
    monkeypatch.setattr(service, "last_price", lambda s: 24058.0)
    monkeypatch.setattr(service, "kite_price", lambda s: None)
    o = desk.ticket("u1", "me@example.com", live_idea["id"], "future", now=NOW + dt.timedelta(minutes=2),
                    price_now=lambda u: 24058.0)
    p = o["params"]
    assert o["state"] == "proposed" and o["mode"] == "paper"                       # nothing placed: you confirm it
    assert p["kind"] == "future" and p["symbol"].startswith("NIFTY") and p["symbol"].endswith("FUT")
    assert p["idea_id"] == live_idea["id"] and p["strategy"] == "nse_agent" and p["source"] == "agent"
    assert p["agent"]["confidence"]["grade"] == "low"
    assert p["stop"] == pytest.approx(24031, abs=0.1) and o["risk_verdict"]["verdict"] in ("PASS", "BLOCK")


def test_an_option_ticket_buys_the_atm_strike_and_exits_on_the_index_levels(fdb, live_idea, monkeypatch):
    from app.paper import service
    from app.signals import fno_plan
    got = {}
    monkeypatch.setattr(fno_plan, "_option", lambda u, side, stop, target, lim, now: {
        "setup_failed": False, "warnings": ["thin open interest (100)"],
        "ticket": {"underlying": u, "expiry": "2026-12-08", "template": "long_call",
                   "params": {"lots": 1, "offset": 0, "strike": 24050.0},
                   "exits": {"underlying_stop": stop, "underlying_target": target, "side_hint": side}}})
    monkeypatch.setattr(service, "propose_structure", lambda *a, **k: got.update(a=a, k=k) or {"id": "o1", "state": "proposed"})
    o = desk.ticket("u1", None, live_idea["id"], "option", now=NOW + dt.timedelta(minutes=1), price_now=lambda u: 24056.0)
    k = got["k"]
    assert k["underlying"] == "NIFTY" and k["template"] == "long_call" and k["params"]["strike"] == 24050.0
    assert k["exit_overrides"]["underlying_stop"] == 24031 and k["exit_overrides"]["underlying_target"] == 24106
    assert k["extra"]["idea_id"] == live_idea["id"] and o["option_warnings"] == ["thin open interest (100)"]


def test_tickets_are_refused_for_expired_vetoed_or_moved_ideas(fdb, live_idea):
    later = NOW + dt.timedelta(minutes=11)
    with pytest.raises(desk.AgentError, match="expired"):
        desk.ticket("u1", None, live_idea["id"], "future", now=later, price_now=lambda u: 24056.0)
    with pytest.raises(desk.AgentError, match="no longer fits"):
        desk.ticket("u1", None, live_idea["id"], "future", now=NOW, price_now=lambda u: 24070.0)   # 14 of a 25-point risk
    fdb.update(desk.TABLE, {"id": f"eq.{live_idea['id']}"}, {"state": "vetoed"})
    with pytest.raises(desk.AgentError, match="turned down"):
        desk.ticket("u1", None, live_idea["id"], "future", now=NOW, price_now=lambda u: 24056.0)


# ---------------------------------------------------------------- the scorekeeper

def _idea(side="buy", ref=24056.0, stop=24031.0, target=24106.0, at=NOW) -> dict:
    return {"symbol": "NIFTY", "side": side, "ref_price": ref, "stop": stop, "target": target,
            "created_at": at.astimezone(dt.timezone.utc).isoformat()}


def test_outcomes_target_stop_and_the_15_15_exit_after_costs():
    bars = five_minute(dt.datetime(2026, 12, 3, 15, 30, tzinfo=IST))      # rising 3 a bar: the target comes first
    o = desk.outcome(_idea(), bars, NOW + dt.timedelta(hours=6))
    assert o["status"] == "done" and o["reason"] == "target" and 0 < o["r"] < 2.0 and o["cost_points"] > 2
    o = desk.outcome(_idea(side="sell", stop=24070.0, target=24000.0), bars, NOW + dt.timedelta(hours=6))
    assert o["reason"] == "stop" and o["r"] < -1
    o = desk.outcome(_idea(stop=23000.0, target=26000.0), bars, NOW + dt.timedelta(hours=6))
    assert o["reason"] == "15:15 exit"
    assert desk.outcome(_idea(stop=23000.0, target=26000.0), five_minute(NOW + dt.timedelta(minutes=30)), NOW) is None


def test_score_fills_finished_ideas_and_the_record_groups_them(fdb, live_idea):
    bars = five_minute(dt.datetime(2026, 12, 3, 15, 30, tzinfo=IST))
    for r in fdb.tables["nse_agent_ideas"]:       # the fake database stamps the real clock; after 15:15 IST that broke this
        r["created_at"] = NOW.isoformat()
    assert desk.score(NOW + dt.timedelta(hours=6), bars_for=lambda u: bars) == 1
    r = desk.record({live_idea["id"]})
    assert r["all"]["judged"] == 1 and r["you_took"]["judged"] == 1 and r["by_underlying"]["NIFTY"]["judged"] == 1
    assert desk.CONFIDENCE["grade"] == "low"


# ---------------------------------------------------------------- kept apart from gold

def test_the_nse_agent_and_the_gold_agent_do_not_import_each_other():
    root = Path(__file__).resolve().parents[1]
    code = ("import sys, app.nse_agent.desk, app.nse_agent.api; "
            "bad = [m for m in sys.modules if m.startswith('app.global_markets')]; print(bad); assert not bad")
    subprocess.run([sys.executable, "-c", code], cwd=root, check=True)
    code = ("import sys, app.global_markets.agent.desk; "
            "bad = [m for m in sys.modules if m.startswith('app.nse_agent')]; print(bad); assert not bad")
    subprocess.run([sys.executable, "-c", code], cwd=root, check=True)


def test_chain_facts_do_not_invent_an_open_interest_change_when_the_chain_has_none():
    from app.options.chain import Chain, Quote
    c = Chain("NIFTY", dt.date(2026, 12, 8), 24050.0, "10:30", "kite",
              rows={k: {"CE": Quote("CE", k, 50, 49, 51, 12, oi=1000), "PE": Quote("PE", k, 50, 49, 51, 12, oi=3000)}
                    for k in (23950.0, 24000.0, 24050.0, 24100.0, 24150.0)})
    f = snapshot.chain_facts(c, NOW)
    assert "not available" in f["oi_change_near_money"]["reading"] and "call_oi_change" not in f["near_the_money"][0]
    assert f["put_call_ratio"] == 3.0
    c.rows[24050.0]["PE"].chg_oi, c.rows[24050.0]["CE"].chg_oi = 900, 100
    assert "puts added faster" in snapshot.chain_facts(c, NOW)["oi_change_near_money"]["reading"]


def test_the_price_is_the_index_now_not_the_last_5_minute_close(monkeypatch):
    """3 Dec 2026: a BANKNIFTY idea used a 5-minute close 279 s old and appeared 94 points behind the market."""
    bars, _ = data(NOW)
    b = bars["NIFTY"]
    m = snapshot.market(NOW, "NIFTY", b, source="kite", last_price=12345.6, last_price_at=NOW.timestamp() - 3)
    assert m["price"]["last"] == 12345.6 and m["price"]["age_seconds"] == 3 and m["price"]["source"] == "kite, live quote"
    assert m["price"]["bar_age_seconds"] >= 0 and m["price"]["last_5m_close"] != 12345.6
    old = snapshot.market(NOW, "NIFTY", b, source="kite")
    assert old["price"]["last"] == old["price"]["last_5m_close"] and old["price"]["age_seconds"] == old["price"]["bar_age_seconds"]


def test_the_now_price_is_a_tick_then_kite_s_quote_and_never_yahoo(monkeypatch):
    from app.market import feed
    from app.market.models import Quote
    monkeypatch.setattr(feed, "live_price", lambda u: None)
    monkeypatch.setattr(feed, "quotes", lambda s: [Quote(s[0], 25601.5, 25500.0, 0.4, 1_000)])
    assert desk._now_price("NIFTY", delayed=False) == (25601.5, 1_000.0)
    assert desk._now_price("NIFTY", delayed=True) == (None, None)           # Yahoo is delayed: keep the bar close, say its age
    monkeypatch.setattr(feed, "live_price", lambda u: 25602.0)
    assert desk._now_price("NIFTY", delayed=False)[0] == 25602.0
