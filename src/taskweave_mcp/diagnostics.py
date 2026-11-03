"""A support report people can paste into an issue (review item 4.1).

``taskweave doctor --support`` prints it, and the control center's Health section has **Copy
diagnostics**. It is the health report plus versions, in plain text, with what must not be posted
removed: secret values and key-shaped strings (``redaction``), the home folder and the user name
(each path inside the home folder starts with ``~``), e-mail addresses and tunnel IDs. Prompts,
reports and file contents are never part of it. It is best effort, so the guide still asks people to
read it before posting.
"""

from __future__ import annotations

import getpass
import platform
import re
import sys
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__, redaction

EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
TUNNEL_ID = re.compile(r"\btunnel_(?:[a-z0-9]{4}_)?[a-z0-9]{32}\b")


def _user_name() -> str | None:
    try:
        name = getpass.getuser()
    except (OSError, KeyError, ImportError):
        return None
    return name if name and len(name) >= 2 else None


def scrub(text: str, *, home: str | None = None, user: str | None = None, secrets: Iterable[str] = ()) -> str:
    """Remove secrets, the home folder, the user name, e-mail addresses and tunnel IDs from ``text``."""
    text = redaction.redact(text, secrets)
    text = EMAIL.sub("<email>", text)  # before the user name, which is often part of an address
    text = TUNNEL_ID.sub("<tunnel-id>", text)
    home = str(Path.home()) if home is None else home
    for form in sorted({home, home.replace("\\", "/"), home.replace("/", "\\")}, key=len, reverse=True):
        if len(form) > 3:
            text = re.sub(re.escape(form), "~", text, flags=re.IGNORECASE)
    user = _user_name() if user is None else user
    if user:
        text = re.sub(rf"(?<![A-Za-z0-9]){re.escape(user)}(?![A-Za-z0-9])", "<user>", text, flags=re.IGNORECASE)
    return text


def support_report(report: Mapping[str, Any], *, target: str, environ: Mapping[str, str] | None = None,
                   home: str | None = None, user: str | None = None, now: datetime | None = None) -> str:
    """The health ``report`` as plain text for an issue, scrubbed."""
    now = now or datetime.now(timezone.utc)
    lines = [
        "TaskWeave support report (secrets, paths in the home folder, user name, e-mails and tunnel IDs removed;",
        "read it before posting)",
        f"Created: {now.isoformat(timespec='seconds')}",
        f"TaskWeave: {__version__}",
        f"Python: {platform.python_version()} ({sys.implementation.name})",
        f"System: {platform.system()} {platform.release()} ({platform.machine()})",
        f"Checked: {target}",
        f"Overall: {report.get('overall')}",
        "",
    ]
    for check in report.get("checks", []):
        lines.append(f"[{check.get('status')}] {check.get('title')}: {check.get('summary')}")
        lines += [f"    {detail}" for detail in check.get("details") or []]
        if check.get("hint"):
            lines.append(f"    -> {check['hint']}")
    active = report.get("active_jobs") or []
    lines += ["", f"Running or queued jobs: {len(active)}"]
    secrets = redaction.secret_values(environ)
    return scrub("\n".join(lines) + "\n", home=home, user=user, secrets=secrets)
