"""Daily XAUUSD candles from Dukascopy, real bid and ask, one file per side per year, saved in backend/data/global/daily/.

Path: /datafeed/XAUUSD/<year>/BID_candles_day_1.bi5 (and ASK_). Same 24-byte records as the minute files: seconds from the
year's start, open, close, low, high (dollars x 1000), volume. A day is a UTC calendar day (the market's own day rolls at 17:00
New York, about 22:00 UTC); days with no volume (weekends, holidays) are dropped.

`research_days()` cuts at the held-back line before anything else sees the data: daily research can never read a held-back day.

Download by hand: python -m app.global_markets.data.daily
"""

from __future__ import annotations

import csv
import datetime as dt
import lzma
import struct
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
import numpy as np

from app.global_markets.data.dukascopy import HEADERS, HOST, PRICE_SCALE
from app.global_markets.research_window import HELD_BACK_FROM

ROOT = Path(__file__).resolve().parents[3] / "data" / "global" / "daily"
RECORD = struct.Struct(">5if")
FIRST_YEAR = 2003
FIELDS = ("date", "bo", "bh", "bl", "bc", "ao", "ah", "al", "ac", "v")


class DailyError(Exception):
    pass


def year_url(symbol: str, year: int, side: str) -> str:
    return f"{HOST}/{symbol}/{year}/{side}_candles_day_1.bi5"


def parse_year(raw: bytes, year: int, scale: float) -> dict[dt.date, tuple[float, float, float, float, float]]:
    """{UTC day: (open, high, low, close, volume)} for days that traded."""
    data = lzma.decompress(raw) if raw else b""
    if len(data) % RECORD.size or len(data) > 367 * RECORD.size:
        raise DailyError(f"unexpected size {len(data)} for {year}")
    start = dt.date(year, 1, 1)
    out = {}
    for sec, o, c, lo, h, v in RECORD.iter_unpack(data):
        if v <= 0:
            continue
        if min(o, c, lo, h) <= 0 or lo > min(o, c) or h < max(o, c):
            raise DailyError(f"impossible candle in {year} at second {sec}")
        out[start + dt.timedelta(seconds=sec)] = (o / scale, h / scale, lo / scale, c / scale, float(v))
    return out


def fetch_year(symbol: str, year: int, get=None, tries: int = 8) -> list[dict]:
    """Both sides of one year. 404 means no data that year; 503 means busy, so it waits longer each time."""
    get = get or (lambda url: httpx.get(url, headers=HEADERS, timeout=30))
    sides = {}
    for side in ("BID", "ASK"):
        for attempt in range(tries):
            try:
                r = get(year_url(symbol, year, side))
            except httpx.HTTPError:
                time.sleep(min(60, 5 * 2 ** attempt))
                continue
            if r.status_code == 200:
                sides[side] = parse_year(r.content, year, PRICE_SCALE[symbol])
                break
            if r.status_code == 404:
                return []
            time.sleep(min(60, 5 * 2 ** attempt))
        else:
            raise DailyError(f"{symbol} {year} {side}: the server kept refusing")
    bid, ask = sides["BID"], sides["ASK"]
    rows = []
    for day in sorted(set(bid) & set(ask)):
        b, a = bid[day], ask[day]
        rows.append({"date": day.isoformat(), "bo": b[0], "bh": b[1], "bl": b[2], "bc": b[3],
                     "ao": a[0], "ah": a[1], "al": a[2], "ac": a[3], "v": b[4] + a[4]})
    return rows


def _year_file(symbol: str, year: int, root: Path | None) -> Path:
    return (root or ROOT) / "years" / f"{symbol}_{year}.csv"


def path(symbol: str, root: Path | None = None) -> Path:
    return (root or ROOT) / f"{symbol}_day.csv"


