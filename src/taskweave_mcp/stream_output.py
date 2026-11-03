"""Claude's streamed output (`--output-format stream-json`): the final result and a safe live tail.

With `TASKWEAVE_STREAM_OUTPUT=true` the CLI writes one JSON event per line to stdout.txt while the
job runs. Three things are needed from that file:

* the final `result` event, which is the same document the non-streaming format prints;
* a live tail for the control center;
* a view of the raw file for the viewer.

The same events also arrive as one JSON *array* (``[{...}, {...}]``) instead of JSON lines: Claude
Code 2.1.317 prints that for ``--output-format json`` when ``--restricted`` is passed (or verbose is
on), which TaskWeave always does. Everything below treats both shapes as an event list.

The stream carries more than the report. Its first event (`system/init`) holds the workspace path,
the home folder, the user name and plugin lists; `user` events hold tool results (file contents);
`thinking` blocks hold reasoning. None of that may be shown, so the tail and the raw view keep only
assistant text and tool *names*, redacted like every other output path. Tool inputs are dropped.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .redaction import redact, secret_values

MAX_CHUNK_BYTES = 64_000  # read per request
MAX_ITEMS = 40  # items returned per request
MAX_TEXT_CHARS = 4_000  # text returned per request (all items together)
MAX_ITEM_CHARS = 1_500  # one assistant text block
TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")


def _event(line: str) -> dict[str, Any] | None:
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        value = json.loads(line)
    except (json.JSONDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


MAX_RESULT_CANDIDATES = 5_000  # `{` positions tried when the start of an array is not available
_DECODER = json.JSONDecoder()


def _array_events(text: str) -> list[dict[str, Any]]:
    """The events of a JSON array document, complete or cut off (a killed job, a truncated read).

    Elements are decoded one by one, so a cut-off array still yields every element before the cut.
    """
    events: list[dict[str, Any]] = []
    stripped = text.lstrip()
    if not stripped.startswith("["):
        return events
    pos, end = 1, len(stripped)
    while pos < end:
        while pos < end and stripped[pos] in " \t\r\n,":
            pos += 1
        if pos >= end or stripped[pos] != "{":
            break
        try:
            value, pos = _DECODER.raw_decode(stripped, pos)
        except (json.JSONDecodeError, ValueError):
            break
        if isinstance(value, dict):
            events.append(value)
    return events


def _is_array(text: str) -> bool:
    return text.lstrip().startswith("[")


def is_stream(text: str) -> bool:
    """True when the text is a list of events (JSON lines or a JSON array) rather than one document."""
    stripped = text.lstrip()
    if stripped.startswith("["):
        # Even a half-written first element (the init event) must not be shown raw.
        if re.match(r'\[\s*\{\s*"type"\s*:\s*"system"', stripped):
            return True
        events = _array_events(stripped)
        return bool(events) and isinstance(events[0].get("type"), str)
    if not stripped.startswith("{"):
        return False
    if stripped.startswith('{"type":"system"'):
        return True  # even a half-written first line (the init event) must not be shown raw
    event = _event(stripped.split("\n", 1)[0])
    if event is None or not isinstance(event.get("type"), str):
        return False
    single_line = "\n" not in stripped.rstrip("\r\n")
    return not (single_line and event["type"] == "result")  # that is the plain, non-streaming document


def events(text: str) -> list[dict[str, Any]]:
    """Every complete event of a stream or event array, in order."""
    if _is_array(text):
        return _array_events(text)
    return [e for e in (_event(line) for line in text.splitlines()) if e is not None]


def _result_in_array_tail(text: str) -> dict[str, Any] | None:
    """The last top-level `result` element of an array whose start was not read (the end of a big file).

    The last element ends just before the closing `]`. Positions of `{` are tried from the end; the
    first one that decodes to an object ending exactly there is that element.
    """
    stripped = text.rstrip()
    if not stripped.endswith("]"):
        return None
    last = stripped.rstrip("]").rstrip()
    if not last.endswith("}"):
        return None
    target = len(last)
    pos, tried = target, 0
    while tried < MAX_RESULT_CANDIDATES:
        pos = stripped.rfind("{", 0, pos)
        if pos < 0:
            return None
        tried += 1
        try:
            value, stop = _DECODER.raw_decode(stripped, pos)
        except (json.JSONDecodeError, ValueError):
            continue
        if stop == target:
            return value if isinstance(value, dict) and value.get("type") == "result" else None
    return None


def find_result(text: str) -> dict[str, Any] | None:
    """The last `result` event of a stream or event array, or None (killed job, truncated file, not a stream).

    `text` may also be the end of a big file read without its start: a JSON-lines stream then starts
    in the middle of a line, and an event array has lost its opening `[`.
    """
    if _is_array(text):
        for event in reversed(_array_events(text)):
            if event.get("type") == "result":
                return event
    for line in reversed(text.splitlines()):
        event = _event(line)
        if event is not None and event.get("type") == "result":
            return event
    return _result_in_array_tail(text)


def items_from_event(event: dict[str, Any]) -> list[dict[str, str]]:
    """What a viewer may see of one event: assistant text and tool names. Everything else is dropped."""
    if event.get("type") != "assistant":
        return []
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return []
    items: list[dict[str, str]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text" and isinstance(block.get("text"), str) and block["text"].strip():
            text = redact(block["text"], secret_values())
            if len(text) > MAX_ITEM_CHARS:
                text = text[:MAX_ITEM_CHARS] + "…"
            items.append({"kind": "text", "text": text})
        elif kind == "tool_use" and isinstance(block.get("name"), str) and TOOL_NAME_RE.match(block["name"]):
            items.append({"kind": "tool", "name": block["name"]})
    return items


def safe_view(text: str) -> str:
    """The viewer's raw view of a stream or event array: the tail items as lines, never the raw events."""
    lines: list[str] = []
    for event in events(text):
        for item in items_from_event(event):
            lines.append(item["text"] if item["kind"] == "text" else f"[tool: {item['name']}]")
    return "\n".join(lines)


def tail(path: Path, after: int) -> dict[str, Any]:
    """New items since byte offset `after`, plus the offset to ask for next.

    Only complete lines are used. A line longer than the chunk limit is skipped, not returned. The
    response is capped in items and characters; `next` stops at the last line that was used so the
    caller picks the rest up on the following request.
    """
    try:
        size = path.stat().st_size
    except OSError:
        return {"items": [], "next": 0, "size": 0}
    after = max(0, after if after <= size else 0)
    if after >= size:
        return {"items": [], "next": after, "size": size}
    try:
        with path.open("rb") as handle:
            handle.seek(after)
            chunk = handle.read(MAX_CHUNK_BYTES)
    except OSError:
        return {"items": [], "next": after, "size": size}
    items: list[dict[str, str]] = []
    used = after
    chars = 0
    cursor = 0
    while True:
        end = chunk.find(b"\n", cursor)
        if end < 0:
            if cursor == 0 and len(chunk) >= MAX_CHUNK_BYTES:
                used = after + len(chunk)  # one enormous line: skip it
            break
        line = chunk[cursor:end]
        event = _event(line.decode("utf-8", errors="replace"))
        found = items_from_event(event) if event is not None else []
        cost = sum(len(item.get("text", item.get("name", ""))) for item in found)
        if items and (len(items) + len(found) > MAX_ITEMS or chars + cost > MAX_TEXT_CHARS):
            break
        items.extend(found)
        chars += cost
        cursor = end + 1
        used = after + cursor
    return {"items": items, "next": used, "size": size}
