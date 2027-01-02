"""文件预览交互，隔离 Tk 状态，不使用真实对话框、目录或剪贴板。"""

import os
from pathlib import Path
import sys
import tempfile
import tkinter as tk
from unittest.mock import Mock, patch

import pytest

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.tchmaterial_parser import api, cache, resolver, updates
from src.tchmaterial_parser.models import Resolution, ResourceInfo, Section, VideoVariant
from src.tchmaterial_parser.ui import media_tools, preview, runtime, settings, theme, widgets


def sample():
    variants = (
        VideoVariant("https://example.invalid/video", "mp4", 0, "", 720),
        VideoVariant("https://example.invalid/high", "mp4", 0, "hls", 1080),
        VideoVariant("https://example.invalid/low", "webm", 4096, "", 360),
    )
    return Resolution(
        files=[
            ResourceInfo("数学/教材", "https://example.invalid/file", "pdf", [{"title": "章节"}],
                         relative_dir=("小学", "数学"), role="教材", size=2048, note="PDF 预览版",
                         mapping_url="https://example.invalid/map"),
            ResourceInfo("课堂视频", variants[0].url, "mp4", [], quality=720, variants=variants, role="课程视频"),
            ResourceInfo("配套听力", "https://example.invalid/audio", "mp3", [], size=1024),
            ResourceInfo("教学课件", "https://example.invalid/slides", "pptx", [], size=1024),
        ],
        warnings=["部分音频暂不可用"],
        errors={"https://example.invalid/?access_token=private-example": "页面加载失败"},
    )


def test_selection_summary_counts_hidden_versions_and_uses_only_selected_links():
    book, video, audio, slides = sample().files
    book = book._replace(mapping_url="https://r1-ndr-private.ykt.cbern.com.cn/outline")
    files = {"a": book, "b": video.with_quality(1080), "c": audio, "d": slides}
    summary = preview._selection_summary(files, {"a", "b"}, ["a"], bookmarks=True, logged_in=False)
    assert "2 / 4" in summary.text and "2.0 KB" in summary.text and "1 项大小未知" in summary.text
    assert summary.links == 1 and summary.hidden == 1 and summary.segmented == 1
    assert summary.mapped and "书签" in summary.login_hint
    for saved, bookmarks in ((True, True), (False, False)):
        summary = preview._selection_summary(files, {"a"}, ["a"], bookmarks=bookmarks, logged_in=saved)
        assert not summary.hidden and not summary.segmented and not summary.login_hint
    summary = preview._selection_summary(files, set(), [], bookmarks=True, logged_in=False)
    assert not summary.mapped and not summary.links and not summary.login_hint


def test_preview_directory_shows_chapter_and_lesson_first():
    file = sample().files[0]._replace(relative_dir=("高中", "化学", "人教版", "反应热", "第二课时"))
    assert preview._file_row(file)[1][-1] == "反应热 / 第二课时"


def test_copyable_urls_excludes_playlists_temporary_links_and_duplicates():
    book, video, audio, slides = sample().files
    files = [book, video.with_quality(1080), book, audio._replace(url=audio.url + "?signature=example"), slides]
    assert preview.copyable_urls(files) == [book.url, slides.url]
    assert preview.copyable_urls([files[1], files[3], book._replace(url="")]) == []


def popup_text(root):
    return next(w for w in descendants(root.grab_current()) if isinstance(w, tk.Text))


def test_quality_switch_falls_back_per_file_and_preserves_checks():
    first = sample().files[1]
    second = ResourceInfo("另一课", "https://example.invalid/other", "mp4", [], quality=480, variants=(
        VideoVariant("https://example.invalid/other", "mp4", 1024, "", 480),
        VideoVariant("https://example.invalid/small", "mp4", 512, "", 240),
    ))
    fixed = ResourceInfo("附件", "https://example.invalid/fixed", "mp4", [], quality=480)
    dialog = preview.PreviewWindow.__new__(preview.PreviewWindow)
    dialog.files = {"0": first, "1": second, "2": fixed}
    dialog.checked = {"1", "2"}
    dialog.quality, dialog.qualities = 0, [0, 360]
    dialog.quality_box, dialog.tree, dialog._summary = Mock(), Mock(), Mock()
    dialog.quality_box.current.return_value = 1
    dialog._change_quality()
    assert dialog.files["0"].file_format == "webm"
    assert [f.quality for f in dialog._selected()] == [240, 480]
    assert dialog.files["2"] is fixed
    assert [call.args[0] for call in dialog.tree.item.call_args_list] == ["0", "1"]
    dialog._change_quality()
    dialog._summary.assert_called_once()
    dialog.quality_box.current.return_value = 0
    dialog._change_quality()
    assert [f.quality for f in dialog.files.values()] == [720, 480, 480]
    assert dialog.checked == {"1", "2"}


