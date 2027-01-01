# -*- coding: utf-8 -*-
"""解析教材、课程、备课和专题详情。一次页面可返回多份独立文件。"""

import re
from threading import Event
from typing import NamedTuple
from urllib.parse import parse_qs, urlsplit

from requests import HTTPError, RequestException, Timeout

from .catalog import PUBLIC_ROOT, records, valid_id
from .formats import AUDIO_FORMATS, VIDEO_FORMATS, select_audio_playback, select_file, storage_url
from .lessons import hour_label, lesson_groups, lesson_hour_ids
from .models import BookmarkStatus, Resolution, ResourceInfo, Section, without_revision
from .network import (
    get_resource, is_public_video_url, redact_sensitive, request_headers, session, uses_platform_credentials,
)


# 保持旧版脚本通过 api 调用的文件选择接口，新代码统一由 formats 实现。
__all__ = [
    "ResourceInfo", "combine_resource_title", "explain_error", "get_edition_name", "get_relative_dir",
    "load_outline", "page_reference", "parse", "resolve_page", "select_audio_playback", "storage_url",
]


# 学段、学科、版本，与资源树的分类层级一致。
TAG_DIMENSIONS = ("zxxxd", "zxxxk", "zxxbb")


def _tags(data: dict) -> dict[str, str]:
    return {t["tag_dimension_id"]: t["tag_name"] for t in records(data.get("tag_list"))
            if t.get("tag_dimension_id") and isinstance(t.get("tag_name"), str) and t["tag_name"]}


def get_edition_name(resource_data: dict) -> str | None:
    """读取资源分类中的教材版本，例如 “人教版”“北师大版”。"""
    return _tags(resource_data).get("zxxbb")


def get_relative_dir(resource_data: dict) -> tuple[str, ...]:
    tags = _tags(resource_data)
    return tuple(tags[d] for d in TAG_DIMENSIONS if d in tags)


def combine_resource_title(root_title: str | None, resource_title: str) -> str:
    """组合专题标题与实际资源标题，并避免平台重复标题造成超长文件名。"""
    if not root_title:
        return resource_title

    # 例如 “体育与健康教师用书 基本运动技能（全一册）” 的专题父记录与内部 PDF 标题相同；
    # 先折叠连续空白和间隔号两侧的空格，避免生成 “标题 - 标题” 的超长文件名。
    def normalized(title: str) -> str:
        return re.sub(r"\s*[•·]\s*", "·", " ".join(title.split())).casefold()

    parent, child = normalized(root_title), normalized(resource_title)
    # 仅一方有修订说明时保留完整标题。不能同时去掉两边的说明，否则会合并不同版次。
    if parent == child or parent == without_revision(child):
        return resource_title
    if without_revision(parent) == child:
        return root_title
    return f"{root_title} - {resource_title}"


def _title(record: dict) -> str:
    # 同一课时的附件 global_title 往往都是课程名，title 才是 “教学设计”“学习任务单” 等用途。
    localized = record.get("global_title")
    if isinstance(localized, dict):
        localized = localized.get("zh-CN") or localized.get("en")
    for label in (record.get("title"), localized, record.get("resource_type_code_name"), record.get("id")):
        if isinstance(label, str) and label.strip():
            return label.strip()
    return "未命名资源"


def page_reference(url: str) -> tuple[str, str]:
    """接受官网详情页和公开静态视频。分类页由 lessons 模块按所选教材展开。"""
    if is_public_video_url(url):
        return "video/link", url
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or parts.hostname not in {"basic.smartedu.cn", "www.zxx.edu.cn"}:
        raise ValueError("请粘贴国家中小学智慧教育平台的资源页面链接")
    params = parse_qs(parts.query)
    path = parts.path.rstrip("/")
    if "contentId" in params:
        kind, key = params.get("contentType", ["assets_document"])[0], "contentId"
    elif path == "/syncClassroom/classActivity":
        kind, key = "national_lesson", "activityId"
    elif path == "/syncClassroom/teachingLesson":
        kind, key = "teaching_lesson", "courseId"
    elif path == "/syncClassroom/prepare/detail":
        kind, key = "prepare_sub_type", "resourceId"
    elif path == "/syncClassroom/detail":
        kind, key = params.get("resourceType", [""])[0], "resourceId"
    elif path.startswith("/qualityCourse"):
        kind, key = "quality_course", "courseId"
    else:
        raise ValueError("未识别此页面，请打开具体教材、章节或课时后复制链接")
    identifier = params.get(key, [""])[0]
    if not valid_id(identifier) or not valid_id(kind):
        raise ValueError("链接缺少有效的资源编号或资源类型")
    return kind, identifier


