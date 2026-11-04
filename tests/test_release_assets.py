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


def gh_install_commands():
    """The `gh release download` lines in the README that fetch the installer files."""
    return [line.strip() for line in (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
            if line.strip().startswith("gh release download") and "install.ps1" in line]


def test_the_gh_install_command_downloads_the_checksum_file_and_the_installer_files():
    # Without SHA256SUMS.txt next to the wheel the installer cannot verify it ("not verified").
    commands = gh_install_commands()
    assert len(commands) == 1, commands
    tokens = shlex.split(commands[0])
    patterns = {tokens[i + 1] for i, token in enumerate(tokens) if token == "--pattern"}
    windows = {Path(name).name for name in assets.INSTALLER_FILES if not name.endswith(".sh")}
    assert windows | {"*.whl", assets.CHECKSUM_FILE} <= patterns, commands
    assert "--tag" not in tokens, "gh release download takes the tag as its first argument, not --tag"


def test_no_doc_tells_gh_release_download_to_take_a_tag_flag():
    guide = (ROOT / "docs" / "guides" / "02-install-taskweave.md").read_text(encoding="utf-8")
    for text in ((ROOT / "README.md").read_text(encoding="utf-8"), guide):
        assert "--tag v0.2.0rc1` (or the tag" not in text
        assert "to `gh release download`" not in text


def test_every_installer_file_named_by_the_list_exists():
    for name in assets.INSTALLER_FILES:
        assert (ROOT / name).is_file(), name
    assert (ROOT / "scripts" / "make_checksums.py").is_file()
