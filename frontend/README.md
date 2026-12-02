# Skynet — frontend

React 19 dashboard for the agent pipeline. Four columns: projects · agent graph · preview/code/output · chat & approvals.

## Run locally

```bash
yarn install            # or: npx yarn@1.22.22 install
yarn start              # http://localhost:3000
```

The backend address comes from `frontend/.env` (git-ignored):

```
REACT_APP_BACKEND_URL=http://localhost:8000
```

It is compiled into the bundle, so after changing it on Vercel you must redeploy.

## Build

```bash
yarn build              # outputs build/; CI=true treats lint warnings as errors (as on Vercel)
```

## Layout of `src/`

| Path | What it holds |
|---|---|
| `App.js` | Four-column shell, run selection, resizable widths |
| `components/ProjectRail.jsx` | New project, history, settings |
| `components/AgentRail.jsx` | Vertical agent graph with the live worker |
| `components/Workbench.jsx` | Preview · Code · Output tabs |
| `components/CodeBrowser.jsx` | File tree + highlighted code viewer |
| `components/ChatPanel.jsx` | Claude Code-style transcript, approvals, prompt box |
| `components/*Card.jsx` | Per-agent outputs (spec, plan, tests, code, checks, security…) |
| `hooks/useActiveRun.js` | Polls one run and its new events |
| `lib/transcript.js` | Turns the activity log into agent turns and tool calls |
| `lib/highlight.js` | Small syntax highlighter (Python, JS, JSON, YAML, Dockerfile) |
| `index.css` → `shell.css` → `theme.css` | Base styles → layout → final theme and motion |
