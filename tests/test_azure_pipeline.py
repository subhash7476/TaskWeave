"""Structural guards for the manually started Azure Pipelines run (.azure/pipeline.yml).

Azure can only be proven by running it, so these tests catch the mistakes that are visible in the
files: a trigger that would start runs (and spend the monthly free minutes) on its own, a Windows
job, the Linux job running without being asked for, a timeout over the free tier's 60 minutes, a
dropped Python version, a smoke test that would run inside the checkout or before a good build.
They read the files as text on purpose: PyYAML is not a dependency of this project.

The design: one macOS job (Python 3.10 and 3.13: build and check the archives, run the tests,
smoke-test the installed wheel) and, only when the includeLinux parameter is ticked, the same steps
on Ubuntu. Both jobs share .azure/validate-steps.yml.
"""

import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PIPELINE = (ROOT / ".azure" / "pipeline.yml").read_text(encoding="utf-8")
STEPS_FILE = (ROOT / ".azure" / "validate-steps.yml").read_text(encoding="utf-8")
CI_TESTS = (ROOT / "tests" / "test_ci_workflow.py").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
MAINTAINERS = (ROOT / "docs" / "maintainers" / "releasing.md").read_text(encoding="utf-8")  # review item 2.2
CLAUDE_MD = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
PYPROJECT = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
PYTHONS = ["3.10", "3.13"]
BUILD_OK = "and(succeededOrFailed(), eq(variables['BUILD_OK'], 'true'))"


def code(text):
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def steps():
    """The shared steps in order, each as its text starting at its key (bash:, task:, checkout:)."""
    body = STEPS_FILE.split("\nsteps:\n", 1)[1]
    return re.split(r"^\s+- (?=bash:|task:|checkout:)", body, flags=re.M)[1:]


def steps_with(text):
    return [(i, s) for i, s in enumerate(steps()) if text in s]


def interpreter(version):
    """The UsePythonVersion step name for a version, e.g. py310 for 3.10."""
    return "py" + version.replace(".", "")


def script(step):
    """A bash step's script, dedented."""
    lines = step.split("\n")
    assert lines[0] == "bash: |", lines[0]
    indent = re.match(r"\s*", lines[1]).group(0)
    body = []
    for line in lines[1:]:
        if line.strip() and not line.startswith(indent):
            break
        body.append(line)
    return textwrap.dedent("\n".join(body)).strip() + "\n"


def test_it_never_starts_on_its_own():
    assert re.search(r"^trigger: none$", PIPELINE, re.M)
    assert re.search(r"^pr: none$", PIPELINE, re.M)
    for key in ("schedules:", "resources:", "trigger:", "pr:"):
        assert len(re.findall(rf"^\s*{key}", code(PIPELINE) + "\n" + code(STEPS_FILE), re.M)) == (
            1 if key in ("trigger:", "pr:") else 0), key


def test_macos_always_and_linux_only_when_asked_and_never_windows():
    assert "windows" not in (code(PIPELINE) + code(STEPS_FILE)).lower()
    assert re.findall(r"vmImage: (\S+)", PIPELINE) == ["macOS-15", "ubuntu-latest"]  # macOS pinned, not -latest
    macos, linux = re.split(r"^  - job: ", PIPELINE.split("\njobs:\n", 1)[1], flags=re.M)[1:]
    assert macos.startswith("macos\n") and "vmImage: macOS-15\n" in macos
    assert "ubuntu" not in macos and "condition:" not in macos  # macOS always runs
    assert linux.startswith("linux\n") and "vmImage: ubuntu-latest" in linux
    assert "\n    condition: ${{ eq(parameters.includeLinux, true) }}\n" in linux
    [parameter] = [p for p in PIPELINE.split("\nparameters:\n", 1)[1].split("\n\n", 1)[0].split("  - ")
                   if p.startswith("name: includeLinux\n")]
    assert [line.strip() for line in parameter.splitlines() if line.strip().startswith(("type:", "default:"))] == [
        "type: boolean", "default: false"]


def test_every_job_has_a_timeout_within_the_free_tier():
    jobs = re.findall(r"^\s+- job: (\w+)", PIPELINE, re.M)
    timeouts = [int(t) for t in re.findall(r"timeoutInMinutes: (\d+)", PIPELINE)]
    assert jobs == ["macos", "linux"] and len(timeouts) == len(jobs)
    assert all(0 < t <= 60 for t in timeouts)


