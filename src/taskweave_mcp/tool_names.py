"""The MCP tools TaskWeave registers, in a module light enough for the control center to import.

Two sets of names (review item 5.2). The task names (``start_task`` ...) say what TaskWeave does for any
kind of task; the research names (``start_research_job`` ...) are the original ones, which existing
setups and saved prompts use. ``TASKWEAVE_TOOL_NAMES`` picks what the server offers:

* ``both`` (default): the task names with the full descriptions, plus the research names as short
  "older name of ..." entries, so nothing that worked before breaks;
* ``task``: only the task names;
* ``research``: only the research names, exactly the tools of 0.1.

Both names of a tool run the same code and return the same result. ``list_providers`` has one name.

Standard library only and no package imports: scripts/make_mcpb.py loads this file on its own.
"""

from __future__ import annotations

RESEARCH_NAMES: tuple[str, ...] = (
    "start_research_job", "check_research_job", "get_research_result", "cancel_research_job",
    "list_research_jobs", "list_job_artifacts", "get_job_artifact", "list_providers",
)
TASK_NAMES: tuple[str, ...] = (
    "start_task", "check_task", "get_task_result", "cancel_task",
    "list_tasks", "list_task_artifacts", "get_task_artifact", "list_providers",
)
# task name -> research name, for the tools that have two names.
OLDER_NAME: dict[str, str] = {t: r for t, r in zip(TASK_NAMES, RESEARCH_NAMES, strict=True) if t != r}

BOTH, TASK, RESEARCH = "both", "task", "research"
CHOICES: tuple[str, ...] = (BOTH, TASK, RESEARCH)
DEFAULT = BOTH


def names_for(choice: str = DEFAULT) -> tuple[str, ...]:
    """The tools the server registers for one TASKWEAVE_TOOL_NAMES value, in the order it lists them."""
    if choice == TASK:
        return TASK_NAMES
    if choice == RESEARCH:
        return RESEARCH_NAMES
    if choice != BOTH:
        raise ValueError(f"unknown tool-name choice {choice!r}")
    return TASK_NAMES + tuple(n for n in RESEARCH_NAMES if n not in TASK_NAMES)


def preferred(task_name: str, choice: str = DEFAULT) -> str:
    """The name a reply or a description should point to: the task name, unless only research names exist."""
    if task_name not in TASK_NAMES:
        raise ValueError(f"not a task tool name: {task_name!r}")
    return OLDER_NAME.get(task_name, task_name) if choice == RESEARCH else task_name


# The tools server.create_server registers with the default setting. The Connect page's launcher proof
# expects these unless the launcher's profile chooses otherwise, so it never fails for the wrong reason
# when a tool is added; tests/test_tunnel_setup.py keeps this list honest.
TOOL_NAMES: tuple[str, ...] = names_for(DEFAULT)
