🌐 [English](DEVELOPMENT.md) | **Italiano**

# Sviluppo

> Guida per chi sviluppa, aggiornata. Per chi lavora sul codice; per installare e usare il programma basta il [README](../README.it.md).

Come avviare il programma da un clone, dove stanno le cose nel codice, cosa controllano i test e come leggere i log. Per cosa fa il programma e come, vedi [ARCHITECTURE.it.md](ARCHITECTURE.it.md).

---

## Preparazione

1. Fai una volta l'installazione nativa (lo [script da una copia del progetto](INSTALLATION.it.md#script-da-una-copia-del-progetto)), compresa la condivisione Samba. Installa anche tutto quello che serve a un clone:
   - i pacchetti di sistema (FFmpeg, libbluray, libdvdread, fuse3; Samba quando usi la condivisione Samba);
   - il decoder edge264 in `/opt/spinema/bin`;
   - la cartella semplice `/srv/spinema` (spinema monta `Disks` al suo interno a ogni avvio);
   - `user_allow_other` in `/etc/fuse.conf`.
2. Avvia il programma dal clone invece che dalla copia installata:

   ```bash
   cd src
   PATH=/opt/spinema/bin:$PATH python3 bd3d_fs.py --debug /dev/sr0
   ```

   La prima riga del log dà la versione, per esempio `spinema v1.1.0-2-gabc1234`: due commit dopo la v1.1.0.
3. Fermalo con **Ctrl+C**: smonta `/srv/spinema/Disks` e cancella i suoi file temporanei.

- **Una copia alla volta.** Quella installata e quella del clone usano lo stesso punto di montaggio. La seconda non parte, e un messaggio lo spiega.
- **Dopo un crash, o un `kill -9`,** il punto di montaggio resta occupato: `fusermount3 -u /srv/spinema/Disks`.
- **VS Code:** apri la cartella e scegli `.venv` come interprete; lo crea `scripts/check.sh`. `.vscode/` spegne Pylint, perché i controlli sono quelli di `pyproject.toml`.

---

## Dove stanno le cose

