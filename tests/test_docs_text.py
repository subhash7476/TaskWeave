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


# ------------------------------------------------------------------ links between the reference pages

LINKED_PAGES = ["README.md", "CHANGELOG.md", "docs/chatgpt-tunnel.md", "docs/maintainers/releasing.md",
                "docs/permission-modes.md", "docs/providers.md", "docs/docker.md", "docs/providers/codex.md"]


def _guide_checker():
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location("_guide_checker", ROOT / "tests" / "test_guides.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["_guide_checker"] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop("_guide_checker", None)
    return module


@pytest.mark.parametrize("name", LINKED_PAGES)
def test_relative_links_and_anchors_resolve(name):
    """The README was split (review item 2.2); every relative link and #anchor must still land."""
    path = ROOT / name
    errors = _guide_checker().check_links(path.read_text(encoding="utf-8"), path)
    assert not errors, "\n".join(errors)
