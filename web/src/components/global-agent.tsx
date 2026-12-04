"use client";

import type { Session } from "@supabase/supabase-js";
import { useCallback, useEffect, useRef, useState } from "react";

import { confirmedToast, Ticket } from "@/components/global-paper";
import { TelegramPanel } from "@/components/telegram-panel";
import { useFeedback } from "@/components/ui/feedback";
import { IconSparkle } from "@/components/ui/icons";
import {
  Badge, Empty, Notice, PageHeader, PageLoading, Panel, RValue, Side, SignInRequired, SkeletonRows, Stat, StatStrip, StateBadge, px,
} from "@/components/ui/kit";
import { api, type AgentDesk, type AgentGroup, type AgentIdea, type GlobalOrder } from "@/lib/api";
import { supabase } from "@/lib/supabase";

const time = (iso: string) =>
  new Date(iso).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false });
const day = (iso: string) =>
  new Date(iso).toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short" });

const REVIEW_TONE = { ok: "up", caution: "warn", reject: "down" } as const;

function Outcome({ o }: { o: AgentIdea["outcome"] }) {
  if (!o) return <span className="text-xs text-muted">Result: still running</span>;
  if (o.status !== "done") return <span className="text-xs text-muted">Result: {o.note ?? o.status}</span>;
  return (
    <span className="text-xs text-muted">
      If taken: {o.reason} at {px(o.exit ?? null)} → <RValue v={o.r ?? null} />
    </span>
  );
}

/** A live idea if entered at the price right now, on the agent's own stop and target (backend `paper.idea_now`). */
type IdeaNow = {
  price: number; price_age_seconds: number | null; entry: number; reward_risk: number | null; reward_risk_seen: number | null;
  max_entry: number; worth_it: boolean; min_reward_risk: number; limit?: number; lots?: number; loss_at_stop?: number; gain_at_target?: number;
  failed?: string | null; too_close?: boolean; stop_distance?: number; min_stop_distance?: number | null;
  planned?: "stop" | "limit"; trigger?: number; distance?: number; reached?: boolean;
  blackout?: string | null;
};

function PlannedNow({ n, side }: { n: IdeaNow; side: string }) {
  const ask = side === "buy" ? "ask" : "bid";
  const how = n.planned === "stop" ? (side === "buy" ? "rises to" : "falls to") : (side === "buy" ? "dips to" : "rises to");
  return (
    <div className={`flex flex-wrap items-baseline gap-x-4 gap-y-1 border-b border-line px-3 py-2 text-[12.5px] ${n.worth_it ? "" : "bg-warn/5"}`}>
      <span className="text-muted">Planned entry: <span className="text-fg">{side} only if price {how} <span className="num">{px(n.trigger!)}</span></span></span>
      <span className="text-muted">{ask} now <span className="num text-fg">{px(n.entry)}</span>, <span className="num">{px(n.distance ?? 0)}</span> away
        {n.price_age_seconds != null && <span className="text-2xs text-subtle"> ({n.price_age_seconds}s old)</span>}</span>
      <span className="text-muted">reward : risk there <span className="num text-fg">{n.reward_risk ?? "–"}</span></span>
      {n.worth_it && n.lots ? (
        <span className="text-muted">{n.lots} lots · lose <span className="num font-semibold text-down">${n.loss_at_stop?.toFixed(2)}</span> /
          make <span className="num font-semibold text-up">${n.gain_at_target?.toFixed(2)}</span> if it fills there</span>
      ) : null}
      <span className={`basis-full text-2xs ${n.worth_it ? "text-subtle" : "text-warn"}`}>
        {n.blackout ? `Refused for now: ${n.blackout}.`
          : n.failed ? `Already failed: ${n.failed}. The idea is over.`
          : n.reached ? `Price already reached ${px(n.trigger!)}: the planned order is no longer needed, and entering now would be a late entry.`
          : `The ticket is a ${n.planned} order: you confirm it now, and it fills only if price gets there within 60 minutes. The delay before you can click stops mattering.`}
      </span>
    </div>
  );
}

