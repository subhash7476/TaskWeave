"""Environment-based configuration with validation.

All problems are collected and raised together as a single ConfigError so the
user can fix everything in one pass. Secrets are never included in messages.

Settings use the canonical ``TASKWEAVE_`` prefix. The original ``CLAUDE_BRIDGE_``
names (and ``MODEL_CLI_`` for the permission settings) are still accepted as
deprecated aliases. Rules, applied per setting:

* ordinary setting: the canonical name wins when several names are set;
* sensitive setting (it can widen access or change what runs): different values
  under different names are a configuration error, never a silent choice;
* permission settings: every name supplied is a constraint, and they must all
  resolve to the same mode (see ``load_config``).
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from platformdirs import user_data_dir

from . import launchers, tool_names
from .permissions import MODES, READ_ONLY, READ_WRITE
from .providers import catalog
from .providers.base import EFFORTS, ProviderSpec

# Per-user data folder names. New installs use APP_NAME; a folder created under the original
# name keeps being used (see resolve_default_jobs_dir). Neither is ever moved or deleted.
APP_NAME = "taskweave"
LEGACY_APP_NAME = "claude-research-bridge"
_JOB_FOLDER_RE = re.compile(r"[0-9a-f]{32}")

ENV_PREFIX = "TASKWEAVE_"
LEGACY_ENV_PREFIX = "CLAUDE_BRIDGE_"

ENV_WORKSPACE = "TASKWEAVE_WORKSPACE"
ENV_CLAUDE_BIN = "TASKWEAVE_CLAUDE_BIN"
LEGACY_ENV_CLAUDE_BIN = "CLAUDE_BIN"  # accepted without a deprecation warning
ENV_PROVIDER = "TASKWEAVE_PROVIDER"
ENV_JOBS_DIR = "TASKWEAVE_JOBS_DIR"
# Loopback URL of the optional session viewer/control center. When set, job responses include
# a clickable watch link for the thread's turn. Empty/unset: no link.
ENV_VIEWER_URL = "TASKWEAVE_VIEWER_URL"
# Extra folders read_only jobs may read (separated like PATH: ";" on Windows, ":" elsewhere).
ENV_DATA_DIRS = "TASKWEAVE_DATA_DIRS"
MAX_DATA_DIRS = 20
# Named working folders a job may be run in, each with the highest permission mode it allows.
# Entries are "name|mode|path", separated like PATH (";" on Windows, ":" elsewhere).
ENV_FOLDERS = "TASKWEAVE_FOLDERS"
MAX_FOLDERS = 20
WORKSPACE_FOLDER = "workspace"  # the implicit folder name for the configured workspace
FOLDER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
ENV_MAX_CONCURRENT = "TASKWEAVE_MAX_CONCURRENT"
ENV_TIMEOUT = "TASKWEAVE_JOB_TIMEOUT_SECONDS"
ENV_MAX_PERMISSION_MODE = "TASKWEAVE_MAX_PERMISSION_MODE"  # canonical permission ceiling
# What a job gets when the client does not say: the permission mode (never above the ceiling or the folder's
# own highest mode) and the working folder (``workspace`` or the name of a working folder).
ENV_DEFAULT_PERMISSION_MODE = "TASKWEAVE_DEFAULT_PERMISSION_MODE"
ENV_DEFAULT_FOLDER = "TASKWEAVE_DEFAULT_FOLDER"
# Whether the prompt may pick the working folder: "prompt" (a #name tag or a folder's full path in the prompt)
# or "explicit" (only the folder argument, the thread and the default). See folder_refs.py.
ENV_FOLDER_ROUTING = "TASKWEAVE_FOLDER_ROUTING"
FOLDER_ROUTINGS = ("prompt", "explicit")
# Parent folders whose immediate subfolders each become a working folder named after the subfolder, all with
# the group's highest mode: "mode|filter|path" entries (filter "all", or "git" for subfolders that hold .git),
# separated like PATH. New subfolders appear without a settings change (folder_groups.py).
ENV_FOLDER_GROUPS = "TASKWEAVE_FOLDER_GROUPS"
MAX_FOLDER_GROUPS = 10
GROUP_FILTERS = ("all", "git")
# Optional per folder: other names a #tag or the folder argument may use, and a short description for clients.
# Entries are "name|alias,alias|description" separated by ";".
ENV_FOLDER_DETAILS = "TASKWEAVE_FOLDER_DETAILS"
MAX_FOLDER_DESCRIPTION_CHARS = 120
MAX_FOLDER_ALIASES = 5
# Whether job responses include each working folder's path (off: names only).
ENV_SHOW_FOLDER_PATHS = "TASKWEAVE_SHOW_FOLDER_PATHS"
# Group a ChatGPT chat's threads by its openai/session key (conversations.py, thread-linking plan P0.4). Off.
ENV_CONVERSATION_LINKING = "TASKWEAVE_CONVERSATION_LINKING"
# Settings a running server re-reads from its profile before each job (the live folder registry); the
# workspace, jobs folder, permission cap, CLI paths and transport need a restart.
# Where a server with a profile takes the live folder settings from when the environment also sets them:
# "environment" (default: the environment pins them, like every setting) or "profile" (the profile wins and the
# environment's copies are used only while the settings file cannot be read). The Connect page's launcher
# writes "profile", so its copies are a fallback and a change in Settings needs no new launcher.
ENV_FOLDER_SETTINGS = "TASKWEAVE_FOLDER_SETTINGS"
FOLDER_SETTINGS_SOURCES = ("environment", "profile")
LIVE_FOLDER_ENVS = (ENV_FOLDERS, ENV_FOLDER_GROUPS, ENV_FOLDER_DETAILS, ENV_DEFAULT_FOLDER, ENV_DEFAULT_PERMISSION_MODE,
                    ENV_FOLDER_ROUTING, ENV_SHOW_FOLDER_PATHS, ENV_CONVERSATION_LINKING)
LEGACY_ENV_MAX_PERMISSION_MODE = "CLAUDE_BRIDGE_MAX_PERMISSION_MODE"  # deprecated
ENV_MODEL_CLI_MAX_PERMISSION_MODE = "MODEL_CLI_MAX_PERMISSION_MODE"  # deprecated
ENV_MODEL_CLI_ALLOW_EDITS = "MODEL_CLI_ALLOW_EDITS"  # deprecated boolean alias
ENV_ALLOW_EDITS = "CLAUDE_BRIDGE_ALLOW_EDITS"  # deprecated boolean alias, see load_config
ENV_ALLOW_WEB = "TASKWEAVE_ALLOW_WEB"
# Optional desktop notification when a job finishes. Off by default.
ENV_DESKTOP_NOTIFY = "TASKWEAVE_DESKTOP_NOTIFY"
# Diagnostic: record which _meta keys a client sends with start_task, as salted hashes (request_probe.py).
ENV_DEBUG_REQUEST_META = "TASKWEAVE_DEBUG_REQUEST_META"
# Claude jobs stream their events to stdout.txt so a running job can be followed. Off by default.
ENV_STREAM_OUTPUT = "TASKWEAVE_STREAM_OUTPUT"
# Jobs that wait for files the person uploads in the control center (uploads.py): open the control
# center at such a job (on by default), and how long the job waits for the upload.
ENV_OPEN_UPLOAD_PAGE = "TASKWEAVE_OPEN_UPLOAD_PAGE"
ENV_UPLOAD_WAIT_SECONDS = "TASKWEAVE_UPLOAD_WAIT_SECONDS"
ENV_TOOL_NAMES = "TASKWEAVE_TOOL_NAMES"  # both | task | research (tool_names.py)
ENV_PASS_ENV = "TASKWEAVE_PASS_ENV"
ENV_AUTH_TOKEN = "TASKWEAVE_AUTH_TOKEN"
ENV_MAX_QUEUE = "TASKWEAVE_MAX_QUEUE"
ENV_MAX_JOBS = "TASKWEAVE_MAX_JOBS"
ENV_RETENTION_DAYS = "TASKWEAVE_RETENTION_DAYS"
ENV_MAX_PROMPT_CHARS = "TASKWEAVE_MAX_PROMPT_CHARS"
ENV_MAX_RESULT_CHARS = "TASKWEAVE_MAX_RESULT_CHARS"
ENV_MAX_STDOUT_BYTES = "TASKWEAVE_MAX_STDOUT_BYTES"
ENV_MAX_STDERR_BYTES = "TASKWEAVE_MAX_STDERR_BYTES"
ENV_MAX_ARTIFACTS = "TASKWEAVE_MAX_ARTIFACTS"
ENV_MAX_ARTIFACT_BYTES = "TASKWEAVE_MAX_ARTIFACT_BYTES"
ENV_MAX_TOTAL_ARTIFACT_BYTES = "TASKWEAVE_MAX_TOTAL_ARTIFACT_BYTES"
ENV_MAX_INLINE_ARTIFACT_BYTES = "TASKWEAVE_MAX_INLINE_ARTIFACT_BYTES"
ENV_MAX_INLINE_ARTIFACT_RESPONSE_BYTES = "TASKWEAVE_MAX_INLINE_ARTIFACT_RESPONSE_BYTES"
ENV_MAX_ATTACHMENTS = "TASKWEAVE_MAX_ATTACHMENTS"
ENV_MAX_ATTACHMENT_BYTES = "TASKWEAVE_MAX_ATTACHMENT_BYTES"
ENV_MAX_TOTAL_ATTACHMENT_BYTES = "TASKWEAVE_MAX_TOTAL_ATTACHMENT_BYTES"
ENV_MAX_ATTACHMENT_FILENAME_CHARS = "TASKWEAVE_MAX_ATTACHMENT_FILENAME_CHARS"
# Model policy: what a client may choose per job, and what is used when it does not choose.
# Re-read from the settings file before every job (see settings.reload_policy).
ENV_MODELS = "TASKWEAVE_MODELS"
ENV_DEFAULT_MODEL = "TASKWEAVE_DEFAULT_MODEL"
ENV_EFFORTS = "TASKWEAVE_EFFORTS"
ENV_DEFAULT_EFFORT = "TASKWEAVE_DEFAULT_EFFORT"
ENV_MAX_COST_USD = "TASKWEAVE_MAX_COST_USD"
ENV_DAILY_BUDGET_USD = "TASKWEAVE_DAILY_BUDGET_USD"
ENV_MONTHLY_BUDGET_USD = "TASKWEAVE_MONTHLY_BUDGET_USD"
ENV_FALLBACK_MODEL = "TASKWEAVE_FALLBACK_MODEL"
# Settings file and profile (see settings.py).
ENV_CONFIG = "TASKWEAVE_CONFIG"
ENV_PROFILE = "TASKWEAVE_PROFILE"
# Providers a server can run (TASKWEAVE_PROVIDER picks the one used when a client names none).
ENV_PROVIDERS = "TASKWEAVE_PROVIDERS"

POLICY_FIELDS = ("models", "default_model", "efforts", "default_effort", "max_cost_usd", "fallback_model")

# Per-provider settings. Claude keeps the names it has always used; any other provider reads
# TASKWEAVE_<ID>_<SUFFIX>, for example TASKWEAVE_CODEX_BIN or TASKWEAVE_GEMINI_MODELS.
PROVIDER_SETTINGS = ("BIN", "PASS_ENV", "MODELS", "DEFAULT_MODEL", "EFFORTS", "DEFAULT_EFFORT",
                     "MAX_COST_USD", "FALLBACK_MODEL", "ALLOW_UNCAPPED")
_CLAUDE_SETTING_NAMES = {
    "BIN": ENV_CLAUDE_BIN, "PASS_ENV": ENV_PASS_ENV, "MODELS": ENV_MODELS,
    "DEFAULT_MODEL": ENV_DEFAULT_MODEL, "EFFORTS": ENV_EFFORTS, "DEFAULT_EFFORT": ENV_DEFAULT_EFFORT,
    "MAX_COST_USD": ENV_MAX_COST_USD, "FALLBACK_MODEL": ENV_FALLBACK_MODEL,
    "ALLOW_UNCAPPED": "TASKWEAVE_CLAUDE_ALLOW_UNCAPPED",
}
# Names introduced with multi-provider support have no CLAUDE_BRIDGE_ alias.
_NO_LEGACY_NAMES = {
    ENV_PROVIDERS, ENV_DATA_DIRS, ENV_FOLDERS, ENV_DEFAULT_PERMISSION_MODE, ENV_DEFAULT_FOLDER, ENV_FOLDER_ROUTING,
    ENV_FOLDER_DETAILS, ENV_SHOW_FOLDER_PATHS, ENV_FOLDER_SETTINGS, ENV_FOLDER_GROUPS, ENV_CONVERSATION_LINKING,
    ENV_VIEWER_URL, ENV_DESKTOP_NOTIFY, ENV_STREAM_OUTPUT, ENV_OPEN_UPLOAD_PAGE, ENV_UPLOAD_WAIT_SECONDS,
    ENV_DEBUG_REQUEST_META, ENV_DAILY_BUDGET_USD, ENV_MONTHLY_BUDGET_USD, ENV_TOOL_NAMES,
    _CLAUDE_SETTING_NAMES["ALLOW_UNCAPPED"],
}


def provider_setting(provider_id: str, suffix: str) -> str:
    """The environment variable holding one provider setting (see PROVIDER_SETTINGS)."""
    if suffix not in PROVIDER_SETTINGS:
        raise KeyError(suffix)
    if provider_id == "claude":
        return _CLAUDE_SETTING_NAMES[suffix]
    return f"{ENV_PREFIX}{provider_id.upper()}_{suffix}"


def _is_new_provider_setting(name: str) -> bool:
    return any(name.startswith(f"{ENV_PREFIX}{pid.upper()}_") for pid in catalog.ids() if pid != "claude")

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}
_NO_DEPRECATION_WARNING = {LEGACY_ENV_CLAUDE_BIN}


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
            "Invalid TaskWeave configuration:\n"
            + "\n".join(f"  - {p}" for p in self.problems)
        )
        if self.warnings:
            message += "\nConfiguration warnings:\n" + "\n".join(
                f"  - {warning}" for warning in self.warnings
            )
        super().__init__(message)


@dataclass(frozen=True)
class ProviderSettings:
    """One provider's settings. Claude's live in Config's own fields (see Config.settings_for)."""

    bin: str
    pass_env: tuple[str, ...] = ()
    models: tuple[str, ...] = ()
    default_model: str | None = None
    efforts: tuple[str, ...] = ()
    default_effort: str | None = None
    max_cost_usd: float | None = None
    fallback_model: str | None = None
    allow_uncapped: bool = False  # run jobs although the CLI cannot enforce max_cost_usd

    def policy(self) -> dict:
        return {key: getattr(self, key) for key in POLICY_FIELDS}


