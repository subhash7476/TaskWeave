import json

import pytest

from taskweave_mcp import viewer

PROTO_ID = "a" * 32
BRIDGE_ID = "b" * 32
THREAD_ID = "f" * 32
TURN1_ID = "1" * 32
TURN2_ID = "2" * 32
ENVELOPE = {"type": "result", "result": "# Report\n\nAll **good**.", "session_id": "s1",
            "modelUsage": {"m": {"costUSD": 0.25}}}


@pytest.fixture
def jobs_dir(tmp_path):
    d = tmp_path / "jobs"
    p = d / PROTO_ID  # original prototype layout: job.json + JSON stdout
    p.mkdir(parents=True)
    (p / "prompt.txt").write_text(
        "Preamble\n\nUSER TASK:\nAudit the docs folder\n\nMANDATORY BOUNDARIES:\n- x",
        encoding="utf-8",
    )
    (p / "stdout.txt").write_text(json.dumps(ENVELOPE), encoding="utf-8")
    (p / "stderr.txt").write_text("", encoding="utf-8")
    (p / "job.json").write_text(json.dumps({
        "job_id": PROTO_ID, "status": "completed", "created_at": "2026-01-02T10:00:00+00:00",
        "started_at": "2026-01-02T10:00:01+00:00", "finished_at": "2026-01-02T10:01:01+00:00",
        "return_code": 0, "models_used": ["m"], "model_usage": {"m": {"costUSD": 0.25}}}), encoding="utf-8")
    b = d / BRIDGE_ID  # bridge layout: metadata.json + report.txt, raw (non-JSON) partial stdout
    b.mkdir()
    (b / "prompt.txt").write_text("Plain prompt line\nsecond line", encoding="utf-8")
    (b / "stdout.txt").write_text("partial output", encoding="utf-8")
    (b / "report.txt").write_text("partial output", encoding="utf-8")
    (b / "metadata.json").write_text(json.dumps({
        "job_id": BRIDGE_ID, "status": "timed_out", "reason": "timeout",
        "created_at": "2026-01-03T10:00:00+00:00"}), encoding="utf-8")
    (d / "not-a-job").mkdir()
    (d / ("c" * 32)).mkdir()  # job-shaped dir with no files at all
    for job_id, turn, prompt, report in (
        (TURN1_ID, 1, "First question about the API", "First answer"),
        (TURN2_ID, 2, "Follow-up on rate limits", "Second answer"),
    ):
        t = d / job_id
        t.mkdir()
        (t / "prompt.txt").write_text(prompt, encoding="utf-8")
        (t / "stdout.txt").write_text(json.dumps(dict(ENVELOPE, result=report, total_cost_usd=0.25)), encoding="utf-8")
        (t / "stderr.txt").write_text("", encoding="utf-8")
        (t / "report.txt").write_text(report, encoding="utf-8")
        (t / "metadata.json").write_text(json.dumps({
            "job_id": job_id, "thread_id": THREAD_ID, "turn": turn,
            "status": "completed" if turn == 1 else "running",
            "created_at": f"2026-01-0{3 + turn}T10:00:00+00:00"}), encoding="utf-8")
    (d / TURN2_ID / "attachments.json").write_text(json.dumps({"job_id": TURN2_ID, "attachments": [
        {"filename": "limits.csv", "media_type": "text/csv", "size_bytes": 42, "stored_name": "x.csv"}]}),
        encoding="utf-8")
    (d / TURN2_ID / "artifacts.json").write_text(json.dumps({"job_id": TURN2_ID, "artifacts": [
        {"filename": "report.txt", "kind": "report", "media_type": "text/plain", "size_bytes": 13,
         "relative_path": "report.txt"},
        {"filename": "artifacts/charts/rate.png", "kind": "image", "media_type": "image/png",
         "size_bytes": 2048, "relative_path": "artifacts/charts/rate.png"}]}), encoding="utf-8")
    return d


@pytest.fixture
def client(jobs_dir):
    from starlette.testclient import TestClient

    return TestClient(viewer.create_viewer_app(jobs_dir), base_url="http://127.0.0.1:8765")


