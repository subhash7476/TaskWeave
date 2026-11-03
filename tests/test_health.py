import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from taskweave_mcp import control, health, runner, settings

TOKEN = "t" * 43


@pytest.fixture
def profile(tmp_path, fake_bin, workspace):
    (workspace / "data.csv").write_text("a,b\n", encoding="utf-8")
    (tmp_path / "jobs").mkdir()
    return {"root": str(tmp_path), "workspace": "workspace", "jobs_dir": "jobs", "claude_bin": fake_bin}


def run(values):
    return health.run_checks(settings.profile_env(values), kind="profile")


def by_id(report):
    return {c["id"]: c for c in report["checks"]}


def add_job(jobs_dir, job_id, **meta):
    d = jobs_dir / job_id
    d.mkdir(parents=True)
    (d / "prompt.txt").write_text("Summarise data.csv", encoding="utf-8")
    (d / "metadata.json").write_text(json.dumps({"job_id": job_id, **meta}), encoding="utf-8")


def test_a_ready_profile_passes_every_check(profile):
    report = run(profile)
    checks = by_id(report)
    assert report["overall"] == "ok", report
    assert list(checks) == ["settings", "cli", "workspace", "data_dirs", "folders", "jobs_dir", "jobs"]
    assert checks["cli"]["summary"] == "Claude Code 9.9.9, signed in (fake)."
    assert checks["workspace"]["summary"] == "1 item at the top level."
    assert checks["jobs_dir"]["summary"] == "Exists and is writable."
    assert checks["jobs"]["summary"] == "No jobs yet."
    assert any("Permission cap: read_only" in line for line in checks["settings"]["details"])


def test_account_details_from_the_cli_are_not_returned(profile):
    assert "someone@example.com" not in json.dumps(run(profile))


def test_the_probe_file_is_removed(profile, tmp_path):
    run(profile)
    assert list((tmp_path / "jobs").iterdir()) == []


