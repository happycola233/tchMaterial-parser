import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

from src.tchmaterial_parser.api import ResourceInfo, get_relative_dir
from src.tchmaterial_parser.download.paths import (
    allocate_download_paths,
    plan_downloads,
    download_filename,
    remember_download,
    sanitize_filename,
)
from src.tchmaterial_parser.staged_download import check_destination, stage_download


def resource(
    title: str,
    resource_key: str,
    edition: str | None = None,
    file_format: str = "pdf",
    relative_dir: tuple[str, ...] = (),
) -> ResourceInfo:
    return ResourceInfo(
        title=title,
        url=f"https://example.com/{resource_key}.{file_format}",
        file_format=file_format,
        chapters=[],
        edition=edition,
        relative_dir=relative_dir,
    )


class DownloadPathTest(unittest.TestCase):
    def test_pending_targets_are_reserved_before_any_bytes_are_written(self):
        book = resource("语文", "book-a")._replace(resource_id="a", year=2025)
        other = book._replace(resource_id="b")
        with tempfile.TemporaryDirectory() as directory:
            pending = plan_downloads([book], directory, existing="verify")
            for policy in ("verify", "replace", "skip"):
                targets = plan_downloads([book, other], directory, existing=policy, queued=pending)
                self.assertEqual([item.resource for item in targets], [other])
                self.assertNotEqual(targets[0].path, pending[0].path)
            copy = plan_downloads([book], directory, existing="rename", queued=pending)
            self.assertIn(" (2).pdf", copy[0].path)
            independent = [book._replace(relative_dir=("其他",)), book._replace(year=2026)]
            targets = plan_downloads(independent, directory, existing="verify", queued=pending)
            self.assertEqual([item.resource for item in targets], independent)

    def test_keeps_unique_filenames_unchanged(self) -> None:
        resources = [
            resource("语文第一册", "book-1", "人教版"),
            resource("数学第一册", "book-2", "北师大版"),
        ]

        with tempfile.TemporaryDirectory() as directory:
            paths = allocate_download_paths(resources, directory)

        self.assertEqual([os.path.basename(path) for path in paths], ["语文第一册.pdf", "数学第一册.pdf"])

    def test_uses_edition_prefix_for_same_title_from_different_editions(self) -> None:
        title = "普通高中教科书·英语必修 第三册"
        resources = [
            resource(title, "bf54b36f-4c75-4c91-8b9c-53ce15e4f903", "人教版"),
            resource(title, "1e2e7507-0db6-4505-af12-87baac887bc1", "北师大版"),
        ]

        with tempfile.TemporaryDirectory() as directory:
            paths = allocate_download_paths(resources, directory)

        self.assertEqual([os.path.basename(path) for path in paths], [
            "[人教版] 普通高中教科书·英语必修 第三册.pdf",
            "[北师大版] 普通高中教科书·英语必修 第三册.pdf",
        ])
        self.assertEqual(len({f"{path}.tmp" for path in paths}), 2)

    def test_uses_sequence_when_edition_cannot_resolve_collision(self) -> None:
        resources = [
            resource("同名教材", "aaaaaaaa-1111-2222-3333-444444444444", "人教版"),
            resource("同名教材", "bbbbbbbb-1111-2222-3333-444444444444", "人教版"),
        ]

        with tempfile.TemporaryDirectory() as directory:
            paths = allocate_download_paths(resources, directory)

        self.assertEqual([os.path.basename(path) for path in paths], [
            "[人教版] 同名教材.pdf",
            "[人教版] 同名教材 (2).pdf",
        ])

    def test_keeps_existing_final_file_path_but_avoids_temporary_files(self) -> None:
        resources = [
            resource("已有教材", "book-1"),
            resource("未完成教材", "book-2"),
        ]

        with tempfile.TemporaryDirectory() as directory:
            open(os.path.join(directory, "已有教材.pdf"), "wb").close()
            open(os.path.join(directory, "未完成教材.pdf.tmp"), "wb").close()
            paths = allocate_download_paths(resources, directory)

        # 已下载完成的文件保留原路径，交由批次跳过；.tmp 可能属于另一个运行中的实例，仍需避开
        self.assertEqual([os.path.basename(path) for path in paths], ["已有教材.pdf", "未完成教材 (2).pdf"])

    def test_places_files_into_category_subdirectories(self) -> None:
        resources = [
            resource("必修上册", "book-1", relative_dir=("高中", "语文", "统编版")),
            resource("必修上册", "book-2", relative_dir=("高中", "语文", "人教版")),
        ]

        with tempfile.TemporaryDirectory() as directory:
            paths = allocate_download_paths(resources, directory)

            self.assertEqual(paths, [
                os.path.join(directory, "高中", "语文", "统编版", "必修上册.pdf"),
                os.path.join(directory, "高中", "语文", "人教版", "必修上册.pdf"),
            ])

    def test_same_title_in_different_categories_needs_no_sequence(self) -> None:
        resources = [
            resource("必修上册", "book-1", relative_dir=("高中", "语文")),
            resource("必修上册", "book-2", relative_dir=("初中", "语文")),
        ]

        with tempfile.TemporaryDirectory() as directory:
            paths = allocate_download_paths(resources, directory)

            self.assertEqual([os.path.basename(path) for path in paths], ["必修上册.pdf", "必修上册.pdf"])

    def test_sanitizes_category_directory_names(self) -> None:
        resources = [
            resource("教材", "book-1", relative_dir=("特殊:学段", "语*文")),
        ]

        with tempfile.TemporaryDirectory() as directory:
            paths = allocate_download_paths(resources, directory)

            self.assertEqual(paths, [os.path.join(directory, "特殊：学段", "语＊文", "教材.pdf")])

    def test_issue_86_replaces_windows_illegal_filename_characters(self) -> None:
        resources = [
            resource(
                "（根据2022年版课程标准修订）义务教育教科书英语九年级上册 - Unit 3 Understanding ideas_2 Read the speech. What does the title mean?",
                "audio-1",
                file_format="mp3",
            ),
            resource(
                "（根据2022年版课程标准修订）义务教育教科书英语九年级上册 - Unit 4 Understanding ideas_2 Read the passage. What is the writer's relationship with Zhao Yiman?",
                "audio-2",
                file_format="mp3",
            ),
            resource("听力 * 跟读 1/2", "audio-3", file_format="mp3"),
        ]

        with tempfile.TemporaryDirectory() as directory:
            paths = allocate_download_paths(resources, directory)
            names = [os.path.basename(path) for path in paths]
            self.assertEqual(names, [
                "（根据2022年版课程标准修订）义务教育教科书英语九年级上册 - Unit 3 Understanding ideas_2 Read the speech. What does the title mean？.mp3",
                "（根据2022年版课程标准修订）义务教育教科书英语九年级上册 - Unit 4 Understanding ideas_2 Read the passage. What is the writer's relationship with Zhao Yiman？.mp3",
                "听力 ＊ 跟读 1／2.mp3",
            ])
            for path in paths:
                with open(f"{path}.tmp", "wb") as file:
                    file.write(b"ok")

    def test_fullwidth_replacements_keep_distinct_punctuation_apart(self) -> None:
        resources = [
            resource("同名教材?", "book-1"),
            resource("同名教材*", "book-2"),
        ]

        with tempfile.TemporaryDirectory() as directory:
            paths = allocate_download_paths(resources, directory)

        self.assertEqual([os.path.basename(path) for path in paths], [
            "同名教材？.pdf",
            "同名教材＊.pdf",
        ])

    def test_sanitized_titles_that_collide_still_get_a_sequence(self) -> None:
        resources = [
            resource("同名教材?", "book-1"),
            resource("同名教材？", "book-2"),
        ]

        with tempfile.TemporaryDirectory() as directory:
            paths = allocate_download_paths(resources, directory)

        self.assertEqual([os.path.basename(path) for path in paths], [
            "同名教材？.pdf",
            "同名教材？ (2).pdf",
        ])


