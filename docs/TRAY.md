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
| Options changed, Spinema not restarted yet | a tall orange "!" on the left, over any of the above |

The tooltip shows the same line as the menu's headline: "Spinema is not
running", the disc's title, "Reading the disc..." or the error.

## The menu

| Entry | What it does |
|---|---|
| headline | The disc's title, or the state above. Not clickable. |
| Open on TheDiscDB / Contribute this disc to TheDiscDB | Opens the disc's page on TheDiscDB (see below). Only with a disc in the drive. |
| Start Spinema / Stop Spinema | Starts Spinema through the tray, or stops the one the tray started. When Spinema was started by hand, the entry reads "Running (started elsewhere)" and cannot start a second copy. |
| Restart Spinema | Stops and starts again; only for a Spinema the tray started. After a change to the options it reads "! Restart (needed for the new options)". |
| Eject disc | Asks the drive to eject the disc; while Spinema is still reading it, the drive can refuse. |
| Options | A submenu that sets the most used options (see below). |
| Show output / Hide output | Opens and closes the log window (see below). |
| Quit | Stops Spinema if the tray owns it, then closes the tray. |

After "Stop Spinema", if the program does not close because the drive is stuck
on a read, the headline and the tooltip read "Spinema is not closing: the
drive is stuck on a read" until the program exits. "Stop Spinema" stays
clickable to try again. The same warning is written to Spinema's own log, so it
is in the log window ("Show output") too.

## The Options menu

The Options submenu sets the most used Spinema options. Its entries and
`options.txt` are the same thing: a choice in the menu rewrites that option's
line in the file, and a line written by hand shows in the menu within a couple
of seconds.

| Entry | Option ([OPTIONS.md](OPTIONS.md)) |
|---|---|
| Samba share, DLNA share | `--share`; one of the two always stays on |
| TheDiscDB lookup | `--lookup` |
| Languages per file: One per file / All in one file / Both | `--audio-files` |
| Audio languages | `--audio-lang` |
| Subtitles | `--subs` |
| Light copies, Heavy copies | `--light` / `--no-light`, `--heavy` |
| Advanced options... | opens the advanced options window (below) |

The language lists are short on purpose: "All" (and "None" for subtitles), the
system's language, English, the languages already chosen, and every language of
every disc Spinema has opened, including the ones not offered now. The tray
keeps them in `seen-languages.json`, next to the status file, so a language
seen once stays in the menu. The languages of the disc in the drive carry a
disc mark (◉), so among many you see which ones this disc has. On a disc with
region variants, the languages of every variant are listed. Ticking a language
plays the variant that has it. To get a language of a new disc, insert it,
open the menu and tick it.

A changed option applies when Spinema restarts: the icon shows the orange "!"
and the restart entry says so until then. With Spinema stopped there is nothing
to restart: the next start reads the file.

## The options file and the logs

"Advanced options..." opens a window with the options that do not fit the menu:
encoder (`--encoder`), 3D subtitle depth (`--sub-depth`), loading animations
(`--loader`, `--loader-3d`), DLNA/HTTP port (`--http-port`), disks folder
(`--mount`), logs (`--log`, `--log-file`, `--debug`). What each one does is in
[OPTIONS.md](OPTIONS.md).

A wrong value is reported at the bottom of the window, with the name of its
field, and nothing can be saved until it is corrected.

The menu and the window write the same file, `options.txt`, in the user's
settings folder (`~/.config/spinema/` on Linux, `%APPDATA%\spinema\` on
Windows): one option per line. Only the lines of the options you change are
rewritten; comments (`#`) and the other options stay as they are. An option set
back to its default is removed, together with a comment on its line. `--lookup`
is there by default.

The file can also be edited by hand. A line Spinema refuses keeps it from
starting: the reason is in `spinema-console.log`, next to Spinema's own log
(`~/.local/state/spinema/` on Linux, `%LOCALAPPDATA%\spinema\` on Windows). If
it is about one of the window's options, it can be corrected there too.

"Show output" opens a small dark window with Spinema's log, the same files a
person would open by hand. Closing the window only hides it.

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
