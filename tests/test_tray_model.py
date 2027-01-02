"""spinema-tray's logic (#251), without pystray or a display: the status file read,
the menu shown for it, the URL, and starting/stopping Spinema with a fake process."""
import json
import logging
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import tray_model
from log_follow import LogFollower
from status import HEARTBEAT
from tray_model import Controller, Entry, Status, read_status

NOW = 1_800_000_000.0
EN = tray_model.texts("en")
STUCK_WARNING = ("Spinema is not closing: the drive is stuck on a read "
                 f"(still running {tray_model.END_TIMEOUT}s after being killed)")


def _write(path: Path, *, running: bool = True, age: float = 1.0,
           drives: dict[str, dict[str, Any]] | None = None) -> Path:
    path.write_text(json.dumps({"schema": 1, "pid": 42, "running": running,
                                "updated": NOW - age, "drives": drives or {}}),
                    encoding="utf-8")
    return path


def _drive(state: str, title: str | None = None, content_hash: str | None = None,
           lookup: str = "not_run", message: str | None = None) -> dict[str, Any]:
    return {"state": state, "title": title, "content_hash": content_hash, "lookup": lookup,
            "message": message, "retrying": False}


def _entries(status: Status, owned: bool = False,
             drives: tuple[str, ...] = ("/dev/sr0",)) -> dict[str, Entry]:
    return {e.key: e for e in tray_model.menu(status, owned, EN, drives)}


# --- the status file --------------------------------------------------------

def test_read_status_disc_languages(tmp_path: Path) -> None:
    """#285: every language of the disc, for the Options menu; none in an older file."""
    drive = _drive("ready", "Tron") | {"audio_langs": ["eng", "hun"], "sub_langs": ["ita", 3]}
    path = _write(tmp_path / "status.json", drives={"/dev/sr0": drive, "/dev/sr1": _drive("empty")})
    first, second = read_status(path, NOW).drives
    assert (first.audio_langs, first.sub_langs) == (("eng", "hun"), ("ita",))
    assert (second.audio_langs, second.sub_langs) == ((), ())


def test_read_status_running(tmp_path: Path) -> None:
    path = _write(tmp_path / "status.json",
                  drives={"/dev/sr0": _drive("ready", "Tron", "ABC", "found")})
    status = read_status(path, NOW)
    assert status.running
    assert status.drives[0].device == "/dev/sr0"
    assert status.drives[0].title == "Tron"


@pytest.mark.parametrize("content", [None, "", "{not json", "[]", '{"schema": 99}'])
def test_read_status_missing_or_unreadable_is_not_running(tmp_path: Path,
                                                          content: str | None) -> None:
    path = tmp_path / "status.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    assert read_status(path, NOW) == Status(running=False, drives=())


def test_read_status_stale_is_not_running(tmp_path: Path) -> None:
    """A program killed without writing "running": false: its file stops changing."""
    path = _write(tmp_path / "status.json", age=4 * HEARTBEAT,
                  drives={"/dev/sr0": _drive("ready", "Tron")})
    assert read_status(path, NOW) == Status(running=False, drives=())


def test_read_status_stopped_is_not_running(tmp_path: Path) -> None:
    assert not read_status(_write(tmp_path / "s.json", running=False), NOW).running


# --- the menu ---------------------------------------------------------------

def test_menu_not_running() -> None:
    entries = _entries(Status(running=False, drives=()))
    assert entries["title"].label == "Spinema is not running"
    assert entries["start_stop"] == Entry("start_stop", "Start Spinema", enabled=True)
    assert entries["eject"].enabled                       # the drive is there all the same
    assert not entries["thediscdb"].enabled
    assert not entries["restart"].enabled


def test_menu_no_drive_no_eject() -> None:
    assert not _entries(Status(running=False, drives=()), drives=())["eject"].enabled


