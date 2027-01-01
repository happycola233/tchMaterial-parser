# -*- coding: utf-8 -*-
"""预览已解析的文件，只在用户确认后把勾选结果交给下载或复制操作。"""

from collections.abc import Callable
from dataclasses import dataclass
import os
from threading import Event
import tkinter as tk
from tkinter import filedialog, ttk

from . import runtime, theme
from .file_tree import FileTree, file_label
from .media_tools import MediaTools
from .runtime import scaled
from .token_window import show_access_token_window
from .widgets import (
    PDF_NOTE_DETAILS, SearchEntry, IconButton, add_scrollbars, bind_column_resize, bind_dialog, bind_tab_navigation,
    center_window,
)
from .. import config
from ..download import transfer
from ..download.paths import download_filename, sanitize_filename
from ..formats import FILE_GROUPS
from ..models import DocumentVariant, Resolution, ResourceInfo, format_bytes
from ..network import redact_sensitive, uses_platform_credentials
from ..resolver import file_matcher

_POLICIES = (
    ("自动处理", "verify", "确认是同一份就跳过，否则改名保存"),
    ("保留两份", "rename", "给新文件加上编号"),
    ("跳过", "skip", "只要同名就不下载"),
    ("覆盖", "replace", "替换原文件前会请你确认"),
)

_MARK_HINTS = {
    **PDF_NOTE_DETAILS,
    "分段视频": "下载后会自动合成一个 MP4 文件。\n双击文件可以检查播放清单。",
}


def copyable_urls(files: list[ResourceInfo]) -> list[str]:
    """仅复制普通文件的地址，不把播放清单当成 MP4，也不复制临时授权参数。"""
    return list(dict.fromkeys(f.url for f in files if f.url and not f.stream and f.url == redact_sensitive(f.url)))


@dataclass(frozen=True)
class _SelectionSummary:
    text: str
    links: int
    segmented: int
    mapped: bool
    hidden: int
    login_hint: str


def _selection_summary(
    files: dict[str, ResourceInfo], checked: set[str], visible: list[str], *, bookmarks: bool, logged_in: bool,
) -> _SelectionSummary:
    """按实际勾选的文件版本统计。切换筛选条件不会排除已勾选但暂时隐藏的项。"""
    selected = [files[key] for key in checked]
    total = sum(file.size for file in selected)
    unknown = sum(not file.size for file in selected)
    text = f"已勾选 {len(selected)} / {len(files)} 项"
    if total:
        text += f"  ·  {format_bytes(total)}"
    if unknown:
        text += f"  ·  {unknown} 项大小未知"
    mapped = [file for file in selected if file.has_outline]
    login_hint = ""
    if not logged_in:
        if any(uses_platform_credentials(file.url) for file in selected):
            login_hint = "部分资源需登录才能下载"
        elif bookmarks and any(uses_platform_credentials(file.mapping_url) for file in mapped):
            login_hint = "添加书签可能需要登录"
    return _SelectionSummary(text, len(copyable_urls(selected)), sum(file.stream == "hls" for file in selected),
                             bool(mapped), len(checked.difference(visible)), login_hint)


def _file_group(resource: ResourceInfo | DocumentVariant) -> str:
    if resource.file_format == "pdf":
        return "PDF"
    for key, label in (("video", "视频"), ("audio", "音频"), ("slides", "演示文稿"), ("word", "Word"), ("document", "其他文档")):
        if resource.file_format in FILE_GROUPS[key]:
            return label
    return "其他"


def _file_row(file: ResourceInfo) -> tuple[str, tuple[str, ...]]:
    # 同册课件大多同名。优先展示能区分它们的章节和课时，文件详情保留完整路径。
    folder = " / ".join(sanitize_filename(p) for p in file.relative_dir[-2:]) or "保存目录"
    note = file.note or ("分段视频" if file.stream == "hls" else "—")
    values = (file.role or _file_group(file), file.description, format_bytes(file.size) if file.size else "未知",
              note, folder)
    name = file_label(file, download_filename(file))
    return "  " + redact_sensitive(name), tuple(redact_sensitive(v) for v in values)


