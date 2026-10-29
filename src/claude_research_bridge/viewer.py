"""Read-only local web viewer for job folders: browse prompts, reports, stderr and metadata.

Reads both the bridge layout (metadata.json) and the original prototype layout (job.json).
Binds to loopback only and never writes to the jobs directory.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from .config import ENV_JOBS_DIR, ConfigError, jobs_dir_override, resolve_default_jobs_dir

JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
MAX_FILE_BYTES = 2_000_000
META_NAMES = ("metadata.json", "job.json")
TEXT_FILES = ("prompt.txt", "stdout.txt", "stderr.txt", "report.txt")
PAGE = Path(__file__).with_name("viewer_page.html")
_ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}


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
    """Claude's JSON envelope -> (report text, envelope). Falls back to raw stdout."""
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, ValueError):
        return stdout, None
    if isinstance(payload, dict) and payload.get("type") == "result":
        result = payload.get("result")
        return (result if isinstance(result, str) else ""), payload
    return stdout, None


def prompt_preview(prompt: str, limit: int = 160) -> str:
    marker = "USER TASK:"
    body = prompt.split(marker, 1)[1] if marker in prompt else prompt
    for line in body.splitlines():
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


def summarize(job_dir: Path) -> dict[str, Any]:
    meta, meta_name = _meta(job_dir)
    prompt, _, prompt_size = _read(job_dir / "prompt.txt")
    _, _, out_size = _read(job_dir / "stdout.txt")
    _, _, err_size = _read(job_dir / "stderr.txt")
    created = meta.get("created_at")
    if not created:
        try:
            created = datetime.fromtimestamp(job_dir.stat().st_mtime, timezone.utc).isoformat()
        except OSError:
            created = None
    return {
        "job_id": job_dir.name,
        "status": meta.get("status") or "unknown",
        "reason": meta.get("reason"),
        "created_at": created,
        "started_at": meta.get("started_at"),
        "finished_at": meta.get("finished_at"),
        "mode": meta.get("permission_mode") or meta.get("mode"),
        "return_code": meta.get("return_code"),
        "models": _models(meta),
        "cost_usd": _cost(meta, None),
        "preview": prompt_preview(prompt),
        "prompt_bytes": prompt_size,
        "stdout_bytes": out_size,
        "stderr_bytes": err_size,
        "layout": meta_name,
    }


def create_viewer_app(jobs_dir: Path) -> Starlette:
    jobs_dir = Path(jobs_dir)

    def host_ok(request: Request) -> bool:
        host = request.headers.get("host", "")
        name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
        return name.lower() in _ALLOWED_HOSTS

    def guard(request: Request) -> Response | None:
        if not host_ok(request):  # blocks DNS-rebinding style access
            return JSONResponse({"error": "forbidden host"}, status_code=403)
        return None

    async def index(request: Request) -> Response:
        if (bad := guard(request)) is not None:
            return bad
        return HTMLResponse(PAGE.read_text(encoding="utf-8"), headers=_headers())

    async def list_jobs(request: Request) -> Response:
        if (bad := guard(request)) is not None:
            return bad
        q = request.query_params.get("q", "").strip().lower()
        rows = []
        for d in job_dirs(jobs_dir):
            row = summarize(d)
            if q:
                haystack = " ".join(
                    [row["job_id"], row["status"], row["preview"]]
                    + [_read(d / n)[0].lower() for n in TEXT_FILES]
                ).lower()
                if q not in haystack:
                    continue
            rows.append(row)
        rows.sort(key=lambda r: r["created_at"] or "", reverse=True)
        return JSONResponse({"jobs": rows, "count": len(rows), "jobs_dir": str(jobs_dir)}, headers=_headers())

    async def job_detail(request: Request) -> Response:
        if (bad := guard(request)) is not None:
            return bad
        job_id = request.path_params["job_id"]
        if not JOB_ID_RE.fullmatch(job_id):
            return JSONResponse({"error": "invalid job id"}, status_code=400)
        d = jobs_dir / job_id
        if not d.is_dir():
            return JSONResponse({"error": "not found"}, status_code=404)
        meta, meta_name = _meta(d)
        files: dict[str, Any] = {}
        for name in TEXT_FILES:
            text, truncated, size = _read(d / name)
            if (d / name).exists():
                files[name] = {"text": text, "truncated": truncated, "size": size}
        if meta_name:
            raw, truncated, size = _read(d / meta_name)
            files[meta_name] = {"text": raw, "truncated": truncated, "size": size}
        stdout = files.get("stdout.txt", {}).get("text", "")
        report, envelope = extract_report(stdout)
        if not report and "report.txt" in files:
            report = files["report.txt"]["text"]
        summary = summarize(d)
        summary["cost_usd"] = _cost(meta, envelope)
        return JSONResponse(
            {"summary": summary, "meta": meta, "files": files, "report": report,
             "envelope_ok": envelope is not None,
             "prompt": files.get("prompt.txt", {}).get("text", "")},
            headers=_headers(),
        )

    return Starlette(routes=[
        Route("/", index, methods=["GET"]),
        Route("/api/jobs", list_jobs, methods=["GET"]),
        Route("/api/jobs/{job_id}", job_detail, methods=["GET"]),
    ])


def _headers() -> dict[str, str]:
    return {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'",
        "Referrer-Policy": "no-referrer",
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="claude-research-bridge-viewer",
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
