from pathlib import Path
import tempfile
import unittest

from requests import ConnectionError

from src.tchmaterial_parser import network
from src.tchmaterial_parser.download import transfer
from src.tchmaterial_parser.download.manager import create_download_state


class FakeResponse:
    def __init__(self, status_code: int, content: bytes = b"") -> None:
        self.ok = status_code < 400
        self.status_code = status_code
        self.content = content

    def close(self) -> None:
        pass


class FakeSession:
    def __init__(self, status_code: int | list[int]) -> None:
        self.status_codes = status_code if isinstance(status_code, list) else [status_code]
        self.requested_urls: list[str] = []
        self.requested_headers: list[dict | None] = []

    def get(self, *args: tuple, **kwargs: dict) -> FakeResponse:
        self.requested_urls.append(args[0])
        self.requested_headers.append(kwargs.get("headers"))
        status_code = self.status_codes[min(len(self.requested_urls) - 1, len(self.status_codes) - 1)]
        return FakeResponse(status_code)


class FailingSession:
    def get(self, url: str, **kwargs: dict) -> FakeResponse:
        raise ConnectionError(f"无法访问 {url}")


class DownloadFailureTest(unittest.TestCase):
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
        root = Path(__file__).resolve().parents[1] / ".tmp" / "v5" / "transfer"
        root.mkdir(parents=True, exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(directory.cleanup)
        self.path = str(Path(directory.name) / "book.pdf")

    def download(self, url: str) -> dict:
        state = create_download_state(url, self.path)
        transfer.download_file(url, self.path, None, state)
        return state

    def failure_reason(self, status_code: int, url: str = "https://basic.smartedu.cn/book.pdf") -> str:
        transfer.session = FakeSession(status_code)
        return self.download(url)["failed_reason"]

    def test_external_server_errors_do_not_suggest_platform_credentials(self) -> None:
        for status in (401, 403):
            self.assertEqual(self.failure_reason(status, "https://example.invalid/book.pdf"), f"服务器返回 HTTP 状态码 {status}")

    def test_login_flag_only_follows_unauthorized_platform_download(self):
        for url, code, required in (
            ("https://r1-ndr-private.ykt.cbern.com.cn/book.pdf", 401, True),
            ("https://r1-ndr-private.ykt.cbern.com.cn/book.pdf", 403, False),
            ("https://v3.ykt.cbern.com.cn/video/001.ts", 401, False),
            ("https://example.invalid/book.pdf", 401, False),
        ):
            transfer.session = FakeSession(code)
            state = self.download(url)
            self.assertEqual(state["login_required"], required)
            self.assertEqual("登录" in state["failed_reason"], required)
        response = FakeResponse(401)
        response.url = "https://v3.ykt.cbern.com.cn/example.mp4"
        self.assertNotIn("登录", transfer.download_failure_reason(response, ["https://basic.smartedu.cn/book"]))

    def test_reports_server_errors_unrelated_to_the_token(self) -> None:
        self.assertEqual(self.failure_reason(404), "服务器返回 HTTP 状态码 404")

    def test_requests_updated_credentials_only_for_unauthorized_responses(self) -> None:
        transfer.config.access_token = "private-token"
        self.assertEqual(self.failure_reason(401), "服务器返回 HTTP 状态码 401，请更新登录凭据后重试")

    def test_asks_for_login_when_anonymous_request_requires_authentication(self) -> None:
        transfer.config.access_token = None
        self.assertEqual(
            self.failure_reason(401),
            "服务器返回 HTTP 状态码 401，该资源需要登录，请先设置登录凭据",
        )

    def test_forbidden_does_not_imply_missing_or_expired_credentials(self) -> None:
        for token in (None, "private-token"):
            with self.subTest(logged_in=bool(token)):
                transfer.config.access_token = token
                self.assertEqual(
                    self.failure_reason(403),
                    "服务器返回 HTTP 状态码 403，当前访问受限，请在官网确认可用范围",
                )

    def test_keeps_token_out_of_private_request_url(self) -> None:
        token = "private-token"
        transfer.config.access_token = token
        fake_session = FakeSession(404)
        transfer.session = fake_session
        original_url = "https://r1-ndr-private.ykt.cbern.com.cn/book.pdf?source=catalog"

        state = self.download(original_url)

        requested_url = fake_session.requested_urls[0]
        self.assertEqual(requested_url, original_url)
        self.assertNotIn("accessToken", requested_url)
        self.assertEqual(
            fake_session.requested_headers[0]["X-ND-AUTH"],
            'MAC id="private-token",nonce="0",mac="0"',
        )
        self.assertEqual(state["download_url"], original_url)
        self.assertNotIn(token, state["failed_reason"])

    def test_signs_private_download_when_mac_key_is_present(self) -> None:
        transfer.config.access_token = "tok"
        transfer.config.mac_key = "key"
        transfer.config.token_diff = 0
        fake_session = FakeSession(200)
        transfer.session = fake_session
        url = "https://r1-ndr-private.ykt.cbern.com.cn/book.pdf"

        transfer.request_download(url)

        auth = fake_session.requested_headers[0]["X-ND-AUTH"]
        self.assertTrue(auth.startswith('MAC id="tok",nonce="'))
        self.assertNotIn('nonce="0"', auth)
        self.assertNotIn("accessToken", fake_session.requested_urls[0])

    def test_retries_private_download_on_the_next_mirror(self) -> None:
        transfer.config.access_token = "private-token"
        fake_session = FakeSession([500, 200])
        transfer.session = fake_session
        original_url = "https://r1-ndr-private.ykt.cbern.com.cn/book.pdf"

        response, attempted_urls = transfer.request_download(original_url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual([url.split("/", 3)[2] for url in attempted_urls], [
            "r1-ndr-private.ykt.cbern.com.cn",
            "r2-ndr-private.ykt.cbern.com.cn",
        ])
        self.assertEqual(fake_session.requested_urls, [
            "https://r1-ndr-private.ykt.cbern.com.cn/book.pdf",
            "https://r2-ndr-private.ykt.cbern.com.cn/book.pdf",
        ])
        self.assertTrue(all("accessToken" not in url for url in attempted_urls))

    def test_retries_same_host_on_transient_400(self) -> None:
        transfer.config.access_token = "tok"
        transfer.config.mac_key = "key"
        previous_delays = network._400_RETRY_DELAYS
        network._400_RETRY_DELAYS = (0,)
        self.addCleanup(setattr, network, "_400_RETRY_DELAYS", previous_delays)
        fake_session = FakeSession([400, 200])
        transfer.session = fake_session
        original_url = "https://r1-ndr-private.ykt.cbern.com.cn/book.pdf"

        response, attempted_urls = transfer.request_download(original_url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(attempted_urls, [original_url])
        self.assertEqual(fake_session.requested_urls, [original_url, original_url])
        self.assertNotEqual(
            fake_session.requested_headers[0]["X-ND-AUTH"],
            fake_session.requested_headers[1]["X-ND-AUTH"],
        )
        self.assertTrue(all("accessToken" not in url for url in fake_session.requested_urls))

    def test_does_not_spray_mirrors_after_persistent_400(self) -> None:
        transfer.config.access_token = "tok"
        transfer.config.mac_key = "key"
        previous_delays = network._400_RETRY_DELAYS
        network._400_RETRY_DELAYS = (0,)
        self.addCleanup(setattr, network, "_400_RETRY_DELAYS", previous_delays)
        fake_session = FakeSession(400)
        transfer.session = fake_session
        original_url = "https://r1-ndr-private.ykt.cbern.com.cn/book.pdf"

        response, attempted_urls = transfer.request_download(original_url)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(attempted_urls, [original_url])
        self.assertEqual(fake_session.requested_urls, [original_url, original_url])

    def test_does_not_retry_authentication_failures_or_public_urls(self) -> None:
        private_url = "https://r1-ndr-private.ykt.cbern.com.cn/book.pdf"
        public_url = "https://example.com/book.pdf"

        for status_code in (401, 403):
            with self.subTest(status_code=status_code):
                transfer.session = FakeSession(status_code)
                _response, private_attempts = transfer.request_download(private_url)
                self.assertEqual(private_attempts, [private_url])
                self.assertEqual(transfer.session.requested_urls, [private_url])

        public_session = FakeSession(500)
        transfer.session = public_session
        _response, public_attempts = transfer.request_download(public_url)
        self.assertEqual(public_attempts, [public_url])

    def test_invalid_argument_does_not_imply_expired_credentials(self) -> None:
        response = FakeResponse(400, b"<Error><Code>InvalidArgument</Code></Error>")
        attempted_urls = ["https://r1-ndr-private.ykt.cbern.com.cn/book.pdf", "https://r2-ndr-private.ykt.cbern.com.cn/book.pdf"]

        transfer.config.access_token = None
        self.assertEqual(
            transfer.download_failure_reason(response, attempted_urls),
            "服务器返回 HTTP 状态码 400（InvalidArgument），平台未接受此请求。请稍后重试，或在官网确认该资源是否可用。若需要登录，请先设置登录凭据，已尝试 2 个下载镜像",
        )

        transfer.config.access_token = "private-token"
        self.assertEqual(
            transfer.download_failure_reason(response, attempted_urls),
            "服务器返回 HTTP 状态码 400（InvalidArgument），平台未接受此请求。请稍后重试，或在官网确认该资源是否可用，已尝试 2 个下载镜像",
        )

    def test_redacts_token_from_network_exceptions(self) -> None:
        token = "private-token"
        transfer.config.access_token = token
        transfer.session = FailingSession()

        with self.assertRaises(RuntimeError) as context:
            transfer.request_download("https://r1-ndr-private.ykt.cbern.com.cn/book.pdf")

        self.assertNotIn(token, str(context.exception))
        self.assertIn("ndr-private.ykt.cbern.com.cn/book.pdf", str(context.exception))
        self.assertNotIn("accessToken", str(context.exception))


if __name__ == "__main__":
    unittest.main()
