"""Research only: supply and demand zones as an intraday strategy on NSE, on RESEARCH DAYS ONLY.

The question (asked 1 Dec 2026): do textbook supply and demand zones give an edge intraday on Nifty 100 stocks and on
Nifty / Bank Nifty futures, after Zerodha's charges and slippage? Nothing here scans, trades or is registered as a strategy;
there is no live version and no Lab test was spent. Bars come from `research_bars`, which drops every bar on or after the
NSE held-back cutoff (`app.fno_research.calendar.CUTOFF`, 2025-02-05, the session at 70 % of the NIFTY 5-minute bar store,
pinned so new data never moves it), and `simulate` refuses a held-back bar, so this file cannot see a held-back day.

Everything below was written down BEFORE the first run, and every setting is reported, good or bad.

Zones (the textbook "boring base, exciting departure": rally-base-rally / drop-base-rally make demand, the mirror supply),
drawn on 15-minute bars built from the 5-minute store (09:15, 09:30, ... so they match the exchange's 15-minute bars):
  - a boring bar: body (|close - open|) at most half of its high-low range; a bar with no range is not a base;
  - a base: 1 to 3 consecutive boring bars right before the departure bar, in the same session; a run of more than 3
    boring bars is a consolidation, not a base, and makes no zone;
  - the departure: the next bar, an exciting bar (body more than half its range) whose range is at least K x ATR(14)
    of the 15-minute bars (ATR as of the departure bar's close), closing above the base's high (demand) or below the
    base's low (supply); base and departure must be in the same session (no overnight gaps as departures);
  - the zone is the base's high-low range. Demand: proximal edge = base high, distal edge = base low. Supply: proximal =
    base low, distal = base high;
  - a zone exists from the departure bar's close (15 minutes after it opens) and no earlier;
  - it stays valid for the session it formed in and the next 2 sessions, until price first returns to it.
Trading, on 5-minute bars:
  - only the FIRST return is traded: the first 5-minute bar after the zone exists that trades into it (low <= proximal
    for demand, high >= proximal for supply) uses the zone up, traded or not (in a position, outside hours, out of trades
    for the day, or a bar that opens beyond the far edge: the zone is spent with no trade);
  - if one bar returns to several zones of a side, the first one price reaches is the one traded (the highest demand
    zone, the lowest supply zone); all of them are spent;
  - entry style "touch": a resting limit at the proximal edge. Fills only if price trades THROUGH it (low < proximal for a
    long), at the proximal, or at the open if the bar opens inside the zone; no slippage (a resting limit). The stop is
    checked in the fill bar (the stop wins), the target is not (pessimistic);
  - entry style "rejection": the returning bar must close back outside the zone (above the proximal for demand) without
    trading through the stop; enter at the next bar's open plus slippage, like every other NSE backtest
    (`app.backtest.engine`); if that open is already beyond the stop, no trade;
  - stop: the distal edge plus a buffer of 0.1 x the zone's ATR (below demand, above supply);
  - target "2R": twice the risk from the actual entry. Target "opposite": the proximal edge of the nearest valid fresh
    opposing zone beyond the entry (the next supply zone above a long); the trade is taken only if that is at least 2R
    away (the textbook's "at least 2 to 1"), and not at all if there is no such zone;
  - entries from 09:15 to the bar starting 14:30 (last entry); everything open is closed at the close of the bar ending
    15:15; at most 2 trades per symbol per session, one position at a time; no new entry on the bar a position closes;
  - fills as in `app.backtest.engine`: 2 bps slippage on market-type fills (rejection entries, stops, time exits), stop and
    target in the same bar: the stop wins; a gap beyond the stop fills at the open; a target fills only if traded through;
    stops closer than 0.05 % of the price are skipped (inside the noise);
  - stocks: Zerodha equity-intraday charges, sized to lose Rs 2,000 at the stop, at most Rs 2,00,000 a position. Nifty /
    Bank Nifty: one lot of the future (65 / 30, today's lots for every year), priced from the index (no basis, like every
    NSE futures backtest here), Zerodha futures charges. R = net P&L after charges / money at risk.
Settings grid, fixed in advance (8): K in {1.0, 1.5} x entry in {touch, rejection} x target in {2R, opposite}.
Universe: today's Nifty 100 list (survivorship: stocks that left the index since 2021 are missing) plus NIFTY and
BANKNIFTY futures. In-sample sessions: 2021-01-01 to 2025-02-04.

Run by hand (several minutes): .venv/bin/python -m app.nse_research.supply_demand
"""