def test_page_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "TaskWeave Session Viewer" in r.text
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "script-src 'self';" in csp and "'unsafe-inline'; connect" not in csp
    assert '"mode": "viewer"' in r.text.split('id="taskweave-boot"', 1)[1][:40]


def test_page_script_served_with_the_same_guards(client):
    r = client.get("/page.js")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript")
    assert "const BOOT" in r.text and r.headers["cache-control"] == "no-store"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert client.get("/page.js", headers={"host": "evil.example"}).status_code == 403


def test_list_both_layouts_sorted_newest_first(client):
    data = client.get("/api/jobs").json()
    ids = [j["job_id"] for j in data["jobs"]]
    assert ids.index(BRIDGE_ID) < ids.index(PROTO_ID)  # newest created_at first
    assert "not-a-job" not in ids
    proto = next(j for j in data["jobs"] if j["job_id"] == PROTO_ID)
    assert proto["preview"] == "Audit the docs folder"
    assert proto["cost_usd"] == 0.25 and proto["models"] == ["m"]
    bridge = next(j for j in data["jobs"] if j["job_id"] == BRIDGE_ID)
    assert bridge["status"] == "timed_out" and bridge["preview"] == "Plain prompt line"


def test_detail_extracts_report_from_envelope(client):
    d = client.get(f"/api/jobs/{PROTO_ID}").json()
    assert d["report"] == ENVELOPE["result"] and d["envelope_ok"] is True
    assert set(d["files"]) >= {"prompt.txt", "stdout.txt", "stderr.txt", "job.json"}
    assert "Audit the docs folder" in d["prompt"]


def test_detail_falls_back_to_raw_output(client):
    d = client.get(f"/api/jobs/{BRIDGE_ID}").json()
    assert d["report"] == "partial output" and d["envelope_ok"] is False
    assert "metadata.json" in d["files"]


def test_job_with_no_files_does_not_crash(client):
    d = client.get(f"/api/jobs/{'c' * 32}").json()
    assert d["summary"]["status"] == "unknown" and d["report"] == ""


def test_search_covers_file_contents(client):
    assert [j["job_id"] for j in client.get("/api/jobs", params={"q": "all **good**"}).json()["jobs"]] == [PROTO_ID]
    assert [j["job_id"] for j in client.get("/api/jobs", params={"q": "PARTIAL output"}).json()["jobs"]] == [BRIDGE_ID]
    assert client.get("/api/jobs", params={"q": "nothing-matches-this"}).json()["count"] == 0


@pytest.mark.parametrize("bad", ["..", "%2e%2e", "..%2f..%2fetc", "A" * 32, "a" * 31, "a" * 33, "not-a-job", "g" * 32])
def test_invalid_ids_rejected(client, bad):
    r = client.get(f"/api/jobs/{bad}")
    assert r.status_code in (400, 404)
    assert "root" not in r.text


def test_valid_but_missing_id_is_404(client):
    assert client.get(f"/api/jobs/{'d' * 32}").status_code == 404


def test_read_only_methods(client):
    for method in ("post", "put", "delete", "patch"):
        assert getattr(client, method)(f"/api/jobs/{PROTO_ID}").status_code == 405


@pytest.mark.parametrize("host", ["evil.example.com", "127.0.0.1.evil.com", "10.0.0.5:8765"])
def test_foreign_host_header_rejected(client, host):
    assert client.get("/api/jobs", headers={"host": host}).status_code == 403
    assert client.get("/", headers={"host": host}).status_code == 403


@pytest.mark.parametrize("host", ["localhost", "localhost:9999", "127.0.0.1:8765", "[::1]:8765"])
def test_local_host_headers_allowed(client, host):
    assert client.get("/api/jobs", headers={"host": host}).status_code == 200


