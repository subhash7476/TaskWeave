"""Health checks for the control center: is a setup ready to run jobs?

Each check looks at one part (settings, each provider's CLI, workspace, data folders, jobs folder,
jobs) and reports
``ok``, ``warn`` or ``fail`` with a one-line summary, detail lines and, when something is wrong,
a hint on what to do. Checks run against the settings a server would start with (a profile, or
environment variables); nothing here starts a server, runs a job or changes a file, apart from
a probe file created and removed again in the jobs folder.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import budget, cancel_requests, runner, settings
from . import config as cfg
from .providers import catalog
from .providers.base import Provider
from .viewer import _meta, job_dirs, summarize

OK, WARN, FAIL = "ok", "warn", "fail"
_RANK = {OK: 0, WARN: 1, FAIL: 2}
LOW_DISK_BYTES = 1_000_000_000
RECENT = timedelta(hours=24)



NATIVE_CLAUDE_HINT = (
    "This is Claude Code installed with npm, and its claude.exe is missing. Reinstall it with "
    "npm install -g @anthropic-ai/claude-code (without --ignore-scripts), or install the native Claude Code "
    "in PowerShell with irm https://claude.ai/install.ps1 | iex (it puts claude.exe in "
    "%USERPROFILE%\\.local\\bin) and set the Claude CLI path in Settings to that claude.exe; you can then "
    "remove the npm copy with npm uninstall -g @anthropic-ai/claude-code."
)


def _cli_id(provider_id: str) -> str:
    return "cli" if provider_id == "claude" else f"cli_{provider_id}"


def _areas() -> dict[str, tuple[str, ...]]:
    """Settings each check owns, so a configuration problem is reported once, on the right card."""
    areas: dict[str, tuple[str, ...]] = {
        "cli": (cfg.ENV_CLAUDE_BIN, cfg.LEGACY_ENV_CLAUDE_BIN, "Claude Code CLI"),
    }
    for pid in catalog.ids():
        if pid != "claude":
            areas[_cli_id(pid)] = (cfg.provider_setting(pid, "BIN"), f"{catalog.display_name(pid)} CLI")
    areas["workspace"] = (cfg.ENV_WORKSPACE, *cfg.legacy_names(cfg.ENV_WORKSPACE))
    areas["data_dirs"] = (cfg.ENV_DATA_DIRS,)
    areas["folders"] = (cfg.ENV_FOLDERS, cfg.ENV_FOLDER_GROUPS, cfg.ENV_FOLDER_DETAILS)
    areas["jobs_dir"] = (cfg.ENV_JOBS_DIR, *cfg.legacy_names(cfg.ENV_JOBS_DIR))
    return areas


def _check(id: str, title: str, status: str, summary: str,
           details: list[str] | None = None, hint: str | None = None) -> dict[str, Any]:
    return {"id": id, "title": title, "status": status, "summary": summary,
            "details": details or [], "hint": hint}


def _raw(env: Mapping[str, str], canonical: str) -> str | None:
    for name in (canonical, *cfg.legacy_names(canonical)):
        value = env.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _area(problem: str) -> str:
    hits = [(problem.find(n), area) for area, names in _areas().items() for n in names if n in problem]
    return min(hits)[1] if hits else "settings"


def _wording(problem: str, kind: str) -> str:
    """Name profile settings by their Settings label instead of their environment variable."""
    if kind != "profile":
        return problem
    for spec in settings.fields():
        if spec.env:
            problem = problem.replace(spec.env, spec.label)
    return problem


def _find_cli(env: Mapping[str, str], provider_id: str = "claude") -> str | None:
    raw = _raw(env, cfg.provider_setting(provider_id, "BIN"))
    if raw is None:
        return next((hit for hit in map(shutil.which, catalog.spec(provider_id).bin_names) if hit), None)
    path = Path(raw).expanduser()
    return str(path.resolve()) if path.is_file() else shutil.which(raw)


def _enabled_providers(env: Mapping[str, str], config: cfg.Config | None) -> tuple[str, ...]:
    """The providers whose CLI to check: the server's, or (settings unusable) the ones named."""
    if config is not None:
        return config.providers
    raw = _raw(env, cfg.ENV_PROVIDERS) or _raw(env, cfg.ENV_PROVIDER) or "claude"
    named = tuple(dict.fromkeys(p.strip() for p in raw.split(",") if catalog.has(p.strip())))
    return named or ("claude",)


