"""
bluray.py — minimal ctypes binding to libbluray: open a disc, ISO or BDMV folder
and read its files, decrypted on the fly when a decryption backend works.

libbluray picks the AACS/BD+ backend when the disc is opened:
  - libaacs (+ ~/.config/aacs/KEYDB.cfg)    default; BD+ through libbdplus
                                             (+ ~/.config/bdplus: vm0/, convtab/)
  - libmmbd (MakeMKV)                        LIBAACS_PATH=libmmbd LIBBDPLUS_PATH=libmmbd
                                             (libmmbd64 on Windows)
  - nothing, for unencrypted ISO/BDMV folders
"""
import contextlib
import ctypes
import errno
import functools
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Generator
from ctypes import (
    CFUNCTYPE,
    POINTER,
    Structure,
    c_char,
    c_char_p,
    c_int,
    c_int32,
    c_int64,
    c_uint8,
    c_uint32,
    c_uint64,
    c_void_p,
)
from dataclasses import dataclass
from types import TracebackType
from typing import TYPE_CHECKING, Self

from osplatform import load_library, volume_label

if TYPE_CHECKING:
    from ctypes import _Pointer  # pyright: ignore[reportPrivateUsage]  # only in typeshed's ctypes

AACS_UNIT = 6144   # the decrypting reader returns exactly one aligned unit per call
READ_ATTEMPTS = 3                # a unit the drive could not read is asked for this many times
READ_RETRY_PAUSE = 0.5           # seconds before each new attempt, times its number


def _load() -> ctypes.CDLL:
    return load_library("bluray", "Debian/Ubuntu: apt install libbluray2 or libbluray4")


class _BDFile(Structure):
    pass


_BDFile._fields_ = [
    ("internal", c_void_p),
    ("close", CFUNCTYPE(None, POINTER(_BDFile))),
    ("seek", CFUNCTYPE(c_int64, POINTER(_BDFile), c_int64, c_int32)),
    ("tell", CFUNCTYPE(c_int64, POINTER(_BDFile))),
    ("eof", CFUNCTYPE(c_int, POINTER(_BDFile))),
    ("read", CFUNCTYPE(c_int64, POINTER(_BDFile), c_void_p, c_int64)),
    ("write", CFUNCTYPE(c_int64, POINTER(_BDFile), c_void_p, c_int64)),
]


class _BDDirent(Structure):
    _fields_ = [("d_name", c_char * 256)]


class _BDDir(Structure):
    pass


_BDDir._fields_ = [
    ("internal", c_void_p),
    ("close", CFUNCTYPE(None, POINTER(_BDDir))),
    ("read", CFUNCTYPE(c_int, POINTER(_BDDir), POINTER(_BDDirent))),
]


class _TitleInfo(Structure):
    _fields_ = [("idx", c_uint32), ("playlist", c_uint32), ("duration", c_uint64),
                ("clip_count", c_uint32), ("angle_count", c_uint8),
                ("chapter_count", c_uint32), ("mark_count", c_uint32),
                ("clips", c_void_p), ("chapters", c_void_p), ("marks", c_void_p),
                ("mvc_base_view_r_flag", c_uint8), ("sdr_conversion_notification_flag", c_uint8)]


class _DiscInfo(Structure):          # BLURAY_DISC_INFO, up to the BD+ fields
    _fields_ = [("bluray_detected", c_uint8), ("disc_name", c_char_p),
                ("udf_volume_id", c_char_p), ("disc_id", c_uint8 * 20),
                ("no_menu_support", c_uint8), ("first_play_supported", c_uint8),
                ("top_menu_supported", c_uint8), ("num_titles", c_uint32),
                ("titles", c_void_p), ("first_play", c_void_p), ("top_menu", c_void_p),
                ("num_hdmv_titles", c_uint32), ("num_bdj_titles", c_uint32),
                ("num_unsupported_titles", c_uint32), ("bdj_detected", c_uint8),
                ("bdj_supported", c_uint8), ("libjvm_detected", c_uint8),
                ("bdj_handled", c_uint8), ("bdj_org_id", c_char * 9),
                ("bdj_disc_id", c_char * 33), ("video_format", c_uint8),
                ("frame_rate", c_uint8), ("content_exist_3D", c_uint8),
                ("initial_output_mode_preference", c_uint8), ("provider_data", c_uint8 * 32),
                ("aacs_detected", c_uint8), ("libaacs_detected", c_uint8),
                ("aacs_handled", c_uint8), ("aacs_error_code", c_int), ("aacs_mkbv", c_int),
                ("bdplus_detected", c_uint8), ("libbdplus_detected", c_uint8),
                ("bdplus_handled", c_uint8)]


