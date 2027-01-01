# -*- coding: utf-8 -*-
"""本次运行的下载任务、操作与可复制的错误详情。所有 Tk 操作仅在主线程执行。"""

from collections import Counter
from collections.abc import Callable
import os
import subprocess
import time
import tkinter as tk
from tkinter import messagebox, ttk
from urllib.parse import urlsplit
import webbrowser

from . import runtime, theme
from .file_tree import SectionTree, file_label
from .resource_tree import tree_icons
from .runtime import scaled
from .token_window import show_access_token_window
from .widgets import (
    PDF_NOTE_DETAILS, IconButton, SearchEntry, add_scrollbars, bind_column_resize, bind_context_menu,
    bind_tab_navigation, center_window, short_title,
)
from ..catalog import compile_query
from ..download.manager import DownloadQueue, batch_percent, download_summary, pause_tasks, stop_tasks
from ..download.state import STATUS_LABELS, Status, Task, needs_login, task_state
from ..models import ResourceInfo, format_bytes
from ..network import redact_sensitive
from ..platform_utils import os_name, print_error
from ..resolver import file_search_texts


_GUI_LABELS = {**STATUS_LABELS, Status.STOPPING: "正在取消", Status.STOPPED: "已取消"}
_RECEIVING = (Status.CONNECTING, Status.RESUMING, Status.DOWNLOADING)


def task_group(state: Task) -> str:
    if not state["finished"]:
        return "active"
    if task_state(state) in (Status.FAILED, Status.PARSE_FAILED, Status.STOPPED):
        return "attention"
    return "complete"


def task_progress(state: Task) -> str:
    status = task_state(state)
    if status == Status.COMPLETED:
        return "100%"
    if status in (Status.SKIPPED, Status.PARSE_FAILED):
        return "—"
    if state.get("segment_count"):
        return f"{state['segment_index']} / {state['segment_count']} 段"
    total = state["total_size"]
    if total:
        percent = min(100, state["downloaded_size"] * 100 / total)
        return f"{percent:.1f}%"
    return "大小未知" if state["downloaded_size"] or status == Status.DOWNLOADING else "—"


def task_size(state: Task) -> str:
    if state.get("kind") == "parse" or state.get("skipped"):
        return "—"
    received = format_bytes(state["downloaded_size"])
    return f"{received} / {format_bytes(state['total_size'])}" if state["total_size"] else received


class BatchSpeed:
    """主窗口、下载管理和单个任务共用同一段时间的字节增量。"""

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.batch: list[Task] | None = None
        self.received: dict[int, int] = {}
        self.rates: dict[int, float] = {}
        self.sampled_at = 0.0
        self.total = "0 KB/s"

    def measure(self, states: list[Task]) -> str:
        now = time.monotonic()
        receiving = [state for state in states if task_state(state) in _RECEIVING]
        if not receiving:
            self.reset()
            return "0 KB/s"
        elapsed = now - self.sampled_at
        if states is self.batch and elapsed < 0.8:
            return self.total
        received = {id(state): state["downloaded_size"] for state in states}
        if states is not self.batch or elapsed > 3:
            self.rates = {id(state): state["speed"] for state in receiving if now - state["last_received"] <= 3}
        else:
            # 短文件和刚完成的分段也计入总速度。一个文件重新下载不能抵消其他文件的进度。
            self.rates = {key: (size - self.received.get(key, 0)) / elapsed
                          for key, size in received.items() if size > self.received.get(key, 0)}
        self.batch, self.received, self.sampled_at = states, received, now
        rate = sum(self.rates.values())
        self.total = f"{format_bytes(rate)}/s" if rate else "0 KB/s"
        return self.total

    def task_speed(self, state: Task) -> str:
        status = task_state(state)
        if status not in _RECEIVING:
            return "—"
        if rate := self.rates.get(id(state)):
            return f"{format_bytes(rate)}/s"
        if status != Status.DOWNLOADING:
            return "—"
        return "等待数据" if self.sampled_at - state["last_received"] > 3 else "计算中"


def _display_status(state: Task) -> str:
    if needs_login(state):
        return "需登录后重试"
    status = task_state(state)
    label = _GUI_LABELS[status]
    if status != Status.COMPLETED:
        return label
    if state["bookmarks"] == "missing":
        return f"{label} · 无书签"
    if state["bookmarks"] == "pages":
        return f"{label} · 页码书签"
    note = state["note"]
    if note in PDF_NOTE_DETAILS:
        return f"{label} · {note}"
    return label


