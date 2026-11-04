# ruff: noqa: F811
"""Stage 3, PR B2: the readiness light and the first-job watcher (docs/architecture/tunnel-pr-b-plan.md, 4.3).
Loopback only; nothing leaves this machine and nothing is written outside tmp_path."""

import json
import socket
from datetime import datetime, timedelta, timezone

import pytest
from conftest import wait_for
from test_tunnel_checks import (  # noqa: F401 - fixtures
    headers,
    make_client,
    profile,
    serve,
    tunnel_client,
)

from taskweave_mcp import tunnel_checks, tunnel_setup

UTC = timezone.utc
NOW = datetime(2026, 11, 2, 18, 0, 0, tzinfo=UTC)
SENTINEL = "SENTINEL-prompt-text-must-never-be-relayed"


def get(client, path, **params):
    return client.get(path, params=params, headers=headers())


# ---------------------------------------------------------------- pure helpers

def test_the_launcher_jobs_folder_is_read_back_and_a_profile_launcher_has_none():
    text = tunnel_setup.launcher_text(
        taskweave_exe=r"E:\Apps\venv\Scripts\taskweave.exe", workspace=r"E:\Apps\work", jobs_dir=r"E:\Jobs 100%\a")
    assert tunnel_setup.launcher_jobs_dir(text) == r"E:\Jobs 100%\a"
    profile_launcher = tunnel_setup.launcher_text(
        taskweave_exe=r"E:\Apps\venv\Scripts\taskweave.exe", profile="taskweave", config_path=r"E:\Apps\conf.toml",
        variant="profile")
    assert tunnel_setup.launcher_jobs_dir(profile_launcher) is None
    assert tunnel_setup.launcher_jobs_dir(None) is None and tunnel_setup.launcher_jobs_dir("") is None


@pytest.mark.parametrize("a,b,same", [
    (r"E:\Jobs", "e:/jobs/", True), (r"E:\Jobs", r"E:\Jobs2", False), (r"E:\Jobs", None, False), ("", "", False),
    (r"E:\A\B", r"E:\A", False),
])
def test_same_folder(a, b, same):
    assert tunnel_setup.same_folder(a, b) is same


@pytest.mark.parametrize("value", [
    "2026-11-02T17:59:00Z", "2026-11-02T17:59:00.123Z", "2026-11-02T17:59:00+00:00", "2026-11-02T19:59:00+02:00",
    "2026-11-02T17:59:00", "2026-11-02T18:03:00Z",
])
def test_since_is_accepted_in_common_iso_forms(value):
    moment = tunnel_setup.parse_since(value, now=NOW)
    assert moment.tzinfo is not None and moment <= NOW + timedelta(minutes=5)


@pytest.mark.parametrize("value", [
    "", "yesterday", "2026-11-02", "2026-11-02T18:10:00Z", "2099-01-01T00:00:00Z", "x" * 41, None, 5,
    "2026-13-45T25:61:61Z", "2026-11-02T17:59:00Z; drop table",
])
def test_since_is_refused_when_unreadable_or_in_the_future(value):
    with pytest.raises(tunnel_setup.LauncherError):
        tunnel_setup.parse_since(value, now=NOW)


# ---------------------------------------------------------------- readiness

def port_of(server):
    return server.httpd.server_address[1]


def test_a_plain_200_ready_is_ready_and_nothing_else_is():
    for status, body, state in [(200, b"ready", "ready"), (200, b"ready\n", "ready"), (200, b"READY", "ready"),
                                (200, b"starting", "not_ready"), (503, b"not ready", "not_ready"),
                                (404, b"", "not_ready"), (500, b"boom", "not_ready")]:
        server = serve(status=status, body=body)
        try:
            result = tunnel_checks.readiness(port_of(server))
        finally:
            server.close()
        assert result["state"] == state, (status, body, result)
        assert result["status"] == status
        if state == "not_ready":
            assert result["reason"]


