"""
osplatform.py — the handful of calls that differ by operating system: whether a
disc is in a drive, which drives to look at by default, how to load a shared
library, where temporary files, the program's log and the FUSE mount go by
default, how FUSE differs (libfuse3 or WinFsp), and the stdout a pipeline stage
writes to (stage_output). Linux, macOS and Windows are implemented; a further
port adds branches here instead of touching every module that assumes one
platform today.

Named osplatform, not platform: the standard library already has a `platform`
module (imported by mfusepy), and a module of ours with that
name would shadow it for anything importing from src/.
"""
from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import errno
import glob
import logging
import os
import platform
import re
import select
import socket
import stat
import string
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from ctypes import wintypes
from enum import Enum, auto
from pathlib import Path
from typing import Any, BinaryIO, Protocol, cast

log = logging.getLogger("bd3d_fs")

LINUX = sys.platform == "linux"
MACOS = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"
# VideoToolbox has a constant bitrate mode only on Apple Silicon (#99). A Python
# run under Rosetta reports x86_64 and so gets the Intel arguments: still valid
APPLE_SILICON = MACOS and platform.machine() == "arm64"

# fcntl is POSIX only: importing it unconditionally would crash this module (and
# everything that imports it, down to bd3d_fs.py) on Windows before drive_status()
# below even gets a chance to say "not Linux" (#10 gives Windows its own drive check)
if sys.platform != "win32":
    import fcntl

# ctypes.WinDLL only exists on Windows: guarded the same way as fcntl above, so this
# module still imports on Linux/macOS. kernel32 is the one indirection point the
# Windows-specific functions below call through, so tests can replace it with a
# fake regardless of the host OS (the same trick test_osplatform.py uses on fcntl).
if sys.platform == "win32":
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                      wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                      wintypes.HANDLE)
    kernel32.DeviceIoControl.restype = wintypes.BOOL
    kernel32.DeviceIoControl.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID,
                                          wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                          ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.GetDriveTypeW.restype = wintypes.UINT
    kernel32.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
    kernel32.GetVolumeInformationW.restype = wintypes.BOOL
    kernel32.GetVolumeInformationW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
                                                ctypes.POINTER(wintypes.DWORD),
                                                ctypes.POINTER(wintypes.DWORD),
                                                ctypes.POINTER(wintypes.DWORD),
                                                wintypes.LPWSTR, wintypes.DWORD)
else:
    kernel32 = None


class DriveStatus(Enum):
    EMPTY = auto()        # no disc, or the tray is open
    DISC = auto()         # a disc is in and ready
    UNKNOWN = auto()      # the drive is busy, or the call failed: not an eject


_CDROM_DRIVE_STATUS = 0x5326
_CDS_NO_DISC, _CDS_TRAY_OPEN, _CDS_DISC_OK = 1, 2, 4

# IOCTL_STORAGE_CHECK_VERIFY: CTL_CODE(FILE_DEVICE_MASS_STORAGE=0x2d, 0x200,
# METHOD_BUFFERED, FILE_READ_ACCESS) from winioctl.h, the Windows analog of the
# CDROM_DRIVE_STATUS ioctl above: asks the drive for media presence without
# reading it. GENERIC_READ/FILE_SHARE_*/OPEN_EXISTING are the usual CreateFile
# constants for opening a volume device by drive letter ("\\.\D:").
_GENERIC_READ = 0x80000000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x80
_INVALID_HANDLE_VALUE = -1


def _no_handle(handle: int | None) -> bool:
    """CreateFileW failed: ctypes gives NULL as None and INVALID_HANDLE_VALUE as
    an unsigned number (2**64 - 1 on 64-bit Python), -1 only from tests."""
    return handle is None or handle == 0 or handle in (-1, 2**32 - 1, 2**64 - 1)
_IOCTL_STORAGE_CHECK_VERIFY = 0x002D4800
_ERROR_NOT_READY = 21
_DRIVE_CDROM = 5


def _drive_status_windows(device: str) -> DriveStatus:
    k = cast(ctypes.CDLL, kernel32)
    handle = k.CreateFileW(f"\\\\.\\{device}", _GENERIC_READ,
                            _FILE_SHARE_READ | _FILE_SHARE_WRITE, None,
                            _OPEN_EXISTING, _FILE_ATTRIBUTE_NORMAL, None)
    if _no_handle(handle):
        return DriveStatus.UNKNOWN
    try:
        returned = wintypes.DWORD()
        ok = k.DeviceIoControl(handle, _IOCTL_STORAGE_CHECK_VERIFY, None, 0,
                                None, 0, ctypes.byref(returned), None)
    finally:
        k.CloseHandle(handle)
    if ok:
        return DriveStatus.DISC
    return DriveStatus.EMPTY if k.GetLastError() == _ERROR_NOT_READY else DriveStatus.UNKNOWN


def _drive_status_linux(device: str) -> DriveStatus:
    # spelled as sys.platform, not WINDOWS: pyright narrows only on sys.platform, and
    # without it the Windows type check flags fcntl and os.O_NONBLOCK below
    if sys.platform == "win32":
        return DriveStatus.UNKNOWN
    try:
        fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return DriveStatus.UNKNOWN
    try:
        status = fcntl.ioctl(fd, _CDROM_DRIVE_STATUS, 0)
    except OSError:
        return DriveStatus.UNKNOWN
    finally:
        os.close(fd)
    if status == _CDS_DISC_OK:
        return DriveStatus.DISC
    if status in (_CDS_NO_DISC, _CDS_TRAY_OPEN):
        return DriveStatus.EMPTY
    return DriveStatus.UNKNOWN


# CDROMEJECT from linux/cdrom.h; IOCTL_STORAGE_EJECT_MEDIA = CTL_CODE(0x2d, 0x202,
# METHOD_BUFFERED, FILE_READ_ACCESS) from winioctl.h
_CDROMEJECT = 0x5309
_CDROM_LOCKDOOR = 0x5329
_IOCTL_STORAGE_EJECT_MEDIA = 0x002D4808
# Explorer mounts a disc's volume, which keeps the tray locked: Microsoft's eject
# sequence (KB165721) locks and dismounts it and allows removal first. Lock and
# dismount are best effort: a volume nobody mounted needs neither.
_FSCTL_LOCK_VOLUME = 0x00090018
_FSCTL_DISMOUNT_VOLUME = 0x00090020
_IOCTL_STORAGE_MEDIA_REMOVAL = 0x002D4804


def _eject_windows(device: str) -> bool:
    k = cast(ctypes.CDLL, kernel32)
    handle = k.CreateFileW(f"\\\\.\\{device}", _GENERIC_READ,
                            _FILE_SHARE_READ | _FILE_SHARE_WRITE, None,
                            _OPEN_EXISTING, _FILE_ATTRIBUTE_NORMAL, None)
    if _no_handle(handle):
        return False
    try:
        returned = wintypes.DWORD()
        for code in (_FSCTL_LOCK_VOLUME, _FSCTL_DISMOUNT_VOLUME):
            k.DeviceIoControl(handle, code, None, 0, None, 0, ctypes.byref(returned), None)
        allow = ctypes.c_byte(0)         # PREVENT_MEDIA_REMOVAL { PreventMediaRemoval: FALSE }
        k.DeviceIoControl(handle, _IOCTL_STORAGE_MEDIA_REMOVAL, ctypes.byref(allow), 1,
                          None, 0, ctypes.byref(returned), None)
        return bool(k.DeviceIoControl(handle, _IOCTL_STORAGE_EJECT_MEDIA, None, 0,
                                      None, 0, ctypes.byref(returned), None))
    finally:
        k.CloseHandle(handle)


def _mounted(device: str, mounts: Path = Path("/proc/self/mounts")) -> bool:
    """Whether a filesystem of the device is mounted (the desktop's automount)."""
    try:
        lines = mounts.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    real = os.path.realpath(device)
    return any(line.split(" ", 1)[0] in (device, real) for line in lines)


