"""Shared by the job manager and its parts: job states, error codes, JobError and small helpers.

``jobs`` re-exports every name here, so ``from taskweave_mcp.jobs import JobError`` and the other
existing imports keep working.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from . import fsutil
from .providers.base import ProviderError

log = logging.getLogger("taskweave_mcp.jobs")

JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
STDERR_TAIL_CHARS = 8000
CARRY_CONTEXT_BYTES = 4000
CARRY_CONTEXT_MARKER = "TASKWEAVE_PREVIOUS_TURN"
THREADS_FILE = "threads.json"
THREAD_TOMBSTONE_DAYS = 365

QUEUED, RUNNING = "queued", "running"
# Not queued yet: the job waits for files the person uploads in the control center (uploads.py).
WAITING_FOR_FILES = "waiting_for_files"
COMPLETED, FAILED, TIMED_OUT, CANCELLED = "completed", "failed", "timed_out", "cancelled"
TERMINAL = {COMPLETED, FAILED, TIMED_OUT, CANCELLED}

# Stable, machine-readable codes for every MCP error response. Clients may branch on these
# without matching English messages; the codes are documented in README.md and only ever
# gain values (never change meaning) in a compatible release.
DEFAULT_ERROR_CODE = "invalid_request"
ERROR_CODES = frozenset({
    DEFAULT_ERROR_CODE,
    "invalid_job_id",
    "job_not_found",
    "invalid_thread_id",
    "thread_not_found",
    "thread_expired",
    "thread_ambiguous",
    "thread_conversation_mismatch",
    "carry_context_unavailable",
    "invalid_prompt",
    "prompt_too_long",
    "invalid_provider_options",
    "queue_full",
    "too_many_jobs",
    "budget_exceeded",
    "permission_mode_rejected",
    "model_not_allowed",
    "invalid_model",
    "invalid_effort",
    "cost_cap_not_enforceable",
    "cost_cap_above_limit",
    "invalid_cost_cap",
    "unknown_provider",
    "unknown_folder",
    "thread_folder_mismatch",
    "folder_ambiguous",
    "folder_conflict",
    "unsupported_provider_option",
    "unsupported_attachment",
    "invalid_artifact_id",
    "artifact_not_found",
    "invalid_artifact_encoding",
    "artifact_error",
    "filesystem_error",
    "provider_error",
})


class JobError(Exception):
    """A user-facing error (bad input, unknown job, queue full).

    ``code`` is a stable identifier from :data:`ERROR_CODES`; ``str(exc)`` stays the
    human-readable message so existing clients keep working unchanged.
    """

    def __init__(self, message: str, code: str = DEFAULT_ERROR_CODE):
        super().__init__(message)
        self.message = message
        self.code = code


def _provider_job_error(exc: ProviderError) -> JobError:
    """A provider error as a job error with a code from the public set."""
    code = exc.code if exc.code in ERROR_CODES else "provider_error"
    return JobError(exc.message, code=code)


def valid_job_id(job_id: object) -> bool:
    return isinstance(job_id, str) and JOB_ID_RE.fullmatch(job_id) is not None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_filesystem_error(exc: BaseException) -> str:
    """A client-facing persistence error without paths or raw filesystem text."""
    return f"filesystem_error:{type(exc).__name__}"


def _write_text_atomic(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` through a sibling temp file and ``os.replace``.

    A crash or a failing replace can leave the previous file intact and never a
    partially written one. The temp file is removed when the write or replace
    fails.
    """
    fsutil.write_text_atomic(path, text)


def _public_error_code(reason: str | None) -> str | None:
    """A provider-neutral outcome code for a finished job.

    ``reason`` keeps its historical, provider-specific value (for example
    ``claude_reported_error``) for backward compatibility. ``error_code`` never
    names a provider: a provider's own error envelope becomes
    ``provider_reported_error``, and every other failure keeps its existing
    reason as the machine-readable code.
    """
    if not reason:
        return None
    if reason.endswith("_reported_error"):
        return "provider_reported_error"
    return reason


def _parse(ts: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(ts) if ts else None
    except ValueError:
        return None


def _parse_utc(ts: str | None) -> datetime | None:
    """Parse an ISO timestamp for comparison, treating a missing zone as UTC."""
    value = _parse(ts)
    return value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None else value
