"""JobManager: queue, concurrency, persistence, restart recovery and timeout watchdog.

All state changes are written to <jobs_dir>/<job_id>/metadata.json. The manager has no
MCP dependency so it can be unit-tested directly.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import __version__, budget, cancel_requests, permissions, runner, thread_moves, uploads
from . import config as cfg
from .artifacts import ArtifactError, ArtifactStore
from .attachments import AttachmentError, AttachmentStore, coerce_requests
from .config import Config
from .job_common import (
    CANCELLED,
    CARRY_CONTEXT_BYTES,
    CARRY_CONTEXT_MARKER,
    COMPLETED,
    DEFAULT_ERROR_CODE,
    ERROR_CODES,
    FAILED,
    JOB_ID_RE,
    QUEUED,
    RUNNING,
    STDERR_TAIL_CHARS,
    TERMINAL,
    THREAD_TOMBSTONE_DAYS,
    THREADS_FILE,
    TIMED_OUT,
    WAITING_FOR_FILES,
    JobError,
    _now,
    _parse,
    _provider_job_error,
    _public_error_code,
    _write_text_atomic,
    log,
    valid_job_id,
)
from .job_policy import PolicyMixin
from .job_process import ProcessMixin
from .job_recovery import RecoveryMixin
from .job_threads import ThreadsMixin
from .job_uploads import UploadsMixin
from .providers.base import JobRequest, ProviderError
from .providers.registry import ProviderRegistry
from .redaction import redact, secret_values

__all__ = [
    "CANCELLED",
    "CARRY_CONTEXT_BYTES",
    "CARRY_CONTEXT_MARKER",
    "COMPLETED",
    "DEFAULT_ERROR_CODE",
    "ERROR_CODES",
    "FAILED",
    "JOB_ID_RE",
    "JobError",
    "QUEUED",
    "RUNNING",
    "STDERR_TAIL_CHARS",
    "TERMINAL",
    "THREADS_FILE",
    "THREAD_TOMBSTONE_DAYS",
    "TIMED_OUT",
    "WAITING_FOR_FILES",
    "log",
    "valid_job_id",
    "JobManager",
]


class JobManager(RecoveryMixin, ThreadsMixin, PolicyMixin, ProcessMixin, UploadsMixin):
    """Queue, persistence, the watchdog and the public API. Its other parts are mixins (job_*.py)."""

    def __init__(
        self,
        config: Config,
        poll_interval: float = 0.25,
        start_watchdog: bool = True,
        providers: ProviderRegistry | None = None,
    ):
        self.config = config
        self.poll_interval = poll_interval
        self.jobs_dir = config.jobs_dir
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._probe_lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._procs: dict[str, subprocess.Popen] = {}
        self._queue: deque[str] = deque()
        # Short-lived reservations guarded by _lock. They keep the slow parts of launch,
        # termination and finish outside the lock without breaking concurrency limits or
        # terminating/finishing a job twice.
        self._starting: set[str] = set()
        self._terminating: set[str] = set()
        self._finishing: set[str] = set()
        # The terminal outcome a termination is working toward, so a watchdog pass cannot
        # report a plain nonzero exit between the kill and the caller's own finish.
        self._requested_terminal: dict[str, tuple[str, str, dict[str, Any]]] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_cleanup = 0.0
        self._last_heartbeat = 0.0
        self._started_at = _now()
        self.providers = providers or ProviderRegistry.from_config(config)
        self.artifacts = ArtifactStore(config)
        self.attachments = AttachmentStore(config)
        # How a job that waits for files brings the control center up (job_uploads.py); tests replace it.
        self._upload_page_opener = uploads.open_page
        self._last_upload_page = float("-inf")
        self._waits_closing: set[str] = set()  # waiting jobs being cancelled; guarded by _lock
        self._threads_path = self.jobs_dir / THREADS_FILE
        self._thread_tombstones: dict[str, str] = {}
        self._load_thread_tombstones()
        self._provider_capabilities: dict[str, list[str]] = {}
        self._provider_versions: dict[str, str | None] = {}
        self._provider_probed_at: dict[str, float] = {}  # time.monotonic() of each provider's last probe
        # The live folder registry (job_policy._refresh_folders): the settings file's stamp when the folder
        # settings were last read, and why the last read was refused, if it was.
        self._folder_lock = threading.Lock()
        self._folder_stamp = self._settings_stamp()
        self._folder_problem: str | None = None
        self._recover()
        try:
            # Group and Split out requests written while no server ran (or left by a crash) apply now.
            self._check_thread_requests()
        except Exception:
            log.exception("applying thread move requests at start-up failed")
        try:
            self._dispatch()
        except OSError:
            # A filesystem failure while starting a recovered queued job must
            # not prevent the manager (and its watchdog) from starting. The job
            # is never marked successful here; a restart can recover it.
            log.exception("initial dispatch failed with a filesystem error")
        if start_watchdog:
            self.start()

    # ------------------------------------------------------------------ paths / persistence

    def job_dir(self, job_id: str) -> Path:
        if not valid_job_id(job_id):
            raise JobError("Invalid job ID format.", code="invalid_job_id")
        return self.jobs_dir / job_id

    def _file(self, job_id: str, name: str) -> Path:
        return self.job_dir(job_id) / name

    def _save(self, job_id: str, **updates: Any) -> dict[str, Any]:
        with self._lock:
            meta = self._jobs[job_id]
            if "permission_mode" in updates and meta.get("permission_mode") not in (None, updates["permission_mode"]):
                raise RuntimeError("permission_mode is fixed for the lifetime of a job")
            meta.update(updates)
            meta["updated_at"] = _now()
            path = self._file(job_id, "metadata.json")
            _write_text_atomic(path, json.dumps(meta, indent=2, ensure_ascii=False))
            return meta

    def _save_if_present(self, job_id: str, **updates: Any) -> bool:
        """Save a late update unless retention removed the job in the meantime."""
        with self._lock:
            if job_id not in self._jobs:
                return False
            self._save(job_id, **updates)
            return True

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._watchdog, name="job-watchdog", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop the watchdog. Running Claude processes are left alone so a restart can re-attach."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        cancel_requests.clear_heartbeat(self.jobs_dir)

    def _watchdog(self) -> None:
        while not self._stop.wait(self.poll_interval):
            try:
                self.tick()
            except Exception:  # keep the watchdog alive no matter what
                log.exception("watchdog tick failed")

    def tick(self) -> None:
        """One watchdog pass: reap finished jobs, enforce timeouts, start queued work.

        It also queues a job that waited for files once they are uploaded, or ends it when the wait
        is over (job_uploads.py).

        The lock is held only to snapshot and to commit state. Process polling, process-tree
        termination and report/artifact I/O all run without it, so status reads stay fast.
        """
        with self._lock:
            running = [j for j, m in self._jobs.items() if m["status"] == RUNNING]
            active = [j for j, m in self._jobs.items() if m["status"] in (WAITING_FOR_FILES, QUEUED, RUNNING)]
            due = time.time() - self._last_cleanup > 3600
            if due:
                self._last_cleanup = time.time()
        self._write_heartbeat()
        for job_id in active:
            if cancel_requests.pending(self.job_dir(job_id)):
                try:
                    self._honor_cancel_request(job_id)
                except Exception:  # a bad request must not stall the watchdog
                    log.exception("handling the cancel request for job %s failed", job_id)
        try:
            self._check_thread_requests()
        except Exception:  # a bad request must not stall the watchdog
            log.exception("handling a thread move request failed")
        with self._lock:
            waiting = [j for j, m in self._jobs.items() if m["status"] == WAITING_FOR_FILES]
        for job_id in waiting:
            try:
                self._check_waiting(job_id)
            except Exception:  # one bad upload must not stall the others
                log.exception("checking the upload for job %s failed", job_id)
        for job_id in running:
            try:
                self._check_running(job_id)
            except Exception:  # one bad job must not stall the others
                log.exception("checking job %s failed", job_id)
        self._dispatch()
        if due:
            self.cleanup()

    def _write_heartbeat(self) -> None:
        """Tell the control center a server is alive (at most every few seconds, best effort)."""
        if time.monotonic() - self._last_heartbeat < cancel_requests.HEARTBEAT_EVERY_SECONDS:
            return
        self._last_heartbeat = time.monotonic()
        try:
            cancel_requests.write_heartbeat(self.jobs_dir, started_at=self._started_at, version=__version__,
                                            extra=self._settings_report())
        except OSError:
            log.warning("could not write the server heartbeat")

    def _honor_cancel_request(self, job_id: str) -> None:
        """Cancel a job the control center asked to cancel, then remove the request.

        The request is only a hint: it is acted on for a job this manager already holds, and the
        normal cancel path decides the outcome (a finished job just loses its request file).
        """
        job_dir = self.job_dir(job_id)
        requested_at = cancel_requests.read_request(job_dir).get("requested_at")
        try:
            self.cancel(job_id, source=cancel_requests.SOURCE_CONTROL_CENTER, requested_at=requested_at)
        finally:
            cancel_requests.clear(job_dir)

    # ------------------------------------------------------------------ recovery

    # ------------------------------------------------------------------ dispatch

    def _running_ids(self) -> list[str]:
        return [j for j, m in self._jobs.items() if m["status"] == RUNNING]

    def _capacity_used(self) -> int:
        """Slots in use, including jobs whose launch is in progress (call under _lock)."""
        return sum(1 for m in self._jobs.values() if m["status"] == RUNNING) + len(self._starting)

    def _next_startable(self) -> str | None:
        """The first queued job that may start now (call under _lock): in queue order, skipping a job that
        would write in a folder another writing job is using, so a busy folder never holds up the others.
        Entries that are no longer queued (cancelled meanwhile) are dropped on the way."""
        for job_id in list(self._queue):
            if self._jobs.get(job_id, {}).get("status") != QUEUED:
                self._queue.remove(job_id)
                continue
            if self._writer_in_the_way(job_id) is None:
                return job_id
        return None

    def _dispatch(self) -> None:
        """Start queued jobs up to the concurrency limit, at most one writing job per folder; slow launches
        run outside the lock."""
        self._refresh_folders()
        while True:
            with self._lock:
                if not self._queue or self._capacity_used() >= self.config.max_concurrent:
                    return
                job_id = self._next_startable()
                if job_id is None:
                    return
                self._queue.remove(job_id)
                self._starting.add(job_id)
            try:
                self._launch(job_id)
            except OSError:
                log.exception("dispatching job %s failed with a filesystem error", job_id)
                # Keep a job that never reached a terminal state recoverable. Requeue at
                # the front and stop instead of spinning on a persistent filesystem fault;
                # the next watchdog pass attempts dispatch again.
                with self._lock:
                    if self._jobs.get(job_id, {}).get("status") == QUEUED:
                        self._queue.appendleft(job_id)
                return
            finally:
                with self._lock:
                    self._starting.discard(job_id)

    # ------------------------------------------------------------------ completion

    # ------------------------------------------------------------------ public API

    def submit(
        self,
        prompt: str,
        permission_mode: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        provider_options: dict[str, Any] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        thread_id: str | None = None,
        effort: str | None = None,
        carry_context: bool = False,
        tool_free: bool = False,
        max_cost_usd: float | None = None,
        client_max_cost_usd: float | None = None,
        folder: str | None = None,
        wait_for_files: bool = False,
        conversation_key: str | None = None,
    ) -> dict[str, Any]:
        """Queue a job. ``tool_free`` and ``max_cost_usd`` are for the first-run test task only
        (see onboarding); the MCP tools never pass them. ``max_cost_usd`` replaces the profile's cap.
        ``client_max_cost_usd`` is the client's own cap (``start_task``'s ``max_cost_usd``): it may
        only lower the operator's cap (job_policy._cost_cap).
        ``folder`` names one of the operator's working folders (``Config.folders``); None or
        ``workspace`` means the configured workspace. With ``wait_for_files`` the job is created in the
        ``waiting_for_files`` state instead of being queued, and starts once the person uploads its
        files in the control center (job_uploads.py). ``conversation_key`` is the client's chat key
        (conversations.py); with conversation linking on, the job records its chat, which groups threads
        and never continues one."""
        # What the client did not choose comes from the operator's settings (default mode and folder);
        # the folder may also come from a #name tag or a folder path in the prompt, and a follow-up turn
        # stays in its thread's folder (job_policy._choose_folder).
        self._rescan_groups(force=True)  # a repository cloned into a folder group a moment ago counts
        self._refresh_folders()  # a folder added or changed in the profile applies to this job
        conversation_ref = self._conversation_ref(conversation_key)  # after the refresh: a live setting
        mode_chosen = permission_mode is not None
        if permission_mode is None:
            permission_mode = self.config.default_permission_mode
        if thread_id is not None and not valid_job_id(thread_id):
            raise JobError("Invalid thread ID format.", code="invalid_thread_id")
        # An ID the operator grouped into another thread (Group, Split out) continues that thread.
        requested_thread = thread_id
        thread_source = "new"
        if requested_thread is not None:
            with self._lock:
                thread_id, thread_source = self._resolve_thread(requested_thread)
                self._check_thread_conversation(thread_id, conversation_ref)
        folder, folder_source, routing_warnings = self._choose_folder(folder, thread_id, prompt)
        try:  # validated before anything is created or launched
            mode = permissions.parse_mode(permission_mode)
            permissions.check_allowed(mode, self.config.max_permission_mode)
        except permissions.ModeError as exc:
            raise JobError(str(exc), code="permission_mode_rejected") from None
        folder_limit = self._folder_max_mode(folder)
        if not mode_chosen and folder_limit and permissions.mode_rank(mode) > permissions.mode_rank(folder_limit):
            mode = folder_limit  # the default mode, lowered to fit the folder; never raised
        try:
            named_folder = self._named_folder(folder, mode)
        except JobError as exc:
            if folder_source == "thread" and exc.code == "unknown_folder":
                raise JobError(
                    f"This thread ran in folder {folder!r}, which this server no longer offers. "
                    "Omit thread_id to start a new thread.",
                    code="unknown_folder",
                ) from None
            if folder_source == "argument" and exc.code == "unknown_folder" \
                    and (hint := self._unknown_folder_hint(prompt)):
                raise JobError(f"{exc.message} {hint}", code="unknown_folder") from None
            if folder_source in ("prompt_tag", "prompt_path") and exc.code == "permission_mode_rejected":
                raise JobError(
                    f"The prompt names folder {folder!r}, which allows at most {folder_limit!r}; "
                    f"permission_mode {mode!r} was asked.",
                    code="permission_mode_rejected",
                ) from None
            raise
        if not isinstance(prompt, str) or not prompt.strip():
            raise JobError("Prompt must not be empty.", code="invalid_prompt")
        if len(prompt) > self.config.max_prompt_chars:
            raise JobError(
                f"Prompt exceeds {self.config.max_prompt_chars} characters.",
                code="prompt_too_long",
            )
        if provider_options is not None and not isinstance(provider_options, dict):
            raise JobError("provider_options must be an object.", code="invalid_provider_options")
        if not isinstance(carry_context, bool):
            raise JobError("carry_context must be true or false.", code="invalid_request")
        if carry_context and thread_id is None:
            raise JobError(
                "carry_context needs a thread_id with an earlier completed turn.",
                code="carry_context_unavailable",
            )
        if not isinstance(wait_for_files, bool):
            raise JobError("wait_for_files must be true or false.", code="invalid_request")
        if wait_for_files and attachments:
            raise JobError(
                "Send the files either with the request (attachments) or by upload in the control "
                "center (wait_for_files), not both.",
                code="invalid_request",
            )
        try:
            attachment_requests = coerce_requests(attachments)
            validated_attachments = self.attachments.validate_inputs(attachment_requests)
        except AttachmentError as exc:
            raise JobError(str(exc), code="unsupported_attachment") from None
        provider_id = provider or self.config.provider
        try:
            adapter = self.providers.get(provider_id)
        except ProviderError as exc:
            raise _provider_job_error(exc) from None
        if tool_free and (
            mode != permissions.READ_ONLY
            or not adapter.descriptor().capabilities.tool_free
        ):
            raise JobError(
                f"{adapter.spec.display_name} cannot run a job with no tools here.",
                code="tool_free_unavailable",
            )
        if wait_for_files:
            self._check_can_wait_for_files(mode, adapter)
        # Folder tags that did not pick the folder, and absolute paths in the client's own prompt (before
        # any carried context) that this job cannot reach. Advisory only: the job still runs where the
        # folder rules put it.
        folder_warnings = [] if tool_free else routing_warnings + self._folder_warnings(
            prompt, named_folder, self._data_dirs(mode, adapter)
        )
        # A used-up daily or monthly budget refuses new jobs before anything is written (budget.py).
        # The first-run test task (tool_free) has its own small cap and is never refused here.
        if not tool_free and (message := budget.check(self.config, self.jobs_dir)):
            raise JobError(message, code="budget_exceeded")
        policy = self.policy(provider_id)
        model, effort = self._apply_policy(policy, model, effort, adapter.spec)
        requested_cap = self._client_cost_cap(client_max_cost_usd)
        if max_cost_usd is not None:
            policy = {**policy, "max_cost_usd": max_cost_usd}
        max_cost, cost_cap_source = self._cost_cap(policy, adapter.spec, provider_id, requested_cap)
        if max_cost_usd is not None and cost_cap_source == "operator":
            cost_cap_source = "test"  # the first-run test task's own cap, not the profile's
        carry_from = None
        carry_chars = 0
        carry_mode = None
        carry_warning = None
        if carry_context:
            prompt, carry_from, carry_chars, carry_mode, carry_warning = self._with_carry_context(
                thread_id, prompt, mode
            )
            if carry_warning:
                log.info("carry_context into a broader mode (%s -> %s)", carry_mode, mode)
        try:
            request = JobRequest(
                prompt=prompt,
                permission_mode=mode,
                provider_id=provider_id,
                model=model,
                provider_options=provider_options or {},
                attachments=attachment_requests,
                effort=effort,
                max_cost_usd=max_cost,
                fallback_model=policy["fallback_model"] if adapter.spec.fallback_model else None,
                tool_free=tool_free,
            )
            request = adapter.validate(request, self.config)
        except ProviderError as exc:
            raise _provider_job_error(exc) from None
        # Slow CLI probes intentionally run outside the job-manager lock. Failure
        # to probe is not fatal here; _launch reports it as failed_to_start.
        try:
            self._probe_provider(adapter)
        except OSError:
            pass
        # Make room before writing anything; cleanup does its slow deletes outside the lock.
        with self._lock:
            needs_room = len(self._jobs) >= self.config.max_jobs
        if needs_room:
            self.cleanup(force_make_room=True)

        # Validate the thread before creating files, so a bad or expired thread leaves nothing.
        if thread_id is not None:
            with self._lock:
                self._next_turn(thread_id)

        job_id = uuid.uuid4().hex
        try:
            self.job_dir(job_id).mkdir(parents=True, exist_ok=False)
            self._file(job_id, "prompt.txt").write_text(prompt, encoding="utf-8")
            self._file(job_id, "stdout.txt").touch()
            self._file(job_id, "stderr.txt").touch()
            if validated_attachments:
                self.attachments.stage(self.job_dir(job_id), validated_attachments)
        except AttachmentError as exc:
            shutil.rmtree(self.job_dir(job_id), ignore_errors=True)
            raise JobError(str(exc), code="unsupported_attachment") from None
        except OSError as exc:
            shutil.rmtree(self.job_dir(job_id), ignore_errors=True)
            log.exception("filesystem error while creating job %s", job_id)
            raise JobError(
                f"filesystem_error:{type(exc).__name__}", code="filesystem_error"
            ) from None
        except Exception:
            shutil.rmtree(self.job_dir(job_id), ignore_errors=True)
            raise

        try:
            with self._lock:
                if len(self._queue) >= self.config.max_queue and len(
                    self._running_ids()
                ) >= self.config.max_concurrent:
                    raise JobError(
                        f"Queue is full ({self.config.max_queue} waiting). Try again later.",
                        code="queue_full",
                    )
                if wait_for_files and sum(
                    1 for m in self._jobs.values() if m["status"] == WAITING_FOR_FILES
                ) >= self.config.max_queue:
                    raise JobError(
                        f"{self.config.max_queue} jobs are already waiting for files. Upload or cancel "
                        "one of them first.",
                        code="queue_full",
                    )
                if len(self._jobs) >= self.config.max_jobs:
                    raise JobError(
                        "Too many retained jobs; none can be removed yet. Try again later.",
                        code="too_many_jobs",
                    )
                # A thread is the turns of one client conversation, reviewed as one session; replies name
                # it in follow_up (server.py). Each job still runs in a fresh provider session.
                if requested_thread is None:
                    thread_id, turn = uuid.uuid4().hex, 1
                else:
                    # Resolved again: the operator may have grouped the thread in the meantime. A move never
                    # changes a job's folder, and Group joins threads of one folder only.
                    thread_id, thread_source = self._resolve_thread(requested_thread)
                    self._check_thread_conversation(thread_id, conversation_ref)
                    turn = self._next_turn(thread_id)
                self._jobs[job_id] = {
                    "job_id": job_id, "status": WAITING_FOR_FILES if wait_for_files else QUEUED,
                    "created_at": _now(),
                    "thread_id": thread_id, "turn": turn, "thread_source": thread_source,
                    # The chat the job came from, a salted HMAC (conversations.py); groups threads in the
                    # control center and never continues one.
                    **({"conversation_ref": conversation_ref} if conversation_ref else {}),
                    "permission_mode": mode,
                    "prompt_chars": len(prompt), "return_code": None,
                    "timeout_seconds": self.config.job_timeout_seconds,
                    "provider": provider_id, "model": request.model,
                    "effort": request.effort, "max_cost_usd": request.max_cost_usd,
                    "max_cost_source": cost_cap_source if request.max_cost_usd is not None else None,
                    "fallback_model": request.fallback_model,
                    "attachment_count": len(validated_attachments),
                    "carry_context_from": carry_from,
                    "carry_context_chars": carry_chars,
                    "carry_context_from_mode": carry_mode,
                    **({"tool_free": True} if tool_free else {}),
                    # Always recorded, the workspace included, so a thread's follow-ups can stay in it.
                    "folder": named_folder.name if named_folder else cfg.WORKSPACE_FOLDER,
                    "folder_source": folder_source,
                    **({"warnings": folder_warnings} if folder_warnings else {}),
                    **(self._waiting_fields() if wait_for_files else {}),
                }
                try:
                    self._save(job_id)
                except OSError as exc:
                    self._jobs.pop(job_id, None)
                    log.exception("filesystem error while persisting job %s", job_id)
                    raise JobError(
                        f"filesystem_error:{type(exc).__name__}", code="filesystem_error"
                    ) from None
                if not wait_for_files:
                    self._queue.append(job_id)
        except BaseException:
            shutil.rmtree(self.job_dir(job_id), ignore_errors=True)
            raise
        if wait_for_files:
            self._open_upload_page_soon(job_id)
        self._dispatch()
        with self._lock:
            status = self._jobs[job_id]["status"]
            deadline = self._jobs[job_id].get("upload_deadline")
        return {
            "job_id": job_id,
            "thread_id": thread_id,
            "turn": turn,
            "thread_source": thread_source,
            "status": status,
            "permission_mode": mode,
            "folder": named_folder.name if named_folder else cfg.WORKSPACE_FOLDER,
            "folder_source": folder_source,
            "provider": provider_id,
            "model": request.model,
            "effort": request.effort,
            **self._cost_cap_fields({"max_cost_usd": request.max_cost_usd, "max_cost_source": cost_cap_source}),
            "carry_context_from": carry_from,
            **({"carry_context_warning": carry_warning} if carry_warning else {}),
            **({"upload_deadline": deadline} if wait_for_files else {}),
            # Folder names only; the full paths stay on this machine.
            "data_folders": [folder.name or str(folder) for folder in self._data_dirs(mode, adapter)],
            "folders_available": self.folders_available(),
            **({"warnings": folder_warnings} if folder_warnings else {}),
        }

    def _meta(self, job_id: str) -> dict[str, Any]:
        self.job_dir(job_id)  # validates the format before anything touches disk
        with self._lock:
            if job_id not in self._jobs:
                raise JobError("Unknown job ID.", code="job_not_found")
            return self._jobs[job_id]

    @staticmethod
    def _size(path: Path) -> int:
        try:
            return path.stat().st_size
        except OSError:
            return 0

    def _folder_fields(self, meta: dict[str, Any]) -> dict[str, Any]:
        """Where a job runs and why, and any warnings about paths its prompt named. ``folder_source``
        is None for jobs from before it was recorded."""
        warnings = meta.get("warnings")
        return {
            "folder": self._job_folder(meta), "folder_source": meta.get("folder_source"),
            **({"warnings": list(warnings)} if isinstance(warnings, list) and warnings else {}),
        }

    def get_status(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            meta = dict(self._meta(job_id))
            position = None
            queued_reason = None
            if meta["status"] == QUEUED and job_id in self._queue:
                position = list(self._queue).index(job_id) + 1
                queued_reason = self._queued_reason(job_id)
        # File sizes are deliberately read without the lock: a status poll must stay fast
        # while a process tree is being terminated or a report is being written.
        stdout_bytes = self._size(self._file(job_id, "stdout.txt"))
        stderr_bytes = self._size(self._file(job_id, "stderr.txt"))
        return {
            "job_id": job_id, "status": meta["status"], "reason": meta.get("reason"),
            "error_code": meta.get("error_code", _public_error_code(meta.get("reason"))),
            "thread_id": meta.get("thread_id"), "turn": meta.get("turn"),
            "thread_source": meta.get("thread_source"),
            "permission_mode": self._reported_mode(meta), "queue_position": position,
            **({"queued_reason": queued_reason} if queued_reason else {}),
            **self._folder_fields(meta), "folders_available": self.folders_available(),
            "provider": self._job_provider(meta), "model": self._job_model(meta),
            "effort": meta.get("effort"), **self._cost_cap_fields(meta),
            "created_at": meta.get("created_at"),
            "started_at": meta.get("started_at"), "finished_at": meta.get("finished_at"),
            "updated_at": meta.get("updated_at"), "return_code": meta.get("return_code"),
            "stdout_bytes": stdout_bytes,
            "stderr_bytes": stderr_bytes,
            "stdout_truncated": bool(meta.get("stdout_truncated", False)),
            "stderr_truncated": bool(meta.get("stderr_truncated", False)),
            "termination_pending": bool(meta.get("termination_pending", False)),
            "termination_error": meta.get("termination_error"),
            "pending_terminal_status": meta.get("pending_terminal_status"),
            "pending_terminal_reason": meta.get("pending_terminal_reason"),
            "report_persisted": meta.get("report_persisted"),
            "report_persistence_error": meta.get("report_persistence_error"),
            "recovery_pending": bool(meta.get("recovery_pending", False)),
            "recovery_desired_status": meta.get("recovery_desired_status"),
            "recovery_desired_reason": meta.get("recovery_desired_reason"),
            "recovery_persistence_error": meta.get("recovery_persistence_error"),
            "artifacts_finalized": meta.get("artifacts_finalized"),
            "artifact_finalization_error": meta.get("artifact_finalization_error"),
            "error": meta.get("error"),
            **self._waiting_status(meta),
        }

    def _read_report_for_result(self, job_id: str) -> tuple[str, bool, int]:
        """Read a bounded beginning of the report without holding the whole file in memory.

        The rest is streamed only to count characters for the truncation marker.
        """
        path = self._file(job_id, "report.txt")
        limit = self.config.max_result_chars
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                head = handle.read(limit + 1)
                if len(head) <= limit:
                    return head, False, len(head)
                total = len(head)
                for chunk in iter(lambda: handle.read(64 * 1024), ""):
                    total += len(chunk)
                return head[:limit], True, total
        except OSError:
            return "", False, 0

    @staticmethod
    def _cost_cap_fields(meta: dict[str, Any]) -> dict[str, Any]:
        """The cost cap in force for a job and who set it, so a client can confirm it: ``max_cost_usd``
        (None when the job runs uncapped) and ``max_cost_source`` (``operator``, ``client``, ``test``
        or None). Jobs from older versions recorded no source; a recorded cap then reads as the
        operator's, since clients could not set one."""
        cap = meta.get("max_cost_usd")
        if not isinstance(cap, (int, float)) or isinstance(cap, bool):
            return {"max_cost_usd": None, "max_cost_source": None}
        source = meta.get("max_cost_source")
        return {"max_cost_usd": cap,
                "max_cost_source": source if source in ("operator", "client", "test") else "operator"}

    @staticmethod
    def _public_metadata(meta: dict[str, Any]) -> dict[str, Any]:
        """The job record as an MCP client may see it.

        ``metadata.json`` keeps the operator's full data-folder paths for the local viewer;
        a client gets folder names only, like the start response, so no host path leaves
        this machine.
        """
        public = dict(meta)
        public.pop("conversation_ref", None)  # for the operator's view; a client has no use for it
        folders = public.pop("data_dirs", None)
        if isinstance(folders, list):
            public["data_folders"] = [
                Path(str(folder)).name or str(folder) for folder in folders
            ]
        return public

    def get_result(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            meta = dict(self._meta(job_id))
        status = meta["status"]
        provider_id = self._job_provider(meta)
        if status in (WAITING_FOR_FILES, QUEUED, RUNNING):
            return {
                "job_id": job_id, "status": status, "provider": provider_id,
                "model": self._job_model(meta), "effort": meta.get("effort"),
                **self._cost_cap_fields(meta), **self._folder_fields(meta),
                "message": "Not finished yet; check the job again later.",
                **self._waiting_status(meta),
            }
        report, truncated, total_chars = self._read_report_for_result(job_id)
        report = redact(report, secret_values())
        if truncated:
            report = (
                report
                + f"\n\n[TRUNCATED: showing {self.config.max_result_chars} of {total_chars} characters. "
                  "Full report: report.txt in the job directory.]"
            )
        stderr, stderr_cut = runner.read_text_bounded(
            self._file(job_id, "stderr.txt"), STDERR_TAIL_CHARS, tail=True
        )
        if stderr_cut:
            stderr = (
                f"[TRUNCATED: showing the last {STDERR_TAIL_CHARS} bytes of stderr]\n" + stderr
            )
        try:
            artifacts = self.artifacts.summaries(
                self.job_dir(job_id),
                provider=provider_id,
                job_status=status,
                reason=meta.get("reason"),
            )
        except Exception:
            log.exception("artifact summary failed for job %s", job_id)
            artifacts = []
        return {
            "job_id": job_id, "status": status, "reason": meta.get("reason"),
            "error_code": meta.get("error_code", _public_error_code(meta.get("reason"))),
            "thread_id": meta.get("thread_id"), "turn": meta.get("turn"),
            "thread_source": meta.get("thread_source"),
            "permission_mode": self._reported_mode(meta),
            **self._folder_fields(meta), "folders_available": self.folders_available(),
            "provider": provider_id, "model": self._job_model(meta), "effort": meta.get("effort"),
            **self._cost_cap_fields(meta),
            "return_code": meta.get("return_code"), "report": report, "truncated": truncated,
            "stderr": redact(stderr, secret_values()),
            "stderr_truncated": bool(stderr_cut or meta.get("stderr_truncated", False)),
            "error": meta.get("error"),
            "termination_pending": bool(meta.get("termination_pending", False)),
            "report_persisted": meta.get("report_persisted"),
            "report_persistence_error": meta.get("report_persistence_error"),
            "recovery_pending": bool(meta.get("recovery_pending", False)),
            "recovery_desired_status": meta.get("recovery_desired_status"),
            "recovery_desired_reason": meta.get("recovery_desired_reason"),
            "recovery_persistence_error": meta.get("recovery_persistence_error"),
            "artifacts_directory": f"job:{job_id}",
            "artifacts_finalized": meta.get("artifacts_finalized"),
            "artifact_finalization_error": meta.get("artifact_finalization_error"),
            "artifacts": artifacts,
            "metadata": self._public_metadata(meta),
        }

    def list_jobs(self, thread_id: str | None = None) -> list[dict[str, Any]]:
        if thread_id is not None and not valid_job_id(thread_id):
            raise JobError("Invalid thread ID format.", code="invalid_thread_id")
        with self._lock:
            if thread_id is not None:
                try:  # an ID the operator grouped into another thread lists that thread
                    thread_id, _ = self._resolve_thread(thread_id)
                except JobError:
                    pass  # unknown, expired or split: nothing is listed under it
            items = sorted(self._jobs.values(), key=lambda m: m.get("created_at", ""), reverse=True)
            if thread_id is not None:
                items = [m for m in items if m.get("thread_id") == thread_id]
            return [{"job_id": m["job_id"], "status": m["status"],
                     "thread_id": m.get("thread_id"), "turn": m.get("turn"),
                     "permission_mode": self._reported_mode(m), "folder": self._job_folder(m),
                     "provider": self._job_provider(m), "model": self._job_model(m),
                     "created_at": m.get("created_at"), "finished_at": m.get("finished_at")} for m in items]

    def list_artifacts(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            meta = dict(self._meta(job_id))
        provider_id = self._job_provider(meta)
        try:
            listing = self.artifacts.list_artifacts(
                self.job_dir(job_id),
                provider=provider_id,
                job_status=meta["status"],
                reason=meta.get("reason"),
            )
        except ArtifactError as exc:
            raise JobError(str(exc), code=getattr(exc, "code", "artifact_error")) from None
        listing["artifacts_finalized"] = meta.get("artifacts_finalized")
        listing["artifact_finalization_error"] = meta.get("artifact_finalization_error")
        return listing

    def get_artifact(self, job_id: str, artifact_id: str, encoding: str = "auto") -> dict[str, Any]:
        with self._lock:
            meta = dict(self._meta(job_id))
        provider_id = self._job_provider(meta)
        try:
            return self.artifacts.get_artifact(
                self.job_dir(job_id), artifact_id,
                encoding=encoding,
                provider=provider_id,
                job_status=meta["status"],
                reason=meta.get("reason"),
            )
        except ArtifactError as exc:
            raise JobError(str(exc), code=getattr(exc, "code", "artifact_error")) from None

    def list_providers(self) -> list[dict[str, Any]]:
        descriptors = {d.id: d for d in self.providers.descriptors()}
        statuses = {s.provider_id: s for s in self.providers.statuses(self.config)}

        def choices(provider_id: str) -> dict[str, Any]:
            policy, spec = self.policy(provider_id), self.providers.get(provider_id).spec
            return {
                "models": list(policy["models"]), "default_model": policy["default_model"],
                "efforts": list(policy["efforts"] or spec.effort_levels),
                "default_effort": policy["default_effort"],
                "max_cost_usd": policy["max_cost_usd"] if spec.enforces_cost_cap else None,
                # Names and the highest mode of each folder; never a path.
                "default_permission_mode": self.config.default_permission_mode,
                "default_folder": self.config.default_folder,
                "folders": self.folders_available(),
            }

        return [
            {**descriptors[provider_id].as_dict(), "status": statuses[provider_id].as_dict(),
             "default": provider_id == self.config.provider, "job_choices": choices(provider_id)}
            for provider_id in sorted(descriptors)
        ]

    def _wait_for_terminal(self, job_id: str, timeout: float = 15.0) -> None:
        """Wait for a finish already in progress to commit (cancel must not return early)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                meta = self._jobs.get(job_id)
                if meta is None or meta["status"] in TERMINAL:
                    return
                if job_id not in self._finishing and job_id not in self._terminating:
                    if meta.get("pending_terminal_status"):
                        return
            time.sleep(0.01)

    def cancel(
        self, job_id: str, source: str = "mcp", requested_at: str | None = None
    ) -> dict[str, Any]:
        """Cancel a waiting, queued or running job. ``source`` records who asked (``mcp`` or the control center)."""
        origin: dict[str, Any] = {"cancel_source": source}
        if requested_at:
            origin["cancel_requested_at"] = requested_at
        with self._lock:
            status = self._meta(job_id)["status"]
            if status == QUEUED:
                try:
                    self._queue.remove(job_id)
                except ValueError:
                    pass
            elif status == WAITING_FOR_FILES:
                self._waits_closing.add(job_id)  # an upload arriving now must not queue it
        if status in (WAITING_FOR_FILES, QUEUED):
            try:
                self._finish(job_id, CANCELLED, reason="cancelled_by_user", **origin)
                self._wait_for_terminal(job_id)
            finally:
                if status == WAITING_FOR_FILES:
                    with self._lock:
                        self._waits_closing.discard(job_id)
                    uploads.clear_ready(self.job_dir(job_id))
        elif status == RUNNING:
            stopped = self._terminate(job_id, CANCELLED, "cancelled_by_user", origin)
            if stopped is True:
                self._finish(job_id, CANCELLED, reason="cancelled_by_user", **origin)
                self._wait_for_terminal(job_id)
            elif stopped is None:
                # Another caller (the watchdog) already owns the termination.
                self._wait_for_terminal(job_id)
            else:
                self._mark_termination_pending(
                    job_id, CANCELLED, "cancelled_by_user",
                    "Cancellation requested, but the process tree could not be "
                    "confirmed stopped; will retry.",
                )
        return self.get_status(job_id)

    # ------------------------------------------------------------------ housekeeping

    def cleanup(self, force_make_room: bool = False) -> list[str]:
        """Delete finished jobs older than the retention period (and oldest ones if over the cap)."""
        removed: list[str] = []
        removed_meta: list[dict[str, Any]] = []
        with self._lock:
            cutoff = datetime.now(timezone.utc) - timedelta(days=self.config.retention_days)
            finished = sorted(
                (m for m in self._jobs.values() if m["status"] in TERMINAL),
                key=lambda m: m.get("finished_at") or m.get("created_at") or "",
            )
            for meta in finished:
                when = _parse(meta.get("finished_at")) or _parse(meta.get("created_at"))
                expired = self.config.retention_days > 0 and when is not None and when < cutoff
                over_cap = force_make_room and len(self._jobs) - len(removed) >= self.config.max_jobs
                if (expired or over_cap) and meta["job_id"] not in self._finishing:
                    removed.append(meta["job_id"])
            for job_id in removed:
                meta = self._jobs.pop(job_id, None)
                self._requested_terminal.pop(job_id, None)
                if meta is not None:
                    removed_meta.append(meta)
            save_hints = self._remember_expired_threads(removed_meta)
        for job_id in removed:
            shutil.rmtree(self.job_dir(job_id), ignore_errors=True)
        if save_hints:
            try:
                self._save_thread_tombstones()
            except OSError:
                log.exception("could not persist thread expiry hints")
        thread_moves.prune_results(self.jobs_dir)
        return removed
