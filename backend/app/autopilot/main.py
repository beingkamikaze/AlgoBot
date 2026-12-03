"""The autopilot's own small server, on port 8200, apart from the main backend (8100) so it never slows the app you use.

It runs the autopilot loop and shows what it did: http://localhost:8200 (a page) and /status (JSON). It makes no model calls,
runs no paper loop, no Telegram and no scanners: those stay in the one main backend.
"""

from __future__ import annotations

import html
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from app.autopilot import config, worker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)        # one line per database request every 5 s would fill the log
pilot: worker.Autopilot | None = None
SETUP: dict = {}
PRICES: dict = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pilot
    SETUP.update(await run_in_threadpool(worker.setup))
    PRICES.update(worker.use_own_keys())          # before anything prices: its own keys, never the backend's
    pilot = worker.Autopilot()
    stream = worker.start_stream(pilot)
    pilot.start()
    yield
    pilot.stop()
    if stream:
        stream.stop()


app = FastAPI(title="TradingBot gold autopilot (paper)", lifespan=lifespan)


def _status() -> dict:
    from app.global_markets import paper
    ov = paper.overview(config.user_id())
    trades = ov["trades"]
    net = round(sum(float(t.get("net_pnl") or 0) for t in trades), 2)
    rs = [t["r_multiple"] for t in trades if t.get("r_multiple") is not None]
    decisions = list(pilot.decisions) if pilot else []
    count = {}
    for d in decisions:
        count[d["result"]] = count.get(d["result"], 0) + 1
    return {
        "paused": worker.paused(), "running_since": pilot.started.isoformat() if pilot else None,
        "last_pass": pilot.last_pass if pilot else None, "error": pilot.error if pilot else None,
        "setup": SETUP, "account": ov["account"], "positions": ov["positions"], "orders": ov["orders"],
        "closed_trades": len(trades), "net_usd": net, "net_inr": round(net * config.INR_PER_USD),
        "wins": sum(1 for t in trades if (t.get("net_pnl") or 0) > 0), "total_r": round(sum(rs), 2),
        "prices": _prices(), "decisions_since_start": count, "decisions": decisions[:30], "trades": trades[:30],
    }


def _prices() -> dict:
    from app.global_markets.data import goldstream, twelvedata
    st = goldstream.stream
    return {**PRICES, "twelvedata_calls": twelvedata.calls_by_key(),
            "goldapi": st.status() if st else None}


@app.get("/status")
async def status() -> dict:
    return await run_in_threadpool(_status)


@app.post("/pause")
async def pause() -> dict:
    worker.set_paused(True)
    return {"paused": True}


@app.post("/resume")
async def resume() -> dict:
    worker.set_paused(False)
    return {"paused": False}


@app.get("/", response_class=HTMLResponse)
async def page() -> str:
    s = await run_in_threadpool(_status)
    e = html.escape
    a = s["account"]
    rows = "".join(f"<tr><td>{e(d['at'][11:19])}</td><td>{e(d['side'])}</td><td>{d['seconds_after_idea']} s</td>"
                   f"<td>{e(d['result'])}</td><td>{e(str(d.get('limit') or ''))}</td><td>{e(d.get('why') or '')}</td></tr>"
                   for d in s["decisions"])
    trades = "".join(f"<tr><td>{e(str(t.get('entry_ts', ''))[11:19])}</td><td>{e(t['side'])}</td><td>{t['entry']}</td>"
                     f"<td>{t.get('exit')}</td><td>{e(str(t.get('exit_reason')))}</td><td>{t.get('r_multiple')}</td>"
                     f"<td>{t.get('net_pnl')}</td></tr>" for t in s["trades"])
    pos = "".join(f"<li>{e(p['side'])} {p['lots']} lot at {p['entry']} · stop {p.get('stop')} · target {p.get('target')} · "
                  f"now {p.get('unrealized')}</li>" for p in s["positions"]) or "<li>none</li>"
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="15"><title>Gold autopilot</title>
<style>:root{{color-scheme:dark}}body{{background:#0d0f12;color:#d6dbe1;font:14px system-ui;margin:0;padding:16px}}
h1{{font-size:18px}}table{{border-collapse:collapse;width:100%;margin:8px 0 20px}}td,th{{border-bottom:1px solid #22262c;
padding:5px 8px;text-align:left;font-variant-numeric:tabular-nums}}th{{color:#8a939e;font-weight:500}}.m{{color:#8a939e}}
.k{{display:inline-block;margin-right:22px}}b{{color:#fff}}</style></head><body>
<h1>Gold autopilot · paper {"· <b>PAUSED</b>" if s["paused"] else ""}</h1>
<p class="m">Confirms every gold agent idea that passes the checks, on its own paper account (never the override). No model
calls: it reads the main agent's ideas. Rs {config.CAPITAL_INR:,} = ${config.capital_usd():,.2f} at Rs {config.INR_PER_USD:g}/$,
leverage 1:{config.leverage():g} (margin only, no margin calls). Refreshes every 15 s.</p>
<p><span class="k">Capital <b>${a['capital']:,.2f}</b></span><span class="k">Net <b>${s['net_usd']:+,.2f}</b>
(Rs {s['net_inr']:+,})</span><span class="k">Closed <b>{s['closed_trades']}</b> ({s['wins']} won)</span>
<span class="k">Total <b>{s['total_r']:+.2f}R</b></span><span class="k">Today <b>${a['realized_today']:+,.2f}</b></span></p>
<p class="m">Prices: Twelve Data {e(s['prices'].get('twelvedata', ''))}
({', '.join(f"{c['calls']} calls today" + (' (out)' if c['out'] else '') for c in s['prices']['twelvedata_calls']) or 'no key'})
· GoldAPI {e(s['prices'].get('goldapi') and s['prices']['goldapi'].get('status') or 'not set up')}</p>
<p class="m">Last pass {e(str(s['last_pass'])[11:19])} UTC{(' · error: ' + e(s['error'])) if s['error'] else ''}</p>
<h3>Open</h3><ul>{pos}</ul>
<h3>What it did with each idea</h3><table><tr><th>When (UTC)</th><th>Side</th><th>After the idea</th><th>Result</th>
<th>Limit</th><th>Why</th></tr>{rows or '<tr><td colspan=6 class=m>no ideas since it started</td></tr>'}</table>
<h3>Closed trades</h3><table><tr><th>Entry (UTC)</th><th>Side</th><th>Entry</th><th>Exit</th><th>Reason</th><th>R</th>
<th>Net $</th></tr>{trades or '<tr><td colspan=7 class=m>none yet</td></tr>'}</table></body></html>"""
