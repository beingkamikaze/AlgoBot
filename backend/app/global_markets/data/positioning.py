"""Who holds gold and how nervous the market is, saved in backend/data/global/daily/:
  - GVZ: CBOE's gold volatility index (FRED series GVZCLS, daily from 2008): what gold options expect gold to move, in % a year;
  - COT: the CFTC's weekly Commitments of Traders (disaggregated, futures only) for COMEX gold (contract code 088691):
    "managed money" (hedge funds and other speculators) long and short contracts and open interest. Positions are as of each
    Tuesday and published the following Friday at 15:30 New York, so a value is usable only from that Friday
    (`usable_from`); the CFTC's own yearly files are at https://www.cftc.gov/files/dea/history/fut_disagg_txt_<year>.zip;
  - GLD: tonnes of gold held by SPDR Gold Shares, the largest gold fund, daily from Nov 2004
    (https://api.spdrgoldshares.com/api/v1/historical-archive, an .xlsx read here with the standard library).
Each reader returns only values usable BEFORE a given day, so research cannot look ahead.

Download by hand: python -m app.global_markets.data.positioning
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import httpx
import numpy as np

from app.global_markets.data.daily import ROOT
from app.global_markets.data.fred import URL as FRED_URL
from app.global_markets.data.fred import Series

COT_URL = "https://www.cftc.gov/files/dea/history/fut_disagg_txt_{year}.zip"
GOLD_CODE = "088691"
GLD_URL = "https://api.spdrgoldshares.com/api/v1/historical-archive?product=gld&exchange=NYSE&lang=en"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; tradingbot/0.1)"}
COT_FIRST_YEAR = 2010


def _get(url: str, tries: int = 4) -> bytes:
    for attempt in range(tries):
        try:
            r = httpx.get(url, headers=HEADERS, timeout=90, follow_redirects=True)
            if r.status_code == 200:
                return r.content
        except httpx.HTTPError:
            pass
        time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"could not download {url}")


def _write(name: str, header: list[str], rows: list, root: Path | None) -> int:
    p = (root or ROOT) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    return len(rows)


# ---------------------------------------------------------------- GVZ

def download_gvz(root: Path | None = None) -> int:
    text = _get(FRED_URL.format(id="GVZCLS")).decode()
    rows = [line.split(",") for line in text.strip().splitlines()[1:]]
    return _write("GVZCLS.csv", ["date", "value"], [(d, v) for d, v in rows if v not in (".", "")], root)


# ---------------------------------------------------------------- COT

def parse_cot(raw_zip: bytes) -> list[tuple[str, int, int, int]]:
    """(report Tuesday, open interest, managed money long, managed money short) for COMEX gold."""
    out = []
    with zipfile.ZipFile(io.BytesIO(raw_zip)) as z:
        for name in z.namelist():
            with z.open(name) as fh:
                for r in csv.DictReader(io.TextIOWrapper(fh, encoding="latin-1")):
                    if (r.get("CFTC_Contract_Market_Code") or "").strip() != GOLD_CODE:
                        continue
                    day = dt.datetime.strptime(r["As_of_Date_In_Form_YYMMDD"].strip(), "%y%m%d").date().isoformat()
                    out.append((day, int(float(r["Open_Interest_All"])), int(float(r["M_Money_Positions_Long_All"])),
                                int(float(r["M_Money_Positions_Short_All"]))))
    return out


def download_cot(root: Path | None = None, first: int = COT_FIRST_YEAR) -> int:
    rows: dict[str, tuple] = {}
    for year in range(first, dt.date.today().year + 1):
        for r in parse_cot(_get(COT_URL.format(year=year))):
            rows[r[0]] = r
        time.sleep(1)
    return _write("COT_gold.csv", ["report_day", "open_interest", "mm_long", "mm_short"], [rows[k] for k in sorted(rows)], root)


def usable_from(report_day: dt.date) -> dt.date:
    """A Tuesday's positions are published that Friday at 15:30 New York: usable from the next day on, to be safe."""
    return report_day + dt.timedelta(days=4)