def batch_status(states: list[Task], *, compact: bool = False, cleared: int = 0) -> str:
    login = sum(map(needs_login, states))
    if login or compact or cleared:
        # 小屏同时出现暂停、取消、跳过等状态时，完整统计换行会挡住任务表。
        counts = Counter(task_group(state) for state in states)
        total = len(states) + cleared
        progress = f"已处理 {total - counts['active']}/{total}"
        if login:
            return f"{progress} · {login} 项需登录后重试"
        if counts["attention"]:
            progress += f" · 需处理 {counts['attention']} 项"
        if cleared and not compact:
            progress += f" · 已清除 {cleared} 条记录"
        return progress
    return download_summary(states, heading="已处理", labels=_GUI_LABELS)


def _official_page(state: Task) -> str:
    """官网详情页和资源下载地址分开处理，浏览器只打开已确认的官网 HTTPS 地址。"""
    resource = state.get("resource")
    page = state["download_url"] if state["kind"] == "parse" else resource.page_url if resource else ""
    if not page or any(char in page for char in "\r\n\t\\") or redact_sensitive(page) != page:
        return ""
    try:
        parts = urlsplit(page)
        if (parts.scheme == "https" and parts.hostname in ("basic.smartedu.cn", "www.zxx.edu.cn")
                and parts.username is None and parts.port in (None, 443)):
            return page
    except ValueError:
        pass
    return ""


def _task_title(state: Task) -> str:
    """搜索或查看失败项时直接列文件，用课时区分同名课件。详情与磁盘文件仍显示原名。"""
    file = state.get("resource")
    title = short_title(state["title"], file.year if file else None)
    if not file or not file.sections or file.sections[-1].kind in ("book", "audio"):
        return title
    # 课程里的 “教学设计.pdf” 可同时出现在多篇课文的多个课时。
    groups = file.sections[-2:] if file.sections[-1].kind == "hour" else file.sections[-1:]
    names = [s.title if s.kind == "course" else s.title.split(" · ", 1)[-1] for s in groups]
    return " · ".join([name for name in names if name not in title] + [title])


def _matching_tasks(rows: dict[str, Task], query: str) -> tuple[str, ...]:
    if not query:
        return tuple(rows)
    matches = compile_query(query)

    def match(state: Task) -> bool:
        # 每条来源都能和实际文件名、保存位置或链接一起搜索。
        file = state["resource"]
        task = f"{state['title']} {state['save_path']} {state['download_url']}"
        if not file:
            return matches(redact_sensitive(task))
        return any(matches(redact_sensitive(f"{text} {task}")) for text in file_search_texts(file))

    return tuple(key for key, state in rows.items() if match(state))


def task_details(state: Task) -> str:
    lines = [f"{_display_status(state)}  ·  {state['title']}"]
    if state.get("kind") == "parse":
        lines[0] = "未能加载这个页面的文件。点 “重新预览” 再试一次。"
    if state["failed_reason"]:
        if state["login_required"]:
            lines.append("打开 “登录管理”，点 “如何获取？” 查看步骤。设置好登录凭据后，回到这里点 “重新下载”。")
        lines.append(state["failed_reason"])
    elif state.get("stopped"):
        lines.append("已删除未完成的临时文件。重新下载将从头开始。")
    elif state.get("skipped"):
        lines.append("保存位置已有同名文件，本次未覆盖。")
    elif state.get("cancel") and state["cancel"].is_set():
        lines.append("正在结束当前请求并清理临时文件。若服务器暂未响应，需等待请求超时。")
    if not state.get("skipped"):
        # 下载时解析书签会更新任务备注，详情仍应显示预览时的文件说明。
        resource = state.get("resource")
        note = state.get("note", "")
        if resource and resource.note in PDF_NOTE_DETAILS and resource.note != note:
            lines.append(f"{resource.note}\n{PDF_NOTE_DETAILS[resource.note]}")
        if note:
            lines.append(PDF_NOTE_DETAILS.get(note, note))
    if state.get("segment_count"):
        lines.append(f"HLS 视频已接收 {state['segment_index']} / {state['segment_count']} 个分段")
    if state.get("quality"):
        lines.append(f"视频清晰度：{state['quality']}p")
    lines.append("")
    if started := state.get("started_at"):
        lines.append(f"开始时间：{started:%Y-%m-%d %H:%M:%S}")
    if not state["skipped"] and (state["downloaded_size"] or state["total_size"]):
        lines.append(f"已接收 / 总大小：{task_size(state)}")
    if file := state.get("resource"):
        lines.extend(f"所属目录：{path}" for path in file.section_paths)
    if state["save_path"]:
        lines.append(f"保存位置：{state['save_path']}")
    if state.get("kind") != "parse" and (page := _official_page(state)):
        lines.append(f"官网页面：{page}")
    lines.append(f"{'页面' if state.get('kind') == 'parse' else '资源'}链接：{state['download_url']}")
    if state.get("attempt", 1) > 1:
        lines.append(f"下载次数：{state['attempt']}")
    if details := state.get("error_details"):
        lines.extend(("", "技术详情：", details))
    return redact_sensitive("\n".join(lines))


