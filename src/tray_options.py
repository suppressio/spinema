"""
tray_options.py — the tray's Options menu (#275) and Advanced options window
(#284), read from and written to the options file the tray starts Spinema with
(`spinema @options.txt`). One file: the menu shows what the file says, a choice
in the menu rewrites that one line, the window rewrites the lines it changed,
and a hand edit shows in both. Everything else in the file (comments, options
neither handles, their order) is left as it is; an option set back to its
default is removed.

Lines are read as Spinema reads them (bd3d_fs.OptionsFileParser): one option a
line, `--name=value` or `--name value`, `#` comments; when an option is given
twice the last one wins, as in argparse.
"""
import json
import locale
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from langs import lang, lang_list
from osplatform import (
    default_mount_point,
    default_program_log,
    default_temp_dir,
    fuse_creates_mount_point,
)
from tray_model import SEPARATOR, Entry

__all__ = ["ADVANCED_LAYOUT", "ADVANCED_NAMES", "DISC", "ENCODER_CHOICES", "SEEN_FILE", "Advanced",
           "Options", "Row", "Seen", "apply", "check_advanced", "clean", "error_line", "load_seen",
           "merge_seen", "options_menu", "parse", "parse_advanced", "pending", "picked_mount",
           "save_seen", "shipped_loaders", "system_lang", "update", "update_advanced"]

DISC = "\N{FISHEYE}"       # ◉ marks the languages of the disc in the drive
SEEN_FILE = "seen-languages.json"

SHARES = ("samba", "dlna", "both")
AUDIO_FILES = ("per-language", "single", "both")
CHOICES = {"share": SHARES, "audio_files": AUDIO_FILES}
_COMMENT = re.compile(r"\s+#.*$")


@dataclass(frozen=True)
class Options:
    """The options the menu handles, with Spinema's defaults (bd3d_fs.build_parser)."""
    share: str = "samba"
    lookup: bool = False
    audio_files: str = "per-language"
    audio_lang: tuple[str, ...] | None = None    # None: every language ("all")
    subs: tuple[str, ...] | None = None          # None: all; (): none
    light: bool = True
    heavy: bool = False


# the option names of each field: a line with any of them is that field's line
NAMES: dict[str, tuple[str, ...]] = {
    "share": ("--share",), "lookup": ("--lookup",), "audio_files": ("--audio-files",),
    "audio_lang": ("--audio-lang",), "subs": ("--subs",),
    "light": ("--light", "--no-light"), "heavy": ("--heavy", "--no-heavy"),
}


def _split(line: str) -> tuple[str, str | None] | None:
    """(name, value) of an option line, as Spinema splits it; None for anything else."""
    text = line.strip()
    if not text.startswith("--"):
        return None
    text = _COMMENT.sub("", text)
    if "=" in text.split(None, 1)[0]:
        name, value = text.split("=", 1)
        return name, value.strip()
    parts = text.split(None, 1)
    return parts[0], parts[1].strip() if len(parts) > 1 else None


def _field_of(name: str, names: dict[str, tuple[str, ...]] = NAMES) -> str | None:
    return next((f for f, ns in names.items() if name in ns), None)


def _value(field: str, name: str, value: str | None) -> Any:  # noqa: ANN401
    """The field's value for one line; Options' default for one Spinema refuses."""
    default: Any = getattr(Options(), field)
    if field in ("lookup", "light", "heavy"):
        return not name.startswith("--no-")
    if value is None:
        return default
    if field in CHOICES:
        return value if value in CHOICES[field] else default
    words = value.strip().lower()
    if words in ("all", "none"):
        return None if words == "all" or field != "subs" else ()
    return tuple(lang_list(value)) or default


def parse(text: str) -> Options:
    found: dict[str, Any] = {}
    for line in text.splitlines():
        option = _split(line)
        if option is None:
            continue
        field = _field_of(option[0])
        if field is not None:
            found[field] = _value(field, *option)
    return replace(Options(), **found)


