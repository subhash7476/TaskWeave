"""Concurrency regressions for the partitioned job-manager lock (R2)."""

import threading
import time

import pytest
from conftest import wait_for

from taskweave_mcp import runner
from taskweave_mcp.jobs import JobManager


@pytest.fixture
def managers():
    created = []

    def make(cfg, **kwargs):
        m = JobManager(cfg, poll_interval=0.05, **kwargs)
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


def test_status_stays_fast_while_a_running_job_is_terminated(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "120")
    real_terminate = runner.terminate_tree_verified

    def slow_terminate(pid, grace=3.0):
        time.sleep(0.8)
        return real_terminate(pid, grace)

    monkeypatch.setattr(runner, "terminate_tree_verified", slow_terminate)
    m = managers(make_config(), start_watchdog=False)
    job_id = m.submit("x")["job_id"]
    wait_status(m, job_id, "running")

    cancelling = threading.Thread(target=m.cancel, args=(job_id,))
    cancelling.start()
    try:
        assert wait_for(lambda: job_id in m._terminating, 5)
        started = time.monotonic()
        status = m.get_status(job_id)
        listed = m.list_jobs()
        elapsed = time.monotonic() - started
        assert status["status"] in ("running", "cancelled")
        assert listed and listed[0]["job_id"] == job_id
        assert elapsed < 0.5, elapsed
    finally:
        cancelling.join(30)
    assert not cancelling.is_alive()
    assert m.get_status(job_id)["status"] == "cancelled"


def test_two_cancels_terminate_the_process_tree_once(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "120")
    real_terminate = runner.terminate_tree_verified
    calls = []

    def counted_terminate(pid, grace=3.0):
        calls.append(pid)
        time.sleep(0.3)
        return real_terminate(pid, grace)

    monkeypatch.setattr(runner, "terminate_tree_verified", counted_terminate)
    m = managers(make_config(), start_watchdog=False)
    job_id = m.submit("x")["job_id"]
    wait_status(m, job_id, "running")

    results = []
    threads = [threading.Thread(target=lambda: results.append(m.cancel(job_id))) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert len(calls) == 1
    assert m.get_status(job_id)["status"] == "cancelled"


def test_queue_promotion_after_a_slow_artifact_finalization(make_config, managers, monkeypatch):
    m = managers(make_config(max_concurrent=1))
    real_finalize = m.artifacts.finalize

    def slow_finalize(*args, **kwargs):
        time.sleep(0.4)
        return real_finalize(*args, **kwargs)

    monkeypatch.setattr(m.artifacts, "finalize", slow_finalize)
    first = m.submit("first")["job_id"]
    second = m.submit("second")["job_id"]
    wait_status(m, first, "completed")
    wait_status(m, second, "completed")
    assert m.get_status(second)["status"] == "completed"


def test_status_stays_fast_during_a_slow_report_write(make_config, managers, monkeypatch):
    m = managers(make_config())
    from taskweave_mcp import job_process  # the finish (and its report write) lives here since review item 2.4

    real_write = job_process._write_text_atomic
    writing = threading.Event()

    def slow_write(path, text):
        if path.name.startswith("report.txt"):
            writing.set()
            time.sleep(0.8)
        return real_write(path, text)

    monkeypatch.setattr(job_process, "_write_text_atomic", slow_write)
    job_id = m.submit("x")["job_id"]
    assert writing.wait(20), "report write never started"
    started = time.monotonic()
    assert m.get_status(job_id)["status"] in ("running", "completed")
    assert m.list_jobs()[0]["job_id"] == job_id
    assert time.monotonic() - started < 0.5
    wait_status(m, job_id, "completed")


def test_cancel_during_the_finish_never_signals_the_exited_process(make_config, managers, monkeypatch):
    """The process is gone and its PID may be reused while the result is being saved."""
    m = managers(make_config())
    real_finalize = m.artifacts.finalize
    finalizing = threading.Event()
    calls = []

    def slow_finalize(*args, **kwargs):
        finalizing.set()
        time.sleep(0.8)
        return real_finalize(*args, **kwargs)

    monkeypatch.setattr(m.artifacts, "finalize", slow_finalize)
    monkeypatch.setattr(runner, "terminate_tree_verified", lambda pid, grace=3.0: calls.append(pid) or True)
    job_id = m.submit("x")["job_id"]
    assert finalizing.wait(20), "the finish never started"
    assert job_id in m._finishing

    m.cancel(job_id)

    assert calls == []
    assert wait_status(m, job_id, "completed")["status"] == "completed"
    assert m._requested_terminal == {}


def test_a_stale_or_reused_pid_is_never_terminated(make_config, managers, monkeypatch):
    """A re-attached job whose recorded PID now belongs to another process is left alone."""
    import subprocess
    import sys

    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "120")
    m = managers(make_config(), start_watchdog=False)
    job_id = m.submit("x")["job_id"]
    wait_status(m, job_id, "running")
    real = m._procs.pop(job_id)  # now it looks re-attached after a restart
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        m._jobs[job_id]["pid"] = bystander.pid
        m._jobs[job_id]["pid_create_time"] = 1.0  # not this process's creation time

        assert m._terminate(job_id, "cancelled", "cancelled_by_user") is True

        assert bystander.poll() is None, "an unrelated process was terminated"
    finally:
        bystander.kill()
        bystander.wait(10)
        runner.terminate_tree_verified(real.pid)


def test_timeout_and_cancel_at_once_stop_the_tree_once(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "120")
    real_terminate = runner.terminate_tree_verified
    calls = []

    def slow_terminate(pid, grace=3.0):
        calls.append(pid)
        time.sleep(0.6)
        return real_terminate(pid, grace)

    monkeypatch.setattr(runner, "terminate_tree_verified", slow_terminate)
    m = managers(make_config(job_timeout_seconds=1))
    job_id = m.submit("x")["job_id"]
    assert wait_for(lambda: job_id in m._terminating, 30), "the watchdog never timed the job out"

    m.cancel(job_id)  # arrives while the watchdog's termination is in flight

    final = wait_status(m, job_id, "timed_out", "cancelled")
    assert len(calls) == 1
    assert final["status"] in ("timed_out", "cancelled")
    assert not m._terminating and not m._finishing
