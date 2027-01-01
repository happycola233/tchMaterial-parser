import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch, tmp_path):
    # 目录、封面和下载历史不能读写本机用户数据，也不能在不同用例之间复用。
    monkeypatch.setenv("TCHMATERIAL_CACHE_DIR", str(tmp_path / "cache"))


@pytest.fixture
def run_tk(request):
    # 隔离 Tk 全局状态，并避免 pytest 切换标准流文件描述符干扰 Windows Tcl 的文件读取。
    def run(*args: str, timeout: int) -> None:
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(request.path), *args],
            capture_output=True, text=True, encoding="utf-8", timeout=timeout,
        )
        if result.returncode == 77:
            pytest.skip("当前环境没有图形显示服务，需在桌面环境或 Xvfb 中运行")
        assert result.returncode == 0, result.stdout + result.stderr

    return run


@pytest.fixture
def image_pdf():
    # 缩小版的未压缩 CMYK 图片；测试中降低读取上限，避免生成百兆测试文件。
    writer = PdfWriter()
    page = writer.add_blank_page(width=32, height=32)
    image = DecodedStreamObject()
    image.set_data(b"\x10\x20\x30\x40" * 1024)
    image.update({
        NameObject("/Type"): NameObject("/XObject"),
        NameObject("/Subtype"): NameObject("/Image"),
        NameObject("/Width"): NumberObject(32),
        NameObject("/Height"): NumberObject(32),
        NameObject("/ColorSpace"): NameObject("/DeviceCMYK"),
        NameObject("/BitsPerComponent"): NumberObject(8),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/XObject"): DictionaryObject({NameObject("/Im0"): writer._add_object(image)}),
    })
    content = DecodedStreamObject()
    content.set_data(b"q 32 0 0 32 0 0 cm /Im0 Do Q\n")
    page[NameObject("/Contents")] = writer._add_object(content)

    root = Path(__file__).resolve().parents[1] / ".tmp"
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as directory:
        path = Path(directory) / "image.pdf"
        writer.write(path)
        yield path
