"""Jobs that wait for files uploaded in the control center (wait_for_files)."""

import base64
import json
import time

import pytest
from conftest import wait_for

from taskweave_mcp import uploads
from taskweave_mcp.attachments import AttachmentError, AttachmentStore, coerce_requests
from taskweave_mcp.jobs import JobError, JobManager

PDF = b"%PDF-1.4\nUPLOADED_PDF_TOKEN\n"
TEXT = b"UPLOADED_TEXT_TOKEN\n"
TOKEN = "t" * 43


@pytest.fixture
def managers():
    created = []

    def make(cfg, opener=None):
        m = JobManager(cfg, poll_interval=0.05)
        m._upload_page_opener = opener or (lambda config, job_id: "seen")
        created.append(m)
        return m

    yield make
    for m in created:
        m.close()


def item(filename, media_type, data):
    return {"filename": filename, "media_type": media_type,
            "data_base64": base64.b64encode(data).decode("ascii")}


def upload(job_dir, *files, limits=None):
    """What the control center does: check, save, then write the ready file."""
    meta = json.loads((job_dir / "metadata.json").read_text(encoding="utf-8"))
    store = AttachmentStore(uploads.UploadLimits.from_record(limits or meta.get("upload_limits")))
    saved = store.stage(job_dir, store.validate_inputs(coerce_requests(list(files))))
    uploads.write_ready(job_dir, len(saved))
    return saved


def status(m, job_id):
    return m.get_status(job_id)["status"]


# ---------------------------------------------------------------- submitting


def test_a_waiting_job_is_created_but_not_queued(make_config, managers):
    m = managers(make_config())
    started = m.submit("Summarize the attached PDF.", wait_for_files=True)
    job_id = started["job_id"]
    assert started["status"] == "waiting_for_files" and started["upload_deadline"]
    time.sleep(0.4)  # several watchdog passes
    current = m.get_status(job_id)
    assert current["status"] == "waiting_for_files"
    assert "upload" in current["message"].lower() and current["upload_deadline"] == started["upload_deadline"]
    meta = json.loads((m.job_dir(job_id) / "metadata.json").read_text(encoding="utf-8"))
    assert meta["wait_for_files"] is True and meta["attachment_count"] == 0
    assert meta["upload_limits"] == {
        "max_attachments": 10, "max_attachment_bytes": 10 * 1024 * 1024,
        "max_total_attachment_bytes": 25 * 1024 * 1024, "max_attachment_filename_chars": 120,
    }
    assert "started_at" not in meta and not (m.job_dir(job_id) / "prompt-artifacts").exists()
    assert m.get_result(job_id)["status"] == "waiting_for_files"
    assert "report" not in m.get_result(job_id)


@pytest.mark.parametrize("mode", ["read_write", "full_repository"])
def test_writing_modes_cannot_wait_for_files(make_config, managers, mode):
    m = managers(make_config(max_permission_mode="full_repository"))
    with pytest.raises(JobError) as caught:
        m.submit("x", mode, wait_for_files=True)
    assert caught.value.code == "unsupported_attachment"
    assert m.list_jobs() == []


def test_files_come_by_upload_or_with_the_prompt_not_both(make_config, managers):
    m = managers(make_config())
    with pytest.raises(JobError) as caught:
        m.submit("x", wait_for_files=True, attachments=[item("a.txt", "text/plain", TEXT)])
    assert caught.value.code == "invalid_request"
    with pytest.raises(JobError) as caught:
        m.submit("x", wait_for_files="yes")
    assert caught.value.code == "invalid_request"
    assert m.list_jobs() == []


def test_a_server_that_takes_no_files_refuses_to_wait(make_config, managers):
    m = managers(make_config(max_attachments=0))
    with pytest.raises(JobError) as caught:
        m.submit("x", wait_for_files=True)
    assert caught.value.code == "unsupported_attachment"


def test_waiting_jobs_are_capped_like_the_queue(make_config, managers):
    m = managers(make_config(max_queue=2))
    m.submit("one", wait_for_files=True)
    m.submit("two", wait_for_files=True)
    with pytest.raises(JobError) as caught:
        m.submit("three", wait_for_files=True)
    assert caught.value.code == "queue_full"


# ---------------------------------------------------------------- the upload starts the job