@pytest.mark.parametrize(("drives", "running", "expected"), [
    ({"/dev/sr0": _drive("empty"), "/dev/sr1": _drive("ready", "Tron")}, True, "/dev/sr1"),
    ({"/dev/sr0": _drive("empty")}, True, "/dev/sr0"),        # opens it to insert a disc
    ({}, False, "/dev/sr0"),                                 # Spinema stopped
])
def test_eject_target(tmp_path: Path, drives: dict[str, dict[str, Any]], running: bool,
                      expected: str) -> None:
    status = read_status(_write(tmp_path / "s.json", running=running, drives=drives), NOW)
    assert tray_model.eject_target(status, ("/dev/sr0", "/dev/sr1")) == expected


def test_menu_running_no_disc(tmp_path: Path) -> None:
    status = read_status(_write(tmp_path / "s.json", drives={"/dev/sr0": _drive("empty")}), NOW)
    entries = _entries(status, owned=True)
    assert entries["title"] == Entry("title", "No disc", enabled=False)
    assert entries["start_stop"] == Entry("start_stop", "Stop Spinema", enabled=True)
    assert entries["restart"].enabled
    assert entries["eject"].enabled                       # to insert a disc
    assert not entries["thediscdb"].enabled
    assert entries["thediscdb"].label == "Contribute this disc to TheDiscDB"


def test_menu_disc_found_on_thediscdb(tmp_path: Path) -> None:
    status = read_status(_write(tmp_path / "s.json", drives={
        "/dev/sr0": _drive("ready", "Blade Runner 2049", "ABC", "found")}), NOW)
    entries = _entries(status, owned=True)
    assert entries["title"].label == "Blade Runner 2049"
    assert not entries["title"].enabled                   # shown, not clickable
    assert entries["eject"].enabled
    assert entries["thediscdb"] == Entry("thediscdb", "Open on TheDiscDB", enabled=True)


@pytest.mark.parametrize("lookup", ["not_found", "not_run", "failed"])
def test_menu_disc_not_found_offers_to_contribute(tmp_path: Path, lookup: str) -> None:
    status = read_status(_write(tmp_path / "s.json", drives={
        "/dev/sr0": _drive("ready", "Tron", "ABC", lookup)}), NOW)
    assert _entries(status)["thediscdb"] == Entry(
        "thediscdb", "Contribute this disc to TheDiscDB", enabled=True)


def test_menu_disc_without_hash_has_no_thediscdb_link(tmp_path: Path) -> None:
    status = read_status(_write(tmp_path / "s.json",
                                drives={"/dev/sr0": _drive("ready", "Tron")}), NOW)
    assert not _entries(status)["thediscdb"].enabled


def test_menu_scanning_and_error(tmp_path: Path) -> None:
    scanning = read_status(_write(tmp_path / "a.json",
                                  drives={"/dev/sr0": _drive("scanning")}), NOW)
    assert _entries(scanning)["title"].label == "Reading the disc..."
    assert _entries(scanning)["eject"].enabled
    error = read_status(_write(tmp_path / "b.json", drives={
        "/dev/sr0": _drive("error", message="cannot decrypt")}), NOW)
    assert _entries(error)["title"].label == "Error: cannot decrypt"


def test_menu_and_tooltip_while_stuck(tmp_path: Path) -> None:
    """#322: while the killed process has not exited, the headline says it is
    stuck, whatever the status file says (it goes stale and would read "not
    running"); Stop stays clickable, it tries again."""
    status = read_status(_write(tmp_path / "s.json", running=False), NOW)
    entries = {e.key: e for e in tray_model.menu(status, True, EN, (), stuck=True)}
    assert entries["title"].label == "Spinema is not closing: the drive is stuck on a read"
    assert entries["start_stop"] == Entry("start_stop", "Stop Spinema", enabled=True)
    assert tray_model.tooltip(status, EN, stuck=True) == \
        "Spinema - Spinema is not closing: the drive is stuck on a read"
    it = tray_model.texts("it")
    stuck_it = {e.key: e for e in tray_model.menu(status, True, it, (), stuck=True)}
    assert stuck_it["title"].label == "Spinema non si chiude: il lettore è bloccato in lettura"
    assert tray_model.tooltip(status, EN) == "Spinema - Spinema is not running"


