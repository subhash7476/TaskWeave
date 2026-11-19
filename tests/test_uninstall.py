"""Uninstall removes what the installer added and keeps the user's data (review item 3.7)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

from taskweave_mcp import maintenance

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


ti = load("taskweave_install", ROOT / "scripts" / "taskweave_install.py")
helpers = load("_installer_tests", ROOT / "tests" / "test_installer.py")


@pytest.fixture
def installed(monkeypatch, tmp_path):
    """A real install of a stand-in wheel into a throwaway home, with PATH links and menu entries."""
    if os.name == "nt":
        pytest.skip("the end-to-end uninstall test uses POSIX links; Windows parts are tested with fakes")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/bash")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    settings = tmp_path / "cfg" / "taskweave.toml"
    monkeypatch.setenv("DUMMY_SETTINGS", str(settings))
    monkeypatch.setenv("DUMMY_LOG", str(tmp_path / "calls.log"))
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    wheel = helpers.make_wheel(wheels, "1.0.0")
    root, workspace = tmp_path / "root", tmp_path / "work"
    args = argparse.Namespace(wheel=str(wheel), sha256=None, tag=None, root=str(root), workspace=str(workspace),
                              profile="taskweave", repo="o/r", no_open=True, pip_arg=["--no-index"],
                              accept_eula=True, gh=False, no_path=False, no_shortcuts=False)
    monkeypatch.setattr(ti.sys, "platform", "linux")
    assert ti.run_install(args) == 0
    return root, workspace, settings, home


def test_the_install_keeps_what_uninstall_needs(installed):
    root, _, settings, home = installed
    record = json.loads((root / "install.json").read_text(encoding="utf-8"))
    assert Path(record["installer"]).is_file() and record["installer"].startswith(str(root / "installer"))
    assert record["settings"] == str(settings) and record["settings_created"] is True
    assert record["base_python"] == sys.executable
    assert (home / ".local" / "bin" / "taskweave").is_symlink()
    assert len(record["shortcuts"]) == 2 and all(Path(p).is_file() for p in record["shortcuts"])
    report = (root / ti.REPORT_NAME).read_text(encoding="utf-8")  # item 5.3: kept locally, no paths
    assert json.loads(report)["outcome"] == "installed" and str(home.parent) not in report


def test_uninstall_removes_the_program_and_keeps_settings_jobs_and_workspace(installed, capsys):
    root, workspace, settings, home = installed
    (home / ".bashrc").write_text("# mine before\n" + (home / ".bashrc").read_text(encoding="utf-8") + "alias x=y\n",
                                  encoding="utf-8")
    assert ti.run_uninstall(root, assume_yes=True) == 0
    assert not (root / "venv").exists() and not (root / "installer").exists() and not (root / "install.json").exists()
    assert not (home / ".local" / "bin" / "taskweave").exists()
    assert not list((home / ".local" / "share" / "applications").glob("taskweave*"))
    rc = (home / ".bashrc").read_text(encoding="utf-8")
    assert ti.RC_MARK not in rc and ".local/bin" not in rc and "# mine before" in rc and "alias x=y" in rc
    assert settings.is_file() and (root / "jobs").is_dir() and workspace.is_dir()
    assert "were kept" in capsys.readouterr().out


def test_uninstall_with_remove_data_removes_settings_and_the_starter_jobs_but_never_the_workspace(installed):
    root, workspace, settings, _ = installed
    (workspace / "my-notes.txt").write_text("keep me", encoding="utf-8")
    assert ti.run_uninstall(root, remove_data=True, assume_yes=True) == 0
    assert not settings.exists() and not root.exists()
    assert (workspace / "my-notes.txt").read_text(encoding="utf-8") == "keep me"


def test_uninstall_asks_first_and_no_removes_nothing(installed):
    root, *_ = installed
    assert ti.run_uninstall(root, ask=lambda q: "no") == 1
    assert (root / "venv").is_dir() and (root / "install.json").is_file()


def test_a_foreign_command_with_our_name_is_never_removed(installed):
    root, _, _, home = installed
    link = home / ".local" / "bin" / "taskweave"
    link.unlink()
    link.write_text("someone else's", encoding="utf-8")
    ti.run_uninstall(root, assume_yes=True)
    assert link.read_text(encoding="utf-8") == "someone else's"


def test_uninstall_without_an_install_says_so(tmp_path):
    with pytest.raises(ti.InstallError, match="No TaskWeave install was found"):
        ti.run_uninstall(tmp_path, assume_yes=True)


def test_windows_listing_under_settings_apps(tmp_path):
    class Reg:
        HKEY_CURRENT_USER, REG_SZ, REG_DWORD = "HKCU", 1, 4

        def __init__(self):
            self.values, self.deleted = {}, []

        def CreateKey(self, hive, key):  # noqa: N802

            class Key:
                def __enter__(self):
                    return key

                def __exit__(self, *exc):
                    return False
            return Key()

        def SetValueEx(self, key, name, reserved, kind, value):  # noqa: N802
            self.values[name] = value

    reg = Reg()
    key = ti.register_uninstall(tmp_path, tmp_path / "installer" / "taskweave_install.py", "1.2.3", registry=reg)
    assert key == ti.UNINSTALL_KEY and reg.values["DisplayName"] == "TaskWeave"
    assert reg.values["DisplayVersion"] == "1.2.3" and reg.values["NoModify"] == 1
    assert "--uninstall" in reg.values["UninstallString"] and str(tmp_path) in reg.values["UninstallString"]


# ------------------------------------------------------------------ taskweave uninstall


def test_taskweave_uninstall_hands_over_to_the_kept_installer(tmp_path):
    root = tmp_path / "root"
    (root / "venv").mkdir(parents=True)
    (root / "installer").mkdir()
    installer = root / "installer" / "taskweave_install.py"
    installer.write_text("", encoding="utf-8")
    (root / "install.json").write_text(json.dumps({"base_python": sys.executable, "installer": str(installer)}),
                                       encoding="utf-8")
    seen = []
    code = maintenance.run_uninstall(True, True, prefix=str(root / "venv"), hand=lambda cmd: seen.append(cmd) or 0)
    assert code == 0
    assert seen == [[sys.executable, str(installer), "--uninstall", "--remove-data", "--yes", "--root",
                     str(root.resolve())]]


def test_taskweave_uninstall_outside_an_installer_install_explains(tmp_path, capsys):
    assert maintenance.run_uninstall(False, False, prefix=str(tmp_path / "venv"), hand=lambda c: 0) == 2
    assert "not installed by the TaskWeave installer" in capsys.readouterr().err


def test_the_windows_hand_over_opens_a_new_console_and_returns(monkeypatch):
    seen = {}
    monkeypatch.setattr(maintenance.subprocess, "Popen", lambda cmd, **kw: seen.update(cmd=cmd, **kw))
    assert maintenance.hand_over(["py", "i.py"], windows=True) == 0
    assert seen["cmd"] == ["py", "i.py"] and seen["creationflags"]


def test_the_subcommand_is_wired(monkeypatch):
    from taskweave_mcp import __main__ as cli

    seen = []
    monkeypatch.setattr(maintenance, "run_uninstall", lambda remove, yes: seen.append((remove, yes)) or 0)
    assert cli.main(["uninstall", "--yes"]) == 0
    assert seen == [(False, True)]


def test_the_delayed_python_delete_is_one_command_string(tmp_path):
    """A list would be quoted for the C runtime and reach cmd.exe as \\"...\\", which rmdir rejects."""
    folder = tmp_path / "Program Files" / "python"
    command = ti.delete_later_command(folder)
    assert isinstance(command, str)
    assert command.endswith(f'rmdir /s /q "{folder}"') and '\\"' not in command


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe and rmdir are Windows only")
def test_the_delayed_python_delete_removes_a_folder_with_a_space(tmp_path):
    import subprocess

    folder = tmp_path / "with space" / "python"
    (folder / "Lib").mkdir(parents=True)
    (folder / "python.exe").write_bytes(b"x")
    subprocess.run(ti.delete_later_command(folder, seconds=0), check=True, timeout=30,
                   stdin=subprocess.DEVNULL, capture_output=True)
    assert not folder.exists()
