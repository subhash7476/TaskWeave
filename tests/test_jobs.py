import json
import time
from datetime import datetime, timedelta, timezone

import psutil
import pytest
from conftest import job_entries, wait_for

from taskweave_mcp.jobs import JobError, JobManager


@pytest.fixture
def managers():
    created = []

    def make(cfg, **kw):
        m = JobManager(cfg, poll_interval=0.05, **kw)
        created.append(m)
        return m

    yield make
    for m in created:
        m.close()
        for j in m.list_jobs():
            if j["status"] in ("queued", "running"):
                try:
                    m.cancel(j["job_id"])
                except Exception:
                    pass


def meta_on_disk(cfg, job_id):
    return json.loads((cfg.jobs_dir / job_id / "metadata.json").read_text(encoding="utf-8"))


def wait_status(m, job_id, *statuses, timeout=20.0):
    assert wait_for(lambda: m.get_status(job_id)["status"] in statuses, timeout), m.get_status(job_id)
    return m.get_status(job_id)


def test_happy_path(make_config, managers):
    cfg = make_config()
    m = managers(cfg)
    job = m.submit("Reply with exactly BRIDGE_JOB_OK.")
    assert job["status"] in ("queued", "running")
    wait_status(m, job["job_id"], "completed")
    res = m.get_result(job["job_id"])
    assert res["report"] == "BRIDGE_JOB_OK"
    assert res["return_code"] == 0
    assert res["metadata"]["models_used"] == ["fake-model"]
    assert res["metadata"]["cli_version"] == "9.9.9 (Fake Claude)"
    assert res["metadata"]["permission_mode"] == "read_only"
    assert res["permission_mode"] == "read_only"
    disk = meta_on_disk(cfg, job["job_id"])
    assert disk["status"] == "completed"
    assert "BRIDGE_JOB_OK" not in json.dumps(disk)  # prompt is not stored in metadata


def test_result_while_running_does_not_block(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    m = managers(make_config())
    job_id = m.submit("x")["job_id"]
    t0 = time.time()
    assert m.get_result(job_id)["status"] in ("queued", "running")
    assert time.time() - t0 < 2


def test_failure_path_result_still_available(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "fail")
    monkeypatch.setenv("FAKE_CLAUDE_EXIT", "5")
    m = managers(make_config())
    job_id = m.submit("x")["job_id"]
    wait_status(m, job_id, "failed")
    res = m.get_result(job_id)
    assert res["return_code"] == 5
    assert "something went wrong" in res["stderr"]
    assert res["reason"] == "nonzero_exit"


def test_failed_to_start(make_config, managers, tmp_path):
    m = managers(make_config(claude_bin=str(tmp_path / "missing-binary")))
    job_id = m.submit("x")["job_id"]
    st = wait_status(m, job_id, "failed")
    assert st["reason"] == "failed_to_start"
    assert m.get_result(job_id)["status"] == "failed"


def test_timeout_enforced_without_polling(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    cfg = make_config(job_timeout_seconds=2)
    m = managers(cfg)
    job_id = m.submit("x")["job_id"]
    # Never call the manager; only watch the file the watchdog writes.
    assert wait_for(lambda: meta_on_disk(cfg, job_id)["status"] == "timed_out", 30)
    meta = meta_on_disk(cfg, job_id)
    assert meta["reason"] == "timeout"
    assert not psutil.pid_exists(meta["pid"]) or psutil.Process(meta["pid"]).status() == psutil.STATUS_ZOMBIE
    res = m.get_result(job_id)
    assert res["status"] == "timed_out"
    assert "partial output before timeout" in res["report"]


def test_timeout_kills_process_tree(make_config, managers, monkeypatch, tmp_path):
    pidfile = tmp_path / "pids.txt"
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "grandchild")
    monkeypatch.setenv("FAKE_CLAUDE_PIDFILE", str(pidfile))
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "120")
    cfg = make_config(job_timeout_seconds=3)
    m = managers(cfg)
    job_id = m.submit("x")["job_id"]
    assert wait_for(lambda: pidfile.exists() and pidfile.read_text().count(" ") == 1, 20)
    grandchild = int(pidfile.read_text().split()[1])
    wait_status(m, job_id, "timed_out", timeout=30)
    assert wait_for(lambda: not psutil.pid_exists(grandchild), 10)


