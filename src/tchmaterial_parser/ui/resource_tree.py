# -*- coding: utf-8 -*-
"""教材列表和章节树。复选框只作用于当前筛选结果中的后代。"""

from collections import Counter
from collections.abc import Callable, Iterable
import tkinter as tk
from tkinter import ttk, font
from typing import TYPE_CHECKING

from PIL import Image, ImageDraw, ImageTk

from . import theme
from .runtime import scaled
from .widgets import add_scrollbars, short_title
from ..images import navigation_icon
from ..library import Entry
from ..models import Section

if TYPE_CHECKING:
    from .selection import Selection

ARROW_SPACE = 23


def compact_sections(paths: Iterable[tuple[Section, ...]]) -> dict[tuple[Section, ...], tuple[Section, ...]]:
    """保留册和单元。课名下只有一个课程包时，合成一行，避免连续展开同名目录。"""
    paths = list(paths)
    counts = Counter(path[:i] for path in paths for i in range(1, len(path) + 1))
    result = {}
    for path in dict.fromkeys(paths):
        groups = []
        for i, section in enumerate(path):
            # 同一父级的全部资源都来自这个子组时，两者的勾选范围完全相同。
            if (i >= 3 and path[i - 1].kind == "chapter" and section.kind in ("chapter", "lesson")
                    and counts[path[:i]] == counts[path[:i + 1]]):
                parent = groups[-1]
                label, _, title = section.title.partition(" · ")
                suffix = label if title and parent.title.endswith(title) else section.title
                if suffix != parent.title:
                    groups[-1] = parent._replace(title=f"{parent.title} · {suffix}")
            else:
                groups.append(section)
        result[path] = tuple(groups)
    return result


def check_state(selected: int, total: int) -> str:
    if not selected:
        return "unchecked"
    return "checked" if selected == total else "partial"


def category_check_state(leaf_ids: list[str], checked_items: set[str]) -> str: # 依据子树内末级资源的勾选情况得出分类的三态
    return check_state(sum(leaf_id in checked_items for leaf_id in leaf_ids), len(leaf_ids))