def _line(field: str, value: Any) -> str | None:  # noqa: ANN401
    """The line that sets this value; None for the default (no line)."""
    if value == getattr(Options(), field):
        return None
    if field == "lookup":
        return "--lookup"
    if field in ("light", "heavy"):
        return f"--{'' if value else 'no-'}{field}"
    if field in ("audio_lang", "subs"):
        return f"--{field.replace('_', '-')}={','.join(value) or 'none'}"
    return f"--{field.replace('_', '-')}={value}"


def _set(lines: list[str], field: str, new: str | None, newline: str,
         names: dict[str, tuple[str, ...]] = NAMES) -> list[str]:
    """Its last line rewritten in place (indent and comment kept), the others dropped;
    appended when there is none; all dropped when new is None."""
    mine = [n for n, line in enumerate(lines)
            if (o := _split(line)) is not None and _field_of(o[0], names) == field]
    keep = mine[-1] if mine and new is not None else None
    out: list[str] = []
    for n, line in enumerate(lines):
        if n == keep and new is not None:
            body = line.rstrip("\r\n")
            ending = line[len(body):]
            indent = body[:len(body) - len(body.lstrip())]
            comment = _COMMENT.search(body.strip())
            out.append(f"{indent}{new}{comment.group(0) if comment else ''}{ending}")
        elif n not in mine:
            out.append(line)
    if new is not None and keep is None:
        if out and not out[-1].endswith(("\n", "\r")):
            out[-1] += newline
        out.append(new + newline)
    return out


def update(text: str, options: Options) -> str:
    """The file with the lines of the changed options rewritten; nothing else moves."""
    before = parse(text)
    lines = text.splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in text else "\n"
    for f in fields(Options):
        value = getattr(options, f.name)
        if value != getattr(before, f.name):
            lines = _set(lines, f.name, _line(f.name, value), newline)
    return "".join(lines)


# --- the Advanced options window (#284) ----------------------------------------
# The options that do not fit the menu, as the raw strings of the file: a value
# the window cannot read (e.g. --http-port=abc, the case that keeps Spinema
# from starting today) stays as it is, with its error, so it can be repaired
# in the window. They get a dataclass of their own, not a place in Options: the
# menu's fields are typed (choices, language lists, booleans) and a value
# Spinema refuses reads as the default there, while the window must show the
# raw value; one parser of the lines (_split, _set, last one wins) serves both.

# --encoder's choices, as in bd3d_fs.build_parser() (choices=["auto", *ENCODERS]);
# test_advanced_defaults_are_the_parser_defaults compares them, so they cannot drift
ENCODER_CHOICES = ("auto", "nvenc", "vaapi", "x264", "videotoolbox")


@dataclass(frozen=True)
class Advanced:
    """The options the window handles, with Spinema's defaults (bd3d_fs.build_parser).
    Values are the raw strings of the file; debug: "" no line, "1" a plain
    --debug, anything else as written in the file: the window's checkbox reads it
    as on, and Save writes a plain --debug."""
    encoder: str = "auto"
    sub_depth: str = "8"
    loader: str = "retrowave"
    loader_3d: str = "none"
    http_port: str = "8201"
    mount: str = field(default_factory=default_mount_point)
    log: str = field(default_factory=lambda: str(default_program_log()))
    log_file: str = field(default_factory=lambda: os.path.join(default_temp_dir(),
                                                                "bd3d-pipeline.log"))
    debug: str = ""


ADVANCED_NAMES: dict[str, tuple[str, ...]] = {
    "encoder": ("--encoder",), "sub_depth": ("--sub-depth",), "loader": ("--loader",),
    "loader_3d": ("--loader-3d",), "http_port": ("--http-port",), "mount": ("--mount",),
    "log": ("--log",), "log_file": ("--log-file",), "debug": ("--debug",),
}


def parse_advanced(text: str) -> Advanced:
    """The advanced options as the file says them now; an unreadable value stays
    as it is. The last line of an option wins, as in argparse."""
    found: dict[str, str] = {}
    for line in text.splitlines():
        option = _split(line)
        if option is None:
            continue
        name, value = option
        field = _field_of(name, ADVANCED_NAMES)
        if field is not None:
            found[field] = "1" if field == "debug" and value is None else (value or "")
    return replace(Advanced(), **found)


