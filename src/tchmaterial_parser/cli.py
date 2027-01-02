# -*- coding: utf-8 -*-
"""命令行入口。结果写入标准输出，进度和错误提示写入标准错误。"""

import argparse
from contextlib import contextmanager
from dataclasses import asdict
import getpass
import json
from pathlib import Path
import re
import signal
import sys
import threading
import time
from typing import NoReturn
import warnings

from . import __version__, api, cache, config, lessons, library, network, resolver
from .catalog import CATALOG_TYPES
from .download import media_tool, transfer
from .download.manager import DownloadQueue, download_summary, stop_tasks
from .download.paths import DownloadTarget, download_filename, plan_downloads
from .download.state import Status, task_state
from .models import ResourceInfo, format_bytes


class UsageError(ValueError):
    """命令行输入有误，调用者可以根据退出码区分输入和运行错误。"""


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs["allow_abbrev"] = False
        super().__init__(*args, **kwargs)
        self.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="以 JSON 输出结果")

    def error(self, message: str) -> NoReturn:
        # argparse 默认在错误提示中回显无法识别的参数，其中可能有误贴的登录凭据。
        raise UsageError(f"命令或参数有误，请运行 {self.prog} --help 查看用法。")


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = Parser(prog="tchmaterial", description="搜索、检查并批量下载国家中小学智慧教育平台资源")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, title="命令")
    search = commands.add_parser("search", help="搜索教材或课程所用教材")
    search.add_argument("query", metavar="关键词", nargs="+", help="多个关键词用空格分隔，须同时匹配")
    search.add_argument("--catalog", choices=CATALOG_TYPES, default="books", help="教材、学生自主学习或教师备课授课")
    search.add_argument("--year", metavar="年份", help="仅适用于 books，默认逐册取最新，all 包含历年")
    search.add_argument("--limit", type=int, default=20, help="最多显示的结果数，默认 20，0 表示全部")
    search.add_argument("--refresh", action="store_true", help="重新获取所选栏目的目录，失败时不回退到旧目录")
    chapters = commands.add_parser("chapters", help="列出课程教材的章节、课时与附件页面")
    chapters.add_argument("url", metavar="URL", help="学生自主学习或教师备课授课的选册链接")
    chapters.add_argument("--chapter", default="", metavar="关键词", help="按章节、课时或附件标题筛选")
    chapters.add_argument("--limit", type=int, default=0, help="最多显示的页面数，默认全部")
    chapters.add_argument("--refresh", action="store_true", help="请求平台重新验证本册章节，按标签选册时也刷新对应目录")
    inspect = commands.add_parser("inspect", help="检查页面提供的文件格式、画质和大小")
    inspect.add_argument("url", metavar="URL", help="平台资源页面或公开的 MP4、M3U8 链接")
    inspect.add_argument("--check-hls", action="store_true", help="使用本机登录状态检查播放清单和 FFmpeg，不请求视频分段")
    download = commands.add_parser("download", help="批量下载教材、课时和附件")
    download.add_argument("urls", metavar="URL", nargs="*", help="平台资源页面或公开视频链接，可一次传入多个")
    download.add_argument("--input", "-i", metavar="文件", help="每行一个链接的 UTF-8 文件，- 表示标准输入")
    download.add_argument("--output", "-o", metavar="目录", default=".", help="保存目录，默认当前工作目录")
    download.add_argument("--dry-run", action="store_true", help="只预览文件名与保存位置")
    download.add_argument("--existing", choices=("verify", "skip", "rename", "replace"), default="verify",
                          help="同名文件的处理方式，默认核对已有记录，仅 replace 允许覆盖")
    for sub in (inspect, download):
        sub.add_argument("--type", metavar="类型", help="扩展名或类型组，以逗号分隔，例如 pptx,video,pdf")
        sub.add_argument("--quality", type=int, default=0, metavar="高度",
                         help="选择页面提供的画质，例如 720，默认自动。公开视频直链按原链接处理")
        sub.add_argument("--chapter", default="", metavar="关键词", help="在课程选册链接内筛选章节或课时")
        sub.add_argument("--match", metavar="关键词", help="按附件标题、所属章节、用途或年度筛选，多个词用空格分隔")
        sub.add_argument("--no-audio", action="store_true", help="不额外获取教材的配套音频")
        sub.add_argument("--no-bookmarks", action="store_true", help="不添加 PDF 书签")
    media = commands.add_parser("media", help="查看或安装封装 HLS 视频所需的 FFmpeg")
    media.add_argument("action", choices=("status", "install"),
                       help="status 仅检查本机。install 在缺少 FFmpeg 时从 PyPI 下载并校验应用专用组件，不修改系统 PATH")
    storage = commands.add_parser("cache", help="查看或清除本机的目录和封面缓存")
    storage.add_argument("action", choices=("info", "clear"), help="clear 需要指定要清除的内容，保留下载记录和 FFmpeg")
    storage.add_argument("--covers", action="store_true", help="清除封面缩略图")
    storage.add_argument("--catalogs", action="store_true", help="清除三个栏目的目录，下次使用时需要联网")
    settings = commands.add_parser("config", help="查看、设置或清除本机登录凭据")
    settings.add_argument("action", choices=("status", "set", "clear"))
    settings.add_argument("--stdin", action="store_true", help="仅用于 set，从管道或重定向读取凭据")
    if not argv or (len(argv) == 1 and argv[0] in commands.choices):
        argv = [*argv, "--help"]
    return parser.parse_args(argv)


