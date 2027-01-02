"""
tray_model.py — what spinema-tray (#251) shows and does, without pystray: the
status file read (status.py, #250), the menu built from it, the TheDiscDB link,
and Spinema started and stopped as a child process. tray.py puts this on screen.

Spinema is stopped by closing the pipe on its standard input (STOP_ON_EOF): the
same clean stop as Ctrl+C, and the same on Linux and Windows, where a program
without a console cannot send Ctrl+C. If the tray ends, the pipe closes and its
Spinema stops with it.
"""
import contextlib
import json
import logging
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import quote

from status import HEARTBEAT, REPLACE_PAUSE, REPLACE_TRIES, SCHEMA, STOP_ON_EOF

__all__ = ["STOP_ON_EOF", "Controller", "Drive", "Entry", "IconState", "LogWindow", "OptionsWindow",
           "Status", "Window", "current_drive", "eject_target", "icon_state", "language", "menu",
           "read_options", "read_status", "spinema_command", "texts", "thediscdb_url", "tooltip",
           "write_options"]

log = logging.getLogger("spinema-tray")

# a file not rewritten for this long belongs to a program that is gone (killed)
STALE_AFTER = 3 * HEARTBEAT
STOP_TIMEOUT = 20      # seconds Spinema gets to unmount before it is terminated
END_TIMEOUT = 5        # then for terminate, then for kill

OPTIONS_TEMPLATE = """\
# Spinema options, one per line (spinema --help lists them all), for example:
#   --http-port=8202
# The tray's Options menu sets the common ones and writes them here too.
# Restart Spinema from the tray to apply a change. A " #" after an option starts
# a comment. A line Spinema refuses keeps it from starting: the reason is in
# spinema-console.log, next to spinema.log.
--lookup
"""

