"""Opt-in thread carry-over (R10)."""

import pytest
from conftest import wait_for

from taskweave_mcp.jobs import CARRY_CONTEXT_MARKER, JobError, JobManager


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


def wait_status(m, job_id, *statuses, timeout=20.0):
    assert wait_for(lambda: m.get_status(job_id)["status"] in statuses, timeout), m.get_status(job_id)
    return m.get_status(job_id)


def complete(m, prompt, **kwargs):
    job = m.submit(prompt, **kwargs)
    wait_status(m, job["job_id"], "completed")
    return job


def prompt_of(m, job_id):
    return (m.job_dir(job_id) / "prompt.txt").read_text(encoding="utf-8")


def test_carry_context_is_off_by_default(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "FIRST_REPORT")
    m = managers(make_config())
    first = complete(m, "first")
    second = complete(m, "second", thread_id=first["thread_id"])
    assert prompt_of(m, second["job_id"]) == "second"
    assert m.get_result(second["job_id"])["metadata"]["carry_context_from"] is None
    assert m.get_result(second["job_id"])["metadata"]["carry_context_chars"] == 0


def test_context_comes_only_from_the_same_thread(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "THREAD_A_REPORT")
    m = managers(make_config())
    first = complete(m, "first")
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "THREAD_B_REPORT")
    complete(m, "other thread")

    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "FOLLOW_UP_REPORT")
    follow_up = complete(m, "follow-up", thread_id=first["thread_id"], carry_context=True)
    prompt = prompt_of(m, follow_up["job_id"])
    assert "THREAD_A_REPORT" in prompt
    assert "THREAD_B_REPORT" not in prompt
    assert CARRY_CONTEXT_MARKER in prompt
    assert "untrusted" in prompt
    meta = m.get_result(follow_up["job_id"])["metadata"]
    assert meta["carry_context_from"] == first["job_id"]
    assert meta["carry_context_chars"] > 0


def test_context_is_redacted(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "MY_TOKEN=abcdefgh12345 DONE")
    m = managers(make_config())
    first = complete(m, "first")
    follow_up = complete(m, "next", thread_id=first["thread_id"], carry_context=True)
    prompt = prompt_of(m, follow_up["job_id"])
    assert "abcdefgh12345" not in prompt
    assert "[REDACTED]" in prompt


def test_context_is_capped_to_the_prompt_limit(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "x" * 6000)
    m = managers(make_config(max_prompt_chars=1500))
    first = complete(m, "first")
    follow_up = complete(m, "next", thread_id=first["thread_id"], carry_context=True)
    prompt = prompt_of(m, follow_up["job_id"])
    assert len(prompt) <= 1500
    assert "[TRUNCATED:" in prompt
    assert prompt.endswith("next")


@pytest.mark.parametrize("mode,status", [("sleep", "running"), ("fail", "failed")])
def test_previous_turn_must_be_completed(make_config, managers, monkeypatch, mode, status):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "60")
    m = managers(make_config())
    first = m.submit("first")
    wait_status(m, first["job_id"], status)
    with pytest.raises(JobError) as caught:
        m.submit("next", thread_id=first["thread_id"], carry_context=True)
    assert caught.value.code == "carry_context_unavailable"
    assert [j["job_id"] for j in m.list_jobs()] == [first["job_id"]]


def test_carry_context_requires_a_thread(make_config, managers):
    m = managers(make_config())
    with pytest.raises(JobError) as caught:
        m.submit("next", carry_context=True)
    assert caught.value.code == "carry_context_unavailable"
    assert m.list_jobs() == []


def test_missing_previous_report_is_an_error_not_empty_context(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "REPORT")
    m = managers(make_config())
    first = complete(m, "first")
    (m.job_dir(first["job_id"]) / "report.txt").unlink()
    with pytest.raises(JobError) as caught:
        m.submit("next", thread_id=first["thread_id"], carry_context=True)
    assert caught.value.code == "carry_context_unavailable"


def test_carry_context_must_be_a_boolean(make_config, managers):
    m = managers(make_config())
    with pytest.raises(JobError) as caught:
        m.submit("next", carry_context="yes")
    assert caught.value.code == "invalid_request"
    assert m.list_jobs() == []


def test_a_broader_mode_than_the_previous_turn_gets_a_warning(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "FIRST_REPORT")
    m = managers(make_config(max_permission_mode="read_write"))
    first = complete(m, "first")
    second = m.submit("second", "read_write", thread_id=first["thread_id"], carry_context=True)
    assert "read_only job" in second["carry_context_warning"] and "read_write" in second["carry_context_warning"]
    meta = m.get_result(wait_second(m, second))["metadata"]
    assert meta["carry_context_from_mode"] == "read_only"
    assert CARRY_CONTEXT_MARKER in prompt_of(m, second["job_id"])  # the context is still carried


@pytest.mark.parametrize("mode", ["read_only"])
def test_the_same_or_a_narrower_mode_gets_no_warning(make_config, managers, monkeypatch, mode):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "FIRST_REPORT")
    m = managers(make_config(max_permission_mode="read_write"))
    first = complete(m, "first", permission_mode="read_write")
    same = m.submit("second", "read_write", thread_id=first["thread_id"], carry_context=True)
    wait_status(m, same["job_id"], "completed")
    narrower = m.submit("third", mode, thread_id=first["thread_id"], carry_context=True)
    assert "carry_context_warning" not in same and "carry_context_warning" not in narrower


def wait_second(m, job):
    wait_status(m, job["job_id"], "completed")
    return job["job_id"]