from __future__ import annotations

import datetime as dt
import itertools
import math
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass

import numpy as np

from app.backtest.engine import BacktestConfig, _slip, size
from app.core.calendar import IST
from app.core.costs import round_to_tick
from app.core.instruments import Instrument, resolve
from app.fno_research.calendar import CUTOFF, HeldBackError
from app.indicators import core
from app.market import store
from app.market.models import Bar

# ---------------------------------------------------------------- the fixed rules

BASE_MAX_BARS = 3
BORING_BODY = 0.5                 # body <= this share of the range: a base bar; above it: an exciting bar
ATR_N = 14
ZONE_SESSIONS = 3                 # the formation session and the next 2
STOP_BUFFER_ATR = 0.1
MIN_TARGET_R = 2.0                # the opposite zone must be at least this far
TARGET_R = 2.0
LAST_ENTRY_MINUTE = 315           # 09:15 + 315 = the bar starting 14:30
FLAT_BY_MINUTE = 360              # the bar ending 15:15
MAX_TRADES_PER_SESSION = 2
SLIPPAGE_BPS = 2.0
MIN_RISK_PCT = 0.05

GRID = [{"departure_atr": k, "entry": e, "target": t}
        for k, e, t in itertools.product((1.0, 1.5), ("touch", "rejection"), ("2R", "opposite"))]
INDEX = ("NIFTY", "BANKNIFTY")
CUTOFF_ISO = CUTOFF.isoformat()


# ---------------------------------------------------------------- data, research days only

def _session(t: int) -> str:
    return dt.datetime.fromtimestamp(int(t), IST).date().isoformat()


def research_bars(symbol: str, tf: str = "5m") -> list[Bar]:
    """The bar store's bars for `symbol`, cut before the held-back cutoff: a held-back bar never leaves this function."""
    return [b for b in store.read(symbol, tf) if _session(b.t) < CUTOFF_ISO]


@dataclass
class Bars:
    t: list[int]
    o: list[float]
    h: list[float]
    l: list[float]  # noqa: E741
    c: list[float]
    session: list[str]
    minute: list[int]              # minutes after 09:15 at the bar's start

    @classmethod
    def from_bars(cls, bars: list[Bar]) -> Bars:
        local = [dt.datetime.fromtimestamp(int(b.t), IST) for b in bars]
        sess = [d.date().isoformat() for d in local]
        if sess and max(sess) >= CUTOFF_ISO:
            raise HeldBackError(f"bars on or after {CUTOFF_ISO} are held back: research never reads them")
        return cls([int(b.t) for b in bars], [b.o for b in bars], [b.h for b in bars], [b.l for b in bars],
                   [b.c for b in bars], sess, [d.hour * 60 + d.minute - 555 for d in local])


