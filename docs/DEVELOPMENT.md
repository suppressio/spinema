🌐 **English** | [Italiano](DEVELOPMENT.it.md)

# Development

> Developer guide, current. For people working on the code; to install and use the program, the [README](../README.md) is enough.

How to run the program from a clone, where things are in the code, what the tests check and how to read the logs. For what the program does and how, see [ARCHITECTURE.md](ARCHITECTURE.md).

---

## Setting up

1. Run the native install once (the [script from a clone](INSTALLATION.md#script-from-a-clone)), including the Samba share. It installs everything a clone needs as well:
   - the system packages (FFmpeg, libbluray, libdvdread, fuse3; Samba when using the Samba share);
   - the edge264 decoder in `/opt/spinema/bin`;
   - the plain folder `/srv/spinema` (spinema mounts `Disks` inside it at every start);
   - `user_allow_other` in `/etc/fuse.conf`.
2. Start the program from the clone instead of the installed copy:

   ```bash
   cd src
   PATH=/opt/spinema/bin:$PATH python3 bd3d_fs.py --debug /dev/sr0
   ```

   The first log line gives the version, e.g. `spinema v1.1.0-2-gabc1234`: two commits after v1.1.0.
3. Stop it with **Ctrl+C**: it unmounts `/srv/spinema/Disks` and removes its temporary files.

- **Only one copy at a time.** The installed one and the one in the clone use the same mount point. The second refuses to start, with a message that says so.
- **After a crash, or a `kill -9`,** the mount point stays busy: `fusermount3 -u /srv/spinema/Disks`.
- **VS Code:** open the folder and pick `.venv` as the interpreter; `scripts/check.sh` creates it. `.vscode/` turns Pylint off, because the checks are the ones in `pyproject.toml`.

---

## Where things are

| File | What it does |
|---|---|
| `src/bd3d_fs.py` | The program: the command line, the program's log file, the drive watcher, and wiring `library.py` to a front end (`fuse_fs.py`, `http_server.py`/`dlna.py`). |
| `src/library.py` | The library of virtual files: `VirtualFile` (the constant-bitrate `.ts`), `Generator` (a running pipeline: start, jump, pause, stop, the loading picture), `SidecarFile` (external subtitles, passthrough) and `Library`/`Shelf` (turns a disc's sources into files of the `Tree`). Synchronous and thread-safe; imports neither `bd3d_fs.py` nor a front end, `mfusepy` or a FUSE runtime. |
| `src/sources.py` | What a movie is made of: `BlurayDiscSource`, `DvdSource`, `MkvSource`. Each one says how to read its video from a given time (`video_command`), and gives its audio, subtitles and keyframes. |
| `src/pipeline.py` | The decode chain: reader → decoder → FFmpeg encoder at constant bitrate. Also the encoder choice (NVENC or x264) and the quality. |
| `src/bluray.py` | A small ctypes binding to libbluray: it opens a disc, ISO or folder, and reads its files decrypted. |
| `src/osplatform.py` | The calls that differ by OS: drive status, the drives to look at, how the drive watcher is woken (`drive_events()`: DiskArbitration events on macOS, udev events on Linux, `WM_DEVICECHANGE` on Windows, a 3 s timer where none would come), loading a shared library, and the default temp dir and log path. Linux and Windows are implemented, macOS partly (the FUSE calls on macFUSE: mount point, library, unmount, install hint; the drive watching, MakeMKV's libmmbd in `MakeMKV.app`, Homebrew's library folders with the one restart that sets dyld's path, the raw device for a DVD; the rest is in #97's other sub-issues). Named osplatform, not platform, to avoid shadowing the standard library module of that name. |
| `src/bdmv.py` | Blu-ray navigation files: playlists (MPLS), clip info (CLPI), seeking in the `.ssif`. |
| `src/disc_reader.py` | Reads a Blu-ray title from a given time. 3D: video for edge264 on stdout and audio to ffmpeg over loopback TCP. 2D: one filtered TS stream. It runs as its own process. |
| `src/ssif_demux.py` | Splits the 3D `.ssif` stream into H.264 plus MVC for edge264. |
| `src/dvd.py` | libdvdread through ctypes, the IFO files, and the exact seek; its titles are chosen by `title_choice.py`. |
| `src/title_choice.py` | What to offer from a disc: the movie, or the episodes of a series and its extras. No field of a disc says what a title is, so it is told from clues, the strongest first: the content (a play-all lists the episodes), the tracks (a bonus has fewer languages or subtitles), then the length. How they were measured: [RESEARCH.md](RESEARCH.md#title-selection-the-clues-measured). One abstract class, `TitleChoice`, for every kind of disc (a template method): it sees titles through a small `Protocol` (a number, a duration, segments, the audio languages, how many subtitles) and never a disc. A disc type subclasses it to name its titles in the log, and may override three hooks: `candidates()` (which titles are looked at, default all), `version()` (which version of one thing is kept, default the longest) and `is_whole()` (whether a title that plays others is one thing cut in parts, default never). Each title left out is logged at debug level with the reason. The DVD goes through it (`dvd.DvdTitleChoice`); its Blu-ray subclass (`sources.PlaylistChoice`, on `sources.playlist_titles()`) adds what only a Blu-ray has: the 3D version instead of the 2D one, a 3D movie cut in parts, the region variant with the audio language asked for. The program does not use it yet: `test_title_comparison.py` checks it against `all_on()`. |
| `src/dvd_reader.py` | Reads a DVD title from a given time as an MPEG program stream for FFmpeg. It runs as its own process. |
| `src/langs.py` | One spelling per language (ISO 639-2). |
| `src/lookup.py` | `--lookup` (#84, #69): what TheDiscDB says each title of a disc is (main movie, episode with its numbers, extra) and its name, by the disc's content hash; asked on every insert, no local cache. The same for Blu-ray and DVD: `sources.py` lists the files to fingerprint and picks the titles. |
| `src/tree.py` | The tree of folders and files Library builds, independent of how it is served: ids, not FUSE inodes, though Bd3dFS reuses them as such. |
| `src/fuse_fs.py` | The FUSE front end (`--share samba`/`both`): Bd3dFS mounts the tree for Samba through vendored `mfusepy`. The only module loading the adapter, loaded only when FUSE is used, so `--share dlna` runs without it. |
| `src/http_server.py` | The same tree over plain HTTP: a byte Range maps straight onto a `FileEntry.read()`, like a FUSE read. Used standalone (`--share dlna`/`both`) and as the transport dlna.py's endpoints ride on. |
| `src/didl.py` | DIDL-Lite (the XML listing media) and the SOAP envelopes of ContentDirectory (Browse) and ConnectionManager: pure string building, no XML parser on untrusted input. |
| `src/ssdp.py` | SSDP: answers M-SEARCH and sends NOTIFY ssdp:alive/byebye, so DLNA renderers find the server without being told its address. |
| `src/dlna.py` | Wires http_server.py, didl.py and ssdp.py into one MediaServer: the device description, ContentDirectory/ConnectionManager control endpoints, and the SSDP responder's start/stop. |
| `loaders/` | The loading animations shipped with the program. The Blender scripts that render them are in [spinema-assets](https://github.com/suppressio/spinema-assets). |
| `icons/` | The tray icon (`spinema.png`, `spinema.ico` with every size for Windows), made by `icon_tray.py` in [spinema-assets](https://github.com/suppressio/spinema-assets); the tray draws its states on it (`src/tray_icon.py`). |
| `tools/bdprobe.c` | The first probe of the project (roadmap phase 0): it opens a disc with libbluray and dumps the start of the 3D stream. |
| `src/mfusepy.py` | Vendored FUSE adapter used only by the Samba/both path; it is loaded conditionally and talks to the system libfuse3 runtime. |

The path of a piece of the file, from the player to the disc: the player reads bytes from a file in `/srv/spinema/Disks` → `fuse_fs.py` hands the read to `VirtualFile.read()` (`library.py`), which turns the byte into a time (the bitrate is constant) → if no pipeline is at that time, it starts one: the source's reader (`disc_reader.py`, `dvd_reader.py` or FFmpeg for MKV), then the decoder (edge264 for 3D, FFmpeg otherwise), then FFmpeg encoding the `.ts` → the bytes go back to the player. `--share dlna` takes the same tree and the same `VirtualFile.read()` (`FileEntry` in `tree.py`), through `http_server.py`'s Range handling instead of a FUSE read; `dlna.py` only adds the UPnP description and discovery on top.

The code, its comments and the log messages are in English. The documentation is in two languages: every `.md` file has an `.it.md` twin, to be changed together.

---

## Checks and tests

```bash
scripts/check.sh                  # what GitHub runs on every pull request
scripts/check.sh --integration    # also the tests on the disc in the drive
```

`check.sh` runs, in this order:
- **ruff**: style and common mistakes, with a broad rule set in `pyproject.toml`;
- **pyright**: types, in strict mode;
- **shellcheck**: the scripts in `scripts/` and `docker/`;
- **the unit tests**.

The first run creates `.venv` with the pinned tools from `requirements-dev.txt`. The program's own dependencies come from the system. GitHub runs the same script (`.github/workflows/check.yml`) on every pull request and on every push to `next` and `main`, on Ubuntu 24.04 and Windows; on macOS too on every push to `next` and `main` (a merge, and the release push to `main`; #325), for a pull request with the label `macos` (add it when a change concerns macOS: the checks run again before the merge) and when started by hand from the Actions tab. Not on every pull request: the macOS runner can wait in the queue until GitHub cancels the job (#258). The unit tests, ruff and pyright stay green on all three (macOS checked at the latest by the push after the merge) while the v1.3 refactor makes the core portable; macOS and Windows skip whatever still needs Linux only (FUSE, the drive ioctl, the SIGTERM shutdown test; `dpkg` for the Debian version checks) and run no integration tests (no disc, no FUSE there). A pytest skip does not hide code from pyright: a POSIX-only call sits behind `if sys.platform != "win32"` (or after `if sys.platform == "win32": raise ...`), which pyright reads as a platform boundary.

### Unit tests (`tests/`)

They need no disc and no drive, and take a few seconds.
- `tests/builders.py` writes small but real MPLS, CLPI and IFO files and TS streams.
- `tests/fakes.py` stands in for libbluray and libdvdread (`FakeBluray`, `FakeDvd`).
- Some tests are property-based ([Hypothesis](https://hypothesis.readthedocs.io), a development dependency only): they generate irregular keyframe timelines and check the invariants of the pipelines. Keep their strategies small: in `test_library.py` every pipeline is a real process.
- In `test_library.py` a small program stands in for FFmpeg. Whatever is read to its end (the synthetic tail) must end, as `ffmpeg -t` does: one that writes forever fills the memory.
- `test_title_comparison.py` checks that on every recorded Blu-ray the shared choice, through its Blu-ray subclass (`sources.PlaylistChoice`), offers what `all_on()` does: the same movie or episodes in the same order, the same extras (#350). It also prints a report of how the playlists of each disc share content (#181), useful when a new disc differs. Read it with `.venv/bin/python -m pytest -q -s tests/test_title_comparison.py`.

One test file per module: `test_bdmv.py` for `bdmv.py`, and so on. A fix comes with the test that would have caught the bug.

### Recorded discs (`tests/discs/`)

A disc's structure, written by [`--dump-structure`](OPTIONS.md#a-discs-structure), replays in the unit tests as if the disc were in the drive. `tests/recorded.py` (`RecordedSource`) answers the program's readers of playlists, clips, IFO files and navigation packs from the JSON; everything above them is the program's own: the choice of titles, their names, the files the library shows, the keyframes a jump lands on. No drive, libbluray, libdvdread, decoder or FFmpeg is involved.

For every file in `tests/discs/`, `test_recorded.py` checks:
- the titles the program takes and the files it shows (names, languages, extras), against `tests/discs/expected/` with the same file name;
- the pipeline invariants of `test_library.py` on the disc's own keyframes, with the stand-in for FFmpeg: the head of the file is cached, a pipeline starts on a packet boundary at or before the read and covers it, the same read again starts nothing.

To add a disc:

1. Record it: `python3 src/bd3d_fs.py --dump-structure tests/discs/NAME.json /dev/sr0`. Name the file after the disc's volume label (an unlabelled DVD: `DVD-<fingerprint>`, as the program names it). The dump holds no path, key or stream content.
2. Write `tests/discs/expected/NAME.json` by hand, from what the disc really holds:

   ```json
   {
    "titles": [
     ["00002", "S01E01 - Show", 1450.0]
    ],
    "tree": [
     "Blu-ray",
     "Blu-ray/ITA - S01E01 - Show.ts"
    ]
   }
   ```

   `titles`: one `[title, name, duration]` per source, in the program's order; the title is the playlist (Blu-ray) or the title number (DVD). `tree`: every folder and file the library shows, sorted, with one file per audio language and per subtitle language.
3. Run `scripts/check.sh`. Nothing else changes.

The `SYNTHETIC_*` and `DVD-7b90ebcd29ee` files are no real discs: they are the dumps of the synthetic discs in `test_recorded.py`, and a test checks that they still are. When the dump format changes, write them again from `dump_structure()`.

### Integration tests (`tests/integration/`)

They run on the disc in the drive (`BD3D_TEST_DRIVE`, default `/dev/sr0`) or on a 3D MKV (`BD3D_TEST_MKV=~/Videos/movie.mkv`). They check:
- **what the disc holds:** title, duration, languages, subtitles, the files it would show;
- **keyframes:** where a jump lands, at six points of the movie;
- **decoder input:** the bytes handed to edge264 or FFmpeg at 37% of the movie, demuxed and decrypted;
- **decoded 3D frames:** 48 frames at 50%, decoded by edge264 (3D only);
- **the virtual file:** a piece read through the real pipeline, with the right streams, picture size and timestamps.

The first run on a disc records a reference in `~/.cache/spinema/reference/`: hashes only, no disc content. Later runs must match it byte for byte. After a change that is meant to alter the output (a new filter, a different stream order), record it again:

```bash
BD3D_UPDATE_REFERENCE=1 scripts/check.sh --integration
```

Which tests matter for which change:

| Change in | Run |
|---|---|
| any file | `scripts/check.sh` |
| `bdmv.py`, `disc_reader.py`, `ssif_demux.py`, `bluray.py` | with a Blu-ray in the drive (3D if you can): `--integration` |
| `dvd.py`, `dvd_reader.py` | with a DVD in the drive: `--integration` |
| `library.py` (jumps, pipelines), `fuse_fs.py` | the tests, then a real session on the glasses or VLC, with jumps back and forth |
| `tree.py`, `http_server.py`, `didl.py`, `ssdp.py`, `dlna.py` | the tests, then `--share dlna` with a real DLNA renderer on the LAN (discovery, browsing, playback and seeking): SSDP's multicast socket and a renderer's own behavior cannot be tested without one |
| `scripts/install.sh`, `update.sh` | a clean Debian 13 and Ubuntu 24.04 container |

---

## Logs

### The program's log

It goes to the terminal and to `~/.local/state/spinema/spinema.log`, with the date (`--log` to change it; with Docker: `docker compose logs -f`). The lines to know:

| Line | Meaning |
|---|---|
| `spinema v1.1.0` | the version: the first thing to ask for in a bug report |
| `video encoder: nvenc` | NVENC, VAAPI or x264, chosen at start (a run that falls back to x264 says so, see below) |
| `watching /dev/sr0: insert a disc` | a drive is watched, even when it is empty |
| `DLNA: spinema announced at http://192.168.1.5:8201/description.xml` | `--share dlna`/`both`: the HTTP+SSDP server started, with the URL a renderer fetches its description from |
| `/dev/sr0: disc inserted, opening it` / `disc ejected` | the drive saw a disc go in or out |
| `+ Blu-ray 3D/ITA - Movie - 3D SBS.ts (120 min, 24.0 Mbit/s, audio …)` | a file appeared: its length, bitrate and tracks |
| `- …` | a file went away (eject) |
| `…: pipeline from 1234.5s (requested 1236.0s, offset …) for 192.168.1.20` | a player read there: decoding starts from the keyframe before the requested time. `for` names the reader: the client IP over DLNA/HTTP, `pid N (smbd: client [IP])` over Samba (one smbd per client) |
| `…: movie ready, 0.6s after the jump (…)` | after a jump, how long the loading animation ran |
| `…: ignoring the player's late reads for the position it left` | normal after a jump: the player still asks for the old position for a moment |
| `…: stopping its pipeline, … is reading the same disc` | another file on the same disc started playing: one disc, one pipeline |
| `/dev/sr0: AACS, decrypted with libaacs` | the disc's protection and what opened it (`MakeMKV (libmmbd)`, or `not encrypted`) |
| `…: the player receives 87% of the data rate …, with 60s of movie ready ahead …` / `back to real time` | the movie is ready but the player pulls it slowly: the network (try `Light/`) or the player itself; then it recovers |
| `…: the player receives 62% …, and only 0.5s of movie is ready ahead …` | the player is waiting for us: the disc or the decoding is slow there |
| `…: the player waited 12s for the movie at 1:09:10 …` | one read waited that long for the pipeline: a damaged or dirty spot on the disc, a busy drive or CPU |
| `…: no reads for 120s, stopping a pipeline (started for …)` | the player stopped or paused for a long time |
| `…: ffmpeg could not open the encoder h264_nvenc: restarting the pipeline with x264, which this run keeps using (…): [h264_nvenc @ …] No capable devices found` | the GPU could not open the encoder for the real encode (seen: its video memory taken by another program). That pipeline starts again with x264, and every pipeline of the run uses x264 from then on; restart spinema to try the GPU again |
| `…: the pipeline failed (disc_reader.py exited with code 1): disc_reader: read error in BDMV/STREAM/00098.m2ts at offset … (clip 00098, 01:09:10 into the title): giving up, the title ends here` | a stage ended with an error: which one and how (its exit code, or the signal that killed it), then the last error line of that pipeline in the pipeline log. The reads that need what it never made fail: the player shows an error |
| `…: read at … failed` + traceback | a bug: a pipeline that failed is not logged again here (the warning above said why), the player only gets the read error; the program goes on |

`--debug` adds:
- every jump and the player's reads in the 20 seconds after it: how long it waited, and whether it looked paused;
- the full command of each pipeline, which can be copied and run by hand (see below);
- the drive states that were ignored.

### The pipeline log

`--log-file` (default `/tmp/bd3d-pipeline.log`) holds the output of the readers, the decoders and FFmpeg, one section per pipeline headed `=== date time file: pipeline from 1234.5s ===` (beyond 10 MB the older part moves to `.1`). Look here first when the picture or the sound is wrong. Useful lines:
- `disc_reader: clip 00098, keyframe -0.006s, ssif offset 0`: where the Blu-ray reader started;
- `dvd_reader: title 2, VOBU at 600.040s (sector 123456)`: where the DVD reader started;
- `dvd_reader: sectors X-Y unreadable, going on from Z`: a damaged spot, skipped;
- `bluray: read error in BDMV/STREAM/00098.m2ts at offset 123456: trying again (2 of 3)`: a unit the drive could not read, asked for again from its first byte;
- `disc_reader: read error in BDMV/STREAM/00098.m2ts at offset 123456 (clip 00098, 01:09:10 into the title): giving up, the title ends here`: still unreadable at the third attempt: the title ends there, and the pipeline counts as failed;
- FFmpeg warnings: "Could not find codec parameters" at the start is harmless, the stream is found a moment later. An `Error` line is not.

---

## Taking a pipeline apart

The `--debug` command of a pipeline gives the playlist, title and tracks. Each stage can then be run alone, from `src/`, with `PATH=/opt/spinema/bin:$PATH`. `ffplay` shows the result; on Debian it is a package of its own (`sudo apt install ffplay`).

```bash
# 2D Blu-ray: the filtered stream, straight into a player
python3 disc_reader.py /dev/sr0 --playlist 00800 --start 600 --mode 2d | ffplay -

# 3D Blu-ray: the two views decoded side by side
python3 disc_reader.py /dev/sr0 --playlist 00070 --start 600 | edge264mvc_test - -O | ffplay -f yuv4mpegpipe -

# DVD: the title with its first audio track
python3 dvd_reader.py /dev/sr0 --title 2 --start 600 --audio 0x80 | ffplay -f mpeg -
```

With MakeMKV's decryption, the command starts with `LIBAACS_PATH=libmmbd LIBBDPLUS_PATH=libmmbd`, as in the `--debug` line.

A piece of a virtual file, as a player gets it:

```bash
f="/srv/spinema/Disks/Blu-ray 3D/ITA - Movie - 3D SBS.ts"
dd if="$f" bs=188 skip=5000000 count=20000 status=none > /tmp/piece.ts
ffprobe -hide_banner /tmp/piece.ts
```

## Windows: the edge264 decoder

The Windows port (#10) decodes 3D with the same edge264-mvc as Linux, cross-compiled from Linux at the commit `scripts/install.sh` pins:

```bash
sudo apt install gcc-mingw-w64-x86-64-posix make git
scripts/build-edge264-windows.sh            # dist/windows/: edge264mvc_test.exe, edge264mvc.2.dll, LICENSE_BSD.txt, edge264.commit
```

The two files go side by side and need nothing else: MinGW's runtime and winpthreads are linked in statically, they only import `KERNEL32.dll` and `msvcrt.dll`. edge264's BSD licence (`LICENSE_BSD.txt`) must ship with them. The build is portable like the `.deb`'s (baseline x86-64, faster variants picked at run time).

GitHub runs the same script in `debian:trixie` (`.github/workflows/edge264-windows.yml`) on every pull request that changes it or the commit pinned in `install.sh`, checks that the files are Windows x86-64 binaries and keeps them as the `spinema-edge264-windows` artifact, which the Windows installer (#107) takes; it can also be started by hand from the Actions tab.

To check a build, decode the same input on Linux and on Windows and compare the frames: `edge264mvc_test - -O < input.264` on both, then an MD5 per Y4M frame. The input is what `disc_reader.py` writes for a 3D title (see *Taking a pipeline apart*). Checked for #105 on a Windows 11 VM with 2 cores: every frame identical to Linux (1243 frames of a 3D Blu-ray), about 4.3× real time (Linux on 2 cores of the host: about 6×).

## Windows: the installer's files

`scripts/build-windows-files.sh` assembles, on Linux, the folder the Windows installer (#107) puts in `C:\Program Files\Spinema`. Every download is pinned with its sha256:

| Folder | What | From |
|---|---|---|
| `python\` | Python embeddable package; its `._pth` adds `Lib` and `..\src`. Spinema itself needs only the standard library. The tray (#266) needs tkinter, pystray and Pillow, which an embeddable package has no place for: tkinter (`_tkinter.pyd` and its DLLs flat in `python\`, `Lib\tkinter`) is taken from the installer of the same Python version, found by the name of its MSI, "Tcl/Tk Support"; pystray and six come from PyPI, unpacked by hand into `Lib` (no pip, no site-packages). Every download is pinned with its sha256 | python.org, PyPI |
| `src\`, `loaders\`, `icons\` | the program, with a `version` file; the tray's icon | this repository |
| `tcl\` | Tk's scripts, for the tray's log window | python.org's installer |
| `dll\` | libbluray, libaacs, libbdplus and only the DLLs they import; `libaacs.dll` and `libbdplus.dll` copies, the names libbluray loads (#223) | MSYS2 ucrt64 packages listed in `scripts/windows/msys2-packages.txt` |
| `dll\` | `libdvdread-8.dll`, built **without** a link to libdvdcss: it loads `libdvdcss-2.dll` at run time when the user has it, as Debian's does. MSYS2's links it, and without libdvdcss no DVD would work | `scripts/build-libdvdread-windows.sh` (VideoLAN source) |
| `bin\` | `ffmpeg.exe`, `ffprobe.exe` (static GPL build); edge264 | BtbN's month-end build (kept by BtbN, the daily ones go after two weeks); `scripts/build-edge264-windows.sh` or `EDGE264_DIR` |
| `licenses\` | the licence of everything above | each source |

libdvdcss and the AACS keys are not shipped, the same line as the `.deb`: the user gets them. At the end `scripts/windows/pe_imports.py` reads the import table of every `.exe`, `.dll` and `.pyd` and fails if one imports a DLL that is neither shipped next to it nor part of Windows; `--closure` is how the DLLs of `dll\` are picked.

```bash
sudo apt install gcc-mingw-w64-x86-64-win32 gcc-mingw-w64-x86-64-posix make git meson ninja-build curl xz-utils zstd unzip cabextract msitools
scripts/build-windows-files.sh              # dist/windows/Spinema/, downloads kept in ~/.cache/spinema-windows
```

GitHub runs it in `debian:trixie` (`.github/workflows/windows-files.yml`) on every pull request that touches it, and keeps the tree as the `spinema-windows-files` artifact. Checked for #231 on the Windows 11 VM: with that tree in `C:\Program Files\Spinema` and no other setup, `--dump-structure` on Predator 2 (AACS + BD+) worked and read the volume label. Checked for #266 (2026-12-08): from the installed tree, tkinter (Tk 9.0.4), pystray and Pillow import, and a Tk window opens.

## Windows: the installer

`scripts/build-windows-installer.sh` wraps `scripts/build-windows-files.sh`'s tree into an NSIS installer (`scripts/windows/spinema-installer.nsi`), compiled with `makensis` on Linux:

```bash
sudo apt install gcc-mingw-w64-x86-64-win32 gcc-mingw-w64-x86-64-posix make git meson ninja-build curl xz-utils zstd unzip cabextract msitools nsis
scripts/build-windows-installer.sh          # dist/windows/spinema-installer.exe
```

Per machine, as admin (`RequestExecutionLevel admin`). What it installs in `C:\Program Files\Spinema`, beyond the tree above:

- `spinema.cmd` (`scripts/windows/spinema.cmd`): puts `bin\` first on `PATH` and runs `python\python.exe src\bd3d_fs.py`. A Start menu shortcut runs it with no arguments: every drive found, shared over SMB, the same default as `scripts/install.sh` on Linux. No autostart (same choice as Linux).
- *Spinema tray* (#266): a shortcut to `python\pythonw.exe src\tray.py` (no console window), with `icons\spinema.ico`. `tray.py` puts `bin\` first on `PATH` itself, since it starts Spinema without going through `spinema.cmd`. "Start at logon" is a box on the installer's tray page, cleared: when ticked, a shortcut goes into the Startup folder of every user (the install is per machine), which the uninstaller removes. The user guide is [WINDOWS.md](WINDOWS.md).
- the WinFsp MSI (pinned with its sha256, like everything in `scripts/build-windows-files.sh`), installed silently (`msiexec /quiet`) only when `HKLM\SOFTWARE\WinFsp\InstallDir` is missing — the same registry key `mfusepy.py` itself reads to find WinFsp.
- `tools\spinema-share.ps1` (#234, #236) and `share\` (Modify for `BUILTIN\Users`, `icacls ... *S-1-5-32-545:(OI)(CI)M`: Spinema mounts `Disks` there itself). A page of the installer reads the PC's sharing first (`spinema-share.ps1 probe`, the tool unpacked to the plugins folder, since nothing is installed yet), then offers to keep it as it is (default, and what a silent install does), or to switch the whole PC to guest or to password protected sharing; what each choice changes is explained to users in [WINDOWS.md](WINDOWS.md). The choice reaches the tool through the 64-bit PowerShell (`$WINDIR\sysnative\WindowsPowerShell\v1.0\powershell.exe`, never the 32-bit one NSIS itself runs under: no `LocalAccounts` module there, and its `HKLM\SOFTWARE` is `WOW6432Node`). A password is written to a temp file and piped in (`< file`, not on the command line, where Task Manager's command-line column would show it), the file deleted right after. Its Start menu shortcut, *Spinema - share*, is flagged *Run as administrator* (the tool refuses a non-elevated run): NSIS has no switch for that flag, so the installer sets it in the `.lnk` file itself, the same for *Spinema - get libdvdcss*.
- two inbound firewall rules (`netsh advfirewall firewall add rule ... profile=private`) for `python\python.exe`, the DLNA server's port (default 8201/TCP) and SSDP (1900/UDP): added before Spinema ever listens, so that no prompt (and no silently-created Block rule on a cancelled one) can appear. A port-only rule is not enough: Windows still prompts for the program, and the Block rules a cancelled prompt leaves win over any Allow rule (*Windows port* in `docs/RESEARCH.md`). The installer deletes them by name before adding them, since `netsh` does not deduplicate and the installer may run again over an install.
- a last page naming where the AACS key database goes (`%APPDATA%\aacs\KEYDB.cfg`) and that libdvdcss is not shipped (same choice as the `.deb`). libdvdcss comes on request only: `tools\get-libdvdcss.py` — run with `python\python.exe` as administrator, from the Start menu's *Spinema - get libdvdcss* or from an unchecked box on the finish page — asks, then downloads the pinned MSYS2 package `mingw-w64-ucrt-x86_64-libdvdcss-1.6.0-1-any.pkg.tar.zst` (checked by its sha256) and puts `libdvdcss-2.dll` in `python\`, next to `python.exe` (libdvdread loads it with `LoadLibraryExA("libdvdcss-2.dll", NULL, 0)`, so the standard DLL search order applies, which starts from the folder of the executable), and its licence in `licenses\libdvdcss\`.

The uninstaller calls `spinema-share.ps1 remove` (the share and the user `spinema`; the PC's sharing settings stay), then `changes`: if Spinema had changed those settings it asks, default no and never in a silent uninstall, whether to run `restore`, which puts back the values the tool recorded before its first change under `HKLM\SOFTWARE\Spinema`. Then it deletes that key (in the 64-bit view) and the firewall rules; then the files, the shortcut and the registry's uninstall entry. WinFsp itself is left installed (other software may use it).

GitHub runs the build in `debian:trixie` (`.github/workflows/windows-installer.yml`) on every pull request that touches it, and keeps `spinema-installer.exe` as the `spinema-windows-installer` artifact; on a published release it also attaches it to the release (#260). Checked on the Windows 11 VM for #232 (2026-12-05/06), with the drive passed through: GUI and silent install, every choice of the share page, Predator 2 (AACS + BD+) and a CSS DVD read by the normal user (libdvdcss from the finish page), the share and DLNA reached from another machine without a firewall prompt, a silent uninstall, and `restore` run by hand. Checked for #266 (2026-12-08): a silent install over the old one (the tray's files and shortcut land, and no Startup shortcut). Not checked yet: the uninstaller's restore question in the GUI.

---

## Releases

1. Everything committed, `scripts/check.sh` clean, GitHub's check green.
2. An annotated tag and the release: `git tag -a v1.2.0 -m v1.2.0 && git push origin v1.2.0`, then `gh release create v1.2.0` with the notes. GitHub attaches the `.deb` (`.github/workflows/deb.yml`) and `spinema-installer.exe` (`.github/workflows/windows-installer.yml`) by itself, built from the tag.
3. `install.sh`, `update.sh` and the Docker image write the tag into a `version` file next to the program. Users update with `scripts/update.sh`.

The version numbers follow what changes for users: a new feature or a new kind of disc is a minor release (1.1 → 1.2), a fix only is a patch (1.1.0 → 1.1.1).
