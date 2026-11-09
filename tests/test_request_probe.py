"""The request metadata probe (thread-linking plan, P0.2): start_task's _meta keys as salted hashes."""

import asyncio
import json
import logging
import os
import sys

import pytest
from conftest import wait_for
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from taskweave_mcp import request_probe
from taskweave_mcp.config import load_config
from taskweave_mcp.jobs import JobManager
from taskweave_mcp.server import create_server, request_meta

SECRET_A = "conversation-A-do-not-store"
SECRET_B = "conversation-B-do-not-store"


def probe_lines(jobs_dir):
    path = jobs_dir / request_probe.PROBE_FILE
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# ------------------------------------------------------------------ the record itself

def test_values_are_hashed_never_stored(tmp_path):
    request_probe.record(tmp_path, tool="start_task", job_id="a" * 32,
                         meta={"openai/conversation": SECRET_A, "locale": "en-US"},
                         client={"name": "chatgpt", "version": "1"})
    text = (tmp_path / request_probe.PROBE_FILE).read_text(encoding="utf-8")
    assert SECRET_A not in text and "en-US" not in text
    assert (tmp_path / request_probe.SALT_FILE).read_text(encoding="ascii") not in text
    [line] = probe_lines(tmp_path)
    assert line["tool"] == "start_task" and line["job_id"] == "a" * 32
    assert line["client"] == {"name": "chatgpt", "version": "1"}
    assert set(line["meta"]) == {"openai/conversation", "locale"}
    entry = line["meta"]["openai/conversation"]
    assert entry["type"] == "string" and len(entry["hash"]) == request_probe.HASH_CHARS


def test_equal_values_match_and_different_values_differ(tmp_path):
    key = request_probe.salt(tmp_path)
    one = request_probe.describe({"c": SECRET_A}, key)["c"]["hash"]
    again = request_probe.describe({"c": SECRET_A}, key)["c"]["hash"]
    other = request_probe.describe({"c": SECRET_B}, key)["c"]["hash"]
    assert one == again != other


def test_the_salt_survives_a_restart_so_hashes_stay_comparable(tmp_path):
    first = request_probe.describe({"c": SECRET_A}, request_probe.salt(tmp_path))
    later = request_probe.describe({"c": SECRET_A}, request_probe.salt(tmp_path))  # read back from the file
    assert first == later
    elsewhere = tmp_path / "other"
    elsewhere.mkdir()
    assert request_probe.describe({"c": SECRET_A}, request_probe.salt(elsewhere)) != first


def test_no_meta_differs_from_empty_meta_and_objects_list_their_keys(tmp_path):
    key = request_probe.salt(tmp_path)
    assert request_probe.describe(None, key) is None
    assert request_probe.describe({}, key) == {}
    entry = request_probe.describe({"loc": {"city": "x", "country": "y"}}, key)["loc"]
    assert entry["type"] == "object" and entry["keys"] == ["city", "country"]
    assert "x" not in json.dumps(entry)


def test_many_keys_are_capped(tmp_path):
    meta = {f"k{i:03}": i for i in range(request_probe.MAX_KEYS + 5)}
    described = request_probe.describe(meta, request_probe.salt(tmp_path))
    assert len(described) == request_probe.MAX_KEYS + 1
    assert described["(more keys)"]["count"] == 5


def test_recording_stops_at_the_size_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(request_probe, "MAX_PROBE_BYTES", 10)
    for _ in range(3):
        request_probe.record(tmp_path, tool="start_task", job_id=None, meta={"a": 1}, client=None)
    assert len(probe_lines(tmp_path)) == 1


def test_recording_never_raises(tmp_path):
    not_a_folder = tmp_path / "file"
    not_a_folder.write_text("x", encoding="utf-8")
    request_probe.record(not_a_folder, tool="start_task", job_id=None, meta={"a": 1}, client=None)


def test_the_setting_is_off_by_default_and_read_from_the_environment(workspace, tmp_path):
    base = {"TASKWEAVE_WORKSPACE": str(workspace), "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"),
            "TASKWEAVE_CLAUDE_BIN": sys.executable}
    assert load_config(base).debug_request_meta is False
    assert load_config({**base, "TASKWEAVE_DEBUG_REQUEST_META": "true"}).debug_request_meta is True


# ------------------------------------------------------------------ the server

def call(mcp, name, **args):
    out = asyncio.run(mcp.call_tool(name, args))
    blocks = out[0] if isinstance(out, tuple) else out
    return json.loads(blocks[0].text)


