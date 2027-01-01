# -*- coding: utf-8 -*-
"""跨目录的资源选择与手动链接编辑。选中状态只以官网页面为准。"""

from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import replace
import tkinter as tk
from tkinter import ttk

from . import theme
from .resource_tree import ResourceTree, compact_sections
from .runtime import scaled
from .widgets import IconButton, add_scrollbars, bind_context_menu, bind_tab_navigation, show_dialog
from ..library import Entry
from ..network import page_link


class Selection:
    def __init__(self, changed: Callable[[], None]):
        self.items: dict[str, Entry] = {}
        self.course_counts: Counter[str] = Counter()
        self.changed = changed
        self._previous: dict[str, Entry] | None = None

    @property
    def can_undo(self) -> bool:
        return self._previous is not None

    def replace(self, items: dict[str, Entry]) -> None:
        if self.items != items or list(self.items) != list(items):
            self._previous, self.items = self.items, items
            self._notify()

    def undo(self) -> None:
        if self._previous is not None:
            self.items, self._previous = self._previous, None
            self._notify()

    def _notify(self):
        # 两个栏目可能有同名教材。按选册链接汇总已去重的课时，滚动书架时无需重复计数。
        self.course_counts = Counter(row.sections[0].key for row in self.items.values() if row.sections)
        self.changed()

    def toggle(self, rows: Iterable[Entry]) -> None:
        # 点击分类时，未全选就补全勾选，已全选就取消，保留其他分类的选择。
        visible = {row.url: row for row in rows}
        items = self.items.copy()
        if visible.keys() <= items.keys():
            for url in visible:
                del items[url]
        else:
            items.update(visible)
        self.replace(items)

    def edit(self, text: str, *, append: bool) -> None:
        """整段校验后再修改。编辑时保留原目录项，避免丢掉文件路径和显示标题。"""
        items = self.items.copy() if append else {}
        for number, line in enumerate(text.removeprefix("\ufeff").splitlines(), 1):
            if not line.strip():
                continue
            url = page_link(line.strip())
            if not url:
                raise ValueError(f"第 {number} 行不是平台页面链接，请检查后再试。")
            items[url] = self.items.get(url) or Entry(url, "手动添加的链接", (), url, "manual")
        if append and not text.strip():
            raise ValueError("请粘贴从官网复制的网址。")
        self.replace(items)


def edit_links(parent: tk.Tk, selection: Selection, *, append: bool, pasted: str = "") -> tk.Text:
    window = tk.Toplevel(parent)
    window.withdraw()
    window.title("添加链接" if append else "已选资源")
    container = ttk.Frame(window, padding=scaled(18))
    container.pack(fill="both", expand=True)
    heading = ttk.Label(container, text="添加链接" if append else f"已选 {len(selection.items)} 项", style="Title.TLabel")
    heading.pack(anchor="w")
    caption = ("在官网打开教材或课程，复制浏览器地址栏里的网址并粘贴到下方，每行一个。也可以粘贴平台的公开视频链接。" if append
               else "每行一个网址。可以添加或修改网址，删除整行可取消选择。点 “应用” 保存更改。")
    hint = ttk.Label(container, text=caption, style="Caption.TLabel", wraplength=scaled(495))
    hint.pack(anchor="w", pady=scaled(8))
    bar = ttk.Frame(container)
    bar.pack(side="bottom", fill="x", pady=(scaled(14), 0))
    body = ttk.Frame(container)
    text = tk.Text(body, font="AppBodyFont", wrap="none", undo=True, padx=scaled(8), pady=scaled(8), height=5, width=30)
    theme.register_themed_widget(text)
    bind_tab_navigation(text)
    bind_context_menu(text)
    body.columnconfigure(0, weight=1)
    body.rowconfigure(0, weight=1)
    text.grid(row=0, column=0, sticky="nsew")
    add_scrollbars(text)

    def show_editor():
        if not append:
            tree.pack_forget()
            edit.pack_forget()
            text.insert("1.0", "\n".join(url for url in selection.items if url in draft.items) + "\n")
            hint.configure(text=caption)
            heading.configure(text="编辑链接")
        body.pack(expand=True, fill="both")
        text.edit_reset()
        if pasted:
            text.insert("1.0", pasted)
        text.focus_set()

    height = 412
    if append:
        show_editor()
    else:
        # 复用目录的三态勾选。确认前只改副本，应用时保留原来的选择顺序。
        def refresh(_event):
            heading.configure(text=f"已选 {len(draft.items)} 项")
            tree.refresh()

        # 回调随窗口销毁，避免目录、选择副本和 Tk 图片互相持有。
        window.bind("<<SelectionChanged>>", refresh)
        draft = Selection(lambda: window.event_generate("<<SelectionChanged>>"))
        draft.items = selection.items.copy()
        tree = ResourceTree(container, draft)
        tree.pack(expand=True, fill="both")
        # 课时保留原有层级，教材按版本归组。只调整这里的显示，下载仍使用原始目录。
        paths = compact_sections(row.sections for row in draft.items.values() if row.sections)
        rows = []
        for item in draft.items.values():
            if item.sections:
                rows.append(replace(item, sections=paths[item.sections]))
            else:
                rows.append(replace(item, path=(" / ".join(item.path) or "手动添加",)))
        tree.set_rows(rows, expand=len(rows) <= 12)
        height = max(height, min(640, 164 + 37 * (len(rows) + len(tree.groups))))
        hint.configure(text="取消勾选不需要的资料，再点 “应用”。要复制或修改网址，点 “编辑链接”。")
        edit = ttk.Button(bar, text="编辑链接", command=show_editor)
        edit.pack(side="left", padx=(0, scaled(8)))
    feedback = ttk.Label(bar, style="Caption.TLabel", wraplength=scaled(265))
    feedback.pack(side="left", fill="x", expand=True)

    def apply(event=None):
        try:
            if not append and tree.winfo_manager():
                selection.replace({url: row for url, row in selection.items.items() if url in draft.items})
            else:
                selection.edit(text.get("1.0", "end-1c"), append=append)
        except ValueError as error:
            feedback.configure(text=str(error))
            return "break"
        window.destroy()
        return "break"

    ttk.Button(bar, text="添加" if append else "应用", style=theme.ACCENT_BUTTON_STYLE, command=apply).pack(side="right")
    IconButton(bar, "cancel", "取消", command=window.destroy).pack(side="right", padx=scaled(8))
    text.bind("<Control-Return>", apply)
    show_dialog(window, parent, 680, height)
    (text if append else tree.view).focus_set()
    return text
