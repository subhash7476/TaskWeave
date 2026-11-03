"""First-run setup: the test task and the folder picker behind the control center's wizard.

``taskweave run-test`` (run_test) runs one tiny job in its own process and prints a JSON result. The
control center never builds a JobManager (see cancel_requests); it only spawns that subcommand
(TestRunner) and relays the capped result. Guardrails, from docs/architecture/onboarding-plan.md:

* only the workspace, jobs folder and CLI path of the wizard's values are used: no model, effort,
  cost, data-folder or attachment setting, and no TASKWEAVE_* variable from the environment;
* read_only and no tools at all (the job fails closed if the command would carry any);
* a short hard timeout, an explicit cost cap, a capped and redacted result;
* its own ``onboarding-test`` folder inside the jobs folder, which the viewer, retention and the
  recovery scan ignore because it is not a job folder;
* one test at a time.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import config as cfg
from . import permissions, runner, settings
from .pathing import is_link_like
from .providers.base import JobRequest
from .redaction import redact, secret_values

FOLDER_NAME = "onboarding-test"
STARTER_PROFILE = "taskweave"  # the profile the installer writes and the wizard suggests
MARKER = "TASKWEAVE_TEST_OK"
PROMPT = f"Reply with exactly {MARKER}. Do not use tools."
DEFAULT_TIMEOUT = 120
# One tiny call creates Claude Code's prompt cache (about 30k tokens), which alone can cost about
# $0.25 on a large model; a lower cap stops the CLI with error_max_budget_usd before it replies.
DEFAULT_MAX_COST_USD = 0.50
MAX_REPLY_CHARS = 300
MAX_REASON_CHARS = 300
RELAY_GRACE_SECONDS = 45  # the spawning route allows this much beyond the job's own timeout
MAX_LISTED_FOLDERS = 200

# Failures that clear up by themselves; the wizard says "try again" for these.
_TRANSIENT = re.compile(
    r"oauth|refresh|overloaded|rate.?limit|temporar|try again|econn|etimedout|network|\b(?:429|502|503|529)\b",
    re.IGNORECASE,
)


class OnboardingError(Exception):
    """The test could not even start (bad folders, CLI missing)."""


def _scrub(text: str, hide: list[str]) -> str:
    text = redact(text, secret_values())
    for value in sorted({h for h in hide if h and len(h) > 3}, key=len, reverse=True):
        text = text.replace(value, "<path>")
    return text


def _cap(text: object, limit: int) -> str:
    text = text if isinstance(text, str) else ""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _minimal_env(workspace: Path, jobs_dir: Path, claude_bin: str | None, timeout: int) -> dict[str, str]:
    """The environment the test runs with: this process's, minus every TaskWeave setting."""
    env = {
        k: v for k, v in os.environ.items()
        if not k.upper().startswith(("TASKWEAVE_", "CLAUDE_BRIDGE_", "MODEL_CLI_"))
    }
    env.update({
        cfg.ENV_WORKSPACE: str(workspace),
        cfg.ENV_JOBS_DIR: str(jobs_dir),
        cfg.ENV_TIMEOUT: str(timeout),
        cfg.ENV_MAX_CONCURRENT: "1",
        cfg.ENV_MAX_PERMISSION_MODE: permissions.READ_ONLY,
    })
    if claude_bin:
        env[cfg.ENV_CLAUDE_BIN] = claude_bin
    return env


def assert_tool_free(argv: list[str]) -> None:
    """Fail closed: the command must carry ``--tools ""`` and nothing that names a tool."""
    ok = (
        "--tools" in argv
        and argv[argv.index("--tools") + 1 : argv.index("--tools") + 2] == [""]
        and "--allowedTools" not in argv
        and "--disallowedTools" not in argv
        and not any(a.startswith("--add-dir") for a in argv)
    )
    if not ok:
        raise OnboardingError("The test could not be set up without tools, so it was not run.")


def _failure(reason: str, *, status: str = "failed", cli_version: str | None = None,
             hide: list[str] | None = None) -> dict[str, Any]:
    reason = _cap(_scrub(reason, hide or []), MAX_REASON_CHARS)
    return {
        "ok": False, "status": status, "reply": "", "reason": reason,
        "cli_version": cli_version, "retry": bool(_TRANSIENT.search(reason)),
    }


