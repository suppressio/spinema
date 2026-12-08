🌐 **English** | [Italiano](INSTALLATION.it.md)

# Installing, updating and uninstalling

> User guide, current: the ways to install Spinema on Linux beyond the release package, the firewall ports, and how to update and uninstall with each method. The shortest paths, the `.deb` and the Windows installer, are in the [README](../README.md#install-on-debian-or-ubuntu); Windows updating and uninstalling are in [WINDOWS.md](WINDOWS.md).

Back to the [README](../README.md).

## Which method

| Method | For | What it sets up |
|---|---|---|
| [Release package](../README.md#install-on-debian-or-ubuntu) | Debian or Ubuntu, amd64 | The program in `/opt/spinema`, the `spinema` command, the Samba share `[Spinema]` |
| [Script from a clone](#script-from-a-clone) | Debian or Ubuntu; following the development version | The same, built from the clone (edge264 compiled on your PC) |
| [Docker](#docker) | Any Linux distribution, or to leave the system untouched | Samba, FUSE and the libraries inside a container |
| [Windows installer](../README.md#install-on-windows) | Windows 11, 64-bit | See [WINDOWS.md](WINDOWS.md) |

## Script from a clone

For Debian or Ubuntu. [`scripts/install.sh`](../scripts/install.sh), run as your normal user, installs the packages, compiles edge264, installs the `spinema` command and adds the read-only share `[Spinema]` to Samba.

1. Get the project and run the script:
   ```console
   git clone https://github.com/suppressio/spinema.git
   cd spinema
   ./scripts/install.sh
   ```
2. Follow steps 3 to 6 of the [release package](../README.md#install-on-debian-or-ubuntu): the drive, the keys, the firewall, the first start. Step 2 does not apply: the `spinema` group comes with the package only.

Options of the script:
- `--share samba` (default): system `fuse3` for the vendored `mfusepy.py` adapter, and Samba for the network share.
- `--share dlna`: no Samba and no FUSE; a [DLNA/UPnP](OPTIONS.md#dlnaupnp-instead-of-samba) server instead.
- `--share both`: both. Running the script again with `both` after a `dlna` install adds what it had skipped.
- `--share-access password`: the share asks for a password instead of opening to guests ([Share access](OPTIONS.md#share-access-guest-or-password)).

## Docker

For any Linux distribution, or to leave the system untouched: Samba, FUSE and the libraries live in the container. MakeMKV is not in the image: libaacs with your `KEYDB.cfg` only.

1. Get the project and create your settings:
   ```console
   git clone https://github.com/suppressio/spinema.git
   cd spinema
   cp .env.example .env
   ```
2. Edit `.env`:
   - `DRIVE=/dev/sr0` to watch the Blu-ray drive; in `docker-compose.yml`, also uncomment the `- /dev/sr0` line under `devices`;
   - `AACS_DIR`: the folder containing your `KEYDB.cfg`;
   - `BDPLUS_DIR`: the folder with `vm0/` and `convtab/` for BD+ discs ([Decryption](../README.md#decryption-bring-your-own-keys); leave it as it is if you have none);
   - `MOVIES_DIR`: a folder with ISO files, BDMV folders or MKV rips (it can be empty if you only use the drive);
   - `AUDIO_LANG` and `SUBS`: the audio and subtitle languages you want, for example `ita,eng` (the rest: [OPTIONS.md](OPTIONS.md)).
3. Build and start. The first build takes a few minutes: it compiles edge264 for your CPU.
   ```console
   docker compose up -d --build
   ```
4. Insert a disc and check the log:
   ```console
   docker compose logs -f
   ```
   It works when the log shows the disc and its files:
   ```
   watching /dev/sr0: insert a disc
   /dev/sr0: disc inserted, opening it
   + Blu-ray 3D/ITA - Tron - Legacy 3D - 3D SBS.ts  (125 min, 24.0 Mbit/s, audio 0x1102 ita dts)
   ```

Stop it with `docker compose down`.

**Port 445 already in use.** If the PC already runs Samba, the container cannot take port 445, and players on phones and glasses usually speak only to port 445. Stop the host's Samba while you watch (`sudo systemctl stop smbd`), or install the release package, which adds a share to your existing Samba.

### NVIDIA GPU in Docker

Install the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html), then start with both compose files:
```console
docker compose -f docker-compose.yml -f docker-compose.nvidia.yml up -d --build
```
It works when the log says `video encoder: nvenc`. Tried with a 2D and a 3D Blu-ray (RTX 3070 Ti): 10 minutes of continuous playback each.

### Intel GPU (VAAPI) in Docker

Set `RENDER_GID` in `.env` to the host's `render` group (`getent group render | cut -d: -f3`), then start with both compose files:
```console
docker compose -f docker-compose.yml -f docker-compose.vaapi.yml up -d --build
```
It works when the log says `video encoder: vaapi (/dev/dri/renderD...)`. With both an Intel and an NVIDIA GPU, NVENC is preferred; force VAAPI with `ENCODER=vaapi`. VAAPI works with the native install ([TESTED.md](TESTED.md#intel-gpu-vaapi)); **the Docker image has not been tried with it**.

## Firewall ports

On Linux, open only what you use, to your local network (for example `192.168.1.0/24`):

| What | Port | ufw |
|---|---|---|
| The SMB share (default) | 445/TCP | `sudo ufw allow from 192.168.1.0/24 to any port 445 proto tcp` |
| The DLNA server (`--share dlna` or `both`) | 8201/TCP (`--http-port`) | `sudo ufw allow from 192.168.1.0/24 to any port 8201 proto tcp` |
| DLNA discovery (SSDP) | 1900/UDP | `sudo ufw allow from 192.168.1.0/24 to any port 1900 proto udp` |

The DLNA rules follow the ports Spinema uses; they have not been tried with ufw. On Windows the installer adds the DLNA rules itself ([WINDOWS.md](WINDOWS.md)).

## Updating

New versions are on [Releases](https://github.com/suppressio/spinema/releases); `spinema --version` says which one you have. Stop the program before updating, then start it again.

- **Release package**: download the new `.deb` and install it with `sudo apt install ./spinema_<version>_amd64.deb`.
- **Script from a clone**: `./scripts/update.sh` in the project folder. It downloads the latest version and copies the program to `/opt/spinema`; it runs the whole `install.sh` again only when needed (edge264 changed, nothing is installed, or the Samba share is still on `/srv/bd3d`). It ends with "Updated from vX to vY" and the list of changes.
- **Docker**: `git pull && docker compose up -d --build`.
- **Windows**: [WINDOWS.md](WINDOWS.md#updating).

### From v1.6.0 or earlier: the share moved

The share is now `\\PC\Spinema\Disks` (it was `\\PC\Disks`): point your player there once you update. `update.sh`, the `.deb` and the Docker image move the Samba share and the mount point for you, dropping the old `/srv/bd3d`.

- With the script install, run `./scripts/update.sh` **twice**: the first run is still the old script, which only updates the program (`spinema` then stops with "cannot create the mount point /srv/spinema/Disks"); the second moves the share. From then on `update.sh` runs its own new version by itself.
- If you start `spinema` with `--mount /srv/bd3d` (in a script or a unit), drop that option: the default `/srv/spinema/Disks` is the folder the share now shows.

### From `bluray3d-xr`

Spinema is the new name of the project: the command, the package and `/opt/bluray3d-xr` were called `bluray3d-xr`. Stop the program before updating.

- **Release package**: the new `.deb` replaces the old package and keeps its group.
- **Script install**: run `./scripts/update.sh` twice. The first run is still the old script, which updates in place; the second moves the install and its Samba share over.
- **Docker**: the image is rebuilt under the new name. If you cloned again, first run `docker compose down` in the old folder; `docker image rm bluray3d-xr:local` frees the old image.

Then start the new `spinema` command. Scripts, units or aliases that call `bluray3d-xr` must be changed to `spinema`. Old logs stay in `~/.local/state/bluray3d-xr/`. DLNA players list Spinema as a new server; the old entry is dead.

## Uninstalling

- **Release package**: `sudo apt remove spinema` removes the share and `/srv/spinema`; `sudo apt purge spinema` also removes the `spinema` group. The `user_allow_other` line stays in `/etc/fuse.conf`.
- **Script from a clone**: `./scripts/uninstall.sh`. It unmounts `/srv/spinema/Disks` and removes it with `/srv/spinema`, removes the `[Spinema]` share from `smb.conf` (only the block it added: your own shares stay), `/opt/spinema` and the `spinema` command; if `/opt/spinema` came from the `.deb`, it leaves it to `sudo apt remove spinema`. The apt packages (FFmpeg, Samba, libbluray...) and the `user_allow_other` line in `/etc/fuse.conf` stay, since other software may use them: remove them with apt if nothing needs them. Then delete the project folder.
- **Docker**: `docker compose down --rmi all` stops the container and deletes its image. Then delete the project folder.
- **Windows**: [WINDOWS.md](WINDOWS.md#uninstalling).
