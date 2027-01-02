"""
options_window.py — the tray's "Advanced options..." window (#284): the options
that do not fit the menu, in the same options.txt the menu writes, one line per
option. It opens with what the file says (a value it cannot read shows as it is,
with its error, so it can be repaired here), and on Save it rereads the file —
a change made from the tray's menu while the window was open is not lost —,
rewrites only the lines changed here, and closes. A value set back to its
default removes its line; a wrong value is said in the window, with its field,
and cannot be saved. An existing file that cannot be read is said in the
window and never written over.

A process of its own, started by the tray like log_window.py (#252): tkinter
wants the main thread of its process, and so does pystray. The window gets the
language and the file from its arguments, as log_window.py gets its title:

    python options_window.py <en|it> <options file>

Everything that can be tested without a display (the values, the checks, which
lines are written, the rows of the form) is in tray_options.py; this file is
only tkinter and wiring.
"""
import sys
import tkinter as tk
import tkinter.font as tkfont
from dataclasses import fields, replace
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any

import osplatform
import window_common
from pipeline import encoder_choices
from tray_model import read_options, texts, write_options
from tray_options import (
    ADVANCED_LAYOUT,
    Advanced,
    Row,
    check_advanced,
    clean,
    error_line,
    parse_advanced,
    picked_mount,
    shipped_loaders,
    update_advanced,
)

POLL_MS = 200          # how often the window checks that the tray is still there