def run_test(
    workspace: str | os.PathLike, jobs_dir: str | os.PathLike, claude_bin: str | None = None,
    timeout: int = DEFAULT_TIMEOUT, max_cost_usd: float = DEFAULT_MAX_COST_USD,
    *, poll: float = 0.25,
) -> dict[str, Any]:
    """Run the test task and return a small, redacted result. Never raises for a failed test."""
    # Imported here so the control center, which imports this module for the folder picker and the
    # runner, never loads the job manager.
    from .jobs import COMPLETED, TERMINAL, JobError, JobManager

    workspace_path = Path(workspace).expanduser()
    root = Path(jobs_dir).expanduser()
    folder = root / FOLDER_NAME
    hide = [str(workspace_path), str(root), str(Path.home()), str(claude_bin or "")]
    try:
        config = cfg.load_config(_minimal_env(workspace_path, folder, claude_bin, timeout))
    except cfg.ConfigError as exc:
        return _failure("; ".join(exc.problems), status="not_started", hide=hide)
    if is_link_like(folder):
        return _failure("The test folder is a link; remove it and try again.", status="not_started")
    if folder.exists():
        shutil.rmtree(folder, ignore_errors=True)  # a leftover of an earlier failed test
    try:
        manager = JobManager(config)
    except OSError as exc:
        return _failure(f"Could not create the test folder ({type(exc).__name__}).", status="not_started")
    keep = True
    try:
        adapter = manager.providers.get("claude")
        probe = JobRequest(PROMPT, permissions.READ_ONLY, "claude", tool_free=True)
        assert_tool_free(adapter.build_launch(probe, config).argv)
        version = manager._provider_version(adapter)
        try:
            job = manager.submit(
                PROMPT, permission_mode=permissions.READ_ONLY, tool_free=True, max_cost_usd=max_cost_usd,
            )
        except JobError as exc:
            return _failure(str(exc), status="not_started", cli_version=version, hide=hide)
        job_id = job["job_id"]
        deadline = time.monotonic() + timeout + 20
        status = manager.get_status(job_id)
        while status["status"] not in TERMINAL and time.monotonic() < deadline:
            time.sleep(poll)
            status = manager.get_status(job_id)
        if status["status"] not in TERMINAL:
            manager.cancel(job_id)
            return _failure("The test did not finish in time.", status="timed_out", cli_version=version)
        result = manager.get_result(job_id)
        reply = _cap(_scrub(result.get("report") or "", hide), MAX_REPLY_CHARS)
        if result["status"] == COMPLETED and MARKER in reply:
            keep = False
            return {
                "ok": True, "status": COMPLETED, "reply": reply, "reason": "",
                "cli_version": version, "retry": False,
            }
        if result["status"] == COMPLETED:
            detail = "The reply did not contain the expected text."
        else:
            # The CLI's own message (an error envelope is the report) comes before the status code.
            detail = " ".join(str(x) for x in (
                reply, result.get("error"), result.get("stderr"), result.get("reason")) if x)
        return {**_failure(detail or "The test did not pass.", status=result["status"],
                           cli_version=version, hide=hide), "reply": reply}
    except OnboardingError as exc:
        return _failure(str(exc), status="not_started")
    finally:
        manager.close()
        if not keep:
            shutil.rmtree(folder, ignore_errors=True)


def list_folders(path: str | None) -> dict[str, Any]:
    """Subfolders of ``path`` (the user's home when empty) for the wizard's folder picker.

    Directories only, never a link or junction, sorted, bounded. The caller checks the token and the
    host; a typed path always works too, so this is only a convenience.
    """
    base = Path(path).expanduser() if path else Path.home()
    if not base.is_absolute():
        raise OnboardingError("Use a full path, for example one that starts with a drive letter or a slash.")
    try:
        base = base.resolve()
        # A folder that does not exist yet (the suggested one, a typo) shows its nearest existing parent.
        while not base.is_dir() and base.parent != base:
            base = base.parent
        if not base.is_dir():
            raise OnboardingError("That folder does not exist.")
        names: list[str] = []
        truncated = False
        for entry in os.scandir(base):
            try:
                if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                    continue
                if is_link_like(Path(entry.path)):
                    continue
            except OSError:
                continue
            if len(names) >= MAX_LISTED_FOLDERS:
                truncated = True
                break
            names.append(entry.name)
    except PermissionError:
        raise OnboardingError("That folder cannot be read.") from None
    except OSError as exc:
        raise OnboardingError(f"That folder cannot be read ({type(exc).__name__}).") from None
    parent = base.parent if base.parent != base else None
    return {
        "path": str(base), "parent": str(parent) if parent else None,
        "folders": sorted(names, key=str.lower), "truncated": truncated,
    }


