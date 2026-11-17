"""Mermaid diagrams in the viewer and control center (docs/architecture/diagram-rendering-design.md).

Server side: the pinned bundle, the sandboxed renderer frame and its CSP, and the main page's two CSP additions.
The page-script rules are in tests/test_viewer_page_script.py."""

import hashlib
import importlib.util
import re
from pathlib import Path

import pytest

from taskweave_mcp import control, settings, viewer

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "src" / "taskweave_mcp" / "static"
MAIN_CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
            "img-src blob:; frame-src 'self'")
FRAME_CSP = ("sandbox allow-scripts; default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
             "img-src data:; font-src 'none'; connect-src 'none'; frame-ancestors 'self'")


def vendor_script():
    spec = importlib.util.spec_from_file_location("vendor_mermaid", ROOT / "scripts" / "vendor_mermaid.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def viewer_client(tmp_path):
    from starlette.testclient import TestClient

    (tmp_path / "jobs").mkdir()
    return TestClient(viewer.create_viewer_app(tmp_path / "jobs"), base_url="http://127.0.0.1:8765")


@pytest.fixture
def control_client(tmp_path, fake_bin):
    from starlette.testclient import TestClient

    conf = tmp_path / "conf" / "taskweave.toml"
    settings.write_profiles(conf, {"a": {"root": str(tmp_path), "workspace": "workspace", "jobs_dir": "jobs",
                                         "claude_bin": fake_bin}})
    app = control.create_control_app(conf, tmp_path / "jobs", token="t" * 43)
    return TestClient(app, base_url="http://127.0.0.1:8765")


# ------------------------------------------------------------------ the pinned bundle

def test_the_vendored_bundle_matches_the_pinned_hash_and_version():
    module = vendor_script()
    assert module.VERSION == "11.17.2"
    assert hashlib.sha256((STATIC / "mermaid.min.js").read_bytes()).hexdigest() == module.BUNDLE_SHA256
    assert module.main(["--check"]) == 0  # the maintainer's check agrees, with no download


def test_the_bundle_ships_with_its_licence():
    licence = (STATIC / "mermaid-LICENSE.txt").read_text(encoding="utf-8")
    assert licence.startswith("The MIT License") and "Knut Sveidqvist" in licence


def test_the_bundled_dependencies_have_their_notices():
    notices = (STATIC / "mermaid-THIRD-PARTY-NOTICES.txt").read_text(encoding="utf-8")
    assert notices.startswith("Third-party notices for taskweave_mcp/static/mermaid.min.js")
    assert "Mermaid 11.17.2" in notices
    listed = {line[2:].split(" ", 1)[0] for line in notices.splitlines() if line.startswith("- ")}
    assert {"dompurify", "d3", "katex", "cytoscape", "dagre-d3-es", "khroma"} <= listed
    assert "not stated" not in notices  # every package names its licence


def test_the_vendor_script_downloads_from_the_registry_only_and_extracts_two_members():
    module = vendor_script()
    assert module.TARBALL_URL == "https://registry.npmjs.org/mermaid/-/mermaid-11.17.2.tgz"
    assert set(module.MEMBERS) == {"package/dist/mermaid.min.js", "package/LICENSE"}
    source = (ROOT / "scripts" / "vendor_mermaid.py").read_text(encoding="utf-8")
    assert "extractall" not in source
    hosts = set(re.findall(r"https://([^/\"'\s]+)", source))
    assert hosts == {"registry.npmjs.org"}, hosts


def test_the_bundle_needs_no_eval():
    bundle = (STATIC / "mermaid.min.js").read_text(encoding="utf-8")
    assert "new Function" not in bundle and re.search(r"(?<![\w.])eval\(", bundle) is None


def test_git_keeps_the_bundle_bytes_exact():
    attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "src/taskweave_mcp/static/mermaid.min.js -text -diff" in attributes


# ------------------------------------------------------------------ routes and CSP

@pytest.mark.parametrize("which", ["viewer_client", "control_client"])
def test_the_main_page_csp_gains_only_blob_images_and_own_frames(request, which):
    client = request.getfixturevalue(which)
    assert client.get("/").headers["content-security-policy"] == MAIN_CSP


@pytest.mark.parametrize("which", ["viewer_client", "control_client"])
def test_the_renderer_frame_is_sandboxed_and_offline(request, which):
    r = request.getfixturevalue(which).get("/diagram-frame")  # no token: it holds no job data
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == FRAME_CSP
    assert r.headers["x-content-type-options"] == "nosniff"
    assert re.findall(r'<script[^>]*src="([^"]+)"', r.text) == ["/static/mermaid.min.js", "/static/diagram_frame.js"]
    assert re.search(r"<script(?![^>]*\bsrc=)", r.text) is None  # no inline script


@pytest.mark.parametrize("path", ["/diagram-frame", "/static/mermaid.min.js", "/static/diagram_frame.js"])
def test_the_host_guard_applies(viewer_client, path):
    assert viewer_client.get(path, headers={"Host": "evil.example"}).status_code == 403


def test_only_the_two_named_scripts_are_served(viewer_client):
    r = viewer_client.get("/static/mermaid.min.js")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript")
    assert r.content == (STATIC / "mermaid.min.js").read_bytes()
    assert viewer_client.get("/static/diagram_frame.js").status_code == 200
    for name in ("mermaid-LICENSE.txt", "..%2fviewer.py", "%2e%2e%2fviewer.py", "other.js"):
        assert viewer_client.get(f"/static/{name}").status_code == 404, name


def test_the_frame_script_config_cannot_be_loosened():
    frame = (STATIC / "diagram_frame.js").read_text(encoding="utf-8")
    for setting in ('securityLevel: "strict"', "startOnLoad: false", "htmlLabels: false",
                    "suppressErrorRendering: true"):
        assert setting in frame, setting
    for loose in ('"loose"', '"antiscript"', '"sandbox"'):
        assert loose not in frame, loose
    assert "event.source !== window.parent" in frame
    assert "fetch(" not in frame and "XMLHttpRequest" not in frame


def test_the_wheel_and_sdist_checks_require_the_static_files():
    check = (ROOT / "scripts" / "check_dist.py").read_text(encoding="utf-8")
    for name in ("static/mermaid.min.js", "static/mermaid-LICENSE.txt", "static/diagram_frame.js",
                 "static/mermaid-THIRD-PARTY-NOTICES.txt"):
        assert f'{{PACKAGE}}/{name}"' in check, name
