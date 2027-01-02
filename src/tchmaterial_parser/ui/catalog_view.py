# -*- coding: utf-8 -*-
"""教材、学生课程和教师备课的共用浏览器。各页独立保留筛选条件。"""

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
import time
import tkinter as tk
from tkinter import ttk

from . import runtime
from .bookshelf import Bookshelf
from .resource_tree import ResourceTree
from .runtime import scaled
from .selection import Selection
from .widgets import IconButton, SearchEntry
from .. import api, cache, catalog, library, lessons
from ..library import Entry
from ..platform_utils import os_name

SOURCES = {"books": "电子教材", "national": "自主学习", "prepare": "教师备课"}
_SHORTCUT = "⌘F" if os_name == "Darwin" else "Ctrl+F"
_FACETS = ("学段", "学科", "版本", "年级")
_STUDENT_FACETS = ("学段", "年级", "学科", "版本")
_YEARS = ("逐册最新", "全部年度")


@dataclass
class Filters:
    # 初次打开先展示一组完整的教材。首次搜索自动放开示例条件，避免漏掉其他学段。
    values: tuple[str, ...] = ("小学", "语文", "", "")
    query: str = ""
    year: str | int | None = None
    initial: bool = True

    def set_query(self, text: str):
        if text and self.initial:
            self.values = ("",) * 4
            self.initial = False
        self.query = text

    def choose(self, column: int, value: str):
        self.values = (*self.values[:column], value, *([""] * (3 - column)))
        self.initial = False

    def apply(self, rows: list[Entry]) -> tuple[list[Entry], list[list[str]]]:
        """筛选项按目录实际层级联动。没有年级或版本的分类仍可从上级找到。"""
        options = []
        for depth in range(1, 5):
            selected = self.values[depth - 1]
            choices = list(dict.fromkeys(r.path[depth] for r in rows if len(r.path) > depth))
            options.append(choices)
            if selected and selected in choices:
                rows = [r for r in rows if len(r.path) > depth and r.path[depth] == selected]
            elif selected:
                self.choose(depth - 1, "")
        if self.query:
            matches = catalog.compile_query(self.query)
            rows = [r for r in rows if matches(r.label)]
        return rows, options


