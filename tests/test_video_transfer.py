"""HLS 只使用本地构造的数据。FFmpeg 集成用例同时验证封装结果可被 FFprobe 读取。"""

from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from unittest.mock import Mock
from urllib.parse import urljoin

import pytest
from requests import Response
from requests.exceptions import ChunkedEncodingError

from src.tchmaterial_parser.download import transfer, video
from src.tchmaterial_parser.download.manager import create_download_state
from src.tchmaterial_parser.models import ResourceInfo


PLAYLIST = "https://r1-ndr-private.ykt.cbern.com.cn/lesson/playlist.m3u8"
VOD = "#EXTM3U\n#EXTINF:1,\nfirst.ts\n#EXTINF:2,\nsecond.ts\n#EXT-X-ENDLIST"
TS_PACKET = b"\x47\x40\x00\x10" + bytes(184)


def box(name, payload):
    return (8 + len(payload)).to_bytes(4, "big") + name + payload


INIT = box(b"ftyp", b"isom\0\0\0\0") + box(b"moov", box(b"mvhd", bytes(16)) + box(b"trak", bytes(16)))
FRAGMENT = box(b"moof", box(b"traf", bytes(8))) + box(b"mdat", b"data")


class VideoSession:
    def __init__(self):
        self.files = {}
        self.requests = []
        self.allow_redirects = False

    def get(self, url, *, headers, allow_redirects, **kwargs):
        assert allow_redirects is self.allow_redirects
        self.requests.append((url, headers))
        value = self.files[url]
        if isinstance(value, Response):
            return value
        response = Response()
        response.url = url
        response.status_code = 200
        data = value if isinstance(value, bytes) else value.encode("utf-8")
        if "Range" in headers:
            first, last = map(int, headers["Range"].removeprefix("bytes=").split("-"))
            response.headers["Content-Range"] = f"bytes {first}-{last}/{len(data)}"
            data = data[first:last + 1]
            response.status_code = 206
        response.raw = BytesIO(data)
        response.headers["Content-Length"] = str(len(data))
        return response


@pytest.fixture
def session(monkeypatch):
    server = VideoSession()
    monkeypatch.setattr(transfer, "session", server)
    monkeypatch.setattr(transfer, "_MIN_REQUEST_INTERVAL", 0)
    monkeypatch.setattr(transfer, "_RESUME_RETRY_DELAYS", (0,))
    return server


@pytest.fixture
def task():
    root = Path(__file__).resolve().parents[1] / ".tmp" / "v5" / "transfer"
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as directory:
        state = create_download_state(PLAYLIST, str(Path(directory) / "第一单元 演示.mp4"))
        state.update(stream="hls", overwrite=False)
        yield state


def download(task):
    transfer.download_file(task["download_url"], task["save_path"], None, task)
    assert task["finished"]
    return Path(task["save_path"])


def test_check_playlist_uses_same_quality_without_media_or_files(task, session, monkeypatch):
    middle = urljoin(PLAYLIST, "middle.m3u8")
    session.files[PLAYLIST] = ("#EXTM3U\n#EXT-X-STREAM-INF:RESOLUTION=1920x1080\nhigh.m3u8\n"
                               "#EXT-X-STREAM-INF:RESOLUTION=1280x720\nmiddle.m3u8")
    session.files[middle] = VOD
    monkeypatch.setattr(video, "find_ffmpeg", lambda: None)
    resource = ResourceInfo("视频", PLAYLIST, "mp4", [], stream="hls", quality=720)
    result = transfer.check_playlist(resource, task["cancel"])
    assert result.segments == 2 and not result.ffmpeg and not result.error
    assert "未找到 FFmpeg" in result.message
    assert [url for url, _ in session.requests] == [PLAYLIST, middle]
    assert not list(Path(task["save_path"]).parent.iterdir())
    task["cancel"].set()
    with pytest.raises(transfer.DownloadStopped):
        transfer.check_playlist(resource, task["cancel"])
    assert len(session.requests) == 2


