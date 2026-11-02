"""Stage 3, PR B1: the tunnel profile and start script generators (docs/architecture/tunnel-pr-b-plan.md).
Pure logic: runs on every platform. The process and route tests are in test_tunnel_profile_routes.py."""

import inspect
import re
from pathlib import Path

import pytest

from taskweave_mcp import tunnel_setup

FAKE_ID = "tunnel_" + "0123456789abcdef" * 2
PROFILE_YAML = """config_version: 1
control_plane:
  base_url: "https://api.openai.com"

  tunnel_id: "{tid}"
  api_key: "env:CONTROL_PLANE_API_KEY"
health:
  # Keep a fixed port when you want a stable local admin URL.
  # listen_addr: "127.0.0.1:0" is a comment and must not win
  listen_addr: "127.0.0.1:8080"
  # url_file: "/tmp/tunnel-client-health.url"
mcp:
  commands:
    - channel: main
      command: "cmd.exe /d /c C:/x/taskweave-stdio.cmd"
""".replace("{tid}", FAKE_ID)
SENTINEL = "sk-SENTINEL-do-not-leak-0123456789"


@pytest.mark.parametrize("name", ["taskweave", "a", "my_profile-2", "0abc"])
def test_profile_names_accepted(name):
    assert tunnel_setup.validate_profile_name(name) == name


@pytest.mark.parametrize("name", ["", "Taskweave", "-x", "_x", "a b", "a/b", "a\\b", "a" * 33, "x.yaml", None, 5])
def test_profile_names_refused(name):
    with pytest.raises(tunnel_setup.LauncherError):
        tunnel_setup.validate_profile_name(name)


@pytest.mark.parametrize("port,expected", [(8080, 8080), ("8080", 8080), (1024, 1024), (65535, 65535)])
def test_ports_accepted(port, expected):
    assert tunnel_setup.validate_port(port) == expected


@pytest.mark.parametrize("port", [0, 80, 1023, 65536, "x", "", None, True, 8080.5, [8080]])
def test_ports_refused(port):
    with pytest.raises(tunnel_setup.LauncherError):
        tunnel_setup.validate_port(port)


def test_the_profile_folder_is_inside_the_chosen_folder():
    folder = Path("E:/Apps/TaskWeave")
    assert tunnel_setup.profile_dir_for(folder) == folder / "tunnel-profiles"


def test_key_reference_defaults_to_the_clients_own_and_a_file_is_only_a_path():
    assert tunnel_setup.key_reference(None) == "env:CONTROL_PLANE_API_KEY"
    assert tunnel_setup.key_reference("env") == "env:CONTROL_PLANE_API_KEY"
    assert tunnel_setup.key_reference("file", "C:\\Keys\\tunnel.txt") == "file:C:/Keys/tunnel.txt"
    for bad in [("file", None), ("file", ""), ("file", "relative.txt"), ("file", "//server/share/k"),
                ("file", 'C:/k"ey'), ("file", "C:/k\nx"), ("file", "C:/k\u00e9"), ("other", None)]:
        with pytest.raises(tunnel_setup.LauncherError):
            tunnel_setup.key_reference(*bad)


def test_split_key_reference():
    assert tunnel_setup.split_key_reference("env:CONTROL_PLANE_API_KEY") == ("env", "CONTROL_PLANE_API_KEY")
    assert tunnel_setup.split_key_reference("env:MY_OWN_VAR") == ("env", "MY_OWN_VAR")
    assert tunnel_setup.split_key_reference("file:C:/k/t.txt") == ("file", "C:/k/t.txt")
    for bad in [None, "", "env:", "env:1BAD", "env:A B", "env:A;B", "env:$(x)", "file:", "secret", "literal-key", 5]:
        with pytest.raises(tunnel_setup.LauncherError):
            tunnel_setup.split_key_reference(bad)


def test_scan_profile_reads_three_values_and_skips_comments():
    assert tunnel_setup.scan_profile(PROFILE_YAML) == {
        "tunnel_id": FAKE_ID, "api_key": "env:CONTROL_PLANE_API_KEY", "port": 8080}


