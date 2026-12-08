🌐 **English** | [Italiano](TRAY.it.md)

# The tray icon

> Current guide to spinema-tray, the optional tray companion (#251), and how to
> contribute a disc to TheDiscDB from it. Installation is covered in
> [INSTALLATION.md](INSTALLATION.md) (Linux) and [WINDOWS.md](WINDOWS.md);
> the options the tray's file can hold are listed in [OPTIONS.md](OPTIONS.md).

spinema-tray is an icon next to the clock: it starts and stops Spinema, shows
what the drive is doing, ejects the disc and opens the disc's page on
[TheDiscDB](https://thediscdb.com). It never touches the drive or the share
itself: it reads a status file that the running Spinema keeps up to date, and
only starts and stops the program. Without it, Spinema works the same from its
own shortcut.

## Starting the tray

**Linux.** After the installation ([`.deb`](INSTALLATION.md) or `install.sh
--tray`), the application menu has a "Spinema tray" entry; the command is
`spinema-tray`. To start it at every logon, copy its launcher into your
autostart folder (opt-in, never done for you):

```bash
cp /usr/local/share/applications/spinema-tray.desktop ~/.config/autostart/
```

GNOME shows application indicators only with the AppIndicator extension
installed (on Debian and Ubuntu: `gnome-shell-extension-appindicator`); KDE
Plasma and most other desktops show it out of the box.

**Windows.** The [installer](WINDOWS.md) adds a "Spinema tray" shortcut to the
Start menu (`pythonw.exe`, so no console window). On its own page the installer
asks whether the tray should start at logon: the box is cleared, and only a
tick creates the shortcut in the Startup folder. Neither the tray page nor any
other page changes anything in a silent install.

## The icon and its states

The icon is the Spinema disc, drawn by the program itself:

| State | Icon |
|---|---|
| Spinema not running | grey disc |
| Running, no disc in the drive | coloured disc |
| Reading a disc | coloured disc, yellow dot |
| Disc ready | coloured disc, green dot |
| Error on a disc | coloured disc, red dot |

The tooltip shows the same line as the menu's headline: "Spinema is not
running", the disc's title, "Reading the disc..." or the error.

## The menu

| Entry | What it does |
|---|---|
| headline | The disc's title, or the state above. Not clickable. |
| Open on TheDiscDB / Contribute this disc to TheDiscDB | Opens the disc's page on TheDiscDB (see below). Only with a disc in the drive. |
| Start Spinema / Stop Spinema | Starts Spinema through the tray, or stops the one the tray started. When Spinema was started by hand, the entry reads "Running (started elsewhere)" and cannot start a second copy. |
| Restart Spinema | Stops and starts again; only for a Spinema the tray started. Useful after a change to the options file. |
| Eject disc | Asks the drive to eject the disc; while Spinema is still reading it, the drive can refuse. |
| Options... | Opens `options.txt` (see below). |
| Show output / Hide output | Opens and closes the log window (see below). |
| Quit | Stops Spinema if the tray owns it, then closes the tray. |

## The options file and the logs

"Options..." opens `options.txt`, next to Spinema's own log (`~/.local/state/spinema/`
on Linux, `%LOCALAPPDATA%\spinema\` on Windows). It holds Spinema options, one
per line, applied when Spinema is (re)started from the tray; `--lookup` is
there by default. A line Spinema refuses keeps it from starting: the reason is
in `spinema-console.log`, in the same folder.

"Show output" opens a small window with Spinema's log, the same files a person
would open by hand. Closing the window only hides it.

## Contributing a disc to TheDiscDB

With a disc in the drive, the menu entry opens
`https://thediscdb.com/search/disc?dischash=<the disc's content hash>` in your
browser:

1. When TheDiscDB knows the disc, this is its page: nothing to do.
2. When it does not, the site offers **"Submit this disc"**. TheDiscDB asks the
   browser to read the disc's folder (Chrome and Edge support this); the scan
   happens entirely on the site's side — the URL Spinema opened carries only
   the content hash, and Spinema itself is not involved from here on.
3. Sign in with a GitHub account, check what the site proposes, submit. The
   disc is reviewed like any TheDiscDB contribution; once accepted, `--lookup`
   and the tray find it on the next insert.

The hash identifies the disc by its contents (the size of its stream files), so
it carries no titles and nothing personal; [OPTIONS.md](OPTIONS.md#online-episode-lookup)
describes how it is computed.
