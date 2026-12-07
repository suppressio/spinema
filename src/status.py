"""
status.py — the status file (#250): what the running program tells the tray
companion (spinema-tray, #251), so the tray never touches the drive nor parses
the log. One JSON file next to the program's log, rewritten whole on every
change and every HEARTBEAT seconds:

    {"schema": 1, "pid": 1234, "running": true, "updated": 1765100000.0,
     "drives": {"/dev/sr0": {"state": "ready", "title": "Tron Legacy",
                             "content_hash": "4F0C...", "lookup": "found",
                             "message": null}}}

- state: "empty" (no disc), "scanning" (a disc is being opened), "ready" (its
  files are in the share), "error" (it could not be opened: `message` says why).
- content_hash: TheDiscDB's fingerprint of the disc (lookup.content_hash), from
  file sizes alone: computed on every insert, with or without --lookup.
- lookup: "found" / "not_found" on TheDiscDB, "not_run" when it was not asked
  (no --lookup, a single-title disc, no hash).
- updated: a Unix time. A file not updated for a few heartbeats belongs to a
  program that is no longer running (killed, crashed): readers go by it rather
  than by the PID, which cannot be checked safely on every platform.

Written atomically (a temporary file renamed over the old one), so a reader
never sees half of it. A failed write is logged and never stops the program.
"""
import json
import logging
import os
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from lookup import Outcome

log = logging.getLogger("bd3d_fs")

SCHEMA = 1
HEARTBEAT = 10        # seconds between rewrites when nothing changes
FILE_NAME = "status.json"

State = Literal["empty", "scanning", "ready", "error"]


@dataclass(frozen=True)
class DriveReport:
    """What one drive holds, as the status file shows it."""
    state: State
    title: str | None = None
    content_hash: str | None = None
    lookup: Outcome = "not_run"
    message: str | None = None


class StatusFile:
    """The status file of this run: written at once on creation, then on every
    report() and heartbeat(); stopped() marks the program gone. Thread-safe: each
    drive watcher reports from its own thread."""

    def __init__(self, path: Path, pid: int | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.path = path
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
                "drives": {d: asdict(r) for d, r in self._drives.items()}}
        tmp: str | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".status-", suffix=".tmp", dir=self.path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
            tmp = None
        except OSError as e:
            if not self._warned:           # once: a heartbeat would repeat it forever
                log.warning("cannot write the status file %s: %s", self.path, e)
                self._warned = True
        finally:
            if tmp is not None:
                Path(tmp).unlink(missing_ok=True)
