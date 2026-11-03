"""The Connect page's generators and rules: the launcher text, the tunnel command, tunnel IDs, hints, the
verified-versions manifest, and `taskweave --setup-check`. Pure logic runs on every platform."""

import asyncio
import json
import os
import re
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from taskweave_mcp import tunnel_checks, tunnel_setup, verified_manifest
from taskweave_mcp.tool_names import TOOL_NAMES

ROOT = Path(__file__).resolve().parent.parent
EXE = r"E:\Apps\TaskWeave\venv\Scripts\taskweave.exe"


def launcher(**overrides):
    values = dict(taskweave_exe=EXE, workspace=r"E:\Apps\TaskWeave\workspace", jobs_dir=r"E:\Apps\TaskWeave\jobs")
    values.update(overrides)
    return tunnel_setup.launcher_text(**values)


# ---------------------------------------------------------------- the launcher

def test_the_variables_launcher_has_the_required_shape():
    text = launcher(claude_bin=r"E:\Apps\claude.exe")
    assert text.startswith("@echo off\r\n") and text.endswith("exit /b %ERRORLEVEL%\r\n")
    assert "\n" not in text.replace("\r\n", "")  # batch files need CRLF
    lines = text.splitlines()
    assert not any(re.match(r"\s*echo\b", line, re.I) for line in lines[1:])  # nothing may print to stdout
    assert 'set "TASKWEAVE_WORKSPACE=E:\\Apps\\TaskWeave\\workspace"' in lines
    assert 'set "TASKWEAVE_JOBS_DIR=E:\\Apps\\TaskWeave\\jobs"' in lines
    assert 'set "TASKWEAVE_CLAUDE_BIN=E:\\Apps\\claude.exe"' in lines
    assert 'set "TASKWEAVE_MAX_PERMISSION_MODE=read_only"' in lines
    assert 'set "TASKWEAVE_MAX_CONCURRENT=1"' in lines and 'set "TASKWEAVE_JOB_TIMEOUT_SECONDS=1800"' in lines
    assert (f'"{EXE}" --transport stdio %* 2>>"%ROOT%taskweave-stderr.log"') in lines  # %* forwards --setup-check


def test_the_launcher_always_writes_the_permission_ceiling():
    assert 'set "TASKWEAVE_MAX_PERMISSION_MODE=read_write"' in launcher(max_permission_mode="read_write").splitlines()
    with pytest.raises(tunnel_setup.LauncherError):
        launcher(max_permission_mode="everything")


def test_percent_signs_are_doubled_and_other_batch_characters_are_safe_inside_quotes():
    text = launcher(workspace=r"E:\100% (new) & more\work space")
    assert 'set "TASKWEAVE_WORKSPACE=E:\\100%% (new) & more\\work space"' in text.splitlines()


@pytest.mark.parametrize("value", ['E:\\a"b', "E:\\a\nb", "E:\\a\rb", "E:\\a\x00b", "", "   "])
def test_values_a_launcher_cannot_hold_are_refused(value):
    with pytest.raises(tunnel_setup.LauncherError):
        launcher(workspace=value)


def test_non_ascii_paths_are_refused_with_the_reason():
    with pytest.raises(tunnel_setup.LauncherError, match="ASCII"):
        launcher(jobs_dir="E:\\Apps\\Jobs-\u00e9")
    with pytest.raises(tunnel_setup.LauncherError, match="ASCII"):
        launcher(taskweave_exe="E:\\Apps\\T\u00e4skweave\\venv\\Scripts\\taskweave.exe")


def test_the_variables_launcher_needs_both_folders():
    for missing in ({"workspace": None}, {"jobs_dir": None}):
        with pytest.raises(tunnel_setup.LauncherError):
            launcher(**missing)