def test_large_file_is_truncated(jobs_dir, client):
    (jobs_dir / PROTO_ID / "stderr.txt").write_text("e" * (viewer.MAX_FILE_BYTES + 500), encoding="utf-8")
    f = client.get(f"/api/jobs/{PROTO_ID}").json()["files"]["stderr.txt"]
    assert f["truncated"] is True and len(f["text"]) == viewer.MAX_FILE_BYTES


def test_threads_group_turns_and_keep_legacy_jobs_separate(client):
    data = client.get("/api/threads").json()
    by_id = {t["thread_id"]: t for t in data["threads"]}
    order = [t["thread_id"] for t in data["threads"]]
    assert order.index(THREAD_ID) < order.index(BRIDGE_ID) < order.index(PROTO_ID)  # newest activity first
    t = by_id[THREAD_ID]
    assert t["grouped"] is True and t["turns"] == 2 and t["job_ids"] == [TURN1_ID, TURN2_ID]
    assert t["title"] == "First question about the API" and t["latest_preview"] == "Follow-up on rate limits"
    assert t["status"] == "running" and t["cost_usd"] == 0.5
    # jobs without a thread_id are single-turn threads keyed by their job id
    assert by_id[PROTO_ID]["grouped"] is False and by_id[PROTO_ID]["turns"] == 1
    assert by_id[BRIDGE_ID]["job_ids"] == [BRIDGE_ID]
    assert data["count"] == 4  # proto, bridge, the empty job dir, and the two-turn thread


def test_thread_detail_orders_turns_and_lists_files(client):
    d = client.get(f"/api/threads/{THREAD_ID}").json()
    assert d["focus_job"] is None
    assert [t["summary"]["job_id"] for t in d["turns"]] == [TURN1_ID, TURN2_ID]
    first, second = d["turns"]
    assert first["user_task"] == "First question about the API" and first["report"] == "First answer"
    assert second["summary"]["turn"] == 2 and second["report"] == "Second answer"
    assert second["attachments"] == [
        {"artifact_id": None, "filename": "limits.csv", "media_type": "text/csv", "size_bytes": 42, "kind": ""}]
    # the report itself is not repeated as an artifact, and no storage paths are exposed
    assert [a["filename"] for a in second["artifacts"]] == ["rate.png"]
    assert "relative_path" not in json.dumps(d) and "stored_name" not in json.dumps(d)


def test_thread_detail_resolves_a_job_id_to_its_thread(client):
    d = client.get(f"/api/threads/{TURN2_ID}").json()
    assert d["thread"]["thread_id"] == THREAD_ID and d["focus_job"] == TURN2_ID
    assert len(d["turns"]) == 2
    legacy = client.get(f"/api/threads/{PROTO_ID}").json()
    assert legacy["thread"]["thread_id"] == PROTO_ID and legacy["turns"][0]["user_task"] == "Audit the docs folder"


def test_thread_search_matches_any_turn(client):
    hits = client.get("/api/threads", params={"q": "rate limits"}).json()["threads"]
    assert [t["thread_id"] for t in hits] == [THREAD_ID]
    assert client.get("/api/threads", params={"q": "nothing-matches-this"}).json()["count"] == 0


@pytest.mark.parametrize("bad", ["..", "%2e%2e", "A" * 32, "a" * 31, "g" * 32])
def test_invalid_thread_ids_rejected(client, bad):
    assert client.get(f"/api/threads/{bad}").status_code in (400, 404)


def test_unknown_thread_is_404(client):
    assert client.get(f"/api/threads/{'d' * 32}").status_code == 404


def test_malformed_manifests_are_ignored(jobs_dir, client):
    (jobs_dir / TURN2_ID / "attachments.json").write_text("{not json", encoding="utf-8")
    (jobs_dir / TURN2_ID / "artifacts.json").write_text(json.dumps({"artifacts": "nope"}), encoding="utf-8")
    second = client.get(f"/api/threads/{THREAD_ID}").json()["turns"][1]
    assert second["attachments"] == [] and second["artifacts"] == []


ART_MD, ART_PNG, ART_ESCAPE = "a" * 64, "b" * 64, "c" * 64


