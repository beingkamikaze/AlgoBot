# TradingBot: notes for Claude

NSE intraday trading app: stocks, Nifty / Bank Nifty futures and options, and F&O stocks. Paper trading now; live through
Zerodha Kite is built but off. Read `USER_GUIDE.md` (what each screen does), `README.md` (setup, status by phase) and
`IMPLEMENTATION_GUIDE.md` (original design) as needed.

XAUUSD is the current focus, as a separate setup in `backend/app/global_markets/` with its own strategies (`XAUUSD_PLAN.md`). Live gold: GoldAPI's free WebSocket (`data/goldstream.py`, `GOLDAPI_WS_KEY`) builds 1-minute bars; Twelve Data is history and backup. A GoldAPI token lasts 15 minutes and the server closes the stream when it expires, so on the free plan (150 requests a month) the stream runs only while a gold position or working order is open, at most 12 tokens a day.
It must not import NSE modules such as `app.core.calendar` (a test checks this). MCX gold is parked; legal questions are with the
user's lawyer. Gold's held-back days start 6 Feb 2025 (`global_markets/research_window.py`): never move that date, and do not run
strategies on later prices (including `GC=F`) outside the one Lab test. One exception, the user's choice on 10 Nov 2026: the
live signal scanner (`global_markets/scanner.py`) at fixed settings; its signals and the paper trades taken from them are never
used to choose settings. A second exception, the user's choice on 22 Nov 2026: the gold agent (`global_markets/agent/`, paper only). GPT-5 makes
up trades from the live market, a reviewer agent and code checks can veto, the risk engine sizes, the user confirms. Its ideas
cannot be backtested (the model has seen past prices), so they always grade low, their only evidence is the desk's forward
record, and they are never used to choose settings. Since 30 Nov 2026 (the user's choice, aiming for round-the-clock coverage) it watches from the 18:00 New York reopen to 16:00 New York, with separate look allowances for the Asian, main and late hours. Agents never size, approve or place orders.
A third exception, the user's choice on 3 Dec 2026: the NSE agent desk (`backend/app/nse_agent/`, paper only), modelled on the
gold agent for NIFTY and BANKNIFTY (stocks can be added to `desk.UNDERLYINGS` later): looks 09:20 to 14:45 IST on Kite prices,
out by 15:15, tickets for the index future or the ATM option through the normal paper path. Its ideas cannot be backtested
(GPT-5 has seen past prices), so they always grade low, their only evidence is the desk's forward record, and they are never
used to choose settings. It and the gold agent do not import each other (a test checks this). Agents never size, approve or
place orders.
A fourth exception, the user's choice on 3 Dec 2026: the gold paper autopilot (`backend/app/autopilot/`, its own process on
port 8200, launchd service `autopilot`). Code, not an agent, confirms every open gold agent idea on its own paper account (a
Supabase user made for it, id in `backend/data/autopilot.json`): Rs 20,000 at Rs 85/$, 1:100 leverage modelled as margin only,
its own limits, never the override. Prices: its own `AUTOPILOT_TWELVEDATA_API_KEY` (never the backend's keys) and, as the
backup only while an idea waits and that key is out, its own GoldAPI stream (`AUTOPILOT_GOLDAPI_WS_KEY`). It makes no model calls (it reads the main agent's ideas), runs no paper loop (the main
backend fills its orders) and never trades MT5 or real money.

## Run and test

- The gold autopilot runs as a third service on port 8200 (see above); it is not a second backend: it runs no loops.
- The app runs all the time as macOS launchd services (`deploy/macos/install.sh status|stop|start|restart|logs`, `./run.sh`:
  no auto-reload, kept awake with caffeinate, logs in ~/Library/Logs/TradingBot/). Web on 3100, backend on 8100. The preview
  configs "backend" and "web" ATTACH to them; never start a second backend. For development with auto-reload run
  `deploy/macos/install.sh stop`, then `./dev.sh` (or the "backend-dev"/"web-dev" previews), and `start` again after. A backend
  code change needs `deploy/macos/install.sh restart` to take effect. Ports 3000 and 8000 belong to another project (PersonaAI):
  never kill them.
- Backend tests, from `backend/`: `.venv/bin/python -m pytest -q tests`. Web checks, from `web/`: `npx tsc --noEmit && npx eslint src`.
- Stack: FastAPI (Python 3.12, `backend/.venv`), Next.js 16 + Tailwind 4 (`web/`), Supabase (auth, Postgres, pgvector), Azure OpenAI GPT-5.
- Run only one backend against the Supabase project at a time: the paper and live loops run inside it.

## NSE market data: Kite first

- With a Kite login today, all NSE data is Kite: `market/feed.py` (bars: Kite ticks -> Kite historical -> Yahoo;
  each `Candles.source` is `kite_live` / `kite` / `yahoo`), `market/ticks.py` (KiteTicker 09:00-15:35, bars from ticks,
  after-close correction), `options/kite_chain.py` (chain source `kite`; NSE scrape is the fallback), `risk/margin.py`
  (Kite order/basket margins; estimate is the fallback). Call `feed.candles` / `feed.quotes`, not `yahoo.*`, for NSE.
- Every Kite DATA call goes through `market/kite.py` (`KiteData`, throttled: quote 1/s, historical 3/s, other 10/s;
  500 per quote call; instruments cached daily in `backend/data/kite/`). Orders stay in `live/broker.py`.
- Never automate the Kite login. Tests never reach real Kite (`tests/conftest.py`); use `FakeKiteConnect` /
  `FakeTicker` in `tests/fakes.py`. Backtests and the Lab still use the bar store as before.

## Working rules from the user

- Never ask for or print secrets. The user types keys into `.env` files; `service_role` goes only in `backend/.env`.
- Commit only when asked. As of 2026-11-07 the repo has no commits at all.
- Assisted trading: nothing trades without the user's confirmation, and TradingView alerts never auto-approve.
- Every signal must say why. The user prefers plain language.
- Paper-only risk override exists (hold to confirm, recorded as rules not followed). Live orders always need a PASS.
- Remove test rows created in the user's Supabase account after testing; keep `ai_usage`.
- Migrations are run by the user in the Supabase SQL editor; make them safe to re-run.

## Honest results: do not paper over these

- Every strategy loses after charges in backtest, so all signals grade **low**. Do not change the confidence rule
  (`backend/app/domain/signal.py`) to get better grades.
- 2026-11-03: about 110 parameter settings of ORB, VWAP pullback, Supertrend and PDH/PDL, judged on the first 70% of days:
  none profitable (best: Supertrend 4x ATR, EMA 200, -0.05R).
- Failed Lab tests in November 2026: `orb_fade` (a new mean-reversion strategy, -0.32R held back) and ORB with a 1 ATR trail
  plus a 60-minute time stop (-0.13R held back vs +0.07R default). The Lab's bar rises with each test in a calendar month.
- 2026-11-11: `intraday_momentum` (first half-hour predicts 14:45-15:15, index futures) lost at all 8 in-sample
  settings (default -0.47R, 96 trades); no Lab test spent. Kept for research with `auto_scan = False`.
- 2026-11-30: gold's opening drive after the 18:00 New York reopen (`global_markets/asia_open.py`, research days only, 16 settings
  fixed in advance: momentum and fade, 30/60 minutes, Mondays or all days): all 16 lose after costs (momentum -0.12R to -0.41R,
  fade -0.02R to -0.39R). No Lab test spent. Nothing scans for it.
