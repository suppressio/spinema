"""tray_options.py: the tray's Options menu read from and written to options.txt
(#275): the file and the menu always say the same thing."""
from pathlib import Path

import pytest

import tray_model
from tray_model import Entry
from tray_options import (
    DISC,
    Options,
    Seen,
    apply,
    load_seen,
    merge_seen,
    options_menu,
    parse,
    pending,
    save_seen,
    system_lang,
    update,
)

EN = tray_model.texts("en")

HAND_WRITTEN = """\
# my options
--http-port=8202
--audio-lang ita,eng   # the ones I speak
--lookup
/media/movies
"""


# --- reading ----------------------------------------------------------------

def test_parse_defaults() -> None:
    assert parse("") == Options()
    assert parse(tray_model.OPTIONS_TEMPLATE) == Options(lookup=True)


def test_parse_a_hand_written_file() -> None:
    assert parse(HAND_WRITTEN) == Options(lookup=True, audio_lang=("ita", "eng"))


@pytest.mark.parametrize(("line", "expected"), [
    ("--share=both", Options(share="both")),
    ("--share dlna", Options(share="dlna")),
    ("--share=nonsense", Options()),     # Spinema refuses it: the menu shows the default
    ("--audio-files=single", Options(audio_files="single")),
    ("--audio-lang=all", Options()),
    ("--audio-lang=IT,fre", Options(audio_lang=("ita", "fra"))),
    ("--subs=none", Options(subs=())),
    ("--subs=all", Options()),
    ("--subs=eng", Options(subs=("eng",))),
    ("--no-light", Options(light=False)),
    ("--heavy", Options(heavy=True)),
    ("  --lookup  # inline comment", Options(lookup=True)),
    ("# --lookup", Options()),
])
def test_parse_one_line(line: str, expected: Options) -> None:
    assert parse(line + "\n") == expected


def test_parse_the_last_one_wins() -> None:
    """As in argparse."""
    assert parse("--light\n--no-light\n--subs=ita\n--subs=eng\n") == \
        Options(light=False, subs=("eng",))


# --- writing ----------------------------------------------------------------

def test_update_without_a_change_leaves_the_file_as_it_is() -> None:
    text = HAND_WRITTEN.replace("\n", "\r\n")
    assert update(text, parse(text)) == text


def test_update_changes_only_that_line_and_keeps_its_comment() -> None:
    new = update(HAND_WRITTEN, Options(lookup=True, audio_lang=("ita",)))
    assert new == HAND_WRITTEN.replace("--audio-lang ita,eng   # the ones I speak",
                                       "--audio-lang=ita   # the ones I speak")


def test_update_back_to_the_default_removes_the_line() -> None:
    new = update(HAND_WRITTEN, Options(audio_lang=("ita", "eng")))
    assert new == HAND_WRITTEN.replace("--lookup\n", "")


def test_update_appends_a_new_option() -> None:
    assert update("--lookup", Options(lookup=True, heavy=True, light=False)) == \
        "--lookup\n--no-light\n--heavy\n"
    assert update("a\r\n", Options(share="both")) == "a\r\n--share=both\r\n"
    assert update("", Options(subs=())) == "--subs=none\n"


def test_update_folds_duplicates_into_one_line() -> None:
    """Only for an option that changes: a file the menu leaves alone stays as it is."""
    assert update("--light\n--no-light\n--subs=ita\n--subs=deu\n", Options(subs=("eng",))) == \
        "--subs=eng\n"


# --- the menu's actions -----------------------------------------------------

@pytest.mark.parametrize(("before", "key", "after"), [
    (Options(), "opt:lookup", Options(lookup=True)),
    (Options(lookup=True), "opt:lookup", Options()),
    (Options(), "opt:light", Options(light=False)),
    (Options(), "opt:heavy", Options(heavy=True)),
    (Options(), "opt:share:dlna", Options(share="both")),
    (Options(share="both"), "opt:share:samba", Options(share="dlna")),
    (Options(), "opt:share:samba", Options()),              # never no share at all
    (Options(), "opt:audio_files:single", Options(audio_files="single")),
    (Options(), "opt:audio_lang:ita", Options(audio_lang=("ita",))),
    (Options(audio_lang=("ita",)), "opt:audio_lang:hun", Options(audio_lang=("ita", "hun"))),
    (Options(audio_lang=("ita", "hun")), "opt:audio_lang:ita", Options(audio_lang=("hun",))),
    (Options(audio_lang=("ita",)), "opt:audio_lang:ita", Options()),   # none left: all
    (Options(audio_lang=("ita",)), "opt:audio_lang:*", Options()),
    (Options(), "opt:subs:eng", Options(subs=("eng",))),
    (Options(subs=("eng",)), "opt:subs:eng", Options(subs=())),        # none left: none
    (Options(subs=("eng",)), "opt:subs:-", Options(subs=())),
    (Options(subs=()), "opt:subs:*", Options()),
])
def test_apply(before: Options, key: str, after: Options) -> None:
    assert apply(before, key) == after