def _writable(folder: Path) -> str | None:
    """None when a file can be created in ``folder``, otherwise the reason it cannot."""
    try:
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".taskweave-health-"):
            pass
    except OSError as exc:
        return exc.strerror or type(exc).__name__
    return None


def _policy_lines(config: cfg.Config) -> list[str]:
    def listing(values: tuple[str, ...], empty: str) -> str:
        return ", ".join(values) if values else empty

    lines = [] if config.providers == ("claude",) else [
        "Providers: " + ", ".join(catalog.display_name(p) + (" (default)" if p == config.provider else "")
                                  for p in config.providers) + ".",
    ]
    lines += [
        f"Permission cap: {config.max_permission_mode}; web access: {'allowed' if config.allow_web else 'off'}.",
        f"Jobs at a time: {config.max_concurrent}; timeout: {config.job_timeout_seconds} s; "
        f"finished jobs kept {config.retention_days} days.",
        f"Models: {listing(config.models, 'any')}; default: {config.default_model or 'the CLI default'}.",
        f"Effort: {listing(config.efforts, 'any')}; default: {config.default_effort or 'the CLI default'}.",
    ]
    if config.max_cost_usd is not None:
        lines.append(f"Cost cap per job: ${config.max_cost_usd:g}.")
    return lines


def _settings_check(kind: str, problems: list[str], warnings: list[str],
                    config: cfg.Config | None) -> dict[str, Any]:
    title = "Profile settings" if kind == "profile" else "Environment settings"
    if problems:
        return _check("settings", title, FAIL, "These settings would stop the server from starting.", problems,
                      "Fix them in Settings." if kind == "profile"
                      else "Fix the TASKWEAVE_* variables in the window that starts the server.")
    if config is None:
        return _check("settings", title, FAIL, "The server would not start; see the failed checks below.")
    details = _policy_lines(config)
    spending = _budget_lines(config)
    if spending and spending[-1].startswith("Used up:"):
        return _check("settings", title, WARN, "A budget is used up: new jobs are refused until it resets.",
                      [*warnings, *details, *spending], "Wait for the reset, or raise the budget in Settings.")
    if warnings:
        return _check("settings", title, WARN, "Usable, with warnings.", [*warnings, *details, *spending])
    return _check("settings", title, OK, "The server would start with these settings.", [*details, *spending])


def _budget_lines(config: cfg.Config) -> list[str]:
    """Spending against the daily and monthly budgets (item 4.2), from the jobs folder's ledger."""
    if config.daily_budget_usd is None and config.monthly_budget_usd is None:
        return []
    state = budget.status(config.daily_budget_usd, config.monthly_budget_usd, config.jobs_dir)
    lines = []
    if config.daily_budget_usd is not None:
        lines.append(f"Spent today: ${state['spent_today_usd']:.2f} of ${config.daily_budget_usd:g}")
    if config.monthly_budget_usd is not None:
        lines.append(f"Spent this month: ${state['spent_this_month_usd']:.2f} of ${config.monthly_budget_usd:g}")
    if state["exhausted"]:
        lines.append("Used up: " + state["exhausted"])
    return lines


def _cli_check(env: Mapping[str, str], problems: list[str], provider: Provider | None = None) -> dict[str, Any]:
    provider = provider or catalog.create("claude")
    spec = provider.spec
    check_id, name, command = _cli_id(spec.id), spec.display_name, spec.bin_names[0]
    title = f"{name} CLI"
    field = settings.field_by_key().get("claude_bin" if spec.id == "claude" else f"{spec.id}_bin")
    setup_hint = f"Install {name} and sign in, or set the {field.label if field else title} path in Settings."
    path = _find_cli(env, spec.id)
    if spec.id == "claude" and problems and ".cmd/.bat shim" in problems[0]:
        setup_hint = NATIVE_CLAUDE_HINT
    if problems:
        return _check(check_id, title, FAIL, problems[0], problems[1:] + ([f"Found: {path}"] if path else []),
                      setup_hint)
    if path is None:
        return _check(check_id, title, FAIL, f"{name} CLI not found.", [], setup_hint)
    version = provider.cli_version(path, timeout=15.0)
    if version is None:
        return _check(check_id, title, FAIL, "The CLI did not answer --version.", [f"Path: {path}"],
                      "Run it once in a terminal to see what is wrong.")
    version = version.split(" (")[0]  # "2.1.0 (Claude Code)" -> "2.1.0"
    details = [f"Path: {path}"]
    missing = provider.cli_missing_flags(path, timeout=20.0)
    if missing:
        return _check(check_id, title, FAIL, f"{name} {version} is too old for TaskWeave.",
                      [*details, "Missing flags: " + ", ".join(missing)],
                      f"Update {name}; TaskWeave needs these flags to enforce permission modes.")
    auth = provider.cli_auth_status(path, timeout=15.0)
    if auth is None:
        return _check(check_id, title, WARN, f"{name} {version}; sign-in could not be checked.", details,
                      f"If jobs fail with an authentication error, run {command} once and sign in.")
    if not auth.logged_in:
        return _check(check_id, title, FAIL, f"{name} {version} is not signed in.", details,
                      f"Run {command} in a terminal and sign in, then check again.")
    method = f" ({auth.method})" if auth.method else ""
    return _check(check_id, title, OK, f"{name} {version}, signed in{method}.", details)


