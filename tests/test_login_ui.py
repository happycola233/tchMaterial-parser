"""隔离运行登录窗口，防止测试操作真实剪贴板、浏览器或本机配置。"""

import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

import pytest

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.tchmaterial_parser import config
from src.tchmaterial_parser.auth import format_token_json
from src.tchmaterial_parser.ui import runtime, theme, token_window


def descendants(parent):
    for widget in parent.winfo_children():
        if isinstance(widget, tk.Toplevel):
            continue
        yield widget
        yield from descendants(widget)


def button(window, text):
    return next(w for w in descendants(window) if isinstance(w, ttk.Button) and w.cget("text") == text)


def exercise_login(root, mode, scale):
    runtime.bind_root(root)
    runtime.ui_scale = scale
    root.tk.call("tk", "scaling", scale)
    theme.bind_font_family(theme.pick_ui_font_family())
    theme.apply_theme(mode)
    root.update()

    def open_dialog(parent=None):
        if parent is None:
            token_window.show_access_token_window()
        else:
            token_window.show_access_token_window(parent=parent)
        root.update()
        window = root.grab_current()
        assert window.title() == "登录管理"
        assert str(window.transient()) == str(parent or root)
        entry = next(w for w in descendants(window) if isinstance(w, ttk.Entry))
        assert not entry.get()
        assert entry.cget("show")
        assert "sample-private" not in " ".join(
            str(w.cget("text")) for w in descendants(window) if isinstance(w, ttk.Label)
        )
        assert window.winfo_reqwidth() <= runtime.scaled(600)
        assert window.winfo_reqheight() <= runtime.scaled(460)
        return window, entry

    config.load_access_token({"access_token": "sample-private-old", "mac_key": "sample-private-key"})
    new_token, new_key = "sample-private-new", "sample-private-new-key"
    raw = format_token_json(new_token, new_key, -5)
    with patch.object(config, "save_config") as save, patch.object(token_window, "messagebox") as messages, \
         patch.object(tk.Toplevel, "clipboard_get", return_value=raw) as clipboard, \
         patch.object(tk.Toplevel, "clipboard_clear"), patch.object(tk.Toplevel, "clipboard_append") as copied, \
         patch.object(token_window.webbrowser, "open_new_tab", return_value=False) as browser:
        window, entry = open_dialog()
        clipboard.assert_not_called()
        assert button(window, "保存到本机").cget("style") == theme.ACCENT_BUTTON_STYLE
        assert button(window, "仅本次使用").cget("style") != theme.ACCENT_BUTTON_STYLE
        assert entry.bind("<Return>")
        button(window, "保存到本机").invoke()
        messages.showwarning.assert_called_once()
        save.assert_not_called()
        button(window, "如何获取？").invoke()
        root.update()
        help_window = root.grab_current()
        assert help_window.master is window
        assert str(help_window.transient()) == str(root if sys.platform == "win32" else window)
        assert window.title() == "登录管理"
        assert help_window.title() == "获取登录凭据"
        assert not any(isinstance(w, (tk.Toplevel, tk.Text)) for w in descendants(help_window))
        labels = " ".join(str(w.cget("text")) for w in descendants(help_window) if isinstance(w, ttk.Label))
        assert all(text in labels for text in ("官网右上角", "登录管理", "F12", "控制台", "过滤", "Chrome", "Edge",
                                               "允许粘贴", "没提示就跳过", "大括号", "本工具自带", "相当于密码"))
        assert not any(text in labels for text in ("看懂", "核对脚本", "请勿截图或转发结果"))
        for text, number in (("打开平台官网 ↗", 1), ("查看脚本", 3), ("复制脚本", 3)):
            row = button(help_window, text).master
            assert any(isinstance(w, ttk.Label) and w.cget("text").startswith(str(number))
                       for w in row.winfo_children()), text
        assert not any(w.cget("text") in ("高级说明", "返回登录管理", "返回步骤")
                       for w in descendants(help_window) if isinstance(w, ttk.Button))
        assert "sample-private" not in labels
        clipboard.assert_not_called()
        copied.assert_not_called()
        browser.assert_not_called()
        button(help_window, "打开平台官网 ↗").invoke()
        browser.assert_called_once_with("https://basic.smartedu.cn/")
        messages.showerror.assert_called_once()

        # 第一次打开即可复制，无需启用额外选项。只有主动点击才应写入剪贴板。
        button(help_window, "复制脚本").invoke()
        copied.assert_called_once_with(token_window.ACCESS_TOKEN_SCRIPT)
        assert button(help_window, "已复制").cget("style") == theme.ACCENT_BUTTON_STYLE
        button(help_window, "查看脚本").invoke()
        root.update()
        script = root.grab_current()
        assert script.master is help_window
        assert str(script.transient()) == str(root if sys.platform == "win32" else help_window)
        assert script.title() == "查看脚本"
        code = next(w for w in descendants(script) if isinstance(w, tk.Text))
        scrollbars = [w for w in descendants(code.master) if isinstance(w, ttk.Scrollbar)]
        assert len(scrollbars) == 1 and scrollbars[0].master is code.master
        assert code.cget("state") == "disabled"
        assert code.get("1.0", "end-1c") == token_window.ACCESS_TOKEN_SCRIPT
        copied.reset_mock()
        button(script, "复制脚本").invoke()
        copied.assert_called_once_with(token_window.ACCESS_TOKEN_SCRIPT)
        script.tk.call(script.protocol("WM_DELETE_WINDOW"))
        assert not script.winfo_exists() and root.grab_current() is help_window
        button(help_window, "查看脚本").invoke()
        copied.assert_called_once_with(token_window.ACCESS_TOKEN_SCRIPT)
        root.grab_current().destroy()
        help_window.tk.call(help_window.protocol("WM_DELETE_WINDOW"))
        assert not help_window.winfo_exists()
        assert root.grab_current() is window and window.title() == "登录管理"

        entry.insert(0, "invalid")
        button(window, "仅本次使用").invoke()
        save.assert_not_called()
        assert config.current_credentials().access_token == "sample-private-old"
        button(window, "粘贴").invoke()
        assert entry.get() == raw
        button(window, "仅本次使用").invoke()
        save.assert_not_called()
        assert config.credentials_status() == "仅本次使用"
        assert config.current_credentials().access_token == new_token

        # 从下载管理进入时，关闭图解返回同一份表单。完成后焦点应交还下载管理。
        manager = tk.Toplevel(root)
        manager.withdraw()
        window, entry = open_dialog(manager)
        entry.event_generate("<<Paste>>")
        button(window, "如何获取？").invoke()
        root.update()
        help_window = root.grab_current()
        help_window.tk.call(help_window.protocol("WM_DELETE_WINDOW"))
        assert root.grab_current() is window and window.title() == "登录管理"
        assert entry.get() == raw
        save.side_effect = PermissionError("sample-private-path")
        button(window, "保存到本机").invoke()
        assert window.winfo_exists() and config.credentials_status() == "仅本次使用"
        save.side_effect = None
        with patch.object(manager, "focus_set") as back, patch.object(root, "focus_set") as main:
            button(window, "保存到本机").invoke()
            assert root.grab_current() is None
            back.assert_called_once()
            main.assert_not_called()
        assert config.credentials_status() == "已保存在本机"
        save.assert_called_with(access_token=new_token, mac_key=new_key, token_diff="-5")
        assert not window.winfo_exists()

        manager.grab_set()
        window, entry = open_dialog(manager)
        messages.askokcancel.side_effect = [False, True]
        button(window, "清除凭据").invoke()
        assert messages.askokcancel.call_args.kwargs == {"parent": window, "default": "cancel"}
        assert root.grab_current() is window
        assert config.current_credentials().access_token == new_token
        button(window, "清除凭据").invoke()
        assert not config.current_credentials().access_token
        save.assert_called_with(access_token="", mac_key="", token_diff="0")
        assert "sample-private" not in str(messages.mock_calls)
        assert root.grab_current() is manager
        manager.destroy()
        window, _ = open_dialog()
        assert button(window, "清除凭据").instate(["disabled"])
        window.destroy()


