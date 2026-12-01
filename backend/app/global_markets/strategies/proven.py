"""Four documented gold ideas, written on 1 Dec 2026 with every setting fixed BEFORE any of them ran: a volatility pattern, an event
reaction, a gold-specific market structure and a time-of-day effect (none of them "proven": each is judged here the same way as the
other strategies, on research days with real bid and ask and costs).

  - nr7-breakout: Toby Crabel's narrow-range / inside-day breakout (Day Trading with Short Term Price Patterns, 1990);
  - news-fade: fading the first spike after US CPI and jobs-report releases (dates from BLS's own archive, below);
  - fix-fade: fading the move into the London PM gold fix (15:00 London);
  - asia-drift: holding gold through the Asian hours, after the reopen's quiet period, out before London.
"""

from __future__ import annotations

import datetime as dt

import numpy as np

from app.domain.signal import Condition
from app.global_markets import macro
from app.global_markets.clock import LONDON, NEW_YORK, TradingWindow
from app.global_markets.strategies.base import Candidate, Frame, Strategy

# Release days from the BLS archives (https://www.bls.gov/bls/news-release/cpi.htm and .../empsit.htm), read 1 Dec 2026; later days
# come from macro.py's official schedules.
CPI_PAST = ["2021-01-13", "2021-02-10", "2021-03-10", "2021-04-13", "2021-05-12", "2021-06-10", "2021-07-13", "2021-08-11",
            "2021-09-14", "2021-10-13", "2021-11-10", "2021-12-10", "2022-01-12", "2022-02-10", "2022-03-10", "2022-04-12",
            "2022-05-11", "2022-06-10", "2022-07-13", "2022-08-10", "2022-09-13", "2022-10-13", "2022-11-10", "2022-12-13",
            "2023-01-12", "2023-02-14", "2023-03-14", "2023-04-12", "2023-05-10", "2023-06-13", "2023-07-12", "2023-08-10",
            "2023-09-13", "2023-10-12", "2023-11-14", "2023-12-12", "2024-01-11", "2024-02-13", "2024-03-12", "2024-04-10",
            "2024-05-15", "2024-06-12", "2024-07-11", "2024-08-14", "2024-09-11", "2024-10-10", "2024-11-13", "2024-12-11",
            "2025-01-15", "2025-02-12"]
JOBS_PAST = ["2021-01-08", "2021-02-05", "2021-03-05", "2021-04-02", "2021-05-07", "2021-06-04", "2021-07-02", "2021-08-06",
             "2021-09-03", "2021-10-08", "2021-11-05", "2021-12-03", "2022-01-07", "2022-02-04", "2022-03-04", "2022-04-01",
             "2022-05-06", "2022-06-03", "2022-07-08", "2022-08-05", "2022-09-02", "2022-10-07", "2022-11-04", "2022-12-02",
             "2023-01-06", "2023-02-03", "2023-03-10", "2023-04-07", "2023-05-05", "2023-06-02", "2023-07-07", "2023-08-04",
             "2023-09-01", "2023-10-06", "2023-11-03", "2023-12-08", "2024-01-05", "2024-02-02", "2024-03-08", "2024-04-05",
             "2024-05-03", "2024-06-07", "2024-07-05", "2024-08-02", "2024-09-06", "2024-10-04", "2024-11-01", "2024-12-06",
             "2025-01-10", "2025-02-07"]


def release_days() -> set[str]:
    """New York dates with a CPI or jobs report at 08:30."""
    later = {e.at.astimezone(NEW_YORK).date().isoformat() for e in macro.EVENTS
             if e.name.startswith(("US CPI", "US jobs report"))}
    return set(CPI_PAST) | set(JOBS_PAST) | later


def _m(x: float) -> str:
    return f"{x:,.2f}"


def _day_ranges(f: Frame) -> dict[str, tuple[float, float]]:
    """Each trading day's high and low, from the frame's bars (used only for days BEFORE the bar being checked)."""
    if "day_ranges" not in f._cache:
        out: dict[str, tuple[float, float]] = {}
        for d in np.unique(f.day):
            sel = f.day == d
            out[str(d)] = (float(f.h[sel].max()), float(f.l[sel].min()))
        f._cache["day_ranges"] = out
        f._cache["day_order"] = [str(d) for d in sorted(np.unique(f.day))]
    return f._cache["day_ranges"]