def _clean(text: str) -> str:
    # 资源标题和远端错误也可能包含终端控制符或 URL 参数。
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", network.redact_sensitive(text))


def _page(url: str) -> str:
    if network.is_public_video_url(url):
        return ""
    return _clean(network.page_link(url))


def _log(message: str) -> None:
    print(_clean(message), file=sys.stderr, flush=True)


def _emit(result: dict, as_json: bool) -> None:
    for warning in result.get("warnings", []):
        _log(f"提示　{warning}")
    for error in result.get("errors", []):
        _log(f"{error['message']}  {error.get('page', '')}".rstrip())
    if as_json:
        print(json.dumps(result, ensure_ascii=False))
        return
    if "message" in result:
        print(result["message"])
    if "items" in result:
        for item in result["items"]:
            title = " / ".join([*item["path"], item["title"]])
            if years := item.get("available_years"):
                title += "　可选年度 " + "、".join(map(str, years))
            print(title)
            print(item["url"])
        print(f"共 {result['total']} 项，列出 {len(result['items'])} 项。")
    labels = {"download": "将下载", "skip": "将跳过", "replace": "将覆盖", "completed": "已完成",
              "skipped": "已存在", "failed": "下载失败", "stopped": "已停止"}
    for item in result.get("files", []):
        status = labels.get(item.get("status"), item["role"] or "文件")
        details = [item["format"].upper()]
        if item["quality"]:
            details.append(f"{item['quality']}p")
        if item["stream"]:
            details.append(item["stream"].upper())
        if item["size"]:
            details.append(f"{item['size']:,} 字节")
        if item["note"]:
            details.append(item["note"])
        print(f"{status}  {item.get('path', item['filename'])}  {' · '.join(details)}")


def _cache(args: argparse.Namespace) -> dict:
    clear = args.action == "clear"
    if clear and not (args.catalogs or args.covers):
        raise UsageError("请用 --covers 或 --catalogs 指定要清除的缓存。")
    if not clear and (args.catalogs or args.covers):
        raise UsageError("只有 cache clear 可以指定 --covers 或 --catalogs。")
    path = _clean(str(cache.cache_dir().absolute()))
    result = {"command": "cache", "action": args.action, "path": path}
    lines = [f"缓存位置　{path}"]
    errors = []
    for group, label in (("catalogs", "目录"), ("covers", "封面")):
        if clear and not getattr(args, group):
            continue
        stats = cache.clear(group) if clear else cache.info(group)
        result[group] = asdict(stats)
        lines.append(f"{label}　{'已清除 ' if clear else ''}{stats.files} 个文件，{format_bytes(stats.bytes)}")
        if stats.failed or stats.skipped:
            errors.append({"message": f"{label}缓存跳过 {stats.skipped} 项，失败 {stats.failed} 项，请检查文件类型和权限。"})
    lines.append("以上仅包含目录和封面，不涉及下载文件、下载核对记录、FFmpeg 或登录信息。")
    result["message"] = "\n".join(lines)
    if errors:
        result["errors"] = errors
    return result


