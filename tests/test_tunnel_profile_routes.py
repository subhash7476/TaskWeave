# ruff: noqa: F811
"""Stage 3, PR B1: creating the tunnel profile and the start script, against the stub tunnel client.
The real tunnel client and OpenAI are never contacted; nothing is written outside tmp_path."""

import json
import os
import shutil
import socket
import subprocess
import sys

import pytest
from test_tunnel_checks import (  # noqa: F401 - fixtures
    HERE,
    ORIGIN,
    TOKEN,
    headers,
    make_client,
    post,
    profile,
    tunnel_client,
    windows_only,
)

from taskweave_mcp import tunnel_checks, tunnel_setup

TID = "tunnel_" + "0123456789abcdef" * 2
SENTINEL = "sk-SENTINEL-do-not-leak-0123456789"
ROUTES = [("post", "/api/connect/profile"), ("post", "/api/connect/start-script")]


@pytest.fixture
def record(tmp_path, monkeypatch):
    path = tmp_path / "record.jsonl"
    monkeypatch.setenv("FAKE_TC_RECORD", str(path))
    monkeypatch.setenv("FAKE_TC_VERSION", "0.0.19")

    def read():
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    return read


def ensure(tunnel_client, tmp_path, **overrides):
    values = dict(profile="taskweave", tunnel_id=TID, mcp_command="cmd.exe /d /c C:/x/taskweave-stdio.cmd",
                  profile_dir=tmp_path / "launch dir" / "tunnel-profiles", port=8091,
                  key_ref="env:CONTROL_PLANE_API_KEY")
    values.update(overrides)
    return tunnel_checks.ensure_profile(tunnel_client, **values)


# ---------------------------------------------------------------- the process helpers

def test_a_profile_is_created_once_in_the_chosen_folder_and_then_reused(tunnel_client, tmp_path, record, monkeypatch):
    monkeypatch.setenv("CONTROL_PLANE_API_KEY", SENTINEL)
    monkeypatch.setenv("OPENAI_API_KEY", SENTINEL)
    first = ensure(tunnel_client, tmp_path)
    assert first["ok"] is True and first["created"] is True and first["port"] == 8091
    assert first["tunnel_id"] == TID and first["key_reference"] == "env:CONTROL_PLANE_API_KEY"
    assert first["listed"] is True
    folder = tmp_path / "launch dir" / "tunnel-profiles"
    assert [p.name for p in folder.iterdir()] == ["taskweave.yaml"]
    second = ensure(tunnel_client, tmp_path)
    assert second["ok"] is True and second["created"] is False
    inits = [r for r in record() if r["argv"][0] == "init"]
    assert len(inits) == 1  # never run twice, so never needs --force
    assert all("--force" not in r["argv"] and "--profile-dir" in r["argv"] for r in inits)
    assert "--health-listen-addr" in inits[0]["argv"] and "127.0.0.1:8091" in inits[0]["argv"]


def test_the_child_environment_has_no_keys_even_when_this_process_has_them(
    tunnel_client, tmp_path, record, monkeypatch,
):
    monkeypatch.setenv("CONTROL_PLANE_API_KEY", SENTINEL)
    monkeypatch.setenv("OPENAI_API_KEY", SENTINEL)
    monkeypatch.setenv("MY_SERVICE_TOKEN", SENTINEL)
    assert ensure(tunnel_client, tmp_path)["ok"] is True
    seen = {name for r in record() for name in r["key_like_env"]}
    assert not seen & {"CONTROL_PLANE_API_KEY", "OPENAI_API_KEY", "MY_SERVICE_TOKEN"}


def test_a_port_in_use_stops_before_the_tunnel_client_runs(tunnel_client, tmp_path, record):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        result = ensure(tunnel_client, tmp_path, port=taken.getsockname()[1])
    assert result["ok"] is False and "already in use" in result["reason"]
    assert [r for r in record() if r["argv"][0] == "init"] == []


