"""Start the control center in the background, find a running one, and stop it (review item 3.6).

The installer starts the control center without a window, and before this nothing could stop it
except Task Manager, and nothing brought it back after a reboot except a terminal command. Now:

* ``taskweave-control --background`` opens the running control center in the browser, or starts one
  without a window first. The Start-menu, Applications and desktop shortcuts run this.
* ``taskweave-control --stop`` stops the running one.

A running control center records itself in ``control-center.json`` next to its settings file (pid,
port, start time). ``--stop`` only ever signals a process whose command line is the control center,
so a stale record whose pid was reused by another program is removed, never acted on.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import psutil

STATE_NAME = "control-center.json"
MARKERS = ("taskweave-control", "taskweave_mcp.control", "taskweave_mcp/control")


def state_path(settings_file: Path) -> Path:
    return Path(settings_file).parent / STATE_NAME


def write_state(settings_file: Path, port: int) -> Path:
    path = state_path(settings_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"pid": os.getpid(), "port": port, "settings_file": str(settings_file),
              "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return path


def clear_state(settings_file: Path, pid: int | None = None) -> None:
    """Remove the record; with ``pid``, only when it is still that process's record."""
    path = state_path(settings_file)
    if pid is not None and read_state(settings_file).get("pid") != pid:
        return
    try:
        path.unlink()
    except OSError:
        pass


def read_state(settings_file: Path) -> dict:
    try:
        data = json.loads(state_path(settings_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def is_control_center(pid: int) -> bool:
    """True only for a live process whose command line is the TaskWeave control center."""
    try:
        process = psutil.Process(pid)
        if process.status() == psutil.STATUS_ZOMBIE:
            return False
        command = " ".join(process.cmdline()).replace("\\", "/")
    except (psutil.Error, OSError):
        return False
    return any(marker in command for marker in MARKERS)


def answers(port: int, timeout: float = 1.0) -> bool:
    """A TaskWeave page answers on 127.0.0.1:port (proxies ignored)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/", timeout=timeout) as response:
            return response.status == 200 and b"TaskWeave" in response.read(4096)
    except (urllib.error.URLError, OSError, ValueError):
        return False


def stop(settings_file: Path, grace: float = 5.0) -> tuple[bool, str]:
    """Stop the control center recorded for ``settings_file``. (stopped or nothing to stop, message)."""
    record = read_state(settings_file)
    pid = record.get("pid")
    if not isinstance(pid, int):
        return True, "No control center is running for this settings file."
    if not is_control_center(pid):
        clear_state(settings_file)
        return True, "No control center is running (an old record was removed)."
    try:
        process = psutil.Process(pid)
        process.terminate()
        try:
            process.wait(grace)
        except psutil.TimeoutExpired:
            process.kill()
            process.wait(grace)
    except psutil.NoSuchProcess:
        pass
    except (psutil.Error, OSError) as exc:
        return False, f"Could not stop the control center (pid {pid}): {exc}"
    clear_state(settings_file)
    return True, f"Stopped the control center (pid {pid})."


def start_background(argv: list[str], port: int, wait: float = 15.0) -> bool:
    """Start ``taskweave-control`` with ``argv`` without a window; True once it answers on ``port``."""
    command = [sys.executable, "-m", "taskweave_mcp.control", *argv]
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                                   | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(command, **kwargs)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if answers(port):
            return True
        time.sleep(0.2)
    return False
