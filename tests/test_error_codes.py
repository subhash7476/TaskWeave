"""Stable error_code values on every MCP error response (R1)."""

import ast
import json
from pathlib import Path

import pytest
from conftest import wait_for

from taskweave_mcp import jobs
from taskweave_mcp.jobs import ERROR_CODES, JobError, JobManager
from taskweave_mcp.server import _respond


def raise_job_error(code: str):
    raise JobError("example message", code)


@pytest.fixture
def manager(make_config):
    m = JobManager(make_config(), poll_interval=0.05, start_watchdog=False)
    try:
        yield m
    finally:
        m.close()


def test_job_error_defaults_to_invalid_request():
    assert JobError("x").code == "invalid_request"
    assert str(JobError("x", "job_not_found")) == "x"


def test_respond_keeps_the_message_and_adds_the_code():
    body = json.loads(_respond(lambda: raise_job_error("job_not_found")))
    assert body == {"error": "example message", "error_code": "job_not_found"}


@pytest.mark.parametrize("code", sorted(ERROR_CODES))
def test_every_documented_code_survives_respond(code):
    body = json.loads(_respond(lambda: raise_job_error(code)))
    assert body["error_code"] == code
    assert body["error"] == "example message"


def test_os_error_gets_filesystem_code_without_disclosing_paths():
    def fail():
        raise OSError(13, "Permission denied", r"C:\very-secret-host\jobs\abc")

    body = json.loads(_respond(fail))
    assert body["error_code"] == "filesystem_error"
    assert "very-secret-host" not in json.dumps(body)


def test_every_job_error_raise_site_sets_a_code():
    """A new raise site cannot silently fall back to invalid_request."""
    # jobs.py and the job_*.py parts it was split into (review item 2.4).
    files = [Path(jobs.__file__), *sorted(Path(jobs.__file__).parent.glob("job_*.py"))]
    assert len(files) >= 5, files
    nodes = [node for f in files for node in ast.walk(ast.parse(f.read_text(encoding="utf-8")))]
    missing = []
    for node in nodes:
        if not isinstance(node, ast.Raise) or not isinstance(node.exc, ast.Call):
            continue
        func = node.exc.func
        if isinstance(func, ast.Name) and func.id == "JobError":
            if not any(keyword.arg == "code" for keyword in node.exc.keywords):
                missing.append(node.lineno)
    assert missing == [], f"JobError raise sites without code=: {missing}"


# Codes only the first-run wizard can meet (it calls submit itself); no MCP tool reaches them.
WIZARD_ONLY_CODES = {"tool_free_unavailable"}


def test_every_literal_code_at_a_raise_site_is_documented():
    """A code missing from ERROR_CODES is a code clients cannot rely on (unknown_folder once was)."""
    files = [Path(jobs.__file__), *sorted(Path(jobs.__file__).parent.glob("job_*.py"))]
    found = set()
    for f in files:
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "JobError":
                for keyword in node.keywords:
                    if keyword.arg == "code" and isinstance(keyword.value, ast.Constant):
                        found.add(keyword.value.value)
    assert {"unknown_folder", "thread_folder_mismatch"} <= found
    assert found - ERROR_CODES - WIZARD_ONLY_CODES == set()


def test_real_raise_sites_use_the_documented_codes(manager):
    cases = []
    for call in (
        lambda: manager.get_status("../x"),
        lambda: manager.get_status("a" * 32),
        lambda: manager.submit(""),
        lambda: manager.submit("x", effort="impossible"),
        lambda: manager.submit("x", thread_id="e" * 32),
    ):
        with pytest.raises(JobError) as caught:
            call()
        cases.append(caught.value.code)
    assert cases == [
        "invalid_job_id",
        "job_not_found",
        "invalid_prompt",
        "invalid_effort",
        "thread_not_found",
    ]


def test_timeout_outcome_has_a_neutral_error_code(make_config, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    m = JobManager(make_config(job_timeout_seconds=1), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        assert wait_for(lambda: m.get_status(job_id)["status"] == "timed_out", 30)
        status = m.get_status(job_id)
        assert status["reason"] == "timeout"
        assert status["error_code"] == "timeout"
    finally:
        m.close()
