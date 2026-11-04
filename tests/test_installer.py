"""scripts/taskweave_install.py and its install.ps1 / install.sh shims.

The module runs before TaskWeave is installed, so it is imported by path and uses only the standard
library. `gh` and the network are replaced by fakes. The install flow itself is tested for real: a
tiny stand-in wheel named like ours is installed into a real virtual environment (offline), which
also proves what pip does for the same version and for a newer one.
"""

import argparse
import ast
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


ti = load("taskweave_install")


# ------------------------------------------------------------------ helpers


def make_wheel(folder: Path, version: str) -> Path:
    """A minimal wheel with our name: a settings helper and a `taskweave` command that logs its arguments."""
    dist = f"taskweave_mcp-{version}.dist-info"
    files = {
        "taskweave_mcp/__init__.py": "",
        "taskweave_mcp/settings.py": (
            "import os\nfrom pathlib import Path\n\n\ndef settings_path():\n"
            "    return Path(os.environ['DUMMY_SETTINGS'])\n"
        ),
        "taskweave_mcp/cli.py": (
            "import json\nimport os\nimport sys\n\n\ndef main():\n"
            "    with open(os.environ['DUMMY_LOG'], 'a') as handle:\n"
            "        handle.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "    raise SystemExit(int(os.environ.get('DUMMY_DOCTOR_EXIT', '0')))\n"
        ),
        f"{dist}/METADATA": f"Metadata-Version: 2.1\nName: taskweave-mcp\nVersion: {version}\n",
        f"{dist}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{dist}/entry_points.txt": (
            "[console_scripts]\ntaskweave = taskweave_mcp.cli:main\ntaskweave-control = taskweave_mcp.cli:main\n"
        ),
    }
    files[f"{dist}/RECORD"] = "".join(f"{name},,\n" for name in [*files, f"{dist}/RECORD"])
    path = folder / f"taskweave_mcp-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return path