def test_the_tunnel_id_and_the_profile_folder_are_kept_out_of_failure_messages(tunnel_client, tmp_path, monkeypatch):
    folder = tmp_path / "launch dir" / "tunnel-profiles"  # what ensure() passes to the client, so what it may print
    monkeypatch.setattr(tunnel_checks, "_run_client",
                        lambda exe, args, **kw: (1, f"rejected {TID} while writing {folder}/x.yaml"))
    result = ensure(tunnel_client, tmp_path)
    assert result["ok"] is False and TID not in result["reason"] and str(folder) not in result["reason"]
    assert "<path>" in result["reason"]


def test_a_profile_without_a_key_reference_is_reported_not_defaulted(tunnel_client, tmp_path):
    folder = tmp_path / "launch dir" / "tunnel-profiles"
    folder.mkdir(parents=True)
    (folder / "taskweave.yaml").write_text('control_plane:\n  tunnel_id: "' + TID + '"\n', encoding="utf-8")
    result = ensure(tunnel_client, tmp_path)
    assert result["ok"] is False and "does not name where the runtime key comes from" in result["reason"]


def test_a_stub_run_without_a_profile_dir_fails_loudly_so_a_test_can_never_touch_the_real_home(tunnel_client):
    argv = [sys.executable, str(tunnel_client), "init", "--profile", "p"]
    done = subprocess.run(argv, capture_output=True, text=True)
    assert done.returncode == 3 and "--profile-dir is required" in done.stderr


# ---------------------------------------------------------------- the routes

@pytest.mark.parametrize("method,path", ROUTES)
def test_the_new_routes_need_the_token_and_refuse_a_foreign_origin_and_host(make_client, method, path):
    client = make_client()
    assert getattr(client, method)(path, headers={"Content-Type": "application/json"}).status_code == 403
    assert getattr(client, method)(path, headers=headers(Origin="http://evil.example")).status_code == 403
    assert getattr(client, method)(path, headers=headers(Host="evil.example")).status_code == 403


@pytest.mark.parametrize("method,path", ROUTES)
def test_the_new_routes_need_a_json_body_and_are_windows_only(make_client, method, path):
    assert make_client().post(path, content="x=1", headers=headers(**{"Content-Type": "text/plain"})).status_code == 415
    assert post(make_client(windows=False), path).status_code == 400


def launcher_folder(tmp_path):
    folder = tmp_path / "launch dir"
    folder.mkdir()
    (folder / "taskweave-stdio.cmd").write_bytes(b"@echo off\r\n")
    return folder


def test_the_profile_route_validates_before_it_runs_anything(make_client, tunnel_client, tmp_path, record):
    client = make_client()
    folder = launcher_folder(tmp_path)
    body = {"path": str(tunnel_client), "folder": str(folder), "tunnel_id": TID}
    assert post(client, "/api/connect/profile", {**body, "tunnel_id": "tunnel_short"}).status_code == 422
    assert post(client, "/api/connect/profile", {**body, "profile": "Bad Name"}).status_code == 422
    assert post(client, "/api/connect/profile", {**body, "port": 80}).status_code == 422
    relative = {**body, "key_source": "file", "key_file": "rel.txt"}
    assert post(client, "/api/connect/profile", relative).status_code == 422
    assert post(client, "/api/connect/profile", {**body, "key_source": "typed", "key": SENTINEL}).status_code == 422
    no_launcher = tmp_path / "empty"
    no_launcher.mkdir()
    assert post(client, "/api/connect/profile", {**body, "folder": str(no_launcher)}).status_code == 422
    assert record() == []  # nothing reached the tunnel client


def test_the_profile_route_has_no_field_for_the_key_and_ignores_extra_ones(
    make_client, tunnel_client, tmp_path, record,
):
    client = make_client()
    folder = launcher_folder(tmp_path)
    body = {"path": str(tunnel_client), "folder": str(folder), "tunnel_id": TID, "api_key": SENTINEL, "key": SENTINEL}
    response = post(client, "/api/connect/profile", body)
    assert response.status_code == 200
    assert SENTINEL not in response.text
    assert SENTINEL not in (folder / "tunnel-profiles" / "taskweave.yaml").read_text(encoding="utf-8")
    assert SENTINEL not in json.dumps(record())


