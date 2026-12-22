🌐 **English** | [Italiano](README.it.md)

# Spinema

Spinema serves the discs in your PC's Blu-ray drive to every screen at home. Put a Blu-ray or a DVD in the drive of a Linux or Windows PC, and its movie appears on your network as an ordinary video file that a TV, tablet, phone, XR glasses or VR headset can play. 3D Blu-rays become side-by-side 3D for XR glasses and VR headsets.

Nothing is ripped or copied: the PC reads, decrypts and decodes the disc while you watch, and serves it over SMB (a network share) or DLNA. Decryption keys are not included: you provide them ([Decryption](#decryption-bring-your-own-keys)).

![The VITURE 3D Player opening the share: one file per audio language, with and without Italian subtitles](docs/screenshots/viture-3d-player.png)

## What it does

- **Insert the disc, the movie appears.** About 15 seconds after the tray closes, the file shows up in the share, named after the disc; eject the disc and it goes away.
- **3D Blu-rays, 2D Blu-rays and DVDs**, each kind in its own folder: `Blu-ray 3D/`, `Blu-ray/`, `DVD/`. ISO files, BDMV or VIDEO_TS folders and MKV rips work too.
- **Players see a normal file.** No app to install on the device: its own player opens the file from the network share, or browses Spinema as a DLNA media server ([`--share dlna`](docs/OPTIONS.md#dlnaupnp-instead-of-samba)). Several devices can watch at once.
- **Seeking works.** A jump in the player restarts reading the disc from that point, in a few seconds (the optical drive has to move).
- **Your languages.** One file per audio language, plus versions with subtitles drawn into the picture.
- **TV series.** A Blu-ray with several episodes gets one file per episode, `S01E05 - Show.ts` ([details](docs/OPTIONS.md#tv-series)); `--lookup` names them with their real titles from [TheDiscDB](https://thediscdb.com) ([details](docs/OPTIONS.md#online-episode-lookup)).
- **Nothing is written to disk.** The file shows a size of ~22 GB but takes no space: every piece is produced when the player reads it.

**Why 3D needs this.** A 3D Blu-ray stores its 3D as MVC: a 2D picture for the left eye plus the differences for the right one. XR glasses and 3D players want side-by-side (SBS) video, and practically nothing outside a Blu-ray player decodes MVC: FFmpeg drops the second view and gives 2D. The usual answer is to rip and convert every movie. Spinema decodes the MVC with [edge264-mvc](https://github.com/jens-duttke/edge264-mvc) while you watch and serves full side-by-side 3D (3840×1080). How it works: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Platforms

| Platform | How to install | Status |
|---|---|---|
| Debian or Ubuntu, amd64 | [Release package (`.deb`)](#install-on-debian-or-ubuntu) | Tested on Debian testing with real discs (script install); the `.deb` installed by CI in clean Debian 13 and Ubuntu 24.04 containers |
| Other Linux distributions | [Docker](docs/INSTALLATION.md#docker) | Tested on Debian testing with real discs |
| Windows 11, 64-bit | [Installer](#install-on-windows) | In development for v1.8. Tested only in a Windows 11 virtual machine, with a real drive: a 2D Blu-ray (BD+) and a DVD |
| macOS 14 or later | [Script from a clone](#install-on-macos) | In development. Tested only in a macOS 14 virtual machine (Intel), without a drive: never on a real Mac ([#308](https://github.com/suppressio/spinema/issues/308)) |

A personal project, made in spare time. Devices, players and discs tried so far: [docs/TESTED.md](docs/TESTED.md).

## Requirements

**To use it:**
- **A Blu-ray drive** in the PC, internal or USB, to play discs. It reads DVDs too. ISO files, BDMV folders and MKV rips play without one.
- **A PC** on one of the [platforms](#platforms) above, on the same network as the device you watch on. Decoding is CPU work: a recent multi-core desktop CPU is plenty (on the test PC, 3D decoding runs at ~9× real time). Low-power CPUs have not been tested.
- **About 0.5 GB of free RAM** while a movie plays.
- **A device with a player** that opens videos from a network share (SMB), or browses a DLNA/UPnP media server.
- **A network fast enough**: 15 Mbit/s for 2D, 24 Mbit/s for 3D, less with the `Light/` copies. On Wi-Fi, 5 GHz is recommended ([Network and quality](docs/OPTIONS.md#network-and-quality)).
- **Your own keys** for commercial discs: see [Decryption](#decryption-bring-your-own-keys).

**For 3D:** a player that shows side-by-side 3D, such as XR glasses or a VR headset ([tested ones](docs/TESTED.md)).

**Optional:** a GPU to encode the video, which leaves the CPU to decoding. Without one, the CPU encodes with x264 (still ~6× real time on the test PC).

| GPU | Linux | Windows |
|---|---|---|
| NVIDIA (NVENC) | Tested | Not tried yet |
| Intel (VAAPI) | Tested on an Intel UHD Graphics 600 | Not available |

## Decryption: bring your own keys

Commercial Blu-rays are encrypted with AACS, and some also with BD+; DVDs with CSS. Spinema **does not provide or download any key**: it uses what you put on the PC. Unencrypted ISO files and BDMV folders need nothing.

| What | Needed for | Linux | Docker | Windows | macOS |
|---|---|---|---|---|---|
| `KEYDB.cfg`, an AACS key database for libaacs | Blu-rays | `~/.config/aacs/KEYDB.cfg` | the folder set as `AACS_DIR` | `%APPDATA%\aacs\KEYDB.cfg` | `~/Library/Preferences/aacs/KEYDB.cfg` |
| `vm0/` and `convtab/` for libbdplus | BD+ Blu-rays | `~/.config/bdplus/` | the folder set as `BDPLUS_DIR` | `%APPDATA%\bdplus\` | `~/Library/Preferences/bdplus/` |
| libdvdcss | encrypted DVDs | `sudo apt install libdvd-pkg && sudo dpkg-reconfigure libdvd-pkg` (Debian: `contrib` section) | not in the image; `docker-compose.yml` has a commented line to use the host's | *Spinema - get libdvdcss* in the Start menu | installed by the script (Homebrew) |
| MakeMKV, optional | Blu-rays that libaacs cannot open; BD+ Blu-rays from MakeMKV 2.1.0 | installed and activated | not in the image | installed in its default folder and activated | not tried |

- **libaacs** is tried first; **MakeMKV** only for a disc libaacs cannot decrypt, or a BD+ disc without its libbdplus table (below). After installing MakeMKV, open it once and either start its 30-day evaluation or enter a registration key (*Help → Register*; the free beta key is on the [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?t=1053)): until then it decrypts nothing.
- **BD+ discs** (a minority, released up to about 2017) are decrypted by libaacs with libbdplus, or by **MakeMKV 2.1.0 or newer**: older MakeMKV versions open them, but the picture breaks up after every jump in the movie, and the program cannot tell the versions apart. `vm0/` is libbdplus's configuration, `convtab/` the precomputed conversion tables of the discs; a community archive covers practically every BD+ disc. Where to find them: the [ArchWiki Blu-ray page](https://wiki.archlinux.org/title/Blu-ray) and the thread it links ([archived copy](https://web.archive.org/web/20260910011411/https://forum.doom9.org/showthread.php?t=176924)). A BD+ disc without its table goes to MakeMKV when it is installed, and is skipped otherwise, and the log says so.

> ⚖️ In many countries (Italy and most of the EU included) circumventing copy protection is not allowed, not even for a private copy. Check the law where you live.

## Install on Debian or Ubuntu

1. Download the `.deb` from [Releases](https://github.com/suppressio/spinema/releases) and install it. apt installs what the program needs (FFmpeg, libbluray, libaacs, libdvdread, Samba...); edge264 is inside the package. If libdvdcss is missing, the install says how to get it.
   ```console
   sudo apt install ./spinema_<version>_amd64.deb
   ```
2. Add your user to the `spinema` group, so you can read the mounted files, then log out and back in:
   ```console
   sudo adduser "$USER" spinema
   ```
3. Check that your user can read the drive: `ls -l /dev/sr0` shows the group that owns it, usually `cdrom`, and `groups` must list it (desktop users usually have it already).
4. Put your keys in place ([Decryption](#decryption-bring-your-own-keys)).
5. If `ufw` is active, let the share through, for example from `192.168.1.0/24`:
   ```console
   sudo ufw allow from 192.168.1.0/24 to any port 445 proto tcp
   ```
6. Start it, with the languages you want:
   ```console
   spinema --audio-lang ita,eng --subs ita,eng
   ```
   It works when the log shows one `watching /dev/sr0: insert a disc` line per drive and `mounted on /srv/spinema/Disks`. Stop it with `Ctrl+C`.

The share opens to guests, without a password; to require one: [Share access](docs/OPTIONS.md#share-access-guest-or-password). Other ways to install on Linux (a script from a clone, Docker) and the DLNA ports for the firewall: [docs/INSTALLATION.md](docs/INSTALLATION.md).

## Install on Windows

1. Download `spinema-installer.exe` from [Releases](https://github.com/suppressio/spinema/releases) (from v1.8) and run it. It is not signed, so Windows may warn before running it; it asks for administrator rights.
2. On the *Network share* page, choose how other devices reach the share. Every choice exposes the PC on your network in some way, and two of them change the sharing of the whole PC: read [docs/WINDOWS.md](docs/WINDOWS.md) before choosing.
3. On the last page, tick *Download libdvdcss now* if you want to play encrypted DVDs (you can do it later from the Start menu: *Spinema - get libdvdcss*).
4. Put your keys in `%APPDATA%\aacs\` and `%APPDATA%\bdplus\` ([Decryption](#decryption-bring-your-own-keys)).
5. Start **Spinema** from the Start menu. A console window opens: it works when the log shows one `watching <drive>: insert a disc` line per drive and `mounted on C:\Program Files\Spinema\share\Disks`. Close the window, or press `Ctrl+C`, to stop it.

The installer also installs [WinFsp](https://winfsp.dev) when it is missing, and lets Spinema's DLNA server through the Windows firewall on private networks. To start with options, use a console (Command Prompt):
```bat
"C:\Program Files\Spinema\spinema.cmd" --audio-lang ita,eng --subs ita,eng
```

## Install on macOS

Not yet tried on a real Mac, with a drive: [#308](https://github.com/suppressio/spinema/issues/308). You need [Homebrew](https://brew.sh) and Apple's Command Line Tools (`xcode-select --install`).

1. Clone the repository and run the script as your normal user (no `sudo`): it installs FFmpeg, Python 3.12, libbluray, libaacs, libbdplus, libdvdread, libdvdcss and macFUSE with Homebrew, builds the edge264 decoder, and puts the program in `~/.local/opt/spinema` and the `spinema` command in `~/.local/bin`.
   ```console
   git clone https://github.com/suppressio/spinema.git
   cd spinema
   scripts/install-macos.sh
   ```
2. Allow macFUSE's system extension in *System Settings → Privacy & Security*. On Apple Silicon, kernel extensions must first be enabled from Recovery (*Startup Security Utility*), then the Mac restarted. Not needed with `--share dlna`.
3. Share the folder `~/Spinema` with *System Settings → General → Sharing → File Sharing*, read-only for *Everyone* (or for one of your users, to require a password). Spinema mounts `Disks` inside it.
4. Put your keys in `~/Library/Preferences/aacs/` and `~/Library/Preferences/bdplus/` ([Decryption](#decryption-bring-your-own-keys)).
5. Start it, with the languages you want:
   ```console
   spinema --audio-lang ita,eng --subs ita,eng
   ```
   It works when the log shows one `watching` line per drive and `mounted on /Users/<you>/Spinema/Disks`. Stop it with `Ctrl+C`.

The script ends with these steps and, if `~/.local/bin` is not in your `PATH`, the line to add to `~/.zshrc`. The video is encoded with x264; `--encoder videotoolbox` uses the Mac's encoder instead, untested ([docs/OPTIONS.md](docs/OPTIONS.md)).

## Watch a disc

1. Insert the disc and wait about 15 seconds. The log lists the files it adds, for example `+ Blu-ray 3D/ITA - Tron - Legacy 3D - 3D SBS.ts`.
2. On the TV, glasses or headset, open the PC's network share, **Spinema**. Many players find it under "local network"; otherwise add the PC's IP address (`hostname -I` on Linux, `ipconfig` on Windows). On Linux, log in as a guest, or as `spinema` with the password if you chose one; on Windows it depends on the PC's sharing ([docs/WINDOWS.md](docs/WINDOWS.md)).
3. Open the **Disks** folder (if it looks empty, go back and in again). There is one file per audio language, plus versions with subtitles (`ITAsubENG - ...`: Italian audio, English subtitles). `Light/` has the same movies at a lower bitrate, for weak Wi-Fi.
   ```
   Disks/
   ├── Blu-ray 3D/
   │   ├── ITA - Tron - Legacy 3D - 3D SBS.ts
   │   ├── ITAsubENG - Tron - Legacy 3D - 3D SBS.ts
   │   ├── ENG - Tron - Legacy 3D - 3D SBS.ts
   │   └── Light/ ...
   ├── Blu-ray/
   │   ├── ITA - Ready Player One.ts
   │   └── Light/ ...
   └── DVD/
       ├── ITA - Back To The Future.ts
       └── Light/ ...
   ```
4. Open a file. 3D files are full side by side, a whole 1920×1080 picture per eye: if the player does not switch to 3D by itself, choose its side-by-side (SBS) 3D mode.

The first opening and every jump take a few seconds: the drive is moving to the new point. Step by step for the VITURE 3D Player, the PICO 4's own player and VLC: [docs/TESTED.md](docs/TESTED.md). Players that browse a media server instead of opening a share: [DLNA/UPnP](docs/OPTIONS.md#dlnaupnp-instead-of-samba).

## Languages, subtitles, quality

The defaults offer every language on the disc. Most people want only their own: `--audio-lang ita,eng --subs ita,eng`, as in the install steps (Docker: `AUDIO_LANG` and `SUBS` in `.env`). Without a drive named, Spinema watches every optical drive it finds. Every other option, and ISO files, BDMV or VIDEO_TS folders and MKV rips instead of a drive: [docs/OPTIONS.md](docs/OPTIONS.md).

## Update and uninstall

- **Debian or Ubuntu package**: install the new `.deb` the same way (`sudo apt install ./spinema_<version>_amd64.deb`); `sudo apt remove spinema` uninstalls it.
- **Windows**: [docs/WINDOWS.md](docs/WINDOWS.md#updating).
- **macOS**: `git pull` in the clone, then `scripts/install-macos.sh` again. To uninstall, delete `~/.local/opt/spinema` and `~/.local/bin/spinema`.
- **Script install and Docker**, and updating from older versions (the share moved to `\\PC\Spinema\Disks`; the project was called `bluray3d-xr`): [docs/INSTALLATION.md](docs/INSTALLATION.md#updating).

`spinema --version` (on Windows, `spinema.cmd --version`) says which version you have.

## Troubleshooting

Something does not work? See [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md), which also says how to report a problem.

The tray icon (start and stop, eject, TheDiscDB): [docs/TRAY.md](docs/TRAY.md).

## Limits

- The last ~2.7 seconds of every movie (after the end credits) are black: the tail of the file is synthetic.
- Tested on a handful of discs ([docs/TESTED.md](docs/TESTED.md#discs)); one BD+ disc. NTSC DVDs are untested.
- Subtitles are drawn into the picture (one version per language), not selectable in the player; the 3D depth of subtitles is fixed. Audio is converted to AAC stereo.
- On Windows, no 3D disc has been played yet, and no real PC has been tried, only a virtual machine.

## Development

How the program reads, decodes and serves a disc: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Running it from a clone, the code, the tests and the logs: [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md). How it was built: [docs/HISTORY.md](docs/HISTORY.md).

## License

[MIT](LICENSE). It covers this project's code only: edge264, libbluray, libaacs, FFmpeg, Samba and the other tools it uses keep their own licenses. On Linux they are installed from their sources (edge264 is built into the `.deb`). The Windows installer ships edge264, libbluray, libaacs, libbdplus, libdvdread, FFmpeg, Python and WinFsp, and the libraries these need, with their licenses in `C:\Program Files\Spinema\licenses\` (WinFsp's comes with its own installer); libdvdcss and the keys are never shipped.

## Credits and references

- [edge264-mvc](https://github.com/jens-duttke/edge264-mvc) (BSD), fork of [edge264](https://github.com/tvlabs/edge264): the MVC decoder that makes all this possible;
- [libbluray / libaacs / libbdplus](https://www.videolan.org/developers/libbluray.html), [libdvdread](https://www.videolan.org/developers/libdvdnav.html), [libdvdcss](https://www.videolan.org/developers/libdvdcss.html), [FFmpeg](https://ffmpeg.org/), [Samba](https://www.samba.org/), [libfuse](https://github.com/libfuse/libfuse), [MakeMKV](https://www.makemkv.com/);
- on Windows: [Python](https://www.python.org/), [WinFsp](https://winfsp.dev), the [MSYS2](https://www.msys2.org/) builds of libbluray, libaacs, libbdplus and libdvdcss, and [BtbN's FFmpeg builds](https://github.com/BtbN/FFmpeg-Builds);
- [TheDiscDB](https://thediscdb.com): the community database of disc contents behind `--lookup`;
- [Play 3D Blu-ray in SBS directly from the disc…](https://cybereality.com/play-3d-blu-ray-in-sbs-directly-from-the-disc-for-playback-on-3d-monitors-xr-glasses-and-vr-headsets-using-free-and-open-source-tools/) (cybereality): a Windows approach (LAV Filters + madVR).
