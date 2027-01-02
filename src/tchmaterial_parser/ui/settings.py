# -*- coding: utf-8 -*-
"""外观、目录与更新偏好。自动检查需要用户明确开启。"""

from collections.abc import Callable
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from . import runtime, theme
from .media_tools import MediaTools
from .runtime import scaled
from .update_window import show_updates
from .widgets import IconButton, scrollable_body, show_form
from .. import cache
from ..config import save_config
from ..models import format_bytes
from ..platform_utils import open_folder, resource_path


class CacheTools(ttk.Frame):
    labels = {"covers": "封面", "catalogs": "目录"}

    def __init__(self, parent, on_clear: Callable[[cache.Group], None] | None):
        super().__init__(parent)
        self.on_clear = on_clear
        self.columnconfigure(0, weight=1)
        ttk.Label(self, text="本地缓存", style="Heading.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Button(self, text="打开位置", command=self._open).grid(row=0, column=1, sticky="ew")
        self.details = {}
        self.buttons = {}
        for row, (group, label) in enumerate(self.labels.items(), 1):
            text = ttk.Label(self, text=f"{label}　正在统计…", width=1)
            text.grid(row=row, column=0, sticky="ew")
            button = ttk.Button(self, text=f"清除{label}…", command=lambda key=group: self._clear(key))
            button.grid(row=row, column=1, sticky="ew", pady=(scaled(4), 0))
            self.details[group], self.buttons[group] = text, button
        self.note = ttk.Label(self, style="Caption.TLabel", width=1, text="保留下载文件、核对记录、FFmpeg 和登录信息。")
        self.note.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(scaled(4), 0))
        self.bind("<Configure>", lambda event: self.note.configure(wraplength=event.width))
        self._update()

    def _open(self):
        try:
            open_folder(str(cache.directory("catalogs").absolute()))
        except FileNotFoundError:
            self.note.configure(text="还没有本地缓存，首次浏览后会自动创建文件夹。")
        except OSError:
            self.note.configure(text=f"无法打开缓存位置，请检查文件夹权限。{cache.cache_dir().absolute()}")

    def _clear(self, group: cache.Group):
        effect = ("下次浏览时会重新获取封面。" if group == "covers" else
                  "将清除电子教材、自主学习和教师备课的目录。下次浏览需要联网。")
        if not messagebox.askyesno(f"清除{self.labels[group]}缓存？",
                                   effect + "\n\n已选资源、已下载文件和下载记录都会保留。", parent=self.winfo_toplevel()):
            return
        if self.on_clear:
            self.on_clear(group)
        self.note.configure(text="正在清除…")
        self._update(group)

    def _update(self, clear: cache.Group | None = None):
        for button in self.buttons.values():
            button.configure(state="disabled")
        report = runtime.ui_callback(self, CacheTools._show)

        def worker():
            removed = cache.clear(clear) if clear else None
            report({group: cache.info(group) for group in CacheTools.labels}, removed)

        runtime.thread_it(worker)

    def _show(self, sizes: dict[str, cache.Stats], removed: cache.Stats | None):
        for group, stats in sizes.items():
            size = f"{stats.files} 个文件 · {format_bytes(stats.bytes)}" if stats.files else "暂无缓存"
            if stats.skipped or stats.failed:
                size += f"（{stats.skipped + stats.failed} 项未统计）"
            self.details[group].configure(text=f"{self.labels[group]}　{size}")
            self.buttons[group].configure(state="normal" if stats.files else "disabled")
        if removed:
            text = f"已清除 {removed.files} 个文件，释放 {format_bytes(removed.bytes)}。"
            if removed.failed or removed.skipped:
                text += f"跳过 {removed.skipped} 项，失败 {removed.failed} 项。"
            self.note.configure(text=text)


