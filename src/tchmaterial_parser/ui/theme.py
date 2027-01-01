# -*- coding: utf-8 -*-
"""浅色／深色主题：配色常量、命名字体、系统主题探测与主题应用。"""

import subprocess
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk
import tkinter.font as tkfont
from typing import Literal
import sv_ttk # Sun Valley（Windows 11 风格）主题
from PIL import Image, ImageDraw, ImageTk

from . import runtime
from .runtime import scaled
from ..platform_utils import ctypes, os_name, print_error, win32con, winreg

switched_theme = "system" # 选择的主题
current_theme = "light" # 当前主题，若 switched_theme 为 `system` 则 current_theme 为系统主题（`light` 或 `dark`）
current_colors: dict[str, str] = {} # 当前主题的配色，在 apply_theme() 中填充
themed_widgets: set[tk.Widget] = set() # 当前仍存在且需要跟随主题调整配色的 tk 原生控件
theme_actions: list[Callable[[], None]] = [] # 主题应用后需要额外执行的回调（如重建跟随主题的图片资源）
TREE_ITEM_PADDING = 7  # 带圆角底色的行内边距。预览复选框的命中范围也使用这个值。

def on_theme_applied(action: Callable[[], None], owner: tk.Misc | None = None) -> None: # 登记回调，在每次 apply_theme() 末尾执行
    theme_actions.append(action)
    if owner is not None:
        def forget(event: tk.Event) -> None:
            if event.widget == owner and action in theme_actions:
                theme_actions.remove(action)
        owner.bind("<Destroy>", forget, add="+")

# 主题配色，surface 为 sv-ttk 卡片贴图的填充色，须与之一致，否则卡片内会出现色差；
# page 比 surface 略深，用作页面底色，让卡片、列表、文本框显出层次
THEME_COLORS = {
    "light": {
        "page": "#f5f7fb", "surface": "#fafafa", "fg": "#19263b", "muted": "#56657d",
        "selbg": "#275ac8", "selfg": "#ffffff", "paper": "#ffffff", "line": "#dbe1eb",
        "accent": "#204fb5", "soft": "#e6eeff", "hover": "#eef2f9", "shadow": "#c6cfdd",
        "error": "#a52a20", "error_soft": "#fceae9",
    },
    "dark": {
        "page": "#141820", "surface": "#1c1c1c", "fg": "#eef3fb", "muted": "#acb9cd",
        "selbg": "#3866c6", "selfg": "#ffffff", "paper": "#1c2330", "line": "#343e50",
        "accent": "#a4c6ff", "soft": "#253c64", "hover": "#273346", "shadow": "#0e131b",
        "error": "#ffb4a9", "error_soft": "#542d32",
    },
}

ACCENT_BUTTON_STYLE = "Accent.TButton"
SWITCH_STYLE = "Switch.TCheckbutton"

# 本程序使用的命名字体，格式为 字体名称: (基准字号（像素）, 是否加粗, 是否添加下划线)
APP_FONTS = {
    "AppCaptionFont": (12, False, False), "AppBodyFont": (14, False, False), "AppStrongFont": (14, True, False),
    "AppTitleFont": (20, True, False), "AppLinkFont": (14, False, True),
    "PageTitleFont": (24, True, False), "NavFont": (15, False, False), "AppBadgeFont": (11, True, False),
}
# sv-ttk 内置的命名字体，需要一并改为中文字体（其默认字体不含中文字形），基准字号与 sv-ttk 原始取值保持一致
SV_FONTS = {
    "SunValleyCaptionFont": (12, False, False), "SunValleyBodyFont": (14, False, False),
    "SunValleyBodyStrongFont": (14, True, False), "SunValleyBodyLargeFont": (18, False, False),
    "SunValleySubtitleFont": (20, True, False), "SunValleyTitleFont": (28, True, False),
    "SunValleyTitleLargeFont": (40, True, False), "SunValleyDisplayFont": (68, True, False),
}

def bind_font_family(family: str) -> None: # 由 app.py 在选定界面字体后写入，供 setup_fonts() 使用
    global ui_font_family
    ui_font_family = family

