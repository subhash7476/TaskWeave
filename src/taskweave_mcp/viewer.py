"""Read-only local web viewer for job folders: browse prompts, reports, stderr and metadata.

Jobs are grouped into threads (the turns of one client conversation) by the thread_id in
their metadata; jobs without one are shown as single-turn threads. Reads both the bridge
layout (metadata.json) and the original prototype layout (job.json). Binds to loopback
only and never writes to the jobs directory.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import threading
import webbrowser
import zipfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from . import cancel_requests, conversations, stream_output, thread_moves
from .config import ENV_JOBS_DIR, ConfigError, jobs_dir_override, resolve_default_jobs_dir
from .pathing import (
    LEGACY_REPLY_ARTIFACTS_DIR,
    REPLY_ARTIFACTS_DIR,
    is_link_like,
    is_safe_regular_file,
)
from .providers import catalog
from .redaction import redact, secret_values

JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
ARTIFACT_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_TEXT_MEDIA = ("text/", "application/json", "image/svg+xml", "application/xhtml+xml")
MAX_FILE_BYTES = 2_000_000
MAX_ZIP_BYTES = 200 * 1024 * 1024  # "Download all" refuses a job whose artifacts add up to more
TAIL_BYTES = 400_000  # where the final event of a long stream is looked for
META_NAMES = ("metadata.json", "job.json")
TEXT_FILES = ("prompt.txt", "stdout.txt", "stderr.txt", "report.txt")
PAGE = Path(__file__).with_name("viewer_page.html")
PAGE_SCRIPT = Path(__file__).with_name("viewer_page.js")
STATIC = Path(__file__).with_name("static")
# The only files served from STATIC: the pinned Mermaid bundle (scripts/vendor_mermaid.py) and the diagram frame's
# own script. Nothing else in that folder, and no name taken from a request, is ever served.
STATIC_SCRIPTS = {"mermaid.min.js": STATIC / "mermaid.min.js", "diagram_frame.js": STATIC / "diagram_frame.js"}
_ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}
# The page that draws Mermaid diagrams (docs/architecture/diagram-rendering-design.md). It is loaded only as
# <iframe sandbox="allow-scripts">, and its own CSP sandboxes it too, so it runs with an opaque origin: it can reach
# neither the parent page, its token nor any API, and connect-src 'none' stops every request.
DIAGRAM_FRAME_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Diagram renderer</title></head>
<body><script src="/static/mermaid.min.js"></script><script src="/static/diagram_frame.js"></script></body></html>
"""
DIAGRAM_FRAME_CSP = (
    "sandbox allow-scripts; default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
    "img-src data:; font-src 'none'; connect-src 'none'; frame-ancestors 'self'"
)


def _read(path: Path) -> tuple[str, bool, int]:
    """(text, truncated, size). Missing file -> ("", False, 0)."""
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            data = f.read(MAX_FILE_BYTES)
    except OSError:
        return "", False, 0
    return data.decode("utf-8", errors="replace"), size > MAX_FILE_BYTES, size


def _meta(job_dir: Path) -> tuple[dict[str, Any], str | None]:
    for name in META_NAMES:
        text, _, _ = _read(job_dir / name)
        if text:
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                return data, name
    return {}, None


def extract_report(stdout: str) -> tuple[str, dict[str, Any] | None]:
    """Claude's JSON envelope -> (report text, envelope). Falls back to raw stdout.

    A streamed job (see stream_output) yields its final `result` event as the envelope; without one the
    text is only the assistant text so far, never the raw events.
    """
    if stream_output.is_stream(stdout):
        result = stream_output.find_result(stdout)
        if result is None:
            return stream_output.safe_view(stdout), None
        text = result.get("result")
        return (text if isinstance(text, str) else ""), result
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, ValueError):
        return stdout, None
    if isinstance(payload, dict) and payload.get("type") == "result":
        result = payload.get("result")
        return (result if isinstance(result, str) else ""), payload
    return stdout, None


