# XAUUSD plan of action

Draft 2, 7 November 2026. XAUUSD is the focus and gets its own separate setup, built to take other global instruments later.
MCX gold is parked until XAUUSD is working. Legal questions are with your lawyer. Nothing here is built yet.

The house rules stay: paper first, every signal says why, nothing trades without your confirmation.

---

## 0. The short version

- **Separate setup:** a new `backend/app/global_markets/` package with its own pages, tables and strategies. The NSE code is
  left alone, so NSE cannot break because of this work. Only pure maths is shared.
- **In dollars, around the clock:** a USD paper account, trading in lots and ounces, with a clock that follows London and New
  York time, including daylight saving.
- **Its own strategies:** built for gold's sessions, not copied from NSE.
- **Better history is possible:** real spot data with bid and ask from Dukascopy, if a slow download holds up (section 2).
- **An honest expectation:** every NSE strategy lost after charges, and that says nothing about gold either way. Gold signals
  grade **low** until gold's own evidence says otherwise, using the same confidence rule. "Nothing passes" is a likely first result.

---

## 1. What XAUUSD looks like (measured today)

| | Measured | From |
| --- | --- | --- |
| Price | about $4,075 an ounce | `GC=F`, 7 Nov |
| Median day's range | 1.97 % (about $80); one day in ten above 3.11 % | `GC=F`, 61 sessions |
| Median 5-minute true range | 0.092 % (about $3.75) | `GC=F` |
| Busiest hours (IST) | 18:00 to 21:00, peak at 19:00 | `GC=F` volume |
| Spread, London and New York hours | about $0.55 to $0.60 | Dukascopy, **only 2 days** (1–2 Oct) |
| Spread, Asian hours | about $0.68 to $0.75 | same |
| Spread, around the daily close | median $0.73, one minute in ten above $0.94 | same |

`GC=F` is the futures price, used here only for the shape of the day.

### Costs and sizing

The ₹2,000 per trade NSE limit is about **$20** at today's USD/INR of 93.9. One 0.01 lot is usually 1 ounce, so $1 of movement
is $1 per 0.01 lot.

| Stop | Why that size | Size for $20 risk | Spread cost in R (at $0.60) |
| --- | --- | --- | --- |
| $7.50 | 2 × median 5-minute range | 0.02 lot (2 oz) | 0.08R |
| $14 | 2 × the 19:00 IST range | 0.01 lot (1 oz) | 0.04R |

That compares with 0.13R to 0.22R for a Nifty lot, so gold is cheaper on paper. Three cautions: the spread is from only 2 days of
one provider and your broker's will differ; any commission comes on top; and **slippage and spreads around news are not included**.

---

## 2. Data: the main decision

| Need | Source | Status |
| --- | --- | --- |
| **History for research** | Dukascopy free 1-minute bid and ask candles | Works one file at a time, about 1 to 2 minutes a day of history with its 503 errors and waits. The first 5 days match `GC=F` (5-minute moves correlate 0.996, steady gap about $9.45). Years of history are still unproven |
| History fallback | `GC=F` on Yahoo: 5-minute for 60 days, hourly for 2 years | Works, but it is futures, not spot |
| **Live prices for paper** | Twelve Data XAU/USD | API answers and needs a key. Free tier is reported as 8 calls a minute and 800 a day, possibly delayed. Not tested |
| Live fallback | `GC=F`, shown clearly as futures | Works, and sits at a different price level from spot |
| Not available | Yahoo `XAUUSD=X` and `XAU=X`; Stooq | Both Yahoo symbols return "not found"; Stooq's page was gone |
| Later | Your broker's own prices | These are what you would actually trade on |

**Plan:** a slow, polite Dukascopy download that runs in the background, resumes where it stopped and keeps everything in the
local bar store. It is an unofficial source, so check their terms before relying on it. If it will not hold up, research falls
back to `GC=F` and slower strategies, because 61 sessions is too few to judge a 5-minute strategy.

800 calls a day allows about one price check every 2 minutes around the clock, or every minute during London and New York only.
That is fine for 5-minute signals, but paper fills would be approximate.

---

## 3. The separate setup

