"""Download the pinned Mermaid bundle that the viewer uses to draw `.mmd` artifacts.

Design: docs/architecture/diagram-rendering-design.md. The viewer never loads Mermaid from a CDN: this script fetches
one exact release from the npm registry, checks the tarball against the registry's published SHA-512 integrity,
extracts only ``package/dist/mermaid.min.js`` and ``package/LICENSE`` (read as bytes, never extracted to disk by
name), checks the bundle against the SHA-256 pinned here, and writes both into ``src/taskweave_mcp/static/``.

Updating Mermaid is a deliberate commit: change VERSION, TARBALL_SHA512 and BUNDLE_SHA256 together (run with
``--print-hashes`` to see the new values), run the script, check the viewer by hand, and commit the new files.
``tests/test_diagram_rendering.py`` fails when the file in the tree does not match BUNDLE_SHA256.

The bundle includes code from Mermaid's dependencies, whose licences ask for their notices to ship with it.
``static/mermaid-THIRD-PARTY-NOTICES.txt`` lists them with their licence texts. To rebuild it for a new version,
resolve the dependency tree in an empty scratch folder outside the checkout, with install scripts off, and point
``--notices`` at it::

    npm install --ignore-scripts --omit=dev --no-audit --no-fund mermaid@VERSION     (in the scratch folder)
    python scripts/vendor_mermaid.py --notices <scratch folder>

Standard library only. Usage::

    python scripts/vendor_mermaid.py                    # download, verify, write
    python scripts/vendor_mermaid.py --check            # verify the files already in the tree, no download
    python scripts/vendor_mermaid.py --notices DIR      # rewrite the third-party notices from DIR/node_modules
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import sys
import tarfile
import urllib.request
from pathlib import Path

VERSION = "11.17.2"
TARBALL_URL = f"https://registry.npmjs.org/mermaid/-/mermaid-{VERSION}.tgz"
# The registry's dist.integrity for this version (npm view mermaid@VERSION dist.integrity).
TARBALL_SHA512 = "V6K3C8EBdEsPFZXSKMJe6ppQOENxuHARr9GvHX4hh47lAbhMRD9qf4oEK7LoaRQxULMa80/qt5gHO73aCleBBg=="
BUNDLE_SHA256 = "581ed7d74bd9048d0e3a91363927d72ef22942d7722546b27f7cc29e35390eb8"
MAX_TARBALL_BYTES = 64 * 1024 * 1024

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "src" / "taskweave_mcp" / "static"
BUNDLE = STATIC / "mermaid.min.js"
LICENSE = STATIC / "mermaid-LICENSE.txt"
NOTICES = STATIC / "mermaid-THIRD-PARTY-NOTICES.txt"
MEMBERS = {"package/dist/mermaid.min.js": BUNDLE, "package/LICENSE": LICENSE}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def download() -> bytes:
    request = urllib.request.Request(TARBALL_URL, headers={"User-Agent": "taskweave-vendor-script"})
    with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310 - fixed https URL
        data = response.read(MAX_TARBALL_BYTES + 1)
    if len(data) > MAX_TARBALL_BYTES:
        raise SystemExit("The tarball is larger than expected; refusing it.")
    integrity = base64.b64encode(hashlib.sha512(data).digest()).decode()
    if integrity != TARBALL_SHA512:
        raise SystemExit(f"Tarball integrity mismatch: got sha512-{integrity}")
    return data


def extract(tarball: bytes) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as archive:
        for member in archive.getmembers():
            if member.name in MEMBERS and member.isfile():
                handle = archive.extractfile(member)
                if handle is not None:
                    out[member.name] = handle.read()
    missing = set(MEMBERS) - set(out)
    if missing:
        raise SystemExit(f"Missing from the tarball: {', '.join(sorted(missing))}")
    return out


def _licence_name(data: dict) -> str:
    licence = data.get("license") or data.get("licenses") or ""
    if isinstance(licence, list):
        return " OR ".join(x.get("type", "?") if isinstance(x, dict) else str(x) for x in licence)
    if isinstance(licence, dict):
        return str(licence.get("type", ""))
    return str(licence)


def notices(scratch: Path) -> str:
    """The third-party notices text for every production package under ``scratch/node_modules`` (Mermaid itself
    and type-only ``@types`` packages excluded): a list, then each package's own licence files. Files are only
    read; nothing in the folder is run."""
    root = scratch / "node_modules"
    packages: dict[tuple[str, str], tuple[str, list[str]]] = {}
    for manifest in root.rglob("package.json"):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        name, version = data.get("name"), data.get("version")
        if not isinstance(name, str) or not isinstance(version, str) or name == "mermaid" or name.startswith("@types/"):
            continue
        if manifest.parent.name != name.split("/")[-1] or manifest.parent.parent.name not in (
                "node_modules", name.split("/")[0]):
            continue  # a package.json in a package's own subfolder (dist/, esm/), not a package
        files = sorted(p for p in manifest.parent.iterdir()
                       if p.is_file() and p.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE")))
        texts = [f.read_text(encoding="utf-8", errors="replace").strip() for f in files]
        licence = _licence_name(data)
        if not licence and any(t.startswith(("The MIT License", "MIT License")) for t in texts):
            licence = "MIT (from its licence file; its package.json names no licence)"
        packages[(name, version)] = (licence or "not stated", texts)
    lines = [
        "Third-party notices for taskweave_mcp/static/mermaid.min.js",
        "",
        f"mermaid.min.js is Mermaid {VERSION} (MIT, see mermaid-LICENSE.txt) as published on npm. It bundles code from",
        f"the packages below. The list is Mermaid {VERSION}'s production dependency tree as resolved from the npm",
        "registry (scripts/vendor_mermaid.py documents how it was made); the versions bundled in the published file",
        "may differ in the patch version. Each package's licence text follows the list.",
        "",
    ]
    lines += [f"- {name} {version}: {licence}" for (name, version), (licence, _) in sorted(packages.items())]
    for (name, version), (licence, texts) in sorted(packages.items()):
        short = licence.split(" (from", 1)[0]
        lines += ["", "=" * 78, f"{name} {version} ({short})", "=" * 78, ""]
        lines += texts or [f"No licence file is included in the package; its package.json declares {licence}."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="verify the vendored bundle without downloading")
    group.add_argument("--print-hashes", action="store_true", help="download and print the hashes to pin")
    group.add_argument("--notices", metavar="DIR", type=Path,
                       help="rewrite the third-party notices from DIR/node_modules (see the module docstring)")
    args = parser.parse_args(argv)
    if args.notices:
        NOTICES.write_bytes(notices(args.notices).encode("utf-8"))
        print(f"Wrote {NOTICES.relative_to(ROOT)}.")
        return 0
    if args.check:
        if not BUNDLE.is_file() or sha256(BUNDLE.read_bytes()) != BUNDLE_SHA256:
            print(f"{BUNDLE.name} is missing or does not match the pinned SHA-256.", file=sys.stderr)
            return 1
        print(f"Mermaid {VERSION}: {BUNDLE.name} matches the pinned SHA-256.")
        return 0
    files = extract(download())
    bundle = files["package/dist/mermaid.min.js"]
    if args.print_hashes:
        print(f"TARBALL_SHA512 = {TARBALL_SHA512!r} (verified)")
        print(f"BUNDLE_SHA256 = {sha256(bundle)!r}")
        return 0
    if sha256(bundle) != BUNDLE_SHA256:
        raise SystemExit(f"Bundle SHA-256 mismatch: got {sha256(bundle)}")
    STATIC.mkdir(parents=True, exist_ok=True)
    for name, target in MEMBERS.items():
        target.write_bytes(files[name])
    print(f"Wrote Mermaid {VERSION} ({len(bundle):,} bytes) and its licence to {STATIC.relative_to(ROOT)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
