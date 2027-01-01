# -*- coding: utf-8 -*-
"""从一个附件的多份源文件、预览与播放地址中选择实际下载文件。"""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from .models import DocumentVariant, VideoVariant, choose_variant


# 官网用 source 判断音频，播放时依次找 href、href-clip。
# 例如听力课件的源文件可能是 WAV，含逗号的源路径也可能返回 400，优先取播放器的 MP3。
AUDIO_FORMATS = frozenset({"mp3", "wav", "wma", "ogg", "aac", "flac", "m4a"})
DOCUMENT_FORMATS = frozenset({"pdf", "ppt", "pptx", "doc", "docx", "xls", "xlsx", "epub"})
VIDEO_FORMATS = frozenset({"mp4", "mov", "m4v", "webm", "mkv", "avi", "flv", "wmv"})
FILE_GROUPS = {
    "video": VIDEO_FORMATS, "audio": AUDIO_FORMATS, "document": DOCUMENT_FORMATS,
    "slides": frozenset({"ppt", "pptx"}), "word": frozenset({"doc", "docx"}),
}


def storage_url(item: dict) -> str | None:
    """平台的 cs_path 需要展开。信息科技配套 PPTX 等原件只给出 ti_storages。"""
    for raw in (item.get("ti_storage"), *(item.get("ti_storages") or [])):
        if not isinstance(raw, str) or not raw.strip():
            continue
        url = raw.strip().replace("cs_path:${ref-path}", "https://r1-ndr-private.ykt.cbern.com.cn", 1)
        parts = urlsplit(url)
        if parts.scheme in ("https", "http") and parts.hostname and parts.username is None:
            return url
    return None


def _format(item: dict) -> str:
    return str(item.get("ti_format") or "").lower().lstrip(".")


def _audio(items: list[dict], formats: frozenset[str] = frozenset()) -> dict | None:
    # 明确选 WAV 时，不能先选中同一附件的 MP3 播放版再将其丢弃。
    allowed = AUDIO_FORMATS & formats if formats else AUDIO_FORMATS
    for flag in ("href", "href-clip", "source"):
        for item in items:
            if item.get("ti_file_flag") == flag and _format(item) in allowed and storage_url(item):
                return item
    return None


def select_audio_playback(ti_items: list[dict]) -> tuple[str, str] | None:
    item = _audio(ti_items)
    if item is not None and (url := storage_url(item)):
        return url, _format(item)
    return None


def _number(value: object) -> int:
    if not isinstance(value, (int, float, str)):
        return 0
    try:
        return max(0, int(value))
    except (ValueError, OverflowError):
        return 0


def _requirements(item: dict) -> dict:
    props = item.get("custom_properties") or {}
    return {
        str(v.get("name")).casefold(): v.get("value") for v in props.get("requirements") or [] if isinstance(v, dict)
    }


def _height(item: dict) -> int:
    height = _number(_requirements(item).get("height"))
    if height:
        return height
    match = re.search(r"(\d{3,4})p", str(item.get("ti_file_flag")))
    return int(match[1]) if match else 0


@dataclass(frozen=True)
class FileChoice:
    url: str
    file_format: str
    size: int
    stream: str = ""
    quality: int = 0
    qualities: tuple[int, ...] = ()
    note: str = ""
    variants: tuple[VideoVariant, ...] = ()
    documents: tuple[DocumentVariant, ...] = ()


def _documents(available: list[dict], source: list[dict]) -> tuple[DocumentVariant, ...]:
    originals = [item for item in source if _format(item) in DOCUMENT_FORMATS]
    # #82 的教案、任务单、练习没有源文件标志，必须接受明确标为 pdf 的转换版。
    previews = [
        item for item in available if item.get("ti_file_flag") in DOCUMENT_FORMATS and _format(item) in DOCUMENT_FORMATS
    ]
    versions: dict[str, DocumentVariant] = {}
    for item in originals + previews:
        fmt = _format(item)
        if fmt in versions or not (url := storage_url(item)):
            continue
        note = ""
        if fmt == "pdf" and item not in originals:
            note = "PDF 预览版" if originals or any(_format(x) == "superboard" for x in available) else "PDF 转换版"
        versions[fmt] = DocumentVariant(url, fmt, _number(item.get("ti_size")), note)
    return tuple(versions.values())


def select_file(items: list[dict], quality: int = 0, formats: frozenset[str] = frozenset()) -> FileChoice | None:
    """默认只选一个最佳文件。原始课件优先，明确仅选 PDF 时可选其转换版。"""
    available = [item for item in items if isinstance(item, dict) and storage_url(item)]
    source = [item for item in available if item.get("ti_is_source_file") or item.get("ti_file_flag") == "source"]
    documents = _documents(available, source)
    for version in documents:
        if not formats or version.file_format in formats:
            return FileChoice(version.url, version.file_format, version.size, note=version.note,
                              documents=documents if len(documents) > 1 else ())

    audio = _audio(available, formats)
    if audio and (url := storage_url(audio)):
        return FileChoice(url, _format(audio), _number(audio.get("ti_size")))
    return _video(available, source, formats, quality)


def _video(available: list[dict], source: list[dict], formats: frozenset[str], quality: int) -> FileChoice | None:
    # 同一条视频常有 href、href-m3u8 和多个高度。平台对播放清单的描述
    # 不代表所有文件的实际可用状态，优先独立原件，由传输层核对实际响应。
    direct = [i for i in available if _format(i) in VIDEO_FORMATS and (not formats or _format(i) in formats)]
    playlists = [i for i in available if _format(i) == "m3u8"] if not formats or "mp4" in formats else []
    videos = direct + playlists
    if not videos:
        return None
    by_height = {}
    # 相同分辨率可能列出多个同义播放地址。只保留一个，独立源文件优先。
    for item in sorted(videos, key=lambda i: (i in direct, _height(i), i in source), reverse=True):
        height = _height(item)
        if height in by_height or not (url := storage_url(item)):
            continue
        stream = _format(item) == "m3u8"
        size = _requirements(item).get("total_size") if stream else item.get("ti_size")
        by_height[height] = VideoVariant(url, "mp4" if stream else _format(item), _number(size),
                                         "hls" if stream else "", height)
    variants = tuple(by_height.values())
    heights = tuple(sorted((h for h in by_height if h), reverse=True))
    return FileChoice(*choose_variant(variants, quality), heights, variants=variants)
