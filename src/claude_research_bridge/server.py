"""FastMCP tool definitions. Thin: all logic lives in JobManager."""

from __future__ import annotations

import json
from typing import Any, Callable

from mcp.server.fastmcp import FastMCP

from .jobs import JobError, JobManager


def _respond(fn: Callable[[], Any]) -> str:
    try:
        return json.dumps(fn(), ensure_ascii=False)
    except JobError as exc:
        return json.dumps({"error": str(exc)})


def create_server(manager: JobManager, **fastmcp_kwargs: Any) -> FastMCP:
    mcp = FastMCP("Claude Research Bridge", **fastmcp_kwargs)

    @mcp.tool()
    def start_research_job(prompt: str, permission_mode: str = "read_only") -> str:
        """Start a long-running Claude Code research job in the background.

        Returns a job_id immediately (it never waits for Claude). Then poll
        check_research_job(job_id) and fetch the report with get_research_result(job_id).

        permission_mode is fixed for the job and enforced by the server, not by the prompt:
        "read_only" (default): read, list and search files only.
        "read_write": also create and edit files. No shell, no delete/rename/move.
        "full_repository": also run approved test/build/git commands and delete/rename/move
        tracked files with git. The server operator sets the highest mode it will accept;
        a request above it is rejected before any job starts.
        """

        def run() -> dict[str, Any]:
            job = manager.submit(prompt, permission_mode)
            job["next"] = "Poll check_research_job(job_id), then call get_research_result(job_id)."
            return job

        return _respond(run)

    @mcp.tool()
    def check_research_job(job_id: str) -> str:
        """Report the status of a job: queued, running, completed, failed, timed_out or cancelled."""
        return _respond(lambda: manager.get_status(job_id))

    @mcp.tool()
    def get_research_result(job_id: str) -> str:
        """Return the report, stderr, return code and metadata of a job. Works after failure or timeout."""
        return _respond(lambda: manager.get_result(job_id))

    @mcp.tool()
    def cancel_research_job(job_id: str) -> str:
        """Cancel a queued or running job. A running job's whole process tree is terminated."""
        return _respond(lambda: manager.cancel(job_id))

    @mcp.tool()
    def list_research_jobs() -> str:
        """List known jobs (newest first) with their status and timestamps."""
        return _respond(lambda: {"jobs": manager.list_jobs()})

    return mcp
