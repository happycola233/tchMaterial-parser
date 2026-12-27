import json
import unittest
from unittest.mock import Mock, patch

from requests import ReadTimeout, Response
from requests.adapters import BaseAdapter

from src.tchmaterial_parser import api, config, network
from src.tchmaterial_parser.ui import download_panel


class MetadataAdapter(BaseAdapter):
    def __init__(self):
        self.calls = []

    def send(self, request, **kwargs):
        self.calls.append((request.url, kwargs.get("timeout")))
        if "bad.json" in request.url:
            raise ReadTimeout("模拟读取超时")
        if "mapping.json" in request.url:
            data = {"ebook_id": "book", "mappings": [{"node_id": "chapter", "page_number": 1}]}
        elif "/trees/" in request.url:
            data = [{"id": "chapter", "title": "第一章"}]
        elif "relation_audios.json" in request.url:
            data = []
        else:
            data = {"title": "教材", "ti_items": [
                {"ti_is_source_file": True, "ti_file_flag": "source", "ti_format": "pdf", "ti_storage": "https://example.com/book.pdf"},
                {"ti_file_flag": "ebook_mapping", "ti_storage": "https://example.com/mapping.json"},
            ]}
        response = Response()
        response.status_code = 200
        response.url = request.url
        response._content = json.dumps(data).encode("utf-8")
        return response

    def close(self):
        pass


class RequestTimeoutTest(unittest.TestCase):
    def setUp(self):
        self.session = network.TimeoutSession()
        self.session.trust_env = False
        self.adapter = MetadataAdapter()
        self.session.mount("https://", self.adapter)
        self.addCleanup(self.session.close)

    def test_defaults_cover_details_mapping_chapters_and_audio(self):
        with patch.object(api, "session", self.session):
            result = api.parse("https://basic.smartedu.cn/tchMaterial/detail?contentId=book", True)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].chapters, [{"title": "第一章", "page_index": 1}])
        self.assertEqual(len(self.adapter.calls), 4)
        self.assertTrue(all(timeout == network.REQUEST_TIMEOUT for _, timeout in self.adapter.calls))

    def test_explicit_timeout_is_preserved(self):
        self.session.get("https://example.com/details.json", timeout=(1, 2))
        self.assertEqual(self.adapter.calls[0][1], (1, 2))

    def test_timeout_does_not_block_remaining_urls_or_completion_callback(self):
        bad = "https://basic.smartedu.cn/tchMaterial/detail?contentId=bad"
        good = "https://basic.smartedu.cn/tchMaterial/detail?contentId=good"
        completed = Mock()
        with patch.object(api, "session", self.session), patch.object(api, "print_error"), patch.object(download_panel, "progress_label", Mock(), create=True), patch.object(download_panel, "download_states", []), patch.object(download_panel, "thread_it", lambda fn: fn()), patch.object(download_panel, "ui_call", lambda fn, *args, **kwargs: fn(*args, **kwargs)):
            download_panel.parse_urls_in_background([bad, good], False, completed)

        completed.assert_called_once()
        resources, failed = completed.call_args.args
        self.assertEqual([resource.url for resource in resources], ["https://example.com/book.pdf"])
        self.assertEqual(failed, {bad})


class RecordingAdapter(BaseAdapter):
    def __init__(self):
        self.locations = {}
        self.requests = []

    def send(self, request, **kwargs):
        self.requests.append(request)
        response = Response()
        response.request = request
        response.url = request.url
        response._content = b""
        response._content_consumed = True
        if request.url in self.locations:
            response.status_code = 302
            response.headers["Location"] = self.locations[request.url]
        else:
            response.status_code = 200
        return response

    def close(self):
        pass


class RequestCredentialsTest(unittest.TestCase):
    TRUSTED = "https://r1-ndr-private.ykt.cbern.com.cn/book.pdf"
    PUBLIC = "https://example.invalid/book.pdf"

    def setUp(self):
        self.session = network.TimeoutSession()
        self.session.trust_env = False
        self.adapter = RecordingAdapter()
        self.session.mount("https://", self.adapter)
        self.session.mount("http://", self.adapter)
        self.addCleanup(self.session.close)
        token = patch.object(config, "access_token", "sample-test-token")
        token.start()
        self.addCleanup(token.stop)

    def assert_anonymous(self, headers):
        self.assertNotIn("Authorization", headers)
        self.assertNotIn("X-ND-AUTH", headers)

    def test_only_trusted_https_receives_credentials(self):
        trusted_headers = network.request_headers(self.TRUSTED)
        self.assertEqual(trusted_headers["Authorization"], "Bearer sample-test-token")
        self.assertIn('id="sample-test-token"', trusted_headers["X-ND-AUTH"])

        for url in (self.PUBLIC, self.TRUSTED.replace("https:", "http:"),
                    self.TRUSTED.replace(".cn/", ".cn:8443/")):
            with self.subTest(url=url):
                self.assert_anonymous(network.request_headers(url))
                self.session.get(url, headers=trusted_headers)
                self.assert_anonymous(self.adapter.requests[-1].headers)

    def test_redirects_refresh_trusted_auth_and_drop_range_and_external_credentials(self):
        redirected = "https://r2-ndr-private.ykt.cbern.com.cn/books/book.pdf"
        self.adapter.locations = {self.TRUSTED: redirected, redirected: self.PUBLIC}
        headers = network.request_headers(self.TRUSTED)
        headers.update({"Range": "bytes=2-", "If-Range": '"v1"'})

        with patch.object(network, "request_headers", wraps=network.request_headers) as sign:
            self.session.get(self.TRUSTED, headers=headers)

        original, mirror, public = self.adapter.requests
        self.assertEqual(original.headers.get("Range"), "bytes=2-")
        sign.assert_called_once_with(redirected, "GET")
        self.assertEqual(mirror.headers["Authorization"], "Bearer sample-test-token")
        self.assertIn("X-ND-AUTH", mirror.headers)
        self.assertNotIn("Range", mirror.headers)
        self.assertNotIn("If-Range", mirror.headers)
        self.assert_anonymous(public.headers)
