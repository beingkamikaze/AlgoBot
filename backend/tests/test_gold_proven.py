"""The four documented gold ideas added on 1 Dec 2026: no look-ahead, sane stops, their own hours, and real release days."""

from __future__ import annotations

import datetime as dt

import pytest

from app.global_markets.clock import LONDON, NEW_YORK, day_window
from app.global_markets.strategies import proven
from app.global_markets.strategies.base import Frame, lookahead_violations
from app.global_markets.strategies.library import make

from .test_gold_more_strategies import walk

NEW = [s.id for s in proven.PROVEN]


@pytest.fixture(scope="module")
def m1():
    return walk(days=30)


@pytest.mark.parametrize("sid", NEW)
def test_no_strategy_reads_the_future(sid, m1):
    s = make(sid)
    f = Frame.from_m1("XAUUSD", s.timeframe, m1)
    assert lookahead_violations(s, f, every=40) == []


@pytest.mark.parametrize("sid", NEW)
def test_signals_have_stops_on_the_right_side(sid, m1):
    s = make(sid)
    f = Frame.from_m1("XAUUSD", s.timeframe, m1)
    for c in [c for i in range(len(f)) if (c := s.check(f, i))]:
        ref = f.c[c.signal_index]
        assert (c.stop < ref) if c.side == "buy" else (c.stop > ref)
        assert c.target_r > 0


def test_asia_drift_buys_once_a_day_at_18_15_new_york(m1):
    s = make("asia-drift")
    f = Frame.from_m1("XAUUSD", s.timeframe, m1)
    hits = [c for i in range(len(f)) if (c := s.check(f, i))]
    assert hits and all(c.side == "buy" for c in hits)
    assert len({str(f.day[c.signal_index]) for c in hits}) == len(hits)


def test_the_release_days_come_from_bls_and_the_schedule():
    days = proven.release_days()
    assert {"2024-03-08", "2024-03-12", "2023-01-12", "2026-12-04", "2026-12-10"} <= days
    assert "2024-03-09" not in days


def test_their_own_hours():
    fix = day_window(dt.date(2024, 3, 5), proven.FixFade.window)
    assert fix.entry_start.astimezone(LONDON).strftime("%H:%M") == "14:55"
    drift = day_window(dt.date(2024, 3, 5), proven.AsiaDrift.window)
    assert drift.entry_start.astimezone(NEW_YORK).strftime("%H:%M") == "18:15"
    assert drift.flat_by.astimezone(NEW_YORK).strftime("%H:%M") == "02:45"
