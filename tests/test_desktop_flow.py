"""用真实 Tk 和下载队列验证主窗口。独立进程隔离主题、主线程与 Tk 的生命周期。"""

from io import BytesIO
from pathlib import Path
import subprocess
import sys
from threading import Event
import time
import tkinter as tk
from tkinter import ttk
from unittest.mock import patch

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter
from requests import Response

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.tchmaterial_parser import api, app, catalog, config, network, resolver
from src.tchmaterial_parser.images import badge_background
from src.tchmaterial_parser.models import Resolution, ResourceInfo, Section
from src.tchmaterial_parser.ui import download_panel, runtime
from src.tchmaterial_parser.ui.resource_tree import ResourceTree


TITLE = "（根据2022年版课程标准修订）义务教育教科书 英语 七年级上册"
YEARS = (2025, 2026)


@pytest.mark.parametrize("size", [(7, 7), (18, 18), (33, 27), (64, 36)])
def test_queue_badge_has_smooth_transparent_edges(size):
    image = badge_background(*size, "#204fb5")
    assert image.size == size
    alpha = image.getchannel("A")
    assert alpha.getpixel((0, 0)) < 32
    assert alpha.getpixel((size[0] // 2, size[1] // 2)) == 255
    assert any(32 < level < 224 for level, count in enumerate(alpha.histogram()) if count)


def test_windows_icon_sizes():
    # 常用缩放下的标题栏、任务栏和系统大图标都应能从同一个 ICO 取到原尺寸图像。
    with Image.open(Path(app.__file__).parent / "assets" / "icon.ico") as icon:
        for percent in (100, 125, 150, 175, 200):
            for base in (16, 24, 32):
                size = base * percent // 100
                assert (size, size) in icon.info["sizes"]


def check_window_icon(root):
    import win32gui

    hwnd = win32gui.GetParent(root.winfo_id())
    icon = win32gui.GetClassLong(hwnd, -14)  # GCL_HICON，实际交给系统的大图标
    _, _, _, mask, color = win32gui.GetIconInfo(icon)
    try:
        bitmap = win32gui.GetObject(color)
        assert (bitmap.bmWidth, bitmap.bmHeight) == (runtime.scaled(32),) * 2
    finally:
        for handle in (mask, color):
            if handle:
                win32gui.DeleteObject(handle)


def books():
    tree = {str(y): {"display_name": f"{TITLE}（{y} 年度）", "id": f"year-{y}", "year": y,
                     "edition_key": ["middle", "en", "example", "7", "1"]} for y in YEARS}
    for name in ("示例版", "英语", "初中", "电子教材"):
        tree = {name: {"display_name": name, "children": tree}}
    return tree


def metadata(url):
    year = next(y for y in YEARS if str(y) in url)
    return {
        "id": f"year-{year}", "title": TITLE,
        "tag_list": [{"tag_dimension_id": "bknd", "tag_name": f"{year}年度"}],
        "ti_items": [{"ti_format": "pdf", "ti_file_flag": "source",
                      "ti_storage": f"https://example.invalid/{year}.pdf"}],
    }


def pdf_response(url, **_kwargs):
    writer = PdfWriter()
    for _ in range(YEARS.index(int(Path(url).stem)) + 1):
        writer.add_blank_page(width=32, height=32)
    data = BytesIO()
    writer.write(data)
    response = Response()
    response.url = url
    response.status_code = 200
    response.headers.update({"Content-Type": "application/pdf", "Content-Length": str(data.tell())})
    response._content = data.getvalue()
    response._content_consumed = True
    return response


def descendants(parent):
    for child in parent.winfo_children():
        yield child
        yield from descendants(child)


def check_year_picker(win):
    ui, shelf = win.catalog, win.catalog.shelf
    latest, older = shelf.editions[ui.rows[0].key]
    assert (latest.year, older.year) == tuple(reversed(YEARS))

    def click(widget, x, y):
        widget.event_generate("<ButtonPress-1>", x=x, y=y)
        widget.event_generate("<ButtonRelease-1>", x=x, y=y)
        win.root.update()

    def check(row, count):
        x, y, width, height = menu.bbox(row.url)
        click(menu, x + width // 2, y + height // 2)
        assert menu.winfo_viewable() and win.root.grab_current() is menu
        assert len(win.selection.items) == count and ui.rows[0] == latest
        assert f"已选 {count}/2" in [shelf.canvas.itemcget(i, "text") for i in shelf.canvas.find_withtag("years")
                                   if shelf.canvas.type(i) == "text"]

    # 直接点封面上的版本标记，连续勾选、取消，不能每选一次都收起或改变当前筛选。
    canvas = shelf.canvas
    assert "2 个版本" in [canvas.itemcget(i, "text") for i in canvas.find_withtag("years") if canvas.type(i) == "text"]
    left, top, right, bottom = canvas.bbox("years")
    x, y = (left + right) // 2, (top + bottom) // 2
    canvas.event_generate("<ButtonPress-1>", x=x, y=y)
    # 模拟按住鼠标期间封面加载完成，重绘不能把选年份变成勾选整册。
    shelf.refresh()
    win.root.update()
    canvas.event_generate("<ButtonRelease-1>", x=x, y=y)
    win.root.update()
    menu = shelf.year_menu
    assert menu is not None and not win.selection.items
    assert menu.item(latest.url, "text").strip() == "2026 年（最新）"
    assert menu.item(older.url, "text").strip() == "2025 年"
    check(older, 1)
    check(latest, 2)
    check(latest, 1)
    # 点下方的书名收起。通过真实画布派发才能覆盖 Tk 将事件转发给年度列表的路径。
    click(canvas, shelf.tile // 2, shelf.stride - runtime.scaled(40))
    assert shelf.year_menu is None and not runtime.has_grab()
    assert list(win.selection.items.values()) == [older]

    shelf._pick_year()
    win.root.update()
    menu = shelf.year_menu
    assert str(menu.item(older.url, "image")[0]) == str(shelf.checks[1])
    assert str(menu.item(latest.url, "image")[0]) == str(shelf.checks[0])
    menu.focus(older.url)
    # 无窗口管理器的测试环境也要执行真实的按键绑定。
    for key in ("space", "Escape"):
        win.root.tk.call("bind", menu, "<<YearKey>>", menu.bind(f"<{key}>"))
        menu.event_generate("<<YearKey>>")
        win.root.update()
    assert not win.selection.items and not runtime.has_grab()


def check_preview_shortcut(win):
    ui = win.catalog
    shortcut = "<Command-Return>" if sys.platform == "darwin" else "<Control-Return>"
    original = win.selection.items.copy()
    with patch.object(win.panel, "resolve") as resolve:
        for widget in (win.root, ui.shelf.canvas, ui.tree.view, ui.chapter_tree.view, win.buttons["books"]):
            # 透明窗口不强行夺取焦点。各层都派发同一绑定，也能发现事件冒泡引起的重复预览。
            command = widget.bind(shortcut)
            assert command, widget
            win.root.tk.call("bind", widget, "<<PreviewShortcut>>", command)
            widget.event_generate("<<PreviewShortcut>>")
            win.root.update()
            resolve.assert_called_once_with()
            resolve.reset_mock()
            assert win.selection.items == original
        ui.shelf._pick_year()
        win.root.update()
        menu = ui.shelf.year_menu
        win.root.tk.call("bind", menu, "<<PreviewShortcut>>", menu.bind(shortcut))
        with patch.object(ui.shelf.canvas, "event_generate") as forward:
            menu.event_generate("<<PreviewShortcut>>")
        forward.assert_called_once_with(shortcut)
        assert not runtime.has_grab() and win.selection.items == original


def check_selection(win):
    original = win.selection.items.copy()

    def button(label):
        return next(w for w in descendants(window) if isinstance(w, ttk.Button) and w["text"] == label)

    for action in ("取消", "应用", "编辑链接"):
        win.panel.selected.invoke()
        window = win.root.grab_current()
        tree = next(w for w in descendants(window) if isinstance(w, ResourceTree))
        assert len(tree.groups) == 1
        first = next(iter(tree.leaves))
        assert tree.view.item(first, "text").strip().startswith("2025 年度")
        tree.view.focus(first)
        tree._activate()
        assert len(tree.selection.items) == 1 and win.selection.items == original
        button(action).invoke()
        if action == "编辑链接":
            text = next(w for w in descendants(window) if isinstance(w, tk.Text))
            assert text.get("1.0", "end").strip() == list(original)[1]
            button("应用").invoke()
        assert not tree.images
        if action != "取消":
            assert list(win.selection.items.values()) == list(original.values())[1:]
            win.selection.undo()
        assert win.selection.items == original


def check_append_and_retry(win, directory, wait_for):
    """第一项仍在传输时加入第二册，重复提交不重复下载，登录后只重试失败文件。"""
    panel = win.panel
    first, second = [
        ResourceInfo(f"示例教材 {year}", f"https://r1-ndr-private.ykt.cbern.com.cn/{year}.pdf", "pdf",
                     [], year=year, sections=(Section(str(year), f"示例教材 {year}", "book"),))
        for year in YEARS
    ]
    started, release = Event(), Event()

    def get(url, **_kwargs):
        result = pdf_response(url)
        if url == first.url:
            started.set()
            assert release.wait(10)
        elif not config.current_credentials().mac_key:
            result.status_code = 401
        return result

    manager = panel.manager
    manager.query.set("旧搜索条件")
    manager.group.set("complete")
    with patch.object(network.session, "get", side_effect=get) as requests, patch.object(config, "save_config"):
        try:
            assert panel._start([first], str(directory), "verify")
            wait_for(started.is_set)
            assert panel.next.instate(["!disabled"]) and panel.next["text"] == "预览文件"
            assert panel._start([first, second], str(directory), "verify")
            wait_for(lambda: len(panel.queue.batch) == 2 and panel.queue.batch[-1]["finished"])
            running, failed = panel.queue.batch
            assert failed["login_required"] and not running["finished"]
            wait_for(lambda: win.buttons["downloads"].counts == (1, 1))
            assert not manager.window.winfo_viewable()
            assert panel.action["text"] == "登录管理"
            panel.show_manager()
            assert not manager.query.get() and manager.group.get() == "all"
            assert manager._selected() == [failed]
            assert manager.retry.instate(["disabled"])
        finally:
            release.set()
        wait_for(lambda: not panel.active and win.buttons["downloads"].counts == (0, 1))
        assert requests.call_count == 2
        with patch.object(config, "access_token", "example-token"), patch.object(config, "mac_key", "example-key"):
            runtime.root.event_generate("<<CredentialsChanged>>")
            wait_for(lambda: panel.action["text"] == "查看任务")
            panel.action.invoke()
            assert manager.group.get() == "attention" and manager._selected() == [failed]
            assert "登录信息已更新" in manager.details_value
            manager.retry.invoke()
            wait_for(lambda: not panel.active and win.buttons["downloads"].counts == (0, 0))
        assert requests.call_count == 3
        assert running["attempt"] == 1 and failed["attempt"] == 2
        assert not failed["failed_reason"] and not failed["login_required"]
        assert len(list(directory.rglob("*.pdf"))) == 2
        manager.window.withdraw()


def exercise(root, directory):
    errors = []
    root.report_callback_exception = lambda _, exc, _tb: errors.append(exc)
    win = app.MainWindow(root, {"download_dir": str(directory)})
    root.deiconify()
    ui, panel = win.catalog, win.panel

    def wait_for(ready):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            root.update()
            assert not errors, errors
            if ready():
                return
            time.sleep(0.01)
        raise AssertionError(panel.status["text"])

    wait_for(lambda: len(ui.rows) == 1)
    if sys.platform == "win32":
        check_window_icon(root)
    assert win.rail.pack_slaves()[0] is win.buttons["books"]
    assert win.buttons["books"].winfo_y() <= runtime.scaled(26)
    # 徽标不能撑宽侧栏，收窄窗口后也要能点到下载管理。
    downloads = win.buttons["downloads"]
    # 小屏可能以紧凑模式启动。各模式单独比较宽度，结束时恢复原来的布局。
    for compact in (not win.compact, win.compact):
        downloads.compact(compact)
        original_width = downloads.winfo_reqwidth()
        downloads.set_badge(125, 0)
        root.update()
        assert downloads.winfo_reqwidth() == original_width
        assert downloads.badge.winfo_ismapped()
        assert downloads.badge.winfo_x() + downloads.badge.winfo_width() <= downloads.winfo_width()
        assert downloads.badge["text"] == ("" if compact else "99+")
        downloads.set_badge(4, 1)
        downloads.badge.event_generate("<Enter>")
        wait_for(lambda: downloads.tip is not None)
        assert "剩余 4 项" in downloads.tip["text"] and "1 项失败" in downloads.tip["text"]
        assert downloads.badge["text"] == ("" if compact else "4")
        downloads.set_badge(0, 2)
        root.update()
        assert downloads.badge.winfo_ismapped()
        assert downloads.badge["text"] == ("" if compact else "失败")
        assert "剩余" not in downloads.tip["text"] and "2 项失败" in downloads.tip["text"]
        downloads.set_badge(0, 0)
        root.update()
        assert not downloads.badge.winfo_ismapped()
        downloads.event_generate("<Leave>")
        assert downloads.tip is None
        assert downloads.winfo_reqwidth() == original_width
    assert ui.rows[0].year == max(YEARS)
    check_year_picker(win)
    for year in YEARS:
        ui.year.current(list(ui.year["values"]).index(f"{year} 年度"))
        ui.year.event_generate("<<ComboboxSelected>>")
        wait_for(lambda: ui.rows[0].year == year)
        win.selection.toggle(ui.rows)
    assert [v.year for v in win.selection.items.values()] == list(YEARS)
    check_preview_shortcut(win)
    check_selection(win)
    panel.clear.invoke()
    assert not win.selection.items and win.selection.can_undo
    panel.clear.invoke()
    assert len(win.selection.items) == 2

    panel.audio.set(False)
    opened = []
    original = download_panel.PreviewWindow

    def observe(*args):
        opened.append(original(*args))

    # 预览的文件数只在预览中显示。取消或点右上角关闭后再改选，主窗口都不保留旧结果。
    with patch.object(download_panel, "PreviewWindow", observe), patch.object(config, "mac_key", "example-key"):
        for close in ("cancel", "window"):
            panel.next.invoke()
            wait_for(lambda: bool(opened))
            preview = opened.pop()
            assert "2 / 2" in preview.summary["text"]
            if close == "cancel":
                next(b for b in preview.start.master.winfo_children() if b["text"] == "取消").invoke()
            else:
                root.tk.call(preview.window.protocol("WM_DELETE_WINDOW"))
            assert not preview.window.winfo_exists()
            panel.clear.invoke()
            assert panel.status["text"] == ""
            panel.clear.invoke()
            assert not panel.status["text"] and len(win.selection.items) == 2

    # 用 Tcl 创建一个 Tkinter 不认识的临时控件，模拟下拉框未关闭时恰好返回了解析结果。
    root.tk.call("frame", ".popover")
    root.tk.call("place", ".popover", "-x", 0, "-y", 0)
    root.update()
    root.tk.call("grab", "set", ".popover")
    assert runtime.has_grab()

    with patch.object(download_panel, "PreviewWindow", observe), \
         patch.object(network.session, "get", side_effect=pdf_response) as requests:
        for run in range(2):
            before = panel.queue.batch
            panel.next.invoke()
            if not run:
                wait_for(lambda: "2 / 2" in panel.status["text"])
                assert not opened
                root.tk.call("destroy", ".popover")
            wait_for(lambda: bool(opened))
            preview = opened.pop()
            assert "正在解析" not in panel.status["text"] and "个文件" not in panel.status["text"]
            if sys.platform == "win32" and not run:
                import win32con
                import win32gui

                # 主窗口和子窗口共用窗口类图标，不能给主窗口单独覆盖一张 16 像素的小图。
                for window in (root, preview.window):
                    hwnd = win32gui.GetParent(window.winfo_id())
                    assert win32gui.GetClassLong(hwnd, win32con.GCL_HICON)
                    assert not win32gui.SendMessage(hwnd, win32con.WM_GETICON, win32con.ICON_SMALL, 0)
            assert len(preview.checked) == 2
            assert "加入下载队列" in preview.start["text"]
            assert all(preview.tree.item(str(i), "text").strip().startswith(f"{y} 年度") for i, y in enumerate(YEARS))
            preview.start.invoke()
            assert not preview.query.trace_info()
            wait_for(lambda: panel.queue.batch is not before and not panel.active)
            assert len(panel.queue.batch) == 2 and requests.call_count == 2
            assert all(task["skipped"] == bool(run) and not task["failed_reason"] for task in panel.queue.batch)
            assert panel.manager is None or not panel.manager.window.winfo_viewable()
            assert panel.next["text"] == "预览文件"
            assert not win.selection.items and panel.selected["text"] == "已选 0 项"
            assert panel.next.instate(["disabled"]) and panel.clear["text"] == "撤销"
            panel.clear.invoke()
            assert len(win.selection.items) == 2 and panel.next.instate(["!disabled"])
            assert len(panel.queue.batch) == 2
            assert panel.action["text"] in ("查看队列", "查看结果")
            if run:
                assert "已存在" in panel.status["text"]
            panel.action.invoke()
            root.update()
            assert panel.manager.window.winfo_exists()
            panel.manager.window.withdraw()

    with patch.object(download_panel.messagebox, "askokcancel", return_value=False) as confirm, \
         patch.object(panel.queue, "start") as start:
        submitted = frozenset(win.selection.items)
        assert panel._start([task["resource"] for task in panel.queue.batch], str(directory), "replace", submitted=submitted)
        wait_for(lambda: not panel.active)
        assert submitted == win.selection.items.keys()
        assert confirm.call_args.kwargs == {"default": "cancel", "parent": root}
        assert panel.status["text"] == "已取消覆盖"
        start.assert_not_called()

    files = sorted(directory.rglob("*.pdf"))
    assert len(files) == 2 and not list(directory.rglob("*.tmp"))
    for i, file in enumerate(files):
        assert str(YEARS[i]) in file.name and len(PdfReader(file).pages) == i + 1

    # 即使工作线程在用户点取消后仍发回一份完整结果，也不能弹出预览或开始下一批。
    started = Event()

    def delayed(_urls, _options, *, cancel, **_kwargs):
        started.set()
        cancel.wait(5)
        return Resolution(files=[panel.queue.batch[0]["resource"]])

    with patch.object(resolver, "resolve_many", delayed), patch.object(download_panel, "PreviewWindow") as preview:
        panel.next.invoke()
        wait_for(started.is_set)
        assert panel.next.name == "cancel" and panel.next["image"]
        with patch.object(app.messagebox, "askokcancel", return_value=False) as confirm:
            win.close()
            assert confirm.call_args.kwargs == {"default": "cancel", "parent": root}
            assert not runtime.exit_requested and panel.active
        panel.next.invoke()
        wait_for(lambda: not panel.active)
        preview.assert_not_called()
        assert not panel.next["image"]
        assert "已取消" in panel.status["text"]
    check_append_and_retry(win, directory / "queue", wait_for)
    assert not errors
    win.close()


def test_desktop_years_preview_download_and_cancel(tmp_path):
    result = subprocess.run([sys.executable, str(Path(__file__).resolve()), str(tmp_path / "downloads")],
                            capture_output=True, text=True, timeout=45)
    if result.returncode == 77:
        pytest.skip("图形显示服务不可用")
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    try:
        root = app.create_root({"theme": "light"})
    except tk.TclError as error:
        if "no display name" in str(error) or "couldn't connect to display" in str(error):
            raise SystemExit(77)
        raise
    root.attributes("-alpha", 0.0)
    initialize = tk.Toplevel.__init__

    def transparent(widget, *args, **kwargs):
        initialize(widget, *args, **kwargs)
        widget.attributes("-alpha", 0.0)

    with patch.object(tk.Toplevel, "__init__", transparent), \
         patch.object(catalog.ResourceHelper, "read_cache", return_value=books()), \
         patch.object(catalog.ResourceHelper, "cache_fresh", return_value=True), \
         patch.object(api, "_json", side_effect=metadata), \
         patch.object(config, "save_config") as save:
        exercise(root, Path(sys.argv[1]))
        assert save.call_count == 2