class CatalogView(ttk.Frame):
    def __init__(self, parent: tk.Widget, selection: Selection, add_links: Callable):
        super().__init__(parent, padding=(scaled(18), scaled(18), scaled(18), 0))
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)
        self.selection = selection
        self.kind = "books"
        self.filters = {kind: Filters() for kind in SOURCES}
        self.filters["national"].values = ("小学", "一年级", "", "")
        self.catalogs: dict[str, library.CatalogSnapshot] = {}
        self.loading: dict[str, object] = {}
        self.retry_after: dict[str, float] = {}
        self.last_check = 0.0
        self.rows: list[Entry] = []
        self.items: list[Entry] = []
        self.course: Entry | None = None
        self.chapter_rows: list[Entry] = []
        self.chapter_request = 0
        self.list_view = False
        self.search_timer: str | None = None
        self._build_header(add_links)
        self._build_filters()
        self._build_tools()
        self.winfo_toplevel().bind("<FocusIn>", self._activated, add="+")
        body = ttk.Frame(self)
        body.grid(row=3, column=0, sticky="nsew")
        # 可用空间只由窗口决定。切换列表和封面时，子控件请求的大小会改变，
        # 若外层分配的尺寸没变，Tk 可能不再安排下一轮布局，导致新视图没有映射。
        body.grid_propagate(False)
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        self.shelf = Bookshelf(body, selection, self._activate)
        self.tree = ResourceTree(body, selection, self.open_course)
        # 章节不覆盖选册的控件，返回时保留滚动位置、焦点行和各分组的展开状态。
        self.chapter_tree = ResourceTree(body, selection)
        # 搜索结果使滚动条出现或消失时，内层视口也必须完全按分到的空间排列。
        self.shelf.grid_propagate(False)
        self.tree.grid_propagate(False)
        self.chapter_tree.grid_propagate(False)
        self.message = ttk.Label(body, style="Caption.TLabel", justify="center", anchor="center",
                                 wraplength=scaled(350))
        self.visible: tk.Widget | None = None

    def _build_header(self, add_links: Callable):
        header = ttk.Frame(self, padding=(scaled(6), 0))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(1, weight=1)
        self.title = ttk.Label(header, style="PageTitle.TLabel")
        self.title.grid(row=0, column=0, sticky="w")
        self.query = tk.StringVar(self)
        self.search = SearchEntry(header, self.query, width=12, changed=self._search_changed)
        self.search.grid(row=0, column=1, sticky="ew", padx=(scaled(24), scaled(6)))
        self.reset = IconButton(header, "reset", "重置", command=self.reset_filters)
        self.reset.grid(row=0, column=2)
        IconButton(header, "link", "添加链接", command=add_links).grid(row=0, column=3, padx=(scaled(12), 0))

    def _build_filters(self):
        self.filter_bar = bar = ttk.Frame(self, padding=(scaled(6), 0))
        bar.grid(row=1, column=0, sticky="ew", pady=(scaled(16), 0))
        self.combos = []
        for i in range(4):
            bar.columnconfigure(i, weight=(3, 3, 4, 3)[i])
            combo = ttk.Combobox(bar, font="AppBodyFont", state="readonly", width=4)
            combo.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else scaled(8), 0))
            combo.bind("<<ComboboxSelected>>", partial(self._choose, i))
            self.combos.append(combo)
        self.year = ttk.Combobox(bar, font="AppBodyFont", state="readonly", width=9)
        self.year.grid(row=0, column=4, sticky="ew", padx=(scaled(8), 0))
        self.year.bind("<<ComboboxSelected>>", self._choose_year)
        self.chapter_bar = ttk.Frame(self, padding=(scaled(6), 0))
        self.chapter_bar.columnconfigure(1, weight=1)
        IconButton(self.chapter_bar, "back", "返回选册", command=self.back).grid(row=0, column=0)
        self.chapter_title = ttk.Label(self.chapter_bar, style="Heading.TLabel", width=1)
        self.chapter_title.grid(row=0, column=1, sticky="ew", padx=scaled(12))

    def _build_tools(self):
        tools = ttk.Frame(self, padding=(scaled(6), 0))
        tools.grid(row=2, column=0, sticky="ew", pady=(scaled(12), scaled(10)))
        tools.columnconfigure(1, weight=1)
        self.count = ttk.Label(tools, style="Heading.TLabel")
        self.count.grid(row=0, column=0)
        self.note = ttk.Label(tools, style="Caption.TLabel", width=1)
        self.note.grid(row=0, column=1, sticky="ew", padx=(scaled(10), scaled(4)))
        self.all_button = IconButton(tools, "select_all", "全选本页", command=lambda: self.selection.toggle(self.rows))
        self.all_button.grid(row=0, column=2)
        self.toggle_view = IconButton(tools, "list", "列表", command=self._toggle_view)
        self.toggle_view.grid(row=0, column=3, padx=(scaled(8), 0))
        self.refresh_button = IconButton(tools, "refresh", "刷新目录", command=self.refresh_catalog)
        self.refresh_button.grid(row=0, column=4, padx=(scaled(8), 0))
        tools.bind("<Configure>", lambda event: self.note.configure(wraplength=max(1, event.width - scaled(20))))

    def _note(self, text: str = "", *, warning: bool = False):
        # 错误原因和旧目录日期需要完整可读，窄窗口不能把它们挤在工具按钮之间。
        self.note.configure(text=text)
        if warning:
            self.note.grid_configure(row=1, column=0, columnspan=5, padx=0, pady=(scaled(5), 0))
        else:
            self.note.grid_configure(row=0, column=1, columnspan=1, padx=(scaled(10), scaled(4)), pady=0)

    def _catalog_note(self):
        if self.kind in self.loading:
            self._note("正在更新目录…")
        elif snapshot := self.catalogs.get(self.kind):
            self._note(snapshot.warning or f"更新于 {snapshot.date}", warning=bool(snapshot.warning))
        else:
            self._note()

    def _activated(self, event):
        if (event.widget is self.winfo_toplevel() and not self.course and self.kind in self.catalogs
                and time.monotonic() - self.last_check >= 5):
            self._load_catalog()

    def _search_changed(self, *_):
        if self.search_timer is not None:
            self.after_cancel(self.search_timer)
        self.search_timer = self.after(140, self._apply_query)

    def _apply_query(self):
        self.search_timer = None
        if not self.course:
            self.filters[self.kind].set_query(self.query.get().strip())
        self._filter()

    def _show_query(self, text: str):
        self.query.set(text)
        if self.search_timer is not None:
            self.after_cancel(self.search_timer)
            self.search_timer = None

    def select(self, kind: str):
        if self.course:
            self.chapter_rows = []
            self.chapter_tree.set_rows([])
        self.kind = kind
        self.course = None
        self.chapter_request += 1
        self.title.configure(text=SOURCES[kind])
        self.search.hint.configure(text=f" 搜索教材、版本或年级（{_SHORTCUT}）")
        self._show_query(self.filters[kind].query)
        self.chapter_bar.grid_remove()
        self.filter_bar.grid()
        self.toggle_view.grid()
        self.refresh_button.configure(text="刷新目录")
        self._catalog_note()
        self.shelf.resume_covers()
        if kind == "books":
            self.year.grid()
        else:
            self.year.grid_remove()
        self._catalog_rows()
        self._load_catalog()

    def clear_cache(self, group: cache.Group):
        if group == "covers":
            self.shelf.clear_covers()
            return
        self.loading.clear()
        self.catalogs.clear()
        self.retry_after.clear()
        self.items = []
        self.shelf.editions = {}
        self.shelf.set_rows([])
        self.tree.set_rows([])
        if not self.course:
            self._note()
            self._catalog_rows()
            self._empty("点击“刷新目录”或重新选择栏目后联网获取。")

    def refresh_catalog(self):
        if self.course:
            self.open_course(self.course, refresh=True)
        else:
            self.shelf.retry_missing_covers()
            self._load_catalog(force=True)

    def _load_catalog(self, *, force: bool = False):
        kind = self.kind
        if kind not in self.catalogs:
            self._empty("正在加载目录…\n也可以先添加官网链接。")
        if kind in self.loading:
            return
        request = self.loading[kind] = object()
        started = cache.generation("catalogs")
        current = self.catalogs.get(kind)
        retry_after = self.retry_after.get(kind, 0)
        self.last_check = time.monotonic()
        self.refresh_button.configure(state="disabled")
        if force or not current:
            self._catalog_note()

        def update(snapshot: library.CatalogSnapshot | None, *, done: bool, error: str = ""):
            if self.loading.get(kind) is not request or not self.winfo_exists():
                return
            previous = self.catalogs.get(kind)
            if snapshot:
                self.catalogs[kind] = snapshot
            if done:
                del self.loading[kind]
                if error and previous:
                    self.catalogs[kind] = previous.fallback(error)
                if error or (snapshot and snapshot.warning and snapshot is not current):
                    self.retry_after[kind] = time.monotonic() + 60
                elif snapshot is not current:
                    self.retry_after.pop(kind, None)
            if self.kind != kind or self.course:
                return
            if snapshot and (not previous or snapshot.tree is not previous.tree):
                self._catalog_rows(preserve=previous is not None)
            if error and kind not in self.catalogs:
                self._empty(error + "\n可以点击刷新，或直接添加官网链接。")
            self._catalog_note()
            if done:
                self.refresh_button.configure(state="normal")

        def worker():
            try:
                # 切换栏目和重新激活窗口时只需核对文件。其他实例更新过才重新解析。
                if (not force and current and current.stamp == catalog.ResourceHelper().cache_stamp(kind)
                        and (catalog.fresh(current.updated) or time.monotonic() < retry_after)):
                    runtime.ui_call(update, current, done=True)
                    return
                result = library.catalog_snapshot(
                    kind, refresh=force, started=started,
                    on_stale=lambda stale: runtime.ui_call(update, stale, done=False),
                )
                runtime.ui_call(update, result, done=True)
            except Exception as error:
                runtime.ui_call(update, None, done=True, error=api.explain_error(error))

        runtime.thread_it(worker)

    def _catalog_rows(self, *, preserve: bool = False):
        snapshot = self.catalogs.get(self.kind)
        tree = snapshot.tree if snapshot else {}
        chosen = self.filters[self.kind].year
        self.shelf.editions = {}
        if self.kind == "books":
            labels = [*_YEARS, *(f"{n} 年度" for n in catalog.book_years(tree))]
            self.year.configure(values=labels)
            label = _YEARS[0] if chosen is None else _YEARS[1] if chosen == "all" else f"{chosen} 年度"
            if label not in labels and tree:
                self.filters[self.kind].year = chosen = None
            self.year.current(labels.index(label) if label in labels else 0)
            if chosen != "all":
                self.shelf.editions = library.book_editions(tree)
            tree = catalog.select_book_year(tree, chosen)
        self.items = list(library.entries(tree))
        self.refresh_button.configure(state="disabled" if self.kind in self.loading else "normal")
        self._filter(preserve=preserve)

    def _choose(self, column: int, _event=None):
        combo = self.combos[column]
        self.filters[self.kind].choose(column, combo.get() if combo.current() > 0 else "")
        self._filter()

    def _choose_year(self, _event=None):
        index = self.year.current()
        self.filters[self.kind].year = (None, "all")[index] if index < 2 else int(self.year.get()[:4])
        self._catalog_rows()

    def reset_filters(self):
        self._show_query("")
        if self.course:
            self._filter()
            return
        self.filters[self.kind] = Filters(values=("",) * 4, initial=False)
        self._catalog_rows()

    def _filter(self, *, preserve: bool = False):
        if self.course:
            matches = catalog.compile_query(self.query.get())
            self.rows = [entry for entry in self.chapter_rows if matches(entry.label)]
        else:
            params = self.filters[self.kind]
            self.rows, choices = params.apply(self.items) if self.items else ([], [[]] * 4)
            names = _STUDENT_FACETS if self.kind == "national" else _FACETS
            for i, combo in enumerate(self.combos):
                combo.configure(values=["全部" + names[i], *choices[i]], state="readonly" if choices[i] else "disabled")
                combo.current(choices[i].index(params.values[i]) + 1 if params.values[i] in choices[i] else 0)
        self._render(preserve=preserve)

    def _toggle_view(self):
        self.list_view = not self.list_view
        if self.list_view:
            self.toggle_view.set_icon("grid", "封面")
        else:
            self.toggle_view.set_icon("list", "列表")
        self._render()

    def _display(self, widget: tk.Widget):
        if self.visible is widget:
            return
        if self.visible is not None:
            self.visible.grid_remove()
        if isinstance(widget, ResourceTree):
            widget.grid(row=0, column=0, sticky="nsew", padx=scaled(6), pady=(0, scaled(10)))
        else:
            widget.grid(row=0, column=0, sticky="nsew")
        self.visible = widget

    def _empty(self, message: str):
        self.message.configure(text=message)
        self._display(self.message)

    def _render(self, *, preserve: bool = False):
        courses = bool(not self.course and self.kind != "books")
        unit = "项" if self.course else "册"
        self.count.configure(text=f"共 {len(self.rows):,} {unit}")
        if courses:
            self.all_button.grid_remove()
        else:
            self.all_button.grid()
        if not self.rows:
            self._empty("没有找到匹配的资源\n试试其他关键词，或重置筛选条件。")
        elif self.course or self.list_view:
            tree = self.chapter_tree if self.course else self.tree
            self._display(tree)
            if self.rows != list(tree.leaves.values()):
                tree.set_rows(self.rows, skip=1, expand=len(self.rows) <= 100, preserve=preserve)
        else:
            self._display(self.shelf)
            if self.rows != self.shelf.rows:
                self.shelf.set_rows(self.rows, preserve=preserve)
        self.refresh_selection()

    def refresh_selection(self):
        all_selected = self.rows and all(item.url in self.selection.items for item in self.rows)
        self.all_button.set_icon("deselect_all" if all_selected else "select_all",
                                 "取消全选" if all_selected else "全选当前",
                                 state="normal" if self.rows else "disabled")
        if isinstance(self.visible, ResourceTree):
            self.visible.refresh()
        elif self.visible is self.shelf:
            self.shelf.refresh()

    def _activate(self, row: Entry):
        if row.kind == "teachingmaterials":
            self.open_course(row)
        else:
            self.selection.toggle([row])

    def open_course(self, row: Entry, *, refresh: bool = False):
        self.course = row
        self.chapter_request += 1
        request, kind = self.chapter_request, self.kind
        self.filter_bar.grid_remove()
        self.chapter_bar.grid(row=1, column=0, sticky="ew", pady=(scaled(16), 0))
        self.chapter_title.configure(text=row.title)
        self.toggle_view.grid_remove()
        self.search.hint.configure(text=f"  搜索章节、课时或附件    {_SHORTCUT}")
        if not refresh:
            self._show_query("")
        if refresh and self.chapter_rows:
            self._note("正在更新章节…")
        else:
            self._note()
            self.rows, self.chapter_rows = [], []
            self._render()
            self._empty("正在加载章节和课时…")
        self.refresh_button.configure(state="disabled", text="刷新章节")

        def finish(rows: list[Entry], error: str = ""):
            if request != self.chapter_request:
                return
            self.refresh_button.configure(state="normal")
            if error and self.chapter_rows:
                self._note(f"章节更新失败，保留上次章节。{error}", warning=True)
                return
            self._note()
            self.chapter_rows = rows
            self._filter(preserve=refresh)
            if not rows:
                self._empty(error or "这册书暂时没有可用的配套资源。")

        def worker():
            try:
                tree = lessons.fetch_lesson_tree(kind, row.key, revalidate=refresh)
                runtime.ui_call(finish, list(library.entries(tree, (row.title,), sections=(row.course_section,))))
            except Exception as error:
                runtime.ui_call(finish, [], api.explain_error(error))

        runtime.thread_it(worker)

    def back(self):
        self.select(self.kind)
        if self.visible is self.tree:
            self.tree.view.focus_set()
        elif self.visible is self.shelf:
            self.shelf.canvas.focus_set()
