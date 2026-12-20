"""
status.py — the status file (#250): what the running program tells the tray
companion (spinema-tray, #251), so the tray never touches the drive nor parses
the log. One JSON file next to the program's log, rewritten whole on every
change and every HEARTBEAT seconds:

    {"schema": 1, "pid": 1234, "running": true, "updated": 1765100000.0,
     "drives": {"/dev/sr0": {"name": "/dev/sr0", "state": "ready", "title": "Tron Legacy",
                             "content_hash": "4F0C...", "lookup": "found",
                             "message": null}}}

- name: the drive as the user reads it (#311): on macOS vendor and product, as
  "HL-DT-ST BD-RE WH16NS60", where the key is the drive's IOKit path; elsewhere
  the key itself.
- state: "empty" (no disc), "scanning" (a disc is being opened), "ready" (its
  files are in the share), "error" (it could not be opened: `message` says why).
- content_hash: TheDiscDB's fingerprint of the disc (lookup.content_hash), from
  file sizes alone: computed on every insert, with or without --lookup.
- lookup: "found" / "not_found" on TheDiscDB, "failed" when it could not be
  asked (network, data), "not_run" when it was not asked (no --lookup, a
  single-title disc, no hash).
- retrying (state "error"): true while another attempt is coming, false once
  the program gave up on the disc (eject and reinsert it to try again).
- audio_langs, sub_langs (state "ready"): every audio and subtitle language of
  the disc's titles, offered or not, in disc order: the tray's Options menu
  lists them (#285).
- updated: a Unix time. A file not updated for a few heartbeats belongs to a
  program that is no longer running (killed, crashed): readers go by it rather
  than by the PID, which cannot be checked safely on every platform.

Written atomically (a temporary file renamed over the old one), so a reader
never sees half of it. A failed write is logged and never stops the program.
Readers open, read and close it at once: on Windows the rename fails while a
reader holds the file open, and is tried again a few times (REPLACE_TRIES).
"""
import json
import logging
import os
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from lookup import Outcome

log = logging.getLogger("bd3d_fs")

SCHEMA = 1
HEARTBEAT = 10        # seconds between rewrites when nothing changes
REPLACE_TRIES = 3     # Windows: renames tried while a reader holds the file open
REPLACE_PAUSE = 0.05  # seconds between them
FILE_NAME = "status.json"
# set by spinema-tray (#251) when it starts the program with a pipe on stdin:
# the program stops when that pipe closes
STOP_ON_EOF = "SPINEMA_STOP_ON_EOF"

State = Literal["empty", "scanning", "ready", "error"]


@dataclass(frozen=True)
class DriveReport:
    """What one drive holds, as the status file shows it."""
    state: State
    title: str | None = None
    content_hash: str | None = None
    lookup: Outcome = "not_run"
    message: str | None = None
    retrying: bool = False
    audio_langs: tuple[str, ...] = ()
    sub_langs: tuple[str, ...] = ()


def _clean(value: object) -> object:
    """Text as valid UTF-8 for any reader: a lone surrogate (a path decoded with
    surrogateescape, in an error message) becomes "?", which strict JSON
    parsers accept, instead of an escaped surrogate they reject."""
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, tuple):
        items: tuple[object, ...] = value  # pyright: ignore[reportUnknownVariableType]
        return [_clean(v) for v in items]
    return value


class StatusFile:
    """The status file of this run: written at once on creation, then on every
    report() and heartbeat(); stopped() marks the program gone. Thread-safe: each
    drive watcher reports from its own thread."""

    def __init__(self, path: Path, pid: int | None = None,
                 clock: Callable[[], float] = time.time,
                 names: Mapping[str, str] | None = None) -> None:
        self.path = path
        # what the user reads for a drive (osplatform.drive_names, #311); the drive
        # itself when not given
        self._names = dict(names or {})
        self._pid = os.getpid() if pid is None else pid
        self._clock = clock
        self._drives: dict[str, DriveReport] = {}
        self._running = True
        self._lock = threading.Lock()
        self._warned = False
        with self._lock:
            self._write()

    def report(self, device: str, report: DriveReport) -> None:
        with self._lock:
            if not self._running:          # a watcher still finishing after stopped()
                return
            self._drives[device] = report
            self._write()

    def heartbeat(self) -> None:
        with self._lock:
            if self._running:
                self._write()

    def stopped(self) -> None:
        with self._lock:
            self._running = False
            self._drives.clear()
            self._write()

    def _write(self) -> None:
        data = {"schema": SCHEMA, "pid": self._pid, "running": self._running,
                "updated": self._clock(),
                "drives": {_clean(d): {"name": _clean(self._names.get(d, d)),
                                       **{k: _clean(v) for k, v in asdict(r).items()}}
                           for d, r in self._drives.items()}}
        tmp: str | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".status-", suffix=".tmp", dir=self.path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                # ASCII escapes: a stray surrogate in an error message cannot fail it
                json.dump(data, f)
            self._replace(tmp)
            tmp = None
            self._warned = False
        # ValueError too: whatever goes wrong here must not stop the program
        except (OSError, ValueError) as e:
            if not self._warned:           # once per failing spell, not every heartbeat
                log.warning("cannot write the status file %s: %s", self.path, e)
                self._warned = True
        finally:
            if tmp is not None:
                Path(tmp).unlink(missing_ok=True)

    def _replace(self, tmp: str) -> None:
        for attempt in range(REPLACE_TRIES):
            try:
                os.replace(tmp, self.path)
            except PermissionError:        # Windows: a reader has it open right now
                if attempt == REPLACE_TRIES - 1:
                    raise
                time.sleep(REPLACE_PAUSE)
            else:
                return