def load_stdout(job_dir: Path) -> tuple[str, bool, int, str, dict[str, Any] | None]:
    """(text to show, truncated, size, report, envelope) for a job's stdout.txt.

    A stream is shown as its safe view. The first MAX_FILE_BYTES are read for display, so the final
    `result` event of a large stream is looked for in the end of the file as well.
    """
    path = job_dir / "stdout.txt"
    text, cut, size = _read(path)
    if not stream_output.is_stream(text):
        report, envelope = extract_report(text)
        return text, cut, size, report, envelope
    result = stream_output.find_result(text)
    if result is None and cut:
        try:
            with path.open("rb") as handle:
                handle.seek(max(0, size - TAIL_BYTES))
                result = stream_output.find_result(handle.read().decode("utf-8", errors="replace"))
        except OSError:
            result = None
    shown = stream_output.safe_view(text)
    if result is None:
        return shown, cut, size, shown, None
    report = result.get("result")
    return shown, cut, size, report if isinstance(report, str) else "", result


def user_task(prompt: str) -> str:
    """The client's own request. Prototype-layout prompts embed it in boundary text."""
    marker = "USER TASK:"
    if marker not in prompt:
        return prompt
    body = prompt.split(marker, 1)[1]
    return body.split("\nMANDATORY BOUNDARIES:", 1)[0].strip("\r\n")


def prompt_preview(prompt: str, limit: int = 160) -> str:
    for line in user_task(prompt).splitlines():
        if line.strip():
            line = line.strip()
            return line if len(line) <= limit else line[: limit - 1] + "…"
    return ""


def _cost(meta: dict[str, Any], envelope: dict[str, Any] | None) -> float | None:
    usage = meta.get("model_usage")
    if isinstance(usage, dict):
        vals = [v.get("costUSD") for v in usage.values() if isinstance(v, dict)]
        vals = [v for v in vals if isinstance(v, (int, float))]
        if vals:
            return round(sum(vals), 4)
    if envelope and isinstance(envelope.get("total_cost_usd"), (int, float)):
        return round(envelope["total_cost_usd"], 4)
    return None


def _models(meta: dict[str, Any]) -> list[str]:
    models = meta.get("models_used")
    return [str(m) for m in models] if isinstance(models, list) else []


def job_dirs(jobs_dir: Path) -> list[Path]:
    try:
        entries = [p for p in jobs_dir.iterdir() if p.is_dir() and JOB_ID_RE.fullmatch(p.name)]
    except OSError:
        return []
    return entries


def _thread_id(meta: dict[str, Any]) -> str | None:
    value = meta.get("thread_id")
    return value if isinstance(value, str) and JOB_ID_RE.fullmatch(value) else None


def _manifest_entries(job_dir: Path, name: str, key: str) -> list[dict[str, Any]]:
    """Display fields from a job-local manifest. Never paths or content."""
    text, truncated, _ = _read(job_dir / name)
    if not text or truncated:
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    items = data.get(key) if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    out = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("filename"), str):
            continue
        artifact_id = item.get("artifact_id")
        safe_id = artifact_id if isinstance(artifact_id, str) and ARTIFACT_ID_RE.fullmatch(artifact_id) else None
        out.append({
            "artifact_id": safe_id,
            "filename": Path(item["filename"]).name or "file",
            "media_type": str(item.get("media_type") or ""),
            "size_bytes": item.get("size_bytes") if isinstance(item.get("size_bytes"), int) else None,
            "kind": str(item.get("kind") or ""),
        })
    return out


def _manifest_items(job_dir: Path) -> list[dict[str, Any]]:
    text, truncated, _ = _read(job_dir / "artifacts.json")
    try:
        manifest = json.loads(text) if text and not truncated else {}
    except json.JSONDecodeError:
        manifest = {}
    items = manifest.get("artifacts") if isinstance(manifest, dict) else None
    return [a for a in items if isinstance(a, dict)] if isinstance(items, list) else []


def _artifact_file(job_dir: Path, entry: dict[str, Any]) -> tuple[Path, str] | None:
    """The stored file of one manifest entry and the name to show for it, or None. Only regular files
    inside the job's reply-artifacts folder, reached without a link, are ever served."""
    relative = entry.get("relative_path")
    folder = relative.split("/", 1)[0] if isinstance(relative, str) and "/" in relative else None
    if folder not in (REPLY_ARTIFACTS_DIR, LEGACY_REPLY_ARTIFACTS_DIR):
        return None
    root = job_dir / folder
    path = job_dir / relative
    if is_link_like(job_dir) or is_link_like(root) or not is_safe_regular_file(path, root):
        return None
    display = entry.get("filename")
    name = (Path(display.replace("\\", "/")).name if isinstance(display, str) else "") or path.name
    return path, name


