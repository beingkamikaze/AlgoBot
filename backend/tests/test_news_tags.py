"""Gold headlines tagged by what they mean: once per headline, counted for the agent, and only meaningful ones wake it."""

from __future__ import annotations

import datetime as dt

from app.global_markets import news_tags as nt
from app.global_markets.agent import snapshot

NOW = dt.datetime(2026, 11, 30, 12, 0, tzinfo=dt.timezone.utc)


def h(title, hours_ago=1):
    return {"title": title, "time": (NOW - dt.timedelta(hours=hours_ago)).isoformat(), "ist": "x", "source": "s"}


class Model:
    def __init__(self):
        self.calls = []

    def __call__(self, system, user, schema, *, name, purpose, **kw):
        self.calls.append(user)
        items = []
        for line in user.splitlines():
            n, title = line.split(". ", 1)
            up = "dollar slips" in title.lower()
            fed = "powell" in title.lower()
            items.append({"n": int(n), "gold": "up" if up else "unclear", "drivers": ["dollar down"] if up else ["chart talk"],
                          "fed_speaker": fed, "why": "test"})
        return {"items": items}


def test_each_headline_is_tagged_once_and_saved(tmp_path):
    m = Model()
    p = tmp_path / "tags.json"
    first = nt.tag([h("Gold climbs as dollar slips"), h("Gold price today at 3,640")], call=m, path=p)
    assert first[0]["tags"]["gold"] == "up" and first[0]["tags"]["drivers"] == ["dollar down"]
    again = nt.tag([h("Gold climbs as dollar slips"), h("Powell says rates stay high")], call=m, path=p)
    assert len(m.calls) == 2 and m.calls[1] == "1. Powell says rates stay high"        # only the new one is asked about
    assert again[1]["tags"]["fed_speaker"] is True
    assert nt.cached([h("Gold climbs as dollar slips"), h("never seen")], path=p)[1]["tags"] is None   # the page: no model call


def test_a_model_failure_leaves_headlines_untagged(tmp_path):
    def broken(*a, **k):
        raise RuntimeError("down")
    out = nt.tag([h("Gold climbs as dollar slips")], call=broken, path=tmp_path / "t.json")
    assert out[0]["tags"] is None


def test_the_summary_counts_the_last_hours_in_plain_words(tmp_path):
    tagged = nt.tag([h("Gold climbs as dollar slips"), h("Gold rises as dollar slips again"), h("Gold price today", 2),
                     h("Old news: dollar slips", 10)], call=Model(), path=tmp_path / "t.json")
    s = nt.summary(tagged, NOW)
    assert (s["headlines"], s["gold_up"], s["gold_down"], s["unclear"]) == (3, 2, 0, 1)
    assert s["drivers"] == {"dollar down": 2, "chart talk": 1} and "mostly gold-positive" in s["reading"]
    assert "leads, not facts" in s["reading"] and nt.summary([], NOW) is None


def test_only_a_meaningful_new_headline_wakes_the_agent():
    base = {"now": {"trading_day": "2026-11-30", "session": "london"}, "price": {"last": 1}, "levels": {}, "trend": {},
            "us_releases": [], "headlines": []}
    filler = {**base, "headlines": [{"title": "Gold price today", "model_tags": {"gold": "unclear", "drivers": [], "fed_speaker": False}}]}
    assert not any("headline" in w for w in snapshot.triggers(base, filler, None, NOW))
    news = {**base, "headlines": [{"title": "Gold jumps on Fed cut bets", "model_tags": {"gold": "up", "drivers": [], "fed_speaker": False}}]}
    assert any("new headline" in w for w in snapshot.triggers(base, news, None, NOW))
