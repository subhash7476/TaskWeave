"""`taskweave update` and the control center's new-version notice (review item 3.8)."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from taskweave_mcp import control, maintenance


def release(tag="v0.3.0", installer=b"# new installer\n", digest=None):
    digest = hashlib.sha256(installer).hexdigest() if digest is None else digest
    return {"tag_name": tag, "assets": [
        {"name": "taskweave_install.py", "browser_download_url": "https://example.invalid/taskweave_install.py",
         "digest": f"sha256:{digest}"},
        {"name": "taskweave_mcp-0.3.0-py3-none-any.whl", "browser_download_url": "https://example.invalid/w.whl"},
    ]}


def fake_get(rel, installer=b"# new installer\n", calls=None):
    def get(url, accept="application/vnd.github+json", timeout=20.0):
        if calls is not None:
            calls.append(url)
        if url.startswith(maintenance.RELEASES_API):
            return json.dumps(rel).encode()
        return installer
    return get


@pytest.fixture
def install(tmp_path):
    root = tmp_path / "root"
    (root / "venv").mkdir(parents=True)
    (root / "installer").mkdir()
    old = root / "installer" / "taskweave_install.py"
    old.write_text("# old installer\n", encoding="utf-8")
    record = {"base_python": sys.executable, "installer": str(old), "workspace": str(tmp_path / "work"),
              "profile": "mine"}
    (root / "install.json").write_text(json.dumps(record), encoding="utf-8")
    return root


def test_versions_sort_like_releases():
    assert maintenance.is_newer("0.2.0", "0.2.0rc3") and maintenance.is_newer("0.2.0rc4", "0.2.0rc3")
    assert maintenance.is_newer("v0.3.0", "0.2.9") and not maintenance.is_newer("0.2.0", "0.2.0")
    assert not maintenance.is_newer("0.2.0rc1", "0.2.0") and not maintenance.is_newer("garbage", "0.2.0")


def test_check_only_says_whether_a_newer_release_exists(capsys):
    assert maintenance.run_update(True, None, "0.2.0", get=fake_get(release())) == 0
    assert "TaskWeave 0.3.0 is available" in capsys.readouterr().out
    assert maintenance.run_update(True, None, "0.3.0", get=fake_get(release())) == 0
    assert "up to date" in capsys.readouterr().out


def test_update_replaces_the_kept_installer_and_hands_over_with_the_recorded_choices(install):
    seen, calls = [], []
    code = maintenance.run_update(False, None, "0.2.0", prefix=str(install / "venv"),
                                  get=fake_get(release(), calls=calls), hand=lambda cmd: seen.append(cmd) or 0)
    assert code == 0
    kept = install / "installer" / "taskweave_install.py"
    assert kept.read_text(encoding="utf-8") == "# new installer\n"
    assert seen == [[sys.executable, str(kept), "--tag", "v0.3.0", "--no-open", "--workspace",
                     str(install.parent / "work"), "--profile", "mine", "--root", str(install.resolve())]]


def test_a_tampered_installer_is_refused_and_nothing_changes(install, capsys):
    code = maintenance.run_update(False, None, "0.2.0", prefix=str(install / "venv"),
                                  get=fake_get(release(digest="0" * 64)), hand=lambda cmd: pytest.fail("ran"))
    assert code == 1 and "does not match the checksum" in capsys.readouterr().err
    assert (install / "installer" / "taskweave_install.py").read_text(encoding="utf-8") == "# old installer\n"


def test_nothing_to_do_when_up_to_date(install, capsys):
    assert maintenance.run_update(False, None, "0.3.0", prefix=str(install / "venv"), get=fake_get(release()),
                                  hand=lambda cmd: pytest.fail("ran")) == 0
    assert "up to date" in capsys.readouterr().out


def test_a_tag_installs_even_an_older_release(install):
    seen = []
    maintenance.run_update(False, "v0.2.0rc4", "0.3.0", prefix=str(install / "venv"),
                           get=fake_get(release(tag="v0.2.0rc4")), hand=lambda cmd: seen.append(cmd) or 0)
    assert seen and seen[0][seen[0].index("--tag") + 1] == "v0.2.0rc4"


def test_an_offline_machine_gets_the_download_page(capsys):
    def offline(*args, **kwargs):
        raise maintenance.urllib.error.URLError("no route")

    assert maintenance.run_update(True, None, "0.2.0", get=offline) == 1
    assert maintenance.DOWNLOAD_PAGE in capsys.readouterr().err


def test_a_manual_install_is_not_updated_in_place(tmp_path, capsys):
    code = maintenance.run_update(False, None, "0.2.0", prefix=str(tmp_path / "venv"), get=fake_get(release()),
                                  hand=lambda cmd: pytest.fail("ran"))
    assert code == 2 and "not installed by the TaskWeave installer" in capsys.readouterr().err


# ------------------------------------------------------------------ the once-a-day notice


def test_the_check_is_cached_for_a_day_and_can_be_turned_off(tmp_path):
    calls = []
    first = maintenance.cached_check(tmp_path, "0.2.0", now=1000.0, get=fake_get(release(), calls=calls), environ={})
    assert first["newer"] and first["latest"] == "0.3.0" and len(calls) == 1
    again = maintenance.cached_check(tmp_path, "0.2.0", now=1000.0 + 3600, get=fake_get(release(), calls=calls),
                                     environ={})
    assert again["newer"] and len(calls) == 1, "no second request within a day"
    maintenance.cached_check(tmp_path, "0.2.0", now=1000.0 + 90000, get=fake_get(release(), calls=calls), environ={})
    assert len(calls) == 2
    off = maintenance.cached_check(tmp_path, "0.2.0", get=lambda *a, **k: pytest.fail("checked"),
                                   environ={"TASKWEAVE_UPDATE_CHECK": "false"})
    assert off == {"enabled": False, "current": "0.2.0"}


def test_a_failed_check_is_reported_not_raised(tmp_path):
    def broken(*args, **kwargs):
        raise OSError("blocked by a proxy")

    result = maintenance.cached_check(tmp_path, "0.2.0", get=broken, environ={})
    assert result["enabled"] and "blocked by a proxy" in result["error"] and "newer" not in result


def test_the_control_center_route_needs_the_token(tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    monkeypatch.setattr(maintenance, "cached_check", lambda state_dir, current: {"enabled": True, "newer": True,
                                                                               "latest": "9.9.9", "current": current})
    app = control.create_control_app(tmp_path / "taskweave.toml", tmp_path / "jobs", token="t" * 43)
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    assert client.get("/api/update").status_code == 403
    data = client.get("/api/update", headers={"X-TaskWeave-Token": "t" * 43}).json()
    assert data["latest"] == "9.9.9" and data["newer"] is True


def test_the_page_shows_the_notice_only_for_a_newer_release():
    script = (Path(control.__file__).with_name("viewer_page.js")).read_text(encoding="utf-8")
    body = script[script.index("async function checkForUpdate"):script.index("if (CONTROL) {")]
    assert '"/api/update"' in body and "if (!data || !data.newer) return;" in body and "taskweave update" in body