@dataclass
class DiscInfo:
    name: str             # disc name from its metadata ('' if none)
    volume_id: str        # UDF volume label, e.g. TRON_LEGACY_3D
    has_3d: bool
    decrypted: bool       # False: AACS/BD+ present and not handled by any backend
    aacs_error: int
    protection: str = ""   # "AACS", "AACS + BD+", ... ('' = not encrypted)
    aacs_library: str = ""    # what libbluray used: "libaacs", "libmmbd"; '' = unknown
    bdplus_library: str = ""  # "libbdplus", "libmmbd"; '' = none or unknown


@dataclass
class Title:
    playlist: str         # e.g. "00070"
    duration: float       # seconds


@functools.cache
def _libbluray() -> ctypes.CDLL:
    """libbluray, loaded on first use (a DVD-only setup may not have it)."""
    lib = _load()
    lib.bd_open.restype = c_void_p
    lib.bd_open.argtypes = [c_char_p, c_char_p]
    lib.bd_close.argtypes = [c_void_p]
    lib.bd_open_file_dec.restype = POINTER(_BDFile)
    lib.bd_open_file_dec.argtypes = [c_void_p, c_char_p]
    lib.bd_open_dir.restype = POINTER(_BDDir)
    lib.bd_open_dir.argtypes = [c_void_p, c_char_p]
    lib.bd_get_disc_info.restype = POINTER(_DiscInfo)
    lib.bd_get_disc_info.argtypes = [c_void_p]
    lib.bd_get_titles.restype = c_uint32
    lib.bd_get_titles.argtypes = [c_void_p, c_uint8, c_uint32]
    lib.bd_get_title_info.restype = POINTER(_TitleInfo)
    lib.bd_get_title_info.argtypes = [c_void_p, c_uint32, c_uint32]
    lib.bd_free_title_info.argtypes = [POINTER(_TitleInfo)]
    lib.bd_get_debug_mask.restype = c_uint32
    lib.bd_set_debug_mask.argtypes = [c_uint32]
    lib.bd_set_debug_handler.argtypes = [c_void_p]
    return lib


# libbluray's log masks (log_control.h)
DBG_BLURAY = 0x40
DBG_CRIT = 0x800
_DEBUG_MASK_UNSET = 0xFFFFFFFF   # libbluray has not logged yet
_LOG_FUNC = CFUNCTYPE(None, c_char_p)
# the name is libbluray's candidate as given: "libaacs", "libmmbd", or
# LIBAACS_PATH / LIBBDPLUS_PATH as the user set it (a file name, a path)
_USING = re.compile(r"Using (.+) for (AACS|BD\+)\s*$")
# libbluray's critical messages: the ones it shows by default (DBG_CRIT); the
# DBG_BLURAY ones turned on while capturing say what was loaded or found
_CRITICAL = re.compile(r"fail|error|unable|no usable|warning|too old|not initialized|"
                       r"not found|could not|cannot|can't|invalid|corrupt", re.IGNORECASE)
_NO_PROTECTION = re.compile(r"No (AACS|BD\+) protection")   # said for every disc
_capture_lock = threading.Lock()   # one log handler for the whole process
_captured: list[str] = []          # the open's messages, while _capture_lock is held
_capture_mask = [DBG_CRIT]         # the user's mask during that open


def _log_handler(message: bytes | None) -> None:
    text = (message or b"").decode("utf-8", "replace")
    _captured.append(text)
    if _shown_while_capturing(text, _capture_mask[0]):
        sys.stderr.write(text)


# one callback for the process, never freed: a libbluray thread that read the
# handler just before it is removed can still call it safely
_LOG_CALLBACK = _LOG_FUNC(_log_handler)


def _effective_debug_mask(current: int) -> int:
    """The mask libbluray logs with. Before its first message it still reads
    BD_DEBUG_MASK, else uses DBG_CRIT (logging.c)."""
    if current != _DEBUG_MASK_UNSET:
        return current
    try:
        return int(os.environ["BD_DEBUG_MASK"], 0)
    except (KeyError, ValueError):
        return DBG_CRIT


def _shown_while_capturing(line: str, debug_mask: int) -> bool:
    """Whether a message libbluray sends while we capture reaches stderr, as it
    would have without the capture."""
    if debug_mask & DBG_BLURAY:
        return True
    return bool(_CRITICAL.search(line)) and not _NO_PROTECTION.search(line)


