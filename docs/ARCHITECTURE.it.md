🌐 [English](ARCHITECTURE.md) | **Italiano**

# Come funziona

> Documento di progetto, aggiornato: come il programma legge, decodifica e serve un disco, così com'è nell'ultima release. I fatti di base sul formato Blu-ray sono in [RESEARCH.it.md](RESEARCH.it.md).

Torna al [README](../README.it.md).

## Il problema: l'MVC

Un Blu-ray 3D non contiene due video affiancati. Il 3D è registrato in **MVC** (H.264 _Multiview Video Coding_): un normale video 2D per l'occhio sinistro più una "vista dipendente" con le differenze per l'occhio destro. Gli occhiali XR e quasi tutti i player 3D vogliono l'**SBS** (side-by-side: i due occhi nello stesso fotogramma), e in pratica l'MVC non lo decodifica nessuno a parte i lettori Blu-ray dedicati: Android e i suoi player non ci riescono, e FFmpeg scarta in silenzio la vista dipendente. La soluzione solita è copiare e convertire ogni film in SBS: ore di lavoro e 10-20 GB per film. Spinema invece decodifica l'MVC mentre guardi:

```
Blu-ray 3D nel lettore (oppure un ISO / una cartella BDMV / un rip MKV)
        │  libbluray + libaacs: lettura e decifratura al volo
        ▼
   vista base + dipendente ─► edge264 (MVC → SBS 3840×1080) ─► encoder (NVENC, VAAPI o x264) + audio
        │
        ▼
   "ITA - film - 3D SBS.ts"  file virtuale in una cartella condivisa SMB (su disco non esiste)
        │   Wi-Fi
        ▼
   Occhiali / visore: player ► cartella di rete ► Spinema ► Disks ► film   → 3D, pausa, seek
```

## Le parti