TEXTS: dict[str, dict[str, str]] = {
    "en": {
        "not_running": "Spinema is not running", "no_disc": "No disc",
        "scanning": "Reading the disc...", "error": "Error: {}",
        "stuck": "Spinema is not closing: the drive is stuck on a read",
        "start": "Start Spinema", "stop": "Stop Spinema",
        "elsewhere": "Running (started elsewhere)", "eject": "Eject disc",
        "open_thediscdb": "Open on TheDiscDB",
        "contribute": "Contribute this disc to TheDiscDB",
        "options_menu": "Options", "advanced": "Advanced options...",
        "restart": "Restart Spinema", "output": "Show output",
        "restart_needed": "! Restart (needed for the new options)",
        "opt_samba": "Samba share", "opt_dlna": "DLNA share", "opt_lookup": "TheDiscDB lookup",
        "opt_audio_files": "Languages per file", "opt_files_per-language": "One per file",
        "opt_files_single": "All in one file", "opt_files_both": "Both",
        "opt_audio_lang": "Audio languages", "opt_all_audio": "All",
        "opt_subs": "Subtitles", "opt_all_subs": "All", "opt_none": "None",
        "opt_light": "Light copies", "opt_heavy": "Heavy copies",
        "hide_output": "Hide output", "log_title": "output",
        "quit": "Quit",
        "adv_title": "advanced options",
        "adv_video": "Video", "adv_encoder": "Encoder",
        "adv_encoder_hint": "auto tries the graphics card, then falls back to x264 on the CPU",
        "adv_sub_depth": "3D subtitle depth",
        "adv_sub_depth_hint": "pixels; higher = closer to you, 0 = on the screen",
        "adv_loader": "Loading animation", "adv_loader_3d": "Animation for 3D movies",
        "adv_network": "Network and folders", "adv_http_port": "DLNA/HTTP port",
        "adv_mount": "Disks folder", "adv_log": "Log", "adv_program_log": "Program log",
        "adv_log_file": "Pipeline log",
        "adv_debug": "Also record every jump (debug)",
        "adv_browse": "Browse…", "adv_save": "Save", "adv_cancel": "Cancel",
        "adv_defaults": "Defaults",
        "adv_err_comment": "A value cannot contain ' #': Spinema would read it as a comment.",
        "adv_err_empty": "The path cannot be empty.",
        "adv_err_tilde": "'~' is expanded only in the loading animation: give the whole path.",
        "adv_err_encoder": "Choose one of the list.",
        "adv_err_port": "The port must be a number from 1 to 65535.",
        "adv_err_depth": "The depth must be a whole number from 0 to 999.",
        "adv_err_loader": "No such file, nor a shipped animation.",
        "adv_err_mount": "This folder is there already: give a new one, Spinema creates it.",
        "adv_err_read": "The options file cannot be read: it is left as it is, nothing is saved.",
        "adv_err_write": "Cannot save: {}",
    },
    "it": {
        "not_running": "Spinema non è avviato", "no_disc": "Nessun disco",
        "scanning": "Lettura del disco...", "error": "Errore: {}",
        "stuck": "Spinema non si chiude: il lettore è bloccato in lettura",
        "start": "Avvia Spinema", "stop": "Ferma Spinema",
        "elsewhere": "Avviato altrove", "eject": "Espelli disco",
        "open_thediscdb": "Apri su TheDiscDB",
        "contribute": "Aggiungi questo disco a TheDiscDB",
        "options_menu": "Opzioni", "advanced": "Opzioni avanzate...",
        "restart": "Riavvia Spinema", "output": "Mostra output",
        "restart_needed": "! Riavvia (necessario per le nuove opzioni)",
        "opt_samba": "Condivisione Samba", "opt_dlna": "Condivisione DLNA",
        "opt_lookup": "Cerca su TheDiscDB",
        "opt_audio_files": "Lingue per file", "opt_files_per-language": "Una per file",
        "opt_files_single": "Tutte in un file", "opt_files_both": "Entrambi",
        "opt_audio_lang": "Lingue audio", "opt_all_audio": "Tutte",
        "opt_subs": "Sottotitoli", "opt_all_subs": "Tutti", "opt_none": "Nessuno",
        "opt_light": "Copie Light", "opt_heavy": "Copie Heavy",
        "hide_output": "Nascondi output", "log_title": "output",
        "quit": "Esci",
        "adv_title": "opzioni avanzate",
        "adv_video": "Video", "adv_encoder": "Encoder",
        "adv_encoder_hint": "auto prova la scheda video, poi passa a x264 sul processore",
        "adv_sub_depth": "Profondità sottotitoli 3D",
        "adv_sub_depth_hint": "pixel; più alto = più vicino a te, 0 = sullo schermo",
        "adv_loader": "Animazione di caricamento", "adv_loader_3d": "Animazione per i film 3D",
        "adv_network": "Rete e cartelle", "adv_http_port": "Porta DLNA/HTTP",
        "adv_mount": "Cartella dei dischi", "adv_log": "Log",
        "adv_program_log": "Log del programma", "adv_log_file": "Log della pipeline",
        "adv_debug": "Registra anche ogni salto (debug)",
        "adv_browse": "Sfoglia…", "adv_save": "Salva", "adv_cancel": "Annulla",
        "adv_defaults": "Valori predefiniti",
        "adv_err_comment": "Un valore non può contenere ' #': Spinema lo leggerebbe come commento.",
        "adv_err_empty": "Il percorso non può essere vuoto.",
        "adv_err_tilde": "'~' si espande solo nell'animazione di caricamento: percorso intero.",
        "adv_err_encoder": "Scegline uno dalla lista.",
        "adv_err_port": "La porta deve essere un numero da 1 a 65535.",
        "adv_err_depth": "La profondità deve essere un numero intero da 0 a 999.",
        "adv_err_loader": "Nessun file del genere, né un'animazione tra quelle fornite.",
        "adv_err_mount": "Questa cartella esiste già: indicane una nuova, la crea Spinema.",
        "adv_err_read": "Il file delle opzioni non può essere letto: resta com'è, non salvo nulla.",
        "adv_err_write": "Non posso salvare: {}",
    },
}


def language(locale_name: str | None) -> str:
    """"it" for an Italian locale (it_IT.UTF-8 on Linux, Italian_Italy on Windows)."""
    return "it" if locale_name and locale_name.lower().startswith("it") else "en"


def bin_first_on_path() -> None:
    """The installed bin folder (ffmpeg, edge264: looked up by name) goes
    first on PATH, as the spinema commands do: the tray's shortcut runs tray.py directly."""
    bin_dir = Path(__file__).resolve().parent.parent / "bin"
    if bin_dir.is_dir():
        os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"


def texts(lang: str) -> dict[str, str]:
    return TEXTS.get(lang, TEXTS["en"])


@dataclass(frozen=True)
class Drive:
    device: str
    state: str
    title: str | None
    content_hash: str | None
    lookup: str
    message: str | None
    audio_langs: tuple[str, ...] = ()    # every language of the disc (#285)
    sub_langs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Status:
    """What the status file says; running is False when there is no file, it
    cannot be read, the program said it stopped, or the file went stale."""
    running: bool
    drives: tuple[Drive, ...]


