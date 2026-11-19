"""The viewer/control page script (viewer_page.js); a syntax error in it blanks the whole page."""

import json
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


def function_source(name: str) -> str:
    """One top-level function of the page script, from its line to the closing brace at column 0."""
    match = re.search(rf"^(?:async )?function {name}\(.*?^}}$", inline_script(), re.S | re.M)
    assert match, f"{name} is missing"
    return match.group(0)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_csv_parsing_handles_quotes_newlines_and_the_row_cap(tmp_path):
    script = tmp_path / "csv.js"
    inputs = ['﻿a,b\r\n"x, y","say ""hi"""\n"two\nlines",=1+1\n', "h\n1\n2\n3\n", "a,b"]
    js = (f"\nconst inputs = {json.dumps(inputs)}, caps = [10, 2, 10];\n"
          "process.stdout.write(JSON.stringify(inputs.map((t, k) => parseCsv(t, caps[k]))));\n")
    script.write_text(function_source("parseCsv") + js, encoding="utf-8")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, check=True).stdout
    full, capped, unterminated = json.loads(out)
    assert full == {"rows": [["a", "b"], ["x, y", 'say "hi"'], ["two\nlines", "=1+1"]], "more": False}
    assert capped["more"] is True and capped["rows"][:2] == [["h"], ["1"]]
    assert unterminated == {"rows": [["a", "b"]], "more": False}


def test_csv_cells_are_text_only():
    """A CSV cell is shown with textContent: never as HTML, and a formula (=1+1) is never evaluated."""
    table = function_source("csvTable")
    assert "{text: r[k]" in table
    assert "innerHTML" not in table and "innerHTML" not in function_source("parseCsv")
    assert "eval(" not in inline_script() and "new Function" not in inline_script()


def test_downloads_are_control_only_token_requests_saved_from_a_blob():
    downloads = function_source("saveDownload")
    assert '"X-TaskWeave-Token": BOOT.token' in downloads and "saveBlob(await r.blob()" in downloads
    assert "URL.createObjectURL" in function_source("saveBlob")
    assert "innerHTML" not in downloads
    assert function_source("downloadBtn").startswith("function downloadBtn(jobId, a) {\n  if (!CONTROL")
    assert "if (!CONTROL" in function_source("downloadAllBar")


# ------------------------------------------------------------------ Mermaid diagrams
# docs/architecture/diagram-rendering-design.md, section 4: Mermaid runs only in the sandboxed frame, and its SVG
# reaches this page only as an image from a blob URL.

DIAGRAM_FUNCTIONS = ("diagramFrameReady", "renderDiagram", "saveBlob", "pngFrom", "diagramView")


def message_handler() -> str:
    script = inline_script()
    start = script.index('window.addEventListener("message"')
    return script[start:script.index("\n});\n", start) + 4]


def test_diagram_code_never_turns_frame_output_into_markup():
    script = inline_script()
    for banned in ("insertAdjacentHTML", ".outerHTML", "document.write", "DOMParser", "srcdoc", "<object", "<embed"):
        assert banned not in script, banned
    for name in DIAGRAM_FUNCTIONS:
        assert "innerHTML" not in function_source(name), name
    assert "innerHTML" not in message_handler()


def test_the_svg_is_shown_only_as_an_image_from_a_blob():
    view = function_source("diagramView")
    assert 'new Blob([drawn.svg], {type: "image/svg+xml"})' in view
    assert 'el("img"' in view and "img.src = URL.createObjectURL(blob)" in view
    assert view.count("drawn.svg") == 1  # used once: for the blob, nowhere else


def test_replies_are_checked_before_use():
    handler = message_handler()
    assert "event.source !== diagramFrame.contentWindow" in handler
    assert "diagramPending.get(reply.id)" in handler
    assert 'typeof reply.svg === "string" && reply.svg.length <= DIAGRAM_MAX_SVG' in handler


