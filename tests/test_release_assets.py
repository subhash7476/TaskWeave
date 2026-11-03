"""The README, the checksum generator and scripts/ must agree on every release asset."""

import importlib.util
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")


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


def test_the_readme_release_command_lists_every_asset_in_order():
    tokens = shlex.split(line_starting("gh release create vX.Y.Z "))
    start = tokens.index("vX.Y.Z") + 1
    end = tokens.index("--repo")
    assert tokens[start:end] == assets.release_assets("X.Y.Z")


def test_the_readme_checksum_command_uses_the_same_inputs():
    tokens = shlex.split(line_starting("python scripts/make_checksums.py "))
    assert tokens[2:] == assets.checksum_inputs("X.Y.Z")
    assert assets.CHECKSUM_FILE not in tokens


def gh_install_commands():
    """The `gh release download` lines that fetch the installer files, in the README and guide 2."""
    guide = (ROOT / "docs" / "guides" / "02-install-taskweave.md").read_text(encoding="utf-8")
    return [line.strip() for text in (README, guide) for line in text.splitlines()
            if line.strip().startswith("gh release download") and "install.ps1" in line]


def test_the_gh_install_command_downloads_the_checksum_file_and_every_windows_file():
    # Without SHA256SUMS.txt next to the wheel the installer cannot verify it ("not verified").
    commands = gh_install_commands()
    assert len(commands) == 2, commands
    windows = {Path(name).name for name in assets.INSTALLER_FILES if not name.endswith(".sh")}
    for command in commands:
        tokens = shlex.split(command)
        patterns = {tokens[i + 1] for i, token in enumerate(tokens) if token == "--pattern"}
        assert patterns == windows | {"*.whl", assets.CHECKSUM_FILE}, command
        assert "--tag" not in tokens, "gh release download takes the tag as its first argument, not --tag"


def test_no_doc_tells_gh_release_download_to_take_a_tag_flag():
    guide = (ROOT / "docs" / "guides" / "02-install-taskweave.md").read_text(encoding="utf-8")
    for text in (README, guide):
        assert "--tag v0.2.0rc1` (or the tag" not in text
        assert "to `gh release download`" not in text


def test_every_installer_file_named_by_the_list_exists():
    for name in assets.INSTALLER_FILES:
        assert (ROOT / name).is_file(), name
    assert (ROOT / "scripts" / "make_checksums.py").is_file()