def exercise_window(root, scale):
    result = sample()
    start, copy = Mock(return_value=False), Mock(return_value=False)
    original_callback_count = len(theme.theme_actions)

    def open_dialog(data=result, directory="", resolution=0, *, layout=False):
        window = preview.PreviewWindow(root, data, directory, resolution, start, copy)
        if layout:
            root.update()
        callbacks = theme.theme_actions[original_callback_count:]
        assert len(callbacks) == 5
        assert set(callbacks) == {window.search._paint, window._apply_theme, window.select_all._paint,
                                  window.unselect._paint, window.cancel._paint}
        return window

    dialog = open_dialog(layout=True)
    assert dialog.media is None
    assert not dialog.login.winfo_ismapped()
    assert len(dialog.tree.get_children()) == 4
    assert "4 / 4" in dialog.summary.cget("text")
    assert "1 项大小未知" in dialog.summary.cget("text")
    assert "数学／教材.pdf" in dialog.tree.item("0", "text")
    first = dialog.tree.item("0", "values")
    assert "教材" in first and "PDF 预览版" in first and "2.0 KB" in first
    assert "小学" in first[-1]
    assert "MP4 · 720p" in dialog.tree.item("1", "values")
    assert dialog.qualities == [0, 1080, 720, 360]
    assert dialog.bookmarks.get()
    assert dialog.tree.winfo_height() >= runtime.scaled(72)
    for widget in (dialog.detail, dialog.search, dialog.group, dialog.select_all, dialog.unselect,
                   dialog.only, dialog.quality_box, dialog.policy, dialog.bookmark_box, dialog.choose,
                   dialog.start, dialog.copy, dialog.cancel):
        assert widget.winfo_ismapped(), widget
        width, requested = widget.winfo_width(), widget.winfo_reqwidth()
        assert width >= requested - 1, (widget, width, requested)
        x = widget.winfo_rootx() - dialog.window.winfo_rootx()
        y = widget.winfo_rooty() - dialog.window.winfo_rooty()
        assert x >= 0 and x + widget.winfo_width() <= dialog.window.winfo_width()
        assert y >= 0 and y + widget.winfo_height() <= dialog.window.winfo_height()

    dialog.query.set("没有这份附件")
    root.update_idletasks()
    assert not dialog.tree.get_children() and dialog.empty.winfo_ismapped()
    assert all(button.instate(["disabled"]) for button in (dialog.start, dialog.copy, dialog.detail, dialog.only))
    dialog.query.set("课件")
    assert dialog.tree.get_children() == ("3",) and len(dialog.checked) == 4
    assert "筛选外" in dialog.hint.cget("text")
    dialog.only.invoke()
    assert dialog.checked == {"3"}
    dialog.query.set("")
    dialog.select_all.invoke()
    root.update_idletasks()
    assert len(dialog.checked) == 4 and dialog.tree.get_children() == ("0", "1", "2", "3")
    assert not dialog.empty.winfo_ismapped()

    stamp = 0

    def click(key, column="#0", *, checkbox=False, double=False):
        nonlocal stamp
        tree = dialog.tree
        # 低分辨率配合高缩放时可能只露出下一行的顶部，滚到可见再点击。
        tree.see(key)
        root.update()
        x, y, width, height = tree.bbox(key, column)
        x += runtime.scaled(15) if checkbox else width // 2
        y += height // 2
        assert tree.identify_row(y) == key and tree.identify_region(x, y) in ("tree", "cell")
        assert (tree.identify_element(x, y) == "image") == checkbox
        stamp += 1000
        for _ in range(2 if double else 1):
            stamp += 60
            tree.event_generate("<ButtonPress-1>", x=x, y=y, time=stamp)
            tree.event_generate("<ButtonRelease-1>", x=x, y=y, time=stamp + 20)
        root.update()

    # 点击文件名或其他列都可以定位、查看详情，不应取消原先的勾选。
    click("1")
    assert dialog.tree.focus() == "1" and dialog.tree.selection() == ("1",)
    with patch.object(dialog, "_show_text") as show:
        dialog.detail.invoke()
        assert "课堂视频" in show.call_args.args[1][0][0]
        click("2", "type", double=True)
        assert show.call_count == 2 and "配套听力" in show.call_args.args[1][0][0]
        assert len(dialog.checked) == 4
        click("0", checkbox=True, double=True)
        assert show.call_count == 2
    assert "0" not in dialog.checked
    click("0")
    assert "0" not in dialog.checked
    dialog.tree.selection_set(("0", "1"))
    dialog._toggle_selection()
    assert dialog.checked == {"0", "1", "2", "3"}
    issues = next(b for b in descendants(dialog.window) if isinstance(b, widgets.ttk.Button)
                  and b.cget("text") == "查看未加载项")
    # 模拟在预览里打开子窗口。焦点留在文件列表时，Esc 会丢掉整个预览。
    dialog.tree.focus_force()
    root.update()
    issues.invoke()
    notice = root.grab_current()
    assert notice.title() == "部分资源未加载"
    contents = popup_text(root).get("1.0", "end")
    assert "音频暂不可用" in contents and "页面加载失败" in contents
    assert "PDF 预览版" not in contents and "只有部分页面" not in contents
    assert "private-example" not in contents
    root.update()
    assert root.focus_get().winfo_toplevel() is notice
    root.focus_get().event_generate("<Escape>")
    root.update()
    assert not notice.winfo_exists() and len(dialog.checked) == 4
    assert root.grab_current() is dialog.window
    # 无窗口管理器的 Xvfb 关闭弹窗后没有活动窗口。模拟用户再次从预览里操作。
    dialog.tree.focus_force()
    root.update()
    dialog.detail.invoke()
    detail = root.grab_current()
    text = popup_text(root)
    contents = text.get("1.0", "end")
    assert "数学／教材.pdf" in contents and "小学" in contents
    assert "PDF 预览版" in contents and "不代表只有部分页面" in contents
    assert "动画、音视频和交互功能" in contents and "PDF 转换版" not in contents
    assert contents.index("PDF 预览版") < contents.index("保存文件夹")
    assert text.tag_cget("heading", "font") == "AppStrongFont"
    ranges = iter(text.tag_ranges("heading"))
    assert [text.get(a, b) for a, b in zip(ranges, ranges)] == ["数学／教材.pdf", "PDF 预览版", "保存文件夹"]
    assert str(text.cget("state")) == "disabled"
    scrollbar = next(w for w in text.master.winfo_children() if isinstance(w, widgets.ttk.Scrollbar))
    for height, scrollable in ((420, False), (165, True), (420, False)):
        detail.geometry(f"{runtime.scaled(620)}x{runtime.scaled(height)}")
        root.update()
        assert bool(scrollbar.winfo_ismapped()) == scrollable
    assert root.focus_get().winfo_toplevel() is detail
    root.focus_get().event_generate("<Escape>")
    root.update()
    assert not detail.winfo_exists() and root.grab_current() is dialog.window
    assert len(dialog.checked) == 4

    dialog.group.current(list(dialog.groups).index("视频"))
    dialog.group.selection_range(0, "end")
    dialog.group.event_generate("<<ComboboxSelected>>")
    assert not dialog.group.selection_present()
    assert dialog.tree.get_children() == ("1",)
    dialog.unselect.invoke()
    assert dialog.checked == {"0", "2", "3"}
    assert "其他类型的 3 项" in dialog.hint.cget("text")
    dialog.only.invoke()
    assert dialog.checked == {"1"}
    theme.apply_theme("dark" if scale == 1 else "light")
    root.update_idletasks()
    assert dialog.checked == {"1"}
    dialog.copy.invoke()
    copy.assert_called_once_with([result.files[1]])
    assert dialog.window.winfo_exists()
    copy.return_value = True
    dialog.copy.invoke()
    assert dialog.window.winfo_exists() and dialog.checked == {"1"}
    assert "已复制 1 个直链" in dialog.hint.cget("text")
    dialog.window.destroy()

    result.files[0] = result.files[0]._replace(note="PDF 转换版")
    dialog = open_dialog()
    assert dialog.tree.item("0", "values")[3] == "PDF 转换版"
    dialog.detail.invoke()
    contents = popup_text(root).get("1.0", "end")
    assert "PDF 转换版" in contents and "原文档转换" in contents
    assert "未获取到可编辑的原件" in contents and "PDF 预览版" not in contents
    root.grab_current().destroy()
    dialog.unselect.invoke()
    assert dialog.start.instate(["disabled"]) and dialog.copy.instate(["disabled"])
    dialog.select_all.invoke()
    with patch.object(preview.filedialog, "askdirectory", side_effect=["", "synthetic-dir"]):
        dialog.start.invoke()
        start.assert_not_called()
        dialog.choose.invoke()
    dialog.start.invoke()
    start.assert_called_once_with(result.files, "synthetic-dir", "verify")
    assert dialog.window.winfo_exists()
    dialog.bookmark_box.invoke()
    for index, expected in enumerate(("verify", "rename", "skip", "replace")):
        dialog.policy.current(index)
        dialog.policy.selection_range(0, "end")
        dialog.policy.event_generate("<<ComboboxSelected>>")
        assert not dialog.policy.selection_present()
        dialog.start.invoke()
        selected, directory, policy = start.call_args.args
        assert not selected[0].mapping_url and not selected[0].chapters
        assert result.files[0].mapping_url and result.files[0].chapters
        assert selected[1:] == result.files[1:]
        assert policy == expected and directory == "synthetic-dir"
    start.return_value = True
    dialog.start.invoke()
    assert not dialog.window.winfo_exists()

    exercise_quality(root, result)
    private = result.files[0]._replace(url="https://r1-ndr-private.ykt.cbern.com.cn/book.pdf")
    dialog = open_dialog(Resolution(files=[private]), layout=True)
    assert dialog.login.winfo_ismapped() and "部分资源需登录" in dialog.hint["text"]
    assert dialog.start.instate(["!disabled"])
    dialog.login.invoke()
    root.update()
    login = root.grab_current()
    assert login.master is dialog.window and login.title() == "登录管理"
    login.destroy()
    root.update()
    assert root.grab_current() is dialog.window and dialog.checked == {"0"}
    with patch.object(preview.config, "access_token", "example-token"), patch.object(preview.config, "mac_key", "example-key"):
        dialog.window.event_generate("<<CredentialsChanged>>")
        root.update()
        assert not dialog.login.winfo_ismapped()
    dialog.window.destroy()
    if scale == 1.5:
        # 首次显示多行时，文件名列应为右侧滚动条让出宽度，不应多出几像素的横向滚动。
        with patch.object(root, "winfo_screenwidth", return_value=1920):
            dialog = open_dialog(Resolution(files=result.files * 15))
        # 窗口管理器可以限制外窗大小。给实际内容区指定宽度，分别验证宽屏、窄屏和恢复。
        content, = dialog.window.pack_slaves()
        for width, scroll in ((1080, False), (760, True), (1080, False)):
            content.place(width=runtime.scaled(width), relheight=1)
            root.update()
            tree = dialog.tree
            assert content.winfo_width() == runtime.scaled(width)
            assert tree.yview()[1] < 1
            assert tree.xview()[0] == 0
            assert (tree.xview()[1] < 1) == scroll, (tree.winfo_width(), tree.xview())
            assert bool(tree.master.grid_slaves(row=1)) == scroll
        dialog.window.destroy()
    if scale == 1:
        exercise_settings(root)
        # 同一册两个年份可能只有一版有章节页码。只下载另一版时，不应继续提示登录或添加书签。
        older = result.files[0]._replace(year=2025, note="", chapters=[], is_textbook=True,
                                         mapping_url="https://r1-ndr-private.ykt.cbern.com.cn/outline")
        newer = older._replace(year=2026, mapping_url="")
        undated = newer._replace(year=None)
        handout = newer._replace(is_textbook=False)
        dialog = open_dialog(Resolution(files=[older, newer, undated, handout]), layout=True)
        assert dialog.login.winfo_ismapped() and "书签" in dialog.hint["text"], dialog.hint["text"]
        dialog.bookmark_box.invoke()
        root.update()
        assert not dialog.login.winfo_ismapped()
        dialog.bookmark_box.invoke()
        dialog._set_checked(["0"], False)
        root.update()
        assert not dialog.login.winfo_ismapped() and not dialog.bookmark_box.winfo_ismapped()
        for key in ("1", "2", "3"):
            dialog.tree.focus(key)
            dialog._show_file()
            text = popup_text(root).get("1.0", "end")
            assert ("未找到这一版的章节页码" in text) == (key != "3")
            root.grab_current().destroy()
        dialog._set_checked(["0"], True)
        root.update()
        assert dialog.bookmark_box.winfo_ismapped() and dialog.bookmarks.get()
        dialog.window.destroy()
    dialog = open_dialog(Resolution(errors={"sample": "测试失败"}), resolution=720)
    assert dialog.quality_box.instate(["disabled"])
    assert dialog.start.instate(["disabled"]) and dialog.copy.instate(["disabled"])
    assert dialog.bookmark_box.instate(["disabled"])
    dialog.window.destroy()
    assert len(theme.theme_actions) == original_callback_count