def _catalog(args: argparse.Namespace, notices: list[str]) -> dict:
    if args.limit < 0:
        raise UsageError("--limit 不能为负数。")
    editions = {}
    if args.command == "search":
        if args.year is not None and (args.catalog != "books" or not re.fullmatch(r"[1-9][0-9]{3}|all", args.year)):
            raise UsageError("--year 仅适用于教材，请输入四位年份或 all。")
        tree = library.load_catalog(args.catalog, refresh=args.refresh, warnings=notices)
        matches = library.search(tree, " ".join(args.query), args.year)
        kind = args.catalog
        if kind == "books" and args.year != "all":
            editions = library.book_editions(tree)
    else:
        lesson = lessons.resolve_lesson_link(args.url, refresh=args.refresh, warnings=notices)
        if not lesson:
            raise UsageError("请从 search --catalog national 或 search --catalog prepare 的结果中选择一册。")
        kind, material = lesson
        matches = library.search(lessons.fetch_lesson_tree(kind, material, revalidate=args.refresh), args.chapter)
    selected = matches[:args.limit] if args.limit else matches
    items = []
    for entry in selected:
        item: dict[str, object] = {
            "id": _clean(entry.key), "title": _clean(entry.title), "path": [_clean(p) for p in entry.path],
            "url": _page(entry.url), "kind": _clean(entry.kind), "year": entry.year,
        }
        if versions := editions.get(entry.key):
            item["available_years"] = list(dict.fromkeys(row.year for row in versions))
        items.append(item)
    return {"command": args.command, "catalog": kind, "total": len(matches), "items": items}


def _read_stdin() -> str:
    if sys.stdin is None:
        raise UsageError("没有可用的标准输入。")
    try:
        return sys.stdin.read().removeprefix("\ufeff")
    except (OSError, UnicodeError):
        raise UsageError("无法读取标准输入，请使用 UTF-8 文本。") from None


def _settings(args: argparse.Namespace) -> dict:
    if args.stdin and args.action != "set":
        raise UsageError("--stdin 只能用于 config set。")
    if args.action == "status":
        config.load_access_token(config.load_config())
        message = config.credentials_status()
    elif args.action == "clear":
        message = config.set_access_token("")
    else:
        if args.stdin:
            if sys.stdin is not None and sys.stdin.isatty():
                raise UsageError("请使用管道或重定向输入凭据，交互输入时请去掉 --stdin。")
            raw = _read_stdin()
        else:
            # getpass 在标准输入已重定向时也可能尝试打开控制终端，导致无人值守的脚本挂起。
            if sys.stdin is None or not sys.stdin.isatty():
                raise UsageError("非交互输入请使用 config set --stdin。")
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    raw = getpass.getpass("请粘贴登录凭据 JSON（输入内容不可见） ")
            except (getpass.GetPassWarning, EOFError):
                raise UsageError("无法安全读取输入，请在终端中重试或使用 config set --stdin。") from None
        if not raw.strip():
            raise UsageError("未输入凭据，已保留原设置。若需清除请使用 config clear。")
        try:
            message = config.set_access_token(raw.strip())
        except config.TokenInputError as error:
            raise UsageError(str(error)) from None
    return {"command": "config", "action": args.action, "message": message,
            "configured": bool(config.current_credentials().access_token)}