- **Lettura del disco.** libbluray legge il disco (o l'ISO/BDMV) e lo decifra tramite libaacs o la libmmbd di MakeMKV (`src/bluray.py`, un piccolo binding ctypes). Il film è la playlist più lunga le cui clip hanno tutte una vista dipendente MVC (`src/bdmv.py` legge playlist e informazioni delle clip).
- **Le due viste.** Il file `.ssif` di una clip 3D alterna la vista base (PID 0x1011) e quella dipendente (0x1012) a blocchi (extent). `src/ssif_demux.py` accoppia i due pacchetti PES di ogni fotogramma in base al DTS e li scrive in Annex B per edge264. Toglie le unità NAL di separazione, di riempimento e di fine sequenza dei Blu-ray, come fa MakeMKV. Le libbluray più vecchie della 1.4 non aprono i file `.ssif`, quindi gli stessi byte vengono ricostruiti dai due file `.m2ts`.
- **edge264-mvc** decodifica entrambe le viste e le scrive affiancate (`edge264mvc_test -O`). FFmpeg da solo non ci riesce: scarta la vista dipendente.
- **Seek.** Un tempo viene tradotto in un byte del `.ssif` attraverso l'EP_map (le posizioni dei fotogrammi chiave) e la tabella degli extent della clip. I film composti da più clip (Tron: due) vengono letti in sequenza, e i timestamp audio delle clip successive vengono riportati su un'unica linea temporale.
- **Audio.** `src/disc_reader.py` legge il disco una volta sola: il video va a edge264, la traccia audio scelta (con la lingua presa dalla playlist) va a FFmpeg via TCP su loopback (FFmpeg ascolta su una porta libera di 127.0.0.1, uguale su ogni piattaforma), ognuno con il suo thread. Il fotogramma chiave viaggia insieme all'audio come ancora temporale, così audio e video partono esattamente insieme. Scarto misurato rispetto alla strada MKV: 4 ms.
- **Il file virtuale.** L'encoder lavora a **bitrate costante** e il muxer MPEG-TS riempie esattamente fino a 24 Mbit/s, così il byte _X_ è il secondo _X_ / 3.000.000 del film. `src/library.py` contiene `VirtualFile` e le sue pipeline `Generator`, indipendenti da come vengono servite; un file system **FUSE** (`src/fuse_fs.py`) è un sottile adattatore che li monta. Riavvia la decodifica quando il player salta e mette in pausa la pipeline se va troppo avanti. Per ogni lettore gira una sola pipeline alla volta, perché due farebbero saltare avanti e indietro il lettore ottico. La fine del file, che i player leggono per ricavare la durata, è sintetica: nero e silenzio con i timestamp giusti, così il lettore non viene mandato alla fine del disco.
- **DLNA/UPnP, invece di Samba.** `--share dlna` serve gli stessi file via HTTP semplice e li annuncia via SSDP (`src/http_server.py`, `src/dlna.py`), per i player che esplorano un media server invece di aprire una cartella; `--share both` fa entrambe le cose. Siccome il bitrate costante rende un offset in byte anche un istante preciso, una richiesta HTTP con Range diventa direttamente una `VirtualFile.read()` (`src/tree.py`), esattamente come una lettura FUSE: il salto funziona nello stesso modo in entrambi i casi, e con `dlna` da solo non servono né FUSE né Samba.
- **DVD.** `src/dvd.py` legge il disco tramite libdvdread (libdvdcss per il CSS) e i suoi file IFO: i titoli, le loro celle, le lingue audio, lo standard video e il formato. Offre il film, oppure gli episodi di una serie; i titoli che ripetono celle o tornano indietro sul disco (titoli finti delle protezioni anticopia) vengono scartati. Il seek è una ricerca binaria sui pacchetti di navigazione dei blocchi VOBU della cella (circa 0,5 s ciascuno), che contengono il loro tempo esatto: il punto di ripartenza è noto con precisione. I punti rovinati vengono saltati, mezzo secondo alla volta. Il lettore DVD di FFmpeg salta solo in modo approssimativo (secondi di scarto, senza sapere dove è atterrato). `src/dvd_reader.py` manda il titolo da lì a FFmpeg, che lo deinterlaccia e lo porta a pixel quadrati.
- **Lettori.** Ogni pochi secondi si chiede al lettore se c'è un disco (senza leggerlo). All'inserimento il disco viene aperto come Blu-ray, altrimenti come DVD, e il suo film aggiunto; all'espulsione viene tolto.
- **File di stato.** Il programma in esecuzione tiene `status.json` accanto al suo log predefinito (`~/.local/state/spinema/` su Linux, `%LOCALAPPDATA%\spinema\` su Windows) per il programma della tray, che non tocca mai il lettore e non legge il log (`src/status.py`). Per ogni lettore contiene lo stato (`empty`, `scanning`, `ready`, `error` con il suo motivo e se seguirà un altro tentativo), il nome del disco, la sua impronta del contenuto per TheDiscDB e l'esito della ricerca (`found`, `not_found`, `failed` quando TheDiscDB non si è potuto interrogare, o `not_run` senza `--lookup` o per un disco con un solo titolo). L'impronta viene calcolata a ogni inserimento dalle sole dimensioni dei file, con o senza `--lookup`; TheDiscDB viene comunque contattato solo con `--lookup`. Il file viene riscritto in modo atomico a ogni cambiamento e ogni 10 secondi; all'uscita riporta `"running": false`. Un file che resta invariato più a lungo appartiene a un programma che non c'è più. Chi lo legge lo apre, lo legge e lo chiude subito: su Windows un file tenuto aperto blocca per un momento la sostituzione.
- **Windows.** Lo stesso codice, con le differenze raccolte in `src/osplatform.py`: lettori per lettera (`E:`), nomi e cartelle delle librerie, percorsi predefiniti. [WinFsp](https://winfsp.dev) fa la parte di FUSE attraverso lo stesso adapter `mfusepy.py`, e il server SMB di Windows quella di Samba: Spinema, avviato dall'utente normale, monta `Disks` come cartella sotto `C:\Program Files\Spinema\share`, che l'installer condivide una volta come `Spinema` (una lettera di unità montata non si può condividere). L'audio 3D arriva a FFmpeg con lo stesso TCP in loopback che su Linux, perché Windows non ha FIFO. L'installer (`scripts/windows/spinema-installer.nsi`) porta Python, le librerie, FFmpeg ed edge264; il perché di ogni scelta: *Windows port* in [RESEARCH.it.md](RESEARCH.it.md).
