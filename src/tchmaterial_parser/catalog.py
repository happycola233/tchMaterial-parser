# -*- coding: utf-8 -*-
"""公开教材与课程目录。缓存只保留构建目录和封面所需的数据，下载时仍从详情接口获取资源。"""

import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Event
from typing import TypeGuard
from urllib.parse import urlencode

from .network import session


PUBLIC_ROOT = "https://s-file-1.ykt.cbern.com.cn/zxx"
CATALOG_TYPES = ("books", "national", "prepare")
_YEAR_DIMENSIONS = ("zxxxd", "zxxxk", "zxxbb", "zxxnj", "zxxcc")
_COURSES = {
    "national": ("学生自主学习", "tags/national_lesson_tag.json", "version/data_version.json"),
    "prepare": ("教师备课授课", "tags/k12.json", "parts.json"),
}
_CACHE_AGE_NS = 24 * 60 * 60 * 1_000_000_000


def cache_dir() -> Path:
    """返回应用缓存根目录。仅读取路径，允许命令行与测试使用独立目录。"""
    if override := os.getenv("TCHMATERIAL_CACHE_DIR"):
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "tchMaterial-parser" / "Cache"
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "tchMaterial-parser"


def valid_id(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value) is not None


def records(items: object) -> Iterator[dict]:
    if isinstance(items, list):
        yield from (item for item in items if isinstance(item, dict))


def public_json(url: str):
    # 分片地址来自外部清单，只读取平台的公开 JSON。错误页不能作为空目录写入缓存。
    if not isinstance(url, str) or not re.fullmatch(r"https://s-file-\d+\.ykt\.cbern\.com\.cn/zxx/[\w/-]+\.json", url):
        raise ValueError("资源目录地址无效")
    response = session.get(url, allow_redirects=False)
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError("资源目录响应异常")
    return response.json()


def catalog_rows(manifest_url: str, cancel: Event | None = None) -> Iterator[dict]:
    if cancel and cancel.is_set():
        return
    manifest = public_json(manifest_url)
    urls = manifest.get("urls") if isinstance(manifest, dict) else manifest
    if isinstance(urls, str):
        urls = [url.strip() for url in urls.split(",") if url.strip()]
    if not isinstance(urls, list) or not all(isinstance(url, str) for url in urls):
        raise ValueError("无法读取资源分片清单")
    for url in dict.fromkeys(urls):
        if cancel and cancel.is_set():
            return
        rows = public_json(url)
        if not isinstance(rows, list) or (rows and not any(records(rows))):
            raise ValueError("无法读取资源分片")
        yield from records(rows)


def _cover(url: object) -> str | None:
    if isinstance(url, str):
        path = url.split("?", 1)[0].split("#", 1)[0]
        if re.fullmatch(r"https://(?:r\d+-ndr|s-file-\d+)\.ykt\.cbern\.com\.cn/.+", path):
            return path
    return None


def _leaf(row: dict, kind: str) -> dict:
    title = row.get("title") or row.get("name")
    if not isinstance(title, str) or not title.strip():
        title = f"未知资源 {row['id']}"
    leaf = {"id": row["id"], "display_name": title, "resource_type_code": kind}
    props = row.get("custom_properties")
    thumbnails = props.get("thumbnails") if isinstance(props, dict) else None
    if isinstance(thumbnails, list) and thumbnails and (cover := _cover(thumbnails[0])):
        leaf["custom_properties"] = {"thumbnails": [cover]}
    return leaf


def _book_leaf(row: dict) -> dict:
    code = row.get("resource_type_code")
    leaf = _leaf(row, code if valid_id(code) else "assets_document")
    leaf["year"] = None
    tags = {t["tag_dimension_id"]: t for t in records(row.get("tag_list")) if valid_id(t.get("tag_dimension_id"))}
    year_label = tags.get("bknd", {}).get("tag_name")
    if isinstance(year_label, str) and (match := re.fullmatch(r"(\d{4})(?:年度?)?", year_label.strip())):
        year = int(match.group(1))
        leaf["year"] = year
        leaf["display_name"] += f"（{year}年度）"
        # 官网在分类树中隐藏册次，不能按父分类或课本标题合并年度。
        dimensions = [tags.get(name, {}).get("tag_id") for name in _YEAR_DIMENSIONS]
        if all(valid_id(value) for value in dimensions):
            leaf["edition_key"] = dimensions
    return leaf


def iter_leaves(items: dict) -> Iterator[dict]:
    for item in items.values():
        if "children" in item:
            yield from iter_leaves(item["children"])
        else:
            yield item


