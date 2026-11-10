"""Which client chat a ``start_task`` call came from (docs/architecture/thread-linking-plan.md, P0.4).

ChatGPT's MCP client (``openai-mcp``) sends ``openai/session`` in each tool call's ``_meta``. A test on
2026-11-09 showed it is the same for every call in one chat, across a page reload, and different in
another chat. With conversation linking on (``TASKWEAVE_CONVERSATION_LINKING``, off by default), each job
records ``conversation_ref``: a salted HMAC of that value under a secret kept in the jobs folder
(``conversation-ref.salt``). The raw value is never stored or logged.

The key groups threads; it never continues one. A job with the key and no ``thread_id`` still starts a new
thread, recorded under its chat, so parallel tasks in one chat stay apart and carried context never
crosses between them. Only ``thread_id`` continues a thread, and a ``thread_id`` whose thread belongs to
another chat is refused (``thread_conversation_mismatch``, job_threads.py).

Only that key, and only from that client: another client gets its own probe first (request_probe.py), and
``openai/subject`` and ``openai/organization`` name the user and the organization, never a chat.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from collections.abc import Mapping
from pathlib import Path
from typing import Any

CLIENT_NAME = "openai-mcp"
META_KEY = "openai/session"
SALT_FILE = "conversation-ref.salt"
SALT_BYTES = 32
REF_CHARS = 32
MAX_KEY_CHARS = 1024
_REF = re.compile(rf"[0-9a-f]{{{REF_CHARS}}}")


def key_from_request(meta: Mapping[str, Any] | None, client: Mapping[str, Any] | None) -> str | None:
    """The chat key of a tool call: ``openai/session`` from the client ``openai-mcp``, else None."""
    if not client or client.get("name") != CLIENT_NAME or not isinstance(meta, Mapping):
        return None
    value = meta.get(META_KEY)
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_KEY_CHARS:
        return None
    return value


def _salt(jobs_dir: Path) -> bytes:
    """The secret, created on first use. Two servers racing to create it end up sharing one. A file that is
    not a salt raises ValueError; the caller then records no chat rather than guessing."""
    path = jobs_dir / SALT_FILE

    def read() -> bytes:
        value = bytes.fromhex(path.read_text(encoding="ascii").strip())
        if len(value) != SALT_BYTES:
            raise ValueError(f"{SALT_FILE} does not hold a {SALT_BYTES}-byte salt")
        return value

    try:
        return read()
    except FileNotFoundError:
        pass
    value = secrets.token_bytes(SALT_BYTES)
    try:
        with path.open("x", encoding="ascii") as handle:
            handle.write(value.hex())
    except FileExistsError:
        return read()
    return value


def ref(jobs_dir: Path, key: str) -> str:
    """``conversation_ref`` for a chat key: equal keys give equal refs in one jobs folder. Raises OSError or
    ValueError when the salt cannot be read or created."""
    return hmac.new(_salt(jobs_dir), key.encode("utf-8"), hashlib.sha256).hexdigest()[:REF_CHARS]


def valid_ref(value: Any) -> bool:
    """True for a ``conversation_ref`` as :func:`ref` writes it (anything else in metadata is ignored)."""
    return isinstance(value, str) and _REF.fullmatch(value) is not None
