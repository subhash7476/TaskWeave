"""The viewer/control page script (viewer_page.js); a syntax error in it blanks the whole page."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parent.parent / "src" / "taskweave_mcp" / "viewer_page.html"
SCRIPT = PAGE.with_name("viewer_page.js")
ESCAPE = re.compile(r"\\.")
SINGLE_QUOTED_OR_COMMENT = re.compile(r"'[^']*'|/\*.*?\*/|//.*$")
REGEX_LITERAL = re.compile(r"/[^/\s][^/]*/[gimsuy]*")


def inline_script() -> str:
    """The page script. It used to be inline in the HTML; review item 2.3 moved it to viewer_page.js."""
    return SCRIPT.read_text(encoding="utf-8")


def test_the_html_has_no_executable_inline_script():
    """The CSP allows scripts from the server only (script-src 'self'), so an inline one would not run."""
    html = PAGE.read_text(encoding="utf-8")
    tags = re.findall(r"<script\b([^>]*)>", html)
    assert tags, "the page loads no script"
    for attributes in tags:
        assert 'type="application/json"' in attributes or 'src="/page.js"' in attributes, attributes
    assert '<script type="application/json" id="taskweave-boot">TASKWEAVE_BOOT_JSON</script>' in html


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
    html = SCRIPT.read_text(encoding="utf-8")
    assert "Add to Claude Desktop" in html
    assert "/api/claude-desktop/preview" in html and "/api/claude-desktop/apply" in html
    assert "wiz.claude.entry" in html
    start = html.index("function wizSnippet")
    end = html.index("async function wizClaudeLoad")
    assert "sug.taskweave_command" not in html[start:end], "the page must display the server entry, not build its own"