def book_years(items: dict) -> list[int]:
    return sorted({item["year"] for item in iter_leaves(items) if item.get("year")}, reverse=True)


def select_book_year(items: dict, year: int | str | None = None) -> dict:
    """默认逐册保留最新年度与未标注年度的教材。指定年份只选该年，all 保留历年。"""
    if year == "all":
        return items
    latest: dict[tuple, int] = {}
    if year is None:
        for item in iter_leaves(items):
            if item.get("edition_key"):
                key = tuple(item["edition_key"])
                latest[key] = max(latest.get(key, 0), item["year"])
    else:
        year = int(year)

    def select(branch: dict) -> dict:
        result = {}
        for key, item in branch.items():
            if "children" in item:
                if children := select(item["children"]):
                    result[key] = {**item, "children": children}
            elif year is not None:
                if item.get("year") == year:
                    result[key] = item
            elif not item.get("edition_key") or item["year"] == latest[tuple(item["edition_key"])]:
                result[key] = item
        return result

    return select(items)


def prune_empty_categories(branch: dict) -> dict:
    """只在组装完成后保留含真实资源的分类，不将无资源的标签当成教材。"""
    for key, node in list(branch.items()):
        if "children" in node and not prune_empty_categories(node["children"]):
            del branch[key]
    return branch


class ResourceHelper:
    def parse_hierarchy(self, hierarchy: object) -> dict:
        parsed = {}
        for group in records(hierarchy):
            for tag in records(group.get("children")):
                tag_id, title = tag.get("tag_id"), tag.get("tag_name")
                if valid_id(tag_id) and isinstance(title, str) and title:
                    parsed[tag_id] = {"display_name": title, "children": self.parse_hierarchy(tag.get("hierarchies"))}
        return parsed

    def _tags(self, path: str) -> dict:
        tags = public_json(f"{PUBLIC_ROOT}/ndrs/{path}")
        tree = self.parse_hierarchy(tags.get("hierarchies") if isinstance(tags, dict) else [])
        if not tree:
            raise ValueError("未找到资源分类")
        return tree

    def fetch_book_list(self) -> dict:
        tree = self._tags("tags/tch_material_tag.json")
        for row in catalog_rows(f"{PUBLIC_ROOT}/ndrs/resources/tch_material/version/data_version.json"):
            paths = row.get("tag_paths")
            if not valid_id(row.get("id")) or not isinstance(paths, list):
                continue
            for path in paths:
                parts = path.split("/") if isinstance(path, str) else []
                if len(parts) < 2 or parts[1] not in tree:
                    continue
                branch = tree[parts[1]]["children"]
                # 册次、年度等隐藏标签在 tag_paths 中存在，在可见层级中不存在。
                for part in parts[2:]:
                    if part in branch and "children" in branch[part]:
                        branch = branch[part]["children"]
                branch[row["id"]] = _book_leaf(row)
                break
        return prune_empty_categories(tree)

    def _fetch_course_list(self, kind: str) -> dict:
        name, tags, manifest = _COURSES[kind]
        tree = self._tags(tags)
        url = f"{PUBLIC_ROOT}/ndrs/{kind}_lesson/teachingmaterials/{manifest}"
        for row in catalog_rows(url):
            if not valid_id(row.get("id")):
                continue
            # 官网两种选册路径的学科和年级顺序不同，按各自的层级匹配无序 tag_list。
            ids = [t["tag_id"] for t in records(row.get("tag_list")) if valid_id(t.get("tag_id"))]
            branch = tree
            path = []
            while key := next((tag for tag in ids if tag in branch and "children" in branch[tag]), None):
                path.append(key)
                branch = branch[key]["children"]
            if path:
                leaf = _leaf(row, "teachingmaterials")
                route = "/prepare" if kind == "prepare" else ""
                query = urlencode({"defaultTag": "/".join(path), "teachingmaterialId": row["id"]})
                leaf["url"] = f"https://basic.smartedu.cn/syncClassroom{route}?{query}"
                branch[row["id"]] = leaf
        root = f"__internal_{kind}_lesson"
        return prune_empty_categories({root: {"display_name": name, "children": tree}})

    def fetch_national_lesson_list(self) -> dict:
        return self._fetch_course_list("national")

    def fetch_prepare_lesson_list(self) -> dict:
        return self._fetch_course_list("prepare")

    def fetch_resource_list(self) -> dict:
        return select_book_year(self.fetch_book_list())

    @staticmethod
    def _cache_path(kind: str) -> Path:
        if kind not in CATALOG_TYPES:
            raise ValueError("未知的目录类型")
        return cache_dir() / f"catalog-{kind}-v1.json"

    def cache_fresh(self, kind: str) -> bool:
        try:
            # Windows 上同一时刻的文件时间与系统时间转为浮点秒时可能向不同方向舍入。
            modified = self._cache_path(kind).stat().st_mtime_ns
            return 0 <= time.time_ns() - modified < _CACHE_AGE_NS
        except OSError:
            return False

    def read_cache(self, kind: str) -> dict | None:
        """即使已过期也允许先显示上次成功的目录，后台刷新由调用方负责。"""
        path = self._cache_path(kind)
        try:
            items = json.loads(path.read_text(encoding="utf-8"))
            return items if _valid_cache(items, kind) else None
        except (OSError, ValueError, RecursionError):
            return None

    def refresh(self, kind: str) -> dict:
        path = self._cache_path(kind)
        fetch = {
            "books": self.fetch_book_list,
            "national": self.fetch_national_lesson_list,
            "prepare": self.fetch_prepare_lesson_list,
        }[kind]
        items = fetch()
        if not _valid_cache(items, kind):
            raise ValueError("未找到可用资源，请稍后刷新目录")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False)
            temporary = Path(temp.name)
            try:
                with temp:
                    json.dump(items, temp, ensure_ascii=False, separators=(",", ":"))
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        except OSError:
            pass # 缓存目录不可写时仍然展示刚获取的目录。
        return items


