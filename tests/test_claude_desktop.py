"""The Claude Desktop config writer: candidate discovery, preview, backup and atomic replace."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from taskweave_mcp import claude_desktop as cd

ENTRY = {"command": "C:/venv/taskweave.exe", "args": ["--profile", "a", "--transport", "stdio"]}


def config_at(folder: Path, data=None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / cd.CONFIG_NAME
    if data is not None:
        path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_entry_uses_the_profile_and_the_config_only_when_it_is_not_the_default():
    default = Path("/cfg/taskweave.toml")
    assert cd.entry("C:/venv/taskweave.exe", "a", default, default) == ENTRY
    custom_path = Path("/other/custom.toml")
    custom = cd.entry("C:/venv/taskweave.exe", "a", custom_path, default)
    assert custom["args"] == ["--profile", "a", "--config", str(custom_path), "--transport", "stdio"]
    with pytest.raises(cd.ClaudeDesktopError, match="profile"):
        cd.entry("C:/taskweave.exe", "", default, default)


def test_candidate_paths_windows_appdata_then_store_tree(tmp_path):
    roaming = tmp_path / "Roaming"
    local = tmp_path / "Local"
    store = local / "Packages" / "Claude_test" / "LocalCache" / "Roaming" / "Claude"
    store.mkdir(parents=True)
    paths = cd.candidate_paths(
        platform="win32", environ={"APPDATA": str(roaming), "LOCALAPPDATA": str(local)}, home=tmp_path,
    )
    assert paths == [roaming / "Claude" / cd.CONFIG_NAME, store / cd.CONFIG_NAME]


def test_candidate_paths_macos_and_linux(tmp_path):
    home = tmp_path / "home"
    assert cd.candidate_paths(platform="darwin", environ={}, home=home) == [
        home / "Library" / "Application Support" / "Claude" / cd.CONFIG_NAME,
    ]
    assert cd.candidate_paths(platform="linux", environ={}, home=home) == []


def test_candidates_returns_metadata_and_the_taskweave_flag_but_no_contents(tmp_path):
    roaming = tmp_path / "Roaming"
    first_data = {"mcpServers": {"taskweave": ENTRY, "other": {"env": {"SECRET": "do-not-leak"}}}}
    first = config_at(roaming / "Claude", first_data)
    local = tmp_path / "Local"
    second = config_at(local / "Packages" / "Claude_test" / "LocalCache" / "Roaming" / "Claude", {"mcpServers": {}})
    found = cd.candidates(
        platform="win32", environ={"APPDATA": str(roaming), "LOCALAPPDATA": str(local)}, home=tmp_path,
    )
    assert [item["path"] for item in found] == [str(first), str(second)]
    assert found[0]["has_taskweave"] is True and found[1]["has_taskweave"] is False
    assert found[0]["size"] == first.stat().st_size and found[0]["modified"].endswith("+00:00")
    dumped = json.dumps(found)
    assert "do-not-leak" not in dumped and "SECRET" not in dumped


def test_candidates_skips_a_link(tmp_path):
    real = config_at(tmp_path / "real", {"mcpServers": {}})
    link = tmp_path / "Roaming" / "Claude" / cd.CONFIG_NAME
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("cannot create a symbolic link here")
    found = cd.candidates(platform="win32", environ={"APPDATA": str(tmp_path / "Roaming")}, home=tmp_path)
    assert found == []


def test_candidates_one_none_and_a_folder_without_the_file(tmp_path):
    roaming = tmp_path / "Roaming"
    env = {"APPDATA": str(roaming)}
    assert cd.candidates(platform="win32", environ=env, home=tmp_path) == []
    folder = roaming / "Claude"
    folder.mkdir(parents=True)
    assert cd.candidates(platform="win32", environ=env, home=tmp_path) == []
    config = config_at(folder, {"mcpServers": {}})
    found = cd.candidates(platform="win32", environ=env, home=tmp_path)
    assert len(found) == 1 and found[0]["path"] == str(config)


def test_preview_new_unchanged_and_different_never_returns_file_values(tmp_path):
    path = config_at(tmp_path, {"mcpServers": {"other": {"env": {"SECRET": "do-not-leak"}}}})
    new = cd.preview(path, ENTRY)
    assert new["status"] == "new" and new["other_servers"] == ["other"] and new["old"] is None
    assert new["config_hash"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert "do-not-leak" not in json.dumps(new)

    path.write_text(json.dumps({"mcpServers": {"taskweave": ENTRY}}), encoding="utf-8")
    assert cd.preview(path, ENTRY)["status"] == "unchanged"

    old = {"command": "old", "args": ["--old"], "env": {"API_KEY": "do-not-leak"}}
    path.write_text(json.dumps({"mcpServers": {"taskweave": old}}), encoding="utf-8")
    different = cd.preview(path, ENTRY)
    assert different["status"] == "different"
    assert different["old"] == {"command": "old", "args": ["--old"], "env_keys": ["API_KEY"]}
    assert "do-not-leak" not in json.dumps(different)


def test_apply_preserves_other_keys_order_and_a_byte_exact_backup(tmp_path):
    path = config_at(tmp_path, None)
    original = (
        b'{\n  "zeta": 1,\n  "mcpServers": {"other": {"command": "x"}, "second": {"command": "y"}},\n'
        b'  "alpha": 2\n}\n'
    )
    path.write_bytes(original)
    preview = cd.preview(path, ENTRY)
    result = cd.apply(path, ENTRY, preview["config_hash"], confirm=True)
    assert result["status"] == "written" and result["backup"].startswith(path.name + cd.BACKUP_MARK)
    new = json.loads(path.read_text(encoding="utf-8"))
    assert list(new) == ["zeta", "mcpServers", "alpha"]
    assert list(new["mcpServers"]) == ["other", "second", "taskweave"]
    assert new["zeta"] == 1 and new["alpha"] == 2
    assert new["mcpServers"]["other"] == {"command": "x"}
    assert new["mcpServers"]["second"] == {"command": "y"}
    assert (tmp_path / result["backup"]).read_bytes() == original

    again = cd.preview(path, ENTRY)
    assert again["status"] == "unchanged"
    before = path.stat().st_mtime_ns
    second = cd.apply(path, ENTRY, again["config_hash"], confirm=True)
    assert second["status"] == "unchanged" and second["backup"] is None
    assert path.stat().st_mtime_ns == before, "an unchanged apply must not touch the file"
    assert len(list(tmp_path.glob(path.name + cd.BACKUP_MARK + "*"))) == 1


def test_apply_a_different_entry_needs_replace_and_keeps_the_backup(tmp_path):
    path = config_at(tmp_path, {"mcpServers": {"taskweave": {"command": "old", "args": []}}})
    original = path.read_bytes()
    preview = cd.preview(path, ENTRY)
    with pytest.raises(cd.ClaudeDesktopError, match="different TaskWeave"):
        cd.apply(path, ENTRY, preview["config_hash"], confirm=True)
    assert path.read_bytes() == original
    result = cd.apply(path, ENTRY, preview["config_hash"], confirm=True, replace=True)
    assert result["status"] == "written"
    assert json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["taskweave"] == ENTRY
    assert (tmp_path / result["backup"]).read_bytes() == original


def test_apply_preserves_unicode_and_an_empty_mcp_servers_object(tmp_path):
    path = config_at(tmp_path, {"greeting": "caf\u00e9", "mcpServers": {}})
    preview = cd.preview(path, ENTRY)
    cd.apply(path, ENTRY, preview["config_hash"], confirm=True)
    new = json.loads(path.read_text(encoding="utf-8"))
    assert new["greeting"] == "caf\u00e9"
    assert new["mcpServers"]["taskweave"] == ENTRY


def test_a_missing_file_is_refused_and_never_created(tmp_path):
    path = tmp_path / cd.CONFIG_NAME
    with pytest.raises(cd.ClaudeDesktopError, match="does not exist"):
        cd.preview(path, ENTRY)
    with pytest.raises(cd.ClaudeDesktopError, match="does not exist"):
        cd.apply(path, ENTRY, None, confirm=True)
    assert not path.exists()


def test_apply_refuses_without_confirmation(tmp_path):
    path = config_at(tmp_path, {"mcpServers": {}})
    preview = cd.preview(path, ENTRY)
    with pytest.raises(cd.ClaudeDesktopError, match="Confirm"):
        cd.apply(path, ENTRY, preview["config_hash"], confirm=False)
    assert json.loads(path.read_text(encoding="utf-8")) == {"mcpServers": {}}


def test_preview_refuses_bad_json_a_top_level_array_a_bad_mcp_servers_and_garbage(tmp_path):
    path = config_at(tmp_path, None)
    path.write_text("{", encoding="utf-8")
    with pytest.raises(cd.ClaudeDesktopError, match="not valid JSON"):
        cd.preview(path, ENTRY)
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(cd.ClaudeDesktopError, match="JSON object"):
        cd.preview(path, ENTRY)
    path.write_text('{"mcpServers": "not an object"}', encoding="utf-8")
    with pytest.raises(cd.ClaudeDesktopError, match="not an object"):
        cd.preview(path, ENTRY)
    path.write_text("", encoding="utf-8")
    with pytest.raises(cd.ClaudeDesktopError, match="not valid JSON"):
        cd.preview(path, ENTRY)


def test_an_unreadable_file_is_refused_without_writing(tmp_path, monkeypatch):
    path = config_at(tmp_path, {"mcpServers": {}})
    original = path.read_bytes()

    def deny(self, *args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "open", deny)
    with pytest.raises(cd.ClaudeDesktopError, match="could not be read"):
        cd.preview(path, ENTRY)
    assert path.stat().st_size == len(original)


def test_preview_refuses_a_file_over_one_megabyte(tmp_path):
    path = config_at(tmp_path, None)
    path.write_bytes(b"x" * (cd.MAX_BYTES + 1))
    with pytest.raises(cd.ClaudeDesktopError, match="larger than 1 MB"):
        cd.preview(path, ENTRY)


def test_links_are_refused_for_the_file_and_the_folder(tmp_path):
    real = config_at(tmp_path / "real", {"mcpServers": {}})
    file_link = tmp_path / cd.CONFIG_NAME
    try:
        file_link.symlink_to(real)
    except OSError:
        pytest.skip("cannot create a symbolic link here")
    with pytest.raises(cd.ClaudeDesktopError, match="link"):
        cd.preview(file_link, ENTRY)

    folder_link = tmp_path / "folder-link"
    try:
        folder_link.symlink_to(tmp_path / "real", target_is_directory=True)
    except OSError:
        pytest.skip("cannot create a directory link here")
    with pytest.raises(cd.ClaudeDesktopError, match="folder is a link"):
        cd.preview(folder_link / cd.CONFIG_NAME, ENTRY)


def test_an_existing_backup_link_is_skipped_and_never_overwritten(tmp_path, monkeypatch):
    path = config_at(tmp_path, {"mcpServers": {}})
    preview = cd.preview(path, ENTRY)

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

    monkeypatch.setattr(cd, "datetime", FixedDatetime)
    sentinel = tmp_path / "sentinel.txt"
    sentinel.write_text("keep me", encoding="utf-8")
    first_name = path.name + cd.BACKUP_MARK + "20260102T030405Z"
    try:
        (tmp_path / first_name).symlink_to(sentinel)
    except OSError:
        pytest.skip("cannot create a symbolic link here")
    result = cd.apply(path, ENTRY, preview["config_hash"], confirm=True)
    assert result["backup"] == first_name + ".1"
    assert sentinel.read_text(encoding="utf-8") == "keep me"


def test_a_busy_replace_removes_the_temporary_file_and_the_backup(tmp_path, monkeypatch):
    path = config_at(tmp_path, {"mcpServers": {}})
    original = path.read_bytes()
    preview = cd.preview(path, ENTRY)

    def busy(*args, **kwargs):
        raise PermissionError("in use")

    monkeypatch.setattr(cd.os, "replace", busy)
    with pytest.raises(cd.ConfigBusy, match="Quit it completely"):
        cd.apply(path, ENTRY, preview["config_hash"], confirm=True)
    assert path.read_bytes() == original
    assert list(tmp_path.glob(path.name + ".tmp-*")) == []
    assert list(tmp_path.glob(path.name + cd.BACKUP_MARK + "*")) == []


def test_another_replace_error_removes_the_temporary_file_and_the_backup(tmp_path, monkeypatch):
    path = config_at(tmp_path, {"mcpServers": {}})
    original = path.read_bytes()
    preview = cd.preview(path, ENTRY)

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(cd.os, "replace", broken)
    with pytest.raises(cd.ClaudeDesktopError, match="Could not write"):
        cd.apply(path, ENTRY, preview["config_hash"], confirm=True)
    assert path.read_bytes() == original
    assert list(tmp_path.glob(path.name + ".tmp-*")) == []
    assert list(tmp_path.glob(path.name + cd.BACKUP_MARK + "*")) == []


def test_a_changed_file_between_preview_and_apply_is_refused(tmp_path):
    path = config_at(tmp_path, {"mcpServers": {}})
    preview = cd.preview(path, ENTRY)
    path.write_text(json.dumps({"mcpServers": {"other": {}}}), encoding="utf-8")
    changed = path.read_bytes()
    with pytest.raises(cd.ConfigChanged, match="changed after the preview"):
        cd.apply(path, ENTRY, preview["config_hash"], confirm=True)
    assert path.read_bytes() == changed
    assert list(tmp_path.glob(path.name + cd.BACKUP_MARK + "*")) == []


def test_relative_and_wrongly_named_paths_are_refused(tmp_path):
    with pytest.raises(cd.ClaudeDesktopError, match="full path"):
        cd.preview(Path("claude_desktop_config.json"), ENTRY)
    with pytest.raises(cd.ClaudeDesktopError, match="file name"):
        cd.preview(tmp_path / "other.json", ENTRY)
    with pytest.raises(cd.ClaudeDesktopError, match="folder does not exist"):
        cd.preview(tmp_path / "missing" / cd.CONFIG_NAME, ENTRY)


def test_allowed_path_accepts_only_claude_desktops_own_locations(tmp_path):
    appdata, local = tmp_path / "Roaming", tmp_path / "Local"
    store = local / "Packages" / "Claude_pzs8sxrjxfjjc"
    store.mkdir(parents=True)
    env = {"APPDATA": str(appdata), "LOCALAPPDATA": str(local)}
    win = {"platform": "win32", "environ": env, "home": tmp_path}
    assert cd.allowed_path(appdata / "Claude" / cd.CONFIG_NAME, **win)
    assert cd.allowed_path(store / "LocalCache" / "Roaming" / "Claude" / cd.CONFIG_NAME, **win)
    assert not cd.allowed_path(tmp_path / "Claude" / cd.CONFIG_NAME, **win)  # right name, wrong place
    assert not cd.allowed_path(appdata / "Other" / cd.CONFIG_NAME, **win)
    mac = {"platform": "darwin", "environ": {}, "home": tmp_path}
    assert cd.allowed_path(tmp_path / "Library" / "Application Support" / "Claude" / cd.CONFIG_NAME, **mac)
    assert not cd.allowed_path(tmp_path / ".config" / "Claude" / cd.CONFIG_NAME, **mac)
    linux = {"platform": "linux", "environ": {}, "home": tmp_path}
    assert not cd.allowed_path(tmp_path / ".config" / "Claude" / cd.CONFIG_NAME, **linux)
    assert "not supported" in cd.where_claude_keeps_it(**linux)
    assert str(appdata / "Claude" / cd.CONFIG_NAME) in cd.where_claude_keeps_it(**win)
