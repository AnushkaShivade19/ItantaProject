import { useMemo, useState } from "react";
import { Plus, MagnifyingGlass, GearSix, SidebarSimple, FolderSimple } from "@phosphor-icons/react";
import Logo from "./Logo";
import { runStatusColor } from "../lib/constants";
import { ago } from "../lib/run";

/**
 * Far-left window: new project, previous projects, settings.
 * Collapses to an icon strip while you work on a run.
 */
export default function ProjectRail({ runs, activeId, onSelect, onNew, health, onSettings, expanded, onToggle, live = false }) {
  const [q, setQ] = useState("");
  const shown = useMemo(() => {
    const s = q.trim().toLowerCase();
    return s ? runs.filter((r) => `${r.project_name || ""} ${r.spec_input || ""}`.toLowerCase().includes(s)) : runs;
  }, [runs, q]);
  const ok = health?.status === "ok";

  if (!expanded) {
    return (
      <div className="prail prail-mini" data-testid="project-rail">
        <button type="button" className="logo-hit" onClick={onToggle} title="Projects" aria-label="Show projects">
          <Logo size={30} live={live} />
        </button>
        <button type="button" className="icon-btn" onClick={onNew} title="New project" aria-label="New project"><Plus size={16} /></button>
        <button type="button" className="icon-btn" onClick={onToggle} title="Projects" aria-label="Projects"><FolderSimple size={16} /></button>
        <span className="flex-1" />
        <span className="status-dot" style={{ background: ok ? "var(--state-success)" : "var(--state-error)" }} title={ok ? "Connected" : "Offline"} />
        <button type="button" className="icon-btn" onClick={onSettings} title="Settings" aria-label="Settings"><GearSix size={16} /></button>
      </div>
    );
  }

  return (
    <div className="prail" data-testid="project-rail">
      <div className="flex items-center gap-2 px-3 h-12 shrink-0">
        <Logo size={28} live={live} />
        <span className="brand-word">Skynet</span>
        <span className="flex-1" />
        <button type="button" className="icon-btn" onClick={onToggle} aria-label="Collapse"><SidebarSimple size={16} /></button>
      </div>
      <div className="px-3 space-y-2 shrink-0">
        <button type="button" className="rail-btn w-full" onClick={onNew} data-testid="new-run-btn"><Plus size={14} weight="bold" /> New project</button>
        <label className="relative block">
          <span className="sr-only">Search projects</span>
          <MagnifyingGlass size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-ink" />
          <input className="rail-input" placeholder="Search" value={q} onChange={(e) => setQ(e.target.value)} />
        </label>
      </div>
      <div className="mt-3 px-3 text-[11px] text-muted-ink">Projects</div>
      <ul className="flex-1 overflow-y-auto px-1.5 py-1 space-y-px">
        {shown.map((r) => (
          <li key={r.id}>
            <button type="button" onClick={() => onSelect(r.id)} className="rail-item" data-active={r.id === activeId} title={r.spec_input}>
              <span className="status-dot" data-pulse={r.status === "running"} style={{ background: runStatusColor(r.status) }} />
              <span className="truncate flex-1">{r.project_name || r.spec_input || r.id.slice(0, 8)}</span>
              <span className="text-[11px] text-muted-ink shrink-0">{ago(r.created_at)}</span>
            </button>
          </li>
        ))}
        {shown.length === 0 && <li className="px-2 py-2 text-xs text-muted-ink">{runs.length ? "No match" : "No projects yet"}</li>}
      </ul>
      <div className="shrink-0 border-t px-3 py-2.5 flex items-center gap-3 text-[11px] text-muted-ink" style={{ borderColor: "var(--border-subtle)" }}>
        <span className="flex items-center gap-1.5"><span className="status-dot" style={{ background: ok ? "var(--state-success)" : "var(--state-error)" }} />{ok ? "Online" : "Offline"}</span>
        {health?.database?.dialect === "postgresql" && <span>PostgreSQL</span>}
        <button type="button" className="icon-btn ml-auto" onClick={onSettings} aria-label="Settings" title="Settings"><GearSix size={15} /></button>
      </div>
    </div>
  );
}
