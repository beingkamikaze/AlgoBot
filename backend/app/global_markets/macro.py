"""US releases that move gold. Fixed lists from the official schedules, so nothing is scraped at run time and nothing changes
without an edit here. Each event has a level: "high" (CPI, jobs, Fed decisions), "medium" (PCE, PPI, GDP, retail sales) or "low"
(weekly jobless claims, ISM surveys, Fed minutes).

Sources, checked 10 Nov 2026 (CPI, jobs, FOMC) and 30 Nov 2026 (the rest):
  - CPI: https://www.bls.gov/schedule/news_release/cpi.htm (08:30 New York)
  - Employment Situation (jobs, "NFP"): https://www.bls.gov/schedule/news_release/empsit.htm (08:30 New York)
  - FOMC: https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm (statement 14:00 New York on the second day,
    press conference 14:30). The Fed says each date is tentative until the meeting before it confirms it.
  - PPI: https://www.bls.gov/schedule/news_release/ppi.htm (08:30 New York)
  - GDP and Personal Income and Outlays (PCE inflation): BEA's machine-readable schedule,
    https://apps.bea.gov/API/signup/release_dates.json (08:30 New York; BEA now issues both on the same day)
  - Advance retail sales: https://www.census.gov/retail/release_schedule.html (08:30 New York)
  - Weekly jobless claims (Department of Labor): every Thursday 08:30 New York, the Wednesday before when Thursday is a federal
    holiday. A rule, not a list.
  - ISM manufacturing (10:00 New York, first business day of the month) and services (third business day): ISM's usual rule.
    ISM's own calendar needs a sign-in, so these dates are NOT checked against it and can be a day off.
  - FOMC minutes: three weeks after each decision, 14:00 New York (the Fed's standing practice).
  - ADP National Employment Report (private payrolls, monthly) and ADP's weekly "NER Pulse": the Calendar on
    https://adpemploymentreport.com/ (read 2 Dec 2026; the page lists dates only). 08:15 New York is ADP's long-standing release
    time, not stated on that page; gold's $15 five-minute bar at 08:15 New York on 2 Dec 2026, the November report's day, fits it.
Fed speeches have no fixed schedule and are not listed. Add the next year's dates when the agencies publish them;
`coverage_ends()` says when the lists run out.

Used for warnings on tickets, the monitor, the agent's facts, why cards and post-mortems. It is not a trading rule for strategies:
a no-entry window for them would make a new strategy version (plan section 4) and is not applied here. The one rule it feeds
is for gold agent tickets (agent/desk.py `release_blackout`, 4 Dec 2026, the user's choice): no entry in the hour before a
"high" release.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from app.global_markets.clock import IST, NEW_YORK

WARN_BEFORE = dt.timedelta(minutes=30)
WARN_AFTER = dt.timedelta(minutes=15)

_CPI = ["2026-11-10", "2026-12-10", "2027-01-13", "2027-02-11", "2027-03-10", "2027-04-13", "2027-05-12", "2027-06-10",
        "2027-07-14", "2027-08-11", "2027-09-14", "2027-10-14", "2027-11-10", "2027-12-10"]
_JOBS = ["2026-11-06", "2026-12-04", "2027-01-08", "2027-02-05", "2027-03-05", "2027-04-02", "2027-05-07", "2027-06-04",
         "2027-07-02", "2027-08-06", "2027-09-03", "2027-10-08", "2027-11-05", "2027-12-03"]
_PPI = ["2026-11-13", "2026-12-15", "2027-01-14", "2027-02-12", "2027-03-12", "2027-04-14", "2027-05-13", "2027-06-11",
        "2027-07-15", "2027-08-10", "2027-09-10", "2027-10-15", "2027-11-12", "2027-12-15"]
_BEA = ["2026-11-25", "2026-12-23", "2027-01-28", "2027-02-25", "2027-03-31", "2027-04-29", "2027-05-27", "2027-06-25",
        "2027-07-29", "2027-08-25", "2027-09-30", "2027-10-28", "2027-11-24", "2027-12-22"]
_ADP = ["2026-12-02", "2027-01-06", "2027-02-03", "2027-03-03", "2027-03-31", "2027-05-05", "2027-06-03", "2027-06-30",
        "2027-08-04", "2027-09-01", "2027-10-06", "2027-11-03", "2027-12-01"]
_ADP_PULSE = ["2026-12-08", "2026-12-15", "2026-12-22", "2027-01-12", "2027-01-19", "2027-01-26", "2027-02-09", "2027-02-16",
              "2027-02-23", "2027-03-09", "2027-03-16", "2027-03-23", "2027-04-06", "2027-04-13", "2027-04-20", "2027-04-27",
              "2027-05-11", "2027-05-18", "2027-05-25", "2027-06-08", "2027-06-15", "2027-06-22", "2027-07-07", "2027-07-13",
              "2027-07-20", "2027-07-27", "2027-08-10", "2027-08-17", "2027-08-24", "2027-09-08", "2027-09-14", "2027-09-21",
              "2027-09-28", "2027-10-12", "2027-10-19", "2027-10-26", "2027-11-09", "2027-11-16", "2027-11-23", "2027-12-07",
              "2027-12-14", "2027-12-21"]
_RETAIL = ["2026-11-17", "2026-12-16", "2027-01-15", "2027-02-17", "2027-03-16", "2027-04-16", "2027-05-14", "2027-06-16",
           "2027-07-16", "2027-08-16", "2027-09-16", "2027-10-15", "2027-11-16", "2027-12-15"]
# the second (decision) day of each meeting
_FOMC = ["2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16", "2026-10-28", "2026-12-09",
         "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09", "2027-07-28", "2027-09-15", "2027-10-27", "2027-12-08"]


@dataclass(frozen=True)
class Event:
    name: str
    at: dt.datetime                  # aware
    note: str
    level: str = "high"              # "high", "medium" or "low"

    def to_dict(self, now: dt.datetime | None = None) -> dict:
        d = {"name": self.name, "at": self.at.astimezone(dt.timezone.utc).isoformat(),
             "ist": self.at.astimezone(IST).strftime("%a %d %b %H:%M IST"),
             "new_york": self.at.astimezone(NEW_YORK).strftime("%H:%M New York"), "note": self.note, "level": self.level}
        if now is not None:
            d["minutes_away"] = round((self.at - now).total_seconds() / 60)
        return d


def _at(day: str, h: int, m: int) -> dt.datetime:
    return dt.datetime.combine(dt.date.fromisoformat(day), dt.time(h, m), NEW_YORK)


def _us_holiday(d: dt.date) -> bool:
    """Federal holidays that can fall on a Thursday or move a release: New Year, Independence Day, Thanksgiving, Christmas
    (each on its observed weekday)."""
    fixed = {(1, 1), (7, 4), (12, 25)}
    for m, day in fixed:
        h = dt.date(d.year, m, day)
        h += dt.timedelta(days={5: -1, 6: 1}.get(h.weekday(), 0))
        if h == d:
            return True
    nov1 = dt.date(d.year, 11, 1)
    thanksgiving = nov1 + dt.timedelta(days=(3 - nov1.weekday()) % 7 + 21)
    return d == thanksgiving


def _business_day(year: int, month: int, n: int) -> dt.date:
    d, seen = dt.date(year, month, 1), 0
    while True:
        if d.weekday() < 5 and not _us_holiday(d):
            seen += 1
            if seen == n:
                return d
        d += dt.timedelta(days=1)


RULE_START, RULE_END = dt.date(2026, 11, 1), dt.date(2027, 12, 31)


def _claims() -> list[Event]:
    out, d = [], RULE_START
    while d <= RULE_END:
        if d.weekday() == 3:
            day = d - dt.timedelta(days=1) if _us_holiday(d) else d
            out.append(Event("US weekly jobless claims", dt.datetime.combine(day, dt.time(8, 30), NEW_YORK),
                             "a weekly labour-market reading; usually a smaller move than the monthly jobs report", "low"))
        d += dt.timedelta(days=1)
    return out


def _ism() -> list[Event]:
    out = []
    y, m = RULE_START.year, RULE_START.month
    while dt.date(y, m, 1) <= RULE_END:
        for name, n in (("ISM manufacturing survey", 1), ("ISM services survey", 3)):
            day = _business_day(y, m, n)
            out.append(Event(name, dt.datetime.combine(day, dt.time(10, 0), NEW_YORK),
                             "a business survey that can move the dollar; date by ISM's usual rule, not checked", "low"))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


EVENTS: list[Event] = sorted(
    [Event("US CPI (inflation)", _at(d, 8, 30), "inflation figures often move gold sharply in the first minutes") for d in _CPI]
    + [Event("US jobs report (NFP)", _at(d, 8, 30), "the monthly jobs report often moves gold sharply in the first minutes")
       for d in _JOBS]
    + [Event("Fed rate decision (FOMC)", _at(d, 14, 0), "statement at 14:00 and press conference at 14:30 New York; "
             "it can move gold sharply, and the next session's open") for d in _FOMC]
    + [Event("US PPI (producer prices)", _at(d, 8, 30), "producer inflation; it can move gold when it surprises", "medium")
       for d in _PPI]
    + [Event("US PCE inflation and GDP", _at(d, 8, 30), "PCE is the Fed's preferred inflation measure; BEA issues GDP the same "
             "morning", "medium") for d in _BEA]
    + [Event("US retail sales", _at(d, 8, 30), "consumer spending; a surprise can move the dollar and gold", "medium")
       for d in _RETAIL]
    + [Event("Fed minutes (FOMC)", _at((dt.date.fromisoformat(d) + dt.timedelta(days=21)).isoformat(), 14, 0),
             "the minutes of the last Fed meeting; sometimes moves gold", "low") for d in _FOMC]
    + [Event("ADP private payrolls (monthly)", _at(d, 8, 15), "ADP's monthly count of private jobs, usually two days before the "
             "official jobs report; it can move gold sharply when it surprises", "medium") for d in _ADP]
    + [Event("ADP weekly jobs estimate (NER Pulse)", _at(d, 8, 15), "ADP's weekly preliminary private-jobs estimate; usually a "
             "small move", "low") for d in _ADP_PULSE]
    + _claims() + _ism(),
    key=lambda e: e.at)


def coverage_ends() -> dt.date:
    return min(min(dt.date.fromisoformat(x[-1]) for x in (_CPI, _JOBS, _PPI, _BEA, _RETAIL, _ADP, _ADP_PULSE)), RULE_END)


def between(start: dt.datetime, end: dt.datetime) -> list[Event]:
    return [e for e in EVENTS if start <= e.at <= end]


def upcoming(now: dt.datetime, days: int = 14) -> list[Event]:
    return between(now - WARN_AFTER, now + dt.timedelta(days=days))


def near(now: dt.datetime) -> list[Event]:
    """Releases from 30 minutes ahead to 15 minutes ago: a ticket now trades into (or right after) the jump."""
    return between(now - WARN_AFTER, now + WARN_BEFORE)


def warnings_for(now: dt.datetime, until: dt.datetime | None = None) -> list[str]:
    """Plain warnings for a ticket made at `now` that may stay open until `until` (its flat-by time)."""
    out = []
    for e in near(now):
        mins = round((e.at - now).total_seconds() / 60)
        when = f"in {mins} minutes" if mins > 0 else ("now" if mins == 0 else f"{-mins} minutes ago")
        out.append(f"{e.name} at {e.at.astimezone(IST):%H:%M} IST ({when}): price can jump past your stop")
    if until is not None:
        for e in between(now + WARN_BEFORE, until):
            if e.level != "low":                                      # weekly claims and surveys would warn on every ticket
                out.append(f"{e.name} at {e.at.astimezone(IST):%H:%M} IST comes while this trade can still be open")
    if now.date() > coverage_ends():
        out.append("the US release calendar in this app has run out: add the new dates in global_markets/macro.py")
    return out
