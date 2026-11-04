"""Add TaskWeave to Claude Desktop's config with a preview, a backup and an atomic replace.

Claude Desktop's config file can hold other servers' secrets, so this module never returns its
contents: the page may see candidate paths, sizes, dates, the names of other servers and the
``command``/``args`` of an existing TaskWeave entry, never an environment value.

The entry uses the saved TaskWeave profile (``--profile`` and, when the settings file is not the
default one, ``--config``), so the workspace and CLI path come from the profile instead of being
copied into the file.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import tempfile
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path

CONFIG_NAME = "claude_desktop_config.json"
MAX_BYTES = 1_048_576
BACKUP_MARK = ".taskweave-backup-"
BUSY_MESSAGE = (
    "Claude Desktop may be running. Quit it completely, including from the system tray, and try again."
)
CHANGED_MESSAGE = "The file changed after the preview. Preview the change again before applying it."


class ClaudeDesktopError(Exception):
    """A problem the user can act on; routes turn it into a plain error response."""


class ConfigChanged(ClaudeDesktopError):
    """The file changed between preview and apply."""


class ConfigBusy(ClaudeDesktopError):
    """The file is held open, usually by a running Claude Desktop."""


def is_link(path: Path) -> bool:
    """True for a symbolic link and, on Windows, for a junction."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def candidate_paths(
    *, platform: str | None = None, environ: Mapping[str, str] | None = None, home: Path | None = None,
) -> list[Path]:
    """The places Claude Desktop may keep its config, in the order to try them."""
    platform = sys.platform if platform is None else platform
    environ = os.environ if environ is None else environ
    home = Path.home() if home is None else Path(home)
    paths: list[Path] = []
    if platform.startswith("win"):
        if appdata := environ.get("APPDATA"):
            paths.append(Path(appdata) / "Claude" / CONFIG_NAME)
        if local := environ.get("LOCALAPPDATA"):
            packages = Path(local) / "Packages"
            try:
                stores = sorted(packages.glob("Claude_*"))
            except OSError:
                stores = []
            for store in stores:
                paths.append(store / "LocalCache" / "Roaming" / "Claude" / CONFIG_NAME)
    elif platform == "darwin":
        paths.append(home / "Library" / "Application Support" / "Claude" / CONFIG_NAME)
    return list(dict.fromkeys(paths))


def allowed_path(path: Path, **kwargs) -> bool:
    """Whether ``path`` is one of the places Claude Desktop keeps its config (``candidate_paths``).

    The page may preview or write only those files. A pasted path is accepted when it names one of
    them, for example after *Edit Config* created a file that did not exist when the page listed the
    candidates; any other file, even one called ``claude_desktop_config.json``, is refused, because
    Claude Desktop would never read it and TaskWeave has no business writing it.
    """
    def norm(value: Path) -> str:
        return os.path.normcase(os.path.abspath(str(value)))

    return norm(Path(path)) in {norm(known) for known in candidate_paths(**kwargs)}


def where_claude_keeps_it(**kwargs) -> str:
    """The expected locations, for the refusal message."""
    paths = candidate_paths(**kwargs)
    if not paths:
        return "Claude Desktop's config is not supported on this system; add the entry by hand."
    return "Claude Desktop keeps it here: " + "; ".join(str(p) for p in paths) + "."


def candidates(**kwargs) -> list[dict]:
    """The candidate files that exist, with metadata only (never file contents)."""
    found = []
    for path in candidate_paths(**kwargs):
        if is_link(path) or not path.is_file():
            continue
        try:
            info = path.stat()
        except OSError:
            continue
        found.append({
            "path": str(path),
            "exists": True,
            "size": info.st_size,
            "modified": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(timespec="seconds"),
            "has_taskweave": has_taskweave(path),
        })
    return found


def has_taskweave(path: Path) -> bool:
    """Whether a readable config has a TaskWeave entry. Any problem counts as no."""
    try:
        data, _, _ = _read(path)
    except (ClaudeDesktopError, OSError):
        return False
    servers = data.get("mcpServers")
    return isinstance(servers, dict) and "taskweave" in servers


def entry(taskweave_command: str, profile: str, config_file: Path, default_config_file: Path) -> dict:
    """The server entry the page shows and writes. The profile carries workspace and CLI path."""
    if not profile:
        raise ClaudeDesktopError("Choose a saved profile first.")
    args = ["--profile", profile]
    if Path(config_file) != Path(default_config_file):
        args += ["--config", str(config_file)]
    args += ["--transport", "stdio"]
    return {"command": str(taskweave_command), "args": args}


def preview(path: Path, server_entry: dict) -> dict:
    """What applying would do. Returns metadata only, never the file's contents."""
    path = _validate_path(path)
    data, raw, config_hash = _read(path)
    servers = data.get("mcpServers", {})
    current = servers.get("taskweave") if isinstance(servers, dict) else None
    if current is None:
        status = "new"
    elif current == server_entry:
        status = "unchanged"
    else:
        status = "different"
    old = None
    if status == "different":
        if isinstance(current, dict):
            env = current.get("env")
            old = {
                "command": current.get("command"),
                "args": current.get("args"),
                "env_keys": sorted(env) if isinstance(env, dict) else [],
            }
        else:
            old = {"command": None, "args": None, "env_keys": []}
    others = sorted(name for name in servers if name != "taskweave")[:50] if isinstance(servers, dict) else []
    descriptions = {
        "new": "Add the TaskWeave server. Other servers and keys stay as they are.",
        "unchanged": "The TaskWeave entry is already the same. Nothing will be written.",
        "different": "Replace the existing TaskWeave entry. Other servers and keys stay as they are.",
    }
    return {
        "path": str(path),
        "status": status,
        "entry": server_entry,
        "old": old,
        "other_servers": others,
        "config_hash": config_hash,
        "description": descriptions[status],
        "restart_required": status != "unchanged",
        "formatting_may_change": status != "unchanged",
    }