def _is_textbook(kind: str, page: str) -> bool:
    return kind == "assets_document" and "/tchMaterial/" in urlsplit(page).path


def _detail_url(kind: str, identifier: str, page: str) -> str:
    if _is_textbook(kind, page):
        return f"{PUBLIC_ROOT}/ndrv2/resources/tch_material/details/{identifier}.json"
    if kind == "quality_course":
        return f"{PUBLIC_ROOT}/ndrv2/resources/{identifier}.json"
    if "/syncClassroom/" in page or kind in {"national_lesson", "prepare_sub_type", "teaching_lesson"}:
        return f"{PUBLIC_ROOT}/ndrv2/{kind}/resources/details/{identifier}.json"
    # 专题课程仍在 ndrs，和教材、课时的详情接口不同。
    return f"{PUBLIC_ROOT}/ndrs/special_edu/resources/details/{identifier}.json"


def _json(url: str, *, private: bool = False, cancel: Event | None = None):
    # ebook_mapping 使用私有存储。请求头必须按当前文件地址生成，不能沿用教材的签名。
    if private:
        response = get_resource(lambda: session.get(url, headers=request_headers(url, purpose="outline")), cancel)
    else:
        response = session.get(url, headers=None)
    response.raise_for_status()
    return response.json()


def explain_error(error: Exception, *, private: bool = False) -> str:
    if isinstance(error, HTTPError) and error.response is not None:
        code = error.response.status_code
        if code == 401 and private and uses_platform_credentials(error.response.url):
            return "需要登录或更新登录信息（HTTP 401）"
        reason = {401: "无法访问此页面，请在官网确认是否可用", 403: "当前访问受限，请在官网确认可用范围",
                  404: "资源不存在或已下线", 429: "请求过于频繁，请稍后重试"}.get(code, "平台暂时无法提供资源")
        return f"{reason}（HTTP {code}）"
    if isinstance(error, Timeout):
        return "连接平台超时，请稍后重试"
    if isinstance(error, RequestException):
        return "网络请求失败，请检查网络连接"
    return redact_sensitive(str(error)) or "无法读取平台返回的数据"


def _outline_nodes(nodes: object, pages: dict[str | int, int]) -> list[dict]:
    result = []
    for node in records(nodes):
        children = _outline_nodes(node.get("child_nodes"), pages)
        node_id = node.get("id")
        page = pages.get(node_id) if isinstance(node_id, (str, int)) else None
        if page is None and not children:
            continue
        entry = {"title": node.get("title") or "章节", "page_index": page}
        if children:
            entry["children"] = children
        result.append(entry)
    return result


class Outline(NamedTuple):
    chapters: list[dict]
    note: str
    status: BookmarkStatus


def resolve_outline(mapping_url: str, cancel: Event | None = None) -> Outline:
    """按节点 ID 合并 ebook_mapping 和目录树。树不可用时仍保留页码索引。"""
    try:
        mapping = _json(mapping_url, private=True, cancel=cancel)
        if not isinstance(mapping, dict):
            raise ValueError("无法读取这一版的章节页码")
        pages: dict[str | int, int] = {}
        for record in records(mapping.get("mappings")):
            page = str(record.get("page_number", ""))
            node_id = record.get("node_id")
            if isinstance(node_id, (str, int)) and node_id and page.isdecimal() and int(page) > 0:
                pages[node_id] = int(page)
        if not pages:
            raise ValueError("平台没有给出这一版的章节页码")
    except (RequestException, ValueError, TypeError) as error:
        return Outline([], "未添加书签，" + explain_error(error, private=True), "missing")
    ebook_id = mapping.get("ebook_id")
    if valid_id(ebook_id):
        try:
            tree = _json(f"{PUBLIC_ROOT}/ndrv2/national_lesson/trees/{ebook_id}.json")
            nodes = tree.get("child_nodes") if isinstance(tree, dict) else tree
            chapters = _outline_nodes(nodes, pages)
            if chapters:
                return Outline(chapters, "", "added")
        except (RequestException, ValueError, TypeError):
            # #76 等场景下，目录暂时不可用不能连同已经解析成功的页码一起丢掉。
            pass
    fallback = [{"title": f"第 {i} 节 (P{page})", "page_index": page}
                for i, page in enumerate(sorted(pages.values()), 1)]
    return Outline(fallback, "章节标题暂不可用，已使用页码书签", "pages")


