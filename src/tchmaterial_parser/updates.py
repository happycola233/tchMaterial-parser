# -*- coding: utf-8 -*-
"""只读检查项目的正式发布，按用户选择下载并核对 SHA-256，不运行更新包。"""

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
from threading import Event
from urllib.parse import urlsplit

import requests

from . import __version__
from .staged_download import stage_download

_REPOSITORY = "happycola233/tchMaterial-parser"
RELEASES_URL = f"https://github.com/{_REPOSITORY}/releases"
_LATEST_API = f"https://api.github.com/repos/{_REPOSITORY}/releases/latest"
_ASSET_HOSTS = {
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
    "github-releases.githubusercontent.com",
}
_METADATA_LIMIT = 2 * 1024 * 1024


class UpdateError(Exception):
    """可直接展示的错误，不包含网络异常中的临时下载地址。"""


class UpdateCancelled(UpdateError):
    pass


def _check_cancelled(cancel: Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise UpdateCancelled("已取消。")


def _version(tag: str) -> tuple[int, int, int]:
    # 本项目使用 v4.5、v3.3.4 等正式版本标签。不推断开发版和预发布版的先后关系。
    match = re.fullmatch(r"v?([0-9]{1,9})\.([0-9]{1,9})(?:\.([0-9]{1,9}))?", tag) if isinstance(tag, str) else None
    if not match:
        raise UpdateError("无法识别正式版本号，请到项目发布页查看。")
    return int(match[1]), int(match[2]), int(match[3] or 0)


def platform_asset_name() -> str | None:
    """对应 build-release.yml 的六种产物，未知架构不推荐近似版本。"""
    system = {"Windows": ("windows", ".exe"), "Darwin": ("mac", ".zip"), "Linux": ("linux", "")}.get(platform.system())
    machine = platform.machine().lower()
    arch = {"amd64": "x64", "x86_64": "x64", "x64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(machine)
    if not system or not arch:
        return None
    return f"tchMaterial-parser-{system[0]}-{arch}{system[1]}"


@dataclass(frozen=True)
class Release:
    tag: str
    filename: str = ""
    size: int = 0
    sha256: str = ""
    notice: str = ""

    @property
    def newer(self) -> bool:
        return _version(self.tag) > _version(__version__)

    @property
    def can_download(self) -> bool:
        return self.newer and bool(self.filename and self.sha256)


def _parse_release(data: object) -> Release:
    if not isinstance(data, dict) or data.get("draft") is not False or data.get("prerelease") is not False:
        raise UpdateError("没有可确认的正式版本，请稍后重试。")
    tag = data.get("tag_name")
    _version(tag)
    if data.get("html_url") != f"{RELEASES_URL}/tag/{tag}":
        raise UpdateError("发布来源与项目不符，已停止检查。")
    name = platform_asset_name()
    if not name:
        return Release(tag, notice="未识别当前系统或架构，请通过原安装渠道更新。")
    assets = data.get("assets")
    if not isinstance(assets, list):
        raise UpdateError("发布文件列表不完整，请稍后重试。")
    matches = [a for a in assets if isinstance(a, dict) and a.get("name") == name]
    if len(matches) != 1 or matches[0].get("state") != "uploaded":
        return Release(tag, notice="暂时没有匹配当前系统的可用文件，请稍后重试。")
    asset = matches[0]
    if asset.get("browser_download_url") != f"{RELEASES_URL}/download/{tag}/{name}":
        raise UpdateError("下载来源与该正式版本不符，已停止检查。")
    size = asset.get("size")
    digest = asset.get("digest")
    if type(size) is not int or not 0 < size < 2**31: # GitHub 单个发布文件必须小于 2 GiB
        raise UpdateError("无法确认发布文件的大小，请稍后重试。")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
        return Release(tag, notice="此文件缺少可用的 SHA-256 摘要，无法在本工具内核验下载。")
    return Release(tag, name, size, digest[7:].lower())


def _is_asset_redirect(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return (
            parts.scheme == "https" and parts.netloc.lower() in _ASSET_HOSTS
            and parts.path.startswith("/") and not parts.fragment
            and not any(char in url for char in "\r\n\t\\")
        )
    except ValueError:
        return False


@contextmanager
def _get(url: str, cancel: Event | None, *, metadata: bool = False):
    # 不复用教育平台会话，不读取 .netrc 或系统代理。每次跳转在发出下一个请求前检查。
    with requests.Session() as session:
        session.trust_env = False
        session.headers.update({"User-Agent": f"tchMaterial-parser/{__version__}", "Accept-Encoding": "identity"})
        if metadata:
            session.headers.update({"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10"})
        try:
            for _ in range(4):
                _check_cancelled(cancel)
                session.cookies.clear()
                with session.get(url, stream=True, timeout=(5, 15), allow_redirects=False) as response:
                    _check_cancelled(cancel)
                    if response.status_code == 200:
                        yield response
                        return
                    if response.is_redirect:
                        url = response.headers["Location"]
                        if metadata or not _is_asset_redirect(url):
                            raise UpdateError("更新请求跳转到了未确认的地址，已停止。")
                        continue
                    if response.status_code in (403, 429):
                        raise UpdateError("GitHub 暂时限制了请求，请稍后再试。")
                    raise UpdateError(f"GitHub 返回 HTTP {response.status_code}，请稍后再试。")
            raise UpdateError("下载地址跳转次数过多，已停止。")
        except requests.RequestException:
            _check_cancelled(cancel)
            raise UpdateError("无法连接到 GitHub，请检查网络后重试。") from None


def check_for_updates(cancel: Event | None = None) -> Release:
    """只请求 GitHub 最新正式发布的元数据，不下载更新包。"""
    _check_cancelled(cancel)
    _version(__version__)
    with _get(_LATEST_API, cancel, metadata=True) as response:
        content = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            _check_cancelled(cancel)
            if len(content) + len(chunk) > _METADATA_LIMIT:
                raise UpdateError("版本信息过大，已停止读取。")
            content.extend(chunk)
    try:
        data = json.loads(content)
    except (ValueError, RecursionError):
        raise UpdateError("无法读取 GitHub 返回的版本信息，请稍后重试。") from None
    return _parse_release(data)


def download_update(
    release: Release, directory: Path, cancel: Event | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> Path:
    """用户确认后重新核对最新发布，完整性校验成功才发布文件。绝不覆盖已有程序。"""
    _check_cancelled(cancel)
    if not release.can_download or release.filename != platform_asset_name():
        raise UpdateError("未找到适用于当前系统的更新版本。")
    if release != check_for_updates(cancel):
        raise UpdateError("发布信息已变更，请重新检查更新。")
    destination = Path(directory) / release.filename
    if os.path.lexists(destination):
        raise FileExistsError("已有同名文件，请选择其他文件夹。")
    url = f"{RELEASES_URL}/download/{release.tag}/{release.filename}"
    received = 0
    with stage_download(str(destination), overwrite=False) as (file, publish):
        with _get(url, cancel) as response:
            for chunk in response.iter_content(chunk_size=262144):
                _check_cancelled(cancel)
                received += len(chunk)
                if received > release.size:
                    raise UpdateError("文件大小与发布记录不符，已放弃保存。")
                file.write(chunk)
                if progress:
                    progress(received, release.size)
        # 校验实际写入的文件，复用暂存句柄，不通过外部路径重新打开。
        file.seek(0)
        digest = hashlib.sha256()
        while chunk := file.read(262144):
            _check_cancelled(cancel)
            digest.update(chunk)
        _check_cancelled(cancel)
        if received != release.size or digest.hexdigest() != release.sha256:
            raise UpdateError("文件不完整或 SHA-256 校验失败，已放弃保存。")
        publish()
    return destination
