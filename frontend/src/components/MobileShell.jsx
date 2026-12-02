import { useEffect, useState } from "react";
import { TreeStructure, Code, ChatCircleDots, ArrowLeft, Plus } from "@phosphor-icons/react";
import ProjectRail from "./ProjectRail";
import AgentRail from "./AgentRail";
import Workbench from "./Workbench";
import ChatPanel from "./ChatPanel";
import Home from "./Home";
import ConfigPanel from "./ConfigPanel";
import Logo from "./Logo";
import Spark from "./Spark";
import { RUN_STATUS_LABEL, runStatusColor } from "../lib/constants";
import { runTitle } from "../lib/run";

const VIEWS = [
  { id: "agents", label: "Agents", icon: TreeStructure },
  { id: "build", label: "Build", icon: Code },
  { id: "chat", label: "Chat", icon: ChatCircleDots },
];

/**
 * Phone layout: a top bar, one full-screen view at a time (Agents · Build ·
 * Chat) switched from a bottom tab bar, and projects in a slide-in drawer.
 * Uses the same components as the desktop columns.
 */
export default function MobileShell({
  run, events, runs, activeId, health, pipeline, statuses, labels, selected, outputAgent, tab,
  onTab, onPickAgent, onOpenRun, onNew, onStarted, config, agentsCfg, error,
}) {
  const [view, setView] = useState("agents");
  const [drawer, setDrawer] = useState(false);
  const [settings, setSettings] = useState(false);
  const waiting = run?.status === "awaiting_input";
  const working = Object.values(statuses).includes("running");

  // A decision waits in the chat, so go there; a new run starts on the agents.
  useEffect(() => { if (waiting) setView("chat"); }, [waiting, run?.pending_approval?.kind]);
  useEffect(() => { setView("agents"); }, [activeId]);

  const close = () => setDrawer(false);
  const header = (
    <header className="m-top">
      <button type="button" className="logo-hit" onClick={() => setDrawer(true)} aria-label="Projects">
        <Logo size={28} live={working} />
      </button>
      {run ? (
        <div className="min-w-0 flex-1 leading-tight">
          <div className="font-semibold truncate text-[15px]">{runTitle(run)}</div>
          <div className="text-[12px] flex items-center gap-1.5" style={{ color: runStatusColor(run.status) }}>
            <span className="status-dot" data-pulse={working || waiting} style={{ background: runStatusColor(run.status) }} />
            {RUN_STATUS_LABEL[run.status] || run.status}
          </div>
        </div>
      ) : <span className="brand-word flex-1">Skynet</span>}
      {run && (
        <button type="button" className="icon-btn" onClick={onNew} aria-label="New project" title="New project"><Plus size={18} /></button>
      )}
    </header>
  );

  const drawerEl = drawer && (
    <>
      <div className="scrim" onClick={close} />
      <aside className="m-drawer">
        <ProjectRail runs={runs} activeId={activeId} health={health} expanded
          onSelect={(id) => { onOpenRun(id); close(); }} onNew={() => { onNew(); close(); }}
          onSettings={() => { setSettings(true); close(); }} onToggle={close} live={working} />
      </aside>
    </>
  );

  if (settings) {
    return (
      <div className="m-shell" data-testid="app-root">
        <header className="m-top">
          <button type="button" className="icon-btn" onClick={() => setSettings(false)} aria-label="Back"><ArrowLeft size={18} /></button>
          <span className="font-semibold">Settings</span>
        </header>
        <main className="m-body overflow-y-auto p-4 inspector-body">{config && <ConfigPanel config={config} agents={agentsCfg} />}</main>
      </div>
    );
  }

  return (
    <div className="m-shell" data-testid="app-root">
      {header}
      {error && <div className="m-banner" data-testid="error-banner">Backend offline — it may be waking up, try again in a minute</div>}
      <main className="m-body">
        {!run ? (
          <Home onStarted={onStarted} />
        ) : view === "agents" ? (
          <AgentRail run={run} events={events} pipeline={pipeline} statuses={statuses} selected={selected}
            onSelect={onPickAgent} onOutput={(n) => { onPickAgent(n); onTab("output"); setView("build"); }} />
        ) : view === "build" ? (
          <Workbench run={run} tab={tab} onTab={onTab} outputAgent={outputAgent} labels={labels} />
        ) : (
          <ChatPanel run={run} events={events} labels={labels} onStarted={onStarted} />
        )}
      </main>
      {run && (
        <nav className="m-tabs" aria-label="Views">
          {VIEWS.map(({ id, label, icon: Icon }) => (
            <button key={id} type="button" className="m-tab" data-active={view === id} onClick={() => setView(id)}
              aria-current={view === id ? "page" : undefined}>
              <span className="m-tab-icon">
                <Icon size={22} weight={view === id ? "fill" : "regular"} />
                {id === "chat" && waiting && <span className="m-badge" aria-label="Decision needed" />}
                {id === "agents" && working && view !== "agents" && <span className="m-spark"><Spark size={11} /></span>}
              </span>
              {label}
            </button>
          ))}
        </nav>
      )}
      {drawerEl}
    </div>
  );
}
