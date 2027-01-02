# -*- coding: utf-8 -*-
"""教材网格。只为当前视口绘图，快速滚动不会排队下载整册目录的封面。"""

from collections import OrderedDict
from collections.abc import Callable
import math
import re
import time
import tkinter as tk
from tkinter import font, ttk

from PIL import Image, ImageTk

from . import runtime, theme
from .resource_tree import draw_checkbox_image
from .runtime import scaled
from .selection import Selection
from .widgets import PREVIEW_SHORTCUT, auto_hide_scrollbar, blend, short_title, wheel_pixels
from .. import cache
from ..covers import CoverStatus, cover_status, load_cover
from ..images import navigation_icon
from ..library import Entry


def card_labels(row: Entry) -> tuple[str, str]:
    """卡片省略教材通用前缀，悬停和列表视图保留完整的官方名称。"""
    title = re.sub(r"（\d{4}\s*年度）$", "", short_title(row.title))
    parts = row.path[1:]
    meta = []
    if row.kind == "teachingmaterials":
        title = re.sub(r"^(?:新|旧)教材[-－]", "", title)
        if parts:
            title = title.removeprefix(parts[0])
        for label in parts:
            if label.endswith("版") and label in title:
                meta.append(label)
                title = title.replace(label, "", 1)
            if label in {"新教材", "旧教材"}:
                meta.append(label)
    elif len(parts) > 2:
        # 同一出版社有多位主编，卡片保留姓名，悬停仍能看到完整的版本。
        meta.append(re.sub(r"[（(]主编[：:]", "（", parts[2]))
    if not row.year and parts and row.kind != "teachingmaterials":
        meta.insert(0, parts[0])
    return title.strip() or row.title, " · ".join(meta or parts[:2])


def _fit(value: str, face: font.Font, width: int, *, keep_volume: bool = False) -> str:
    if face.measure(value) <= width:
        return value
    # “英语（三年级起点）五年级下册” 等标题的实际年级在末尾，要保留到册次。
    tail = ""
    if keep_volume and (volume := re.search(r"([一二三四五六七八九十]+年级)[ _]*[（(]?([上下]册|全一册)[）)]?$", value)):
        tail = "".join(volume.groups())
        value = value[:volume.start()].rstrip(" _·")
        width -= face.measure(tail)
        if face.measure(value) <= width:
            return value + tail
    left, right = 0, len(value)
    while left + 1 < right:
        middle = (left + right) // 2
        if face.measure(value[:middle] + "…") <= width:
            left = middle
        else:
            right = middle
    return value[:left].rstrip(" （(") + "…" + tail


def _rect(canvas: tk.Canvas, x: int, y: int, w: int, h: int, r: int, **style) -> int:
    # Tk 的样条在相同端点间画直线，仅在四角弯曲。
    return canvas.create_polygon(
        x + r, y, x + w - r, y, x + w, y, x + w, y + r, x + w, y + h - r, x + w, y + h,
        x + w - r, y + h, x + r, y + h, x, y + h, x, y + h - r, x, y + r, x, y, smooth=True, **style,
    )


