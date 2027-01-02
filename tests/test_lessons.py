from types import SimpleNamespace

import pytest

from src.tchmaterial_parser import catalog, lessons
from src.tchmaterial_parser.api import page_reference
from src.tchmaterial_parser.library import entries, search
from src.tchmaterial_parser.models import Section


NATIONAL = "fdb47d45-0d99-c44e-efdc-2fd55fb71e5e"
ACTIVITY = "c7dd77bc-ea3f-1d69-7b26-a63e5432c4ab"
PREPARE = "64d17a31-923e-400c-8207-53bc0346e6f0"
CHAPTER = "3532c937-9371-4602-bddf-9421adf1cf31"
COURSEWARE = "427b8b08-2216-42e7-e05f-0f034db496c8"


def _serve(monkeypatch, kind, rows, *, revalidate=False):
    material = NATIONAL if kind == "national" else PREPARE
    version = "ndrv2" if kind == "national" else "ndrs"
    prefix = f"{catalog.PUBLIC_ROOT}/ndrs/{kind}_lesson/teachingmaterials/{material}/resources"
    nodes = [
        {"id": "empty", "title": "空分类"},
        {"id": "unit", "title": "单元", "child_nodes": [
            {"id": CHAPTER, "title": "第一节"}, {"id": "second", "title": "第二节"}, None,
        ]},
    ]
    replies = {
        f"{catalog.PUBLIC_ROOT}/{version}/{kind}_lesson/trees/{material}.json":
            nodes if kind == "national" else {"child_nodes": nodes},
        f"{prefix}/parts.json": [f"{prefix}/part_100.json", f"{prefix}/part_101.json"],
        f"{prefix}/part_100.json": rows[:1],
        f"{prefix}/part_101.json": rows[1:],
    }

    def get(url, *, allow_redirects, headers):
        assert not allow_redirects
        assert headers == ({"Cache-Control": "no-cache"} if revalidate else {})
        payload = replies.pop(url)
        return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: payload)

    monkeypatch.setattr(catalog.session, "get", get)
    tree = lessons.fetch_lesson_tree(kind, material, revalidate=revalidate)
    assert not replies
    return tree


@pytest.mark.parametrize("kind", ["national", "prepare"])
def test_manual_chapter_refresh_revalidates_tree_manifest_and_even_empty_parts(monkeypatch, kind):
    assert _serve(monkeypatch, kind, [], revalidate=True) == {}


def _course(**updates):
    return {
        "id": ACTIVITY, "title": "Unit 1 Period 1", "resource_type_code": "national_lesson",
        "chapter_paths": [f"unit/{CHAPTER}"], **updates,
    }


def test_student_course_keeps_whole_lesson_and_deduplicates_by_id(monkeypatch):
    tree = _serve(monkeypatch, "national", [
        _course(relations={"national_course_resource": [{"id": "sub", "resource_type_code": "coursewares"}]},
                chapter_paths=[f"unit/{CHAPTER}", "unit/second"]),
        _course(id="listening", resource_type_code="listening", chapter_paths=[], chapter_ids=["unit", "second"]),
        None, {}, _course(id="../bad"), _course(id="old", status="OFFLINE"),
    ])
    assert list(tree) == ["unit"]
    sections = tree["unit"]["children"]
    assert list(sections) == [CHAPTER, "second"]
    urls = lessons.lesson_urls(tree)
    assert [page_reference(url) for url in urls] == [("national_lesson", ACTIVITY), ("listening", "listening")]
    assert lessons.lesson_urls(sections[CHAPTER]["children"]) == urls[:1]
    assert "fromPrepare=0" in urls[0]


@pytest.mark.parametrize("kind", ["national", "prepare"])
def test_online_exams_and_unknown_resources_do_not_become_teacher_downloads(monkeypatch, kind):
    tree = _serve(monkeypatch, kind, [
        _course(id="exam", resource_type_code="examinationpapers", status="ONLINE", ti_items=[]),
        _course(id="activity", resource_type_code="unknown_activity", chapter_paths=[]),
        _course(id="empty-package", resource_type_code="prepare_lesson"),
    ])
    assert tree == {}
    assert lessons.lesson_urls(tree) == []


def test_student_courses_keep_distinct_routes_without_teacher_fallback(monkeypatch):
    types = {
        "national_lesson": "national_lesson", "elite_lesson": "quality_course",
        "teaching_lesson": "teaching_lesson", "listening": "listening", "singing": "singing",
        "knowledge_micro_lesson_package": "knowledge_micro_lesson_package",
    }
    tree = _serve(monkeypatch, "national", [
        *(_course(id=code, resource_type_code=code) for code in types),
        _course(id="exam", resource_type_code="examinationpapers", chapter_paths=["unit/second"]),
        _course(id="teacher-only", resource_type_code="coursewares"),
    ])
    assert list(tree["unit"]["children"]) == [CHAPTER]
    urls = lessons.lesson_urls(tree)
    assert [page_reference(url) for url in urls] == [(kind, code) for code, kind in types.items()]
    assert all("fromPrepare=0" in url for url in urls)


