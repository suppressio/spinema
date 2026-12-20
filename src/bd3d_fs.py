#!/usr/bin/env python3
"""
bd3d_fs.py — the program: arguments, logging, the drive watcher, and wiring
library.py (the virtual files, decoded on the fly from the disc) to a front
end (fuse_fs.py for Samba, http_server.py/dlna.py for DLNA). Every Blu-ray
(disc in the drive, ISO, BDMV folder, 3D MKV rip) shows up as a file that does
not exist on disk, e.g. "Blu-ray 3D/ITA - <movie> - 3D SBS.ts" (Full-SBS
3840x1080) or "Blu-ray/ITA - <movie>.ts". When a player reads a piece of it,
that piece is decoded on the fly from the source.

Share the mount point over SMB (--share samba, the default) and a 3D player
on the LAN (e.g. the VITURE Neckband 3D Player) sees it as a regular SBS
video; --share dlna announces the same files over DLNA/UPnP instead (no FUSE
mount, no Samba), for players that browse a media server (dlna.py).

Usage:
    python3 bd3d_fs.py [--mount /srv/spinema/Disks] ~/Videos/3D [more MKVs or folders...]
    python3 bd3d_fs.py                      # no source: watch every /dev/sr* found
Unmount: Ctrl+C (if the mount stays: fusermount3 -u on Linux, umount -f on macOS,
as osplatform.force_unmount() does; on Windows it goes with the process)

Requires: edge264mvc_test, ffmpeg, ffprobe; fuse3 (libfuse3) for --share samba/both
(fuse_fs.py, through the vendored mfusepy.py)
"""
from __future__ import annotations

import argparse
import functools
import importlib
import logging
import logging.handlers
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath
from typing import TextIO, override

import osplatform
from dlna import Dlna
from langs import lang_list
from library import HEAVY_DIR, LIGHT_DIR, MULTI_AUDIO_DIR, Library, Shelf
from osplatform import (
    POLL_SECONDS,
    DriveEvents,
    DriveStatus,
    default_program_log,
    default_temp_dir,
    disc_path,
    drive_events,
    drive_names,
    drive_status,
    ensure_readable,
    is_disc_device,
    list_drives,
    media_generation,
)
from pipeline import ENCODERS, pick_encoder
from sources import Source, UnsupportedDiscError, discover, dump_structure, open_disc
from status import FILE_NAME, HEARTBEAT, STOP_ON_EOF, DriveReport, StatusFile
from tree import FileEntry, Tree

log = logging.getLogger("bd3d_fs")

PROGRAM_LOG_MAX = 5 * 1024 * 1024    # the program's log file: size and old copies kept
PROGRAM_LOG_KEEP = 3


HERE = Path(__file__).resolve().parent
# the loading animations shipped with the program (loaders/ next to src/ or app/),
# chosen by name: --loader simple. The default one is side by side: 3D movies
# show it in 3D, 2D ones its left eye
LOADERS = HERE.parent / "loaders"
DEFAULT_LOADER = "retrowave"


def loader_video(choice: str) -> str | None:
    """--loader / --loader-3d: none, the name of a shipped animation, or a file."""
    if choice in ("", "none"):
        return None
    shipped = LOADERS / f"{choice}.mp4"
    if shipped.exists():
        return str(shipped)
    if Path(choice).expanduser().is_file():
        return str(Path(choice).expanduser())
    names = ", ".join(sorted(p.stem for p in LOADERS.glob("*.mp4"))) or "none shipped"
    raise SystemExit(f"--loader {choice}: no such file, nor a shipped animation ({names})")


def program_version(folder: Path = HERE) -> str:
    """The release (git tag) of this copy: from the `version` file that install.sh,
    update.sh and the Docker image write next to the program, or from git when it
    runs from a clone. E.g. "v1.0.0", or "v1.0.0-3-gabc1234" three commits later."""
    try:
        return (folder / "version").read_text().strip() or "unknown"
    except OSError:
        pass
    try:
        described = subprocess.run(["git", "-C", str(folder), "describe", "--tags", "--always"],
                                   capture_output=True, text=True, check=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return described.stdout.strip() or "unknown"


def log_to_file(path: str) -> None:
    """Also write the program's log to a file, with the date, rotated at
    PROGRAM_LOG_MAX: it outlives the terminal, and goes with problem reports."""
    if path == "none":
        return
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=PROGRAM_LOG_MAX, backupCount=PROGRAM_LOG_KEEP, encoding="utf-8")
    except OSError as e:
        log.warning("cannot write the log file %s: %s", path, e)
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    logging.getLogger().addHandler(handler)
    quiet_console()                  # the whole log is in this file now


