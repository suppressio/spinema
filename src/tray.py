"""
tray.py — spinema-tray (#251): an optional tray icon that starts and stops
Spinema, shows the disc in the drive, ejects it, and opens it on TheDiscDB.

Everything it decides is in tray_model.py (tested without a display); this file
only puts it on screen with pystray, which the headless program never imports.
pystray and Pillow have no type information, so they are loaded as Any.
"""
import importlib
import locale
import logging
import subprocess
import threading
import webbrowser
from typing import Any

import osplatform
import tray_icon
import tray_options
from status import FILE_NAME
from tray_model import (
    Controller,
    Entry,
    LogWindow,
    OptionsWindow,
    Status,
    bin_first_on_path,
    current_drive,
    eject_target,
    icon_state,
    language,
    menu,
    read_status,
    spinema_command,
    texts,
    thediscdb_url,
    tooltip,
)

log = logging.getLogger("spinema-tray")

POLL = 2.0          # seconds between two reads of the status file
OPTIONS_FILE = "options.txt"


class Tray:
    def __init__(self) -> None:
        self.lang = language(locale.getlocale()[0])
        self.t = texts(self.lang)
        self.status_path = osplatform.default_program_log().parent / FILE_NAME
        self.controller = Controller(
            options=osplatform.default_config_dir() / OPTIONS_FILE,
            program=spinema_command(),
            errors=osplatform.default_program_log().parent / "spinema-console.log",
            log=osplatform.default_program_log(),
            popen=subprocess.Popen, status=self.read)
        self.window = LogWindow(
            osplatform.default_program_log(), f"Spinema - {self.t['log_title']}",
            errors=osplatform.default_program_log().parent / "log-window.log",
            popen=subprocess.Popen)
        self.advanced = OptionsWindow(
            self.lang, self.controller.options,
            errors=osplatform.default_program_log().parent / "options-window.log",
            popen=subprocess.Popen)
        self.status = self.read()
        self.owned = False
        self.stuck: bool = False
        self.shown = False
        self.system = tray_options.system_lang(locale.getlocale()[0])
        self.seen_path = self.status_path.parent / tray_options.SEEN_FILE
        self.seen = tray_options.load_seen(self.seen_path)
        self.remember()
        self.options_text = self.controller.options_text()
        self.pending: bool = False
        self.drives = tuple(osplatform.list_drives())
        # for the log: on macOS vendor and product, not the IOKit path (#311)
        self.names = osplatform.drive_names(self.drives)
        self.done = threading.Event()
        self.base: Any = tray_icon.load()
        self.pystray: Any = importlib.import_module("pystray")
        self.icon: Any = self.pystray.Icon(
            "spinema", tray_icon.render(self.base, icon_state(self.status)),
            tooltip(self.status, self.t),
            menu=self.pystray.Menu(self.items))

    def read(self) -> Status:
        return read_status(self.status_path)

    def items(self) -> list[Any]:
        """Rebuilt by pystray on every update_menu()."""
        drive = current_drive(self.status)
        options = tray_options.options_menu(
            tray_options.parse(self.options_text or ""), self.t, self.system, self.seen,
            drive.audio_langs if drive else (), drive.sub_langs if drive else ())
        return [self.item(entry) for entry in
                menu(self.status, self.controller.owned, self.t, self.drives,
                     output_visible=self.window.visible, options=options,
                     pending=self.pending, stuck=self.controller.stuck)]

    def remember(self) -> None:
        """The languages of the disc in the drive join those of earlier discs."""
        drive = current_drive(self.status)
        if drive is None:
            return
        seen = tray_options.merge_seen(self.seen, drive.audio_langs, drive.sub_langs)
        if seen is self.seen:
            return
        self.seen = seen
        try:
            tray_options.save_seen(self.seen_path, seen)
        except OSError as e:           # kept for this run; only the memory is lost
            log.warning("cannot write %s: %s", self.seen_path, e)

    def item(self, entry: Entry) -> Any:  # noqa: ANN401  a pystray item
        if entry.key == "-":
            return self.pystray.Menu.SEPARATOR
        if entry.children:
            return self.pystray.MenuItem(
                entry.label, self.pystray.Menu(*(self.item(c) for c in entry.children)),
                enabled=entry.enabled)
        mark = entry.checked

        def checked(_item: Any) -> bool | None:  # noqa: ANN401  a pystray item
            return mark

        return self.pystray.MenuItem(
            entry.label, self.action(entry.key), enabled=entry.enabled,
            checked=None if mark is None else checked, radio=entry.radio)

    def action(self, key: str) -> Any:  # noqa: ANN401  a callback for pystray
        if key.startswith("opt:"):
            return lambda: self.choose(key)
        actions = {"start_stop": self.start_stop, "eject": self.eject,
                   "thediscdb": self.thediscdb, "options": self.options,
                   "restart": self.restart, "output": self.output, "quit": self.quit}
        return actions.get(key, lambda: None)

    def choose(self, key: str) -> None:
        """An Options menu entry: its line rewritten in the options file."""
        self.controller.ensure_options()
        text = self.controller.options_text()
        if text is None:
            # the file exists but cannot be read: rewriting it would lose every
            # option in it, so it is left as it is (#284 review)
            log.warning("cannot read %s: leaving it as it is", self.controller.options)
            return
        new = tray_options.update(text, tray_options.apply(tray_options.parse(text), key))
        if new != text:
            try:
                self.controller.write_options(new)
            except OSError as e:           # the menu shows the file as it still is
                log.warning("cannot write %s: %s", self.controller.options, e)
        self.refresh()

    def refresh(self) -> None:
        """Only on a change: rebuilding an open menu makes the desktop redraw it (a
        white flash on KDE) and lose the highlighted entry. The options file is
        read on every poll too, so a hand edit shows in the menu."""
        status, owned, shown = self.read(), self.controller.owned, self.window.visible
        stuck = self.controller.stuck
        text = self.controller.options_text()
        # read again on every poll: a drive plugged in after the start (a USB
        # drive on a laptop) is what Eject opens while Spinema is stopped (#321)
        drives = tuple(osplatform.list_drives())
        started = self.controller.started_with
        pending = owned and started is not None and tray_options.pending(started, text or "")
        if (status, owned, shown, stuck, text, pending, drives) == \
                (self.status, self.owned, self.shown, self.stuck, self.options_text,
                 self.pending, self.drives):
            return
        if drives != self.drives:
            self.drives, self.names = drives, osplatform.drive_names(drives)
        self.shown, self.options_text = shown, text
        # stuck too: when the process exits, owned changes but the status file
        # still says what it said until it goes stale (#322)
        if status != self.status or pending != self.pending or stuck != self.stuck:
            self.icon.icon = tray_icon.render(self.base, icon_state(status), pending)
            self.icon.title = tooltip(status, self.t, stuck)
        self.status, self.owned, self.pending, self.stuck = status, owned, pending, stuck
        self.remember()
        self.icon.update_menu()

    def watch(self) -> None:
        while not self.done.wait(POLL):
            self.refresh()

    def in_background(self, action: Any) -> None:  # noqa: ANN401
        """Stopping waits for the unmount: never on pystray's own thread."""
        def run() -> None:
            action()
            self.refresh()
        threading.Thread(target=run, daemon=True).start()

    def start_stop(self) -> None:
        self.in_background(self.controller.stop if self.controller.owned
                           else self.controller.start)

    def restart(self) -> None:
        self.in_background(self.controller.restart)

    def eject(self) -> None:
        device = eject_target(self.status, self.drives)
        if device is None:
            return
        shown = self.names.get(device, device)
        log.info("%s: ejecting", shown)
        if not osplatform.eject(device):
            # Linux refuses while the disc is open (EBUSY): Spinema still reading it
            log.warning("%s: the drive refused to eject (busy reading the disc?)", shown)

    def output(self) -> None:
        if self.window.visible:
            self.window.close()
        else:
            self.window.show()
        self.refresh()

    def thediscdb(self) -> None:
        drive = current_drive(self.status)
        if drive is not None and drive.content_hash:
            webbrowser.open(thediscdb_url(drive.content_hash))

    def options(self) -> None:
        """#284: the Advanced options window (options_window.py), one at a time."""
        self.controller.ensure_options()
        self.advanced.show()

    def quit(self) -> None:
        def run() -> None:
            self.done.set()
            self.window.shut()
            self.advanced.shut()
            self.controller.stop()
            self.icon.stop()
        threading.Thread(target=run, daemon=True).start()

    def run(self) -> None:
        def setup(icon: Any) -> None:  # noqa: ANN401
            icon.visible = True
            self.controller.start()     # not when a Spinema is already running
            self.window.show()          # its output while it starts; closable
            threading.Thread(target=self.watch, daemon=True).start()
        self.icon.run(setup=setup)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
                        datefmt="%H:%M:%S")
    bin_first_on_path()
    Tray().run()


if __name__ == "__main__":
    main()
