"""The pre-rename commands: one notice on stderr, stdout and behaviour untouched."""

import os
import subprocess
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import taskweave_mcp
from taskweave_mcp import _legacy

TOOLS = {
    "start_research_job", "check_research_job", "get_research_result", "cancel_research_job",
    "list_research_jobs", "list_job_artifacts", "get_job_artifact", "list_providers",
}


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("TASKWEAVE_", "CLAUDE_BRIDGE_", "MODEL_CLI_"))}
    env.update(extra)
    return env


def run_entry_point(function, *argv):
    """Run a console-script entry point exactly as a generated script would."""
    code = (f"import sys; sys.argv = ['x', *{list(argv)!r}]; "
            f"from taskweave_mcp._legacy import {function}; sys.exit({function}())")
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          env=clean_env(), stdin=subprocess.DEVNULL)


def stderr_lines(proc):
    return [line for line in proc.stderr.splitlines() if line.strip()]


def test_legacy_command_prints_one_notice_on_stderr_and_runs_the_real_command():
    proc = run_entry_point("main", "--version")
    assert proc.returncode == 0
    assert proc.stdout == f"taskweave {taskweave_mcp.__version__}\n"
    assert stderr_lines(proc) == [
        "Note: 'claude-research-bridge' has been renamed 'taskweave'. The old name still works for now; "
        "please switch to 'taskweave'."
    ]


def test_legacy_viewer_prints_one_notice_and_runs_the_real_viewer():
    proc = run_entry_point("viewer_main", "--help")
    assert proc.returncode == 0
    assert proc.stdout.startswith("usage: taskweave-viewer")
    assert stderr_lines(proc) == [
        "Note: 'claude-research-bridge-viewer' has been renamed 'taskweave-viewer'. The old name still "
        "works for now; please switch to 'taskweave-viewer'."
    ]


@pytest.mark.parametrize("function", ["main", "viewer_main"])
def test_no_python_warning_text_leaks_into_the_notice(function):
    proc = run_entry_point(function, "--help")
    assert "Warning" not in proc.stderr and "Traceback" not in proc.stderr


def test_exit_codes_and_errors_pass_through_with_the_notice_shown_once():
    proc = run_entry_point("main")  # no workspace configured
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "TASKWEAVE_WORKSPACE is required" in proc.stderr
    assert proc.stderr.count("has been renamed") == 1

    bad = run_entry_point("main", "--transport", "bogus")
    assert bad.returncode == 2 and bad.stdout == ""


def test_in_process_wrapper_delegates(capsys):
    with pytest.raises(SystemExit) as exc:
        _legacy.main(["--version"])
    assert exc.value.code == 0
    captured = capsys.readouterr()
    assert captured.out == f"taskweave {taskweave_mcp.__version__}\n"
    assert captured.err.count("has been renamed") == 1


@pytest.mark.parametrize("module", ["claude_research_bridge", "taskweave_mcp"])
async def test_stdio_protocol_stays_clean_with_the_old_and_new_module_names(tmp_path, workspace, fake_bin, module):
    """A stray byte on stdout would break the handshake, so this proves the notice stays on stderr."""
    env = clean_env(TASKWEAVE_WORKSPACE=str(workspace), TASKWEAVE_CLAUDE_BIN=fake_bin,
                    TASKWEAVE_JOBS_DIR=str(tmp_path / "jobs"))
    params = StdioServerParameters(command=sys.executable, args=["-m", module], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            assert init.serverInfo.name == "TaskWeave"
            tools = await session.list_tools()
            assert {t.name for t in tools.tools} == TOOLS