def test_the_profile_launcher_uses_profile_and_config_and_forwards_arguments():
    text = launcher(variant="profile", profile="chatgpt", config_path=r"E:\Apps\TaskWeave\taskweave.toml")
    expected = (f'"{EXE}" --profile chatgpt --config "E:\\Apps\\TaskWeave\\taskweave.toml" '
                '--transport stdio %* 2>>"%ROOT%taskweave-stderr.log"')
    assert expected in text.splitlines()
    assert "TASKWEAVE_WORKSPACE" not in text  # the profile carries the settings


def test_the_profile_launcher_refuses_a_settings_file_under_local_app_data():
    local = r"E:\Apps\AppData\Local"
    with pytest.raises(tunnel_setup.LauncherError, match="LOCALAPPDATA"):
        launcher(variant="profile", profile="p", config_path=local + r"\taskweave\taskweave.toml", local_appdata=local)
    with pytest.raises(tunnel_setup.LauncherError, match="LOCALAPPDATA"):  # case and slash style do not matter
        launcher(variant="profile", profile="p", config_path="e:/apps/appdata/local/x/t.toml", local_appdata=local)
    launcher(variant="profile", profile="p", config_path=r"E:\Apps\TaskWeave\t.toml", local_appdata=local)
    launcher(variant="profile", profile="p", config_path=r"E:\Apps\AppData\Local2\t.toml", local_appdata=local)


@pytest.mark.parametrize("profile", ["", "bad name", "a;b", "-x", "x" * 41])
def test_the_profile_launcher_refuses_a_bad_profile_name(profile):
    with pytest.raises(tunnel_setup.LauncherError):
        launcher(variant="profile", profile=profile, config_path=r"E:\Apps\t.toml")


def test_an_unknown_variant_is_refused():
    with pytest.raises(tunnel_setup.LauncherError):
        launcher(variant="other")


def test_the_example_launcher_stays_in_step_with_the_generator():
    example = (ROOT / "examples" / "windows" / "taskweave-stdio.cmd").read_text(encoding="ascii")
    generated = launcher()
    names = lambda text: set(re.findall(r'set "(TASKWEAVE_[A-Z_]+)=', text))  # noqa: E731
    assert names(example) <= names(generated) | {"TASKWEAVE_CLAUDE_BIN"}
    assert names(generated) - {"TASKWEAVE_CLAUDE_BIN"} <= names(example)
    assert "--transport stdio %* 2>>" in example  # the manual path can be proved with --setup-check too


# ---------------------------------------------------------------- the tunnel command

def test_the_tunnel_command_uses_forward_slashes():
    assert tunnel_setup.tunnel_command(r"C:\TaskWeave\taskweave-stdio.cmd") == (
        "cmd.exe /d /c C:/TaskWeave/taskweave-stdio.cmd")
    assert "\\" not in tunnel_setup.tunnel_command(r"E:\a\b\c.cmd")


def test_a_path_with_a_space_is_double_quoted():
    assert tunnel_setup.tunnel_command(r"E:\My Tools\TaskWeave\taskweave-stdio.cmd") == (
        'cmd.exe /d /c "E:/My Tools/TaskWeave/taskweave-stdio.cmd"')


def test_extra_arguments_follow_the_path():
    assert tunnel_setup.tunnel_command("E:/a/l.cmd", ("--setup-check",)).endswith("E:/a/l.cmd --setup-check")
    assert tunnel_setup.tunnel_command("E:/a b/l.cmd", ("--setup-check",)).endswith('"E:/a b/l.cmd" --setup-check')


@pytest.mark.parametrize("path", [r"\\server\share\l.cmd", "//server/share/l.cmd", 'E:\\a"b.cmd', "E:\\\u00e9.cmd", ""])
def test_a_command_that_cannot_work_is_refused(path):
    with pytest.raises(tunnel_setup.LauncherError):
        tunnel_setup.tunnel_command(path)


# ---------------------------------------------------------------- tunnel IDs

