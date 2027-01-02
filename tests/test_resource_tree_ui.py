from contextlib import ExitStack
import io
import os
from pathlib import Path
import re
import sys
import tempfile
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image
import pytest
from requests import Timeout

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.tchmaterial_parser import cache, catalog, covers
from src.tchmaterial_parser.covers import CoverStatus, THUMBNAIL
from src.tchmaterial_parser.images import fit_cover_image
from src.tchmaterial_parser.ui import bookshelf, resource_tree, runtime, theme
from src.tchmaterial_parser.ui.catalog_view import CatalogView
from src.tchmaterial_parser.ui.selection import Selection
from src.tchmaterial_parser.library import CatalogSnapshot, Entry, entries


RESOURCES = {"books": {"display_name": "电子教材", "children": {
    "primary": {"display_name": "小学", "children": {
        "a": {"display_name": "语文 一年级上册", "content_id": "a"},
        "b": {"display_name": "语文 一年级下册", "content_id": "b", "custom_properties": {"thumbnails": ["https://example.com/cover.png"]}},
    }},
}}}


class ResourceTreeUITest(unittest.TestCase):
    __test__ = False # 由下方 pytest 入口在独立进程运行真实 Tk 交互测试

    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
        except tk.TclError as error:
            if "no display name" in str(error) or "couldn't connect to display" in str(error):
                raise unittest.SkipTest(f"当前环境没有图形显示服务：{error}") from error
            raise
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def setUp(self):
        self.context = ExitStack()
        self.addCleanup(self.context.close)
        self.addCleanup(self.destroy_widgets)
        enter = self.context.enter_context
        # 直接运行 Tk 子进程用例时也隔离缓存，不能依赖 pytest 父进程的环境变量。
        workspace = Path(__file__).resolve().parents[1] / ".tmp"
        workspace.mkdir(exist_ok=True)
        folder = enter(tempfile.TemporaryDirectory(dir=workspace))
        enter(patch.dict(os.environ, TCHMATERIAL_CACHE_DIR=folder))
        enter(patch.object(runtime, "root", self.root, create=True))
        enter(patch.object(runtime, "ui_scale", 1.0))
        enter(patch.object(runtime, "app_closing", False))
        enter(patch.object(theme, "ui_font_family", "TkDefaultFont", create=True))
        for name, value in (("theme_actions", []), ("themed_widgets", set()), ("current_colors", {}), ("current_theme", "light"), ("switched_theme", "light")):
            enter(patch.object(theme, name, value))
        theme.apply_theme("light")
        enter(patch.object(runtime, "thread_it", lambda fn, *args: fn(*args)))
        self.cover = Image.new("RGBA", (80, 112), "#c4ded2")
        self.fetch = enter(patch.object(bookshelf, "load_cover", return_value=self.cover))
        self.errors = []
        self.root.report_callback_exception = lambda _type, error, _traceback: self.errors.append(error)
        self.selected = Selection(lambda: self.ui.refresh_selection())
        self.ui = CatalogView(self.root, self.selected, lambda: None)
        self.ui.catalogs["books"] = CatalogSnapshot(RESOURCES)
        self.ui.select("books")
        self.ui._toggle_view()
        self.tree = self.ui.tree.view
        self.root.update()
        self.a, self.b = list(entries(RESOURCES))

    def tearDown(self):
        if hasattr(self, "errors"):
            self.assertEqual(self.errors, [])

    def destroy_widgets(self):
        self.root.update()
        for widget in self.root.winfo_children():
            widget.destroy()

    def key(self, row=None):
        if row is None:
            return next(iter(self.ui.tree.groups))
        return next(k for k, item in self.ui.tree.leaves.items() if item == row)

    def toggle(self, row=None):
        self.tree.focus(self.key(row))
        # 执行已注册的空格事件回调，无需让隐藏窗口抢占键盘焦点。
        command = re.search(r"\[([^\s]+)", self.tree.bind("<space>")).group(1)
        self.root.tk.call(command, "unused")
        self.root.update()

    def filter(self, query):
        self.ui.query.set(query)
        self.root.after(180, self.root.quit)
        self.root.mainloop()
        self.root.update()

    def assert_state(self, row, state):
        name = str(self.tree.item(self.key(row), "image")[0])
        self.assertIn(name, self.root.tk.call("image", "names"))
        image = Image.open(io.BytesIO(self.root.tk.call(name, "data", "-format", "png")))
        expected = resource_tree.draw_checkbox_image(18, state, theme.current_colors)
        # 箭头和勾选框在同一图像中。分别核对右侧的三态复选框，包含主题切换后的颜色。
        self.assertEqual(image.size, (self.ui.tree.check_left + 18, 18))
        check = image.crop((image.width - 18, 0, image.width, 18))
        self.assertEqual(check.convert("RGBA").tobytes(), expected.tobytes())

    def test_cover_and_checkbox_survive_search_clear_and_theme_changes(self):
        self.toggle(self.b)
        self.assert_state(None, "partial")
        self.assert_state(self.b, "checked")
        # 隐藏测试窗口，单独模拟封面进入可视区域，仍执行真实的请求调度与图片合成。
        shelf = self.ui.shelf
        self.ui._toggle_view()
        with patch.object(shelf, "winfo_ismapped", return_value=True), \
             patch.object(shelf.canvas, "winfo_width", return_value=344), \
             patch.object(shelf.canvas, "winfo_height", return_value=300):
            shelf._resize()
            self.root.update()
            self.assertFalse(shelf.compact)
            self.fetch.assert_called_once_with(self.b.cover, started=cache.generation("covers"))
            self.assertIn(self.b.cover, shelf.covers)
            self.assertTrue(shelf.covers[self.b.cover])
        self.ui._toggle_view()
        self.filter("上册")
        self.filter("")
        theme.apply_theme("dark")
        self.root.update()
        self.assert_state(self.b, "checked")
        self.assert_state(self.a, "unchecked")
        self.assertIn(self.b.cover, shelf.covers)

    def test_large_viewport_settles_with_successful_and_failed_covers(self):
        shelf = self.ui.shelf
        rows = [Entry(str(i), "教材", (), f"page{i}", "assets_document", cover=f"cover{i}") for i in range(154)]
        shelf.set_rows(rows)
        shelf.columns, shelf.tile, shelf.stride, shelf.compact = 22, 156, 250, False
        requests = []
        with patch.object(shelf, "winfo_ismapped", return_value=True), \
             patch.object(shelf.canvas, "winfo_height", return_value=1750), \
             patch.object(shelf.canvas, "canvasy", side_effect=lambda y: y), \
             patch.object(runtime, "thread_it", side_effect=lambda fn, url, epoch: requests.append(url)), \
             patch.object(shelf, "refresh"):
            for _ in range(44):
                start = len(requests)
                shelf._paint()
                self.assertLessEqual(len(shelf.pending), 4)
                for url in requests[start:]:
                    image = self.cover if int(url[5:]) % 2 else None
                    shelf._loaded(url, image, cache.generation("covers"), CoverStatus(None, None))
            self.assertEqual(len(requests), 154)
            self.assertEqual(set(requests), set(shelf.covers))
            self.assertEqual(sum(v is None for v in shelf.covers.values()), 77)
            with patch.object(shelf.canvas, "winfo_height", return_value=500):
                shelf._paint()
                self.assertEqual(len(shelf.covers), 128)
                self.assertFalse(shelf.pending)
                self.assertTrue(all(row.cover in shelf.covers for row in rows[:44]))

    def test_reentry_invalidates_covers_removed_by_another_process(self):
        shelf = self.ui.shelf
        url = self.b.cover + "?v=123"
        cache.directory("covers", create=True)
        path = covers._path(url)
        self.cover.save(path)
        shelf._fetch(url)
        self.root.update()
        photo = shelf.covers[url]
        self.ui.select("books")
        self.root.update()
        self.assertIs(shelf.covers[url], photo)
        path.unlink()  # 模拟另一个进程清理文件，本进程的清理计数不会变化。
        self.ui.select("books")
        self.root.update()
        self.assertNotIn(url, shelf.covers)
        self.assertNotIn(url, shelf._status)

    def test_clear_drops_late_cover_and_waits_for_next_browse(self):
        shelf = self.ui.shelf
        self.ui._toggle_view()
        epoch = cache.generation("covers")
        shelf.pending.add(self.b.cover)
        self.ui.clear_cache("covers")
        cache.clear("covers")
        shelf._loaded(self.b.cover, self.cover, epoch, CoverStatus(None, None))
        with patch.object(shelf, "winfo_ismapped", return_value=True), \
             patch.object(shelf.canvas, "winfo_width", return_value=344), \
             patch.object(shelf.canvas, "winfo_height", return_value=300):
            shelf._resize()
            self.root.update()
            self.assertFalse(shelf.covers or shelf.pending)
            self.fetch.assert_not_called()
            self.ui.select("books")
            self.root.update()
            self.assertTrue(shelf.covers[self.b.cover])
            self.fetch.assert_called_once()

    def test_catalog_rechecks_on_activation_shows_age_and_keeps_selection(self):
        def data(title):
            return {"one": {"id": "one", "display_name": title, "resource_type_code": "assets_document"}}

        def activate():
            self.ui.last_check = -10
            self.ui._activated(SimpleNamespace(widget=self.root))
            self.root.update()

        self.ui.clear_cache("catalogs")
        with patch.object(catalog.ResourceHelper, "fetch_book_list", return_value=data("教材旧版")) as fetch:
            self.ui.select("books")
            self.root.update()
            self.assertEqual(self.ui.rows[0].title, "教材旧版")
            self.selected.toggle([self.ui.rows[0]])
            self.ui.filters["books"].set_query("教材")
            self.ui.select("books")
            self.root.update()
            self.assertEqual(fetch.call_count, 1)
            # 模拟另一实例写出新版，再模拟窗口一直打开到目录过期。
            fetch.return_value = data("教材新版")
            catalog.ResourceHelper().refresh("books")
            activate()
            self.assertEqual(self.ui.rows[0].title, "教材新版")
            self.assertEqual(fetch.call_count, 2)
            os.utime(cache.catalog_path("books"), (1_750_000_000, 1_750_000_000))
            fetch.side_effect = Timeout()
            activate()
            self.assertIn("2025", self.ui.note["text"])
            self.assertIn("超时", self.ui.note["text"])
            self.assertIn(self.ui.rows[0].url, self.selected.items)
            self.assertEqual(self.ui.query.get(), "教材")
            self.ui.select("books")
            self.root.update()
            self.assertEqual(fetch.call_count, 3)
            self.ui.refresh_button.invoke()
            self.root.update()
            self.assertEqual(fetch.call_count, 4)
            self.assertIn("更新失败", self.ui.note["text"])
            fetch.side_effect = None
            with patch.object(Path, "replace", side_effect=PermissionError()):
                self.ui.refresh_button.invoke()
                self.root.update()
            self.assertIn("未能保存", self.ui.note["text"])
            self.ui.clear_cache("catalogs")
            cache.clear("catalogs")
            activate()
            self.assertFalse(self.ui.rows or self.ui.loading or self.ui.catalogs)
            self.assertEqual(fetch.call_count, 5)
            self.assertTrue(self.selected.items)

    def test_late_catalog_callback_cannot_restore_cleared_results(self):
        with patch.object(catalog.ResourceHelper, "refresh", return_value=RESOURCES):
            self.ui.refresh_catalog()
            self.ui.clear_cache("catalogs")
            cache.clear("catalogs")
            self.root.update()
        self.assertFalse(self.ui.catalogs or self.ui.shelf.rows or self.ui.tree.leaves)
        self.assertFalse(self.ui.loading)
        self.assertTrue(self.ui.refresh_button.instate(["!disabled"]))

    def test_shadow_follows_the_visible_cover_without_transparent_padding(self):
        # 宽幅封面在缓存画布中上下留白，投影应贴合实际封面。
        image = Image.new("RGBA", (256, 336))
        image.paste("blue", (0, 104, 256, 232))
        self.fetch.return_value = image
        self.ui._toggle_view()
        shelf = self.ui.shelf
        canvas = shelf.canvas
        with patch.object(shelf, "winfo_ismapped", return_value=True), \
             patch.object(canvas, "winfo_width", return_value=344), \
             patch.object(canvas, "winfo_height", return_value=300):
            shelf._resize()
            self.root.update()
            shadow, = (key for key in canvas.find_all() if canvas.type(key) == "rectangle")
            x1, y1, x2, y2 = canvas.coords(shadow)
            self.assertEqual((x2 - x1, y2 - y1), (100, 50))

    def test_covers_of_different_resolutions_fit_the_shelf_without_stretching(self):
        # 平台有些课程只提供 83 × 129 的封面。同样比例的大图和小图在书架上应当一样大。
        shelf = self.ui.shelf
        for size, scale, expected in (
            ((83, 129), 1.0, (85, 132)),
            ((1660, 2580), 1.0, (85, 132)),
            ((83, 129), 1.5, (127, 198)),
            ((1660, 2580), 1.5, (127, 198)),
            ((2400, 3600), 2.0, (176, 264)),
            ((80, 40), 1.0, (100, 50)),
            ((2400, 1200), 1.0, (100, 50)),
        ):
            with self.subTest(size=size, scale=scale), patch.object(runtime, "ui_scale", scale):
                self.fetch.return_value = fit_cover_image(Image.new("RGB", size, "blue"), THUMBNAIL)
                shelf._fetch(self.b.cover)
                self.root.update()
                photo = shelf.covers[self.b.cover]
                self.assertEqual((photo.width(), photo.height()), expected)

    def test_small_height_shows_titles_before_loading_covers(self):
        shelf = self.ui.shelf
        self.ui._toggle_view()
        with patch.object(shelf, "winfo_ismapped", return_value=True), \
             patch.object(shelf.canvas, "winfo_width", return_value=552), \
             patch.object(shelf.canvas, "winfo_height", return_value=92):
            shelf._resize()
            self.root.update()
            self.assertTrue(shelf.compact)
            self.assertLess(shelf.stride, 92)
            self.fetch.assert_not_called()
            titles = [shelf.canvas.itemcget(k, "text") for k in shelf.canvas.find_all() if shelf.canvas.type(k) == "text"]
            self.assertIn(self.a.title, titles)
            self.assertIn(self.b.title, titles)
            self.assertEqual(self.ui.toggle_view.name, "list")
        self.ui._toggle_view()
        self.assertEqual(self.ui.toggle_view.name, "grid")

    def test_year_is_visible_with_long_edition_in_both_card_layouts(self):
        self.ui._toggle_view()
        shelf = self.ui.shelf
        canvas = shelf.canvas
        path = ("电子教材", "小学", "英语", "示例出版社英语版（主编：示例姓名）")
        editions = tuple(Entry(str(y), "英语 三年级上册", path, f"{self.a.url}-{y}", "assets_document", year=y)
                         for y in (2026, 2025))
        shelf.editions = {editions[0].key: editions}
        for height, compact in ((330, False), (140, True)):
            with self.subTest(compact=compact), patch.object(shelf, "winfo_ismapped", return_value=True), \
                 patch.object(canvas, "winfo_width", return_value=515), patch.object(canvas, "winfo_height", return_value=height):
                shelf.set_rows(list(editions))
                self.root.update()
                self.assertEqual(shelf.compact, compact)
                labels = [canvas.itemcget(i, "text") for i in canvas.find_all() if canvas.type(i) == "text"]
                for row in editions:
                    self.assertTrue(any(f"{row.year} 年度" in text for text in labels), labels)
                self.assertIn("2 个版本", labels)
                self.assertTrue(canvas.find_withtag("years"))

    def test_long_book_title_preserves_the_actual_grade_and_volume(self):
        face = self.ui.shelf.face
        width = face.measure("英语…五年级下册")
        for volume in ("五年级下册", "六年级上册"):
            text = bookshelf._fit("英语（三年级起点）" + volume, face, width, keep_volume=True)
            self.assertTrue(text.endswith(volume), text)
            self.assertLessEqual(face.measure(text), width)

    def test_category_caption_opens_without_selecting_descendants(self):
        key = self.key()
        self.tree.item(key, open=False)
        event = tk.Event()
        event.x = event.y = 8
        with patch.object(self.tree, "identify_row", return_value=key), \
             patch.object(self.tree, "identify_element", return_value="Treeitem.text"):
            self.assertEqual(self.ui.tree._click(event), "break")
            self.assertTrue(self.tree.item(key, "open"))
            self.assertEqual(self.ui.tree._double_click(event), "break")
            self.assertEqual(self.selected.items, {})

    def test_horizontal_scroll_tracks_only_expanded_branches(self):
        runtime.ui_scale = 1.5
        theme.apply_theme("dark")
        self.root.attributes("-alpha", 0.0)
        self.root.overrideredirect(True)
        self.root.geometry("760x560")
        self.ui.pack(fill="both", expand=True)
        self.root.deiconify()
        rows = [
            Entry("a", "篇幅很长的教材标题" * 20, ("小学", "语文", "第一单元"), self.a.url, self.a.kind),
            Entry("b", "教案", ("小学", "数学", "很长的章节名" * 12), self.b.url, self.b.kind),
        ]
        self.ui.tree.set_rows(rows)
        self.root.update()
        unit = self.tree.parent(self.key(rows[0]))
        subject = self.tree.parent(unit)
        other = self.tree.parent(self.tree.parent(self.key(rows[1])))
        bar = next(w for w in self.ui.tree.winfo_children()
                   if w.winfo_class() == "TScrollbar" and str(w["orient"]) == "horizontal")
        stamp = 0

        def click(key):
            nonlocal stamp
            stamp += 1000
            x, y, _, height = self.tree.bbox(key, "#0")
            for event in ("<ButtonPress-1>", "<ButtonRelease-1>"):
                self.tree.event_generate(event, x=x + runtime.scaled(8), y=y + height // 2, time=stamp)
            self.root.update()

        def press(key, name):
            self.tree.focus(key)
            # 透过控件自身或 Treeview 类的键盘绑定，避免向桌面索取焦点。
            event = f"<{name}>"
            command = self.tree.bind(event) or self.tree.bind_class(self.tree.winfo_class(), event)
            self.root.tk.call("bind", self.tree, "<<TestTreeKey>>", command)
            self.tree.event_generate("<<TestTreeKey>>")
            self.root.update()

        def check_scroll(needed):
            self.assertEqual(bool(bar.winfo_ismapped()), needed)
            self.assertEqual(self.tree.xview() != (0.0, 1.0), needed)
            return self.tree.column("#0", "minwidth")

        with patch.object(resource_tree.font.Font, "measure", side_effect=AssertionError("展开时重复测量文字")):
            check_scroll(False)
            click(subject)
            check_scroll(False)  # 第一单元仍折叠。
            click(unit)
            widest = check_scroll(True)
            click(subject)
            check_scroll(False)
            press(other, "Right")
            medium = check_scroll(True)  # 仅章节名超宽，教案仍隐藏。
            self.assertLess(medium, widest)
            press(subject, "Return")
            self.assertEqual(check_scroll(True), widest)  # 重新展开时保留第一单元的状态。
            self.tree.xview_moveto(1)
            self.root.update()
            self.assertGreater(self.tree.xview()[0], 0)
            press(subject, "Left")
            self.assertEqual(check_scroll(True), medium)
            press(other, "Left")
            check_scroll(False)
        self.ui.tree.set_rows([self.a], expand=True)
        self.root.update()
        check_scroll(False)

    def test_filtered_category_only_toggles_visible_resources(self):
        self.filter("上册")
        self.toggle()
        self.assertEqual(set(self.selected.items), {self.a.url})
        self.assert_state(None, "checked")
        self.filter("")
        self.assert_state(None, "partial")

    def test_filtered_uncheck_preserves_hidden_selection(self):
        self.toggle()
        self.filter("下册")
        self.toggle()
        self.assertEqual(set(self.selected.items), {self.a.url})
        self.filter("")
        self.assert_state(self.a, "checked")
        self.assert_state(self.b, "unchecked")

    def test_manual_deletion_then_parent_selection_restores_both_urls(self):
        self.toggle()
        self.selected.edit(self.a.url, append=False)
        self.assert_state(self.b, "unchecked")
        self.toggle()
        self.assertEqual(list(self.selected.items), [self.a.url, self.b.url])
        self.assertEqual(self.selected.items[self.a.url], self.a)

    def test_paste_whitespace_and_undo_sync_without_changing_other_urls(self):
        external = "https://basic.smartedu.cn/syncClassroom/classActivity?activityId=manual"
        self.selected.edit(f"  {self.b.url}  \n{external}\n{external}\n", append=True)
        self.assert_state(self.b, "checked")
        self.selected.replace({})
        self.assert_state(self.b, "unchecked")
        self.selected.undo()
        self.assert_state(self.b, "checked")
        self.toggle(self.b)
        self.assertEqual(set(self.selected.items), {external})

    def test_paste_rejects_partial_edits_and_strips_tracking_and_tokens(self):
        self.selected.edit(f"{self.b.url}&tracking=drop&token=test-only", append=True)
        with self.assertRaisesRegex(ValueError, "第 2 行"):
            self.selected.edit(f"{self.a.url}\nhttps://example.com/other", append=True)
        self.assertEqual(set(self.selected.items), {self.b.url})

    def test_course_badge_tracks_the_book_and_fits_long_titles(self):
        title = "同名教材" * 12
        a, b = (Entry(key, title, ("小学",), f"https://example.invalid/{key}", "teachingmaterials")
                for key in ("course-a", "course-b"))
        self.ui.tree.set_rows([a, b], expand=True)
        original = self.tree.column("#0", "minwidth")
        rows = list(entries(RESOURCES, (a.title,), sections=(a.course_section,)))
        self.selected.toggle(rows)
        self.assertIn("已选 2 项", self.tree.item(self.key(a), "text"))
        self.assertNotIn("已选", self.tree.item(self.key(b), "text"))
        wider = self.tree.column("#0", "minwidth")
        self.assertGreater(wider, original)
        theme.apply_theme("dark")
        self.assertEqual(self.tree.column("#0", "minwidth"), wider)
        self.selected.replace({})
        self.assertEqual(self.tree.column("#0", "minwidth"), original)

    def test_late_chapter_load_does_not_replace_the_current_source(self):
        course = Entry("course", "课本", (), "https://basic.smartedu.cn/syncClassroom", "teachingmaterials")
        with patch("src.tchmaterial_parser.ui.catalog_view.lessons.fetch_lesson_tree", return_value=RESOURCES):
            self.ui.open_course(course)
            self.ui.back()
            self.root.update()
        self.assertIsNone(self.ui.course)
        self.assertEqual(self.ui.rows, [self.a, self.b])

    def test_missing_cover_does_not_disable_navigation(self):
        self.ui._toggle_view()
        shelf = self.ui.shelf
        shelf._key(SimpleNamespace(keysym="End"))
        shelf._key(SimpleNamespace(keysym="space"))
        self.assertEqual(set(self.selected.items), {self.b.url})
        self.ui._toggle_view()
        self.assert_state(self.b, "checked")


@pytest.mark.parametrize("case", unittest.defaultTestLoader.getTestCaseNames(ResourceTreeUITest))
def test_resource_tree_interaction(case, run_tk):
    run_tk(case, timeout=20)


if __name__ == "__main__":
    result = unittest.TextTestRunner().run(unittest.TestSuite([ResourceTreeUITest(sys.argv[1])]))
    raise SystemExit(77 if result.skipped else int(not result.wasSuccessful()))