```
backend/app/global_markets/
  instruments.py   XAUUSD: 100 oz a lot, 0.01 lot minimum, $0.01 tick. Add a new instrument here
  clock.py         open Sun 18:00 to Fri 17:00 New York, 1-hour daily break, sessions, holidays
  data/            Dukascopy backfill, Twelve Data live, Yahoo fallback, bar store
  costs.py         spread, commission, overnight swap
  strategies/      gold's own strategies
  backtest.py      bid/ask fills, next-bar entries, stop before target
  risk.py          limits in dollars
  paper.py         USD account, orders, fills, daily rollover
  signals.py       "why this trade" cards
  api.py           /api/global/...
```

**Shared without changes:** `indicators/core.py`, `core/manage.py` (stop rules), `domain/signal.py`, the AI client and number check,
and the Lab's pass rule. The report is the package's own `report.py`, because `backtest/metrics.py` loads NSE's clock; it uses the
same pass gates, and a test keeps them equal. **Small additions outside the package:** one router and one loop in `main.py`, and
a nav group in `app-shell.tsx`.

**Database:** migration `0006_global_markets.sql`, safe to re-run, with new tables for account, limits, orders and trades. No
existing table changes. Bars stay in local files.

**Web:** a new **Global** group: Chart, Signals, Backtests, Paper. Prices and P&L in dollars, time shown in IST with the session
name, using the existing design tokens.

### Starting settings

Set now from volume and time of day, **not from results**. All are changeable.

| Setting | Value | In IST today |
| --- | --- | --- |
| Paper capital | $10,000 (about the same as your ₹10 lakh) | |
| Max loss per trade / day / month | $20 / $60 / $300 (your NSE limits converted) | |
| Trades a day, losses in a row | 5, 3 (same as NSE) | |
| Entries from | 08:00 London | 13:30 |
| Last entry | 11:00 New York | 21:30 |
| Flat by | 13:00 New York | 23:30 |
| Overnight holding | None at first, so no swap or weekend gaps | |
| Daily limits reset | 17:00 New York | 03:30 |

Rules are set in London and New York time so a backtest means the same thing all year. IST times shift by an hour when those
clocks change, at different dates.

---

## 4. Strategies

Rules are written and fixed **before any result is seen**. Choose on the first 70 % of sessions, never look at the last 30 %
while choosing, then one Lab test each, verdict reported as is.

| Strategy | Idea | Why gold |
| --- | --- | --- |
| Asian range breakout | Mark the range of the quiet Asian hours, trade a close beyond it after London opens | Asian hours are quiet, then activity picks up |
| New York open range | First 30 minutes from the COMEX open at 08:20 New York, trade a close beyond it | The busiest hour of the day |
| Failed break of yesterday's high or low | Price breaks the level, then closes back inside: trade back into the range | Tests whether breaks of obvious levels tend to fail |

**Fixed on 7 Nov 2026, before any strategy ran:** all three target 2R. The two breakouts use a stop 2 × ATR(14) from the close; the
failed break's stop is 0.5 × ATR beyond the failed move. Research days are 4 Jan 2021 to 5 Feb 2025, and **held-back days start on 6 Feb
2025** (`research_window.py`, 70 % of the 1,510 sessions). Recent `GC=F` data falls in the held-back days and moves almost exactly with
spot, so it is not used for strategy results either.

