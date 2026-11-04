"""The README, the checksum generator and scripts/ must agree on every release asset."""

import importlib.util
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The release steps moved from the README to docs/maintainers/releasing.md (review item 2.2).
README = (ROOT / "docs" / "maintainers" / "releasing.md").read_text(encoding="utf-8")


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


assets = load("release_assets")


def line_starting(prefix: str) -> str:
    return next(line.strip() for line in README.splitlines() if line.strip().startswith(prefix))


def release_commands() -> dict[str, list[str]]:
    """repo -> the files of each `gh release create` line in the release steps."""
    found = {}
    for line in README.splitlines():
        if line.strip().startswith("gh release create vX.Y.Z "):
            tokens = shlex.split(line.strip())
            found[tokens[tokens.index("--repo") + 1]] = tokens[tokens.index("vX.Y.Z") + 1:tokens.index("--repo")]
    return found


def test_the_readme_release_command_lists_every_asset_in_order():
    assert release_commands()[assets.PRIVATE_REPO] == assets.release_assets("X.Y.Z")


def test_the_public_release_lists_the_user_files_and_never_the_sdist():
    public = release_commands()[assets.PUBLIC_REPO]
    assert public == assets.public_assets("X.Y.Z")
    assert not any(name.endswith(".tar.gz") for name in public)
    assert {"EULA.md", "constraints.txt", "SHA256SUMS.txt"} <= {name.rsplit("/", 1)[-1] for name in public}


def test_the_installer_downloads_from_the_public_repository_named_here():
    installer = (ROOT / "scripts" / "taskweave_install.py").read_text(encoding="utf-8")
    assert f'PUBLIC_REPO = "{assets.PUBLIC_REPO}"' in installer


def test_the_readme_checksum_command_uses_the_same_inputs():
    tokens = shlex.split(line_starting("python scripts/make_checksums.py "))
    assert tokens[2:] == assets.checksum_inputs("X.Y.Z")
    assert assets.CHECKSUM_FILE not in tokens


def test_every_installer_file_named_by_the_list_exists():
    for name in assets.INSTALLER_FILES:
        assert (ROOT / name).is_file(), name
    assert (ROOT / "scripts" / "make_checksums.py").is_file()