def test_an_upload_starts_the_job_with_the_files(make_config, managers, monkeypatch, tmp_path):
    args = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "read_dirs")
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args))
    m = managers(make_config())
    job_id = m.submit("Read the files I uploaded.", wait_for_files=True)["job_id"]
    job_dir = m.job_dir(job_id)
    saved = upload(job_dir, item("paper.pdf", "application/pdf", PDF), item("notes.txt", "text/plain", TEXT))
    assert [s["stored_name"] for s in saved] == ["01.pdf", "02.txt"]
    assert wait_for(lambda: status(m, job_id) == "completed", 30)
    result = m.get_result(job_id)
    assert "UPLOADED_TEXT_TOKEN" in result["report"]
    assert result["metadata"]["attachment_count"] == 2 and result["metadata"]["files_uploaded_at"]
    argv = json.loads(args.read_text(encoding="utf-8"))["argv"]
    assert f"--add-dir={job_dir / 'prompt-artifacts'}" in argv
    prompt = argv[argv.index("-p") + 1]
    assert "attachment 1: 01.pdf (application/pdf)" in prompt and "attachment 2: 02.txt (text/plain)" in prompt
    assert "paper.pdf" not in prompt, "the uploaded file's own name must not reach the model"
    assert not uploads.ready(job_dir)


def test_files_changed_after_the_upload_fail_the_job(make_config, managers):
    m = managers(make_config())
    job_id = m.submit("x", wait_for_files=True)["job_id"]
    job_dir = m.job_dir(job_id)
    m._stop.set()  # hold the watchdog so the file can be changed before the server checks it
    m._thread.join(timeout=5)
    upload(job_dir, item("notes.txt", "text/plain", TEXT))
    (job_dir / "prompt-artifacts" / "01.txt").write_bytes(b"swapped after the check\n")
    m.tick()
    result = m.get_result(job_id)
    assert result["status"] == "failed" and result["reason"] == "unsupported_attachment"
    assert "checksum" in result["error"].lower() or "changed" in result["error"].lower()


def test_the_server_checks_the_files_with_its_own_limits(make_config, managers):
    m = managers(make_config(max_attachment_bytes=8))
    job_id = m.submit("x", wait_for_files=True)["job_id"]
    m._stop.set()
    m._thread.join(timeout=5)
    # A control center that trusted a larger limit than the server's.
    upload(m.job_dir(job_id), item("notes.txt", "text/plain", TEXT), limits={"max_attachment_bytes": 1000})
    m.tick()
    result = m.get_result(job_id)
    assert result["status"] == "failed" and result["reason"] == "unsupported_attachment"


def test_a_job_nobody_uploads_for_times_out(make_config, managers):
    m = managers(make_config(upload_wait_seconds=1))
    job_id = m.submit("x", wait_for_files=True)["job_id"]
    assert wait_for(lambda: status(m, job_id) != "waiting_for_files", 10)
    result = m.get_result(job_id)
    assert result["status"] == "failed" and result["reason"] == "upload_timeout"
    assert result["error_code"] == "upload_timeout" and "upload" in result["error"].lower()


def test_an_upload_saved_in_time_is_used_after_the_deadline(make_config, managers):
    """The server may be down when the person uploads; the ready file still counts."""
    m = managers(make_config(upload_wait_seconds=1))
    m._stop.set()
    m._thread.join(timeout=5)
    job_id = m.submit("x", wait_for_files=True)["job_id"]
    upload(m.job_dir(job_id), item("notes.txt", "text/plain", TEXT))
    time.sleep(1.2)
    m.tick()
    assert status(m, job_id) in ("queued", "running", "completed")


def test_a_waiting_job_can_be_cancelled(make_config, managers):
    from taskweave_mcp import cancel_requests

    m = managers(make_config())
    first = m.submit("x", wait_for_files=True)["job_id"]
    assert m.cancel(first)["status"] == "cancelled"
    second = m.submit("y", wait_for_files=True)["job_id"]
    assert cancel_requests.write_request(m.jobs_dir, second)
    assert wait_for(lambda: status(m, second) == "cancelled", 10)
    assert m.get_result(second)["metadata"]["cancel_source"] == "control_center"


def test_a_waiting_job_survives_a_restart(make_config, managers):
    cfg = make_config()
    first = managers(cfg)
    job_id = first.submit("x", wait_for_files=True)["job_id"]
    first.close()
    second = managers(cfg)
    assert status(second, job_id) == "waiting_for_files"
    upload(second.job_dir(job_id), item("notes.txt", "text/plain", TEXT))
    assert wait_for(lambda: status(second, job_id) == "completed", 30)


# ---------------------------------------------------------------- opening the page


def test_the_page_is_opened_once_for_a_burst_of_waiting_jobs(make_config, managers, monkeypatch):
    monkeypatch.setattr(uploads, "environment_allows_opening", lambda: True)  # also on a headless runner
    calls = []
    m = managers(make_config(open_upload_page=True), opener=lambda config, job_id: calls.append(job_id) or "opened")
    first = m.submit("x", wait_for_files=True)["job_id"]
    m.submit("y", wait_for_files=True)
    assert wait_for(lambda: calls == [first], 5)
    time.sleep(0.2)
    assert calls == [first]


