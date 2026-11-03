"""Plain-text hygiene for the Markdown files people read.

A Windows path such as ``%APPDATA%\\tunnel-client`` written through a string that interprets escapes
turns ``\\t`` into a tab, and the README then shows ``%APPDATA%  unnel-client``. Control characters
other than line breaks have no place in these files, so any one of them fails here with its file,
line and column.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = {"\n", "\r"}


def _markdown_files() -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "*.md"], cwd=ROOT, capture_output=True, text=True, check=True,
        ).stdout
        files = [ROOT / line for line in out.splitlines() if line]
    except (OSError, subprocess.CalledProcessError):  # an sdist has no git metadata
        files = [p for p in ROOT.rglob("*.md") if ".venv" not in p.parts and "node_modules" not in p.parts]
    return [p for p in files if p.is_file()]


def control_characters(text: str) -> list[tuple[int, int, str]]:
    found = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for column, ch in enumerate(line, 1):
            if (ord(ch) < 32 or ord(ch) == 127) and ch not in ALLOWED:
                found.append((lineno, column, f"U+{ord(ch):04X}"))
    return found


def test_the_checker_finds_a_tab_from_an_escaped_path():
    assert control_characters("used `%APPDATA%\tunnel-client`") == [(1, 16, "U+0009")]
    assert control_characters("used `%APPDATA%\\tunnel-client`\r\n") == []


@pytest.mark.parametrize("path", _markdown_files(), ids=lambda p: p.relative_to(ROOT).as_posix())
def test_markdown_has_no_control_characters(path):
    problems = control_characters(path.read_text(encoding="utf-8"))
    assert not problems, f"{path.relative_to(ROOT).as_posix()}: control characters at (line, column): {problems}"
