"""No Python on the machine: the shims fetch a pinned uv and let it install a private Python (item 3.2)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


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
PS1 = (SCRIPTS / "install.ps1").read_text(encoding="utf-8")
SH = (SCRIPTS / "install.sh").read_text(encoding="utf-8")
WHEEL_TAGS = {
    "windows-x64": "win_amd64", "windows-arm64": "win_arm64", "macos-x64": "macosx_10_12_x86_64",
    "macos-arm64": "macosx_11_0_arm64", "linux-x64": "manylinux_2_17_x86_64", "linux-arm64": "manylinux_2_17_aarch64",
}


# ------------------------------------------------------------------ the pins


def test_every_pin_is_an_https_pypi_wheel_of_the_pinned_version_with_a_sha256():
    assert re.fullmatch(r"\d+\.\d+\.\d+", ti.UV_VERSION) and ti.UV_PYTHON == "3.12"
    assert set(ti.UV_WHEELS) == set(WHEEL_TAGS)
    for key, (url, digest) in ti.UV_WHEELS.items():
        assert url.startswith("https://files.pythonhosted.org/packages/"), key
        name = url.rsplit("/", 1)[1]
        assert name.startswith(f"uv-{ti.UV_VERSION}-py3-none-") and WHEEL_TAGS[key] in name, key
        assert re.fullmatch(r"[0-9a-f]{64}", digest), key


def test_the_powershell_shim_carries_exactly_the_windows_pins():
    assert f'$UvVersion = "{ti.UV_VERSION}"' in PS1 and f'$PrivatePythonVersion = "{ti.UV_PYTHON}"' in PS1
    for key in ("windows-x64", "windows-arm64"):
        url, digest = ti.UV_WHEELS[key]
        assert f'"{key}" = @("{url}", "{digest}")' in PS1, key


def test_the_shell_shim_carries_exactly_the_macos_and_linux_pins():
    assert f'UV_VERSION="{ti.UV_VERSION}"' in SH and f'PYTHON_VERSION="{ti.UV_PYTHON}"' in SH
    for key in ("macos-x64", "macos-arm64", "linux-x64", "linux-arm64"):
        url, digest = ti.UV_WHEELS[key]
        assert f'echo "{url} {digest}"' in SH, key


def test_the_powershell_bootstrap_checks_before_it_extracts_and_stays_out_of_path_and_registry():
    body = PS1[PS1.index("function Install-PrivatePython"):PS1.index('$module = Join-Path')]
    assert body.index("Get-FileHash -Algorithm SHA256") < body.index("ExtractToFile")
    assert "throw" in body[body.index("Get-FileHash"):body.index("ExtractToFile")]
    assert "--no-bin --no-registry" in body and "--managed-python" in body
    assert 'Join-Path $installRoot "python"' in body and "UV_NO_CONFIG" in body
    assert "Tls12" in body and "-UseBasicParsing" in body
    assert "$forward += $script:BootstrapArgs" in PS1
    # Only when no Python was found:
    main = PS1[PS1.index("$found = @(Find-Python)"):]
    assert main.index("if ($found.Count -eq 0") < main.index("@(Install-PrivatePython)")


# ------------------------------------------------------------------ install.sh, run for real without Python

NEEDED = ("dirname", "uname", "mkdir", "curl", "sha256sum", "cut", "unzip", "chmod", "mv", "rm", "env", "grep")


def fake_uv_wheel(folder: Path) -> Path:
    script = (
        "#!/bin/sh\n"
        'echo "$*" >> "$FAKE_UV_LOG"\n'
        'env | grep "^UV_" >> "$FAKE_UV_LOG"\n'
        'case "$1 $2" in\n'
        '  "python install") exit 0 ;;\n'
        '  "python find") echo "$FAKE_UV_PYTHON" ;;\n'
        "  *) exit 9 ;;\n"
        "esac\n"
    )
    wheel = folder / "uv-fake.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(f"uv-{ti.UV_VERSION}.data/scripts/uv", script)
    return wheel


@pytest.fixture
def no_python_shell(tmp_path):
    if os.name == "nt" or any(shutil.which(tool) is None for tool in NEEDED):
        pytest.skip("needs a POSIX system with " + ", ".join(NEEDED))
    tools = tmp_path / "bin"
    tools.mkdir()
    for tool in NEEDED:
        (tools / tool).symlink_to(shutil.which(tool))
    folder = tmp_path / "download"
    folder.mkdir()
    for name in ("install.sh", "taskweave_install.py"):
        shutil.copy(SCRIPTS / name, folder / name)
    wheel = fake_uv_wheel(tmp_path)
    log = tmp_path / "uv.log"
    env = {"PATH": str(tools), "HOME": str(tmp_path / "home"), "FAKE_UV_LOG": str(log),
           "FAKE_UV_PYTHON": sys.executable, "TASKWEAVE_UV_WHEEL_URL": wheel.as_uri(),
           "TASKWEAVE_UV_WHEEL_SHA256": hashlib.sha256(wheel.read_bytes()).hexdigest()}

    def run(*args, **extra):
        return subprocess.run(["/bin/sh", str(folder / "install.sh"), *args], env={**env, **extra},
                              capture_output=True, text=True, timeout=120)

    return run, tmp_path, log


def test_without_python_the_shell_shim_installs_a_private_one_and_runs_the_installer(no_python_shell):
    run, tmp_path, log = no_python_shell
    root = tmp_path / "tw"
    result = run("--root", str(root), "--help")
    assert result.returncode == 0, result.stderr
    assert "--accept-eula" in result.stdout  # the installer module ran under the private Python
    assert "Downloading uv" in result.stdout
    assert (root / "uv" / "uv").is_file() and os.access(root / "uv" / "uv", os.X_OK)
    assert not list((root / "uv").glob("*.whl")), "the downloaded wheel is removed"
    calls = log.read_text(encoding="utf-8")
    assert f"python install {ti.UV_PYTHON} --no-bin" in calls
    assert f"python find {ti.UV_PYTHON} --managed-python" in calls
    assert f"UV_PYTHON_INSTALL_DIR={root / 'python'}" in calls and "UV_NO_CONFIG=1" in calls
    assert f"UV_CACHE_DIR={root / 'uv-cache'}" in calls


def test_the_default_root_is_the_installers_own(no_python_shell):
    run, tmp_path, log = no_python_shell
    assert run("--help").returncode == 0
    assert (tmp_path / "home" / "taskweave" / "uv" / "uv").is_file()


def test_a_second_run_reuses_uv_without_downloading(no_python_shell):
    run, tmp_path, log = no_python_shell
    root = tmp_path / "tw"
    assert run("--root", str(root), "--help").returncode == 0
    again = run("--root", str(root), "--help", TASKWEAVE_UV_WHEEL_URL="file:///does/not/exist")
    assert again.returncode == 0 and "Downloading uv" not in again.stdout


def test_a_download_that_does_not_match_the_pin_is_refused_and_removed(no_python_shell):
    run, tmp_path, log = no_python_shell
    root = tmp_path / "tw"
    result = run("--root", str(root), "--help", TASKWEAVE_UV_WHEEL_SHA256="0" * 64)
    assert result.returncode == 1
    assert "does not match its pinned SHA-256" in result.stderr and "python.org" in result.stderr
    assert not (root / "uv" / "uv").exists() and not list((root / "uv").glob("*"))
    assert not log.exists(), "uv never ran"


def test_the_override_needs_both_values(no_python_shell):
    run, tmp_path, log = no_python_shell
    # Half an override is refused before anything is downloaded (a test must never reach the network).
    for missing in ("TASKWEAVE_UV_WHEEL_SHA256", "TASKWEAVE_UV_WHEEL_URL"):
        result = run("--root", str(tmp_path / "tw"), "--help", **{missing: ""})
        assert result.returncode == 1 and "must be set together" in result.stderr
        assert "Downloading uv" not in result.stdout and not (tmp_path / "tw" / "uv").exists()
    assert not log.exists()


# ------------------------------------------------------------------ the record the installer keeps


def test_the_installer_records_a_bootstrapped_python_for_uninstall(monkeypatch, tmp_path):
    monkeypatch.setattr(ti, "verify_wheel", lambda *a, **k: None)
    monkeypatch.setattr(ti, "create_venv", lambda venv: Path(sys.executable))
    monkeypatch.setattr(ti, "install_wheel", lambda *a, **k: None)
    monkeypatch.setattr(ti, "settings_file", lambda python: tmp_path / "settings.toml")
    monkeypatch.setattr(ti, "write_profile", lambda *a, **k: False)
    monkeypatch.setattr(ti, "open_control_center", lambda *a, **k: None)
    monkeypatch.setattr(ti, "claude_notes", lambda *a, **k: [])
    wheel = tmp_path / "taskweave_mcp-1.0.0-py3-none-any.whl"
    wheel.write_bytes(b"x")
    root = tmp_path / "root"
    args = ti.build_parser().parse_args([
        "--wheel", str(wheel), "--root", str(root), "--workspace", str(tmp_path / "w"), "--accept-eula",
        "--no-open", "--no-path", "--no-shortcuts", "--bootstrapped-uv", str(root / "uv" / "uv"),
        "--bootstrapped-python-dir", str(root / "python"),
    ])
    ti.run_install(args)
    record = json.loads((root / "install.json").read_text(encoding="utf-8"))
    assert record["bootstrap"] == {"uv": str(root / "uv" / "uv"), "python_dir": str(root / "python")}
    assert record["base_python"] == sys.executable and record["venv"] == str(root / "venv")
    assert record["eula_version"] == ti.EULA_VERSION
