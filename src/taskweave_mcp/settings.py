"""Settings file with named profiles, read by the server and edited by the control center.

The file is TOML with one table per profile::

    [profiles.nifty]
    root = 'G:\\TaskWeave'
    workspace = 'G:\\Nifty'
    jobs_dir = "jobs-nifty"          # relative paths are resolved against root
    models = ["claude-sonnet-5-5", "claude-opus-5-5"]
    default_effort = "high"

A profile is translated into the ``TASKWEAVE_*`` settings the server already understands,
so it is validated by exactly the same rules (``config.load_config``). Real environment
variables override profile values. The auth token is never stored here.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from platformdirs import user_config_dir

from . import config as cfg
from . import fsutil, tool_names
from .permissions import MODES
from .providers import catalog

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - exercised on Python 3.10 in CI
    import tomli as tomllib

log = logging.getLogger("taskweave_mcp.settings")

SETTINGS_FILENAME = "taskweave.toml"
PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
HEADER = (
    "# TaskWeave settings. Edited by the control center (taskweave-control); hand edits are fine.\n"
    "# Start the server with: taskweave --profile <name>\n"
    "# Environment variables, when set, override the values here.\n"
)


class SettingsError(Exception):
    """The settings file or a profile in it cannot be used."""


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str  # path | paths | folders | folder_groups | folder_details | text | int | number | bool | choice | ...
    env: str | None
    restart: bool  # True: the server must be restarted for a change to apply
    help: str
    options: tuple[str, ...] = ()
    provider: str | None = None  # set for a provider's own settings (shown in its own group)

    def as_dict(self) -> dict[str, Any]:
        return {"key": self.key, "label": self.label, "kind": self.kind, "restart": self.restart,
                "help": self.help, "options": list(self.options), "env": self.env,
                "provider": self.provider}


FIELDS: tuple[Field, ...] = (
    Field("root", "Root folder", "path", None, True,
          "Base folder. A relative workspace, jobs folder or data folder is resolved against it."),
    Field("workspace", "Workspace", "path", cfg.ENV_WORKSPACE, True,
          "The folder the coding agent works in. Prompts cannot change it."),
    Field("jobs_dir", "Jobs folder", "path", cfg.ENV_JOBS_DIR, True,
          "Where job folders, reports and returned files are saved. Must not be inside the workspace. "
          "Empty: the per-user default."),
    Field("viewer_url", "Viewer URL", "text", cfg.ENV_VIEWER_URL, True,
          "Loopback address of the session viewer or control center (for example "
          "http://127.0.0.1:8765). Job responses then include a watch_url link. Empty: no link."),
    Field("data_dirs", "Read-only data folders", "paths", cfg.ENV_DATA_DIRS, True,
          "Folders that read-only jobs may also read, one per line. Never added to read_write or "
          "full_repository jobs. Must not overlap the jobs folder."),
    Field("folders", "Working folders", "folders", cfg.ENV_FOLDERS, False,
          "Folders a job can be run in, chosen by name, each with the highest permission mode it allows. "
          "The workspace above is always available as \"workspace\". A job's mode is also limited by "
          "the permission cap. Must not overlap the jobs folder."),
    Field("folder_groups", "Folder groups", "folder_groups", cfg.ENV_FOLDER_GROUPS, False,
          "Parent folders, such as the folder that holds all your repositories. Each subfolder becomes a working "
          "folder named after it, with the group's highest mode, and a new subfolder is usable at once. Hidden "
          "folders and links are skipped; \"Only git repositories\" skips subfolders without .git. A folder "
          "listed by name above wins over a subfolder with the same name."),
    Field("folder_details", "Folder aliases and descriptions", "folder_details", cfg.ENV_FOLDER_DETAILS, False,
          "Optional, one line per folder: its name, other names a #tag may use (comma-separated), and a short "
          "description clients see, for example: nifty | nse, market | NSE market data scripts."),
    Field("show_folder_paths", "Show folder paths to clients", "bool", cfg.ENV_SHOW_FOLDER_PATHS, False,
          "Off (default): clients see folder names only. On: job responses also list each working folder's "
          "path."),
    Field("conversation_linking", "Group each ChatGPT chat's threads", "bool", cfg.ENV_CONVERSATION_LINKING,
          False,
          "Off (default). On: each task from ChatGPT records which chat it came from, and the Jobs list shows a "
          "chat's threads together under one heading. A task sent without a thread ID still starts a thread of "
          "its own, so nothing carries over between a chat's separate tasks, and a thread ID from another chat "
          "is refused. Only a salted hash of ChatGPT's chat key is kept."),
    Field("claude_bin", "Claude CLI", "path", cfg.ENV_CLAUDE_BIN, True,
          "Path to the claude executable. Empty: found on PATH."),
    Field("max_permission_mode", "Permission cap", "choice", cfg.ENV_MAX_PERMISSION_MODE, True,
          "The highest permission mode a job may ask for.", MODES),
    Field("default_permission_mode", "Default permission mode", "choice", cfg.ENV_DEFAULT_PERMISSION_MODE, False,
          "What a job gets when the client (ChatGPT, Claude Desktop) does not ask for a mode. Read only is "
          "the safe choice; it can never be above the permission cap or the default folder's own mode.", MODES),
    Field("default_folder", "Default working folder", "text", cfg.ENV_DEFAULT_FOLDER, False,
          "The name of a working folder above, or \"workspace\". A job runs there when the client does not "
          "name a folder. Empty: the workspace."),
    Field("folder_routing", "Folder from the prompt", "choice", cfg.ENV_FOLDER_ROUTING, False,
          "Prompt (default): a job also runs in the folder its prompt names with a #name tag (for example "
          "#alpha) or by that folder's full path, so a client that sends only a prompt still reaches the "
          "right folder. Explicit: only the client's folder choice, the thread and the default folder count. "
          "Either way only the working folders above can be used.", cfg.FOLDER_ROUTINGS),
    Field("allow_web", "Allow web access", "bool", cfg.ENV_ALLOW_WEB, True,
          "Let the coding agent use web search and fetch."),
    Field("desktop_notify", "Desktop notification", "bool", cfg.ENV_DESKTOP_NOTIFY, True,
          "Show a desktop notification when a job finishes. Only the job ID and status are sent."),
    Field("stream_output", "Follow running jobs", "bool", cfg.ENV_STREAM_OUTPUT, True,
          "Claude jobs write their events as they happen, so the control center can show a live tail. "
          "Larger output files; the report is unchanged. Off keeps one result document at the end."),
    Field("debug_request_meta", "Record request metadata (diagnostic)", "bool", cfg.ENV_DEBUG_REQUEST_META, True,
          "For a short test only. Each start_task call adds a line to request-meta-probe.jsonl in the jobs "
          "folder: the client's name and, for each key it sent in the call's _meta, a short salted hash of "
          "the value, never the value. Shows whether the client sends a key that tells conversations apart. "
          "Turn it off after the test."),
    Field("tool_names", "Tool names", "choice", cfg.ENV_TOOL_NAMES, True,
          "Which names the MCP tools have. Both (default): start_task, check_task and the rest, plus the "
          "older start_research_job names so existing setups keep working. Task or Research: one set only. "
          "Clients may need to reconnect to see a change.", tool_names.CHOICES),
    Field("max_concurrent", "Jobs at a time", "int", cfg.ENV_MAX_CONCURRENT, True,
          "How many jobs run at once; the rest wait in the queue."),
    Field("job_timeout_seconds", "Timeout (seconds)", "int", cfg.ENV_TIMEOUT, True,
          "A job still running after this long is stopped."),
    Field("retention_days", "Keep finished jobs (days)", "int", cfg.ENV_RETENTION_DAYS, True,
          "Finished job folders older than this are removed."),
    Field("daily_budget_usd", "Daily budget, all jobs (USD)", "number", cfg.ENV_DAILY_BUDGET_USD, True,
          "New jobs are refused once jobs finished today have cost this much. Empty: no daily budget."),
    Field("monthly_budget_usd", "Monthly budget, all jobs (USD)", "number", cfg.ENV_MONTHLY_BUDGET_USD, True,
          "New jobs are refused once jobs finished this month have cost this much. Empty: no monthly budget."),
    Field("models", "Allowed models", "list", cfg.ENV_MODELS, False,
          "Models a client may choose per job. Empty: any model."),
    Field("default_model", "Default model", "text", cfg.ENV_DEFAULT_MODEL, False,
          "Used when the client does not choose. Empty: the Claude CLI's default."),
    Field("efforts", "Allowed effort levels", "choices", cfg.ENV_EFFORTS, False,
          "Effort levels a client may choose per job. None ticked: any level.", cfg.EFFORTS),
    Field("default_effort", "Default effort", "choice", cfg.ENV_DEFAULT_EFFORT, False,
          "Used when the client does not choose. Empty: the Claude CLI's default.", cfg.EFFORTS),
    Field("max_cost_usd", "Cost cap per job (USD)", "number", cfg.ENV_MAX_COST_USD, False,
          "Claude stops a job that would spend more than this. Empty: no cap."),
    Field("fallback_model", "Fallback model", "text", cfg.ENV_FALLBACK_MODEL, False,
          "Used if the chosen model is overloaded or unavailable."),
)
# Settings above that belong to Claude; every other provider gets its own set (provider_fields).
CLAUDE_FIELD_KEYS = ("claude_bin", "models", "default_model", "efforts", "default_effort",
                     "max_cost_usd", "fallback_model")


def provider_fields(provider_id: str) -> tuple[Field, ...]:
    """The settings of one provider other than Claude: its CLI path and model policy."""
    spec = catalog.spec(provider_id)
    name = spec.display_name
    cli = catalog.cli_name(provider_id)
    env = lambda suffix: cfg.provider_setting(provider_id, suffix)  # noqa: E731
    out = [
        Field(f"{provider_id}_bin", cli, "path", env("BIN"), True,
              f"Path to the {cli}. Empty: found on PATH.", provider=provider_id),
        Field(f"{provider_id}_models", "Allowed models", "list", env("MODELS"), False,
              "Models a client may choose per job. Empty: any model.", provider=provider_id),
        Field(f"{provider_id}_default_model", "Default model", "text", env("DEFAULT_MODEL"), False,
              f"Used when the client does not choose. Empty: the {cli}'s default.", provider=provider_id),
    ]
    if spec.effort_levels:
        out += [
            Field(f"{provider_id}_efforts", "Allowed effort levels", "choices", env("EFFORTS"), False,
                  "Effort levels a client may choose per job. None ticked: any level.", spec.effort_levels,
                  provider=provider_id),
            Field(f"{provider_id}_default_effort", "Default effort", "choice", env("DEFAULT_EFFORT"), False,
                  f"Used when the client does not choose. Empty: the {cli}'s default.", spec.effort_levels,
                  provider=provider_id),
        ]
    if spec.enforces_cost_cap:
        out.append(Field(f"{provider_id}_max_cost_usd", "Cost cap per job (USD)", "number", env("MAX_COST_USD"),
                         False, f"{name} stops a job that would spend more than this. Empty: no cap.",
                         provider=provider_id))
    if spec.fallback_model:
        out.append(Field(f"{provider_id}_fallback_model", "Fallback model", "text", env("FALLBACK_MODEL"), False,
                         "Used if the chosen model is overloaded or unavailable.", provider=provider_id))
    return tuple(out)


def fields() -> tuple[Field, ...]:
    """Every profile setting: the common ones and Claude's, which providers run, then each other
    provider's own settings. Built from the provider catalog as it is now."""
    ids = catalog.ids()
    choice = (
        Field("providers", "Providers", "choices", cfg.ENV_PROVIDERS, True,
              "Coding CLIs this server runs. None ticked: Claude Code only.", ids),
        Field("provider", "Default provider", "choice", cfg.ENV_PROVIDER, True,
              "Used when a client does not name a provider. Empty: the first ticked one.", ids),
    )
    return FIELDS + choice + tuple(f for pid in ids if pid != "claude" for f in provider_fields(pid))


