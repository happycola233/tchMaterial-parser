# -*- coding: utf-8 -*-
"""无界面的单任务传输，负责请求、续传、进度和最终文件的发布。"""

import os
import re
import threading
import time
import traceback
from collections.abc import Mapping
from contextlib import closing
from datetime import datetime
from typing import IO, NamedTuple
from urllib.parse import urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from requests import Response
from requests.exceptions import ChunkedEncodingError, ConnectionError, RequestException, Timeout

from .. import config, network
from ..bookmarks import add_bookmarks
from ..formats import AUDIO_FORMATS, VIDEO_FORMATS
from ..models import ResourceInfo
from ..network import REQUEST_TIMEOUT, request_headers, session
from ..staged_download import stage_download
from . import video
from .paths import remember_download
from .state import Status, Task, TransferPause, create_download_state, finish_task

PRIVATE_DOWNLOAD_HOSTS = tuple(f"r{index}-ndr-private.ykt.cbern.com.cn" for index in range(1, 4))
_RESUME_RETRY_DELAYS = (1.0, 3.0, 5.0)
_TRANSPORT_ERRORS = (ConnectionError, Timeout, ChunkedEncodingError)
_OFFICE_MAIN_PARTS = {".pptx": "ppt/presentation.xml", ".docx": "word/document.xml", ".xlsx": "xl/workbook.xml"}
_ASF_HEADER = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")
_MIN_REQUEST_INTERVAL = 0.2
_VIDEO_SUFFIXES = tuple("." + ext for ext in VIDEO_FORMATS)
_rate_lock = threading.Lock()
_last_request_at = 0.0


class DownloadStopped(Exception):
    """用户请求停止，清理临时文件后结束。"""


class DownloadConnectionError(RuntimeError):
    """可重试的连接失败。"""


class DownloadRejected(RuntimeError):
    """服务器拒绝了请求，保留具体的状态码和处理建议。"""


def download_mirror_urls(url: str) -> list[str]:
    """私有 CDN 优先使用原地址，普通下载地址保持不变。"""
    parts = urlsplit(url)
    hostname = parts.hostname or ""
    if hostname not in PRIVATE_DOWNLOAD_HOSTS or not network.is_trusted_auth_url(url):
        return [url]
    return [
        url,
        *(
            urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment))
            for host in PRIVATE_DOWNLOAD_HOSTS if host != hostname
        )
    ]


def _check_stopped(cancel: threading.Event, pause: threading.Event | None) -> None:
    while not cancel.is_set():
        if pause is None or not pause.is_set():
            return
        if isinstance(pause, TransferPause):
            pause.wait_for_slot(cancel)
        else:
            cancel.wait(0.1)
    raise DownloadStopped()


def _pace_request(cancel: threading.Event) -> None:
    """各任务的请求错峰发出。停止命令可以打断等待。"""
    global _last_request_at
    if _MIN_REQUEST_INTERVAL <= 0:
        return
    with _rate_lock:
        wait = _MIN_REQUEST_INTERVAL - (time.monotonic() - _last_request_at)
        if wait > 0 and cancel.wait(wait):
            raise DownloadStopped()
        _last_request_at = time.monotonic()


def _get(
    url: str, cancel: threading.Event, pause: threading.Event | None, extra_headers: dict[str, str], hls: bool,
) -> Response:
    # 播放列表及分段的地址来自远端数据，逐跳校验，禁止自动跳转至其他站点。
    for _ in range(6):
        _check_stopped(cancel, pause)
        if hls:
            video.check_url(url)
        _pace_request(cancel)
        _check_stopped(cancel, pause)
        # 教材配套听力走普通附件下载，匿名请求也需要沿用教材的请求格式。
        playback = hls or urlsplit(url).path.lower().endswith(_VIDEO_SUFFIXES)
        headers = request_headers(url, purpose="playback" if playback else "attachment")
        headers.update(extra_headers)
        response = session.get(url, headers=headers, stream=True, timeout=REQUEST_TIMEOUT, allow_redirects=not hls)
        if not hls or response.status_code not in (301, 302, 303, 307, 308):
            return response
        with closing(response):
            location = response.headers.get("Location")
            if not location:
                raise ValueError("视频重定向缺少目标地址。")
            url = urljoin(url, location)
    raise ValueError("视频重定向次数过多，请稍后重试。")