OPEN_ATTEMPTS = 3                    # a drive can fail a read now and then: retry the disc
RETRY_AFTER = 30                     # seconds between attempts
WORKERS_JOIN = 10                    # seconds to wait at exit for a drive still being read
# held while a watcher adds or removes a disc's files, and by run() before it
# hands over to main()'s cleanup: the two never overlap
library_changing = threading.Lock()


def status_file_path() -> Path:
    """The status file the tray reads (#250): next to the program's default log,
    wherever --log points, so the tray always finds it."""
    return default_program_log().parent / FILE_NAME


def ready_report(found: list[Source]) -> DriveReport:
    """The status file's view of an opened disc (#250): its facts are the same on
    every source of it; its languages are those of all its titles (#285)."""
    if not found:
        return DriveReport("ready")
    first = found[0]
    audio = dict.fromkeys(lang for s in found for lang in s.all_audio_langs)
    subs = dict.fromkeys(t.lang for s in found for t in s.subs)
    return DriveReport("ready", title=first.disc_name or first.name,
                       content_hash=first.content_hash, lookup=first.lookup_outcome,
                       audio_langs=tuple(audio), sub_langs=tuple(subs))


def watch_drive(device: str, library: Shelf, audio_langs: list[str] | None,
                lookup_enabled: bool, status_file: StatusFile, stop: threading.Event,
                *, name: str | None = None) -> None:
    """A movie appears when a disc is inserted and disappears when it is ejected;
    the status file (#250) follows along.

    The watcher sleeps until the drive may have changed (osplatform.drive_events,
    #294: an event where the OS has them, a few seconds' timer elsewhere) and then
    asks it once. An eject is as many "no disc" answers in a row as the events ask
    for (two when they are a timer), or (#282) a new media generation: a swap with
    the tray open for a second or two gives one "no disc" at most, then "not
    ready" while the new disc spins up, but the OS still counts it. A drive that
    answered "not ready" is asked again a few seconds later: no event says when
    the disc is ready."""
    status_file.report(device, DriveReport("empty"))
    events = drive_events(device, stop)
    try:
        _watch_drive_changes(device, library, audio_langs, lookup_enabled, status_file,
                             stop, events, name or device)
    finally:
        events.close()


