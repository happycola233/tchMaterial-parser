import io
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
from unittest.mock import Mock
import warnings

import pytest
from requests import Response, Timeout

from src.tchmaterial_parser import catalog, cli, config
from src.tchmaterial_parser.download import media_tool, transfer
from src.tchmaterial_parser.download.manager import create_download_state
from src.tchmaterial_parser.models import Resolution, ResourceInfo


ROOT = Path(__file__).resolve().parents[1]
BOOK = "https://basic.smartedu.cn/tchMaterial/detail?contentId=book"
COURSE = "https://basic.smartedu.cn/syncClassroom/prepare?teachingmaterialId=course"
LESSON = "https://basic.smartedu.cn/syncClassroom/prepare/detail?resourceId=slides"
VIDEO = "https://v1.ykt.cbern.com.cn/example/recording.m3u8"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    # 不读取用户凭据或目录缓存，不访问真实平台。
    for name, value in (("access_token", None), ("mac_key", None), ("token_diff", 0),
                        ("_persisted", False), ("_invalid_stored", False)):
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(config, "load_config", Mock(return_value={}))
    monkeypatch.setattr(config, "save_config", Mock())
    monkeypatch.setattr(cli.network.session, "get", Mock(side_effect=AssertionError("不应访问网络")))
    return tmp_path


def run_json(capsys, *args, code=0):
    returned = cli.main([*args, "--json"])
    out, err = capsys.readouterr()
    assert returned == code, (out, err)
    return json.loads(out), err


def test_cache_info_and_explicit_clear_do_not_touch_other_data(capsys, isolated):
    root = isolated / "cache"
    info, err = run_json(capsys, "cache", "info")
    assert info["path"] == str(root) and not root.exists() and not err
    assert info["catalogs"]["files"] == info["covers"]["bytes"] == 0
    (root / "covers").mkdir(parents=True)
    thumb = root / "covers" / ("a" * 64 + ".png")
    thumb.write_bytes(b"image")
    book = root / "catalog-books-v1.json"
    book.write_bytes(b"{}")
    index = root / "downloads.sqlite3"
    index.write_bytes(b"history")
    for args in (("clear",), ("info", "--covers"), ("clear", "--cover")):
        result, err = run_json(capsys, "cache", *args, code=2)
        assert result["errors"] and err and thumb.exists() and book.exists()
    assert cli.main(["cache", "info"]) == 0
    text = capsys.readouterr().out
    assert "目录" in text and "封面" in text and str(root) in text
    result, err = run_json(capsys, "cache", "clear", "--covers")
    assert result["covers"]["bytes"] == 5 and "catalogs" not in result and not err
    assert book.exists() and not thumb.exists()
    result, err = run_json(capsys, "cache", "clear", "--covers", "--catalogs")
    assert result["catalogs"]["files"] == 1 and not result["covers"]["files"]
    assert not book.exists() and index.read_bytes() == b"history"
    config.load_config.assert_not_called()
    config.save_config.assert_not_called()
    cli.network.session.get.assert_not_called()


def test_partial_cleanup_reports_only_removed_files(monkeypatch, capsys, isolated):
    root = isolated / "cache"
    root.mkdir()
    for kind in ("books", "national"):
        (root / f"catalog-{kind}-v1.json").write_bytes(b"old")
    original = Path.unlink

    def unlink(path):
        if path.name == "catalog-books-v1.json":
            raise PermissionError()
        original(path)

    monkeypatch.setattr(Path, "unlink", unlink)
    result, err = run_json(capsys, "cache", "clear", "--catalogs", code=1)
    assert result["catalogs"] == {"files": 1, "bytes": 3, "skipped": 0, "failed": 1}
    assert "失败 1 项" in err and (root / "catalog-books-v1.json").exists()