def test_a_port_nobody_listens_on_is_down():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    result = tunnel_checks.readiness(port)
    assert result["state"] == "down" and result["status"] is None and "not running" in result["reason"]


def test_readiness_ignores_proxy_variables_and_never_follows_a_redirect(monkeypatch):
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")  # a dead proxy would refuse the request
    seen = []
    server = serve(body=b"ready", seen=seen)
    try:
        assert tunnel_checks.readiness(port_of(server))["state"] == "ready"
    finally:
        server.close()
    assert seen == ["/readyz"]
    elsewhere = serve(body=b"ready")
    redirecting = serve(status=302, body=b"", headers={"Location": elsewhere.url + "readyz"})
    try:
        assert tunnel_checks.readiness(port_of(redirecting))["state"] == "not_ready"  # the 302 itself, not followed
    finally:
        redirecting.close()
        elsewhere.close()


def test_an_oversized_or_hostile_body_is_capped_and_scrubbed():
    server = serve(status=503, body=(b"x" * 200_000))
    try:
        result = tunnel_checks.readiness(port_of(server))
    finally:
        server.close()
    assert result["state"] == "not_ready" and len(result["reason"]) < 600


# ---------------------------------------------------------------- the first job

def make_job(root, job_id, created, status="completed", mode="read_only", prompt=SENTINEL):
    folder = root / job_id
    folder.mkdir(parents=True)
    (folder / "metadata.json").write_text(json.dumps({
        "job_id": job_id, "status": status, "created_at": created, "permission_mode": mode,
        "prompt_preview": prompt}), encoding="utf-8")
    (folder / "prompt.txt").write_text(prompt, encoding="utf-8")
    (folder / "report.txt").write_text(prompt, encoding="utf-8")
    return folder


def test_only_jobs_created_after_the_start_are_reported_newest_first_and_without_their_content(tmp_path):
    before = NOW - timedelta(minutes=5)
    make_job(tmp_path, "a" * 32, before.isoformat())
    make_job(tmp_path, "b" * 32, (NOW + timedelta(seconds=5)).isoformat(), status="running")
    make_job(tmp_path, "c" * 32, (NOW + timedelta(seconds=30)).isoformat().replace("+00:00", "Z"), status="completed",
             mode="read_write")
    (tmp_path / "onboarding-test").mkdir()
    (tmp_path / "not-a-job").mkdir()
    (tmp_path / ("d" * 32)).write_text("a file, not a folder")
    found = tunnel_checks.jobs_since(tmp_path, NOW)
    assert found["folder_ok"] is True and found["count"] == 2 and found["completed"] is True
    assert [j["job_id"] for j in found["jobs"]] == ["c" * 8, "b" * 8]
    assert found["jobs"][0] == {"job_id": "c" * 8, "status": "completed", "mode": "read_write",
                                "created_at": (NOW + timedelta(seconds=30)).isoformat()}
    assert SENTINEL not in json.dumps(found)  # no prompt, preview or report is ever relayed


def test_a_job_that_is_not_finished_or_failed_does_not_count_as_completed(tmp_path):
    make_job(tmp_path, "a" * 32, (NOW + timedelta(seconds=1)).isoformat(), status="failed")
    make_job(tmp_path, "b" * 32, (NOW + timedelta(seconds=2)).isoformat(), status="running")
    found = tunnel_checks.jobs_since(tmp_path, NOW)
    assert found["count"] == 2 and found["completed"] is False


def test_unexpected_metadata_is_rebuilt_not_relayed(tmp_path):
    make_job(tmp_path, "a" * 32, (NOW + timedelta(seconds=1)).isoformat(), status="<script>x</script>", mode="root")
    folder = tmp_path / ("b" * 32)
    folder.mkdir()
    (folder / "metadata.json").write_text("{ not json", encoding="utf-8")
    nodate = make_job(tmp_path, "c" * 32, "yesterday")
    assert nodate.is_dir()
    found = tunnel_checks.jobs_since(tmp_path, NOW)
    assert found["jobs"] == [{"job_id": "a" * 8, "status": "unknown", "mode": None,
                              "created_at": (NOW + timedelta(seconds=1)).isoformat()}]


