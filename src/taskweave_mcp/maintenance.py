"""`taskweave uninstall` and `taskweave update` (review items 3.7 and 3.8).

The installer keeps a copy of itself in the install folder and records what it did in install.json
(``<install folder>/venv`` is this program's own environment). Uninstall and update run that copy with
the Python that built the environment, never with the environment's own Python: on Windows a running
program cannot replace or delete the files it runs from.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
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