def draw_checkbox_image(size: int, state: str, colors: dict[str, str]) -> Image.Image: # 绘制跟随主题配色的三态复选框图标
    # 放大绘制后缩回目标尺寸，让圆角、对勾与半选横线的边缘抗锯齿。
    scale = 4
    target_size = size
    border_width = max(2, size // 10) * scale
    corner_radius = max(2, size // 5) * scale
    check_width = max(2, size // 7) * scale
    size *= scale
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    # 深色主题的实心蓝适合衬白色勾，但用作细线时对比不足。半选框使用文字强调色。
    outline = colors["accent"] if state == "partial" else colors["muted"]
    draw.rounded_rectangle(
        (border_width // 2, border_width // 2, size - 1 - border_width // 2, size - 1 - border_width // 2),
        radius=corner_radius,
        fill=colors["selbg"] if state == "checked" else colors["surface"],
        outline=colors["selbg"] if state == "checked" else outline,
        width=border_width,
    )
    if state == "checked": # 对勾
        draw.line(
            (size * 0.24, size * 0.53, size * 0.44, size * 0.74, size * 0.78, size * 0.3),
            fill=colors["selfg"],
            width=check_width,
            joint="curve",
        )
    elif state == "partial": # 半选横线
        inset = size * 0.32
        draw.line((inset, size / 2, size - inset, size / 2), fill=outline, width=border_width)
    return image.resize((target_size, target_size), Image.Resampling.LANCZOS)


def tree_icons(master: tk.Misc, *, size: int = 18, reserve_arrow: bool = True) -> dict:
    """数千行只共享一组状态图。同一张箭头旋转 90°，收起和展开时图标中心不变。"""
    colors = theme.current_colors
    edge = scaled(size)
    controls = {name: draw_checkbox_image(edge, name, colors) for name in ("unchecked", "checked", "partial")}
    images = {}
    for direction in ("right", "down", ""):
        for state in (*controls, ""):
            left = scaled(ARROW_SPACE) if state and (direction or reserve_arrow) else 0
            image = Image.new("RGBA", (left + edge, edge))
            if direction:
                image.alpha_composite(navigation_icon(direction, edge, colors["muted"]))
            elif not state:
                image.alpha_composite(navigation_icon("books", edge, colors["accent"]))
            if state:
                image.alpha_composite(controls[state], (left, 0))
            images[direction, state] = ImageTk.PhotoImage(image, master=master)
    return images


class ResourceTree(ttk.Frame):
    def __init__(self, parent: tk.Widget, selection: "Selection", open_course: Callable[[Entry], None] | None = None):
        super().__init__(parent)
        self.selection = selection
        self.open_course = open_course
        self.leaves: dict[str, Entry] = {}
        self.groups: dict[str, list[Entry]] = {}
        self._paths: dict[tuple[str, ...], str] = {}
        self.states: dict[str, str] = {}
        self._badge_widths: dict[str, int] = {}
        self.courses = False
        view = self.view = ttk.Treeview(self, style="Custom.Treeview", show="tree", selectmode="browse", height=3)
        view.grid(row=0, column=0, sticky="nsew")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        add_scrollbars(view)
        view.bind("<<TraverseIn>>", self._traverse_in)
        view.bind("<space>", self._activate)
        view.bind("<Return>", self._enter)
        view.bind("<Button-1>", self._click)
        view.bind("<Double-Button-1>", self._double_click)
        # 左右方向键使用 Treeview 原有的父子导航。Open 事件先于状态变化，Close 则在之后。
        view.bind("<<TreeviewOpen>>", lambda _: self._branch_changed(True))
        view.bind("<<TreeviewClose>>", lambda _: self._branch_changed(False))
        self._theme_changed()
        theme.on_theme_applied(self._theme_changed, self)

    def destroy(self):
        super().destroy()
        # PhotoImage 的析构会调用 Tcl。应在关闭窗口的主线程释放，而不是等待工作线程触发 GC。
        self.images.clear()

    def _theme_changed(self):
        self.view.tag_configure("picked", foreground=theme.current_colors["accent"])
        self.check_left = scaled(ARROW_SPACE)
        self.images = tree_icons(self)
        self.states.clear()
        self.refresh()

    def set_rows(self, rows: list[Entry], *, skip: int = 0, expand: bool = False, preserve: bool = False):
        opened_paths = {}
        x = y = 0.0
        focused = focus_path = None
        if preserve:
            x, y = self.view.xview()[0], self.view.yview()[0]
            focus = self.view.focus()
            focused = self.leaves.get(focus)
            for path, key in self._paths.items():
                opened_paths[path] = self.view.item(key, "open")
                if key == focus:
                    focus_path = path
        self.view.delete(*self.view.get_children())
        self.leaves.clear()
        self.groups.clear()
        self.states.clear()
        self._badge_widths.clear()
        self.courses = bool(self.open_course and rows and rows[0].kind == "teachingmaterials")
        self._paths.clear()
        paths = self._paths
        focus_key = ""
        body = font.nametofont("AppBodyFont", root=self)
        # 按父级缓存直接子项的最大宽度。折叠时保留后代的展开状态，重新展开无需再测量标题。
        self._widths = {"": scaled(240)}
        self._expanded: dict[str, set[str]] = {"": set()}
        for item in rows:
            parent = ""
            parts = tuple(s.title for s in item.sections[skip:]) if item.sections else item.path[skip:]
            ids = tuple(s.key for s in item.sections)
            for depth, name in enumerate(parts, 1):
                # 已选资源里同名的两册、不同单元里的同名课时也要能独立勾选。
                path = ids[:skip + depth] if ids else parts[:depth]
                if path not in paths:
                    opened = opened_paths.get(path, expand or depth == 1)
                    branch = self.view.insert(parent, "end", text="  " + name, open=opened)
                    paths[path] = branch
                    self.groups[branch] = []
                    self._widths[parent] = max(self._widths[parent], body.measure(name) + scaled(22 * depth + 56))
                    self._widths[branch] = 0
                    self._expanded[branch] = set()
                    if opened:
                        self._expanded[parent].add(branch)
                parent = paths[path]
                self.groups[parent].append(item)
            title = short_title(item.title, item.year) if item.year else item.title
            if item.kind == "manual":
                title = item.url
            leaf = self.view.insert(parent, "end", text="  " + title)
            self.leaves[leaf] = item
            if focused and focused.url == item.url:
                focus_key = leaf
            width = body.measure(title) + scaled(22 * len(parts) + 76)
            if self.courses:
                # 选册标题会随 “已选 N 项” 改变宽度，单独记录，避免截断长书名。
                self._expanded[parent].add(leaf)
                self._widths[leaf] = width
            else:
                self._widths[parent] = max(self._widths[parent], width)
        self._fit_width()
        self.view.yview_moveto(y)
        self.view.xview_moveto(x)
        if self.view.get_children():
            self.view.focus(focus_key or paths.get(focus_path) or self.view.get_children()[0])
        self.refresh()

    def refresh(self):
        selected = set(self.selection.items)
        resized = False
        for key, rows in self.groups.items():
            state = "" if self.courses else category_check_state([row.url for row in rows], selected)
            if self.states.get(key) != state:
                self.states[key] = state
                self._set_branch(key, self.view.item(key, "open"))
        for key, entry in self.leaves.items():
            if self.courses:
                count = self.selection.course_counts[entry.url]
                prefix = f"已选 {count} 项  ·  " if count else ""
                if self.states.get(key) != prefix:
                    self.states[key] = prefix
                    if prefix:
                        self._badge_widths[key] = font.nametofont("AppBodyFont", root=self).measure(prefix)
                        resized = True
                    elif self._badge_widths.pop(key, None) is not None:
                        resized = True
                    self.view.item(key, image=self.images["", ""], text="  " + prefix + entry.title,
                                   tags=("picked",) if count else ())
                continue
            state = "checked" if entry.url in selected else "unchecked"
            if self.states.get(key) != state:
                self.states[key] = state
                self.view.item(key, image=self.images["", state])
        if resized:
            self._fit_width()

    def _set_branch(self, key: str, opened: bool):
        if key in self.groups:
            self.view.item(key, image=self.images["down" if opened else "right", self.states[key]])

    def _branch_changed(self, opened: bool):
        key = self.view.focus()
        if key not in self.groups:
            return
        self._set_branch(key, opened)
        siblings = self._expanded[self.view.parent(key)]
        if opened:
            siblings.add(key)
        else:
            siblings.discard(key)
        self._fit_width()

    def _fit_width(self):
        # 让树列至少铺满可视区域，只有未被折叠祖先隐藏的内容过长时才启用横向滚动。
        width = 0
        pending = [""]
        while pending:
            key = pending.pop()
            width = max(width, self._widths[key] + self._badge_widths.get(key, 0))
            pending.extend(self._expanded.get(key, ()))
        if width != self.view.column("#0", "minwidth"):
            self.view.column("#0", minwidth=width, width=width, stretch=True)

    def _traverse_in(self, _event: tk.Event):
        # Tab 进入时标明空格键的作用行。鼠标点击不触发此事件，仍只显示勾选状态。
        if key := self.view.focus():
            self.view.selection_set(key)
            self.view.see(key)

    def _enter(self, _event=None):
        key = self.view.focus()
        if key in self.groups:
            opened = not self.view.item(key, "open")
            self.view.item(key, open=opened)
            self._branch_changed(opened)
            return "break"
        return self._activate()

    def _activate(self, _event=None) -> str:
        key = self.view.focus()
        if key in self.leaves:
            if self.courses:
                self.open_course(self.leaves[key])
            else:
                self.selection.toggle([self.leaves[key]])
        elif key in self.groups:
            if self.courses:
                return self._enter()
            else:
                self.selection.toggle(self.groups[key])
        return "break"

    def _double_click(self, _event: tk.Event):
        # 第一次按下已完成操作，第二次不要反向切换，也不要触发 Tk 默认的双击展开。
        return "break"

    def _click(self, event: tk.Event):
        key = self.view.identify_row(event.y)
        if not key:
            return "break"
        self.view.focus_set()
        self.view.focus(key)
        # 鼠标操作的选中状态只看复选框。仍保留焦点，便于接着用方向键导航。
        self.view.selection_remove(self.view.selection())
        if key in self.groups and not self.courses:
            # bbox 已包含行缩进和水平滚动偏移。复选框上下整行都可点击，标题区只展开。
            box = self.view.bbox(key, "#0")
            if box and -scaled(2) <= event.x - box[0] - self.check_left < scaled(21):
                return self._activate()
        return self._enter()
