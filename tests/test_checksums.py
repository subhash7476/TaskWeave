"""scripts/make_checksums.py and the installer's SHA256SUMS.txt parser."""

import hashlib
import importlib.util
import sys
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


mc = load("make_checksums")
ti = load("taskweave_install")


def write(folder: Path, name: str, data: bytes) -> Path:
    path = folder / name
    path.write_bytes(data)
    return path


# ------------------------------------------------------------------ producing the file


def test_checksum_text_is_sorted_gnu_format_lf_and_deterministic(tmp_path):
    a = write(tmp_path, "b.whl", b"b")
    b = write(tmp_path, "a.whl", b"a")
    text = mc.checksum_text([a, b])
    lines = text.splitlines()
    assert [line.split("  ", 1)[1] for line in lines] == ["a.whl", "b.whl"]
    assert all(len(line.split("  ", 1)[0]) == 64 for line in lines)
    assert text.endswith("\n") and "\r" not in text
    assert text == mc.checksum_text([b, a])


def test_checksum_text_refuses_a_directory_and_a_missing_file(tmp_path):
    with pytest.raises(mc.ChecksumError, match="not a file"):
        mc.checksum_text([tmp_path])
    with pytest.raises(mc.ChecksumError, match="not a file"):
        mc.checksum_text([tmp_path / "missing.whl"])


def test_checksum_text_refuses_a_link(tmp_path):
    real = write(tmp_path, "real.whl", b"x")
    link = tmp_path / "link.whl"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("cannot create a symbolic link here")
    with pytest.raises(mc.ChecksumError, match="link"):
        mc.checksum_text([link])


def test_checksum_text_refuses_two_files_with_the_same_base_name(tmp_path):
    real = write(tmp_path, "real.whl", b"x")
    other = tmp_path / "sub" / "real.whl"
    other.parent.mkdir()
    other.write_bytes(b"y")
    with pytest.raises(mc.ChecksumError, match="same name"):
        mc.checksum_text([real, other])


def test_main_writes_to_output_and_reports_errors_without_a_traceback(tmp_path, capsys):
    wheel = write(tmp_path, "a.whl", b"a")
    output = tmp_path / "out.txt"
    assert mc.main([str(wheel), "--output", str(output)]) == 0
    assert output.read_bytes().decode("utf-8") == f"{hashlib.sha256(b'a').hexdigest()}  a.whl\n"
    assert "Wrote" in capsys.readouterr().out

    assert mc.main([str(tmp_path / "missing.whl"), "--output", str(output)]) == 1
    err = capsys.readouterr().err
    assert err.startswith("Error:") and "Traceback" not in err


def test_main_defaults_to_sha256sums_in_the_current_folder(tmp_path, monkeypatch):
    wheel = write(tmp_path, "a.whl", b"a")
    monkeypatch.chdir(tmp_path)
    assert mc.main([str(wheel)]) == 0
    assert (tmp_path / "SHA256SUMS.txt").is_file()


def test_main_refuses_an_output_that_is_a_directory(tmp_path, capsys):
    wheel = write(tmp_path, "a.whl", b"a")
    assert mc.main([str(wheel), "--output", str(tmp_path)]) == 1
    assert "could not write" in capsys.readouterr().err


def test_a_generated_file_round_trips_through_the_installer_parser(tmp_path):
    wheel = write(tmp_path, "my wheel.whl", b"x")
    text = mc.checksum_text([wheel])
    assert ti.parse_checksums(text) == {"my wheel.whl": hashlib.sha256(b"x").hexdigest()}


# ------------------------------------------------------------------ reading the file


@pytest.mark.parametrize("line", [
    "a" * 64 + "  file.whl",
    "a" * 64 + " *file.whl",
    "a" * 64 + " file.whl",
    "SHA256 (file.whl) = " + "A" * 64,
])
def test_parse_checksums_accepts_gnu_and_bsd_forms(line):
    assert ti.parse_checksums(line) == {"file.whl": "a" * 64}


def test_parse_checksums_tolerates_bom_crlf_blank_lines_comments_and_garbage():
    text = (
        "\ufeff# a comment\r\n"
        "\r\n"
        + "a" * 64 + "  file.whl\r\n"
        + "not a checksum line\r\n"
        + "b" * 63 + "  short.whl\r\n"
    )
    assert ti.parse_checksums(text) == {"file.whl": "a" * 64}


def test_parse_checksums_keeps_a_name_with_a_space():
    assert ti.parse_checksums("a" * 64 + "  my wheel.whl\n") == {"my wheel.whl": "a" * 64}


def test_parse_checksums_does_not_turn_a_path_into_a_base_name():
    entries = ti.parse_checksums("a" * 64 + "  sub/file.whl\n")
    assert entries == {"sub/file.whl": "a" * 64}
    assert "file.whl" not in entries


def test_parse_checksums_allows_a_repeated_same_hash_but_refuses_a_different_one():
    line = "a" * 64 + "  file.whl\n"
    assert ti.parse_checksums(line + line) == {"file.whl": "a" * 64}
    with pytest.raises(ti.InstallError, match="twice"):
        ti.parse_checksums(line + "b" * 64 + "  file.whl\n")


def test_checksum_from_sums_names_the_file_when_the_wheel_has_no_line(tmp_path):
    wheel = write(tmp_path, "w.whl", b"x")
    (tmp_path / "SHA256SUMS.txt").write_text("a" * 64 + "  other.whl\n", encoding="utf-8")
    assert ti.checksum_from_sums(wheel) == (None, "SHA256SUMS.txt")
    (tmp_path / "SHA256SUMS.txt").unlink()
    assert ti.checksum_from_sums(wheel) == (None, None)
