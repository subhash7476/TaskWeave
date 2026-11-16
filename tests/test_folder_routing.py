"""Prompt routing (docs/architecture/folder-routing-plan.md, PR 2).

A prompt may pick its job's folder among the operator's working folders: a ``#name`` tag, or the full
path of a folder. The order is: the folder argument, a tag, the thread, a path, the default. Ambiguity
and disagreement are refused, never guessed; nothing outside the working folders is ever used; and with
folder routing ``explicit`` only the argument, the thread and the default count.
"""

import json
import os

import pytest
from conftest import job_entries, wait_for

from taskweave_mcp import config as cfg
from taskweave_mcp import job_policy
from taskweave_mcp.config import ConfigError, NamedFolder, load_config
from taskweave_mcp.jobs import JobError, JobManager


@pytest.fixture
def dirs(tmp_path):
    out = {}
    for name in ("alpha", "beta", "alpha/inner"):
        d = tmp_path / "repos" / name
        d.mkdir(parents=True)
        out[name] = d.resolve()
    spaced = tmp_path / "repos" / "my data"
    spaced.mkdir()
    out["spaced"] = spaced.resolve()
    return out


@pytest.fixture
def manager(make_config, dirs):
    made = []

    def build(**overrides):
        values = dict(
            max_permission_mode="full_repository",
            folders=(NamedFolder("alpha", dirs["alpha"], "read_write"),
                     NamedFolder("beta", dirs["beta"], "read_only"),
                     NamedFolder("Inner", dirs["alpha/inner"], "read_only"),
                     NamedFolder("spaced", dirs["spaced"], "read_only")),
        )
        values.update(overrides)
        m = JobManager(make_config(**values), poll_interval=0.05)
        made.append(m)
        return m

    yield build
    for m in made:
        m.close()


def finish(m, started):
    job_id = started["job_id"]
    assert wait_for(lambda: m.get_status(job_id)["status"] not in ("queued", "running"), 20)
    return m.get_result(job_id)


def refused(m, *args, **kwargs):
    before = job_entries(m.jobs_dir)
    with pytest.raises(JobError) as exc:
        m.submit(*args, **kwargs)
    assert job_entries(m.jobs_dir) == before  # nothing was created
    return exc.value


def where(started):
    return started["folder"], started["folder_source"]


# ---------------------------------------------------------------- tags

def test_a_tag_picks_the_folder_and_the_job_runs_there(manager, dirs, monkeypatch, tmp_path):
    args = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args))
    m = manager()
    started = m.submit("#beta list the files")
    assert where(started) == ("beta", "prompt_tag")
    finish(m, started)
    recorded = json.loads(args.read_text(encoding="utf-8"))
    assert os.path.samefile(recorded["cwd"], dirs["beta"])
    assert "#beta list the files" in json.dumps(recorded)  # the prompt reaches the model unchanged
    meta = json.loads((m.job_dir(started["job_id"]) / "metadata.json").read_text(encoding="utf-8"))
    assert (meta["folder"], meta["folder_source"]) == ("beta", "prompt_tag")


def test_tags_are_case_insensitive_and_report_the_configured_name(manager):
    assert where(manager().submit("Look in #INNER, please.")) == ("Inner", "prompt_tag")


def test_the_workspace_can_be_tagged(manager):
    assert where(manager(default_folder="alpha").submit("#workspace summarise")) == ("workspace", "prompt_tag")


def test_the_same_tag_twice_is_fine(manager):
    assert where(manager().submit("#alpha first, then #Alpha again")) == ("alpha", "prompt_tag")


def test_two_different_tags_are_ambiguous(manager):
    error = refused(manager(), "#alpha compare with #beta")
    assert error.code == "folder_ambiguous" and "#alpha, #beta" in str(error)


def test_hashtags_that_name_no_folder_are_ordinary_text(manager):
    started = manager().submit("Fix issue #42 in the C# code. #todo")
    assert where(started) == ("workspace", "default") and "warnings" not in started