class _MarkTip(tk.Label):
    """只解释鼠标所在的标记。留在预览窗口内，不改变列表焦点或勾选。"""

    def __init__(self, window: tk.Toplevel, tree: FileTree):
        super().__init__(window, font="AppBodyFont", justify="left", takefocus=False,
                         wraplength=scaled(350), padx=scaled(10), pady=scaled(7), borderwidth=0)
        self.tree = tree
        self.key = ""
        self.timer: str | None = None
        if "note" in tree["displaycolumns"]:
            tree.bind("<Motion>", self._move, add="+")
            for event in ("<Leave>", "<ButtonPress-1>", "<KeyPress>", "<FocusOut>", "<Unmap>", "<Destroy>"):
                tree.bind(event, self.hide, add="+")

    def _move(self, event: tk.Event) -> None:
        key = self.tree.identify_row(event.y)
        # 分组和窄屏下可见列不同，按标记列的实际位置判断，也适用于拖动列宽后的布局。
        box = self.tree.bbox(key, "note") if key in self.tree.files else ()
        if not box or not box[0] <= event.x < box[0] + box[2]:
            self.hide()
        elif key != self.key:
            self.hide()
            self.key = key
            if hint := _MARK_HINTS.get(self.tree.set(key, "note")):
                self.timer = self.after(400, self._show, hint)

    def _show(self, hint: str) -> None:
        self.timer = None
        box = self.tree.bbox(self.key, "note")
        if not box:
            return
        x, y, _, height = box
        colors = theme.current_colors
        self.configure(text=hint, bg=colors["fg"], fg=colors["paper"])
        # 让出当前行和标记列，阅读时仍能核对格式、大小，也可直接移到下一行的标记。
        gap = scaled(4)
        left = max(0, x - self.winfo_reqwidth() - gap)
        top = y + height + gap
        if top + self.winfo_reqheight() > self.tree.winfo_height() and y >= self.winfo_reqheight() + gap:
            top = y - self.winfo_reqheight() - gap
        self.place(in_=self.tree, x=left, y=top)

    def hide(self, _event=None) -> None:
        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None
        if self.key:
            self.key = ""
            self.place_forget()


