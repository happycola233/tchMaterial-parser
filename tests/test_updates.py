"""合成发布记录，所有 HTTP 请求均由内存适配器接管。"""

from dataclasses import replace
import hashlib
import json
from threading import Event

import pytest
import requests
from requests.adapters import BaseAdapter

from src.tchmaterial_parser import updates


BODY = b"synthetic release bytes"
TAG = "v4.10"
FILE = "tchMaterial-parser-windows-x64.exe"
SOURCE = f"{updates.RELEASES_URL}/download/{TAG}/{FILE}"
CDN = "https://release-assets.githubusercontent.com/github-production-release-asset/test?sig=sample-test"


def metadata():
    return {
        "tag_name": TAG, "draft": False, "prerelease": False, "html_url": f"{updates.RELEASES_URL}/tag/{TAG}",
        "assets": [{
            "name": FILE, "browser_download_url": SOURCE, "state": "uploaded", "size": len(BODY),
            "digest": "sha256:" + hashlib.sha256(BODY).hexdigest(),
        }],
    }


class OfflineAdapter(BaseAdapter):
    def __init__(self):
        self.calls = []
        self.routes = {
            updates._LATEST_API: (200, json.dumps(metadata()).encode()),
            SOURCE: (302, CDN),
            CDN: (200, BODY),
        }

    def send(self, request, **kwargs):
        self.calls.append(request.url)
        assert request.method == "GET"
        assert kwargs["timeout"] and kwargs["verify"]
        for name in ("Authorization", "X-ND-AUTH", "Cookie", "Referer", "Origin"):
            assert name not in request.headers
        status, data = self.routes[request.url]
        response = requests.Response()
        response.url, response.request, response.status_code = request.url, request, status
        if status == 302:
            response.headers["Location"] = data
            data = b""
        response._content, response._content_consumed = data, True
        return response

    def close(self):
        pass


@pytest.fixture
def github(monkeypatch):
    adapter = OfflineAdapter()
    original = requests.Session

    def create():
        session = original()
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        return session

    # 即便实现发生回归，测试也不会读取用户代理配置或 .netrc。
    def no_environment(*args, **kwargs):
        raise AssertionError("更新检查不应读取当前用户的网络配置")

    monkeypatch.setattr(requests.sessions, "get_netrc_auth", no_environment)
    monkeypatch.setattr(requests.sessions, "get_environ_proxies", no_environment)
    monkeypatch.setattr(requests, "Session", create)
    monkeypatch.setattr(updates, "__version__", "4.9")
    monkeypatch.setattr(updates.platform, "system", lambda: "Windows")
    monkeypatch.setattr(updates.platform, "machine", lambda: "AMD64")
    return adapter


@pytest.mark.parametrize("system,arch,suffix", [
    ("Windows", "AMD64", "windows-x64.exe"), ("Windows", "ARM64", "windows-arm64.exe"),
    ("Darwin", "x86_64", "mac-x64.zip"), ("Darwin", "arm64", "mac-arm64.zip"),
    ("Linux", "x86_64", "linux-x64"), ("Linux", "aarch64", "linux-arm64"),
    ("Linux", "armv7l", None), ("Windows", "i386", None), ("unknown", "arm64", None),
])
def test_asset_follows_build_matrix(monkeypatch, system, arch, suffix):
    monkeypatch.setattr(updates.platform, "system", lambda: system)
    monkeypatch.setattr(updates.platform, "machine", lambda: arch)
    assert updates.platform_asset_name() == (f"tchMaterial-parser-{suffix}" if suffix else None)


def test_check_only_requests_public_metadata_then_a_confirmed_download_rechecks_it(github, tmp_path):
    release = updates.check_for_updates()
    assert github.calls == [updates._LATEST_API]
    assert release.newer and release.can_download and release.tag == TAG
    progress = []
    path = updates.download_update(release, tmp_path, progress=lambda *args: progress.append(args))
    assert github.calls == [updates._LATEST_API, updates._LATEST_API, SOURCE, CDN]
    assert path == tmp_path / FILE and path.read_bytes() == BODY
    assert progress[-1] == (len(BODY), len(BODY))
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("current", ["4.10", "4.10.0", "v4.10.1", "5.0"])
def test_rejects_equal_or_older_updates(github, tmp_path, monkeypatch, current):
    monkeypatch.setattr(updates, "__version__", current)
    release = updates.check_for_updates()
    assert not release.newer and not release.can_download
    with pytest.raises(updates.UpdateError):
        updates.download_update(release, tmp_path)
    assert github.calls == [updates._LATEST_API]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("overrides", [
    {"draft": True}, {"prerelease": True}, {"tag_name": "v4.11-rc1"}, {"tag_name": "v5.0/../test"},
    {"html_url": "https://github.com/other/test/releases/tag/v4.10"}, {"assets": None},
])
def test_rejects_unconfirmed_releases(github, overrides):
    with pytest.raises(updates.UpdateError):
        updates._parse_release({**metadata(), **overrides})


