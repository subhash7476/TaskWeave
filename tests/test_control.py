import json

import pytest

from taskweave_mcp import control, settings, viewer

TOKEN = "t" * 43
JOB = "1" * 32


@pytest.fixture
def env(tmp_path, fake_bin, workspace):
    path = tmp_path / "conf" / "taskweave.toml"
    default_jobs = tmp_path / "jobs-default"
    profile_jobs = tmp_path / "jobs-a"
    for d, prompt in ((default_jobs, "default folder job"), (profile_jobs, "profile folder job")):
        (d / JOB).mkdir(parents=True)
        (d / JOB / "prompt.txt").write_text(prompt, encoding="utf-8")
        (d / JOB / "metadata.json").write_text(json.dumps({"job_id": JOB, "status": "completed"}), encoding="utf-8")
    values = {"root": str(tmp_path), "workspace": "workspace", "jobs_dir": "jobs-a", "claude_bin": fake_bin}
    settings.write_profiles(path, {"a": values})
    return path, default_jobs, values


@pytest.fixture
def client(env):
    from starlette.testclient import TestClient

    path, default_jobs, _ = env
    app = control.create_control_app(path, default_jobs, token=TOKEN)
    return TestClient(app, base_url="http://127.0.0.1:8765")


def put(client, name, values, **headers):
    base = {"X-TaskWeave-Token": TOKEN, "Content-Type": "application/json", "Origin": "http://127.0.0.1:8765"}
    return client.put(
        f"/api/settings/profiles/{name}",
        content=json.dumps({"values": values}),
        headers={**base, **headers},
    )


def test_page_carries_the_token_only_in_the_control_center(client, env):
    from starlette.testclient import TestClient

    page = client.get("/").text
    assert '"mode": "control"' in page and TOKEN in page
    plain = TestClient(viewer.create_viewer_app(env[1]), base_url="http://127.0.0.1:8765").get("/").text
    assert '"mode": "viewer"' in plain and "token" not in plain.split('id="taskweave-boot"', 1)[1][:80]


def test_read_settings(client, env):
    data = client.get("/api/settings").json()
    assert data["path"] == str(env[0]) and data["exists"] is True and data["error"] is None
    assert data["profiles"]["a"]["workspace"] == "workspace"
    assert data["launch"]["a"].startswith("taskweave --profile a --transport stdio --config ")
    assert {f["key"] for f in data["fields"]} >= {"root", "workspace", "jobs_dir", "models", "default_effort"}
    assert data["efforts"] == ["low", "medium", "high", "xhigh", "max"]


def test_save_creates_and_updates_profiles(client, env):
    path, _, values = env
    r = put(client, "b", {**values, "default_effort": "high", "models": ["claude-opus-5-5"]})
    assert r.status_code == 200 and r.json()["created"] is True
    assert settings.read_profiles(path)["b"]["default_effort"] == "high"
    r = put(client, "b", {**values, "default_effort": "low", "models": ["claude-opus-5-5"]})
    assert r.json()["restart_needed"] == []  # model settings apply to the next job
    r = put(client, "b", {**values, "jobs_dir": "jobs-b", "default_effort": "low"})
    assert r.json()["restart_needed"] == ["Jobs folder"]
    assert (path.parent / "taskweave.toml.bak").exists()


def test_invalid_values_are_reported_per_field_and_not_saved(client, env):
    path, _, values = env
    before = path.read_text(encoding="utf-8")
    r = put(client, "a", {**values, "workspace": "missing", "max_concurrent": "two"})
    assert r.status_code == 422 and "max_concurrent" in r.json()["errors"]
    r = put(client, "a", {**values, "workspace": "missing"})
    assert r.status_code == 422 and "Workspace does not exist" in r.json()["errors"]["workspace"]
    assert path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("headers, status", [
    ({"X-TaskWeave-Token": ""}, 403),
    ({"X-TaskWeave-Token": "wrong"}, 403),
    ({"Origin": "http://evil.example"}, 403),
    ({"Content-Type": "text/plain"}, 415),
    ({"Host": "evil.example"}, 403),
])
def test_writes_need_token_origin_json_and_local_host(client, env, headers, status):
    path, _, values = env
    before = path.read_text(encoding="utf-8")
    assert put(client, "a", {**values, "default_effort": "max"}, **headers).status_code == status
    assert path.read_text(encoding="utf-8") == before


