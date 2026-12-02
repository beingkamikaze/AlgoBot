"""The US release calendar: official dates, rule-based weekly claims and ISM, levels, and which releases warn a ticket."""

from __future__ import annotations

import datetime as dt

from app.global_markets import macro
from app.global_markets.clock import NEW_YORK


def on(day: str, name: str) -> list[macro.Event]:
    d = dt.date.fromisoformat(day)
    return [e for e in macro.EVENTS if e.name.startswith(name) and e.at.astimezone(NEW_YORK).date() == d]


def test_official_dates_are_listed_at_their_times_and_levels():
    (pce,) = on("2026-12-23", "US PCE")
    assert pce.at.astimezone(NEW_YORK).strftime("%H:%M") == "08:30" and pce.level == "medium"
    assert on("2026-12-15", "US PPI") and on("2026-12-16", "US retail sales")
    (cpi,) = on("2026-12-10", "US CPI")
    assert cpi.level == "high"


def test_claims_come_every_thursday_and_the_day_before_thanksgiving():
    assert on("2026-12-03", "US weekly jobless claims")
    assert on("2026-11-25", "US weekly jobless claims") and not on("2026-11-26", "US weekly jobless claims")   # Thanksgiving
    assert all(e.level == "low" for e in on("2026-12-03", "US weekly"))


def test_ism_and_fed_minutes_follow_their_rules():
    assert on("2026-12-01", "ISM manufacturing") and on("2026-12-03", "ISM services")
    (m,) = on("2026-12-30", "Fed minutes")                         # three weeks after the 9 Dec decision
    assert m.at.astimezone(NEW_YORK).strftime("%H:%M") == "14:00"


def test_low_releases_warn_only_when_close_not_for_the_whole_trade():
    now = dt.datetime(2026, 12, 3, 8, 15, tzinfo=NEW_YORK)        # claims at 08:30 today
    near = macro.warnings_for(now)
    assert any("US weekly jobless claims" in w and "in 15 minutes" in w for w in near)
    later = dt.datetime(2026, 12, 3, 6, 0, tzinfo=NEW_YORK)
    open_long = macro.warnings_for(later, dt.datetime(2026, 12, 3, 16, 30, tzinfo=NEW_YORK))
    assert not any("claims" in w for w in open_long) and not any("ISM" in w for w in open_long)
    pce_day = macro.warnings_for(dt.datetime(2026, 12, 23, 6, 0, tzinfo=NEW_YORK), dt.datetime(2026, 12, 23, 16, 30, tzinfo=NEW_YORK))
    assert any("US PCE inflation and GDP" in w and "while this trade can still be open" in w for w in pce_day)


def test_the_calendar_says_when_it_runs_out():
    assert macro.coverage_ends() == dt.date(2027, 12, 1)          # ADP's last listed monthly report