def pick_ui_font_family() -> str: # 选择一个合适的字体
    try:
        available = set(tkfont.families(runtime.root)) # 获取所有字体的列表
    except Exception:
        return "TkDefaultFont"

    for name in ("Microsoft YaHei UI", "微软雅黑", "PingFang SC", "Noto Sans CJK SC", "WenQuanYi Zen Hei", "Arial Unicode MS"): # 在这些字体中选择一个可用的字体
        if name in available:
            return name

    try: # 若上述字体都不可用，则返回默认字体
        return tkfont.nametofont("TkDefaultFont").actual("family")
    except Exception:
        return "TkDefaultFont"

def code_font() -> tuple[str, int]:
    """仅在查看代码时选取本机已有的等宽字体，字号与正文字体使用相同的缩放方式。"""
    candidates = {
        "Windows": ("Cascadia Mono", "Consolas"),
        "Darwin": ("Menlo", "Monaco"),
        "Linux": ("DejaVu Sans Mono", "Liberation Mono", "Noto Sans Mono"),
    }
    available = set(tkfont.families(runtime.root))
    family = next((name for name in candidates.get(os_name, ()) if name in available), None)
    if not family:
        family = tkfont.nametofont("TkFixedFont", root=runtime.root).actual("family")
    return family, -scaled(14)

def setup_fonts() -> None: # 创建（或更新）所有命名字体，使其使用中文字体并跟随缩放因子
    # 此处直接调用 Tcl 命令而不使用 tkinter.font.Font，因为后者创建的字体会随 Python 对象被垃圾回收而一并删除
    existing_fonts: tuple[str, ...] = runtime.root.tk.splitlist(runtime.root.tk.call("font", "names"))
    for name, (size, bold, underline) in { **APP_FONTS, **SV_FONTS }.items():
        # 字号取负值表示以像素为单位，从而避开 tk scaling 的二次缩放，与 sv-ttk 的取值方式保持一致
        options = (
            "-family", ui_font_family,
            "-size", -scaled(size),
            "-weight", "bold" if bold else "normal",
            "-underline", 1 if underline else 0,
        )
        runtime.root.tk.call("font", "configure" if name in existing_fonts else "create", name, *options)

def _windows_high_contrast_theme() -> Literal["light", "dark"] | None:
    if not ctypes or not win32con:
        return None

    class HighContrast(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.c_uint),
            ("dwFlags", ctypes.c_uint32),
            ("lpszDefaultScheme", ctypes.c_wchar_p),
        ]

    def brightness(color: int) -> int:
        # COLORREF 按 0x00BBGGRR 存储，按 Windows 的感知亮度权重比较前景和背景。
        red, green, blue = color.to_bytes(3, "little")
        return 2 * red + 5 * green + blue

    try:
        user32 = ctypes.windll.user32
        info = HighContrast(ctypes.sizeof(HighContrast))
        if not user32.SystemParametersInfoW(win32con.SPI_GETHIGHCONTRAST, info.cbSize, ctypes.byref(info), 0):
            return None
        if not (info.dwFlags & win32con.HCF_HIGHCONTRASTON):
            return None

        background = brightness(user32.GetSysColor(win32con.COLOR_WINDOW))
        foreground = brightness(user32.GetSysColor(win32con.COLOR_WINDOWTEXT))
    except (AttributeError, OSError) as e:
        print_error(e)
        return None

    if background == foreground:
        return None
    return "dark" if background < foreground else "light"

def detect_system_theme() -> Literal["light", "dark"]: # 获取系统当前使用的是浅色还是深色模式
    try:
        if os_name == "Windows" and winreg:
            # 高对比度主题有独立的配色，可能与注册表中的常规应用主题相反。
            if contrast_theme := _windows_high_contrast_theme():
                return contrast_theme
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, "Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize",
            ) as key:
                apps_use_light_theme, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return "light" if apps_use_light_theme else "dark"
        elif os_name == "Darwin": # 在 macOS 上，读取全局偏好设置（仅深色模式下存在 AppleInterfaceStyle 项，其值为 Dark）
            result = subprocess.run(
                ["defaults", "read", "-g", "AppleInterfaceStyle"],
                capture_output=True, text=True, timeout=2,
            )
            return "dark" if result.stdout.strip() == "Dark" else "light"
        elif os_name == "Linux": # 在 Linux 上，读取 GNOME 的配色方案设置（其值形如 "prefer-dark"）
            try:
                result = subprocess.run(
                    ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
                    capture_output=True, text=True, timeout=2,
                )
            except FileNotFoundError: # 非 GNOME 桌面环境多半没有 gsettings，此时无从判断，按浅色处理
                return "light"
            return "dark" if "dark" in result.stdout.lower() else "light"
    except Exception as e:
        print_error(e)

    return "light" # 其余情况一律视为浅色模式

