"""osplatform.py on macOS (#295): where the disc libraries are, MakeMKV's libmmbd
inside its app bundle, the library path dyld needs at launch, and the raw device
for a DVD. Every macOS branch runs here on any host, by flipping MACOS. What was
seen on a real macOS 14 (the bundle's file names, that dyld reads
DYLD_FALLBACK_LIBRARY_PATH only at launch, that a library with an absolute
install name is not found by its short name) is in docs/RESEARCH.md,
"macOS libraries"."""

import ctypes
import os
from collections.abc import Callable
from pathlib import Path

import pytest

import osplatform

BUNDLE = "/Applications/MakeMKV.app/Contents/lib"


def no_library(name: str) -> str | None:
    return None


def library_named(name: str) -> str | None:
    return "libbluray.dylib"


def folders(*paths: Path) -> Callable[[], tuple[Path, ...]]:
    def found() -> tuple[Path, ...]:
        return paths

    return found


def recorder(into: list[str]) -> Callable[..., None]:
    def record(path: str, *args: object, **kwargs: object) -> None:
        into.append(str(path))

    return record


def yes(path: str) -> bool:
    return True


def no(path: str) -> bool:
    return False


def tracker_of(tracker: osplatform._OpticalDisks) -> Callable[[], osplatform._OpticalDisks]:
    def get() -> osplatform._OpticalDisks:
        return tracker

    return get