def _watch_drive_changes(device: str, library: Shelf, audio_langs: list[str] | None,
                         lookup_enabled: bool, status_file: StatusFile,
                         stop: threading.Event, events: DriveEvents, shown: str) -> None:
    """shown: the drive as the log names it (osplatform.drive_names, #311); the
    drive itself is what is asked and reported."""
    entries: list[FileEntry] = []
    state = "empty"                  # empty -> loaded / failed -> (eject) -> empty
    gone = attempts = 0
    retry_at = 0.0
    seen: int | None = None          # the media generation of the disc opened
    while not stop.is_set():
        status = drive_status(device)
        gone = gone + 1 if status == DriveStatus.EMPTY else 0
        generation = media_generation(device) if state != "empty" else None
        changed = None not in (generation, seen) and generation != seen
        if state != "empty" and (gone >= events.gone_after or changed):
            log.info("%s: %s", shown, "disc ejected" if gone >= events.gone_after
                     else "disc changed")
            with library_changing:
                if stop.is_set():        # main() stops and drops every file itself
                    return
                library.remove(entries)
            entries, state, attempts = [], "empty", 0
            status_file.report(device, DriveReport("empty"))
        retry = (state == "failed" and attempts < OPEN_ATTEMPTS
                 and time.monotonic() >= retry_at)
        if status == DriveStatus.DISC and (state == "empty" or retry):
            attempts += 1
            opened_at = disc_path(device)    # once: the disc may be gone before the error
            log.info("%s: %s", shown, "disc inserted, opening it" if state == "empty"
                     else f"opening it again (attempt {attempts} of {OPEN_ATTEMPTS})")
            status_file.report(device, DriveReport("scanning"))
            # read before the disc is opened: a swap while it is read must still
            # show up as a change on the next poll (#282)
            seen = media_generation(device)
            try:
                ensure_readable(opened_at)    # macOS: the user may not read the node
                found = open_disc(opened_at, audio_langs, lookup_enabled=lookup_enabled)
                with library_changing:
                    if stop.is_set():    # stopped while the disc was read: main() is
                        return           # tearing the library down, add nothing to it
                    entries = [e for source in found for e in library.add(source)]
                state = "loaded"
            # whatever goes wrong with one disc (cannot decrypt, not ready yet, a
            # read error, a structure the parsers do not expect) must not stop the
            # program; a few more attempts, then it waits for the disc to be ejected
            except Exception as e:  # noqa: BLE001
                # pathless (AACS) and path-bearing ("no title found", CSS) errors alike
                reason = str(e).removeprefix(f"{opened_at}: ")
                log.info("%s: %s", shown, reason)
                if isinstance(e, UnsupportedDiscError):
                    # a definitive rejection (e.g. BD+ this program cannot decrypt), not a
                    # slow or flaky drive: retrying would only repeat the same rejection
                    attempts = OPEN_ATTEMPTS
                state, retry_at = "failed", time.monotonic() + RETRY_AFTER
                if attempts >= OPEN_ATTEMPTS:
                    log.info("%s: giving up: eject and reinsert the disc to try again", shown)
                status_file.report(device, DriveReport("error", message=reason,
                                                       retrying=attempts < OPEN_ATTEMPTS))
            else:
                # outside the try: a problem reporting is not a disc that failed to open
                status_file.report(device, ready_report(found))
        elif status == DriveStatus.UNKNOWN:
            log.debug("%s: drive status %s, ignored", shown, status)
        # an event wakes it for a change; what it must do by itself is another
        # attempt at a disc that failed to open, once RETRY_AFTER is over, and
        # asking again a drive that answered "not ready" (#282): a disc just put
        # in spins up after the event, and nothing says when it is ready
        retrying = state == "failed" and attempts < OPEN_ATTEMPTS
        timeout: float | None = None
        if retrying:
            timeout = max(0.0, retry_at - time.monotonic())
        elif status == DriveStatus.UNKNOWN:
            timeout = POLL_SECONDS
        events.wait(timeout)


def status_heartbeat(status_file: StatusFile, stop: threading.Event) -> None:
    """Rewrites the status file now and then (#250): a file that stops changing
    tells the tray the program is gone, even after a crash."""
    while not stop.wait(HEARTBEAT):
        status_file.heartbeat()


def idle_watchdog(tree: Tree, stop: threading.Event) -> None:
    while not stop.wait(10):
        for f in tree.files():
            f.stop_if_idle()


def terminate_on_signal(stop: threading.Event, use_fuse: bool) -> None:
    # Ctrl+C (SIGINT), docker stop / systemctl stop (SIGTERM): unmount (if
    # mounted) and exit cleanly, instead of the traceback a signal leaves by
    # default. The handler only sets stop, and from a thread of its own: it can
    # interrupt the main thread anywhere (before or while it waits in
    # fuse_fs.serve(), or while it holds stop's lock); fuse_fs.unmount() ends FUSE.
    def handler(_signum: int, _frame: object) -> None:
        log.info("stopping%s", ": unmounting" if use_fuse else "")
        threading.Thread(target=stop.set).start()

    signal.signal(signal.SIGINT, handler)
    signal.signal(signal.SIGTERM, handler)


def stop_on_end_of_input(stream: TextIO, stop: threading.Event) -> None:
    """Stop when the standard input ends: the tray closes its pipe to stop this
    program (or it ended itself), the same clean stop as Ctrl+C. One way on Linux
    and Windows, where a program without a console cannot send Ctrl+C."""
    for _line in stream:
        pass
    log.info("stopping: asked by the tray")
    stop.set()


def watch_end_of_input(stop: threading.Event, environ: Mapping[str, str] | None = None,
                       stream: TextIO | None = None,
                       stdin: TextIO | None = sys.stdin) -> bool:
    """Start stop_on_end_of_input() when the tray asked for it (STOP_ON_EOF): in
    a terminal nobody closes stdin. pythonw has no stdin (None): nothing to watch."""
    source = stream or stdin
    if (os.environ if environ is None else environ).get(STOP_ON_EOF) != "1" or source is None:
        return False
    threading.Thread(target=stop_on_end_of_input, args=(source, stop),
                     daemon=True, name="tray stop").start()
    return True