class Form:
    """The window's form: the rows of ADVANCED_LAYOUT, the error line, the buttons."""

    def __init__(self, root: tk.Tk, t: dict[str, str], opened: Advanced, options_path: Path,
                 *, shipped: tuple[str, ...], encoders: tuple[str, ...],
                 unreadable: bool) -> None:
        self.t = t
        self.opened = opened
        self.options_path = options_path
        self.shipped = shipped
        self.encoders = encoders
        self.unreadable = unreadable
        self.values: dict[str, tk.StringVar] = {
            f.name: tk.StringVar(value=getattr(opened, f.name))
            for f in fields(Advanced) if f.name != "debug"}
        self.debug = tk.BooleanVar(value=opened.debug != "")
        # a copy of the default font made bold: ("TkDefaultFont", 10, "bold")
        # would take the named font for a family and come out in another typeface
        self.title_font = tkfont.nametofont("TkDefaultFont").copy()
        self.title_font.configure(size=10, weight="bold")
        frame = ttk.Frame(root, padding=16)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)
        self.row = 0
        self.frame = frame
        self._rows()
        self.error = ttk.Label(frame, style="Error.TLabel")
        self.error.grid(row=self.row, column=0, columnspan=3, sticky="w", pady=(10, 0))
        buttons = ttk.Frame(frame)
        buttons.grid(row=self.row + 1, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        self.save = ttk.Button(buttons, text=t["adv_save"], command=self.save_now)
        self.save.pack(side="right")
        ttk.Button(buttons, text=t["adv_cancel"], command=root.destroy).pack(side="right", padx=8)
        ttk.Button(buttons, text=t["adv_defaults"], command=self.defaults).pack(side="left")

    def _section(self, title: str) -> None:
        ttk.Label(self.frame, text=title, font=self.title_font).grid(
            row=self.row, column=0, columnspan=3, sticky="w", pady=(12 if self.row else 0, 4))
        self.row += 1

    def _line(self, label: str, widget: tk.Widget, hint: str = "",
              button: ttk.Button | None = None) -> None:
        ttk.Label(self.frame, text=label).grid(row=self.row, column=0, sticky="w",
                                                padx=(12, 16), pady=3)
        widget.grid(row=self.row, column=1, sticky="ew" if button else "w", pady=3)
        if button:
            button.grid(row=self.row, column=2, padx=(8, 0))
        self.row += 1
        if hint:
            ttk.Label(self.frame, text=hint, style="Hint.TLabel").grid(
                row=self.row, column=1, columnspan=2, sticky="w", pady=(0, 4))
            self.row += 1

    def _browse(self, name: str, kind: str) -> ttk.Button:
        def pick() -> None:
            got = {"dir": filedialog.askdirectory, "open": filedialog.askopenfilename,
                   "save": filedialog.asksaveasfilename}[kind](parent=self.frame.winfo_toplevel())
            if got:
                self.values[name].set(picked_mount(got) if kind == "dir" else got)
        return ttk.Button(self.frame, text=self.t["adv_browse"], command=pick)

    def _rows(self) -> None:
        for section, rows in ADVANCED_LAYOUT:
            self._section(self.t[section])
            for row in rows:
                self._row(row)

    def _row(self, row: Row) -> None:
        t, values = self.t, self.values
        if row.kind == "check":
            ttk.Checkbutton(self.frame, variable=self.debug, text=t[row.label]).grid(
                row=self.row, column=0, columnspan=3, sticky="w", padx=(12, 16), pady=3)
            self.row += 1
            return
        button = self._browse(row.field, row.browse) if row.browse else None
        if row.kind == "encoder":
            widget: tk.Widget = ttk.Combobox(self.frame, textvariable=values[row.field],
                                             state="readonly", width=14,
                                             values=list(self.encoders))
        elif row.kind == "depth":
            widget = ttk.Spinbox(self.frame, textvariable=values[row.field], from_=0, to=999,
                                 width=6)
        elif row.kind == "port":
            widget = ttk.Spinbox(self.frame, textvariable=values[row.field], from_=1, to=65535,
                                 width=8)
        elif row.kind == "loader":
            widget = ttk.Combobox(self.frame, textvariable=values[row.field], width=30,
                                  values=[*self.shipped, "none"])
        else:                            # "path", "log": a text entry
            widget = ttk.Entry(self.frame, textvariable=values[row.field], width=44)
        self._line(t[row.label], widget, t[row.hint] if row.hint else "", button)

    def current(self) -> Advanced:
        changes: dict[str, Any] = {name: var.get() for name, var in self.values.items()}
        changes["debug"] = "1" if self.debug.get() else ""
        return clean(replace(self.opened, **changes))   # the file keeps no spaces at the ends

    def check(self, *_: object) -> None:
        """A wrong value is said here, with its field, and cannot be saved."""
        if self.unreadable:
            self.error.configure(text=self.t["adv_err_read"])
            self.save.state(["disabled"])
            return
        errors = check_advanced(self.current(), shipped=self.shipped, encoders=self.encoders,
                                opened=self.opened)
        self.error.configure(text=error_line(self.t, errors) if errors else "")
        self.save.state(["disabled"] if errors else ["!disabled"])

    def save_now(self) -> None:
        if self.unreadable:                # an unreadable file is never written over
            return
        fresh = read_options(self.options_path)   # reread: the menu may have written meanwhile
        if fresh is None:                  # it cannot be read now either: left as it is
            self.error.configure(text=self.t["adv_err_read"])
            return
        text = update_advanced(fresh, self.opened, self.current())
        if text != fresh:
            try:
                write_options(self.options_path, text)
            except OSError as e:                   # shown here: the window stays open
                self.error.configure(text=self.t["adv_err_write"].format(e))
                return
        self.frame.winfo_toplevel().destroy()

    def defaults(self) -> None:
        plain = Advanced()
        for name, var in self.values.items():
            var.set(getattr(plain, name))
        self.debug.set(plain.debug != "")

    def run(self, root: tk.Tk) -> None:
        for var in (*self.values.values(), self.debug):
            var.trace_add("write", self.check)
        self.check()
        root.update_idletasks()
        root.minsize(root.winfo_reqwidth(), root.winfo_reqheight())
        gone = window_common.tray_gone()

        def poll() -> None:
            if gone.is_set():                  # the tray is gone: the window goes with it
                root.destroy()
                return
            root.after(POLL_MS, poll)

        root.after(POLL_MS, poll)
        root.mainloop()


def main(argv: list[str]) -> None:
    lang, options_path = argv[0], Path(argv[1])
    t = texts(lang)
    text = read_options(options_path)
    # Linux: dark when the desktop says so; Windows: the native look
    root = window_common.make_root(f"Spinema - {t['adv_title']}",
                                  dark=osplatform.desktop_dark())
    Form(root, t, parse_advanced(text or ""), options_path,
         shipped=shipped_loaders(), encoders=encoder_choices(),
         unreadable=text is None).run(root)


if __name__ == "__main__":
    main(sys.argv[1:])