def _eject_linux(device: str) -> bool:
    if sys.platform == "win32":          # for pyright: fcntl is POSIX only
        return False
    # a desktop mounts a data disc by itself (udisks), and while it is mounted the
    # kernel keeps the tray locked: CDROMEJECT then succeeds and nothing moves (seen
    # on KDE). udisks, which mounted it, unmounts it for the user, no root needed.
    if _mounted(device):
        try:
            unmount = subprocess.run(
                ["udisksctl", "unmount", "--no-user-interaction", "-b", device],
                capture_output=True, text=True, check=False, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return False
        if unmount.returncode != 0:
            log.warning("%s: cannot unmount it before ejecting: %s", device,
                        (unmount.stderr or "").strip())
            return False
    try:
        fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        # unlocked first, as util-linux's eject does: with the door locked (by the
        # mount, or libbluray) CDROMEJECT succeeds and the tray stays shut
        fcntl.ioctl(fd, _CDROM_LOCKDOOR, 0)
        fcntl.ioctl(fd, _CDROMEJECT, 0)
    except OSError:
        return False
    finally:
        os.close(fd)
    return True


def eject(device: str) -> bool:
    """Open the drive's tray (spinema-tray's Eject, #251). False when the drive
    refused or could not be opened. The drive watcher then sees the disc gone."""
    if WINDOWS:
        return _eject_windows(device)
    if MACOS:
        return _eject_macos(device)
    return _eject_linux(device) if LINUX else False


def drive_status(device: str) -> DriveStatus:
    """Ask the drive whether a disc is in, without reading it. A busy drive can
    answer "not ready" or fail the call: that is not an eject (UNKNOWN)."""
    if WINDOWS:
        return _drive_status_windows(device)
    if MACOS:
        return _drive_status_macos(device)
    return _drive_status_linux(device) if LINUX else DriveStatus.UNKNOWN


_CDROM_TIMED_MEDIA_CHANGE = 0x5396     # linux/cdrom.h, kernel 5.16 and later


def _media_generation_linux(device: str) -> int | None:
    if sys.platform == "win32":          # for pyright, as in _drive_status_linux
        return None
    try:
        fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        # struct cdrom_timed_media_change_info: the time in ms of the last media
        # change the kernel saw, and flags; asking also makes it check for one
        info = fcntl.ioctl(fd, _CDROM_TIMED_MEDIA_CHANGE, struct.pack("qQ", 0, 0))
    except OSError:
        return None
    finally:
        os.close(fd)
    return int(struct.unpack("qQ", info)[0])


def _media_generation_windows(device: str) -> int | None:
    k = cast(ctypes.CDLL, kernel32)
    handle = k.CreateFileW(f"\\\\.\\{device}", _GENERIC_READ,
                            _FILE_SHARE_READ | _FILE_SHARE_WRITE, None,
                            _OPEN_EXISTING, _FILE_ATTRIBUTE_NORMAL, None)
    if _no_handle(handle):
        return None
    try:
        # the optional output of IOCTL_STORAGE_CHECK_VERIFY: "how many times the
        # media has changed since the driver started", filled on success only
        count = ctypes.c_uint32(0)        # a ULONG, 4 bytes on Windows
        returned = wintypes.DWORD()
        ok = k.DeviceIoControl(handle, _IOCTL_STORAGE_CHECK_VERIFY, None, 0,
                                ctypes.byref(count), ctypes.sizeof(count),
                                ctypes.byref(returned), None)
    finally:
        k.CloseHandle(handle)
    return int(count.value) if ok else None


def media_generation(device: str) -> int | None:
    """A number the OS changes whenever the drive's disc changes (#282): on Linux
    the time of the last media change, on Windows a count of them. It moves even
    when the tray was open too briefly for drive_status() to answer "no disc"
    twice. None when it cannot be read (no disc, busy, an older kernel)."""
    if WINDOWS:
        return _media_generation_windows(device)
    if MACOS:
        return _optical_disks().generation(device)
    return _media_generation_linux(device) if LINUX else None


def list_drives() -> list[str]:
    """Optical drives on this machine, for when none are named on the command
    line: by device path on Linux, by drive letter ("D:") on Windows, by the
    drive's IOKit path on macOS (a disc's /dev/diskN exists only while it is in)."""
    if WINDOWS:
        k = cast(ctypes.CDLL, kernel32)
        return sorted(f"{letter}:" for letter in string.ascii_uppercase
                      if k.GetDriveTypeW(f"{letter}:\\") == _DRIVE_CDROM)
    if MACOS:
        return sorted(_io_kit_drives())
    return sorted(glob.glob("/dev/sr*")) if LINUX else []


# ---- changes of a drive: events where the OS has them, a timer where not (#294) ----

POLL_SECONDS = 3         # how often a platform without events asks the drive


class DriveEvents(Protocol):
    """What wakes watch_drive(): wait() returns when the drive may have changed
    (or `stop` was set), and the watcher then asks drive_status() once. A timeout
    is for what the watcher itself has to do later (retrying a disc that failed
    to open, asking again a drive that answered "not ready"), not for its usual
    looks at the drive: None waits for an event."""
    gone_after: int      # "no disc" answers in a row that mean an eject

    def wait(self, timeout: float | None = None) -> None: ...

    def close(self) -> None: ...


class _PollEvents:
    """No events where none would come (Linux: no libudev, no udev daemon as in a
    container, or a kernel that does not check the drive by itself; Windows: no
    window for WM_DEVICECHANGE; each named in the log): ask every few seconds. The drive can
    answer "no disc" for a moment when it only spins up, so an eject is two such
    answers in a row."""
    gone_after = 2

    def __init__(self, stop: threading.Event) -> None:
        self._stop = stop

    def wait(self, timeout: float | None = None) -> None:  # noqa: ARG002  the timer looks every POLL_SECONDS anyway
        self._stop.wait(POLL_SECONDS)

    def close(self) -> None:
        pass


# macOS: DiskArbitration tells when a disc appears or disappears. Only the
# whole disc of an optical drive counts: not its partitions, not a hard disk
# or a USB stick (kind IOMedia), not a volume with no disk behind it. The
# drive is told by its IOKit path (DADevicePath), the one thing an empty drive
# and the disc that is put in it have in common.
_OPTICAL_MEDIA = ("IOCDMedia", "IODVDMedia", "IOBDMedia")


class _OpticalDisks:
    """The optical discs DiskArbitration last reported, per drive, and who wants
    to hear about a change. Fed by its callbacks (appeared, disappeared); a
    plain object, so the callbacks can be replaced by a test."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._disc: dict[str, str] = {}              # drive -> BSD name ("disk3")
        self._generation: dict[str, int] = {}        # drive -> counts discs put in
        self._seen: set[str] = set()                 # drives that ever held a disc
        self._kind: dict[str, str] = {}              # drive -> "IODVDMedia"...
        self._count = 0
        self._subscribers: list[tuple[str, threading.Event]] = []

    @staticmethod
    def _whole_disc(description: Mapping[str, object]) -> tuple[str, str, str] | None:
        name, drive = description.get("DAMediaBSDName"), description.get("DADevicePath")
        kind = description.get("DAMediaKind")
        if (not isinstance(kind, str) or kind not in _OPTICAL_MEDIA
                or description.get("DAMediaWhole") is not True
                or not isinstance(name, str) or not isinstance(drive, str)
                or not name or not drive):
            return None
        return drive, name, kind

    def _wake(self, drive: str, name: str) -> list[threading.Event]:
        return [event for key, event in self._subscribers
                if key in (drive, f"/dev/{name}", f"/dev/r{name}")]

    def appeared(self, description: Mapping[str, object]) -> None:
        found = self._whole_disc(description)
        if found is None:
            return
        drive, name, kind = found
        with self._lock:
            self._count += 1
            self._disc[drive], self._generation[drive] = name, self._count
            self._kind[drive] = kind
            self._seen.add(drive)
            wake = self._wake(drive, name)
        for event in wake:
            event.set()

    def disappeared(self, description: Mapping[str, object]) -> None:
        found = self._whole_disc(description)
        if found is None:
            return
        drive, name, _kind = found
        with self._lock:
            # a disc that already left must not take the one that replaced it with it,
            # if the two events come the other way round
            if self._disc.get(drive) == name:
                del self._disc[drive]
                self._generation.pop(drive, None)
                self._kind.pop(drive, None)
            wake = self._wake(drive, name)
        for event in wake:
            event.set()

    def _drive_of(self, key: str) -> str | None:
        """The drive a name stands for: itself, or the drive holding /dev/diskN."""
        if not key.startswith("/dev/"):
            return key
        node = key.removeprefix("/dev/").removeprefix("r")
        return next((d for d, n in self._disc.items() if n == node), None)

    def disc(self, key: str) -> str | None:
        """BSD name of the disc in a drive (or at a /dev/diskN), None when none."""
        with self._lock:
            drive = self._drive_of(key)
            return self._disc.get(drive) if drive else None

    def disc_and_kind(self, key: str) -> tuple[str, str] | None:
        """(BSD name, media class) of the disc in a drive: the class is IOCDMedia,
        IODVDMedia or IOBDMedia. One lock, so a swap cannot pair a name with the
        other disc's class."""
        with self._lock:
            drive = self._drive_of(key)
            name, kind = self._disc.get(drive or ""), self._kind.get(drive or "")
            return (name, kind) if name and kind else None

    def generation(self, key: str) -> int | None:
        with self._lock:
            drive = self._drive_of(key)
            return self._generation.get(drive) if drive else None

    def knew(self, drive: str) -> bool:
        """Whether the drive held a disc while we were looking."""
        with self._lock:
            return drive in self._seen

    def subscribe(self, key: str, event: threading.Event) -> None:
        with self._lock:
            self._subscribers.append((key, event))

    def unsubscribe(self, key: str, event: threading.Event) -> None:
        with self._lock:
            self._subscribers = [(k, e) for k, e in self._subscribers
                                 if not (k == key and e is event)]

    def subscribers(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def failed(self, why: BaseException) -> None:
        """The receiving thread died after the start: no event will come any more.
        Every waiter is woken, and from then on waits on the timer (_TrackedEvents)."""
        log.warning("drive events stopped (%s): asking the drives every %d s",
                    why, POLL_SECONDS)
        with self._lock:
            self.broken = True
            wake = [event for _, event in self._subscribers]
        for event in wake:
            event.set()


_CF_UTF8 = 0x08000100
_DA_KEYS = ("DAMediaKind", "DAMediaWhole", "DAMediaBSDName", "DADevicePath")


def _framework(name: str) -> Any:  # noqa: ANN401  a ctypes library
    path = ctypes.util.find_library(name)
    if path is None:
        raise OSError(f"the {name} framework was not found")
    return ctypes.CDLL(path)


def _describe(cf: Any, da: Any, disk: int) -> dict[str, object]:  # noqa: ANN401
    """The keys of _DA_KEYS from DiskArbitration's description of a disk."""
    description = da.DADiskCopyDescription(disk)
    out: dict[str, object] = {}
    if not description:
        return out
    try:
        for key in _DA_KEYS:
            cf_key = cf.CFStringCreateWithCString(None, key.encode(), _CF_UTF8)
            value = cf.CFDictionaryGetValue(description, cf_key)
            cf.CFRelease(cf_key)
            if not value:
                continue
            kind = cf.CFGetTypeID(value)
            if kind == cf.CFStringGetTypeID():
                buf = ctypes.create_string_buffer(1024)
                if cf.CFStringGetCString(value, buf, len(buf), _CF_UTF8):
                    out[key] = buf.value.decode("utf-8", "replace")
            elif kind == cf.CFBooleanGetTypeID():
                out[key] = bool(cf.CFBooleanGetValue(value))
    finally:
        cf.CFRelease(description)
    return out


def _start_disk_arbitration(tracker: _OpticalDisks) -> None:
    """Register for DiskArbitration's callbacks and run its loop in a thread of
    its own. Returns once the discs already in a drive have been reported."""
    ready = threading.Event()
    failure: list[BaseException] = []

    def run() -> None:
        try:
            cf, da = _framework("CoreFoundation"), _framework("DiskArbitration")
            ptr = ctypes.c_void_p
            cf.CFRunLoopGetCurrent.restype = ptr
            cf.CFStringCreateWithCString.restype = ptr
            cf.CFStringCreateWithCString.argtypes = [ptr, ctypes.c_char_p, ctypes.c_uint32]
            cf.CFDictionaryGetValue.restype = ptr
            cf.CFDictionaryGetValue.argtypes = [ptr, ptr]
            cf.CFGetTypeID.restype = ctypes.c_ulong
            cf.CFGetTypeID.argtypes = [ptr]
            cf.CFStringGetTypeID.restype = ctypes.c_ulong
            cf.CFBooleanGetTypeID.restype = ctypes.c_ulong
            cf.CFBooleanGetValue.restype = ctypes.c_ubyte
            cf.CFBooleanGetValue.argtypes = [ptr]
            cf.CFStringGetCString.restype = ctypes.c_ubyte
            cf.CFStringGetCString.argtypes = [ptr, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
            cf.CFRelease.argtypes = [ptr]
            cf.CFRunLoopRunInMode.argtypes = [ptr, ctypes.c_double, ctypes.c_ubyte]
            da.DASessionCreate.restype = ptr
            da.DASessionCreate.argtypes = [ptr]
            da.DASessionScheduleWithRunLoop.argtypes = [ptr, ptr, ptr]
            da.DADiskCopyDescription.restype = ptr
            da.DADiskCopyDescription.argtypes = [ptr]
            da.DARegisterDiskAppearedCallback.argtypes = [ptr, ptr, ptr, ptr]
            da.DARegisterDiskDisappearedCallback.argtypes = [ptr, ptr, ptr, ptr]
            mode = ptr.in_dll(cf, "kCFRunLoopDefaultMode")
            callback = ctypes.CFUNCTYPE(None, ptr, ptr)

            def appeared(disk: int, _context: int) -> None:
                tracker.appeared(_describe(cf, da, disk))

            def disappeared(disk: int, _context: int) -> None:
                tracker.disappeared(_describe(cf, da, disk))

            on_appeared, on_disappeared = callback(appeared), callback(disappeared)
            session = da.DASessionCreate(None)
            da.DARegisterDiskAppearedCallback(session, None, ctypes.cast(on_appeared, ptr), None)
            da.DARegisterDiskDisappearedCallback(session, None,
                                                 ctypes.cast(on_disappeared, ptr), None)
            da.DASessionScheduleWithRunLoop(session, cf.CFRunLoopGetCurrent(), mode)
            # the first pass of the loop reports what is there already
            cf.CFRunLoopRunInMode(mode, 0.3, 0)
            ready.set()
            while True:                 # callbacks and session live as long as the program
                cf.CFRunLoopRunInMode(mode, 3600.0, 0)
        except BaseException as e:  # noqa: BLE001  reported to the caller below, or to the waiters
            if ready.is_set():
                tracker.failed(e)
            else:
                failure.append(e)
                ready.set()

    threading.Thread(target=run, name="DiskArbitration", daemon=True).start()
    if not ready.wait(15) or failure:
        why = failure[0] if failure else "no answer in time"
        raise OSError(f"cannot watch the drives (DiskArbitration): {why}")


_optical: _OpticalDisks | None = None
_optical_error: OSError | None = None
_optical_lock = threading.Lock()


def _optical_disks() -> _OpticalDisks:
    """The one tracker of this process, started at first use. A start that failed
    fails again the same way: no new thread and session for every later call."""
    global _optical, _optical_error  # noqa: PLW0603  one DiskArbitration session per program
    with _optical_lock:
        if _optical_error is not None:
            raise _optical_error
        if _optical is None:
            tracker = _OpticalDisks()
            try:
                _start_disk_arbitration(tracker)
            except OSError as e:
                _optical_error = e
                raise
            _optical = tracker
        return _optical


_IO_KIT_DRIVE_CLASSES = (b"IOCDServices", b"IODVDServices", b"IOBDServices")


def _io_kit_drives() -> list[str]:
    """IOKit paths of the optical drives, empty ones too (DiskArbitration only
    knows a drive once a disc is in it). One class per kind of drive: they do
    not derive from one another (a DVD drive is an IODVDServices and not an
    IOCDServices, seen on macOS 14); a Blu-ray drive is expected to be an
    IOBDServices, not seen."""
    return [path for path, _ in _io_kit_drive_entries(products=False)]


def _io_kit_drive_products() -> dict[str, tuple[str, str]]:
    """Vendor and product of each optical drive, by its IOKit path: the drive's
    "Device Characteristics" ("Vendor Name", "Product Name"), what System
    Information and drutil show (seen on macOS 14 for a virtual USB drive)."""
    return dict(_io_kit_drive_entries(products=True))


def _io_kit_drive_entries(*, products: bool) -> list[tuple[str, tuple[str, str]]]:
    """(IOKit path, (vendor, product)) of each optical drive; the names are read
    only when asked, "" when missing."""
    iokit = _framework("IOKit")
    iokit.IOServiceMatching.restype = ctypes.c_void_p
    iokit.IOServiceMatching.argtypes = [ctypes.c_char_p]
    iokit.IOServiceGetMatchingServices.argtypes = [ctypes.c_uint32, ctypes.c_void_p,
                                                   ctypes.POINTER(ctypes.c_uint32)]
    iokit.IOIteratorNext.restype = ctypes.c_uint32
    iokit.IOIteratorNext.argtypes = [ctypes.c_uint32]
    iokit.IORegistryEntryGetPath.argtypes = [ctypes.c_uint32, ctypes.c_char_p, ctypes.c_char_p]
    iokit.IOObjectRelease.argtypes = [ctypes.c_uint32]
    read = _device_characteristics(iokit) if products else None
    drives: list[tuple[str, tuple[str, str]]] = []
    for name in _IO_KIT_DRIVE_CLASSES:
        iterator = ctypes.c_uint32(0)
        if iokit.IOServiceGetMatchingServices(0, iokit.IOServiceMatching(name),
                                              ctypes.byref(iterator)) != 0:
            continue
        try:
            while service := iokit.IOIteratorNext(iterator):
                path = ctypes.create_string_buffer(512)
                if iokit.IORegistryEntryGetPath(service, b"IOService", path) == 0:
                    drives.append((path.value.decode("utf-8", "replace"),
                                   read(service) if read else ("", "")))
                iokit.IOObjectRelease(service)
        finally:
            iokit.IOObjectRelease(iterator)
    return drives


def _device_characteristics(iokit: Any) -> Callable[[int], tuple[str, str]]:  # noqa: ANN401
    """A reader of a drive's vendor and product from its IOKit entry."""
    cf = _framework("CoreFoundation")
    ptr = ctypes.c_void_p
    iokit.IORegistryEntryCreateCFProperty.restype = ptr
    iokit.IORegistryEntryCreateCFProperty.argtypes = [ctypes.c_uint32, ptr, ptr, ctypes.c_uint32]
    cf.CFStringCreateWithCString.restype = ptr
    cf.CFStringCreateWithCString.argtypes = [ptr, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFDictionaryGetValue.restype = ptr
    cf.CFDictionaryGetValue.argtypes = [ptr, ptr]
    cf.CFGetTypeID.restype = ctypes.c_ulong
    cf.CFGetTypeID.argtypes = [ptr]
    cf.CFStringGetTypeID.restype = ctypes.c_ulong
    cf.CFDictionaryGetTypeID.restype = ctypes.c_ulong
    cf.CFStringGetCString.restype = ctypes.c_ubyte
    cf.CFStringGetCString.argtypes = [ptr, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    cf.CFRelease.argtypes = [ptr]

    def text(dictionary: int, key: bytes) -> str:
        cf_key = cf.CFStringCreateWithCString(None, key, _CF_UTF8)
        value = cf.CFDictionaryGetValue(dictionary, cf_key)
        cf.CFRelease(cf_key)
        if not value or cf.CFGetTypeID(value) != cf.CFStringGetTypeID():
            return ""
        buf = ctypes.create_string_buffer(256)
        if not cf.CFStringGetCString(value, buf, len(buf), _CF_UTF8):
            return ""
        return buf.value.decode("utf-8", "replace")

    def read(service: int) -> tuple[str, str]:
        key = cf.CFStringCreateWithCString(None, b"Device Characteristics", _CF_UTF8)
        characteristics = iokit.IORegistryEntryCreateCFProperty(service, key, None, 0)
        cf.CFRelease(key)
        if not characteristics:
            return "", ""
        try:
            if cf.CFGetTypeID(characteristics) != cf.CFDictionaryGetTypeID():
                return "", ""
            return text(characteristics, b"Vendor Name"), text(characteristics, b"Product Name")
        finally:
            cf.CFRelease(characteristics)

    return read


def display_names(drives: Sequence[str],
                  products: Mapping[str, tuple[str, str]]) -> dict[str, str]:
    """What the user reads for each drive (#311): vendor and product, spaces
    collapsed, else the drive's own name; a name shared by identical drives gets
    " (2)", " (3)"... in the order of `drives`."""
    labels = {d: " ".join(" ".join(products.get(d, ("", ""))).split()) or d for d in drives}
    seen: dict[str, int] = {}
    names: dict[str, str] = {}
    for d in drives:
        n = seen[labels[d]] = seen.get(labels[d], 0) + 1
        names[d] = labels[d] if n == 1 else f"{labels[d]} ({n})"
    return names


def drive_names(drives: Sequence[str]) -> dict[str, str]:
    """The name of each drive for the user: on macOS vendor and product from IOKit,
    where a drive is its IOKit path (about 250 characters, #311); elsewhere the
    drive itself (/dev/sr0, D:). The drive stays the key everywhere else."""
    if not MACOS:
        return {d: d for d in drives}
    try:
        products = _io_kit_drive_products()
    except OSError as e:
        log.debug("drive names: IOKit not read: %s", e)
        products = {}
    return display_names(drives, products)


def _drive_status_macos(device: str) -> DriveStatus:
    tracker = _optical_disks()
    if tracker.disc(device):
        return DriveStatus.DISC
    # /dev/diskN: a disc that is not there now has gone. A drive named by its path
    # is empty if IOKit lists it, or if it held a disc and was unplugged with it
    # in: that is an eject too.
    if device.startswith("/dev/") or device in _io_kit_drives() or tracker.knew(device):
        return DriveStatus.EMPTY
    return DriveStatus.UNKNOWN


def _eject_macos(device: str) -> bool:
    name = _optical_disks().disc(device)
    if name is not None:
        node = f"/dev/{name}"           # the block device, not the raw one
    elif device.startswith("/dev/"):
        node = device                   # a disk the tracker does not know (a mounted image)
    else:
        return False                    # no disc in the drive: nothing to eject
    try:
        done = subprocess.run(["diskutil", "eject", node], capture_output=True, text=True,
                              check=False, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if done.returncode != 0:
        log.warning("%s: cannot eject it: %s", device, (done.stderr or "").strip())
    return done.returncode == 0


class _MacEvents:
    """macOS: sleeps until DiskArbitration reports a disc coming or going at this
    drive. One answer of "no disc" is the OS saying so: an eject."""
    gone_after = 1

    def __init__(self, device: str, stop: threading.Event) -> None:
        self._device = device
        self._tracker = _optical_disks()
        self._changed = threading.Event()
        self._changed.set()             # the first pass looks at once, before any event
        self._tracker.subscribe(device, self._changed)
        # setting `stop` must end wait() too: a thread of its own turns one into the other
        threading.Thread(target=self._wake_on_stop, args=(stop,), name="drive-stop",
                         daemon=True).start()

    def _wake_on_stop(self, stop: threading.Event) -> None:
        stop.wait()
        self._changed.set()

    def wait(self, timeout: float | None = None) -> None:
        self._changed.wait(timeout)
        self._changed.clear()

    def close(self) -> None:
        self._tracker.unsubscribe(self._device, self._changed)


# Linux: udev passes on what the kernel says about block devices. For an
# optical drive that is a "change" event with DISK_MEDIA_CHANGE=1 whenever
# the kernel's own check of the drive finds the disc gone or another one in
# (drivers/scsi/sr.c, block/disk-events.c: docs/RESEARCH.md, "Linux drive
# events: udev"). udev is read through libudev with ctypes: pyudev would be
# one more package to install, and libudev.so.1 is on every system that has
# udev.
_UDEV_CONTROL = Path("/run/udev/control")     # the daemon's socket: none, no daemon (a container)
_EVENTS_POLL_MSECS = Path("/sys/module/block/parameters/events_dfl_poll_msecs")


def _media_poll_msecs(device: str) -> int:
    """How often, in ms, the kernel checks the drive for a disc by itself, which
    is what has a "change" sent when one is put in by hand: the drive's own
    events_poll_msecs, else the block module's default (the drive's is -1).
    0 when it never does, or when sysfs cannot be read: the answer that keeps
    the program working (drive_events() then keeps the timer)."""
    drive = os.path.basename(os.path.realpath(device))
    try:
        own = int(Path(f"/sys/class/block/{drive}/events_poll_msecs").read_text())
        return int(_EVENTS_POLL_MSECS.read_text()) if own < 0 else own
    except (OSError, ValueError):
        return 0


class _DeviceWaiters:
    """Who waits for a change of which drive, fed by the thread that receives the
    OS's events (changed()): the udev monitor on Linux, the hidden window on
    Windows. A plain object, so a test can feed it like the DiskArbitration
    tracker. A drive may be given by any of its names (/dev/cdrom, e:): `name`
    turns each into the one its events use before they are compared."""

    def __init__(self, name: Callable[[str], str] = os.path.realpath) -> None:
        self._realpath = name
        self._lock = threading.Lock()
        self._subscribers: list[tuple[str, threading.Event]] = []    # device node -> who waits
        self.broken = False         # the reader thread died: no event will come any more

    def subscribe(self, key: str, event: threading.Event) -> None:
        with self._lock:
            self._subscribers.append((self._realpath(key), event))

    def unsubscribe(self, key: str, event: threading.Event) -> None:
        node = self._realpath(key)
        with self._lock:
            self._subscribers = [(k, e) for k, e in self._subscribers
                                 if not (k == node and e is event)]

    def changed(self, devnode: str) -> None:
        """An event for the device at devnode (/dev/sr0): wake whoever waits for it."""
        node = self._realpath(devnode)
        with self._lock:
            wake = [event for key, event in self._subscribers if key == node]
        for event in wake:
            event.set()

    def subscribers(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def failed(self, why: BaseException) -> None:
        """The receiving thread died after the start: no event will come any more.
        Every waiter is woken, and from then on waits on the timer (_TrackedEvents)."""
        log.warning("drive events stopped (%s): asking the drives every %d s",
                    why, POLL_SECONDS)
        with self._lock:
            self.broken = True
            wake = [event for _, event in self._subscribers]
        for event in wake:
            event.set()


def _libudev() -> Any:  # noqa: ANN401  a ctypes library
    """libudev.so.1 with the signatures of what _start_udev() calls."""
    lib = ctypes.CDLL("libudev.so.1")
    pointer = ctypes.c_void_p
    lib.udev_new.restype = pointer
    lib.udev_monitor_new_from_netlink.restype = pointer
    lib.udev_monitor_new_from_netlink.argtypes = [pointer, ctypes.c_char_p]
    lib.udev_monitor_filter_add_match_subsystem_devtype.argtypes = [pointer, ctypes.c_char_p,
                                                                   ctypes.c_char_p]
    lib.udev_monitor_enable_receiving.argtypes = [pointer]
    lib.udev_monitor_get_fd.restype = ctypes.c_int
    lib.udev_monitor_get_fd.argtypes = [pointer]
    lib.udev_monitor_receive_device.restype = pointer
    lib.udev_monitor_receive_device.argtypes = [pointer]
    lib.udev_device_get_devnode.restype = ctypes.c_char_p
    lib.udev_device_get_devnode.argtypes = [pointer]
    lib.udev_device_unref.argtypes = [pointer]
    return lib


def _udev_monitor() -> tuple[Any, Any]:   # a ctypes library and its monitor
    """libudev and a connected monitor of the block devices' events, on the
    "udev" source: what udevd sends on once it has processed each one."""
    lib = _libudev()
    monitor = lib.udev_monitor_new_from_netlink(lib.udev_new(), b"udev")
    if not monitor:
        raise OSError("cannot create the udev monitor")
    if (lib.udev_monitor_filter_add_match_subsystem_devtype(monitor, b"block", None) < 0
            or lib.udev_monitor_enable_receiving(monitor) < 0):
        raise OSError("cannot ask udev for the events of block devices")
    return lib, monitor


def _start_udev(tracker: _DeviceWaiters) -> None:
    """Connect a udev monitor for block devices and read it in a thread of its
    own, handing each event to the tracker. Returns once the monitor receives."""
    if not _UDEV_CONTROL.exists():
        raise OSError(f"no udev daemon here (no {_UDEV_CONTROL}: a container?)")
    ready = threading.Event()
    failure: list[BaseException] = []

    def run() -> None:
        try:
            lib, monitor = _udev_monitor()
            fd = lib.udev_monitor_get_fd(monitor)
            ready.set()
            while True:                 # the monitor lives as long as the program
                # libudev's socket is non-blocking: udev_monitor_receive_device()
                # gives nothing until the fd has something to read
                select.select([fd], [], [])
                device = lib.udev_monitor_receive_device(monitor)
                if not device:
                    continue            # no device in this message: on to the next
                try:
                    devnode = lib.udev_device_get_devnode(device)
                    if devnode:
                        tracker.changed(devnode.decode("utf-8", "replace"))
                finally:
                    lib.udev_device_unref(device)
        except BaseException as e:  # noqa: BLE001  reported to the caller below, or to the waiters
            if ready.is_set():
                tracker.failed(e)
            else:
                failure.append(e)
                ready.set()

    threading.Thread(target=run, name="udev", daemon=True).start()
    if not ready.wait(15) or failure:
        why = failure[0] if failure else "no answer in time"
        raise OSError(f"cannot watch the drives (udev): {why}")


_udev: _DeviceWaiters | None = None
_udev_error: OSError | None = None
_udev_lock = threading.Lock()


def _udev_events() -> _DeviceWaiters:
    """The one tracker of this process, started at first use. A start that failed
    fails again the same way: no new monitor and thread for every later call
    (drive_events() keeps the timer instead)."""
    global _udev, _udev_error  # noqa: PLW0603  one udev monitor per program
    with _udev_lock:
        if _udev_error is not None:
            raise _udev_error
        if _udev is None:
            tracker = _DeviceWaiters()
            try:
                _start_udev(tracker)
            except OSError as e:
                _udev_error = e
                raise
            _udev = tracker
        return _udev


class _TrackedEvents:
    """Sleeps until the tracker reports an event for this drive (Linux: udev,
    Windows: WM_DEVICECHANGE). One answer of "no disc" is the OS saying so: an
    eject. If the tracker's thread dies, back to the timer (_PollEvents)."""
    gone_after = 1

    def __init__(self, device: str, stop: threading.Event, tracker: _DeviceWaiters) -> None:
        self._device = device
        self._tracker = tracker
        self._changed = threading.Event()
        self._changed.set()             # the first pass looks at once, before any event
        self._tracker.subscribe(device, self._changed)
        # setting `stop` must end wait() too: a thread of its own turns one into the other
        threading.Thread(target=self._wake_on_stop, args=(stop,), name="drive-stop",
                         daemon=True).start()

    def _wake_on_stop(self, stop: threading.Event) -> None:
        stop.wait()
        self._changed.set()

    def wait(self, timeout: float | None = None) -> None:
        if self._tracker.broken:
            # no event any more: back to the timer, and to its two answers for an eject
            self.gone_after = _PollEvents.gone_after
            timeout = POLL_SECONDS if timeout is None else min(timeout, POLL_SECONDS)
        self._changed.wait(timeout)
        self._changed.clear()

    def close(self) -> None:
        self._tracker.unsubscribe(self._device, self._changed)


class _LinuxEvents(_TrackedEvents):
    """Linux: udev events for this drive's device node, which the kernel's own
    check of the drive sends when a disc goes in or out."""

    def __init__(self, device: str, stop: threading.Event) -> None:
        if _media_poll_msecs(device) == 0:
            # a disc put in by hand is then noticed only when something opens the
            # drive: no event would come for it
            raise OSError(f"the kernel does not check {device} for a disc by itself")
        super().__init__(device, stop, _udev_events())


# Windows: a disc put in or taken out is a WM_DEVICECHANGE (DBT_DEVICEARRIVAL,
# DBT_DEVICEREMOVECOMPLETE) with a DEV_BROADCAST_VOLUME naming the drive letters
# and DBTF_MEDIA set. Windows broadcasts it to top-level windows only, not to a
# message-only one (HWND_MESSAGE), so the program keeps a hidden top-level window
# with a message loop in a thread of its own: no console or service needed, it
# works under pythonw and as the tray's child (docs/RESEARCH.md, "Windows drive
# events: WM_DEVICECHANGE").
_WM_DEVICECHANGE = 0x0219
_DBT_DEVICEARRIVAL = 0x8000
_DBT_DEVICEREMOVECOMPLETE = 0x8004
_DBT_DEVTYP_VOLUME = 2


class _DevBroadcastVolume(ctypes.Structure):
    _fields_ = [("dbcv_size", ctypes.c_uint32), ("dbcv_devicetype", ctypes.c_uint32),
                ("dbcv_reserved", ctypes.c_uint32), ("dbcv_unitmask", ctypes.c_uint32),
                ("dbcv_flags", ctypes.c_uint16)]


def _volume_letters(wparam: int, lparam: int) -> list[str]:
    """The drives ("E:") a WM_DEVICECHANGE is about: those of a volume that
    arrived or went (its unit mask, bit 0 = A); none for any other message."""
    if wparam not in (_DBT_DEVICEARRIVAL, _DBT_DEVICEREMOVECOMPLETE) or not lparam:
        return []
    volume = _DevBroadcastVolume.from_address(lparam)
    if volume.dbcv_devicetype != _DBT_DEVTYP_VOLUME:
        return []
    return [f"{string.ascii_uppercase[i]}:" for i in range(26) if volume.dbcv_unitmask >> i & 1]


def _drive_letter(device: str) -> str:
    """A drive as WM_DEVICECHANGE names it: "e:", "E:\\" -> "E:"."""
    return device[:2].upper() if _DRIVE_LETTER.match(device) else device


class _WindowsEvents(_TrackedEvents):
    """Windows: WM_DEVICECHANGE for this drive's letter."""

    def __init__(self, device: str, stop: threading.Event,
                 tracker: _DeviceWaiters | None = None) -> None:
        super().__init__(device, stop, tracker if tracker is not None else _window_events())


_window: _DeviceWaiters | None = None
_window_error: OSError | None = None
_window_lock = threading.Lock()
_window_handles: dict[int, int] = {}      # id(tracker) -> its window's HWND, for tests


def _window_events() -> _DeviceWaiters:
    """The one tracker of this process, with its hidden window, started at first
    use. A start that failed fails again the same way (drive_events() keeps the
    timer instead)."""
    global _window, _window_error  # noqa: PLW0603  one window per program
    with _window_lock:
        if _window_error is not None:
            raise _window_error
        if _window is None:
            tracker = _DeviceWaiters(_drive_letter)
            try:
                _start_window(tracker)
            except OSError as e:
                _window_error = e
                raise
            _window = tracker
        return _window


def _create_window(tracker: _DeviceWaiters) -> tuple[Any, Any]:
    """The hidden top-level window whose WM_DEVICECHANGE feeds the tracker, in the
    calling thread: (user32, its window procedure), the second to be kept alive
    as long as the window (ctypes frees a callback nobody holds)."""
    if sys.platform != "win32":
        raise OSError("WM_DEVICECHANGE is Windows only")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    lresult = ctypes.c_ssize_t
    wndproc_type = ctypes.WINFUNCTYPE(lresult, wintypes.HWND, wintypes.UINT,
                                      wintypes.WPARAM, wintypes.LPARAM)
    user32.DefWindowProcW.restype = lresult
    user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                      wintypes.LPARAM)

    def on_message(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == _WM_DEVICECHANGE:
            try:
                for letter in _volume_letters(wparam, lparam):
                    tracker.changed(letter)
            except Exception:
                log.exception("WM_DEVICECHANGE: cannot read the message")  # the loop goes on
        return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    wndproc = wndproc_type(on_message)

    class WndClassExW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT),
                    ("lpfnWndProc", wndproc_type), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON)]

    k = cast(ctypes.CDLL, kernel32)
    k.GetModuleHandleW.restype = wintypes.HMODULE
    k.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
    instance = k.GetModuleHandleW(None)
    name = f"SpinemaDriveEvents{os.getpid()}"
    cls = WndClassExW(cbSize=ctypes.sizeof(WndClassExW), lpfnWndProc=wndproc,
                      hInstance=instance, lpszClassName=name)
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.RegisterClassExW.argtypes = (ctypes.POINTER(WndClassExW),)
    if not user32.RegisterClassExW(ctypes.byref(cls)):
        raise ctypes.WinError(ctypes.get_last_error())
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = (
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
        wintypes.HINSTANCE, wintypes.LPVOID)
    # top-level (no parent), never shown: broadcasts reach it, the user does not see it
    hwnd = user32.CreateWindowExW(0, name, name, 0, 0, 0, 0, 0, None, None, instance, None)
    if not hwnd:
        raise ctypes.WinError(ctypes.get_last_error())
    _window_handles[id(tracker)] = hwnd
    return user32, wndproc


def _message_loop(user32: Any) -> None:  # noqa: ANN401  a ctypes library
    """Dispatch the thread's messages (the window procedure runs from here) for
    as long as the program lives; raises if the loop ends."""
    if sys.platform != "win32":
        raise OSError("WM_DEVICECHANGE is Windows only")
    msg = wintypes.MSG()
    user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                   wintypes.UINT, wintypes.UINT)
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    raise OSError("the message loop ended")


def _start_window(tracker: _DeviceWaiters) -> None:
    """Create the hidden window in a thread of its own and run its message loop
    there, handing each volume message to the tracker. Returns once the window
    exists."""
    if sys.platform != "win32":
        raise OSError("WM_DEVICECHANGE is Windows only")
    ready = threading.Event()
    failure: list[BaseException] = []

    def run() -> None:
        try:
            user32, wndproc = _create_window(tracker)
            ready.set()
            _message_loop(user32)
            del wndproc                 # held until here: the window's procedure
        except BaseException as e:  # noqa: BLE001  reported to the caller below, or to the waiters
            if ready.is_set():
                tracker.failed(e)
            else:
                failure.append(e)
                ready.set()

    threading.Thread(target=run, name="WM_DEVICECHANGE", daemon=True).start()
    if not ready.wait(15) or failure:
        why = failure[0] if failure else "no answer in time"
        raise OSError(f"cannot watch the drives (WM_DEVICECHANGE): {why}")


def drive_events(device: str, stop: threading.Event) -> DriveEvents:
    """How watch_drive() learns that the drive changed (#294): events on macOS
    (DiskArbitration), on Linux (udev, #292) and on Windows (WM_DEVICECHANGE,
    #293); a few seconds' sleep where no event would come, which the log says."""
    if MACOS:
        return _MacEvents(device, stop)
    try:
        if LINUX:
            return _LinuxEvents(device, stop)
        if WINDOWS:
            return _WindowsEvents(device, stop)
    except OSError as e:
        log.info("%s: no drive events (%s): asking the drive every %d s", device, e,
                 POLL_SECONDS)
    return _PollEvents(stop)


def disc_path(device: str) -> str:
    """Where to open the disc that is in a drive: the device itself, but on
    macOS, where a drive is named by its IOKit path, the /dev/diskN of the disc."""
    if MACOS and not device.startswith("/dev/"):
        found = _optical_disks().disc_and_kind(device)
        if found is None:
            return device
        node, kind = found
        # a DVD through the raw device: 600 MB read in 0.3 s against 48 s through the
        # block device (docs/RESEARCH.md); the raw one only takes reads in whole
        # sectors, which libdvdread and libdvdcss make. A Blu-ray stays on the block device.
        return f"/dev/{'r' if kind == 'IODVDMedia' else ''}{node}"
    return device


_DRIVE_LETTER = re.compile(r"[A-Za-z]:[\\/]?")
_MAX_PATH = 260


def volume_label(device: str) -> str:
    """The disc's volume label as the OS reports it, for when libbluray or
    libdvdread give none: on Windows they read a drive letter ("E:") as a folder,
    not through their own UDF reader, so the UDF volume id stays empty (#217).
    Only for a drive letter: an image or a folder sits on another volume, whose
    label is not the disc's. Elsewhere the libraries read it themselves: ""."""
    if not WINDOWS or not _DRIVE_LETTER.fullmatch(device):
        return ""
    k = cast(ctypes.CDLL, kernel32)
    buf = ctypes.create_unicode_buffer(_MAX_PATH + 1)
    if not k.GetVolumeInformationW(f"{device[0]}:\\", buf, len(buf),
                                   None, None, None, None, 0):
        return ""
    return buf.value


_LIBRARY_VERSIONS: dict[str, tuple[int, ...]] = {
    "bluray": (4, 2),
    "dvdread": (8, 4),
    "mmbd": (0,),
}


# The libraries these load by themselves, by module name: libbluray asks for
# libaacs.dll, libbdplus.dll, libmmbd64.dll (dl_win32.c adds ".dll"), libdvdread
# for libdvdcss-2.dll. libbluray looks only in python.exe's folder and System32,
# so they are loaded first from our folder: Windows then hands back the module
# already loaded with that name. Their own dependencies (libgcrypt...) are found
# through add_dll_directory while we load them.
# Required ones stop the load when present but broken (every encrypted disc would
# fail later with a vaguer error); the optional ones only warn, so a broken
# libbdplus or MakeMKV does not take AACS-only discs down with it.
_WINDOWS_COMPANIONS: dict[str, tuple[tuple[str, bool], ...]] = {
    "bluray": (("libaacs.dll", True), ("libbdplus.dll", False)),
    "dvdread": (("libdvdcss-2.dll", True),),
}

# add_dll_directory's handles: the folder leaves the search path when one is
# garbage-collected, so they are kept for the whole process
_dll_directories: dict[str, object] = {}

_HOMEBREW_LIB_DIRS = ("/opt/homebrew/lib", "/usr/local/lib")   # Apple Silicon, Intel
_makemkv_loaded: set[Path] = set()


def _names(name: str) -> list[str]:
    """Candidate file names for a shared library on this OS, newest first."""
    versions = _LIBRARY_VERSIONS.get(name, ())
    if MACOS:
        return [f"lib{name}.{v}.dylib" for v in versions] + [f"lib{name}.dylib"]
    if WINDOWS:
        # MSYS2 builds are libbluray-4.dll, MSVC-style ones bluray-4.dll
        return [n for v in [*(f"-{v}" for v in versions), ""]
                for n in (f"lib{name}{v}.dll", f"{name}{v}.dll")]
    return [f"lib{name}.so.{v}" for v in versions]


def _windows_install_dir() -> Path:
    """<Program Files>\\Spinema, the 64-bit folder whatever this Python's bitness:
    a 32-bit Python sees "Program Files (x86)" in PROGRAMFILES (#209)."""
    program_files = (os.environ.get("PROGRAMW6432") or os.environ.get("PROGRAMFILES")
                     or "C:\\Program Files")
    return Path(program_files) / "Spinema"


def _mac_makemkv_folders() -> tuple[Path, ...]:
    """Where MakeMKV.app keeps libmmbd: the system's Applications folder, then the user's."""
    bundle = Path("MakeMKV.app") / "Contents" / "lib"
    return (Path("/Applications") / bundle, Path.home() / "Applications" / bundle)


# The macOS bundle has no libmmbd.dylib: libmmbd_new.dylib (x86_64 and arm64, macOS
# 10.10 and later) and libmmbd_old.dylib (i386 and x86_64, 10.7 and later), both
# with the install name "libmmbd.dylib" (MakeMKV 2.1.0, seen on macOS 14). Only
# the new one runs on Apple Silicon, so it goes first.
_MAKEMKV_MAC_FILES = ("libmmbd_new.dylib", "libmmbd_old.dylib")


def _makemkv_library() -> Path | None:
    """MakeMKV's libmmbd on Windows (libmmbd64.dll, in MakeMKV's own folder) and
    on macOS (in MakeMKV.app): it is proprietary, so it is never shipped with
    Spinema. None if not installed."""
    if MACOS:
        return next((folder / name for folder in _mac_makemkv_folders()
                     for name in _MAKEMKV_MAC_FILES if (folder / name).exists()), None)
    if not WINDOWS:
        return None
    folders = [os.environ.get("PROGRAMFILES(X86)") or "C:\\Program Files (x86)",
               os.environ.get("PROGRAMW6432") or "C:\\Program Files"]
    for folder in folders:
        path = Path(folder) / "MakeMKV" / "libmmbd64.dll"
        if path.exists():
            return path
    return None


def makemkv_module() -> str:
    """The name libbluray finds MakeMKV's libmmbd by, for LIBAACS_PATH and
    LIBBDPLUS_PATH: it adds the system's suffix (".dll", ".dylib", ".so.0"). On
    Windows the file is libmmbd64.dll, and with a name it cannot find libbluray
    goes on with libaacs and libbdplus without an error (#289)."""
    return "libmmbd64" if WINDOWS else "libmmbd"


def load_makemkv() -> None:
    """Windows and macOS: load MakeMKV's libmmbd, for the attempt that decrypts
    with MakeMKV. libbluray then finds it by module name (makemkv_module()), as it
    does by itself when libaacs cannot decrypt (aacs.c). Loaded here, not through
    a full path in LIBAACS_PATH: one way for Windows and macOS, where the file is
    not in a place the loader searches
    (on macOS, loading it by its full path makes dlopen("libmmbd.dylib"), its
    install name, find it: seen on macOS 14). Not loaded before that attempt, so
    a disc libaacs opens never touches MakeMKV, and the log names the right
    backend. On Linux libbluray finds libmmbd by itself."""
    path = _makemkv_library()
    if path is None or path in _makemkv_loaded:
        return
    try:
        ctypes.CDLL(str(path))
    except OSError as e:
        log.warning("%s cannot be loaded, going on without it: %s", path, e)
        return
    _makemkv_loaded.add(path)


def library_dir() -> Path | None:
    """The folder the Windows installer puts the disc DLLs in; None elsewhere,
    where the system's own lookup finds them."""
    return _windows_install_dir() / "dll" if WINDOWS else None


def _prepare_library_dir(name: str) -> None:
    """Windows: put our DLL folder on the search path (Python ignores PATH for
    DLLs since 3.8) and load the libraries `name` loads by itself."""
    folder = library_dir()
    companions: list[tuple[Path, bool]] = []
    if folder is not None and folder.is_dir():
        if str(folder) not in _dll_directories:
            _dll_directories[str(folder)] = os.add_dll_directory(str(folder))  # type: ignore[attr-defined,unused-ignore]
        companions = [(folder / c, required) for c, required in _WINDOWS_COMPANIONS.get(name, ())]
    for path, required in companions:
        if not path.exists():
            continue  # not installed: no libbdplus
        try:
            ctypes.CDLL(str(path))
        except OSError as e:
            if required:
                raise OSError(f"{path} cannot be loaded: {e}") from e
            log.warning("%s cannot be loaded, going on without it: %s", path, e)
    if name == "bluray" and os.environ.get("LIBAACS_PATH") == makemkv_module():
        load_makemkv()  # a pipeline subprocess started for a disc MakeMKV opened


def load_library(name: str, advice: str) -> ctypes.CDLL:
    """Load a shared library by its common name ("bluray", "dvdread"): the
    system's own lookup first, then the version suffixes Debian/Ubuntu ship.
    On Windows our DLL folder is prepared first (_prepare_library_dir) and the
    bare names go first: Windows resolves them in that folder and System32, never
    PATH, while find_library searches PATH and could hand back another
    application's DLL (#224); it stays last, for DLLs only on PATH."""
    if WINDOWS:
        _prepare_library_dir(name)
        candidates = [*_names(name), ctypes.util.find_library(name)]
    else:
        candidates = [ctypes.util.find_library(name), *_names(name)]
        if MACOS:
            if name == "bluray" and os.environ.get("LIBAACS_PATH") == makemkv_module():
                load_makemkv()  # a pipeline subprocess started for a disc MakeMKV opened
            # find_library does not look in Homebrew's folder on Apple Silicon
            candidates += [f"{folder}/{n}" for folder in _HOMEBREW_LIB_DIRS for n in _names(name)]
    for candidate in filter(None, candidates):
        try:
            return ctypes.CDLL(candidate)
        except OSError:
            pass
    raise OSError(f"lib{name} not found ({advice})")


_FALLBACK = "DYLD_FALLBACK_LIBRARY_PATH"
_RELAUNCHED = "SPINEMA_RELAUNCHED"


def mac_fallback_library_path(environ: Mapping[str, str], home: Path,
                              isdir: Callable[[str], bool]) -> str | None:
    """The DYLD_FALLBACK_LIBRARY_PATH that lets libbluray and libdvdread find
    libaacs, libbdplus and libdvdcss in Homebrew's folder on Apple Silicon:
    /opt/homebrew/lib is not on dyld's default list. None when there is nothing
    to add (no Homebrew there, or it is on the list already). The variable
    replaces dyld's default ($HOME/lib:/usr/local/lib:/usr/lib), so the defaults
    are written out when the user set none."""
    homebrew = _HOMEBREW_LIB_DIRS[0]
    current = environ.get(_FALLBACK)
    if not isdir(homebrew) or homebrew in (current or "").split(":"):
        return None
    return f"{homebrew}:{current or f'{home.as_posix()}/lib:/usr/local/lib:/usr/lib'}"


def relaunch_with_library_path() -> None:
    """macOS: start this program again, once, with DYLD_FALLBACK_LIBRARY_PATH
    set (mac_fallback_library_path). dyld reads the variable when the process
    starts: set from Python later it does nothing (seen on macOS 14), and a
    library with an absolute install name, as Homebrew's, is not found by its
    short name even when loaded (same check). The pipeline processes inherit it.
    The marker holds the process id, which execve keeps: only the process that
    started again takes it as its own, and it is taken out of the environment
    then, so that a Spinema started later from there relaunches too (#310)."""
    if not MACOS:
        return
    if os.environ.pop(_RELAUNCHED, None) == str(os.getpid()):
        if _FALLBACK not in os.environ:
            # dyld drops DYLD_* for a protected or hardened interpreter: no loop (the
            # marker is this process's), only the Homebrew libraries libbluray loads
            # by itself are missed
            log.warning("%s was dropped at launch: libaacs and libdvdcss from Homebrew "
                        "may not be found", _FALLBACK)
        return
    value = mac_fallback_library_path(os.environ, Path.home(), os.path.isdir)
    if value is None:
        return
    try:
        # sys.orig_argv keeps the interpreter's own flags (-X utf8, -u, -W); argv[0] is
        # the interpreter run, not what was typed, so no PATH lookup happens again
        args = [sys.executable, *sys.orig_argv[1:]]
        os.execve(sys.executable, args, {**os.environ, _FALLBACK: value,  # noqa: S606
                                         _RELAUNCHED: str(os.getpid())})
    except OSError as e:
        log.warning("cannot start again with %s: %s", _FALLBACK, e)


def ensure_readable(node: str) -> None:
    """macOS: raise a PermissionError that says what to do when this user cannot
    read the disc's device node. The nodes of a disc are root:operator, mode 0440
    (seen on macOS 14). The nodes of a disk the user has mounted are the user's
    (seen for a disk image; expected for a disc, not tried), so a mount is asked
    for first, as this user and with no privilege. A disc nobody mounts (no one
    logged in at the desktop, a drive on a headless Mac) stays unreadable. Nothing to do elsewhere:
    Linux's udev gives the node to the logged-in user, and Windows reads a drive letter."""
    if not MACOS or not node.startswith("/dev/") or os.access(node, os.R_OK):
        return
    if not os.path.exists(node):
        return                           # the disc left: open_disc says so
    block = node.replace("/dev/rdisk", "/dev/disk", 1)
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(["diskutil", "mount", block], capture_output=True, check=False,
                       timeout=60)
    for _ in range(10):                  # the owner changes a moment after the mount
        if os.access(node, os.R_OK):
            return
        time.sleep(0.2)
    try:
        # Path.owner and group exist on Unix only (typeshed hides them on Windows)
        who: str = Path(node).owner()  # type: ignore[attr-defined,unused-ignore]
        which: str = Path(node).group()  # type: ignore[attr-defined,unused-ignore]
        owner = f"{who}:{which}"
        mode = f"{stat.S_IMODE(os.stat(node).st_mode):04o}"
    except (OSError, KeyError, NotImplementedError):
        owner, mode = "unknown", "unknown"
    # the status file and the tray show the exception: short; the way out goes in the log
    log.warning(
        "%s: try letting the desktop mount the disc (macOS gives a disk the user mounted to "
        "that user; not seen for a disc), or add this user to the group operator (sudo "
        "dseditgroup -o edit -a $USER -t user operator, then log in again; the group reads "
        "every raw disk, the system disk included), or run as root", node)
    raise PermissionError(
        f"{node}: this user cannot read the disc (owner {owner}, mode {mode}), see the log")


def is_disc_device(mode: int) -> bool:
    """A drive's device node: a block device, and on macOS also the raw character
    device a DVD is read through (disc_path)."""
    return stat.S_ISBLK(mode) or (MACOS and stat.S_ISCHR(mode))


def has_library(name: str) -> bool:
    """Whether a shared library is installed, without loading it: libmmbd
    (MakeMKV) is picked as a decryption backend only when present, since it is
    optional and proprietary."""
    if (WINDOWS or MACOS) and name == "mmbd":
        return _makemkv_library() is not None
    if ctypes.util.find_library(name):
        return True
    return LINUX and any(Path("/usr/lib", n).exists() for n in _names(name))


def default_temp_dir() -> str:
    """Where this run's temporary files (the pipeline log, IFO
    copies) go by default."""
    if WINDOWS:
        return os.environ.get("TEMP") or str(Path.home() / "AppData" / "Local" / "Temp")
    if MACOS:
        return os.environ.get("TMPDIR", "/tmp")  # noqa: S108  the documented default
    return "/tmp"  # noqa: S108  the documented default, not a secret


def default_program_log() -> Path:
    """Where the program's own log is saved by default (--log to change it)."""
    if WINDOWS:
        local_appdata = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(local_appdata) / "spinema" / "spinema.log"
    if MACOS:
        return Path.home() / "Library" / "Logs" / "spinema" / "spinema.log"
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state) / "spinema" / "spinema.log"


def default_config_dir() -> Path:
    """Where the user's settings go: spinema-tray's options file (#251)."""
    if WINDOWS:
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / "spinema"
    if MACOS:
        return Path.home() / "Library" / "Application Support" / "spinema"
    config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(config) / "spinema"


def default_mount_point() -> str:
    """Where the files are mounted by default (--mount to change it): Disks
    inside the folder the installer shares, never the shared folder itself.
    On Windows a mount folder cannot be shared, its parent can (#102)."""
    if WINDOWS:
        return str(_windows_install_dir() / "share" / "Disks")
    if MACOS:
        # /srv cannot exist (a read-only system volume) and a mount point must be a
        # folder the user owns: Disks inside ~/Spinema, which File Sharing can share
        return str(Path.home() / "Spinema" / "Disks")
    return "/srv/spinema/Disks"


def _portal_color_scheme() -> str:
    """The XDG desktop portal's answer to the color-scheme question, as text
    ("(uint32 1,)" = dark); "" when it cannot be asked: no gdbus, no portal,
    a timeout."""
    try:
        return subprocess.run(
            ["gdbus", "call", "--session", "--dest", "org.freedesktop.portal.Desktop",
             "--object-path", "/org/freedesktop/portal/desktop", "--method",
             "org.freedesktop.portal.Settings.ReadOne",
             "org.freedesktop.appearance", "color-scheme"],
            capture_output=True, text=True, timeout=2, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def desktop_dark() -> bool:
    """Whether the desktop is in dark mode, for the tray's options window
    (#284): the XDG portal's answer on Linux, the same on KDE and GNOME; any
    failure or timeout means light. Not asked off Linux: on Windows (and
    macOS) the window keeps the native look."""
    if not LINUX:
        return False
    return "uint32 1" in _portal_color_scheme()


def fuse_creates_mount_point() -> bool:
    """Whether FUSE makes the mount folder itself: WinFsp creates it (a junction)
    and deletes it on unmount, and fails if it exists; libfuse mounts on a
    folder that exists already."""
    return WINDOWS


def fuse_library() -> str | None:
    """The FUSE library for mfusepy (FUSE_LIBRARY_PATH): libfuse3 by name, as
    mfusepy picks libfuse 2 when both are installed. None on Windows, where
    mfusepy finds WinFsp's DLL from the registry, and on macOS, where macFUSE
    ships libfuse 2 only and mfusepy finds it (seen on macOS 14, macFUSE 5.5)."""
    if WINDOWS or MACOS:
        return None
    path = ctypes.util.find_library("fuse3")
    if path is None:
        raise ImportError("libfuse3 not found")
    return path


def fuse_owner() -> tuple[int, int]:
    """Who owns the files (uid, gid), as FUSE mount options: the user who mounts. WinFsp
    reads -1 as that user; any other number maps to some SID of its own."""
    # sys.platform too: pyright knows os.getuid is POSIX only from that alone
    if WINDOWS or sys.platform == "win32":
        return -1, -1
    return os.getuid(), os.getgid()


def smb_server_listening() -> bool:
    """Whether an SMB server takes connections on this machine (TCP 445). On
    macOS this is File Sharing: launchd holds the port while it is on and starts
    smbd on the first connection, so smbd's process says nothing (#309)."""
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", 445)) == 0


def force_unmount(mount_point: str) -> None:
    """Unmount a FUSE mount whose loop did not stop. Lazily on Linux (Samba may
    hold files open). `umount -f` on macOS. Nothing on Windows: WinFsp has no
    such command, and its volume goes with the process."""
    if MACOS:
        # a bound: with the daemon not answering `umount -f` can hang (seen on macOS 14)
        with contextlib.suppress(subprocess.TimeoutExpired):
            subprocess.run(["umount", "-f", mount_point], check=False, timeout=30)
    elif not WINDOWS:
        subprocess.run(["fusermount3", "-u", "-z", mount_point], check=False)


def fuse_loop_ends_by_unmount() -> bool:
    """Whether the FUSE loop ends when the volume is unmounted, and only then. macFUSE:
    fuse_exit and a request to wake the loop took 120 s, and with the exit flag set
    `umount` itself hung (macOS 14, macFUSE 5.5); unmounting alone ends it at once.
    libfuse3 and WinFsp see the exit flag with the next request."""
    return MACOS


def unmount_hint(mount_point: str) -> str:
    """The command that frees a mount left behind by a crash, for error messages."""
    return f"umount -f {mount_point}" if MACOS else f"fusermount3 -u {mount_point}"


def fuse_install_hint(share: str) -> str:
    """How to get FUSE, for the error when it is missing."""
    if WINDOWS:
        return "install WinFsp (https://winfsp.dev), or use --share dlna"
    if MACOS:
        return ("install macFUSE (https://macfuse.github.io), allow its system extension in "
                "System Settings > Privacy & Security and restart, or use --share dlna")
    return f"run scripts/install.sh --share {share}, install fuse3, or use --share dlna"


def multicast_bind_address(group: str) -> str:
    """Where a socket joining a multicast group (SSDP) is bound. Linux: to the
    group itself, so it gets only that multicast and never datagrams sent to
    this host. Windows cannot bind a multicast address: to every interface."""
    return "0.0.0.0" if WINDOWS else group  # noqa: S104  joins the group, see above


# ---- a pipeline stage's stdout: BrokenPipeError on every OS (#356) --------------------


@contextlib.contextmanager
def _einval_as_broken_pipe() -> Generator[None, None, None]:
    """Turn an EINVAL from the wrapped call into BrokenPipeError."""
    try:
        yield
    except OSError as e:
        if e.errno == errno.EINVAL:
            raise BrokenPipeError(errno.EPIPE, os.strerror(errno.EPIPE)) from e
        raise


class _StageOutput:
    """A stage's stdout on Windows: sys.stdout.buffer behind the write, writelines
    and flush the readers use. A plain object, not an io class: nothing flushes
    it at destruction, after the reader has pointed fd 1 at /dev/null."""

    def __init__(self, buffer: BinaryIO) -> None:
        self._buffer = buffer

    def write(self, b: bytes) -> int:
        with _einval_as_broken_pipe():
            return self._buffer.write(b)

    def writelines(self, lines: Iterable[bytes]) -> None:
        with _einval_as_broken_pipe():
            self._buffer.writelines(lines)

    def flush(self) -> None:
        with _einval_as_broken_pipe():
            self._buffer.flush()


def stage_output() -> BinaryIO:
    """The stdout a pipeline stage writes to (disc_reader.py, dvd_reader.py,
    ssif_demux.py): sys.stdout.buffer as it is, except on Windows, where the C
    runtime maps the pipe's ERROR_NO_DATA to EINVAL, not EPIPE, and the buffer is
    wrapped to raise BrokenPipeError (#356)."""
    if not WINDOWS:
        return sys.stdout.buffer
    return cast(BinaryIO, _StageOutput(sys.stdout.buffer))
