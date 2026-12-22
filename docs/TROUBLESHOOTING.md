🌐 **English** | [Italiano](TROUBLESHOOTING.it.md)

# Troubleshooting

> User guide, current: known problems with their fix, and how to report a new one. First the problems of every platform, then those of Linux and of Windows.

Back to the [README](../README.md).

## The program's logs

- **The program's log**: `~/.local/state/spinema/spinema.log` on Linux, `%LOCALAPPDATA%\spinema\spinema.log` on Windows, `docker compose logs` with Docker.
- **The pipeline log** (decoding and encoding): `/tmp/bd3d-pipeline.log` on Linux, `%TEMP%\bd3d-pipeline.log` on Windows; with Docker it stays inside the container: `docker exec spinema cat /tmp/bd3d-pipeline.log`.

## Every platform

- **The movie does not appear, the log says `cannot decrypt`**: no working key for that disc. Update your `KEYDB.cfg`, or install MakeMKV (not with Docker) and open it once to start its evaluation or enter a key: installed but never activated it decrypts nothing, and a disc libaacs cannot open can then stay stuck for minutes ([Decryption](../README.md#decryption-bring-your-own-keys)).
- **A Blu-ray does not appear, the log says `BD+ disc: not decrypted`**: the disc has BD+ copy protection and libbdplus could not start, because its configuration `vm0/` is missing ([Decryption](../README.md#decryption-bring-your-own-keys) says where it goes), and MakeMKV is not installed or could not open it either. Add `vm0/` and the disc's table, or install MakeMKV 2.1.0 or newer.
- **A Blu-ray does not appear, the log says `BD+ disc: no conversion table`**: libbdplus starts, but `convtab/` has no table for this disc. Without it libbdplus would run the disc's BD+ program itself, which fails on newer discs and breaks up the picture, so the program goes on to MakeMKV, and skips the disc when MakeMKV is not installed. Add the archive updates that include your disc, or install MakeMKV 2.1.0 or newer. When the message adds `MakeMKV (libmmbd) could not open it either`, MakeMKV is installed but did not decrypt the disc: open it once and check that it is activated (see [Decryption](../README.md#decryption-bring-your-own-keys)).
- **A DVD does not appear, the log says `encrypted (CSS) and libdvdcss is missing` or `cannot open the DVD: libdvdcss is missing`**: install libdvdcss ([Decryption](../README.md#decryption-bring-your-own-keys); on Windows, *Spinema - get libdvdcss* in the Start menu).
- **The picture freezes for about 20 seconds after closing the program while watching**: the player waits before giving up on the file that disappeared (the program itself stops in a second). Stop the video on the device first, then the program.
- **Playback pauses every few seconds**: the log says whether the network is too slow for the file (then open it from `Light/`) or the disc cannot keep up (a scratch or a fingerprint: clean it); more in [Network and quality](OPTIONS.md#network-and-quality).
- **The picture stutters**: check the Wi-Fi first (5 GHz, close to the router). Then the pipeline log.
- **A new file in the movies folder does not appear**: folders are scanned at startup. Restart the program or the container (drives are watched continuously).
- **After a jump a loading animation plays for a few seconds, and the movie starts a little after the point you chose**: the drive is moving to the new point. [OPTIONS.md](OPTIONS.md#loading-animation-after-a-jump-or-at-the-start) explains why, and how to turn it off.

## Linux

- **Nothing happens when inserting the disc**: check that the drive is the one you named (`lsblk -d -o NAME,MODEL | grep sr`), that your user can read it (`ls -l /dev/sr0`, `cdrom` group), and with Docker that the device is passed to the container.
- **The device does not see the share**: check that the PC and the device are on the same network, and the firewall ([ports](INSTALLATION.md#firewall-ports)). From another Linux PC: `smbclient -N -L //<pc-ip>` lists the shares.
- **The share asks for a password, or refuses it**: `sudo spinema-share status` says how it is opened. With `password`, log in as `spinema` (not your own user); `sudo spinema-share password` sets a new password, `sudo spinema-share guest` removes it ([OPTIONS](OPTIONS.md#share-access-guest-or-password)).
- **A BD+ movie plays but breaks up after a jump**: it is decrypted by a MakeMKV older than 2.1.0, whose BD+ fixes go wrong after a seek (the log says `decrypted with MakeMKV (libmmbd)`; `libbdplus.so.0` may also be a link to MakeMKV's `libmmbd`, an old MakeMKV recipe). The program cannot tell the MakeMKV versions apart; update MakeMKV to 2.1.0 or newer.

## Windows

- **Nothing happens when inserting the disc**: the log lists one `watching <drive>: insert a disc` line per drive found at startup; check that your drive's letter is among them.
- **The device does not see the share**: check that the PC and the device are on the same network, and that the network is set as *Private* (*Settings → Network and internet*, the network's properties): the file sharing the installer turns on, and Spinema's DLNA rules, are for private networks only. *Spinema - share* in the Start menu says whether file sharing is on and how the share is opened ([WINDOWS.md](WINDOWS.md)).
- **DLNA players do not find Spinema**: the DLNA server runs only with `--share dlna` or `--share both` (*Spinema* in the Start menu starts the SMB share only). If it runs, an earlier Windows Firewall prompt for Python, cancelled or never answered, may have left *Block* rules named *Python*, which win over Spinema's rules. Delete them in *Windows Defender Firewall with Advanced Security → Inbound Rules*.

## Reporting a problem

[Open an issue](https://github.com/suppressio/spinema/issues/new/choose) with the **Something does not work** form. It asks for the version (`spinema --version`, on Windows `spinema.cmd --version`), the disc, the player and the program's log around the problem ([where it is](#the-programs-logs)). If you can make it happen again, run the program with `--debug`. Never paste keys.
