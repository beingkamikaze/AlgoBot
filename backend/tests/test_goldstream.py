"""GoldAPI's live stream: ticks to 1-minute bars, tokens reused and budgeted, closed markets skipped, and the feed using it."""

from __future__ import annotations

import datetime as dt
import json
import time

import pytest

from app.global_markets.data import feed, goldstream as gs

OPEN = dt.datetime(2026, 11, 3, 9, 0, tzinfo=dt.timezone.utc)        # a Tuesday, London morning
SATURDAY = dt.datetime(2026, 11, 7, 12, 0, tzinfo=dt.timezone.utc)


class FakeResponse:
    def __init__(self, code=200, doc=None):
        self.status_code, self._doc, self.text = code, doc or {}, json.dumps(doc or {})

    def json(self):
        return self._doc


class FakeWS:
    """Answers with the scripted messages, then ends the connection."""

    def __init__(self, messages):
        self.sent, self.messages, self.closed = [], list(messages), False

    def send(self, raw):
        self.sent.append(json.loads(raw))

    def recv(self, timeout=None):
        if not self.messages:
            raise ConnectionError("closed by the server")
        return json.dumps(self.messages.pop(0))

    def close(self):
        self.closed = True


def update(t, price, bid=None, ask=None):
    return {"type": "price.update", "channel": "metals:XAUUSD", "publishedAt": t,
            "data": {"timestamp": t, "price": price, "bid": bid, "ask": ask}}


def stream(tmp_path, messages, tokens=None, expires=3600):
    posts = []
    def post():
        posts.append(1)
        return FakeResponse(200, {"token": f"jwt{len(posts)}", "expiresIn": expires})
    sockets = []
    def connect(url):
        ws = FakeWS(messages.pop(0) if messages and isinstance(messages[0], list) else messages)
        sockets.append(ws)
        return ws
    s = gs.GoldStream("ws-key", budget=tokens or gs.TokenBudget(tmp_path / "t.json"), connect=connect, post=post)
    return s, posts, sockets


def test_ticks_become_mid_price_minute_bars():
    b = gs.BarBuilder()
    base = 1_800_000_000 - 1_800_000_000 % 60
    for i, (bid, ask) in enumerate([(3999.8, 4000.2), (4001.8, 4002.2), (3998.8, 3999.2), (4000.8, 4001.2)]):
        b.add(base + 2 * i, None, bid, ask)
    b.add(base + 61, 4003.0, None, None)                            # no bid/ask: the price itself
    b.add(base + 30, 9999.0, None, None)                            # out of order: ignored
    bars = b.to_bars(base + 120)
    assert [(x.o, x.h, x.l, x.c, x.v) for x in bars] == [(4000.0, 4002.0, 3999.0, 4001.0, 4), (4003.0, 4003.0, 4003.0, 4003.0, 1)]
    assert bars[0].complete and bars[1].complete


def test_a_connection_authenticates_subscribes_and_builds_bars(tmp_path, monkeypatch):
    now = time.time()
    s, posts, sockets = stream(tmp_path, [{"type": "welcome"}, {"type": "authenticated"}, {"type": "subscribed"},
                                          update(now - 4, 4000.0, 3999.8, 4000.2), update(now - 2, 4001.0, 4000.8, 4001.2)])
    with pytest.raises(ConnectionError):
        s.run_once(OPEN)
    ws = sockets[0]
    assert ws.sent == [{"type": "auth", "token": "jwt1"}, {"type": "subscribe", "requestId": "1", "channels": ["metals:XAUUSD"]}]
    assert ws.closed and s.state["updates"] == 2 and not s.state["connected"]
    assert s.builder.last["mid"] == 4001.0 and len(posts) == 1


def test_the_token_is_reused_until_it_expires(tmp_path):
    s, posts, _ = stream(tmp_path, [[], [], []], expires=3600)
    for _ in range(3):
        with pytest.raises(ConnectionError):
            s.run_once(OPEN)
    assert len(posts) == 1                                          # three connections, one token
    s.token_expires = time.time() - 1
    with pytest.raises(ConnectionError):
        s.run_once(OPEN)
    assert len(posts) == 2