def _valid_cache(items: object, kind: str) -> bool:
    if not isinstance(items, dict) or not items:
        return False
    for key, item in items.items():
        if not valid_id(key) or not isinstance(item, dict) or not isinstance(item.get("display_name"), str):
            return False
        if "children" in item:
            if not _valid_cache(item["children"], kind):
                return False
            continue
        if item.get("id") != key or not valid_id(item.get("resource_type_code")):
            return False
        if "custom_properties" in item:
            props = item["custom_properties"]
            covers = props.get("thumbnails") if isinstance(props, dict) else None
            if not isinstance(covers, list) or not covers or not covers[0] or _cover(covers[0]) != covers[0]:
                return False
        if kind == "books":
            if "url" in item or (item.get("year") is not None and not isinstance(item["year"], int)):
                return False
            if "edition_key" in item:
                values = item["edition_key"]
                if not item.get("year") or not isinstance(values, list) or not all(map(valid_id, values)):
                    return False
        else:
            route = "/prepare" if kind == "prepare" else ""
            if not isinstance(item.get("url"), str) or not re.fullmatch(
                rf"https://basic\.smartedu\.cn/syncClassroom{route}\?defaultTag=[a-zA-Z0-9_%-]+&teachingmaterialId={key}",
                item["url"],
            ):
                return False
    return True


def compile_query(query: str) -> Callable[[str], bool]:
    """英文编号与前面的章节名一起匹配，其他关键词仍可分散在完整路径中。"""
    words = []
    numbered = []
    for token in re.finditer(r"(unit|period|module|lesson|chapter|section|part)\s*(\d+)(?=\s|$)|\S+", query.casefold()):
        if token[1]:
            numbered.append(re.compile(rf"(?<![a-z0-9]){token[1]}\s*{token[2]}(?!\d)"))
        else:
            words.append(token[0])

    def matches(path: str) -> bool:
        text = path.casefold()
        return all(word in text for word in words) and all(pattern.search(text) for pattern in numbered)

    return matches


def filter_resource_items(items: dict[str, dict], query: str) -> dict[str, dict]: # 按完整分类路径筛选资源树
    if not query.strip():
        return items
    matches_query = compile_query(query)

    def filter_branch(branch: dict[str, dict], parent_names: tuple[str, ...]) -> dict[str, dict]:
        matches: dict[str, dict] = {}
        for option_id, option_data in branch.items():
            path_names = (*parent_names, option_data["display_name"])
            if "children" in option_data:
                filtered_children = filter_branch(option_data["children"], path_names)
                if filtered_children:
                    matches[option_id] = { **option_data, "children": filtered_children }
            elif matches_query(" ".join(path_names)):
                matches[option_id] = option_data
        return matches

    return filter_branch(items, ())


def count_resource_items(items: dict[str, dict]) -> int: # 统计资源树中的末级资源数量
    return sum(1 for _ in iter_leaves(items))