def test_the_profile_route_refuses_clients_older_than_0_0_19(make_client, tunnel_client, tmp_path, record, monkeypatch):
    client = make_client()
    folder = launcher_folder(tmp_path)
    body = {"path": str(tunnel_client), "folder": str(folder), "tunnel_id": TID}
    monkeypatch.setenv("FAKE_TC_VERSION", "0.0.18+abc")
    old = post(client, "/api/connect/profile", body)
    assert old.status_code == 422 and "0.0.19" in old.json()["error"] and "README" in old.json()["error"]
    monkeypatch.setenv("FAKE_TC_VERSION", "0.0.16")
    assert "older than" in post(client, "/api/connect/profile", body).json()["error"]
    assert record() == []
    assert not (folder / "tunnel-profiles").exists()


def test_the_profile_route_creates_then_reuses_and_the_state_reads_it_back(
    make_client, tunnel_client, tmp_path, record,
):
    client = make_client()
    folder = launcher_folder(tmp_path)
    body = {"path": str(tunnel_client), "folder": str(folder), "tunnel_id": TID, "port": 8092}
    first = post(client, "/api/connect/profile", body).json()
    assert first["ok"] and first["created"] and first["tunnel_id"] == TID and first["port"] == 8092
    assert first["profile_dir"] == str(folder / "tunnel-profiles") and first["verified"] is True
    text = (folder / "tunnel-profiles" / "taskweave.yaml").read_text(encoding="utf-8")
    assert 'command: "cmd.exe /d /c ' in text and "\\" not in text.split("command:")[1]  # forward slashes
    assert '"' in text.split("command:")[1].split("\n")[0]  # the folder has a space
    assert post(client, "/api/connect/profile", body).json()["created"] is False
    state = client.get("/api/connect", params={"folder": str(folder)}, headers=headers()).json()
    assert state["tunnel_profile"] == {"name": "taskweave", "port": 8092, "tunnel_id": TID,
                                       "key_reference": "env:CONTROL_PLANE_API_KEY"}
    assert state["start_script_exists"] is False


def test_the_start_script_route_needs_a_profile_and_a_client(make_client, tunnel_client, tmp_path, monkeypatch):
    client = make_client()
    folder = launcher_folder(tmp_path)
    body = {"path": str(tunnel_client), "folder": str(folder)}
    assert "Create the tunnel profile first" in post(client, "/api/connect/start-script", body).json()["error"]
    monkeypatch.setattr(tunnel_checks.shutil, "which", lambda name: None)
    assert post(client, "/api/connect/start-script", {"folder": str(folder)}).status_code == 422


def test_the_start_script_route_previews_writes_and_refuses_to_overwrite(
    make_client, tunnel_client, tmp_path, record, monkeypatch,
):
    monkeypatch.setenv("CONTROL_PLANE_API_KEY", SENTINEL)
    client = make_client()
    folder = launcher_folder(tmp_path)
    body = {"path": str(tunnel_client), "folder": str(folder)}
    assert post(client, "/api/connect/profile", {**body, "tunnel_id": TID}).status_code == 200
    preview = post(client, "/api/connect/start-script", {**body, "preview": True}).json()
    assert preview["written"] is False and not (folder / "taskweave-tunnel.ps1").exists()
    assert preview["key_mode"] == "env" and "Read-Host -AsSecureString" in preview["text"]
    assert SENTINEL not in json.dumps(preview)
    written = post(client, "/api/connect/start-script", body)
    assert written.status_code == 200 and written.json()["written"] is True
    assert (folder / "taskweave-tunnel.ps1").is_file() and (folder / "taskweave-tunnel.cmd").is_file()
    assert (folder / "taskweave-tunnel.ps1").read_bytes().decode("ascii") == preview["text"]
    again = post(client, "/api/connect/start-script", body)
    assert again.status_code == 409 and again.json()["written"] is False
    replaced = post(client, "/api/connect/start-script", {**body, "overwrite": True})
    assert replaced.status_code == 200 and replaced.json()["replaced"] is True
    assert (folder / "taskweave-tunnel.ps1.bak").is_file()
    assert client.get("/api/connect", params={"folder": str(folder)}, headers=headers()).json()["start_script_exists"]


