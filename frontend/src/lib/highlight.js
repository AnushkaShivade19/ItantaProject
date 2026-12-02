/**
 * Tiny syntax highlighter for the code viewer (Python, JS/TS, JSON, YAML,
 * Dockerfile). Line-by-line with carried state for block strings/comments,
 * so a 2,000-line file stays cheap. Returns [{t: text, k: kind}] per line.
 */

const PY_KW = new Set(("False None True and as assert async await break class continue def del elif else except finally for from " +
  "global if import in is lambda nonlocal not or pass raise return try while with yield match case self cls").split(" "));
const JS_KW = new Set(("await break case catch class const continue debugger default delete do else export extends false finally for " +
  "function if import in instanceof let new null of return static super switch this throw true try typeof undefined var void while " +
  "with yield async from require module exports").split(" "));
const DOCKER_KW = new Set("FROM RUN CMD COPY ADD WORKDIR ENV EXPOSE ENTRYPOINT ARG USER HEALTHCHECK LABEL VOLUME".split(" "));

export const langOf = (path = "") => {
  const p = path.toLowerCase();
  if (p.endsWith(".py")) return "py";
  if (/\.(js|jsx|ts|tsx|mjs|cjs)$/.test(p)) return "js";
  if (p.endsWith(".json") || p.endsWith(".jsonl")) return "json";
  if (/\.(ya?ml)$/.test(p)) return "yaml";
  if (p.endsWith("dockerfile") || p.includes("dockerfile")) return "docker";
  if (/\.(ini|cfg|toml|txt|env)$/.test(p)) return "ini";
  return "plain";
};

const TOKEN = /("""|'''|`|\/\*|"(?:[^"\\]|\\.)*"?|'(?:[^'\\]|\\.)*'?|#.*$|\/\/.*$|\b\d[\d_.]*\b|@[\w.]+|\b[A-Za-z_]\w*\b)/g;

/**
 * Highlight a whole file.
 * @param {string} code
 * @param {string} lang
 * @returns {Array<Array<{t: string, k: string|null}>>}
 */
export function highlight(code, lang) {
  const lines = code.split("\n");
  if (lang === "plain") return lines.map((l) => [{ t: l, k: null }]);
  const out = [];
  let open = null; // currently open block: '"""', "'''", "`", "/*"
  for (const line of lines) {
    const parts = [];
    let i = 0;
    const push = (t, k) => { if (t) parts.push({ t, k }); };
    while (i <= line.length) {
      if (open) {
        const close = open === "/*" ? "*/" : open;
        const end = line.indexOf(close, i);
        if (end < 0) { push(line.slice(i), open === "/*" ? "com" : "str"); i = line.length + 1; break; }
        push(line.slice(i, end + close.length), open === "/*" ? "com" : "str");
        i = end + close.length;
        open = null;
        continue;
      }
      TOKEN.lastIndex = i;
      const m = TOKEN.exec(line);
      if (!m) { push(line.slice(i), null); break; }
      push(line.slice(i, m.index), null);
      const tok = m[0];
      let k = null;
      if (tok === '"""' || tok === "'''") { if (lang === "py") { open = tok; push(tok, "str"); i = m.index + 3; continue; } k = "str"; }
      else if (tok === "`" && lang === "js") { open = "`"; push(tok, "str"); i = m.index + 1; continue; }
      else if (tok === "/*" && lang === "js") { open = "/*"; push(tok, "com"); i = m.index + 2; continue; }
      else if (tok[0] === '"' || tok[0] === "'") k = lang === "json" && /^\s*:/.test(line.slice(m.index + tok.length)) ? "key" : "str";
      else if (tok[0] === "#") k = lang === "js" || lang === "json" ? null : "com";
      else if (tok.startsWith("//")) k = lang === "js" ? "com" : null;
      else if (/^\d/.test(tok)) k = "num";
      else if (tok[0] === "@") k = lang === "py" || lang === "js" ? "dec" : null;
      else if (lang === "py" && PY_KW.has(tok)) k = "kw";
      else if (lang === "js" && JS_KW.has(tok)) k = "kw";
      else if (lang === "docker" && DOCKER_KW.has(tok)) k = "kw";
      else if ((lang === "json" || lang === "yaml") && /^(true|false|null)$/.test(tok)) k = "kw";
      else if (/^[A-Z][A-Za-z0-9_]*$/.test(tok) && (lang === "py" || lang === "js")) k = "type";
      else if (/^\s*(def|class|function)\s+$/.test(line.slice(0, m.index).split(/\b(?=def|class|function)/).pop() || "")) k = "fn";
      if (k === null && lang === "yaml" && /^\s*[\w.-]+$/.test(line.slice(0, m.index + tok.length)) && line.slice(m.index + tok.length).startsWith(":")) k = "key";
      push(tok, k);
      i = m.index + tok.length;
      if (tok.length === 0) i += 1;
    }
    out.push(parts.length ? parts : [{ t: "", k: null }]);
  }
  return out;
}
