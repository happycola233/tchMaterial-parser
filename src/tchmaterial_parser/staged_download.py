# -*- coding: utf-8 -*-
"""在下载前把文件暂存到目标卷的临时位置，下载完成后再原子替换。"""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
import os
from pathlib import Path
from stat import S_ISREG
from time import sleep
from typing import BinaryIO


def check_destination(path: str | Path, expected: os.stat_result) -> None:
    """同名文件可能在确认、排队或传输期间被编辑或换掉。无法核对时不继续。"""
    try:
        current = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        current = None
    # POSIX 上即使等长写入后恢复了修改时间，元数据变化时间也可能识别这次编辑。
    if (current is None or not S_ISREG(current.st_mode) or not current.st_ino
            or not os.path.samestat(current, expected) or current.st_size != expected.st_size
            or current.st_mtime_ns != expected.st_mtime_ns
            or (os.name == "posix" and current.st_ctime_ns != expected.st_ctime_ns)):
        raise FileExistsError("目标文件已变化，未覆盖。请重新核对保存位置。")


def stage_download(
    save_path: str, *, overwrite: bool = True, expected: os.stat_result | None = None,
) -> AbstractContextManager[tuple[BinaryIO, Callable[[], None]]]:
    """在目标卷暂存下载。是否允许覆盖由最终提交的原子操作决定。"""
    destination = Path(os.path.abspath(save_path))
    stage = _stage_windows if os.name == "nt" else _stage_posix
    return stage(destination, overwrite, expected)


@contextmanager
def _stage_windows(destination: Path, overwrite: bool,
                   expected: os.stat_result | None) -> Iterator[tuple[BinaryIO, Callable[[], None]]]:
    import msvcrt
    import pywintypes
    import win32con
    import win32file

    temporary = f"{destination}.tmp"
    handle = win32file.CreateFile(
        temporary, win32con.GENERIC_READ | win32con.GENERIC_WRITE | win32con.DELETE,
        0, None, win32con.CREATE_NEW, win32con.FILE_ATTRIBUTE_NORMAL, None,
    )
    try:
        fd = msvcrt.open_osfhandle(int(handle), os.O_RDWR | os.O_BINARY)
    except BaseException:
        try:
            win32file.SetFileInformationByHandle(int(handle), win32file.FileDispositionInfo, True)
        finally:
            handle.Close()
        raise
    native_handle = int(handle.Detach()) # 由 Python 文件对象负责关闭句柄
    published = False
    with os.fdopen(fd, "w+b") as file:
        def publish() -> None:
            nonlocal published
            file.flush()
            rename = {"ReplaceIfExists": overwrite, "RootDirectory": None, "FileName": str(destination)}
            # Windows 短暂占用旧文件时，原子替换可能返回拒绝访问或共享冲突。
            # 仅在允许覆盖时用原句柄重试，不先删除旧文件，也不重新下载。
            for retry_after in (0.05, 0.2, None):
                if expected is not None:
                    check_destination(destination, expected)
                try:
                    win32file.SetFileInformationByHandle(native_handle, win32file.FileRenameInfo, rename)
                except pywintypes.error as error:
                    if not overwrite and error.winerror in (80, 183): # ERROR_FILE_EXISTS / ERROR_ALREADY_EXISTS
                        raise FileExistsError("保存位置已有文件，未覆盖。") from error
                    if not overwrite or error.winerror not in (5, 32) or retry_after is None:
                        raise
                    sleep(retry_after)
                else:
                    published = True
                    return

        try:
            yield file, publish
        finally:
            if not published:
                win32file.SetFileInformationByHandle(native_handle, win32file.FileDispositionInfo, True)


@contextmanager
def _stage_posix(destination: Path, overwrite: bool,
                 expected: os.stat_result | None) -> Iterator[tuple[BinaryIO, Callable[[], None]]]:
    directory = Path(f"{destination}.tmp")
    directory.mkdir(mode=0o700)
    original = directory.lstat()
    try:
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            # 通过目录句柄定位文件，共用下载目录中的路径变化不会切换暂存文件。
            stat = os.fstat(directory_fd)
            if not os.path.samestat(original, stat) or stat.st_uid != os.geteuid() or stat.st_mode & 0o022:
                raise PermissionError("无法安全地打开下载暂存目录")
            name = "download.tmp"
            # 当前用户独占目录时，成品仍按常规文件的权限创建。
            mode = 0o600 if stat.st_mode & 0o077 else 0o666
            fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_RDWR, mode, dir_fd=directory_fd)
            try:
                with os.fdopen(fd, "w+b") as file:
                    def publish() -> None:
                        file.flush()
                        if overwrite:
                            if expected is not None:
                                check_destination(destination, expected)
                            os.replace(name, destination, src_dir_fd=directory_fd)
                        else:
                            # 创建硬链接不会替换已有目标，临时名称由下方 finally 统一清理。
                            try:
                                os.link(name, destination, src_dir_fd=directory_fd, follow_symlinks=False)
                            except FileExistsError as error:
                                raise FileExistsError("保存位置已有文件，未覆盖。") from error

                    yield file, publish
            finally:
                try:
                    os.unlink(name, dir_fd=directory_fd)
                except FileNotFoundError: # 已提交
                    pass
        finally:
            os.close(directory_fd)
    finally:
        try:
            if original.st_uid == os.geteuid() and os.path.samestat(original, directory.lstat()):
                directory.rmdir()
        except FileNotFoundError:
            pass
