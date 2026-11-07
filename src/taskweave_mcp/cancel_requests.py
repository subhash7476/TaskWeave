"""Cancel requests and the server heartbeat: how the control center talks to the MCP server.

The control center is a separate process with no JobManager. It asks for a cancel by writing
``cancel.request`` in the job's folder; the server's watchdog sees the file for a job it owns and runs
its normal cancel path. The server also writes ``server.json`` (a heartbeat) in the jobs folder so the
control center can tell whether a request will be honoured now or when the server next starts.

Everything here is best effort and fail-closed: a request file is only ever a request to cancel that
one job, its content is not trusted, and links are never followed.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import fsutil
from .pathing import is_link_like, resolves_within

REQUEST_FILE = "cancel.request"
HEARTBEAT_FILE = "server.json"
HEARTBEAT_EVERY_SECONDS = 5.0
HEARTBEAT_STALE_SECONDS = 15.0
MAX_REQUEST_BYTES = 4096
SOURCE_CONTROL_CENTER = "control_center"

_JOB_ID = re.compile(r"^[0-9a-f]{32}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_atomic(path: Path, text: str) -> None:
    fsutil.write_text_atomic(path, text)


def _safe_job_dir(jobs_dir: Path, job_id: str) -> Path | None:
    """The job's folder when it is a real directory inside the jobs folder, else None."""
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
        return None
    job_dir = Path(jobs_dir) / job_id
    if is_link_like(job_dir) or not job_dir.is_dir() or not resolves_within(job_dir, Path(jobs_dir)):
        return None
    return job_dir


def write_request(jobs_dir: Path, job_id: str, source: str = SOURCE_CONTROL_CENTER) -> bool:
    """Ask the server to cancel a job. False when the job folder is not a safe, real directory."""
    job_dir = _safe_job_dir(jobs_dir, job_id)
    if job_dir is None:
        return False
    target = job_dir / REQUEST_FILE
    if is_link_like(target):
        return False
    _write_atomic(target, json.dumps({"requested_at": _now(), "source": source}))
    return True


def pending(job_dir: Path) -> bool:
    """True when a cancel request file exists (a regular file, never a link)."""
    path = Path(job_dir) / REQUEST_FILE
    try:
        return path.is_file() and not is_link_like(path)
    except OSError:
        return False


def read_request(job_dir: Path) -> dict[str, Any]:
    """The request's recorded time and source; unreadable or oversized content yields defaults."""
    path = Path(job_dir) / REQUEST_FILE
    try:
        if is_link_like(path) or path.stat().st_size > MAX_REQUEST_BYTES:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, Any] = {}
    if isinstance(data.get("requested_at"), str) and len(data["requested_at"]) <= 64:
        out["requested_at"] = data["requested_at"]
    return out


def clear(job_dir: Path) -> None:
    """Remove the request file for this job only; a link is removed as a link, never followed."""
    path = Path(job_dir) / REQUEST_FILE
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


# ---------------------------------------------------------------- heartbeat


def write_heartbeat(jobs_dir: Path, *, started_at: str, version: str, extra: dict | None = None) -> None:
    """``extra`` adds the settings file the server reads (job_policy._settings_report), for Health."""
    payload = {"pid": os.getpid(), "started_at": started_at, "heartbeat_at": _now(), "version": version,
               **(extra or {})}
    _write_atomic(Path(jobs_dir) / HEARTBEAT_FILE, json.dumps(payload))


def clear_heartbeat(jobs_dir: Path) -> None:
    """Remove our own heartbeat on a clean stop (never another server's)."""
    path = Path(jobs_dir) / HEARTBEAT_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("pid") == os.getpid():
            path.unlink()
    except (OSError, ValueError):
        pass


def read_heartbeat(jobs_dir: Path, now: float | None = None) -> dict[str, Any] | None:
    """The heartbeat of a server that wrote it recently, or None."""
    path = Path(jobs_dir) / HEARTBEAT_FILE
    try:
        if is_link_like(path) or path.stat().st_size > MAX_REQUEST_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        beat = datetime.fromisoformat(data["heartbeat_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if beat.tzinfo is None:
        beat = beat.replace(tzinfo=timezone.utc)
    age = (now if now is not None else time.time()) - beat.timestamp()
    return data if -HEARTBEAT_STALE_SECONDS <= age <= HEARTBEAT_STALE_SECONDS else None


def server_running(jobs_dir: Path, now: float | None = None) -> bool:
    """True when a server wrote its heartbeat recently."""
    return read_heartbeat(jobs_dir, now) is not None
