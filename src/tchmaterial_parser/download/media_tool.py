# -*- coding: utf-8 -*-
"""按需安装本应用专用的 FFmpeg，不执行安装脚本，也不修改系统 PATH。"""

import hashlib
import os
import platform
import re
import stat
import tempfile
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Lock
from typing import BinaryIO

import requests

from .. import catalog
from ..staged_download import stage_download


class MediaToolError(RuntimeError):
    """安装失败或取消时可直接展示给用户的信息。"""


@dataclass(frozen=True)
class Package:
    tag: str
    size: int
    sha256: str
    blake2b_256: str
    member: str
    binary_size: int
    binary_sha256: str

    @property
    def url(self) -> str:
        key = self.blake2b_256
        name = f"imageio_ffmpeg-{_VERSION}-py3-none-{self.tag}.whl"
        return f"https://files.pythonhosted.org/packages/{key[:2]}/{key[2:4]}/{key[4:]}/{name}"


# 发行包来自 https://pypi.org/project/imageio-ffmpeg/0.8.2/ 。
# 更新版本时同步核对 PyPI 给出的包摘要和包内各可执行文件的大小及 SHA-256。
_VERSION = "0.8.2"
_PACKAGES = {p.tag: p for p in (
    Package(
        "macosx_10_13_x86_64", 26974745,
        "f9cbd6416cf0238f0e94167d91b3326b22d4588eeae1fd788c2e7cac9fc0c7c5",
        "9aba3fec33193ac1ac28eb1a096d753955fa1db6cb09affc9eb935f3f6abbb2f",
        "imageio_ffmpeg/binaries/ffmpeg-macos-x86_64-v9.0.2", 80827688,
        "a45b462cf91ed89148ae218c4577e30896485d7a6792c3673bcf5f823fa01b63",
    ),
    Package(
        "macosx_12_0_arm64", 22625837,
        "113f7c0b6ea4bbc67005ddb0d8b63ed27a35b01c13c79ea9c459442f627aa4f3",
        "dc4d6dd3d55215c69761ffcdd5042ac761cc8b70f2777f363e0e7850336523d0",
        "imageio_ffmpeg/binaries/ffmpeg-macos-aarch64-v9.0", 52070376,
        "591260c945d0eef150e3bf82b0ef988bd36a9cecc18ff05d6679617159f0a95e",
    ),
    Package(
        "manylinux_2_28_aarch64", 60956994,
        "adc2265a001ea60b92b11898c01e47a4d1f3ff8443d7d5992c8e907dbfe8da92",
        "1fbb215ed2738b3bc7ecfd2021d6017fcecfdd596615ff2ee4316e04ddd34868",
        "imageio_ffmpeg/binaries/ffmpeg-linux-aarch64-v9.0.2", 130865896,
        "0b0b5ac30495b4e07ce1321b8d58200f901f57782884a8b6b264c7528c2c9e77",
    ),
    Package(
        "manylinux_2_28_x86_64", 67998765,
        "4749aa8d7c46c0c194373e97d0dba0b8cee66cd1c4fcea84a91ac37d46f79dc1",
        "5d143b70aad546d18016d41ab45f41046ea0ab857a9b353fdf12f3f07a7a6f15",
        "imageio_ffmpeg/binaries/ffmpeg-linux-x86_64-v9.0.2", 172692552,
        "0d709a0bed1a43f24cd2c420878c63afea4580671b6949ad19ed124572f3bc3d",
    ),
    Package(
        "win_amd64", 38893844,
        "c5d528e1daa9c17c71d7a600c31e1a0983ca739a20dd014159b2b7431b0b1ea7",
        "d90773b19acba7237928a8199c5526d9370b842bf51db457c4cbe835d7d2b9cd",
        "imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v9.0.2.exe", 105423872,
        "3256173f3f8bffd7df12227c68adf68025edb1832273a9530688a7bb1ed8edec",
    ),
    Package(
        "win_arm64", 37500044,
        "bfff5584740caa1e84375f53d3e7dc2dd12051d5c56e3bc3611c76c6e2300c76",
        "7fd3577da0f5ad1f7baec1e7c2052bf6a837de4799b634754a36374348da0184",
        "imageio_ffmpeg/binaries/ffmpeg-win-aarch64-v9.0.1.exe", 78507008,
        "a169b9d26b2380be66211022525c9ac16affc923ba05b561024e57c5ed4281f9",
    ),
)}
_EXECUTABLE = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
_CHUNK_SIZE = 256 * 1024
_install_lock = Lock()
_verified = None


