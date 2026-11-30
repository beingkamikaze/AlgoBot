"""Research only: gold's opening drive after the 18:00 New York reopen (04:30 IST in winter), on RESEARCH DAYS ONLY.

The question (asked 30 Nov 2026 after a $45 rally in the first half hour of Monday's open): does a big first 30 or 60 minutes
keep going (momentum), or come back (fade)? Nothing here trades or scans; there is no live version. The data comes from
`research.research_columns`, which is cut before the held-back line, so this file cannot see a held-back day.

The settings grid was fixed before the first run and every setting is reported, good or bad:
  - opening range N: the first 30 or 60 minutes after the session starts;
  - a "big" drive: |close at N - open| at least k times the median drive of the previous 20 sessions, k = 1.5 or 2;
  - days: Mondays only (the weekly open), or every day;
  - side: momentum (with the drive) or fade (against it). The fade was added after a first look showed drives tending to
    come back, so it was chosen with sight of these days: treat any fade result as weaker evidence than momentum's.
Rules:
  - momentum: enter with the drive; stop at the far end of the opening range; target 2R;
  - fade: enter against it; stop beyond the opening range's extreme by 20% of the range; target the session's open;
  - entry at the next minute's open after minute N, longs at the ask and shorts at the bid, plus $0.10 slippage;
  - a long's stop watches the bid, a short's the ask; stop and target in the same minute: the stop wins; a gap through the stop
    fills at the open; a target fills only if traded through and pays no slippage;
  - out at 02:30 New York at the latest (before London opens); one trade a session; sized to lose $20 at the stop, at most
    $10,000 of gold; the opening range must be at least $1 wide, or the stop sits inside the noise.

Run by hand: python -m app.global_markets.asia_open
"""

from __future__ import annotations

import datetime as dt
import itertools
from dataclasses import dataclass

import numpy as np

from app.global_markets import research
from app.global_markets.clock import NEW_YORK, session_bounds
from app.global_markets.instruments import resolve
from app.global_markets.strategies.base import day_labels

SLIPPAGE = 0.10
RISK = 20.0
MAX_VALUE = 10_000.0
LOOKBACK = 20
EXIT_NY = dt.time(2, 30)
MIN_RANGE = 1.0


@dataclass(frozen=True)
class Setting:
    minutes: int
    k: float
    mondays_only: bool
    side: str                   # "momentum" or "fade"

    @property
    def name(self) -> str:
        return f"{self.side} {self.minutes}m k{self.k:g} {'Mondays' if self.mondays_only else 'all days'}"


GRID = [Setting(n, k, mon, side) for side, n, k, mon in itertools.product(("momentum", "fade"), (30, 60), (1.5, 2.0), (True, False))]


@dataclass
class Session:
    day: str
    monday: bool
    a: int                      # first minute index
    b: int                      # one past the last
    start: int                  # session start, unix seconds
    exit_t: int                 # 02:30 New York


def sessions(c: dict) -> list[Session]:
    t = c["t"]
    lab = day_labels(t)
    days, first = np.unique(lab, return_index=True)
    order = np.argsort(first)
    days, first = days[order], first[order]
    out = []
    for i, d in enumerate(days):
        a, b = int(first[i]), int(first[i + 1]) if i + 1 < len(days) else len(t)
        day = dt.date.fromisoformat(str(d))
        sb = session_bounds(day)
        if sb is None or b - a < 600 or int(t[a]) - int(sb[0].timestamp()) > 600:
            continue                                    # a short or late-starting session: no clean open to measure
        exit_t = int(dt.datetime.combine(day, EXIT_NY, NEW_YORK).timestamp())
        out.append(Session(str(d), day.weekday() == 0, a, b, int(sb[0].timestamp()), exit_t))
    return out


