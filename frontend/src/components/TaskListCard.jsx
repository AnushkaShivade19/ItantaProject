import { useState } from "react";
import {
  ListChecks,
  CaretDown,
  CaretRight,
  TestTube,
  ArrowsClockwise,
  File,
} from "@phosphor-icons/react";

const TASK_RISK_COLOR = {
  low: "var(--state-success)",
  medium: "var(--state-warning)",
  high: "var(--state-error)",
};

const TASK_STATUS_COLOR = {
  pending: "var(--text-muted)",
  in_progress: "var(--state-running)",
  passed: "var(--state-success)",
  failed: "var(--state-error)",
};

/**
 * Resolves the CSS color variable for a given task status.
 * @param {string} status - The task status.
 * @returns {string} The color variable.
 */
const taskColor = (status) =>
  TASK_STATUS_COLOR[status] || TASK_STATUS_COLOR.pending;

/**
 * Renders a small color-coded dot and label for the task status.
 * @param {Object} props - The component props.
 * @param {string} props.status - The task status.
 * @returns {JSX.Element}
 */
function StatusPip({ status }) {
  return (
    <span
      className="inline-flex items-center gap-1 text-[10px] font-mono uppercase tracking-wider"
      style={{ color: taskColor(status) }}
    >
      <span
        className="w-1.5 h-1.5 rounded-full"
        style={{ background: taskColor(status) }}
      />
      {status}
    </span>
  );
}

/**
 * Renders metadata associated with a task (files, dependencies, test focus).
 * @param {Object} props - The component props.
 * @param {Array<string>} [props.files] - Related files.
 * @param {Array<string>} [props.depends_on] - Task dependencies.
 * @param {string} [props.test_focus] - The test description.
 * @returns {JSX.Element}
 */
function TaskMeta({ files, depends_on, test_focus }) {
  return (
    <div className="mt-2 space-y-1.5">
      {test_focus && (
        <div className="flex items-start gap-1.5 text-[11px]">
          <TestTube size={11} color="var(--state-running)" />
          <span className="text-secondary-ink leading-snug">{test_focus}</span>
        </div>
      )}
      {files?.length > 0 && (
        <div className="flex items-start gap-1.5 text-[11px]">
          <File size={11} color="var(--text-muted)" />
          <div className="flex flex-wrap gap-1">
            {files.map((f) => (
              <span
                key={f}
                className="font-mono text-secondary-ink px-1.5 py-0.5 rounded-sm"
                style={{ background: "var(--surface-elevated)" }}
              >
                {f}
              </span>
            ))}
          </div>
        </div>
      )}
      {depends_on?.length > 0 && (
        <div className="flex items-start gap-1.5 text-[11px]">
          <ArrowsClockwise size={11} color="var(--text-muted)" />
          <span className="font-mono text-muted-ink">
            after · {depends_on.join(", ")}
          </span>
        </div>
      )}
    </div>
  );
}

/**
 * Renders an expandable row for a single task.
 * @param {Object} props - The component props.
 * @param {Object} props.task - The task object.
 * @param {boolean} props.expanded - Whether the task details are visible.
 * @param {Function} props.onToggle - Callback to toggle expansion.
 * @returns {JSX.Element}
 */
function TaskRow({ task, expanded, onToggle }) {
  return (
    <div
      className="py-2 border-b last:border-0"
      style={{ borderColor: "var(--border)" }}
      data-testid={`task-row-${task.id}`}
    >
      <div
        className="flex items-start gap-2 cursor-pointer"
        onClick={onToggle}
      >
        {expanded ? (
          <CaretDown size={12} color="var(--text-muted)" className="mt-0.5" />
        ) : (
          <CaretRight size={12} color="var(--text-muted)" className="mt-0.5" />
        )}
        <span className="font-mono text-[11px] text-muted-ink shrink-0 mt-0.5">
          {task.id}
        </span>
        <div className="flex-1 min-w-0">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[13px] text-primary-ink truncate">
              {task.title}
            </span>
            <span className="flex items-center gap-2 shrink-0 text-[10px] font-mono">
              {task.risk_level && (
                <span style={{ color: TASK_RISK_COLOR[task.risk_level] || "var(--text-muted)" }}>
                  {task.risk_level} risk
                </span>
              )}
              {task.checkpoint && <span style={{ color: "var(--state-warning)" }}>● checkpoint</span>}
              {task.red_phase && (
                <span
                  title="TDD red phase: test executed before implementation"
                  style={{ color: task.red_phase === "failing_as_expected" ? "var(--state-success)" : "var(--state-error)" }}
                >
                  red: {task.red_phase === "failing_as_expected" ? "✓" : task.red_phase}
                </span>
              )}
              <StatusPip status={task.status} />
            </span>
          </div>
          {expanded && task.detail && (
            <p className="text-[12px] text-secondary-ink mt-1 leading-relaxed">
              {task.detail}
            </p>
          )}
          {expanded && (
            <TaskMeta
              files={task.files}
              depends_on={task.depends_on}
              test_focus={task.test_focus}
            />
          )}
        </div>
      </div>
    </div>
  );
}

/**
 * Renders the header for the task list card.
 * @param {Object} props - The component props.
 * @param {number} props.count - Total task count.
 * @param {number} props.passed - Number of passed tasks.
 * @param {number} props.failed - Number of failed tasks.
 * @returns {JSX.Element}
 */
function TaskListHeader({ count, passed, failed }) {
  return (
    <div className="flex items-start justify-between mb-3 gap-3">
      <div>
        <div className="overline mb-1 flex items-center gap-1">
          <ListChecks size={10} weight="fill" color="var(--state-success)" />
          plan · ready
        </div>
        <h3 className="font-heading text-lg font-medium">Atomic Tasks</h3>
      </div>
      <div className="flex items-center gap-3 text-[10px] font-mono">
        <span className="text-muted-ink">total · {count}</span>
        {passed > 0 && (
          <span style={{ color: "var(--state-success)" }}>passed · {passed}</span>
        )}
        {failed > 0 && (
          <span style={{ color: "var(--state-error)" }}>failed · {failed}</span>
        )}
      </div>
    </div>
  );
}

/**
 * Main component displaying the list of tasks generated by the Planner Agent.
 * @param {Object} props - The component props.
 * @param {Object} props.run - The active run data.
 * @returns {JSX.Element|null}
 */
export default function TaskListCard({ run }) {
  const tasks = run?.tasks || [];
  const [expandedId, setExpandedId] = useState(null);

  if (tasks.length === 0) return null;

  const passed = tasks.filter((t) => t.status === "passed").length;
  const failed = tasks.filter((t) => t.status === "failed").length;

  const toggle = (id) => setExpandedId((curr) => (curr === id ? null : id));

  return (
    <section
      className="surface p-5 rounded-sm fade-in"
      data-testid="task-list-card"
      style={{ borderColor: "rgba(16, 185, 129, 0.3)" }}
    >
      <TaskListHeader count={tasks.length} passed={passed} failed={failed} />
      <div>
        {tasks.map((task) => (
          <TaskRow
            key={task.id}
            task={task}
            expanded={expandedId === task.id}
            onToggle={() => toggle(task.id)}
          />
        ))}
      </div>
    </section>
  );
}
