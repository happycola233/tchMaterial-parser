from datetime import datetime
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import os
import tempfile
import threading
import time
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
from pypdf import PdfReader, PdfWriter, apply_configuration
from requests import HTTPError

from src.tchmaterial_parser.api import ResourceInfo
from src.tchmaterial_parser.download import manager, paths, transfer
from src.tchmaterial_parser.download.manager import DownloadQueue, create_download_state, stop_tasks, task_status
from src.tchmaterial_parser import api, config
from src.tchmaterial_parser.ui.download_manager import task_details, task_group, task_progress


PDF_BYTES = b"%PDF-1.4\n%%EOF"


@pytest.fixture
def downloads(monkeypatch):
    root = Path(__file__).resolve().parents[1] / ".tmp"
    root.mkdir(exist_ok=True)
    jobs = DownloadQueue()

    def finish():
        jobs.wait(5)
        assert not jobs.running

    with tempfile.TemporaryDirectory(dir=root) as directory:
        yield Path(directory), jobs, finish
        stop_tasks(jobs.batch)
        finish()


def transfer_one(jobs, url, path, chapters=None):
    state = create_download_state(url, path)
    jobs.history.append(state)
    transfer.download_file(url, path, chapters, state)


class Response:
    ok = True
    status_code = 200

    def __init__(self, headers=None, chunks=None):
        self.headers = headers or {}
        self.chunks = chunks if chunks is not None else [PDF_BYTES]
        self.closed = False

    def iter_content(self, **kwargs):
        yield from self.chunks

    def close(self):
        self.closed = True


def resource(name="book"):
    return ResourceInfo(name, f"https://example.com/{name}.pdf", "pdf", [])


@pytest.mark.parametrize("change", ["replace", "edit", "remove", "unchanged"])
def test_confirmed_file_is_checked_again_at_publish(downloads, monkeypatch, change):
    directory, jobs, finish = downloads
    target = directory / "book.pdf"
    target.write_bytes(b"original")
    plan = paths.plan_downloads([resource()], str(directory), existing="replace")

    def request(*args):
        if change == "replace":
            before = target.stat()
            target.rename(directory / "previous.pdf")
            target.write_bytes(b"new data")
            # 新文件即使大小、时间与原文件相同，也不在原来的覆盖授权内。
            os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        elif change == "edit":
            target.write_bytes(b"edited in place")
        elif change == "remove":
            target.unlink()
        return Response(), []

    monkeypatch.setattr(transfer, "request_download", request)
    state, = jobs.start(plan)
    finish()
    if change == "unchanged":
        assert task_status(state) == "已完成"
        assert target.read_bytes() == PDF_BYTES
    else:
        assert task_status(state) == "下载失败"
        assert "已变化" in state["failed_reason"]
        if change == "remove":
            assert not target.exists()
        else:
            assert target.read_bytes() == (b"new data" if change == "replace" else b"edited in place")
    assert not list(directory.glob("*.tmp"))


@pytest.mark.parametrize("policy", ["verify", "replace"])
def test_changed_file_before_queue_start_is_neither_skipped_nor_overwritten(downloads, monkeypatch, policy):
    directory, jobs, finish = downloads
    monkeypatch.setenv("TCHMATERIAL_CACHE_DIR", str(directory / "cache"))
    file = resource()._replace(resource_id="id")
    target = directory / "book.pdf"
    target.write_bytes(b"original")
    paths.remember_download(file, str(target))
    plan = paths.plan_downloads([file], str(directory), existing=policy)
    target.write_bytes(b"changed after planning")
    request = Mock()
    monkeypatch.setattr(transfer, "request_download", request)
    state, = jobs.start(plan)
    finish()
    request.assert_not_called()
    assert not state["skipped"] and task_status(state) == "下载失败"
    assert target.read_bytes() == b"changed after planning"