def test_search_warns_on_stale_fallback_or_write_failure_and_explicit_refresh_fails(monkeypatch, capsys):
    def book(name):
        return {name: {"display_name": name, "id": name, "resource_type_code": "assets_document"}}

    fetch = Mock(return_value=book("old"))
    monkeypatch.setattr(catalog.ResourceHelper, "fetch_book_list", fetch)
    catalog.ResourceHelper().refresh("books")
    path = catalog.cache_dir() / "catalog-books-v1.json"
    os.utime(path, (1_750_000_000, 1_750_000_000))
    fetch.side_effect = Timeout()
    data, err = run_json(capsys, "search", "old")
    assert data["items"][0]["id"] == "old"
    assert "2025" in err and "超时" in err and data["warnings"][0] in err
    data, err = run_json(capsys, "search", "old", "--refresh", code=1)
    assert "items" not in data and "超时" in err and "warnings" not in data
    fetch.side_effect = None
    fetch.return_value = book("new")
    monkeypatch.setattr(Path, "replace", Mock(side_effect=PermissionError()))
    data, err = run_json(capsys, "search", "new", "--refresh")
    assert "未能保存" in err and data["warnings"][0] in err and data["items"][0]["id"] == "new"
    assert catalog.ResourceHelper().read_cache("books") == book("old")


@pytest.fixture
def media(monkeypatch):
    monkeypatch.setattr(media_tool, "find_ffmpeg", Mock(return_value=None))
    monkeypatch.setattr(media_tool, "get_package", Mock(return_value=Mock(size=2097152)))
    monkeypatch.setattr(media_tool, "install_ffmpeg", Mock(side_effect=AssertionError("不应自动安装")))
    monkeypatch.setattr(media_tool.requests, "Session", Mock(side_effect=AssertionError("不应访问网络")))
    yield media_tool
    media_tool.requests.Session.assert_not_called()
    config.load_config.assert_not_called()
    config.save_config.assert_not_called()


def test_media_status_is_local_and_install_never_replaces_working_ffmpeg(media, capsys, isolated):
    assert cli.main(["--json", "media", "status"]) == 0
    out, err = capsys.readouterr()
    status = json.loads(out)
    assert not err and not status["available"] and status["can_install"]
    assert status["command"] == "media" and status["action"] == "status"
    assert status["download_size"] == 2097152 and "tchmaterial media install" in status["message"]
    media.find_ffmpeg.return_value = str(isolated / "private-path" / "ffmpeg")
    for action in ("status", "install"):
        data, err = run_json(capsys, "media", action)
        assert data["available"] and "private-path" not in str(data) + err
    assert not (isolated / "cache").exists()
    media.install_ffmpeg.assert_not_called()


def test_media_unavailable_system_reports_status_but_install_fails(media, capsys):
    media.get_package.return_value = None
    data, _ = run_json(capsys, "media", "status")
    assert not data["available"] and not data["can_install"] and data["download_size"] == 0
    data, err = run_json(capsys, "media", "install", code=1)
    assert "PATH" in data["errors"][0]["message"] and "PATH" in err
    media.install_ffmpeg.assert_not_called()


def test_media_install_separates_progress_from_json_and_reports_errors(media, capsys):
    def install(cancel, progress):
        assert not cancel.is_set()
        progress(0, 2097152)
        progress(2097152, 2097152)
        return "private-path/ffmpeg"

    media.install_ffmpeg.side_effect = install
    data, err = run_json(capsys, "media", "install")
    assert data["action"] == "install" and data["available"] and "校验" in data["message"]
    assert "2.0 MB" in err and "private-path" not in str(data) + err
    media.install_ffmpeg.assert_called_once()
    media.install_ffmpeg.side_effect = media.MediaToolError("组件校验失败，请重试。")
    data, err = run_json(capsys, "media", "install", code=1)
    assert not data["available"] and "校验失败" in data["errors"][0]["message"] and "校验失败" in err


@pytest.mark.parametrize("keyboard", [False, True])
def test_media_install_interrupt_stops_and_restores_signal(media, capsys, keyboard):
    previous = signal.getsignal(signal.SIGINT)

    def install(cancel, progress):
        if keyboard:
            raise KeyboardInterrupt
        signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
        assert cancel.is_set()
        raise media.MediaToolError("已取消 FFmpeg 安装。")

    media.install_ffmpeg.side_effect = install
    data, err = run_json(capsys, "media", "install", code=130)
    assert data["cancelled"] and not data.get("errors") and "已停止 FFmpeg" in err
    assert signal.getsignal(signal.SIGINT) == previous


def test_media_help_and_invalid_usage_do_not_request_installation(media, capsys):
    assert cli.main(["media", "install", "--help"]) == 0
    assert "PyPI" in capsys.readouterr().out
    for args in (["media"], ["media", "auto"], ["media", "install", "--bad-option"]):
        run_json(capsys, *args, code=2)
    media.find_ffmpeg.assert_not_called()
    media.install_ffmpeg.assert_not_called()