def test_a_profile_made_with_a_key_file_gets_a_script_that_never_prompts(make_client, tunnel_client, tmp_path, record):
    client = make_client()
    folder = launcher_folder(tmp_path)
    key_file = tmp_path / "keys" / "runtime.txt"
    key_file.parent.mkdir()
    key_file.write_text(SENTINEL, encoding="utf-8")
    body = {"path": str(tunnel_client), "folder": str(folder), "tunnel_id": TID,
            "key_source": "file",
            # a Windows-absolute path is required, so off Windows a fixed one stands in (the file is never opened)
            "key_file": str(key_file) if os.name == "nt" else "C:\\Keys\\runtime.txt"}
    made = post(client, "/api/connect/profile", body).json()
    assert made["ok"] and made["key_reference"].startswith("file:")
    ask = {"path": str(tunnel_client), "folder": str(folder), "preview": True}
    script = post(client, "/api/connect/start-script", ask).json()
    assert script["key_mode"] == "file" and "Read-Host" not in script["text"]
    assert SENTINEL not in script["text"]  # the file's content is never read


# ---------------------------------------------------------------- the generated script, in a real PowerShell

def powershells():
    return [exe for exe in (shutil.which("powershell"), shutil.which("pwsh")) if exe]


@windows_only
@pytest.mark.parametrize("exe", powershells() or ["none"])
def test_the_start_script_runs_doctor_then_run_with_the_exit_policy_set(exe, tmp_path, monkeypatch, tunnel_client):
    if exe == "none" or not str(tmp_path).isascii():
        pytest.skip("needs PowerShell and an ASCII temp path")
    shim = tmp_path / "tunnel-client.cmd"
    shim.write_text(f'@"{sys.executable}" "{tunnel_client}" %*\r\n', encoding="ascii")
    profiles = tmp_path / "profiles"
    key_file = tmp_path / "key.txt"
    key_file.write_text("not-a-real-key", encoding="ascii")
    ref = "file:" + str(key_file).replace("\\", "/")
    init = [sys.executable, str(tunnel_client), "init", "--profile-dir", str(profiles), "--profile", "taskweave",
            "--tunnel-id", TID, "--mcp-command", "c", "--control-plane-api-key-ref", ref]
    subprocess.run(init, check=True)
    ps1 = tmp_path / "taskweave-tunnel.ps1"
    ps1.write_bytes(tunnel_setup.start_script_text(
        client=str(shim), profile="taskweave", profile_dir=str(profiles), key_ref=ref).encode("ascii"))
    log = tmp_path / "rec.jsonl"
    monkeypatch.setenv("FAKE_TC_RECORD", str(log))
    monkeypatch.delenv("MCP_STDIO_FAILURE_POLICY", raising=False)
    run = [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1)]
    done = subprocess.run(run, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    assert done.returncode == 0, done.stdout + done.stderr
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert [c["argv"][0] for c in calls] == ["doctor", "run"]
    assert all(c["failure_policy"] == "exit" for c in calls)
    assert "--profile-dir" in calls[1]["argv"] and "not-a-real-key" not in done.stdout + done.stderr

    log.unlink()
    monkeypatch.setenv("FAKE_TC_DOCTOR", "fail")  # a failing check must stop the script before run
    failed = subprocess.run(run, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    assert failed.returncode == 2 and "check failed" in failed.stdout
    assert [json.loads(line)["argv"][0] for line in log.read_text(encoding="utf-8").splitlines()] == ["doctor"]
