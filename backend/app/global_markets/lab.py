"""The gold Lab: ONE held-back test of a gold strategy, as it is or changed, recorded as a Lab proposal (kind "gold") so it shows
on the Lab page and counts toward the month's rising bar shared with the NSE, swing and F&O Labs.

Rules, fixed on 1 Dec 2026 before any held-back result was computed:
  - a proposal is a gold strategy with parameters: none (the strategy as it is) or a change to its fixed settings;
  - earned, not free: a test may be spent only if the proposal makes money on the RESEARCH days (before 6 Feb 2025, real bid and
    ask, costs) — the number is recorded when the proposal is made, and a losing one is refused with it;
  - the test, once: the strategy runs on all stored days; only trades on trading days from 6 Feb 2025 (research_window) count;
    the baseline is the same strategy at its fixed settings for a change, or not trading (0R a trade) for a strategy as it is;
  - the verdict is the Lab's own (app.lab.verdict.evaluate): at least 30 held-back trades, a positive average after costs, at least
    +0.05R a trade better than the baseline, and a bootstrap check whose bar rises with every Lab test you run this month;
  - a pass you approve goes to the gold scanner: a change runs as its own version next to the original, and its grade (the fixed
    confidence rule) comes from its held-back record. Nothing changes without your approval, and a test is never run twice.

    .venv/bin/python -m app.global_markets.lab propose --strategy ny-open-range --hypothesis "..."
"""

from __future__ import annotations

import datetime as dt
import threading

from app.db import db, eq
from app.domain.signal import Evidence
from app.global_markets import research
from app.global_markets.backtest import Trade, from_columns, run
from app.global_markets.data import store
from app.global_markets.report import summary
from app.global_markets.research_window import HELD_BACK_FROM
from app.global_markets.strategies.library import STRATEGIES, make
from app.lab import verdict as V

KIND = "gold"
SYMBOL = "XAUUSD"


class GoldLabError(Exception):
    pass


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def check_params(strategy_id: str, params: dict) -> dict:
    if strategy_id not in STRATEGIES:
        raise GoldLabError(f"unknown gold strategy {strategy_id!r}; known: {', '.join(STRATEGIES)}")
    d = STRATEGIES[strategy_id].defaults
    bad = [k for k in params if k not in d]
    if bad:
        raise GoldLabError(f"{strategy_id} has no parameter(s) {', '.join(bad)}; it has: {', '.join(d)}")
    out = {}
    for k, v in params.items():
        if isinstance(d[k], bool) != isinstance(v, bool) or not isinstance(v, (int, float)):
            raise GoldLabError(f"{k} must be {'true or false' if isinstance(d[k], bool) else 'a number'}")
        if v != d[k]:
            out[k] = v
    return out


def _trades(strategy_id: str, params: dict, columns: dict) -> list[Trade]:
    s = make(strategy_id, params)
    f, ex = from_columns(SYMBOL, s.timeframe, columns)
    return run(s, f, ex)


def in_sample(strategy_id: str, params: dict) -> dict:
    """The proposal's result on research days only: what earns it the right to a test."""
    columns = research.research_columns(SYMBOL)
    if columns is None:
        raise GoldLabError("no research days are stored yet")
    s = summary(_trades(strategy_id, params, columns))
    return {k: s.get(k) for k in ("trades", "expectancy_r", "win_rate", "profit_factor", "net_pnl")}


def propose(user_id: str, strategy_id: str, params: dict, hypothesis: str) -> dict:
    params = check_params(strategy_id, params or {})
    ins = in_sample(strategy_id, params)
    eligible = (ins.get("trades") or 0) >= V.MIN_OOS_TRADES and (ins.get("expectancy_r") or -1) > 0
    change = {"kind": KIND, "strategy": strategy_id, "params": params, "origin": "gold-lab"}
    evidence = {"tested": False, "in_sample": ins, "eligible": eligible,
                "why_not": None if eligible else (f"on research days it {'loses' if (ins.get('expectancy_r') or 0) <= 0 else 'has too few trades'}: "
                                                   f"{ins.get('expectancy_r')}R a trade over {ins.get('trades')} trades. A test is earned "
                                                   "only by making money there first.")}
    return db().insert("proposals", {"user_id": user_id, "hypothesis": hypothesis.strip()[:500] or f"{strategy_id} as it is",
                                     "change": change, "evidence": evidence, "status": "new"})[0]


def tests_this_month(user_id: str) -> int:
    """Every Lab test this month (NSE, swing, F&O and gold share one rising bar)."""
    start = _now().date().replace(day=1).isoformat()
    rows = db().select("proposals", {"user_id": eq(user_id), "test": "not.is.null"}, columns="test")
    return sum(1 for r in rows if (r["test"] or {}).get("started_at", "") >= start)


