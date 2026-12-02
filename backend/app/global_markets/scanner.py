"""Live signals for gold: the three strategies, at the settings fixed on 7 Nov 2026, run on live closed bars.

You chose this on 10 Nov 2026 knowing the research rule (no strategy on prices after the held-back cutoff outside the one Lab
test). To keep the Lab test honest: settings are never changed at scan time, and live signals and the paper trades taken
from them are never used to choose settings. They are only for you to act on, by hand.

A signal never trades. It shows on the Signals page with its why card; "Make ticket" turns it into an ordinary paper ticket
that still needs the risk check and your confirmation.

Timing follows the backtest where it can: only closed bars, signal bars inside the entry window (08:00 London to 11:00 New
York), at most `max_trades_per_day` signals per strategy a day. The backtest entered within 5 minutes of the signal bar's
close; `GC=F` arrives about 10 minutes late, so a futures signal is already older than that when it is seen. Each signal says
how old it was when seen, and gives you 5 minutes from then to decide.
"""

from __future__ import annotations

import datetime as dt
import logging
import threading
import time

import numpy as np

from app.db import db, eq
from app.domain.signal import Evidence, grade_confidence
from app.global_markets import research, signals
from app.global_markets.backtest import BacktestConfig
from app.global_markets.clock import IST, TradingWindow, day_window, market_status, trading_day
from app.global_markets.data import feed
from app.global_markets.data.bars import TF_SECONDS, Ohlcv
from app.global_markets.instruments import resolve
from app.global_markets.risk import Limits, max_lots
from app.global_markets.strategies.base import Frame
from app.global_markets.strategies.library import STRATEGIES, make

log = logging.getLogger("global.scanner")
CFG = BacktestConfig()
DECIDE_SECONDS = CFG.max_entry_delay        # how long you have after a signal is seen
LOOKBACK_BARS = 3                           # closed bars checked each pass, in case a pass was missed
SYMBOLS = ("XAUUSD",)
listeners: list = []                        # called with each new signal (Telegram); a failing listener never stops a scan


def frame_from(symbol: str, tf: str, bars: list) -> Frame:
    done = [b for b in bars if b.complete]
    arr = lambda k: np.array([getattr(b, k) for b in done], dtype=float)  # noqa: E731
    return Frame(symbol, tf, Ohlcv(np.array([b.t for b in done], dtype=np.int64), arr("o"), arr("h"), arr("l"), arr("c"),
                                   arr("v")))


def evidence_for(strategy_id: str) -> tuple[list[Evidence], dict | None]:
    """The latest research-days report (never the held-back days): the confidence rule's input."""
    r = research.latest().get(strategy_id)
    if not r:
        return [], None
    s = r.get("summary") or {}
    ev = [Evidence(source="backtest", trades=int(s.get("trades") or 0), expectancy_r=s.get("expectancy_r"),
                   profit_factor=s.get("profit_factor"), win_rate=s.get("win_rate"))]
    return ev, r


def _confidence_text(grade: str, ev: list[Evidence], report: dict | None) -> str:
    if not ev:
        return "No backtest yet: no track record."
    e = ev[0]
    verdict = ((report or {}).get("verdict") or {}).get("text") or ""
    exp = "–" if e.expectancy_r is None else f"{e.expectancy_r:+.2f}R"
    pf = "" if e.profit_factor is None else f", profit factor {e.profit_factor:.2f}"
    return (f"Fixed rule on the research-days backtest: {e.trades} trades, {exp} a trade after costs{pf}. {verdict}").strip()


def _signals_today(d, strategy_id: str, symbol: str, day: dt.date) -> int:
    rows = d.select("global_signals", {"strategy_id": eq(strategy_id), "symbol": eq(symbol)}, order="signal_ts.desc", limit=10)
    return sum(1 for r in rows if trading_day(dt.datetime.fromisoformat(r["signal_ts"])) == day)


