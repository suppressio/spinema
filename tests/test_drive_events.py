"""osplatform.py: drive changes from events (#294) instead of asking the drive
every few seconds. The macOS side is exercised here on any host: DiskArbitration
is replaced by calls to the tracker the real callbacks feed, with descriptions
shaped like the ones DiskArbitration gave on macOS 14 for a USB optical drive
(recorded in docs/RESEARCH.md, "macOS drive events: DiskArbitration")."""
import subprocess
import threading
import time
from typing import Any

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
    """Linux and Windows keep asking every 3 s until their own events exist, and
    keep needing two "no disc" answers in a row."""
    monkeypatch.setattr(osplatform, "MACOS", False)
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
