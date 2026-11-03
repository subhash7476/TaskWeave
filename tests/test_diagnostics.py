"""The support report: useful for an issue, and nothing that must not be posted (review item 4.1)."""

from __future__ import annotations

from datetime import datetime, timezone

from taskweave_mcp import __main__ as cli
from taskweave_mcp import __version__, control, diagnostics

TUNNEL = "tunnel_" + "a1b2" + "_" + "c" * 32  # built at run time so the hygiene scan never sees one


def report(details=()):
    return {
        "overall": "fail",
        "checks": [
            {"title": "Workspace", "status": "ok", "summary": r"C:\Home\jose\TaskWeaveWorkspace exists",
             "details": list(details), "hint": ""},
            {"title": "Claude Code CLI", "status": "fail", "summary": "Not signed in",
             "details": ["account jose@example.com"], "hint": "Run claude once."},
        ],
        "active_jobs": [{"job_id": "x"}],
    }


def test_the_report_has_versions_checks_and_hints():
    text = diagnostics.support_report(report(), target="profile taskweave", environ={},
                                      home=r"C:\Home\jose", user="jose",
                                      now=datetime(2026, 11, 3, tzinfo=timezone.utc))
    assert f"TaskWeave: {__version__}" in text and "Python: " in text and "System: " in text
    assert "Checked: profile taskweave" in text and "Overall: fail" in text
    assert "[fail] Claude Code CLI: Not signed in" in text and "-> Run claude once." in text
    assert "Running or queued jobs: 1" in text


def test_secrets_home_user_email_and_tunnel_ids_are_removed():
    key = "sk-proj-" + "Z" * 30
    text = diagnostics.support_report(
        report([f"TASKWEAVE_AUTH_TOKEN={'t' * 40}", f"profile tunnel {TUNNEL}", f"key {key}",
                 "/home/jose/jobs/abc", "a secret value: hunter2-hunter2"]),
        target="environment", environ={"MY_SECRET": "hunter2-hunter2"}, home="/home/jose", user="jose")
    for leaked in ("t" * 40, TUNNEL, key, "/home/jose", "jose@example.com", "hunter2-hunter2", "jose"):
        assert leaked not in text, leaked
    assert "~/jobs/abc" in text and "<tunnel-id>" in text and "<email>" in text
    assert r"C:\Home\jose" not in diagnostics.scrub(r"see C:\Home\jose\x", home=r"C:\Home\jose", user="jose")


def test_the_user_name_is_removed_only_as_a_whole_word():
    assert diagnostics.scrub("ann annotations", home="/nohome", user="ann") == "<user> annotations"


def test_doctor_support_prints_the_scrubbed_report(monkeypatch, capsys):
    monkeypatch.setattr(cli.health, "run_checks", lambda env, kind, jobs_dir=None: report())
    monkeypatch.delenv("TASKWEAVE_PROFILE", raising=False)
    code = cli.main(["doctor", "--support"])
    out = capsys.readouterr().out
    assert code == 1 and out.startswith("TaskWeave support report") and "jose@example.com" not in out


def test_the_health_route_adds_the_report_only_when_asked(tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    monkeypatch.setattr(control.health, "run_checks", lambda env, kind, jobs_dir=None: report())
    token = "t" * 43
    client = TestClient(control.create_control_app(tmp_path / "s.toml", tmp_path / "jobs", token=token),
                        base_url="http://127.0.0.1:8765")
    plain = client.get("/api/health", headers={"X-TaskWeave-Token": token}).json()
    assert "support_text" not in plain
    asked = client.get("/api/health?support=1", headers={"X-TaskWeave-Token": token}).json()
    assert asked["support_text"].startswith("TaskWeave support report") and "<email>" in asked["support_text"]
    assert client.get("/api/health?support=1").status_code == 403


def test_the_page_offers_copy_diagnostics():
    script = (control.Path(control.__file__).with_name("viewer_page.js")).read_text(encoding="utf-8")
    assert "Copy diagnostics" in script and '"?support=1"' in script and "navigator.clipboard.writeText" in script
