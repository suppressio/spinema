"""osplatform.py: the Linux- and Windows-specific calls (drive status, library
loading, the default temp dir and log path) behind a platform-independent
interface. The Windows branches are exercised here regardless of the host OS,
by flipping the WINDOWS flag and replacing kernel32 with a fake, the same
trick used below for fcntl on Linux."""
import ctypes
import errno
import os
import struct
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, BinaryIO, cast
from unittest.mock import Mock

import pytest

import osplatform
from osplatform import DriveStatus, default_program_log, default_temp_dir, drive_status


def test_drive_status_no_such_device() -> None:
    assert drive_status("/no/such/device") == DriveStatus.UNKNOWN


@pytest.mark.parametrize(("ioctl_result", "expected"), [
    (4, DriveStatus.DISC),       # CDS_DISC_OK
    (1, DriveStatus.EMPTY),      # CDS_NO_DISC
    (2, DriveStatus.EMPTY),      # CDS_TRAY_OPEN
    (3, DriveStatus.UNKNOWN),    # CDS_DRIVE_NOT_READY: busy, not an eject
    (0, DriveStatus.UNKNOWN),
])
@pytest.mark.skipif(sys.platform == "win32",
                    reason="fcntl is POSIX only; Windows gets its own drive check (#10)")
def test_drive_status_maps_the_ioctl_result(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                            ioctl_result: int, expected: DriveStatus) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    def ioctl(fd: int, request: int, arg: int) -> int:
        return ioctl_result

    device = tmp_path / "sr0"
    device.touch()
    # the ioctl mapping is Linux's own, tested regardless of where this runs
    monkeypatch.setattr(osplatform, "LINUX", True)
    monkeypatch.setattr(osplatform, "fcntl", SimpleNamespace(ioctl=ioctl))
    assert drive_status(str(device)) == expected


@pytest.mark.skipif(sys.platform == "win32",
                    reason="fcntl is POSIX only; Windows gets its own drive check (#10)")
def test_drive_status_ioctl_failure_is_unknown(monkeypatch: pytest.MonkeyPatch,
                                               tmp_path: Path) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    def fail(fd: int, request: int, arg: int) -> int:
        raise OSError("drive busy")

    device = tmp_path / "sr0"
    device.touch()
    monkeypatch.setattr(osplatform, "LINUX", True)
    monkeypatch.setattr(osplatform, "fcntl", SimpleNamespace(ioctl=fail))
    assert drive_status(str(device)) == DriveStatus.UNKNOWN


def test_drive_status_not_linux_is_unknown(monkeypatch: pytest.MonkeyPatch,
                                           tmp_path: Path) -> None:
    device = tmp_path / "sr0"
    device.touch()
    monkeypatch.setattr(osplatform, "LINUX", False)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    assert drive_status(str(device)) == DriveStatus.UNKNOWN


def _fake_kernel32(*, handle: int = 1, ok: bool = True, last_error: int = 0) -> SimpleNamespace:
    calls = SimpleNamespace(opened=[], closed=[])

    def create_file_w(path: str, *_a: object) -> int:
        calls.opened.append(path)
        return handle

    def device_io_control(*_a: object) -> bool:
        return ok

    def close_handle(h: int) -> None:
        calls.closed.append(h)

    return SimpleNamespace(CreateFileW=create_file_w, DeviceIoControl=device_io_control,
                           CloseHandle=close_handle, GetLastError=lambda: last_error,
                           calls=calls)


def test_drive_status_windows_disc_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_kernel32(ok=True)
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(osplatform, "kernel32", fake)
    assert drive_status("D:") == DriveStatus.DISC
    assert fake.calls.opened == ["\\\\.\\D:"]
    assert fake.calls.closed == [1]                       # the handle is always closed


