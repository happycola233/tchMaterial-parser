from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from requests.exceptions import ChunkedEncodingError, ConnectionError

from src.tchmaterial_parser.download import transfer
from src.tchmaterial_parser.download.manager import create_download_state
from src.tchmaterial_parser.formats import AUDIO_FORMATS


RESOURCE_URL = "https://example.invalid/data.bin"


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


class ResponseRangeTest(unittest.TestCase):
    def decide(self, response, *, offset=2, total=6, etag='"v1"', same_url=True, byte_range=None):
        return transfer._response_range(response, offset=offset, total=total, etag=etag,
                                        same_url=same_url, byte_range=byte_range)

    def test_full_response_restarts_and_only_reuses_a_strong_unencoded_version(self):
        full = StreamingResponse(b"new", 200, 3, etag='"v2"')
        self.assertEqual(self.decide(full, same_url=False), (0, 3, 3, '"v2"'))
        full.headers["ETag"] = 'W/"v2"'
        self.assertEqual(self.decide(full), (0, 3, 3, None))
        full.headers.update({"Content-Encoding": "gzip", "ETag": '"v2"'})
        self.assertEqual(self.decide(full), (0, 0, 0, None))

    def test_partial_response_continues_only_the_verified_range(self):
        part = StreamingResponse(b"cd", 206, 2, content_range="bytes 2-3/6")
        self.assertEqual(self.decide(part), (2, 4, 6, '"v1"'))
        for args in ({"offset": 0}, {"total": 5}, {"same_url": False}, {"etag": None}, {"etag": '"v2"'}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.decide(part, **args)
        part.headers["Content-Encoding"] = "gzip"
        with self.assertRaises(ValueError):
            self.decide(part)

    def test_hls_range_is_an_independent_segment_and_cannot_be_resumed_as_a_file(self):
        part = StreamingResponse(b"cd", 206, 2, content_range="bytes 2-3/6")
        self.assertEqual(self.decide(part, offset=0, etag=None, byte_range=(2, 3)), (0, 2, 2, None))
        with self.assertRaises(ValueError):
            self.decide(part, offset=0, etag=None, byte_range=(3, 4))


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
        self.addCleanup(setattr, transfer, "session", transfer.session)
        previous_token = transfer.config.access_token
        previous_mac = transfer.config.mac_key
        previous_diff = transfer.config.token_diff
        self.addCleanup(setattr, transfer.config, "access_token", previous_token)
        self.addCleanup(setattr, transfer.config, "mac_key", previous_mac)
        self.addCleanup(setattr, transfer.config, "token_diff", previous_diff)
        transfer.config.mac_key = None
        transfer.config.token_diff = 0
        previous_interval = transfer._MIN_REQUEST_INTERVAL
        self.addCleanup(setattr, transfer, "_MIN_REQUEST_INTERVAL", previous_interval)
        transfer._MIN_REQUEST_INTERVAL = 0
        previous_delays = transfer._RESUME_RETRY_DELAYS
        self.addCleanup(setattr, transfer, "_RESUME_RETRY_DELAYS", previous_delays)
        transfer._RESUME_RETRY_DELAYS = (0, 0, 0)
        root = Path(__file__).resolve().parents[1] / ".tmp" / "v5" / "transfer"
        root.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "data.bin"
        self.session = Mock()

    def download(self, session: InterruptedSession | Mock, url: str = RESOURCE_URL) -> tuple[dict, str]:
        transfer.session = session
        save_path = str(self.path)
        state = create_download_state(url, save_path)
        self.state = state
        transfer.download_file(state["download_url"], save_path, None, state)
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

    def test_pdf_is_checked_only_after_all_chunks_are_received(self) -> None:
        self.path = self.path.with_suffix(".pdf")
        body = b"\x00" * 1023 + b"%PDF-1.7\n" + b"." * 12_000 + b"\n%%EOF\r\n\t \x00"
        session = InterruptedSession(body, 8192)
        state, _ = self.download(session)
        self.assertIsNone(state["failed_reason"])
        self.assertEqual(session.ranges, [None, "bytes=8192-"])
        self.assertEqual(self.path.read_bytes(), body)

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
        first, second, _ = transfer.download_mirror_urls("https://r1-ndr-private.ykt.cbern.com.cn/data.bin")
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
        final_url = "https://example.invalid/files/data.bin"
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
        final_url = "https://example.invalid/files/data.bin"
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
        self.assertEqual(len(session.ranges), 1 + len(transfer._RESUME_RETRY_DELAYS))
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
            StreamingResponse(b"cd", 206, 2, content_range="bytes 2-3/4", url="https://example.invalid/another.bin"),
            encoded,
            multipart,
        ):
            with self.subTest(headers=response.headers):
                self.path.write_bytes(b"original")
                self.session.get.side_effect = [StreamingResponse(b"ab", 200, 4, interrupt=True), response]
                state, _ = self.download(self.session)
                self.assertTrue(state["failed_reason"])
                self.assertEqual(self.path.read_bytes(), b"original")
                self.assertFalse(self.path.with_suffix(".bin.tmp").exists())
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
        stage_download = transfer.stage_download
        open_file = None

        @contextmanager
        def capture_file(path, **kwargs):
            nonlocal open_file
            with stage_download(path, **kwargs) as (open_file, publish):
                yield open_file, publish

        def get(url, headers, **kwargs):
            if "Range" not in headers:
                return StreamingResponse(b"ab", 200, 4, interrupt=True)
            open_file.truncate(1)
            return StreamingResponse(b"cd", 206, 2, content_range="bytes 2-3/4")

        self.session.get.side_effect = get
        with patch.object(transfer, "stage_download", capture_file):
            state, _ = self.download(self.session)

        self.assertIn("临时文件大小已改变", state["failed_reason"])
        self.assertFalse(self.path.exists())
        self.assertFalse(self.path.with_suffix(".bin.tmp").exists())

    def test_resume_speed_counts_only_new_bytes(self) -> None:
        speeds = []

        def chunks(chunk_size):
            yield b"cd"
            speeds.append(self.state["speed"])

        resumed = StreamingResponse(b"cd", 206, 2, content_range="bytes 2-3/4")
        resumed.iter_content = chunks
        self.session.get.side_effect = [StreamingResponse(b"ab", 200, 4, interrupt=True), resumed]
        with patch.object(transfer, "time") as clock:
            clock.monotonic.side_effect = [0, 1, 2, 3]
            state, _ = self.download(self.session)
        self.assertIsNone(state["failed_reason"])
        self.assertEqual(speeds, [2])

    def test_login_pages_and_json_errors_do_not_replace_existing_file(self) -> None:
        for mime, body in (
            ("text/html; charset=utf-8", b"Please log in"),
            ("application/octet-stream", b"\xef\xbb\xbf  \n<!DOCTYPE HTML><html>login</html>"),
            ("application/pdf", b'\n {"error":"authentication required"}'),
            ("application/problem+json", b"null"),
            ("text/plain", b"<Error><Code>AccessDenied</Code></Error>"),
            ("application/octet-stream", b"#EXTM3U\n#EXTINF:1,\npart.ts"),
            ("application/pdf", b""),
        ):
            with self.subTest(mime=mime, body=body):
                self.path.write_bytes(b"original")
                response = StreamingResponse(body, 200, len(body))
                response.headers["Content-Type"] = mime
                self.session.get.return_value = response
                state, _ = self.download(self.session)
                self.assertTrue(state["failed_reason"])
                self.assertEqual(self.path.read_bytes(), b"original")
                self.assertEqual(list(self.path.parent.iterdir()), [self.path])
                self.assertTrue(response.closed)

    def test_audio_error_does_not_replace_the_original_or_leave_a_temporary_file(self) -> None:
        for extension in sorted(AUDIO_FORMATS):
            self.path = self.path.with_suffix("." + extension)
            for mime in ("text/plain", "application/octet-stream"):
                with self.subTest(extension=extension, mime=mime):
                    self.path.write_bytes(b"original")
                    body = b"temporarily unavailable"
                    response = StreamingResponse(body, 200, len(body))
                    response.headers["Content-Type"] = mime
                    self.session.get.return_value = response
                    state, _ = self.download(self.session)
                    self.assertIn("音频", state["failed_reason"] or "")
                    self.assertEqual(self.path.read_bytes(), b"original")
                    self.assertEqual(list(self.path.parent.iterdir()), [self.path])
                    self.assertTrue(response.closed)
                    self.path.unlink()

    def test_audio_headers_are_checked_after_resume_without_requiring_a_mime_type(self) -> None:
        frame = b"\xff\xfb\x90\x64" + bytes(413)
        for extension, body in (
            ("mp3", frame), ("mp3", b"ID3\x04" + bytes(6) + frame),
            ("wav", b"RIFF" + bytes(4) + b"WAVEfmt " + bytes(32)),
            ("aac", b"\xff\xf1\x50\x40\x01\x7f\xfc" + bytes(4)),
            ("ogg", b"OggS" + bytes(40)), ("flac", b"fLaC" + bytes(40)),
            ("m4a", b"\x00\x00\x00\x18ftypM4A " + bytes(12)),
            ("wma", bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c") + bytes(24)),
        ):
            with self.subTest(extension=extension):
                self.path = self.path.with_suffix("." + extension)
                state, _ = self.download(InterruptedSession(body, 1))
                self.assertIsNone(state["failed_reason"])
                self.assertEqual(self.path.read_bytes(), body)

    def test_atomic_publish_respects_overwrite_choice(self) -> None:
        for overwrite in (False, True):
            with self.subTest(overwrite=overwrite):
                self.path.unlink(missing_ok=True)
                state = create_download_state(RESOURCE_URL, str(self.path))
                state["overwrite"] = overwrite

                def chunks(chunk_size):
                    yield b"new"
                    # 模拟预检之后，另一程序抢先保存同名文件。
                    self.path.write_bytes(b"other")

                response = StreamingResponse(b"", 200, 3)
                response.iter_content = chunks
                self.session.get.return_value = response
                transfer.session = self.session
                transfer.download_file(RESOURCE_URL, str(self.path), None, state)
                self.assertEqual(bool(state["failed_reason"]), not overwrite, state["failed_reason"])
                self.assertEqual(self.path.read_bytes(), b"new" if overwrite else b"other")
                self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_pause_between_chunks_then_resume_or_cancel(self) -> None:
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                self.path.unlink(missing_ok=True)
                state = create_download_state(RESOURCE_URL, str(self.path))
                paused = threading.Event()

                def chunks(chunk_size):
                    yield b"abc"
                    state["pause"].set()
                    paused.set()
                    yield b"def"

                response = StreamingResponse(b"", 200, 6)
                response.iter_content = chunks
                self.session.get.return_value = response
                transfer.session = self.session
                worker = threading.Thread(target=transfer.download_file, args=(RESOURCE_URL, str(self.path), None, state))
                worker.start()
                try:
                    self.assertTrue(paused.wait(3))
                    self.assertEqual(state["downloaded_size"], 3)
                    self.assertFalse(self.path.exists())
                    self.assertFalse(state["finished"])
                finally:
                    if cancel:
                        state["cancel"].set()
                    else:
                        state["pause"].clear()
                    worker.join(3)
                self.assertFalse(worker.is_alive())
                self.assertTrue(response.closed)
                self.assertEqual(state["stopped"], cancel)
                self.assertIsNone(state["failed_reason"])
                if cancel:
                    self.assertFalse(list(self.path.parent.iterdir()))
                else:
                    self.assertEqual(self.path.read_bytes(), b"abcdef")
