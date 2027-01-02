# -*- coding: utf-8 -*-
"""课程解析。课程目录只包含可选教材，选定一册后才请求对应章节树和课时分片。"""

import re
from collections.abc import Iterator
from threading import Event
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from .catalog import (
    PUBLIC_ROOT, catalog_rows, iter_leaves, prune_empty_categories, public_json, records, valid_id,
)
from .library import find_tree_node, load_catalog


# 教师备课的独立附件和课程包子项使用同一详情入口。试卷等在线活动不属于这些附件。
_PREPARE_ATTACHMENTS = frozenset({
    "coursewares", "lesson_plandesign", "learning_task", "after_class_exercise",
    "micro_lesson_video", "classroom_record", "experiment_video", "assets",
})


def resolve_lesson_link(url: str, *, refresh: bool = False,
                        warnings: list[str] | None = None) -> tuple[str, str] | None:
    """将官网选册页转为目录类型和教材 ID。普通详情页无需联网。"""
    try:
        page = urlsplit(url)
    except ValueError:
        return None
    kinds = {"/syncClassroom": "national", "/syncClassroom/prepare": "prepare"}
    kind = kinds.get(page.path.rstrip("/"))
    if not kind or page.hostname not in ("basic.smartedu.cn", "www.zxx.edu.cn") or page.scheme not in ("https", "http"):
        return None
    query = parse_qs(page.query)
    material_id = query.get("teachingmaterialId", [""])[0]
    if valid_id(material_id):
        return kind, material_id
    tags = unquote(query.get("defaultTag", [""])[0]).strip("/").split("/")
    if not all(map(valid_id, tags)):
        return None

    path = ":".join([f"__internal_{kind}_lesson", *tags])
    # 已有分类但未选到册、或对应多册时，刷新也不能替用户选。只给缺失的具体路径补查一次。
    tree = load_catalog(kind, refresh=refresh, warnings=warnings,
                        missing=lambda items: len(tags) > 1 and find_tree_node(items, path) is None)
    node = find_tree_node(tree, path)
    if not node:
        return None
    # 兼容旧版工具在 defaultTag 尾部附加教材 ID 的链接。
    if node.get("resource_type_code") == "teachingmaterials":
        return kind, node["id"]
    matches = [
        item["id"] for item in node.get("children", {}).values()
        if item.get("resource_type_code") == "teachingmaterials"
    ]
    if len(matches) == 1:
        return kind, matches[0]
    return None # 仅选到学科或版本时不能擅自替用户选册。


def _chapters(nodes: object, index: dict) -> dict:
    branch = {}
    for node in records(nodes):
        key = node.get("id")
        title = node.get("title")
        if valid_id(key) and isinstance(title, str) and title and key not in index:
            children = {}
            index[key] = children
            branch[key] = {"id": key, "display_name": title, "children": children}
            children.update(_chapters(node.get("child_nodes"), index))
    return branch


def _chapter_ids(row: dict, index: dict) -> list[str]:
    # 一条课程可能同时挂在多个章节。路径中既有单元 ID 也有课时 ID，取最深的可用节点。
    matches = []
    paths = row.get("chapter_paths")
    if isinstance(paths, list):
        for path in paths:
            if isinstance(path, str):
                key = next((part for part in reversed(path.split("/")) if part in index), None)
                if key and key not in matches:
                    matches.append(key)
    ids = row.get("chapter_ids")
    if not matches and isinstance(ids, list):
        matches = [key for key in ids if valid_id(key) and key in index][-1:]
    return matches


def _label(row: dict) -> str:
    title = row.get("title")
    if not isinstance(title, str) or not title.strip():
        title = row["id"]
    category = row.get("resource_type_code_name")
    return f"{category} · {title}" if isinstance(category, str) and category else title


