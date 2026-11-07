"""Folder groups (docs/architecture/folder-routing-plan.md, PR 5).

A parent folder registered once: each immediate subfolder is a working folder named after it, with the
group's highest mode, and a new subfolder is usable for the next job without a settings change. Hidden
folders, links, bad names, the jobs folder and taken names are skipped; a folder listed by name wins.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import FAKE

from taskweave_mcp import config as cfg
from taskweave_mcp import folder_groups, health, job_policy, settings, tunnel_setup
from taskweave_mcp.config import FolderGroup, NamedFolder
from taskweave_mcp.jobs import JobManager


@pytest.fixture
def repos(tmp_path):
    root = tmp_path / "repos"
    for name in ("beta", "Alpha", ".hidden", "has space", "gamma"):
        (root / name).mkdir(parents=True)
    (root / "Alpha" / ".git").mkdir()
    (root / "beta" / ".git").write_text("gitdir: elsewhere", encoding="utf-8")  # a worktree's .git file
    (root / "notes.txt").write_text("x", encoding="utf-8")
    return root.resolve()


def names(found):
    return [f.name for f in found]


# ---------------------------------------------------------------- expanding a group

def test_each_subfolder_is_a_working_folder_with_the_groups_mode(repos, tmp_path):
    found, notes = folder_groups.expand([FolderGroup(repos, "read_write")], [], tmp_path / "jobs")
    assert names(found) == ["Alpha", "beta", "gamma"]  # sorted, hidden and files left out
    assert {f.max_mode for f in found} == {"read_write"} and {f.group for f in found} == {repos}
    assert found[0].path == repos / "Alpha"
    assert notes == (f"{repos}: skipped 'has space'; a folder name uses letters, digits, - and _ (up to 40).",)


def test_a_group_can_take_only_git_repositories(repos, tmp_path):
    found, _ = folder_groups.expand([FolderGroup(repos, "read_only", git_only=True)], [], tmp_path / "jobs")
    assert names(found) == ["Alpha", "beta"]


def test_a_folder_listed_by_name_wins_and_the_clash_is_noted(repos, tmp_path):
    named = [NamedFolder("alpha", tmp_path, "read_only")]
    found, notes = folder_groups.expand([FolderGroup(repos, "read_write")], named, tmp_path / "jobs")
    assert names(found) == ["beta", "gamma"]
    assert any("'Alpha'; the name is already used by a folder listed by name" in n for n in notes)


def test_an_earlier_group_wins_over_a_later_one_and_workspace_is_taken(repos, tmp_path):
    other = tmp_path / "more"
    (other / "gamma").mkdir(parents=True)
    (other / "workspace").mkdir()
    found, notes = folder_groups.expand([FolderGroup(repos, "read_only"), FolderGroup(other.resolve(), "read_write")],
                                        [], tmp_path / "jobs")
    assert [(f.name, f.max_mode) for f in found if f.name == "gamma"] == [("gamma", "read_only")]
    assert any("'gamma'; the name is already used by another group" in n for n in notes)
    assert any("'workspace'; the name is already used by the workspace" in n for n in notes)


def test_the_jobs_folder_inside_a_group_is_skipped(repos):
    found, notes = folder_groups.expand([FolderGroup(repos, "read_only")], [], repos / "gamma")
    assert "gamma" not in names(found) and any("holds or is the jobs folder" in n for n in notes)


def test_links_and_junctions_are_skipped(repos, tmp_path):
    target = tmp_path / "outside"
    target.mkdir()
    link = repos / "linked"
    try:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create a link here")
    found, notes = folder_groups.expand([FolderGroup(repos, "read_only")], [], tmp_path / "jobs")
    assert "linked" not in names(found) and any("'linked', a link or junction" in n for n in notes)


def test_a_group_takes_at_most_a_set_number_of_folders(repos, tmp_path, monkeypatch):
    monkeypatch.setattr(folder_groups, "MAX_PER_GROUP", 2)
    found, notes = folder_groups.expand([FolderGroup(repos, "read_only")], [], tmp_path / "jobs")
    assert names(found) == ["Alpha", "beta"] and any("only the first 2 subfolders" in n for n in notes)


def test_a_group_that_cannot_be_listed_adds_a_note(tmp_path):
    found, notes = folder_groups.expand([FolderGroup(tmp_path / "gone", "read_only")], [], tmp_path / "jobs")
    assert found == () and notes[0].startswith(f"Cannot list the folder group {tmp_path / 'gone'}")


# ---------------------------------------------------------------- the setting

def env_for(workspace, tmp_path, groups, **extra):
    """A config's settings with the stub CLI, because a CI machine has no claude on PATH."""
    return {cfg.ENV_WORKSPACE: str(workspace), cfg.ENV_JOBS_DIR: str(tmp_path / "jobs"), cfg.ENV_CLAUDE_BIN: str(FAKE),
            cfg.ENV_FOLDER_GROUPS: groups, **extra}


