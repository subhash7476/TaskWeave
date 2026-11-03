"""First-run setup: the tool-free test task, the `run-test` subcommand, the folder picker and the
control-center routes behind the wizard. The stub CLI stands in for Claude; the real one is never called."""

import json
import subprocess
import sys
import time

import pytest

from taskweave_mcp import __main__ as cli
from taskweave_mcp import claude_policy, control, onboarding, runner, settings, viewer
from taskweave_mcp.config import Config
from taskweave_mcp.jobs import JobManager
from taskweave_mcp.permissions import READ_ONLY, READ_WRITE

TOKEN = "t" * 43
ORIGIN = "http://127.0.0.1:8765"


@pytest.fixture
def passing(monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", onboarding.MARKER)


@pytest.fixture
def args_file(tmp_path, monkeypatch):
    path = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(path))
    return path


# ---------------------------------------------------------------- the tool-free policy

def test_tool_free_policy_removes_every_tool_and_names_none():
    flags = claude_policy.policy_for(READ_ONLY, tool_free=True).cli_flags
    assert flags[-2:] == ["--tools", ""]
    assert "--allowedTools" not in flags and "--disallowedTools" not in flags
    assert set(claude_policy.COMMON_FLAGS) <= set(flags)  # still restricted, no MCP, no prompts
    assert claude_policy.policy_for(READ_ONLY, tool_free=True).tools == ()


def test_tool_free_is_never_combined_with_a_broader_mode():
    with pytest.raises(ValueError):
        claude_policy.policy_for(READ_WRITE, tool_free=True)


def test_the_normal_policy_is_unchanged():
    assert "Read" in claude_policy.policy_for(READ_ONLY).tools


def test_assert_tool_free_rejects_any_command_that_carries_tools():
    good = runner.build_command("claude", "hi", READ_ONLY, tool_free=True)
    onboarding.assert_tool_free(good)
    for bad in (runner.build_command("claude", "hi", READ_ONLY),
                [*good, "--allowedTools", "Read"], [*good, "--add-dir=/x"]):
        with pytest.raises(onboarding.OnboardingError):
            onboarding.assert_tool_free(bad)
    with pytest.raises(onboarding.OnboardingError):
        onboarding.assert_tool_free(["claude", "-p", "hi"])


def test_a_client_cannot_ask_for_a_tool_free_job_over_mcp(make_config):
    """The MCP server never passes tool_free; the job manager also refuses it for a broader mode."""
    from taskweave_mcp.jobs import JobError

    manager = JobManager(make_config(max_permission_mode=READ_WRITE), start_watchdog=False)
    try:
        with pytest.raises(JobError) as exc:
            manager.submit("hi", permission_mode=READ_WRITE, tool_free=True)
        assert exc.value.code == "tool_free_unavailable"
    finally:
        manager.close()


# ---------------------------------------------------------------- run_test

def test_run_test_passes_with_the_expected_reply_and_cleans_up(tmp_path, workspace, fake_bin, passing, args_file):
    result = onboarding.run_test(workspace, tmp_path / "jobs", fake_bin, timeout=30)
    assert result["ok"] is True and result["status"] == "completed"
    assert onboarding.MARKER in result["reply"] and result["cli_version"] == "9.9.9 (Fake Claude)"
    assert not (tmp_path / "jobs" / onboarding.FOLDER_NAME).exists()  # removed after a pass
    seen = json.loads(args_file.read_text(encoding="utf-8"))
    argv = seen["argv"]
    assert argv[argv.index("--tools") + 1] == ""  # no tool exists
    assert "--allowedTools" not in argv and "--disallowedTools" not in argv
    assert argv[argv.index("--max-budget-usd") + 1] == "0.5"  # explicit cost cap
    assert "--model" not in argv and "--effort" not in argv and "--fallback-model" not in argv
    assert not any(a.startswith("--add-dir") for a in argv)
    assert seen["cwd"].endswith("workspace")


