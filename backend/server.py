"""
FastAPI backend — exposes the Agentic Framework over HTTP.

Run lifecycle:  create -> start -> (awaiting_input <-> human decision) -> completed
Human-in-the-loop endpoints:
  POST /api/runs/{id}/answer    clarification answers (Intake)
  POST /api/runs/{id}/decision  plan / code / escalation checkpoints
  POST /api/runs/{id}/abort     stop the run, discard staged changes
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from fastapi import APIRouter, BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict
from starlette.middleware.cors import CORSMiddleware

from core import hitl
from core.logger import event, read_events, read_events_since
from core.orchestrator import Orchestrator
from core.reporting import build_summary
from core.state_manager import RunStatus, state_manager
from core.workspace import CHECKPOINTS_DIRNAME, STAGING_DIRNAME

ROOT_DIR: Path = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

# ---- Persistence ----
# Runs, tasks, events, approvals, LLM calls, findings and checkpoints live in a
# relational database (see db/). SQLite file by default — no server needed
# (NFR-04); set DATABASE_URL=postgresql+psycopg://… for PostgreSQL.
from db.engine import describe as describe_db  # noqa: E402

# ---- App + router ----
app: FastAPI = FastAPI(title="Agentic AI Framework", version="0.8.0")
api_router: APIRouter = APIRouter(prefix="/api")

CONFIG_PATH: Path = ROOT_DIR / "config" / "config.yaml"


def _load_config() -> dict[str, Any]:
    """
    Load the framework configuration from the YAML file.

    Returns:
        dict[str, Any]: The parsed configuration data.
    """
    with CONFIG_PATH.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


_config_cache: dict[str, Any] = _load_config()
orchestrator: Orchestrator = Orchestrator(state=state_manager, config=_config_cache)


@app.on_event("startup")
async def recover_interrupted_runs() -> None:
    """Crash recovery: runs a dead process left 'running' are marked failed."""
    recovered = state_manager.recover_interrupted(older_than_s=600)
    if recovered:
        event("system", "warn", "state", f"recovered {len(recovered)} interrupted run(s) on startup")


# ================= Models =================
class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: str
    framework: str
    version: str
    phase: str
    groq_key_configured: bool
    database: dict[str, str] = {}
    memory_mb: float | None = None
    active_runs: int = 0
    timestamp: str


class PhaseInfo(BaseModel):
    id: str
    title: str
    status: str
    description: str


class PipelineNode(BaseModel):
    name: str
    label: str
    desc: str


class AgentSpec(BaseModel):
    name: str
    model: str
    temperature: float
    description: str


class ReloadResponse(BaseModel):
    reloaded: bool
    framework: dict[str, Any]


class RootResponse(BaseModel):
    message: str


class RunsResponse(BaseModel):
    runs: list[dict[str, Any]]


class CreateRunRequest(BaseModel):
    spec_input: str = ""


class CreateRunResponse(BaseModel):
    run: dict[str, Any]


class StartRunResponse(BaseModel):
    started: bool
    run_id: str


class RunDetailResponse(BaseModel):
    run: dict[str, Any]
    events: list[dict[str, Any]]
    last_event_id: int | None = None


class AnswerPayload(BaseModel):
    id: str
    question: str
    answer: str


class AnswerRunRequest(BaseModel):
    answers: list[AnswerPayload]


class AnswerRunResponse(BaseModel):
    accepted: int
    run_id: str
    resumed: bool


# ================= Endpoints =================
@api_router.get("/", response_model=RootResponse)
async def root() -> RootResponse:
    """
    Root endpoint for the API.

    Returns:
        RootResponse: A welcome message indicating the service is online.
    """
    return RootResponse(message="Agentic AI Framework — SDLC pipeline online.")


@api_router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    """
    Health check endpoint.

    Returns:
        HealthResponse: Current health status, framework version, phase, and timestamp.
    """
    return HealthResponse(
        status="ok",
        framework=_config_cache["framework"]["name"],
        version=_config_cache["framework"]["version"],
        phase="sdlc-pipeline",
        groq_key_configured=bool(os.environ.get("GROQ_API_KEY")),
        database=describe_db(),
        memory_mb=_rss_mb(),
        active_runs=len(_active_runs),
        timestamp=datetime.now(timezone.utc).isoformat(),
    )


def _rss_mb() -> float | None:
    """Resident memory of this process in MB (Linux /proc; None elsewhere)."""
    try:
        with open("/proc/self/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024, 1)
    except OSError:
        return None
    return None


@api_router.get("/config")
async def get_config() -> dict[str, Any]:
    """
    Retrieve the current framework configuration.

    Returns:
        dict[str, Any]: The cached configuration object.
    """
    return _config_cache


@api_router.post("/config/reload", response_model=ReloadResponse)
async def reload_config() -> ReloadResponse:
    """
    Reload the configuration from the YAML file and reinitialize the orchestrator.

    Returns:
        ReloadResponse: Indicates if the reload was successful and provides the new framework config.
    """
    global _config_cache, orchestrator  # noqa: PLW0603
    _config_cache = _load_config()
    orchestrator = Orchestrator(state=state_manager, config=_config_cache)
    return ReloadResponse(reloaded=True, framework=_config_cache["framework"])


@api_router.get("/pipeline", response_model=list[PipelineNode])
async def get_pipeline() -> list[PipelineNode]:
    """
    Retrieve the structure of the agentic pipeline.

    Returns:
        list[PipelineNode]: A list of nodes describing the pipeline stages.
    """
    return [PipelineNode(**node) for node in orchestrator.describe_pipeline()]


@api_router.get("/agents", response_model=list[AgentSpec])
async def list_agents() -> list[AgentSpec]:
    """
    List all configured agents.

    Returns:
        list[AgentSpec]: A list of agent specifications including their models and temperatures.
    """
    return [
        AgentSpec(name=name, **spec) for name, spec in _config_cache["agents"].items()
    ]


@api_router.get("/phases", response_model=list[PhaseInfo])
async def list_phases() -> list[PhaseInfo]:
    """
    List all framework implementation phases and their statuses.

    Returns:
        list[PhaseInfo]: A list of phases describing the progress of the framework.
    """
    stages = [
        ("requirements", "Requirements", "Intake agent · clarifying questions · structured spec"),
        ("design", "Design", "Architect agent · folder layout, modules, data models, API contracts"),
        ("planning", "Planning + human review", "Planner agent · atomic tasks · plan approval checkpoint"),
        ("test-first", "Test-first (TDD red)", "QA agent · failing tests written and verified first"),
        ("implementation", "Implementation + diff review", "Designer/Coder stage code · code-review checkpoint"),
        ("verification", "Verification", "Validator · tests, lint, type checks"),
        ("recovery", "Recovery + escalation", "Targeted fixes · bounded retries · human escalation"),
        ("release", "Release", "Docker packaging · workflow summary report"),
    ]
    return [PhaseInfo(id=i, title=t, status="complete", description=d) for i, t, d in stages]


# ---------------- Run lifecycle ----------------
@api_router.get("/runs", response_model=RunsResponse)
async def list_runs(limit: int = 50, offset: int = 0, status: str | None = None) -> RunsResponse:
    """
    List runs as lightweight summaries (newest first, paginated).

    Only indexed scalar columns + task counts are returned — fetch
    ``/runs/{id}`` for the full document.
    """
    limit = max(1, min(limit, 200))
    return RunsResponse(runs=state_manager.list(limit=limit, offset=max(0, offset), status=status))


@api_router.delete("/runs/{run_id}")
async def delete_run(run_id: str) -> dict[str, Any]:
    """Delete a run and all of its rows (ON DELETE CASCADE). Generated files stay on disk."""
    run = state_manager.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if run.status == RunStatus.running or run_id in _active_runs:
        raise HTTPException(status_code=409, detail="run is executing — abort it first")
    state_manager.delete(run_id)
    return {"deleted": True, "run_id": run_id}


@api_router.get("/analytics")
async def analytics() -> dict[str, Any]:
    """Cross-run statistics: pass rates, LLM usage per agent, guardrail hits, decisions."""
    return state_manager.repo.analytics()


@api_router.post("/runs", response_model=CreateRunResponse)
async def create_run(req: CreateRunRequest) -> CreateRunResponse:
    """
    Create a new run with the provided project specification input.

    Args:
        req (CreateRunRequest): The request containing the natural-language specification.

    Returns:
        CreateRunResponse: The created run object.
    """
    run = state_manager.create(spec_input=req.spec_input)
    return CreateRunResponse(run=run.model_dump(mode="json"))


@api_router.post("/runs/{run_id}/start", response_model=StartRunResponse)
async def start_run(run_id: str, background_tasks: BackgroundTasks) -> StartRunResponse:
    """
    Start the orchestrator pipeline for a specific run in the background.

    Args:
        run_id (str): The ID of the run to start.
        background_tasks (BackgroundTasks): FastAPI background tasks object.

    Returns:
        StartRunResponse: Indicates whether the run was started successfully.
    """
    run = state_manager.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if run.status == RunStatus.running:
        raise HTTPException(status_code=409, detail="run already in progress")
    if run.status == RunStatus.awaiting_input:
        raise HTTPException(status_code=409, detail="run is waiting for a human decision")
    if run.status in (RunStatus.completed, RunStatus.aborted):
        raise HTTPException(status_code=409, detail=f"run already {run.status.value}")
    background_tasks.add_task(_execute_run, run_id)
    return StartRunResponse(started=True, run_id=run_id)


@api_router.get("/runs/{run_id}", response_model=RunDetailResponse)
async def get_run(run_id: str, after_id: int | None = None, since: str | None = None) -> RunDetailResponse:
    """
    Run document + activity-log events.

    Args:
        run_id (str): The ID of the run.
        after_id (int | None): Return only events with ``id > after_id``
            (incremental polling; served by the ``(run_id, id)`` index).
        since (str | None): Legacy ISO-timestamp filter.

    Returns:
        RunDetailResponse: Run, new events and ``last_event_id`` for the next poll.
    """
    run = state_manager.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if after_id is not None:
        events = read_events(run_id, after_id=after_id)
    elif since:
        events = read_events_since(run_id, since)
    else:
        events = read_events(run_id)
    last_id = events[-1]["id"] if events else after_id
    return RunDetailResponse(run=run.model_dump(mode="json"), events=events, last_event_id=last_id)


# Project-output sandbox root — used to safely serve generated files.
OUTPUT_ROOT: Path = ROOT_DIR / "output_projects"


class FileContentResponse(BaseModel):
    path: str
    bytes: int
    content: str


@api_router.get("/runs/{run_id}/file", response_model=FileContentResponse)
async def get_run_file(run_id: str, path: str) -> FileContentResponse:
    """Return the contents of a file generated by an agent (e.g. a pytest test)."""
    run = state_manager.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    # Constrain access to this run's output directory only.
    base = (OUTPUT_ROOT / run_id).resolve()
    target = (
        (ROOT_DIR / path).resolve()
        if path.startswith("output_projects")
        else (base / path).resolve()
    )
    if not target.is_relative_to(base):
        raise HTTPException(status_code=400, detail="path outside run sandbox")
    if not target.is_file():
        # Workspace folder gone (cleaned up, other machine): serve the database copy.
        stored = state_manager.repo.project_file(run_id, target.relative_to(base).as_posix())
        if stored is None:
            raise HTTPException(status_code=404, detail="file not found")
        return FileContentResponse(path=target.relative_to(base).as_posix(), bytes=len(stored), content=stored)
    text = target.read_text(encoding="utf-8")
    return FileContentResponse(
        path=str(target.relative_to(ROOT_DIR.parent)), bytes=len(text), content=text
    )


@api_router.get("/runs/{run_id}/preview/{path:path}")
async def preview_run_file(run_id: str, path: str) -> FileResponse:
    """Serve raw static files for live preview."""
    run = state_manager.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")

    # Constrain access to this run's output directory only.
    base = (OUTPUT_ROOT / run_id).resolve()
    target = (
        (ROOT_DIR / path).resolve()
        if path.startswith("output_projects")
        else (base / path).resolve()
    )

    if not target.is_relative_to(base):
        raise HTTPException(status_code=400, detail="path outside run sandbox")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="file not found")

    return FileResponse(target)


class AllFilesResponse(BaseModel):
    files: dict[str, str]


@api_router.get("/runs/{run_id}/files/all", response_model=AllFilesResponse)
async def get_all_run_files(run_id: str) -> AllFilesResponse:
    """Return all generated text files as a dictionary for Sandpack."""
    run = state_manager.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")

    base = (OUTPUT_ROOT / run_id).resolve()
    files_dict = {}
    if not base.exists():  # project only in the database
        return AllFilesResponse(files={f["path"]: f["content"] for f in state_manager.repo.project_files(run_id)})
    if base.exists():
        for p in base.rglob("*"):
            if p.is_file() and not p.name.startswith("."):
                rel = p.relative_to(base)
                if rel.parts and rel.parts[0] in {STAGING_DIRNAME, CHECKPOINTS_DIRNAME, "__pycache__", ".pytest_cache"}:
                    continue
                try:
                    files_dict[str(rel).replace("\\", "/")] = p.read_text(
                        encoding="utf-8"
                    )
                except UnicodeDecodeError:
                    pass  # Skip binary files like images

    return AllFilesResponse(files=files_dict)


@api_router.get("/runs/{run_id}/stored-files")
async def list_stored_files(run_id: str) -> dict[str, Any]:
    """Files of the project as stored in the database (no content)."""
    if state_manager.get(run_id) is None:
        raise HTTPException(status_code=404, detail="run not found")
    files = state_manager.repo.project_files(run_id, with_content=False)
    return {"files": files, "count": len(files), "bytes": sum(f["bytes"] for f in files)}


@api_router.get("/runs/{run_id}/download")
async def download_project(run_id: str) -> Response:
    """The generated project as a zip, built from the database copy."""
    from core.project_store import as_zip

    run = state_manager.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", (run.specification or {}).get("project_name") or run_id[:8]).strip("-") or "project"
    data = as_zip(run_id, state_manager.repo, name)
    if not data or len(data) <= 22:  # empty zip
        raise HTTPException(status_code=404, detail="no files stored for this run")
    return Response(content=data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}.zip"'})


@api_router.post("/runs/{run_id}/answer", response_model=AnswerRunResponse)
async def answer_run(
    run_id: str,
    req: AnswerRunRequest,
    background_tasks: BackgroundTasks,
) -> AnswerRunResponse:
    """Store clarification answers and resume the pipeline."""
    if state_manager.get(run_id) is None:
        raise HTTPException(status_code=404, detail="run not found")
    try:
        accepted = hitl.submit_answers(state_manager, run_id, [a.model_dump() for a in req.answers])
    except hitl.HITLError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    background_tasks.add_task(_execute_run, run_id)
    return AnswerRunResponse(accepted=accepted, run_id=run_id, resumed=True)


class DecisionRequest(BaseModel):
    decision: str
    feedback: str | None = None


class DecisionResponse(BaseModel):
    run_id: str
    kind: str
    decision: str
    resumed: bool


@api_router.post("/runs/{run_id}/decision", response_model=DecisionResponse)
async def decide_run(
    run_id: str, req: DecisionRequest, background_tasks: BackgroundTasks
) -> DecisionResponse:
    """
    Resolve the pending human checkpoint and resume the pipeline.

    * plan:        approve | reject (feedback -> re-plan)
    * code:        approve | reject (feedback -> regenerate)
    * escalation:  retry (feedback = guidance) | accept | abort
    """
    if state_manager.get(run_id) is None:
        raise HTTPException(status_code=404, detail="run not found")
    try:
        result = hitl.decide(state_manager, run_id, req.decision, req.feedback)
    except hitl.HITLError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result["resume"]:
        background_tasks.add_task(_execute_run, run_id)
    else:
        orchestrator.finalize_report(run_id)
    return DecisionResponse(run_id=run_id, kind=result["kind"],
                            decision=result["decision"], resumed=result["resume"])


@api_router.post("/runs/{run_id}/abort")
async def abort_run(run_id: str, rollback: bool = False) -> dict[str, Any]:
    """
    Abort a run (any state except completed). Staged changes are discarded.
    With ``?rollback=true`` the project is also restored to the last passing
    checkpoint once the current step has stopped (FR-17).
    """
    if state_manager.get(run_id) is None:
        raise HTTPException(status_code=404, detail="run not found")
    try:
        hitl.abort(state_manager, run_id, reason="aborted by user from API")
    except hitl.HITLError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    restored = None
    if rollback:
        restored = await _rollback_when_idle(run_id, None, resume=False)
    orchestrator.finalize_report(run_id)
    return {"aborted": True, "run_id": run_id, "rollback": restored}


class RollbackRequest(BaseModel):
    checkpoint_id: str | None = None  # None → last passing checkpoint
    resume: bool = False              # continue the pipeline from the checkpoint


@api_router.get("/runs/{run_id}/checkpoints")
async def list_checkpoints(run_id: str) -> dict[str, Any]:
    """List checkpoints (newest last) and the default rollback target."""
    run = state_manager.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    from core.checkpoints import last_passing

    lp = last_passing(run)
    return {"checkpoints": run.checkpoints, "last_passing": lp["id"] if lp else None,
            "rolled_back_to": run.rolled_back_to}


@api_router.post("/runs/{run_id}/rollback")
async def rollback_run(run_id: str, req: RollbackRequest,
                       background_tasks: BackgroundTasks) -> dict[str, Any]:
    """Abort (if needed) and restore a checkpoint; optionally resume from it."""
    run = state_manager.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if run.status not in (RunStatus.aborted, RunStatus.completed, RunStatus.failed):
        try:
            hitl.abort(state_manager, run_id, reason="abort before rollback")
        except hitl.HITLError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    result = await _rollback_when_idle(run_id, req.checkpoint_id, req.resume)
    if req.resume:
        background_tasks.add_task(_execute_run, run_id)
    return result


async def _rollback_when_idle(run_id: str, checkpoint_id: str | None, resume: bool) -> dict[str, Any]:
    """Wait (briefly) for an in-flight step to stop, then restore."""
    for _ in range(120):
        if run_id not in _active_runs:
            break
        await asyncio.sleep(0.5)
    try:
        return hitl.rollback(state_manager, run_id, checkpoint_id,
                             reason="rollback requested by user", resume=resume)
    except hitl.HITLError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@api_router.get("/runs/{run_id}/summary")
async def run_summary(run_id: str) -> dict[str, Any]:
    """Workflow summary (NFR-06) — stored report, or computed live."""
    run = state_manager.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    return run.summary_report or build_summary(run)


# ---------------- Background execution ----------------
# Pipelines run on their own event loop in a dedicated thread. Agents call
# blocking code (pytest/ruff/mypy subprocesses, file copies); on the web
# server's loop that froze every request — including the host's health
# check, which then restarted the instance and killed the run.
_pipeline_loop = asyncio.new_event_loop()
threading.Thread(target=_pipeline_loop.run_forever, name="pipeline-loop", daemon=True).start()


def _execute_run(run_id: str) -> None:
    """
    Schedule a run on the pipeline thread and return immediately.

    Args:
        run_id (str): The ID of the run to execute.
    """
    asyncio.run_coroutine_threadsafe(_pipeline(run_id), _pipeline_loop)


async def _pipeline(run_id: str) -> None:
    """Execute (or resume) one run's graph on the pipeline loop."""
    _active_runs.add(run_id)
    try:
        await orchestrator.run(run_id)
    except asyncio.CancelledError:
        event(run_id, "warn", "orchestrator", "run cancelled")
        raise
    except Exception as exc:  # noqa: BLE001
        event(run_id, "error", "orchestrator", f"fatal: {exc}")
        state_manager.update_run(run_id, status=RunStatus.failed)
        orchestrator.finalize_report(run_id)
    finally:
        _active_runs.discard(run_id)


# Runs whose graph invocation is currently executing in this process.
_active_runs: set[str] = set()


# ---- wire router + CORS ----
app.include_router(api_router)
app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger: logging.Logger = logging.getLogger(__name__)


@app.on_event("shutdown")
async def shutdown_db() -> None:
    """Dispose the database connection pool on shutdown."""
    from db.engine import reset_engine

    reset_engine()
