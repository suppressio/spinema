"""
log_window.py — the tray's "Show output" window (#252): Spinema's log as it
grows, read-only, scrolled to the end unless the user scrolled up.

A process of its own, started by the tray: tkinter wants the main thread of its
process, and so does pystray (on macOS both must own it), so they cannot share
one. Closing the window ends this process only; the tray opens a new one.

    python log_window.py <log file> [title]
"""
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import scrolledtext

from log_follow import LogFollower

POLL_MS = 500
MAX_LINES = 5000                 # older lines are dropped from the window
EDGE = 16                        # pixels from the right edge of the screen
TASKBAR = 80                     # pixels from the bottom: the taskbar and the title bar


def main(argv: list[str]) -> None:
    follower = LogFollower(Path(argv[0]))
    root = tk.Tk()
    root.title(argv[1] if len(argv) > 1 else "Spinema")
    # bottom right, where the tray icon is on Windows and most Linux desktops,
    # above the taskbar
    width, height = 900, 420
    x = root.winfo_screenwidth() - width - EDGE
    y = root.winfo_screenheight() - height - TASKBAR
    root.geometry(f"{width}x{height}+{max(x, 0)}+{max(y, 0)}")
    text = scrolledtext.ScrolledText(root, wrap="word", font="TkFixedFont")
    text.pack(fill="both", expand=True)
    text.configure(state="disabled")

    first = [True]
    # the tray closes our standard input to close us, or by dying
    tray_gone = threading.Event()

    def watch_stdin() -> None:
        stream = sys.stdin
        if stream is None:                   # pythonw by hand: nothing to watch
            return
        for _line in stream:
            pass
        tray_gone.set()

    threading.Thread(target=watch_stdin, daemon=True).start()

    def poll() -> None:
        if tray_gone.is_set():               # tkinter only on its own thread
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
