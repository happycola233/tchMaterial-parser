import unittest

from src.tchmaterial_parser import api
from src.tchmaterial_parser.resolver import Options, file_matcher, resolve_many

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
        book, *audios = results
        self.assertEqual([group.kind for group in book.sections], ["book"])
        self.assertTrue(all(audio.sections[:-1] == book.sections for audio in audios))
        self.assertEqual(list(filter(file_matcher("配套音频"), results)), audios)
        self.assertTrue(any("relation_audios.json" in u for u in self.session.requested_urls))

    def test_include_audio_false_returns_only_pdf_without_audio_request(self) -> None:
        results = api.parse(URL, False, include_audio=False)
        self.assertIsNotNone(results)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].file_format, "pdf")
        self.assertEqual(results[0].sections, ())
        self.assertFalse(any("relation_audios.json" in u for u in self.session.requested_urls))

    def test_batch_options_forward_include_audio(self) -> None:
        for include_audio in (False, True):
            with self.subTest(include_audio=include_audio):
                self.session.requested_urls.clear()
                result = resolve_many([URL], Options(include_audio=include_audio))
                self.assertFalse(result.errors)
                self.assertEqual(len(result.files), 3 if include_audio else 1)
                self.assertEqual(any("relation_audios.json" in u for u in self.session.requested_urls), include_audio)


if __name__ == "__main__":
    unittest.main()
