"""Live gold from GoldAPI's WebSocket (free plan: a price about every 2 seconds, 1 connection), turned into our own 1-minute bars,
the way `app.market.ticks` does for NSE with Kite. Twelve Data stays for history and as the backup.

How GoldAPI's stream works (https://www.goldapi.io/llms.txt and /openapi.json, read 30 Nov 2026):
  - a dedicated WebSocket key (GOLDAPI_WS_KEY in backend/.env) is exchanged at POST /api/ws/token for a short-lived token;
    each token counts as 1 of the free plan's 150 requests a month; the connection and its messages count nothing;
  - connect to wss://ws.goldapi.io/v1, send {"type": "auth", "token": ...}, then subscribe to "metals:XAUUSD";
  - updates are {"type": "price.update", "channel": "metals:XAUUSD", "publishedAt": ..., "data": {price, bid, ask, timestamp}}.

A token lasts 15 minutes and GoldAPI closes the connection when it expires (measured 30 Nov 2026), so a whole day would
need about 96 tokens. To stay inside 150 a month the stream runs only while it matters: while you have an open gold position
or a working order (`wanted`), at most 12 tokens (3 hours) a day and 140 a month, each token reused for every reconnect and
across restarts until it expires (`TokenBudget`, saved to disk). When the budget, the key or the
connection fails, the app simply falls back to Twelve Data and says so on the status panel.

Bars are mid prices (bid + ask) / 2, like the other live bars; a bar is complete once its minute has passed.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app.global_markets.clock import market_status
from app.market.models import Bar

log = logging.getLogger("global.goldstream")
TOKEN_URL = "https://www.goldapi.io/api/ws/token"
WS_URL = "wss://ws.goldapi.io/v1"
CHANNEL = "metals:XAUUSD"
MONTHLY_TOKENS = 140                    # of the free plan's 150 shared requests: 10 left for anything else
DAILY_TOKENS = 12                       # a token lasts 15 minutes and GoldAPI closes the stream when it expires: 3 hours a day
EMERGENCY_TOKENS = 36                   # extra a day only while Twelve Data is out of credits and a trade or order is open (the
                                        # user's choice, 3 Dec 2026): open trades keep live prices; the monthly cap still holds
FRESH_SECONDS = 15                      # a stream price this recent counts as live
KEEP_MINUTES = 6 * 60                   # minute bars kept in memory
STATE_FILE = Path(__file__).resolve().parents[3] / "data" / "global" / "goldapi_tokens.json"


class TokenBudget:
    """Tokens taken this calendar month (UTC), saved to disk with the latest token itself (a short-lived connection pass, not
    the account key) so a backend restart reuses it while it lasts. A new token is allowed while today's share of what is left is
    not used up: (left this month) / (days left, today included), at least 1 a day while any are left."""

    def __init__(self, path: Path | None = None, monthly: int = MONTHLY_TOKENS):
        self.path, self.monthly = path or STATE_FILE, monthly
        self.month, self.count, self.today, self.today_count = None, 0, None, 0
        self.token: str | None = None
        self.expires: float | None = None
        self._load()

    def _load(self) -> None:
        try:
            s = json.loads(self.path.read_text())
            self.month, self.count, self.today, self.today_count = s["month"], int(s["count"]), s.get("today"), int(s.get("today_count", 0))
            self.token, self.expires = s.get("token"), s.get("expires")
        except (OSError, ValueError, KeyError):
            pass

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"month": self.month, "count": self.count, "today": self.today, "today_count": self.today_count,
                                             "token": self.token, "expires": self.expires}))
        except OSError:
            pass

    def _roll(self, now: dt.datetime) -> None:
        m, d = now.strftime("%Y-%m"), now.date().isoformat()
        if self.month != m:
            self.month, self.count = m, 0
        if self.today != d:
            self.today, self.today_count = d, 0

    def daily_share(self, now: dt.datetime, emergency: bool = False) -> int:
        """At most DAILY_TOKENS a day (3 hours of streaming), EMERGENCY_TOKENS more while Twelve Data is out of credits, and
        never more than the month has left."""
        self._roll(now)
        cap = DAILY_TOKENS + (EMERGENCY_TOKENS if emergency else 0)
        return max(0, min(cap, self.monthly - self.count + self.today_count))

    def may_take(self, now: dt.datetime, emergency: bool = False) -> bool:
        self._roll(now)
        return self.count < self.monthly and self.today_count < self.daily_share(now, emergency)

    def took(self, now: dt.datetime, token: str | None = None, expires: float | None = None) -> None:
        self._roll(now)
        self.count += 1
        self.today_count += 1
        self.token, self.expires = token, expires
        self._save()

    def saved_token(self) -> tuple[str, float] | None:
        """The last token and when it expires, if it has not yet: a backend restart reuses it instead of buying another."""
        if self.token and self.expires and time.time() < self.expires - 30:
            return self.token, self.expires
        return None

    def status(self, now: dt.datetime) -> dict:
        self._roll(now)
        return {"month": self.month, "used": self.count, "allowed": self.monthly, "today": self.today_count,
                "today_allowed": self.daily_share(now)}


@dataclass
class BarBuilder:
    """Mid-price 1-minute bars from ticks. Ticks out of order (older than the current bar) are ignored."""
    bars: dict[int, list[float]] = field(default_factory=dict)       # minute start -> [o, h, l, c, ticks]
    last: dict | None = None                                          # {"t", "price", "bid", "ask", "mid", "seen"}

    def add(self, t: float, price: float | None, bid: float | None, ask: float | None, seen: float | None = None) -> None:
        mid = (bid + ask) / 2 if bid and ask and ask >= bid else price
        if not mid or mid <= 0:
            return
        minute = int(t) - int(t) % 60
        if self.bars and minute < max(self.bars):
            return
        b = self.bars.get(minute)
        if b is None:
            self.bars[minute] = [mid, mid, mid, mid, 1]
        else:
            b[1], b[2], b[3], b[4] = max(b[1], mid), min(b[2], mid), mid, b[4] + 1
        self.last = {"t": t, "price": price, "bid": bid, "ask": ask, "mid": mid, "seen": seen if seen is not None else time.time()}
        cutoff = minute - KEEP_MINUTES * 60
        for k in [k for k in self.bars if k < cutoff]:
            del self.bars[k]

    def to_bars(self, now: float) -> list[Bar]:
        return [Bar(t=k, o=round(v[0], 3), h=round(v[1], 3), l=round(v[2], 3), c=round(v[3], 3), v=int(v[4]), complete=k + 60 <= now)
                for k, v in sorted(self.bars.items())]


class GoldStream:
    """The background connection. `connect` and `post` are replaceable for tests."""

    def __init__(self, key: str, budget: TokenBudget | None = None, connect=None, post=None, wanted=None,
                 extra_keys: list[str] | None = None):
        # several keys (3 Dec 2026, the user's choice): each has its own token count; the next is used when one has none left
        from app.global_markets.data.twelvedata import fp
        extra = [k for k in (extra_keys or []) if k and k != key]
        self.keys = [key, *extra]
        self.budgets = [budget or TokenBudget(), *[TokenBudget(STATE_FILE.with_name(f"goldapi_tokens_{fp(k)}.json")) for k in extra]]
        self.current = 0
        self.key = key
        self.wanted = wanted or (lambda: True)       # app.main: only while a gold position or working order is open
        self.budget = self.budgets[0]
        self.builder = BarBuilder()
        self._connect = connect or self._ws_connect
        self._post = post or (lambda: httpx.post(TOKEN_URL, headers={"x-ws-api-key": self.key}, timeout=20))
        self.token: str | None = None
        self.token_expires = 0.0
        self.started_at: float | None = None          # when the current unbroken run of ticks began
        self.state: dict = {"status": "not started", "error": None, "connected": False, "updates": 0}
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.thread: threading.Thread | None = None

    @staticmethod
    def _ws_connect(url: str):
        from websockets.sync.client import connect
        return connect(url, open_timeout=20, close_timeout=5)

    # ---------------------------------------------------------------- token
    def _use(self, i: int) -> None:
        self.current, self.key, self.budget = i, self.keys[i], self.budgets[i]

    def _saved_token(self) -> tuple[str, float] | None:
        for i, b in enumerate(self.budgets):
            saved = b.saved_token()
            if saved:
                self._use(i)
                return saved
        return None

    def _get_token(self, now: dt.datetime) -> str | None:
        if not self.token:
            saved = self._saved_token()                       # a token from before a restart is reused while it lasts
            if saved:
                self.token, self.token_expires = saved
        if self.token and time.time() < self.token_expires - 30:
            return self.token
        from app.global_markets.data import twelvedata
        emergency = twelvedata.out_of_credits(now)
        free = next((i for i, b in enumerate(self.budgets) if b.may_take(now, emergency=emergency)), None)
        if free is None:
            st = self.budget.status(now)
            self.state.update(status=f"waiting: today's {st['today_allowed']} GoldAPI tokens are used "
                                     f"({st['used']} of {st['allowed']} this month"
                                     f"{f', on all {len(self.keys)} keys' if len(self.keys) > 1 else ''}); prices come from Twelve Data")
            return None
        self._use(free)
        r = self._post()
        if r.status_code != 200:
            body = r.text[:200] if hasattr(r, "text") else ""
            raise RuntimeError(f"GoldAPI token request failed ({r.status_code}): {body}")
        doc = r.json()
        self.token = doc["token"]
        self.token_expires = time.time() + int(doc.get("expiresIn") or 300)
        self.budget.took(now, self.token, self.token_expires)
        self.state["token_lasts_seconds"] = int(doc.get("expiresIn") or 0)
        return self.token

    # ---------------------------------------------------------------- one connection
    def handle(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "price.update" and msg.get("channel") == CHANNEL:
            d = msg.get("data") or {}
            t = d.get("timestamp") or msg.get("publishedAt") or time.time()
            with self._lock:
                self.builder.add(float(t), d.get("price"), d.get("bid"), d.get("ask"))
                self.state["updates"] += 1
                if self.started_at is None:
                    self.started_at = time.time()
        elif kind == "error":
            err = msg.get("error") or msg
            self.state["error"] = str(err.get("message") if isinstance(err, dict) else err)[:200]
            if isinstance(err, dict) and str(err.get("code", "")).upper() in ("TOKEN_EXPIRED", "UNAUTHORIZED", "INVALID_TOKEN"):
                self.token = None

    def run_once(self, now: dt.datetime | None = None) -> str:
        """One connection, until it ends. Returns why it ended: "closed" (market shut), "no token" (budget), or "ended"."""
        now = now or dt.datetime.now(dt.timezone.utc)
        m = market_status(now)
        if not m.is_open:
            self.state.update(status=f"waiting: {m.reason or 'the market is closed'}", connected=False)
            return "closed"
        reusable = bool(self.token and time.time() < self.token_expires - 30) or any(b.saved_token() for b in self.budgets)
        if not reusable and not self.wanted():
            self.state.update(status="idle: no open gold position or working order, so no token is spent; "
                                     "prices come from Twelve Data", connected=False)
            return "not wanted"
        token = self._get_token(now)
        if token is None:
            return "no token"
        ws = self._connect(WS_URL)
        try:
            ws.send(json.dumps({"type": "auth", "token": token}))
            ws.send(json.dumps({"type": "subscribe", "requestId": "1", "channels": [CHANNEL]}))
            self.state.update(connected=True, status="live", error=None)
            quiet = 0
            while not self._stop.is_set():
                try:
                    raw = ws.recv(timeout=30)
                except TimeoutError:
                    quiet += 30
                    if quiet >= 120 and not market_status(dt.datetime.now(dt.timezone.utc)).is_open:
                        return "closed"
                    if quiet >= 300:
                        raise RuntimeError("no prices for 5 minutes on an open market")
                    continue
                quiet = 0
                self.handle(json.loads(raw))
        finally:
            self.state["connected"] = False
            self.started_at = None
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass
        return "ended"

    # ---------------------------------------------------------------- loop
    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, daemon=True, name="goldapi-stream")
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        backoff = 5.0
        while not self._stop.is_set():
            try:
                why = self.run_once()
                wait = {"closed": 300.0, "no token": 120.0, "not wanted": 20.0}.get(why, 5.0)   # no token: 15 min until 3 Dec 2026
                backoff = 5.0
            except Exception as e:  # noqa: BLE001 - keep trying, slower each time, and say why
                self.state.update(status="reconnecting", error=str(e)[:200], connected=False)
                log.warning("GoldAPI stream: %s", e)
                wait = backoff
                backoff = min(backoff * 2, 300.0)
            self._stop.wait(wait)

    # ---------------------------------------------------------------- what the app reads
    def quote(self) -> dict | None:
        with self._lock:
            last = self.builder.last
            if last and time.time() - last["seen"] <= FRESH_SECONDS:
                return dict(last)
        return None

    def bars(self, now: float | None = None) -> list[Bar]:
        with self._lock:
            return self.builder.to_bars(now if now is not None else time.time())

    def covers_from(self) -> float | None:
        """The start of the first whole minute this unbroken run of ticks covers (bars before it may be partial)."""
        if self.started_at is None:
            return None
        return float(int(self.started_at) - int(self.started_at) % 60 + 60)

    def status(self) -> dict:
        q = self.quote()
        return {**{k: v for k, v in self.state.items()}, "last_price_age_seconds": round(time.time() - q["seen"], 1) if q else None,
                "tokens": self.budget.status(dt.datetime.now(dt.timezone.utc)), "keys": len(self.keys), "key_in_use": self.current + 1}


def trading_now() -> bool:
    """True while any gold paper or MT5 demo position is open or an entry or exit order is working: the times seconds-old
    prices change the result. A database error counts as yes (better a spent token than a missed stop)."""
    try:
        from app.db import db, eq
        d = db()
        return bool(d.select("global_trades", {"exit_ts": "is.null"}, columns="id", limit=1)
                    or d.select("global_orders", {"state": eq("working")}, columns="id", limit=1))
    except Exception:  # noqa: BLE001
        return True


stream: GoldStream | None = None                # set by app.main when GOLDAPI_WS_KEY is configured
