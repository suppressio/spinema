🌐 [English](README.md) | **Italiano**

# Spinema

Spinema porta i dischi del lettore Blu-ray del tuo PC su ogni schermo di casa. Metti un Blu-ray o un DVD nel lettore di un PC Linux o Windows, e il suo film compare in rete come un normale file video che una TV, un tablet, un telefono, degli occhiali XR o un visore VR possono riprodurre. I Blu-ray 3D diventano 3D affiancato per occhiali XR e visori VR.

Niente rip e niente copie: il PC legge, decifra e decodifica il disco mentre guardi, e lo serve via SMB (una cartella di rete) o DLNA. Le chiavi di decifratura non sono incluse: le porti tu ([Decifratura](#decifratura-le-chiavi-le-porti-tu)).

![Il VITURE 3D Player apre la cartella condivisa: un file per ogni lingua audio, con e senza sottotitoli italiani](docs/screenshots/viture-3d-player.png)

## Cosa fa

- **Inserisci il disco, compare il film.** Circa 15 secondi dopo la chiusura dello sportello il file compare nella cartella condivisa, con il nome del disco; togli il disco e sparisce.
- **Blu-ray 3D, Blu-ray 2D e DVD**, ogni tipo nella sua cartella: `Blu-ray 3D/`, `Blu-ray/`, `DVD/`. Funzionano anche file ISO, cartelle BDMV o VIDEO_TS e rip MKV.
- **I player vedono un file normale.** Nessuna app da installare sul dispositivo: il suo player apre il file dalla cartella di rete, oppure esplora Spinema come media server DLNA ([`--share dlna`](docs/OPTIONS.it.md#dlnaupnp-invece-di-samba)). Più dispositivi possono guardare insieme.
- **Il seek funziona.** Un salto nel player fa ripartire la lettura del disco da quel punto, in pochi secondi (il lettore ottico deve spostarsi).
- **Le tue lingue.** Un file per ogni lingua audio, più le versioni con i sottotitoli disegnati nell'immagine.
- **Serie TV.** Un Blu-ray con più episodi dà un file per episodio, `S01E05 - Serie.ts` ([dettagli](docs/OPTIONS.it.md#serie-tv)); `--lookup` dà a ognuno il suo titolo vero da [TheDiscDB](https://thediscdb.com) ([dettagli](docs/OPTIONS.it.md#ricerca-online-degli-episodi)).
- **Non si scrive niente su disco.** Il file risulta di circa 22 GB ma non occupa spazio: ogni pezzo viene prodotto nel momento in cui il player lo legge.

**Perché il 3D ne ha bisogno.** Un Blu-ray 3D registra il 3D in MVC: un'immagine 2D per l'occhio sinistro più le differenze per il destro. Gli occhiali XR e i player 3D vogliono video affiancato (SBS), e in pratica fuori da un lettore Blu-ray l'MVC non lo decodifica nessuno: FFmpeg scarta la seconda vista e dà il 2D. La soluzione solita è copiare e convertire ogni film. Spinema decodifica l'MVC con [edge264-mvc](https://github.com/jens-duttke/edge264-mvc) mentre guardi e serve 3D affiancato pieno (3840×1080). Come funziona: [docs/ARCHITECTURE.it.md](docs/ARCHITECTURE.it.md).

## Piattaforme

| Piattaforma | Come installarlo | Stato |
|---|---|---|
| Debian o Ubuntu, amd64 | [Pacchetto della release (`.deb`)](#installare-su-debian-o-ubuntu) | Provato su Debian testing con dischi veri (installazione da script); il `.deb` installato dalla CI in container puliti di Debian 13 e Ubuntu 24.04 |
| Altre distribuzioni Linux | [Docker](docs/INSTALLATION.it.md#docker) | Provato su Debian testing con dischi veri |
| Windows 11, 64 bit | [Installer](#installare-su-windows) | In sviluppo per la v1.8. Provato solo in una macchina virtuale Windows 11, con un lettore vero: un Blu-ray 2D (BD+) e un DVD |
| macOS 14 o successivo | [Script da un clone](#installare-su-macos) | In sviluppo. Provato solo in una macchina virtuale macOS 14 (Intel), senza lettore: mai su un Mac vero ([#308](https://github.com/suppressio/spinema/issues/308)) |

Un progetto personale, fatto nel tempo libero. Dispositivi, player e dischi provati finora: [docs/TESTED.it.md](docs/TESTED.it.md).

## Requisiti

**Per usarlo:**
- **Un lettore Blu-ray** nel PC, interno o USB, per guardare i dischi. Legge anche i DVD. File ISO, cartelle BDMV e rip MKV si guardano anche senza.
- **Un PC** con una delle [piattaforme](#piattaforme) qui sopra, sulla stessa rete del dispositivo su cui guardi. Decodificare è lavoro per la CPU: basta una CPU desktop recente con più core (sul PC di prova la decodifica 3D va a circa 9 volte il tempo reale). CPU a basso consumo non sono state provate.
- **Circa 0,5 GB di RAM libera** mentre guardi un film.
- **Un dispositivo con un player** che apra video da una cartella di rete (SMB), o che esplori un media server DLNA/UPnP.
- **Una rete abbastanza veloce**: 15 Mbit/s per il 2D, 24 Mbit/s per il 3D, meno con le copie in `Light/`. In Wi-Fi sono consigliati i 5 GHz ([Rete e qualità](docs/OPTIONS.it.md#rete-e-qualità)).
- **Le tue chiavi** per i dischi commerciali: vedi [Decifratura](#decifratura-le-chiavi-le-porti-tu).

**Per il 3D:** un player che mostri il 3D affiancato, come degli occhiali XR o un visore VR ([quelli provati](docs/TESTED.it.md)).

**Facoltativa:** una GPU che codifichi il video, lasciando la CPU alla decodifica. Senza, codifica la CPU con x264 (comunque circa 6 volte il tempo reale sul PC di prova).

| GPU | Linux | Windows |
|---|---|---|
| NVIDIA (NVENC) | Provata | Non ancora provata |
| Intel (VAAPI) | Provata su una Intel UHD Graphics 600 | Non disponibile |

## Decifratura: le chiavi le porti tu

I Blu-ray commerciali sono cifrati con AACS, alcuni anche con BD+; i DVD con CSS. Spinema **non fornisce e non scarica chiavi**: usa quello che metti sul PC. File ISO e cartelle BDMV non cifrati non richiedono niente.

| Cosa | Serve per | Linux | Docker | Windows | macOS |
|---|---|---|---|---|---|
| `KEYDB.cfg`, un database di chiavi AACS per libaacs | Blu-ray | `~/.config/aacs/KEYDB.cfg` | la cartella indicata come `AACS_DIR` | `%APPDATA%\aacs\KEYDB.cfg` | `~/Library/Preferences/aacs/KEYDB.cfg` |
| `vm0/` e `convtab/` per libbdplus | Blu-ray con BD+ | `~/.config/bdplus/` | la cartella indicata come `BDPLUS_DIR` | `%APPDATA%\bdplus\` | `~/Library/Preferences/bdplus/` |
| libdvdcss | DVD cifrati | `sudo apt install libdvd-pkg && sudo dpkg-reconfigure libdvd-pkg` (Debian: sezione `contrib`) | non è nell'immagine; in `docker-compose.yml` c'è una riga commentata per usare quella del sistema | *Spinema - get libdvdcss* nel menu Start | la installa lo script (Homebrew) |
| MakeMKV, facoltativo | Blu-ray che libaacs non apre; Blu-ray con BD+ da MakeMKV 2.1.0 | installato e attivato | non è nell'immagine | installato nella sua cartella predefinita e attivato | non provato |

- **libaacs** viene provato per primo; **MakeMKV** solo per un disco che libaacs non decifra, o un disco BD+ senza la sua tabella di libbdplus (sotto). Dopo averlo installato, apri MakeMKV una volta e fai partire il periodo di prova di 30 giorni, oppure inserisci una chiave di registrazione (*Help → Register*; la chiave beta gratuita è sul [forum di MakeMKV](https://forum.makemkv.com/forum/viewtopic.php?t=1053)): fino ad allora non decifra niente.
- **I dischi con BD+** (una minoranza, usciti fino al 2017 circa) sono decifrati da libaacs con libbdplus, oppure da **MakeMKV 2.1.0 o successivo**: le versioni precedenti di MakeMKV li aprono, ma dopo ogni salto nel film l'immagine si rovina, e il programma non sa distinguere le versioni. `vm0/` è la configurazione di libbdplus, `convtab/` le tabelle di conversione precalcolate dei dischi; un archivio della comunità copre praticamente tutti i dischi BD+. Dove trovarle: la [pagina Blu-ray dell'ArchWiki](https://wiki.archlinux.org/title/Blu-ray) e il thread a cui rimanda ([copia archiviata](https://web.archive.org/web/20260910011411/https://forum.doom9.org/showthread.php?t=176924)). Un disco BD+ senza la sua tabella passa a MakeMKV se è installato, altrimenti viene saltato, e il log lo dice.

> ⚖️ In molti paesi (Italia e gran parte dell'UE compresi) aggirare una protezione anticopia non è consentito, nemmeno per una copia privata. Verifica le regole del tuo paese.

## Installare su Debian o Ubuntu

1. Scarica il `.deb` dalle [release](https://github.com/suppressio/spinema/releases) e installalo. apt installa quello che serve al programma (FFmpeg, libbluray, libaacs, libdvdread, Samba...); edge264 è dentro il pacchetto. Se manca libdvdcss, l'installazione dice come procurarla.
   ```console
   sudo apt install ./spinema_<versione>_amd64.deb
   ```
2. Aggiungi il tuo utente al gruppo `spinema`, per poter leggere i file montati, poi esci e rientra nella sessione:
   ```console
   sudo adduser "$USER" spinema
   ```
3. Verifica che il tuo utente possa leggere il lettore: `ls -l /dev/sr0` mostra il gruppo che lo possiede, di solito `cdrom`, e `groups` deve elencarlo (gli utenti desktop di solito ce l'hanno già).
4. Metti al loro posto le tue chiavi ([Decifratura](#decifratura-le-chiavi-le-porti-tu)).
5. Se `ufw` è attivo, fai passare la condivisione, per esempio da `192.168.1.0/24`:
   ```console
   sudo ufw allow from 192.168.1.0/24 to any port 445 proto tcp
   ```
6. Avvialo, con le lingue che vuoi:
   ```console
   spinema --audio-lang ita,eng --subs ita,eng
   ```
   Funziona se il log mostra una riga `watching /dev/sr0: insert a disc` per ogni lettore e `mounted on /srv/spinema/Disks`. Si ferma con `Ctrl+C`.

La cartella condivisa si apre agli ospiti, senza password; per chiederne una: [Accesso alla condivisione](docs/OPTIONS.it.md#accesso-alla-condivisione-ospite-o-password). Altri modi di installarlo su Linux (uno script da una copia del progetto, Docker) e le porte DLNA per il firewall: [docs/INSTALLATION.it.md](docs/INSTALLATION.it.md).

## Installare su Windows

1. Scarica `spinema-installer.exe` dalle [release](https://github.com/suppressio/spinema/releases) (dalla v1.8) ed eseguilo. Non è firmato, quindi Windows può avvisare prima di eseguirlo; chiede i diritti di amministratore.
2. Nella pagina *Network share* scegli come gli altri dispositivi raggiungono la cartella condivisa. Ogni scelta espone in qualche modo il PC sulla tua rete, e due cambiano la condivisione di tutto il PC: leggi [docs/WINDOWS.it.md](docs/WINDOWS.it.md) prima di scegliere.
3. Nell'ultima pagina spunta *Download libdvdcss now* se vuoi guardare DVD cifrati (puoi farlo anche dopo dal menu Start: *Spinema - get libdvdcss*).
4. Metti le tue chiavi in `%APPDATA%\aacs\` e `%APPDATA%\bdplus\` ([Decifratura](#decifratura-le-chiavi-le-porti-tu)).
5. Avvia **Spinema** dal menu Start. Si apre una finestra console: funziona se il log mostra una riga `watching <unità>: insert a disc` per ogni lettore e `mounted on C:\Program Files\Spinema\share\Disks`. Chiudi la finestra, o premi `Ctrl+C`, per fermarlo.

L'installer installa anche [WinFsp](https://winfsp.dev) se manca, e fa passare il server DLNA di Spinema dal firewall di Windows sulle reti private. Per avviarlo con delle opzioni, usa una console (Prompt dei comandi):
```bat
"C:\Program Files\Spinema\spinema.cmd" --audio-lang ita,eng --subs ita,eng
```

## Installare su macOS

Non ancora provato su un Mac vero, con un lettore: [#308](https://github.com/suppressio/spinema/issues/308). Servono [Homebrew](https://brew.sh) e i Command Line Tools di Apple (`xcode-select --install`).

1. Clona il repository e avvia lo script come utente normale (senza `sudo`): installa con Homebrew FFmpeg, Python 3.12, libbluray, libaacs, libbdplus, libdvdread, libdvdcss e macFUSE, compila il decoder edge264, e mette il programma in `~/.local/opt/spinema` e il comando `spinema` in `~/.local/bin`.
   ```console
   git clone https://github.com/suppressio/spinema.git
   cd spinema
   scripts/install-macos.sh
   ```
2. Consenti l'estensione di sistema di macFUSE in *Impostazioni di Sistema → Privacy e sicurezza*. Sui Mac Apple Silicon le estensioni del kernel vanno prima abilitate dalla modalità di recupero (*Utility Sicurezza all'avvio*), poi il Mac va riavviato. Non serve con `--share dlna`.
3. Condividi la cartella `~/Spinema` da *Impostazioni di Sistema → Generali → Condivisione → Condivisione file*, in sola lettura per *Tutti* (o per un tuo utente, per chiedere una password). Spinema monta `Disks` al suo interno.
4. Metti le chiavi in `~/Library/Preferences/aacs/` e `~/Library/Preferences/bdplus/` ([Decifratura](#decifratura-le-chiavi-le-porti-tu)).
5. Avvialo, con le lingue che vuoi:
   ```console
   spinema --audio-lang ita,eng --subs ita,eng
   ```
   Funziona quando il log mostra una riga `watching` per lettore e `mounted on /Users/<tu>/Spinema/Disks`. Fermalo con `Ctrl+C`.

Lo script finisce elencando questi passi e, se `~/.local/bin` non è nel `PATH`, la riga da aggiungere a `~/.zshrc`. Il video è codificato con x264; `--encoder videotoolbox` usa invece l'encoder del Mac, non provato ([docs/OPTIONS.it.md](docs/OPTIONS.it.md)).

## Guardare un disco

1. Inserisci il disco e aspetta circa 15 secondi. Il log elenca i file che aggiunge, per esempio `+ Blu-ray 3D/ITA - Tron - Legacy 3D - 3D SBS.ts`.
2. Sulla TV, sugli occhiali o sul visore apri la cartella di rete del PC, **Spinema**. Molti player la trovano sotto "rete locale"; altrimenti aggiungi l'indirizzo IP del PC (`hostname -I` su Linux, `ipconfig` su Windows). Su Linux entra come ospite, oppure come `spinema` con la password se ne hai scelta una; su Windows dipende dalla condivisione del PC ([docs/WINDOWS.it.md](docs/WINDOWS.it.md)).
3. Apri la cartella **Disks** (se sembra vuota, torna indietro e rientra). C'è un file per ogni lingua audio, più le versioni con i sottotitoli (`ITAsubENG - ...`: audio italiano, sottotitoli inglesi). In `Light/` ci sono gli stessi film a un bitrate più basso, per il Wi-Fi debole.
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
4. Apri un file. I file 3D sono affiancati pieni, un'immagine 1920×1080 intera per occhio: se il player non passa al 3D da solo, scegli la sua modalità 3D affiancata (SBS).

La prima apertura e ogni salto richiedono qualche secondo: il lettore si sta spostando nel nuovo punto. Passo per passo per il VITURE 3D Player, il player del PICO 4 e VLC: [docs/TESTED.it.md](docs/TESTED.it.md). Per i player che esplorano un media server invece di aprire una cartella: [DLNA/UPnP](docs/OPTIONS.it.md#dlnaupnp-invece-di-samba).

## Lingue, sottotitoli, qualità

Di default vengono offerte tutte le lingue del disco. Quasi tutti vogliono solo le proprie: `--audio-lang ita,eng --subs ita,eng`, come nei passi di installazione (Docker: `AUDIO_LANG` e `SUBS` in `.env`). Senza un lettore indicato, Spinema controlla tutti i lettori ottici che trova. Tutte le altre opzioni, e file ISO, cartelle BDMV o VIDEO_TS e rip MKV al posto di un lettore: [docs/OPTIONS.it.md](docs/OPTIONS.it.md).

## Aggiornare e disinstallare

- **Pacchetto Debian o Ubuntu**: installa il nuovo `.deb` allo stesso modo (`sudo apt install ./spinema_<versione>_amd64.deb`); `sudo apt remove spinema` lo disinstalla.
- **Windows**: [docs/WINDOWS.it.md](docs/WINDOWS.it.md#aggiornare).
- **macOS**: `git pull` nel clone, poi di nuovo `scripts/install-macos.sh`. Per disinstallarlo, cancella `~/.local/opt/spinema` e `~/.local/bin/spinema`.
- **Installazione con lo script e Docker**, e l'aggiornamento da versioni vecchie (la condivisione si è spostata su `\\PC\Spinema\Disks`; il progetto si chiamava `bluray3d-xr`): [docs/INSTALLATION.it.md](docs/INSTALLATION.it.md#aggiornare).

`spinema --version` (su Windows, `spinema.cmd --version`) dice quale versione hai.

## Problemi

Qualcosa non funziona? Vedi [docs/TROUBLESHOOTING.it.md](docs/TROUBLESHOOTING.it.md), che dice anche come segnalare un problema.

L'icona nel vassoio (avvia e ferma, espelli, TheDiscDB): [docs/TRAY.it.md](docs/TRAY.it.md).

## Limiti

- Gli ultimi ~2,7 secondi di ogni film (dopo i titoli di coda) sono neri: la coda del file è sintetica.
- Provato su pochi dischi ([docs/TESTED.it.md](docs/TESTED.it.md#dischi)); un solo disco con BD+. I DVD NTSC non sono provati.
- I sottotitoli sono disegnati nell'immagine (una versione per lingua), non selezionabili nel player; la profondità 3D dei sottotitoli è fissa. L'audio è convertito in AAC stereo.
- Su Windows non è stato ancora riprodotto nessun disco 3D, e non è stato provato nessun PC vero, solo una macchina virtuale.

## Sviluppo

Come il programma legge, decodifica e serve un disco: [docs/ARCHITECTURE.it.md](docs/ARCHITECTURE.it.md). Avviarlo da una copia del progetto, il codice, i test e i log: [docs/DEVELOPMENT.it.md](docs/DEVELOPMENT.it.md). Come è stato costruito: [docs/HISTORY.it.md](docs/HISTORY.it.md).

## Licenza

[MIT](LICENSE). Riguarda solo il codice di questo progetto: edge264, libbluray, libaacs, FFmpeg, Samba e gli altri strumenti che usa mantengono le proprie licenze. Su Linux vengono installati dalle loro fonti (edge264 è compilato dentro il `.deb`). L'installer Windows contiene edge264, libbluray, libaacs, libbdplus, libdvdread, FFmpeg, Python e WinFsp, e le librerie che questi richiedono, con le loro licenze in `C:\Program Files\Spinema\licenses\` (quella di WinFsp arriva con il suo installer); libdvdcss e le chiavi non sono mai inclusi.

## Riconoscimenti e riferimenti

- [edge264-mvc](https://github.com/jens-duttke/edge264-mvc) (BSD), fork di [edge264](https://github.com/tvlabs/edge264): il decoder MVC che rende possibile tutto questo;
- [libbluray / libaacs / libbdplus](https://www.videolan.org/developers/libbluray.html), [libdvdread](https://www.videolan.org/developers/libdvdnav.html), [libdvdcss](https://www.videolan.org/developers/libdvdcss.html), [FFmpeg](https://ffmpeg.org/), [Samba](https://www.samba.org/), [libfuse](https://github.com/libfuse/libfuse), [MakeMKV](https://www.makemkv.com/);
- su Windows: [Python](https://www.python.org/), [WinFsp](https://winfsp.dev), le build [MSYS2](https://www.msys2.org/) di libbluray, libaacs, libbdplus e libdvdcss, e le [build di FFmpeg di BtbN](https://github.com/BtbN/FFmpeg-Builds);
- [TheDiscDB](https://thediscdb.com): il database comunitario dei contenuti dei dischi su cui si basa `--lookup`;
- [Play 3D Blu-ray in SBS directly from the disc…](https://cybereality.com/play-3d-blu-ray-in-sbs-directly-from-the-disc-for-playback-on-3d-monitors-xr-glasses-and-vr-headsets-using-free-and-open-source-tools/) (cybereality): un approccio per Windows (LAV Filters + madVR).