def artifact_text(job_dir: Path, artifact_id: str) -> tuple[int, dict[str, Any]]:
    """(HTTP status, body) for one text artifact listed in the job's manifest."""
    entry = next((a for a in _manifest_items(job_dir) if a.get("artifact_id") == artifact_id), None)
    found = _artifact_file(job_dir, entry) if entry is not None else None
    if found is None:
        return 404, {"error": "not found"}
    path, name = found
    media_type = str(entry.get("media_type") or "")
    if not media_type.startswith(_TEXT_MEDIA):
        return 415, {"error": "not a text artifact"}
    content, cut, size = _read(path)
    return 200, {"filename": name, "media_type": media_type,
                 "text": content, "truncated": cut, "size": size}


def download_name(name: str, fallback: str = "file") -> str:
    """A file name safe to put in a Content-Disposition header or a zip: the last part only, with
    control characters, quotes and path separators removed."""
    name = Path(str(name).replace("\\", "/")).name
    name = "".join(ch for ch in name if ch.isprintable() and ch not in '"/\\:*?<>|;').strip(" .")
    return name[:200] or fallback


def content_disposition(name: str) -> str:
    """``attachment`` with an ASCII fallback name and the exact name as RFC 5987 ``filename*``."""
    ascii_name = name.encode("ascii", "replace").decode("ascii").replace("?", "_")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


def artifact_download(job_dir: Path, artifact_id: str) -> tuple[Path, str] | None:
    """The file and download name of one listed artifact (any type, the report excluded), or None."""
    entry = next((a for a in _manifest_items(job_dir)
                  if a.get("artifact_id") == artifact_id and a.get("kind") != "report"), None)
    found = _artifact_file(job_dir, entry) if entry is not None else None
    if found is None:
        return None
    path, name = found
    return path, download_name(name, fallback=path.name)


def artifacts_zip(job_dir: Path, limit: int = MAX_ZIP_BYTES) -> bytes | None:
    """All of a job's listed artifacts (the report excluded) as one zip, each under its own file name
    (``name (2).ext`` for a repeat), with no folder or host path inside. None when there are none.
    Raises ValueError when they add up to more than ``limit`` bytes."""
    files: list[tuple[Path, str]] = []
    total = 0
    for entry in _manifest_items(job_dir):
        if entry.get("kind") == "report":
            continue
        found = _artifact_file(job_dir, entry)
        if found is None:
            continue
        total += found[0].stat().st_size
        if total > limit:
            raise ValueError("too large")
        files.append((found[0], download_name(found[1], fallback=found[0].name)))
    if not files:
        return None
    used: set[str] = set()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, name in files:
            stem, dot, ext = name.rpartition(".")
            stem, ext = (stem, dot + ext) if stem else (name, "")
            unique, n = name, 1
            while unique.casefold() in used:
                n += 1
                unique = f"{stem} ({n}){ext}"
            used.add(unique.casefold())
            archive.writestr(unique, path.read_bytes())
    return buffer.getvalue()


def _export_kind(name: str, media_type: str) -> str:
    """How "Export as HTML" shows a text artifact: a Mermaid diagram, a CSV table, Markdown, or source."""
    lowered = name.lower()
    if lowered.endswith((".mmd", ".mermaid")):
        return "diagram"
    if lowered.endswith(".csv") or media_type.startswith("text/csv"):
        return "csv"
    if lowered.endswith((".md", ".markdown")):
        return "markdown"
    return "source"  # JSON, plain text, DOT, and HTML and SVG, which are never rendered


