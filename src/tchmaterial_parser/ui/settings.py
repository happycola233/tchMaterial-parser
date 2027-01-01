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
from ..config import save_config
from ..platform_utils import resource_path


def show_settings(directory: str, check_updates: bool, on_save: Callable[[str, bool], None]) -> None:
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