**Daily trend, held overnight (30 Nov 2026, research only, `global_markets/daily_trend.py`).** Dukascopy daily bid and ask from 2003
(`data/daily.py`; Sunday's evening joined to Monday, spreads floored at $0.50) and an overnight swap of the Fed Funds rate plus 2.5 % a
year for a long, 2.5 % minus it for a short and never a credit (`data/rates.py`). Research days only: 2003 to 5 Feb 2025. A grid of 12
published rules fixed before the first run: Donchian 20/10 and 55/20 (2 ATR stop), close above the 200-day average, 50/200 cross,
12- and 3-month time-series momentum, each long only and long and short. Measured with $10,000 of gold whenever a rule is in, against
always holding $10,000 (from Dec 2003): **always long made 4.9 % a year (Sharpe 0.37, worst fall 51 %); no rule beat it.** Long-only
rules made 1.0 to 3.7 % a year (Sharpe 0.15 to 0.32) with smaller worst falls for the Donchian ones (27 to 29 %); every long-and-short
version did worse, four of six losing money: shorting gold in its 2003-2025 rise did not pay. Sized at $100 risk a trade, long-only
rules show +0.29R to +2.0R a trade, but that is gold's own rise, not timing. The swap matters as much as the rule: it took about 5
points a year off holding gold this way, about $9,100 on 28 ounces held since 2003. No Lab test spent: nothing beat the benchmark.

**Macro filters on the three intraday strategies (30 Nov 2026, research only, `global_markets/macro_filter.py`).** FRED daily series
(`data/fred.py`): the 10-year real yield (DFII10), the 10-year yield (DGS10) and the Fed's broad dollar index (DTWEXBGS), using only
values dated two days before each trade. Four filters fixed before the first run, applied to the strategies' research trades as they
are: buys only while real yields fell over 20 published days (sells only while they rose), the same with the dollar, both together,
and gold's own 12-month trend. **All 12 filtered versions still lose after costs.** The dollar filter helped a little in two
(Asian breakout -0.30R to -0.23R a trade, New York open range -0.057R to -0.040R, and hurt the failed break, -0.056R to -0.080R); the others
were mixed; nothing reached zero. The same series now go to the gold agent as background facts (`facts.macro`, refreshed twice a day).

**Volatility, positioning and fund-flow filters (30 Nov 2026, research only, `global_markets/positioning_filter.py`).** Data
(`data/positioning.py`): CBOE's gold volatility index GVZ (FRED, from 2008), the CFTC's weekly managed-money positions in COMEX gold
(from 2010, used only from the day after each Friday release) and GLD's tonnes of gold (SPDR, from 2004). Four filters fixed before
the first run on the three strategies' research trades: GVZ rising over 5 days, GVZ above its 1-year median, no buys when speculators
are in the top 20 % of 3 years (no sells in the bottom 20 %), and buys only while GLD's holdings grew over 20 days (sells while they
shrank). **All 12 filtered versions still lose after costs.** Closest: the Asian breakout when volatility is high (-0.30R to
-0.16R a trade) and the failed break with fund flows (-0.07R to -0.02R); rising volatility made all three worse. The same series now
go to the gold agent as background facts (`facts.positioning`).

**Volume (30 Nov 2026, research only, `global_markets/volume_filter.py`).** Relative tick volume of each trade's 5-minute signal bar
against the same slot on the previous 20 trading days, fixed before the first run. High volume (1.5x or more) did not help: the Asian
breakout was worse (-0.37R a trade against -0.30R for all), the other two about the same; quiet bars about the same too. No live spot
volume exists in our feeds, and this gives no reason to pay for one.

**Patterns for the agent (30 Nov 2026, `global_markets/patterns.py`).** Code measures swing highs and lows (2 bars each side) and the
15-minute structure, inside/engulfing/pin/doji candles on closed bars, the next London gold fix and the distance to the nearest swing
levels, and the agent gets them as facts in place of reading raw bars. They describe the chart; none is tested as an edge.

**News tagged by meaning (30 Nov 2026, `global_markets/news_tags.py`).** GPT-5 tags each new headline once from its title: gold up,
down or unclear, the drivers named, and Fed speakers. The agent gets the tags and a 6-hour count; only meaningful headlines trigger a
look. There is no archive of timed headlines for the research days, so this cannot be backtested: context only, never a rule.

**Six more strategies (30 Nov 2026, `global_markets/strategies/more.py`, settings fixed before any ran).** Giving gold a library like
NSE's, and testing the two ideas in the user's ChatGPT plan. Research days, real bid and ask, costs (trades, result a trade):
EMA trend pullback 1h/15m/5m (ChatGPT's main idea) 1,276, -0.16R; liquidity sweep with the 4-hour trend (ChatGPT's second idea)
252, -0.09R; Supertrend flip 960, -0.09R; previous-day high/low breakout 364, -0.23R; Asian range fade 431, -0.22R; VWAP pullback on
tick volume (research only, no live volume) 1,451, -0.19R. **All nine gold strategies lose after costs.** Six of the nine are about
flat or slightly positive before costs; spread and slippage turn every one negative. The sweep's sell side alone made +0.14R a trade
on a handful of trades: noticed after the fact, not a planned test, so not evidence. The scanner runs all but the VWAP pullback,
each graded low, and ranks signals like NSE (open first, confidence, agreement between strategies within 30 minutes, conflicts).

**The gold Lab (1 Dec 2026, `global_markets/lab.py`).** The one held-back test for gold, as a Lab proposal of kind "gold" on the Lab page,
sharing the month's rising bar. Fixed before any held-back result: a test is earned only by a positive result on research days (30+
trades); trades from 6 Feb 2025 decide it; a strategy as it is against not trading, a change against the original; the Lab's own
verdict rules (`app/lab/verdict.py`, the NSE maths moved to a module with no NSE imports). An approved pass joins the scanner, graded
on its held-back record. On 1 Dec 2026 none of the nine strategies has earned a test.