def test_the_renderer_frame_is_sandboxed_with_scripts_only():
    ready = function_source("diagramFrameReady")
    assert 'sandbox: "allow-scripts"' in ready and 'src: "/diagram-frame"' in ready
    script = inline_script()
    for extra in ("allow-same-origin", "allow-top-navigation", "allow-popups", "allow-forms", "allow-modals"):
        assert extra not in script, extra
    for loose in ('"loose"', '"antiscript"'):
        assert loose not in script, loose


def test_only_mermaid_files_are_drawn():
    script = inline_script()
    assert r'const isDiagram = data => /\.(mmd|mermaid)$/i.test(data.filename) || /^text\/vnd\.mermaid\b/i' in script
    fold = function_source("artifactFold")
    assert "isDiagram(data) && !data.truncated" in fold  # a cut-off source is never drawn


NODE_DOM = r"""
class Node {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.attrs = {}; this.className = ""; this.textContent = "";
  }
  setAttribute(k, v) { this.attrs[k] = v; } addEventListener() {} append(...k) { this.children.push(...k); }
  replaceChildren(...k) { this.children = k; } remove() {}
}
globalThis.document = {createElement: tag => new Node(tag), body: new Node("body")};
"""


def run_node(tmp_path, body: str, names: tuple[str, ...]) -> str:
    script = tmp_path / "diagram.js"
    script.write_text(NODE_DOM + "\n".join(function_source(n) for n in names) + "\n" + body, encoding="utf-8")
    return subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, check=True).stdout


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_render_error_falls_back_to_the_source(tmp_path):
    out = run_node(tmp_path, r"""
const diagramCache = new Map();
globalThis.diagramFrameReady = async () => {};
const renderDiagram = () => Promise.reject(new Error("Parse error on line 3"));
const view = diagramView("a1", {filename: "flow.mmd", text: "flowchart TD\n  A -->"}, document.createElement("span"));
setTimeout(() => {
  const [note, pre] = view.children;
  process.stdout.write(JSON.stringify({note: note.textContent, pre: pre.tagName, text: pre.textContent,
                                       cached: diagramCache.get("a1")}));
}, 20);
""", ("el", "diagramView"))
    result = json.loads(out)
    assert result["note"] == "The diagram could not be drawn, so its source is shown. Parse error on line 3"
    assert result["pre"] == "pre" and result["text"] == "flowchart TD\n  A -->"
    assert result["cached"] == {"error": "Parse error on line 3"}  # an auto-refresh does not retry it


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_frame_that_never_replies_times_out(tmp_path):
    out = run_node(tmp_path, r"""
const DIAGRAM_TIMEOUT_MS = 30, diagramPending = new Map();
let diagramSeq = 0;
globalThis.diagramFrameReady = async () => {};
globalThis.diagramFrame = {contentWindow: {postMessage() {}}};
renderDiagram("flowchart TD").then(() => process.stdout.write("resolved"),
  e => process.stdout.write(JSON.stringify({message: e.message, pending: diagramPending.size})));
""", ("renderDiagram",))
    assert json.loads(out) == {"message": "Drawing the diagram took too long.", "pending": 0}


# ------------------------------------------------------------------ Export HTML
# The exported file is opened anywhere (a mail client, a browser from disk), so it must hold no script, no event
# handler and no markup from the job: every text is escaped, and its own CSP forbids scripts.

EXPORT_ALLOWED_TAGS = {
    "html", "head", "meta", "title", "style", "body", "main", "header", "article", "section", "h1", "h2", "h3", "h4",
    "p", "pre", "code", "strong", "em", "ul", "ol", "li", "blockquote", "hr", "table", "thead", "tbody", "tr", "th",
    "td", "figure", "img",
}


def export_constants() -> str:
    script = inline_script()
    return script[script.index("const EXPORT_CSV_MAX_ROWS"):script.index("function base64Utf8")]


def script_line(prefix: str) -> str:
    return next(line for line in inline_script().splitlines() if line.startswith(prefix))


