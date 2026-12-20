"""bd3d_fs.py: the program around library.py — argument parsing, the program's
own log file, its version string, and the drive watcher that adds/removes a
disc's files on insertion/eject."""
import io
import json
import logging
import logging.handlers
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Self, cast, override
from unittest.mock import Mock

import pytest

import bd3d_fs
import osplatform
import sources
from fakes import FakeBluray, opener
from library import Library, Shelf
from osplatform import DriveStatus, default_mount_point
from sources import Source, UnsupportedDiscError
from status import DriveReport, StatusFile
from test_library import DiscSource
from tree import FileEntry, Tree


class FakeStop:
    """A stand-in for the threading.Event watch_drive polls: wait() advances a
    fake clock instead of really sleeping, and never reports stopped."""

    def __init__(self) -> None:
        self.now = 0.0

    def is_set(self) -> bool:
        return False

    def wait(self, timeout: float) -> bool:
        self.now += timeout
        return False


@pytest.fixture
def fake_stop(monkeypatch: pytest.MonkeyPatch) -> FakeStop:
    """A stop that advances the fake clock, on a host with no drive events:
    these tests go through the timer's waits (#292, #293, #294), and udev,
    WM_DEVICECHANGE or DiskArbitration would wait for an event that never comes
    (on the Windows runner the tests hung there until the job was cancelled)."""
    for flag in ("LINUX", "MACOS", "WINDOWS"):
        monkeypatch.setattr(osplatform, flag, False)
    return FakeStop()


class RecordingStatus(StatusFile):
    """The status file, also keeping every report in order (#250)."""

    def __init__(self, path: Path) -> None:
        self.reports: list[DriveReport] = []
        super().__init__(path)

    @override
    def report(self, device: str, report: DriveReport) -> None:
        self.reports.append(report)
        super().report(device, report)


@pytest.fixture(autouse=True)
def status_in_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """main() writes its status file here, never in the user's state folder."""
    path = tmp_path / "state" / "status.json"
    monkeypatch.setattr(bd3d_fs, "status_file_path", lambda: path)
    return path


@pytest.fixture(autouse=True)
def no_media_generation(monkeypatch: pytest.MonkeyPatch) -> None:
    """The drive watch tests fake the drive: none of them asks the real one."""
    def unknown(device: str) -> int | None:
        return None

    monkeypatch.setattr(bd3d_fs, "media_generation", unknown)


def test_program_version(tmp_path: Path) -> None:
    (tmp_path / "version").write_text("v1.0.0-3-gabc1234\n")
    assert bd3d_fs.program_version(tmp_path) == "v1.0.0-3-gabc1234"
    empty = tmp_path / "not-installed"
    empty.mkdir()
    assert bd3d_fs.program_version(empty) == "unknown"          # no file, not a git clone
    # from a clone: whatever git describe says (a tag, or the commit before any tag)
    assert bd3d_fs.program_version().strip()


def test_log_to_file(tmp_path: Path) -> None:
    path = tmp_path / "state" / "spinema.log"
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        bd3d_fs.log_to_file(str(path))
        bd3d_fs.log.warning("hello from the test")
        for h in root.handlers:
            h.flush()
        assert "hello from the test" in path.read_text()
    finally:
        for h in root.handlers[:]:
            if h not in before:
                root.removeHandler(h)
                h.close()
    bd3d_fs.log_to_file("none")                          # no file, no error
    assert root.handlers == before


def test_watch_drive(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                     fake_stop: FakeStop) -> None:
    ok, no_disc, tray, busy = (DriveStatus.DISC, DriveStatus.EMPTY, DriveStatus.EMPTY,
                                DriveStatus.UNKNOWN)
    # 1st disc: 3 failed attempts (retried every RETRY_AFTER = 3 polls), then left alone
    statuses = iter([ok, ok, busy, ok, no_disc, ok, ok, ok, ok, busy, no_disc, tray, tray,
                     ok, ok, no_disc, no_disc, ok, ok, ok, ok, ok])
    events: list[str] = []

    class NoMoreStatusError(Exception):
        pass

    def status(device: str) -> DriveStatus:
        try:
            return next(statuses)
        except StopIteration:
            raise NoMoreStatusError from None

    opened = iter([OSError("cannot decrypt")] * 3 + [DiscSource(str(tmp_path / "d")),
                                                       OSError("read error"),
                                                       DiscSource(str(tmp_path / "d"))])

    def open_disc(device: str, langs: list[str] | None, *,
                  lookup_enabled: bool = False) -> list[Source]:
        assert lookup_enabled                    # --lookup reaches every open (#84)
        item = next(opened)
        if isinstance(item, Exception):
            raise item
        return [item]

    class Lib:
        def add(self, source: Source) -> list[FileEntry]:
            events.append("add")
            return []

        def remove(self, entries: Sequence[FileEntry]) -> None:
            events.append(f"remove {len(entries)}")

    monkeypatch.setattr(bd3d_fs, "drive_status", status)
    monkeypatch.setattr(bd3d_fs, "open_disc", open_disc)
    monkeypatch.setattr(bd3d_fs, "RETRY_AFTER", 9)

    monkeypatch.setattr(bd3d_fs.time, "monotonic", lambda: fake_stop.now)
    with pytest.raises(NoMoreStatusError):
        bd3d_fs.watch_drive("/dev/sr0", Lib(), None, True, StatusFile(tmp_path / "s.json"),
                            cast("threading.Event", fake_stop))
    # 1st disc: cannot be opened, retried twice, then not again while it stays in;
    # a busy drive and a single "no disc" are not an eject; two in a row are;
    # the 2nd disc opens; the 3rd fails once (a read error) and opens on the retry
    assert events == ["remove 0", "add", "remove 0", "add"]
    assert next(opened, None) is None


def test_watch_drive_does_not_retry_a_definitive_rejection(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        caplog: pytest.LogCaptureFixture, fake_stop: FakeStop) -> None:
    # a BD+ disc this program cannot decrypt (#89): one attempt, no retry, even
    # though RETRY_AFTER is already passed at the very next poll; eject/reinsert
    # starts over like any other disc
    ok, no_disc = DriveStatus.DISC, DriveStatus.EMPTY
    statuses = iter([ok, ok, ok, no_disc, no_disc, ok])

    class NoMoreStatusError(Exception):
        pass

    def status(device: str) -> DriveStatus:
        try:
            return next(statuses)
        except StopIteration:
            raise NoMoreStatusError from None

    opened = iter([UnsupportedDiscError("BD+ disc: not decrypted"),
                   DiscSource(str(tmp_path / "d"))])

    def open_disc(device: str, langs: list[str] | None, *,
                  lookup_enabled: bool = False) -> list[Source]:
        item = next(opened)
        if isinstance(item, Exception):
            raise item
        return [item]

    class Lib:
        def add(self, source: Source) -> list[FileEntry]:
            events.append("add")
            return []

        def remove(self, entries: Sequence[FileEntry]) -> None:
            events.append(f"remove {len(entries)}")

    events: list[str] = []
    monkeypatch.setattr(bd3d_fs, "drive_status", status)
    monkeypatch.setattr(bd3d_fs, "open_disc", open_disc)
    monkeypatch.setattr(bd3d_fs, "RETRY_AFTER", 1)   # would be retried almost at once if allowed

    monkeypatch.setattr(bd3d_fs.time, "monotonic", lambda: fake_stop.now)
    with caplog.at_level(logging.INFO, logger=bd3d_fs.log.name), \
            pytest.raises(NoMoreStatusError):
        bd3d_fs.watch_drive("/dev/sr0", Lib(), None, False, StatusFile(tmp_path / "s.json"),
                            cast("threading.Event", fake_stop))
    assert events == ["remove 0", "add"]
    assert next(opened, None) is None            # open_disc called exactly twice: no retry
    messages = [r.getMessage() for r in caplog.records]
    assert any("giving up" in m for m in messages)
    assert not any("attempt 2" in m for m in messages)