def _at_least(version: str, major: int, minor: int) -> bool:
    match = re.match(r"^(\d+)\.(\d+)", version)
    return bool(match and (int(match[1]), int(match[2])) >= (major, minor))


def get_package() -> Package | None:
    """只提供已有对应构建且满足最低系统要求的组件。"""
    system = platform.system()
    machine = platform.machine().lower()
    arm = machine in ("aarch64", "arm64")
    if not arm and machine not in ("amd64", "x86_64"):
        return None
    if system == "Windows" and _at_least(platform.version(), 10, 0):
        return _PACKAGES["win_arm64" if arm else "win_amd64"]
    if system == "Darwin":
        version = platform.mac_ver()[0]
        if arm and _at_least(version, 12, 0):
            return _PACKAGES["macosx_12_0_arm64"]
        if not arm and _at_least(version, 10, 13):
            return _PACKAGES["macosx_10_13_x86_64"]
    if system == "Linux":
        try:
            libc, version = platform.libc_ver()
        except OSError:
            return None
        if libc == "glibc" and _at_least(version, 2, 28):
            return _PACKAGES["manylinux_2_28_aarch64" if arm else "manylinux_2_28_x86_64"]
    return None


def _system_ffmpeg() -> str | None:
    directories = os.get_exec_path()
    if os.name != "nt":
        directories.extend(("/opt/homebrew/bin", "/usr/local/bin"))
    for directory in directories:
        path = Path(directory) / _EXECUTABLE
        try:
            if path.is_absolute() and path.is_file() and os.access(path, os.X_OK):
                return str(path)
        except OSError:
            continue
    return None


def _check_path(path: Path, *, directory: bool) -> os.stat_result:
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode)
            or os.name == "nt" and info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or os.name != "nt" and (info.st_uid != os.geteuid() or info.st_mode & 0o022)):
        raise MediaToolError("FFmpeg 缓存位置不安全，请使用自己的本机缓存目录。")
    return info


def _destination(package: Package, *, create: bool = False) -> Path:
    root = catalog.cache_dir()
    if not root.is_absolute() or ".." in root.parts or root.drive.startswith("\\\\"):
        raise MediaToolError("FFmpeg 缓存目录需要使用本机绝对路径。")
    folder = root / f"ffmpeg-{_VERSION}-{package.tag}"
    for directory in (root, folder):
        if create:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        _check_path(directory, directory=True)
    return folder / _EXECUTABLE


def _installed(path: Path, package: Package) -> bool:
    """相同文件只校验一次，文件被替换或属性改变后重新校验。"""
    global _verified
    try:
        before = _check_path(path, directory=False)
    except FileNotFoundError:
        return False
    if before.st_size != package.binary_size or not os.access(path, os.X_OK):
        return False
    key = (path, package.binary_sha256, before.st_dev, before.st_ino, before.st_size,
           before.st_mtime_ns, before.st_ctime_ns)
    if before.st_ino and key == _verified:
        return True
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(_CHUNK_SIZE), b""):
            digest.update(chunk)
    after = _check_path(path, directory=False)
    if (not os.path.samestat(before, after) or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns or before.st_ctime_ns != after.st_ctime_ns
            or digest.hexdigest() != package.binary_sha256):
        return False
    _verified = key
    return True


def find_ffmpeg() -> str | None:
    """优先使用明确的系统路径，其次查找已校验的本机副本。不会联网或创建目录。"""
    if path := _system_ffmpeg():
        return path
    try:
        if package := get_package():
            binary = _destination(package)
            if _installed(binary, package):
                return str(binary)
    except (OSError, RuntimeError):
        pass
    return None


def _checkpoint(cancel: Event) -> None:
    if cancel.is_set():
        raise MediaToolError("已取消 FFmpeg 安装。")


