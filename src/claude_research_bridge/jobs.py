"""JobManager: queue, concurrency, persistence, restart recovery and timeout watchdog.

All state changes are written to <jobs_dir>/<job_id>/metadata.json. The manager has no
MCP dependency so it can be unit-tested directly.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import psutil

from . import permissions, runner
from .config import Config
from .redaction import redact, secret_values

log = logging.getLogger("claude_research_bridge.jobs")

JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
STDERR_TAIL_CHARS = 8000

QUEUED, RUNNING = "queued", "running"
COMPLETED, FAILED, TIMED_OUT, CANCELLED = "completed", "failed", "timed_out", "cancelled"
TERMINAL = {COMPLETED, FAILED, TIMED_OUT, CANCELLED}


class JobError(Exception):
    """A user-facing error (bad input, unknown job, queue full)."""


def valid_job_id(job_id: object) -> bool:
    return isinstance(job_id, str) and JOB_ID_RE.fullmatch(job_id) is not None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse(ts: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(ts) if ts else None
    except ValueError:
        return None


class JobManager:
    def __init__(self, config: Config, poll_interval: float = 0.25, start_watchdog: bool = True):
        self.config = config
        self.poll_interval = poll_interval
        self.jobs_dir = config.jobs_dir
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._procs: dict[str, subprocess.Popen] = {}
        self._queue: deque[str] = deque()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_cleanup = 0.0
        self._cli_version: str | None = None
        self._cli_version_checked = False
        self._cli_missing_flags: list[str] | None = None
        self._recover()
        self._dispatch()
        if start_watchdog:
            self.start()

    # ------------------------------------------------------------------ paths / persistence

    def job_dir(self, job_id: str) -> Path:
        if not valid_job_id(job_id):
            raise JobError("Invalid job ID format.")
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
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
            return meta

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

    def _watchdog(self) -> None:
        while not self._stop.wait(self.poll_interval):
            try:
                self.tick()
            except Exception:  # keep the watchdog alive no matter what
                log.exception("watchdog tick failed")

    def tick(self) -> None:
        """One watchdog pass: reap finished jobs, enforce timeouts, start queued work."""
        with self._lock:
            for job_id in [j for j, m in self._jobs.items() if m["status"] == RUNNING]:
                try:
                    self._check_running(job_id)
                except Exception:  # one bad job must not stall the others
                    log.exception("checking job %s failed", job_id)
            self._dispatch()
            if time.time() - self._last_cleanup > 3600:
                self._last_cleanup = time.time()
                self.cleanup()

    # ------------------------------------------------------------------ recovery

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
            if status == QUEUED:
                if self._file(job_id, "prompt.txt").exists():
                    self._queue.append(job_id)
                else:
                    self._finish(job_id, FAILED, reason="prompt_missing_after_restart")
            elif status == RUNNING:
                pid = meta.get("pid")
                if pid and runner.is_same_process(pid, meta.get("pid_create_time")):
                    log.info("re-attached to running job %s", job_id)
                    self._save(job_id, reattached=True)
                else:
                    self._finish(job_id, FAILED, reason="server_restarted")

    # ------------------------------------------------------------------ dispatch

    def _running_ids(self) -> list[str]:
        return [j for j, m in self._jobs.items() if m["status"] == RUNNING]

    def _dispatch(self) -> None:
        with self._lock:
            while self._queue and len(self._running_ids()) < self.config.max_concurrent:
                job_id = self._queue.popleft()
                if self._jobs.get(job_id, {}).get("status") == QUEUED:
                    self._launch(job_id)

    def _get_cli_version(self) -> str | None:
        if not self._cli_version_checked:
            self._cli_version = runner.get_cli_version(self.config.claude_bin)
            self._cli_version_checked = True
        return self._cli_version

    def _job_mode(self, meta: dict[str, Any]) -> str:
        """The mode recorded for a job. Missing (jobs from older versions) means read_only;
        an unrecognised value is an error, never a silent default to something broader."""
        if "permission_mode" in meta:
            return permissions.parse_mode(meta["permission_mode"])
        return permissions.READ_WRITE if meta.get("mode") == "read_write" else permissions.READ_ONLY

    def _launch(self, job_id: str) -> None:
        meta = self._jobs[job_id]
        try:
            mode = self._job_mode(meta)
            # Re-checked at launch: the ceiling may have been lowered since the job was queued.
            permissions.check_allowed(mode, self.config.max_permission_mode)
        except permissions.ModeError as exc:
            self._finish(job_id, FAILED, reason="permission_mode_rejected", error=str(exc))
            return
        if self._cli_missing_flags is None:
            try:
                self._cli_missing_flags = runner.missing_cli_flags(self.config.claude_bin)
            except OSError as exc:
                self._finish(job_id, FAILED, reason="failed_to_start",
                             error=f"{type(exc).__name__}: could not run Claude CLI")
                return
        if self._cli_missing_flags:
            self._finish(
                job_id, FAILED, reason="cli_missing_required_flags",
                error="Claude CLI does not advertise required flags: "
                + ", ".join(self._cli_missing_flags) + ". Upgrade the CLI; the bridge fails closed.",
            )
            return
        try:
            raw = self._file(job_id, "prompt.txt").read_text(encoding="utf-8")
            cmd = runner.build_command(
                self.config.claude_bin, runner.wrap_prompt(raw, mode), mode, self.config.allow_web
            )
            version = self._get_cli_version()
            proc = runner.spawn(
                cmd, self.config.workspace,
                self._file(job_id, "stdout.txt"), self._file(job_id, "stderr.txt"),
                pass_env=self.config.pass_env,
            )
        except Exception as exc:
            self._finish(job_id, FAILED, reason="failed_to_start",
                         error=f"{type(exc).__name__}: could not start Claude CLI")
            log.warning("job %s failed to start: %s", job_id, type(exc).__name__)
            return
        self._procs[job_id] = proc
        self._save(
            job_id, status=RUNNING, started_at=_now(), pid=proc.pid,
            pid_create_time=runner.process_create_time(proc.pid), cli_version=version,
            available_tools=",".join(permissions.policy_for(mode, self.config.allow_web).tools),
        )

    # ------------------------------------------------------------------ completion

    def _elapsed(self, meta: dict[str, Any]) -> float:
        started = _parse(meta.get("started_at"))
        return (datetime.now(timezone.utc) - started).total_seconds() if started else 0.0

    def _check_running(self, job_id: str) -> None:
        meta = self._jobs[job_id]
        proc = self._procs.get(job_id)
        if proc is not None:
            rc = proc.poll()
            alive = rc is None
        else:  # re-attached after a restart: no exit code available
            rc = None
            alive = runner.is_same_process(meta.get("pid", 0), meta.get("pid_create_time"))

        if alive:
            if self._elapsed(meta) > self.config.job_timeout_seconds:
                self._terminate(job_id)
                self._finish(
                    job_id, TIMED_OUT, reason="timeout",
                    error=f"Job exceeded {self.config.job_timeout_seconds} seconds and was terminated.",
                )
            return

        if proc is None:
            self._finish_unknown_exit(job_id)
        else:
            self._finish(job_id, COMPLETED if rc == 0 else FAILED, return_code=rc,
                         reason=None if rc == 0 else "nonzero_exit")

    def _finish_unknown_exit(self, job_id: str) -> None:
        text, payload = self._read_report(job_id)
        ok = isinstance(payload, dict) and payload.get("type") == "result" and not payload.get("is_error")
        self._finish(job_id, COMPLETED if ok else FAILED, return_code=None,
                     reason=None if ok else "exit_unknown_after_restart")

    def _terminate(self, job_id: str) -> None:
        proc = self._procs.get(job_id)
        pid = proc.pid if proc else self._jobs[job_id].get("pid")
        if pid:
            runner.terminate_tree(pid)
        if proc is not None:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass

    def _read_report(self, job_id: str) -> tuple[str, Any]:
        """Return (report text, parsed JSON envelope or None) from stdout.txt."""
        try:
            raw = self._file(job_id, "stdout.txt").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return "", None
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return raw, None
        if isinstance(payload, dict) and payload.get("type") == "result":
            result = payload.get("result")
            return (result if isinstance(result, str) else ""), payload
        return raw, payload

    def _finish(self, job_id: str, status: str, **fields: Any) -> None:
        with self._lock:
            if self._jobs[job_id]["status"] in TERMINAL:
                return
            self._procs.pop(job_id, None)
            if self._file(job_id, "stdout.txt").exists():
                text, payload = self._read_report(job_id)
                if status == COMPLETED and isinstance(payload, dict) and payload.get("is_error"):
                    status = FAILED
                    fields["reason"] = "claude_reported_error"
                self._file(job_id, "report.txt").write_text(text, encoding="utf-8")
                if isinstance(payload, dict):
                    usage = payload.get("modelUsage")
                    if isinstance(usage, dict):
                        fields["models_used"] = sorted(str(k) for k in usage)
                    if isinstance(payload.get("session_id"), str):
                        fields["claude_session_id"] = payload["session_id"]
            self._save(job_id, status=status, finished_at=_now(), **fields)

    # ------------------------------------------------------------------ public API

    def submit(self, prompt: str, permission_mode: str | None = None) -> dict[str, Any]:
        try:  # validated before anything is created or launched
            mode = permissions.parse_mode(permission_mode)
            permissions.check_allowed(mode, self.config.max_permission_mode)
        except permissions.ModeError as exc:
            raise JobError(str(exc)) from None
        if not isinstance(prompt, str) or not prompt.strip():
            raise JobError("Prompt must not be empty.")
        if len(prompt) > self.config.max_prompt_chars:
            raise JobError(f"Prompt exceeds {self.config.max_prompt_chars} characters.")
        with self._lock:
            if len(self._queue) >= self.config.max_queue and len(
                self._running_ids()
            ) >= self.config.max_concurrent:
                raise JobError(f"Queue is full ({self.config.max_queue} waiting). Try again later.")
            if len(self._jobs) >= self.config.max_jobs:
                self.cleanup(force_make_room=True)
                if len(self._jobs) >= self.config.max_jobs:
                    raise JobError("Too many retained jobs; none can be removed yet. Try again later.")
            job_id = uuid.uuid4().hex
            self.job_dir(job_id).mkdir(parents=True, exist_ok=False)
            self._file(job_id, "prompt.txt").write_text(prompt, encoding="utf-8")
            self._file(job_id, "stdout.txt").touch()
            self._file(job_id, "stderr.txt").touch()
            self._jobs[job_id] = {
                "job_id": job_id, "status": QUEUED, "created_at": _now(),
                "permission_mode": mode,
                "prompt_chars": len(prompt), "return_code": None,
                "timeout_seconds": self.config.job_timeout_seconds,
            }
            self._save(job_id)
            self._queue.append(job_id)
            self._dispatch()
            return {"job_id": job_id, "status": self._jobs[job_id]["status"], "permission_mode": mode}

    def _meta(self, job_id: str) -> dict[str, Any]:
        self.job_dir(job_id)  # validates the format before anything touches disk
        with self._lock:
            if job_id not in self._jobs:
                raise JobError("Unknown job ID.")
            return self._jobs[job_id]

    @staticmethod
    def _size(path: Path) -> int:
        try:
            return path.stat().st_size
        except OSError:
            return 0

    def get_status(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            meta = dict(self._meta(job_id))
        position = None
        with self._lock:
            if meta["status"] == QUEUED and job_id in self._queue:
                position = list(self._queue).index(job_id) + 1
        return {
            "job_id": job_id, "status": meta["status"], "reason": meta.get("reason"),
            "permission_mode": meta.get("permission_mode"), "queue_position": position, "created_at": meta.get("created_at"),
            "started_at": meta.get("started_at"), "finished_at": meta.get("finished_at"),
            "updated_at": meta.get("updated_at"), "return_code": meta.get("return_code"),
            "stdout_bytes": self._size(self._file(job_id, "stdout.txt")),
            "stderr_bytes": self._size(self._file(job_id, "stderr.txt")),
            "error": meta.get("error"),
        }

    def get_result(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            meta = dict(self._meta(job_id))
        status = meta["status"]
        if status in (QUEUED, RUNNING):
            return {"job_id": job_id, "status": status,
                    "message": "Not finished yet; call check_research_job again later."}
        report = ""
        report_file = self._file(job_id, "report.txt")
        try:
            report = report_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
        try:
            stderr = self._file(job_id, "stderr.txt").read_text(encoding="utf-8", errors="replace")
        except OSError:
            stderr = ""
        limit = self.config.max_result_chars
        truncated = len(report) > limit
        if truncated:
            report = (
                report[:limit]
                + f"\n\n[TRUNCATED: showing {limit} of {len(report)} characters. "
                f"Full report: {report_file}]"
            )
        return {
            "job_id": job_id, "status": status, "reason": meta.get("reason"),
            "permission_mode": meta.get("permission_mode"),
            "return_code": meta.get("return_code"), "report": report, "truncated": truncated,
            "stderr": redact(stderr[-STDERR_TAIL_CHARS:], secret_values()), "error": meta.get("error"),
            "artifacts_directory": str(self.job_dir(job_id)), "metadata": meta,
        }

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            items = sorted(self._jobs.values(), key=lambda m: m.get("created_at", ""), reverse=True)
            return [{"job_id": m["job_id"], "status": m["status"], "permission_mode": m.get("permission_mode"),
                     "created_at": m.get("created_at"), "finished_at": m.get("finished_at")} for m in items]

    def cancel(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            meta = self._meta(job_id)
            if meta["status"] == QUEUED:
                try:
                    self._queue.remove(job_id)
                except ValueError:
                    pass
                self._finish(job_id, CANCELLED, reason="cancelled_by_user")
            elif meta["status"] == RUNNING:
                self._terminate(job_id)
                self._finish(job_id, CANCELLED, reason="cancelled_by_user")
            return self.get_status(job_id)

    # ------------------------------------------------------------------ housekeeping

    def cleanup(self, force_make_room: bool = False) -> list[str]:
        """Delete finished jobs older than the retention period (and oldest ones if over the cap)."""
        removed: list[str] = []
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
                if expired or over_cap:
                    removed.append(meta["job_id"])
            for job_id in removed:
                shutil.rmtree(self.job_dir(job_id), ignore_errors=True)
                self._jobs.pop(job_id, None)
        return removed
