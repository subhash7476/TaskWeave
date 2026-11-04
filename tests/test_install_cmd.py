"""scripts/install.cmd, the double-click wrapper for install.ps1.

The text checks run on every platform. The execution checks are Windows-only (the CI policy runs
Windows locally), and the Zone.Identifier check pins the browser-download wall of D6.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CMD = ROOT / "scripts" / "install.cmd"


def run_cmd(folder: Path, args):
    comspec = os.environ.get("COMSPEC", "cmd.exe")
    return subprocess.run(
        [comspec, "/d", "/c", r".\install.cmd", *args],
        cwd=str(folder), capture_output=True, text=True, timeout=60,
        env={**os.environ, "TASKWEAVE_NO_PAUSE": "1"},
    )


def test_install_cmd_is_ascii_crlf_and_forwards_to_install_ps1():
    raw = CMD.read_bytes()
    assert raw and all(byte < 128 for byte in raw), "install.cmd must be plain ASCII"
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b""), "install.cmd must use CRLF only"
    text = raw.decode("ascii")
    assert text.startswith("@echo off")
    assert 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*' in text
    assert text.count("%~dp0install.ps1") >= 2, "the next-to-this-file path is used for the check and the call"
    assert "TASKWEAVE_NO_PAUSE" in text
    assert "exit /b %TASKWEAVE_EXIT%" in text


@pytest.mark.skipif(os.name != "nt", reason="install.cmd is a Windows batch file")
def test_install_cmd_forwards_arguments_and_the_exit_code(tmp_path):
    folder = tmp_path / "a folder (with parens)"
    folder.mkdir()
    shutil.copy2(CMD, folder / "install.cmd")
    stub = (
        "param([string]$Wheel, [string]$Tag, [string]$Root, [string]$Workspace, "
        "[string]$Profile, [switch]$NoOpen)\n"
        'Write-Output "Wheel=$Wheel"\n'
        'Write-Output "Tag=$Tag"\n'
        'Write-Output "NoOpen=$NoOpen"\n'
        "exit 7\n"
    )
    (folder / "install.ps1").write_text(stub, encoding="ascii")
    wheel = tmp_path / "a wheel.whl"
    result = run_cmd(folder, ["-Wheel", str(wheel), "-Tag", "v0.2.0", "-NoOpen"])
    assert result.returncode == 7
    assert f"Wheel={wheel}" in result.stdout
    assert "Tag=v0.2.0" in result.stdout
    assert "NoOpen=True" in result.stdout


@pytest.mark.skipif(os.name != "nt", reason="install.cmd is a Windows batch file")
def test_install_cmd_says_what_is_missing_without_a_traceback(tmp_path):
    folder = tmp_path / "empty"
    folder.mkdir()
    shutil.copy2(CMD, folder / "install.cmd")
    result = run_cmd(folder, [])
    assert result.returncode == 1
    combined = result.stdout + result.stderr
    assert "install.ps1 was not found" in combined
    assert "Extract All" in combined  # the likely cause: run from inside the zip (review item 3.4)
    assert "download install.ps1 and taskweave_install.py" in combined
    assert "Traceback" not in combined


@pytest.mark.skipif(os.name != "nt", reason="install.cmd and Zone.Identifier are Windows-only")
def test_a_browser_mark_blocks_the_plain_script_but_not_the_wrapper(tmp_path):
    folder = tmp_path / "zone"
    folder.mkdir()
    script = folder / "install.ps1"
    shutil.copy2(ROOT / "scripts" / "install.ps1", script)
    shutil.copy2(CMD, folder / "install.cmd")
    # taskweave_install.py is deliberately absent: both runs must stop at the message, never install.
    marked = (
        "$p = '" + str(script).replace("'", "''") + "'; "
        "Set-Content -LiteralPath $p -Stream Zone.Identifier -Value \"[ZoneTransfer]`r`nZoneId=3\""
    )
    try:
        made = subprocess.run(["powershell.exe", "-NoProfile", "-Command", marked],
                              capture_output=True, text=True, timeout=30)
    except OSError as exc:
        pytest.skip(f"PowerShell is not available: {exc}")
    if made.returncode != 0:
        pytest.skip(f"cannot create a Zone.Identifier stream here: {made.stderr.strip()}")

    plain = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File", str(script)],
        capture_output=True, text=True, timeout=60,
    )
    refused = plain.stdout + plain.stderr
    assert plain.returncode != 0
    assert "not digitally signed" in refused or "cannot be loaded" in refused

    wrapped = run_cmd(folder, [])
    combined = wrapped.stdout + wrapped.stderr
    assert "not digitally signed" not in combined
    assert "taskweave_install.py" in combined
