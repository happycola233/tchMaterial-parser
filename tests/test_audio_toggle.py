import unittest
from unittest.mock import patch

from src.tchmaterial_parser import api
from src.tchmaterial_parser.ui import download_panel

from test_audio_parse import AUDIOS, DETAILS, FakeSession


class RecordingSession(FakeSession):
    def __init__(self, details: dict, audios: list[dict]) -> None:
        super().__init__(details, audios)
        self.requested_urls: list[str] = []

    def get(self, url: str, *args: tuple, **kwargs: dict):
        self.requested_urls.append(url)
        return super().get(url, *args, **kwargs)


URL = "https://basic.smartedu.cn/tchMaterial/detail?contentType=assets_document&contentId=book-1&catalogType=tchMaterial&subCatalog=tchMaterial"


class AudioToggleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.session = RecordingSession(DETAILS, AUDIOS)
        self.addCleanup(setattr, api, "session", api.session)
        api.session = self.session

    def test_default_still_includes_audio(self) -> None:
        results = api.parse(URL, False)
        self.assertIsNotNone(results)
        self.assertEqual(len(results), 3)
        self.assertTrue(any("relation_audios.json" in u for u in self.session.requested_urls))

    def test_include_audio_false_returns_only_pdf_without_audio_request(self) -> None:
        results = api.parse(URL, False, include_audio=False)
        self.assertIsNotNone(results)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].file_format, "pdf")
        self.assertFalse(any("relation_audios.json" in u for u in self.session.requested_urls))

    def test_parse_urls_in_background_forwards_include_audio(self) -> None:
        for include_audio in (False, True):
            with self.subTest(include_audio=include_audio):
                self.session.requested_urls.clear()
                captured: list[tuple[list, set]] = []
                with (
                    patch.object(download_panel, "thread_it", side_effect=lambda fn: fn()),
                    patch.object(download_panel, "ui_call", side_effect=lambda fn, *args: fn(*args)),
                    patch.object(download_panel, "show_parse_progress"),
                    patch.object(download_panel, "_batch_running", False),
                ):
                    download_panel.parse_urls_in_background([URL], False, lambda res, failed: captured.append((res, failed)), include_audio=include_audio)
                self.assertEqual(len(captured), 1)
                resources, failed = captured[0]
                self.assertEqual(failed, set())
                self.assertEqual(len(resources), 3 if include_audio else 1)
                self.assertEqual(
                    any("relation_audios.json" in u for u in self.session.requested_urls),
                    include_audio,
                )


if __name__ == "__main__":
    unittest.main()