def request_download(
    url: str, cancel: threading.Event | None = None, offset: int = 0,
    if_range: str | None = None, resume_url: str | None = None, pause: threading.Event | None = None,
    *, hls: bool = False, byte_range: tuple[int, int] | None = None,
) -> tuple[Response, list[str]]:
    """返回最终响应及尝试过的地址。每个地址使用独立请求头，切换镜像时重新下载。"""
    cancel = cancel or threading.Event()
    attempted_urls: list[str] = []
    mirrors = download_mirror_urls(url)
    candidates = list(dict.fromkeys([resume_url, *mirrors])) if offset and resume_url else mirrors
    for index, candidate in enumerate(candidates):
        attempted_urls.append(candidate)
        headers = {"Accept-Encoding": "identity"}
        if byte_range is not None: # HLS 单文件切片，范围来自播放列表
            headers["Range"] = f"bytes={byte_range[0]}-{byte_range[1]}"
        elif offset and candidate == resume_url:
            headers["Range"] = f"bytes={offset}-"
            if if_range:
                headers["If-Range"] = if_range

        try:
            response = network.get_resource(lambda: _get(candidate, cancel, pause, headers, hls), cancel)
        except RequestException as error:
            if cancel.is_set():
                raise DownloadStopped() from None
            if index + 1 == len(candidates):
                error_type = DownloadConnectionError if isinstance(error, _TRANSPORT_ERRORS) else RuntimeError
                raise error_type(network.redact_sensitive(str(error))) from None
            continue
        # 原始地址返回 401/403 不再切换镜像。续传的临时地址失效时允许回到原地址。
        if response.ok or response.status_code == 400 or index + 1 == len(candidates):
            return response, attempted_urls
        if response.status_code in (401, 403) and candidate in mirrors:
            return response, attempted_urls
        response.close()
    raise RuntimeError("没有可用的下载地址")


def storage_error_code(response: Response) -> str | None:
    """只解析小型对象存储错误页，避免将任意错误响应读入内存。"""
    try:
        data = next(response.iter_content(chunk_size=16384), b"") if hasattr(response, "iter_content") else response.content
        code = ElementTree.fromstring(data).findtext("Code")
        return code if code and re.fullmatch(r"[\w.-]{1,80}", code) else None
    except (AttributeError, ElementTree.ParseError, RequestException, TypeError):
        return None


def _accepts_login(response: Response, attempted_urls: list[str]) -> bool:
    # 重定向后以最终地址为准。公开的视频服务器和站外链接都不会收到平台凭据。
    final_url = getattr(response, "url", None) or (attempted_urls[-1] if attempted_urls else "")
    return network.uses_platform_credentials(final_url)


def download_failure_reason(response: Response, attempted_urls: list[str]) -> str:
    status_code = response.status_code
    error_code = storage_error_code(response)
    reason = f"服务器返回 HTTP 状态码 {status_code}"
    if error_code:
        reason += f"（{error_code}）"
    if _accepts_login(response, attempted_urls):
        if status_code == 401:
            if config.current_credentials().access_token:
                reason += "，请更新登录凭据后重试"
            else:
                reason += "，该资源需要登录，请先设置登录凭据"
        elif status_code == 403:
            reason += "，当前访问受限，请在官网确认可用范围"
        elif status_code == 400 and error_code == "InvalidArgument":
            # 该错误同时出现在临时限流和无凭据请求中，不能仅凭状态码断言登录失效。
            reason += "，平台未接受此请求。请稍后重试，或在官网确认该资源是否可用"
            if not config.current_credentials().access_token:
                reason += "。若需要登录，请先设置登录凭据"
    if len(attempted_urls) > 1:
        reason += f"，已尝试 {len(attempted_urls)} 个下载镜像"
    return reason


def _resume_bounds(headers: Mapping[str, str], offset: int, known_total: int, etag: str) -> tuple[int, int]:
    """校验单段 206 响应，返回本段结束后的偏移量和整个文件的大小。"""
    if headers.get("ETag") != etag:
        raise ValueError("续传时文件版本不一致，请重新下载")
    match = re.fullmatch(r"bytes ([0-9]+)-([0-9]+)/([0-9]+|\*)", headers.get("Content-Range", ""), re.IGNORECASE)
    if not match or headers.get("Content-Type", "").lower().startswith("multipart/byteranges"):
        raise ValueError("服务器未返回有效的续传范围")
    start, end_offset = int(match[1]), int(match[2]) + 1
    total = known_total if match[3] == "*" else int(match[3])
    if start != offset or not start < end_offset <= total or (known_total and total != known_total):
        raise ValueError("服务器返回的续传范围与已下载的文件不一致")
    length = headers.get("Content-Length")
    if length is not None and (not length.isdecimal() or int(length) != end_offset - start):
        raise ValueError("服务器返回的数据长度与续传范围不一致")
    return end_offset, total


