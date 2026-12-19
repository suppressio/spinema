import ctypes
import errno
import subprocess
from typing import Any, cast

import pytest

import bluray
from bluray import AACS_UNIT

FOUND = ("internal.c:158: [bdplus] Found cached conversion table at "
         "/home/u/.config/bdplus/convtab/839F01323FC980EF69E9EF047CDA0EAC_PREDATOR_2_F4.bin\n")
MISSING = "internal.c:160: [bdplus] No cached conversion table found\n"


@pytest.mark.parametrize(("stderr", "found"), [(FOUND, True), (MISSING, False), ("", False)])
def test_bdplus_table_found_reads_the_libbdplus_log(
        monkeypatch: pytest.MonkeyPatch, stderr: str, found: bool) -> None:
    calls: list[dict[str, object]] = []

    def run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        assert cmd[-1] == "/dev/sr0"
        calls.append(kw)
        return subprocess.CompletedProcess(cmd, 0, "", stderr)

    monkeypatch.setattr(bluray.subprocess, "run", run)
    monkeypatch.setenv("BD_DEBUG_MASK", "0")             # would hide libbdplus' line
    assert bluray.bdplus_table_found("/dev/sr0") is found
    env = calls[0]["env"]
    assert isinstance(env, dict) and "BD_DEBUG_MASK" not in env



class LogLib:
    """libbluray's log functions, for fakes that open a disc."""
    mask = 0xFFFFFFFF
    handler: int | None = None

    def bd_get_debug_mask(self) -> int:
        return type(self).mask

    def bd_set_debug_mask(self, mask: int) -> None:
        type(self).mask = mask

    def bd_set_debug_handler(self, handler: int | None) -> None:
        type(self).handler = handler

    def log(self, message: bytes) -> None:
        """What libbluray's bd_debug() does with a handler set."""
        handler = type(self).handler
        if handler is not None:
            ctypes.cast(handler, bluray._LOG_FUNC)(message)

def test_bdplus_table_found_gives_up_on_a_stuck_drive(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd, 120)

    monkeypatch.setattr(bluray.subprocess, "run", run)
    assert not bluray.bdplus_table_found("/dev/sr0")


@pytest.mark.parametrize("bdplus", [True, False])
def test_disc_starts_libbdplus_on_bdplus_discs(monkeypatch: pytest.MonkeyPatch,
                                               bdplus: bool) -> None:
    # libbluray loads the cached conversion table only on bd_get_titles():
    # without it BD+ clips are read unfixed (#87)
    titles: list[object] = []

    class Info:
        bdplus_detected = bdplus

    class Ptr:
        contents = Info()

    class Lib(LogLib):
        def bd_open(self, path: bytes, key: None) -> int:
            return 1

        def bd_get_disc_info(self, bd: int) -> Ptr:
            return Ptr()

        def bd_get_titles(self, bd: int, flags: int, min_seconds: int) -> int:
            titles.append(bd)
            return 0

        def bd_close(self, bd: int) -> None:
            pass

    monkeypatch.setattr(bluray, "_libbluray", Lib)
    disc = bluray.Disc("/dev/sr0")
    assert titles == ([1] if bdplus else [])
    disc.close()


@pytest.mark.parametrize(("sep", "expected"), [("/", b"BDMV/STREAM/SSIF/00098.ssif"),
                                               ("\\", b"BDMV\\STREAM\\SSIF\\00098.ssif")])
def test_streams_are_opened_with_the_native_separator(
        monkeypatch: pytest.MonkeyPatch, sep: str, expected: bytes) -> None:
    # libbluray decrypts a file only when its path starts with "BDMV" DIR_SEP
    # "STREAM", and DIR_SEP is "\\" on Windows: with "/" it hands back the
    # encrypted bytes, and every pipeline fails (#104, seen on Windows 11)
    opened: list[bytes] = []

    class Info:
        bdplus_detected = False

    class Ptr:
        contents = Info()

    class Lib(LogLib):
        def bd_open(self, path: bytes, key: None) -> int:
            return 1

        def bd_get_disc_info(self, bd: int) -> Ptr:
            return Ptr()

        def bd_open_file_dec(self, bd: int, path: bytes) -> int:
            opened.append(path)
            return 1

        def bd_close(self, bd: int) -> None:
            pass

    monkeypatch.setattr(bluray, "_libbluray", Lib)
    monkeypatch.setattr(bluray.os, "sep", sep)
    disc = bluray.Disc("/dev/sr0")
    disc.open("BDMV/STREAM/SSIF/00098.ssif")
    assert opened == [expected]
    disc.close()


