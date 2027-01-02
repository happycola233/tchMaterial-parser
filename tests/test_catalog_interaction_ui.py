"""用真实 Tk 事件检查教材、分组和课时。目录、封面及课时数据全部在内存中生成。"""

import os
from pathlib import Path
import sys
import tempfile
import time
import tkinter as tk
from tkinter import ttk
from unittest.mock import patch

from PIL import Image

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.tchmaterial_parser import catalog, lessons
from src.tchmaterial_parser.library import CatalogSnapshot
from src.tchmaterial_parser.ui import bookshelf, runtime, theme
from src.tchmaterial_parser.ui.catalog_view import CatalogView
from src.tchmaterial_parser.ui.resource_tree import ResourceTree
from src.tchmaterial_parser.ui.selection import Selection, edit_links


def branch(names, children):
    for name in reversed(names):
        children = {name: {"display_name": name, "children": children}}
    return children


def books():
    grades = {}
    for grade in "一二三四五六":
        title = grade + "年级"
        grades.update(branch([title], {
            title + volume: {"display_name": title + volume, "year": 2026,
                             "custom_properties": {"thumbnails": ["https://example.invalid/cover.png"]}}
            for volume in ("上册", "下册")
        }))
    return branch(["电子教材", "小学", "语文", "示例版"], grades)


