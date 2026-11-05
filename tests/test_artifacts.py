import base64
import hashlib
import json
import os
from pathlib import Path

import pytest
from conftest import wait_for

from taskweave_mcp.artifacts import ArtifactError, ArtifactStore
from taskweave_mcp.jobs import JobManager

PNG = b"\x89PNG\r\n\x1a\n" + b"fake-png-data"


def make_job_dir(tmp_path: Path, name: str = "a" * 32) -> Path:
    job = tmp_path / name
    job.mkdir()
    (job / "report.txt").write_text("# Report\n\nAll good.\n", encoding="utf-8")
    (job / "artifacts").mkdir()
    (job / "artifacts" / "plot.png").write_bytes(PNG)
    (job / "artifacts" / "notes.md").write_text("# Notes\n\nText artifact.\n", encoding="utf-8")
    return job


def test_manifest_ids_hashes_and_retrieval(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    listed = store.finalize(job, provider="claude", job_status="completed")
    assert len(listed) == 3
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    assert manifest["job_id"] == job.name
    assert manifest["provider"] == "claude"
    entries = {a["filename"]: a for a in manifest["artifacts"]}
    assert set(entries) == {"report.txt", "artifacts/plot.png", "artifacts/notes.md"}
    for artifact in entries.values():
        assert len(artifact["artifact_id"]) == 64
        assert len(artifact["sha256"]) == 64
        assert artifact["status"] == "complete"
        assert "relative_path" not in store._public(artifact)
    assert entries["report.txt"]["kind"] == "report"
    assert entries["report.txt"]["media_type"] == "text/plain"
    assert entries["artifacts/plot.png"]["media_type"] == "image/png"
    assert entries["artifacts/plot.png"]["sha256"] == hashlib.sha256(PNG).hexdigest()

    # IDs must be stable across rescans.
    first_ids = {a["filename"]: a["artifact_id"] for a in listed}
    again = store.finalize(job, provider="claude", job_status="completed")
    assert {a["filename"]: a["artifact_id"] for a in again} == first_ids

    listing = store.list_artifacts(
        job, provider="claude", job_status="completed", reason=None
    )
    assert listing["count"] == 3
    assert all("relative_path" not in a for a in listing["artifacts"])
    report = store.get_artifact(
        job, entries["report.txt"]["artifact_id"],
        provider="claude", job_status="completed", reason=None,
    )
    assert report["encoding"] == "text"
    assert "All good" in report["content"]

    png = store.get_artifact(
        job, entries["artifacts/plot.png"]["artifact_id"],
        provider="claude", job_status="completed", reason=None,
    )
    assert png["encoding"] == "base64"
    assert base64.b64decode(png["content"]) == PNG

    md = store.get_artifact(
        job, entries["artifacts/notes.md"]["artifact_id"],
        encoding="text", provider="claude", job_status="completed", reason=None,
    )
    assert "Text artifact" in md["content"]


def test_reply_artifacts_are_listed_under_the_name_the_provider_gave(make_config, tmp_path):
    store = ArtifactStore(make_config())
    job = tmp_path / ("b" * 32)
    (job / "reply-artifacts").mkdir(parents=True)
    (job / "report.txt").write_text("done\n", encoding="utf-8")
    (job / "reply-artifacts" / "01.csv").write_bytes(b"a,b\n1,2\n")
    (job / "reply-artifacts" / "02.md").write_text("# Notes\n", encoding="utf-8")
    listed = store.finalize(job, provider="claude", job_status="completed",
                            names={"01.csv": "summary.csv"})
    by_name = {a["filename"]: a for a in listed}
    assert set(by_name) == {"report.txt", "summary.csv", "reply-artifacts/02.md"}
    assert by_name["summary.csv"]["stored_as"] == "reply-artifacts/01.csv"
    assert by_name["summary.csv"]["media_type"] == "text/csv"
    fetched = store.get_artifact(job, by_name["summary.csv"]["artifact_id"],
                                 provider="claude", job_status="completed", reason=None)
    assert fetched["content"] == "a,b\n1,2\n"


def test_text_artifact_redaction_and_html_untrusted(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    (job / "report.txt").write_text("MY_TOKEN=abcdefgh12345\n", encoding="utf-8")
    (job / "artifacts" / "page.html").write_text(
        "<script>alert('x')</script>", encoding="utf-8"
    )
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    by_name = {a["filename"]: a for a in manifest["artifacts"]}
    report = store.get_artifact(
        job, by_name["report.txt"]["artifact_id"],
        provider="claude", job_status="completed", reason=None,
    )
    assert "abcdefgh12345" not in report["content"]
    assert "[REDACTED]" in report["content"]
    page = store.get_artifact(
        job, by_name["artifacts/page.html"]["artifact_id"],
        provider="claude", job_status="completed", reason=None,
    )
    assert page["untrusted"] is True
    assert page["artifact"]["media_type"] == "text/html"


def test_partial_and_unknown_artifact_status(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    failed = make_job_dir(tmp_path, "b" * 32)
    store.finalize(failed, provider="claude", job_status="failed", reason="nonzero_exit")
    manifest = json.loads((failed / "artifacts.json").read_text(encoding="utf-8"))
    assert {a["status"] for a in manifest["artifacts"]} == {"partial"}
    unknown = make_job_dir(tmp_path, "c" * 32)
    store.finalize(unknown, provider="claude", job_status="failed", reason="server_restarted")
    manifest = json.loads((unknown / "artifacts.json").read_text(encoding="utf-8"))
    assert {a["status"] for a in manifest["artifacts"]} == {"unknown"}


def test_large_artifact_is_not_inlined(make_config, tmp_path):
    cfg = make_config(max_inline_artifact_bytes=8)
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    entry = next(a for a in manifest["artifacts"] if a["filename"] == "artifacts/plot.png")
    result = store.get_artifact(
        job, entry["artifact_id"], encoding="text",
        provider="claude", job_status="completed", reason=None,
    )
    assert result["too_large"] is True
    assert result["content"] is None


def test_artifact_limits_are_reported(make_config, tmp_path):
    cfg = make_config(max_artifacts=1)
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    assert len(manifest["artifacts"]) == 1
    assert manifest["omitted"] >= 1
    assert manifest["limit_exceeded"] is True


def test_missing_artifact_and_invalid_id(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    entry = manifest["artifacts"][1]
    Path(job / entry["relative_path"]).unlink()
    with pytest.raises(ArtifactError, match="missing"):
        store.get_artifact(
            job, entry["artifact_id"],
            provider="claude", job_status="completed", reason=None,
        )
    with pytest.raises(ArtifactError, match="Invalid artifact ID"):
        store.get_artifact(
            job, "../x", provider="claude", job_status="completed", reason=None,
        )


def test_changed_artifact_is_rejected(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    entry = next(a for a in manifest["artifacts"] if a["filename"] == "artifacts/plot.png")
    (job / "artifacts" / "plot.png").write_bytes(PNG + b"changed")
    with pytest.raises(ArtifactError, match="changed"):
        store.get_artifact(
            job, entry["artifact_id"],
            provider="claude", job_status="completed", reason=None,
        )


def test_manifest_path_traversal_is_rejected(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    entry = manifest["artifacts"][0]
    entry["relative_path"] = "../outside.txt"
    (job / "artifacts.json").write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "outside.txt").write_text("outside", encoding="utf-8")
    with pytest.raises(ArtifactError, match="outside the job directory"):
        store.get_artifact(
            job, entry["artifact_id"],
            provider="claude", job_status="completed", reason=None,
        )


def test_old_job_without_manifest_gets_synthetic_report(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = tmp_path / ("d" * 32)
    job.mkdir()
    (job / "report.txt").write_text("legacy report", encoding="utf-8")
    listing = store.list_artifacts(
        job, provider="claude", job_status="completed", reason=None
    )
    assert listing["count"] == 1
    assert listing["artifacts"][0]["kind"] == "report"
    assert not (job / "artifacts.json").exists()
    result = store.get_artifact(
        job, listing["artifacts"][0]["artifact_id"],
        provider="claude", job_status="completed", reason=None,
    )
    assert result["content"] == "legacy report"


def test_timed_out_report_artifact_is_partial(make_config, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    cfg = make_config(job_timeout_seconds=1)
    m = JobManager(cfg, poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        assert wait_for(lambda: m.get_status(job_id)["status"] == "timed_out", 30)
        listing = m.list_artifacts(job_id)
        assert listing["artifacts"]
        assert {a["status"] for a in listing["artifacts"]} == {"partial"}
    finally:
        m.close()


def test_cancelled_report_artifact_is_partial(make_config, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    m = JobManager(make_config(), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        assert wait_for(lambda: m.get_status(job_id)["status"] == "running", 20)
        assert m.cancel(job_id)["status"] == "cancelled"
        listing = m.list_artifacts(job_id)
        assert listing["artifacts"]
        assert {a["status"] for a in listing["artifacts"]} == {"partial"}
    finally:
        m.close()


def test_job_result_includes_artifact_summary(make_config, tmp_path):
    m = JobManager(make_config(), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        assert wait_for(lambda: m.get_status(job_id)["status"] == "completed", 30)
        result = m.get_result(job_id)
        assert result["artifacts_directory"] == f"job:{job_id}"
        assert result["artifacts"]
        assert result["artifacts"][0]["kind"] == "report"
        listing = m.list_artifacts(job_id)
        artifact = listing["artifacts"][0]
        content = m.get_artifact(job_id, artifact["artifact_id"])
        assert content["encoding"] == "text"
        assert "BRIDGE_JOB_OK" in content["content"]
    finally:
        m.close()


def _make_junction(link: Path, target: Path) -> bool:
    import subprocess

    if os.name != "nt":
        return False
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
    )
    return result.returncode == 0 and link.exists()


def test_junctioned_artifacts_directory_is_rejected(make_config, tmp_path, monkeypatch):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    outside = tmp_path / "outside-artifacts"
    outside.mkdir()
    (outside / "secret.txt").write_text("never read", encoding="utf-8")
    (job / "artifacts" / "plot.png").unlink()
    (job / "artifacts" / "notes.md").unlink()
    (job / "artifacts").rmdir()
    if not _make_junction(job / "artifacts", outside):
        if os.name != "nt":
            pytest.skip("junction creation is not available in this environment")
        pytest.skip("junction creation is not available in this environment")

    hashed = []
    from taskweave_mcp import artifacts as artifacts_module

    real_hash = artifacts_module._hash_file
    monkeypatch.setattr(
        artifacts_module, "_hash_file", lambda p: hashed.append(p) or real_hash(p)
    )
    with pytest.raises(ArtifactError, match="symlink or junction"):
        store.finalize(job, provider="claude", job_status="completed")
    assert hashed == []
    assert (outside / "secret.txt").read_text(encoding="utf-8") == "never read"


def test_junctioned_artifact_subdirectory_is_not_followed(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    outside = tmp_path / "outside-subdir"
    outside.mkdir()
    (outside / "secret.txt").write_text("never read", encoding="utf-8")
    if not _make_junction(job / "artifacts" / "linked", outside):
        pytest.skip("junction creation is not available in this environment")
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    names = {a["filename"] for a in manifest["artifacts"]}
    assert not any("secret" in name for name in names)
    assert all(not a["sha256"] for a in manifest["artifacts"] if "linked" in a["filename"])
    assert manifest["omitted"] >= 1
    assert manifest["limit_exceeded"] is True


def test_symlinked_report_is_not_scanned(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    outside = tmp_path / "outside-report.txt"
    outside.write_text("outside report", encoding="utf-8")
    (job / "report.txt").unlink()
    try:
        os.symlink(outside, job / "report.txt")
    except OSError as exc:
        pytest.skip(f"file symlink creation is not permitted: {exc}")
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    assert all(a["filename"] != "report.txt" for a in manifest["artifacts"])


def test_symlinked_artifact_cannot_be_retrieved(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    outside = tmp_path / "outside-artifact.txt"
    outside.write_text("outside artifact", encoding="utf-8")
    link = job / "artifacts" / "linked.txt"
    try:
        os.symlink(outside, link)
    except OSError as exc:
        pytest.skip(f"file symlink creation is not permitted: {exc}")

    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    assert all(a["filename"] != "artifacts/linked.txt" for a in manifest["artifacts"])

    # Even a tampered manifest entry must not turn the symlink into a normal
    # job-local artifact.
    data = outside.read_bytes()
    entry = {
        "artifact_id": "f" * 64,
        "job_id": job.name,
        "provider": "claude",
        "filename": "artifacts/linked.txt",
        "media_type": "text/plain",
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "kind": "other",
        "created_at": "2026-01-01T00:00:00+00:00",
        "status": "complete",
        "relative_path": "artifacts/linked.txt",
    }
    manifest["artifacts"].append(entry)
    (job / "artifacts.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ArtifactError, match="symlink or junction"):
        store.get_artifact(
            job, "f" * 64, provider="claude", job_status="completed", reason=None
        )


def test_inline_response_budget_covers_base64_expansion(make_config, tmp_path):
    cfg = make_config(max_inline_artifact_bytes=1000, max_inline_artifact_response_bytes=1000)
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    (job / "artifacts" / "plot.png").write_bytes(PNG + b"x" * 700)
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    entry = next(a for a in manifest["artifacts"] if a["filename"] == "artifacts/plot.png")
    assert entry["size_bytes"] < 1000
    result = store.get_artifact(
        job, entry["artifact_id"], provider="claude", job_status="completed", reason=None
    )
    assert result["too_large"] is True
    assert result["content"] is None
    assert "response budget" in result["message"]


def test_inline_response_budget_covers_metadata_overhead(make_config, tmp_path):
    cfg = make_config(max_inline_artifact_bytes=10_000, max_inline_artifact_response_bytes=600)
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    (job / "artifacts" / "notes.md").write_text("y" * 300, encoding="utf-8")
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    entry = next(a for a in manifest["artifacts"] if a["filename"] == "artifacts/notes.md")
    result = store.get_artifact(
        job, entry["artifact_id"], provider="claude", job_status="completed", reason=None
    )
    assert result["too_large"] is True
    assert result["content"] is None


def test_raw_limit_boundary(make_config, tmp_path):
    cfg = make_config(max_inline_artifact_bytes=8, max_inline_artifact_response_bytes=100_000)
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    (job / "artifacts" / "exact.txt").write_text("12345678", encoding="utf-8")
    (job / "artifacts" / "over.txt").write_text("123456789", encoding="utf-8")
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    by_name = {a["filename"]: a for a in manifest["artifacts"]}
    exact = store.get_artifact(
        job, by_name["artifacts/exact.txt"]["artifact_id"],
        provider="claude", job_status="completed", reason=None,
    )
    assert exact["too_large"] is False and exact["content"] == "12345678"
    over = store.get_artifact(
        job, by_name["artifacts/over.txt"]["artifact_id"],
        provider="claude", job_status="completed", reason=None,
    )
    assert over["too_large"] is True and over["content"] is None


def test_html_svg_are_plain_text_only(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    (job / "artifacts" / "page.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    (job / "artifacts" / "image.svg").write_text("<svg onload='x()'></svg>", encoding="utf-8")
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    by_name = {a["filename"]: a for a in manifest["artifacts"]}
    for name in ("artifacts/page.html", "artifacts/image.svg"):
        result = store.get_artifact(
            job, by_name[name]["artifact_id"],
            provider="claude", job_status="completed", reason=None,
        )
        assert result["encoding"] == "text"
        assert result["untrusted"] is True
        assert result["trusted_renderable"] is False
        assert result["representation"] == "plain_text"
        assert "does not render" in result["message"]
        assert result["artifact"]["media_type"] in {"text/html", "image/svg+xml"}
        assert result["artifact"]["trusted_renderable"] is False


def test_csv_formula_risk_is_flagged_without_modifying_bytes(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    risky = "name,value\nsafe,1\n,=1+1\n"
    (job / "artifacts" / "risky.csv").write_text(risky, encoding="utf-8")
    safe = "name,value\nsafe,1\n"
    (job / "artifacts" / "safe.csv").write_text(safe, encoding="utf-8")
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    by_name = {a["filename"]: a for a in manifest["artifacts"]}
    risky_result = store.get_artifact(
        job, by_name["artifacts/risky.csv"]["artifact_id"],
        provider="claude", job_status="completed", reason=None,
    )
    assert risky_result["csv_formula_risk"] is True
    assert "Neutralize" in risky_result["message"]
    original = (job / "artifacts" / "risky.csv").read_bytes()
    assert risky_result["content"] == original.decode("utf-8")
    assert (job / "artifacts" / "risky.csv").read_bytes() == original
    safe_result = store.get_artifact(
        job, by_name["artifacts/safe.csv"]["artifact_id"],
        provider="claude", job_status="completed", reason=None,
    )
    assert safe_result["csv_formula_risk"] is False
    assert safe_result["content"] == (job / "artifacts" / "safe.csv").read_bytes().decode("utf-8")


def test_manifest_write_failure_raises(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    (job / "artifacts.json").mkdir()  # makes the final os.replace fail
    with pytest.raises(OSError):
        store.finalize(job, provider="claude", job_status="completed")


def test_symlinked_manifest_is_never_trusted(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    external = tmp_path / "external-manifest.json"
    external_entry = {
        "artifact_id": "e" * 64,
        "job_id": job.name,
        "provider": "claude",
        "filename": "EXTERNAL_SECRET.txt",
        "media_type": "text/plain",
        "size_bytes": 6,
        "sha256": "0" * 64,
        "kind": "other",
        "created_at": "2026-01-01T00:00:00+00:00",
        "status": "complete",
        "relative_path": "report.txt",
    }
    external.write_text(
        json.dumps({"job_id": job.name, "artifacts": [external_entry]}),
        encoding="utf-8",
    )
    original = external.read_text(encoding="utf-8")
    try:
        os.symlink(external, job / "artifacts.json")
    except OSError as exc:
        pytest.skip(f"file symlink creation is not permitted: {exc}")

    listing = store.list_artifacts(
        job, provider="claude", job_status="completed", reason=None
    )
    assert all(a["filename"] != "EXTERNAL_SECRET.txt" for a in listing["artifacts"])
    assert all(a["artifact_id"] != "e" * 64 for a in listing["artifacts"])
    with pytest.raises(ArtifactError, match="Unknown artifact"):
        store.get_artifact(
            job, "e" * 64, provider="claude", job_status="completed", reason=None
        )
    with pytest.raises(ArtifactError, match="safe job-local file"):
        store.finalize(job, provider="claude", job_status="completed")
    assert external.read_text(encoding="utf-8") == original


def test_xhtml_is_untrusted_plain_text(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    (job / "artifacts" / "page.xhtml").write_text(
        "<html><script>alert(1)</script></html>", encoding="utf-8"
    )
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    entry = next(a for a in manifest["artifacts"] if a["filename"] == "artifacts/page.xhtml")
    assert entry["media_type"] == "application/xhtml+xml"
    result = store.get_artifact(
        job, entry["artifact_id"], provider="claude", job_status="completed", reason=None
    )
    assert result["encoding"] == "text"
    assert result["untrusted"] is True
    assert result["trusted_renderable"] is False
    assert result["representation"] == "plain_text"
    assert "does not render" in result["message"]
    assert result["artifact"]["trusted_renderable"] is False


@pytest.mark.parametrize(
    "name,content",
    [
        ("semi.csv", "name;value\nsafe;=1+1\n"),
        ("data.tsv", "name\tvalue\nsafe\t=1+1\n"),
        ("quoted.csv", 'name,value\n"safe","=1+1"\n'),
        ("after-first.csv", "name,value,extra\nsafe,1,=1+1\n"),
    ],
)
def test_csv_formula_risk_across_common_dialects(make_config, tmp_path, name, content):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    path = job / "artifacts" / name
    path.write_text(content, encoding="utf-8", newline="")
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    entry = next(a for a in manifest["artifacts"] if a["filename"] == f"artifacts/{name}")
    result = store.get_artifact(
        job, entry["artifact_id"], provider="claude", job_status="completed", reason=None
    )
    assert result["csv_formula_risk"] is True
    assert "Neutralize" in result["message"]
    assert "untrusted text" in result["message"]
    assert path.read_bytes() == content.encode("utf-8")
    assert result["content"] == content


@pytest.mark.parametrize(
    "name,content",
    [
        ("bom.csv", "\ufeff=1+1\n"),
        ("nbsp.csv", "\u00a0=1+1\n"),
        ("bom-semi.csv", "\ufeffname;value\nsafe;=1+1\n"),
    ],
)
def test_csv_formula_risk_ignores_bom_and_nbsp_text(make_config, tmp_path, name, content):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    path = job / "artifacts" / name
    path.write_text(content, encoding="utf-8", newline="")
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    entry = next(a for a in manifest["artifacts"] if a["filename"] == f"artifacts/{name}")
    result = store.get_artifact(
        job, entry["artifact_id"], provider="claude", job_status="completed", reason=None
    )
    assert result["csv_formula_risk"] is True
    assert "Neutralize" in result["message"]
    assert path.read_bytes() == content.encode("utf-8")


@pytest.mark.parametrize(
    "content",
    [
        "name,value\nsafe,=1+1\n",
        "\ufeff=1+1\n",
        "\u00a0=1+1\n",
    ],
)
def test_csv_risk_metadata_is_consistent_for_base64(make_config, tmp_path, content):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    path = job / "artifacts" / "encoded.csv"
    path.write_text(content, encoding="utf-8", newline="")
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    entry = next(a for a in manifest["artifacts"] if a["filename"] == "artifacts/encoded.csv")
    result = store.get_artifact(
        job, entry["artifact_id"], encoding="base64",
        provider="claude", job_status="completed", reason=None,
    )
    assert result["encoding"] == "base64"
    assert result["csv_formula_risk"] is True
    assert result["trusted_renderable"] is False
    assert "Neutralize" in result["message"]
    assert base64.b64decode(result["content"]) == content.encode("utf-8")
    assert path.read_bytes() == content.encode("utf-8")


def test_safe_csv_base64_reports_no_risk_with_metadata(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    path = job / "artifacts" / "safe-encoded.csv"
    path.write_text("name,value\nsafe,1\n", encoding="utf-8", newline="")
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    entry = next(a for a in manifest["artifacts"] if a["filename"] == "artifacts/safe-encoded.csv")
    result = store.get_artifact(
        job, entry["artifact_id"], encoding="base64",
        provider="claude", job_status="completed", reason=None,
    )
    assert result["csv_formula_risk"] is False
    assert result["trusted_renderable"] is False
    assert result["message"] is None


def test_tampered_manifest_limits_cannot_exceed_config(make_config, tmp_path):
    cfg = make_config(
        max_inline_artifact_bytes=8,
        max_artifact_bytes=100,
        max_total_artifact_bytes=100,
        max_artifacts=4,
        max_inline_artifact_response_bytes=5000,
    )
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    (job / "artifacts" / "over.txt").write_text("123456789", encoding="utf-8")
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    manifest["limits"] = {
        "max_artifacts": 10**9,
        "max_artifact_bytes": -1,
        "max_total_artifact_bytes": "huge",
        "max_inline_artifact_bytes": 10**12,
        "max_inline_artifact_response_bytes": None,
        "unexpected": 1,
    }
    (job / "artifacts.json").write_text(json.dumps(manifest), encoding="utf-8")
    listing = store.list_artifacts(
        job, provider="claude", job_status="completed", reason=None
    )
    assert listing["limits"] == {
        "max_artifacts": 4,
        "max_artifact_bytes": 100,
        "max_total_artifact_bytes": 100,
        "max_inline_artifact_bytes": 8,
        "max_inline_artifact_response_bytes": 5000,
    }
    entry = next(a for a in manifest["artifacts"] if a["filename"] == "artifacts/over.txt")
    result = store.get_artifact(
        job, entry["artifact_id"], provider="claude", job_status="completed", reason=None
    )
    assert result["too_large"] is True
    assert result["content"] is None


def test_malformed_manifest_counters_are_safe(make_config, tmp_path):
    cfg = make_config()
    store = ArtifactStore(cfg)
    job = make_job_dir(tmp_path)
    store.finalize(job, provider="claude", job_status="completed")
    manifest = json.loads((job / "artifacts.json").read_text(encoding="utf-8"))
    manifest["limit_exceeded"] = "yes"
    manifest["limits"] = ["not", "a", "dict"]
    for bad_omitted in ("many", -1, True):
        manifest["omitted"] = bad_omitted
        (job / "artifacts.json").write_text(json.dumps(manifest), encoding="utf-8")
        listing = store.list_artifacts(
            job, provider="claude", job_status="completed", reason=None
        )
        assert listing["omitted"] == 0
        assert listing["limit_exceeded"] is False
        assert isinstance(listing["limits"], dict)
        assert listing["limits"]["max_artifacts"] == cfg.max_artifacts

    manifest["omitted"] = 10**18
    (job / "artifacts.json").write_text(json.dumps(manifest), encoding="utf-8")
    listing = store.list_artifacts(
        job, provider="claude", job_status="completed", reason=None
    )
    assert listing["omitted"] == cfg.max_artifacts


@pytest.mark.parametrize(
    "name,expected",
    [
        ("notes.md", "text/markdown"),
        ("notes.markdown", "text/markdown"),
        ("notes.txt", "text/plain"),
        ("data.json", "application/json"),
    ],
)
def test_common_text_types_do_not_depend_on_the_os_mime_registry(monkeypatch, tmp_path, name, expected):
    # Python 3.10 on Windows and macOS has no entry for .md; simulate an empty registry everywhere.
    from taskweave_mcp import artifacts

    monkeypatch.setattr(artifacts.mimetypes, "guess_type", lambda *_a, **_k: (None, None))
    path = tmp_path / name
    path.write_text("# hello\n", encoding="utf-8")
    assert artifacts._detect_media_type(path) == expected
    assert artifacts._is_text_media(expected)
