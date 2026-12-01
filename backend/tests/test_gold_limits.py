"""The limits from the user's ChatGPT plan: a weekly loss limit, no entries around high-level US releases or right after the
reopen, and stricter defaults. All are YOUR limits: overridable on paper (recorded), never hard blocks."""

from __future__ import annotations

import datetime as dt

from app.global_markets import macro
from app.global_markets.instruments import resolve
from app.global_markets.risk import AccountState, Limits, OrderRequest, PriceInfo, check, is_hard

GOLD = resolve("XAUUSD")
UTC = dt.timezone.utc
NY = macro.NEW_YORK


def go(when: dt.datetime, lim: Limits | None = None, st: AccountState | None = None):
    lim = lim or Limits(entry_start_london=dt.time(23, 0), entry_end_new_york=dt.time(16, 0), flat_by_new_york=dt.time(16, 30))
    return check(OrderRequest(GOLD, "buy", 0.01, 4000.6, 3990.0), lim, st or AccountState(capital=10_000), when,
                 PriceInfo(4000.0, 30, "spot"))


def test_the_new_defaults_follow_the_plan():
    lim = Limits()
    assert (lim.max_trades_per_day, lim.max_consecutive_losses, lim.max_weekly_loss) == (3, 2, 120.0)
    assert (lim.news_block_minutes, lim.reopen_quiet_minutes) == (15, 15)
    assert Limits.from_row({"news_block_minutes": 0}).news_block_minutes == 0          # 0 means off, not "use the default"


def test_the_weekly_loss_limit_stops_new_entries():
    v = go(dt.datetime(2026, 12, 2, 15, 0, tzinfo=UTC), st=AccountState(capital=10_000, realized_week=-120.0))
    assert any("weekly limit $120.00" in r for r in v.reasons) and v.to_dict()["overridable"]


def test_no_entries_15_minutes_around_a_high_level_release_only():
    cpi = dt.datetime(2026, 12, 10, 8, 30, tzinfo=NY)
    v = go(cpi - dt.timedelta(minutes=10))
    assert any("US CPI (inflation)" in r and "within 15 minutes" in r for r in v.reasons)
    assert not any(is_hard(r) for r in v.reasons)                                     # yours to override on paper
    assert not any("within 15 minutes" in r for r in go(cpi + dt.timedelta(minutes=20)).reasons)
    claims = dt.datetime(2026, 12, 3, 8, 30, tzinfo=NY)                                # a low-level release: no block
    assert not any("within 15 minutes" in r for r in go(claims - dt.timedelta(minutes=5)).reasons)
    off = Limits(entry_start_london=dt.time(23, 0), entry_end_new_york=dt.time(16, 0), flat_by_new_york=dt.time(16, 30),
                 news_block_minutes=0)
    assert not any("within" in r for r in go(cpi - dt.timedelta(minutes=10), lim=off).reasons)


def test_no_entries_in_the_first_minutes_after_the_reopen():
    reopen = dt.datetime(2026, 12, 1, 18, 0, tzinfo=NY)                               # Tuesday 2 Dec's trading day opens
    v = go(reopen + dt.timedelta(minutes=5))
    assert any("first 15 minutes after gold reopens" in r for r in v.reasons)
    assert not any("after gold reopens" in r for r in go(reopen + dt.timedelta(minutes=16)).reasons)


def test_two_losses_in_a_row_and_three_trades_a_day():
    when = dt.datetime(2026, 12, 2, 15, 0, tzinfo=UTC)
    assert any("2 losses in a row" in r for r in go(when, lim=Limits(), st=AccountState(capital=10_000, consecutive_losses=2)).reasons)
    assert any("3 entries today" in r for r in go(when, lim=Limits(), st=AccountState(capital=10_000, entries_today=3)).reasons)
