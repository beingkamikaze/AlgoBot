"""When gold moves during its trading day, for the agent page (added 2 Dec 2026, at the user's request).

The movement figures were measured once, by hand, on the app's Dukascopy history: research days only (before the held-back
window), November to February 2021-2025 (US standard time), weekdays. "Movement" is the median 5-minute high-low range in that
half-hour against the median of all 5-minute ranges (1.0x = an ordinary five minutes). Spreads in that data were $0.34-0.36
most of the day and $0.43-0.47 around the 18:00 New York reopen.

Each part of the day is pinned to the clock of the market that drives it (New York, London or Tokyo), so the IST times shown
move by themselves when the US or UK changes its clocks. Busier hours mean bigger moves, not better odds: every gold strategy
tested lost money after costs in these hours too.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from app.global_markets.clock import IST, LONDON, NEW_YORK, trading_day

TOKYO = ZoneInfo("Asia/Tokyo")


@dataclass(frozen=True)
class Part:
    name: str
    start: tuple[ZoneInfo, dt.time]
    end: tuple[ZoneInfo, dt.time]
    movement: str           # measured, see the module note
    note: str
    rating: str             # "busiest", "good", "steady", "quiet", "avoid"


PARTS: tuple[Part, ...] = (
    Part("Reopen", (NEW_YORK, dt.time(18, 0)), (TOKYO, dt.time(10, 0)), "0.6x",
         "thin trading and the day's widest spreads; the app blocks entries for the first 15 minutes", "avoid"),
    Part("Tokyo and Shanghai open", (TOKYO, dt.time(10, 0)), (TOKYO, dt.time(12, 0)), "1.0-1.1x",
         "a modest pickup as Asia trades", "steady"),
    Part("Asian lull", (TOKYO, dt.time(12, 0)), (LONDON, dt.time(7, 0)), "0.6-0.9x",
         "the quietest daytime hours: sideways is normal", "quiet"),
    Part("London open", (LONDON, dt.time(7, 0)), (LONDON, dt.time(9, 30)), "1.1-1.3x",
         "the first real move of the day; the London AM gold fix is at 10:30 London", "good"),
    Part("London midday", (LONDON, dt.time(9, 30)), (NEW_YORK, dt.time(8, 0)), "1.0-1.1x",
         "steady, often drifting", "steady"),
    Part("New York open and US data", (NEW_YORK, dt.time(8, 0)), (NEW_YORK, dt.time(11, 0)), "1.7-2.3x",
         "the busiest hours: US data at 08:30 New York (ADP 08:15), COMEX opens 08:20, the London PM fix and 10:00 releases",
         "busiest"),
    Part("London close", (NEW_YORK, dt.time(11, 0)), (NEW_YORK, dt.time(13, 30)), "1.0-1.3x", "fading", "steady"),
    Part("Late New York", (NEW_YORK, dt.time(13, 30)), (NEW_YORK, dt.time(17, 0)), "0.5-0.9x",
         "quiet and drifting until the daily close", "quiet"),
)


def _place(at: tuple[ZoneInfo, dt.time], opened: dt.datetime) -> dt.datetime:
    """The first moment at that local time within the 24 hours from the day's open."""
    zone, t = at
    local = opened.astimezone(zone).date()
    for d in (local, local + dt.timedelta(days=1)):
        x = dt.datetime.combine(d, t, zone)
        if opened <= x < opened + dt.timedelta(hours=24):
            return x
    return dt.datetime.combine(local, t, zone)


def today(now: dt.datetime) -> dict:
    """The parts of the current trading day in IST, which one `now` is in, and where the figures come from."""
    day = trading_day(now)
    opened = dt.datetime.combine(day - dt.timedelta(days=1), dt.time(18, 0), NEW_YORK)
    rows = []
    for p in PARTS:
        a, b = _place(p.start, opened), _place(p.end, opened)
        rows.append({"name": p.name, "start_ist": a.astimezone(IST).strftime("%H:%M"), "end_ist": b.astimezone(IST).strftime("%H:%M"),
                     "movement": p.movement, "note": p.note, "rating": p.rating, "now": a <= now < b})
    return {"trading_day": day.isoformat(), "parts": rows,
            "source": "Typical 5-minute range against an ordinary five minutes, measured on research days, Nov-Feb 2021-2025 "
                      "(US standard time). Times follow New York, London and Tokyo clocks, so they shift in IST when those "
                      "change. Busier hours mean bigger moves, not better odds."}