def _advanced_line(field: str, value: str) -> str | None:
    """The line that sets this value; None for the default (no line)."""
    if value == getattr(Advanced(), field):
        return None
    if field == "debug":
        return "--debug"                # the window's checkbox: on/off only
    return f"--{field.replace('_', '-')}={value}"


def update_advanced(text: str, before: Advanced, after: Advanced) -> str:
    """The file with the lines of the options changed in the window rewritten
    (after vs before, what the window showed when it opened); everything else in
    `text` — a change made from the tray's menu meanwhile included — stays as
    it is. `text` is the file reread on Save."""
    lines = text.splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in text else "\n"
    for f in fields(Advanced):
        value = getattr(after, f.name)
        if value != getattr(before, f.name):
            lines = _set(lines, f.name, _advanced_line(f.name, value), newline, ADVANCED_NAMES)
    return "".join(lines)


def shipped_loaders() -> tuple[str, ...]:
    """The names of the animations shipped in loaders/ (bd3d_fs's --loader)."""
    folder = Path(__file__).resolve().parent.parent / "loaders"
    return tuple(sorted(p.stem for p in folder.glob("*.mp4")))


def _whole_in(value: str, low: int, high: int) -> bool:
    """A whole number in [low, high], read as bd3d_fs reads it (type=int / tcp_port)."""
    try:
        number = int(value)
    except ValueError:
        return False
    return low <= number <= high


def _check_option(name: str, value: str, shipped: tuple[str, ...],
                  is_file: Callable[[str], bool],
                  encoders: tuple[str, ...]) -> str | None:
    """The error key for one option's value, None when it can be saved."""
    if name == "encoder":
        error = None if value in encoders else "encoder"
    elif name == "sub_depth":
        error = None if _whole_in(value, 0, 999) else "depth"   # behind/off the screen
    elif name == "http_port":
        error = None if _whole_in(value, 1, 65535) else "port"
    elif name in ("loader", "loader_3d"):
        if not value:
            error = "empty"
        elif value != "none" and value not in shipped and not is_file(value):
            error = "loader"
        else:
            error = None
    elif name == "log" and value == "none":
        error = None
    elif not value:
        error = "empty"
    elif value.startswith("~"):               # expanded only in the loader options
        error = "tilde"
    else:
        error = None
    return error


def check_advanced(a: Advanced, *, shipped: tuple[str, ...] | None = None,
                   is_file: Callable[[str], bool] = lambda p: Path(p).expanduser().is_file(),
                   encoders: tuple[str, ...] = ENCODER_CHOICES,
                   opened: Advanced | None = None) -> dict[str, str]:
    """field -> error key, for every value that cannot be saved as it is. The keys
    are the adv_err_* texts of tray_model.TEXTS. Paths: Spinema cuts a value at
    " #" (a comment), so that is refused for all; "~" is expanded only in the
    loader options (bd3d_fs.loader_video calls expanduser), never in --mount,
    --log or --log-file: refused there. `encoders` is what this system can have
    (pipeline.encoder_choices): the parser's list by default, the window passes
    the smaller one. --debug needs no check: the window's checkbox turns any
    --debug line into on/off, and Save writes a plain --debug. `opened` is what the
    window opened with: where FUSE creates the mount folder (Windows), one that is
    there already is refused, but not the one in use, there because Spinema runs."""
    if shipped is None:
        shipped = shipped_loaders()
    errors: dict[str, str] = {}
    for f in fields(Advanced):
        name = f.name
        value = getattr(a, name)
        if name == "debug":
            continue
        if re.search(r"\s#", value):           # Spinema would cut the value there
            errors[name] = "comment"
        else:
            error = _check_option(name, value, shipped, is_file, encoders)
            if error is not None:
                errors[name] = error
    if ("mount" not in errors and opened is not None and a.mount != opened.mount
            and fuse_creates_mount_point() and os.path.lexists(a.mount)):
        errors["mount"] = "mount"
    return errors


