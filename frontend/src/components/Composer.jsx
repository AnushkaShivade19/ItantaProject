import { useState } from "react";
import { ArrowUp, Spinner } from "@phosphor-icons/react";
import { createRun, startRun } from "../lib/api";

const EXAMPLES = [
  {
    label: "Expense ledger library",
    text: "A Python library app/ledger.py with a Ledger class: add_entry(description, amount) rejects empty descriptions and zero amounts with ValueError, balance() returns the sum, entries() returns a copy of all entries.",
  },
  {
    label: "URL shortener API",
    text: "A FastAPI URL shortener: POST /links creates a short code for a valid URL, GET /{code} redirects and counts hits, GET /links/{code}/stats returns the hit count. Store data in SQLite.",
  },
  {
    label: "Markdown to HTML CLI",
    text: "A Python command-line tool that converts a Markdown file to HTML, supports headings, lists, bold, italics and links, and writes a table of contents at the top.",
  },
];

const errorText = (e) => e?.response?.data?.detail || e?.message || "Could not start the run";

/**
 * Chat-style input that starts a run. Enter sends, Shift+Enter adds a line.
 * @param {Object} props
 * @param {Function} props.onStarted - Called with the new run id.
 * @param {boolean} props.locked - A run is in progress.
 * @param {boolean} props.hero - Large, centred variant for the empty screen.
 * @returns {JSX.Element}
 */
export default function Composer({ onStarted, locked = false, hero = false, lockReason = "", prefix = "", placeholder = "Describe what to build…" }) {
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState(null);
  const can = text.trim().length > 0 && !sending && !locked;

  const send = async () => {
    if (!can) return;
    setSending(true);
    setError(null);
    try {
      // The project-type tab adds a short lead-in unless the text already names the stack.
      const body = text.trim();
      const spec = prefix && !/python|fastapi|react|library|api/i.test(body.slice(0, 60)) ? prefix + body : body;
      const { run } = await createRun(spec);
      await startRun(run.id);
      setText("");
      onStarted?.(run.id);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSending(false);
    }
  };

  return (
    <div className="w-full" data-testid="spec-editor">
      <div className="composer" data-disabled={locked}>
        <textarea
          data-testid="spec-input"
          aria-label="Describe what to build"
          rows={hero ? 4 : 2}
          value={text}
          disabled={locked || sending}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              send();
            }
          }}
          placeholder={locked ? lockReason || "A run is in progress. You can start another when it finishes." : placeholder}
        />
        <div className="flex items-center justify-between gap-2 px-2.5 pb-2">
          <span className="text-[11px] text-muted-ink">{locked || !hero ? "" : "Enter to send"}</span>
          <button type="button" className="send-btn" onClick={send} disabled={!can} aria-label="Start run"
            data-testid="launch-pipeline-btn">
            {sending ? <Spinner size={14} className="animate-spin" /> : <ArrowUp size={14} weight="bold" />}
          </button>
        </div>
      </div>
      {error && <div className="text-xs mt-2" style={{ color: "var(--state-error)" }} data-testid="spec-editor-error">{error}</div>}
      {hero && (
        <div className="flex flex-wrap justify-center gap-2 mt-5 opacity-80">
          {EXAMPLES.map((x) => (
            <button key={x.label} type="button" className="chip hover:text-[var(--text-primary)]" onClick={() => setText(x.text)}
              title={x.text} data-testid="sample-spec-pill">
              {x.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