@pytest.fixture
def output(tmp_path, monkeypatch):
    monkeypatch.setenv("TCHMATERIAL_CACHE_DIR", str(tmp_path / "缓存 #1"))
    folder = tmp_path / "downloads"
    folder.mkdir()
    return folder


def _record(item, path):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"initial")
    remember_download(item, str(target))


def test_verify_reorders_numbered_files_and_reuses_gaps_in_one_scan(output):
    items = [resource("单册", str(i), relative_dir=("同一目录",))._replace(resource_id=str(i)) for i in range(32)]
    paths = allocate_download_paths(items, str(output))
    for item, path in zip(items, paths):
        _record(item, path)
    Path(paths[0]).unlink()
    new = items[0]._replace(resource_id="new")
    with (patch("os.path.realpath", wraps=os.path.realpath) as realpath,
          patch("os.scandir", wraps=os.scandir) as scan,
          patch("sqlite3.connect", wraps=sqlite3.connect) as connect):
        result = allocate_download_paths([new, *items[:0:-1]], str(output))
    assert result == [paths[0], *paths[:0:-1]]
    assert realpath.call_count <= 2
    assert scan.call_count == connect.call_count == 1
    assert "mode=ro" in connect.call_args.args[0]


def test_many_unverified_collisions_scan_each_sequence_only_once(output):
    items = [resource("合集", str(i))._replace(resource_id=str(i)) for i in range(64)]
    for path in allocate_download_paths(items, str(output)):
        Path(path).touch()
    with patch("os.path.lexists", wraps=os.path.lexists) as checks:
        result = allocate_download_paths(items, str(output))
    assert [Path(path).name for path in result] == [f"合集 ({n}).pdf" for n in range(65, 129)]
    # 每个序号只检查一次成品和暂存位置，另有少量保存目录检查。
    assert checks.call_count <= 4 * len(items) + 4


