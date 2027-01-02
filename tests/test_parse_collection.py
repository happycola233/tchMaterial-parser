import threading
from typing import get_type_hints

import pytest

from src.tchmaterial_parser import api, resolver
from src.tchmaterial_parser.library import Entry
from src.tchmaterial_parser.models import Resolution, ResourceInfo, Section


def resource(url: str) -> ResourceInfo:
    return ResourceInfo("资源", url, "pdf", [])


def test_callback_annotations_can_be_evaluated():
    # Python 3.14 延迟求值注解，显式求值以免启动错误被新版解释器掩盖。
    get_type_hints(resolver.resolve_many)


def test_flattens_and_deduplicates_preserving_selection_order(monkeypatch):
    def resolve(url, *args, **kwargs):
        return Resolution([resource(url), resource("shared")])

    monkeypatch.setattr(api, "resolve_page", resolve)
    results = resolver.resolve_many(["url-2", "url-1", "url-1"])
    assert [item.url for item in results.files] == ["url-2", "shared", "url-1"]
    assert not results.errors


def test_page_failure_does_not_interrupt_batch_or_progress(monkeypatch):
    def resolve(url, *args, **kwargs):
        if url == "bad":
            raise TimeoutError("模拟超时")
        return Resolution([resource(url)])

    progress = []
    monkeypatch.setattr(api, "resolve_page", resolve)
    result = resolver.resolve_many(["first", "bad", "third"], progress=lambda n, total: progress.append((n, total)))
    assert result.errors == {"bad": "模拟超时"}
    assert [r.url for r in result.files] == ["first", "third"]
    assert progress == [(1, 3), (2, 3), (3, 3)]


def test_cancelling_parse_does_not_submit_the_entire_book(monkeypatch):
    called = []
    stop = threading.Event()

    def resolve(url, *args, **kwargs):
        called.append(url)
        stop.set()
        return Resolution([resource(url)])

    monkeypatch.setattr(api, "resolve_page", resolve)
    result = resolver.resolve_many([str(n) for n in range(200)], cancel=stop)
    assert result.cancelled and len(called) <= 3


def test_expands_real_lesson_shape_and_limits_chapter(monkeypatch):
    tree = {name: {"display_name": name, "children": {name: {"id": name, "url": name, "display_name": "第一课"}}}
            for name in ("第二单元", "第三单元")}
    monkeypatch.setattr(resolver, "resolve_lesson_link", lambda url, **kw: ("national", "material"))
    monkeypatch.setattr(resolver, "fetch_lesson_tree", lambda *_: tree)
    monkeypatch.setattr(api, "resolve_page", lambda url, *a, **kw: Resolution([resource(url)]))
    results = resolver.resolve_many(["book"], resolver.Options(chapter="第三"))
    assert [(r.url, r.relative_dir) for r in results.files] == [("第三单元", ("第三单元",))]
    assert [s.title for s in results.files[0].sections] == ["自主学习 · 链接 1", "第三单元"]


def test_repeated_activity_is_only_one_group_and_does_not_change_paths(monkeypatch):
    book = Section("book", "同名教材", "course")
    branch = Section("activity", "国家课 · 看图说话")
    hour = Section("lesson_2", "第二课时", "hour")
    origin = Entry("entry", "第二课时", ("单元",), "page", "national_lesson", sections=(book, branch))
    source = resource("asset")._replace(relative_dir=("小学", "语文"), sections=(
        Section("activity", "看图说话", "lesson"), hour,
    ))
    monkeypatch.setattr(api, "resolve_page", lambda *_a, **_kw: Resolution([source]))
    result = resolver.resolve_many([origin.url], origins={origin.url: origin})
    assert result.files == [source._replace(sections=(book, branch, hour))]
    assert result.files[0].identity == source.identity
    teacher = Entry("doc", "课件", ("单元", "第二课时"), "page", "coursewares", sections=(book, branch, hour))
    assert resolver._with_origin(resource("doc"), teacher).relative_dir == ("单元",)


def test_duplicate_chapter_mounts_resolve_once_without_losing_class_hours(monkeypatch):
    root = "https://basic.smartedu.cn/syncClassroom/classActivity?activityId=demo"
    first = root + "&chapterId=a&classHourId=lesson_1"
    other = root + "&chapterId=b&classHourId=lesson_1"
    second = root + "&chapterId=a&classHourId=lesson_2"
    monkeypatch.setattr(api, "resolve_page", lambda url, *a, **kw: Resolution([resource(url)]))
    result = resolver.resolve_many([first, other, second])
    assert result.attempted == [first, second]
    assert [f.url for f in result.files] == [first, second]


@pytest.mark.parametrize("same_detail", [True, False])
def test_all_chapter_origins_are_searchable_without_combining_unrelated_keywords(monkeypatch, same_detail):
    base = "https://basic.smartedu.cn/syncClassroom/classActivity?activityId="
    chapter = base + "demo&chapterId=a"
    topic = base + ("demo" if same_detail else "other") + "&chapterId=b"
    entries = {
        url: Entry(name, name, (name,), url, "national_lesson", sections=(Section(name, name),))
        for url, name in [(chapter, "第二章"), (topic, "综合专题")]
    }
    calls = []

    def resolve(url, *args, **kwargs):
        calls.append(url)
        return Resolution([resource("shared")._replace(page_url=url, sections=(Section("r", "化学反应速率"),))])

    monkeypatch.setattr(api, "resolve_page", resolve)
    for order in ([chapter, topic], [topic, chapter]):
        calls.clear()
        file, = resolver.resolve_many(order, origins=entries).files
        assert len(calls) == (1 if same_detail else 2)
        assert file.page_url == order[0] and file.relative_dir == entries[order[0]].path
        assert resolver.file_matcher("综合专题 化学反应速率")(file)
        assert resolver.file_matcher("第二章 化学反应速率")(file)
        assert not resolver.file_matcher("第二章 综合专题")(file)
        assert file.source_urls == {chapter, topic}


def test_identical_url_in_two_chapters_keeps_both_paths_and_book(monkeypatch):
    tree = {name: {"display_name": name, "children": {"r": {"url": "same", "display_name": "微课"}}}
            for name in ("第一章", "第二章")}
    monkeypatch.setattr(resolver, "resolve_lesson_link", lambda url, **kw: ("national", "material"))
    monkeypatch.setattr(resolver, "fetch_lesson_tree", lambda *_: tree)
    monkeypatch.setattr(api, "resolve_page", lambda url, *a, **kw: Resolution([resource(url)._replace(page_url=url)]))
    result = resolver.resolve_many(["book"])
    file, = result.files
    assert result.attempted == ["same"] and file.source_urls == {"same", "book"}
    assert resolver.file_matcher("第二章")(file) and resolver.file_matcher("第一章")(file)


def test_unmatched_formats_do_not_fail_mixed_course_download(monkeypatch):
    def choose(url, *args, **kwargs):
        if url == "pdf":
            return Resolution(files=[resource(url)])
        return Resolution(errors={url: "无匹配格式"}, unmatched=True)

    monkeypatch.setattr(api, "resolve_page", choose)
    result = resolver.resolve_many(["ppt", "pdf"], resolver.Options(formats=frozenset(["pdf"])))
    assert not result.errors and len(result.files) == 1
    assert resolver.resolve_many(["ppt"]).errors == {"ppt": "无匹配格式"}
