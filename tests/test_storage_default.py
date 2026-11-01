"""Default job-folder selection: new installs use `taskweave`; an existing original folder is kept.

The rules (see config.resolve_default_jobs_dir) never create, move, merge or delete anything, and a
conflict between two folders that both hold jobs is an error rather than a guess.
"""

import sys
import uuid
from pathlib import Path

import pytest

from taskweave_mcp import config as config_module
from taskweave_mcp import viewer
from taskweave_mcp.config import (
    APP_NAME,
    LEGACY_APP_NAME,
    ConfigError,
    load_config,
    resolve_default_jobs_dir,
)


class Data:
    """Per-user data root for one test, with helpers to build the two candidate folders."""

    def __init__(self, root: Path):
        self.root = root
        self.new = root / APP_NAME / "jobs"
        self.old = root / LEGACY_APP_NAME / "jobs"

    def make(self, folder: Path, jobs: int = 0):
        folder.mkdir(parents=True)
        for _ in range(jobs):
            (folder / uuid.uuid4().hex).mkdir()

    def snapshot(self):
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*")) if self.root.exists() else []


@pytest.fixture
def data(tmp_path, monkeypatch):
    root = tmp_path / "data"
    monkeypatch.setattr(config_module, "user_data_dir", lambda name, appauthor=False: str(root / name))
    return Data(root)


def test_names_are_pinned():
    assert APP_NAME == "taskweave"
    assert LEGACY_APP_NAME == "claude-research-bridge"


def test_neither_folder_exists_uses_new_and_creates_nothing(data):
    path, notices = resolve_default_jobs_dir()
    assert path == data.new and notices == []
    assert data.snapshot() == []


def test_only_new_exists(data):
    data.make(data.new, jobs=2)
    assert resolve_default_jobs_dir() == (data.new, [])


@pytest.mark.parametrize("jobs", [0, 3])
def test_only_original_exists_is_kept_with_a_notice(data, jobs):
    data.make(data.old, jobs=jobs)
    path, notices = resolve_default_jobs_dir()
    assert path == data.old
    assert len(notices) == 1
    assert str(data.old) in notices[0] and str(data.new) in notices[0]
    assert "TASKWEAVE_JOBS_DIR" in notices[0]
    assert not data.new.exists()


def test_both_exist_and_neither_has_jobs_uses_new(data):
    data.make(data.new)
    data.make(data.old)
    assert resolve_default_jobs_dir() == (data.new, [])


def test_both_exist_only_new_has_jobs_uses_new(data):
    data.make(data.new, jobs=1)
    data.make(data.old)
    assert resolve_default_jobs_dir() == (data.new, [])


def test_both_exist_only_original_has_jobs_uses_original_with_a_notice(data):
    data.make(data.new)
    data.make(data.old, jobs=1)
    path, notices = resolve_default_jobs_dir()
    assert path == data.old and len(notices) == 1


def test_both_have_jobs_is_an_error_naming_both_folders_and_the_fix(data):
    data.make(data.new, jobs=1)
    data.make(data.old, jobs=1)
    with pytest.raises(ConfigError) as exc:
        resolve_default_jobs_dir()
    text = str(exc.value)
    assert str(data.new) in text and str(data.old) in text and "TASKWEAVE_JOBS_DIR" in text


def test_conflict_is_deterministic_and_changes_nothing_on_disk(data):
    data.make(data.new, jobs=1)
    data.make(data.old, jobs=2)
    before = data.snapshot()
    for _ in range(3):
        with pytest.raises(ConfigError):
            resolve_default_jobs_dir()
    assert data.snapshot() == before


@pytest.mark.parametrize("case", ["both_empty", "only_original", "only_new", "original_has_jobs"])
def test_resolution_is_repeatable_and_never_changes_the_disk(data, case):
    if case == "both_empty":
        data.make(data.new)
        data.make(data.old)
    elif case == "only_original":
        data.make(data.old, jobs=1)
    elif case == "only_new":
        data.make(data.new, jobs=1)
    else:
        data.make(data.new)
        data.make(data.old, jobs=1)
    before = data.snapshot()
    results = {resolve_default_jobs_dir()[0] for _ in range(3)}
    assert len(results) == 1
    assert data.snapshot() == before


