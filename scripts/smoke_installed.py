#!/usr/bin/env python3
"""Smoke-test an *installed* TaskWeave wheel: commands, imports, and a real MCP job with the stub CLI.

Run it with the Python of the clean environment the wheel was installed into, from a folder that
is not the source checkout:

    <venv>/python scripts/smoke_installed.py --fake-claude tests/fake_claude.py

It never calls the real Claude CLI. Exit status 0 means every check passed, 1 means a check
failed, 2 means the command was used wrongly. Needs only the standard library plus the
dependencies the wheel itself installs (the MCP SDK).
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import warnings
from pathlib import Path

SCRIPTS = {
    "taskweave": "taskweave_mcp.__main__:main",
    "taskweave-mcp": "taskweave_mcp.__main__:main",
    "taskweave-viewer": "taskweave_mcp.viewer:main",
    "taskweave-control": "taskweave_mcp.control:main",
    "claude-research-bridge": "taskweave_mcp._legacy:main",
    "claude-research-bridge-viewer": "taskweave_mcp._legacy:viewer_main",
}
TOOLS = {  # the default TASKWEAVE_TOOL_NAMES=both: the task names and the older research names
    "start_task", "check_task", "get_task_result", "cancel_task",
    "list_tasks", "list_task_artifacts", "get_task_artifact", "list_providers",
    "start_research_job", "check_research_job", "get_research_result", "cancel_research_job",
    "list_research_jobs", "list_job_artifacts", "get_job_artifact",
}
OWN_PREFIXES = ("TASKWEAVE_", "CLAUDE_BRIDGE_", "MODEL_CLI_", "CLAUDE_BIN")

failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {label}" + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(label)


def clean_env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(OWN_PREFIXES)}
    env.update(extra)
    return env


def command_path(name: str) -> str | None:
    return shutil.which(name, path=sysconfig.get_path("scripts"))


def run(name: str, *args: str) -> subprocess.CompletedProcess:
    path = command_path(name)
    if path is None:
        return subprocess.CompletedProcess([name, *args], 127, "", f"{name}: command not found")
    return subprocess.run([path, *args], capture_output=True, text=True, timeout=120,
                          env=clean_env(), stdin=subprocess.DEVNULL)


def notice(old: str, new: str) -> str:
    return (f"Note: '{old}' has been renamed '{new}'. The old name still works for now; "
            f"please switch to '{new}'.")


def check_installation(version: str) -> None:
    import taskweave_mcp

    check("the package is imported from the installed environment, not a checkout",
          "site-packages" in Path(taskweave_mcp.__file__).parts, taskweave_mcp.__file__)
    check("the working folder is not a source checkout", not (Path.cwd() / "src" / "taskweave_mcp").exists())
    try:
        dist = importlib.metadata.distribution("taskweave-mcp")
    except importlib.metadata.PackageNotFoundError:
        check("the taskweave-mcp distribution is installed (not just importable)", False,
              "no installed metadata; install the built wheel into a clean environment")
    else:
        check("distribution metadata says taskweave-mcp at the package version", dist.version == version,
              dist.version)
        declared = {ep.name: f"{ep.value}" for ep in dist.entry_points if ep.group == "console_scripts"}
        check("the six console scripts are declared", declared == SCRIPTS, str(declared))
    page = Path(taskweave_mcp.__file__).parent / "viewer_page.html"
    check("the viewer page was installed and is titled TaskWeave",
          page.is_file() and "TaskWeave Session Viewer" in page.read_text(encoding="utf-8"))
    check("the viewer page script was installed", page.with_name("viewer_page.js").is_file())
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        old = importlib.import_module("claude_research_bridge.config")
    check("the old import name gives the same module object", old is importlib.import_module("taskweave_mcp.config"))


def check_commands(version: str) -> None:
    for name in SCRIPTS:
        check(f"command exists: {name}", command_path(name) is not None)
    for name in ("taskweave", "taskweave-mcp"):
        proc = run(name, "--version")
        check(f"{name} --version", proc.returncode == 0 and proc.stdout == f"taskweave {version}\n"
              and proc.stderr == "", f"{proc.returncode} {proc.stdout!r} {proc.stderr!r}")
    proc = run("taskweave-control", "--help")
    check("taskweave-control --help", proc.returncode == 0 and proc.stdout.startswith("usage: taskweave-control")
          and proc.stderr == "", f"{proc.returncode} {proc.stderr!r}")
    proc = run("taskweave-viewer", "--help")
    check("taskweave-viewer --help", proc.returncode == 0 and proc.stdout.startswith("usage: taskweave-viewer")
          and proc.stderr == "", f"{proc.returncode} {proc.stderr!r}")
    proc = run("claude-research-bridge", "--version")
    check("claude-research-bridge --version prints the result and one notice on stderr",
          proc.returncode == 0 and proc.stdout == f"taskweave {version}\n"
          and proc.stderr.splitlines() == [notice("claude-research-bridge", "taskweave")],
          f"{proc.returncode} {proc.stdout!r} {proc.stderr!r}")
    proc = run("claude-research-bridge-viewer", "--help")
    check("claude-research-bridge-viewer --help prints the result and one notice on stderr",
          proc.returncode == 0 and proc.stdout.startswith("usage: taskweave-viewer")
          and proc.stderr.splitlines() == [notice("claude-research-bridge-viewer", "taskweave-viewer")],
          f"{proc.returncode} {proc.stderr!r}")
    proc = run("taskweave")
    check("without a workspace the command fails fast with a clear message",
          proc.returncode == 2 and proc.stdout == "" and "TASKWEAVE_WORKSPACE is required" in proc.stderr,
          f"{proc.returncode} {proc.stderr!r}")


async def mcp_session(command: str, env: dict[str, str], body) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async with stdio_client(StdioServerParameters(command=command, args=[], env=env)) as (read, write):
        async with ClientSession(read, write) as session:
            await body(session, await session.initialize())


async def call(session, name: str, **args):
    return json.loads((await session.call_tool(name, args)).content[0].text)


def check_mcp(fake_claude: Path, version: str) -> None:
    with tempfile.TemporaryDirectory(prefix="taskweave-smoke-") as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "workspace").mkdir()
        env = clean_env(TASKWEAVE_WORKSPACE=str(tmp_path / "workspace"), TASKWEAVE_CLAUDE_BIN=str(fake_claude),
                        TASKWEAVE_JOBS_DIR=str(tmp_path / "jobs"))
        results: dict[str, object] = {}

        async def job_round_trip(session, init):
            results["name"] = init.serverInfo.name
            results["version"] = init.serverInfo.version
            results["tools"] = {t.name for t in (await session.list_tools()).tools}
            job = await call(session, "start_research_job", prompt="smoke test")
            status = {}
            for _ in range(300):
                status = await call(session, "check_research_job", job_id=job["job_id"])
                if status["status"] in ("completed", "failed", "timed_out", "cancelled"):
                    break
                await asyncio.sleep(0.1)
            results["status"] = status.get("status")
            results["mode"] = job.get("permission_mode")
            result = await call(session, "get_research_result", job_id=job["job_id"])
            results["report"] = result.get("report")

        async def handshake_only(session, init):
            results["legacy_name"] = init.serverInfo.name
            results["legacy_tools"] = {t.name for t in (await session.list_tools()).tools}

        try:
            asyncio.run(mcp_session(command_path("taskweave"), env, job_round_trip))
            asyncio.run(mcp_session(command_path("claude-research-bridge"), env, handshake_only))
        except Exception as exc:  # report, do not crash the remaining output
            check("MCP sessions ran", False, f"{type(exc).__name__}: {exc}")
            return
        check("MCP server reports the name TaskWeave", results.get("name") == "TaskWeave", str(results.get("name")))
        check("MCP server reports the TaskWeave version, not the MCP SDK version",
              results.get("version") == version, str(results.get("version")))
        check("MCP server lists the tools", results.get("tools") == TOOLS, str(results.get("tools")))
        check("a job runs to completion through the installed command", results.get("status") == "completed",
              str(results.get("status")))
        check("the job defaults to read_only", results.get("mode") == "read_only", str(results.get("mode")))
        check("the stub's report comes back", results.get("report") == "BRIDGE_JOB_OK", str(results.get("report")))
        check("the old command also completes an MCP handshake (stdout stays clean)",
              results.get("legacy_name") == "TaskWeave" and results.get("legacy_tools") == TOOLS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test an installed TaskWeave wheel (stub CLI only).")
    parser.add_argument("--fake-claude", required=True, type=Path, help="path to tests/fake_claude.py")
    args = parser.parse_args(argv)
    if not args.fake_claude.is_file():
        print(f"Not a file: {args.fake_claude}", file=sys.stderr)
        return 2
    try:
        import taskweave_mcp
    except ImportError as exc:
        print(f"taskweave_mcp is not installed in this Python ({sys.executable}): {exc}", file=sys.stderr)
        return 2
    print(f"Python {sys.version.split()[0]} at {sys.executable}")
    check_installation(taskweave_mcp.__version__)
    check_commands(taskweave_mcp.__version__)
    check_mcp(args.fake_claude.resolve(), taskweave_mcp.__version__)
    print(f"\n{'FAILED' if failures else 'OK'}: {len(failures)} failing check(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