def test_menu_started_elsewhere_cannot_be_started_or_stopped(tmp_path: Path) -> None:
    """A Spinema started by hand: the tray shows it, and starts no second one."""
    status = read_status(_write(tmp_path / "s.json", drives={"/dev/sr0": _drive("empty")}), NOW)
    entries = _entries(status, owned=False)
    assert entries["start_stop"] == Entry("start_stop", "Running (started elsewhere)",
                                          enabled=False)
    assert not entries["restart"].enabled


def test_menu_second_drive_with_the_disc(tmp_path: Path) -> None:
    status = read_status(_write(tmp_path / "s.json", drives={
        "/dev/sr0": _drive("empty"), "/dev/sr1": _drive("ready", "Tron", "ABC")}), NOW)
    assert _entries(status)["title"].label == "Tron"
    current = tray_model.current_drive(status)
    assert current is not None
    assert current.device == "/dev/sr1"


def test_menu_order_and_italian() -> None:
    """The disc, then Spinema, then the tray's own entries, apart (#252)."""
    it = tray_model.menu(Status(running=False, drives=()), False, tray_model.texts("it"), ())
    assert [e.key for e in it] == ["title", "thediscdb", "-", "start_stop", "restart", "eject",
                                  "-", "options", "output", "-", "quit"]
    assert it[3].label == "Avvia Spinema"
    assert it[7].label == "Opzioni avanzate..."


def test_menu_with_the_options_submenu() -> None:
    submenu = Entry("options_menu", "Options", children=(Entry("opt:lookup", "x"),))
    entries = tray_model.menu(Status(running=False, drives=()), False, EN, (), options=submenu)
    assert entries[7] == submenu


@pytest.mark.parametrize(("owned", "pending", "label"), [
    (True, True, "! Restart (needed for the new options)"),
    (True, False, "Restart Spinema"),
    (False, True, "Restart Spinema"),          # a Spinema not started by the tray
])
def test_menu_restart_needed(owned: bool, pending: bool, label: str) -> None:
    entries = {e.key: e for e in tray_model.menu(Status(running=True, drives=()), owned, EN,
                                                 (), pending=pending)}
    assert entries["restart"].label == label


def test_menu_output_shows_or_hides() -> None:
    status = Status(running=False, drives=())
    shown = tray_model.menu(status, False, EN, (), output_visible=True)
    hidden = tray_model.menu(status, False, EN, ())
    assert [e.label for e in shown if e.key == "output"] == ["Hide output"]
    assert [e.label for e in hidden if e.key == "output"] == ["Show output"]


@pytest.mark.parametrize(("name", "lang"), [("it_IT", "it"), ("it_IT.UTF-8", "it"),
                                            ("Italian_Italy", "it"), ("en_US", "en"),
                                            (None, "en"), ("C", "en")])
def test_language(name: str | None, lang: str) -> None:
    assert tray_model.language(name) == lang


def test_tooltip(tmp_path: Path) -> None:
    assert tray_model.tooltip(Status(running=False, drives=()), EN) \
        == "Spinema - Spinema is not running"
    status = read_status(_write(tmp_path / "s.json",
                                drives={"/dev/sr0": _drive("ready", "Tron")}), NOW)
    assert tray_model.tooltip(status, EN) == "Spinema - Tron"


@pytest.mark.parametrize(("drives", "running", "state"), [
    ({}, False, "stopped"),
    ({"/dev/sr0": _drive("empty")}, True, "idle"),
    ({"/dev/sr0": _drive("scanning")}, True, "busy"),
    ({"/dev/sr0": _drive("ready", "Tron")}, True, "ready"),
    ({"/dev/sr0": _drive("error")}, True, "error"),
])
def test_icon_state(tmp_path: Path, drives: dict[str, dict[str, Any]], running: bool,
                    state: str) -> None:
    status = read_status(_write(tmp_path / "s.json", running=running, drives=drives), NOW)
    assert tray_model.icon_state(status) == state


