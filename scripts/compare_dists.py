"""Compare two TaskWeave release builds for the D2 carry-over gate.

The final wheel and sdist may differ from the last candidate only in the version string, README.md
and files under docs/guides/ (and the wheel's copies of both under taskweave_mcp/help/, which the control
center's Help page shows). RECORD is derived: it is checked against its own wheel, not compared
byte for byte, because a README edit changes METADATA's hash in RECORD.

    python scripts/compare_dists.py DIST_A DIST_B

Exit 0 only when every difference is allowed (and is printed); 1 for any other difference; 2 for a
usage error, including a folder that does not hold exactly one wheel and one sdist.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import re
import sys
import tarfile
import zipfile
from pathlib import Path

README = "README.md"
GUIDES = "docs/guides/"
HELP_README = "taskweave_mcp/help/README.md"
HELP_GUIDES = "taskweave_mcp/help/docs/guides/"


def _is_guide(name: str) -> bool:
    return name.startswith((GUIDES, HELP_GUIDES))
VERSION_LINE = re.compile(r'^(\s*version\s*=\s*)["\'][^"\']*["\']\s*$', re.MULTILINE)
INIT_VERSION = re.compile(r'^(__version__\s*=\s*)["\'][^"\']*["\']\s*$', re.MULTILINE)
VERSION_HEADER = re.compile(r"^Version:\s*.*$", re.MULTILINE)
DIST_INFO = re.compile(r"^[^/]+\.dist-info/")


class UsageError(Exception):
    pass


def _digest(data: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")


def read_wheel(path: Path) -> dict[str, bytes]:
    try:
        with zipfile.ZipFile(path) as archive:
            return {
                name: archive.read(name) for name in archive.namelist()
                if not name.endswith("/")
            }
    except (OSError, zipfile.BadZipFile) as exc:
        raise UsageError(f"{path} is not a readable wheel: {exc}") from None


def read_sdist(path: Path) -> dict[str, bytes]:
    try:
        with tarfile.open(path, "r:gz") as archive:
            members = [member for member in archive.getmembers() if member.isfile()]
            if not members:
                raise UsageError(f"{path} is empty")
            top = members[0].name.split("/", 1)[0]
            files = {}
            for member in members:
                name = member.name
                if name.startswith("./"):
                    name = name[2:]
                if not name.startswith(top + "/"):
                    raise UsageError(f"{path} has a member outside its top folder: {name}")
                files[name[len(top) + 1:]] = archive.extractfile(member).read()
            return files
    except (OSError, tarfile.TarError) as exc:
        raise UsageError(f"{path} is not a readable sdist: {exc}") from None


def normalize_wheel(files: dict[str, bytes]) -> dict[str, bytes]:
    """Hide the version in the .dist-info folder name; keep every other member name."""
    return {DIST_INFO.sub("<dist-info>/", name): data for name, data in files.items()}


def check_record(files: dict[str, bytes], wheel: Path) -> list[str]:
    """Verify each RECORD row against this wheel's own members (RECORD is derived)."""
    record_name = next((name for name in files if name.endswith(".dist-info/RECORD")), None)
    if record_name is None:
        return [f"{wheel}: RECORD is missing"]
    problems = []
    rows = list(csv.reader(io.StringIO(files[record_name].decode("utf-8", "replace"))))
    if not rows:
        return [f"{wheel}: RECORD is empty"]
    for row in rows:
        if len(row) < 2 or not row[0] or row[0] == record_name:
            continue
        name, digest = row[0], row[1]
        if name not in files:
            problems.append(f"{wheel}: RECORD names a missing file: {name}")
            continue
        if digest and digest != "sha256=" + _digest(files[name]):
            problems.append(f"{wheel}: RECORD does not match {name}")
        if len(row) > 2 and row[2].isdigit() and int(row[2]) != len(files[name]):
            problems.append(f"{wheel}: RECORD size does not match {name}")
    return problems


def _split_metadata(data: bytes) -> tuple[list[str], str]:
    text = data.decode("utf-8", "replace")
    head, _, body = text.partition("\n\n")
    return head.splitlines(), body


def _headers_without_version(headers: list[str]) -> list[str]:
    return [line for line in headers if not line.lower().startswith("version:")]


def _metadata_allowed(left: bytes, right: bytes, readme_left: bytes | None, readme_right: bytes | None,
                      label: str) -> str | None:
    """A reason when the two metadata files differ only in Version and the README body."""
    left_head, left_body = _split_metadata(left)
    right_head, right_body = _split_metadata(right)
    if _headers_without_version(left_head) != _headers_without_version(right_head):
        return None
    if readme_left is not None and readme_right is not None:
        if left_body.strip() != readme_left.decode("utf-8", "replace").strip():
            return None
        if right_body.strip() != readme_right.decode("utf-8", "replace").strip():
            return None
    elif left_body != right_body:
        return None
    return f"{label} differs only in the version header and the README body"


