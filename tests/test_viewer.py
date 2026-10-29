import json

import pytest

from claude_research_bridge import viewer

PROTO_ID = "a" * 32
BRIDGE_ID = "b" * 32
ENVELOPE = {"type": "result", "result": "# Report\n\nAll **good**.", "session_id": "s1",
            "modelUsage": {"m": {"costUSD": 0.25}}}


@pytest.fixture
def jobs_dir(tmp_path):
    d = tmp_path / "jobs"
    p = d / PROTO_ID  # original prototype layout: job.json + JSON stdout
    p.mkdir(parents=True)
    (p / "prompt.txt").write_text("Preamble\n\nUSER TASK:\nAudit the docs folder\n\nMANDATORY BOUNDARIES:\n- x", encoding="utf-8")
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
    return d


@pytest.fixture
def client(jobs_dir):
    from starlette.testclient import TestClient

    return TestClient(viewer.create_viewer_app(jobs_dir), base_url="http://127.0.0.1:8765")


def test_page_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "TaskWeave Job Viewer" in r.text
    assert "default-src 'none'" in r.headers["content-security-policy"]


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


def test_viewer_never_writes(jobs_dir, client):
    before = sorted((p.relative_to(jobs_dir), p.stat().st_mtime_ns) for p in jobs_dir.rglob("*"))
    client.get("/api/jobs")
    client.get(f"/api/jobs/{PROTO_ID}")
    after = sorted((p.relative_to(jobs_dir), p.stat().st_mtime_ns) for p in jobs_dir.rglob("*"))
    assert before == after


def test_missing_jobs_dir_exits(tmp_path, capsys):
    assert viewer.main(["--jobs-dir", str(tmp_path / "nope"), "--no-open"]) == 2


def test_prompt_preview_helpers():
    assert viewer.prompt_preview("a\n\nUSER TASK:\n\n  hello world  \nmore") == "hello world"
    assert viewer.prompt_preview("x" * 300).endswith("…") and len(viewer.prompt_preview("x" * 300)) == 160
    assert viewer.prompt_preview("") == ""
