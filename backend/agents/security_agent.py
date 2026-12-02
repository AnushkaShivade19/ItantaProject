"""
Security Auditor Agent — AI-powered security audit pass (FR-14).

Runs after validation is green (i.e. once the modules are complete) and
before release. Two complementary layers:

1. **Static scan** — the deterministic regex rules from
   ``guardrails.security_patterns`` over every non-test source file
   (eval/exec, shell execution, unsafe deserialization, SQL built with
   string formatting, hard-coded secrets, destructive file operations).
2. **LLM audit** — code is batched per task/module and reviewed for
   injection vulnerabilities, authentication / authorisation flaws and
   logic errors that regexes cannot see.

Resolution of every finding is tracked (``docs/security_report.{json,md}``):

=================  ==========================================================
status             meaning
=================  ==========================================================
open               found, below ``block_severity`` → reported only
fix_requested      blocking → affected tasks sent back to the coder
fixed              previously reported, no longer found on re-audit
accepted_risk      a human accepted it at the security checkpoint
=================  ==========================================================

Blocking findings trigger an automatic fix loop (``security.max_fix_loops``);
when that budget is spent a human checkpoint (``kind=security``) opens.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from core.guardrails import is_test_path
from core.state_manager import AgentStatus
from core.workspace import DOCS_DIRNAME, Workspace

from .base_agent import BaseAgent

SYSTEM_PROMPT = """You are a senior application-security auditor (OWASP Top 10).
Review the given source files for REAL, exploitable problems only:
- injection (SQL/NoSQL/command/template/path traversal)
- authentication & authorisation flaws (missing auth checks, broken RBAC,
  weak JWT handling, plaintext or weakly hashed passwords, missing token expiry)
- sensitive data exposure (secrets in code, leaking internals in errors)
- logic errors with security impact (unchecked input, race conditions, IDOR)