def _libraries_used(lines: list[str]) -> tuple[str, str]:
    """(AACS library, BD+ library) libbluray says it loaded; the last one counts,
    as libbluray loads the next library when one cannot decrypt (aacs.c)."""
    used = {"AACS": "", "BD+": ""}
    for line in lines:
        if m := _USING.search(line):
            used[m.group(2)] = m.group(1)
    return used["AACS"], used["BD+"]


@contextlib.contextmanager
def _capture_log() -> Generator[list[str]]:
    """libbluray's messages while a disc opens, with its "Using libX for AACS"
    lines turned on: which library decrypted is not in BLURAY_DISC_INFO, and
    libbluray falls back to MakeMKV's libmmbd by itself when libaacs has no key."""
    lib = _libbluray()
    # held for the whole open: a never-activated MakeMKV can make another drive's
    # open wait minutes, as libmmbd would hang that open anyway
    with _capture_lock:
        mask = _effective_debug_mask(lib.bd_get_debug_mask())
        _capture_mask[0] = mask
        _captured.clear()
        lib.bd_set_debug_mask(mask | DBG_BLURAY)
        lib.bd_set_debug_handler(ctypes.cast(_LOG_CALLBACK, c_void_p))
        try:
            yield _captured
        finally:
            lib.bd_set_debug_handler(None)
            lib.bd_set_debug_mask(mask)


TITLES_RELEVANT = 0x03


class ReadError(OSError):
    """The drive could not read a unit of a file, READ_ATTEMPTS times (EIO)."""


class DiscFile:
    """A file on the disc, read-only, decrypted if it is an encrypted stream."""

    def __init__(self, handle: "_Pointer[_BDFile]", path: str) -> None:
        self._h: _Pointer[_BDFile] | None = handle
        self.path = path
        self._buf = ctypes.create_string_buffer(AACS_UNIT)
        self.pos = 0                # file offset of the next unit read_unit() starts from

    def seek(self, offset: int) -> None:
        """Seek to a multiple of 6144 bytes (streams can only be decrypted per unit)."""
        if offset % AACS_UNIT:
            raise ValueError("offset must be a multiple of 6144")
        h = self._handle()
        if h.contents.seek(h, offset, 0) < 0:
            raise OSError(f"seek failed in {self.path}")
        self.pos = offset

    def read_unit(self) -> bytes:
        """Next 6144-byte unit: shorter at the end of the file, then ''.

        libbluray's read() answers 0 at the end of the file and -1 when the drive
        could not read the unit (libudfread, for a disc or an ISO; libbluray's own
        file layer on Windows). Such a unit is asked for again, from its first
        byte: a drive that misses one often reads it on the next pass. Still
        nothing after READ_ATTEMPTS: ReadError. Before #273 the -1 was taken for
        the end of the file, and a title ended there in silence.
        Known limit: a file of a plain folder, read through libbluray's POSIX
        file layer (Linux, macOS), answers 0 for a failed read() as well, and
        still ends the file here."""
        h = self._handle()
        start = self.pos
        for attempt in range(READ_ATTEMPTS):
            n: int = h.contents.read(h, self._buf, AACS_UNIT)
            if n >= 0:
                self.pos += n
                return self._buf.raw[:n]
            if start % AACS_UNIT:
                # the unit before came back short, the drive failing inside it:
                # libbluray reads whole units only, so its rest cannot be asked
                # for again without handing out bytes twice
                break
            if attempt < READ_ATTEMPTS - 1:
                sys.stderr.write(f"bluray: read error in {self.path} at offset {start}: "
                                 f"trying again ({attempt + 2} of {READ_ATTEMPTS})\n")
                time.sleep(READ_RETRY_PAUSE * (attempt + 1))
                self.seek(start)
        raise ReadError(errno.EIO, f"read error in {self.path} at offset {start}")

    def read_all(self) -> bytes:
        """The whole file; ReadError when the drive cannot read a unit of it, which
        the disc's open reports as such (a navigation file is never a cut-short
        one the parsers misread)."""
        out = bytearray()
        while unit := self.read_unit():
            out += unit
        return bytes(out)

    def _handle(self) -> "_Pointer[_BDFile]":
        if self._h is None:
            raise ValueError(f"{self.path} is closed")
        return self._h

    def close(self) -> None:
        if self._h:
            self._h.contents.close(self._h)
            self._h = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, kind: type[BaseException] | None, value: BaseException | None,
                 traceback: TracebackType | None) -> None:
        self.close()


