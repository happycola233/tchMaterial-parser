# -*- coding: utf-8 -*-
"""下载任务生命周期。主线程只读取进度，传输线程不依赖 Tk 或控制台。"""

import os
from collections import Counter, deque
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Condition, Event
from typing import TypedDict

from ..models import ResourceInfo
from .paths import filename_key, remember_download


class TransferPause(Event):
    """暂停中的传输保留响应和临时文件，抵达安全停点后才让出下载名额。"""

    queue: "DownloadQueue | None" = None
    waiting = False


class Task(TypedDict):
    download_url: str
    save_path: str
    title: str
    downloaded_size: int
    total_size: int
    finished: bool
    failed_reason: str | None
    login_required: bool
    submission: int
    skipped: bool
    stopped: bool
    phase: str
    cancel: Event
    pause: TransferPause
    chapters: list[dict] | None
    speed: float
    attempt: int
    started_at: datetime | None
    error_details: str | None
    stream: str
    quality: int
    segment_index: int
    segment_count: int
    last_received: float
    overwrite: bool
    resource: ResourceInfo | None
    kind: str
    note: str


def create_download_state(url: str, save_path: str) -> Task:
    return Task(
        download_url=url, save_path=save_path, title=os.path.basename(save_path), downloaded_size=0, total_size=0,
        finished=False, failed_reason=None, login_required=False, submission=0, skipped=False, stopped=False,
        phase="排队中", cancel=Event(), pause=TransferPause(), chapters=None, speed=0, attempt=1,
        started_at=None, error_details=None, stream="", quality=0, overwrite=True, resource=None,
        kind="download", note="", segment_index=0, segment_count=0, last_received=0,
    )


def task_status(state: Task) -> str:
    if state.get("kind") == "parse":
        return "解析失败"
    if state["finished"]:
        if state["failed_reason"]:
            return "下载失败"
        if state.get("stopped"):
            return "已停止"
        if state.get("skipped"):
            return "已存在"
        return "已完成"
    if state.get("cancel") and state["cancel"].is_set():
        return "正在停止"
    if pause := state.get("pause"):
        if pause.is_set():
            return "已暂停"
        if isinstance(pause, TransferPause) and pause.waiting:
            return "排队中"
    return state.get("phase", "排队中")


def batch_percent(states: list[Task], cleared: int = 0) -> float:
    # 未知文件大小也能正确统计。失败、停止均属于处理结束，并不等于下载成功。
    total = len(states) + cleared
    return 100 * (sum(t["finished"] for t in states) + cleared) / total if total else 0.0


def download_summary(states: list[Task]) -> str:
    counts = Counter(task_status(state) for state in states)
    finished = sum(state["finished"] for state in states)
    parts = [f"已结束 {finished}/{len(states)}"]
    for status in ("正在停止", "已暂停", "已完成", "已存在", "下载失败", "解析失败", "已停止"):
        if counts[status]:
            parts.append(f"{status} {counts[status]}")
    return " · ".join(parts)


def stop_tasks(states: list[Task]) -> None:
    for state in states:
        if not state["finished"]:
            state["cancel"].set()
    _reschedule(states)


def pause_tasks(states: list[Task], paused: bool) -> None:
    for state in states:
        if not state["finished"]:
            if paused:
                state["pause"].set()
            else:
                state["pause"].clear()
    _reschedule(states)


def _reschedule(states: list[Task]) -> None:
    # 先改完所有标志再调度，避免 “暂停全部” 期间意外启动下一项。
    for queue in {state["pause"].queue for state in states}:
        if queue is not None:
            queue.reschedule()


