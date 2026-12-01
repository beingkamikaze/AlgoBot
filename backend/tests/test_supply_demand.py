import datetime as dt

import pytest

from app.backtest.engine import BacktestConfig
from app.core.calendar import IST
from app.core.instruments import resolve
from app.fno_research.calendar import CUTOFF, HeldBackError
from app.market.models import Bar
from app.nse_research import supply_demand as sd

CFG = BacktestConfig(slippage_bps=0, risk_per_trade=1000, capital_per_trade=1e9, flat_by_minute=sd.FLAT_BY_MINUTE)
INST = resolve("RELIANCE")


def ts(day: str, hhmm: str) -> int:
    return int(dt.datetime.fromisoformat(f"{day} {hhmm}").replace(tzinfo=IST).timestamp())


def fifteen(o, h, lo, c):
    """One 15-minute bar as three 5-minute bars that aggregate back to it."""
    return [(o, h, lo, c), (c, c, c, c), (c, c, c, c)]


def exciting_filler(n, base):
    """Alternating up / down bars with big bodies: never a base, so never a zone."""
    out = []
    for k in range(n):
        out += fifteen(base, base + 1, base, base + 0.8) if k % 2 == 0 else fifteen(base + 0.8, base + 1, base, base)
    return out


def to_bars(day, rows):
    t0 = ts(day, "09:15")
    return [Bar(t=t0 + 300 * k, o=o, h=h, l=lo, c=c, v=1000, complete=True) for k, (o, h, lo, c) in enumerate(rows)]


DAY1, DAY2 = "2024-01-01", "2024-01-02"


