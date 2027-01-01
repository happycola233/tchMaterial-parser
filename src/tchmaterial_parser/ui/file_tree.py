# -*- coding: utf-8 -*-
"""文件预览和下载管理共用册、章节、课时和配套音频目录。展开状态只影响显示。"""

from collections.abc import Mapping
from tkinter import ttk

from . import theme
from .resource_tree import ARROW_SPACE, check_state, compact_sections, tree_icons
from .runtime import scaled
from .widgets import short_title
from ..models import ResourceInfo, Section, format_bytes
from ..network import redact_sensitive


def file_label(file: ResourceInfo, filename: str) -> str:
    if file.sections and file.sections[-1].kind == "book":
        return "教材正文"
    if len(file.sections) >= 2 and file.sections[-1].kind == "audio":
        # 组标题已有年度和书名。展示曲目本身，详情和保存文件名仍使用全名。
        title = file.title.removeprefix(file.sections[-2].title + " - ")
        return f"{title}.{file.file_format}"
    return short_title(filename, file.year)


class SectionTree(ttk.Treeview):
    def __init__(self, parent, **kwargs):
        super().__init__(parent, **kwargs)
        self.order: dict[str, list[str]] = {"": []}
        self.members: dict[str, list[str]] = {}
        self.expanded: set[str] = set()
        self.searching = False
        self.icons: dict = {}
        self.bind("<<TreeviewOpen>>", lambda _: self._branch(self.focus(), True))
        self.bind("<<TreeviewClose>>", lambda _: self._branch(self.focus(), False))

    @property
    def grouped(self) -> bool:
        return len(self.order) > 1

    def add_files(self, files: Mapping[str, ResourceInfo | None], file_row=None) -> None:
        # 文件编号沿用解析顺序，分组有独立编号，永远不进入勾选集合或下载队列。
        start = len(self.order[""])
        paths = compact_sections(file.sections for file in files.values() if file)
        nodes: dict[tuple[Section, ...], str] = {}
        albums: set[str] = set()
        for key, file in files.items():
            parent = ""
            sections = paths[file.sections] if file else ()
            for depth, group in enumerate(sections, 1):
                path = sections[:depth]
                if path not in nodes:
                    title = group.title
                    if group.kind == "book" and file is not None:
                        title = short_title(title, file.year)
                        if file.edition and file.edition not in title:
                            title += " · " + file.edition
                    node = self.insert(parent, "end", text="  " + redact_sensitive(title), tags=("section",))
                    nodes[path] = node
                    self.order[parent].append(node)
                    self.order[node] = []
                    if group.kind == "audio":
                        albums.add(node)
                parent = nodes[path]
            text, values = file_row(file) if file_row else ("", ())
            self.insert(parent, "end", iid=key, text=text, values=values)
            self.order[parent].append(key)
        self._expand_overview(self.order[""][start:], albums)

    def _expand_overview(self, level: list[str], albums: set[str]) -> None:
        # 每次展开一整层，首屏尽量能看到所有同级课时。长曲目列表由用户按需展开。
        rows = len(level)
        while level:
            groups = [key for key in level if key in self.order and key not in albums]
            level = [child for key in groups for child in self.order[key]]
            # 只有一册时，哪怕单元多于一屏也先列出各单元，避免整页只剩一个书名。
            one_book = rows == 1 and all(key in self.order for key in level)
            if rows + len(level) > 10 and not one_book:
                break
            self.expanded.update(groups)
            rows += len(level)

    def remove_files(self, keys: set[str]) -> None:
        # 同时清除空目录，保留其他册的展开状态和行标识。
        removed = keys.copy()
        for parent in reversed(list(self.order)):
            children = [key for key in self.order[parent] if key not in removed]
            if parent and not children:
                removed.add(parent)
                del self.order[parent]
                self.members.pop(parent, None)
                self.expanded.discard(parent)
            else:
                self.order[parent] = children
        self.delete(*removed)

    def filter_files(self, found: set[str], *, searching: bool) -> None:
        self.searching = searching
        # 先处理子组。只挂回命中的行，不重复创建文件，也不把筛选外的行纳入组勾选。
        for parent, children in reversed(self.order.items()):
            rows = [key for key in children if key in found or self.members.get(key)]
            self.set_children(parent, *rows)
            if parent:
                self.members[parent] = [leaf for row in rows for leaf in self.members.get(row, (row,))]
                self.item(parent, open=searching or parent in self.expanded)

    def _icon(self, key: str, opened: bool):
        return self.icons["down" if opened else "right", ""]

    def refresh_arrows(self) -> None:
        for key, children in self.members.items():
            if children:
                self.item(key, image=self._icon(key, self.item(key, "open")))

    def _branch(self, key: str, opened: bool) -> None:
        if key not in self.members:
            return
        if not self.searching:
            if opened:
                self.expanded.add(key)
            else:
                self.expanded.discard(key)
        self.item(key, image=self._icon(key, opened))

    def toggle_branch(self, key: str) -> None:
        opened = not self.item(key, "open")
        self.item(key, open=opened)
        self._branch(key, opened)

    def destroy(self):
        super().destroy()
        # 和目录树一样，在创建 Tcl 图像的主线程释放引用。
        self.icons.clear()