def test_the_page_is_not_opened_when_switched_off(make_config, managers):
    calls = []
    m = managers(make_config(open_upload_page=False), opener=lambda config, job_id: calls.append(job_id))
    m.submit("x", wait_for_files=True)
    time.sleep(0.3)
    assert calls == []


def test_no_page_is_opened_where_nobody_can_see_it(make_config, managers, monkeypatch):
    monkeypatch.setattr(uploads, "environment_allows_opening", lambda: False)
    calls = []
    m = managers(make_config(open_upload_page=True), opener=lambda config, job_id: calls.append(job_id))
    m.submit("x", wait_for_files=True)
    time.sleep(0.3)
    assert calls == []


def test_the_status_names_match():
    from taskweave_mcp.job_common import WAITING_FOR_FILES

    assert uploads.WAITING_FOR_FILES == WAITING_FOR_FILES


def test_load_config_turns_page_opening_on_and_checks_the_wait(tmp_path, fake_bin, workspace):
    from taskweave_mcp.config import ConfigError, load_config

    base = {"TASKWEAVE_WORKSPACE": str(workspace), "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"),
            "TASKWEAVE_CLAUDE_BIN": fake_bin}
    cfg = load_config(base)
    assert cfg.open_upload_page is True and cfg.upload_wait_seconds == 1800
    cfg = load_config({**base, "TASKWEAVE_OPEN_UPLOAD_PAGE": "false", "TASKWEAVE_UPLOAD_WAIT_SECONDS": "600"})
    assert cfg.open_upload_page is False and cfg.upload_wait_seconds == 600
    with pytest.raises(ConfigError, match="TASKWEAVE_UPLOAD_WAIT_SECONDS"):
        load_config({**base, "TASKWEAVE_UPLOAD_WAIT_SECONDS": "5"})


def test_open_page_uses_an_open_page_then_a_running_control_center_then_starts_one(make_config, monkeypatch):
    from taskweave_mcp import control_process

    cfg = make_config()
    opened, started = [], []
    monkeypatch.setattr(control_process, "start_background", lambda argv, port: started.append(argv) or True)

    monkeypatch.setattr(control_process, "answers", lambda port: True)
    monkeypatch.setattr(uploads, "page_seen", lambda port: True)
    assert uploads.open_page(cfg, "a" * 32, opener=opened.append) == "seen" and opened == []

    monkeypatch.setattr(uploads, "page_seen", lambda port: False)
    assert uploads.open_page(cfg, "a" * 32, opener=opened.append) == "opened"
    assert opened == [f"http://127.0.0.1:8765/#upload/{'a' * 32}"] and started == []

    monkeypatch.setattr(control_process, "answers", lambda port: False)
    assert uploads.open_page(cfg, "b" * 32, opener=opened.append) == "started"
    assert started and "--no-open" in started[0] and str(cfg.jobs_dir) in started[0]
    assert opened[-1].endswith("#upload/" + "b" * 32)

    monkeypatch.setattr(control_process, "start_background", lambda argv, port: False)
    assert uploads.open_page(cfg, "c" * 32, opener=opened.append) == "failed"

    def boom(*_a, **_k):
        raise RuntimeError("no browser")

    monkeypatch.setattr(control_process, "answers", lambda port: True)
    assert uploads.open_page(cfg, "d" * 32, opener=boom) == "failed"


def test_upload_limits_from_a_record_are_clamped():
    limits = uploads.UploadLimits.from_record({"max_attachments": 3, "max_attachment_bytes": -1,
                                               "max_total_attachment_bytes": 10**12, "extra": 1})
    assert limits.max_attachments == 3
    assert limits.max_attachment_bytes == 10 * 1024 * 1024
    assert limits.max_total_attachment_bytes == 25 * 1024 * 1024
    assert uploads.UploadLimits.from_record("junk") == uploads.UploadLimits()


# ---------------------------------------------------------------- the control center


@pytest.fixture
def center(make_config, managers, tmp_path):
    from starlette.testclient import TestClient

    from taskweave_mcp import control

    cfg = make_config()
    m = managers(cfg)
    app = control.create_control_app(tmp_path / "conf" / "taskweave.toml", cfg.jobs_dir, token=TOKEN)
    return m, TestClient(app, base_url="http://127.0.0.1:8765")


HEADERS = {"X-TaskWeave-Token": TOKEN, "Content-Type": "application/json", "Origin": "http://127.0.0.1:8765"}


def post_files(client, job_id, files, headers=HEADERS):
    return client.post(f"/api/jobs/{job_id}/files", content=json.dumps({"files": files}), headers=headers)


