"""用真实窗口检查表单滚动、图解切换和 Windows 显示桌面后的恢复。"""

from pathlib import Path
import subprocess
import sys
import time
import tkinter as tk
from tkinter import font as tkfont, ttk
from unittest.mock import patch

import pytest

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.tchmaterial_parser.models import Resolution, ResourceInfo
from src.tchmaterial_parser.ui import about_window, media_tools, preview, runtime, selection, theme, token_window, widgets


def descendants(parent):
    for child in parent.winfo_children():
        yield child
        yield from descendants(child)


def exercise_form(root, show):
    show()
    root.update()
    window = root.grab_current()
    canvas = next(w for w in descendants(window) if isinstance(w, tk.Canvas))
    body, = canvas.winfo_children()
    bar = next(w for w in canvas.master.winfo_children() if isinstance(w, ttk.Scrollbar))
    # 初始高度应该按最终宽度下的正文计算，不能按窄版文字多预留好几行。
    # macOS 会把实际窗口限制在菜单栏和程序坞之间，分别核对申请的尺寸与实际可用空间。
    exact = window.winfo_height() - canvas.winfo_height() + body.winfo_height()
    width = window.winfo_width()
    initial = window.requested_size[1]
    assert 0 <= initial - exact <= runtime.scaled(16), (initial, exact, window.geometry())
    for height in (initial, exact + 204, exact - 2, runtime.scaled(195), exact):
        window.geometry(f"{width}x{height}")
        root.update()
        overflow = body.winfo_height() - canvas.winfo_height()
        assert (overflow > 0) == (window.winfo_height() < exact), (height, exact, window.geometry(), overflow)
        assert bool(bar.winfo_ismapped()) == (overflow > 0)
        if overflow > 0:
            canvas.event_generate("<MouseWheel>", delta=-120)
            root.update()
            assert 0 < canvas.canvasy(0) <= overflow
            canvas.yview_moveto(1)
            root.update()
            assert canvas.canvasy(0) == overflow
        else:
            assert canvas.winfo_width() == canvas.master.winfo_width()
            for delta in (120, 120, -120):
                body.event_generate("<MouseWheel>", delta=delta)
                root.update()
                assert canvas.canvasy(0) == 0 and canvas.yview() == (0.0, 1.0)
                assert not bar.winfo_ismapped()
        # 操作栏在画布外，窗口缩小时仍应完整显示。
        buttons = [w for w in descendants(window) if isinstance(w, ttk.Button) and not str(w).startswith(str(body))]
        bottom = window.winfo_rooty() + window.winfo_height()
        assert buttons and all(w.winfo_rooty() + w.winfo_height() <= bottom for w in buttons)
    window.destroy()


def exercise_links(root):
    text = selection.edit_links(root, selection.Selection(lambda: None), append=True)
    bars = {str(w.cget("orient")): w for w in text.master.winfo_children() if isinstance(w, ttk.Scrollbar)}
    short, long = "https://example.invalid/", "https://example.invalid/" + "a" * 500
    for content, visible in (
        ("", set()), (long, {"horizontal"}), ((short + "\n") * 80, {"vertical"}),
        ((long + "\n") * 80, {"horizontal", "vertical"}), (short, set()),
    ):
        text.delete("1.0", "end")
        text.insert("1.0", content)
        root.update()
        assert {axis for axis, bar in bars.items() if bar.winfo_ismapped()} == visible
        text.yview_moveto(1)
        text.xview_moveto(1)
        root.update()
        assert text.yview()[1] == 1 and text.xview()[1] == 1


def click(window, text):
    assert window.grab_current() is window
    button, = (w for w in descendants(window) if isinstance(w, ttk.Button) and w.cget("text") == text
               and w.winfo_toplevel() is window and w.winfo_viewable())
    button.invoke()
    window.update()
    child = window.grab_current()
    assert child.master is window
    owner = runtime.dialog_owner(window) if sys.platform == "win32" else window
    assert str(child.transient()) == str(owner)
    return child


def close(child, *, escape=False):
    parent = child.master
    assert child.grab_current() is child
    if escape:
        # 在后台运行时也执行 Esc 绑定，不主动抢占桌面焦点。
        target = child.focus_lastfor() or child
        child.tk.call("bind", child, "<<DialogEscape>>", child.bind("<Escape>"))
        target.event_generate("<<DialogEscape>>")
    else:
        child.tk.call(child.protocol("WM_DELETE_WINDOW"))
    parent.update()
    assert not child.winfo_exists() and parent.grab_current() is parent


