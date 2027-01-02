"""
window_common.py — what the tray's two tkinter windows share (#252, #284):
Spinema's icon and window className, the dark palette, sharp text on a scaled
Windows display, and the watch on the standard input that closes the window
when the tray goes. Used by log_window.py and options_window.py, so the two
look the same; everything testable without a display is in tray_options.py
and tray_model.py.
"""
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any

ICON_PNG = Path(__file__).resolve().parent.parent / "icons" / "spinema.png"

# the dark palette of the approved trial: the log window is always this, the
# options window on Linux when the desktop says dark
DARK = {"bg": "#2a2e32", "field": "#1e2124", "fg": "#e0e0e0", "edge": "#50565c",
        "hot": "#3d6fa5", "button": "#3a3f44", "error": "#ff7b72", "hint": "#9aa0a6"}
LIGHT_ERROR = "#c01c28"
LIGHT_HINT = "#666666"


def sharp_on_scaled_windows() -> None:
    """Windows only, before Tk(): this process draws its own pixels, so text
    stays sharp on a display scaled at 150%. Like os.startfile, windll exists
    on Windows only, hence the getattr."""
    if sys.platform == "win32":
        import ctypes  # noqa: PLC0415
        windll: Any = getattr(ctypes, "windll")  # noqa: B009  Windows only, like os.startfile
        windll.shcore.SetProcessDpiAwareness(1)    # system DPI aware


def set_icon(root: tk.Tk) -> None:
    """Spinema's icon instead of tkinter's feather: the PNG plus subsampled
    copies, so the window manager has a size to pick at every small one.
    subsample keeps one pixel in n, it does not smooth; iconphoto takes its own
    copy of the images (Tk's wm manual), so nothing has to stay referenced."""
    photo = tk.PhotoImage(file=str(ICON_PNG))
    root.iconphoto(True, photo, *(photo.subsample(n) for n in (2, 4, 8, 16)))


def _dark_palette(root: tk.Tk, style: ttk.Style) -> None:
    bg, field, fg, edge, hot = DARK["bg"], DARK["field"], DARK["fg"], DARK["edge"], DARK["hot"]
    root.configure(bg=bg)
    style.configure(".", background=bg, foreground=fg, fieldbackground=field,
                    bordercolor=edge, lightcolor=bg, darkcolor=bg, troughcolor=field,
                    arrowcolor=fg, insertcolor=fg, selectbackground=hot, selectforeground="#ffffff")
    style.configure("TButton", background=DARK["button"])
    style.configure("TCheckbutton", indicatorbackground=field, indicatorforeground=fg)
    style.map("TButton", background=[("disabled", bg), ("active", edge)],
              foreground=[("disabled", "#7a7a7a")])
    style.map("TCheckbutton", background=[("active", bg)],
              indicatorbackground=[("selected", hot)])
    style.map("TCombobox", fieldbackground=[("readonly", field)], foreground=[("readonly", fg)],
              background=[("active", edge)], selectbackground=[("readonly", field)],
              selectforeground=[("readonly", fg)])
    for w in ("TCombobox", "TSpinbox"):
        style.configure(w, background=DARK["button"])
    for k, v in (("background", field), ("foreground", fg),
                 ("selectBackground", hot), ("selectForeground", "#ffffff")):
        root.option_add(f"*TCombobox*Listbox.{k}", v)  # pyright: ignore[reportUnknownMemberType]


def make_root(title: str, *, dark: bool) -> tk.Tk:
    """A window of the tray: className "Spinema" (GNOME on Wayland takes a window's
    icon from its launcher's StartupWMClass), Spinema's icon, sharp on a scaled
    Windows display. The clam theme on Linux and macOS; on Windows the native look
    unless `dark` (the log window is dark on every system). The process is DPI
    aware on Windows, so Tk reports physical pixels there: a caller that wants a
    size in the desktop's own units scales it itself (log_window.py does)."""
    sharp_on_scaled_windows()
    root = tk.Tk(className="Spinema")
    set_icon(root)
    root.title(title)
    style = ttk.Style(root)
    if dark or sys.platform != "win32":
        style.theme_use("clam")
    if dark:
        _dark_palette(root, style)
    style.configure("Error.TLabel", foreground=DARK["error"] if dark else LIGHT_ERROR)
    style.configure("Hint.TLabel", foreground=DARK["hint"] if dark else LIGHT_HINT)
    return root


def tray_gone() -> threading.Event:
    """An event set when this process's standard input closes: the tray closed
    it, or died. The window's poll checks it and destroys itself (tkinter only
    on its own thread)."""
    gone = threading.Event()

    def watch() -> None:
        stream = sys.stdin
        if stream is None:                   # pythonw by hand: nothing to watch
            return
        for _line in stream:
            pass
        gone.set()

    threading.Thread(target=watch, daemon=True).start()
    return gone
