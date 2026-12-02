"""
Release Agent — final SDLC stage: packaging + workflow summary (NFR-06).

Deterministic (no LLM calls):

1. **Packaging** — if the generated project lacks them, writes
   ``requirements.txt`` (inferred from imports), a ``Dockerfile`` and a
   ``docker-compose.yml`` with a health check, and a ``README.md``.
2. **Reporting** — builds the workflow summary (tasks completed / skipped,
   files generated, tests passed / failed, total API calls, human
   interventions) and writes ``docs/summary_report.{json,md}`` plus a copy
   of the activity log.
"""

from __future__ import annotations

import re
from typing import Any

from core.reporting import write_summary
from core.workspace import Workspace

from .base_agent import BaseAgent

# import name -> pip package
KNOWN_PACKAGES: dict[str, str] = {
    "fastapi": "fastapi", "uvicorn": "uvicorn", "pydantic": "pydantic",
    "sqlalchemy": "sqlalchemy", "requests": "requests", "httpx": "httpx",
    "jwt": "pyjwt", "jose": "python-jose", "passlib": "passlib", "bcrypt": "bcrypt",
    "motor": "motor", "pymongo": "pymongo", "aiohttp": "aiohttp", "flask": "flask",
    "dotenv": "python-dotenv", "yaml": "pyyaml", "pandas": "pandas", "numpy": "numpy",
    "redis": "redis", "email_validator": "email-validator", "multipart": "python-multipart",
    "respx": "respx", "pytest_asyncio": "pytest-asyncio", "mongomock": "mongomock",
}
IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)
FASTAPI_APP_RE = re.compile(r"^(\w+)\s*=\s*FastAPI\(", re.MULTILINE)


class ReleaseAgent(BaseAgent):
    """Packages the generated project and writes the summary report."""

    name = "release"

    async def execute(self, run_id: str, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        """
        Package the project and produce the final report.

        Args:
            run_id (str): The run ID.

        Returns:
            dict[str, Any]: Summary.
        """
        run = self.state.get(run_id)
        ws = Workspace(run_id)
        rcfg = self.config.get("release", {}) or {}
        written: list[str] = []
        py_files = [f for f in ws.list_files() if f.endswith(".py")]

        if py_files and not ws.read("requirements.txt"):
            written.append(ws.write_direct("requirements.txt", self._requirements(ws, py_files)))
        if rcfg.get("generate_docker", True) and py_files:
            entry = self._fastapi_entry(ws, py_files)
            if not ws.read("Dockerfile"):
                written.append(ws.write_direct("Dockerfile", self._dockerfile(entry)))
            if not ws.read("docker-compose.yml"):
                written.append(ws.write_direct("docker-compose.yml", self._compose(run, entry)))
            if not ws.read(".dockerignore"):
                written.append(ws.write_direct(".dockerignore", ".staging\n__pycache__\n.pytest_cache\ndocs\n"))
        if rcfg.get("generate_readme", True) and not ws.read("README.md"):
            written.append(ws.write_direct("README.md", self._readme(run, ws)))
        if written:
            self.state.bump_metric(run_id, "files_written", len(written))
            self.log(run_id, f"packaging · {len(written)} file(s) generated")

        run = self.state.get(run_id)
        summary, paths = write_summary(run)
        self.state.set_summary(run_id, summary)
        t = summary["tasks"]
        msg = (f"release: {t['completed']}/{t['total']} tasks · {summary['files_generated']} files · "
               f"tests {summary['tests']['passed']}/{summary['tests']['total']} · "
               f"{summary['api_calls']['total']} API calls")
        self.log(run_id, msg, level="success", artifacts=paths)
        return {"summary": msg}

    # ------------------------------------------------------------------ packaging
    @staticmethod
    def _requirements(ws: Workspace, py_files: list[str]) -> str:
        local = {f.split("/")[0].removesuffix(".py") for f in py_files}
        pkgs = {"pytest"}
        for rel in py_files:
            for mod in IMPORT_RE.findall(ws.read(rel) or ""):
                if mod in KNOWN_PACKAGES and mod not in local:
                    pkgs.add(KNOWN_PACKAGES[mod])
        if "fastapi" in pkgs:
            pkgs |= {"uvicorn", "httpx"}  # server + TestClient
        return "\n".join(sorted(pkgs)) + "\n"

    @staticmethod
    def _fastapi_entry(ws: Workspace, py_files: list[str]) -> str | None:
        for rel in py_files:
            if rel.startswith("tests/"):
                continue
            m = FASTAPI_APP_RE.search(ws.read(rel) or "")
            if m:
                return rel.removesuffix(".py").replace("/", ".") + ":" + m.group(1)
        return None

    @staticmethod
    def _dockerfile(entry: str | None) -> str:
        cmd = (f'CMD ["uvicorn", "{entry}", "--host", "0.0.0.0", "--port", "8000"]'
               if entry else 'CMD ["python", "-m", "pytest", "-q"]')
        return (
            "FROM python:3.11-slim\n"
            "WORKDIR /app\n"
            "ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app\n"
            "COPY requirements.txt .\n"
            "RUN pip install --no-cache-dir -r requirements.txt\n"
            "COPY . .\n"
            "EXPOSE 8000\n"
            f"{cmd}\n"
        )

    @staticmethod
    def _compose(run: Any, entry: str | None) -> str:
        name = re.sub(r"[^a-z0-9-]", "-", str((run.specification or {}).get("project_name") or "app").lower())
        health = (
            "    healthcheck:\n"
            "      test: [\"CMD\", \"python\", \"-c\", \"import urllib.request; urllib.request.urlopen('http://localhost:8000/docs')\"]\n"
            "      interval: 10s\n      timeout: 5s\n      retries: 5\n"
            if entry else ""
        )
        ports = '    ports:\n      - "8000:8000"\n' if entry else ""
        return f"services:\n  {name}:\n    build: .\n{ports}{health}"

    @staticmethod
    def _readme(run: Any, ws: Workspace) -> str:
        spec = run.specification or {}
        return "\n".join([
            f"# {spec.get('project_name', 'Generated project')}",
            "",
            str(spec.get("summary") or spec.get("description") or ""),
            "",
            "Generated by the Agentic AI Software Development Framework (TDD-first).",
            "",
            "## Run tests",
            "```bash\npip install -r requirements.txt\npython -m pytest -q\n```",
            "",
            "## Run with Docker",
            "```bash\ndocker compose up --build\n```",
            "",
            "## Artifacts",
            "See `docs/` for the specification, architecture, implementation plan, "
            "summary report and activity log.",
            "",
            "## Features",
            *[f"- {f}" for f in spec.get("features", [])],
        ]) + "\n"
