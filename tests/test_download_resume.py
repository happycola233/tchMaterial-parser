import os
import tempfile
import unittest

from requests.exceptions import ChunkedEncodingError

from src.tchmaterial_parser.ui import download_panel, runtime


class StreamingResponse:
    def __init__(self, body: bytes, status_code: int, content_length: int, interrupt: bool = False) -> None:
        self.ok = status_code < 400
        self.status_code = status_code
        self.headers = {"Content-Length": str(content_length)}
        self.content = b""
        self._body = body
        self._interrupt = interrupt

    def iter_content(self, chunk_size: int = 131072):
        for index in range(0, len(self._body), chunk_size):
            yield self._body[index : index + chunk_size]
        if self._interrupt: # 发送中途断开
            raise ChunkedEncodingError("Connection broken: IncompleteRead(0 bytes read)")

    def close(self) -> None:
        pass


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
        return StreamingResponse(self.body[start:], 206, len(self.body) - start)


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
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def download(self, session: InterruptedSession) -> tuple[dict, str]:
        download_panel.session = session
        save_path = os.path.join(self.directory.name, "book.pdf")
        state = download_panel.create_download_state("https://example.invalid/book.pdf", save_path)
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
