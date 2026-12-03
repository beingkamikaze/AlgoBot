"""/api/nse-agent/...: the NSE agent desk (paper only). Agents never size, approve or place orders: a ticket made here is an
ordinary paper ticket that the risk engine sizes and checks, and you confirm on the page."""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.auth import User, current_user
from app.config import get_settings
from app.core.calendar import market_status
from app.db import DBError, db, eq
from app.nse_agent import desk

router = APIRouter(prefix="/nse-agent", tags=["nse-agent"])


async def _call(fn, *args, **kwargs):
    try:
        return await run_in_threadpool(fn, *args, **kwargs)
    except desk.AgentError as e:
        raise HTTPException(409, str(e))
    except DBError as e:
        msg = str(e)
        if desk.TABLE in msg and ("does not exist" in msg or "schema cache" in msg or "404" in msg):
            msg = "the NSE agent table is missing: run supabase/migrations/0013_nse_agent.sql in the Supabase SQL editor"
        raise HTTPException(503, f"database: {msg}")


def _taken(user_id: str) -> dict:
    mine = db().select("orders", {"user_id": eq(user_id), "mode": eq("paper")}, order="created_at.desc", limit=300)
    return {(o.get("params") or {}).get("idea_id"): o["state"] for o in mine if (o.get("params") or {}).get("idea_id")}


@router.get("")
async def overview(user: User = Depends(current_user)) -> dict:
    """The agent's latest looks (trade ideas and passes), what it is doing now, and its forward record."""
    ideas = await _call(desk.recent)
    taken = await _call(_taken, user.id)
    for r in ideas:
        r["your_ticket"] = taken.get(r["id"])
    now = dt.datetime.now(dt.timezone.utc)
    m = market_status(now)
    s = get_settings()
    st = {k: v for k, v in desk.state.items() if k != "last_facts"}
    if st.get("last_look"):
        st["last_look"] = st["last_look"].isoformat()
    return {"ideas": ideas, "state": st, "record": await _call(desk.record, set(taken)), "market_open": m.is_open,
            "in_hours": desk.in_hours(now), "hours": desk.hours_text(), "underlyings": desk.UNDERLYINGS,
            "enabled": s.nse_agent_enabled, "ai_ready": s.llm_configured, "looks_per_day": s.nse_agent_looks_per_day,
            "paused": desk.control()["paused"], "extra_looks": desk.extra_looks(now), "more_step": desk.MORE_STEP,
            "cooldown_minutes": s.nse_agent_cooldown_minutes, "idea_minutes": desk.IDEA_MINUTES}


@router.get("/ideas/{idea_id}")
async def idea(idea_id: str, user: User = Depends(current_user)) -> dict:
    """One look in full, with the facts the agent was given."""
    got = await _call(desk.get, idea_id)
    if not got:
        raise HTTPException(404, "no such idea")
    return got


class Control(BaseModel):
    action: str = Field(pattern="^(pause|resume|more)$")


@router.post("/control")
async def set_control(body: Control, user: User = Depends(current_user)) -> dict:
    return await _call(desk.set_control, body.action)


@router.post("/look")
async def look(user: User = Depends(current_user)) -> dict:
    """Ask the agent to look now (counts toward today's looks, but is never refused for the allowance)."""
    return {"idea": await _call(desk.think, force=True)}


class TicketBody(BaseModel):
    kind: str = Field(pattern="^(future|option)$")


@router.post("/ideas/{idea_id}/ticket")
async def ticket(idea_id: str, body: TicketBody, user: User = Depends(current_user)) -> dict:
    """A live idea -> a paper ticket for the index future or the ATM option, priced now. It still needs the risk check and
    your confirmation (POST /api/paper/orders/{id}/approve)."""
    return await _call(desk.ticket, user.id, user.email, idea_id, body.kind)