function EnterNow({ n, side }: { n: IdeaNow; side: string }) {
  if (n.planned) return <PlannedNow n={n} side={side} />;
  const ask = side === "buy" ? "ask" : "bid";
  const most = side === "buy" ? "the most you can pay" : "the least you can sell at";
  return (
    <div className={`flex flex-wrap items-baseline gap-x-4 gap-y-1 border-b border-line px-3 py-2 text-[12.5px] ${n.worth_it ? "" : "bg-warn/5"}`}>
      <span className="text-muted">If you enter now: <span className="num text-fg">{ask} {px(n.entry)}</span>
        {n.price_age_seconds != null && <span className="text-2xs text-subtle"> ({n.price_age_seconds}s old)</span>}</span>
      <span className="text-muted">reward : risk <span className={`num font-semibold ${n.worth_it ? "text-fg" : "text-warn"}`}>{n.reward_risk ?? "–"}</span>
        {n.reward_risk_seen != null && <span className="text-2xs text-subtle"> (was {n.reward_risk_seen})</span>}</span>
      <span className="text-muted">{most}: <span className="num text-fg">{px(n.max_entry)}</span></span>
      {n.worth_it && n.lots ? (
        <span className="text-muted">{n.lots} lots · lose <span className="num font-semibold text-down">${n.loss_at_stop?.toFixed(2)}</span> /
          make <span className="num font-semibold text-up">${n.gain_at_target?.toFixed(2)}</span> at a {px(n.limit!)} limit</span>
      ) : null}
      <span className={`basis-full text-2xs ${n.worth_it ? "text-subtle" : "text-warn"}`}>
        {n.blackout
          ? `Refused for now: ${n.blackout}.`
          : n.failed
          ? `Already failed: ${n.failed}. The idea is over; wait for a new one.`
          : n.too_close
            ? `Too close to the stop: ${px(n.stop_distance ?? 0)} away, inside ordinary noise (the agent's own nearest stop is ${px(n.min_stop_distance ?? 0)}). The big reward : risk here is only because the risk is tiny.`
            : n.worth_it
              ? `Still worth it on the agent's own stop and target. The ticket's limit stops at ${px(n.max_entry)}, so a late fill never pays less than ${n.min_reward_risk} times the risk.`
              : `No longer worth it: past ${px(n.max_entry)} the target pays less than ${n.min_reward_risk} times the risk to the agent's stop. Wait for a dip back, or for a new idea.`}
      </span>
    </div>
  );
}