def test_run_test_ignores_taskweave_settings_in_the_environment(
    tmp_path, workspace, fake_bin, passing, args_file, monkeypatch,
):
    """Only the wizard's folders and CLI count: not a model, cost cap or data folder from the shell."""
    monkeypatch.setenv("TASKWEAVE_DEFAULT_MODEL", "some-model")
    monkeypatch.setenv("TASKWEAVE_MAX_COST_USD", "9")
    monkeypatch.setenv("TASKWEAVE_DATA_DIRS", str(tmp_path))
    monkeypatch.setenv("TASKWEAVE_STREAM_OUTPUT", "true")
    monkeypatch.setenv("TASKWEAVE_MAX_PERMISSION_MODE", "full_repository")
    result = onboarding.run_test(workspace, tmp_path / "jobs", fake_bin, timeout=30, max_cost_usd=0.03)
    assert result["ok"] is True
    argv = json.loads(args_file.read_text(encoding="utf-8"))["argv"]
    assert argv[argv.index("--max-budget-usd") + 1] == "0.03"
    assert "--model" not in argv and "stream-json" not in argv
    assert not any(a.startswith("--add-dir") for a in argv)
    assert "Bash" not in " ".join(argv)


def test_run_test_fails_when_the_reply_is_wrong_and_keeps_the_folder(tmp_path, workspace, fake_bin, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "something else")
    result = onboarding.run_test(workspace, tmp_path / "jobs", fake_bin, timeout=30)
    assert result["ok"] is False and result["status"] == "completed"
    assert "expected text" in result["reason"]
    assert (tmp_path / "jobs" / onboarding.FOLDER_NAME).is_dir()  # kept for a failure


def test_run_test_reports_a_cli_failure_without_host_paths(tmp_path, workspace, fake_bin, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "leak")
    result = onboarding.run_test(workspace, tmp_path / "jobs", fake_bin, timeout=30)
    assert result["ok"] is False and result["status"] == "failed"
    text = json.dumps(result)
    assert "sk-ant" not in text and "abc123def456" not in text  # redacted
    assert str(workspace) not in text and str(tmp_path) not in text


def test_run_test_marks_a_sign_in_refresh_error_as_worth_retrying(tmp_path, workspace, fake_bin, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "OAuth token refresh failed, try again")
    monkeypatch.setenv("FAKE_CLAUDE_IS_ERROR", "1")
    result = onboarding.run_test(workspace, tmp_path / "jobs", fake_bin, timeout=30)
    assert result["ok"] is False
    assert "fake provider error" in result["reason"]  # the CLI's own message, not just a status code
    assert onboarding._failure("OAuth token refresh failed")["retry"] is True
    assert onboarding._failure("bad flag")["retry"] is False


