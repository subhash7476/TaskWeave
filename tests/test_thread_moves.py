"""Group and Split out (thread-linking plan, P0.3): the planner, the server's all-or-nothing apply through
request files, aliases left by a move, retention hints, the control center's routes and the viewer."""

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import pytest
from conftest import wait_for
from starlette.testclient import TestClient

from taskweave_mcp import cancel_requests, control, settings, thread_moves, viewer
from taskweave_mcp import jobs as jobs_module
from taskweave_mcp.jobs import JobError, JobManager
from taskweave_mcp.server import create_server

TOKEN = "t" * 43
HEADERS = {"X-TaskWeave-Token": TOKEN, "Content-Type": "application/json", "Origin": "http://127.0.0.1:8765"}
T0 = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=3)  # recent: retention keeps it


def jid(n: int) -> str:
    return f"{n:032x}"


A, B, C, D = jid(0xA0), jid(0xB0), jid(0xC0), jid(0xD0)  # thread IDs


def at(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat()


def put_job(jobs_dir, job_id, thread_id, turn, minutes, *, folder="workspace", status="completed", **extra):
    """A job folder as the server leaves it. ``folder=None`` writes none, like versions before folders."""
    folder_path = jobs_dir / job_id
    folder_path.mkdir(parents=True)
    meta = {"job_id": job_id, "status": status, "created_at": at(minutes), "finished_at": at(minutes + 1),
            "thread_id": thread_id, "turn": turn, "permission_mode": "read_only", "return_code": 0, **extra}
    if folder is not None:
        meta["folder"] = folder
    if thread_id is None:
        del meta["thread_id"], meta["turn"]
    (folder_path / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    (folder_path / "prompt.txt").write_text(f"request {job_id[-4:]}\nmore", encoding="utf-8")
    return meta


def on_disk(jobs_dir, job_id):
    return json.loads((jobs_dir / job_id / "metadata.json").read_text(encoding="utf-8"))


def snapshot(jobs_dir):
    return {d.name: (d / "metadata.json").read_bytes() for d in jobs_dir.iterdir() if thread_moves.valid_id(d.name)}


@pytest.fixture
def jobs_dir(tmp_path):
    path = tmp_path / "jobs"
    path.mkdir()
    return path


@pytest.fixture
def managers():
    created = []

    def make(cfg, **kwargs):
        kwargs.setdefault("poll_interval", 0.05)
        m = JobManager(cfg, **kwargs)
        created.append(m)
        return m

    yield make
    for m in created:
        m.close()


@pytest.fixture
def quiet(make_config, managers):
    """A manager without a watchdog; the test applies requests itself."""
    return lambda: managers(make_config(), start_watchdog=False)


def three_threads(jobs_dir):
    """Thread A (2 turns), thread B (1 turn), thread C (1 turn, the newest job), all in the workspace."""
    put_job(jobs_dir, jid(1), A, 1, 0)
    put_job(jobs_dir, jid(2), B, 1, 10)
    put_job(jobs_dir, jid(3), A, 2, 20)
    put_job(jobs_dir, jid(4), C, 1, 30)


def request(jobs_dir, action, selection):
    request_id = thread_moves.write_request(jobs_dir, action, selection)
    assert request_id
    return request_id


def group_request(jobs_dir, *thread_ids):
    jobs = thread_moves.read_jobs(jobs_dir)
    return request(jobs_dir, "group", thread_moves.select_threads(jobs, thread_ids))


def split_request(jobs_dir, job_id):
    jobs = thread_moves.read_jobs(jobs_dir)
    return request(jobs_dir, "split", thread_moves.select_job(jobs, job_id))


# ---------------------------------------------------------------- the planner


def test_group_keeps_the_newest_jobs_thread_and_renumbers_by_created_at(jobs_dir):
    three_threads(jobs_dir)
    jobs = thread_moves.read_jobs(jobs_dir)
    plan = thread_moves.plan("group", thread_moves.select_threads(jobs, [A, B, C]), jobs)
    assert plan.problems == []
    assert plan.thread_ids == [C]
    [thread] = plan.threads
    assert [(t["job_id"], t["turn"], t["moves"]) for t in thread["turns"]] == [
        (jid(1), 1, True), (jid(2), 2, True), (jid(3), 3, True), (jid(4), 4, False)]
    changes = {c["job_id"]: c for c in plan.changes}
    assert changes[jid(1)] == {"job_id": jid(1), "thread_id": C, "turn": 1, "former_thread_ids": [A],
                               "thread_source": "operator"}
    assert changes[jid(2)]["former_thread_ids"] == [B]
    assert changes[jid(4)] == {"job_id": jid(4), "thread_id": C, "turn": 4, "former_thread_ids": []}


def test_group_splits_a_selection_by_folder(jobs_dir):
    put_job(jobs_dir, jid(1), A, 1, 0, folder="alpha")
    put_job(jobs_dir, jid(2), B, 1, 5, folder=None)  # older version: no folder, so the workspace
    put_job(jobs_dir, jid(3), C, 1, 10, folder="alpha")
    put_job(jobs_dir, jid(4), D, 1, 20, folder="workspace")
    jobs = thread_moves.read_jobs(jobs_dir)
    plan = thread_moves.plan("group", thread_moves.select_threads(jobs, [A, B, C, D]), jobs)
    assert plan.problems == []
    by_folder = {t["folder"]: t for t in plan.threads}
    assert [t["folder"] for t in plan.threads] == ["workspace", "alpha"]  # newest activity first
    assert by_folder["alpha"]["thread_id"] == C
    assert [t["job_id"] for t in by_folder["alpha"]["turns"]] == [jid(1), jid(3)]
    assert by_folder["workspace"]["thread_id"] == D
    assert [t["job_id"] for t in by_folder["workspace"]["turns"]] == [jid(2), jid(4)]
    assert by_folder["workspace"]["unrecorded_folder"] == 1
    assert any("more than one folder" in n for n in plan.notes)
    assert any("no recorded folder" in n for n in plan.notes)


def test_threads_in_different_folders_have_nothing_to_group(jobs_dir):
    put_job(jobs_dir, jid(1), A, 1, 0, folder="alpha")
    put_job(jobs_dir, jid(2), B, 1, 5, folder="beta")
    jobs = thread_moves.read_jobs(jobs_dir)
    plan = thread_moves.plan("group", thread_moves.select_threads(jobs, [A, B]), jobs)
    assert plan.changes == []
    assert plan.problems and "Nothing would change" in plan.problems[0]


def test_only_finished_jobs_move_and_one_failure_blocks_the_whole_group(jobs_dir):
    three_threads(jobs_dir)
    put_job(jobs_dir, jid(5), B, 2, 12, status="running")
    jobs = thread_moves.read_jobs(jobs_dir)
    plan = thread_moves.plan("group", thread_moves.select_threads(jobs, [A, B, C]), jobs)
    assert len(plan.problems) == 1 and "only finished jobs move" in plan.problems[0]
    # A job of the kept thread does not move, so it may still be running.
    put_job(jobs_dir, jid(6), C, 2, 40, status="running")
    jobs = thread_moves.read_jobs(jobs_dir)
    plan = thread_moves.plan("group", thread_moves.select_threads(jobs, [A, C]), jobs)
    assert plan.problems == [] and plan.thread_ids == [C]
    # A finish still in progress on the server counts as unfinished.
    plan = thread_moves.plan("group", thread_moves.select_threads(jobs, [A, C]), jobs, busy={jid(1)})
    assert plan.problems


def test_a_stale_preview_is_refused(jobs_dir):
    three_threads(jobs_dir)
    jobs = thread_moves.read_jobs(jobs_dir)
    selection = thread_moves.select_threads(jobs, [A, C])
    put_job(jobs_dir, jid(7), A, 3, 50)  # a new turn arrived after the preview
    plan = thread_moves.plan("group", selection, thread_moves.read_jobs(jobs_dir))
    assert plan.problems and "did not include" in plan.problems[0]
    moved = [(j, B if j == jid(1) else t) for j, t in selection]  # a job changed thread
    plan = thread_moves.plan("group", moved, thread_moves.read_jobs(jobs_dir))
    assert plan.problems and "moved to another thread" in plan.problems[0]
    plan = thread_moves.plan("group", thread_moves.select_threads(jobs, [A]), jobs)
    assert plan.problems == ["Pick at least two threads to group."]


def test_split_out_makes_a_new_thread_and_renumbers_the_rest(jobs_dir):
    three_threads(jobs_dir)
    put_job(jobs_dir, jid(8), A, 3, 40)
    jobs = thread_moves.read_jobs(jobs_dir)
    plan = thread_moves.plan("split", thread_moves.select_job(jobs, jid(3)), jobs, new_id=lambda: D)
    assert plan.problems == []
    assert plan.thread_ids == [D, A]
    changes = {c["job_id"]: c for c in plan.changes}
    assert changes[jid(3)] == {"job_id": jid(3), "thread_id": D, "turn": 1, "former_thread_ids": [A],
                               "thread_source": "operator"}
    assert changes[jid(8)] == {"job_id": jid(8), "thread_id": A, "turn": 2, "former_thread_ids": []}
    assert jid(1) not in changes  # still turn 1 of A
    lone = thread_moves.plan("split", thread_moves.select_job(jobs, jid(2)), jobs)
    assert lone.problems == ["This job is already a thread of its own."]


# ---------------------------------------------------------------- the server applies requests


def test_the_server_applies_a_group_request(jobs_dir, quiet):
    three_threads(jobs_dir)
    m = quiet()
    request_id = group_request(jobs_dir, A, B, C)
    m._check_thread_requests()
    assert thread_moves.request_state(jobs_dir, request_id) == {
        "state": "applied", "error": None, "problems": [], "threads": [C]}
    for n, turn in ((1, 1), (2, 2), (3, 3), (4, 4)):
        assert (m.get_status(jid(n))["thread_id"], m.get_status(jid(n))["turn"]) == (C, turn)
        meta = on_disk(jobs_dir, jid(n))
        assert (meta["thread_id"], meta["turn"]) == (C, turn)
    assert on_disk(jobs_dir, jid(1))["former_thread_ids"] == [A]
    assert on_disk(jobs_dir, jid(1))["thread_source"] == "operator"
    assert "thread_source" not in on_disk(jobs_dir, jid(4))  # it did not move
    assert [j["job_id"] for j in m.list_jobs(C)] == [jid(4), jid(3), jid(2), jid(1)]
    assert sorted(p.name for p in thread_moves.requests_dir(jobs_dir).iterdir()) == [f"{request_id}.result.json"]


def test_a_request_is_all_or_nothing(jobs_dir, quiet):
    three_threads(jobs_dir)
    put_job(jobs_dir, jid(5), B, 2, 12, status="waiting_for_files")
    m = quiet()
    before = snapshot(jobs_dir)
    request_id = group_request(jobs_dir, A, B, C)
    m._check_thread_requests()
    state = thread_moves.request_state(jobs_dir, request_id)
    assert state["state"] == "rejected" and "only finished jobs move" in state["error"]
    assert snapshot(jobs_dir) == before
    assert m.get_status(jid(1))["thread_id"] == A


def test_a_request_naming_a_missing_job_or_unreadable_is_rejected(jobs_dir, quiet):
    three_threads(jobs_dir)
    m = quiet()
    missing = request(jobs_dir, "group", [(jid(1), A), (jid(3), A), (jid(99), B)])
    folder = thread_moves.requests_dir(jobs_dir)
    garbled = jid(0xE0)
    (folder / f"{garbled}.request.json").write_text("{not json", encoding="utf-8")
    m._check_thread_requests()
    assert "no longer exists" in thread_moves.request_state(jobs_dir, missing)["error"]
    assert thread_moves.request_state(jobs_dir, garbled)["state"] == "rejected"
    assert not list(folder.glob("*.request.json"))
    assert m.get_status(jid(1))["thread_id"] == A


def test_a_request_written_while_the_server_was_stopped_applies_at_start(jobs_dir, quiet):
    three_threads(jobs_dir)
    request_id = group_request(jobs_dir, A, C)  # no server running
    m = quiet()
    assert thread_moves.request_state(jobs_dir, request_id)["state"] == "applied"
    assert [m.get_status(jid(n))["turn"] for n in (1, 3, 4)] == [1, 2, 3]
    assert m.get_status(jid(2))["thread_id"] == B  # not selected


def test_guards_are_checked_again_at_start(jobs_dir, quiet):
    three_threads(jobs_dir)
    request_id = group_request(jobs_dir, A, C)
    put_job(jobs_dir, jid(7), A, 3, 50)  # a turn arrived after the request was written
    m = quiet()
    assert thread_moves.request_state(jobs_dir, request_id)["state"] == "rejected"
    assert m.get_status(jid(1))["thread_id"] == A


def test_a_crash_part_way_is_repaired_by_applying_the_plan_again(jobs_dir, quiet, managers, make_config, monkeypatch):
    three_threads(jobs_dir)
    m = quiet()
    request_id = group_request(jobs_dir, A, B, C)
    real = jobs_module._write_text_atomic
    writes = []

    def fail_second_metadata(path, text):
        if path.name == "metadata.json":
            writes.append(path)
            if len(writes) == 2:
                raise OSError("disk went away")
        real(path, text)

    monkeypatch.setattr(jobs_module, "_write_text_atomic", fail_second_metadata)
    m._check_thread_requests()  # the failure is logged, never raised into the watchdog
    monkeypatch.setattr(jobs_module, "_write_text_atomic", real)
    assert thread_moves.request_state(jobs_dir, request_id)["state"] == "applying"
    assert {on_disk(jobs_dir, jid(n))["thread_id"] for n in (1, 2, 3)} != {C}  # half applied on disk
    m.close()
    restarted = managers(make_config(), start_watchdog=False)
    assert thread_moves.request_state(jobs_dir, request_id)["state"] == "applied"
    for n, turn in ((1, 1), (2, 2), (3, 3), (4, 4)):
        assert (on_disk(jobs_dir, jid(n))["thread_id"], on_disk(jobs_dir, jid(n))["turn"]) == (C, turn)
        assert restarted.get_status(jid(n))["thread_id"] == C
    assert sorted(p.name for p in thread_moves.requests_dir(jobs_dir).iterdir()) == [f"{request_id}.result.json"]


def test_a_crash_after_the_commit_never_re_checks_the_request(jobs_dir, quiet, managers, make_config, monkeypatch):
    """Committed but not applied, with the request file still there: the plan is applied and the request,
    whose guards no longer hold once jobs moved, is dropped instead of being refused."""
    three_threads(jobs_dir)
    m = quiet()
    request_id = group_request(jobs_dir, A, C)

    def crash(changes):
        raise OSError("killed")

    monkeypatch.setattr(thread_moves, "remove", lambda path: None)
    monkeypatch.setattr(m, "_apply_thread_changes", crash)
    m._check_thread_requests()
    monkeypatch.undo()
    folder = thread_moves.requests_dir(jobs_dir)
    assert {p.name for p in folder.iterdir()} == {f"{request_id}.request.json", f"{request_id}.applying.json"}
    assert on_disk(jobs_dir, jid(1))["thread_id"] == A
    m.close()
    restarted = managers(make_config(), start_watchdog=False)
    assert thread_moves.request_state(jobs_dir, request_id)["state"] == "applied"
    assert restarted.get_status(jid(1))["thread_id"] == C
    assert {p.name for p in folder.iterdir()} == {f"{request_id}.result.json"}


def test_the_watchdog_applies_a_request(jobs_dir, managers, make_config):
    three_threads(jobs_dir)
    m = managers(make_config())
    request_id = split_request(jobs_dir, jid(1))
    assert wait_for(lambda: thread_moves.request_state(jobs_dir, request_id)["state"] == "applied", 10)
    [new] = thread_moves.request_state(jobs_dir, request_id)["threads"][:1]
    assert new not in (A, B, C)
    assert (m.get_status(jid(1))["thread_id"], m.get_status(jid(1))["turn"]) == (new, 1)
    assert (m.get_status(jid(3))["thread_id"], m.get_status(jid(3))["turn"]) == (A, 1)
    assert on_disk(jobs_dir, jid(1))["former_thread_ids"] == [A]


# ---------------------------------------------------------------- aliases and retention hints


def test_an_old_thread_id_continues_the_grouped_thread(jobs_dir, managers, make_config):
    three_threads(jobs_dir)
    group_request(jobs_dir, A, B, C)
    m = managers(make_config())
    job = m.submit("follow-up", thread_id=A)
    assert (job["thread_id"], job["turn"], job["thread_source"]) == (C, 5, "alias")
    assert m.submit("another", thread_id=C)["thread_source"] == "argument"
    assert m.submit("fresh")["thread_source"] == "new"
    assert [j["job_id"] for j in m.list_jobs(A)] == [j["job_id"] for j in m.list_jobs(C)]
    assert wait_for(lambda: all(j["status"] == "completed" for j in m.list_jobs()), 30)


def test_an_old_id_split_across_threads_is_refused(jobs_dir, quiet):
    three_threads(jobs_dir)
    m = quiet()
    group_request(jobs_dir, A, C)  # jobs 1 and 3 leave A for C
    m._check_thread_requests()
    split_request(jobs_dir, jid(1))  # job 1 leaves C: A now points at two threads
    m._check_thread_requests()
    with pytest.raises(JobError) as caught:
        m.submit("x", thread_id=A)
    assert caught.value.code == "thread_ambiguous"
    assert "Omit thread_id" in caught.value.message
    assert m.list_jobs(A) == []
    with m._lock:
        assert m._resolve_thread(C) == (C, "argument")  # a live thread is never an alias


def test_moving_jobs_never_writes_a_retention_hint(jobs_dir, quiet):
    three_threads(jobs_dir)
    m = quiet()
    group_request(jobs_dir, A, B, C)
    m._check_thread_requests()
    m.cleanup()
    assert m._thread_tombstones == {}
    assert not (jobs_dir / "threads.json").exists()
    # When retention removes the jobs, the old IDs expire with them.
    old = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()
    for meta in m._jobs.values():
        meta["finished_at"] = old
    m.cleanup()
    assert set(m._thread_tombstones) == {A, B, C}
    with pytest.raises(JobError) as caught:
        m.submit("x", thread_id=A)
    assert caught.value.code == "thread_expired"


# ---------------------------------------------------------------- MCP replies after a move


def call(mcp, name, **args):
    out = asyncio.run(mcp.call_tool(name, args))
    blocks = out[0] if isinstance(out, tuple) else out
    return json.loads(blocks[0].text)


def test_follow_up_names_the_thread_after_a_group(make_config, managers):
    m = managers(make_config())
    mcp = create_server(m)
    first = call(mcp, "start_task", prompt="first")
    assert wait_for(lambda: m.get_status(first["job_id"])["status"] == "completed")
    second = call(mcp, "start_task", prompt="second")  # the client forgot thread_id
    assert wait_for(lambda: m.get_status(second["job_id"])["status"] == "completed")
    assert first["thread_id"] != second["thread_id"]
    request_id = group_request(m.jobs_dir, first["thread_id"], second["thread_id"])
    assert wait_for(lambda: thread_moves.request_state(m.jobs_dir, request_id)["state"] == "applied", 10)
    kept = second["thread_id"]
    hint = f'This work is thread {kept}, turn 1. For a follow-up in this same conversation, pass thread_id="{kept}".'
    assert call(mcp, "check_task", job_id=first["job_id"])["follow_up"] == hint
    result = call(mcp, "get_task_result", job_id=first["job_id"])
    assert result["follow_up"] == hint and result["thread_source"] == "operator"
    third = call(mcp, "start_task", prompt="third", thread_id=first["thread_id"])  # the old ID
    assert (third["thread_id"], third["turn"], third["thread_source"]) == (kept, 3, "alias")
    assert third["follow_up"] == hint.replace("turn 1", "turn 3")
    assert wait_for(lambda: m.get_status(third["job_id"])["status"] == "completed")
    unknown = call(mcp, "start_task", prompt="x", thread_id="f" * 32)
    assert unknown["error_code"] == "thread_not_found"


# ---------------------------------------------------------------- the control center


def control_client(jobs_dir, tmp_path):
    conf = tmp_path / "conf" / "taskweave.toml"
    settings.write_profiles(conf, {})
    return TestClient(control.create_control_app(conf, jobs_dir, token=TOKEN), base_url="http://127.0.0.1:8765")


def test_control_center_previews_then_asks_the_server(jobs_dir, tmp_path, quiet):
    three_threads(jobs_dir)
    client = control_client(jobs_dir, tmp_path)
    body = {"action": "group", "thread_ids": [A, B, C]}
    preview = client.post("/api/thread-moves/preview", json=body, headers=HEADERS)
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert data["problems"] == [] and data["server_running"] is False
    [thread] = data["threads"]
    assert thread["thread_id"] == C and thread["folder"] == "workspace"
    assert [t["preview"] for t in thread["turns"]] == [f"request {jid(n)[-4:]}" for n in (1, 2, 3, 4)]
    assert not thread_moves.requests_dir(jobs_dir).exists()  # a preview writes nothing
    applied = client.post("/api/thread-moves", json={**body, "selection": data["selection"]}, headers=HEADERS)
    assert applied.status_code == 200, applied.text
    request_id = applied.json()["request_id"]
    assert client.get(f"/api/thread-moves/{request_id}", headers=HEADERS).json()["state"] == "pending"
    assert on_disk(jobs_dir, jid(1))["thread_id"] == A  # the control center never rewrites metadata
    quiet()  # the server starts and applies it
    state = client.get(f"/api/thread-moves/{request_id}", headers=HEADERS).json()
    assert state["state"] == "applied" and state["threads"] == [C]


def test_control_center_split_out_hides_the_new_id(jobs_dir, tmp_path):
    three_threads(jobs_dir)
    client = control_client(jobs_dir, tmp_path)
    preview = client.post("/api/thread-moves/preview", json={"action": "split", "job_id": jid(1)}, headers=HEADERS)
    data = preview.json()
    assert [t["thread_id"] for t in data["threads"]] == [None, A]
    assert data["threads"][0]["new"] is True


def test_control_center_refuses_a_stale_or_blocked_move(jobs_dir, tmp_path):
    three_threads(jobs_dir)
    client = control_client(jobs_dir, tmp_path)
    body = {"action": "group", "thread_ids": [A, C]}
    selection = client.post("/api/thread-moves/preview", json=body, headers=HEADERS).json()["selection"]
    put_job(jobs_dir, jid(7), A, 3, 25, status="running")  # thread C still holds the newest job
    stale = client.post("/api/thread-moves", json={**body, "selection": selection}, headers=HEADERS)
    assert stale.status_code == 409 and "changed since the preview" in stale.json()["error"]
    fresh = stale.json()["preview"]["selection"]
    blocked = client.post("/api/thread-moves", json={**body, "selection": fresh}, headers=HEADERS)
    assert blocked.status_code == 409 and "only finished jobs move" in blocked.json()["error"]
    assert thread_moves.pending_requests(jobs_dir) == []


def test_control_center_moves_need_the_page_token(jobs_dir, tmp_path):
    three_threads(jobs_dir)
    client = control_client(jobs_dir, tmp_path)
    body = {"action": "group", "thread_ids": [A, C]}
    for headers in ({}, {**HEADERS, "X-TaskWeave-Token": "wrong"}, {**HEADERS, "Origin": "http://evil.example"}):
        assert client.post("/api/thread-moves/preview", json=body, headers=headers).status_code == 403
        assert client.post("/api/thread-moves", json={**body, "selection": []}, headers=headers).status_code == 403
        assert client.get(f"/api/thread-moves/{A}", headers=headers).status_code == 403
    bad = client.post("/api/thread-moves/preview", json={"action": "group", "thread_ids": [A, "../x"]}, headers=HEADERS)
    assert bad.status_code == 400
    unknown = client.post("/api/thread-moves/preview", json={"action": "group", "thread_ids": [A, D]}, headers=HEADERS)
    assert unknown.status_code == 404


def test_the_read_only_viewer_has_no_move_routes(jobs_dir):
    three_threads(jobs_dir)
    client = TestClient(viewer.create_viewer_app(jobs_dir), base_url="http://127.0.0.1:8765")
    assert client.post("/api/thread-moves/preview", json={"action": "group", "thread_ids": [A, C]}).status_code == 404
    assert client.post("/api/thread-moves", json={}).status_code == 404


# ---------------------------------------------------------------- the viewer


def test_the_thread_list_is_grouped_under_folder_headings(jobs_dir):
    put_job(jobs_dir, jid(1), A, 1, 0, folder="alpha")
    put_job(jobs_dir, jid(2), B, 1, 10, folder=None)
    put_job(jobs_dir, jid(3), C, 1, 20, folder="alpha")
    put_job(jobs_dir, jid(4), D, 1, 5, folder="beta")
    client = TestClient(viewer.create_viewer_app(jobs_dir), base_url="http://127.0.0.1:8765")
    data = client.get("/api/threads").json()
    assert data["folders"] == [
        {"folder": "alpha", "thread_ids": [C, A]},
        {"folder": "workspace", "thread_ids": [B]},
        {"folder": "beta", "thread_ids": [D]},
    ]
    by_id = {t["thread_id"]: t for t in data["threads"]}
    assert by_id[B]["folder"] == "workspace" and by_id[B]["folder_recorded"] is False
    assert by_id[A]["folder_recorded"] is True


def test_the_viewer_opens_a_grouped_thread_by_an_old_id(jobs_dir, quiet):
    three_threads(jobs_dir)
    m = quiet()
    group_request(jobs_dir, A, C)
    m._check_thread_requests()
    client = TestClient(viewer.create_viewer_app(jobs_dir), base_url="http://127.0.0.1:8765")
    data = client.get(f"/api/threads/{A}").json()
    assert data["thread"]["thread_id"] == C
    turn = data["turns"][0]["summary"]
    assert (turn["job_id"], turn["thread_source"], turn["former_thread_ids"]) == (jid(1), "operator", [A])
    split_request(jobs_dir, jid(1))
    m._check_thread_requests()
    assert client.get(f"/api/threads/{A}").status_code == 404  # A now points at two threads


def test_heartbeat_reaches_the_preview(jobs_dir, tmp_path):
    three_threads(jobs_dir)
    cancel_requests.write_heartbeat(jobs_dir, started_at="t", version="0")
    client = control_client(jobs_dir, tmp_path)
    preview = client.post("/api/thread-moves/preview", json={"action": "group", "thread_ids": [A, C]}, headers=HEADERS)
    assert preview.json()["server_running"] is True


def test_old_results_are_pruned(jobs_dir, quiet):
    three_threads(jobs_dir)
    m = quiet()
    request_id = group_request(jobs_dir, A, C)
    m._check_thread_requests()
    result = thread_moves.path_for(jobs_dir, request_id, thread_moves.RESULT_SUFFIX)
    m.cleanup()
    assert result.exists()  # a fresh outcome stays for the control center
    old = (datetime.now(timezone.utc) - timedelta(days=thread_moves.RESULT_KEEP_DAYS + 1)).timestamp()
    os.utime(result, (old, old))
    m.cleanup()
    assert not result.exists()
