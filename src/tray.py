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
from pathlib import Path
from typing import Any

import osplatform
from status import FILE_NAME
from tray_model import (
    Controller,
    IconState,
    LogWindow,
    Status,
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
COLORS: dict[IconState, str] = {"stopped": "#8a8a8a", "idle": "#3d7bd9", "busy": "#e0a020",
                                "ready": "#2e9e4f", "error": "#d03b3b"}


def icon_image(state: IconState) -> Any:  # noqa: ANN401  a PIL image
    """A disc in the state's colour: a placeholder until the real icon (#254)."""
    image_module: Any = importlib.import_module("PIL.Image")
    draw_module: Any = importlib.import_module("PIL.ImageDraw")
    size = 64
    image = image_module.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = draw_module.Draw(image)
    draw.ellipse((2, 2, size - 3, size - 3), fill=COLORS[state], outline="#202020", width=2)
    draw.ellipse((25, 25, size - 26, size - 26), fill=(0, 0, 0, 0), outline="#202020", width=2)
    return image


def open_file(path: Path) -> None:
    """In the user's default editor."""
    if osplatform.WINDOWS:
        import os  # noqa: PLC0415  os.startfile exists on Windows only
        getattr(os, "startfile")(str(path))  # noqa: B009  hidden from pyright off Windows
    else:
        subprocess.Popen(["xdg-open", str(path)])


class Tray:
    def __init__(self) -> None:
        self.t = texts(language(locale.getlocale()[0]))
        self.status_path = osplatform.default_program_log().parent / FILE_NAME
        self.controller = Controller(
            options=osplatform.default_config_dir() / OPTIONS_FILE,
            program=spinema_command(),
            errors=osplatform.default_program_log().parent / "spinema-console.log",
            popen=subprocess.Popen, status=self.read)
        self.window = LogWindow(
            osplatform.default_program_log(), f"Spinema - {self.t['log_title']}",
            errors=osplatform.default_program_log().parent / "log-window.log",
            popen=subprocess.Popen)
        self.status = self.read()
        self.owned = False
        self.shown = False
        self.drives = tuple(osplatform.list_drives())
        self.done = threading.Event()
        self.pystray: Any = importlib.import_module("pystray")
        self.icon: Any = self.pystray.Icon(
            "spinema", icon_image(icon_state(self.status)), tooltip(self.status, self.t),
            menu=self.pystray.Menu(self.items))

    def read(self) -> Status:
        return read_status(self.status_path)

    def items(self) -> list[Any]:
        """Rebuilt by pystray on every update_menu()."""
        actions = {"start_stop": self.start_stop, "eject": self.eject,
                   "thediscdb": self.thediscdb, "options": self.options,
                   "restart": self.restart, "output": self.output, "quit": self.quit}
        return [self.pystray.Menu.SEPARATOR if entry.key == "-" else
                self.pystray.MenuItem(entry.label, actions.get(entry.key, lambda: None),
                                      enabled=entry.enabled)
                for entry in menu(self.status, self.controller.owned, self.t, self.drives,
                                  output_visible=self.window.visible)]

    def refresh(self) -> None:
        """Only on a change: rebuilding an open menu makes the desktop redraw it (a
        white flash on KDE) and lose the highlighted entry."""
        status, owned, shown = self.read(), self.controller.owned, self.window.visible
        if (status, owned, shown) == (self.status, self.owned, self.shown):
            return
        self.shown = shown
        if status != self.status:
            self.icon.icon = icon_image(icon_state(status))
            self.icon.title = tooltip(status, self.t)
        self.status, self.owned = status, owned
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
        log.info("%s: ejecting", device)
        if not osplatform.eject(device):
            # Linux refuses while the disc is open (EBUSY): Spinema still reading it
            log.warning("%s: the drive refused to eject (busy reading the disc?)", device)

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
        self.controller.ensure_options()
        open_file(self.controller.options)

    def quit(self) -> None:
        def run() -> None:
            self.done.set()
            self.window.shut()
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
    Tray().run()


if __name__ == "__main__":
    main()