def test_title_filter_can_address_one_attachment_in_a_large_lesson(monkeypatch, capsys, isolated):
    files = [
        ResourceInfo(title, f"https://example.invalid/{i}.pptx", "pptx", [], role="教学课件", year=2026)
        for i, title in enumerate(("第13课 观察编码", "第14课 编码也能动起来", "第15课 观察图形"))
    ]
    resolve = Mock(side_effect=lambda *a, **kw: Resolution(files=files.copy()))
    monkeypatch.setattr(cli.resolver, "resolve_many", resolve)
    inspected, _ = run_json(capsys, "inspect", COURSE, "--match", "教学课件 2026 第14课 编码")
    assert [item["title"] for item in inspected["files"]] == [files[1].title]
    plan, _ = run_json(capsys, "download", COURSE, "--match", "第14课 编码", "-o", str(isolated), "--dry-run")
    assert [item["title"] for item in plan["files"]] == [files[1].title]
    empty, _ = run_json(capsys, "download", COURSE, "--match", "第99课", "-o", str(isolated), code=1)
    assert not empty["files"] and empty["errors"]
    run_json(capsys, "download", COURSE, "--match", "   ", code=2)
    assert resolve.call_count == 3
    config.load_config.assert_not_called()


def test_check_hls_is_explicit_and_skips_other_files(capsys, monkeypatch):
    stream = ResourceInfo("视频", VIDEO, "mp4", [], stream="hls")
    doc = ResourceInfo("课件", "https://example.invalid/page.pdf", "pdf", [])
    monkeypatch.setattr(cli.resolver, "resolve_many", lambda *args, **kwargs: Resolution(files=[doc, stream]))
    check = Mock(return_value=transfer.PlaylistCheck(37, True))
    monkeypatch.setattr(transfer, "check_playlist", check)
    run_json(capsys, "inspect", LESSON)
    run_json(capsys, "inspect", LESSON, "--check-hls", "--match", "课件")
    check.assert_not_called()
    config.load_config.assert_not_called()
    data, _ = run_json(capsys, "inspect", LESSON, "--check-hls")
    config.load_config.assert_called_once()
    assert "playlist" not in data["files"][0]
    assert data["files"][1]["playlist"] == {"segments": 37, "ffmpeg": True, "error": ""}
    assert "未请求视频分段" in data["files"][1]["note"]
    check.assert_called_once()
    assert check.call_args.args[0] is stream
    check.return_value = transfer.PlaylistCheck(0, False, "播放列表不可用")
    data, _ = run_json(capsys, "inspect", LESSON, "--check-hls", code=1)
    assert data["files"][1]["playlist"]["error"] == "播放列表不可用" and data["errors"]
    check.side_effect = transfer.DownloadStopped
    data, _ = run_json(capsys, "inspect", LESSON, "--check-hls", code=130)
    assert data["cancelled"]


@pytest.mark.parametrize("args", [
    [], ["search"], ["chapters"], ["inspect"], ["download"], ["media"], ["config"],
])
def test_command_without_arguments_shows_help(capsys, args):
    assert cli.main([*args, "--help"]) == 0
    help_text, err = capsys.readouterr()
    assert help_text and not err
    assert cli.main(args) == 0
    assert capsys.readouterr() == (help_text, "")


@pytest.mark.parametrize("args", [["unknown"], ["--unknown"], ["search", "--limit", "5"], ["--json", "search"]])
def test_invalid_or_incomplete_commands_do_not_show_help(capsys, args):
    assert cli.main(args) == 2
    out, err = capsys.readouterr()
    assert err
    if "--json" in args:
        assert json.loads(out)["errors"]
    else:
        assert not out


def test_console_version_does_not_load_gui_or_pdf_libraries():
    code = (
        "import runpy, sys\n"
        "sys.modules['tkinter'] = None\n"
        "sys.modules['sv_ttk'] = None\n"
        "sys.modules['PIL'] = None\n"
        "sys.modules['pypdf'] = None\n"
        "sys.path.insert(0, 'src')\n"
        "from tchmaterial_parser import __version__\n"
        "print(__version__)\n"
        "sys.argv = ['src/cli.py', '--version']\n"
        "runpy.run_path('src/cli.py', run_name='__main__')\n"
    )
    result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, capture_output=True,
                            text=True, encoding="utf-8", check=True, timeout=20)
    version, output = result.stdout.strip().splitlines()
    assert version and output == f"tchmaterial {version}"
    assert not result.stderr


