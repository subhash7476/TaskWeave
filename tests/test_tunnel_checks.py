"""The Connect page's process checks and routes, against the stub CLI and the stub tunnel client.
The real tunnel client and OpenAI are never contacted. Windows-only checks run `cmd.exe` for real."""

import http.server
import json
import os
import shutil
import socketserver
import sys
import threading
import time
from pathlib import Path

import pytest

from taskweave_mcp import control, tunnel_checks, tunnel_setup
from taskweave_mcp.tool_names import TOOL_NAMES

HERE = Path(__file__).parent
TOKEN = "t" * 43
ORIGIN = "http://127.0.0.1:8765"
windows_only = pytest.mark.skipif(os.name != "nt", reason="needs cmd.exe")


@pytest.fixture
def stub_env(tmp_path, workspace, fake_bin, monkeypatch):
    monkeypatch.setenv("TASKWEAVE_WORKSPACE", str(workspace))
    monkeypatch.setenv("TASKWEAVE_CLAUDE_BIN", fake_bin)
    monkeypatch.setenv("TASKWEAVE_JOBS_DIR", str(tmp_path / "jobs"))


@pytest.fixture
def tunnel_client(tmp_path, monkeypatch):
    """The stub as ``tunnel-client.py`` (the checker accepts that suffix only in tests)."""
    monkeypatch.setattr(tunnel_checks, "ALLOWED_SUFFIXES", ("", ".exe", ".py"))
    folder = tmp_path / "tc"
    folder.mkdir()
    path = folder / "tunnel-client.py"
    shutil.copy(HERE / "fake_tunnel_client.py", path)
    return path


def real_command():
    """A tunnel command for the real TaskWeave in setup-check mode (forward slashes: the stub splits like a shell)."""
    return f"{Path(sys.executable).as_posix()} -m taskweave_mcp --transport stdio --setup-check"


# ---------------------------------------------------------------- environment and URLs

def test_child_environment_drops_keys_and_tokens():
    env = tunnel_checks.child_env({
        "PATH": "p", "CONTROL_PLANE_API_KEY": "k" * 20, "OPENAI_API_KEY": "k" * 20, "MY_TOKEN": "t" * 20,
        "GITHUB_PASSWORD": "x" * 20, "TASKWEAVE_WORKSPACE": "w", "SECRET_KEY": "s",
    })
    assert env == {"PATH": "p", "TASKWEAVE_WORKSPACE": "w"}


@pytest.mark.parametrize("url", ["http://127.0.0.1:8080/mcp", "http://localhost:51234/x", "http://[::1]:3000/",
                                 "http://127.0.0.2:65535/"])
def test_loopback_urls_are_accepted(url):
    tunnel_checks.check_loopback_url(url)


@pytest.mark.parametrize("url", [
    "http://10.1.2.3:8080/mcp", "http://example.com:8080/", "https://127.0.0.1:8080/", "http://127.0.0.1:80/",
    "http://127.0.0.1/", "http://127.0.0.1:99999/", "http://user:pw@127.0.0.1:8080/", "ftp://127.0.0.1:8080/",
    "http://127.0.0.1.evil.example:8080/", "http://0.0.0.0:8080/", "", None, 5, "http://127.0.0.1:8080/" + "a" * 300,
])
def test_other_urls_are_refused(url):
    with pytest.raises(ValueError):
        tunnel_checks.check_loopback_url(url)


class QuietServer(http.server.ThreadingHTTPServer):
    def server_bind(self):  # skip the resolver lookup of this machine's name (slow on some macOS runners)
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class Server:
    def __init__(self, handler):
        self.httpd = QuietServer(("127.0.0.1", 0), handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def serve(status=200, body=b"ready", headers=None, seen=None):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if seen is not None:
                seen.append(self.path)
            self.send_response(status)
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Server(Handler)


def test_a_loopback_request_ignores_proxy_environment_variables(monkeypatch):
    """A proxy variable must neither redirect nor break a loopback request (the dead proxy would refuse it)."""
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    server = serve()
    try:
        assert tunnel_checks.loopback_request(server.url + "readyz") == (200, "ready")
    finally:
        server.close()


def test_a_loopback_request_does_not_follow_redirects():
    seen = []
    server = serve(status=302, body=b"", headers={"Location": "http://10.9.9.9:8080/"}, seen=seen)
    try:
        status, _ = tunnel_checks.loopback_request(server.url)
    finally:
        server.close()
    assert status == 302 and seen == ["/"]


def test_a_loopback_request_caps_the_body():
    server = serve(body=b"x" * (tunnel_checks.MAX_BODY_BYTES * 3))
    try:
        _, body = tunnel_checks.loopback_request(server.url)
    finally:
        server.close()
    assert len(body) == tunnel_checks.MAX_BODY_BYTES


def test_a_refused_connection_is_an_oserror_and_a_bad_url_never_connects():
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]  # nothing listens here once the socket is closed
    with pytest.raises(OSError):
        tunnel_checks.loopback_request(f"http://127.0.0.1:{free}/")
    with pytest.raises(ValueError):
        tunnel_checks.loopback_request("http://10.1.2.3:8080/")