def _same_with_version_placeholder(left: bytes, right: bytes, pattern: re.Pattern) -> bool:
    def normalize(data: bytes) -> str:
        return pattern.sub(lambda match: match.group(1) + '"<version>"', data.decode("utf-8", "replace"))
    return normalize(left) == normalize(right)


def compare_files(
    left: dict[str, bytes], right: dict[str, bytes], *, readme_left: bytes | None, readme_right: bytes | None,
) -> tuple[list[str], list[str]]:
    allowed, failures = [], []
    left_names, right_names = set(left), set(right)
    for name in sorted(left_names - right_names):
        if _is_guide(name):
            allowed.append(f"allowed: {name} removed (guides may change after a candidate)")
        else:
            failures.append(f"FAIL: {name} was removed")
    for name in sorted(right_names - left_names):
        if _is_guide(name):
            allowed.append(f"allowed: {name} added (guides may change after a candidate)")
        else:
            failures.append(f"FAIL: {name} was added")
    for name in sorted(left_names & right_names):
        if left[name] == right[name]:
            continue
        if _is_guide(name):
            allowed.append(f"allowed: {name} changed (guides may change after a candidate)")
        elif name in (README, HELP_README):
            allowed.append(f"allowed: {name} changed")
        elif name == "pyproject.toml" and _same_with_version_placeholder(left[name], right[name], VERSION_LINE):
            allowed.append("allowed: pyproject.toml version line changed")
        elif name in ("src/taskweave_mcp/__init__.py", "taskweave_mcp/__init__.py") and _same_with_version_placeholder(
            left[name], right[name], INIT_VERSION
        ):
            allowed.append(f"allowed: {name} version line changed")
        elif (name == "<dist-info>/METADATA" or name.endswith(".dist-info/METADATA")) and (
            reason := _metadata_allowed(left[name], right[name], readme_left, readme_right, "wheel METADATA")
        ):
            allowed.append(f"allowed: {reason}")
        elif name == "PKG-INFO" and (
            reason := _metadata_allowed(left[name], right[name], readme_left, readme_right, "sdist PKG-INFO")
        ):
            allowed.append(f"allowed: {reason}")
        elif name == "<dist-info>/RECORD" or name.endswith(".dist-info/RECORD"):
            allowed.append(f"allowed: {name} is derived and was checked against its own wheel")
        else:
            failures.append(
                f"FAIL: {name} changed ({len(left[name])} -> {len(right[name])} bytes)"
            )
    return allowed, failures


def compare(folder_a: Path, folder_b: Path) -> tuple[list[str], list[str]]:
    def dist(folder: Path) -> tuple[Path, Path]:
        if not folder.is_dir():
            raise UsageError(f"{folder} is not a folder")
        wheels = sorted(folder.glob("*.whl"))
        sdists = sorted(folder.glob("*.tar.gz"))
        if len(wheels) != 1 or len(sdists) != 1:
            raise UsageError(
                f"{folder} must hold exactly one wheel and one sdist (found {len(wheels)} wheels, {len(sdists)} sdists)"
            )
        return wheels[0], sdists[0]

    wheel_a, sdist_a = dist(folder_a)
    wheel_b, sdist_b = dist(folder_b)
    raw_a, raw_b = read_wheel(wheel_a), read_wheel(wheel_b)
    sd_a, sd_b = read_sdist(sdist_a), read_sdist(sdist_b)
    readme_a, readme_b = sd_a.get(README), sd_b.get(README)
    if readme_a is None or readme_b is None:
        raise UsageError("each sdist must contain README.md")

    allowed: list[str] = []
    failures: list[str] = []
    for wheel, files in ((wheel_a, raw_a), (wheel_b, raw_b)):
        failures += check_record(files, wheel)
    allowed.append("allowed: RECORD is derived and was checked against its own wheel")

    wheel_allowed, wheel_failures = compare_files(
        normalize_wheel(raw_a), normalize_wheel(raw_b), readme_left=readme_a, readme_right=readme_b,
    )
    allowed += wheel_allowed
    failures += wheel_failures

    sdist_allowed, sdist_failures = compare_files(sd_a, sd_b, readme_left=readme_a, readme_right=readme_b)
    allowed += sdist_allowed
    failures += sdist_failures
    return allowed, failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="compare_dists", description="Compare two TaskWeave release builds for the release gate.",
    )
    parser.add_argument("dist_a", type=Path)
    parser.add_argument("dist_b", type=Path)
    args = parser.parse_args(argv)
    try:
        allowed, failures = compare(args.dist_a, args.dist_b)
    except UsageError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    for line in allowed:
        print(line)
    for line in failures:
        print(line)
    if failures:
        print(f"\nFAILED: {len(failures)} other difference(s).")
        return 1
    print("\nOK: only allowed differences.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