def test_bad_names_and_delete(client, env):
    path, _, values = env
    assert put(client, "bad name", values).status_code == 400
    assert put(client, "..", values).status_code in (400, 404, 405)
    assert client.delete("/api/settings/profiles/a").status_code == 403  # no token
    r = client.delete("/api/settings/profiles/a", headers={"X-TaskWeave-Token": TOKEN})
    assert r.status_code == 200 and settings.read_profiles(path) == {}
    assert client.delete("/api/settings/profiles/a", headers={"X-TaskWeave-Token": TOKEN}).status_code == 404


def test_jobs_follow_the_chosen_profile(client):
    default = client.get("/api/threads").json()
    assert default["threads"][0]["title"] == "default folder job"
    chosen = client.get("/api/threads", params={"profile": "a"}).json()
    assert chosen["threads"][0]["title"] == "profile folder job"
    detail = client.get(f"/api/threads/{JOB}", params={"profile": "a"}).json()
    assert detail["turns"][0]["user_task"] == "profile folder job"
    assert client.get("/api/threads", params={"profile": "nope"}).status_code == 404


def test_broken_settings_file_is_shown_and_never_overwritten(client, env):
    path, _, values = env
    path.write_text("oops = [", encoding="utf-8")
    assert "not valid TOML" in client.get("/api/settings").json()["error"]
    assert put(client, "a", values).status_code == 409
    assert path.read_text(encoding="utf-8") == "oops = ["


def test_plain_viewer_has_no_settings_api(env):
    from starlette.testclient import TestClient

    c = TestClient(viewer.create_viewer_app(env[1]), base_url="http://127.0.0.1:8765")
    assert c.get("/api/settings").status_code == 404
    assert c.put("/api/settings/profiles/a", json={"values": {}}).status_code in (404, 405)

# ------------------------------------------------------------------ Claude Desktop config


def post_json(client, path, payload, **headers):
    base = {"X-TaskWeave-Token": TOKEN, "Content-Type": "application/json", "Origin": "http://127.0.0.1:8765"}
    return client.post(path, content=json.dumps(payload), headers={**base, **headers})


@pytest.fixture(autouse=True)
def claude_locations(env, monkeypatch):
    """The route tests write under tmp_path, so make those files Claude Desktop's own locations."""
    def known(**kwargs):
        return sorted(env[0].parent.glob("*/claude_desktop_config.json"))
    monkeypatch.setattr(control.claude_desktop, "candidate_paths", known)


def claude_config(env, name="claude", data=None):
    path = env[0].parent / name
    path.mkdir(parents=True, exist_ok=True)
    config = path / "claude_desktop_config.json"
    if data is not None:
        config.write_text(json.dumps(data), encoding="utf-8")
    return config


def test_claude_desktop_state_returns_candidates_and_the_server_entry(client, env, monkeypatch):
    config = claude_config(env, data={"mcpServers": {}})
    monkeypatch.setattr(control.claude_desktop, "candidates", lambda **kwargs: [
        {"path": str(config), "exists": True, "size": 18, "modified": "2026-11-03T00:00:00+00:00",
         "has_taskweave": False},
    ])
    response = client.get("/api/claude-desktop", params={"profile": "a"}, headers={"X-TaskWeave-Token": TOKEN})
    assert response.status_code == 200
    data = response.json()
    assert data["candidates"][0]["path"] == str(config)
    assert data["entry"]["args"][:2] == ["--profile", "a"]
    assert data["entry"]["args"][-2:] == ["--transport", "stdio"]
    assert client.get("/api/claude-desktop").status_code == 403


def test_claude_desktop_preview_and_apply_keep_other_servers_and_never_leak_values(client, env, monkeypatch):
    config = claude_config(env, data={"mcpServers": {"other": {"env": {"SECRET": "sentinel-value"}}}})
    original = config.read_bytes()
    monkeypatch.setattr(control.claude_desktop, "candidates", lambda **kwargs: [])

    preview = post_json(client, "/api/claude-desktop/preview", {"profile": "a", "path": str(config)})
    assert preview.status_code == 200
    data = preview.json()
    assert data["status"] == "new" and data["other_servers"] == ["other"]
    assert "sentinel-value" not in preview.text

    applied = post_json(client, "/api/claude-desktop/apply", {
        "profile": "a", "path": str(config), "config_hash": data["config_hash"], "confirm": True,
    })
    assert applied.status_code == 200 and applied.json()["status"] == "written"
    assert "sentinel-value" not in applied.text
    backup = config.parent / applied.json()["backup"]
    assert backup.read_bytes() == original
    new = json.loads(config.read_text(encoding="utf-8"))
    assert new["mcpServers"]["other"] == {"env": {"SECRET": "sentinel-value"}}
    assert "taskweave" in new["mcpServers"]

    again = post_json(client, "/api/claude-desktop/preview", {"profile": "a", "path": str(config)})
    assert again.json()["status"] == "unchanged"
    second = post_json(client, "/api/claude-desktop/apply", {
        "profile": "a", "path": str(config), "config_hash": again.json()["config_hash"], "confirm": True,
    })
    assert second.status_code == 200 and second.json()["status"] == "unchanged"
    assert second.json()["backup"] is None


