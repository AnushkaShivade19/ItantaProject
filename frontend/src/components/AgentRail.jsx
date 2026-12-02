import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { ArrowRight } from "@phosphor-icons/react";
import { PHASES, span } from "../lib/run";
import { buildTurns } from "../lib/transcript";
import AgentBot from "./AgentBot";

const COLOR = {
  idle: "var(--border-focus)", skipped: "var(--border-focus)", success: "var(--state-success)",
  running: "var(--state-running)", awaiting: "var(--state-warning)", error: "var(--state-error)",
};
const TONE = { ok: "var(--state-success)", warn: "var(--state-warning)", bad: "var(--state-error)" };

/** Node marker on the vertical line. The busy agent gets the little worker. */
function Marker({ status }) {
  const c = COLOR[status] || COLOR.idle;
  if (status === "running") return <AgentBot size={22} />;
  if (status === "awaiting") return <AgentBot size={22} mood="wait" />;
  if (status === "success") {
    return (
      <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
        <circle cx="9" cy="9" r="7.5" fill="none" stroke={c} strokeWidth="1.5" />
        <path className="check-path" d="M5.6 9.3l2.2 2.2 4.6-4.8" stroke={c} strokeWidth="1.6" fill="none" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    );
  }
  if (status === "error") {
    return (
      <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
        <circle cx="9" cy="9" r="8" fill={c} />
        <path d="M6.3 6.3l5.4 5.4M11.7 6.3l-5.4 5.4" stroke="var(--bg)" strokeWidth="1.7" strokeLinecap="round" />
      </svg>
    );
  }
  return (
    <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
      <circle cx="9" cy="9" r="6.5" fill="var(--pane)" stroke={c} strokeWidth="1.5" strokeDasharray={status === "skipped" ? "2 2.5" : undefined} />
    </svg>
  );
}

/** What the busy agent is doing, from its latest event. */
function doing(events, agent) {
  const last = [...events].reverse().find((e) => e.agent === agent && !/^agent -> /.test(e.message || ""));
  const m = last?.message || "";
  if (/^llm call/.test(m)) return "thinking";
  if (/^throttle/.test(m)) return "waiting on rate limit";
  if (/^test written/.test(m)) return "writing tests";
  if (/^red phase/.test(m)) return "running tests";
  if (/^(write|edit) /.test(m)) return "writing code";
  if (/tests (passed|failed)|^lint|^type check/.test(m)) return "checking";
  return "working";
}

function Action({ item }) {
  if (item.type === "tool") {
    return (
      <div className="mini-tool">
        <span style={{ color: TONE[item.tone] || "var(--text-muted)" }}>●</span>
        <span className="text-primary-ink">{item.tool}</span>
        <span className="truncate text-secondary-ink">{item.arg}</span>
        {item.result && <span className="ml-auto shrink-0" style={{ color: TONE[item.tone] || "var(--text-muted)" }}>{item.result.replace(/ \(test\)$/, "")}</span>}
      </div>
    );
  }
  return <div className="mini-text" style={{ color: TONE[item.tone] || undefined }}>{item.text}</div>;
}

/**
 * Left column: the agents as a vertical graph. A highlight glides to the
 * agent that is working (or waiting for you); that agent shows the little
 * worker and what it is doing. Click any agent to see its actions.
 */