def _detail(row: dict, material: str, chapter: str, prepare: bool, hour: str = "") -> dict | None:
    key, code = row["id"], row["resource_type_code"]
    if code == "national_lesson":
        route, query = "/syncClassroom/classActivity", {"activityId": key}
    elif code == "elite_lesson":
        route, query = "/qualityCourse", {"courseId": key}
    elif code == "teaching_lesson":
        route, query = "/syncClassroom/teachingLesson", {"courseId": key}
    elif code in ("listening", "singing", "knowledge_micro_lesson_package"):
        route, query = "/syncClassroom/detail", {"resourceId": key, "resourceType": code}
    elif prepare and code in _PREPARE_ATTACHMENTS:
        route, query = "/syncClassroom/prepare/detail", {"resourceId": key}
    else:
        return None # 仅凭资源 ID 无法确认未知类型的详情入口。
    if chapter:
        query["chapterId"] = chapter
    query["teachingmaterialId"] = material
    query["fromPrepare"] = "1" if prepare else "0"
    if hour:
        query["classHourId"] = hour
    return {
        "id": key,
        "display_name": _label(row),
        "resource_type_code": code,
        "url": f"https://basic.smartedu.cn{route}?{urlencode(query)}",
    }


def _groups(record: dict) -> Iterator[dict]:
    structure = record.get("resource_structure")
    return records(structure.get("relations") if isinstance(structure, dict) else None)


def lesson_groups(record: dict) -> list[tuple[str, str, list[dict]]]:
    """按详情中明确列出的附件下标分组。无法确定归属的附件保留在末尾的无名组。"""
    relations = record.get("relations")
    if not isinstance(relations, dict):
        return [("", "", [])]
    # 下标针对平台原数组，跳过坏记录时不能让后续附件的位置前移。
    files = {
        (name, str(index)): item
        for name, items in relations.items() if isinstance(items, list)
        for index, item in enumerate(items) if isinstance(item, dict)
    }
    groups = {}
    remaining = files.copy()
    for group in _groups(record):
        hour, title = group.get("id"), group.get("title")
        refs = group.get("res_ref")
        if isinstance(refs, str):
            refs = [refs]
        if not valid_id(hour) or not isinstance(refs, list):
            continue
        for ref in refs:
            if not isinstance(ref, str):
                continue
            # 仅接受 $.relations.组名[*] 或 [0,1,2]，不解释任意路径表达式。
            match = re.fullmatch(r"\$\.relations\.([a-zA-Z0-9_-]+)\[\s*(\*|[0-9]+(?:\s*,\s*[0-9]+)*)\s*\]", ref)
            if not match:
                continue
            name, indices = match.groups()
            if indices == "*":
                keys = [key for key in files if key[0] == name]
            else:
                keys = [(name, index.strip()) for index in indices.split(",")]
            for key in keys:
                if key in files:
                    _, items = groups.setdefault(hour, (title if isinstance(title, str) else "", {}))
                    items[key] = files[key]
                    remaining.pop(key, None)
    result = [(hour, title, list(items.values())) for hour, (title, items) in groups.items()]
    if remaining or not result:
        result.append(("", "", list(remaining.values())))
    return result


def lesson_hour_ids(record: dict) -> list[str]:
    """分片通常只列出课时 ID。可据此构造选课链接，附件归属仍要查详情。"""
    ids = [group["id"] for group in _groups(record) if valid_id(group.get("id"))]
    props = record.get("custom_properties")
    ext = props.get("ext_properties") if isinstance(props, dict) else None
    lessons = ext.get("lesson_list") if isinstance(ext, dict) else None
    if isinstance(lessons, list):
        listed = [token.partition(".")[0] for token in lessons if isinstance(token, str)]
        listed = [hour for hour in listed if valid_id(hour)]
        # 分片中的课时编号可能无序，也可能从第四课时开始。仅排序，不补号。
        if not ids and all(re.fullmatch(r"lesson_[0-9]+", hour) for hour in listed):
            listed.sort(key=lambda hour: int(hour.removeprefix("lesson_")))
        ids.extend(listed)
    return list(dict.fromkeys(ids))


def _hour_id(row: dict) -> str:
    ids = lesson_hour_ids(row)
    return ids[0] if len(ids) == 1 else ""


