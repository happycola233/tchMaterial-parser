# -*- coding: utf-8 -*-
"""登录管理与浏览器操作图解窗口。窗口不回填历史凭据。"""

from math import ceil
import tkinter as tk
from tkinter import messagebox, ttk
import webbrowser

from PIL import Image, ImageTk

from . import runtime
from .runtime import scaled
from .theme import ACCENT_BUTTON_STYLE, code_font, register_themed_widget
from .widgets import (
    IconButton, add_scrollbars, bind_context_menu, bind_tab_navigation, scrollable_body, show_dialog, show_form,
)
from .. import config
from ..auth import TokenInputError
from ..platform_utils import os_name, resource_path

PLATFORM_URL = "https://basic.smartedu.cn/"
# 凭据在 ND_UC_AUTH-{sdpAppId}&ncet-xedu&token。同一前缀下还有 sdk_cache
# （账号资料，正是 #89 贴出的内容），不能用 startsWith 取第一项。
ACCESS_TOKEN_SCRIPT = """\
(function () {
  const authKey = Object.keys(localStorage).find(
    key => /^ND_UC_AUTH-[^&]+&[^&]+&token$/.test(key),
  );
  if (!authKey) {
    console.error("未找到登录凭据，请确保已登录！");
    return;
  }
  const tokenData = JSON.parse(localStorage.getItem(authKey));
  const { access_token, mac_key, diff } = JSON.parse(tokenData.value);
  const credentials = JSON.stringify({ access_token, mac_key, diff });
  console.log(
    "%c请复制下面整段 JSON 并粘贴到下载工具：",
    "color: green; font-weight: bold",
  );
  console.log(credentials);
})();"""


def _dialog(parent: tk.Misc, title: str) -> tk.Toplevel:
    window = tk.Toplevel(parent)
    window.withdraw()
    window.title(title)
    return window


def show_access_token_window(parent: tk.Misc | None = None) -> None:
    parent = (parent or runtime.root).winfo_toplevel()
    window = _dialog(parent, "登录管理")
    form = ttk.Frame(window)
    form.pack(fill="both", expand=True)
    actions = ttk.Frame(form, padding=(scaled(22), scaled(10), scaled(22), scaled(16)))
    actions.pack(side="bottom", fill="x")
    frame = scrollable_body(form)
    frame.configure(padding=(scaled(22), scaled(16), scaled(22), 0))
    width = min(scaled(430), window.winfo_screenwidth() - scaled(90))
    ttk.Label(frame, text=config.credentials_status(), style="Title.TLabel").pack(anchor="w")
    ttk.Label(
        frame, text="公开资源可直接下载。部分教材、音视频和课件需要登录。即使浏览器已登录，也要在这里设置一次。点 “如何获取？” 查看图解。",
        style="Caption.TLabel", wraplength=width, justify="left",
    ).pack(anchor="w", pady=(scaled(4), scaled(16)))

    header = ttk.Frame(frame)
    header.pack(fill="x")
    ttk.Label(header, text="登录凭据", style="Heading.TLabel").pack(side="left")
    ttk.Button(header, text="如何获取？", command=lambda: _show_guide(window)).pack(side="right")

    row = ttk.Frame(frame)
    row.pack(fill="x", pady=(scaled(8), scaled(12)))
    entry = ttk.Entry(row, width=1, font="AppBodyFont", show="●", exportselection=False)
    entry.pack(side="left", expand=True, fill="x")
    entry.bind("<<Copy>>", lambda event: "break")
    entry.bind("<<Cut>>", lambda event: "break")

    def paste() -> str:
        try:
            text = window.clipboard_get()
        except tk.TclError:
            messagebox.showwarning("无法粘贴", "请先复制完整的登录凭据。", parent=window)
            return "break"
        entry.delete(0, "end")
        entry.insert(0, text.strip())
        entry.focus_set()
        return "break"

    entry.bind("<<Paste>>", lambda event: paste())
    ttk.Button(row, text="粘贴", command=paste).pack(side="right", padx=(scaled(8), 0))

    hint = "自己的电脑选 “保存到本机”，下次打开自动使用。\n公用电脑选 “仅本次使用”，不会替换已有凭据。"
    if os_name != "Windows":
        hint += "\n选择保存时，凭据会以明文写入当前用户的配置文件。"
    ttk.Label(
        frame,
        text=hint,
        style="Caption.TLabel", wraplength=width, justify="left",
    ).pack(anchor="w", pady=(0, scaled(16)))
    ttk.Separator(frame).pack(fill="x")

    def apply(*, persist: bool = True, clear: bool = False) -> None:
        if clear:
            if not messagebox.askokcancel(
                "清除凭据", "清除本次使用和本机保存的登录凭据？浏览器的登录状态不受影响。",
                parent=window, default="cancel",
            ):
                return
        elif not entry.get().strip():
            messagebox.showwarning("请先粘贴登录凭据", "点击 “如何获取？” 查看操作步骤。", parent=window)
            entry.focus_set()
            return
        try:
            message = config.set_access_token("" if clear else entry.get(), persist=persist)
        except TokenInputError as error:
            messagebox.showerror("凭据格式有误", str(error), parent=window)
            entry.focus_set()
            entry.selection_range(0, "end")
            return
        except (OSError, ValueError):
            hint = "请检查本机设置的写入权限。"
            if not clear:
                hint += "若系统无法保存凭据，可选择 “仅本次使用”。"
            messagebox.showerror("无法清除凭据" if clear else "无法保存凭据", hint, parent=window)
            return
        entry.delete(0, "end")
        messagebox.showinfo("登录管理", message, parent=window)
        window.destroy()
        runtime.root.event_generate("<<CredentialsChanged>>")
        if parent is not runtime.root:
            parent.event_generate("<<CredentialsChanged>>")

    ttk.Button(
        actions, text="清除凭据", command=lambda: apply(clear=True),
        state="normal" if config.can_clear_credentials() else "disabled",
    ).pack(side="left")
    ttk.Button(actions, text="保存到本机", style=ACCENT_BUTTON_STYLE, command=apply).pack(side="right")
    ttk.Button(actions, text="仅本次使用", command=lambda: apply(persist=False)).pack(side="right", padx=(0, scaled(8)))
    IconButton(actions, "cancel", "取消", command=window.destroy).pack(side="right", padx=scaled(8))
    entry.bind("<Return>", lambda event: apply())

    show_form(window, parent, frame, actions, 498, 490)
    entry.focus_set()