def test_thediscdb_url() -> None:
    assert tray_model.thediscdb_url("4F0C A") == \
        "https://thediscdb.com/search/disc?dischash=4F0C%20A"


# --- starting and stopping Spinema ------------------------------------------

class FakeProcess:
    def __init__(self, args: list[str], **kwargs: Any) -> None:  # noqa: ANN401
        self.args = args
        self.kwargs = kwargs
        self.stdin: FakeStdin | None = FakeStdin()
        self.returncode: int | None = None
        self.terminated = False
        self.exits_on_eof = True
        self.ignores_terminate = False
        self.ignores_kill = False
        self.killed = False
        self.ends: list[str] = []
        self.on_wait: Callable[[], None] | None = None

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        if self.on_wait is not None:
            self.on_wait()
        if self.killed or (self.terminated and not self.ignores_terminate):
            self.returncode = -9 if self.killed else -15
            return self.returncode
        if self.terminated or self.ends:
            raise subprocess.TimeoutExpired(self.args, timeout or 0)
        stdin = self.stdin
        if self.exits_on_eof and isinstance(stdin, FakeStdin) and stdin.closed:
            self.returncode = 0
            return 0
        raise subprocess.TimeoutExpired(self.args, timeout or 0)

    def terminate(self) -> None:
        self.terminated = True
        self.ends.append("terminate")

    def kill(self) -> None:
        self.ends.append("kill")
        self.killed = not self.ignores_kill


class FakeStdin:
    closed = False

    def close(self) -> None:
        self.closed = True


def _controller(tmp_path: Path, started: list[FakeProcess],
                status: Status | None = None, log: Path | None = None) -> Controller:
    def popen(args: list[str], **kwargs: Any) -> FakeProcess:  # noqa: ANN401
        process = FakeProcess(args, **kwargs)
        started.append(process)
        return process

    return Controller(options=tmp_path / "options.txt", program=["python3", "bd3d_fs.py"],
                      errors=tmp_path / "spinema-console.log",
                      log=log or tmp_path / "spinema.log", popen=popen,  # pyright: ignore[reportArgumentType]
                      status=lambda: status or Status(running=False, drives=()))


def _stop_a_stuck_process(controller: Controller, started: list[FakeProcess]) -> FakeProcess:
    """#322: the started process survives terminate and kill, and stop() with no
    timeout gives up on it: it is stuck."""
    controller.start()
    process = started[0]
    process.exits_on_eof = False
    process.ignores_terminate = True
    process.ignores_kill = True
    controller.stop(timeout=0)
    return process


def test_start_creates_the_options_file_with_lookup(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started)
    controller.start()
    options = (tmp_path / "options.txt").read_text(encoding="utf-8")
    assert "--lookup" in options.splitlines()
    assert started[0].args == ["python3", "bd3d_fs.py", f"@{tmp_path / 'options.txt'}"]
    assert started[0].kwargs["stdin"] == subprocess.PIPE
    assert started[0].kwargs["env"][tray_model.STOP_ON_EOF] == "1"
    assert controller.owned


def test_started_with_the_options_file(tmp_path: Path) -> None:
    """What Spinema was started with: the tray shows "!" once the file says otherwise."""
    (tmp_path / "options.txt").write_bytes(b"--heavy\n")   # LF on Windows too
    controller = _controller(tmp_path, [])
    assert controller.started_with is None
    controller.start()
    assert controller.started_with == "--heavy\n"
    assert controller.options_text() == "--heavy\n"
    (tmp_path / "options.txt").unlink()
    assert controller.options_text() == ""