def hour_label(hour: str) -> str:
    match = re.fullmatch(r"lesson_([1-9]|10)", hour)
    if not match:
        return hour
    number = "一二三四五六七八九十"[int(match[1]) - 1]
    return f"第{number}课时"


def _usable(row: dict) -> bool:
    return (
        valid_id(row.get("id")) and valid_id(row.get("resource_type_code"))
        and row.get("status", "ONLINE") == "ONLINE"
    )


def _lesson(row: dict, material: str, chapter: str, prepare: bool) -> dict | None:
    children = {}
    if prepare and row.get("relations"):
        # 教师页可直接选附件。没有明确分配的多课时附件只携带 resourceId。
        groups = lesson_groups(row)
        single = _hour_id(row) if not groups[0][0] else ""
        for hour, label, files in groups:
            attachments = {}
            for sub in files:
                if _usable(sub) and (item := _detail(sub, material, chapter, prepare, hour or single)):
                    attachments[sub["id"]] = item
            if hour and len(groups) > 1 and attachments:
                # 显式课时参与选册、关键词筛选和预览。未指定课时的资料仍属于课程本身。
                children[hour] = {"id": hour, "display_name": label or hour_label(hour),
                                  "section_kind": "hour", "children": attachments}
            else:
                children.update(attachments)
    elif not prepare and row["resource_type_code"] == "national_lesson":
        hours = lesson_hour_ids(row)
        if len(hours) > 1:
            labels = {
                group["id"]: group["title"] for group in _groups(row)
                if valid_id(group.get("id")) and isinstance(group.get("title"), str)
            }
            for hour in hours:
                item = _detail(row, material, chapter, prepare, hour)
                if item is None:
                    continue
                item["display_name"] = labels.get(hour) or hour_label(hour)
                item["class_hour_id"] = hour
                children[hour] = item
    if children:
        return {"id": row["id"], "display_name": _label(row), "children": children}
    return _detail(row, material, chapter, prepare)


def fetch_lesson_tree(kind: str, teachingmaterial_id: str, cancel: Event | None = None, *,
                      revalidate: bool = False) -> dict:
    """按官网顺序返回有可访问资源的章节，保留章节、课程包与子资源各自的 ID。"""
    if kind not in ("national", "prepare") or not valid_id(teachingmaterial_id):
        raise ValueError("请选择有效的课程类型和教材")
    prepare = kind == "prepare"
    version = "ndrs" if prepare else "ndrv2"
    course = f"{kind}_lesson"
    nodes = public_json(f"{PUBLIC_ROOT}/{version}/{course}/trees/{teachingmaterial_id}.json", revalidate=revalidate)
    if isinstance(nodes, dict):
        nodes = nodes.get("child_nodes")
    if not isinstance(nodes, list):
        raise ValueError("无法读取课程章节")
    index: dict[str, dict] = {}
    tree = _chapters(nodes, index)
    other = {}
    manifest = f"{PUBLIC_ROOT}/ndrs/{course}/teachingmaterials/{teachingmaterial_id}/resources/parts.json"
    for row in catalog_rows(manifest, cancel, revalidate=revalidate):
        if cancel and cancel.is_set():
            return {}
        if not _usable(row):
            continue
        for chapter in _chapter_ids(row, index) or [""]:
            if item := _lesson(row, teachingmaterial_id, chapter, prepare):
                index.get(chapter, other)[row["id"]] = item

    # 部分独立课件没有章节路径，单独展示，不能任意归到第一章。
    if other:
        tree["__other"] = {"display_name": "其他资源", "children": other}
    return prune_empty_categories(tree)


def lesson_urls(tree: dict) -> list[str]:
    """按章节顺序收集整册或所选子树，跨章节挂载的同一资源只解析一次。"""
    urls = {}
    for leaf in iter_leaves(tree):
        if leaf.get("url"):
            key = (leaf.get("id") or leaf["url"], leaf.get("class_hour_id"))
            urls.setdefault(key, leaf["url"])
    return list(urls.values())
