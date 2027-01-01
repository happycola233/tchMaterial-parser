from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
import sys
import tempfile
import tkinter as tk
from unittest.mock import Mock, patch
import unittest

import pytest

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.tchmaterial_parser.download import transfer
from src.tchmaterial_parser.download.manager import DownloadQueue, create_download_state
from src.tchmaterial_parser.download.state import Status
from src.tchmaterial_parser.library import Entry
from src.tchmaterial_parser.models import FileOrigin, Resolution, ResourceInfo, Section
from src.tchmaterial_parser.ui import download_manager, download_panel, runtime, theme
from src.tchmaterial_parser.ui.download_manager import DownloadManager, task_progress
from src.tchmaterial_parser.ui.selection import Selection


class DownloadManagerUITest(unittest.TestCase):
    __test__ = False

    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            if "no display name" in str(error) or "couldn't connect to display" in str(error):
                self.skipTest(str(error))
            raise
        self.addCleanup(self.root.destroy)
        self.root.attributes("-alpha", 0.0)
        self.root.withdraw()
        self.context = ExitStack()
        self.addCleanup(self.context.close)
        enter = self.context.enter_context
        enter(patch.object(runtime, "root", self.root, create=True))
        enter(patch.object(runtime, "ui_scale", 1.0))
        enter(patch.object(runtime, "app_closing", False))
        enter(patch.object(theme, "ui_font_family", "TkDefaultFont", create=True))
        for name, value in (("theme_actions", []), ("themed_widgets", set()), ("current_colors", {}), ("current_theme", "light"), ("switched_theme", "light")):
            enter(patch.object(theme, name, value))
        self.queue = DownloadQueue()
        self.retry_parse = Mock()
        self.clear_clipboard = enter(patch.object(tk.Toplevel, "clipboard_clear"))
        self.append_clipboard = enter(patch.object(tk.Toplevel, "clipboard_append"))
        self.browser = enter(patch.object(download_manager.webbrowser, "open_new_tab", return_value=True))
        self.confirm = enter(patch.object(download_manager.messagebox, "askokcancel", return_value=True))
        theme.apply_theme("light")
        self.errors = []
        self.root.report_callback_exception = lambda _type, error, _traceback: self.errors.append(error)
        self.manager = self.create_manager()
        self.root.update()

    def create_manager(self):
        manager = DownloadManager(self.root, self.queue, self.retry_parse)
        manager.window.attributes("-alpha", 0.0)
        return manager

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def task(self, title, **kwargs):
        state = create_download_state(f"https://example.invalid/{title}", f"/downloads/{title}.pdf")
        state.update(kwargs)
        self.queue.history.append(state)
        self.queue.batch.append(state)
        return state

    def refresh(self):
        self.manager.refresh()
        self.root.update()

    def select(self, *states):
        self.manager.tree.selection_set([str(id(state)) for state in states])
        self.root.update()

    def test_empty_state_and_disabled_actions(self):
        self.assertEqual(self.manager.tree.get_children(), ())
        self.assertEqual(str(self.manager.details.cget("state")), "disabled")
        for button in (self.manager.retry, self.manager.stop, self.manager.copy, self.manager.folder, self.manager.page,
                       self.manager.pause, self.manager.pause_all, self.manager.stop_all, self.manager.clear,
                       self.manager.clear_failed, self.manager.clear_selected, self.manager.clear_search):
            self.assertTrue(button.instate(["disabled"]))

    def test_task_search_and_details_include_each_source_without_duplicating_rows(self):
        primary = (Section("one", "基础知识"), Section("a", "反应速率"))
        extra = FileOrigin("other", (Section("two", "综合专题"), Section("b", "反应速率")))
        resource = ResourceInfo("化学课件", "example", "pdf", [], sections=primary, other_origins=(extra,))
        task = self.task(resource.title, resource=resource, finished=True)
        self.manager.show()
        for query in ("综合专题 反应速率", "基础知识", "综合专题 课件", "综合专题 pdf", "基础知识 downloads"):
            self.manager.query.set(query)
            self.refresh()
            self.assertEqual(self.manager.tree.get_children(), (str(id(task)),))
            details = self.manager.details.get("1.0", "end")
            self.assertIn("基础知识 / 反应速率", details)
            self.assertIn("综合专题 / 反应速率", details)
        self.manager.query.set("综合专题 基础知识")
        self.refresh()
        self.assertEqual(self.manager.tree.get_children(), ())

    def test_progress_reuses_search_but_status_rows_and_login_changes_take_effect(self):
        file = ResourceInfo("课件", "example", "pdf", [], sections=(Section("one", "综合专题"),))
        first = self.task("课件", resource=file)
        self.manager.show()
        self.manager.query.set("综合专题")
        self.assertEqual(self.manager.visible_ids, (str(id(first)),))
        with patch.object(download_manager, "file_search_texts", wraps=download_manager.file_search_texts) as search:
            first["downloaded_size"] = 500
            self.refresh()
            self.manager.group.set("active")
            first["finished"] = True
            self.refresh()
            self.assertEqual(self.manager.visible_ids, ())
            search.assert_not_called()

        second = self.task("新课件", resource=file)
        self.refresh()
        self.assertEqual(self.manager.visible_ids, (str(id(second)),))
        self.queue.clear_finished([first])
        self.manager.group.set("all")
        self.refresh()
        self.assertEqual(self.manager.visible_ids, (str(id(second)),))

        # 更新登录信息可能改变需要隐藏的文本，不能继续沿用旧的匹配结果。
        panel = download_panel.DownloadPanel(self.root, Selection(lambda: None), "/downloads")
        panel.manager, panel.queue = self.manager, self.queue
        with patch.object(download_manager, "redact_sensitive", side_effect=lambda text: text.replace("综合专题", "")):
            panel.credentials_changed()
            self.assertEqual(self.manager.visible_ids, ())

    def test_books_group_tracks_and_keep_failed_files_easy_to_find(self):
        book = Section("book", "英语七年级上册", "book")
        album = Section("audio", "配套音频", "audio")

        def add(title, *sections, **kwargs):
            file = ResourceInfo(title, "https://example.invalid/file", "mp3" if album in sections else "pdf",
                                [], year=2026, sections=sections, edition="示例版")
            return self.task(title, resource=file, **kwargs)

        document = add("正文", book, finished=True)
        song = add("英语七年级上册 - 第一课", book, album, phase=Status.DOWNLOADING)
        failed = add("英语七年级上册 - 第二课", book, album, finished=True, failed_reason="HTTP 401", login_required=True)
        self.manager.show()
        self.refresh()
        tree = self.manager.tree
        group, = tree.get_children()
        pdf, tracks = tree.get_children(group)
        self.assertEqual(pdf, str(id(document)))
        self.assertIn("2026 年度", tree.item(group, "text"))
        self.assertIn("教材正文", tree.item(pdf, "text"))
        self.assertTrue(tree.item(group, "open"))
        self.assertFalse(tree.item(tracks, "open"))
        self.assertEqual(tree.set(tracks, "status"), "1 项需登录")
        self.assertEqual(tree.set(group, "progress"), "2/3 项")
        self.assertIn("1 项需登录", self.manager.summary["text"])
        # 展开后单独选曲目，同时选父组也不会重复处理。
        x, y, _, h = tree.bbox(tracks, "#0")
        tree.event_generate("<ButtonPress-1>", x=x + runtime.scaled(15), y=y + h // 2)
        tree.event_generate("<ButtonRelease-1>", x=x + runtime.scaled(15), y=y + h // 2)
        self.refresh()
        self.assertTrue(tree.item(tracks, "open"))
        self.assertEqual(tree.item(str(id(song)), "text"), "第一课.mp3")
        tree.selection_set(tracks, str(id(song)))
        self.refresh()
        self.assertEqual(self.manager._selected(), [song, failed])
        self.manager.pause.invoke()
        self.assertTrue(song["pause"].is_set())
        self.assertFalse(document["pause"].is_set())
        self.manager.group.set("attention")
        self.refresh()
        self.assertEqual(tree.get_children(), (str(id(failed)),))
        self.assertIn("登录管理", self.manager.details_value)
        self.manager.group.set("all")
        self.refresh()
        self.assertTrue(tree.item(tracks, "open"))
        self.assertEqual(tree.get_children(), (group,))
        tree.toggle_branch(tracks)
        self.manager.group.set("attention")
        self.refresh()
        self.manager.group.set("all")
        self.refresh()
        self.assertTrue(tree.item(tracks, "open"))
        self.assertEqual(self.manager._selected(), [failed])
        # 同一教材另一次提交不并入上一轮操作范围。
        another = add("正文", book, finished=True, submission=2)
        self.refresh()
        self.assertEqual(len(tree.get_children()), 2)
        # 只有第一册的音频在下载。即使音频目录折叠，也要更新其合计，不重算另一册。
        song["pause"].clear()
        self.refresh()
        tree.toggle_branch(tracks)
        with patch.object(download_manager, "_section_progress", wraps=download_manager._section_progress) as summary:
            self.refresh()
            summary.assert_not_called()
            song["downloaded_size"] = 1024 * 1024
            self.refresh()
            self.assertEqual(summary.call_count, 2)
            self.assertEqual(tree.set(group, "size"), tree.set(tracks, "size"))
            self.assertIn("1.0 MB", tree.set(group, "size"))
        tree.selection_set(group)
        self.assertNotIn(another, self.manager._selected())
        self.manager.clear.invoke()
        self.assertEqual(tree.get_children(), (group,))
        self.assertEqual(tree.get_children(group), (tracks,))
        self.assertEqual(tree.set(group, "progress"), "1/2 项")
        self.assertFalse(tree.exists(str(id(document))))

    def test_distinguish_identical_filenames_by_lesson_and_hour(self):
        course = Section("book", "语文一年级下册", "course")
        hour = Section("lesson_1", "第一课时", "hour")
        tasks = []
        for name in ("春夏秋冬", "姓氏歌"):
            path = (course, Section(name, f"国家课 · {name}"), hour)
            file = ResourceInfo("教学设计", "https://example.invalid/doc", "pdf", [], sections=path)
            tasks.append(self.task("教学设计", resource=file))
        self.refresh()
        self.manager.query.set("语文 姓氏歌 第一课时")
        key, = self.manager.tree.get_children()
        self.assertEqual(key, str(id(tasks[1])))
        self.assertEqual(self.manager.tree.item(key, "text").strip(), "姓氏歌 · 第一课时 · 教学设计.pdf")
        self.select(tasks[1])
        self.assertIn("语文一年级下册 / 国家课 · 姓氏歌 / 第一课时", self.manager.details.get("1.0", "end"))
        self.assertEqual(tasks[1]["title"], "教学设计.pdf")

    def test_search_filter_and_refresh_preserve_selection(self):
        first = self.task("数学", phase=Status.DOWNLOADING, downloaded_size=50, total_size=100)
        second = self.task("语文", finished=True, failed_reason="HTTP 403")
        self.refresh()
        self.select(second)
        self.manager.show()
        self.root.update()
        tree = self.manager.tree
        x, y, _, _ = tree.bbox(tree.get_children()[0], "status")
        y //= 2
        self.assertEqual(tree.identify_region(x, y), "separator")
        tree.event_generate("<ButtonPress-1>", x=x, y=y)
        tree.event_generate("<B1-Motion>", x=x + 30, y=y, state=256)
        tree.event_generate("<ButtonRelease-1>", x=x + 30, y=y)
        first["downloaded_size"] = 90
        self.refresh()
        self.assertEqual(tree.bbox(tree.get_children()[0], "status")[0], x + 30)
        self.assertEqual(self.manager.tree.selection(), (str(id(second)),))
        self.manager.group.set("attention")
        self.refresh()
        self.assertEqual(self.manager.tree.get_children(), (str(id(second)),))
        self.manager.query.set("不存在")
        self.assertEqual(self.manager.tree.get_children(), ())
        self.assertTrue(self.manager.retry.instate(["disabled"]))
        self.manager.query.set("语文")
        self.manager.group.set("all")
        self.refresh()
        self.assertEqual(self.manager.tree.get_children(), (str(id(second)),))
        self.manager.query.set("")
        self.assertEqual(len(self.manager.tree.get_children()), 2)

    def test_selected_stop_does_not_cancel_other_tasks(self):
        first = self.task("数学")
        second = self.task("语文")
        self.refresh()
        self.select(second)
        self.confirm.return_value = False
        self.manager.stop.invoke()
        self.assertFalse(second["cancel"].is_set())
        self.assertIs(self.confirm.call_args.kwargs["parent"], self.manager.window)
        self.assertEqual(self.confirm.call_args.kwargs["default"], "cancel")
        self.assertIn("所选的 1 项", self.confirm.call_args.args[1])
        self.confirm.return_value = True
        self.manager.stop.invoke()
        self.assertFalse(first["cancel"].is_set())
        self.assertTrue(second["cancel"].is_set())
        self.assertIn("正在取消", self.manager.details.get("1.0", "end"))

    def test_cancel_remaining_counts_hidden_tasks_and_defaults_to_keeping_downloads(self):
        shown = self.task("语文")
        hidden = self.task("数学")
        hidden["pause"].set()
        completed = self.task("英语", finished=True)
        self.manager.query.set("语文")
        self.refresh()
        self.assertEqual(self.manager.stop_all.cget("text"), "取消剩余")
        self.assertEqual(self.manager.pause_all.cget("text"), "暂停全部")
        self.confirm.return_value = False
        self.manager.stop_all.invoke()
        message = self.confirm.call_args.args[1]
        for phrase in ("剩余的 2 项", "1 项未在当前列表中显示", "已保存", "从头开始", "暂停"):
            self.assertIn(phrase, message)
        self.assertEqual(self.confirm.call_args.kwargs, {"default": "cancel", "parent": self.manager.window})
        self.assertFalse(any(task["cancel"].is_set() for task in self.queue.batch))
        self.confirm.return_value = True
        self.manager.stop_all.invoke()
        self.assertTrue(shown["cancel"].is_set() and hidden["cancel"].is_set())
        self.assertFalse(completed["cancel"].is_set())
        self.assertTrue(self.manager.stop_all.instate(["disabled"]))
        self.assertTrue(self.manager.pause_all.instate(["disabled"]))

    def test_download_login_is_owned_by_manager(self):
        with patch.object(download_manager, "show_access_token_window") as login:
            self.manager.token.invoke()
            login.assert_called_once_with(parent=self.manager.window)

    def test_success_explains_pdf_and_bookmark_results_without_warning_color(self):
        state = self.task("课件", finished=True)
        key = str(id(state))
        for bookmarks, note, label, detail in (
            ("none", "PDF 预览版", "PDF 预览版", "不代表只有部分页面"),
            ("none", "PDF 转换版", "PDF 转换版", "未获取到可编辑的原件"),
            ("missing", "连接超时，已保留原件", "无书签", "连接超时"),
            ("pages", "章节标题暂不可用，暂用页码", "页码书签", "章节标题暂不可用"),
        ):
            state.update(bookmarks=bookmarks, note=note)
            self.refresh()
            self.assertEqual(self.manager.tree.item(key, "values")[0], f"已完成 · {label}")
            self.assertEqual(self.manager.tree.item(key, "tags"), ("complete",))
            contents = self.manager.details.get("1.0", "end")
            self.assertIn(detail, contents)
            if note.startswith("PDF "):
                self.assertEqual(contents.count("阅读或打印"), 1)
        state.update(resource=ResourceInfo("课件", state["download_url"], "pdf", [], note="PDF 预览版"),
                     bookmarks="missing", note="未添加书签，连接超时")
        self.refresh()
        contents = self.manager.details.get("1.0", "end")
        self.assertIn("动画、音视频和交互功能", contents)
        self.assertIn("未添加书签，连接超时", contents)
        state.update(skipped=True, note="PDF 预览版")
        self.refresh()
        self.assertEqual(self.manager.tree.item(key, "values")[0], "已存在")
        self.assertNotIn("PDF 预览版", self.manager.details.get("1.0", "end"))
        self.assertNotIn("阅读或打印", self.manager.details.get("1.0", "end"))

    def test_speed_includes_hidden_tasks_and_excludes_history(self):
        self.task("旧任务", phase=Status.DOWNLOADING, speed=10000, last_received=4)
        self.queue.batch = []
        one = self.task("语文", phase=Status.DOWNLOADING, speed=1024, last_received=4)
        self.task("英语", phase=Status.DOWNLOADING, speed=2048, last_received=4)
        with patch.object(download_manager.time, "monotonic", return_value=4):
            self.manager.query.set("语文")
            self.refresh()
            self.assertIn("3.0 KB/s", self.manager.total_speed.cget("text"))
            self.select(one)
            self.manager.pause.invoke()
            self.assertIn("2.0 KB/s", self.manager.total_speed.cget("text"))
            self.manager.pause_all.invoke()
            self.assertIn("0 KB/s", self.manager.total_speed.cget("text"))

    def test_copy_from_preview_uses_its_own_dialog_parent(self):
        panel = download_panel.DownloadPanel(self.root, Selection(lambda: None), "/downloads")
        self.assertFalse(hasattr(panel, "copy"))
        self.assertTrue(panel.include_audio.grid_info())
        self.manager.show()
        self.root.update()
        self.manager.window.grab_set()
        file = ResourceInfo("资料", "https://example.invalid/book.pdf", "pdf", [])
        with patch.object(download_panel.messagebox, "showinfo") as info, \
             patch.object(download_panel.messagebox, "showerror") as error, \
             patch.object(self.root, "clipboard_clear", side_effect=tk.TclError("busy")):
            self.assertFalse(panel._copy([file._replace(stream="hls")]))
            self.assertIs(info.call_args.kwargs["parent"], self.manager.window)
            self.assertFalse(panel._copy([file]))
            self.assertIs(error.call_args.kwargs["parent"], self.manager.window)
        with patch.object(self.root, "clipboard_clear"), patch.object(self.root, "clipboard_append") as copied:
            self.assertTrue(panel._copy([file, file._replace(stream="hls")]))
            copied.assert_called_once_with(file.url)
            self.assertIn("已复制 1 个直链，跳过 1 项", panel.status.cget("text"))
        self.manager.window.grab_release()

    def test_overwrite_confirmation_cannot_authorize_a_different_file(self):
        workspace = Path(__file__).resolve().parents[1] / ".tmp"
        workspace.mkdir(exist_ok=True)
        enter = self.context.enter_context
        folder = enter(tempfile.TemporaryDirectory(dir=workspace))
        panel = download_panel.DownloadPanel(self.root, Selection(lambda: None), folder)
        book = ResourceInfo("教材", "https://example.invalid/book.pdf", "pdf", [], resource_id="book")
        path = Path(folder) / "教材.pdf"
        path.write_bytes(b"old")

        def confirm(*args, **kwargs):
            # 原文件在弹窗打开期间被移走，用户点击确认时同名文件已换成另一份。
            path.rename(path.with_name("previous.pdf"))
            path.write_bytes(b"new")
            return True

        enter(patch.object(runtime, "thread_it", side_effect=lambda action: action()))
        enter(patch.object(runtime, "ui_call", side_effect=lambda action, *args: action(*args)))
        enter(patch.object(download_panel.config, "save_config"))
        prompt = enter(patch.object(download_panel.messagebox, "askokcancel", side_effect=confirm))
        request = enter(patch.object(transfer, "request_download"))
        self.assertTrue(panel._start([book], folder, "replace"))
        panel.queue.wait(5)
        self.assertFalse(panel.active)
        prompt.assert_called_once()
        request.assert_not_called()
        self.assertEqual(path.read_bytes(), b"new")
        self.assertEqual(path.with_name("previous.pdf").read_bytes(), b"old")
        self.assertFalse(list(Path(folder).glob("*.tmp")))
        task, = panel.queue.batch
        self.assertIn("已变化", task["failed_reason"])
        panel.notice_until = 0
        panel._report_queue(panel._refresh_badge(), False)
        self.assertIn("下载失败 1", panel.status.cget("text"))
        self.assertEqual(panel.action.cget("text"), "查看失败项")

    def test_enqueue_clears_only_resolved_selection_after_the_queue_accepts_it(self):
        selection = Selection(lambda: None)
        panel = download_panel.DownloadPanel(self.root, selection, "/downloads")
        first, other, failed, later = (Entry(key, key, (), key, "book") for key in ("first", "other", "failed", "later"))
        selection.toggle([first, other, failed])
        file = ResourceInfo("课本", "https://example.invalid/book.pdf", "pdf", [], page_url=first.url)
        extra = ResourceInfo("另一本书", "https://example.invalid/extra.pdf", "pdf", [], page_url=other.url)
        result = Resolution(files=[file, extra], errors={failed.url: "无法加载"})
        enter = self.context.enter_context
        enter(patch.object(runtime, "thread_it", side_effect=lambda action: action()))
        enter(patch.object(runtime, "ui_call", side_effect=lambda action, *args: action(*args)))
        enter(patch.object(download_panel.resolver, "resolve_many", return_value=result))
        enter(patch.object(download_panel.config, "save_config"))
        preview = enter(patch.object(download_panel, "PreviewWindow"))
        error = enter(patch.object(download_panel.messagebox, "showerror"))
        plan = enter(patch.object(download_panel, "plan_downloads", return_value=[]))
        start = enter(patch.object(panel.queue, "start", return_value=[create_download_state(file.url, "book.pdf")]))
        panel.resolve()
        submit = preview.call_args.args[4]
        selection.toggle([later])
        plan.side_effect = OSError("目录不可用")
        submit([file], "/downloads", "verify")
        error.assert_called_once()
        plan.side_effect = None
        submit([file], "/downloads", "verify")  # 已在队列中
        start.assert_not_called()
        self.assertEqual(list(selection.items.values()), [first, other, failed, later])

        # 预览中用 “只选当前” 排除另一本书，不能把那本书也从主窗口清除。
        plan.return_value = [download_panel.DownloadTarget(file, "book.pdf", "verify")]
        submit([file], "/downloads", "verify")
        start.assert_called_once()
        self.assertEqual(list(selection.items.values()), [other, failed, later])
        selection.undo()
        # 下载管理中重新预览旧任务，不能影响主窗口当前勾选。
        panel.resolve([first.url])
        preview.call_args.args[4]([file], "/downloads", "verify")
        self.assertEqual(start.call_count, 2)
        self.assertEqual(list(selection.items.values()), [first, other, failed, later])

        # 手工添加的整册链接展开成课时后，文件的页面是课时页，来源仍是原来的选册链接。
        # 同批另一本教材已在队列，核对保存位置后没有为它新增任务。
        lesson = extra._replace(page_url="lesson", sections=(Section(other.url, "课程", "course"),))
        plan.return_value = [download_panel.DownloadTarget(lesson, "lesson.pdf", "verify")]
        submit([file, lesson], "/downloads", "verify")
        self.assertEqual(list(selection.items.values()), [first, failed, later])

        # 另一份目录入口与首项指向同一个附件，提交一次即可清除这两个入口。
        selection.undo()
        shared = file._replace(other_origins=(FileOrigin(other.url, (Section("topic", "综合专题"),)),))
        plan.return_value = [download_panel.DownloadTarget(shared, "book.pdf", "verify")]
        submit([shared], "/downloads", "verify")
        self.assertEqual(list(selection.items.values()), [failed, later])

    def test_main_panel_keeps_speed_and_progress_available_when_manager_is_closed(self):
        panel = download_panel.DownloadPanel(self.root, Selection(lambda: None), "/downloads")
        panel.queue = self.queue
        task = self.task("课件", phase=Status.DOWNLOADING, speed=1024, last_received=6)
        with patch.object(panel, "after"), patch.object(download_manager.time, "monotonic", return_value=6), \
             patch.object(self.queue, "_worker", Mock()):
            panel._monitor()
            self.assertIn("1.0 KB/s", panel.status.cget("text"))
            self.assertEqual(panel.next.cget("text"), "预览文件")
            self.assertEqual(panel.action.cget("text"), "查看队列")
            with patch.object(download_panel, "DownloadManager") as new_manager:
                panel.action.invoke()
                new_manager.assert_called_once_with(self.root, self.queue, panel.resolve, speed=panel.speed,
                                                    on_clear=panel._records_cleared)
                panel.manager.window.winfo_viewable.return_value = False
            task["pause"].set()
            panel._monitor()
            self.assertEqual(panel.status.cget("text"), "已暂停 1 项")
            task["cancel"].set()
            panel._monitor()
            self.assertIn("正在取消", panel.status.cget("text"))
        task.update(finished=True, stopped=True)
        panel._monitor()
        self.assertIn("已取消 1", panel.status.cget("text"))
        self.assertEqual(panel.next.cget("text"), "预览文件")

    def test_login_guidance_and_badge_follow_the_queue_without_interrupting_preview(self):
        panel = download_panel.DownloadPanel(self.root, Selection(lambda: None), "/downloads")
        panel.queue = self.queue
        panel.on_queue_changed = Mock()
        self.assertIn("部分资源需登录", panel.status["text"])
        self.assertEqual(panel.action["text"], "登录管理")
        task = self.task("需登录", finished=True, failed_reason="HTTP 401", login_required=True)
        with patch.object(panel, "after"):
            panel._monitor()
            panel.on_queue_changed.assert_called_with(0, 1)
            self.assertIn("1 项需登录", panel.status["text"])
            self.assertEqual(panel.action["text"], "登录管理")
            task.update(finished=False, failed_reason=None, login_required=False)
            panel.cancel = task["cancel"]
            panel.status.configure(text="正在解析…")
            with patch.object(self.queue, "_worker", Mock()):
                panel._monitor()
            self.assertEqual(panel.status["text"], "正在解析…")
            panel.on_queue_changed.assert_called_with(1, 0)

    def test_copy_multiple_failures_and_readonly_scrolling(self):
        first = self.task("数学", finished=True, failed_reason="长错误\n" * 100)
        second = self.task("语文", finished=True, failed_reason="HTTP 403")
        self.refresh()
        self.select(first, second)
        self.manager.copy.invoke()
        self.clear_clipboard.assert_called_once_with()
        copied = self.append_clipboard.call_args.args[0]
        self.assertIn("数学", copied)
        self.assertIn("语文", copied)
        text = self.manager.details.get("1.0", "end")
        self.manager.details.insert("1.0", "should not appear")
        self.assertEqual(self.manager.details.get("1.0", "end"), text)
        self.manager.details.yview_moveto(0.8)
        position = self.manager.details.yview()
        self.refresh()
        self.assertEqual(self.manager.details.yview(), position)

    def test_clear_complete_retains_failures_and_active_tasks(self):
        complete = self.task("完成", finished=True)
        failed = self.task("失败", finished=True, failed_reason="error")
        active = self.task("排队")
        self.refresh()
        self.select(complete)
        self.manager.clear.invoke()
        self.assertEqual(self.queue.history, [failed, active])
        self.assertFalse(self.manager.tree.exists(str(id(complete))))

    def test_clear_failed_updates_history_badge_and_login_hint_when_idle(self):
        panel = download_panel.DownloadPanel(self.root, Selection(lambda: None), "/downloads")
        panel.queue = self.queue
        panel.on_queue_changed = Mock()
        self.manager.on_clear = panel._records_cleared
        self.queue.record_errors([], {"example": "未找到资源"})
        self.task("需登录", finished=True, failed_reason="HTTP 401", login_required=True)
        self.refresh()
        with patch.object(panel, "after"):
            panel._monitor()
        panel.on_queue_changed.assert_called_with(0, 2)
        self.assertIn("需登录后重试", panel.status["text"])
        self.manager.filters["attention"][0].invoke()
        self.manager.clear_failed.invoke()
        self.root.update()
        panel.on_queue_changed.assert_called_with(0, 0)
        self.assertNotIn("重试", panel.status["text"])
        self.assertNotIn("失败", panel.status["text"])
        self.assertFalse(self.queue.history or self.queue.batch or self.manager.rows)
        self.assertEqual(self.manager.tree.get_children(), ())
        self.assertEqual(self.manager.summary["text"], "暂无下载")
        self.assertEqual(self.manager.percent["text"], "")
        self.assertTrue(self.manager.clear_failed.instate(["disabled"]))
        self.assertTrue(self.manager.retry_all.instate(["disabled"]))

    def test_clear_filtered_failures_and_finished_selection_keeps_running_tasks(self):
        first = self.task("英语", finished=True, failed_reason="失败")
        other = self.task("语文", finished=True, failed_reason="失败")
        done = self.task("完成", finished=True)
        active = self.task("下载中", phase=Status.DOWNLOADING)
        cancelled = self.task("取消", finished=True, stopped=True)
        self.refresh()
        self.manager.query.set("英语")
        self.refresh()
        self.manager.clear_failed.invoke()
        self.assertFalse(self.manager.tree.exists(str(id(first))))
        self.assertEqual(self.queue.history, [other, done, active, cancelled])
        self.assertEqual(self.queue.batch, self.queue.history)
        self.assertAlmostEqual(float(self.manager.overall["value"]), 80)
        self.manager.clear_search.invoke()
        self.refresh()
        self.assertEqual(self.manager.query.get(), "")
        self.assertEqual(self.queue.history, [other, done, active, cancelled])
        self.select(active)
        self.assertTrue(self.manager.clear_selected.instate(["disabled"]))
        self.select(active, cancelled, other)
        self.manager.clear_selected.invoke()
        self.assertEqual(self.queue.history, [done, active])
        self.assertFalse(active["cancel"].is_set())
        self.assertFalse(active["pause"].is_set())
        self.assertAlmostEqual(float(self.manager.overall["value"]), 80)
        self.assertIn("4/5", self.manager.summary["text"])
        self.assertNotIn("需处理", self.manager.summary["text"])

    def test_parse_retry_preserves_urls_without_downloading(self):
        self.queue.record_errors([], {"first": "失败", "second": "失败"})
        self.queue.record_errors([], {"third": "其他页面失败"})
        first, second, third = self.queue.history
        file = self.task("资料", finished=True, failed_reason="网络中断")
        self.refresh()
        with patch.object(self.queue, "retry") as retry:
            self.select(first, second)
            self.assertEqual(self.manager.retry.cget("text"), "重新预览")
            self.manager.retry.invoke()
            self.retry_parse.assert_called_once_with(["first", "second"])
            self.select(first, third)
            self.assertEqual(self.manager.retry.cget("text"), "重新预览")
            self.manager.retry.invoke()
            self.retry_parse.assert_called_with(["first", "third"])
            self.select(first, file)
            self.assertTrue(self.manager.retry.instate(["disabled"]))
            self.manager.retry.invoke()
            self.assertEqual(self.retry_parse.call_count, 2)
            retry.assert_not_called()
            self.manager.retry_all.invoke()
            retry.assert_called_once_with([file])
            retry.reset_mock()
            self.select(file)
            self.manager.retry.invoke()
            retry.assert_called_once_with([file])

    def test_pause_resume_stop_and_summary_only_cover_current_batch(self):
        previous = self.task("历史", finished=True)
        self.queue.batch = []
        first = self.task("第一项", phase=Status.DOWNLOADING, downloaded_size=12)
        second = self.task("第二项")
        self.task("完成", finished=True)
        self.refresh()
        self.assertAlmostEqual(float(self.manager.overall["value"]), 100 / 3)
        self.assertIn("1/3", self.manager.summary.cget("text"))
        self.select(first)
        self.assertEqual(self.manager.stop.name, "cancel")
        self.assertEqual(self.manager.stop_all.name, "cancel")
        self.manager.pause.invoke()
        self.assertTrue(first["pause"].is_set())
        self.assertFalse(second["pause"].is_set())
        self.assertEqual(self.manager.pause.cget("text"), "继续所选")
        self.assertEqual(self.manager.pause.name, "resume")
        self.assertEqual(self.manager.pause_all.name, "pause")
        self.assertEqual(self.manager.speed.task_speed(first), "—")
        self.manager.pause_all.invoke()
        self.assertTrue(second["pause"].is_set())
        self.assertEqual(self.manager.pause_all.cget("text"), "继续全部")
        self.assertEqual(self.manager.pause_all.name, "resume")
        self.manager.pause_all.invoke()
        self.assertEqual(self.manager.pause_all.name, "pause")
        self.assertEqual(self.manager.pause.name, "pause")
        self.assertFalse(first["pause"].is_set())
        self.assertFalse(second["pause"].is_set())
        self.manager.stop_all.invoke()
        self.assertTrue(first["cancel"].is_set())
        self.assertTrue(second["cancel"].is_set())
        self.assertFalse(previous["cancel"].is_set())
        self.assertTrue(self.manager.pause.instate(["disabled"]))
        self.manager.clear.invoke()
        self.assertAlmostEqual(float(self.manager.overall["value"]), 100 / 3)

    def test_latest_overrides_old_filter_and_focuses_new_batch(self):
        previous = self.task("历史", finished=True)
        self.refresh()
        self.manager.query.set("历史")
        self.manager.group.set("complete")
        self.queue.batch = []
        current = self.task("当前下载")
        self.manager.show(latest=True)
        self.root.update()
        self.assertEqual(self.manager.query.get(), "")
        self.assertEqual(self.manager.group.get(), "all")
        self.assertEqual(self.manager.tree.selection(), (str(id(current)),))
        self.assertIn(str(id(previous)), self.manager.tree.get_children())
        self.queue.record_errors([], {"broken": "解析失败"})
        self.manager.show(latest=True)
        self.root.update()
        self.assertEqual(self.manager.tree.selection(), (str(id(self.queue.history[-1])),))

    def test_segments_quality_warnings_and_official_page(self):
        url = "https://basic.smartedu.cn/tchMaterial/detail?contentId=sample"
        resource = ResourceInfo("视频", "https://example.invalid/video", "mp4", [], page_url=url)
        state = self.task("视频", stream="hls", segment_index=2, segment_count=7, quality=720,
                          resource=resource, note="当前清晰度提示")
        self.refresh()
        self.assertEqual(task_progress(state), "2 / 7 段")
        text = self.manager.details.get("1.0", "end")
        for phrase in ("720p", "HLS", "当前清晰度提示", url):
            self.assertIn(phrase, text)
        self.manager.page.invoke()
        self.browser.assert_called_once_with(url)
        self.browser.reset_mock()
        for bad in ("https://example.invalid/", "https://basic.smartedu.cn.example.invalid/",
                    "https://name@basic.smartedu.cn/", "https://basic.smartedu.cn:8443/",
                    "https://basic.smartedu.cn/?access_token=sample", "file:///some/path"):
            state["resource"] = resource._replace(page_url=bad)
            self.refresh()
            self.assertTrue(self.manager.page.instate(["disabled"]))
            self.manager._open_page()
        self.browser.assert_not_called()
        state.update(finished=True, segment_index=7)
        self.refresh()
        self.assertEqual(self.manager.tree.item(str(id(state)), "values")[0], "已完成")
        self.assertIn("当前清晰度提示", self.manager.details.get("1.0", "end"))

    def test_copy_redacts_sensitive_fields_and_handles_locked_clipboard(self):
        self.task("资料", finished=True, failed_reason="Authorization: Bearer sample-secret",
                  note="https://example.invalid/?mac_key=sample-secret")
        self.refresh()
        self.manager.copy.invoke()
        self.assertNotIn("sample-secret", self.append_clipboard.call_args.args[0])
        self.append_clipboard.side_effect = tk.TclError("模拟剪贴板占用")
        self.manager.copy.invoke()
        self.assertIn("无法写入", self.manager.hint.cget("text"))

    def test_theme_changes_and_minimum_layout(self):
        state = self.task("长资源名称" * 20, finished=True, failed_reason="HTTP 403\n" * 100)
        self.refresh()
        self.manager.window.geometry("720x540")
        self.manager.window.deiconify()
        self.root.update()
        for name in ("dark", "light"):
            theme.apply_theme(name)
            self.root.update_idletasks()
            self.assertEqual(self.manager.details.cget("background"), theme.current_colors["surface"])
            self.assertEqual(self.manager.tree.selection(), (str(id(state)),))
            for widget in (self.manager.retry, self.manager.token, self.manager.clear, self.manager.search,
                           self.manager.pause_all, self.manager.stop_all, self.manager.total_speed, self.manager.retry_all,
                           self.manager.pause, self.manager.stop, self.manager.page, self.manager.copy,
                           self.manager.clear_selected, self.manager.clear_failed):
                self.assertTrue(widget.winfo_ismapped())
                x = widget.winfo_rootx() - self.manager.window.winfo_rootx()
                y = widget.winfo_rooty() - self.manager.window.winfo_rooty()
                self.assertGreaterEqual(x, 0)
                self.assertGreaterEqual(y, 0)
                self.assertLessEqual(x + widget.winfo_width(), 720)
                self.assertLessEqual(y + widget.winfo_height(), 540)

    def test_close_reopen_preserves_tasks_and_selection(self):
        state = self.task("语文")
        self.refresh()
        key = str(id(state))
        self.assertEqual(self.manager.tree.set(key, "started_at"), "—")
        state.update(phase=Status.DOWNLOADING, total_size=100, downloaded_size=42,
                     started_at=datetime(2026, 3, 2, 8, 3, 7))
        self.refresh()
        self.manager.pause.invoke()
        self.assertEqual(self.manager.tree.set(key, "started_at"), "08:03:07")
        self.manager.pause.invoke()
        close_command = self.manager.window.protocol("WM_DELETE_WINDOW")
        self.root.tk.call(close_command)
        self.assertFalse(state["cancel"].is_set())
        self.manager.show()
        self.assertEqual(self.manager.tree.selection(), (key,))
        self.assertEqual(self.manager.tree.set(key, "progress"), "42.0%")
        self.assertEqual(self.manager.tree.set(key, "started_at"), "08:03:07")
        self.assertIn("开始时间：2026-03-02 08:03:07", self.manager.details.get("1.0", "end"))

    def test_high_dpi_controls_stay_inside_window(self):
        runtime.ui_scale = 1.5
        self.root.tk.call("tk", "scaling", 1.5)
        theme.apply_theme("light")
        self.manager.window.destroy()
        self.manager = self.create_manager()
        self.manager.window.geometry("1080x810")
        self.manager.show()
        self.root.update()
        for widget in (self.manager.retry, self.manager.token, self.manager.clear, self.manager.search,
                       self.manager.pause_all, self.manager.stop_all, self.manager.total_speed, self.manager.retry_all,
                       self.manager.pause, self.manager.stop, self.manager.page, self.manager.copy,
                       self.manager.clear_selected, self.manager.clear_failed):
            self.assertTrue(widget.winfo_ismapped())
            x = widget.winfo_rootx() - self.manager.window.winfo_rootx()
            y = widget.winfo_rooty() - self.manager.window.winfo_rooty()
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(y, 0)
            self.assertLessEqual(x + widget.winfo_width(), 1080)
            self.assertLessEqual(y + widget.winfo_height(), 810)

    def test_large_list_refresh_does_not_rebuild_rows(self):
        for index in range(1000):
            self.task(str(index), finished=True, failed_reason="HTTP 404" if index % 2 else None)
        self.refresh()
        with patch.object(self.manager.tree, "insert", side_effect=AssertionError("重复创建行")):
            self.refresh()
            self.manager.group.set("attention")
            self.refresh()
            self.manager.group.set("all")
            self.refresh()
        self.assertEqual(len(self.manager.tree.get_children()), 1000)

    def test_short_screen_keeps_complete_task_rows_at_high_dpi(self):
        self.task("课件", phase=Status.DOWNLOADING, started_at=datetime(2026, 3, 2, 18, 23, 55))
        self.task("教案")
        self.task("已暂停")["pause"].set()
        self.task("已取消", finished=True, stopped=True)
        self.task("失败", finished=True, failed_reason="网络超时")
        self.task("已存在", finished=True, skipped=True)
        self.task("完成", finished=True)
        self.manager.window.destroy()
        theme.bind_font_family(theme.pick_ui_font_family())
        for scale, width, height, rows in ((1.5, 1366, 768, 2), (2.0, 1366, 768, 1), (2.0, 1280, 720, 1)):
            runtime.ui_scale = scale
            self.root.tk.call("tk", "scaling", scale)
            theme.apply_theme("dark")
            with patch.object(self.root, "winfo_screenheight", return_value=height), \
                 patch.object(self.root, "winfo_screenwidth", return_value=width):
                self.manager = self.create_manager()
            with patch.object(self.manager.speed, "measure", return_value="1023.9 KB/s"):
                self.manager.show()
                self.root.update()
            self.assertIn("1023.9 KB/s", self.manager.total_speed.cget("text"))
            self.assertTrue(self.manager.tree.winfo_ismapped())
            self.assertEqual(self.manager.tree.xview(), (0.0, 1.0))
            if self.manager.short_screen:
                self.assertEqual(self.manager.summary.cget("text"), "已处理 4/7 · 需处理 2 项")
            self.assertGreaterEqual(len(self.manager.tree.get_children()), rows)
            for key in self.manager.tree.get_children()[:rows]:
                bounds = self.manager.tree.bbox(key)
                self.assertTrue(bounds)
                self.assertLessEqual(bounds[1] + bounds[3], self.manager.tree.winfo_height())
                x, _, cell_width, _ = self.manager.tree.bbox(key, "started_at")
                self.assertGreaterEqual(x, 0)
                self.assertLessEqual(x + cell_width, self.manager.tree.winfo_width())
            for widget in (self.manager.pause_all, self.manager.stop_all, self.manager.retry_all,
                           self.manager.token, self.manager.total_speed,
                           self.manager.retry, self.manager.page, self.manager.stop,
                           self.manager.clear_selected, self.manager.clear_failed, self.manager.clear, self.manager.clear_search):
                self.assertTrue(widget.winfo_ismapped())
                self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
                self.assertLessEqual(widget.winfo_x() + widget.winfo_width(), widget.master.winfo_width())
            self.assertLess(self.manager.pause_all.winfo_x(), self.manager.stop_all.winfo_x())
            self.assertLess(self.manager.stop_all.winfo_x(), self.manager.total_speed.winfo_x())
            self.manager.window.destroy()


@pytest.mark.parametrize("case", unittest.defaultTestLoader.getTestCaseNames(DownloadManagerUITest))
def test_download_manager_interaction(case, run_tk):
    # 调整缩放比例后必须重建窗口，三种屏幕尺寸各自保留一次初始化的时间。
    run_tk(case, timeout=90 if case == "test_short_screen_keeps_complete_task_rows_at_high_dpi" else 30)


if __name__ == "__main__":
    result = unittest.TextTestRunner().run(unittest.TestSuite([DownloadManagerUITest(sys.argv[1])]))
    raise SystemExit(77 if result.skipped else int(not result.wasSuccessful()))
