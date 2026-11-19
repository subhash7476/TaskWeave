"""scripts/compare_dists.py: the D2 gate on hand-made wheels and sdists."""

import base64
import hashlib
import importlib.util
import io
import sys
import tarfile
import zipfile
from pathlib import Path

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


cd = load("compare_dists")


def record_row(name: str, data: bytes, *, break_digest: bool = False) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
    if break_digest:
        digest = "wrong"
    return f"{name},sha256={digest},{len(data)}"


def wheel_files(version: str, *, readme: str, source: str = "server\n", extra=None, break_record=False):
    dist = f"taskweave_mcp-{version}.dist-info"
    files = {
        "taskweave_mcp/__init__.py": f'__version__ = "{version}"\n'.encode(),
        "taskweave_mcp/server.py": source.encode(),
        f"{dist}/METADATA": f"Metadata-Version: 2.1\nName: taskweave-mcp\nVersion: {version}\n\n{readme}".encode(),
        f"{dist}/WHEEL": b"Wheel-Version: 1.0\n",
        f"{dist}/entry_points.txt": b"[console_scripts]\ntaskweave = taskweave_mcp.__main__:main\n",
    }
    for name, data in (extra or {}).items():
        files[name] = data.encode() if isinstance(data, str) else data
    files[f"{dist}/RECORD"] = (
        "\n".join(record_row(name, data, break_digest=break_record and name.endswith("server.py"))
                  for name, data in files.items())
        + f"\n{dist}/RECORD,,\n"
    ).encode()
    return files


def sdist_files(version: str, *, readme: str, source: str = "server\n", extra=None):
    return {
        "pyproject.toml": f'[project]\nname = "taskweave-mcp"\nversion = "{version}"\n'.encode(),
        "README.md": readme.encode(),
        "PKG-INFO": f"Metadata-Version: 2.1\nName: taskweave-mcp\nVersion: {version}\n\n{readme}".encode(),
        "src/taskweave_mcp/__init__.py": f'__version__ = "{version}"\n'.encode(),
        "src/taskweave_mcp/server.py": source.encode(),
        "docs/guides/01-install.md": b"guide\n",
        "tests/test_x.py": b"test\n",
        **(extra or {}),
    }


