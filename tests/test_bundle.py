"""One download per system (review item 3.4): the bundle holds everything the installer needs."""

from __future__ import annotations

import hashlib
import importlib.util
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


mb, mw, ra, ti = (load(n) for n in ("make_bundle", "make_wheelhouse", "release_assets", "taskweave_install"))


@pytest.fixture
def parts(tmp_path):
    wheel = tmp_path / "taskweave_mcp-1.2.3-py3-none-any.whl"
    wheel.write_bytes(b"the wheel")
    house = tmp_path / "wheelhouse-x"
    house.mkdir()
    (house / "dep-1.0-py3-none-any.whl").write_bytes(b"a dependency")
    return wheel, house, tmp_path / "out"


def names(zip_path: Path) -> dict[str, zipfile.ZipInfo]:
    with zipfile.ZipFile(zip_path) as archive:
        return {info.filename: info for info in archive.infolist()}


def test_every_system_has_a_bundle_a_wheelhouse_and_a_uv_pin():
    # windows-arm64 can be built by the scripts but is not released in 0.2.0 (no ARM64 wheels for two pins).
    assert set(ra.BUNDLE_SYSTEMS) == set(mb.SYSTEMS) - {"windows-arm64"}
    assert set(mb.SYSTEMS) == set(mw.SYSTEMS) == set(ti.UV_WHEELS)


def test_the_release_lists_carry_the_bundles_publicly_and_in_the_checksums():
    bundles = ra.bundles("X.Y.Z")
    assert bundles == [f"dist/TaskWeave-X.Y.Z-{s}.zip" for s in ra.BUNDLE_SYSTEMS]
    assert set(bundles) <= set(ra.checksum_inputs("X.Y.Z")) and set(bundles) <= set(ra.public_assets("X.Y.Z"))


def test_a_windows_bundle_holds_the_windows_installer_and_everything_it_needs(parts):
    wheel, house, out = parts
    target = mb.build("windows-x64", wheel, house, out)
    assert target.name == "TaskWeave-1.2.3-windows-x64.zip"
    files = names(target)
    top = "TaskWeave-1.2.3/"
    for name in ("install.cmd", "install.ps1", "taskweave_install.py", wheel.name, "constraints.txt", "EULA.md",
                 "SHA256SUMS.txt", "START HERE.txt", "wheelhouse/dep-1.0-py3-none-any.whl"):
        assert top + name in files, name
    assert top + "install.sh" not in files
    assert all(name.startswith(top) for name in files), "one folder, so Extract All gives one folder"


def test_a_posix_bundle_holds_an_executable_install_sh(parts):
    wheel, house, out = parts
    files = names(mb.build("macos-arm64", wheel, house, out))
    info = files["TaskWeave-1.2.3/install.sh"]
    assert (info.external_attr >> 16) & 0o111, "install.sh keeps its executable bit"
    assert "TaskWeave-1.2.3/install.cmd" not in files and "TaskWeave-1.2.3/install.ps1" not in files


def test_the_bundles_checksums_are_the_ones_the_installer_checks(parts, tmp_path):
    wheel, house, out = parts
    target = mb.build("linux-x64", wheel, house, out)
    with zipfile.ZipFile(target) as archive:
        archive.extractall(tmp_path / "x")
    folder = tmp_path / "x" / "TaskWeave-1.2.3"
    sums = ti.parse_checksums((folder / "SHA256SUMS.txt").read_text(encoding="utf-8"))
    assert set(sums) == {"install.sh", "taskweave_install.py", wheel.name, "constraints.txt", "EULA.md"}
    for name, digest in sums.items():
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == digest
    expected, source = ti.checksum_from_sums(folder / wheel.name)
    assert expected == sums[wheel.name] and source == "SHA256SUMS.txt"
    assert ti.find_wheelhouse(folder) == folder / "wheelhouse"
    assert ti.find_constraints(folder) == folder / "constraints.txt"
    assert "sh install.sh" in (folder / "START HERE.txt").read_text(encoding="utf-8")


def test_a_bundle_needs_a_real_wheel_and_wheels_in_the_wheelhouse(parts, tmp_path):
    wheel, house, out = parts
    with pytest.raises(SystemExit, match="Unknown system"):
        mb.build("amiga", wheel, house, out)
    with pytest.raises(SystemExit, match="Not a TaskWeave wheel"):
        mb.build("linux-x64", tmp_path / "other.whl", house, out)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(SystemExit, match="no wheels"):
        mb.build("linux-x64", wheel, empty, out)


def test_install_cmd_explains_a_zip_that_was_not_extracted():
    text = (ROOT / "scripts" / "install.cmd").read_text(encoding="ascii")
    assert "Extract All" in text and "install.ps1 was not found" in text


# ------------------------------------------------------------------ the signed setup program (item 3.9)

ISS = (ROOT / "packaging" / "windows" / "TaskWeave.iss").read_text(encoding="utf-8")


def test_the_windows_bundle_carries_the_licence_as_text_for_the_setup_program(parts):
    wheel, house, out = parts
    with zipfile.ZipFile(mb.build("windows-arm64", wheel, house, out)) as archive:
        eula = archive.read("TaskWeave-1.2.3/EULA.txt")
    assert b"\r\n" in eula and b"End User License Agreement" in eula
    assert "TaskWeave-1.2.3/EULA.txt" not in names(mb.build("linux-x64", wheel, house, out))


def test_the_setup_program_installs_per_user_shows_the_licence_and_runs_the_bundles_installer():
    assert "PrivilegesRequired=lowest" in ISS and "CreateAppDir=no" in ISS and "Uninstallable=no" in ISS
    assert r"LicenseFile={#BundleDir}\EULA.txt" in ISS
    assert r'"{#BundleDir}\*"; DestDir: "{tmp}\TaskWeave-{#Version}"' in ISS
    run = ISS[ISS.index("[Run]"):]
    assert "-ExecutionPolicy Bypass" in run and r"install.ps1" in run and "-AcceptEula" in run
    assert "#error Pass /DVersion" in ISS and "#error Pass /DBundleDir" in ISS