def test_check_playlist_reports_protection_without_fetching_segments(task, session):
    session.files[PLAYLIST] = VOD.replace("first.ts", "first.ts\n#EXT-X-KEY:METHOD=SAMPLE-AES")
    check = transfer.check_playlist(ResourceInfo("视频", PLAYLIST, "mp4", [], stream="hls"), task["cancel"])
    assert not check.segments and "官网播放" in check.error and check.message == check.error
    assert len(session.requests) == 1


@pytest.mark.parametrize("path, is_stream", [
    ("playlist.m3u8", True), ("0.ts", True), ("level?a=1", True),
    ("lesson.MP4?source=original", False),
    ("lesson.pdf", False), ("listening.mp3", False), ("courseware.pptx", False),
])
def test_signed_playback_and_attachments_only_use_platform_auth(path, is_stream, session, monkeypatch):
    url = urljoin(PLAYLIST, path)
    session.allow_redirects = not is_stream
    session.files[url] = VOD
    monkeypatch.setattr(transfer.config, "access_token", "sample-media-id")
    monkeypatch.setattr(transfer.config, "mac_key", "sample-key")
    response, attempts = transfer.request_download(url, hls=is_stream)
    response.close()
    assert attempts == [url]
    [(request, headers)] = session.requests
    assert url == request
    assert "Authorization" not in headers
    assert 'id="sample-media-id"' in headers["X-ND-AUTH"]
    assert 'nonce="0"' not in headers["X-ND-AUTH"]


def test_textbook_listening_uses_the_same_guest_request_as_the_book(session, monkeypatch):
    session.allow_redirects = True
    monkeypatch.setattr(transfer.config, "access_token", "")
    monkeypatch.setattr(transfer.config, "mac_key", None)
    for name in ("lesson.pdf", "listening.mp3"):
        url = urljoin(PLAYLIST, name)
        session.files[url] = b"sample"
        response, _ = transfer.request_download(url)
        response.close()
    book, audio = session.requests
    assert book[1] == audio[1]
    assert audio[1]["Authorization"] == "Bearer 0"
    assert audio[1]["X-ND-AUTH"] == 'MAC id="0",nonce="0",mac="0"'


