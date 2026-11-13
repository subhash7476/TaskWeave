"""Restart recovery: re-queue, re-attach or fail the jobs found on disk at start-up.

A mixin of ``JobManager`` (``jobs.py``): the methods use the manager's state and lock exactly as
they did when they lived in that class, and nothing else creates this class."""

from __future__ import annotations

import json
from typing import Any

from . import permissions, runner
from .job_common import (
    FAILED,
    QUEUED,
    RUNNING,
    _now,
    _public_error_code,
    _safe_filesystem_error,
    log,
    valid_job_id,
)
from .providers.base import ProviderError


class RecoveryMixin:
    def _recover(self) -> None:
        found: list[dict[str, Any]] = []
        for entry in self.jobs_dir.iterdir():
            if not entry.is_dir() or not valid_job_id(entry.name):
                continue
            try:
                meta = json.loads((entry / "metadata.json").read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(meta, dict) or meta.get("job_id") != entry.name:
                continue
            found.append(meta)
        found.sort(key=lambda m: m.get("created_at", ""))
        for meta in found:
            self._jobs[meta["job_id"]] = meta
        for meta in found:
            job_id, status = meta["job_id"], meta.get("status")
            unknown_provider = self._unknown_recovered_provider(meta)
            if unknown_provider is not None:
                try:
                    self._fail_unknown_recovered_provider(job_id, unknown_provider)
                except OSError as exc:
                    log.exception("could not persist unknown-provider recovery for %s", job_id)
                    self._mark_recovery_persistence_failure(
                        job_id, FAILED, "unknown_provider_after_restart", exc
                    )
                continue
            if status == QUEUED:
                if self._file(job_id, "prompt.txt").exists():
                    self._queue.append(job_id)
                else:
                    try:
                        self._finish(
                            job_id, FAILED, reason="prompt_missing_after_restart"
                        )
                    except OSError as exc:
                        log.exception("could not persist prompt recovery for %s", job_id)
                        self._mark_recovery_persistence_failure(
                            job_id, FAILED, "prompt_missing_after_restart", exc
                        )
            elif status == RUNNING:
                pid = meta.get("pid")
                if pid and runner.is_same_process(pid, meta.get("pid_create_time")):
                    mode_problem = self._recovered_mode_problem(meta)
                    if mode_problem is not None:
                        self._stop_recovered_job_above_cap(job_id, mode_problem)
                        continue
                    log.info("re-attached to running job %s", job_id)
                    try:
                        self._save(job_id, reattached=True)
                    except OSError:
                        # The process is still alive and remains tracked in
                        # memory; only the informational reattach flag was not
                        # durable. The original on-disk state still says RUNNING,
                        # so a later restart will re-attach again.
                        log.exception("could not persist reattach flag for %s", job_id)
                else:
                    try:
                        self._finish(job_id, FAILED, reason="server_restarted")
                    except OSError as exc:
                        log.exception("could not persist restart outcome for %s", job_id)
                        self._mark_recovery_persistence_failure(
                            job_id, FAILED, "server_restarted", exc
                        )
        # Warm the CLI probes before launch so the first queued job does not run
        # slow subprocesses while the manager lock is held.
        for queued_id in list(self._queue):
            try:
                self._probe_provider(self._provider_for(self._jobs[queued_id]))
            except (ProviderError, OSError):
                pass

    def _recovered_mode_problem(self, meta: dict[str, Any]) -> str | None:
        """Why a job found running may not keep running under this server's permission cap, or None.

        The cap changes only with a restart, so recovery is where a lowered cap meets work that is
        already running. Queued work gets the same check when it launches (job_process._launch).
        """
        try:
            permissions.check_allowed(self._job_mode(meta), self.config.max_permission_mode)
        except permissions.ModeError as exc:
            return str(exc)
        return None

    def _stop_recovered_job_above_cap(self, job_id: str, problem: str) -> None:
        """Stop a running job whose mode this server no longer permits, instead of re-attaching to it."""
        log.warning("job %s was running in a mode above the permission cap; stopping it", job_id)
        stopped = self._terminate(job_id, FAILED, "permission_mode_rejected")
        if stopped is True:
            try:
                self._finish(job_id, FAILED, reason="permission_mode_rejected", error=problem)
            except OSError as exc:
                log.exception("could not persist the permission outcome for %s", job_id)
                self._mark_recovery_persistence_failure(job_id, FAILED, "permission_mode_rejected", exc)
        elif stopped is False:
            # Still tracked as running: the watchdog finishes it as failed once the process is gone,
            # and its timeout applies as for any re-attached job.
            try:
                self._mark_termination_pending(
                    job_id, FAILED, "permission_mode_rejected",
                    problem + " The process tree could not be confirmed stopped; will retry.",
                )
            except OSError:
                log.exception("could not persist the pending stop for %s", job_id)

    def _unknown_recovered_provider(self, meta: dict[str, Any]) -> object | None:
        """A non-empty provider that this release cannot run, or None when valid.

        Missing/empty provider metadata keeps the legacy Claude meaning.
        """
        value = meta.get("provider")
        if value is None or value == "":
            return None
        if isinstance(value, str) and self.providers.has(value):
            return None
        return value

    def _fail_unknown_recovered_provider(self, job_id: str, value: object) -> None:
        shown = value if isinstance(value, str) else type(value).__name__
        with self._lock:
            self._procs.pop(job_id, None)
            self._save(
                job_id,
                status=FAILED,
                reason="unknown_provider_after_restart",
                error_code="unknown_provider_after_restart",
                error=(
                    f"Recovered job metadata records unsupported provider {shown!r}; "
                    "its output will not be parsed as Claude."
                ),
                finished_at=_now(),
                termination_pending=False,
                pending_terminal_status=None,
                pending_terminal_reason=None,
            )

    def _mark_recovery_persistence_failure(
        self,
        job_id: str,
        desired_status: str,
        desired_reason: str,
        exc: OSError,
    ) -> None:
        """Keep a non-successful in-memory outcome when recovery cannot be saved.

        The on-disk metadata is deliberately left untouched: it is the durable
        state a later restart can retry from. No new process is launched and no
        success state is invented. The in-memory record is degraded to the
        intended terminal status and marks that persistence is pending.
        """
        with self._lock:
            self._procs.pop(job_id, None)
            meta = self._jobs[job_id]
            meta.update(
                status=desired_status,
                reason=desired_reason,
                error_code=_public_error_code(desired_reason),
                error=(
                    "Recovery outcome could not be persisted; the job is not "
                    "reported as successful."
                ),
                finished_at=meta.get("finished_at") or _now(),
                recovery_pending=True,
                recovery_desired_status=desired_status,
                recovery_desired_reason=desired_reason,
                recovery_persistence_error=_safe_filesystem_error(exc),
                termination_pending=False,
                pending_terminal_status=None,
                pending_terminal_reason=None,
            )
