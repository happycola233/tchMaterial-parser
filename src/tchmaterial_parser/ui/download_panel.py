# -*- coding: utf-8 -*-
"""主窗口的选择栏。这里只协调解析、预览和任务窗口，不执行网络或文件传输。"""

from collections.abc import Callable
from functools import partial
from pathlib import Path
from threading import Event
import time
import tkinter as tk
from tkinter import messagebox, ttk

from . import runtime, theme
from .download_manager import BatchSpeed, DownloadManager, batch_status
from .preview import PreviewWindow, copyable_urls
from .runtime import scaled
from .selection import Selection, edit_links
from .token_window import show_access_token_window
from .widgets import IconButton
from .. import api, config, resolver
from ..download.manager import DownloadQueue, Task, stop_tasks
from ..download.paths import plan_downloads
from ..models import Resolution, ResourceInfo


class DownloadPanel(ttk.Frame):
    def __init__(self, parent: tk.Widget, selection: Selection, directory: str):
        super().__init__(parent, padding=(scaled(20), scaled(12)), style="Paper.TFrame")
        self.selection, self.directory = selection, directory
        self.queue = DownloadQueue()
        self.speed = BatchSpeed()
        self.manager: DownloadManager | None = None
        self.cancel: Event | None = None
        self.last_batch = None
        self.new_tasks = False
        self.notice_until = 0.0
        self.on_queue_changed: Callable[[int, int], None] | None = None
        self.cancel_text = "取消解析"
        self.audio = tk.BooleanVar(self, value=True)
        self.columnconfigure(2, weight=1)
        self.selected = ttk.Button(self, command=lambda: edit_links(runtime.root, selection, append=False))
        self.selected.grid(row=0, column=0)
        self.clear = IconButton(self, "clear", "清空", command=self._clear)
        self.clear.grid(row=0, column=1, padx=(scaled(7), scaled(8)))
        info = ttk.Frame(self, style="Paper.TFrame")
        info.grid(row=0, column=2, sticky="ew")
        info.columnconfigure(1, weight=1)
        self.status = ttk.Label(info, style="PaperCaption.TLabel", width=1)
        self.status.grid(row=0, column=1, sticky="ew")
        self.status.bind("<Configure>", lambda e: self.status.config(wraplength=max(1, e.width - scaled(4))))
        self.action_command = None
        self.action = ttk.Button(info, command=lambda: self.action_command())
        self.action.grid(row=0, column=0, padx=(0, scaled(8)))
        self.action.grid_remove()
        self.include_audio = ttk.Checkbutton(self, text="配套音频", variable=self.audio, style="Paper.TCheckbutton")
        self.include_audio.grid(row=0, column=3, padx=scaled(10))
        self.next = IconButton(self, "cancel", self.cancel_text, command=self._next, style=theme.ACCENT_BUTTON_STYLE)
        # 预留取消图标的宽度，切换到 “预览文件” 时保持按钮位置不变。
        self.columnconfigure(4, minsize=self.next.winfo_reqwidth())
        self.next.grid(row=0, column=4, sticky="ew")
        self.refresh_selection()
        self.credentials_changed()
        self.after(250, self._monitor)

    @property
    def active(self) -> bool:
        return self.queue.running or self.cancel is not None

    def refresh_selection(self):
        count = len(self.selection.items)
        self.selected.configure(text=f"已选 {count} 项", state="normal" if count else "disabled")
        self.clear.set_icon("clear" if count else "undo", "清空" if count else "撤销",
                            state="normal" if count or self.selection.can_undo else "disabled")
        if self.cancel is not None:
            self.next.set_icon("cancel", self.cancel_text, state="normal")
        else:
            self.next.set_icon(None, "预览文件", state="normal" if count else "disabled")

    def _notice(self, text: str, action: str = "", command: Callable | None = None, *, hold: bool = False):
        self.notice_until = time.monotonic() + 2.5 if hold else 0.0
        if self.status["text"] != text:
            self.status.configure(text=text)
        if command == self.action_command and self.action["text"] == action:
            return
        self.action_command = command
        if command:
            self.action.configure(text=action)
            self.action.grid()
        else:
            self.action.configure(text="")
            self.action.grid_remove()

    def _login_hint(self):
        hint = "登录信息需要更新" if config.can_clear_credentials() else "公开资源可直接下载，部分资源需登录。"
        self._notice(hint, "登录管理", show_access_token_window)

    def credentials_changed(self, _event=None):
        configured = bool(config.current_credentials().mac_key)
        retry = [s for s in self.queue.history if s["login_required"] and s["failed_reason"]]
        if configured and retry:
            # 凭据已更新，但是否有效需要等用户重试才知道。保留失败记录和原始技术详情。
            for task in retry:
                task.update(login_required=False, failed_reason="上次下载需要登录。登录信息已更新，请点 “重新下载”。")
            self._refresh_tasks()
        if self.cancel is not None:
            return
        if not configured:
            self._login_hint()
        elif retry:
            self._notice("登录信息已更新，请重试失败项", "查看任务", self._show_failures, hold=True)
        else:
            self._notice("已设置登录凭据")

    def _clear(self):
        if self.selection.items:
            self.selection.replace({})
        else:
            self.selection.undo()

    def _next(self):
        if self.cancel is not None:
            self.cancel.set()
            self.status.config(text="正在取消…")
        else:
            self.resolve()

    def show_manager(self, *, latest: bool = False):
        if self.manager is None:
            self.manager = DownloadManager(runtime.root, self.queue, self.resolve, speed=self.speed,
                                           on_clear=self._records_cleared)
        self.manager.show(latest=latest or self.new_tasks)
        self.new_tasks = False

    def _show_failures(self):
        self.show_manager()
        self.manager.query.set("")
        self.manager.group.set("attention")
        self.manager.refresh()

    def stop(self) -> None:
        if self.cancel is not None:
            self.cancel.set()
        stop_tasks(self.queue.batch)

    def _refresh_badge(self):
        remaining = [task for task in self.queue.batch if not task["finished"]]
        if self.on_queue_changed:
            failed = sum(bool(s["failed_reason"]) for s in self.queue.history)
            self.on_queue_changed(len(remaining), failed)
        return remaining

    def _refresh_tasks(self):
        if self.manager and self.manager.window.winfo_viewable():
            self.manager.refresh()
        return self._refresh_badge()

    def _records_cleared(self):
        # 清除时队列可能早已空闲，不等下一轮下载才收起旧的失败或登录提示。
        self.notice_until = 0.0
        self._report_queue(self._refresh_badge(), self.queue.running)

    def _monitor(self):
        # 结果保留在管理窗口，不弹出批量错误或完成提示。
        if runtime.app_closing:
            return
        running = self.queue.running
        if self.queue.batch and (running or self.queue.batch is not self.last_batch):
            self._report_queue(self._refresh_tasks(), running)
        self.after(240 if running else 450, self._monitor)

    def _report_queue(self, remaining: list[Task], running: bool):
        batch = self.queue.batch
        login = sum(s["login_required"] and bool(s["failed_reason"]) for s in batch)
        # 下载可以和下一次解析同时进行，后台进度不能盖掉解析、确认或取消提示。
        hold = time.monotonic() < self.notice_until and not login
        self.last_batch = None if running or hold or self.cancel else batch
        if self.cancel or hold:
            return
        if not batch:
            if any(task["failed_reason"] for task in self.queue.history):
                self._notice("还有失败项", "查看失败项", self._show_failures)
            elif not config.current_credentials().mac_key:
                self._login_hint()
            else:
                self._notice("")
            return
        speed = self.speed.measure(batch)
        if login:
            text = f"{login} 项需登录后重试"
            if remaining:
                text += f" · 剩余 {len(remaining)} 项"
            self._notice(text, "登录管理", show_access_token_window)
        elif not remaining:
            summary = batch_status(batch, cleared=self.queue.cleared_in_batch)
            if any(s["failed_reason"] for s in batch):
                self._notice(summary, "查看失败项", self._show_failures)
            else:
                self._notice(summary, "查看结果", self.show_manager)
        elif all(state["cancel"].is_set() for state in remaining):
            self._notice("正在取消下载…", "查看队列", self.show_manager)
        elif all(state["pause"].is_set() for state in remaining):
            self._notice(f"已暂停 {len(remaining)} 项", "查看队列", self.show_manager)
        else:
            self._notice(f"剩余 {len(remaining)} 项 · {speed}", "查看队列", self.show_manager)

    def resolve(self, urls: list[str] | None = None):
        if runtime.exit_requested:
            return
        if self.cancel is not None:
            return
        from_selection = urls is None
        if from_selection:
            urls = list(self.selection.items)
        if not urls:
            return
        origins = {url: row for url, row in self.selection.items.items() if row.sections}
        self.cancel_text = "取消解析"
        self.cancel = cancel = Event()
        options = resolver.Options(include_audio=self.audio.get())
        self._notice("正在解析…")
        self.refresh_selection()

        def progress(current: int, total: int):
            if self.cancel == cancel and not cancel.is_set():
                self.status.configure(text=f"正在解析 {current} / {total}")

        def worker():
            try:
                result = resolver.resolve_many(urls, options, origins=origins, cancel=cancel,
                                               progress=lambda i, n: runtime.ui_call(progress, i, n))
            except Exception as error:
                result = Resolution(errors={url: api.explain_error(error) for url in urls})
            runtime.ui_call(finish, result)

        def finish(result: Resolution):
            # 解析时用户可能在编辑链接或设置。等已有模态框关闭再展示，避免抢走键盘与焦点。
            if not cancel.is_set() and runtime.has_grab():
                self.after(100, finish, result)
                return
            self.cancel = None
            self.refresh_selection()
            if result.cancelled or cancel.is_set() or runtime.exit_requested:
                self._notice("已取消解析", hold=True)
                return
            self.queue.record_errors([*urls, *result.attempted], result.errors)
            self._refresh_tasks()
            if not result.files:
                self._notice("没有可用文件", "查看原因", self.show_manager, hold=True)
                self.show_manager(latest=True)
                return
            # 文件数只属于本次预览。主窗口可能已经改选了其他课本。
            if result.errors:
                self._notice("部分资源解析失败", "查看原因", self._show_failures)
            elif not config.current_credentials().mac_key:
                self._login_hint()
            else:
                self._notice("")
            # 记录预览的来源，真正入队后再按文件反查。下载管理中的重试独立于当前勾选。
            submitted = frozenset(urls).difference(result.errors) if from_selection else frozenset()
            PreviewWindow(runtime.root, result, self.directory, 0,
                          partial(self._start, submitted=submitted), self._copy)

        runtime.thread_it(worker)

    def _copy(self, files: list[ResourceInfo]) -> bool:
        urls = copyable_urls(files)
        # 预览是模态窗口，提示由它持有。剪贴板内容由主窗口保留，关闭预览后仍能粘贴。
        owner = self.grab_current() or runtime.root
        if not urls:
            messagebox.showinfo("没有可复制的直链", "选中的文件只有播放清单或临时授权链接。请在预览中选择下载。", parent=owner)
            return False
        try:
            runtime.root.clipboard_clear()
            runtime.root.clipboard_append("\n".join(urls))
        except tk.TclError:
            messagebox.showerror("无法复制", "剪贴板暂时不可用，请稍后重试。", parent=owner)
            return False
        skipped = len(files) - len(urls)
        note = f"，跳过 {skipped} 项" if skipped else ""
        self._notice(f"已复制 {len(urls)} 个直链{note}", hold=True)
        return True

    def _start(self, files: list[ResourceInfo], directory: str, existing: str, *,
               submitted: frozenset[str] = frozenset()) -> bool:
        if runtime.exit_requested or self.cancel is not None:
            return False
        self.cancel_text = "取消准备"
        self.cancel = cancel = Event()
        self._notice("正在核对保存位置…")
        self.refresh_selection()
        batch = self.queue.batch
        queued = [(s["resource"], s["save_path"]) for s in batch if not s["finished"] and s["resource"]]

        def worker():
            try:
                folder = str(Path(directory).expanduser().resolve())
                targets = plan_downloads(files, folder, existing=existing, queued=queued)
                replace = frozenset(path for _, path in targets if existing == "replace" and Path(path).is_file())
                runtime.ui_call(finish, folder, targets, replace)
            except (ValueError, OSError, RuntimeError) as error:
                runtime.ui_call(failed, api.explain_error(error))

        def failed(reason: str):
            self.cancel = None
            self.refresh_selection()
            self._notice("未开始下载", hold=True)
            if not cancel.is_set():
                messagebox.showerror("保存位置不可用", reason, parent=runtime.root)

        def finish(folder: str, targets: list[tuple[ResourceInfo, str]], replace: frozenset[str]):
            if not cancel.is_set() and runtime.has_grab():
                self.after(100, finish, folder, targets, replace)
                return
            self.cancel = None
            self.refresh_selection()
            if cancel.is_set() or runtime.exit_requested:
                self._notice("已取消准备", hold=True)
                return
            if batch is not self.queue.batch:
                # 核对目录时可能从下载管理重试了旧任务，按最新占用情况重新分配。
                self._start(files, directory, existing, submitted=submitted)
                return
            if not targets:
                self._notice("所选文件已在下载队列中", "查看队列", self.show_manager, hold=True)
                return
            if replace and not messagebox.askokcancel(
                "确认覆盖", f"将替换 {len(replace)} 个同名文件，原有内容无法恢复。确定继续？",
                default="cancel", parent=runtime.root,
            ):
                self._notice("已取消覆盖", hold=True)
                return
            self.directory = folder
            added = self.queue.start(targets, replace=replace)
            if added and submitted:
                # “只选当前” 可能排除整册，核对目录时也可能发现重复任务或新勾选。
                # 手动添加的选册链接展开后，page_url 是课时页，最外层才是原来的选册链接。
                pages = {file.page_url for file, _ in targets}
                pages.update(file.sections[0].key for file, _ in targets
                             if file.sections and file.sections[0].kind == "course")
                queued_pages = submitted.intersection(pages)
                self.selection.replace({
                    url: item for url, item in self.selection.items.items() if url not in queued_pages
                })
            self.new_tasks = True
            self.last_batch = None
            self._refresh_tasks()
            skipped = sum(task["skipped"] for task in added)
            text = f"已加入下载队列 {len(added) - skipped} 项" if skipped < len(added) else "无需下载"
            if skipped:
                text += f" · {skipped} 项已存在"
            if len(targets) < len(files):
                text += f" · {len(files) - len(targets)} 项已在队列"
            try:
                config.save_config(download_dir=folder)
            except (OSError, ValueError):
                text += " · 未能记住保存位置"
            action = "查看队列" if self.queue.running or skipped < len(added) else "查看结果"
            self._notice(text, action, self.show_manager, hold=True)

        runtime.thread_it(worker)
        return True
