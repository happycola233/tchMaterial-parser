# -*- coding: utf-8 -*-
# 为下载好的 PDF 写入章节书签

from contextlib import nullcontext
from io import BytesIO
from os import PathLike, SEEK_END
from typing import BinaryIO

from pypdf import PdfReader, PdfWriter, apply_configuration, get_configuration

from .platform_utils import print_error

def add_bookmarks(pdf: str | PathLike[str] | BinaryIO, chapters: list[dict]) -> None: # 给 PDF 添加书签
    if not chapters:
        return
    try:
        # 下载任务传入已经打开的文件，读写均使用该句柄。
        with (open(pdf, "r+b") if isinstance(pdf, (str, PathLike)) else nullcontext(pdf)) as file:
            # 平台 PDF 的未压缩大图可能超过默认流上限；按实际文件大小放宽，仅作用于当前任务。
            stream_limit = max(get_configuration().maximum_declared_stream_length, file.seek(0, SEEK_END))
            file.seek(0)
            with apply_configuration(maximum_declared_stream_length=stream_limit):
                reader = PdfReader(BytesIO(file.read()))
                writer = PdfWriter()
                writer.append_pages_from_reader(reader)

                def add_chapter(chapter_list: list[dict], parent=None):
                    for chapter in chapter_list:
                        bookmark = parent
                        page_index = chapter.get("page_index")
                        if page_index is not None:
                            try:
                                page_number = int(page_index) - 1
                            except (ValueError, TypeError) as error:
                                print_error(error)
                            else:
                                if 0 <= page_number < len(writer.pages):
                                    bookmark = writer.add_outline_item(
                                        title=chapter.get("title", "未知章节"), page_number=page_number, parent=parent,
                                    )
                        # 缺少有效页码的父章节下，子章节仍可挂到最近的有效父书签。
                        if children := chapter.get("children"):
                            add_chapter(children, parent=bookmark)

                add_chapter(chapters)
                file.seek(0)
                writer.write(file)
                file.truncate()

    except Exception as e:
        # 交由下载任务记录失败；否则损坏或未写完的 PDF 会被当作成功文件发布。
        raise RuntimeError(f"写入 PDF 书签失败：{e}") from e
