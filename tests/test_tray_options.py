"""tray_options.py: the tray's Options menu read from and written to options.txt
(#275): the file and the menu always say the same thing. The Advanced options
window's model (#284) is here too: the same file, the same line handling."""
from dataclasses import fields, replace
from pathlib import Path

import pytest

import tray_model
import tray_options
from tray_model import Entry
from tray_options import (
    ADVANCED_LAYOUT,
    ADVANCED_NAMES,
    DISC,
    ENCODER_CHOICES,
    Advanced,
    Options,
    Seen,
    apply,
    check_advanced,
    clean,
    error_line,
    load_seen,
    merge_seen,
    options_menu,
    parse,
    parse_advanced,
    pending,
    picked_mount,
    save_seen,
    shipped_loaders,
    system_lang,
    update,
    update_advanced,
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


# --- the Advanced options window's model (#284) --------------------------------

ADV_HAND = """\
# my options
--http-port=8202   # the DLNA port
--encoder=x264
--mount=/media/disks
--log none
--debug
--audio-lang=ita,eng   # the menu's own
--subs=eng
"""


def test_parse_advanced_defaults_and_menu_lines_ignored() -> None:
    assert parse_advanced("") == Advanced()
    assert parse_advanced(tray_model.OPTIONS_TEMPLATE) == Advanced()
    # the menu's own options are not the window's
    assert parse_advanced(ADV_HAND) == Advanced(
        http_port="8202", encoder="x264", mount="/media/disks", log="none", debug="1")


@pytest.mark.parametrize(("line", "expected"), [
    ("--encoder=x264", Advanced(encoder="x264")),
    ("--encoder x264", Advanced(encoder="x264")),
    ("--sub-depth 12", Advanced(sub_depth="12")),
    ("--loader=none", Advanced(loader="none")),
    ("--loader-3d=~/films/loop.mp4", Advanced(loader_3d="~/films/loop.mp4")),
    ("--http-port=9000", Advanced(http_port="9000")),
    ("--mount=/srv/other", Advanced(mount="/srv/other")),
    ("--log=/var/log/spinema.log", Advanced(log="/var/log/spinema.log")),
    ("--log-file=/var/log/pipes.log", Advanced(log_file="/var/log/pipes.log")),
    ("--debug", Advanced(debug="1")),
    ("--debug=yes", Advanced(debug="yes")),          # Spinema refuses it: kept as written
    ("--http-port=abc", Advanced(http_port="abc")),    # unreadable: shown as it is
    ("  --http-port=8202  # inline comment", Advanced(http_port="8202")),
    ("# --debug", Advanced()),
])
def test_parse_advanced_one_line(line: str, expected: Advanced) -> None:
    assert parse_advanced(line + "\n") == expected


def test_parse_advanced_the_last_one_wins() -> None:
    assert parse_advanced("--http-port=1\n--http-port=abc\n--http-port=8202\n").http_port == "8202"


def test_the_menu_parse_ignores_the_advanced_options() -> None:
    assert parse(ADV_HAND) == Options(lookup=False, audio_lang=("ita", "eng"), subs=("eng",))


def test_update_advanced_rewrites_only_the_changed_lines() -> None:
    before = parse_advanced(ADV_HAND)
    after = replace(before, http_port="9000", encoder="auto")   # back to the default: line gone
    new = update_advanced(ADV_HAND, before, after)
    assert "--http-port=9000   # the DLNA port" in new     # its comment kept
    assert "--encoder=x264" not in new
    assert "--mount=/media/disks" in new                    # untouched
    assert "--audio-lang=ita,eng   # the menu's own" in new
    assert "--debug" in new and "--subs=eng" in new


def test_update_advanced_appends_and_keeps_line_ends() -> None:
    before = parse_advanced("--lookup\n")
    new = update_advanced("--lookup\r\n", before, replace(before, mount="/srv/other"))
    assert new == "--lookup\r\n--mount=/srv/other\r\n"
    assert update_advanced("", Advanced(), replace(Advanced(), log="none")) == "--log=none\n"


def test_update_advanced_folds_duplicates_only_of_the_changed_option() -> None:
    text = "--http-port=1\n--http-port=2\n--encoder=x264\n--encoder=vaapi\n"
    before = parse_advanced(text)
    only_port = update_advanced(text, before, replace(before, http_port="9000"))
    assert only_port == "--http-port=9000\n--encoder=x264\n--encoder=vaapi\n"
    both = update_advanced(text, before, replace(before, http_port="9000", encoder="auto"))
    assert both == "--http-port=9000\n"


def test_update_advanced_reread_keeps_a_change_made_meanwhile() -> None:
    """Save rereads the file first: a change the tray's menu made while the window
    was open is not lost — only the options changed in the window are rewritten."""
    opened = parse_advanced("--http-port=8202\n")
    meanwhile = "--http-port=9999\n--heavy\n"             # the menu rewrote the port
    after = replace(opened, encoder="x264")               # the window changed only this
    new = update_advanced(meanwhile, opened, after)
    assert new == "--http-port=9999\n--heavy\n--encoder=x264\n"


def test_update_advanced_without_a_change_leaves_the_file_as_it_is() -> None:
    text = ADV_HAND.replace("\n", "\r\n")
    assert update_advanced(text, parse_advanced(text), parse_advanced(text)) == text


# --- the checks on the values --------------------------------------------------

def test_check_advanced_accepts_the_defaults() -> None:
    assert check_advanced(Advanced()) == {}


@pytest.mark.parametrize(("field", "value"), [
    ("http_port", "1"), ("http_port", "8201"), ("http_port", "65535"),
    ("sub_depth", "0"), ("sub_depth", "8"), ("sub_depth", "999"),
    ("encoder", "auto"), ("encoder", "nvenc"), ("encoder", "vaapi"),
    ("encoder", "x264"), ("encoder", "videotoolbox"),
    ("loader", "none"), ("loader", "retrowave"), ("loader", "simple"),
    ("log", "none"), ("log", "/var/log/spinema.log"),
    ("log_file", "/var/log/bd3d-pipeline.log"),
    ("mount", "/srv/spinema/Disks"),
    ("debug", ""), ("debug", "1"),
    ("debug", "yes"),    # repaired by Save: the checkbox makes it --debug
])
def test_check_advanced_accepts(field: str, value: str) -> None:
    assert check_advanced(replace(Advanced(), **{field: value})) == {}


@pytest.mark.parametrize(("field", "value", "error"), [
    ("http_port", "abc", "port"), ("http_port", "0", "port"), ("http_port", "65536", "port"),
    ("http_port", "-1", "port"), ("http_port", "", "port"),
    ("sub_depth", "abc", "depth"), ("sub_depth", "-1", "depth"), ("sub_depth", "1000", "depth"),
    ("encoder", "abc", "encoder"), ("encoder", "", "encoder"),
    ("loader", "", "empty"), ("loader", "/no/such/file.mp4", "loader"),
    ("loader_3d", "/no/such/file.mp4", "loader"),
    ("mount", "", "empty"), ("mount", "~/Disks", "tilde"),
    ("log", "", "empty"), ("log", "~/spinema.log", "tilde"),
    ("log_file", "", "empty"), ("log_file", "~/pipes.log", "tilde"),
    ("mount", "/media/a #b", "comment"),               # Spinema cuts the value at " #"
    ("log", "/var/a #b.log", "comment"),
    ("loader", "/var/a #b.mp4", "comment"),
    ("http_port", "8201 #x", "comment"),
])
def test_check_advanced_refuses(field: str, value: str, error: str) -> None:
    assert check_advanced(replace(Advanced(), **{field: value})) == {field: error}


def test_check_advanced_a_picked_loader_file_must_exist(tmp_path: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    video = tmp_path / "my loop.mp4"
    video.write_bytes(b"")
    assert check_advanced(replace(Advanced(), loader=str(video))) == {}
    home = tmp_path / "home" / "loop.mp4"                # "~" works there (bd3d_fs expands it)
    home.parent.mkdir()
    home.write_bytes(b"")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))    # Windows
    assert check_advanced(replace(Advanced(), loader="~/loop.mp4")) == {}