def test_options_file_line_ends_are_kept(tmp_path: Path) -> None:
    controller = _controller(tmp_path, [])
    controller.write_options("--heavy\r\n--lookup\r\n")
    assert (tmp_path / "options.txt").read_bytes() == b"--heavy\r\n--lookup\r\n"
    assert controller.options_text() == "--heavy\r\n--lookup\r\n"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_options_file_keeps_its_mode(tmp_path: Path) -> None:
    """Replacing it keeps who may read it (Codex review: mkstemp makes 0600 files)."""
    (tmp_path / "options.txt").write_text("--lookup\n", encoding="utf-8")
    (tmp_path / "options.txt").chmod(0o644)
    _controller(tmp_path, []).write_options("--heavy\n")
    assert (tmp_path / "options.txt").stat().st_mode & 0o777 == 0o644


def test_options_file_replaced_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never truncated in place: a Spinema starting meanwhile reads a whole file
    (Codex review). The old file stays when the new one cannot be put in place."""
    controller = _controller(tmp_path, [])
    controller.write_options("--heavy\n")
    controller.write_options("--lookup\n")
    assert [p.name for p in tmp_path.iterdir()] == ["options.txt"]   # no temporary left

    def busy(src: str, dst: Path) -> None:
        raise PermissionError("in use")

    def no_wait(seconds: float) -> None:
        pass

    monkeypatch.setattr(tray_model.os, "replace", busy)
    monkeypatch.setattr(tray_model.time, "sleep", no_wait)
    with pytest.raises(PermissionError):
        controller.write_options("--no-light\n")
    assert controller.options_text() == "--lookup\n"
    assert [p.name for p in tmp_path.iterdir()] == ["options.txt"]


def test_start_keeps_the_users_options(tmp_path: Path) -> None:
    (tmp_path / "options.txt").write_text("--audio-lang=ita\n", encoding="utf-8")
    _controller(tmp_path, []).start()
    assert (tmp_path / "options.txt").read_text(encoding="utf-8") == "--audio-lang=ita\n"


def test_start_twice_starts_one(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started)
    controller.start()
    controller.start()
    assert len(started) == 1


def test_no_start_when_running_elsewhere(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    _controller(tmp_path, started, Status(running=True, drives=())).start()
    assert started == []


def test_stop_closes_stdin(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started)
    controller.start()
    controller.stop()
    assert isinstance(started[0].stdin, FakeStdin)
    assert started[0].stdin.closed
    assert not started[0].terminated
    assert not controller.owned


def test_stop_terminates_a_program_that_does_not_stop(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started)
    controller.start()
    started[0].exits_on_eof = False
    controller.stop(timeout=0)
    assert started[0].terminated


def test_stop_waits_for_a_terminated_program(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started)
    controller.start()
    started[0].exits_on_eof = False
    waits: list[bool] = []
    started[0].on_wait = lambda: waits.append(started[0].terminated)
    controller.stop(timeout=0)
    assert waits == [False, True]                  # reaped after terminate()
    assert started[0].ends == ["terminate"]


def test_stop_kills_a_program_that_ignores_terminate(tmp_path: Path) -> None:
    """Stuck on its way out: killed, so Stop and Quit never hang."""
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started)
    controller.start()
    started[0].exits_on_eof = False
    started[0].ignores_terminate = True
    controller.stop(timeout=0)
    assert started[0].ends == ["terminate", "kill"]
    assert not controller.owned


def test_stop_keeps_a_program_that_survives_kill(tmp_path: Path) -> None:
    """Stuck in the kernel: Stop returns, and it stays the tray's (no Start of a
    second Spinema) until it really exits."""
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started)
    process = _stop_a_stuck_process(controller, started)
    assert controller.owned
    process.returncode = -9                           # it exits at last
    assert not controller.owned


def test_stop_marks_stuck_until_the_process_exits(tmp_path: Path) -> None:
    """#322: a process that survives kill is stuck (a drive read in the
    kernel): stuck from when stop() gives up on it until it really exits."""
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started)
    assert not controller.stuck
    process = _stop_a_stuck_process(controller, started)
    assert controller.stuck
    process.returncode = -9                           # it exits at last
    assert not controller.stuck


def test_a_normal_stop_is_not_stuck(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started)
    controller.start()
    controller.stop()
    assert not controller.stuck


def test_a_stop_that_succeeds_clears_stuck(tmp_path: Path) -> None:
    """Stop again once the stuck process has exited: nothing left to stop, and
    neither stuck nor owned come back."""
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started)
    process = _stop_a_stuck_process(controller, started)
    process.returncode = -9                           # it exits at last
    controller.stop(timeout=0)                       # Stop again: nothing to stop now
    assert not controller.stuck
    assert not controller.owned


def test_a_new_start_clears_stuck(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started)
    process = _stop_a_stuck_process(controller, started)
    assert controller.stuck
    process.returncode = -9
    controller.start()
    assert len(started) == 2
    assert not controller.stuck


def test_the_stuck_warning_goes_to_the_program_log(tmp_path: Path) -> None:
    """#322: the same warning in the file the log window follows, in its format
    (bd3d_fs.py's file handler), so it is there when the window opens."""
    log_path = tmp_path / "state" / "spinema.log"     # the folder does not exist yet
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started, log=log_path)
    _stop_a_stuck_process(controller, started)
    shown = LogFollower(log_path).read()              # what the window shows
    assert re.fullmatch(rf"\d{{4}}-\d{{2}}-\d{{2}} \d{{2}}:\d{{2}}:\d{{2}} "
                        rf"{re.escape(STUCK_WARNING)}\n", shown)