def announce_drives(drives: list[str]) -> dict[str, str]:
    """One "watching" line per drive, by the name the user reads (on macOS vendor
    and product, #311); returns those names."""
    names = drive_names(drives)
    for device in drives:
        log.info("watching %s: insert a disc", names[device])
    return names


def run(tree: Tree, library: Library, drives: list[str], audio_langs: list[str] | None,
        use_fuse: bool, lookup_enabled: bool, names: Mapping[str, str] | None = None) -> None:
    stop = threading.Event()
    # the tray's view of this run (#250): written from now on, marked stopped on the
    # way out, however run() ends
    status = StatusFile(status_file_path(), names=names)
    failed: list[Exception] = []

    def worker(target: Callable[..., None], *args: object) -> None:
        # a watcher that dies would leave the program running but deaf to its
        # drive (or never stopping idle files): stop it all and fail instead
        try:
            target(*args, stop)
        except Exception as e:  # noqa: BLE001  re-raised by run() once all is stopped
            failed.append(e)
            stop.set()

    terminate_on_signal(stop, use_fuse)
    watch_end_of_input(stop)
    threads = [threading.Thread(target=worker, args=(idle_watchdog, tree), daemon=True,
                                name="idle watchdog"),
               threading.Thread(target=worker, args=(status_heartbeat, status), daemon=True,
                                name="status heartbeat")]
    threads += [threading.Thread(target=worker,
                                 args=(functools.partial(watch_drive,
                                                         name=(names or {}).get(device)),
                                       device, library, audio_langs, lookup_enabled, status),
                                 daemon=True, name=device)
                for device in drives]
    for t in threads:
        t.start()
    try:
        if use_fuse:
            import fuse_fs  # noqa: PLC0415  already loaded by main() when used
            fuse_fs.serve(stop)
        else:
            stop.wait()
    finally:
        # main() stops the files and unmounts once this returns: no watcher may
        # still be changing the library then (also when FUSE was unmounted from
        # outside, which sets no stop). One adding or removing files is waited
        # for, after that they all see stop; one stuck reading a disc is not.
        stop.set()
        with library_changing:
            pass
        for t in threads:
            t.join(WORKERS_JOIN)
            if t.is_alive():
                log.info("%s: still busy, not waited for", t.name)
        status.stopped()             # a watcher still busy reports nothing after this
    if failed:
        raise failed[0]


def require_fuse(share: str) -> None:
    """fuse_fs is imported only when FUSE is used (here first): --share dlna
    must start on a system without fuse3."""
    try:
        importlib.import_module("fuse_fs")
    # mfusepy raises OSError when it finds no WinFsp
    except (ImportError, OSError) as e:
        raise SystemExit(f"--share {share} mounts the files with FUSE, which is not installed "
                         f"({e}): {osplatform.fuse_install_hint(share)}") from e


def require_samba(share: str, mount: str) -> None:
    """The SMB server that will share `mount`'s folder. Linux: Samba, with the
    smb.conf the installer writes. Windows: its own server. macOS: File Sharing
    (#309); Apple ships its own smbd, which says nothing about sharing, so ask
    whether the server listens, and only say what to do: it may be turned on later."""
    if osplatform.WINDOWS:       # Windows' own SMB server shares the files
        return
    if osplatform.MACOS:
        folder = str(PurePosixPath(mount).parent)  # a macOS path on any host the tests run on
        if osplatform.smb_server_listening():
            log.info("sharing through macOS File Sharing: share %s there, read-only", folder)
        else:
            log.warning("macOS File Sharing is off: no device can open the files. Turn it on in "
                        "System Settings > General > Sharing > File Sharing and add %s, "
                        "read-only (or use --share dlna)", folder)
        return
    # smbd lives in /usr/sbin, which Debian leaves out of a normal user's PATH
    path = os.pathsep.join([os.environ.get("PATH", os.defpath), "/usr/sbin", "/sbin"])
    if shutil.which("smbd", path=path) is None:
        raise SystemExit(f"--share {share} needs the Samba server, but smbd is not installed: "
                         f"run scripts/install.sh --share {share}, "
                         "or sudo apt install samba for the .deb; or use --share dlna")


