"""Structural guards for .github/workflows/ci.yml.

CI itself can only be proven by running it, so these tests catch the mistakes that are visible in
the file: a second runner or an operating-system matrix creeping back, an automatic trigger that
would spend minutes on every pull request or push, a dropped Python version, a smoke test that would
run inside the checkout, a step that points at a script that no longer exists. They read the file as
text on purpose: PyYAML is not a dependency of this project.

The design they hold the workflow to: one Ubuntu job, started only by hand, that checks hygiene,
builds and checks the archives, runs the tests on Python 3.10 and 3.13 and smoke-tests the installed
wheel on both. Windows is tested locally and macOS by a manually started Azure Pipelines run
(README, "Releasing (maintainer)"), so neither belongs in this workflow.
"""

import os
import re
import shlex
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
MAINTAINERS = (ROOT / "docs" / "maintainers" / "releasing.md").read_text(encoding="utf-8")  # review item 2.2
CLAUDE_MD = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
PYPROJECT = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
STALE = re.compile(r"claude[-_ ]research[-_ ]bridge|CLAUDE_BRIDGE|MODEL_CLI", re.I)
PYTHONS = ["3.10", "3.13"]
HEADER = WORKFLOW.split("\njobs:\n", 1)[0]
CODE = "\n".join(line for line in WORKFLOW.splitlines() if not line.lstrip().startswith("#"))


def jobs():
    """job name -> its text (everything under `jobs:` at two-space indentation)."""
    body = WORKFLOW.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([\w-]+):\s*$", body, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


def steps():
    """The validate job's steps in order, each as its text."""
    return re.split(r"^      - ", jobs()["validate"].split("\n    steps:\n", 1)[1], flags=re.M)[1:]


def steps_with(text):
    return [(i, s) for i, s in enumerate(steps()) if text in s]


def interpreter(version):
    """The setup-python step id for a version, e.g. py310 for 3.10."""
    return "py" + version.replace(".", "")


def test_one_job_on_one_ubuntu_runner():
    assert set(jobs()) == {"validate"}
    assert re.findall(r"runs-on: (\S+)", WORKFLOW) == ["ubuntu-latest"]
    for gone in ("matrix", "windows", "macos", "needs:"):
        assert gone not in CODE.lower(), gone


def test_runs_only_when_started_by_hand():
    assert re.search(r"^on:\n  workflow_dispatch:\n\n", HEADER, re.M)
    assert re.findall(r"^  (\w+):", HEADER.split("\non:\n", 1)[1].split("\n\n", 1)[0], re.M) == ["workflow_dispatch"]
    for trigger in ("push", "pull_request", "pull_request_target", "schedule", "workflow_run", "release"):
        assert not re.search(rf"^\s*{trigger}:", CODE, re.M), trigger


def test_starting_it_again_cancels_the_run_in_progress_on_that_branch():
    match = re.search(r"^concurrency:\n  group: (.+)\n  cancel-in-progress: (.+)$", HEADER, re.M)
    assert match, "concurrency block not found"
    assert match.group(1) == "ci-${{ github.ref }}"
    assert match.group(2) == "true"


def test_the_workflow_token_is_read_only():
    assert re.search(r"^permissions:\n  contents: read$", HEADER, re.M)
    assert len(re.findall(r"^\s*permissions:", WORKFLOW, re.M)) == 1
    assert "write" not in HEADER.split("permissions:", 1)[1].split("\n\n", 1)[0]


def test_no_secrets_or_credentials_reach_the_workflow():
    for needle in ("secrets.", "GITHUB_TOKEN", "API_KEY", "_TOKEN", "ANTHROPIC"):
        assert needle not in WORKFLOW, needle


def hygiene_script():
    """The hygiene step's shell script, dedented."""
    [(_, hygiene)] = steps_with("git grep")
    return textwrap.dedent(hygiene.split("run: |\n", 1)[1])


def hygiene_command():
    [command] = [line for line in hygiene_script().splitlines() if line.startswith("git grep")]
    return command


