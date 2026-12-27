from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from requests.exceptions import ChunkedEncodingError, ConnectionError

from src.tchmaterial_parser.ui import download_panel, runtime


RESOURCE_URL = "https://example.invalid/book.pdf"


class StreamingResponse:
    def __init__(self, body: bytes, status_code: int, content_length: int | None, interrupt: bool = False,
                 *, content_range: str | None = None, etag: str | None = '"v1"', url: str = RESOURCE_URL) -> None:
        self.ok = status_code < 400
        self.status_code = status_code
        self.url = url
        self.headers = {}
        if content_length is not None:
            self.headers["Content-Length"] = str(content_length)
        if content_range is not None:
            self.headers["Content-Range"] = content_range
        if etag is not None:
            self.headers["ETag"] = etag
        self.content = b""
        self._body = body
        self._interrupt = interrupt
        self.closed = False

    def iter_content(self, chunk_size: int = 131072):
        for index in range(0, len(self._body), chunk_size):
            yield self._body[index : index + chunk_size]
        if self._interrupt: # 发送中途断开
            raise ChunkedEncodingError("Connection broken: IncompleteRead(0 bytes read)")

    def close(self) -> None:
        self.closed = True


class InterruptedSession:
    """第一次请求送出前一段后断开，之后的请求按 Range 头送剩下的部分。"""

    def __init__(self, body: bytes, first_part: int, honours_range: bool = True) -> None:
        self.body = body
        self.first_part = first_part
        self.honours_range = honours_range
        self.ranges: list[str | None] = []

    def get(self, url: str, **kwargs: dict) -> StreamingResponse:
        headers = kwargs.get("headers") or {}
        value = headers.get("Range")
        self.ranges.append(value)
        if value is None:
            return StreamingResponse(self.body[: self.first_part], 200, len(self.body), interrupt=True)
        if not self.honours_range: # 服务器不认 Range，整份重发
            return StreamingResponse(self.body, 200, len(self.body))
        start = int(value[len("bytes=") :].rstrip("-"))
        return StreamingResponse(self.body[start:], 206, len(self.body) - start,
                                 content_range=f"bytes {start}-{len(self.body) - 1}/{len(self.body)}")


class AlwaysInterruptedSession(InterruptedSession):
    def get(self, url: str, **kwargs: dict) -> StreamingResponse:
        headers = kwargs.get("headers") or {}
        self.ranges.append(headers.get("Range"))
        return StreamingResponse(self.body[: self.first_part], 200, len(self.body), interrupt=True)