**Limits from the user's ChatGPT plan (1 Dec 2026, `global_markets/risk.py`, migration 0012).** Weekly loss limit ($120), no
entries 15 minutes either side of a high-level US release, none in the first 15 minutes after the reopen, 2 losses in a row and 3
trades a day. Still open from that plan: sizing (0.25 % of Rs 50,000 is below one 0.01 lot on a normal stop), a spread filter
(needs MT5's real spread), a volatility-spike filter, walk-forward testing and 8-12 weeks of demo forward testing.

**Exit on "thesis broken" vs hold (1 Dec 2026, research only, `global_markets/thesis_exit.py`).** The monitor's own rule, fixed
before the run: out at the next minute's open after the first closed 5-minute bar back on the wrong side of the broken level while
the trade is losing. Research days, same trades both ways: New York open range -0.070R holding against -0.114R exiting (it fired on
644 of 996 trades: 449 would have hit the stop anyway, saving about 0.5R each, but 78 would have hit the 2R target and 117 the time
exit, giving up about 1.4R each); Asian breakout -0.296R against -0.244R (a little better, still losing); failed break -0.071R
against -0.103R. A thesis break is common and many trades recover: exiting on it does not help in general.

**Four documented ideas (1 Dec 2026, `global_markets/strategies/proven.py`, settings fixed before any ran).** Research days, real bid
and ask, costs: Asian-hours drift (long 18:15 to 02:45 New York) 835 trades, -0.02R a trade (+$302 before costs, $532 of costs: the
drift is there but smaller than the spread and slippage); fade of the CPI / jobs-report spike (release days from the BLS archives) 62
trades, -0.14R (about flat in dollars; too few trades to judge); NR7 or inside-day breakout (Crabel) 91 trades, -0.06R; fade of the
move into the London PM fix 402 trades, -0.18R. All lose after costs; none has earned a Lab test. All four are scanned live, graded
low. Each strategy may now carry its own trading hours (`Strategy.window`).

**Supply and demand zones (1 Dec 2026, `global_markets/patterns.py`).** Measured by code on closed 15-minute bars over about two days:
a base of 1 to 3 indecision candles (body at most half the range) left by a strong candle (range 1.5 ATR or more, body 60 % or more)
closing beyond it; demand if it left up, supply if down; touches counted, dropped once a bar closes through it. The first draft (base
bars under 0.5 ATR) found no zones on gold, so the common candle-body definition replaced it. The agent gets the nearest zones as
facts and the monitor shows them; they are a description of the chart, not a tested rule.

**Opening drive at the 18:00 New York reopen (30 Nov 2026, research only, `global_markets/asia_open.py`).** Asked after a $45 rally in
the first half hour of Monday 30 Nov. Research days only (918 sessions with a clean open, 182 Mondays, Jul 2021 to 5 Feb 2025), real
bid and ask, $0.10 slippage, sized to $20 at the stop. A grid of 16 settings fixed before the first run: first 30 or 60 minutes, a
drive of 1.5 or 2 times the usual, Mondays or every day, with the drive (momentum: stop at the range's far end, 2R target) or against
it (fade: target the open). Out by 02:30 New York. **All 16 lose after costs.** Momentum: -0.12R to -0.41R a trade, win rates 24 to
36 %. Fade (added after a first look, so weaker evidence): -0.02R to -0.39R; its best (Mondays, 30 minutes, 2x) is flat, +$26 over 88
trades and -0.5R in 2022. Even the biggest drives (4 to 6 times usual) are a coin flip afterwards. On the raw numbers, a big first
30 to 60 minutes was followed by more of the same only 33 to 49 % of the time. No Lab test spent: nothing to test.

The first versions have no filters. Possible later filters are gold volatility `^GVZ`, dollar index `DX-Y.NYB` and session. A fixed
no-entry window around US CPI, jobs and Fed releases comes with the macro calendar in X6; it is set once and never tuned, and adding it
makes a new strategy version.

---

## 5. Phases

| Phase | Work | Done when |
| --- | --- | --- |
| **X0. Your inputs** | Twelve Data key typed into `backend/.env`; your broker choice if you have one | Live prices answer |
| **X1. Foundation (done 7 Nov 2026)** | Package, instrument, clock with tests for daylight saving, Sunday open and daily break | Clock tests pass; all NSE tests still pass |
| **X2. Data and chart (built 7 Nov 2026; long history still downloading, Twelve Data untested)** | Backfill, live feed, fallback, Global chart page | Chart matches a second source; history depth known and reported |
| **X3. Costs and backtester (done 7 Nov 2026)** | Bid/ask fills, spread by hour, slippage, Friday and holiday handling | Known hand-worked trades match; future-data test passes |
| **X4. Strategies and first result (built 7 Nov 2026; first result 8 Nov on 150 research days: nothing passes)** | The three strategies, first 70 % only | Report published as it comes out |
| **X5. Risk and paper (built 9 Nov 2026; checked on Supabase 10 Nov up to expiry; a live fill and exit still to watch)** | Migration, USD account, tickets, confirm step, kill switch, loop | Replayed session runs end to end; test rows removed |
| **X6. Signals and AI (built 10 Nov 2026; live scanner added at your request, needs migration 0008)** | Why cards, news and macro calendar, post-mortems, reviews with no NSE language | A paper trade gets a correct card and post-mortem |
| **X6b. Agent (built 22 Nov 2026, your choice; paper only, needs migration 0009)** | GPT-5 strategist and reviewer on live gold, code checks, ideas become tickets you confirm, a forward track record | Ideas appear with reasons; a ticket from one is sized by the risk check and needs your confirmation |
| **X6c. Telegram approval (built 23 Nov 2026; paper only, needs migration 0010 and a bot token)** | Ideas and tickets on your phone with buttons, two taps to confirm, fills and exits sent, one linked private chat | A tap from your chat confirms a paper ticket after a fresh risk check; taps from other chats do nothing |
| **X7a. MT5 adapter (built 25 Nov 2026 against a fake MT5; demo only)** | Windows bridge + app client/broker, tested end to end with a fake terminal | Connects to a demo account and shows its spread; places, finds, closes and reconciles demo orders. Live use waits for the legal answer |
| **X7b. MT5 demo routing (built 25 Nov 2026 against the fake MT5; needs migration 0011)** | Confirmed tickets can go to the MT5 demo account; a sync records broker fills and exits; reconcile; same limits and kill switch | A confirmed ticket fills at the demo broker and its exit, profit and charges match the terminal |
| **X7. Lab** | One test per strategy on the held-back 30 %. The monthly test count stays shared with NSE, so the bar keeps rising | Verdicts recorded, failures too |
| **X8. Live (your choice of broker)** | Broker adapter behind the same interface as Kite: PASS, your confirmation, stop at the broker, reconciliation, kill switch | Fake-broker tests pass, then a smallest-size real order, when you choose |

X1 to X3 need nothing from you except the key, and `GC=F` can stand in until it arrives.

**Broker note for X8:** this choice shapes the work. MT5's official Python package runs on Windows only, so a Mac would need a
Windows server; a REST or cTrader API would not. I have not checked which brokers accept your account, so tell me when you and
your lawyer have chosen one.

---

## 6. Risks that are special to XAUUSD

- **News jumps:** CPI, jobs and Fed releases can jump past a stop, so the loss can exceed the planned $20.
- **Your broker's prices are its own:** spreads, spikes and stop fills differ from any data feed. Backtest and paper results are
  only an estimate until compared with the broker's feed.
- **Leverage:** CFD brokers offer very high leverage. The app sizes from max loss only and caps capital in use.
- **Long hours:** the backend must be running through 23:30 IST, so your Mac must stay awake or paper exits are missed. A small
  server fixes this, and it matters much more once real money is involved.
- **Late-night decisions:** the journal shows results by hour so this cost is visible.

## 7. MCX gold, later

Parked; nothing here depends on it. Notes for when it returns: GOLDM is 100 g and GOLDTEN 10 g (broker summaries, not MCX's own
specs), Zerodha squares off MCX intraday positions 10 minutes before the close, and it would be priced in rupees through Kite.

## Sources

- Twelve Data free tier (secondary, not their own pricing page): [CodeWords](https://www.codewords.ai/blog/twelve-data-api),
  [LobeHub listing](https://lobehub.com/mcp/sherajdev-twelvedata-mcp-server)
- Measured today by direct requests: Yahoo `GC=F`, `^GVZ`, `DX-Y.NYB`, `USDINR=X`; Dukascopy `XAUUSD` 1-minute bid and ask.