# ---------------------------------------------------------------- GLD

def _xlsx_rows(raw: bytes, sheet: str = "xl/worksheets/sheet1.xml") -> list[list[str]]:
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        shared = [("".join(t.text or "" for t in si.iter(f"{{{ns['m']}}}t")))
                  for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns)]
        root = ET.fromstring(z.read(sheet))
    rows = []
    for row in root.iter(f"{{{ns['m']}}}row"):
        cells: dict[int, str] = {}
        for c in row.findall("m:c", ns):
            col = sum((ord(ch) - 64) * 26 ** i for i, ch in enumerate(reversed(re.sub(r"\d", "", c.get("r", "A1"))))) - 1
            v = c.find("m:v", ns)
            if v is None:
                continue
            cells[col] = shared[int(v.text)] if c.get("t") == "s" else (v.text or "")
        if cells:
            rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
    return rows


def parse_gld(raw: bytes) -> list[tuple[str, float]]:
    """The sheet whose first column is headed "Date" (the first sheet is a disclaimer)."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        sheets = sorted(n for n in z.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
    for sheet in sheets:
        rows = _xlsx_rows(raw, sheet)
        head = next((i for i, r in enumerate(rows) if r and r[0].strip() == "Date"), None)
        if head is not None:
            break
    else:
        raise RuntimeError("no Date column in the GLD archive")
    col = rows[head].index("Tonnes of Gold")
    out = []
    for r in rows[head + 1:]:
        if len(r) <= col:
            continue
        try:
            day = dt.datetime.strptime(r[0].strip(), "%d-%b-%Y").date()
            tonnes = float(r[col])
        except ValueError:
            continue                            # "US Holiday" and other notes
        out.append((day.isoformat(), tonnes))
    return out


def download_gld(root: Path | None = None) -> int:
    return _write("GLD_tonnes.csv", ["date", "value"], parse_gld(_get(GLD_URL)), root)


# ---------------------------------------------------------------- reading

class Cot:
    """Managed money's net position (long - short) as a % of open interest, by the day it became public."""

    def __init__(self, usable: np.ndarray, net_pct: np.ndarray, net: np.ndarray, report: np.ndarray):
        self.usable, self.net_pct, self.net, self.report = usable, net_pct, net, report

    @classmethod
    def read(cls, root: Path | None = None) -> "Cot | None":
        p = (root or ROOT) / "COT_gold.csv"
        if not p.exists():
            return None
        with p.open() as fh:
            rows = list(csv.DictReader(fh))
        rep = [dt.date.fromisoformat(r["report_day"]) for r in rows]
        net = np.array([int(r["mm_long"]) - int(r["mm_short"]) for r in rows], dtype=float)
        oi = np.array([int(r["open_interest"]) for r in rows], dtype=float)
        return cls(np.array([usable_from(d) for d in rep], dtype="datetime64[D]"), net / oi * 100, net,
                   np.array(rep, dtype="datetime64[D]"))

    def _i(self, day) -> int:
        return int(np.searchsorted(self.usable, np.datetime64(day, "D"), side="right")) - 1

    def as_of(self, day) -> dict | None:
        """The latest public report on `day`, with its percentile against the 156 weeks (3 years) before it."""
        i = self._i(day)
        if i < 0:
            return None
        past = self.net_pct[max(0, i - 156):i + 1]
        return {"report_day": str(self.report[i]), "net_contracts": int(self.net[i]), "net_pct_of_open_interest": round(float(self.net_pct[i]), 1),
                "week_change_contracts": int(self.net[i] - self.net[i - 1]) if i else None,
                "percentile_3y": round(float((past < self.net_pct[i]).mean() * 100)) if len(past) > 20 else None}


def read_gvz(root: Path | None = None) -> Series | None:
    return Series.read("GVZCLS", root)


