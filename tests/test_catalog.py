import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from requests import Timeout

from src.tchmaterial_parser import cache, catalog, lessons, library


def _hierarchy(keys):
    nodes = []
    for key in reversed(keys):
        nodes = [{"children": [{"tag_id": key, "tag_name": key, "hierarchies": nodes}]}]
    return nodes


def _book(key, year, volume="上册", **changes):
    labels = dict(zxxxd="middle", zxxxk="english", zxxbb="bnu", zxxnj="grade7", zxxcc=volume)
    labels.update(changes)
    tags = [
        {"tag_dimension_id": dim, "tag_id": {"上册": "upper", "下册": "lower"}.get(name, name)}
        for dim, name in labels.items()
    ]
    if year:
        tags.append({"tag_dimension_id": "bknd", "tag_name": f"{year}年度"})
    return {
        "id": key, "title": "义务教育教科书 英语 七年级", "tag_paths": [f"root/books/grade/{key}"],
        "tag_list": tags, "resource_type_code": "assets_document",
        "custom_properties": {
            "thumbnails": ["https://r1-ndr.ykt.cbern.com.cn/cover.jpg?v=42"],
            "preview": {"Slide1": "preview-not-needed"},
        },
        "ti_items": [{"ti_storage": "not-for-the-cache"}],
    }


@pytest.fixture
def helper(tmp_path, monkeypatch):
    monkeypatch.setenv("TCHMATERIAL_CACHE_DIR", str(tmp_path / "cache"))
    return catalog.ResourceHelper()


def _serve_books(monkeypatch, rows):
    def public_json(url, **kwargs):
        if url.endswith("tch_material_tag.json"):
            groups = _hierarchy(["books", "grade"]) + _hierarchy(["empty"])
            return {"hierarchies": groups + [None, {}, {"children": ["bad"]}]}
        if url.endswith("data_version.json"):
            return {"urls": f"{catalog.PUBLIC_ROOT}/rows.json"}
        assert url.endswith("/rows.json")
        return rows

    monkeypatch.setattr(catalog, "public_json", public_json)


def _ids(tree):
    return [leaf["id"] for leaf in catalog.iter_leaves(tree)]


def test_numbered_chapter_terms_keep_each_number_with_its_label():
    tree = {"module": {"display_name": "Module 1 英语", "children": {
        "one": {"id": "one", "display_name": "Unit 1 Growing up · Period 1"},
        "ten": {"id": "ten", "display_name": "Unit 10 Period 1"},
        "eleven": {"id": "eleven", "display_name": "Unit 1 Period 11"},
        "two": {"id": "two", "display_name": "Unit 1 Period 2"},
    }}}
    assert _ids(catalog.filter_resource_items(tree, "Unit 1 Period 1")) == ["one"]
    assert _ids(catalog.filter_resource_items(tree, "unit10 英语 period 1")) == ["ten"]


def test_compiled_query_allows_spacing_and_unordered_keywords():
    matches = catalog.compile_query("  课件  uNiT\t1  英语 Period  1  ")
    assert matches("英语 七年级 / Unit　1 / Period1 / 第一课时 课件")
    assert not matches("英语 Unit 10 / Period 1 课件")
    assert not matches("英语 Unit 1 / Period 11 课件")
    assert catalog.compile_query(" \t ")("任意路径")


def test_latest_per_volume_and_year_selection(helper, monkeypatch):
    # 北师大版七年级英语上册有 2026 年度，下册暂时只有 2025 年度。标题本身不足以判断。
    _serve_books(monkeypatch, [
        _book("top2024", 2024), _book("bottom2024", 2024, "下册"),
        _book("top2026", 2026), _book("bottom2025", 2025, "下册"), _book("top2025", 2025),
        _book("undated", None),
    ])
    tree = helper.refresh("books")
    assert catalog.book_years(tree) == [2026, 2025, 2024]
    latest = catalog.select_book_year(tree)
    assert _ids(latest) == ["top2026", "bottom2025", "undated"]
    assert _ids(catalog.select_book_year(tree, 2025)) == ["bottom2025", "top2025"]
    assert catalog.count_resource_items(catalog.select_book_year(tree, "all")) == 6
    assert catalog.select_book_year(tree, 2027) == {}
    assert _ids(catalog.filter_resource_items(latest, "2026")) == ["top2026"]
    assert _ids(helper.fetch_resource_list()) == _ids(latest)
    assert helper.read_cache("books") == tree


