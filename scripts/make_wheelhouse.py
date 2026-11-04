"""Download the dependency wheels one system needs, for an offline-capable install bundle (item 3.3).

    python scripts/make_wheelhouse.py --system windows-x64 --out dist/bundle-windows-x64/wheelhouse

For each supported Python (3.10 to 3.13 by default) it resolves pyproject.toml for that system and
Python with uv, held to constraints.txt, then downloads exactly those wheels (binary only, no
dependencies of their own beyond the resolved list) with pip. The installer installs from this folder
with --no-index when it can, so an install needs no network and gets the tested versions; when the
folder does not fit the machine's Python, it falls back to PyPI.

Needs uv and network access; run it on the release machine, not in the test suite.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHONS = ("3.10", "3.11", "3.12", "3.13")
# system -> (uv's --python-platform, pip --platform tags the wheels may carry)
SYSTEMS = {
    "windows-x64": ("x86_64-pc-windows-msvc", ("win_amd64",)),
    "windows-arm64": ("aarch64-pc-windows-msvc", ("win_arm64",)),
    "macos-x64": ("x86_64-apple-darwin", ("macosx_10_9_x86_64", "macosx_10_12_x86_64", "macosx_10_13_x86_64",
                                          "macosx_11_0_x86_64", "macosx_10_9_universal2")),
    "macos-arm64": ("aarch64-apple-darwin", ("macosx_11_0_arm64", "macosx_10_9_universal2")),
    "linux-x64": ("x86_64-unknown-linux-gnu", ("manylinux2014_x86_64", "manylinux_2_17_x86_64",
                                               "manylinux_2_28_x86_64")),
    "linux-arm64": ("aarch64-unknown-linux-gnu", ("manylinux2014_aarch64", "manylinux_2_17_aarch64",
                                                  "manylinux_2_28_aarch64")),
}


def compile_command(uv: str, system: str, python: str, output: Path) -> list[str]:
    return [uv, "pip", "compile", str(ROOT / "pyproject.toml"), "--python-platform", SYSTEMS[system][0],
            "--python-version", python, "-c", str(ROOT / "constraints.txt"), "--no-annotate", "--no-header",
            "--quiet", "-o", str(output)]


def download_command(system: str, python: str, requirements: Path, out: Path) -> list[str]:
    platforms = [arg for tag in SYSTEMS[system][1] for arg in ("--platform", tag)]
    return [sys.executable, "-m", "pip", "download", "--no-deps", "--only-binary=:all:", *platforms,
            "--python-version", python, "--implementation", "cp", "-r", str(requirements), "-d", str(out),
            "--disable-pip-version-check", "--quiet"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--system", required=True, choices=sorted(SYSTEMS))
    parser.add_argument("--python", nargs="+", default=list(PYTHONS), choices=PYTHONS)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    uv = shutil.which("uv")
    if not uv:
        print("uv was not found. Install it from https://docs.astral.sh/uv/ and run this again.", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        for python in args.python:
            requirements = Path(tmp) / f"requirements-{python}.txt"
            for command in (compile_command(uv, args.system, python, requirements),
                            download_command(args.system, python, requirements, args.out)):
                if subprocess.run(command, stdin=subprocess.DEVNULL).returncode != 0:
                    print(f"Failed for Python {python}: {' '.join(command[:4])} ...", file=sys.stderr)
                    return 1
    files = sorted(p.name for p in args.out.glob("*.whl"))
    (args.out / "wheelhouse.json").write_text(
        json.dumps({"system": args.system, "pythons": args.python, "wheels": files}, indent=2) + "\n",
        encoding="utf-8")
    size = sum(p.stat().st_size for p in args.out.glob("*.whl"))
    print(f"{len(files)} wheels, {size / 1e6:.1f} MB, in {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