@pytest.fixture
def artifact_job(jobs_dir):
    d = jobs_dir / TURN1_ID
    (d / "artifacts").mkdir()
    (d / "artifacts" / "notes.md").write_bytes(b"# Notes\n- one\n")
    (d / "artifacts" / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (jobs_dir / "secret.txt").write_text("outside the job", encoding="utf-8")
    (d / "report.txt").write_text("Done. [Artifact saved: notes.md (14 bytes). ...]", encoding="utf-8")
    entries = [
        {"artifact_id": ART_MD, "filename": "artifacts/notes.md", "relative_path": "artifacts/notes.md",
         "media_type": "text/markdown", "kind": "other", "size_bytes": 14},
        {"artifact_id": ART_PNG, "filename": "artifacts/chart.png", "relative_path": "artifacts/chart.png",
         "media_type": "image/png", "kind": "image", "size_bytes": 8},
        {"artifact_id": ART_ESCAPE, "filename": "artifacts/x.txt", "relative_path": "artifacts/../../secret.txt",
         "media_type": "text/plain", "kind": "other", "size_bytes": 15},
    ]
    (d / "artifacts.json").write_text(json.dumps({"artifacts": entries}), encoding="utf-8")
    return d


def test_text_artifact_content_is_served(client, artifact_job):
    r = client.get(f"/api/jobs/{TURN1_ID}/artifacts/{ART_MD}")
    assert r.status_code == 200 and "default-src 'none'" in r.headers["content-security-policy"]
    body = r.json()
    assert body["text"] == "# Notes\n- one\n" and body["filename"] == "notes.md" and body["truncated"] is False
    turn = client.get(f"/api/threads/{THREAD_ID}").json()["turns"][0]
    assert [a["artifact_id"] for a in turn["artifacts"]] == [ART_MD, ART_PNG, ART_ESCAPE]


def test_artifact_endpoint_refuses_binary_escapes_and_bad_ids(client, artifact_job):
    assert client.get(f"/api/jobs/{TURN1_ID}/artifacts/{ART_PNG}").status_code == 415
    escaped = client.get(f"/api/jobs/{TURN1_ID}/artifacts/{ART_ESCAPE}")
    assert escaped.status_code == 404 and "outside the job" not in escaped.text
    assert client.get(f"/api/jobs/{TURN1_ID}/artifacts/{'d' * 64}").status_code == 404
    assert client.get(f"/api/jobs/{TURN1_ID}/artifacts/{'A' * 64}").status_code == 400
    assert client.get(f"/api/jobs/{'e' * 32}/artifacts/{ART_MD}").status_code == 404


def test_detail_prefers_the_finalized_report(client, artifact_job):
    turn = client.get(f"/api/jobs/{TURN1_ID}").json()
    assert turn["report"].startswith("Done. [Artifact saved: notes.md") and turn["envelope_ok"] is True


def test_viewer_never_writes(jobs_dir, client):
    before = sorted((p.relative_to(jobs_dir), p.stat().st_mtime_ns) for p in jobs_dir.rglob("*"))
    client.get("/api/jobs")
    client.get(f"/api/jobs/{PROTO_ID}")
    client.get("/api/threads", params={"q": "x"})
    client.get(f"/api/threads/{THREAD_ID}")
    after = sorted((p.relative_to(jobs_dir), p.stat().st_mtime_ns) for p in jobs_dir.rglob("*"))
    assert before == after


def test_missing_jobs_dir_exits(tmp_path, capsys):
    assert viewer.main(["--jobs-dir", str(tmp_path / "nope"), "--no-open"]) == 2


def test_prompt_preview_helpers():
    assert viewer.prompt_preview("a\n\nUSER TASK:\n\n  hello world  \nmore") == "hello world"
    assert viewer.prompt_preview("x" * 300).endswith("…") and len(viewer.prompt_preview("x" * 300)) == 160
    assert viewer.prompt_preview("") == ""
    assert viewer.user_task("a\n\nUSER TASK:\nline one\nline two\n\nMANDATORY BOUNDARIES:\n- x") == "line one\nline two"
    assert viewer.user_task("plain request") == "plain request"