def field_by_key() -> dict[str, Field]:
    return {f.key: f for f in fields()}


FIELD_BY_KEY = {f.key: f for f in FIELDS}  # the common and Claude settings only; see field_by_key()
MODEL_SUGGESTIONS = (
    ("claude-opus-5-5", "Claude Opus 5.5"),
    ("claude-sonnet-5-5", "Claude Sonnet 5.5"),
    ("claude-haiku-5-5", "Claude Haiku 5.5"),
    ("claude-fable-5-1", "Claude Fable 5.1"),
)


# ---------------------------------------------------------------- locating and reading

def default_settings_path() -> Path:
    return Path(user_config_dir(cfg.APP_NAME, appauthor=False)) / SETTINGS_FILENAME


def settings_path(env: Mapping[str, str] | None = None, override: str | os.PathLike | None = None) -> Path:
    """--config, else TASKWEAVE_CONFIG, else the per-user default."""
    env = os.environ if env is None else env
    if override:
        return Path(override).expanduser()
    raw = (env.get(cfg.ENV_CONFIG) or "").strip()
    return Path(raw).expanduser() if raw else default_settings_path()


def _check_value(spec: Field, value: Any) -> tuple[Any, str | None]:
    """(normalized value or None for unset, problem or None)."""
    if value is None or value == "" or value == []:
        return None, None
    if spec.kind in ("path", "text"):
        if not isinstance(value, str):
            return None, "must be text"
        value = value.strip()
        if any(ord(ch) < 32 for ch in value):
            return None, "must not contain control characters"
        return (value or None), None
    if spec.kind == "choice":
        if not isinstance(value, str) or value.strip().lower() not in spec.options:
            return None, f"must be one of {', '.join(spec.options)}"
        return value.strip().lower(), None
    if spec.kind == "bool":
        if not isinstance(value, bool):
            return None, "must be true or false"
        return value, None
    if spec.kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return None, "must be a whole number"
        return value, None
    if spec.kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None, "must be a number"
        return float(value), None
    if spec.kind == "paths":
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return None, "must be a list of folders"
        items = [v.strip() for v in value if v.strip()]
        if any(ord(ch) < 32 for v in items for ch in v):
            return None, "must not contain control characters"
        if any(os.pathsep in v for v in items):
            return None, f"must not contain {os.pathsep!r} in a folder name"
        return (list(dict.fromkeys(items)) or None), None
    if spec.kind == "folders":
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return None, "must be a list of name|mode|path entries"
        items = [v.strip() for v in value if v.strip()]
        for item in items:
            parts = [p.strip() for p in item.split("|")]
            if len(parts) != 3 or not all(parts):
                return None, "needs a name, a mode and a path for every folder"
            if any(ord(ch) < 32 for ch in item) or os.pathsep in parts[2]:
                return None, f"must not contain control characters or {os.pathsep!r} in a folder path"
            if parts[1] not in MODES:
                return None, f"mode must be one of {', '.join(MODES)}"
        return (list(dict.fromkeys(items)) or None), None
    if spec.kind == "folder_groups":
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return None, "must be a list of mode|filter|path entries"
        items = [v.strip() for v in value if v.strip()]
        for item in items:
            parts = [p.strip() for p in item.split("|", 2)]
            if len(parts) != 3 or not all(parts):
                return None, "needs a mode, a filter and a path for every group"
            if any(ord(ch) < 32 for ch in item) or os.pathsep in parts[2]:
                return None, f"must not contain control characters or {os.pathsep!r} in a folder path"
            if parts[0] not in MODES:
                return None, f"mode must be one of {', '.join(MODES)}"
            if parts[1] not in cfg.GROUP_FILTERS:
                return None, f"filter must be one of {', '.join(cfg.GROUP_FILTERS)}"
        return (list(dict.fromkeys(items)) or None), None
    if spec.kind == "folder_details":
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return None, "must be a list of name|aliases|description entries"
        items = [v.strip() for v in value if v.strip()]
        for item in items:
            parts = [p.strip() for p in item.split("|")]
            if len(parts) != 3 or not parts[0]:
                return None, "needs a folder name, then aliases, then a description, separated by |"
            if any(ord(ch) < 32 for ch in item) or ";" in item:
                return None, "must not contain control characters or ';'"
        return (list(dict.fromkeys(items)) or None), None
    if spec.kind in ("list", "choices"):
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return None, "must be a list of text values"
        items = [v.strip() for v in value if v.strip()]
        if spec.kind == "choices":
            items = [v.lower() for v in items]
            bad = [v for v in items if v not in spec.options]
            if bad:
                return None, f"may only contain {', '.join(spec.options)}"
        elif not all(cfg.valid_model_name(v) for v in items):
            return None, "contains a name with commas, spaces at the ends or control characters"
        return (list(dict.fromkeys(items)) or None), None
    return None, "has an unknown type"  # pragma: no cover


