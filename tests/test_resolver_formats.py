"""用最小的合成响应记录官网不同资源的文件选择规则。"""

from unittest.mock import Mock, patch

import pytest
from requests import HTTPError, Response, Timeout

from src.tchmaterial_parser import api, network, resolver
from src.tchmaterial_parser.formats import select_file
from src.tchmaterial_parser.resolver import parse_formats


LESSON = "https://basic.smartedu.cn/syncClassroom/classActivity?activityId=sample"
BOOK = "https://basic.smartedu.cn/tchMaterial/detail?contentId=sample"


def item(fmt, flag, size=1, **extra):
    return {"ti_format": fmt, "ti_file_flag": flag, "ti_size": size,
            "ti_storage": f"https://example.org/{flag}.{fmt}", **extra}


def test_source_pptx_can_only_have_ti_storages_and_precedes_pdf_preview():
    # 9 册信息科技课程中的 PPTX 仅在 ti_storages 提供，且 PDF 预览排在它之前。
    files = [
        item("pdf", "pdf", 80),
        item("pptx", "source", 350, ti_storage=None, ti_storages=["", "https://example.org/source.pptx"]),
    ]
    assert select_file(files).url == "https://example.org/source.pptx"
    assert select_file(files).size == 350
    assert select_file(files, formats=parse_formats("pdf")).note == "PDF 预览版"
    assert select_file(files, formats=parse_formats("video")) is None


@pytest.mark.parametrize("field, value", [("id", ["bad"]), ("version_id", {"key": "wrong"}), ("id", [])])
def test_bad_identifier_does_not_drop_other_attachments_or_pages(monkeypatch, field, value):
    topic = BOOK + "&contentType=thematic_course"
    document = {"title": "正常文档", "ti_items": [item("pdf", "source")]}

    def detail(url):
        if url.endswith("list.json"):
            return [dict(document, id="good", version_id="1.2"), {**document, "title": "异常附件", field: value}]
        return dict(document, id="book") if "other" in url else {"title": "专题"}

    monkeypatch.setattr(api, "_json", detail)
    result = resolver.resolve_many([topic, BOOK.replace("sample", "other")], resolver.Options(include_audio=False))
    assert [f.resource_id for f in result.files] == ["good", "book"]
    assert len(result.warnings) == 1 and "异常附件" in result.warnings[0]
    assert "编号" in result.warnings[0] and not result.errors


def test_invalid_optional_metadata_cannot_break_search(monkeypatch):
    source = item("pdf", "source", size={})
    document = {"title": "测试资料", "resource_type_code_name": ["错误类型"], "ti_items": [source]}
    monkeypatch.setattr(api, "_json", lambda _url: document)
    result = resolver.resolve_many([BOOK], resolver.Options(include_audio=False))
    file, = result.files
    assert file.size == 0 and file.role == "文档"
    assert resolver.file_matcher("测试 文档")(file)


def test_real_file_precedence_and_hls_height_selection():
    def stream(res):
        # 元数据标记不能替代实际文件检查，播放清单的 ti_size 也不是视频大小。
        props = {"encryption": "drm", "requirements": [
            {"name": "Height", "value": str(res)}, {"name": "total_size", "value": "24000"},
        ]}
        return item("m3u8", f"href-{res}p-m3u8", 15, custom_properties=props)

    files = [stream(n) for n in (1080, 360, 480, 720, 1080)]
    choice = select_file(files, 800)
    assert choice.quality == 720 and choice.size == 24000
    assert choice.qualities == (1080, 720, 480, 360)
    assert select_file(files, 240).quality == 360
    assert select_file(files).quality == 1080
    files.append(item("mp4", "source", 78000))
    assert select_file(files).stream == ""
    assert select_file(files).url.endswith("source.mp4")


def test_course_attachment_names_preserve_child_title_and_offline_sibling():
    root = {"title": "Unit 1 Period 1", "relations": {"national_course_resource": [
        {"id": "v", "title": "视频课程", "ti_items": [item("m3u8", "href")]},
        {"id": "broken", "title": "旧资料", "status": "OFFLINE"},
        *[{"id": str(n), "title": title, "global_title": {"zh-CN": "Unit 1 Period 1"}, "ti_items": [item("pdf", "pdf")]}
          for n, title in enumerate(["教学设计", "学习任务单", "课后练习"])],
    ]}}
    with patch.object(api, "_json", return_value=root):
        page = api.resolve_page(LESSON)
    assert [r.title for r in page.files] == ["视频课程", "教学设计", "学习任务单", "课后练习"]
    assert all(r.relative_dir[-1] == "Unit 1 Period 1" for r in page.files)
    assert page.warnings == ["旧资料，已下线"]


