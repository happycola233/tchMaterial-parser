import unittest
from unittest.mock import patch

from src.tchmaterial_parser.download import transfer
from src.tchmaterial_parser.network import REQUEST_TIMEOUT
from src.tchmaterial_parser.download.manager import DownloadQueue, batch_percent, create_download_state, download_summary
from src.tchmaterial_parser.download.state import STATUS_LABELS, Status, finish_task, task_state, task_status
from src.tchmaterial_parser.ui.download_manager import BatchSpeed


class FakeResponse:
    def __init__(self, status_code: int) -> None:
        self.ok = status_code < 400
        self.status_code = status_code

    def close(self) -> None:
        pass


class TimeoutRecordingSession:
    def __init__(self) -> None:
        self.timeouts: list[tuple | None] = []

    def get(self, url: str, **kwargs: dict) -> FakeResponse:
        self.timeouts.append(kwargs.get("timeout"))
        return FakeResponse(200)


class DownloadProgressTest(unittest.TestCase):
    def test_labels_do_not_determine_status_or_speed(self):
        state = create_download_state("source", "file")
        state.update(phase=Status.DOWNLOADING, speed=1024, last_received=7)
        with patch.dict(STATUS_LABELS, {Status.DOWNLOADING: "正在接收文件"}), patch("time.monotonic", return_value=7):
            self.assertEqual(task_status(state), "正在接收文件")
            self.assertEqual(BatchSpeed().measure([state]), "1.0 KB/s")
            self.assertEqual(task_state(state), Status.DOWNLOADING)
        state["pause"].set()
        state["cancel"].set()
        self.assertEqual(task_state(state), Status.STOPPING)
        finish_task(state, stopped=True)
        self.assertEqual(task_state(state), Status.STOPPED)
        self.assertFalse(state["failed_reason"] or state["speed"])

    def test_batch_speed_measures_bytes_across_short_files_and_segments(self):
        first = create_download_state("https://example.invalid/small", "small")
        second = create_download_state("https://example.invalid/video", "video.mp4")
        first.update(phase=Status.DOWNLOADING, downloaded_size=512)
        second.update(phase=Status.CONNECTING, stream="hls", segment_count=10)
        states = [first, second]
        speed = BatchSpeed()
        with patch("src.tchmaterial_parser.ui.download_manager.time.monotonic") as clock:
            clock.return_value = 10
            self.assertEqual(speed.measure(states), "0 KB/s")
            clock.return_value = 10.25
            first.update(downloaded_size=1536, finished=True)
            speed.measure(states)
            clock.return_value = 11
            second.update(downloaded_size=2048, segment_index=3)
            self.assertEqual(speed.measure(states), "3.0 KB/s")
            self.assertEqual(speed.task_speed(second), "2.0 KB/s")
            self.assertEqual(speed.task_speed(first), "—")
            # 同一时间更新主窗和下载管理，不能重复扣除已经统计过的字节。
            self.assertEqual(speed.measure(states), "3.0 KB/s")
            second["pause"].set()
            self.assertEqual(speed.measure(states), "0 KB/s")
            second["pause"].clear()
            clock.return_value = 13
            self.assertEqual(speed.measure(states), "0 KB/s")
            second.update(phase=Status.MERGING, downloaded_size=4096)
            clock.return_value = 14
            self.assertEqual(speed.measure(states), "0 KB/s")

    def test_individual_speed_and_total_use_the_same_interval_even_when_one_file_restarts(self):
        first = create_download_state("https://example.invalid/first", "first")
        second = create_download_state("https://example.invalid/second", "second")
        first.update(phase=Status.DOWNLOADING, downloaded_size=10240, speed=1024, last_received=10)
        second.update(phase=Status.DOWNLOADING, speed=2048, last_received=10)
        batch = [first, second]
        speed = BatchSpeed()
        with patch("src.tchmaterial_parser.ui.download_manager.time.monotonic") as clock:
            clock.return_value = 10
            self.assertEqual(speed.measure(batch), "3.0 KB/s")
            clock.return_value = 11
            first.update(downloaded_size=0, phase=Status.RESUMING)
            second.update(downloaded_size=4096, last_received=11)
            self.assertEqual(speed.measure(batch), "4.0 KB/s")
            self.assertEqual(speed.task_speed(first), "—")
            self.assertEqual(speed.task_speed(second), "4.0 KB/s")
            clock.return_value = 12
            self.assertEqual(speed.measure(batch), "0 KB/s")
            self.assertNotIn("/s", speed.task_speed(second))

    def test_batch_speed_ignores_stale_values_and_resets_on_retry(self):
        task = create_download_state("https://example.invalid/book", "book")
        states = [task]
        speed = BatchSpeed()
        with patch("src.tchmaterial_parser.ui.download_manager.time.monotonic") as clock:
            clock.return_value = 100
            task.update(phase=Status.DOWNLOADING, speed=9000, last_received=91)
            self.assertEqual(speed.measure(states), "0 KB/s")
            clock.return_value = 101
            task.update(downloaded_size=4096, last_received=101)
            self.assertEqual(speed.measure(states), "4.0 KB/s")
            task.update(downloaded_size=0, last_received=0, speed=0)
            self.assertEqual(speed.measure([task]), "0 KB/s")
            task["cancel"].set()
            self.assertEqual(speed.measure(states), "0 KB/s")

    def test_batch_is_independent_of_history(self):
        jobs = DownloadQueue()
        jobs.history = [{"finished": True} for _ in range(100)]
        jobs.batch = [{"finished": False}]
        jobs.history.extend(jobs.batch)
        self.assertEqual(batch_percent(jobs.batch), 0)
        jobs.history.clear()
        jobs.batch[0]["finished"] = True
        self.assertEqual(batch_percent(jobs.batch), 100)

    def test_summary_counts_finished_tasks_instead_of_mixing_file_sizes(self) -> None:
        states = [
            {"downloaded_size": 50, "total_size": 100, "finished": True, "failed_reason": None},
            {"downloaded_size": 50, "total_size": 100, "finished": False, "failed_reason": None},
        ]

        self.assertIn("已结束 1/2", download_summary(states))
        self.assertIn("已完成 1", download_summary(states))
        self.assertEqual(batch_percent(states), 50.0)

    def test_shows_finished_count_without_total_size(self) -> None:
        states = [
            {"downloaded_size": 0, "total_size": 0, "finished": True, "failed_reason": None},
            {"downloaded_size": 0, "total_size": 0, "finished": False, "failed_reason": None},
        ]

        self.assertIn("已结束 1/2", download_summary(states))
        self.assertEqual(batch_percent(states), 50.0)

    def test_counts_failed_downloads(self) -> None:
        states = [
            {"downloaded_size": 0, "total_size": 0, "finished": True, "failed_reason": "服务器返回 HTTP 状态码 403"},
            {"downloaded_size": 0, "total_size": 0, "finished": False, "failed_reason": None},
        ]

        self.assertIn("下载失败 1", download_summary(states))
        self.assertNotIn("已完成", download_summary(states))

    def test_private_download_requests_carry_timeout(self) -> None:
        fake_session = TimeoutRecordingSession()
        with patch.object(transfer, "session", fake_session), patch.object(transfer, "_MIN_REQUEST_INTERVAL", 0):
            response, _attempted_urls = transfer.request_download("https://r1-ndr-private.ykt.cbern.com.cn/edu_product/esp/assets/test.pkg/book.pdf")

        self.assertTrue(response.ok)
        self.assertTrue(fake_session.timeouts)
        self.assertTrue(all(timeout == REQUEST_TIMEOUT for timeout in fake_session.timeouts))


if __name__ == "__main__":
    unittest.main()
