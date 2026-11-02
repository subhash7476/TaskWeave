"""The MCP tools TaskWeave registers, in a module light enough for the control center to import."""

from __future__ import annotations

# The tools server.create_server registers. The Connect page's launcher proof expects exactly these, so it
# never fails for the wrong reason when a tool is added; tests/test_tunnel_setup.py keeps this list honest.
TOOL_NAMES: tuple[str, ...] = (
    "start_research_job", "check_research_job", "get_research_result", "cancel_research_job",
    "list_research_jobs", "list_job_artifacts", "get_job_artifact", "list_providers",
)