class _ResponseRange(NamedTuple):
    offset: int
    end: int  # 不含末端字节，0 表示长度未知。
    total: int
    etag: str | None


def _response_range(
    response: Response, *, offset: int, total: int, etag: str | None, same_url: bool,
    byte_range: video.ByteRange | None,
) -> _ResponseRange:
    """区分 HLS 切片、断点续传与从头接收。核对通过后才能追加或截短暂存文件。"""
    if byte_range is not None:
        length = video.range_size(response, byte_range)
        return _ResponseRange(0, length, length, None)
    encoded = response.headers.get("Content-Encoding", "").lower() not in ("", "identity")
    if response.status_code == 206:
        if not offset or not etag or not same_url or encoded:
            raise ValueError("服务器返回了无法安全续传的部分内容")
        end, total = _resume_bounds(response.headers, offset, total, etag)
        return _ResponseRange(offset, end, total, etag)
    if response.status_code != 200:
        raise ValueError(f"服务器返回了意外的 HTTP 状态码 {response.status_code}")
    if encoded:
        # 解码后的字节数与响应长度、Range 偏移量不在同一坐标系中。
        return _ResponseRange(0, 0, 0, None)
    tag = response.headers.get("ETag", "")
    try:
        length = max(0, int(response.headers.get("Content-Length", 0)))
    except (TypeError, ValueError):
        length = 0
    return _ResponseRange(0, length, length, tag if re.fullmatch(r'"[^"\s]*"', tag) else None)


def _validate_audio(header: bytes, suffix: str) -> None:
    # 部分 CDN 用 HTTP 200 和二进制类型返回错误文字。只检查常用文件头，不依赖 FFmpeg。
    tagged = len(header) > 10 and header.startswith(b"ID3") and header[3] in (2, 3, 4)
    frame = len(header) > 4 and header[0] == 0xff
    matches = {
        ".mp3": tagged or frame and header[1] & 0xe6 == 0xe2,
        ".aac": tagged or header.startswith(b"ADIF") or frame and header[1] & 0xf6 == 0xf0,
        ".wav": header[:4] in (b"RIFF", b"RIFX", b"RF64", b"BW64") and header[8:12] == b"WAVE",
        ".m4a": header[4:8] == b"ftyp",
        ".ogg": header.startswith(b"OggS"),
        ".flac": tagged or header.startswith((b"fLaC", b"OggS")),
        ".wma": header.startswith(_ASF_HEADER),
    }
    if not matches[suffix]:
        raise ValueError(f"{suffix[1:].upper()} 音频格式无效，未保存文件。")


def _validate_payload(file: IO[bytes], start: int, content_type: str, suffix: str) -> None:
    """在发布前识别 HTTP 200 返回的登录页或错误正文，包括伪装成二进制的响应。"""
    file.seek(start)
    header = file.read(4096)
    end = file.seek(0, os.SEEK_END)
    if not header:
        raise ValueError("服务器返回了空文件。")
    mime = content_type.partition(";")[0].strip().lower()
    prefix = header.removeprefix(b"\xef\xbb\xbf").lstrip().lower()
    if suffix not in (".html", ".htm") and (
        mime in ("text/html", "application/xhtml+xml")
        or prefix.startswith((b"<!doctype html", b"<html", b"<head", b"<body", b"<script", b"<form"))
    ):
        raise ValueError("服务器返回了网页，未保存文件。请检查资源链接和登录状态。")
    if suffix != ".json" and (mime.endswith("json") or prefix.startswith((b"{", b"["))):
        raise ValueError("服务器返回了 JSON 信息，未保存文件。请检查资源是否可用。")
    if suffix not in (".xml", ".svg") and (
        mime in ("text/xml", "application/xml") or prefix.startswith((b"<?xml", b"<error"))
    ):
        raise ValueError("服务器返回了 XML 信息，未保存文件。请检查资源是否可用。")
    if suffix != ".m3u8" and prefix.startswith(b"#extm3u"):
        raise ValueError("服务器返回了播放列表，请选择对应的视频资源。")
    if suffix[1:] in AUDIO_FORMATS:
        _validate_audio(header, suffix)
    elif suffix == ".pdf":
        # 兼容头部少量前缀、文件末尾的换行和空白填充，不为校验加载整本教材。
        file.seek(max(start, end - 4096))
        tail = file.read(4096).rstrip(b"\x00\t\n\f\r ")
        if not 0 <= header.find(b"%PDF-") < 1024 or not tail.endswith(b"%%EOF"):
            raise ValueError("PDF 文件格式无效或内容不完整，未保存文件。")
    elif part := _OFFICE_MAIN_PARTS.get(suffix):
        # 只查 ZIP 中央目录，不解压附件或读取文档正文。
        try:
            with ZipFile(file) as package:
                if package.getinfo(part).file_size > 0:
                    return
        except (BadZipFile, KeyError):
            pass
        finally:
            file.seek(end)
        raise ValueError(f"{suffix[1:].upper()} 文件格式无效或缺少主文档，未保存文件。")