class FileTree(SectionTree):
    def __init__(self, parent, files: dict[str, ResourceInfo], **kwargs):
        super().__init__(parent, **kwargs)
        self.files = files
        self.states: dict[str, str] = {}

    def populate(self, file_row, *, narrow: bool) -> None:
        self.add_files(self.files, file_row)
        columns = ["type", "format", "size", "note", "location"]
        if self.grouped:
            self.heading("format", text="格式 / 已选")
        if self.grouped and all(file.sections for file in self.files.values()):
            # 目录已经在左侧显示，留出列宽给书名和课时。完整保存位置仍可在详情查看。
            columns.remove("location")
            if narrow or all(file.sections[0].kind == "book" for file in self.files.values()):
                columns.remove("type")
        if not any(file.note or file.stream or any(v.stream for v in file.variants)
                   or any(v.note for v in file.documents) for file in self.files.values()):
            columns.remove("note")
        self.configure(displaycolumns=columns)

    def show_results(self, keys: list[str], *, searching: bool) -> None:
        self.filter_files(set(keys), searching=searching)
        if keys:
            first = self.get_children()[0]
            while searching and first in self.members:
                first = self.get_children(first)[0]
            self.focus(first)
            self.selection_set(first)
            self.yview_moveto(0)
            if searching:
                self.see(first)

    def apply_theme(self, checked: set[str]) -> None:
        colors = theme.current_colors
        self.tag_configure("unchecked", foreground=colors["muted"])
        self.tag_configure("section", font="AppStrongFont")
        self.icons = tree_icons(self, size=17, reserve_arrow=self.grouped)
        for key in self.files:
            self.paint_file(key, checked)
        self.refresh_groups(checked)

    def paint_file(self, key: str, checked: set[str]) -> None:
        state = "checked" if key in checked else "unchecked"
        self.item(key, image=self.icons["", state], tags=() if key in checked else ("unchecked",))

    def refresh_groups(self, checked: set[str]) -> None:
        for key, members in self.members.items():
            if not members:
                continue
            sizes = [self.files[k].size for k in members if k in checked]
            self.states[key] = check_state(len(sizes), len(members))
            total = sum(sizes)
            size = format_bytes(total) if total else ("未知" if sizes else "—")
            if total and 0 in sizes:
                size = "≥ " + size
            values = ("", f"已选 {len(sizes)}/{len(members)}", size, "", "")
            self.item(key, values=values, image=self._icon(key, self.item(key, "open")))

    def _icon(self, key, opened):
        return self.icons["down" if opened else "right", self.states[key]]

    def on_checkbox(self, key: str, x: int) -> bool:
        # bbox 已含行缩进和水平滚动量。复选框在行内边距和箭头槽的右侧。
        box = self.bbox(key, "#0")
        if not box:
            return False
        left = box[0] + scaled(theme.TREE_ITEM_PADDING) + (scaled(ARROW_SPACE) if self.grouped else 0)
        return left - scaled(2) <= x < left + scaled(19)
