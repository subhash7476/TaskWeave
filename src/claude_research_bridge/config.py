"""Environment-based configuration with validation.

All problems are collected and raised together as a single ConfigError so the
user can fix everything in one pass. Secrets are never included in messages.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from platformdirs import user_data_dir

from .permissions import MODES, READ_ONLY, READ_WRITE

APP_NAME = "claude-research-bridge"

ENV_WORKSPACE = "CLAUDE_BRIDGE_WORKSPACE"
ENV_CLAUDE_BIN = "CLAUDE_BIN"
ENV_PROVIDER = "CLAUDE_BRIDGE_PROVIDER"
ENV_JOBS_DIR = "CLAUDE_BRIDGE_JOBS_DIR"
ENV_MAX_CONCURRENT = "CLAUDE_BRIDGE_MAX_CONCURRENT"
ENV_TIMEOUT = "CLAUDE_BRIDGE_JOB_TIMEOUT_SECONDS"
ENV_ALLOW_EDITS = "CLAUDE_BRIDGE_ALLOW_EDITS"  # deprecated alias, see load_config
ENV_MAX_PERMISSION_MODE = "CLAUDE_BRIDGE_MAX_PERMISSION_MODE"  # legacy name
ENV_MODEL_CLI_ALLOW_EDITS = "MODEL_CLI_ALLOW_EDITS"  # deprecated boolean alias
ENV_MODEL_CLI_MAX_PERMISSION_MODE = "MODEL_CLI_MAX_PERMISSION_MODE"
ENV_ALLOW_WEB = "CLAUDE_BRIDGE_ALLOW_WEB"
ENV_PASS_ENV = "CLAUDE_BRIDGE_PASS_ENV"
ENV_AUTH_TOKEN = "CLAUDE_BRIDGE_AUTH_TOKEN"
ENV_MAX_QUEUE = "CLAUDE_BRIDGE_MAX_QUEUE"
ENV_MAX_JOBS = "CLAUDE_BRIDGE_MAX_JOBS"
ENV_RETENTION_DAYS = "CLAUDE_BRIDGE_RETENTION_DAYS"
ENV_MAX_PROMPT_CHARS = "CLAUDE_BRIDGE_MAX_PROMPT_CHARS"
ENV_MAX_RESULT_CHARS = "CLAUDE_BRIDGE_MAX_RESULT_CHARS"
ENV_MAX_STDOUT_BYTES = "CLAUDE_BRIDGE_MAX_STDOUT_BYTES"
ENV_MAX_STDERR_BYTES = "CLAUDE_BRIDGE_MAX_STDERR_BYTES"
ENV_MAX_ARTIFACTS = "CLAUDE_BRIDGE_MAX_ARTIFACTS"
ENV_MAX_ARTIFACT_BYTES = "CLAUDE_BRIDGE_MAX_ARTIFACT_BYTES"
ENV_MAX_TOTAL_ARTIFACT_BYTES = "CLAUDE_BRIDGE_MAX_TOTAL_ARTIFACT_BYTES"
ENV_MAX_INLINE_ARTIFACT_BYTES = "CLAUDE_BRIDGE_MAX_INLINE_ARTIFACT_BYTES"
ENV_MAX_INLINE_ARTIFACT_RESPONSE_BYTES = "CLAUDE_BRIDGE_MAX_INLINE_ARTIFACT_RESPONSE_BYTES"
ENV_MAX_ATTACHMENTS = "CLAUDE_BRIDGE_MAX_ATTACHMENTS"
ENV_MAX_ATTACHMENT_BYTES = "CLAUDE_BRIDGE_MAX_ATTACHMENT_BYTES"
ENV_MAX_TOTAL_ATTACHMENT_BYTES = "CLAUDE_BRIDGE_MAX_TOTAL_ATTACHMENT_BYTES"
ENV_MAX_ATTACHMENT_FILENAME_CHARS = "CLAUDE_BRIDGE_MAX_ATTACHMENT_FILENAME_CHARS"

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}


class ConfigError(Exception):
    """Raised when configuration is missing or invalid."""

    def __init__(
        self,
        problems: list[str],
        warnings: list[str] | None = None,
    ):
        self.problems = list(problems)
        self.warnings = list(warnings or [])
        message = (
            "Invalid claude-research-bridge configuration:\n"
            + "\n".join(f"  - {p}" for p in self.problems)
        )
        if self.warnings:
            message += "\nConfiguration warnings:\n" + "\n".join(
                f"  - {warning}" for warning in self.warnings
            )
        super().__init__(message)


@dataclass(frozen=True)
class Config:
    workspace: Path
    claude_bin: str
    jobs_dir: Path
    max_concurrent: int = 1
    job_timeout_seconds: int = 1800
    max_permission_mode: str = READ_ONLY
    allow_web: bool = False
    pass_env: tuple[str, ...] = ()
    auth_token: str | None = field(default=None, repr=False)
    max_queue: int = 20
    max_jobs: int = 200
    retention_days: int = 14
    max_prompt_chars: int = 12000
    max_result_chars: int = 30000
    max_stdout_bytes: int = 10_000_000
    max_stderr_bytes: int = 1_000_000
    max_artifacts: int = 50
    max_artifact_bytes: int = 25_000_000
    max_total_artifact_bytes: int = 50_000_000
    max_inline_artifact_bytes: int = 1_000_000
    max_inline_artifact_response_bytes: int = 2_000_000
    max_attachments: int = 10
    max_attachment_bytes: int = 10 * 1024 * 1024
    max_total_attachment_bytes: int = 25 * 1024 * 1024
    max_attachment_filename_chars: int = 120
    provider: str = "claude"
    warnings: tuple[str, ...] = ()

    def __repr__(self) -> str:  # never show the token, even if repr=False is bypassed
        token = "<set>" if self.auth_token else "<unset>"
        return (
            f"Config(workspace={str(self.workspace)!r}, claude_bin={self.claude_bin!r}, "
            f"jobs_dir={str(self.jobs_dir)!r}, max_concurrent={self.max_concurrent}, "
            f"job_timeout_seconds={self.job_timeout_seconds}, "
            f"max_permission_mode={self.max_permission_mode}, allow_web={self.allow_web}, "
            f"auth_token={token}, max_queue={self.max_queue}, max_jobs={self.max_jobs}, "
            f"retention_days={self.retention_days}, provider={self.provider!r})"
        )


def default_jobs_dir() -> Path:
    return Path(user_data_dir(APP_NAME, appauthor=False)) / "jobs"


def _get(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _int(env: Mapping[str, str], name: str, default: int, minimum: int, problems: list[str]) -> int:
    raw = _get(env, name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        problems.append(f"{name} must be an integer, got {raw!r}.")
        return default
    if value < minimum:
        problems.append(f"{name} must be >= {minimum}, got {value}.")
        return default
    return value


def _bool(env: Mapping[str, str], name: str, default: bool, problems: list[str]) -> bool:
    raw = _get(env, name)
    if raw is None:
        return default
    low = raw.lower()
    if low in _TRUE:
        return True
    if low in _FALSE:
        return False
    problems.append(f"{name} must be true or false, got {raw!r}.")
    return default


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def load_config(env: Mapping[str, str] | None = None) -> Config:
    """Build a validated Config from environment variables (default: os.environ)."""
    env = os.environ if env is None else env
    problems: list[str] = []
    warnings: list[str] = []

    # Workspace: required, no default.
    workspace = Path(".")
    raw_ws = _get(env, ENV_WORKSPACE)
    if raw_ws is None:
        problems.append(
            f"{ENV_WORKSPACE} is required. Set it to the directory Claude should work in "
            "(it is fixed; prompts cannot change it)."
        )
    else:
        candidate = Path(raw_ws).expanduser()
        if not candidate.exists():
            problems.append(f"{ENV_WORKSPACE} does not exist: {raw_ws}")
        elif not candidate.is_dir():
            problems.append(f"{ENV_WORKSPACE} is not a directory: {raw_ws}")
        else:
            workspace = candidate.resolve()

    # Claude CLI.
    claude_bin = ""
    raw_bin = _get(env, ENV_CLAUDE_BIN)
    if raw_bin is not None:
        expanded = Path(raw_bin).expanduser()
        resolved = str(expanded.resolve()) if expanded.is_file() else shutil.which(raw_bin)
        if resolved is None:
            problems.append(f"{ENV_CLAUDE_BIN} does not point to an executable file: {raw_bin}")
        else:
            claude_bin = resolved
    else:
        found = shutil.which("claude")
        if found is None:
            problems.append(
                f"Claude Code CLI not found on PATH. Install it and sign in, or set {ENV_CLAUDE_BIN}."
            )
        else:
            claude_bin = found
    if claude_bin and os.name == "nt" and claude_bin.lower().endswith((".cmd", ".bat")):
        problems.append(
            f"{ENV_CLAUDE_BIN} resolves to a .cmd/.bat shim ({claude_bin}). Windows would pass prompts "
            "through cmd.exe, which truncates multi-line prompts and allows command injection. "
            "Point CLAUDE_BIN at the native claude.exe instead."
        )

    # Jobs dir.
    raw_jobs = _get(env, ENV_JOBS_DIR)
    jobs_dir = Path(raw_jobs).expanduser() if raw_jobs else default_jobs_dir()
    if jobs_dir.exists() and not jobs_dir.is_dir():
        problems.append(f"{ENV_JOBS_DIR} exists but is not a directory: {jobs_dir}")
    jobs_dir = jobs_dir.resolve()
    if workspace != Path(".") and _is_within(jobs_dir, workspace):
        problems.append(
            f"{ENV_JOBS_DIR} must not be inside {ENV_WORKSPACE}: {jobs_dir} is within {workspace}. "
            "Keep job prompts, reports, and artifacts outside the workspace."
        )

    max_concurrent = _int(env, ENV_MAX_CONCURRENT, 1, 1, problems)
    timeout = _int(env, ENV_TIMEOUT, 1800, 1, problems)
    # Permission settings are constraints: every explicitly supplied setting
    # must be valid, and all valid constraints must agree.
    permission_constraints: list[tuple[str, str]] = []
    permission_modes = (
        (ENV_MODEL_CLI_MAX_PERMISSION_MODE, False),
        (ENV_MAX_PERMISSION_MODE, False),
        (ENV_MODEL_CLI_ALLOW_EDITS, True),
        (ENV_ALLOW_EDITS, True),
    )

    for name, is_boolean_alias in permission_modes:
        if name not in env:
            continue

        # Presence is checked separately from _get(): an explicitly empty
        # permission setting is invalid, not equivalent to an absent setting.
        raw_value = env[name]
        if not isinstance(raw_value, str):
            problems.append(f"{name} must be a string.")
            if name != ENV_MODEL_CLI_MAX_PERMISSION_MODE:
                warnings.append(
                    f"{name} is deprecated; use {ENV_MODEL_CLI_MAX_PERMISSION_MODE} instead."
                )
            continue
        value = raw_value.strip()

        if name != ENV_MODEL_CLI_MAX_PERMISSION_MODE:
            warnings.append(
                f"{name} is deprecated; use {ENV_MODEL_CLI_MAX_PERMISSION_MODE} instead."
            )

        if not value:
            problems.append(f"{name} must not be empty or whitespace-only.")
            continue

        if is_boolean_alias:
            normalized = value.lower()
            if normalized in _TRUE:
                effective_mode = READ_WRITE
            elif normalized in _FALSE:
                effective_mode = READ_ONLY
            else:
                problems.append(f"{name} must be a recognized boolean value.")
                continue
        else:
            if value not in MODES:
                problems.append(f"{name} must be one of {', '.join(MODES)}.")
                continue
            effective_mode = value

        permission_constraints.append((name, effective_mode))

    distinct_modes = {mode for _, mode in permission_constraints}
    if len(distinct_modes) > 1:
        details = ", ".join(
            f"{name}={mode}" for name, mode in permission_constraints
        )
        problems.append(f"Permission settings conflict: {details}.")

    max_mode = (
        permission_constraints[0][1]
        if permission_constraints
        else READ_ONLY
    )
    allow_web = _bool(env, ENV_ALLOW_WEB, False, problems)
    pass_env = tuple(n.strip() for n in (_get(env, ENV_PASS_ENV) or "").split(",") if n.strip())
    max_queue = _int(env, ENV_MAX_QUEUE, 20, 0, problems)
    max_jobs = _int(env, ENV_MAX_JOBS, 200, 1, problems)
    retention_days = _int(env, ENV_RETENTION_DAYS, 14, 0, problems)
    max_prompt = _int(env, ENV_MAX_PROMPT_CHARS, 12000, 1, problems)
    max_result = _int(env, ENV_MAX_RESULT_CHARS, 30000, 100, problems)
    max_stdout = _int(env, ENV_MAX_STDOUT_BYTES, 10_000_000, 1, problems)
    max_stderr = _int(env, ENV_MAX_STDERR_BYTES, 1_000_000, 1, problems)
    max_artifacts = _int(env, ENV_MAX_ARTIFACTS, 50, 0, problems)
    max_artifact_bytes = _int(env, ENV_MAX_ARTIFACT_BYTES, 25_000_000, 1, problems)
    max_total_artifact_bytes = _int(
        env, ENV_MAX_TOTAL_ARTIFACT_BYTES, 50_000_000, 1, problems
    )
    max_inline_artifact_bytes = _int(
        env, ENV_MAX_INLINE_ARTIFACT_BYTES, 1_000_000, 1, problems
    )
    max_inline_artifact_response_bytes = _int(
        env, ENV_MAX_INLINE_ARTIFACT_RESPONSE_BYTES, 2_000_000, 1, problems
    )
    max_attachments = _int(env, ENV_MAX_ATTACHMENTS, 10, 0, problems)
    max_attachment_bytes = _int(
        env, ENV_MAX_ATTACHMENT_BYTES, 10 * 1024 * 1024, 1, problems
    )
    max_total_attachment_bytes = _int(
        env, ENV_MAX_TOTAL_ATTACHMENT_BYTES, 25 * 1024 * 1024, 1, problems
    )
    max_attachment_filename_chars = _int(
        env, ENV_MAX_ATTACHMENT_FILENAME_CHARS, 120, 1, problems
    )
    provider = _get(env, ENV_PROVIDER) or "claude"
    if provider != "claude":
        problems.append(
            f"{ENV_PROVIDER} must be 'claude' in this release; "
            f"got {provider!r}."
        )
    auth_token = _get(env, ENV_AUTH_TOKEN)

    if problems:
        raise ConfigError(problems, warnings)

    return Config(
        workspace=workspace,
        claude_bin=claude_bin,
        jobs_dir=jobs_dir,
        max_concurrent=max_concurrent,
        job_timeout_seconds=timeout,
        max_permission_mode=max_mode,
        allow_web=allow_web,
        pass_env=pass_env,
        auth_token=auth_token,
        max_queue=max_queue,
        max_jobs=max_jobs,
        retention_days=retention_days,
        max_prompt_chars=max_prompt,
        max_result_chars=max_result,
        max_stdout_bytes=max_stdout,
        max_stderr_bytes=max_stderr,
        max_artifacts=max_artifacts,
        max_artifact_bytes=max_artifact_bytes,
        max_total_artifact_bytes=max_total_artifact_bytes,
        max_inline_artifact_bytes=max_inline_artifact_bytes,
        max_inline_artifact_response_bytes=max_inline_artifact_response_bytes,
        max_attachments=max_attachments,
        max_attachment_bytes=max_attachment_bytes,
        max_total_attachment_bytes=max_total_attachment_bytes,
        max_attachment_filename_chars=max_attachment_filename_chars,
        provider=provider,
        warnings=tuple(warnings),
    )
