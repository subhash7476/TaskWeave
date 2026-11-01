"""`taskweave doctor` (R9). The installer is tested in test_installer.py."""

import json
from pathlib import Path

from taskweave_mcp import __main__ as cli
from taskweave_mcp import settings

ROOT = Path(__file__).resolve().parents[1]


def clean_environment(monkeypatch, workspace, fake_bin, jobs_dir):
    for name in ("TASKWEAVE_PROFILE", "TASKWEAVE_CONFIG", "TASKWEAVE_WORKSPACE",
                 "TASKWEAVE_JOBS_DIR", "TASKWEAVE_CLAUDE_BIN"):
        monkeypatch.delenv(name, raising=False)
    (workspace / "README.txt").write_text("doctor fixture\n", encoding="utf-8")
    monkeypatch.setenv("TASKWEAVE_WORKSPACE", str(workspace))
    monkeypatch.setenv("TASKWEAVE_CLAUDE_BIN", fake_bin)
    monkeypatch.setenv("TASKWEAVE_JOBS_DIR", str(jobs_dir))


def test_doctor_passes_with_the_stub_cli(monkeypatch, tmp_path, workspace, fake_bin, capsys):
    jobs_dir = tmp_path / "jobs"
    jobs_dir.mkdir()
    clean_environment(monkeypatch, workspace, fake_bin, jobs_dir)
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "[ok] Claude Code CLI" in out
    assert "Overall: ok" in out


def test_doctor_reports_a_failing_setup_with_exit_1(monkeypatch, tmp_path, fake_bin, capsys):
    for name in ("TASKWEAVE_PROFILE", "TASKWEAVE_CONFIG", "TASKWEAVE_WORKSPACE",
                 "TASKWEAVE_JOBS_DIR", "TASKWEAVE_CLAUDE_BIN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TASKWEAVE_CLAUDE_BIN", fake_bin)
    monkeypatch.setenv("TASKWEAVE_JOBS_DIR", str(tmp_path / "jobs"))
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "Overall: fail" in out


def test_doctor_reads_a_settings_profile(monkeypatch, tmp_path, workspace, fake_bin, capsys):
    clean_environment(monkeypatch, workspace, fake_bin, tmp_path / "jobs")
    (tmp_path / "jobs").mkdir()
    path = tmp_path / "conf" / "taskweave.toml"
    settings.write_profiles(path, {"first": {
        "workspace": str(workspace),
        "jobs_dir": str(tmp_path / "jobs"),
        "claude_bin": fake_bin,
    }})
    assert cli.main(["doctor", "--profile", "first", "--config", str(path)]) == 0
    assert "Overall: ok" in capsys.readouterr().out


def test_doctor_json_is_machine_readable(monkeypatch, tmp_path, workspace, fake_bin, capsys):
    jobs_dir = tmp_path / "jobs"
    jobs_dir.mkdir()
    clean_environment(monkeypatch, workspace, fake_bin, jobs_dir)
    assert cli.main(["doctor", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["overall"] == "ok"
    assert {check["id"] for check in report["checks"]} >= {"settings", "cli", "workspace", "jobs_dir"}


def test_doctor_unknown_profile_is_a_usage_error(monkeypatch, tmp_path, workspace, fake_bin, capsys):
    clean_environment(monkeypatch, workspace, fake_bin, tmp_path / "jobs")
    path = tmp_path / "conf" / "taskweave.toml"
    settings.write_profiles(path, {"first": {"workspace": str(workspace)}})
    assert cli.main(["doctor", "--profile", "missing", "--config", str(path)]) == 2
    assert "was not found" in capsys.readouterr().err


def test_doctor_accepts_options_before_the_subcommand(monkeypatch, tmp_path, workspace, fake_bin, capsys):
    jobs_dir = tmp_path / "jobs"
    jobs_dir.mkdir()
    clean_environment(monkeypatch, workspace, fake_bin, jobs_dir)
    assert cli.main(["--profile", "", "doctor"]) == 0
    assert "Overall: ok" in capsys.readouterr().out