def _urls(args: argparse.Namespace) -> list[str]:
    urls = [args.url] if args.command == "inspect" else list(args.urls)
    if args.command == "download" and args.input is not None:
        try:
            text = _read_stdin() if args.input == "-" else Path(args.input).expanduser().read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            raise UsageError("无法读取链接文件，请检查文件路径和 UTF-8 编码。") from None
        urls.extend(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    urls = list(dict.fromkeys(url.strip() for url in urls if url.strip()))
    if not urls:
        raise UsageError("请提供至少一个资源页面或公开视频链接。")
    return urls


def _options(args: argparse.Namespace) -> resolver.Options:
    if args.quality < 0:
        raise UsageError("--quality 不能为负数。")
    if args.match is not None and not args.match.strip():
        raise UsageError("--match 不能为空。")
    try:
        formats = resolver.parse_formats(args.type or "")
    except ValueError:
        raise UsageError("--type 包含不支持的文件类型，请用逗号分隔，例如 pptx,video,pdf。") from None
    if args.type is not None and not formats:
        raise UsageError("--type 不能为空。")
    return resolver.Options(bookmarks=not args.no_bookmarks, include_audio=not args.no_audio, formats=formats,
                            quality=args.quality, chapter=args.chapter.strip())


def _file_info(resource: ResourceInfo) -> dict:
    # 仅输出原平台页面和可读元数据，绝不序列化签名直链、书签映射地址或线程状态。
    return {
        "title": _clean(resource.title),
        "filename": _clean(download_filename(resource)),
        "role": _clean(resource.role),
        "format": resource.file_format,
        "page": _page(resource.page_url),
        "year": resource.year,
        "size": resource.size,
        "stream": resource.stream,
        "quality": resource.quality,
        "qualities": list(resource.qualities),
        "note": _clean(resource.note),
    }


@contextmanager
def _interrupts(cancel: threading.Event):
    """让解析器和下载队列协作停止，避免 Ctrl+C 在发布文件时中断清理。"""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.signal(signal.SIGINT, lambda *_: cancel.set())
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


def _media(args: argparse.Namespace) -> dict:
    available = bool(media_tool.find_ffmpeg())
    package = media_tool.get_package()
    result = {"command": "media", "action": args.action, "available": available,
              "can_install": package is not None, "download_size": package.size if package else 0}
    if available:
        return {**result, "message": "已找到 FFmpeg，无需下载。"}
    if not package:
        message = "当前系统没有适配的组件，请自行安装 FFmpeg 并加入 PATH。"
        if args.action == "install":
            return {**result, "errors": [{"message": message}]}
        return {**result, "message": "未找到 FFmpeg。" + message}
    if args.action == "status":
        message = f"未找到 FFmpeg。可运行 tchmaterial media install 从 PyPI 下载组件（{format_bytes(package.size)}）。"
        return {**result, "message": message}

    cancel = threading.Event()
    last_progress = 0.0

    def progress(received: int, total: int) -> None:
        nonlocal last_progress
        now = time.monotonic()
        if received in (0, total) or now - last_progress >= 1:
            _log(f"正在从 PyPI 下载 FFmpeg　{format_bytes(received)} / {format_bytes(total)}")
            last_progress = now

    with _interrupts(cancel):
        try:
            media_tool.install_ffmpeg(cancel, progress)
        except KeyboardInterrupt:
            cancel.set()
        except media_tool.MediaToolError as error:
            if not cancel.is_set():
                return {**result, "errors": [{"message": _clean(str(error))}]}
    if cancel.is_set():
        return {**result, "cancelled": True}
    return {**result, "available": True, "message": "应用专用 FFmpeg 已安装并通过校验。"}


def _run_queue(targets: list[DownloadTarget], cancel: threading.Event, result: dict) -> None:
    queue = DownloadQueue()
    last = ""
    try:
        queue.start(targets)
        while queue.running and not cancel.is_set():
            summary = download_summary(queue.batch)
            if last != summary:
                _log(summary)
                last = summary
            queue.wait(0.2)
    except KeyboardInterrupt:
        cancel.set()
    finally:
        if queue.running:
            stop_tasks(queue.batch)
            queue.wait()
    for item, state in zip(result["files"], queue.batch):
        status = task_state(state)
        if not state["finished"]:
            status = Status.STOPPED if cancel.is_set() else Status.FAILED
        if status == Status.STOPPED:
            cancel.set()
        elif status == Status.FAILED:
            reason = state["failed_reason"] or "下载任务意外中断，请重试。"
            reason = _clean(reason.replace(state["download_url"], "资源链接"))
            item["error"] = reason
            result["errors"].append({"page": item["page"], "message": f"{item['filename']}  {reason}"})
        item.update(status=status.value, received=state["downloaded_size"], note=_clean(state["note"]))
    _log(download_summary(queue.batch))


def _check_playlists(files: list[ResourceInfo], result: dict, cancel: threading.Event) -> None:
    if not any(file.stream == "hls" for file in files):
        return
    config.load_access_token(config.load_config())
    for file, item in zip(files, result["files"]):
        if cancel.is_set():
            break
        if file.stream != "hls":
            continue
        try:
            check = transfer.check_playlist(file, cancel)
        except transfer.DownloadStopped:
            cancel.set()
            break
        item["playlist"] = {"segments": check.segments, "ffmpeg": check.ffmpeg, "error": _clean(check.error)}
        if check.error:
            result["errors"].append({"page": item["page"], "message": f"{item['filename']}  {_clean(check.error)}"})
        else:
            item["note"] = " ".join(filter(None, (item["note"], check.message)))


def _download(args: argparse.Namespace, files: list[ResourceInfo], output: Path, cancel: threading.Event,
              result: dict) -> None:
    """试运行展示规划动作；实际执行后用每项的最终结果更新同一份清单。"""
    result["dry_run"] = args.dry_run
    if not cancel.is_set():
        targets = plan_downloads(files, str(output), existing=args.existing)
        for item, target in zip(result["files"], targets):
            item.update(path=_clean(target.path), status=target.action)
        if targets and not args.dry_run and not cancel.is_set():
            config.load_access_token(config.load_config())
            if not cancel.is_set():
                _run_queue(targets, cancel, result)
    if cancel.is_set():
        # 解析或路径规划时按下 Ctrl+C，已列出的文件尚未进入下载队列。
        for item in result["files"]:
            if "received" not in item:
                item.update(status="stopped", received=0)


def _resolve(args: argparse.Namespace) -> dict:
    options, urls = _options(args), _urls(args)
    output = Path(args.output).expanduser().absolute() if args.command == "download" else None
    if output is not None and output.exists() and not output.is_dir():
        raise UsageError("--output 必须是一个目录。")
    cancel = threading.Event()
    last_progress = 0.0

    def progress(current: int, total: int) -> None:
        nonlocal last_progress
        now = time.monotonic()
        if current == total or now - last_progress >= 1:
            _log(f"已解析 {current}/{total} 个页面")
            last_progress = now

    with _interrupts(cancel):
        resolution = resolver.resolve_many(urls, options, cancel=cancel, progress=progress)
        if args.match:
            matches = resolver.file_matcher(args.match)
            resolution.files = [file for file in resolution.files if matches(file)]
        result = {
            "command": args.command, "files": [_file_info(file) for file in resolution.files],
            "warnings": [_clean(warning) for warning in resolution.warnings],
            "errors": [{"page": _page(url), "message": _clean(message)} for url, message in resolution.errors.items()],
        }
        if options.quality and any(network.is_public_video_url(file.page_url) for file in resolution.files):
            result["warnings"].append("公开视频直链按原链接处理。--quality 仅用于选择资源页面提供的画质。")
        if resolution.cancelled:
            cancel.set()
        if output is not None:
            _download(args, resolution.files, output, cancel, result)
        elif args.check_hls and not cancel.is_set():
            _check_playlists(resolution.files, result, cancel)
        result["cancelled"] = cancel.is_set()
        if not result["cancelled"] and not result["files"] and not result["errors"]:
            result["errors"].append({"message": "没有符合条件的资源。"})
        return result


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        # Windows 管道默认可能使用本地代码页，保持 JSON、输入文件和管道统一使用 UTF-8。
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure") and not stream.isatty():
                stream.reconfigure(encoding="utf-8", errors="strict" if stream is sys.stdin else "backslashreplace")
        argv = sys.argv[1:]
    as_json = "--json" in argv
    notices: list[str] = []
    try:
        try:
            args = _parse_args(argv)
        except SystemExit as exit_signal:  # --help 与 --version 已由 argparse 输出
            return int(exit_signal.code or 0)
        if args.command in ("search", "chapters"):
            result = _catalog(args, notices)
        elif args.command == "cache":
            result = _cache(args)
        elif args.command == "media":
            result = _media(args)
        elif args.command == "config":
            result = _settings(args)
        else:
            result = _resolve(args)
        code = 130 if result.get("cancelled") else 1 if result.get("errors") else 0
    except KeyboardInterrupt:
        result, code = {"cancelled": True}, 130
    except Exception as error:
        result = {"errors": [{"message": _clean(api.explain_error(error))}]}
        code = 2 if isinstance(error, UsageError) else 1
    if notices:
        result["warnings"] = [_clean(message) for message in notices]
    try:
        if code == 130:
            _log("已停止 FFmpeg 安装。" if result.get("command") == "media" else "已停止，已完成的文件仍保留。")
        _emit(result, as_json)
    except BrokenPipeError:
        return 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