def tcp_port(value: str) -> int:
    """--http-port: 1-65535. Not 0: the OS would pick a port, but the DLNA
    description would still announce :0, an address nobody can reach."""
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a port number: {value}") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"port out of range 1-65535: {port}")
    return port


class OptionsFileParser(argparse.ArgumentParser):
    """@FILE (#251): one option per line, as `--audio-lang=ita,eng` or
    `--audio-lang ita,eng`; blank lines and lines starting with # are skipped
    (argparse would pass them on)."""

    @override
    def convert_arg_line_to_args(self, arg_line: str) -> list[str]:
        line = arg_line.strip()
        if not line or line.startswith("#"):
            return []
        if not line.startswith("--"):
            return [line]
        line = re.sub(r"\s+#.*$", "", line)    # a comment after an option
        # an option and its value split at the first space, the value kept whole
        return [line] if "=" in line.split(None, 1)[0] else line.split(None, 1)


def quiet_console(environ: Mapping[str, str] | None = None) -> None:
    """Under the tray (STOP_ON_EOF) the console is a file it never rotates: only
    warnings and errors there, once the whole log goes to the rotated log file
    (log_to_file calls it then; with --log none the console keeps everything)."""
    if (os.environ if environ is None else environ).get(STOP_ON_EOF) != "1":
        return
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.StreamHandler) \
                and not isinstance(handler, logging.FileHandler):
            handler.setLevel(logging.WARNING)


def build_parser() -> argparse.ArgumentParser:
    parser = OptionsFileParser(
        description="Expose Blu-rays (3D as Full-SBS) as virtual .ts files on a share. "
                    "@FILE reads more options from FILE, one per line (# for comments).",
        fromfile_prefix_chars="@")
    parser.add_argument("sources", nargs="*",
                        help="Blu-ray drives (/dev/sr0: the movie appears when a disc is "
                             "inserted), ISO files, BDMV folders, 3D MKV rips, or folders "
                             "to scan recursively. None given: watch every optical drive "
                             "found on this machine (/dev/sr*)")
    parser.add_argument("--version", action="version", version=f"spinema {program_version()}")
    parser.add_argument("--mount", default=osplatform.default_mount_point(),
                        help="mount point (default /srv/spinema/Disks; on Windows "
                             "C:\\Program Files\\Spinema\\share\\Disks)")
    parser.add_argument("--audio-lang", default="all",
                        help="audio languages to offer, e.g. ita,eng, or all (default: every "
                             "language on the disc, one track each)")
    parser.add_argument("--audio-files", choices=["per-language", "single", "both"],
                        default="per-language",
                        help="per-language: one file per language, for players without an "
                             "audio track menu (default); single: one file with all the "
                             "tracks; both: per-language files plus the single file in "
                             f"the {MULTI_AUDIO_DIR}/ folder")
    parser.add_argument("--subs", default="all",
                        help="subtitle languages to offer as extra versions drawn into the "
                             "picture, e.g. ita,eng; all (default) or none. Forced subtitles "
                             "of the audio language are always drawn in")
    parser.add_argument("--sub-depth", type=int, default=8,
                        help="3D subtitles: pixels each eye's copy is moved inward; more = "
                             "closer to you (default 8, 0 = on the screen plane)")
    parser.add_argument("--light", action=argparse.BooleanOptionalAction, default=True,
                        help=f"also offer every movie at a lower bitrate in "
                             f"{LIGHT_DIR}/, for weak Wi-Fi (default: on)")
    parser.add_argument("--heavy", action=argparse.BooleanOptionalAction, default=False,
                        help=f"also offer every Blu-ray movie at a higher bitrate in "
                             f"{HEAVY_DIR}/, for a wired network (default: off; not for DVDs)")
    parser.add_argument("--debug", action="store_true",
                        help="also log every jump and the player's reads after it")
    parser.add_argument("--lookup", action="store_true",
                        help="look the disc up online on TheDiscDB: which title is the movie, "
                             "an episode or an extra, and the episodes' real titles. Off by "
                             "default, so no network is touched unless given; asked again on "
                             "every insert, and falls back silently to the offline choice and "
                             "names (S01E05 or E05) on no match or a network error. Blu-ray "
                             "and DVD")
    parser.add_argument("--loader", default=DEFAULT_LOADER,
                        help="the animation shown in a loop after a jump until the movie is "
                             f"ready: {DEFAULT_LOADER} (default, 3D on 3D movies), simple, "
                             "none (the player waits), or a video file (2D, or side by side "
                             "3840x1080)")
    parser.add_argument("--loader-3d", default="none",
                        help="another animation for 3D movies only, side by side (3840x1080)")
    parser.add_argument("--encoder", choices=["auto", *ENCODERS], default="auto",
                        help="auto (default) = NVENC, else VAAPI (Intel GPU), else x264 on "
                             "the CPU, each tried with a real test encode (x264 on macOS); "
                             "nvenc/vaapi/x264/videotoolbox forces one, stopping at startup "
                             "if its test encode fails (videotoolbox: macOS only, untested "
                             "on a real Mac)")
    parser.add_argument("--share", choices=["samba", "dlna", "both"], default="samba",
                        help="samba (default): mount the files for Samba, as before. dlna: "
                             "announce them over DLNA/UPnP instead, for players that browse a "
                             "media server (TVs, Moon VR, Kodi...); neither FUSE nor Samba is "
                             "needed. both: do both")
    parser.add_argument("--http-port", type=tcp_port, default=8201,
                        help="port of the DLNA/HTTP server (--share dlna/both, default 8201)")
    # a log of our own pipeline at a documented place; the kernel's protected
    # symlinks keep other users from redirecting it
    parser.add_argument("--log-file", default=os.path.join(default_temp_dir(),
                                                            "bd3d-pipeline.log"),
                        help="output of the pipelines (FFmpeg, decoders), one section each")
    parser.add_argument("--log", default=str(default_program_log()),
                        help="the program's log is also saved here (default "
                             "~/.local/state/spinema/spinema.log), or none")
    parser.add_argument("--dump-structure", metavar="FILE",
                        help="write the structure of the one disc given (drive, ISO, BDMV or "
                             "VIDEO_TS folder) to FILE, a new file, as JSON and exit: titles, "
                             "play items, keyframe maps, tracks; no video, keys or paths")
    return parser


