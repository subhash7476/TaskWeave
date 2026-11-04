"""The public download (no gh, no account) and the licence agreement (review item 3.1)."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


ti = load("taskweave_install")
WHEEL = "taskweave_mcp-0.2.0-py3-none-any.whl"


class FakeGitHub:
    """Stands in for api.github.com and the release download URLs."""

    def __init__(self, monkeypatch, files: dict[str, bytes], digests: dict[str, str] | None = None,
                 tag: str = "v0.2.0", api_error: Exception | None = None):
        self.files, self.calls, self.api_error = files, [], api_error
        if digests is None:
            digests = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
        self.release = {"tag_name": tag, "assets": [
            {"name": name, "browser_download_url": f"https://example.invalid/{name}",
             **({"digest": f"sha256:{digests[name]}"} if name in digests else {})}
            for name in files]}
        monkeypatch.setattr(ti, "_https_get", self.get)

    def get(self, url, accept="application/octet-stream", timeout=60.0):
        self.calls.append(url)
        if url.startswith(ti.GITHUB_API):
            if self.api_error:
                raise self.api_error
            return json.dumps(self.release).encode()
        return self.files[url.rsplit("/", 1)[1]]


def http_error(code):
    return urllib.error.HTTPError("https://api.github.com/x", code, "error", {}, io.BytesIO(b""))


def test_the_default_repository_is_the_public_releases_repository():
    assert ti.REPO == ti.PUBLIC_REPO == "subhash7476/taskweave-releases"
    assert ti.DOWNLOAD_PAGE == "https://github.com/subhash7476/taskweave-releases/releases/latest"
    assert ti.build_parser().parse_args([]).repo == ti.PUBLIC_REPO
    assert ti.USER_AGENT == "taskweave-installer"  # a generic client name, never a person's details


def test_the_latest_release_is_downloaded_with_its_constraints_and_eula(monkeypatch, tmp_path):
    fake = FakeGitHub(monkeypatch, {WHEEL: b"wheel", "constraints.txt": b"mcp==1.30.0\n",
                                    "EULA.md": b"# EULA\n", "taskweave_mcp-0.2.0.tar.gz": b"sdist"})
    wheel, expected = ti.fetch_release_https("owner/public", None, tmp_path / "dl")
    assert wheel == tmp_path / "dl" / WHEEL and wheel.read_bytes() == b"wheel"
    assert expected == hashlib.sha256(b"wheel").hexdigest()
    assert (tmp_path / "dl" / "constraints.txt").read_bytes() == b"mcp==1.30.0\n"
    assert (tmp_path / "dl" / "EULA.md").is_file()
    assert not (tmp_path / "dl" / "taskweave_mcp-0.2.0.tar.gz").exists()  # only what the install needs
    assert fake.calls[0] == "https://api.github.com/repos/owner/public/releases/latest"


def test_a_tag_asks_for_that_release(monkeypatch, tmp_path):
    fake = FakeGitHub(monkeypatch, {WHEEL: b"wheel"}, tag="v0.2.0rc4")
    ti.fetch_release_https("owner/public", "v0.2.0rc4", tmp_path)
    assert fake.calls[0] == "https://api.github.com/repos/owner/public/releases/tags/v0.2.0rc4"


def test_a_download_that_does_not_match_githubs_checksum_is_refused(monkeypatch, tmp_path):
    FakeGitHub(monkeypatch, {WHEEL: b"tampered"}, digests={WHEEL: "0" * 64})
    with pytest.raises(ti.InstallError, match="does not match the checksum GitHub reports"):
        ti.fetch_release_https("owner/public", None, tmp_path)
    assert not (tmp_path / WHEEL).exists()


def test_a_constraints_file_that_does_not_match_is_refused_too(monkeypatch, tmp_path):
    good = hashlib.sha256(b"wheel").hexdigest()
    FakeGitHub(monkeypatch, {WHEEL: b"wheel", "constraints.txt": b"evil==1\n"},
               digests={WHEEL: good, "constraints.txt": "1" * 64})
    with pytest.raises(ti.InstallError, match="constraints.txt does not match"):
        ti.fetch_release_https("owner/public", None, tmp_path)


def test_a_missing_digest_returns_none_so_the_installer_says_it_could_not_check(monkeypatch, tmp_path):
    FakeGitHub(monkeypatch, {WHEEL: b"wheel"}, digests={})
    _, expected = ti.fetch_release_https("owner/public", None, tmp_path)
    assert expected is None


@pytest.mark.parametrize(("error", "words"), [
    (http_error(404), "No published release was found"),
    (http_error(403), "download limit"),
    (http_error(500), "HTTP 500"),
    (urllib.error.URLError("proxy refused"), "proxy refused"),
])
def test_each_failure_is_explained_in_words_with_the_browser_alternative(monkeypatch, tmp_path, error, words):
    FakeGitHub(monkeypatch, {WHEEL: b"wheel"}, api_error=error)
    with pytest.raises(ti.InstallError) as caught:
        ti.fetch_release_https("owner/public", None, tmp_path)
    assert words in str(caught.value)
    assert ti.DOWNLOAD_PAGE in str(caught.value)


def test_a_release_without_exactly_one_wheel_is_refused(monkeypatch, tmp_path):
    FakeGitHub(monkeypatch, {"other.whl": b"x"})
    with pytest.raises(ti.InstallError, match="exactly one"):
        ti.fetch_release_https("owner/public", None, tmp_path)


def test_only_https_download_addresses_are_used(monkeypatch, tmp_path):
    fake = FakeGitHub(monkeypatch, {WHEEL: b"wheel"})
    fake.release["assets"][0]["browser_download_url"] = "http://example.invalid/" + WHEEL
    with pytest.raises(ti.InstallError, match="no download address"):
        ti.fetch_release_https("owner/public", None, tmp_path)


def test_https_get_sends_no_credentials_and_caps_the_size(monkeypatch):
    seen = {}

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout):
        seen.update(dict(request.header_items()))
        return Response(b"x" * (ti.MAX_ASSET_BYTES + 2))

    monkeypatch.setattr(ti.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(ti.InstallError, match="larger than expected"):
        ti._https_get("https://example.invalid/big")
    assert seen.get("User-agent") == "taskweave-installer"
    assert not any(key.lower() == "authorization" for key in seen)


# ------------------------------------------------------------------ the licence agreement


def test_yes_accepts_and_the_agreement_is_shown_first(tmp_path, capsys):
    (tmp_path / "EULA.md").write_text("# EULA", encoding="utf-8")
    asked = []
    assert ti.accept_eula(tmp_path / "root", False, [tmp_path], ask=lambda q: asked.append(q) or "yes",
                          interactive=True) is True
    out = capsys.readouterr().out
    assert str(tmp_path / "EULA.md") in out and asked and not (tmp_path / "root").exists()


def test_anything_but_yes_installs_nothing(tmp_path):
    with pytest.raises(ti.InstallError, match="not accepted"):
        ti.accept_eula(tmp_path, False, [], ask=lambda q: "no", interactive=True)


def test_a_window_that_cannot_ask_needs_the_flag(tmp_path, capsys):
    with pytest.raises(ti.InstallError, match="--accept-eula"):
        ti.accept_eula(tmp_path, False, [], ask=lambda q: pytest.fail("must not ask"), interactive=False)
    assert ti.EULA_URL in capsys.readouterr().out  # no local copy: the published one is named


def test_the_flag_accepts_without_asking(tmp_path):
    assert ti.accept_eula(tmp_path, True, [], ask=lambda q: pytest.fail("must not ask")) is True


def test_an_accepted_version_is_not_asked_again_but_a_new_version_is(tmp_path):
    ti.record_eula(tmp_path)
    assert json.loads((tmp_path / "install.json").read_text(encoding="utf-8"))["eula_version"] == ti.EULA_VERSION
    assert ti.accept_eula(tmp_path, False, [], ask=lambda q: pytest.fail("must not ask"), interactive=True) is False
    ti.write_record(tmp_path, eula_version="an-older-text")
    assert ti.accept_eula(tmp_path, False, [], ask=lambda q: "yes", interactive=True) is True


def test_declining_creates_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr("builtins.input", lambda q: "no")
    monkeypatch.setattr(ti.sys.stdin, "isatty", lambda: True, raising=False)
    code = ti.main(["--root", str(tmp_path / "r"), "--workspace", str(tmp_path / "w")])
    assert code == 1 and not (tmp_path / "r").exists() and not (tmp_path / "w").exists()


def test_the_gh_flag_uses_the_github_cli_path(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(ti, "fetch_wheel", lambda repo, tag, dest: seen.append("gh") or (tmp_path / "w.whl", None))
    monkeypatch.setattr(ti, "fetch_release_https", lambda *a: pytest.fail("must use gh"))
    monkeypatch.setattr(ti, "local_wheel", lambda folder: None)
    monkeypatch.setattr(ti, "verify_wheel", lambda *a, **k: (_ for _ in ()).throw(ti.InstallError("stop here")))
    args = ti.build_parser().parse_args(["--gh", "--accept-eula", "--root", str(tmp_path / "r")])
    with pytest.raises(ti.InstallError, match="stop here"):
        ti.run_install(args)
    assert seen == ["gh"]
