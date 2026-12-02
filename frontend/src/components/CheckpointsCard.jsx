import { useState } from "react";
import { ClockCounterClockwise, ArrowCounterClockwise, Play, Spinner } from "@phosphor-icons/react";
import { rollbackRun } from "../lib/api";

/**
 * Checkpoints & rollback (FR-17).
 * Lists snapshots taken after key stages; "passing" ones were taken while
 * validation was green. Rolling back aborts the run and restores files +
 * state; "restore & resume" continues the pipeline from that point.
 */
export default function CheckpointsCard({ run }) {
  const [busy, setBusy] = useState(null);
  const [message, setMessage] = useState(null);
  const checkpoints = run?.checkpoints || [];
  if (!run) return null;

  const lastPassing = [...checkpoints].reverse().find((c) => c.passing);
  const running = run.status === "running" || run.status === "pending";

  const doRollback = async (cp, resume) => {
    const target = cp ? `${cp.id} (${cp.label})` : "the last passing checkpoint";
    if (!window.confirm(`Abort the run and roll back to ${target}?`)) return;
    setBusy(`${cp?.id || "last"}-${resume}`);
    setMessage(null);
    try {
      const res = await rollbackRun(run.id, cp?.id || null, resume);
      setMessage(`Restored ${res.checkpoint.id}: ${res.restored_files} files restored, ${res.removed_files} removed${resume ? " · resuming" : ""}`);
    } catch (e) {
      setMessage(`× ${e?.response?.data?.detail || e.message}`);
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="surface p-5 rounded-sm fade-in" data-testid="checkpoints-card">
      <div className="flex items-start justify-between mb-3 gap-3">
        <div>
          <div className="overline mb-1 flex items-center gap-1">
            <ClockCounterClockwise size={11} /> checkpoints · rollback
          </div>
          <h3 className="font-heading text-lg font-medium">
            {checkpoints.length} checkpoint(s)
            {run.rolled_back_to && <span className="text-[12px] text-muted-ink"> · rolled back to {run.rolled_back_to}</span>}
          </h3>
        </div>
        {checkpoints.length > 0 && (
          <button type="button" className="btn-secondary" disabled={!!busy}
            onClick={() => doRollback(null, false)} data-testid="rollback-last-passing">
            <ArrowCounterClockwise size={12} />
            {running ? "Abort & roll back to last passing" : "Roll back to last passing"}
          </button>
        )}
      </div>
      {checkpoints.length === 0 ? (
        <p className="text-sm text-muted-ink">Snapshots appear after plan approval, the red test phase, validation, the security audit and release.</p>
      ) : (
        <div className="space-y-1">
          {[...checkpoints].reverse().map((c) => (
            <div key={c.id} className="flex items-center gap-3 py-1.5 border-b text-[12px] font-mono"
              style={{ borderColor: "var(--border)" }} data-testid={`checkpoint-${c.id}`}>
              <span className="w-2 h-2 rounded-full shrink-0"
                style={{ background: c.passing ? "var(--state-success)" : "var(--text-muted)" }} />
              <span className="text-muted-ink w-36 truncate">{c.id}</span>
              <span className="flex-1 text-primary-ink">
                {c.label}
                {lastPassing?.id === c.id && <span style={{ color: "var(--state-success)" }}> · last passing</span>}
              </span>
              <span className="text-muted-ink">{c.files} files · tests {c.tests_passed}/{c.tests_total}</span>
              <span className="text-muted-ink">{new Date(c.created_at).toLocaleTimeString([], { hour12: false })}</span>
              <button type="button" className="btn-secondary" disabled={!!busy} onClick={() => doRollback(c, false)}
                title="Abort and restore this checkpoint">
                {busy === `${c.id}-false` ? <Spinner size={12} className="animate-spin" /> : <ArrowCounterClockwise size={12} />}
              </button>
              <button type="button" className="btn-secondary" disabled={!!busy} onClick={() => doRollback(c, true)}
                title="Restore this checkpoint and resume the pipeline from here">
                {busy === `${c.id}-true` ? <Spinner size={12} className="animate-spin" /> : <Play size={12} />}
              </button>
            </div>
          ))}
        </div>
      )}
      {message && <div className="mt-3 text-xs font-mono text-secondary-ink">{message}</div>}
    </section>
  );
}