def test_student_multi_hour_links_keep_activity_id_and_wait_for_details(monkeypatch):
    row = _course(
        title="电化学专题", chapter_paths=[f"unit/{CHAPTER}", "unit/second"],
        custom_properties={"ext_properties": {"lesson_list": [
            "lesson_1.national_course_resource", "lesson_1.other", "lesson_2.national_course_resource",
        ]}},
        relations={"national_course_resource": [{"id": "a"}, {"id": "b"}]},
    )
    assert lessons.lesson_groups(row) == [("", "", [{"id": "a"}, {"id": "b"}])]
    tree = _serve(monkeypatch, "national", [row])
    urls = lessons.lesson_urls(tree)
    assert urls == [
        f"https://basic.smartedu.cn/syncClassroom/classActivity?activityId={ACTIVITY}"
        f"&chapterId={CHAPTER}&teachingmaterialId={NATIONAL}&fromPrepare=0&classHourId={hour}"
        for hour in ("lesson_1", "lesson_2")
    ]
    section = tree["unit"]["children"][CHAPTER]["children"]
    match, = search(section, "电化学专题 第一课时")
    assert (match.key, match.url) == (ACTIVITY, urls[0])


def test_student_orders_explicit_hour_numbers_without_filling_gaps(monkeypatch):
    row = _course(custom_properties={"ext_properties": {"lesson_list": [
        "lesson_5.course", "lesson_4.course", "lesson_4.extra", None, "../bad",
    ]}})
    tree = _serve(monkeypatch, "national", [row])
    assert [(entry.title, entry.url.split("classHourId=")[-1]) for entry in search(tree)] == [
        ("第四课时", "lesson_4"), ("第五课时", "lesson_5"),
    ]


def test_student_uses_structured_hour_titles_and_order_when_present(monkeypatch):
    row = _course(resource_structure={"relations": [
        {"id": "lesson_2", "title": "实验演示"}, {"id": "lesson_1", "title": "实验讲解"},
    ]})
    tree = _serve(monkeypatch, "national", [row])
    assert [entry.title for entry in search(tree)] == ["实验演示", "实验讲解"]


def test_lesson_groups_use_explicit_indices_for_each_hour():
    files = [{"id": str(i)} for i in range(8)]
    row = _course(relations={"national_course_resource": files}, resource_structure={"relations": [
        {"id": "lesson_1", "title": "第一课时", "res_ref": ["$.relations.national_course_resource[0,1,2,3]"]},
        {"id": "lesson_2", "title": "第二课时", "res_ref": ["$.relations.national_course_resource[4,5,6,7]"]},
    ]})
    assert lessons.lesson_hour_ids(row) == ["lesson_1", "lesson_2"]
    assert lessons.lesson_groups(row) == [
        ("lesson_1", "第一课时", files[:4]), ("lesson_2", "第二课时", files[4:]),
    ]


def test_lesson_groups_keep_original_indices_and_unassigned_files():
    first, second, other, shared = ({"id": key} for key in "abcd")
    row = _course(
        relations={"course": [first, None, second, other], "extra": [shared], "bad": 1},
        resource_structure={"relations": [
            {"id": "lesson_2", "res_ref": ["$.relations.course[2, 1, 2]", "$.relations.extra[*]"]},
            {"id": "lesson_1", "res_ref": [
                None, "$.relations.course[0]", "$.relations.course[-1]", "$.relations.course[2+1]",
                "$.relations.course[999]", "$.relations.missing[*]", "$.relations.extra[*]",
            ]},
            {"id": "../bad", "res_ref": ["$.relations.course[*]"]}, None,
        ]},
    )
    assert lessons.lesson_groups(row) == [
        ("lesson_2", "", [second, shared]), ("lesson_1", "", [first, shared]), ("", "", [other]),
    ]
    assert lessons.lesson_groups({}) == [("", "", [])]


def test_prepare_expands_per_file_and_preserves_exact_chapter_link(monkeypatch):
    tree = _serve(monkeypatch, "prepare", [
        _course(
            custom_properties={"ext_properties": {"lesson_list": ["lesson_1.national_course_resource"]}},
            relations={"national_course_resource": [
                {"id": COURSEWARE, "resource_type_code": "coursewares", "resource_type_code_name": "课件"},
                {"id": "guide", "resource_type_code": "lesson_plandesign", "title": "教学设计"},
                {}, None,
            ]},
        ),
        _course(id="other", resource_type_code="coursewares", chapter_paths=[]),
    ])
    urls = lessons.lesson_urls(tree)
    assert urls[0] == (
        f"https://basic.smartedu.cn/syncClassroom/prepare/detail?resourceId={COURSEWARE}"
        f"&chapterId={CHAPTER}&teachingmaterialId={PREPARE}&fromPrepare=1&classHourId=lesson_1"
    )
    assert [page_reference(url) for url in urls] == [
        ("prepare_sub_type", COURSEWARE), ("prepare_sub_type", "guide"), ("prepare_sub_type", "other"),
    ]
    assert "chapterId=" not in urls[-1]
    assert list(tree) == ["unit", "__other"]