def test_tunnel_ids():
    plain = "tunnel_" + "a1" * 16
    namespaced = "tunnel_" + "ab12_" + "c3" * 16
    assert tunnel_setup.validate_tunnel_id(plain) == plain
    assert tunnel_setup.validate_tunnel_id(f"  {namespaced}\n") == namespaced
    bad = ["", None, 5, "tunnel_" + "a" * 31, "tunnel_" + "a" * 33, "tunnel_" + "A" * 32, "x" + plain,
           "tunnel_" + "ab12_" + "c" * 31, "tunnel_" + "abc_" + "c" * 32, plain + " extra",
           "tunnel_" + "a" * 16 + "-" + "a" * 15]
    for value in bad:
        with pytest.raises(tunnel_setup.LauncherError):
            tunnel_setup.validate_tunnel_id(value)


# ---------------------------------------------------------------- where the launcher goes

def test_default_folder_is_the_installers_root():
    assert tunnel_setup.default_folder("/opt/tw/venv/bin/taskweave") == Path("/opt/tw")
    assert tunnel_setup.default_folder("/opt/tw/VENV/bin/taskweave") == Path("/opt/tw")
    assert tunnel_setup.default_folder("/usr/bin/taskweave", home="/home/u") == Path("/home/u/TaskWeave")
    assert tunnel_setup.default_folder(None, home="/home/u") == Path("/home/u/TaskWeave")


def test_write_launcher_creates_the_fixed_file_with_crlf(tmp_path):
    text = launcher()
    path, replaced = tunnel_setup.write_launcher(tmp_path / "new" / "folder", text)
    assert path == tmp_path / "new" / "folder" / "taskweave-stdio.cmd" and replaced is False
    assert path.read_bytes() == text.encode("ascii") and b"\r\n" in path.read_bytes()


def test_write_launcher_never_replaces_silently_and_keeps_a_backup(tmp_path):
    first, second = launcher(), launcher(max_permission_mode="read_write")
    path, _ = tunnel_setup.write_launcher(tmp_path, first)
    with pytest.raises(FileExistsError):
        tunnel_setup.write_launcher(tmp_path, second)
    assert path.read_bytes().decode("ascii") == first  # untouched
    path, replaced = tunnel_setup.write_launcher(tmp_path, second, overwrite=True)
    assert replaced is True and path.read_bytes().decode("ascii") == second
    assert (tmp_path / "taskweave-stdio.cmd.bak").read_bytes().decode("ascii") == first


def test_write_launcher_refuses_relative_folders_and_links(tmp_path):
    with pytest.raises(tunnel_setup.LauncherError):
        tunnel_setup.write_launcher("relative", launcher())
    real = tmp_path / "real"
    real.mkdir()
    try:
        (tmp_path / "link").symlink_to(real, target_is_directory=True)
        (real / "outside.txt").write_text("keep", encoding="utf-8")
        (tmp_path / "target-link").mkdir()
        (tmp_path / "target-link" / "taskweave-stdio.cmd").symlink_to(real / "outside.txt")
    except OSError:
        pytest.skip("symlinks are not available")
    with pytest.raises(tunnel_setup.LauncherError):
        tunnel_setup.write_launcher(tmp_path / "link", launcher())
    with pytest.raises(tunnel_setup.LauncherError):
        tunnel_setup.write_launcher(tmp_path / "target-link", launcher(), overwrite=True)
    assert (real / "outside.txt").read_text(encoding="utf-8") == "keep"
    assert not (real / "taskweave-stdio.cmd").exists()


# ---------------------------------------------------------------- hints

def test_known_failures_get_a_hint():
    cases = {
        "'C:TaskWeavetaskweave-stdio.cmd' is not recognized as an internal or external command": "forward slashes",
        "bind: Only one usage of each socket address is normally permitted": "port is taken",
        'environment variable "CONTROL_PLANE_API_KEY" is not set': "runtime key is not set",
        "502 Bad Gateway": "could not start",
        "stdio MCP command failed; requesting tunnel-client shutdown": "could not start",
        "profile_load FAIL ... cannot find the file specified": "profiles list",
        "Tunnels access required": "30 minutes",
    }
    for text, expected in cases.items():
        assert expected in (tunnel_setup.hint_for(text, "0.0.18") or ""), text
    assert tunnel_setup.hint_for("nothing we know about") is None
    assert tunnel_setup.hint_for("", "0.0.18") is None and tunnel_setup.hint_for(None) is None


