# -*- coding: utf-8 -*-
"""在写文件前统一决定目录、同名处理和可跳过的任务。"""

import hashlib
import os
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from contextlib import closing
from pathlib import Path
from stat import S_ISREG

from ..models import ResourceInfo

# Windows 禁止在文件名中使用半角 ? * : / 等；改为对应全角字符，尽量保留原标题读法（#86）。
_INVALID_FILENAME_REPLACEMENTS = str.maketrans({
    "<": "＜",
    ">": "＞",
    ":": "：",
    '"': "＂",
    "/": "／",
    "\\": "＼",
    "|": "｜",
    "?": "？",
    "*": "＊",
})
_CONTROL_FILENAME_CHARS = re.compile(r"[\x00-\x1f]")
_WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(10)),
    *(f"LPT{i}" for i in range(10)),
})


def sanitize_filename(filename: str) -> str:
    """将非法文件名字符换成全角对应字符，并避开 Windows 保留设备名。"""
    filename = _CONTROL_FILENAME_CHARS.sub("_", filename.translate(_INVALID_FILENAME_REPLACEMENTS))
    filename = filename.rstrip(" .")
    if not filename:
        return "download"

    stem, extension = os.path.splitext(filename)
    if stem.split(".", 1)[0].rstrip().upper() in _WINDOWS_RESERVED_NAMES:
        return f"_{stem}{extension}"
    return filename


def _shorten(text: str, limit: int = 219) -> str:
    # UTF-8 文件系统通常限制单段 255 字节；扩展名、同名序号和暂存后缀也要留空间。
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit - 10].decode("utf-8", "ignore").rstrip() + "~" + hashlib.sha256(raw).hexdigest()[:8]


def download_filename(resource: ResourceInfo) -> str:
    return _name(resource, None, "")


def filename_key(filename: str) -> str:
    """以跨平台保守方式比较文件名，提前避开 Windows/macOS 上的大小写和规范化冲突。"""
    return unicodedata.normalize("NFC", os.path.normcase(filename)).casefold()


def _location(path: str) -> str:
    location = os.path.normcase(os.path.abspath(path))
    return hashlib.sha256(os.fsencode(location)).hexdigest()


def _identity(resource: ResourceInfo) -> str:
    # 仅记录不可逆的目标路径、资源版本与书签选项指纹，不在缓存中写入直链和凭据。
    identity = repr((resource.identity, resource.has_outline))
    return hashlib.sha256(identity.encode()).hexdigest()


def _index() -> Path:
    from ..catalog import cache_dir

    return cache_dir().absolute() / "downloads.sqlite3"


def remember_download(resource: ResourceInfo, path: str) -> None:
    """记录成功发布的文件。索引丢失时，下次采用保守另存，不动原文件。"""
    if not resource.resource_id or os.path.islink(path):
        return
    try:
        index = _index()
        index.parent.mkdir(parents=True, exist_ok=True)
        stat = os.stat(path)
        with closing(sqlite3.connect(index)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS downloads "
                "(location TEXT PRIMARY KEY, resource TEXT, size INTEGER, modified INTEGER)",
            )
            db.execute("INSERT OR REPLACE INTO downloads VALUES (?, ?, ?, ?)",
                       (_location(path), _identity(resource), stat.st_size, stat.st_mtime_ns))
    except (OSError, sqlite3.Error):
        # 索引是优化项，缓存目录只读时也应交付已下载的文件。
        return


def _name_keys(name: str) -> Iterator[tuple[str, int]]:
    # 标题本身也可能以 “ (2)” 结尾，保留完整标题和去序号的两种查找方式。
    yield filename_key(name), 1
    stem, extension = os.path.splitext(name)
    if match := re.search(r" \(([1-9][0-9]*)\)$", stem):
        yield filename_key(stem[:match.start()] + extension), int(match[1])