# ---------------------------------------------------------------- proving a launcher

READER = """
import sys, json
NAME = {name!r}
TOOLS = {tools!r}
INFO = {{"jsonrpc": "2.0", "id": 1, "result": {{"serverInfo": {{"name": NAME, "version": "9"}}}}}}
LISTED = {{"jsonrpc": "2.0", "id": 2, "result": {{"tools": [{{"name": t}} for t in TOOLS]}}}}
for raw in sys.stdin:
    if not raw.strip():
        continue
    method = json.loads(raw).get("method")
    if method == "initialize":
        print(json.dumps(INFO), flush=True)
    elif method == "tools/list":
        print(json.dumps(LISTED), flush=True)
"""


def script(name="TaskWeave", tools=None):
    from taskweave_mcp.tool_names import TOOL_NAMES

    return [sys.executable, "-c", READER.format(name=name, tools=list(TOOL_NAMES if tools is None else tools))]


def test_a_good_launcher_passes():
    result = tunnel_checks.prove_launcher(script())
    assert result["ok"] is True and result["lines"] == 2 and result["server_version"] == "9"
    assert result["tools_missing"] == [] and result["tools_extra"] == []


def test_the_expected_tools_come_from_the_registry_not_a_count():
    from taskweave_mcp.tool_names import TOOL_NAMES

    extra = tunnel_checks.prove_launcher(script(tools=[*TOOL_NAMES, "a_new_tool"]))
    assert extra["ok"] is True and extra["tools_extra"] == ["a_new_tool"]  # an added tool is not a failure
    missing = tunnel_checks.prove_launcher(script(tools=TOOL_NAMES[:-1]))
    assert missing["ok"] is False and missing["tools_missing"] == [TOOL_NAMES[-1]]


def test_a_launcher_offering_one_set_of_tool_names_passes():
    from taskweave_mcp import tool_names

    for choice in ("task", "research"):
        result = tunnel_checks.prove_launcher(script(tools=tool_names.names_for(choice)))
        assert result["ok"] is True and result["tools_missing"] == [] and result["tools_extra"] == [], choice
    half = tunnel_checks.prove_launcher(script(tools=tool_names.TASK_NAMES[:-2]))
    assert half["ok"] is False and half["tools_missing"] == sorted(tool_names.TASK_NAMES[-2:])


def test_something_that_is_not_taskweave_fails():
    result = tunnel_checks.prove_launcher(script(name="Other"))
    assert result["ok"] is False and "not TaskWeave" in result["reason"]


def test_nothing_on_stdout_points_at_the_log(tmp_path):
    log = tmp_path / "taskweave-stderr.log"
    log.write_text("Invalid TaskWeave configuration: workspace is missing", encoding="utf-8")
    result = tunnel_checks.prove_launcher([sys.executable, "-c", "pass"], log_path=log)
    assert result["ok"] is False and result["lines"] == 0
    assert "printed nothing" in result["reason"] and "Invalid TaskWeave configuration" in result["reason"]


def test_extra_stdout_lines_are_named_as_the_cause():
    result = tunnel_checks.prove_launcher([sys.executable, "-c", "print('hello'); print('world'); print('!')"])
    assert result["ok"] is False and result["lines"] == 3 and "instead of 2" in result["reason"]


def test_non_json_output_is_reported():
    result = tunnel_checks.prove_launcher([sys.executable, "-c", "print('hello'); print('world')"])
    assert result["ok"] is False and "not JSON" in result["reason"]


def test_a_launcher_that_hangs_is_stopped():
    started = time.monotonic()
    result = tunnel_checks.prove_launcher(
        [sys.executable, "-c", "import time; time.sleep(60)"], timeout=1.5)
    assert result["ok"] is False and "did not answer" in result["reason"]
    assert time.monotonic() - started < 30


