# -*- coding: utf-8 -*-
"""检查更新窗口。所有网络和文件操作在后台执行。"""

from pathlib import Path
from threading import Event, Thread
import time
import tkinter as tk
from tkinter import filedialog, ttk
import webbrowser

from . import runtime
from .runtime import scaled
from .theme import ACCENT_BUTTON_STYLE, apply_titlebar_theme
from .widgets import IconButton, bind_dialog, center_window
from .. import __version__, updates

_window: "_UpdateWindow | None" = None
_automatic: Event | None = None


def show_updates(parent: tk.Toplevel | None = None) -> None:
    """手动检查或回到当前的下载进度窗口。"""
    global _window, _automatic
    if _automatic:
        _automatic.set()
        _automatic = None
    if _window:
        _window.show(parent)
    else:
        _window = _UpdateWindow(parent)
        _window.check()


def check_in_background() -> None:
    """主界面仅在用户开启启动检查后调用。无更新或网络错误时不打扰用户。"""
    global _automatic
    if _window or _automatic or runtime.app_closing:
        return
    _automatic = cancel = Event()

    def finished(release: updates.Release | None) -> None:
        global _automatic, _window
        if cancel is not _automatic:
            return
        # 启动检查可能在用户编辑设置时返回，等模态窗口关闭再展示结果。
        if release and not runtime.app_closing and runtime.has_grab():
            runtime.root.after(200, finished, release)
            return
        _automatic = None
        if release and not _window and not runtime.app_closing:
            _window = _UpdateWindow()
            _window.display(release)

    def worker() -> None:
        try:
            release = updates.check_for_updates(cancel)
            runtime.ui_call(finished, release if release.newer else None)
        except updates.UpdateError:
            runtime.ui_call(finished, None)

    runtime.thread_it(worker)