def to_15m(b: Bars) -> Bars:
    """15-minute bars from 5-minute ones, aligned to 09:15, 09:30, ... within each session."""
    keys: list[tuple[str, int]] = []
    agg: dict[tuple[str, int], list] = {}
    for i in range(len(b.t)):
        k = (b.session[i], b.minute[i] // 15)
        if k not in agg:
            keys.append(k)
            agg[k] = [b.t[i] - (b.minute[i] % 15) * 60, b.o[i], b.h[i], b.l[i], b.c[i]]
        else:
            a = agg[k]
            a[2], a[3], a[4] = max(a[2], b.h[i]), min(a[3], b.l[i]), b.c[i]
    rows = [agg[k] for k in keys]
    return Bars([r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows], [r[3] for r in rows],
                [r[4] for r in rows], [k[0] for k in keys], [k[1] * 15 for k in keys])


# ---------------------------------------------------------------- zones

@dataclass
class Zone:
    side: str                      # "demand" (trade long) or "supply" (trade short)
    proximal: float
    distal: float
    atr: float
    session: str                   # formed in
    ready_t: int                   # the departure bar's close: the zone exists from here
    base_bars: int
    departure_x: float             # departure range in ATRs

    @property
    def stop(self) -> float:
        b = STOP_BUFFER_ATR * self.atr
        return self.distal - b if self.side == "demand" else self.distal + b


def find_zones(b15: Bars, departure_atr: float) -> list[Zone]:
    """Every zone, in the order they become known. Uses only bars up to each departure bar."""
    h, lo, o, c = np.array(b15.h), np.array(b15.l), np.array(b15.o), np.array(b15.c)
    atr = core.atr(h, lo, c, ATR_N)
    rng = h - lo
    body = np.abs(c - o)
    boring = (rng > 0) & (body <= BORING_BODY * rng)
    out: list[Zone] = []
    for j in range(1, len(c)):
        if boring[j] or rng[j] <= 0 or math.isnan(atr[j]) or rng[j] < departure_atr * atr[j]:
            continue
        run = 0
        k = j - 1
        while k >= 0 and boring[k] and b15.session[k] == b15.session[j]:
            run += 1
            k -= 1
            if run > BASE_MAX_BARS:
                break
        if run == 0 or run > BASE_MAX_BARS:
            continue
        base_hi, base_lo = float(h[j - run:j].max()), float(lo[j - run:j].min())
        x = float(rng[j] / atr[j])
        ready = b15.t[j] + 15 * 60
        if c[j] > o[j] and c[j] > base_hi:
            out.append(Zone("demand", base_hi, base_lo, float(atr[j]), b15.session[j], ready, run, x))
        elif c[j] < o[j] and c[j] < base_lo:
            out.append(Zone("supply", base_lo, base_hi, float(atr[j]), b15.session[j], ready, run, x))
    return out


# ---------------------------------------------------------------- the simulation

def _opposite_target(zones: list[Zone], long: bool, entry: float) -> float | None:
    if long:
        above = [z.proximal for z in zones if z.side == "supply" and z.proximal > entry]
        return min(above) if above else None
    below = [z.proximal for z in zones if z.side == "demand" and z.proximal < entry]
    return max(below) if below else None


def _charges(inst: Instrument, long: bool, entry: float, exit_: float, qty: int) -> tuple[float, float]:
    buy_v, sell_v = (entry * qty, exit_ * qty) if long else (exit_ * qty, entry * qty)
    gross = (exit_ - entry) * qty if long else (entry - exit_) * qty
    return gross, inst.charges(buy_v, sell_v).total


def simulate(b: Bars, zones: list[Zone], setting: dict, inst: Instrument, cfg: BacktestConfig) -> list[dict]:
    """Trade the first return to each fresh zone, bar by bar. A zone is used only once it exists (ready_t <= bar start)."""
    if b.session and max(b.session) >= CUTOFF_ISO:
        raise HeldBackError(f"bars on or after {CUTOFF_ISO} are held back: research never reads them")
    touch_entry = setting["entry"] == "touch"
    zones = sorted(zones, key=lambda z: z.ready_t)
    # session index for the validity window
    sess_order: dict[str, int] = {}
    for s in b.session:
        sess_order.setdefault(s, len(sess_order))
    zp = 0
    live: list[Zone] = []
    trades: list[dict] = []
    pos: dict | None = None
    pending: dict | None = None
    taken: dict[str, int] = defaultdict(int)
    n = len(b.t)
    for i in range(n):
        s, m = b.session[i], b.minute[i]
        si = sess_order[s]
        last_of_session = i == n - 1 or b.session[i + 1] != s
        while zp < len(zones) and zones[zp].ready_t <= b.t[i]:
            live.append(zones[zp])
            zp += 1
        live = [z for z in live if z.session in sess_order and si - sess_order[z.session] < ZONE_SESSIONS]
        closed_now = False

        # 1. a rejection signal enters at this bar's open
        if pending is not None:
            p, pending = pending, None
            if p["session"] == s:
                long = p["long"]
                entry = round_to_tick(_slip(b.o[i], cfg.slippage_bps, long), inst.tick(b.o[i]), up=long)
                pos = _open(p["zone"], long, entry, i, b, live, setting, inst, cfg, taken)

        # 2. manage an open position (a limit filled this bar was already checked against its stop)
        if pos is not None:
            r = _manage(pos, i, b, cfg, last_of_session)
            if r is not None:
                trades.append(_close(pos, i, r[0], r[1], b, inst))
                pos, closed_now = None, True

        # 3. returns to fresh zones: the first one uses the zone up, traded or not
        hit_d = [z for z in live if z.side == "demand" and b.l[i] <= z.proximal]
        hit_s = [z for z in live if z.side == "supply" and b.h[i] >= z.proximal]
        if not hit_d and not hit_s:
            continue
        spent = {id(z) for z in hit_d + hit_s}
        live = [z for z in live if id(z) not in spent]
        can = (pos is None and pending is None and not closed_now and not last_of_session
               and m <= LAST_ENTRY_MINUTE and taken[s] < MAX_TRADES_PER_SESSION)
        if not can:
            continue
        # the side price reached first in this bar: if both, the one nearer the open
        zd = max(hit_d, key=lambda z: z.proximal) if hit_d else None
        zs = min(hit_s, key=lambda z: z.proximal) if hit_s else None
        if zd and zs:
            zd, zs = (zd, None) if abs(b.o[i] - zd.proximal) <= abs(zs.proximal - b.o[i]) else (None, zs)
        z = zd or zs
        long = z.side == "demand"
        beyond = b.o[i] <= z.stop if long else b.o[i] >= z.stop
        if beyond:
            continue
        if touch_entry:
            through = b.l[i] < z.proximal if long else b.h[i] > z.proximal
            if not through:
                continue
            px = min(b.o[i], z.proximal) if long else max(b.o[i], z.proximal)
            entry = round_to_tick(px, inst.tick(px), up=not long)        # a limit fills at its price or better
            pos = _open(z, long, entry, i, b, live, setting, inst, cfg, taken, limit=True)
            if pos is not None and (b.l[i] <= pos["stop"] if long else b.h[i] >= pos["stop"]):
                exit_ = _slip(pos["stop"], cfg.slippage_bps, worse_up=not long)
                trades.append(_close(pos, i, exit_, "stop", b, inst))
                pos = None
        else:
            back = b.c[i] > z.proximal if long else b.c[i] < z.proximal
            safe = b.l[i] > z.stop if long else b.h[i] < z.stop
            if back and safe:
                pending = {"zone": z, "long": long, "session": s}
    return trades


def _open(z: Zone, long: bool, entry: float, i: int, b: Bars, live: list[Zone], setting: dict, inst: Instrument,
          cfg: BacktestConfig, taken: dict, limit: bool = False) -> dict | None:
    stop = z.stop
    risk = entry - stop if long else stop - entry
    if risk <= entry * cfg.min_risk_pct / 100:
        return None
    if setting["target"] == "2R":
        target = entry + TARGET_R * risk if long else entry - TARGET_R * risk
    else:
        target = _opposite_target(live, long, entry)
        if target is None or abs(target - entry) < MIN_TARGET_R * risk:
            return None
    qty = size(entry, risk, cfg, inst)
    if qty <= 0:
        return None
    taken[b.session[i]] += 1
    return {"zone": z, "long": long, "entry": entry, "stop": stop, "target": target, "risk": risk, "qty": qty,
            "entry_i": i, "limit": limit}


def _manage(pos: dict, i: int, b: Bars, cfg: BacktestConfig, last_of_session: bool) -> tuple[float, str] | None:
    long, stop, target = pos["long"], pos["stop"], pos["target"]
    gap_open = i > pos["entry_i"]
    if long and b.l[i] <= stop:
        base = b.o[i] if gap_open and b.o[i] < stop else stop
        return _slip(base, cfg.slippage_bps, worse_up=False), "stop"
    if not long and b.h[i] >= stop:
        base = b.o[i] if gap_open and b.o[i] > stop else stop
        return _slip(base, cfg.slippage_bps, worse_up=True), "stop"
    if long and b.h[i] > target or not long and b.l[i] < target:
        return target, "target"
    if b.minute[i] + 5 >= cfg.flat_by_minute or last_of_session:
        return _slip(b.c[i], cfg.slippage_bps, worse_up=not long), "time"
    return None


def _close(pos: dict, i: int, exit_: float, reason: str, b: Bars, inst: Instrument) -> dict:
    gross, costs = _charges(inst, pos["long"], pos["entry"], exit_, pos["qty"])
    at_risk = pos["risk"] * pos["qty"]
    z: Zone = pos["zone"]
    return {"symbol": inst.symbol, "segment": "index" if inst.kind == "future" else "stock",
            "side": "buy" if pos["long"] else "sell", "session": b.session[pos["entry_i"]],
            "entry_t": b.t[pos["entry_i"]], "exit_t": b.t[i], "entry": round(pos["entry"], 2),
            "stop": round(pos["stop"], 2), "target": round(pos["target"], 2), "exit": round(float(exit_), 2),
            "exit_reason": reason, "qty": pos["qty"], "gross": round(gross, 2), "costs": round(costs, 2),
            "net": round(gross - costs, 2), "r": (gross - costs) / at_risk if at_risk else 0.0,
            "gross_r": gross / at_risk if at_risk else 0.0, "zone_session": z.session, "base_bars": z.base_bars}


# ---------------------------------------------------------------- the run and the report

def universe() -> list[str]:
    from app.market import nse
    return list(nse.constituents("NIFTY100")) + [f"{s}-FUT" for s in INDEX]


def run_symbol(symbol: str, grid: list[dict] = GRID) -> dict[int, list[dict]]:
    inst = resolve(symbol)
    bars = research_bars(inst.data_symbol)
    if len(bars) < 500:
        return {}
    b = Bars.from_bars(bars)
    b15 = to_15m(b)
    cfg = BacktestConfig(slippage_bps=SLIPPAGE_BPS, flat_by_minute=FLAT_BY_MINUTE, min_risk_pct=MIN_RISK_PCT,
                         fixed_lots=1 if inst.kind == "future" else None)
    zones = {k: find_zones(b15, k) for k in sorted({g["departure_atr"] for g in grid})}
    return {gi: simulate(b, zones[g["departure_atr"]], g, inst, cfg) for gi, g in enumerate(grid)}


def stats(trades: list[dict]) -> dict:
    if not trades:
        return {"trades": 0}
    r = np.array([t["r"] for t in trades])
    order = np.argsort([t["exit_t"] for t in trades], kind="stable")
    eq = np.cumsum(r[order])
    dd = float((np.maximum.accumulate(np.concatenate([[0.0], eq]))[1:] - eq).max())
    wins, losses = r[r > 0].sum(), -r[r < 0].sum()
    return {"trades": len(r), "win_rate": round(float((r > 0).mean()) * 100, 1), "avg_r": round(float(r.mean()), 3),
            "gross_r": round(float(np.mean([t["gross_r"] for t in trades])), 3), "total_r": round(float(r.sum()), 1),
            "profit_factor": round(float(wins / losses), 2) if losses else None, "max_dd_r": round(dd, 1)}


def report(by_setting: dict[int, list[dict]], grid: list[dict] = GRID) -> dict:
    out = {}
    for gi, g in enumerate(grid):
        tr = by_setting.get(gi, [])
        if tr and max(t["session"] for t in tr) >= CUTOFF_ISO:
            raise HeldBackError("a held-back trade reached the report")
        groups = {"all": tr}
        for key in ("segment", "side"):
            for v in sorted({t[key] for t in tr}):
                groups[f"{key}={v}"] = [t for t in tr if t[key] == v]
        for y in sorted({t["session"][:4] for t in tr}):
            groups[f"year={y}"] = [t for t in tr if t["session"][:4] == y]
        exits = defaultdict(int)
        for t in tr:
            exits[t["exit_reason"]] += 1
        out[gi] = {"setting": g, "groups": {k: stats(v) for k, v in groups.items()}, "exits": dict(exits)}
    return out


def main() -> None:
    syms = universe()
    merged: dict[int, list[dict]] = defaultdict(list)
    errors = []
    with ProcessPoolExecutor(max_workers=6) as pool:
        for sym, res in zip(syms, pool.map(_safe, syms)):
            if isinstance(res, str):
                errors.append(f"{sym}: {res}")
                continue
            for gi, tr in res.items():
                merged[gi].extend(tr)
    rep = report(merged)
    print(f"Supply and demand zones, research days before {CUTOFF_ISO}, {len(syms)} symbols, errors: {errors or 'none'}")
    for gi, row in rep.items():
        g = row["setting"]
        print(f"\n[{gi}] departure {g['departure_atr']} ATR, entry {g['entry']}, target {g['target']}  exits {row['exits']}")
        for k, s in row["groups"].items():
            if s["trades"]:
                print(f"   {k:16s} n={s['trades']:6d} win {s['win_rate']:5.1f}%  avg {s['avg_r']:+.3f}R "
                      f"(gross {s['gross_r']:+.3f}R)  total {s['total_r']:+8.1f}R  pf {s['profit_factor']}  "
                      f"worst dd {s['max_dd_r']:.1f}R")


def _safe(sym: str):
    try:
        return run_symbol(sym)
    except Exception as e:  # noqa: BLE001 - one bad symbol never sinks the run
        return f"{type(e).__name__}: {e}"


if __name__ == "__main__":
    main()