def test_a_launcher_that_cannot_start_is_reported_without_a_path(tmp_path):
    result = tunnel_checks.prove_launcher([str(tmp_path / "missing.exe")], hide=[str(tmp_path)])
    assert result["ok"] is False and str(tmp_path) not in json.dumps(result)


def test_failure_text_is_redacted_scrubbed_and_capped(tmp_path):
    code = ("import sys; sys.stderr.write('ANTHROPIC_API_KEY=sk-ant-abcdefghijklmnopqrstuvwx at ' + "
            f"{str(tmp_path)!r} + ' ' + 'z' * 3000)")
    result = tunnel_checks.prove_launcher([sys.executable, "-c", code], hide=[str(tmp_path)])
    text = json.dumps(result)
    assert "sk-ant-abcdefghijklmnop" not in text and str(tmp_path) not in text
    assert len(result["reason"]) <= tunnel_checks.MAX_TEXT


def test_the_launcher_proof_runs_the_real_server_end_to_end(stub_env):
    result = tunnel_checks.prove_launcher([sys.executable, "-m", "taskweave_mcp", "--transport", "stdio",
                                           "--setup-check"])
    assert result["ok"] is True and result["tools"] == len(TOOL_NAMES) == 15


@windows_only
def test_a_generated_launcher_works_through_cmd_exe_with_a_space_in_its_path(tmp_path, stub_env, workspace):
    exe = Path(sys.executable).parent / "taskweave.exe"
    if not exe.is_file():
        pytest.skip("taskweave.exe is not installed next to this interpreter")
    folder = tmp_path / "with space" / "TaskWeave"
    text = tunnel_setup.launcher_text(
        taskweave_exe=str(exe), workspace=str(workspace), jobs_dir=str(tmp_path / "launcher-jobs"),
        claude_bin=os.environ["TASKWEAVE_CLAUDE_BIN"])
    path, _ = tunnel_setup.write_launcher(folder, text)
    result = tunnel_checks.prove_launcher(
        ["cmd.exe", "/d", "/c", str(path).replace("\\", "/"), "--setup-check"],
        log_path=folder / "taskweave-stderr.log")
    assert result["ok"] is True and result["lines"] == 2, result
    assert not (tmp_path / "launcher-jobs").exists()  # --setup-check never created the real jobs folder


@windows_only
def test_a_launcher_that_echoes_is_caught_through_cmd_exe(tmp_path):
    launcher = tmp_path / "bad.cmd"
    launcher.write_bytes(b"@echo off\r\necho this corrupts the MCP stream\r\nexit /b 0\r\n")
    result = tunnel_checks.prove_launcher(["cmd.exe", "/d", "/c", str(launcher).replace("\\", "/")])
    assert result["ok"] is False and result["lines"] == 1


# ---------------------------------------------------------------- finding and checking the tunnel client

def test_client_path_rules(tmp_path, monkeypatch):
    good = tmp_path / "tunnel-client.exe"
    good.write_bytes(b"x")
    assert tunnel_checks.check_client_path(str(good)) == good
    assert tunnel_checks.check_client_path(f'"{good}"') == good  # a pasted, quoted path
    for bad in ("", None, 5, "relative/tunnel-client.exe", str(tmp_path / "missing" / "tunnel-client.exe"),
                str(tmp_path), str(tmp_path / "other.exe"), str(tmp_path / "tunnel-client.cmd"), "x" * 1500):
        with pytest.raises(ValueError):
            tunnel_checks.check_client_path(bad)
    notes = tmp_path / "tunnel-client.txt"
    notes.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError):
        tunnel_checks.check_client_path(str(notes))


def test_client_path_refuses_links(tmp_path):
    real = tmp_path / "real.bin"
    real.write_bytes(b"x")
    try:
        (tmp_path / "tunnel-client.exe").symlink_to(real)
    except OSError:
        pytest.skip("symlinks are not available")
    with pytest.raises(ValueError):
        tunnel_checks.check_client_path(str(tmp_path / "tunnel-client.exe"))