def test_verify_single_and_batch_share_only_matching_editions(output):
    first = resource("英语", "edition-a", "人教版")._replace(resource_id="edition-a")
    second = resource("英语", "edition-b", "北师大版")._replace(resource_id="edition-b")
    single, = allocate_download_paths([first], str(output))
    _record(first, single)
    other, repeated = allocate_download_paths([second, first], str(output))
    assert repeated == single
    assert Path(other).name == "[北师大版] 英语.pdf"
    _record(second, other)
    assert allocate_download_paths([second], str(output)) == [other]
    assert allocate_download_paths([first, second], str(output)) == [single, other]


def test_verify_checks_year_version_bookmarks_and_local_modifications(output, monkeypatch):
    monkeypatch.chdir(output.parent)
    monkeypatch.setenv("TCHMATERIAL_CACHE_DIR", "缓存 #1")
    original = resource("读本", "book")._replace(resource_id="book", year=2025, version_id="v1")
    new_year = original._replace(year=2026)
    revision = original._replace(version_id="v2")
    items = [original, new_year, revision]
    paths = allocate_download_paths(items, str(output))
    assert [Path(p).name for p in paths] == ["读本 [2025年度].pdf", "读本 [2026年度].pdf", "读本 [2025年度] (2).pdf"]
    for item, path in zip(items, paths):
        _record(item, path)
    mirror = original._replace(url="https://example.org/other.pdf")
    assert allocate_download_paths([revision, mirror, new_year], str(output)) == [paths[2], paths[0], paths[1]]
    with_bookmarks = original._replace(mapping_url="https://example.org/toc.json")
    assert allocate_download_paths([with_bookmarks], str(output)) == [str(output / "读本 [2025年度] (3).pdf")]

    timestamp = os.stat(paths[0]).st_mtime_ns
    Path(paths[0]).write_bytes(b"changed")
    os.utime(paths[0], ns=(timestamp, timestamp + 2_000_000_000))
    timestamp = os.stat(paths[1]).st_mtime_ns
    Path(paths[1]).write_bytes(b"changed and longer")
    os.utime(paths[1], ns=(timestamp, timestamp))
    assert allocate_download_paths(items, str(output)) == [
        str(output / "读本 [2025年度] (3).pdf"), str(output / "读本 [2026年度] (2).pdf"), paths[2],
    ]
    assert Path(paths[0]).read_bytes() == b"changed"
    assert Path(paths[1]).read_bytes() == b"changed and longer"