def exercise_document_versions(root):
    topic = "https://basic.smartedu.cn/tchMaterial/detail?contentType=thematic_course&contentId=topic"

    def file(name, fmt, flag, size):
        return {"ti_storage": f"https://example.invalid/{name}", "ti_format": fmt,
                "ti_file_flag": flag, "ti_size": size}

    slides = file("source", "pptx", "source", 100)
    pdf = file("preview", "pdf", "pdf", 40)
    mapping = file("pages", "json", "ebook_mapping", 25)
    listing = [
        {"id": "both", "title": "课件", "ti_items": [pdf, slides, mapping]},
        {"id": "converted", "title": "教案", "ti_items": [pdf]},
        {"id": "source", "title": "演示", "ti_items": [slides]},
    ]

    with patch.object(api, "_json", side_effect=[{"title": "专题"}, listing] * 2) as request:
        default = resolver.resolve_many([topic])
        pdf_only = resolver.resolve_many([topic], resolver.Options(formats=resolver.parse_formats("pdf")))
        start = Mock(return_value=False)
        dialog = preview.PreviewWindow(root, default, "folder", 0, start, Mock())
        root.update()

        def choose(group):
            dialog.group.current(list(dialog.groups).index(group))
            dialog.group.event_generate("<<ComboboxSelected>>")
            root.update()

        assert [f.file_format for f in dialog._selected()] == ["pptx", "pdf", "pptx"]
        assert not dialog.bookmark_box.winfo_ismapped()
        choose("PDF")
        assert dialog.visible == ["0", "1"] and len(dialog.checked) == 3
        assert "PDF 预览版" in dialog.tree.item("0", "values")
        assert "PDF 转换版" in dialog.tree.item("1", "values")
        assert "note" in dialog.tree.cget("displaycolumns")
        assert dialog.bookmark_box.winfo_ismapped() and dialog.bookmarks.get()
        dialog.only.invoke()
        assert dialog._selected() == pdf_only.files
        assert [f.size for f in dialog._selected()] == [40, 40]
        choose("全部类型")
        dialog.start.invoke()
        start.assert_called_once_with(pdf_only.files, "folder", "verify")
        choose("演示文稿")
        assert dialog.files["0"] == default.files[0] and dialog.checked == {"0", "1"}
        assert not dialog.bookmark_box.winfo_ismapped()
        assert request.call_count == 4
        dialog.window.destroy()


