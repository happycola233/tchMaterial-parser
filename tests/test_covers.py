"""模拟封面服务器和本地缓存，检查缩略图的裁剪、复用与重试。"""

import hashlib
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

from PIL import Image
import pytest
from requests import Response, Timeout

from src.tchmaterial_parser import covers


URL = "https://example.invalid/book.png"
FIRST_PAGE = "https://example.invalid/edu_product/esp/assets/book.t/zh-CN/1/transcode/image/1.jpg"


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


@pytest.mark.parametrize("width", [690, 721, 740])
def test_replaces_cached_spread_with_the_right_hand_front_cover(monkeypatch, width):
    spread = Image.new("RGB", (width, 500), "red")
    spread.paste("blue", (width // 2, 0, width, 500))
    # 旧版会把封底和正封一起缩小，缓存画布的尺寸与新版相同。
    path = covers.cache_dir() / "covers" / (hashlib.sha256(FIRST_PAGE.encode()).hexdigest() + ".png")
    path.parent.mkdir(parents=True)
    covers.fit_cover_image(spread, covers.THUMBNAIL).save(path)

    data = BytesIO()
    spread.save(data, "JPEG")
    get = Mock(return_value=response(data.getvalue()))
    monkeypatch.setattr(covers.session, "get", get)

    image = covers.load_cover(FIRST_PAGE)
    assert image.size == covers.THUMBNAIL
    left, top, right, bottom = image.getbbox()
    assert (top, bottom) == (0, image.height)
    assert abs(left - (image.width - right)) <= 1
    assert image.getpixel((left + 10, image.height // 2))[2] > 240
    assert covers.load_cover(FIRST_PAGE).tobytes() == image.tobytes()
    assert get.call_count == 1


@pytest.mark.parametrize(("url", "size", "orientation"), [
    (URL, (720, 500), 1),  # 独立封面，比例恰好与展开图相同
    (FIRST_PAGE.replace("/assets/", "/thematic_course/"), (720, 500), 1),
    (FIRST_PAGE, (500, 720), 1),
    (FIRST_PAGE, (500, 500), 1),
    (FIRST_PAGE, (689, 500), 1),
    (FIRST_PAGE, (741, 500), 1),
    (FIRST_PAGE, (1320, 500), 1),  # 横版开本
    (FIRST_PAGE, (720, 500), 6),  # 按 EXIF 方向校正后是单张竖版封面
])
def test_keeps_non_spread_covers_intact(monkeypatch, url, size, orientation):
    source = Image.new("RGB", size, "red")
    source.paste("blue", (size[0] // 2, 0, *size))
    exif = source.getexif()
    exif[274] = orientation
    data = BytesIO()
    source.save(data, "PNG", exif=exif)
    monkeypatch.setattr(covers.session, "get", Mock(return_value=response(data.getvalue())))

    image = covers.load_cover(url)
    left, top, right, bottom = image.getbbox()
    assert image.getpixel((left + 5, top + 5)) == (255, 0, 0, 255)
    assert image.getpixel((right - 5, bottom - 5)) == (0, 0, 255, 255)
    if orientation == 6:
        assert right - left < bottom - top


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