def write_wheel(folder: Path, version: str, files: dict[str, bytes]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"taskweave_mcp-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return path


def write_sdist(folder: Path, version: str, files: dict[str, bytes]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"taskweave_mcp-{version}.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for name, data in files.items():
            encoded = data.encode() if isinstance(data, str) else data
            info = tarfile.TarInfo(f"taskweave_mcp-{version}/{name}")
            info.size = len(encoded)
            archive.addfile(info, io.BytesIO(encoded))
    return path


def build(folder: Path, version: str, *, readme="# TaskWeave\n", source="server\n", wheel_extra=None,
          sdist_extra=None, break_record=False) -> Path:
    write_wheel(folder, version, wheel_files(version, readme=readme, source=source, extra=wheel_extra,
                                             break_record=break_record))
    write_sdist(folder, version, sdist_files(version, readme=readme, source=source, extra=sdist_extra))
    return folder


def test_identical_builds_pass(tmp_path, capsys):
    a, b = build(tmp_path / "a", "0.2.0rc1"), build(tmp_path / "b", "0.2.0rc1")
    assert cd.main([str(a), str(b)]) == 0
    assert "OK: only allowed differences" in capsys.readouterr().out


def test_a_version_only_difference_passes(tmp_path, capsys):
    a, b = build(tmp_path / "a", "0.1.0"), build(tmp_path / "b", "0.2.0rc1")
    assert cd.main([str(a), str(b)]) == 0
    out = capsys.readouterr().out
    assert "version" in out and "METADATA" in out and "PKG-INFO" in out


def test_a_readme_change_passes(tmp_path, capsys):
    a = build(tmp_path / "a", "0.2.0rc1", readme="# Old\n")
    b = build(tmp_path / "b", "0.2.0rc1", readme="# New\n")
    assert cd.main([str(a), str(b)]) == 0
    assert "README" in capsys.readouterr().out


def test_guide_changes_additions_and_removals_pass(tmp_path, capsys):
    a = build(tmp_path / "a", "0.2.0rc1")
    b = build(tmp_path / "b", "0.2.0rc1", sdist_extra={
        "docs/guides/01-install.md": "changed\n",
        "docs/guides/02-next.md": "new\n",
    })
    assert cd.main([str(a), str(b)]) == 0
    out = capsys.readouterr().out
    assert "docs/guides/01-install.md" in out and "docs/guides/02-next.md" in out


def test_the_wheels_help_copies_of_guides_and_readme_may_change(tmp_path, capsys):
    a = build(tmp_path / "a", "0.2.0rc1", wheel_extra={
        "taskweave_mcp/help/README.md": "old\n", "taskweave_mcp/help/docs/guides/01-install.md": "old\n",
    })
    b = build(tmp_path / "b", "0.2.0rc1", wheel_extra={
        "taskweave_mcp/help/README.md": "new\n", "taskweave_mcp/help/docs/guides/01-install.md": "new\n",
        "taskweave_mcp/help/docs/guides/02-next.md": "added\n",
    })
    assert cd.main([str(a), str(b)]) == 0
    c = build(tmp_path / "c", "0.2.0rc1", wheel_extra={
        "taskweave_mcp/help/README.md": "old\n", "taskweave_mcp/help/docs/guides/01-install.md": "old\n",
        "taskweave_mcp/help/docs/docker.md": "not a numbered guide\n",
    })
    capsys.readouterr()
    assert cd.main([str(a), str(c)]) != 0
    assert "help/docs/docker.md was added" in capsys.readouterr().out


def test_a_source_change_fails(tmp_path, capsys):
    a = build(tmp_path / "a", "0.2.0rc1")
    b = build(tmp_path / "b", "0.2.0rc1", source="changed\n")
    assert cd.main([str(a), str(b)]) == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "server.py" in out


def test_an_extra_file_fails(tmp_path, capsys):
    a = build(tmp_path / "a", "0.2.0rc1")
    b = build(tmp_path / "b", "0.2.0rc1", sdist_extra={"notes.txt": "extra\n"})
    assert cd.main([str(a), str(b)]) == 1
    assert "notes.txt" in capsys.readouterr().out


def test_a_literal_version_in_the_shim_fails(tmp_path, capsys):
    shim = "src/claude_research_bridge/__init__.py"
    a = build(tmp_path / "a", "0.2.0rc1", sdist_extra={shim: "__version__ = _real.__version__\n"})
    b = build(tmp_path / "b", "0.2.0rc1", sdist_extra={shim: '__version__ = "0.2.0rc1"\n'})
    assert cd.main([str(a), str(b)]) == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "claude_research_bridge/__init__.py" in out


def test_a_bad_record_fails(tmp_path, capsys):
    a = build(tmp_path / "a", "0.2.0rc1", break_record=True)
    b = build(tmp_path / "b", "0.2.0rc1", break_record=True)
    assert cd.main([str(a), str(b)]) == 1
    assert "RECORD" in capsys.readouterr().out


def test_a_stale_second_wheel_is_a_usage_error(tmp_path, capsys):
    a = build(tmp_path / "a", "0.2.0rc1")
    b = build(tmp_path / "b", "0.2.0rc1")
    (b / "taskweave_mcp-0.2.0-py3-none-any.whl").write_bytes(b"stale")
    assert cd.main([str(a), str(b)]) == 2
    assert "exactly one wheel" in capsys.readouterr().err


def test_a_missing_archive_is_a_usage_error(tmp_path, capsys):
    a = build(tmp_path / "a", "0.2.0rc1")
    b = tmp_path / "b"
    b.mkdir()
    assert cd.main([str(a), str(b)]) == 2
    assert "exactly one wheel" in capsys.readouterr().err


def test_the_real_shim_is_version_neutral():
    shim = (Path(__file__).resolve().parents[1] / "src" / "claude_research_bridge" / "__init__.py").read_text(
        encoding="utf-8")
    assert "__version__ = _real.__version__" in shim
    assert '__version__ = "' not in shim