def _show_guide(parent: tk.Toplevel) -> None:
    window = _dialog(parent, "获取登录凭据")
    guide = _LoginGuide(window)
    guide.pack(fill="both", expand=True)
    width = 980 if window.winfo_screenwidth() >= scaled(804) else 498
    # 系统字体可能让步骤多占几行。先给正文留足高度，再由 show_dialog 按屏幕限高。
    window.update_idletasks()
    height = ceil((guide.body.winfo_reqheight() + 2 * scaled(guide.PADDING)) / runtime.ui_scale)
    show_dialog(window, parent, width, max(490, height))
    guide.login.focus_set()


class _LoginGuide(ttk.Frame):
    """文字步骤可独立阅读。窗口较窄时将并排的截图改为按需查看。"""

    PADDING = 16

    def __init__(self, window: tk.Toplevel):
        super().__init__(window, padding=scaled(self.PADDING))
        self.window = window
        self.step_width = scaled(386)
        self.content = ttk.Frame(self)
        self.content.pack(fill="both", expand=True)
        self.steps = ttk.Frame(self.content, width=self.step_width)
        self.steps.pack_propagate(False)
        self.body = scrollable_body(self.steps)
        self._instructions(self.body)
        self.picture = _GuidePicture(self.content)
        self.picture.bind("<Button-1>", lambda _: self._zoom())
        self.content.bind("<Configure>", self._layout)

    def _instructions(self, body: ttk.Frame) -> None:
        def step(number: int, title: str, text: str) -> ttk.Frame:
            heading = ttk.Frame(body)
            heading.pack(fill="x", pady=(scaled(9) if number > 1 else 0, scaled(4)))
            ttk.Label(heading, text=f"{number}   {title}", style="Action.TLabel").pack(side="left")
            ttk.Label(body, text=text, wraplength=self.step_width - scaled(16), justify="left").pack(anchor="w")
            return heading

        first = step(1, "登录自己的账号", "认准 basic.smartedu.cn，点官网右上角的 “登录”。")
        self.login = ttk.Button(first, text="打开平台官网 ↗", command=self._open_platform)
        self.login.pack(side="right")

        shortcut = "Command + Option + J" if os_name == "Darwin" else "Ctrl + Shift + J"
        console = step(2, "在官网打开控制台",
                       f"按 F12，选 “控制台”。找蓝色 “>”，别点 “过滤” 框。\n也可以按 {shortcut} 直接打开控制台。")
        self.zoom = ttk.Button(console, command=self._zoom)
        self.zoom.pack(side="right")

        script = step(3, "把脚本粘贴到控制台",
                      "本工具自带的脚本会在官网显示你的登录凭据。\n"
                      "点 “复制脚本”，回官网，在蓝色 “>” 后粘贴并按 Enter。")
        _copy_button(script).pack(side="right")
        ttk.Button(script, text="查看脚本", command=lambda: _show_script(self.window)).pack(side="right", padx=scaled(6))

        step(4, "看到 “允许粘贴”？没提示就跳过",
             "Chrome 或 Edge 有时会显示黄色的安全提醒。\n"
             "只在官网使用本工具的脚本。按提示操作后再粘贴。")

        step(5, "把凭据粘贴回登录管理",
             "复制绿色提示下的一整行，含两端的大括号 { }。\n"
             "关掉本窗口，在 “登录管理” 点 “粘贴”。凭据相当于密码。")

    def _open_platform(self) -> None:
        try:
            if webbrowser.open_new_tab(PLATFORM_URL):
                return
        except (OSError, webbrowser.Error):
            pass
        messagebox.showerror("无法打开平台官网", f"请在浏览器地址栏输入 {PLATFORM_URL}", parent=self.window)

    def _zoom(self) -> None:
        window = _dialog(self.window, "登录操作图解")
        picture = _GuidePicture(window)
        picture.pack(fill="both", expand=True)
        show_dialog(window, self.window, 980, 740)
        window.focus_set()

    def _layout(self, event: tk.Event) -> None:
        side_by_side = event.width >= scaled(748)
        self.zoom.configure(text="放大图解" if side_by_side else "查看图解")
        self.steps.pack(side="left", fill="y" if side_by_side else "both", expand=not side_by_side)
        if side_by_side:
            left = self.step_width + scaled(18)
            self.picture.place(x=left, width=-left, relwidth=1, relheight=1)
        else:
            self.picture.place_forget()