def test_original_file_is_replaced_while_another_task_is_downloading(downloads, monkeypatch):
    directory, jobs, finish = downloads
    monkeypatch.setattr(jobs, "_CONCURRENT", 1)
    target = directory / "book.pdf"
    target.write_bytes(b"original")
    plan = paths.plan_downloads([resource("first"), resource()], str(directory), existing="replace")
    entered, release = threading.Event(), threading.Event()

    def download(*args):
        entered.set()
        assert release.wait(5)
        return Response(), []

    request = Mock(side_effect=download)
    monkeypatch.setattr(transfer, "request_download", request)
    first, queued = jobs.start(plan)
    try:
        assert entered.wait(3) and task_status(queued) == "排队中"
        target.rename(directory / "original.pdf")
        target.write_bytes(b"later file")
    finally:
        release.set()
        finish()
    request.assert_called_once()
    assert task_status(first) == "已完成" and task_status(queued) == "下载失败"
    assert target.read_bytes() == b"later file"
    assert not list(directory.glob("*.tmp"))


def office_package(part, data=b"<main/>"):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as package:
        package.writestr("[Content_Types].xml", b"<Types/>")
        package.writestr(part, data)
    return buffer.getvalue()


@pytest.mark.parametrize("kind, part", [
    ("pptx", "ppt/presentation.xml"), ("docx", "word/document.xml"), ("xlsx", "xl/workbook.xml"),
])
def test_office_download_checks_the_matching_directory_entry_without_extraction(downloads, monkeypatch, kind, part):
    directory, jobs, finish = downloads
    body = office_package(part)
    response = Response(chunks=[body])
    monkeypatch.setattr(transfer, "request_download", lambda *args: (response, []))
    monkeypatch.setattr(ZipFile, "open", Mock(side_effect=AssertionError("校验不应读取压缩包正文")))
    target = directory / f"文档.{kind}"
    jobs.start([(ResourceInfo("文档", "https://example.invalid/file", kind, []), str(target))])
    finish()
    assert task_status(jobs.batch[0]) == "已完成"
    assert target.read_bytes() == body
    assert list(directory.iterdir()) == [target]


@pytest.mark.parametrize("kind, body", [
    ("pptx", b"temporarily unavailable"), ("pptx", office_package("word/document.xml")),
    ("docx", office_package("word/document.xml", b"")), ("xlsx", office_package("xl/workbook.xml")[:-10]),
    ("pdf", b"service busy"), ("pdf", b"missing header\n%%EOF"), ("pdf", b"%PDF-1.7\ntruncated"),
    ("pdf", PDF_BYTES + b"\n1 0 obj\nunfinished update"),
], ids=["text", "wrong-office-type", "empty-main", "truncated-zip", "plain-pdf", "no-header", "no-eof", "incomplete-update"])
def test_invalid_document_keeps_original_even_when_renamed(downloads, monkeypatch, kind, body):
    directory, jobs, finish = downloads
    response = Response({"Content-Type": "application/octet-stream"}, [body])
    monkeypatch.setattr(transfer, "request_download", lambda *args: (response, []))
    target = directory / "另存为.bin"
    target.write_bytes(b"original")
    jobs.start([(ResourceInfo("文档", "https://example.invalid/file", kind, []), str(target))],
               replace=frozenset([str(target)]))
    finish()
    assert task_status(jobs.batch[0]) == "下载失败"
    assert kind.upper() in jobs.batch[0]["failed_reason"]
    assert target.read_bytes() == b"original"
    assert list(directory.iterdir()) == [target]


@pytest.mark.parametrize("kind", ["ppt", "doc", "xls"])
def test_legacy_documents_do_not_require_zip_entries(downloads, monkeypatch, kind):
    directory, jobs, finish = downloads
    body = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    monkeypatch.setattr(transfer, "request_download", lambda *args: (Response(chunks=[body]), []))
    target = directory / f"旧格式.{kind}"
    jobs.start([(ResourceInfo("文档", "https://example.invalid/file", kind, []), str(target))])
    finish()
    assert task_status(jobs.batch[0]) == "已完成"
    assert target.read_bytes() == body


