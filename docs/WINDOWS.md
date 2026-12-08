🌐 **English** | [Italiano](WINDOWS.it.md)

# Spinema on Windows

> User guide, current (Windows installer, in development for v1.8): what the installer changes on the PC to share the discs on your network, how to change it back, updating and uninstalling. Installing and starting Spinema: the [README](../README.md#install-on-windows). The installer's *Network share* page links here.

Back to the [README](../README.md).

## The network share

Other devices on your network (the glasses, a headset, a TV) read the discs from the folder `C:\Program Files\Spinema\share`, shared as `\\<PC name>\Spinema`. Windows decides who may read a shared folder with two settings of the whole PC, both in *Settings → Network and internet → Advanced network settings → Advanced sharing settings*:

- **File and printer sharing**: whether this PC shares folders at all, on each kind of network (private, public).
- **Password protected sharing**: on, a device must log in with an account of this PC; off, anyone on the network reads every folder shared with *Everyone*, without a password (Windows does this with its built-in *Guest* account).

The installer's *Network share* page shows both, then offers three choices.

| Choice | What changes on the PC |
|---|---|
| **Keep this PC's sharing as it is** (default) | Nothing but the new read-only share `Spinema`. The devices read it the way this PC already works: as guests if password protected sharing is off, otherwise logged in with an account of this PC. Possible only with file sharing on for private networks. |
| **Guest access (no password)** | Password protected sharing **off for the whole PC**: the Guest account is turned on, so every folder of this PC shared with *Everyone* becomes readable without a password, not only Spinema's. File sharing turned on for private networks. |
| **Password protected sharing** | Password protected sharing **on for the whole PC** (the Guest account off), and a local user `spinema` with the password you choose, used only from the network: it cannot sign in on this PC. The devices log in as `spinema`. File sharing turned on for private networks. |

In every case the share is read only, and Spinema's media server (DLNA, TCP 8201 and UDP 1900) is allowed through the Windows firewall on private networks only.

## Changing it later

*Spinema - share* in the Start menu opens a PowerShell window as administrator and shows what is set now. Type one of these, in the same window:

```powershell
& "C:\Program Files\Spinema\tools\spinema-share.ps1" follow     # follow the PC's sharing as it is
& "C:\Program Files\Spinema\tools\spinema-share.ps1" guest      # the whole PC to guest access
& "C:\Program Files\Spinema\tools\spinema-share.ps1" password   # the whole PC to password protected sharing
& "C:\Program Files\Spinema\tools\spinema-share.ps1" restore    # the PC's settings back as before Spinema
```

A change closes what devices have open on the share: one in the middle of a movie has to open it again, under the new choice.

## Updating

Stop Spinema first (close its window), then run the installer of the new version: it replaces the program and puts back the firewall rules. Its *Network share* page starts from the choice that matches the PC as it is now. If the devices log in as `spinema`, keep *Change the whole PC to password protected sharing* and type the password again (the same or a new one): *Keep this PC's sharing as it is* would remove the user `spinema`.

## Uninstalling

The uninstaller removes the share, the user `spinema` and the firewall rules. The PC's sharing settings stay as they are: if Spinema had changed them, it lists the changes and asks whether to put them back as they were before Spinema (default: no). A silent uninstall (`/S`) never changes them.

Also left on the PC: WinFsp (other software may use it; remove it from *Settings → Apps* if nothing does), your keys in `%APPDATA%\aacs\` and `%APPDATA%\bdplus\`, and the log in `%LOCALAPPDATA%\spinema\`.
