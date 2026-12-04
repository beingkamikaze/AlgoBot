"""One chart series from the right source. "spot" is real spot: stored Dukascopy history plus Twelve Data's latest bars.
"futures" is Yahoo's `GC=F`. The two are never joined: they sit at different prices."""

from __future__ import annotations

import datetime as dt
import threading
import time
from dataclasses import dataclass, field

from app.config import get_settings
from app.global_markets.clock import market_status, trading_day
from app.global_markets.data import bars as bars_mod
from app.global_markets.data.bars import TF_SECONDS
from app.global_markets.data import store, twelvedata, yahoo_futures
from app.market.models import Bar

SOURCES = ("spot", "futures")
HISTORY_DAYS = {"1m": 5, "5m": 30, "15m": 60, "1h": 200, "1d": 3650}    # how far back a chart reaches
LIVE_TTL = {"1m": 120, "5m": 300, "15m": 600, "1h": 1800, "1d": 21600}  # seconds between Twelve Data calls, per timeframe
CLOSED_TTL = 3600
FUTURES_TTL = {"1m": 20, "5m": 30, "15m": 60, "1h": 120, "1d": 300}
STORED_TTL = 300
STALE_AFTER = 900           # seconds: an open market with a last bar older than this is called out
NETWORK_RETRY = 20          # seconds: Twelve Data not reached at all (no internet) is tried again this soon


@dataclass
class Series:
    symbol: str
    tf: str
    source: str             # "spot" or "futures"
    provider: str           # plain name for the screen
    bars: list[Bar] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    delayed: bool = True

    @property
    def last_price(self) -> float | None:
        return self.bars[-1].c if self.bars else None

    @property
    def as_of(self) -> int | None:
        return self.bars[-1].t if self.bars else None

    @property
    def prev_close(self) -> float | None:
        """The close of the last bar of the trading day before the latest bar's. On daily bars, the bar before."""
        if len(self.bars) < 2:
            return None
        if self.tf == "1d":
            return self.bars[-2].c
        day = trading_day(dt.datetime.fromtimestamp(self.bars[-1].t, dt.timezone.utc))
        for b in reversed(self.bars):
            if trading_day(dt.datetime.fromtimestamp(b.t, dt.timezone.utc)) != day:
                return b.c
        return None


_cache: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()


def _cached(key: str, ttl: float, make, retry_soon=None):
    """One caller refreshes at a time, so a page refreshing twice cannot spend two Twelve Data calls. Ages are wall-clock time:
    macOS stops the monotonic clock while the Mac sleeps, so after a night asleep (3 Dec 2026) day-old bars looked fresh.
    A value `retry_soon` says is a passing failure is kept only NETWORK_RETRY seconds."""
    with _lock:
        hit = _cache.get(key)
        limit = NETWORK_RETRY if hit and retry_soon and retry_soon(hit[1]) else ttl
        if hit and 0 <= time.time() - hit[0] < limit:
            return hit[1]
        value = make()
        _cache[key] = (time.time(), value)
        return value


def default_source() -> str:
    return "spot" if get_settings().twelvedata_api_key else "futures"


def _stored(symbol: str, tf: str, now: float) -> list[Bar]:
    def load() -> list[Bar]:
        columns = store.read_columns(symbol, int(now) - HISTORY_DAYS[tf] * 86400)
        return bars_mod.to_bars(bars_mod.resample(store.mid(columns), tf), tf, now) if columns else []
    return _cached(f"stored|{symbol}|{tf}", STORED_TTL, load)


def stored_minutes(symbol: str, since: int) -> list[Bar]:
    """Stored 1-minute spot history (Dukascopy mid) from `since` on, for judging ideas older than the chart reaches."""
    columns = store.read_columns(symbol, since)
    return bars_mod.to_bars(store.mid(columns), "1m", time.time()) if columns else []


def _live(symbol: str, tf: str, api_key: str, is_open: bool) -> tuple[list[Bar], str | None]:
    """Latest spot bars, and what went wrong if anything. A failure is remembered for one wait like a success, so a
    broken key or an empty allowance does not spend calls on every page refresh."""
    def load():
        try:
            return twelvedata.fetch(symbol, tf, api_key), None, False
        except twelvedata.TwelveDataError as e:
            return [], f"Twelve Data: {e}", e.network
    ttl = LIVE_TTL[tf] if is_open else CLOSED_TTL
    if is_open and tf == "1m" and _stream_live():
        ttl *= STREAM_TTL_FACTOR                # the stream builds the recent minutes: Twelve Data is only the backup now
    # 4 Dec 2026: the laptop's internet dropped and the failure was kept for the full wait (up to 10 minutes), so charts and
    # the monitor stayed on day-old stored bars after it came back. A network failure spends no credits: retry it soon.
    bars, problem, _ = _cached(f"live|{symbol}|{tf}", ttl, load, retry_soon=lambda v: v[2])
    return bars, problem


STREAM_TTL_FACTOR = 5


def _stream():
    from app.global_markets.data import goldstream
    return goldstream.stream


def _stream_live() -> bool:
    st = _stream()
    return bool(st and st.quote())


def _from_stream(tf: str, now: float) -> list[Bar]:
    """Bars built from GoldAPI's stream for the periods it fully covers (and the one forming now)."""
    st = _stream()
    start = st.covers_from() if st else None
    if start is None:
        return []
    m1 = [b for b in st.bars(now) if b.t >= start]
    if tf == "1m" or not m1:
        return m1
    secs = TF_SECONDS[tf]
    groups: dict[int, list[Bar]] = {}
    for b in m1:
        groups.setdefault(b.t - b.t % secs, []).append(b)
    out = []
    for k, g in sorted(groups.items()):
        if k < start:
            continue                            # the period began before the stream did: it would be partial
        out.append(Bar(t=k, o=g[0].o, h=max(b.h for b in g), l=min(b.l for b in g), c=g[-1].c, v=sum(b.v for b in g),
                       complete=k + secs <= now))
    return out


