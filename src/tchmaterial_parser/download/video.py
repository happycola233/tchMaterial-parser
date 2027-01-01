# -*- coding: utf-8 -*-
"""未加密 HLS 点播视频。仅由 Python 请求网络，FFmpeg 从本地媒体数据封装 MP4。"""

from collections.abc import Callable
from io import BytesIO
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import IO, NamedTuple
from urllib.parse import urljoin

from requests import Response

from .. import network
from .media_tool import find_ffmpeg
from .state import Status, Task

_PLAYLIST_LIMIT = 4 * 1024 * 1024
_ENCRYPTED = "此视频使用了加密或版权保护，请前往官网播放。"
FFMPEG_HINT = "未找到 FFmpeg。请在文件预览或设置中安装视频合并组件，命令行可运行 tchmaterial media install"
ByteRange = tuple[int, int]
Fetch = Callable[[str, IO[bytes], int, ByteRange | None], str]


class Segment(NamedTuple):
    url: str
    byte_range: ByteRange | None = None


class Track(NamedTuple):
    init: Segment | None
    segments: list[Segment]


def check_url(url: str) -> str:
    """播放列表、分段、初始化数据和所有重定向均需来自可信的 HTTPS 地址。"""
    if "\\" in url or not network.is_trusted_auth_url(url):
        raise ValueError("视频包含非平台地址，已停止下载。")
    return url


def _range(value: str, url: str, previous: Segment | None = None) -> ByteRange:
    match = re.fullmatch(r"([0-9]{1,19})(?:@([0-9]{1,19}))?", value)
    if not match or not int(match[1]):
        raise ValueError("视频分段的字节范围无效。")
    if match[2] is not None:
        start = int(match[2])
    elif previous and previous.url == url and previous.byte_range:
        start = previous.byte_range[1] + 1
    else:
        raise ValueError("视频分段缺少起始位置。")
    return start, start + int(match[1]) - 1


def range_size(response: Response, expected: ByteRange) -> int:
    """单文件 HLS 的分段必须与清单精确对应，不能用服务器返回的整个视频代替。"""
    headers = response.headers
    start, end = expected
    length = end - start + 1
    match = re.fullmatch(rf"bytes {start}-{end}/([0-9]+|\*)", headers.get("Content-Range", ""), re.IGNORECASE)
    if (
        response.status_code != 206 or not match or (match[1] != "*" and int(match[1]) <= end)
        or headers.get("Content-Encoding", "").lower() not in ("", "identity")
        or headers.get("Content-Type", "").lower().startswith("multipart/byteranges")
        or headers.get("Content-Length", str(length)) != str(length)
    ):
        raise ValueError("服务器返回的视频范围与播放列表不符。")
    return length


def validate_mp4(file: IO[bytes], start: int = 0, required: tuple[bytes, ...] = (b"moov", b"mdat")) -> None:
    """只扫描当前文件或分片的顶层盒头，跳过媒体数据。无需 Content-Length 或 FFmpeg。"""
    end = file.seek(0, os.SEEK_END)
    missing = set(required)
    invalid = "MP4 视频数据无效或不完整，请重新下载或前往官网播放。"
    while start < end:
        file.seek(start)
        header = file.read(8)
        if len(header) != 8:
            raise ValueError(invalid)
        size = int.from_bytes(header[:4], "big")
        kind = header[4:]
        header_size = 8
        if size == 1: # 大文件可使用扩展的 64 位长度。
            size = int.from_bytes(file.read(8), "big")
            header_size = 16
        elif size == 0: # 最后一个盒子可延伸至文件末尾。
            size = end - start
        if size < header_size or size > end - start:
            raise ValueError(invalid)
        if kind in (b"ftyp", b"moov", b"moof") and size - header_size < 8:
            raise ValueError(invalid)
        if kind == b"moof":
            # 一个 HLS 分片可包含多组 moof / mdat，末组也必须有媒体数据。
            missing.add(b"mdat")
        if size > header_size:
            missing.discard(kind)
        start += size
    if missing:
        raise ValueError(invalid)
    file.seek(end)