def test_annual_tag_is_not_the_curriculum_year():
    root = {"title": "根据 2022 年版课程标准修订", "tag_list": [{"tag_dimension_id": "bknd", "tag_name": "2026年度"}],
            "ti_items": [item("pdf", "source")]}
    with patch.object(api, "_json", return_value=root):
        assert api.resolve_page(BOOK, include_audio=False).files[0].year == 2026


@pytest.mark.parametrize("url", [
    "https://example.org/tchMaterial/detail?contentId=sample",
    "https://basic.smartedu.cn/syncClassroom/detail?resourceId=id&resourceType=../../other",
    "https://basic.smartedu.cn/qualityCourse?courseId=x%2Fy",
    "https://basic.smartedu.cn/syncClassroom/prepare/detail",
])
def test_invalid_urls_never_make_a_request(url):
    with patch.object(api, "_json") as request:
        assert api.resolve_page(url).errors
    request.assert_not_called()


@pytest.mark.parametrize(("extension", "stream"), [("mp4", ""), ("m3u8", "hls")])
def test_direct_platform_video_is_deduplicated_and_filtered_without_request(extension, stream):
    url = f"https://v3.ykt.cbern.com.cn/65/video/demo.1920.1080/demo.{extension}"
    assert network.page_link(url) == url
    with patch.object(api, "_json") as request:
        result = resolver.resolve_many([url, url], resolver.Options(formats=parse_formats("video")))
        filtered = resolver.resolve_many([url], resolver.Options(formats=parse_formats("pdf")))
    request.assert_not_called()
    assert not result.errors and len(result.files) == 1
    file, = result.files
    assert (file.title, file.url, file.stream, file.file_format) == ("demo", url, stream, "mp4")
    assert filtered.errors and not filtered.files


@pytest.mark.parametrize("url", [
    "https://v3.ykt.cbern.com.cn/clip.m3u8?token=example",
    "https://v3.ykt.cbern.com.cn/clip.m3u8#fragment",
    "https://v3.ykt.cbern.com.cn.evil.invalid/file.mp4",
    "https://user@v3.ykt.cbern.com.cn/file.mp4",
    "http://v3.ykt.cbern.com.cn/video.mp4",
    "https://v3.ykt.cbern.com.cn/test/../video.mp4",
    "https://v3.ykt.cbern.com.cn/lesson.ts",
    "https://r1-ndr-private.ykt.cbern.com.cn/video.mp4",
])
def test_reject_unsupported_media_links(url):
    assert not network.page_link(url)
    with patch.object(api, "_json") as request:
        assert api.resolve_page(url).errors
    request.assert_not_called()


def test_textbook_outline_does_not_depend_on_year_or_first_storage():
    data = {"ti_items": [item("pdf", "source"), item("json", "ebook_mapping", ti_storage=None),
                         item("json", "ebook_mapping", ti_storage=None, ti_storages=["https://example.org/map"])]}
    with patch.object(api, "_json", return_value=data):
        book, = api.resolve_page(BOOK, bookmarks=True, include_audio=False).files
        other, = api.resolve_page(LESSON).files
    assert book.is_textbook and not book.year and book.has_outline
    assert book.mapping_url == "https://example.org/map"
    assert not other.is_textbook


def test_tree_timeout_keeps_mapping_pages():
    response = {"ebook_id": "book", "mappings": [{"node_id": "missing"}, {"node_id": "unit", "page_number": 7}]}
    with patch.object(api, "_json", side_effect=[response, Timeout()]):
        chapters, warning = api.load_outline("https://example.org/map")
    assert chapters == [{"title": "第 1 节 (P7)", "page_index": 7}]
    assert "页码书签" in warning


def test_missing_mapping_is_not_misreported_as_success():
    response = Response()
    response.status_code = 403
    with patch.object(api, "_json", side_effect=HTTPError(response=response)):
        chapters, warning = api.load_outline("https://example.org/map")
    assert not chapters and "403" in warning


def test_empty_page_list_does_not_turn_a_chapter_tree_into_bookmarks():
    with patch.object(api, "_json", return_value={"ebook_id": "book", "mappings": []}) as get:
        chapters, warning = api.load_outline("https://example.org/map")
    assert not chapters and warning == "未添加书签，平台没有给出这一版的章节页码"
    get.assert_called_once()


def test_mapping_retries_temporary_400_on_same_url_only(monkeypatch):
    monkeypatch.setattr(network, "_400_RETRY_DELAYS", (0,))
    url = "https://example.org/map"
    with patch.object(api.session, "get") as get, patch.object(api, "request_headers") as headers:
        bad, ok, tree = Mock(status_code=400), Mock(status_code=200), Mock(status_code=200)
        ok.json.return_value = {"ebook_id": "book", "mappings": [{"node_id": "a", "page_number": 2}]}
        tree.json.return_value = [{"id": "a", "title": "unit"}]
        get.side_effect = [bad, ok, tree]
        chapters, warning = api.load_outline(url)
    assert not warning and chapters == [{"title": "unit", "page_index": 2}]
    bad.close.assert_called_once()
    assert [call.args[0] for call in get.call_args_list[:2]] == [url, url]
    assert [call.args[0] for call in headers.call_args_list] == [url, url]
    assert all(call.kwargs["purpose"] == "outline" for call in headers.call_args_list)