class DownloadResumeTest(unittest.TestCase):
    def setUp(self) -> None:
        # 置为关闭状态后 ui_call() 不会真正执行回调
        runtime.app_closing = True
        self.addCleanup(setattr, runtime, "app_closing", False)
        self.addCleanup(setattr, download_panel, "session", download_panel.session)
        previous_token = download_panel.config.access_token
        previous_mac = download_panel.config.mac_key
        previous_diff = download_panel.config.token_diff
        self.addCleanup(setattr, download_panel.config, "access_token", previous_token)
        self.addCleanup(setattr, download_panel.config, "mac_key", previous_mac)
        self.addCleanup(setattr, download_panel.config, "token_diff", previous_diff)
        download_panel.config.mac_key = None
        download_panel.config.token_diff = 0
        previous_interval = download_panel._MIN_REQUEST_INTERVAL
        self.addCleanup(setattr, download_panel, "_MIN_REQUEST_INTERVAL", previous_interval)
        download_panel._MIN_REQUEST_INTERVAL = 0
        previous_delays = download_panel._RESUME_RETRY_DELAYS
        self.addCleanup(setattr, download_panel, "_RESUME_RETRY_DELAYS", previous_delays)
        download_panel._RESUME_RETRY_DELAYS = (0, 0, 0)
        root = Path(__file__).resolve().parents[1] / ".tmp"
        root.mkdir(exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "book.pdf"
        self.session = Mock()

    def download(self, session: InterruptedSession | Mock, url: str = RESOURCE_URL) -> tuple[dict, str]:
        download_panel.session = session
        save_path = str(self.path)
        state = download_panel.create_download_state(url, save_path)
        self.state = state
        download_panel.download_file(state["download_url"], save_path, None, state)
        return state, save_path

    def test_resumes_the_rest_of_the_file_after_a_broken_stream(self) -> None:
        body = bytes(range(256)) * 1200
        session = InterruptedSession(body, 100_000)
        state, save_path = self.download(session)
        with open(save_path, "rb") as file:
            self.assertEqual(file.read(), body)
        self.assertEqual(session.ranges, [None, "bytes=100000-"])
        self.assertIsNone(state["failed_reason"])
        self.assertEqual(state["downloaded_size"], len(body))
        self.assertFalse(os.path.exists(save_path + ".tmp"))

    def test_keeps_partial_bytes_when_reconnecting_temporarily_fails(self) -> None:
        self.session.get.side_effect = [
            StreamingResponse(b"ab", 200, 4, interrupt=True),
            ConnectionError("reconnect failed"),
            StreamingResponse(b"cd", 206, 2, content_range="bytes 2-3/4"),
        ]
        state, _ = self.download(self.session)

        self.assertIsNone(state["failed_reason"])
        self.assertEqual(self.path.read_bytes(), b"abcd")
        ranges = [call.kwargs["headers"].get("Range") for call in self.session.get.call_args_list]
        self.assertEqual(ranges, [None, "bytes=2-", "bytes=2-"])

    def test_restarts_when_switching_to_a_different_mirror(self) -> None:
        first, second, _ = download_panel.download_mirror_urls("https://r1-ndr-private.ykt.cbern.com.cn/book.pdf")
        self.session.get.side_effect = [
            StreamingResponse(b"ab", 200, 4, interrupt=True, url=first),
            StreamingResponse(b"", 503, 0, url=first),
            StreamingResponse(b"WXYZ", 200, 4, url=second),
        ]
        state, _ = self.download(self.session, first)

        self.assertIsNone(state["failed_reason"])
        self.assertEqual(self.path.read_bytes(), b"WXYZ")
        self.assertEqual([call.args[0] for call in self.session.get.call_args_list], [first, first, second])
        first_retry, second_mirror = self.session.get.call_args_list[1:]
        self.assertEqual(first_retry.kwargs["headers"].get("Range"), "bytes=2-")
        self.assertNotIn("Range", second_mirror.kwargs["headers"])
        self.assertNotIn("If-Range", second_mirror.kwargs["headers"])

    def test_resumes_using_the_final_response_address(self) -> None:
        final_url = "https://example.invalid/files/book.pdf"
        self.session.get.side_effect = [
            StreamingResponse(b"ab", 200, 4, interrupt=True, url=final_url),
            StreamingResponse(b"cd", 206, 2, content_range="bytes 2-3/4", url=final_url),
        ]
        state, _ = self.download(self.session)

        self.assertIsNone(state["failed_reason"])
        self.assertEqual(self.path.read_bytes(), b"abcd")
        self.assertEqual(self.session.get.call_args.args[0], final_url)
        self.assertEqual(self.session.get.call_args.kwargs["headers"].get("Range"), "bytes=2-")

    def test_restarts_from_the_original_url_when_a_redirected_address_expires(self) -> None:
        final_url = "https://example.invalid/files/book.pdf"
        self.session.get.side_effect = [
            StreamingResponse(b"ab", 200, 4, interrupt=True, url=final_url),
            StreamingResponse(b"", 403, 0, url=final_url),
            StreamingResponse(b"WXYZ", 200, 4),
        ]
        state, _ = self.download(self.session)

        self.assertIsNone(state["failed_reason"])
        self.assertEqual(self.path.read_bytes(), b"WXYZ")
        self.assertEqual(self.session.get.call_args.args[0], RESOURCE_URL)
        self.assertNotIn("Range", self.session.get.call_args.kwargs["headers"])

    def test_starts_over_when_the_server_ignores_the_range_header(self) -> None:
        body = bytes(range(256)) * 1200
        session = InterruptedSession(body, 100_000, honours_range=False)
        state, save_path = self.download(session)
        with open(save_path, "rb") as file:
            self.assertEqual(file.read(), body)
        self.assertEqual(session.ranges, [None, "bytes=100000-"])
        self.assertIsNone(state["failed_reason"])
        self.assertEqual(state["downloaded_size"], len(body))

    def test_reports_failure_and_drops_the_partial_file_after_all_retries(self) -> None:
        body = bytes(range(256)) * 1200
        session = AlwaysInterruptedSession(body, 100_000)
        state, save_path = self.download(session)
        self.assertEqual(len(session.ranges), 1 + len(download_panel._RESUME_RETRY_DELAYS))
        self.assertIsNotNone(state["failed_reason"])
        self.assertFalse(os.path.exists(save_path))
        self.assertFalse(os.path.exists(save_path + ".tmp"))

    def test_follows_short_ranges_even_without_content_length(self) -> None:
        responses = [
            StreamingResponse(b"ab", 200, None, interrupt=True),
            StreamingResponse(b"cd", 206, 2, content_range="bytes 2-3/8"),
            StreamingResponse(b"efgh", 206, None, content_range="bytes 4-7/*"),
        ]
        self.session.get.side_effect = responses
        state, _ = self.download(self.session)
        self.assertIsNone(state["failed_reason"])
        self.assertEqual(self.path.read_bytes(), b"abcdefgh")
        self.assertEqual(state["total_size"], 8)
        headers = [call.kwargs["headers"] for call in self.session.get.call_args_list]
        self.assertEqual([h.get("Range") for h in headers], [None, "bytes=2-", "bytes=4-"])
        self.assertEqual([h.get("If-Range") for h in headers], [None, '"v1"', '"v1"'])
        self.assertTrue(all(response.closed for response in responses))

    def test_rejects_unsafe_partial_responses_before_replacing_existing_file(self) -> None:
        encoded = StreamingResponse(b"cd", 206, 2, content_range="bytes 2-3/4")
        encoded.headers["Content-Encoding"] = "gzip"
        multipart = StreamingResponse(b"cd", 206, 2, content_range="bytes 2-3/4")
        multipart.headers["Content-Type"] = "multipart/byteranges; boundary=abc"
        for response in (
            StreamingResponse(b"cd", 206, 2),
            StreamingResponse(b"ab", 206, 2, content_range="bytes 0-1/4"),
            StreamingResponse(b"cd", 206, 2, content_range="bytes 2-1/4"),
            StreamingResponse(b"cde", 206, 3, content_range="bytes 2-4/4"),
            StreamingResponse(b"cd", 206, 2, content_range="bytes 2-3/5"),
            StreamingResponse(b"cd", 206, 1, content_range="bytes 2-3/4"),
            StreamingResponse(b"c", 206, None, content_range="bytes 2-3/4"),
            StreamingResponse(b"cd", 206, None, content_range="bytes 2-2/4"),
            StreamingResponse(b"xy", 206, 2, content_range="bytes 2-3/4", etag='"v2"'),
            StreamingResponse(b"xy", 206, 2, content_range="bytes 2-3/4", etag=None),
            StreamingResponse(b"cd", 206, 2, content_range="bytes 2-3/4", url="https://example.invalid/another.pdf"),
            encoded,
            multipart,
        ):
            with self.subTest(headers=response.headers):
                self.path.write_bytes(b"original")
                self.session.get.side_effect = [StreamingResponse(b"ab", 200, 4, interrupt=True), response]
                state, _ = self.download(self.session)
                self.assertTrue(state["failed_reason"])
                self.assertEqual(self.path.read_bytes(), b"original")
                self.assertFalse(self.path.with_suffix(".pdf.tmp").exists())
                self.assertTrue(response.closed)

    def test_if_range_allows_a_new_version_to_replace_the_partial_file(self) -> None:
        self.session.get.side_effect = [
            StreamingResponse(b"ab", 200, 4, interrupt=True),
            StreamingResponse(b"WXYZ", 200, 4, etag='"v2"'),
        ]
        state, _ = self.download(self.session)
        self.assertIsNone(state["failed_reason"])
        self.assertEqual(self.session.get.call_args.kwargs["headers"]["If-Range"], '"v1"')
        self.assertEqual(self.path.read_bytes(), b"WXYZ")

    def test_missing_or_weak_etag_retries_without_range(self) -> None:
        for etag in (None, 'W/"v1"'):
            with self.subTest(etag=etag):
                self.session.get.side_effect = [
                    StreamingResponse(b"ab", 200, 4, interrupt=True, etag=etag),
                    StreamingResponse(b"WXYZ", 200, 4),
                ]
                state, _ = self.download(self.session)
                self.assertIsNone(state["failed_reason"])
                headers = self.session.get.call_args.kwargs["headers"]
                self.assertNotIn("Range", headers)
                self.assertNotIn("If-Range", headers)
                self.assertEqual(self.path.read_bytes(), b"WXYZ")

    def test_resume_checks_the_size_of_the_open_staged_file(self) -> None:
        stage_download = download_panel.stage_download
        open_file = None

        @contextmanager
        def capture_file(path):
            nonlocal open_file
            with stage_download(path) as (open_file, publish):
                yield open_file, publish

        def get(url, headers, **kwargs):
            if "Range" not in headers:
                return StreamingResponse(b"ab", 200, 4, interrupt=True)
            open_file.truncate(1)
            return StreamingResponse(b"cd", 206, 2, content_range="bytes 2-3/4")

        self.session.get.side_effect = get
        with patch.object(download_panel, "stage_download", capture_file):
            state, _ = self.download(self.session)

        self.assertIn("临时文件大小已改变", state["failed_reason"])
        self.assertFalse(self.path.exists())
        self.assertFalse(self.path.with_suffix(".pdf.tmp").exists())

    def test_resume_speed_counts_only_new_bytes(self) -> None:
        speeds = []

        def chunks(chunk_size):
            yield b"cd"
            speeds.append(self.state["speed"])

        resumed = StreamingResponse(b"cd", 206, 2, content_range="bytes 2-3/4")
        resumed.iter_content = chunks
        self.session.get.side_effect = [StreamingResponse(b"ab", 200, 4, interrupt=True), resumed]
        with patch.object(download_panel, "time") as clock:
            clock.monotonic.side_effect = [0, 1, 2, 3]
            state, _ = self.download(self.session)
        self.assertIsNone(state["failed_reason"])
        self.assertEqual(speeds, [2])
