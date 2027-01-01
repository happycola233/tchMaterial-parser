# -*- coding: utf-8 -*-
"""预览与设置共用的分段视频组件入口。只有用户确认安装才联网。"""

from collections.abc import Callable
from threading import Event, Thread
import time
import tkinter as tk
from tkinter import ttk
from weakref import ref

from . import runtime, theme
from .runtime import scaled
from .widgets import IconButton, show_form
from ..download import media_tool
from ..models import format_bytes


def _ui_callback(widget: tk.Misc, method: Callable) -> Callable:
    """后台线程只持有弱引用，窗口关闭后丢弃尚未处理的结果。"""
    target = ref(widget)

    def deliver(*args):
        owner = target()
        if owner is not None and owner.winfo_exists():
            method(owner, *args)

    return lambda *args: runtime.ui_call(deliver, *args)


class MediaTools(ttk.Frame):
    def __init__(self, parent, changed: Callable | None = None, omit: Callable | None = None):
        super().__init__(parent)
        self.ready = False
        self.changed = changed
        self.package = None
        self.action = ttk.Button(self, command=self._action, text="正在检查…", state="disabled")
        self.action.grid(row=0, column=2, rowspan=2)
        self.omit = ttk.Button(self, text="取消勾选分段视频", command=omit) if omit else None
        self.columnconfigure(0, weight=1)
        self.title = ttk.Label(self, text="视频合并组件（FFmpeg）", style="Heading.TLabel", width=1)
        self.title.grid(row=0, column=0, sticky="ew")
        self.detail = ttk.Label(self, style="Caption.TLabel", width=1,
                                text="自动将视频片段合成 MP4，完成后清理临时文件。")
        self.detail.grid(row=1, column=0, sticky="ew", pady=(scaled(2), 0))
        self._check()

    def allow_omit(self, mixed: bool):
        if self.omit:
            if mixed and not self.ready:
                self.omit.grid(row=0, column=1, rowspan=2, padx=scaled(6))
            else:
                self.omit.grid_remove()

    def _check(self):
        self.action.configure(text="正在检查…", state="disabled")
        report = _ui_callback(self, MediaTools._checked)

        def worker():
            try:
                found = bool(media_tool.find_ffmpeg())
                report(found, None if found else media_tool.get_package())
            except (OSError, RuntimeError):
                report(False, None)

        runtime.thread_it(worker)

    def _checked(self, ready: bool, package: media_tool.Package | None):
        self.ready, self.package = ready, package
        if ready:
            self.title.configure(text="视频合并组件（FFmpeg）")
            self.action.configure(text="已就绪", state="disabled")
        else:
            title = "需要视频合并组件（FFmpeg）" if self.omit else "可选视频合并组件（FFmpeg）"
            if not package:
                title = "请手动安装 FFmpeg 后重新检查"
            self.title.configure(text=title)
            self.action.configure(text="安装组件…" if package else "重新检查", state="normal")
        if self.changed:
            self.changed()

    def _action(self):
        if self.package:
            _Installer(self, self.package)
        else:
            self._check()


class _Installer(tk.Toplevel):
    def __init__(self, panel: MediaTools, package: media_tool.Package):
        parent = panel.winfo_toplevel()
        super().__init__(parent)
        self.withdraw()
        self.title("安装视频合并组件")
        self.panel = panel
        self.cancel: Event | None = None
        buttons = ttk.Frame(self, padding=(scaled(18), scaled(10), scaled(18), scaled(12)))
        buttons.pack(side="bottom", fill="x")
        frame = ttk.Frame(self, padding=(scaled(18), scaled(14), scaled(18), 0))
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="视频合并组件（FFmpeg）", style="Title.TLabel").pack(anchor="w")
        ttk.Label(frame, text=f"下载 {format_bytes(package.size)}  ·  安装后占用 {format_bytes(package.binary_size)}",
                  style="Heading.TLabel").pack(anchor="w", pady=scaled(7))
        ttk.Label(frame, text="将从 PyPI（files.pythonhosted.org）下载 imageio-ffmpeg，校验后保存在本应用的缓存目录。"
                              "无需管理员权限，不更改系统设置。", wraplength=scaled(370), justify="left").pack(anchor="w")
        self.bar = ttk.Progressbar(frame, maximum=100)
        self.bar.pack(fill="x", pady=scaled(10))
        self.status = ttk.Label(frame, text="每个分段视频合成一个 MP4，临时文件自动清理。",
                                style="Caption.TLabel", wraplength=scaled(370), justify="left")
        self.status.pack(anchor="w")
        self.install = ttk.Button(buttons, text="下载并安装", command=self._start, style=theme.ACCENT_BUTTON_STYLE)
        self.install.pack(side="right")
        self.stop = IconButton(buttons, "cancel", "取消", command=self._close)
        self.stop.pack(side="right", padx=scaled(8))
        self.bind("<Destroy>", self._destroyed)
        show_form(self, parent, frame, buttons, 445, 420)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Escape>", lambda _: self._close())

    def _destroyed(self, event):
        if event.widget is self and self.cancel:
            self.cancel.set()

    def _close(self):
        if not self.cancel:
            self.destroy()
            return
        self.cancel.set()
        self.status.configure(text="正在取消，请等待当前网络请求结束…")
        self.stop.configure(state="disabled")

    def _start(self):
        self.cancel = cancel = Event()
        self.install.configure(state="disabled")
        self.stop.set_icon("cancel", "取消安装")
        self.status.configure(text="正在准备下载…")
        self.bar.configure(value=0)
        draw = _ui_callback(self, _Installer._progress)
        finish = _ui_callback(self, _Installer._finish)
        last_tick = 0.0

        def progress(received, size):
            nonlocal last_tick
            now = time.monotonic()
            if now - last_tick >= 0.1 or received == size:
                last_tick = now
                draw(received, size)

        def worker():
            try:
                media_tool.install_ffmpeg(cancel, progress)
            except media_tool.MediaToolError as error:
                finish(str(error))
            except Exception:
                finish("安装失败，请检查网络和缓存目录权限后重试。")
            else:
                finish("")

        # 退出时让工作线程完成撤销和临时文件清理。
        Thread(target=worker, daemon=False).start()

    def _progress(self, received: int, size: int):
        if self.cancel and not self.cancel.is_set():
            self.bar.configure(value=received * 100 / size)
            detail = "正在校验并安装…" if received == size else f"已下载 {format_bytes(received)} / {format_bytes(size)}"
            self.status.configure(text=detail)

    def _finish(self, error: str):
        cancelled = self.cancel.is_set()
        self.cancel = None
        if not error:
            self.panel._checked(True, None)
        if error and not cancelled:
            self.install.configure(text="重试安装", state="normal")
            self.stop.set_icon("back", "返回", state="normal")
            self.status.configure(text=error)
            self.bar.configure(value=0)
        else:
            self.destroy()
