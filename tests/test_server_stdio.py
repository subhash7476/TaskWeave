import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def server_params(tmp_path, workspace, fake_bin, **extra):
    env = dict(os.environ)
    env.update({
        "TASKWEAVE_WORKSPACE": str(workspace),
        "TASKWEAVE_CLAUDE_BIN": fake_bin,
        "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"),
    })
    env.update(extra)
    return StdioServerParameters(command=sys.executable, args=["-m", "taskweave_mcp"], env=env)


async def call(session, name, **args):
    result = await session.call_tool(name, args)
    return json.loads(result.content[0].text)


async def running_status(session, job_id, timeout=5.0):
    """The job's status once it runs. Waited for, not read once: when the server's watchdog is the one
    starting a job, the start call returns while that launch is in progress and the job reads "queued"."""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        status = await call(session, "check_research_job", job_id=job_id)
        if status["status"] != "queued" or asyncio.get_running_loop().time() > deadline:
            return status
        await asyncio.sleep(0.05)


async def test_round_trip(tmp_path, workspace, fake_bin):
    params = server_params(tmp_path, workspace, fake_bin)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = {t.name for t in (await session.list_tools()).tools}
            assert {
                "start_research_job", "check_research_job", "get_research_result",
                "list_job_artifacts", "get_job_artifact", "list_providers",
            } <= tools

            started = await call(session, "start_research_job", prompt="Reply with exactly BRIDGE_JOB_OK.")
            job_id = started["job_id"]
            assert len(job_id) == 32

            for _ in range(200):
                status = await call(session, "check_research_job", job_id=job_id)
                if status["status"] not in ("queued", "running"):
                    break
                await asyncio.sleep(0.1)
            assert status["status"] == "completed"

            result = await call(session, "get_research_result", job_id=job_id)
            assert result["report"] == "BRIDGE_JOB_OK"
            assert result["return_code"] == 0


async def test_start_returns_quickly_for_slow_job(tmp_path, workspace, fake_bin):
    params = server_params(tmp_path, workspace, fake_bin, FAKE_CLAUDE_MODE="sleep")
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            started = await asyncio.wait_for(call(session, "start_research_job", prompt="slow"), 10)
            status = await running_status(session, started["job_id"])
            assert status["status"] == "running"
            await call(session, "get_research_result", job_id=started["job_id"])  # must not block
            # the server process exits when the client disconnects; the stub job is cleaned up below
            pid = json.loads(
                (tmp_path / "jobs" / started["job_id"] / "metadata.json").read_text()
            )["pid"]
    from taskweave_mcp import runner
    runner.terminate_tree(pid)


async def test_errors_are_json_not_exceptions(tmp_path, workspace, fake_bin):
    params = server_params(tmp_path, workspace, fake_bin)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            invalid = await call(session, "check_research_job", job_id="../../x")
            assert "Invalid job ID" in invalid["error"]
            assert invalid["error_code"] == "invalid_job_id"
            unknown = await call(session, "get_research_result", job_id="a" * 32)
            assert "Unknown job ID" in unknown["error"]
            assert unknown["error_code"] == "job_not_found"
            empty = await call(session, "start_research_job", prompt=" ")
            assert "empty" in empty["error"]
            assert empty["error_code"] == "invalid_prompt"


async def test_watch_url_only_when_a_viewer_is_configured(tmp_path, workspace, fake_bin):
    plain = server_params(tmp_path / "plain", workspace, fake_bin)
    async with stdio_client(plain) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            started = await call(session, "start_research_job", prompt="x")
            assert "watch_url" not in started
            assert "watch_url" not in started["next"]

    watched = server_params(
        tmp_path / "watched", workspace, fake_bin,
        TASKWEAVE_VIEWER_URL="http://127.0.0.1:8765",
    )
    async with stdio_client(watched) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            started = await call(session, "start_research_job", prompt="x")
            expected = f"http://127.0.0.1:8765/#{started['job_id']}"
            assert started["watch_url"] == expected
            assert expected in started["next"]
            assert str(tmp_path) not in json.dumps(started)


