"""Gold headlines sorted by what they mean for gold (review of 30 Nov 2026, point 8).

GPT-5 reads each new headline once and tags it from the headline's own words only: which way it says gold is pushed (up, down
or unclear), which drivers it names (the dollar, yields, the Fed, inflation, risk appetite, geopolitics, central bank buying,
fund flows, physical demand, chart talk), and whether a Fed official is speaking (Fed speeches have no fixed schedule, so this is
how they reach the app). Tags are saved by headline, so a headline is never tagged twice, and the agent gets counts over the last
hours plus the tagged headlines.

Headlines are leads, not facts, and these tags are a model's reading of a title: they cannot be backtested (there is no
archive of timed headlines for the research days), so they are context for the agent, never a trading rule.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
from pathlib import Path

from app.ai.client import chat_json, strict_object

log = logging.getLogger("global.news_tags")
STORE = Path(__file__).resolve().parents[2] / "data" / "global" / "news_tags.json"
KEEP = 600                          # headlines remembered
DRIVERS = ["dollar up", "dollar down", "yields up", "yields down", "fed hawkish", "fed dovish", "inflation hot", "inflation cool",
           "risk off", "risk on", "geopolitics", "central bank buying", "fund flows", "physical demand", "chart talk", "other"]

SYSTEM = """You sort gold-market headlines for a trading desk. For each numbered headline, using ONLY its own words (no outside
knowledge, no guessing at prices):
- gold: "up" if the headline says or clearly implies gold is being pushed higher, "down" if lower, "unclear" otherwise;
- drivers: the forces the headline names, from the given list (none if it names none: use "other");
- fed_speaker: true only if a Federal Reserve official is speaking or being quoted;
- why: one short plain sentence.
A headline that only reports a price level or a move without a reason is "unclear" with "chart talk" or "other"."""

SCHEMA = strict_object({"items": {"type": "array", "items": strict_object({
    "n": {"type": "integer"},
    "gold": {"type": "string", "enum": ["up", "down", "unclear"]},
    "drivers": {"type": "array", "items": {"type": "string", "enum": DRIVERS}},
    "fed_speaker": {"type": "boolean"},
    "why": {"type": "string"},
})}})

_lock = threading.Lock()


def _key(title: str) -> str:
    return " ".join(title.lower().split())[:160]


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _save(path: Path, data: dict) -> None:
    if len(data) > KEEP:
        data = dict(sorted(data.items(), key=lambda kv: kv[1].get("tagged_at", ""))[-KEEP:])
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
    except OSError:
        pass


def cached(headlines: list[dict], path: Path | None = None) -> list[dict]:
    """The headlines with any saved tags: no model call (for the web page)."""
    saved = _load(path or STORE)
    return [{**h, "tags": saved.get(_key(h.get("title") or ""))} for h in headlines]


def tag(headlines: list[dict], call=chat_json, path: Path | None = None) -> list[dict]:
    """The headlines with tags, asking the model only about headlines not seen before. A model failure leaves them untagged."""
    p = path or STORE
    with _lock:
        saved = _load(p)
        new = [h for h in headlines if h.get("title") and _key(h["title"]) not in saved]
        if new:
            lines = "\n".join(f"{i + 1}. {h['title']}" for i, h in enumerate(new))
            try:
                out = call(SYSTEM, lines, SCHEMA, name="global_news_tags", purpose="global_news_tags", effort="low", max_tokens=3000)
                now = dt.datetime.now(dt.timezone.utc).isoformat()
                for item in out.get("items", []):
                    i = int(item.get("n", 0)) - 1
                    if 0 <= i < len(new):
                        saved[_key(new[i]["title"])] = {"gold": item["gold"], "drivers": sorted(set(item["drivers"])),
                                                        "fed_speaker": bool(item["fed_speaker"]), "why": item["why"][:200],
                                                        "tagged_at": now}
                _save(p, saved)
            except Exception as e:  # noqa: BLE001 - untagged headlines are still headlines
                log.warning("headline tagging failed: %s", e)
    return [{**h, "tags": saved.get(_key(h.get("title") or ""))} for h in headlines]


def summary(tagged: list[dict], now: dt.datetime, hours: int = 6) -> dict | None:
    """Counts over the headlines of the last `hours`: which way they push gold, which drivers, any Fed speakers."""
    since = now - dt.timedelta(hours=hours)
    recent = [h for h in tagged if h.get("tags") and h.get("time") and dt.datetime.fromisoformat(h["time"]) >= since]
    if not recent:
        return None
    gold = {k: sum(h["tags"]["gold"] == k for h in recent) for k in ("up", "down", "unclear")}
    drivers: dict[str, int] = {}
    for h in recent:
        for d in h["tags"]["drivers"]:
            if d != "other":
                drivers[d] = drivers.get(d, 0) + 1
    fed = [h["title"] for h in recent if h["tags"]["fed_speaker"]]
    out = {"hours": hours, "headlines": len(recent), "gold_up": gold["up"], "gold_down": gold["down"], "unclear": gold["unclear"],
           "drivers": dict(sorted(drivers.items(), key=lambda kv: -kv[1])), "fed_speakers": fed[:3]}
    lean = "mostly gold-positive" if gold["up"] > 2 * gold["down"] and gold["up"] >= 2 else \
        "mostly gold-negative" if gold["down"] > 2 * gold["up"] and gold["down"] >= 2 else "mixed or unclear"
    out["reading"] = (f"{len(recent)} headlines in the last {hours} hours: {gold['up']} push gold up, {gold['down']} down, "
                      f"{gold['unclear']} unclear ({lean}), as tagged by a model from the titles alone: leads, not facts.")
    return out