def _workspace_check(env: Mapping[str, str], problems: list[str], config: cfg.Config | None) -> dict[str, Any]:
    title = "Workspace"
    if problems:
        return _check("workspace", title, FAIL, problems[0], problems[1:],
                      "Create the folder or point the workspace setting at an existing one.")
    path = config.workspace if config else Path(_raw(env, cfg.ENV_WORKSPACE) or ".")
    try:
        count = sum(1 for _ in path.iterdir())
    except OSError as exc:
        return _check("workspace", title, FAIL, f"Cannot list {path} ({exc.strerror or type(exc).__name__}).")
    if count == 0:
        return _check("workspace", title, WARN, "The workspace is empty.", [f"Path: {path}"],
                      "Claude can only read files that are in the workspace. Copy the data it needs there.")
    return _check("workspace", title, OK, f"{count} item{'s' if count != 1 else ''} at the top level.",
                  [f"Path: {path}"])


def _data_dirs_check(env: Mapping[str, str], problems: list[str], config: cfg.Config | None) -> dict[str, Any]:
    title = "Data folders"
    if problems:
        return _check("data_dirs", title, FAIL, problems[0], problems[1:],
                      "Fix or remove the folder in the data folders setting.")
    if config is not None:
        folders = config.data_dirs
    else:  # the settings have other problems; show the folders as written
        raw = _raw(env, cfg.ENV_DATA_DIRS) or ""
        folders = tuple(Path(e.strip()).expanduser() for e in raw.split(os.pathsep) if e.strip())
    if not folders:
        return _check("data_dirs", title, OK, "None. Jobs can read only the workspace.")
    details = []
    for folder in folders:
        try:
            count = sum(1 for _ in folder.iterdir())
        except OSError as exc:
            return _check("data_dirs", title, FAIL,
                          f"Cannot list {folder} ({exc.strerror or type(exc).__name__}).",
                          hint="Check that this user can read the folder.")
        details.append(f"{folder} ({count} item{'s' if count != 1 else ''})")
    if config is not None:
        without = [catalog.display_name(p) for p in config.providers
                   if not catalog.create(p).descriptor().capabilities.read_only_data_dirs]
        if without:
            details.append(f"Not available to {', '.join(without)} jobs.")
    n = len(folders)
    return _check("data_dirs", title, OK,
                  f"{n} folder{'s' if n != 1 else ''}, readable by read_only jobs only.", details)


def _server_settings(jobs_dir: Path | None, settings_file: Path | None) -> tuple[str, list[str], str | None]:
    """What a running server says about the settings file it reads (its heartbeat), compared with the file
    the control center edits: ``(status, details, hint)``. A server whose folder edit was refused, or one
    that reads another copy of the file, is a warning (folder-routing-plan.md, section 5)."""
    beat = cancel_requests.read_heartbeat(jobs_dir) if jobs_dir is not None else None
    if not beat or not beat.get("settings_file"):
        return OK, [], None
    read = str(beat["settings_file"])
    details = [f"The running server reads {read} (profile {beat.get('profile')})."]
    if beat.get("folder_problem"):
        return (WARN, [*details, f"It kept its last good folder settings: {beat['folder_problem']}"],
                "Fix the folder settings; the server applies them to the next job.")
    if settings_file is None:
        return OK, details, None
    same = os.path.normcase(os.path.abspath(read)) == os.path.normcase(os.path.abspath(str(settings_file)))
    try:
        here = datetime.fromtimestamp(Path(settings_file).stat().st_mtime, timezone.utc)
    except OSError:
        here = None
    seen = _parse(beat.get("settings_modified"))
    if not same:
        return (WARN, [*details, f"This control center edits {settings_file}."],
                "Start the server with the settings file you edit here, or edit the file it reads.")
    if here is not None and (seen is None or abs((seen - here).total_seconds()) > 2):
        when = seen.isoformat(timespec="seconds") if seen else "unreadable"
        return (WARN, [*details, f"The server sees that file as last changed {when}; here it was last changed "
                                 f"{here.isoformat(timespec='seconds')}."],
                "The server is reading another copy of the settings file, so changes made here do not reach it. "
                "This happens when the tunnel client was started from a packaged app such as the Microsoft Store "
                "version of PowerShell; start it from a regular PowerShell or Windows Terminal.")
    return OK, details, None