@pytest.mark.parametrize("dim", ["zxxxd", "zxxxk", "zxxbb", "zxxnj", "zxxcc"])
def test_different_edition_keys_keep_both_books(helper, monkeypatch, dim):
    _serve_books(monkeypatch, [_book("a", 2026), _book("b", 2025, **{dim: "other"})])
    assert _ids(helper.fetch_resource_list()) == ["a", "b"]


def test_invalid_book_or_empty_category_never_turns_into_a_resource(helper, monkeypatch):
    rows = [None, {}, _book("good", None)]
    rows.extend({"id": "bad", "tag_paths": paths} for paths in (["root"], ["root/unknown"], [], [None], 10))
    rows.append({"id": "second", "tag_paths": ["bad", "root/books/grade"]})
    _serve_books(monkeypatch, rows)
    tree = helper.fetch_book_list()
    assert list(tree) == ["books"]
    assert _ids(tree) == ["good", "second"]
    empty = {"category": {"display_name": "空分类", "children": {}}}
    assert catalog.count_resource_items(empty) == 0
    assert catalog.filter_resource_items(empty, "空分类") == {}


@pytest.mark.parametrize("age, fresh", [
    (-1, False), (0, True), (86_400_000_000_000 - 1, True), (86_400_000_000_000, False),
])
def test_cache_age_boundaries_use_the_file_timestamp_without_rounding(helper, monkeypatch, age, fresh):
    path = helper._cache_path("books")
    path.parent.mkdir()
    path.touch()
    now = path.stat().st_mtime_ns + age
    monkeypatch.setattr(catalog.time, "time_ns", lambda: now)
    assert helper.cache_fresh("books") is fresh


def test_cache_is_compact_and_failed_refresh_retains_stale_copy(helper, monkeypatch):
    assert not catalog.cache_dir().exists()
    _serve_books(monkeypatch, [_book("book", 2025)])
    original = helper.refresh("books")
    assert helper.cache_fresh("books")
    cache_path, = catalog.cache_dir().iterdir()
    text = cache_path.read_text(encoding="utf-8")
    assert "not-for-the-cache" not in text and "preview-not-needed" not in text
    assert "cover.jpg?v=42" in text
    os.utime(cache_path, (0, 0))
    assert not helper.cache_fresh("books")
    assert helper.read_cache("books") == original
    _serve_books(monkeypatch, [])
    with pytest.raises(ValueError):
        helper.refresh("books")
    assert helper.read_cache("books") == original

    def fail(url, **kwargs):
        raise Timeout()

    monkeypatch.setattr(catalog, "public_json", fail)
    with pytest.raises(Timeout):
        helper.refresh("books")
    assert helper.read_cache("books") == original
    cache_path.write_text('{"broken":', encoding="utf-8")
    assert helper.read_cache("books") is None
    cache_path.write_text('{"broken": {"children": {}}}', encoding="utf-8")
    assert helper.read_cache("books") is None


def test_cache_replace_failure_keeps_previous_directory(helper, monkeypatch):
    _serve_books(monkeypatch, [_book("old", 2024)])
    helper.refresh("books")

    def fail_replace(*args):
        raise PermissionError()

    monkeypatch.setattr(Path, "replace", fail_replace)
    _serve_books(monkeypatch, [_book("new", 2026)])
    assert _ids(helper.refresh("books")) == ["new"]
    assert _ids(helper.read_cache("books")) == ["old"]
    assert len(list(catalog.cache_dir().iterdir())) == 1


def test_untrusted_partition_and_unknown_cache_kind_rejected(helper, monkeypatch):
    monkeypatch.setattr(catalog.session, "get", lambda *a, **kw: pytest.fail("无效地址不得发出请求"))
    with pytest.raises(ValueError):
        catalog.public_json("https://example.org/zxx/part_100.json")
    with pytest.raises(ValueError):
        helper.read_cache("../elsewhere")


