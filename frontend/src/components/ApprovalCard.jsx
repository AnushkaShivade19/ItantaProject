import { useState } from "react";
import {
  CheckCircle,
  XCircle,
  ArrowClockwise,
  Stop,
  ShieldWarning,
  UserFocus,
  Spinner,
  CaretDown,
  CaretRight,
  ArrowCounterClockwise,
} from "@phosphor-icons/react";
import { decideRun } from "../lib/api";
import { FindingsTable } from "./SecurityCard";

/**
 * Human-in-the-loop checkpoint card.
 *
 * Rendered whenever the run is paused at a checkpoint (`run.pending_approval`):
 *  - plan        → FR-06 approve / reject the implementation plan
 *  - code        → FR-09 review the staged diff before files are written
 *  - escalation  → recovery exhausted: retry with guidance / accept / rollback / abort
 *  - security    → FR-14 unresolved findings: fix / accept risk / rollback / abort
 */

const RISK_COLOR = {
  low: "var(--state-success)",
  medium: "var(--state-warning)",
  high: "var(--state-error)",
};

const extractErrorMessage = (err) =>
  err?.response?.data?.detail || err?.message || "request failed";

/** Coloured unified-diff viewer. */
function DiffView({ diff }) {
  return (
    <pre className="text-[11px] font-mono leading-relaxed overflow-x-auto p-3 rounded-sm max-h-80"
      style={{ background: "var(--surface-elevated)", border: "1px solid var(--border)" }}>
      {(diff || "").split("\n").map((line, i) => {
        let color = "var(--text-secondary)";
        if (line.startsWith("+") && !line.startsWith("+++")) color = "var(--state-success)";
        else if (line.startsWith("-") && !line.startsWith("---")) color = "var(--state-error)";
        else if (line.startsWith("@@")) color = "var(--state-running)";
        return <div key={i} style={{ color }}>{line || " "}</div>;
      })}
    </pre>
  );
}

