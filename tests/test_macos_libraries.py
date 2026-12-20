"""osplatform.py on macOS (#295): where the disc libraries are, MakeMKV's libmmbd
inside its app bundle, the library path dyld needs at launch, and the raw device
for a DVD. Every macOS branch runs here on any host, by flipping MACOS. What was
seen on a real macOS 14 (the bundle's file names, that dyld reads
DYLD_FALLBACK_LIBRARY_PATH only at launch, that a library with an absolute
install name is not found by its short name) is in docs/RESEARCH.md,
"macOS libraries"."""

import os
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

import osplatform
import sources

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


def no_sleep(seconds: float) -> None:
    return None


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
    monkeypatch.setenv("USERPROFILE", str(tmp_path))          # Path.home() on a Windows host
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
    started = ["python3", "-u", "bd3d_fs.py", "--share", "dlna"]
    monkeypatch.setattr(osplatform.sys, "orig_argv", started)
    osplatform.relaunch_with_library_path()
    assert len(calls) == 1
    path, args, env = calls[0]
    assert path == osplatform.sys.executable
    # argv[0] is the interpreter run, not what was typed (#310): no PATH or working
    # directory lookup between the two starts; the interpreter's own flags kept
    assert args == [osplatform.sys.executable, "-u", "bd3d_fs.py", "--share", "dlna"]
    assert env["HOME"] == os.environ["HOME"]     # and the rest of the environment
    assert env["DYLD_FALLBACK_LIBRARY_PATH"].startswith("/opt/homebrew/lib:")
    # execve keeps the process id: the marker names the process that started again
    assert env["SPINEMA_RELAUNCHED"] == str(os.getpid())
    # the second start (same process, the variable is there) does nothing, and
    # takes the marker out, so that nothing it starts inherits it
    monkeypatch.setenv("SPINEMA_RELAUNCHED", str(os.getpid()))
    monkeypatch.setenv("DYLD_FALLBACK_LIBRARY_PATH", env["DYLD_FALLBACK_LIBRARY_PATH"])
    osplatform.relaunch_with_library_path()
    assert len(calls) == 1
    assert "SPINEMA_RELAUNCHED" not in os.environ