async def test_cancel_and_list_tools(tmp_path, workspace, fake_bin):
    params = server_params(tmp_path, workspace, fake_bin, FAKE_CLAUDE_MODE="sleep", FAKE_CLAUDE_SLEEP="120")
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = {t.name for t in (await session.list_tools()).tools}
            assert {"cancel_research_job", "list_research_jobs"} <= tools

            assert (await call(session, "list_research_jobs"))["jobs"] == []
            a = (await call(session, "start_research_job", prompt="a"))["job_id"]
            b = (await call(session, "start_research_job", prompt="b"))["job_id"]
            assert (await running_status(session, a))["status"] == "running"
            listed = (await call(session, "list_research_jobs"))["jobs"]
            assert {j["job_id"]: j["status"] for j in listed} == {a: "running", b: "queued"}

            assert (await call(session, "cancel_research_job", job_id=b))["status"] == "cancelled"
            pid = json.loads((tmp_path / "jobs" / a / "metadata.json").read_text())["pid"]
            assert (await call(session, "cancel_research_job", job_id=a))["status"] == "cancelled"
            res = await call(session, "get_research_result", job_id=a)
            assert res["status"] == "cancelled" and res["reason"] == "cancelled_by_user"

            assert "Invalid job ID" in (await call(session, "cancel_research_job", job_id="../x"))["error"]
            assert "Unknown job ID" in (await call(session, "cancel_research_job", job_id="e" * 32))["error"]
    import psutil
    for _ in range(100):
        if not psutil.pid_exists(pid):
            break
        await asyncio.sleep(0.1)
    assert not psutil.pid_exists(pid)


async def test_cancel_finished_job_is_harmless(tmp_path, workspace, fake_bin):
    params = server_params(tmp_path, workspace, fake_bin)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            job_id = (await call(session, "start_research_job", prompt="x"))["job_id"]
            for _ in range(200):
                if (await call(session, "check_research_job", job_id=job_id))["status"] == "completed":
                    break
                await asyncio.sleep(0.1)
            assert (await call(session, "cancel_research_job", job_id=job_id))["status"] == "completed"


async def test_permission_mode_over_mcp(tmp_path, workspace, fake_bin):
    params = server_params(tmp_path, workspace, fake_bin, FAKE_CLAUDE_MODE="sleep", FAKE_CLAUDE_SLEEP="120",
                           CLAUDE_BRIDGE_MAX_PERMISSION_MODE="read_write", CLAUDE_BRIDGE_MAX_CONCURRENT="3")
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            schema = next(t for t in (await session.list_tools()).tools if t.name == "start_research_job").inputSchema
            # No schema default: a client fills defaults from the schema, which would stop the operator's
            # default mode from applying. The server uses TASKWEAVE_DEFAULT_PERMISSION_MODE (read_only unless set).
            assert schema["properties"]["permission_mode"].get("default") is None
            assert schema["required"] == ["prompt"]  # existing callers that send only a prompt keep working

            default = await call(session, "start_research_job", prompt="a")
            assert default["permission_mode"] == "read_only"
            rw = await call(session, "start_research_job", prompt="b", permission_mode="read_write")
            assert rw["permission_mode"] == "read_write"

            too_high = await call(session, "start_research_job", prompt="c", permission_mode="full_repository")
            assert "not permitted on this server" in too_high["error"] and "job_id" not in too_high
            invalid = await call(session, "start_research_job", prompt="c", permission_mode="root")
            assert "Invalid permission_mode" in invalid["error"] and "job_id" not in invalid

            assert (await call(session, "check_research_job", job_id=rw["job_id"]))["permission_mode"] == "read_write"
            listed = {j["job_id"]: j["permission_mode"] for j in (await call(session, "list_research_jobs"))["jobs"]}
            assert listed == {default["job_id"]: "read_only", rw["job_id"]: "read_write"}  # rejected ones never exist
            for j in listed:
                await call(session, "cancel_research_job", job_id=j)


