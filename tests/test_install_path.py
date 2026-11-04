"""The taskweave commands work in a new terminal after the install (review item 3.5)."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("taskweave_install", ROOT / "scripts" / "taskweave_install.py")
ti = importlib.util.module_from_spec(spec)
sys.modules["taskweave_install"] = ti
try:
    spec.loader.exec_module(ti)
finally:
    sys.modules.pop("taskweave_install", None)


def fake_venv(root: Path, windows: bool) -> Path:
    venv = root / "venv"
    folder = venv / ("Scripts" if windows else "bin")
    folder.mkdir(parents=True)
    for name in ti.COMMANDS:
        (folder / (name + (".exe" if windows else ""))).write_text(f"launcher {name}", encoding="utf-8")
    return venv


class FakeRegistry:
    HKEY_CURRENT_USER, KEY_READ, KEY_WRITE, REG_EXPAND_SZ = "HKCU", 1, 2, 2

    def __init__(self, path=None):
        self.values = {} if path is None else {"Path": (path, 2)}

    def OpenKey(self, hive, sub, reserved, access):  # noqa: N802 - winreg's names
        registry = self

        class Key:
            def __enter__(self):
                return registry

            def __exit__(self, *exc):
                return False
        return Key()

    def QueryValueEx(self, key, name):  # noqa: N802
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name]

    def SetValueEx(self, key, name, reserved, kind, value):  # noqa: N802
        self.values[name] = (value, kind)


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_posix_links_the_commands_and_adds_one_line_to_the_shells_file(tmp_path):
    root, home = tmp_path / "tw", tmp_path / "home"
    venv = fake_venv(root, windows=False)
    done = ti.add_commands_to_path(root, venv, windows=False, home=home,
                                   environ={"PATH": "/usr/bin", "SHELL": "/bin/zsh"})
    for name in ti.COMMANDS:
        link = home / ".local" / "bin" / name
        assert link.is_symlink() and Path(os.readlink(link)) == venv / "bin" / name
    rc = home / ".zshrc"
    assert done["rc_file"] == str(rc)
    assert rc.read_text(encoding="utf-8").count('export PATH="$HOME/.local/bin:$PATH"') == 1
    ti.add_commands_to_path(root, venv, windows=False, home=home, environ={"PATH": "/usr/bin", "SHELL": "/bin/zsh"})
    assert rc.read_text(encoding="utf-8").count(ti.RC_MARK) == 1, "a second install adds nothing"


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_posix_leaves_the_shell_alone_when_local_bin_is_on_path_and_keeps_foreign_commands(tmp_path):
    root, home = tmp_path / "tw", tmp_path / "home"
    venv = fake_venv(root, windows=False)
    local_bin = home / ".local" / "bin"
    local_bin.mkdir(parents=True)
    (local_bin / "taskweave").write_text("someone else's", encoding="utf-8")
    (home / ".bashrc").write_text("# mine\n", encoding="utf-8")
    done = ti.add_commands_to_path(root, venv, windows=False, home=home,
                                   environ={"PATH": f"/usr/bin{os.pathsep}{local_bin}", "SHELL": "/bin/bash"})
    assert (local_bin / "taskweave").read_text(encoding="utf-8") == "someone else's"
    assert str(local_bin / "taskweave") not in done["links"] and str(local_bin / "taskweave-control") in done["links"]
    assert "rc_file" not in done and (home / ".bashrc").read_text(encoding="utf-8") == "# mine\n"


def test_windows_copies_the_launchers_and_adds_bin_to_the_user_path_once(tmp_path):
    root = tmp_path / "tw"
    venv = fake_venv(root, windows=True)
    registry = FakeRegistry(r"C:\Windows;C:\Tools")
    done = ti.add_commands_to_path(root, venv, windows=True, registry=registry)
    bin_dir = root / "bin"
    assert sorted(p.name for p in bin_dir.iterdir()) == sorted(n + ".exe" for n in ti.COMMANDS)
    assert done == {"bin_dir": str(bin_dir), "path_entry": str(bin_dir)}
    assert registry.values["Path"][0] == rf"C:\Windows;C:\Tools;{bin_dir}"
    again = ti.add_commands_to_path(root, venv, windows=True, registry=registry)
    assert "path_entry" not in again and registry.values["Path"][0].count(str(bin_dir)) == 1
    ti._windows_path_remove(str(bin_dir), registry)
    assert registry.values["Path"][0] == r"C:\Windows;C:\Tools"


def test_windows_with_no_user_path_yet(tmp_path):
    root = tmp_path / "tw"
    registry = FakeRegistry()
    ti.add_commands_to_path(root, fake_venv(root, windows=True), windows=True, registry=registry)
    assert registry.values["Path"] == (str(root / "bin"), FakeRegistry.REG_EXPAND_SZ)


def test_the_shell_file_follows_the_users_shell(tmp_path):
    assert ti._shell_rc(tmp_path, "/bin/zsh") == tmp_path / ".zshrc"
    assert ti._shell_rc(tmp_path, "/usr/bin/fish") == tmp_path / ".profile"
    expected = ".bash_profile" if sys.platform == "darwin" else ".bashrc"
    assert ti._shell_rc(tmp_path, "/bin/bash") == tmp_path / expected


def test_the_installer_offers_no_path():
    assert ti.build_parser().parse_args(["--no-path"]).no_path is True
    assert ti.build_parser().parse_args([]).no_path is False
