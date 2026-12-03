"""3 Dec 2026: entering an agent idea late, on the agent's own stop and target. Every dollar of a late entry comes off the
reward and adds to the risk; the ticket is capped where the target still pays 1.5 times the risk."""

import pytest

from app.global_markets import paper
from app.global_markets.agent import brain

from .test_global_paper import _flat, at, world  # noqa: F401 - world is a fixture

IDEA = {"kind": "trade", "symbol": "XAUUSD", "side": "buy", "ref_price": 3664.52, "stop": 3658.60, "target": 3676.80}


def test_the_most_you_can_pay_keeps_the_agent_s_own_floor():
    assert paper.IDEA_MIN_REWARD_RISK == brain.MIN_REWARD_RISK
    e = paper.max_entry("buy", 3658.60, 3676.80)
    assert round((3676.80 - e) / (e - 3658.60), 6) == 1.5
    s = paper.max_entry("sell", 3676.80, 3658.60)
    assert round((s - 3658.60) / (3676.80 - s), 6) == 1.5


def test_the_screenshot_idea_still_pays_at_the_price_seen_and_not_two_dollars_later():
    seen = paper.idea_now(IDEA, {"max_loss_per_trade": 20}, 3664.52, 10)
    assert seen["max_entry"] == 3665.88 and seen["worth_it"] and seen["entry"] == 3664.82
    assert seen["reward_risk_seen"] == 1.93 and seen["limit"] <= 3665.88 and seen["lots"] > 0   # at the ask, not the mid
    late = paper.idea_now(IDEA, {"max_loss_per_trade": 20}, 3667.00, 10)
    assert not late["worth_it"] and late["reward_risk"] == round((3676.80 - 3667.30) / (3667.30 - 3658.60), 2)
    assert "limit" not in late                                            # nothing to take


def test_a_sell_idea_is_read_from_the_bid():
    sell = {**IDEA, "side": "sell", "ref_price": 3670.0, "stop": 3676.0, "target": 3655.0}
    n = paper.idea_now(sell, None, 3669.0)
    assert n["entry"] == 3668.7 and n["worth_it"] and n["limit"] >= n["max_entry"]
    assert not paper.idea_now(sell, None, 3661.0)["worth_it"]


def test_an_idea_ticket_is_capped_and_refused_once_price_runs_past_it(world):
    fdb, mkt = world
    _flat(mkt, at(13, 50), 10, 4000.0)                                  # ask 4000.30; limit 4000.60 without a cap
    o = paper.propose("u1", symbol="XAUUSD", side="buy", stop=3990, target=4020, cap=4000.45)
    assert o["params"]["limit"] == 4000.45
    paper.cancel("u1", o["id"])
    assert paper.propose("u1", symbol="XAUUSD", side="buy", stop=3990, target=4020, cap=4002.0)["params"]["limit"] == 4000.6
    with pytest.raises(paper.PaperError, match="run past the most this idea is worth"):
        paper.propose("u1", symbol="XAUUSD", side="buy", stop=3990, target=4021, cap=4000.2)


def _b(t, o, h, lo, c):
    from app.market.models import Bar
    return Bar(int(t.timestamp()), o, h, lo, c, 0, True)


def test_an_idea_that_already_failed_or_sits_on_its_stop_is_not_worth_taking():
    """3 Dec 2026: the 15:56 buy (stop 3713.60) was stopped at 15:58, yet a minute later the line said "worth it": reward
    8.55 times a $3.65 risk at a 3,717.25 limit."""
    import datetime as dt
    assert paper.IDEA_MIN_STOP_TYPICAL == brain.STOP_ATR[0]
    made = dt.datetime(2026, 12, 3, 10, 26, 55, tzinfo=dt.timezone.utc)
    idea = {"kind": "trade", "symbol": "XAUUSD", "side": "buy", "ref_price": 3722.79, "stop": 3713.60, "target": 3738.90,
            "created_at": made.isoformat(), "wrong_if_level": 3714.34}
    m = lambda h, mi: dt.datetime(2026, 12, 3, h, mi, tzinfo=dt.timezone.utc)          # noqa: E731
    bars = [_b(m(10, 27), 3720.0, 3720.0, 3714.52, 3715.23), _b(m(10, 28), 3716.73, 3716.73, 3713.61, 3713.93),
            _b(m(10, 29), 3714.74, 3716.09, 3714.74, 3715.95)]
    n = paper.idea_now(idea, None, 3715.95, 10, bars=bars, typical=8.25)
    assert not n["worth_it"] and "stop was reached at 15:58" in n["failed"] and "limit" not in n
    before = paper.idea_now(idea, None, 3715.95, 10, bars=bars[:1], typical=8.25)    # not stopped yet, but $2.65 from it
    assert before["failed"] is None and before["too_close"] and not before["worth_it"] and before["min_stop_distance"] == 6.6
    fine = paper.idea_now(idea, None, 3722.0, 10, bars=bars[:1], typical=8.25)
    assert fine["worth_it"] and not fine["too_close"]
    m5 = [_b(m(10, 25), 3720.0, 3721.0, 3713.9, 3714.0)]                          # a 5m close below 3714.34, after the idea
    assert "wrong-if price 3,714.34" in paper.idea_failed(idea, [], m5)