def apply_titlebar_theme(window: tk.Tk | tk.Toplevel) -> None: # 在 Windows 上让窗口标题栏跟随深色模式
    # macOS 与 Linux 的标题栏由系统或窗口管理器绘制，没有对应的接口可供单独设置，
    # 因此在这两个平台上，手动切换主题后标题栏仍会保持系统的深浅色，只有窗口内部会随之改变
    if os_name != "Windows" or not ctypes:
        return

    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id()) # Tk 窗口的父窗口才是带标题栏的那个窗口
        value = ctypes.c_int(1 if current_theme == "dark" else 0)
        for attribute in (20, 19): # DWMWA_USE_IMMERSIVE_DARK_MODE，20 适用于 Windows 10 20H1 及更新版本，19 适用于更早的版本
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                break
    except Exception as e:
        print_error(e)

def register_themed_widget(widget: tk.Widget) -> None: # 登记需要跟随主题手动调整配色的 tk 原生控件（ttk 控件由主题自动处理），并立即应用当前配色
    themed_widgets.add(widget)
    widget.bind("<Destroy>", lambda _event: themed_widgets.discard(widget), add="+")
    apply_widget_theme(widget)

def apply_widget_theme(widget: tk.Widget) -> None: # 为单个 tk 原生控件应用当前主题配色
    if isinstance(widget, tk.Canvas):
        widget.configure(background=current_colors["page"])
    elif isinstance(widget, tk.Menu):
        widget.configure(
            background=current_colors["page"], foreground=current_colors["fg"],
            selectcolor=current_colors["accent"],
            activebackground=current_colors["selbg"], activeforeground=current_colors["selfg"],
            relief="flat",
        )
    elif isinstance(widget, tk.Text):
        widget.configure(
            background=current_colors["surface"], foreground=current_colors["fg"],
            insertbackground=current_colors["fg"], selectbackground=current_colors["selbg"],
            selectforeground=current_colors["selfg"], borderwidth=0, relief="flat", highlightthickness=0,
        )

def watch_system_theme() -> None:
    """只在跟随系统时探测。等待上次探测结束后再安排下一次，避免阻塞 Tk 或叠加慢请求。"""
    window = runtime.root

    def schedule():
        if not runtime.exit_requested and runtime.root is window:
            window.after(2000 if os_name == "Windows" else 5000, poll)

    def update(mode: Literal["light", "dark"]):
        if runtime.exit_requested or runtime.root is not window:
            return
        if switched_theme == "system" and current_theme != mode:
            apply_theme("system", detected=mode)
        schedule()

    def poll():
        if runtime.exit_requested or runtime.root is not window:
            return
        if switched_theme != "system":
            schedule()
        elif os_name == "Windows":
            update(detect_system_theme())
        else:
            # defaults 和 gsettings 是外部命令，不在界面线程等待其退出。
            runtime.thread_it(lambda: runtime.ui_call(update, detect_system_theme()))

    schedule()


