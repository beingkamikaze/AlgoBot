"""The agent page's "when gold moves" schedule: contiguous in IST, the current part marked, and clocks followed."""

import datetime as dt

from app.global_markets import schedule

UTC = dt.timezone.utc


def spans(now):
    return [(p["start_ist"], p["end_ist"]) for p in schedule.today(now)["parts"]]


def test_winter_times_cover_the_trading_day_without_gaps_and_mark_now():
    now = dt.datetime(2026, 12, 2, 16, 45, tzinfo=UTC)                     # 22:15 IST
    s = spans(now)
    assert s[0] == ("04:30", "06:30") and s[5] == ("18:30", "21:30") and s[-1] == ("00:00", "03:30")
    assert all(a[1] == b[0] for a, b in zip(s, s[1:]))                       # each part starts where the last one ended
    parts = schedule.today(now)["parts"]
    assert [p["name"] for p in parts if p["now"]] == ["London close"]


def test_summer_moves_new_york_and_london_parts_an_hour_earlier_in_ist():
    s = spans(dt.datetime(2027, 7, 7, 10, 0, tzinfo=UTC))
    assert s[0] == ("03:30", "06:30") and s[3] == ("11:30", "14:00") and s[5] == ("17:30", "20:30")
    assert all(a[1] == b[0] for a, b in zip(s, s[1:]))
