"""The control center's Help page: the guide catalog, its routes and the files the wheel must carry."""

from pathlib import Path

import pytest

from taskweave_mcp import control, guides

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "t" * 43


@pytest.fixture
def client(tmp_path):
    from starlette.testclient import TestClient

    app = control.create_control_app(tmp_path / "taskweave.toml", tmp_path / "jobs", token=TOKEN)
    return TestClient(app, base_url="http://127.0.0.1:8765")


def entries():
    return [(slug, path) for _, items in guides.CATALOG for slug, _, _, path in items]


def test_every_catalog_entry_is_a_real_file_with_a_unique_slug():
    slugs = [slug for slug, _ in entries()]
    assert len(slugs) == len(set(slugs))
    for slug, path in entries():
        assert (ROOT / path).is_file(), f"{slug}: {path} is missing"


def test_every_numbered_user_guide_is_on_the_help_page():
    listed = {path for _, path in entries()}
    for guide in sorted((ROOT / "docs" / "guides").glob("[0-9][0-9]-*.md")):
        assert f"docs/guides/{guide.name}" in listed, f"{guide.name} is not in guides.CATALOG"


def test_the_wheel_carries_every_guide_in_the_repository_layout():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    include = data["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    for slug, path in entries():
        src = next((s for s in include if path == s or path.startswith(s + "/")), None)
        assert src is not None, f"{slug}: {path} is not packaged"
        assert include[src] + path[len(src):] == "taskweave_mcp/help/" + path


def test_unknown_or_path_like_slugs_read_nothing():
    for slug in ("nope", "../README", "..%2FREADME", "docs/guides/00-start-here.md", ""):
        assert guides.read_guide(slug) is None
    assert "TaskWeave" in guides.read_guide("start-here")["text"]


def test_guides_api_lists_groups_and_returns_text(client):
    data = client.get("/api/guides").json()
    headings = [g["heading"] for g in data["groups"]]
    assert headings[0] == "Getting started" and "Upkeep and troubleshooting" in headings
    first = data["groups"][0]["guides"][0]
    assert first["slug"] == "start-here" and first["available"] is True
    r = client.get("/api/guides/start-here")
    assert r.status_code == 200 and r.json()["path"] == "docs/guides/00-start-here.md"
    assert r.json()["text"].startswith("# Start here")
    assert client.get("/api/guides/missing").status_code == 404
    assert client.get("/api/guides/..%2F..%2Fpyproject.toml").status_code == 404


def test_guides_api_refuses_a_foreign_host(client):
    assert client.get("/api/guides", headers={"Host": "evil.example"}).status_code == 403
    assert client.get("/api/guides/start-here", headers={"Host": "evil.example"}).status_code == 403


def test_the_page_has_a_help_tab():
    page = (ROOT / "src" / "taskweave_mcp" / "viewer_page.html").read_text(encoding="utf-8")
    script = (ROOT / "src" / "taskweave_mcp" / "viewer_page.js").read_text(encoding="utf-8")
    assert 'data-view="help">Help</button>' in page
    assert "/api/guides" in script and 'v === "help"' in script
