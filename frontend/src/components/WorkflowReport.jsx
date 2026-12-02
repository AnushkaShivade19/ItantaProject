import { ChartBar } from "@phosphor-icons/react";

/**
 * Workflow summary report (NFR-06): tasks completed / skipped, files
 * generated, tests passed / failed, total API calls, human interventions.
 * Rendered once the Release stage (or a failure / abort) has produced
 * `run.summary_report`.
 */

function Stat({ label, value, color }) {
  return (
    <div className="p-3 rounded-sm" style={{ background: "var(--surface-elevated)", border: "1px solid var(--border)" }}>
      <div className="overline mb-1">{label}</div>
      <div className="font-heading text-xl" style={{ color: color || "var(--text-primary)" }}>{value}</div>
    </div>
  );
}

export default function WorkflowReport({ run }) {
  const s = run?.summary_report;
  if (!s) return null;
  const { tasks, tests, api_calls: api, guardrails } = s;
  const ok = s.outcome === "passed";
  return (
    <section className="surface p-5 rounded-sm fade-in" data-testid="workflow-report">
      <div className="flex items-start justify-between mb-4">
        <div>
          <div className="overline mb-1 flex items-center gap-1">
            <ChartBar size={11} /> workflow summary
          </div>
          <h3 className="font-heading text-lg font-medium">
            {s.project_name || "Run"} ·{" "}
            <span style={{ color: ok ? "var(--state-success)" : "var(--state-warning)" }}>{s.outcome}</span>
          </h3>
        </div>
        <span className="text-[10px] font-mono text-muted-ink">{s.duration_seconds ?? "—"} s</span>
      </div>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
        <Stat label="tasks completed" value={`${tasks.completed}/${tasks.total}`} color="var(--state-success)" />
        <Stat label="tasks failed / skipped" value={`${tasks.failed} / ${tasks.skipped}`}
          color={tasks.failed ? "var(--state-error)" : undefined} />
        <Stat label="files generated" value={s.files_generated} />
        <Stat label="tests passed / failed" value={`${tests.passed} / ${tests.failed}`}
          color={tests.failed ? "var(--state-error)" : "var(--state-success)"} />
        <Stat label="pass rate" value={`${tests.pass_rate}%`} />
        <Stat label="TDD red verified" value={tests.tdd_red_phase_verified} />
        <Stat label="API calls" value={`${api.total}${api.failed ? ` (${api.failed} failed)` : ""}`} />
        <Stat label="human interventions" value={s.human_interventions} />
        <Stat label="recovery loops" value={s.recovery_loops} />
        <Stat label="tokens" value={(api.prompt_tokens + api.completion_tokens).toLocaleString()} />
        <Stat label="guardrail blocks" value={guardrails.violations_blocked} />
        <Stat label="security flags" value={guardrails.security_flags}
          color={guardrails.security_flags ? "var(--state-warning)" : undefined} />
        {s.security_audit && (
          <Stat label="audit fixed / open / accepted"
            value={`${s.security_audit.fixed} / ${s.security_audit.open} / ${s.security_audit.accepted_risk}`}
            color={s.security_audit.open ? "var(--state-error)" : "var(--state-success)"} />
        )}
        {s.checkpoints && (
          <Stat label="checkpoints (passing)" value={`${s.checkpoints.total} (${s.checkpoints.passing})`} />
        )}
      </div>
      <p className="text-[11px] font-mono text-muted-ink mt-3">
        Artifacts: docs/specification.(json|yaml|md) · implementation_plan · security_report · summary_report · activity_log.jsonl
      </p>
    </section>
  );
}