def exercise_playlist_details(root, dialog):
    dialog.tree.focus("1")
    result = preview.transfer.PlaylistCheck(37, True)
    with patch.object(preview.transfer, "check_playlist", return_value=result) as check, \
         patch.object(runtime, "thread_it", side_effect=lambda target: target()):
        dialog.detail.invoke()
        details = root.grab_current()
        widgets = [child for frame in details.winfo_children() for child in frame.winfo_children()]
        text = next(w for w in widgets if isinstance(w, tk.Text))
        button = next(b for w in widgets for b in w.winfo_children() if b.cget("text") == "检查播放清单")
        check.assert_not_called()
        button.invoke()
        root.update_idletasks()
        assert result.message in text.get("1.0", "end")
        selected, cancel = check.call_args.args
        assert selected.quality == 1080 and not cancel.is_set()
        button.invoke()
        details.destroy()
        root.update_idletasks()
        assert cancel.is_set() and root.grab_current() is dialog.window


def exercise_quality(root, result):
    start, copy = Mock(return_value=False), Mock(return_value=False)
    dialog = preview.PreviewWindow(root, result, "original-folder", 1080, start, copy)
    root.update()
    assert dialog.quality_box.get() == "1080p"
    assert "MP4 · 1080p · HLS" in dialog.tree.item("1", "values")
    assert dialog.media.winfo_ismapped() and dialog.media.omit.winfo_ismapped()
    assert dialog.start.instate(["disabled"]) and not dialog.copy.instate(["disabled"])
    assert dialog.media.action.cget("text") == "安装组件…"
    assert dialog.copy.cget("text") == "复制直链（3）"
    assert dialog.tree.winfo_height() >= runtime.scaled(68)
    assert dialog.media.title.winfo_width() >= runtime.scaled(210)
    assert dialog.media.action.winfo_width() >= dialog.media.action.winfo_reqwidth() - 1
    assert dialog.media.omit.winfo_width() >= dialog.media.omit.winfo_reqwidth() - 1
    dialog.start.invoke()
    start.assert_not_called()
    dialog._set_checked(("0", "2", "3"), False)
    assert dialog.copy.instate(["disabled"]) and not dialog.media.omit.winfo_manager()
    assert "不可复制" in dialog.hint.cget("text")
    dialog.copy.invoke()
    copy.assert_not_called()
    dialog.select_all.invoke()
    exercise_playlist_details(root, dialog)
    dialog._set_checked(("2", "3"), False)
    dialog.directory.set("chosen-folder")
    dialog.policy.current(1)
    dialog.bookmark_box.invoke()
    dialog.group.current(list(dialog.groups).index("PDF"))
    dialog.group.event_generate("<<ComboboxSelected>>")
    dialog.media.omit.invoke()
    assert dialog.checked == {"0"} and not dialog.media.winfo_manager()
    assert not dialog.start.instate(["disabled"])
    dialog._set_checked(("1",), True)
    assert dialog.checked == {"0", "1"} and dialog.media.winfo_manager()

    def choose_quality(value):
        dialog.quality_box.current(dialog.qualities.index(value))
        dialog.quality_box.event_generate("<<ComboboxSelected>>")
        assert dialog.window.winfo_exists() and root.grab_current() is dialog.window
        assert dialog.checked == {"0", "1"}
        assert dialog.directory.get() == "chosen-folder"
        assert not dialog.bookmarks.get() and dialog.policy.current() == 1

    choose_quality(360)
    assert not dialog.media.winfo_manager()
    assert dialog.tree.get_children() == ("0",)
    assert dialog.tree.focus() == "0" and dialog.tree.selection() == ("0",)
    assert "6.0 KB" in dialog.summary.cget("text") and "未知" not in dialog.summary.cget("text")
    assert "课堂视频 [360p].webm" in dialog.tree.item("1", "text")
    assert dialog.tree.item("1", "values")[1:3] == ("WEBM · 360p", "4.0 KB")
    start.assert_not_called()
    copy.assert_not_called()
    selected = [result.files[0], result.files[1].with_quality(360)]
    dialog.copy.invoke()
    copy.assert_called_once_with(selected)
    dialog.start.invoke()
    without_bookmarks = selected[0]._replace(mapping_url="", chapters=[])
    start.assert_called_once_with([without_bookmarks, selected[1]], "chosen-folder", "rename")
    assert result.files[1].quality == 720

    dialog.group.current(list(dialog.groups).index("视频"))
    dialog.group.event_generate("<<ComboboxSelected>>")
    dialog.detail.invoke()
    details = popup_text(root).get("1.0", "end")
    assert all(value in details for value in ("课堂视频 [360p].webm", "WEBM · 360p", "4.0 KB", "chosen-folder"))
    root.grab_current().destroy()
    choose_quality(0)
    assert dialog.tree.get_children() == ("1",) and dialog.tree.focus() == "1"
    assert dialog.files["1"] == result.files[1]
    assert "1 项大小未知" in dialog.summary.cget("text")
    assert "课堂视频 [720p].mp4" in dialog.tree.item("1", "text")
    choose_quality(1080)
    assert dialog.media.winfo_manager() and dialog.start.instate(["disabled"])
    if runtime.ui_scale == 1:
        exercise_install(root, dialog.media)
        assert not dialog.media.winfo_manager()
        assert dialog.checked == {"0", "1"} and dialog.directory.get() == "chosen-folder"
        assert not dialog.bookmarks.get() and dialog.policy.current() == 1
        assert dialog.group.get().startswith("视频") and not dialog.start.instate(["disabled"])
        start.assert_called_once()
        dialog.start.invoke()
        expected = [without_bookmarks, result.files[1].with_quality(1080)]
        assert start.call_args.args == (expected, "chosen-folder", "rename")
    dialog.window.destroy()