class Disc:
    def __init__(self, path: str) -> None:
        self._path = path
        with _capture_log() as log:
            self._bd: int | None = _libbluray().bd_open(path.encode(), None)
            if not self._bd:
                raise OSError(f"cannot open Blu-ray: {path}")
            # libbluray starts libbdplus, which loads the disc's cached conversion
            # table, only on bd_get_titles()/bd_play(): without this call BD+ clips
            # are read unfixed (#87)
            if _libbluray().bd_get_disc_info(self._bd).contents.bdplus_detected:
                _libbluray().bd_get_titles(self._bd, TITLES_RELEVANT, 0)
            self._libraries = _libraries_used(log)

    def open(self, path: str) -> DiscFile:
        # libbluray decrypts only paths starting with "BDMV" DIR_SEP "STREAM",
        # its own separator ("\\" on Windows): with "/" there it opens the
        # file but hands back the encrypted bytes
        h = _libbluray().bd_open_file_dec(self._bd, path.replace("/", os.sep).encode())
        if not h:
            raise OSError(f"cannot open {path} on the disc")
        return DiscFile(h, path)

    def info(self) -> DiscInfo:
        d = _libbluray().bd_get_disc_info(self._bd).contents
        encrypted = d.aacs_detected or d.bdplus_detected
        handled = (not d.aacs_detected or d.aacs_handled) and \
                  (not d.bdplus_detected or d.bdplus_handled)
        return DiscInfo(name=(d.disc_name or b"").decode("utf-8", "replace"),
                        volume_id=(d.udf_volume_id or b"").decode("utf-8", "replace")
                        or volume_label(self._path),
                        has_3d=bool(d.content_exist_3D),
                        decrypted=bool(not encrypted or handled),
                        aacs_error=d.aacs_error_code,
                        protection=" + ".join(p for p, on in (("AACS", d.aacs_detected),
                                                              ("BD+", d.bdplus_detected)) if on),
                        aacs_library=self._libraries[0] if d.aacs_detected else "",
                        bdplus_library=self._libraries[1] if d.bdplus_detected else "")

    def titles(self, min_seconds: int = 600) -> list[Title]:
        """Playlists at least min_seconds long, duplicates removed."""
        out: list[Title] = []
        for i in range(_libbluray().bd_get_titles(self._bd, TITLES_RELEVANT, min_seconds)):
            ti = _libbluray().bd_get_title_info(self._bd, i, 0)
            if ti:
                out.append(Title(f"{ti.contents.playlist:05d}", ti.contents.duration / 90000))
                _libbluray().bd_free_title_info(ti)
        return out

    def read_file(self, path: str) -> bytes:
        with self.open(path) as f:
            return f.read_all()

    def list_dir(self, path: str) -> list[str]:
        """Names in a directory on the disc (files and subdirectories, no . or ..)."""
        h = _libbluray().bd_open_dir(self._bd, path.encode())
        if not h:
            raise OSError(f"cannot open {path} on the disc")
        names: list[str] = []
        entry = _BDDirent()
        try:
            while (r := h.contents.read(h, ctypes.byref(entry))) == 0:
                name = entry.d_name.decode("utf-8", "replace")
                if name not in (".", ".."):
                    names.append(name)
        finally:
            h.contents.close(h)
        if r < 0:
            raise OSError(f"cannot read {path} on the disc")
        return names

    def close(self) -> None:
        if self._bd:
            _libbluray().bd_close(self._bd)
            self._bd = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, kind: type[BaseException] | None, value: BaseException | None,
                 traceback: TracebackType | None) -> None:
        self.close()


BDPLUS_TABLE_FOUND = "Found cached conversion table"
"""libbdplus' log line when it has a precomputed fix table for the disc."""


def bdplus_table_found(path: str) -> bool:
    """Whether libbdplus has a cached conversion table for the BD+ disc at path.
    Without one it runs the disc's BD+ program itself, which fails on newer discs
    and breaks the picture while the disc still reports BD+ as handled. libbdplus
    says which case it is only in its log (libbluray has no API for it), so the
    disc is opened once more in a child process and its log read."""
    env = {k: v for k, v in os.environ.items() if k != "BD_DEBUG_MASK"}
    try:
        run = subprocess.run([sys.executable, __file__, path], env=env, capture_output=True,
                             text=True, errors="replace", timeout=120, check=False)
    except subprocess.TimeoutExpired:
        return False
    return BDPLUS_TABLE_FOUND in run.stderr


if __name__ == "__main__":
    Disc(sys.argv[1]).close()      # for bdplus_table_found(): libbdplus logs to stderr
