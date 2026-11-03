"""Write SHA256SUMS.txt for the files of a TaskWeave release.

GNU format, one line per file, names sorted and base names only, so the file is deterministic
and the installer can find a wheel's line from the folder it was downloaded into:

    0123...cdef  taskweave_mcp-0.2.0-py3-none-any.whl

    python scripts/make_checksums.py DIST/*.whl DIST/*.tar.gz scripts/install.*

The output is written to SHA256SUMS.txt in the current folder unless --output names another file.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import stat
import sys
from collections.abc import Sequence
from pathlib import Path


class ChecksumError(Exception):
    """A problem the user can act on; main() prints it without a traceback."""


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def is_link(path: Path) -> bool:
    """True for a symbolic link and, on Windows, for a junction."""
    if path.is_symlink():
        return True
    try:
        attributes = os.lstat(path).st_file_attributes
    except (AttributeError, OSError):
        return False
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def checksum_text(files: Sequence[Path]) -> str:
    """The exact bytes of SHA256SUMS.txt: sorted by base name, LF endings, no paths."""
    seen: dict[str, Path] = {}
    for path in files:
        if is_link(path):
            raise ChecksumError(f"{path} is a link. Pass the real file.")
        if not path.is_file():
            raise ChecksumError(f"{path} is not a file.")
        if path.name in seen:
            raise ChecksumError(
                f"Two files have the same name ({path.name}): {seen[path.name]} and {path}. Keep one of them."
            )
        seen[path.name] = path
    ordered = sorted(files, key=lambda item: item.name)
    return "".join(f"{sha256_of(path)}  {path.name}\n" for path in ordered)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="make_checksums", description="Write SHA256SUMS.txt for release files.",
    )
    parser.add_argument("files", nargs="+", help="files to checksum")
    parser.add_argument("--output", default="SHA256SUMS.txt", help="file to write (default: SHA256SUMS.txt)")
    args = parser.parse_args(argv)

    try:
        text = checksum_text([Path(name) for name in args.files])
    except (ChecksumError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    output = Path(args.output)
    try:
        output.write_bytes(text.encode("utf-8"))  # LF endings, no BOM
    except OSError as exc:
        print(f"Error: could not write {output}: {exc.strerror or exc}", file=sys.stderr)
        return 1
    print(f"Wrote {output} with {len(args.files)} checksums.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