def normalize_profile(raw: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """(values with unset fields dropped, {field: problem})."""
    values: dict[str, Any] = {}
    errors: dict[str, str] = {}
    known = field_by_key()
    for key, value in raw.items():
        spec = known.get(key)
        if spec is None:
            errors[key] = f"{key} is not a known setting"
            continue
        clean, problem = _check_value(spec, value)
        if problem:
            errors[key] = f"{spec.label} {problem}."
        elif clean is not None:
            values[key] = clean
    return values, errors


def read_profiles(path: Path) -> dict[str, dict[str, Any]]:
    """All profiles in the file ({} when it does not exist). Raises SettingsError."""
    path = Path(path)
    if not path.exists():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise SettingsError(f"Cannot read the settings file {path} ({exc.strerror or type(exc).__name__}).") from None
    except tomllib.TOMLDecodeError as exc:
        raise SettingsError(f"The settings file {path} is not valid TOML: {exc}") from None
    profiles = data.get("profiles", {})
    if not isinstance(profiles, dict) or set(data) - {"profiles"}:
        raise SettingsError(f"The settings file {path} may only contain [profiles.<name>] tables.")
    out: dict[str, dict[str, Any]] = {}
    for name, raw in profiles.items():
        if not PROFILE_NAME_RE.fullmatch(name) or not isinstance(raw, dict):
            raise SettingsError(f"The settings file {path} has an invalid profile: {name!r}.")
        values, errors = normalize_profile(raw)
        if errors:
            raise SettingsError(
                f"Profile {name!r} in {path} has problems: " + " ".join(errors.values())
            )
        out[name] = values
    return out


# ---------------------------------------------------------------- profile -> server settings

def _resolve(value: str, root: str | None) -> str:
    path = Path(value).expanduser()
    if root and not path.is_absolute():
        path = Path(root).expanduser() / path
    return str(path)


def _resolve_folder_entry(entry: str, root: str | None) -> str:
    """A ``name|mode|path`` entry with its path resolved against the root, like other folders."""
    name, mode, path = (p.strip() for p in entry.split("|"))
    return f"{name}|{mode}|{_resolve(path, root)}"


def _resolve_group_entry(entry: str, root: str | None) -> str:
    """A ``mode|filter|path`` entry with its path resolved against the root."""
    mode, kind, path = (p.strip() for p in entry.split("|", 2))
    return f"{mode}|{kind}|{_resolve(path, root)}"


def profile_env(values: Mapping[str, Any]) -> dict[str, str]:
    """The TASKWEAVE_* settings a profile stands for."""
    env: dict[str, str] = {}
    root = values.get("root")
    for spec in fields():
        value = values.get(spec.key)
        if spec.env is None or value is None:
            continue
        if spec.key in ("workspace", "jobs_dir"):
            env[spec.env] = _resolve(value, root)
        elif spec.kind == "paths":
            env[spec.env] = os.pathsep.join(_resolve(v, root) for v in value)
        elif spec.kind == "folders":
            env[spec.env] = os.pathsep.join(_resolve_folder_entry(v, root) for v in value)
        elif spec.kind == "folder_details":
            env[spec.env] = ";".join(value)
        elif spec.kind == "folder_groups":
            env[spec.env] = os.pathsep.join(_resolve_group_entry(v, root) for v in value)
        elif spec.kind == "bool":
            env[spec.env] = "true" if value else "false"
        elif spec.kind in ("list", "choices"):
            env[spec.env] = ",".join(value)
        elif spec.kind == "number":
            env[spec.env] = repr(float(value))
        else:
            env[spec.env] = str(value)
    return env


def environment_for(path: Path, profile: str, base_env: Mapping[str, str]) -> dict[str, str]:
    """Profile settings with the real environment on top. Raises SettingsError.

    With ``TASKWEAVE_FOLDER_SETTINGS=profile`` in the environment, the profile decides the live folder
    settings (``config.LIVE_FOLDER_ENVS``) instead: the environment's copies of them are dropped, so a value
    the profile leaves unset is unset here too.
    """
    profiles = read_profiles(path)
    if profile not in profiles:
        known = ", ".join(sorted(profiles)) or "none"
        raise SettingsError(f"Profile {profile!r} was not found in {path} (profiles: {known}).")
    own = profile_env(profiles[profile])
    merged = {**own, **dict(base_env)}
    if (base_env.get(cfg.ENV_FOLDER_SETTINGS) or "").strip().lower() == "profile":
        for name in cfg.LIVE_FOLDER_ENVS:
            merged.pop(name, None)
            if name in own:
                merged[name] = own[name]
    return merged


def validate_profile(values: Mapping[str, Any]) -> dict[str, str]:
    """Problems the server would report for this profile, keyed by field ({} when it is usable)."""
    try:
        cfg.load_config(profile_env(values))
    except cfg.ConfigError as exc:
        errors: dict[str, str] = {}
        for problem in exc.problems:
            # A message can name several settings; it is about the one it starts with.
            named = [f for f in fields() if f.env and f.env in problem]
            spec = min(named, key=lambda f: problem.index(f.env)) if named else None
            key = spec.key if spec else "_general"
            message = problem.replace(spec.env, spec.label) if spec else problem
            errors[key] = (errors[key] + " " + message) if key in errors else message
        return errors
    return {}


def jobs_dir_for(values: Mapping[str, Any]) -> Path | None:
    raw = values.get("jobs_dir")
    return Path(_resolve(raw, values.get("root"))) if raw else None


def reload_policy(config: cfg.Config, env: Mapping[str, str] | None = None,
                  provider_id: str = "claude") -> dict[str, Any] | None:
    """A provider's current model policy from the server's profile, or None to keep the startup
    values.

    Lets a change to models, effort or the cost cap apply to the next job without a restart.
    A broken or missing file never stops jobs: the last good values stay in force.
    """
    if config.settings_path is None or not config.profile:
        return None
    env = os.environ if env is None else env
    try:
        merged = environment_for(config.settings_path, config.profile, env)
    except SettingsError as exc:
        log.warning("keeping the startup model settings: %s", exc)
        return None
    problems: list[str] = []
    policy = cfg.parse_policy(merged, problems, [], provider_id)
    if problems:
        log.warning("keeping the startup model settings: %s", " ".join(problems))
        return None
    return policy


def reload_folders(config: cfg.Config, env: Mapping[str, str] | None = None
                   ) -> tuple[dict[str, Any] | None, str | None]:
    """The live folder settings (``config.LIVE_FOLDER_ENVS``) from the server's profile as it is now.

    Returns ``(values, problem)``: Config fields to apply, or None with the reason when the file is missing
    or a value is wrong; ``(None, None)`` when the server has no profile. A broken edit never stops jobs:
    the caller keeps the last good values. Checked as at startup, against the workspace, jobs folder and
    permission cap the server started with. A setting in the real environment pins its value, because the
    environment sits on top of the profile.
    """
    if config.settings_path is None or not config.profile:
        return None, None
    env = os.environ if env is None else env
    try:
        merged = environment_for(config.settings_path, config.profile, env)
    except SettingsError as exc:
        return None, str(exc)
    problems: list[str] = []
    values = cfg.folder_settings(merged, config.workspace, config.jobs_dir, config.max_permission_mode,
                                 problems, [])
    if problems:
        return None, " ".join(problems)
    return values, None


def launch_command(profile: str, path: Path) -> str:
    command = f"taskweave --profile {profile} --transport stdio"
    if Path(path) != default_settings_path():
        command += f' --config "{path}"'
    return command


# ---------------------------------------------------------------- writing

def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    return json.dumps(str(value), ensure_ascii=False)  # a JSON string is a valid TOML basic string


def dump(profiles: Mapping[str, Mapping[str, Any]]) -> str:
    parts = [HEADER]
    for name in sorted(profiles):
        parts.append(f"\n[profiles.{name}]\n")
        for spec in fields():
            if spec.key in profiles[name]:
                parts.append(f"{spec.key} = {_toml_value(profiles[name][spec.key])}\n")
    return "".join(parts)


def write_profiles(path: Path, profiles: Mapping[str, Mapping[str, Any]]) -> None:
    """Atomically replace the file, keeping the previous version as <name>.bak."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = dump(profiles)
    tomllib.loads(text)  # never write a file the server could not read back
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    if path.exists():
        backup = path.with_name(path.name + ".bak")
        backup.write_bytes(path.read_bytes())
    fsutil.replace(tmp, path)