def scan(now: dt.datetime | None = None, symbol: str = "XAUUSD", bars_by_tf: dict | None = None) -> list[dict]:
    """One pass: new signals from bars that closed inside the entry window. Returns the rows it stored."""
    now = now or dt.datetime.now(dt.timezone.utc)
    m = market_status(now)
    if not m.is_open:
        return []
    w0 = day_window(m.trading_day, TradingWindow())
    if w0 is None:
        return []
    inst = resolve(symbol)
    source = feed.default_source()
    d = db()
    stored: list[dict] = []
    frames: dict[str, Frame] = {}
    approved = {(a["strategy"], a["version"]): a for a in _approved()}
    runs = [(sid, cls, {}, "1") for sid, cls in STRATEGIES.items() if cls.auto_scan]     # research-only ones never scan live
    runs += [(a["strategy"], STRATEGIES[a["strategy"]], a["params"], a["version"]) for a in approved.values() if a["params"]]
    for sid, cls, params, version in runs:
        strategy = make(sid, params)                            # fixed settings, or a Lab-approved version: never tuned here
        w = day_window(m.trading_day, cls.window or TradingWindow())       # a strategy may have its own hours
        if w is None or now < w.entry_start:
            continue
        tf = strategy.timeframe
        if tf not in frames:
            raw = (bars_by_tf or {}).get(tf)
            frames[tf] = frame_from(symbol, tf, raw if raw is not None else feed.series(symbol, tf, source).bars)
        f = frames[tf]
        if not len(f):
            continue
        secs = TF_SECONDS[tf]
        for i in range(max(0, len(f) - LOOKBACK_BARS), len(f)):
            close_t = int(f.t[i]) + secs
            closed = dt.datetime.fromtimestamp(close_t, dt.timezone.utc)
            if not (w.entry_start <= closed <= w.entry_end) or str(f.day[i]) != m.trading_day.isoformat():
                continue
            cand = strategy.check(f, i)
            if cand is None:
                continue
            this_version = version if params else cls.version
            same_bar = d.select("global_signals", {"strategy_id": eq(sid), "symbol": eq(symbol), "signal_ts": eq(closed.isoformat())})
            if any((x.get("strategy_version") or cls.version) == this_version for x in same_bar):
                continue                                        # already stored (one signal per version and bar)
            if _signals_today(d, sid, symbol, m.trading_day) >= CFG.max_trades_per_day:
                continue
            ref = float(f.c[i])
            risk = abs(ref - cand.stop)
            target = round(ref + cand.target_r * risk if cand.side == "buy" else ref - cand.target_r * risk, 2)
            ev, report = evidence_for(sid)
            lab = approved.get((sid, version))
            if lab is not None:
                ev, report = [lab["evidence"]], {"verdict": {"text": "Passed its one held-back Lab test; graded on the held-back days."},
                                                 "summary": {}}
            grade = grade_confidence(ev).value
            lots = max_lots(inst, ref, cand.stop, Limits())
            age = max(0, int(now.timestamp()) - close_t)
            warnings = []
            if age > CFG.max_entry_delay:
                warnings.append(f"seen {age // 60} minutes after the signal bar closed: the backtest entered within "
                                f"{CFG.max_entry_delay // 60} minutes, so taking it now is a later entry than was tested")
            if source == "futures":
                warnings.append("found on COMEX futures (GC=F), not spot: levels differ from XAUUSD")
            card = signals.card(symbol=symbol, side=cand.side, lots=lots, units=inst.units(lots) if lots else 0.0, limit=ref,
                                stop=cand.stop, target=target, why=cand.rule, max_loss=None, source=source,
                                bars=feed.series(symbol, "1m", source).bars if bars_by_tf is None else bars_by_tf.get("1m", []),
                                history=feed.series(symbol, "5m", source).bars if bars_by_tf is None else bars_by_tf.get("5m"),
                                now=now, flat_by=w.flat_by, headlines=None, warnings=warnings, strategy=cls.name,
                                confidence={"grade": grade, "why": _confidence_text(grade, ev, report)})
            row = {"symbol": symbol, "strategy_id": sid, "strategy_version": this_version, "side": cand.side, "timeframe": tf,
                   "signal_ts": closed.isoformat(), "price_source": source, "ref_price": ref, "stop": cand.stop,
                   "target_r": cand.target_r, "state": "new",
                   "expires_at": dt.datetime.fromtimestamp(int(now.timestamp()) + DECIDE_SECONDS, dt.timezone.utc).isoformat(),
                   "explanation": {"rule": cand.rule, "conditions": [c.model_dump() for c in cand.conditions],
                                   "invalidation": cand.invalidation, "stop_reason": cand.stop_reason,
                                   "target_reason": f"{cand.target_r:g}R from the entry", "features": cand.features,
                                   "evidence": [e.model_dump() for e in ev], "confidence": grade,
                                   "verdict": ((report or {}).get("verdict") or {}).get("text"),
                                   "age_when_seen_seconds": age, "card": card}}
            stored.append(d.insert("global_signals", row)[0])
            log.info("signal %s %s %s at %s", sid, cand.side, symbol, closed.isoformat())
            for fn in listeners:
                try:
                    fn(stored[-1])
                except Exception as e:  # noqa: BLE001 - a broken message must not lose the signal
                    log.warning("signal listener failed: %s", e)
    return stored


def _approved() -> list[dict]:
    from app.global_markets import lab
    return lab.approved()