@pytest.mark.parametrize("headers", [{}, {"Content-Length": "invalid"}, {"Content-Length": "-1"}, {"Content-Length": "99", "Content-Encoding": "gzip"}])
def test_unknown_or_compressed_lengths_do_not_fake_failure(downloads, monkeypatch, headers):
    directory, jobs, _ = downloads
    response = Response(headers)
    monkeypatch.setattr(transfer, "request_download", lambda *args, **kwargs: (response, []))
    path = directory / "book.pdf"
    transfer_one(jobs, "https://example.com/book.pdf", str(path))
    state = jobs.history[0]
    assert task_status(state) == "已完成"
    assert task_progress(state) == "100%"
    assert state["total_size"] == 0
    assert path.read_bytes() == PDF_BYTES
    assert response.closed


def test_incomplete_transfer_preserves_progress_but_cleans_temp(downloads, monkeypatch):
    directory, jobs, _ = downloads
    path = directory / "book.pdf"
    monkeypatch.setattr(transfer, "request_download", lambda *args: (Response({"Content-Length": "6"}, [b"%PD"]), []))
    transfer_one(jobs, "https://example.com/book.pdf", str(path))
    state = jobs.history[0]
    assert task_status(state) == "下载失败"
    assert task_group(state) == "attention"
    assert task_progress(state) == "50.0%"
    assert state["downloaded_size"] == 3
    assert not list(directory.iterdir())


def test_started_at_is_per_download_attempt_not_per_request(tmp_path, monkeypatch):
    first = datetime(2026, 12, 31, 23, 59, 40)
    retry = datetime(2027, 1, 1, 0, 1, 5)
    clock = Mock()
    clock.now.side_effect = [first, retry]
    monkeypatch.setattr(transfer, "datetime", clock)
    monkeypatch.setattr(transfer, "_RESUME_RETRY_DELAYS", (0,))
    request = Mock(side_effect=[transfer.DownloadConnectionError("断线"), (Response(chunks=[]), []), (Response(), [])])
    monkeypatch.setattr(transfer, "request_download", request)
    existing = tmp_path / "existing.pdf"
    existing.write_bytes(PDF_BYTES)
    jobs = DownloadQueue()
    jobs.start([(resource(), str(tmp_path / "book.pdf")), (resource("existing"), str(existing))])
    jobs.wait(5)
    failed, skipped = jobs.history
    assert failed["failed_reason"] and failed["started_at"] == first
    assert skipped["skipped"] and skipped["started_at"] is None
    assert "开始时间" not in task_details(skipped)
    assert request.call_count == 2 and clock.now.call_count == 1

    # 手动重试在排队时清除上次的时刻，首次连接后显示新时刻。
    with monkeypatch.context() as pending:
        pending.setattr(jobs, "_run", Mock())
        jobs.retry([failed])
        assert task_status(failed) == "排队中" and failed["started_at"] is None
    jobs._run([failed])
    jobs.wait(5)
    assert task_status(failed) == "已完成" and failed["started_at"] == retry
    assert "开始时间：2027-01-01 00:01:05" in task_details(failed)
    assert jobs.history == [failed, skipped]


def test_retry_updates_same_record_and_keeps_other_batch_history(downloads, monkeypatch):
    directory, jobs, finish = downloads
    monkeypatch.setattr(transfer, "request_download", lambda *args: (Response({"Content-Length": "6"}, [b"%PD"]), []))
    jobs.start([(resource(), str(directory / "book.pdf"))])
    finish()
    failed = jobs.history[0]
    monkeypatch.setattr(transfer, "request_download", lambda *args: (Response(), []))
    jobs.start([(resource("other"), str(directory / "other.pdf"))])
    finish()
    jobs.retry([failed])
    finish()
    assert len(jobs.history) == 2
    assert jobs.history[0] is failed
    assert failed["attempt"] == 2
    assert not failed["failed_reason"]
    assert (directory / "book.pdf").read_bytes() == PDF_BYTES


def test_retry_does_not_overwrite_file_created_since_failure(downloads, monkeypatch):
    directory, jobs, _ = downloads
    path = directory / "book.pdf"
    path.write_bytes(b"keep me")
    state = create_download_state(resource().url, str(path))
    state.update(finished=True, failed_reason="timeout")
    jobs.history.append(state)
    request = Mock()
    monkeypatch.setattr(transfer, "request_download", request)
    jobs.retry([state])
    request.assert_not_called()
    assert "已有文件" in state["failed_reason"]
    assert path.read_bytes() == b"keep me"


