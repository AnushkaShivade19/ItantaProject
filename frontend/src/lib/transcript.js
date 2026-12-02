/**
 * Turns the run's activity log into a conversation: agent turns made of
 * text and tool calls (Write / Edit / Run / Fix …), and your decisions as
 * user messages. Pure functions — no React.
 */

export const AGENT_NAMES = new Set([
  "intake", "architect", "planner", "plan_review", "qa", "designer",
  "backend_coder", "code_review", "validator", "security_audit", "recovery", "release",
]);

export const AGENT_ROLE = {
  intake: "Clarifying requirements",
  architect: "Designing the structure",
  planner: "Planning tasks",
  plan_review: "Plan review",
  qa: "Writing failing tests",
  designer: "Writing UI code",
  backend_coder: "Writing code",
  code_review: "Reviewing changes",
  validator: "Verifying",
  security_audit: "Security audit",
  recovery: "Diagnosing failures",
  release: "Packaging",
};

const DECISION_TEXT = {
  "plan:approve": "Approved the plan",
  "plan:reject": "Asked for a new plan",
  "code:approve": "Approved the code changes",
  "code:reject": "Rejected the code changes",
  "escalation:retry": "Asked recovery to try again",
  "escalation:accept": "Accepted the current state",
  "escalation:abort": "Stopped the run",
  "escalation:rollback": "Rolled back",
  "security:fix": "Asked for the security findings to be fixed",
  "security:accept": "Accepted the security risk",
  "security:abort": "Stopped the run",
  "security:rollback": "Rolled back",
};

const shortModel = (m) => (m || "").split("/").pop();

/** Hidden: bookkeeping that tells a reader nothing. */
const hidden = (ev) => {
  const m = ev.message || "";
  if (ev.agent === "state" || ev.agent === "orchestrator") return true;
  if (ev.agent === "store" && ev.level !== "error") return true;
  return /^agent -> /.test(m) || m === "llm ok" || /^skip \w+ · already/.test(m)
    || /^(test results stored|specification artifacts written)/.test(m)
    || /^checkpoint opened · /.test(m);
};

/**
 * One event → one transcript item (or null when it only feeds state).
 * @param {Object} ev - Activity event.
 * @returns {Object|null} { type, ... }
 */
export function toItem(ev) {
  const m = ev.message || "";
  let x;
  if ((x = m.match(/^llm call · model=(\S+)/))) return { type: "think", model: shortModel(x[1]) };
  if ((x = m.match(/^throttle · waited ([\d.]+)s/))) return { type: "wait", secs: Math.round(Number(x[1])) };
  if (ev.kind === "file" || (x = m.match(/^(write|edit) (\S+) · \+(\d+) -(\d+)/))) {
    const path = ev.path || x[2];
    const added = ev.added ?? Number(x?.[3] || 0);
    const removed = ev.removed ?? Number(x?.[4] || 0);
    const create = (ev.action || (x && x[1] === "write" ? "create" : "modify")) === "create";
    return { type: "tool", tool: create ? "Write" : "Edit", arg: path, result: create ? `${added} lines` : `+${added} −${removed}`, tone: "ok" };
  }
  if ((x = m.match(/^test written · (\S+) · (\d+) lines/))) return { type: "tool", tool: "Write", arg: x[1], result: `${x[2]} lines (test)`, tone: "ok" };
  if ((x = m.match(/^red phase · (\S+) · (\w+)(?: \((\w+)\))?/))) {
    const r = x[2];
    return {
      type: "tool", tool: "Run", arg: `${x[3] || "tests"} ${x[1]}`,
      result: r === "failing_as_expected" ? "fails before the code exists, as it should"
        : r === "unexpected_pass" ? "passed with no code, so the test is being rewritten" : r,
      tone: r === "failing_as_expected" ? "ok" : "warn",
    };
  }
  if ((x = m.match(/^(t-\d+) tests (passed|failed|error) \((\d+) passed, (\d+) failed\)/)))
    return { type: "tool", tool: "Run", arg: `pytest ${x[1]}`, result: x[2] === "passed" ? `${x[3]} passed` : `${x[3]} passed, ${x[4]} failed${x[2] === "error" ? " (error)" : ""}`, tone: x[2] === "passed" ? "ok" : "bad" };
  if ((x = m.match(/^lint · (\d+) blocking · (\d+) advisory/)))
    return { type: "tool", tool: "Run", arg: "ruff", result: `${x[1]} blocking, ${x[2]} advisory`, tone: x[1] === "0" ? "ok" : "bad" };
  if ((x = m.match(/^type check · (\d+) error/)))
    return { type: "tool", tool: "Run", arg: "mypy", result: `${x[1]} type error(s)`, tone: x[1] === "0" ? "ok" : "warn" };
  if ((x = m.match(/^fix → (\S+) · target=(\w+) · (\w+)/)))
    return { type: "tool", tool: "Fix", arg: x[1], result: `${x[2] === "test" ? "rewrite the test" : "regenerate the code"} · ${x[3].replace(/_/g, " ")}`, tone: "warn" };
  if ((x = m.match(/^applied (\d+) staged file/))) return { type: "tool", tool: "Apply", arg: "staged changes", result: `${x[1]} file(s) written to the project`, tone: "ok" };
  if ((x = m.match(/^checkpoint (\S+) · (.+?) · (?:PASSING · )?(\d+) files/))) return { type: "note", text: `Checkpoint ${x[1]} saved · ${x[2]}`, tone: /PASSING/.test(m) ? "ok" : "dim" };
  if (/^task t-\d+ · \d+ file\(s\) staged/.test(m)) return { type: "note", text: m, tone: "dim" };
  if (/^integrity · /.test(m)) return { type: "note", text: m.replace(/^integrity · /, "Test integrity: "), tone: "bad" };
  if (/^(attempt \d+\/\d+ failed|blocked )/.test(m) || ev.level === "error" && !/^validation failed/.test(m))
    return { type: "note", text: m, tone: "bad" };
  if (/^answer truncated|code review required/.test(m)) return { type: "note", text: m, tone: "warn" };
  if (/staged 0 file\(s\) for 0 UI task/.test(m)) return { type: "text", text: "No UI files needed for this project.", tone: null };
  // Agents prefix summaries with their own name ("qa: …", "arch: …"); the turn header already says who.
  const text = m.replace(/^[a-z_]+:\s+/i, "");
  return { type: "text", text: text.charAt(0).toUpperCase() + text.slice(1), tone: ev.level === "success" ? "ok" : /failed/.test(m) ? "bad" : null };
}

