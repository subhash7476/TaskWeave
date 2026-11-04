"""Start the control center in the background and stop it again (review item 3.6)."""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from taskweave_mcp import control, control_process

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def paths(tmp_path):
    config = tmp_path / "conf" / "taskweave.toml"
    config.parent.mkdir()
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    return config, jobs


def wait(predicate, seconds=20.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.2)
    return False


def test_stop_with_nothing_running_is_fine(paths):
    config, _ = paths
    assert control_process.stop(config) == (True, "No control center is running for this settings file.")


def test_a_stale_record_for_another_program_is_removed_and_never_signalled(paths):
    config, _ = paths
    control_process.state_path(config).write_text(json.dumps({"pid": os.getpid(), "port": 1}), encoding="utf-8")
    stopped, message = control_process.stop(config)
    assert stopped and "old record was removed" in message
    assert not control_process.state_path(config).exists()  # and this test process is still alive


def test_a_real_control_center_records_itself_and_stops(paths):
    config, jobs = paths
    port = free_port()
    proc = subprocess.Popen([sys.executable, "-m", "taskweave_mcp.control", "--config", str(config), "--jobs-dir",
                             str(jobs), "--port", str(port), "--no-open"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert wait(lambda: control_process.answers(port)), "the control center never answered"
        record = control_process.read_state(config)
        # On Windows a virtual environment's python.exe is a small launcher that starts the real interpreter
        # as its child, so the control center records the child's pid; stopping the child ends the launcher.
        launched = {proc.pid, *(child.pid for child in psutil.Process(proc.pid).children(recursive=True))}
        assert record["pid"] in launched and record["port"] == port
        assert control_process.is_control_center(record["pid"])
        stopped, message = control_process.stop(config)
        assert stopped and f"pid {record['pid']}" in message
        assert proc.wait(10) is not None
        assert not control_process.state_path(config).exists()
    finally:
        if proc.poll() is None:
            proc.kill()


def test_background_starts_one_without_a_window_then_reuses_it_and_stop_ends_it(paths, monkeypatch):
    config, jobs = paths
    port = free_port()
    opened = []
    monkeypatch.setattr(control.webbrowser, "open", opened.append)
    argv = ["--background", "--config", str(config), "--jobs-dir", str(jobs), "--port", str(port)]
    try:
        assert control.main(argv) == 0
        assert control_process.answers(port)
        pid = control_process.read_state(config)["pid"]
        assert control.main(argv) == 0  # the second call opens the running one
        assert control_process.read_state(config)["pid"] == pid
        assert opened == [f"http://127.0.0.1:{port}/"] * 2
    finally:
        assert control.main(["--stop", "--config", str(config)]) == 0
    assert wait(lambda: not control_process.answers(port), 10)


# ------------------------------------------------------------------ the installer's shortcuts

spec = importlib.util.spec_from_file_location("taskweave_install", ROOT / "scripts" / "taskweave_install.py")
ti = importlib.util.module_from_spec(spec)
sys.modules["taskweave_install"] = ti
try:
    spec.loader.exec_module(ti)
finally:
    sys.modules.pop("taskweave_install", None)


def test_linux_gets_two_menu_entries(tmp_path):
    control_bin, settings = tmp_path / "venv" / "bin" / "taskweave-control", tmp_path / "s.toml"
    written = ti.create_shortcuts(control_bin, settings, platform="linux", home=tmp_path)
    assert [Path(p).name for p in written] == ["taskweave-control.desktop", "taskweave-control-stop.desktop"]
    text = Path(written[0]).read_text(encoding="utf-8")
    assert f'Exec="{control_bin}" --background --config "{settings}"' in text and "Terminal=false" in text
    assert "--stop" in Path(written[1]).read_text(encoding="utf-8")


def test_macos_gets_two_runnable_command_files(tmp_path):
    written = ti.create_shortcuts(Path("/x/taskweave-control"), Path("/s.toml"), platform="darwin", home=tmp_path)
    assert [Path(p).name for p in written] == ["TaskWeave Control Center.command",
                                               "Stop TaskWeave Control Center.command"]
    for path in written:
        assert os.access(path, os.X_OK) or os.name == "nt"
    assert f'--background --config "{Path("/s.toml")}"' in Path(written[0]).read_text(encoding="utf-8")


def test_windows_writes_start_menu_links_through_powershell(tmp_path):
    seen = []

    class Done:
        returncode = 0

    written = ti.create_shortcuts(Path(r"C:\TW\venv\Scripts\taskweave-control.exe"),
                                  Path(r"D-drive-free\o'neil\s.toml"),
                                  platform="win32", environ={"APPDATA": r"C:\AppData"},
                                  run=lambda cmd: seen.append(cmd) or Done())
    command = seen[0]
    assert command[:4] == ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]
    script = command[4]
    assert "TaskWeave Control Center.lnk" in script and "Stop TaskWeave Control Center.lnk" in script
    assert "--background --config" in script and "--stop --config" in script
    assert "o''neil" in script, "single quotes are doubled inside PowerShell strings"
    assert "WindowStyle = 7" in script
    assert written and written[0].endswith("TaskWeave")


def test_a_failed_shortcut_never_fails_the_install(tmp_path, capsys):
    class Failed:
        returncode = 1

    assert ti.create_shortcuts(Path("c.exe"), Path("s.toml"), platform="win32", environ={},
                               home=tmp_path, run=lambda cmd: Failed()) == []
    assert "--background" in capsys.readouterr().out
