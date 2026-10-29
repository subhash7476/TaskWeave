import json
import time
from pathlib import Path

import psutil
import pytest

from claude_research_bridge import runner


def wait_for(predicate, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def run(fake_bin, workspace, tmp_path, monkeypatch, mode="ok", prompt="hi", perm="read_only", **env):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    out, err = tmp_path / "stdout.txt", tmp_path / "stderr.txt"
    cmd = runner.build_command(fake_bin, prompt, perm)
    return runner.spawn(cmd, workspace, out, err), out, err


def test_ok_run_captures_output(fake_bin, workspace, tmp_path, monkeypatch):
    proc, out, _ = run(fake_bin, workspace, tmp_path, monkeypatch)
    assert proc.wait(timeout=30) == 0
    assert json.loads(out.read_text())["result"] == "BRIDGE_JOB_OK"


def test_failure_captures_stderr_and_code(fake_bin, workspace, tmp_path, monkeypatch):
    proc, _, err = run(fake_bin, workspace, tmp_path, monkeypatch, mode="fail", FAKE_CLAUDE_EXIT=7)
    assert proc.wait(timeout=30) == 7
    assert "something went wrong" in err.read_text()


def test_large_output(fake_bin, workspace, tmp_path, monkeypatch):
    proc, out, _ = run(fake_bin, workspace, tmp_path, monkeypatch, mode="large", FAKE_CLAUDE_LARGE_BYTES=500000)
    assert proc.wait(timeout=30) == 0
    assert len(json.loads(out.read_text())["result"]) == 500000


def test_cwd_is_workspace_and_bridge_env_stripped(fake_bin, workspace, tmp_path, monkeypatch):
    args_file = tmp_path / "args.json"
    for name, value in {
        "TASKWEAVE_AUTH_TOKEN": "topsecret", "TASKWEAVE_MAX_PERMISSION_MODE": "full_repository",
        "CLAUDE_BRIDGE_AUTH_TOKEN": "topsecret", "CLAUDE_BRIDGE_WORKSPACE": "/ws",
        "MODEL_CLI_MAX_PERMISSION_MODE": "full_repository", "MODEL_CLI_ALLOW_EDITS": "true",
    }.items():
        monkeypatch.setenv(name, value)
    proc, _, _ = run(fake_bin, workspace, tmp_path, monkeypatch, FAKE_CLAUDE_ARGS_FILE=args_file)
    assert proc.wait(timeout=30) == 0
    info = json.loads(args_file.read_text())
    assert Path(info["cwd"]).resolve() == workspace.resolve()
    assert info["bridge_env"] == []


def test_prompt_with_shell_metacharacters_is_one_argument(fake_bin, workspace, tmp_path, monkeypatch):
    args_file = tmp_path / "args.json"
    prompt = "line one; echo pwned | more\nsecond line"
    proc, _, _ = run(fake_bin, workspace, tmp_path, monkeypatch, prompt=prompt, FAKE_CLAUDE_ARGS_FILE=args_file)
    assert proc.wait(timeout=30) == 0
    argv = json.loads(args_file.read_text())["argv"]
    assert argv[0] == "-p"
    assert "echo pwned" in argv[1]


def test_cli_version(fake_bin):
    assert runner.get_cli_version(fake_bin) == "9.9.9 (Fake Claude)"
    assert runner.get_cli_version("no-such-binary-xyz") is None


def test_terminate_tree_kills_grandchild(fake_bin, workspace, tmp_path, monkeypatch):
    pidfile = tmp_path / "pids.txt"
    proc, _, _ = run(fake_bin, workspace, tmp_path, monkeypatch, mode="grandchild",
                     FAKE_CLAUDE_PIDFILE=pidfile, FAKE_CLAUDE_SLEEP=120)
    assert wait_for(pidfile.exists) and wait_for(lambda: pidfile.read_text().count(" ") == 1)
    _stub_pid, grandchild_pid = map(int, pidfile.read_text().split())
    assert psutil.pid_exists(grandchild_pid)

    targeted = runner.terminate_tree(proc.pid)

    assert grandchild_pid in targeted
    assert proc.wait(timeout=10) is not None
    assert wait_for(lambda: not psutil.pid_exists(grandchild_pid), 10)


def test_terminate_tree_on_missing_pid():
    assert runner.terminate_tree(2**22 + 12345) == []


def test_process_identity_check(fake_bin, workspace, tmp_path, monkeypatch):
    proc, _, _ = run(fake_bin, workspace, tmp_path, monkeypatch, mode="sleep", FAKE_CLAUDE_SLEEP=60)
    try:
        ct = runner.process_create_time(proc.pid)
        assert ct is not None
        assert runner.is_same_process(proc.pid, ct)
        assert not runner.is_same_process(proc.pid, ct - 3600)
        assert not runner.is_same_process(proc.pid, None)
    finally:
        runner.terminate_tree(proc.pid)


def test_wrap_prompt_modes():
    assert "READ-ONLY" in runner.wrap_prompt("task", "read_only")
    assert "READ-ONLY" not in runner.wrap_prompt("task", "read_write")
    assert "READ-ONLY" not in runner.wrap_prompt("task", "full_repository")
    assert "task" in runner.wrap_prompt("task", "read_only")


class _BrokenStatPath:
    name = "stdout.txt"

    def stat(self):
        raise OSError(13, "Permission denied")


def test_output_exceeded_stat_failure_is_explicit():
    with pytest.raises(runner.TruncationError, match="Could not inspect"):
        runner.output_exceeded(_BrokenStatPath(), 100)


def test_truncate_output_stat_failure_is_explicit():
    with pytest.raises(runner.TruncationError, match="Could not inspect"):
        runner.truncate_output(_BrokenStatPath(), 100, "stdout")