def _folders_check(problems: list[str], config: cfg.Config | None, jobs_dir: Path | None = None,
                   settings_file: Path | None = None) -> dict[str, Any]:
    title = "Working folders"
    if problems:
        return _check("folders", title, FAIL, problems[0], problems[1:],
                      "Fix or remove the folder in the working folders setting.")
    server_status, server_details, server_hint = _server_settings(jobs_dir, settings_file)
    if server_status != OK:
        return _check("folders", title, server_status, "The running server does not have these folder settings.",
                      server_details, server_hint)
    folders = config.folders if config is not None else ()
    notes = list(config.folder_notes) if config is not None else []
    groups = config.folder_groups if config is not None else ()
    group_lines = [f"Group {g.path} (up to {g.max_mode}{', only git repositories' if g.git_only else ''}): "
                   f"{sum(1 for f in folders if f.group == g.path)} folders." for g in groups]
    if not folders:
        return _check("folders", title, WARN if notes else OK, "None. Jobs run in the workspace.",
                      [*group_lines, *notes, *server_details])
    details = []
    for folder in folders:
        try:
            count = sum(1 for _ in folder.path.iterdir())
        except OSError as exc:
            return _check("folders", title, FAIL,
                          f"Cannot list the folder {folder.name!r} ({exc.strerror or type(exc).__name__}).",
                          hint="Check that this user can read the folder.")
        items = f"{count} item{'s' if count != 1 else ''}"
        detail = config.folder_details.get(folder.name) if config is not None else None
        extra = "".join([f", also #{', #'.join(detail.aliases)}" if detail and detail.aliases else "",
                         f": {detail.description}" if detail and detail.description else ""])
        details.append(f"{folder.name}: {folder.path} (up to {folder.max_mode}, {items}{extra})")
    n = len(folders)
    if notes:
        return _check("folders", title, WARN, f"{n} folder{'s' if n != 1 else ''}; some subfolders of a folder "
                      "group were skipped.", [*group_lines, *notes, *details, *server_details],
                      "Rename the skipped folders, or list one by name under another name.")
    hint = None
    if config is not None and config.max_concurrent < 2:
        hint = ("Jobs at a time is 1, so a job in one folder waits for a job in another. Raise it to run jobs in "
                "different folders side by side; two jobs that write never share a folder.")
    return _check("folders", title, OK, f"{n} folder{'s' if n != 1 else ''}, chosen by name per job.",
                  [*group_lines, *details, *server_details], hint)


