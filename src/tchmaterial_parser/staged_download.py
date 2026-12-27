from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
import os
from pathlib import Path
from typing import BinaryIO


def stage_download(save_path: str) -> AbstractContextManager[tuple[BinaryIO, Callable[[], None]]]:
    """在目标卷暂存下载，完成后提交本任务打开的文件。"""
    destination = Path(os.path.abspath(save_path))
    return _stage_windows(destination) if os.name == "nt" else _stage_posix(destination)


@contextmanager
def _stage_windows(destination: Path) -> Iterator[tuple[BinaryIO, Callable[[], None]]]:
    import msvcrt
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
            win32file.SetFileInformationByHandle(handle, win32file.FileDispositionInfo, True)
        finally:
            handle.Close()
        raise
    native_handle = handle.Detach() # 由 Python 文件对象负责关闭句柄
    published = False
    with os.fdopen(fd, "w+b") as file:
        def publish() -> None:
            nonlocal published
            file.flush()
            win32file.SetFileInformationByHandle(native_handle, win32file.FileRenameInfo, {
                "ReplaceIfExists": True, "RootDirectory": None, "FileName": str(destination),
            })
            published = True

        try:
            yield file, publish
        finally:
            if not published:
                win32file.SetFileInformationByHandle(native_handle, win32file.FileDispositionInfo, True)


@contextmanager
def _stage_posix(destination: Path) -> Iterator[tuple[BinaryIO, Callable[[], None]]]:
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
                        os.replace(name, destination, src_dir_fd=directory_fd)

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
