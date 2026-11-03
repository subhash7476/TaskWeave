"""The viewer/control page is one inline script; a syntax error in it blanks the whole page."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parent.parent / "src" / "taskweave_mcp" / "viewer_page.html"
ESCAPE = re.compile(r"\\.")
SINGLE_QUOTED_OR_COMMENT = re.compile(r"'[^']*'|/\*.*?\*/|//.*$")
REGEX_LITERAL = re.compile(r"/[^/\s][^/]*/[gimsuy]*")


def inline_script() -> str:
    html = PAGE.read_text(encoding="utf-8")
    match = re.search(r"<script>(.*?)</script>", html, re.S)
    assert match, "the page has no inline script"
    return match.group(1).replace("/*TASKWEAVE_BOOT*/", "")


def test_the_page_script_has_no_double_quoted_string_left_open_at_the_end_of_a_line():
    """A cheap check that runs without node (a raw newline inside "..." is a syntax error)."""
    for number, line in enumerate(inline_script().splitlines(), 1):
        stripped = ESCAPE.sub("", line)
        stripped = SINGLE_QUOTED_OR_COMMENT.sub("", stripped)
        stripped = REGEX_LITERAL.sub("", stripped)
        assert stripped.count('"') % 2 == 0, f"script line {number} leaves a string open: {line.strip()[:80]}"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_page_script_parses_with_node(tmp_path):
    script = tmp_path / "page.js"
    script.write_text(inline_script(), encoding="utf-8")
    result = subprocess.run(["node", "--check", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr

def test_the_connect_step_uses_the_server_supplied_claude_desktop_entry():
    html = PAGE.read_text(encoding="utf-8")
    assert "Add to Claude Desktop" in html
    assert "/api/claude-desktop/preview" in html and "/api/claude-desktop/apply" in html
    assert "wiz.claude.entry" in html
    start = html.index("function wizSnippet")
    end = html.index("async function wizClaudeLoad")
    assert "sug.taskweave_command" not in html[start:end], "the page must display the server entry, not build its own"
