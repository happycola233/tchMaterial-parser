"""不创建窗口、不访问网络，模拟组件检查和安装回调交错到达。"""

from unittest.mock import Mock

import pytest

from src.tchmaterial_parser.ui import media_tools as ui


@pytest.fixture
def jobs(monkeypatch):
    work, callbacks = [], []
    monkeypatch.setattr(ui.runtime, "thread_it", lambda target: work.append(target))
    monkeypatch.setattr(ui.runtime, "ui_call", lambda func, *args: callbacks.append(lambda: func(*args)))
    monkeypatch.setattr(ui, "Thread", lambda *, target, daemon: Mock(start=lambda: work.append(target)))
    monkeypatch.setattr(ui.media_tool, "find_ffmpeg", lambda: pytest.fail("不应读取本机程序"))
    monkeypatch.setattr(ui.media_tool, "install_ffmpeg", lambda *_: pytest.fail("不应发起真实安装"))

    def flush():
        while callbacks:
            callbacks.pop(0)()

    return work, flush


@pytest.fixture
def panel():
    panel = ui.MediaTools.__new__(ui.MediaTools)
    panel.title, panel.action, panel.changed = Mock(), Mock(), Mock()
    panel.omit = None
    panel.winfo_exists = Mock(return_value=True)
    return panel


def test_existing_system_component_and_late_discovery(panel, jobs, monkeypatch):
    work, flush = jobs
    monkeypatch.setattr(ui.media_tool, "find_ffmpeg", lambda: "synthetic")
    monkeypatch.setattr(ui.media_tool, "get_package", lambda: pytest.fail("已找到组件，不能再发起安装"))
    panel._check()
    assert len(work) == 1
    work.pop()()
    panel.changed.assert_not_called()
    flush()
    panel.changed.assert_called_once()
    assert panel.ready and panel.package is None
    panel._check()
    work.pop()()
    panel.winfo_exists.return_value = False
    flush()
    panel.changed.assert_called_once()


def test_unsupported_system_can_recheck_without_downloading(panel, jobs, monkeypatch):
    work, flush = jobs
    monkeypatch.setattr(ui.media_tool, "find_ffmpeg", Mock(side_effect=[None, "synthetic"]))
    monkeypatch.setattr(ui.media_tool, "get_package", lambda: None)
    panel._check()
    work.pop()()
    flush()
    assert not panel.ready and panel.package is None
    panel.action.configure.assert_called_with(text="重新检查", state="normal")
    panel._action()
    work.pop()()
    flush()
    assert panel.ready


@pytest.fixture
def dialog():
    dialog = ui._Installer.__new__(ui._Installer)
    dialog.bar, dialog.status, dialog.install, dialog.stop = Mock(), Mock(), Mock(), Mock()
    dialog.panel, dialog.master, dialog.destroy = Mock(), Mock(), Mock()
    dialog.winfo_exists = Mock(return_value=True)
    dialog.cancel = None
    return dialog


def test_cancel_stops_progress_and_waits_for_cleanup(dialog, jobs, monkeypatch):
    work, flush = jobs

    def install(cancel, progress):
        assert cancel.is_set()
        progress(1, 2)
        raise ui.media_tool.MediaToolError("已取消")

    monkeypatch.setattr(ui.media_tool, "install_ffmpeg", install)
    dialog._start()
    cancel = dialog.cancel
    dialog._close()
    assert cancel.is_set()
    dialog.destroy.assert_not_called()
    work.pop()()
    flush()
    dialog.destroy.assert_called_once()
    dialog.panel._checked.assert_not_called()
    dialog.bar.configure.assert_called_once_with(value=0)


def test_error_keeps_dialog_for_retry_without_discarding_selection(dialog, jobs, monkeypatch):
    work, flush = jobs
    attempts = 0

    def install(_cancel, progress):
        nonlocal attempts
        attempts += 1
        progress(1, 2)
        if attempts == 1:
            raise ui.media_tool.MediaToolError("组件校验失败")
        progress(2, 2)
        return "synthetic"

    monkeypatch.setattr(ui.media_tool, "install_ffmpeg", install)
    dialog._start()
    work.pop()()
    flush()
    dialog.destroy.assert_not_called()
    dialog.status.configure.assert_called_with(text="组件校验失败")
    dialog.install.configure.assert_called_with(text="重试安装", state="normal")
    assert dialog.cancel is None
    dialog._start()
    work.pop()()
    flush()
    dialog.bar.configure.assert_called_with(value=100)
    dialog.panel._checked.assert_called_once_with(True, None)
    dialog.destroy.assert_called_once()


def test_destroyed_parent_discards_install_callbacks(dialog, jobs, monkeypatch):
    work, flush = jobs

    def install(_cancel, progress):
        progress(1, 2)
        return "synthetic"

    monkeypatch.setattr(ui.media_tool, "install_ffmpeg", install)
    dialog._start()
    work.pop()()
    dialog.master.winfo_exists.return_value = False
    dialog.winfo_exists.return_value = False
    dialog._destroyed(Mock(widget=dialog))
    assert dialog.cancel.is_set()
    flush()
    dialog.panel._checked.assert_not_called()
    dialog.master.grab_set.assert_not_called()
    dialog.bar.configure.assert_called_once_with(value=0)