@pytest.mark.parametrize(("lines", "aacs", "bdplus"), [
    ([], "", ""),
    (["../src/libbluray/disc/aacs.c:115: Using libaacs for AACS\n"], "libaacs", ""),
    # libaacs could not decrypt: libbluray loaded the next library (aacs.c), the last wins
    (["aacs.c:115: Using libaacs for AACS\n", "aacs.c:115: Using libmmbd for AACS\n"],
     "libmmbd", ""),
    (["bdplus.c:119: Using libbdplus for BD+\n", "aacs.c:115: Using libaacs for AACS\n"],
     "libaacs", "libbdplus"),
    (["bdplus.c:119: Using libbdplus for BD+\n", "bdplus.c:119: Using libmmbd for BD+\n"],
     "", "libmmbd"),
    # the first candidate is LIBAACS_PATH / LIBBDPLUS_PATH as the user set it
    (["aacs.c:115: Using C:\\Program Files (x86)\\MakeMKV\\libmmbd64 for AACS\n"],
     "C:\\Program Files (x86)\\MakeMKV\\libmmbd64", ""),
])
def test_libraries_used(lines: list[str], aacs: str, bdplus: str) -> None:
    assert bluray._libraries_used(lines) == (aacs, bdplus)


@pytest.mark.parametrize(("line", "debug_mask", "shown"), [
    # only the messages libbluray would have shown anyway reach stderr
    ("aacs.c:115: Using libaacs for AACS\n", bluray.DBG_CRIT, False),
    ("bluray.c:1200: libbluray version 1.5.0\n", bluray.DBG_CRIT, False),
    ("dec.c:197: aacs_open() failed: -3!\n", bluray.DBG_CRIT, True),
    ("aacs.c:121: No usable AACS libraries found!\n", bluray.DBG_CRIT, True),
    ("aacs.c:255: Unable decrypt unit (AACS)!\n", bluray.DBG_CRIT, True),
    ("bluray.c:900: index.bdmv not found!\n", bluray.DBG_CRIT, True),
    ("disc.c:300: could not open the disc\n", bluray.DBG_CRIT, True),
    # what libbluray finds on every disc, said with DBG_BLURAY only
    ("aacs.c:83: AACS/Unit_Key_RO.inf not found. No AACS protection.\n", bluray.DBG_CRIT, False),
    ("bdplus.c:87: BDSVM/00000.svm not found. No BD+ protection.\n", bluray.DBG_CRIT, False),
    # the user asked for libbluray's own debug output (BD_DEBUG_MASK): all of it
    ("aacs.c:115: Using libaacs for AACS\n", bluray.DBG_CRIT | bluray.DBG_BLURAY, True),
])
def test_shown_while_capturing(line: str, debug_mask: int, shown: bool) -> None:
    assert bluray._shown_while_capturing(line, debug_mask) is shown


@pytest.mark.parametrize(("current", "env", "expected"), [
    (0x840, None, 0x840),
    (0xFFFFFFFF, None, bluray.DBG_CRIT),          # libbluray has not logged yet
    (0xFFFFFFFF, "0x40", 0x40),                   # it will read BD_DEBUG_MASK then
    (0xFFFFFFFF, "nonsense", bluray.DBG_CRIT),
])
def test_effective_debug_mask(monkeypatch: pytest.MonkeyPatch, current: int, env: str | None,
                              expected: int) -> None:
    if env is None:
        monkeypatch.delenv("BD_DEBUG_MASK", raising=False)
    else:
        monkeypatch.setenv("BD_DEBUG_MASK", env)
    assert bluray._effective_debug_mask(current) == expected


