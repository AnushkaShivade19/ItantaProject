import { ShieldCheck, ShieldWarning } from "@phosphor-icons/react";

/**
 * Security audit report (FR-14): every finding with severity, source
 * (static rule / AI audit) and how it was resolved.
 */

export const SEVERITY_COLOR = {
  critical: "var(--state-error)",
  high: "var(--state-error)",
  medium: "var(--state-warning)",
  low: "var(--text-secondary)",
};

const STATUS_COLOR = {
  fixed: "var(--state-success)",
  accepted_risk: "var(--state-warning)",
  fix_requested: "var(--state-running)",
  open: "var(--state-error)",
};

/** Table of findings — reused by the security checkpoint card. */
export function FindingsTable({ findings }) {
  if (!findings?.length) return null;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-[12px] font-mono">
        <thead>
          <tr className="text-muted-ink text-left">
            <th className="py-1 pr-2">severity</th><th className="pr-2">location</th>
            <th className="pr-2">issue</th><th className="pr-2">source</th><th>resolution</th>
          </tr>
        </thead>
        <tbody>
          {findings.map((f) => (
            <tr key={f.id || `${f.file}-${f.title}`} className="border-t align-top"
              style={{ borderColor: "var(--border)" }} data-testid={`finding-${f.id}`}>
              <td className="py-1.5 pr-2" style={{ color: SEVERITY_COLOR[f.severity] }}>{f.severity}</td>
              <td className="pr-2 text-secondary-ink">{f.file}{f.line ? `:${f.line}` : ""}</td>
              <td className="pr-2">
                <div className="text-primary-ink">{f.title}</div>
                {f.description && <div className="text-[11px] text-muted-ink mt-0.5">{f.description}</div>}
                {f.recommendation && <div className="text-[11px] text-secondary-ink mt-0.5">fix: {f.recommendation}</div>}
              </td>
              <td className="pr-2 text-muted-ink">{f.source}</td>
              <td>
                {f.status && <span style={{ color: STATUS_COLOR[f.status] }}>{f.status}</span>}
                {f.resolution && <div className="text-[11px] text-muted-ink">{f.resolution}</div>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function SecurityCard({ run }) {
  const report = run?.security_report;
  const findings = run?.security_findings || [];
  const clean = report && findings.every((f) => f.status === "fixed");
  const Icon = clean ? ShieldCheck : ShieldWarning;
  return (
    <section className="surface p-5 rounded-sm fade-in border border-[var(--border)]" data-testid="security-card">
      <div className="flex items-start justify-between mb-4">
        <div>
          <div className="overline mb-1 flex items-center gap-1">
            <Icon size={12} color={clean ? "var(--state-success)" : "var(--state-warning)"} />
            security audit · static rules + AI review
          </div>
          <h3 className="font-heading text-lg font-medium">Security Audit Report</h3>
        </div>
        {report && (
          <div className="text-[11px] font-mono text-muted-ink text-right">
            fixed {report.totals.fixed} · open {report.totals.open} · accepted {report.totals.accepted_risk}
            <div>fix loops {report.fix_loops}</div>
          </div>
        )}
      </div>
      {!report && findings.length === 0 ? (
        <div className="text-muted-ink text-sm p-4 text-center border border-dashed rounded-sm"
          style={{ borderColor: "var(--border)" }}>
          The audit runs once validation is green, before release.
        </div>
      ) : findings.length === 0 ? (
        <p className="text-sm" style={{ color: "var(--state-success)" }}>No security findings.</p>
      ) : (
        <FindingsTable findings={findings} />
      )}
    </section>
  );
}