def _jobs_dir_check(problems: list[str], jobs_dir: Path | None) -> dict[str, Any]:
    title = "Jobs folder"
    if problems:
        return _check("jobs_dir", title, FAIL, problems[0], problems[1:],
                      "Choose a jobs folder outside the workspace that this user can write to.")
    if jobs_dir is None:
        return _check("jobs_dir", title, FAIL, "No jobs folder could be determined.")
    details = [f"Path: {jobs_dir}"]
    if jobs_dir.is_dir():
        folder, status, summary = jobs_dir, OK, "Exists and is writable."
    else:
        folder = next((p for p in jobs_dir.parents if p.is_dir()), None)
        status, summary = WARN, "Does not exist yet; the server creates it when it starts."
    if folder is None:
        return _check("jobs_dir", title, FAIL, "Neither the folder nor any parent of it exists.", details)
    reason = _writable(folder)
    if reason:
        return _check("jobs_dir", title, FAIL, f"Cannot write to {folder} ({reason}).", details,
                      "Choose a folder this user can write to.")
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        free = None
    if free is not None:
        details.append(f"Free space: {free / 1e9:.1f} GB.")
        if free < LOW_DISK_BYTES:
            return _check("jobs_dir", title, WARN, "Less than 1 GB of free space left.", details,
                          "Free some space or lower how long finished jobs are kept.")
    return _check("jobs_dir", title, status, summary, details)


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _jobs_check(jobs_dir: Path | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    title = "Jobs"
    dirs = job_dirs(jobs_dir) if jobs_dir is not None and jobs_dir.is_dir() else []
    if not dirs:
        return _check("jobs", title, OK, "No jobs yet."), []
    now = datetime.now(timezone.utc)
    active: list[dict[str, Any]] = []
    recent_failures: dict[str, int] = {}
    last_finished = None
    for d in dirs:
        row = summarize(d)
        if row["status"] in ("running", "queued"):
            meta, _ = _meta(d)
            pid = meta.get("pid")
            alive = None
            if row["status"] == "running":
                alive = bool(isinstance(pid, int) and pid > 0
                             and runner.is_same_process(pid, meta.get("pid_create_time")))
            active.append({
                "job_id": row["job_id"], "thread_id": row["thread_id"], "status": row["status"],
                "created_at": row["created_at"], "started_at": row["started_at"],
                "preview": row["preview"], "process_alive": alive,
            })
            continue
        finished = _parse(row["finished_at"])
        if finished and (last_finished is None or finished > last_finished):
            last_finished = finished
        if row["status"] in ("failed", "timed_out", "failed_to_start") and finished and now - finished < RECENT:
            reason = row["reason"] or row["status"]
            recent_failures[reason] = recent_failures.get(reason, 0) + 1
    active.sort(key=lambda r: r["created_at"] or "")
    details = [f"{len(dirs)} job{'s' if len(dirs) != 1 else ''} in this folder."]
    if last_finished:
        details.append(f"Last job finished at {last_finished.astimezone():%Y-%m-%d %H:%M}.")
    stale = [a for a in active if a["status"] == "running" and not a["process_alive"]]
    running = sum(1 for a in active if a["status"] == "running") - len(stale)
    queued = sum(1 for a in active if a["status"] == "queued")
    if recent_failures:
        details.append("Failed in the last 24 hours: "
                       + ", ".join(f"{reason} ({n})" for reason, n in sorted(recent_failures.items())) + ".")
    if stale:
        return _check(
            "jobs", title, WARN,
            f"{len(stale)} job{'s are' if len(stale) != 1 else ' is'} marked running, but no process is running it.",
            details,
            "The server that ran it has stopped. It is marked failed (server_restarted) when the server starts again.",
        ), active
    parts = [f"{running} running" if running else "", f"{queued} queued" if queued else ""]
    summary = ", ".join(p for p in parts if p) or "No jobs running."
    if recent_failures:
        return _check("jobs", title, WARN, summary, details,
                      "Open a failed job in Jobs to see its error."), active
    return _check("jobs", title, OK, summary, details), active


def run_checks(env: Mapping[str, str], *, kind: str, jobs_dir: Path | None = None,
               settings_file: Path | None = None) -> dict[str, Any]:
    """Check the setup a server would start with from ``env``.

    ``kind`` is "profile" (env comes from a settings profile) or "environment".
    ``jobs_dir`` overrides the folder the settings point at (used when they cannot be loaded).
    """
    try:
        config = cfg.load_config(env)
        problems, warnings = [], list(config.warnings)
    except cfg.ConfigError as exc:
        config, problems, warnings = None, list(exc.problems), list(exc.warnings)
    by_area: dict[str, list[str]] = {}
    for problem in problems:
        by_area.setdefault(_area(problem), []).append(_wording(problem, kind))
    warnings = [_wording(w, kind) for w in warnings]
    if config is not None:
        folder = config.jobs_dir
    elif jobs_dir is not None:
        folder = jobs_dir
    else:
        raw = _raw(env, cfg.ENV_JOBS_DIR)
        folder = Path(raw).expanduser() if raw else None
    checks = [
        _settings_check(kind, by_area.get("settings", []), warnings, config),
        *(_cli_check(env, by_area.get(_cli_id(pid), []), catalog.create(pid))
          for pid in _enabled_providers(env, config)),
        _workspace_check(env, by_area.get("workspace", []), config),
        _data_dirs_check(env, by_area.get("data_dirs", []), config),
        _folders_check(by_area.get("folders", []), config, folder, settings_file),
        _jobs_dir_check(by_area.get("jobs_dir", []), folder),
    ]
    jobs, active = _jobs_check(folder)
    checks.append(jobs)
    overall = max((c["status"] for c in checks), key=_RANK.__getitem__)
    return {
        "overall": overall,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "jobs_dir": str(folder) if folder else None,
        "checks": checks,
        "active_jobs": active,
    }

