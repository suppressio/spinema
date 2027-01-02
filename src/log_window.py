"""
log_window.py — the tray's "Show output" window (#252): Spinema's log as it
grows, read-only, scrolled to the end unless the user scrolled up. Always dark,
on every system.

A process of its own, started by the tray: tkinter wants the main thread of its
process, and so does pystray (on macOS both must own it), so they cannot share
one. Closing the window ends this process only; the tray opens a new one.

    python log_window.py <log file> [title]
"""
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any

import window_common
from log_follow import LogFollower

POLL_MS = 500
MAX_LINES = 5000                 # older lines are dropped from the window
EDGE = 16                        # pixels from the right edge of the screen
TASKBAR = 80                     # pixels from the bottom: the taskbar and the title bar


def main(argv: list[str]) -> None:
    follower = LogFollower(Path(argv[0]))
    # always dark
    root = window_common.make_root(argv[1] if len(argv) > 1 else "Spinema", dark=True)
    style = ttk.Style(root)
    # bottom right, where the tray icon is on Windows and most Linux desktops,
    # above the taskbar. The process is DPI aware on Windows, so Tk reports
    # physical pixels there: at 150% the sizes scale up to keep the window the
    # same size on the desktop (Linux leaves them as they are)
    scale = root.winfo_fpixels("1i") / 96 if sys.platform == "win32" else 1.0
    width, height = round(900 * scale), round(420 * scale)
    x = root.winfo_screenwidth() - width - round(EDGE * scale)
    y = root.winfo_screenheight() - height - round(TASKBAR * scale)
    root.geometry(f"{width}x{height}+{max(x, 0)}+{max(y, 0)}")
    dark = window_common.DARK
    style.configure("Dark.Vertical.TScrollbar", background="#3a3f44", troughcolor=dark["field"],
                    bordercolor=dark["field"], lightcolor="#3a3f44", darkcolor="#3a3f44",
                    arrowcolor="#d6d6d6")
    style.map("Dark.Vertical.TScrollbar", background=[("active", "#50565c"),
                                                        ("disabled", dark["field"])])
    text = tk.Text(root, wrap="word", font="TkFixedFont", bg=dark["field"], fg=dark["fg"],
                   insertbackground=dark["fg"], selectbackground=dark["hot"], borderwidth=0,
                   highlightthickness=0, padx=8, pady=6)
    yview: Any = text.yview  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    bar = ttk.Scrollbar(root, command=yview, style="Dark.Vertical.TScrollbar")
    text.configure(yscrollcommand=bar.set)
    bar.pack(side="right", fill="y")
    text.pack(side="left", fill="both", expand=True)
    text.configure(state="disabled")

    first = [True]
    gone = window_common.tray_gone()     # the tray closes our standard input to close us

    def poll() -> None:
        if gone.is_set():               # tkinter only on its own thread
            root.destroy()
            return
        new = follower.read()
        if new:
            view: tuple[float, float] = text.yview()  # pyright: ignore[reportUnknownMemberType]
            # else the user scrolled up: stay there
            at_end = first[0] or view[1] >= 1.0
            first[0] = False
            text.configure(state="normal")
            text.insert("end", new)
            lines = int(text.index("end-1c").split(".")[0])
            if lines > MAX_LINES:
                text.delete("1.0", f"{lines - MAX_LINES}.0")
            text.configure(state="disabled")
            if at_end:
                text.yview_moveto(1.0)
        root.after(POLL_MS, poll)

    root.after(0, poll)          # once the window is drawn: scrolling needs its size
    root.mainloop()


if __name__ == "__main__":
    main(sys.argv[1:])