async def test_canonical_permission_mode_ceiling_over_mcp(tmp_path, workspace, fake_bin):
    params = server_params(
        tmp_path,
        workspace,
        fake_bin,
        FAKE_CLAUDE_MODE="sleep",
        FAKE_CLAUDE_SLEEP="120",
        TASKWEAVE_MAX_PERMISSION_MODE="read_write",
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            job = await call(session, "start_research_job", prompt="x", permission_mode="read_write")
            assert job["permission_mode"] == "read_write"
            await call(session, "cancel_research_job", job_id=job["job_id"])


async def test_full_repository_accepted_only_with_operator_opt_in(tmp_path, workspace, fake_bin):
    params = server_params(tmp_path, workspace, fake_bin, CLAUDE_BRIDGE_MAX_PERMISSION_MODE="full_repository")
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            job = await call(session, "start_research_job", prompt="x", permission_mode="full_repository")
            assert job["permission_mode"] == "full_repository"
            for _ in range(200):
                if (await call(session, "check_research_job", job_id=job["job_id"]))["status"] == "completed":
                    break
                await asyncio.sleep(0.1)
            result = await call(session, "get_research_result", job_id=job["job_id"])
            assert result["permission_mode"] == "full_repository"


async def test_artifact_and_provider_tools_over_mcp(tmp_path, workspace, fake_bin):
    params = server_params(tmp_path, workspace, fake_bin)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            providers = await call(session, "list_providers")
            assert [p["id"] for p in providers["providers"]] == ["claude"]
            job = await call(session, "start_research_job", prompt="x")
            for _ in range(200):
                status = await call(session, "check_research_job", job_id=job["job_id"])
                if status["status"] == "completed":
                    break
                await asyncio.sleep(0.1)
            assert status["status"] == "completed"
            listing = await call(session, "list_job_artifacts", job_id=job["job_id"])
            assert listing["count"] >= 1
            artifact = listing["artifacts"][0]
            content = await call(
                session, "get_job_artifact",
                job_id=job["job_id"], artifact_id=artifact["artifact_id"],
            )
            assert content["encoding"] == "text"
            assert "BRIDGE_JOB_OK" in content["content"]


async def test_server_info_reports_taskweave_version(tmp_path, workspace, fake_bin):
    # Regression: FastMCP 1.x reported the MCP SDK's version (e.g. 1.30.0) as serverInfo.version.
    from taskweave_mcp import __version__

    params = server_params(tmp_path, workspace, fake_bin)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
    assert init.serverInfo.name == "TaskWeave"
    assert init.serverInfo.version == __version__


async def test_finished_job_is_readable_from_a_new_server_process(tmp_path, workspace, fake_bin):
    # One session runs the job start-to-finish (the supported pattern: keep one server process
    # for start, poll and result). A later, separate process must still serve the finished
    # result from disk and must not rewrite it as server_restarted.
    params = server_params(tmp_path, workspace, fake_bin)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            job_id = (await call(session, "start_research_job", prompt="x"))["job_id"]
            for _ in range(200):
                status = await call(session, "check_research_job", job_id=job_id)
                if status["status"] not in ("queued", "running"):
                    break
                await asyncio.sleep(0.1)
            assert status["status"] == "completed"

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await call(session, "get_research_result", job_id=job_id)
            listed = (await call(session, "list_research_jobs"))["jobs"]
    assert result["status"] == "completed" and result["reason"] is None
    assert result["report"] == "BRIDGE_JOB_OK" and result["return_code"] == 0
    assert [j["job_id"] for j in listed] == [job_id]


def test_uncreatable_jobs_dir_fails_with_a_clear_message(tmp_path, workspace, fake_bin):
    import subprocess

    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x")
    env = dict(os.environ, TASKWEAVE_WORKSPACE=str(workspace), TASKWEAVE_CLAUDE_BIN=fake_bin,
               TASKWEAVE_JOBS_DIR=str(blocker / "jobs"))
    proc = subprocess.run([sys.executable, "-m", "taskweave_mcp"], env=env,
                          capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    assert proc.returncode == 2
    assert proc.stdout == ""  # stdout is reserved for MCP traffic
    assert "Cannot create or read the jobs directory" in proc.stderr
    assert "TASKWEAVE_JOBS_DIR" in proc.stderr
    assert "Traceback" not in proc.stderr


def test_missing_workspace_fails_fast(tmp_path, fake_bin):
    import subprocess

    env = dict(os.environ, CLAUDE_BIN=fake_bin)
    env.pop("CLAUDE_BRIDGE_WORKSPACE", None)
    env.pop("TASKWEAVE_WORKSPACE", None)
    proc = subprocess.run([sys.executable, "-m", "taskweave_mcp"], env=env,
                          capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    assert proc.returncode == 2
    assert "TASKWEAVE_WORKSPACE is required" in proc.stderr
