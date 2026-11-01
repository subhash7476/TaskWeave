"""Optional desktop completion notification.

Off by default. The payload is limited to the job id and its terminal status;
nothing from the prompt, report or environment is sent. Each platform uses a
mechanism that is already present (PowerShell's WinForms tray notification on
Windows, osascript on macOS, notify-send on Linux). A missing tool or a failed
spawn is logged and never affects the job.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys

log = logging.getLogger("taskweave_mcp.notify")

TITLE = "TaskWeave"
_JOB_ID = re.compile(r"^[0-9a-f]{32}$")
_STATUSES = frozenset({"completed", "failed", "timed_out", "cancelled"})


def _message(job_id: str, status: str) -> str | None:
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
        return None
    if status not in _STATUSES:
        return None
    return f"Job {job_id} {status}."


def _applescript_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _linux_command(text: str) -> list[str] | None:
    exe = shutil.which("notify-send")
    return [exe, TITLE, text] if exe else None


def _macos_command(text: str) -> list[str] | None:
    exe = shutil.which("osascript")
    if not exe:
        return None
    script = f"display notification {_applescript_string(text)} with title {_applescript_string(TITLE)}"
    return [exe, "-e", script]


def _windows_command(text: str) -> list[str] | None:
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        return None
    # The text is passed through the environment so it never becomes part of the script.
    script = (
        "Add-Type -AssemblyName System.Windows.Forms;"
        "Add-Type -AssemblyName System.Drawing;"
        "$n=New-Object System.Windows.Forms.NotifyIcon;"
        "$n.Icon=[System.Drawing.SystemIcons]::Information;"
        "$n.Visible=$true;"
        "$n.ShowBalloonTip(5000,$env:TASKWEAVE_NOTIFY_TITLE,$env:TASKWEAVE_NOTIFY_TEXT,"
        "[System.Windows.Forms.ToolTipIcon]::Info);"
        "Start-Sleep -Seconds 5;"
        "$n.Dispose()"
    )
    return [exe, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script]


def command_for(platform: str, text: str) -> list[str] | None:
    """The notification argv for a platform, or None when no mechanism is present."""
    if platform.startswith("win"):
        return _windows_command(text)
    if platform == "darwin":
        return _macos_command(text)
    return _linux_command(text)


def completed(job_id: str, status: str, *, enabled: bool = False,
              platform: str | None = None) -> None:
    """Show a completion notification when enabled and the payload is valid."""
    if not enabled:
        return
    text = _message(job_id, status)
    if text is None:
        log.warning("not sending a desktop notification for an invalid job outcome")
        return
    platform = platform or sys.platform
    try:
        argv = command_for(platform, text)
        if argv is None:
            log.info("no desktop notification tool is available on this system")
            return
        env = None
        creationflags = 0
        if platform.startswith("win"):
            env = {**os.environ, "TASKWEAVE_NOTIFY_TITLE": TITLE, "TASKWEAVE_NOTIFY_TEXT": text}
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            close_fds=True,
            creationflags=creationflags,
        )
    except Exception:
        # A notification must never break a finished job.
        log.exception("desktop notification failed")