def test_at_most_12_tokens_a_day_within_the_month_and_the_count_survives_a_restart(tmp_path):
    p = tmp_path / "t.json"
    b = gs.TokenBudget(p, monthly=140)
    day = dt.datetime(2026, 12, 1, 1, 0, tzinfo=dt.timezone.utc)
    for _ in range(12):
        assert b.may_take(day)
        b.took(day)
    assert not b.may_take(day)                                      # 3 hours of streaming a day
    again = gs.TokenBudget(p, monthly=140)                          # a restart reads the saved count
    assert again.status(day)["used"] == 12 and not again.may_take(day)
    assert again.may_take(day + dt.timedelta(days=1))
    small = gs.TokenBudget(tmp_path / "s.json", monthly=3)
    for _ in range(3):
        small.took(day)
    assert not small.may_take(day + dt.timedelta(days=1))          # the month's allowance is the outer limit
    assert gs.TokenBudget(p, monthly=140).status(dt.datetime(2027, 1, 1, tzinfo=dt.timezone.utc))["used"] == 0


def test_no_token_is_spent_without_an_open_trade_but_a_live_token_is_still_used(tmp_path):
    s, posts, sockets = stream(tmp_path, [[]])
    s.wanted = lambda: False
    assert s.run_once(OPEN) == "not wanted" and posts == [] and sockets == [] and "idle" in s.state["status"]
    s.wanted = lambda: True
    with pytest.raises(ConnectionError):
        s.run_once(OPEN)                                            # a trade opens: one token
    s.wanted = lambda: False
    s2, posts2, sockets2 = stream(tmp_path, [[]])
    s2.wanted = lambda: False
    with pytest.raises(ConnectionError):
        s2.run_once(OPEN)                                           # the token already paid for is still used up
    assert len(posts) == 1 and posts2 == [] and sockets2


def test_no_token_and_no_connection_while_the_market_is_closed_or_the_budget_is_spent(tmp_path):
    s, posts, sockets = stream(tmp_path, [])
    assert s.run_once(SATURDAY) == "closed" and posts == [] and sockets == []
    spent = gs.TokenBudget(tmp_path / "spent.json", monthly=0)
    s2, posts2, _ = stream(tmp_path, [], tokens=spent)
    assert s2.run_once(OPEN) == "no token" and posts2 == [] and "Twelve Data" in s2.state["status"]


def test_a_refused_token_says_why(tmp_path):
    s = gs.GoldStream("bad", budget=gs.TokenBudget(tmp_path / "t.json"), connect=lambda u: FakeWS([]),
                      post=lambda: FakeResponse(401, {"error": "invalid key"}))
    with pytest.raises(RuntimeError, match="401"):
        s.run_once(OPEN)


def test_the_feed_uses_the_stream_for_prices_and_recent_bars(tmp_path, monkeypatch):
    s, _, _ = stream(tmp_path, [])
    now = time.time()
    minute = int(now) - int(now) % 60
    s.started_at = minute - 600                                     # an unbroken run since 10 minutes ago
    for i in range(0, 540, 2):
        t = minute - 540 + i
        s.builder.add(t, None, 4000.0 + i / 100 - 0.2, 4000.0 + i / 100 + 0.2, seen=now)
    monkeypatch.setattr(gs, "stream", s)
    q = feed.stream_quote()
    assert q is not None and q.provider == "GoldAPI stream" and q.price == pytest.approx(4005.38)
    bars = feed._from_stream("1m", now)
    assert bars and bars[0].t >= s.covers_from() and bars[-1].c == pytest.approx(4005.38)
    s.builder.last["seen"] = now - 60                               # stale: no longer a live price
    assert feed.stream_quote() is None


def test_the_stream_code_loads_no_nse_modules():
    import subprocess
    import sys
    code = ("import sys; import app.global_markets.data.goldstream; "
            "bad = ['app.core.calendar', 'app.market.ticks', 'app.market.kite', 'app.market.yahoo']; "
            "print([m for m in bad if m in sys.modules])")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip() == "[]"


def test_a_restart_reuses_the_saved_token_instead_of_buying_another(tmp_path):
    s1, posts1, _ = stream(tmp_path, [[]])
    with pytest.raises(ConnectionError):
        s1.run_once(OPEN)
    s2, posts2, sockets2 = stream(tmp_path, [[]])              # a new process, same budget file
    with pytest.raises(ConnectionError):
        s2.run_once(OPEN)
    assert len(posts1) == 1 and posts2 == [] and sockets2[0].sent[0] == {"type": "auth", "token": "jwt1"}
    assert gs.TokenBudget(tmp_path / "t.json").status(OPEN)["used"] == 1