Return ONLY this JSON object:
{
  "findings": [
    {
      "file": "<relative path>",
      "line": <int or null>,
      "category": "injection | auth | data_exposure | logic | config | other",
      "severity": "critical | high | medium | low",
      "title": "<short title>",
      "description": "<what is wrong and how it can be exploited>",
      "recommendation": "<concrete fix>"
    }
  ]
}
Rules: do NOT report style issues or theoretical problems without an attack path.
Return {"findings": []} when the code is clean.
"""

SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}
SOURCE_EXTS = (".py", ".js", ".jsx", ".ts", ".tsx")


def _fingerprint(f: dict[str, Any]) -> str:
    key = f"{f.get('file')}|{f.get('category')}|{f.get('rule') or f.get('title', '')[:40].lower()}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


class SecurityAuditAgent(BaseAgent):
    """Static + LLM security audit with tracked resolutions."""

    name = "security_audit"

    async def execute(self, run_id: str, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        """
        Audit the project and decide: release, fix loop, or human checkpoint.

        Args:
            run_id (str): The run ID.

        Returns:
            dict[str, Any]: ``{"action": "pass" | "fix" | "escalate", ...}``.
        """
        run = self.state.get(run_id)
        cfg = self.config.get("security", {}) or {}
        self.state.update_run(run_id, security_fix_pending=False)
        if not cfg.get("enabled", True):
            return {"action": "pass", "summary": "security audit disabled"}

        ws = Workspace(run_id)
        sources = [f for f in ws.list_files() if f.endswith(SOURCE_EXTS) and not is_test_path(f)]
        found: list[dict[str, Any]] = []
        if cfg.get("static_scan", True):
            found += self._static_scan(ws, sources)
        if cfg.get("llm_audit", True) and sources:
            found += await self._llm_audit(run_id, run, ws, sources, int(cfg.get("max_chars_per_batch", 12000)))

        block_rank = SEVERITY_RANK.get(str(cfg.get("block_severity", "high")).lower(), 3)
        findings = self._reconcile(run, found, block_rank)
        blocking = [f for f in findings if f["status"] in {"open", "fix_requested"} and f["blocking"]]
        self.state.update_run(run_id, security_findings=findings)

        if not blocking:
            report = self._write_report(run_id, findings)
            summary = f"security: {report['totals']['found_now']} finding(s) · 0 blocking · {report['totals']['fixed']} fixed"
            self.log(run_id, summary, level="success")
            return {"action": "pass", "summary": summary}

        max_loops = int(cfg.get("max_fix_loops", 2))
        if run.security_fix_loops < max_loops:
            return self._request_fix(run_id, run, blocking, max_loops)
        return self._escalate(run_id, run, blocking, findings)

    # ------------------------------------------------------------------ scanning
    def _static_scan(self, ws: Workspace, sources: list[str]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for rel in sources:
            for flag in self.guardrails.scan_security(rel, ws.read(rel) or ""):
                out.append({
                    "file": rel, "line": flag.get("line"), "category": "static",
                    "rule": flag.get("rule"), "severity": flag.get("severity", "medium"),
                    "title": flag.get("detail") or flag.get("rule"),
                    "description": f"Pattern '{flag.get('match')}' matched rule {flag.get('rule')}.",
                    "recommendation": "Remove or justify the security-sensitive construct.",
                    "source": "static",
                })
        return out

    async def _llm_audit(self, run_id: str, run: Any, ws: Workspace, sources: list[str],
                         max_chars: int) -> list[dict[str, Any]]:
        batches: list[dict[str, str]] = [{}]
        size = 0
        for rel in sources:
            content = (ws.read(rel) or "")[:max_chars]
            if size + len(content) > max_chars and batches[-1]:
                batches.append({})
                size = 0
            batches[-1][rel] = content
            size += len(content)
        spec = self.spec_context(run)
        out: list[dict[str, Any]] = []
        for files in batches:
            if not files:
                continue
            result = await self.call_groq_json(
                run_id=run_id, system_prompt=SYSTEM_PROMPT,
                user_prompt="Audit these files.\n\n```json\n"
                            + json.dumps({"project": spec, "files": files}, indent=2) + "\n```",
            )
            for f in result.get("findings", []) or []:
                if not isinstance(f, dict) or not f.get("file"):
                    continue
                sev = str(f.get("severity", "medium")).lower()
                out.append({
                    "file": str(f.get("file")), "line": f.get("line"),
                    "category": str(f.get("category", "other")), "rule": None,
                    "severity": sev if sev in SEVERITY_RANK else "medium",
                    "title": str(f.get("title", "security issue")),
                    "description": str(f.get("description", "")),
                    "recommendation": str(f.get("recommendation", "")),
                    "source": "llm",
                })
        return out

    # ------------------------------------------------------------------ resolution
    def _reconcile(self, run: Any, found: list[dict[str, Any]], block_rank: int) -> list[dict[str, Any]]:
        """Merge new findings with previous ones and assign resolution status."""
        prev = {f["id"]: f for f in run.security_findings}
        now: dict[str, dict[str, Any]] = {}
        ts = datetime.now(timezone.utc).isoformat()
        for f in found:
            fid = _fingerprint(f)
            if fid in now:
                continue
            old = prev.get(fid)
            status = old["status"] if old and old["status"] == "accepted_risk" else "open"
            if old and old["status"] == "fix_requested":
                status = "fix_requested"  # still present after a fix attempt
            now[fid] = {**f, "id": fid, "status": status,
                        "blocking": SEVERITY_RANK.get(f["severity"], 2) >= block_rank,
                        "first_seen": old["first_seen"] if old else ts, "last_seen": ts,
                        "resolution": old.get("resolution") if old else None}
        for fid, old in prev.items():
            if fid not in now:
                resolved = dict(old)
                if old["status"] in {"open", "fix_requested"}:
                    resolved.update(status="fixed", resolution="no longer detected after fix loop", resolved_at=ts)
                now[fid] = resolved
        return list(now.values())

    def _tasks_for(self, run: Any, files: set[str]) -> list[Any]:
        hits = []
        for t in run.tasks:
            owned = {p.split(f"{run.id}/", 1)[-1] for p in t.code_file_paths} | set(t.files)
            if owned & files:
                hits.append(t)
        return hits

    def _request_fix(self, run_id: str, run: Any, blocking: list[dict[str, Any]], max_loops: int) -> dict[str, Any]:
        guidance = ("\nHuman guidance: " + " | ".join(run.security_guidance)) if run.security_guidance else ""
        tasks = self._tasks_for(run, {f["file"] for f in blocking}) or list(run.tasks)
        for t in tasks:
            issues = [f for f in blocking if f["file"] in set(t.files) | {p.split(f"{run.id}/", 1)[-1] for p in t.code_file_paths}] or blocking
            feedback = "SECURITY FIX REQUIRED (keep all tests passing):\n" + "\n".join(
                f"- [{f['severity']}] {f['file']}:{f.get('line') or '?'} {f['title']} — {f['recommendation']}"
                for f in issues) + guidance
            self.state.update_task(run_id, t.id, recovery_feedback=feedback, coder_done=False,
                                   designer_done=False, rewrite_test=False)
        findings = [
            {**f, "status": "fix_requested", "resolution": f"sent to coder (loop {run.security_fix_loops + 1})"}
            if f.get("blocking") and f["status"] == "open" else f
            for f in run.security_findings
        ]
        self.state.update_run(run_id, security_findings=findings, security_fix_pending=True,
                              security_fix_loops=run.security_fix_loops + 1)
        summary = (f"security: {len(blocking)} blocking finding(s) → fix loop "
                   f"{run.security_fix_loops}/{max_loops} for {len(tasks)} task(s)")
        self.log(run_id, summary, level="warn")
        return {"action": "fix", "summary": summary}

    def _escalate(self, run_id: str, run: Any, blocking: list[dict[str, Any]],
                  findings: list[dict[str, Any]]) -> dict[str, Any]:
        self._write_report(run_id, findings)
        self.state.request_approval(
            run_id, kind="security",
            title=f"{len(blocking)} unresolved security finding(s)",
            payload={
                "reason": f"blocking findings remain after {run.security_fix_loops} fix loop(s)",
                "findings": blocking,
                "options": {
                    "accept": "Accept the residual risk and release (recorded in the report)",
                    "fix": "Run another fix loop with your guidance",
                    "abort": "Stop the run",
                    "rollback": "Abort and roll back to the last passing checkpoint",
                },
            },
        )
        self.state.mark_agent(run_id, self.name, AgentStatus.awaiting)
        self.log(run_id, "security checkpoint opened — human decision required", level="warn")
        return {"mode": "awaiting_input", "action": "escalate", "summary": "awaiting security decision"}

    # ------------------------------------------------------------------ report
    def _write_report(self, run_id: str, findings: list[dict[str, Any]]) -> dict[str, Any]:
        def count(status: str) -> int:
            return sum(1 for f in findings if f["status"] == status)

        report = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "totals": {
                "found_now": sum(1 for f in findings if f["status"] in {"open", "fix_requested", "accepted_risk"}),
                "fixed": count("fixed"), "open": count("open"),
                "accepted_risk": count("accepted_risk"), "fix_requested": count("fix_requested"),
                "by_severity": {s: sum(1 for f in findings if f["severity"] == s) for s in SEVERITY_RANK},
            },
            "fix_loops": self.state.get(run_id).security_fix_loops,
            "findings": findings,
        }
        ws = Workspace(run_id)
        ws.write_direct(f"{DOCS_DIRNAME}/security_report.json", json.dumps(report, indent=2))
        md = [
            "# Security audit report",
            "",
            f"Fixed: **{report['totals']['fixed']}** · Open: **{report['totals']['open']}** · "
            f"Accepted risk: **{report['totals']['accepted_risk']}** · Fix loops: {report['fix_loops']}",
            "",
            "| Severity | File | Issue | Source | Resolution |",
            "|---|---|---|---|---|",
            *[f"| {f['severity']} | `{f['file']}:{f.get('line') or ''}` | {f['title']} | {f.get('source')} | "
              f"**{f['status']}** {f.get('resolution') or ''} |" for f in findings],
        ]
        ws.write_direct(f"{DOCS_DIRNAME}/security_report.md", "\n".join(md) + "\n")
        self.state.update_run(run_id, security_report=report)
        return report