def _receive_body(
    response: Response, file: IO[bytes], state: Task, span: _ResponseRange, *,
    previous: int, hls: bool, limit: int,
) -> int:
    """按当前响应的范围写入文件，分段按整个视频累计进度，播放清单不计入。"""
    if limit and span.total > limit:
        raise ValueError("视频播放列表过大。")
    received = span.offset
    sampled_at, sampled_size = time.monotonic(), received
    if not limit:
        state.update({"total_size": 0 if hls else span.total, "downloaded_size": previous + received,
                      "phase": Status.DOWNLOADING, "last_received": sampled_at})
    chunk_size = 131072 if span.total < 20971520 else 262144 if span.total < 52428800 else 524288
    for chunk in response.iter_content(chunk_size=chunk_size):
        _check_stopped(state["cancel"], state.get("pause"))
        if not chunk:
            continue
        received += len(chunk)
        if span.end and received > span.end:
            raise ValueError("服务器返回的数据超出了预期范围")
        if limit and received > limit:
            raise ValueError("视频播放列表过大。")
        file.write(chunk)
        if not limit:
            now = time.monotonic()
            state.update({"downloaded_size": previous + received, "last_received": now})
            if now - sampled_at >= 0.5:
                state["speed"] = (received - sampled_size) / (now - sampled_at)
                sampled_at, sampled_size = now, received
    return received


def _transfer(
    url: str, file: IO[bytes], state: Task, *, hls: bool = False,
    limit: int = 0, byte_range: tuple[int, int] | None = None,
) -> str:
    """向当前位置写入一个资源，返回实际响应地址。视频清单和各段也使用相同的请求与重试规则。"""
    start = file.tell()
    # 独立音轨从另一个空文件开始写，进度仍应累计之前收到的视频字节。
    previous = state.get("downloaded_size", 0) if hls else start
    cancel, pause = state["cancel"], state.get("pause")
    resume_attempt = received = total = 0
    etag = resume_url = None
    while True:
        _check_stopped(cancel, pause)
        # 首次连接时记录本地时间。暂停后继续、自动续传和 HLS 后续分段沿用同一时刻。
        if state.get("started_at") is None:
            state["started_at"] = datetime.now()
        offset = received if etag else 0
        state.update({"phase": Status.RESUMING if offset else Status.CONNECTING, "speed": 0})
        try:
            if hls:
                response, attempted = request_download(url, cancel, offset, etag, resume_url, pause,
                                                       hls=True, byte_range=byte_range)
            else:
                response, attempted = request_download(url, cancel, offset, etag, resume_url, pause)
            with closing(response):
                _check_stopped(cancel, pause)
                if not response.ok:
                    state["login_required"] = response.status_code == 401 and _accepts_login(response, attempted)
                    raise DownloadRejected(download_failure_reason(response, attempted))
                final_url = getattr(response, "url", None) or url
                span = _response_range(response, offset=offset, total=total, etag=etag,
                                       same_url=final_url == resume_url, byte_range=byte_range)
                total, etag = span.total, span.etag
                resume_url = final_url if etag else None
                if span.offset:
                    if file.seek(0, os.SEEK_END) != start + span.offset:
                        raise OSError("下载临时文件大小已改变，请重新下载")
                else:
                    if received:
                        file.seek(start)
                        file.truncate()
                    content_type = response.headers.get("Content-Type", "")
                received = _receive_body(response, file, state, span, previous=previous, hls=hls, limit=limit)
        except (DownloadConnectionError, *_TRANSPORT_ERRORS):
            # 中途断线时接收函数没有返回，下一次 Range 只能从本段实际写入的位置算起。
            received = file.tell() - start
            if 0 < total <= received or resume_attempt >= len(_RESUME_RETRY_DELAYS):
                raise
            cancel.wait(_RESUME_RETRY_DELAYS[resume_attempt])
            resume_attempt += 1
            continue
        _check_stopped(cancel, pause)
        if span.end and received != span.end:
            raise ValueError(f"文件下载不完整，需下载 {total} 字节，实际下载 {received} 字节")
        if span.end < total:
            continue
        if hls:
            # 清单和分段由视频模块按实际封装格式校验。
            suffix = ".m3u8" if limit else ""
        elif resource := state.get("resource"):
            suffix = "." + resource.file_format.lower()
        else:
            suffix = os.path.splitext(state["save_path"])[1].lower()
        _validate_payload(file, start, content_type, suffix)
        if suffix == ".mp4":
            video.validate_mp4(file, start)
        return final_url