@dataclass(frozen=True)
class NamedFolder:
    """A folder a job may be run in, chosen by name. ``max_mode`` is the highest permission mode a
    job may use there; a job's mode is also limited by the server's permission ceiling."""

    name: str
    path: Path
    max_mode: str
    group: Path | None = None  # the folder group it was found in; None for a folder listed by name


@dataclass(frozen=True)
class FolderGroup:
    """A parent folder whose immediate subfolders are working folders (folder_groups.py)."""

    path: Path
    max_mode: str
    git_only: bool = False


@dataclass(frozen=True)
class FolderDetail:
    """What the operator says about a folder: other names it answers to and a short description."""

    aliases: tuple[str, ...] = ()
    description: str = ""


@dataclass(frozen=True)
class Config:
    workspace: Path
    claude_bin: str
    jobs_dir: Path
    data_dirs: tuple[Path, ...] = ()  # read-only folders added to read_only jobs (see data_dirs_for)
    folders: tuple[NamedFolder, ...] = ()  # extra working folders, each with its own highest mode
    max_concurrent: int = 1
    job_timeout_seconds: int = 1800
    max_permission_mode: str = READ_ONLY
    default_permission_mode: str = READ_ONLY  # used when a job asks for no mode
    default_folder: str = WORKSPACE_FOLDER  # used when a job asks for no folder
    folder_routing: str = "prompt"  # FOLDER_ROUTINGS: may a #name tag or a folder path in the prompt pick it
    folder_details: Mapping[str, FolderDetail] = field(default_factory=dict)  # by folder name, workspace included
    folder_groups: tuple[FolderGroup, ...] = ()  # their subfolders are in `folders` too, with `group` set
    folder_notes: tuple[str, ...] = ()  # what expanding the groups skipped and why, for Health
    show_folder_paths: bool = False  # job responses list folder paths, not only names
    conversation_linking: bool = False  # record each job's chat (conversation_ref); groups threads, never merges
    allow_web: bool = False
    desktop_notify: bool = False
    stream_output: bool = False
    debug_request_meta: bool = False  # diagnostic probe of start_task's _meta (request_probe.py)
    # False here so a Config built in code (tests) never opens a browser; load_config defaults to True.
    open_upload_page: bool = False
    upload_wait_seconds: int = 1800
    tool_names: str = tool_names.DEFAULT  # which MCP tool names to offer (tool_names.CHOICES)
    pass_env: tuple[str, ...] = ()
    auth_token: str | None = field(default=None, repr=False)
    max_queue: int = 20
    max_jobs: int = 200
    retention_days: int = 14
    daily_budget_usd: float | None = None  # all jobs together, per local day (budget.py)
    monthly_budget_usd: float | None = None
    viewer_url: str | None = None  # loopback viewer/control-center base URL, or None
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
    models: tuple[str, ...] = ()  # empty: any model may be requested
    default_model: str | None = None
    efforts: tuple[str, ...] = ()  # empty: any effort level may be requested
    default_effort: str | None = None
    max_cost_usd: float | None = None
    fallback_model: str | None = None
    settings_path: Path | None = None  # set when started with a settings profile
    profile: str | None = None
    warnings: tuple[str, ...] = ()
    providers: tuple[str, ...] = ("claude",)  # enabled providers; `provider` is the default one
    provider_settings: Mapping[str, ProviderSettings] = field(default_factory=dict)  # not Claude

    def settings_for(self, provider_id: str) -> ProviderSettings:
        """A provider's settings. Raises KeyError for a provider this server has not set up."""
        if provider_id == "claude":
            return ProviderSettings(bin=self.claude_bin, pass_env=self.pass_env,
                                    **{key: getattr(self, key) for key in POLICY_FIELDS})
        return self.provider_settings[provider_id]

    def __repr__(self) -> str:  # never show the token, even if repr=False is bypassed
        token = "<set>" if self.auth_token else "<unset>"
        return (
            f"Config(workspace={str(self.workspace)!r}, claude_bin={self.claude_bin!r}, "
            f"jobs_dir={str(self.jobs_dir)!r}, data_dirs={[str(d) for d in self.data_dirs]!r}, "
            f"max_concurrent={self.max_concurrent}, "
            f"job_timeout_seconds={self.job_timeout_seconds}, "
            f"max_permission_mode={self.max_permission_mode}, allow_web={self.allow_web}, "
            f"auth_token={token}, max_queue={self.max_queue}, max_jobs={self.max_jobs}, "
            f"retention_days={self.retention_days}, provider={self.provider!r}, "
            f"providers={self.providers!r})"
        )