def test_claude_desktop_different_entry_needs_replace_and_a_changed_file_is_a_409(client, env):
    config = claude_config(env, data={"mcpServers": {"taskweave": {"command": "old", "args": []}}})
    preview = post_json(client, "/api/claude-desktop/preview", {"profile": "a", "path": str(config)}).json()
    assert preview["status"] == "different"
    refused = post_json(client, "/api/claude-desktop/apply", {
        "profile": "a", "path": str(config), "config_hash": preview["config_hash"], "confirm": True,
    })
    assert refused.status_code == 409

    config.write_text(json.dumps({"mcpServers": {"other": {}}}), encoding="utf-8")
    changed = post_json(client, "/api/claude-desktop/apply", {
        "profile": "a", "path": str(config), "config_hash": preview["config_hash"], "confirm": True,
    })
    assert changed.status_code == 409 and changed.json()["code"] == "changed"


def test_claude_desktop_busy_replace_is_a_409_with_the_quit_message(client, env, monkeypatch):
    config = claude_config(env, data={"mcpServers": {}})
    preview = post_json(client, "/api/claude-desktop/preview", {"profile": "a", "path": str(config)}).json()

    def busy(*args, **kwargs):
        raise PermissionError("in use")

    monkeypatch.setattr(control.claude_desktop.os, "replace", busy)
    response = post_json(client, "/api/claude-desktop/apply", {
        "profile": "a", "path": str(config), "config_hash": preview["config_hash"], "confirm": True,
    })
    assert response.status_code == 409 and response.json()["code"] == "busy"
    assert "Quit it completely" in response.json()["error"]


@pytest.mark.parametrize("headers, status", [
    ({"X-TaskWeave-Token": ""}, 403),
    ({"X-TaskWeave-Token": "wrong"}, 403),
    ({"Origin": "http://evil.example"}, 403),
    ({"Content-Type": "text/plain"}, 415),
    ({"Host": "evil.example"}, 403),
])
def test_claude_desktop_writes_use_the_usual_guards(client, env, headers, status):
    config = claude_config(env, data={"mcpServers": {}})
    response = post_json(client, "/api/claude-desktop/preview",
                         {"profile": "a", "path": str(config)}, **headers)
    assert response.status_code == status


def test_claude_desktop_requests_need_a_profile_confirm_and_a_valid_hash(client, env):
    config = claude_config(env, data={"mcpServers": {}})
    assert post_json(client, "/api/claude-desktop/preview", {"path": str(config)}).status_code == 422
    assert post_json(client, "/api/claude-desktop/preview", {"profile": "a", "path": "relative"}).status_code == 409
    assert post_json(client, "/api/claude-desktop/apply", {
        "profile": "a", "path": str(config), "confirm": True,
    }).status_code == 400
    assert post_json(client, "/api/claude-desktop/apply", {
        "profile": "a", "path": str(config), "config_hash": "not-a-hash", "confirm": True,
    }).status_code == 400
    assert post_json(client, "/api/claude-desktop/apply", {
        "profile": "a", "path": str(config), "config_hash": None,
    }).status_code in (400, 409)


def test_claude_desktop_routes_refuse_a_file_claude_desktop_never_reads(client, env, monkeypatch):
    elsewhere = claude_config(env, data={"mcpServers": {}})
    monkeypatch.setattr(control.claude_desktop, "candidate_paths", lambda **kwargs: [])  # not a known location
    before = elsewhere.read_bytes()
    preview = post_json(client, "/api/claude-desktop/preview", {"profile": "a", "path": str(elsewhere)})
    assert preview.status_code == 409 and "not Claude Desktop's config file" in preview.json()["error"]
    applied = post_json(client, "/api/claude-desktop/apply", {
        "profile": "a", "path": str(elsewhere), "config_hash": None, "confirm": True})
    assert applied.status_code == 409 and "not Claude Desktop's config file" in applied.json()["error"]
    assert elsewhere.read_bytes() == before
    assert list(elsewhere.parent.iterdir()) == [elsewhere]  # no backup, no temporary file
