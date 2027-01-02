# -*- coding: utf-8 -*-
"""窗口缩放和线程调度。后台网络线程不直接调用 Tcl/Tk。"""

import queue
import sys
import threading
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk
from typing import TYPE_CHECKING
from weakref import ref

if TYPE_CHECKING:
    # 运行时只由 bind_root 绑定应用主窗口，导入模块时不创建窗口。
    root = tk.Tk()
ui_scale = 1.0
app_closing = False
exit_requested = False
animations = True
_callbacks: queue.SimpleQueue[tuple[Callable, tuple, dict]] = queue.SimpleQueue()
_hidden_modals: set[tk.Toplevel] = set()


def bind_root(window: tk.Tk) -> None:
    global root, app_closing, exit_requested
    root, app_closing = window, False
    exit_requested = False
    _hidden_modals.clear()
    # Tk 选完下拉项会顺便全选输入框文本。只读筛选器保留焦点，无需编辑选区。
    window.bind_class("TCombobox", "<<ComboboxSelected>>", _finish_choice, add="+")
    if sys.platform == "win32":
        # Tk 工单 ed6c3a。以实际加载的 Tk 为准，同一 Python 版本可能捆绑不同补丁。
        version = window.tk.call("package", "provide", "Tk")
        fixed = "9.0.5" if tk.TkVersion >= 9 else "8.6.19"
        if window.tk.call("package", "vcompare", version, fixed) < 0:
            window.bind_class("Toplevel", "<Unmap>", _suspend_modal, add="+")
            window.bind_class("Toplevel", "<Destroy>", lambda e: _hidden_modals.discard(e.widget), add="+")
        window.bind_class("Toplevel", "<Map>", _resume_modal, add="+")
    window.after(25, _drain)


def _finish_choice(event: tk.Event) -> None:
    if isinstance(event.widget, ttk.Combobox) and event.widget.instate(["readonly"]):
        event.widget.selection_clear()


def _suspend_modal(event: tk.Event) -> None:
    # Win+D 会先隐藏对话框。此时继续独占输入，旧版 Tk 会拦截发给主窗口的 SC_RESTORE。
    dialog = event.widget
    if isinstance(dialog, tk.Toplevel) and dialog.grab_status() == "local":
        _hidden_modals.add(dialog)
        dialog.grab_release()


def dialog_owner(window: tk.Misc) -> tk.Tk | tk.Toplevel:
    """沿 Tk 的父子关系找到这组对话框所属的独立窗口。"""
    owner = window.winfo_toplevel()
    while isinstance(owner, tk.Toplevel) and owner.transient():
        owner = owner.master.winfo_toplevel()
    return owner


def restore_grab(child: tk.Toplevel, parent: tk.Misc) -> None:
    if child in _hidden_modals and isinstance(parent, tk.Toplevel) and not parent.winfo_ismapped():
        # 显示桌面期间关闭最上层窗口，等父窗口重新显示再接管输入。
        _hidden_modals.add(parent)
    else:
        parent.grab_set()


def _resume_modal(event: tk.Event) -> None:
    dialog = event.widget
    if not isinstance(dialog, tk.Toplevel):
        return
    suspended = dialog in _hidden_modals
    _hidden_modals.discard(dialog)
    # Windows 可能先还原中间一层。只还原它所属的窗口，从下载管理打开的
    # 登录管理不能把主窗口一同唤起。
    owner = dialog_owner(dialog)
    if owner is not dialog and owner.state() == "iconic":
        owner.deiconify()
    if suspended and not has_grab():
        dialog.grab_set()
        (dialog.focus_lastfor() or dialog).focus_set()


def scaled(size: float) -> int:
    return round(size * ui_scale)


def has_grab() -> bool:
    # 下拉框的临时窗口由 Tcl 创建，在 Tkinter 的控件树里找不到，grab_current() 会抛 KeyError。
    return bool(_hidden_modals or root.tk.call("grab", "current", str(root)))


def has_focus(widget: tk.Widget) -> bool:
    return str(widget.tk.call("focus", "-displayof", str(widget))) == str(widget)


def thread_it(func: Callable, *args, **kwargs) -> None:
    """仅用于可中断的目录和界面请求，文件写入由下载队列负责等待清理。"""
    threading.Thread(target=func, args=args, kwargs=kwargs, daemon=True).start()


def ui_call(func: Callable, *args, **kwargs) -> None:
    if app_closing:
        return
    if threading.current_thread() is threading.main_thread():
        root.after_idle(lambda: not app_closing and func(*args, **kwargs))
    else:
        _callbacks.put((func, args, kwargs))


def ui_callback(widget: tk.Misc, method: Callable) -> Callable:
    """后台线程只持有弱引用，窗口关闭后丢弃尚未处理的结果。"""
    target = ref(widget)

    def deliver(*args):
        owner = target()
        if owner is not None and owner.winfo_exists():
            method(owner, *args)

    return lambda *args: ui_call(deliver, *args)


def _drain() -> None:
    # 每帧限制回调数，批量解析结束时仍能立即处理窗口操作。
    for _ in range(40):
        if app_closing:
            return
        try:
            callback, args, kwargs = _callbacks.get_nowait()
        except queue.Empty:
            break
        try:
            callback(*args, **kwargs)
        except Exception as error:
            root.report_callback_exception(type(error), error, error.__traceback__)
    if not app_closing:
        root.after(25, _drain)
