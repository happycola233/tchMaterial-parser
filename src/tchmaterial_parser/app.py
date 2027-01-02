# -*- coding: utf-8 -*-
"""桌面入口。先显示主窗口，目录、封面和可选的更新检查各自在后台加载。"""

from pathlib import Path
import tkinter as tk
from tkinter import messagebox, ttk

from PIL import Image, ImageTk

from . import __version__, config
from .platform_utils import ctypes, os_name, resource_path
from .ui import runtime, theme
from .ui.about_window import show_about_window
from .ui.catalog_view import CatalogView, SOURCES
from .ui.download_panel import DownloadPanel
from .ui.runtime import scaled
from .ui.selection import Selection, edit_links
from .ui.settings import show_settings
from .ui.token_window import show_access_token_window
from .ui.update_window import check_in_background
from .ui.widgets import PREVIEW_SHORTCUT, NavButton, center_window


def create_root(saved: dict[str, str]) -> tk.Tk:
    # 在 Windows 上先向系统声明由应用负责缩放，再读取主屏的实际 DPI。
    if os_name == "Windows" and ctypes:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            ctypes.windll.user32.SetProcessDPIAware()

    # 默认类名 Tk 为所有 Tkinter 程序共用，Linux 桌面无法据此关联本程序的 .desktop 文件与图标；
    # Tk 会将类名转为首字母大写、其余小写，即 WM_CLASS 为 ("tchmaterial-parser", "Tchmaterial-parser")。
    root = tk.Tk(className="tchmaterial-parser")
    root.withdraw()  # 主题初始化会处理空闲任务，先隐藏主窗口以免提前显示 Tk 默认图标。
    runtime.bind_root(root)
    theme.bind_font_family(theme.pick_ui_font_family())
    # macOS 的 Tk 通常报告 72 DPI，Retina 由操作系统处理。其余平台以 96 DPI 为基准。
    scale = root.winfo_fpixels("1i") / 96
    runtime.ui_scale = 1.0 if os_name == "Darwin" else max(round(scale, 2), 1.0)
    runtime.animations = saved.get("animations") != "0"
    root.tk.call("tk", "scaling", max(scale / 0.75 if os_name == "Darwin" else scale, 1.0))
    root.title(f"国家中小学智慧教育平台 资源下载工具 {__version__}")
    if os_name == "Windows":
        # Tk 9 从多尺寸 ICO 中固定挑选 32 像素的大图标，150% 缩放时任务栏还要放大。
        # 先选好系统大图标尺寸，再让主窗口和子窗口共用，避免标题栏放大 16 像素的小图标。
        size = (scaled(32), scaled(32))
        with Image.open(resource_path("assets", "icon.ico")) as icons:
            icon = icons.ico.getimage(size)
            if icon.size != size:  # 自定义缩放比例没有对应尺寸时，从最大图缩小。
                icon = icon.resize(size, Image.Resampling.LANCZOS)
            root.iconphoto(True, ImageTk.PhotoImage(icon, master=root))
    else:
        root.iconphoto(True, tk.PhotoImage(file=resource_path("assets", "window_icon.png")))
    theme.apply_theme(saved.get("theme", "system"))
    width = min(scaled(1140), root.winfo_screenwidth() - scaled(28))
    height = min(scaled(768), root.winfo_screenheight() - scaled(96))
    root.minsize(min(width, scaled(730)), min(height, scaled(490)))
    root.geometry(f"{width}x{height}")
    center_window(root, size=(width, height))
    return root


