import { useCallback, useEffect, useMemo, useState } from "react";
import { ChatCircle, FolderSimple, TreeStructure, X } from "@phosphor-icons/react";
import ProjectRail from "./components/ProjectRail";
import AgentRail from "./components/AgentRail";
import Workbench from "./components/Workbench";
import ChatPanel from "./components/ChatPanel";
import Home from "./components/Home";
import ConfigPanel from "./components/ConfigPanel";
import Resizer, { useWidth } from "./components/Resizer";
import MobileShell from "./components/MobileShell";
import { useIsMobile } from "./hooks/useIsMobile";
import { useAgenticBoot } from "./hooks/useAgenticBoot";
import { useActiveRun } from "./hooks/useActiveRun";
import { fetchRuns } from "./lib/api";
import { statusesOf, waitingAgent } from "./lib/run";

const KEY_RUN = "skynet.activeRunId";
const RUNS_REFRESH_MS = 5000;

const store = {
  get: (k) => { try { return window.localStorage.getItem(k); } catch { return null; } },
  set: (k, v) => { try { v == null ? window.localStorage.removeItem(k) : window.localStorage.setItem(k, v); } catch { /* ignore */ } },
};

function useRuns() {
  const [runs, setRuns] = useState([]);
  const reload = useCallback(() => {
    fetchRuns().then((d) => setRuns(Array.isArray(d) ? d : d?.runs || [])).catch(() => {});
  }, []);
  useEffect(() => {
    reload();
    const t = setInterval(reload, RUNS_REFRESH_MS);
    return () => clearInterval(t);
  }, [reload]);
  return [runs, reload];
}

/**
 * Four columns, like an IDE with an agent beside it:
 *   projects · agents (graph + what each did) · preview/code · chat & approvals.
 * With no project open: projects + a single prompt.
 */
