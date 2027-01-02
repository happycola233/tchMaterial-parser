# -*- coding: utf-8 -*-
"""目录、封面共用的存放位置和清理范围。下载核对记录及 FFmpeg 不参与清理。"""

from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
import sys
from threading import Lock
from typing import Literal, NamedTuple


CATALOG_TYPES = ("books", "national", "prepare")
COVER_LIMIT = 256 * 1024 * 1024
Group = Literal["catalogs", "covers"]
_lock = Lock()
_generation = {"catalogs": 0, "covers": 0}


def cache_dir() -> Path:
    """仅读取路径，允许命令行与测试使用独立目录。"""
    if override := os.getenv("TCHMATERIAL_CACHE_DIR"):
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "tchMaterial-parser" / "Cache"
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.getenv("XDG_CACHE_HOME", ""))
        if not base.is_absolute():
            base = Path.home() / ".cache"
    return base / "tchMaterial-parser"


def catalog_path(kind: str) -> Path:
    if kind not in CATALOG_TYPES:
        raise ValueError("未知的目录类型")
    return cache_dir() / f"catalog-{kind}-v1.json"


class _UnsupportedPath(OSError):
    """缓存项为链接、目录联接或其他非预期类型，保留原样。"""


def _linked(info: os.stat_result) -> bool:
    # Python 3.10 没有 Path.is_junction()，Windows 目录联接也不能跟随。
    attributes = getattr(info, "st_file_attributes", 0)
    return stat.S_ISLNK(info.st_mode) or bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def directory(group: Group, *, create: bool = False) -> Path:
    root = cache_dir()
    paths = (root, root / "covers") if group == "covers" else (root,)
    for path in paths:
        if create:
            path.mkdir(parents=True, exist_ok=True)
        info = path.lstat()
        if _linked(info) or not stat.S_ISDIR(info.st_mode):
            raise _UnsupportedPath("缓存位置不是普通文件夹")
    return paths[-1]


class Stamp(NamedTuple):
    modified: int
    size: int
    inode: int

    @classmethod
    def from_stat(cls, info: os.stat_result) -> "Stamp":
        return cls(info.st_mtime_ns, info.st_size, info.st_ino)


def stamp(path: Path) -> Stamp | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if _linked(info) or not stat.S_ISREG(info.st_mode):
        raise _UnsupportedPath("缓存文件不是普通文件")
    return Stamp.from_stat(info)


def generation(group: Group) -> int:
    return _generation[group]


def publish(group: Group, temporary: Path, path: Path, previous: Stamp | None, started: int) -> Stamp | None:
    # 网络和编码不占锁。清理前发出的请求不能回填文件，其他实例已更新的文件也应保留。
    with _lock:
        if started != generation(group) or directory(group) != path.parent or stamp(path) != previous:
            return None
        written = stamp(temporary)
        temporary.replace(path)
        return written


@dataclass
class Stats:
    files: int = 0
    bytes: int = 0
    skipped: int = 0
    failed: int = 0


def _scan(group: Group, stats: Stats) -> list[tuple[Path, Stamp]]:
    found = []
    try:
        folder = directory(group)
        if group == "catalogs":
            paths = [catalog_path(kind) for kind in CATALOG_TYPES]
        elif group == "covers":
            paths = [p for p in folder.iterdir() if re.fullmatch(r"[0-9a-f]{64}\.png", p.name)]
        else:
            raise ValueError("未知的缓存类型")
        for path in paths:
            try:
                if current := stamp(path):
                    found.append((path, current))
            except _UnsupportedPath:
                stats.skipped += 1
            except OSError:
                stats.failed += 1
    except FileNotFoundError:
        pass
    except _UnsupportedPath:
        stats.skipped += 1
    except OSError:
        stats.failed += 1
    return found


def info(group: Group) -> Stats:
    stats = Stats()
    entries = _scan(group, stats)
    stats.files = len(entries)
    stats.bytes = sum(current.size for _, current in entries)
    return stats


def _remove(group: Group, path: Path, expected: Stamp, stats: Stats) -> None:
    try:
        if directory(group) != path.parent or stamp(path) != expected:
            stats.skipped += 1
            return
        path.unlink()
        stats.files += 1
        stats.bytes += expected.size
    except (FileNotFoundError, _UnsupportedPath):
        stats.skipped += 1
    except OSError:
        stats.failed += 1


def clear(group: Group) -> Stats:
    """只删除当前版本能识别的普通文件，返回实际删除的数量和字节数。"""
    stats = Stats()
    with _lock:
        _generation[group] += 1
        for path, current in _scan(group, stats):
            _remove(group, path, current, stats)
    return stats


def trim_covers() -> None:
    """在封面工作线程中低频检查。超限才按写入时间从旧到新回收，预留一成空间。"""
    stats = Stats()
    entries = _scan("covers", stats)
    size = sum(current.size for _, current in entries)
    if size <= COVER_LIMIT:
        return
    for path, current in sorted(entries, key=lambda pair: pair[1].modified):
        with _lock:
            _remove("covers", path, current, stats)
        if size - stats.bytes <= COVER_LIMIT * 9 // 10:
            break
