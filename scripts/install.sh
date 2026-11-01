#!/bin/sh
# Install TaskWeave into its own virtual environment, check it, and open the control center.
#
# A thin shim: it finds a Python 3.10+ and runs taskweave_install.py, which must sit next to this
# file. Options are passed through:
#
#   ./install.sh                              download the latest release with the GitHub CLI
#   ./install.sh --wheel ./taskweave_mcp-0.1.0-py3-none-any.whl
#   ./install.sh --tag v0.1.0 --root ~/taskweave --workspace ~/work --profile taskweave --no-open
#
# The repository is private: run `gh auth login` first, or pass --wheel.
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
module="$here/taskweave_install.py"
if [ ! -f "$module" ]; then
    echo "taskweave_install.py must be in the same folder as this script ($here). Download both files from the release." >&2
    exit 1
fi

for candidate in python3.13 python3.12 python3.11 python3.10 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 &&
        "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
        # -I: ignore the current folder and PYTHONPATH.
        exec "$candidate" -I "$module" "$@"
    fi
done

echo "Python 3.10 or newer was not found. Install it, then run this script again." >&2
exit 1