def test_the_stdio_failure_wording_is_version_dependent():
    old = "stdio MCP command exited with exit status 2"
    new = "restarting stdio MCP child after unexpected exit"
    assert "taskweave-stderr.log" in tunnel_setup.hint_for(old, "0.0.18+abc")
    assert tunnel_setup.hint_for(old, "0.0.19") is None  # that signature is a 0.0.17/0.0.18 behavior
    assert "not success" in tunnel_setup.hint_for(new, "0.0.19")
    assert tunnel_setup.hint_for(new, "0.0.18") is None  # the restart wording does not exist before 0.0.19
    assert tunnel_setup.hint_for(old) and tunnel_setup.hint_for(new)  # unknown version: both are tried


# ---------------------------------------------------------------- the verified-versions manifest

@pytest.mark.parametrize("text,expected", [
    ("0.0.18+abc123", (0, 0, 18)), ("v0.0.17", (0, 0, 17)), ("tunnel-client 0.1.2 (build)", (0, 1, 2)),
    ("0.0.19\nsecond line 9.9.9", (0, 0, 19)), ("", None), ("no version", None), (None, None), (5, None),
])
def test_parse_version(text, expected):
    assert verified_manifest.parse_version(text) == expected


def test_assess_applies_the_floor_and_the_newer_than_manifest_note():
    below = verified_manifest.assess("0.0.16")
    assert below["supported"] is False and "older than 0.0.17" in below["note"]
    for version in verified_manifest.VERIFIED_VERSIONS:
        ok = verified_manifest.assess(version + "+x")
        assert ok["supported"] and ok["verified"] and ok["note"] == ""
    newer = verified_manifest.assess("0.0.20")
    assert newer["supported"] is True and newer["verified"] is False
    assert verified_manifest.newest_verified() in newer["note"]
    unreadable = verified_manifest.assess("garbage")
    assert unreadable["supported"] is False and unreadable["version"] is None


def test_the_floor_is_never_above_a_verified_version():
    for version in verified_manifest.VERIFIED_VERSIONS:
        assert verified_manifest.parse_version(version) >= verified_manifest.FLOOR
    for surface in verified_manifest.SURFACES:
        assert set(surface.verified_on) <= set(verified_manifest.VERIFIED_VERSIONS)


def test_the_manifest_the_stub_and_the_readme_agree():
    """Raising the floor or adding a version forces all three to be touched."""
    stub = (ROOT / "tests" / "fake_tunnel_client.py").read_text(encoding="utf-8")
    default = re.search(r'DEFAULT_VERSION = "([^"]+)"', stub).group(1)
    assert verified_manifest.assess(default)["verified"] is True
    readme = (ROOT / "docs" / "chatgpt-tunnel.md").read_text(encoding="utf-8")  # moved from the README (item 2.2)
    for version in verified_manifest.VERIFIED_VERSIONS:
        assert version in readme, f"the README does not mention verified tunnel-client {version}"
    newest_in_readme = max(
        (verified_manifest.parse_version(v) for v in re.findall(r"tunnel-client (\d+\.\d+\.\d+)", readme)),
        default=None)
    assert newest_in_readme is not None
    assert verified_manifest.parse_version(verified_manifest.newest_verified()) >= newest_in_readme