@pytest.fixture
def mac(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(osplatform, "MACOS", True)
    monkeypatch.setattr(osplatform, "WINDOWS", False)
    monkeypatch.setattr(osplatform, "LINUX", False)
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def fake_bundle(tmp_path: Path, *names: str) -> Path:
    folder = tmp_path / "MakeMKV.app" / "Contents" / "lib"
    folder.mkdir(parents=True)
    for name in names:
        (folder / name).write_bytes(b"")
    return folder


def test_makemkv_library_prefers_the_new_build(mac: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bundle has libmmbd_new.dylib (x86_64 and arm64) and libmmbd_old.dylib
    (i386 and x86_64), and no libmmbd.dylib: only _new runs on Apple Silicon."""
    folder = fake_bundle(mac, "libmmbd_old.dylib", "libmmbd_new.dylib")
    monkeypatch.setattr(osplatform, "_mac_makemkv_folders", folders(folder))
    assert osplatform._makemkv_library() == folder / "libmmbd_new.dylib"
    (folder / "libmmbd_new.dylib").unlink()
    assert osplatform._makemkv_library() == folder / "libmmbd_old.dylib"


def test_makemkv_library_not_installed(mac: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "_mac_makemkv_folders", folders(mac / "nowhere"))
    assert osplatform._makemkv_library() is None
    assert osplatform.has_library("mmbd") is False


def test_makemkv_is_looked_for_in_the_system_and_the_user_applications(mac: Path) -> None:
    system, user = osplatform._mac_makemkv_folders()
    assert system == Path(BUNDLE)
    assert user == mac / "Applications" / "MakeMKV.app" / "Contents" / "lib"


def test_has_library_mmbd_is_the_bundle(mac: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = fake_bundle(mac, "libmmbd_new.dylib")
    monkeypatch.setattr(osplatform, "_mac_makemkv_folders", folders(folder))
    monkeypatch.setattr(osplatform.ctypes.util, "find_library", no_library)
    assert osplatform.has_library("mmbd") is True


def test_load_makemkv_loads_the_bundle_file(mac: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """libbluray then finds it by its install name, "libmmbd.dylib": loading it
    by its full path is what makes that name resolve (seen on macOS 14)."""
    folder = fake_bundle(mac, "libmmbd_new.dylib")
    monkeypatch.setattr(osplatform, "_mac_makemkv_folders", folders(folder))
    monkeypatch.setattr(osplatform, "_makemkv_loaded", set[Path]())
    loaded: list[str] = []
    monkeypatch.setattr(osplatform.ctypes, "CDLL", recorder(loaded))
    osplatform.load_makemkv()
    osplatform.load_makemkv()  # once
    assert loaded == [str(folder / "libmmbd_new.dylib")]


def test_load_library_tries_the_homebrew_folders(
    mac: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """find_library does not look in /opt/homebrew/lib: after the names, the files
    there (Apple Silicon), then /usr/local/lib (Intel)."""
    tried: list[str] = []

    def cdll(path: str, *args: object, **kwargs: object) -> object:
        tried.append(path)
        if path == "/opt/homebrew/lib/libbluray.4.dylib":
            return "the library"
        raise OSError(path)

    monkeypatch.setattr(osplatform.ctypes.util, "find_library", no_library)
    monkeypatch.setattr(osplatform.ctypes, "CDLL", cdll)
    assert osplatform.load_library("bluray", "brew install libbluray") == "the library"  # pyright: ignore[reportUnnecessaryComparison]
    assert tried == [
        "libbluray.4.dylib",
        "libbluray.2.dylib",
        "libbluray.dylib",
        "/opt/homebrew/lib/libbluray.4.dylib",
    ]


def test_load_library_failure_says_what_to_do(mac: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def cdll(path: str, *args: object, **kwargs: object) -> object:
        raise OSError(path)

    monkeypatch.setattr(osplatform.ctypes.util, "find_library", no_library)
    monkeypatch.setattr(osplatform.ctypes, "CDLL", cdll)
    with pytest.raises(OSError, match="brew install libbluray"):
        osplatform.load_library("bluray", "brew install libbluray")


def test_load_library_with_mmbd_chosen_loads_makemkv_first(
    mac: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pipeline subprocess started for a disc MakeMKV opened (LIBAACS_PATH=libmmbd)
    must have libmmbd loaded before libbluray looks for it."""
    calls: list[str] = []
    monkeypatch.setenv("LIBAACS_PATH", "libmmbd")

    def load_makemkv() -> None:
        calls.append("makemkv")

    monkeypatch.setattr(osplatform, "load_makemkv", load_makemkv)
    monkeypatch.setattr(osplatform.ctypes.util, "find_library", library_named)
    monkeypatch.setattr(osplatform.ctypes, "CDLL", recorder(calls))
    osplatform.load_library("bluray", "advice")
    assert calls[0] == "makemkv"


# ---- the library path dyld reads at launch -------------------------------------


def test_fallback_path_adds_homebrew_and_keeps_the_defaults() -> None:
    """DYLD_FALLBACK_LIBRARY_PATH replaces dyld's default ($HOME/lib:/usr/local/lib:
    /usr/lib), so the defaults are written out after /opt/homebrew/lib."""
    value = osplatform.mac_fallback_library_path({}, Path("/home/u"), yes)
    assert value == "/opt/homebrew/lib:/home/u/lib:/usr/local/lib:/usr/lib"


def test_fallback_path_keeps_what_the_user_set() -> None:
    value = osplatform.mac_fallback_library_path(
        {"DYLD_FALLBACK_LIBRARY_PATH": "/x:/y"}, Path("/home/u"), yes
    )
    assert value == "/opt/homebrew/lib:/x:/y"


def test_fallback_path_nothing_to_do() -> None:
    home = Path("/home/u")
    assert osplatform.mac_fallback_library_path({}, home, no) is None  # no Homebrew
    assert (
        osplatform.mac_fallback_library_path(
            {"DYLD_FALLBACK_LIBRARY_PATH": "/a:/opt/homebrew/lib"}, home, yes
        )
        is None
    )


def test_relaunch_with_the_library_path_once(mac: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """dyld reads the variable at launch, not from os.environ later (seen on macOS 14):
    the program starts itself again, once, with it set."""
    calls: list[tuple[str, list[str], dict[str, str]]] = []

    def execve(path: str, args: list[str], env: dict[str, str]) -> None:
        calls.append((path, args, env))

    monkeypatch.setattr(osplatform.os, "execve", execve)

    def isdir(path: str) -> bool:
        return path == "/opt/homebrew/lib"

    monkeypatch.setattr(osplatform.os.path, "isdir", isdir)
    monkeypatch.delenv("DYLD_FALLBACK_LIBRARY_PATH", raising=False)
    monkeypatch.delenv("SPINEMA_RELAUNCHED", raising=False)
    monkeypatch.setattr(osplatform.sys, "argv", ["bd3d_fs.py", "--share", "dlna"])
    osplatform.relaunch_with_library_path()
    assert len(calls) == 1
    path, args, env = calls[0]
    assert path == osplatform.sys.executable
    assert args == [osplatform.sys.executable, "bd3d_fs.py", "--share", "dlna"]
    assert env["DYLD_FALLBACK_LIBRARY_PATH"].startswith("/opt/homebrew/lib:")
    assert env["SPINEMA_RELAUNCHED"] == "1"
    # the second start (the variable is there) does nothing
    monkeypatch.setenv("SPINEMA_RELAUNCHED", "1")
    osplatform.relaunch_with_library_path()
    assert len(calls) == 1


def test_relaunch_is_for_macos_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)

    def execve(*args: object) -> None:
        pytest.fail("no relaunch elsewhere")

    monkeypatch.setattr(osplatform.os, "execve", execve)
    osplatform.relaunch_with_library_path()


# ---- the raw device for a DVD ----------------------------------------------------

DRIVE = "IOService:/…/IODVDServices"


def disc(kind: str, name: str = "disk3") -> dict[str, object]:
    return {
        "DAMediaBSDName": name,
        "DAMediaKind": kind,
        "DAMediaWhole": True,
        "DADevicePath": DRIVE,
    }


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("IODVDMedia", "/dev/rdisk3"),  # DVD: the raw device, faster
        ("IOBDMedia", "/dev/disk3"),  # Blu-ray: libbluray reads the block device
        ("IOCDMedia", "/dev/disk3"),
    ],
)
def test_disc_path_is_raw_for_a_dvd(
    mac: Path, monkeypatch: pytest.MonkeyPatch, kind: str, expected: str
) -> None:
    tracker = osplatform._OpticalDisks()
    monkeypatch.setattr(osplatform, "_optical_disks", tracker_of(tracker))
    tracker.appeared(disc(kind))
    assert osplatform.disc_path(DRIVE) == expected


def test_a_raw_node_still_names_its_drive(mac: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = osplatform._OpticalDisks()
    monkeypatch.setattr(osplatform, "_optical_disks", tracker_of(tracker))
    tracker.appeared(disc("IODVDMedia"))
    assert osplatform.drive_status("/dev/rdisk3") == osplatform.DriveStatus.DISC
    assert osplatform.disc_path("/dev/rdisk3") == "/dev/rdisk3"


def test_the_environment_is_not_touched_by_the_helpers(mac: Path) -> None:
    before = dict(os.environ)
    osplatform.mac_fallback_library_path({}, mac, yes)
    assert dict(os.environ) == before and ctypes is not None
