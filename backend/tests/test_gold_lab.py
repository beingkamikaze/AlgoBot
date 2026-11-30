"""The gold Lab: a test is earned on research days, spent once, judged only on held-back days, and approval feeds the scanner."""

from __future__ import annotations

import pytest

from app.domain.signal import Confidence, grade_confidence
from app.global_markets import lab
from app.global_markets.backtest import Trade

from .fakes import FakeDB

REAL_APPROVED = lab.approved            # conftest replaces it with "none" in every test; this test checks the real one

LOSING = {"trades": 768, "expectancy_r": -0.3, "win_rate": 0.24, "profit_factor": 0.64, "net_pnl": -2800}
WINNING = {"trades": 400, "expectancy_r": 0.12, "win_rate": 0.4, "profit_factor": 1.3, "net_pnl": 900}


def trade(session: str, r: float) -> Trade:
    net = r * 20
    return Trade(symbol="XAUUSD", side="buy", session=session, market_session="london", signal_t=0, entry_t=1, exit_t=2,
                 entry=4000, stop=3990, target=4020, exit=4000 + r * 10, exit_reason="target" if r > 0 else "stop", lots=0.01,
                 risk_per_unit=10, gross=net + 0.7, costs=0.7, net=net, r=r, rule="test")


@pytest.fixture
def fdb(monkeypatch):
    d = FakeDB()
    monkeypatch.setattr(lab, "db", lambda: d)
    return d


def test_parameters_must_be_real_and_unchanged_ones_are_dropped():
    assert lab.check_params("ny-open-range", {"atr_n": 14, "stop_atr": 1.5}) == {"stop_atr": 1.5}
    with pytest.raises(lab.GoldLabError, match="no parameter"):
        lab.check_params("ny-open-range", {"magic": 1})
    with pytest.raises(lab.GoldLabError, match="unknown gold strategy"):
        lab.check_params("nope", {})


def test_a_strategy_that_loses_on_research_days_cannot_spend_a_test(fdb, monkeypatch):
    monkeypatch.setattr(lab, "in_sample", lambda sid, params: LOSING)
    p = lab.propose("u1", "asia-breakout", {}, "")
    assert p["evidence"]["eligible"] is False and "-0.3R a trade over 768 trades" in p["evidence"]["why_not"]
    with pytest.raises(lab.GoldLabError, match="earned only by making money"):
        lab.start_test("u1", p["id"])
    assert not fdb.select("proposals")[0].get("test")                          # nothing was spent


def test_the_test_uses_only_held_back_days_and_is_spent_once(fdb, monkeypatch):
    monkeypatch.setattr(lab, "in_sample", lambda sid, params: WINNING)
    research_days = [trade(f"2024-0{m}-1{d}", -1.0) for m in range(1, 9) for d in range(5)]        # awful before the cut
    held_back = [trade(f"2025-0{m}-1{d}", 0.8 if (m + d) % 3 else -1.0) for m in range(3, 10) for d in range(6)]
    monkeypatch.setattr(lab, "_trades", lambda sid, params, columns: research_days + held_back)
    monkeypatch.setattr(lab.store, "read_columns", lambda symbol: {"t": []})
    p = lab.propose("u1", "ny-open-range", {}, "as it is")
    done = lab.start_test("u1", p["id"], wait=True)
    t = done["test"]
    assert t["held_back_from"] == "2025-02-06" and t["candidate"]["held_back_trades"] == len(held_back)
    assert t["baseline_is"] == "not trading (0R a trade)" and t["held_back_summary"]["trades"] == len(held_back)
    assert t["candidate"]["held_back"] > 0 and done["status"] in ("passed", "failed")
    with pytest.raises(lab.GoldLabError, match="spent once"):
        lab.start_test("u1", p["id"])


def test_approval_needs_a_pass_and_feeds_the_scanner_with_held_back_grades(fdb, monkeypatch):
    monkeypatch.setattr(lab, "approved", REAL_APPROVED)
    monkeypatch.setattr(lab, "in_sample", lambda sid, params: WINNING)
    p = lab.propose("u1", "ny-open-range", {"stop_atr": 1.5}, "a tighter stop")
    with pytest.raises(lab.GoldLabError, match="only a proposal that passed"):
        lab.approve("u1", p["id"])
    fdb.update("proposals", {"id": f"eq.{p['id']}"}, {"status": "passed", "test": {"held_back_summary": {
        "trades": 150, "expectancy_r": 0.15, "win_rate": 0.42, "profit_factor": 1.4}}})
    assert lab.approve("u1", p["id"])["status"] == "approved"
    (v,) = lab.approved()
    assert v["strategy"] == "ny-open-range" and v["params"] == {"stop_atr": 1.5} and v["version"].startswith("lab-")
    assert grade_confidence([v["evidence"]]) == Confidence.HIGH                # graded on its held-back record
    with pytest.raises(lab.GoldLabError, match="no such gold proposal"):
        lab.approve("u2", p["id"])


def test_the_lab_page_routes_gold_proposals_here(fdb, monkeypatch):
    from app.lab import loop
    monkeypatch.setattr(loop, "db", lambda: fdb)
    monkeypatch.setattr(lab, "in_sample", lambda sid, params: LOSING)
    p = lab.propose("u1", "failed-break", {}, "")
    with pytest.raises(loop.LabError, match="earned only by making money"):
        loop.start_test("u1", p["id"])


def test_the_gold_lab_loads_no_nse_code():
    import subprocess
    import sys
    code = ("import sys; import app.global_markets.lab; "
            "bad = ['app.core.calendar', 'app.backtest.runner', 'app.lab.loop', 'app.market.yahoo']; "
            "print([m for m in bad if m in sys.modules])")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip() == "[]"