def descendants(parent):
    for child in parent.winfo_children():
        yield child
        yield from descendants(child)


def exercise_install(root, panel):
    workers = []

    def defer(*, target, daemon):
        assert not daemon
        return Mock(start=lambda: workers.append(target))

    owner = panel.winfo_toplevel()
    with patch.object(media_tools, "Thread", side_effect=defer), \
         patch.object(media_tools.media_tool, "install_ffmpeg", return_value="synthetic") as install:
        panel.action.invoke()
        installer = root.grab_current()
        assert isinstance(installer, media_tools._Installer)
        text = " ".join(str(w.cget("text")) for w in descendants(installer) if isinstance(w, preview.ttk.Label))
        assert all(word in text for word in ("PyPI", "files.pythonhosted.org", "MP4", "临时文件", "管理员", "系统设置"))
        assert preview.format_bytes(panel.package.size) in text
        assert preview.format_bytes(panel.package.binary_size) in text
        install.assert_not_called()
        installer.stop.invoke()
        assert root.grab_current() is owner and not panel.ready
        panel.action.invoke()
        installer = root.grab_current()
        installer.install.invoke()
        assert installer.stop.cget("text") == "取消安装" and installer.install.instate(["disabled"])
        workers.pop()()
        root.update_idletasks()
        install.assert_called_once()
        assert not installer.winfo_exists() and root.grab_current() is owner
        assert panel.ready and panel.action.cget("text") == "已就绪"


