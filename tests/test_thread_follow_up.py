"""The follow_up hint in start, check and result replies (thread-linking plan, P0.1)."""

import asyncio
import json

import pytest
from conftest import wait_for

from taskweave_mcp.jobs import JobManager
from taskweave_mcp.server import DESCRIPTIONS, create_server, follow_up


@pytest.fixture
def server(make_config):
    m = JobManager(make_config(), poll_interval=0.05)
    yield m, create_server(m)
    m.close()


def call(mcp, name, **args):
    out = asyncio.run(mcp.call_tool(name, args))
    blocks = out[0] if isinstance(out, tuple) else out
    return json.loads(blocks[0].text)


def hint(thread_id, turn):
    return (f"This work is thread {thread_id}, turn {turn}. "
            f'For a follow-up in this same conversation, pass thread_id="{thread_id}".')


def finished(m, job_id):
    assert wait_for(lambda: m.get_status(job_id)["status"] == "completed"), m.get_status(job_id)


def test_start_check_and_result_name_the_thread_to_continue(server):
    m, mcp = server
    started = call(mcp, "start_task", prompt="first")
    expected = hint(started["thread_id"], 1)
    assert started["follow_up"] == expected
    finished(m, started["job_id"])
    assert call(mcp, "check_task", job_id=started["job_id"])["follow_up"] == expected
    assert call(mcp, "get_task_result", job_id=started["job_id"])["follow_up"] == expected


def test_a_follow_up_turn_names_its_own_turn(server):
    m, mcp = server
    first = call(mcp, "start_task", prompt="first")
    finished(m, first["job_id"])
    second = call(mcp, "start_task", prompt="second", thread_id=first["thread_id"])
    assert (second["thread_id"], second["turn"]) == (first["thread_id"], 2)
    assert second["follow_up"] == hint(first["thread_id"], 2)
    finished(m, second["job_id"])


def test_the_older_tool_names_carry_it_too(server):
    m, mcp = server
    started = call(mcp, "start_research_job", prompt="x")
    expected = hint(started["thread_id"], 1)
    assert started["follow_up"] == expected
    finished(m, started["job_id"])
    assert call(mcp, "check_research_job", job_id=started["job_id"])["follow_up"] == expected
    assert call(mcp, "get_research_result", job_id=started["job_id"])["follow_up"] == expected


def test_the_start_hint_leaves_the_thread_to_follow_up(server):
    m, mcp = server
    started = call(mcp, "start_task", prompt="x")
    assert "thread_id" not in started["next"]
    finished(m, started["job_id"])


def test_an_error_carries_no_follow_up(server):
    _, mcp = server
    refused = call(mcp, "start_task", prompt="x", thread_id="f" * 32)
    assert refused["error_code"] == "thread_not_found"
    assert "follow_up" not in refused


def test_a_job_from_before_threads_gets_no_hint():
    assert follow_up({"job_id": "a" * 32, "thread_id": None, "turn": None}) is None
    assert follow_up({"thread_id": "../x", "turn": 1}) is None
    assert follow_up({"thread_id": "b" * 32}) == (
        f'This work is thread {"b" * 32}. For a follow-up in this same conversation, pass thread_id="{"b" * 32}".'
    )


def test_the_description_presents_a_thread_as_the_conversation():
    text = DESCRIPTIONS["start_task"]
    assert "grouping only" not in text
    assert '"follow_up"' in text
    assert "For every follow-up in the same" in text