def test_a_marker_from_another_process_does_not_stop_the_relaunch(
        mac: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A Spinema started from the environment of an earlier one (#310): its marker
    names another process, so this one still starts again with the library path."""
    calls: list[dict[str, str]] = []

    def execve(path: str, args: list[str], env: dict[str, str]) -> None:
        calls.append(env)

    monkeypatch.setattr(osplatform.os, "execve", execve)
    monkeypatch.setattr(osplatform.os.path, "isdir", yes)
    monkeypatch.delenv("DYLD_FALLBACK_LIBRARY_PATH", raising=False)
    for stale in ("1", str(os.getpid() + 1)):
        monkeypatch.setenv("SPINEMA_RELAUNCHED", stale)
        osplatform.relaunch_with_library_path()
    assert [env["SPINEMA_RELAUNCHED"] for env in calls] == [str(os.getpid())] * 2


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


def test_disc_path_follows_a_swap_from_dvd_to_bluray(mac: Path,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """A disc swapped for a Blu-ray: the new class replaces the old one (a single
    getter gives name and class; the race it closes is not tested)."""
    tracker = osplatform._OpticalDisks()
    monkeypatch.setattr(osplatform, "_optical_disks", tracker_of(tracker))
    tracker.appeared(disc("IODVDMedia", "disk3"))
    assert tracker.disc_and_kind(DRIVE) == ("disk3", "IODVDMedia")
    tracker.appeared(disc("IOBDMedia", "disk4"))
    assert osplatform.disc_path(DRIVE) == "/dev/disk4"
    tracker.disappeared(disc("IOBDMedia", "disk4"))
    assert tracker.disc_and_kind(DRIVE) is None
    assert osplatform.disc_path(DRIVE) == DRIVE


# ---- eject ------------------------------------------------------------------------


def run_recorder(into: list[list[str]]) -> Callable[..., subprocess.CompletedProcess[str]]:
    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        into.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")
    return run


def test_eject_a_dvd_uses_the_block_device(mac: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = osplatform._OpticalDisks()
    monkeypatch.setattr(osplatform, "_optical_disks", tracker_of(tracker))
    tracker.appeared(disc("IODVDMedia"))
    commands: list[list[str]] = []
    monkeypatch.setattr(osplatform.subprocess, "run", run_recorder(commands))
    assert osplatform.eject(DRIVE) is True
    assert osplatform.eject("/dev/rdisk3") is True
    assert commands == [["diskutil", "eject", "/dev/disk3"]] * 2


def test_eject_a_disk_the_tracker_does_not_know(mac: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """A mounted disk image given as /dev/diskN still goes to diskutil; a drive
    with no disc has nothing to eject."""
    monkeypatch.setattr(osplatform, "_optical_disks", tracker_of(osplatform._OpticalDisks()))
    commands: list[list[str]] = []
    monkeypatch.setattr(osplatform.subprocess, "run", run_recorder(commands))
    assert osplatform.eject("/dev/disk9") is True
    assert osplatform.eject(DRIVE) is False
    assert commands == [["diskutil", "eject", "/dev/disk9"]]


# ---- the relaunch can fail or be undone ---------------------------------------------


def test_relaunch_that_fails_goes_on(mac: Path, monkeypatch: pytest.MonkeyPatch,
                                     caplog: pytest.LogCaptureFixture) -> None:
    def execve(*args: object) -> None:
        raise OSError("no such interpreter")

    monkeypatch.setattr(osplatform.os, "execve", execve)
    monkeypatch.setattr(osplatform.os.path, "isdir", yes)
    monkeypatch.delenv("DYLD_FALLBACK_LIBRARY_PATH", raising=False)
    monkeypatch.delenv("SPINEMA_RELAUNCHED", raising=False)
    osplatform.relaunch_with_library_path()          # no exception
    assert "cannot start again" in caplog.text


def test_relaunch_says_when_dyld_dropped_the_variable(
        mac: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A protected or hardened interpreter loses DYLD_* at launch: the marker stops
    a loop and the log says why Homebrew's libraries may be missing."""
    monkeypatch.setenv("SPINEMA_RELAUNCHED", str(os.getpid()))
    monkeypatch.delenv("DYLD_FALLBACK_LIBRARY_PATH", raising=False)
    monkeypatch.setattr(osplatform.os, "execve", pytest.fail)
    osplatform.relaunch_with_library_path()
    assert "dropped at launch" in caplog.text


# ---- the raw device is a drive too ------------------------------------------------------


def test_the_raw_device_counts_as_a_drive_on_macos_only(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """/dev/rdiskN is a character device: sources.py and bd3d_fs.py take a drive by
    its mode, and a DVD read through it must not be taken for a plain file."""
    monkeypatch.setattr(osplatform, "MACOS", True)
    assert osplatform.is_disc_device(stat.S_IFCHR | 0o640) is True
    assert osplatform.is_disc_device(stat.S_IFBLK | 0o640) is True
    assert osplatform.is_disc_device(stat.S_IFREG | 0o644) is False
    monkeypatch.setattr(osplatform, "MACOS", False)
    assert osplatform.is_disc_device(stat.S_IFCHR | 0o640) is False    # /dev/null is no drive
    assert osplatform.is_disc_device(stat.S_IFBLK | 0o640) is True


class RawNode(type(Path())):
    """A path whose stat() says "character device", as /dev/rdisk3 does."""

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
        return os.stat_result((stat.S_IFCHR | 0o640, 0, 0, 1, 0, 0, 0, 0, 0, 0))


def test_a_dvd_on_the_raw_device_is_taken_for_a_drive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "MACOS", True)
    assert sources.is_bluray(RawNode("/dev/rdisk3")) is True


# ---- the user may not read the disc's device node ---------------------------------------


def access_answers(*answers: bool) -> Callable[[str, int], bool]:
    remaining = list(answers)

    def access(path: str, mode: int) -> bool:
        return remaining.pop(0) if len(remaining) > 1 else remaining[0]
    return access


def test_a_readable_node_asks_nothing(mac: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []
    monkeypatch.setattr(osplatform.os, "access", access_answers(True))
    monkeypatch.setattr(osplatform.subprocess, "run", run_recorder(commands))
    osplatform.ensure_readable("/dev/rdisk3")
    assert commands == []


def test_an_unreadable_node_asks_for_a_mount_as_the_user(
        mac: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A mount hands the node to the user: asked on the block device, no privilege,
    and the node is read again afterwards."""
    commands: list[list[str]] = []
    monkeypatch.setattr(osplatform.os.path, "exists", yes)
    monkeypatch.setattr(osplatform.os, "access", access_answers(False, False, True))
    monkeypatch.setattr(osplatform.subprocess, "run", run_recorder(commands))
    monkeypatch.setattr(osplatform.time, "sleep", no_sleep)
    osplatform.ensure_readable("/dev/rdisk3")
    assert commands == [["diskutil", "mount", "/dev/disk3"]]


def test_a_node_nobody_hands_over_says_what_to_do(
        mac: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(osplatform.os.path, "exists", yes)
    commands: list[list[str]] = []
    monkeypatch.setattr(osplatform.os, "access", access_answers(False))
    monkeypatch.setattr(osplatform.subprocess, "run", run_recorder(commands))
    monkeypatch.setattr(osplatform.time, "sleep", no_sleep)
    with pytest.raises(PermissionError) as raised:
        osplatform.ensure_readable("/dev/rdisk3")
    message = str(raised.value)
    assert message.startswith("/dev/rdisk3: this user cannot read the disc (owner ")
    assert len(message) < 120                # the tray shows it as one line
    # the way out, and the cost of the group, are in the log
    assert "operator" in caplog.text and "dseditgroup" in caplog.text
    assert "mount the disc" in caplog.text and "system disk" in caplog.text
    assert "not seen for a disc" in caplog.text          # what is known, and what is not


def test_the_readable_check_is_for_macos_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(osplatform, "MACOS", False)
    monkeypatch.setattr(osplatform.os, "access", access_answers(False))
    monkeypatch.setattr(osplatform.subprocess, "run", pytest.fail)
    osplatform.ensure_readable("/dev/sr0")
    osplatform.ensure_readable("D:")


def test_a_node_that_left_is_not_a_permission_problem(mac: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """The disc was ejected between the status and the check: no mount, no wait, no
    "cannot read" - open_disc says there is no such file."""
    commands: list[list[str]] = []
    monkeypatch.setattr(osplatform.os, "access", access_answers(False))
    monkeypatch.setattr(osplatform.os.path, "exists", no)
    monkeypatch.setattr(osplatform.subprocess, "run", run_recorder(commands))
    osplatform.ensure_readable("/dev/rdisk3")
    assert commands == []


def test_the_message_names_the_owner_and_mode(mac: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = os.stat_result((stat.S_IFCHR | 0o440, 0, 0, 1, 0, 0, 0, 0, 0, 0))

    def stat_of(path: str) -> os.stat_result:
        return root

    def owner(self: Path) -> str:
        return "root"

    def group(self: Path) -> str:
        return "operator"

    monkeypatch.setattr(osplatform.os, "access", access_answers(False))
    monkeypatch.setattr(osplatform.os.path, "exists", yes)
    monkeypatch.setattr(osplatform.os, "stat", stat_of)
    monkeypatch.setattr(Path, "owner", owner)
    monkeypatch.setattr(Path, "group", group)
    monkeypatch.setattr(osplatform.subprocess, "run", run_recorder([]))
    monkeypatch.setattr(osplatform.time, "sleep", no_sleep)
    with pytest.raises(PermissionError, match=r"owner root:operator, mode 0440"):
        osplatform.ensure_readable("/dev/rdisk3")
