"""Gold volatility, CFTC positioning and GLD holdings: parsing, no look-ahead, the filter rules and the agent's facts."""

from __future__ import annotations

import csv
import datetime as dt
import io
import zipfile

import numpy as np

from app.global_markets import positioning_filter as pf
from app.global_markets.agent import snapshot
from app.global_markets.data import fred, positioning as pos

from .test_global_agent import NOW, market


def series(values, start):
    d0 = np.datetime64(start, "D")
    return fred.Series(np.arange(d0, d0 + np.timedelta64(len(values), "D")), np.array(values, dtype=float))


def cot_zip(rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Market_and_Exchange_Names", "As_of_Date_In_Form_YYMMDD", "CFTC_Contract_Market_Code", "Open_Interest_All",
                "M_Money_Positions_Long_All", "M_Money_Positions_Short_All"])
    w.writerows(rows)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("f_year.txt", buf.getvalue())
    return out.getvalue()


def cot(weeks: int, start="2022-01-04", net_from=10.0, step=1.0) -> pos.Cot:
    rep = [dt.date.fromisoformat(start) + dt.timedelta(weeks=i) for i in range(weeks)]
    net = np.array([1000 * (net_from + step * i) for i in range(weeks)])
    return pos.Cot(np.array([pos.usable_from(d) for d in rep], dtype="datetime64[D]"), net / 10_000, net,
                   np.array(rep, dtype="datetime64[D]"))


def test_only_comex_gold_is_read_from_the_cftc_file():
    raw = cot_zip([["GOLD - COMMODITY EXCHANGE INC.", "241119", "088691", "500000", "200000", "50000"],
                   ["SILVER - COMMODITY EXCHANGE INC.", "241119", "084691", "150000", "60000", "20000"]])
    assert pos.parse_cot(raw) == [("2024-11-19", 500000, 200000, 50000)]


def test_a_report_is_used_only_after_it_is_published():
    c = cot(4, start="2024-11-05")                       # Tuesdays: 5, 12, 19, 26 Nov
    assert c.as_of("2024-11-09")["report_day"] == "2024-11-05"          # published Fri 8th, usable from the 9th
    assert c.as_of("2024-11-08") is None


def test_the_filters_follow_their_rules():
    ctx = pf.Context(gvz=series([20.0 + 0.1 * i for i in range(400)], "2023-01-01"), cot=cot(200, net_from=10, step=1.0),
                     gld=series([900.0 - 0.5 * i for i in range(400)], "2023-01-01"))
    day = "2024-01-20"
    assert ctx.ok("volatility rising", "buy", day) is True and ctx.ok("volatility high", "sell", day) is True
    assert ctx.ok("fund flows", "buy", day) is False and ctx.ok("fund flows", "sell", day) is True
    assert ctx.ok("not crowded", "buy", day) is False                    # rising every week: at the top of 3 years
    assert ctx.ok("not crowded", "sell", day) is True


def test_the_agent_sees_volatility_positioning_and_flows():
    data = {"gvz": series([20.0] * 300 + [30.0], "2025-12-27"), "cot": cot(170, start="2023-08-01"),
            "gld": series([1000.0 - i for i in range(40)], "2026-09-25")}
    f = snapshot.build(NOW, market(NOW), source="spot", headlines=[], positioning_data=data)["positioning"]
    assert f["gold_volatility_gvz"]["last"] == 30.0 and f["gold_volatility_gvz"]["percentile_1y"] == 100
    assert f["speculators_managed_money"]["percentile_3y"] >= 80 and f["gld_fund_tonnes"]["change_20_days"] == -20.0
    assert "high for the past year (100th percentile)" in f["reading"] and "crowded" in f["reading"]
    assert "GLD lost 20.0 tonnes in 20 days" in f["reading"]