class _UpdateWindow:
    def __init__(self, parent: tk.Toplevel | None = None):
        self.release: updates.Release | None = None
        self.cancel: Event | None = None
        window = self.window = tk.Toplevel(parent or runtime.root)
        window.withdraw()
        window.title("检查更新")
        window.resizable(False, False)
        window.bind("<Escape>", lambda event: window.destroy())
        window.bind("<Destroy>", self._destroyed, add="+")
        frame = ttk.Frame(window, padding=scaled(22))
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=f"当前版本  {__version__}", style="Caption.TLabel").pack(anchor="w")
        self.title = ttk.Label(frame, text="正在检查更新", style="Title.TLabel")
        self.title.pack(anchor="w", pady=(scaled(3), scaled(6)))
        self.detail = ttk.Label(frame, wraplength=scaled(450), justify="left", text="正在获取最新正式版信息…")
        self.detail.pack(anchor="w")
        self.bar = ttk.Progressbar(frame, length=scaled(450))
        self.bar.pack(fill="x", pady=scaled(12))
        ttk.Label(
            frame, style="Caption.TLabel", wraplength=scaled(450), justify="left",
            text="下载后会自动检查文件是否完整，当前版本不会被替换。"
                 "如果使用 WinGet 或 AUR 安装，建议通过原渠道更新。",
        ).pack(anchor="w")
        actions = ttk.Frame(frame)
        actions.pack(fill="x", pady=(scaled(18), 0))
        ttk.Button(actions, text="项目发布页 ↗", command=self._open_page).pack(side="left")
        self.download = ttk.Button(actions, text="下载更新包…", style=ACCENT_BUTTON_STYLE, command=self._download)
        self.download.pack(side="right")
        self.check_button = IconButton(actions, "refresh", "重新检查", command=self.check)
        self.check_button.pack(side="right", padx=scaled(8))
        window.update_idletasks()
        center_window(window, parent or runtime.root, size=(window.winfo_reqwidth(), window.winfo_reqheight()))
        apply_titlebar_theme(window)
        self.show(parent)

    def show(self, parent: tk.Toplevel | None) -> None:
        window = self.window
        # 手动检查时设置窗口仍持有输入。即使复用启动检查的窗口，关闭后也要回到设置。
        if parent and parent.grab_status() == "local":
            bind_dialog(window, parent)
        elif not parent:
            window.transient(runtime.root)
        window.deiconify()
        window.lift()
        if parent:
            window.grab_set()
            self.check_button.focus_set()

    def _destroyed(self, event) -> None:
        global _window
        if event.widget is self.window:
            if self.cancel:
                self.cancel.set()
                self.cancel = None
            _window = None

    def _open_page(self) -> None:
        try:
            if webbrowser.open_new_tab(updates.RELEASES_URL):
                return
        except (OSError, webbrowser.Error):
            pass
        self.detail.config(text=f"请在浏览器中打开 {updates.RELEASES_URL}")

    def display(self, release: updates.Release) -> None:
        self.release = release
        if release.newer:
            self.title.config(text=f"发现新版本 {release.tag}")
            self.detail.config(text=release.notice or f"{release.filename}  ·  {release.size / 1048576:.1f} MiB")
        else:
            self.title.config(text="当前没有更新")
            self.detail.config(text=f"最新正式版为 {release.tag}。")
        self.download.config(state="normal" if release.can_download else "disabled")

    def check(self) -> None:
        self.release = None
        self.title.config(text="正在检查更新")
        self.detail.config(text="正在获取最新正式版信息…")
        self._start()

    def _download(self) -> None:
        if not self.release or not self.release.can_download or self.cancel:
            return
        directory = filedialog.askdirectory(parent=self.window, title="选择更新包的保存文件夹", mustexist=True)
        if directory:
            self.title.config(text="正在下载更新包")
            self.detail.config(text="正在确认发布信息…")
            self._start(Path(directory))

    def _stop(self) -> None:
        if self.cancel:
            self.cancel.set()
            self.check_button.config(state="disabled")
            self.detail.config(text="正在取消，请等待当前网络请求结束…")

    def _start(self, directory: Path | None = None) -> None:
        self.cancel = cancel = Event()
        release = self.release
        self.download.config(state="disabled")
        self.check_button.set_icon("cancel", "取消", command=self._stop, state="normal")
        self.bar.config(value=0)
        last_tick = 0.0

        def draw(received: int, size: int) -> None:
            if self.cancel is cancel and not cancel.is_set():
                self.bar.config(value=100 * received / size)
                text = "正在核对 SHA-256 摘要…" if received == size else f"已下载 {received / 1048576:.1f} / {size / 1048576:.1f} MiB"
                self.detail.config(text=text)

        def progress(received: int, size: int) -> None:
            nonlocal last_tick
            now = time.monotonic()
            if now - last_tick >= 0.1 or received == size:
                last_tick = now
                runtime.ui_call(draw, received, size)

        def finish(result: updates.Release | Path | str) -> None:
            if self.cancel is not cancel:
                return
            self.cancel = None
            self.check_button.set_icon("refresh", "重新检查", command=self.check, state="normal")
            if isinstance(result, Path):
                self.bar.config(value=100)
                self.title.config(text="下载完成，文件校验通过")
                if result.suffix == ".zip":
                    instruction = "解压下载的 ZIP 文件，打开新版应用。"
                elif result.suffix == ".exe":
                    instruction = "双击下载的 .exe 文件运行新版。"
                else:
                    instruction = "给下载的文件添加执行权限，再运行新版。"
                self.detail.config(text=f"已保存至 {result}\n退出当前程序后，{instruction}")
            elif cancel.is_set() or isinstance(result, str):
                self.bar.config(value=0)
                self.title.config(text="已取消" if cancel.is_set() else "下载失败" if directory else "检查失败")
                self.detail.config(text="可以稍后重试。" if cancel.is_set() else result)
                if release and release.can_download:
                    self.download.config(state="normal")
            else:
                self.display(result)

        def worker() -> None:
            try:
                if directory and release:
                    result = updates.download_update(release, directory, cancel, progress)
                else:
                    result = updates.check_for_updates(cancel)
            except updates.UpdateError as error:
                result = str(error)
            except FileExistsError:
                result = "文件夹中已有同名文件，请选择其他位置。"
            except Exception:
                result = "请检查保存位置、可用空间和写入权限。" if directory else "请检查网络连接后重试。"
            runtime.ui_call(finish, result)

        # 退出主界面时等待文件清理完毕，避免未完成的更新包占用下次下载的位置。
        if directory:
            Thread(target=worker, daemon=False).start()
        else:
            runtime.thread_it(worker)
