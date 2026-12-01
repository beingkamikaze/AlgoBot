"""An option position's P&L split into the index move, the IV change, the spread and time, from the IV and
greeks saved at entry."""

from types import SimpleNamespace as NS

import pytest

from app.monitor.service import pnl_parts


def chain(spot, bid, ask, iv):
    q = NS(bid=bid, ask=ask, mid=(bid + ask) / 2, ltp=bid, iv=iv)
    return NS(spot=spot, quote=lambda strike, kind: q)


CTX = {"lot_size": 30, "spot_at_entry": 63904.75, "spread_cost_entry": 60.9,
       "legs": [{"kind": "CE", "strike": 63900, "side": "buy", "lots": 1, "price": 1326.75, "mid": 1324.72,
                 "iv_entry": 17.25, "delta_entry": 0.534, "vega_entry": 72.0, "theta_entry": -20.72}]}


def test_split_adds_up_and_names_each_part():
    p = pnl_parts(CTX, chain(63929.15, 1309.30, 1313.30, 16.91), -523.5)
    assert p["index_move"] == pytest.approx(30 * 0.534 * 24.4, abs=0.01)
    assert p["iv_change"] == pytest.approx(30 * 72.0 * (16.91 - 17.25), abs=0.01)
    assert p["spread"] == pytest.approx(-(60.9 + 2.0 * 30), abs=0.01)
    assert p["index_move"] + p["iv_change"] + p["spread"] + p["time_and_other"] == pytest.approx(-523.5, abs=0.05)


def test_no_split_for_trades_filled_before_iv_was_saved():
    old = {**CTX, "legs": [{k: v for k, v in CTX["legs"][0].items() if k not in ("iv_entry", "delta_entry", "vega_entry")}]}
    assert pnl_parts(old, chain(63929.15, 1309.30, 1313.30, 16.91), -523.5) is None