def load_outline(mapping_url: str, cancel: Event | None = None) -> tuple[list[dict], str]:
    result = resolve_outline(mapping_url, cancel)
    return result.chapters, result.note


def _attachment_id(value: object) -> str:
    # 版本号不一定符合页面 ID 的格式。缺少编号时沿用地址去重，异常类型只影响这一项。
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("附件或版本编号无效")
    return value


def _attachment_location(root: dict, item: dict, tags: dict[str, str], package: bool,
                         hour: str) -> tuple[str, tuple[str, ...]]:
    relative_dir = tuple(tags[d] for d in TAG_DIMENSIONS if d in tags)
    title = _title(item)
    if package:
        grade = tags.get("zxxnj", "") + tags.get("zxxcc", "")
        relative_dir += ((grade,) if grade else ()) + (_title(root),)
        if hour and hour not in relative_dir[-1]:
            relative_dir += (hour,)
        if title == _title(root) and tags.get("bklx"):
            title = tags["bklx"]
    elif item is not root:
        title = combine_resource_title(_title(root), title)
    return title, relative_dir


def _role(fmt: str, label: str, package: bool) -> str:
    if fmt in AUDIO_FORMATS:
        return "音频"
    if fmt in VIDEO_FORMATS:
        return "课程视频" if package else "视频"
    return "教学课件" if fmt in {"ppt", "pptx"} else label


def _attachment(root: dict, item: dict, page: str, *, quality: int, formats: frozenset[str],
                bookmarks: bool, lazy: bool, package: bool, hour: str = "") -> ResourceInfo | None:
    if item.get("status") == "OFFLINE":
        raise ValueError("已下线")
    files = list(records(item.get("ti_items")))
    if not files:
        raise ValueError("没有可用的附件")
    choice = select_file(files, quality, formats)
    if not choice:
        if formats:
            return None
        raise ValueError("暂未提供可保存的文件，请在官网查看")
    resource_id = _attachment_id(item.get("id"))
    version_id = _attachment_id(item.get("version_id"))
    item_tags = _tags(item)
    tags = {**_tags(root), **item_tags}
    year = re.fullmatch(r"(\d{4})(?:年度?)?", tags.get("bknd", "").strip())
    title, relative_dir = _attachment_location(root, item, tags, package, hour)
    role = item_tags.get("bklx") or item.get("resource_type_code_name")
    if not isinstance(role, str) or not role:
        role = "文档"
    if "/syncClassroom/prepare/detail" in page and role != "文档" and role not in title:
        # 教师端同课的教学设计、课件、任务单可能都有同一个 title。
        title = combine_resource_title(title, role)
    pdf_mapping = ""
    if bookmarks and (choice.file_format == "pdf" or choice.documents):
        pdf_mapping = next((url for f in files if f.get("ti_file_flag") == "ebook_mapping"
                            and (url := storage_url(f))), "")
    mapping_url = pdf_mapping if choice.file_format == "pdf" else ""
    chapters: list[dict] = []
    note = choice.note
    if mapping_url and not lazy:
        chapters, note = load_outline(mapping_url)
    documents = tuple(v._replace(role=_role(v.file_format, role, package),
                                 mapping_url=pdf_mapping if v.file_format == "pdf" else "")
                      for v in choice.documents)
    return ResourceInfo(
        title, choice.url, choice.file_format, chapters, tags.get("zxxbb"), relative_dir,
        resource_id=resource_id, version_id=version_id, year=int(year[1]) if year else None,
        role=_role(choice.file_format, role, package), documents=documents,
        size=choice.size, stream=choice.stream, quality=choice.quality, qualities=choice.qualities,
        page_url=page, mapping_url=mapping_url, note=note, variants=choice.variants,
    )


class _PageItem(NamedTuple):
    data: dict
    sections: tuple[Section, ...] = ()
    package: bool = False
    hour: str = ""


def _course_items(root: dict, url: str, identifier: str) -> list[_PageItem]:
    """同一 activityId 可包含多个课时。只在有明确对应关系时按 classHourId 筛选。"""
    selected = parse_qs(urlsplit(url).query).get("classHourId", [""])[0]
    groups = lesson_groups(root)
    multiple = len(groups) > 1
    if selected:
        matched = [row for row in groups if row[0] == selected]
        if matched:
            groups = matched
        elif groups[0][0] or lesson_hour_ids(root) != [selected]:
            raise ValueError("无法确认所选课时的附件，请在课程目录中重新选择")
    lesson = Section(identifier, _title(root), "lesson")
    items: list[_PageItem] = []
    for hour, label, files in groups:
        sections: tuple[Section, ...] = (lesson,)
        if multiple and hour:
            sections += (Section(hour, label or hour_label(hour), "hour"),)
        items.extend(_PageItem(item, sections, package=True, hour=label if multiple else "") for item in files)
    return items


