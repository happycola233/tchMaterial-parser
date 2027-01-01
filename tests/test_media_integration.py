"""离线验收从下载队列到 MP4 解码的完整流程。仅替换 HTTP，媒体工具为可选依赖。"""

from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess

import pytest
from requests import Response

from src.tchmaterial_parser.download import transfer, video
from src.tchmaterial_parser.download.manager import DownloadQueue, stop_tasks, task_status
from src.tchmaterial_parser.download.paths import allocate_download_paths
from src.tchmaterial_parser.models import ResourceInfo


BASE = "https://r1-ndr-private.ykt.cbern.com.cn/lesson/"


def _run(*args, cwd):
    return subprocess.run(args, cwd=cwd, check=True, stdout=subprocess.PIPE, timeout=30).stdout


@pytest.fixture
def media(tmp_path, monkeypatch):
    ffmpeg, ffprobe = video.find_ffmpeg(), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("需要本机 FFmpeg 和 FFprobe")
    encoders = _run(ffmpeg, "-hide_banner", "-encoders", cwd=tmp_path)
    if b"libx264 " not in encoders or b" aac " not in encoders:
        pytest.skip("生成样片需要 FFmpeg 支持 libx264 和 AAC 编码")
    monkeypatch.setenv("TCHMATERIAL_CACHE_DIR", str(tmp_path / "cache"))
    source = tmp_path / "source"
    source.mkdir()
    # 24 帧、静音单声道，每三帧一个关键帧，便于精确验证第六个分段出错的情况。
    _run(
        ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=12",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", "2",
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "3", "-sc_threshold", "0",
        "-c:a", "aac", "lesson.mp4", cwd=source,
    )
    return ffmpeg, ffprobe, source


def _serve(media, monkeypatch, kind, rejected=None, text_error=None):
    ffmpeg, _, source = media
    if kind.startswith("split-"):
        audio = kind.removeprefix("split-")
        _run(
            ffmpeg, "-nostdin", "-v", "error", "-i", "lesson.mp4", "-map", "0:v:0", "-c", "copy",
            "-f", "hls", "-hls_time", "0.25", "-hls_playlist_type", "vod", "picture.m3u8", cwd=source,
        )
        if audio == "aac":
            _run(ffmpeg, "-nostdin", "-v", "error", "-i", "lesson.mp4", "-map", "0:a:0", "-c", "copy",
                 "-f", "adts", "audio.aac", cwd=source)
            (source / "audio.m3u8").write_text("#EXTM3U\n#EXTINF:2,\naudio.aac\n#EXT-X-ENDLIST\n", "utf-8")
        else:
            _run(
                ffmpeg, "-nostdin", "-v", "error", "-i", "lesson.mp4", "-map", "0:a:0", "-c", "copy",
                "-f", "hls", "-hls_time", "0.5", "-hls_segment_type", audio, "-hls_playlist_type", "vod",
                "audio.m3u8", cwd=source,
            )
        (source / "index.m3u8").write_text(
            '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="main",NAME="other",URI="other.m3u8"\n'
            '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="main",NAME="normal",DEFAULT=YES,URI="audio.m3u8"\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=80000,RESOLUTION=96x64,AUDIO="main"\npicture.m3u8\n', "utf-8",
        )
    elif kind != "mp4":
        _run(
            ffmpeg, "-nostdin", "-v", "error", "-i", "lesson.mp4", "-c", "copy",
            "-f", "hls", "-hls_time", "0.25", "-hls_playlist_type", "vod",
            "-hls_segment_type", kind, "index.m3u8", cwd=source,
        )
    files = {BASE + path.name: path.read_bytes() for path in source.iterdir()}
    requests = []

    def get(url, **kwargs):
        requests.append(url)
        response = Response()
        response.url = url
        if url == rejected:
            response.status_code = 400
            data = b"<Error><Code>InvalidArgument</Code></Error>"
        elif url == text_error:
            response.status_code = 200
            response.headers["Content-Type"] = "text/plain"
            data = b"temporarily unavailable"
        else:
            response.status_code = 200
            data = files[url]
        if kind != "fmp4":
            response.headers["Content-Length"] = str(len(data))
        response.raw = BytesIO(data)
        return response

    monkeypatch.setattr(transfer.session, "get", get)
    url = BASE + ("lesson.mp4" if kind == "mp4" else "index.m3u8")
    resource = ResourceInfo("图样 第一课时", url, "mp4", [], resource_id="lesson", quality=64,
                            stream="" if kind == "mp4" else "hls")
    return resource, requests


