"""Pure generators for the Connect page: the stdio launcher, the tunnel command, hints.

Nothing here runs a process or touches the network; ``tunnel_checks`` does that. Every quoting rule
that has caused a real failure lives in exactly one function here and is tested against exact text
(docs/architecture/tunnel-step-plan.md, section 4.1).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath

from .pathing import is_link_like
from .verified_manifest import parse_version

LAUNCHER_NAME = "taskweave-stdio.cmd"
LOG_NAME = "taskweave-stderr.log"
TUNNEL_ID_RE = re.compile(r"^tunnel_(?:[a-z0-9]{4}_)?[a-z0-9]{32}$")
_FORBIDDEN = ('"', "\r", "\n", "\x00")


class LauncherError(ValueError):
    """A value cannot be written into a launcher safely; the message is for the user."""


def _short_path(path: str) -> str | None:
    """Windows' 8.3 short name for an existing path (plain ASCII), or None when there is none."""
    if os.name != "nt":
        return None
    try:
        import ctypes

        size = ctypes.windll.kernel32.GetShortPathNameW(path, None, 0)
        if not size:
            return None
        buffer = ctypes.create_unicode_buffer(size)
        if not ctypes.windll.kernel32.GetShortPathNameW(path, buffer, size):
            return None
        return buffer.value
    except (OSError, AttributeError, ValueError):
        return None


def ascii_path(value: str | None) -> str | None:
    """A path a launcher can hold: unchanged when plain ASCII, else its 8.3 short name when that is ASCII.

    A user name like "José" puts non-ASCII characters into %LOCALAPPDATA% and so into the default install
    folder. Windows keeps a short name (for "José", something like JOS~1) for such folders on most system drives;
    the launcher uses it. When the drive has short names turned off, the value is returned unchanged and
    ``_check_text`` explains what to do.
    """
    if value is None or value.isascii():
        return value
    short = _short_path(value)
    return short if short and short.isascii() else value


def _ascii_path_list(value: str | None, named: bool = False) -> str | None:
    """``ascii_path`` for each entry of a ;-separated list (``name|mode|path`` entries when ``named``)."""
    if value is None or value.isascii():
        return value
    entries = []
    for entry in value.split(";"):
        if named and entry.count("|") >= 2:
            name, mode, path = entry.split("|", 2)
            entries.append(f"{name}|{mode}|{ascii_path(path)}")
        else:
            entries.append(ascii_path(entry) or entry)
    return ";".join(entries)