def test_an_unknown_tag_that_looks_like_a_folder_is_flagged(manager):
    started = manager().submit("#betta list the files")
    assert where(started) == ("workspace", "default")
    [warning] = started["warnings"]
    assert "#betta" in warning and "Did you mean #beta?" in warning and "workspace, alpha, beta" in warning


def test_a_tag_disagreeing_with_the_argument_is_a_conflict(manager):
    error = refused(manager(), "#beta list the files", folder="alpha")
    assert error.code == "folder_conflict" and "#beta" in str(error)


def test_a_tag_agreeing_with_the_argument_is_reported_as_the_argument(manager):
    assert where(manager().submit("#alpha list", folder="alpha")) == ("alpha", "argument")


def test_a_tag_only_selects_an_approved_folder(manager, dirs):
    # A tag is a name; there is no way to spell a path with it.
    started = manager().submit(f"#{dirs['alpha'].parent.name} list")
    assert where(started) == ("workspace", "default")


# ---------------------------------------------------------------- paths

def test_a_folders_full_path_picks_it(manager, dirs):
    assert where(manager().submit(f"Read {dirs['beta']}{os.sep}notes.txt")) == ("beta", "prompt_path")


def test_a_folder_path_with_spaces_picks_it(manager, dirs):
    assert where(manager().submit(f"List {dirs['spaced']}{os.sep}2026 files")) == ("spaced", "prompt_path")


def test_a_nested_folder_wins_for_a_path_inside_it(manager, dirs):
    assert where(manager().submit(f"Read {dirs['alpha/inner']}{os.sep}a.txt")) == ("Inner", "prompt_path")
    both = manager().submit(f"Compare {dirs['alpha/inner']}{os.sep}a.txt with {dirs['alpha']}{os.sep}b.txt")
    assert where(both) == ("alpha", "prompt_path")


def test_paths_in_two_unrelated_folders_are_ambiguous(manager, dirs):
    error = refused(manager(), f"Compare {dirs['alpha']}{os.sep}a with {dirs['beta']}{os.sep}b")
    assert error.code == "folder_ambiguous" and "alpha, beta" in str(error)


def test_a_path_in_no_folder_never_picks_one(manager, tmp_path):
    started = manager().submit(f"Read {tmp_path / 'elsewhere' / 'x.txt'}")
    assert where(started) == ("workspace", "default")
    assert "outside the job's folder 'workspace' and every working folder" in started["warnings"][0]


def test_a_sibling_with_a_longer_name_is_not_the_folder(manager, dirs):
    assert where(manager().submit(f"Read {dirs['beta']}x{os.sep}a"))[1] == "default"


def test_a_tag_beats_a_path_and_the_path_is_flagged(manager, dirs):
    started = manager().submit(f"#beta compare with {dirs['alpha']}{os.sep}a.txt")
    assert where(started) == ("beta", "prompt_tag")
    assert "working folder 'alpha'" in started["warnings"][0]


def test_the_argument_beats_a_path(manager, dirs):
    started = manager().submit(f"Read {dirs['beta']}{os.sep}a.txt", folder="alpha")
    assert where(started) == ("alpha", "argument") and "working folder 'beta'" in started["warnings"][0]


def test_short_and_long_path_forms_both_count(manager, dirs, monkeypatch):
    real = job_policy.pathing.path_forms

    def forms(path):
        found = real(path)
        return (*found, r"E:\Work\RSUM~1") if path == dirs["beta"] else found

    monkeypatch.setattr(job_policy.pathing, "path_forms", forms)
    if os.name == "nt":
        assert where(manager().submit(r"Read e:\work\rsum~1\cv.md")) == ("beta", "prompt_path")
    else:
        assert where(manager().submit(f"Read {dirs['beta']}/cv.md")) == ("beta", "prompt_path")


# ---------------------------------------------------------------- threads