def _download(resource, tmp_path):
    directory = str(tmp_path / "output")
    path, = allocate_download_paths([resource], directory)
    queue = DownloadQueue()
    queue.start([(resource, path)])
    queue.wait(30)
    if queue.running:
        stop_tasks(queue.batch)
        queue.wait()
        pytest.fail("媒体下载队列未及时结束")
    state, = queue.batch
    assert state["finished"]
    return state, Path(path)


@pytest.mark.parametrize("kind", ["mp4", "mpegts", "fmp4", "split-mpegts", "split-fmp4", "split-aac"])
def test_media_queue_preserves_frames_and_silent_audio(media, tmp_path, monkeypatch, kind):
    ffmpeg, ffprobe, source = media
    resource, requests = _serve(media, monkeypatch, kind)
    state, output = _download(resource, tmp_path)
    assert task_status(state) == "已完成", state["error_details"]
    assert list(output.parent.iterdir()) == [output]
    assert state["downloaded_size"] == state["total_size"] > 0
    if kind == "mp4":
        assert requests == [resource.url]
        assert output.read_bytes() == (source / "lesson.mp4").read_bytes()
    elif kind.startswith("split-"):
        assert requests[:3] == [BASE + f"{name}.m3u8" for name in ("index", "picture", "audio")]
        assert BASE + "other.m3u8" not in requests
        assert state["segment_count"] == state["segment_index"] > 8
        assert state["downloaded_size"] == sum((source / url.removeprefix(BASE)).stat().st_size for url in requests[3:])
    else:
        assert state["segment_count"] == state["segment_index"] == 8
        assert BASE + "lesson.mp4" not in requests

    probe = json.loads(_run(
        ffprobe, "-v", "error", "-count_frames", "-show_entries",
        "format=duration:stream=codec_name,width,height,channels,nb_read_frames",
        "-of", "json", str(output), cwd=tmp_path,
    ))
    assert float(probe["format"]["duration"]) == pytest.approx(2, abs=0.08)
    picture, sound = probe["streams"]
    assert picture["codec_name"] == "h264" and (picture["width"], picture["height"]) == (96, 64)
    assert int(picture["nb_read_frames"]) == 24
    assert sound["codec_name"] == "aac" and sound["channels"] == 1
    # 完整解码，检测只写入容器头、丢帧或音轨数据损坏等情况。
    audio = _run(
        ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", str(output),
        "-map", "0:v:0", "-pix_fmt", "gray", "-f", "rawvideo", "frames.gray",
        "-map", "0:a:0", "-ar", "48000", "-f", "s16le", "pipe:1", cwd=tmp_path,
    )
    frames = (tmp_path / "frames.gray").read_bytes()
    assert len(frames) == 24 * 96 * 64
    assert frames[:96 * 64] != frames[-96 * 64:]
    assert len(audio) / (48000 * 2) == pytest.approx(2, abs=0.08)
    assert not any(audio)


def test_sixth_segment_rejected_preserves_progress_and_cleans_files(media, tmp_path, monkeypatch):
    rejected = BASE + "index5.ts"
    resource, requests = _serve(media, monkeypatch, "mpegts", rejected)
    state, output = _download(resource, tmp_path)
    assert task_status(state) == "下载失败"
    assert "400（InvalidArgument）" in state["failed_reason"]
    assert "第 6/8 段失败" in state["failed_reason"]
    assert (state["segment_index"], state["segment_count"]) == (5, 8)
    previous = [f"index{i}.ts" for i in range(5)]
    assert state["downloaded_size"] == sum((media[2] / name).stat().st_size for name in previous)
    assert requests == [resource.url, *(BASE + name for name in previous), rejected, rejected, rejected]
    assert not list(output.parent.iterdir())


@pytest.mark.parametrize("kind, filename", [("mp4", "lesson.mp4"), ("fmp4", "index5.m4s")])
def test_http_200_text_error_never_publishes_a_partial_video(media, tmp_path, monkeypatch, kind, filename):
    resource, requests = _serve(media, monkeypatch, kind, text_error=BASE + filename)
    state, output = _download(resource, tmp_path)
    assert task_status(state) == "下载失败"
    assert "MP4" in state["failed_reason"]
    assert requests[-1] == BASE + filename
    assert state["segment_index"] == (0 if kind == "mp4" else 5)
    assert not list(output.parent.iterdir())
