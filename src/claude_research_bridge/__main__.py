"""Old command entry point: ``python -m claude_research_bridge`` and the legacy console script."""

import sys

from taskweave_mcp.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