def _jobs_path_for(app_name: str) -> Path:
    return Path(user_data_dir(app_name, appauthor=False)) / "jobs"


def _has_jobs(path: Path) -> bool:
    """True if `path` holds at least one job folder (a 32-character hex name)."""
    try:
        return any(child.is_dir() and _JOB_FOLDER_RE.fullmatch(child.name) for child in path.iterdir())
    except OSError as exc:
        raise ConfigError([
            f"Cannot read the job folder {path} ({exc.strerror or type(exc).__name__}). "
            f"Fix its permissions, or choose a folder explicitly with {ENV_JOBS_DIR}."
        ]) from None


def resolve_default_jobs_dir() -> tuple[Path, list[str]]:
    """The jobs folder to use when no jobs directory setting is given, plus notices to show.

    New installs use the TaskWeave folder. A folder created under the original name stays in use
    so existing jobs remain visible. Nothing is created, moved, merged or deleted here.

    * neither exists, or only the new one exists: the new one;
    * only the original exists: the original (with a notice);
    * both exist, only one holds jobs: that one (a notice if it is the original);
    * both exist and neither holds jobs: the new one;
    * both exist and both hold jobs: ConfigError. Choosing one would hide the other's jobs, so the
      operator must choose with the jobs directory setting.
    """
    new, old = _jobs_path_for(APP_NAME), _jobs_path_for(LEGACY_APP_NAME)
    problems = [f"{p} exists but is not a directory." for p in (new, old) if p.exists() and not p.is_dir()]
    if problems:
        raise ConfigError(problems)
    new_exists, old_exists = new.is_dir(), old.is_dir()
    if not old_exists:
        return new, []
    old_has = _has_jobs(old)
    if not new_exists:
        return old, [_using_original_notice(old, new)]
    new_has = _has_jobs(new)
    if new_has and old_has:
        raise ConfigError([
            f"Job folders exist in two places and both contain jobs: {new} and {old}. TaskWeave will not "
            f"guess which one to use. Set {ENV_JOBS_DIR} to the one you want (jobs in the other will not "
            "be shown), or move its job folders into it yourself."
        ])
    if old_has:
        return old, [_using_original_notice(old, new)]
    return new, []