- 2026-11-30: gold daily trend, held overnight (`global_markets/daily_trend.py`, Dukascopy daily from 2003, Fed Funds + 2.5 % swap,
  research days only, 12 published rules fixed in advance): none beat always holding $10,000 of gold (4.9 % a year, Sharpe 0.37);
  long-only rules 1.0 to 3.7 % a year, every long-and-short version worse. No Lab test spent.
- 2026-11-30: macro filters on the three gold intraday strategies (`global_markets/macro_filter.py`: real yields, the dollar, both,
  gold's 12-month trend; FRED data dated two days before each trade; fixed in advance): all 12 filtered versions still lose.
  The series now feed the gold agent as background facts (`data/fred.py`).
- 2026-11-30: volatility, positioning and fund-flow filters on the three gold intraday strategies (`positioning_filter.py`:
  GVZ rising, GVZ high, speculators not crowded, GLD flows; fixed in advance): all 12 still lose. The data feeds the agent.
- 2026-11-30: volume on the three gold intraday strategies (`volume_filter.py`, relative tick volume of the signal bar, fixed in
  advance): high-volume signals did not do better (the Asian breakout did worse). No volume feed is worth paying for.
- 2026-11-30: six more gold strategies, settings fixed before any ran (`global_markets/strategies/more.py`: EMA trend pullback
  and liquidity sweep with the 4-hour trend from the user's ChatGPT plan, Supertrend flip, previous-day breakout, Asian range
  fade, VWAP pullback on tick volume, research only): all lose after costs (-0.09R to -0.23R). All nine gold strategies lose.
- 2026-12-01: four documented gold ideas (`global_markets/strategies/proven.py`: Asian-hours drift, CPI/jobs spike fade, NR7
  breakout, London PM fix fade; fixed in advance): all lose after costs (-0.02R to -0.18R). Thirteen gold strategies, all losing.
- 2026-12-01: supply and demand zones (`backend/app/nse_research/supply_demand.py`: textbook 1-3 bar base + strong departure
  on 15m, first return traded on 5m, stop beyond the zone, out 15:15; Nifty 100 + NIFTY/BANKNIFTY futures, research days
  only, 8 settings fixed in advance): all 8 lose after costs (-0.04R to -0.17R; gross about zero, best +0.12R before costs),
  in every full year 2021-24, longs and shorts, stocks and index (index worst, -0.29R to -0.58R). No Lab test spent.
  Nothing scans for it.
- 2026-12-04: the gold agent's idea scorekeeper (scorer version 2, `agent/desk.py` outcome) now enters at the first minute
  after an idea appears, not at the price the agent saw before thinking; gaps through the stop fill at the open. Re-scored:
  the ideas that passed the checks went from about +22R to +0.9R (60 judged, +0.02R each, +-0.34R noise); one at a time
  -7.4R over 28; 51 ideas were "not taken" because price had already run past the most they were worth. No evidence of an edge.
- 2026-11-13: intraday Nifty short straddle (09:20 ATM, per-leg stop +25/30 %, optional move-to-cost, out 15:15) on
  ESTIMATED option prices (Black-76 + intraday VIX; `backend/app/fno_research/straddle.py`), in-sample 2021 to
  2025-02-04 only, no Lab test allowed. The verdict hangs on an unknown, how fast premium melts during the session:
  sellers' best-case clock +Rs 150-250 a trade, a clock fitted to where Nifty's variance falls -Rs 100-125, calendar
  time -Rs 650. Not profitable under all scenarios; expiry-day trades lose in every one. Real bhavcopy closes
  (`straddle_check.py`, 2021 days so far) put weekly ATM IV about 1 point below VIX. Only intraday chain snapshots can settle it.

- 2026-11-13: weekly Nifty iron condor on real end-of-day option prices (NSE bhavcopy, `backend/app/fno_research/`;
  rule fixed in `condor.py`, today's charges and 65 lot for every year, slippage on each leg). In-sample = trades entering
  AND settling before 2025-02-05 (212 weeks, all Thursday expiries). Entering 1 day before expiry made money at all 4
  settings (+0.35% to +0.57% of margin per week, +₹178 to +₹327 per lot), but almost all of it came in 2021-23: 2024 and
  Jan 2025 were about flat, and the worst drawdown was about 60-70% of one week's margin. Entering 2 or 3 days before lost
  at 8 of 8 settings. So the edge is fragile, sensitive to the holding period and may have faded. Tuesday expiries and
  SEBI's Nov 2024 changes are all inside the held-back window. No Lab test spent yet: the user decides
  (`fno_research/lab.py`, scored on % of margin vs cash).

## Strategy research discipline

Since 2026-11-11 the NSE bar store holds Kite history from 2021-01-01 (5m and 15m, Nifty 100 + NIFTY, BANKNIFTY,
INDIAVIX; `backend/app/market/backfill.py`), so the held-back 30% now starts around 2025-02-05. Research before that
date only saw Jul-Oct 2026, which now lies inside the held-back window: say so in write-ups.

Swing (multi-day, delivery) research lives in `backend/app/swing/` on daily bars from 2010 for all NSE stocks, with a
point-in-time "liquid 100" universe (`swing/universe.py`), a fixed held-back cutoff of 2021-10-20 (never move it), and
its own Lab path (`swing/lab.py`, scored in % per trade vs holding the universe). In-sample (2011 to Oct 2021) only
12-1 momentum beat holding the universe (+1.15% per trade, thin evidence); the user chose ONE Lab test of momentum
at its published default in December 2026.

Choose settings only on trades before the held-back cutoff (first 70% of sessions); never look at held-back results while
choosing; then run exactly one Lab test (`backend/app/lab/loop.py`; gold: `backend/app/global_markets/lab.py`, kind "gold", only for a
proposal that makes money on research days) and report its verdict as is. Never tune parameters at
scan time: that fits noise.

## Web UI conventions

- Dark terminal design tokens in `web/src/app/globals.css`; do not use raw zinc / emerald / red classes. Teal = actions,
  green / red = gains and losses only.
- Shared components: `components/ui/kit.tsx` (Page, Panel, Stat, Pnl, RValue, HoldButton, `px()` for prices),
  `ui/feedback.tsx` (toasts, confirm dialogs), `ui/icons.tsx`. Chart colours: `lib/theme.ts`.
- In `globals.css`, `@apply` in a rule with a selector list is silently dropped: write plain CSS there.

## Not done yet

- Real Kite has never been tested (only a fake broker): it needs the user's Kite Connect subscription. The MT5 adapter
  (`global_markets/mt5/`, including the demo routing in `mt5/desk.py`) has only met `tests/fake_mt5.py`: it needs a
  Windows machine and a demo account, and must stay demo-only (both the bridge and `Mt5Broker.connect` refuse real
  accounts) until the lawyer clears live gold. The MT5 route allows no risk override. Docker images are also untested.
