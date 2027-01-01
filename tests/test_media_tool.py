import hashlib
import io
import os
import stat
import zipfile
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import requests

from src.tchmaterial_parser.download import media_tool as tool
from src.tchmaterial_parser.staged_download import stage_download


@pytest.mark.parametrize(("system", "machine", "version", "expected"), [
    ("Windows", "AMD64", "10.0.19045", "win_amd64"),
    ("Windows", "ARM64", "10.0.26100", "win_arm64"),
    ("Windows", "AMD64", "6.3", None),
    ("Windows", "i386", "10.0", None),
    ("Darwin", "x86_64", "10.13", "macosx_10_13_x86_64"),
    ("Darwin", "x86_64", "10.12.6", None),
    ("Darwin", "arm64", "12.0", "macosx_12_0_arm64"),
    ("Darwin", "arm64", "11.7", None),
    ("Linux", "aarch64", "2.28", "manylinux_2_28_aarch64"),
    ("Linux", "x86_64", "2.33", "manylinux_2_28_x86_64"),
    ("Linux", "x86_64", "2.9", None),
    ("Linux", "x86_64", "unknown", None),
    ("Linux", "riscv64", "2.36", None),
    ("FreeBSD", "x86_64", "13.1", None),
])
def test_package_compatibility(monkeypatch, system, machine, version, expected):
    monkeypatch.setattr(tool.platform, "system", lambda: system)
    monkeypatch.setattr(tool.platform, "machine", lambda: machine)
    monkeypatch.setattr(tool.platform, "version", lambda: version)
    monkeypatch.setattr(tool.platform, "mac_ver", lambda: (version, (), ""))
    monkeypatch.setattr(tool.platform, "libc_ver", lambda: ("glibc", version))
    package = tool.get_package()
    if expected is None:
        assert package is None
    else:
        assert package.tag == expected
        url = urlsplit(package.url)
        assert url.scheme == "https" and url.netloc == "files.pythonhosted.org"
        assert url.path.startswith("/packages/") and url.path.endswith(f"-{expected}.whl")
        assert not url.query and not url.fragment
        assert package.binary_size > package.size > 0
        assert all(len(bytes.fromhex(s)) == 32 for s in (package.sha256, package.binary_sha256, package.blake2b_256))


