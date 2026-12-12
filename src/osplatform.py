"""
osplatform.py — the handful of calls that differ by operating system: whether a
disc is in a drive, which drives to look at by default, how to load a shared
library, where temporary files, the program's log and the FUSE mount go by
default, and how FUSE differs (libfuse3 or WinFsp). Linux,
macOS and Windows are implemented; a further port adds branches here instead
of touching every module that assumes one platform today.

Named osplatform, not platform: the standard library already has a `platform`
module (imported by mfusepy), and a module of ours with that
name would shadow it for anything importing from src/.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import glob
import logging
import os
import re
import string
import struct
import subprocess
import sys
from ctypes import wintypes
from enum import Enum, auto
from pathlib import Path
from typing import cast

log = logging.getLogger("bd3d_fs")

LINUX = sys.platform == "linux"
MACOS = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"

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
    return _eject_linux(device) if LINUX else False


def drive_status(device: str) -> DriveStatus:
    """Ask the drive whether a disc is in, without reading it. A busy drive can
    answer "not ready" or fail the call: that is not an eject (UNKNOWN)."""
    if WINDOWS:
        return _drive_status_windows(device)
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
    return _media_generation_linux(device) if LINUX else None


def list_drives() -> list[str]:
    """Optical drives on this machine, for when none are named on the command
    line: by device path on Linux, by drive letter ("D:") on Windows."""
    if WINDOWS:
        k = cast(ctypes.CDLL, kernel32)
        return sorted(f"{letter}:" for letter in string.ascii_uppercase
                      if k.GetDriveTypeW(f"{letter}:\\") == _DRIVE_CDROM)
    return sorted(glob.glob("/dev/sr*")) if LINUX else []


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


def _makemkv_library() -> Path | None:
    """MakeMKV's libmmbd64.dll on Windows, in MakeMKV's own folder: it is
    proprietary, so it is never shipped with Spinema. None if not installed."""
    if not WINDOWS:
        return None
    folders = [os.environ.get("PROGRAMFILES(X86)") or "C:\\Program Files (x86)",
               os.environ.get("PROGRAMW6432") or "C:\\Program Files"]
    for folder in folders:
        path = Path(folder) / "MakeMKV" / "libmmbd64.dll"
        if path.exists():
            return path
    return None


def load_makemkv() -> None:
    """Windows: load MakeMKV's libmmbd64.dll, for the attempt that decrypts with
    MakeMKV. libbluray falls back to it by module name when libaacs cannot
    decrypt (aacs.c); LIBAACS_PATH set from here would not reach it (libbluray's
    msvcrt does not see what Python's ucrt sets). Not loaded before that attempt,
    so a disc libaacs opens never touches MakeMKV, and the log names the right
    backend. Elsewhere libbluray finds libmmbd by itself."""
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
    if name == "bluray" and os.environ.get("LIBAACS_PATH") == "libmmbd":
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
    for candidate in filter(None, candidates):
        try:
            return ctypes.CDLL(candidate)
        except OSError:
            pass
    raise OSError(f"lib{name} not found ({advice})")


def has_library(name: str) -> bool:
    """Whether a shared library is installed, without loading it: libmmbd
    (MakeMKV) is picked as a decryption backend only when present, since it is
    optional and proprietary."""
    if WINDOWS and name == "mmbd":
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
    return "/srv/spinema/Disks"


def fuse_creates_mount_point() -> bool:
    """Whether FUSE makes the mount folder itself: WinFsp creates it (a junction)
    and deletes it on unmount, and fails if it exists; libfuse mounts on a
    folder that exists already."""
    return WINDOWS


def fuse_library() -> str | None:
    """The FUSE library for mfusepy (FUSE_LIBRARY_PATH): libfuse3 by name, as
    mfusepy picks libfuse 2 when both are installed. None on Windows, where
    mfusepy finds WinFsp's DLL from the registry."""
    if WINDOWS:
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


def force_unmount(mount_point: str) -> None:
    """Unmount a FUSE mount whose loop did not stop. Lazily on Linux (Samba may
    hold files open). Nothing on Windows: WinFsp has no such command, and its
    volume goes with the process."""
    if not WINDOWS:
        subprocess.run(["fusermount3", "-u", "-z", mount_point], check=False)


def fuse_install_hint(share: str) -> str:
    """How to get FUSE, for the error when it is missing."""
    if WINDOWS:
        return "install WinFsp (https://winfsp.dev), or use --share dlna"
    return f"run scripts/install.sh --share {share}, install fuse3, or use --share dlna"


def multicast_bind_address(group: str) -> str:
    """Where a socket joining a multicast group (SSDP) is bound. Linux: to the
    group itself, so it gets only that multicast and never datagrams sent to
    this host. Windows cannot bind a multicast address: to every interface."""
    return "0.0.0.0" if WINDOWS else group  # noqa: S104  joins the group, see above