class Nr7Breakout(Strategy):
    id = "nr7-breakout"
    version = "1"
    name = "Narrow-range (NR7) or inside-day breakout"
    description = ("If yesterday's range was the narrowest of the last 7 days, or inside the day before's range, trade the day's "
                   "first 5-minute close beyond yesterday's high or low. Stop at the middle of yesterday's range; target 2R.")
    timeframe = "5m"
    defaults = {"lookback_days": 7, "target_r": 2.0}
    param_help = {"lookback_days": "yesterday must be the narrowest of this many days", "target_r": "target in R"}

    def check(self, f: Frame, i: int) -> Candidate | None:
        p = self.params
        ranges = _day_ranges(f)
        order = f._cache["day_order"]
        today = str(f.day[i])
        k = order.index(today)
        if k < p["lookback_days"]:
            return None
        prev = [ranges[d] for d in order[k - p["lookback_days"]:k]]          # the days before today, oldest first
        yh, yl = prev[-1]
        widths = [h - lo for h, lo in prev]
        nr = widths[-1] <= min(widths)
        inside = yh < prev[-2][0] and yl > prev[-2][1]
        if not (nr or inside):
            return None
        start = int(np.searchsorted(f.day, f.day[i], side="left"))
        earlier = f.c[start:i]
        if np.any(earlier > yh) or np.any(earlier < yl):
            return None
        up, dn = f.c[i] > yh, f.c[i] < yl
        if not (up or dn):
            return None
        mid = (yh + yl) / 2
        why = f"narrowest range of {p['lookback_days']} days" if nr else "an inside day"
        return Candidate(
            side="buy" if up else "sell", signal_index=i, stop=round(mid, 2), target_r=p["target_r"],
            rule=f"Yesterday was {why} ({_m(yl)} to {_m(yh)}); first 5-minute close {'above' if up else 'below'} it.",
            conditions=[Condition(name="Quiet yesterday", met=True, detail=why),
                        Condition(name="First break today", met=True, detail=f"{_m(f.c[i])} vs {_m(yh if up else yl)}")],
            invalidation=f"Price falls back to the middle of yesterday's range ({_m(mid)}).",
            stop_reason="the middle of yesterday's range")


class NewsFade(Strategy):
    id = "news-fade"
    version = "1"
    name = "Fade the CPI / jobs-report spike"
    description = ("On US CPI and jobs-report days, if gold moved at least 2 ATR between 08:30 and 08:45 New York, trade the other way "
                   "at 08:45: stop beyond the spike's extreme, target half the spike back.")
    timeframe = "5m"
    defaults = {"min_move_atr": 2.0, "atr_n": 14, "stop_buffer_atr": 0.25, "retrace": 0.5, "min_target_r": 0.5}
    param_help = {"min_move_atr": "the spike must be at least this many ATRs", "atr_n": "ATR length",
                  "stop_buffer_atr": "stop this many ATRs beyond the spike's extreme", "retrace": "target this share of the spike back",
                  "min_target_r": "skip when the target is less than this many R away"}

    def check(self, f: Frame, i: int) -> Candidate | None:
        p = self.params
        if int(f.ny_minute[i]) != 8 * 60 + 40:                   # the bar 08:40-08:45 New York has just closed
            return None
        ny_day = dt.datetime.fromtimestamp(int(f.t[i]), NEW_YORK).date().isoformat()
        if ny_day not in _RELEASES:
            return None
        j = i - 3                                                # the bar 08:25-08:30: its close is the price before the release
        if j < 15 or int(f.ny_minute[j]) != 8 * 60 + 25:
            return None
        a = float(f.ind("atr", p["atr_n"])[j])
        if np.isnan(a) or a <= 0:
            return None
        move = float(f.c[i] - f.c[j])
        if abs(move) < p["min_move_atr"] * a:
            return None
        up = move > 0                                            # spiked up: sell the fade
        extreme = float(f.h[j + 1:i + 1].max()) if up else float(f.l[j + 1:i + 1].min())
        stop = extreme + p["stop_buffer_atr"] * a if up else extreme - p["stop_buffer_atr"] * a
        risk = abs(stop - f.c[i])
        target_r = p["retrace"] * abs(move) / risk if risk else 0.0
        if target_r < p["min_target_r"]:
            return None
        return Candidate(
            side="sell" if up else "buy", signal_index=i, stop=round(stop, 2), target_r=round(target_r, 2),
            rule=f"The 08:30 release moved gold {move:+.2f} ({abs(move) / a:.1f} ATR) by 08:45 New York: fade half of it.",
            conditions=[Condition(name="Release day", met=True, detail=ny_day),
                        Condition(name="Big spike", met=True, detail=f"{move:+.2f} vs ATR {_m(a)}")],
            invalidation=f"Price goes beyond the spike's extreme of {_m(extreme)}.",
            stop_reason=f"{p['stop_buffer_atr']:g} ATR beyond the spike's extreme")


