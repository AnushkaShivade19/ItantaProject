/**
 * Small helpers shared by the thread, run list and details panel.
 */

/** Display name for a run: the project name chosen by intake, else the id. */
export const runTitle = (run) =>
  run?.specification?.project_name || run?.project_name || (run ? `Run ${run.id.slice(0, 8)}` : "");

/** Which details tab explains each pipeline step. */
export const STEP_TAB = {
  intake: "spec",
  architect: "design",
  planner: "plan",
  plan_review: "plan",
  qa: "tests",
  designer: "code",
  backend_coder: "code",
  code_review: "code",
  validator: "checks",
  security_audit: "security",
  recovery: "recovery",
  release: "report",
};

/** Details tab where a pending decision belongs. */
export const DECISION_TAB = { plan: "plan", code: "code", escalation: "recovery", security: "security" };

export const isBusy = (run) => !!run && (run.status === "pending" || run.status === "running");
export const isWaiting = (run) => run?.status === "awaiting_input";

/** "12 s", "4 min", "1.2 h" between two ISO timestamps (or until now). */
export const span = (from, to) => {
  if (!from) return "";
  const s = Math.max(0, Math.round(((to ? new Date(to) : new Date()) - new Date(from)) / 1000));
  if (s < 90) return `${s} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  return `${(s / 3600).toFixed(1)} h`;
};

/** "now", "5m", "3h", "2d", or a date. */
export const ago = (iso) => {
  if (!iso) return "";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "now";
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h`;
  if (s < 7 * 86400) return `${Math.floor(s / 86400)}d`;
  return new Date(iso).toLocaleDateString([], { month: "short", day: "numeric" });
};

/** Bookkeeping events that add nothing for a reader. */
export const isNoise = (ev) =>
  ev.agent === "state" || /^agent -> /.test(ev.message || "") || /^skip \w+ · already/.test(ev.message || "");

export const clock = (iso) =>
  iso ? new Date(iso).toLocaleTimeString([], { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";

/** Agent whose decision the run is waiting on (questions → intake). */
const DECISION_AGENT = { plan: "plan_review", code: "code_review", escalation: "recovery", security: "security_audit" };
export const waitingAgent = (run) => {
  if (run?.status !== "awaiting_input") return null;
  const kind = run.pending_approval?.kind;
  return kind ? DECISION_AGENT[kind] || null : "intake";
};

/** Agent name → status; "error" while the run continues means it is being retried. */
export const statusesOf = (run) => {
  const out = {};
  for (const [name, a] of Object.entries(run?.agents || {})) {
    out[name] = a.status === "error" && run.status === "running" ? "running" : a.status;
  }
  return out;
};

/** Phase groups for the agent rail. */
export const PHASES = [
  { label: "Understand", agents: ["intake", "architect", "planner", "plan_review"] },
  { label: "Build", agents: ["qa", "designer", "backend_coder", "code_review"] },
  { label: "Verify", agents: ["validator", "recovery", "security_audit", "release"] },
];
