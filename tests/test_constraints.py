"""constraints.txt pins every runtime dependency inside its pyproject range, and the installer uses it."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]
CONSTRAINTS = ROOT / "constraints.txt"

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10
    import tomli as tomllib


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


def runtime_requirements() -> list[Requirement]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return [Requirement(text) for text in data["project"]["dependencies"]]


def pins() -> dict[str, list[Requirement]]:
    found: dict[str, list[Requirement]] = {}
    for line in CONSTRAINTS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        req = Requirement(line)
        assert len(req.specifier) == 1 and next(iter(req.specifier)).operator == "==", f"not an exact pin: {line}"
        found.setdefault(canonicalize_name(req.name), []).append(req)
    return found


def test_every_runtime_dependency_is_pinned_inside_its_pyproject_range():
    pinned = pins()
    for req in runtime_requirements():
        name = canonicalize_name(req.name)
        assert name in pinned, f"{req.name} from pyproject.toml has no pin in constraints.txt"
        for pin in pinned[name]:
            version = next(iter(pin.specifier)).version
            assert req.specifier.contains(version, prereleases=True), (
                f"constraints.txt pins {pin.name}=={version}, outside pyproject's {req.specifier}"
            )


def test_the_mcp_sdk_pin_stays_on_the_1x_line():
    for pin in pins()["mcp"]:
        assert next(iter(pin.specifier)).version.startswith("1."), "MCP SDK 2.x broke FastMCP; see CLAUDE.md"


def test_the_header_says_how_to_regenerate_and_matches_the_script():
    make = load_script("make_constraints")
    assert CONSTRAINTS.read_text(encoding="utf-8").startswith(make.HEADER)
    command = make.compile_command("uv")
    assert command[:3] == ["uv", "pip", "compile"] and "--universal" in command
    assert command[command.index("--python-version") + 1] == "3.10"


# ------------------------------------------------------------------ the installer side

ti = load_script("taskweave_install")


@pytest.fixture
def streamed(monkeypatch):
    calls = []
    results = []

    def fake_stream(cmd):
        calls.append(list(cmd))
        return results.pop(0) if results else 0

    monkeypatch.setattr(ti, "_stream", fake_stream)
    return calls, results


def test_install_wheel_passes_the_constraints_to_pip(tmp_path, streamed):
    calls, _ = streamed
    constraints = tmp_path / "constraints.txt"
    ti.install_wheel(Path("py"), tmp_path / "w.whl", (), constraints)
    install = calls[-1]
    assert install[install.index("-c") + 1] == str(constraints) and install[-1] == str(tmp_path / "w.whl")


def test_install_wheel_retries_once_without_the_pins(tmp_path, streamed, capsys):
    calls, results = streamed
    results.extend([0, 1, 0])  # pip upgrade ok, pinned install fails, unpinned install works
    ti.install_wheel(Path("py"), tmp_path / "w.whl", (), tmp_path / "constraints.txt")
    assert "-c" in calls[1] and "-c" not in calls[2]
    assert "not tested with those" in capsys.readouterr().out


def test_install_wheel_still_fails_when_both_attempts_fail(tmp_path, streamed):
    _, results = streamed
    results.extend([0, 1, 1])
    with pytest.raises(ti.InstallError, match="pip install failed"):
        ti.install_wheel(Path("py"), tmp_path / "w.whl", (), tmp_path / "constraints.txt")


def test_find_constraints_checks_the_file_against_the_checksums(tmp_path, capsys):
    folder = tmp_path / "download"
    folder.mkdir()
    assert ti.find_constraints(folder) is None
    pinned = folder / "constraints.txt"
    pinned.write_text("mcp==1.30.0\n", encoding="utf-8")
    assert ti.find_constraints(folder) == pinned
    assert "not checked against a checksum" in capsys.readouterr().out
    (folder / "SHA256SUMS.txt").write_text(f"{ti.sha256_of(pinned)}  constraints.txt\n", encoding="utf-8")
    assert ti.find_constraints(folder) == pinned
    pinned.write_text("mcp==1.0.0\n", encoding="utf-8")  # changed after the checksum was written
    with pytest.raises(ti.InstallError, match="does not match"):
        ti.find_constraints(folder)


def test_find_constraints_prefers_the_wheel_folder_and_skips_links(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    (second / "constraints.txt").write_text("x==1\n", encoding="utf-8")
    try:
        (first / "constraints.txt").symlink_to(second / "constraints.txt")
    except OSError:
        pytest.skip("symbolic links are not available here")
    assert ti.find_constraints(first, second) == second / "constraints.txt"


def test_a_wheelhouse_installs_offline_first_and_skips_the_pip_upgrade(tmp_path, streamed):
    calls, _ = streamed
    house = tmp_path / "wheelhouse"
    ti.install_wheel(Path("py"), tmp_path / "w.whl", (), tmp_path / "constraints.txt", house)
    assert len(calls) == 1, "nothing else runs, not even the pip upgrade (it would need the network)"
    assert "--no-index" in calls[0] and calls[0][calls[0].index("--find-links") + 1] == str(house)
    assert "-c" in calls[0]


def test_a_wheelhouse_that_does_not_fit_falls_back_to_pypi(tmp_path, streamed, capsys):
    calls, results = streamed
    results.extend([1, 0, 0])  # offline fails, pip upgrade ok, pinned install ok
    ti.install_wheel(Path("py"), tmp_path / "w.whl", (), tmp_path / "constraints.txt", tmp_path / "wheelhouse")
    assert "--no-index" in calls[0] and "--no-index" not in calls[2] and "-c" in calls[2]
    assert "do not fit this Python" in capsys.readouterr().out


def test_find_wheelhouse_needs_a_folder_of_wheels(tmp_path):
    assert ti.find_wheelhouse(tmp_path) is None
    (tmp_path / "wheelhouse").mkdir()
    assert ti.find_wheelhouse(tmp_path) is None  # empty
    (tmp_path / "wheelhouse" / "a-1-py3-none-any.whl").write_bytes(b"x")
    assert ti.find_wheelhouse(tmp_path / "missing", tmp_path) == tmp_path / "wheelhouse"


def test_make_wheelhouse_resolves_per_system_and_python_and_downloads_binaries_only():
    make = load_script("make_wheelhouse")
    assert set(make.SYSTEMS) == {"windows-x64", "windows-arm64", "macos-x64", "macos-arm64", "linux-x64",
                                 "linux-arm64"}
    assert make.PYTHONS == ("3.10", "3.11", "3.12", "3.13")
    compile_cmd = make.compile_command("uv", "macos-x64", "3.10", Path("r.txt"))
    assert compile_cmd[compile_cmd.index("--python-platform") + 1] == "x86_64-apple-darwin"
    assert str(ROOT / "constraints.txt") in compile_cmd
    download = make.download_command("windows-x64", "3.12", Path("r.txt"), Path("out"))
    assert "--no-deps" in download and "--only-binary=:all:" in download
    assert download[download.index("--platform") + 1] == "win_amd64"


def test_intel_macs_get_a_cryptography_with_a_wheel():
    """cryptography 49+ ships no Intel-Mac wheel; pip would try to build it from source there."""
    reqs = [r for r in runtime_requirements() if canonicalize_name(r.name) == "cryptography"]
    assert reqs and all(r.marker is not None and "x86_64" in str(r.marker) for r in reqs)
    for pin in pins()["cryptography"]:
        version = next(iter(pin.specifier)).version
        intel = pin.marker is None or pin.marker.evaluate({"sys_platform": "darwin", "platform_machine": "x86_64"})
        if intel:
            assert int(version.split(".")[0]) < 49, version
