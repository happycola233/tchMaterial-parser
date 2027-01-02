# -*- coding: utf-8 -*-
"""解析器。选册页、课时页和手工粘贴的详情链接共用同一条解析路径。"""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Event
from urllib.parse import parse_qs, urlsplit

from . import api
from .catalog import compile_query, filter_resource_items
from .formats import AUDIO_FORMATS, DOCUMENT_FORMATS, FILE_GROUPS, VIDEO_FORMATS
from .lessons import fetch_lesson_tree, resolve_lesson_link
from .library import Entry, entries
from .models import FileOrigin, Resolution, ResourceInfo, Section


@dataclass(frozen=True)
class Options:
    bookmarks: bool = True
    include_audio: bool = True
    formats: frozenset[str] = frozenset()
    quality: int = 0
    chapter: str = ""


def file_search_texts(file: ResourceInfo) -> Iterator[str]:
    """按来源分别匹配，不能把两个章节的名称拼成一次命中。"""
    common = (file.title, file.role, str(file.year or ""))
    for origin in file.origins:
        yield " ".join((*common, *(s.title for s in origin.sections)))


def file_matcher(query: str) -> Callable[[ResourceInfo], bool]:
    """课时或专题可含几十个附件，预览和 CLI 按同一规则从中选出所需文件。"""
    matches = compile_query(query)

    def match(file: ResourceInfo) -> bool:
        return any(matches(text) for text in file_search_texts(file))

    return match


def parse_formats(value: str) -> frozenset[str]:
    selected: set[str] = set()
    for token in value.lower().split(","):
        name = token.strip().lstrip(".")
        if name in FILE_GROUPS:
            selected.update(FILE_GROUPS[name])
        elif name in AUDIO_FORMATS | VIDEO_FORMATS | DOCUMENT_FORMATS:
            selected.add(name)
        elif name:
            raise ValueError(f"暂不支持该文件类型 {name}")
    return frozenset(selected)


@dataclass(frozen=True)
class _Source:
    url: str
    entry: Entry | None


def _expand(urls: list[str], origins: dict[str, Entry], options: Options,
            result: Resolution, cancel: Event) -> dict[str, list[_Source]]:
    pages: dict[tuple[str, ...], list[_Source]] = {}

    def add(page: str, entry: Entry | None) -> None:
        key: tuple[str, ...]
        try:
            kind, identifier = api.page_reference(page)
            hour = parse_qs(urlsplit(page).query).get("classHourId", [""])[0] if kind == "national_lesson" else ""
            # 同一课时会挂在好几个章节。章节参数不同不重复取详情，不同课时则必须分别保留。
            key = (kind, identifier, hour)
        except ValueError:
            key = (page,)  # 错误由统一的页面解析函数报告。
        pages.setdefault(key, []).append(_Source(page, entry))

    for index, url in enumerate(dict.fromkeys(line.strip() for line in urls if line.strip()), 1):
        if cancel.is_set():
            break
        try:
            lesson = resolve_lesson_link(url, warnings=result.warnings)
            if not lesson:
                add(url, origins.get(url))
                continue
            if cancel.is_set():
                break
            tree = fetch_lesson_tree(*lesson, cancel)
            if cancel.is_set():
                break
            # 手动粘贴整册链接时可能没有册名，按链接顺序区分来源，不猜教材名称。
            source = "自主学习" if lesson[0] == "national" else "教师备课"
            section = Section(url, f"{source} · 链接 {index}", "course")
            chosen = list(entries(filter_resource_items(tree, options.chapter), sections=(section,)))
            if not chosen:
                result.errors[url] = "该册没有匹配的章节或课时"
            for entry in chosen:
                add(entry.url, entry)
        except (OSError, ValueError, KeyError) as error:
            result.errors[url] = api.explain_error(error)
    return {sources[0].url: sources for sources in pages.values()}


def _with_origin(resource: ResourceInfo, entry: Entry | None) -> ResourceInfo:
    if not entry:
        return resource
    # 课时包的详情已给出学段、年级、课时等层级，直接链接和选册下载应落到同一位置。
    # 教师备课的独立附件没有上级分类时，沿用选册时的目录。
    sections = entry.sections
    # 教师附件的课时分组只用于显示和筛选，原来保存到课程目录的文件仍留在原处。
    folder = resource.relative_dir or (entry.path[:-1] if sections and sections[-1].kind == "hour" else entry.path)
    details = resource.sections
    # 多课时课程的活动节点可同时出现在章节树和页面详情中。
    if sections and details and sections[-1].key == details[0].key:
        details = details[1:]
    return resource._replace(relative_dir=folder, sections=sections + details)


def _merge_file(files: dict[tuple, ResourceInfo], resource: ResourceInfo, sources: list[_Source]) -> None:
    # 先按页面合并请求，再按实际文件合并结果。显示、保存仍使用第一次选中的路径。
    key = resource.identity
    for source in sources:
        item = _with_origin(resource, source.entry)
        if key not in files:
            files[key] = item
            continue
        first = files[key]
        origin = FileOrigin(source.url, item.sections)
        if origin not in first.origins:
            files[key] = first._replace(other_origins=(*first.other_origins, origin))


def resolve_many(urls: list[str], options: Options = Options(), *,
                 origins: dict[str, Entry] | None = None, cancel: Event | None = None,
                 progress: Callable[[int, int], None] | None = None) -> Resolution:
    """每轮限制在三个请求，结果按用户的选择顺序排列。停止时不再创建下一轮请求。"""
    result = Resolution()
    stop = cancel or Event()
    sources = _expand(urls, origins or {}, options, result, stop)
    pages = list(sources)
    files: dict[tuple, ResourceInfo] = {}
    unmatched: dict[str, str] = {}

    def resolve(url: str) -> Resolution:
        try:
            return api.resolve_page(url, options.bookmarks, options.include_audio,
                                    formats=options.formats, quality=options.quality, cancel=stop)
        except Exception as error:
            # 异常数据不能影响同批其他页面，记录原链接供重试。
            return Resolution(errors={url: api.explain_error(error)})

    workers = 3
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="resolve") as pool:
        for offset in range(0, len(pages), workers):
            if stop.is_set():
                break
            group = pages[offset:offset + workers]
            for index, resolved in enumerate(pool.map(resolve, group), offset):
                if stop.is_set():
                    break
                url = pages[index]
                result.attempted.append(url)
                if progress:
                    progress(index + 1, len(pages))
                if resolved.unmatched:
                    # 整册只取课件时，跳过只有练习或视频的页面属于正常筛选。
                    unmatched.update(resolved.errors)
                    continue
                result.errors.update(resolved.errors)
                result.warnings.extend(resolved.warnings)
                for resource in resolved.files:
                    _merge_file(files, resource, sources[url])
    result.files = list(files.values())
    result.cancelled = stop.is_set()
    if not result.files and not result.errors and unmatched and not result.cancelled:
        page = next(iter(unmatched))
        result.errors[page] = unmatched[page]
    return result