def test_shipped_loaders_are_the_loaders_folder() -> None:
    assert "retrowave" in shipped_loaders()
    assert all(name for name in shipped_loaders())


def test_mount_folder_picked_where_fuse_creates_it(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows: WinFsp makes the mount folder and Spinema stops at start when it is
    there already, so a folder picked with Browse is the one to make Disks in."""
    monkeypatch.setattr(tray_options, "fuse_creates_mount_point", lambda: True)
    assert picked_mount(str(tmp_path)) == str(tmp_path / "Disks")
    monkeypatch.setattr(tray_options, "fuse_creates_mount_point", lambda: False)
    assert picked_mount(str(tmp_path)) == str(tmp_path)


def test_check_mount_folder_that_exists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refused only where FUSE creates it, and only when changed: the one in use
    exists because Spinema is running."""
    there = replace(Advanced(), mount=str(tmp_path))
    monkeypatch.setattr(tray_options, "fuse_creates_mount_point", lambda: True)
    assert check_advanced(there, opened=Advanced()) == {"mount": "mount"}
    assert check_advanced(there, opened=there) == {}
    assert check_advanced(replace(there, mount=str(tmp_path / "new")), opened=Advanced()) == {}
    monkeypatch.setattr(tray_options, "fuse_creates_mount_point", lambda: False)
    assert check_advanced(there, opened=Advanced()) == {}


# --- the window's rows, as data (#284 review) ---------------------------------

def test_every_advanced_field_has_a_row_in_the_window() -> None:
    """Every field of Advanced is edited by one row of the window: --log-file
    too (it had none, and a wrong one disabled Save with nothing to repair)."""
    rows = {r.field for _, section in ADVANCED_LAYOUT for r in section}
    assert rows == {f.name for f in fields(Advanced)}
    keys = {key for _, section in ADVANCED_LAYOUT for r in section
            for key in (r.label, r.hint) if key}
    for lang in ("en", "it"):                   # every label and hint is a text
        t = tray_model.texts(lang)
        assert keys <= t.keys()
        assert all(t[key] for key in keys)


def test_error_line_names_the_field_first() -> None:
    """"The path cannot be empty": which field? The label comes first; the first
    wrong field is enough."""
    assert error_line(EN, {"http_port": "port"}) == \
        "DLNA/HTTP port: The port must be a number from 1 to 65535."
    assert error_line(EN, {"encoder": "encoder", "mount": "empty"}) == \
        "Encoder: Choose one of the list."


def test_check_advanced_takes_the_encoders_this_system_can_have() -> None:
    """The window offers pipeline.encoder_choices() (a subset of the parser's);
    a value from the file outside that list is refused there, shown as it is."""
    offered = ("auto", "x264")
    assert check_advanced(replace(Advanced(), encoder="vaapi"), encoders=offered) == \
        {"encoder": "encoder"}
    assert check_advanced(replace(Advanced(), encoder="x264"), encoders=offered) == {}


def test_clean_strips_the_values() -> None:
    """The file cannot keep spaces at the ends of a value: the fields' values
    are stripped before they are checked and written."""
    assert clean(replace(Advanced(), mount=" /srv/disks ", log="none ")) == \
        Advanced(mount="/srv/disks", log="none")


# --- the defaults and the checks must not drift from bd3d_fs ------------------

def test_advanced_defaults_are_the_parser_defaults() -> None:
    import bd3d_fs  # noqa: PLC0415

    args = bd3d_fs.build_parser().parse_args([])
    adv = Advanced()
    assert (adv.encoder, adv.loader, adv.loader_3d) == (args.encoder, args.loader, args.loader_3d)
    assert (adv.sub_depth, adv.http_port) == (str(args.sub_depth), str(args.http_port))
    assert (adv.mount, adv.log, adv.log_file) == (args.mount, args.log, args.log_file)
    assert adv.debug == "" and args.debug is False
    assert set(ADVANCED_NAMES) == {"encoder", "sub_depth", "loader", "loader_3d", "http_port",
                                    "mount", "log", "log_file", "debug"}


def test_the_window_checks_agree_with_the_parser(tmp_path: Path) -> None:
    """Every value the window accepts, the parser accepts too; what the window
    refuses is refused by the parser or harmful there (bd3d_fs's own checks)."""
    import bd3d_fs  # noqa: PLC0415
    from pipeline import ENCODERS  # noqa: PLC0415

    parser = bd3d_fs.build_parser()
    assert ("auto", *ENCODERS) == ENCODER_CHOICES
    from pipeline import encoder_choices  # noqa: PLC0415
    # the window offers a subset of what the parser accepts, per system
    assert "auto" in encoder_choices()
    assert set(encoder_choices()) <= set(ENCODER_CHOICES)
    for value in ENCODER_CHOICES:
        assert check_advanced(replace(Advanced(), encoder=value)) == {}
        assert parser.parse_args([f"--encoder={value}"]).encoder == value
    for port in ("1", "8201", "65535"):
        assert check_advanced(replace(Advanced(), http_port=port)) == {}
        assert parser.parse_args([f"--http-port={port}"]).http_port == int(port)
    for depth in ("0", "8", "999"):
        assert check_advanced(replace(Advanced(), sub_depth=depth)) == {}
        assert parser.parse_args([f"--sub-depth={depth}"]).sub_depth == int(depth)
    assert check_advanced(replace(Advanced(), log="none")) == {}
    assert parser.parse_args(["--log", "none"]).log == "none"
    for name in shipped_loaders():                # a shipped animation: the start check takes it
        assert check_advanced(replace(Advanced(), loader=name)) == {}
        assert bd3d_fs.loader_video(name)
    video = tmp_path / "loop.mp4"
    video.write_bytes(b"")
    assert check_advanced(replace(Advanced(), loader=str(video))) == {}
    assert bd3d_fs.loader_video(str(video))
    # refused by the window: refused by the parser, or harmful where Spinema uses it
    for port in ("0", "65536", "abc"):
        assert check_advanced(replace(Advanced(), http_port=port)) != {}
        with pytest.raises(SystemExit):
            parser.parse_args([f"--http-port={port}"])
    assert check_advanced(replace(Advanced(), sub_depth="-1")) != {}   # behind the screen
    assert parser.parse_args(["--sub-depth=-1"]).sub_depth == -1
    assert check_advanced(replace(Advanced(), loader=str(tmp_path / "nope.mp4"))) != {}
    with pytest.raises(SystemExit):
        bd3d_fs.loader_video(str(tmp_path / "nope.mp4"))


def test_the_file_the_window_writes_is_one_spinema_reads(tmp_path: Path) -> None:
    import bd3d_fs  # noqa: PLC0415

    text = "--lookup\n--http-port=8202  # mine\n"
    before = parse_advanced(text)
    after = replace(before, http_port="9000", encoder="x264", debug="1", log="none")
    path = tmp_path / "options.txt"
    path.write_text(update_advanced(text, before, after), encoding="utf-8")
    args = bd3d_fs.build_parser().parse_args([f"@{path}"])
    assert (args.http_port, args.encoder, args.debug, args.log) == (9000, "x264", True, "none")
    assert args.lookup is True


def test_pending_sees_an_advanced_change_too() -> None:
    before = parse_advanced("--lookup\n")
    changed = update_advanced("--lookup\n", before, replace(before, http_port="9000"))
    assert pending("--lookup\n", changed)
    assert not pending("--lookup\n", update_advanced("--lookup\n", before, before))