def test_console_json_from_utf8_pipe_does_not_echo_public_video(isolated):
    # 模拟 Windows 上本地代码页不是 UTF-8 的管道，直接调用实际控制台入口。
    result = subprocess.run(
        [sys.executable, "-B", "src/cli.py", "--json", "download", "-i", "-", "--quality", "720",
         "--dry-run", "-o", str(isolated)],
        cwd=ROOT, input=f"\ufeff# 视频\n{VIDEO}\n".encode(), capture_output=True, timeout=20,
        env={**os.environ, "PYTHONIOENCODING": "ascii"},
    )
    assert result.returncode == 0, result.stderr.decode()
    data = json.loads(result.stdout.decode())
    assert data["warnings"] and "--quality" in result.stderr.decode()
    assert VIDEO.encode() not in result.stdout + result.stderr
    assert data["files"][0]["page"] == "" and data["files"][0]["stream"] == "hls"
    assert data["files"][0]["filename"] == "recording.mp4"


def test_search_accepts_quoted_and_separate_keywords(monkeypatch, capsys):
    tree = {
        "chinese": {"display_name": "语文", "children": {
            "unified": {"display_name": "统编版", "children": {
                "upper": {"display_name": "必修 上册"},
                "lower": {"display_name": "必修 下册"},
                "reader": {"display_name": "读本"},
            }},
            "other": {"display_name": "其他版本 必修 上册"},
        }},
        "history": {"display_name": "历史 统编版 必修 上册"},
    }
    monkeypatch.setattr(cli.library, "load_catalog", Mock(return_value=tree))
    quoted, _ = run_json(capsys, "search", "语文 统编版 必修")
    separate, _ = run_json(capsys, "search", "语文", "统编版", "必修")
    mixed, _ = run_json(capsys, "search", "语文", "统编版 必修")
    assert separate == mixed == quoted
    assert [item["id"] for item in separate["items"]] == ["upper", "lower"]


def test_search_filters_by_year_and_reports_untruncated_count(monkeypatch, capsys):
    books = {
        f"book{year}": {"id": f"book{year}", "display_name": f"七年级上册 {year}", "year": year,
                        "edition_key": ["same-edition"]} for year in (2025, 2026)
    }
    catalog = Mock(return_value={"subject": {"display_name": "英语", "children": books}})
    monkeypatch.setattr(cli.library, "load_catalog", catalog)
    result, err = run_json(capsys, "search", "英语 七年级", "--refresh")
    catalog.assert_called_once_with("books", refresh=True, warnings=[])
    assert result["total"] == 1 and result["items"][0]["year"] == 2026
    assert result["items"][0]["available_years"] == [2026, 2025]
    assert "contentId=book2026" in result["items"][0]["url"]
    assert not err
    result, _ = run_json(capsys, "search", "七年级", "--year", "all", "--limit", "1")
    assert result["total"] == 2 and len(result["items"]) == 1
    assert "available_years" not in result["items"][0]
    result, _ = run_json(capsys, "search", "七年级", "--year", "2025")
    assert result["items"][0]["year"] == 2025
    books["undated"] = {"id": "undated", "display_name": "七年级读本"}
    result, _ = run_json(capsys, "search", "七年级", "--limit", "0")
    assert [item["year"] for item in result["items"]] == [2026, None]
    result, _ = run_json(capsys, "search", "七年级", "--year", "2024")
    assert result["total"] == 0 and result["items"] == []
    config.load_config.assert_not_called()


def test_chapters_lists_the_full_path_and_reusable_lesson_link(monkeypatch, capsys):
    fetch = Mock(return_value={"chapter": {"display_name": "第一单元", "children": {
        "lesson": {"display_name": "第 2 课时", "children": {
            "slides": {"id": "slides", "display_name": "课件", "url": LESSON},
        }},
    }}})
    monkeypatch.setattr(cli.lessons, "fetch_lesson_tree", fetch)
    result, _ = run_json(capsys, "chapters", COURSE)
    fetch.assert_called_once_with("prepare", "course", revalidate=False)
    assert result["items"][0]["path"] == ["第一单元", "第 2 课时"]
    assert result["items"][0]["url"] == LESSON
    refreshed, _ = run_json(capsys, "chapters", COURSE, "--refresh")
    fetch.assert_called_with("prepare", "course", revalidate=True)
    assert refreshed == result
    result, _ = run_json(capsys, "chapters", COURSE, "--chapter", "第一单元 课件", "--limit", "1")
    assert result["total"] == 1
    empty, _ = run_json(capsys, "chapters", COURSE, "--chapter", "第二单元")
    assert not empty["items"]
    assert cli.main(["chapters", COURSE]) == 0
    assert "第一单元 / 第 2 课时 / 课件" in capsys.readouterr().out


