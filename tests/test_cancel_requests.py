"""Cancel from the control center (R13a): request files, the server heartbeat and the control route."""

import json
import os
import time
from datetime import datetime, timedelta, timezone

import pytest
from conftest import job_entries, wait_for
from starlette.testclient import TestClient

from taskweave_mcp import cancel_requests, control, settings
from taskweave_mcp.jobs import JobManager

TOKEN = "t" * 43
JOB = "1" * 32
HEADERS = {"X-TaskWeave-Token": TOKEN, "Content-Type": "application/json", "Origin": "http://127.0.0.1:8765"}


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


@pytest.fixture
def sleeping(monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "120")


def control_client(jobs_dir, tmp_path):
    conf = tmp_path / "conf" / "taskweave.toml"
    settings.write_profiles(conf, {})
    return TestClient(control.create_control_app(conf, jobs_dir, token=TOKEN), base_url="http://127.0.0.1:8765")


# ---------------------------------------------------------------- helpers


def test_write_and_read_a_request(tmp_path):
    (tmp_path / JOB).mkdir()
    assert cancel_requests.write_request(tmp_path, JOB) is True
    assert cancel_requests.pending(tmp_path / JOB)
    assert "requested_at" in cancel_requests.read_request(tmp_path / JOB)
    cancel_requests.clear(tmp_path / JOB)
    assert not cancel_requests.pending(tmp_path / JOB)
    cancel_requests.clear(tmp_path / JOB)  # clearing twice is harmless


@pytest.mark.parametrize("job_id", ["../x", "short", "G" * 32, "", None, "1" * 31 + "/"])
def test_a_bad_job_id_never_writes(tmp_path, job_id):
    assert cancel_requests.write_request(tmp_path, job_id) is False
    assert list(tmp_path.rglob("cancel.request")) == []


