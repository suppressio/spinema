"""osplatform.py: drive changes from events (#294) instead of asking the drive
every few seconds. Both event sources are exercised here on any host. macOS:
DiskArbitration is replaced by calls to the tracker the real callbacks feed,
with descriptions shaped like the ones DiskArbitration gave on macOS 14 for a
USB optical drive (recorded in docs/RESEARCH.md, "macOS drive events:
DiskArbitration"). Linux (#292): calls to udev's tracker, and, for the thread
that reads the real monitor, a libudev whose monitor is a socket pair."""
import logging
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

import osplatform
from osplatform import DriveStatus

DRIVE = ("IOService:/AppleACPIPlatformExpert/PCI0/AppleACPIPCI/S30@6/S30@06000000/"
         "AppleUSB30XHCIPort@06300000/QEMU USB HARDDRIVE@06300000/IOUSBHostInterface@0/"
         "IOUSBMassStorageInterfaceNub/IOUSBMassStorageDriverNub/IOUSBMassStorageDriver/"
         "IOSCSILogicalUnitNub@0/IOSCSIPeripheralDeviceType05/IODVDServices")
OTHER_DRIVE = DRIVE.replace("S30@6", "S31@7")


def disc(name: str = "disk3", drive: str = DRIVE, kind: str = "IOCDMedia",
         whole: bool = True) -> dict[str, Any]:
    """What DiskArbitration describes for a disc: the keys Spinema reads."""
    return {"DAMediaBSDName": name, "DAMediaKind": kind, "DAMediaWhole": whole,
            "DADevicePath": drive}


def test_a_disc_appears_and_goes() -> None:
    tracker = osplatform._OpticalDisks()
    assert tracker.disc(DRIVE) is None
    tracker.appeared(disc())
    assert tracker.disc(DRIVE) == "disk3"
    tracker.disappeared(disc())
    assert tracker.disc(DRIVE) is None


@pytest.mark.parametrize("kind", ["IOCDMedia", "IODVDMedia", "IOBDMedia"])
def test_every_optical_kind_counts(kind: str) -> None:
    tracker = osplatform._OpticalDisks()
    tracker.appeared(disc(kind=kind))
    assert tracker.disc(DRIVE) == "disk3"


@pytest.mark.parametrize("description", [
    disc(kind="IOMedia"),                      # a hard disk or a USB stick
    disc(name="disk3s1", whole=False),         # a partition of the disc
    {"DAVolumeKind": "autofs", "DAVolumeMountable": True},   # a volume without a disk
    disc(drive=""),                            # no drive known
])
def test_what_is_not_a_whole_optical_disc_is_ignored(description: dict[str, Any]) -> None:
    tracker = osplatform._OpticalDisks()
    woken = threading.Event()
    tracker.subscribe(DRIVE, woken)
    tracker.appeared(description)
    assert tracker.disc(DRIVE) is None
    assert not woken.is_set()


def test_two_drives_are_told_apart() -> None:
    tracker = osplatform._OpticalDisks()
    tracker.appeared(disc("disk3", DRIVE))
    tracker.appeared(disc("disk4", OTHER_DRIVE, "IOBDMedia"))
    assert (tracker.disc(DRIVE), tracker.disc(OTHER_DRIVE)) == ("disk3", "disk4")
    tracker.disappeared(disc("disk3", DRIVE))
    assert (tracker.disc(DRIVE), tracker.disc(OTHER_DRIVE)) == (None, "disk4")


def test_a_swap_changes_the_generation_even_with_no_gone_in_between() -> None:
    tracker = osplatform._OpticalDisks()
    assert tracker.generation(DRIVE) is None          # no disc: nothing to count
    tracker.appeared(disc("disk3"))
    first = tracker.generation(DRIVE)
    tracker.appeared(disc("disk3"))                    # another disc, same node
    assert first is not None and tracker.generation(DRIVE) != first
    tracker.disappeared(disc("disk3"))
    assert tracker.generation(DRIVE) is None


def test_subscribers_wake_only_for_their_drive() -> None:
    tracker = osplatform._OpticalDisks()
    mine, theirs = threading.Event(), threading.Event()
    tracker.subscribe(DRIVE, mine)
    tracker.subscribe(OTHER_DRIVE, theirs)
    tracker.appeared(disc("disk3", DRIVE))
    assert mine.is_set() and not theirs.is_set()
    mine.clear()
    tracker.disappeared(disc("disk3", DRIVE))
    assert mine.is_set() and not theirs.is_set()
    mine.clear()
    tracker.unsubscribe(DRIVE, mine)
    tracker.appeared(disc("disk3", DRIVE))
    assert not mine.is_set()