def pdf_response():
    response = Response()
    response.status_code, response.raw = 200, io.BytesIO(b"%PDF-1.4\n%%EOF")
    return response, []


@pytest.mark.parametrize("kind", ["national", "prepare"])
def test_search_chapters_and_download_one_item(isolated, monkeypatch, capsys, kind):
    # 两课时共享同一课程 ID。教师目录按独立附件选，学生目录按 classHourId 选。
    monkeypatch.setattr(catalog.ResourceHelper, "_tags", Mock(return_value={
        "english": {"display_name": "英语", "children": {}},
    }))
    monkeypatch.setattr(catalog, "catalog_rows", Mock(return_value=[
        {"id": "course", "title": "七年级", "tag_list": [{"tag_id": "english"}]},
    ]))
    lessons = [
        {
            "id": f"paper{i}", "title": f"讲义{i}", "resource_type_code": "learning_task",
            "ti_items": [{
                "ti_is_source_file": True, "ti_format": "pdf", "ti_storage": f"https://example.invalid/{i}.pdf",
            }],
        }
        for i in (1, 2)
    ]
    course = {
        "id": "unit", "title": "语法", "resource_type_code": f"{kind}_lesson", "chapter_ids": ["chapter"],
        "relations": {"paper": lessons},
        "resource_structure": {"relations": [
            {"id": f"hour_{i}", "title": f"课时{i}", "res_ref": [f"$.relations.paper[{i - 1}]"]} for i in (1, 2)
        ]},
    }
    monkeypatch.setattr(cli.lessons, "public_json", Mock(return_value=[{"id": "chapter", "title": "第一单元"}]))
    monkeypatch.setattr(cli.lessons, "catalog_rows", Mock(return_value=[course]))
    detail = Mock(return_value=lessons[1] if kind == "prepare" else course)
    monkeypatch.setattr(cli.api, "_json", detail)
    fetch = Mock(return_value=pdf_response())
    monkeypatch.setattr(transfer, "request_download", fetch)

    found, _ = run_json(capsys, "search", "英语 七年级", "--catalog", kind)
    chapters, _ = run_json(capsys, "chapters", found["items"][0]["url"])
    assert chapters["total"] == 2
    page = chapters["items"][1]["url"]
    assert "classHourId=hour_2" in page
    checked, _ = run_json(capsys, "inspect", page)
    assert [file["title"] for file in checked["files"]] == ["讲义2"]
    config.load_config.assert_not_called()
    saved, _ = run_json(capsys, "download", page, "--output", str(isolated))
    assert len(saved["files"]) == 1 and saved["files"][0]["status"] == "completed"
    assert saved["files"][0]["page"] == page
    assert Path(saved["files"][0]["path"]).read_bytes().startswith(b"%PDF")
    assert fetch.call_count == 1 and fetch.call_args.args[0] == "https://example.invalid/2.pdf"
    assert detail.call_args.args[0].endswith("/paper2.json" if kind == "prepare" else "/unit.json")


@pytest.mark.parametrize("args", [
    [], ["download"], ["chapters", BOOK], ["download", BOOK, "--type", "unsupported"],
    ["download", BOOK, "--type", ","], ["download", BOOK, "--quality", "-1"], ["search", "数学", "--limit", "-2"],
    ["search", "数学", "--year", "20"], ["config", "status", "--stdin"], ["config", "set", "--token", "bad-value"],
    ["search", "数学", "--catalog", "national", "--year", "all"],
    ["search", "数学", "--catalog", "prepare", "--year", "2025"],
    ["inspect", "  "], ["download", BOOK, "--type", "bad-value"],
])
def test_usage_errors_return_code_two_without_network_access(capsys, args):
    result, err = run_json(capsys, *args, code=2)
    assert result["errors"] and err
    assert "bad-value" not in err + str(result)
    cli.network.session.get.assert_not_called()
    config.save_config.assert_not_called()