def installed_version(python: Path) -> str:
    return subprocess.run(
        [str(python), "-c", "import importlib.metadata as m; print(m.version('taskweave-mcp'))"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def options(**overrides) -> argparse.Namespace:
    values = {"wheel": None, "sha256": None, "tag": None, "root": None, "workspace": None,
              "profile": "taskweave", "repo": "owner/repo", "no_open": True, "pip_arg": [],
              "accept_eula": True, "gh": False, "no_path": True,  # never touch this machine's PATH
              "no_shortcuts": True}
    values.update(overrides)
    return argparse.Namespace(**values)


# ------------------------------------------------------------------ the module stands alone


def test_module_never_imports_the_package_it_installs():
    tree = ast.parse((SCRIPTS / "taskweave_install.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not {"taskweave_mcp", "claude_research_bridge"} & imported
    assert imported <= set(sys.stdlib_module_names) if hasattr(sys, "stdlib_module_names") else True


# ------------------------------------------------------------------ small pieces


def test_existing_profiles_reads_names_without_parsing_the_file(tmp_path):
    path = tmp_path / "s.toml"
    path.write_text(
        "[profiles.a]\nx=1\n  [profiles.\"b c\"]\n[profiles.'d']\n[other]\n# [profiles.e]\n", encoding="utf-8",
    )
    assert ti.existing_profiles(path) == ["a", "b c", "d"]
    assert ti.existing_profiles(tmp_path / "missing.toml") == []


def test_toml_string_is_literal_for_paths_and_escaped_when_it_must_be():
    assert ti.toml_string(r"E:\Apps\me\TaskWeave") == r"'E:\Apps\me\TaskWeave'"
    for value in (r"E:\Apps\o'brien", "line\nbreak", "tab\there"):
        parsed = tomllib.loads(f"value = {ti.toml_string(value)}")
        assert parsed["value"] == value


def test_write_profile_writes_valid_toml_and_never_overwrites(tmp_path):
    path = tmp_path / "config" / "taskweave.toml"
    root, workspace = tmp_path / "it's here", tmp_path / "work"
    assert ti.write_profile(path, "demo", root, workspace) is True
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf") and b"\r\n" not in raw
    profile = tomllib.loads(raw.decode("utf-8"))["profiles"]["demo"]
    assert profile["root"] == str(root) and profile["workspace"] == str(workspace)
    assert profile["jobs_dir"] == "jobs" and profile["claude_bin"] == ""
    assert profile["max_cost_usd"] == 2.0 and profile["daily_budget_usd"] == 10.0  # spending limits by default
    path.write_bytes(b"# my own file\n")
    assert ti.write_profile(path, "demo", root, workspace) is False
    assert path.read_bytes() == b"# my own file\n"


def test_verify_wheel_accepts_a_match_rejects_a_mismatch_and_says_when_it_cannot_check(tmp_path, capsys):
    wheel = tmp_path / "w.whl"
    wheel.write_bytes(b"content")
    good = hashlib.sha256(b"content").hexdigest()
    ti.verify_wheel(wheel, good.upper())
    assert "verified" in capsys.readouterr().out
    with pytest.raises(ti.InstallError, match="does not match"):
        ti.verify_wheel(wheel, "0" * 64)
    ti.verify_wheel(wheel, None)
    assert "not verified" in capsys.readouterr().out


def test_claude_notes_cover_missing_shim_and_native():
    assert "not found" in ti.claude_notes(which=lambda name: None)[0]
    shim = ti.claude_notes(which=lambda name: r"C:\npm\claude.CMD", windows=True)
    assert "shim" in shim[0] and "claude.exe" in shim[0] and "That is fine" in shim[0]
    assert ti.claude_notes(which=lambda name: r"C:\tools\claude.exe", windows=True) == []
    assert ti.claude_notes(which=lambda name: "/usr/local/bin/claude", windows=False) == []


def test_prerequisite_messages_name_the_check_and_the_download_page():
    powershell = (SCRIPTS / "install.ps1").read_text(encoding="utf-8")
    shell = (SCRIPTS / "install.sh").read_text(encoding="utf-8")
    for text in (powershell, shell):
        assert "Python 3.10 or newer was not found" in text
        assert "https://www.python.org/downloads/" in text
    assert "Add python.exe to PATH" in powershell and "Microsoft Store" in powershell

    missing = ti.claude_notes(which=lambda name: None)[0]
    assert "claude --version" in missing and "BRIDGE_JOB_OK" in missing
    assert "https://www.anthropic.com/claude-code" in missing
    assert ti.NO_GH.index("without --gh") < ti.NO_GH.index("Install the GitHub CLI")  # no extra program first
    assert ti.DOWNLOAD_PAGE in ti.NO_GH and ti.DOWNLOAD_PAGE in ti.NO_NETWORK
    assert "Download the wheel" in ti.GH_NOT_SIGNED_IN


# ------------------------------------------------------------------ finding the wheel with gh


class FakeGh:
    """Replaces shutil.which, _capture and _stream for the gh calls."""

    def __init__(self, monkeypatch, tmp_path, *, signed_in=True, api=None, api_code=0, download_code=0):
        self.calls = []
        self.signed_in, self.api, self.api_code, self.download_code = signed_in, api, api_code, download_code
        monkeypatch.setattr(ti.shutil, "which", lambda name: "gh" if name == "gh" else None)
        monkeypatch.setattr(ti, "_capture", self.capture)
        monkeypatch.setattr(ti, "_stream", self.stream)

    def capture(self, cmd, timeout=60.0):
        self.calls.append(list(cmd))
        if cmd[1:3] == ["auth", "status"]:
            return subprocess.CompletedProcess(cmd, 0 if self.signed_in else 1, "", "")
        if cmd[1] == "api":
            return subprocess.CompletedProcess(cmd, self.api_code, json.dumps(self.api), "HTTP 404: Not Found")
        raise AssertionError(cmd)

    def stream(self, cmd):
        self.calls.append(list(cmd))
        if self.download_code == 0:
            (Path(cmd[cmd.index("--dir") + 1]) / cmd[cmd.index("--pattern") + 1]).write_bytes(b"wheel")
        return self.download_code


def release(*assets, tag="v0.2.0"):
    return {"tag_name": tag, "assets": [{"name": n, **extra} for n, extra in assets]}


WHEEL = "taskweave_mcp-0.2.0-py3-none-any.whl"


def test_fetch_wheel_downloads_the_latest_release_and_returns_githubs_digest(monkeypatch, tmp_path):
    digest = hashlib.sha256(b"wheel").hexdigest()
    fake = FakeGh(monkeypatch, tmp_path, api=release((WHEEL, {"digest": f"sha256:{digest}"}),
                                                     ("taskweave_mcp-0.2.0.tar.gz", {})))
    path, expected = ti.fetch_wheel("owner/repo", None, tmp_path / "dl")
    assert path == tmp_path / "dl" / WHEEL and path.read_bytes() == b"wheel"
    assert expected == digest
    assert ["gh", "api", "repos/owner/repo/releases/latest"] in fake.calls
    download = fake.calls[-1]
    assert download[:4] == ["gh", "release", "download", "v0.2.0"] and "--clobber" in download
    assert download[download.index("--repo") + 1] == "owner/repo"
    ti.verify_wheel(path, expected)


def test_fetch_wheel_uses_the_requested_tag_and_tolerates_a_missing_digest(monkeypatch, tmp_path):
    fake = FakeGh(monkeypatch, tmp_path, api=release((WHEEL, {}), tag="v0.1.0"))
    _, expected = ti.fetch_wheel("owner/repo", "v0.1.0", tmp_path / "dl")
    assert expected is None
    assert ["gh", "api", "repos/owner/repo/releases/tags/v0.1.0"] in fake.calls


def test_fetch_wheel_without_gh_ends_in_either_valid_exit(monkeypatch, tmp_path):
    monkeypatch.setattr(ti.shutil, "which", lambda name: None)
    with pytest.raises(ti.InstallError) as caught:
        ti.fetch_wheel("owner/repo", None, tmp_path)
    message = str(caught.value)
    assert "Install the GitHub CLI" in message and "--wheel" in message


def test_fetch_wheel_reports_each_failure_in_words(monkeypatch, tmp_path):
    FakeGh(monkeypatch, tmp_path, signed_in=False)
    with pytest.raises(ti.InstallError, match="gh auth login"):
        ti.fetch_wheel("owner/repo", None, tmp_path)
    FakeGh(monkeypatch, tmp_path, api={}, api_code=1)
    with pytest.raises(ti.InstallError, match="HTTP 404"):
        ti.fetch_wheel("owner/repo", None, tmp_path)
    FakeGh(monkeypatch, tmp_path, api=release(("other.whl", {})))
    with pytest.raises(ti.InstallError, match="exactly one"):
        ti.fetch_wheel("owner/repo", None, tmp_path)
    FakeGh(monkeypatch, tmp_path, api=release((WHEEL, {}), ("taskweave_mcp-0.2.1-py3-none-any.whl", {})))
    with pytest.raises(ti.InstallError, match="exactly one"):
        ti.fetch_wheel("owner/repo", None, tmp_path)
    FakeGh(monkeypatch, tmp_path, api=release((WHEEL, {})), download_code=1)
    with pytest.raises(ti.InstallError, match="Downloading"):
        ti.fetch_wheel("owner/repo", None, tmp_path / "dl")


def test_main_prints_an_error_and_exits_1_when_there_is_no_wheel_and_no_network(monkeypatch, capsys, tmp_path):
    def offline(*_args, **_kwargs):
        raise ti.urllib.error.URLError("no route to host")

    monkeypatch.setattr(ti, "_https_get", offline)
    assert ti.main(["--root", str(tmp_path / "r"), "--workspace", str(tmp_path / "w"), "--accept-eula"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("\nError:") and "--wheel" in err and "Traceback" not in err
    assert "no route to host" in err and ti.DOWNLOAD_PAGE in err
    assert not (tmp_path / "r").exists(), "nothing is created before the wheel is found"


def test_a_wheel_that_is_not_a_file_is_refused(tmp_path, capsys):
    assert ti.main(["--wheel", str(tmp_path / "missing.whl"), "--root", str(tmp_path), "--accept-eula"]) == 1
    assert "Not a wheel file" in capsys.readouterr().err


def test_a_wrong_sha256_stops_before_anything_is_installed(tmp_path, capsys):
    wheel = make_wheel(tmp_path, "1.0.0")
    code = ti.main(["--wheel", str(wheel), "--sha256", "0" * 64, "--root", str(tmp_path / "r"),
                    "--workspace", str(tmp_path / "w"), "--accept-eula"])
    assert code == 1 and "does not match" in capsys.readouterr().err
    assert not (tmp_path / "r").exists()


# ------------------------------------------------------------------ the wheel next to the installer


def stub_after_wheel(monkeypatch, tmp_path, installed):
    """Replace everything after the wheel is verified, so the artifact checks stay real."""
    monkeypatch.setattr(ti, "create_venv", lambda venv: Path(sys.executable))
    monkeypatch.setattr(ti, "install_wheel", lambda python, wheel, *a: installed.append(Path(wheel)))
    monkeypatch.setattr(ti, "settings_file", lambda python: tmp_path / "settings.toml")
    monkeypatch.setattr(ti, "write_profile", lambda *a, **k: False)
    monkeypatch.setattr(ti, "venv_command", lambda venv, name: Path(name))
    monkeypatch.setattr(ti, "_stream", lambda cmd: 0)
    monkeypatch.setattr(ti, "open_control_center", lambda *a, **k: None)
    monkeypatch.setattr(ti, "claude_notes", lambda *a, **k: [])


def stub_install(monkeypatch, tmp_path, installed):
    """Replace everything after the wheel is found, so only the selection is under test."""
    monkeypatch.setattr(ti, "verify_wheel", lambda *a, **k: None)
    stub_after_wheel(monkeypatch, tmp_path, installed)


def test_one_local_wheel_is_used_announced_and_not_downloaded(monkeypatch, tmp_path, capsys):
    folder = tmp_path / "installer"
    folder.mkdir()
    wheel = make_wheel(folder, "1.0.0")
    monkeypatch.setattr(ti, "__file__", str(folder / "taskweave_install.py"))
    installed = []
    stub_install(monkeypatch, tmp_path, installed)
    monkeypatch.setattr(ti, "fetch_release_https", lambda *a, **k: pytest.fail("must not download a local wheel"))

    assert ti.run_install(options(root=str(tmp_path / "r"), workspace=str(tmp_path / "w"))) == 0
    assert installed == [wheel]
    assert f"Using the wheel found in this folder: {wheel.name}" in capsys.readouterr().out


def test_two_local_wheels_stop_before_anything_is_created(monkeypatch, tmp_path, capsys):
    folder = tmp_path / "installer"
    folder.mkdir()
    first, second = make_wheel(folder, "1.0.0"), make_wheel(folder, "1.1.0")
    monkeypatch.setattr(ti, "__file__", str(folder / "taskweave_install.py"))
    monkeypatch.setattr(ti, "fetch_release_https", lambda *a, **k: pytest.fail("must not download"))

    with pytest.raises(ti.InstallError) as caught:
        ti.run_install(options(root=str(tmp_path / "r"), workspace=str(tmp_path / "w")))
    message = str(caught.value)
    assert "Several TaskWeave files" in message and first.name in message and second.name in message
    assert "Keep only the one you want" in message
    assert not (tmp_path / "r").exists()
    assert "Using the wheel" not in capsys.readouterr().out


def test_no_local_wheel_calls_the_latest_release_download(monkeypatch, tmp_path):
    folder = tmp_path / "installer"
    folder.mkdir()
    monkeypatch.setattr(ti, "__file__", str(folder / "taskweave_install.py"))
    seen = []

    def fake_fetch(repo, tag, dest):
        seen.append((repo, tag))
        return tmp_path / "downloaded.whl", None

    monkeypatch.setattr(ti, "fetch_release_https", fake_fetch)
    installed = []
    stub_install(monkeypatch, tmp_path, installed)

    assert ti.run_install(options(root=str(tmp_path / "r"), workspace=str(tmp_path / "w"))) == 0
    assert seen == [("owner/repo", None)]
    assert installed == [tmp_path / "downloaded.whl"]


def test_a_browser_renamed_wheel_is_named_and_not_used(monkeypatch, tmp_path, capsys):
    folder = tmp_path / "installer"
    folder.mkdir()
    renamed = folder / "taskweave_mcp-1.0.0-py3-none-any (1).whl"
    renamed.write_bytes(b"not a real wheel")
    monkeypatch.setattr(ti, "__file__", str(folder / "taskweave_install.py"))
    monkeypatch.setattr(ti, "fetch_release_https", lambda *a, **k: (tmp_path / "downloaded.whl", None))
    stub_install(monkeypatch, tmp_path, [])

    ti.run_install(options(root=str(tmp_path / "r"), workspace=str(tmp_path / "w")))
    out = capsys.readouterr().out
    assert "not a TaskWeave file name" in out and renamed.name in out


def test_an_explicit_wheel_wins_over_the_folder(monkeypatch, tmp_path):
    folder = tmp_path / "installer"
    folder.mkdir()
    make_wheel(folder, "1.0.0")
    other = tmp_path / "other.whl"
    other.write_bytes(b"a wheel the user chose")
    monkeypatch.setattr(ti, "__file__", str(folder / "taskweave_install.py"))
    monkeypatch.setattr(ti, "fetch_release_https", lambda *a, **k: pytest.fail("must not download"))
    installed = []
    stub_install(monkeypatch, tmp_path, installed)

    assert ti.run_install(options(wheel=str(other), root=str(tmp_path / "r"),
                                  workspace=str(tmp_path / "w"))) == 0
    assert installed == [other.resolve()]


def test_a_tag_downloads_even_when_a_wheel_is_in_the_folder(monkeypatch, tmp_path):
    folder = tmp_path / "installer"
    folder.mkdir()
    make_wheel(folder, "1.0.0")
    monkeypatch.setattr(ti, "__file__", str(folder / "taskweave_install.py"))
    seen = []

    def fake_fetch(repo, tag, dest):
        seen.append(tag)
        return tmp_path / "tagged.whl", None

    monkeypatch.setattr(ti, "fetch_release_https", fake_fetch)
    stub_install(monkeypatch, tmp_path, [])

    assert ti.run_install(options(tag="v0.2.0", root=str(tmp_path / "r"),
                                  workspace=str(tmp_path / "w"))) == 0
    assert seen == ["v0.2.0"]


def test_names_that_only_resemble_a_wheel_are_ignored_and_named(tmp_path, capsys):
    folder = tmp_path / "installer"
    folder.mkdir()
    names = ("not_taskweave-1.0.0-py3-none-any.whl", "taskweave_mcp-1.0.0-py2-none-any.whl")
    for name in names:
        (folder / name).write_bytes(b"x")
    assert ti.local_wheel(folder) is None
    out = capsys.readouterr().out
    assert "Using the wheel" not in out
    assert all(name in out for name in names)


# ------------------------------------------------------------------ SHA256SUMS.txt


def sums_line(path: Path) -> str:
    return f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"


def test_a_local_wheel_with_a_matching_sums_file_installs_and_says_verified(monkeypatch, tmp_path, capsys):
    folder = tmp_path / "folder"
    folder.mkdir()
    wheel = folder / "taskweave_mcp-1.0.0-py3-none-any.whl"
    wheel.write_bytes(b"content")
    (folder / "SHA256SUMS.txt").write_text(sums_line(wheel), encoding="utf-8")
    installed = []
    stub_after_wheel(monkeypatch, tmp_path, installed)

    assert ti.run_install(options(wheel=str(wheel), root=str(tmp_path / "r"),
                                  workspace=str(tmp_path / "w"))) == 0
    assert installed == [wheel.resolve()]
    assert "SHA-256 verified" in capsys.readouterr().out


def test_a_sums_mismatch_stops_before_anything_is_installed(monkeypatch, tmp_path):
    folder = tmp_path / "folder"
    folder.mkdir()
    wheel = folder / "taskweave_mcp-1.0.0-py3-none-any.whl"
    wheel.write_bytes(b"content")
    (folder / "SHA256SUMS.txt").write_text(f"{'0' * 64}  {wheel.name}\n", encoding="utf-8")
    installed = []
    stub_after_wheel(monkeypatch, tmp_path, installed)

    with pytest.raises(ti.InstallError) as caught:
        ti.run_install(options(wheel=str(wheel), root=str(tmp_path / "r"),
                               workspace=str(tmp_path / "w")))
    assert str(caught.value) == ti.SUMS_MISMATCH
    assert installed == [] and not (tmp_path / "r").exists()


def test_a_sums_file_without_the_wheels_line_says_so_and_continues(monkeypatch, tmp_path, capsys):
    folder = tmp_path / "folder"
    folder.mkdir()
    wheel = folder / "taskweave_mcp-1.0.0-py3-none-any.whl"
    wheel.write_bytes(b"content")
    other = folder / "taskweave_mcp-2.0.0-py3-none-any.whl"
    other.write_bytes(b"other")
    (folder / "SHA256SUMS.txt").write_text(sums_line(other), encoding="utf-8")
    installed = []
    stub_after_wheel(monkeypatch, tmp_path, installed)

    assert ti.run_install(options(wheel=str(wheel), root=str(tmp_path / "r"),
                                  workspace=str(tmp_path / "w"))) == 0
    out = capsys.readouterr().out
    assert "SHA256SUMS.txt has no line for" in out and "not verified" in out
    assert installed == [wheel.resolve()]


def test_no_sums_file_keeps_the_unverified_note(monkeypatch, tmp_path, capsys):
    folder = tmp_path / "folder"
    folder.mkdir()
    wheel = folder / "taskweave_mcp-1.0.0-py3-none-any.whl"
    wheel.write_bytes(b"content")
    installed = []
    stub_after_wheel(monkeypatch, tmp_path, installed)

    assert ti.run_install(options(wheel=str(wheel), root=str(tmp_path / "r"),
                                  workspace=str(tmp_path / "w"))) == 0
    assert "no SHA-256 was available" in capsys.readouterr().out
    assert installed == [wheel.resolve()]


def test_an_explicit_sha256_wins_over_the_sums_file(monkeypatch, tmp_path, capsys):
    folder = tmp_path / "folder"
    folder.mkdir()
    wheel = folder / "taskweave_mcp-1.0.0-py3-none-any.whl"
    wheel.write_bytes(b"content")
    (folder / "SHA256SUMS.txt").write_text(sums_line(wheel), encoding="utf-8")
    installed = []
    stub_after_wheel(monkeypatch, tmp_path, installed)

    with pytest.raises(ti.InstallError) as caught:
        ti.run_install(options(wheel=str(wheel), sha256="0" * 64, root=str(tmp_path / "r"),
                               workspace=str(tmp_path / "w")))
    assert "The SHA-256 of" in str(caught.value) and str(caught.value) != ti.SUMS_MISMATCH
    assert installed == []

    good = hashlib.sha256(b"content").hexdigest()
    (folder / "SHA256SUMS.txt").write_text(f"{'0' * 64}  {wheel.name}\n", encoding="utf-8")
    assert ti.run_install(options(wheel=str(wheel), sha256=good, root=str(tmp_path / "r2"),
                                  workspace=str(tmp_path / "w2"))) == 0
    assert installed == [wheel.resolve()]


def test_the_wheel_next_to_the_installer_is_verified_against_the_sums_file(monkeypatch, tmp_path, capsys):
    folder = tmp_path / "installer"
    folder.mkdir()
    wheel = folder / "taskweave_mcp-1.0.0-py3-none-any.whl"
    wheel.write_bytes(b"content")
    (folder / "SHA256SUMS.txt").write_text(sums_line(wheel), encoding="utf-8")
    monkeypatch.setattr(ti, "__file__", str(folder / "taskweave_install.py"))
    monkeypatch.setattr(ti, "fetch_release_https", lambda *a, **k: pytest.fail("must not download"))
    installed = []
    stub_after_wheel(monkeypatch, tmp_path, installed)

    assert ti.run_install(options(root=str(tmp_path / "r"), workspace=str(tmp_path / "w"))) == 0
    assert installed == [wheel]
    assert "SHA-256 verified" in capsys.readouterr().out


# ------------------------------------------------------------------ control center launch


def test_an_already_running_control_center_is_reused_not_started_twice(monkeypatch):
    import socket

    opened = []
    monkeypatch.setattr(ti.webbrowser, "open", opened.append)
    monkeypatch.setattr(ti.subprocess, "Popen", lambda *a, **k: pytest.fail("must not start a second one"))
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        ti.open_control_center(Path("control"), Path("settings.toml"), port=port)
    assert opened == [f"http://127.0.0.1:{port}/#setup"]


def test_control_center_is_started_detached_with_the_settings_file(monkeypatch):
    seen = {}

    class FakeProcess:
        def __init__(self, cmd, **kwargs):
            seen["cmd"], seen["kwargs"] = cmd, kwargs

    monkeypatch.setattr(ti, "control_running", lambda port=ti.CONTROL_PORT: False)
    monkeypatch.setattr(ti.subprocess, "Popen", FakeProcess)
    ti.open_control_center(Path("control"), Path("settings.toml"), port=18765)
    assert seen["cmd"] == ["control", "--config", "settings.toml", "--port", "18765", "--setup"]
    assert seen["kwargs"]["stdin"] == subprocess.DEVNULL
    assert ("creationflags" in seen["kwargs"]) == (os.name == "nt")
    assert seen["kwargs"].get("start_new_session", False) == (os.name != "nt")


# ------------------------------------------------------------------ a real install, offline


def test_install_creates_venv_runs_doctor_and_upgrades_without_touching_settings(monkeypatch, tmp_path, capsys):
    settings = tmp_path / "cfg" / "taskweave.toml"
    log = tmp_path / "calls.log"
    monkeypatch.setenv("DUMMY_SETTINGS", str(settings))
    monkeypatch.setenv("DUMMY_LOG", str(log))
    monkeypatch.delenv("DUMMY_DOCTOR_EXIT", raising=False)
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    v1, v2 = make_wheel(wheels, "1.0.0"), make_wheel(wheels, "1.1.0")
    root, workspace = tmp_path / "root", tmp_path / "work"

    def run(wheel):
        return ti.run_install(options(wheel=str(wheel), root=str(root), workspace=str(workspace),
                                      pip_arg=["--no-index"]))

    # Fresh install.
    assert run(v1) == 0
    python = ti.venv_python(root / "venv")
    assert installed_version(python) == "1.0.0"
    assert (workspace / "README.txt").is_file() and (root / "jobs").is_dir()
    note = (workspace / "README.txt").read_text(encoding="utf-8")
    assert "cannot change them" in note and "edit files here" not in note  # read-only is the default
    assert "[profiles.taskweave]" in settings.read_text(encoding="utf-8")
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert calls == [["doctor", "--profile", "taskweave", "--config", str(settings)]]

    # Same version again: nothing changes, and the user's settings are kept.
    settings.write_bytes(b"# edited by the user\n[profiles.taskweave]\nworkspace = 'x'\n")
    assert run(v1) == 0
    assert installed_version(python) == "1.0.0"
    assert settings.read_bytes().startswith(b"# edited by the user")

    # A newer wheel upgrades the package; settings are still untouched.
    assert run(v2) == 0
    assert installed_version(python) == "1.1.0"
    assert settings.read_bytes().startswith(b"# edited by the user")
    assert "Keeping the existing settings file" in capsys.readouterr().out

    # An existing file without our profile is left alone, said so in words, and doctor is not run.
    other = b"[profiles.other]\nworkspace = 'x'\n"
    settings.write_bytes(other)
    before = log.read_text(encoding="utf-8")
    capsys.readouterr()
    assert run(v2) == 0
    out = capsys.readouterr().out
    assert "has no profile 'taskweave' (it has: other)" in out and "left unchanged" in out
    assert settings.read_bytes() == other
    assert log.read_text(encoding="utf-8") == before, "doctor must not run against a missing profile"

    # A doctor failure is reported with doctor's own exit code.
    settings.write_bytes(b"[profiles.taskweave]\nworkspace = 'x'\n")
    monkeypatch.setenv("DUMMY_DOCTOR_EXIT", "3")
    assert run(v2) == 3
    assert "doctor reported a problem (exit code 3)" in capsys.readouterr().out


# ------------------------------------------------------------------ the shims


def test_powershell_shim_is_thin_and_does_not_pin_a_python():
    text = (SCRIPTS / "install.ps1").read_text(encoding="utf-8")
    assert "taskweave_install.py" in text and "-I $module" in text
    assert "function Find-Python" in text and "version_info >= (3, 10)" in text
    assert "-3.12 -m venv" not in text, "a machine with only another Python 3.10+ must still work"
    assert "$found = @(Find-Python)" in text, "a one-element result must stay an array ($found[0] is a character)"
    for forbidden in ("pip install", "New-Item", "WriteAllText"):
        assert forbidden not in text, f"{forbidden!r}: the work belongs in taskweave_install.py"
    assert not __import__("re").search(r"\b[A-Z]:\\", text), "the script must not contain absolute drive paths"
    for parameter in ("Wheel", "Tag", "Root", "Workspace", "Profile", "NoOpen", "AcceptEula", "Gh"):
        assert f"${parameter}" in text


def test_powershell_shim_parses():
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell:
        pytest.skip("PowerShell is not available")
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-Command",
         "[void][scriptblock]::Create((Get-Content -Raw -LiteralPath '"
         + str(SCRIPTS / "install.ps1").replace("'", "''") + "')); 'ok'"],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_shell_shim_is_valid_posix_sh_with_lf_endings():
    raw = (SCRIPTS / "install.sh").read_bytes()
    assert raw.startswith(b"#!/bin/sh\n") and b"\r" not in raw
    text = raw.decode("utf-8")
    assert "taskweave_install.py" in text and 'exec "$candidate" -I "$module" "$@"' in text
    assert "pip install" not in text
    sh = shutil.which("sh")
    if not sh:
        pytest.skip("sh is not available")
    result = subprocess.run([sh, "-n", str(SCRIPTS / "install.sh")], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(os.name == "nt", reason="needs a POSIX shell with python3 on PATH")
def test_shell_shim_runs_the_module():
    result = subprocess.run(["sh", str(SCRIPTS / "install.sh"), "--help"], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert "--wheel" in result.stdout and "--no-open" in result.stdout