_RELEASES = release_days()


class FixFade(Strategy):
    id = "fix-fade"
    version = "1"
    name = "Fade the move into the London PM fix"
    description = ("If gold moved at least 1.5 ATR in the half hour into the 15:00 London gold fix, trade the other way at 15:00: stop "
                   "beyond that half hour's extreme, target 2R, out by 16:00 London.")
    timeframe = "5m"
    window = TradingWindow(entry_start=dt.time(14, 55), entry_end=dt.time(10, 10), flat_by=dt.time(11, 0))
    defaults = {"min_move_atr": 1.5, "atr_n": 14, "stop_buffer_atr": 0.25, "target_r": 2.0}
    param_help = {"min_move_atr": "the move into the fix must be at least this many ATRs", "atr_n": "ATR length",
                  "stop_buffer_atr": "stop this many ATRs beyond the half hour's extreme", "target_r": "target in R"}

    def check(self, f: Frame, i: int) -> Candidate | None:
        p = self.params
        ldn = dt.datetime.fromtimestamp(int(f.t[i]), LONDON)
        if (ldn.hour, ldn.minute) != (14, 55) or i < 6 + p["atr_n"]:
            return None                                          # the bar 14:55-15:00 London (the fix) has just closed
        j = i - 6                                                # the bar 14:25-14:30: its close starts the half hour
        a = float(f.ind("atr", p["atr_n"])[j])
        if np.isnan(a) or a <= 0 or f.day[j] != f.day[i]:
            return None
        move = float(f.c[i] - f.c[j])
        if abs(move) < p["min_move_atr"] * a:
            return None
        up = move > 0
        extreme = float(f.h[j + 1:i + 1].max()) if up else float(f.l[j + 1:i + 1].min())
        stop = extreme + p["stop_buffer_atr"] * a if up else extreme - p["stop_buffer_atr"] * a
        return Candidate(
            side="sell" if up else "buy", signal_index=i, stop=round(stop, 2), target_r=p["target_r"],
            rule=f"Gold moved {move:+.2f} ({abs(move) / a:.1f} ATR) into the 15:00 London fix: trade the other way.",
            conditions=[Condition(name="Move into the fix", met=True, detail=f"{move:+.2f} vs ATR {_m(a)}")],
            invalidation=f"Price goes beyond the half hour's extreme of {_m(extreme)}.",
            stop_reason=f"{p['stop_buffer_atr']:g} ATR beyond the half hour's extreme")


class AsiaDrift(Strategy):
    id = "asia-drift"
    version = "1"
    name = "Asian-hours drift (long)"
    description = ("Buys at 18:15 New York, after the reopen's quiet period, and holds through the Asian hours; out at 02:45 New York, "
                   "before London opens. Stop 3 ATR of the hourly bars.")
    timeframe = "5m"
    window = TradingWindow(entry_start=dt.time(23, 15), entry_end=dt.time(2, 45), flat_by=dt.time(2, 45))
    defaults = {"stop_h1_atr": 3.0, "h1_atr_n": 14, "target_r": 10.0}
    param_help = {"stop_h1_atr": "stop this many hourly ATRs below", "h1_atr_n": "hourly ATR length",
                  "target_r": "target in R (10: in practice the 02:45 exit decides)"}

    def check(self, f: Frame, i: int) -> Candidate | None:
        p = self.params
        if int(f.ny_minute[i]) != 18 * 60 + 10:                  # the bar 18:10-18:15 New York has just closed
            return None
        a = float(f.ind("htf", "1h", "atr", p["h1_atr_n"])[i])
        if np.isnan(a) or a <= 0:
            return None
        stop = float(f.c[i]) - p["stop_h1_atr"] * a
        return Candidate(
            side="buy", signal_index=i, stop=round(stop, 2), target_r=p["target_r"],
            rule="Asian-hours drift: long from 18:15 New York, out at 02:45 New York before London opens.",
            conditions=[Condition(name="Time of day", met=True, detail="18:15 New York, after the reopen's quiet period")],
            invalidation=f"A fall to {_m(stop)} ({p['stop_h1_atr']:g} hourly ATRs).",
            stop_reason=f"{p['stop_h1_atr']:g} x hourly ATR of {_m(a)}")


PROVEN = (Nr7Breakout, NewsFade, FixFade, AsiaDrift)