def _get(user_id: str, proposal_id: str) -> dict:
    rows = db().select("proposals", {"id": eq(proposal_id), "user_id": eq(user_id)})
    if not rows or (rows[0].get("change") or {}).get("kind") != KIND:
        raise GoldLabError("no such gold proposal")
    return rows[0]


def verdict(strategy_id: str, params: dict, prior_tests: int, columns: dict | None = None) -> dict:
    """The one-time test. Reads held-back prices: call it only from start_test."""
    columns = columns if columns is not None else store.read_columns(SYMBOL)
    if columns is None:
        raise GoldLabError("no stored prices")
    cut = HELD_BACK_FROM.isoformat()
    cand_t = _trades(strategy_id, params, columns)
    cand = [{"session": t.session, "r": t.r} for t in cand_t]
    if params:
        base = [{"session": t.session, "r": t.r} for t in _trades(strategy_id, {}, columns)]
        baseline_is = f"{strategy_id} at its fixed settings"
    else:
        base = [{"session": t["session"], "r": 0.0} for t in cand]
        baseline_is = "not trading (0R a trade)"
    v = V.evaluate(base, cand, prior_tests, cut=cut)
    held = summary([t for t in cand_t if t.session >= cut])
    return {**v, "unit": "R", "baseline_is": baseline_is,
            "held_back_summary": {k: held.get(k) for k in ("trades", "expectancy_r", "win_rate", "profit_factor", "net_pnl")}}


def start_test(user_id: str, proposal_id: str, wait: bool = False) -> dict:
    p = _get(user_id, proposal_id)
    if p.get("test"):
        raise GoldLabError("this proposal was already tested: a held-back test is spent once")
    ev = p.get("evidence") or {}
    if not ev.get("eligible"):
        raise GoldLabError(ev.get("why_not") or "this proposal has not earned a test")
    ch = p["change"]
    sid, params = ch["strategy"], check_params(ch["strategy"], ch.get("params") or {})
    prior = tests_this_month(user_id)
    test = {"status": "running", "started_at": _now().isoformat(), "universe": SYMBOL}
    db().update("proposals", {"id": eq(proposal_id)}, {"status": "testing", "test": test})

    def go() -> None:
        try:
            v = verdict(sid, params, prior)
            db().update("proposals", {"id": eq(proposal_id)}, {"test": {**test, "status": "done", **v},
                                                                "status": "passed" if v["passed"] else "failed"})
        except Exception as e:  # noqa: BLE001 - the proposal shows what went wrong
            db().update("proposals", {"id": eq(proposal_id)}, {"test": {**test, "status": "failed", "error": str(e)[:300]},
                                                                "status": "failed"})
    if wait:
        go()
        return _get(user_id, proposal_id)
    threading.Thread(target=go, daemon=True, name=f"gold-lab-{proposal_id[:8]}").start()
    return {**p, "status": "testing", "test": test}


def approve(user_id: str, proposal_id: str) -> dict:
    p = _get(user_id, proposal_id)
    if p["status"] != "passed":
        raise GoldLabError("only a proposal that passed its test can be approved")
    return db().update("proposals", {"id": eq(proposal_id)}, {"status": "approved", "decided_at": _now().isoformat()})[0]


def reject(user_id: str, proposal_id: str) -> dict:
    _get(user_id, proposal_id)
    return db().update("proposals", {"id": eq(proposal_id)}, {"status": "rejected", "decided_at": _now().isoformat()})[0]


# ---------------------------------------------------------------- what the scanner uses

def approved() -> list[dict]:
    """Approved gold proposals (any user: the scanner is shared): [{strategy, params, version, evidence}]."""
    try:
        rows = db().select("proposals", {"status": eq("approved")})
    except Exception:  # noqa: BLE001 - no Lab table, no versions
        return []
    out = []
    for r in rows:
        ch = r.get("change") or {}
        if ch.get("kind") != KIND or ch.get("strategy") not in STRATEGIES:
            continue
        h = (r.get("test") or {}).get("held_back_summary") or {}
        ev = Evidence(source="backtest", trades=int(h.get("trades") or 0), expectancy_r=h.get("expectancy_r"),
                      profit_factor=h.get("profit_factor"), win_rate=h.get("win_rate"))
        out.append({"strategy": ch["strategy"], "params": ch.get("params") or {},
                    "version": "1" if not ch.get("params") else f"lab-{r['id'][:6]}", "evidence": ev, "proposal_id": r["id"]})
    return out


def main() -> None:
    import argparse
    import json
    ap = argparse.ArgumentParser(description="gold Lab: propose (records the research-days result; runs no held-back test)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("propose")
    pr.add_argument("--user-id", required=True)
    pr.add_argument("--strategy", required=True)
    pr.add_argument("--params", default="{}")
    pr.add_argument("--hypothesis", default="")
    a = ap.parse_args()
    print(json.dumps(propose(a.user_id, a.strategy, json.loads(a.params), a.hypothesis), indent=1, default=str))


if __name__ == "__main__":
    main()