def picked_mount(folder: str) -> str:
    """--mount for a folder picked with Browse: that one, or where FUSE creates the
    mount folder itself (Windows) a new one in it, named as the default's."""
    path = Path(folder)
    return str(path / "Disks" if fuse_creates_mount_point() else path)


def clean(a: Advanced) -> Advanced:
    """The values as the file keeps them: no spaces at their ends."""
    return replace(a, **{f.name: getattr(a, f.name).strip() for f in fields(Advanced)})


@dataclass(frozen=True)
class Row:
    """One row of the Advanced options window, as data options_window.py builds
    the widget of and the test reads: the Advanced field it edits, the label's
    text key, the widget kind, the hint's text key, the Browse button's dialog
    kind ("" for none)."""
    field: str
    label: str
    kind: str
    hint: str = ""
    browse: str = ""


# The window's layout: (section text key, its rows). Every field of Advanced has
# a row (tested); the kinds are the ones options_window.py knows how to build.
ADVANCED_LAYOUT: tuple[tuple[str, tuple[Row, ...]], ...] = (
    ("adv_video", (
        Row("encoder", "adv_encoder", "encoder", "adv_encoder_hint"),
        Row("sub_depth", "adv_sub_depth", "depth", "adv_sub_depth_hint"),
        Row("loader", "adv_loader", "loader", browse="open"),
        Row("loader_3d", "adv_loader_3d", "loader", browse="open"),
    )),
    ("adv_network", (
        Row("http_port", "adv_http_port", "port"),
        Row("mount", "adv_mount", "path", browse="dir"),
    )),
    ("adv_log", (
        Row("log", "adv_program_log", "log", browse="save"),
        Row("log_file", "adv_log_file", "log", browse="save"),
        Row("debug", "adv_debug", "check"),
    )),
)


def error_line(t: dict[str, str], errors: dict[str, str]) -> str:
    """The first wrong field as one line: its label first, then why ("Encoder:
    Choose one of the list."). All wrong fields need not be listed."""
    field, key = next(iter(errors.items()))
    label = next(r.label for _, rows in ADVANCED_LAYOUT for r in rows if r.field == field)
    return f"{t[label]}: {t[f'adv_err_{key}']}"


def _toggle(chosen: tuple[str, ...] | None, code: str) -> tuple[str, ...]:
    current = chosen or ()
    return tuple(c for c in current if c != code) if code in current else (*current, code)


def _share(share: str, name: str) -> str:
    on = ({"samba", "dlna"} if share == "both" else {share}) ^ {name}
    if not on:                           # the last share stays on
        return share
    return "both" if len(on) == len(SHARES) - 1 else on.pop()


def apply(options: Options, key: str) -> Options:
    """The options after a click on a menu entry with this key (opt:<field>[:<value>])."""
    _, field, *rest = key.split(":", 2)
    value = rest[0] if rest else ""
    changes: dict[str, Any] = {}
    if field in ("lookup", "light", "heavy"):
        changes[field] = not getattr(options, field)
    elif field == "share":
        changes[field] = _share(options.share, value)
    elif field == "audio_files":
        changes[field] = value
    elif field == "audio_lang":           # none left: every language
        changes[field] = None if value == "*" else _toggle(options.audio_lang, value) or None
    elif field == "subs":
        changes[field] = None if value == "*" else () if value == "-" \
            else _toggle(options.subs, value)
    return replace(options, **changes)


def system_lang(locale_name: str | None) -> str:
    """The system's language as an ISO 639-2 code, from locale.getlocale()[0]:
    "it_IT" (Linux) or "Italian_Italy" (Windows); English when unknown."""
    if not locale_name:
        return "eng"
    head = locale_name.split("_", 1)[0]
    name = locale_name if len(head) == 2 else locale.normalize(head)
    code = name.split("_", 1)[0]
    return lang(code) if len(code) == 2 and code.isalpha() else "eng"


@dataclass(frozen=True)
class Seen:
    """The audio and subtitle languages of every disc Spinema has opened, in the
    order they were first seen: the user's drawer of languages (#285)."""
    audio: tuple[str, ...] = ()
    subs: tuple[str, ...] = ()