def _style_tree(style: ttk.Style) -> None:
    # 圆角只在四角保留固定像素，边和中间由 Tk 平铺。按主题和 DPI 各注册一次。
    edge = scaled(10)
    field = f"Catalog{edge}.field"
    row = f"Highlight{edge}.row"
    if field not in style.element_names():
        # 窗口放大时也只需平铺少量图块，避免 Windows 逐像素重复绘制。
        side = edge * 2 + 160
        tile = Image.new("RGBA", (side * 4, side * 4), current_colors["page"])
        ImageDraw.Draw(tile).rounded_rectangle(
            (0, 0, tile.width - 1, tile.height - 1), radius=4 * edge, fill=current_colors["paper"],
            outline=current_colors["line"], width=max(4, scaled(4)),
        )
        image = ImageTk.PhotoImage(tile.resize((side, side), Image.Resampling.LANCZOS), master=runtime.root)
        style.element_create(field, "image", image, border=edge, padding=0, width=0, height=0)
        # 整行只画一个圆角背景，保留上下间隙。原生表格仍负责列、滚动和键盘选择。
        tile = Image.new("RGB", (side * 4, edge * 12), current_colors["paper"])
        gap = scaled(4)
        ImageDraw.Draw(tile).rounded_rectangle(
            (0, gap, tile.width - 1, tile.height - gap - 1), radius=scaled(24), fill=current_colors["soft"],
        )
        highlight = ImageTk.PhotoImage(tile.resize((side, edge * 3), Image.Resampling.LANCZOS), master=runtime.root)
        blank = tk.PhotoImage(width=side, height=edge * 3, master=runtime.root)
        style.element_create(row, "image", blank, ("selected", highlight), border=edge, padding=0, width=0, height=0)
        # 主题元素在所有树控件间共享，引用与 Tcl 解释器同寿命。
        setattr(runtime.root, f"_tree_{current_theme}_{edge}", (image, blank, highlight))
    # 表格保留原生表头的列宽拖动、横向滚动，避免每一列自带一张按钮贴图。
    if "TableHeading.cell" not in style.element_names():
        style.element_create("TableHeading.cell", "from", "default", "Treeheading.cell")
    style.configure("Custom.Treeview", indent=scaled(22))
    style.configure("Preview.Treeview", indent=scaled(19))
    style.configure("Compact.Preview.Treeview", indent=scaled(15), rowheight=scaled(30),
                    padding=(scaled(7), scaled(3)))
    style.configure("Compact.Preview.Treeview.Heading", padding=(scaled(6), scaled(3)))
    style.configure("TableEmpty.TLabel", font="AppBodyFont", foreground=current_colors["muted"],
                    background=current_colors["paper"])
    # Tk 9.0 不向 ttk 主题暴露分支状态。目录与文件预览把同一尺寸的箭头和复选框合成一张图，
    # 避免系统指示器的尺寸、缩进和命中区域受 Tk 版本影响。
    for name, height in (("Custom", 37), ("Years", 34), ("Preview", 36), ("Download", 32)):
        key = f"{name}.Treeview"
        style.layout(key, [(field, {"sticky": "nswe", "children": [
            ("Treeview.padding", {"sticky": "nswe", "children": [("Treeview.treearea", {"sticky": "nswe"})]}),
        ]})])
        style.configure(key, font="AppBodyFont", background=current_colors["paper"],
                        fieldbackground=current_colors["paper"], rowheight=scaled(height),
                        padding=(scaled(7), scaled(6)))
        style.map(key, background=[("selected", current_colors["soft"])],
                  foreground=[("selected", current_colors["accent"])])
        item = [
            ("Treeitem.image", {"side": "left", "sticky": ""}),
            ("Treeitem.text", {"sticky": "nswe"}),
        ]
        style.layout(key + ".Row", [(row, {"sticky": "nswe"})])
        if name in ("Years", "Preview", "Download"):
            style.configure(key + ".Item", padding=(scaled(TREE_ITEM_PADDING), 0))
            item = [("Treeitem.padding", {"sticky": "nswe", "children": item})]
        style.layout(key + ".Item", item)
        if name in ("Preview", "Download"):
            style.layout(key + ".Heading", [
                ("TableHeading.cell", {"sticky": "nswe"}),
                ("Treeheading.padding", {"sticky": "nswe", "children": [("Treeheading.text", {"sticky": "we"})]}),
            ])
            style.configure(key + ".Heading", font="AppStrongFont", foreground=current_colors["muted"],
                            background=current_colors["paper"], padding=(scaled(6), scaled(6)))