def test_retry_reserves_each_destination_once_across_history(downloads, monkeypatch):
    directory, jobs, finish = downloads
    for _ in range(2):
        state = create_download_state(resource().url, str(directory / "book.pdf"))
        state.update(finished=True, failed_reason="timeout")
        jobs.history.append(state)
    request = Mock(return_value=(Response(), []))
    monkeypatch.setattr(transfer, "request_download", request)
    jobs.retry(jobs.history)
    finish()
    request.assert_called_once()
    assert task_status(jobs.history[0]) == "已完成"
    assert "另一条任务" in jobs.history[1]["failed_reason"]


def test_existing_temp_belongs_to_another_download(downloads, monkeypatch):
    directory, jobs, _ = downloads
    path = directory / "book.pdf"
    temporary = directory / "book.pdf.tmp"
    temporary.write_bytes(b"another process")
    monkeypatch.setattr(transfer, "request_download", lambda *args: (Response(), []))
    transfer_one(jobs, resource().url, str(path))
    assert temporary.read_bytes() == b"another process"
    assert jobs.history[0]["failed_reason"]


def test_stopping_after_last_chunk_does_not_publish_file(downloads, monkeypatch):
    directory, jobs, _ = downloads
    path = directory / "book.pdf"
    state = create_download_state(resource().url, str(path))

    def chunks():
        yield b"abc"
        state["cancel"].set()

    response = Response({"Content-Length": "3"}, chunks())
    monkeypatch.setattr(transfer, "request_download", lambda *args: (response, []))
    transfer.download_file(resource().url, str(path), None, state)
    assert task_status(state) == "已停止"
    assert not list(directory.iterdir())
    assert response.closed


def test_timeout_after_stop_is_reported_as_stopped(downloads, monkeypatch):
    directory, jobs, _ = downloads
    state = create_download_state(resource().url, str(directory / "book.pdf"))

    def request(*args, **kwargs):
        state["cancel"].set()
        raise TimeoutError("server did not respond")

    monkeypatch.setattr(transfer, "request_download", request)
    transfer.download_file(resource().url, state["save_path"], None, state)
    assert task_status(state) == "已停止"
    assert not state["failed_reason"]


def test_stop_one_queued_task_allows_other_tasks_to_finish(downloads, monkeypatch):
    directory, jobs, finish = downloads
    release = threading.Event()
    entered = threading.Barrier(4)
    requested = []

    def request(url, *args):
        requested.append(url)
        if len(requested) <= 3:
            entered.wait(timeout=3)
            release.wait(timeout=3)
        return Response(), []

    monkeypatch.setattr(transfer, "request_download", request)
    targets = [(resource(str(i)), str(directory / f"{i}.pdf")) for i in range(5)]
    jobs.start(targets)
    entered.wait(timeout=3)
    try:
        assert task_status(jobs.history[4]) == "排队中"
        assert all(state["started_at"] is not None for state in jobs.history[:3])
        assert jobs.history[4]["started_at"] is None
        stop_tasks([jobs.history[4]])
        # 所有行暂时 finished 也不能在旧批次回调抵达前启动另一批。
        jobs.retry(jobs.history)
    finally:
        release.set()
    finish()
    assert targets[4][0].url not in requested
    assert task_status(jobs.history[4]) == "已停止"
    assert jobs.history[4]["started_at"] is None
    assert len(list(directory.iterdir())) == 4


def test_bookmark_failure_is_not_reported_as_success(downloads, monkeypatch):
    directory, jobs, _ = downloads
    monkeypatch.setattr(transfer, "request_download", lambda *args: (Response(), []))
    monkeypatch.setattr(transfer, "add_bookmarks", Mock(side_effect=ValueError("invalid PDF")))
    transfer_one(jobs, resource().url, str(directory / "book.pdf"), [{"title": "chapter"}])
    assert "invalid PDF" in jobs.history[0]["failed_reason"]
    assert not list(directory.iterdir())