def _check_text(label: str, value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise LauncherError(f"{label} is empty.")
    if any(ch in value for ch in _FORBIDDEN):
        raise LauncherError(f"{label} contains a quote or a line break, which a launcher cannot hold safely.")
    if not value.isascii():
        # A .cmd file is read in the console code page, and `chcp 65001` would print to stdout and corrupt
        # the MCP stream. Refusing is better than silently writing a mangled path.
        raise LauncherError(
            f"{label} contains characters outside plain ASCII, and Windows has no short (8.3) name for it "
            "(short names are turned off on that drive). A Windows launcher cannot hold such a path safely. "
            "Use a folder whose full path is plain ASCII, for example by installing TaskWeave with "
            "-Root C:\\TaskWeave.")
    return value


def _batch_value(label: str, value: str) -> str:
    """A value for ``set "NAME=value"``: percent signs are doubled, nothing else is special inside quotes."""
    return _check_text(label, value).replace("%", "%%")


def is_inside(path: str, folder: str) -> bool:
    a = PureWindowsPath(path.replace("/", "\\"))
    b = PureWindowsPath(folder.replace("/", "\\"))
    parts_a = [p.lower() for p in a.parts]
    parts_b = [p.lower() for p in b.parts]
    return parts_a[: len(parts_b)] == parts_b


def launcher_text(
    *,
    taskweave_exe: str,
    workspace: str | None = None,
    jobs_dir: str | None = None,
    claude_bin: str | None = None,
    data_dirs: str | None = None,
    folders: str | None = None,
    folder_groups: str | None = None,
    max_permission_mode: str = "read_only",
    default_permission_mode: str | None = None,
    default_folder: str | None = None,
    folder_routing: str | None = None,
    max_concurrent: int = 1,
    timeout_seconds: int = 1800,
    profile: str | None = None,
    config_path: str | None = None,
    variant: str = "variables",
    local_appdata: str | None = None,
) -> str:
    """The text of ``taskweave-stdio.cmd``.

    ``variables`` writes the settings as variables (robust: nothing depends on a settings file the tunnel
    client's window may not see). ``profile`` starts TaskWeave with ``--profile``/``--config`` so model,
    effort and cost-cap changes apply to the next job; it refuses a settings file under %LOCALAPPDATA%,
    which a Microsoft Store PowerShell cannot see. The TaskWeave line forwards extra arguments, so the same
    launcher can run ``--setup-check``.
    """
    taskweave_exe, workspace, jobs_dir = ascii_path(taskweave_exe), ascii_path(workspace), ascii_path(jobs_dir)
    claude_bin, config_path = ascii_path(claude_bin), ascii_path(config_path)
    data_dirs, folders = _ascii_path_list(data_dirs), _ascii_path_list(folders, named=True)
    folder_groups = _ascii_path_list(folder_groups, named=True)
    exe = _batch_value("The taskweave command path", taskweave_exe)
    lines = [
        "@echo off",
        "rem TaskWeave stdio launcher for MCP clients that start a command (such as the OpenAI tunnel client).",
        "rem Print NOTHING to stdout in this file: stdout carries the MCP protocol.",
        "rem Generated by the TaskWeave control center. Edit the control center's values, not this file, if you can.",
        "setlocal",
        'set "ROOT=%~dp0"',
        "",
    ]
    if variant == "variables":
        if not workspace or not jobs_dir:
            raise LauncherError("A workspace and a jobs folder are needed.")
        if max_permission_mode not in ("read_only", "read_write", "full_repository"):
            raise LauncherError("The permission ceiling must be read_only, read_write or full_repository.")
        lines += [
            "rem The only folder Claude works in. It must already exist.",
            f'set "TASKWEAVE_WORKSPACE={_batch_value("The workspace", workspace)}"',
            "rem Job folders (prompts, reports, metadata). Must not be inside the workspace.",
            f'set "TASKWEAVE_JOBS_DIR={_batch_value("The jobs folder", jobs_dir)}"',
        ]
        if claude_bin:
            lines += [f'set "TASKWEAVE_CLAUDE_BIN={_batch_value("The Claude CLI path", claude_bin)}"']
        if data_dirs:
            lines += [
                "rem Extra folders read_only jobs may read (never writable).",
                f'set "TASKWEAVE_DATA_DIRS={_batch_value("The data folders", data_dirs)}"',
            ]
        if folders:
            lines += [
                "rem Named working folders, each as name|highest mode|path. A job picks one by name.",
                f'set "TASKWEAVE_FOLDERS={_batch_value("The working folders", folders)}"',
            ]
        if folder_groups:
            lines += [
                "rem Folder groups, each as highest mode|all or git|parent folder. Each subfolder is a working folder.",
                f'set "TASKWEAVE_FOLDER_GROUPS={_batch_value("The folder groups", folder_groups)}"',
            ]
        lines += [
            "rem Highest mode any caller may request. Keep read_only until you trust every caller.",
            f'set "TASKWEAVE_MAX_PERMISSION_MODE={max_permission_mode}"',
            *_default_lines(default_permission_mode, default_folder),
            *_routing_lines(folder_routing),
            f'set "TASKWEAVE_MAX_CONCURRENT={int(max_concurrent)}"',
            f'set "TASKWEAVE_JOB_TIMEOUT_SECONDS={int(timeout_seconds)}"',
            *_live_lines(profile, config_path),
            "",
            "rem Startup errors and warnings (stderr) are appended to a log file next to this launcher.",
            f'"{exe}" --transport stdio %* 2>>"%ROOT%{LOG_NAME}"',
        ]
    elif variant == "profile":
        if not profile or not config_path:
            raise LauncherError("A profile name and its settings file are needed.")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", profile):
            raise LauncherError("Profile names use letters, digits, - and _ (up to 40).")
        config = _batch_value("The settings file path", config_path)
        if local_appdata and is_inside(config_path, local_appdata):
            raise LauncherError(
                "The settings file is under %LOCALAPPDATA%, which the tunnel client cannot see when it is "
                "started from the Microsoft Store version of PowerShell. Keep the settings file in another folder "
                "(for example next to the launcher), or use the variables launcher.")
        lines += [
            "rem Startup errors and warnings (stderr) are appended to a log file next to this launcher.",
            f'"{exe}" --profile {profile} --config "{config}" --transport stdio %* 2>>"%ROOT%{LOG_NAME}"',
        ]
    else:
        raise LauncherError("The launcher variant must be 'variables' or 'profile'.")
    lines += ["exit /b %ERRORLEVEL%", ""]
    return "\r\n".join(lines)


def _default_lines(mode: str | None, folder: str | None) -> list[str]:
    """The ``set`` lines for the default permission mode and working folder (nothing when unset)."""
    lines: list[str] = []
    if mode:
        if mode not in ("read_only", "read_write", "full_repository"):
            raise LauncherError("The default permission mode must be read_only, read_write or full_repository.")
        lines += ["rem What a job gets when the client does not choose a mode.",
                  f'set "TASKWEAVE_DEFAULT_PERMISSION_MODE={mode}"']
    if folder:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", folder):
            raise LauncherError("The default folder is a name made of letters, digits, - and _ (up to 40).")
        lines += ["rem The working folder a job runs in when the client does not choose one.",
                  f'set "TASKWEAVE_DEFAULT_FOLDER={folder}"']
    return lines


def _live_lines(profile: str | None, config_path: str | None) -> list[str]:
    """The lines that point a variables launcher at its settings profile, so the working folders, their
    aliases and descriptions, the default folder and mode and folder routing are read from the profile
    before each job: a change in Settings then needs no new launcher. The copies above stay as a fallback
    for a window that cannot read the settings file. Nothing without a profile."""
    if not profile or not config_path:
        return []
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", profile):
        raise LauncherError("Profile names use letters, digits, - and _ (up to 40).")
    return [
        "rem The settings profile. Folder settings are read from it before every job; the copies above are used",
        "rem only while the settings file cannot be read.",
        f'set "TASKWEAVE_CONFIG={_batch_value("The settings file path", config_path)}"',
        f'set "TASKWEAVE_PROFILE={profile}"',
        'set "TASKWEAVE_FOLDER_SETTINGS=profile"',
    ]


def _routing_lines(routing: str | None) -> list[str]:
    """The ``set`` line for folder routing; nothing for the default (``prompt``) or when unset."""
    if not routing or routing == "prompt":
        return []
    if routing != "explicit":
        raise LauncherError("Folder routing must be prompt or explicit.")
    return ["rem Only the client's folder choice picks the working folder, never a #name tag or path in the prompt.",
            'set "TASKWEAVE_FOLDER_ROUTING=explicit"']


def tunnel_command(launcher_path: str, extra_args: tuple[str, ...] = ()) -> str:
    """The value for the tunnel client's ``--mcp-command``.

    The tunnel client splits the command like a Unix shell, where a backslash is an escape character, so
    the launcher path must use forward slashes. A path with a space is double-quoted. UNC paths are refused.
    """
    path = _check_text("The launcher path", launcher_path).replace("\\", "/")
    if path.startswith("//"):
        raise LauncherError("A network (UNC) path cannot be used here; put the launcher on a local drive.")
    shown = f'"{path}"' if re.search(r"\s", path) else path
    return " ".join(["cmd.exe", "/d", "/c", shown, *extra_args])


def validate_tunnel_id(text: object) -> str:
    """The tunnel ID, or raises. ``tunnel_`` plus 32 lowercase letters or digits, with an optional
    4-character namespace between (the 0.0.17 format)."""
    value = text.strip() if isinstance(text, str) else ""
    if not TUNNEL_ID_RE.fullmatch(value):
        raise LauncherError(
            "A tunnel ID is tunnel_ followed by 32 lowercase letters or digits, sometimes with a 4-character "
            "namespace in between (tunnel_<namespace>_<32 characters>). Copy it again from Tunnels management.")
    return value


def default_folder(taskweave_exe: str | os.PathLike | None, home: str | os.PathLike | None = None) -> Path:
    """Where the launcher goes by default: the installer's root (the folder that holds ``venv``), else a
    TaskWeave folder in the home directory."""
    if taskweave_exe:
        exe = Path(taskweave_exe)
        for parent in exe.parents:
            if parent.name.lower() == "venv":
                return parent.parent
    return Path(home or Path.home()) / "TaskWeave"


def write_files(
    folder: str | os.PathLike, files: dict[str, str], *, overwrite: bool = False, what: str = "file",
) -> tuple[list[Path], bool]:
    """Write fixed-name ASCII files into ``folder`` (never a link, never silently over a file).

    Nothing is written when any target exists and ``overwrite`` is false (FileExistsError). Returns the paths
    and whether an earlier file was replaced; each previous version is kept as ``.bak``.
    """
    folder = Path(folder)
    if not folder.is_absolute():
        raise LauncherError("Use a full folder path.")
    if is_link_like(folder):
        raise LauncherError("That folder is a link; choose a real folder.")
    targets = {folder / name: text for name, text in files.items()}
    for target in targets:
        if is_link_like(target):
            raise LauncherError(f"The {what} path is a link; remove it first.")
    existing = [t for t in targets if t.exists()]
    if existing and not overwrite:
        raise FileExistsError(str(existing[0]))
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for target, text in targets.items():
            if target in existing:
                backup = target.with_name(target.name + ".bak")
                if is_link_like(backup):
                    raise LauncherError("The backup path is a link; remove it first.")
                backup.write_bytes(target.read_bytes())
            target.write_bytes(text.encode("ascii"))
    except OSError as exc:
        raise LauncherError(f"Could not write the {what} ({exc.strerror or type(exc).__name__}).") from None
    return list(targets), bool(existing)


def write_launcher(folder: str | os.PathLike, text: str, *, overwrite: bool = False) -> tuple[Path, bool]:
    """Write ``taskweave-stdio.cmd`` into ``folder``. Returns the path and whether a file was replaced."""
    paths, replaced = write_files(folder, {LAUNCHER_NAME: text}, overwrite=overwrite, what="launcher")
    return paths[0], replaced


# ---------------------------------------------------------------- tunnel profile and start script

PROFILE_DIR_NAME = "tunnel-profiles"
DEFAULT_PROFILE = "taskweave"
START_PS1 = "taskweave-tunnel.ps1"
START_CMD = "taskweave-tunnel.cmd"
DEFAULT_HEALTH_PORT = 8080
# --profile-dir exists from 0.0.19 (the profile folder also moved there); older versions are manual (README).
PROFILE_DIR_FLAG_SINCE: tuple[int, int, int] = (0, 0, 19)
PROFILE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_SCAN_LIMIT = 64_000


def validate_profile_name(text: object) -> str:
    value = text.strip() if isinstance(text, str) else ""
    if not PROFILE_NAME_RE.fullmatch(value):
        raise LauncherError("Profile names use lowercase letters, digits, - and _ (up to 32), starting with a "
                            "letter or digit.")
    return value


def profile_dir_for(folder: str | os.PathLike) -> Path:
    """The folder that holds the tunnel profile: inside the folder the user chose, so TaskWeave never writes
    (or asks the tunnel client to write) anywhere else, and so it does not depend on which release made it."""
    return Path(folder) / PROFILE_DIR_NAME


def validate_port(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise LauncherError("The port must be a number from 1024 to 65535.")
    try:
        port = int(value)
    except ValueError:
        raise LauncherError("The port must be a number from 1024 to 65535.") from None
    if not 1024 <= port <= 65535:
        raise LauncherError("The port must be a number from 1024 to 65535.")
    return port


def key_reference(source: object, key_file: object = None) -> str:
    """The ``--control-plane-api-key-ref`` to create the profile with. ``env`` keeps the client's default
    (an environment variable, asked for by the start script). ``file`` names a file the user keeps the key in;
    TaskWeave only checks the path is well formed and never opens it."""
    if source in (None, "", "env"):
        return "env:CONTROL_PLANE_API_KEY"
    if source != "file":
        raise LauncherError("The key source must be env or file.")
    path = _check_text("The key file path", key_file if isinstance(key_file, str) else "").replace("\\", "/")
    if not PureWindowsPath(path).is_absolute() or path.startswith("//"):
        raise LauncherError("Use the full path of a key file on a local drive.")
    return "file:" + path


def split_key_reference(ref: object) -> tuple[str, str]:
    """``("env", NAME)`` or ``("file", PATH)`` from a profile's ``api_key`` value. Raises LauncherError."""
    if isinstance(ref, str) and ref.startswith("env:") and _ENV_NAME_RE.fullmatch(ref[4:]):
        return "env", ref[4:]
    if isinstance(ref, str) and ref.startswith("file:") and len(ref) > 5:
        return "file", _check_text("The key file path", ref[5:])
    raise LauncherError(
        "The tunnel profile does not name where the runtime key comes from (an api_key line such as "
        "env:CONTROL_PLANE_API_KEY). Create the profile again from this page, or add that line.")


def scan_profile(text: object) -> dict[str, object]:
    """Pick three values out of a machine-generated tunnel profile with a line scan, not a YAML parser:
    ``tunnel_id``, ``api_key`` (the key reference) and the port of ``listen_addr``. A missing value is None."""
    out: dict[str, object] = {"tunnel_id": None, "api_key": None, "port": None}
    if not isinstance(text, str):
        return out
    for line in text[:_SCAN_LIMIT].splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if out["tunnel_id"] is None and (m := re.fullmatch(r'tunnel_id:\s*"([^"]*)"\s*', stripped)):
            out["tunnel_id"] = m.group(1)
        elif out["api_key"] is None and (m := re.fullmatch(r'api_key:\s*"([^"]*)"\s*', stripped)):
            out["api_key"] = m.group(1)
        elif out["port"] is None and (m := re.fullmatch(r'listen_addr:\s*"127\.0\.0\.1:(\d{1,5})"\s*', stripped)):
            port = int(m.group(1))
            out["port"] = port if 1024 <= port <= 65535 else None
    return out


def init_args(
    *, profile: str, tunnel_id: str, mcp_command: str, profile_dir: str, port: int, key_ref: str,
) -> list[str]:
    """The arguments (after the executable) for ``tunnel-client init``. Fixed words plus values that were
    validated by the caller; never ``--force``."""
    args = ["init", "--profile-dir", profile_dir, "--sample", "sample_mcp_stdio_local", "--profile", profile,
            "--tunnel-id", tunnel_id, "--mcp-command", mcp_command, "--health-listen-addr", f"127.0.0.1:{port}"]
    if key_ref != "env:CONTROL_PLANE_API_KEY":
        args += ["--control-plane-api-key-ref", key_ref]
    return args


def _ps(label: str, value: str) -> str:
    """A PowerShell single-quoted literal."""
    return "'" + _check_text(label, value).replace("'", "''") + "'"


def start_script_text(*, client: str, profile: str, profile_dir: str, key_ref: str) -> str:
    """``taskweave-tunnel.ps1``: asks for the runtime key in the user's own window, checks the setup with
    ``doctor`` and starts ``run``. The key is read into this process's environment only. It is never a
    parameter of this function, never written, never on a command line and never echoed.

    ``key_ref`` is the profile's own ``api_key`` value: the variable that gets set is the one the profile
    names, never a default (a variable the profile does not name would be set and silently unused)."""
    kind, target = split_key_reference(key_ref)
    profile = validate_profile_name(profile)
    lines = [
        "# TaskWeave tunnel start script (generated by the control center).",
        "# Leave this window open while ChatGPT uses TaskWeave. Close it to stop the tunnel.",
        "# The runtime key is typed here, kept in this window only, and never saved by TaskWeave.",
        f"$client = {_ps('The tunnel client path', client)}",
        f"$profileDir = {_ps('The profile folder', profile_dir)}",
        f"$profileName = '{profile}'",
        "",
        "# From tunnel-client 0.0.19 a stdio child that exits is restarted silently unless this is set.",
        "# Set as an environment variable only: older versions reject the flag and the YAML key.",
        "$env:MCP_STDIO_FAILURE_POLICY = 'exit'",
        "",
    ]
    if kind == "env":
        lines += [
            "$secure = Read-Host -AsSecureString 'Runtime API key (typed here, not saved)'",
            "$plain = (New-Object System.Net.NetworkCredential('', $secure)).Password",
            "if ([string]::IsNullOrWhiteSpace($plain)) { Write-Host 'No key was entered.'; exit 1 }",
            f"[Environment]::SetEnvironmentVariable('{target}', $plain, 'Process')",
            "$plain = $null",
            "",
        ]
    else:
        lines += ["Write-Host 'The runtime key is read by tunnel-client from the file named in the profile.'", ""]
    lines += [
        "Write-Host 'Checking the setup...'",
        "& $client doctor --profile $profileName --profile-dir $profileDir --explain",
        "if ($LASTEXITCODE -ne 0) {",
        "  Write-Host 'The check failed (see above). Fix it and run this script again.'",
        "  exit $LASTEXITCODE",
        "}",
        "Write-Host 'Starting the tunnel. Leave this window open.'",
        "& $client run --profile $profileName --profile-dir $profileDir",
        "exit $LASTEXITCODE",
        "",
    ]
    return "\r\n".join(lines)


def start_wrapper_text() -> str:
    """``taskweave-tunnel.cmd``: double-click to run the script (a ``.ps1`` would only open in an editor)."""
    return "\r\n".join([
        "@echo off",
        "rem Starts the tunnel client with the profile TaskWeave created. Generated by the control center.",
        f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0{START_PS1}"',
        "if errorlevel 1 (",
        "  echo.",
        "  echo The tunnel start script stopped. If nothing was shown, your administrator may restrict scripts:",
        f"  echo open PowerShell and run {START_PS1} from there.",
        ")",
        "pause",
        "",
    ])


# ---------------------------------------------------------------- hints

@dataclass(frozen=True)
class Hint:
    key: str
    pattern: re.Pattern[str]
    text: str
    since: tuple[int, int, int] | None = None  # the signature only appears from this version
    until: tuple[int, int, int] | None = None  # ... and only before this one


HINTS: tuple[Hint, ...] = (
    Hint("backslashes", re.compile(r"is not recognized as an internal or external command", re.I),
         "The tunnel client splits the command like a Unix shell, so a backslash path breaks. Use forward "
         "slashes in the tunnel command (C:/TaskWeave/taskweave-stdio.cmd)."),
    Hint("port", re.compile(r"only one usage of each socket address|address already in use|bind:", re.I),
         "The port is taken, usually because the tunnel client is already running. Check it, or change "
         "listen_addr in the tunnel profile to another 127.0.0.1 port."),
    Hint("key_unset", re.compile(r"environment variable .{0,60}is not set", re.I),
         "The runtime key is not set in this window. Run the start script (it asks for the key) or set it "
         "in the window where you start the tunnel client."),
    Hint("stdio_failed", re.compile(r"502|bad gateway|stdio MCP command failed", re.I),
         "The command could not start. Check the slashes and the launcher path, then prove the launcher "
         "again and read taskweave-stderr.log."),
    Hint("exit_status_2", re.compile(r"stdio MCP command exited.{0,80}exit status 2", re.I),
         "TaskWeave could not load its settings. Read taskweave-stderr.log next to the launcher, or run the "
         "launcher by hand in the same window.", until=(0, 0, 19)),
    Hint("child_restarted", re.compile(r"restart(?:ed|ing)?\b.{0,80}\bstdio\b|\bstdio\b.{0,80}\brestart", re.I),
         "The tunnel client restarted the TaskWeave process after it stopped. That is not success: something "
         "is making it exit. Read taskweave-stderr.log; the start script sets "
         "MCP_STDIO_FAILURE_POLICY=exit so a broken launcher fails visibly.", since=(0, 0, 19)),
    Hint("profile_missing", re.compile(r"cannot find the file specified|profile .{0,40}not found", re.I),
         "There is no tunnel profile with that name. Check it with: tunnel-client profiles list."),
    Hint("roles", re.compile(r"tunnels access required|not authorized|forbidden|\b403\b", re.I),
         "The organization role is missing or has not taken effect yet (a new role can take up to 30 "
         "minutes). Ask an owner or RBAC administrator for Tunnels Read + Use."),
)


def hint_for(text: object, version: object = None) -> str | None:
    """The hint for a failure text, or None. ``version`` is the tunnel-client's ``--version`` text; rows
    that describe one release's wording are skipped on the others."""
    if not isinstance(text, str) or not text:
        return None
    parsed = parse_version(version)
    for hint in HINTS:
        if parsed is not None:
            if hint.since is not None and parsed < hint.since:
                continue
            if hint.until is not None and parsed >= hint.until:
                continue
        if hint.pattern.search(text):
            return hint.text
    return None



# ---------------------------------------------------------------- readiness and the first job (PR B2)

def launcher_jobs_dir(text: object) -> str | None:
    """The jobs folder a generated *variables* launcher sets, or None (the profile launcher has no such line:
    TaskWeave reads its settings file, so the saved profile's folder is the one in use)."""
    if not isinstance(text, str):
        return None
    for line in text[:_SCAN_LIMIT].splitlines():
        match = re.fullmatch(r'set "TASKWEAVE_JOBS_DIR=(.*)"', line.strip())
        if match:
            return match.group(1).replace("%%", "%")
    return None


# Launcher variable, what it is called for the user, how its value is compared, and its value when unset.
_DRIFT_FIELDS = (
    ("TASKWEAVE_WORKSPACE", "the workspace", "path", ""),
    ("TASKWEAVE_DATA_DIRS", "the read-only data folders", "paths", ""),
    ("TASKWEAVE_FOLDERS", "the working folders", "folders", ""),
    ("TASKWEAVE_FOLDER_GROUPS", "the folder groups", "folders", ""),
    ("TASKWEAVE_MAX_PERMISSION_MODE", "the permission cap", "text", "read_only"),
    ("TASKWEAVE_DEFAULT_PERMISSION_MODE", "the default permission mode", "text", "read_only"),
    ("TASKWEAVE_DEFAULT_FOLDER", "the default working folder", "text", "workspace"),
    ("TASKWEAVE_FOLDER_ROUTING", "folder routing", "text", "prompt"),
)


# Folder settings a launcher that points at its profile (TASKWEAVE_FOLDER_SETTINGS=profile) takes from the profile.
_LIVE_VARIABLES = {"TASKWEAVE_FOLDERS", "TASKWEAVE_FOLDER_GROUPS", "TASKWEAVE_DEFAULT_PERMISSION_MODE",
                   "TASKWEAVE_DEFAULT_FOLDER", "TASKWEAVE_FOLDER_ROUTING"}


def launcher_settings(text: object) -> dict[str, str]:
    """The ``set "TASKWEAVE_X=value"`` lines of a generated *variables* launcher ({} for the profile launcher)."""
    found: dict[str, str] = {}
    if isinstance(text, str):
        for line in text[:_SCAN_LIMIT].splitlines():
            match = re.fullmatch(r'set "(TASKWEAVE_[A-Z_]+)=(.*)"', line.strip())
            if match:
                found[match.group(1)] = match.group(2).replace("%%", "%")
    return found


def _norm(path: str) -> str:
    return str(PureWindowsPath(path.replace("/", "\\"))).rstrip("\\").lower()


def _same_value(kind: str, launcher: str, saved: str) -> bool:
    if kind == "path":
        return same_folder(launcher, ascii_path(saved) or saved)
    if kind == "paths":
        return sorted(_norm(x) for x in launcher.split(";") if x) == sorted(
            _norm(ascii_path(x) or x) for x in saved.split(";") if x)
    if kind == "folders":
        def norm(text: str) -> list[tuple[str, str, str]]:
            out = []
            for entry in text.split(";"):
                if entry.count("|") >= 2:
                    name, mode, path = entry.split("|", 2)
                    out.append((name, mode, _norm(ascii_path(path) or path)))
            return sorted(out)
        return norm(launcher) == norm(saved)
    return launcher == saved


def launcher_drift(text: object, saved_env: dict[str, str]) -> list[str]:
    """What a generated *variables* launcher says differently from the saved profile, as plain sentences.

    A variables launcher copies the settings into itself when it is written, so a later change in Settings does
    not reach a server the tunnel starts from it. A profile launcher reads the settings file and never drifts
    (this returns [] for it). A setting the launcher does not carry at all is also reported when the profile
    gives it a value that is not the default."""
    carried = launcher_settings(text)
    if "TASKWEAVE_WORKSPACE" not in carried:
        return []
    live = carried.get("TASKWEAVE_FOLDER_SETTINGS", "").lower() == "profile"
    problems = []
    for variable, label, kind, unset in _DRIFT_FIELDS:
        if live and variable in _LIVE_VARIABLES:
            continue  # read from the profile before every job; the launcher's copy is only a fallback
        saved = (saved_env.get(variable) or "").strip() or unset
        used = carried.get(variable, "") or unset
        if not saved and not used:
            continue
        if not _same_value(kind, used, saved):
            problems.append(
                f"{label}: the launcher has {used or 'nothing'}, the saved settings have {saved or 'nothing'}")
    return problems


def same_folder(a: object, b: object) -> bool:
    """Whether two Windows folder names are the same place, ignoring case, slash style and a trailing slash."""
    if not isinstance(a, str) or not isinstance(b, str) or not a or not b:
        return False
    norm = [str(PureWindowsPath(x.replace("/", "\\"))).rstrip("\\").lower() for x in (a, b)]
    return norm[0] == norm[1]


def parse_since(value: object, *, now: datetime | None = None) -> datetime:
    """A UTC time from an ISO-8601 string (``Z`` allowed), at most a few minutes ahead of ``now``. Raises
    LauncherError, which the route turns into a 400."""
    if not isinstance(value, str) or not 10 <= len(value.strip()) <= 40:
        raise LauncherError("since must be an ISO-8601 time.")
    text = value.strip()
    if "T" not in text.upper():  # a bare date would mean midnight and sweep in older jobs
        raise LauncherError("since must include a time.")
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise LauncherError("since must be an ISO-8601 time.") from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    moment = moment.astimezone(timezone.utc)
    if moment > (now or datetime.now(timezone.utc)) + timedelta(minutes=5):
        raise LauncherError("since is in the future.")
    return moment