@pytest.mark.parametrize("digest", [None, "sha1:" + "0" * 64, "sha256:123", "sha256:" + "x" * 64])
def test_missing_or_bad_digest_disables_download(github, tmp_path, digest):
    data = metadata()
    data["assets"][0]["digest"] = digest
    release = updates._parse_release(data)
    assert release.newer and not release.can_download and "SHA-256" in release.notice
    with pytest.raises(updates.UpdateError):
        updates.download_update(release, tmp_path)
    assert not github.calls


def test_wrong_asset_or_mismatched_download_location_is_rejected(github, tmp_path):
    data = metadata()
    data["assets"][0]["browser_download_url"] = SOURCE.replace("happycola233", "somebody")
    with pytest.raises(updates.UpdateError):
        updates._parse_release(data)
    data["assets"][0]["name"] = "../malicious.exe"
    assert not updates._parse_release(data).can_download
    release = updates._parse_release(metadata())
    with pytest.raises(updates.UpdateError):
        updates.download_update(replace(release, filename="../malicious.exe"), tmp_path)
    assert not github.calls


@pytest.mark.parametrize("target", [
    "https://example.invalid/file", "http://release-assets.githubusercontent.com/file",
    "https://release-assets.githubusercontent.com.other.invalid/file", "https://github.com/other/file",
    "https://user@release-assets.githubusercontent.com/file", "https://release-assets.githubusercontent.com:8443/file",
])
def test_unsafe_redirects_are_rejected_before_following(github, tmp_path, target):
    github.routes[SOURCE] = (302, target)
    with pytest.raises(updates.UpdateError):
        updates.download_update(updates._parse_release(metadata()), tmp_path)
    assert github.calls == [updates._LATEST_API, SOURCE]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("body", [BODY + b"extra", BODY[:-1], b"x" * len(BODY)])
def test_false_size_or_digest_never_publishes_a_file(github, tmp_path, body):
    github.routes[CDN] = (200, body)
    with pytest.raises(updates.UpdateError):
        updates.download_update(updates._parse_release(metadata()), tmp_path)
    assert not list(tmp_path.iterdir())


def test_changed_release_is_checked_again_before_writing(github, tmp_path):
    release = updates.check_for_updates()
    changed = metadata()
    changed["assets"][0]["digest"] = "sha256:" + "0" * 64
    github.routes[updates._LATEST_API] = (200, json.dumps(changed).encode())
    with pytest.raises(updates.UpdateError, match="已变更"):
        updates.download_update(release, tmp_path)
    assert github.calls == [updates._LATEST_API, updates._LATEST_API]
    assert not list(tmp_path.iterdir())


def test_unrecognized_installed_version_cannot_trigger_an_update(github, monkeypatch):
    monkeypatch.setattr(updates, "__version__", "5.0.dev1")
    with pytest.raises(updates.UpdateError):
        updates.check_for_updates()
    assert not github.calls


@pytest.mark.parametrize("size", [0, -1, False, 2**31])
def test_bad_release_size_is_rejected_before_downloading(github, size):
    data = metadata()
    data["assets"][0]["size"] = size
    with pytest.raises(updates.UpdateError):
        updates._parse_release(data)
    assert not github.calls


def test_cancel_stops_the_check_or_removes_unpublished_bytes(github, tmp_path):
    cancel = Event()
    cancel.set()
    with pytest.raises(updates.UpdateCancelled):
        updates.check_for_updates(cancel)
    assert not github.calls
    cancel.clear()
    with pytest.raises(updates.UpdateCancelled):
        updates.download_update(updates._parse_release(metadata()), tmp_path, cancel, lambda *_: cancel.set())
    assert not list(tmp_path.iterdir())


def test_other_file_is_never_overwritten_even_when_created_during_download(github, tmp_path):
    path = tmp_path / FILE
    release = updates._parse_release(metadata())
    with pytest.raises(FileExistsError):
        updates.download_update(release, tmp_path, progress=lambda *_: path.write_bytes(b"existing"))
    with pytest.raises(FileExistsError):
        updates.download_update(release, tmp_path)
    assert path.read_bytes() == b"existing"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("status,body", [
    (200, b"invalid"), (200, b"0" * (updates._METADATA_LIMIT + 1)), (404, b""), (429, b""), (302, CDN),
])
def test_unavailable_or_malformed_release_endpoint_is_not_an_update(github, status, body):
    github.routes[updates._LATEST_API] = (status, body)
    with pytest.raises(updates.UpdateError):
        updates.check_for_updates()
    assert github.calls == [updates._LATEST_API]
