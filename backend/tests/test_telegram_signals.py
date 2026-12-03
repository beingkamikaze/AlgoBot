"""Live strategy signals reach Telegram with a "Make paper ticket" button; the ticket still needs the risk check and two taps."""

from __future__ import annotations

import datetime as dt

import pytest

from app.global_markets import paper, scanner
from app.telegram import service

from .test_global_agent import NOW, both, fdb  # noqa: F401 - fixtures used by name
from .test_global_scanner import BREAK, REPORT, five_minute
from .test_telegram import ME, linked, tap, tg  # noqa: F401


def signal(fdb, state="new", expires=NOW + dt.timedelta(minutes=5)):  # noqa: F811
    return fdb.insert("global_signals", {
        "symbol": "XAUUSD", "strategy_id": "asia-breakout", "strategy_version": "v1", "side": "buy", "timeframe": "5m",
        "signal_ts": NOW.isoformat(), "price_source": "spot", "ref_price": 4002.9, "stop": 3995.0, "target_r": 2.0,
        "state": state, "expires_at": expires.isoformat(),
        "explanation": {"rule": "First 5-minute close above the Asian high after London opened.",
                        "conditions": [{"name": "Close above the Asian high", "met": True, "detail": "4,002.90 vs 4,001.00"}],
                        "invalidation": "Price returns inside the Asian range", "confidence": "low",
                        "card": {"source": "Asian range breakout", "risks": [],
                                 "confidence": {"grade": "low", "why": "Fixed rule on the research-days backtest: 511 trades, "
                                                                        "-0.27R a trade after costs."}}}})[0]


def test_a_signal_goes_to_your_chat_with_its_why_its_money_and_its_backtest(tg, both):  # noqa: F811
    fdb, _ = both
    linked(tg)
    s = signal(fdb)
    service.on_signal(s)
    service.on_signal({**s, "state": "expired"})                     # only new signals
    assert service.flush() == 1
    chat, text, buttons = tg.sent[-1]
    assert chat == ME and "Signal: BUY XAUUSD</b> · Asian range breakout (5m)" in text
    assert "✓ Close above the Asian high · 4,002.90 vs 4,001.00" in text and "Cancelled if:" in text
    assert "<b>lose $" in text and "<b>make $" in text and "-0.27R a trade after costs" in text
    assert "Graded <b>low</b>" in text and "IST</b> (5 minutes" in text
    assert buttons == [[("Make paper ticket", f"g:{s['id']}"), ("Skip", f"s:{s['id']}")]]


def test_the_estimate_puts_the_target_from_the_ticket_s_own_entry():
    e = paper.signal_estimate({"symbol": "XAUUSD", "side": "buy", "ref_price": 4000.0, "stop": 3990.0, "target_r": 2.0},
                              {"max_loss_per_trade": 20})
    assert e["entry"] == 4001.3 and e["lots"] > 0 and e["loss_at_stop"] <= 20
    assert e["gain_at_target"] > e["loss_at_stop"]                    # 2R target, minus costs on both sides


def test_a_tap_makes_a_ticket_that_still_needs_two_taps(tg, both):  # noqa: F811
    fdb, clock = both
    linked(tg)
    s = signal(fdb)
    tap(f"g:{s['id']}")
    order = fdb.select("global_orders")[0]
    assert order["state"] == "proposed" and order["params"].get("signal_id") == s["id"]
    chat, text, buttons = tg.sent[-1]
    assert "Paper ticket: BUY" in text and buttons[0][0] == ("Confirm paper trade", f"c:{order['id']}")
    assert "Ticket made" in tg.edits[-1][2]


def test_an_expired_signal_makes_no_ticket(tg, both):  # noqa: F811
    fdb, _ = both
    linked(tg)
    s = signal(fdb, state="expired")
    tap(f"g:{s['id']}")
    assert fdb.select("global_orders") == [] and "has expired" in tg.edits[-1][2]
    with pytest.raises(paper.PaperError, match="no such signal"):
        paper.ticket_from_signal("u1", "nope")


def test_the_scanner_tells_its_listeners_and_a_broken_one_loses_nothing(monkeypatch):
    from .fakes import FakeDB
    d = FakeDB()
    monkeypatch.setattr(scanner, "db", lambda: d)
    monkeypatch.setattr(scanner.feed, "default_source", lambda: "spot")
    monkeypatch.setattr(scanner.research, "latest", lambda: {"asia-breakout": REPORT})
    got = []
    monkeypatch.setattr(scanner, "listeners", [lambda s: 1 / 0, got.append])
    rows = scanner.scan(dt.datetime(2026, 11, 3, 8, 11, tzinfo=dt.timezone.utc),
                        bars_by_tf={"5m": five_minute(BREAK + dt.timedelta(minutes=5)), "1m": []})
    assert rows and [g["id"] for g in got] == [r["id"] for r in rows]


def test_confirming_on_telegram_says_filled_when_it_fills_at_once(tg, both, monkeypatch):  # noqa: F811
    fdb, clock = both
    linked(tg)
    s = signal(fdb)
    tap(f"g:{s['id']}")
    order = fdb.select("global_orders")[0]
    monkeypatch.setattr(paper.feed, "quote", lambda sym, src=None: paper.feed.Quote(float(order["params"]["limit"]) - 0.5,
                                                                                     NOW.timestamp(), "test"))
    tap(f"y:{order['id']}")
    assert fdb.select("global_orders")[0]["state"] == "filled"
    assert "Confirmed and filled on paper" in tg.edits[-1][2] and tg.answers[-1][1] == "Filled"