# --- the submenu --------------------------------------------------------------

def _flat(entry: Entry) -> dict[str, Entry]:
    found = {entry.key: entry}
    for child in entry.children:
        found |= _flat(child)
    return found


def test_options_menu() -> None:
    menu = options_menu(Options(share="dlna", audio_lang=("ita",), subs=()), EN,
                        system="ita", seen=Seen(("eng", "hun"), ("deu",)),
                        disc_audio=("eng", "hun"), disc_subs=("deu",))
    entries = _flat(menu)
    assert menu.label == "Options"
    assert [e.label for e in menu.children if e.key != "-"] == [
        "Samba share", "DLNA share", "TheDiscDB lookup", "Languages per file",
        "Audio languages", "Subtitles", "Light copies", "Heavy copies", "Advanced options..."]
    # the only share left on cannot be turned off
    assert (entries["opt:share:samba"].checked, entries["opt:share:dlna"].checked) == \
        (False, True)
    assert not entries["opt:share:dlna"].enabled
    assert entries["opt:audio_files:per-language"].radio
    assert entries["opt:audio_files:per-language"].checked
    # system language, English, the chosen ones, then the ones seen on discs: each
    # once, and the ones on the disc in the drive carry the disc mark
    audio = next(e for e in menu.children if e.label == "Audio languages")
    assert [(e.label, e.checked) for e in audio.children] == [
        ("All", False), ("ITA", True), (f"{DISC} ENG", False), (f"{DISC} HUN", False)]
    subs = next(e for e in menu.children if e.label == "Subtitles")
    assert [(e.label, e.checked) for e in subs.children] == [
        ("All", False), ("None", True), ("ITA", False), ("ENG", False), (f"{DISC} DEU", False)]
    # the entry's key does not carry the mark
    assert [e.key for e in audio.children][2] == "opt:audio_lang:eng"
    assert entries["options"].label == "Advanced options..."


def test_options_menu_in_italian() -> None:
    menu = options_menu(Options(), tray_model.texts("it"), system="ita", seen=Seen(),
                        disc_audio=(), disc_subs=())
    assert menu.label == "Opzioni"
    assert "Lingue per file" in [e.label for e in menu.children]


@pytest.mark.parametrize(("name", "code"), [
    ("it_IT", "ita"), ("Italian_Italy", "ita"), ("hu_HU", "hun"), ("Hungarian_Hungary", "hun"),
    ("German_Germany", "deu"), ("en_US", "eng"), (None, "eng"), ("C", "eng"),
])
def test_system_lang(name: str | None, code: str) -> None:
    """locale.getlocale() names: it_IT on Linux, Italian_Italy on Windows."""
    assert system_lang(name) == code


# --- restart needed -----------------------------------------------------------

def test_pending_only_when_an_option_changed() -> None:
    assert not pending("--lookup\n", "--lookup\n")
    assert not pending("--lookup\n", "# a new comment\n--lookup   # mine\n\n")
    assert pending("--lookup\n", "--lookup\n--heavy\n")
    assert pending("--lookup\n", "")


# --- the languages seen on discs ----------------------------------------------

def test_the_languages_of_earlier_discs_stay_in_the_menu() -> None:
    """The user's "drawer" of languages: a disc taken out leaves its languages
    in the menu, without the disc mark (#285)."""
    seen = merge_seen(Seen(), ("eng", "hun"), ("eng",))
    seen = merge_seen(seen, ("eng", "tlh"), ())              # another disc
    assert seen == Seen(("eng", "hun", "tlh"), ("eng",))
    menu = options_menu(Options(), EN, system="ita", seen=seen, disc_audio=("eng", "tlh"),
                        disc_subs=())
    audio = next(e for e in menu.children if e.label == "Audio languages")
    assert [e.label for e in audio.children] == [
        "All", "ITA", f"{DISC} ENG", "HUN", f"{DISC} TLH"]


def test_merge_seen_returns_the_same_when_nothing_is_new() -> None:
    seen = Seen(("eng",), ("ita",))
    assert merge_seen(seen, ("eng",), ("ita",)) is seen


def test_seen_languages_file(tmp_path: Path) -> None:
    path = tmp_path / "state" / "seen-languages.json"
    assert load_seen(path) == Seen()                         # no file yet
    save_seen(path, Seen(("eng", "hun"), ("ita",)))
    assert load_seen(path) == Seen(("eng", "hun"), ("ita",))


@pytest.mark.parametrize("content", ["", "{not json", "[]", '{"audio": 3, "subs": [1, "ita"]}'])
def test_seen_languages_file_unreadable_is_empty(tmp_path: Path, content: str) -> None:
    path = tmp_path / "seen-languages.json"
    path.write_text(content, encoding="utf-8")
    assert load_seen(path).audio == ()
    assert load_seen(path).subs in ((), ("ita",))
