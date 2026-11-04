"""The files every TaskWeave release carries, in one place.

Each version is released twice (review item 3.1):

* in the private source repository, with every file (``release_assets``), for the maintainer;
* in the public, releases-only repository ``PUBLIC_REPO``, with the files a user needs
  (``public_assets``; no sdist, which carries the tests and maintainer scripts).

The release commands in docs/maintainers/releasing.md and tests/test_release_assets.py must agree with
these lists, so a later release cannot quietly forget an installer file or the checksum file.
"""

from __future__ import annotations

VERSION = "X.Y.Z"
PRIVATE_REPO = "subhash7476/TaskWeave"
PUBLIC_REPO = "subhash7476/taskweave-releases"
WHEEL = "dist/taskweave_mcp-{version}-py3-none-any.whl"
SDIST = "dist/taskweave_mcp-{version}.tar.gz"
INSTALLER_FILES = (
    "scripts/install.ps1",
    "scripts/install.sh",
    "scripts/taskweave_install.py",
    "scripts/install.cmd",
)
CONSTRAINTS = "constraints.txt"  # the tested dependency versions the installer passes to pip
EULA = "EULA.md"  # the licence agreement the installer shows
CHECKSUM_FILE = "SHA256SUMS.txt"
# One zip per system holding everything an install needs, wheelhouse included (scripts/make_bundle.py).
BUNDLE = "dist/TaskWeave-{version}-{system}.zip"
# No windows-arm64 bundle in 0.2.0: cryptography and cffi (pinned in constraints.txt) have no Windows ARM64 wheels.
BUNDLE_SYSTEMS = ("windows-x64", "macos-x64", "macos-arm64", "linux-x64", "linux-arm64")


def bundles(version: str) -> list[str]:
    return [BUNDLE.format(version=version, system=system) for system in BUNDLE_SYSTEMS]


MCPB = "dist/TaskWeave-{version}.mcpb"  # the Claude Desktop extension (scripts/make_mcpb.py)
# The Docker image's recipe (docs/docker.md). Attached so that a user without the source can build the image
# from the release files: this, the wheel in a dist folder, and constraints.txt.
DOCKERFILE = "packaging/docker/Dockerfile"


def checksum_inputs(version: str) -> list[str]:
    return [WHEEL.format(version=version), SDIST.format(version=version), *INSTALLER_FILES, CONSTRAINTS, EULA,
            *bundles(version), MCPB.format(version=version), DOCKERFILE]


def release_assets(version: str) -> list[str]:
    return [*checksum_inputs(version), CHECKSUM_FILE]


def public_assets(version: str) -> list[str]:
    return [a for a in release_assets(version) if a != SDIST.format(version=version)]
