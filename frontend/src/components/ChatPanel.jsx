import { useEffect, useMemo, useRef, useState } from "react";
import { CaretRight, Stop } from "@phosphor-icons/react";
import ClarificationCard from "./ClarificationCard";
import ApprovalCard from "./ApprovalCard";
import Composer from "./Composer";
import Spark from "./Spark";
import AgentBot from "./AgentBot";
import { abortRun } from "../lib/api";
import { RUN_STATUS_LABEL, runStatusColor } from "../lib/constants";
import { isBusy, isWaiting, span } from "../lib/run";
import { buildTurns } from "../lib/transcript";

const TONE = { ok: "var(--state-success)", warn: "var(--state-warning)", bad: "var(--state-error)", dim: "var(--text-muted)" };

function Item({ item }) {
  if (item.type === "tool") {
    return (
      <div className="tool">
        <div className="tool-head">
          <span className="tool-dot" style={{ color: TONE[item.tone] || "var(--text-secondary)" }}>●</span>
          <span className="tool-name">{item.tool}</span><span className="tool-arg">({item.arg})</span>
        </div>
        {item.result && <div className="tool-result"><span className="text-muted-ink">⎿</span>
          <span style={{ color: item.tone === "bad" ? TONE.bad : item.tone === "warn" ? TONE.warn : undefined }}>{item.result}</span></div>}
      </div>
    );
  }
  if (item.type === "note") return <div className="note" style={{ color: TONE[item.tone] || undefined }}>{item.text}</div>;
  return (
    <div className="agent-text">
      <span className="tool-dot" style={{ color: TONE[item.tone] || "var(--text-primary)" }}>●</span>
      <span style={{ color: item.tone === "bad" ? TONE.bad : undefined }}>{item.text}</span>
    </div>
  );
}

/** An agent's turn: one line when finished, every action when open or live. */
function Turn({ turn, label, live }) {
  const [open, setOpen] = useState(live);
  useEffect(() => { if (live) setOpen(true); }, [live]);
  const last = [...turn.items].reverse().find((i) => i.type === "text") || turn.items[turn.items.length - 1];
  return (
    <section className="turn">
      <button type="button" className="turn-head" data-live={live} onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        {live ? <Spark size={12} /> : <span className="text-muted-ink text-[10px] w-3 text-center">●</span>}
        <span className="agent-name truncate">{label || turn.agent}</span>
        <span className="flex-1" />
        <span className="text-[11px] text-muted-ink shrink-0">{live ? "" : span(turn.start, turn.end)}</span>
        <CaretRight size={11} className="text-muted-ink shrink-0 transition-transform" style={{ transform: open ? "rotate(90deg)" : "none" }} />
      </button>
      <div className="turn-body">
        {open ? turn.items.map((it) => <Item key={it.id} item={it} />) : last && <Item item={last} />}
      </div>
    </section>
  );
}

function Working({ run, events, labels }) {
  const [, tick] = useState(0);
  useEffect(() => { const t = setInterval(() => tick((n) => n + 1), 1000); return () => clearInterval(t); }, []);
  const name = Object.entries(run.agents || {}).find(([, a]) => a.status === "running" || a.status === "error")?.[0];
  if (!name) return null;
  const last = [...events].reverse().find((e) => e.agent === name && !/^agent -> /.test(e.message || ""));
  const m = last?.message || "";
  const what = /^llm call/.test(m) ? "thinking" : /^throttle/.test(m) ? "waiting for rate limit" : /^(write|edit) /.test(m) ? "writing" : /^test written|red phase/.test(m) ? "testing" : "working";
  return (
    <div className="working" data-testid="working-indicator">
      <AgentBot size={20} />
      <span className="shimmer">{labels[name] || name} is {what}</span>
      <span className="dots" style={{ color: "var(--accent)" }}><i /><i /><i /></span>
      <span className="text-muted-ink text-[11.5px]">{last ? span(last.ts) : ""}</span>
    </div>
  );
}

/** Final line: outcome, and the reason when it failed. */
function Outcome({ run }) {
  if (!["completed", "failed", "aborted"].includes(run.status)) return null;
  const s = run.summary_report || {};
  const ok = run.status === "completed" && s.outcome === "passed";
  const err = Object.values(run.agents || {}).find((a) => a.status === "error" && a.last_error)?.last_error;
  return (
    <div className="outcome" data-ok={ok} data-testid="workflow-report">
      <div className="font-medium">{ok ? "Done. All tests pass." : run.status === "completed" ? "Finished with accepted failures." : run.status === "aborted" ? "Stopped." : "Failed."}</div>
      {s.tests && <div className="text-[12.5px] text-secondary-ink mt-0.5">{s.tests.passed}/{s.tests.total} tests · {s.tasks?.completed ?? 0} tasks · {s.files_generated ?? 0} files · {s.api_calls?.total ?? 0} calls</div>}
      {run.status === "failed" && err && <div className="text-[12.5px] text-secondary-ink mt-1">{err.replace(/^litellm\.\w+:\s*/, "").slice(0, 220)}</div>}
    </div>
  );
}

/**
 * Right column: the conversation with the agents (Claude Code style), your
 * approvals and answers, and the prompt box.
 */
export default function ChatPanel({ run, events, labels, onStarted, onClose }) {
  const ref = useRef(null);
  const stick = useRef(true);
  const live = isBusy(run);
  const turns = useMemo(() => buildTurns(events), [events]);
  const lastAgent = useMemo(() => [...turns].reverse().find((t) => t.kind === "agent"), [turns]);
  const running = Object.entries(run?.agents || {}).find(([, a]) => a.status === "running")?.[0];

  useEffect(() => { const el = ref.current; if (el && stick.current) el.scrollTop = el.scrollHeight; }, [events.length, run?.status]);

  const onAbort = async () => {
    if (window.confirm("Stop this run? Unapproved changes are discarded.")) await abortRun(run.id);
  };

  return (
    <div className="flex flex-col h-full" data-testid="chat-panel">
      <div className="col-head">
        <span className="font-medium">Chat</span>
        {run && <span className="text-[11.5px]" style={{ color: runStatusColor(run.status) }}>{RUN_STATUS_LABEL[run.status]}</span>}
        <span className="flex-1" />
        {run && (live || isWaiting(run)) && (
          <button type="button" className="stop-btn" onClick={onAbort} data-testid="abort-run-btn"><Stop size={11} weight="fill" /> Stop</button>
        )}
        {onClose && <button type="button" className="icon-btn xl:hidden" onClick={onClose} aria-label="Close chat">×</button>}
      </div>
      <div ref={ref} className="flex-1 overflow-y-auto px-3 py-4 space-y-2.5"
        onScroll={() => { const el = ref.current; if (el) stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80; }}>
        {run ? (
          <>
            <div className="user-msg !text-[13.5px]">{run.spec_input}</div>
            {turns.map((t, i) => (t.kind === "user"
              ? <div key={`u${i}`} className="user-msg user-msg-small">{t.text}</div>
              : <Turn key={`a${i}-${t.start}`} turn={t} label={labels[t.agent]} live={live && t === lastAgent && t.agent === running} />))}
            {live && <Working run={run} events={events} labels={labels} />}
            <ClarificationCard run={run} />
            <ApprovalCard run={run} />
            <Outcome run={run} />
          </>
        ) : <div className="empty-pane">Start a project to chat with the agents</div>}
      </div>
      <div className="p-3 pt-1">
        <Composer locked={!!run && (live || isWaiting(run))} onStarted={onStarted}
          lockReason={isWaiting(run) ? "Waiting for your decision above" : "Agents are working…"} />
      </div>
    </div>
  );
}