def _copy_checked(
    chunks: Iterable[bytes], output: BinaryIO, size: int, sha256: str, cancel: Event,
    progress: Callable[[int, int], None] | None = None,
) -> None:
    digest = hashlib.sha256()
    received = 0
    for chunk in chunks:
        _checkpoint(cancel)
        received += len(chunk)
        if received > size:
            raise MediaToolError("FFmpeg 文件超过预期大小，已停止安装。")
        output.write(chunk)
        digest.update(chunk)
        if progress:
            progress(received, size)
            _checkpoint(cancel)
    if received != size or digest.hexdigest() != sha256:
        raise MediaToolError("FFmpeg 文件不完整或校验失败，请重新下载。")


def _download(package: Package, archive: BinaryIO, cancel: Event, progress: Callable[[int, int], None]) -> None:
    # 单独的会话不读取系统代理和 .netrc，也不携带平台登录信息。
    with requests.Session() as session:
        session.trust_env = False
        with session.get(package.url, stream=True, timeout=(5, 20), allow_redirects=False,
                         headers={"Accept-Encoding": "identity"}) as response:
            length = response.headers.get("Content-Length")
            if (response.status_code != 200 or response.url != package.url
                    or response.headers.get("Content-Encoding", "identity").lower() != "identity"
                    or length is not None and length != str(package.size)):
                raise MediaToolError("FFmpeg 下载响应异常，请检查网络后重试。")
            _copy_checked(response.iter_content(_CHUNK_SIZE), archive, package.size, package.sha256, cancel, progress)


def _extract(package: Package, archive: BinaryIO, destination: Path, cancel: Event) -> None:
    # 仅从已校验的包读取指定成员，不使用压缩包的路径或权限写入本机。
    with zipfile.ZipFile(archive) as wheel:
        files = [item for item in wheel.infolist() if item.filename == package.member]
        if (len(files) != 1 or files[0].file_size != package.binary_size or files[0].flag_bits & 1
                or not stat.S_ISREG(files[0].external_attr >> 16)):
            raise MediaToolError("FFmpeg 安装包内容不符合预期，请重新下载。")
        with stage_download(str(destination)) as (output, publish):
            with wheel.open(files[0]) as source:
                chunks = iter(lambda: source.read(_CHUNK_SIZE), b"")
                _copy_checked(chunks, output, package.binary_size, package.binary_sha256, cancel)
            if os.name != "nt":
                os.fchmod(output.fileno(), 0o700)
            _checkpoint(cancel)
            publish()


def install_ffmpeg(cancel: Event, progress: Callable[[int, int], None]) -> str:
    """显式安装或修复本机组件。进度为下载字节数与总字节数，解包和校验也应在后台执行。"""
    _checkpoint(cancel)
    if not _install_lock.acquire(blocking=False):
        raise MediaToolError("FFmpeg 正在安装，请稍候。")
    try:
        package = get_package()
        if not package:
            raise MediaToolError("当前系统没有适配的组件，请自行安装 FFmpeg 并加入 PATH。")
        path = _destination(package, create=True)
        if not _installed(path, package):
            directory = path.parent.lstat()
            progress(0, package.size)
            _checkpoint(cancel)
            with tempfile.TemporaryFile(dir=path.parent) as archive:
                _download(package, archive, cancel, progress)
                _checkpoint(cancel)
                # 下载可能耗时较长，解包前再次检查目录，避免把组件写到替换后的路径。
                if _destination(package) != path or not os.path.samestat(directory, path.parent.lstat()):
                    raise MediaToolError("FFmpeg 缓存目录已更改，请重试。")
                _extract(package, archive, path, cancel)
            if not _installed(path, package):
                raise MediaToolError("FFmpeg 安装后校验失败，请检查缓存目录的执行权限。")
        return str(path)
    except MediaToolError:
        raise
    except requests.RequestException as error:
        _checkpoint(cancel)
        raise MediaToolError("无法从 PyPI 下载 FFmpeg，请检查网络后重试。") from error
    except zipfile.BadZipFile as error:
        raise MediaToolError("FFmpeg 安装包损坏，请重新下载。") from error
    except Exception as error:
        # Windows 原子写入失败还可能抛出 pywintypes.error。
        raise MediaToolError("无法安装 FFmpeg，请检查缓存目录权限和剩余空间后重试。") from error
    finally:
        _install_lock.release()
