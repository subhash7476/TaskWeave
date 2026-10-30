"""Entry points for the pre-rename command names.

``claude-research-bridge`` and ``claude-research-bridge-viewer`` keep working, but each prints a
single notice on **stderr** and then runs the real command unchanged. stdout is never touched:
in stdio mode it carries the MCP protocol, so any extra text there would break the client.

These live in the real package (not in the ``claude_research_bridge`` shim) so that starting a
legacy command does not trigger the shim's ``DeprecationWarning`` as well.
"""

from __future__ import annotations

import sys


def _notice(old: str, new: str) -> None:
    print(
        f"Note: '{old}' has been renamed '{new}'. The old name still works for now; "
        f"please switch to '{new}'.",
        file=sys.stderr,
    )


def main(argv: list[str] | None = None) -> int:
    """The legacy ``claude-research-bridge`` command."""
    from .__main__ import main as run

    _notice("claude-research-bridge", "taskweave")
    return run(argv)


def viewer_main(argv: list[str] | None = None) -> int:
    """The legacy ``claude-research-bridge-viewer`` command."""
    from .viewer import main as run

    _notice("claude-research-bridge-viewer", "taskweave-viewer")
    return run(argv)


def module_main(argv: list[str] | None = None) -> int:
    """``python -m claude_research_bridge``."""
    from .__main__ import main as run

    _notice("python -m claude_research_bridge", "taskweave")
    return run(argv)