def exercise_guide(root):
    token_window.show_access_token_window()
    root.update()
    login = root.grab_current()
    entry = next(w for w in descendants(login) if isinstance(w, ttk.Entry))
    entry.insert(0, "test-input")
    original_geometry = login.geometry()
    window = click(login, "如何获取？")
    assert login.winfo_viewable() and entry.winfo_viewable()
    picture = next(w for w in descendants(window) if isinstance(w, ttk.Label) and w.cget("image"))
    assert picture.winfo_viewable()
    normal_width = picture.image.width()
    body = next(w for w in descendants(window) if isinstance(w, tk.Canvas) and w.winfo_viewable())
    steps, = body.winfo_children()
    required = steps.winfo_height() + window.winfo_height() - body.winfo_height()
    assert window.requested_size[1] >= required, (window.requested_size, required, window.geometry())
    assert (body.yview()[1] < 1) == (steps.winfo_height() > body.winfo_height())
    body.event_generate("<MouseWheel>", delta=120)
    root.update()
    assert body.canvasy(0) == 0

    script = click(window, "查看脚本")
    code = next(w for w in descendants(script) if isinstance(w, tk.Text) and w.winfo_viewable())
    assert code.winfo_x() == code.winfo_y() == 0
    assert code.winfo_pixels(code.cget("borderwidth")) == code.winfo_pixels(code.cget("highlightthickness")) == 0
    font = tkfont.Font(root=script, font=code.cget("font"))
    assert font.measure("iiiii") == font.measure("WWWWW")
    hint = next(w for w in descendants(script) if isinstance(w, ttk.Label) and w.winfo_viewable()
                and "凭据相当于密码" in w.cget("text"))
    line_height = tkfont.nametofont("AppBodyFont", root=script).metrics("linespace")
    script_geometry = script.geometry()
    assert hint.winfo_height() < 2 * line_height
    # 不同系统的中文字体字宽不一。让正文刚好放不下，检验是否扣除了外框内边距。
    script.geometry(f"{hint.winfo_reqwidth() + runtime.scaled(16)}x{runtime.scaled(480)}")
    root.update()
    assert hint.winfo_reqwidth() <= hint.winfo_width()
    assert hint.winfo_height() >= 2 * line_height and hint.winfo_height() == hint.winfo_reqheight()
    script.geometry(script_geometry)
    root.update()
    assert hint.winfo_height() < 2 * line_height
    # 保留鼠标选区，只复制选中的部分。拦截实际写剪贴板的虚拟事件。
    copied = []
    code.bind("<<Copy>>", lambda _: copied.append(code.get("sel.first", "sel.last")) or "break")
    menu, = (w for w in code.winfo_children() if isinstance(w, tk.Menu))
    assert [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)] == ["复制 (C)", "全选 (A)"]
    code.tag_add("sel", "1.1", "1.5")
    with patch.object(menu, "tk_popup") as popup:
        code.event_generate("<Button-3>", x=18, y=8)
        popup.assert_called_once()
        menu.invoke(0)
        assert copied == [code.get("1.1", "1.5")]
    menu.invoke(1)
    assert code.index("sel.first") == "1.0" and code.compare("sel.last", ">=", "end-1c")
    close(script, escape=True)
    zoom = click(window, "放大图解")
    large = next(w for w in descendants(zoom) if isinstance(w, ttk.Label) and w.cget("image"))
    assert large.image.width() > normal_width and picture.image.width() == normal_width
    assert body.winfo_viewable() and picture.winfo_viewable()
    # 放大图解后无论横向还是纵向留空，都由跟随主题的图片控件覆盖整个客户区。
    for mode, size in (("dark", "1160x555"), ("light", "600x720")):
        theme.apply_theme(mode)
        zoom.geometry(size)
        root.update()
        assert large.winfo_x() == large.winfo_y() == 0
        assert (large.winfo_width(), large.winfo_height()) == (zoom.winfo_width(), zoom.winfo_height())
        assert large.image.width() <= zoom.winfo_width() and large.image.height() <= zoom.winfo_height()
        assert large.image.width() == zoom.winfo_width() or large.image.height() == zoom.winfo_height()
    close(zoom)

    window.geometry(f"{runtime.scaled(500)}x{runtime.scaled(260)}")
    root.update()
    assert not picture.winfo_viewable() and body.yview()[1] < 1
    body.event_generate("<MouseWheel>", delta=-120)
    root.update()
    offset = body.canvasy(0)
    assert offset > 0
    zoom = click(window, "查看图解")
    assert any(w.winfo_viewable() and w.cget("image") for w in descendants(zoom) if isinstance(w, ttk.Label))
    close(zoom, escape=True)
    assert body.canvasy(0) == offset
    close(window)
    assert login.title() == "登录管理" and entry.get() == "test-input"
    assert login.geometry() == original_geometry and entry.winfo_viewable()