@pytest.mark.parametrize(("kind", "keys"), [
    ("national", ["stage", "grade", "subject", "edition", "volume"]),
    ("prepare", ["stage", "subject", "edition", "grade", "volume"]),
])
def test_courses_follow_respective_hierarchy_and_resolve_official_links(helper, monkeypatch, kind, keys):
    from src.tchmaterial_parser.lessons import resolve_lesson_link

    def public_json(url, **kwargs):
        if "/tags/" in url:
            return {"hierarchies": _hierarchy(keys)}
        if "/teachingmaterials/" in url:
            urls = [f"{catalog.PUBLIC_ROOT}/course.json"]
            return urls if kind == "prepare" else {"urls": urls}
        return [
            {"id": "book", "title": "一册", "tag_list": [{"tag_id": key} for key in reversed(keys)]},
            {"id": "wrong", "tag_list": None},
        ]

    monkeypatch.setattr(catalog, "public_json", public_json)
    tree = helper.refresh(kind)
    leaf, = catalog.iter_leaves(tree)
    assert leaf["id"] == "book"
    assert leaf["resource_type_code"] == "teachingmaterials"
    path = "/prepare" if kind == "prepare" else ""
    page = f"https://basic.smartedu.cn/syncClassroom{path}?defaultTag=" + "%2F".join(keys)
    assert resolve_lesson_link(page) == (kind, "book")
    assert resolve_lesson_link(page + "%2Fbook") == (kind, "book")
    assert resolve_lesson_link(leaf["url"]) == (kind, "book")
    assert resolve_lesson_link(page.rsplit("%2F", 1)[0]) is None


@pytest.mark.parametrize(("query", "kept"), [
    ("v=42&other=unused#fragment", "?v=42"), ("other=unused&v=1234567891234", "?v=1234567891234"),
    ("v=22&v=42", ""), ("v=-1", ""), ("v=abc", ""), ("v=" + "1" * 21, ""), ("other=unused", ""),
])
def test_cover_version_is_the_only_allowed_query(helper, monkeypatch, query, kept):
    base = "https://r1-ndr.ykt.cbern.com.cn/cover.jpg"
    book = _book("id", None)
    book["custom_properties"]["thumbnails"] = [base + "?" + query]
    _serve_books(monkeypatch, [book])
    helper.refresh("books")
    entry, = library.entries(helper.read_cache("books"))
    assert entry.cover == base + kept
    assert "unused" not in cache.catalog_path("books").read_text(encoding="utf-8")


@pytest.mark.parametrize("bad", [None, [], [{}], [{"id": "no_tags"}], [{"id": "../bad"}], {"items": []}])
def test_invalid_second_partition_does_not_publish_first_partition(helper, monkeypatch, bad):
    _serve_books(monkeypatch, [_book("old", None)])
    original = helper.refresh("books")
    other = f"{catalog.PUBLIC_ROOT}/other.json"
    monkeypatch.setattr(catalog, "public_json", Mock(side_effect=[
        {"hierarchies": _hierarchy(["books", "grade"])},
        {"urls": [f"{catalog.PUBLIC_ROOT}/rows.json", other]}, [_book("new", None)], bad,
    ]))
    with pytest.raises(ValueError, match="分片"):
        helper.refresh("books")
    assert helper.read_cache("books") == original


def test_manual_refresh_skips_disk_and_revalidates_each_request(helper, monkeypatch):
    responses = [
        {"hierarchies": _hierarchy(["books", "grade"])},
        {"urls": [f"{catalog.PUBLIC_ROOT}/one.json", f"{catalog.PUBLIC_ROOT}/two.json"]},
        [_book("first", None)], [_book("second", None)],
    ]

    def get(url, *, headers, allow_redirects):
        assert not allow_redirects and headers == {"Cache-Control": "no-cache"}
        body = responses.pop(0)
        return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: body)

    monkeypatch.setattr(catalog.session, "get", get)
    with monkeypatch.context() as local:
        local.setattr(catalog.ResourceHelper, "read_cache", Mock(side_effect=AssertionError()))
        tree = library.load_catalog("books", refresh=True)
    assert not responses and _ids(tree) == ["first", "second"]
    assert library.load_catalog("books") == tree == helper.read_cache("books")


def test_snapshot_uses_stamp_of_the_file_it_parsed(helper, monkeypatch):
    _serve_books(monkeypatch, [_book("first", None)])
    helper.refresh("books")
    original = helper.cache_stamp("books")
    assert helper.last_stamp == original
    validate = catalog._valid_cache

    def replace_during_validation(items, kind):
        path = cache.catalog_path(kind)
        replacement = path.with_suffix(".new")
        replacement.write_text(path.read_text(encoding="utf-8").replace("first", "second"), encoding="utf-8")
        replacement.replace(path)
        return validate(items, kind)

    with monkeypatch.context() as local:
        local.setattr(catalog, "_valid_cache", replace_during_validation)
        loaded = library.catalog_snapshot("books")
    assert _ids(loaded.tree) == ["first"] and loaded.stamp == original
    assert loaded.stamp != helper.cache_stamp("books") and _ids(helper.read_cache("books")) == ["second"]