def test_inspect_does_not_print_direct_links_or_secrets(monkeypatch, capsys):
    secret = secrets.token_hex(12)
    file = ResourceInfo("视频", f"https://example.invalid/private?signature={secret}", "mp4", [],
                        stream="hls", quality=720, qualities=(1080, 720), page_url=f"{BOOK}&accessToken={secret}",
                        mapping_url=f"https://example.invalid/outline?sig={secret}")
    result = Resolution(files=[file], warnings=[f"Authorization: Bearer {secret}"])
    monkeypatch.setattr(cli.resolver, "resolve_many", Mock(return_value=result))
    assert cli.main(["--json", "inspect", BOOK]) == 0
    out, err = capsys.readouterr()
    item = json.loads(out)["files"][0]
    assert item["quality"] == 720 and item["qualities"] == [1080, 720]
    assert "example.invalid" not in out + err and secret not in out + err
    assert "已隐藏" in err


@pytest.mark.parametrize("stdin", [True, False])
def test_dry_run_combines_utf8_input_in_order_and_passes_filters(isolated, monkeypatch, capsys, stdin):
    text = f"\ufeff# 资源链接\n{BOOK}\n\n  {COURSE}  \n{BOOK}\n"
    if stdin:
        source = "-"
        monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    else:
        path = isolated / "links.txt"
        path.write_text(text, encoding="utf-8")
        source = str(path)
    output = isolated / "教学资料"
    resource = ResourceInfo("课件", "https://example.invalid/item", "pptx", [], relative_dir=("第一单元",))
    resolve = Mock(return_value=Resolution(files=[resource]))
    monkeypatch.setattr(cli.resolver, "resolve_many", resolve)
    result, _ = run_json(
        capsys, "download", LESSON, "--input", source, "--dry-run", "--output", str(output),
        "--type", "pptx,video,pdf", "--chapter", "第 1 课", "--quality", "720", "--no-audio", "--no-bookmarks",
    )
    urls, options = resolve.call_args.args
    assert urls == [LESSON, BOOK, COURSE]
    assert options.chapter == "第 1 课" and options.quality == 720
    assert {"mp4", "pptx", "pdf"} <= options.formats
    assert not options.include_audio and not options.bookmarks
    assert Path(result["files"][0]["path"]) == output / "第一单元" / "课件.pptx"
    assert result["files"][0]["status"] == "download" and not output.exists()
    config.load_config.assert_not_called()


@pytest.mark.parametrize(("policy", "status", "name"), [
    ("verify", "download", "教材 (2).pdf"), ("skip", "skip", "教材.pdf"),
    ("rename", "download", "教材 (2).pdf"), ("replace", "replace", "教材.pdf"),
])
def test_existing_file_plan_leaves_unverified_files_intact(isolated, monkeypatch, capsys, policy, status, name):
    file = ResourceInfo("教材", "https://example.invalid/test", "pdf", [], resource_id="book")
    monkeypatch.setattr(cli.resolver, "resolve_many", Mock(return_value=Resolution(files=[file])))
    existing = isolated / "教材.pdf"
    existing.write_bytes(b"original")
    result, _ = run_json(capsys, "download", BOOK, "--dry-run", "--output", str(isolated), "--existing", policy)
    assert Path(result["files"][0]["path"]).name == name
    assert result["files"][0]["status"] == status
    assert existing.read_bytes() == b"original"


@pytest.mark.parametrize("policy", ["verify", "rename", "replace", "skip"])
def test_file_appearing_after_plan_respects_requested_policy(isolated, monkeypatch, capsys, policy):
    file = ResourceInfo("教材", "https://example.invalid/test", "pdf", [], resource_id="book")
    monkeypatch.setattr(cli.resolver, "resolve_many", Mock(return_value=Resolution(files=[file])))
    target = isolated / "教材.pdf"

    def create_file():
        target.write_bytes(b"another file")
        return {}

    config.load_config.side_effect = create_file
    request = Mock()
    monkeypatch.setattr(transfer, "request_download", request)
    skip = policy == "skip"
    result, _ = run_json(capsys, "download", BOOK, "-o", str(isolated), "--existing", policy, code=0 if skip else 1)
    assert result["files"][0]["status"] == ("skipped" if skip else "failed")
    assert target.read_bytes() == b"another file"
    request.assert_not_called()