def test_disc_records_the_library_libbluray_used(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # libaacs had no key, libbluray fell back to libmmbd: info() says so, only the
    # critical message reaches stderr, and libbluray's log is left as it was
    class Info:
        bdplus_detected = False
        aacs_detected = True
        aacs_handled = True
        aacs_error_code = 0
        disc_name = None
        udf_volume_id = None
        content_exist_3D = False  # noqa: N815  libbluray's field name

    class Ptr:
        contents = Info()

    class Lib(LogLib):
        def bd_open(self, path: bytes, key: None) -> int:
            assert type(self).mask & bluray.DBG_BLURAY
            self.log(b"aacs.c:115: Using libaacs for AACS\n")
            self.log(b"dec.c:197: aacs_open() failed: -3!\n")
            self.log(b"aacs.c:115: Using libmmbd for AACS\n")
            return 1

        def bd_get_disc_info(self, bd: int) -> Ptr:
            return Ptr()

        def bd_close(self, bd: int) -> None:
            pass

    monkeypatch.setattr(bluray, "_libbluray", Lib)
    monkeypatch.delenv("BD_DEBUG_MASK", raising=False)
    Lib.mask, Lib.handler = 0xFFFFFFFF, None
    disc = bluray.Disc("/dev/sr0")
    info = disc.info()
    assert (info.aacs_library, info.bdplus_library) == ("libmmbd", "")
    assert capsys.readouterr().err == "dec.c:197: aacs_open() failed: -3!\n"
    assert Lib.handler is None and Lib.mask == bluray.DBG_CRIT
    disc.close()


def test_disc_restores_libbluray_log_when_the_open_fails(
        monkeypatch: pytest.MonkeyPatch) -> None:
    class Lib(LogLib):
        def bd_open(self, path: bytes, key: None) -> int:
            return 0

    monkeypatch.setattr(bluray, "_libbluray", Lib)
    monkeypatch.delenv("BD_DEBUG_MASK", raising=False)
    Lib.mask, Lib.handler = 0x840, None
    with pytest.raises(OSError, match="cannot open Blu-ray"):
        bluray.Disc("/dev/sr0")
    assert Lib.handler is None and Lib.mask == 0x840


@pytest.mark.parametrize(("udf", "expected", "asked"),
                         [(None, "PREDATOR_2_F4", ["E:"]),
                          (b"TRON_LEGACY_3D", "TRON_LEGACY_3D", [])])
def test_disc_volume_id_falls_back_to_the_os_label(
        monkeypatch: pytest.MonkeyPatch, udf: bytes | None, expected: str,
        asked: list[str]) -> None:
    # #217: on Windows libbluray opens "E:" as a folder and gives no UDF volume id
    class Info:
        bdplus_detected = False
        aacs_detected = False
        aacs_handled = False
        aacs_error_code = 0
        disc_name = None
        udf_volume_id = udf
        content_exist_3D = False  # noqa: N815  libbluray's field name

    class Ptr:
        contents = Info()

    class Lib(LogLib):
        def bd_open(self, path: bytes, key: None) -> int:
            return 1

        def bd_get_disc_info(self, bd: int) -> Ptr:
            return Ptr()

        def bd_close(self, bd: int) -> None:
            pass

    calls: list[str] = []

    def volume_label(device: str) -> str:
        calls.append(device)
        return "PREDATOR_2_F4"

    monkeypatch.setattr(bluray, "_libbluray", Lib)
    monkeypatch.setattr(bluray, "volume_label", volume_label)
    Lib.mask, Lib.handler = 0xFFFFFFFF, None
    disc = bluray.Disc("E:")
    assert disc.info().volume_id == expected
    assert calls == asked
    disc.close()


# --- reading a stream file ------------------------------------------------------

class FakeBdFile:
    """libbluray's BD_FILE_H for one stream file: `data` read in whole 6144-byte
    units; `fail_at` the units the drive cannot read (`fail_times` times: once is
    a miss the next pass reads, always is a damaged spot), `short` how many bytes
    a read starting at that offset answers (the drive failing inside a unit).
    DiscFile talks to it through h.contents, as it does to libbluray's struct."""

    def __init__(self, data: bytes, fail_at: set[int] | None = None, fail_times: int = 1,
                 short: dict[int, int] | None = None) -> None:
        self.data = data
        self.fail_at, self.fail_times = fail_at or set(), fail_times
        self.short = short or {}
        self.failures: dict[int, int] = {}
        self.contents: Any = self
        self.pos = 0
        self.reads: list[tuple[int, int]] = []       # (offset, size) of each read
        self.closed = False

    def read(self, h: object, buf: "ctypes.Array[ctypes.c_char]", size: int) -> int:
        self.reads.append((self.pos, size))
        if self.pos in self.fail_at and self.failures.get(self.pos, 0) < self.fail_times:
            self.failures[self.pos] = self.failures.get(self.pos, 0) + 1
            return -1                                  # libudfread: the drive did not answer
        unit = self.data[self.pos:self.pos + min(self.short.get(self.pos, size), size)]
        ctypes.memmove(buf, unit, len(unit))
        self.pos += len(unit)
        return len(unit)

    def seek(self, h: object, offset: int, whence: int) -> int:
        assert whence == 0
        self.pos = offset
        return offset

    def close(self, h: object) -> None:
        self.closed = True


def disc_file(handle: FakeBdFile, monkeypatch: pytest.MonkeyPatch) -> bluray.DiscFile:
    monkeypatch.setattr(bluray, "READ_RETRY_PAUSE", 0)     # no waiting in a test
    return bluray.DiscFile(cast("Any", handle), "BDMV/STREAM/00098.m2ts")


NULL_UNIT = b"\x00" * 4 + b"\x47\x1f\xff\x10" + b"\xff" * 184
DATA = NULL_UNIT * 32 * 3 + b"\x11" * 1000        # three whole units, a short last one


def test_read_unit_to_the_end_of_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = FakeBdFile(DATA)
    f = disc_file(handle, monkeypatch)
    assert [f.read_unit() for _ in range(5)] == [
        DATA[:AACS_UNIT], DATA[AACS_UNIT:2 * AACS_UNIT], DATA[2 * AACS_UNIT:3 * AACS_UNIT],
        DATA[3 * AACS_UNIT:], b""]
    assert f.pos == len(DATA)                           # a short unit: not unit-aligned any more
    assert f.read_unit() == b"" and handle.reads[-1] == (len(DATA), AACS_UNIT)


def test_a_unit_the_drive_misses_is_read_again(monkeypatch: pytest.MonkeyPatch,
                                               capfd: pytest.CaptureFixture[str]) -> None:
    """libbluray answers -1 when the drive cannot read a unit and 0 only at the end
    of the file; a unit that could not be read is asked for again from its first
    byte, and a drive that misses one often reads it on the next pass (#273)."""
    handle = FakeBdFile(DATA, fail_at={AACS_UNIT})
    f = disc_file(handle, monkeypatch)
    assert f.read_unit() == DATA[:AACS_UNIT]
    assert f.read_unit() == DATA[AACS_UNIT:2 * AACS_UNIT]
    assert f.read_unit() == DATA[2 * AACS_UNIT:3 * AACS_UNIT]
    assert f.read_unit() == DATA[3 * AACS_UNIT:] and f.read_unit() == b""
    # the second unit was asked for twice: the miss, then the same offset again
    assert handle.reads[1:3] == [(AACS_UNIT, AACS_UNIT), (AACS_UNIT, AACS_UNIT)]
    assert "read error in BDMV/STREAM/00098.m2ts at offset 6144: trying again (2 of 3)" \
        in capfd.readouterr().err


def test_a_damaged_spot_is_a_read_error_not_the_end_of_the_file(
        monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    """Before #273 the -1 was taken for the end of the file: a clip ended there
    in silence and the player waited for the rest of the movie forever."""
    handle = FakeBdFile(DATA, fail_at={AACS_UNIT}, fail_times=99)
    f = disc_file(handle, monkeypatch)
    assert f.read_unit() == DATA[:AACS_UNIT]
    with pytest.raises(bluray.ReadError) as e:
        f.read_unit()
    assert e.value.errno == errno.EIO
    assert "offset 6144" in str(e.value)
    assert handle.reads[1:] == [(AACS_UNIT, AACS_UNIT)] * bluray.READ_ATTEMPTS
    assert f.pos == AACS_UNIT                           # nothing was read past the spot
    assert "trying again (3 of 3)" in capfd.readouterr().err
    with pytest.raises(bluray.ReadError):
        f.read_unit()                                   # it does not get better by itself


def test_read_all_raises_a_read_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A navigation file (playlist, clip info) the drive cannot read is an error the
    disc's open reports, not a file cut short that the parsers then misread."""
    handle = FakeBdFile(DATA, fail_at={0}, fail_times=99)
    f = disc_file(handle, monkeypatch)
    with pytest.raises(bluray.ReadError):
        f.read_all()
    assert f.pos == 0


def test_no_second_read_of_the_rest_of_a_short_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    """libbluray reads whole units only: when a unit came back short because the
    drive failed inside it, its rest cannot be asked for again without handing
    out bytes twice. A read error right after it is final at once."""
    half = AACS_UNIT + 4096                      # two blocks read, the third failed
    handle = FakeBdFile(DATA, short={AACS_UNIT: 4096}, fail_at={half}, fail_times=99)
    f = disc_file(handle, monkeypatch)
    assert len(f.read_unit()) == AACS_UNIT
    assert f.read_unit() == DATA[AACS_UNIT:half] and f.pos == half
    with pytest.raises(bluray.ReadError):
        f.read_unit()
    assert handle.reads == [(0, AACS_UNIT), (AACS_UNIT, AACS_UNIT), (half, AACS_UNIT)]