def test_teacher_preserves_known_files_and_omits_unsupported_children(monkeypatch):
    types = [
        "micro_lesson_video", "coursewares", "learning_task", "after_class_exercise",
        "lesson_plandesign", "experiment_video", "classroom_record", "assets",
    ]
    tree = _serve(monkeypatch, "prepare", [
        _course(id="course", resource_type_code="elite_lesson", relations={"files": [
            *({"id": code, "resource_type_code": code} for code in types),
            {"id": "exam", "resource_type_code": "examinationpapers"},
            {"id": "unknown", "resource_type_code": "unknown_activity"},
        ]}),
        _course(id="exam-package", resource_type_code="examinationpapers", relations={"files": [
            {"id": "exercise", "resource_type_code": "after_class_exercise"},
        ]}),
        _course(id="empty-package", resource_type_code="prepare_lesson", relations={"files": [
            {"id": "no-link", "resource_type_code": "unknown_activity"},
        ]}),
    ])
    urls = lessons.lesson_urls(tree)
    assert [page_reference(url) for url in urls] == [("prepare_sub_type", code) for code in [*types, "exercise"]]
    assert all("fromPrepare=1" in url for url in urls)


def test_multi_hour_course_uses_individual_ids_without_guessing_hour(monkeypatch):
    tree = _serve(monkeypatch, "prepare", [_course(
        custom_properties={"ext_properties": {"lesson_list": ["lesson_1.course", "lesson_2.course"]}},
        relations={"course": [{"id": "first", "resource_type_code": "coursewares"},
                              {"id": "second", "resource_type_code": "coursewares"}]},
    )])
    urls = lessons.lesson_urls(tree)
    assert [page_reference(url)[1] for url in urls] == ["first", "second"]
    assert all("classHourId=" not in url for url in urls)


def test_teacher_adds_only_explicit_hour_to_mapped_files(monkeypatch):
    tree = _serve(monkeypatch, "prepare", [_course(
        relations={"course": [
            {"id": key, "resource_type_code": "coursewares"} for key in ("first", "second", "other")
        ]},
        resource_structure={"relations": [
            {"id": "lesson_2", "res_ref": ["$.relations.course[1]"]},
            {"id": "lesson_1", "res_ref": ["$.relations.course[0]"]},
        ]},
    )])
    urls = {page_reference(url)[1]: url for url in lessons.lesson_urls(tree)}
    assert urls["first"].endswith("&classHourId=lesson_1")
    assert urls["second"].endswith("&classHourId=lesson_2")
    assert "classHourId=" not in urls["other"]
    files = {item.key: item for item in entries(tree, sections=(Section("book", "教材", "course"),))}
    assert files["first"].sections[-1] == Section("lesson_1", "第一课时", "hour")
    assert files["second"].sections[-1] == Section("lesson_2", "第二课时", "hour")
    assert all(section.kind != "hour" for section in files["other"].sections)
    assert [row.key for row in search(tree, "第二课时")] == ["second"]
    assert "第一课时" in files["first"].label


@pytest.mark.parametrize("kind, material", [("books", "book"), ("prepare", "../folder"), ("national", "a?b")])
def test_rejects_invalid_material_before_network(monkeypatch, kind, material):
    monkeypatch.setattr(catalog.session, "get", lambda *a, **kw: pytest.fail("不应发出网络请求"))
    with pytest.raises(ValueError):
        lessons.fetch_lesson_tree(kind, material)


def test_resolve_only_recognizes_official_selection_pages(monkeypatch):
    monkeypatch.setattr(catalog.session, "get", lambda *a, **kw: pytest.fail("不应发出网络请求"))
    assert lessons.resolve_lesson_link(f"https://basic.smartedu.cn/syncClassroom?teachingmaterialId={NATIONAL}") == (
        "national", NATIONAL,
    )
    for page in (
        "https://basic.smartedu.cn/syncClassroom/classActivity?activityId=abc",
        "https://basic.smartedu.cn/syncClassroom/prepare/detail?teachingmaterialId=a&resourceId=b",
        "https://example.org/syncClassroom?defaultTag=bad",
        "https://basic.smartedu.cn/syncClassroom?defaultTag=../",
        "https://basic.smartedu.cn/tchMaterial/detail?contentId=abc",
    ):
        assert lessons.resolve_lesson_link(page) is None
