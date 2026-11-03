"""FastMCP tool definitions. Thin: all logic lives in JobManager."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from mcp.server.fastmcp import FastMCP

from . import __version__
from .jobs import JobError, JobManager

log = logging.getLogger("taskweave_mcp.server")


def _watch_url(base: str | None, job_id: str) -> str | None:
    """The viewer deep link for a turn, or None when no viewer is configured.

    ``base`` is validated by Config to be a bare loopback http(s) URL, so this
    never exposes a host filesystem path.
    """
    if not base:
        return None
    return f"{base.rstrip('/')}/#{job_id}"


def _respond(fn: Callable[[], Any]) -> str:
    try:
        return json.dumps(fn(), ensure_ascii=False)
    except JobError as exc:
        # Keep "error" for clients written before error_code existed.
        return json.dumps({"error": str(exc), "error_code": exc.code})
    except OSError as exc:
        # Never put filesystem exception text (which can contain absolute
        # paths) into an MCP response. Keep it in the local log.
        log.exception("filesystem error while handling an MCP tool call")
        return json.dumps({
            "error": f"filesystem_error:{type(exc).__name__}",
            "error_code": "filesystem_error",
        })


def create_server(manager: JobManager, **fastmcp_kwargs: Any) -> FastMCP:
    mcp = FastMCP("TaskWeave", **fastmcp_kwargs)
    # FastMCP 1.x has no version argument; without this, initialize reports the MCP SDK's
    # own version (e.g. 1.30.0) as serverInfo.version, which looks like TaskWeave's.
    mcp._mcp_server.version = __version__

    @mcp.tool()
    def start_research_job(
        prompt: str,
        permission_mode: str = "read_only",
        provider: str | None = None,
        model: str | None = None,
        provider_options: dict[str, Any] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        thread_id: str | None = None,
        effort: str | None = None,
        carry_context: bool = False,
        folder: str | None = None,
    ) -> str:
        """Start a long-running research job in the background.

        Returns a job_id immediately (it never waits for the provider). Then poll
        check_research_job(job_id) and fetch the report with get_research_result(job_id).

        Every job belongs to a thread, which groups the turns of one conversation for
        review. Omit thread_id to start a new thread; to add a follow-up turn, pass the
        thread_id returned by an earlier job in the same conversation. A thread is for
        grouping only: each job starts a fresh provider session that does not remember
        earlier turns, so include any context the follow-up needs in the prompt. Set
        carry_context=true (off by default) to prepend a capped, redacted and clearly
        fenced tail of the previous completed turn's report from the same thread; a
        missing, running or failed previous turn is rejected with error_code
        carry_context_unavailable instead of silently sending no context. If this job's
        permission_mode is broader than the one that produced the report, the response
        adds carry_context_warning.

        To get files back (CSV, Markdown, JSON, HTML, SVG, Mermaid or DOT diagrams), ask for
        them in the prompt. Claude returns each one as a separate artifact, listed in the
        result's "artifacts"; fetch the content with get_job_artifact(job_id, artifact_id).

        permission_mode is fixed for the job and enforced by the server, not by the prompt:
        "read_only" (default): read, list and search files only. Read-only jobs can also
        read the operator's data folders, if any; the response's "data_folders" names them.
        "read_write": also create and edit files. No shell, no delete/rename/move.
        "full_repository": also run approved test/build/git commands and delete/rename/move
        tracked files with git. The server operator sets the highest mode it will accept;
        a request above it is rejected before any job starts.

        folder names the working folder the job runs in. Omit it (or pass "workspace") for
        the server's workspace. list_providers shows each available folder under
        "job_choices" > "folders", with the highest permission_mode that folder allows;
        a mode above it is rejected before any job starts. You choose a folder by name; a
        path is never accepted. The response's "folder" says where the job runs.

        provider defaults to the configured provider (Claude in this release).
        model (for example "claude-sonnet-5-5" or "claude-opus-5-5") and effort ("low",
        "medium", "high", "xhigh" or "max") are optional; the server operator decides which
        values are allowed and the defaults, and list_providers shows them under
        "job_choices". A value outside them is rejected before a job is created.
        provider_options are provider-specific. Attachments (text, Markdown, CSV, PDF,
        PNG, JPEG, WebP or GIF) are delivered only to read_only jobs: the staged files
        are added as a read-only folder and named in the prompt, and the job has no tools
        that can write. A read_write or full_repository request with attachments is
        rejected before a job is created.
        """

        def run() -> dict[str, Any]:
            job = manager.submit(
                prompt, permission_mode,
                provider=provider, model=model,
                provider_options=provider_options, attachments=attachments,
                thread_id=thread_id, effort=effort, carry_context=carry_context,
                folder=folder,
            )
            job["next"] = (
                "Poll check_research_job(job_id), then call get_research_result(job_id). "
                "Pass this thread_id with follow-up jobs in the same conversation."
            )
            watch_url = _watch_url(manager.config.viewer_url, job["job_id"])
            if watch_url:
                job["watch_url"] = watch_url
                job["next"] += f" Open {watch_url} to follow this turn in the viewer."
            return job

        return _respond(run)

    @mcp.tool()
    def check_research_job(job_id: str) -> str:
        """Report the status of a job: queued, running, completed, failed, timed_out or cancelled."""
        return _respond(lambda: manager.get_status(job_id))

    @mcp.tool()
    def get_research_result(job_id: str) -> str:
        """Return the report, stderr, return code and metadata of a job. Works after failure or timeout."""

        def run() -> dict[str, Any]:
            result = manager.get_result(job_id)
            files = [a for a in result.get("artifacts") or [] if a.get("kind") != "report"]
            if files:
                result["next"] = (
                    f"{len(files)} file(s) were returned as artifacts. Fetch each with "
                    "get_job_artifact(job_id, artifact_id)."
                )
            return result

        return _respond(run)

    @mcp.tool()
    def cancel_research_job(job_id: str) -> str:
        """Cancel a queued or running job. A running job's whole process tree is terminated."""
        return _respond(lambda: manager.cancel(job_id))

    @mcp.tool()
    def list_research_jobs(thread_id: str | None = None) -> str:
        """List known jobs (newest first) with their status, thread and timestamps.

        Pass thread_id to list only the turns of one thread.
        """
        return _respond(lambda: {"jobs": manager.list_jobs(thread_id)})

    @mcp.tool()
    def list_job_artifacts(job_id: str) -> str:
        """List metadata for a job's report and generated artifacts. No file content is returned."""
        return _respond(lambda: manager.list_artifacts(job_id))

    @mcp.tool()
    def get_job_artifact(job_id: str, artifact_id: str, encoding: str = "auto") -> str:
        """Return a small text or base64 artifact within the configured inline limit.

        Larger artifacts return metadata and too_large=true instead of a binary blob.
        encoding is "auto", "text", or "base64".
        """
        return _respond(lambda: manager.get_artifact(job_id, artifact_id, encoding=encoding))

    @mcp.tool()
    def list_providers() -> str:
        """Discover configured providers, their capabilities, and the models and effort levels a job may choose."""
        return _respond(lambda: {"providers": manager.list_providers()})

    return mcp