def read_gld(root: Path | None = None) -> Series | None:
    return Series.read("GLD_tonnes", root)


FRESH_HOURS = 12
_last_try = {"t": 0.0}


def _refresh_cot_this_year(root: Path | None) -> None:
    """Only the current year's CFTC file is fetched again; the years before it do not change."""
    p = (root or ROOT) / "COT_gold.csv"
    rows: dict[str, tuple] = {}
    if p.exists():
        with p.open() as fh:
            for r in csv.DictReader(fh):
                rows[r["report_day"]] = (r["report_day"], r["open_interest"], r["mm_long"], r["mm_short"])
    for r in parse_cot(_get(COT_URL.format(year=dt.date.today().year))):
        rows[r[0]] = r
    _write("COT_gold.csv", ["report_day", "open_interest", "mm_long", "mm_short"], [rows[k] for k in sorted(rows)], root)


def fresh(root: Path | None = None) -> dict:
    """The three series, downloaded again when older than 12 hours (one try an hour at most; a failure keeps the saved copy)."""
    names = ("GVZCLS.csv", "COT_gold.csv", "GLD_tonnes.csv")
    old = any(not (root or ROOT).joinpath(n).exists() or time.time() - (root or ROOT).joinpath(n).stat().st_mtime > FRESH_HOURS * 3600
              for n in names)
    if old and time.time() - _last_try["t"] > 3600:
        _last_try["t"] = time.time()
        for job in (download_gvz, download_gld, _refresh_cot_this_year):
            try:
                job(root)
            except Exception:  # noqa: BLE001 - stale context is better than none
                pass
    return {"gvz": read_gvz(root), "cot": Cot.read(root), "gld": read_gld(root)}


def facts(data: dict, today) -> dict:
    """What the agent is told about volatility, positioning and fund flows, with a plain reading."""
    out: dict = {}
    day = np.datetime64(today, "D") + np.timedelta64(1, "D")
    g = data.get("gvz")
    if g is not None and g.as_of(day):
        i = g._index(day)
        last = g.as_of(day)
        past = g.values[max(0, i - 252):i]
        out["gold_volatility_gvz"] = {"last": round(last[1], 2), "as_of": last[0], "change_5_days": _r(g.change(day, 5)),
                                      "percentile_1y": round(float((past < g.values[i]).mean() * 100)) if len(past) > 50 else None}
    c = data.get("cot")
    if c is not None:
        cot = c.as_of(day)
        if cot:
            out["speculators_managed_money"] = cot
    f = data.get("gld")
    if f is not None and f.as_of(day):
        last = f.as_of(day)
        out["gld_fund_tonnes"] = {"last": round(last[1], 1), "as_of": last[0], "change_5_days": _r(f.change(day, 5)),
                                  "change_20_days": _r(f.change(day, 20))}
    words = []
    v = (out.get("gold_volatility_gvz") or {}).get("percentile_1y")
    if v is not None:
        words.append(f"gold volatility is {'high' if v >= 70 else 'low' if v <= 30 else 'middling'} for the past year ({_nth(v)} percentile)")
    p = (out.get("speculators_managed_money") or {}).get("percentile_3y")
    if p is not None:
        words.append(f"speculators' net long is {'crowded' if p >= 80 else 'light' if p <= 20 else 'ordinary'} for 3 years ({_nth(p)} percentile)")
    fl = (out.get("gld_fund_tonnes") or {}).get("change_20_days")
    if fl is not None:
        words.append(f"GLD {'added' if fl > 0 else 'lost'} {abs(fl):.1f} tonnes in 20 days")
    if words:
        out["reading"] = "; ".join(words) + ". Tested on 2021 to early 2025: none of these made the intraday strategies profitable."
    return out


def _nth(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _r(x):
    return None if x is None else round(x, 2)


def download(root: Path | None = None) -> dict[str, int]:
    return {"GVZ": download_gvz(root), "COT": download_cot(root), "GLD": download_gld(root)}


if __name__ == "__main__":
    print(download())