def export_data(job_dir: Path) -> dict[str, Any]:
    """What "Export as HTML" puts in the file, redacted like the stream's safe view (``redact`` with this process's
    secret values): the report and the text of each artifact, and binary artifacts by name and size only. Never
    the prompt, stderr, metadata, a path, a folder, the model or the cost."""
    meta, _ = _meta(job_dir)
    _, _, _, stdout_report, _ = load_stdout(job_dir)
    report, report_cut, _ = _read(job_dir / "report.txt")
    if not report and stdout_report:
        report, report_cut = stdout_report, False
    secrets = secret_values()
    artifacts: list[dict[str, Any]] = []
    for entry in _manifest_items(job_dir):
        if entry.get("kind") == "report":
            continue
        found = _artifact_file(job_dir, entry)
        if found is None:
            continue
        path, name = found
        name = redact(download_name(name, fallback=path.name), secrets)
        media_type = str(entry.get("media_type") or "")
        if not media_type.startswith(_TEXT_MEDIA):
            artifacts.append({"filename": name, "kind": "binary", "size": path.stat().st_size})
            continue
        text, cut, size = _read(path)
        artifacts.append({"filename": name, "kind": _export_kind(name, media_type),
                          "text": redact(text, secrets), "truncated": cut, "size": size})
    status = meta.get("status")
    return {"report": redact(report, secrets), "report_truncated": report_cut,
            "status": status if isinstance(status, str) else None,
            "finished_at": meta.get("finished_at") if isinstance(meta.get("finished_at"), str) else None,
            "artifacts": artifacts}


def summarize(job_dir: Path) -> dict[str, Any]:
    meta, meta_name = _meta(job_dir)
    prompt, _, prompt_size = _read(job_dir / "prompt.txt")
    _, _, out_size, _, envelope = load_stdout(job_dir)
    _, _, err_size = _read(job_dir / "stderr.txt")
    created = meta.get("created_at")
    if not created:
        try:
            created = datetime.fromtimestamp(job_dir.stat().st_mtime, timezone.utc).isoformat()
        except OSError:
            created = None
    turn = meta.get("turn")
    source = meta.get("thread_source")
    return {
        "job_id": job_dir.name,
        "thread_id": _thread_id(meta) or job_dir.name,
        "grouped": _thread_id(meta) is not None,
        "turn": turn if isinstance(turn, int) else None,
        # How the job joined its thread (new, argument, alias, operator), so a wrong link stands out.
        "thread_source": source if isinstance(source, str) and len(source) <= 32 else None,
        "former_thread_ids": thread_moves.former_threads(meta),
        # The chat the job came from (conversations.py), so a chat's threads can be shown together.
        "conversation_ref": meta["conversation_ref"] if conversations.valid_ref(meta.get("conversation_ref"))
        else None,
        # Jobs from older versions record no folder; they ran in the workspace.
        "folder": thread_moves.job_folder(meta),
        "folder_recorded": thread_moves.folder_recorded(meta),
        "status": meta.get("status") or "unknown",
        "reason": meta.get("reason"),
        "created_at": created,
        "started_at": meta.get("started_at"),
        "finished_at": meta.get("finished_at"),
        "mode": meta.get("permission_mode") or meta.get("mode"),
        "provider": meta.get("provider") or "claude",
        "provider_name": catalog.display_name(meta.get("provider") or "claude"),
        "return_code": meta.get("return_code"),
        "models": _models(meta),
        "effort": meta.get("effort") if isinstance(meta.get("effort"), str) else None,
        "data_dirs": [d for d in meta.get("data_dirs") or [] if isinstance(d, str)]
        if isinstance(meta.get("data_dirs"), list) else [],
        "cost_usd": _cost(meta, envelope),
        "preview": prompt_preview(prompt),
        "prompt_bytes": prompt_size,
        "stdout_bytes": out_size,
        "stderr_bytes": err_size,
        "layout": meta_name,
    }


def _matches(job_dir: Path, row: dict[str, Any], q: str) -> bool:
    haystack = " ".join(
        [row["job_id"], row["thread_id"], row["status"], row["preview"]]
        + [load_stdout(job_dir)[0] if n == "stdout.txt" else _read(job_dir / n)[0] for n in TEXT_FILES]
    ).lower()
    return q in haystack