def test_run_test_enforces_the_timeout(tmp_path, workspace, fake_bin, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    started = time.monotonic()
    result = onboarding.run_test(workspace, tmp_path / "jobs", fake_bin, timeout=2)
    assert result["ok"] is False and result["status"] in ("timed_out", "failed")
    assert time.monotonic() - started < 40


def test_run_test_with_a_missing_workspace_does_not_start(tmp_path, fake_bin):
    result = onboarding.run_test(tmp_path / "nope", tmp_path / "jobs", fake_bin, timeout=30)
    assert result["ok"] is False and result["status"] == "not_started"
    assert str(tmp_path) not in result["reason"]
    assert not (tmp_path / "jobs" / onboarding.FOLDER_NAME).exists()


def test_the_throwaway_folder_is_invisible_to_jobs_and_retention(tmp_path, workspace, fake_bin, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "wrong")  # a failure keeps its folder
    jobs = tmp_path / "jobs"
    onboarding.run_test(workspace, jobs, fake_bin, timeout=30)
    assert (jobs / onboarding.FOLDER_NAME).is_dir()
    from starlette.testclient import TestClient

    listing = TestClient(viewer.create_viewer_app(jobs), base_url=ORIGIN).get("/api/threads").json()
    assert listing["count"] == 0  # not counted in the Jobs list
    manager = JobManager(Config(workspace=workspace, claude_bin=fake_bin, jobs_dir=jobs), start_watchdog=False)
    try:
        assert manager.list_jobs() == [] and manager.cleanup() == []
    finally:
        manager.close()
    assert (jobs / onboarding.FOLDER_NAME).is_dir()  # retention left it alone


def test_run_test_refuses_a_linked_test_folder(tmp_path, workspace, fake_bin):
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    link = jobs / onboarding.FOLDER_NAME
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available")
    result = onboarding.run_test(workspace, jobs, fake_bin, timeout=30)
    assert result["ok"] is False and result["status"] == "not_started"
    assert (target / "keep.txt").exists()  # nothing behind the link was deleted


def test_run_test_subcommand_prints_one_json_line_and_sets_the_exit_code(
    tmp_path, workspace, fake_bin, passing, capsys,
):
    code = cli.main(["run-test", "--workspace", str(workspace), "--jobs-dir", str(tmp_path / "jobs"),
                     "--claude-bin", fake_bin, "--timeout", "30"])
    out = capsys.readouterr().out.strip().splitlines()
    assert code == 0 and json.loads(out[-1])["ok"] is True
    assert cli.main(["run-test", "--workspace", str(workspace), "--jobs-dir", str(tmp_path / "jobs"),
                     "--timeout", "0"]) == 2


# ---------------------------------------------------------------- folder picker

def test_list_folders_returns_real_subfolders_only(tmp_path):
    (tmp_path / "b").mkdir()
    (tmp_path / "A").mkdir()
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")
    data = onboarding.list_folders(str(tmp_path))
    assert data["folders"] == ["A", "b"] and data["parent"] == str(tmp_path.parent.resolve())
    assert data["truncated"] is False


def test_list_folders_skips_links_and_rejects_bad_paths(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    try:
        (tmp_path / "link").symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available")
    assert onboarding.list_folders(str(tmp_path))["folders"] == ["real"]
    for bad in ("relative/path", "../up"):
        with pytest.raises(onboarding.OnboardingError):
            onboarding.list_folders(bad)
    # a folder that does not exist yet falls back to its nearest existing parent
    assert onboarding.list_folders(str(tmp_path / "missing" / "deeper"))["path"] == str(tmp_path.resolve())


def test_list_folders_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(onboarding, "MAX_LISTED_FOLDERS", 3)
    for i in range(6):
        (tmp_path / f"d{i}").mkdir()
    data = onboarding.list_folders(str(tmp_path))
    assert len(data["folders"]) == 3 and data["truncated"] is True


def test_create_folder(tmp_path):
    target = tmp_path / "a" / "b"
    assert onboarding.create_folder(str(target)) == str(target.resolve()) and target.is_dir()
    assert onboarding.create_folder(str(target)) == str(target.resolve())  # already there is fine
    with pytest.raises(onboarding.OnboardingError):
        onboarding.create_folder("relative")


# ---------------------------------------------------------------- the runner the control center uses

def sleeper(seconds):
    return lambda argv: subprocess.Popen(
        [sys.executable, "-c", f"import time; time.sleep({seconds})"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)


def printer(payload):
    code = f"import sys; sys.stdout.write({payload!r})"
    return lambda argv: subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def wait_done(runner_, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = runner_.snapshot()
        if snap["state"] == "done":
            return snap["result"]
        time.sleep(0.05)
    raise AssertionError("the test runner did not finish")


def test_runner_allows_one_test_at_a_time(tmp_path):
    test_runner = onboarding.TestRunner(spawn=sleeper(1.5))
    assert test_runner.start("w", "j") is True
    assert test_runner.snapshot()["state"] == "running"
    assert test_runner.start("w", "j") is False  # a second click is refused
    wait_done(test_runner)
    assert test_runner.start("w", "j") is True  # and works again after it finished
    wait_done(test_runner)


def test_runner_rebuilds_the_result_and_caps_it(tmp_path):
    noisy = json.dumps({
        "ok": True, "status": "completed", "reply": "x" * 5000, "reason": "", "cli_version": "1.0",
        "retry": False, "raw_output": "SECRET-RAW", "path": "/home/user/ws",
    })
    test_runner = onboarding.TestRunner(spawn=printer("log line\n" + noisy + "\n"))
    test_runner.start("w", "j")
    result = wait_done(test_runner)
    assert result["ok"] is True and len(result["reply"]) <= onboarding.MAX_REPLY_CHARS
    assert set(result) == {"ok", "status", "reply", "reason", "cli_version", "retry"}
    assert "SECRET-RAW" not in json.dumps(result)


def test_runner_redacts_secrets_and_paths_in_the_relayed_result(tmp_path):
    raw = json.dumps({"ok": False, "status": "failed", "reply": "", "retry": False,
                      "reason": f"cannot read {tmp_path}\\x with ANTHROPIC_API_KEY=sk-ant-abcdefghijklmnopqrstuvwx"})
    test_runner = onboarding.TestRunner(spawn=printer(raw))
    test_runner.start(str(tmp_path), "j")
    text = json.dumps(wait_done(test_runner))
    assert str(tmp_path) not in text and "sk-ant-abcdefghijklmnop" not in text


def test_runner_without_a_result_line_is_a_failure():
    test_runner = onboarding.TestRunner(spawn=printer("no json here"))
    test_runner.start("w", "j")
    assert wait_done(test_runner)["ok"] is False


def test_runner_stops_a_test_that_overruns(monkeypatch):
    monkeypatch.setattr(onboarding, "RELAY_GRACE_SECONDS", 0)
    test_runner = onboarding.TestRunner(spawn=sleeper(60))
    test_runner.start("w", "j", timeout=1)
    result = wait_done(test_runner, timeout=30)
    assert result["ok"] is False and result["status"] == "timed_out"


def test_runner_reports_a_spawn_failure():
    def broken(argv):
        raise FileNotFoundError("nope")

    test_runner = onboarding.TestRunner(spawn=broken)
    test_runner.start("w", "j")
    assert wait_done(test_runner)["status"] == "not_started"


def test_runner_command_uses_this_interpreter_and_the_given_limits():
    argv = onboarding.TestRunner.command("W", "J", "C", 90, 0.04)
    assert argv[:4] == [sys.executable, "-m", "taskweave_mcp", "run-test"]
    assert argv[argv.index("--timeout") + 1] == "90" and argv[argv.index("--max-cost") + 1] == "0.04"
    assert argv[argv.index("--claude-bin") + 1] == "C"


# ---------------------------------------------------------------- control-center routes

@pytest.fixture
def client(tmp_path):
    from starlette.testclient import TestClient

    app = control.create_control_app(tmp_path / "conf" / "taskweave.toml", tmp_path / "jobs-default", token=TOKEN)
    return TestClient(app, base_url=ORIGIN)


def headers(**extra):
    return {"X-TaskWeave-Token": TOKEN, "Content-Type": "application/json", "Origin": ORIGIN, **extra}


def values(tmp_path, workspace, fake_bin):
    return {"workspace": str(workspace), "jobs_dir": str(tmp_path / "jobs"), "claude_bin": fake_bin}


def test_overview_carries_the_wizard_suggestions(client):
    data = client.get("/api/settings").json()["onboarding"]
    assert data["suggested_workspace"].endswith("TaskWeaveWorkspace")
    assert data["test_cost_usd"] == onboarding.DEFAULT_MAX_COST_USD
    assert {"taskweave_command", "default_settings_path", "home", "test_timeout_seconds"} <= set(data)


ROUTES = [
    ("get", "/api/onboarding/folders"),
    ("post", "/api/onboarding/folder"),
    ("post", "/api/onboarding/check"),
    ("post", "/api/onboarding/test"),
    ("get", "/api/onboarding/test"),
]


@pytest.mark.parametrize("method,path", ROUTES)
def test_every_wizard_route_needs_the_token(client, method, path):
    response = getattr(client, method)(path, headers={"Content-Type": "application/json"})
    assert response.status_code == 403


@pytest.mark.parametrize("method,path", ROUTES)
def test_every_wizard_route_refuses_a_foreign_origin_and_host(client, method, path):
    foreign = getattr(client, method)(path, headers=headers(Origin="http://evil.example"))
    assert foreign.status_code == 403
    rebound = getattr(client, method)(path, headers=headers(Host="evil.example"))
    assert rebound.status_code == 403


@pytest.mark.parametrize("path", ["/api/onboarding/folder", "/api/onboarding/check", "/api/onboarding/test"])
def test_wizard_writes_need_a_json_body(client, path):
    response = client.post(path, content="x=1", headers=headers(**{"Content-Type": "text/plain"}))
    assert response.status_code == 415


def test_folders_route_lists_and_reports_errors(client, tmp_path):
    (tmp_path / "one").mkdir()
    ok = client.get("/api/onboarding/folders", params={"path": str(tmp_path)}, headers=headers()).json()
    assert "one" in ok["folders"]
    bad = client.get("/api/onboarding/folders", params={"path": "relative"}, headers=headers())
    assert bad.status_code == 400 and "error" in bad.json()


def test_create_folder_route(client, tmp_path):
    target = tmp_path / "made"
    response = client.post("/api/onboarding/folder", content=json.dumps({"path": str(target)}), headers=headers())
    assert response.status_code == 200 and target.is_dir()
    assert client.post("/api/onboarding/folder", content=json.dumps({"path": 5}), headers=headers()).status_code == 400


def test_check_route_runs_health_on_unsaved_values(client, tmp_path, workspace, fake_bin):
    response = client.post("/api/onboarding/check", headers=headers(),
                           content=json.dumps({"values": values(tmp_path, workspace, fake_bin)}))
    body = response.json()
    assert response.status_code == 200 and body["checks"] and body["overall"] in ("ok", "warn", "fail")
    assert not (tmp_path / "conf" / "taskweave.toml").exists()  # nothing was saved


def test_check_route_reports_field_errors(client, tmp_path):
    bad = {"workspace": str(tmp_path / "missing"), "jobs_dir": str(tmp_path / "j")}
    response = client.post("/api/onboarding/check", headers=headers(), content=json.dumps({"values": bad}))
    assert response.status_code == 422 and "workspace" in response.json()["errors"]


def test_test_route_runs_the_subcommand_end_to_end(client, tmp_path, workspace, fake_bin, passing):
    response = client.post("/api/onboarding/test", headers=headers(),
                           content=json.dumps({"values": values(tmp_path, workspace, fake_bin)}))
    assert response.status_code == 202
    deadline = time.monotonic() + 60
    state = client.get("/api/onboarding/test", headers=headers()).json()
    while state["state"] != "done" and time.monotonic() < deadline:
        time.sleep(0.3)
        state = client.get("/api/onboarding/test", headers=headers()).json()
    assert state["state"] == "done", state
    assert state["result"]["ok"] is True and state["result"]["status"] == "completed"
    assert set(state["result"]) == {"ok", "status", "reply", "reason", "cli_version", "retry"}


def test_a_second_test_request_while_one_runs_is_refused(client, tmp_path, workspace, fake_bin, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    original = onboarding.TestRunner.command
    monkeypatch.setattr(onboarding.TestRunner, "command", staticmethod(
        lambda workspace_, jobs, cli, timeout, cost: original(workspace_, jobs, cli, 3, cost)))  # ends by itself
    body = json.dumps({"values": values(tmp_path, workspace, fake_bin)})
    assert client.post("/api/onboarding/test", headers=headers(), content=body).status_code == 202
    again = client.post("/api/onboarding/test", headers=headers(), content=body)
    assert again.status_code == 409 and "already running" in again.json()["error"]
    deadline = time.monotonic() + 60  # the stopped test must finish before the test ends
    while client.get("/api/onboarding/test", headers=headers()).json()["state"] != "done":
        assert time.monotonic() < deadline
        time.sleep(0.3)


def test_saving_the_wizard_values_uses_the_normal_profile_route(client, tmp_path, workspace, fake_bin):
    response = client.put("/api/settings/profiles/taskweave", headers=headers(),
                          content=json.dumps({"values": values(tmp_path, workspace, fake_bin)}))
    assert response.status_code == 200 and response.json()["created"] is True
    assert response.json()["launch"]["taskweave"].startswith("taskweave --profile taskweave --transport stdio")
    assert "taskweave" in settings.read_profiles(tmp_path / "conf" / "taskweave.toml")


def test_the_page_offers_the_wizard_only_in_the_control_center(client, tmp_path):
    from starlette.testclient import TestClient

    page = client.get("/").text + client.get("/page.js").text
    assert 'data-view="setup"' in page and "/api/onboarding/test" in page
    plain = TestClient(viewer.create_viewer_app(tmp_path), base_url=ORIGIN)
    assert plain.get("/api/onboarding/folders").status_code == 404


def test_the_wizard_starts_from_the_installers_starter_profile(client, tmp_path, workspace, fake_bin):
    assert client.get("/api/settings").json()["onboarding"]["prefill"] == {}
    starter = {"root": str(tmp_path), "workspace": "workspace", "jobs_dir": "jobs", "claude_bin": fake_bin}
    assert client.put("/api/settings/profiles/taskweave", headers=headers(),
                      content=json.dumps({"values": starter})).status_code == 200
    prefill = client.get("/api/settings").json()["onboarding"]["prefill"]
    assert prefill == {"workspace": str(workspace), "jobs_dir": str(tmp_path / "jobs"), "claude_bin": fake_bin}


@pytest.mark.parametrize("flag,suffix", [([], ""), (["--setup"], "#setup")])
def test_taskweave_control_can_open_the_setup_page(tmp_path, monkeypatch, flag, suffix):
    opened = []

    class Immediate:
        def __init__(self, delay, fn):
            self.fn = fn

        def start(self):
            self.fn()

    import uvicorn

    monkeypatch.setattr(control.threading, "Timer", Immediate)
    monkeypatch.setattr(control.webbrowser, "open", opened.append)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    argv = ["--config", str(tmp_path / "t.toml"), "--jobs-dir", str(tmp_path), "--port", "18766", *flag]
    assert control.main(argv) == 0
    assert opened == ["http://127.0.0.1:18766/" + suffix]


def test_run_test_passes_when_the_cli_prints_an_event_array(tmp_path, workspace, fake_bin, passing, monkeypatch):
    """Claude Code 2.1.317 prints every event as one JSON array with --restricted."""
    monkeypatch.setenv("FAKE_CLAUDE_EVENT_ARRAY", "1")
    result = onboarding.run_test(workspace, tmp_path / "jobs", fake_bin, timeout=30)
    assert result["ok"] is True and result["reply"] == onboarding.MARKER


def test_run_test_names_the_cost_cap_when_the_budget_runs_out(tmp_path, workspace, fake_bin, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_IS_ERROR", "1")
    monkeypatch.setenv("FAKE_CLAUDE_SUBTYPE", "error_max_budget_usd")
    result = onboarding.run_test(workspace, tmp_path / "jobs", fake_bin, timeout=30)
    assert result["ok"] is False and "cost cap" in result["reason"]