def merge_seen(seen: Seen, audio: tuple[str, ...], subs: tuple[str, ...]) -> Seen:
    """`seen` plus the languages of a disc; the same object when none is new."""
    merged = Seen(tuple(dict.fromkeys((*seen.audio, *audio))),
                  tuple(dict.fromkeys((*seen.subs, *subs))))
    return seen if merged == seen else merged


def _strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(v for v in value if isinstance(v, str))  # pyright: ignore[reportUnknownVariableType]


def load_seen(path: Path) -> Seen:
    """Empty when there is no file or it is unreadable: it is only a memory."""
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Seen()
    if not isinstance(data, dict):
        return Seen()
    fields_: dict[str, Any] = data  # pyright: ignore[reportUnknownVariableType]
    return Seen(_strings(fields_.get("audio")), _strings(fields_.get("subs")))


def save_seen(path: Path, seen: Seen) -> None:
    """Whole file renamed in place; a failure is the caller's to log."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".seen-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"audio": list(seen.audio), "subs": list(seen.subs)}, f)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _languages(entries: list[str]) -> list[str]:
    return list(dict.fromkeys(entries))


def options_menu(options: Options, t: dict[str, str], system: str, seen: Seen,
                 disc_audio: tuple[str, ...], disc_subs: tuple[str, ...]) -> Entry:
    """The Options submenu. Languages: the system's, English, the chosen ones and
    those seen on discs (status file, #285), each once: never every ISO code. The
    ones on the disc in the drive carry a disc mark: among the many seen, which
    one this disc has."""
    def language(field: str, code: str, checked: bool, on_disc: tuple[str, ...]) -> Entry:
        label = f"{DISC} {code.upper()}" if code in on_disc else code.upper()
        return Entry(f"opt:{field}:{code}", label, checked=checked)

    on = {"samba", "dlna"} if options.share == "both" else {options.share}

    def share(name: str) -> Entry:
        return Entry(f"opt:share:{name}", t[f"opt_{name}"], checked=name in on,
                     enabled=on != {name})                   # the last one stays on

    def check(field: str) -> Entry:
        return Entry(f"opt:{field}", t[f"opt_{field}"], checked=getattr(options, field))

    files = Entry("opt_audio_files", t["opt_audio_files"], children=tuple(
        Entry(f"opt:audio_files:{v}", t[f"opt_files_{v}"], checked=options.audio_files == v,
              radio=True) for v in AUDIO_FILES))
    chosen_audio = options.audio_lang or ()
    audio = Entry("opt_audio_lang", t["opt_audio_lang"], children=(
        Entry("opt:audio_lang:*", t["opt_all_audio"], checked=options.audio_lang is None),
        *(language("audio_lang", c, c in chosen_audio, disc_audio)
          for c in _languages([system, "eng", *chosen_audio, *seen.audio, *disc_audio]))))
    chosen_subs = options.subs or ()
    subs = Entry("opt_subs", t["opt_subs"], children=(
        Entry("opt:subs:*", t["opt_all_subs"], checked=options.subs is None),
        Entry("opt:subs:-", t["opt_none"], checked=options.subs == ()),
        *(language("subs", c, c in chosen_subs, disc_subs)
          for c in _languages([system, "eng", *chosen_subs, *seen.subs, *disc_subs]))))
    return Entry("options_menu", t["options_menu"], children=(
        share("samba"), share("dlna"), check("lookup"), SEPARATOR,
        files, audio, subs, SEPARATOR,
        check("light"), check("heavy"), SEPARATOR,
        Entry("options", t["advanced"])))


def _effective(text: str) -> list[str]:
    """The arguments Spinema gets from the file: comments and blank lines left out."""
    return [_COMMENT.sub("", line.strip()) for line in text.splitlines()
            if line.strip() and not line.strip().startswith("#")]


def pending(started_with: str, now: str) -> bool:
    """The file changed what Spinema runs with since it started: restart needed."""
    return _effective(started_with) != _effective(now)