def test_both_jobs_run_the_shared_steps():
    assert PIPELINE.count("- template: validate-steps.yml\n") == 2
    assert "parameters:" not in STEPS_FILE.split("\nsteps:\n", 1)[0]


def test_ci_pythons_are_the_oldest_supported_and_the_newest_tested():
    versions = [re.search(r'versionSpec: "([\d.]+)"', s).group(1) for _, s in steps_with("UsePythonVersion@0")]
    assert versions == PYTHONS
    minimum = re.search(r'^requires-python\s*=\s*">=([\d.]+)"', PYPROJECT, re.M).group(1)
    assert PYTHONS[0] == minimum
    for version in PYTHONS:
        name, interp = interpreter(version), f'"$PYTHON_LOCATION/bin/python{version}"'
        [(use_at, use)] = [(i, s) for i, s in steps_with("UsePythonVersion@0") if version in s]
        [(venv_at, venv)] = steps_with(f'-m venv "$AGENT_TEMPDIRECTORY/py{version}"')
        assert f"\n    name: {name}\n" in use
        assert venv_at == use_at + 1
        assert f"\n    env:\n      PYTHON_LOCATION: $({name}.pythonLocation)\n" in venv  # that task's own Python
        assert script(venv) == (  # the version is checked before any environment exists
            f"set -eu\n{interp} -c 'import sys; assert sys.version_info[:2] == ({version.replace('.', ', ')}), "
            f"sys.version'\n{interp} -m venv \"$AGENT_TEMPDIRECTORY/py{version}\"\n")


def test_no_step_uses_whatever_python_is_on_path():
    for _, step in steps_with("bash: |"):
        for line in script(step).splitlines():
            assert not re.match(r"\s*python[\d.]*\s", line), line


def git_bash():
    """A bash to run step scripts with: Git for Windows' own bash on Windows (never WSL)."""
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    candidates = [parent / "bin" / "bash.exe" for parent in Path(git).resolve().parents] if git else []
    return next((str(c) for c in candidates if c.is_file()), None)


def run_venv_step(version, python_location, temp):
    """Run the step that creates the environment for `version`, as the agent would."""
    [(_, venv)] = steps_with(f'-m venv "$AGENT_TEMPDIRECTORY/py{version}"')
    env = dict(os.environ, PYTHON_LOCATION=str(python_location), AGENT_TEMPDIRECTORY=str(temp))
    return subprocess.run([git_bash(), "--noprofile", "--norc", "-c", script(venv)],
                          env=env, capture_output=True, text=True, timeout=300)