def test_static_video_plan_keeps_unrelated_existing_recording(isolated, capsys):
    existing = isolated / "recording.mp4"
    existing.write_bytes(b"own file")
    args = ["download", VIDEO, "--dry-run", "-o", str(isolated)]
    result, _ = run_json(capsys, *args)
    assert result["files"][0]["status"] == "download"
    assert Path(result["files"][0]["path"]).name == "recording (2).mp4"
    result, _ = run_json(capsys, *args, "--existing", "skip")
    assert result["files"][0]["status"] == "skip" and existing.read_bytes() == b"own file"
    config.load_config.assert_not_called()


def test_download_routes_through_shared_resolver_queue_and_verified_skip(isolated, monkeypatch, capsys):
    detail = {"id": "book", "title": "英语 七年级", "ti_items": [{
        "ti_is_source_file": True, "ti_format": "pdf", "ti_storage": "https://example.invalid/book.pdf",
    }]}
    monkeypatch.setattr(cli.api, "_json", Mock(return_value=detail))
    fetch = Mock(return_value=pdf_response())
    monkeypatch.setattr(transfer, "request_download", fetch)
    args = ["download", BOOK, "--no-audio", "--output", str(isolated)]
    result, err = run_json(capsys, *args)
    assert result["files"][0]["status"] == "completed"
    assert "已解析" in err and "已完成" in err
    assert (isolated / "英语 七年级.pdf").read_bytes() == b"%PDF-1.4\n%%EOF"
    repeated, _ = run_json(capsys, *args)
    assert repeated["files"][0]["status"] == "skipped"
    fetch.assert_called_once()


def test_partial_failure_keeps_successes_and_returns_nonzero(isolated, monkeypatch, capsys):
    file = ResourceInfo("课件", "https://example.invalid/item", "pptx", [])
    resource = Resolution(files=[file], errors={BOOK: "未找到教材"})
    monkeypatch.setattr(cli.resolver, "resolve_many", Mock(return_value=resource))
    result, err = run_json(capsys, "download", BOOK, LESSON, "-o", str(isolated), "--dry-run", code=1)
    assert len(result["files"]) == len(result["errors"]) == 1
    assert "未找到教材" in err


def test_repeating_after_partial_failure_skips_successes_and_retries_failed_files(isolated, monkeypatch, capsys):
    files = [
        ResourceInfo(f"讲义{i}", f"https://example.invalid/{i}", "pdf", [], resource_id=str(i), page_url=page)
        for i, page in enumerate((BOOK, LESSON))
    ]
    monkeypatch.setattr(cli.resolver, "resolve_many", Mock(return_value=Resolution(files=files)))
    attempts = []

    def fetch(url, *args):
        attempts.append(url)
        if url == files[1].url and attempts.count(url) == 1:
            raise RuntimeError(f"获取 {url} 时失败")
        return pdf_response()

    monkeypatch.setattr(transfer, "request_download", fetch)
    args = ["download", BOOK, LESSON, "-o", str(isolated)]
    first, err = run_json(capsys, *args, code=1)
    assert [item["status"] for item in first["files"]] == ["completed", "failed"]
    assert first["errors"][0]["page"] == LESSON
    assert files[1].url not in str(first) + err
    assert not Path(first["files"][1]["path"]).exists() and not list(isolated.glob("*.tmp"))
    again, _ = run_json(capsys, *args)
    assert [item["status"] for item in again["files"]] == ["skipped", "completed"]
    assert again["files"][0]["received"] == 0 and not again["errors"]
    assert attempts.count(files[0].url) == 1 and attempts.count(files[1].url) == 2


def test_worker_exit_without_completing_item_never_reports_success(isolated, monkeypatch, capsys):
    file = ResourceInfo("附件", "https://example.invalid/file", "pdf", [], page_url=LESSON)
    monkeypatch.setattr(cli.resolver, "resolve_many", Mock(return_value=Resolution(files=[file])))
    queue = Mock(running=False, batch=[create_download_state(file.url, str(isolated / "附件.pdf"))])
    monkeypatch.setattr(cli, "DownloadQueue", Mock(return_value=queue))
    result, _ = run_json(capsys, "download", LESSON, "-o", str(isolated), code=1)
    assert result["files"][0]["status"] == "failed" and result["errors"][0]["page"] == LESSON


