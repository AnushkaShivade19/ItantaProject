"""
Structured logger for the Agentic Framework (NFR-02).

Every event goes to two places:

* ``logs/framework.log`` — human-readable, timestamped text log;
* the append-only ``events`` table — structured, indexed by
  ``(run_id, id)`` so the dashboard polls *incrementally* (``after_id``)
  instead of re-reading a whole log file every 700 ms.

The database sink is registered by ``StateManager`` at start-up
(``set_event_sink``) to avoid an import cycle. If the database is
unavailable the event is still written to the text log — logging must
never crash a run.
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).parent.parent
LOGS_DIR = ROOT / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)
# Legacy per-run JSONL directory (pre-database); still read by the importer.
EVENTS_DIR = LOGS_DIR / "events"

_LOG_PATH = LOGS_DIR / "framework.log"
_ALLOWED_PY_LEVELS = {"info", "warning", "error", "debug"}

_sink: Callable[[dict[str, Any]], int] | None = None


def _root_logger() -> logging.Logger:
    """Initialise and return the framework's text logger."""
    logger = logging.getLogger("agentic")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s | %(levelname)-5s | %(name)s | %(message)s")
    fh = logging.FileHandler(_LOG_PATH, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)
    stream = sys.stdout
    try:  # Windows consoles default to cp1252 — never let a "→" crash a run
        stream.reconfigure(errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass
    sh = logging.StreamHandler(stream)
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    return logger


log = _root_logger()


def set_event_sink(sink: Callable[[dict[str, Any]], int] | None) -> None:
    """Register the persistent event store (``RunRepository.insert_event``)."""
    global _sink  # noqa: PLW0603
    _sink = sink


def event(run_id: str, level: str, agent: str, message: str, **extra: Any) -> dict[str, Any]:
    """
    Emit a structured event to the text log and the ``events`` table.

    Args:
        run_id (str): The run ID (``"system"`` for framework-level events).
        level (str): info | success | warn | error | running.
        agent (str): Emitting agent / component.
        message (str): Human-readable message.
        **extra: Structured metadata stored with the event.

    Returns:
        dict[str, Any]: The event (with ``id`` when persisted).
    """
    ev: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "run_id": run_id,
        "level": level,
        "agent": agent,
        "message": message,
        **{k: v for k, v in extra.items() if v is not None},
    }
    py_level = level.lower() if level.lower() in _ALLOWED_PY_LEVELS else "info"
    getattr(log, py_level)(f"[{run_id[:8]}][{agent}] {message}")
    if _sink is not None:
        try:
            ev["id"] = _sink(ev)
        except Exception as exc:  # noqa: BLE001 — logging must never break a run
            log.warning(f"event not persisted ({exc.__class__.__name__}: {exc})")
    return ev


def read_events(run_id: str, after_id: int | None = None, limit: int | None = None) -> list[dict[str, Any]]:
    """
    Events for a run, oldest first.

    Args:
        run_id (str): The run ID.
        after_id (int | None): Only events with a greater id (incremental polling).
        limit (int | None): Maximum number of events.

    Returns:
        list[dict[str, Any]]: Event dictionaries (``id``, ``ts``, ``level`` …).
    """
    from db.repository import RunRepository

    return RunRepository().events(run_id, after_id=after_id, limit=limit)


def read_events_since(run_id: str, since_ts: str | None = None) -> list[dict[str, Any]]:
    """Events strictly newer than an ISO timestamp (kept for API compatibility)."""
    from db.repository import RunRepository

    return RunRepository().events(run_id, since_ts=since_ts)
