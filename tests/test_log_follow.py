"""The log window's follower (#252): Spinema's log as it grows, across rotation
and truncation, without a display."""
import os
from pathlib import Path

import pytest

import log_follow
from log_follow import LogFollower


def _rotate(log: Path) -> None:
    """What RotatingFileHandler does: spinema.log -> spinema.log.1, a new file."""
    first, second = log.with_name(log.name + ".1"), log.with_name(log.name + ".2")
    if first.exists():
        os.replace(first, second)              # kept, as backupCount does: no inode reused
    os.replace(log, first)
    log.write_text("", encoding="utf-8")


def test_starts_with_the_tail(tmp_path: Path) -> None:
    log = tmp_path / "spinema.log"
    log.write_text("".join(f"line {i}\n" for i in range(100)), encoding="utf-8")
    follower = LogFollower(log, tail_lines=3)
    assert follower.read() == "line 97\nline 98\nline 99\n"
    assert follower.read() == ""


def test_follows_appends(tmp_path: Path) -> None:
    log = tmp_path / "spinema.log"
    log.write_text("old\n", encoding="utf-8")
    follower = LogFollower(log)
    assert follower.read() == "old\n"
    with log.open("a", encoding="utf-8") as f:
        f.write("new one\n")
    assert follower.read() == "new one\n"


def test_a_partial_line_waits_for_its_end(tmp_path: Path) -> None:
    log = tmp_path / "spinema.log"
    log.write_text("", encoding="utf-8")
    follower = LogFollower(log)
    with log.open("a", encoding="utf-8") as f:
        f.write("half")
    assert follower.read() == ""
    with log.open("a", encoding="utf-8") as f:
        f.write(" and the rest\n")
    assert follower.read() == "half and the rest\n"


def test_rotation_loses_nothing(tmp_path: Path) -> None:
    """Lines written just before the rotation are read from spinema.log.1."""
    log = tmp_path / "spinema.log"
    log.write_text("a\n", encoding="utf-8")
    follower = LogFollower(log)
    assert follower.read() == "a\n"
    with log.open("a", encoding="utf-8") as f:
        f.write("b\n")
    _rotate(log)
    with log.open("a", encoding="utf-8") as f:
        f.write("c\n")
    assert follower.read() == "b\nc\n"
    with log.open("a", encoding="utf-8") as f:
        f.write("d\n")
    assert follower.read() == "d\n"


def test_truncation_starts_over(tmp_path: Path) -> None:
    log = tmp_path / "spinema.log"
    log.write_text("a long first line\n", encoding="utf-8")
    follower = LogFollower(log)
    follower.read()
    log.write_text("x\n", encoding="utf-8")     # same file, shorter
    assert follower.read() == "x\n"


def test_no_file_yet(tmp_path: Path) -> None:
    log = tmp_path / "spinema.log"
    follower = LogFollower(log)
    assert follower.read() == ""
    log.write_text("first\n", encoding="utf-8")
    assert follower.read() == "first\n"


def test_bad_bytes_do_not_stop_it(tmp_path: Path) -> None:
    log = tmp_path / "spinema.log"
    log.write_bytes(b"caf\xe9\n")
    assert LogFollower(log).read() == "caf�\n"


def test_does_not_hold_the_file_open(tmp_path: Path) -> None:
    """On Windows an open file cannot be renamed: the handler's rotation would
    fail while the window is open. Each read opens and closes it."""
    log = tmp_path / "spinema.log"
    log.write_text("a\n", encoding="utf-8")
    follower = LogFollower(log)
    follower.read()
    _rotate(log)                                # fails on Windows if held open
    assert follower.read() == ""


def test_tail_of_a_long_file_starts_on_a_whole_line(tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the end of a big file is read: the line it starts in the middle of
    is dropped, not shown cut."""
    monkeypatch.setattr(log_follow, "TAIL_BYTES", 25)
    log = tmp_path / "spinema.log"
    log.write_text("".join(f"line number {i}\n" for i in range(10)), encoding="utf-8")
    assert LogFollower(log).read() == "line number 9\n"


def test_rotated_twice_reads_the_new_file(tmp_path: Path) -> None:
    """spinema.log.1 is no longer the file it was reading (two rotations between
    two reads): what is left of it is lost, the new file is read from its start."""
    log = tmp_path / "spinema.log"
    log.write_text("a\n", encoding="utf-8")
    follower = LogFollower(log)
    follower.read()
    _rotate(log)
    log.write_text("bb\nXX\n", encoding="utf-8")     # the next .1, never read
    _rotate(log)
    log.write_text("z\n", encoding="utf-8")
    assert follower.read() == "z\n"


def test_windows_line_ends(tmp_path: Path) -> None:
    """The log written on Windows (text mode) ends its lines with CR LF: shown
    as plain line ends, not with a stray character."""
    log = tmp_path / "spinema.log"
    log.write_bytes(b"one\r\ntwo\r\n")
    assert LogFollower(log).read() == "one\ntwo\n"
