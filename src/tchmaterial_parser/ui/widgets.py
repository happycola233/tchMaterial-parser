# -*- coding: utf-8 -*-
"""通用控件辅助：右键菜单、滚动条自动隐藏、Tab 键导航与窗口居中。"""

import re
import tkinter as tk
from tkinter import font, ttk
from typing import Any, Literal
from collections.abc import Callable

from PIL import ImageTk

from ..images import badge_background, navigation_icon
from ..models import without_revision

from . import theme, runtime
from .runtime import scaled
from .theme import register_themed_widget
from ..platform_utils import os_name


PREVIEW_SHORTCUT = "<Command-Return>" if os_name == "Darwin" else "<Control-Return>"


# 悬停提示、文件详情和下载管理共用说明。按句换行，避免 Tk 在 PDF 两侧的空格断行。
PDF_NOTE_DETAILS = {
    "PDF 转换版": "由原文档转换而来，可阅读或打印。\n本次未获取到可编辑的原件。",
    "PDF 预览版": (
        "可阅读或打印。“预览版” 不代表只有部分页面。\n"
        "原课件中的动画、音视频和交互功能可能无法保留。"
    ),
}


def bind_context_menu(
    parent: tk.Widget, menu_type: Literal["normal", "noundo", "readonly"] = "normal"
) -> None: # 创建右键菜单
    context_menu = tk.Menu(parent, tearoff=False, font="AppBodyFont")
    register_themed_widget(context_menu)
    if menu_type == "normal":
        context_menu.add_command(label="撤销 (U)", underline=4, accelerator="Ctrl+Z",
                                 command=lambda: parent.event_generate("<<Undo>>"))
        context_menu.add_separator()
    if menu_type != "readonly":
        context_menu.add_command(label="剪切 (T)", underline=4, accelerator="Ctrl+X",
                                 command=lambda: parent.event_generate("<<Cut>>"))
    context_menu.add_command(label="复制 (C)", underline=4, accelerator="Ctrl+C",
                             command=lambda: parent.event_generate("<<Copy>>"))
    if menu_type != "readonly":
        context_menu.add_command(label="粘贴 (P)", underline=4, accelerator="Ctrl+V",
                                 command=lambda: parent.event_generate("<<Paste>>"))
        context_menu.add_separator()
    context_menu.add_command(label="全选 (A)", underline=4, accelerator="Ctrl+A",
                             command=lambda: parent.event_generate("<<SelectAll>>"))

    def show_context_menu(event: tk.Event, keyboard: bool = False) -> str:
        if not keyboard:
            x_root, y_root = event.x_root, event.y_root
        else: # 通过键盘打开菜单或 x_root 与 y_root 无效时
            try: # 优先尝试在插入点（文本控件）位置显示菜单
                bbox = parent.bbox("insert") # 此处可能抛异常或返回 None
                if bbox:
                    bx, by, _, bh = bbox
                    x_root = parent.winfo_rootx() + bx
                    y_root = parent.winfo_rooty() + by + bh
                else:
                    raise Exception("无法获取插入点位置")
            except Exception: # 再尝试使用鼠标指针位置（如果有）
                px, py = parent.winfo_pointerxy()
                if px >= 0 and py >= 0:
                    x_root, y_root = px, py
                else: # 最后回退到控件中心
                    x_root = round(parent.winfo_rootx() + parent.winfo_width() // 2)
                    y_root = round(parent.winfo_rooty() + parent.winfo_height() // 2)
        # Tk 的弹出菜单原生支持 Esc、键盘导航和点击外部关闭，根窗口无需为每次弹窗绑定事件。
        try:
            context_menu.tk_popup(x_root, y_root)
        finally:
            context_menu.grab_release()
        return "break"

    # 绑定右键菜单到文本框
    parent.bind("<Button-3>", show_context_menu) # 鼠标右键
    parent.bind("<Menu>", lambda e: show_context_menu(e, True))
    parent.bind("<Shift-F10>", lambda e: show_context_menu(e, True))
    if os_name == "Darwin":
        parent.bind("<Control-Button-1>", show_context_menu) # Control + 鼠标左键
        parent.bind("<Button-2>", show_context_menu) # 鼠标中键

def auto_hide_scrollbar(scrollbar: ttk.Scrollbar, first: float | str, last: float | str) -> None:
    scrollbar.set(first, last)
    if float(first) <= 0 and float(last) >= 1:
        if scrollbar.winfo_manager():
            scrollbar.grid_remove()
    elif not scrollbar.winfo_manager():
        scrollbar.grid()

def add_scrollbars(view: ttk.Treeview | tk.Text, *, horizontal: bool = True,
                   on_scroll: Callable[[], None] | None = None) -> None:
    """表格或文本框位于首行首列。只在内容超出窗口时显示相应方向的滚动条。"""
    def update(bar: ttk.Scrollbar, first: float | str, last: float | str):
        auto_hide_scrollbar(bar, first, last)
        if on_scroll:
            on_scroll()

    vertical = ttk.Scrollbar(view.master, orient="vertical", command=view.yview)
    vertical.grid(row=0, column=1, sticky="ns")
    view.configure(yscrollcommand=lambda a, b: update(vertical, a, b))
    if horizontal:
        bottom = ttk.Scrollbar(view.master, orient="horizontal", command=view.xview)
        bottom.grid(row=1, column=0, sticky="ew")
        view.configure(xscrollcommand=lambda a, b: update(bottom, a, b))


def bind_column_resize(tree: ttk.Treeview) -> None:
    """初始由文件名填满表格。拖动分隔线后，改由它右侧的可见列伸缩。"""
    def resize(event: tk.Event) -> None:
        if tree.identify_region(event.x, event.y) != "separator":
            return
        # Tk 松手时会把余量分回可伸缩列。固定分隔线左侧，避免刚拖好的列宽又弹回去。
        right = int(tree.identify_column(event.x)[1:]) + 1
        columns = tree["displaycolumns"]
        if "#all" in columns:
            columns = tree["columns"]
        for index, column in enumerate(("#0", *columns)):
            tree.column(column, stretch=index == right)

    tree.bind("<ButtonPress-1>", resize, add="+")


def bind_tab_navigation(widget: tk.Widget) -> None: # 绑定 Tab 键导航，避免当按下 Tab 键时输入制表符
    def focus_next_widget(event: tk.Event) -> str:
        next_widget = event.widget.tk_focusNext()
        if next_widget:
            next_widget.focus_set()
        return "break"
    def focus_prev_widget(event: tk.Event) -> str:
        prev_widget = event.widget.tk_focusPrev()
        if prev_widget:
            prev_widget.focus_set()
        return "break"
    widget.bind("<Tab>", focus_next_widget)
    widget.bind("<Shift-Tab>", focus_prev_widget)

def center_window(
    window: tk.Tk | tk.Toplevel, parent: tk.Misc | None = None, *, size: tuple[int, int] | None = None,
) -> None: # 让窗口居中
    window.update_idletasks()
    width, height = size if size is not None else (window.winfo_width(), window.winfo_height())
    x = parent.winfo_x() + parent.winfo_width() // 2 if parent else window.winfo_screenwidth() // 2
    y = parent.winfo_y() + parent.winfo_height() // 2 if parent else window.winfo_screenheight() // 2
    x -= width // 2
    y -= height // 2
    x = max(0, min(x, window.winfo_screenwidth() - width))
    y = max(scaled(32), min(y, window.winfo_screenheight() - height - scaled(50)))
    window.geometry(f"+{x}+{y}")


def bind_dialog(window: tk.Toplevel, parent: tk.Misc) -> None:
    """绑定窗口所属关系，退出时把焦点和输入交回打开它的那一层。"""
    previous = parent.focus_lastfor()
    modal = parent.grab_status() == "local"
    # Windows 的 Tk 重新映射外框时会销毁深层 transient 的原生窗口。
    # 同组窗口共用系统所有者，Tk 的父子关系、居中和逐层关闭仍跟随直接父窗。
    window.transient(runtime.dialog_owner(parent) if os_name == "Windows" else parent.winfo_toplevel())

    def restore(event):
        if event.widget != window or runtime.app_closing or not parent.winfo_exists():
            return
        if modal:
            runtime.restore_grab(window, parent)
        (previous if previous and previous.winfo_exists() else parent).focus_set()

    window.bind("<Destroy>", restore, add="+")


def show_dialog(window: tk.Toplevel, parent: tk.Misc, width: int, height: int) -> None:
    """按可用屏幕限制初始尺寸，窄屏仍能通过调整窗口查看长标题。"""
    width = min(scaled(width), window.winfo_screenwidth() - scaled(24))
    height = min(scaled(height), window.winfo_screenheight() - scaled(96))
    bind_dialog(window, parent)
    window.geometry(f"{width}x{height}")
    center_window(window, parent, size=(width, height))
    theme.apply_titlebar_theme(window)
    if os_name == "Windows":
        theme.on_theme_applied(lambda: theme.apply_titlebar_theme(window), window)
    window.bind("<Escape>", lambda _: window.destroy())
    window.deiconify()
    window.grab_set()


def wheel_pixels(event: tk.Event) -> int:
    # 步长只用于滚轮。画布按单个像素定位，末尾只超出几像素时也能准确停在底部。
    if event.num in (4, 5):
        return scaled(-50 if event.num == 4 else 50)
    if not event.delta:
        return 0
    if os_name == "Darwin":
        return -event.delta * scaled(10)
    return -round(event.delta * scaled(50) / 120) or (-1 if event.delta > 0 else 1)


def scrollable_body(parent: tk.Misc) -> ttk.Frame:
    """表单高度超出屏幕时滚动正文，保留窗口底部的操作按钮。"""
    window = parent.winfo_toplevel()
    area = ttk.Frame(parent)
    area.pack(fill="both", expand=True)
    # 正文区域由窗口决定大小。滚动条消失后，画布应立即收回右侧空间。
    area.grid_propagate(False)
    area.rowconfigure(0, weight=1)
    area.columnconfigure(0, weight=1)
    canvas = tk.Canvas(area, highlightthickness=0, bd=0, height=1, width=1,
                         bg=theme.current_colors["page"], yscrollincrement=1)
    theme.register_themed_widget(canvas)
    canvas.grid(row=0, column=0, sticky="nsew")
    scrollbar = ttk.Scrollbar(area, command=canvas.yview)
    scrollbar.grid(row=0, column=1, sticky="ns")
    scrollbar.grid_remove()
    canvas.configure(yscrollcommand=lambda a, b: auto_hide_scrollbar(scrollbar, a, b))
    body = ttk.Frame(canvas)
    content = canvas.create_window(0, 0, anchor="nw", window=body)

    def resize(event):
        # 正文可能先于画布完成布局。不要按初始的 1×1 占位尺寸显示滚动条。
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width <= 1 or height <= 1:
            return
        if event.widget is canvas:
            canvas.itemconfigure(content, width=width)
        # 正文短于窗口时也要覆盖整个视口，避免滚轮或翻页键将内容推离顶部。
        canvas.configure(scrollregion=(0, 0, width, max(height, body.winfo_height())))

    # X11 下重新显示窗口时画布尺寸可能没变，仍需重新显示嵌入的表单。
    canvas.bind("<Map>", resize)
    canvas.bind("<Configure>", resize)
    body.bind("<Configure>", resize)

    def scroll(count: int, unit: Literal["units", "pages"]) -> None:
        # 只有当前显示的页面响应滚轮。
        if canvas.winfo_viewable():
            canvas.yview_scroll(count, unit)

    for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        window.bind(event, lambda e: scroll(wheel_pixels(e), "units"), add="+")
    window.bind("<Prior>", lambda _: scroll(-1, "pages"), add="+")
    window.bind("<Next>", lambda _: scroll(1, "pages"), add="+")

    last_focus = None

    def reveal(event):
        nonlocal last_focus
        widget = event.widget
        # 关闭子窗口会给原控件和它的每一层容器重新发 FocusIn。
        # 只有焦点真正移动时才滚动，保留用户查看图解或脚本前的位置。
        if widget is last_focus or not runtime.has_focus(widget):
            return
        last_focus = widget
        if not str(widget).startswith(str(body) + "."):
            return
        top = widget.winfo_rooty() - canvas.winfo_rooty()
        bottom = top + widget.winfo_height() - canvas.winfo_height()
        if top < 0 or bottom > 0:
            y = canvas.canvasy(0) + (top if top < 0 else bottom) + (scaled(-8) if top < 0 else scaled(8))
            canvas.yview_moveto(y / body.winfo_height())

    window.bind("<FocusIn>", reveal, add="+")
    return body


def show_form(window: tk.Toplevel, parent: tk.Misc, body: ttk.Frame, buttons: ttk.Frame,
              width: int, minimum: int) -> None:
    """优先按正文和操作栏的自然高度显示，高缩放下按屏幕可用区域收起。"""
    window.update_idletasks()
    height = round((body.winfo_reqheight() + buttons.winfo_reqheight()) / runtime.ui_scale) + 6
    window.minsize(min(scaled(minimum), window.winfo_screenwidth() - scaled(24)), scaled(190))
    show_dialog(window, parent, width, height)


def short_title(name: str, year: int | None = None) -> str:
    """列表先展示可区分的年度和书名，文件详情与保存名称仍保留完整原文。"""
    title = without_revision(name)
    title = re.sub(r"^(?:义务教育|普通高中)教科书[•·\s]*", "", title).strip() or name
    parent, _, attachment = title.partition(" - ")
    if attachment and ("教学指南" in parent or "教科书" in name):
        title = attachment
    if year:
        title = title.replace(f" [{year}年度]", "", 1)
        title = re.sub(rf"（{year}\s*年度）$", "", title)
        return f"{year} 年度 · {title}"
    return title


class SearchEntry(ttk.Entry):
    """目录、文件预览和任务管理统一的搜索操作。Esc 先清空查询，再交给窗口处理。"""

    def __init__(self, parent: tk.Widget, query: tk.StringVar, *, width: int, changed: Callable, hint: str = ""):
        super().__init__(parent, font="AppBodyFont", textvariable=query, width=width)
        self.query = query
        self.hint = ttk.Label(self, style="SearchHint.TLabel", text=hint, cursor="xterm", compound="left")
        self.hint.bind("<Button-1>", self.activate)
        self.bind("<FocusIn>", lambda _: self.hint.place_forget())
        self.bind("<FocusOut>", self._hint)
        self.bind("<Escape>", self._clear)
        self.winfo_toplevel().bind("<Command-f>" if os_name == "Darwin" else "<Control-f>", self.activate)
        def on_write(*_):
            self._hint()
            changed()

        self.trace = query.trace_add("write", on_write)
        bind_context_menu(self, "noundo")
        theme.on_theme_applied(self._paint, self)
        self._paint()
        self._hint()

    def destroy(self):
        # Tcl 变量的跟踪回调独立于窗口存活，不移除会让历次预览的文件列表一直留在内存中。
        self.query.trace_remove("write", self.trace)
        super().destroy()
        self.icon = self.hint = None

    def _paint(self):
        self.icon = ImageTk.PhotoImage(navigation_icon("search", scaled(16), theme.current_colors["muted"]))
        self.hint.configure(image=self.icon)

    def _hint(self, *_):
        if runtime.has_focus(self) or self.query.get():
            self.hint.place_forget()
        else:
            self.hint.place(x=scaled(9), rely=0.5, anchor="w")

    def activate(self, _event=None):
        self.focus_set()
        self.selection_range(0, "end")
        return "break"

    def _clear(self, _event):
        if self.query.get():
            self.query.set("")
            return "break"


class IconButton(ttk.Button):
    def __init__(self, parent: tk.Widget, name: str | None, text: str, **kwargs: Any):
        super().__init__(parent, text=text, compound="left", **kwargs)
        self.name = name
        theme.on_theme_applied(self._paint, self)
        self._paint()

    def set_icon(self, name: str | None, text: str, **kwargs: Any):
        self.configure(text=text, **kwargs)
        if name != self.name:
            self.name = name
            self._paint()

    def _paint(self):
        if self.name is None:
            self.configure(image="")
            self.icon = self.disabled_icon = None
            return
        # 强调按钮和普通按钮的文字颜色不同，禁用时也让图标跟随文字。
        style = ttk.Style(self)
        key = self["style"] or "TButton"
        color = style.lookup(key, "foreground")
        disabled = style.lookup(key, "foreground", ("disabled",))
        self.icon = ImageTk.PhotoImage(navigation_icon(self.name, scaled(17), color), master=self)
        self.disabled_icon = ImageTk.PhotoImage(navigation_icon(self.name, scaled(17), disabled), master=self)
        self.configure(image=(self.icon, "disabled", self.disabled_icon))


def blend(first: str, second: str, amount: float) -> str:
    """两端都是主题中定义的 #RRGGBB 值。"""
    channels = []
    for i in (1, 3, 5):
        a, b = int(first[i:i + 2], 16), int(second[i:i + 2], 16)
        channels.append(f"{round(a + (b - a) * amount):02x}")
    return "#" + "".join(channels)


class NavButton(tk.Label):
    """侧栏按钮保留键盘焦点，短动画只改变底色，不打断点击或焦点移动。"""

    def __init__(self, parent: tk.Widget, icon: str, caption: str, command: Callable):
        # compound=left 让图标和文字以同一水平中线排布，padx 同时决定两者间距。
        # 固定字体和内边距，切换栏目只改变颜色，避免字宽和基线跳动。
        super().__init__(parent, text=caption, anchor="w", compound="left", font="NavFont",
                         takefocus=True, padx=scaled(9), pady=scaled(11), borderwidth=0,
                         highlightthickness=scaled(1), relief="flat", width=scaled(116))
        self.icon, self.caption = icon, caption
        self.command = command
        self.badge: tk.Label | None = None
        self.counts = (0, 0)
        self.selected = self.hover = self.focused = False
        self.timer: str | None = None
        self.tip: tk.Label | None = None
        self.tip_timer: str | None = None
        self.bind("<Enter>", lambda _: self._hover(True))
        self.bind("<Leave>", lambda _: self._hover(False))
        self.bind("<FocusIn>", self._focus)
        self.bind("<FocusOut>", self._focus)
        self.bind("<Button-1>", lambda _: command())
        self.bind("<Return>", lambda _: command())
        self.bind("<space>", lambda _: command())
        theme.on_theme_applied(self.rebuild, self)
        self.rebuild()

    def compact(self, enabled: bool):
        self._hide_tip()
        self.configure(text="" if enabled else self.caption, width=scaled(30 if enabled else 116),
                       anchor="center" if enabled else "w", pady=scaled(8 if enabled else 11))
        self._draw_badge()

    def rebuild(self):
        colors = theme.current_colors
        self._hide_tip()
        # 换掉 icons 后旧图像就会被 Tk 删除。先设置底色，再让 _paint 直接装上新图标。
        self.configure(highlightcolor=colors["accent"], bg=colors["paper"])
        self.icons = {key: ImageTk.PhotoImage(navigation_icon(self.icon, scaled(20), colors[key]), master=self)
                      for key in ("muted", "accent", "error")}
        self._paint(False)
        self._draw_badge()

    def _icon(self):
        remaining, failed = self.counts
        if self.selected or remaining:
            return self.icons["accent"]
        return self.icons["error" if failed else "muted"]

    def set_badge(self, remaining: int, failed: int) -> None:
        if self.counts != (remaining, failed):
            self.counts = remaining, failed
            self.configure(image=self._icon())
            self._draw_badge()
            if self.cget("text") and not (remaining or failed):
                self._hide_tip()
            elif self.tip:
                self.tip.configure(text=self._tip_text())

    def _draw_badge(self) -> None:
        remaining, failed = self.counts
        if not remaining and not failed:
            if self.badge is not None:
                self.badge.place_forget()
            return
        if self.badge is None:
            self.badge = tk.Label(self, font="AppBadgeFont", compound="center", padx=0, pady=0,
                                  highlightthickness=0, borderwidth=0)
            self.badge.bind("<Button-1>", lambda _: self.command())
            self.badge.bind("<Enter>", lambda _: self._hover(True))
            self.badge.bind("<Leave>", lambda _: self._hover(False))
        # 只显示一个状态。队列清空后才提示失败，避免上一批的失败记录盖住当前进度。
        colors = theme.current_colors
        compact = not self.cget("text")
        text = "99+" if remaining > 99 else str(remaining)
        fg = colors["accent" if remaining else "error"]
        bg = colors["soft" if remaining else "error_soft"]
        # 窄侧栏只显示一个点，悬停仍能查看完整数量。
        if compact:
            text, bg = "", fg
        elif not remaining:
            text = "失败"
        height = scaled(7 if compact else 18)
        width = height if compact else max(scaled(21), font.nametofont("AppBadgeFont", root=self).measure(text) + scaled(7))
        self.badge_image = ImageTk.PhotoImage(badge_background(width, height, bg), master=self)
        self.badge.configure(text=text, image=self.badge_image, fg=fg, bg=self.cget("bg"))
        # 固定数字中线，避免剩余数量变化时在侧栏内左右跳动。
        self.badge.place(relx=1, x=-scaled(1 if compact else 17), rely=0 if compact else 0.5,
                         y=scaled(1) if compact else 0, anchor="ne" if compact else "center")

    def select(self, active: bool):
        if self.selected != active:
            self.selected = active
            self._paint(runtime.animations)

    def _focus(self, event: tk.Event) -> None:
        # Windows 上 Label 接收了 Tab 焦点也可能只绘制 highlightbackground。
        self.focused = event.type == tk.EventType.FocusIn
        self._paint(False)

    def _hover(self, hover: bool):
        self.hover = hover
        self._paint(runtime.animations)
        self._hide_tip()
        if hover and (not self.cget("text") or any(self.counts)):
            self.tip_timer = self.after(400, self._show_tip)

    def _tip_text(self) -> str:
        remaining, failed = self.counts
        text = self.caption
        if remaining:
            text += f" · 队列剩余 {remaining} 项"
        if failed:
            text += f" · 记录中有 {failed} 项失败"
        return text

    def _show_tip(self):
        self.tip_timer = None
        colors = theme.current_colors
        self.tip = tk.Label(self.winfo_toplevel(), text=self._tip_text(), bg=colors["fg"], fg=colors["paper"],
                            font="AppBodyFont", padx=scaled(9), pady=scaled(5))
        self.tip.place(in_=self, relx=1, x=scaled(5), rely=0.5, anchor="w")

    def _hide_tip(self):
        if self.tip_timer is not None:
            self.after_cancel(self.tip_timer)
            self.tip_timer = None
        if self.tip:
            self.tip.destroy()
            self.tip = None

    def _paint(self, animate: bool):
        colors = theme.current_colors
        background = colors["soft" if self.selected else "hover" if self.hover else "paper"]
        self.configure(fg=colors["accent" if self.selected else "fg"], image=self._icon())
        current = self.cget("bg")
        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None

        def step(frame: int):
            value = blend(current, background, 1 - (1 - frame / 7) ** 2)
            self.configure(bg=value, highlightbackground=colors["accent"] if self.focused else value)
            if self.badge is not None:
                self.badge.configure(bg=value)
            self.timer = self.after(16, step, frame + 1) if frame < 7 else None

        step(1 if animate and current != background else 7)
