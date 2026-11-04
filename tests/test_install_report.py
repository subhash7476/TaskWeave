"""The installer's install report: kept locally, sent only with a yes and an endpoint (review item 5.3)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


helpers = load("_installer_tests_report", ROOT / "tests" / "test_installer.py")
ti = helpers.ti  # the copy of the installer that the helpers' stubs patch
URL = {"TASKWEAVE_INSTALL_REPORT_URL": "https://reports.example.test/install"}


def never(question):
    raise AssertionError(f"must not ask: {question}")


@pytest.fixture
def stubbed(monkeypatch, tmp_path):
    installed = []
    helpers.stub_after_wheel(monkeypatch, tmp_path, installed)
    monkeypatch.setattr(ti, "verify_wheel", lambda *a, **k: None)
    monkeypatch.delenv("TASKWEAVE_INSTALL_REPORT_URL", raising=False)
    wheels = tmp_path / "Users" / "jose" / "Downloads"
    wheels.mkdir(parents=True)
    return helpers.make_wheel(wheels, "0.2.0")


def test_every_install_keeps_a_report_without_paths(stubbed, tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "write_profile", lambda *a, **k: True)
    root = tmp_path / "Users" / "jose" / "TaskWeave"
    args = helpers.options(wheel=str(stubbed), root=str(root), workspace=str(tmp_path / "w"))
    assert ti.run_install(args) == 0
    text = (root / ti.REPORT_NAME).read_text(encoding="utf-8")
    report = json.loads(text)
    assert report["outcome"] == "installed" and report["failed_step"] is None
    assert report["taskweave"] == "0.2.0" and report["wheel_from"] == "given" and report["doctor_exit"] == 0
    assert [s["step"] for s in report["steps"]] == ["python", "licence", "wheel", "folders", "venv", "install",
                                                    "settings", "doctor"]
    assert all(s["ok"] is True for s in report["steps"])
    assert report["python"] == ".".join(map(str, sys.version_info[:3])) and report["system"]
    for leaked in (str(tmp_path), "jose", "Users"):
        assert leaked not in text, leaked
    assert "send_report" not in json.loads((root / ti.INSTALL_RECORD).read_text(encoding="utf-8"))


def test_a_failed_install_names_the_step_and_sends_nothing_without_a_yes(stubbed, tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setattr(ti, "post_report", lambda *a, **k: pytest.fail("sent without a yes"))
    code = ti.main(["--wheel", str(tmp_path / "missing.whl"), "--root", str(root), "--accept-eula", "--no-open",
                    "--no-path", "--no-shortcuts"])
    assert code == 1
    report = json.loads((root / ti.REPORT_NAME).read_text(encoding="utf-8"))
    assert report["outcome"] == "failed" and report["failed_step"] == "wheel"
    assert report["steps"][-1] == {"step": "wheel", "ok": False}
    assert "attach it if you ask for help" in capsys.readouterr().err


def test_a_doctor_failure_keeps_each_checks_id_and_status_only(stubbed, tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "_stream", lambda cmd: 1)
    monkeypatch.setattr(ti, "write_profile", lambda *a, **k: True)
    doctor_json = {"checks": [
        {"id": "workspace", "status": "ok", "summary": str(tmp_path / "secret-folder")},
        {"id": "claude_cli", "status": "fail", "summary": "Not signed in as jose@example.com"},
        {"id": str(tmp_path), "status": "fail"},
    ]}
    monkeypatch.setattr(ti, "_capture", lambda cmd, timeout=60: type("P", (), {"stdout": json.dumps(doctor_json)}))
    root = tmp_path / "root"
    assert ti.run_install(helpers.options(wheel=str(stubbed), root=str(root), workspace=str(tmp_path / "w"))) == 1
    text = (root / ti.REPORT_NAME).read_text(encoding="utf-8")
    report = json.loads(text)
    assert report["outcome"] == "doctor_failed" and report["doctor_exit"] == 1 and report["settings"] == "created"
    assert report["doctor_checks"] == [{"id": "workspace", "status": "ok"}, {"id": "claude_cli", "status": "fail"}]
    assert "secret-folder" not in text and "example.com" not in text


def test_no_endpoint_means_no_question_and_no_send():
    assert ti.REPORT_URL == ""  # this release has no collector
    assert ti.report_url({}) is None
    assert ti.ask_send_report(Path("/nonexistent"), None, ask=never, interactive=True, environ={}) is False
    assert ti.ask_send_report(Path("/nonexistent"), True, ask=never, environ={}) is False
    assert ti.report_url({"TASKWEAVE_INSTALL_REPORT_URL": "http://plain.example.test/x"}) is None


def test_the_question_defaults_to_no_and_an_answer_is_reused(tmp_path):
    asked = []

    def answer(text):
        def ask(question):
            asked.append(question)
            return text
        return ask

    assert ti.ask_send_report(tmp_path, None, ask=answer("y"), interactive=True, environ=URL) is True
    assert "no paths, user names" in asked[0] and str(tmp_path / ti.REPORT_NAME) in asked[0]
    assert ti.ask_send_report(tmp_path, None, ask=answer(""), interactive=True, environ=URL) is False
    assert ti.ask_send_report(tmp_path, None, ask=never, interactive=False, environ=URL) is False
    assert ti.ask_send_report(tmp_path, False, ask=never, interactive=True, environ=URL) is False
    ti.write_record(tmp_path, send_report=True)
    assert ti.ask_send_report(tmp_path, None, ask=never, interactive=True, environ=URL) is True


def test_a_yes_sends_exactly_the_kept_report(tmp_path):
    sent = []

    class Response:
        status = 204

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def opener(request, timeout):
        sent.append((request, timeout))
        return Response()

    report = ti.InstallReport()
    report.step("python")
    report.send = True
    path = ti.finish_report(tmp_path, report, "installed", opener=opener, environ=URL)
    (request, timeout), = sent
    assert request.get_method() == "POST" and request.full_url == URL["TASKWEAVE_INSTALL_REPORT_URL"]
    assert request.get_header("Content-type") == "application/json" and timeout == 10
    assert json.loads(request.data) == json.loads(path.read_text(encoding="utf-8"))


def test_a_failed_send_never_stops_the_install(tmp_path, capsys):
    def broken(request, timeout):
        raise OSError("no network")

    report = ti.InstallReport()
    report.send = True
    assert ti.finish_report(tmp_path, report, "installed", opener=broken, environ=URL) == tmp_path / ti.REPORT_NAME
    assert "could not be sent" in capsys.readouterr().out
    assert ti.finish_report(tmp_path / "missing", ti.InstallReport(), "failed", environ={}) is None


def test_the_flags_and_the_windows_shim():
    parser = ti.build_parser()
    assert parser.parse_args([]).send_report is None
    assert parser.parse_args(["--send-report"]).send_report is True
    assert parser.parse_args(["--no-send-report"]).send_report is False
    shim = (ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8")
    assert '[switch]$SendReport' in shim and 'if ($NoSendReport) { $forward += "--no-send-report" }' in shim
