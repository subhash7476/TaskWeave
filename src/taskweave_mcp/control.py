"""TaskWeave control center: one local page for jobs, settings and health.

``taskweave-control`` serves the jobs viewer plus a Settings section that edits the profile
settings file (see settings.py) and a Health section that checks a setup (see health.py). It
listens on loopback only. Unlike the viewer it can write and run the Claude CLI, so every write
and every health check must carry the per-run token embedded in the page and come from the
page's own origin, and writes must be JSON; the viewer's Host check applies to everything. It
never shows or stores the HTTP auth token.

It also takes the files for jobs that wait for an upload (``wait_for_files``, see uploads.py):
``GET /api/uploads`` lists them across the jobs folders it knows (and marks the page as open),
``POST /api/jobs/{id}/files`` saves them once, and ``GET /api/presence`` tells the server whether
a page is open.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import sys
import threading
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import (
    cancel_requests,
    claude_desktop,
    control_process,
    guides,
    health,
    onboarding,
    settings,
    stream_output,
    thread_moves,
    tunnel_checks,
    tunnel_setup,
    uploads,
    verified_manifest,
)
from .attachments import AttachmentError, AttachmentStore, coerce_requests
from .config import (
    EFFORTS,
    ENV_CLAUDE_BIN,
    ENV_JOBS_DIR,
    ENV_WORKSPACE,
    ConfigError,
    jobs_dir_override,
    resolve_default_jobs_dir,
)
from .pathing import is_link_like, is_safe_regular_file
from .permissions import MODES
from .providers import catalog
from .tool_names import TOOL_NAMES
from .viewer import (
    ARTIFACT_ID_RE,
    JOB_ID_RE,
    _headers,
    _meta,
    _read,
    artifact_download,
    artifacts_zip,
    content_disposition,
    create_viewer_app,
    export_data,
    is_local_host,
    prompt_preview,
    user_task,
)

TOKEN_HEADER = "X-TaskWeave-Token"
MAX_BODY_BYTES = 64_000


def _json(body: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=_headers())


def create_control_app(
    settings_file: Path, default_jobs_dir: Path | None, *, token: str | None = None,
    windows: bool | None = None,
):
    settings_file = Path(settings_file)
    token = token or secrets.token_urlsafe(32)

    def profiles_or_error() -> tuple[dict[str, dict[str, Any]], str | None]:
        try:
            return settings.read_profiles(settings_file), None
        except settings.SettingsError as exc:
            return {}, str(exc)

    def jobs_dir_for(request: Request) -> Path | None:
        name = request.query_params.get("profile")
        if not name:
            return default_jobs_dir
        values = profiles_or_error()[0].get(name)
        if values is None:
            return None
        path = settings.jobs_dir_for(values)
        if path is not None:
            return path
        try:
            return resolve_default_jobs_dir()[0]
        except ConfigError:
            return None

    def read_guard(request: Request) -> Response | None:
        if not is_local_host(request):
            return _json({"error": "forbidden host"}, 403)
        return None

    def token_guard(request: Request) -> Response | None:
        if (bad := read_guard(request)) is not None:
            return bad
        sent = request.headers.get(TOKEN_HEADER, "")
        if not hmac.compare_digest(sent.encode(), token.encode()):
            return _json({"error": "missing or wrong control token; reload the page"}, 403)
        origin = request.headers.get("origin")
        if origin is not None and origin != f"http://{request.headers.get('host', '')}":
            return _json({"error": "forbidden origin"}, 403)
        return None

    def write_guard(request: Request) -> Response | None:
        if (bad := token_guard(request)) is not None:
            return bad
        if request.method != "DELETE" and not request.headers.get("content-type", "").startswith("application/json"):
            return _json({"error": "expected application/json"}, 415)
        return None

    def profile_name(request: Request) -> str | None:
        name = request.path_params["name"]
        return name if settings.PROFILE_NAME_RE.fullmatch(name) else None

    def prefill(profiles: dict[str, dict[str, Any]]) -> dict[str, str]:
        """The wizard's starting values: the installer's starter profile when there is one."""
        starter = profiles.get(onboarding.STARTER_PROFILE)
        if not starter:
            return {}
        env = settings.profile_env(starter)
        found = {
            "workspace": env.get(ENV_WORKSPACE), "jobs_dir": env.get(ENV_JOBS_DIR),
            "claude_bin": env.get(ENV_CLAUDE_BIN),
        }
        return {key: value for key, value in found.items() if value}

    def overview(profiles: dict[str, dict[str, Any]], error: str | None) -> dict[str, Any]:
        return {
            "path": str(settings_file),
            "exists": settings_file.exists(),
            "error": error,
            "profiles": profiles,
            "launch": {name: settings.launch_command(name, settings_file) for name in profiles},
            "fields": [f.as_dict() for f in settings.fields()],
            "providers": [{"id": pid, "name": catalog.display_name(pid)} for pid in catalog.ids()],
            "efforts": list(EFFORTS),
            "modes": list(MODES),
            "model_suggestions": [{"id": m, "label": label} for m, label in settings.MODEL_SUGGESTIONS],
            "default_jobs_dir": str(default_jobs_dir) if default_jobs_dir else None,
            "onboarding": {**onboarding.suggestions(), "prefill": prefill(profiles)},
        }

    async def get_settings(request: Request) -> Response:
        if (bad := read_guard(request)) is not None:
            return bad
        return _json(overview(*profiles_or_error()))

    async def list_guides(request: Request) -> Response:
        if (bad := read_guard(request)) is not None:
            return bad
        return _json(guides.catalog())

    async def get_guide(request: Request) -> Response:
        if (bad := read_guard(request)) is not None:
            return bad
        guide = guides.read_guide(request.path_params["slug"])
        return _json(guide) if guide else _json({"error": "unknown guide"}, 404)

    async def save_profile(request: Request) -> Response:
        if (bad := write_guard(request)) is not None:
            return bad
        name = profile_name(request)
        if name is None:
            return _json({"error": "Profile names use letters, digits, - and _ (up to 40)."}, 400)
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            return _json({"error": "request too large"}, 413)
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return _json({"error": "invalid JSON"}, 400)
        raw = payload.get("values") if isinstance(payload, dict) else None
        if not isinstance(raw, dict):
            return _json({"error": "expected {\"values\": {...}}"}, 400)
        values, errors = settings.normalize_profile(raw)
        if not errors:
            errors = settings.validate_profile(values)
        if errors:
            return _json({"error": "Fix the highlighted settings.", "errors": errors}, 422)
        profiles, error = profiles_or_error()
        if error:
            return _json({"error": error + " Fix or remove the file before saving here."}, 409)
        before = profiles.get(name, {})
        profiles[name] = values
        try:
            settings.write_profiles(settings_file, profiles)
        except OSError as exc:
            return _json({"error": f"Could not write {settings_file} ({exc.strerror or type(exc).__name__})."}, 500)
        restart = [
            f.label for f in settings.fields()
            if f.restart and before.get(f.key) != values.get(f.key)
        ] if before else []
        return _json({
            "saved": name, "created": not before, "restart_needed": restart,
            **overview(profiles, None),
        })

    async def delete_profile(request: Request) -> Response:
        if (bad := write_guard(request)) is not None:
            return bad
        name = profile_name(request)
        profiles, error = profiles_or_error()
        if error:
            return _json({"error": error}, 409)
        if name is None or name not in profiles:
            return _json({"error": "not found"}, 404)
        del profiles[name]
        try:
            settings.write_profiles(settings_file, profiles)
        except OSError as exc:
            return _json({"error": f"Could not write {settings_file} ({exc.strerror or type(exc).__name__})."}, 500)
        return _json({"deleted": name, **overview(profiles, None)})

    async def get_health(request: Request) -> Response:
        if (bad := token_guard(request)) is not None:
            return bad
        name = request.query_params.get("profile")
        support = request.query_params.get("support") == "1"  # Copy diagnostics (item 4.1)

        def with_support(report: dict, target: str) -> dict:
            if support:
                from . import diagnostics

                report["support_text"] = diagnostics.support_report(report, target=target)
            return report

        if not name:
            report = await run_in_threadpool(
                health.run_checks, os.environ, kind="environment", jobs_dir=default_jobs_dir)
            return _json({"target": {"kind": "environment", "name": None}, **with_support(report, "environment")})
        profiles, error = profiles_or_error()
        if error:
            return _json({"error": error}, 409)
        if name not in profiles:
            return _json({"error": "not found"}, 404)
        report = await run_in_threadpool(
            health.run_checks, settings.profile_env(profiles[name]), kind="profile",
            jobs_dir=jobs_dir_for(request), settings_file=settings_file)
        return _json({"target": {"kind": "profile", "name": name}, **with_support(report, f"profile {name}")})

    async def cancel_job(request: Request) -> Response:
        """Ask the running TaskWeave server to cancel a waiting, queued or running job (see cancel_requests)."""
        if (bad := write_guard(request)) is not None:
            return bad
        job_id = request.path_params["job_id"]
        if not JOB_ID_RE.fullmatch(job_id):
            return _json({"error": "invalid job id"}, 400)
        jobs_dir = jobs_dir_for(request)
        job_dir = jobs_dir / job_id if jobs_dir is not None else None
        if job_dir is None or not job_dir.is_dir():
            return _json({"error": "not found"}, 404)
        status = _meta(job_dir)[0].get("status")
        if status not in ("waiting_for_files", "queued", "running"):
            return _json({"error": "This job has already finished."}, 409)
        try:
            written = await run_in_threadpool(cancel_requests.write_request, jobs_dir, job_id)
        except OSError as exc:
            return _json({"error": f"Could not record the request ({type(exc).__name__})."}, 500)
        if not written:
            return _json({"error": "not found"}, 404)
        return _json({"requested": True, "server_running": cancel_requests.server_running(jobs_dir)})

    # ---- Group and Split out (see thread_moves.py) ----
    # The page previews a move from the metadata on disk, then asks for it; the running server checks it
    # again against its own state and applies it, like a cancel. Nothing here writes metadata.json.

    def move_selection(jobs: dict[str, dict[str, Any]], payload: dict[str, Any]
                       ) -> tuple[str, list[tuple[str, str | None]]] | Response:
        action = payload.get("action")
        try:
            if action == thread_moves.GROUP:
                ids = payload.get("thread_ids")
                if (not isinstance(ids, list) or not 2 <= len(ids) <= thread_moves.MAX_JOBS
                        or not all(isinstance(i, str) and JOB_ID_RE.fullmatch(i) for i in ids)):
                    return _json({"error": "Pick at least two threads."}, 400)
                return action, thread_moves.select_threads(jobs, ids)
            if action == thread_moves.SPLIT:
                job_id = payload.get("job_id")
                if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
                    return _json({"error": "invalid job id"}, 400)
                return action, thread_moves.select_job(jobs, job_id)
        except KeyError:
            return _json({"error": "A picked thread or job no longer exists, or comes from the original prototype "
                                   "layout (job.json), which no server loads, so it cannot move."}, 404)
        return _json({"error": "unknown action"}, 400)

    def move_preview(jobs_dir: Path, plan: thread_moves.Plan) -> dict[str, Any]:
        body = plan.public()
        for thread in body["threads"]:
            if thread["new"]:
                thread["thread_id"] = None  # the server picks the new thread's ID when it applies the move
            for turn in thread["turns"]:
                turn["preview"] = prompt_preview(_read(jobs_dir / turn["job_id"] / "prompt.txt")[0])
        body["server_running"] = cancel_requests.server_running(jobs_dir)
        return body

    async def planned_move(request: Request) -> tuple[Path, dict[str, Any], str, list, thread_moves.Plan] | Response:
        if (bad := write_guard(request)) is not None:
            return bad
        payload = await json_body(request)
        if isinstance(payload, Response):
            return payload
        jobs_dir = jobs_dir_for(request)
        if jobs_dir is None or not jobs_dir.is_dir():
            return _json({"error": "no jobs folder"}, 404)
        jobs = await run_in_threadpool(thread_moves.read_jobs, jobs_dir)
        chosen = move_selection(jobs, payload)
        if isinstance(chosen, Response):
            return chosen
        action, selection = chosen
        return jobs_dir, payload, action, selection, thread_moves.plan(action, selection, jobs)

    async def thread_move_preview(request: Request) -> Response:
        """What Group or Split out would make of the picked threads or job; nothing is written."""
        planned = await planned_move(request)
        if isinstance(planned, Response):
            return planned
        jobs_dir, _, _, _, plan = planned
        return _json(move_preview(jobs_dir, plan))

    async def thread_move_apply(request: Request) -> Response:
        """Ask the server to apply the move the page previewed. Refused when the threads changed since."""
        planned = await planned_move(request)
        if isinstance(planned, Response):
            return planned
        jobs_dir, payload, action, selection, plan = planned
        sent = payload.get("selection")
        if not isinstance(sent, list) or not all(isinstance(i, dict) for i in sent):
            return _json({"error": "missing the previewed selection"}, 400)
        if {(i.get("job_id"), i.get("thread_id")) for i in sent} != set(selection) or len(sent) != len(selection):
            return _json({"error": "The threads changed since the preview. Check the new preview.",
                          "preview": move_preview(jobs_dir, plan)}, 409)
        if plan.problems:
            return _json({"error": plan.problems[0], "preview": move_preview(jobs_dir, plan)}, 409)
        try:
            request_id = await run_in_threadpool(thread_moves.write_request, jobs_dir, action, selection)
        except OSError as exc:
            return _json({"error": f"Could not record the request ({type(exc).__name__})."}, 500)
        if request_id is None:
            return _json({"error": "The jobs folder's thread-requests folder is not a plain folder."}, 500)
        return _json({"requested": True, "request_id": request_id,
                      "server_running": cancel_requests.server_running(jobs_dir)})

    async def thread_move_state(request: Request) -> Response:
        if (bad := token_guard(request)) is not None:
            return bad
        request_id = request.path_params["request_id"]
        if not JOB_ID_RE.fullmatch(request_id):
            return _json({"error": "invalid request id"}, 400)
        jobs_dir = jobs_dir_for(request)
        if jobs_dir is None:
            return _json({"error": "no jobs folder"}, 404)
        state = await run_in_threadpool(thread_moves.request_state, jobs_dir, request_id)
        return _json({**state, "server_running": cancel_requests.server_running(jobs_dir)})

    # ---- jobs that wait for files (see uploads.py) ----
    upload_lock = threading.Lock()
    page_seen: dict[str, float] = {}

    def upload_dirs() -> list[tuple[str, Path]]:
        """(profile name or "", jobs folder) for the default folder and every profile's, without duplicates."""
        found: list[tuple[str, Path]] = []
        seen: set[str] = set()

        def add(name: str, path: Path | None) -> None:
            if path is None:
                return
            try:
                key = os.path.normcase(str(Path(path).resolve()))
            except OSError:
                return
            if key not in seen:
                seen.add(key)
                found.append((name, Path(path)))

        add("", default_jobs_dir)
        for name, values in sorted(profiles_or_error()[0].items()):
            path = settings.jobs_dir_for(values)
            if path is None:
                try:
                    path = resolve_default_jobs_dir()[0]
                except ConfigError:
                    path = None
            add(name, path)
        return found

    def waiting_rows() -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for name, jobs_dir in upload_dirs():
            running = cancel_requests.server_running(jobs_dir)
            for job_dir in uploads.job_dirs(jobs_dir):
                meta = uploads.waiting_meta(job_dir)
                if meta is None or uploads.expired(meta):
                    continue
                prompt, _, _ = _read(job_dir / "prompt.txt")
                rows.append({
                    "job_id": job_dir.name, "profile": name,
                    "created_at": meta.get("created_at"), "upload_deadline": meta.get("upload_deadline"),
                    "preview": prompt_preview(user_task(prompt)),
                    "limits": uploads.UploadLimits.from_record(meta.get("upload_limits")).as_dict(),
                    "server_running": running,
                })
        rows.sort(key=lambda r: r["created_at"] or "")
        return rows

    async def list_uploads(request: Request) -> Response:
        """Jobs waiting for files, across the jobs folders this control center knows. Polling it marks the page open."""
        if (bad := read_guard(request)) is not None:
            return bad
        page_seen["at"] = time.monotonic()
        return _json({"waiting": await run_in_threadpool(waiting_rows)})

    async def presence(request: Request) -> Response:
        """How long ago a page last polled, so the server knows whether to open one (see uploads.open_page)."""
        if (bad := read_guard(request)) is not None:
            return bad
        at = page_seen.get("at")
        return _json({"page_seen_seconds_ago": None if at is None else round(time.monotonic() - at, 1)})

    async def upload_files(request: Request) -> Response:
        """Save the files for a job that waits for them, once; the server then starts the job."""
        if (bad := write_guard(request)) is not None:
            return bad
        job_id = request.path_params["job_id"]
        if not JOB_ID_RE.fullmatch(job_id):
            return _json({"error": "invalid job id"}, 400)
        jobs_dir = jobs_dir_for(request)
        job_dir = jobs_dir / job_id if jobs_dir is not None else None
        if job_dir is None or is_link_like(job_dir) or not job_dir.is_dir():
            return _json({"error": "not found"}, 404)
        meta = uploads.waiting_meta(job_dir)
        if meta is None:
            return _json({"error": "This job is not waiting for files: it has started, finished or already "
                                   "received its files."}, 409)
        if uploads.expired(meta):
            return _json({"error": "The wait for this job's files is over; ask for the task again."}, 409)
        limits = uploads.UploadLimits.from_record(meta.get("upload_limits"))
        cap = limits.max_body_bytes()
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > cap):
            return _json({"error": "The files are larger than this job accepts."}, 413)
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > cap:
                return _json({"error": "The files are larger than this job accepts."}, 413)
        try:
            payload = json.loads(bytes(body))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return _json({"error": "invalid JSON"}, 400)
        files = payload.get("files") if isinstance(payload, dict) else None
        if not isinstance(files, list):
            return _json({"error": "expected {\"files\": [...]}"}, 400)

        def save() -> list[dict[str, Any]]:
            with upload_lock:
                if uploads.waiting_meta(job_dir) is None:
                    raise uploads.UploadRefused("This job is not waiting for files any more.")
                store = AttachmentStore(limits)
                validated = store.validate_inputs(coerce_requests(files))
                if not validated:
                    raise AttachmentError("Choose at least one file.")
                saved = store.stage(job_dir, validated)
                try:
                    uploads.write_ready(job_dir, len(saved))
                except OSError:
                    uploads.unstage(job_dir, saved)
                    raise
                return [{"filename": s["filename"], "stored_name": s["stored_name"],
                         "media_type": s["media_type"], "size_bytes": s["size_bytes"]} for s in saved]

        try:
            saved = await run_in_threadpool(save)
        except uploads.UploadRefused as exc:
            return _json({"error": str(exc)}, 409)
        except AttachmentError as exc:
            status = 409 if "already added" in str(exc) else 422
            return _json({"error": str(exc)}, status)
        except OSError as exc:
            return _json({"error": f"Could not save the files ({type(exc).__name__})."}, 500)
        return _json({"saved": saved, "server_running": cancel_requests.server_running(jobs_dir)})

    async def live_job(request: Request) -> Response:
        """New assistant text and tool names of a streamed job since a byte offset (see stream_output)."""
        if (bad := read_guard(request)) is not None:
            return bad
        job_id = request.path_params["job_id"]
        if not JOB_ID_RE.fullmatch(job_id):
            return _json({"error": "invalid job id"}, 400)
        jobs_dir = jobs_dir_for(request)
        job_dir = jobs_dir / job_id if jobs_dir is not None else None
        if job_dir is None or not job_dir.is_dir() or is_link_like(job_dir):
            return _json({"error": "not found"}, 404)
        try:
            after = int(request.query_params.get("after", "0"))
        except ValueError:
            return _json({"error": "after must be a number"}, 400)
        meta = _meta(job_dir)[0]
        path = job_dir / "stdout.txt"
        if not meta.get("stream_output") or not is_safe_regular_file(path, job_dir):
            return _json({"streaming": False, "status": meta.get("status"), "items": [], "next": 0})
        body = await run_in_threadpool(stream_output.tail, path, after)
        return _json({"streaming": True, "status": meta.get("status"), **body})

    def artifact_job_dir(request: Request) -> Path | Response:
        job_id = request.path_params["job_id"]
        if not JOB_ID_RE.fullmatch(job_id):
            return _json({"error": "invalid id"}, 400)
        jobs_dir = jobs_dir_for(request)
        job_dir = jobs_dir / job_id if jobs_dir is not None else None
        if job_dir is None or not job_dir.is_dir() or is_link_like(job_dir):
            return _json({"error": "not found"}, 404)
        return job_dir

    async def download_artifact(request: Request) -> Response:
        """One artifact's bytes as a download under its own file name. Never rendered (octet-stream,
        attachment), and the response carries no host path."""
        if (bad := token_guard(request)) is not None:
            return bad
        if not ARTIFACT_ID_RE.fullmatch(request.path_params["artifact_id"]):
            return _json({"error": "invalid id"}, 400)
        job_dir = artifact_job_dir(request)
        if isinstance(job_dir, Response):
            return job_dir
        found = artifact_download(job_dir, request.path_params["artifact_id"])
        if found is None:
            return _json({"error": "not found"}, 404)
        path, name = found
        body = await run_in_threadpool(path.read_bytes)
        return Response(body, media_type="application/octet-stream",
                        headers={**_headers(), "Content-Disposition": content_disposition(name)})

    async def download_all_artifacts(request: Request) -> Response:
        """All of a job's artifacts as one zip (file names only inside, no folders or host paths)."""
        if (bad := token_guard(request)) is not None:
            return bad
        job_dir = artifact_job_dir(request)
        if isinstance(job_dir, Response):
            return job_dir
        try:
            body = await run_in_threadpool(artifacts_zip, job_dir)
        except ValueError:
            message = "These artifacts are too large to download as one zip; download them one by one."
            return _json({"error": message}, 413)
        if body is None:
            return _json({"error": "not found"}, 404)
        name = f"taskweave-{job_dir.name[:8]}-artifacts.zip"
        return Response(body, media_type="application/zip",
                        headers={**_headers(), "Content-Disposition": content_disposition(name)})

    async def job_export(request: Request) -> Response:
        """The redacted report and artifact texts for "Export as HTML" (viewer.export_data). The page builds the
        file itself, because only the browser can draw the diagrams."""
        if (bad := token_guard(request)) is not None:
            return bad
        job_dir = artifact_job_dir(request)
        if isinstance(job_dir, Response):
            return job_dir
        return _json(await run_in_threadpool(export_data, job_dir))

    test_runner = onboarding.TestRunner()

    async def candidate(request: Request) -> tuple[dict[str, Any] | None, Response | None]:
        """The wizard's profile values from a JSON body, validated like a saved profile."""
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            return None, _json({"error": "request too large"}, 413)
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return None, _json({"error": "invalid JSON"}, 400)
        raw = payload.get("values") if isinstance(payload, dict) else None
        if not isinstance(raw, dict):
            return None, _json({"error": "expected {\"values\": {...}}"}, 400)
        values, errors = settings.normalize_profile(raw)
        if not errors:
            errors = settings.validate_profile(values)
        if errors:
            return None, _json({"error": "Fix the highlighted settings.", "errors": errors}, 422)
        return values, None

    async def onboarding_folders(request: Request) -> Response:
        if (bad := token_guard(request)) is not None:
            return bad
        try:
            return _json(await run_in_threadpool(onboarding.list_folders, request.query_params.get("path")))
        except onboarding.OnboardingError as exc:
            return _json({"error": str(exc)}, 400)

    async def onboarding_create_folder(request: Request) -> Response:
        if (bad := write_guard(request)) is not None:
            return bad
        try:
            payload = json.loads(await request.body())
        except json.JSONDecodeError:
            return _json({"error": "invalid JSON"}, 400)
        path = payload.get("path") if isinstance(payload, dict) else None
        if not isinstance(path, str) or not path.strip() or len(path) > 1000:
            return _json({"error": "expected {\"path\": \"...\"}"}, 400)
        try:
            return _json({"path": await run_in_threadpool(onboarding.create_folder, path.strip())})
        except onboarding.OnboardingError as exc:
            return _json({"error": str(exc)}, 400)

    async def onboarding_check(request: Request) -> Response:
        """Health checks for values that are not saved yet (the wizard's Checks step)."""
        if (bad := write_guard(request)) is not None:
            return bad
        values, bad = await candidate(request)
        if bad is not None:
            return bad
        report = await run_in_threadpool(
            health.run_checks, settings.profile_env(values), kind="profile",
            jobs_dir=settings.jobs_dir_for(values) or default_jobs_dir)
        return _json({"target": {"kind": "profile", "name": None}, **report})

    async def onboarding_start_test(request: Request) -> Response:
        if (bad := write_guard(request)) is not None:
            return bad
        values, bad = await candidate(request)
        if bad is not None:
            return bad
        jobs_dir = settings.jobs_dir_for(values) or default_jobs_dir
        workspace = settings.profile_env(values).get(ENV_WORKSPACE)
        if jobs_dir is None or not workspace:
            return _json({"error": "Choose a workspace and a jobs folder first."}, 422)
        if not test_runner.start(workspace, str(jobs_dir), values.get("claude_bin")):
            return _json({"error": "A test is already running."}, 409)
        return _json({"started": True}, 202)

    async def onboarding_test_state(request: Request) -> Response:
        if (bad := token_guard(request)) is not None:
            return bad
        return _json(test_runner.snapshot())

    # ---- Connect (ChatGPT through the OpenAI tunnel client): the machine side only, Windows only ----
    is_windows = (os.name == "nt") if windows is None else windows
    connect_lock = threading.Lock()

    def taskweave_exe() -> str | None:
        exe = onboarding.suggestions()["taskweave_command"]
        return exe if Path(exe).is_absolute() and Path(exe).is_file() else None

    def connect_folder(raw: object) -> Path | None:
        if raw is None or raw == "":
            return tunnel_setup.default_folder(taskweave_exe())
        if not isinstance(raw, str) or len(raw) > 1000 or not Path(raw).expanduser().is_absolute():
            return None
        return Path(raw).expanduser()

    async def json_body(request: Request) -> dict[str, Any] | Response:
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            return _json({"error": "request too large"}, 413)
        try:
            payload = json.loads(body) if body else {}
        except json.JSONDecodeError:
            return _json({"error": "invalid JSON"}, 400)
        return payload if isinstance(payload, dict) else _json({"error": "expected a JSON object"}, 400)

    def windows_only() -> Response | None:
        if is_windows:
            return None
        return _json({"error": "This step is only available on Windows. See the README for other systems."}, 400)

    async def connect_state(request: Request) -> Response:
        if (bad := token_guard(request)) is not None:
            return bad
        folder = connect_folder(request.query_params.get("folder"))
        exe = taskweave_exe()
        profile = tunnel_setup.DEFAULT_PROFILE
        existing = tunnel_checks.read_profile(tunnel_setup.profile_dir_for(folder), profile) if folder else None
        return _json({
            "windows": is_windows, "taskweave_exe": exe is not None, "folder": str(folder) if folder else None,
            "launcher_name": tunnel_setup.LAUNCHER_NAME,
            "launcher_exists": bool(folder and (folder / tunnel_setup.LAUNCHER_NAME).is_file()),
            "tunnel_profile": ({"name": profile, "port": existing["port"], "tunnel_id": existing["tunnel_id"],
                                "key_reference": existing["api_key"]} if existing else None),
            "start_script_exists": bool(folder and (folder / tunnel_setup.START_PS1).is_file()),
            "profiles": sorted(profiles_or_error()[0]), "tools": list(TOOL_NAMES),
            "manifest": verified_manifest.summary(),
        })

    async def connect_launcher(request: Request) -> Response:
        """Generate (and, unless ``preview``, write) taskweave-stdio.cmd from a saved profile."""
        if (bad := write_guard(request)) is not None or (bad := windows_only()) is not None:
            return bad
        payload = await json_body(request)
        if isinstance(payload, Response):
            return payload
        profiles, error = profiles_or_error()
        name = payload.get("profile")
        if error or not isinstance(name, str) or name not in profiles:
            return _json({"error": error or "Choose a saved profile first."}, 422)
        folder = connect_folder(payload.get("folder"))
        exe = taskweave_exe()
        if folder is None:
            return _json({"error": "Use a full folder path."}, 400)
        if exe is None:
            return _json({"error": "The taskweave command was not found next to this control center."}, 422)
        values, env = profiles[name], settings.profile_env(profiles[name])
        local = os.environ.get("LOCALAPPDATA")
        try:
            text = tunnel_setup.launcher_text(
                taskweave_exe=exe, workspace=env.get(ENV_WORKSPACE), jobs_dir=env.get(ENV_JOBS_DIR),
                claude_bin=env.get(ENV_CLAUDE_BIN),
                data_dirs=env.get("TASKWEAVE_DATA_DIRS"), folders=env.get("TASKWEAVE_FOLDERS"),
                folder_groups=env.get("TASKWEAVE_FOLDER_GROUPS"),
                max_permission_mode=values.get("max_permission_mode") or "read_only",
                default_permission_mode=env.get("TASKWEAVE_DEFAULT_PERMISSION_MODE"),
                default_folder=env.get("TASKWEAVE_DEFAULT_FOLDER"),
                folder_routing=env.get("TASKWEAVE_FOLDER_ROUTING"),
                max_concurrent=values.get("max_concurrent") or 1,
                timeout_seconds=values.get("job_timeout_seconds") or 1800,
                profile=name, config_path=str(settings_file),
                variant="profile" if payload.get("variant") == "profile" else "variables",
                local_appdata=local,
            )
        except tunnel_setup.LauncherError as exc:
            return _json({"error": str(exc)}, 422)
        path = folder / tunnel_setup.LAUNCHER_NAME
        warnings = []
        jobs = env.get(ENV_JOBS_DIR)
        if local and jobs and tunnel_setup.is_inside(jobs, local):
            warnings.append("The jobs folder is under %LOCALAPPDATA%. A tunnel client started from the Microsoft "
                            "Store version of PowerShell cannot see files there; choose another folder.")
        if local and tunnel_setup.is_inside(str(settings_file), local) and payload.get("variant") != "profile":
            warnings.append("The settings file is under %LOCALAPPDATA%. A tunnel client started from the Microsoft "
                            "Store version of PowerShell cannot see it; the launcher then uses its own copies of the "
                            "folder settings, so write it again after changing folders. Health shows which settings "
                            "file the running server reads.")
        try:
            command = tunnel_setup.tunnel_command(str(path))
        except tunnel_setup.LauncherError as exc:
            return _json({"error": str(exc)}, 422)
        out = {"text": text, "path": str(path), "tunnel_command": command, "warnings": warnings,
               "exists": path.exists()}
        if payload.get("preview") is True:
            return _json({**out, "written": False})
        try:
            _, replaced = await run_in_threadpool(
                tunnel_setup.write_launcher, folder, text, overwrite=payload.get("overwrite") is True)
        except FileExistsError:
            return _json({**out, "written": False, "error": "A launcher is already there. Replace it?"}, 409)
        except tunnel_setup.LauncherError as exc:
            return _json({"error": str(exc)}, 422)
        return _json({**out, "written": True, "replaced": replaced, "exists": True})

    async def connect_prove(request: Request) -> Response:
        """Start the launcher the way the tunnel client will and require exactly two MCP replies."""
        if (bad := write_guard(request)) is not None or (bad := windows_only()) is not None:
            return bad
        payload = await json_body(request)
        if isinstance(payload, Response):
            return payload
        folder = connect_folder(payload.get("folder"))
        launcher = folder / tunnel_setup.LAUNCHER_NAME if folder else None
        if launcher is None or not launcher.is_file() or is_link_like(launcher):
            return _json({"error": "Write the launcher first."}, 422)
        if not connect_lock.acquire(blocking=False):
            return _json({"error": "Another check is still running."}, 409)
        try:
            path = str(launcher).replace("\\", "/")
            argv = ["cmd.exe", "/d", "/c", path, "--setup-check"]
            result = await run_in_threadpool(
                tunnel_checks.prove_launcher, argv, log_path=folder / tunnel_setup.LOG_NAME, hide=[str(folder)])
        finally:
            connect_lock.release()
        return _json(result)

    async def connect_client(request: Request) -> Response:
        """Find the tunnel client (given path, else PATH) and read its version."""
        if (bad := write_guard(request)) is not None or (bad := windows_only()) is not None:
            return bad
        payload = await json_body(request)
        if isinstance(payload, Response):
            return payload
        try:
            exe = tunnel_checks.find_client(payload.get("path") or None)
        except ValueError as exc:
            return _json({"error": str(exc)}, 400)
        if exe is None:
            return _json({"found": False})
        if not connect_lock.acquire(blocking=False):
            return _json({"error": "Another check is still running."}, 409)
        try:
            result = await run_in_threadpool(tunnel_checks.client_version, exe)
        finally:
            connect_lock.release()
        return _json({"found": True, "path": str(exe), **result})

    async def connect_dev_proxy(request: Request) -> Response:
        """tunnel-client dev proxy, offline, in front of the launcher (with --setup-check)."""
        if (bad := write_guard(request)) is not None or (bad := windows_only()) is not None:
            return bad
        payload = await json_body(request)
        if isinstance(payload, Response):
            return payload
        try:
            exe = tunnel_checks.find_client(payload.get("path") or None)
        except ValueError as exc:
            return _json({"error": str(exc)}, 400)
        folder = connect_folder(payload.get("folder"))
        launcher = folder / tunnel_setup.LAUNCHER_NAME if folder else None
        if exe is None:
            return _json({"error": "Choose the tunnel client first."}, 422)
        if launcher is None or not launcher.is_file() or is_link_like(launcher):
            return _json({"error": "Write the launcher first."}, 422)
        if not connect_lock.acquire(blocking=False):
            return _json({"error": "Another check is still running."}, 409)
        try:
            version = await run_in_threadpool(tunnel_checks.client_version, exe)
            if not version.get("supported"):
                return _json({"ok": False, "reason": version.get("note"), "hint": None, **{
                    k: version.get(k) for k in ("version", "supported", "verified", "note")}}, 422)
            command = tunnel_setup.tunnel_command(str(launcher), ("--setup-check",))
            result = await run_in_threadpool(
                tunnel_checks.dev_proxy_proof, exe, command, version=version.get("version_line"))
        finally:
            connect_lock.release()
        return _json({**result, "version": version.get("version"), "verified": version.get("verified"),
                      "note": version.get("note")})

    def profile_name_of(payload: dict[str, Any]) -> str:
        return tunnel_setup.validate_profile_name(payload.get("profile") or tunnel_setup.DEFAULT_PROFILE)

    def supported_client(raw: object) -> tuple[Path, dict[str, Any]] | Response:
        """The tunnel client and its version assessment, for the steps that need ``--profile-dir`` (0.0.19+)."""
        try:
            exe = tunnel_checks.find_client(raw or None)
        except ValueError as exc:
            return _json({"error": str(exc)}, 400)
        if exe is None:
            return _json({"error": "Choose the tunnel client first."}, 422)
        version = tunnel_checks.client_version(exe)
        parsed = verified_manifest.parse_version(version.get("version"))
        if not version.get("supported"):
            return _json({"error": version.get("note") or "This tunnel client version is not supported."}, 422)
        if parsed is None or parsed < tunnel_setup.PROFILE_DIR_FLAG_SINCE:
            return _json({"error": "Creating the profile from this page needs tunnel-client "
                                   + ".".join(map(str, tunnel_setup.PROFILE_DIR_FLAG_SINCE))
                                   + " or newer (older versions keep profiles elsewhere). Follow the manual "
                                     "profile steps in the README, or update the tunnel client."}, 422)
        return exe, version

    async def connect_profile(request: Request) -> Response:
        """Create the tunnel profile with ``tunnel-client init`` inside the chosen folder (or reuse it)."""
        if (bad := write_guard(request)) is not None or (bad := windows_only()) is not None:
            return bad
        payload = await json_body(request)
        if isinstance(payload, Response):
            return payload
        try:
            profile = profile_name_of(payload)
            tunnel_id = tunnel_setup.validate_tunnel_id(payload.get("tunnel_id"))
            key_ref = tunnel_setup.key_reference(payload.get("key_source"), payload.get("key_file"))
            port = tunnel_setup.validate_port(payload.get("port") or tunnel_setup.DEFAULT_HEALTH_PORT)
        except tunnel_setup.LauncherError as exc:
            return _json({"error": str(exc)}, 422)
        folder = connect_folder(payload.get("folder"))
        launcher = folder / tunnel_setup.LAUNCHER_NAME if folder else None
        if launcher is None or not launcher.is_file() or is_link_like(launcher):
            return _json({"error": "Write the launcher first."}, 422)
        if not connect_lock.acquire(blocking=False):
            return _json({"error": "Another check is still running."}, 409)
        try:
            found = await run_in_threadpool(supported_client, payload.get("path"))
            if isinstance(found, Response):
                return found
            exe, version = found
            command = tunnel_setup.tunnel_command(str(launcher))
            result = await run_in_threadpool(
                tunnel_checks.ensure_profile, exe, profile=profile, tunnel_id=tunnel_id, mcp_command=command,
                profile_dir=tunnel_setup.profile_dir_for(folder), port=port, key_ref=key_ref,
                version=version.get("version_line"))
        except tunnel_setup.LauncherError as exc:
            return _json({"error": str(exc)}, 422)
        finally:
            connect_lock.release()
        return _json({**result, "version": version.get("version"), "verified": version.get("verified"),
                      "note": version.get("note"), "profile_dir": str(tunnel_setup.profile_dir_for(folder))})

    async def connect_start_script(request: Request) -> Response:
        """Generate (and, unless ``preview``, write) the tunnel start script for the profile in the folder."""
        if (bad := write_guard(request)) is not None or (bad := windows_only()) is not None:
            return bad
        payload = await json_body(request)
        if isinstance(payload, Response):
            return payload
        try:
            profile = profile_name_of(payload)
        except tunnel_setup.LauncherError as exc:
            return _json({"error": str(exc)}, 422)
        folder = connect_folder(payload.get("folder"))
        if folder is None:
            return _json({"error": "Use a full folder path."}, 400)
        try:
            exe = tunnel_checks.find_client(payload.get("path") or None)
        except ValueError as exc:
            return _json({"error": str(exc)}, 400)
        if exe is None:
            return _json({"error": "Choose the tunnel client first."}, 422)
        profile_dir = tunnel_setup.profile_dir_for(folder)
        scanned = await run_in_threadpool(tunnel_checks.read_profile, profile_dir, profile)
        if scanned is None:
            return _json({"error": "Create the tunnel profile first."}, 422)
        try:
            text = tunnel_setup.start_script_text(
                client=str(exe), profile=profile, profile_dir=str(profile_dir), key_ref=scanned["api_key"])
            wrapper = tunnel_setup.start_wrapper_text()
        except tunnel_setup.LauncherError as exc:
            return _json({"error": str(exc)}, 422)
        out = {"text": text, "ps1_path": str(folder / tunnel_setup.START_PS1),
               "cmd_path": str(folder / tunnel_setup.START_CMD), "port": scanned["port"],
               "key_mode": tunnel_setup.split_key_reference(scanned["api_key"])[0]}
        if payload.get("preview") is True:
            return _json({**out, "written": False})
        try:
            _, replaced = await run_in_threadpool(
                tunnel_setup.write_files, folder, {tunnel_setup.START_PS1: text, tunnel_setup.START_CMD: wrapper},
                overwrite=payload.get("overwrite") is True, what="start script")
        except FileExistsError:
            return _json({**out, "written": False, "error": "A start script is already there. Replace it?"}, 409)
        except tunnel_setup.LauncherError as exc:
            return _json({"error": str(exc)}, 422)
        return _json({**out, "written": True, "replaced": replaced})

    async def connect_ready(request: Request) -> Response:
        """Ask the tunnel client's health listener (loopback only, no proxy) whether it is ready. Advisory."""
        if (bad := token_guard(request)) is not None or (bad := windows_only()) is not None:
            return bad
        folder = connect_folder(request.query_params.get("folder"))
        existing = tunnel_checks.read_profile(
            tunnel_setup.profile_dir_for(folder), tunnel_setup.DEFAULT_PROFILE) if folder else None
        try:
            port = tunnel_setup.validate_port(
                request.query_params.get("port") or (existing or {}).get("port") or tunnel_setup.DEFAULT_HEALTH_PORT)
        except tunnel_setup.LauncherError as exc:
            return _json({"error": str(exc)}, 400)
        result = await run_in_threadpool(tunnel_checks.readiness, port)
        return _json({**result, "port": port})

    async def connect_first_job(request: Request) -> Response:
        """Jobs created after ``since`` in the jobs folder the launcher uses. Read-only; without ``since`` it only
        returns the server's clock so the page can start watching from now."""
        if (bad := token_guard(request)) is not None or (bad := windows_only()) is not None:
            return bad
        profiles, error = profiles_or_error()
        name = request.query_params.get("profile") or ""
        if error or name not in profiles:
            return _json({"error": error or "Choose a saved profile first."}, 422)
        env = settings.profile_env(profiles[name])
        saved = env.get(ENV_JOBS_DIR)
        folder = connect_folder(request.query_params.get("folder"))
        launcher = folder / tunnel_setup.LAUNCHER_NAME if folder else None
        used = None
        if launcher is not None and launcher.is_file() and not is_link_like(launcher):
            try:
                used = tunnel_setup.launcher_jobs_dir(launcher.read_bytes()[:MAX_BODY_BYTES].decode("ascii", "replace"))
            except OSError:
                used = None
        drift = []
        if launcher is not None and launcher.is_file() and not is_link_like(launcher):
            try:
                drift = tunnel_setup.launcher_drift(
                    launcher.read_bytes()[:MAX_BODY_BYTES].decode("ascii", "replace"), env)
            except OSError:
                drift = []
        if drift:
            return _json({"error": "The launcher was written from older settings than the saved profile, so the "
                                   "server ChatGPT reaches is not using what Settings shows: "
                                   + "; ".join(drift) + ". Write the launcher again from this profile (step 2), "
                                   "then restart the tunnel.", "drift": drift}, 409)
        if used and saved and not tunnel_setup.same_folder(used, saved):
            return _json({"error": "The launcher uses a different jobs folder than the saved profile, so a job "
                                   "from ChatGPT would not appear here. Write the launcher again from this "
                                   "profile (step 2), or choose the profile the launcher was made from."}, 409)
        watched = used or saved
        if not watched:
            return _json({"error": "The profile has no jobs folder."}, 422)
        raw = request.query_params.get("since")
        now = datetime.now(timezone.utc)
        if not raw:
            return _json({"since": now.isoformat(), "jobs": [], "count": 0, "completed": False, "folder_ok": True})
        try:
            since = tunnel_setup.parse_since(raw, now=now)
        except tunnel_setup.LauncherError as exc:
            return _json({"error": str(exc)}, 400)
        found = await run_in_threadpool(tunnel_checks.jobs_since, Path(watched), since)
        return _json({**found, "since": since.isoformat()})

    # ---- update notice (item 3.8): at most one check a day, TASKWEAVE_UPDATE_CHECK=false turns it off ----

    async def update_state(request: Request) -> Response:
        if (bad := token_guard(request)) is not None:
            return bad
        from . import __version__, maintenance

        result = await run_in_threadpool(maintenance.cached_check, settings_file.parent, __version__)
        return _json(result)

    # ---- Claude Desktop config: preview, backup and atomic replace (no file contents ever leave) ----

    NOT_CLAUDE_CONFIG = "That is not Claude Desktop's config file, so TaskWeave will not change it."

    def claude_entry(profile: str) -> dict:
        return claude_desktop.entry(
            onboarding.suggestions()["taskweave_command"], profile, settings_file,
            settings.default_settings_path(),
        )

    async def claude_desktop_state(request: Request) -> Response:
        if (bad := token_guard(request)) is not None:
            return bad
        profile = request.query_params.get("profile") or ""
        profiles, error = profiles_or_error()
        server_entry = claude_entry(profile) if profile and not error and profile in profiles else None
        found = await run_in_threadpool(claude_desktop.candidates)
        return _json({
            "platform": sys.platform, "candidates": found, "entry": server_entry,
            "profile": profile or None, "error": error,
        })

    async def claude_desktop_preview(request: Request) -> Response:
        if (bad := write_guard(request)) is not None:
            return bad
        payload = await json_body(request)
        if isinstance(payload, Response):
            return payload
        profile, raw_path = payload.get("profile"), payload.get("path")
        if not isinstance(profile, str) or not profile:
            return _json({"error": "Choose a saved profile first."}, 422)
        if not isinstance(raw_path, str) or not raw_path.strip() or len(raw_path) > 1000:
            return _json({"error": "Choose the Claude Desktop config file."}, 400)
        profiles, error = profiles_or_error()
        if error:
            return _json({"error": error}, 409)
        if profile not in profiles:
            return _json({"error": "Choose a saved profile first."}, 422)
        if not claude_desktop.allowed_path(Path(raw_path).expanduser()):
            return _json({"error": NOT_CLAUDE_CONFIG + " " + claude_desktop.where_claude_keeps_it()}, 409)
        try:
            result = await run_in_threadpool(
                claude_desktop.preview, Path(raw_path).expanduser(), claude_entry(profile))
        except claude_desktop.ClaudeDesktopError as exc:
            return _json({"error": str(exc)}, 409)
        except OSError:
            return _json({"error": "That file could not be read. It was not changed."}, 409)
        return _json(result)

    async def claude_desktop_apply(request: Request) -> Response:
        if (bad := write_guard(request)) is not None:
            return bad
        payload = await json_body(request)
        if isinstance(payload, Response):
            return payload
        profile, raw_path, config_hash = payload.get("profile"), payload.get("path"), payload.get("config_hash")
        if not isinstance(profile, str) or not profile:
            return _json({"error": "Choose a saved profile first."}, 422)
        if not isinstance(raw_path, str) or not raw_path.strip() or len(raw_path) > 1000:
            return _json({"error": "Choose the Claude Desktop config file."}, 400)
        if "config_hash" not in payload:
            return _json({"error": "Preview the change again before applying it."}, 400)
        if config_hash is not None and (
            not isinstance(config_hash, str) or len(config_hash) != 64
            or any(char not in "0123456789abcdef" for char in config_hash)
        ):
            return _json({"error": "Preview the change again before applying it."}, 400)
        if payload.get("confirm") is not True:
            return _json({"error": "Confirm the change first."}, 400)
        profiles, error = profiles_or_error()
        if error:
            return _json({"error": error}, 409)
        if profile not in profiles:
            return _json({"error": "Choose a saved profile first."}, 422)
        if not claude_desktop.allowed_path(Path(raw_path).expanduser()):
            return _json({"error": NOT_CLAUDE_CONFIG + " " + claude_desktop.where_claude_keeps_it()}, 409)
        try:
            result = await run_in_threadpool(
                claude_desktop.apply, Path(raw_path).expanduser(), claude_entry(profile), config_hash,
                confirm=True, replace=payload.get("replace") is True,
            )
        except claude_desktop.ConfigChanged as exc:
            return _json({"error": str(exc), "code": "changed"}, 409)
        except claude_desktop.ConfigBusy as exc:
            return _json({"error": str(exc), "code": "busy"}, 409)
        except claude_desktop.ClaudeDesktopError as exc:
            return _json({"error": str(exc)}, 409)
        except OSError:
            return _json({"error": "That file could not be written. Nothing was changed."}, 409)
        return _json(result)

    routes = [
        Route("/api/update", update_state, methods=["GET"]),
        Route("/api/claude-desktop", claude_desktop_state, methods=["GET"]),
        Route("/api/claude-desktop/preview", claude_desktop_preview, methods=["POST"]),
        Route("/api/claude-desktop/apply", claude_desktop_apply, methods=["POST"]),
        Route("/api/connect/ready", connect_ready, methods=["GET"]),
        Route("/api/connect/first-job", connect_first_job, methods=["GET"]),
        Route("/api/connect/profile", connect_profile, methods=["POST"]),
        Route("/api/connect/start-script", connect_start_script, methods=["POST"]),
        Route("/api/connect", connect_state, methods=["GET"]),
        Route("/api/connect/launcher", connect_launcher, methods=["POST"]),
        Route("/api/connect/prove", connect_prove, methods=["POST"]),
        Route("/api/connect/tunnel-client", connect_client, methods=["POST"]),
        Route("/api/connect/dev-proxy", connect_dev_proxy, methods=["POST"]),
        Route("/api/onboarding/folders", onboarding_folders, methods=["GET"]),
        Route("/api/onboarding/folder", onboarding_create_folder, methods=["POST"]),
        Route("/api/onboarding/check", onboarding_check, methods=["POST"]),
        Route("/api/onboarding/test", onboarding_start_test, methods=["POST"]),
        Route("/api/onboarding/test", onboarding_test_state, methods=["GET"]),
        Route("/api/jobs/{job_id}/cancel", cancel_job, methods=["POST"]),
        Route("/api/thread-moves/preview", thread_move_preview, methods=["POST"]),
        Route("/api/thread-moves", thread_move_apply, methods=["POST"]),
        Route("/api/thread-moves/{request_id}", thread_move_state, methods=["GET"]),
        Route("/api/jobs/{job_id}/files", upload_files, methods=["POST"]),
        Route("/api/uploads", list_uploads, methods=["GET"]),
        Route("/api/presence", presence, methods=["GET"]),
        Route("/api/jobs/{job_id}/live", live_job, methods=["GET"]),
        Route("/api/jobs/{job_id}/artifacts/{artifact_id}/download", download_artifact, methods=["GET"]),
        Route("/api/jobs/{job_id}/artifacts.zip", download_all_artifacts, methods=["GET"]),
        Route("/api/jobs/{job_id}/export", job_export, methods=["GET"]),
        Route("/api/health", get_health, methods=["GET"]),
        Route("/api/guides", list_guides, methods=["GET"]),
        Route("/api/guides/{slug}", get_guide, methods=["GET"]),
        Route("/api/settings", get_settings, methods=["GET"]),
        Route("/api/settings/profiles/{name}", save_profile, methods=["PUT"]),
        Route("/api/settings/profiles/{name}", delete_profile, methods=["DELETE"]),
    ]
    return create_viewer_app(
        default_jobs_dir, jobs_dir_for=jobs_dir_for, extra_routes=routes,
        boot={"mode": "control", "token": token},
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="taskweave-control",
        description="TaskWeave control center: browse jobs, edit settings profiles and check health in your browser.",
    )
    p.add_argument("--config", help="settings file (default: $TASKWEAVE_CONFIG or the per-user taskweave.toml)")
    p.add_argument("--jobs-dir", help="jobs folder shown first (default: $TASKWEAVE_JOBS_DIR or the per-user default)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-open", action="store_true", help="do not open a browser window")
    p.add_argument("--setup", action="store_true", help="open the first-run setup page (used by the installer)")
    run = p.add_mutually_exclusive_group()
    run.add_argument("--background", action="store_true",
                     help="open the running control center, or start one without a window first (shortcuts use this)")
    run.add_argument("--stop", action="store_true", help="stop the control center running for this settings file")
    args = p.parse_args(argv)

    settings_file = settings.settings_path(override=args.config)
    url = f"http://127.0.0.1:{args.port}/" + ("#setup" if args.setup else "")
    if args.stop:
        stopped, message = control_process.stop(settings_file)
        print(message, file=sys.stderr)
        return 0 if stopped else 1
    if args.background:
        if not control_process.answers(args.port):
            forward = [a for a in (argv if argv is not None else sys.argv[1:]) if a not in ("--background",)]
            if not control_process.start_background([*forward, "--no-open"], args.port):
                print(f"The control center did not start on port {args.port}. Run taskweave-control in a terminal "
                      "to see why.", file=sys.stderr)
                return 1
        if not args.no_open:
            webbrowser.open(url)
        print(f"The control center is at {url} (taskweave-control --stop stops it).", file=sys.stderr)
        return 0

    try:
        jobs_dir = Path(args.jobs_dir).expanduser() if args.jobs_dir else jobs_dir_override()
        if jobs_dir is None:
            jobs_dir, notices = resolve_default_jobs_dir()
            for notice in notices:
                print(notice, file=sys.stderr)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        jobs_dir = None
    print(f"Settings file: {settings_file}\nJobs folder: {jobs_dir or '(none)'}\nOpen {url}  (Ctrl+C to stop)",
          file=sys.stderr)
    if not args.no_open:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    import uvicorn

    try:
        control_process.write_state(settings_file, args.port)
    except OSError:
        pass  # --stop cannot find this one; Ctrl+C or closing the window still stops it
    try:
        uvicorn.run(create_control_app(settings_file, jobs_dir), host="127.0.0.1", port=args.port,
                    log_level="warning")
    finally:
        control_process.clear_state(settings_file, pid=os.getpid())
    return 0


if __name__ == "__main__":
    sys.exit(main())
