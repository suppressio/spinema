"""
log_follow.py — follows Spinema's log file as it grows (#252), for the tray's
log window: the end of the file first, then every complete new line, across
the rotation RotatingFileHandler does (spinema.log -> spinema.log.1) and a
truncation.

The file is opened and closed at every read: on Windows a file held open cannot
be renamed, and the program's rotation would fail while the window is open. A
rotation that lands during a read still fails; logging retries it at the next
line, so the file only grows a little past its limit.
"""
from pathlib import Path

TAIL_BYTES = 256 * 1024          # read back at most this much for the first lines


class LogFollower:
    def __init__(self, path: Path, tail_lines: int = 200) -> None:
        self.path = path
        self._tail_lines = tail_lines
        self._id: tuple[int, int] | None = None     # (device, inode) of the file read
        self._offset = 0
        self._started = False

    @staticmethod
    def _identity(path: Path) -> tuple[tuple[int, int], int] | None:
        try:
            st = path.stat()
        except OSError:
            return None
        return (st.st_dev, st.st_ino), st.st_size

    def _read_from(self, path: Path, offset: int) -> tuple[bytes, int]:
        """Complete lines from offset on, and the offset after them."""
        try:
            with path.open("rb") as f:
                f.seek(offset)
                data = f.read()
        except OSError:
            return b"", offset
        end = data.rfind(b"\n") + 1                  # a partial line waits
        return data[:end], offset + end

    def _tail(self, size: int) -> bytes:
        start = max(0, size - TAIL_BYTES)
        data, self._offset = self._read_from(self.path, start)
        if start > 0:                                # the first line is cut
            data = data[data.find(b"\n") + 1:]
        return b"".join(data.splitlines(keepends=True)[-self._tail_lines:])

    def read(self) -> str:
        """The complete lines written since the last read ("" when none)."""
        current = self._identity(self.path)
        if current is None:
            return ""
        file_id, size = current
        if not self._started:
            self._started = True
            self._id = file_id
            return self._text(self._tail(size))
        out = b""
        if file_id != self._id:
            # rotated: the rest of the file we were reading is now spinema.log.1
            rotated = self.path.with_name(self.path.name + ".1")
            old = self._identity(rotated)
            if old is not None and old[0] == self._id:
                out, _ = self._read_from(rotated, self._offset)
            self._id, self._offset = file_id, 0
        elif size < self._offset:                    # truncated
            self._offset = 0
        data, self._offset = self._read_from(self.path, self._offset)
        return self._text(out + data)

    @staticmethod
    def _text(data: bytes) -> str:
        """Windows writes the log in text mode: CR LF line ends become LF."""
        return data.decode("utf-8", errors="replace").replace("\r\n", "\n")


__all__ = ["TAIL_BYTES", "LogFollower"]