def split_sources(sources_args: list[str]) -> tuple[list[str], list[str]]:
    """(drives, everything else) from the command line; none given: every drive
    list_drives() finds, watched as if each had been named explicitly."""
    if not sources_args:
        return list_drives(), []
    drives = [a for a in sources_args
              if Path(a).exists() and is_disc_device(Path(a).stat().st_mode)]
    others = [a for a in sources_args if a not in drives]
    return drives, others


def write_structure(sources_args: list[str], out: str) -> None:
    """--dump-structure: one disc only, nothing started (no encoder, mount, server,
    watcher). A drive is read once, so it must hold the disc already."""
    if len(sources_args) != 1:
        raise SystemExit(f"--dump-structure takes one disc, drive, ISO or folder, "
                         f"not {len(sources_args)}: {' '.join(sources_args)}")
    source = str(Path(sources_args[0]).expanduser())
    if not Path(source).exists():
        raise SystemExit(f"not found: {source}")
    # never overwrite: FILE may be the source itself (or a link to it), or a
    # file worth keeping. Checked before the disc is read, and again on creation
    exists = f"--dump-structure: {out} exists already, give the name of a new file"
    if os.path.lexists(out):
        raise SystemExit(exists)
    try:
        text = dump_structure(source)
    except OSError as e:
        raise SystemExit(f"{source}: {str(e).removeprefix(f'{source}: ')}") from e
    created = False
    try:
        with open(out, "x", encoding="utf-8") as f:
            created = True
            f.write(text)
    except FileExistsError:
        raise SystemExit(exists) from None
    except OSError as e:
        if created:                  # ours, half written: not left behind
            Path(out).unlink(missing_ok=True)
        raise SystemExit(f"--dump-structure: cannot write {out}: {e}") from e
    log.info("%s: structure written to %s", source, out)