def spot(symbol: str, tf: str, now: float | None = None) -> Series:
    now = now if now is not None else time.time()
    moment = dt.datetime.fromtimestamp(now, dt.timezone.utc)
    is_open = market_status(moment).is_open
    key = get_settings().twelvedata_api_key
    s = Series(symbol=symbol, tf=tf, source="spot", provider="Dukascopy history")
    stored = _stored(symbol, tf, now)
    live: list[Bar] = []
    if key:
        live, problem = _live(symbol, tf, key, is_open)
        if problem:
            s.notes.append(problem)
        if live:
            s.provider = "Dukascopy history + Twelve Data" if stored else "Twelve Data"
    by_t = {b.t: b for b in stored}
    if live and stored:
        # stored history has real volume and live bars usually none: a stored bar is kept unless still forming
        by_t.update({b.t: b for b in live if b.t not in by_t or not by_t[b.t].complete})
    elif live:
        by_t = {b.t: b for b in live}
    streamed = _from_stream(tf, now) if is_open and tf != "1d" else []
    if streamed:
        by_t.update({b.t: b for b in streamed})
        s.provider += " + GoldAPI live"
    s.bars = [by_t[t] for t in sorted(by_t)]
    if not s.bars:
        s.notes.append("No spot data yet: the history download is still running, and live spot needs TWELVEDATA_API_KEY in backend/.env.")
    elif is_open and tf != "1d" and now - s.bars[-1].t > STALE_AFTER:
        ended = dt.datetime.fromtimestamp(s.bars[-1].t, dt.timezone.utc).strftime("%d %b %H:%M UTC")
        s.notes.append(f"Spot history ends at {ended}. Live spot needs TWELVEDATA_API_KEY in backend/.env." if not key
                       else f"The last spot bar is from {ended}: live data is not arriving.")
    return s


def futures(symbol: str, tf: str) -> Series:
    bars = _cached(f"futures|{symbol}|{tf}", FUTURES_TTL[tf], lambda: yahoo_futures.fetch(symbol, tf))
    return Series(symbol=symbol, tf=tf, source="futures", provider="Yahoo GC=F", bars=bars,
                  notes=["These are COMEX futures, not spot: the price level differs from XAUUSD, and it can jump when the contract rolls."])


def series(symbol: str, tf: str, source: str | None = None) -> Series:
    return spot(symbol, tf) if (source or default_source()) == "spot" else futures(symbol, tf)


QUOTE_TTL = 5               # seconds: two clicks in a row share one call
FRESH_BAR = 90              # seconds: a futures bar this recent counts as the live price


@dataclass
class Quote:
    price: float
    at: float               # unix seconds the price was read
    provider: str


def stream_quote() -> Quote | None:
    """GoldAPI's latest price when it is fresh: free, no API call. None otherwise."""
    st = _stream()
    q = st.quote() if st else None
    return Quote(q["mid"], q["seen"], "GoldAPI stream") if q else None


WATCH_SECONDS = 60          # while the stream is off, the price shown for open trades is at most this old (2 Dec 2026)
WATCH_RESERVE = 150         # Twelve Data calls kept back each day for the bars the charts, scanner and paper loop need


def watch_quote(symbol: str = "XAUUSD") -> Quote | None:
    """The price to SHOW an open spot trade at: GoldAPI's when it is streaming, otherwise Twelve Data's latest price asked at
    most once a minute (shared with `quote`), while more than WATCH_RESERVE of the day's calls are left. Without it the page
    showed the last 1-minute bar, fetched every 2 minutes: up to about 3 minutes old once the day's GoldAPI tokens ran out.
    Callers ask only while a trade is open. None when there is no fresh price: then they keep the bars' price."""
    live = stream_quote()
    if live is not None:
        return live
    key = get_settings().twelvedata_api_key
    if not key or twelvedata.calls_today() >= twelvedata.DAILY_CALLS - WATCH_RESERVE:
        return None

    def load():
        try:
            return Quote(twelvedata.price(symbol, key), time.time(), "Twelve Data")
        except twelvedata.TwelveDataError:
            return None
    q = _cached(f"quote|{symbol}", WATCH_SECONDS, load)
    return q if q is not None and time.time() - q.at <= WATCH_SECONDS + 15 else None


def quote(symbol: str, source: str | None = None) -> Quote | None:
    """The price right now, or None when there is no fresh one. Spot uses GoldAPI's stream when it is live, otherwise asks
    Twelve Data for its latest price (one call);
    futures use Yahoo's newest 1-minute bar when it is recent."""
    if (source or default_source()) == "spot":
        live = stream_quote()
        if live is not None:
            return live
        key = get_settings().twelvedata_api_key
        if not key:
            return None

        def load():
            try:
                return Quote(twelvedata.price(symbol, key), time.time(), "Twelve Data")
            except twelvedata.TwelveDataError:
                return None
        return _cached(f"quote|{symbol}", QUOTE_TTL, load)
    bars = futures(symbol, "1m").bars
    if bars and time.time() - bars[-1].t <= FRESH_BAR:
        return Quote(bars[-1].c, time.time(), "Yahoo GC=F")
    return None
