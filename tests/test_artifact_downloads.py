"""Control center artifact downloads: one file under its own name, or all of a job's artifacts as one zip.

Same guards as the control center's other token routes (token, Origin, Host); only files listed in the
job's manifest inside its reply-artifacts folder are served, and no response carries a host path."""

import io
import json
import zipfile

import pytest

from taskweave_mcp import control, settings, viewer
from taskweave_mcp.pathing import REPLY_ARTIFACTS_DIR

TOKEN = "t" * 43
JOB = "2" * 32
CSV_ID, PNG_ID, DUP_ID, ESCAPE_ID, REPORT_ID = ("a" * 64, "b" * 64, "c" * 64, "d" * 64, "e" * 64)
HEADERS = {"X-TaskWeave-Token": TOKEN}


@pytest.fixture
def setup(tmp_path, fake_bin):
    conf = tmp_path / "conf" / "taskweave.toml"
    jobs = tmp_path / "jobs"
    d = jobs / JOB
    (d / REPLY_ARTIFACTS_DIR).mkdir(parents=True)
    (d / "metadata.json").write_text(json.dumps({"job_id": JOB, "status": "completed"}), encoding="utf-8")
    (d / REPLY_ARTIFACTS_DIR / "01.csv").write_bytes(b"name,total\nalpha,1\n")
    (d / REPLY_ARTIFACTS_DIR / "02.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (d / REPLY_ARTIFACTS_DIR / "03.csv").write_bytes(b"other\n")
    (d / "report.txt").write_text("report", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    entries = [
        {"artifact_id": CSV_ID, "filename": "counts.csv", "kind": "data", "media_type": "text/csv",
         "relative_path": f"{REPLY_ARTIFACTS_DIR}/01.csv"},
        {"artifact_id": PNG_ID, "filename": "charts/rate é.png", "kind": "image", "media_type": "image/png",
         "relative_path": f"{REPLY_ARTIFACTS_DIR}/02.png"},
        {"artifact_id": DUP_ID, "filename": "counts.csv", "kind": "data", "media_type": "text/csv",
         "relative_path": f"{REPLY_ARTIFACTS_DIR}/03.csv"},
        {"artifact_id": ESCAPE_ID, "filename": "x.txt", "kind": "data", "media_type": "text/plain",
         "relative_path": f"{REPLY_ARTIFACTS_DIR}/../../secret.txt"},
        {"artifact_id": REPORT_ID, "filename": "report.txt", "kind": "report", "media_type": "text/plain",
         "relative_path": "report.txt"},
    ]
    (d / "artifacts.json").write_text(json.dumps({"artifacts": entries}), encoding="utf-8")
    settings.write_profiles(conf, {"a": {"root": str(tmp_path), "workspace": "workspace", "jobs_dir": "jobs",
                                         "claude_bin": fake_bin}})
    return conf, jobs


@pytest.fixture
def client(setup):
    from starlette.testclient import TestClient

    return TestClient(control.create_control_app(setup[0], setup[1], token=TOKEN), base_url="http://127.0.0.1:8765")


def one(job=JOB, artifact=CSV_ID):
    return f"/api/jobs/{job}/artifacts/{artifact}/download"


def test_one_artifact_downloads_under_its_own_name(client):
    r = client.get(one(), headers=HEADERS)
    assert r.status_code == 200 and r.content == b"name,total\nalpha,1\n"
    assert r.headers["content-type"] == "application/octet-stream"  # never rendered
    assert r.headers["content-disposition"] == "attachment; filename=\"counts.csv\"; filename*=UTF-8''counts.csv"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'none'" in r.headers["content-security-policy"]


def test_binary_artifacts_download_with_the_last_part_of_their_name(client):
    r = client.get(one(artifact=PNG_ID), headers=HEADERS)
    assert r.status_code == 200 and r.content.startswith(b"\x89PNG")
    assert r.headers["content-disposition"] == (
        "attachment; filename=\"rate _.png\"; filename*=UTF-8''rate%20%C3%A9.png")


@pytest.mark.parametrize("path", [one(), f"/api/jobs/{JOB}/artifacts.zip"])
def test_the_token_origin_and_host_guards_apply(client, path):
    assert client.get(path).status_code == 403
    assert client.get(path, headers={"X-TaskWeave-Token": "wrong"}).status_code == 403
    assert client.get(path, headers={**HEADERS, "Origin": "http://evil.example"}).status_code == 403
    assert client.get(path, headers={**HEADERS, "Host": "evil.example"}).status_code == 403
    assert client.get(path, headers={**HEADERS, "Origin": "http://127.0.0.1:8765"}).status_code == 200


def test_escapes_reports_unknown_and_malformed_ids_are_refused(client, setup):
    assert client.get(one(artifact=ESCAPE_ID), headers=HEADERS).status_code == 404
    assert client.get(one(artifact=REPORT_ID), headers=HEADERS).status_code == 404
    assert client.get(one(artifact="f" * 64), headers=HEADERS).status_code == 404
    assert client.get(one(artifact="x"), headers=HEADERS).status_code == 400
    assert client.get(one(job="9" * 32), headers=HEADERS).status_code == 404
    assert client.get(one(job="..%2f..%2fx"), headers=HEADERS).status_code in (400, 404)
    for r in (client.get(one(artifact=ESCAPE_ID), headers=HEADERS), client.get(one(job="9" * 32), headers=HEADERS)):
        assert str(setup[1]) not in r.text and "secret" not in r.text


def test_download_all_is_one_zip_of_file_names_only(client, setup):
    r = client.get(f"/api/jobs/{JOB}/artifacts.zip", headers=HEADERS)
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert r.headers["content-disposition"].startswith('attachment; filename="taskweave-22222222-artifacts.zip"')
    with zipfile.ZipFile(io.BytesIO(r.content)) as archive:
        names = archive.namelist()
        assert names == ["counts.csv", "rate é.png", "counts (2).csv"]  # no folders, report or escape
        assert archive.read("counts (2).csv") == b"other\n"
    assert str(setup[1]).encode() not in r.content


def test_download_all_of_a_job_without_artifacts_is_not_found(client, setup):
    (setup[1] / JOB / "artifacts.json").write_text(json.dumps({"artifacts": []}), encoding="utf-8")
    assert client.get(f"/api/jobs/{JOB}/artifacts.zip", headers=HEADERS).status_code == 404


def test_download_all_refuses_a_job_over_the_size_limit(setup):
    with pytest.raises(ValueError):
        viewer.artifacts_zip(setup[1] / JOB, limit=10)


def test_the_plain_viewer_has_no_download_routes(setup):
    from starlette.testclient import TestClient

    plain = TestClient(viewer.create_viewer_app(setup[1]), base_url="http://127.0.0.1:8765")
    assert plain.get(one()).status_code == 404
    assert plain.get(f"/api/jobs/{JOB}/artifacts.zip").status_code == 404


@pytest.mark.parametrize("name, safe", [
    ("a/b/c.txt", "c.txt"), ("..\\..\\x.csv", "x.csv"), ('q"u;o:te.md', "quote.md"), ("\x00\x1f", "file"),
    ("  .hidden. ", "hidden"),
])
def test_download_names_are_reduced_to_a_safe_last_part(name, safe):
    assert viewer.download_name(name) == safe