class DownloadQueue:
    """队列空闲后重新统计。运行中追加的文件共用并发上限、进度和暂停操作。"""

    # 仅暂停了正在传输的文件才需要额外线程，未开始的任务不占线程、连接或文件句柄。
    _CONCURRENT = 3
    _MAX_OPEN = 32

    def __init__(self):
        self.history: list[Task] = []
        self.batch: list[Task] = []
        self.cleared_in_batch = 0
        self._worker: ThreadPoolExecutor | None = None
        self._idle = Condition()
        self._waiting: deque[Task] = deque()
        self._open = 0
        self._parked: dict[TransferPause, Event] = {}
        self._submission = 0

    @property
    def running(self) -> bool:
        with self._idle:
            return self._worker is not None

    def wait(self, timeout: float | None = None) -> None:
        with self._idle:
            self._idle.wait_for(lambda: self._worker is None, timeout)

    def clear_finished(self, tasks: Iterable[Task]) -> int:
        """只移除已结束的记录，不触碰传输、磁盘文件或用于同名核对的下载记录。"""
        removed = {id(task) for task in tasks if task["finished"]}
        if not removed:
            return 0
        before = len(self.history)
        self.history[:] = [task for task in self.history if id(task) not in removed]
        # 下载期间保留已处理的数量，清理记录不会使进度倒退，也不会让旧失败继续提示登录。
        size = len(self.batch)
        self.batch[:] = [task for task in self.batch if id(task) not in removed]
        if any(not task["finished"] for task in self.batch):
            self.cleared_in_batch += size - len(self.batch)
        else:
            self.cleared_in_batch = 0
        return before - len(self.history)

    def record_errors(self, pages: list[str], errors: dict[str, str]) -> None:
        """再次解析后只更新本轮涉及的页面，保留其他页面的错误。"""
        attempted = set(pages) | errors.keys()
        self.history[:] = [
            task for task in self.history
            if not (task["kind"] == "parse" and task["download_url"] in attempted)
        ]
        for url, reason in errors.items():
            task = create_download_state(url, "")
            task.update(kind="parse", title="资源页面解析失败", finished=True, failed_reason=reason)
            self.history.append(task)

    def start(self, targets: list[tuple[ResourceInfo, str]], *, replace: frozenset[str] = frozenset()) -> list[Task]:
        self._submission += 1
        states: list[Task] = []
        for resource, path in targets:
            task = create_download_state(resource.url, path)
            # 仅授权确认时已经存在的文件。排队期间出现的新文件仍需受原子防覆盖保护。
            overwrite = path in replace and os.path.isfile(path) and not os.path.islink(path)
            task.update(resource=resource, submission=self._submission, chapters=resource.chapters,
                        total_size=resource.size, quality=resource.quality, stream=resource.stream,
                        overwrite=overwrite, note=resource.note)
            if not overwrite and os.path.isfile(path):
                task.update(skipped=True, finished=True)
            states.append(task)
        # 先登记所有排队任务，快速完成的线程也不会漏算尚未启动的任务。
        self.history.extend(states)
        self._run(states)
        return states

    def retry(self, states: list[Task]) -> None:
        if self.running:
            return
        pending = []
        reserved = set()
        for task in states:
            if task["kind"] == "parse" or not task["finished"] or not (task["failed_reason"] or task["stopped"]):
                continue
            path = task["save_path"]
            task["login_required"] = False
            key = filename_key(os.path.abspath(path))
            if key in reserved:
                task["failed_reason"] = "同一保存位置的另一条任务已加入重试，请查看该任务的结果。"
                continue
            # 第一次另存为时的覆盖授权不能自动沿用到下一次重试。
            if os.path.lexists(path):
                task["failed_reason"] = "目标位置已有文件。请重新选择保存位置，以免覆盖已有内容。"
                continue
            reserved.add(key)
            task.update(downloaded_size=0, total_size=0, finished=False, failed_reason=None, stopped=False,
                        phase="排队中", speed=0, attempt=task["attempt"] + 1, started_at=None, error_details=None,
                        overwrite=False, segment_index=0, segment_count=0, last_received=0)
            task["cancel"].clear()
            task["pause"].clear()
            pending.append(task)
        if pending:
            self._run(pending)

    def _run(self, states: list[Task]) -> None:
        pending = [state for state in states if not state["finished"]]
        # 追加和最后一项退出必须互斥，避免任务交给一个刚刚关闭的线程池。
        with self._idle:
            if self._worker is None:
                self.batch = states.copy()
                self.cleared_in_batch = 0
                if not pending:
                    return
                self._worker = ThreadPoolExecutor(max_workers=self._MAX_OPEN, thread_name_prefix="transfer")
            else:
                self.batch.extend(states)
            for task in pending:
                task["pause"].queue = self
            self._waiting.extend(pending)
            self._dispatch()

    def reschedule(self) -> None:
        with self._idle:
            # 排队中的任务尚未创建文件，可以立即取消，不必等传输线程空闲。
            waiting = deque()
            for task in self._waiting:
                if task["cancel"].is_set():
                    task.update(stopped=True, finished=True)
                    task["pause"].queue = None
                else:
                    waiting.append(task)
            self._waiting = waiting
            self._dispatch()

    def park(self, pause: TransferPause, cancel: Event) -> None:
        with self._idle:
            # 用户点继续后仍可能要等其他下载让出名额。等到真正恢复时才显示原来的传输阶段。
            pause.waiting = True
            self._parked[pause] = cancel
            self._dispatch()
            self._idle.wait_for(lambda: pause not in self._parked)
            pause.waiting = False

    def _dispatch(self) -> None:
        """持有 _idle 时调用。优先恢复已打开的响应，再按入队顺序启动未暂停的任务。"""
        if self._worker is None:
            return
        free = self._CONCURRENT - (self._open - len(self._parked))
        for pause, cancel in tuple(self._parked.items()):
            if cancel.is_set() or (free > 0 and not pause.is_set()):
                del self._parked[pause]
                free -= 1
                self._idle.notify_all()
        while free > 0 and self._open < self._MAX_OPEN and self._waiting:
            index = next((i for i, task in enumerate(self._waiting) if not task["pause"].is_set()), None)
            if index is None:
                break
            task = self._waiting[index]
            del self._waiting[index]
            self._open += 1
            free -= 1
            self._worker.submit(self._transfer, task)
        if not self._open and not self._waiting:
            self._worker.shutdown(wait=False)
            self._worker = None
            self._idle.notify_all()

    def _transfer(self, task: Task) -> None:
        try:
            _download(task)
        finally:
            with self._idle:
                task["pause"].queue = None
                self._open -= 1
                self._dispatch()


def _download(task: Task) -> None:
    try:
        from . import transfer

        resource = task["resource"]
        if task["pause"].is_set() and (queue := task["pause"].queue):
            queue.park(task["pause"], task["cancel"])
        if task["cancel"].is_set():
            task.update(stopped=True, finished=True)
            return
        if resource and resource.mapping_url and (not task["chapters"] or task["attempt"] > 1):
            from ..api import load_outline

            # 书签在下载时按当前登录状态解析，补充登录信息后可重试。
            chapters, note = load_outline(resource.mapping_url, task["cancel"])
            task["chapters"] = chapters
            task["note"] = note
        transfer.download_file(task["download_url"], task["save_path"], task["chapters"], task)
        if resource and task["finished"] and not task["failed_reason"] and not task["stopped"]:
            # 读不到页码时保存的是原件。下次选择原件可以跳过，要求书签时仍可重新尝试。
            if resource.has_outline and not task["chapters"]:
                resource = resource._replace(mapping_url="", chapters=[])
            remember_download(resource, task["save_path"])
    except Exception as error:
        from ..network import redact_sensitive

        # 每项独立上报，即使有任务失败，剩余文件也应继续。
        task.update(finished=True, failed_reason=redact_sensitive(str(error)))