def _controllable(states: list[Task]) -> list[Task]:
    return [state for state in states if not state["finished"] and not state["cancel"].is_set()]


def _section_status(states: list[Task], pending: int) -> str:
    login = sum(map(needs_login, states))
    if login:
        return f"{login} 项需登录"
    counts = Counter(task_state(s) for s in states)
    failed = counts[Status.FAILED] + counts[Status.PARSE_FAILED]
    if failed:
        return f"{failed} 项失败"
    if pending:
        for status in (Status.PAUSED, Status.QUEUED, Status.STOPPING):
            if counts[status] == pending:
                return _GUI_LABELS[status]
        return _GUI_LABELS[Status.DOWNLOADING]
    if counts[Status.STOPPED]:
        return f"{counts[Status.STOPPED]} 项取消"
    return _GUI_LABELS[Status.SKIPPED if counts[Status.SKIPPED] == len(states) else Status.COMPLETED]


def _section_progress(states: list[Task], speed: BatchSpeed) -> tuple[str, ...]:
    """分组只汇总所含文件，分组本身不占任务数，也不重复计算总速度。"""
    done = sum(s["finished"] for s in states)
    pending = len(states) - done
    status = _section_status(states, pending)
    tag = "attention" if any(task_group(s) == "attention" for s in states) else "active" if pending else "complete"
    started = min((s["started_at"] for s in states if s["started_at"]), default=None)
    received = sum(s["downloaded_size"] for s in states)
    total = sum(s["total_size"] for s in states if not s["skipped"])
    size = format_bytes(received) if received or total else "—"
    if total and all(s["total_size"] or s["skipped"] for s in states):
        size += " / " + format_bytes(total)
    rate = sum(speed.rates.get(id(s), 0) for s in states if not s["finished"] and not s["pause"].is_set())
    return (status, f"{done}/{len(states)} 项", f"{started:%H:%M:%S}" if started else "—",
            size, f"{format_bytes(rate)}/s" if rate else "—", tag)


