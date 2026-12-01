"""The gold agent watches the Asian session on its own small allowance; Asian ideas say they fall before your entry window."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest

from app.global_markets import paper
from app.global_markets.clock import IST, TradingWindow, day_window
from app.global_markets.risk import Limits
from app.telegram import service as tg

from .test_global_agent import NOW, TUE_OPEN, FakeModel, buy, fdb, look  # noqa: F401 - fixtures used by name
from app.global_markets.agent import desk

UTC = dt.timezone.utc
ASIA = dt.datetime(2026, 11, 3, 1, 0, tzinfo=UTC)          # 06:30 IST Tuesday: after the reopen, before London


def settings(asia=8, late=8):
    return SimpleNamespace(global_agent_enabled=True, llm_configured=True, global_agent_looks_per_day=16,
                           global_agent_cooldown_minutes=30, global_agent_fast_cooldown_minutes=5, global_agent_asia_looks=asia,
                           global_agent_late_looks=late)


def test_an_evening_entry_start_means_the_reopen_and_the_default_is_unchanged():
    day = dt.date(2026, 11, 3)
    assert day_window(day).entry_start == dt.datetime(2026, 11, 3, 8, 0, tzinfo=UTC)
    w = day_window(day, TradingWindow(entry_start=dt.time(23, 0)))
    assert w.entry_start == TUE_OPEN and w.entry_start.astimezone(IST).strftime("%H:%M") == "04:30"
    early = day_window(day, TradingWindow(entry_start=dt.time(21, 0)))       # before the reopen: never earlier than it
    assert early.entry_start == TUE_OPEN


def test_the_agent_looks_in_the_asian_session_on_its_own_allowance(fdb, monkeypatch):  # noqa: F811
    monkeypatch.setattr(desk, "get_settings", lambda: settings())
    model = FakeModel()
    assert look(ASIA, model) is not None and desk.state["status"] == "watching the Asian session"
    for r in fdb.tables[desk.TABLE]:
        r["created_at"] = ASIA.isoformat()                                  # the fake database stamps the real clock
    assert desk.looks_today(ASIA) == 1 and desk.looks_today(NOW) == 0       # London's 16 are untouched
    monkeypatch.setattr(desk, "looks_today", lambda now: 8)
    desk.state.update(last_facts=None, last_look=None)
    assert look(ASIA + dt.timedelta(minutes=30), FakeModel()) is None
    assert "the Asian hours' 8 looks are used" in desk.state["status"]


def test_with_no_asian_allowance_it_waits_for_london(fdb, monkeypatch):  # noqa: F811
    monkeypatch.setattr(desk, "get_settings", lambda: settings(asia=0))
    assert look(ASIA, FakeModel()) is None and "outside the agent's hours (08:00 London to 16:00 New York)" in desk.state["status"]


def test_an_asian_idea_says_it_falls_before_your_entry_window():
    idea = {"kind": "trade", "symbol": "XAUUSD", "side": "buy", "ref_price": 4000.0, "stop": 3994.0, "target": 4012.0,
            "created_at": ASIA.isoformat()}
    e = paper.idea_estimate(idea, {"max_loss_per_trade": 20})
    assert "before your entry window opens (13:30 IST)" in e["window_note"] and "override" in e["window_note"]
    assert "window_note" not in paper.idea_estimate({**idea, "created_at": NOW.isoformat()}, {"max_loss_per_trade": 20})
    opened = Limits(entry_start_london=dt.time(23, 0)).to_dict()
    assert "window_note" not in paper.idea_estimate(idea, {**opened, "max_loss_per_trade": 20})   # your window starts at the reopen
    assert "⚠️ Made before your entry window opens (13:30 IST)" in "\n".join(tg._money_line(e))


def test_the_strategist_is_told_about_thin_asian_hours():
    from app.global_markets.agent import brain
    assert '"asia"' in brain.STRATEGIST and "do not chase" in brain.STRATEGIST


LATE = dt.datetime(2026, 11, 3, 18, 0, tzinfo=UTC)          # 13:00 New York: after the main window


def test_the_agent_watches_the_late_hours_on_their_own_allowance_and_plans_for_a_16_30_flat_by(fdb, monkeypatch):  # noqa: F811
    monkeypatch.setattr(desk, "get_settings", lambda: settings())
    assert desk.part(LATE)[0] == "late" and desk.part(NOW)[0] == "main" and desk.part(ASIA)[0] == "asia"
    assert desk.part(dt.datetime(2026, 11, 3, 21, 5, tzinfo=UTC)) is None             # 16:05 New York: done for the day
    idea = look(LATE, FakeModel())
    assert idea is not None and desk.state["status"] == "watching the late hours"
    assert idea["facts"]["window"]["flat_by_ny"] == "16:30"
    monkeypatch.setattr(desk, "get_settings", lambda: settings(late=0))
    assert desk.part(LATE) is None and look(LATE + dt.timedelta(minutes=30), FakeModel()) is None


def test_an_old_idea_is_judged_by_the_flat_by_it_was_made_with():
    from .test_global_agent import market
    made = dt.datetime(2026, 11, 3, 16, 0, tzinfo=UTC)                     # 11:00 New York
    base = {"created_at": made.isoformat(), "side": "buy", "ref_price": 4000.0, "stop": 3900.0, "target": 4500.0}
    bars = market(dt.datetime(2026, 11, 3, 22, 0, tzinfo=UTC))["1m"]
    old = desk.outcome({**base, "facts": {"window": {"flat_by_ny": "13:00"}}}, bars, dt.datetime(2026, 11, 4, tzinfo=UTC))
    new = desk.outcome({**base, "facts": {"window": {"flat_by_ny": "16:30"}}}, bars, dt.datetime(2026, 11, 4, tzinfo=UTC))
    assert old["reason"] == new["reason"] == "flat-by" and old["exit_at"].startswith("2026-11-03T18:00")
    assert new["exit_at"].startswith("2026-11-03T21:30")                    # 16:30 New York in winter


def test_an_old_error_clears_once_the_database_answers_again(fdb, monkeypatch):  # noqa: F811
    monkeypatch.setattr(desk, "get_settings", lambda: settings())
    desk.state.update(error="GET global_agent_ideas: connection to Supabase failed (ConnectError)")
    monkeypatch.setattr(desk, "looks_today", lambda now: 16)                       # resting: the main window's looks are used
    assert look(NOW, FakeModel()) is None
    assert desk.state["error"] is None and "looks are used" in desk.state["status"]


def test_pause_stops_automatic_looks_but_not_yours_and_more_adds_looks(fdb, monkeypatch):  # noqa: F811
    monkeypatch.setattr(desk, "get_settings", lambda: settings())
    desk.set_control("pause", NOW)
    assert look(NOW, FakeModel()) is None and "paused by you" in desk.state["status"]
    assert look(NOW + dt.timedelta(minutes=1), FakeModel(), force=True) is not None        # Ask the agent now still works
    desk.set_control("resume", NOW)
    monkeypatch.setattr(desk, "looks_today", lambda now: 16)
    desk.state.update(last_facts=None, last_look=None)
    assert look(NOW + dt.timedelta(minutes=30), FakeModel()) is None and "looks are used" in desk.state["status"]
    out = desk.set_control("more", NOW + dt.timedelta(minutes=30))
    assert out["extra_now"] == 4 and desk.cap_for("main", NOW + dt.timedelta(minutes=30)) == 20
    assert look(NOW + dt.timedelta(minutes=31), FakeModel()) is not None                  # 16 used, 20 allowed: it looks again
    assert desk.extra_looks(NOW + dt.timedelta(days=1)) == 0                               # extra looks are for today only
    with pytest.raises(desk.AgentError, match="unknown action"):
        desk.set_control("explode", NOW)


def test_a_restart_carries_on_from_today_s_last_look_instead_of_a_new_first_look(fdb, monkeypatch):  # noqa: F811
    monkeypatch.setattr(desk, "get_settings", lambda: settings())
    first = look(NOW, FakeModel())
    for r in fdb.tables[desk.TABLE]:
        r["created_at"] = NOW.isoformat()                                   # the fake database stamps the real clock
    assert first is not None
    desk.state.update(last_facts=None, last_look=None, restored=False)    # a restart: memory gone
    model = FakeModel()
    assert look(NOW + dt.timedelta(minutes=2), model) is None             # same day, nothing new: no look spent
    assert model.calls == [] and desk.state["last_look"] == NOW


def test_important_triggers_get_a_quick_look_and_routine_ones_wait():
    assert desk.important("price fell through yesterday's low (3608.62)") and desk.important("a big 5-minute bar: 9.10 from high to low")
    assert desk.important("a high-level release: US CPI (inflation) was just released") and desk.important("the london session began")
    assert not desk.important("ISM manufacturing survey was just released")              # low level: routine
    assert desk.important("price rose through yesterday's close (3627.49)")
    assert not desk.important("price made a new low for the day, below 3588.6")         # can repeat bar after bar: routine
    assert not desk.important("new headline: Gold steadies") and not desk.important("the 15m trend changed from up to down")
    assert not desk.important("routine check: 60 minutes since the last look")


def test_the_new_levels_trigger_a_look_and_releases_carry_their_level():
    from app.global_markets.agent import snapshot
    base = {"now": {"trading_day": "2026-12-01", "session": "new_york"}, "trend": {}, "headlines": [],
            "levels": {"yesterday_close": 3627.49, "today_high": 3677.28, "today_low": 3588.6}}
    prev = {**base, "price": {"last": 3626.0}, "us_releases": []}
    cur = {**base, "price": {"last": 3629.0}, "us_releases": [{"name": "ISM manufacturing survey", "minutes_away": -2, "level": "low"},
                                                             {"name": "US CPI (inflation)", "minutes_away": -1, "level": "high"}]}
    why = snapshot.triggers(prev, cur, None, NOW)
    assert "price rose through yesterday's close (3627.49)" in why
    assert "ISM manufacturing survey was just released" in why and "a high-level release: US CPI (inflation) was just released" in why
    low = {**base, "price": {"last": 3585.0}, "us_releases": []}
    assert "price made a new low for the day, below 3588.6" in snapshot.triggers(prev, low, None, NOW)