| File | Cosa fa |
|---|---|
| `src/bd3d_fs.py` | Il programma: la riga di comando, il file di log del programma, il controllo del lettore, e il collegamento di `library.py` a un front end (`fuse_fs.py`, `http_server.py`/`dlna.py`). |
| `src/library.py` | La libreria dei file virtuali: `VirtualFile` (il `.ts` a bitrate costante), `Generator` (una pipeline in corso: avvio, salto, pausa, stop, l'immagine di caricamento), `SidecarFile` (sottotitoli esterni, passthrough) e `Library`/`Shelf` (trasforma le sorgenti di un disco in file dell'albero). Sincrona e thread-safe; non importa né `bd3d_fs.py` né un front end, `mfusepy` o un runtime FUSE. |
| `src/sources.py` | Di cosa è fatto un film: `BlurayDiscSource`, `DvdSource`, `MkvSource`. Ognuno dice come leggere il suo video da un certo istante (`video_command`) e dà audio, sottotitoli e fotogrammi chiave. |
| `src/pipeline.py` | La catena di decodifica: lettore → decoder → FFmpeg che codifica a bitrate costante. Anche la scelta dell'encoder (NVENC o x264) e la qualità. |
| `src/bluray.py` | Un piccolo collegamento ctypes a libbluray: apre un disco, una ISO o una cartella, e ne legge i file decifrati. |
| `src/osplatform.py` | Le chiamate che cambiano da un sistema operativo all'altro: lo stato del lettore, i lettori da guardare, cosa sveglia il controllo del lettore (`drive_events()`: eventi DiskArbitration su macOS, eventi udev su Linux, `WM_DEVICECHANGE` su Windows, un timer da 3 s dove non ne arriverebbero), il caricamento di una libreria condivisa, e la cartella temporanea e il percorso del log predefiniti. Sono implementati Linux e Windows, macOS in parte (le chiamate FUSE su macFUSE: punto di montaggio, libreria, smontaggio, suggerimento di installazione; il controllo del lettore, `libmmbd` di MakeMKV in `MakeMKV.app`, le cartelle delle librerie di Homebrew con l'unico riavvio che imposta il percorso di dyld, il dispositivo raw per un DVD; il resto è nelle altre sotto-issue della #97). Si chiama osplatform, non platform, per non nascondere il modulo omonimo della libreria standard. |
| `src/bdmv.py` | I file di navigazione del Blu-ray: playlist (MPLS), informazioni sulle clip (CLPI), il salto nel `.ssif`. |
| `src/disc_reader.py` | Legge un titolo Blu-ray da un certo istante. 3D: il video per edge264 su stdout e l'audio a ffmpeg via TCP su loopback. 2D: un solo flusso TS filtrato. Gira come processo a sé. |
| `src/ssif_demux.py` | Divide il flusso 3D `.ssif` in H.264 più MVC per edge264. |
| `src/dvd.py` | libdvdread tramite ctypes, i file IFO e il salto preciso; i suoi titoli li sceglie `title_choice.py`. |
| `src/title_choice.py` | Cosa offrire da un disco: il film, oppure gli episodi di una serie e i suoi extra. Nessun campo del disco dice cosa è un titolo, quindi lo si ricava da indizi, dal più forte: il contenuto (un play-all elenca gli episodi), le tracce (un bonus ha meno lingue o meno sottotitoli), poi la durata. Come sono stati misurati: [RESEARCH.it.md](RESEARCH.it.md#scelta-dei-titoli-gli-indizi-misurati). Una sola classe astratta, `TitleChoice`, per ogni tipo di disco (un template method): vede i titoli attraverso un piccolo `Protocol` (un numero, una durata, dei segmenti, le lingue audio, quanti sottotitoli) e mai un disco. Un tipo di disco la estende per dare il nome ai suoi titoli nel log, e può ridefinire tre hook: `candidates()` (quali titoli guardare, di default tutti), `version()` (quale versione di una stessa cosa tenere, di default la più lunga) e `is_whole()` (se un titolo che ne riproduce altri è una cosa sola tagliata in parti, di default mai). Ogni titolo scartato finisce nel log di debug con il motivo. Il DVD passa da qui (`dvd.DvdTitleChoice`); la sua sottoclasse Blu-ray (`sources.PlaylistChoice`, su `sources.playlist_titles()`) aggiunge ciò che ha solo un Blu-ray: la versione 3D al posto di quella 2D, un film 3D tagliato in parti, la variante regionale con la lingua audio richiesta. Il programma non la usa ancora: `test_title_comparison.py` la confronta con `all_on()`. |
| `src/dvd_reader.py` | Legge un titolo DVD da un certo istante come flusso MPEG program per FFmpeg. Gira come processo a sé. |
| `src/langs.py` | Un solo modo di scrivere ogni lingua (ISO 639-2). |
| `src/lookup.py` | `--lookup` (#84, #69): cosa dice TheDiscDB di ogni titolo di un disco (film principale, episodio con i suoi numeri, extra) e il suo nome, con l'impronta del contenuto del disco; chiesto a ogni inserimento, senza cache locale. Uguale per Blu-ray e DVD: `sources.py` elenca i file per l'impronta e sceglie i titoli. |
| `src/tree.py` | L'albero di cartelle e file che costruisce Library, indipendente da come viene servito: identificatori propri, non inode FUSE, anche se Bd3dFS li riusa come tali. |
| `src/fuse_fs.py` | Il front end FUSE (`--share samba`/`both`): Bd3dFS monta l'albero per Samba tramite `mfusepy` vendored. È l'unico modulo che carica l'adapter e viene caricato solo quando serve FUSE, quindi `--share dlna` gira anche senza. |
| `src/http_server.py` | Lo stesso albero via HTTP semplice: un Range in byte diventa direttamente una `FileEntry.read()`, come una lettura FUSE. Usato da solo (`--share dlna`/`both`) e come trasporto per gli endpoint di dlna.py. |
| `src/didl.py` | DIDL-Lite (l'XML con cui si elencano i contenuti) e le buste SOAP di ContentDirectory (Browse) e ConnectionManager: solo costruzione di stringhe, nessun parser XML su input non fidato. |
| `src/ssdp.py` | SSDP: risponde a M-SEARCH e manda NOTIFY ssdp:alive/byebye, così i renderer DLNA trovano il server senza conoscerne l'indirizzo. |
| `src/dlna.py` | Collega http_server.py, didl.py e ssdp.py in un unico MediaServer: la descrizione del device, gli endpoint di controllo ContentDirectory/ConnectionManager, e l'avvio/stop del responder SSDP. |
| `loaders/` | Le animazioni di caricamento incluse nel programma. Gli script Blender che le generano sono in [spinema-assets](https://github.com/suppressio/spinema-assets). |
| `icons/` | L'icona della tray (`spinema.png`, `spinema.ico` con tutte le dimensioni per Windows), fatta da `icon_tray.py` in [spinema-assets](https://github.com/suppressio/spinema-assets); la tray ci disegna sopra i suoi stati (`src/tray_icon.py`). |
| `tools/bdprobe.c` | La prima sonda del progetto (fase 0 della roadmap): apre un disco con libbluray e salva l'inizio del flusso 3D. |
| `src/mfusepy.py` | Adapter FUSE vendored usato solo dal percorso Samba/both; viene caricato condizionalmente e parla con il runtime libfuse3 di sistema. |

Il percorso di un pezzo di file, dal player al disco: il player legge dei byte da un file in `/srv/spinema/Disks` → `fuse_fs.py` passa la lettura a `VirtualFile.read()` (`library.py`), che trasforma il byte in un istante (il bitrate è costante) → se nessuna pipeline è a quell'istante, ne avvia una: il lettore della sorgente (`disc_reader.py`, `dvd_reader.py` o FFmpeg per gli MKV), poi il decoder (edge264 per il 3D, altrimenti FFmpeg), poi FFmpeg che codifica il `.ts` → i byte tornano al player. `--share dlna` usa lo stesso albero e la stessa `VirtualFile.read()` (`FileEntry` in `tree.py`), passando per la gestione del Range di `http_server.py` invece di una lettura FUSE; `dlna.py` aggiunge solo la descrizione UPnP e la scoperta.

Il codice, i commenti e i messaggi del log sono in inglese. La documentazione è in due lingue: ogni file `.md` ha il suo gemello `.it.md`, da cambiare insieme.

---

## Controlli e test

```bash
scripts/check.sh                  # quello che GitHub esegue a ogni pull request
scripts/check.sh --integration    # anche i test sul disco nel lettore
```

`check.sh` esegue, in quest'ordine:
- **ruff**: stile ed errori comuni, con un insieme ampio di regole in `pyproject.toml`;
- **pyright**: i tipi, in modalità stretta;
- **shellcheck**: gli script in `scripts/` e `docker/`;
- **gli unit test**.

Al primo avvio crea `.venv` con gli strumenti alle versioni fissate in `requirements-dev.txt`. Le dipendenze del programma vengono dal sistema. GitHub esegue lo stesso script (`.github/workflows/check.yml`) a ogni pull request e a ogni push su `next` e `main`, su Ubuntu 24.04 e Windows; anche su macOS a ogni push su `next` e `main` (un merge, e il push di release su `main`; #325), per una pull request con l'etichetta `macos` (mettila quando una modifica riguarda macOS: i controlli ripartono prima del merge) e quando lo si avvia a mano dalla scheda Actions. Non a ogni pull request: il runner macOS può restare in coda finché GitHub annulla il job (#258). Gli unit test, ruff e pyright restano verdi su tutti e tre (macOS controllato al più tardi dal push dopo il merge) mentre il refactor v1.3 rende portabile il nucleo; su macOS e Windows si saltano le parti ancora legate a Linux (FUSE, l'ioctl del lettore, il test di arresto con SIGTERM; `dpkg` per i controlli sulla versione Debian) e non girano i test di integrazione (lì niente disco, niente FUSE). Uno skip di pytest non nasconde il codice a pyright: una chiamata solo POSIX sta dietro `if sys.platform != "win32"` (o dopo `if sys.platform == "win32": raise ...`), che pyright legge come confine di piattaforma.

### Unit test (`tests/`)

Non serve né un disco né un lettore, e durano pochi secondi.
- `tests/builders.py` scrive file MPLS, CLPI e IFO e flussi TS piccoli ma veri.
- `tests/fakes.py` sostituisce libbluray e libdvdread (`FakeBluray`, `FakeDvd`).
- Alcuni test sono property-based ([Hypothesis](https://hypothesis.readthedocs.io), solo dipendenza di sviluppo): generano timeline di keyframe irregolari e controllano gli invarianti delle pipeline. Tieni piccole le strategie: in `test_library.py` ogni pipeline è un processo vero.
- In `test_library.py` un piccolo programma sostituisce FFmpeg. Quello che viene letto fino alla fine (la coda sintetica) deve terminare, come fa `ffmpeg -t`: uno che scrive all'infinito riempie la memoria.
- `test_title_comparison.py` verifica che su ogni Blu-ray registrato la scelta condivisa, attraverso la sua sottoclasse Blu-ray (`sources.PlaylistChoice`), offra ciò che offre `all_on()`: lo stesso film o gli stessi episodi nello stesso ordine, e gli stessi extra (#350). Stampa anche un resoconto di come le playlist di ogni disco condividono il contenuto (#181), utile quando un disco nuovo dà un risultato diverso. Si legge con `.venv/bin/python -m pytest -q -s tests/test_title_comparison.py`.

Un file di test per modulo: `test_bdmv.py` per `bdmv.py`, e così via. Una correzione arriva con il test che avrebbe trovato il bug.

### Dischi registrati (`tests/discs/`)

La struttura di un disco, scritta da [`--dump-structure`](OPTIONS.it.md#la-struttura-di-un-disco), si riproduce negli unit test come se il disco fosse nel lettore. `tests/recorded.py` (`RecordedSource`) risponde dal JSON ai lettori di playlist, clip, file IFO e navigation pack del programma; tutto quello che sta sopra è del programma: la scelta dei titoli, i loro nomi, i file che la libreria mostra, i keyframe su cui atterra un salto. Non entrano in gioco né lettore, né libbluray, né libdvdread, né decoder, né FFmpeg.

Per ogni file in `tests/discs/`, `test_recorded.py` controlla:
- i titoli che il programma prende e i file che mostra (nomi, lingue, extra), confrontandoli con `tests/discs/expected/` con lo stesso nome di file;
- gli invarianti delle pipeline di `test_library.py` sui keyframe del disco stesso, con il sostituto di FFmpeg: l'inizio del file va in cache, una pipeline parte su un confine di pacchetto, prima o alla lettura, e la copre, e la stessa lettura ripetuta non avvia niente.

Per aggiungere un disco:

1. Registralo: `python3 src/bd3d_fs.py --dump-structure tests/discs/NOME.json /dev/sr0`. Dai al file il nome dell'etichetta di volume del disco (un DVD senza etichetta: `DVD-<impronta>`, come lo chiama il programma). Il dump non contiene percorsi, chiavi né contenuto dei flussi.
2. Scrivi a mano `tests/discs/expected/NOME.json`, da quello che il disco contiene davvero:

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

   `titles`: un `[titolo, nome, durata]` per sorgente, nell'ordine del programma; il titolo è la playlist (Blu-ray) o il numero del titolo (DVD). `tree`: ogni cartella e file che la libreria mostra, in ordine, con un file per lingua audio e per lingua dei sottotitoli.
3. Lancia `scripts/check.sh`. Non cambia nient'altro.

I file `SYNTHETIC_*` e `DVD-7b90ebcd29ee` non sono dischi veri: sono i dump dei dischi sintetici di `test_recorded.py`, e un test controlla che lo siano ancora. Quando il formato del dump cambia, riscrivili da `dump_structure()`.

### Test di integrazione (`tests/integration/`)

Girano sul disco nel lettore (`BD3D_TEST_DRIVE`, predefinito `/dev/sr0`) o su un MKV 3D (`BD3D_TEST_MKV=~/Video/film.mkv`). Controllano:
- **cosa c'è sul disco:** titolo, durata, lingue, sottotitoli, i file che mostrerebbe;
- **fotogrammi chiave:** dove atterra un salto, in sei punti del film;
- **ingresso del decoder:** i byte dati a edge264 o a FFmpeg al 37% del film, separati e decifrati;
- **fotogrammi 3D decodificati:** 48 fotogrammi al 50%, decodificati da edge264 (solo 3D);
- **il file virtuale:** un pezzo letto attraverso la pipeline vera, con i flussi, la dimensione dell'immagine e i tempi giusti.

La prima volta su un disco registra un riferimento in `~/.cache/spinema/reference/`: solo impronte, niente contenuto del disco. Le volte successive il risultato deve coincidere byte per byte. Dopo una modifica che deve cambiare il risultato (un filtro nuovo, un altro ordine dei flussi), registralo di nuovo:

```bash
BD3D_UPDATE_REFERENCE=1 scripts/check.sh --integration
```

Quali test contano per quale modifica:

| Modifica in | Esegui |
|---|---|
| qualsiasi file | `scripts/check.sh` |
| `bdmv.py`, `disc_reader.py`, `ssif_demux.py`, `bluray.py` | con un Blu-ray nel lettore (3D se puoi): `--integration` |
| `dvd.py`, `dvd_reader.py` | con un DVD nel lettore: `--integration` |
| `library.py` (salti, pipeline), `fuse_fs.py` | i test, poi una visione vera sugli occhiali o con VLC, con salti avanti e indietro |
| `tree.py`, `http_server.py`, `didl.py`, `ssdp.py`, `dlna.py` | i test, poi `--share dlna` con un renderer DLNA vero in rete locale (scoperta, navigazione, riproduzione e salti): il socket multicast di SSDP e il comportamento di un renderer vero non si possono testare senza uno |
| `scripts/install.sh`, `update.sh` | un container pulito Debian 13 e Ubuntu 24.04 |

---

## Log

### Il log del programma

Va nel terminale e in `~/.local/state/spinema/spinema.log`, con la data (`--log` per cambiarlo; con Docker: `docker compose logs -f`). Le righe da conoscere:

| Riga | Significato |
|---|---|
| `spinema v1.1.0` | la versione: la prima cosa da chiedere in una segnalazione |
| `video encoder: nvenc` | NVENC, VAAPI o x264, scelto all'avvio (un'esecuzione che ripiega su x264 lo dice, vedi sotto) |
| `watching /dev/sr0: insert a disc` | un lettore è sorvegliato, anche se è vuoto |
| `DLNA: spinema announced at http://192.168.1.5:8201/description.xml` | `--share dlna`/`both`: il server HTTP+SSDP è partito, con l'URL da cui un renderer scarica la sua descrizione |
| `/dev/sr0: disc inserted, opening it` / `disc ejected` | il lettore ha visto entrare o uscire un disco |
| `+ Blu-ray 3D/ITA - Film - 3D SBS.ts (120 min, 24.0 Mbit/s, audio …)` | è comparso un file: durata, bitrate e tracce |
| `- …` | un file è sparito (espulsione) |
| `…: pipeline from 1234.5s (requested 1236.0s, offset …) for 192.168.1.20` | un player ha letto lì: la decodifica parte dal fotogramma chiave prima dell'istante chiesto. `for` dice chi legge: l'IP del client via DLNA/HTTP, `pid N (smbd: client [IP])` via Samba (un smbd per client) |
| `…: movie ready, 0.6s after the jump (…)` | dopo un salto, quanto è durata l'animazione di caricamento |
| `…: ignoring the player's late reads for the position it left` | normale dopo un salto: per un attimo il player chiede ancora la posizione vecchia |
| `…: stopping its pipeline, … is reading the same disc` | è partito un altro file dello stesso disco: un disco, una pipeline |
| `/dev/sr0: AACS, decrypted with libaacs` | la protezione del disco e cosa l'ha aperto (`MakeMKV (libmmbd)`, oppure `not encrypted`) |
| `…: the player receives 87% of the data rate …, with 60s of movie ready ahead …` / `back to real time` | il film è pronto ma il player lo prende piano: la rete (prova `Light/`) o il player stesso; poi si riprende |
| `…: the player receives 62% …, and only 0.5s of movie is ready ahead …` | il player aspetta noi: lì è lento il disco o la decodifica |
| `…: the player waited 12s for the movie at 1:09:10 …` | una lettura ha aspettato tanto la pipeline: un punto rovinato o sporco del disco, il lettore o la CPU occupati |
| `…: no reads for 120s, stopping a pipeline (started for …)` | il player si è fermato o è in pausa da tempo |
| `…: ffmpeg could not open the encoder h264_nvenc: restarting the pipeline with x264, which this run keeps using (…): [h264_nvenc @ …] No capable devices found` | la GPU non è riuscita ad aprire l'encoder per l'encode vero (visto: la memoria video occupata da un altro programma). Quella pipeline riparte con x264, e da lì in poi ogni pipeline dell'esecuzione usa x264; riavvia spinema per riprovare la GPU |
| `…: the pipeline failed (disc_reader.py exited with code 1): disc_reader: read error in BDMV/STREAM/00098.m2ts at offset … (clip 00098, 01:09:10 into the title): giving up, the title ends here` | uno stadio è terminato con un errore: quale e come (il suo codice di uscita, o il segnale che l'ha ucciso), poi l'ultima riga di errore di quella pipeline nel log della pipeline. Le letture che cercano ciò che non ha mai prodotto falliscono: il player mostra un errore |
| `…: read at … failed` + traceback | un bug: una pipeline che è fallita non viene loggata di nuovo qui (l'avviso sopra ne ha detto il perché), il player riceve solo l'errore di lettura; il programma va avanti |

`--debug` aggiunge:
- ogni salto e le letture del player nei 20 secondi dopo: quanto ha aspettato e se sembrava in pausa;
- il comando completo di ogni pipeline, da copiare e rilanciare a mano (vedi sotto);
- gli stati del lettore ignorati.

### Il log della pipeline

`--log-file` (predefinito `/tmp/bd3d-pipeline.log`) contiene l'output dei lettori, dei decoder e di FFmpeg, una sezione per pipeline che inizia con `=== data ora file: pipeline from 1234.5s ===` (oltre i 10 MB la parte vecchia passa in `.1`). È il primo posto da guardare quando l'immagine o l'audio sono sbagliati. Righe utili:
- `disc_reader: clip 00098, keyframe -0.006s, ssif offset 0`: dove è partito il lettore Blu-ray;
- `dvd_reader: title 2, VOBU at 600.040s (sector 123456)`: dove è partito il lettore DVD;
- `dvd_reader: sectors X-Y unreadable, going on from Z`: un punto rovinato, saltato;
- `bluray: read error in BDMV/STREAM/00098.m2ts at offset 123456: trying again (2 of 3)`: un'unità che il lettore non è riuscito a leggere, chiesta di nuovo dal suo primo byte;
- `disc_reader: read error in BDMV/STREAM/00098.m2ts at offset 123456 (clip 00098, 01:09:10 into the title): giving up, the title ends here`: ancora illeggibile al terzo tentativo: il titolo finisce lì, e la pipeline conta come fallita;
- gli avvisi di FFmpeg: "Could not find codec parameters" all'inizio è innocuo, il flusso viene trovato un attimo dopo. Una riga `Error` no.

---

## Smontare una pipeline

Il comando di una pipeline stampato da `--debug` dà playlist, titolo e tracce. Ogni passaggio si può poi eseguire da solo, da `src/`, con `PATH=/opt/spinema/bin:$PATH`. `ffplay` mostra il risultato; su Debian è un pacchetto a parte (`sudo apt install ffplay`).

```bash
# Blu-ray 2D: il flusso filtrato, dritto in un player
python3 disc_reader.py /dev/sr0 --playlist 00800 --start 600 --mode 2d | ffplay -

# Blu-ray 3D: le due viste decodificate affiancate
python3 disc_reader.py /dev/sr0 --playlist 00070 --start 600 | edge264mvc_test - -O | ffplay -f yuv4mpegpipe -

# DVD: il titolo con la sua prima traccia audio
python3 dvd_reader.py /dev/sr0 --title 2 --start 600 --audio 0x80 | ffplay -f mpeg -
```

Con la decifratura di MakeMKV il comando comincia con `LIBAACS_PATH=libmmbd LIBBDPLUS_PATH=libmmbd`, come nella riga di `--debug`.

Un pezzo di file virtuale, come lo riceve un player:

```bash
f="/srv/spinema/Disks/Blu-ray 3D/ITA - Film - 3D SBS.ts"
dd if="$f" bs=188 skip=5000000 count=20000 status=none > /tmp/pezzo.ts
ffprobe -hide_banner /tmp/pezzo.ts
```

## Windows: il decoder edge264

Il port per Windows (#10) decodifica il 3D con lo stesso edge264-mvc di Linux, compilato in cross da Linux al commit fissato in `scripts/install.sh`:

```bash
sudo apt install gcc-mingw-w64-x86-64-posix make git
scripts/build-edge264-windows.sh            # dist/windows/: edge264mvc_test.exe, edge264mvc.2.dll, LICENSE_BSD.txt, edge264.commit
```

I due file vanno messi uno accanto all'altro e non serve altro: il runtime di MinGW e winpthreads sono collegati staticamente, importano solo `KERNEL32.dll` e `msvcrt.dll`. La licenza BSD di edge264 (`LICENSE_BSD.txt`) va distribuita insieme a loro. La build è portabile come quella del `.deb` (x86-64 di base, varianti più veloci scelte durante l'esecuzione).

GitHub esegue lo stesso script in `debian:trixie` (`.github/workflows/edge264-windows.yml`) a ogni pull request che lo modifica o che cambia il commit fissato in `install.sh`, verifica che i file siano binari Windows x86-64 e li conserva come artefatto `spinema-edge264-windows`, da cui li prende l'installer per Windows (#107); si può anche avviare a mano dalla scheda Actions.

Per verificare una build, decodifica lo stesso input su Linux e su Windows e confronta i frame: `edge264mvc_test - -O < input.264` su entrambi, poi un MD5 per ogni frame Y4M. L'input è quello che `disc_reader.py` scrive per un titolo 3D (vedi *Smontare una pipeline*). Verificato per #105 su una VM Windows 11 con 2 core: ogni frame identico a Linux (1243 frame di un Blu-ray 3D), circa 4,3 volte il tempo reale (Linux su 2 core dell'host: circa 6 volte).

## Windows: i file dell'installer

`scripts/build-windows-files.sh` prepara, su Linux, la cartella che l'installer per Windows (#107) mette in `C:\Program Files\Spinema`. Ogni download è fissato con il suo sha256:

| Cartella | Cosa | Da dove |
|---|---|---|
| `python\` | pacchetto embeddable di Python; il suo `._pth` aggiunge `Lib` e `..\src`. A Spinema stesso basta la libreria standard. Alla tray (#266) servono tkinter, pystray e Pillow, che in un pacchetto embeddable non hanno posto: tkinter (`_tkinter.pyd` e le sue DLL flat in `python\`, `Lib\tkinter`) viene dall'installer della stessa versione di Python, trovato dal nome del suo MSI, "Tcl/Tk Support"; pystray e six vengono da PyPI, spacchettati a mano in `Lib` (niente pip, niente site-packages). Ogni download è fissato con il suo sha256 | python.org, PyPI |
| `src\`, `loaders\`, `icons\` | il programma, con un file `version`; l'icona della tray | questo repository |
| `tcl\` | gli script di Tk, per la finestra log della tray | l'installer di python.org |
| `dll\` | libbluray, libaacs, libbdplus e solo le DLL che importano; le copie `libaacs.dll` e `libbdplus.dll`, i nomi che libbluray carica (#223) | pacchetti MSYS2 ucrt64 elencati in `scripts/windows/msys2-packages.txt` |
| `dll\` | `libdvdread-8.dll`, compilata **senza** collegarla a libdvdcss: carica `libdvdcss-2.dll` durante l'esecuzione se l'utente ce l'ha, come quella di Debian. Quella di MSYS2 la collega, e senza libdvdcss nessun DVD funzionerebbe | `scripts/build-libdvdread-windows.sh` (sorgente VideoLAN) |
| `bin\` | `ffmpeg.exe`, `ffprobe.exe` (build statica GPL); edge264 | la build di fine mese di BtbN (BtbN la conserva, le giornaliere spariscono dopo due settimane); `scripts/build-edge264-windows.sh` o `EDGE264_DIR` |
| `licenses\` | la licenza di tutto quanto sopra | ciascuna sorgente |

libdvdcss e le chiavi AACS non sono incluse, la stessa linea del `.deb`: se le procura l'utente. Alla fine `scripts/windows/pe_imports.py` legge la tabella degli import di ogni `.exe`, `.dll` e `.pyd` e fallisce se uno importa una DLL che non è né distribuita accanto a lui né parte di Windows; con `--closure` sceglie le DLL di `dll\`.

```bash
sudo apt install gcc-mingw-w64-x86-64-win32 gcc-mingw-w64-x86-64-posix make git meson ninja-build curl xz-utils zstd unzip cabextract msitools
scripts/build-windows-files.sh              # dist/windows/Spinema/, download conservati in ~/.cache/spinema-windows
```

GitHub lo esegue in `debian:trixie` (`.github/workflows/windows-files.yml`) a ogni pull request che lo modifica, e conserva l'albero come artefatto `spinema-windows-files`. Verificato per #231 sulla VM Windows 11: con quell'albero in `C:\Program Files\Spinema` e nessun'altra preparazione, `--dump-structure` su Predator 2 (AACS + BD+) ha funzionato e ha letto l'etichetta del volume. Verificato per #266 (2026-12-08): dall'albero installato tkinter (Tk 9.0.4), pystray e Pillow si importano, e una finestra Tk si apre.

## Windows: l'installer

`scripts/build-windows-installer.sh` racchiude l'albero di `scripts/build-windows-files.sh` in un installer NSIS (`scripts/windows/spinema-installer.nsi`), compilato con `makensis` su Linux:

```bash
sudo apt install gcc-mingw-w64-x86-64-win32 gcc-mingw-w64-x86-64-posix make git meson ninja-build curl xz-utils zstd unzip cabextract msitools nsis
scripts/build-windows-installer.sh          # dist/windows/spinema-installer.exe
```

Per macchina, come admin (`RequestExecutionLevel admin`). Cosa installa in `C:\Program Files\Spinema`, oltre all'albero sopra:

- `spinema.cmd` (`scripts/windows/spinema.cmd`): mette `bin\` davanti nel `PATH` ed esegue `python\python.exe src\bd3d_fs.py`. Un collegamento nel menu Start lo lancia senza argomenti: ogni unità trovata, condivisa su SMB, lo stesso predefinito di `scripts/install.sh` su Linux. Nessun avvio automatico (la stessa scelta di Linux).
- *Spinema tray* (#266): un collegamento a `python\pythonw.exe src\tray.py` (nessuna finestra console), con `icons\spinema.ico`. È `tray.py` stesso a mettere `bin\` davanti nel `PATH`, perché avvia Spinema senza passare da `spinema.cmd`. "Avvia al logon" è una casella della pagina della tray nell'installer, deselezionata: se spuntata, un collegamento va nella cartella Esecuzione automatica di ogni utente (l'installazione è per macchina), che il disinstallatore rimuove. La guida utente è [WINDOWS.it.md](WINDOWS.it.md).
- l'MSI di WinFsp (fissato con il suo sha256, come tutto in `scripts/build-windows-files.sh`), installato in silenzio (`msiexec /quiet`) solo quando manca `HKLM\SOFTWARE\WinFsp\InstallDir` — la stessa chiave di registro che legge `mfusepy.py` per trovare WinFsp.
- `tools\spinema-share.ps1` (#234, #236) e `share\` (Modify per `BUILTIN\Users`, `icacls ... *S-1-5-32-545:(OI)(CI)M`: Spinema stesso monta `Disks` lì dentro). Una pagina dell'installer legge prima la condivisione del PC (`spinema-share.ps1 probe`, con lo strumento estratto nella cartella dei plugin, perché nulla è ancora installato), poi offre di lasciarla com'è (predefinito, ed è ciò che fa un'installazione silenziosa), oppure di passare tutto il PC ad accesso guest o a condivisione protetta da password; cosa cambia ogni scelta è spiegato agli utenti in [WINDOWS.it.md](WINDOWS.it.md). La scelta arriva allo strumento tramite la PowerShell a 64 bit (`$WINDIR\sysnative\WindowsPowerShell\v1.0\powershell.exe`, mai quella a 32 bit sotto cui gira NSIS stesso: lì non c'è il modulo `LocalAccounts`, e il suo `HKLM\SOFTWARE` è `WOW6432Node`). Una password viene scritta in un file temporaneo e passata in pipe (`< file`, non sulla riga di comando, dove la colonna riga di comando del Task Manager la mostrerebbe), il file viene cancellato subito dopo. Il suo collegamento nel menu Start, *Spinema - share*, ha il contrassegno *Esegui come amministratore* (lo strumento rifiuta un'avvio senza elevazione): NSIS non ha un'opzione per quel contrassegno, quindi l'installer lo scrive nel file `.lnk`, come per *Spinema - get libdvdcss*.
- due regole del firewall in ingresso (`netsh advfirewall firewall add rule ... profile=private`) per `python\python.exe`, la porta del server DLNA (predefinita 8201/TCP) e l'SSDP (1900/UDP): aggiunte prima che Spinema sia mai in ascolto, così nessun avviso (né una regola Block creata in silenzio su uno annullato) può comparire. Una regola solo sulla porta non basta: Windows chiede comunque per il programma, e le regole Block lasciate da un avviso annullato vincono su qualunque regola Allow (*Windows port* in `docs/RESEARCH.it.md`). L'installer le cancella per nome prima di aggiungerle, perché `netsh` non toglie i doppioni e l'installer può essere rieseguito sopra un'installazione.
- un'ultima pagina che indica dove va il database delle chiavi AACS (`%APPDATA%\aacs\KEYDB.cfg`) e che libdvdcss non è incluso (la stessa scelta del `.deb`). libdvdcss arriva solo su richiesta: `tools\get-libdvdcss.py` — eseguito con `python\python.exe` come amministratore, dal *Spinema - get libdvdcss* nel menu Start o da una casella non spuntata della pagina finale — chiede, poi scarica il pacchetto MSYS2 fissato `mingw-w64-ucrt-x86_64-libdvdcss-1.6.0-1-any.pkg.tar.zst` (verificato con il suo sha256) e mette `libdvdcss-2.dll` in `python\`, accanto a `python.exe` (libdvdread lo carica con `LoadLibraryExA("libdvdcss-2.dll", NULL, 0)`, quindi vale l'ordine di ricerca standard delle DLL, che parte dalla cartella dell'eseguibile), e la sua licenza in `licenses\libdvdcss\`.

Il disinstallatore chiama `spinema-share.ps1 remove` (la condivisione e l'utente `spinema`; le impostazioni di condivisione del PC restano), poi `changes`: se Spinema aveva cambiato quelle impostazioni chiede, con "no" predefinito e mai in una disinstallazione silenziosa, se eseguire `restore`, che rimette i valori registrati dallo strumento prima della sua prima modifica in `HKLM\SOFTWARE\Spinema`. Poi cancella quella chiave (nella vista a 64 bit) e le regole del firewall; poi i file, il collegamento e la voce di disinstallazione nel registro. WinFsp resta installato (altri programmi potrebbero usarlo).

GitHub esegue la build in `debian:trixie` (`.github/workflows/windows-installer.yml`) a ogni pull request che la modifica, e conserva `spinema-installer.exe` come artefatto `spinema-windows-installer`; a una release pubblicata lo allega anche alla release (#260). Verificato sulla VM Windows 11 per #232 (2026-12-05/06), con il lettore passato alla VM: installazione grafica e silenziosa, ogni scelta della pagina della condivisione, Predator 2 (AACS + BD+) e un DVD CSS letti dall'utente normale (libdvdcss dalla pagina finale), la condivisione e il DLNA raggiunti da un'altra macchina senza avvisi del firewall, una disinstallazione silenziosa e `restore` eseguito a mano. Verificato per #266 (2026-12-08): un'installazione silenziosa sopra la vecchia (i file e il collegamento della tray arrivano, nessun collegamento in Esecuzione automatica). Non ancora verificata: la domanda di ripristino del disinstallatore nell'interfaccia grafica.

---

## Release

1. Tutto nei commit, `scripts/check.sh` pulito, il controllo di GitHub verde.
2. Un tag annotato e la release: `git tag -a v1.2.0 -m v1.2.0 && git push origin v1.2.0`, poi `gh release create v1.2.0` con le note. Il `.deb` (`.github/workflows/deb.yml`) e `spinema-installer.exe` (`.github/workflows/windows-installer.yml`) li allega GitHub da solo, compilati dal tag.
3. `install.sh`, `update.sh` e l'immagine Docker scrivono il tag in un file `version` accanto al programma. Gli utenti aggiornano con `scripts/update.sh`.

I numeri di versione seguono cosa cambia per chi usa il programma: una funzione nuova o un nuovo tipo di disco è una versione minore (1.1 → 1.2), solo correzioni una patch (1.1.0 → 1.1.1).