@pytest.mark.parametrize(("options", "skip"), [
    ({"size": 7}, True), ({"size": 0}, True), ({"size": 12}, False),
    ({"size": 12, "mapping_url": "https://example.org/toc.json"}, True),
    ({"size": 12, "stream": "hls", "file_format": "mp4"}, True),
])
def test_verify_compares_declared_size_only_for_unmodified_files(output, options, skip):
    item = resource("示例", "id")._replace(resource_id="id", **options)
    target, = plan_downloads([item], str(output), existing="verify")
    _record(item, target.path)
    checked, = plan_downloads([item], str(output), existing="verify")
    assert (checked.action == "skip") == skip
    assert (target.path == checked.path) == skip
    assert Path(target.path).read_bytes() == b"initial"
    for policy in ("skip", "replace"):
        decision, = plan_downloads([item], str(output), existing=policy)
        assert decision.action == policy and decision.path == target.path


def test_verify_falls_back_safely_for_corrupt_index_and_busy_target(output):
    item = resource("教材", "id")._replace(resource_id="id")
    target = output / "教材.pdf"
    _record(item, target)
    temporary = output / "教材.pdf.tmp"
    temporary.touch()
    alternate = [str(output / "教材 (2).pdf")]
    for policy in ("verify", "skip", "rename", "replace"):
        assert allocate_download_paths([item], str(output), existing=policy) == alternate
    temporary.unlink()
    assert allocate_download_paths([item], str(output)) == [str(target)]
    assert allocate_download_paths([item], str(output), existing="rename") == alternate
    (output.parent / "缓存 #1" / "downloads.sqlite3").write_bytes(b"corrupt")
    assert allocate_download_paths([item], str(output)) == alternate
    assert target.read_bytes() == b"initial"


def test_verify_does_not_skip_unidentified_page_attachments_by_name(output):
    legacy = resource("讲义", "no-id")
    attachment = legacy._replace(page_url="https://basic.smartedu.cn/syncClassroom/classActivity?activityId=lesson")
    target = output / "讲义.pdf"
    target.write_bytes(b"unrelated")
    assert allocate_download_paths([attachment], str(output)) == [str(output / "讲义 (2).pdf")]
    assert allocate_download_paths([attachment], str(output), existing="skip") == [str(target)]
    assert allocate_download_paths([legacy], str(output)) == [str(target)]
    assert target.read_bytes() == b"unrelated"


def test_verify_rechecks_staging_path_before_skipping(output):
    item = resource("教材", "id")._replace(resource_id="id")
    target = output / "教材.pdf"
    _record(item, target)
    planned, = plan_downloads([item], str(output), existing="verify")
    assert planned.should_skip()
    busy = output / "教材.pdf.tmp"
    busy.write_bytes(b"other download")
    with pytest.raises(FileExistsError, match="占用"):
        planned.should_skip()
    assert target.read_bytes() == b"initial"
    assert busy.read_bytes() == b"other download"


def _link(link, target, directory=True):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("当前 Windows 账户没有创建符号链接的权限")
        raise


