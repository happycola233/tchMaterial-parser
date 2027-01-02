# -*- coding: utf-8 -*-
"""封面缓存。只缓存缩小后的公开教材封面，封面不可用时仍允许浏览和选择。"""

import hashlib
from io import BytesIO
from pathlib import Path
import re
import tempfile
from threading import Lock
import time
from typing import NamedTuple
from urllib.parse import urlsplit

from PIL import Image

from . import cache
from .cache import cache_dir
from .images import fit_cover_image
from .network import session

# 原图有超过 1 MB 的印刷图。缓存 2 倍显示尺寸，换主题和重启时都能复用。
THUMBNAIL = (256, 336)
MAX_AGE = 30 * 24 * 60 * 60
_maintenance_lock = Lock()
_checked: Path | None = None
_writes = 0


def _maintain(folder: Path, *, written: bool) -> None:
    # 首次使用时检查已有文件。此后合并多次写入，避免每张封面都扫描整个文件夹。
    global _checked, _writes
    with _maintenance_lock:
        if written:
            _writes += 1
        if folder == _checked and _writes < 32:
            return
        _checked, _writes = folder, 0
    cache.trim_covers()


def _save_thumbnail(image: Image.Image, path: Path, previous: cache.Stamp | None, started: int) -> bool:
    cache.directory("covers", create=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        tmp = Path(temp.name)
    try:
        image.save(tmp, "PNG")
        return cache.publish("covers", tmp, path, previous, started) is not None
    finally:
        tmp.unlink(missing_ok=True)


def _first_page(url: str) -> bool:
    path = urlsplit(url).path
    return "/assets/" in path and path.endswith("/transcode/image/1.jpg")


def _path(url: str) -> Path:
    # 仅为教材首页更新缓存键，避免继续显示旧版缩小后的封底和正封。
    key = f"v2:{url}" if _first_page(url) else url
    return cache_dir() / "covers" / (hashlib.sha256(key.encode()).hexdigest() + ".png")


def _versioned(url: str) -> bool:
    return bool(re.fullmatch(r"v=[0-9]{1,20}", urlsplit(url).query))


class CoverStatus(NamedTuple):
    stamp: cache.Stamp | None
    expires: float | None

    def changed(self, url: str) -> bool:
        try:
            return self.stamp is not None and cache.stamp(_path(url)) != self.stamp
        except OSError:
            return False


def cover_status(url: str, loaded: bool) -> CoverStatus:
    """书架内存沿用磁盘到期时间。离线回退或加载失败后留出重试间隔。"""
    now = time.time()
    current = None
    if loaded:
        try:
            current = cache.stamp(_path(url))
        except OSError:
            pass
        if _versioned(url):
            return CoverStatus(current, None)
        if current and 0 <= now - current.modified / 1e9 < MAX_AGE:
            return CoverStatus(current, current.modified / 1e9 + MAX_AGE)
    return CoverStatus(current, now + 300)


def load_cover(url: str, *, started: int | None = None) -> Image.Image | None:
    if started is None:
        started = cache.generation("covers")
    if started != cache.generation("covers"):
        return None
    path = _path(url)
    previous = stale = None
    try:
        cache.directory("covers")
        previous = cache.stamp(path)
        if previous:
            with Image.open(path) as cached:
                if cached.size == THUMBNAIL:
                    stale = cached.convert("RGBA")
            if stale and (_versioned(url) or 0 <= time.time_ns() - previous.modified < MAX_AGE * 1_000_000_000):
                _maintain(path.parent, written=False)
                return stale
    except (OSError, ValueError, Image.DecompressionBombError):
        pass
    try:
        with session.get(url, timeout=(5, 12), stream=True) as response:
            response.raise_for_status()
            data = BytesIO()
            for block in response.iter_content(64 * 1024):
                if data.tell() + len(block) > 8 * 1024 * 1024:
                    return stale
                data.write(block)
        with Image.open(data) as source:
            if source.width * source.height > 25_000_000:
                return stale
            source.draft("RGB", THUMBNAIL)
            image = fit_cover_image(source, THUMBNAIL, first_page=_first_page(url))
    except (OSError, ValueError, Image.DecompressionBombError):
        return stale
    try:
        if _save_thumbnail(image, path, previous, started):
            _maintain(path.parent, written=True)
    except OSError:
        pass  # 缓存目录不可写不影响当前显示。
    return image