@pytest.mark.parametrize("stage", ["parse", "plan"])
def test_interrupt_before_queue_marks_pending_files_stopped(isolated, monkeypatch, capsys, stage):
    file = ResourceInfo("课件", "https://example.invalid/item", "pptx", [])
    result = Resolution(files=[file], cancelled=stage == "parse")
    monkeypatch.setattr(cli.resolver, "resolve_many", Mock(return_value=result))

    def plan(*args, **kwargs):
        signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
        return [cli.DownloadTarget(file, str(isolated / "课件.pptx"), "verify")]

    monkeypatch.setattr(cli, "plan_downloads", plan)
    monkeypatch.setattr(cli, "DownloadQueue", Mock())
    data, _ = run_json(capsys, "download", LESSON, "-o", str(isolated), code=130)
    assert data["cancelled"] and not data["dry_run"]
    assert data["files"][0]["status"] == "stopped" and data["files"][0]["received"] == 0
    cli.DownloadQueue.assert_not_called()
    config.load_config.assert_not_called()


def test_interrupt_cancels_tasks_waits_for_cleanup_and_restores_handler(isolated, monkeypatch, capsys):
    previous = signal.getsignal(signal.SIGINT)
    file = ResourceInfo("课件", "https://example.invalid/item", "pptx", [])
    monkeypatch.setattr(cli.resolver, "resolve_many", Mock(return_value=Resolution(files=[file])))

    class Queue:
        running = True

        def start(self, targets):
            self.batch = [create_download_state(file.url, targets[0].path)]

        def wait(self, timeout=None):
            if timeout:
                signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
            else:
                assert self.batch[0]["cancel"].is_set()
                self.batch[0].update(finished=True, stopped=True)
                self.running = False

    monkeypatch.setattr(cli, "DownloadQueue", Queue)
    result, err = run_json(capsys, "download", LESSON, "-o", str(isolated), code=130)
    assert result["cancelled"] and "已停止" in err
    assert result["files"][0]["status"] == "stopped"
    assert signal.getsignal(signal.SIGINT) == previous


@pytest.mark.parametrize("use_stdin", [True, False])
def test_config_set_status_clear_never_print_secrets(monkeypatch, capsys, use_stdin):
    token, key = secrets.token_hex(16), secrets.token_hex(16)
    raw = json.dumps({"access_token": token, "mac_key": key, "diff": 0})
    if use_stdin:
        monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    else:
        monkeypatch.setattr(sys, "stdin", Mock(isatty=lambda: True))
        monkeypatch.setattr(cli.getpass, "getpass", lambda _: raw)
    args = ["config", "set", "--stdin"] if use_stdin else ["config", "set"]
    saved, err = run_json(capsys, *args)
    assert saved["configured"] and token not in str(saved) + err and key not in str(saved) + err
    config.load_config.return_value = config.save_config.call_args.kwargs
    status, err = run_json(capsys, "config", "status")
    assert status["configured"] and token not in str(status) + err and key not in str(status) + err
    cleared, _ = run_json(capsys, "config", "clear")
    assert not cleared["configured"]
    assert config.save_config.call_args.kwargs["access_token"] == ""


def test_config_set_refuses_blank_or_echoed_input(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    run_json(capsys, "config", "set", "--stdin", code=2)

    def echo(prompt):
        warnings.warn("echo enabled", cli.getpass.GetPassWarning)

    monkeypatch.setattr(sys, "stdin", Mock(isatty=lambda: True))
    monkeypatch.setattr(cli.getpass, "getpass", echo)
    run_json(capsys, "config", "set", code=2)
    config.save_config.assert_not_called()


def test_config_set_without_stdin_flag_never_prompts_in_a_pipe(monkeypatch, capsys):
    pipe = io.StringIO("unexpected-input")
    monkeypatch.setattr(sys, "stdin", pipe)
    monkeypatch.setattr(cli.getpass, "getpass", Mock())
    result, err = run_json(capsys, "config", "set", code=2)
    assert "--stdin" in err and "unexpected-input" not in str(result) + err
    assert pipe.tell() == 0
    cli.getpass.getpass.assert_not_called()
    config.save_config.assert_not_called()


@pytest.mark.parametrize("args", [("download", "-i", "-"), ("config", "set", "--stdin")])
def test_invalid_utf8_pipe_is_a_usage_error(monkeypatch, capsys, args):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"\xff"), encoding="utf-8"))
    result, err = run_json(capsys, *args, code=2)
    assert "UTF-8" in err and result["errors"]
    config.save_config.assert_not_called()
    config.load_config.assert_not_called()