def _indexed_files(wanted: dict[str, set[str]]) -> dict[tuple[str, str, str], list[tuple[int, str, int, int]]]:
    """各目标目录只扫描一次。序号有空缺时也能找回后面的同一版本。"""
    matches = defaultdict(list)
    present = [folder for folder in wanted if os.path.isdir(folder)]
    if not present:
        return matches
    try:
        index = _index()
        if not index.is_file():
            return matches
        with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True)) as db:
            for folder in present:
                try:
                    entries = os.scandir(folder)
                except OSError:
                    continue
                with entries:
                    for entry in entries:
                        keys = [(key, n) for key, n in _name_keys(entry.name) if key in wanted[folder]]
                        if not keys:
                            continue
                        row = db.execute(
                            "SELECT resource, size, modified FROM downloads WHERE location=?", (_location(entry.path),),
                        ).fetchone()
                        if row:
                            identity, size, modified = row
                            for key, n in keys:
                                matches[folder, key, identity].append((n, entry.path, size, modified))
    except (OSError, sqlite3.Error):
        # 索引损坏、不可读或文件在扫描时移走，尚未确认的任务一律另存。
        pass
    for paths in matches.values():
        paths.sort(reverse=True)
    return matches


def _unchanged(path: str, size: int, modified: int) -> bool:
    # 选中时才核对实际文件，不能沿用扫描目录时的旧状态或跟随符号链接。
    try:
        current = os.stat(path, follow_symlinks=False)
        return (S_ISREG(current.st_mode) and current.st_size == size and current.st_mtime_ns == modified
                and not os.path.lexists(path + ".tmp"))
    except OSError:
        return False


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _fit_windows(text: str, limit: int) -> str:
    if _units(text) <= limit:
        return text
    if limit < 10:
        raise ValueError("保存路径过长，请选择更短的保存目录")
    head = text.encode("utf-16-le")[:(limit - 9) * 2].decode("utf-16-le", "ignore")
    return head + "~" + hashlib.sha256(text.encode()).hexdigest()[:8]