def test_hygiene_keeps_its_pattern_and_exclusions():
    # The drive-letter parts are written in pieces so that this file never contains a string the
    # hygiene grep itself matches (tests/ is not excluded from it).
    pattern = ("D:" + "\\\\" + "|C:" + "\\\\" + r"Users|tunnel_([a-z0-9]{4}_)?[a-z0-9]{32}|"
               r"sk-(proj|svcacct|admin)-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{40,}")
    assert hygiene_command() == (
        f"git grep -nE '{pattern}' "
        r"-- . ':!reference' ':!CLAUDE.md' ':!docs/prototype-notes.md' ':!.github' || status=$?"
    )


def test_the_repository_passes_its_own_hygiene_check():
    """Runs the step's git grep with the arguments bash would pass it (no shell rewriting them)."""
    if not (ROOT / ".git").exists() or not shutil.which("git"):
        pytest.skip("not a git checkout")
    argv = shlex.split(hygiene_command().split(" || ", 1)[0])
    result = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert result.returncode == 1, result.stdout + result.stderr  # 1: scanned, nothing found


def test_hygiene_tells_a_match_from_a_clean_scan_from_a_failed_scan():
    script = hygiene_script()
    assert script.startswith("set -u\nstatus=0\n")
    branches = re.findall(r'^  (\S+)\) (.*?) ;;$', script.split('case "$status" in\n', 1)[1], re.M)
    assert [label for label, _ in branches] == ["0", "1", "*"]
    found, clean, failed = (action for _, action in branches)
    assert "Found personal paths" in found and found.endswith("exit 1")
    assert "exit" not in clean
    assert "scan itself failed" in failed and "$status" in failed and failed.endswith("exit 1")


def git_bash():
    """A bash to run the hygiene script with: Git for Windows' own bash on Windows (never WSL)."""
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    candidates = [parent / "bin" / "bash.exe" for parent in Path(git).resolve().parents] if git else []
    return next((str(c) for c in candidates if c.is_file()), None)


@pytest.mark.parametrize("git_status, passes, message", [
    (0, False, "Found personal paths or tunnel identifiers"),
    (1, True, "No personal paths or tunnel identifiers found"),
    (2, False, "The hygiene scan itself failed (git grep exit status 2)"),
    (128, False, "The hygiene scan itself failed (git grep exit status 128)"),
])
def test_hygiene_outcome_for_each_git_grep_exit_status(git_status, passes, message):
    bash = git_bash()
    if not bash:
        pytest.skip("no bash to run the hygiene script with")
    fake_git = f"git() {{ echo 'fake git grep output'; return {git_status}; }}\n"
    # The same options GitHub Actions uses for `shell: bash`.
    result = subprocess.run([bash, "--noprofile", "--norc", "-eo", "pipefail", "-c", fake_git + hygiene_script()],
                            capture_output=True, text=True, timeout=60)
    assert (result.returncode == 0) is passes, result
    assert message in result.stdout


def test_ci_pythons_are_the_oldest_supported_and_the_newest_tested():
    versions = [re.search(r'python-version: "([\d.]+)"', s).group(1) for _, s in steps_with("actions/setup-python")]
    assert versions == PYTHONS
    for version, (_, step) in zip(PYTHONS, steps_with("actions/setup-python"), strict=False):
        assert f"id: {interpreter(version)}\n" in step
    minimum = re.search(r'^requires-python\s*=\s*">=([\d.]+)"', PYPROJECT, re.M).group(1)
    assert PYTHONS[0] == minimum


def test_the_tests_run_on_both_pythons_with_the_stub_and_report_both():
    tests = steps_with("-m pytest")
    assert len(tests) == len(PYTHONS)
    for version, (_, step) in zip(PYTHONS, tests, strict=False):
        assert f"Test on Python {version}" in step
        assert f"PY: ${{{{ steps.{interpreter(version)}.outputs.python-path }}}}" in step
        assert '"$PY" -m pip install -e ".[dev]"' in step and '"$PY" -m pytest -v' in step
        assert "if: ${{ !cancelled() }}" in step  # one Python's failure never hides the other's result