def test_directory_links_cannot_escape_or_hide_invalid_parents(output):
    outside = output.parent / "outside"
    outside.mkdir()
    _link(output / "escape", outside)
    _link(output / "missing", output / "absent")
    _link(output / "loop", output / "loop")
    (output / "file").write_bytes(b"file")
    for name in ("escape", "missing", "loop", "file"):
        item = resource("资料", "item", relative_dir=(name, "新目录"))
        with pytest.raises(ValueError, match="目录"):
            allocate_download_paths([item], str(output))
    assert not list(outside.iterdir())


def test_directory_aliases_share_reserved_paths(output):
    (output / "actual").mkdir()
    _link(output / "alias", output / "actual")
    items = [resource("同名", key, relative_dir=(key,)) for key in ("actual", "alias")]
    first, second = allocate_download_paths(items, str(output))
    assert Path(first).resolve().name == "同名.pdf"
    assert Path(second).resolve().name == "同名 (2).pdf"


@pytest.mark.skipif(os.name != "posix", reason="POSIX 文件状态变更时间")
def test_restoring_mtime_after_edit_does_not_restore_overwrite_permission(tmp_path):
    target = tmp_path / "教材.pdf"
    target.write_bytes(b"old")
    before = target.stat()
    with stage_download(str(target), expected=before) as (file, publish):
        file.write(b"downloaded")
        target.write_bytes(b"new")
        # 连续写入可能落在同一个时钟刻度，等文件系统记录到状态变化后再提交。
        for _ in range(10):
            os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
            if target.stat().st_ctime_ns != before.st_ctime_ns:
                break
            time.sleep(0.01)
        else:
            pytest.skip("当前文件系统的时间精度不足以区分这次编辑")
        with pytest.raises(FileExistsError, match="已变化"):
            publish()
    assert target.read_bytes() == b"new"
    assert list(tmp_path.iterdir()) == [target]


def test_destination_without_a_file_identifier_is_not_safe_to_replace(tmp_path):
    target = tmp_path / "教材.pdf"
    target.write_bytes(b"old")
    fields = list(target.stat())
    fields[1] = 0  # 某些文件系统没有可用的 st_ino
    unknown = os.stat_result(fields)
    with patch("src.tchmaterial_parser.staged_download.os.stat", return_value=unknown):
        with pytest.raises(FileExistsError, match="已变化"):
            check_destination(target, unknown)


@pytest.mark.skipif(os.name != "nt", reason="Windows 文件共享与原子替换")
def test_windows_overwrite_survives_brief_lock_and_preserves_busy_file(tmp_path):
    import pywintypes

    target = tmp_path / "缓存.bin"
    target.write_bytes(b"old")

    def replace(data):
        with stage_download(str(target)) as (file, publish):
            file.write(data)
            publish()

    with target.open("rb") as reader, patch("src.tchmaterial_parser.staged_download.sleep") as wait:
        wait.side_effect = lambda _delay: reader.close()
        replace(b"new")
        wait.assert_called_once()
    assert target.read_bytes() == b"new"

    with target.open("rb") as reader, patch("src.tchmaterial_parser.staged_download.sleep") as wait:
        with pytest.raises(pywintypes.error) as error:
            replace(b"later")
        assert error.value.winerror in (5, 32) and wait.call_count == 2
        assert reader.read() == b"new"
    assert target.read_bytes() == b"new"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.skipif(os.name != "nt", reason="Windows 占用重试")
def test_windows_rechecks_confirmed_file_before_retry(tmp_path):
    target = tmp_path / "教材.pdf"
    target.write_bytes(b"old")
    original = target.stat()

    def changed_while_waiting(_delay):
        reader.close()
        target.write_bytes(b"edited while waiting")

    with target.open("rb") as reader, patch("src.tchmaterial_parser.staged_download.sleep", changed_while_waiting):
        with stage_download(str(target), expected=original) as (file, publish):
            file.write(b"downloaded")
            with pytest.raises(FileExistsError, match="已变化"):
                publish()
    assert target.read_bytes() == b"edited while waiting"
    assert list(tmp_path.iterdir()) == [target]