def test_watch_drive_logs_the_drive_by_the_name_the_user_reads(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        caplog: pytest.LogCaptureFixture, fake_stop: FakeStop) -> None:
    """macOS: the log names a drive by vendor and product, not its IOKit path (#311)."""
    path = "IOService:/AppleACPIPlatformExpert/PCI0@0/IODVDServices"
    statuses = iter([DriveStatus.DISC])

    class NoMoreStatusError(Exception):
        pass

    def status(device: str) -> DriveStatus:
        assert device == path                  # the drive is still asked by its path
        try:
            return next(statuses)
        except StopIteration:
            raise NoMoreStatusError from None

    def open_disc(device: str, langs: list[str] | None, *,
                  lookup_enabled: bool = False) -> list[Source]:
        raise UnsupportedDiscError("BD+ disc: not decrypted")

    monkeypatch.setattr(bd3d_fs, "drive_status", status)
    monkeypatch.setattr(bd3d_fs, "open_disc", open_disc)
    def same(device: str) -> str:
        return device

    def readable(node: str) -> None:
        pass

    class Lib:
        def add(self, source: Source) -> list[FileEntry]:
            return []

        def remove(self, entries: Sequence[FileEntry]) -> None:
            pass

    monkeypatch.setattr(bd3d_fs, "disc_path", same)
    monkeypatch.setattr(bd3d_fs, "ensure_readable", readable)
    monkeypatch.setattr(bd3d_fs.time, "monotonic", lambda: fake_stop.now)
    with caplog.at_level(logging.INFO, logger=bd3d_fs.log.name), \
            pytest.raises(NoMoreStatusError):
        bd3d_fs.watch_drive(path, Lib(), None, False, StatusFile(tmp_path / "s.json"),
                            cast("threading.Event", fake_stop), name="QEMU QEMU CD-ROM")
    messages = [r.getMessage() for r in caplog.records]
    assert messages and all(m.startswith("QEMU QEMU CD-ROM: ") for m in messages), messages


def test_watch_drive_reports_to_the_status_file(monkeypatch: pytest.MonkeyPatch,
                                               tmp_path: Path, fake_stop: FakeStop) -> None:
    """#250: what the tray reads. Empty at start, scanning while a disc is opened,
    then ready with the disc's name, hash and lookup outcome, or error with the
    reason; empty again on eject."""
    ok, no_disc = DriveStatus.DISC, DriveStatus.EMPTY
    statuses = iter([no_disc, ok, no_disc, no_disc, ok])

    class NoMoreStatusError(Exception):
        pass

    def status(device: str) -> DriveStatus:
        try:
            return next(statuses)
        except StopIteration:
            raise NoMoreStatusError from None

    movie = DiscSource(str(tmp_path / "d"))
    movie.disc_name, movie.content_hash, movie.lookup_outcome = "TRON_LEGACY_3D", "ABC", "found"
    opened = iter([movie, UnsupportedDiscError("/dev/sr0: BD+ disc: not decrypted")])

    def open_disc(device: str, langs: list[str] | None, *,
                  lookup_enabled: bool = False) -> list[Source]:
        item = next(opened)
        if isinstance(item, Exception):
            raise item
        return [item]

    class Lib:
        def add(self, source: Source) -> list[FileEntry]:
            return []

        def remove(self, entries: Sequence[FileEntry]) -> None:
            pass

    monkeypatch.setattr(bd3d_fs, "drive_status", status)
    monkeypatch.setattr(bd3d_fs, "open_disc", open_disc)
    recorder = RecordingStatus(tmp_path / "status.json")
    monkeypatch.setattr(bd3d_fs.time, "monotonic", lambda: fake_stop.now)
    with pytest.raises(NoMoreStatusError):
        bd3d_fs.watch_drive("/dev/sr0", Lib(), None, True, recorder,
                            cast("threading.Event", fake_stop))
    assert recorder.reports == [
        DriveReport("empty"),
        DriveReport("scanning"),
        DriveReport("ready", title="TRON_LEGACY_3D", content_hash="ABC", lookup="found",
                    sub_langs=("ita", "eng", "fra")),
        DriveReport("empty"),
        DriveReport("scanning"),
        DriveReport("error", message="BD+ disc: not decrypted", retrying=False),
    ]


def test_watch_drive_sees_a_quick_swap(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                      fake_stop: FakeStop) -> None:
    """#282: a swap with the tray open 2.6 s gives one "no disc" answer, then "not
    ready" while the new disc spins up: never two "no disc" in a row. The media
    generation the OS keeps moves all the same, and the new disc is opened. Values
    as recorded on a real drive (Linux, CDROM_TIMED_MEDIA_CHANGE)."""
    ok, no_disc, busy = DriveStatus.DISC, DriveStatus.EMPTY, DriveStatus.UNKNOWN
    polls = iter([(ok, 100), (ok, 100), (no_disc, 100), (busy, 2046), (busy, 2049),
                  (ok, 2065), (ok, 2065), (ok, 2065)])
    generation: list[int | None] = [None]
    events: list[str] = []

    class NoMoreStatusError(Exception):
        pass

    def status(device: str) -> DriveStatus:
        try:
            drive, generation[0] = next(polls)
        except StopIteration:
            raise NoMoreStatusError from None
        return drive

    discs = iter(["Mad Max", "The Dark Knight Rises"])

    def open_disc(device: str, langs: list[str] | None, *,
                  lookup_enabled: bool = False) -> list[Source]:
        movie = DiscSource(str(tmp_path / "d"))
        movie.disc_name = next(discs)
        events.append(f"open {movie.disc_name}")
        return [movie]

    class Lib:
        def add(self, source: Source) -> list[FileEntry]:
            return []

        def remove(self, entries: Sequence[FileEntry]) -> None:
            events.append("remove")

    monkeypatch.setattr(bd3d_fs, "drive_status", status)
    def current(device: str) -> int | None:
        return generation[0]

    monkeypatch.setattr(bd3d_fs, "media_generation", current)
    monkeypatch.setattr(bd3d_fs, "open_disc", open_disc)
    recorder = RecordingStatus(tmp_path / "status.json")
    monkeypatch.setattr(bd3d_fs.time, "monotonic", lambda: fake_stop.now)
    with pytest.raises(NoMoreStatusError):
        bd3d_fs.watch_drive("/dev/sr0", Lib(), None, False, recorder,
                            cast("threading.Event", fake_stop))
    assert events == ["open Mad Max", "remove", "open The Dark Knight Rises"]
    assert [r.title for r in recorder.reports if r.state == "ready"] == \
        ["Mad Max", "The Dark Knight Rises"]
    assert recorder.reports[-1].state == "ready"