def prepare_mount_point(mount: str) -> None:
    """Create the FUSE mount point, e.g. Disks/ inside the installer's /srv/spinema.
    On Windows only its parent: WinFsp creates the folder itself."""
    if osplatform.fuse_creates_mount_point():
        _prepare_winfsp_mount_point(mount)
        return
    if os.path.isdir(mount):
        return
    try:
        os.makedirs(mount)
    except FileExistsError as e:
        # a FUSE mount left by a crash: isdir() fails (ENOTCONN), mkdir says EEXIST
        free = osplatform.unmount_hint(mount)
        raise SystemExit(f"cannot use {mount}: not a folder, or a mount left over from a crash? "
                         f"Free it with '{free}' and start spinema again") from e
    except OSError as e:
        raise SystemExit(f"cannot create the mount point {mount}: {e.strerror}. Use a --mount "
                         "folder you can write to; with the .deb, log in again after being "
                         "added to group spinema") from e
    # with the .deb, /srv/spinema belongs to group spinema: whoever starts spinema
    # first creates Disks, and the other members must be able to mount on it too
    os.chmod(mount, os.stat(mount).st_mode | stat.S_IWGRP)


def _prepare_winfsp_mount_point(mount: str) -> None:
    # WinFsp deletes its folder on unmount, and Windows does when the program
    # dies: one still there is another spinema's mount, or a folder someone made
    if os.path.lexists(mount):
        raise SystemExit(f"cannot mount on {mount}: it exists already. Is spinema already "
                         "running? If not, delete the folder: spinema creates it at every start")
    try:
        os.makedirs(os.path.dirname(mount), exist_ok=True)
    except OSError as e:
        raise SystemExit(f"cannot create the folder of {mount}: {e.strerror}. Use a --mount "
                         "folder you can write to") from e


def main() -> None:
    args = build_parser().parse_args()
    sources_args: list[str] = args.sources
    audio_lang: str = args.audio_lang
    subs_arg: str = args.subs
    loader_arg: str = args.loader
    loader_3d_arg: str = args.loader_3d
    mount: str = args.mount
    share: str = args.share
    lookup_enabled: bool = args.lookup
    use_fuse, use_dlna = share in ("samba", "both"), share in ("dlna", "both")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    if args.debug:
        log.setLevel(logging.DEBUG)      # ours only: libfuse's debug output is huge
    log_path: str = args.log
    log_to_file(log_path)

    log.info("spinema %s", program_version())
    if log_path != "none":
        log.info("log saved in %s", log_path)
    if args.dump_structure is not None:     # one disc, written out: nothing else starts
        return write_structure(sources_args, args.dump_structure)
    encoder, vaapi_device = pick_encoder(args.encoder)
    log.info("video encoder: %s%s", encoder, f" ({vaapi_device})" if vaapi_device else "")
    audio_langs = None if audio_lang.strip().lower() in ("", "all") else lang_list(audio_lang)

    drives, others = split_sources(sources_args)

    tree = Tree()
    Source.sub_depth = args.sub_depth
    subs = subs_arg.strip().lower()
    sub_langs = None if subs in ("", "all") else [] if subs == "none" else lang_list(subs_arg)
    loader, loader_3d = loader_video(loader_arg), loader_video(loader_3d_arg)
    lib = Library(tree, encoder, args.log_file, args.audio_files, args.light, sub_langs,
                  loader, loader_3d, vaapi_device, heavy=args.heavy)
    for source in discover(others, audio_langs,
                           lookup_enabled=lookup_enabled) if others else []:
        lib.add(source)
    if not tree.files() and not drives:
        raise SystemExit("no source found")
    names = announce_drives(drives)

    if use_fuse:
        require_fuse(share)
        require_samba(share, mount)
        prepare_mount_point(mount)
        import fuse_fs  # noqa: PLC0415
        fuse_fs.mount(tree, mount)
    dlna: Dlna | None = None
    try:
        if use_dlna:
            try:
                dlna = Dlna(tree, args.http_port)
                dlna.start()
            except OSError as e:
                dlna = None  # Dlna() / start() close what they had opened before failing
                hint = (" (minidlna? another DLNA/media server often takes this port first: "
                         "stop it, or try a different --http-port)"
                         if args.http_port == 8200 else "")
                raise SystemExit(f"DLNA: cannot start on port {args.http_port}: {e}{hint}") from e
        run(tree, lib, drives, audio_langs, use_fuse, lookup_enabled, names)
    except KeyboardInterrupt:
        pass
    finally:
        for f in tree.files():
            f.close()
        if dlna is not None:
            dlna.stop()
        if use_fuse:
            import fuse_fs  # noqa: PLC0415
            fuse_fs.unmount()


if __name__ == "__main__":
    osplatform.relaunch_with_library_path()    # macOS: dyld reads its library path at launch
    main()