def test_the_client_is_found_on_path_only_when_it_is_valid(tmp_path, monkeypatch):
    monkeypatch.setattr(tunnel_checks.shutil, "which", lambda name: None)
    assert tunnel_checks.find_client() is None
    good = tmp_path / "tunnel-client.exe"
    good.write_bytes(b"x")
    monkeypatch.setattr(tunnel_checks.shutil, "which", lambda name: str(good))
    assert tunnel_checks.find_client() == good
    monkeypatch.setattr(tunnel_checks.shutil, "which", lambda name: str(tmp_path / "gone" / "tunnel-client.exe"))
    assert tunnel_checks.find_client() is None


@pytest.mark.parametrize("version,supported,verified", [
    ("0.0.18+fake", True, True), ("0.0.17", True, True), ("0.0.19", True, True), ("0.0.20", True, False),
    ("0.0.16", False, False),
    ("not a version", False, False),
])
def test_client_version_applies_the_manifest(tunnel_client, monkeypatch, version, supported, verified):
    monkeypatch.setenv("FAKE_TC_VERSION", version)
    result = tunnel_checks.client_version(tunnel_client)
    assert result["supported"] is supported and result["verified"] is verified
    assert result["ok"] is (version != "not a version")


def test_a_tunnel_client_that_cannot_start_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(tunnel_checks, "ALLOWED_SUFFIXES", ("", ".exe", ".py"))
    broken = tmp_path / "tunnel-client.exe"
    broken.write_bytes(b"not an executable")
    result = tunnel_checks.client_version(broken)
    assert result["ok"] is False and result["supported"] is False and str(tmp_path) not in json.dumps(result)


# ---------------------------------------------------------------- dev proxy

def test_the_offline_proof_succeeds_through_the_stub_and_the_real_server(tunnel_client, stub_env):
    result = tunnel_checks.dev_proxy_proof(tunnel_client, real_command(), duration=30)
    assert result["ok"] is True and result["server_name"] == "TaskWeave" and result["status"] == 200


@pytest.mark.parametrize("shape", ["pretty", "line"])
def test_the_address_may_be_one_line_or_pretty_printed(tunnel_client, stub_env, monkeypatch, shape):
    """0.0.19 prints the proxy's JSON indented over several lines; earlier output was assumed to be one line."""
    monkeypatch.setenv("FAKE_TC_JSON", shape)
    result = tunnel_checks.dev_proxy_proof(tunnel_client, real_command(), duration=30)
    assert result["ok"] is True and result["status"] == 200


def test_a_command_that_cannot_start_gives_a_502_and_a_hint(tunnel_client, stub_env, tmp_path):
    result = tunnel_checks.dev_proxy_proof(tunnel_client, str(tmp_path / "nothing-here.exe"), duration=30)
    assert result["ok"] is False and result["status"] == 502 and "could not start" in result["hint"]


def test_a_backslash_path_breaks_exactly_as_the_readme_warns(tunnel_client, stub_env, tmp_path):
    """The stub splits like a Unix shell, so a backslash path fails and the forward-slash one works."""
    launcher = tmp_path / "x.cmd"
    launcher.write_text("x", encoding="utf-8")
    with_backslashes = f"{sys.executable} {launcher}"
    if os.name == "nt":
        result = tunnel_checks.dev_proxy_proof(tunnel_client, with_backslashes, duration=30)
        assert result["ok"] is False


def test_an_address_that_is_not_on_this_machine_is_never_requested(tunnel_client, stub_env, monkeypatch):
    monkeypatch.setenv("FAKE_TC_MODE", "hostile_url")

    def forbidden(*args, **kwargs):
        raise AssertionError("must not connect to a non-loopback address")

    result = tunnel_checks.dev_proxy_proof(tunnel_client, real_command(), duration=30, post=forbidden)
    assert result["ok"] is False and "not on this machine" in result["reason"]


def test_a_proxy_that_prints_no_address_fails(tunnel_client, stub_env, monkeypatch):
    monkeypatch.setenv("FAKE_TC_MODE", "no_url")
    started = time.monotonic()
    result = tunnel_checks.dev_proxy_proof(tunnel_client, real_command(), duration=60, timeout=24)
    assert result["ok"] is False and "did not report an address" in result["reason"]
    assert time.monotonic() - started < 40


def test_a_reply_from_another_server_is_not_a_pass(tunnel_client, stub_env, monkeypatch):
    monkeypatch.setenv("FAKE_TC_MODE", "other_server")
    result = tunnel_checks.dev_proxy_proof(tunnel_client, real_command(), duration=30)
    assert result["ok"] is False