def test_the_stuck_warning_is_appended_to_the_log(tmp_path: Path) -> None:
    """Spinema may have the file open: the tray appends one line, and truncates
    and holds open nothing."""
    log_path = tmp_path / "spinema.log"
    log_path.write_text("2026-01-02 03:04:05 spinema v1.3.0\n", encoding="utf-8")
    follower = LogFollower(log_path)
    assert follower.read() == "2026-01-02 03:04:05 spinema v1.3.0\n"
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started, log=log_path)
    _stop_a_stuck_process(controller, started)
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "2026-01-02 03:04:05 spinema v1.3.0"
    assert re.fullmatch(rf"\d{{4}}-\d{{2}}-\d{{2}} \d{{2}}:\d{{2}}:\d{{2}} "
                        rf"{re.escape(STUCK_WARNING)}", lines[1])
    assert follower.read().endswith(STUCK_WARNING + "\n")


def test_a_log_file_that_cannot_be_written_does_not_break_stop(
        tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """#322: a file that cannot be written (a folder in its place): Stop goes
    on all the same, and says why on its own log."""
    log_path = tmp_path / "spinema.log"
    log_path.mkdir()                                 # opening it for append fails
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started, log=log_path)
    with caplog.at_level(logging.WARNING, logger="spinema-tray"):
        _stop_a_stuck_process(controller, started)
    assert controller.stuck
    assert any("cannot write" in record.message for record in caplog.records)


def test_child_writes_utf8(tmp_path: Path) -> None:
    """Its console file is UTF-8 on Windows too, whatever the code page."""
    started: list[FakeProcess] = []
    _controller(tmp_path, started).start()
    assert started[0].kwargs["env"]["PYTHONIOENCODING"] == "utf-8"


def test_owned_until_the_program_has_exited(tmp_path: Path) -> None:
    """While Spinema unmounts it is still the tray's: Start is not offered, and a
    second Spinema cannot start on the share the first is still releasing."""
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started)
    controller.start()
    seen: list[bool] = []

    def during_stop() -> None:
        seen.append(controller.owned)
        controller.start()                         # a Start click meanwhile

    started[0].on_wait = during_stop
    controller.stop()
    assert seen == [True]
    assert len(started) == 1
    assert not controller.owned


def test_restart_after_a_forced_stop(tmp_path: Path) -> None:
    """A terminated Spinema leaves its status file saying "running" until it goes
    stale: restart starts the new one all the same."""
    started: list[FakeProcess] = []
    running = Status(running=True, drives=())
    controller = _controller(tmp_path, started, status=running)
    controller.start(check_status=False)
    started[0].exits_on_eof = False
    controller.restart()
    assert len(started) == 2
    assert controller.owned