def exercise_restore(root, case):
    import ctypes
    import win32con
    import win32gui

    def wait_for(predicate):
        end = time.monotonic() + 3
        while not predicate() and time.monotonic() < end:
            root.update()
            time.sleep(0.01)
        assert predicate()

    # 只向自己的测试窗口投递消息，不发送全局快捷键。直接 SW_RESTORE 会绕过出错的 Tk 代码。
    def restore(*chain):
        # Tk 映射和隐藏 transient 窗口时可能重建 Win32 外框，不能复用旧句柄。
        def handle(window):
            return win32gui.GetParent(window.winfo_id())

        owner, dialog = chain[0], chain[-1]
        # 任务栏、切换窗口等入口可能先向不同层发出还原命令。
        for target in chain:
            ctypes.windll.user32.ShowWindowAsync(ctypes.c_void_p(handle(owner)), win32con.SW_MINIMIZE)
            wait_for(lambda: owner.state() == "iconic" and not dialog.winfo_ismapped())
            assert runtime.has_grab()
            win32gui.PostMessage(handle(target), win32con.WM_SYSCOMMAND, win32con.SC_RESTORE, 0)
            wait_for(lambda: all(w.winfo_viewable() for w in chain) and root.grab_current() is dialog)
            assert all(win32gui.IsWindowVisible(handle(w)) and not win32gui.IsIconic(handle(w)) for w in chain)
            assert not runtime._hidden_modals
            focus = root.focus_get()
            if focus is not None:
                assert focus.winfo_toplevel() is dialog

    if case == "restore-preview":
        video = ResourceInfo("视频", "https://example.invalid/index.m3u8", "mp4", [], stream="hls")
        package = media_tools.media_tool._PACKAGES["win_amd64"]
        with patch.object(media_tools.media_tool, "find_ffmpeg", return_value=None), \
             patch.object(media_tools.media_tool, "get_package", return_value=package):
            picker = preview.PreviewWindow(root, Resolution([video]), "dest", 0, lambda *_: False, lambda *_: False)
            wait_for(lambda: picker.media.package is not None)
        for button in (picker.detail, picker.media.action):
            button.invoke()
            root.update()
            child = root.grab_current()
            assert child.master is picker.window
            restore(root, picker.window, child)
            close(child, escape=True)
            assert picker.checked == {"0"}
        picker.window.destroy()
        assert not runtime.has_grab()
        return

    # 下载管理是独立窗口。恢复后不应把登录窗口交给主窗口。
    from_manager = case == "restore-manager"
    owner = root
    if from_manager:
        owner = tk.Toplevel(root)
        owner.attributes("-alpha", 0.0)
        owner.geometry("640x420+8000+8000")
        root.update()
    token_window.show_access_token_window(owner)
    root.update()
    login = root.grab_current()
    assert str(login.transient()) == str(owner)
    restore(owner, login)
    guide = click(login, "如何获取？")
    restore(owner, login, guide)
    leaf = click(guide, "放大图解" if from_manager else "查看脚本")
    restore(owner, login, guide, leaf)
    close(leaf, escape=True)
    close(guide)
    login.destroy()
    root.update()
    assert not runtime.has_grab()


DIALOG_CASES = ["about", "login", "links", "guide"]
if sys.platform == "win32":
    # 只有 Windows 能向窗口发送系统还原命令。其他平台仍须实际执行全部通用界面用例。
    DIALOG_CASES.extend(["restore", "restore-manager", "restore-preview"])


@pytest.mark.parametrize("case", DIALOG_CASES)
def test_dialog_scroll(case):
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()), case],
        capture_output=True, text=True, encoding="utf-8", timeout=45,
    )
    if result.returncode == 77:
        pytest.skip("没有图形显示服务，需在桌面环境或 Xvfb 中运行")
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    try:
        root = tk.Tk(className="tchmaterial-parser")
    except tk.TclError as error:
        if "no display name" in str(error) or "couldn't connect to display" in str(error):
            raise SystemExit(77)
        raise
    try:
        root.attributes("-alpha", 0.0)
        root.geometry("960x720+8000+8000")
        runtime.bind_root(root)
        # 与 create_root 一致，macOS 的 Retina 缩放由系统处理，窗口尺寸使用逻辑点。
        runtime.ui_scale = 1.0 if sys.platform == "darwin" else 1.5
        root.tk.call("tk", "scaling", runtime.ui_scale)
        theme.bind_font_family(theme.pick_ui_font_family())
        theme.apply_theme("dark")
        root.update()
        errors = []
        root.report_callback_exception = lambda _type, exc, _traceback: errors.append(exc)

        def offscreen(window, *args, **kwargs):
            window.requested_size = kwargs.get("size")
            window.attributes("-alpha", 0.0)
            # 模拟大屏时也要同步窗口管理器的尺寸上限，否则小屏上仍会切换为窄版。
            window.maxsize(window.winfo_screenwidth(), window.winfo_screenheight())
            window.geometry("+8000+8000")

        with patch.object(widgets, "center_window", offscreen), \
             patch.object(preview, "center_window", offscreen), \
             patch.object(tk.Toplevel, "winfo_screenwidth", return_value=1920), \
             patch.object(tk.Toplevel, "winfo_screenheight", return_value=1440):
            if sys.argv[1] == "links":
                exercise_links(root)
            elif sys.argv[1] == "guide":
                exercise_guide(root)
            elif sys.argv[1].startswith("restore"):
                exercise_restore(root, sys.argv[1])
            else:
                show = about_window.show_about_window if sys.argv[1] == "about" else token_window.show_access_token_window
                exercise_form(root, show)
        assert not errors, errors
    finally:
        root.destroy()