def test_watch_drive_sees_a_swap_while_the_disc_is_opened(monkeypatch: pytest.MonkeyPatch,
                                                          tmp_path: Path,
                                                          fake_stop: FakeStop) -> None:
    """#282, review: a swap while open_disc() still reads the old disc moves the
    generation before it returns; the next poll must still see it as a change."""
    generation = [100]
    polls = iter([DriveStatus.DISC] * 3)
    events: list[str] = []

    class NoMoreStatusError(Exception):
        pass

    def status(device: str) -> DriveStatus:
        try:
            return next(polls)
        except StopIteration:
            raise NoMoreStatusError from None

    def current(device: str) -> int | None:
        return generation[0]

    discs = iter(["Mad Max", "The Dark Knight Rises"])

    def open_disc(device: str, langs: list[str] | None, *,
                  lookup_enabled: bool = False) -> list[Source]:
        movie = DiscSource(str(tmp_path / "d"))
        movie.disc_name = next(discs)
        events.append(f"open {movie.disc_name}")
        generation[0] += 1           # swapped while the old disc was being read
        return [movie]

    class Lib:
        def add(self, source: Source) -> list[FileEntry]:
            return []

        def remove(self, entries: Sequence[FileEntry]) -> None:
            events.append("remove")

    monkeypatch.setattr(bd3d_fs, "drive_status", status)
    monkeypatch.setattr(bd3d_fs, "media_generation", current)
    monkeypatch.setattr(bd3d_fs, "open_disc", open_disc)
    monkeypatch.setattr(bd3d_fs.time, "monotonic", lambda: fake_stop.now)
    with pytest.raises(NoMoreStatusError):
        bd3d_fs.watch_drive("/dev/sr0", Lib(), None, False,
                            RecordingStatus(tmp_path / "status.json"),
                            cast("threading.Event", fake_stop))
    assert events[:3] == ["open Mad Max", "remove", "open The Dark Knight Rises"]


def test_watch_drive_reports_a_retry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                      fake_stop: FakeStop) -> None:
    """#250: a disc that fails once is reported as an error still being retried,
    then ready once the next attempt opens it."""
    statuses = iter([DriveStatus.DISC] * 3)

    class NoMoreStatusError(Exception):
        pass

    def status(device: str) -> DriveStatus:
        try:
            return next(statuses)
        except StopIteration:
            raise NoMoreStatusError from None

    opened = iter([OSError("read error"), DiscSource(str(tmp_path / "d"))])

    def open_disc(device: str, langs: list[str] | None, *,
                  lookup_enabled: bool = False) -> list[Source]:
        item = next(opened)
        if isinstance(item, Exception):
            raise item
        return [item]

    class Lib:
        def add(self, source: Source) -> list[FileEntry]:
            return []

    monkeypatch.setattr(bd3d_fs, "drive_status", status)
    monkeypatch.setattr(bd3d_fs, "open_disc", open_disc)
    monkeypatch.setattr(bd3d_fs, "RETRY_AFTER", 3)
    recorder = RecordingStatus(tmp_path / "status.json")
    monkeypatch.setattr(bd3d_fs.time, "monotonic", lambda: fake_stop.now)
    with pytest.raises(NoMoreStatusError):
        bd3d_fs.watch_drive("/dev/sr0", cast("Shelf", Lib()), None, False, recorder,
                            cast("threading.Event", fake_stop))
    assert [(r.state, r.retrying) for r in recorder.reports] == [
        ("empty", False), ("scanning", False), ("error", True), ("scanning", False),
        ("ready", False)]


def test_watch_drive_reports_a_disc_the_user_cannot_read(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_stop: FakeStop) -> None:
    """macOS (#295): the disc's device node may be root:operator. The reason is
    reported (it tells what to do) and the next attempt asks again."""
    statuses = iter([DriveStatus.DISC] * 3)

    class NoMoreStatusError(Exception):
        pass

    def status(device: str) -> DriveStatus:
        try:
            return next(statuses)
        except StopIteration:
            raise NoMoreStatusError from None

    answers = iter([PermissionError("/dev/rdisk3: this user cannot read the disc"), None])
    checked: list[str] = []

    def ensure_readable(node: str) -> None:
        checked.append(node)
        answer = next(answers)
        if answer is not None:
            raise answer

    def open_disc(device: str, langs: list[str] | None, *,
                  lookup_enabled: bool = False) -> list[Source]:
        return [DiscSource(str(tmp_path / "d"))]

    class Lib:
        def add(self, source: Source) -> list[FileEntry]:
            return []

    monkeypatch.setattr(bd3d_fs, "drive_status", status)
    monkeypatch.setattr(bd3d_fs, "ensure_readable", ensure_readable)
    monkeypatch.setattr(bd3d_fs, "open_disc", open_disc)

    def disc_path(device: str) -> str:
        return "/dev/rdisk3"

    monkeypatch.setattr(bd3d_fs, "disc_path", disc_path)
    monkeypatch.setattr(bd3d_fs, "RETRY_AFTER", 3)
    recorder = RecordingStatus(tmp_path / "status.json")
    monkeypatch.setattr(bd3d_fs.time, "monotonic", lambda: fake_stop.now)
    with pytest.raises(NoMoreStatusError):
        bd3d_fs.watch_drive("IOService:/drive", cast("Shelf", Lib()), None, False, recorder,
                            cast("threading.Event", fake_stop))
    assert checked == ["/dev/rdisk3", "/dev/rdisk3"]
    assert [(r.state, r.retrying) for r in recorder.reports] == [
        ("empty", False), ("scanning", False), ("error", True), ("scanning", False),
        ("ready", False)]
    assert "cannot read the disc" in (recorder.reports[2].message or "")


def test_status_heartbeat_until_stopped(tmp_path: Path) -> None:
    """#250: the file is rewritten every HEARTBEAT seconds until the program stops."""
    beats: list[None] = []

    class Counting(StatusFile):
        @override
        def heartbeat(self) -> None:
            beats.append(None)

    class TwoBeats:
        def __init__(self) -> None:
            self.waits: list[float] = []

        def wait(self, timeout: float) -> bool:
            self.waits.append(timeout)
            return len(self.waits) > 2

    stop = TwoBeats()
    bd3d_fs.status_heartbeat(Counting(tmp_path / "s.json"), cast("threading.Event", stop))
    assert len(beats) == 2
    assert stop.waits == [bd3d_fs.HEARTBEAT] * 3


@pytest.mark.parametrize("prefixed", [False, True])
def test_watch_drive_logs_the_device_once(monkeypatch: pytest.MonkeyPatch,
                                          caplog: pytest.LogCaptureFixture,
                                          prefixed: bool, tmp_path: Path,
                                          fake_stop: FakeStop) -> None:
    device = "/dev/sr0"
    statuses = iter([DriveStatus.DISC])                       # disc ok, then no more polls

    class NoMoreStatusError(Exception):
        pass

    def status(dev: str) -> DriveStatus:
        try:
            return next(statuses)
        except StopIteration:
            raise NoMoreStatusError from None

    def open_disc(dev: str, langs: list[str] | None, *,
                  lookup_enabled: bool = False) -> list[Source]:
        # pathless (AACS) and path-bearing ("no title found", CSS) errors alike
        prefix = f"{dev}: " if prefixed else ""
        raise OSError(prefix + "no title found")

    class Lib:
        def add(self, source: Source) -> list[FileEntry]:
            return []

        def remove(self, entries: Sequence[FileEntry]) -> None:
            pass

    monkeypatch.setattr(bd3d_fs, "drive_status", status)
    monkeypatch.setattr(bd3d_fs, "open_disc", open_disc)

    monkeypatch.setattr(bd3d_fs.time, "monotonic", lambda: fake_stop.now)
    with caplog.at_level(logging.INFO, logger=bd3d_fs.log.name), pytest.raises(NoMoreStatusError):
        bd3d_fs.watch_drive(device, Lib(), None, False, StatusFile(tmp_path / "s.json"),
                            cast("threading.Event", fake_stop))
    messages = [r.getMessage() for r in caplog.records]
    assert f"{device}: no title found" in messages              # the device, exactly once
    assert f"{device}: {device}: no title found" not in messages


