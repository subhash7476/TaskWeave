"""Export a job as one HTML file (control center): the server side (viewer.export_data and its route).

The server sends only the report and artifact texts, redacted like the stream's safe view; the page builds the file
(tests/test_viewer_page_script.py checks that builder)."""

import json

import pytest

from taskweave_mcp import control, settings, viewer
from taskweave_mcp.pathing import REPLY_ARTIFACTS_DIR

TOKEN = "t" * 43
JOB = "5" * 32
SECRET = "s3cr3t-value-for-export"
HEADERS = {"X-TaskWeave-Token": TOKEN}


@pytest.fixture
def setup(tmp_path, fake_bin, monkeypatch):
    monkeypatch.setenv("EXPORT_TEST_API_KEY", SECRET)  # a *_KEY value: redact() hides it
    conf = tmp_path / "conf" / "taskweave.toml"
    jobs = tmp_path / "jobs"
    d = jobs / JOB
    (d / REPLY_ARTIFACTS_DIR).mkdir(parents=True)
    (d / "metadata.json").write_text(json.dumps({
        "job_id": JOB, "status": "completed", "finished_at": "2026-11-17T10:00:00+00:00", "model": "claude-x",
        "cost_usd": 1.23, "folder": "client-a", "data_dirs": [str(tmp_path / "DATA-DIR-ONLY")]}), encoding="utf-8")
    (d / "prompt.txt").write_text("PROMPT-ONLY text the client never sees", encoding="utf-8")
    (d / "stderr.txt").write_text("STDERR-ONLY text", encoding="utf-8")
    (d / "report.txt").write_text(f"# Vendor review\n\nKey {SECRET} found in {tmp_path}.", encoding="utf-8")
    files = {"01.csv": ("prices.csv", "text/csv", f"vendor,price\nAcme,{SECRET}\n"),
             "02.mmd": ("flow.mmd", "text/plain", "flowchart TD\n  A --> B\n"),
             "03.md": ("notes.md", "text/markdown", "# Notes\n"),
             "04.svg": ("pic.svg", "image/svg+xml", "<svg><script>x()</script></svg>"),
             "05.html": ("page.html", "text/html", "<b>hi</b>"),
             "06.png": ("chart.png", "image/png", "\x89PNG")}
    entries = []
    for n, (stored, (name, media, text)) in enumerate(files.items()):
        (d / REPLY_ARTIFACTS_DIR / stored).write_text(text, encoding="utf-8")
        entries.append({"artifact_id": f"{n:x}" * 64 if n else "a" * 64, "filename": name, "media_type": media,
                        "kind": "data", "relative_path": f"{REPLY_ARTIFACTS_DIR}/{stored}"})
    entries.append({"artifact_id": "f" * 64, "filename": "x.txt", "media_type": "text/plain", "kind": "data",
                    "relative_path": f"{REPLY_ARTIFACTS_DIR}/../../prompt.txt"})
    entries.append({"artifact_id": "e" * 64, "filename": "report.txt", "media_type": "text/plain", "kind": "report",
                    "relative_path": "report.txt"})
    (d / "artifacts.json").write_text(json.dumps({"artifacts": entries}), encoding="utf-8")
    settings.write_profiles(conf, {"a": {"root": str(tmp_path), "workspace": "workspace", "jobs_dir": "jobs",
                                         "claude_bin": fake_bin}})
    return conf, jobs, tmp_path


@pytest.fixture
def client(setup):
    from starlette.testclient import TestClient

    return TestClient(control.create_control_app(setup[0], setup[1], token=TOKEN), base_url="http://127.0.0.1:8765")


def test_the_export_holds_the_redacted_report_and_artifacts_only(setup):
    data = viewer.export_data(setup[1] / JOB)
    assert set(data) == {"report", "report_truncated", "status", "finished_at", "artifacts"}
    assert data["report"].startswith("# Vendor review") and SECRET not in json.dumps(data)
    assert [(a["filename"], a["kind"]) for a in data["artifacts"]] == [
        ("prices.csv", "csv"), ("flow.mmd", "diagram"), ("notes.md", "markdown"), ("pic.svg", "source"),
        ("page.html", "source"), ("chart.png", "binary")]  # no report entry, no escaped path
    assert "text" not in data["artifacts"][-1] and data["artifacts"][-1]["size"] == 5


def test_the_export_never_carries_the_prompt_stderr_or_metadata(setup):
    text = json.dumps(viewer.export_data(setup[1] / JOB))
    # Markers that cannot occur in the temp path the report names (macOS temp paths start with /private/var).
    for private in ("PROMPT-ONLY", "STDERR-ONLY", "claude-x", "1.23", "client-a", "DATA-DIR-ONLY", "data_dirs"):
        assert private not in text, private


def test_the_route_is_token_guarded(client, setup):
    path = f"/api/jobs/{JOB}/export"
    assert client.get(path).status_code == 403
    assert client.get(path, headers={"X-TaskWeave-Token": "wrong"}).status_code == 403
    assert client.get(path, headers={**HEADERS, "Origin": "http://evil.example"}).status_code == 403
    assert client.get(path, headers={**HEADERS, "Host": "evil.example"}).status_code == 403
    r = client.get(path, headers=HEADERS)
    assert r.status_code == 200 and r.json()["artifacts"][0]["filename"] == "prices.csv"
    assert SECRET not in r.text


def test_unknown_and_malformed_jobs_are_refused(client):
    assert client.get(f"/api/jobs/{'9' * 32}/export", headers=HEADERS).status_code == 404
    assert client.get("/api/jobs/nope/export", headers=HEADERS).status_code == 400


def test_the_plain_viewer_has_no_export_route(setup):
    from starlette.testclient import TestClient

    plain = TestClient(viewer.create_viewer_app(setup[1]), base_url="http://127.0.0.1:8765")
    assert plain.get(f"/api/jobs/{JOB}/export").status_code == 404