/** Plan review: ordered tasks with risk, file scope and checkpoint flags. */
function PlanBody({ payload }) {
  const tasks = payload.tasks || [];
  return (
    <div className="space-y-3">
      {payload.summary && <p className="text-[12px] text-secondary-ink">{payload.summary}</p>}
      <div className="overflow-x-auto">
        <table className="w-full text-[12px] font-mono">
          <thead>
            <tr className="text-muted-ink text-left">
              <th className="py-1 pr-2">#</th><th className="pr-2">task</th><th className="pr-2">risk</th>
              <th className="pr-2">files</th><th className="pr-2">checkpoint</th><th>test focus</th>
            </tr>
          </thead>
          <tbody>
            {tasks.map((t) => (
              <tr key={t.id} className="border-t align-top" style={{ borderColor: "var(--border)" }}
                data-testid={`plan-task-${t.id}`}>
                <td className="py-1.5 pr-2 text-muted-ink">{t.order}</td>
                <td className="pr-2 text-primary-ink">
                  <span className="text-muted-ink">{t.id}</span> {t.title}
                  {t.depends_on?.length > 0 && (
                    <div className="text-[10px] text-muted-ink">after {t.depends_on.join(", ")}</div>
                  )}
                </td>
                <td className="pr-2" style={{ color: RISK_COLOR[t.risk_level] }}>{t.risk_level}</td>
                <td className="pr-2">{t.estimated_file_scope}</td>
                <td className="pr-2">{t.checkpoint ? "● yes" : ""}</td>
                <td className="text-secondary-ink">{t.test_focus}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {payload.previous_feedback?.length > 0 && (
        <div className="text-[11px] text-muted-ink">
          Re-plan after feedback: {payload.previous_feedback.join(" | ")}
        </div>
      )}
    </div>
  );
}

/** Code review: reasons, per-file +/- counts, security flags, expandable diffs. */
function CodeBody({ payload }) {
  const [open, setOpen] = useState({});
  const changes = payload.changes || [];
  const totals = payload.totals || {};
  return (
    <div className="space-y-3">
      <ul className="text-[12px] text-secondary-ink list-disc pl-5">
        {(payload.reasons || []).map((r) => <li key={r}>{r}</li>)}
      </ul>
      <div className="text-[11px] font-mono text-muted-ink">
        {totals.files} files · <span style={{ color: "var(--state-success)" }}>+{totals.added}</span>{" "}
        <span style={{ color: "var(--state-error)" }}>−{totals.removed}</span>
        {payload.iteration > 0 && ` · recovery iteration ${payload.iteration}`}
      </div>
      {changes.map((c) => (
        <div key={c.path} className="border rounded-sm" style={{ borderColor: "var(--border)" }}>
          <button type="button" className="w-full flex items-center gap-2 px-3 py-2 text-left text-[12px] font-mono"
            onClick={() => setOpen((o) => ({ ...o, [c.path]: !o[c.path] }))} data-testid={`diff-${c.path}`}>
            {open[c.path] ? <CaretDown size={12} /> : <CaretRight size={12} />}
            <span className="text-muted-ink w-12">{c.action}</span>
            <span className="flex-1 text-primary-ink">{c.path}</span>
            {c.security_flags?.length > 0 && (
              <span className="flex items-center gap-1" style={{ color: "var(--state-error)" }}>
                <ShieldWarning size={12} /> {c.security_flags.map((f) => f.rule).join(", ")}
              </span>
            )}
            <span style={{ color: "var(--state-success)" }}>+{c.added}</span>
            <span style={{ color: "var(--state-error)" }}>−{c.removed}</span>
          </button>
          {open[c.path] && <div className="px-3 pb-3"><DiffView diff={c.diff} /></div>}
        </div>
      ))}
    </div>
  );
}

/** Escalation: why recovery stopped and which tasks still fail. */
function EscalationBody({ payload }) {
  return (
    <div className="space-y-3">
      <p className="text-[12px]" style={{ color: "var(--state-error)" }}>{payload.reason}</p>
      {payload.diagnosis && <p className="text-[12px] text-secondary-ink">Diagnosis: {payload.diagnosis}</p>}
      {(payload.failing_tasks || []).map((t) => (
        <details key={t.id} className="text-[12px] font-mono">
          <summary className="cursor-pointer">
            ✗ {t.id} {t.title} <span className="text-muted-ink">· {t.failure_class}</span>
          </summary>
          <pre className="text-[11px] mt-2 p-2 overflow-x-auto max-h-60 text-secondary-ink"
            style={{ background: "var(--surface-elevated)" }}>{t.output_tail}</pre>
        </details>
      ))}
    </div>
  );
}

const ACTIONS = {
  plan: [
    { decision: "approve", label: "Approve plan", Icon: CheckCircle, primary: true },
    { decision: "reject", label: "Reject & re-plan", Icon: XCircle, needsFeedback: true },
  ],
  code: [
    { decision: "approve", label: "Approve & write files", Icon: CheckCircle, primary: true },
    { decision: "reject", label: "Reject & regenerate", Icon: XCircle, needsFeedback: true },
  ],
  escalation: [
    { decision: "retry", label: "Retry with guidance", Icon: ArrowClockwise, primary: true },
    { decision: "accept", label: "Accept & finish", Icon: CheckCircle },
    { decision: "rollback", label: "Abort & roll back", Icon: ArrowCounterClockwise },
    { decision: "abort", label: "Abort run", Icon: Stop },
  ],
  security: [
    { decision: "fix", label: "Fix with guidance", Icon: ArrowClockwise, primary: true },
    { decision: "accept", label: "Accept risk & release", Icon: CheckCircle },
    { decision: "rollback", label: "Abort & roll back", Icon: ArrowCounterClockwise },
    { decision: "abort", label: "Abort run", Icon: Stop },
  ],
};

const PLACEHOLDER = {
  plan: "Optional feedback (required to reject) — e.g. split auth into its own task",
  code: "Optional feedback (required to reject) — what should change?",
  escalation: "Guidance for the agents — e.g. use an in-memory dict instead of MongoDB",
  security: "Guidance for the fix, or a justification when accepting the risk",
};

/**
 * @param {Object} props
 * @param {Object} props.run - The active run.
 * @param {Function} [props.onDecided] - Called after a decision is accepted.
 */
export default function ApprovalCard({ run, onDecided }) {
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);

  const pa = run?.pending_approval;
  if (!run || run.status !== "awaiting_input" || !pa) return null;
  const kind = pa.kind;
  const payload = pa.payload || {};

  const submit = async (action) => {
    if (action.needsFeedback && !feedback.trim()) {
      setError("please add feedback so the agents know what to change");
      return;
    }
    setBusy(action.decision);
    setError(null);
    try {
      await decideRun(run.id, action.decision, feedback);
      setFeedback("");
      onDecided?.();
    } catch (e) {
      setError(extractErrorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="surface p-5 rounded-sm fade-in" data-testid={`approval-card-${kind}`}
      style={{ borderColor: "rgba(245, 158, 11, 0.5)" }}>
      <div className="flex items-start justify-between mb-3 gap-3">
        <div>
          <div className="overline mb-1 flex items-center gap-1">
            <UserFocus size={11} weight="fill" color="var(--state-warning)" />
            human checkpoint · {kind}
          </div>
          <h3 className="font-heading text-lg font-medium">{pa.title}</h3>
        </div>
        <span className="text-[10px] font-mono text-muted-ink whitespace-nowrap">
          {new Date(pa.requested_at).toLocaleTimeString([], { hour12: false })}
        </span>
      </div>

      {kind === "plan" && <PlanBody payload={payload} />}
      {kind === "code" && <CodeBody payload={payload} />}
      {kind === "escalation" && <EscalationBody payload={payload} />}
      {kind === "security" && (
        <div className="space-y-3">
          <p className="text-[12px]" style={{ color: "var(--state-error)" }}>{payload.reason}</p>
          <FindingsTable findings={payload.findings} />
        </div>
      )}

      <textarea value={feedback} onChange={(e) => setFeedback(e.target.value)} rows={2}
        placeholder={PLACEHOLDER[kind]} className="input-base mt-4 w-full" disabled={!!busy}
        data-testid="approval-feedback" />

      {error && (
        <div className="mt-2 text-xs font-mono" style={{ color: "var(--state-error)" }}>× {error}</div>
      )}

      <div className="flex flex-wrap gap-2 mt-3">
        {(ACTIONS[kind] || []).map((a) => (
          <button key={a.decision} type="button" disabled={!!busy} onClick={() => submit(a)}
            className={a.primary ? "btn-primary" : "btn-secondary"} data-testid={`approval-${a.decision}`}>
            {busy === a.decision ? <Spinner size={14} className="animate-spin" /> : <a.Icon size={14} />}
            {a.label}
          </button>
        ))}
      </div>
    </section>
  );
}