class DownloadManager:
    def __init__(self, parent: tk.Tk, queue: DownloadQueue, retry_parse: Callable[[list[str]], None],
                 *, speed: BatchSpeed | None = None, on_clear: Callable[[], None] | None = None) -> None:
        self.queue = queue
        self.on_clear = on_clear
        self.speed = speed or BatchSpeed()
        self.retry_parse = retry_parse
        self.window = tk.Toplevel(parent)
        self.window.withdraw()
        self.window.title("下载管理")
        width = min(scaled(1000), parent.winfo_screenwidth() - scaled(48))
        height = min(scaled(720), parent.winfo_screenheight() - scaled(80))
        self.window.geometry(f"{width}x{height}")
        self.window.minsize(min(scaled(720), width), min(scaled(540), height))
        self.window.protocol("WM_DELETE_WINDOW", self.window.withdraw)
        self.window.bind("<Escape>", lambda _event: self.window.withdraw())
        self.rows: dict[str, Task] = {}
        self.row_values: dict[str, tuple] = {}
        self.section_values: dict[str, tuple] = {}
        self.flat = False
        self.matching_ids: tuple[str, ...] = ()
        self.visible_ids: tuple[str, ...] = ()
        self.details_value: str | None = None
        self.group = tk.StringVar(self.window, value="all")
        self.query = tk.StringVar(self.window)

        # 放大文字的低分辨率屏幕优先缩减纵向留白，给任务表保留可操作的行高。
        self.short_screen = height < scaled(420)
        gap = scaled(2 if self.short_screen else 8)
        self.heading_padding = scaled(3 if self.short_screen else 8)
        content = ttk.Frame(self.window, padding=(scaled(18), scaled(4 if self.short_screen else 14)))
        content.pack(fill="both", expand=True)
        content.columnconfigure(0, weight=1)
        content.rowconfigure(3, weight=1)
        self._build_batch_controls(content, gap)
        self._build_tasks(content, gap)
        self._build_details(content, gap)
        theme.on_theme_applied(self._apply_theme, self.window)
        self._apply_theme()
        self._compact = False
        self._narrow = False
        self.window.bind("<Configure>", self._fit_window, add="+")
        self.refresh()
        center_window(self.window, parent, size=(width, height))

    def _build_batch_controls(self, content: ttk.Frame, gap: int) -> None:
        self.header = header = ttk.Frame(content)
        header.grid(row=0, column=0, sticky="ew")
        self.pause_all = IconButton(header, "pause", "暂停全部", style=theme.ACCENT_BUTTON_STYLE,
                                    command=lambda: self._toggle_pause(self.queue.batch))
        self.pause_all.pack(side="left")
        self.stop_all = IconButton(header, "cancel", "取消剩余", command=self._stop_all)
        self.stop_all.pack(side="left", padx=scaled(8))
        self.retry_all = IconButton(header, "retry", "重试失败下载", command=self._retry_all)
        self.retry_all.pack(side="left")
        self.token = ttk.Button(header, text="登录管理", command=lambda: show_access_token_window(parent=self.window))
        self.token.pack(side="right")
        self.total_speed = ttk.Label(header, style="Action.TLabel")
        self.total_speed.pack(side="right", padx=scaled(14))

        summary = ttk.Frame(content)
        summary.grid(row=1, column=0, sticky="ew", pady=gap)
        summary.columnconfigure(0, weight=1)
        self.summary = ttk.Label(summary, style="Heading.TLabel")
        self.summary.grid(row=0, column=0, sticky="ew")
        summary.bind("<Configure>",
                     lambda event: self.summary.config(wraplength=max(scaled(220), event.width - scaled(60))))
        self.percent = ttk.Label(summary, style="Action.TLabel")
        self.percent.grid(row=0, column=1, sticky="e")
        self.overall = ttk.Progressbar(summary)
        self.overall.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(gap, 0))

    def _build_tasks(self, content: ttk.Frame, gap: int) -> None:
        filters = ttk.Frame(content)
        filters.grid(row=2, column=0, sticky="ew", pady=(0, gap))
        self.filters = {}
        groups = (("all", "全部"), ("active", "进行中"), ("attention", "需处理"), ("complete", "已完成"))
        for index, (value, label) in enumerate(groups):
            button = ttk.Radiobutton(filters, text=label, value=value, variable=self.group, command=self.refresh)
            button.grid(row=0, column=index, padx=(0, scaled(6)))
            self.filters[value] = (button, label)
        filters.columnconfigure(4, weight=1)
        self.search = SearchEntry(filters, self.query, width=8, hint=" 搜索任务",
                                  changed=lambda: self.refresh(refilter=True))
        self.search.grid(row=0, column=4, padx=scaled(6), sticky="ew")
        self.clear_search = IconButton(filters, "clear", "清空搜索", command=lambda: self.query.set(""))
        self.clear_search.grid(row=0, column=5)

        table = ttk.Frame(content)
        table.grid(row=3, column=0, sticky="nsew")
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        columns = (("status", "状态", 156), ("progress", "进度", 105), ("started_at", "开始时间", 90),
                   ("size", "已接收 / 总大小", 170), ("speed", "速度", 96))
        self.tree = SectionTree(table, columns=tuple(key for key, _, _ in columns),
                                style="Download.Treeview", selectmode="extended", height=8)
        self.tree.heading("#0", text="资源名称", anchor="w")
        self.tree.column("#0", width=scaled(134), minwidth=scaled(134))
        for key, label, size in columns:
            self.tree.heading(key, text=label, anchor="w")
            self.tree.column(key, width=scaled(size), minwidth=scaled(68), stretch=False, anchor="w")
        self.tree.grid(row=0, column=0, sticky="nsew")
        add_scrollbars(self.tree)
        self.tree.bind("<ButtonPress-1>", self._click_arrow)
        bind_column_resize(self.tree)
        self.tree.bind("<<TreeviewSelect>>", lambda _event: self._selection_changed())
        self.tree.bind("<Control-a>", self._select_all)
        self.tree.bind("<Command-a>" if os_name == "Darwin" else "<Control-A>", self._select_all)
        self.tree.bind("<Double-1>", self._double_click)
        self.tree.bind("<Return>", self._activate)
        self.empty = ttk.Label(table, text="", anchor="center", justify="center", style="TableEmpty.TLabel")

    def _build_details(self, content: ttk.Frame, gap: int) -> None:
        detail = ttk.Frame(content)
        detail.grid(row=4, column=0, sticky="ew", pady=(gap, 0))
        detail.columnconfigure(0, weight=1)
        self.selection_label = ttk.Label(detail, text="任务详情", style="Heading.TLabel")
        self.selection_label.grid(row=0, column=0, sticky="w", pady=(0, scaled(6)))
        self.actions = actions = ttk.Frame(detail)
        actions.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(gap, 0))
        self.retry = IconButton(actions, "retry", "重新下载", command=self._retry_selected)
        self.retry.pack(side="left")
        self.pause = IconButton(actions, "pause", "暂停所选", command=lambda: self._toggle_pause(self._selected()))
        self.pause.pack(side="left", padx=scaled(6))
        self.stop = IconButton(actions, "cancel", "取消所选", command=self._stop_selected)
        self.stop.pack(side="left")
        self.copy = ttk.Button(actions, text="复制详情", command=self._copy_details)
        self.copy.pack(side="right")
        self.folder = ttk.Button(actions, text="打开文件夹", command=self._open_folder)
        self.folder.pack(side="right", padx=scaled(6))
        self.page = ttk.Button(actions, text="官网页面 ↗", command=self._open_page)
        self.page.pack(side="right")
        text_frame = ttk.Frame(detail, style="Card.TFrame", padding=(scaled(8), gap))
        text_frame.grid(row=1, column=0, columnspan=2, sticky="ew")
        text_frame.columnconfigure(0, weight=1)
        self.details = tk.Text(text_frame, width=1, height=3, wrap="word", font="AppBodyFont", state="disabled")
        self.details.grid(row=0, column=0, sticky="ew")
        add_scrollbars(self.details, horizontal=False)
        theme.register_themed_widget(self.details)
        bind_context_menu(self.details, "readonly")
        bind_tab_navigation(self.details)

        footer = ttk.Frame(content)
        footer.grid(row=5, column=0, sticky="ew", pady=(gap, 0))
        self.hint = ttk.Label(footer, text="关闭窗口后下载继续。清除记录不会删除文件。", style="Caption.TLabel", wraplength=scaled(294))
        self.hint.grid(row=0, column=0, sticky="w")
        footer.columnconfigure(0, weight=1)
        self.clear_selected = ttk.Button(footer, text="清除所选记录", command=lambda: self._clear_records(self._selected()))
        self.clear_selected.grid(row=0, column=1)
        self.clear_failed = ttk.Button(footer, text="清除失败记录",
                                       command=lambda: self._clear_records(self._visible_failures()))
        self.clear_failed.grid(row=0, column=2, padx=scaled(6))
        self.clear = ttk.Button(footer, text="清除已完成记录", command=lambda: self._clear_records(self._visible_completed()))
        self.clear.grid(row=0, column=3)

    def _fit_window(self, event: tk.Event) -> None:
        if event.widget is not self.window:
            return
        # 窄屏优先保留名称、状态、进度和时钟。总速度在顶部，文件大小仍可从详情查看。
        narrow = event.width < scaled(860)
        if narrow != self._narrow:
            self._narrow = narrow
            # 缩小两排操作区的横向留白，给总速度和按钮文字留足空间。
            self.total_speed.pack_configure(padx=scaled(4 if narrow else 14))
            for button in (*self.header.winfo_children(), *self.actions.winfo_children()):
                if isinstance(button, ttk.Button):
                    button.configure(padding=(scaled(5), scaled(4)) if narrow else "")
            self.tree.configure(displaycolumns=("status", "progress", "started_at") if narrow else "#all")
            if narrow and any(self.tree.column(key, "stretch") for key in ("size", "speed")):
                self.tree.column("size", stretch=False)
                self.tree.column("speed", stretch=False)
                self.tree.column("#0", stretch=True)
        # 例如 1366×768 且缩放 150% 时，优先留出能看到完整任务行的空间。
        compact = event.height < scaled(510)
        if compact == self._compact:
            return
        self._compact = compact
        if compact:
            self.selection_label.grid_remove()
        else:
            self.selection_label.grid()
        self.details.config(height=2 if compact else 3)

    def _apply_theme(self) -> None:
        style = ttk.Style(self.window)
        colors = theme.current_colors
        style.configure("Download.Treeview.Heading", padding=(scaled(8), self.heading_padding))
        self.tree.tag_configure("attention", foreground=colors["error"])
        self.tree.tag_configure("complete", foreground=colors["muted"])
        self.tree.tag_configure("active", foreground=colors["fg"])
        self.tree.tag_configure("section", font="AppStrongFont")
        self.tree.icons = tree_icons(self.tree, size=17)
        self.tree.refresh_arrows()
        theme.apply_titlebar_theme(self.window)

    def show(self, *, latest: bool = False) -> None:
        if latest:
            self.group.set("all")
            if self.query.get():
                self.query.set("")
        self.window.deiconify()
        self.window.lift()
        self.refresh()
        if latest and self.visible_ids:
            # 从主窗口查看新任务时定位最近一次提交，不展开整册的配套音频。
            target = self.queue.history[-1]
            if target["kind"] != "parse":
                target = next((s for s in self.queue.batch
                               if s["submission"] == target["submission"] and str(id(s)) in self.rows), target)
            key = str(id(target))
            while parent := self.tree.parent(key):
                key = parent
            self.tree.selection_set(key)
            self.tree.focus(key)
            self.tree.see(key)
            self._selection_changed()

    def credentials_changed(self) -> None:
        # 登录窗口无论从哪里打开，脱敏后可搜索的内容和显示的标题都可能变化。
        self.row_values.clear()
        self.refresh(refilter=True)

    def refresh(self, *, refilter: bool = False) -> None:
        states = list(self.queue.history)
        changed = self._sync_rows(states)
        # 任务入队后文件名、目录和链接不变。刷新进度只重算动态的状态分组。
        if changed or refilter:
            self.matching_ids = _matching_tasks(self.rows, self.query.get().strip())
        self._refresh_summary(states)
        self._refresh_list(changed)
        self._refresh_actions()

    def _sync_rows(self, states: list[Task]) -> bool:
        rows = {str(id(state)): state for state in states}
        removed = self.rows.keys() - rows.keys()
        if removed:
            self.tree.remove_files(removed)
            for key in removed:
                self.row_values.pop(key, None)
        # 同一册重复加入时只控制对应的一次提交，避免暂停或重试时带上历史记录。
        additions: dict[int, dict[str, ResourceInfo | None]] = {}
        for key, state in rows.items():
            if key not in self.rows:
                additions.setdefault(state["submission"], {})[key] = state["resource"]
        for files in additions.values():
            self.tree.add_files(files)
        self.rows = rows
        return bool(removed or additions)

    def _refresh_summary(self, states: list[Task]) -> None:
        counts = Counter(task_group(state) for state in states)
        counts["all"] = len(states)
        for group, (button, label) in self.filters.items():
            button.config(text=f"{label} {counts[group]}")

        batch = self.queue.batch
        cleared = self.queue.cleared_in_batch
        percent = batch_percent(batch, cleared)
        self.total_speed.config(text=f"总速度  {self.speed.measure(batch)}")
        summary = batch_status(batch, compact=self.short_screen, cleared=cleared) if batch else "暂无下载"
        if not batch and counts["attention"]:
            summary = f'{counts["attention"]} 项需处理，选择任务查看原因'
        self.summary.config(text=summary)
        self.percent.config(text=f"{int(percent)}%" if batch else "")
        self.overall.config(value=percent)

    def _refresh_list(self, changed: bool) -> None:
        self.clear_search.config(state="normal" if self.query.get() else "disabled")
        query, group = self.query.get().strip(), self.group.get()
        visible = self.matching_ids
        if group != "all":
            visible = tuple(key for key in visible if task_group(self.rows[key]) == group)
        # 搜索和 “需处理” 直接定位文件。清除筛选后恢复原来的目录和展开位置。
        flat = bool(query) or group == "attention"
        if changed or visible != self.visible_ids or flat != self.flat:
            self._arrange(visible, flat)
        self._refresh_groups(visible)
        if visible:
            self.empty.place_forget()
        else:
            text = "还没有下载任务\n选择资源，预览文件后点 “加入下载队列”。" if not self.rows else "没有匹配的任务\n试试其他分类或清空搜索。"
            self.empty.config(text=text)
            self.empty.place(relx=0.5, rely=0.5, anchor="center")

    def _refresh_groups(self, visible: tuple[str, ...]) -> None:
        # 一次通常只有几个文件在传输。折叠的分组也要更新，但只需重算含变化文件的组。
        changed = {key for key in visible if self._refresh_file(key)}
        for key, members in self.tree.members.items():
            if members and (key not in self.section_values or not changed.isdisjoint(members)):
                values = _section_progress([self.rows[leaf] for leaf in members], self.speed)
                if self.section_values.get(key) != values:
                    self.tree.item(key, values=values[:-1], tags=("section", values[-1]))
                    self.section_values[key] = values

    def _refresh_actions(self) -> None:
        active = _controllable(self.queue.batch)
        self.stop_all.config(state="normal" if active else "disabled")
        self._pause_button(self.pause_all, active, "全部")
        can_retry = not self.queue.running and bool(self._failed_downloads())
        self.retry_all.config(state="normal" if can_retry else "disabled")
        self.clear_failed.config(state="normal" if self._visible_failures() else "disabled")
        self.clear.config(state="normal" if self._visible_completed() else "disabled")
        self._selection_changed()

    def _refresh_file(self, key: str) -> bool:
        state = self.rows[key]
        tag = task_group(state)
        status = _display_status(state)
        speed = self.speed.task_speed(state)
        started = state["started_at"]
        # 按原始字节和速率比较，单行四舍五入后看起来不变时，整册的合计仍可能变化。
        snapshot = (self.flat, state["title"], tag, status, started, state["downloaded_size"], state["total_size"],
                    state["segment_index"], state["segment_count"], speed, self.speed.rates.get(id(state)))
        if self.row_values.get(key) == snapshot:
            return False
        file = state["resource"]
        title = file_label(file, state["title"]) if file and not self.flat else _task_title(state)
        values = (status, task_progress(state), f"{started:%H:%M:%S}" if started else "—", task_size(state), speed)
        self.tree.item(key, text=redact_sensitive(title), values=values, tags=(tag,))
        self.row_values[key] = snapshot
        return True

    def _arrange(self, visible: tuple[str, ...], flat: bool) -> None:
        restore = self.flat and not flat
        self.flat, self.visible_ids = flat, visible
        self.section_values.clear()
        selected = self.tree.selection()
        remaining = set(visible)
        if flat:
            self.tree.members.clear()
            self.tree.set_children("", *visible)
        else:
            self.tree.filter_files(remaining, searching=False)
            self.tree.refresh_arrows()
            remaining.update(key for key, members in self.tree.members.items() if members)
        keep = [key for key in selected if key in remaining]
        if not keep and visible:
            keep = [self.tree.get_children()[0]]
        self.tree.selection_set(keep)
        if keep and self.tree.focus() not in keep:
            self.tree.focus(keep[0])
        if restore and keep:
            # 从搜索结果返回时仍能看到选中的文件，不能把对单个文件的操作扩大到整册。
            key = self.tree.focus()
            while parent := self.tree.parent(key):
                if not self.tree.item(parent, "open"):
                    self.tree.toggle_branch(parent)
                key = parent
            self.tree.see(self.tree.focus())

    def _selected(self) -> list[Task]:
        # 同时选中上级目录和其中的文件时，每项只处理一次。
        keys = dict.fromkeys(leaf for key in self.tree.selection() for leaf in self.tree.members.get(key, (key,)))
        return [self.rows[key] for key in keys if key in self.rows]

    def _failed_downloads(self) -> list[Task]:
        return [state for state in self.queue.history if state["failed_reason"] and state["kind"] != "parse"]

    @staticmethod
    def _pause_button(button: IconButton, active: list[Task], suffix: str) -> None:
        resume = active and all(state["pause"].is_set() for state in active)
        button.set_icon("resume" if resume else "pause", ("继续" if resume else "暂停") + suffix,
                        state="normal" if active else "disabled")

    @staticmethod
    def _retry_action(states: list[Task]) -> str:
        # 同时选中下载和解析错误时，不能代用户决定要重试哪一步。
        if not states:
            return ""
        if all(state["kind"] == "parse" for state in states):
            return "preview"
        if any(state["kind"] == "parse" for state in states):
            return ""
        if any(state["finished"] and (state["failed_reason"] or state["stopped"]) for state in states):
            return "download"
        return ""

    def _selection_changed(self) -> None:
        states = self._selected()
        action = self._retry_action(states)
        retry_text = "重新预览" if action == "preview" else "重新下载"
        self.retry.config(text=retry_text, state="normal" if action and not self.queue.running else "disabled")
        self.clear_selected.config(state="normal" if any(s["finished"] for s in states) else "disabled")
        active = _controllable(states)
        self._pause_button(self.pause, active, "所选")
        self.stop.config(state="normal" if active else "disabled")
        self.folder.config(state="normal" if len(states) == 1 and states[0]["save_path"] else "disabled")
        self.page.config(state="normal" if len(states) == 1 and _official_page(states[0]) else "disabled")
        self.copy.config(state="normal" if states else "disabled")
        label = f"任务详情 · 已选 {len(states)} 项" if states else "任务详情"
        if action and self.queue.running:
            label += " · 当前下载结束后可重试"
        elif not action and len(states) > 1 and any(state["kind"] == "parse" for state in states):
            label += " · 解析失败和下载失败的任务请分开重试"
        self.selection_label.config(text=label)
        # 多选时仅预览第一项，复制操作会包含全部所选任务。
        selection = self.tree.selection()
        if states and len(selection) == 1 and selection[0] in self.tree.members:
            title = self.tree.item(selection[0], "text").strip()
            value = f"{title} · 共 {len(states)} 项\n{batch_status(states)}"
            if any(s["login_required"] for s in states):
                value += "\n点 “登录管理” 设置登录凭据，再点 “重试失败下载”。"
            elif any(s["failed_reason"] for s in states):
                value += "\n点 “需处理” 查看失败文件及原因。"
            else:
                value += "\n点箭头查看文件。选中整组时，暂停或取消会影响组内所有未完成的任务。"
        else:
            value = task_details(states[0]) if states else "选择一个任务，查看保存位置、下载状态和错误详情。"
        if value != self.details_value:
            self.details.config(state="normal")
            self.details.delete("1.0", "end")
            self.details.insert("1.0", value)
            self.details.config(state="disabled")
            self.details_value = value

    def _select_all(self, _event=None) -> str:
        self.tree.selection_set(self.tree.get_children())
        return "break"

    def _click_arrow(self, event: tk.Event) -> str | None:
        key = self.tree.identify_row(event.y)
        if key in self.tree.members and self.tree.identify_element(event.x, event.y).endswith("image"):
            self.tree.focus_set()
            self.tree.focus(key)
            self.tree.selection_set(key)
            self.tree.toggle_branch(key)
            return "break"
        return None

    def _activate(self, _event) -> str:
        key = self.tree.focus()
        if key in self.tree.members:
            self.tree.toggle_branch(key)
        else:
            self._open_folder()
        return "break"

    def _double_click(self, event: tk.Event) -> str | None:
        if self.tree.identify_region(event.x, event.y) in ("tree", "cell"):
            if self.tree.identify_element(event.x, event.y).endswith("image"):
                return "break"
            return self._activate(event)
        return None

    def _retry_selected(self) -> None:
        if runtime.exit_requested:
            return
        states = self._selected()
        action = self._retry_action(states)
        if not action or self.queue.running:
            return
        if action == "preview":
            self.retry_parse([state["download_url"] for state in states])
        else:
            self.queue.retry(states)
        self.refresh()

    def _retry_all(self) -> None:
        if runtime.exit_requested:
            return
        self.queue.retry(self._failed_downloads())
        self.refresh()

    def _toggle_pause(self, states: list[Task]) -> None:
        active = _controllable(states)
        pause_tasks(active, not all(state["pause"].is_set() for state in active))
        self.speed.reset()
        self.refresh()

    def _stop_selected(self) -> None:
        self._confirm_cancel(self._selected(), "所选")

    def _stop_all(self) -> None:
        self._confirm_cancel(self.queue.batch, "剩余")

    def _confirm_cancel(self, states: list[Task], scope: str) -> None:
        active = _controllable(states)
        if not active:
            return
        visible = set(self.visible_ids)
        hidden = sum(str(id(state)) not in visible for state in active)
        message = f"确定取消{scope}的 {len(active)} 项下载吗？"
        if hidden:
            message += f"其中有 {hidden} 项未在当前列表中显示。"
        message += "\n\n已保存的文件会保留。未完成的部分会被删除，重新下载时需要从头开始。"
        message += "\n如果只是暂时中断，请选择暂停。"
        if messagebox.askokcancel(f"取消{scope}下载", message, default="cancel", parent=self.window):
            stop_tasks(active)
            self.speed.reset()
        self.refresh()

    def _visible_failures(self) -> list[Task]:
        return [self.rows[key] for key in self.visible_ids if self.rows[key]["failed_reason"]]

    def _visible_completed(self) -> list[Task]:
        return [self.rows[key] for key in self.visible_ids if task_group(self.rows[key]) == "complete"]

    def _clear_records(self, states: list[Task]) -> None:
        count = self.queue.clear_finished(states)
        self.hint.config(text=f"已清除 {count} 条记录，文件仍保留。")
        self.refresh()
        if self.on_clear:
            self.on_clear()

    def _copy_details(self) -> None:
        value = "\n\n".join(task_details(state) for state in self._selected())
        if value:
            try:
                self.window.clipboard_clear()
                self.window.clipboard_append(value)
                self.hint.config(text="所选任务的详情已复制。")
            except tk.TclError:
                self.hint.config(text="无法写入剪贴板，请稍后重试。")

    def _open_page(self) -> None:
        states = self._selected()
        page = _official_page(states[0]) if len(states) == 1 else ""
        if not page:
            return
        try:
            if webbrowser.open_new_tab(page):
                return
        except (OSError, webbrowser.Error):
            pass
        self.hint.config(text="无法打开官网，请从任务详情中复制页面链接。")

    def _open_folder(self) -> None:
        states = self._selected()
        if len(states) != 1 or not states[0]["save_path"]:
            return
        directory = os.path.dirname(os.path.abspath(states[0]["save_path"]))
        # 尚未创建分类子目录时，打开最近的现有父目录。
        while not os.path.isdir(directory):
            parent = os.path.dirname(directory)
            if parent == directory:
                self.hint.config(text="保存位置已不可用，请查看任务详情。")
                return
            directory = parent
        try:
            if os_name == "Windows":
                os.startfile(directory)
            else:
                subprocess.Popen(["open" if os_name == "Darwin" else "xdg-open", directory])
        except OSError as error:
            print_error(RuntimeError(redact_sensitive(str(error))))
            self.hint.config(text="无法打开文件夹，请从详情中复制保存位置。")