@pytest.mark.parametrize("text,port", [
    ('  listen_addr: "127.0.0.1:0"\n', None), ('  listen_addr: "127.0.0.1:80"\n', None),
    ('  listen_addr: "0.0.0.0:8080"\n', None), ('  listen_addr: "127.0.0.1:99999"\n', None),
    ("  listen_addr: 127.0.0.1:8080\n", None), ('  listen_addr: "127.0.0.1:9090"\n', 9090),
])
def test_scan_profile_port_rules(text, port):
    assert tunnel_setup.scan_profile(text)["port"] == port


def test_scan_profile_tolerates_garbage():
    assert tunnel_setup.scan_profile(None) == {"tunnel_id": None, "api_key": None, "port": None}
    assert tunnel_setup.scan_profile("\x00\xff not yaml {{{")["api_key"] is None


def test_init_arguments_are_fixed_words_plus_validated_values_and_never_force():
    tid = "tunnel_" + "a" * 32
    args = tunnel_setup.init_args(profile="taskweave", tunnel_id=tid, mcp_command="cmd.exe /d /c C:/x.cmd",
                                  profile_dir="E:/Apps/tunnel-profiles", port=8081,
                                  key_ref="env:CONTROL_PLANE_API_KEY")
    assert args == ["init", "--profile-dir", "E:/Apps/tunnel-profiles", "--sample", "sample_mcp_stdio_local",
                    "--profile", "taskweave", "--tunnel-id", tid, "--mcp-command", "cmd.exe /d /c C:/x.cmd",
                    "--health-listen-addr", "127.0.0.1:8081"]
    with_file = tunnel_setup.init_args(profile="p", tunnel_id="t", mcp_command="c", profile_dir="d", port=8080,
                                       key_ref="file:C:/k.txt")
    assert with_file[-2:] == ["--control-plane-api-key-ref", "file:C:/k.txt"]
    assert "--force" not in args and "--force" not in with_file


def script(**overrides):
    values = dict(client="E:\\Apps\\TaskWeave\\tunnel client\\tunnel-client.exe", profile="taskweave",
                  profile_dir="E:\\Apps\\TaskWeave\\tunnel-profiles", key_ref="env:CONTROL_PLANE_API_KEY")
    values.update(overrides)
    return tunnel_setup.start_script_text(**values)


def test_start_script_env_mode_exact_text():
    assert script() == "\r\n".join([
        "# TaskWeave tunnel start script (generated by the control center).",
        "# Leave this window open while ChatGPT uses TaskWeave. Close it to stop the tunnel.",
        "# The runtime key is typed here, kept in this window only, and never saved by TaskWeave.",
        "$client = 'E:\\Apps\\TaskWeave\\tunnel client\\tunnel-client.exe'",
        "$profileDir = 'E:\\Apps\\TaskWeave\\tunnel-profiles'",
        "$profileName = 'taskweave'",
        "",
        "# From tunnel-client 0.0.19 a stdio child that exits is restarted silently unless this is set.",
        "# Set as an environment variable only: older versions reject the flag and the YAML key.",
        "$env:MCP_STDIO_FAILURE_POLICY = 'exit'",
        "",
        "$secure = Read-Host -AsSecureString 'Runtime API key (typed here, not saved)'",
        "$plain = (New-Object System.Net.NetworkCredential('', $secure)).Password",
        "if ([string]::IsNullOrWhiteSpace($plain)) { Write-Host 'No key was entered.'; exit 1 }",
        "[Environment]::SetEnvironmentVariable('CONTROL_PLANE_API_KEY', $plain, 'Process')",
        "$plain = $null",
        "",
        "Write-Host 'Checking the setup...'",
        "& $client doctor --profile $profileName --profile-dir $profileDir --explain",
        "if ($LASTEXITCODE -ne 0) {",
        "  Write-Host 'The check failed (see above). Fix it and run this script again.'",
        "  exit $LASTEXITCODE",
        "}",
        "Write-Host 'Starting the tunnel. Leave this window open.'",
        "& $client run --profile $profileName --profile-dir $profileDir",
        "exit $LASTEXITCODE",
        "",
    ])


def test_the_variable_set_is_the_one_the_profile_names_never_a_default():
    text = script(key_ref="env:MY_TUNNEL_SECRET")
    assert "SetEnvironmentVariable('MY_TUNNEL_SECRET'" in text and "CONTROL_PLANE_API_KEY" not in text


