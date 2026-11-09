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


def settings_groups() -> list[tuple[str, str, list[str]]]:
    """GROUPS from the page script: (title, subtitle, setting keys), in page order."""
    script = inline_script()
    start = script.index("const GROUPS = [")
    block = script[start:script.index("];", start)]
    rows = re.finditer(r'\[\s*"([^"]+)",\s*"([^"]*)",\s*\[([^\]]*)\]\s*\]', block)
    return [(row.group(1), row.group(2), re.findall(r'"([a-z_]+)"', row.group(3))) for row in rows]


def test_every_setting_has_a_place_on_the_settings_page():
    """The Settings page shows only the keys GROUPS lists, so a setting left out can never be set there.

    Seven were missing before this test existed, among them the request metadata probe the README tells
    people to turn on in Settings. A provider's own settings get their own group and are not listed.
    """
    from taskweave_mcp import settings

    groups = settings_groups()
    titles = [title for title, _, _ in groups]
    assert "Folders" in titles and "Claude Code: models and effort" in titles, "GROUPS no longer parses"
    listed = [key for _, _, keys in groups for key in keys]
    fields = {field.key: field for field in settings.fields()}
    assert len(listed) == len(set(listed)), "a setting is listed in two groups"
    assert sorted(key for key, field in fields.items() if field.provider is None and key not in listed) == []
    assert sorted(set(listed) - set(fields)) == [], "GROUPS lists a setting that does not exist"


def test_each_settings_group_says_truthfully_whether_a_restart_is_needed():
    from taskweave_mcp import settings

    fields = {field.key: field for field in settings.fields()}
    for title, subtitle, keys in settings_groups():
        restart = "needs a restart" in subtitle.lower()
        assert restart or "applies to the next job" in subtitle.lower(), title
        assert [key for key in keys if fields[key].restart != restart] == [], title
