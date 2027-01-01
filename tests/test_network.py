import json
import unittest
from unittest.mock import patch

from requests import ReadTimeout, Response
from requests.adapters import BaseAdapter

from src.tchmaterial_parser import api, auth, config, network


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

    def test_timeout_does_not_block_resolution_of_the_next_page(self):
        bad = "https://basic.smartedu.cn/tchMaterial/detail?contentId=bad"
        good = "https://basic.smartedu.cn/tchMaterial/detail?contentId=good"
        with patch.object(api, "session", self.session):
            failed = api.resolve_page(bad)
            resolved = api.resolve_page(good)
        self.assertIn(bad, failed.errors)
        self.assertFalse(failed.files)
        self.assertFalse(resolved.errors)
        self.assertEqual([resource.url for resource in resolved.files], ["https://example.com/book.pdf"])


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

    def test_public_video_and_segments_never_receive_auth(self):
        playlist = "https://v3.ykt.cbern.com.cn/65/video/lesson.m3u8"
        segment = "https://v3.ykt.cbern.com.cn/65/video/0.ts"
        self.adapter.locations = {self.TRUSTED: playlist, playlist: segment}
        self.session.get(self.TRUSTED, headers=network.request_headers(self.TRUSTED))
        self.assertEqual(len(self.adapter.requests), 3)
        for request in self.adapter.requests[1:]:
            self.assert_anonymous(request.headers)
            self.assert_anonymous(network.request_headers(request.url))

    def test_playback_redirect_keeps_only_the_players_auth_header(self):
        other = "https://r2-ndr-private.ykt.cbern.com.cn/lesson/first.ts"
        self.adapter.locations = {self.TRUSTED: other}
        with patch.object(config, "mac_key", "sample-test-key"):
            headers = network.request_headers(self.TRUSTED, purpose="playback")
            self.session.get(self.TRUSTED, headers=headers)
        first, second = self.adapter.requests
        for request in (first, second):
            self.assertNotIn("Authorization", request.headers)
            self.assertIn('id="sample-test-token"', request.headers["X-ND-AUTH"])
        self.assertNotEqual(first.headers["X-ND-AUTH"], second.headers["X-ND-AUTH"])
        with patch.object(config, "access_token", ""):
            self.assert_anonymous(network.request_headers(self.TRUSTED, purpose="playback"))

    def test_attachments_and_outlines_only_need_bearer_for_guest_and_legacy_credentials(self):
        for purpose in ("attachment", "outline"):
            with self.subTest(purpose=purpose), patch.object(config, "mac_key", "example-key"):
                headers = network.request_headers(self.TRUSTED, purpose=purpose)
                self.assertNotIn("Authorization", headers)
                self.assertIn('id="sample-test-token"', headers["X-ND-AUTH"])
                self.assert_anonymous(network.request_headers(self.PUBLIC, purpose=purpose))
            for token in ("", "sample-test-token"):
                credentials = auth.TokenCredentials(token)
                with self.subTest(purpose=purpose, token=token), patch.object(config, "current_credentials", return_value=credentials):
                    headers = network.request_headers(self.TRUSTED, purpose=purpose)
                    expected_id = token or "0"
                    self.assertEqual(headers["Authorization"], f"Bearer {expected_id}")
                    self.assertEqual(headers["X-ND-AUTH"], f'MAC id="{expected_id}",nonce="0",mac="0"')

    def test_same_host_redirect_drops_legacy_bearer_if_credentials_change(self):
        self.adapter.locations = {self.TRUSTED: self.TRUSTED + "?redirect=1"}
        with patch.object(config, "mac_key", None):
            headers = network.request_headers(self.TRUSTED)
        with patch.object(config, "mac_key", "example-key"):
            self.session.get(self.TRUSTED, headers=headers)
        original, redirected = self.adapter.requests
        self.assertIn("Authorization", original.headers)
        self.assertNotIn("Authorization", redirected.headers)
        self.assertIn('id="sample-test-token"', redirected.headers["X-ND-AUTH"])

    def test_only_explicit_download_requests_use_the_local_credentials(self):
        self.assert_anonymous(network.headers)
        self.session.get(self.TRUSTED, headers=network.headers)
        self.assert_anonymous(self.adapter.requests[0].headers)
        self.assertTrue(network.is_trusted_auth_url("https://basic.smartedu.cn:443/"))
        self.assertTrue(network.is_trusted_auth_url("https://YKT.CBERN.COM.CN/"))
        for url in (
            None, "", "http://basic.smartedu.cn", "https://basic.smartedu.cn:invalid/",
            "https://basic.smartedu.cn.example.invalid/", "https://other.invalid@basic.smartedu.cn/",
            "https://bad..ykt.cbern.com.cn/", "https://basic.smartedu.\ncn/",
            "https://bad.ykt.cbern.com.cn:444/",
        ):
            with self.subTest(url=url):
                self.assertFalse(network.is_trusted_auth_url(url))

    def test_redirect_to_external_site_never_restores_auth_at_a_later_hop(self):
        final = "https://basic.smartedu.cn/return"
        self.adapter.locations = {self.TRUSTED: self.PUBLIC, self.PUBLIC: final}
        headers = network.request_headers(self.TRUSTED)
        response = self.session.get(self.TRUSTED, headers=headers, allow_redirects=False)
        self.assert_anonymous(response.next.headers)
        self.session.get(self.TRUSTED, headers=headers)
        for request in self.adapter.requests[-2:]:
            self.assert_anonymous(request.headers)

    def test_signed_request_uses_one_consistent_snapshot_and_resigns_at_redirect(self):
        redirected = "https://r2-ndr-private.ykt.cbern.com.cn/other.pdf?source=test"
        credentials = auth.TokenCredentials("fake-test", "fake-key", -2)
        self.adapter.locations = {self.TRUSTED: redirected}
        with patch.object(config, "current_credentials", return_value=credentials) as snapshot, \
             patch.object(auth, "generate_nonce", return_value="1:SYNTHETIC"):
            self.session.get(self.TRUSTED, headers=network.request_headers(self.TRUSTED))

        self.assertEqual(snapshot.call_count, 2)
        for request in self.adapter.requests:
            self.assertNotIn("Authorization", request.headers)
            self.assertEqual(request.headers["X-ND-AUTH"], auth.build_nd_auth(
                request.url, "GET", *credentials, nonce="1:SYNTHETIC",
            ))
        self.assertNotEqual(*(request.headers["X-ND-AUTH"] for request in self.adapter.requests))