def _page_items(root: dict, url: str, kind: str, identifier: str, *,
                audio: bool, warnings: list[str]) -> list[_PageItem]:
    """决定需要展开的附件和它们所属的目录。文件格式和版本由单条附件独立选择。"""
    if kind == "thematic_course":
        listing = _json(f"{PUBLIC_ROOT}/ndrs/special_edu/thematic_course/{identifier}/resources/list.json")
        topic = Section(identifier, _title(root), "topic")
        return [_PageItem(item, (topic,)) for item in records(listing)]
    if root.get("relations"):
        return _course_items(root, url, identifier)
    if kind == "assets_document" and audio:
        try:
            audios = list(records(_json(f"{PUBLIC_ROOT}/ndrs/resources/{identifier}/relation_audios.json")))
        except (RequestException, ValueError, RuntimeError) as error:
            # 部分教材没有配套音频，404 不影响正文。
            if not isinstance(error, HTTPError) or error.response is None or error.response.status_code != 404:
                warnings.append("配套音频未加载，" + explain_error(error))
        else:
            if audios:
                book = Section(identifier, _title(root), "book")
                # 仅 relation_audios 属于教材配套音频，课程里的听力仍归相应课时。
                album = Section("audio", "配套音频", "audio")
                return [_PageItem(root, (book,)), *(_PageItem(item, (book, album)) for item in audios)]
    return [_PageItem(root)]


def resolve_page(url: str, bookmarks: bool = False, include_audio: bool = True, *,
                 quality: int = 0, formats: frozenset[str] = frozenset(), lazy: bool = True,
                 cancel: Event | None = None) -> Resolution:
    """按页面解析并保留各附件的错误原因，预览和批量下载默认延迟请求书签。"""
    result = Resolution()
    try:
        kind, identifier = page_reference(url)
        if cancel and cancel.is_set():
            return Resolution(cancelled=True)
        if kind == "video/link":
            # 静态视频没有详情页，原样交给同一套 MP4 校验与 HLS 传输逻辑。
            if formats and "mp4" not in formats:
                return Resolution(unmatched=True, errors={url: "没有匹配所选格式的附件"})
            name, extension = url.rsplit("/", 1)[1].rsplit(".", 1)
            stream = "hls" if extension == "m3u8" else ""
            return Resolution(files=[ResourceInfo(name, url, "mp4", [], resource_id=identifier,
                                                  role="视频", stream=stream, page_url=url)])
        root = _json(_detail_url(kind, identifier, url))
        if cancel and cancel.is_set():
            return Resolution(cancelled=True)
        if not isinstance(root, dict):
            raise ValueError("无法识别资源详情")
        if root.get("status") == "OFFLINE":
            raise ValueError("资源已下线")
        items = _page_items(root, url, kind, identifier, warnings=result.warnings,
                            audio=include_audio and (not formats or bool(formats & AUDIO_FORMATS)))
        for item in items:
            if cancel and cancel.is_set():
                return Resolution(cancelled=True)
            try:
                resource = _attachment(root, item.data, url, quality=quality, formats=formats, bookmarks=bookmarks,
                                       lazy=lazy, package=item.package, hour=item.hour)
                if resource:
                    textbook = item.data is root and _is_textbook(kind, url)
                    result.files.append(resource._replace(sections=item.sections, is_textbook=textbook))
            except (ValueError, TypeError, AttributeError, KeyError) as error:
                result.warnings.append(f"{_title(item.data)}，{explain_error(error)}")
        if not result.files:
            result.unmatched = bool(formats and not result.warnings)
            result.errors[url] = "、".join(result.warnings) or ("没有匹配所选格式的附件" if formats else "该页面暂无资源")
    except (ValueError, RequestException, TypeError, AttributeError, KeyError) as error:
        result.errors[url] = explain_error(error)
    return result


def parse(url: str, bookmarks: bool, include_audio: bool = True) -> list[ResourceInfo] | None:
    """兼容按单个页面直接获取资源列表的调用。"""
    return resolve_page(url, bookmarks, include_audio, lazy=False).files or None