@pytest.fixture
def mac(monkeypatch: pytest.MonkeyPatch) -> osplatform._OpticalDisks:
    """The macOS branches, with a tracker nobody feeds but the test."""
    tracker = osplatform._OpticalDisks()
    monkeypatch.setattr(osplatform, "MACOS", True)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform, "LINUX", False)
    monkeypatch.setattr(osplatform, "_optical_disks", lambda: tracker)
    monkeypatch.setattr(osplatform, "_io_kit_drives", lambda: [DRIVE])
    return tracker


def test_macos_drive_status(mac: osplatform._OpticalDisks) -> None:
    assert osplatform.drive_status(DRIVE) == DriveStatus.EMPTY      # a drive, no disc
    mac.appeared(disc())
    assert osplatform.drive_status(DRIVE) == DriveStatus.DISC
    mac.disappeared(disc())
    assert osplatform.drive_status(DRIVE) == DriveStatus.EMPTY
    assert osplatform.drive_status(OTHER_DRIVE) == DriveStatus.UNKNOWN   # no such drive


def test_macos_a_disk_node_names_the_drive_it_is_in(mac: osplatform._OpticalDisks) -> None:
    """A user may give /dev/diskN: it is the drive that holds that disc now."""
    mac.appeared(disc("disk3"))
    assert osplatform.drive_status("/dev/disk3") == DriveStatus.DISC
    mac.disappeared(disc("disk3"))
    assert osplatform.drive_status("/dev/disk3") == DriveStatus.EMPTY    # gone, not unknown
    assert osplatform.disc_path("/dev/disk3") == "/dev/disk3"


def test_macos_events_for_a_disk_node(mac: osplatform._OpticalDisks) -> None:
    stop = threading.Event()
    events = osplatform.drive_events("/dev/disk3", stop)
    events.wait()
    woken = threading.Event()
    threading.Thread(target=lambda: (events.wait(), woken.set()), daemon=True).start()
    mac.appeared(disc("disk4", OTHER_DRIVE))
    assert not woken.wait(0.3)                    # another disc
    mac.appeared(disc("disk3"))
    assert woken.wait(5)
    stop.set()
    events.close()


def test_macos_list_drives_has_the_empty_ones_too(mac: osplatform._OpticalDisks) -> None:
    assert osplatform.list_drives() == [DRIVE]


def test_macos_media_generation(mac: osplatform._OpticalDisks) -> None:
    assert osplatform.media_generation(DRIVE) is None
    mac.appeared(disc())
    first = osplatform.media_generation(DRIVE)
    mac.appeared(disc())
    assert first is not None and osplatform.media_generation(DRIVE) != first


def test_macos_disc_path_is_the_node_of_the_disc_in(mac: osplatform._OpticalDisks) -> None:
    assert osplatform.disc_path(DRIVE) == DRIVE       # no disc: nothing better to say
    mac.appeared(disc("disk3"))
    assert osplatform.disc_path(DRIVE) == "/dev/disk3"


def test_disc_path_elsewhere_is_the_device(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)
    assert osplatform.disc_path("/dev/sr0") == "/dev/sr0"
    assert osplatform.disc_path("D:") == "D:"


