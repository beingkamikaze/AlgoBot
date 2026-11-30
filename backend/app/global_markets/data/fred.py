"""Daily US macro series that move gold, from FRED (public CSV, no key), saved in backend/data/global/daily/:
  - DFII10: the 10-year real yield (inflation-protected Treasury). Gold pays no interest, so it tends to fall when real yields
    rise and rise when they fall: the best-known single driver;
  - DGS10: the 10-year Treasury yield;
  - DTWEXBGS: the Fed's broad US dollar index (the ICE "DXY" is not free; this one moves with it). Gold is priced in dollars and
    tends to move against the dollar.
FRED dates a value by the day it describes, published after that day's close, so `as_of(day)` uses only values dated BEFORE
`day`: a trade on day D sees D-1's close at the latest. No look-ahead.

Download by hand: python -m app.global_markets.data.fred
"""

from __future__ import annotations

import csv
import time
from pathlib import Path

import httpx
import numpy as np

from app.global_markets.data.daily import ROOT

URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={id}"
SERIES = {"DFII10": "US 10-year real yield (%)", "DGS10": "US 10-year Treasury yield (%)",
          "DTWEXBGS": "US dollar, broad index (Fed)"}


def path(series: str, root: Path | None = None) -> Path:
    return (root or ROOT) / f"{series}.csv"


def download(root: Path | None = None) -> dict[str, int]:
    out = {}
    for sid in SERIES:
        r = httpx.get(URL.format(id=sid), timeout=60, headers={"User-Agent": "tradingbot/0.1"}, follow_redirects=True)
        r.raise_for_status()
        rows = [line.split(",") for line in r.text.strip().splitlines()[1:]]
        good = [(d, v) for d, v in rows if v not in (".", "")]
        p = path(sid, root)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["date", "value"])
            w.writerows(good)
        out[sid] = len(good)
        time.sleep(1)
    return out


class Series:
    def __init__(self, days: np.ndarray, values: np.ndarray):
        self.days, self.values = days, values

    @classmethod
    def read(cls, sid: str, root: Path | None = None) -> "Series | None":
        p = path(sid, root)
        if not p.exists():
            return None
        with p.open() as fh:
            rows = list(csv.DictReader(fh))
        return cls(np.array([r["date"] for r in rows], dtype="datetime64[D]"), np.array([float(r["value"]) for r in rows]))

    def _index(self, day) -> int:
        """The last value dated strictly before `day`."""
        return int(np.searchsorted(self.days, np.datetime64(day, "D"), side="left")) - 1

    def as_of(self, day) -> tuple[str, float] | None:
        i = self._index(day)
        return (str(self.days[i]), float(self.values[i])) if i >= 0 else None

    def change(self, day, n: int) -> float | None:
        """The change over the last `n` published values, as of `day` (values before `day` only)."""
        i = self._index(day)
        return float(self.values[i] - self.values[i - n]) if i - n >= 0 else None


FRESH_HOURS = 12
_last_try = {"t": 0.0}


def fresh(root: Path | None = None) -> dict[str, "Series"]:
    """The series, downloaded again when the saved copy is older than 12 hours (at most one try an hour, so a FRED outage
    never slows the agent down). Whatever is saved is used if the download fails."""
    files = [path(sid, root) for sid in SERIES]
    old = any(not f.exists() or time.time() - f.stat().st_mtime > FRESH_HOURS * 3600 for f in files)
    if old and time.time() - _last_try["t"] > 3600:
        _last_try["t"] = time.time()
        try:
            download(root)
        except Exception:  # noqa: BLE001 - stale macro data is better than none
            pass
    return {sid: s for sid in SERIES if (s := Series.read(sid, root)) is not None}


def wind_facts(series: dict[str, "Series"], today) -> dict:
    """What the agent is told: each series' latest value, its change over 5 and 20 published days, and a plain reading."""
    out: dict = {}
    names = {"DFII10": "us_10y_real_yield_pct", "DGS10": "us_10y_yield_pct", "DTWEXBGS": "us_dollar_broad_index"}
    day = np.datetime64(today, "D") + np.timedelta64(1, "D")       # include today's value if FRED already has it
    for sid, name in names.items():
        s = series.get(sid)
        last = s.as_of(day) if s else None
        if last is None:
            continue
        c5, c20 = s.change(day, 5), s.change(day, 20)
        out[name] = {"last": round(last[1], 2), "as_of": last[0], "change_5_days": None if c5 is None else round(c5, 2),
                     "change_20_days": None if c20 is None else round(c20, 2)}
    words = []
    for name, label in (("us_10y_real_yield_pct", "real yields"), ("us_dollar_broad_index", "the dollar")):
        c = (out.get(name) or {}).get("change_20_days")
        if c is not None:
            words.append(f"{label} {'fell' if c < 0 else 'rose'} over 20 days (usually {'good' if c < 0 else 'bad'} for gold)")
    if words:
        out["reading"] = "; ".join(words) + ". Tested on 2021 to early 2025: these alone did not make the intraday strategies profitable."
    return out


if __name__ == "__main__":
    print(download())