def exercise(root, fetch):
    errors = []
    root.report_callback_exception = lambda _, error, _tb: errors.append(error)
    selection = Selection(lambda: ui.refresh_selection())
    ui = CatalogView(root, selection, lambda: None)
    ui.pack(expand=True, fill="both")
    ui.catalogs["books"] = CatalogSnapshot(books())
    ui.catalogs["national"] = CatalogSnapshot(branch(["自主学习", "小学", "一年级", "语文"], {
        "course": {"display_name": "语文一年级上册", "resource_type_code": "teachingmaterials"},
    }))
    ui.select("books")
    root.deiconify()
    tree, shelf = ui.tree.view, ui.shelf.canvas

    def update():
        root.update()
        assert not errors, errors

    def wait_for(ready):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            update()
            if ready():
                return
            time.sleep(0.01)
        raise AssertionError(ui.message.cget("text"))

    # Tk 按时间和位置识别双击。各组点击之间留出间隔，不依赖跑测试的机器速度。
    stamp = 0

    def click(widget, x, y, *, double=False):
        nonlocal stamp
        stamp += 1000
        for _ in range(2 if double else 1):
            stamp += 60
            widget.event_generate("<ButtonPress-1>", x=x, y=y, time=stamp)
            widget.event_generate("<ButtonRelease-1>", x=x, y=y, time=stamp + 20)
        update()

    def row(key, offset=None, *, double=False):
        x, y, _, h = tree.bbox(key, "#0")
        click(tree, tree.winfo_width() - 25 if offset is None else x + runtime.scaled(offset), y + h // 2, double=double)

    def key(widget, name):
        widget.focus_set()
        event = f"<KeyPress-{name}>"
        if root.focus_get() != widget:
            # 透明窗口在后台时 Tk 会丢弃按键。用虚拟事件派发同一绑定，避免抢占桌面焦点。
            command = widget.bind(event) or widget.bind_class(widget.winfo_class(), event)
            assert command, name
            event = "<<CatalogTestKey>>"
            root.tk.call("bind", widget, event, command.replace("%K", name))
        widget.event_generate(event)
        update()

    def check_shelf(title):
        # 仅检查 rows 会漏掉视图已切换、画布却没有映射或重绘的回归。
        assert shelf.winfo_viewable() and not tree.winfo_ismapped()
        assert title in [shelf.itemcget(i, "text") for i in shelf.find_all() if shelf.type(i) == "text"]

    def show_tree():
        ui.toggle_view.invoke()
        update()
        assert tree.winfo_viewable() and not shelf.winfo_ismapped()
        assert list(ui.tree.leaves.values()) == ui.rows
        first = next(iter(ui.tree.leaves))
        assert tree.bbox(first, "#0")
        return first

    def search(text):
        ui.search.delete(0, "end")
        ui.search.insert(0, text)
        wait_for(lambda: ui.search_timer is None)

    update()
    wait_for(lambda: ui.shelf.covers and not ui.shelf.pending)
    check_shelf("一年级上册")
    cover = ui.rows[0].cover
    ui.shelf.covers[cover] = None
    count = bookshelf.load_cover.call_count
    ui.shelf.refresh()
    update()
    assert bookshelf.load_cover.call_count == count
    with patch.object(catalog.ResourceHelper, "refresh", return_value=books()):
        ui.refresh_button.invoke()
        wait_for(lambda: not ui.loading and not ui.shelf.pending)
        assert ui.shelf.covers[cover] is not None and bookshelf.load_cover.call_count == count + 1
        ui.refresh_button.invoke()
        wait_for(lambda: not ui.loading)
        assert bookshelf.load_cover.call_count == count + 1
    # 先在多屏结果中向下滚，再将窗口放大到足以显示两排。即使滚动条隐藏，
    # Tk 也可能把画布原点滚成负值，所以同时检查实际内容坐标。
    assert ui.shelf.scroll.winfo_ismapped()
    shelf.event_generate("<MouseWheel>", delta=-120)
    update()
    assert shelf.canvasy(0) > 0
    # 书架恰好能排六列。已经显示的滚动条不应挤出第三排。
    margin = root.winfo_width() - ui.shelf.winfo_width()
    root.geometry(f"{margin + 6 * runtime.scaled(154)}x800")
    update()
    assert ui.shelf.columns == 6 and len(ui.rows) == 12
    for delta in (120, 120, -120):
        shelf.event_generate("<MouseWheel>", delta=delta)
        update()
        assert shelf.canvasy(0) == 0 and shelf.yview() == (0.0, 1.0)
        assert not ui.shelf.scroll.winfo_ismapped()
    root.geometry("920x650")
    update()
    assert ui.shelf.scroll.winfo_ismapped()
    first, second = ui.rows[:2]

    # 在封面、勾选框和两张卡片之间移动时，都应保留书架原有的普通指针。
    def hover(x, y, index):
        shelf.event_generate("<Motion>", x=x, y=y)
        assert str(shelf.cget("cursor")) in ("", "arrow")
        update()
        assert ui.shelf.hover == index
        assert str(shelf.cget("cursor")) in ("", "arrow")

    tile, stride = ui.shelf.tile, ui.shelf.stride

    def cover_positions():
        return [shelf.coords(i) for i in shelf.find_all() if shelf.type(i) in ("image", "text")]

    # 等待可能的动画帧，封面、勾选框和文字在整个悬停过程中都应留在原位。
    positions = cover_positions()
    with patch.object(runtime, "animations", True):
        hover(tile // 2, stride // 2, 0)
        assert cover_positions() == positions
        ready = tk.BooleanVar(root)
        root.after(120, ready.set, True)
        root.wait_variable(ready)
        assert cover_positions() == positions
    click(shelf, tile // 2, stride // 2, double=True)
    assert list(selection.items) == [first.url]
    hover(tile - runtime.scaled(22), runtime.scaled(18), 0)
    hover(tile, stride // 2, -1)
    hover(tile * 3 // 2, stride // 2, 1)
    hover(tile // 2, stride // 2, 0)
    assert list(selection.items) == [first.url]
    key(shelf, "Right")
    key(shelf, "space")
    assert list(selection.items) == [first.url, second.url]
    key(shelf, "Return")
    assert list(selection.items) == [first.url]

    leaf = show_tree()
    group = tree.parent(leaf)
    assert ui.tree.states[group] == "partial"
    # Tab 进入列表时要看得出空格会作用于哪一行，键盘定位本身不改变任何勾选。
    tree.event_generate("<<TraverseIn>>")
    update()
    assert tree.selection() == (tree.focus(),) and list(selection.items) == [first.url]
    row(leaf)  # 行末空白处与文字处都能点选。
    assert not selection.items and not tree.selection()
    tree.event_generate("<<TraverseIn>>")
    update()
    assert tree.selection() == (leaf,) and not selection.items
    key(tree, "space")
    assert list(selection.items) == [first.url]
    key(tree, "space")
    row(leaf, 80, double=True)
    assert list(selection.items) == [first.url] and not tree.selection()
    row(group, 80, double=True)
    assert not tree.item(group, "open") and not tree.bbox(leaf)
    assert list(selection.items) == [first.url]
    row(group, 32)
    assert not tree.item(group, "open") and ui.tree.states[group] == "checked"
    assert list(selection.items) == [first.url, second.url]
    row(group, 32, double=True)
    assert not selection.items and not tree.item(group, "open")
    row(group, 9)
    assert tree.item(group, "open") and not selection.items
    opened = tree.item(group, "image")
    key(tree, "Left")
    assert not tree.item(group, "open") and tree.item(group, "image") != opened
    key(tree, "Right")
    assert tree.item(group, "open") and tree.item(group, "image") == opened
    key(tree, "space")
    assert list(selection.items) == [first.url, second.url]
    key(tree, "Down")
    assert tree.focus() == leaf
    key(tree, "Return")
    assert list(selection.items) == [second.url]

    for mode in ("light", "dark"):
        theme.apply_theme(mode)
        ui.toggle_view.invoke()
        update()
        check_shelf("一年级上册")
        search("不存在的学科")
        assert not ui.rows and ui.message.winfo_viewable() and not shelf.winfo_ismapped()
        search("语文 六年级")
        assert len(ui.rows) == 2
        check_shelf("六年级上册")
        shelf.event_generate("<MouseWheel>", delta=120)
        update()
        assert shelf.canvasy(0) == 0 and not ui.shelf.scroll.winfo_ismapped()
        show_tree()
        search("小学 语文")
        assert len(ui.tree.leaves) == len(ui.rows) == 12
        assert tree.bbox(next(iter(ui.tree.leaves)))
        assert list(selection.items) == [second.url]

    ui.select("national")
    update()
    row(next(iter(ui.tree.leaves)))
    wait_for(lambda: bool(ui.chapter_rows))
    fetch.assert_called_once_with("national", "course", revalidate=False)
    assert ui.chapter_bar.winfo_viewable() and list(selection.items) == [second.url]
    lesson = ui.rows[0]
    chapters = ui.chapter_tree.view
    x, y, width, height = chapters.bbox(next(iter(ui.chapter_tree.leaves)))
    click(chapters, x + 84, y + height // 2)
    assert list(selection.items) == [second.url, lesson.url]
    ui.back()
    assert "已选 1 项" in tree.item(next(iter(ui.tree.leaves)), "text")
    ui.toggle_view.invoke()
    update()
    check_shelf("语文一年级上册")
    click(shelf, ui.shelf.tile // 2, ui.shelf.stride // 2)
    wait_for(lambda: bool(ui.chapter_rows))
    assert fetch.call_count == 2
    assert ui.chapter_tree.states[next(iter(ui.chapter_tree.leaves))] == "checked"
    search("第一课")
    for failure in (None, OSError("模拟断网")):
        fetch.side_effect = failure
        ui.refresh_button.invoke()
        wait_for(lambda: ui.refresh_button.instate(["!disabled"]))
        fetch.assert_called_with("national", "course", revalidate=True)
        assert ui.query.get() == "第一课" and ui.rows == [lesson]
        assert ui.chapter_tree.states[next(iter(ui.chapter_tree.leaves))] == "checked"
        assert ("更新失败" in ui.note["text"]) == bool(failure)
    fetch.side_effect = None

    # 在多页结果的中间选册，跨单元勾选。回去时，列表与封面都应停在原处。
    selection.replace({})
    ui.catalogs["prepare"] = CatalogSnapshot(branch(["教师备课", "小学", "语文", "示例版"], {
        f"book-{n}": {"display_name": f"示例教材第 {n} 册", "resource_type_code": "teachingmaterials",
                      "url": f"https://example.invalid/book/{n}"} for n in range(52)
    }))
    fetch.return_value = {
        f"unit-{i}": {"display_name": f"单元 {i}", "children": branch(["第一课", "示例课"], {
            str(j): {"display_name": f"课时 {j}", "url": f"https://example.invalid/{i}/{j}"} for j in (1, 2)
        })} for i in (1, 2)
    }
    ui.select("prepare")
    update()
    search("示例教材")
    shelf.yview_moveto(0.5)
    update()
    offset = shelf.canvasy(0)
    assert offset > 0
    click(shelf, ui.shelf.tile // 2, ui.shelf.stride // 2)
    wait_for(lambda: len(ui.chapter_rows) == 4)
    course = ui.course
    assert course == ui.shelf.rows[ui.shelf.cursor]
    back, = (w for w in ui.chapter_bar.winfo_children() if isinstance(w, ttk.Button))
    assert back.cget("text").strip() == "返回选册" and back.cget("image")
    selected = ui.chapter_rows[:]
    selection.toggle(selected)
    search("课时 1")
    back.invoke()
    update()
    assert ui.query.get() == "示例教材" and shelf.canvasy(0) == offset
    check_shelf("已选 4 项")
    assert selection.course_counts == {course.url: 4}

    show_tree()
    key = next(k for k, item in ui.tree.leaves.items() if item == course)
    assert "已选 4 项" in tree.item(key, "text")
    tree.see(key)
    update()
    position = tree.yview()
    assert position[0] > 0
    row(key)
    wait_for(lambda: len(ui.chapter_rows) == 4)
    assert ui.course == course and set(ui.chapter_tree.leaves.values()) == set(selected)
    back.invoke()
    update()
    assert tree.yview() == position and tree.focus() == key and tree.bbox(key)
    assert tree.item(tree.parent(key), "open")

    # 同一册中的两个单元共享一个根。修改草稿不会丢掉目录或改变下载顺序。
    with patch.object(tk.Toplevel, "deiconify"):
        editor = edit_links(root, selection, append=False)
    dialog = editor.winfo_toplevel()
    container, = dialog.winfo_children()
    picked, = (w for w in container.winfo_children() if isinstance(w, ResourceTree))
    parent, = picked.view.get_children()
    assert course.title in picked.view.item(parent, "text")
    units = picked.view.get_children(parent)
    assert [picked.view.item(k, "text").strip() for k in units] == ["单元 1", "单元 2"]
    picked.view.focus(units[0])
    picked._activate()
    assert selection.course_counts == {course.url: 4} and len(picked.selection.items) == 2
    apply, = (w for f in container.winfo_children() for w in f.winfo_children()
              if isinstance(w, ttk.Button) and w.cget("text") == "应用")
    apply.invoke()
    update()
    assert list(selection.items.values()) == selected[2:]
    assert "已选 2 项" in tree.item(key, "text")
    selection.undo()
    assert "已选 4 项" in tree.item(key, "text")
    selection.replace({})
    assert "已选" not in tree.item(key, "text")
    update()


def test_catalog_interaction(run_tk):
    run_tk(timeout=60)


if __name__ == "__main__":
    try:
        root = tk.Tk()
    except tk.TclError as error:
        if "no display name" in str(error) or "couldn't connect to display" in str(error):
            raise SystemExit(77)
        raise
    root.withdraw()
    root.attributes("-alpha", 0.0)
    root.overrideredirect(True)
    root.geometry("920x650")
    runtime.bind_root(root)
    theme.bind_font_family(theme.pick_ui_font_family())
    theme.apply_theme("light")
    chapters = branch(["第一单元"], {"lesson": {"display_name": "第一课", "url": "https://example.invalid/lesson"}})
    try:
        workspace = Path(__file__).resolve().parents[1] / ".tmp"
        workspace.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=workspace) as folder, \
             patch.dict(os.environ, TCHMATERIAL_CACHE_DIR=folder), \
             patch.object(bookshelf, "load_cover", return_value=Image.new("RGB", (100, 132))), \
             patch.object(lessons, "fetch_lesson_tree", return_value=chapters) as fetch:
            exercise(root, fetch)
    finally:
        runtime.app_closing = True
        root.destroy()
