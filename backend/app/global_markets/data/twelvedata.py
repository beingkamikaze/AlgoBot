"""Twelve Data: live XAU/USD spot bars (needs TWELVEDATA_API_KEY in backend/.env). The free plan is reported as 8 calls a
minute and 800 a day, so `feed.py` caches and this module counts. The key travels in a header so it can never appear in
a logged URL. Not yet tried against the real service: written from its documented format, and tested with a fake answer.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
from pathlib import Path

import httpx

from app.market.models import Bar

BASE = "https://api.twelvedata.com/time_series"
SYMBOLS = {"XAUUSD": "XAU/USD"}
INTERVALS = {"1m": "1min", "5m": "5min", "15m": "15min", "1h": "1h", "1d": "1day"}
DAILY_CALLS = 780           # keep a margin under 800


class TwelveDataError(Exception):
    """`network` is True when Twelve Data was not reached at all (no internet, DNS): worth trying again within seconds."""

    def __init__(self, message: str, network: bool = False) -> None:
        super().__init__(message)
        self.network = network


_lock = threading.Lock()
# calls per key per UTC day, kept across restarts and shared by every process through the file (3 Dec 2026: each process kept
# its own count, so the app thought 721 calls were made when Twelve Data had counted 814). Keys appear only as fingerprints.
_calls: dict = {"day": None, "counts": {}}
_out: dict = {"day": None, "keys": set()}      # keys Twelve Data said are out of credits today (its own count)
COUNT_FILE = Path(__file__).resolve().parents[3] / "data" / "global" / "twelvedata_calls.json"


def fp(key: str) -> str:
    """A short fingerprint that names a key in files and status without revealing it."""
    import hashlib
    return hashlib.sha256(key.encode()).hexdigest()[:10]


_only: list[str] = []         # set by a process that must use its own keys and no others (the autopilot, 3 Dec 2026)


def use_only(own: list[str]) -> None:
    """From now on this process uses only these keys: the shared keys are never spent here, whatever a caller passes."""
    _only[:] = [k for i, k in enumerate(own) if k and k not in own[:i]]


def keys(primary: str | None = None) -> list[str]:
    """The keys to use in turn: TWELVEDATA_API_KEY (or the one given), then TWELVEDATA_EXTRA_KEYS; or only this process's
    own keys after `use_only`."""
    if _only:
        return list(_only)
    from app.config import get_settings
    s = get_settings()
    first = primary or s.twelvedata_api_key
    extra = [k.strip() for k in (s.twelvedata_extra_keys or "").split(",") if k.strip()]
    return [k for i, k in enumerate([first, *extra]) if k and k not in [first, *extra][:i]]


def _today(now: dt.datetime) -> dt.date:
    return now.date()


def _load(now: dt.datetime) -> None:
    """Read the shared counts (another process may have spent calls since); start the day afresh after midnight UTC."""
    try:
        saved = json.loads(COUNT_FILE.read_text())
        day = dt.date.fromisoformat(saved["day"])
        counts = saved.get("counts")
        if counts is None and "count" in saved:                 # the file before 3 Dec 2026: one count, the main key's
            counts = {fp(keys()[0]): int(saved["count"])} if keys() else {}
        _calls.update(day=day, counts={k: int(v) for k, v in (counts or {}).items()})
    except (ValueError, KeyError, OSError, TypeError, IndexError):
        pass
    if _calls["day"] != _today(now):
        _calls.update(day=_today(now), counts={})
    if _out["day"] != _today(now):
        _out.update(day=_today(now), keys=set())


def _save() -> None:
    try:
        COUNT_FILE.parent.mkdir(parents=True, exist_ok=True)
        COUNT_FILE.write_text(json.dumps({"day": _calls["day"].isoformat(), "counts": _calls["counts"]}))
    except OSError:
        pass


def _usable(key: str) -> bool:
    return _calls["counts"].get(fp(key), 0) < DAILY_CALLS and fp(key) not in _out["keys"]


def calls_today(now: dt.datetime | None = None) -> int:
    """Calls made today with the key that would be used next (all of them used up: the main key's count)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    with _lock:
        _load(now)
        ks = keys()
        live = next((k for k in ks if _usable(k)), ks[0] if ks else "")
        return _calls["counts"].get(fp(live), 0) if live else 0


def calls_by_key(now: dt.datetime | None = None) -> list[dict]:
    now = now or dt.datetime.now(dt.timezone.utc)
    with _lock:
        _load(now)
        return [{"key": fp(k), "calls": _calls["counts"].get(fp(k), 0), "out": fp(k) in _out["keys"]} for k in keys()]


def out_of_credits(now: dt.datetime | None = None) -> bool:
    """True once every key is used up today, by our count or by Twelve Data saying so (3 Dec 2026: it said 804 of 800 while
    our count was 721, and live gold stopped). The GoldAPI stream may then take extra tokens."""
    now = now or dt.datetime.now(dt.timezone.utc)
    with _lock:
        _load(now)
        ks = keys()
        return bool(ks) and not any(_usable(k) for k in ks)


def _spend(now: dt.datetime, primary: str | None = None) -> str:
    """The key to use for one call, counted. Raises when every key is used up today."""
    with _lock:
        _load(now)
        for k in keys(primary):
            if _usable(k):
                _calls["counts"][fp(k)] = _calls["counts"].get(fp(k), 0) + 1
                _save()
                return k
        raise TwelveDataError(f"Twelve Data's credits for today are used up on every key ({len(keys(primary))}); "
                              "they reset at 00:00 UTC")


def _mark_out(key: str, doc: dict) -> bool:
    msg = str(doc.get("message") or "")
    if "run out of API credits" in msg or ("API credits" in msg and doc.get("code") == 429):
        with _lock:
            _out["keys"].add(fp(key))
        return True
    return False


def parse(doc: dict, tf: str, now: float) -> list[Bar]:
    if doc.get("status") != "ok":
        raise TwelveDataError(str(doc.get("message") or "unexpected answer")[:200])
    seconds = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1d": 86400}[tf]
    bars = []
    for row in doc.get("values") or []:
        text = row["datetime"]
        fmt = "%Y-%m-%d" if len(text) == 10 else "%Y-%m-%d %H:%M:%S"
        t = int(dt.datetime.strptime(text, fmt).replace(tzinfo=dt.timezone.utc).timestamp())
        bars.append(Bar(t=t, o=float(row["open"]), h=float(row["high"]), l=float(row["low"]), c=float(row["close"]),
                        v=int(float(row.get("volume") or 0)), complete=t + seconds <= now))
    return sorted(bars, key=lambda b: b.t)


def fetch(symbol: str, tf: str, api_key: str | None = None, outputsize: int = 1500) -> list[Bar]:
    """Bars for one timeframe, with the first key that has calls left; a key Twelve Data says is out is skipped from then on."""
    while True:
        now = dt.datetime.now(dt.timezone.utc)
        key = _spend(now, api_key)
        try:
            r = httpx.get(BASE, params={"symbol": SYMBOLS[symbol], "interval": INTERVALS[tf], "outputsize": outputsize,
                                        "timezone": "UTC", "order": "ASC"},
                          headers={"Authorization": f"apikey {key}"}, timeout=20)
            doc = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise TwelveDataError(f"no answer ({type(e).__name__})", network=isinstance(e, httpx.TransportError))
        if doc.get("status") != "ok" and _mark_out(key, doc):
            continue                                         # this key is out: try the next one, if any is left
        return parse(doc, tf, now.timestamp())


PRICE_URL = "https://api.twelvedata.com/price"


def price(symbol: str, api_key: str | None = None) -> float:
    """The latest price, one call, with the first key that has calls left."""
    while True:
        now = dt.datetime.now(dt.timezone.utc)
        key = _spend(now, api_key)
        try:
            r = httpx.get(PRICE_URL, params={"symbol": SYMBOLS[symbol]}, headers={"Authorization": f"apikey {key}"}, timeout=8)
            doc = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise TwelveDataError(f"no answer ({type(e).__name__})", network=isinstance(e, httpx.TransportError))
        try:
            return float(doc["price"])
        except (KeyError, TypeError, ValueError):
            if _mark_out(key, doc):
                continue
            raise TwelveDataError(str(doc.get("message") or "unexpected answer")[:200]) from None
