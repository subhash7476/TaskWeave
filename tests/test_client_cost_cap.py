"""A client's own cost cap (start_task's max_cost_usd): it may only lower the operator's cap."""

import asyncio
import json
import math

import pytest
from conftest import wait_for
from test_provider_contract import echo, two_providers  # noqa: F401  (fixture)

from taskweave_mcp import onboarding
from taskweave_mcp.jobs import JobError, JobManager
from taskweave_mcp.server import START_DESCRIPTION, create_server


@pytest.fixture
def managers():
    created = []

    def make(cfg):
        m = JobManager(cfg, poll_interval=0.05)
        created.append(m)
        return m

    yield make
    for m in created:
        m.close()


@pytest.fixture
def args_file(tmp_path, monkeypatch):
    path = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(path))
    return path


def argv_of(m, job_id, args_file):
    assert wait_for(lambda: m.get_status(job_id)["status"] == "completed")
    return json.loads(args_file.read_text(encoding="utf-8"))["argv"]


def budget_flag(argv):
    return argv[argv.index("--max-budget-usd") + 1] if "--max-budget-usd" in argv else None


# ------------------------------------------------------------------ job_policy

@pytest.mark.parametrize("value", [0, -1, 0.0, math.nan, math.inf, True, "3", [3]])
def test_invalid_client_cap_is_refused_not_ignored(value):
    with pytest.raises(JobError) as exc:
        JobManager._client_cost_cap(value)
    assert exc.value.code == "invalid_cost_cap"


def test_valid_client_cap_is_a_float():
    assert JobManager._client_cost_cap(None) is None
    assert JobManager._client_cost_cap(3) == 3.0 and isinstance(JobManager._client_cost_cap(3), float)


# ------------------------------------------------------------------ jobs

def test_lower_client_cap_is_applied_and_passed_to_the_cli(make_config, managers, args_file):
    m = managers(make_config(max_cost_usd=5.0))
    job = m.submit("x", client_max_cost_usd=3)
    assert job["max_cost_usd"] == 3.0 and job["max_cost_source"] == "client"
    assert budget_flag(argv_of(m, job["job_id"], args_file)) == "3"
    status = m.get_status(job["job_id"])
    assert (status["max_cost_usd"], status["max_cost_source"]) == (3.0, "client")
    result = m.get_result(job["job_id"])
    assert (result["max_cost_usd"], result["max_cost_source"]) == (3.0, "client")
    assert result["metadata"]["max_cost_source"] == "client"


def test_client_cap_equal_to_the_operator_cap_is_accepted(make_config, managers):
    m = managers(make_config(max_cost_usd=5.0))
    assert m.submit("x", client_max_cost_usd=5.0)["max_cost_usd"] == 5.0


def test_higher_client_cap_is_refused_before_a_job_exists(make_config, managers):
    m = managers(make_config(max_cost_usd=2.0))
    with pytest.raises(JobError, match=r"above this server's cap of \$2") as exc:
        m.submit("x", client_max_cost_usd=3)
    assert exc.value.code == "cost_cap_above_limit"
    assert m.list_jobs() == []


def test_invalid_client_cap_is_refused_by_submit(make_config, managers):
    m = managers(make_config(max_cost_usd=2.0))
    with pytest.raises(JobError) as exc:
        m.submit("x", client_max_cost_usd=0)
    assert exc.value.code == "invalid_cost_cap"
    assert m.list_jobs() == []


def test_client_cap_applies_when_the_operator_set_none(make_config, managers, args_file):
    m = managers(make_config())
    job = m.submit("x", client_max_cost_usd=0.75)
    assert (job["max_cost_usd"], job["max_cost_source"]) == (0.75, "client")
    assert budget_flag(argv_of(m, job["job_id"], args_file)) == "0.75"


def test_operator_cap_is_reported_as_the_operators(make_config, managers, args_file):
    m = managers(make_config(max_cost_usd=1.5))
    job = m.submit("x")
    assert (job["max_cost_usd"], job["max_cost_source"]) == (1.5, "operator")
    assert budget_flag(argv_of(m, job["job_id"], args_file)) == "1.5"
    uncapped = managers(make_config()).submit("y")
    assert (uncapped["max_cost_usd"], uncapped["max_cost_source"]) == (None, None)


def test_client_cap_on_a_provider_that_cannot_enforce_one_is_refused(make_config, managers, echo):  # noqa: F811
    # Even with uncapped jobs allowed: running uncapped is not what the client asked for.
    for settings in ({}, {"max_cost_usd": 1.0, "allow_uncapped": True}):
        m = managers(two_providers(make_config, **settings))
        with pytest.raises(JobError, match="cannot enforce a cost cap") as exc:
            m.submit("x", provider="echo", client_max_cost_usd=0.5)
        assert exc.value.code == "cost_cap_not_enforceable"
        assert m.list_jobs() == []


def test_onboarding_cap_still_replaces_the_profile_cap(make_config, managers, args_file):
    m = managers(make_config(max_cost_usd=0.1))
    job = m.submit(onboarding.PROMPT, "read_only", tool_free=True, max_cost_usd=0.5)
    assert (job["max_cost_usd"], job["max_cost_source"]) == (0.5, "test")
    assert budget_flag(argv_of(m, job["job_id"], args_file)) == "0.5"


def test_older_job_without_a_source_reads_as_the_operators():
    assert JobManager._cost_cap_fields({"max_cost_usd": 2.0}) == {"max_cost_usd": 2.0, "max_cost_source": "operator"}
    assert JobManager._cost_cap_fields({}) == {"max_cost_usd": None, "max_cost_source": None}


# ------------------------------------------------------------------ server

def call(mcp, name, **args):
    out = asyncio.run(mcp.call_tool(name, args))
    blocks = out[0] if isinstance(out, tuple) else out
    return json.loads(blocks[0].text)


def test_start_task_takes_max_cost_usd(make_config, managers, args_file):
    m = managers(make_config(max_cost_usd=5.0))
    mcp = create_server(m)
    started = call(mcp, "start_task", prompt="x", max_cost_usd=3)
    assert (started["max_cost_usd"], started["max_cost_source"]) == (3.0, "client")
    assert budget_flag(argv_of(m, started["job_id"], args_file)) == "3"
    checked = call(mcp, "check_task", job_id=started["job_id"])
    assert (checked["max_cost_usd"], checked["max_cost_source"]) == (3.0, "client")
    result = call(mcp, "get_task_result", job_id=started["job_id"])
    assert (result["max_cost_usd"], result["max_cost_source"]) == (3.0, "client")
    refused = call(mcp, "start_task", prompt="x", max_cost_usd=9)
    assert refused["error_code"] == "cost_cap_above_limit"
    assert call(mcp, "start_task", prompt="x", max_cost_usd=-1)["error_code"] == "invalid_cost_cap"


def test_start_task_schema_and_description_name_the_argument(make_config, managers):
    mcp = create_server(managers(make_config()))
    tool = next(t for t in asyncio.run(mcp.list_tools()) if t.name == "start_task")
    assert "max_cost_usd" in tool.inputSchema["properties"]
    assert "max_cost_usd" not in tool.inputSchema.get("required", [])
    assert "may only lower the operator's cap" in " ".join(START_DESCRIPTION.split())