def test_files_and_oddly_named_folders_do_not_count_as_jobs(data):
    data.make(data.new, jobs=1)
    data.make(data.old)
    (data.old / "notes").mkdir()
    (data.old / ("a" * 32)).write_text("a file named like a job id")
    (data.old / ("G" * 32)).mkdir()  # not hexadecimal
    assert resolve_default_jobs_dir() == (data.new, [])


@pytest.mark.parametrize("which", ["new", "old"])
def test_a_file_where_a_jobs_folder_should_be_is_an_error(data, which):
    target = data.new if which == "new" else data.old
    target.parent.mkdir(parents=True)
    target.write_text("not a folder")
    with pytest.raises(ConfigError, match="is not a directory"):
        resolve_default_jobs_dir()


def test_unreadable_original_folder_is_an_error_not_a_guess(data, monkeypatch):
    data.make(data.new)
    data.make(data.old, jobs=1)
    real_iterdir = Path.iterdir

    def iterdir(self):
        if self == data.old:
            raise PermissionError(13, "Permission denied")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    with pytest.raises(ConfigError, match="Cannot read the job folder"):
        resolve_default_jobs_dir()


# ------------------------------------------------------------------ load_config

@pytest.fixture
def env(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    return {"TASKWEAVE_WORKSPACE": str(ws), "TASKWEAVE_CLAUDE_BIN": sys.executable}


def test_load_config_uses_new_folder_by_default(data, env):
    cfg = load_config(env)
    assert cfg.jobs_dir == data.new.resolve()
    assert cfg.warnings == ()


def test_load_config_keeps_the_original_folder_and_warns(data, env):
    data.make(data.old, jobs=1)
    cfg = load_config(env)
    assert cfg.jobs_dir == data.old.resolve()
    assert any("created before the rename" in w for w in cfg.warnings)


def test_load_config_reports_a_two_folder_conflict_with_other_problems(data, env):
    data.make(data.new, jobs=1)
    data.make(data.old, jobs=1)
    env["TASKWEAVE_MAX_CONCURRENT"] = "zero"
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    assert len(exc.value.problems) == 2
    assert "both contain jobs" in str(exc.value)


@pytest.mark.parametrize("name", ["TASKWEAVE_JOBS_DIR", "CLAUDE_BRIDGE_JOBS_DIR"])
def test_an_explicit_setting_skips_the_default_rules_even_in_a_conflict(data, env, tmp_path, name):
    data.make(data.new, jobs=1)
    data.make(data.old, jobs=1)
    env[name] = str(tmp_path / "chosen")
    assert load_config(env).jobs_dir == (tmp_path / "chosen").resolve()


def test_default_folder_inside_the_workspace_is_still_rejected(data, env):
    data.root.mkdir()
    env["TASKWEAVE_WORKSPACE"] = str(data.root)  # the data root itself is the workspace
    with pytest.raises(ConfigError, match="must not be inside"):
        load_config(env)


# ------------------------------------------------------------------ viewer

@pytest.fixture
def viewer_env(monkeypatch):
    for name in ("TASKWEAVE_JOBS_DIR", "CLAUDE_BRIDGE_JOBS_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: None)


def test_viewer_follows_the_same_rules_and_shows_the_notice(data, viewer_env, capsys):
    data.make(data.old, jobs=1)
    assert viewer.main(["--no-open"]) == 0
    err = capsys.readouterr().err
    assert f"Viewing {data.old}" in err and "created before the rename" in err


def test_viewer_reports_a_two_folder_conflict(data, viewer_env, capsys):
    data.make(data.new, jobs=1)
    data.make(data.old, jobs=1)
    assert viewer.main(["--no-open"]) == 2
    assert "both contain jobs" in capsys.readouterr().err


def test_viewer_explicit_folder_is_never_second_guessed(data, viewer_env, tmp_path, capsys):
    data.make(data.new, jobs=1)
    data.make(data.old, jobs=1)
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    assert viewer.main(["--no-open", "--jobs-dir", str(chosen)]) == 0
    assert f"Viewing {chosen}" in capsys.readouterr().err
