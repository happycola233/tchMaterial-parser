import ctypes
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, Mock

import pytest

from src.tchmaterial_parser.ui import theme


@pytest.mark.parametrize("flags, window, text, apps_use_light, expected", [
    # COLORREF 按 0x00BBGGRR 存储。高对比度配色优先于常规应用主题。
    (0x7F, 0x000000, 0xFFFFFF, 1, "dark"), # 夜空
    (0x7F, 0xEFFAFF, 0x3D3D3D, 0, "light"), # 沙漠
    (0x01, 0xFF0000, 0x0000FF, 1, "dark"), # 自定义蓝底红字
    (0x7E, 0xFFFFFF, 0x000000, 0, "dark"), # 未开启高对比度
    (0x7E, 0x000000, 0xFFFFFF, 1, "light"),
    (0x01, 0x000000, 0x000000, 1, "light"), # 无法分辨亮度
    (None, 0xFFFFFF, 0x000000, 0, "dark"), # 系统查询失败
])
def test_windows_system_theme(monkeypatch, flags, window, text, apps_use_light, expected):
    def get_high_contrast(action, size, data, options):
        assert action == 0x42
        if flags is None:
            return 0
        # HIGHCONTRASTW 的前两个字段分别为 cbSize 和 dwFlags。
        fields = ctypes.cast(data, ctypes.POINTER(ctypes.c_uint32))
        assert fields[0] == size == 8 + ctypes.sizeof(ctypes.c_void_p)
        fields[1] = flags
        return 1

    user32 = Mock()
    user32.SystemParametersInfoW.side_effect = get_high_contrast
    user32.GetSysColor.side_effect = {5: window, 8: text}.__getitem__
    winreg = MagicMock()
    winreg.QueryValueEx.return_value = (apps_use_light, 4)
    monkeypatch.setattr(theme, "os_name", "Windows")
    monkeypatch.setattr(theme, "winreg", winreg)
    monkeypatch.setattr(theme, "ctypes", ctypes)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32), raising=False)
    monkeypatch.setattr(theme, "win32con", SimpleNamespace(
        SPI_GETHIGHCONTRAST=0x42, HCF_HIGHCONTRASTON=1, COLOR_WINDOW=5, COLOR_WINDOWTEXT=8,
    ))

    assert theme.detect_system_theme() == expected
    if flags is None or not (flags & 1):
        user32.GetSysColor.assert_not_called()
    if flags and flags & 1 and window != text:
        winreg.OpenKey.assert_not_called()
    else:
        winreg.QueryValueEx.assert_called_once_with(ANY, "AppsUseLightTheme")
