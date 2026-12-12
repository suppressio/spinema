"""
tray_options.py — the tray's Options menu (#275), read from and written to the
options file the tray starts Spinema with (`spinema @options.txt`). One file:
the menu shows what the file says, a choice in the menu rewrites that one line,
and a hand edit shows in the menu. Everything else in the file (comments,
options the menu does not handle, their order) is left as it is; an option set
back to its default is removed.

Lines are read as Spinema reads them (bd3d_fs.OptionsFileParser): one option a
line, `--name=value` or `--name value`, `#` comments; when an option is given
twice the last one wins, as in argparse.
"""
import locale
import re
from dataclasses import dataclass, fields, replace
from typing import Any

from langs import lang, lang_list
from tray_model import SEPARATOR, Entry

__all__ = ["Options", "apply", "options_menu", "parse", "pending", "system_lang", "update"]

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


def _field_of(name: str) -> str | None:
    return next((f for f, names in NAMES.items() if name in names), None)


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


def _set(lines: list[str], field: str, new: str | None, newline: str) -> list[str]:
    """Its last line rewritten in place (indent and comment kept), the others dropped;
    appended when there is none; all dropped when new is None."""
    mine = [n for n, line in enumerate(lines)
            if (o := _split(line)) is not None and _field_of(o[0]) == field]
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


def _languages(entries: list[str]) -> list[str]:
    return list(dict.fromkeys(entries))


def options_menu(options: Options, t: dict[str, str], system: str,
                 disc_audio: tuple[str, ...], disc_subs: tuple[str, ...]) -> Entry:
    """The Options submenu. Languages: the system's, English, the chosen ones and
    the disc's (from the status file, #285), each once: never every ISO code."""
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
        *(Entry(f"opt:audio_lang:{c}", c.upper(), checked=c in chosen_audio)
          for c in _languages([system, "eng", *chosen_audio, *disc_audio]))))
    chosen_subs = options.subs or ()
    subs = Entry("opt_subs", t["opt_subs"], children=(
        Entry("opt:subs:*", t["opt_all_subs"], checked=options.subs is None),
        Entry("opt:subs:-", t["opt_none"], checked=options.subs == ()),
        *(Entry(f"opt:subs:{c}", c.upper(), checked=c in chosen_subs)
          for c in _languages([system, "eng", *chosen_subs, *disc_subs]))))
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
