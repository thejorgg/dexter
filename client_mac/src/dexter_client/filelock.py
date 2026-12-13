import os
import sys
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from dexter_client.config import HOLDER_SEPARATOR, LOCK_FILE_NAME

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

HOLDER_READ_BYTES = 256
WINDOWS_LOCK_OFFSET = 1 << 20
OPEN_FLAGS = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)


@dataclass(frozen=True)
class Holder:
    pid: int
    started_at: str


class ScreenBusy(Exception):

    def __init__(self, holder: Holder | None) -> None:
        if holder is None:
            super().__init__("Another VLA session holds the screen. Its holder did not write its process id yet.")
        else:
            super().__init__(
                f"Another VLA session holds the screen: process {holder.pid}, started {holder.started_at}. "
                "Close that session first."
            )


if sys.platform == "win32":

    def try_lock(fd: int) -> bool:
        os.lseek(fd, WINDOWS_LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def unlock(fd: int) -> None:
        os.lseek(fd, WINDOWS_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

    def read_start(fd: int, size: int) -> bytes:
        os.lseek(fd, 0, os.SEEK_SET)
        return os.read(fd, size)

    def write_start(fd: int, data: bytes) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, data)

else:

    def try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)

    def read_start(fd: int, size: int) -> bytes:
        return os.pread(fd, size, 0)

    def write_start(fd: int, data: bytes) -> None:
        os.pwrite(fd, data, 0)


def read_holder(fd: int) -> Holder | None:
    text = read_start(fd, HOLDER_READ_BYTES).decode(errors="replace").strip()
    pid, _, started_at = text.partition(HOLDER_SEPARATOR)
    if not pid.isdigit() or not started_at:
        return None
    return Holder(int(pid), started_at)


class ScreenLock:

    def __init__(self, directory: Path) -> None:
        self.path = directory / LOCK_FILE_NAME
        self.fd: int | None = None
        self.guard = threading.Lock()

    def acquire(self) -> None:
        if self.fd is not None:
            raise RuntimeError("this process already holds the screen lock")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, OPEN_FLAGS, 0o600)
        try:
            locked = try_lock(fd)
            if not locked:
                holder = read_holder(fd)
        except BaseException:
            os.close(fd)
            raise
        if not locked:
            os.close(fd)
            raise ScreenBusy(holder)
        self.fd = fd
        self.write_holder(fd)

    def write_holder(self, fd: int) -> None:
        started_at = datetime.now(UTC).isoformat(timespec="seconds")
        os.ftruncate(fd, 0)
        write_start(fd, f"{os.getpid()}{HOLDER_SEPARATOR}{started_at}".encode())

    def release(self) -> None:
        with self.guard:
            fd, self.fd = self.fd, None
        if fd is not None:
            try:
                os.ftruncate(fd, 0)
                unlock(fd)
            finally:
                os.close(fd)