/** A hitl event → a user message, or null. */
function userMessage(ev) {
  const m = ev.message || "";
  let x;
  if ((x = m.match(/^checkpoint resolved · (\w+) · (\w+)/))) return DECISION_TEXT[`${x[1]}:${x[2]}`] || `${x[1]}: ${x[2]}`;
  if ((x = m.match(/^received (\d+) clarification/))) return `Answered ${x[1]} clarifying question(s)`;
  if (/^rollback · /.test(m)) return `Rolled back to ${m.split(" · ")[1]}`;
  if (/^run aborted/.test(m)) return "Stopped the run";
  return null;
}

/**
 * Group events into turns in the order they happened.
 * @param {Array} events - Activity events, oldest first.
 * @returns {Array} [{ kind: "agent"|"user", agent, items, start, end }]
 */
export function buildTurns(events) {
  return groupTurns(events).filter((t) => t.kind === "user" || t.items.length > 0 || t.calls > 0 || t.isLast);
}

function groupTurns(events) {
  const turns = [];
  let cur = null;
  for (const ev of events) {
    if (ev.agent === "hitl") {
      const text = userMessage(ev);
      if (text) {
        turns.push({ kind: "user", text, start: ev.ts, end: ev.ts });
        cur = null;
      }
      continue;
    }
    const owner = AGENT_NAMES.has(ev.agent) ? ev.agent : null;
    if (owner && (!cur || cur.agent !== owner)) {
      cur = { kind: "agent", agent: owner, items: [], start: ev.ts, end: ev.ts, calls: 0, lastModel: null };
      turns.push(cur);
    }
    if (!cur) continue;
    cur.end = ev.ts;
    if (owner && /^agent -> /.test(ev.message || "")) cur.lastState = ev.message.slice(9);
    if (hidden(ev)) continue;
    const item = toItem(ev);
    if (!item) continue;
    if (item.type === "think") {
      cur.calls += 1;
      cur.lastModel = item.model;
      cur.pending = "think";
      continue;
    }
    if (item.type === "wait") {
      cur.waited = (cur.waited || 0) + item.secs;
      cur.pending = "wait";
      continue;
    }
    cur.pending = null;
    cur.items.push({ ...item, id: ev.id, ts: ev.ts });
  }
  const lastAgent = [...turns].reverse().find((t) => t.kind === "agent");
  if (lastAgent) lastAgent.isLast = true;
  return turns;
}