def test_the_control_center_lists_waiting_jobs_and_records_the_page(center):
    m, client = center
    assert client.get("/api/presence").json()["page_seen_seconds_ago"] is None
    job_id = m.submit("Summarize the PDF I dropped in the chat.", wait_for_files=True)["job_id"]
    m.submit("an ordinary job")
    data = client.get("/api/uploads").json()
    assert [w["job_id"] for w in data["waiting"]] == [job_id]
    waiting = data["waiting"][0]
    assert waiting["preview"].startswith("Summarize the PDF") and waiting["profile"] == ""
    assert waiting["limits"]["max_attachments"] == 10 and waiting["upload_deadline"]
    seen = client.get("/api/presence").json()["page_seen_seconds_ago"]
    assert seen is not None and 0 <= seen < 5
    assert str(m.jobs_dir) not in json.dumps(data)


def test_the_control_center_saves_an_upload_and_the_job_starts(center):
    m, client = center
    job_id = m.submit("x", wait_for_files=True)["job_id"]
    r = post_files(client, job_id, [item("paper.pdf", "application/pdf", PDF), item("n.txt", "text/plain", TEXT)])
    assert r.status_code == 200, r.text
    assert [s["stored_name"] for s in r.json()["saved"]] == ["01.pdf", "02.txt"]
    assert [s["filename"] for s in r.json()["saved"]] == ["paper.pdf", "n.txt"]
    assert wait_for(lambda: status(m, job_id) == "completed", 30)
    assert client.get("/api/uploads").json()["waiting"] == []
    again = post_files(client, job_id, [item("n.txt", "text/plain", TEXT)])
    assert again.status_code == 409


def test_the_control_center_refuses_bad_uploads(center):
    m, client = center
    job_id = m.submit("x", wait_for_files=True)["job_id"]
    assert post_files(client, job_id, [item("a.txt", "text/plain", TEXT)],
                      headers={**HEADERS, "X-TaskWeave-Token": "wrong"}).status_code == 403
    assert post_files(client, job_id, [item("a.txt", "text/plain", TEXT)],
                      headers={**HEADERS, "Content-Type": "text/plain"}).status_code == 415
    bad_type = post_files(client, job_id, [item("a.zip", "application/zip", b"PK\x03\x04")])
    assert bad_type.status_code == 422 and "Unsupported" in bad_type.json()["error"]
    mismatch = post_files(client, job_id, [item("a.png", "image/png", b"not a png")])
    assert mismatch.status_code == 422
    assert post_files(client, job_id, []).status_code == 422
    assert post_files(client, "x" * 32, [item("a.txt", "text/plain", TEXT)]).status_code == 400
    assert post_files(client, "9" * 32, [item("a.txt", "text/plain", TEXT)]).status_code == 404
    assert status(m, job_id) == "waiting_for_files"
    assert not (m.job_dir(job_id) / "prompt-artifacts").exists() or \
        not any((m.job_dir(job_id) / "prompt-artifacts").iterdir())
    # The waiting job is untouched and still takes a good upload.
    assert post_files(client, job_id, [item("a.txt", "text/plain", TEXT)]).status_code == 200


def test_the_control_center_refuses_an_upload_over_the_size_limit(make_config, managers, tmp_path):
    from starlette.testclient import TestClient

    from taskweave_mcp import control

    cfg = make_config(max_attachment_bytes=16, max_total_attachment_bytes=16, max_attachments=1)
    m = managers(cfg)
    client = TestClient(control.create_control_app(tmp_path / "c.toml", cfg.jobs_dir, token=TOKEN),
                        base_url="http://127.0.0.1:8765")
    job_id = m.submit("x", wait_for_files=True)["job_id"]
    too_big = post_files(client, job_id, [item("a.txt", "text/plain", b"x" * 400_000)])
    assert too_big.status_code == 413
    over = post_files(client, job_id, [item("a.txt", "text/plain", b"y" * 17)])
    assert over.status_code == 422 and "limit" in over.json()["error"]


def test_the_control_center_can_cancel_a_waiting_job(center):
    m, client = center
    job_id = m.submit("x", wait_for_files=True)["job_id"]
    r = client.post(f"/api/jobs/{job_id}/cancel", content="{}", headers=HEADERS)
    assert r.status_code == 200 and r.json()["requested"] is True
    assert wait_for(lambda: status(m, job_id) == "cancelled", 10)


# ---------------------------------------------------------------- through MCP


def test_start_task_offers_wait_for_files(make_config, managers):
    import asyncio

    from taskweave_mcp.server import create_server

    m = managers(make_config())
    mcp = create_server(m)
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    schema = tools["start_task"].inputSchema["properties"]["wait_for_files"]
    assert schema.get("default") is False and schema.get("type") == "boolean"
    assert "wait_for_files" in tools["start_task"].description
    out = asyncio.run(mcp.call_tool("start_task", {"prompt": "Summarize my PDF.", "wait_for_files": True}))
    blocks = out[0] if isinstance(out, tuple) else out
    started = json.loads(blocks[0].text)
    assert started["status"] == "waiting_for_files"
    assert "control center" in started["next"] and "upload" in started["next"].lower()
