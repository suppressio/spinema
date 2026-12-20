"""status.py: the status file the tray companion reads (#250)."""
import json
from pathlib import Path

import pytest

import status as status_module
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
                                          content_hash="ABC", lookup="found",
                                          audio_langs=("eng", "hun"), sub_langs=("ita",)))
    data = read(path)
    assert data["updated"] == 1003.0
    assert data["drives"] == {
        "/dev/sr0": {"name": "/dev/sr0", "state": "ready", "title": "Tron Legacy",
                     "content_hash": "ABC",
                     "lookup": "found", "message": None, "retrying": False,
                     "audio_langs": ["eng", "hun"], "sub_langs": ["ita"]},
        "/dev/sr1": {"name": "/dev/sr1", "state": "empty", "title": None, "content_hash": None,
                     "lookup": "not_run", "message": None, "retrying": False,
                     "audio_langs": [], "sub_langs": []},
    }


EMPTY: dict[str, object] = {"state": "empty", "title": None, "content_hash": None,
                            "lookup": "not_run", "message": None, "retrying": False,
                            "audio_langs": [], "sub_langs": []}


def test_a_drive_named_for_the_user(tmp_path: Path) -> None:
    """macOS names a drive by its IOKit path; the user reads vendor and product (#311).
    A drive with no name given shows itself."""
    path = tmp_path / "status.json"
    status = StatusFile(path, pid=42, clock=lambda: 1000.0,
                        names={"IOService:/long/IODVDServices": "QEMU QEMU CD-ROM"})
    status.report("IOService:/long/IODVDServices", DriveReport("empty"))
    status.report("/dev/sr0", DriveReport("empty"))
    drives = read(path)["drives"]
    assert drives == {
        "IOService:/long/IODVDServices": {**EMPTY, "name": "QEMU QEMU CD-ROM"},
        "/dev/sr0": {**EMPTY, "name": "/dev/sr0"},
    }


def test_heartbeat_rewrites_the_time_only(tmp_path: Path) -> None:
    path = tmp_path / "status.json"
    now = [1000.0]
    status = StatusFile(path, pid=42, clock=lambda: now[0])
    status.report("E:", DriveReport("error", message="cannot decrypt", retrying=True))
    now[0] = 1010.0
    status.heartbeat()
    data = read(path)
    assert data["updated"] == 1010.0
    assert data["drives"] == {"E:": {"name": "E:", "state": "error", "title": None,
                                     "content_hash": None,
                                     "lookup": "not_run", "message": "cannot decrypt",
                                     "retrying": True, "audio_langs": [],
                                     "sub_langs": []}}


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


def test_failed_write_keeps_the_old_file(tmp_path: Path,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    # the new content goes to a temporary file renamed over the old one: a failed
    # rename leaves the old file intact and no temporary behind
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


def test_rename_retried_while_a_reader_holds_the_file(tmp_path: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows: renaming over a file a reader has open fails with a sharing violation
    # (PermissionError) for a moment; tried again instead of losing the update
    path = tmp_path / "status.json"
    status = StatusFile(path, pid=42, clock=lambda: 1000.0)
    real_replace = status_module.os.replace
    failures = [PermissionError("in use")]

    def busy_once(src: str, dst: str) -> None:
        if failures:
            raise failures.pop()
        real_replace(src, dst)

    monkeypatch.setattr("status.os.replace", busy_once)
    monkeypatch.setattr("status.REPLACE_PAUSE", 0)
    status.report("/dev/sr0", DriveReport("ready", title="X"))
    drives = read(path)["drives"]
    assert isinstance(drives, dict)
    assert "/dev/sr0" in drives


def test_odd_text_in_a_message_is_not_fatal(tmp_path: Path) -> None:
    # an error message can carry a lone surrogate (a path decoded with
    # surrogateescape): replaced, so the file stays valid UTF-8 for any reader,
    # and never an exception out of report()
    path = tmp_path / "status.json"
    status = StatusFile(path, pid=42, clock=lambda: 1000.0)
    status.report("/dev/sr0", DriveReport("error", message="bad \udcff name"))
    drives = read(path)["drives"]
    assert isinstance(drives, dict)
    assert drives["/dev/sr0"]["message"] == "bad ? name"