def _hls_fetcher(state: Task) -> video.Fetch:
    def fetch(source: str, target: IO[bytes], limit: int, byte_range: video.ByteRange | None) -> str:
        return _transfer(source, target, state, hls=True, limit=limit, byte_range=byte_range)

    return fetch


class PlaylistCheck(NamedTuple):
    segments: int
    ffmpeg: bool
    error: str = ""

    @property
    def message(self) -> str:
        if self.error:
            return self.error
        tools = "已找到 FFmpeg" if self.ffmpeg else video.FFMPEG_HINT
        return f"播放清单共 {self.segments} 段，未请求视频分段。{tools}。"


def check_playlist(file: ResourceInfo, cancel: threading.Event) -> PlaylistCheck:
    """按需检查 HLS，既不下载分段也不创建文件。完整可用性仍以实际传输为准。"""
    ffmpeg = bool(video.find_ffmpeg())
    try:
        state = create_download_state(file.url, "")
        state["cancel"] = cancel
        tracks = video.read_playlist(file.url, file.quality, _hls_fetcher(state))
        return PlaylistCheck(sum(len(t.segments) for t in tracks), ffmpeg)
    except (OSError, ValueError, RuntimeError) as error:
        message = str(error).replace(file.url, "播放清单")
        return PlaylistCheck(0, ffmpeg, network.redact_sensitive(message))


def download_file(url: str, save_path: str, chapters: list[dict] | None, state: Task) -> None:
    """执行一次任务。调度器负责排队、并发上限与重试任务的状态初始化。"""
    def checkpoint() -> None:
        _check_stopped(state["cancel"], state.get("pause"))

    try:
        checkpoint()
        os.makedirs(os.path.dirname(save_path) or ".", exist_ok=True)
        target = state.get("target")
        expected = target.previous if target else None
        with stage_download(save_path, overwrite=state.get("overwrite", True), expected=expected) as (file, publish):
            if state.get("stream") == "hls":
                video.download_hls(url, save_path, file, state, _hls_fetcher(state), checkpoint)
            else:
                _transfer(url, file, state)
                file.flush()
                if os.fstat(file.fileno()).st_size != state["downloaded_size"]:
                    raise OSError("下载临时文件大小已改变，请重新下载")
                if chapters:
                    checkpoint()
                    state.update({"phase": Status.BOOKMARKS, "speed": 0})
                    if not add_bookmarks(file, chapters):
                        state.update({"chapters": [], "bookmarks": "missing",
                                      "note": "未添加书签，章节页码与这份 PDF 不符，已保留原文件"})
                    elif state["bookmarks"] != "pages":
                        state["bookmarks"] = "added"
            checkpoint()
            publish()
        if resource := state.get("resource"):
            # 页码不可用时保存的是原件。下次要求书签时，仍应重新尝试。
            if resource.has_outline and not state["chapters"]:
                resource = resource._replace(mapping_url="", chapters=[])
            remember_download(resource, save_path)
    except DownloadStopped:
        finish_task(state, stopped=True)
    except Exception as error:
        if state["cancel"].is_set():
            finish_task(state, stopped=True)
        else:
            reason = str(error) if isinstance(error, DownloadRejected) else f"无法完成下载：{error}"
            if state.get("segment_count", 0) > state.get("segment_index", 0):
                reason = f"第 {state['segment_index'] + 1}/{state['segment_count']} 段失败。{reason}"
            state["error_details"] = network.redact_sensitive(traceback.format_exc().rstrip())
            finish_task(state, error=network.redact_sensitive(reason))
    else:
        finish_task(state)
