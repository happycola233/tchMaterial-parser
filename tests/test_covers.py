"""模拟封面服务器和本地缓存，验证失败不会阻止下一次加载。"""

from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

from PIL import Image
import pytest
from requests import Response, Timeout

from src.tchmaterial_parser import covers


URL = "https://example.invalid/book.png"


def response(data: bytes, status: int = 200) -> Response:
    result = Response()
    result.url = URL
    result.status_code = status
    result.raw = BytesIO(data)
    return result


@pytest.fixture
def thumbnail():
    data = BytesIO()
    Image.new("RGB", (512, 672), (15, 90, 188)).save(data, format="PNG")
    return data.getvalue()


def test_reuses_a_resized_thumbnail_and_replaces_damaged_cache(monkeypatch, thumbnail):
    get = Mock(side_effect=[response(thumbnail), response(thumbnail)])
    monkeypatch.setattr(covers.session, "get", get)
    image = covers.load_cover(URL)
    assert image.size == covers.THUMBNAIL and image.mode == "RGBA"
    path, = (covers.cache_dir() / "covers").iterdir()
    assert path.suffix == ".png"
    assert covers.load_cover(URL).tobytes() == image.tobytes()
    assert get.call_count == 1
    path.write_bytes(b"truncated")
    assert covers.load_cover(URL).tobytes() == image.tobytes()
    assert get.call_count == 2
    with Image.open(path) as cached:
        assert cached.size == covers.THUMBNAIL


@pytest.mark.parametrize("failure", [Timeout(), response(b"", 404), response(b"not an image")])
def test_retries_after_network_or_image_errors(monkeypatch, thumbnail, failure):
    get = Mock(side_effect=[failure, response(thumbnail)])
    monkeypatch.setattr(covers.session, "get", get)
    assert covers.load_cover(URL) is None
    assert not (covers.cache_dir() / "covers").exists()
    assert covers.load_cover(URL).size == covers.THUMBNAIL
    assert get.call_count == 2


def test_failed_cache_publish_does_not_hide_the_cover_or_leave_a_temporary_file(monkeypatch, thumbnail):
    monkeypatch.setattr(covers.session, "get", Mock(return_value=response(thumbnail)))
    monkeypatch.setattr(Path, "replace", Mock(side_effect=PermissionError()))
    assert covers.load_cover(URL).size == covers.THUMBNAIL
    assert not list((covers.cache_dir() / "covers").iterdir())


def test_oversized_response_is_closed_without_decoding_or_caching(monkeypatch, thumbnail):
    large = response(b"")
    large.iter_content = Mock(return_value=[thumbnail] + [b"x" * (64 * 1024)] * 128)
    monkeypatch.setattr(covers.session, "get", Mock(return_value=large))
    assert covers.load_cover(URL) is None
    assert large.raw.closed and not (covers.cache_dir() / "covers").exists()