class PreviewWindow:
    def __init__(
        self, parent: tk.Tk, result: Resolution, directory: str, quality: int,
        on_start: Callable[[list[ResourceInfo], str, str], bool], on_copy: Callable[[list[ResourceInfo]], bool],
    ) -> None:
        self.on_start, self.on_copy = on_start, on_copy
        available = {v.quality for file in result.files for v in file.variants if v.quality > 0}
        options = sorted(available, reverse=True)
        self.qualities = [0, *options]
        self.quality = next((n for n in options if n <= quality), options[-1]) if quality and options else 0
        self.files = {str(index): file.with_quality(self.quality) for index, file in enumerate(result.files)}
        self.checked = set(self.files)
        self.groups: dict[str, list[str]] = {"全部类型": list(self.files)}
        self.versions: dict[str, dict[str, DocumentVariant]] = {}
        # 文件格式只在对应行和详情说明。此处只保留实际未加载的页面或附件。
        self.issues = [("", message) for message in result.warnings]
        self.issues.extend((reason, page) for page, reason in result.errors.items())
        for key, file in self.files.items():
            if not file.documents:
                self.groups.setdefault(_file_group(file), []).append(key)
                continue
            # 一个附件只占一行。同一类型有多个版本时沿用解析器的优先顺序。
            for version in file.documents:
                group = _file_group(version)
                choices = self.versions.setdefault(group, {})
                if key not in choices:
                    choices[key] = version
                    self.groups.setdefault(group, []).append(key)

        window = self.window = tk.Toplevel(parent)
        window.withdraw()
        bind_dialog(window, parent)
        window.title("文件预览")
        window.bind("<Escape>", lambda event: window.destroy())
        window.bind("<<CredentialsChanged>>", lambda _: self._summary())
        width = min(scaled(1080), parent.winfo_screenwidth() - scaled(48))
        height = min(scaled(670), parent.winfo_screenheight() - scaled(80))
        window.geometry(f"{width}x{height}")
        window.minsize(min(width, scaled(700)), min(height, scaled(450)))
        self.directory = tk.StringVar(window, value=directory)
        mapped = any(f.has_outline or any(v.mapping_url for v in f.documents) for f in result.files)
        self.bookmarks = tk.BooleanVar(window, value=mapped)
        self.narrow = width < scaled(800)
        self.gap = scaled(4 if height < scaled(420) else 10)
        frame = ttk.Frame(window, padding=(scaled(18), self.gap))
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(2, weight=1)
        self._build_header(frame)
        self._build_table(frame)
        self._build_options(frame)
        theme.on_theme_applied(self._apply_theme, window)
        self._apply_theme()
        self._filter()
        center_window(window, parent, size=(width, height))
        window.deiconify()
        window.grab_set()
        self.tree.focus_set()

    def _build_header(self, parent: ttk.Frame) -> None:
        header = ttk.Frame(parent)
        header.grid(row=0, column=0, sticky="ew", pady=(0, self.gap))
        ttk.Label(header, text="选择文件", style="Title.TLabel").pack(side="left")
        if self.issues:
            ttk.Button(header, text="查看未加载项",
                       command=lambda: self._show_text("部分资源未加载", self.issues)).pack(side="right")
        self.detail = ttk.Button(header, text="文件详情", command=self._show_file,
                                 state="normal" if self.files else "disabled")
        self.detail.pack(side="right", padx=(0, scaled(6) if self.issues else 0))
        self.summary = ttk.Label(header, style="Caption.TLabel", width=1)
        self.summary.pack(side="left", fill="x", expand=True, padx=scaled(10))
        self.summary.bind("<Configure>", lambda e: self.summary.configure(wraplength=max(e.width, scaled(100))))
        self.query = tk.StringVar(header)
        self.search = SearchEntry(header, self.query, width=12 if self.narrow else 16,
                                  changed=self._filter, hint=" 搜索文件")
        self.search.pack(side="right", padx=(0, scaled(6)))

        tools = ttk.Frame(parent)
        tools.grid(row=1, column=0, sticky="ew", pady=(0, self.gap))
        labels = {"PDF": "PDF 含预览版"} if "PDF" in self.versions else {}
        self.group = ttk.Combobox(tools, state="readonly", font="AppBodyFont", width=14 if labels else 12,
                                  values=[f"{labels.get(name, name)}  {len(ids)}" for name, ids in self.groups.items()])
        self.group.current(0)
        self.group.pack(side="left")
        self.group.bind("<<ComboboxSelected>>", self._choose_group)
        self.select_all = IconButton(tools, "select_all", "全选当前",
                                     command=lambda: self._set_checked(self.visible, True))
        self.select_all.pack(side="left", padx=scaled(6))
        self.unselect = IconButton(tools, "deselect_all", "取消当前",
                                   command=lambda: self._set_checked(self.visible, False))
        self.unselect.pack(side="left")
        self.only = ttk.Button(tools, text="只选当前", command=self._select_only_visible)
        self.only.pack(side="left", padx=scaled(6))
        self.quality_box = ttk.Combobox(tools, font="AppBodyFont", width=7,
                                        values=["最佳", *(f"{n}p" for n in self.qualities[1:])],
                                        state="readonly" if len(self.qualities) > 1 else "disabled")
        self.quality_box.current(self.qualities.index(self.quality))
        if len(self.qualities) > 1:
            self.quality_box.pack(side="right")
            self.quality_box.bind("<<ComboboxSelected>>", self._change_quality)
            ttk.Label(tools, text="视频清晰度", style="Caption.TLabel").pack(side="right", padx=scaled(6))

    def _build_table(self, parent: ttk.Frame) -> None:
        table = ttk.Frame(parent)
        table.grid(row=2, column=0, sticky="nsew")
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        columns = (("type", "类型", 100), ("format", "格式", 134 if self.narrow else 168),
                   ("size", "大小", 92 if self.narrow else 100), ("note", "标记", 102 if self.narrow else 118),
                   ("location", "所属目录", 210))
        style = "Compact.Preview.Treeview" if self.narrow else "Preview.Treeview"
        self.tree = tree = FileTree(table, self.files, columns=[c[0] for c in columns], style=style,
                                    selectmode="extended", height=6)
        tree.heading("#0", text="文件", anchor="w")
        tree.column("#0", width=scaled(230), minwidth=scaled(230))
        for key, label, width in columns:
            tree.heading(key, text=label, anchor="w")
            tree.column(key, width=scaled(width), minwidth=scaled(68), stretch=False)
        tree.grid(row=0, column=0, sticky="nsew")
        tree.populate(_file_row, narrow=self.narrow)
        self.mark_tip = _MarkTip(self.window, tree)
        add_scrollbars(tree, on_scroll=self.mark_tip.hide)
        tree.bind("<ButtonPress-1>", self._click, add="+")
        bind_column_resize(tree)
        tree.bind("<Double-Button-1>", self._double_click)
        tree.bind("<space>", self._toggle_selection)
        tree.bind("<Return>", self._enter)
        tree.bind("<<TreeviewSelect>>", self._update_detail)
        self.empty = ttk.Label(table, text="没有匹配的文件" if self.files else "没有可供选择的文件", style="TableEmpty.TLabel")

    def _build_options(self, parent: ttk.Frame) -> None:
        self.media: MediaTools | None = None
        self.media_parent = parent
        location = ttk.Frame(parent)
        location.grid(row=4, column=0, sticky="ew", pady=self.gap)
        location.columnconfigure(1, weight=1)
        ttk.Label(location, text="保存到").grid(row=0, column=0)
        ttk.Entry(location, textvariable=self.directory, state="readonly", width=1, font="AppBodyFont").grid(
            row=0, column=1, sticky="ew", padx=scaled(8),
        )
        self.choose = ttk.Button(location, text="选择文件夹…", command=self._choose_directory)
        self.choose.grid(row=0, column=2)

        options = ttk.Frame(parent)
        options.grid(row=5, column=0, sticky="ew")
        ttk.Label(options, text="遇到同名文件").pack(side="left")
        self.policy = ttk.Combobox(options, state="readonly", values=[p[0] for p in _POLICIES],
                                   width=9, font="AppBodyFont")
        self.policy.current(0)
        self.policy.pack(side="left", padx=scaled(8))
        self.bookmark_box = ttk.Checkbutton(options, text="添加 PDF 书签", variable=self.bookmarks,
                                            command=self._summary,
                                            state="normal" if self.bookmarks.get() else "disabled")
        policy_note = ttk.Label(options, text=_POLICIES[0][2], style="Caption.TLabel")
        policy_note.pack(side="left")
        self.policy.bind("<<ComboboxSelected>>",
                         lambda _: policy_note.configure(text=_POLICIES[self.policy.current()][2]))

        actions = ttk.Frame(parent)
        actions.grid(row=6, column=0, sticky="ew", pady=(self.gap, 0))
        self.start = ttk.Button(actions, text="加入下载队列", style=theme.ACCENT_BUTTON_STYLE, command=self._start)
        self.start.pack(side="right")
        self.copy = ttk.Button(actions, text="复制直链", command=self._copy)
        self.copy.pack(side="right", padx=scaled(8))
        self.cancel = IconButton(actions, "cancel", "取消", command=self.window.destroy)
        self.cancel.pack(side="right")
        self.login = ttk.Button(actions, text="登录管理", command=lambda: show_access_token_window(parent=self.window))
        self.hint = ttk.Label(actions, style="Caption.TLabel")
        self.hint.pack(side="left")

    def _apply_theme(self) -> None:
        self.mark_tip.hide()
        self.tree.apply_theme(self.checked)
        theme.apply_titlebar_theme(self.window)

    def _update_detail(self, _event=None) -> None:
        ready = self.tree.focus() in self.visible
        self.detail.configure(state="normal" if ready else "disabled")

    def _choose_group(self, _event=None) -> None:
        # 指定类型时可切到平台的另一份文件。清空搜索、查看全部时保留已选版本和勾选。
        group = list(self.groups)[self.group.current()]
        for key, version in self.versions.get(group, {}).items():
            self._update_file(key, self.files[key].with_document(version))
        self._filter()

    def _filter(self, *_) -> None:
        self.mark_tip.hide()
        group = list(self.groups.values())[self.group.current()]
        query = self.query.get().strip()
        if query:
            matches = file_matcher(query)
            self.visible = [key for key in group if matches(self.files[key])]
        else:
            self.visible = group
        self.tree.show_results(self.visible, searching=bool(query))
        self._update_detail()
        if self.visible:
            self.empty.place_forget()
        else:
            self.empty.place(relx=0.5, rely=0.6, anchor="center")
        self._summary()

    def _media_ready(self, segmented: int) -> bool:
        if segmented and self.media is None:
            self.media = MediaTools(self.media_parent, changed=self._summary, omit=self._omit_segmented)
        if self.media is None:
            return True
        if segmented and not self.media.ready:
            self.media.allow_omit(segmented < len(self.checked))
            self.media.grid(row=3, column=0, sticky="ew", pady=(self.gap, 0))
            return False
        self.media.grid_remove()
        return True

    def _summary(self) -> None:
        self.tree.refresh_groups(self.checked)
        info = _selection_summary(self.files, self.checked, self.visible, bookmarks=self.bookmarks.get(),
                                  logged_in=bool(config.current_credentials().mac_key))
        self.summary.config(text=info.text)
        if info.mapped:
            self.bookmark_box.pack(side="right")
        else:
            self.bookmark_box.pack_forget()
        if info.login_hint:
            self.login.pack(side="left", before=self.hint, padx=(0, scaled(8)))
        else:
            self.login.pack_forget()
        ready = self._media_ready(info.segmented)
        query = self.query.get().strip()
        if info.hidden:
            target = "筛选外" if query else "其他类型"
            hint = f"还选中了{target}的 {info.hidden} 项"
        elif self.checked and not info.links:
            hint = "分段视频或临时链接不可复制"
        elif info.segmented and ready:
            hint = "分段视频将自动合成 MP4"
        else:
            hint = info.login_hint or "点方框或按空格勾选，双击文件看详情"
        self.hint.config(text=hint)
        enabled = self.checked and self.visible and ready
        self.start.config(text=f"加入下载队列（{len(self.checked)}）", state="normal" if enabled else "disabled")
        self.copy.config(text=f"复制直链（{info.links}）" if info.links else "复制直链",
                         state="normal" if info.links and self.visible else "disabled")
        self.select_all.config(state="disabled" if self.checked.issuperset(self.visible) else "normal")
        self.unselect.config(state="disabled" if self.checked.isdisjoint(self.visible) else "normal")
        filtered = self.group.current() or query
        self.only.config(state="normal" if self.visible and filtered else "disabled")

    def _omit_segmented(self) -> None:
        self._set_checked([key for key in self.checked if self.files[key].stream == "hls"], False)

    def _set_checked(self, keys, checked: bool) -> None:
        changed = set(keys) - self.checked if checked else self.checked.intersection(keys)
        self.checked.symmetric_difference_update(changed)
        for key in changed:
            self.tree.paint_file(key, self.checked)
        self._summary()

    def _select_only_visible(self) -> None:
        self._set_checked(self.checked.difference(self.visible), False)
        self._set_checked(self.visible, True)

    def _click(self, event: tk.Event) -> str | None:
        key = self.tree.identify_row(event.y)
        if not key or self.tree.identify_region(event.x, event.y) not in ("tree", "cell"):
            return None
        # 文件行交给 Treeview 定位和多选。只有左侧方框改变下载清单。
        checkbox = self.tree.on_checkbox(key, event.x)
        if not checkbox and key not in self.tree.members:
            return None
        self.tree.focus_set()
        self.tree.focus(key)
        self.tree.selection_set(key)
        if checkbox:
            self._toggle_selection()
        else:
            self.tree.toggle_branch(key)
        return "break"

    def _double_click(self, event: tk.Event) -> str | None:
        key = self.tree.identify_row(event.y)
        if not key or self.tree.identify_region(event.x, event.y) not in ("tree", "cell"):
            return None
        # 双击方框时，第一次按下已经切换过一次。
        if key in self.files and not self.tree.on_checkbox(key, event.x):
            self._show_file()
        return "break"

    def _enter(self, _event) -> str:
        key = self.tree.focus()
        if key in self.tree.members:
            self.tree.toggle_branch(key)
        else:
            self._show_file()
        return "break"

    def _toggle_selection(self, _event=None) -> str:
        keys = {leaf for key in self.tree.selection() for leaf in self.tree.members.get(key, (key,))}
        keys.intersection_update(self.visible)
        self._set_checked(keys, not self.checked.issuperset(keys))
        return "break"

    def _choose_directory(self) -> None:
        directory = filedialog.askdirectory(parent=self.window, title="选择下载文件夹", initialdir=self.directory.get())
        if directory:
            self.directory.set(os.path.normpath(directory))

    def _selected(self) -> list[ResourceInfo]:
        return [file for key, file in self.files.items() if key in self.checked]

    def _start(self) -> None:
        if self.start.instate(["disabled"]):
            return
        files = self._selected()
        if not self.directory.get():
            self._choose_directory()
        if not self.bookmarks.get():
            files = [f._replace(mapping_url="", chapters=[]) if f.file_format == "pdf" else f for f in files]
        directory = self.directory.get()
        if files and directory and self.on_start(files, directory, _POLICIES[self.policy.current()][1]):
            self.window.destroy()

    def _copy(self) -> None:
        if self.copy.instate(["disabled"]):
            return
        files = self._selected()
        if self.on_copy(files):
            copied = len(copyable_urls(files))
            skipped = len(files) - copied
            self.hint.config(text=f"已复制 {copied} 个直链" + (f"，跳过 {skipped} 项" if skipped else ""))

    def _change_quality(self, _event=None) -> None:
        value = self.qualities[self.quality_box.current()]
        if value == self.quality:
            return
        self.quality = value
        # 包括筛选后隐藏的行。只更新内容，保留行标识、勾选、焦点与滚动位置。
        for key, file in self.files.items():
            self._update_file(key, file.with_quality(value))
        self._summary()

    def _update_file(self, key: str, updated: ResourceInfo) -> None:
        if updated != self.files[key]:
            self.files[key] = updated
            text, values = _file_row(updated)
            self.tree.item(key, text=text, values=values)

    def _show_file(self) -> None:
        # 小屏和超长文件名下仍可查看明细。重名处理由开始下载时的实际文件状态决定。
        if not self.visible:
            return
        file = self.files.get(self.tree.focus())
        if not file:
            return
        size = format_bytes(file.size) if file.size else "大小未知"
        directory = self.directory.get() or "待选择的文件夹"
        folder = os.path.join(directory, *(sanitize_filename(p) for p in file.relative_dir))
        sections = [(download_filename(file), f"{file.role or _file_group(file)}  ·  {file.description}  ·  {size}")]
        if file.note:
            sections.append((file.note, PDF_NOTE_DETAILS.get(file.note, "")))
        if file.other_origins and (paths := file.section_paths):
            sections.append(("所属目录", "\n".join(paths)))
        if file.file_format == "pdf" and file.is_textbook:
            if not file.has_outline:
                message = "未找到这一版的章节页码，将保存原 PDF。"
            elif self.bookmarks.get():
                message = "下载时会读取这一版的章节页码。读不到页码时，将保留原 PDF 并在下载管理中说明原因。"
            else:
                message = "已取消添加书签，将保存原 PDF。"
            sections.append(("PDF 书签", message))
        if file.stream == "hls":
            sections.append(("分段视频", "此视频将分段下载，再由视频合并组件（FFmpeg）合成一个 MP4，临时文件会自动清理。"
                             "可先检查播放清单，分段是否可用需在下载时确认。"))
        sections.append(("保存文件夹", folder))
        self._show_text("文件详情", sections, file)

    def _show_text(self, title: str, sections: list[tuple[str, str]], file: ResourceInfo | None = None) -> None:
        self.mark_tip.hide()
        dialog = tk.Toplevel(self.window)
        dialog.title(title)
        bind_dialog(dialog, self.window)
        dialog.bind("<Escape>", lambda event: dialog.destroy())
        frame = ttk.Frame(dialog, padding=scaled(14))
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        actions = ttk.Frame(frame)
        actions.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(scaled(8), 0))
        ttk.Button(actions, text="关闭", command=dialog.destroy).pack(side="right")
        text = tk.Text(frame, wrap="char", width=56, height=11, font="AppBodyFont", padx=scaled(8), pady=scaled(8))
        text.grid(row=0, column=0, sticky="nsew")
        text.tag_configure("heading", font="AppStrongFont", spacing3=scaled(3))
        for index, (heading, body) in enumerate(sections):
            if index:
                text.insert("end", "\n\n")
            if heading:
                text.insert("end", redact_sensitive(heading), "heading")
                if body:
                    text.insert("end", "\n")
            if body:
                text.insert("end", redact_sensitive(body))
        text.config(state="disabled")
        add_scrollbars(text, horizontal=False)
        theme.register_themed_widget(text)
        bind_tab_navigation(text)
        if file and file.stream == "hls":
            self._playlist_button(actions, text, file)
        center_window(dialog, self.window)
        theme.apply_titlebar_theme(dialog)
        dialog.grab_set()
        # grab 只约束鼠标，键盘焦点若还在文件列表，按 Esc 会连预览一起关掉。
        text.focus_set()

    @staticmethod
    def _playlist_button(actions: ttk.Frame, text: tk.Text, file: ResourceInfo) -> None:
        cancel = Event()
        actions.bind("<Destroy>", lambda _: cancel.set())

        def report(message: str):
            if cancel.is_set():
                return
            text.configure(state="normal")
            text.insert("end", "\n\n" + message)
            text.see("end")
            text.configure(state="disabled")
            button.configure(text="重新检查", state="normal")

        def check():
            try:
                result = transfer.check_playlist(file, cancel)
            except transfer.DownloadStopped:
                return
            runtime.ui_call(report, result.message)

        def start():
            button.configure(text="正在检查…", state="disabled")
            runtime.thread_it(check)

        button = ttk.Button(actions, text="检查播放清单", command=start)
        button.pack(side="left")
