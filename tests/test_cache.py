"""Python 3.10 也需识别目录联接。清理范围不能随自定义路径扩大。"""

import os
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

from src.tchmaterial_parser import cache


def _thumbnail(folder, index):
    path = folder / f"{index:064x}.png"
    path.write_bytes(b"image")
    return path


def test_missing_directory_is_empty_and_never_created():
    for group in ("catalogs", "covers"):
        assert cache.info(group) == cache.clear(group) == cache.Stats()
    assert not cache.cache_dir().exists()


def test_custom_root_only_clears_recognized_regular_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TCHMATERIAL_CACHE_DIR", "混合目录")
    root = cache.cache_dir()
    images = root / "covers"
    images.mkdir(parents=True)
    thumb = _thumbnail(images, 1)
    unknown = [
        root / "downloads.sqlite3", root / "ffmpeg-test", root / "config.ini", root / "catalog-books-v2.json",
        root / "catalog-other-v1.json", root / thumb.name, images / "cover.png", images / (thumb.name + ".tmp"),
        images / ("g" * 64 + ".png"), images / "tmp1234", images / "教材.pdf",
    ]
    for path in unknown:
        path.write_bytes(b"keep")
    for kind in cache.CATALOG_TYPES:
        cache.catalog_path(kind).write_bytes(b"{}")
    subfolder = images / ("f" * 64 + ".png")
    subfolder.mkdir()
    child = _thumbnail(subfolder, 2)
    assert cache.info("catalogs") == cache.Stats(3, 6)
    assert cache.info("covers") == cache.Stats(1, 5, skipped=1)
    assert cache.clear("catalogs") == cache.Stats(3, 6)
    assert thumb.exists() and not cache.info("catalogs").files
    assert cache.clear("covers") == cache.Stats(1, 5, skipped=1)
    assert not thumb.exists() and child.read_bytes() == b"image"
    assert all(path.read_bytes() == b"keep" for path in unknown)


@pytest.mark.parametrize("which", ["root", "covers", "file"])
def test_links_are_never_followed(tmp_path, which):
    target = tmp_path / "untouched"
    target.mkdir()
    original = _thumbnail(target, 1)
    root = cache.cache_dir()
    if which == "root":
        original = target / cache.catalog_path("books").name
        original.write_bytes(b"keep")
        link = root
    else:
        root.mkdir()
        link = root / "covers"
        if which == "file":
            link.mkdir()
            link = link / original.name
            target = original
    try:
        link.symlink_to(target, target_is_directory=which != "file")
    except OSError as error:
        pytest.skip(f"系统不允许创建符号链接 ({error.errno})")
    group = "catalogs" if which == "root" else "covers"
    assert cache.info(group).files == cache.clear(group).files == 0
    assert link.is_symlink() and original.is_file()


def test_reparse_point_or_replaced_file_is_preserved(monkeypatch):
    folder = cache.directory("covers", create=True)
    path = _thumbnail(folder, 1)
    original = Path.lstat

    def junction(p):
        if p == folder:
            return SimpleNamespace(st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT, st_mode=stat.S_IFDIR)
        return original(p)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", junction)
        assert cache.clear("covers").skipped == 1
        assert path.exists()

    scan = cache._scan

    def replace(*args):
        found = scan(*args)
        path.write_bytes(b"new image")
        return found

    monkeypatch.setattr(cache, "_scan", replace)
    assert cache.clear("covers") == cache.Stats(skipped=1)
    assert path.read_bytes() == b"new image"


def test_trim_only_when_over_limit_and_oldest_writes_first(monkeypatch):
    folder = cache.directory("covers", create=True)
    monkeypatch.setattr(cache, "COVER_LIMIT", 50)
    files = [_thumbnail(folder, i) for i in range(10)]
    for i, path in enumerate(reversed(files)):
        os.utime(path, (100 + i, 100 + i))
    other = folder / "user.png"
    other.write_bytes(b"keep" * 30)
    cache.trim_covers()
    assert cache.info("covers").bytes == 50
    _thumbnail(folder, 10)
    cache.trim_covers()
    assert cache.info("covers").bytes == 45
    assert not files[9].exists() and not files[8].exists() and files[7].exists() and other.exists()


def test_xdg_cache_home_must_be_absolute(tmp_path, monkeypatch):
    monkeypatch.delenv("TCHMATERIAL_CACHE_DIR")
    monkeypatch.setattr(cache, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setenv("XDG_CACHE_HOME", "relative")
    assert cache.cache_dir() == Path.home() / ".cache" / "tchMaterial-parser"
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert cache.cache_dir() == tmp_path / "tchMaterial-parser"