def fake_toolcache(tmp_path, version):
    """A pythonLocation whose bin/python<version> is really the Python running these tests."""
    bin_dir = tmp_path / "toolcache" / "bin"
    bin_dir.mkdir(parents=True)
    wrapper = bin_dir / f"python{version}"
    wrapper.write_bytes(f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "$@"\n'.encode())
    wrapper.chmod(0o755)
    return bin_dir.parent


def test_a_failed_python_setup_creates_no_environment_and_fails(tmp_path):
    if not git_bash():
        pytest.skip("no bash to run the step script with")
    running = f"{sys.version_info[0]}.{sys.version_info[1]}"
    other = next(v for v in PYTHONS if v != running)
    # The task failed: its pythonLocation output was never set, so the macro stays unexpanded.
    result = run_venv_step(other, f"$({interpreter(other)}.pythonLocation)", tmp_path)
    assert result.returncode != 0 and not (tmp_path / f"py{other}").exists(), result
    # The location holds another version than the step expects.
    result = run_venv_step(other, fake_toolcache(tmp_path, other), tmp_path)
    assert result.returncode != 0 and not (tmp_path / f"py{other}").exists(), result
    assert "AssertionError" in result.stderr


def test_a_good_python_setup_creates_the_environment(tmp_path):
    running = f"{sys.version_info[0]}.{sys.version_info[1]}"
    if running not in PYTHONS or not git_bash():
        pytest.skip(f"needs bash and Python {' or '.join(PYTHONS)} (running {running})")
    result = run_venv_step(running, fake_toolcache(tmp_path, running), tmp_path)
    assert result.returncode == 0, result
    assert (tmp_path / f"py{running}" / "pyvenv.cfg").is_file()


def test_build_checks_the_archives_from_the_untouched_checkout_before_anything_installs_into_it():
    [(build_at, build)] = steps_with("-m build")
    assert script(build) == (
        'set -eu\nPY="$AGENT_TEMPDIRECTORY/py3.13/bin/python"\n"$PY" -m pip install build twine\n'
        '"$PY" -m build\n"$PY" -m twine check dist/*\n"$PY" scripts/check_dist.py dist\n'
        'echo "##vso[task.setvariable variable=BUILD_OK]true"\n')
    assert all(build_at < i for i, _ in steps_with("pip install -e"))
    assert all(build_at < i for i, _ in steps_with("smoke_installed.py"))


def test_the_tests_run_on_both_pythons_with_the_stub_and_report_both():
    tests = steps_with("-m pytest")
    assert len(tests) == len(PYTHONS)
    for version, (_, step) in zip(PYTHONS, tests, strict=False):
        assert f"Test on Python {version}" in step
        assert script(step) == (f'set -eu\nPY="$AGENT_TEMPDIRECTORY/py{version}/bin/python"\n'
                                '"$PY" -m pip install -e ".[dev]"\n"$PY" -m pytest -v\n')
        assert "condition: succeededOrFailed()" in step  # one Python's failure never hides the other's


def test_the_hygiene_scan_runs_inside_the_test_suite():
    assert "def test_the_repository_passes_its_own_hygiene_check():" in CI_TESTS
    assert "git grep" not in code(STEPS_FILE) and "git grep" not in code(PIPELINE)


def test_smoke_installs_the_built_wheel_on_both_pythons_and_runs_outside_the_checkout():
    smokes = steps_with("smoke_installed.py")
    assert len(smokes) == len(PYTHONS)
    for version, (_, step) in zip(PYTHONS, smokes, strict=False):
        env = f"clean-env-{version}"
        assert script(step) == (
            f'set -eu\n"$AGENT_TEMPDIRECTORY/py{version}/bin/python" -m venv {env}\n'
            f'{env}/bin/python -m pip install "$BUILD_SOURCESDIRECTORY"/dist/*.whl\n'
            f'{env}/bin/python "$BUILD_SOURCESDIRECTORY/scripts/smoke_installed.py" '
            '--fake-claude "$BUILD_SOURCESDIRECTORY/tests/fake_claude.py"\n')
        assert "workingDirectory: $(Agent.TempDirectory)\n" in step
        assert f"condition: {BUILD_OK}\n" in step


def test_every_step_runs_unless_the_run_was_cancelled():
    for step in steps()[1:]:
        assert re.search(r"condition: (succeededOrFailed\(\)|" + re.escape(BUILD_OK) + r")\n", step), step[:60]


def test_failures_are_never_masked():
    both = PIPELINE + STEPS_FILE
    assert "continueOnError" not in both and "|| true" not in both and "failOnStderr" not in both
    for _, step in steps_with("bash: |"):
        assert script(step).startswith("set -eu\n"), step[:60]


def test_no_secrets_or_credentials_reach_the_pipeline():
    both = PIPELINE + STEPS_FILE
    for needle in ("AccessToken", "githubToken", "persistCredentials", "secret", "_TOKEN", "API_KEY", "ANTHROPIC"):
        assert needle.lower() not in both.lower(), needle


def test_files_the_pipeline_runs_exist():
    assert (ROOT / ".azure" / "validate-steps.yml").is_file()
    for path in sorted(set(re.findall(r"(scripts/[\w.]+\.py|tests/[\w.]+\.py)", STEPS_FILE))):
        assert (ROOT / path).is_file(), path


def test_plain_file_hygiene():
    for text in (PIPELINE, STEPS_FILE):
        assert "\t" not in text and "\r" not in text and text.endswith("\n")


def test_docs_describe_how_to_set_it_up_and_run_it():
    section = MAINTAINERS.split("# Releasing (maintainer)", 1)[1]
    for phrase in ("`.azure/pipeline.yml`", "Existing Azure Pipelines YAML file", "*Save*",
                   "Also run the Linux checks", "paid parallel jobs", "600"):
        assert phrase in section, phrase
    assert "not part of this repository yet" not in README
    assert "`.azure/pipeline.yml`" in CLAUDE_MD
