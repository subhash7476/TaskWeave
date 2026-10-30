"""Structural guards for .github/workflows/ci.yml.

CI itself can only be proven by running it, so these tests catch the mistakes that are visible in
the file: a missing job, a dropped operating system or Python version, a smoke test that would run
inside the checkout, a step that points at a script that no longer exists. They read the file as
text on purpose: PyYAML is not a dependency of this project.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
PYPROJECT = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
STALE = re.compile(r"claude[-_ ]research[-_ ]bridge|CLAUDE_BRIDGE|MODEL_CLI", re.I)
SYSTEMS = {"ubuntu-latest", "windows-latest", "macos-latest"}


def jobs():
    """job name -> its text (everything under `jobs:` at two-space indentation)."""
    body = WORKFLOW.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([\w-]+):\s*$", body, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


def listed(block, key):
    match = re.search(rf"^\s+{key}:\s*\[(.*?)\]", block, re.M)
    assert match, f"{key} list not found"
    return [item.strip().strip('"') for item in match.group(1).split(",")]


def test_the_expected_jobs_exist():
    assert set(jobs()) == {"test", "hygiene", "build", "smoke"}


def test_triggers_include_manual_runs():
    header = WORKFLOW.split("\njobs:\n", 1)[0]
    assert re.search(r"^on:\n  push:\n    branches: \[main\]\n  pull_request:\n  workflow_dispatch:", header, re.M)


def test_the_workflow_token_is_read_only():
    header = WORKFLOW.split("\njobs:\n", 1)[0]
    assert re.search(r"^permissions:\n  contents: read$", header, re.M)


def test_tests_run_on_three_systems_and_three_pythons():
    block = jobs()["test"]
    assert set(listed(block, "os")) == SYSTEMS
    assert listed(block, "python") == ["3.10", "3.12", "3.13"]
    assert "python -m pytest" in block and "fail-fast: false" in block


def test_the_oldest_ci_python_is_the_oldest_supported_python():
    minimum = re.search(r'^requires-python\s*=\s*">=([\d.]+)"', PYPROJECT, re.M).group(1)
    for name in ("test", "smoke"):
        assert min(listed(jobs()[name], "python"), key=lambda v: tuple(map(int, v.split(".")))) == minimum


def test_build_checks_the_archives_before_uploading_them():
    block = jobs()["build"]
    for needed in ("python -m build", "python -m twine check dist/*", "python scripts/check_dist.py dist"):
        assert needed in block, needed
    assert block.index("scripts/check_dist.py") < block.index("upload-artifact")
    assert re.search(r"needs: \[test, hygiene\]", block)


def test_smoke_installs_the_built_wheel_on_three_systems_and_runs_outside_the_checkout():
    block = jobs()["smoke"]
    assert set(listed(block, "os")) == SYSTEMS
    assert listed(block, "python") == ["3.10", "3.13"]
    assert "needs: [build]" in block
    assert re.search(r"download-artifact@v\d+\n\s+with:\n\s+name: dist", block)
    assert "pip install dist/*.whl" in block                 # the wheel, never `-e .`
    assert "-e ." not in block
    assert "working-directory: ${{ runner.temp }}" in block  # not the checkout
    assert re.search(r'scripts/smoke_installed\.py" --fake-claude "\$GITHUB_WORKSPACE/tests/fake_claude\.py"', block)
    assert "fail-fast: false" in block


def test_smoke_works_on_windows_runners_too():
    block = jobs()["smoke"]
    assert block.count("shell: bash") == 2  # Git Bash exists on Windows runners; no PowerShell/cmd differences
    assert "clean-env/Scripts" in block and "clean-env/bin" in block


def test_every_needs_refers_to_a_real_job():
    for name, block in jobs().items():
        for needed in re.findall(r"needs: \[([^\]]*)\]", block):
            for dependency in (n.strip() for n in needed.split(",")):
                assert dependency in jobs(), f"{name} needs unknown job {dependency}"


def test_actions_are_pinned_to_a_major_version():
    uses = re.findall(r"uses: (\S+)", WORKFLOW)
    assert uses and all(re.fullmatch(r"actions/[\w-]+@v\d+", u) for u in uses), uses


def test_files_the_workflow_runs_exist():
    for path in sorted(set(re.findall(r"(scripts/[\w.]+\.py|tests/[\w.]+\.py)", WORKFLOW))):
        assert (ROOT / path).is_file(), path


def test_no_pre_rename_names_and_no_real_cli_in_the_workflow():
    assert not STALE.search(WORKFLOW)
    assert "verify_permissions" not in WORKFLOW


def test_plain_file_hygiene():
    assert "\t" not in WORKFLOW and "\r" not in WORKFLOW and WORKFLOW.endswith("\n")


def test_readme_describes_what_ci_does():
    section = README.split("## Releasing (maintainer)", 1)[1]
    for phrase in ("Run workflow", "scripts/check_dist.py", "clean environment", "Python 3.10 and 3.13"):
        assert phrase in section, phrase
