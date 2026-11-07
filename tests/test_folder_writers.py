"""One writing job per folder (docs/architecture/folder-routing-plan.md, PR 3).

Two jobs that can write (read_write or full_repository) never run in the same folder at once, a folder
nested in another counting as the same. read_only jobs run alongside them. The queue starts the first job
whose folder is free, so a busy folder never holds up jobs in other folders, and check_task says why a job
is still waiting.
"""

import pytest
from conftest import wait_for

from taskweave_mcp.config import NamedFolder
from taskweave_mcp.jobs import JobManager


@pytest.fixture
def manager(make_config, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")  # jobs keep running until cancelled
    dirs = {}
    for name in ("alpha", "beta", "alpha/inner"):
        dirs[name] = tmp_path / "repos" / name
        dirs[name].mkdir(parents=True)
    made = []

    def build(**overrides):
        values = dict(
            max_permission_mode="full_repository", max_concurrent=3, job_timeout_seconds=120,
            folders=(NamedFolder("alpha", dirs["alpha"].resolve(), "full_repository"),
                     NamedFolder("beta", dirs["beta"].resolve(), "full_repository"),
                     NamedFolder("inner", dirs["alpha/inner"].resolve(), "full_repository")),
        )
        values.update(overrides)
        m = JobManager(make_config(**values), poll_interval=0.05)
        made.append(m)
        return m

    yield build
    for m in made:
        for job in m.list_jobs():
            if job["status"] in ("queued", "running"):
                m.cancel(job["job_id"])
        m.close()


def start(m, folder, mode="read_write"):
    return m.submit("Work", folder=folder, permission_mode=mode)["job_id"]


def status(m, job_id):
    return m.get_status(job_id)


def running(m, job_id):
    return wait_for(lambda: status(m, job_id)["status"] == "running", 20)


def test_a_second_writer_in_the_same_folder_waits_and_says_why(manager):
    m = manager()
    first = start(m, "alpha")
    assert running(m, first)
    second = start(m, "alpha", "full_repository")
    waiting = status(m, second)
    assert waiting["status"] == "queued"
    assert first in waiting["queued_reason"] and "folder 'alpha'" in waiting["queued_reason"]
    assert "only one job that writes may use a folder" in waiting["queued_reason"]


def test_writers_in_different_folders_run_side_by_side(manager):
    m = manager()
    assert running(m, start(m, "alpha"))
    assert running(m, start(m, "beta"))


def test_a_read_only_job_runs_alongside_a_writer(manager):
    m = manager()
    assert running(m, start(m, "alpha"))
    assert running(m, start(m, "alpha", "read_only"))


def test_a_read_only_job_never_holds_the_folder(manager):
    m = manager()
    assert running(m, start(m, "alpha", "read_only"))
    assert running(m, start(m, "alpha"))


def test_a_busy_folder_does_not_hold_up_the_queue(manager):
    m = manager(max_concurrent=2)
    first = start(m, "alpha")
    assert running(m, first)
    blocked = start(m, "alpha")
    later = start(m, "beta")  # behind the blocked job in the queue
    assert running(m, later)
    assert status(m, blocked)["status"] == "queued"


def test_the_waiting_writer_starts_when_the_folder_is_free(manager):
    m = manager()
    first = start(m, "alpha")
    assert running(m, first)
    second = start(m, "alpha")
    assert status(m, second)["status"] == "queued"
    m.cancel(first)
    assert running(m, second)
    assert "queued_reason" not in status(m, second)


def test_a_folder_nested_in_another_counts_as_the_same(manager):
    m = manager()
    outer = start(m, "alpha")
    assert running(m, outer)
    inner = start(m, "inner")
    reason = status(m, inner)["queued_reason"]
    assert outer in reason and "folder 'alpha', which overlaps folder 'inner'" in reason


def test_a_full_queue_slot_is_explained_too(manager):
    m = manager(max_concurrent=1)
    assert running(m, start(m, "alpha", "read_only"))
    waiting = start(m, "beta", "read_only")
    assert status(m, waiting)["queued_reason"].startswith("One job runs at a time here")


def test_health_suggests_more_jobs_at_a_time_for_several_folders(manager):
    from taskweave_mcp import health

    m = manager(max_concurrent=1)
    check = health._folders_check([], m.config)
    assert check["status"] == "ok" and "Jobs at a time is 1" in check["hint"]
    assert health._folders_check([], manager(max_concurrent=2).config)["hint"] is None
