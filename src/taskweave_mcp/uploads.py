"""Jobs that wait for files: the upload the control center saves and the server picks up.

A client with files to send (ChatGPT, where the person dropped a PDF into the chat) starts a
``read_only`` job with ``wait_for_files=true``. The server creates the job folder in the
``waiting_for_files`` state, records the upload limits in the job's metadata and does not queue
the job. The person at the computer uploads the files once in the control center, which checks
them against those limits, saves them in the job's ``prompt-artifacts`` folder with the same
staging code as files sent with the prompt (``attachments.AttachmentStore.stage``) and then writes
``files.ready``. The server's watchdog sees that file for a job it holds, checks the saved files
again with its own limits and queues the job. A job nobody uploads files for ends as ``failed``
with reason ``upload_timeout`` when its wait is over.

Like ``cancel_requests``, everything here is file-based and fail-closed: the control center never
builds a ``JobManager``, the ready file is only a hint (its content is not trusted), and links are
never followed.

``open_page`` is how the server brings the control center to the person: when no control center
page has been seen recently, it opens the browser at the job (starting a control center first
when none answers). It is best effort and never raises.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import fsutil
from .pathing import PROMPT_ARTIFACTS_DIR, is_link_like

log = logging.getLogger("taskweave_mcp.uploads")

WAITING_FOR_FILES = "waiting_for_files"
READY_FILE = "files.ready"
MAX_READY_BYTES = 4096
# A page that polled within this many seconds is open; the server then does not open another one.
PAGE_SEEN_SECONDS = 15.0
DEFAULT_CONTROL_PORT = 8765
# Hard ceilings for limits read from a job's metadata, so a tampered record cannot make the
# control center accept more than any real setting would.
_CEILINGS = {
    "max_attachments": 1000,
    "max_attachment_bytes": 1024 * 1024 * 1024,
    "max_total_attachment_bytes": 1024 * 1024 * 1024,
    "max_attachment_filename_chars": 255,
}
_DEFAULTS = {
    "max_attachments": 10,
    "max_attachment_bytes": 10 * 1024 * 1024,
    "max_total_attachment_bytes": 25 * 1024 * 1024,
    "max_attachment_filename_chars": 120,
}
_JOB_ID = re.compile(r"^[0-9a-f]{32}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class UploadRefused(Exception):
    """The job no longer takes an upload (it started, finished or already has its files)."""


@dataclass(frozen=True)
class UploadLimits:
    """The attachment limits ``AttachmentStore`` reads from a config, for the control center."""

    max_attachments: int = _DEFAULTS["max_attachments"]
    max_attachment_bytes: int = _DEFAULTS["max_attachment_bytes"]
    max_total_attachment_bytes: int = _DEFAULTS["max_total_attachment_bytes"]
    max_attachment_filename_chars: int = _DEFAULTS["max_attachment_filename_chars"]

    @classmethod
    def from_record(cls, record: object) -> UploadLimits:
        """Limits from a job's ``upload_limits``; a missing or odd value gets the default."""
        values = dict(_DEFAULTS)
        if isinstance(record, dict):
            for key, ceiling in _CEILINGS.items():
                value = record.get(key)
                if type(value) is int and 0 <= value <= ceiling:
                    values[key] = value
        return cls(**values)

    def as_dict(self) -> dict[str, int]:
        return {key: getattr(self, key) for key in _DEFAULTS}

    def max_body_bytes(self) -> int:
        """The largest JSON upload body these limits can need: Base64 expansion plus some room."""
        per_file = 4 * ((self.max_attachment_bytes + 2) // 3)
        total = 4 * ((self.max_total_attachment_bytes + 2) // 3)
        return min(total, per_file * max(self.max_attachments, 1)) + 64 * 1024 + 2048 * self.max_attachments


def limits_record(config: Any) -> dict[str, int]:
    """The server's attachment limits, recorded in a waiting job's metadata for the control center."""
    return {key: int(getattr(config, key)) for key in _DEFAULTS}


# ---------------------------------------------------------------- the ready file


def write_ready(job_dir: Path, count: int) -> None:
    """Tell the server the files are saved. Written last, after the manifest."""
    target = Path(job_dir) / READY_FILE
    if is_link_like(target):
        raise OSError("the ready file must not be a link")
    fsutil.write_text_atomic(target, json.dumps({"uploaded_at": _now(), "count": int(count)}))


def ready(job_dir: Path) -> bool:
    """True when the ready file exists (a regular file, never a link)."""
    path = Path(job_dir) / READY_FILE
    try:
        return path.is_file() and not is_link_like(path)
    except OSError:
        return False


def read_ready(job_dir: Path) -> dict[str, Any]:
    """The recorded upload time; unreadable or oversized content yields an empty dict."""
    path = Path(job_dir) / READY_FILE
    try:
        if is_link_like(path) or path.stat().st_size > MAX_READY_BYTES:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def clear_ready(job_dir: Path) -> None:
    path = Path(job_dir) / READY_FILE
    if is_link_like(path):
        return
    try:
        path.unlink()
    except OSError:
        pass


def unstage(job_dir: Path, saved: Iterable[dict[str, Any]]) -> None:
    """Undo a staging whose ready file could not be written, so the person can upload again.

    Removes only the numbered files ``saved`` lists and the manifest, never through a link.
    """
    from .attachments import MANIFEST_NAME

    folder = Path(job_dir) / PROMPT_ARTIFACTS_DIR
    if is_link_like(Path(job_dir)) or is_link_like(folder):
        return
    for entry in saved:
        name = entry.get("stored_name") if isinstance(entry, dict) else None
        if isinstance(name, str) and re.fullmatch(r"[0-9]{2,6}\.[a-z0-9]+", name):
            path = folder / name
            if not is_link_like(path):
                try:
                    path.unlink()
                except OSError:
                    pass
    manifest = Path(job_dir) / MANIFEST_NAME
    if not is_link_like(manifest):
        try:
            manifest.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- the control center side


def _read_meta(job_dir: Path) -> dict[str, Any]:
    path = job_dir / "metadata.json"
    try:
        if is_link_like(path) or path.stat().st_size > 1_000_000:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def job_dirs(jobs_dir: Path) -> Iterator[Path]:
    try:
        entries = list(Path(jobs_dir).iterdir())
    except OSError:
        return
    for entry in entries:
        if _JOB_ID.fullmatch(entry.name) and not is_link_like(entry) and entry.is_dir():
            yield entry


def waiting_meta(job_dir: Path) -> dict[str, Any] | None:
    """The job's metadata when it is waiting for files and nothing was uploaded yet, else None."""
    meta = _read_meta(job_dir)
    if meta.get("status") != WAITING_FOR_FILES or meta.get("job_id") != job_dir.name:
        return None
    if ready(job_dir):
        return None
    return meta


def expired(meta: dict[str, Any], now: datetime | None = None) -> bool:
    deadline = meta.get("upload_deadline")
    try:
        when = datetime.fromisoformat(deadline) if isinstance(deadline, str) else None
    except ValueError:
        when = None
    if when is None:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (now or datetime.now(timezone.utc)) >= when


# ---------------------------------------------------------------- the server opening the page


def _loopback_get(port: int, path: str, timeout: float = 1.0) -> dict[str, Any] | None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}{path}", timeout=timeout) as response:
            if response.status != 200:
                return None
            data = json.loads(response.read(65536).decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def page_seen(port: int) -> bool:
    """True when the control center on ``port`` saw its page poll recently."""
    data = _loopback_get(port, "/api/presence")
    seen = data.get("page_seen_seconds_ago") if data else None
    return isinstance(seen, (int, float)) and 0 <= seen <= PAGE_SEEN_SECONDS


def control_port(config: Any) -> int:
    """The port of the control center recorded for the server's settings file, else the default."""
    from . import control_process

    settings_path = getattr(config, "settings_path", None)
    if settings_path is not None:
        record = control_process.read_state(Path(settings_path))
        port = record.get("port")
        pid = record.get("pid")
        if type(port) is int and 1024 <= port <= 65535 and isinstance(pid, int) \
                and control_process.is_control_center(pid):
            return port
    return DEFAULT_CONTROL_PORT


def open_page(config: Any, job_id: str, *, opener=webbrowser.open) -> str:
    """Bring the upload page to the person. Returns what was done (for the log and tests); never raises.

    "seen": a control center page is open and will show the job. "opened": the browser was pointed
    at the running control center. "started": a control center was started first, then opened.
    "failed": no control center answered or none could be started.
    """
    from . import control_process

    try:
        port = control_port(config)
        url = f"http://127.0.0.1:{port}/#upload/{job_id}"
        if control_process.answers(port):
            if page_seen(port):
                return "seen"
            opener(url)
            return "opened"
        argv = ["--port", str(port), "--jobs-dir", str(config.jobs_dir)]
        settings_path = getattr(config, "settings_path", None)
        if settings_path is not None:
            argv[:0] = ["--config", str(settings_path)]
        if not control_process.start_background([*argv, "--no-open"], port):
            return "failed"
        opener(url)
        return "started"
    except Exception:  # best effort: a job must never fail because a browser could not open
        log.exception("could not open the upload page for job %s", job_id)
        return "failed"


def environment_allows_opening() -> bool:
    """False where no person can see a browser: a container or a Linux session without a display."""
    if os.path.exists("/.dockerenv"):
        return False
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    return True
