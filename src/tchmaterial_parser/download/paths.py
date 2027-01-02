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
from dataclasses import dataclass
from pathlib import Path
from stat import S_ISREG

from ..models import ResourceInfo
from ..staged_download import check_destination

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


_FileIndex = dict[tuple[str, str, str], list[tuple[int, str, int, int]]]


def _indexed_files(wanted: dict[str, set[str]]) -> _FileIndex:
    """各目标目录只扫描一次。序号有空缺时也能找回后面的同一版本。"""
    matches: _FileIndex = defaultdict(list)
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


def _stat_entry(path: str) -> os.stat_result | None:
    try:
        return os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return None


@dataclass(frozen=True)
class DownloadTarget:
    """预览、试运行和实际下载共用同一份决定，覆盖仅适用于规划时的原文件。"""

    resource: ResourceInfo
    path: str
    policy: str
    previous: os.stat_result | None = None

    @classmethod
    def from_path(cls, resource: ResourceInfo, path: str, *, replace: bool) -> "DownloadTarget":
        """兼容已指定完整路径的调用，已有的目录和链接不能作为下载文件。"""
        previous = _stat_entry(path)
        if previous is not None and not S_ISREG(previous.st_mode):
            previous = None
        return cls(resource, path, "replace" if replace else "skip", previous)

    @property
    def action(self) -> str:
        if self.previous is None:
            return "download"
        return "replace" if self.policy == "replace" else "skip"

    def should_skip(self) -> bool:
        """在工作线程中复核目标。只有显式选择跳过时，后来出现的同名文件也可以跳过。"""
        if self.policy == "skip":
            current = _stat_entry(self.path)
            if current is not None and S_ISREG(current.st_mode):
                return True
        if self.previous is not None:
            if self.policy == "verify" and os.path.lexists(self.path + ".tmp"):
                raise FileExistsError("保存位置被占用，无法核对已有文件。请稍后重试。")
            check_destination(self.path, self.previous)
            return self.action == "skip"
        if os.path.lexists(self.path):
            raise FileExistsError("目标位置已有文件，未覆盖。请重新选择保存位置。")
        return False


def _verified_file(path: str, size: int, modified: int) -> os.stat_result | None:
    # 选中时才核对实际文件，不能沿用扫描目录时的旧状态或跟随符号链接。
    try:
        current = os.stat(path, follow_symlinks=False)
        if (S_ISREG(current.st_mode) and current.st_size == size and current.st_mtime_ns == modified
                and not os.path.lexists(path + ".tmp")):
            return current
    except OSError:
        pass
    return None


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
    return [target.path for target in plan_downloads(resources, directory, existing=existing)]


@dataclass(frozen=True)
class _Folder:
    path: str
    key: str  # 路径别名也可能指向同一个目录，预留位置时按实际目录比较。

    def file_key(self, name: str) -> tuple[str, str]:
        return self.key, filename_key(name)


def _target_folder(directory: str, root: str, parts: tuple[str, ...]) -> _Folder:
    folder = _folder(directory, parts)
    resolved = _resolve_folder(folder) if parts else root
    try:
        inside = os.path.commonpath((root, resolved)) == root
    except ValueError:  # Windows 跨盘符的目录链接。
        inside = False
    if not inside:
        raise ValueError("资源子目录指向保存目录之外，请选择其他位置")
    return _Folder(folder, filename_key(resolved))


def _verified_target(
    resource: ResourceInfo, folder: _Folder, names: tuple[str, str],
    indexed: _FileIndex, reserved: set[tuple[str, str]],
) -> DownloadTarget | None:
    # 单册与整批下载可能使用不同的版本前缀，二者都必须通过同一套校验。
    identity = _identity(resource)
    for name in names:
        copies = indexed.get((folder.path, filename_key(name), identity))
        while copies:
            _, path, size, modified = copies.pop()
            if folder.file_key(os.path.basename(path)) in reserved:
                continue
            # 平台可能在同一资源 ID 下替换文件。书签和 HLS 封装会改变成品大小，不能直接比较。
            if resource.size > 0 and not resource.has_outline and not resource.stream and resource.size != size:
                continue
            if previous := _verified_file(path, size, modified):
                return DownloadTarget(resource, path, "verify", previous)
    return None


def _allocate_target(
    resource: ResourceInfo, folder: _Folder, name: str, existing: str,
    reserved: set[tuple[str, str]], sequences: Counter[tuple[str, str, bool]],
) -> DownloadTarget:
    # 平台附件缺少资源 ID 时无法核对，保守另存。未提供来源页和 ID 的旧脚本沿用原有行为。
    legacy = not resource.resource_id and not resource.page_url
    allow_existing = existing in ("skip", "replace") or (existing == "verify" and legacy)
    group = folder.key, filename_key(name), allow_existing
    stem, extension = os.path.splitext(name)
    while True:
        sequences[group] += 1
        number = sequences[group]
        filename = name if number == 1 else f"{stem} ({number}){extension}"
        path = os.path.join(folder.path, filename)
        if folder.file_key(filename) in reserved or os.path.lexists(path + ".tmp"):
            continue
        previous = _stat_entry(path)
        if previous is None or (allow_existing and S_ISREG(previous.st_mode)):
            return DownloadTarget(resource, path, existing, previous)


def plan_downloads(
    resources: list[ResourceInfo], directory: str, *, existing: str,
    queued: Iterable[DownloadTarget] = (),
) -> list[DownloadTarget]:
    """排队中的文件可能还没落盘。预留其路径，只有明确选 “保留两份” 时才重复加入。"""
    if existing not in ("verify", "skip", "rename", "replace"):
        raise ValueError("已有文件处理方式无效")
    if not resources:
        return []
    root = _resolve_folder(directory)
    folders: dict[tuple[str, ...], _Folder] = {}
    wanted: dict[str, set[str]] = defaultdict(set)
    plans = []
    counts: Counter[tuple[str, str]] = Counter()
    reserved = set()
    active = set()
    queued_folders: dict[str, _Folder] = {}
    for target in queued:
        path = os.path.dirname(target.path)
        if path not in queued_folders:
            queued_folders[path] = _Folder(path, filename_key(os.path.realpath(path)))
        folder = queued_folders[path]
        reserved.add(folder.file_key(os.path.basename(target.path)))
        active.add((folder.key, _identity(target.resource)))
    for resource in resources:
        parts = tuple(resource.relative_dir)
        if parts not in folders:
            folders[parts] = _target_folder(directory, root, parts)
        folder = folders[parts]
        if active and existing != "rename" and (folder.key, _identity(resource)) in active:
            continue
        name = _name(resource, folder.path, "")
        titled = name
        if resource.edition and resource.edition not in parts:
            titled = _name(resource, folder.path, f"[{resource.edition}] ")
        counts[folder.file_key(name)] += 1
        plans.append((resource, folder, name, titled))
        if existing == "verify" and resource.resource_id:
            wanted[folder.path].update((filename_key(name), filename_key(titled)))

    indexed = _indexed_files(wanted)
    sequences: Counter[tuple[str, str, bool]] = Counter()
    targets = []
    for resource, folder, name, titled in plans:
        if counts[folder.file_key(name)] > 1:
            name, titled = titled, name
        verified = None
        if existing == "verify" and resource.resource_id:
            verified = _verified_target(resource, folder, (name, titled), indexed, reserved)
        chosen = verified or _allocate_target(resource, folder, name, existing, reserved, sequences)
        reserved.add(folder.file_key(os.path.basename(chosen.path)))
        targets.append(chosen)
    return targets