export default function AgentRail({ run, events, pipeline, statuses, selected, onSelect, onOutput }) {
  const label = useMemo(() => Object.fromEntries((pipeline || []).map((n) => [n.name, n.label])), [pipeline]);
  const passes = useMemo(() => {
    const m = {};
    for (const t of buildTurns(events)) if (t.kind === "agent") (m[t.agent] ||= []).push(t);
    return m;
  }, [events]);
  const counted = Object.keys(statuses).filter((n) => n !== "recovery" || statuses[n] !== "idle");
  const done = counted.filter((n) => ["success", "skipped"].includes(statuses[n])).length;
  const active = Object.keys(statuses).find((n) => statuses[n] === "running") || Object.keys(statuses).find((n) => statuses[n] === "awaiting");
  const live = Object.values(statuses).includes("running");

  // The gliding highlight: measure the active row and move one element to it.
  const listRef = useRef(null);
  const rowRefs = useRef({});
  const [cursor, setCursor] = useState(null);
  useLayoutEffect(() => {
    const row = active && rowRefs.current[active];
    const box = listRef.current;
    if (!row || !box) { setCursor(null); return; }
    // Rows sit inside positioned <li>s, so offsetTop is relative to the item; measure against the list.
    setCursor({ top: row.getBoundingClientRect().top - box.getBoundingClientRect().top, height: row.offsetHeight });
  }, [active, selected, events.length]);

  return (
    <div className="flex flex-col h-full" data-testid="agent-rail">
      <div className="col-head">
        <span className="font-medium">Agents</span>
        <span className="flex-1" />
        <span className="text-[12px] text-muted-ink tabular-nums">{done}/{counted.length || 11}</span>
      </div>
      <div className="px-4 pt-1 pb-3 shrink-0">
        <div className="progress-track" data-live={live}>
          <div className="progress-fill" style={{ width: `${counted.length ? (done / counted.length) * 100 : 0}%` }} />
        </div>
      </div>
      <div className="flex-1 overflow-y-auto px-2 pb-4">
        <div ref={listRef} className="relative">
          {cursor && (
            <div className="agent-cursor" data-wait={statuses[active] === "awaiting"}
              style={{ transform: `translateY(${cursor.top}px)`, height: cursor.height }} aria-hidden="true" />
          )}
          {PHASES.map((phase) => (
            <div key={phase.label} className="mb-2">
              <div className="phase-label">{phase.label}</div>
              <ol className="vgraph">
                {phase.agents.map((name) => {
                  const s = statuses[name] || "idle";
                  const a = run?.agents?.[name] || {};
                  const ps = passes[name] || [];
                  const latest = [...ps].reverse().find((p) => p.items.length) || ps[ps.length - 1];
                  // Only passes where the agent actually did something count as re-work (resumes don't).
                  const worked = ps.filter((p) => p.items.some((it) => it.type === "tool")).length;
                  const open = selected === name;
                  return (
                    <li key={name} className="vnode" data-status={s} data-open={open} data-testid={`agent-node-${name}`}>
                      <button ref={(el) => { rowRefs.current[name] = el; }} type="button" className="vnode-row"
                        onClick={() => onSelect(open ? null : name)} aria-expanded={open}>
                        <span className="vnode-marker"><Marker key={s} status={s} /></span>
                        <span className="vnode-text">
                          <span className={`truncate ${s === "idle" ? "text-muted-ink" : "text-primary-ink"}`}>{label[name] || name}</span>
                          {s === "running" && <span className="vnode-doing">{doing(events, name)}<span className="dots"><i /><i /><i /></span></span>}
                          {s === "awaiting" && <span className="vnode-doing" style={{ color: "var(--state-warning)" }}>needs your decision</span>}
                        </span>
                        {worked > 1 && <span className="pass-badge" title={`Ran ${worked} times`}>×{worked}</span>}
                        <span className="flex-1" />
                        <span className="vnode-meta" style={{ color: s === "error" ? COLOR.error : undefined }}>
                          {s === "error" ? "failed" : s === "success" ? span(a.started_at, a.ended_at || a.started_at) : ""}
                        </span>
                      </button>
                      {open && (
                        <div className="vnode-body">
                          {latest?.items?.length ? latest.items.slice(-8).map((it) => <Action key={it.id} item={it} />)
                            : <div className="mini-text text-muted-ink">{name === "recovery" ? "Runs only if checks fail" : "Nothing yet"}</div>}
                          <button type="button" className="link-btn mt-1" onClick={() => onOutput(name)}>Output <ArrowRight size={11} /></button>
                        </div>
                      )}
                    </li>
                  );
                })}
              </ol>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