export default function App() {
  const [activeId, setActiveId] = useState(() => store.get(KEY_RUN));
  const [railOpen, setRailOpen] = useState(() => !store.get(KEY_RUN));
  const [picked, setPicked] = useState(undefined);  // undefined = follow the live agent, null = none open
  const [tab, setTab] = useState("preview");
  const [settings, setSettings] = useState(false);
  const [sheet, setSheet] = useState(null);         // "agents" | "chat" on narrow screens
  const { health, config, pipeline, agents: agentsCfg, error } = useAgenticBoot();
  const { run, events, error: runError } = useActiveRun(activeId);
  const [runs, reloadRuns] = useRuns();
  const mobile = useIsMobile();
  // Adjustable columns (remembered per browser).
  const [railW, setRailW, railDef] = useWidth("skynet.w.rail", 236, 200, 380);
  const [agentsW, setAgentsW, agentsDef] = useWidth("skynet.w.agents", 280, 220, 460);
  const [chatW, setChatW, chatDef] = useWidth("skynet.w.chat", 400, 320, 720);
  const widths = { "--rail-w": `${railW}px`, "--agents-w": `${agentsW}px`, "--chat-w": `${chatW}px` };

  useEffect(() => store.set(KEY_RUN, activeId), [activeId]);
  useEffect(() => { if (runError && /404/.test(runError)) setActiveId(null); }, [runError]);
  useEffect(() => { setPicked(undefined); setTab("preview"); }, [activeId]);

  const statuses = useMemo(() => statusesOf(run), [run]);
  const labels = useMemo(() => Object.fromEntries((pipeline || []).map((n) => [n.name, n.label])), [pipeline]);
  const liveAgent = useMemo(() => waitingAgent(run) || Object.keys(statuses).find((n) => statuses[n] === "running") || null, [run, statuses]);
  const selected = picked === undefined ? liveAgent : picked;
  // Output tab: the agent you picked, else the live one, else the one that failed, else the report.
  const failedAgent = useMemo(() => Object.keys(statuses).find((n) => statuses[n] === "error") || null, [statuses]);
  const outputAgent = selected || liveAgent || failedAgent || (run?.status === "completed" ? "release" : null);

  // A new decision brings the chat (where you answer) into view on small screens.
  const waitKey = run?.status === "awaiting_input" ? `${run.id}:${run.pending_approval?.kind || "q"}` : null;
  useEffect(() => { if (waitKey && window.innerWidth < 1280) setSheet("chat"); }, [waitKey]);

  const openRun = useCallback((id) => { setActiveId(id); setSettings(false); setRailOpen(false); }, []);
  const newProject = useCallback(() => { setActiveId(null); setSettings(false); setRailOpen(true); }, []);
  const started = useCallback((id) => { setActiveId(id); setRailOpen(false); reloadRuns(); }, [reloadRuns]);
  const showOutput = useCallback((name) => { setPicked(name); setTab("output"); setSheet(null); }, []);

  const railExpanded = railOpen || !run;
  const rail = (
    <>
      <aside className="col-rail" data-expanded={railExpanded}>
        <ProjectRail runs={runs} activeId={activeId} onSelect={openRun} onNew={newProject} health={health}
          onSettings={() => setSettings(true)} expanded={railExpanded} onToggle={() => setRailOpen((v) => !v)} live={statuses && Object.values(statuses).includes("running")} />
      </aside>
      {railExpanded && <Resizer width={railW} onChange={setRailW} def={railDef} side="left" label="Resize projects" className="resizer-rail" />}
    </>
  );

  const banner = error && (
    <div className="text-xs px-4 py-2 border-b" style={{ color: "var(--state-error)", borderColor: "var(--border-subtle)" }} data-testid="error-banner">
      Backend offline — start it with <span className="font-mono">uvicorn server:app</span>
    </div>
  );

  // Phones get their own layout: one full-screen view at a time with a bottom tab bar.
  if (mobile) {
    return (
      <MobileShell run={run} events={events} runs={runs} activeId={activeId} health={health} pipeline={pipeline}
        statuses={statuses} labels={labels} selected={selected} outputAgent={outputAgent} tab={tab} onTab={setTab}
        onPickAgent={(n) => setPicked(n)} onOpenRun={openRun} onNew={newProject} onStarted={started}
        config={config} agentsCfg={agentsCfg} error={error} />
    );
  }

  if (settings) {
    return (
      <div className="app-shell" data-testid="app-root" style={widths}>
        {rail}
        <main className="flex-1 min-w-0 flex flex-col">
          <div className="col-head"><span className="font-medium">Settings</span><span className="flex-1" />
            <button type="button" className="icon-btn" onClick={() => setSettings(false)} aria-label="Close settings"><X size={15} /></button></div>
          <div className="flex-1 overflow-y-auto p-6 inspector-body"><div className="max-w-5xl mx-auto">{config && <ConfigPanel config={config} agents={agentsCfg} />}</div></div>
        </main>
      </div>
    );
  }

  if (!run) {
    return (
      <div className="app-shell" data-testid="app-root" style={widths}>
        {rail}
        <main className="flex-1 min-w-0 flex flex-col">{banner}<Home onStarted={started} /></main>
      </div>
    );
  }

  return (
    <div className="app-shell" data-testid="app-root" style={widths}>
      {rail}
      {sheet && <div className="scrim xl:hidden" onClick={() => setSheet(null)} />}
      <aside className="col-agents" data-open={sheet === "agents"}>
        <AgentRail run={run} events={events} pipeline={pipeline} statuses={statuses}
          selected={selected} onSelect={(n) => setPicked(n)} onOutput={showOutput} />
      </aside>
      <Resizer width={agentsW} onChange={setAgentsW} def={agentsDef} side="left" label="Resize agents" className="resizer-agents" />
      <main className="col-main">
        {banner}
        <div className="mobile-bar">
          <button type="button" className="rail-btn !h-8 !px-3 sm:!hidden" onClick={() => setRailOpen(true)}><FolderSimple size={14} /> Projects</button>
          <button type="button" className="rail-btn !h-8 !px-3 lg:!hidden" onClick={() => setSheet("agents")}><TreeStructure size={14} /> Agents</button>
          <button type="button" className="rail-btn !h-8 !px-3" onClick={() => setSheet("chat")}><ChatCircle size={14} /> Chat</button>
        </div>
        <Workbench run={run} tab={tab} onTab={setTab} outputAgent={outputAgent} labels={labels} />
      </main>
      <Resizer width={chatW} onChange={setChatW} def={chatDef} side="right" label="Resize chat" className="resizer-chat" />
      <aside className="col-chat" data-open={sheet === "chat"}>
        <ChatPanel run={run} events={events} labels={labels} onStarted={started} onClose={() => setSheet(null)} />
      </aside>
    </div>
  );
}
