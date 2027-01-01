from pathlib import Path
from contextlib import ExitStack
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from src.tchmaterial_parser.api import ResourceInfo
from src.tchmaterial_parser.download import manager, transfer


PDF_BYTES = b"%PDF-1.4\n%%EOF"


class DownloadBatchTest(unittest.TestCase):
    def setUp(self):
        self.context = ExitStack()
        self.addCleanup(self.context.close)
        self.queue = manager.DownloadQueue()
        root = Path(__file__).resolve().parents[1] / ".tmp"
        root.mkdir(exist_ok=True)
        self.directory = self.context.enter_context(tempfile.TemporaryDirectory(dir=root))
        self.addCleanup(self.stop_queue)

    def stop_queue(self):
        manager.stop_tasks(self.queue.batch)
        self.queue.wait(5)

    def targets(self, count):
        return [(ResourceInfo(f"教材{index}", f"https://example.com/{index}.pdf", "pdf", []), str(Path(self.directory) / f"教材{index}.pdf")) for index in range(count)]

    def finish(self):
        self.queue.wait(5)
        self.assertFalse(self.queue.running)

    def test_all_tasks_registered_before_fast_failure_and_queued_work(self):
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        observed = []

        def download(url, path, chapters, state):
            observed.append(len(self.queue.history))
            if url.endswith("/0.pdf"):
                state["failed_reason"] = "HTTP 404"
            else:
                entered.set()
                release.wait(timeout=5)
            state["finished"] = True

        with patch.object(transfer, "download_file", download):
            self.queue.start(self.targets(5))
            self.assertTrue(entered.wait(timeout=3))
            self.assertTrue(self.queue.running)
            release.set()
            self.finish()

        self.assertEqual(observed, [5] * 5)

    def test_concurrent_failures_are_retained_without_modal_notices(self):
        barrier = threading.Barrier(2)

        class Response:
            ok = False
            status_code = 404
            content = b""

            def close(self):
                barrier.wait(timeout=3)

        with patch.object(transfer, "request_download", side_effect=lambda url, *args: (Response(), [url])):
            self.queue.start(self.targets(2))
            self.finish()

        self.assertFalse(self.queue.running)
        self.assertTrue(all(state["failed_reason"] for state in self.queue.history))

    def test_append_while_all_slots_busy_reuses_pool_and_tracks_every_task(self):
        three_started = threading.Barrier(4)
        release = threading.Event()
        self.addCleanup(release.set)
        requested = []

        def download(url, path, chapters, state):
            requested.append(url)
            if len(requested) <= 3:
                three_started.wait(timeout=5)
                release.wait(timeout=5)
            state["finished"] = True

        targets = self.targets(6)
        with patch.object(transfer, "download_file", download):
            self.queue.start(targets[:3])
            three_started.wait(timeout=5)
            original = self.queue.batch
            pool = self.queue._worker
            self.queue.start(targets[3:])
            self.assertIs(self.queue.batch, original)
            self.assertIs(self.queue._worker, pool)
            self.assertEqual(len(self.queue.batch), 6)
            self.assertEqual(len(requested), 3)
            self.assertTrue(all(manager.task_status(task) == "排队中" for task in self.queue.batch[3:]))
            manager.stop_tasks(self.queue.batch[4:5])
            release.set()
            self.finish()
        self.assertEqual(len(requested), 5)
        self.assertTrue(self.queue.history[4]["stopped"])
        self.assertTrue(all(task["finished"] for task in self.queue.history))
        self.assertNotEqual(original[0]["submission"], original[-1]["submission"])

    def test_queued_selection_can_run_or_cancel_while_other_transfers_are_paused(self):
        entered = threading.Barrier(4)
        proceed = threading.Event()
        fourth = threading.Event()
        started = []

        def download(url, path, chapters, state):
            started.append(url)
            if url.endswith(("0.pdf", "1.pdf", "2.pdf")):
                entered.wait(timeout=4)
                proceed.wait(timeout=4)
                transfer._check_stopped(state["cancel"], state["pause"])
            elif url.endswith("3.pdf"):
                fourth.set()
            state["finished"] = True

        with patch.object(transfer, "download_file", download):
            tasks = self.queue.start(self.targets(5))
            try:
                entered.wait(timeout=4)
                manager.pause_tasks(tasks, True)
                proceed.set()
                manager.stop_tasks(tasks[4:])
                self.assertEqual(manager.task_status(tasks[4]), "已停止")
                manager.pause_tasks([tasks[3]], False)
                self.assertTrue(fourth.wait(3))
                self.assertTrue(all(manager.task_status(task) == "已暂停" for task in tasks[:3]))
            finally:
                proceed.set()
                manager.pause_tasks(tasks, False)
                self.finish()
        self.assertEqual(len(started), 4)
        self.assertEqual([manager.task_status(task) for task in tasks], ["已完成"] * 4 + ["已停止"])

    def test_resume_waits_for_a_slot_and_keeps_the_partial_file(self):
        entered = [threading.Barrier(4) for _ in range(2)]
        release = [threading.Event() for _ in range(2)]

        class Response:
            ok = True
            status_code = 200
            headers = {"Content-Length": str(len(PDF_BYTES))}

            def __init__(self, group):
                self.group = group

            def iter_content(self, chunk_size):
                yield PDF_BYTES[:5]
                entered[self.group].wait(timeout=5)
                release[self.group].wait(timeout=5)
                yield PDF_BYTES[5:]

            def close(self):
                pass

        def request(url, *args):
            group = 0 if url.endswith(("0.pdf", "1.pdf", "2.pdf")) else 1
            return Response(group), [url]

        with patch.object(transfer, "request_download", side_effect=request) as requests:
            tasks = self.queue.start(self.targets(6))
            try:
                entered[0].wait(timeout=5)
                manager.pause_tasks(tasks[:3], True)
                release[0].set()
                entered[1].wait(timeout=5)
                manager.pause_tasks(tasks[:3], False)
                self.assertEqual([manager.task_status(t) for t in tasks], ["排队中"] * 3 + ["下载中"] * 3)
                self.assertTrue(all(t["downloaded_size"] == 5 for t in tasks))
            finally:
                for event in release:
                    event.set()
                manager.pause_tasks(tasks, False)
                self.finish()
            self.assertEqual(requests.call_count, 6)
        self.assertEqual(len(list(Path(self.directory).iterdir())), 6)
        self.assertTrue(all(Path(t["save_path"]).read_bytes() == PDF_BYTES for t in tasks))

    def test_skips_files_that_were_already_downloaded(self):
        targets = self.targets(3)
        Path(targets[0][1]).write_bytes(b"old")
        Path(targets[2][1]).write_bytes(b"old")
        requested = []

        def download(url, path, chapters, state):
            requested.append(url)
            state["finished"] = True

        with patch.object(transfer, "download_file", download):
            self.queue.start(targets)
            self.finish()

        self.assertEqual(requested, [targets[1][0].url]) # 只下载缺失的那个文件
        self.assertEqual([state["skipped"] for state in self.queue.history], [True, False, True])
        self.assertEqual(Path(targets[0][1]).read_bytes(), b"old") # 已有文件保持原样
        self.assertIn("已存在 2", manager.download_summary(self.queue.history))

    def test_overwrite_only_applies_to_confirmed_existing_targets(self):
        targets = self.targets(3)
        first, second, _ = (path for _, path in targets)
        Path(first).write_bytes(b"confirmed")
        approved = frozenset([first])
        Path(second).write_bytes(b"created after preview")
        with patch.object(self.queue, "_run") as run:
            self.queue.start(targets, replace=approved)
        tasks = run.call_args.args[0]
        self.assertEqual([t["overwrite"] for t in tasks], [True, False, False])
        self.assertEqual([t["skipped"] for t in tasks], [False, True, False])

    def test_skipping_every_file_needs_no_download_thread(self):
        targets = self.targets(2)
        for _, path in targets:
            Path(path).write_bytes(b"old")

        with patch.object(transfer, "request_download", side_effect=AssertionError("不应发起请求")):
            self.queue.start(targets)
            self.finish()

        self.assertIsNone(self.queue._worker)
        self.assertFalse(self.queue.running)
        self.assertIn("已存在 2", manager.download_summary(self.queue.history))

    def test_stop_keeps_finished_files_and_discards_unfinished_ones(self):
        targets = self.targets(4)
        finished_path = Path(targets[0][1])

        class CompleteResponse: # 停止请求前就下载完成的文件
            ok = True
            status_code = 200
            headers = {"Content-Length": str(len(PDF_BYTES))}

            def iter_content(self, **kwargs):
                yield PDF_BYTES

            def close(self):
                pass

        self_cancel = threading.Event()

        class BlockingResponse: # 传输途中等待停止请求
            ok = True
            status_code = 200
            headers = {"Content-Length": str(len(PDF_BYTES))}

            def iter_content(self, **kwargs):
                yield PDF_BYTES[:3]
                deadline = time.monotonic() + 5
                while not self_cancel.is_set() and time.monotonic() < deadline:
                    time.sleep(0.01)
                yield PDF_BYTES[3:]

            def close(self):
                pass

        def request_download(url, *args):
            return (CompleteResponse() if url.endswith("/0.pdf") else BlockingResponse()), [url]

        with patch.object(transfer, "request_download", side_effect=request_download):
            self.queue.start(targets)
            deadline = time.monotonic() + 5
            while not finished_path.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(finished_path.exists(), "第一个文件应在停止前下载完成")
            manager.stop_tasks(self.queue.batch)
            self_cancel.set()
            self.finish()

        states = self.queue.history
        self.assertTrue(all(state["finished"] for state in states))
        self.assertFalse([state["failed_reason"] for state in states if state["failed_reason"]])
        self.assertTrue(any(state["stopped"] for state in states))
        self.assertEqual(finished_path.read_bytes(), PDF_BYTES)
        # 未完成的文件不留下半截内容，也不留下临时文件
        self.assertEqual([path.name for path in Path(self.directory).iterdir()], [finished_path.name])

    def test_successful_batch_creates_subdirectories_and_reports_root(self):
        class Response:
            ok = True
            status_code = 200
            headers = {"Content-Length": str(len(PDF_BYTES))}

            def iter_content(self, **kwargs):
                yield PDF_BYTES

            def close(self):
                pass

        targets = [(resource, str(Path(self.directory) / resource.title / "book.pdf")) for resource, _ in self.targets(2)]
        with patch.object(transfer, "request_download", side_effect=lambda url, *args: (Response(), [url])):
            self.queue.start(targets)
            self.finish()

        for _, path in targets:
            self.assertEqual(Path(path).read_bytes(), PDF_BYTES)
            self.assertFalse(Path(f"{path}.tmp").exists())
