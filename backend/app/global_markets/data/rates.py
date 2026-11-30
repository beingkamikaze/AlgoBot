"""The overnight cost of holding gold (the broker's "swap"), from US interest rates.

Holding gold long is like borrowing dollars to buy it: a broker charges the dollar rate plus its markup each night. A short
receives the dollar rate minus the markup. Gold's own lease rate is close to zero and is left out. To be cautious:
  - the markup is 2.5 % a year on each side (retail brokers charge roughly 1.5 to 3 %);
  - a short never earns a credit, even when the dollar rate is above the markup (some brokers pay one; we assume none);
  - every calendar night counts, weekends included (brokers charge the weekend on one night, usually Wednesday: the total is
    the same).
The dollar rate is the effective Federal Funds rate (FRED series DFF, daily, public, no key), saved in backend/data/global/daily/.
A broker's real swap table replaces this when one is chosen (plan phase X8).

Download by hand: python -m app.global_markets.data.rates
"""

from __future__ import annotations

import csv
from pathlib import Path

import httpx
import numpy as np

from app.global_markets.data.daily import ROOT

FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFF"
MARKUP = 0.025              # a year, each side
DAYS_A_YEAR = 360           # money-market convention for the dollar


def path(root: Path | None = None) -> Path:
    return (root or ROOT) / "DFF.csv"


def download(root: Path | None = None) -> int:
    r = httpx.get(FRED, timeout=60, headers={"User-Agent": "tradingbot/0.1"}, follow_redirects=True)
    r.raise_for_status()
    rows = [line.split(",") for line in r.text.strip().splitlines()[1:]]
    good = [(d, v) for d, v in rows if v not in (".", "")]
    p = path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "rate"])
        w.writerows(good)
    return len(good)


class Rates:
    """The dollar rate on any day (the last published one on or before it), as a fraction."""

    def __init__(self, days: np.ndarray, rates: np.ndarray):
        self.days, self.rates = days, rates

    @classmethod
    def read(cls, root: Path | None = None) -> "Rates":
        with path(root).open() as fh:
            rows = list(csv.DictReader(fh))
        return cls(np.array([r["date"] for r in rows], dtype="datetime64[D]"), np.array([float(r["rate"]) / 100 for r in rows]))

    @classmethod
    def flat(cls, rate: float) -> "Rates":
        return cls(np.array(["1990-01-01"], dtype="datetime64[D]"), np.array([rate]))

    def on(self, day) -> float:
        i = int(np.searchsorted(self.days, np.datetime64(day, "D"), side="right")) - 1
        return float(self.rates[max(i, 0)])


def swap_cost(long: bool, notional: float, start, end, rates: Rates, markup: float = MARKUP) -> float:
    """Dollars paid for holding `notional` dollars of gold from `start` to `end` (dates; one charge per calendar night)."""
    d, stop = np.datetime64(start, "D"), np.datetime64(end, "D")
    total = 0.0
    while d < stop:
        r = rates.on(d)
        yearly = (r + markup) if long else max(0.0, markup - r)
        total += notional * yearly / DAYS_A_YEAR
        d += np.timedelta64(1, "D")
    return total


if __name__ == "__main__":
    print(f"saved {download()} days of the Federal Funds rate to {path()}")

