"""Write constraints.txt: the dependency versions TaskWeave is tested and shipped with.

    python scripts/make_constraints.py            # needs uv (https://docs.astral.sh/uv/)

It runs ``uv pip compile`` over pyproject.toml for every system and Python 3.10 and newer, and
writes the result under a fixed header. Run the full test suite against the new pins afterwards
(``python -m pip install -e ".[dev]" -c constraints.txt``, then ``pytest``) before committing it.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "constraints.txt"
HEADER = """\
# Dependency versions TaskWeave was tested with. The installer passes this file to pip with -c, so a
# customer gets these versions instead of whatever PyPI has newest. It ships with every release
# (scripts/release_assets.py) and in the sdist.
#
# Regenerate with `python scripts/make_constraints.py` after changing dependencies in pyproject.toml,
# then run the full test suite with them:
#   python -m pip install -e ".[dev]" -c constraints.txt
# tests/test_constraints.py checks that every runtime dependency is pinned inside its pyproject range.
"""


def compile_command(uv: str) -> list[str]:
    return [uv, "pip", "compile", str(ROOT / "pyproject.toml"), "--universal", "--python-version", "3.10",
            "--no-annotate", "--no-header", "--quiet"]


def main() -> int:
    uv = shutil.which("uv")
    if not uv:
        print("uv was not found. Install it from https://docs.astral.sh/uv/ and run this again.", file=sys.stderr)
        return 2
    proc = subprocess.run(compile_command(uv), capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if proc.returncode != 0:
        print(proc.stderr.strip() or "uv pip compile failed.", file=sys.stderr)
        return 1
    OUTPUT.write_text(HEADER + proc.stdout, encoding="utf-8", newline="\n")
    print(f"Wrote {OUTPUT.name}. Run the full test suite against it before committing.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