class MainWindow:
    def __init__(self, root: tk.Tk, saved: dict[str, str]):
        self.root = root
        self.auto_update = saved.get("check_updates") == "1"
        self.compact = None
        self.selection = Selection(self._refresh)
        root.columnconfigure(2, weight=1)
        root.rowconfigure(0, weight=1)
        self.catalog = CatalogView(root, self.selection, lambda: edit_links(root, self.selection, append=True))
        self.catalog.grid(row=0, column=2, sticky="nsew")
        ttk.Frame(root, style="Divider.TFrame", height=1).grid(row=1, column=2, sticky="ew")
        default = Path.home() / "Downloads" / "智慧教育"
        self.panel = DownloadPanel(root, self.selection, saved.get("download_dir") or str(default))
        self.panel.grid(row=2, column=2, sticky="ew")
        self._build_navigation()
        self.navigate("books")
        theme.watch_system_theme()
        root.bind("<Configure>", self._resize, add="+")
        modifier = "Command" if os_name == "Darwin" else "Control"
        root.bind(f"<{modifier}-v>", self._paste)
        root.bind(f"<{modifier}-z>", self._undo)
        # 控件的普通回车也会匹配带修饰键的回车，先于根窗口勾选教材或切换栏目。
        for widget in (root, self.catalog.shelf.canvas, self.catalog.tree.view, self.catalog.chapter_tree.view,
                       *self.buttons.values()):
            widget.bind(PREVIEW_SHORTCUT, self._preview)
        root.protocol("WM_DELETE_WINDOW", self.close)
        if self.auto_update:
            root.after(1200, check_in_background)

    def _build_navigation(self):
        self.rail_padding = (scaled(12), scaled(11), scaled(12), scaled(16))
        rail = self.rail = ttk.Frame(self.root, style="Paper.TFrame", padding=self.rail_padding)
        rail.grid(row=0, column=0, rowspan=3, sticky="nsew")
        ttk.Frame(self.root, width=1, style="Divider.TFrame").grid(row=0, column=1, rowspan=3, sticky="ns")
        self.buttons = {}
        for key, label in SOURCES.items():
            self.buttons[key] = NavButton(rail, key, label, lambda kind=key: self.navigate(kind))
            self.buttons[key].pack(fill="x", pady=scaled(2))
        ttk.Frame(rail, height=1, style="Divider.TFrame").pack(fill="x", pady=scaled(12))
        self.buttons["downloads"] = NavButton(rail, "downloads", "下载管理", self.panel.show_manager)
        self.panel.on_queue_changed = self.buttons["downloads"].set_badge
        self.root.bind("<<CredentialsChanged>>", self.panel.credentials_changed)
        self.buttons["downloads"].pack(fill="x")
        self.version = ttk.Label(rail, style="PaperCaption.TLabel", text=f"版本 {__version__}")
        self.version.pack(side="bottom", anchor="w", padx=scaled(13), pady=(scaled(10), 0))
        for icon, label, command in (
            ("about", "关于", show_about_window),
            ("settings", "设置", self.settings),
            ("account", "登录管理", show_access_token_window),
        ):
            self.buttons[icon] = NavButton(rail, icon, label, command)
            self.buttons[icon].pack(fill="x", side="bottom", pady=scaled(1))

    def _resize(self, event: tk.Event):
        if event.widget is not self.root:
            return
        compact = event.width < scaled(880) or event.height < scaled(500)
        if self.compact == compact:
            return
        self.compact = compact
        for button in self.buttons.values():
            button.compact(compact)
        if compact:
            self.version.pack_forget()
            # 只显示图标时 Tk 会忽略文本内边距，补足顶部留白，让首个图标仍对齐页标题。
            self.rail.configure(padding=(scaled(5), scaled(22), scaled(5), scaled(5)))
        else:
            self.version.pack(side="bottom", anchor="w", padx=scaled(13), pady=(scaled(10), 0),
                              before=self.buttons["about"])
            self.rail.configure(padding=self.rail_padding)

    def navigate(self, kind: str):
        for name in SOURCES:
            self.buttons[name].select(name == kind)
        self.catalog.select(kind)

    def settings(self):
        def save(directory: str, check_updates: bool):
            self.auto_update = check_updates
            self.panel.directory = directory

        show_settings(self.panel.directory, self.auto_update, save, self.catalog.clear_cache)

    def _refresh(self):
        self.catalog.refresh_selection()
        self.panel.refresh_selection()

    def _preview(self, _event: tk.Event) -> str:
        self.panel.resolve()
        return "break"

    def _paste(self, event: tk.Event):
        # 输入框交给 Tk 的原生粘贴逻辑。只在用户明确按下粘贴快捷键时读取剪贴板。
        if not isinstance(event.widget, (tk.Entry, ttk.Entry, tk.Text)):
            try:
                text = self.root.clipboard_get()
            except tk.TclError:
                text = ""
            edit_links(self.root, self.selection, append=True, pasted=text)
            return "break"

    def _undo(self, event: tk.Event):
        if not isinstance(event.widget, (tk.Entry, ttk.Entry, tk.Text)):
            self.selection.undo()
            return "break"

    def close(self):
        if runtime.exit_requested:
            return
        if self.panel.active and not messagebox.askokcancel(
            "退出", "仍有任务未完成。退出将停止解析和下载，已完成的文件会保留。是否退出？",
            parent=self.root, default="cancel",
        ):
            return
        runtime.exit_requested = True
        self.panel.stop()
        self._finish_close()

    def _finish_close(self):
        # 保持事件循环运行，让工作线程清理临时文件后再销毁窗口。
        # FFmpeg 仅由拥有它的传输任务回收，外部打开的浏览器或文件管理器无需关闭。
        if self.panel.active:
            self.panel.status.configure(text="正在清理未完成的任务…")
            self.root.after(100, self._finish_close)
            return
        runtime.app_closing = True
        self.root.destroy()


def main() -> None:
    # 配置只读取一次，同时用于恢复登录信息、主题和下载位置。
    saved = config.load_config()
    config.load_access_token(saved)
    root = create_root(saved)
    MainWindow(root, saved)
    root.deiconify()
    root.mainloop()