def test_late_refresh_preserves_newer_snapshot_and_does_not_undo_clear(helper, monkeypatch):
    _serve_books(monkeypatch, [_book("old", None)])
    original = helper.refresh("books")
    _serve_books(monkeypatch, [_book("newer", None)])

    def other_refresh():
        catalog.ResourceHelper().refresh("books")
        return original

    monkeypatch.setattr(helper, "fetch_book_list", other_refresh)
    assert _ids(helper.refresh("books")) == _ids(helper.read_cache("books")) == ["newer"]
    def clear_during_refresh():
        cache.clear("catalogs")
        return original

    monkeypatch.setattr(helper, "fetch_book_list", clear_during_refresh)
    assert helper.refresh("books") == original
    assert helper.last_stamp is None and helper.read_cache("books") is None
    monkeypatch.setattr(helper, "fetch_book_list", lambda: original)
    assert helper.refresh("books") == helper.read_cache("books") == original


def _course_catalog(book="old", tag="volume", *, ambiguous=False):
    path = "stage%2F" + tag
    items = {
        key: {"id": key, "display_name": "上册", "resource_type_code": "teachingmaterials",
              "url": f"https://basic.smartedu.cn/syncClassroom?defaultTag={path}&teachingmaterialId={key}"}
        for key in ([book, "another"] if ambiguous else [book])
    }
    for name in (tag, "stage", "__internal_national_lesson"):
        items = {name: {"display_name": name, "children": items}}
    return items


def test_tag_link_honors_age_retries_missing_once_and_never_guesses(monkeypatch):
    page = "https://basic.smartedu.cn/syncClassroom?defaultTag=stage"
    fetch = Mock(return_value=_course_catalog())
    monkeypatch.setattr(catalog.ResourceHelper, "fetch_national_lesson_list", fetch)
    assert lessons.resolve_lesson_link(page + "&teachingmaterialId=direct") == ("national", "direct")
    fetch.assert_not_called()
    assert lessons.resolve_lesson_link(page + "%2Fvolume") == ("national", "old")
    assert lessons.resolve_lesson_link(page) is None
    assert lessons.resolve_lesson_link(page + "%2Fvolume") == ("national", "old")
    assert fetch.call_count == 1
    fetch.return_value = _course_catalog("new", "newtag")
    assert lessons.resolve_lesson_link(page + "%2Fnewtag") == ("national", "new")
    assert fetch.call_count == 2
    os.utime(cache.catalog_path("national"), (1_750_000_000, 1_750_000_000))
    fetch.return_value = _course_catalog("changed", "newtag")
    assert lessons.resolve_lesson_link(page + "%2Fnewtag") == ("national", "changed")
    assert fetch.call_count == 3
    fetch.return_value = _course_catalog(ambiguous=True)
    assert lessons.resolve_lesson_link(page + "%2Fvolume") is None
    assert lessons.resolve_lesson_link(page + "%2Fvolume") is None
    assert fetch.call_count == 4
    os.utime(cache.catalog_path("national"), (1_750_000_000, 1_750_000_000))
    assert lessons.resolve_lesson_link(page + "%2Fmissing") is None
    assert fetch.call_count == 5


def test_expired_tag_link_warns_when_using_old_mapping(helper, monkeypatch):
    fetch = Mock(return_value=_course_catalog())
    monkeypatch.setattr(catalog.ResourceHelper, "fetch_national_lesson_list", fetch)
    helper.refresh("national")
    os.utime(cache.catalog_path("national"), (1_750_000_000, 1_750_000_000))
    fetch.side_effect = Timeout()
    warnings = []
    url = "https://basic.smartedu.cn/syncClassroom?defaultTag=stage%2Fvolume"
    assert lessons.resolve_lesson_link(url, warnings=warnings) == ("national", "old")
    assert len(warnings) == 1 and "2025" in warnings[0] and "超时" in warnings[0]
    assert fetch.call_count == 2
    with pytest.raises(Timeout):
        lessons.resolve_lesson_link(url, refresh=True)
    assert lessons.resolve_lesson_link(url + "&teachingmaterialId=direct", refresh=True) == ("national", "direct")
    assert fetch.call_count == 3
