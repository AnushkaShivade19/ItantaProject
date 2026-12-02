import { useEffect, useState } from "react";
import { DownloadSimple, Database } from "@phosphor-icons/react";
import CodeBrowser from "./CodeBrowser";
import LivePreviewCard from "./LivePreviewCard";
import SpecificationCard from "./SpecificationCard";
import ArchitectureCard from "./ArchitectureCard";
import TaskListCard from "./TaskListCard";
import TestSuiteCard from "./TestSuiteCard";
import CodeFilesCard from "./CodeFilesCard";
import ValidatorCard from "./ValidatorCard";
import SecurityCard from "./SecurityCard";
import RecoveryCard from "./RecoveryCard";
import WorkflowReport from "./WorkflowReport";
import CheckpointsCard from "./CheckpointsCard";
import { API, fetchAllRunFiles, fetchStoredFiles } from "../lib/api";

const OUTPUT = {
  intake: (r) => <SpecificationCard run={r} />,
  architect: (r) => <ArchitectureCard run={r} />,
  planner: (r) => <TaskListCard run={r} />,
  plan_review: (r) => <TaskListCard run={r} />,
  qa: (r) => <TestSuiteCard run={r} />,
  designer: (r) => <CodeFilesCard run={r} />,
  backend_coder: (r) => <CodeFilesCard run={r} />,
  code_review: (r) => <CodeFilesCard run={r} />,
  validator: (r) => <ValidatorCard run={r} />,
  security_audit: (r) => <SecurityCard run={r} />,
  recovery: (r) => <RecoveryCard run={r} />,
  release: (r) => <div className="space-y-4"><WorkflowReport run={r} /><CheckpointsCard run={r} /></div>,
};

const isWebProject = (files) => Object.keys(files).some((p) => /\.(html|jsx|tsx)$/.test(p) || /(^|\/)src\/App\.js$/.test(p));

/** Preview: the running UI for web projects; for Python projects, the README and test status. */
function Preview({ run }) {
  const [files, setFiles] = useState(null);
  useEffect(() => {
    let alive = true;
    fetchAllRunFiles(run.id).then((d) => { if (alive) setFiles(d.files || {}); }).catch(() => setFiles({}));
    return () => { alive = false; };
  }, [run.id, run.updated_at]);
  if (files === null) return <div className="empty-pane">Loading</div>;
  if (Object.keys(files).length === 0) return <div className="empty-pane">Preview appears once code is written</div>;
  if (isWebProject(files)) return <LivePreviewCard run={run} />;

  const tasks = run.tasks || [];
  const passing = tasks.filter((t) => t.test_status === "passed").length;
  const readme = files["README.md"];
  const apis = (run.architecture?.apis || []).filter((a) => a && a.path);
  return (
    <div className="max-w-3xl mx-auto space-y-4">
      <div className="meta-line">
        <span>python</span>
        {tasks.length > 0 && <span><b style={{ color: passing === tasks.length ? "var(--state-success)" : undefined }}>{passing}/{tasks.length}</b> tasks passing</span>}
        <span><b>{Object.keys(files).length}</b> files</span>
        {apis.length > 0 && <span><b>{apis.length}</b> endpoints</span>}
      </div>
      {apis.length > 0 && (
        <div className="api-list">
          {apis.map((a) => (
            <div key={`${a.method}${a.path}`} className="api-row">
              <span className="api-method" data-m={(a.method || "").toUpperCase()}>{(a.method || "").toUpperCase()}</span>
              <span className="font-mono text-[13px] text-primary-ink">{a.path}</span>
              <span className="text-[12.5px] text-muted-ink truncate">{a.purpose}</span>
            </div>
          ))}
        </div>
      )}
      {readme ? <pre className="readme">{readme}</pre> : apis.length === 0 && <div className="empty-pane">No README yet</div>}
    </div>
  );
}

/** Download + where the project is stored. */
function StoreBar({ run }) {
  const [stored, setStored] = useState(null);
  useEffect(() => { fetchStoredFiles(run.id).then(setStored).catch(() => setStored(null)); }, [run.id, run.updated_at]);
  if (!stored?.count) return null;
  return (
    <div className="flex items-center gap-3 text-[12px] text-muted-ink">
      <span className="hidden md:flex items-center gap-1.5"><Database size={13} /> {stored.count} files in PostgreSQL</span>
      <a className="link-btn" href={`${API}/runs/${run.id}/download`} data-testid="download-project"><DownloadSimple size={13} /> .zip</a>
    </div>
  );
}

/**
 * Middle pane: Preview · Code · Output of the selected agent.
 */
export default function Workbench({ run, tab, onTab, outputAgent, labels }) {
  const outName = outputAgent ? `${labels[outputAgent] || outputAgent}` : "Output";
  return (
    <div className="flex flex-col h-full" data-testid="workbench">
      <div className="col-head !gap-0 !py-0">
        {[["preview", "Preview"], ["code", "Code"], ["output", outName]].map(([id, lbl]) => (
          <button key={id} type="button" className="utab" data-active={tab === id} onClick={() => onTab(id)} data-testid={`tab-${id}`}>
            {lbl}
          </button>
        ))}
        <span className="flex-1" />
        <StoreBar run={run} />
      </div>
      <div className={`flex-1 min-h-0 ${tab === "code" ? "" : "overflow-y-auto p-5 inspector-body"}`}>
        {tab === "preview" && <Preview run={run} />}
        {tab === "code" && <CodeBrowser run={run} />}
        {tab === "output" && (outputAgent && OUTPUT[outputAgent]
          ? OUTPUT[outputAgent](run)
          : <div className="empty-pane">Pick an agent on the left to see its output</div>)}
      </div>
    </div>
  );
}