def test_macos_eject_asks_diskutil(mac: osplatform._OpticalDisks,
                                   monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(osplatform.subprocess, "run", run)
    assert osplatform.eject(DRIVE) is False and calls == []      # no disc in: nothing to do
    mac.appeared(disc("disk3"))
    assert osplatform.eject(DRIVE) is True
    assert calls == [["diskutil", "eject", "/dev/disk3"]]


def test_macos_eject_that_fails_is_false(mac: osplatform._OpticalDisks,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    def run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 1, "", "busy")

    monkeypatch.setattr(osplatform.subprocess, "run", run)
    mac.appeared(disc("disk3"))
    assert osplatform.eject(DRIVE) is False


# ---- the wait for a change ------------------------------------------------------


class RecordingStop:
    """An Event stand-in that records how long the watcher was told to wait."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    def wait(self, timeout: float | None = None) -> bool:
        assert timeout is not None
        self.waits.append(timeout)
        return False


def test_without_events_the_wait_is_the_old_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows keeps asking every 3 s until its own events exist (#293), and so
    does Linux where none can come: both need two "no disc" answers in a row.
    The flags are pinned: on a host with a drive and udev the Linux branch of
    drive_events() would ask that host's kernel and daemon."""
    monkeypatch.setattr(osplatform, "MACOS", False)
    monkeypatch.setattr(osplatform, "LINUX", False)
    stop = RecordingStop()
    events = osplatform.drive_events("/dev/sr0", stop)  # pyright: ignore[reportArgumentType]
    events.wait()
    events.wait(30.0)                      # a retry due in 30 s: the 3 s timer looks anyway
    events.close()
    assert stop.waits == [osplatform.POLL_SECONDS] * 2
    assert osplatform.POLL_SECONDS == 3
    assert events.gone_after == 2


def test_macos_events_wake_the_wait_and_need_one_answer(mac: osplatform._OpticalDisks) -> None:
    stop = threading.Event()
    events = osplatform.drive_events(DRIVE, stop)
    assert events.gone_after == 1                      # an event is the OS saying so
    events.wait()                                      # the first pass runs at once
    woken = threading.Event()
    threading.Thread(target=lambda: (events.wait(), woken.set()), daemon=True).start()
    assert not woken.wait(0.2)                         # nothing happened: still waiting
    mac.appeared(disc())
    assert woken.wait(5)
    stop.set()
    events.close()


def test_macos_stop_ends_the_wait(mac: osplatform._OpticalDisks) -> None:
    stop = threading.Event()
    events = osplatform.drive_events(DRIVE, stop)
    events.wait()
    ended = threading.Event()
    threading.Thread(target=lambda: (events.wait(), ended.set()), daemon=True).start()
    assert not ended.wait(0.2)
    stop.set()
    assert ended.wait(5)
    events.close()


def test_macos_events_of_another_drive_do_not_wake_it(mac: osplatform._OpticalDisks) -> None:
    stop = threading.Event()
    events = osplatform.drive_events(DRIVE, stop)
    events.wait()
    woken = threading.Event()
    threading.Thread(target=lambda: (events.wait(), woken.set()), daemon=True).start()
    mac.appeared(disc("disk4", OTHER_DRIVE))
    assert not woken.wait(0.3)
    stop.set()
    assert woken.wait(5)
    events.close()


def test_closing_the_events_stops_listening(mac: osplatform._OpticalDisks) -> None:
    events = osplatform.drive_events(DRIVE, threading.Event())
    events.close()
    mac.appeared(disc())
    assert mac.subscribers() == 0


def test_a_late_disappeared_does_not_remove_the_disc_that_replaced_it() -> None:
    """A swap whose events arrive the other way round: the new disc must stay."""
    tracker = osplatform._OpticalDisks()
    woken = threading.Event()
    tracker.subscribe(DRIVE, woken)
    tracker.appeared(disc("disk3"))
    tracker.appeared(disc("disk4"))
    woken.clear()
    tracker.disappeared(disc("disk3"))
    assert tracker.disc(DRIVE) == "disk4"
    assert tracker.generation(DRIVE) is not None
    assert woken.is_set()                 # the watcher looks again, and finds the disc


def test_a_raw_node_is_woken_too() -> None:
    tracker = osplatform._OpticalDisks()
    woken = threading.Event()
    tracker.subscribe("/dev/rdisk3", woken)
    tracker.appeared(disc("disk3"))
    assert woken.is_set()


def test_macos_a_drive_that_held_a_disc_is_empty_not_unknown_once_unplugged(
        mac: osplatform._OpticalDisks, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unplugged with a disc in: DiskArbitration says the disc is gone, and IOKit
    no longer lists the drive. The watcher must still see an eject."""
    mac.appeared(disc())
    def nothing() -> list[str]:
        return []

    monkeypatch.setattr(osplatform, "_io_kit_drives", nothing)
    mac.disappeared(disc())
    assert osplatform.drive_status(DRIVE) == DriveStatus.EMPTY


def test_macos_a_failed_start_is_not_retried_by_every_call(
        monkeypatch: pytest.MonkeyPatch) -> None:
    starts: list[int] = []

    def start(tracker: osplatform._OpticalDisks) -> None:
        starts.append(1)
        raise OSError("no DiskArbitration")

    monkeypatch.setattr(osplatform, "_optical", None)
    monkeypatch.setattr(osplatform, "_optical_error", None)
    monkeypatch.setattr(osplatform, "_start_disk_arbitration", start)
    for _ in range(3):
        with pytest.raises(OSError, match="no DiskArbitration"):
            osplatform._optical_disks()
    assert starts == [1]


def test_macos_the_wait_can_have_a_timeout(mac: osplatform._OpticalDisks) -> None:
    stop = threading.Event()
    events = osplatform.drive_events(DRIVE, stop)
    events.wait()
    started = time.monotonic()
    events.wait(0.2)                      # nothing happens: it comes back by itself
    assert 0.15 < time.monotonic() - started < 3
    stop.set()
    events.close()


# ---- Linux: udev (#292) ----------------------------------------------------------

SR0, SR1 = "/dev/sr0", "/dev/sr1"


class Ufunc:
    """A libudev function as ctypes shows it: called, and told restype and argtypes."""

    def __init__(self, result: Callable[..., object]) -> None:
        self.result = result
        self.calls: list[tuple[object, ...]] = []
        self.restype: object = None
        self.argtypes: object = None

    def __call__(self, *args: object) -> object:
        self.calls.append(args)
        return self.result(*args)


class FakeDevice:
    """A udev device as its reader thread reads it."""

    def __init__(self, action: str, devnode: str) -> None:
        self.action, self.devnode = action.encode(), devnode.encode()


class FakeUdev:
    """libudev as its reader thread uses it, on any host: the monitor's fd is
    one end of a socket pair, non-blocking as the real one, and a line written
    to the other ("change /dev/sr0") is an event for that device node."""

    def __init__(self, control: Path) -> None:
        self.control, self.monitor = control, True
        self.loaded: list[str] = []
        self._read, self._write = socket.socketpair()   # sockets: select() takes them everywhere
        self.lib = SimpleNamespace(
            udev_new=Ufunc(self.udev_new),
            udev_monitor_new_from_netlink=Ufunc(self.new_monitor),
            udev_monitor_filter_add_match_subsystem_devtype=Ufunc(self.filter),
            udev_monitor_enable_receiving=Ufunc(self.enable_receiving),
            udev_monitor_get_fd=Ufunc(self.get_fd),
            udev_monitor_receive_device=Ufunc(self.receive),
            udev_device_get_devnode=Ufunc(self.devnode),
            udev_device_get_action=Ufunc(self.action),
            udev_device_unref=Ufunc(self.unref),
        )

    def udev_new(self) -> int:
        return 1

    def new_monitor(self, udev: int, source: bytes) -> int | None:
        return 2 if self.monitor else None

    def filter(self, monitor: int, subsystem: bytes, devtype: bytes | None) -> int:
        return 0

    def enable_receiving(self, monitor: int) -> int:
        return 0

    def get_fd(self, monitor: int) -> int:
        return self._read.fileno()

    def devnode(self, device: FakeDevice) -> bytes:
        return device.devnode

    def action(self, device: FakeDevice) -> bytes:
        return device.action

    def unref(self, _device: FakeDevice) -> None:
        pass

    def load(self, name: str, **_options: object) -> SimpleNamespace:
        self.loaded.append(name)
        return self.lib

    def receive(self, _monitor: int) -> FakeDevice:
        line = bytearray()
        while not line.endswith(b"\n"):
            piece = self._read.recv(4096)
            if not piece:                  # the writer is gone: a netlink socket never
                threading.Event().wait()   # ends, and neither does this read
            line += piece
        action, devnode = bytes(line).decode().split()
        return FakeDevice(action, devnode)

    def emit(self, action: str, devnode: str) -> None:
        self._write.sendall(f"{action} {devnode}\n".encode())


def polls(device: str) -> int:
    """The kernel's check of the drive: every 2 s, as on a system with udev."""
    return 2000


def never_polls(device: str) -> int:
    return 0


def on_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "LINUX", True)
    monkeypatch.setattr(osplatform, "MACOS", False)
    monkeypatch.setattr(osplatform, "WINDOWS", False)


def waiting(events: osplatform.DriveEvents) -> threading.Event:
    """Set once a thread comes back from events.wait()."""
    woken = threading.Event()
    threading.Thread(target=lambda: (events.wait(), woken.set()), daemon=True).start()
    return woken


@pytest.fixture
def linux(monkeypatch: pytest.MonkeyPatch) -> osplatform._UdevEvents:
    """The Linux branches, with a tracker nobody feeds but the test, on a
    machine whose kernel checks the drive by itself."""
    tracker = osplatform._UdevEvents()
    on_linux(monkeypatch)
    monkeypatch.setattr(osplatform, "_udev_events", lambda: tracker)
    monkeypatch.setattr(osplatform, "_media_poll_msecs", polls)
    return tracker


@pytest.fixture
def linux_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeUdev:
    """drive_events() as on a Linux machine with udev: the daemon's socket is
    there, the kernel checks the drive, and libudev is a fake whose monitor
    is a pipe."""
    control = tmp_path / "control"
    control.touch()
    udev = FakeUdev(control)
    on_linux(monkeypatch)
    monkeypatch.setattr(osplatform, "_udev", None)
    monkeypatch.setattr(osplatform, "_udev_error", None)
    monkeypatch.setattr(osplatform, "_UDEV_CONTROL", control)
    monkeypatch.setattr(osplatform, "_media_poll_msecs", polls)
    monkeypatch.setattr(osplatform.ctypes, "CDLL", udev.load)
    return udev


def test_linux_events_wake_the_wait_and_need_one_answer(
        linux: osplatform._UdevEvents) -> None:
    """A "change" for the drive wakes its watcher, one for another drive does
    not, and one answer of "no disc" is believed: the OS said so."""
    stop = threading.Event()
    events = osplatform.drive_events(SR0, stop)
    assert isinstance(events, osplatform._LinuxEvents)
    assert events.gone_after == 1
    events.wait()                                      # the first pass runs at once
    woken = waiting(events)
    assert not woken.wait(0.2)                         # nothing happened: still waiting
    linux.changed(SR1)                                 # another drive
    assert not woken.wait(0.3)
    linux.changed(SR0)
    assert woken.wait(5)
    stop.set()
    events.close()


def test_linux_stop_ends_the_wait(linux: osplatform._UdevEvents) -> None:
    stop = threading.Event()
    events = osplatform.drive_events(SR0, stop)
    events.wait()
    ended = waiting(events)
    assert not ended.wait(0.2)
    stop.set()
    assert ended.wait(5)
    events.close()


def test_linux_the_drive_may_be_given_by_one_of_its_symlinks(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """/dev/cdrom is what the user may type: it is /dev/sr0 that udev names,
    so the two are resolved before they are compared."""
    links = {"/dev/cdrom": SR0}
    def cdrom_is_sr0(path: str) -> str:
        return links.get(path, path)

    tracker = osplatform._UdevEvents(realpath=cdrom_is_sr0)
    on_linux(monkeypatch)
    monkeypatch.setattr(osplatform, "_udev_events", lambda: tracker)
    monkeypatch.setattr(osplatform, "_media_poll_msecs", polls)
    stop = threading.Event()
    events = osplatform.drive_events("/dev/cdrom", stop)
    events.wait()
    woken = waiting(events)
    tracker.changed(SR0)
    assert woken.wait(5)
    stop.set()
    events.close()


def test_linux_closing_the_events_stops_listening(linux: osplatform._UdevEvents) -> None:
    events = osplatform.drive_events(SR0, threading.Event())
    events.close()
    linux.changed(SR0)
    assert linux.subscribers() == 0


def test_linux_the_wait_can_have_a_timeout(linux: osplatform._UdevEvents) -> None:
    stop = threading.Event()
    events = osplatform.drive_events(SR0, stop)
    events.wait()
    started = time.monotonic()
    events.wait(0.2)                      # nothing happens: it comes back by itself
    assert 0.15 < time.monotonic() - started < 3
    stop.set()
    events.close()


def test_linux_a_monitor_that_dies_falls_back_to_the_timer(
        linux: osplatform._UdevEvents, monkeypatch: pytest.MonkeyPatch) -> None:
    """The udev reader thread dies after the start (an error from libudev): the
    watcher is woken and from then on asks the drive every POLL_SECONDS, two
    "no disc" answers making an eject, as without events: it never waits
    forever for an event that cannot come."""
    monkeypatch.setattr(osplatform, "POLL_SECONDS", 0.2)
    stop = threading.Event()
    events = osplatform.drive_events(SR0, stop)
    events.wait()                                      # the first pass runs at once
    woken = waiting(events)
    linux.failed(OSError("udev_monitor_receive_device: Bad file descriptor"))
    assert woken.wait(2)                               # woken by the failure itself
    started = time.monotonic()
    events.wait()                                      # no event any more: the timer
    assert 0.15 < time.monotonic() - started < 3
    assert events.gone_after == 2
    stop.set()
    events.close()


def test_udev_events_are_read_in_a_thread_and_reach_their_drive(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The reader thread with the calls it makes to libudev, over a pipe:
    _start_udev() returns once the monitor receives, and each event wakes only
    the waiter of its device node."""
    udev = FakeUdev(tmp_path / "control")
    udev.control.touch()
    monkeypatch.setattr(osplatform, "_UDEV_CONTROL", udev.control)
    monkeypatch.setattr(osplatform.ctypes, "CDLL", udev.load)
    tracker = osplatform._UdevEvents()
    osplatform._start_udev(tracker)                     # comes back: the monitor receives
    assert udev.loaded == ["libudev.so.1"]
    lib = udev.lib
    assert lib.udev_new.calls == [()]
    # the "udev" source: what udevd sends on once it has processed each event
    assert lib.udev_monitor_new_from_netlink.calls == [(1, b"udev")]
    assert lib.udev_monitor_filter_add_match_subsystem_devtype.calls == [(2, b"block", None)]
    assert lib.udev_monitor_enable_receiving.calls == [(2,)]          # before anything is read
    mine, theirs = threading.Event(), threading.Event()
    tracker.subscribe(SR0, mine)
    tracker.subscribe(SR1, theirs)
    udev.emit("change", SR0)
    assert mine.wait(5) and not theirs.is_set()
    udev.emit("remove", SR1)
    assert theirs.wait(5)


def no_libudev(udev: FakeUdev, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(
        osplatform.ctypes, "CDLL",
        Mock(side_effect=OSError("libudev.so.1: cannot open shared object file")))
    return "cannot watch the drives (udev): libudev.so.1: cannot open shared object file"


def no_monitor(udev: FakeUdev, monkeypatch: pytest.MonkeyPatch) -> str:
    udev.monitor = False
    return "cannot watch the drives (udev): cannot create the udev monitor"


def no_daemon(udev: FakeUdev, monkeypatch: pytest.MonkeyPatch) -> str:
    udev.control.unlink()
    return f"no udev daemon here (no {udev.control}: a container?)"


def no_kernel_check(udev: FakeUdev, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(osplatform, "_media_poll_msecs", never_polls)
    return f"the kernel does not check {SR0} for a disc by itself"


@pytest.mark.parametrize("break_it", [no_libudev, no_monitor, no_daemon, no_kernel_check],
                         ids=["no libudev", "no monitor", "no daemon (a container)",
                              "no kernel check"])
def test_linux_where_no_event_would_come_the_timer_stays(
        linux_host: FakeUdev, monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        break_it: Callable[[FakeUdev, pytest.MonkeyPatch], str]) -> None:
    """Each reason is in the log, on one line, and the drive is asked every 3 s
    as before #292: an insert must never go unseen."""
    cause = break_it(linux_host, monkeypatch)
    with caplog.at_level(logging.INFO, logger=osplatform.log.name):
        events = osplatform.drive_events(SR0, threading.Event())
    assert isinstance(events, osplatform._PollEvents) and events.gone_after == 2
    assert [r.getMessage() for r in caplog.records if r.name == osplatform.log.name] == [
        f"{SR0}: no drive events ({cause}): asking the drive every 3 s"]


def test_linux_a_failed_start_is_not_retried_by_every_call(
        linux_host: FakeUdev, monkeypatch: pytest.MonkeyPatch) -> None:
    starts: list[int] = []

    def start(tracker: osplatform._UdevEvents) -> None:
        starts.append(1)
        raise OSError("cannot bind the netlink socket")

    monkeypatch.setattr(osplatform, "_start_udev", start)
    for _ in range(3):
        assert isinstance(osplatform.drive_events(SR0, threading.Event()),
                          osplatform._PollEvents)
    assert starts == [1]