def test_the_proxy_process_is_stopped_afterwards(tunnel_client, stub_env, monkeypatch):
    seen = {}
    real_popen = tunnel_checks.subprocess.Popen

    def spy(*args, **kwargs):
        seen["proc"] = real_popen(*args, **kwargs)
        return seen["proc"]

    monkeypatch.setattr(tunnel_checks.subprocess, "Popen", spy)
    tunnel_checks.dev_proxy_proof(tunnel_client, real_command(), duration=120)
    assert seen["proc"].poll() is not None  # it was asked to run for two minutes, and is gone


# ---------------------------------------------------------------- control-center routes

@pytest.fixture
def make_client(tmp_path):
    from starlette.testclient import TestClient

    def factory(windows=True, profiles=None):
        path = tmp_path / "conf" / "taskweave.toml"
        if profiles:
            from taskweave_mcp import settings

            settings.write_profiles(path, profiles)
        app = control.create_control_app(path, tmp_path / "jobs-default", token=TOKEN, windows=windows)
        return TestClient(app, base_url=ORIGIN)

    return factory


def headers(**extra):
    return {"X-TaskWeave-Token": TOKEN, "Content-Type": "application/json", "Origin": ORIGIN, **extra}


def post(client, path, body=None, **extra):
    return client.post(path, content=json.dumps(body or {}), headers=headers(**extra))


@pytest.fixture
def profile(tmp_path, workspace, fake_bin):
    return {"taskweave": {"workspace": str(workspace), "jobs_dir": str(tmp_path / "jobs"), "claude_bin": fake_bin}}


CONNECT_ROUTES = [("get", "/api/connect"), ("post", "/api/connect/launcher"), ("post", "/api/connect/prove"),
                  ("post", "/api/connect/tunnel-client"), ("post", "/api/connect/dev-proxy")]


@pytest.mark.parametrize("method,path", CONNECT_ROUTES)
def test_every_connect_route_needs_the_token_and_refuses_a_foreign_origin_and_host(make_client, method, path):
    client = make_client()
    assert getattr(client, method)(path, headers={"Content-Type": "application/json"}).status_code == 403
    assert getattr(client, method)(path, headers=headers(Origin="http://evil.example")).status_code == 403
    assert getattr(client, method)(path, headers=headers(Host="evil.example")).status_code == 403


@pytest.mark.parametrize("path", [p for m, p in CONNECT_ROUTES if m == "post"])
def test_connect_writes_need_a_json_body_and_are_windows_only(make_client, path):
    client = make_client()
    assert client.post(path, content="x=1", headers=headers(**{"Content-Type": "text/plain"})).status_code == 415
    assert post(make_client(windows=False), path).status_code == 400


def test_connect_state(make_client, profile):
    data = make_client(profiles=profile).get("/api/connect", headers=headers()).json()
    assert data["windows"] is True and data["profiles"] == ["taskweave"]
    assert data["launcher_name"] == "taskweave-stdio.cmd" and data["tools"] == list(TOOL_NAMES)
    assert data["manifest"]["floor"] == "0.0.17"
    assert make_client(windows=False).get("/api/connect", headers=headers()).json()["windows"] is False


def test_the_launcher_route_previews_writes_and_refuses_to_overwrite(make_client, profile, tmp_path):
    client = make_client(profiles=profile)
    folder = tmp_path / "launcher folder"
    body = {"profile": "taskweave", "folder": str(folder)}
    preview = post(client, "/api/connect/launcher", {**body, "preview": True}).json()
    assert preview["written"] is False and not folder.exists()
    assert "TASKWEAVE_WORKSPACE" in preview["text"] and preview["tunnel_command"].startswith("cmd.exe /d /c ")
    assert "\\" not in preview["tunnel_command"] and '"' in preview["tunnel_command"]  # forward slashes, quoted
    written = post(client, "/api/connect/launcher", body)
    assert written.status_code == 200 and written.json()["written"] is True
    assert (folder / "taskweave-stdio.cmd").is_file()
    again = post(client, "/api/connect/launcher", body)
    assert again.status_code == 409 and again.json()["written"] is False
    replaced = post(client, "/api/connect/launcher", {**body, "overwrite": True})
    assert replaced.status_code == 200 and replaced.json()["replaced"] is True
    assert (folder / "taskweave-stdio.cmd.bak").is_file()