def run(c: dict, s: Setting, sess: list[Session] | None = None) -> list[dict]:
    inst = resolve("XAUUSD")
    t, bo, bh, bl, bc, ao, ah, al, ac = (c[k] for k in ("t", "bo", "bh", "bl", "bc", "ao", "ah", "al", "ac"))
    mo, mh, ml, mc = (bo + ao) / 2, (bh + ah) / 2, (bl + al) / 2, (bc + ac) / 2
    trades, drives = [], []
    for x in sess if sess is not None else sessions(c):
        end_or = x.start + s.minutes * 60
        j = int(np.searchsorted(t[x.a:x.b], end_or)) + x.a        # first minute after the opening range
        if j >= x.b or j - x.a < s.minutes // 2:
            continue
        o = float(mo[x.a])
        hi, lo = float(mh[x.a:j].max()), float(ml[x.a:j].min())
        drive = float(mc[j - 1]) - o
        past = drives[-LOOKBACK:]
        drives.append(abs(drive))
        if len(past) < LOOKBACK or (s.mondays_only and not x.monday) or hi - lo < MIN_RANGE:
            continue
        if abs(drive) < s.k * float(np.median(past)):
            continue
        up = drive > 0
        long = up if s.side == "momentum" else not up
        entry = float(ao[j]) + SLIPPAGE if long else float(bo[j]) - SLIPPAGE
        if s.side == "momentum":
            stop = lo if long else hi
        else:
            stop = (lo - 0.2 * (hi - lo)) if long else (hi + 0.2 * (hi - lo))
        risk = entry - stop if long else stop - entry
        if risk <= 0.05:
            continue
        target = (entry + 2 * risk if long else entry - 2 * risk) if s.side == "momentum" else o
        if (long and target <= entry) or (not long and target >= entry):
            continue
        lots = inst.lots_for_risk(RISK, risk, 2 * SLIPPAGE)
        lots = min(lots, np.floor(MAX_VALUE / (entry * inst.contract_size) / inst.lot_step) * inst.lot_step)
        if lots < inst.min_lot:
            continue
        units = inst.units(lots)
        exit_px = reason = None
        k = j
        for k in range(j, x.b):
            if t[k] + 60 > x.exit_t:
                exit_px, reason = (float(bo[k]) - SLIPPAGE if long else float(ao[k]) + SLIPPAGE), "time"
                break
            first = k > j
            if long and bl[k] <= stop:
                exit_px, reason = (min(stop, float(bo[k])) if first else stop) - SLIPPAGE, "stop"
                break
            if not long and ah[k] >= stop:
                exit_px, reason = (max(stop, float(ao[k])) if first else stop) + SLIPPAGE, "stop"
                break
            if long and bh[k] > target or not long and al[k] < target:
                exit_px, reason = target, "target"
                break
        if exit_px is None:
            exit_px, reason = (float(bc[x.b - 1]) - SLIPPAGE if long else float(ac[x.b - 1]) + SLIPPAGE), "session-end"
        net = (exit_px - entry) * units if long else (entry - exit_px) * units
        trades.append({"day": x.day, "monday": x.monday, "side": "buy" if long else "sell", "drive": round(drive, 2),
                       "entry": round(entry, 2), "stop": round(stop, 2), "target": round(target, 2), "exit": round(exit_px, 2),
                       "reason": reason, "lots": lots, "net": round(net, 2), "r": round(net / (risk * units), 3)})
    return trades


def summary(trades: list[dict]) -> dict:
    if not trades:
        return {"trades": 0}
    r = np.array([x["r"] for x in trades])
    net = np.array([x["net"] for x in trades])
    wins, losses = net[net > 0].sum(), -net[net < 0].sum()
    eq = np.cumsum(net)
    years = {}
    for x in trades:
        years.setdefault(x["day"][:4], []).append(x["r"])
    return {"trades": len(trades), "expectancy_r": round(float(r.mean()), 3), "median_r": round(float(np.median(r)), 3),
            "win_rate": round(float((net > 0).mean()), 3), "profit_factor": round(float(wins / losses), 2) if losses else None,
            "net": round(float(net.sum()), 2), "max_drawdown": round(float((np.maximum.accumulate(eq) - eq).max()), 2),
            "by_year": {y: round(float(np.mean(v)), 3) for y, v in sorted(years.items())}}


def main() -> None:
    c = research.research_columns("XAUUSD")
    if c is None:
        raise SystemExit("no research days stored")
    sess = sessions(c)
    print(f"{len(sess)} research sessions with a clean open, {sess[0].day} to {sess[-1].day}; {sum(x.monday for x in sess)} Mondays")
    for s in GRID:
        m = summary(run(c, s, sess))
        print(f"{s.name:32s} {m}")


if __name__ == "__main__":
    main()
