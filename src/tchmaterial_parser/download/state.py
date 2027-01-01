# -*- coding: utf-8 -*-
"""下载任务的进度、控制信号和结果。内部状态不依赖显示文案。"""

import os
from collections.abc import Callable
from datetime import datetime
from enum import Enum
from threading import Event
from typing import TypedDict

from ..models import BookmarkStatus, ResourceInfo
from .paths import DownloadTarget


class Status(Enum):
    QUEUED = "queued"
    CONNECTING = "connecting"
    RESUMING = "resuming"
    DOWNLOADING = "downloading"
    MERGING = "merging"
    BOOKMARKS = "bookmarks"
    PAUSED = "paused"
    STOPPING = "stopping"
    STOPPED = "stopped"
    SKIPPED = "skipped"
    COMPLETED = "completed"
    FAILED = "failed"
    PARSE_FAILED = "parse_failed"


STATUS_LABELS = {
    Status.QUEUED: "排队中", Status.CONNECTING: "正在连接", Status.RESUMING: "正在续传",
    Status.DOWNLOADING: "下载中", Status.MERGING: "正在合并", Status.BOOKMARKS: "写入书签",
    Status.PAUSED: "已暂停", Status.STOPPING: "正在停止", Status.STOPPED: "已停止",
    Status.SKIPPED: "已存在", Status.COMPLETED: "已完成", Status.FAILED: "下载失败",
    Status.PARSE_FAILED: "解析失败",
}


class TransferPause(Event):
    """正在传输时，抵达安全停点后才让出队列名额。独立调用无需调度器。"""

    park: Callable[["TransferPause", Event], None] | None = None
    reschedule: Callable[[], None] | None = None
    waiting = False

    def wait_for_slot(self, cancel: Event) -> None:
        while self.is_set() and not cancel.is_set():
            if self.park is not None:
                self.park(self, cancel)
            else:
                cancel.wait(0.1)

    def detach(self) -> None:
        self.park = self.reschedule = None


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
    phase: Status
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
    target: DownloadTarget | None
    resource: ResourceInfo | None
    kind: str
    note: str
    bookmarks: BookmarkStatus


def create_download_state(url: str, save_path: str) -> Task:
    return Task(
        download_url=url, save_path=save_path, title=os.path.basename(save_path), downloaded_size=0, total_size=0,
        finished=False, failed_reason=None, login_required=False, submission=0, skipped=False, stopped=False,
        phase=Status.QUEUED, cancel=Event(), pause=TransferPause(), chapters=None, speed=0, attempt=1,
        started_at=None, error_details=None, stream="", quality=0, overwrite=True, target=None, resource=None,
        kind="download", note="", bookmarks="none", segment_index=0, segment_count=0, last_received=0,
    )


def finish_task(task: Task, *, error: str | None = None, stopped: bool = False, skipped: bool = False) -> None:
    # 终态一次写入，界面不能先读到“完成”，随后才拿到失败原因。
    task.update({"speed": 0, "failed_reason": error, "stopped": stopped, "skipped": skipped, "finished": True})


def needs_login(task: Task) -> bool:
    """仅对已经失败且登录可重试的任务提示登录。"""
    return task["login_required"] and bool(task["failed_reason"])


def task_state(task: Task) -> Status:
    # 旧脚本的进度快照可能只含完成标志和失败原因。
    if task.get("kind") == "parse":
        return Status.PARSE_FAILED
    if task["finished"]:
        if task.get("failed_reason"):
            return Status.FAILED
        if task.get("stopped"):
            return Status.STOPPED
        return Status.SKIPPED if task.get("skipped") else Status.COMPLETED
    if task.get("cancel") and task["cancel"].is_set():
        return Status.STOPPING
    if pause := task.get("pause"):
        if pause.is_set():
            return Status.PAUSED
        if isinstance(pause, TransferPause) and pause.waiting:
            return Status.QUEUED
    return task.get("phase", Status.QUEUED)


def task_status(task: Task) -> str:
    return STATUS_LABELS[task_state(task)]