def day2(second_return=False):
    rows = (fifteen(100, 101, 100, 100.8)            # 09:15 exciting
            + fifteen(100.8, 101, 100.6, 100.8)      # 09:30 boring: the base, 100.6-101
            + fifteen(100.8, 103, 100.8, 102.9)      # 09:45 departure up: a demand zone from 10:00
            + fifteen(102.9, 103, 102.2, 102.3)      # 10:00 drifting back
            + fifteen(102.3, 102.4, 100.9, 101.2)    # 10:15 first return into the zone, closes back above it
            + fifteen(101.2, 103.5, 101.2, 103.4))   # 10:30 rally
    if second_return:
        rows += fifteen(103.4, 103.5, 100.9, 101.1) + fifteen(101.1, 103.5, 101.1, 103.4)
    rows += exciting_filler(25 - len(rows) // 3, 103.4)
    return rows


def bars(second_return=False):
    return sd.Bars.from_bars(to_bars(DAY1, exciting_filler(25, 100)) + to_bars(DAY2, day2(second_return)))


def run(setting, second_return=False):
    b = bars(second_return)
    zones = sd.find_zones(sd.to_15m(b), setting["departure_atr"])
    return zones, sd.simulate(b, zones, setting, INST, CFG)


TOUCH_2R = {"departure_atr": 1.5, "entry": "touch", "target": "2R"}


class TestZones:
    def test_base_and_departure_make_one_demand_zone(self):
        zones = sd.find_zones(sd.to_15m(bars()), 1.5)
        assert len(zones) == 1
        z = zones[0]
        assert z.side == "demand" and z.proximal == 101 and z.distal == 100.6 and z.base_bars == 1
        assert z.ready_t == ts(DAY2, "10:00")              # the departure bar's close, not its open
        assert z.stop == pytest.approx(100.6 - 0.1 * z.atr)

    def test_departure_must_be_strong_enough(self):
        assert sd.find_zones(sd.to_15m(bars()), 3.0) == []

    def test_more_than_three_boring_bars_is_not_a_base(self):
        rows = (fifteen(100, 101, 100, 100.8) + fifteen(100.8, 101, 100.6, 100.8) * 4
                + fifteen(100.8, 103, 100.8, 102.9) + exciting_filler(19, 103))
        b = sd.Bars.from_bars(to_bars(DAY1, exciting_filler(25, 100)) + to_bars(DAY2, rows))
        assert sd.find_zones(sd.to_15m(b), 1.0) == []

    def test_to_15m_aligns_to_the_session(self):
        b15 = sd.to_15m(bars())
        i = b15.session.index(DAY2)
        assert b15.t[i + 2] == ts(DAY2, "09:45") and (b15.o[i + 2], b15.h[i + 2], b15.c[i + 2]) == (100.8, 103, 102.9)


class TestTrading:
    def test_touch_fills_at_the_zone_and_hits_2r(self):
        zones, trades = run(TOUCH_2R)
        assert len(trades) == 1
        t = trades[0]
        assert t["side"] == "buy" and t["entry"] == 101 and t["entry_t"] == ts(DAY2, "10:15")
        assert t["exit_reason"] == "target" and t["target"] == pytest.approx(101 + 2 * (101 - zones[0].stop), abs=0.01)
        assert t["r"] < 2 and t["gross_r"] == pytest.approx(2, abs=0.05)     # charges come off

    def test_no_return_before_the_zone_exists(self):
        # the departure bar's own 5-minute bars dip to 100.8, inside the zone, before it exists: not a trade
        _, trades = run(TOUCH_2R)
        assert all(t["entry_t"] >= ts(DAY2, "10:00") for t in trades)

    def test_only_the_first_return_is_traded(self):
        _, trades = run(TOUCH_2R, second_return=True)
        assert len(trades) == 1

    def test_rejection_enters_at_the_next_open(self):
        _, trades = run({"departure_atr": 1.5, "entry": "rejection", "target": "2R"})
        assert len(trades) == 1
        t = trades[0]
        assert t["entry_t"] == ts(DAY2, "10:20") and t["entry"] == 101.2 and t["exit_reason"] == "target"

    def test_opposite_target_needs_an_opposing_zone(self):
        _, trades = run({"departure_atr": 1.5, "entry": "touch", "target": "opposite"})
        assert trades == []

    def test_grid_is_fixed_at_eight_settings(self):
        assert len(sd.GRID) == 8 and len({tuple(sorted(g.items())) for g in sd.GRID}) == 8


class TestHeldBack:
    def held_back_rows(self):
        before = (CUTOFF - dt.timedelta(days=1)).isoformat()
        return to_bars(before, exciting_filler(25, 100)) + to_bars(CUTOFF.isoformat(), exciting_filler(25, 100))

    def test_research_bars_never_return_a_held_back_bar(self, monkeypatch):
        rows = self.held_back_rows()
        monkeypatch.setattr(sd.store, "read", lambda symbol, tf: rows)
        got = sd.research_bars("RELIANCE")
        assert got and len(got) < len(rows)
        assert max(dt.datetime.fromtimestamp(b.t, IST).date() for b in got) < CUTOFF

    def test_simulation_refuses_held_back_bars(self):
        with pytest.raises(HeldBackError):
            sd.Bars.from_bars(self.held_back_rows())
        b = bars()
        b.session[-1] = CUTOFF.isoformat()
        with pytest.raises(HeldBackError):
            sd.simulate(b, [], TOUCH_2R, INST, CFG)

    def test_report_refuses_a_held_back_trade(self):
        with pytest.raises(HeldBackError):
            sd.report({0: [{"session": CUTOFF.isoformat(), "r": 1.0, "gross_r": 1.0, "exit_t": 0, "segment": "stock",
                            "side": "buy", "exit_reason": "target"}]})

    def test_run_symbol_reads_only_research_days(self, monkeypatch):
        rows = to_bars(DAY1, exciting_filler(25, 100)) * 1
        rows = [Bar(t=b.t - 86400 * k, o=b.o, h=b.h, l=b.l, c=b.c, v=b.v, complete=True)
                for k in range(30, 0, -1) for b in rows] + self.held_back_rows()
        monkeypatch.setattr(sd.store, "read", lambda symbol, tf: sorted(rows, key=lambda b: b.t))
        out = sd.run_symbol("RELIANCE")
        assert all(t["session"] < CUTOFF.isoformat() for tr in out.values() for t in tr)