def test_the_list_is_limited_and_a_missing_folder_is_reported(tmp_path):
    for n in range(8):
        make_job(tmp_path, f"{n:032x}", (NOW + timedelta(seconds=n + 1)).isoformat())
    found = tunnel_checks.jobs_since(tmp_path, NOW, limit=3)
    assert found["count"] == 8 and len(found["jobs"]) == 3
    gone = tunnel_checks.jobs_since(tmp_path / "missing", NOW)
    assert gone == {"folder_ok": False, "jobs": [], "count": 0, "completed": False}


# ---------------------------------------------------------------- the routes

READY_ROUTES = [("/api/connect/ready", {}), ("/api/connect/first-job", {"profile": "taskweave"})]


@pytest.mark.parametrize("path,params", READY_ROUTES)
def test_both_routes_need_the_token_and_refuse_a_foreign_origin_and_host(make_client, path, params):
    client = make_client()
    assert client.get(path, params=params).status_code == 403
    assert client.get(path, params=params, headers=headers(Origin="http://evil.example")).status_code == 403
    assert client.get(path, params=params, headers=headers(Host="evil.example")).status_code == 403


@pytest.mark.parametrize("path,params", READY_ROUTES)
def test_both_routes_are_windows_only(make_client, path, params):
    assert make_client(windows=False).get(path, params=params, headers=headers()).status_code == 400


def test_the_ready_route_validates_the_port_and_defaults_to_the_profiles(
    make_client, tunnel_client, tmp_path, monkeypatch,
):
    seen = []
    monkeypatch.setattr(tunnel_checks, "readiness", lambda port, **kw: seen.append(port) or {
        "state": "ready", "status": 200, "reason": ""})
    client = make_client()
    for bad in ("80", "99999", "x", "8080;id", "-1", "1023"):
        assert get(client, "/api/connect/ready", port=bad).status_code == 400, bad
    assert seen == []
    assert get(client, "/api/connect/ready", folder=str(tmp_path)).json()["port"] == 8080
    assert get(client, "/api/connect/ready", port="8123").json() == {
        "state": "ready", "status": 200, "reason": "", "port": 8123}
    folder = tmp_path / "launch dir"
    folder.mkdir()
    (folder / "taskweave-stdio.cmd").write_bytes(b"@echo off\r\n")
    monkeypatch.setenv("FAKE_TC_VERSION", "0.0.19")
    body = {"path": str(tunnel_client), "folder": str(folder), "tunnel_id": "tunnel_" + "0123456789abcdef" * 2,
            "port": 8124}
    assert client.post("/api/connect/profile", content=json.dumps(body), headers=headers()).status_code == 200
    assert get(client, "/api/connect/ready", folder=str(folder)).json()["port"] == 8124
    assert seen[-1] == 8124


def test_the_ready_route_reads_a_real_listener_on_loopback(make_client):
    server = serve(body=b"ready")
    try:
        data = get(make_client(), "/api/connect/ready", port=str(port_of(server))).json()
    finally:
        server.close()
    assert data["state"] == "ready" and data["port"] == port_of(server)


def write_launcher_file(folder, jobs_dir, workspace=r"E:\Apps\work"):
    folder.mkdir(exist_ok=True)
    text = tunnel_setup.launcher_text(
        taskweave_exe=r"E:\Apps\venv\Scripts\taskweave.exe", workspace=str(workspace), jobs_dir=str(jobs_dir))
    (folder / "taskweave-stdio.cmd").write_bytes(text.encode("ascii"))