class Bookshelf(ttk.Frame):
    def __init__(self, parent: tk.Widget, selection: Selection, activate: Callable[[Entry], None]):
        super().__init__(parent)
        self.selection, self.activate = selection, activate
        self.rows: list[Entry] = []
        self.editions: dict[str, tuple[Entry, ...]] = {}
        self.year_menu: ttk.Treeview | None = None
        self.covers: OrderedDict[str, ImageTk.PhotoImage | None] = OrderedDict()
        self._status: dict[str, CoverStatus] = {}
        self._visible_covers: set[str] = set()
        self._paused = False
        self.pending: set[str] = set()
        self.columns = 1
        self.compact = False
        self.stride = scaled(226)
        self.tile = scaled(170)
        self.cursor = 0
        self.hover = -1
        self.paint_job: str | None = None
        self.tip_job: str | None = None
        self.tip: tk.Toplevel | None = None
        self.face = font.nametofont("AppStrongFont", root=parent)
        self.small = font.nametofont("AppCaptionFont", root=parent)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        canvas = self.canvas = tk.Canvas(self, highlightthickness=0, bd=0, width=1, height=1, takefocus=True,
                                        yscrollincrement=1)
        canvas.grid(row=0, column=0, sticky="nsew")
        self.scroll = ttk.Scrollbar(self, orient="vertical", command=canvas.yview)
        self.scroll.grid(row=0, column=1, sticky="ns")
        canvas.configure(yscrollcommand=self._scrolled)
        canvas.bind("<Configure>", self._resize)
        canvas.bind("<Map>", self._resize)
        canvas.bind("<Unmap>", lambda _: self._hover(-1))
        canvas.bind("<Unmap>", self._close_years, add="+")
        canvas.bind("<ButtonRelease-1>", self._click)
        # 与列表一致，快速双击只切换一次；避免第二次松开时把刚勾选的教材取消。
        canvas.bind("<Double-ButtonRelease-1>", lambda _: "break")
        canvas.bind("<Alt-Down>", self._pick_year)
        canvas.bind("<Motion>", self._move)
        canvas.bind("<Leave>", lambda _: self._hover(-1))
        canvas.bind("<MouseWheel>", self._wheel)
        canvas.bind("<Button-4>", self._wheel)
        canvas.bind("<Button-5>", self._wheel)
        for event in ("<FocusIn>", "<FocusOut>"):
            canvas.bind(event, lambda _: self.refresh())
        for key in ("Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next", "Return", "space"):
            canvas.bind(f"<{key}>", self._key)
        theme.on_theme_applied(self._theme_changed, self)
        self._theme_changed()

    def _theme_changed(self):
        colors = theme.current_colors
        self.canvas.configure(bg=colors["page"])
        self.checks = []
        for state in ("unchecked", "checked"):
            box = draw_checkbox_image(scaled(17), state, colors)
            self.checks.append(ImageTk.PhotoImage(box))
        self.book_icon = ImageTk.PhotoImage(navigation_icon("books", scaled(30), colors["accent"]))
        self.refresh()

    def set_rows(self, rows: list[Entry], *, preserve: bool = False):
        if not preserve:
            self._paused = False
        top = self.canvas.yview()[0] if preserve else 0
        focused = self.rows[self.cursor].url if preserve and self.rows else None
        self.rows = rows
        self.cursor = next((i for i, row in enumerate(rows) if row.url == focused), 0) if focused else 0
        self._hover(-1)
        self._resize()
        self.canvas.yview_moveto(top)

    def _resize(self, _event=None):
        self._close_years()
        width = self.canvas.winfo_width()
        height = self.canvas.winfo_height()
        # 高缩放或低矮窗口只够放半张封面时，改为横排的小卡片，优先显示书名和年度。
        self.compact = height < scaled(226)
        # 用书架总宽度定列数，再按画布实际宽度分配卡片。否则滚动条会挤掉
        # 临界宽度的最后一列，导致从长列表缩回两排后仍多出一行。
        self.columns = max(1, self.winfo_width() // scaled(255 if self.compact else 154))
        self.tile = width // self.columns
        # 常用的 12 册在标准窗口内能排成两整行。宽屏无需留下截断的半行。
        self.stride = scaled(76) if self.compact else min(scaled(266), max(scaled(226), height // 2))
        # 滚动范围小于视口时，Tk 允许向上滚出负坐标，顶部会出现空白和多余的滚动条。
        self.height = max(height, math.ceil(len(self.rows) / self.columns) * self.stride)
        self.canvas.configure(scrollregion=(0, 0, width, self.height))
        self.refresh()

    def _wheel(self, event: tk.Event):
        self._paused = False
        self.canvas.yview_scroll(wheel_pixels(event), "units")
        return "break"

    def _scrolled(self, first: float | str, last: float | str):
        auto_hide_scrollbar(self.scroll, first, last)
        self._hover(-1)
        self.refresh()

    def _key(self, event: tk.Event):
        self._paused = False
        if not self.rows:
            return "break"
        if event.keysym in ("Return", "space"):
            self.activate(self.rows[self.cursor])
            return "break"
        page = max(1, self.canvas.winfo_height() // self.stride) * self.columns
        change = {"Left": -1, "Right": 1, "Up": -self.columns, "Down": self.columns,
                  "Home": -len(self.rows), "End": len(self.rows), "Prior": -page, "Next": page}
        self.cursor = min(len(self.rows) - 1, max(0, self.cursor + change[event.keysym]))
        y = (self.cursor // self.columns) * self.stride
        top = self.canvas.canvasy(0)
        if y < top:
            self.canvas.yview_moveto(y / self.height)
        elif y + self.stride > top + self.canvas.winfo_height():
            self.canvas.yview_moveto((y + self.stride - self.canvas.winfo_height() + scaled(5)) / self.height)
        self.refresh()
        return "break"

    def _index(self, event: tk.Event) -> int:
        y = int(self.canvas.canvasy(event.y))
        row, dy = divmod(y, self.stride)
        col, dx = divmod(event.x, max(1, self.tile))
        index = row * self.columns + col
        if col >= self.columns or dy > self.stride - scaled(12) or not scaled(5) <= dx < self.tile - scaled(5):
            return -1
        return index if 0 <= index < len(self.rows) else -1

    def _click(self, event: tk.Event):
        index = self._index(event)
        if index >= 0:
            self.canvas.focus_set()
            self.cursor = index
            self._hover(-1)
            # 异步封面可能在按下和松开之间重绘，旧图元的 current 标签会消失。
            # 用松开时的画布坐标判断是否点在版本按钮上，避免误选整册。
            x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
            if any("years" in self.canvas.gettags(item) for item in self.canvas.find_overlapping(x, y, x, y)):
                self._pick_year()
                return
            self.activate(self.rows[index])

    def _pick_year(self, _event=None):
        """勾选其他年度不打断当前筛选，不改变卡片本身代表的年度。"""
        versions = self.editions.get(self.rows[self.cursor].key) if self.rows else None
        if not versions:
            return "break"
        if self.year_menu is not None:
            return self._close_years()
        self._hover(-1)
        # 原生菜单每次选择都会关闭。使用窗口内的列表，允许连续勾选，也不另建浮动窗口。
        root = self.winfo_toplevel()
        menu = self.year_menu = ttk.Treeview(
            root, show="tree", style="Years.Treeview", selectmode="browse", height=len(versions),
        )
        by_url = {row.url: row for row in versions}
        face = font.nametofont("AppBodyFont", root=self)
        width = 0
        for row in versions:
            label = f"{row.year} 年" + ("（最新）" if row.year == versions[0].year else "")
            width = max(width, face.measure(label))
            menu.insert("", "end", iid=row.url, text="  " + label, image=self.checks[row.url in self.selection.items])
        menu.column("#0", width=width + scaled(52))
        self._place_years(menu)

        def point(event):
            # Tk 将列表外的点击转发给抓取输入的控件时，局部坐标可能是 (0, 0)。
            x = event.x_root - menu.winfo_rootx()
            y = event.y_root - menu.winfo_rooty()
            released = event.type == tk.EventType.ButtonRelease
            if not 0 <= x < menu.winfo_width() or not 0 <= y < menu.winfo_height():
                if released:
                    return self._close_years()
            elif url := menu.identify_row(y):
                if menu.focus() != url:
                    menu.focus(url)
                    menu.selection_set(url)
                if released:
                    self.activate(by_url[url])
            return "break"

        def toggle(_event):
            self.activate(by_url[menu.focus()])
            return "break"

        def preview(_event):
            # 预览要等输入独占结束。先收起菜单，再把快捷键交还封面。
            self._close_years()
            self.canvas.event_generate(PREVIEW_SHORTCUT)
            return "break"

        menu.focus(self.rows[self.cursor].url)
        menu.selection_set(menu.focus())
        menu.bind("<Motion>", point)
        # 等松开鼠标再收起，避免点列表外时顺手勾上下面的封面。
        menu.bind("<Button-1>", lambda _: "break")
        menu.bind("<ButtonRelease-1>", point)
        for key in ("space", "Return"):
            menu.bind(f"<{key}>", toggle)
        menu.bind(PREVIEW_SHORTCUT, preview)
        for event in ("<Escape>", "<Alt-Up>", "<FocusOut>"):
            menu.bind(event, self._close_years)
        menu.grab_set()
        menu.focus_set()
        return "break"

    def _place_years(self, menu: ttk.Treeview) -> None:
        """优先在年度标记下方展开，紧凑视图或末行空间不足时向上展开。"""
        root = self.winfo_toplevel()
        line, col = divmod(self.cursor, self.columns)
        x = self.canvas.winfo_rootx() - root.winfo_rootx() + col * self.tile + scaled(12)
        y = self.canvas.winfo_rooty() - root.winfo_rooty() + line * self.stride - int(self.canvas.canvasy(0))
        y += scaled(48 if self.compact else 30)
        x = min(x, root.winfo_width() - menu.winfo_reqwidth())
        height = min(menu.winfo_reqheight(), root.winfo_height())
        if y + height > root.winfo_height():
            y -= height + scaled(28)
        menu.place(x=max(0, x), y=max(0, y), height=height)

    def _close_years(self, _event=None):
        if self.year_menu is not None:
            menu, self.year_menu = self.year_menu, None
            if runtime.has_focus(menu):
                self.canvas.focus_set()
            menu.destroy()
        return "break"

    def _move(self, event: tk.Event):
        self._hover(self._index(event))

    def _hover(self, index: int):
        if index == self.hover:
            return
        if self.tip_job is not None:
            self.after_cancel(self.tip_job)
            self.tip_job = None
        if self.tip:
            self.tip.destroy()
            self.tip = None
        self.hover = index
        # 悬停只重绘卡片。重新配置画布会触发滚动回调，立即清掉悬停状态和提示。
        self.refresh()
        if index >= 0:
            self.tip_job = self.after(620, self._show_tip)

    def _show_tip(self):
        self.tip_job = None
        if self.hover < 0:
            return
        tip = self.tip = tk.Toplevel(self)
        tip.withdraw()
        tip.overrideredirect(True)
        colors = theme.current_colors
        row = self.rows[self.hover]
        label = row.label
        if count := self.selection.course_counts[row.url]:
            label += f"\n已选 {count} 项"
        if versions := self.editions.get(row.key):
            years = "、".join(str(item.year) for item in versions)
            label += f"\n可选年度　{years}　Alt+↓"
            selected = "、".join(str(item.year) for item in versions if item.url in self.selection.items)
            if selected:
                label += f"\n已选年度　{selected}"
        tk.Label(tip, text=label, font="AppCaptionFont", bg=colors["fg"], fg=colors["paper"],
                 justify="left", wraplength=scaled(330), padx=scaled(12), pady=scaled(7)).pack()
        tip.update_idletasks()
        x = min(self.winfo_pointerx() + scaled(12), self.winfo_screenwidth() - tip.winfo_reqwidth())
        y = min(self.winfo_pointery() + scaled(18), self.winfo_screenheight() - tip.winfo_reqheight() - scaled(38))
        tip.geometry(f"+{max(0, x)}+{max(0, y)}")
        tip.deiconify()

    def refresh(self):
        if self.year_menu is not None:
            for url in self.year_menu.get_children():
                self.year_menu.item(url, image=self.checks[url in self.selection.items])
        if self.paint_job is None:
            self.paint_job = self.after_idle(self._paint)

    def _paint(self):
        self.paint_job = None
        canvas = self.canvas
        if not self.winfo_ismapped() or self.tile < scaled(90):
            return
        canvas.delete("all")
        start = max(0, int(canvas.canvasy(0) // self.stride))
        end = math.ceil(canvas.canvasy(canvas.winfo_height()) / self.stride)
        indices = range(start * self.columns, min(len(self.rows), end * self.columns))
        self._visible_covers = set() if self.compact else {self.rows[i].cover for i in indices}
        now = time.time()
        for url in [key for key, state in self._status.items() if state.expires and now >= state.expires]:
            self._forget(url)
        self._trim_covers()
        for i in indices:
            self._card(i, self.rows[i])

    def _forget(self, url: str) -> None:
        self.covers.pop(url, None)
        self._status.pop(url, None)

    def _trim_covers(self) -> None:
        # 宽屏可能同时显示超过 128 张。若逐张挤掉仍在视口内的结果，重绘会一直重新加载。
        if len(self.covers) > 128:
            for url in list(self.covers):
                if url not in self._visible_covers:
                    self._forget(url)
                    if len(self.covers) <= 128:
                        break

    def _year_badge(self, left: int, top: int, versions: tuple[Entry, ...], selected: bool) -> int:
        colors = theme.current_colors
        count = sum(row.url in self.selection.items for row in versions)
        label = f"已选 {count}/{len(versions)}" if count else f"{len(versions)} 个版本"
        width = self.small.measure(label) + scaled(28)
        _rect(self.canvas, left, top, width, scaled(21), scaled(6),
              fill=colors["paper" if selected else "soft"], outline="", tags="years")
        self.canvas.create_text(left + scaled(8), top + scaled(10), text=label, anchor="w",
                                font=self.small, fill=colors["accent"], tags="years")
        cx, cy = left + width - scaled(10), top + scaled(10)
        self.canvas.create_line([cx - scaled(3), cy - scaled(1), cx, cy + scaled(2), cx + scaled(3), cy - scaled(1)],
                                fill=colors["accent"], width=scaled(1), tags="years")
        return width

    def _caption(self, label: str, year: int | None, width: int) -> str:
        """长版本只截断名称，保证并排的历年教材能凭年度区分。"""
        if not year:
            return _fit(label, self.small, width)
        suffix = f"{year} 年度"
        full = f"{label} · {suffix}" if label else suffix
        if self.small.measure(full) <= width:
            return full
        if self.compact:
            return _fit(f"{suffix} · {label}", self.small, width)
        return f"{_fit(label, self.small, width)}\n{suffix}"

    def _card(self, index: int, item: Entry):
        colors = theme.current_colors
        canvas = self.canvas
        x = (index % self.columns) * self.tile + scaled(6)
        y = (index // self.columns) * self.stride + scaled(2)
        w, h = self.tile - scaled(12), self.stride - scaled(14)
        mid = x + w // 2
        count = self.selection.course_counts[item.url]
        selected = bool(count) or item.url in self.selection.items
        hovered = self.hover == index
        focused = self.cursor == index and runtime.has_focus(canvas)
        tint = colors["accent"] if selected or focused or hovered else colors["line"]
        background = colors["soft" if selected else "paper"]
        if hovered:
            background = blend(background, colors["accent"], 0.06) if selected else colors["hover"]
        _rect(canvas, x, y, w, h, scaled(12), fill=background, outline=tint,
              width=scaled(2 if selected or focused else 1))
        title, caption = card_labels(item)
        versions = self.editions.get(item.key)
        if item.kind != "teachingmaterials":
            canvas.create_image(x + w - scaled(16), y + scaled(16), image=self.checks[selected])
        if self.compact:
            if count:
                caption = f"已选 {count} 项 · {caption}"
            if versions:
                offset = scaled(18) + self._year_badge(x + scaled(8), y + scaled(20), versions, selected)
            else:
                offset = scaled(54)
                canvas.create_image(x + scaled(27), y + h // 2, image=self.book_icon)
            title = _fit(title, self.face, w - offset - scaled(30), keep_volume=True)
            canvas.create_text(x + offset, y + scaled(21), anchor="w", font=self.face, text=title,
                               fill=colors["accent" if selected else "fg"])
            canvas.create_text(x + offset, y + scaled(43), anchor="w", font=self.small,
                               text=self._caption(caption, item.year, w - offset - scaled(12)), fill=colors["muted"])
            return
        extra = self.stride - scaled(226)
        cy = y + scaled(83) + extra // 2
        if versions or count:
            cy += max(0, scaled(9) - extra // 2)
        photo = self.covers.get(item.cover)
        if photo:
            self.covers.move_to_end(item.cover)
            width, height = photo.width(), photo.height()
            left = mid - width // 2 + scaled(2)
            # 行高最小时，封面下方紧挨书名，只在右侧保留投影。
            top = cy - height // 2 + min(scaled(2), extra // 2)
            canvas.create_rectangle(left, top, left + width, top + height, fill=colors["shadow"], width=0)
            canvas.create_image(mid, cy, image=photo)
        else:
            _rect(canvas, mid - scaled(44), cy - scaled(61), scaled(88), scaled(122), scaled(6),
                  fill=colors["hover"])
            canvas.create_image(mid, cy, image=self.book_icon)
            if (not self._paused and item.cover and item.cover not in self.covers
                and item.cover not in self.pending and len(self.pending) < 4):
                self.pending.add(item.cover)
                runtime.thread_it(self._fetch, item.cover, cache.generation("covers"))
        if versions:
            self._year_badge(x + scaled(6), y + scaled(5), versions, selected)
        elif count:
            label = f"已选 {count} 项"
            _rect(canvas, x + scaled(6), y + scaled(5), self.small.measure(label) + scaled(16),
                  scaled(21), scaled(6), fill=colors["selbg"], outline="")
            canvas.create_text(x + scaled(14), y + scaled(15), text=label, font=self.small,
                               anchor="w", fill=colors["selfg"])
        title = _fit(title, self.face, w - scaled(16), keep_volume=True)
        canvas.create_text(mid, y + scaled(167) + extra * 0.7, text=title, font=self.face,
                           fill=colors["accent" if selected else "fg"])
        caption = self._caption(caption, item.year, w - scaled(16))
        canvas.create_text(mid, y + scaled(193 if "\n" in caption else 190) + extra * 0.7, text=caption,
                           font=self.small, fill=colors["muted"], justify="center")

    def clear_covers(self) -> None:
        self._paused = True
        self.covers.clear()
        self._status.clear()
        self.refresh()

    def resume_covers(self) -> None:
        self._paused = False
        self.refresh()
        # CLI 也能清理封面。仅在重新进入栏目或手动刷新时，后台核对曾经落盘的内存项。
        saved = {url: state for url, state in self._status.items() if state.stamp}
        if not saved:
            return
        report = runtime.ui_callback(self, Bookshelf._discard_changed)

        def worker():
            changed = {url: state for url, state in saved.items() if state.changed(url)}
            if changed:
                report(changed)

        runtime.thread_it(worker)

    def _discard_changed(self, changed: dict[str, CoverStatus]):
        for url, state in changed.items():
            if self._status.get(url) is state:
                self._forget(url)
        self.refresh()

    def retry_missing_covers(self) -> None:
        # 手动刷新可立即重试失败项，已显示的有效封面继续复用。
        for url in [key for key, image in self.covers.items() if image is None]:
            self._forget(url)
        self.resume_covers()

    def _fetch(self, url: str, started: int | None = None):
        # 在线程中下载和缩放封面，只在主线程中创建 Tk 图像。
        if started is None:
            started = cache.generation("covers")
        cover = None
        try:
            image = load_cover(url, started=started)
            if image is not None:
                # 缓存只缩小原图。去掉透明留白后按可见内容等比缩放，小封面也能占满可用宽度或高度。
                visible = image.crop(image.getbbox())
                ratio = min(scaled(100) / visible.width, scaled(132) / visible.height)
                size = tuple(max(1, round(n * ratio)) for n in visible.size)
                cover = visible.resize(size, Image.Resampling.LANCZOS)
        finally:
            # 即使某张损坏的封面解码失败，也要归还并发名额。
            runtime.ui_call(self._loaded, url, cover, started, cover_status(url, cover is not None))

    def _loaded(self, url: str, image: Image.Image | None, started: int, status: CoverStatus):
        if not self.winfo_exists():
            return
        self.pending.discard(url)
        if started == cache.generation("covers") and not self._paused:
            self.covers[url] = ImageTk.PhotoImage(image) if image is not None else None
            self._status[url] = status
            self._trim_covers()
        self.refresh()
