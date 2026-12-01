"""The facts a post-mortem is written from name an option's underlying correctly: a stock option is not "the index"."""
from app.journal.postmortem import facts_for


def _option_trade(underlying: str) -> dict:
    return {
        "symbol": f"{underlying} 29DEC LONG CALL", "side": "buy", "qty": 1,
        "entry_ts": "2026-12-01T12:22:00+05:30", "exit_ts": "2026-12-01T13:05:00+05:30",
        "entry": 39.7, "exit": 39.9, "exit_reason": "manual", "gross_pnl": 125.0, "costs": 106.27, "net_pnl": 18.73,
        "r_multiple": 0.002, "mae": -250.0, "mfe": 125.0, "rules_followed": True,
        "entry_context": {"kind": "option", "underlying": underlying, "data_symbol": underlying, "template": "long_call",
                          "expiry": "2026-12-29", "net_premium": 39.7, "spot_at_entry": 1381.8, "spot_at_exit": 1381.7,
                          "legs": [{"side": "buy", "lots": 1, "strike": 1380.0, "kind": "CE", "price": 39.7}]},
    }


def test_a_stock_option_names_the_stock_not_the_index():
    f = facts_for(_option_trade("DRREDDY"), None)
    assert f["underlying"] == "DRREDDY (a stock, not an index)"
    assert f["underlying_price_at_entry"] == 1381.8 and f["underlying_price_at_exit"] == 1381.7
    assert not any("index" in k for k in f)
    assert "index does not move" not in f["note_on_spreads"]


def test_an_index_option_says_index():
    assert facts_for(_option_trade("NIFTY"), None)["underlying"] == "NIFTY (an index)"
