"""Per-job permission modes: names, validation and the operator's ceiling.

Modes are provider-neutral: docs/permission-modes.md defines what each one guarantees. How a
provider enforces a mode lives with that provider (Claude: ``claude_policy``). Nothing in a
prompt can change a job's mode.
"""

from __future__ import annotations

from typing import Any

READ_ONLY = "read_only"
READ_WRITE = "read_write"
FULL_REPOSITORY = "full_repository"

MODES: tuple[str, ...] = (READ_ONLY, READ_WRITE, FULL_REPOSITORY)
DEFAULT_MODE = READ_ONLY
_RANK = {mode: i for i, mode in enumerate(MODES)}

# Claude's flag policy used to live here; these names still resolve, from claude_policy.
_MOVED_TO_CLAUDE_POLICY = frozenset({
    "WEB_TOOLS", "COMMON_FLAGS", "REQUIRED_CLI_FLAGS", "Policy", "policy_for",
    "_READ_TOOLS", "_EDIT_TOOLS", "_FULL_BASH_ALLOW", "_FULL_BASH_DENY",
})


def __getattr__(name: str) -> Any:
    if name in _MOVED_TO_CLAUDE_POLICY:
        from . import claude_policy  # imported lazily: claude_policy imports this module
        return getattr(claude_policy, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class ModeError(ValueError):
    """Invalid or not-permitted permission mode."""


def parse_mode(value: object | None) -> str:
    """Validate a requested mode. None means the default; anything else must match exactly."""
    if value is None:
        return DEFAULT_MODE
    if not isinstance(value, str) or value not in MODES:
        shown = value if isinstance(value, str) and len(value) <= 40 else type(value).__name__
        raise ModeError(
            f"Invalid permission_mode {shown!r}. Allowed values: {', '.join(MODES)}."
        )
    return value


def mode_rank(mode: str) -> int:
    return _RANK[mode]


def check_allowed(mode: str, maximum: str) -> None:
    """Raise unless `mode` does not exceed the operator's configured ceiling."""
    if mode_rank(mode) > mode_rank(maximum):
        raise ModeError(
            f"permission_mode {mode!r} is not permitted on this server (maximum: {maximum!r}). "
            "The server operator can raise TASKWEAVE_MAX_PERMISSION_MODE (the older "
            "MODEL_CLI_ and CLAUDE_BRIDGE_ names are deprecated)."
        )


def advisory_text(mode: str) -> str:
    """Prompt text describing the mode. ADVISORY ONLY: the CLI flags are what enforce it."""
    if mode == READ_ONLY:
        return ("- This is a READ-ONLY task. You cannot create, modify or delete files or run commands; "
                "do not try.\n")
    if mode == READ_WRITE:
        return ("- You may read, create and edit files in the current working directory. You cannot delete, "
                "rename or move files or run commands; do not try.\n")
    return ("- You may read, create, edit, delete, rename and move files in the repository, run the "
            "approved test/build commands and local git commands. Do not push, change git config, install "
            "dependencies or access the network.\n")
