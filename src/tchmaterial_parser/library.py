# -*- coding: utf-8 -*-
"""把教材目录和课时树变成 GUI、CLI 共用的可搜索列表。"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
import time

from . import cache
from .catalog import ResourceHelper, filter_resource_items, fresh, select_book_year
from .models import Section
from .network import explain_error


@dataclass(frozen=True)
class Entry:
    key: str
    title: str
    path: tuple[str, ...]
    url: str
    kind: str
    year: int | None = None
    cover: str = ""
    edition_key: tuple[str, ...] = ()
    sections: tuple[Section, ...] = ()

    @property
    def label(self) -> str:
        return " / ".join((*self.path, self.title))

    @property
    def course_section(self) -> Section:
        return Section(self.url, " · ".join((self.title, *self.path[:1])), "course")


def build_resource_url(item_path: str, resource_data: dict) -> str:
    """课时目录已含官网链接，教材详情使用稳定的资源 ID。"""
    if url := resource_data.get("url"):
        return url
    kind = resource_data.get("resource_type_code") or "assets_document"
    identifier = resource_data.get("content_id") or resource_data.get("id") or item_path.split(":")[-1]
    if kind == "teachingmaterials":
        root, *tags = item_path.split(":")
        subpath = "/prepare" if root == "__internal_prepare_lesson" else ""
        return f"https://basic.smartedu.cn/syncClassroom{subpath}?defaultTag={'%2F'.join(tags)}"
    return f"https://basic.smartedu.cn/tchMaterial/detail?contentType={kind}&contentId={identifier}&catalogType=tchMaterial&subCatalog=tchMaterial"


def find_tree_node(items: dict, item_path: str) -> dict | None: # 按树项路径在分类树中定位节点数据
    node = None
    branch = items
    for segment in item_path.split(":"):
        node = branch.get(segment)
        if node is None:
            return None
        branch = node.get("children", {})
    return node


def iter_leaf_resources(items: dict, parent_path: str = "") -> Iterator[tuple[str, dict]]:
    """叶项与没有教材的空分类不同，不能把分类 ID 作为资料下载。"""
    for key, data in items.items():
        item_path = f"{parent_path}:{key}" if parent_path else key
        if "children" in data:
            yield from iter_leaf_resources(data["children"], item_path)
        else:
            yield item_path, data


def collect_resource_urls(items: dict, parent_path: str = "") -> list[str]:
    return [build_resource_url(key, data) for key, data in iter_leaf_resources(items, parent_path)]


def entries(tree: dict, path: tuple[str, ...] = (), *, sections: tuple[Section, ...] = ()) -> Iterator[Entry]:
    for key, item in tree.items():
        title = item["display_name"]
        if "children" in item:
            # 课程保留平台的分支标识。两个同名章节不应合并，界面层级也不应改变落盘路径。
            branch = (
                *sections,
                Section(item.get("id") or key, title, item.get("section_kind", "chapter")),
            ) if sections else ()
            yield from entries(item["children"], path + (title,), sections=branch)
        else:
            covers = item.get("custom_properties", {}).get("thumbnails")
            yield Entry(item.get("id") or key, title, path, build_resource_url(key, item),
                        item.get("resource_type_code", "assets_document"), item.get("year"),
                        covers[0] if covers else "", tuple(item.get("edition_key", ())), sections)


def book_editions(tree: dict) -> dict[str, tuple[Entry, ...]]:
    """从完整目录建立每册的历年索引。切换年度后仍使用各自的标题、链接和目录。"""
    groups: dict[tuple[str, ...], dict[str, Entry]] = {}
    for item in entries(tree):
        if item.edition_key and item.year:
            groups.setdefault(item.edition_key, {})[item.key] = item
    editions = {}
    for group in groups.values():
        if len({item.year for item in group.values()}) > 1:
            ordered = tuple(sorted(group.values(), key=lambda row: row.year or 0, reverse=True))
            for key in group:
                editions[key] = ordered
    return editions


def search(tree: dict, query: str = "", year: str | int | None = None) -> list[Entry]:
    return list(entries(filter_resource_items(select_book_year(tree, year), query)))


@dataclass(frozen=True)
class CatalogSnapshot:
    tree: dict
    stamp: cache.Stamp | None = None
    updated: int = field(default_factory=time.time_ns)
    warning: str = ""

    @property
    def date(self) -> str:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(self.updated / 1e9))

    def fallback(self, reason: str) -> "CatalogSnapshot":
        return replace(self, warning=f"目录更新失败，沿用 {self.date} 的目录。{reason}")


def catalog_snapshot(kind: str, *, refresh: bool = False, missing: Callable[[dict], bool] | None = None,
                     on_stale: Callable[[CatalogSnapshot], None] | None = None,
                     started: int | None = None) -> CatalogSnapshot:
    """手动刷新跳过缓存。自动更新时，GUI 可先展示旧目录，其余调用者等到更新结束。"""
    helper = ResourceHelper(revalidate=refresh)
    if started is None:
        started = cache.generation("catalogs")
    elif started != cache.generation("catalogs"):
        raise OSError("目录已清除，已取消本次加载。")
    cached = None
    if not refresh:
        if tree := helper.read_cache(kind):
            stamp = helper.last_stamp
            cached = CatalogSnapshot(tree, stamp, stamp.modified if stamp else time.time_ns())
            if fresh(cached.updated) and not (missing and missing(tree)):
                return cached
            if on_stale:
                on_stale(cached)
    try:
        tree = helper.refresh(kind, started=started)
    except (OSError, ValueError) as error:
        if cached:
            return cached.fallback(explain_error(error))
        raise
    if stamp := helper.last_stamp:
        return CatalogSnapshot(tree, stamp, stamp.modified)
    return CatalogSnapshot(tree, helper.cache_stamp(kind), warning="目录已更新，未能保存到本机。")


def load_catalog(kind: str = "books", *, refresh: bool = False, missing: Callable[[dict], bool] | None = None,
                 warnings: list[str] | None = None) -> dict:
    snapshot = catalog_snapshot(kind, refresh=refresh, missing=missing)
    if warnings is not None and snapshot.warning and snapshot.warning not in warnings:
        warnings.append(snapshot.warning)
    return snapshot.tree
