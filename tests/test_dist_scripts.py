"""scripts/check_dist.py and scripts/smoke_installed.py.

check_dist is proven here with hand-made archives (good ones pass, each kind of bad one fails).
smoke_installed needs an installed wheel, so here it is only checked for safe failure; it runs for
real in CI and in the clean-environment verification.
"""

import importlib.util
import io
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


cd = load("check_dist")
VERSION = "0.1.0"
DIST_INFO = f"taskweave_mcp-{VERSION}.dist-info"


def metadata(**overrides):
    fields = {
        "Metadata-Version": "2.4", "Name": "taskweave-mcp", "Version": VERSION,
        "Summary": "TaskWeave runs long tasks in the background.", "Keywords": "taskweave,mcp",
        "Requires-Python": ">=3.10",
    }
    fields.update(overrides)
    lines = [f"{k}: {v}" for k, v in fields.items() if v is not None]
    lines += ["Project-URL: Homepage, https://github.com/subhash7476/TaskWeave",
              "Project-URL: Repository, https://github.com/subhash7476/TaskWeave",
              "Project-URL: Issues, https://github.com/subhash7476/TaskWeave/issues"]
    return "\n".join(lines) + "\n\n# TaskWeave\n\nThe old name claude-research-bridge is mentioned here on purpose.\n"


def entry_points(scripts=None):
    scripts = cd.EXPECTED_SCRIPTS if scripts is None else scripts
    return "[console_scripts]\n" + "".join(f"{k} = {v}\n" for k, v in scripts.items())


def good_wheel_files():
    files = {name: "" for name in cd.WHEEL_REQUIRED}
    files[f"{cd.PACKAGE}/__init__.py"] = f'__version__ = "{VERSION}"\n'
    files[f"{DIST_INFO}/METADATA"] = metadata()
    files[f"{DIST_INFO}/entry_points.txt"] = entry_points()
    files[f"{DIST_INFO}/WHEEL"] = "Wheel-Version: 1.0\n"
    files[f"{DIST_INFO}/RECORD"] = ""
    return files


def good_sdist_files():
    files = {name: "" for name in cd.SDIST_REQUIRED}
    files["PKG-INFO"] = metadata()
    return files


def write_wheel(tmp_path, files, name=f"taskweave_mcp-{VERSION}-py3-none-any.whl"):
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as z:
        for member, text in files.items():
            z.writestr(member, text)
    return path


def write_sdist(tmp_path, files, root=f"taskweave_mcp-{VERSION}", name=f"taskweave_mcp-{VERSION}.tar.gz"):
    path = tmp_path / name
    with tarfile.open(path, "w:gz") as t:
        for member, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(f"{root}/{member}")
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return path


def mentions(problems, text):
    return any(text in p for p in problems)


# ------------------------------------------------------------------ check_dist: wheel

def test_a_good_wheel_passes(tmp_path):
    assert cd.check_wheel(write_wheel(tmp_path, good_wheel_files())) == []


@pytest.mark.parametrize("extra", [
    "tests/test_x.py", "docs/architecture/notes.md", "reference/proto.py", "CLAUDE.md",
    f"{cd.PACKAGE}/__pycache__/x.pyc", f"{cd.PACKAGE}/secret.pem", "scripts/check_dist.py",
])
def test_wheel_rejects_files_that_must_not_ship(tmp_path, extra):
    files = good_wheel_files()
    files[extra] = "x"
    assert cd.check_wheel(write_wheel(tmp_path, files))


def test_wheel_rejects_a_missing_required_file(tmp_path):
    files = good_wheel_files()
    del files[f"{cd.PACKAGE}/viewer_page.html"]
    assert mentions(cd.check_wheel(write_wheel(tmp_path, files)), "missing taskweave_mcp/viewer_page.html")


def test_wheel_rejects_a_shim_that_grew(tmp_path):
    files = good_wheel_files()
    files[f"{cd.SHIM}/config.py"] = ""
    assert mentions(cd.check_wheel(write_wheel(tmp_path, files)), "shim must be exactly")


@pytest.mark.parametrize("override,expected", [
    ({"Name": "claude-research-bridge"}, "Name is"),
    ({"Summary": "A research bridge."}, "does not mention TaskWeave"),
    ({"Summary": "TaskWeave, formerly claude-research-bridge."}, "Summary contains a pre-rename name"),
    ({"Keywords": "claude_research_bridge"}, "Keywords contains a pre-rename name"),
    ({"Requires-Python": None}, "Requires-Python is missing"),
    ({"Version": "9.9.9"}, "does not match"),
])
def test_wheel_rejects_bad_metadata(tmp_path, override, expected):
    files = good_wheel_files()
    files[f"{DIST_INFO}/METADATA"] = metadata(**override)
    assert mentions(cd.check_wheel(write_wheel(tmp_path, files)), expected)


def test_readme_text_inside_metadata_may_mention_the_old_name(tmp_path):
    assert "claude-research-bridge" in metadata()
    assert cd.check_wheel(write_wheel(tmp_path, good_wheel_files())) == []


