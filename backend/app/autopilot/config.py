"""Who the autopilot trades as and on what terms. Its login lives in backend/data/autopilot.json (not in git): a Supabase user
made for it on 3 Dec 2026, never signed into."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

FILE = Path(__file__).resolve().parents[2] / "data" / "autopilot.json"
INR_PER_USD = 85.0              # the rate used to turn the user's Rs 20,000 into dollars (an assumption, 3 Dec 2026)
CAPITAL_INR = 20_000
LEVERAGE = 100                  # a common retail broker leverage on gold; paper models only the margin, no margin calls
LIMITS = {                      # the user's choice on 3 Dec 2026 (suggested, then accepted)
    "max_loss_per_trade": 20, "max_daily_loss": 60, "max_weekly_loss": 150, "max_monthly_loss": 300,
    "max_trades_per_day": 25, "max_consecutive_losses": 5, "max_open_positions": 1, "max_position_value": 8000,
}


@lru_cache(maxsize=1)
def _data() -> dict:
    return json.loads(FILE.read_text()) if FILE.exists() else {}


def user_id() -> str | None:
    return _data().get("user_id")


def leverage() -> float:
    return float(_data().get("leverage") or LEVERAGE)


def capital_usd() -> float:
    return round(CAPITAL_INR / INR_PER_USD, 2)
