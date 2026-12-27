🌐 **English** | [Italiano](ARCHITECTURE.it.md)

# How it works

> Design document, current: how the program reads, decodes and serves a disc, as built in the latest release. Background facts on the Blu-ray format are in [RESEARCH.md](RESEARCH.md).

Back to the [README](../README.md).

## The problem: MVC

A 3D Blu-ray does not contain two videos side by side. It stores the 3D as **MVC** (H.264 _Multiview Video Coding_): a normal 2D video for the left eye plus a "dependent view" with the differences for the right eye. XR glasses and almost every 3D player want **SBS** (side-by-side: both eyes in one frame), and practically nothing outside dedicated Blu-ray players decodes MVC: Android and its players cannot, and FFmpeg silently drops the dependent view. The usual answer is to rip and convert every movie to SBS: hours of work and 10-20 GB for each movie. Spinema decodes the MVC while you watch instead:

```
3D Blu-ray in the drive (or an ISO / BDMV folder / MKV rip)
        │  libbluray + libaacs: read and decrypt on the fly
        ▼
   base + dependent view ─► edge264 (MVC → SBS 3840×1080) ─► encoder (NVENC, VAAPI or x264) + audio
        │
        ▼
   "ITA - movie - 3D SBS.ts"  a virtual file in an SMB share (it does not exist on disk)
        │   Wi-Fi
        ▼
   Glasses / headset: player ► network share ► Spinema ► Disks ► movie   → 3D, pause, seek
```

## The parts

- **Reading the disc.** libbluray reads the disc (or ISO/BDMV) and decrypts it through libaacs or MakeMKV's libmmbd (`src/bluray.py`, a small ctypes binding). The movie is the longest playlist whose clips all have an MVC dependent view (`src/bdmv.py` reads playlists and clip info).
- **Both views.** The `.ssif` file of a 3D clip interleaves base (PID 0x1011) and dependent (0x1012) view in extents. `src/ssif_demux.py` pairs the two PES packets of each frame on their DTS and writes them as Annex B for edge264. It drops the Blu-ray delimiter, filler and end-of-sequence NAL units, as MakeMKV does. libbluray older than 1.4 cannot open `.ssif` files, so the same bytes are rebuilt from the two `.m2ts` files.
- **edge264-mvc** decodes both views and writes them side by side (`edge264mvc_test -O`). FFmpeg alone cannot: it drops the dependent view.
- **Seeking.** A time goes through the EP_map (keyframe positions) and the extent table of the clip to a byte of the `.ssif`. Movies made of several clips (Tron: two) are played in sequence, and the audio timestamps of later clips are moved onto one timeline.
- **Audio.** `src/disc_reader.py` reads the disc once: video to edge264, the chosen audio track (with its language from the playlist) to FFmpeg over loopback TCP (FFmpeg listens on a free port of 127.0.0.1, the same on every platform), each from its own thread. The keyframe is forwarded with the audio as a timing anchor, so audio and video start exactly together. Measured against the MKV path: 4 ms.
- **The virtual file.** The encoder uses **constant bitrate** and the MPEG-TS muxer pads to exactly 24 Mbit/s, so byte _X_ is second _X_ / 3,000,000 of the movie. `src/library.py` holds `VirtualFile` and its `Generator` pipelines, independent of how they are served; a **FUSE** file system (`src/fuse_fs.py`) is a thin adapter mounting them. It restarts decoding when the player jumps and pauses the pipeline when it gets too far ahead. Only one pipeline per drive runs at a time, because two would make the optical drive seek back and forth. The end of the file, which players read to get the duration, is synthetic: black and silence with the right timestamps, so the drive is not sent to the end of the disc.
- **DLNA/UPnP, instead of Samba.** `--share dlna` serves the same files over plain HTTP and announces them via SSDP (`src/http_server.py`, `src/dlna.py`), for players that browse a media server rather than opening a share; `--share both` does both. Since the constant bitrate makes a byte offset also a point in time, an HTTP Range request maps 1:1 onto a `VirtualFile.read()` (`src/tree.py`), exactly like a FUSE read: seeking works the same way either way, and FUSE/Samba is not needed at all with `dlna` alone.
- **DVD.** `src/dvd.py` reads the disc through libdvdread (libdvdcss for CSS) and its IFO files: the titles, their cells, audio languages, video standard and aspect. It offers the movie, or the episodes of a series; titles that replay cells or jump back on the disc (fake titles of copy protections) are left out. That choice is `src/title_choice.py` (`TitleChoice`, extended by `dvd.DvdTitleChoice`), written for any kind of disc: it sees titles, never a disc. A title that plays all of another one plus a few seconds (a clip added to each episode) is a variant of it, and is left out. The Blu-ray goes through it too (`sources.PlaylistChoice`), which adds 3D and the region variants that differ in audio languages. Seeking is a binary search over the navigation packs of the cell's VOBUs (~0.5 s each), which hold their exact time: the restart point is known precisely. Damaged spots are skipped, half a second at a time. FFmpeg's own DVD reader only seeks approximately (seconds off, without knowing where it landed). `src/dvd_reader.py` streams the title from there to FFmpeg, which deinterlaces and scales it to square pixels.
- **Drives.** Every few seconds the drive is asked whether a disc is in (no reads). On insertion it is opened as a Blu-ray, or else as a DVD, and its movie added; on eject it is removed.
- **Status file.** The running program keeps `status.json` next to its default log (`~/.local/state/spinema/` on Linux, `%LOCALAPPDATA%\spinema\` on Windows) for the tray companion, which never touches the drive or reads the log (`src/status.py`). Per drive it holds the state (`empty`, `scanning`, `ready`, `error` with its reason and whether another attempt is coming), the disc's name, its TheDiscDB content hash and the lookup outcome (`found`, `not_found`, `failed` when TheDiscDB could not be asked, or `not_run` without `--lookup` or for a single-title disc). The hash is computed on every insert from file sizes alone, with or without `--lookup`; TheDiscDB is still contacted only with `--lookup`. The file is rewritten atomically on every change and every 10 seconds; on exit it says `"running": false`. A file left unchanged for longer belongs to a program that is gone. Readers open, read and close it at once: on Windows a file held open blocks the rename for a moment.
- **Windows.** The same code, with the differences kept in `src/osplatform.py`: drives by letter (`E:`), library file names and folders, default paths. [WinFsp](https://winfsp.dev) plays the part of FUSE through the same `mfusepy.py` adapter, and Windows' own SMB server that of Samba: Spinema, run by the normal user, mounts `Disks` as a folder below `C:\Program Files\Spinema\share`, which the installer shares once as `Spinema` (a mounted drive letter cannot be shared). The 3D audio goes to FFmpeg over the same loopback TCP as on Linux, since Windows has no FIFOs. The installer (`scripts/windows/spinema-installer.nsi`) carries Python, the libraries, FFmpeg and edge264; why each choice: *Windows port* in [RESEARCH.md](RESEARCH.md).
