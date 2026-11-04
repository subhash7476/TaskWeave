"""Task-neutral tool names next to the original research names (review item 5.2)."""

from __future__ import annotations

import json

import pytest
from conftest import wait_for

from taskweave_mcp import settings, tool_names
from taskweave_mcp.config import ConfigError, load_config
from taskweave_mcp.jobs import JobManager
from taskweave_mcp.server import create_server


async def listed(mcp) -> dict:
    return {t.name: t for t in await mcp.list_tools()}


async def call(mcp, name, **args) -> dict:
    out = await mcp.call_tool(name, args)
    blocks = out[0] if isinstance(out, tuple) else out
    return json.loads(blocks[0].text)


@pytest.fixture
def server(make_config):
    made = []

    def build(choice: str):
        manager = JobManager(make_config(tool_names=choice), poll_interval=0.05)
        made.append(manager)
        return create_server(manager), manager

    yield build
    for manager in made:
        manager.close()


def test_the_three_name_sets():
    assert tool_names.names_for("task") == tool_names.TASK_NAMES
    assert tool_names.names_for("research") == tool_names.RESEARCH_NAMES
    both = tool_names.names_for("both")
    assert both == tool_names.TOOL_NAMES and len(both) == len(set(both)) == 15
    assert set(both) == set(tool_names.TASK_NAMES) | set(tool_names.RESEARCH_NAMES)
    assert tool_names.OLDER_NAME["start_task"] == "start_research_job" and "list_providers" not in tool_names.OLDER_NAME
    assert tool_names.preferred("get_task_artifact", "research") == "get_job_artifact"
    assert tool_names.preferred("get_task_artifact", "both") == "get_task_artifact"
    with pytest.raises(ValueError):
        tool_names.names_for("all")


def test_the_setting_defaults_to_both_and_rejects_other_values(workspace, fake_bin, tmp_path):
    env = {"TASKWEAVE_WORKSPACE": str(workspace), "TASKWEAVE_CLAUDE_BIN": fake_bin,
           "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs")}
    assert load_config(env).tool_names == "both"
    assert load_config({**env, "TASKWEAVE_TOOL_NAMES": " Task "}).tool_names == "task"
    with pytest.raises(ConfigError, match="TASKWEAVE_TOOL_NAMES must be one of both, task, research"):
        load_config({**env, "TASKWEAVE_TOOL_NAMES": "jobs"})
    assert load_config({**env, "CLAUDE_BRIDGE_TOOL_NAMES": "task"}).tool_names == "both"  # no old alias


def test_the_control_center_offers_the_setting():
    field = next(f for f in settings.FIELDS if f.key == "tool_names")
    assert field.env == "TASKWEAVE_TOOL_NAMES" and field.options == tool_names.CHOICES and field.restart


async def test_both_lists_the_task_names_with_full_descriptions_and_the_older_names_short(server):
    mcp, _ = server("both")
    tools = await listed(mcp)
    assert list(tools) == list(tool_names.TOOL_NAMES)
    start, older = tools["start_task"], tools["start_research_job"]
    assert "check_task(job_id)" in start.description and "get_task_result(job_id)" in start.description
    assert "get_task_artifact(job_id, artifact_id)" in start.description
    assert "research_job" not in start.description and "get_research_result" not in start.description
    assert older.description.startswith("Older name of start_task") and len(older.description) < 200
    for task, research in tool_names.OLDER_NAME.items():
        assert tools[task].inputSchema == tools[research].inputSchema, task
        assert task in tools[research].description


async def test_task_only_and_research_only(server):
    task, _ = server("task")
    assert list(await listed(task)) == list(tool_names.TASK_NAMES)
    research, _ = server("research")
    tools = await listed(research)
    assert list(tools) == list(tool_names.RESEARCH_NAMES)
    start = tools["start_research_job"].description
    assert "check_research_job(job_id)" in start and "get_research_result(job_id)" in start
    assert "get_job_artifact(job_id, artifact_id)" in start and "_task" not in start


@pytest.mark.parametrize(("choice", "start", "check", "get"), [
    ("task", "start_task", "check_task", "get_task_result"),
    ("research", "start_research_job", "check_research_job", "get_research_result"),
])
async def test_replies_point_to_the_names_the_server_offers(server, choice, start, check, get):
    mcp, manager = server(choice)
    started = await call(mcp, start, prompt="Reply with exactly BRIDGE_JOB_OK.")
    assert f"Poll {check}(job_id), then call {get}(job_id)." in started["next"]
    job_id = started["job_id"]
    assert wait_for(lambda: manager.get_status(job_id)["status"] == "completed", 30)
    assert (await call(mcp, check, job_id=job_id))["status"] == "completed"
    assert (await call(mcp, get, job_id=job_id))["report"] == "BRIDGE_JOB_OK"


async def test_both_names_run_the_same_job(server):
    mcp, manager = server("both")
    job_id = (await call(mcp, "start_research_job", prompt="Reply with exactly BRIDGE_JOB_OK."))["job_id"]
    assert wait_for(lambda: manager.get_status(job_id)["status"] == "completed", 30)
    new, old = await call(mcp, "get_task_result", job_id=job_id), await call(mcp, "get_research_result", job_id=job_id)
    assert new["report"] == old["report"] == "BRIDGE_JOB_OK"
    listed_jobs = await call(mcp, "list_tasks")
    assert [j["job_id"] for j in listed_jobs["jobs"]] == [job_id]
    artifacts = await call(mcp, "list_task_artifacts", job_id=job_id)
    assert artifacts == await call(mcp, "list_job_artifacts", job_id=job_id)


def test_the_installed_wheel_smoke_test_expects_the_default_names():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "smoke_installed.py"
    spec = importlib.util.spec_from_file_location("_smoke_installed", path)
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    assert smoke.TOOLS == set(tool_names.TOOL_NAMES)