def show_settings(directory: str, check_updates: bool, on_save: Callable[[str, bool], None],
                  on_clear: Callable[[cache.Group], None] | None = None) -> None:
    window = tk.Toplevel(runtime.root)
    window.withdraw()
    window.title("设置")
    buttons = ttk.Frame(window, padding=(scaled(20), scaled(6), scaled(20), scaled(12)))
    buttons.pack(side="bottom", fill="x")
    frame = scrollable_body(window)
    frame.configure(padding=(scaled(20), scaled(12), scaled(20), 0))
    mode = tk.StringVar(window, value=theme.switched_theme)
    animations = tk.BooleanVar(window, value=runtime.animations)
    automatic = tk.BooleanVar(window, value=check_updates)
    target = tk.StringVar(window, value=directory)
    gap = scaled(5 if window.winfo_screenheight() < scaled(570) else 11)

    ttk.Label(frame, text="外观", style="Heading.TLabel").pack(anchor="w")
    row = ttk.Frame(frame)
    row.pack(fill="x", pady=gap)
    modes = (("跟随系统", "system", "last_quarter_moon"), ("浅色", "light", "sun"), ("深色", "dark", "crescent_moon"))
    for name, code, asset in modes:
        with Image.open(resource_path("assets", f"{asset}_3d.png")) as image:
            image.thumbnail((scaled(20), scaled(20)), Image.Resampling.LANCZOS)
            icon = ImageTk.PhotoImage(image)
        radio = ttk.Radiobutton(row, text=" " + name, image=icon, compound="left", variable=mode, value=code)
        radio.icon = icon
        radio.pack(side="left", padx=(0, scaled(16)))
    ttk.Checkbutton(frame, text="显示界面动画", variable=animations, style=theme.SWITCH_STYLE).pack(anchor="w")
    ttk.Separator(frame).pack(fill="x", pady=gap)
    ttk.Label(frame, text="默认保存位置", style="Heading.TLabel").pack(anchor="w")

    def choose():
        folder = filedialog.askdirectory(title="选择默认保存位置", initialdir=target.get() or str(Path.home()), parent=window)
        if folder:
            target.set(folder)

    path = ttk.Frame(frame)
    path.pack(fill="x", pady=gap)
    ttk.Button(path, text="选择文件夹", command=choose).pack(side="right", padx=(scaled(8), 0))
    ttk.Entry(path, state="readonly", textvariable=target, font="AppBodyFont").pack(fill="x", expand=True)
    ttk.Separator(frame).pack(fill="x", pady=gap)
    MediaTools(frame).pack(fill="x")
    ttk.Separator(frame).pack(fill="x", pady=gap)
    CacheTools(frame, on_clear).pack(fill="x")
    ttk.Separator(frame).pack(fill="x", pady=gap)
    row = ttk.Frame(frame)
    row.pack(fill="x")
    ttk.Checkbutton(row, text="启动时检查更新", variable=automatic, style=theme.SWITCH_STYLE).pack(side="left")

    ttk.Button(row, text="检查更新", command=lambda: show_updates(window)).pack(side="right")
    ttk.Label(frame, text="仅检查 GitHub 正式版，不会自动下载。", style="Caption.TLabel").pack(anchor="w", pady=gap)

    def save():
        try:
            save_config(theme=mode.get(), animations=str(int(animations.get())),
                        check_updates=str(int(automatic.get())), download_dir=target.get())
        except (OSError, ValueError):
            messagebox.showerror("无法保存设置", "请确认本机设置位置可写，然后再试。", parent=window)
            return
        runtime.animations = animations.get()
        selected = mode.get()
        on_save(target.get(), automatic.get())
        window.destroy()
        theme.apply_theme(selected)

    ttk.Button(buttons, text="保存", style=theme.ACCENT_BUTTON_STYLE, command=save).pack(side="right")
    IconButton(buttons, "cancel", "取消", command=window.destroy).pack(side="right", padx=scaled(8))
    show_form(window, runtime.root, frame, buttons, 488, 425)