def job_detail_data(job_dir: Path) -> dict[str, Any]:
    meta, meta_name = _meta(job_dir)
    files: dict[str, Any] = {}
    stdout_report, envelope = "", None
    for name in TEXT_FILES:
        if name == "stdout.txt":
            text, truncated, size, stdout_report, envelope = load_stdout(job_dir)
        else:
            text, truncated, size = _read(job_dir / name)
        if (job_dir / name).exists():
            files[name] = {"text": text, "truncated": truncated, "size": size}
    if meta_name:
        raw, truncated, size = _read(job_dir / meta_name)
        files[meta_name] = {"text": raw, "truncated": truncated, "size": size}
    report = stdout_report
    if "report.txt" in files and (files["report.txt"]["text"] or not report):
        # report.txt is the finalized report: returned files are replaced by short notes.
        report = files["report.txt"]["text"]
    summary = summarize(job_dir)
    prompt =files.get("prompt.txt", {}).get("text", "")
    return {
        "summary": summary, "meta": meta, "files": files, "report": report,
        "envelope_ok": envelope is not None,
        "prompt": prompt,
        "cancel_requested": cancel_requests.pending(job_dir),
        "user_task": user_task(prompt),
        "attachments": _manifest_entries(job_dir, "attachments.json", "attachments"),
        "artifacts": [
            a for a in _manifest_entries(job_dir, "artifacts.json", "artifacts")
            if a["kind"] != "report"
        ],
    }


