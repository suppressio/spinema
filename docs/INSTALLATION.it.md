🌐 [English](INSTALLATION.md) | **Italiano**

# Installare, aggiornare e disinstallare

> Guida per l'utente, aggiornata: i modi di installare Spinema su Linux oltre al pacchetto della release, le porte del firewall, e come aggiornare e disinstallare con ciascun metodo. Le strade più brevi, il `.deb` e l'installer Windows, sono nel [README](../README.it.md#installare-su-debian-o-ubuntu); aggiornare e disinstallare su Windows sono in [WINDOWS.it.md](WINDOWS.it.md).

Torna al [README](../README.it.md).

## Quale metodo

| Metodo | Per | Cosa installa |
|---|---|---|
| [Pacchetto della release](../README.it.md#installare-su-debian-o-ubuntu) | Debian o Ubuntu, amd64 | Il programma in `/opt/spinema`, il comando `spinema`, la condivisione Samba `[Spinema]` |
| [Script da una copia del progetto](#script-da-una-copia-del-progetto) | Debian o Ubuntu; per seguire la versione in sviluppo | Lo stesso, costruito dalla copia (edge264 compilato sul tuo PC) |
| [Docker](#docker) | Qualunque distribuzione Linux, o per non toccare il sistema | Samba, FUSE e le librerie dentro un container |
| [Installer Windows](../README.it.md#installare-su-windows) | Windows 11, 64 bit | Vedi [WINDOWS.it.md](WINDOWS.it.md) |

## Script da una copia del progetto

Per Debian o Ubuntu. [`scripts/install.sh`](../scripts/install.sh), lanciato con il tuo utente normale, installa i pacchetti, compila edge264, installa il comando `spinema` e aggiunge a Samba la condivisione in sola lettura `[Spinema]`.

1. Scarica il progetto e lancia lo script:
   ```console
   git clone https://github.com/suppressio/spinema.git
   cd spinema
   ./scripts/install.sh
   ```
2. Segui i passi da 3 a 6 del [pacchetto della release](../README.it.md#installare-su-debian-o-ubuntu): il lettore, le chiavi, il firewall, il primo avvio. Il passo 2 non vale: il gruppo `spinema` arriva solo con il pacchetto.

Opzioni dello script:
- `--share samba` (predefinito): `fuse3` di sistema per l'adapter vendored `mfusepy.py`, e Samba per la cartella di rete.
- `--share dlna`: niente Samba e niente FUSE; al loro posto un server [DLNA/UPnP](OPTIONS.it.md#dlnaupnp-invece-di-samba).
- `--share both`: entrambi. Rilanciando lo script con `both` dopo un'installazione `dlna` si aggiunge quello che era stato saltato.
- `--share-access password`: la cartella chiede una password invece di aprirsi agli ospiti ([Accesso alla condivisione](OPTIONS.it.md#accesso-alla-condivisione-ospite-o-password)).

## Docker

Per qualunque distribuzione Linux, o per non toccare il sistema: Samba, FUSE e le librerie stanno nel container. MakeMKV non è nell'immagine: solo libaacs con il tuo `KEYDB.cfg`.

1. Scarica il progetto e crea le tue impostazioni:
   ```console
   git clone https://github.com/suppressio/spinema.git
   cd spinema
   cp .env.example .env
   ```
2. Modifica `.env`:
   - `DRIVE=/dev/sr0` per controllare il lettore Blu-ray; in `docker-compose.yml` togli anche il commento alla riga `- /dev/sr0` sotto `devices`;
   - `AACS_DIR`: la cartella che contiene il tuo `KEYDB.cfg`;
   - `BDPLUS_DIR`: la cartella con `vm0/` e `convtab/` per i dischi BD+ ([Decifratura](../README.it.md#decifratura-le-chiavi-le-porti-tu); lasciala com'è se non li hai);
   - `MOVIES_DIR`: una cartella con file ISO, cartelle BDMV o rip MKV (può essere vuota se usi solo il lettore);
   - `AUDIO_LANG` e `SUBS`: le lingue audio e dei sottotitoli che vuoi, per esempio `ita,eng` (il resto: [OPTIONS.it.md](OPTIONS.it.md)).
3. Costruisci e avvia. La prima build richiede qualche minuto: compila edge264 per la tua CPU.
   ```console
   docker compose up -d --build
   ```
4. Inserisci un disco e guarda il log:
   ```console
   docker compose logs -f
   ```
   Funziona se il log mostra il disco e i suoi file:
   ```
   watching /dev/sr0: insert a disc
   /dev/sr0: disc inserted, opening it
   + Blu-ray 3D/ITA - Tron - Legacy 3D - 3D SBS.ts  (125 min, 24.0 Mbit/s, audio 0x1102 ita dts)
   ```

Si ferma con `docker compose down`.

**Porta 445 già occupata.** Se sul PC gira già Samba, il container non può prendere la porta 445, e i player di telefoni e occhiali di solito parlano solo con la 445. Ferma il Samba del sistema mentre guardi (`sudo systemctl stop smbd`), oppure installa il pacchetto della release, che aggiunge una condivisione al tuo Samba.

### GPU NVIDIA in Docker

Installa il [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html), poi avvia con entrambi i file compose:
```console
docker compose -f docker-compose.yml -f docker-compose.nvidia.yml up -d --build
```
Funziona se il log dice `video encoder: nvenc`. Provato con un Blu-ray 2D e uno 3D (RTX 3070 Ti): 10 minuti di riproduzione continua ciascuno.

### GPU Intel (VAAPI) in Docker

Imposta `RENDER_GID` in `.env` al gruppo `render` del sistema (`getent group render | cut -d: -f3`), poi avvia con entrambi i file compose:
```console
docker compose -f docker-compose.yml -f docker-compose.vaapi.yml up -d --build
```
Funziona se il log dice `video encoder: vaapi (/dev/dri/renderD...)`. Con una GPU Intel e una NVIDIA viene preferita NVENC; per forzare VAAPI, `ENCODER=vaapi`. VAAPI funziona con l'installazione nativa ([TESTED.it.md](TESTED.it.md#gpu-intel-vaapi)); **l'immagine Docker non è stata provata con VAAPI**.

## Porte del firewall

Su Linux apri solo quello che usi, verso la tua rete locale (per esempio `192.168.1.0/24`):

| Cosa | Porta | ufw |
|---|---|---|
| La cartella condivisa SMB (predefinita) | 445/TCP | `sudo ufw allow from 192.168.1.0/24 to any port 445 proto tcp` |
| Il server DLNA (`--share dlna` o `both`) | 8201/TCP (`--http-port`) | `sudo ufw allow from 192.168.1.0/24 to any port 8201 proto tcp` |
| La ricerca DLNA (SSDP) | 1900/UDP | `sudo ufw allow from 192.168.1.0/24 to any port 1900 proto udp` |

Le regole DLNA seguono le porte che Spinema usa; non sono state provate con ufw. Su Windows le regole DLNA le aggiunge l'installer ([WINDOWS.it.md](WINDOWS.it.md)).

## Aggiornare

Le versioni nuove sono nelle [release](https://github.com/suppressio/spinema/releases); `spinema --version` dice quale hai. Ferma il programma prima di aggiornare, poi riavvialo.

- **Pacchetto della release**: scarica il nuovo `.deb` e installalo con `sudo apt install ./spinema_<versione>_amd64.deb`.
- **Script da una copia del progetto**: `./scripts/update.sh` nella cartella del progetto. Scarica l'ultima versione e copia il programma in `/opt/spinema`; ripete tutto `install.sh` solo quando serve (è cambiato edge264, non c'è nulla di installato, o la condivisione Samba è ancora su `/srv/bd3d`). Alla fine scrive "Updated from vX to vY" e l'elenco delle modifiche.
- **Docker**: `git pull && docker compose up -d --build`.
- **Windows**: [WINDOWS.it.md](WINDOWS.it.md#aggiornare).

### Dalla v1.6.0 o precedenti: la condivisione si è spostata

La condivisione ora è `\\PC\Spinema\Disks` (era `\\PC\Disks`): punta lì il tuo player una volta aggiornato. `update.sh`, il `.deb` e l'immagine Docker spostano da soli la condivisione Samba e il punto di montaggio, eliminando il vecchio `/srv/bd3d`.

- Con l'installazione da script esegui `./scripts/update.sh` **due volte**: la prima è ancora lo script vecchio, che aggiorna solo il programma (`spinema` si ferma con "cannot create the mount point /srv/spinema/Disks"); la seconda sposta la condivisione. Da lì in poi `update.sh` esegue da solo la sua versione nuova.
- Se avvii `spinema` con `--mount /srv/bd3d` (in uno script o in una unit), togli l'opzione: il predefinito `/srv/spinema/Disks` è la cartella che la condivisione ora mostra.

### Da `bluray3d-xr`

Spinema è il nuovo nome del progetto: comando, pacchetto e `/opt/bluray3d-xr` si chiamavano `bluray3d-xr`. Ferma il programma prima di aggiornare.

- **Pacchetto della release**: il nuovo `.deb` sostituisce il vecchio pacchetto e ne tiene il gruppo.
- **Installazione da script**: esegui `./scripts/update.sh` due volte. La prima è ancora lo script vecchio, che aggiorna sul posto; la seconda sposta l'installazione e la sua condivisione Samba.
- **Docker**: l'immagine viene ricostruita con il nome nuovo. Se hai clonato di nuovo, prima `docker compose down` nella cartella vecchia; `docker image rm bluray3d-xr:local` libera l'immagine vecchia.

Poi avvia il nuovo comando `spinema`. Script, unit o alias che chiamano `bluray3d-xr` vanno cambiati in `spinema`. I vecchi log restano in `~/.local/state/bluray3d-xr/`. I player DLNA mostrano Spinema come un server nuovo; la voce vecchia è morta.

## Disinstallare

- **Pacchetto della release**: `sudo apt remove spinema` rimuove la condivisione e `/srv/spinema`; `sudo apt purge spinema` rimuove anche il gruppo `spinema`. La riga `user_allow_other` resta in `/etc/fuse.conf`.
- **Script da una copia del progetto**: `./scripts/uninstall.sh`. Smonta e cancella `/srv/spinema/Disks` insieme a `/srv/spinema`, toglie la condivisione `[Spinema]` da `smb.conf` (solo il blocco che aveva aggiunto: le tue condivisioni restano), `/opt/spinema` e il comando `spinema`; se `/opt/spinema` viene dal `.deb`, lo lascia a `sudo apt remove spinema`. Restano i pacchetti apt (FFmpeg, Samba, libbluray...) e la riga `user_allow_other` in `/etc/fuse.conf`, perché possono servire ad altro: se non servono, toglili con apt. Poi cancella la cartella del progetto.
- **Docker**: `docker compose down --rmi all` ferma il container e cancella la sua immagine. Poi cancella la cartella del progetto.
- **Windows**: [WINDOWS.it.md](WINDOWS.it.md#disinstallare).
