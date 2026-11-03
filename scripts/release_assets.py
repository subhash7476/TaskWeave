"""The files every TaskWeave release carries, in one place.

The README's release and checksum commands and tests/test_release_assets.py must agree with this
list, so a later release cannot quietly forget an installer file or the checksum file.
"""

from __future__ import annotations

VERSION = "X.Y.Z"
WHEEL = "dist/taskweave_mcp-{version}-py3-none-any.whl"
SDIST = "dist/taskweave_mcp-{version}.tar.gz"
INSTALLER_FILES = (
    "scripts/install.ps1",
    "scripts/install.sh",
    "scripts/taskweave_install.py",
    "scripts/install.cmd",
)
CONSTRAINTS = "constraints.txt"  # the tested dependency versions the installer passes to pip
CHECKSUM_FILE = "SHA256SUMS.txt"


def checksum_inputs(version: str) -> list[str]:
    return [WHEEL.format(version=version), SDIST.format(version=version), *INSTALLER_FILES, CONSTRAINTS]


def release_assets(version: str) -> list[str]:
    return [*checksum_inputs(version), CHECKSUM_FILE]