def test_unsupported_platform_and_cancel_leave_no_files(monkeypatch):
    monkeypatch.setattr(tool.platform, "system", lambda: "Linux")
    monkeypatch.setattr(tool.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(tool.platform, "libc_ver", lambda: ("musl", "2.31"))
    monkeypatch.setattr(tool, "_system_ffmpeg", lambda: None)
    monkeypatch.setattr(tool.catalog, "cache_dir", lambda: pytest.fail("不应访问缓存"))
    assert tool.find_ffmpeg() is None
    cancel = Event()
    with pytest.raises(tool.MediaToolError, match="没有适配"):
        tool.install_ffmpeg(cancel, lambda *_: None)
    cancel.set()
    with pytest.raises(tool.MediaToolError, match="取消"):
        tool.install_ffmpeg(cancel, lambda *_: None)


def test_absolute_path_precedes_cache_and_ignores_working_directory(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "bin").mkdir()
    (tmp_path / "relative").mkdir()
    for base in [tmp_path, tmp_path / "relative", tmp_path / "bin"]:
        item = base / tool._EXECUTABLE
        item.write_bytes(b"fake")
        item.chmod(0o700)
    monkeypatch.setattr(os, "get_exec_path", lambda: ["", ".", "relative", str(tmp_path / "denied"),
                                                      str(tmp_path / "bin")])
    original = Path.is_file

    def is_file(path):
        if path.parent.name == "denied":
            raise PermissionError
        return original(path)

    monkeypatch.setattr(Path, "is_file", is_file)
    monkeypatch.setattr(tool, "get_package", lambda: pytest.fail("不应访问缓存"))
    assert tool.find_ffmpeg() == str(item)


def _wheel(member, content, mode=stat.S_IFREG | 0o755):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        info = zipfile.ZipInfo(member)
        info.external_attr = mode << 16
        archive.writestr(info, content)
        archive.writestr("../unrelated.txt", b"ignored")
    return stream.getvalue()


@pytest.fixture
def sample(monkeypatch, tmp_path):
    package = tool._PACKAGES["win_amd64"]
    binary = b"synthetic executable"
    data = _wheel(package.member, binary)
    package = replace(package, size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                      binary_size=len(binary), binary_sha256=hashlib.sha256(binary).hexdigest())
    sample = SimpleNamespace(package=package, binary=binary, data=data, status=200, headers={}, calls=0,
                             cache=tmp_path / "cache", url=package.url)
    monkeypatch.setenv("TCHMATERIAL_CACHE_DIR", str(sample.cache))
    monkeypatch.setattr(tool, "_system_ffmpeg", lambda: None)
    monkeypatch.setattr(tool, "get_package", lambda: sample.package)
    monkeypatch.setattr(tool, "_CHUNK_SIZE", 8)

    def send(session, request, **kwargs):
        sample.calls += 1
        assert not session.trust_env and not kwargs["proxies"]
        assert not kwargs["allow_redirects"] and kwargs["stream"] and kwargs["timeout"]
        assert request.url == package.url and request.method == "GET"
        assert not {"authorization", "cookie", "proxy-authorization"} & {k.lower() for k in request.headers}
        assert request.headers["Accept-Encoding"] == "identity"
        response = requests.Response()
        response.status_code = sample.status
        response.url = sample.url
        response.headers.update(sample.headers)
        response.raw = io.BytesIO(sample.data)
        return response

    monkeypatch.setattr(requests.Session, "send", send)
    return sample


def _install():
    return Path(tool.install_ffmpeg(Event(), lambda *_: None))


def test_install_only_binary_and_detect_same_size_cache_replacement(sample, monkeypatch):
    assert tool.find_ffmpeg() is None
    assert not sample.cache.exists()
    progress = []
    path = Path(tool.install_ffmpeg(Event(), lambda n, total: progress.append((n, total))))
    assert path.is_absolute() and path.name == tool._EXECUTABLE
    assert path.read_bytes() == sample.binary and os.access(path, os.X_OK)
    assert [p for p in sample.cache.rglob("*") if p.is_file()] == [path]
    assert progress[0] == (0, len(sample.data)) and progress[-1] == (len(sample.data), len(sample.data))
    assert progress == sorted(progress)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", lambda *_: pytest.fail("未变化的文件无需重复读取"))
        assert tool.find_ffmpeg() == str(path)
        assert _install() == path
    assert sample.calls == 1
    old = path.stat()
    # 用全新的文件替换缓存，保留原大小和修改时间，验证文件身份变化会触发重新校验。
    with stage_download(str(path)) as (changed, publish):
        changed.write(b"x" * old.st_size)
        publish()
    path.chmod(0o700)
    os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert not os.path.samestat(old, path.stat())
    assert tool.find_ffmpeg() is None
    assert _install() == path and path.read_bytes() == sample.binary
    assert sample.calls == 2


@pytest.mark.parametrize("cause", ["redirect", "wrong_url", "size", "encoded", "truncated", "oversize", "digest"])
def test_reject_wrong_source_or_archive_before_unpacking(sample, cause, monkeypatch):
    if cause == "redirect":
        sample.status = 302
        sample.headers["Location"] = "https://example.invalid/file"
    elif cause == "wrong_url":
        sample.url = "https://example.invalid/file"
    elif cause == "size":
        sample.headers["Content-Length"] = "1"
    elif cause == "encoded":
        sample.headers["Content-Encoding"] = "gzip"
    elif cause == "truncated":
        sample.data = sample.data[:-1]
    elif cause == "oversize":
        sample.data += b"x"
    else:
        sample.data = b"x" + sample.data[1:]
    monkeypatch.setattr(tool, "_extract", lambda *_: pytest.fail("不应解包"))
    with pytest.raises(tool.MediaToolError, match="响应异常|校验失败|预期大小"):
        _install()
    assert sample.calls == 1 and not any(p.is_file() for p in sample.cache.rglob("*"))


@pytest.mark.parametrize("cause", ["missing", "symlink", "wrong_size", "wrong_digest", "not_zip"])
def test_reject_bad_binary_keeps_previous_copy(sample, cause):
    path = tool._destination(sample.package, create=True)
    path.write_bytes(b"old")
    if cause == "missing":
        sample.data = _wheel("../ffmpeg", sample.binary)
    elif cause == "symlink":
        sample.data = _wheel(sample.package.member, sample.binary, stat.S_IFLNK | 0o777)
    elif cause == "wrong_size":
        sample.data = _wheel(sample.package.member, sample.binary + b"x")
    elif cause == "wrong_digest":
        sample.data = _wheel(sample.package.member, b"x" * len(sample.binary))
    else:
        sample.data = b"not a zip file"
    sample.package = replace(sample.package, size=len(sample.data), sha256=hashlib.sha256(sample.data).hexdigest())
    with pytest.raises(tool.MediaToolError, match="安装包|校验失败"):
        _install()
    assert path.read_bytes() == b"old" and list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize("phase", ["start", "download", "downloaded", "extract"])
def test_cancel_cleanup_and_retry(sample, phase, monkeypatch):
    path = tool._destination(sample.package, create=True)
    path.write_bytes(b"old")
    cancel = Event()

    def progress(n, total):
        if ((phase == "start" and n == 0) or (phase == "download" and 0 < n < total)
                or (phase == "downloaded" and n == total)):
            cancel.set()

    if phase == "extract":
        original = zipfile.ZipExtFile.read

        def read(*args):
            data = original(*args)
            cancel.set()
            return data

        monkeypatch.setattr(zipfile.ZipExtFile, "read", read)
    with pytest.raises(tool.MediaToolError, match="取消"):
        tool.install_ffmpeg(cancel, progress)
    assert path.read_bytes() == b"old" and list(path.parent.iterdir()) == [path]
    if phase == "start":
        assert sample.calls == 0
    assert _install() == path and path.read_bytes() == sample.binary


def test_relative_cache_is_never_used(sample, monkeypatch):
    monkeypatch.chdir(sample.cache.parent)
    monkeypatch.setenv("TCHMATERIAL_CACHE_DIR", "relative")
    assert tool.find_ffmpeg() is None
    with pytest.raises(tool.MediaToolError, match="绝对路径"):
        _install()
    assert sample.calls == 0 and not Path("relative").exists()


def test_partial_timeout_and_retry_do_not_overwrite_existing_file(sample, monkeypatch):
    path = tool._destination(sample.package, create=True)
    path.write_bytes(b"old")

    def interrupted(response, size):
        yield response.raw.read(size)
        raise requests.Timeout("internal network details")

    with monkeypatch.context() as patch:
        patch.setattr(requests.Response, "iter_content", interrupted)
        with pytest.raises(tool.MediaToolError, match="检查网络") as error:
            _install()
        assert "internal" not in str(error.value)
    assert path.read_bytes() == b"old" and list(path.parent.iterdir()) == [path]
    assert _install() == path and path.read_bytes() == sample.binary


def test_reject_concurrent_install_and_cache_change_before_extract(sample, monkeypatch):
    other = sample.cache.with_name("other")
    with monkeypatch.context() as patch:
        patch.setenv("TCHMATERIAL_CACHE_DIR", str(other))
        tool._destination(sample.package, create=True)

    def progress(n, total):
        if n == 0:
            with pytest.raises(tool.MediaToolError, match="正在安装"):
                _install()
        if n == total:
            monkeypatch.setenv("TCHMATERIAL_CACHE_DIR", str(other))

    with pytest.raises(tool.MediaToolError, match="目录已更改"):
        tool.install_ffmpeg(Event(), progress)
    assert sample.calls == 1 and not any(p.is_file() for p in sample.cache.parent.rglob("*"))


def test_linked_binary_is_not_executed_or_replaced(sample):
    target = _install()
    other = target.with_suffix(".other")
    target.rename(other)
    try:
        target.symlink_to(other)
    except OSError:
        pytest.skip("当前系统不允许创建符号链接")
    assert tool.find_ffmpeg() is None
    with pytest.raises(tool.MediaToolError, match="不安全"):
        _install()
    assert target.is_symlink() and other.read_bytes() == sample.binary and sample.calls == 1