@pytest.fixture
def signal_handlers() -> Iterator[None]:
    """run() installs its own SIGINT/SIGTERM handlers: put pytest's back after."""
    saved = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    yield
    for s, handler in saved.items():
        signal.signal(s, handler)


@pytest.mark.usefixtures("signal_handlers")
def test_run_fails_when_a_watcher_dies(monkeypatch: pytest.MonkeyPatch,
                                      status_in_tmp: Path) -> None:
    # a dead watcher stops the program, instead of leaving it running deaf to its drive;
    # the status file says it is no longer running (#250)
    def broken(*args: object, **kwargs: object) -> None:
        raise OSError("drive gone")

    monkeypatch.setattr(bd3d_fs, "watch_drive", broken)
    with pytest.raises(OSError, match="drive gone"):
        bd3d_fs.run(Tree(), cast("Library", Mock()), ["/dev/sr0"], None, use_fuse=False,
                    lookup_enabled=False)
    assert json.loads(status_in_tmp.read_text(encoding="utf-8"))["running"] is False


@pytest.mark.skipif(sys.platform == "win32",
                    reason="os.kill(SIGTERM) terminates the process on Windows, no handler runs"
                           " (SPN#10)")
@pytest.mark.usefixtures("signal_handlers")
@pytest.mark.parametrize("busy_in", ["open_disc", "add"])
def test_stop_while_a_disc_is_loaded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                     busy_in: str) -> None:
    # SIGTERM while a disc is loaded. Still being read: run() returns without
    # waiting for it (bounded by WORKERS_JOIN), and it is not added to the
    # library main() is tearing down. Already being added: run() waits for it,
    # so main()'s cleanup sees its files.
    busy, release, cleaning = threading.Event(), threading.Event(), threading.Event()
    added: list[Source] = []

    class SpyLock:
        """library_changing, telling when run() (the main thread) asks for it."""

        def __init__(self) -> None:
            self.lock = threading.Lock()

        def __enter__(self) -> None:
            if threading.current_thread() is threading.main_thread():
                cleaning.set()
            self.lock.acquire()

        def __exit__(self, *exc: object) -> None:
            self.lock.release()

    def open_disc(device: str, langs: list[str] | None, *,
                  lookup_enabled: bool = False) -> list[Source]:
        if busy_in == "open_disc":
            busy.set()
            assert release.wait(5)
        return [DiscSource(str(tmp_path / "d"))]

    class Lib:
        def add(self, source: Source) -> list[FileEntry]:
            if busy_in == "add":
                busy.set()
                assert release.wait(5)
            added.append(source)
            return []

    def terminate() -> None:
        assert busy.wait(5)
        os.kill(os.getpid(), signal.SIGTERM)
        if busy_in == "add":
            cleaning.wait(5)                         # run() is past WORKERS_JOIN's reach
            release.set()

    monkeypatch.setattr(bd3d_fs, "drive_status", Mock(return_value=DriveStatus.DISC))
    monkeypatch.setattr(bd3d_fs, "open_disc", open_disc)
    monkeypatch.setattr(bd3d_fs, "WORKERS_JOIN", 0.1)
    monkeypatch.setattr(bd3d_fs, "library_changing", SpyLock())
    helper = threading.Thread(target=terminate)
    helper.start()
    try:
        bd3d_fs.run(Tree(), cast("Library", Lib()), ["/dev/sr0"], None, use_fuse=False,
                    lookup_enabled=False)
        done_before_return = list(added)
        watcher = [t for t in threading.enumerate() if t.name == "/dev/sr0"]
    finally:
        release.set()
        helper.join(5)
    if busy_in == "add":
        assert len(done_before_return) == 1          # run() waited for it
        assert not watcher
    else:
        assert len(watcher) == 1                     # still reading: not waited for
        watcher[0].join(5)
        assert not watcher[0].is_alive()
        assert added == []


@pytest.mark.parametrize("value", ["0", "-1", "65536", "http"])
def test_http_port_rejects_unusable_ports(value: str) -> None:
    with pytest.raises(SystemExit):
        bd3d_fs.build_parser().parse_args(["--http-port", value, "x.mkv"])


def test_http_port_accepts_a_real_port() -> None:
    assert bd3d_fs.build_parser().parse_args(["--http-port", "8200", "x.mkv"]).http_port == 8200


def test_mount_default_is_the_platform_one() -> None:
    # the installer only creates the shared folder: spinema mounts Disks inside it
    # (#196 on Linux, #106 on Windows)
    assert bd3d_fs.build_parser().parse_args(["x.mkv"]).mount == default_mount_point()