def create_folder(path: str) -> str:
    """Create a folder (and its parents) for the wizard's "create it for me" and return its full path."""
    target = Path(path).expanduser()
    if not target.is_absolute():
        raise OnboardingError("Use a full path, for example one that starts with a drive letter or a slash.")
    if is_link_like(target):
        raise OnboardingError("That path is a link; choose a real folder.")
    try:
        target.mkdir(parents=True, exist_ok=True)
        return str(target.resolve())
    except OSError as exc:
        raise OnboardingError(f"Could not create that folder ({exc.strerror or type(exc).__name__}).") from None


def suggestions() -> dict[str, Any]:
    """What the wizard offers before the user has typed anything."""
    exe = Path(sys.executable).parent / ("taskweave.exe" if os.name == "nt" else "taskweave")
    return {
        # The installed command, for the client snippet; bare "taskweave" when this is not a venv install.
        "taskweave_command": str(exe) if exe.is_file() else "taskweave",
        "default_settings_path": str(settings.default_settings_path()),
        "home": str(Path.home()),
        "suggested_workspace": str(Path.home() / "TaskWeaveWorkspace"),
        "test_cost_usd": DEFAULT_MAX_COST_USD,
        "test_timeout_seconds": DEFAULT_TIMEOUT,
    }


class TestRunner:
    """Runs ``taskweave run-test`` for the control center: one at a time, hard wall-clock limit."""

    __test__ = False  # not a pytest class

    def __init__(self, spawn: Callable[[list[str]], subprocess.Popen] | None = None):
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {"state": "idle"}
        self._spawn = spawn or self._default_spawn

    @staticmethod
    def _default_spawn(argv: list[str]) -> subprocess.Popen:
        return subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
        )

    @staticmethod
    def command(workspace: str, jobs_dir: str, claude_bin: str | None,
                timeout: int, max_cost_usd: float) -> list[str]:
        argv = [
            sys.executable, "-m", "taskweave_mcp", "run-test",
            "--workspace", workspace, "--jobs-dir", jobs_dir,
            "--timeout", str(timeout), "--max-cost", f"{max_cost_usd:g}",
        ]
        if claude_bin:
            argv += ["--claude-bin", claude_bin]
        return argv

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def start(self, workspace: str, jobs_dir: str, claude_bin: str | None = None,
              timeout: int = DEFAULT_TIMEOUT, max_cost_usd: float = DEFAULT_MAX_COST_USD) -> bool:
        """False when a test is already running."""
        with self._lock:
            if self._state["state"] == "running":
                return False
            self._state = {"state": "running", "started_at": time.time()}
        argv = self.command(workspace, jobs_dir, claude_bin, timeout, max_cost_usd)
        hide = [workspace, jobs_dir, str(claude_bin or ""), str(Path.home())]
        threading.Thread(target=self._work, args=(argv, timeout, hide), daemon=True).start()
        return True

    def _finish(self, result: dict[str, Any]) -> None:
        with self._lock:
            self._state = {"state": "done", "result": result}

    def _work(self, argv: list[str], timeout: int, hide: list[str]) -> None:
        try:
            proc = self._spawn(argv)
        except OSError as exc:
            self._finish(_failure(f"Could not start the test ({type(exc).__name__}).", status="not_started"))
            return
        try:
            out, _err = proc.communicate(timeout=timeout + RELAY_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            runner.terminate_tree_verified(proc.pid)
            proc.communicate()
            self._finish(_failure("The test did not finish in time.", status="timed_out"))
            return
        except Exception as exc:  # the relay must always end in a result
            self._finish(_failure(f"The test could not be read ({type(exc).__name__}).", status="not_started"))
            return
        self._finish(parse_result(out or "", hide))


def parse_result(out: str, hide: list[str]) -> dict[str, Any]:
    """The last JSON line of run-test's output, rebuilt field by field so nothing else gets through."""
    for line in reversed(out.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(raw, Mapping):
            continue
        version = raw.get("cli_version")
        return {
            "ok": raw.get("ok") is True,
            "status": _cap(raw.get("status"), 30) or "failed",
            "reply": _cap(_scrub(raw.get("reply") or "", hide), MAX_REPLY_CHARS),
            "reason": _cap(_scrub(raw.get("reason") or "", hide), MAX_REASON_CHARS),
            "cli_version": _cap(version, 80) if isinstance(version, str) else None,
            "retry": raw.get("retry") is True,
        }
    return _failure("The test produced no result.", status="failed")