def test_drive_status_windows_no_disc(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_kernel32(ok=False, last_error=21)         # ERROR_NOT_READY
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(osplatform, "kernel32", fake)
    assert drive_status("D:") == DriveStatus.EMPTY


def test_drive_status_windows_other_error_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_kernel32(ok=False, last_error=5)          # ERROR_ACCESS_DENIED: busy, not an eject
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(osplatform, "kernel32", fake)
    assert drive_status("D:") == DriveStatus.UNKNOWN


def test_drive_status_windows_cannot_open_drive_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_kernel32(handle=-1)                       # INVALID_HANDLE_VALUE
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(osplatform, "kernel32", fake)
    assert drive_status("D:") == DriveStatus.UNKNOWN
    assert fake.calls.closed == []                         # nothing to close


@pytest.mark.skipif(sys.platform == "win32",
                    reason="fcntl is POSIX only; Windows reads its own counter (#282)")
def test_media_generation_linux_is_the_last_change_time(monkeypatch: pytest.MonkeyPatch,
                                                        tmp_path: Path) -> None:
    """#282: CDROM_TIMED_MEDIA_CHANGE, the time of the last media change the kernel
    saw: it moves on every swap, however short the tray stayed open."""
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    def ioctl(fd: int, request: int, arg: bytes) -> bytes:
        assert request == 0x5396 and len(arg) == 16
        return struct.pack("qQ", 261455063, 1)

    device = tmp_path / "sr0"
    device.touch()
    monkeypatch.setattr(osplatform, "LINUX", True)
    monkeypatch.setattr(osplatform, "fcntl", SimpleNamespace(ioctl=ioctl))
    assert osplatform.media_generation(str(device)) == 261455063


@pytest.mark.skipif(sys.platform == "win32",
                    reason="fcntl is POSIX only; Windows reads its own counter (#282)")
def test_media_generation_linux_unknown(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    def fail(fd: int, request: int, arg: bytes) -> bytes:
        raise OSError("ENOSYS: a kernel before 5.16, or a drive that cannot tell")

    device = tmp_path / "sr0"
    device.touch()
    monkeypatch.setattr(osplatform, "LINUX", True)
    monkeypatch.setattr(osplatform, "fcntl", SimpleNamespace(ioctl=fail))
    assert osplatform.media_generation(str(device)) is None
    assert osplatform.media_generation(str(tmp_path / "missing")) is None
    monkeypatch.setattr(osplatform, "LINUX", False)
    assert osplatform.media_generation(str(device)) is None


def test_media_generation_windows_is_the_change_count(monkeypatch: pytest.MonkeyPatch) -> None:
    """#282: IOCTL_STORAGE_CHECK_VERIFY with a ULONG output buffer: how many times
    the media has changed since the driver started."""
    fake = _fake_kernel32(ok=True)

    def device_io_control(*a: Any) -> bool:  # noqa: ANN401  ctypes byref objects
        assert a[1] == 0x002D4800 and a[5] == 4
        a[4]._obj.value = 9                                 # the driver fills the count
        return True

    fake.DeviceIoControl = device_io_control
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(osplatform, "kernel32", fake)
    assert osplatform.media_generation("E:") == 9
    assert fake.calls.closed == [1]


@pytest.mark.parametrize("fake", [
    _fake_kernel32(ok=False, last_error=21),                # no disc, or not ready
    _fake_kernel32(handle=-1),                              # cannot open the drive
])
def test_media_generation_windows_unknown(monkeypatch: pytest.MonkeyPatch,
                                          fake: SimpleNamespace) -> None:
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(osplatform, "kernel32", fake)
    assert osplatform.media_generation("E:") is None


def test_list_drives_windows_filters_by_drive_type(monkeypatch: pytest.MonkeyPatch) -> None:
    def get_drive_type_w(path: str) -> int:
        return 5 if path in ("D:\\", "E:\\") else 3        # DRIVE_CDROM vs DRIVE_FIXED

    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(osplatform, "kernel32", SimpleNamespace(GetDriveTypeW=get_drive_type_w))
    assert osplatform.list_drives() == ["D:", "E:"]


def test_list_drives(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    def glob(pattern: str) -> list[str]:
        return ["/dev/sr1", "/dev/sr0"]

    monkeypatch.setattr(osplatform.glob, "glob", glob)
    monkeypatch.setattr(osplatform, "LINUX", True)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    assert osplatform.list_drives() == ["/dev/sr0", "/dev/sr1"]
    monkeypatch.setattr(osplatform, "LINUX", False)
    assert osplatform.list_drives() == []


# what the mocked ctypes.CDLL hands back: no real library is opened, so the
# test means the same on every OS (ctypes.CDLL(None) is POSIX only)
LIB = ctypes.CDLL.__new__(ctypes.CDLL)


def test_load_library_tries_candidates_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    tried: list[str] = []

    def nothing(name: str) -> str | None:
        return None

    def cdll(name: str) -> ctypes.CDLL:
        tried.append(name)
        if name != "libbluray.so.2":
            raise OSError("not found")
        return LIB

    # the .so candidate names are Linux's own, tested regardless of where this runs
    monkeypatch.setattr(osplatform, "MACOS", False)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform.sys, "platform", "linux")
    monkeypatch.setattr(osplatform.ctypes.util, "find_library", nothing)
    monkeypatch.setattr(osplatform.ctypes, "CDLL", cdll)
    assert osplatform.load_library("bluray", "apt install libbluray2") is LIB
    assert tried == ["libbluray.so.4", "libbluray.so.2"]


def test_names_windows_dll_candidates_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    # newest version first, then the unversioned fallback; MSYS2 builds have
    # the "lib" prefix (libbluray-4.dll), MSVC-style builds do not (#207)
    assert osplatform._names("bluray") == [
        "libbluray-4.dll", "bluray-4.dll", "libbluray-2.dll", "bluray-2.dll",
        "libbluray.dll", "bluray.dll"]
    assert osplatform._names("mmbd") == ["libmmbd-0.dll", "mmbd-0.dll", "libmmbd.dll", "mmbd.dll"]


def test_load_library_tries_windows_candidates_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    tried: list[str] = []

    def nothing(name: str) -> str | None:
        return None

    def cdll(name: str) -> ctypes.CDLL:
        tried.append(name)
        if name != "bluray-4.dll":
            raise OSError("not found")
        return LIB

    monkeypatch.setattr(osplatform, "MACOS", False)
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    def no_folder(name: str) -> None:
        return None

    monkeypatch.setattr(osplatform, "_prepare_library_dir", no_folder)
    monkeypatch.setattr(osplatform.ctypes.util, "find_library", nothing)
    monkeypatch.setattr(osplatform.ctypes, "CDLL", cdll)
    assert osplatform.load_library("bluray", "install libbluray") is LIB
    assert tried == ["libbluray-4.dll", "bluray-4.dll"]


def test_load_library_prefers_the_system_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    tried: list[str] = []

    def found(name: str) -> str | None:
        return "libbluray.so.4.1.0"

    def cdll(name: str) -> ctypes.CDLL:
        tried.append(name)
        return LIB

    # Linux and macOS: on Windows the bare names go first (#224)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform.ctypes.util, "find_library", found)
    monkeypatch.setattr(osplatform.ctypes, "CDLL", cdll)
    assert osplatform.load_library("bluray", "apt install libbluray2") is LIB
    assert tried == ["libbluray.so.4.1.0"]


def test_load_library_raises_with_the_advice_when_nothing_works(
        monkeypatch: pytest.MonkeyPatch) -> None:
    def nothing(name: str) -> str | None:
        return None

    def cdll(name: str) -> ctypes.CDLL:
        raise OSError("not found")

    monkeypatch.setattr(osplatform.ctypes.util, "find_library", nothing)
    monkeypatch.setattr(osplatform.ctypes, "CDLL", cdll)
    with pytest.raises(OSError, match=r"libbluray not found .*apt install libbluray2"):
        osplatform.load_library("bluray", "apt install libbluray2")


def _no_library(name: str) -> str | None:
    return None


def _windows_library_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                         files: list[str]) -> tuple[Path, list[str], list[str]]:
    """A fake <Program Files>\\Spinema\\dll with these files; records what is
    added to the DLL search path and what is loaded."""
    dll = tmp_path / "Spinema" / "dll"
    dll.mkdir(parents=True)
    for f in files:
        (dll / f).touch()
    added: list[str] = []
    loaded: list[str] = []

    def add_dll_directory(path: str) -> object:
        added.append(path)
        return object()

    def cdll(name: str) -> ctypes.CDLL:
        loaded.append(name)
        return LIB

    monkeypatch.setattr(osplatform, "MACOS", False)
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(osplatform, "_dll_directories", {})
    monkeypatch.setenv("PROGRAMW6432", str(tmp_path))
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path / "no-x86"))
    monkeypatch.setattr(osplatform.os, "add_dll_directory", add_dll_directory, raising=False)
    def nothing(name: str) -> str | None:
        return None

    monkeypatch.setattr(osplatform.ctypes.util, "find_library", nothing)
    monkeypatch.setattr(osplatform.ctypes, "CDLL", cdll)
    return dll, added, loaded