def test_mount_point_on_windows_is_left_to_winfsp(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # WinFsp creates the mount folder itself and fails if it exists: only its
    # parent is made, e.g. share/ when started by hand outside the installer
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    mount = tmp_path / "share" / "Disks"
    bd3d_fs.prepare_mount_point(str(mount))
    assert mount.parent.is_dir()
    assert not mount.exists()


def test_mount_point_existing_on_windows_means_spinema_is_running(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # WinFsp deletes its folder on unmount, and Windows on a crash: one still
    # there is another spinema's mount, or a folder someone made
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    mount = tmp_path / "Disks"
    mount.mkdir()
    with pytest.raises(SystemExit) as error:
        bd3d_fs.prepare_mount_point(str(mount))
    message = str(error.value)
    assert "Is spinema already running?" in message
    assert "delete the folder" in message


def test_mount_point_parent_not_writable_on_windows(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # the installer grants the user Modify on share\ only
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    mount = str(tmp_path / "share" / "Disks")
    monkeypatch.setattr(bd3d_fs.os, "makedirs",
                        Mock(side_effect=PermissionError(13, "Permission denied", mount)))
    with pytest.raises(SystemExit) as error:
        bd3d_fs.prepare_mount_point(mount)
    message = str(error.value)
    assert f"cannot create the folder of {mount}" in message
    assert "group spinema" not in message


def test_mount_point_is_created_group_writable(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(osplatform, "WINDOWS", False)   # Linux's own
    # the .deb's /srv/spinema is shared by group spinema: whoever starts spinema
    # first creates Disks, and the other members must be able to mount on it too
    mount = tmp_path / "spinema" / "Disks"
    bd3d_fs.prepare_mount_point(str(mount))
    assert mount.is_dir()
    if sys.platform != "win32":
        assert mount.stat().st_mode & 0o020


def test_mount_point_left_by_a_crash_says_how_to_free_it(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    monkeypatch.setattr(osplatform, "WINDOWS", False)   # Linux's own
    # a FUSE mount left by a crash: isdir() is False (ENOTCONN), mkdir says EEXIST
    mount = str(tmp_path / "Disks")
    monkeypatch.setattr(bd3d_fs.os, "makedirs",
                        Mock(side_effect=FileExistsError(17, "File exists", mount)))
    with pytest.raises(SystemExit) as error:
        bd3d_fs.prepare_mount_point(mount)
    assert f"fusermount3 -u {mount}" in str(error.value)


def test_mount_point_not_writable_is_a_clear_message(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(osplatform, "WINDOWS", False)   # Linux's own
    # e.g. a .deb user added to group spinema who has not logged in again yet
    mount = str(tmp_path / "Disks")
    monkeypatch.setattr(bd3d_fs.os, "makedirs",
                        Mock(side_effect=PermissionError(13, "Permission denied", mount)))
    with pytest.raises(SystemExit) as error:
        bd3d_fs.prepare_mount_point(mount)
    message = str(error.value)
    assert f"cannot create the mount point {mount}" in message
    assert "group spinema" in message


def test_http_port_default_avoids_the_minidlna_port() -> None:
    # 8200 is minidlna's own default; sharing it with a common home-server
    # package would make --share dlna/both fail to start out of the box
    assert bd3d_fs.build_parser().parse_args(["x.mkv"]).http_port != 8200


@pytest.mark.parametrize(("port", "hint_expected"), [(8200, True), (8201, False)])
def test_dlna_start_failure_hints_at_minidlna_on_port_8200(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, port: int, hint_expected: bool) -> None:
    drive = tmp_path / "sr0"
    drive.touch()
    monkeypatch.setattr(sys, "argv", ["bd3d_fs.py", "--share", "dlna", "--log", "none",
                                      "--loader", "none", "--http-port", str(port), str(drive)])
    monkeypatch.setattr(bd3d_fs.stat, "S_ISBLK", Mock(return_value=True))
    monkeypatch.setattr(bd3d_fs, "pick_encoder", Mock(return_value=("x264", "")))
    monkeypatch.setattr(bd3d_fs, "Dlna", Mock(side_effect=OSError("Address already in use")))

    with pytest.raises(SystemExit) as error:
        bd3d_fs.main()
    message = str(error.value)
    assert f"cannot start on port {port}" in message
    assert ("minidlna" in message) == hint_expected


def test_lookup_off_by_default() -> None:
    assert bd3d_fs.build_parser().parse_args(["x.mkv"]).lookup is False


def test_lookup_flag() -> None:
    assert bd3d_fs.build_parser().parse_args(["--lookup", "x.mkv"]).lookup is True


def test_dlna_only_does_not_need_fuse() -> None:
    # without FUSE the program still imports (--share dlna runs) ...
    src = Path(bd3d_fs.__file__).parent
    code = "import sys; sys.modules['mfusepy'] = None; import bd3d_fs; print('ok')"
    done = subprocess.run([sys.executable, "-c", code], cwd=src, capture_output=True,
                          text=True, check=False)
    assert done.stdout.strip() == "ok", done.stderr


def test_require_samba_on_windows_needs_no_smbd(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows shares with its own SMB server: no Samba to look for
    which = Mock(return_value=None)
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(bd3d_fs.shutil, "which", which)
    bd3d_fs.require_samba("samba", "C:/Spinema/share/Disks")
    which.assert_not_called()


@pytest.mark.parametrize("listening", [True, False])
def test_require_samba_on_macos_names_file_sharing_and_never_refuses(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
        listening: bool) -> None:
    # macOS shares with File Sharing (#309): Apple's /usr/sbin/smbd says nothing
    which = Mock(return_value=None)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform, "MACOS", True)
    monkeypatch.setattr(bd3d_fs.shutil, "which", which)
    monkeypatch.setattr(osplatform, "smb_server_listening", lambda: listening)
    with caplog.at_level(logging.INFO, logger=bd3d_fs.log.name):
        bd3d_fs.require_samba("samba", "/Users/me/Spinema/Disks")
    which.assert_not_called()
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "File Sharing" in text and "/Users/me/Spinema" in text
    for linux in ("apt", "install.sh", "smbd"):
        assert linux not in text, linux
    if listening:
        assert all(r.levelno == logging.INFO for r in caplog.records)
    else:
        assert any(r.levelno == logging.WARNING and "is off" in r.getMessage()
                   for r in caplog.records)
        assert "System Settings" in text


def test_smb_server_listening_asks_the_local_port_445(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, int]] = []

    class FakeSocket:
        def __init__(self, result: int) -> None:
            self.result = result

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def settimeout(self, _: float) -> None:
            pass

        def connect_ex(self, address: tuple[str, int]) -> int:
            calls.append(address)
            return self.result

    for result, expected in ((0, True), (61, False)):
        monkeypatch.setattr(osplatform.socket, "socket", lambda r=result: FakeSocket(r))
        assert osplatform.smb_server_listening() is expected
    assert calls == [("127.0.0.1", 445)] * 2


def test_require_fuse_without_winfsp_says_to_install_it(monkeypatch: pytest.MonkeyPatch) -> None:
    # mfusepy raises OSError, not ImportError, when it finds no WinFsp
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(bd3d_fs.importlib, "import_module",
                        Mock(side_effect=OSError("Unable to find libfuse")))
    with pytest.raises(SystemExit) as error:
        bd3d_fs.require_fuse("samba")
    message = str(error.value)
    assert "Unable to find libfuse" in message
    assert "install WinFsp" in message


def test_require_samba_looks_in_sbin(monkeypatch: pytest.MonkeyPatch) -> None:
    # Debian: smbd is in /usr/sbin, and a normal user's PATH has no sbin
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform, "MACOS", False)
    which = Mock(return_value="/usr/sbin/smbd")
    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/local/bin", "/usr/bin", "/bin"]))
    monkeypatch.setattr(bd3d_fs.shutil, "which", which)
    bd3d_fs.require_samba("samba", "/srv/spinema/Disks")
    path = which.call_args.kwargs["path"].split(os.pathsep)
    assert path[:3] == ["/usr/local/bin", "/usr/bin", "/bin"]
    assert {"/usr/sbin", "/sbin"} <= set(path)


@pytest.mark.parametrize("share", ["samba", "both", "dlna"])
@pytest.mark.parametrize("missing", [None, "samba", "fuse"])
def test_share_dependencies(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                            share: str, missing: str | None) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    monkeypatch.setattr(osplatform, "WINDOWS", False)   # Linux's own
    fuse = Mock()
    which = Mock(return_value=None if missing == "samba" else "/usr/sbin/smbd")
    import_module = Mock(wraps=bd3d_fs.importlib.import_module)
    run = Mock(side_effect=KeyboardInterrupt)
    drive = tmp_path / "sr0"
    drive.touch()
    monkeypatch.setattr(sys, "argv", ["bd3d_fs.py", "--share", share, "--log", "none",
                                      "--loader", "none", "--mount", str(tmp_path / "mnt"),
                                      str(drive)])
    monkeypatch.setattr(bd3d_fs.stat, "S_ISBLK", Mock(return_value=True))
    monkeypatch.setattr(bd3d_fs, "pick_encoder", Mock(return_value=("x264", "")))
    monkeypatch.setattr(bd3d_fs.shutil, "which", which)
    monkeypatch.setattr(bd3d_fs.importlib, "import_module", import_module)
    monkeypatch.setattr(bd3d_fs, "run", run)
    monkeypatch.setattr(bd3d_fs, "Dlna", Mock())
    monkeypatch.setitem(sys.modules, "fuse_fs", None if missing == "fuse" else fuse)

    if share != "dlna" and missing is not None:
        with pytest.raises(SystemExit) as error:
            bd3d_fs.main()
        message = str(error.value)
        assert f"--share {share}" in message
        assert f"scripts/install.sh --share {share}" in message
        if missing == "samba":
            assert "smbd is not installed" in message
            assert "sudo apt install samba" in message
        else:
            assert "FUSE, which is not installed" in message
            assert "install fuse3, or use --share dlna" in message
        fuse.mount.assert_not_called()
        run.assert_not_called()
    else:
        bd3d_fs.main()
        run.assert_called_once()
        if share == "dlna":
            which.assert_not_called()
            import_module.assert_not_called()
            fuse.mount.assert_not_called()
            assert not (tmp_path / "mnt").exists()
        else:
            which.assert_called_once()
            assert which.call_args.args == ("smbd",)
            fuse.mount.assert_called_once()
            fuse.unmount.assert_called_once()
            assert (tmp_path / "mnt").is_dir()   # created for the FUSE mount (#196)


def test_no_sources_watches_every_drive_found(monkeypatch: pytest.MonkeyPatch) -> None:
    # no positional argument at all: list_drives() stands in for a drive named on
    # the command line, and every drive it finds is watched (#90)
    run = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(sys, "argv", ["bd3d_fs.py", "--share", "dlna", "--log", "none",
                                      "--loader", "none"])
    monkeypatch.setattr(bd3d_fs, "list_drives", Mock(return_value=["/dev/sr0", "/dev/sr1"]))
    monkeypatch.setattr(bd3d_fs, "pick_encoder", Mock(return_value=("x264", "")))
    monkeypatch.setattr(bd3d_fs, "run", run)
    monkeypatch.setattr(bd3d_fs, "Dlna", Mock())
    bd3d_fs.main()
    run.assert_called_once()
    assert run.call_args.args[2] == ["/dev/sr0", "/dev/sr1"]


def test_no_sources_and_no_drive_found_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # same "no source found" error as before #90, now also reached with no
    # positional argument when the machine has no optical drive either
    monkeypatch.setattr(sys, "argv", ["bd3d_fs.py", "--log", "none", "--loader", "none"])
    monkeypatch.setattr(bd3d_fs, "list_drives", Mock(return_value=[]))
    monkeypatch.setattr(bd3d_fs, "pick_encoder", Mock(return_value=("x264", "")))
    with pytest.raises(SystemExit, match="no source found"):
        bd3d_fs.main()


def nothing_may_start(monkeypatch: pytest.MonkeyPatch) -> list[Mock]:
    """Every piece main() starts for a share, failing the test if called."""
    started: list[Mock] = []
    for name in ("pick_encoder", "Library", "Dlna", "run", "require_fuse", "discover"):
        started.append(Mock(side_effect=AssertionError(name)))
        monkeypatch.setattr(bd3d_fs, name, started[-1])
    monkeypatch.setitem(sys.modules, "fuse_fs", None)
    return started


def test_dump_structure_writes_and_exits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    folder, out = tmp_path / "Tron", tmp_path / "tron.json"
    folder.mkdir()
    disc = FakeBluray()
    monkeypatch.setattr(sources, "_open_disc", opener(disc))
    started = nothing_may_start(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["bd3d_fs.py", "--log", "none", "--dump-structure", str(out),
                                      str(folder)])
    bd3d_fs.main()
    data = json.loads(out.read_text(encoding="utf-8"))
    assert (data["format"], data["kind"], data["volume_id"]) == (1, "bluray", "TRON_LEGACY_3D")
    assert disc.closed
    for mock in started:
        mock.assert_not_called()


def test_dump_structure_takes_one_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # not the first and a silent drop of the others: the user named two discs
    out = tmp_path / "out.json"
    nothing_may_start(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["bd3d_fs.py", "--log", "none", "--dump-structure", str(out),
                                      str(tmp_path), "/dev/sr0"])
    with pytest.raises(SystemExit, match="takes one disc, drive, ISO or folder, not 2"):
        bd3d_fs.main()
    assert not out.exists()


@pytest.mark.parametrize("error", [None, "no title found"])
def test_dump_structure_unreadable_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                          error: str | None) -> None:
    folder, out = tmp_path / "Tron", tmp_path / "out.json"
    if error is not None:
        folder.mkdir()

    def dump_structure(path: str) -> str:
        raise OSError(f"{path}: {error}")       # as open_disc's errors: the path first

    monkeypatch.setattr(bd3d_fs, "dump_structure", dump_structure)
    nothing_may_start(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["bd3d_fs.py", "--log", "none", "--dump-structure", str(out),
                                      str(folder)])
    with pytest.raises(SystemExit) as exc:
        bd3d_fs.main()
    message = str(exc.value)
    assert message == (f"not found: {folder}" if error is None else f"{folder}: {error}")
    assert not out.exists()


def test_dump_structure_unwritable_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    out = tmp_path / "missing" / "out.json"
    monkeypatch.setattr(bd3d_fs, "dump_structure", Mock(return_value="{}\n"))
    nothing_may_start(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["bd3d_fs.py", "--log", "none", "--dump-structure", str(out),
                                      str(tmp_path)])
    with pytest.raises(SystemExit, match="--dump-structure: cannot write"):
        bd3d_fs.main()


def link_to(kind: str, target: Path, link: Path) -> None:
    """`link` as the same file as `target`: itself, a symlink or a hard link."""
    try:
        if kind == "symlink":
            link.symlink_to(target)
        elif kind == "hardlink":
            link.hardlink_to(target)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"no {kind} here: {e}")


@pytest.mark.parametrize("kind", ["same", "symlink", "hardlink"])
def test_dump_structure_never_overwrites_the_source(monkeypatch: pytest.MonkeyPatch,
                                                    tmp_path: Path, kind: str) -> None:
    iso = tmp_path / "Tron.iso"
    iso.write_bytes(b"ISO BYTES")
    out = iso if kind == "same" else tmp_path / "out.json"
    link_to(kind, iso, out)
    dump = Mock(return_value="{}\n")
    monkeypatch.setattr(bd3d_fs, "dump_structure", dump)
    with pytest.raises(SystemExit, match="exists already, give the name of a new file"):
        bd3d_fs.write_structure([str(iso)], str(out))
    dump.assert_not_called()                    # refused before the disc is read
    assert iso.read_bytes() == b"ISO BYTES"


def test_dump_structure_keeps_an_existing_file(monkeypatch: pytest.MonkeyPatch,
                                               tmp_path: Path) -> None:
    out = tmp_path / "out.json"
    out.write_text("an older dump")
    monkeypatch.setattr(bd3d_fs, "dump_structure", Mock(return_value="{}\n"))
    with pytest.raises(SystemExit, match="exists already"):
        bd3d_fs.write_structure([str(tmp_path)], str(out))
    assert out.read_text() == "an older dump"


def test_dump_structure_keeps_a_file_created_while_reading(monkeypatch: pytest.MonkeyPatch,
                                                          tmp_path: Path) -> None:
    # it appeared after the first check, while the disc was read: still not ours
    out = tmp_path / "out.json"

    def dump_structure(path: str) -> str:
        out.write_text("someone else's")
        return "{}\n"

    monkeypatch.setattr(bd3d_fs, "dump_structure", dump_structure)
    with pytest.raises(SystemExit, match="exists already"):
        bd3d_fs.write_structure([str(tmp_path)], str(out))
    assert out.read_text() == "someone else's"


def test_dump_structure_removes_its_half_written_file(monkeypatch: pytest.MonkeyPatch,
                                                     tmp_path: Path) -> None:
    out = tmp_path / "out.json"
    real_open = open

    class DiskFull:
        def __init__(self, path: str, mode: str, encoding: str) -> None:
            self.f = real_open(path, mode, encoding=encoding)

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *exc: object) -> None:
            self.f.close()

        def write(self, text: str) -> int:
            self.f.write(text[:len(text) // 2])
            self.f.flush()
            assert out.stat().st_size > 0        # half of it is on disk
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(bd3d_fs, "open", DiskFull, raising=False)
    monkeypatch.setattr(bd3d_fs, "dump_structure", Mock(return_value='{"format": 1}\n'))
    with pytest.raises(SystemExit, match=r"cannot write .*No space left on device"):
        bd3d_fs.write_structure([str(tmp_path)], str(out))
    assert not out.exists()


@pytest.mark.parametrize(("flags", "expected"), [
    ([], False),                    # off unless asked for: every Heavy file is one more copy
    (["--heavy"], True),
    (["--no-heavy"], False),
    (["--heavy", "--no-heavy"], False),     # the last one wins, as for --light
])
def test_heavy_option_is_off_by_default(flags: list[str], expected: bool) -> None:
    assert bd3d_fs.build_parser().parse_args([*flags, "x.mkv"]).heavy is expected


@pytest.mark.parametrize(("flags", "heavy", "light"), [
    ([], False, True),              # omitted: nothing changes
    (["--heavy"], True, True),      # Heavy and Light are independent
    (["--heavy", "--no-light"], True, False),
])
def test_main_forwards_heavy_to_the_library(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                            flags: list[str], heavy: bool, light: bool) -> None:
    drive = tmp_path / "sr0"        # a real path: the runners have no /dev/sr0
    drive.touch()
    run = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(sys, "argv", ["bd3d_fs.py", "--share", "dlna", "--log", "none",
                                      "--loader", "none", *flags, str(drive)])
    monkeypatch.setattr(bd3d_fs.stat, "S_ISBLK", Mock(return_value=True))
    monkeypatch.setattr(bd3d_fs, "pick_encoder", Mock(return_value=("x264", "")))
    monkeypatch.setattr(bd3d_fs, "run", run)
    monkeypatch.setattr(bd3d_fs, "Dlna", Mock())
    bd3d_fs.main()
    lib = run.call_args.args[1]
    assert (lib.heavy, lib.light) == (heavy, light)


def test_options_from_a_file(tmp_path: Path) -> None:
    """The tray starts `spinema @<options file>` (#251): one option per line,
    blank lines and # comments skipped, also usable by hand."""
    options = tmp_path / "options.txt"
    options.write_text("# Spinema options\n--lookup\n\n--audio-lang=ita,eng\n", encoding="utf-8")
    args = bd3d_fs.build_parser().parse_args([f"@{options}", "x.mkv"])
    assert args.lookup is True
    assert args.audio_lang == "ita,eng"
    assert args.sources == ["x.mkv"]


def test_options_file_option_and_value_on_one_line(tmp_path: Path) -> None:
    """`--audio-lang ita,eng`, as typed on a command line, works too."""
    options = tmp_path / "options.txt"
    options.write_text("--audio-lang ita,eng\n--loader  simple\n", encoding="utf-8")
    args = bd3d_fs.build_parser().parse_args([f"@{options}", "x.mkv"])
    assert args.audio_lang == "ita,eng"
    assert args.loader == "simple"


def test_options_file_comment_after_an_option(tmp_path: Path) -> None:
    options = tmp_path / "options.txt"
    options.write_text("--lookup   # names from TheDiscDB\n", encoding="utf-8")
    args = bd3d_fs.build_parser().parse_args([f"@{options}", "x.mkv"])
    assert args.lookup is True
    assert args.sources == ["x.mkv"]


def test_console_quiet_under_the_tray(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Under the tray the console goes to a file that is never rotated: only
    warnings there, the whole log stays in the rotated spinema.log."""
    root = logging.getLogger()
    console = logging.StreamHandler(io.StringIO())
    rotated = logging.handlers.RotatingFileHandler(tmp_path / "x.log")
    # only these: pytest's own capture handlers must keep their level
    monkeypatch.setattr(root, "handlers", [console, rotated])
    try:
        bd3d_fs.quiet_console({"SPINEMA_STOP_ON_EOF": "1"})
        assert console.level == logging.WARNING
        assert rotated.level == logging.NOTSET
        console.setLevel(logging.NOTSET)
        bd3d_fs.quiet_console({})
        assert console.level == logging.NOTSET
    finally:
        rotated.close()


def test_stop_on_end_of_input_without_stdin() -> None:
    """pythonw has no standard input: nothing to watch, no crash."""
    stop = threading.Event()
    assert bd3d_fs.watch_end_of_input(stop, {"SPINEMA_STOP_ON_EOF": "1"},
                                      stream=None, stdin=None) is False


def test_stop_on_end_of_input_sets_stop() -> None:
    """The tray stops its Spinema by closing the pipe on its standard input: the
    same clean stop as Ctrl+C, on Linux and Windows alike (#251)."""
    stop = threading.Event()
    bd3d_fs.stop_on_end_of_input(io.StringIO("ignored line\n"), stop)
    assert stop.is_set()


def test_stop_on_end_of_input_only_when_asked() -> None:
    """In a terminal nobody closes stdin: the watcher starts only for the tray."""
    stop = threading.Event()
    assert bd3d_fs.watch_end_of_input(stop, {}) is False
    assert bd3d_fs.watch_end_of_input(stop, {bd3d_fs.STOP_ON_EOF: "1"},
                                      io.StringIO("")) is True
    assert stop.wait(5)


def test_ready_report_lists_the_discs_languages(tmp_path: Path) -> None:
    """Every audio and subtitle language of the disc's titles, offered or not, in
    disc order and once each: the tray's Options menu lists them (#285)."""
    movie, extra = DiscSource(str(tmp_path / "d")), DiscSource(str(tmp_path / "d"))
    movie.disc_name = "Tron"
    movie.all_audio_langs, extra.all_audio_langs = ["eng", "ita"], ["eng", "hun"]
    movie.subs = [sources.SubTrack(0x1200, "ita"), sources.SubTrack(0x1201, "eng")]
    extra.subs = [sources.SubTrack(0x1200, "hun")]
    report = bd3d_fs.ready_report([movie, extra])
    assert (report.title, report.audio_langs, report.sub_langs) == \
        ("Tron", ("eng", "ita", "hun"), ("ita", "eng", "hun"))
    assert bd3d_fs.ready_report([]) == DriveReport("ready")


class FakeEvents:
    """A source of drive events (#294): wait() returns at once, and the watcher
    is stopped after as many waits as the test wants."""
    gone_after = 1

    def __init__(self, stop: threading.Event, waits: int) -> None:
        self.stop, self.left, self.closed = stop, waits, False
        self.timeouts: list[float | None] = []

    def wait(self, timeout: float | None = None) -> None:
        self.timeouts.append(timeout)
        self.left -= 1
        if self.left <= 0:
            self.stop.set()

    def close(self) -> None:
        self.closed = True


def test_watch_drive_waits_for_events_and_one_no_disc_is_an_eject(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """With events there is no timer: wait() is what the watcher sleeps in, an
    answer of "no disc" is believed at once (the OS said so), the disc is opened
    at the path disc_path() names, and the events are closed at the end."""
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    statuses = iter([DriveStatus.DISC, DriveStatus.DISC, DriveStatus.EMPTY, DriveStatus.EMPTY])
    opened: list[str] = []
    events: list[str] = []
    stop = threading.Event()
    fake = FakeEvents(stop, waits=4)

    class Lib:
        def add(self, source: Source) -> list[FileEntry]:
            events.append("add")
            return []

        def remove(self, entries: Sequence[FileEntry]) -> None:
            events.append("remove")

    def open_disc(path: str, langs: list[str] | None, *,
                  lookup_enabled: bool = False) -> list[Source]:
        opened.append(path)
        return [DiscSource(str(tmp_path / "d"))]

    def status(device: str) -> DriveStatus:
        return next(statuses)

    def disc_path(device: str) -> str:
        return "/dev/disk3"

    def drive_events(device: str, stop: threading.Event) -> FakeEvents:
        return fake

    monkeypatch.setattr(bd3d_fs, "drive_status", status)
    monkeypatch.setattr(bd3d_fs, "open_disc", open_disc)
    monkeypatch.setattr(bd3d_fs, "disc_path", disc_path)
    monkeypatch.setattr(bd3d_fs, "drive_events", drive_events)
    bd3d_fs.watch_drive("DRIVE", Lib(), None, False, StatusFile(tmp_path / "s.json"), stop)
    assert events == ["add", "remove"]            # the second EMPTY finds nothing to remove
    assert opened == ["/dev/disk3"]
    assert fake.left == 0 and fake.closed


def test_watch_drive_retries_a_failed_disc_with_events_too(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """With events nothing wakes the watcher while a disc that failed to open
    stays in: the wait must carry the time of the next attempt, or it never comes."""
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    stop = threading.Event()
    fake = FakeEvents(stop, waits=3)
    attempts = iter([OSError("not ready"), None])
    events: list[str] = []
    paths: list[str] = []

    class Lib:
        def add(self, source: Source) -> list[FileEntry]:
            events.append("add")
            return []

        def remove(self, entries: Sequence[FileEntry]) -> None:
            events.append("remove")

    def open_disc(path: str, langs: list[str] | None, *,
                  lookup_enabled: bool = False) -> list[Source]:
        item = next(attempts)
        if item is not None:
            raise item
        return [DiscSource(str(tmp_path / "d"))]

    def disc_path(device: str) -> str:
        paths.append(device)
        return "/dev/disk3"

    def status(device: str) -> DriveStatus:
        return DriveStatus.DISC

    def drive_events(device: str, s: threading.Event) -> FakeEvents:
        return fake

    clock = iter([100.0, 100.0, 130.0, 131.0, 131.0, 131.0])
    monkeypatch.setattr(bd3d_fs.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(bd3d_fs, "RETRY_AFTER", 30)
    monkeypatch.setattr(bd3d_fs, "drive_status", status)
    monkeypatch.setattr(bd3d_fs, "open_disc", open_disc)
    monkeypatch.setattr(bd3d_fs, "disc_path", disc_path)
    monkeypatch.setattr(bd3d_fs, "drive_events", drive_events)
    bd3d_fs.watch_drive("DRIVE", Lib(), None, False, StatusFile(tmp_path / "s.json"), stop)
    assert events == ["add"]                       # the retry happened and opened it
    assert fake.timeouts[0] == pytest.approx(30.0)  # waiting for the retry, not forever
    assert fake.timeouts[1] is None                 # loaded: only events wake it now
    assert paths.count("DRIVE") == 2                # the path is asked once per attempt


def test_watch_drive_asks_a_busy_drive_again_with_events(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#292: with events no timer looks at the drive, and no event says when a
    disc that was just put in has spun up: at the event the drive answers "not
    ready" (#282). The wait that follows must be short, or the disc never
    appears."""
    statuses = iter([DriveStatus.UNKNOWN, DriveStatus.UNKNOWN, DriveStatus.DISC,
                     DriveStatus.EMPTY])
    stop = threading.Event()
    fake = FakeEvents(stop, waits=4)
    events: list[str] = []

    class Lib:
        def add(self, source: Source) -> list[FileEntry]:
            events.append("add")
            return []

        def remove(self, entries: Sequence[FileEntry]) -> None:
            events.append("remove")

    def status(device: str) -> DriveStatus:
        return next(statuses)

    def open_disc(path: str, langs: list[str] | None, *,
                  lookup_enabled: bool = False) -> list[Source]:
        return [DiscSource(str(tmp_path / "d"))]

    def drive_events(device: str, s: threading.Event) -> FakeEvents:
        return fake

    monkeypatch.setattr(bd3d_fs, "drive_status", status)
    monkeypatch.setattr(bd3d_fs, "open_disc", open_disc)
    monkeypatch.setattr(bd3d_fs, "drive_events", drive_events)
    bd3d_fs.watch_drive("DRIVE", Lib(), None, False, StatusFile(tmp_path / "s.json"), stop)
    assert events == ["add", "remove"]
    assert fake.timeouts == [osplatform.POLL_SECONDS, osplatform.POLL_SECONDS, None, None]


def test_watch_drive_sees_a_quick_swap_with_events(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#282 with events: the disc going wakes the watcher (the tray is open: one
    answer of "no disc" is the eject), the new one wakes it again while the
    drive still answers "not ready"; a short wait later the new disc is opened."""
    statuses = iter([DriveStatus.DISC, DriveStatus.EMPTY, DriveStatus.UNKNOWN,
                     DriveStatus.UNKNOWN, DriveStatus.DISC, DriveStatus.DISC])
    stop = threading.Event()
    fake = FakeEvents(stop, waits=6)
    discs = iter(["Mad Max", "The Dark Knight Rises"])
    events: list[str] = []

    class Lib:
        def add(self, source: Source) -> list[FileEntry]:
            return []

        def remove(self, entries: Sequence[FileEntry]) -> None:
            events.append("remove")

    def open_disc(path: str, langs: list[str] | None, *,
                  lookup_enabled: bool = False) -> list[Source]:
        movie = DiscSource(str(tmp_path / "d"))
        movie.disc_name = next(discs)
        events.append(f"open {movie.disc_name}")
        return [movie]

    def status(device: str) -> DriveStatus:
        return next(statuses)

    def drive_events(device: str, s: threading.Event) -> FakeEvents:
        return fake

    monkeypatch.setattr(bd3d_fs, "drive_status", status)
    monkeypatch.setattr(bd3d_fs, "open_disc", open_disc)
    monkeypatch.setattr(bd3d_fs, "drive_events", drive_events)
    bd3d_fs.watch_drive("DRIVE", Lib(), None, False, StatusFile(tmp_path / "s.json"), stop)
    assert events == ["open Mad Max", "remove", "open The Dark Knight Rises"]
    assert fake.timeouts == [None, None, osplatform.POLL_SECONDS, osplatform.POLL_SECONDS,
                             None, None]
