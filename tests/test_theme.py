import ctypes
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, Mock

import pytest

from src.tchmaterial_parser.ui import theme


@pytest.mark.parametrize("system,installed,expected", [
    ("Windows", ["Consolas", "Menlo", "Cascadia Mono"], "Cascadia Mono"),
    ("Windows", ["Consolas"], "Consolas"),
    ("Darwin", ["Consolas", "Monaco", "Menlo"], "Menlo"),
    ("Linux", ["Liberation Mono", "DejaVu Sans Mono"], "DejaVu Sans Mono"),
    ("Linux", ["Noto Sans Mono"], "Noto Sans Mono"),
    ("Darwin", [], "System Mono"),
])
def test_code_font(monkeypatch, system, installed, expected):
    monkeypatch.setattr(theme, "os_name", system)
    monkeypatch.setattr(theme.runtime, "root", object(), raising=False)
    monkeypatch.setattr(theme.runtime, "ui_scale", 1.5)
    monkeypatch.setattr(theme.tkfont, "families", lambda root: installed)
    fixed = Mock()
    fixed.return_value.actual.return_value = "System Mono"
    monkeypatch.setattr(theme.tkfont, "nametofont", fixed)
    assert theme.code_font() == (expected, -21)
    if not installed:
        fixed.assert_called_once_with("TkFixedFont", root=theme.runtime.root)
    else:
        fixed.assert_not_called()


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


@pytest.mark.parametrize("platform, interval", [("Windows", 2000), ("Darwin", 5000), ("Linux", 5000)])
def test_system_theme_watcher(monkeypatch, platform, interval):
    # 模拟系统切换，不修改测试机上的实际配置。
    pending = []
    window = SimpleNamespace(after=lambda ms, callback: pending.append((ms, callback)))
    detect = Mock(return_value="dark")
    apply = Mock()
    worker = Mock(side_effect=lambda task: task())
    ui = Mock(side_effect=lambda task, mode: task(mode))
    monkeypatch.setattr(theme.runtime, "root", window, raising=False)
    monkeypatch.setattr(theme.runtime, "exit_requested", False)
    monkeypatch.setattr(theme.runtime, "thread_it", worker)
    monkeypatch.setattr(theme.runtime, "ui_call", ui)
    monkeypatch.setattr(theme, "os_name", platform)
    monkeypatch.setattr(theme, "detect_system_theme", detect)
    monkeypatch.setattr(theme, "apply_theme", apply)
    monkeypatch.setattr(theme, "switched_theme", "system")
    monkeypatch.setattr(theme, "current_theme", "light")

    def tick():
        assert len(pending) == 1
        delay, callback = pending.pop()
        assert delay == interval
        callback()

    theme.watch_system_theme()
    tick()
    apply.assert_called_once_with("system", detected="dark")
    assert worker.call_count == ui.call_count == int(platform != "Windows")
    theme.current_theme = "dark"
    tick()
    apply.assert_called_once()
    detect.return_value = "light"
    theme.switched_theme = "dark"
    tick()
    assert detect.call_count == 2
    theme.switched_theme = "system"
    tick()
    apply.assert_called_with("system", detected="light")
    assert apply.call_count == 2
    theme.runtime.exit_requested = True
    tick()
    assert not pending and detect.call_count == 3


def test_in_flight_probe_keeps_later_manual_theme(monkeypatch):
    window, worker = Mock(), Mock()
    monkeypatch.setattr(theme.runtime, "root", window, raising=False)
    monkeypatch.setattr(theme.runtime, "exit_requested", False)
    monkeypatch.setattr(theme.runtime, "thread_it", worker)
    monkeypatch.setattr(theme.runtime, "ui_call", lambda callback, mode: callback(mode))
    monkeypatch.setattr(theme, "os_name", "Linux")
    monkeypatch.setattr(theme, "switched_theme", "system")
    monkeypatch.setattr(theme, "current_theme", "light")
    monkeypatch.setattr(theme, "detect_system_theme", lambda: "dark")
    monkeypatch.setattr(theme, "apply_theme", Mock())
    theme.watch_system_theme()
    window.after.call_args.args[1]()
    window.after.assert_called_once()
    theme.switched_theme = "light"
    worker.call_args.args[0]()
    theme.apply_theme.assert_not_called()
    assert window.after.call_count == 2