def test_file_mode_has_no_prompt_and_sets_no_variable():
    text = script(key_ref="file:C:/Keys/tunnel.txt")
    assert "Read-Host" not in text and "SetEnvironmentVariable" not in text and "Keys" not in text
    assert "MCP_STDIO_FAILURE_POLICY = 'exit'" in text


@pytest.mark.parametrize("ref", [None, "", "literal-key-value", "env:", "env:A B", "env:$(calc)", "file:"])
def test_a_profile_that_names_no_usable_key_reference_is_an_error_not_a_default(ref):
    with pytest.raises(tunnel_setup.LauncherError, match="does not name where the runtime key comes from"):
        script(key_ref=ref)


def test_the_key_never_appears_in_any_generated_text(monkeypatch):
    """The generator has no parameter that could carry a key, and it does not read the environment either."""
    monkeypatch.setenv("CONTROL_PLANE_API_KEY", SENTINEL)
    monkeypatch.setenv("OPENAI_API_KEY", SENTINEL)
    for text in (script(), script(key_ref="file:C:/k.txt"), tunnel_setup.start_wrapper_text()):
        assert SENTINEL not in text
    assert set(inspect.signature(tunnel_setup.start_script_text).parameters) == {
        "client", "profile", "profile_dir", "key_ref"}


def test_start_script_quotes_an_apostrophe_and_refuses_what_it_cannot_hold():
    assert "'E:\\Bob''s Apps\\tc.exe'" in script(client="E:\\Bob's Apps\\tc.exe")
    for bad in ['E:\\a"b.exe', "E:\\a\nb.exe", "E:\\caf\u00e9\\tc.exe", ""]:
        with pytest.raises(tunnel_setup.LauncherError):
            script(client=bad)
    with pytest.raises(tunnel_setup.LauncherError):
        script(profile="Bad Name")


def test_start_files_are_ascii_with_crlf_line_endings():
    for text in (script(), script(key_ref="file:C:/k.txt"), tunnel_setup.start_wrapper_text()):
        text.encode("ascii")
        assert "\r\n" in text and re.search(r"(?<!\r)\n", text) is None


def test_the_wrapper_runs_the_script_next_to_it_and_explains_a_silent_failure():
    text = tunnel_setup.start_wrapper_text()
    assert 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0taskweave-tunnel.ps1"' in text
    assert "administrator may restrict scripts" in text and text.rstrip().endswith("pause")


def test_write_files_is_all_or_nothing_keeps_a_backup_and_refuses_relative_folders(tmp_path):
    files = {"a.ps1": "one\r\n", "b.cmd": "two\r\n"}
    paths, replaced = tunnel_setup.write_files(tmp_path, files)
    assert replaced is False and [p.name for p in paths] == ["a.ps1", "b.cmd"]
    (tmp_path / "b.cmd").write_bytes(b"edited by hand")
    (tmp_path / "a.ps1").unlink()
    with pytest.raises(FileExistsError):  # one target exists: nothing is written
        tunnel_setup.write_files(tmp_path, files)
    assert not (tmp_path / "a.ps1").exists() and (tmp_path / "b.cmd").read_bytes() == b"edited by hand"
    _, replaced = tunnel_setup.write_files(tmp_path, {"a.ps1": "new\r\n", "b.cmd": "new\r\n"}, overwrite=True)
    assert replaced is True and (tmp_path / "b.cmd.bak").read_bytes() == b"edited by hand"
    with pytest.raises(tunnel_setup.LauncherError, match="full folder"):
        tunnel_setup.write_files("relative", files)


def test_the_launcher_writer_still_behaves_as_before(tmp_path):
    path, replaced = tunnel_setup.write_launcher(tmp_path, "@echo off\r\n")
    assert path.name == "taskweave-stdio.cmd" and replaced is False
    with pytest.raises(FileExistsError):
        tunnel_setup.write_launcher(tmp_path, "@echo off\r\n")
    assert tunnel_setup.write_launcher(tmp_path, "@echo off\r\nrem 2\r\n", overwrite=True)[1] is True
    assert (tmp_path / "taskweave-stdio.cmd.bak").read_bytes() == b"@echo off\r\n"