def download(symbol: str = "XAUUSD", first: int = FIRST_YEAR, last: int | None = None, root: Path | None = None) -> int:
    """Every year from `first` to `last` (default: this year). Finished past years are kept, so a rerun resumes; the current
    year is always fetched again. Then all years are joined into one CSV. Returns the number of days."""
    last = last or dt.date.today().year
    rows: list[dict] = []
    for year in range(first, last + 1):
        f = _year_file(symbol, year, root)
        if f.exists() and year < dt.date.today().year:
            with f.open() as fh:
                rows += list(csv.DictReader(fh))
            continue
        got = fetch_year(symbol, year)
        f.parent.mkdir(parents=True, exist_ok=True)
        with f.open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=FIELDS)
            w.writeheader()
            w.writerows(got)
        rows += got
        print(f"{year}: {len(got)} days", flush=True)
        time.sleep(2.0)
    p = path(symbol, root)
    with p.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    return len(rows)


@dataclass
class Daily:
    date: np.ndarray            # datetime64[D]
    bo: np.ndarray
    bh: np.ndarray
    bl: np.ndarray
    bc: np.ndarray
    ao: np.ndarray
    ah: np.ndarray
    al: np.ndarray
    ac: np.ndarray
    v: np.ndarray

    def __len__(self) -> int:
        return len(self.date)

    @property
    def mid_c(self) -> np.ndarray:
        return (self.bc + self.ac) / 2

    @property
    def mid_h(self) -> np.ndarray:
        return (self.bh + self.ah) / 2

    @property
    def mid_l(self) -> np.ndarray:
        return (self.bl + self.al) / 2

    def upto(self, n: int) -> "Daily":
        return Daily(*(getattr(self, f)[:n] for f in FIELDS))


MIN_SPREAD = 0.50           # dollars: early years record the bid equal to the ask; no gold was ever that cheap to trade


def _clean(rows: list[dict]) -> list[dict]:
    """Two fixes, both cautious: Sunday's short evening session (a UTC "day" of an hour or two) is joined to Monday, so an
    N-day window means N trading days; and a spread under MIN_SPREAD is widened to it around the mid price."""
    out: list[dict] = []
    carry = None
    for r in rows:
        r = {k: (v if k == "date" else float(v)) for k, v in r.items()}
        day = dt.date.fromisoformat(r["date"])
        if day.weekday() == 6:                                    # Sunday: hold it for Monday
            carry = r
            continue
        if carry is not None and (day - dt.date.fromisoformat(carry["date"])).days <= 2:
            for side in ("b", "a"):
                r[f"{side}o"] = carry[f"{side}o"]
                r[f"{side}h"] = max(r[f"{side}h"], carry[f"{side}h"])
                r[f"{side}l"] = min(r[f"{side}l"], carry[f"{side}l"])
            r["v"] += carry["v"]
        carry = None
        for k in ("o", "h", "l", "c"):
            gap = r[f"a{k}"] - r[f"b{k}"]
            if gap < MIN_SPREAD:
                mid = (r[f"a{k}"] + r[f"b{k}"]) / 2
                r[f"b{k}"], r[f"a{k}"] = mid - MIN_SPREAD / 2, mid + MIN_SPREAD / 2
        out.append(r)
    return out


def read(symbol: str = "XAUUSD", root: Path | None = None) -> Daily | None:
    p = path(symbol, root)
    if not p.exists():
        return None
    with p.open() as fh:
        rows = _clean(list(csv.DictReader(fh)))
    if not rows:
        return None
    cols = {f: np.array([float(r[f]) for r in rows]) for f in FIELDS if f != "date"}
    return Daily(date=np.array([r["date"] for r in rows], dtype="datetime64[D]"), **cols)


def research_days(symbol: str = "XAUUSD", root: Path | None = None) -> Daily | None:
    """Daily candles before the held-back line only."""
    d = read(symbol, root)
    if d is None:
        return None
    n = int(np.searchsorted(d.date, np.datetime64(HELD_BACK_FROM)))
    return d.upto(n) if n else None


if __name__ == "__main__":
    n = download()
    print(f"saved {n} days to {path('XAUUSD')}")