def apply_theme(theme: Literal["system", "light", "dark"], *, detected: Literal["light", "dark"] | None = None) -> None:
    global switched_theme, current_theme, current_colors
    switched_theme = theme if theme in ("system", "light", "dark") else "system"
    current_theme = theme if theme in THEME_COLORS else detected or detect_system_theme()
    current_colors = THEME_COLORS[current_theme]

    sv_ttk.set_theme(current_theme, runtime.root)
    # sv-ttk 绑定在实际根窗口类名（未必是 Tk）上的 configure_colors 会在配置任意样式后再次触发。
    # 其中的 tk_setPalette 在 Tk 9 还会向已有 ttk.Label 写入控件级背景，遮住不同层次的样式。
    # 仅使用主题的布局和贴图；颜色由样式和已登记的原生控件管理，不逐个改写 ttk 控件。
    runtime.root.unbind_class(runtime.root.winfo_class(), "<<ThemeChanged>>")

    setup_fonts() # sv-ttk 会在首次加载主题时创建自己的命名字体，因此字体要在其之后设置
    # 下拉列表是 Tk 单独创建的 Listbox，不继承组合框的中文字体和缩放。
    runtime.root.option_add("*TCombobox*Listbox.font", "AppBodyFont")
    # option_add 只影响新列表。Tk 会复用打开过的下拉列表，用同一组颜色同步这些控件。
    configure_list = ["%W", "configure"]
    for option, color in (("background", "paper"), ("foreground", "fg"),
                          ("selectBackground", "selbg"), ("selectForeground", "selfg")):
        runtime.root.option_add("*TCombobox*Listbox." + option, current_colors[color])
        configure_list.extend(("-" + option.lower(), current_colors[color]))
    runtime.root.tk.call("bind", "ComboboxListbox", "<<ThemeChanged>>", configure_list)
    style = ttk.Style(runtime.root)

    # 切换主题会重置以下自定义样式，因此每次应用主题时都要重新设置
    colors = current_colors
    runtime.root.configure(background=colors["page"])
    style.configure(".", font="AppBodyFont", background=colors["page"], foreground=colors["fg"],
                    fieldbackground=colors["surface"], troughcolor=colors["surface"], focuscolor=colors["selbg"],
                    selectbackground=colors["selbg"], selectforeground=colors["selfg"], insertcolor=colors["fg"],
                    insertwidth=scaled(1), borderwidth=0, relief="flat")
    style.map(".", foreground=[("disabled", "#9099aa" if current_theme == "light" else "#818c9f")])
    style.configure("TLabel", background=current_colors["page"], foreground=current_colors["fg"])
    style.configure("TFrame", background=current_colors["page"])
    style.configure("PageTitle.TLabel", font="PageTitleFont")
    style.configure("Paper.TFrame", background=current_colors["paper"])
    style.configure("Paper.TCheckbutton", background=current_colors["paper"])
    style.configure("SearchHint.TLabel", background="#fdfdfd" if current_theme == "light" else "#292929",
                    foreground=current_colors["muted"], font="AppBodyFont")
    style.configure("Divider.TFrame", background=current_colors["line"])
    style.configure("Paper.TLabel", background=current_colors["paper"])
    style.configure("PaperCaption.TLabel", background=current_colors["paper"],
                    foreground=current_colors["muted"], font="AppCaptionFont")
    style.configure("Action.TLabel", foreground=current_colors["accent"], font="AppStrongFont")
    style.configure("Title.TLabel", font="AppTitleFont")
    style.configure("Heading.TLabel", font="AppStrongFont")
    style.configure("Caption.TLabel", font="AppCaptionFont", foreground=current_colors["muted"])
    style.configure("Description.TLabel", font="AppBodyFont", foreground=current_colors["muted"],
                    background=current_colors["surface"]) # 该样式用于卡片内的文字，背景需与卡片一致
    _style_tree(style)
    button_padding = (scaled(10), scaled(4)) # 增加纵向留白，使按钮在各 DPI 下保持接近 Win11 的紧凑比例
    style.configure("TButton", padding=button_padding, space=scaled(6))
    style.configure("Accent.TButton", padding=button_padding)

    for widget in themed_widgets:
        apply_widget_theme(widget)

    for action in tuple(theme_actions): # 重建跟随主题的图片等资源
        try:
            action()
        except Exception as e:
            print_error(e)

    apply_titlebar_theme(runtime.root)