def test_a_follow_up_stays_in_its_thread_even_if_the_prompt_names_another_folders_path(manager, dirs):
    m = manager()
    first = m.submit("#beta summarise")
    finish(m, first)
    follow = m.submit(f"Now read {dirs['alpha']}{os.sep}a.txt", thread_id=first["thread_id"])
    assert where(follow) == ("beta", "thread") and "working folder 'alpha'" in follow["warnings"][0]


def test_a_follow_up_tagging_its_own_folder_is_fine(manager):
    m = manager()
    first = m.submit("#beta summarise")
    finish(m, first)
    assert where(m.submit("#beta next", thread_id=first["thread_id"])) == ("beta", "prompt_tag")


def test_a_follow_up_tagging_another_folder_is_a_mismatch(manager):
    m = manager()
    first = m.submit("#beta summarise")
    finish(m, first)
    error = refused(m, "#alpha next", thread_id=first["thread_id"])
    assert error.code == "thread_folder_mismatch" and "#alpha" in str(error) and "new thread" in str(error)


def test_a_thread_started_by_a_tag_keeps_the_folder_without_it(manager):
    m = manager()
    first = m.submit("#beta summarise")
    finish(m, first)
    assert where(m.submit("and the next file", thread_id=first["thread_id"])) == ("beta", "thread")


# ---------------------------------------------------------------- permission modes

def test_the_default_mode_is_lowered_to_fit_a_folder_the_prompt_picked(manager):
    started = manager(default_permission_mode="read_write").submit("#beta list")
    assert where(started) == ("beta", "prompt_tag") and started["permission_mode"] == "read_only"


def test_the_default_mode_is_never_raised(manager):
    assert manager().submit("#alpha list")["permission_mode"] == "read_only"


def test_an_explicit_mode_above_the_folders_limit_is_refused_and_explained(manager):
    error = refused(manager(), "#beta edit the files", permission_mode="read_write")
    assert error.code == "permission_mode_rejected"
    assert "The prompt names folder 'beta'" in str(error) and "read_only" in str(error)


# ---------------------------------------------------------------- explicit routing

def test_explicit_routing_ignores_tags_and_paths(manager, dirs):
    m = manager(folder_routing="explicit")
    tagged = m.submit("#beta list the files")
    assert where(tagged) == ("workspace", "default")
    assert "takes the folder only from the folder argument" in tagged["warnings"][0]
    assert "folder='beta'" in tagged["warnings"][0]
    pathed = m.submit(f"Read {dirs['beta']}{os.sep}a.txt")
    assert where(pathed) == ("workspace", "default")
    assert "does not take the folder from the prompt" in pathed["warnings"][0]


def test_explicit_routing_never_finds_tags_ambiguous(manager):
    assert where(manager(folder_routing="explicit").submit("#alpha vs #beta"))[1] == "default"


def test_explicit_routing_still_takes_the_argument(manager):
    started = manager(folder_routing="explicit").submit("#alpha list", folder="alpha")
    assert where(started) == ("alpha", "argument") and "warnings" not in started


# ---------------------------------------------------------------- the setting

def base_env(workspace, tmp_path, fake_bin, **extra):
    """The least a config needs; the stub CLI, because a CI machine has no claude on PATH."""
    return {cfg.ENV_WORKSPACE: str(workspace), cfg.ENV_JOBS_DIR: str(tmp_path / "jobs"), cfg.ENV_CLAUDE_BIN: fake_bin,
            **extra}


def test_folder_routing_defaults_to_prompt(workspace, tmp_path, fake_bin):
    assert load_config(base_env(workspace, tmp_path, fake_bin)).folder_routing == "prompt"


def test_folder_routing_can_be_explicit(workspace, tmp_path, fake_bin):
    config = load_config(base_env(workspace, tmp_path, fake_bin, **{cfg.ENV_FOLDER_ROUTING: " Explicit "}))
    assert config.folder_routing == "explicit"


