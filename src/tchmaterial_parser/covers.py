# -*- coding: utf-8 -*-
"""封面缓存。只缓存缩小后的公开教材封面，封面不可用时仍允许浏览和选择。"""

import hashlib
from io import BytesIO
from pathlib import Path
import tempfile

from PIL import Image

from .catalog import cache_dir
from .images import fit_cover_image
from .network import session

# 原图有超过 1 MB 的印刷图。缓存 2 倍显示尺寸，换主题和重启时都能复用。
THUMBNAIL = (256, 336)


def _save_thumbnail(image: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        tmp = Path(temp.name)
    try:
        image.save(tmp, "PNG")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def load_cover(url: str) -> Image.Image | None:
    first_page = "/assets/" in url and url.endswith("/transcode/image/1.jpg")
    # 仅为教材首页更新缓存键，避免继续显示旧版缩小后的封底和正封。
    key = f"v2:{url}" if first_page else url
    path = cache_dir() / "covers" / (hashlib.sha256(key.encode()).hexdigest() + ".png")
    try:
        with Image.open(path) as cached:
            if cached.size == THUMBNAIL:
                return cached.convert("RGBA")
    except (OSError, Image.DecompressionBombError):
        pass
    try:
        with session.get(url, timeout=(5, 12), stream=True) as response:
            response.raise_for_status()
            data = BytesIO()
            for block in response.iter_content(64 * 1024):
                if data.tell() + len(block) > 8 * 1024 * 1024:
                    return None
                data.write(block)
        with Image.open(data) as source:
            if source.width * source.height > 25_000_000:
                return None
            source.draft("RGB", THUMBNAIL)
            image = fit_cover_image(source, THUMBNAIL, first_page=first_page)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    try:
        _save_thumbnail(image, path)
    except OSError:
        pass  # 缓存目录不可写不影响当前显示。
    return image