def test_missing_data_and_wrong_file_type_are_distinct():
    with patch.object(api, "_json", return_value={"status": "OFFLINE"}):
        assert "下线" in api.resolve_page(LESSON).errors[LESSON]
    with patch.object(api, "_json", return_value={"ti_items": [item("pdf", "pdf")]}):
        assert "格式" in api.resolve_page(LESSON, formats=parse_formats("video")).errors[LESSON]


def test_course_hour_ids_control_both_selection_and_distinct_locations():
    # 真实 “电化学专题” 按索引引用每课时的文件。两组附件名相同，不能落在同一目录。
    root = {"title": "电化学专题", "relations": {"course": [
        {"id": f"v{i}", "title": title, "ti_items": [item("pdf", "pdf")]}
        for i, title in enumerate(["课件", "练习", "课件", "练习"])
    ]}, "resource_structure": {"relations": [
        {"id": "lesson_1", "title": "第一课时", "res_ref": ["$.relations.course[0,1]"]},
        {"id": "lesson_2", "title": "第二课时", "res_ref": ["$.relations.course[2,3]"]},
    ]}}
    with patch.object(api, "_json", return_value=root):
        all_files = api.resolve_page(LESSON).files
        second = api.resolve_page(LESSON + "&classHourId=lesson_2").files
        unknown = api.resolve_page(LESSON + "&classHourId=lesson_3")
        root.pop("resource_structure")
        no_map = api.resolve_page(LESSON + "&classHourId=lesson_1")
    assert len(all_files) == 4
    assert all_files[0].relative_dir == ("电化学专题", "第一课时")
    assert [f.sections[-1].key for f in all_files] == ["lesson_1", "lesson_1", "lesson_2", "lesson_2"]
    assert list(filter(resolver.file_matcher("电化学 第二课时 课件"), all_files)) == [all_files[2]]
    assert [f.resource_id for f in second] == ["v2", "v3"]
    assert second[0].relative_dir == ("电化学专题", "第二课时")
    assert unknown.errors and not unknown.files
    assert no_map.errors and not no_map.files


def test_course_audio_is_not_a_textbook_supplement():
    audio = {"title": "英语听力", "ti_items": [item("mp3", "source")]}
    with patch.object(api, "_json", return_value={"title": "第一课", "relations": {"course": [audio]}}):
        track, = api.resolve_page(LESSON, include_audio=False).files
    assert track.file_format == "mp3"
    assert [s.kind for s in track.sections] == ["lesson"]


def test_quality_change_uses_existing_metadata_and_updates_size_format_and_url():
    stream = item("m3u8", "href-480p-m3u8", 13, custom_properties={
        "requirements": [{"name": "total_size", "value": "2300000"}]})
    direct = item("mp4", "source", 7_000_000, custom_properties={
        "requirements": [{"name": "Height", "value": "1080"}]})
    with patch.object(api, "_json", return_value={"id": "lesson", "title": "课时", "ti_items": [stream, direct]}) as get:
        best = api.resolve_page(LESSON).files[0]
        normal = best.with_quality(720)
        assert best.quality == 1080 and not best.stream and best.size == 7_000_000
        assert normal.quality == 480 and normal.size == 2_300_000 and normal.stream == "hls"
        assert normal.url == stream["ti_storage"] and best.url == direct["ti_storage"]
        assert normal.with_quality(0) == best
        assert best.identity != normal.identity
        assert get.call_count == 1


def test_teacher_attachment_names_include_their_distinct_roles():
    record = {"title": "第一课时", "ti_items": [item("pdf", "pdf")],
              "tag_list": [{"tag_dimension_id": "bklx", "tag_name": "学习任务单"}]}
    with patch.object(api, "_json", return_value=record):
        info = api.resolve_page("https://basic.smartedu.cn/syncClassroom/prepare/detail?resourceId=example")
    assert info.files[0].title == "第一课时 - 学习任务单"


def test_cancel_during_details_stops_followup_audio_and_chapter_requests():
    from threading import Event
    from src.tchmaterial_parser import lessons

    cancel = Event()

    def pending(_url):
        cancel.set()
        return {"title": "教材"}

    with patch.object(api, "_json", side_effect=pending) as request:
        assert api.resolve_page(BOOK, cancel=cancel).cancelled
        assert request.call_count == 1
    cancel.clear()
    with patch.object(lessons, "public_json", side_effect=lambda _, **kw: cancel.set() or []), \
            patch("src.tchmaterial_parser.catalog.public_json") as request:
        assert lessons.fetch_lesson_tree("national", "sample", cancel) == {}
        request.assert_not_called()