@pytest.mark.parametrize("scripts", [
    {k: v for k, v in cd.EXPECTED_SCRIPTS.items() if k != "claude-research-bridge"},
    {**cd.EXPECTED_SCRIPTS, "extra-tool": "taskweave_mcp.x:main"},
    {**cd.EXPECTED_SCRIPTS, "taskweave": "claude_research_bridge.__main__:main"},
])
def test_wheel_rejects_the_wrong_console_scripts(tmp_path, scripts):
    files = good_wheel_files()
    files[f"{DIST_INFO}/entry_points.txt"] = entry_points(scripts)
    assert mentions(cd.check_wheel(write_wheel(tmp_path, files)), "console scripts are")


# ------------------------------------------------------------------ check_dist: sdist

def test_a_good_sdist_passes(tmp_path):
    assert cd.check_sdist(write_sdist(tmp_path, good_sdist_files())) == []


@pytest.mark.parametrize("extra", [
    "docs/architecture/naming.md", "reference/claude_research_job_server.py", "CLAUDE.md",
    "docs/prototype-notes.md", ".env", ".github/workflows/ci.yml", ".venv/pyvenv.cfg", "dist/x.whl",
    "src/taskweave_mcp/__pycache__/a.pyc",
])
def test_sdist_rejects_files_that_must_not_ship(tmp_path, extra):
    files = good_sdist_files()
    files[extra] = "x"
    assert cd.check_sdist(write_sdist(tmp_path, files))


def test_sdist_keeps_the_env_example(tmp_path):
    assert ".env.example" in cd.SDIST_REQUIRED
    assert cd.check_sdist(write_sdist(tmp_path, good_sdist_files())) == []


def test_sdist_rejects_a_missing_required_file(tmp_path):
    files = good_sdist_files()
    del files["README.md"]
    assert mentions(cd.check_sdist(write_sdist(tmp_path, files)), "missing README.md")


def test_sdist_rejects_bad_metadata(tmp_path):
    files = good_sdist_files()
    files["PKG-INFO"] = metadata(Name="claude-research-bridge")
    assert mentions(cd.check_sdist(write_sdist(tmp_path, files)), "Name is")


# ------------------------------------------------------------------ check_dist: command line

def run_cli(*args):
    return subprocess.run([sys.executable, str(SCRIPTS / "check_dist.py"), *args],
                          capture_output=True, text=True, timeout=60)


def test_command_line_passes_a_good_directory(tmp_path):
    write_wheel(tmp_path, good_wheel_files())
    write_sdist(tmp_path, good_sdist_files())
    proc = run_cli(str(tmp_path))
    assert proc.returncode == 0
    assert "PASS wheel" in proc.stdout and "PASS sdist" in proc.stdout


def test_command_line_fails_a_bad_directory_and_lists_the_problems(tmp_path):
    files = good_wheel_files()
    files["docs/architecture/x.md"] = "x"
    write_wheel(tmp_path, files)
    write_sdist(tmp_path, good_sdist_files())
    proc = run_cli(str(tmp_path))
    assert proc.returncode == 1
    assert "FAIL wheel" in proc.stdout and "architecture" in proc.stdout and "PASS sdist" in proc.stdout


def test_command_line_usage_errors(tmp_path):
    assert run_cli().returncode == 2
    assert run_cli(str(tmp_path / "missing")).returncode == 2
    assert run_cli(str(tmp_path)).returncode == 2  # no archives at all
    write_wheel(tmp_path, good_wheel_files())
    write_sdist(tmp_path, good_sdist_files())
    write_wheel(tmp_path, good_wheel_files(), name="other-1.0-py3-none-any.whl")
    assert run_cli(str(tmp_path)).returncode == 2  # two wheels


def test_extra_archives_are_reported_as_stale(tmp_path):
    write_wheel(tmp_path, good_wheel_files())
    write_wheel(tmp_path, good_wheel_files(), name="other-1.0-py3-none-any.whl")
    write_sdist(tmp_path, good_sdist_files())
    with pytest.raises(SystemExit) as caught:
        cd.find_archives(tmp_path)
    assert "stale artifacts" in str(caught.value)


# ------------------------------------------------------------------ smoke_installed

def test_smoke_script_fails_safely_without_its_inputs(tmp_path):
    script = str(SCRIPTS / "smoke_installed.py")
    missing_arg = subprocess.run([sys.executable, script], capture_output=True, text=True, timeout=60)
    assert missing_arg.returncode == 2
    bad_path = subprocess.run([sys.executable, script, "--fake-claude", str(tmp_path / "nope.py")],
                              capture_output=True, text=True, timeout=60)
    assert bad_path.returncode == 2 and "Not a file" in bad_path.stderr


def test_smoke_script_imports_cleanly_and_lists_the_documented_commands():
    smoke = load("smoke_installed")
    assert smoke.SCRIPTS == cd.EXPECTED_SCRIPTS
    assert len(smoke.TOOLS) == 15  # the task names and the older research names (review item 5.2)