@pytest.mark.parametrize("mode,scale", [("light", "1.0"), ("dark", "1.5"), ("light", "2.0")])
def test_login_window(mode, scale):
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()), mode, scale],
        capture_output=True, text=True, encoding="utf-8", timeout=35,
    )
    if result.returncode == 77:
        pytest.skip("没有图形显示服务，需在桌面环境或 Xvfb 中运行")
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    try:
        root = tk.Tk(className="tchmaterial-parser")
    except tk.TclError as exc:
        if "no display name" in str(exc) or "couldn't connect to display" in str(exc):
            raise SystemExit(77)
        raise
    try:
        root.withdraw()
        root.attributes("-alpha", 0.0)
        root.geometry("720x520+8000+8000")
        # 对话框不映射到桌面，避免获取键盘焦点或接收用户正在输入的内容。
        errors = []
        root.report_callback_exception = lambda _type, error, _traceback: errors.append(error)
        screen_width = 1024 if float(sys.argv[2]) == 2 else 1366
        with patch.object(tk.Toplevel, "deiconify"), patch.object(tk.Toplevel, "lift"), \
             patch.object(tk.Toplevel, "winfo_screenwidth", return_value=screen_width), \
             patch.object(tk.Toplevel, "winfo_screenheight", return_value=768):
            exercise_login(root, sys.argv[1], float(sys.argv[2]))
        assert not errors, errors
    finally:
        root.destroy()
