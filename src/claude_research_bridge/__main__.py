"""Old entry points: ``python -m claude_research_bridge`` and installs made before the rename.

``main`` is what console scripts generated before the rename import; it prints the legacy-command
notice on stderr and runs the real command.
"""

import sys

from taskweave_mcp._legacy import main, module_main

__all__ = ["main"]

if __name__ == "__main__":
    sys.exit(module_main())