def test_an_unknown_folder_routing_value_is_a_clear_error(workspace, tmp_path, fake_bin):
    with pytest.raises(ConfigError) as exc:
        load_config(base_env(workspace, tmp_path, fake_bin, **{cfg.ENV_FOLDER_ROUTING: "guess"}))
    assert exc.value.problems == ["TASKWEAVE_FOLDER_ROUTING must be one of prompt, explicit, got 'guess'."]


# ---------------------------------------------------------------- the Connect page's launcher

def test_the_launcher_carries_explicit_routing_only():
    from taskweave_mcp import tunnel_setup

    def launcher(routing):
        return tunnel_setup.launcher_text(taskweave_exe="E:/tw/taskweave.exe", workspace="E:/ws", jobs_dir="E:/jobs",
                                          folder_routing=routing)

    assert 'set "TASKWEAVE_FOLDER_ROUTING=explicit"' in launcher("explicit")
    assert "TASKWEAVE_FOLDER_ROUTING" not in launcher("prompt") and "TASKWEAVE_FOLDER_ROUTING" not in launcher(None)
    with pytest.raises(tunnel_setup.LauncherError):
        launcher("guess")
    drift = tunnel_setup.launcher_drift(launcher(None), {"TASKWEAVE_WORKSPACE": "E:/ws",
                                                         "TASKWEAVE_FOLDER_ROUTING": "explicit"})
    assert drift == ["folder routing: the launcher has prompt, the saved settings have explicit"]


# ------------------------------------------------------------------ unknown folder hint

def test_an_unknown_folder_argument_suggests_the_folder_holding_the_prompts_path(manager, dirs):
    m = manager()
    path = dirs["alpha"] / "vendor-proposals"  # never created: the hint reads the prompt as text only
    with pytest.raises(JobError) as exc:
        m.submit(f"Summarise {path}", folder="vendor-proposals")
    assert exc.value.code == "unknown_folder"
    assert "Unknown folder. Choose one of:" in exc.value.message
    assert "working folder 'alpha': omit folder and the path chooses it, or pass folder='alpha'" in exc.value.message
    assert not path.exists()
    assert m.list_jobs() == []
    # Following the hint works: omitted, the path picks the folder.
    assert m.submit(f"Summarise {path}")["folder"] == "alpha"


def test_the_hint_names_the_innermost_folder(manager, dirs):
    with pytest.raises(JobError, match="working folder 'Inner'"):
        manager().submit(f"Read {dirs['alpha/inner'] / 'x.txt'}", folder="x")


def test_no_hint_without_a_path_in_a_working_folder(manager, dirs, tmp_path):
    m = manager()
    for prompt in ("plain text", f"Read {tmp_path / 'elsewhere' / 'x.txt'}",
                   f"Compare {dirs['alpha'] / 'a'} and {dirs['beta'] / 'b'}"):
        with pytest.raises(JobError) as exc:
            m.submit(prompt, folder="nope")
        assert exc.value.code == "unknown_folder" and "working folder" not in exc.value.message


def test_a_path_is_still_never_accepted_as_the_folder_argument(manager, dirs):
    with pytest.raises(JobError) as exc:
        manager().submit(f"Read {dirs['alpha'] / 'x'}", folder=str(dirs["alpha"]))
    assert exc.value.code == "unknown_folder" and "folder='alpha'" in exc.value.message


def test_explicit_routing_hints_only_the_argument(manager, dirs):
    with pytest.raises(JobError) as exc:
        manager(folder_routing="explicit").submit(f"Read {dirs['alpha'] / 'x'}", folder="x")
    assert "pass folder='alpha'" in exc.value.message and "omit folder" not in exc.value.message


def test_the_description_tells_clients_to_let_a_path_choose():
    from taskweave_mcp.server import PROMPT_FOLDER_RULES

    assert "When the user gives a path, omit folder and let the path choose it" in " ".join(PROMPT_FOLDER_RULES.split())