def _folder(directory: str, relative_dir: tuple[str, ...]) -> str:
    parts = [_shorten(sanitize_filename(part), 105) for part in relative_dir]
    if os.name == "nt":
        # 为文件名、年度、同名序号和 .tmp 暂存后缀留出空间。短目录保留原名。
        budget = 205 - _units(os.path.abspath(directory)) - len(parts)
        for count, i in enumerate(sorted(range(len(parts)), key=lambda i: _units(parts[i]))):
            parts[i] = _fit_windows(parts[i], max(10, budget // (len(parts) - count)))
            budget -= _units(parts[i])
    return os.path.join(directory, *parts)


def _resolve_folder(folder: str) -> str:
    # 新建多层目录前先检查最近的已有上级。断开的链接、循环链接和普通文件都不能作为目录。
    parent = os.path.abspath(folder)
    while not os.path.lexists(parent):
        containing = os.path.dirname(parent)
        if containing == parent:
            break
        parent = containing
    if not os.path.isdir(parent):
        raise ValueError("资源保存位置不是可用的目录，请选择其他位置")
    return os.path.realpath(folder)


def _name(resource: ResourceInfo, folder: str | None, prefix: str) -> str:
    # 课件转换版可能仍带有原来的扩展名。文件名以实际提供的格式为准。
    stem = re.sub(r"\.(?:pdf|pptx?|docx?|xlsx?|mp[34]|m3u8|wav)$", "", resource.title.strip(), flags=re.I)
    labels = ""
    if resource.year:
        labels += f" [{resource.year}年度]"
    if resource.quality:
        labels += f" [{resource.quality}p]"
    stem = _shorten(sanitize_filename(prefix + stem), 219 - len(labels.encode()))
    extension = "." + sanitize_filename(resource.file_format)
    if os.name == "nt" and folder is not None:
        # 常规 Win32 路径包含末尾 NUL 最多 260 个 UTF-16 代码单元。
        rest = os.path.join(os.path.abspath(folder), labels + " (999999)" + extension + ".tmp")
        stem = _fit_windows(stem, 259 - _units(rest))
    return stem + labels + extension


def allocate_download_paths(resources: list[ResourceInfo], directory: str, *, existing: str = "verify") -> list[str]:
    """批量分配互不冲突的路径，历史文件默认仅在资源身份与文件状态吻合时跳过。"""
    return [path for _, path in plan_downloads(resources, directory, existing=existing)]


def plan_downloads(
    resources: list[ResourceInfo], directory: str, *, existing: str,
    queued: Iterable[tuple[ResourceInfo, str]] = (),
) -> list[tuple[ResourceInfo, str]]:
    """排队中的文件可能还没落盘。预留其路径，只有明确选 “保留两份” 时才重复加入。"""
    if existing not in ("verify", "skip", "rename", "replace"):
        raise ValueError("已有文件处理方式无效")
    if not resources:
        return []
    root = _resolve_folder(directory)
    folders = {}
    physical = {}
    wanted = defaultdict(set)
    plans = []
    counts = Counter()
    reserved = set()
    active = set()
    for file, path in queued:
        folder = os.path.dirname(path)
        if folder not in physical:
            physical[folder] = filename_key(os.path.realpath(folder))
        reserved.add((physical[folder], filename_key(os.path.basename(path))))
        active.add((physical[folder], _identity(file)))
    for resource in resources:
        parts = tuple(resource.relative_dir)
        if parts not in folders:
            folder = _folder(directory, parts)
            resolved = _resolve_folder(folder) if parts else root
            try:
                inside = os.path.commonpath((root, resolved)) == root
            except ValueError: # Windows 跨盘符的目录链接。
                inside = False
            if not inside:
                raise ValueError("资源子目录指向保存目录之外，请选择其他位置")
            folders[parts] = folder
            physical[folder] = filename_key(resolved)
        folder = folders[parts]
        if active and existing != "rename" and (physical[folder], _identity(resource)) in active:
            continue
        name = _name(resource, folder, "")
        titled = name
        if resource.edition and resource.edition not in resource.relative_dir:
            titled = _name(resource, folder, f"[{resource.edition}] ")
        counts[physical[folder], filename_key(name)] += 1
        plans.append((resource, folder, name, titled))
        if existing == "verify" and resource.resource_id:
            wanted[folder].update((filename_key(name), filename_key(titled)))

    indexed = _indexed_files(wanted)
    sequences = Counter()
    targets = []
    for resource, folder, name, titled in plans:
        key = physical[folder], filename_key(name)
        if counts[key] > 1:
            name, titled = titled, name
        candidate = None
        if existing == "verify" and resource.resource_id:
            # 单册与整批下载可能使用不同的版本前缀，二者都必须通过同一套校验。
            identity = _identity(resource)
            for variant in (name, titled):
                copies = indexed.get((folder, filename_key(variant), identity))
                while copies:
                    _, path, size, modified = copies.pop()
                    key = physical[folder], filename_key(os.path.basename(path))
                    if key not in reserved and _unchanged(path, size, modified):
                        candidate = path
                        break
                if candidate:
                    break

        # 平台附件缺少资源 ID 时无法核对，保守另存。未提供来源页和 ID 的旧脚本沿用原有行为。
        legacy = not resource.resource_id and not resource.page_url
        allow_existing = existing in ("skip", "replace") or (existing == "verify" and legacy)
        group = physical[folder], filename_key(name), allow_existing
        stem, extension = os.path.splitext(name)
        while candidate is None:
            sequences[group] += 1
            number = sequences[group]
            filename = name if number == 1 else f"{stem} ({number}){extension}"
            path = os.path.join(folder, filename)
            if (physical[folder], filename_key(filename)) in reserved or os.path.lexists(path + ".tmp"):
                continue
            if os.path.lexists(path) and (not allow_existing or os.path.islink(path) or not os.path.isfile(path)):
                continue
            candidate = path
        reserved.add((physical[folder], filename_key(os.path.basename(candidate))))
        targets.append((resource, candidate))
    return targets