def test_groups_load_from_the_setting(repos, workspace, tmp_path):
    env = env_for(workspace, tmp_path, f"read_write|git|{repos}", **{cfg.ENV_DEFAULT_FOLDER: "beta"})
    config = cfg.load_config(env)
    assert config.folder_groups == (FolderGroup(repos, "read_write", True),)
    assert names(config.folders) == ["Alpha", "beta"] and config.default_folder == "beta"


@pytest.mark.parametrize("entry, message", [
    ("write|all|{repos}", "has mode 'write'"),
    ("read_only|some|{repos}", "has filter 'some'"),
    ("read_only|all|relative", "must be an absolute path"),
    ("read_only|all|{repos}{sep}missing", "does not exist"),
    ("read_only|{repos}", "each entry must be mode|filter|path"),
    ("read_only|all|{repos}{pathsep}read_write|all|{repos}", "is listed twice"),
])
def test_bad_groups_are_clear_errors(repos, workspace, tmp_path, entry, message):
    text = entry.format(repos=repos, sep=os.sep, pathsep=os.pathsep)
    with pytest.raises(cfg.ConfigError) as exc:
        cfg.load_config(env_for(workspace, tmp_path, text))
    [problem] = exc.value.problems  # the group's problem, and nothing else
    assert message in problem


def test_a_group_inside_the_jobs_folder_is_refused(workspace, tmp_path):
    inside = tmp_path / "jobs" / "repos"
    inside.mkdir(parents=True)
    with pytest.raises(cfg.ConfigError) as exc:
        cfg.load_config(env_for(workspace, tmp_path, f"read_only|all|{inside}"))
    [problem] = exc.value.problems
    assert "is inside TASKWEAVE_JOBS_DIR" in problem


def test_groups_round_trip_through_a_profile(repos):
    values, errors = settings.normalize_profile({"folder_groups": [f"read_write|git|{repos}", " "]})
    assert errors == {} and values == {"folder_groups": [f"read_write|git|{repos}"]}
    assert settings.profile_env(values)[cfg.ENV_FOLDER_GROUPS] == f"read_write|git|{repos}"
    relative = settings.profile_env({"root": str(repos.parent), "folder_groups": ["read_only|all|repos"]})
    assert relative[cfg.ENV_FOLDER_GROUPS] == f"read_only|all|{repos.parent / 'repos'}"
    _, errors = settings.normalize_profile({"folder_groups": [f"read_only|any|{repos}"]})
    assert "filter must be one of all, git" in errors["folder_groups"]


# ---------------------------------------------------------------- jobs

@pytest.fixture
def manager(make_config, repos):
    made = []

    def build(**overrides):
        groups = (FolderGroup(repos, "read_only"),)
        found, notes = folder_groups.expand(groups, (), make_config().jobs_dir)
        values = dict(folder_groups=groups, folders=found, folder_notes=notes)
        values.update(overrides)
        m = JobManager(make_config(**values), poll_interval=0.05, start_watchdog=False)
        made.append(m)
        return m

    yield build
    for m in made:
        m.close()


