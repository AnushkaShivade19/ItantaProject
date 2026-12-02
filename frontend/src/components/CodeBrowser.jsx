import { useEffect, useMemo, useState } from "react";
import { CaretRight, FileCode, FolderSimple, Copy, Check } from "@phosphor-icons/react";
import { fetchAllRunFiles } from "../lib/api";
import { highlight, langOf } from "../lib/highlight";

/** Build a nested tree from flat "a/b/c.py" paths. */
function toTree(paths) {
  const root = { dirs: {}, files: [] };
  for (const p of paths) {
    const parts = p.split("/");
    let node = root;
    parts.slice(0, -1).forEach((d) => { node = node.dirs[d] ||= { dirs: {}, files: [] }; });
    node.files.push(p);
  }
  return root;
}

function Tree({ node, depth, selected, onSelect, open, toggle, prefix }) {
  return (
    <>
      {Object.keys(node.dirs).sort().map((d) => {
        const key = `${prefix}${d}/`;
        const isOpen = open[key] !== false;
        return (
          <div key={key}>
            <button type="button" className="tree-row" style={{ paddingLeft: 8 + depth * 12 }} onClick={() => toggle(key)}>
              <CaretRight size={10} className="text-muted-ink transition-transform" style={{ transform: isOpen ? "rotate(90deg)" : "none" }} />
              <FolderSimple size={13} className="text-muted-ink" />
              <span className="truncate">{d}</span>
            </button>
            {isOpen && <Tree node={node.dirs[d]} depth={depth + 1} selected={selected} onSelect={onSelect} open={open} toggle={toggle} prefix={key} />}
          </div>
        );
      })}
      {node.files.sort().map((p) => (
        <button key={p} type="button" className="tree-row" data-active={selected === p} style={{ paddingLeft: 20 + depth * 12 }} onClick={() => onSelect(p)}>
          <FileCode size={13} className="text-muted-ink shrink-0" />
          <span className="truncate">{p.split("/").pop()}</span>
        </button>
      ))}
    </>
  );
}

/**
 * Project files: tree on the left, code with line numbers on the right.
 * Re-reads the files whenever the run changes (new files appear as agents write them).
 */
export default function CodeBrowser({ run }) {
  const [files, setFiles] = useState({});
  const [selected, setSelected] = useState(null);
  const [open, setOpen] = useState({});
  const [copied, setCopied] = useState(false);
  const runId = run?.id;
  const version = run?.updated_at;

  useEffect(() => {
    if (!runId) return undefined;
    let alive = true;
    const t = setTimeout(() => {
      fetchAllRunFiles(runId).then((d) => { if (alive) setFiles(d.files || {}); }).catch(() => {});
    }, 300);
    return () => { alive = false; clearTimeout(t); };
  }, [runId, version]);
  useEffect(() => { setSelected(null); }, [runId]);

  const paths = useMemo(() => Object.keys(files).filter((p) => !p.startsWith(".")).sort(), [files]);
  const tree = useMemo(() => toTree(paths), [paths]);
  const current = selected && files[selected] != null ? selected
    : paths.find((p) => /(^|\/)(main|app|ledger|index)\.(py|js|jsx|ts)$/.test(p) && !p.startsWith("tests/")) || paths.find((p) => p.endsWith(".py")) || paths[0];
  const lines = useMemo(() => highlight(files[current] || "", langOf(current)), [files, current]);

  if (paths.length === 0) return <div className="empty-pane">No files yet</div>;

  return (
    <div className="code-browser" data-testid="code-browser">
      <nav className="code-tree" aria-label="Files">
        <Tree node={tree} depth={0} selected={current} onSelect={setSelected} open={open}
          toggle={(k) => setOpen((o) => ({ ...o, [k]: o[k] === false }))} prefix="" />
      </nav>
      <div className="code-view">
        <div className="code-view-head">
          <span className="truncate">{current}</span>
          <span className="flex-1" />
          <span className="text-muted-ink">{lines.length} lines</span>
          <button type="button" className="icon-btn" aria-label="Copy file" title="Copy"
            onClick={() => { navigator.clipboard?.writeText(files[current] || ""); setCopied(true); setTimeout(() => setCopied(false), 1200); }}>
            {copied ? <Check size={14} /> : <Copy size={14} />}
          </button>
        </div>
        <pre className="code-pre" key={current}><code>
          {lines.map((parts, i) => (
            // eslint-disable-next-line react/no-array-index-key
            <div key={i} className="code-line">
              <span className="code-ln">{i + 1}</span>
              <span>
                {parts.map((p, j) => (p.k
                  // eslint-disable-next-line react/no-array-index-key
                  ? <span key={j} className={`hl-${p.k}`}>{p.t}</span>
                  : p.t))}
                {parts.length === 1 && !parts[0].t ? " " : null}
              </span>
            </div>
          ))}
        </code></pre>
      </div>
    </div>
  );
}