function IdeaCard({ idea, now, enterNow, onTicket }: { idea: AgentIdea; now: number; enterNow?: IdeaNow | null; onTicket: (i: AgentIdea) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const p = idea.proposal;
  const live = idea.state === "new" && !!idea.expires_at && new Date(idea.expires_at).getTime() > now;
  const r = idea.review;
  return (
    <div className="overflow-hidden rounded-md border border-line-strong bg-canvas">
      <div className="flex flex-wrap items-center gap-2 border-b border-line px-3 py-2">
        {idea.side && <Side side={idea.side} />}
        <span className="text-[14px] font-semibold capitalize">{idea.setup ?? "idea"}</span>
        {p.plan?.entry_type && p.plan.trigger != null && (
          <Badge tone="info">{idea.side} {p.plan.entry_type} at {px(p.plan.trigger)}</Badge>
        )}
        <span className="text-xs text-muted">{day(idea.created_at)} {time(idea.created_at)} IST · {idea.price_source === "futures" ? "GC=F, about 10 min late" : "spot"}</span>
        <span className="ml-auto flex items-center gap-2">
          {!!idea.rules_agree?.length && <span title={idea.rules_agree.join("; ")}><Badge tone="info">{idea.rules_agree.length === 1 ? "a rule agrees" : `${idea.rules_agree.length} rules agree`}</Badge></span>}
          {!!idea.rules_conflict?.length && <span title={idea.rules_conflict.join("; ")}><Badge tone="warn">{idea.rules_conflict.length === 1 ? "a rule disagrees" : `${idea.rules_conflict.length} rules disagree`}</Badge></span>}
          {idea.your_ticket && <StateBadge state={idea.your_ticket} />}
          {idea.state === "vetoed" ? <Badge tone="down">Turned down</Badge>
            : live ? <Badge tone="info">open until {time(idea.expires_at!)}</Badge> : <Badge>expired</Badge>}
        </span>
      </div>
      {!!idea.rules_conflict?.length && (
        <p className="border-b border-line bg-warn/5 px-3 py-1.5 text-xs text-warn">
          Within 30 minutes, a rule signal called the other side: {idea.rules_conflict.join("; ")}.
          The market has no clear direction; waiting is often the better choice.
        </p>
      )}
      {p.plan && (
        <dl className="grid grid-cols-4 divide-x divide-line border-b border-line">
          {([["Price seen", px(p.plan.entry), ""], ["Stop", px(p.plan.stop), "text-down"], ["Target", px(p.plan.target), "text-up"],
            ["Reward : risk", p.plan.reward_risk ? `${p.plan.reward_risk} : 1` : "–", ""]] as const).map(([k, v, ink]) => (
            <div key={k} className="px-3 py-2"><dt className="eyebrow">{k}</dt><dd className={`num mt-0.5 text-[14px] ${ink}`}>{v}</dd></div>
          ))}
        </dl>
      )}
      {idea.estimate && (
        <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 border-b border-line px-3 py-2 text-[12.5px]">
          {idea.estimate.lots > 0 ? (
            <>
              <span className="text-muted">At the price seen: <span className="num text-fg">{idea.estimate.lots} lots</span></span>
              <span className="text-muted">lose <span className="num font-semibold text-down">${idea.estimate.loss_at_stop?.toFixed(2)}</span> at the stop</span>
              <span className="text-muted">make <span className="num font-semibold text-up">${idea.estimate.gain_at_target?.toFixed(2)}</span> at the target</span>
              <span className="text-2xs text-subtle">after costs, sized from your ${idea.estimate.max_loss_limit} max loss; the ticket prices it again</span>
            </>
          ) : <span className="text-warn">{idea.estimate.note}</span>}
          {idea.estimate.window_note && <span className="basis-full text-2xs text-warn">Asian session: {idea.estimate.window_note}.</span>}
        </div>
      )}
      {live && enterNow && idea.side && <EnterNow n={enterNow} side={idea.side} />}
      <div className="space-y-2 px-3 py-2.5 text-[12.5px]">
        <p className="text-xs text-muted">Looked because: {idea.triggers.join("; ")}</p>
        <ul className="list-disc space-y-0.5 pl-4 text-fg">{p.why.map((w) => <li key={w}>{w}</li>)}</ul>
        {p.wrong_if && <p className="text-muted">Wrong if: {p.wrong_if}</p>}
        {r.verdict && (
          <div className="rounded border border-line px-2.5 py-2">
            <p className="flex items-center gap-2">
              <Badge tone={REVIEW_TONE[r.verdict]}>{r.by === "rules" ? "App checks" : "Reviewer"}: {r.verdict}</Badge>
              <span className="text-muted">{r.summary}</span>
            </p>
            {!!r.concerns?.length && <ul className="mt-1 list-disc pl-4 text-muted">{r.concerns.map((c) => <li key={c}>{c}</li>)}</ul>}
          </div>
        )}
        <Outcome o={idea.outcome} />
      </div>
      {idea.state !== "vetoed" && (
        <div className="flex items-center gap-2 border-t border-line px-3 py-2.5">
          <button className="btn btn-primary" disabled={!live || busy || !!idea.your_ticket || enterNow?.worth_it === false}
            onClick={async () => { setBusy(true); await onTicket(idea); setBusy(false); }}>
            {busy ? "Making ticket…" : idea.your_ticket ? "Ticket made" : "Make paper ticket"}
          </button>
          <span className="text-xs text-muted">Priced now, with the limit no further than the agent&apos;s levels allow, and sized by the risk check. You still confirm it.</span>
        </div>
      )}
    </div>
  );
}

type MissedGroup = { ideas: number; judged: number; would_have_won: number; would_have_lost: number; r_missed: number; r_avoided: number; net_r: number };
type Missed = {
  since: string; ideas: number; taken: MissedGroup; missed: MissedGroup; note: string;
  reasons: (MissedGroup & { id: string; label: string; delay: string })[];
  delays: { idea_to_ticket_min: number | null; ticket_to_confirm_min: number | null; agent_thinking_min: number };
};

/** Ideas that passed the checks but were not taken, by why, and what they would have done (3 Dec 2026). */
function MissedPanel({ refreshKey }: { refreshKey: string }) {
  const [m, setM] = useState<Missed | null>(null);
  useEffect(() => { api<Missed>("/global/agent/missed").then(setM).catch(() => setM(null)); }, [refreshKey]);
  if (!m) return null;
  const r = (x: number) => `${x >= 0 ? "+" : ""}${x.toFixed(2)}R`;
  return (
    <Panel title="Missed ideas">
      <p className="mb-2 text-xs text-muted">
        Of {m.ideas} ideas that passed the checks since {m.since}, you took {m.taken.ideas} and missed {m.missed.ideas}.
        Missed: <span className="text-up">{m.missed.would_have_won} would have won ({r(m.missed.r_missed)})</span>,{" "}
        <span className="text-down">{m.missed.would_have_lost} would have lost ({r(-m.missed.r_avoided)})</span>, net <span className="num text-fg">{r(m.missed.net_r)}</span>.
        The ones you took: net <span className="num text-fg">{r(m.taken.net_r)}</span> at their own prices.
      </p>
      <table className="w-full text-[12px]">
        <thead><tr className="text-left text-2xs text-subtle"><th className="py-1 font-normal">Why not taken</th><th className="r font-normal">Ideas</th><th className="r font-normal">Won</th><th className="r font-normal">Lost</th><th className="r font-normal">Net</th></tr></thead>
        <tbody className="divide-y divide-line">
          {m.reasons.map((x) => (
            <tr key={x.id}>
              <td className="py-1.5 pr-2"><span className="text-fg">{x.label}</span><span className="block text-2xs text-subtle">delay: {x.delay}</span></td>
              <td className="num r">{x.ideas}</td><td className="num r text-up">{x.would_have_won}</td><td className="num r text-down">{x.would_have_lost}</td>
              <td className="num r">{x.judged ? r(x.net_r) : "–"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-2 text-xs text-muted">
        Typical delays: the agent thinks about {m.delays.agent_thinking_min} min; you make the ticket {m.delays.idea_to_ticket_min ?? "–"} min after an idea appears and confirm {m.delays.ticket_to_confirm_min ?? "–"} min later (medians).
      </p>
      <p className="mt-1 text-2xs text-subtle">{m.note}</p>
    </Panel>
  );
}

function PassRow({ idea }: { idea: AgentIdea }) {
  return (
    <li className="flex gap-3 border-b border-line py-2 text-[12.5px] last:border-0">
      <span className="num shrink-0 text-muted">{time(idea.created_at)}</span>
      <span className="min-w-0">
        <span className="text-fg">No trade.</span> <span className="text-muted">{idea.proposal.pass_reason}</span>
        <span className="block text-xs text-subtle">Looked because: {idea.triggers.join("; ")}</span>
      </span>
    </li>
  );
}

function Group({ label, g }: { label: string; g: AgentGroup }) {
  return (
    <div className="flex items-baseline justify-between gap-3 border-b border-line py-1.5 text-[12.5px] last:border-0">
      <span className="text-muted">{label}</span>
      <span className="num text-right">
        {g.judged ? <><RValue v={g.avg_r ?? null} /> <span className="text-xs text-muted">avg · {g.judged} judged · {Math.round((g.win_rate ?? 0) * 100)}% won</span></>
          : <span className="text-xs text-muted">{g.ideas} ideas, none judged yet</span>}
      </span>
    </div>
  );
}

/** A short two-note chime and a marked tab title for a new trade idea. Browsers allow the sound only after you have clicked
 *  somewhere on the page once; the title mark always works. */
function announceIdea() {
  if (!document.title.startsWith("● New gold idea · ")) document.title = `● New gold idea · ${document.title}`;
  try {
    const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    const ctx = new Ctx();
    [880, 1320].forEach((hz, i) => {
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.frequency.value = hz;
      g.gain.setValueAtTime(0.0001, ctx.currentTime + i * 0.18);
      g.gain.exponentialRampToValueAtTime(0.2, ctx.currentTime + i * 0.18 + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + i * 0.18 + 0.16);
      o.connect(g).connect(ctx.destination);
      o.start(ctx.currentTime + i * 0.18); o.stop(ctx.currentTime + i * 0.18 + 0.17);
    });
    setTimeout(() => ctx.close(), 600);
  } catch { /* no sound: the title mark still shows */ }
}

export function GlobalAgentView() {
  const sb = supabase();
  const { toast } = useFeedback();
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [data, setData] = useState<AgentDesk | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [ticket, setTicket] = useState<GlobalOrder | null>(null);
  const [now, setNow] = useState(0);
  const [asking, setAsking] = useState(false);
  const [showPasses, setShowPasses] = useState(false);

  useEffect(() => {
    if (!sb) return;
    sb.auth.getSession().then(({ data }) => setSession(data.session));
  }, [sb]);

  const load = useCallback(() => api<AgentDesk>("/global/agent").then((d) => { setData(d); setNow(Date.now()); setError(null); }).catch((e: Error) => setError(e.message)), []);
  // a cheap check every 5 s reloads the page as soon as the agent stores a look (it used to wait for a 20-second reload),
  // and a new trade idea chimes and marks the tab, so the minutes after it appears are not spent unnoticed (3 Dec 2026)
  const lastSeen = useRef<string | null>(null);
  const [ideasNow, setIdeasNow] = useState<Record<string, IdeaNow | null>>({});
  useEffect(() => {
    if (!session) return;
    load();
    const full = setInterval(load, 30_000);
    const quick = setInterval(() => {
      api<{ latest: { id: string; kind: string; state: string } | null; now?: Record<string, IdeaNow | null> }>("/global/agent/latest").then(({ latest, now: n }) => {
        setIdeasNow(n ?? {});
        if (!latest) return;
        const first = lastSeen.current === null;
        if (latest.id === lastSeen.current) return;
        lastSeen.current = latest.id;
        if (first) return;
        load();
        if (latest.kind === "trade" && latest.state === "new") announceIdea();
      }).catch(() => {});
    }, 5_000);
    const seen = () => { if (!document.hidden) document.title = document.title.replace(/^● New gold idea · /, ""); };
    document.addEventListener("visibilitychange", seen);
    window.addEventListener("focus", seen);
    return () => {
      clearInterval(full); clearInterval(quick);
      document.removeEventListener("visibilitychange", seen); window.removeEventListener("focus", seen);
    };
  }, [session, load]);

  if (session === undefined) return <PageLoading />;
  if (!session) return <SignInRequired what="the XAUUSD agent" />;

  async function makeTicket(i: AgentIdea) {
    try {
      setTicket(await api<GlobalOrder>(`/global/agent/ideas/${i.id}/ticket`, { method: "POST" }));
      await load();
    } catch (e) {
      toast("error", "Could not make the ticket", (e as Error).message);
    }
  }

  async function setControl(action: "pause" | "resume" | "more") {
    setAsking(true);
    try {
      await api("/global/agent/control", { method: "POST", body: { action } });
      toast("success", action === "pause" ? "Agent paused" : action === "resume" ? "Agent watching again" : `${data?.more_step ?? 4} more looks for now`,
        action === "pause" ? "No automatic looks until you resume. Ask the agent now still works." : undefined);
      await load();
    } catch (e) {
      toast("error", "Could not change the agent", (e as Error).message);
    } finally {
      setAsking(false);
    }
  }

  async function askNow() {
    setAsking(true);
    try {
      const r = await api<{ idea: AgentIdea | null }>("/global/agent/look", { method: "POST" });
      toast("success", r.idea?.kind === "trade" ? (r.idea.state === "vetoed" ? "Idea turned down by the checks" : "New trade idea") : "The agent passed",
        r.idea?.kind === "pass" ? r.idea.proposal.pass_reason : undefined);
      await load();
    } catch (e) {
      toast("error", "The agent could not look", (e as Error).message);
    } finally {
      setAsking(false);
    }
  }

  const trades = data?.ideas.filter((i) => i.kind === "trade") ?? [];
  const passes = data?.ideas.filter((i) => i.kind === "pass") ?? [];
  const st = data?.state;
  return (
    <>
      <PageHeader
        title="XAUUSD agent"
        subtitle="GPT-5 watches live gold, looks when something happens, and proposes a trade or passes. A second agent argues against each idea. You decide."
        actions={data && (
          <div className="flex items-center gap-2">
            <Badge tone={data.market_open ? "up" : "neutral"}>{data.market_open ? (data.paused ? "Paused by you" : data.part ? { asia: "Asian hours: watching", main: "Main window: watching", late: "Late hours: watching" }[data.part] : "Market open: not watching") : "Market closed"}</Badge>
            <button className="btn" disabled={asking || !data.enabled} onClick={() => setControl(data.paused ? "resume" : "pause")}
              title={data.paused ? "Start automatic looks again" : "Stop automatic looks; Ask the agent now still works"}>
              {data.paused ? "Resume watching" : "Pause watching"}
            </button>
            <button className="btn" disabled={asking || !data.part || !data.enabled} onClick={() => setControl("more")}
              title="More automatic looks for the part of today you are in (Asian, main or late hours)">+{data.more_step} looks</button>
            <button className="btn btn-primary" disabled={asking || !data.market_open || !data.ai_ready || !data.enabled} onClick={askNow}
              title="One look right now: works even when the looks are used up or the agent is paused">
              {asking ? "Looking…" : "Ask the agent now"}
            </button>
          </div>
        )}
      />
      {error && <Notice tone="error" title="Could not load the agent">{error}</Notice>}
      <Notice tone="warn" title="Untested ideas, paper only">
        The agent makes trades up from the live market, so there is no backtest behind them, and there cannot be one: GPT-5 has read about
        past gold prices. Every idea grades low. Its only evidence is the track record on this page, and nothing it does is used to tune the
        tested strategies. Nothing trades by itself: an idea becomes a ticket only when you ask, and the ticket needs your confirmation.
      </Notice>
      {data && !data.ai_ready && <Notice tone="warn" title="No language model set up">Add the Azure OpenAI keys to backend/.env to switch the agent on.</Notice>}
      {data && !data.enabled && <Notice tone="warn" title="The agent is off">GLOBAL_AGENT_ENABLED is false in backend/.env.</Notice>}
      {st?.error && <Notice tone="warn" title="The agent's last look failed">{st.error}</Notice>}

      <div className="mt-4">
        <StatStrip cols={4}>
          <Stat label="Agent" value={<span className="text-[14px]">{st?.status ?? "–"}</span>} loading={!data} />
          <Stat label={data?.part === "asia" ? "Asian looks" : data?.part === "late" ? "Late looks" : "Looks today"} value={data ? `${st?.looks_today ?? 0} of ${(data.part === "asia" ? data.asia_looks : data.part === "late" ? data.late_looks : data.looks_per_day) + (data.extra_looks ?? 0)}` : "–"}
            sub={data && (data.paused ? "paused by you" : `${data.extra_looks ? `incl. ${data.extra_looks} extra you added · ` : ""}at most one every ${data.cooldown_minutes} min`)} loading={!data} />
          <Stat label="Last look" value={st?.last_look ? `${time(st.last_look)} IST` : "–"} loading={!data} />
          <Stat label="Ideas so far, average if taken" value={data?.record.all.judged ? <RValue v={data.record.all.avg_r ?? null} /> : "–"}
            sub={data && `${data.record.all.ideas} trade ideas from ${data.record.looks} looks`} loading={!data} />
        </StatStrip>
      </div>

      <div className="mt-4 grid gap-4 xl:grid-cols-12">
        <div className="flex min-w-0 flex-col gap-4 xl:col-span-8">
          {ticket && (
            <Panel title="Confirm the paper ticket">
              <Ticket order={ticket} onDone={(o) => { setTicket(o && o.state === "proposed" ? o : null); { const msg = confirmedToast(o); if (msg) toast("success", msg[0], `${msg[1]} Follow it on the XAUUSD paper page.`); } load(); }} />
            </Panel>
          )}
          <Panel title="Trade ideas">
            {!data ? <SkeletonRows rows={3} /> : !trades.length ? (
              <Empty title="No trade ideas yet" icon={<IconSparkle size={16} />}>
                The agent watches from {data.hours} (in winter: from 04:30 IST to 02:30 IST the next morning). The Asian hours before 08:00 London
                and the late hours after 11:00 New York each have their own small allowance of looks. It looks when price crosses a
                key level, a big bar prints, a trend turns, a session opens, a headline lands or a US release comes out, and at least once an hour.
                Passing is its normal answer. Each idea lasts {data.idea_minutes} minutes.
              </Empty>
            ) : (
              <div className="space-y-3">{trades.map((i) => <IdeaCard key={i.id} idea={i} now={now} enterNow={ideasNow[i.id]} onTicket={makeTicket} />)}</div>
            )}
          </Panel>
          <Panel title={`Passes (${passes.length})`} actions={!!passes.length && (
            <button className="btn btn-ghost" onClick={() => setShowPasses((v) => !v)}>{showPasses ? "Hide" : "Show"}</button>
          )}>
            {!passes.length ? <p className="text-[12.5px] text-muted">None yet.</p>
              : showPasses ? <ul>{passes.map((i) => <PassRow key={i.id} idea={i} />)}</ul>
              : <p className="text-[12.5px] text-muted">Latest, {time(passes[0].created_at)} IST: {passes[0].proposal.pass_reason}</p>}
          </Panel>
        </div>
        <div className="flex min-w-0 flex-col gap-4 xl:col-span-4">
          <TelegramPanel />
          {data?.schedule && <SchedulePanel schedule={data.schedule} />}
          <Panel title="Track record">
            {!data ? <SkeletonRows rows={4} /> : (
              <>
                <Group label="All trade ideas" g={data.record.all} />
                <Group label="Passed the checks" g={data.record.passed_checks} />
                {data.record.one_at_a_time && <Group label="One at a time" g={data.record.one_at_a_time} />}
                <Group label="Turned down" g={data.record.vetoed} />
                <Group label="You made a ticket" g={data.record.you_took} />
                <p className="mt-2 text-xs text-muted">{data.record.note}</p>
              </>
            )}
          </Panel>
          <MissedPanel refreshKey={data?.ideas[0]?.id ?? ""} />
          <Panel title="How it works">
            <ol className="list-decimal space-y-1 pl-4 text-[12.5px] text-muted">
              <li><span className="text-fg">Watcher</span> (code) measures levels, trends, the typical move, US releases and headlines from closed bars.</li>
              <li><span className="text-fg">Strategist</span> (GPT-5) proposes one trade with a stop where the idea is wrong, or passes.</li>
              <li><span className="text-fg">App checks</span> (code): stop on the right side, 0.8 to 4 typical moves away; reward at least 1.5 times risk; no made-up numbers.</li>
              <li><span className="text-fg">Reviewer</span> (GPT-5) argues against it and can turn it down. It cannot approve.</li>
              <li><span className="text-fg">You</span> make a ticket; the risk check sizes it from your max loss; you confirm.</li>
              <li><span className="text-fg">Scorekeeper</span> works out how every idea would have ended, taken or not.</li>
            </ol>
          </Panel>
        </div>
      </div>
    </>
  );
}

const RATING: Record<string, { label: string; tone: "up" | "info" | "neutral" | "warn" }> = {
  busiest: { label: "busiest", tone: "up" }, good: { label: "good", tone: "info" }, steady: { label: "steady", tone: "neutral" },
  quiet: { label: "quiet", tone: "neutral" }, avoid: { label: "avoid", tone: "warn" },
};

/** When gold moves during its trading day, in IST: measured once on research days, pinned to the driving market's clock. */
function SchedulePanel({ schedule }: { schedule: NonNullable<AgentDesk["schedule"]> }) {
  return (
    <Panel title="When gold moves (IST)" flush>
      <ul className="divide-y divide-line text-[12.5px]">
        {schedule.parts.map((p) => (
          <li key={p.name} className={`flex items-start gap-3 px-4 py-2 ${p.now ? "bg-accent/10" : ""}`}>
            <span className="num w-[92px] shrink-0 text-muted">{p.start_ist}–{p.end_ist}</span>
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-fg">{p.name}</span>
                <Badge tone={RATING[p.rating].tone}>{RATING[p.rating].label}</Badge>
                <span className="num text-xs text-muted">{p.movement} movement</span>
                {p.now && <Badge tone="accent">now</Badge>}
              </div>
              <p className="text-xs text-muted">{p.note}</p>
            </div>
          </li>
        ))}
      </ul>
      <p className="px-4 py-3 text-xs text-subtle">{schedule.source}</p>
    </Panel>
  );
}
