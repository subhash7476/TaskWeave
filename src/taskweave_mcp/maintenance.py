"""`taskweave uninstall` and `taskweave update` (review items 3.7 and 3.8).

The installer keeps a copy of itself in the install folder and records what it did in install.json
(``<install folder>/venv`` is this program's own environment). Uninstall and update run that copy with
the Python that built the environment, never with the environment's own Python: on Windows a running
program cannot replace or delete the files it runs from.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

INSTALL_RECORD = "install.json"


def install_root(prefix: str | None = None) -> Path | None:
    """The install folder when this TaskWeave was installed by the installer, else None."""
    root = Path(prefix or sys.prefix).resolve().parent
    return root if (root / INSTALL_RECORD).is_file() else None


def read_record(root: Path) -> dict:
    try:
        data = json.loads((root / INSTALL_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def installer_command(root: Path, *extra: str) -> list[str] | None:
    """[base python, the kept installer, --root, root, *extra], or None when either is missing."""
    record = read_record(root)
    python, installer = record.get("base_python"), record.get("installer")
    if not python or not installer or not Path(python).is_file() or not Path(installer).is_file():
        return None
    return [python, installer, *extra, "--root", str(root)]


def hand_over(command: list[str], *, windows: bool | None = None) -> int:
    """Run the installer copy and let this process end, so it holds no file the installer must change.

    Windows: a new console window, and this process exits at once. Elsewhere: replace this process.
    """
    windows = (os.name == "nt") if windows is None else windows
    if windows:
        subprocess.Popen(command, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10),
                         close_fds=True)
        print("It continues in a new window.", file=sys.stderr)
        return 0
    os.execv(command[0], command)
    return 0  # not reached


NOT_INSTALLED = (
    "This TaskWeave was not installed by the TaskWeave installer (no install.json next to its environment), "
    "so there is nothing to {action} here. Remove or update it the way you installed it, for example with "
    "pip in its virtual environment."
)


def run_uninstall(remove_data: bool, assume_yes: bool, *, prefix: str | None = None, hand=hand_over) -> int:
    root = install_root(prefix)
    if root is None:
        print(NOT_INSTALLED.format(action="uninstall"), file=sys.stderr)
        return 2
    extra = ["--uninstall", *(["--remove-data"] if remove_data else []), *(["--yes"] if assume_yes else [])]
    command = installer_command(root, *extra)
    if command is None:
        print(f"The installer copy or its Python is missing from {root}. Delete that folder by hand to remove "
              "TaskWeave; your settings and jobs are elsewhere unless you put them there.", file=sys.stderr)
        return 2
    return hand(command)


# ------------------------------------------------------------------ update (item 3.8)

PUBLIC_REPO = "subhash7476/taskweave-releases"
RELEASES_API = f"https://api.github.com/repos/{PUBLIC_REPO}/releases"
DOWNLOAD_PAGE = f"https://github.com/{PUBLIC_REPO}/releases/latest"
USER_AGENT = "taskweave-update-check"
CHECK_FILE = "update-check.json"
CHECK_EVERY_SECONDS = 24 * 3600
ENV_UPDATE_CHECK = "TASKWEAVE_UPDATE_CHECK"
_VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?$")


def version_key(value: str) -> tuple | None:
    """A sortable key for X.Y.Z and X.Y.ZrcN (a final release sorts after its candidates)."""
    match = _VERSION.match(value.strip())
    if not match:
        return None
    major, minor, patch, pre, number = match.groups()
    rank = {"a": 0, "b": 1, "rc": 2, None: 3}[pre]
    return int(major), int(minor), int(patch), rank, int(number or 0)


def is_newer(candidate: str, current: str) -> bool:
    new, old = version_key(candidate), version_key(current)
    return new is not None and old is not None and new > old


def _get(url: str, accept: str = "application/vnd.github+json", timeout: float = 20.0) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https URLs only
        return response.read(50_000_000)


def fetch_release(tag: str | None = None, get=_get) -> dict:
    """The public release (the latest, or ``tag``) as GitHub describes it."""
    url = f"{RELEASES_API}/" + (f"tags/{tag}" if tag else "latest")
    data = json.loads(get(url))
    if not isinstance(data, dict) or "tag_name" not in data:
        raise ValueError("GitHub returned a release this program cannot read")
    return data


def update_checks_enabled(environ=None) -> bool:
    value = (os.environ if environ is None else environ).get(ENV_UPDATE_CHECK, "").strip().lower()
    return value not in ("0", "false", "no", "off")


def cached_check(state_dir: Path, current: str, *, now: float | None = None, get=_get, environ=None) -> dict:
    """At most one check a day, remembered in update-check.json. Never raises; errors are reported."""
    if not update_checks_enabled(environ):
        return {"enabled": False, "current": current}
    now = time.time() if now is None else now
    path = Path(state_dir) / CHECK_FILE
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if now - float(cached.get("checked", 0)) < CHECK_EVERY_SECONDS and cached.get("latest"):
            latest = str(cached["latest"])
            return {"enabled": True, "current": current, "latest": latest, "newer": is_newer(latest, current),
                    "download_page": DOWNLOAD_PAGE}
    except (OSError, ValueError, TypeError):
        pass
    try:
        latest = str(fetch_release(get=get)["tag_name"]).lstrip("v")
    except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
        return {"enabled": True, "current": current, "error": str(getattr(exc, "reason", None) or exc)[:200]}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"checked": now, "latest": latest}), encoding="utf-8")
    except OSError:
        pass
    return {"enabled": True, "current": current, "latest": latest, "newer": is_newer(latest, current),
            "download_page": DOWNLOAD_PAGE}


def run_update(check_only: bool, tag: str | None, current: str, *, prefix: str | None = None, get=_get,
               hand=hand_over) -> int:
    """Check for a newer public release; install it with the release's own installer."""
    try:
        release = fetch_release(tag, get=get)
    except urllib.error.HTTPError as exc:
        print(f"GitHub did not return {'release ' + tag if tag else 'the latest release'} (HTTP {exc.code}).",
              file=sys.stderr)
        return 1
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"Could not check for updates ({getattr(exc, 'reason', None) or exc}). Download the newest "
              f"release from {DOWNLOAD_PAGE} instead.", file=sys.stderr)
        return 1
    version = str(release["tag_name"]).lstrip("v")
    if not tag and not is_newer(version, current):
        print(f"TaskWeave {current} is up to date (the newest release is {version}).")
        return 0
    if check_only:
        print(f"TaskWeave {version} is available (this is {current}). Run `taskweave update` to install it.")
        return 0
    root = install_root(prefix)
    if root is None:
        print(NOT_INSTALLED.format(action="update"), file=sys.stderr)
        return 2
    record = read_record(root)
    assets = {str(a.get("name")): a for a in release.get("assets", []) if isinstance(a, dict)}
    installer = assets.get("taskweave_install.py")
    if not installer or not str(installer.get("browser_download_url", "")).startswith("https://"):
        print(f"Release {version} has no installer to run. Download it from {DOWNLOAD_PAGE}.", file=sys.stderr)
        return 1
    data = get(installer["browser_download_url"], accept="application/octet-stream")
    digest = str(installer.get("digest") or "")
    if digest.lower().startswith("sha256:") and hashlib.sha256(data).hexdigest() != digest.split(":", 1)[1].lower():
        print("The downloaded installer does not match the checksum GitHub reports. Nothing was changed.",
              file=sys.stderr)
        return 1
    target = root / "installer" / "taskweave_install.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    record["installer"] = str(target)
    (root / INSTALL_RECORD).write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
    extra = ["--tag", str(release["tag_name"]), "--no-open"]
    for key, flag in (("workspace", "--workspace"), ("profile", "--profile")):
        if record.get(key):
            extra += [flag, str(record[key])]
    command = installer_command(root, *extra)
    if command is None:
        print(f"The Python that built TaskWeave is missing. Download {version} from {DOWNLOAD_PAGE} and run its "
              "installer.", file=sys.stderr)
        return 2
    print(f"Updating TaskWeave {current} to {version}. Your settings and jobs are kept.", file=sys.stderr)
    return hand(command)