NOT_RUNNING = Status(running=False, drives=())


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _texts(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(v for v in value if isinstance(v, str))  # pyright: ignore[reportUnknownVariableType]


def read_status(path: Path, now: float | None = None) -> Status:
    """The status file, read and closed at once (Windows renames over it)."""
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return NOT_RUNNING
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:  # pyright: ignore[reportUnknownMemberType]
        return NOT_RUNNING
    fields: dict[str, Any] = data  # pyright: ignore[reportUnknownVariableType]
    updated = fields.get("updated")
    now = time.time() if now is None else now
    if fields.get("running") is not True or not isinstance(updated, (int, float)) \
            or now - updated > STALE_AFTER:
        return NOT_RUNNING
    drives: list[Drive] = []
    raw_drives = fields.get("drives")
    if isinstance(raw_drives, dict):
        for device, raw in raw_drives.items():  # pyright: ignore[reportUnknownVariableType]
            if not isinstance(device, str) or not isinstance(raw, dict):
                continue
            report: dict[str, Any] = raw  # pyright: ignore[reportUnknownVariableType]
            drives.append(Drive(device, _text(report.get("state")) or "empty",
                                _text(report.get("title")), _text(report.get("content_hash")),
                                _text(report.get("lookup")) or "not_run",
                                _text(report.get("message")),
                                _texts(report.get("audio_langs")),
                                _texts(report.get("sub_langs"))))
    return Status(running=True, drives=tuple(drives))


def current_drive(status: Status) -> Drive | None:
    """The drive the menu is about: the first one with a disc in it."""
    return next((d for d in status.drives if d.state != "empty"), None)


def thediscdb_url(content_hash: str) -> str:
    """TheDiscDB's own hash search: the disc's page when it is catalogued, else
    its "Submit this disc" flow (research in #247)."""
    return f"https://thediscdb.com/search/disc?dischash={quote(content_hash)}"


def _headline(status: Status, t: dict[str, str], stuck: bool = False) -> str:
    if stuck:
        # the status file goes stale and would read "not running": until the
        # killed process exits, the headline says it is stuck (#322)
        return t["stuck"]
    if not status.running:
        return t["not_running"]
    drive = current_drive(status)
    if drive is None:
        return t["no_disc"]
    if drive.state == "scanning":
        return t["scanning"]
    if drive.state == "error":
        return t["error"].format(drive.message or "?")
    return drive.title or t["no_disc"]


@dataclass(frozen=True)
class Entry:
    """checked: a check mark (None: none); radio: shown as one of a choice;
    children: a submenu."""
    key: str
    label: str
    enabled: bool = True
    checked: bool | None = None
    radio: bool = False
    children: tuple["Entry", ...] = ()


def eject_target(status: Status, drives: Sequence[str]) -> str | None:
    """The drive Eject opens: the one with the disc, else the first drive (to
    insert a disc), also while Spinema is stopped."""
    drive = current_drive(status) if status.running else None
    if drive is not None:
        return drive.device
    known = [d.device for d in status.drives] or list(drives)
    return known[0] if known else None


SEPARATOR = Entry("-", "", enabled=False)


def menu(status: Status, owned: bool, t: dict[str, str], drives: Sequence[str],
         output_visible: bool = False, options: Entry | None = None,
         pending: bool = False, stuck: bool = False) -> list[Entry]:
    """The tray menu for this status; owned: the tray started this Spinema;
    drives: this machine's optical drives (osplatform.list_drives());
    output_visible: the log window is open; options: the Options submenu
    (tray_options.options_menu), else only the entry that opens the file;
    pending: the options file changed since the tray started Spinema;
    stuck: stop() gave up on a killed process that has not exited yet (#322).
    Entries with key "-" are separators."""
    drive = current_drive(status) if status.running else None
    if owned:
        start_stop = Entry("start_stop", t["stop"])   # clickable while stuck: it tries again
    elif status.running:             # started by hand: shown, never started twice
        start_stop = Entry("start_stop", t["elsewhere"], enabled=False)
    else:
        start_stop = Entry("start_stop", t["start"])
    found = drive is not None and drive.lookup == "found"
    return [
        Entry("title", _headline(status, t, stuck), enabled=False),
        Entry("thediscdb", t["open_thediscdb"] if found else t["contribute"],
              enabled=drive is not None and bool(drive.content_hash)),
        SEPARATOR,
        start_stop,
        Entry("restart", t["restart_needed"] if owned and pending else t["restart"],
              enabled=owned),
        Entry("eject", t["eject"], enabled=eject_target(status, drives) is not None),
        SEPARATOR,
        options or Entry("options", t["advanced"]),
        Entry("output", t["hide_output"] if output_visible else t["output"]),
        SEPARATOR,
        Entry("quit", t["quit"]),
    ]


def tooltip(status: Status, t: dict[str, str], stuck: bool = False) -> str:
    return f"Spinema - {_headline(status, t, stuck)}"


IconState = Literal["stopped", "idle", "busy", "ready", "error"]


def icon_state(status: Status) -> IconState:
    if not status.running:
        return "stopped"
    drive = current_drive(status)
    if drive is None:
        return "idle"
    if drive.state == "scanning":
        return "busy"
    return "error" if drive.state == "error" else "ready"


class Process(Protocol):
    stdin: Any

    def poll(self) -> int | None: ...
    def wait(self, timeout: float | None = None) -> int: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...


def spinema_command() -> list[str]:
    """Spinema next to this file, with this Python: the tray and the program are
    installed together (the .deb, install.sh, the Windows installer)."""
    return [sys.executable, str(Path(__file__).with_name("bd3d_fs.py"))]


def end_process(process: Process) -> bool:
    """terminate, then kill, each with a timeout: Stop and Quit never hang on a
    stuck process. False when it is still there."""
    for end in (process.terminate, process.kill):
        end()
        try:
            process.wait(END_TIMEOUT)            # reaped
        except subprocess.TimeoutExpired:
            continue
        return True
    return False


def _append_to_program_log(path: Path, message: str) -> None:
    """One line in the program's log file, in the format of its own lines, so
    the log window (#252) shows it like any other. A file that cannot be
    written must not break Stop or Quit: say it and go on."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError as e:
        log.warning("cannot write the log file %s: %s", path, e)


def read_options(path: Path) -> str | None:
    """The options file now; "" when it is missing, None when it exists but
    cannot be read (permissions, bad encoding): then nobody may write over it —
    a Save that rewrote the file would lose every option in it (#284 review)."""
    try:
        with path.open(encoding="utf-8", newline="") as f:  # line ends kept
            return f.read()
    except FileNotFoundError:
        return ""
    except (OSError, ValueError):
        return None


def write_options(path: Path, text: str) -> None:
    """The options file changed; line ends written as given (a Windows file
    keeps its CRLF, a Linux one its LF). Written whole to a temporary file
    renamed over the old one: a Spinema starting meanwhile reads either the
    old file or the new one, never half of it. The tray's menu and the
    Advanced options window (#284) both write through here."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".options-", suffix=".tmp", dir=path.parent)
    try:
        with contextlib.suppress(OSError):  # mkstemp's 0600 would replace the file's own mode
            os.chmod(tmp, stat.S_IMODE(path.stat().st_mode))
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        for attempt in range(REPLACE_TRIES):
            try:
                os.replace(tmp, path)
            except PermissionError:    # Windows: a reader has it open right now
                if attempt == REPLACE_TRIES - 1:
                    raise
                time.sleep(REPLACE_PAUSE)
            else:
                return
    finally:
        Path(tmp).unlink(missing_ok=True)


class Controller:
    """Starts Spinema as a child (`spinema @<options file>`), stops and restarts it."""

    def __init__(self, options: Path, program: Sequence[str], errors: Path, log: Path,
                 popen: Callable[..., Process], status: Callable[[], Status]) -> None:
        self.options = options
        self.errors = errors
        self.log = log                  # the program's log, for the warnings the log window reads
        self._program = list(program)
        self._errors: Any = None
        # Start and Stop run on threads of their own: one at a time
        self._lock = threading.RLock()
        self._popen = popen
        self._status = status
        self._process: Process | None = None
        self._stuck: Process | None = None    # the process stop() gave up on (#322)
        # the options file as Spinema was started with it (None: never started)
        self.started_with: str | None = None

    @property
    def owned(self) -> bool:
        return self._process is not None and self._process.poll() is None

    @property
    def stuck(self) -> bool:
        """True from when stop() gave up on a killed process until that process
        exits (a drive read stuck in the kernel survives even kill): the menu
        and the tooltip say so (#322). False during a normal stop."""
        process = self._stuck
        return process is not None and process.poll() is None

    def ensure_options(self) -> None:
        """Created on first start with --lookup, so the TheDiscDB entry knows
        whether the disc is catalogued; the user's own file is never touched."""
        if not self.options.exists():
            self.options.parent.mkdir(parents=True, exist_ok=True)
            self.options.write_text(OPTIONS_TEMPLATE, encoding="utf-8")

    def options_text(self) -> str | None:
        """The options file now; None when it exists but cannot be read: the
        menu then leaves it as it is instead of rewriting it (#284 review)."""
        return read_options(self.options)

    def write_options(self, text: str) -> None:
        """The Options menu's change; the same write the window does (#284)."""
        write_options(self.options, text)

    def start(self, check_status: bool = True) -> None:
        """check_status: not when another Spinema is running (started by hand)."""
        with self._lock:
            if self.owned or (check_status and self._status().running):
                return
            self.ensure_options()
            self.started_with = self.options_text()
            self._close_errors()
            self.errors.parent.mkdir(parents=True, exist_ok=True)
            # its warnings and errors, rewritten on every start: one before its log
            # starts (a wrong option) lands here too
            self._errors = self.errors.open("w", encoding="utf-8")
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            self._process = self._popen(
                [*self._program, f"@{self.options}"], stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=self._errors,
                env={**os.environ, STOP_ON_EOF: "1", "PYTHONIOENCODING": "utf-8"},
                creationflags=flags)
            self._stuck = None

    def stop(self, timeout: float = STOP_TIMEOUT) -> None:
        """Owned until it has exited: no second Spinema on a share still in use."""
        with self._lock:
            process = self._process
            if process is not None and process.poll() is None:
                if process.stdin is not None:
                    process.stdin.close()        # Spinema unmounts and exits
                try:
                    process.wait(timeout)
                except subprocess.TimeoutExpired:
                    if not end_process(process):
                        # stuck in the kernel (a drive read): still ours, so no
                        # second Spinema starts; owned turns False once it exits
                        message = (f"Spinema is not closing: the drive is stuck on a read "
                                   f"(still running {END_TIMEOUT}s after being killed)")
                        log.warning("%s", message)
                        self._stuck = process
                        _append_to_program_log(self.log, message)
                        return
            self._process = None
            self._stuck = None
            self._close_errors()

    def _close_errors(self) -> None:
        if self._errors is not None:
            self._errors.close()
            self._errors = None

    def restart(self) -> None:
        """A terminated Spinema's status file says "running" until it is stale:
        not a reason to start nothing."""
        with self._lock:
            if not self.owned:               # never a second one next to a hand-started one
                return
            self.stop()
            self.start(check_status=False)


class Window:
    """A tray window as a process of its own (log_window.py #252, options_window.py
    #284): tkinter and pystray each want their process's main thread. Like Spinema
    it ends when its standard input closes, so it goes with a tray that dies."""

    def __init__(self, script: str, args: Sequence[str], errors: Path,
                 popen: Callable[..., Process]) -> None:
        self._command = [sys.executable, str(Path(__file__).with_name(script)), *args]
        self.errors = errors
        self._popen = popen
        self._process: Process | None = None
        self._errors: Any = None
        self._shut = False
        self._lock = threading.Lock()    # Show (pystray's thread) and Quit (its own)

    @property
    def visible(self) -> bool:
        """Open: closing it with its own button ends its process."""
        process = self._process           # once: another thread may close it meanwhile
        return process is not None and process.poll() is None

    def show(self) -> None:
        """Opens it; one already open is replaced, so it comes to the front (a
        window of another process cannot be raised the same way everywhere)."""
        with self._lock:
            if self._shut:
                return
            self._close()
            self.errors.parent.mkdir(parents=True, exist_ok=True)
            # a window that cannot start (no tkinter) says why here
            self._errors = self.errors.open("w", encoding="utf-8")
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            self._process = self._popen(self._command, stdin=subprocess.PIPE,
                                        stdout=subprocess.DEVNULL, stderr=self._errors,
                                        creationflags=flags)

    def close(self) -> None:
        with self._lock:
            self._close()

    def shut(self) -> None:
        """Closes it for good: the tray is quitting."""
        with self._lock:
            self._shut = True
            self._close()

    def _close(self) -> None:
        process, self._process = self._process, None
        if process is not None and process.poll() is None:
            if process.stdin is not None:
                process.stdin.close()        # it leaves by itself
            try:
                process.wait(END_TIMEOUT)
            except subprocess.TimeoutExpired:
                end_process(process)
        if self._errors is not None:
            self._errors.close()
            self._errors = None


class LogWindow(Window):
    """The "Show output" window (log_window.py, #252)."""

    def __init__(self, log: Path, title: str, errors: Path,
                 popen: Callable[..., Process]) -> None:
        super().__init__("log_window.py", [str(log), title], errors, popen)


class OptionsWindow(Window):
    """The "Advanced options..." window (options_window.py, #284): the language and
    the options file come as its arguments, as log_window.py gets its title."""

    def __init__(self, lang: str, options: Path, errors: Path,
                 popen: Callable[..., Process]) -> None:
        super().__init__("options_window.py", [lang, str(options)], errors, popen)