def test_first_job_needs_a_saved_profile_and_validates_since(make_client, profile, tmp_path):
    assert get(make_client(), "/api/connect/first-job", profile="taskweave").status_code == 422
    client = make_client(profiles=profile)
    assert get(client, "/api/connect/first-job", profile="nope").status_code == 422
    start = get(client, "/api/connect/first-job", profile="taskweave").json()
    assert start["jobs"] == [] and start["count"] == 0 and start["completed"] is False
    datetime.fromisoformat(start["since"])  # the server's own clock, so the page never depends on its own
    for bad in ("yesterday", "2099-01-01T00:00:00Z", "x" * 100, "../../etc", "2026-11-02T17:59:00Z;id"):
        assert get(client, "/api/connect/first-job", profile="taskweave", since=bad).status_code == 400, bad


def test_first_job_follows_the_launchers_folder_and_refuses_a_different_one(make_client, profile, tmp_path):
    client = make_client(profiles=profile)
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    folder = tmp_path / "launch dir"
    workspace = profile["taskweave"]["workspace"]  # a launcher written from this profile carries its workspace
    write_launcher_file(folder, jobs, workspace)
    since = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    make_job(jobs, "e" * 32, datetime.now(UTC).isoformat())
    make_job(jobs, "f" * 32, (datetime.now(UTC) - timedelta(hours=1)).isoformat())
    found = get(client, "/api/connect/first-job", profile="taskweave", folder=str(folder), since=since).json()
    assert found["count"] == 1 and found["jobs"][0]["job_id"] == "e" * 8 and found["completed"] is True
    assert SENTINEL not in json.dumps(found)

    write_launcher_file(folder, tmp_path / "other jobs", workspace)
    refused = get(client, "/api/connect/first-job", profile="taskweave", folder=str(folder), since=since)
    assert refused.status_code == 409 and "different jobs folder" in refused.json()["error"]


def test_first_job_refuses_a_launcher_written_from_older_settings(make_client, profile, tmp_path):
    client = make_client(profiles=profile)
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    folder = tmp_path / "launch dir"
    write_launcher_file(folder, jobs)  # a workspace that is not the saved profile's
    refused = get(client, "/api/connect/first-job", profile="taskweave", folder=str(folder),
                  since=(datetime.now(UTC) - timedelta(minutes=1)).isoformat())
    body = refused.json()
    assert refused.status_code == 409 and "older settings" in body["error"] and "workspace" in " ".join(body["drift"])


def test_first_job_with_a_profile_launcher_watches_the_saved_profiles_folder(make_client, profile, tmp_path):
    client = make_client(profiles=profile)
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    folder = tmp_path / "launch dir"
    folder.mkdir()
    text = tunnel_setup.launcher_text(
        taskweave_exe=r"E:\Apps\venv\Scripts\taskweave.exe", profile="taskweave", config_path=r"E:\Apps\conf.toml",
        variant="profile")
    (folder / "taskweave-stdio.cmd").write_bytes(text.encode("ascii"))
    since = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    make_job(jobs, "e" * 32, datetime.now(UTC).isoformat(), status="running")
    found = get(client, "/api/connect/first-job", profile="taskweave", folder=str(folder), since=since).json()
    assert found["count"] == 1 and found["completed"] is False


def test_first_job_works_against_a_job_folder_the_real_job_manager_wrote(make_client, profile, make_config):
    """One job made by the real job manager (stub CLI) is found by the watcher, without relaying its prompt."""
    from taskweave_mcp.jobs import JobManager

    client = make_client(profiles=profile)
    since = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
    manager = JobManager(make_config(), poll_interval=0.05)
    try:
        job_id = manager.submit(SENTINEL)["job_id"]
        assert wait_for(lambda: manager.get_status(job_id)["status"] == "completed", 30)
        found = get(client, "/api/connect/first-job", profile="taskweave", since=since).json()
    finally:
        manager.close()
    assert found["count"] == 1 and found["completed"] is True and found["jobs"][0]["job_id"] == job_id[:8]
    assert SENTINEL not in json.dumps(found)