def apply(path: Path, server_entry: dict, config_hash: str | None, *, confirm: bool,
          replace: bool = False) -> dict:
    """Write the entry after checking the preview hash. Keeps a backup and replaces atomically."""
    if confirm is not True:
        raise ClaudeDesktopError("Confirm the change first.")
    path = _validate_path(path)
    data, raw, current_hash = _read(path)
    if current_hash != config_hash or (raw is None and path.exists()):
        raise ConfigChanged(CHANGED_MESSAGE)
    servers = data.get("mcpServers")
    current = servers.get("taskweave") if isinstance(servers, dict) else None
    if current == server_entry:
        return {
            "status": "unchanged", "path": str(path), "backup": None, "restart_required": False,
            "message": "The TaskWeave entry was already correct. Nothing was written.",
        }
    if current is not None and replace is not True:
        raise ClaudeDesktopError(
            "A different TaskWeave entry is already there. Preview it and confirm replacing it."
        )

    new_data = dict(data)
    new_servers = dict(servers) if isinstance(servers, dict) else {}
    new_servers["taskweave"] = server_entry
    new_data["mcpServers"] = new_servers
    payload = (json.dumps(new_data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

    backup_path = None
    if raw is not None:
        backup_path = _write_backup(path, raw)
    temporary = None
    try:
        descriptor, name = tempfile.mkstemp(prefix=path.name + ".tmp-", dir=str(path.parent))
        temporary = Path(name)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        _discard(temporary)
        _discard(backup_path)
        if _is_busy(exc):
            raise ConfigBusy(BUSY_MESSAGE) from None
        raise ClaudeDesktopError(
            f"Could not write the file ({exc.strerror or type(exc).__name__}). Nothing was changed."
        ) from None
    return {
        "status": "written",
        "path": str(path),
        "backup": backup_path.name if backup_path else None,
        "restart_required": True,
        "formatting_may_change": True,
        "message": "Quit Claude Desktop completely, including from the system tray, then start it again.",
    }


def _validate_path(path: Path) -> Path:
    path = Path(path)
    if not path.is_absolute():
        raise ClaudeDesktopError("Choose a full path, for example one that starts with a drive letter or a slash.")
    if path.name.lower() != CONFIG_NAME:
        raise ClaudeDesktopError(f"The file name must be {CONFIG_NAME}.")
    if is_link(path):
        raise ClaudeDesktopError("That path is a link. Choose the real file.")
    if is_link(path.parent):
        raise ClaudeDesktopError("That folder is a link. Choose the real folder.")
    if not path.parent.is_dir():
        raise ClaudeDesktopError(
            "The folder does not exist. Open Claude Desktop, choose Settings, Developer, Edit Config, and "
            "use the path it opens."
        )
    if not path.exists():
        raise ClaudeDesktopError(
            "That file does not exist. Open Claude Desktop, choose Settings, Developer, Edit Config, then "
            "preview again."
        )
    if not path.is_file():
        raise ClaudeDesktopError("That path is a folder, not a file. Choose the config file.")
    return path


def _read(path: Path) -> tuple[dict, bytes | None, str | None]:
    if not path.exists():
        return {}, None, None
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_BYTES + 1)
    except OSError as exc:
        raise ClaudeDesktopError(
            f"That file could not be read ({exc.strerror or type(exc).__name__}). It was not changed."
        ) from None
    if len(raw) > MAX_BYTES:
        raise ClaudeDesktopError("That file is larger than 1 MB, so it was not touched.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ClaudeDesktopError("That file is not UTF-8 text. It was not touched.") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ClaudeDesktopError(
            f"That file is not valid JSON (line {exc.lineno}, column {exc.colno}). It was not touched."
        ) from None
    if not isinstance(data, dict):
        raise ClaudeDesktopError("That file does not contain a JSON object. It was not touched.")
    if "mcpServers" in data and not isinstance(data["mcpServers"], dict):
        raise ClaudeDesktopError("The mcpServers value in that file is not an object. It was not touched.")
    return data, raw, hashlib.sha256(raw).hexdigest()


def _write_backup(path: Path, raw: bytes) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    base = path.name + BACKUP_MARK + stamp
    for number in range(1000):
        candidate = path.with_name(base if number == 0 else f"{base}.{number}")
        if candidate.exists() or is_link(candidate):
            continue
        try:
            with candidate.open("xb") as handle:
                handle.write(raw)
        except FileExistsError:
            continue
        except OSError as exc:
            _discard(candidate)
            raise ClaudeDesktopError(
                f"Could not create a backup next to the file ({exc.strerror or type(exc).__name__}). "
                "Nothing was changed."
            ) from None
        return candidate
    raise ClaudeDesktopError("Could not find a free backup name next to the file. Nothing was changed.")


def _discard(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink()
    except OSError:
        pass


def _is_busy(exc: OSError) -> bool:
    return isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in (5, 32, 33)