def group_threads(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fold job summaries into thread summaries, newest activity first.

    A thread's folder is its latest turn's, as for a follow-up (``_thread_folder``)."""
    by_thread: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_thread.setdefault(row["thread_id"], []).append(row)
    threads = []
    for thread_id, turns in by_thread.items():
        turns.sort(key=_turn_order)
        costs = [t["cost_usd"] for t in turns if t["cost_usd"] is not None]
        chats = [t["conversation_ref"] for t in turns if t["conversation_ref"]]
        threads.append({
            "thread_id": thread_id,
            "grouped": turns[0]["grouped"],
            # Its earliest recorded chat; a thread the operator grouped from two chats shows under the first.
            "conversation_ref": chats[0] if chats else None,
            "folder": turns[-1]["folder"],
            "folder_recorded": all(t["folder_recorded"] for t in turns),
            "turns": len(turns),
            "title": turns[0]["preview"],
            "latest_preview": turns[-1]["preview"],
            "status": turns[-1]["status"],
            "created_at": turns[0]["created_at"],
            "updated_at": turns[-1]["created_at"],
            "cost_usd": round(sum(costs), 4) if costs else None,
            "job_ids": [t["job_id"] for t in turns],
        })
    threads.sort(key=lambda t: t["updated_at"] or "", reverse=True)
    return threads


def folder_sections(threads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The thread list under folder headings: the folder with the newest activity first, and in each
    folder its threads newest activity first (``threads`` comes sorted that way)."""
    sections: dict[str, list[str]] = {}
    for thread in threads:
        sections.setdefault(thread["folder"], []).append(thread["thread_id"])
    return [{"folder": name, "thread_ids": ids} for name, ids in sections.items()]


def list_sections(threads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The thread list's headings: one per chat (conversation linking, conversations.py) and one per folder
    for threads from no known chat, the heading with the newest activity first (``threads`` comes sorted
    newest first). A chat's threads are listed oldest first, in the order the chat started them, and may
    span folders; a folder's threads newest first, as in :func:`folder_sections`."""
    sections: dict[tuple[str, str], dict[str, Any]] = {}
    for thread in threads:
        chat = thread.get("conversation_ref")
        key = ("conversation", chat) if chat else ("folder", thread["folder"])
        section = sections.get(key)
        if section is None:
            section = sections[key] = (
                {"kind": "conversation", "conversation_ref": chat, "thread_ids": [], "folders": []} if chat
                else {"kind": "folder", "folder": thread["folder"], "thread_ids": []})
        section["thread_ids"].append(thread["thread_id"])
        if chat:
            if thread["folder"] not in section["folders"]:
                section["folders"].append(thread["folder"])
            started = thread["created_at"] or ""
            if not section.get("started_at") or (started and started < section["started_at"]):
                section["started_at"] = thread["created_at"]
    by_id = {t["thread_id"]: t for t in threads}
    for section in sections.values():
        if section["kind"] == "conversation":
            section["thread_ids"].sort(key=lambda i: by_id[i]["created_at"] or "")
            section["folders"].sort()
    return list(sections.values())


def _turn_order(row: dict[str, Any]) -> tuple[int, str]:
    return (row["turn"] if row["turn"] is not None else 0, row["created_at"] or "")


def is_local_host(request: Request) -> bool:
    host = request.headers.get("host", "")
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    return name.lower() in _ALLOWED_HOSTS


def create_viewer_app(
    jobs_dir: Path | None,
    *,
    jobs_dir_for: Callable[[Request], Path | None] | None = None,
    extra_routes: list[Route] | None = None,
    boot: dict[str, Any] | None = None,
) -> Starlette:
    """The read-only jobs viewer. The control center adds routes and picks the jobs folder per request."""
    default_dir = Path(jobs_dir) if jobs_dir is not None else None
    resolve = jobs_dir_for or (lambda request: default_dir)
    page_boot = json.dumps(boot or {"mode": "viewer"}).replace("<", "\\u003c")

    def folder(request: Request) -> Path | Response:
        path = resolve(request)
        if path is None:
            return JSONResponse({"error": "no jobs folder"}, status_code=404)
        return path

    def guard(request: Request) -> Response | None:
        if not is_local_host(request):  # blocks DNS-rebinding style access
            return JSONResponse({"error": "forbidden host"}, status_code=403)
        return None

    async def index(request: Request) -> Response:
        if (bad := guard(request)) is not None:
            return bad
        page = PAGE.read_text(encoding="utf-8").replace("TASKWEAVE_BOOT_JSON", page_boot)
        return HTMLResponse(page, headers=_headers())

    async def page_script(request: Request) -> Response:
        if (bad := guard(request)) is not None:
            return bad
        return Response(PAGE_SCRIPT.read_text(encoding="utf-8"), media_type="text/javascript; charset=utf-8",
                        headers=_headers())

    async def static_script(request: Request) -> Response:
        """The pinned Mermaid bundle and the diagram frame's script, by fixed name only."""
        if (bad := guard(request)) is not None:
            return bad
        path = STATIC_SCRIPTS.get(request.path_params["name"])
        if path is None or not path.is_file():
            return JSONResponse({"error": "not found"}, status_code=404)
        return Response(path.read_bytes(), media_type="text/javascript; charset=utf-8", headers=_headers())

    async def diagram_frame(request: Request) -> Response:
        """The sandboxed page that draws Mermaid diagrams. It holds no job data, so it needs no token."""
        if (bad := guard(request)) is not None:
            return bad
        return HTMLResponse(DIAGRAM_FRAME_PAGE, headers={
            **_headers(), "Content-Security-Policy": DIAGRAM_FRAME_CSP,
        })

    async def list_jobs(request: Request) -> Response:
        if (bad := guard(request)) is not None:
            return bad
        jobs_dir = folder(request)
        if isinstance(jobs_dir, Response):
            return jobs_dir
        q = request.query_params.get("q", "").strip().lower()
        rows = []
        for d in job_dirs(jobs_dir):
            row = summarize(d)
            if q and not _matches(d, row, q):
                continue
            rows.append(row)
        rows.sort(key=lambda r: r["created_at"] or "", reverse=True)
        return JSONResponse({"jobs": rows, "count": len(rows), "jobs_dir": str(jobs_dir)}, headers=_headers())

    async def job_detail(request: Request) -> Response:
        if (bad := guard(request)) is not None:
            return bad
        jobs_dir = folder(request)
        if isinstance(jobs_dir, Response):
            return jobs_dir
        job_id = request.path_params["job_id"]
        if not JOB_ID_RE.fullmatch(job_id):
            return JSONResponse({"error": "invalid job id"}, status_code=400)
        d = jobs_dir / job_id
        if not d.is_dir():
            return JSONResponse({"error": "not found"}, status_code=404)
        return JSONResponse(job_detail_data(d), headers=_headers())

    async def job_artifact(request: Request) -> Response:
        if (bad := guard(request)) is not None:
            return bad
        jobs_dir = folder(request)
        if isinstance(jobs_dir, Response):
            return jobs_dir
        job_id, artifact_id = request.path_params["job_id"], request.path_params["artifact_id"]
        if not JOB_ID_RE.fullmatch(job_id) or not ARTIFACT_ID_RE.fullmatch(artifact_id):
            return JSONResponse({"error": "invalid id"}, status_code=400)
        d = jobs_dir / job_id
        if not d.is_dir():
            return JSONResponse({"error": "not found"}, status_code=404)
        status, body = artifact_text(d, artifact_id)
        return JSONResponse(body, status_code=status, headers=_headers())

    async def list_threads(request: Request) -> Response:
        if (bad := guard(request)) is not None:
            return bad
        jobs_dir = folder(request)
        if isinstance(jobs_dir, Response):
            return jobs_dir
        q = request.query_params.get("q", "").strip().lower()
        dirs = {d.name: d for d in job_dirs(jobs_dir)}
        rows = [summarize(d) for d in dirs.values()]
        threads = group_threads(rows)
        if q:  # a thread matches when any of its turns does
            hits = {r["job_id"] for r in rows if _matches(dirs[r["job_id"]], r, q)}
            threads = [t for t in threads if hits.intersection(t["job_ids"])]
        return JSONResponse(
            {"threads": threads, "count": len(threads), "folders": folder_sections(threads),
             "sections": list_sections(threads), "jobs_dir": str(jobs_dir)},
            headers=_headers(),
        )

    async def thread_detail(request: Request) -> Response:
        """Accepts a thread id, a job id (resolved to that job's thread), or an old thread id that Group or
        Split out left behind when its jobs now sit in one thread."""
        if (bad := guard(request)) is not None:
            return bad
        jobs_dir = folder(request)
        if isinstance(jobs_dir, Response):
            return jobs_dir
        ref = request.path_params["thread_id"]
        if not JOB_ID_RE.fullmatch(ref):
            return JSONResponse({"error": "invalid thread id"}, status_code=400)
        rows = [summarize(d) for d in job_dirs(jobs_dir)]
        focus = None
        members = [r for r in rows if r["thread_id"] == ref]
        if not members:
            job = next((r for r in rows if r["job_id"] == ref), None)
            if job is not None:
                focus = job["job_id"]
                members = [r for r in rows if r["thread_id"] == job["thread_id"]]
            else:
                now_in = {r["thread_id"] for r in rows if ref in r["former_thread_ids"]}
                if len(now_in) != 1:
                    return JSONResponse({"error": "not found"}, status_code=404)
                members = [r for r in rows if r["thread_id"] in now_in]
        thread = group_threads(members)[0]
        turns = [job_detail_data(jobs_dir / r["job_id"]) for r in sorted(members, key=_turn_order)]
        return JSONResponse({
            "thread": thread, "turns": turns, "focus_job": focus,
            "server_running": cancel_requests.server_running(jobs_dir),
        }, headers=_headers())

    return Starlette(routes=[
        Route("/", index, methods=["GET"]),
        Route("/page.js", page_script, methods=["GET"]),
        Route("/static/{name}", static_script, methods=["GET"]),
        Route("/diagram-frame", diagram_frame, methods=["GET"]),
        Route("/api/jobs", list_jobs, methods=["GET"]),
        Route("/api/jobs/{job_id}", job_detail, methods=["GET"]),
        Route("/api/jobs/{job_id}/artifacts/{artifact_id}", job_artifact, methods=["GET"]),
        Route("/api/threads", list_threads, methods=["GET"]),
        Route("/api/threads/{thread_id}", thread_detail, methods=["GET"]),
        *(extra_routes or []),
    ])


def _headers() -> dict[str, str]:
    return {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": (
            "default-src 'none'; style-src 'unsafe-inline'; "
            "script-src 'self'; connect-src 'self'; "
            # Diagrams only: the sandboxed renderer frame, and its output shown as an image from a blob URL.
            "img-src blob:; frame-src 'self'"
        ),
        "Referrer-Policy": "no-referrer",
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="taskweave-viewer",
        description="Read-only local viewer for TaskWeave job folders.",
    )
    p.add_argument("--jobs-dir", help=f"Jobs directory (default: ${ENV_JOBS_DIR} or the per-user data dir)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-open", action="store_true", help="do not open a browser window")
    args = p.parse_args(argv)

    if args.jobs_dir:
        jobs_dir = Path(args.jobs_dir).expanduser()
    else:
        try:
            jobs_dir = jobs_dir_override()
            if jobs_dir is None:
                jobs_dir, notices = resolve_default_jobs_dir()
                for notice in notices:
                    print(notice, file=sys.stderr)
        except ConfigError as exc:
            print(exc, file=sys.stderr)
            return 2
    if not jobs_dir.is_dir():
        print(f"Jobs directory does not exist: {jobs_dir}", file=sys.stderr)
        return 2
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Viewing {jobs_dir}\nOpen {url}  (Ctrl+C to stop)", file=sys.stderr)
    if not args.no_open:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    import uvicorn

    uvicorn.run(create_viewer_app(jobs_dir), host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