def test_a_repository_cloned_into_a_group_is_usable_for_the_next_job(manager, repos):
    m = manager()
    assert m.submit("#delta list")["folder"] == "workspace"
    (repos / "delta").mkdir()
    started = m.submit("#delta list")
    assert (started["folder"], started["folder_source"]) == ("delta", "prompt_tag")


def test_a_removed_subfolder_disappears(manager, repos, monkeypatch):
    monkeypatch.setattr(job_policy, "GROUP_RESCAN_SECONDS", 0)
    m = manager()
    assert "gamma" in [f["name"] for f in m.folders_available()]
    (repos / "gamma").rmdir()
    assert "gamma" not in [f["name"] for f in m.folders_available()]


def test_a_path_inside_a_group_folder_picks_it(manager, repos):
    started = manager().submit(f"Read {repos / 'beta'}{os.sep}README.md")
    assert (started["folder"], started["folder_source"]) == ("beta", "prompt_path")


def test_the_group_parent_itself_is_not_a_folder(manager, repos):
    started = manager().submit(f"List {repos}")
    assert started["folder_source"] == "default"
    assert "outside this job's folder 'workspace' and every working folder" in started["warnings"][0]


# ---------------------------------------------------------------- Health and the launcher

def test_health_lists_groups_and_warns_about_skipped_subfolders(repos, workspace, tmp_path):
    config = cfg.load_config(env_for(workspace, tmp_path, f"read_write|all|{repos}"))
    check = health._folders_check([], config)
    assert check["status"] == health.WARN and "some subfolders of a folder group were skipped" in check["summary"]
    assert f"Group {repos} (up to read_write): 3 folders." in check["details"]
    assert any("'has space'" in d for d in check["details"])
    (repos / "has space").rmdir()
    clean = health._folders_check([], cfg.load_config(env_for(workspace, tmp_path, f"read_write|all|{repos}")))
    assert clean["status"] == health.OK


def test_the_launcher_carries_folder_groups():
    text = tunnel_setup.launcher_text(taskweave_exe="E:/tw/taskweave.exe", workspace="E:/ws", jobs_dir="E:/jobs",
                                      folder_groups="read_write|git|E:/repos")
    assert 'set "TASKWEAVE_FOLDER_GROUPS=read_write|git|E:/repos"' in text
    saved = {"TASKWEAVE_WORKSPACE": "E:/ws", "TASKWEAVE_FOLDER_GROUPS": "read_only|all|E:/repos"}
    assert tunnel_setup.launcher_drift(text, saved) == [
        "the folder groups: the launcher has read_write|git|E:/repos, the saved settings have read_only|all|E:/repos"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_chatgpt_instructions_mention_folder_groups():
    script = Path(health.__file__).with_name("viewer_page.js").read_text(encoding="utf-8")
    start = script.index("function chatgptInstructions")
    end = script.index("\nfunction ", start + 1)
    values = {"folder_groups": ["read_write|git|E:/secret/repos"]}
    code = script[start:end] + f"\nconsole.log(chatgptInstructions({json.dumps(values)}));"
    text = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30, check=True).stdout
    assert "Every repository in my TaskWeave folder groups is a folder too, named after its folder." in text
    assert "(for example #name)" in text and "secret" not in text


def test_messages_name_at_most_a_few_folders_when_groups_are_large(manager, repos):
    from taskweave_mcp.jobs import JobError
    from taskweave_mcp.server import SUMMARY_FOLDERS, folder_summary

    for i in range(40):
        (repos / f"repo{i:02d}").mkdir()
    m = manager()
    m._rescan_groups(force=True)
    with pytest.raises(JobError) as exc:
        m.submit("list", folder="nope")
    assert str(exc.value).endswith("more (see folders_available).") and str(exc.value).count(",") < 25
    summary = folder_summary(m)
    assert summary.count("(up to") == SUMMARY_FOLDERS and summary.endswith("more listed in folders_available")
    assert len(m.folders_available()) == 1 + 3 + 40  # the full list is still in every response