def test_a_missing_or_linked_job_folder_is_refused(tmp_path):
    assert cancel_requests.write_request(tmp_path, JOB) is False  # no such folder
    outside = tmp_path / "outside"
    outside.mkdir()
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    try:
        os.symlink(outside, jobs / JOB, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("cannot create symlinks here")
    assert cancel_requests.write_request(jobs, JOB) is False
    assert list(outside.iterdir()) == []


def test_an_oversized_or_garbled_request_is_still_only_a_request(tmp_path):
    (tmp_path / JOB).mkdir()
    (tmp_path / JOB / cancel_requests.REQUEST_FILE).write_text("x" * 10_000, encoding="utf-8")
    assert cancel_requests.pending(tmp_path / JOB)
    assert cancel_requests.read_request(tmp_path / JOB) == {}


def test_heartbeat_is_fresh_then_stale_then_cleared(tmp_path):
    assert cancel_requests.server_running(tmp_path) is False
    cancel_requests.write_heartbeat(tmp_path, started_at="t", version="0")
    assert cancel_requests.server_running(tmp_path) is True
    assert cancel_requests.server_running(tmp_path, now=time.time() + 60) is False
    path = tmp_path / cancel_requests.HEARTBEAT_FILE
    old = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
    path.write_text(json.dumps({"pid": 1, "heartbeat_at": old}), encoding="utf-8")
    assert cancel_requests.server_running(tmp_path) is False
    path.write_text("not json", encoding="utf-8")
    assert cancel_requests.server_running(tmp_path) is False
    cancel_requests.write_heartbeat(tmp_path, started_at="t", version="0")
    cancel_requests.clear_heartbeat(tmp_path)
    assert not path.exists()


# ---------------------------------------------------------------- server side


def test_the_server_cancels_a_running_job_on_request(make_config, managers, sleeping):
    m = managers(make_config())
    job_id = m.submit("x")["job_id"]
    wait_status(m, job_id, "running")
    assert cancel_requests.write_request(m.jobs_dir, job_id)

    final = wait_status(m, job_id, "cancelled")
    meta = m.get_result(job_id)["metadata"]
    assert final["reason"] == "cancelled_by_user"
    assert meta["cancel_source"] == "control_center" and meta["cancel_requested_at"]
    assert not cancel_requests.pending(m.job_dir(job_id))


def test_the_server_cancels_a_queued_job_on_request(make_config, managers, sleeping):
    m = managers(make_config(max_concurrent=1))
    first = m.submit("first")["job_id"]
    second = m.submit("second")["job_id"]
    wait_status(m, first, "running")
    assert m.get_status(second)["status"] == "queued"
    cancel_requests.write_request(m.jobs_dir, second)
    wait_status(m, second, "cancelled")
    assert m.get_status(first)["status"] == "running"


def test_an_mcp_cancel_is_recorded_as_such(make_config, managers, sleeping):
    m = managers(make_config())
    job_id = m.submit("x")["job_id"]
    wait_status(m, job_id, "running")
    m.cancel(job_id)
    assert m.get_result(job_id)["metadata"]["cancel_source"] == "mcp"


def test_a_late_request_for_a_finished_job_changes_nothing(make_config, managers):
    """The route refuses finished jobs; this is the race where the job ends just before the write."""
    m = managers(make_config())
    job_id = m.submit("x")["job_id"]
    wait_status(m, job_id, "completed")
    cancel_requests.write_request(m.jobs_dir, job_id)
    m.tick()
    result = m.get_result(job_id)
    assert result["status"] == "completed"
    assert "cancel_source" not in result["metadata"]


def test_finishing_a_job_removes_its_request_file(make_config, managers, sleeping):
    m = managers(make_config())
    job_id = m.submit("x")["job_id"]
    wait_status(m, job_id, "running")
    cancel_requests.write_request(m.jobs_dir, job_id)
    wait_status(m, job_id, "cancelled")
    assert wait_for(lambda: not cancel_requests.pending(m.job_dir(job_id)), 5)


def test_a_request_in_an_unknown_folder_is_ignored(make_config, managers):
    m = managers(make_config())
    stray = m.jobs_dir / ("a" * 32)
    stray.mkdir()
    cancel_requests.write_request(m.jobs_dir, "a" * 32)
    m.tick()
    assert m.list_jobs() == []
    assert cancel_requests.pending(stray)  # not ours, so left alone


def test_a_request_left_while_the_server_was_down_is_honoured_after_a_restart(make_config, managers, sleeping):
    cfg = make_config()
    first = managers(cfg, start_watchdog=False)
    job_id = first.submit("x")["job_id"]
    assert wait_for(lambda: first.get_status(job_id)["status"] == "running", 20)
    first.close()  # the process keeps running; the next server re-attaches
    cancel_requests.write_request(first.jobs_dir, job_id)

    second = managers(cfg)
    wait_status(second, job_id, "cancelled")
    assert second.get_result(job_id)["metadata"]["cancel_source"] == "control_center"


def test_the_heartbeat_is_written_and_removed(make_config, managers):
    m = managers(make_config())
    assert wait_for(lambda: cancel_requests.server_running(m.jobs_dir), 5)
    m.close()
    assert not (m.jobs_dir / cancel_requests.HEARTBEAT_FILE).exists()


def test_job_entries_leaves_out_the_heartbeat_and_nothing_else(make_config, managers):
    """The helper other tests use to assert "nothing was created" (conftest.job_entries)."""
    m = managers(make_config())
    assert wait_for(lambda: (m.jobs_dir / cancel_requests.HEARTBEAT_FILE).exists(), 5)
    assert job_entries(m.jobs_dir) == []  # a manager with no job leaves only its heartbeat
    (m.jobs_dir / (cancel_requests.HEARTBEAT_FILE + ".tmp")).write_text("{}", encoding="utf-8")
    (m.jobs_dir / "stray.txt").write_text("x", encoding="utf-8")
    (m.jobs_dir / JOB).mkdir()
    assert job_entries(m.jobs_dir) == sorted([JOB, "stray.txt"])


def test_the_heartbeat_file_does_not_disturb_recovery(make_config, managers):
    cfg = make_config()
    first = managers(cfg)
    job_id = first.submit("x")["job_id"]
    wait_status(first, job_id, "completed")
    cancel_requests.write_heartbeat(cfg.jobs_dir, started_at="t", version="0")
    second = managers(cfg)
    assert [j["job_id"] for j in second.list_jobs()] == [job_id]


# ---------------------------------------------------------------- control center route


def post(client, job_id, **headers):
    return client.post(f"/api/jobs/{job_id}/cancel", content="{}", headers={**HEADERS, **headers})


@pytest.fixture
def jobs_with(tmp_path):
    jobs = tmp_path / "jobs"

    def make(status):
        (jobs / JOB).mkdir(parents=True, exist_ok=True)
        (jobs / JOB / "metadata.json").write_text(json.dumps({"job_id": JOB, "status": status}), encoding="utf-8")
        return jobs

    return make


@pytest.mark.parametrize("status", ["running", "queued"])
def test_the_route_records_a_request_for_an_active_job(tmp_path, jobs_with, status):
    jobs = jobs_with(status)
    client = control_client(jobs, tmp_path)
    reply = post(client, JOB)
    assert reply.status_code == 200
    assert reply.json() == {"requested": True, "server_running": False}
    assert cancel_requests.pending(jobs / JOB)
    assert post(client, JOB).status_code == 200  # repeating is harmless


def test_the_route_reports_a_running_server(tmp_path, jobs_with):
    jobs = jobs_with("running")
    cancel_requests.write_heartbeat(jobs, started_at="t", version="0")
    assert post(control_client(jobs, tmp_path), JOB).json()["server_running"] is True


def test_the_route_refuses_finished_unknown_and_malformed(tmp_path, jobs_with):
    jobs = jobs_with("completed")
    client = control_client(jobs, tmp_path)
    assert post(client, JOB).status_code == 409
    assert not cancel_requests.pending(jobs / JOB)
    assert post(client, "2" * 32).status_code == 404
    assert post(client, "not-an-id").status_code == 400


@pytest.mark.parametrize("headers, status", [
    ({"X-TaskWeave-Token": "wrong"}, 403),
    ({"X-TaskWeave-Token": ""}, 403),
    ({"Origin": "http://evil.example"}, 403),
    ({"Host": "evil.example"}, 403),
    ({"Content-Type": "text/plain"}, 415),
])
def test_the_route_needs_the_token_origin_host_and_json(tmp_path, jobs_with, headers, status):
    jobs = jobs_with("running")
    client = control_client(jobs, tmp_path)
    assert post(client, JOB, **headers).status_code == status
    assert not cancel_requests.pending(jobs / JOB)


def test_thread_details_show_a_pending_request_and_the_server_state(tmp_path, jobs_with):
    jobs = jobs_with("running")
    client = control_client(jobs, tmp_path)
    before = client.get(f"/api/threads/{JOB}").json()
    assert before["server_running"] is False and before["turns"][0]["cancel_requested"] is False
    post(client, JOB)
    assert client.get(f"/api/threads/{JOB}").json()["turns"][0]["cancel_requested"] is True


def test_the_control_center_never_builds_a_job_manager():
    with open(control.__file__, encoding="utf-8") as handle:
        assert "JobManager" not in handle.read()


# ---------------------------------------------------------------- end to end


def test_cancel_from_the_page_api_reaches_a_live_server(make_config, managers, sleeping, tmp_path):
    m = managers(make_config())
    job_id = m.submit("x")["job_id"]
    wait_status(m, job_id, "running")
    assert wait_for(lambda: cancel_requests.server_running(m.jobs_dir), 5)
    client = control_client(m.jobs_dir, tmp_path)
    reply = post(client, job_id)
    assert reply.json() == {"requested": True, "server_running": True}
    started = time.monotonic()
    final = wait_status(m, job_id, "cancelled", timeout=20)
    assert final["reason"] == "cancelled_by_user"
    assert time.monotonic() - started < 15
    assert m.get_result(job_id)["metadata"]["cancel_source"] == "control_center"


def test_the_source_survives_a_watchdog_finish_that_wins_the_race(make_config, managers, sleeping, monkeypatch):
    """The watchdog may notice the dead process before cancel() commits; the source must still be kept."""
    from taskweave_mcp import runner

    real_terminate = runner.terminate_tree_verified

    def kill_then_linger(pid, grace=3.0):
        stopped = real_terminate(pid, grace)
        time.sleep(0.5)  # long enough for the watchdog to see the dead process and finish first
        return stopped

    monkeypatch.setattr(runner, "terminate_tree_verified", kill_then_linger)
    m = managers(make_config())
    job_id = m.submit("x")["job_id"]
    wait_status(m, job_id, "running")
    m.cancel(job_id, source="control_center", requested_at="2026-11-01T00:00:00+00:00")
    meta = m.get_result(job_id)["metadata"]
    assert meta["cancel_source"] == "control_center"
    assert meta["cancel_requested_at"] == "2026-11-01T00:00:00+00:00"