def test_the_launcher_route_needs_a_saved_profile_and_a_full_folder(make_client, profile, tmp_path):
    client = make_client(profiles=profile)
    assert post(client, "/api/connect/launcher", {"profile": "nope", "folder": str(tmp_path)}).status_code == 422
    assert post(client, "/api/connect/launcher", {"folder": str(tmp_path)}).status_code == 422
    assert post(client, "/api/connect/launcher", {"profile": "taskweave", "folder": "relative"}).status_code == 400


def test_the_launcher_route_refuses_a_value_a_launcher_cannot_hold(make_client, tmp_path, workspace, fake_bin,
                                                                   monkeypatch):
    monkeypatch.setattr(tunnel_setup, "_short_path", lambda path: None)  # a drive with short names turned off
    odd = tmp_path / "wé"
    odd.mkdir()
    saved = {"workspace": str(odd), "jobs_dir": str(tmp_path / "j"), "claude_bin": fake_bin}
    client = make_client(profiles={"p": saved})
    response = post(client, "/api/connect/launcher", {"profile": "p", "folder": str(tmp_path / "out")})
    assert response.status_code == 422 and "ASCII" in response.json()["error"]
    assert not (tmp_path / "out").exists()


@windows_only
def test_on_windows_a_non_ascii_folder_is_written_as_its_real_short_name(make_client, tmp_path, fake_bin):
    odd = tmp_path / "wé"
    odd.mkdir()
    short = tunnel_setup._short_path(str(odd))
    saved = {"workspace": str(odd), "jobs_dir": str(tmp_path / "j"), "claude_bin": fake_bin}
    client = make_client(profiles={"p": saved})
    response = post(client, "/api/connect/launcher", {"profile": "p", "folder": str(tmp_path / "out")})
    if short is None or not short.isascii():  # this drive keeps no short names: the refusal is the right answer
        assert response.status_code == 422 and "ASCII" in response.json()["error"]
        return
    assert response.status_code == 200 and response.json()["written"] is True, response.json()
    text = (tmp_path / "out" / tunnel_setup.LAUNCHER_NAME).read_text(encoding="utf-8")
    assert text.isascii() and short in text and "wé" not in text


def test_the_profile_variant_refuses_a_settings_file_under_local_app_data(make_client, profile, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))  # the settings file lives under tmp_path/conf
    client = make_client(profiles=profile)
    response = post(client, "/api/connect/launcher",
                    {"profile": "taskweave", "variant": "profile", "folder": str(tmp_path / "out"), "preview": True})
    assert response.status_code == 422 and "LOCALAPPDATA" in response.json()["error"]