def test_signed_out_cli_fails(profile, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_AUTH", "out")
    cli = by_id(run(profile))["cli"]
    assert cli["status"] == "fail"
    assert "not signed in" in cli["summary"]


def test_cli_without_auth_status_is_only_a_warning(profile, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_AUTH", "missing")
    report = run(profile)
    assert by_id(report)["cli"]["status"] == "warn"
    assert report["overall"] == "warn"


def test_cli_missing_a_required_flag_fails(profile, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_HELP_OMIT", "--disallowedTools")
    cli = by_id(run(profile))["cli"]
    assert cli["status"] == "fail"
    assert "too old" in cli["summary"]
    assert "--disallowedTools" in cli["details"][-1]


def test_missing_cli_path_is_reported_on_the_cli_card(profile, tmp_path):
    report = run({**profile, "claude_bin": str(tmp_path / "nope" / "claude.exe")})
    checks = by_id(report)
    assert checks["cli"]["status"] == "fail"
    assert "Claude CLI does not point to an executable file" in checks["cli"]["summary"]
    assert checks["settings"]["status"] == "fail"
    assert checks["settings"]["details"] == []  # the problem is not repeated there


def test_missing_workspace_uses_the_settings_label(profile):
    report = run({**profile, "workspace": "gone"})
    checks = by_id(report)
    assert report["overall"] == "fail"
    assert checks["workspace"]["status"] == "fail"
    assert checks["workspace"]["summary"].startswith("Workspace does not exist")
    assert "TASKWEAVE_" not in json.dumps(checks["workspace"])
    assert checks["settings"]["summary"].startswith("The server would not start")


def test_empty_workspace_is_a_warning(profile, workspace):
    (workspace / "data.csv").unlink()
    ws = by_id(run(profile))["workspace"]
    assert ws["status"] == "warn"
    assert "empty" in ws["summary"]


def test_jobs_folder_that_does_not_exist_yet(profile):
    jobs = by_id(run({**profile, "jobs_dir": "later/jobs"}))["jobs_dir"]
    assert jobs["status"] == "warn"
    assert "Does not exist yet" in jobs["summary"]


def test_jobs_folder_inside_the_workspace_fails(profile):
    jobs = by_id(run({**profile, "jobs_dir": "workspace/jobs"}))["jobs_dir"]
    assert jobs["status"] == "fail"
    assert "must not be inside" in jobs["summary"]


def test_unwritable_jobs_folder_fails(profile, monkeypatch):
    monkeypatch.setattr(health, "_writable", lambda folder: "Access is denied")
    jobs = by_id(run(profile))["jobs_dir"]
    assert jobs["status"] == "fail"
    assert "Access is denied" in jobs["summary"]


def test_low_disk_space_is_a_warning(profile, monkeypatch):
    monkeypatch.setattr(health.shutil, "disk_usage", lambda p: type("U", (), {"free": 10_000_000})())
    assert by_id(run(profile))["jobs_dir"]["status"] == "warn"


def test_running_job_with_a_live_process(profile, tmp_path):
    pid = os.getpid()
    add_job(tmp_path / "jobs", "a" * 32, status="running", started_at="2026-01-01T00:00:00+00:00",
            pid=pid, pid_create_time=runner.process_create_time(pid))
    add_job(tmp_path / "jobs", "b" * 32, status="queued")
    report = run(profile)
    jobs = by_id(report)["jobs"]
    assert jobs["status"] == "ok"
    assert jobs["summary"] == "1 running, 1 queued"
    assert [(j["job_id"][0], j["process_alive"]) for j in report["active_jobs"]] == [("a", True), ("b", None)]


def test_running_job_whose_process_is_gone_is_a_warning(profile, tmp_path):
    add_job(tmp_path / "jobs", "c" * 32, status="running", pid=os.getpid(), pid_create_time=1.0)
    report = run(profile)
    jobs = by_id(report)["jobs"]
    assert jobs["status"] == "warn"
    assert "no process is running it" in jobs["summary"]
    assert report["active_jobs"][0]["process_alive"] is False


def test_recent_failures_are_counted_and_old_ones_ignored(profile, tmp_path):
    now = datetime.now(timezone.utc)
    add_job(tmp_path / "jobs", "d" * 32, status="failed", reason="server_restarted",
            finished_at=(now - timedelta(hours=1)).isoformat())
    add_job(tmp_path / "jobs", "e" * 32, status="timed_out", finished_at=(now - timedelta(hours=2)).isoformat())
    add_job(tmp_path / "jobs", "f" * 32, status="failed", reason="old",
            finished_at=(now - timedelta(days=3)).isoformat())
    jobs = by_id(run(profile))["jobs"]
    assert jobs["status"] == "warn"
    assert "Failed in the last 24 hours: server_restarted (1), timed_out (1)." in jobs["details"]
    assert "3 jobs in this folder." in jobs["details"]


def test_environment_checks_name_the_variables(tmp_path, fake_bin):
    env = {"TASKWEAVE_WORKSPACE": str(tmp_path / "missing"), "TASKWEAVE_CLAUDE_BIN": fake_bin,
           "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs")}
    ws = by_id(health.run_checks(env, kind="environment"))["workspace"]
    assert ws["summary"].startswith("TASKWEAVE_WORKSPACE does not exist")


# ---------------------------------------------------------------- control center endpoint

@pytest.fixture
def client(tmp_path, profile):
    from starlette.testclient import TestClient

    path = tmp_path / "conf" / "taskweave.toml"
    settings.write_profiles(path, {"a": profile})
    app = control.create_control_app(path, tmp_path / "jobs", token=TOKEN)
    return TestClient(app, base_url="http://127.0.0.1:8765")


def get(client, query="", **headers):
    return client.get("/api/health" + query, headers={"X-TaskWeave-Token": TOKEN, **headers})


def test_endpoint_checks_a_profile(client):
    r = get(client, "?profile=a")
    assert r.status_code == 200
    body = r.json()
    assert body["target"] == {"kind": "profile", "name": "a"}
    assert body["overall"] == "ok"
    assert r.headers["cache-control"] == "no-store"


def test_endpoint_needs_the_control_token(client):
    assert client.get("/api/health?profile=a").status_code == 403
    assert get(client, "?profile=a", **{"X-TaskWeave-Token": "wrong"}).status_code == 403


def test_endpoint_refuses_other_origins_and_hosts(client):
    assert get(client, "?profile=a", Origin="http://evil.example").status_code == 403
    assert get(client, "?profile=a", Host="evil.example").status_code == 403


def test_endpoint_unknown_profile(client):
    assert get(client, "?profile=nope").status_code == 404


def test_endpoint_checks_the_environment(client, monkeypatch, tmp_path, fake_bin, workspace):
    for name in list(os.environ):
        if name.startswith(("TASKWEAVE_", "CLAUDE_BRIDGE_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("TASKWEAVE_WORKSPACE", str(workspace))
    monkeypatch.setenv("TASKWEAVE_CLAUDE_BIN", fake_bin)
    monkeypatch.setenv("TASKWEAVE_JOBS_DIR", str(tmp_path / "jobs"))
    body = get(client).json()
    assert body["target"] == {"kind": "environment", "name": None}
    assert body["overall"] == "ok", body


def test_an_npm_shim_gets_the_native_install_hint():
    shim = ("Claude CLI resolves to a .cmd/.bat shim (C:/x/npm/claude.CMD). Windows would pass prompts "
            "through cmd.exe. Point Claude CLI at the native claude.exe instead.")
    check = health._cli_check({}, [shim])
    assert check["status"] == health.FAIL
    assert "install.ps1" in check["hint"] and "npm uninstall -g @anthropic-ai/claude-code" in check["hint"]
    other = health._cli_check({}, ["Claude Code CLI not found on PATH."])
    assert "install.ps1" not in other["hint"]