def exercise_cache_settings(root):
    folder = cache.directory("covers", create=True)
    image = folder / ("0" * 64 + ".png")
    image.write_bytes(b"image")
    book = cache.catalog_path("books")
    book.write_bytes(b"{}")
    index = folder.parent / "downloads.sqlite3"
    index.write_bytes(b"keep")
    cleared = Mock()
    settings.show_settings("synthetic", False, Mock(), cleared)
    window = root.grab_current()
    window.geometry(f"{runtime.scaled(426)}x{runtime.scaled(235)}")
    root.update()
    panel = next(w for w in descendants(window) if isinstance(w, settings.CacheTools))
    assert "5.0" in panel.details["covers"]["text"] and "2.0" in panel.details["catalogs"]["text"]
    for button in panel.buttons.values():
        assert button.winfo_ismapped() and button.winfo_width() >= button.winfo_reqwidth()
        assert button.winfo_x() + button.winfo_width() <= panel.winfo_width()
        assert button["takefocus"] != "0"
    with patch.object(settings, "open_folder") as launch:
        panel._open()
        launch.assert_called_once_with(str(folder.parent.absolute()))
    with patch.object(settings.messagebox, "askyesno", side_effect=[False, True, True]):
        panel.buttons["covers"].invoke()
        cleared.assert_not_called()
        assert image.exists()
        for group in ("covers", "catalogs"):
            panel.buttons[group].invoke()
            root.update()
            cleared.assert_called_with(group)
            assert panel.buttons[group].instate(["disabled"])
            assert "暂无缓存" in panel.details[group]["text"] and "已清除 1 个文件" in panel.note["text"]
            assert not image.exists() and book.exists() == (group == "covers")
    assert index.read_bytes() == b"keep"
    # 统计任务返回前关闭设置，回调不能更新已经销毁的控件。
    panel._update()
    window.destroy()
    root.update()