def test_real_pdf_bookmarks_are_written_before_completion(downloads, monkeypatch):
    directory, jobs, _ = downloads
    buffer = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=400)
    writer.write(buffer)
    response = Response(chunks=[buffer.getvalue()])
    monkeypatch.setattr(transfer, "request_download", lambda *args: (response, []))
    path = directory / "book.pdf"
    transfer_one(jobs, resource().url, str(path), [{"title": "第一章", "page_index": 1}])
    assert task_status(jobs.history[0]) == "已完成"
    assert jobs.history[0]["bookmarks"] == "added"
    with path.open("rb") as file:
        assert PdfReader(file).outline[0].title == "第一章"


def test_large_pdf_stream_finishes_download_with_bookmarks(downloads, monkeypatch, image_pdf):
    directory, jobs, _ = downloads
    data = image_pdf.read_bytes()
    response = Response({"Content-Length": str(len(data))}, [data])
    monkeypatch.setattr(transfer, "request_download", lambda *args: (response, []))
    path = directory / "book.pdf"
    with apply_configuration(maximum_declared_stream_length=1024):
        transfer_one(jobs, resource().url, str(path), [{"title": "第一章", "page_index": 1}])
    assert task_status(jobs.history[0]) == "已完成"
    assert not path.with_suffix(".pdf.tmp").exists()
    assert PdfReader(path).outline[0].title == "第一章"


@pytest.mark.parametrize(("code", "attempts"), [(400, 3), (401, 1), (403, 1)])
def test_unavailable_outline_keeps_pdf_and_explains_why(downloads, monkeypatch, code, attempts):
    directory, jobs, finish = downloads
    path = directory / "book.pdf"
    book = resource()._replace(mapping_url="https://example.org/map", is_textbook=True)
    failed = Mock(status_code=code, url=book.mapping_url)
    failed.raise_for_status.side_effect = HTTPError(response=failed)
    get = Mock(return_value=failed)
    monkeypatch.setattr(api.session, "get", get)
    monkeypatch.setattr(transfer.network, "_400_RETRY_DELAYS", (0, 0))
    monkeypatch.setattr(transfer, "request_download", lambda *args: (Response(), []))
    remember = Mock()
    monkeypatch.setattr(transfer, "remember_download", remember)
    jobs.start([(book, str(path))])
    finish()
    task, = jobs.batch
    assert get.call_count == attempts and all(call.args[0] == book.mapping_url for call in get.call_args_list)
    assert task["finished"] and not task["failed_reason"] and not task["stopped"]
    assert "未添加书签" in task["note"] and str(code) in task["note"]
    assert task["bookmarks"] == "missing"
    assert path.read_bytes() == PDF_BYTES
    remember.assert_called_once_with(book._replace(mapping_url=""), str(path))


def test_page_only_outline_is_reported_after_the_pdf_is_published(downloads, monkeypatch, image_pdf):
    directory, jobs, finish = downloads
    path = directory / "pages.pdf"
    book = resource()._replace(mapping_url="https://example.invalid/map", is_textbook=True)
    mapping = {"mappings": [{"node_id": "node", "page_number": "1"}]}
    monkeypatch.setattr(api, "_json", Mock(return_value=mapping))
    monkeypatch.setattr(transfer, "request_download", lambda *args: (Response(chunks=[image_pdf.read_bytes()]), []))
    task, = jobs.start([(book, str(path))])
    finish()
    assert task_status(task) == "已完成" and task["bookmarks"] == "pages"
    assert "已完成 · 页码书签" in task_details(task)
    assert PdfReader(path).outline[0].title == "第 1 节 (P1)"


def test_out_of_range_bookmarks_do_not_change_the_original(downloads, monkeypatch, image_pdf):
    directory, jobs, finish = downloads
    path = directory / "out-of-range.pdf"
    data = image_pdf.read_bytes()
    book = resource()._replace(chapters=[{"title": "第一章", "page_index": 99}])
    monkeypatch.setattr(transfer, "request_download", lambda *args: (Response(chunks=[data]), []))
    jobs.start([(book, str(path))])
    finish()
    task, = jobs.batch
    assert task_status(task) == "已完成" and not task["chapters"]
    assert "章节页码与这份 PDF 不符" in task["note"]
    assert task["bookmarks"] == "missing"
    assert path.read_bytes() == data