def test_a_jobs_folder_under_local_app_data_gets_a_warning(make_client, profile, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    client = make_client(profiles=profile)
    response = post(client, "/api/connect/launcher",
                    {"profile": "taskweave", "folder": str(tmp_path / "out"), "preview": True}).json()
    assert any("LOCALAPPDATA" in w for w in response["warnings"])


def test_prove_needs_a_written_launcher_and_runs_exactly_the_tunnel_command(make_client, tmp_path, monkeypatch):
    client = make_client()
    folder = tmp_path / "with space"
    assert post(client, "/api/connect/prove", {"folder": str(folder)}).status_code == 422
    folder.mkdir()
    (folder / "taskweave-stdio.cmd").write_bytes(b"@echo off\r\n")
    captured = {}

    def fake_prove(argv, **kwargs):
        captured.update(argv=argv, **kwargs)
        return {"ok": True, "lines": 2}

    monkeypatch.setattr(tunnel_checks, "prove_launcher", fake_prove)
    response = post(client, "/api/connect/prove", {"folder": str(folder)})
    assert response.status_code == 200 and response.json()["ok"] is True
    assert captured["argv"] == ["cmd.exe", "/d", "/c", (folder / "taskweave-stdio.cmd").as_posix().replace("\\", "/"),
                                "--setup-check"]
    assert captured["log_path"] == folder / "taskweave-stderr.log"


def test_only_one_check_runs_at_a_time(make_client, tmp_path, monkeypatch):
    client = make_client()
    (tmp_path / "taskweave-stdio.cmd").write_bytes(b"@echo off\r\n")
    started, release = threading.Event(), threading.Event()

    def slow(argv, **kwargs):
        started.set()
        release.wait(20)
        return {"ok": True}

    monkeypatch.setattr(tunnel_checks, "prove_launcher", slow)
    first = {}
    body = {"folder": str(tmp_path)}
    worker = threading.Thread(target=lambda: first.update(r=post(client, "/api/connect/prove", body)))
    worker.start()
    assert started.wait(20)
    second = post(client, "/api/connect/prove", {"folder": str(tmp_path)})
    release.set()
    worker.join(20)
    assert second.status_code == 409 and first["r"].status_code == 200


def test_the_client_route_validates_the_path_and_reports_the_version(make_client, tunnel_client, monkeypatch):
    client = make_client()
    assert post(client, "/api/connect/tunnel-client", {"path": "relative.exe"}).status_code == 400
    monkeypatch.setattr(tunnel_checks.shutil, "which", lambda name: None)
    assert post(client, "/api/connect/tunnel-client", {}).json() == {"found": False}
    data = post(client, "/api/connect/tunnel-client", {"path": str(tunnel_client)}).json()
    assert data["found"] is True and data["supported"] is True and data["verified"] is True
    assert data["version"] == "0.0.18"
    monkeypatch.setenv("FAKE_TC_VERSION", "0.0.16")
    old = post(client, "/api/connect/tunnel-client", {"path": str(tunnel_client)}).json()
    assert old["supported"] is False and "older than 0.0.17" in old["note"]


def test_the_dev_proxy_route_refuses_an_unsupported_version_and_runs_the_launcher_with_setup_check(
    make_client, tunnel_client, tmp_path, monkeypatch,
):
    client = make_client()
    folder = tmp_path / "launch dir"
    folder.mkdir()
    (folder / "taskweave-stdio.cmd").write_bytes(b"@echo off\r\n")
    body = {"path": str(tunnel_client), "folder": str(folder)}
    calls = []
    monkeypatch.setattr(
        tunnel_checks, "dev_proxy_proof", lambda exe, command, **kw: calls.append(command) or {"ok": True})

    monkeypatch.setenv("FAKE_TC_VERSION", "0.0.16")
    refused = post(client, "/api/connect/dev-proxy", body)
    assert refused.status_code == 422 and calls == [] and "older than 0.0.17" in refused.json()["reason"]

    monkeypatch.setenv("FAKE_TC_VERSION", "0.0.20")
    ok = post(client, "/api/connect/dev-proxy", body).json()
    assert ok["ok"] is True and ok["verified"] is False and "newer than" in ok["note"]  # allowed, with a note
    assert calls[0].startswith("cmd.exe /d /c ") and calls[0].endswith("--setup-check") and "\\" not in calls[0]
    assert '"' in calls[0]  # the folder has a space


def test_the_dev_proxy_route_needs_a_client_and_a_launcher(make_client, tunnel_client, tmp_path, monkeypatch):
    client = make_client()
    monkeypatch.setattr(tunnel_checks.shutil, "which", lambda name: None)
    assert post(client, "/api/connect/dev-proxy", {"folder": str(tmp_path)}).status_code == 422
    body = {"path": str(tunnel_client), "folder": str(tmp_path)}
    assert post(client, "/api/connect/dev-proxy", body).status_code == 422


def test_the_connect_page_is_in_the_control_center_only(make_client, tmp_path):
    from starlette.testclient import TestClient

    from taskweave_mcp import viewer

    client = make_client()
    page = client.get("/").text + client.get("/page.js").text
    assert 'data-view="connect"' in page and "/api/connect/prove" in page
    plain = TestClient(viewer.create_viewer_app(tmp_path), base_url=ORIGIN)
    assert plain.get("/api/connect").status_code == 404


EAGER_EXIT = """
import sys, json, os, threading
def reply(payload):
    print(json.dumps(payload), flush=True)
for raw in sys.stdin:
    method = json.loads(raw).get("method") if raw.strip() else None
    if method == "initialize":
        threading.Timer(0.3, reply, [{"jsonrpc": "2.0", "id": 1,
                                      "result": {"serverInfo": {"name": "TaskWeave"}}}]).start()
    elif method == "tools/list":
        threading.Timer(0.6, reply, [{"jsonrpc": "2.0", "id": 2, "result": {"tools": []}}]).start()
os._exit(0)  # a server that stops the moment its input ends, like the real one can
"""


def test_the_proof_keeps_stdin_open_until_both_replies_arrive():
    """Closing stdin right after the handshake made the real server exit before answering tools/list
    (found when the suite ran under load); the proof must wait for the replies."""
    result = tunnel_checks.prove_launcher([sys.executable, "-c", EAGER_EXIT], expected_tools=())
    assert result["lines"] == 2 and result["ok"] is True, result