def test_errors_go_to_a_file(tmp_path: Path) -> None:
    """A wrong line in the options file stops Spinema before its log exists:
    its error output goes to a file, not lost."""
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started)
    controller.start()
    stderr = started[0].kwargs["stderr"]
    assert stderr.name == str(tmp_path / "spinema-console.log")
    controller.stop()
    assert stderr.closed


def test_restart_only_its_own(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started, status=Status(running=True, drives=()))
    controller.restart()
    assert started == []


def test_restart(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    controller = _controller(tmp_path, started)
    controller.start()
    controller.restart()
    assert len(started) == 2
    assert isinstance(started[0].stdin, FakeStdin)
    assert started[0].stdin.closed
    assert controller.owned


def test_options_file_is_read_by_spinema(tmp_path: Path) -> None:
    """The file the tray writes is one Spinema reads (`spinema @file`)."""
    import bd3d_fs  # noqa: PLC0415

    _controller(tmp_path, []).start()
    args = bd3d_fs.build_parser().parse_args([f"@{tmp_path / 'options.txt'}"])
    assert args.lookup is True


def test_show_output_is_enabled() -> None:
    assert _entries(Status(running=False, drives=()))["output"].enabled


def _window(tmp_path: Path, started: list[FakeProcess]) -> tray_model.LogWindow:
    def popen(args: list[str], **kwargs: Any) -> FakeProcess:  # noqa: ANN401
        process = FakeProcess(args, **kwargs)
        started.append(process)
        return process

    return tray_model.LogWindow(tmp_path / "spinema.log", "Spinema - output",
                                errors=tmp_path / "log-window.log",
                                popen=popen)  # pyright: ignore[reportArgumentType]


def test_log_window_opens_the_log(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    _window(tmp_path, started).show()
    assert started[0].args[-2:] == [str(tmp_path / "spinema.log"), "Spinema - output"]
    assert started[0].args[-3].endswith("log_window.py")


def test_log_window_shown_again_comes_to_the_front(tmp_path: Path) -> None:
    """A window of another process cannot be raised portably: the open one is
    closed and a new one opens on top."""
    started: list[FakeProcess] = []
    window = _window(tmp_path, started)
    window.show()
    window.show()
    assert started[0].poll() is not None             # the first one is gone
    assert len(started) == 2


def test_log_window_closed_by_the_user_opens_again(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    window = _window(tmp_path, started)
    window.show()
    started[0].returncode = 0                       # the user closed it
    window.show()
    assert not started[0].terminated
    assert len(started) == 2


def test_log_window_visible(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    window = _window(tmp_path, started)
    assert not window.visible
    window.show()
    assert window.visible
    started[0].returncode = 0                       # the user closed it
    assert not window.visible


def test_log_window_ends_with_its_pipe(tmp_path: Path) -> None:
    """Closed by closing its standard input, as Spinema is: if the tray dies,
    the pipe closes and the window goes with it."""
    started: list[FakeProcess] = []
    window = _window(tmp_path, started)
    window.show()
    assert started[0].kwargs["stdin"] == subprocess.PIPE
    window.close()
    assert isinstance(started[0].stdin, FakeStdin)
    assert started[0].stdin.closed
    assert started[0].ends == []                   # it left by itself


def test_log_window_errors_go_to_a_file(tmp_path: Path) -> None:
    """A window that cannot start (no tkinter) says why somewhere: a tray
    started from the menu has no console."""
    started: list[FakeProcess] = []
    window = _window(tmp_path, started)
    window.show()
    assert started[0].kwargs["stderr"].name == str(tmp_path / "log-window.log")
    window.close()
    assert started[0].kwargs["stderr"].closed


def test_log_window_not_shown_after_quit(tmp_path: Path) -> None:
    """A Show racing the tray's Quit must not leave a window behind."""
    started: list[FakeProcess] = []
    window = _window(tmp_path, started)
    window.shut()
    window.show()
    assert started == []


def test_log_window_closed_with_the_tray(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    window = _window(tmp_path, started)
    window.close()                                  # none open: nothing to do
    window.show()
    window.close()
    assert started[0].poll() is not None
    assert not window.visible


# --- the Advanced options window (#284) ----------------------------------------

def _spawn(started: list[FakeProcess]) -> Callable[..., FakeProcess]:
    def popen(args: list[str], **kwargs: Any) -> FakeProcess:  # noqa: ANN401
        process = FakeProcess(args, **kwargs)
        started.append(process)
        return process

    return popen  # pyright: ignore[reportReturnType]


def _options_window(tmp_path: Path, started: list[FakeProcess], lang: str = "it"
                    ) -> tray_model.OptionsWindow:
    return tray_model.OptionsWindow(lang, tmp_path / "options.txt",
                                     errors=tmp_path / "options-window.log",
                                     popen=_spawn(started))


def test_options_window_gets_language_and_file(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    _options_window(tmp_path, started).show()
    assert started[0].args[-3].endswith("options_window.py")
    assert started[0].args[-2:] == ["it", str(tmp_path / "options.txt")]
    assert started[0].kwargs["stdin"] == subprocess.PIPE


def test_options_window_one_at_a_time_comes_to_the_front(tmp_path: Path) -> None:
    """Asked again while open: the open one is replaced, so it comes to the front."""
    started: list[FakeProcess] = []
    window = _options_window(tmp_path, started)
    window.show()
    window.show()
    assert started[0].poll() is not None             # the first one is gone
    assert len(started) == 2
    assert window.visible


def test_options_window_closed_by_the_user_opens_again(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    window = _options_window(tmp_path, started)
    window.show()
    started[0].returncode = 0                       # the user closed it
    window.show()
    assert not started[0].terminated
    assert len(started) == 2


def test_options_window_ends_with_its_pipe_and_with_the_tray(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    window = _options_window(tmp_path, started)
    window.show()
    window.close()                                  # the tray closes its standard input
    assert isinstance(started[0].stdin, FakeStdin)
    assert started[0].stdin.closed
    assert started[0].ends == []                    # it left by itself
    assert not window.visible
    window.show()
    window.shut()                                   # the tray is quitting
    window.show()
    assert len(started) == 2                         # gone with the tray


def test_options_window_errors_go_to_a_file(tmp_path: Path) -> None:
    started: list[FakeProcess] = []
    window = _options_window(tmp_path, started)
    window.show()
    assert started[0].kwargs["stderr"].name == str(tmp_path / "options-window.log")
    window.close()
    assert started[0].kwargs["stderr"].closed


def test_read_and_write_the_options_file(tmp_path: Path) -> None:
    """The module-level pair the window process uses too: the same file, the same
    whole-file rename (Controller.options_text/write_options delegate to it)."""
    path = tmp_path / "options.txt"
    with path.open("w", encoding="utf-8", newline="") as f:
        f.write("--heavy\r\n")
    assert tray_model.read_options(path) == "--heavy\r\n"
    tray_model.write_options(path, "--lookup\n")
    assert tray_model.read_options(path) == "--lookup\n"
    assert path.read_bytes() == b"--lookup\n"
    assert tray_model.read_options(tmp_path / "missing.txt") == ""


def test_options_file_that_cannot_be_read_is_none_not_empty(tmp_path: Path) -> None:
    """#284 review: an existing file that cannot be read (bad encoding, no
    permission) reads as None, not "": nobody may rewrite it over, or the
    user's options would be lost with only the changed line saved."""
    path = tmp_path / "options.txt"
    path.write_bytes(b"--heavy\n\xff\xfe not utf-8\n")
    assert tray_model.read_options(path) is None
    assert _controller(tmp_path, []).options_text() is None


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0,
                    reason="POSIX file modes, not as root")
def test_options_file_without_permission_is_none(tmp_path: Path) -> None:
    path = tmp_path / "options.txt"
    path.write_text("--heavy\n", encoding="utf-8")
    path.chmod(0)
    assert tray_model.read_options(path) is None