def test_library_dir_on_windows_is_in_the_install_dir(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setenv("PROGRAMW6432", str(tmp_path))
    assert osplatform.library_dir() == tmp_path / "Spinema" / "dll"
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    assert osplatform.library_dir() is None


def test_load_library_on_windows_preloads_what_libbluray_loads_by_name(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Python ignores PATH for DLLs (only add_dll_directory), and libbluray loads
    # libaacs/libbdplus/libmmbd64 itself only from python.exe's folder or System32:
    # loaded first from our folder, libbluray gets them by module name (#207)
    dll, added, loaded = _windows_library_dir(
        monkeypatch, tmp_path, ["libaacs.dll", "libbdplus.dll", "libbluray-4.dll"])
    assert osplatform.load_library("bluray", "install libbluray") is LIB
    assert added == [str(dll)]
    assert loaded == [str(dll / "libaacs.dll"), str(dll / "libbdplus.dll"), "libbluray-4.dll"]


def test_load_library_on_windows_preloads_libdvdcss_for_libdvdread(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dll, _, loaded = _windows_library_dir(
        monkeypatch, tmp_path, ["libdvdcss-2.dll", "libdvdread-8.dll"])
    osplatform.load_library("dvdread", "install libdvdread")
    assert loaded == [str(dll / "libdvdcss-2.dll"), "libdvdread-8.dll"]


def test_load_library_on_windows_adds_the_folder_once(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # bluray.py and dvd.py both load: one search-path entry, kept alive for the process
    dll, added, _ = _windows_library_dir(monkeypatch, tmp_path, ["libbluray-4.dll"])
    osplatform.load_library("bluray", "install libbluray")
    osplatform.load_library("dvdread", "install libdvdread")
    assert added == [str(dll)]


def test_load_library_on_windows_without_the_folder_uses_the_system_lookup(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # a developer's own DLLs (e.g. next to python.exe) still work without an install
    _, added, loaded = _windows_library_dir(monkeypatch, tmp_path, [])
    monkeypatch.setenv("PROGRAMW6432", str(tmp_path / "elsewhere"))
    osplatform.load_library("bluray", "install libbluray")
    assert added == []
    assert loaded == ["libbluray-4.dll"]


def test_load_library_on_windows_prefers_our_folder_over_path(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # #224: find_library searches PATH on Windows; another media app's bluray.dll
    # there must not win over <Program Files>\Spinema\dll. The bare names resolve
    # through add_dll_directory (and System32), never PATH: they go first
    _, _, loaded = _windows_library_dir(monkeypatch, tmp_path, ["libbluray-4.dll"])

    def on_path(name: str) -> str | None:
        return "C:\\Other\\bluray.dll"

    monkeypatch.setattr(osplatform.ctypes.util, "find_library", on_path)
    osplatform.load_library("bluray", "install libbluray")
    assert loaded == ["libbluray-4.dll"]


def test_load_library_on_windows_falls_back_to_path_last(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # a developer's DLLs only on PATH, no install: still found, after every bare name
    _, _, loaded = _windows_library_dir(monkeypatch, tmp_path, [])
    monkeypatch.setenv("PROGRAMW6432", str(tmp_path / "elsewhere"))

    def on_path(name: str) -> str | None:
        return "C:\\Dev\\bluray.dll"

    def cdll(name: str) -> ctypes.CDLL:
        loaded.append(name)
        if name != "C:\\Dev\\bluray.dll":
            raise OSError("not found")
        return LIB

    monkeypatch.setattr(osplatform.ctypes.util, "find_library", on_path)
    monkeypatch.setattr(osplatform.ctypes, "CDLL", cdll)
    assert osplatform.load_library("bluray", "install libbluray") is LIB
    assert loaded == [*osplatform._names("bluray"), "C:\\Dev\\bluray.dll"]


def test_load_library_on_windows_a_broken_companion_says_which(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # libaacs present but its libgcrypt missing: say so, not "the disc is encrypted" later
    _windows_library_dir(monkeypatch, tmp_path, ["libaacs.dll"])

    def cdll(name: str) -> ctypes.CDLL:
        raise OSError("[WinError 126] The specified module could not be found")

    monkeypatch.setattr(osplatform.ctypes, "CDLL", cdll)
    with pytest.raises(OSError, match=r"libaacs\.dll cannot be loaded: \[WinError 126\]"):
        osplatform.load_library("bluray", "install libbluray")


def test_load_library_on_windows_a_broken_optional_companion_only_warns(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        caplog: pytest.LogCaptureFixture) -> None:
    # a broken libbdplus or MakeMKV must not take AACS-only discs down with it
    dll, _, loaded = _windows_library_dir(
        monkeypatch, tmp_path, ["libaacs.dll", "libbdplus.dll", "libbluray-4.dll"])

    def cdll(name: str) -> ctypes.CDLL:
        if name.endswith("libbdplus.dll"):
            raise OSError("[WinError 193] %1 is not a valid Win32 application")
        loaded.append(name)
        return LIB

    monkeypatch.setattr(osplatform.ctypes, "CDLL", cdll)
    assert osplatform.load_library("bluray", "install libbluray") is LIB
    assert loaded == [str(dll / "libaacs.dll"), "libbluray-4.dll"]
    assert "libbdplus.dll cannot be loaded, going on without it" in caplog.text


def _makemkv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    makemkv = tmp_path / "x86" / "MakeMKV"
    makemkv.mkdir(parents=True)
    (makemkv / "libmmbd64.dll").touch()
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path / "x86"))
    monkeypatch.setattr(osplatform, "_makemkv_loaded", set[Path]())
    return makemkv / "libmmbd64.dll"


def test_load_library_on_windows_leaves_makemkv_alone(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # not loaded with libbluray: libbluray would fall back to it while libaacs
    # is tried, and a never-activated MakeMKV hangs there (#207)
    dll, _, loaded = _windows_library_dir(
        monkeypatch, tmp_path, ["libaacs.dll", "libbluray-4.dll"])
    _makemkv(monkeypatch, tmp_path)
    monkeypatch.delenv("LIBAACS_PATH", raising=False)
    osplatform.load_library("bluray", "install libbluray")
    assert loaded == [str(dll / "libaacs.dll"), "libbluray-4.dll"]


def test_load_library_on_windows_loads_makemkv_in_its_subprocess(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # a pipeline subprocess for a disc MakeMKV opened gets LIBAACS_PATH=libmmbd64
    dll, _, loaded = _windows_library_dir(
        monkeypatch, tmp_path, ["libaacs.dll", "libbluray-4.dll"])
    mmbd = _makemkv(monkeypatch, tmp_path)
    monkeypatch.setenv("LIBAACS_PATH", osplatform.makemkv_module())
    osplatform.load_library("bluray", "install libbluray")
    assert loaded == [str(dll / "libaacs.dll"), str(mmbd), "libbluray-4.dll"]


def test_makemkv_module_is_the_name_of_the_file_on_windows(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # libbluray adds ".dll" to LIBAACS_PATH and LIBBDPLUS_PATH: with "libmmbd" it
    # found nothing and went on with libaacs and libbdplus, in silence (#289)
    _windows_library_dir(monkeypatch, tmp_path, [])
    assert osplatform.makemkv_module() == _makemkv(monkeypatch, tmp_path).stem


def test_makemkv_module_elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    assert osplatform.makemkv_module() == "libmmbd"


def test_load_makemkv_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, _, loaded = _windows_library_dir(monkeypatch, tmp_path, [])
    mmbd = _makemkv(monkeypatch, tmp_path)
    osplatform.load_makemkv()
    osplatform.load_makemkv()
    assert loaded == [str(mmbd)]


def test_load_makemkv_not_installed_does_nothing(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, _, loaded = _windows_library_dir(monkeypatch, tmp_path, [])
    osplatform.load_makemkv()
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    osplatform.load_makemkv()
    assert loaded == []


def test_has_library_mmbd_on_windows_looks_in_makemkv_folder(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(osplatform, "LINUX", False)
    monkeypatch.setenv("PROGRAMW6432", str(tmp_path / "pf"))
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path / "x86"))
    monkeypatch.setattr(osplatform.ctypes.util, "find_library", _no_library)
    assert osplatform.has_library("mmbd") is False
    (tmp_path / "x86" / "MakeMKV").mkdir(parents=True)
    (tmp_path / "x86" / "MakeMKV" / "libmmbd64.dll").touch()
    assert osplatform.has_library("mmbd") is True


def test_has_library_found_by_the_system_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    def found(name: str) -> str | None:
        return "libmmbd.so.0"

    # Linux's lookup, tested wherever this runs (Windows looks in MakeMKV's folder)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform.ctypes.util, "find_library", found)
    assert osplatform.has_library("mmbd") is True


def test_has_library_falls_back_to_the_known_path(monkeypatch: pytest.MonkeyPatch) -> None:
    known = "/usr/lib/libmmbd.so.0"

    def nothing(name: str) -> str | None:
        return None

    def exists(self: Path) -> bool:
        return self == Path(known)

    # the /usr/lib fallback and its .so name are Linux's own, tested regardless
    # of where this runs
    monkeypatch.setattr(osplatform, "LINUX", True)
    monkeypatch.setattr(osplatform, "MACOS", False)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform.sys, "platform", "linux")
    monkeypatch.setattr(osplatform.ctypes.util, "find_library", nothing)
    monkeypatch.setattr(osplatform.Path, "exists", exists)
    assert osplatform.has_library("mmbd") is True


def test_has_library_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    def nothing(name: str) -> str | None:
        return None

    def missing(self: Path) -> bool:
        return False

    monkeypatch.setattr(osplatform.ctypes.util, "find_library", nothing)
    monkeypatch.setattr(osplatform.Path, "exists", missing)
    assert osplatform.has_library("mmbd") is False


def test_default_temp_dir_is_slash_tmp_on_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    # macOS sets TMPDIR itself; drop it so the plain default is what is checked here
    monkeypatch.delenv("TMPDIR", raising=False)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    assert default_temp_dir() == "/tmp"                       # noqa: S108


def test_default_temp_dir_on_windows_uses_temp_env(monkeypatch: pytest.MonkeyPatch,
                                                    tmp_path: Path) -> None:
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setenv("TEMP", str(tmp_path))
    assert default_temp_dir() == str(tmp_path)


def test_default_temp_dir_on_windows_falls_back_to_appdata_local_temp(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.delenv("TEMP", raising=False)
    assert default_temp_dir() == str(Path.home() / "AppData" / "Local" / "Temp")


def test_default_program_log_under_xdg_state_home(monkeypatch: pytest.MonkeyPatch,
                                                   tmp_path: Path) -> None:
    # the XDG path is Linux's own (macOS always takes ~/Library/Logs), tested
    # regardless of where this runs
    monkeypatch.setattr(osplatform, "MACOS", False)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert default_program_log() == tmp_path / "spinema" / "spinema.log"


def test_default_program_log_falls_back_to_dot_local_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    assert default_program_log() == Path.home() / ".local" / "state" / "spinema" \
        / "spinema.log"


def test_default_program_log_on_windows_under_localappdata(monkeypatch: pytest.MonkeyPatch,
                                                            tmp_path: Path) -> None:
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert default_program_log() == tmp_path / "spinema" / "spinema.log"


def test_default_program_log_on_windows_falls_back_to_appdata_local(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert default_program_log() == Path.home() / "AppData" / "Local" / "spinema" \
        / "spinema.log"


def test_default_mount_point_on_linux_is_inside_the_installed_share(
        monkeypatch: pytest.MonkeyPatch) -> None:
    # the .deb and install.sh create /srv/spinema: spinema mounts Disks inside it (#196)
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    assert osplatform.default_mount_point() == "/srv/spinema/Disks"


def test_default_mount_point_on_windows_is_below_the_shared_folder(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # the installer shares <install dir>\share as "Spinema" and lets the user
    # write there: the mount folder goes below it, never shared itself (#102)
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.delenv("PROGRAMW6432", raising=False)
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path))
    assert osplatform.default_mount_point() == str(tmp_path / "Spinema" / "share" / "Disks")


def test_default_mount_point_on_windows_without_programfiles(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.delenv("PROGRAMW6432", raising=False)
    monkeypatch.delenv("PROGRAMFILES", raising=False)
    assert osplatform.default_mount_point() == str(
        Path("C:\\Program Files") / "Spinema" / "share" / "Disks")


def test_default_mount_point_on_windows_ignores_a_32_bit_python(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # a 32-bit Python on 64-bit Windows sees "Program Files (x86)" in PROGRAMFILES;
    # PROGRAMW6432 is the 64-bit folder the installer shares, for every bitness (#209)
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setenv("PROGRAMW6432", str(tmp_path / "Program Files"))
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path / "Program Files (x86)"))
    assert osplatform.default_mount_point() == str(
        tmp_path / "Program Files" / "Spinema" / "share" / "Disks")


def test_fuse_creates_the_mount_point_only_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    # WinFsp makes the mount folder itself (a junction) and deletes it on
    # unmount; libfuse mounts on a folder that exists already
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    assert osplatform.fuse_creates_mount_point()
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    assert not osplatform.fuse_creates_mount_point()


def test_fuse_library_on_linux_is_libfuse3(monkeypatch: pytest.MonkeyPatch) -> None:
    # mfusepy prefers libfuse 2 when both are installed: libfuse3 is named
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    def find(name: str) -> str:
        return "libfuse3.so.4" if name == "fuse3" else "libfuse.so.2"

    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform.ctypes.util, "find_library", find)
    assert osplatform.fuse_library() == "libfuse3.so.4"


def test_fuse_library_missing_on_linux_is_an_import_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform.ctypes.util, "find_library", Mock(return_value=None))
    with pytest.raises(ImportError, match="libfuse3 not found"):
        osplatform.fuse_library()


def test_fuse_library_on_windows_is_left_to_mfusepy(monkeypatch: pytest.MonkeyPatch) -> None:
    # mfusepy finds WinFsp's DLL itself, from the registry
    find = Mock()
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(osplatform.ctypes.util, "find_library", find)
    assert osplatform.fuse_library() is None
    find.assert_not_called()


def test_fuse_owner_on_windows_is_the_mounting_user(monkeypatch: pytest.MonkeyPatch) -> None:
    # WinFsp: -1 is the user who mounts (any other uid maps to some SID, 0 to
    # S-1-5-0 and -1 in getattr to "nobody", checked on Windows 11)
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    assert osplatform.fuse_owner() == (-1, -1)


def test_fuse_owner_on_linux_is_this_user(monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform == "win32":    # in the body: pyright narrows on it, not on skipif
        pytest.skip("os.getuid is POSIX only")
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    assert osplatform.fuse_owner() == (os.getuid(), os.getgid())


def test_force_unmount_on_linux_is_a_lazy_fusermount3(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    run = Mock()
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform.subprocess, "run", run)
    osplatform.force_unmount("/srv/spinema/Disks")
    run.assert_called_once_with(["fusermount3", "-u", "-z", "/srv/spinema/Disks"], check=False)


def test_force_unmount_on_windows_runs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    # WinFsp has no fusermount3: its volume goes when the process ends
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    run = Mock()
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(osplatform.subprocess, "run", run)
    osplatform.force_unmount("C:\\Program Files\\Spinema\\share\\Disks")
    run.assert_not_called()


@pytest.mark.parametrize(("windows", "expected", "unexpected"), [
    (True, "install WinFsp", "fuse3"),
    (False, "install fuse3", "WinFsp"),
])
def test_fuse_install_hint(monkeypatch: pytest.MonkeyPatch, windows: bool,
                           expected: str, unexpected: str) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    monkeypatch.setattr(osplatform, "WINDOWS", windows)
    hint = osplatform.fuse_install_hint("samba")
    assert expected in hint and unexpected not in hint
    assert hint.endswith("or use --share dlna")
    assert ("scripts/install.sh --share samba" in hint) is not windows


@pytest.mark.parametrize(("windows", "expected"), [(False, "239.255.255.250"),
                                                   (True, "0.0.0.0")])  # noqa: S104
def test_multicast_bind_address(monkeypatch: pytest.MonkeyPatch, windows: bool,
                                expected: str) -> None:
    # Linux: bound to the group, the socket gets only multicast. Windows cannot
    # bind a multicast address (WinError 10049, checked on Windows 11)
    monkeypatch.setattr(osplatform, "WINDOWS", windows)
    assert osplatform.multicast_bind_address("239.255.255.250") == expected


def _fake_volume_information(label: str, ok: bool = True) -> SimpleNamespace:
    roots: list[str] = []

    def get_volume_information_w(root: str, buf: ctypes.Array[ctypes.c_wchar], size: int,
                                 *_a: object) -> bool:
        roots.append(root)
        assert size == len(buf)
        buf.value = label
        return ok

    return SimpleNamespace(GetVolumeInformationW=get_volume_information_w, roots=roots)


@pytest.mark.parametrize("device", ["E:", "e:", "E:\\", "E:/"])
def test_volume_label_on_windows_reads_the_drive_root(monkeypatch: pytest.MonkeyPatch,
                                                      device: str) -> None:
    # #217: libbluray reads "E:" as a folder and leaves udf_volume_id empty
    fake = _fake_volume_information("PREDATOR_2_F4")
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(osplatform, "kernel32", fake)
    assert osplatform.volume_label(device) == "PREDATOR_2_F4"
    assert fake.roots == [f"{device[0]}:\\"]


def test_volume_label_on_windows_failure_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(osplatform, "kernel32", _fake_volume_information("junk", ok=False))
    assert osplatform.volume_label("E:") == ""


@pytest.mark.parametrize("path", [r"C:\discs\predator.iso", r"C:\discs\PREDATOR", "\\\\.\\E:"])
def test_volume_label_on_windows_only_for_a_drive_letter(monkeypatch: pytest.MonkeyPatch,
                                                         path: str) -> None:
    # an image or a folder lives on another volume: its label is not the disc's
    fake = _fake_volume_information("WINDOWS_C")
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(osplatform, "kernel32", fake)
    assert osplatform.volume_label(path) == ""
    assert fake.roots == []


def test_volume_label_elsewhere_is_left_to_the_disc_libraries(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform, "kernel32", None)
    assert osplatform.volume_label("/dev/sr0") == ""


def _never_mounted(_device: str) -> bool:
    return False


def _always_mounted(_device: str) -> bool:
    return True


@pytest.mark.skipif(sys.platform == "win32", reason="fcntl is POSIX only")
def test_eject_linux_sends_cdromeject(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    calls: list[int] = []

    def ioctl(fd: int, request: int, arg: int = 0) -> int:
        calls.append(request)
        return 0

    device = tmp_path / "sr0"
    device.touch()
    monkeypatch.setattr(osplatform, "LINUX", True)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform, "fcntl", SimpleNamespace(ioctl=ioctl))
    monkeypatch.setattr(osplatform, "_mounted", _never_mounted)
    assert osplatform.eject(str(device)) is True
    # the door unlocked first, as util-linux's eject does: a lock left by the mount
    # (or by libbluray) makes CDROMEJECT succeed without opening the tray (seen on KDE)
    assert calls == [0x5329, 0x5309]                       # CDROM_LOCKDOOR 0, CDROMEJECT


@pytest.mark.skipif(sys.platform == "win32", reason="fcntl is POSIX only")
def test_eject_linux_unmounts_the_desktops_automount_first(monkeypatch: pytest.MonkeyPatch,
                                                           tmp_path: Path) -> None:
    """A desktop mounts a data disc by itself (udisks): while it is mounted the
    kernel keeps the tray locked and CDROMEJECT does nothing (seen on KDE)."""
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    order: list[str] = []
    device = tmp_path / "sr0"
    device.touch()
    monkeypatch.setattr(osplatform, "LINUX", True)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform, "_mounted", _always_mounted)
    monkeypatch.setattr(osplatform, "fcntl",
                        SimpleNamespace(ioctl=lambda *_a: order.append("ioctl") or 0))  # pyright: ignore[reportUnknownLambdaType]

    def run(args: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        order.append(" ".join(args))
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(osplatform.subprocess, "run", run)
    assert osplatform.eject(str(device)) is True
    assert order == [f"udisksctl unmount --no-user-interaction -b {device}", "ioctl", "ioctl"]


@pytest.mark.skipif(sys.platform == "win32", reason="fcntl is POSIX only")
def test_eject_linux_still_mounted_is_false(monkeypatch: pytest.MonkeyPatch,
                                            tmp_path: Path) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    device = tmp_path / "sr0"
    device.touch()
    monkeypatch.setattr(osplatform, "LINUX", True)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform, "_mounted", _always_mounted)

    def run(args: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 1)       # busy, or no udisks

    monkeypatch.setattr(osplatform.subprocess, "run", run)
    assert osplatform.eject(str(device)) is False


def test_mounted_reads_the_mount_table(tmp_path: Path) -> None:
    mounts = tmp_path / "mounts"
    mounts.write_text("/dev/sr0 /run/media/u/BLADE_RUNNER udf ro 0 0\n"
                      "proc /proc proc rw 0 0\n", encoding="utf-8")
    assert osplatform._mounted("/dev/sr0", mounts) is True
    assert osplatform._mounted("/dev/sr1", mounts) is False
    assert osplatform._mounted("/dev/sr0", tmp_path / "missing") is False


@pytest.mark.skipif(sys.platform == "win32", reason="fcntl is POSIX only")
def test_eject_linux_failure_is_false(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)  # a Linux run on any host, the macOS runner too
    def fail(fd: int, request: int, arg: int = 0) -> int:
        raise OSError("drive busy")

    device = tmp_path / "sr0"
    device.touch()
    monkeypatch.setattr(osplatform, "LINUX", True)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform, "fcntl", SimpleNamespace(ioctl=fail))
    monkeypatch.setattr(osplatform, "_mounted", _never_mounted)
    assert osplatform.eject(str(device)) is False
    assert osplatform.eject(str(tmp_path / "missing")) is False


def test_eject_windows_sends_eject_media(monkeypatch: pytest.MonkeyPatch) -> None:
    codes: list[int] = []

    def device_io_control(_handle: int, code: int, *_a: object) -> bool:
        codes.append(code)
        return True

    fake = _fake_kernel32(ok=True)
    fake.DeviceIoControl = device_io_control
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setattr(osplatform, "kernel32", fake)
    assert osplatform.eject("D:") is True
    # lock, dismount, allow removal, eject: Explorer's mount locks the tray too
    assert codes == [0x90018, 0x90020, 0x2D4804, 0x2D4808]
    assert fake.calls.opened == ["\\\\.\\D:"]
    assert fake.calls.closed == [1]


@pytest.mark.parametrize("handle", [None, 0, -1, 2**64 - 1, 2**32 - 1])
def test_eject_windows_cannot_open_is_false(monkeypatch: pytest.MonkeyPatch,
                                            handle: int | None) -> None:
    """CreateFileW's HANDLE comes back from ctypes as None (NULL) or as the
    unsigned INVALID_HANDLE_VALUE, never as -1."""
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    fake = _fake_kernel32(handle=handle)  # pyright: ignore[reportArgumentType]
    monkeypatch.setattr(osplatform, "kernel32", fake)
    assert osplatform.eject("D:") is False
    assert fake.calls.closed == []


def test_config_dir_under_xdg_config_home(monkeypatch: pytest.MonkeyPatch,
                                          tmp_path: Path) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert osplatform.default_config_dir() == tmp_path / "spinema"
    monkeypatch.delenv("XDG_CONFIG_HOME")
    assert osplatform.default_config_dir() == Path.home() / ".config" / "spinema"


def test_config_dir_on_windows_under_appdata(monkeypatch: pytest.MonkeyPatch,
                                             tmp_path: Path) -> None:
    monkeypatch.setattr(osplatform, "WINDOWS", True)
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert osplatform.default_config_dir() == tmp_path / "spinema"


# ---- FUSE on macOS: macFUSE (#296) ------------------------------------------------------


@pytest.fixture
def macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "MACOS", True)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform, "LINUX", False)


@pytest.mark.usefixtures("macos")
def test_default_mount_point_on_macos_is_in_the_home_folder(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """/srv cannot exist on macOS (a read-only system volume) and a mount point
    must be a folder the user owns: Disks inside ~/Spinema, which File Sharing can share."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert osplatform.default_mount_point() == str(tmp_path / "Spinema" / "Disks")


@pytest.mark.usefixtures("macos")
def test_fuse_library_on_macos_is_left_to_mfusepy(monkeypatch: pytest.MonkeyPatch) -> None:
    """macFUSE ships libfuse 2 (libfuse.2.dylib, in /usr/local/lib) and mfusepy finds
    it by itself (seen on macOS 14): no library is named, nothing raises."""
    find = Mock()
    monkeypatch.setattr(osplatform.ctypes.util, "find_library", find)
    assert osplatform.fuse_library() is None
    find.assert_not_called()


@pytest.mark.usefixtures("macos")
def test_force_unmount_on_macos_is_umount_force(monkeypatch: pytest.MonkeyPatch) -> None:
    run = Mock()
    monkeypatch.setattr(osplatform.subprocess, "run", run)
    osplatform.force_unmount("/Users/u/Spinema/Disks")
    run.assert_called_once_with(["umount", "-f", "/Users/u/Spinema/Disks"], check=False,
                                timeout=30)


@pytest.mark.usefixtures("macos")
def test_force_unmount_on_macos_does_not_wait_for_a_hung_umount(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """With the FUSE daemon not answering, `umount -f` hung over 60 s (macOS 14): the
    shutdown goes on after the bound instead of freezing."""
    run = Mock(side_effect=osplatform.subprocess.TimeoutExpired("umount", 30))
    monkeypatch.setattr(osplatform.subprocess, "run", run)
    osplatform.force_unmount("/Users/u/Spinema/Disks")        # no exception
    run.assert_called_once()


@pytest.mark.usefixtures("macos")
def test_fuse_install_hint_on_macos_names_macfuse_and_the_approval() -> None:
    hint = osplatform.fuse_install_hint("samba")
    assert hint.startswith(
        "install macFUSE (https://macfuse.github.io), allow its system extension")
    assert "Privacy & Security" in hint            # the kernel extension must be allowed
    assert hint.endswith("or use --share dlna")
    assert "fuse3" not in hint and "WinFsp" not in hint


@pytest.mark.parametrize(("name", "expected"), [
    ("macos", "umount -f /m"),
    ("linux", "fusermount3 -u /m"),
])
def test_unmount_hint(monkeypatch: pytest.MonkeyPatch, name: str, expected: str) -> None:
    monkeypatch.setattr(osplatform, "MACOS", name == "macos")
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    assert osplatform.unmount_hint("/m") == expected


@pytest.mark.parametrize(("name", "expected"), [("macos", True), ("linux", False)])
def test_fuse_loop_ends_by_unmount_on_macos_only(monkeypatch: pytest.MonkeyPatch,
                                                 name: str, expected: bool) -> None:
    monkeypatch.setattr(osplatform, "MACOS", name == "macos")
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    assert osplatform.fuse_loop_ends_by_unmount() is expected


# ---- the macOS branches of the paths and library names (#97) ------------------------------


@pytest.mark.usefixtures("macos")
def test_default_temp_dir_on_macos_is_tmpdir_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TMPDIR", "/var/folders/ab/cd/T/")
    assert default_temp_dir() == "/var/folders/ab/cd/T/"


@pytest.mark.usefixtures("macos")
def test_default_temp_dir_on_macos_falls_back_to_slash_tmp(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TMPDIR", raising=False)
    assert default_temp_dir() == "/tmp"                       # noqa: S108


@pytest.mark.usefixtures("macos")
def test_default_program_log_on_macos_is_under_library_logs(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """~/Library/Logs is where macOS keeps an app's logs (Console.app shows them);
    the Linux state folder and XDG_STATE_HOME are not used."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert default_program_log() == tmp_path / "Library" / "Logs" / "spinema" / "spinema.log"


@pytest.mark.usefixtures("macos")
@pytest.mark.parametrize(("name", "expected"), [
    ("bluray", ["libbluray.4.dylib", "libbluray.2.dylib", "libbluray.dylib"]),
    ("dvdread", ["libdvdread.8.dylib", "libdvdread.4.dylib", "libdvdread.dylib"]),
    ("mmbd", ["libmmbd.0.dylib", "libmmbd.dylib"]),
    ("aacs", ["libaacs.dylib"]),                    # no known versions: only the plain name
])
def test_library_names_on_macos_are_dylibs_newest_first(name: str, expected: list[str]) -> None:
    assert osplatform._names(name) == expected  # pyright: ignore[reportPrivateUsage]


def test_the_macos_cases_leave_linux_and_windows_names_alone(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    assert osplatform._names("bluray") == ["libbluray.so.4", "libbluray.so.2"]  # pyright: ignore[reportPrivateUsage]


# ---- what the user reads for a drive (#311) ----------------------------------------

_PATH_A = "IOService:/AppleACPIPlatformExpert/PCI0@0/AppleACPIPCI/SATA@1F,2/IODVDServices"
_PATH_B = "IOService:/AppleACPIPlatformExpert/PCI0@0/AppleACPIPCI/XHC1@14/IODVDServices"


def test_a_drive_is_shown_by_vendor_and_product() -> None:
    names = osplatform.display_names([_PATH_A], {_PATH_A: ("HL-DT-ST ", " BD-RE  WH16NS60")})
    assert names == {_PATH_A: "HL-DT-ST BD-RE WH16NS60"}


def test_a_drive_without_vendor_and_product_keeps_its_path() -> None:
    assert osplatform.display_names([_PATH_A], {}) == {_PATH_A: _PATH_A}
    assert osplatform.display_names([_PATH_A], {_PATH_A: ("", "  ")}) == {_PATH_A: _PATH_A}
    # one of the two read: still better than 250 characters of IOKit path
    assert osplatform.display_names([_PATH_A], {_PATH_A: ("", "BD-RE")}) == {_PATH_A: "BD-RE"}


def test_two_identical_drives_are_told_apart() -> None:
    same = ("ASUS", "BW-16D1HT")
    names = osplatform.display_names([_PATH_B, _PATH_A], {_PATH_A: same, _PATH_B: same})
    # numbered in the order of the drives, which is list_drives()'s sorted one
    assert names == {_PATH_B: "ASUS BW-16D1HT", _PATH_A: "ASUS BW-16D1HT (2)"}


def test_drive_names_elsewhere_are_the_drives_themselves(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)
    monkeypatch.setattr(osplatform, "_io_kit_drive_products", Mock(side_effect=AssertionError))
    assert osplatform.drive_names(["/dev/sr0", "D:"]) == {"/dev/sr0": "/dev/sr0", "D:": "D:"}


def test_drive_names_on_macos_read_io_kit_and_survive_its_failure(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "MACOS", True)
    monkeypatch.setattr(osplatform, "_io_kit_drive_products",
                        lambda: {_PATH_A: ("QEMU", "QEMU CD-ROM")})
    assert osplatform.drive_names([_PATH_A, "/dev/disk4"]) == {
        _PATH_A: "QEMU QEMU CD-ROM", "/dev/disk4": "/dev/disk4"}
    monkeypatch.setattr(osplatform, "_io_kit_drive_products", Mock(side_effect=OSError("no IOKit")))
    assert osplatform.drive_names([_PATH_A]) == {_PATH_A: _PATH_A}


# ---- a pipeline stage's stdout: BrokenPipeError on every OS (#356) -------------------

SRC = Path(osplatform.__file__).resolve().parent


def test_stage_output_is_stdout_buffer_where_writes_are_epipe_already(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """POSIX: a write to a pipe with no reader is EPIPE already, so a stage's
    output is sys.stdout.buffer as it is (#356)."""
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    assert osplatform.stage_output() is sys.stdout.buffer


def test_stage_output_on_windows_delivers_every_byte_until_the_reader_exits() -> None:
    """A real child with WINDOWS=True, writing more than one buffer through
    stage_output(), flushing and pointing fd 1 at /dev/null as the readers do at
    exit: every byte must reach the parent (#356)."""
    code = (
        "import os, sys\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "import osplatform\n"
        "osplatform.WINDOWS = True\n"
        "out = osplatform.stage_output()\n"
        "out.write(b'x' * 100000)\n"         # more than one buffer, more than one pipeful
        "out.write(b'y' * 100000)\n"
        "out.flush()\n"
        "os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())\n"
    )
    read_fd, write_fd = os.pipe()
    child = subprocess.Popen([sys.executable, "-c", code], stdout=write_fd)
    os.close(write_fd)
    received = b""
    while chunk := os.read(read_fd, 65536):
        received += chunk
    os.close(read_fd)
    assert child.wait(10) == 0
    assert received == b"x" * 100000 + b"y" * 100000


def test_stage_output_on_windows_turns_einval_into_broken_pipe() -> None:
    """The C runtime on Windows maps the pipe's ERROR_NO_DATA to EINVAL, not EPIPE:
    the stage's writer turns that errno into BrokenPipeError on write, writelines and
    flush, and lets any other OSError through unchanged (#356)."""

    class Einval:
        def write(self, b: bytes) -> int:
            raise OSError(errno.EINVAL, "Invalid argument")

        def writelines(self, lines: Iterable[bytes]) -> None:
            raise OSError(errno.EINVAL, "Invalid argument")

        def flush(self) -> None:
            raise OSError(errno.EINVAL, "Invalid argument")

    out = osplatform._StageOutput(cast(BinaryIO, Einval()))
    with pytest.raises(BrokenPipeError):
        out.write(b"x")
    with pytest.raises(BrokenPipeError):
        out.writelines([b"x"])
    with pytest.raises(BrokenPipeError):
        out.flush()

    class Eacces:
        def write(self, b: bytes) -> int:
            raise OSError(errno.EACCES, "Permission denied")

        def writelines(self, lines: Iterable[bytes]) -> None:
            raise OSError(errno.EACCES, "Permission denied")

        def flush(self) -> None:
            raise OSError(errno.EACCES, "Permission denied")

    out = osplatform._StageOutput(cast(BinaryIO, Eacces()))
    with pytest.raises(OSError, match="Permission denied") as exc:
        out.write(b"x")
    assert exc.value.errno == errno.EACCES and not isinstance(exc.value, BrokenPipeError)
    with pytest.raises(OSError, match="Permission denied"):
        out.flush()


# --- the desktop's dark mode (#284) -------------------------------------------

def test_portal_color_scheme_asks_the_xdg_portal(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:  # noqa: ANN401
        calls.append(cmd)
        assert cmd[:2] == ["gdbus", "call"]
        assert "color-scheme" in cmd
        return SimpleNamespace(stdout="(uint32 1,)")

    fake = SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired)
    monkeypatch.setattr(osplatform, "subprocess", fake)
    assert osplatform._portal_color_scheme() == "(uint32 1,)"
    assert len(calls) == 1


def test_portal_color_scheme_failure_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_gdbus(cmd: list[str], **kwargs: Any) -> SimpleNamespace:  # noqa: ANN401
        raise OSError("no gdbus")

    def too_slow(cmd: list[str], **kwargs: Any) -> SimpleNamespace:  # noqa: ANN401
        raise subprocess.TimeoutExpired(cmd, 2)

    fake = SimpleNamespace(run=no_gdbus, TimeoutExpired=subprocess.TimeoutExpired)
    monkeypatch.setattr(osplatform, "subprocess", fake)
    assert osplatform._portal_color_scheme() == ""
    fake = SimpleNamespace(run=too_slow, TimeoutExpired=subprocess.TimeoutExpired)
    monkeypatch.setattr(osplatform, "subprocess", fake)
    assert osplatform._portal_color_scheme() == ""


def test_desktop_dark_when_the_portal_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "LINUX", True)
    monkeypatch.setattr(osplatform, "_portal_color_scheme", lambda: "(uint32 1,)")
    assert osplatform.desktop_dark() is True
    monkeypatch.setattr(osplatform, "_portal_color_scheme", lambda: "(uint32 0,)")
    assert osplatform.desktop_dark() is False


def test_desktop_dark_any_failure_or_timeout_is_light(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "LINUX", True)
    monkeypatch.setattr(osplatform, "_portal_color_scheme", lambda: "")
    assert osplatform.desktop_dark() is False


def test_desktop_dark_not_asked_off_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows (and macOS) keep the native look: the portal is not asked there."""
    def boom() -> str:
        raise AssertionError("asked on a non-Linux system")

    monkeypatch.setattr(osplatform, "LINUX", False)
    monkeypatch.setattr(osplatform, "_portal_color_scheme", boom)
    assert osplatform.desktop_dark() is False
