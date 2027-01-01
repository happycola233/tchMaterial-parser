"""更新窗口使用合成发布和本地模拟回调，不访问网络、不运行更新包。"""

from contextlib import ExitStack
from pathlib import Path
import subprocess
import sys
import tkinter as tk
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.tchmaterial_parser import updates
from src.tchmaterial_parser.ui import runtime, theme, update_window as ui


def check_dialog(root, mode):
    runtime.bind_root(root)
    runtime.ui_scale = 1.0 if mode == "light" else 1.5
    root.tk.call("tk", "scaling", runtime.ui_scale)
    theme.bind_font_family("TkDefaultFont")
    theme.apply_theme(mode)
    root.update()

    release = updates.Release("v5.1", "tchMaterial-parser-linux-x64", 1024, "0" * 64)
    with ExitStack() as stack:
        patch_attr = lambda obj, name, *args: stack.enter_context(patch.object(obj, name, *args))
        patch_attr(updates, "__version__", "5.0")
        patch_attr(runtime, "ui_call", lambda func, *args: func(*args))
        run = patch_attr(runtime, "thread_it", Mock(side_effect=lambda worker: worker()))
        patch_attr(ui, "Thread", lambda target, daemon: SimpleNamespace(start=target))
        check = patch_attr(updates, "check_for_updates")
        download = patch_attr(updates, "download_update")
        chooser = patch_attr(ui.filedialog, "askdirectory")

        check.side_effect = [updates.UpdateError("测试网络故障"), updates.Release("v5.0"), release]
        ui.check_in_background()
        assert not ui._window
        ui.check_in_background()
        assert not ui._window
        ui.check_in_background()
        root.update()
        dialog = ui._window
        assert dialog and dialog.release == release
        assert dialog.download.instate(["!disabled"])
        ui.show_updates()
        assert ui._window is dialog
        assert check.call_count == 3
        chooser.assert_not_called()
        download.assert_not_called()
        chooser.return_value = ""
        dialog.download.invoke()
        download.assert_not_called()
        chooser.return_value = "test-only-dir"
        download.side_effect = updates.UpdateError("测试校验失败")
        dialog.download.invoke()
        assert dialog.download.instate(["!disabled"])
        assert dialog.detail.cget("text") == "测试校验失败"
        download.side_effect = None
        check.side_effect = None
        for name, instruction in ((release.filename, "添加执行权限"), ("app.exe", "双击"), ("app.zip", "解压")):
            check.return_value = updates.Release("v5.1", name, 1024, "0" * 64)
            dialog.check_button.invoke()
            download.return_value = Path("test-only-dir") / name
            dialog.download.invoke()
            assert dialog.download.instate(["disabled"])
            assert "校验通过" in dialog.title.cget("text")
            assert instruction in dialog.detail.cget("text")
        assert dialog.window.winfo_reqwidth() < runtime.scaled(600)
        dialog.window.destroy()
        assert ui._window is None

        # 启动检查返回时如果已打开设置，就不抢走焦点。手动检查后不能再弹出延迟的旧结果。
        check.return_value = release
        with patch.object(runtime, "has_grab", return_value=True), patch.object(root, "after") as defer:
            ui.check_in_background()
            assert ui._window is None and defer.called
            _, show_later, result = defer.call_args.args
        check.return_value = updates.Release("v5.0")
        ui.show_updates()
        assert ui._window and not ui._window.release.newer
        ui._window.window.destroy()
        show_later(result)
        assert ui._window is None

        pending = []
        run.side_effect = pending.append
        check.return_value = release
        ui.show_updates()
        dialog = ui._window
        dialog.check_button.invoke()
        assert dialog.cancel.is_set()
        pending.pop()()
        assert dialog.title.cget("text") == "已取消"
        assert dialog.download.instate(["disabled"])
        dialog.check_button.invoke()
        dialog.window.destroy()
        pending.pop()()
        assert not ui._window


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_update_window(mode):
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()), mode],
        capture_output=True, text=True, encoding="utf-8", timeout=20,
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
        with patch.object(tk.Toplevel, "deiconify"), patch.object(tk.Toplevel, "lift"):
            check_dialog(root, sys.argv[1])
    finally:
        root.destroy()