def build_export(tmp_path, data: dict, drawings: list) -> str:
    names = ("inline", "markdown", "parseCsv", "base64Utf8", "exportRow", "exportCsv", "exportArtifact", "exportTitle",
             "exportBody", "buildExportHtml")
    script = tmp_path / "export.js"
    script.write_text(
        "\n".join([script_line("const esc ="), script_line("const fmtBytes ="), export_constants()]
                  + [function_source(n) for n in names])
        + f"\nprocess.stdout.write(buildExportHtml({json.dumps(data)}, {json.dumps(drawings)}));\n",
        encoding="utf-8")
    return subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60,
                          check=True).stdout


HOSTILE = '<script>alert(1)</script><img src=x onerror=alert(2)><a href="javascript:alert(3)">x</a>'


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_exported_file_has_no_script_and_escapes_every_text(tmp_path):
    data = {
        "report": ("# Vendor review\n\nSee " + HOSTILE + "\n\n| a | b |\n|---|---|\n| "
                   + HOSTILE.replace("|", "") + " | 2 |"),
        "report_truncated": False, "status": "completed", "finished_at": "2026-11-17T10:00:00+00:00",
        "artifacts": [
            {"filename": "prices" + HOSTILE + ".csv", "kind": "csv",
             "text": 'vendor,price\n"' + HOSTILE.replace('"', "'") + '",=1+1\n'},
            {"filename": "flow.mmd", "kind": "diagram", "text": "flowchart TD"},
            {"filename": "broken.mmd", "kind": "diagram", "text": HOSTILE},
            {"filename": "notes.md", "kind": "markdown", "text": "# Notes\n" + HOSTILE},
            {"filename": "pic.svg", "kind": "source", "text": "<svg onload=alert(4)><script>x()</script></svg>"},
            {"filename": "chart.png", "kind": "binary", "size": 2048},
        ],
    }
    svg = '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><text>é</text></svg>'
    out = build_export(tmp_path, data, [None, {"svg": svg, "width": 10, "height": 10}, None, None, None, None])
    assert out.startswith("<!doctype html>")
    assert ("<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; img-src data:; "
            "style-src 'unsafe-inline'\">") in out
    tags = {t.lower() for t in re.findall(r"<([a-zA-Z][a-zA-Z0-9]*)", out)}
    assert tags <= EXPORT_ALLOWED_TAGS, tags - EXPORT_ALLOWED_TAGS
    assert re.search(r"<[^>]*\son[a-z]+\s*=", out, re.I) is None  # no event handler attribute anywhere
    assert re.search(r"<[a-z][^>]*\b(href|src)\s*=\s*[\"']?\s*javascript:", out, re.I) is None
    assert out.count("&lt;script&gt;") >= 5  # every hostile text arrived as text
    assert "<title>Vendor review</title>" in out
    assert out.count("Vendor review") == 2  # the title and the header, not again from the report's own heading
    # the drawn diagram is a data: image; a diagram that could not be drawn is shown as source
    assert 'src="data:image/svg+xml;base64,' in out and 'width="10" height="10"' in out
    assert "The diagram could not be drawn, so its source is shown." in out
    assert "=1+1" in out and "not included in this page" in out


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_embedded_diagram_round_trips_as_utf8(tmp_path):
    svg = '<svg xmlns="http://www.w3.org/2000/svg"><text>Zürich → 東京</text></svg>'
    out = build_export(tmp_path, {"report": "", "artifacts": [{"filename": "d.mmd", "kind": "diagram", "text": "x"}]},
                       [{"svg": svg, "width": 5, "height": 5}])
    encoded = re.search(r'src="data:image/svg\+xml;base64,([^"]+)"', out).group(1)
    assert __import__("base64").b64decode(encoded).decode("utf-8") == svg


def test_export_is_control_only_and_never_puts_its_html_into_this_page():
    assert "if (!CONTROL) return null;" in function_source("exportBtn")
    run = function_source("exportJob")
    assert '"X-TaskWeave-Token": BOOT.token' in run
    assert 'new Blob([buildExportHtml(data, drawings)], {type: "text/html"})' in run
    for name in ("exportJob", "buildExportHtml", "exportArtifact", "exportCsv", "exportRow"):
        assert "innerHTML" not in function_source(name), name