def exercise_settings(root):
    saved = Mock()
    settings.show_settings("synthetic", False, saved)
    window = root.grab_current()
    root.update()
    canvas = next(w for w in descendants(window) if isinstance(w, tk.Canvas))
    body, = canvas.winfo_children()
    # macOS 可能限制外窗高度。按正文所需高度调整滚动区域，确保测到完整显示、缩小和恢复。
    area = canvas.master
    layout = area.pack_info()
    full_height = body.winfo_reqheight()
    for height in (full_height, full_height // 2, full_height):
        area.place(relwidth=1, height=height)
        root.update()
        assert canvas.winfo_height() == height
        canvas.event_generate("<MouseWheel>", delta=-120)
        root.update()
        if height < full_height:
            overflow = body.winfo_height() - height
            assert 0 < canvas.canvasy(0) <= overflow
            canvas.yview_moveto(1)
            root.update()
            assert canvas.canvasy(0) == overflow
        else:
            assert canvas.canvasy(0) == 0 and canvas.yview() == (0.0, 1.0)
    area.pack(**layout)
    root.update()
    panel = next(w for w in descendants(window) if isinstance(w, media_tools.MediaTools))
    assert panel.package is not None and panel.action.cget("text") == "安装组件…"
    panel.action.invoke()
    installer = root.grab_current()
    assert installer.master is window
    installer.stop.invoke()
    assert root.grab_current() is window

    def button(name):
        return next(b for b in descendants(window) if isinstance(b, (widgets.ttk.Button, widgets.ttk.Checkbutton))
                    and b["text"] == name)

    # 手动检查和保存偏好是两个独立动作。关闭更新窗口后，设置页上的修改应当还在。
    automatic = button("启动时检查更新")
    automatic.invoke()
    with patch.object(updates, "check_for_updates", return_value=updates.Release("v5.0")) as check, \
         patch.object(updates, "download_update") as download, patch.object(settings, "save_config") as write:
        button("检查更新").invoke()
        root.update()
        child = root.grab_current()
        assert child.title() == "检查更新" and child.master is window and window.winfo_viewable()
        check.assert_called_once()
        download.assert_not_called()
        root.tk.call(child.protocol("WM_DELETE_WINDOW"))
        assert root.grab_current() is window and automatic.instate(["selected"])
        write.assert_not_called()
        saved.assert_not_called()
        button("保存").invoke()
        saved.assert_called_once_with("synthetic", True)
        assert write.call_count == 1 and write.call_args.kwargs["check_updates"] == "1"
        check.assert_called_once()


def exercise_grouped_preview(root):
    # 和跨年度英语教材同样的形状。只用虚构的文件信息，测试不访问平台。
    files = []
    title = "英语 七年级上册"
    for year, count in ((2024, 67), (2025, 91), (2026, 90)):
        book = Section(str(year), title, "book")
        album = Section("audio", "配套音频", "audio")
        base = f"https://example.invalid/{year}"
        files.append(ResourceInfo(title, base, "pdf", [], year=year, size=1024, sections=(book,)))
        for i in range(count):
            track = "精听" if i < 3 else "朗读"
            files.append(ResourceInfo(f"{title} - {track} {i}", f"{base}/{i}", "mp3", [],
                                      year=year, size=1024 if i else 0, sections=(book, album)))
    start, copy = Mock(return_value=False), Mock(return_value=False)
    dialog = preview.PreviewWindow(root, Resolution(files), "dest", 0, start, copy)
    tree = dialog.tree
    root.update()
    books = tree.get_children()
    assert len(books) == 3 and len(dialog.checked) == 251
    assert not dialog.quality_box.winfo_ismapped() and not dialog.bookmark_box.winfo_ismapped()
    assert tree.xview() == (0., 1.)
    for key, year in zip(books, ("2024", "2025", "2026")):
        assert year in tree.item(key, "text") and tree.item(key, "open")
        pdf, audio = tree.get_children(key)
        assert tree.item(pdf, "text").strip() == "教材正文"
        assert tree.item(audio, "text").strip() == "配套音频" and not tree.item(audio, "open")
    book = books[0]
    pdf, album = tree.get_children(book)
    assert tree.set(album, "size").startswith("≥ ") and len(tree.members[album]) == 67
    assert "英语" not in tree.item("1", "text")

    # 分组时隐藏了类型和目录列，实际拖动的是 “文件 | 格式 / 已选 | 大小”。
    def drag_separator(column, distance, stamp):
        x, y, _, _ = tree.bbox(book, column)
        y //= 2
        assert tree.identify_region(x, y) == "separator"
        tree.event_generate("<ButtonPress-1>", x=x, y=y, time=stamp)
        tree.event_generate("<B1-Motion>", x=x + distance, y=y, state=256, time=stamp + 50)
        root.update()
        moved = tree.bbox(book, column)[0]
        assert moved == x + distance
        tree.event_generate("<ButtonRelease-1>", x=moved, y=y, time=stamp + 100)
        root.update()
        assert tree.bbox(book, column)[0] == moved

    drag_separator("format", -120, 1000)
    drag_separator("format", 48, 2000)
    file_width = tree.column("#0", "width")
    drag_separator("size", -36, 3000)
    assert tree.column("#0", "width") == file_width
    assert len(dialog.checked) == 251

    def click_group(x, stamp, *, double=False):
        tree.see(album)
        root.update()
        left, top, _, height = tree.bbox(album, "#0")
        for n in range(2 if double else 1):
            point = dict(x=left + runtime.scaled(x), y=top + height // 2, time=stamp + n * 60)
            tree.event_generate("<ButtonPress-1>", **point)
            tree.event_generate("<ButtonRelease-1>", **point)
        root.update()
        assert tree.focus() == album and dialog.detail.instate(["disabled"])

    click_group(38, 1000, double=True)
    assert len(dialog.checked) == 184 and not tree.item(album, "open")
    assert tree.states[album] == "unchecked" and tree.states[book] == "partial"
    click_group(100, 2000, double=True)
    assert tree.item(album, "open") and len(dialog.checked) == 184
    dialog._toggle_selection()
    dialog._enter(None)
    assert len(dialog.checked) == 251 and not tree.item(album, "open")

    # 筛选自动展开，分组勾选只对结果生效，清空查询恢复原来开合的状态。
    dialog.query.set("2024 精听")
    assert len(tree.get_children()) == 1 and tree.item(album, "open")
    assert tree.members[album] == ["1", "2", "3"]
    click_group(38, 3000)
    assert not dialog.checked.intersection(tree.members[album])
    dialog.query.set("未命中")
    assert not tree.get_children() and dialog.detail.instate(["disabled"])
    dialog.query.set("")
    assert tree.get_children() == books and not tree.item(album, "open")
    assert "64/67" in tree.set(album, "format") and "65/68" in tree.set(book, "format")
    assert len(dialog.checked) == 248 and tree.states[album] == "partial"
    theme.apply_theme("light")
    root.update()
    assert tree.column("#0", "width") == file_width
    assert tree.states[book] == "partial" and tree.states[books[1]] == "checked"
    dialog.copy.invoke()
    dialog.start.invoke()
    expected = files[:1] + files[4:]
    copy.assert_called_once_with(expected)
    start.assert_called_once_with(expected, "dest", "verify")

    dialog.group.current(1)
    dialog.group.event_generate("<<ComboboxSelected>>")
    assert tree.members[book] == [pdf]
    dialog.only.invoke()
    assert dialog._selected() == [file for file in files if file.file_format == "pdf"]
    dialog.window.destroy()


def exercise_course_overview(root):
    files = []
    course = Section("course", "语文一年级下册", "course")
    unit = Section("unit", "第一单元")
    for chapter in ("春夏秋冬", "姓氏歌"):
        lesson = Section(chapter, f"国家课 · {chapter}", "lesson")
        for hour in ("第一课时", "第二课时"):
            groups = (course, unit, Section(chapter, chapter), lesson, Section(hour, hour, "hour"))
            for label in ("课件", "教学设计", "学习任务单", "课后练习"):
                note = "PDF 预览版" if label == "课件" else "PDF 转换版"
                files.append(ResourceInfo(label, f"https://example.invalid/{len(files)}", "pdf", [],
                                          note=note, sections=groups))
    dialog = preview.PreviewWindow(root, Resolution(files), "dest", 0, Mock(), Mock())
    tree = dialog.tree
    root.update()
    assert not dialog.issues
    assert not any("提示" in b.cget("text") or "未加载" in b.cget("text")
                   for b in descendants(dialog.window) if isinstance(b, widgets.ttk.Button))
    book, = tree.get_children()
    branch, = tree.get_children(book)
    first, second = tree.get_children(branch)
    assert all(tree.item(k, "open") for k in (book, branch, first, second))
    assert all(not tree.item(k, "open") for k in tree.get_children(second))
    exercise_mark_tip(root, dialog)
    dialog.query.set("姓氏歌 第二课时 教学设计")
    assert dialog.visible == ["13"] and tree.focus() == "13"
    assert all(tree.item(k, "open") for k in (book, branch, second, tree.parent("13")))
    tree.selection_set((book, second, "13"))
    dialog._toggle_selection()
    dialog.query.set("")
    assert dialog.checked == set(dialog.files) - {"13"}
    assert tree.states[first] == "checked" and tree.states[second] == "partial"
    assert not tree.item(tree.parent("13"), "open")
    dialog.window.destroy()


def exercise_mark_tip(root, dialog):
    tree, tip = dialog.tree, dialog.mark_tip
    tree.toggle_branch(tree.parent("0"))
    tree.see("1")
    tree.xview_moveto(1)
    root.update()
    focus, selection = tree.focus(), tree.selection()

    def hover(key, column="note"):
        x, y, w, h = tree.bbox(key, column)
        # 模态窗口中 Tk 必须先收到进入表格的事件，才会向它派发鼠标移动。
        tree.event_generate("<Enter>", x=x + w // 2, y=y + h // 2)
        tree.event_generate("<Motion>", x=x + w // 2, y=y + h // 2)

    hover(tree.parent("0"))
    assert tip.timer is None
    hover("0")
    assert tip.timer and not tip.winfo_ismapped()
    hover("0", "size")
    assert tip.timer is None
    for key, phrase in (("0", "原课件"), ("1", "原文档转换")):
        hover(key)
        root.after(480, root.quit)
        root.mainloop()
        assert tip.winfo_ismapped() and phrase in tip["text"]
        assert tip.winfo_rootx() + tip.winfo_width() <= dialog.window.winfo_rootx() + dialog.window.winfo_width()
        _, y, _, height = tree.bbox(key, "note")
        top = tip.winfo_rooty() - tree.winfo_rooty()
        assert top >= y + height or top + tip.winfo_height() <= y
        assert tree.focus() == focus and tree.selection() == selection and dialog.checked == set(dialog.files)
    tree.yview_moveto(1)
    root.update()
    assert not tip.winfo_manager()
    tree.see("0")
    root.update()
    hover("0")
    tree.event_generate("<Leave>")
    assert tip.timer is None
    hover("0")
    dialog.query.set("找不到的文件")
    assert tip.timer is None and not tip.winfo_manager()
    dialog.query.set("")
    tree.toggle_branch(tree.parent("0"))


@pytest.mark.parametrize("case", ["1.0", "1.5", "2.0", "grouped"])
def test_preview_window(case, run_tk):
    # 子进程要创建多个窗口、切换主题并重绘高缩放界面，与整窗流程共用 45 秒的进程上限。
    run_tk(case, timeout=45)


if __name__ == "__main__":
    try:
        root = tk.Tk(className="tchmaterial-parser")
    except tk.TclError as exc:
        if "no display name" in str(exc) or "couldn't connect to display" in str(exc):
            raise SystemExit(77)
        raise
    try:
        root.attributes("-alpha", 0.0)
        root.geometry("1000x670+8000+8000")
        runtime.bind_root(root)
        grouped = sys.argv[1] == "grouped"
        runtime.ui_scale = 1.5 if grouped else float(sys.argv[1])
        root.tk.call("tk", "scaling", runtime.ui_scale)
        theme.bind_font_family(theme.pick_ui_font_family())
        theme.apply_theme("light" if runtime.ui_scale == 1 else "dark")
        root.update()
        errors = []
        root.report_callback_exception = lambda _type, error, _traceback: errors.append(error)
        initialize = tk.Toplevel.__init__

        def transparent(window, *args, **kwargs):
            initialize(window, *args, **kwargs)
            window.attributes("-alpha", 0.0)

        def offscreen(window, *args, **kwargs):
            # 与预览窗口取自父窗口的模拟屏幕尺寸一致，避免宿主桌面限制宽屏用例。
            window.maxsize(root.winfo_screenwidth(), root.winfo_screenheight())
            window.update_idletasks()
            window.geometry("+8000+8000")

        package = media_tools.media_tool._PACKAGES["win_amd64"]
        workspace = Path(__file__).resolve().parents[1] / ".tmp"
        workspace.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=workspace) as folder, \
             patch.dict(os.environ, TCHMATERIAL_CACHE_DIR=folder), \
             patch.object(tk.Toplevel, "__init__", transparent), \
             patch.object(preview, "center_window", offscreen), \
             patch.object(widgets, "center_window", offscreen), \
             patch.object(media_tools.media_tool, "find_ffmpeg", return_value=None), \
             patch.object(media_tools.media_tool, "get_package", return_value=package), \
             patch.object(media_tools.media_tool, "install_ffmpeg", side_effect=AssertionError("不应执行真实安装")), \
             patch.object(settings, "save_config", side_effect=AssertionError("不应修改真实设置")), \
             patch.object(runtime, "thread_it", side_effect=lambda target: target()), \
             patch.object(tk.Toplevel, "winfo_screenwidth", return_value=1366), \
             patch.object(tk.Toplevel, "winfo_screenheight", return_value=768), \
             patch.object(root, "winfo_screenwidth", return_value=1366), \
             patch.object(root, "winfo_screenheight", return_value=768):
            if grouped:
                exercise_grouped_preview(root)
                exercise_course_overview(root)
            else:
                exercise_window(root, runtime.ui_scale)
                exercise_document_versions(root)
                exercise_cache_settings(root)
        assert not errors, errors
    finally:
        root.destroy()
