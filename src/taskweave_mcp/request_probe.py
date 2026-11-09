"""Diagnostic: what a client sends in a tool call's ``_meta`` (docs/architecture/thread-linking-plan.md, P0.2).

Off by default (``TASKWEAVE_DEBUG_REQUEST_META``). When on, each ``start_task`` call appends one JSON line to
``request-meta-probe.jsonl`` in the jobs folder: the time, the tool, the job ID (or the error code of a refused
call), the client's name and version from the MCP handshake, and for each ``_meta`` key its JSON type and a
short salted hash of its value. Never the value itself: equal hashes mean equal values, so two calls from one
chat can be compared with a call from another chat without recording what was sent. The question it answers is
whether the client sends a key that is the same for every call in one conversation and different in another.

The salt is random, kept in ``request-meta-probe.salt`` next to the probe file so hashes stay comparable
across server restarts, and never logged. Recording never raises: a diagnostic must not affect the call.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("taskweave_mcp.request_probe")

PROBE_FILE = "request-meta-probe.jsonl"
SALT_FILE = "request-meta-probe.salt"
MAX_PROBE_BYTES = 1_000_000  # a diagnostic, not a log: appending stops past this
MAX_KEYS = 50
MAX_NAME_CHARS = 200
HASH_CHARS = 12

_JSON_TYPES = ((bool, "boolean"), (int, "number"), (float, "number"), (str, "string"),
               (Mapping, "object"), (list, "array"), (tuple, "array"))


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    return next((name for kind, name in _JSON_TYPES if isinstance(value, kind)), "other")


def _name(value: Any) -> str:
    return str(value)[:MAX_NAME_CHARS]


def salt(jobs_dir: Path) -> bytes:
    """The probe's salt, created on first use. Two servers racing to create it end up sharing one."""
    path = jobs_dir / SALT_FILE
    try:
        return bytes.fromhex(path.read_text(encoding="ascii").strip())
    except FileNotFoundError:
        pass
    value = secrets.token_bytes(32)
    try:
        with path.open("x", encoding="ascii") as handle:
            handle.write(value.hex())
    except FileExistsError:
        return bytes.fromhex(path.read_text(encoding="ascii").strip())
    return value


def fingerprint(key: bytes, value: Any) -> str:
    """A short salted hash of a JSON value; equal values give equal fingerprints."""
    canonical = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hmac.new(key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()[:HASH_CHARS]


def describe(meta: Mapping[str, Any] | None, key: bytes) -> dict[str, Any] | None:
    """Each ``_meta`` key with its JSON type and fingerprint, plus the key names of an object value.
    None when the call carried no ``_meta`` at all, so that case stays distinct from an empty one."""
    if meta is None:
        return None
    described: dict[str, Any] = {}
    for name in sorted(meta, key=str)[:MAX_KEYS]:
        value = meta[name]
        entry: dict[str, Any] = {"type": _json_type(value), "hash": fingerprint(key, value)}
        if isinstance(value, Mapping):
            entry["keys"] = sorted(_name(k) for k in value)[:MAX_KEYS]
        described[_name(name)] = entry
    if len(meta) > MAX_KEYS:
        described["(more keys)"] = {"type": "other", "count": len(meta) - MAX_KEYS}
    return described


def record(jobs_dir: Path, *, tool: str, job_id: str | None, meta: Mapping[str, Any] | None,
           client: Mapping[str, Any] | None, error_code: str | None = None) -> None:
    """Append one probe line for a call; ``error_code`` is set when the call was refused. Never raises."""
    try:
        path = jobs_dir / PROBE_FILE
        if path.exists() and path.stat().st_size >= MAX_PROBE_BYTES:
            log.warning("%s reached %d bytes; the request metadata probe stopped recording",
                        PROBE_FILE, MAX_PROBE_BYTES)
            return
        described = describe(meta, salt(jobs_dir))
        line = {
            "at": datetime.now(timezone.utc).isoformat(),
            "tool": tool,
            "job_id": job_id,
            "error_code": error_code,
            "client": {k: _name(v) for k, v in client.items()} if client else None,
            "meta": described,
        }
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")
        log.info("request metadata probe: %s key(s) recorded for job %s",
                 "no _meta" if described is None else len(described), job_id)
    except Exception:
        log.warning("could not record the request metadata probe", exc_info=True)