def test_concurrency_limit_and_queue(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_DELAY", "1.5")
    m = managers(make_config(max_concurrent=1))
    a = m.submit("a")["job_id"]
    b = m.submit("b")["job_id"]
    # Waited for, not read once: when the watchdog is the one starting a job, submit returns while that
    # launch is still in progress, and the job reads "queued" for a moment.
    wait_status(m, a, "running", timeout=5)
    st = m.get_status(b)
    assert st["status"] == "queued" and st["queue_position"] == 1
    wait_status(m, a, "completed")
    wait_status(m, b, "running", "completed")
    wait_status(m, b, "completed")


def test_concurrency_two_at_once(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_DELAY", "2")
    m = managers(make_config(max_concurrent=2))
    ids = [m.submit(str(i))["job_id"] for i in range(3)]

    def statuses():
        return [m.get_status(i)["status"] for i in ids]

    # Waited for, not read once (see test_concurrency_limit_and_queue). The third job must still be
    # queued when both others run, and it must not start while they do.
    assert wait_for(lambda: statuses() == ["running", "running", "queued"], 5), statuses()
    time.sleep(0.3)
    assert statuses() == ["running", "running", "queued"]


def test_queue_limit_rejects(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    m = managers(make_config(max_concurrent=1, max_queue=1))
    m.submit("1")
    m.submit("2")
    with pytest.raises(JobError, match="Queue is full"):
        m.submit("3")


@pytest.mark.parametrize("prompt", ["", "   ", None, 5])
def test_bad_prompts(make_config, managers, prompt):
    with pytest.raises(JobError):
        managers(make_config()).submit(prompt)


def test_prompt_too_long(make_config, managers):
    with pytest.raises(JobError, match="exceeds"):
        managers(make_config(max_prompt_chars=10)).submit("x" * 11)


@pytest.mark.parametrize("bad", [
    "../../etc/passwd", "..\\..\\windows", "", "abc", "g" * 32, "A" * 32, "a" * 31, "a" * 33,
    "a" * 31 + "/", "../" + "a" * 29, None, 123,
])
def test_invalid_job_ids_rejected(make_config, managers, bad):
    m = managers(make_config())
    for fn in (m.get_status, m.get_result, m.cancel):
        with pytest.raises(JobError, match="Invalid job ID"):
            fn(bad)


def test_unknown_valid_id(make_config, managers):
    with pytest.raises(JobError, match="Unknown job ID"):
        managers(make_config()).get_status("a" * 32)


def test_result_truncated_with_marker(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "large")
    monkeypatch.setenv("FAKE_CLAUDE_LARGE_BYTES", "5000")
    m = managers(make_config(max_result_chars=1000))
    job_id = m.submit("x")["job_id"]
    wait_status(m, job_id, "completed")
    res = m.get_result(job_id)
    assert res["truncated"] is True
    assert "[TRUNCATED: showing 1000 of 5000" in res["report"]
    assert "report.txt" in res["report"]
    assert (m.job_dir(job_id) / "report.txt").read_text() == "x" * 5000


def test_cancel_running_and_queued(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    m = managers(make_config(max_concurrent=1))
    a = m.submit("a")["job_id"]
    b = m.submit("b")["job_id"]
    assert m.cancel(b)["status"] == "cancelled"
    pid = m.get_result(a) and meta_on_disk(m.config, a)["pid"]
    assert m.cancel(a)["status"] == "cancelled"
    assert wait_for(lambda: not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE)
    # a cancelled job must stay cancelled and not start b
    time.sleep(0.3)
    assert m.get_status(b)["status"] == "cancelled"


# ---------------------------------------------------------------- threads

def test_follow_up_jobs_join_the_thread(make_config, managers):
    cfg = make_config()
    m = managers(cfg)
    first = m.submit("first")
    assert first["turn"] == 1 and len(first["thread_id"]) == 32
    assert first["thread_id"] != first["job_id"]
    second = m.submit("second", thread_id=first["thread_id"])
    assert second["thread_id"] == first["thread_id"] and second["turn"] == 2
    other = m.submit("unrelated")
    assert other["thread_id"] != first["thread_id"] and other["turn"] == 1
    disk = meta_on_disk(cfg, second["job_id"])
    assert disk["thread_id"] == first["thread_id"] and disk["turn"] == 2
    st = m.get_status(second["job_id"])
    assert st["thread_id"] == first["thread_id"] and st["turn"] == 2
    listed = m.list_jobs(first["thread_id"])
    assert [j["job_id"] for j in listed] == [second["job_id"], first["job_id"]]
    assert {j["thread_id"] for j in m.list_jobs()} == {first["thread_id"], other["thread_id"]}
    wait_status(m, second["job_id"], "completed")
    assert m.get_result(second["job_id"])["thread_id"] == first["thread_id"]


@pytest.mark.parametrize("bad", ["../x", "A" * 32, "a" * 31, "", 5])
def test_invalid_thread_id_rejected_before_a_job_exists(make_config, managers, bad):
    cfg = make_config()
    m = managers(cfg)
    with pytest.raises(JobError, match="Invalid thread ID"):
        m.submit("x", thread_id=bad)
    with pytest.raises(JobError, match="Invalid thread ID"):
        m.list_jobs(bad)
    assert m.list_jobs() == [] and job_entries(cfg.jobs_dir) == []


def test_unknown_thread_id_rejected(make_config, managers):
    cfg = make_config()
    m = managers(cfg)
    job = m.submit("x")
    with pytest.raises(JobError, match="Unknown thread ID") as caught:
        m.submit("y", thread_id="e" * 32)
    assert caught.value.code == "thread_not_found"
    with pytest.raises(JobError, match="Unknown thread ID") as caught:
        m.submit("y", thread_id=job["job_id"])  # a job id is not a thread id
    assert caught.value.code == "thread_not_found"
    assert [j["job_id"] for j in m.list_jobs()] == [job["job_id"]]


def test_expired_thread_after_retention_is_not_unknown(make_config, managers):
    cfg = make_config()
    m = managers(cfg)
    first = m.submit("first")
    wait_status(m, first["job_id"], "completed")
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    m._jobs[first["job_id"]]["finished_at"] = old
    assert m.cleanup() == [first["job_id"]]
    with pytest.raises(JobError, match="retention policy") as caught:
        m.submit("follow-up", thread_id=first["thread_id"])
    assert caught.value.code == "thread_expired"
    hints = json.loads((cfg.jobs_dir / "threads.json").read_text(encoding="utf-8"))
    assert hints["threads"][first["thread_id"]]["removed_at"]


def test_a_thread_with_another_retained_turn_does_not_expire(make_config, managers):
    cfg = make_config()
    m = managers(cfg)
    first = m.submit("first")
    wait_status(m, first["job_id"], "completed")
    second = m.submit("second", thread_id=first["thread_id"])
    wait_status(m, second["job_id"], "completed")
    m._jobs[first["job_id"]]["finished_at"] = (
        datetime.now(timezone.utc) - timedelta(days=30)
    ).isoformat()
    assert m.cleanup() == [first["job_id"]]
    third = m.submit("third", thread_id=first["thread_id"])
    assert third["thread_id"] == first["thread_id"] and third["turn"] == 3
    assert first["thread_id"] not in m._thread_tombstones


def test_old_thread_expiry_hints_are_pruned(make_config, managers):
    cfg = make_config()
    thread_id = "e" * 32
    cfg.jobs_dir.mkdir(parents=True)
    old = (datetime.now(timezone.utc) - timedelta(days=366)).isoformat()
    (cfg.jobs_dir / "threads.json").write_text(
        json.dumps({"threads": {thread_id: {"removed_at": old}}}), encoding="utf-8"
    )
    m = managers(cfg)
    assert m._thread_tombstones == {}
    with pytest.raises(JobError) as caught:
        m.submit("x", thread_id=thread_id)
    assert caught.value.code == "thread_not_found"
    assert json.loads((cfg.jobs_dir / "threads.json").read_text(encoding="utf-8")) == {
        "threads": {}
    }


def test_corrupt_thread_hints_do_not_stop_startup(make_config, managers):
    cfg = make_config()
    cfg.jobs_dir.mkdir(parents=True)
    (cfg.jobs_dir / "threads.json").write_text("{not json", encoding="utf-8")
    m = managers(cfg)
    with pytest.raises(JobError) as caught:
        m.submit("x", thread_id="e" * 32)
    assert caught.value.code == "thread_not_found"


def test_thread_continues_after_restart(make_config, managers):
    cfg = make_config()
    m1 = managers(cfg)
    first = m1.submit("first")
    wait_status(m1, first["job_id"], "completed")
    m1.close()
    m2 = managers(cfg)
    second = m2.submit("second", thread_id=first["thread_id"])
    assert second["turn"] == 2


# ---------------------------------------------------------------- persistence / restart

def test_completed_job_survives_restart(make_config, managers):
    cfg = make_config()
    m1 = managers(cfg)
    job_id = m1.submit("x")["job_id"]
    wait_status(m1, job_id, "completed")
    m1.close()
    m2 = managers(cfg)
    assert m2.get_status(job_id)["status"] == "completed"
    assert m2.get_result(job_id)["report"] == "BRIDGE_JOB_OK"
    assert [j["job_id"] for j in m2.list_jobs()] == [job_id]


def test_running_job_with_dead_process_becomes_failed(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    cfg = make_config()
    m1 = managers(cfg)
    job_id = m1.submit("x")["job_id"]
    pid = meta_on_disk(cfg, job_id)["pid"]
    m1.close()
    from taskweave_mcp import runner
    runner.terminate_tree(pid)
    m2 = managers(cfg)
    st = m2.get_status(job_id)
    assert st["status"] == "failed" and st["reason"] == "server_restarted"
    assert m2.get_result(job_id)["status"] == "failed"


def test_pid_reuse_is_not_reattached(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    cfg = make_config()
    m1 = managers(cfg)
    job_id = m1.submit("x")["job_id"]
    m1.close()
    path = cfg.jobs_dir / job_id / "metadata.json"
    meta = json.loads(path.read_text())
    meta["pid_create_time"] -= 10_000  # a different process now owns that PID
    path.write_text(json.dumps(meta))
    m2 = managers(cfg)
    assert m2.get_status(job_id)["reason"] == "server_restarted"
    m1.cancel(job_id) if m1.get_status(job_id)["status"] == "running" else None


def test_running_job_reattached_after_restart(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_DELAY", "2")
    cfg = make_config()
    m1 = managers(cfg)
    job_id = m1.submit("x")["job_id"]
    m1.close()  # simulated crash/restart: process keeps running
    m2 = managers(cfg)
    assert m2.get_status(job_id)["status"] == "running"
    assert meta_on_disk(cfg, job_id)["reattached"] is True
    wait_status(m2, job_id, "completed", timeout=30)
    assert m2.get_result(job_id)["report"] == "BRIDGE_JOB_OK"


def test_reattached_job_still_times_out(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    cfg = make_config(job_timeout_seconds=3)
    m1 = managers(cfg)
    job_id = m1.submit("x")["job_id"]
    m1.close()
    m2 = managers(cfg)
    wait_status(m2, job_id, "timed_out", timeout=30)


def test_queued_job_requeued_after_restart(make_config, managers, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_DELAY", "1")
    cfg = make_config(max_concurrent=1)
    m1 = managers(cfg)
    a = m1.submit("a")["job_id"]
    b = m1.submit("b")["job_id"]
    assert m1.get_status(b)["status"] == "queued"
    m1.close()
    m2 = managers(cfg)
    wait_status(m2, a, "completed", timeout=30)
    wait_status(m2, b, "completed", timeout=30)


def test_corrupt_or_foreign_dirs_ignored(make_config, managers):
    cfg = make_config()
    cfg.jobs_dir.mkdir(parents=True)
    (cfg.jobs_dir / "not-a-job").mkdir()
    bad = cfg.jobs_dir / ("b" * 32)
    bad.mkdir()
    (bad / "metadata.json").write_text("{not json")
    liar = cfg.jobs_dir / ("c" * 32)
    liar.mkdir()
    (liar / "metadata.json").write_text(json.dumps({"job_id": "d" * 32, "status": "completed"}))
    assert managers(cfg).list_jobs() == []


# ---------------------------------------------------------------- args / mode

def test_cli_flags_by_mode(make_config, managers, monkeypatch, tmp_path):
    args = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args))
    for mode in ("read_only", "read_write", "full_repository"):
        m = managers(make_config(max_permission_mode="full_repository", jobs_dir=tmp_path / f"jobs-{mode}"))
        job_id = m.submit("x", mode)["job_id"]
        wait_status(m, job_id, "completed")
        argv = json.loads(args.read_text())["argv"]
        assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
        assert meta_on_disk(m.config, job_id)["permission_mode"] == mode


# ---------------------------------------------------------------- cleanup

def test_cleanup_removes_old_finished_jobs_only(make_config, managers, monkeypatch):
    cfg = make_config(retention_days=14)
    m = managers(cfg)
    old = m.submit("old")["job_id"]
    wait_status(m, old, "completed")
    new = m.submit("new")["job_id"]
    wait_status(m, new, "completed")
    past = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    m._jobs[old]["finished_at"] = past
    assert m.cleanup() == [old]
    assert not (cfg.jobs_dir / old).exists()
    assert (cfg.jobs_dir / new).exists()


def test_max_jobs_cap_evicts_oldest_finished(make_config, managers):
    m = managers(make_config(max_jobs=2))
    ids = []
    for i in range(2):
        ids.append(m.submit(str(i))["job_id"])
        wait_status(m, ids[-1], "completed")
    third = m.submit("3")["job_id"]
    assert ids[0] not in [j["job_id"] for j in m.list_jobs()]
    assert third in [j["job_id"] for j in m.list_jobs()]