def _using_original_notice(old: Path, new: Path) -> str:
    return (
        f"Using the existing job folder {old} (created before the rename to TaskWeave). New jobs are "
        f"saved there too. Jobs are never moved automatically; to start using {new}, set "
        f"{ENV_JOBS_DIR} to it."
    )


def default_jobs_dir() -> Path:
    return resolve_default_jobs_dir()[0]


def legacy_names(canonical: str) -> tuple[str, ...]:
    """Deprecated names still accepted for a canonical setting name."""
    if canonical == ENV_CLAUDE_BIN:
        return (LEGACY_ENV_CLAUDE_BIN,)
    if canonical in _NO_LEGACY_NAMES or _is_new_provider_setting(canonical):
        return ()
    if canonical.startswith(ENV_PREFIX):
        return (LEGACY_ENV_PREFIX + canonical[len(ENV_PREFIX):],)
    return ()


def _get(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _comparable(kind: str, value: str):
    """Normalize a value so that equivalent spellings compare equal."""
    if kind == "path":
        try:
            return os.path.normcase(str(Path(value).expanduser().resolve()))
        except (OSError, RuntimeError):
            return value
    if kind == "list":
        return frozenset(n.strip().upper() for n in value.split(",") if n.strip())
    if kind == "bool":
        low = value.lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        return low
    return value


def _setting(
    env: Mapping[str, str],
    canonical: str,
    problems: list[str],
    warnings: list[str],
    kind: str = "text",
    sensitive: bool = False,
) -> tuple[str, str | None]:
    """Resolve a setting from its canonical name and deprecated aliases.

    Returns ``(name_used, value)``; ``value`` is None when no name is set (an empty or
    whitespace-only value counts as unset). The canonical name is preferred. Every deprecated
    name that is set adds a warning, even when the canonical name is also set. For a sensitive
    setting, different values under different names are a problem, and so is a canonical name
    that is present but empty (it must not quietly fall back to a stale deprecated name);
    values are never shown.
    """
    canonical_unusable = False
    if sensitive and canonical in env:
        raw = env[canonical]
        if not isinstance(raw, str):
            problems.append(f"{canonical} must be a string.")
            canonical_unusable = True
        elif not raw.strip():
            problems.append(
                f"{canonical} is set but empty. Give it a value, or remove it from the environment."
            )
            canonical_unusable = True
    found = []
    for name in (canonical, *legacy_names(canonical)):
        if canonical_unusable and name == canonical:
            continue
        value = _get(env, name)
        if value is not None:
            found.append((name, value))
    if not found:
        return canonical, None
    for name, _ in found:
        if name != canonical and name not in _NO_DEPRECATION_WARNING:
            warnings.append(f"{name} is deprecated; use {canonical} instead.")
    if sensitive and len({_comparable(kind, value) for _, value in found}) > 1:
        names = " and ".join(name for name, _ in found)
        problems.append(
            f"{names} are both set, to different values. Remove the deprecated one or make "
            "them match (values are not shown)."
        )
    return found[0]


def _dollars(env: Mapping[str, str], name: str, problems: list[str], warnings: list[str]) -> float | None:
    """An optional amount of US dollars: more than 0 and less than a million, or unset."""
    used, raw = _setting(env, name, problems, warnings)
    if raw is None:
        return None
    try:
        value = float(raw)
    except ValueError:
        problems.append(f"{used} must be a number of US dollars, got {raw!r}.")
        return None
    if not 0 < value < 1_000_000:
        problems.append(f"{used} must be more than 0 and less than 1000000, got {raw}.")
        return None
    return value


def _int(
    env: Mapping[str, str],
    name: str,
    default: int,
    minimum: int,
    problems: list[str],
    warnings: list[str],
) -> int:
    used, raw = _setting(env, name, problems, warnings)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        problems.append(f"{used} must be an integer, got {raw!r}.")
        return default
    if value < minimum:
        problems.append(f"{used} must be >= {minimum}, got {value}.")
        return default
    return value


def _bool(
    env: Mapping[str, str],
    name: str,
    default: bool,
    problems: list[str],
    warnings: list[str],
    sensitive: bool = False,
) -> bool:
    used, raw = _setting(env, name, problems, warnings, kind="bool", sensitive=sensitive)
    if raw is None:
        return default
    low = raw.lower()
    if low in _TRUE:
        return True
    if low in _FALSE:
        return False
    problems.append(f"{used} must be true or false, got {raw!r}.")
    return default


def valid_model_name(model: object) -> bool:
    """A model name or alias as the CLI accepts it: no surrounding space or control characters."""
    return (
        isinstance(model, str)
        and bool(model)
        and model == model.strip()
        and len(model) <= 200
        and not any(ord(ch) < 32 or ord(ch) == 127 or ch == "," for ch in model)
    )


def parse_policy(env: Mapping[str, str], problems: list[str], warnings: list[str],
                 provider_id: str = "claude") -> dict:
    """One provider's model policy settings, validated. Keys are POLICY_FIELDS.

    Also checks the policy against what the provider's CLI can do: effort levels it has, a
    fallback model, and a cost cap it can enforce (otherwise jobs are refused unless the
    operator sets the provider's ALLOW_UNCAPPED setting).
    """
    name = lambda suffix: provider_setting(provider_id, suffix)  # noqa: E731
    env_models, env_default_model, env_efforts = name("MODELS"), name("DEFAULT_MODEL"), name("EFFORTS")
    env_default_effort, env_cost, env_fallback = name("DEFAULT_EFFORT"), name("MAX_COST_USD"), name("FALLBACK_MODEL")
    spec = catalog.spec(provider_id) if catalog.has(provider_id) else None
    levels = spec.effort_levels if spec is not None else EFFORTS

    _, raw_models = _setting(env, env_models, problems, warnings, kind="list", sensitive=True)
    models = tuple(dict.fromkeys(m.strip() for m in (raw_models or "").split(",") if m.strip()))
    for model in models:
        if not valid_model_name(model):
            problems.append(f"{env_models} contains an invalid model name: {model!r}.")
    _, default_model = _setting(env, env_default_model, problems, warnings, sensitive=True)
    if default_model is not None:
        if not valid_model_name(default_model):
            problems.append(f"{env_default_model} is not a valid model name: {default_model!r}.")
        elif models and default_model not in models:
            problems.append(f"{env_default_model} must be one of {env_models} ({', '.join(models)}).")
    _, raw_efforts = _setting(env, env_efforts, problems, warnings, kind="list", sensitive=True)
    efforts = tuple(dict.fromkeys(e.strip().lower() for e in (raw_efforts or "").split(",") if e.strip()))
    unknown = [e for e in efforts if e not in EFFORTS]
    if unknown:
        problems.append(f"{env_efforts} may only contain {', '.join(EFFORTS)}; got {', '.join(unknown)}.")
    elif efforts and not set(efforts) <= set(levels):
        problems.append(_no_effort(spec, env_efforts, levels))
    _, default_effort = _setting(env, env_default_effort, problems, warnings, sensitive=True)
    if default_effort is not None:
        default_effort = default_effort.lower()
        if default_effort not in EFFORTS:
            problems.append(f"{env_default_effort} must be one of {', '.join(EFFORTS)}.")
        elif efforts and default_effort not in efforts:
            problems.append(f"{env_default_effort} must be one of {env_efforts} ({', '.join(efforts)}).")
        elif default_effort not in levels:
            problems.append(_no_effort(spec, env_default_effort, levels))
    used, raw_cost = _setting(env, env_cost, problems, warnings, sensitive=True)
    max_cost = None
    if raw_cost is not None:
        try:
            max_cost = float(raw_cost)
        except ValueError:
            problems.append(f"{used} must be a number of US dollars, got {raw_cost!r}.")
        else:
            if not 0 < max_cost < 1_000_000:
                problems.append(f"{used} must be more than 0 and less than 1000000, got {raw_cost}.")
                max_cost = None
    if max_cost is not None and spec is not None and not spec.enforces_cost_cap:
        env_uncapped = name("ALLOW_UNCAPPED")
        if not _bool(env, env_uncapped, False, problems, warnings, sensitive=True):
            problems.append(
                f"{used} is set, but {spec.display_name} cannot stop a job at a cost cap, so its jobs "
                f"would run uncapped. Remove the cap, or set {env_uncapped}=true to accept that."
            )
    _, fallback = _setting(env, env_fallback, problems, warnings, sensitive=True)
    if fallback is not None:
        if not valid_model_name(fallback):
            problems.append(f"{env_fallback} is not a valid model name: {fallback!r}.")
        elif spec is not None and not spec.fallback_model:
            problems.append(f"{env_fallback} is set, but {spec.display_name} has no fallback model setting.")
    return {
        "models": models, "default_model": default_model, "efforts": efforts,
        "default_effort": default_effort, "max_cost_usd": max_cost, "fallback_model": fallback,
    }


def _no_effort(spec: ProviderSpec | None, setting: str, levels: tuple[str, ...]) -> str:
    who = spec.display_name if spec is not None else "This provider"
    if not levels:
        return f"{setting} is set, but {who} has no effort setting."
    return f"{setting} may only contain levels {who} supports: {', '.join(levels)}."


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _data_dirs(env: Mapping[str, str], workspace: Path, jobs_dir: Path, problems: list[str],
               warnings: list[str]) -> tuple[Path, ...]:
    """The read-only data folders: existing, absolute, and clear of the jobs folder (a job must
    never be able to read other jobs' prompts, reports or returned files)."""
    name, raw = _setting(env, ENV_DATA_DIRS, problems, warnings, sensitive=True)
    if raw is None:
        return ()
    out: list[Path] = []
    for entry in (e.strip() for e in raw.split(os.pathsep)):
        if not entry:
            continue
        path = Path(entry).expanduser()
        if not path.is_absolute():
            problems.append(f"{name}: folders must be absolute paths: {entry}")
            continue
        if not path.exists():
            problems.append(f"{name}: folder does not exist: {entry}")
            continue
        if not path.is_dir():
            problems.append(f"{name}: not a directory: {entry}")
            continue
        path = path.resolve()
        if _is_within(jobs_dir, path) or _is_within(path, jobs_dir):
            problems.append(
                f"{name}: {path} overlaps {ENV_JOBS_DIR} ({jobs_dir}). Keep job prompts, "
                "reports and returned files out of the data folders."
            )
            continue
        if workspace != Path(".") and _is_within(path, workspace):
            warnings.append(f"{name}: {path} is inside {ENV_WORKSPACE}, so jobs can already read it; ignored.")
            continue
        if path not in out:
            out.append(path)
    if len(out) > MAX_DATA_DIRS:
        problems.append(f"{name}: {len(out)} folders listed; at most {MAX_DATA_DIRS} are allowed.")
    return tuple(out)


def _defaults(env: Mapping[str, str], max_mode: str, folders: tuple[NamedFolder, ...], problems: list[str],
              warnings: list[str]) -> tuple[str, str]:
    """The default permission mode and working folder. Both are ordinary settings; the mode must fit under
    the ceiling and under the default folder's own highest mode, so a default can never be refused later."""
    mode_name, raw_mode = _setting(env, ENV_DEFAULT_PERMISSION_MODE, problems, warnings)
    folder_name, raw_folder = _setting(env, ENV_DEFAULT_FOLDER, problems, warnings)
    mode, folder = (raw_mode or READ_ONLY).strip(), (raw_folder or WORKSPACE_FOLDER).strip()
    folder_max = max_mode
    if folder != WORKSPACE_FOLDER:
        found = next((f for f in folders if f.name == folder), None)
        if found is None:
            known = ", ".join([WORKSPACE_FOLDER, *(f.name for f in folders)])
            problems.append(f"{folder_name} must name a working folder you listed ({known}), got {folder!r}.")
            folder = WORKSPACE_FOLDER
        else:
            folder_max = min(found.max_mode, max_mode, key=MODES.index)
    if mode not in MODES:
        problems.append(f"{mode_name} must be one of {', '.join(MODES)}.")
        mode = READ_ONLY
    elif MODES.index(mode) > MODES.index(max_mode):
        problems.append(
            f"{mode_name} is {mode}, which is above the permission cap ({max_mode}). "
            "Raise the cap or lower the default.")
    elif MODES.index(mode) > MODES.index(folder_max):
        problems.append(
            f"{mode_name} is {mode}, but folder {folder!r} allows at most {folder_max}. "
            "Lower the default or raise that folder's mode.")
    return mode, folder


def _folder_details(env: Mapping[str, str], folders: tuple[NamedFolder, ...], problems: list[str],
                    warnings: list[str]) -> dict[str, FolderDetail]:
    """Aliases and descriptions: ``name|alias,alias|description`` entries separated by ``;``. The name must
    be ``workspace`` or a working folder; aliases follow the folder name rule and are unique among every
    folder name and alias; a description is one line of at most 120 characters."""
    name, raw = _setting(env, ENV_FOLDER_DETAILS, problems, warnings)
    if raw is None:
        return {}
    names = {f.name.casefold(): f.name for f in folders}
    names[WORKSPACE_FOLDER] = WORKSPACE_FOLDER
    taken = set(names)
    out: dict[str, FolderDetail] = {}
    for entry in (e.strip() for e in raw.replace("\n", ";").split(";")):
        if not entry:
            continue
        parts = [p.strip() for p in entry.split("|")]
        if len(parts) != 3:
            problems.append(f"{name}: each entry must be name|aliases|description; got {entry!r}.")
            continue
        label, raw_aliases, description = parts
        folder = names.get(label.casefold())
        if folder is None:
            problems.append(f"{name}: {label!r} is not a working folder ({', '.join(names.values())}).")
            continue
        if folder in out:
            problems.append(f"{name}: folder {folder!r} is listed twice.")
            continue
        aliases = tuple(a.strip() for a in raw_aliases.split(",") if a.strip())
        bad = [a for a in aliases if not FOLDER_NAME_RE.fullmatch(a)]
        if bad:
            problems.append(f"{name}: alias {bad[0]!r} of {folder!r} must use letters, digits, - and _ (up to 40).")
            continue
        clash = next((a for a in aliases if a.casefold() in taken), None)
        if clash is not None:
            problems.append(f"{name}: alias {clash!r} of {folder!r} is already a folder name or another alias.")
            continue
        if len(aliases) > MAX_FOLDER_ALIASES:
            problems.append(f"{name}: folder {folder!r} has more than {MAX_FOLDER_ALIASES} aliases.")
            continue
        if len(description) > MAX_FOLDER_DESCRIPTION_CHARS or any(ord(ch) < 32 for ch in description):
            problems.append(f"{name}: the description of {folder!r} must be one line of at most "
                            f"{MAX_FOLDER_DESCRIPTION_CHARS} characters.")
            continue
        taken.update(a.casefold() for a in aliases)
        out[folder] = FolderDetail(aliases, description)
    return out


def folder_settings(env: Mapping[str, str], workspace: Path, jobs_dir: Path, max_mode: str,
                    problems: list[str], warnings: list[str]) -> dict[str, Any]:
    """The live folder settings (``LIVE_FOLDER_ENVS``) as Config fields, checked as at startup. A running
    server re-reads them from its profile before each job (settings.reload_folders); the permission cap
    (``max_mode``) stays the one it started with, so a live edit can never raise a job above it."""
    named = _folders(env, workspace, jobs_dir, problems, warnings)
    groups = _folder_groups(env, jobs_dir, problems, warnings)
    from . import folder_groups  # here, not at the top: folder_groups imports this module

    found, notes = folder_groups.expand(groups, named, jobs_dir)
    folders = named + found
    details = _folder_details(env, folders, problems, warnings)
    default_mode, default_folder = _defaults(env, max_mode, folders, problems, warnings)
    used_routing, raw_routing = _setting(env, ENV_FOLDER_ROUTING, problems, warnings)
    folder_routing = (raw_routing or FOLDER_ROUTINGS[0]).strip().lower()
    if folder_routing not in FOLDER_ROUTINGS:
        problems.append(f"{used_routing} must be one of {', '.join(FOLDER_ROUTINGS)}, got {raw_routing!r}.")
        folder_routing = FOLDER_ROUTINGS[0]
    return {
        "folders": folders, "folder_groups": groups, "folder_notes": notes,
        "folder_details": details, "default_folder": default_folder,
        "default_permission_mode": default_mode, "folder_routing": folder_routing,
        "show_folder_paths": _bool(env, ENV_SHOW_FOLDER_PATHS, False, problems, warnings),
        "conversation_linking": _bool(env, ENV_CONVERSATION_LINKING, False, problems, warnings),
    }


def _folder_groups(env: Mapping[str, str], jobs_dir: Path, problems: list[str],
                   warnings: list[str]) -> tuple[FolderGroup, ...]:
    """The folder groups: ``mode|filter|path`` entries. Each path must exist, be absolute and not be inside
    the jobs folder (a jobs folder inside a group is skipped when the group is expanded)."""
    name, raw = _setting(env, ENV_FOLDER_GROUPS, problems, warnings, sensitive=True)
    if raw is None:
        return ()
    out: list[FolderGroup] = []
    for entry in (e.strip() for e in raw.split(os.pathsep)):
        if not entry:
            continue
        parts = [p.strip() for p in entry.split("|", 2)]
        if len(parts) != 3:
            problems.append(f"{name}: each entry must be mode|filter|path; got {entry!r}.")
            continue
        mode, kind, location = parts
        if mode not in MODES:
            problems.append(f"{name}: group {location!r} has mode {mode!r}; use one of {', '.join(MODES)}.")
            continue
        if kind not in GROUP_FILTERS:
            problems.append(f"{name}: group {location!r} has filter {kind!r}; use one of {', '.join(GROUP_FILTERS)}.")
            continue
        path = Path(location).expanduser()
        if not path.is_absolute():
            problems.append(f"{name}: group {location!r} must be an absolute path.")
            continue
        if not path.is_dir():
            problems.append(f"{name}: group {location!r} does not exist or is not a directory.")
            continue
        path = path.resolve()
        if _is_within(path, jobs_dir):
            problems.append(f"{name}: group {location!r} is inside {ENV_JOBS_DIR} ({jobs_dir}).")
            continue
        if any(g.path == path for g in out):
            problems.append(f"{name}: group {location!r} is listed twice.")
            continue
        out.append(FolderGroup(path, mode, kind == "git"))
    if len(out) > MAX_FOLDER_GROUPS:
        problems.append(f"{name}: {len(out)} groups listed; at most {MAX_FOLDER_GROUPS} are allowed.")
    return tuple(out)


def _folders(env: Mapping[str, str], workspace: Path, jobs_dir: Path, problems: list[str],
             warnings: list[str]) -> tuple[NamedFolder, ...]:
    """The named working folders: ``name|mode|path`` entries. Each must exist, be an absolute path,
    have a unique name (``workspace`` is taken) and a known mode, and stay clear of the jobs folder."""
    name, raw = _setting(env, ENV_FOLDERS, problems, warnings, sensitive=True)
    if raw is None:
        return ()
    out: list[NamedFolder] = []
    for entry in (e.strip() for e in raw.split(os.pathsep)):
        if not entry:
            continue
        parts = [p.strip() for p in entry.split("|")]
        if len(parts) != 3:
            problems.append(f"{name}: each entry must be name|mode|path; got {entry!r}.")
            continue
        label, mode, location = parts
        if not FOLDER_NAME_RE.fullmatch(label):
            problems.append(f"{name}: folder name {label!r} must use letters, digits, - and _ (up to 40).")
            continue
        if label.lower() == WORKSPACE_FOLDER or any(f.name.lower() == label.lower() for f in out):
            problems.append(f"{name}: folder name {label!r} is already used ({WORKSPACE_FOLDER!r} is the workspace).")
            continue
        if mode not in MODES:
            problems.append(f"{name}: folder {label!r} has mode {mode!r}; use one of {', '.join(MODES)}.")
            continue
        path = Path(location).expanduser()
        if not path.is_absolute():
            problems.append(f"{name}: folder {label!r} must be an absolute path.")
            continue
        if not path.exists() or not path.is_dir():
            problems.append(f"{name}: folder {label!r} does not exist or is not a directory.")
            continue
        path = path.resolve()
        if _is_within(jobs_dir, path) or _is_within(path, jobs_dir):
            problems.append(
                f"{name}: folder {label!r} overlaps {ENV_JOBS_DIR} ({jobs_dir}). Keep job prompts, "
                "reports and returned files out of working folders."
            )
            continue
        out.append(NamedFolder(label, path, mode))
    if len(out) > MAX_FOLDERS:
        problems.append(f"{name}: {len(out)} folders listed; at most {MAX_FOLDERS} are allowed.")
    return tuple(out)


def _viewer_url(
    env: Mapping[str, str], problems: list[str], warnings: list[str]
) -> str | None:
    """The optional loopback viewer URL, validated to a bare http(s) base URL."""
    name, raw = _setting(env, ENV_VIEWER_URL, problems, warnings)
    if raw is None:
        return None
    try:
        parts = urlsplit(raw.strip())
        _ = parts.port  # validates the port (raises ValueError when it is not a number)
    except ValueError:
        problems.append(f"{name} must be a valid http(s) URL.")
        return None
    if parts.scheme not in ("http", "https"):
        problems.append(f"{name} must start with http:// or https://.")
        return None
    if not parts.hostname or parts.hostname.lower() not in ("localhost", "127.0.0.1", "::1"):
        problems.append(
            f"{name} must point at this machine (localhost, 127.0.0.1 or ::1); "
            "the viewer listens on loopback only."
        )
        return None
    if parts.username or parts.password:
        problems.append(f"{name} must not contain credentials.")
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        problems.append(f"{name} must be a bare base URL (no path, query or fragment).")
        return None
    return f"{parts.scheme}://{parts.netloc}"


def jobs_dir_override(env: Mapping[str, str] | None = None) -> Path | None:
    """The explicitly configured jobs directory, or None. Raises ConfigError on a name conflict.

    For tools (such as the viewer) that need the jobs directory but not a full Config.
    """
    env = os.environ if env is None else env
    problems: list[str] = []
    warnings: list[str] = []
    _, raw = _setting(env, ENV_JOBS_DIR, problems, warnings, kind="path", sensitive=True)
    if problems:
        raise ConfigError(problems, warnings)
    return Path(raw).expanduser() if raw else None


def _resolve_cli(env: Mapping[str, str], spec: ProviderSpec, problems: list[str],
                 warnings: list[str]) -> str:
    """The CLI path for a provider from its BIN setting or PATH ("" with a problem if unusable)."""
    setting = provider_setting(spec.id, "BIN")
    used, raw = _setting(env, setting, problems, warnings, kind="path", sensitive=True)
    cli = ""
    if raw is not None:
        expanded = Path(raw).expanduser()
        resolved = str(expanded.resolve()) if expanded.is_file() else shutil.which(raw)
        if resolved is None:
            problems.append(f"{used} does not point to an executable file: {raw}")
        else:
            cli = resolved
    else:
        found = next((hit for hit in map(shutil.which, spec.bin_names) if hit), None)
        if found is None:
            name = "Claude Code CLI" if spec.id == "claude" else f"{spec.display_name} CLI"
            problems.append(f"{name} not found on PATH. Install it and sign in, or set {setting}.")
        else:
            cli = found
    if cli and _is_windows() and launchers.is_shim(cli):
        if launchers.resolve_npm_shim(cli, allow_node=spec.node_entry) is None:
            reason = launchers.shim_problem(cli)
            problems.append(
                f"{used} resolves to a .cmd/.bat shim ({cli}) that TaskWeave cannot run without cmd.exe: "
                f"{reason}. cmd.exe truncates multi-line prompts and allows command injection, so it is never used. "
                + ("Reinstall Claude Code with npm (npm install -g @anthropic-ai/claude-code, without "
                   "--ignore-scripts), or install the native claude.exe (irm https://claude.ai/install.ps1 | iex "
                   f"in PowerShell) and point {setting} at it."
                   if spec.id == "claude"
                   else f"Point {setting} at the CLI's executable instead.")
            )
    return cli


def _is_windows() -> bool:
    """Where .cmd shims exist (a function, so tests can check the Windows rules on any system)."""
    return os.name == "nt"


def load_config(env: Mapping[str, str] | None = None) -> Config:
    """Build a validated Config from environment variables (default: os.environ)."""
    env = os.environ if env is None else env
    problems: list[str] = []
    warnings: list[str] = []

    # Workspace: required, no default.
    workspace = Path(".")
    ws_name, raw_ws = _setting(env, ENV_WORKSPACE, problems, warnings, kind="path", sensitive=True)
    if raw_ws is None:
        problems.append(
            f"{ENV_WORKSPACE} is required. Set it to the directory Claude should work in "
            "(it is fixed; prompts cannot change it)."
        )
    else:
        candidate = Path(raw_ws).expanduser()
        if not candidate.exists():
            problems.append(f"{ws_name} does not exist: {raw_ws}")
        elif not candidate.is_dir():
            problems.append(f"{ws_name} is not a directory: {raw_ws}")
        else:
            workspace = candidate.resolve()

    # Which providers run here, then each one's CLI. A CLI is required only when its provider
    # is enabled, so a server that runs only another provider does not need Claude installed.
    _, raw_providers = _setting(env, ENV_PROVIDERS, problems, warnings, kind="list", sensitive=True)
    provider_name, raw_provider = _setting(env, ENV_PROVIDER, problems, warnings, sensitive=True)
    if raw_providers:
        providers = tuple(dict.fromkeys(p.strip() for p in raw_providers.split(",") if p.strip()))
        provider = raw_provider or providers[0]
    else:
        provider = raw_provider or "claude"
        providers = (provider,)
    unknown_providers = [p for p in providers if not catalog.has(p)]
    if raw_providers and unknown_providers:
        problems.append(
            f"{ENV_PROVIDERS} names unknown providers: {', '.join(unknown_providers)}. "
            f"Known providers: {', '.join(catalog.ids())}."
        )
    if not catalog.has(provider):
        if not raw_providers:
            problems.append(
                f"{provider_name} must name a known provider ({', '.join(catalog.ids())}); got {provider!r}."
            )
    elif provider not in providers:
        problems.append(
            f"{provider_name} must be one of the providers in {ENV_PROVIDERS} ({', '.join(providers)}); "
            f"got {provider!r}."
        )
    providers = tuple(p for p in providers if catalog.has(p))
    for pid in providers:  # a provider that offers no mode could never run a job: say so at start-up
        adapter = catalog.create(pid)
        if not adapter.descriptor().capabilities.supported_permission_modes:
            problems.append(getattr(adapter, "not_offered_reason", None) or (
                f"{catalog.spec(pid).display_name} offers no permission mode in this release. "
                f"Remove {pid} from {ENV_PROVIDERS}."))
    clis = {pid: _resolve_cli(env, catalog.spec(pid), problems, warnings) for pid in providers}
    claude_bin = clis.get("claude", "")

    # Jobs dir.
    jobs_name, raw_jobs = _setting(env, ENV_JOBS_DIR, problems, warnings, kind="path", sensitive=True)
    if raw_jobs:
        jobs_dir = Path(raw_jobs).expanduser()
    else:
        try:
            jobs_dir, storage_notices = resolve_default_jobs_dir()
            warnings.extend(storage_notices)
        except ConfigError as exc:
            problems.extend(exc.problems)
            jobs_dir = _jobs_path_for(APP_NAME)
    if jobs_dir.exists() and not jobs_dir.is_dir():
        problems.append(f"{jobs_name} exists but is not a directory: {jobs_dir}")
    jobs_dir = jobs_dir.resolve()
    if workspace != Path(".") and _is_within(jobs_dir, workspace):
        problems.append(
            f"{jobs_name} must not be inside {ws_name}: {jobs_dir} is within {workspace}. "
            "Keep job prompts, reports, and artifacts outside the workspace."
        )

    data_dirs = _data_dirs(env, workspace, jobs_dir, problems, warnings)

    max_concurrent = _int(env, ENV_MAX_CONCURRENT, 1, 1, problems, warnings)
    timeout = _int(env, ENV_TIMEOUT, 1800, 1, problems, warnings)
    # Permission settings are constraints: every explicitly supplied setting
    # must be valid, and all valid constraints must agree.
    permission_constraints: list[tuple[str, str]] = []
    permission_modes = (
        (ENV_MAX_PERMISSION_MODE, False),
        (ENV_MODEL_CLI_MAX_PERMISSION_MODE, False),
        (LEGACY_ENV_MAX_PERMISSION_MODE, False),
        (ENV_MODEL_CLI_ALLOW_EDITS, True),
        (ENV_ALLOW_EDITS, True),
    )

    for name, is_boolean_alias in permission_modes:
        if name not in env:
            continue

        if name != ENV_MAX_PERMISSION_MODE:
            warnings.append(f"{name} is deprecated; use {ENV_MAX_PERMISSION_MODE} instead.")

        # Presence is checked separately from _get(): an explicitly empty
        # permission setting is invalid, not equivalent to an absent setting.
        raw_value = env[name]
        if not isinstance(raw_value, str):
            problems.append(f"{name} must be a string.")
            continue
        value = raw_value.strip()

        if not value:
            problems.append(f"{name} must not be empty or whitespace-only.")
            continue

        if is_boolean_alias:
            normalized = value.lower()
            if normalized in _TRUE:
                effective_mode = READ_WRITE
                # The old flag made every job able to edit. It now only raises the cap, so a client
                # that names no mode gets read_only jobs; say so instead of changing meaning silently.
                default_names = (ENV_DEFAULT_PERMISSION_MODE, *legacy_names(ENV_DEFAULT_PERMISSION_MODE))
                if not any(_get(env, default_name) for default_name in default_names):
                    warnings.append(
                        f"{name}=true only raises the highest mode a job may ask for to {READ_WRITE}. "
                        f"A job that names no mode still runs as {READ_ONLY}; set "
                        f"{ENV_DEFAULT_PERMISSION_MODE}={READ_WRITE} if such jobs should be able to edit files."
                    )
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
    allow_web = _bool(env, ENV_ALLOW_WEB, False, problems, warnings, sensitive=True)
    desktop_notify = _bool(env, ENV_DESKTOP_NOTIFY, False, problems, warnings)
    stream_output = _bool(env, ENV_STREAM_OUTPUT, False, problems, warnings)
    debug_request_meta = _bool(env, ENV_DEBUG_REQUEST_META, False, problems, warnings)
    open_upload_page = _bool(env, ENV_OPEN_UPLOAD_PAGE, True, problems, warnings)
    upload_wait = _int(env, ENV_UPLOAD_WAIT_SECONDS, 1800, 60, problems, warnings)
    used_names, raw_names = _setting(env, ENV_TOOL_NAMES, problems, warnings)
    names_choice = (raw_names or tool_names.DEFAULT).lower()
    if names_choice not in tool_names.CHOICES:
        problems.append(f"{used_names} must be one of {', '.join(tool_names.CHOICES)}, got {raw_names!r}.")
        names_choice = tool_names.DEFAULT
    used_source, raw_source = _setting(env, ENV_FOLDER_SETTINGS, problems, warnings)
    if raw_source is not None and raw_source.strip().lower() not in FOLDER_SETTINGS_SOURCES:
        problems.append(f"{used_source} must be one of {', '.join(FOLDER_SETTINGS_SOURCES)}, got {raw_source!r}.")
    _, raw_pass = _setting(env, ENV_PASS_ENV, problems, warnings, kind="list", sensitive=True)
    pass_env = tuple(n.strip() for n in (raw_pass or "").split(",") if n.strip())
    max_queue = _int(env, ENV_MAX_QUEUE, 20, 0, problems, warnings)
    max_jobs = _int(env, ENV_MAX_JOBS, 200, 1, problems, warnings)
    retention_days = _int(env, ENV_RETENTION_DAYS, 14, 0, problems, warnings)
    daily_budget = _dollars(env, ENV_DAILY_BUDGET_USD, problems, warnings)
    monthly_budget = _dollars(env, ENV_MONTHLY_BUDGET_USD, problems, warnings)
    viewer_url = _viewer_url(env, problems, warnings)
    max_prompt = _int(env, ENV_MAX_PROMPT_CHARS, 12000, 1, problems, warnings)
    max_result = _int(env, ENV_MAX_RESULT_CHARS, 30000, 100, problems, warnings)
    max_stdout = _int(env, ENV_MAX_STDOUT_BYTES, 10_000_000, 1, problems, warnings)
    max_stderr = _int(env, ENV_MAX_STDERR_BYTES, 1_000_000, 1, problems, warnings)
    max_artifacts = _int(env, ENV_MAX_ARTIFACTS, 50, 0, problems, warnings)
    max_artifact_bytes = _int(env, ENV_MAX_ARTIFACT_BYTES, 25_000_000, 1, problems, warnings)
    max_total_artifact_bytes = _int(
        env, ENV_MAX_TOTAL_ARTIFACT_BYTES, 50_000_000, 1, problems, warnings
    )
    max_inline_artifact_bytes = _int(
        env, ENV_MAX_INLINE_ARTIFACT_BYTES, 1_000_000, 1, problems, warnings
    )
    max_inline_artifact_response_bytes = _int(
        env, ENV_MAX_INLINE_ARTIFACT_RESPONSE_BYTES, 2_000_000, 1, problems, warnings
    )
    max_attachments = _int(env, ENV_MAX_ATTACHMENTS, 10, 0, problems, warnings)
    max_attachment_bytes = _int(
        env, ENV_MAX_ATTACHMENT_BYTES, 10 * 1024 * 1024, 1, problems, warnings
    )
    max_total_attachment_bytes = _int(
        env, ENV_MAX_TOTAL_ATTACHMENT_BYTES, 25 * 1024 * 1024, 1, problems, warnings
    )
    max_attachment_filename_chars = _int(
        env, ENV_MAX_ATTACHMENT_FILENAME_CHARS, 120, 1, problems, warnings
    )
    _, auth_token = _setting(env, ENV_AUTH_TOKEN, problems, warnings, sensitive=True)
    policy = parse_policy(env, problems, warnings)
    provider_settings = {}
    for pid in providers:
        if pid == "claude":
            continue
        _, raw_pass_p = _setting(env, provider_setting(pid, "PASS_ENV"), problems, warnings,
                                 kind="list", sensitive=True)
        provider_settings[pid] = ProviderSettings(
            bin=clis[pid],
            pass_env=tuple(n.strip() for n in (raw_pass_p or "").split(",") if n.strip()),
            allow_uncapped=_bool(env, provider_setting(pid, "ALLOW_UNCAPPED"), False, problems, warnings,
                                 sensitive=True),
            **parse_policy(env, problems, warnings, pid),
        )

    live = folder_settings(env, workspace, jobs_dir, max_mode, problems, warnings)

    if problems:
        raise ConfigError(problems, warnings)

    return Config(
        workspace=workspace,
        claude_bin=claude_bin,
        jobs_dir=jobs_dir,
        data_dirs=data_dirs,
        max_concurrent=max_concurrent,
        job_timeout_seconds=timeout,
        max_permission_mode=max_mode,
        **live,
        allow_web=allow_web,
        desktop_notify=desktop_notify,
        stream_output=stream_output,
        debug_request_meta=debug_request_meta,
        open_upload_page=open_upload_page,
        upload_wait_seconds=upload_wait,
        tool_names=names_choice,
        pass_env=pass_env,
        auth_token=auth_token,
        max_queue=max_queue,
        max_jobs=max_jobs,
        retention_days=retention_days,
        daily_budget_usd=daily_budget,
        monthly_budget_usd=monthly_budget,
        viewer_url=viewer_url,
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
        **policy,
        warnings=tuple(warnings),
        providers=providers,
        provider_settings=provider_settings,
    )