def test_invalid_pdf_does_not_replace_existing_file(downloads, monkeypatch):
    directory, jobs, _ = downloads
    path = directory / "book.pdf"
    path.write_bytes(b"original file")
    monkeypatch.setattr(transfer, "request_download", lambda *args: (Response(), []))
    transfer_one(jobs, resource().url, str(path), [{"title": "第一章", "page_index": 1}])
    assert "写入 PDF 书签失败" in jobs.history[0]["failed_reason"]
    assert path.read_bytes() == b"original file"
    assert not path.with_suffix(".pdf.tmp").exists()


def test_parse_failure_records_are_deduplicated_and_resolved(downloads):
    urls = ["https://example.com/1", "https://example.com/2"]
    jobs = DownloadQueue()
    jobs.record_errors(urls, dict.fromkeys(urls, "页面无效"))
    jobs.record_errors(urls, {urls[0]: "页面无效"})
    assert jobs.history[0]["kind"] == "parse"
    assert len(jobs.history) == 1
    assert task_status(jobs.history[0]) == "解析失败"
    assert jobs.history[0]["download_url"] == urls[0]
    jobs.record_errors([urls[0]], {})
    assert not jobs.history


def test_task_details_redact_credentials_in_urls_paths_and_errors(downloads, monkeypatch):
    monkeypatch.setattr(config, "access_token", "sample-test-token")
    monkeypatch.setattr(config, "mac_key", "sample-test-mac-key")
    state = create_download_state("https://example.com/?accessToken=sample-query-token", "sample-test-token.pdf")
    state.update(finished=True, failed_reason="Authorization: Bearer sample-test-token; sample-test-mac-key")
    text = task_details(state)
    for secret in ("sample-test-token", "sample-test-mac-key", "sample-query-token"):
        assert secret not in text
    assert "<已隐藏>" in text


def test_progress_updates_never_call_tk_from_download_worker(downloads, monkeypatch):
    directory, jobs, _ = downloads
    monkeypatch.setattr(transfer, "request_download", lambda *args: (Response(chunks=[b"a"] * 1000), []))
    transfer_one(jobs, "https://example.com/data.bin", str(directory / "data.bin"))
    assert not hasattr(transfer, "ui_call")
    assert not hasattr(manager, "progress_label")
    assert (directory / "data.bin").stat().st_size == 1000


def test_cancel_interrupts_retry_backoff(downloads, monkeypatch):
    cancel = threading.Event()

    class RetryResponse(Response):
        ok = False
        status_code = 400

        def close(self):
            super().close()
            cancel.set()

    response = RetryResponse()
    request = Mock(return_value=response)
    monkeypatch.setattr(transfer, "_MIN_REQUEST_INTERVAL", 0)
    monkeypatch.setattr(transfer.session, "get", request)
    with pytest.raises(transfer.DownloadStopped):
        transfer.request_download(resource().url, cancel)
    assert request.call_count == 1
    assert response.closed


def test_real_http_transfer_reports_bytes_and_stops_cleanly(downloads, monkeypatch):
    directory, jobs, finish = downloads
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(512 * 1024))
            self.end_headers()
            self.wfile.write(b"a" * (256 * 1024))
            self.wfile.flush()
            release.wait(timeout=3)
            try:
                self.wfile.write(b"b" * (256 * 1024))
            except OSError:
                pass

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    monkeypatch.setattr(transfer, "REQUEST_TIMEOUT", (1, 1))
    monkeypatch.setattr(transfer, "_MIN_REQUEST_INTERVAL", 0)
    try:
        source = ResourceInfo("book", f"http://127.0.0.1:{server.server_port}/book.pdf", "pdf", [])
        jobs.start([(source, str(directory / "book.pdf"))])
        state = jobs.history[0]
        deadline = time.monotonic() + 3
        while not state["downloaded_size"] and time.monotonic() < deadline:
            time.sleep(0.01)
        assert state["downloaded_size"] > 0
        assert state["total_size"] == 512 * 1024
        stop_tasks([state])
        release.set()
        finish()
        assert task_status(state) == "已停止"
        assert not list(directory.iterdir())
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=3)
