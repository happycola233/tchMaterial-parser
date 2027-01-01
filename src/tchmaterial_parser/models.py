# -*- coding: utf-8 -*-
"""界面与命令行共用的资源描述。目录项、页面和实际文件是不同层级。"""

import re
from dataclasses import dataclass, field
from typing import Literal, NamedTuple


BookmarkStatus = Literal["none", "added", "pages", "missing"]


def without_revision(title: str) -> str:
    """去掉教材开头的课标修订说明，供书名比对和界面缩写使用。"""
    return re.sub(r"^（根据\d{4}年版(?:课程标准|课标)修订）\s*", "", title)


def format_bytes(size: float) -> str:
    for unit in ("字节", "KB", "MB", "GB", "TB"):
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} PB"


class DocumentVariant(NamedTuple):
    url: str
    file_format: str
    size: int
    note: str
    role: str = ""
    mapping_url: str = ""


class VideoVariant(NamedTuple):
    url: str
    file_format: str
    size: int
    stream: str
    quality: int


class Section(NamedTuple):
    """目录中的一层。键只需在同一父层内唯一，标题可重名。"""
    key: str
    title: str
    kind: str = "chapter"


class FileOrigin(NamedTuple):
    page_url: str
    sections: tuple[Section, ...]


def choose_variant(variants: tuple[VideoVariant, ...], quality: int) -> VideoVariant:
    """首项是默认原件。另选清晰度时取不超过目标的最高档，必要时退到最低档。"""
    heights = [v.quality for v in variants if v.quality]
    if not quality or not heights:
        return variants[0]
    selected = max((h for h in heights if h <= quality), default=min(heights))
    return next(v for v in variants if v.quality == selected)


class ResourceInfo(NamedTuple):
    # 前六项保持原解析结果的字段顺序，供已有脚本按下标读取。
    title: str
    url: str
    file_format: str
    chapters: list[dict]
    edition: str | None = None
    relative_dir: tuple[str, ...] = ()  # 学段、学科、版本及课程层级
    resource_id: str = ""
    version_id: str = ""
    year: int | None = None
    role: str = ""
    size: int = 0  # 清单本身的字节数不能用来估计视频大小
    stream: str = ""
    quality: int = 0
    qualities: tuple[int, ...] = ()
    page_url: str = ""
    mapping_url: str = ""
    note: str = ""
    variants: tuple[VideoVariant, ...] = ()
    sections: tuple[Section, ...] = ()  # 选册、章节或配套资源的归属，独立于保存目录和去重规则。
    is_textbook: bool = False
    other_origins: tuple[FileOrigin, ...] = ()
    documents: tuple[DocumentVariant, ...] = ()

    @property
    def origins(self) -> tuple[FileOrigin, ...]:
        return (FileOrigin(self.page_url, self.sections), *self.other_origins)

    @property
    def section_paths(self) -> tuple[str, ...]:
        paths = (" / ".join(s.title for s in origin.sections) for origin in self.origins if origin.sections)
        return tuple(dict.fromkeys(paths))

    @property
    def source_urls(self) -> set[str]:
        """手工粘贴的选册链接和直接勾选的课时都可能是提交入口。"""
        urls = {origin.page_url for origin in self.origins}
        urls.update(o.sections[0].key for o in self.origins if o.sections and o.sections[0].kind == "course")
        return urls

    @property
    def has_outline(self) -> bool:
        return bool(self.mapping_url or self.chapters)

    def with_quality(self, value: int) -> "ResourceInfo":
        """同一份详情已列出各档，切换时无需重发整册网络请求。"""
        if not self.variants:
            return self
        return self._replace(**choose_variant(self.variants, value)._asdict())

    def with_document(self, version: DocumentVariant) -> "ResourceInfo":
        """复用同一附件的标题、来源等，只切换文件及对应版本的页码信息。"""
        return self._replace(chapters=[], **version._asdict())

    @property
    def identity(self) -> tuple:
        """换镜像或链接过期不应产生新任务，不同年度、版本和清晰度必须区分。"""
        file_id = self.resource_id or self.url
        return file_id, self.version_id, self.year, self.file_format, self.quality

    @property
    def description(self) -> str:
        label = self.file_format.upper()
        if self.quality:
            label += f" · {self.quality}p"
        if self.stream:
            label += f" · {self.stream.upper()}"
        return label


@dataclass
class Resolution:
    """保留部分成功的文件、非阻断提示和可单独重试的失败页面。"""

    files: list[ResourceInfo] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    cancelled: bool = False
    attempted: list[str] = field(default_factory=list)
    unmatched: bool = False