def test_0_0_19_is_verified_for_exactly_the_surfaces_that_were_run_on_it():
    """Pinned on purpose: adding 0.0.19 to a row means it was run on that release. /readyz is deliberately absent
    (it needs a real key and tunnel); the manual README checklist covers it."""
    on_19 = {s.name for s in verified_manifest.SURFACES if "0.0.19" in s.verified_on}
    assert on_19 == {
        "--version",
        "init --profile-dir D --sample sample_mcp_stdio_local --profile P --tunnel-id T --mcp-command C "
        "--health-listen-addr A [--control-plane-api-key-ref R]",
        "profiles list --profile-dir D --json",
        "profile lines tunnel_id, api_key and listen_addr",
        "doctor --profile P --profile-dir D --explain",
        "dev proxy --mcp-command C --print-json --duration 60s",
        "listen_addr in the generated profile",
        "stdio child failure",
    }
    readyz = next(s for s in verified_manifest.SURFACES if s.name == "/readyz")
    assert "0.0.19" not in readyz.verified_on


def test_the_manifest_summary_is_plain_data():
    summary = verified_manifest.summary()
    assert summary["floor"] == "0.0.17" and summary["verified"] == list(verified_manifest.VERIFIED_VERSIONS)
    json.dumps(summary)


# ---------------------------------------------------------------- the tool list and --setup-check