@pytest.fixture
def server(make_config):
    made = []

    def make(**overrides):
        m = JobManager(make_config(**overrides), poll_interval=0.05)
        made.append(m)
        return m, create_server(m)

    yield make
    for m in made:
        m.close()


def finished(m, job_id):
    assert wait_for(lambda: m.get_status(job_id)["status"] == "completed"), m.get_status(job_id)


def test_off_by_default_nothing_is_recorded(server):
    m, mcp = server()
    started = call(mcp, "start_task", prompt="x")
    finished(m, started["job_id"])
    assert not (m.jobs_dir / request_probe.PROBE_FILE).exists()


def test_on_a_call_without_a_request_records_no_meta(server):
    m, mcp = server(debug_request_meta=True)
    started = call(mcp, "start_task", prompt="x")
    finished(m, started["job_id"])
    [line] = probe_lines(m.jobs_dir)
    assert line["job_id"] == started["job_id"] and line["meta"] is None and line["client"] is None
    assert line["error_code"] is None


def test_a_refused_start_is_still_recorded_without_a_job(server):
    m, mcp = server(debug_request_meta=True)
    assert call(mcp, "start_task", prompt=" ")["error_code"] == "invalid_prompt"
    [line] = probe_lines(m.jobs_dir)
    assert line["job_id"] is None and line["error_code"] == "invalid_prompt"


def server_log(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "taskweave_mcp.server"]


def test_a_refused_start_logs_its_code_and_thread_never_the_prompt(server, caplog):
    # In a ChatGPT test, six calls were refused and the log could not say why (thread-linking plan, v5.2).
    m, mcp = server()
    caplog.set_level(logging.INFO, logger="taskweave_mcp.server")
    thread = "b" * 32
    reply = call(mcp, "start_task", prompt="PROMPT-TEXT", permission_mode="bogus", thread_id=thread)
    assert server_log(caplog) == [f"start_task refused for thread {thread}: {reply['error_code']}"]
    assert "PROMPT-TEXT" not in caplog.text and reply["error"] not in caplog.text


def test_a_refusal_never_logs_a_thread_id_that_is_not_one(server, caplog):
    m, mcp = server()
    caplog.set_level(logging.INFO, logger="taskweave_mcp.server")
    reply = call(mcp, "start_task", prompt="x", thread_id="../not-an-id")
    assert reply["error_code"] == "invalid_thread_id"
    assert server_log(caplog) == ["start_task refused: invalid_thread_id"]


def test_an_accepted_start_logs_no_refusal(server, caplog):
    m, mcp = server()
    caplog.set_level(logging.INFO, logger="taskweave_mcp.server")
    finished(m, call(mcp, "start_task", prompt="x")["job_id"])
    assert server_log(caplog) == []


def test_request_meta_outside_a_request_is_empty():
    assert request_meta(None) == (None, None)


def test_the_probe_adds_nothing_to_the_tool_schema(server):
    _, mcp = server(debug_request_meta=True)
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    assert "ctx" not in tools["start_task"].inputSchema["properties"]
    assert "ctx" not in tools["start_research_job"].inputSchema["properties"]


async def test_over_stdio_the_client_meta_is_compared_by_hash(tmp_path, workspace, fake_bin):
    env = dict(os.environ)
    env.update({
        "TASKWEAVE_WORKSPACE": str(workspace),
        "TASKWEAVE_CLAUDE_BIN": fake_bin,
        "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"),
        "TASKWEAVE_DEBUG_REQUEST_META": "true",
    })
    params = StdioServerParameters(command=sys.executable, args=["-m", "taskweave_mcp"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            for meta in ({"openai/conversation": SECRET_A}, {"openai/conversation": SECRET_A},
                         {"openai/conversation": SECRET_B}, None):
                result = await session.call_tool("start_task", {"prompt": "x"}, meta=meta)
                assert "job_id" in json.loads(result.content[0].text)
    jobs_dir = tmp_path / "jobs"
    text = (jobs_dir / request_probe.PROBE_FILE).read_text(encoding="utf-8")
    assert SECRET_A not in text and SECRET_B not in text
    a1, a2, b, none = probe_lines(jobs_dir)
    assert a1["client"]["name"]  # the client's name from the MCP handshake
    hashes = [line["meta"]["openai/conversation"]["hash"] for line in (a1, a2, b)]
    assert hashes[0] == hashes[1] != hashes[2]
    assert "progressToken" not in a1["meta"]
    assert none["meta"] is None