def test_build_checks_the_archives_from_the_untouched_checkout_before_the_smoke_tests():
    [(build_at, build)] = steps_with("-m build")
    for needed in ('"$PY" -m build', '"$PY" -m twine check dist/*', '"$PY" scripts/check_dist.py dist'):
        assert needed in build, needed
    assert build.index("-m build") < build.index("twine check") < build.index("check_dist.py")
    assert "id: build\n" in build
    assert all(build_at < i for i, _ in steps_with("pip install -e"))  # no install has touched the checkout yet
    assert all(build_at < i for i, _ in steps_with("smoke_installed.py"))


def test_smoke_installs_the_built_wheel_on_both_pythons_and_runs_outside_the_checkout():
    smokes = steps_with("smoke_installed.py")
    assert len(smokes) == len(PYTHONS)
    for version, (_, step) in zip(PYTHONS, smokes, strict=False):
        env = f"clean-env-{version}"
        assert f"PY: ${{{{ steps.{interpreter(version)}.outputs.python-path }}}}" in step
        assert f'"$PY" -m venv {env}\n' in step                                 # a new environment
        assert f'{env}/bin/python -m pip install "$GITHUB_WORKSPACE"/dist/*.whl' in step  # the wheel
        assert "-e ." not in step and "-e \"" not in step                       # never the checkout
        assert "working-directory: ${{ runner.temp }}" in step                  # not the checkout
        assert re.search(
            rf'{env}/bin/python "\$GITHUB_WORKSPACE/scripts/smoke_installed\.py" '
            r'--fake-claude "\$GITHUB_WORKSPACE/tests/fake_claude\.py"', step)
        assert "if: ${{ !cancelled() && steps.build.outcome == 'success' }}" in step


def test_failures_are_never_masked():
    assert "continue-on-error" not in WORKFLOW and "|| true" not in WORKFLOW
    for step in steps():
        if "run: |" in step:
            assert re.search(r"run: \|\n\s+set -e?u\n", step), step.splitlines()[0]


def test_every_step_reference_names_a_real_step():
    ids = set(re.findall(r"^\s+id: (\w+)$", WORKFLOW, re.M))
    assert ids == {interpreter(v) for v in PYTHONS} | {"build"}
    assert set(re.findall(r"steps\.(\w+)\.", WORKFLOW)) <= ids


def test_actions_are_pinned_to_a_major_version():
    uses = re.findall(r"uses: (\S+)", WORKFLOW)
    assert uses and all(re.fullmatch(r"actions/[\w-]+@v\d+", u) for u in uses), uses


def test_files_the_workflow_runs_exist():
    for path in sorted(set(re.findall(r"(scripts/[\w.]+\.py|tests/[\w.]+\.py)", WORKFLOW))):
        assert (ROOT / path).is_file(), path


def test_ci_lints_with_ruff_before_the_build():
    [(lint_at, lint)] = steps_with("-m ruff check")
    assert '"$PY" -m ruff check src tests scripts' in lint
    assert 'if: ${{ !cancelled() }}' in lint
    [(build_at, _)] = steps_with("-m build")
    assert lint_at < build_at


def test_no_pre_rename_names_and_no_real_cli_in_the_workflow():
    assert not STALE.search(WORKFLOW)
    assert "verify_permissions" not in WORKFLOW


def test_plain_file_hygiene():
    assert "\t" not in WORKFLOW and "\r" not in WORKFLOW and WORKFLOW.endswith("\n")


def test_readme_describes_what_ci_does():
    section = MAINTAINERS.split("# Releasing (maintainer)", 1)[1]
    for phrase in ("Run workflow", "scripts/check_dist.py", "clean environment", "Python 3.10 and 3.13",
                   "one Ubuntu job", "only when started by hand", "Windows", "macOS"):
        assert phrase in section, phrase


def test_docs_no_longer_promise_automatic_github_runs():
    for text in (README, MAINTAINERS, CLAUDE_MD):
        assert "Windows/macOS/Linux matrix in GitHub Actions" not in text
        assert "runs on pushes to `main`" not in text
        assert "Run `pytest` on Windows, macOS and Linux (CI)" not in text
        assert "on every pull request into `main`" not in text
        assert "pull request CI" not in text