async def test_tool_names_match_what_the_server_registers(tmp_path, workspace, fake_bin):
    env = {**os.environ, "TASKWEAVE_WORKSPACE": str(workspace), "TASKWEAVE_CLAUDE_BIN": fake_bin,
           "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs")}
    params = StdioServerParameters(command=sys.executable, args=["-m", "taskweave_mcp"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            registered = {t.name for t in (await session.list_tools()).tools}
    assert registered == set(TOOL_NAMES)


@pytest.fixture
def real_state(tmp_path, workspace, fake_bin, monkeypatch):
    """A jobs folder with a job that a normal start would touch (recovery marks a dead running job failed)."""
    jobs = tmp_path / "real-jobs"
    job = jobs / ("a" * 32)
    job.mkdir(parents=True)
    meta = {"job_id": "a" * 32, "status": "running", "pid": 999999, "created_at": "2026-01-01T00:00:00+00:00",
            "permission_mode": "read_only", "provider": "claude"}
    (job / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    (job / "prompt.txt").write_text("x", encoding="utf-8")
    monkeypatch.setenv("TASKWEAVE_WORKSPACE", str(workspace))
    monkeypatch.setenv("TASKWEAVE_CLAUDE_BIN", fake_bin)
    monkeypatch.setenv("TASKWEAVE_JOBS_DIR", str(jobs))
    return jobs, job / "metadata.json"


def snapshot(folder):
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def test_setup_check_proves_the_configuration_and_leaves_real_job_state_alone(real_state):
    jobs, meta = real_state
    before = snapshot(jobs)
    result = tunnel_checks.prove_launcher([sys.executable, "-m", "taskweave_mcp", "--transport", "stdio",
                                           "--setup-check"], timeout=60)
    assert result["ok"] is True and result["lines"] == 2 and result["server_name"] == "TaskWeave"
    assert result["tools_missing"] == [] and result["tools_extra"] == []
    assert snapshot(jobs) == before  # no recovery, no heartbeat, no new job folder
    assert json.loads(meta.read_text(encoding="utf-8"))["status"] == "running"


def test_a_normal_start_does_touch_that_state(real_state):
    """The control for the test above: without --setup-check the same start would have changed it."""
    jobs, meta = real_state
    result = tunnel_checks.prove_launcher([sys.executable, "-m", "taskweave_mcp", "--transport", "stdio"], timeout=60)
    assert result["ok"] is True
    assert json.loads(meta.read_text(encoding="utf-8"))["status"] != "running"


def test_setup_check_still_validates_the_real_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKWEAVE_WORKSPACE", str(tmp_path / "missing"))
    monkeypatch.setenv("TASKWEAVE_JOBS_DIR", str(tmp_path / "jobs"))
    result = tunnel_checks.prove_launcher([sys.executable, "-m", "taskweave_mcp", "--transport", "stdio",
                                           "--setup-check"], timeout=60)
    assert result["ok"] is False and result["lines"] == 0
    assert not (tmp_path / "jobs").exists()


def test_setup_check_works_with_stdio_only(tmp_path, workspace, fake_bin, monkeypatch):
    import subprocess

    monkeypatch.setenv("TASKWEAVE_WORKSPACE", str(workspace))
    monkeypatch.setenv("TASKWEAVE_CLAUDE_BIN", fake_bin)
    done = subprocess.run([sys.executable, "-m", "taskweave_mcp", "--transport", "http", "--setup-check"],
                          capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    assert done.returncode == 2 and "stdio only" in done.stderr


def test_the_temporary_jobs_folder_is_removed(real_state, monkeypatch):
    import tempfile

    jobs, _ = real_state
    scratch = Path(tempfile.gettempdir())
    before = {p.name for p in scratch.glob("taskweave-setup-check-*")}
    tunnel_checks.prove_launcher([sys.executable, "-m", "taskweave_mcp", "--transport", "stdio", "--setup-check"])
    assert {p.name for p in scratch.glob("taskweave-setup-check-*")} <= before


async def test_proving_in_the_background_does_not_block_the_event_loop(real_state):
    result = await asyncio.get_running_loop().run_in_executor(None, lambda: tunnel_checks.prove_launcher(
        [sys.executable, "-m", "taskweave_mcp", "--transport", "stdio", "--setup-check"]))
    assert result["ok"] is True


# ------------------------------------------------------------------ non-ASCII paths (review item 3.10)


def test_a_non_ascii_path_uses_its_short_name_in_the_launcher(monkeypatch):
    exe = r"C:\Home\José\AppData\Local\TaskWeave\venv\Scripts\taskweave.exe"
    short = {exe: r"C:\Home\JOS~1\APPDATA\LOCAL\TASKWE~1\venv\Scripts\TASKWE~1.EXE",
             r"C:\Home\José\work": r"C:\Home\JOS~1\work",
             r"C:\Home\José\jobs": r"C:\Home\JOS~1\jobs",
             r"C:\Home\José\data": r"C:\Home\JOS~1\data"}
    monkeypatch.setattr(tunnel_setup, "_short_path", short.get)
    text = tunnel_setup.launcher_text(
        taskweave_exe=exe,
        workspace=r"C:\Home\José\work", jobs_dir=r"C:\Home\José\jobs",
        data_dirs=r"C:\Home\José\data;E:\plain", folders=r"site|read_write|C:\Home\José\work",
    )
    assert text.isascii()
    assert r'set "TASKWEAVE_WORKSPACE=C:\Home\JOS~1\work"' in text
    assert r'set "TASKWEAVE_DATA_DIRS=C:\Home\JOS~1\data;E:\plain"' in text
    assert r'set "TASKWEAVE_FOLDERS=site|read_write|C:\Home\JOS~1\work"' in text
    assert r"TASKWE~1.EXE" in text


def test_without_a_short_name_the_refusal_says_how_to_fix_it(monkeypatch):
    monkeypatch.setattr(tunnel_setup, "_short_path", lambda path: None)
    with pytest.raises(tunnel_setup.LauncherError) as caught:
        tunnel_setup.launcher_text(taskweave_exe=r"C:\TW\taskweave.exe", workspace=r"C:\Home\José\work",
                                   jobs_dir=r"C:\jobs")
    assert "short (8.3) name" in str(caught.value) and "-Root" in str(caught.value)


def test_plain_ascii_paths_are_never_shortened(monkeypatch):
    monkeypatch.setattr(tunnel_setup, "_short_path", lambda path: pytest.fail("asked for an ASCII path"))
    assert tunnel_setup.ascii_path(r"C:\TaskWeave\venv") == r"C:\TaskWeave\venv"
    assert tunnel_setup.ascii_path(None) is None