def test_existing_symlink_is_never_a_verified_file_or_overwrite_target(output):
    item = resource("教材", "id")._replace(resource_id="id")
    original = output / "教材.pdf"
    external = output.parent / "external.pdf"
    _record(item, original)
    original.rename(external)
    _link(original, external, directory=False)
    for policy in ("verify", "skip", "replace", "rename"):
        assert allocate_download_paths([item], str(output), existing=policy) == [str(output / "教材 (2).pdf")]
    assert external.read_bytes() == b"initial"


def test_long_paths_allow_staging_and_keep_year_quality_and_sequence(output):
    item = resource("专题" + "A" * 250, "lesson", file_format="mp4", relative_dir=(
        "阶段" * 35, "Unit " + "B" * 90, "课时" * 30,
    ))._replace(resource_id="first", year=2026, quality=1080)
    items = [item, item._replace(resource_id="second")]
    paths = allocate_download_paths(items, str(output))
    assert paths[0].endswith(" [2026年度] [1080p].mp4")
    assert paths[1].endswith(" [2026年度] [1080p] (2).mp4")
    for path in paths:
        destination = Path(path)
        assert len((destination.name + ".tmp").encode()) <= 255
        if os.name == "nt":
            assert len((path + ".tmp").encode("utf-16-le")) // 2 < 260
        destination.parent.mkdir(parents=True, exist_ok=True)
        with stage_download(path, overwrite=False) as (file, publish):
            file.write(b"staged")
            publish()
        assert destination.read_bytes() == b"staged"


class GetRelativeDirTest(unittest.TestCase):
    @staticmethod
    def tag(dimension: str, name: str, order: int = 0) -> dict:
        return {"tag_dimension_id": dimension, "tag_name": name, "order_num": order}

    def test_builds_dir_in_stage_subject_edition_order(self) -> None:
        data = {"tag_list": [
            self.tag("zxxnj", "一年级"),
            self.tag("zxxbb", "统编版"),
            self.tag("zxxxd", "小学"),
            self.tag("zxxxk", "道德与法治"),
            self.tag("tagView", "教材"),
        ]}

        self.assertEqual(get_relative_dir(data), ("小学", "道德与法治", "统编版"))

    def test_skips_missing_dimensions(self) -> None:
        data = {"tag_list": [self.tag("zxxxd", "高中"), self.tag("zxxxk", "语文")]}

        self.assertEqual(get_relative_dir(data), ("高中", "语文"))

    def test_returns_empty_dir_without_tag_list(self) -> None:
        self.assertEqual(get_relative_dir({}), ())
        self.assertEqual(get_relative_dir({"tag_list": []}), ())

    def test_ignores_other_dimensions_and_blank_names(self) -> None:
        data = {"tag_list": [self.tag("zxxcc", "上册"), self.tag("zxxbb", ""), self.tag("5036342742", "电子教材")]}

        self.assertEqual(get_relative_dir(data), ())


class SanitizeFilenameTest(unittest.TestCase):
    def test_uses_fullwidth_punctuation_and_strips_trailing_dots(self) -> None:
        self.assertEqual(sanitize_filename('a<>:"/\\|?*b'), "a＜＞：＂／＼｜？＊b")
        self.assertEqual(sanitize_filename("结束."), "结束")
        self.assertEqual(sanitize_filename("???"), "？？？")
        self.assertEqual(sanitize_filename("..."), "download")

    def test_prefixes_windows_reserved_device_names(self) -> None:
        self.assertEqual(sanitize_filename("CON.mp3"), "_CON.mp3")
        self.assertEqual(sanitize_filename("nul"), "_nul")

    def test_download_filename_sanitizes_title_but_keeps_extension(self) -> None:
        info = resource("What does the title mean?", "audio-1", file_format="mp3")
        self.assertEqual(download_filename(info), "What does the title mean？.mp3")


if __name__ == "__main__":
    unittest.main()