@pytest.mark.parametrize("original", [None, "/lib/local"])
def test_frozen_linux_ffmpeg_runs_with_system_libraries(monkeypatch, original):
    monkeypatch.setattr(video.sys, "platform", "linux")
    monkeypatch.setattr(video.sys, "frozen", True, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI")
    if original:
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", original)
    else:
        monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    assert video._tool_environment().get("LD_LIBRARY_PATH") == original
    assert os.environ["LD_LIBRARY_PATH"] == "/tmp/_MEI"


@pytest.mark.parametrize("quality, expected", [(0, "high"), (720, "middle"), (800, "middle"), (240, "low")])
def test_master_playlist_chooses_requested_resolution(quality, expected):
    lines = [
        "#EXTM3U",
        '#EXT-X-STREAM-INF:BANDWIDTH=700,CODECS="avc1,mp4a",RESOLUTION=1280x720', "middle/index.m3u8",
        "#EXT-X-STREAM-INF:BANDWIDTH=1000,RESOLUTION=1920x1080", "high/index.m3u8",
        "#EXT-X-STREAM-INF:BANDWIDTH=200,RESOLUTION=640x360", "low/index.m3u8",
        '#EXT-X-STREAM-INF:BANDWIDTH=100,CODECS="mp4a.40.2"', "audio.m3u8",
    ]
    assert video._variant(PLAYLIST, lines, quality) == (urljoin(PLAYLIST, f"{expected}/index.m3u8"),)


@pytest.mark.parametrize("sound, error", [
    ('#EXT-X-KEY:METHOD=AES-128,URI="restricted"', "加密"),
    ("#EXT-X-GAP", "完整分段"),
])
def test_split_audio_is_checked_before_fetching_any_segments(session, task, sound, error):
    session.files[PLAYLIST] = (
        '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="main",URI="sound.m3u8"\n'
        '#EXT-X-STREAM-INF:BANDWIDTH=1000,AUDIO="main"\npicture.m3u8'
    )
    session.files[urljoin(PLAYLIST, "picture.m3u8")] = VOD
    session.files[urljoin(PLAYLIST, "sound.m3u8")] = VOD.replace("second.ts", sound + "\nsecond.ts")
    path = download(task)
    assert error in task["failed_reason"]
    assert len(session.requests) == 3 and all(url.endswith("m3u8") for url, _ in session.requests)
    assert not list(path.parent.iterdir())


def test_missing_audio_group_does_not_silently_drop_sound():
    with pytest.raises(ValueError, match="音轨"):
        video._variant(PLAYLIST, ['#EXT-X-STREAM-INF:AUDIO="missing"', "picture.m3u8"], 0)


def test_adts_audio_checks_id3_and_last_frame_size():
    frame = bytes.fromhex("fff14c40013ffc") + bytes(2)
    track = b"ID3\x04\0\0\0\0\0\x04test" + frame * 2
    assert video._audio_format(BytesIO(track), 0) == "aac"
    with pytest.raises(ValueError, match="音轨"):
        video._audio_format(BytesIO(track[:-1]), 0)


@pytest.mark.parametrize("tag", [
    '#EXT-X-KEY:METHOD=AES-128,URI="secret"',
    '#EXT-X-KEY:METHOD=SAMPLE-AES,URI="secret"',
    '#EXT-X-SESSION-KEY:METHOD=SAMPLE-AES,URI="secret"',
])
def test_protected_playlist_fails_before_any_media_request(task, session, tag):
    session.files[PLAYLIST] = VOD.replace("first.ts", "first.ts\n" + tag)
    path = download(task)
    assert "官网播放" in task["failed_reason"]
    assert len(session.requests) == 1
    assert not list(path.parent.iterdir())


@pytest.mark.parametrize("source", [
    "file:///tmp/local.ts", "http://127.0.0.1/stream.ts", "//other.example/video.ts",
    "https://basic.smartedu.cn.example/part.ts", "https://user@basic.smartedu.cn/part.ts",
    "https://basic.smartedu.cn:9090/part.ts", "https://bad.example\\@basic.smartedu.cn/part.ts",
])
def test_untrusted_segments_never_reach_the_network(task, session, source):
    session.files[PLAYLIST] = VOD.replace("second.ts", source)
    path = download(task)
    assert "非平台地址" in task["failed_reason"]
    assert len(session.requests) == 1
    assert not list(path.parent.iterdir())


def test_rejects_offsite_redirect_before_following_it(task, session):
    redirect = Response()
    redirect.status_code = 302
    redirect.headers["Location"] = "https://example.org/other.m3u8"
    redirect.raw = BytesIO()
    session.files[PLAYLIST] = redirect
    download(task)
    assert "非平台地址" in task["failed_reason"]
    assert redirect.raw.closed
    assert len(session.requests) == 1


@pytest.mark.parametrize("data, message", [
    (VOD.replace("#EXT-X-ENDLIST", ""), "直播"),
    (VOD.replace("first.ts", "#EXT-X-GAP\nfirst.ts"), "完整分段"),
    (VOD.replace("first.ts", "#EXT-X-BYTERANGE:10\nfirst.ts"), "起始位置"),
    (VOD.replace("second.ts", ""), "不完整"),
    ('#EXTM3U\n#EXT-X-MAP:URI="file:///tmp/external"\n#EXT-X-ENDLIST', "非平台地址"),
    ("<html>login</html>", "网页"),
])
def test_refuses_incomplete_or_inaccessible_videos(task, session, data, message):
    session.files[PLAYLIST] = data
    path = download(task)
    assert message in task["failed_reason"]
    assert not list(path.parent.iterdir())


def test_limits_manifests_even_without_content_length(task, session, monkeypatch):
    monkeypatch.setattr(video, "_PLAYLIST_LIMIT", 12)
    response = Response()
    response.url, response.status_code, response.raw = PLAYLIST, 200, BytesIO(VOD.encode())
    session.files[PLAYLIST] = response
    download(task)
    assert "播放列表过大" in task["failed_reason"]


def test_playlist_content_type_can_accompany_storage_error_xml(task, session, monkeypatch):
    # 平台有时返回清单 MIME 类型，但实际正文是对象存储的错误 XML。
    monkeypatch.setattr(transfer.network, "_400_RETRY_DELAYS", ())
    response = Response()
    response.url, response.status_code = PLAYLIST, 400
    response.headers["Content-Type"] = "application/vnd.apple.mpegURL"
    response.raw = BytesIO(b"<Error><Code>InvalidArgument</Code></Error>")
    session.files[PLAYLIST] = response
    path = download(task)
    assert "400（InvalidArgument）" in task["failed_reason"]
    assert "过期" not in task["failed_reason"]
    assert len(session.requests) == 1
    assert not list(path.parent.iterdir())


def test_missing_ffmpeg_stops_before_downloading_segments(task, session, monkeypatch):
    monkeypatch.setattr(video, "find_ffmpeg", lambda: None)
    session.files[PLAYLIST] = VOD
    path = download(task)
    assert "FFmpeg" in task["failed_reason"]
    assert len(session.requests) == 1
    assert not list(path.parent.iterdir())


def unbounded_response(data, mime="application/octet-stream"):
    response = Response()
    response.status_code = 200
    response.raw = BytesIO(data)
    response.headers["Content-Type"] = mime
    return response


@pytest.fixture
def direct_task(task, session):
    task.update(stream="", download_url=urljoin(PLAYLIST, "lesson.mp4"))
    session.allow_redirects = True
    return task


@pytest.mark.parametrize("body", [
    b"temporarily unavailable", INIT, INIT + FRAGMENT[:-1], INIT + box(b"mdat", b""),
    INIT + FRAGMENT + b"\0\0\0\1mdat\0", INIT + FRAGMENT + box(b"moof", bytes(12)),
], ids=["text", "init-only", "truncated", "empty-media", "short-header", "missing-last-media"])
def test_direct_mp4_rejects_invalid_body_without_content_length(direct_task, session, body):
    session.files[direct_task["download_url"]] = unbounded_response(body)
    path = download(direct_task)
    assert "MP4" in direct_task["failed_reason"]
    assert not list(path.parent.iterdir())


@pytest.mark.parametrize("body", [
    INIT + b"\0\0\0\0mdatdata",
    box(b"free", b"") + INIT + b"\0\0\0\1mdat" + (20).to_bytes(8, "big") + b"data",
    box(b"mdat", b"data") + INIT,
], ids=["open-ended", "extended-size", "metadata-at-end"])
def test_direct_mp4_accepts_valid_box_sizes_without_ffmpeg_or_content_length(direct_task, session, monkeypatch, body):
    monkeypatch.setattr(video, "find_ffmpeg", lambda: None)
    session.files[direct_task["download_url"]] = unbounded_response(body, "text/plain")
    path = download(direct_task)
    assert not direct_task["failed_reason"]
    assert path.read_bytes() == body


def test_direct_video_uses_resource_format_even_when_renamed(direct_task, session):
    url = urljoin(PLAYLIST, "lesson.webm")
    direct_task.update(download_url=url, resource=ResourceInfo("视频", url, "webm", []))
    body = b"\x1a\x45\xdf\xa3webm"
    session.files[url] = unbounded_response(body)
    path = download(direct_task)
    assert not direct_task["failed_reason"]
    assert path.read_bytes() == body


@pytest.mark.parametrize("fragmented, body", [
    (False, TS_PACKET[:-1]), (False, b"?" * 188),
    (True, FRAGMENT[:-1]), (True, b"temporarily unavailable"), (True, INIT),
], ids=["short-ts", "bad-sync", "short-mp4", "text", "init-only"])
def test_bad_segment_without_content_length_stops_before_remux(task, session, monkeypatch, fragmented, body):
    monkeypatch.setattr(video, "find_ffmpeg", lambda: "unused")
    remux = Mock()
    monkeypatch.setattr(video, "_remux", remux)
    session.files[PLAYLIST] = VOD
    if fragmented:
        session.files[PLAYLIST] = VOD.replace("#EXTM3U", '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"')
        session.files[urljoin(PLAYLIST, "init.mp4")] = unbounded_response(INIT)
    session.files[urljoin(PLAYLIST, "first.ts")] = unbounded_response(FRAGMENT if fragmented else TS_PACKET)
    session.files[urljoin(PLAYLIST, "second.ts")] = unbounded_response(body)
    path = download(task)
    assert "不完整" in task["failed_reason"]
    assert task["segment_index"] == 1
    remux.assert_not_called()
    assert not list(path.parent.iterdir())


def test_truncated_remux_does_not_publish_mp4(task, session, monkeypatch):
    monkeypatch.setattr(video, "find_ffmpeg", lambda: "unused")

    def remux(executable, source, fragmented, output, state, checkpoint, audio_format):
        output.write_bytes(INIT + FRAGMENT[:-1])

    monkeypatch.setattr(video, "_remux", remux)
    session.files[PLAYLIST] = VOD
    session.files[urljoin(PLAYLIST, "first.ts")] = TS_PACKET
    session.files[urljoin(PLAYLIST, "second.ts")] = TS_PACKET
    path = download(task)
    assert "MP4" in task["failed_reason"]
    assert not list(path.parent.iterdir())


def test_segment_error_preserves_original_and_cleans_all_temporary_files(task, session, monkeypatch):
    monkeypatch.setattr(video, "find_ffmpeg", lambda: "unused")
    session.files[PLAYLIST] = VOD
    session.files[urljoin(PLAYLIST, "first.ts")] = TS_PACKET
    session.files[urljoin(PLAYLIST, "second.ts")] = '{"error":"not available"}'
    path = Path(task["save_path"])
    task["overwrite"] = True
    path.write_bytes(b"previous")
    download(task)
    assert "JSON" in task["failed_reason"]
    assert task["segment_index"] == 1
    assert path.read_bytes() == b"previous"
    assert list(path.parent.iterdir()) == [path]


def test_interrupted_segment_retries_only_that_segment(task, session, monkeypatch):
    monkeypatch.setattr(video, "find_ffmpeg", lambda: "unused")
    session.files[PLAYLIST] = VOD
    first, second = urljoin(PLAYLIST, "first.ts"), urljoin(PLAYLIST, "second.ts")
    session.files[first] = TS_PACKET
    second_packet = b"\x47\x40\x00\x11" + bytes(184)
    response = Response()
    response.url, response.status_code, response.raw = second, 200, BytesIO()

    def interrupted(chunk_size):
        yield b"partial"
        session.files[second] = second_packet
        raise ChunkedEncodingError("connection interrupted")

    def verify(executable, source, fragmented, output, state, checkpoint, audio_format):
        source.seek(0)
        assert source.read() == TS_PACKET + second_packet
        output.write_bytes(INIT + FRAGMENT)

    response.iter_content = interrupted
    session.files[second] = response
    monkeypatch.setattr(video, "_remux", verify)
    path = download(task)
    assert not task["failed_reason"]
    assert [url for url, _ in session.requests] == [PLAYLIST, first, second, second]
    assert task["downloaded_size"] == len(TS_PACKET + second_packet)
    assert list(path.parent.iterdir()) == [path]


def test_pause_during_remux_reuses_local_segments(task, session, monkeypatch):
    first, second = urljoin(PLAYLIST, "first.ts"), urljoin(PLAYLIST, "second.ts")
    session.files.update({PLAYLIST: VOD, first: TS_PACKET, second: TS_PACKET})
    monkeypatch.setattr(video, "find_ffmpeg", lambda: "ffmpeg")
    children = []

    def start(command, **kwargs):
        output = Path(kwargs["cwd"]) / command[-1]
        assert not output.exists()
        assert kwargs["stdin"].read() == TS_PACKET * 2
        child = Mock()
        child.__enter__ = Mock(return_value=child)
        child.__exit__ = Mock(return_value=False)
        if not children:
            output.write_bytes(b"partial")
            child.poll.return_value = None
            task["pause"].set()
            child.wait.side_effect = task["pause"].clear
        else:
            output.write_bytes(INIT + FRAGMENT)
            child.poll.return_value = child.returncode = 0
        children.append(child)
        return child

    monkeypatch.setattr(video.subprocess, "Popen", start)
    path = download(task)
    assert len(children) == 2 and not task["failed_reason"]
    children[0].kill.assert_called_once()
    children[1].kill.assert_not_called()
    assert [url for url, _ in session.requests] == [PLAYLIST, first, second]
    assert path.read_bytes() == INIT + FRAGMENT
    assert list(path.parent.iterdir()) == [path]


def test_cancel_during_remux_stops_child_and_cleans_files(task, session, monkeypatch):
    session.files[PLAYLIST] = VOD
    session.files[urljoin(PLAYLIST, "first.ts")] = TS_PACKET
    session.files[urljoin(PLAYLIST, "second.ts")] = TS_PACKET
    monkeypatch.setattr(video, "find_ffmpeg", lambda: "ffmpeg")
    child = Mock()
    child.poll.return_value = None

    def start(command, **kwargs):
        assert "pipe:0" in command and "copy" in command
        assert not any("https://" in part for part in command)
        task["cancel"].set()
        return child

    child.__enter__ = Mock(return_value=child)
    child.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(video.subprocess, "Popen", start)
    path = download(task)
    child.kill.assert_called_once()
    child.wait.assert_called_once()
    assert task["stopped"] and not task["failed_reason"]
    assert not list(path.parent.iterdir())


@pytest.mark.parametrize("extra", [[], ["-hls_segment_type", "fmp4"], ["-hls_flags", "single_file"]])
def test_real_ffmpeg_remux_preserves_video_and_silent_audio_tracks(task, session, extra):
    ffmpeg, ffprobe = video.find_ffmpeg(), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("需要本机 FFmpeg 和 FFprobe")
    encoders = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, timeout=10, check=True)
    if b"libx264 " not in encoders.stdout:
        pytest.skip("生成样片需要支持 libx264 的 FFmpeg")
    directory = Path(task["save_path"]).parent
    with tempfile.TemporaryDirectory(dir=directory) as source:
        # 生成 2.5 秒测试图案和静音 AAC 轨道，不访问远端媒体。
        subprocess.run([
            ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=10",
            "-f", "lavfi", "-i", "anullsrc=sample_rate=44100:channel_layout=stereo",
            "-t", "2.5", "-c:v", "libx264", "-preset", "ultrafast", "-g", "10", "-c:a", "aac",
            "-f", "hls", "-hls_time", "1", "-hls_playlist_type", "vod", *extra, "index.m3u8",
        ], cwd=source, check=True, timeout=30)
        session.files[PLAYLIST] = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=64000,RESOLUTION=96x64\nvideo/index.m3u8"
        for part in Path(source).iterdir():
            data = part.read_bytes()
            if part.suffix == ".m3u8":
                data = data.replace(b"#EXTM3U", b"#EXTM3U\n#EXT-X-KEY:METHOD=NONE")
            session.files[urljoin(PLAYLIST, "video/" + part.name)] = data
    output = download(task)
    assert not task["failed_reason"], task["error_details"]
    assert task["segment_count"] == task["segment_index"] == 3
    assert task["downloaded_size"] == task["total_size"] > 0
    assert list(directory.iterdir()) == [output]
    result = subprocess.run([
        ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_name,width,height",
        "-of", "json", str(output),
    ], capture_output=True, check=True, timeout=10)
    probe = json.loads(result.stdout)
    assert probe["streams"] == [{"codec_name": "h264", "width": 96, "height": 64}, {"codec_name": "aac"}]
    assert float(probe["format"]["duration"]) == pytest.approx(2.5, abs=0.1)