def _validate_ts(file: IO[bytes], start: int) -> None:
    """每段必须包含完整的传输包。短片也可能只有一两个包。"""
    end = file.seek(0, os.SEEK_END)
    file.seek(start)
    prefix = file.read(3 * 204)
    file.seek(end)
    # 常规 TS、带时间戳前缀的 M2TS、带纠错信息的 TS。
    for size, sync in ((188, 0), (192, 4), (204, 0)):
        if prefix and (end - start) % size == 0 and all(b == 0x47 for b in prefix[sync::size]):
            return
    raise ValueError("TS 视频分段无效或不完整，请重新下载或前往官网播放。")


def _attributes(line: str) -> dict[str, str]:
    # CODECS、URI 等引号内也可能含有逗号。
    return {key: value.strip('"') for key, value in re.findall(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', line)}


def _playlist(url: str, fetch: Fetch) -> tuple[str, list[str]]:
    data = BytesIO()
    base = check_url(fetch(check_url(url), data, _PLAYLIST_LIMIT, None))
    try:
        text = data.getvalue().decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("无法读取视频播放列表。") from None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or lines[0] != "#EXTM3U":
        raise ValueError("服务器未返回有效的视频播放列表。")
    # 先检查整份清单再发起分段请求。即使只有中间一段受保护也不下载。
    for line in lines:
        tag = line.upper()
        if tag.startswith(("#EXT-X-SESSION-KEY", "#EXT-X-KEY")) and tag != "#EXT-X-KEY:METHOD=NONE":
            raise ValueError(_ENCRYPTED)
    return base, lines


def _variant(base: str, lines: list[str], quality: int) -> tuple[str, ...]:
    """优先选择不超过指定高度的最高画质，0 表示最佳。"""
    variants: list[tuple[int, int, str, str]] = []
    audio_groups: dict[str, list[dict[str, str]]] = {}
    stream = None
    for line in lines:
        if line.startswith("#EXT-X-MEDIA:"):
            media = _attributes(line)
            if media.get("TYPE") == "AUDIO" and media.get("GROUP-ID"):
                audio_groups.setdefault(media["GROUP-ID"], []).append(media)
        elif line.startswith("#EXT-X-STREAM-INF:"):
            stream = _attributes(line)
        elif stream is not None and not line.startswith("#"):
            height = stream.get("RESOLUTION", "").partition("x")[2]
            bandwidth = stream.get("BANDWIDTH", "")
            variants.append((int(height) if height.isdecimal() else 0,
                             int(bandwidth) if bandwidth.isdecimal() else 0, line, stream.get("AUDIO", "")))
            stream = None
    if stream is not None:
        raise ValueError("视频画质列表不完整。")
    if not variants:
        return ()
    heights = {height for height, *_ in variants if height}
    if quality > 0 and heights:
        preferred = max((height for height in heights if height <= quality), default=min(heights))
        variants = [item for item in variants if item[0] == preferred]
    _, _, path, audio = max(variants, key=lambda item: item[:2])
    video_url = check_url(urljoin(base, path))
    if not audio:
        return (video_url,)
    if audio not in audio_groups:
        raise ValueError("视频清单缺少对应的音轨，未保存无声视频。")
    # 同组优先使用清单指定的默认音轨。没有 URI 表示声音包含在所选视频流中。
    chosen = max(audio_groups[audio], key=lambda a: (a.get("DEFAULT") == "YES", a.get("AUTOSELECT") == "YES"))
    return (video_url, check_url(urljoin(base, chosen["URI"]))) if chosen.get("URI") else (video_url,)


def _segments(base: str, lines: list[str]) -> Track:
    if "#EXT-X-ENDLIST" not in lines:
        raise ValueError("仅支持已结束的点播视频，请前往官网观看直播。")
    init: Segment | None = None
    segments: list[Segment] = []
    pending_range = None
    pending_segment = False
    for line in lines:
        if line.startswith(("#EXT-X-GAP", "#EXT-X-I-FRAMES-ONLY", "#EXT-X-SKIP")):
            raise ValueError("视频播放列表缺少完整分段，请前往官网播放。")
        if line.startswith("#EXT-X-MAP:"):
            attrs = _attributes(line)
            if not attrs.get("URI"):
                raise ValueError("视频缺少初始化数据。")
            url = check_url(urljoin(base, attrs["URI"]))
            header = Segment(url, _range(attrs["BYTERANGE"], url) if "BYTERANGE" in attrs else None)
            if (segments or init) and init != header:
                raise ValueError("暂不支持中途切换格式的视频，请前往官网播放。")
            init = header
        elif line.startswith("#EXT-X-BYTERANGE:"):
            pending_range = line.partition(":")[2]
        elif line.startswith("#EXTINF:"):
            if pending_segment:
                raise ValueError("视频播放列表缺少分段地址。")
            pending_segment = True
        elif not line.startswith("#"):
            if not pending_segment:
                raise ValueError("视频播放列表含有无效分段。")
            url = check_url(urljoin(base, line))
            bounds = None
            if pending_range is not None:
                bounds = _range(pending_range, url, segments[-1] if segments else None)
            segments.append(Segment(url, bounds))
            pending_range = None
            pending_segment = False
    if not segments or pending_segment or pending_range is not None:
        raise ValueError("视频播放列表为空或不完整。")
    return Track(init, segments)


def _tool_environment() -> dict[str, str] | None:
    """还原 Linux 上启动 PyInstaller 之前的库路径，避免系统 FFmpeg 加载包内的库。"""
    if not (sys.platform.startswith("linux") and getattr(sys, "frozen", False)):
        return None
    env = os.environ.copy()
    env.pop("LD_LIBRARY_PATH", None)
    if "LD_LIBRARY_PATH_ORIG" in env:
        env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
    return env


def _remux(
    executable: str, source: IO[bytes], fragmented: bool, output: Path, state: Task, checkpoint: Callable[[], None],
    audio_format: str = "",
) -> None:
    # 只允许指定的音视频容器、标准输入和本地独立音轨。绝不把远端清单、认证头或远端文件名交给 FFmpeg。
    command = [
        executable,
        "-nostdin",
        "-hide_banner",
        "-loglevel", "error",
        "-xerror",
        "-abort_on", "empty_output+empty_output_stream",
        "-protocol_whitelist", "pipe",
        "-f", "mov" if fragmented else "mpegts",
        "-i", "pipe:0",
    ]
    if audio_format:
        command += [
            "-protocol_whitelist", "file",
            "-f", audio_format,
            "-i", "audio"
        ]
    command += [
        "-map", "0:v:0",
        "-map", "1:a:0" if audio_format else "0:a:0?",
        "-map_metadata",
        "-1",
        "-c", "copy",
        "-movflags", "+faststart",
        "-f", "mp4",
        "-n", output.name,
    ]
    state.update({"phase": Status.MERGING, "speed": 0})
    while True:
        checkpoint()
        source.seek(0)
        restart = False
        deadline = time.monotonic() + 1800
        with subprocess.Popen(
            command, cwd=output.parent, stdin=source, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), env=_tool_environment(),
        ) as process:
            try:
                while process.poll() is None:
                    if state["cancel"].wait(0.1) or state["pause"].is_set():
                        restart = True
                        break
                    if time.monotonic() > deadline:
                        raise TimeoutError("视频合并超时，请检查磁盘空间并重试。")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
        if restart:
            # 暂停后只需从本地重新封装，不必重新请求媒体分段。
            output.unlink(missing_ok=True)
            continue
        if process.returncode:
            raise ValueError("FFmpeg 无法合并此视频，请检查磁盘空间或前往官网播放。")
        return


def read_playlist(url: str, quality: int, fetch: Fetch) -> tuple[Track, ...]:
    """只读取清单。先确认全部音视频清单可用，再请求第一个媒体分段。"""
    base, lines = _playlist(url, fetch)
    if urls := _variant(base, lines, quality):
        return tuple(_segments(*_playlist(link, fetch)) for link in urls)
    return (_segments(base, lines),)


def _audio_format(file: IO[bytes], start: int) -> str:
    """独立音轨可能是封装在 TS 中的音频，也可能是带 ID3 时间戳的 ADTS 帧。"""
    file.seek(start)
    header = file.read(10)
    if header.startswith(b"\x47"):
        _validate_ts(file, start)
        return "mpegts"
    end = file.seek(0, os.SEEK_END)
    if len(header) == 10 and header.startswith(b"ID3") and all(b < 128 for b in header[6:]):
        start += 10 + sum(b << (7 * i) for i, b in enumerate(reversed(header[6:])))
    invalid = "独立音轨分段无效或不完整，未保存无声视频。"
    if start >= end:
        raise ValueError(invalid)
    while start < end:
        file.seek(start)
        frame = file.read(7)
        if len(frame) != 7 or frame[0] != 0xff or frame[1] & 0xf6 != 0xf0:
            raise ValueError(invalid)
        length = ((frame[3] & 3) << 11) | (frame[4] << 3) | (frame[5] >> 5)
        if length <= 7 or start + length > end:
            raise ValueError(invalid)
        start += length
    file.seek(end)
    return "aac"


def _fetch_track(
    track: Track, source: IO[bytes], state: Task, fetch: Fetch, checkpoint: Callable[[], None], *, audio: bool = False,
) -> str:
    container = ""
    if track.init:
        fetch(track.init.url, source, 0, track.init.byte_range)
        validate_mp4(source, required=(b"ftyp", b"moov"))
        container = "mov"
    for segment in track.segments:
        checkpoint()
        start = source.tell()
        fetch(segment.url, source, 0, segment.byte_range)
        if track.init:
            validate_mp4(source, start, (b"moof", b"mdat"))
        elif audio:
            kind = _audio_format(source, start)
            if container and container != kind:
                raise ValueError("音轨中途切换了格式，无法合并。")
            container = kind
        else:
            _validate_ts(source, start)
            container = "mpegts"
        state["segment_index"] += 1
    return container


def download_hls(
    url: str, save_path: str, target: IO[bytes], state: Task, fetch: Fetch, checkpoint: Callable[[], None],
) -> None:
    tracks = read_playlist(url, state.get("quality", 0), fetch)
    executable = find_ffmpeg()
    if not executable:
        raise RuntimeError(FFMPEG_HINT + "。")
    state.update({"segment_index": 0, "segment_count": sum(len(t.segments) for t in tracks),
                  "total_size": 0, "downloaded_size": 0})
    # 临时文件与成品位于同一卷；封装结束后先释放原分段，再复制到独占的暂存句柄。
    with tempfile.TemporaryDirectory(dir=Path(save_path).absolute().parent, prefix=".video-") as directory:
        output = Path(directory) / "video.mp4"
        with tempfile.TemporaryFile(dir=directory) as source:
            container = _fetch_track(tracks[0], source, state, fetch, checkpoint)
            audio_format = ""
            if len(tracks) == 2:
                with (output.parent / "audio").open("x+b") as audio:
                    audio_format = _fetch_track(tracks[1], audio, state, fetch, checkpoint, audio=True)
            state["total_size"] = state["downloaded_size"]
            _remux(executable, source, container == "mov", output, state, checkpoint, audio_format)
        if audio_format:
            (output.parent / "audio").unlink()
        checkpoint()
        with output.open("rb") as result:
            validate_mp4(result, required=(b"ftyp", b"moov", b"mdat"))
            result.seek(0)
            while chunk := result.read(1024 * 1024):
                checkpoint()
                target.write(chunk)
            target.flush()
            if os.fstat(target.fileno()).st_size != os.fstat(result.fileno()).st_size:
                raise OSError("视频临时文件大小已改变，请重新下载。")
