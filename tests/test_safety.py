import time

import pytest

from claude_research_bridge.jobs import JobManager
from conftest import wait_for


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
        for job in m.list_jobs():
            if job["status"] in ("queued", "running"):
                try:
                    m.cancel(job["job_id"])
                except Exception:
                    pass


def wait_status(m, job_id, *statuses, timeout=30.0):
    assert wait_for(lambda: m.get_status(job_id)["status"] in statuses, timeout), m.get_status(job_id)
    return m.get_status(job_id)


def test_stdout_cap_fails_job_and_marks_truncation(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "large")
    monkeypatch.setenv("FAKE_CLAUDE_LARGE_BYTES", "5000")
    m = managers(make_config(max_stdout_bytes=1000))
    job_id = m.submit("x")["job_id"]
    status = wait_status(m, job_id, "failed", "completed", "timed_out")
    assert status["status"] == "failed"
    assert status["reason"] == "output_limit_exceeded"
    assert status["stdout_truncated"] is True
    stdout = (m.job_dir(job_id) / "stdout.txt").read_bytes()
    assert len(stdout) <= 1000 + 200
    assert b"[TRUNCATED:" in stdout
    result = m.get_result(job_id)
    assert result["status"] == "failed"
    assert "[TRUNCATED:" in result["report"]


def test_capped_failed_job_is_not_reported_successful(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "fail")
    monkeypatch.setenv("FAKE_CLAUDE_EXIT", "7")
    m = managers(make_config(max_stderr_bytes=10))
    job_id = m.submit("x")["job_id"]
    status = wait_status(m, job_id, "failed")
    assert status["status"] == "failed"
    assert status["reason"] == "output_limit_exceeded"
    result = m.get_result(job_id)
    assert result["status"] == "failed"


def test_report_returned_through_mcp_is_redacted(make_config, managers):
    m = managers(make_config())
    job_id = m.submit("x")["job_id"]
    wait_status(m, job_id, "completed")
    (m.job_dir(job_id) / "report.txt").write_text(
        "MY_TOKEN=abcdefgh12345\nBRIDGE_JOB_OK\n", encoding="utf-8"
    )
    result = m.get_result(job_id)
    assert "abcdefgh12345" not in result["report"]
    assert "[REDACTED]" in result["report"]
    assert "BRIDGE_JOB_OK" in result["report"]


def test_report_truncation_still_works(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "large")
    monkeypatch.setenv("FAKE_CLAUDE_LARGE_BYTES", "5000")
    m = managers(make_config(max_result_chars=1000))
    job_id = m.submit("x")["job_id"]
    wait_status(m, job_id, "completed")
    result = m.get_result(job_id)
    assert result["truncated"] is True
    assert "showing 1000 of 5000 characters" in result["report"]
    assert "report.txt" in result["report"]


def test_status_includes_provider_and_truncation_fields(make_config, managers):
    m = managers(make_config())
    job_id = m.submit("x")["job_id"]
    wait_status(m, job_id, "completed")
    status = m.get_status(job_id)
    assert status["provider"] == "claude"
    assert status["stdout_truncated"] is False
    assert status["stderr_truncated"] is False
