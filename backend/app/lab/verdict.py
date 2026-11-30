"""The Lab's verdict, as plain maths on trades (each a dict with `session` and `r`): no market code and no NSE imports, so the
gold Lab (app.global_markets.lab) can use the exact same rules as the NSE, swing and F&O Labs."""

from __future__ import annotations

import random

MIN_OOS_TRADES = 30
MIN_IMPROVEMENT_R = 0.05
BASE_ALPHA = 0.10                 # the chance of a fluke we accept for ONE test; divided by the month's tests


def _split(trades: list[dict], cut: str) -> tuple[list[float], list[float]]:
    ins = [float(t["r"]) for t in trades if t["session"] < cut]
    oos = [float(t["r"]) for t in trades if t["session"] >= cut]
    return ins, oos


def _mean(x: list[float]) -> float | None:
    return round(float(sum(x) / len(x)), 4) if x else None


def bootstrap_p(candidate: list[float], baseline: list[float], runs: int = 2000, seed: int = 11) -> float:
    """Share of resamples in which the candidate's average R beats the baseline's."""
    if not candidate or not baseline:
        return 0.0
    rng = random.Random(seed)
    wins = 0
    for _ in range(runs):
        c = sum(rng.choice(candidate) for _ in candidate) / len(candidate)
        b = sum(rng.choice(baseline) for _ in baseline) / len(baseline)
        wins += c > b
    return wins / runs


def evaluate(baseline: list[dict], candidate: list[dict], prior_tests: int, cut: str | None = None,
             min_improvement: float = MIN_IMPROVEMENT_R, unit: str = "R") -> dict:
    """The verdict, from trades only (each needs `session` and `r`). Fixed before looking at any result.
    Swing tests (app.swing.lab) pass their fixed cutoff date, and score trades in % per trade (unit "%")."""
    sessions = sorted({t["session"] for t in baseline + candidate})
    if len(sessions) < 10:
        return {"passed": False, "reasons": ["fewer than 10 sessions of data"], "checks": {}}
    cut = cut or sessions[int(len(sessions) * 0.7)]
    b_in, b_oos = _split(baseline, cut)
    c_in, c_oos = _split(candidate, cut)
    tests = prior_tests + 1
    needed = 1 - BASE_ALPHA / tests
    p = bootstrap_p(c_oos, b_oos)
    m = {"held_back_from": cut, "baseline": {"in_sample": _mean(b_in), "held_back": _mean(b_oos), "held_back_trades": len(b_oos)},
         "candidate": {"in_sample": _mean(c_in), "held_back": _mean(c_oos), "held_back_trades": len(c_oos)},
         "bootstrap_share_better": round(p, 3), "bootstrap_needed": round(needed, 3), "tests_this_month": tests}
    checks = {      # plain bools: the result is stored as JSON
        "enough_held_back_trades": bool(len(c_oos) >= MIN_OOS_TRADES),
        "positive_after_costs": bool((m["candidate"]["held_back"] or -1) > 0),
        "improves_by_enough": bool((m["candidate"]["held_back"] or -1) - (m["baseline"]["held_back"] or 0) >= min_improvement),
        "not_luck": bool(p >= needed),
    }
    reasons = []
    if not checks["enough_held_back_trades"]:
        reasons.append(f"only {len(c_oos)} held-back trades (need {MIN_OOS_TRADES})")
    if not checks["positive_after_costs"]:
        reasons.append(f"the change still loses after costs on the held-back days ({m['candidate']['held_back']}{unit})")
    if not checks["improves_by_enough"]:
        reasons.append(f"improvement under {min_improvement}{unit} on the held-back days")
    if not checks["not_luck"]:
        reasons.append(f"could be luck: better in {p:.0%} of resamples, {needed:.0%} needed after {tests} test(s) this month")
    warnings = []
    if (m["candidate"]["in_sample"] or 0) < (m["baseline"]["in_sample"] or 0):
        warnings.append("on the first 70% of days the change was worse: the gain may not last")
    return {**m, "checks": checks, "passed": all(checks.values()), "reasons": reasons, "warnings": warnings}