def expire(now: dt.datetime | None = None) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    d = db()
    old = d.select("global_signals", {"state": eq("new"), "expires_at": f"lt.{now.isoformat()}"})
    for r in old:
        d.update("global_signals", {"id": eq(r["id"])}, {"state": "expired"})
    return len(old)


AGREE_MINUTES = 30
CONFIDENCE_ORDER = {"high": 3, "medium": 2, "low": 1, "no track record": 0}


def with_agreement(rows: list[dict], minutes: int = AGREE_MINUTES) -> list[dict]:
    """Like NSE's ranking: each signal gets the other strategies that fired within `minutes` of it on the same side (agreement)
    or the opposite side (conflict), and the list is ordered open first, then by confidence, agreement, and newest."""
    def at(r):
        return dt.datetime.fromisoformat(r["signal_ts"])
    out = []
    for r in rows:
        near = [o for o in rows if o["id"] != r["id"] and o["strategy_id"] != r["strategy_id"]
                and abs((at(o) - at(r)).total_seconds()) <= minutes * 60]
        agree = sorted({o["strategy_id"] for o in near if o["side"] == r["side"]})
        conflict = sorted({o["strategy_id"] for o in near if o["side"] != r["side"]})
        out.append({**r, "agree_with": agree, "conflicts_with": conflict})
    grade = lambda r: CONFIDENCE_ORDER.get(((r.get("explanation") or {}).get("confidence")) or "", 0)  # noqa: E731
    return sorted(out, key=lambda r: (r.get("state") == "new", grade(r), len(r["agree_with"]) - len(r["conflicts_with"]),
                                      r["signal_ts"]), reverse=True)


def recent(symbol: str = "XAUUSD", limit: int = 30) -> list[dict]:
    return db().select("global_signals", {"symbol": eq(symbol)}, order="signal_ts.desc", limit=limit)


def get(signal_id: str) -> dict | None:
    rows = db().select("global_signals", {"id": eq(signal_id)})
    return rows[0] if rows else None


# ---------------------------------------------------------------- background loop

scan_state: dict = {}


class ScanLoop:
    """Checks for a newly closed 5-minute bar about every 30 s, only inside the entry window. Feed caching keeps it to roughly
    one price call per bar."""

    def __init__(self, every: float = 30.0):
        self.every, self._stop = every, threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, daemon=True, name="global-scan-loop")
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        last_error = None
        while not self._stop.is_set():
            try:
                expired = expire()
                found = []
                for symbol in SYMBOLS:
                    found += scan(symbol=symbol)
                scan_state.clear()
                scan_state.update(at=time.time(), found=len(found), expired=expired)
                last_error = None
            except Exception as e:  # noqa: BLE001 - keep scanning; say why on the page
                msg = str(e)[:300]
                if msg != last_error:
                    log.warning("global scan failed: %s", msg)
                last_error = msg
                scan_state.update(at=time.time(), error=msg)
            self._stop.wait(self.every)


def crosscheck(signal_rows: list[dict], idea_rows: list[dict], minutes: int = AGREE_MINUTES) -> None:
    """Rule signals against the agent's trade ideas within `minutes` of each other (added 2 Dec 2026), written onto both lists in
    place: a signal gets `agent_agrees` / `agent_conflicts`, an idea gets `rules_agree` / `rules_conflict`. Shown so a clash is
    visible at a glance; it is not a filter and grades nothing (neither side has made money after costs on its own)."""
    from app.global_markets.strategies.library import STRATEGIES

    def at(iso: str) -> dt.datetime:
        return dt.datetime.fromisoformat(iso)

    def ist(iso: str) -> str:
        return at(iso).astimezone(IST).strftime("%H:%M")

    trades = [i for i in idea_rows if i.get("kind") == "trade" and i.get("side") in ("buy", "sell") and i.get("created_at")]
    for s in signal_rows:
        s.setdefault("agent_agrees", [])
        s.setdefault("agent_conflicts", [])
    for i in trades:
        i.setdefault("rules_agree", [])
        i.setdefault("rules_conflict", [])
    for s in signal_rows:
        if not s.get("signal_ts"):
            continue
        for i in trades:
            if abs((at(i["created_at"]) - at(s["signal_ts"])).total_seconds()) > minutes * 60:
                continue
            same = i["side"] == s["side"]
            cls = STRATEGIES.get(s["strategy_id"])
            s["agent_agrees" if same else "agent_conflicts"].append(
                f"agent {i['side']} ({i.get('setup') or 'idea'}{', turned down' if i.get('state') == 'vetoed' else ''}) at {ist(i['created_at'])} IST")
            i["rules_agree" if same else "rules_conflict"].append(
                f"{cls.name if cls else s['strategy_id']} {s['side']} at {ist(s['signal_ts'])} IST")