class _GuidePicture(ttk.Label):
    def __init__(self, parent: tk.Misc):
        super().__init__(parent, anchor="center")
        self.image = None
        self.source = None
        self.bind("<Configure>", self._fit)

    def _fit(self, event: tk.Event) -> None:
        if event.width <= 1 or event.height <= 1:
            return
        if self.source is None:
            with Image.open(resource_path("assets", "login-guide.png")) as source:
                self.source = source.copy()
        ratio = min(event.width / self.source.width, event.height / self.source.height, 1)
        size = tuple(max(1, round(n * ratio)) for n in self.source.size)
        # Tk 9 替换标签图片时会再次触发 Configure，尺寸不变时无需重画。
        if self.image is not None and size == (self.image.width(), self.image.height()):
            return
        self.image = ImageTk.PhotoImage(self.source.resize(size, Image.Resampling.LANCZOS), master=self)
        self.configure(image=self.image)


def _copy_button(parent: ttk.Frame) -> ttk.Button:
    def copy() -> None:
        window = parent.winfo_toplevel()
        try:
            window.clipboard_clear()
            window.clipboard_append(ACCESS_TOKEN_SCRIPT)
        except tk.TclError:
            messagebox.showerror("复制失败", "无法写入剪贴板，请稍后再试。", parent=window)
            return
        button.configure(text="已复制")
        runtime.root.after(2000, lambda: button.winfo_exists() and button.configure(text="复制脚本"))

    button = ttk.Button(parent, text="复制脚本", style=ACCENT_BUTTON_STYLE, command=copy)
    return button


def _show_script(parent: tk.Toplevel) -> None:
    window = _dialog(parent, "查看脚本")
    frame = ttk.Frame(window, padding=scaled(16))
    frame.pack(fill="both", expand=True)
    header = ttk.Frame(frame)
    header.pack(fill="x")
    ttk.Label(header, text="浏览器控制台脚本", style="Heading.TLabel").pack(side="left")
    copy = _copy_button(header)
    copy.pack(side="right")
    hint = ttk.Label(
        frame, text="这段脚本会在官网显示你的登录凭据。凭据相当于密码，只粘贴到本工具的登录管理里。",
        style="Caption.TLabel", font="AppBodyFont", anchor="w", justify="left",
    )
    hint.pack(fill="x", pady=scaled(8))
    # 外框两侧还有内边距，按标签实际宽度换行，避免行尾文字被截掉。
    hint.bind("<Configure>", lambda event: hint.configure(wraplength=max(1, event.width - scaled(4))))
    body = ttk.Frame(frame)
    body.pack(fill="both", expand=True)
    body.columnconfigure(0, weight=1)
    body.rowconfigure(0, weight=1)
    code = tk.Text(
        body, width=1, height=2, wrap="char", font=code_font(), cursor="xterm", exportselection=False,
        padx=scaled(8), pady=scaled(6), spacing3=scaled(2),
    )
    code.insert("1.0", ACCESS_TOKEN_SCRIPT)
    code.configure(state="disabled")
    code.grid(row=0, column=0, sticky="nsew")
    add_scrollbars(code, horizontal=False)
    register_themed_widget(code)
    bind_tab_navigation(code)
    bind_context_menu(code, "readonly")
    show_dialog(window, parent, 840, 550)
    copy.focus_set()
