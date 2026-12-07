"""status.py: the status file the tray companion reads (#250)."""
import json
from pathlib import Path

import pytest

from status import SCHEMA, DriveReport, StatusFile


def read(path: Path) -> dict[str, object]:
    data: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return data


def test_written_on_creation_with_no_drive(tmp_path: Path) -> None:
    path = tmp_path / "state" / "status.json"          # the folder does not exist yet
    StatusFile(path, pid=42, clock=lambda: 1000.0)
    assert read(path) == {"schema": SCHEMA, "pid": 42, "running": True,
                          "updated": 1000.0, "drives": {}}


def test_report_per_drive(tmp_path: Path) -> None:
    path = tmp_path / "status.json"
    now = [1000.0]
    status = StatusFile(path, pid=42, clock=lambda: now[0])
    status.report("/dev/sr0", DriveReport("scanning"))
    status.report("/dev/sr1", DriveReport("empty"))
    now[0] = 1003.0
    status.report("/dev/sr0", DriveReport("ready", title="Tron Legacy",
                                          content_hash="ABC", lookup="found"))
    data = read(path)
    assert data["updated"] == 1003.0
    assert data["drives"] == {
        "/dev/sr0": {"state": "ready", "title": "Tron Legacy", "content_hash": "ABC",
                     "lookup": "found", "message": None},
        "/dev/sr1": {"state": "empty", "title": None, "content_hash": None,
                     "lookup": "not_run", "message": None},
    }


def test_heartbeat_rewrites_the_time_only(tmp_path: Path) -> None:
    path = tmp_path / "status.json"
    now = [1000.0]
    status = StatusFile(path, pid=42, clock=lambda: now[0])
    status.report("E:", DriveReport("error", message="cannot decrypt"))
    now[0] = 1010.0
    status.heartbeat()
    data = read(path)
    assert data["updated"] == 1010.0
    assert data["drives"] == {"E:": {"state": "error", "title": None, "content_hash": None,
                                     "lookup": "not_run", "message": "cannot decrypt"}}


def test_stopped_marks_not_running_and_clears_drives(tmp_path: Path) -> None:
    path = tmp_path / "status.json"
    status = StatusFile(path, pid=42, clock=lambda: 1000.0)
    status.report("/dev/sr0", DriveReport("ready", title="X"))
    status.stopped()
    data = read(path)
    assert data["running"] is False
    assert data["drives"] == {}
    status.report("/dev/sr0", DriveReport("ready", title="X"))   # a late watcher: ignored
    assert read(path)["running"] is False


def test_write_is_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # a reader never sees a half-written file: the new content goes to a temporary
    # file renamed over the old one, and a failed write leaves the old one intact
    path = tmp_path / "status.json"
    status = StatusFile(path, pid=42, clock=lambda: 1000.0)
    before = path.read_text(encoding="utf-8")

    def broken_replace(src: str, dst: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("status.os.replace", broken_replace)
    status.report("/dev/sr0", DriveReport("ready", title="X"))    # logged, not raised
    assert path.read_text(encoding="utf-8") == before
    assert [p.name for p in tmp_path.iterdir()] == ["status.json"]  # no temporary left


def test_unwritable_folder_is_not_fatal(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("")
    status = StatusFile(blocker / "status.json", pid=42, clock=lambda: 1000.0)
    status.report("/dev/sr0", DriveReport("empty"))                # no exception
    status.stopped()
