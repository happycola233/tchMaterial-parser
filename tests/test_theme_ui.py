from contextlib import ExitStack
from pathlib import Path
import subprocess
import sys
import tkinter as tk
from tkinter import ttk
from unittest.mock import patch
import unittest

import pytest

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.tchmaterial_parser.ui import runtime, theme, widgets


class ThemeUITest(unittest.TestCase):
    __test__ = False # 由下方 pytest 入口在独立进程运行真实 Tk 交互测试

    def setUp(self):
        try:
            # 与主窗口一致地指定 className，根窗口的类名因此不再是 Tk
            self.root = tk.Tk(className="tchmaterial-parser")
        except tk.TclError as error:
            if "no display name" in str(error) or "couldn't connect to display" in str(error):
                self.skipTest(str(error))
            raise
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        self.context = ExitStack()
        self.addCleanup(self.context.close)
        enter = self.context.enter_context
        enter(patch.object(runtime, "root", self.root, create=True))
        enter(patch.object(runtime, "ui_scale", 1.0))
        enter(patch.object(theme, "ui_font_family", "TkDefaultFont", create=True))
        for name, value in (("theme_actions", []), ("themed_widgets", set()), ("current_colors", {}), ("current_theme", "light"), ("switched_theme", "light")):
            enter(patch.object(theme, name, value))
        ttk.Label(self.root, text="测试").pack()

    def assert_custom_style_kept(self, theme_name):
        theme.apply_theme(theme_name)
        self.root.update()
        self.assertEqual(self.root.bind_class(self.root.winfo_class(), "<<ThemeChanged>>"), "")

        # 其他窗口创建时会配置自己的样式，由此触发的 <<ThemeChanged>> 不应把全局字体与底色改回 sv-ttk 默认值
        style = ttk.Style(self.root)
        style.configure("Probe.TLabel", padding=1)
        self.root.update()
        self.assertEqual(str(style.lookup(".", "font")), "AppBodyFont")
        self.assertEqual(str(style.lookup(".", "background")), theme.THEME_COLORS[theme_name]["page"])

    def test_custom_style_survives_later_style_configure(self):
        self.assert_custom_style_kept("light")

    def test_existing_combobox_list_follows_theme(self):
        theme.apply_theme("light")
        combo = ttk.Combobox(self.root, values=("逐册最新", "全部年度"), state="readonly")
        combo.current(1)
        # Tk 9 的 Aqua 使用系统菜单。其余平台让 Tcl 按实际弹出流程创建列表，不抢占桌面焦点。
        call = self.root.tk.call
        if call("tk", "windowingsystem") == "aqua" and tk.TkVersion >= 9:
            return
        call("ttk::combobox::ConfigureListbox", combo)
        listing = f"{combo}.popdown.f.l"
        call("winfo", "id", listing)  # 首次弹出时会分配窗口句柄，之后才能收到主题事件。
        for mode in ("light", "dark", "light"):
            theme.apply_theme(mode)
            self.root.update()
            for option, color in (("background", "paper"), ("foreground", "fg"),
                                  ("selectbackground", "selbg"), ("selectforeground", "selfg")):
                self.assertEqual(str(call(listing, "cget", "-" + option)), theme.current_colors[color])
            self.assertEqual(combo.current(), 1)

    def test_navigation_repaints_without_mouse_or_focus_events(self):
        theme.apply_theme("light")
        book = widgets.NavButton(self.root, "books", "电子教材", lambda: None)
        queue = widgets.NavButton(self.root, "downloads", "下载管理", lambda: None)
        book.pack()
        queue.pack()
        book.select(True)
        queue.set_badge(0, 2)
        with patch.object(theme, "print_error", side_effect=lambda error: self.fail(str(error))):
            for mode in ("dark", "light", "dark"):
                theme.apply_theme(mode)
                self.root.update()
                colors = theme.current_colors
                for button, bg, fg, icon in ((book, "soft", "accent", "accent"), (queue, "paper", "fg", "error")):
                    self.assertEqual(str(button["bg"]), colors[bg])
                    self.assertEqual(str(button["fg"]), colors[fg])
                    self.assertEqual(str(button["image"]), str(button.icons[icon]))
                    self.assertIn(str(button["image"]), self.root.image_names())
                    self.assertIsNone(button.timer)
                self.assertEqual(str(queue.badge["background"]), colors["paper"])
                self.assertIn(str(queue.badge["image"]), self.root.image_names())

    def test_custom_style_survives_theme_switch(self):
        self.assert_custom_style_kept("light")
        title = ttk.Label(self.root, text="电子教材", style="PageTitle.TLabel")
        card = ttk.Label(self.root, text="登录管理", style="Paper.TLabel")
        nav = widgets.NavButton(self.root, "books", "电子教材", lambda: None)
        title.pack()
        card.pack()
        nav.pack()
        self.root.attributes("-alpha", 0.0)
        self.root.geometry("640x480+8000+8000")
        self.root.deiconify()
        self.root.update()
        size = nav.winfo_reqwidth(), nav.winfo_reqheight()
        for mode in ("dark", "light"):
            self.assert_custom_style_kept(mode)
            for label, color in ((title, "page"), (card, "paper")):
                self.assertFalse(str(label.cget("background")))
                actual = ttk.Style(self.root).lookup(label.cget("style"), "background")
                self.assertEqual(str(actual), theme.current_colors[color])
            for selected in (True, False):
                nav.event_generate("<FocusIn>")
                nav.select(selected)
                self.root.update_idletasks()
                self.assertEqual(str(nav.cget("highlightbackground")), theme.current_colors["accent"])
                self.assertEqual(str(nav.cget("font")), "NavFont")
                self.assertIn(str(nav.cget("cursor")), ("", "arrow"))
                self.assertEqual(str(nav.cget("compound")), "left")
                self.assertEqual((nav.winfo_reqwidth(), nav.winfo_reqheight()), size)
                nav.event_generate("<FocusOut>")
                self.assertEqual(str(nav.cget("highlightbackground")), str(nav.cget("bg")))
                self.assertEqual((nav.winfo_reqwidth(), nav.winfo_reqheight()), size)


@pytest.mark.parametrize("case", unittest.defaultTestLoader.getTestCaseNames(ThemeUITest))
def test_theme_interaction(case):
    # 隔离 Tk 全局状态，并避免 pytest 切换标准流文件描述符干扰 Windows Tcl 的文件读取。
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), case],
        capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    if result.returncode == 77:
        pytest.skip("当前环境没有图形显示服务，需在桌面环境或 Xvfb 中运行")
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    result = unittest.TextTestRunner().run(unittest.TestSuite([ThemeUITest(sys.argv[1])]))
    raise SystemExit(77 if result.skipped else int(not result.wasSuccessful()))
