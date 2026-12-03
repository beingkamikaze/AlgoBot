"""Settings from the environment (backend/.env). Secrets never leave the backend."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=Path(__file__).resolve().parents[1] / ".env", env_file_encoding="utf-8", extra="ignore")

    # Supabase project (Settings > API in the Supabase dashboard)
    supabase_url: str = ""
    supabase_anon_key: str = ""
    supabase_service_role_key: str = ""   # backend only, never sent to the browser

    # LLM: "azure" (Azure OpenAI deployments) or "openai"
    llm_provider: str = "azure"
    azure_openai_endpoint: str = ""
    azure_openai_api_key: str = ""
    azure_openai_deployment: str = "gpt-5"
    azure_openai_embedding_deployment: str = "text-embedding-ada-002"
    azure_openai_api_version: str = "2025-01-01-preview"
    openai_model: str = "gpt-5"
    openai_embedding_model: str = "text-embedding-3-small"
    llm_daily_token_cap: int = 1_200_000      # all model calls together, per day (400,000 until 3 Dec 2026: the gold and NSE agents together need about 1M on a full day)

    # TradingView webhooks: accept alerts only from TradingView's four addresses (set false only to test locally)
    webhook_require_tradingview_ip: bool = True

    openai_api_key: str = ""

    # Live trading through Zerodha Kite (Phase 8). OFF unless LIVE_TRADING_ENABLED=true here AND you arm it
    # in the app each day with two-factor sign-in AND you logged in to Kite today.
    live_trading_enabled: bool = False
    kite_api_key: str = ""
    kite_api_secret: str = ""
    kite_algo_id: str = ""                    # only if Zerodha assigns your app an algo ID (SEBI 2026 framework)
    token_encryption_key: str = ""            # Fernet key for the daily Kite token: see README "Live trading"
    web_url: str = "http://localhost:3100"    # where the Kite login sends you back to

    # Running on a server: every /api route needs a signed-in user, and only these emails may use the app
    require_auth: bool = False
    allowed_emails: str = ""                  # comma separated; empty = anyone who can sign in to your Supabase

    # Global setup (XAUUSD): live spot prices, and the slow history download that runs while the app is up
    twelvedata_api_key: str = ""
    twelvedata_extra_keys: str = ""           # more Twelve Data keys, comma-separated: used in turn when one runs out (3 Dec 2026)
    global_backfill_enabled: bool = True
    global_backfill_start: str = "2021-01-01"
    global_entry_buffer: float = 1.0          # dollars an ounce the entry limit sits beyond the ask (buy) or bid (sell); 0.30 until 3 Dec 2026
    # The gold agent (paper): GPT-5 looks at the live market when something happens and proposes trades for you to confirm
    global_agent_enabled: bool = True
    global_agent_looks_per_day: int = 40      # (16 until 2 Dec 2026, raised with the 15-minute check) each look is one strategist call (plus a reviewer call for a trade idea)
    global_agent_asia_looks: int = 8          # extra looks from the 18:00 New York reopen until the entry window opens (0 = off)
    global_agent_late_looks: int = 8          # extra looks from 11:00 to 16:00 New York, after the main window (0 = off)
    global_agent_cooldown_minutes: int = 15   # routine triggers (headlines, trend changes, the 15-minute check): one look this often
    global_agent_fast_cooldown_minutes: int = 5   # important triggers (a key level crossed, a big bar, a release, a new session)
    global_agent_effort: str = "medium"       # how hard the strategist thinks; keep medium: the user will not trade idea quality for speed (3 Dec 2026)

    # The NSE agent (paper): GPT-5 watches NIFTY and BANKNIFTY from 09:20 to 14:45 IST and proposes trades for you to confirm
    nse_agent_enabled: bool = True
    nse_agent_looks_per_day: int = 30         # each look is one strategist call (plus a reviewer call for a trade idea)
    nse_agent_cooldown_minutes: int = 15      # routine triggers (trend changes, a new day high or low, the 15-minute check)
    nse_agent_fast_cooldown_minutes: int = 5  # important triggers (a key level crossed, a big bar, a VIX jump)

    # Telegram approval: ideas and paper tickets on your phone, confirmed with a tap. Make a bot with @BotFather and put
    # its token here; then link your chat from the XAUUSD agent page. Only one backend may run with a token at a time.
    goldapi_ws_key: str = ""                  # GoldAPI.io WebSocket key (dashboard): live gold every ~2 s on the free plan
    goldapi_extra_keys: str = ""              # more GoldAPI WebSocket keys, comma-separated, each with its own token count
    telegram_bot_token: str = ""
    # the gold autopilot's own keys (3 Dec 2026, the user's choice), read only by its process on port 8200, so it never spends
    # the backend's Twelve Data credits or GoldAPI tokens and the backend never spends its own. Empty: it shares the main keys.
    autopilot_twelvedata_api_key: str = ""
    autopilot_goldapi_ws_key: str = ""

    # MT5 (demo only until live gold trading is cleared): the bridge runs on the Windows machine next to the MT5 terminal
    # (backend/app/global_markets/mt5/bridge.py). The token is the bridge's BRIDGE_TOKEN; nothing here places orders yet.
    mt5_bridge_url: str = ""                  # e.g. http://127.0.0.1:8710
    mt5_bridge_token: str = ""

    # NSE option-chain recorder: a NIFTY chain snapshot every 5 minutes in market hours, saved under backend/data
    chain_recorder_enabled: bool = True

    # App
    mode: str = "paper"                   # "paper" until a live adapter exists and you switch it
    paper_starting_capital: float = 1_000_000.0
    cors_origins: str = "http://localhost:3100"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def allowed_email_list(self) -> set[str]:
        return {e.strip().lower() for e in self.allowed_emails.split(",") if e.strip()}

    @property
    def kite_configured(self) -> bool:
        return bool(self.kite_api_key and self.kite_api_secret and self.token_encryption_key)

    @property
    def llm_configured(self) -> bool:
        if self.llm_provider == "azure":
            return bool(self.azure_openai_endpoint and self.azure_openai_api_key)
        return bool(self.openai_api_key)

    @property
    def supabase_configured(self) -> bool:
        return bool(self.supabase_url and self.supabase_anon_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
