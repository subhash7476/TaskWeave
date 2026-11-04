"""Build one install bundle: a single zip a user downloads, extracts and runs (review item 3.4).

    python scripts/make_bundle.py --system windows-x64 --wheel dist/taskweave_mcp-X.Y.Z-py3-none-any.whl \\
        --wheelhouse dist/wheelhouse-windows-x64 --out dist

writes ``dist/TaskWeave-X.Y.Z-windows-x64.zip`` holding one folder ``TaskWeave-X.Y.Z``:

    install.cmd + install.ps1 (Windows) or install.sh (macOS, Linux)
    taskweave_install.py, the wheel, constraints.txt, EULA.md (Windows also EULA.txt, for the setup program)
    wheelhouse/            the dependency wheels for this system (scripts/make_wheelhouse.py)
    SHA256SUMS.txt         checksums of the files above, which the installer checks
    START HERE.txt         what to do, in three lines

Standard library only. The wheel's version names the bundle.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SYSTEMS = ("windows-x64", "windows-arm64", "macos-x64", "macos-arm64", "linux-x64", "linux-arm64")
WHEEL = re.compile(r"^taskweave_mcp-(?P<version>[0-9][^-]*)-py3-none-any\.whl$")
EXECUTABLE = 0o100755
REGULAR = 0o100644
START_HERE = {
    "windows": (
        "TaskWeave {version}\n\n"
        "1. Make sure this folder is extracted (in Explorer: right-click the zip, Extract All).\n"
        "2. Double-click install.cmd. If Windows says it protected your PC, choose More info, then Run anyway.\n"
        "3. Type yes to accept the licence agreement (EULA.md). The setup page opens in your browser.\n\n"
        "Guides: https://github.com/subhash7476/taskweave-releases/tree/main/docs/guides\n"
    ),
    "posix": (
        "TaskWeave {version}\n\n"
        "1. Open Terminal in this folder.\n"
        "2. Run:  sh install.sh\n"
        "3. Type yes to accept the licence agreement (EULA.md). The setup page opens in your browser.\n\n"
        "Guides: https://github.com/subhash7476/taskweave-releases/tree/main/docs/guides\n"
    ),
}


def bundle_name(version: str, system: str) -> str:
    return f"TaskWeave-{version}-{system}.zip"


def installer_files(system: str) -> list[Path]:
    shims = ["install.cmd", "install.ps1"] if system.startswith("windows") else ["install.sh"]
    return [SCRIPTS / name for name in (*shims, "taskweave_install.py")]


def build(system: str, wheel: Path, wheelhouse: Path, out: Path) -> Path:
    match = WHEEL.match(wheel.name)
    if system not in SYSTEMS:
        raise SystemExit(f"Unknown system {system!r}; choose one of {', '.join(SYSTEMS)}.")
    if not match or not wheel.is_file():
        raise SystemExit(f"Not a TaskWeave wheel: {wheel}")
    wheels = sorted(wheelhouse.glob("*.whl")) if wheelhouse.is_dir() else []
    if not wheels:
        raise SystemExit(f"The wheelhouse {wheelhouse} has no wheels; run scripts/make_wheelhouse.py first.")
    version = match.group("version")
    top = f"TaskWeave-{version}"
    files: list[tuple[str, bytes, int]] = []
    for path in installer_files(system):
        files.append((path.name, path.read_bytes(), EXECUTABLE if path.suffix == ".sh" else REGULAR))
    files.append((wheel.name, wheel.read_bytes(), REGULAR))
    for name in ("constraints.txt", "EULA.md"):
        files.append((name, (ROOT / name).read_bytes(), REGULAR))
    if system.startswith("windows"):
        # Inno Setup shows the licence from a .txt file (packaging/windows/TaskWeave.iss).
        eula = (ROOT / "EULA.md").read_text(encoding="utf-8").replace("\r\n", "\n").replace("\n", "\r\n")
        files.append(("EULA.txt", eula.encode("utf-8"), REGULAR))
    for path in wheels:
        files.append((f"wheelhouse/{path.name}", path.read_bytes(), REGULAR))
    sums = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data, _ in files if "/" not in name)
    files.append(("SHA256SUMS.txt", sums.encode(), REGULAR))
    kind = "windows" if system.startswith("windows") else "posix"
    files.append(("START HERE.txt", START_HERE[kind].format(version=version).encode(), REGULAR))

    out.mkdir(parents=True, exist_ok=True)
    target = out / bundle_name(version, system)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data, mode in sorted(files):
            info = zipfile.ZipInfo(f"{top}/{name}", date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = mode << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build one TaskWeave install bundle (a single zip).")
    parser.add_argument("--system", required=True, choices=SYSTEMS)
    parser.add_argument("--wheel", required=True, type=Path)
    parser.add_argument("--wheelhouse", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    target = build(args.system, args.wheel, args.wheelhouse, args.out)
    print(f"Wrote {target} ({target.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