class RedactionTest(unittest.TestCase):
    def test_redacts_previous_credentials_and_query_params_after_account_changes(self):
        lines = [
            "https://example.invalid/file?accessToken=old-test-one&catalog=books&mac_key=old-test-two",
            "https://example.invalid/file?access_token=old-test-three&X-Amz-Signature=old-test-four",
            "https://example.invalid/file?access%5Ftoken=old-test-percent&jwt=old-test-temporary",
            "https://example.invalid/file?authToken=old-test-key&ticket=old-test-ticket",
            json.dumps(json.dumps({"access_token": "old-test-encoded", "mac_key": "old-test-mac"})),
            "https://old-test-user:old-test-password@example.invalid/file?signature=old-test-five",
            'X-ND-AUTH: MAC id="old-test-six",nonce="test",mac="old-test-seven"',
            "{'Authorization': 'Bearer old-test-eight'}",
            '{"mac_key": "old-test-nine", "refresh_token": "old-test-ten"}',
            "Cookie: session=old-test-cookie; other=old-test-other",
            'Invalid header: MAC id="old-test-id",nonce="1",mac="old-test-mac"',
            "request failed (Bearer old-test-bearer)",
        ]
        with patch.object(config, "current_credentials", return_value=auth.TokenCredentials("")):
            result = network.redact_sensitive("\n".join(lines))
        self.assertNotIn("old-test", result)
        self.assertIn("catalog=books", result)
        self.assertIn("example.invalid/file", result)
        self.assertIn("<已隐藏>", result)

    def test_redacts_current_credentials_in_paths_and_encoded_exceptions(self):
        creds = auth.TokenCredentials("fake-test+one", "fake-test/key")
        with patch.object(config, "current_credentials", return_value=creds):
            original = "failed fake-test+one.pdf, fake-test/key, fake-test%2Bone, fake-test%2Fkey"
            self.assertNotIn("fake-test", network.redact_sensitive(original))
            ordinary = "https://example.invalid/file.pdf?contentId=123&contentType=assets_document"
            self.assertEqual(network.redact_sensitive(ordinary), ordinary)
