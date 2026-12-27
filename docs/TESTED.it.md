🌐 [English](TESTED.md) | **Italiano**

# Provato: dispositivi, player, dischi

> Resoconti sul campo, aggiornati man mano che si provano dispositivi, player e dischi. I dischi compaiono solo se hanno avuto un problema o una particolarità.

Con cosa è stato provato finora questo progetto, e come è andata. Il [README](../README.it.md) spiega i passi generali; qui ci sono i dettagli per ogni dispositivo e player, e i dischi che hanno insegnato qualcosa. Altre segnalazioni sono benvenute: [It works with my device or player](https://github.com/suppressio/spinema/issues/new/choose).

- [Dispositivi e player](#dispositivi-e-player)
  - [VITURE Pro XR + Pro Neckband: 3D Player ufficiale](#viture-pro-xr--pro-neckband-3d-player-ufficiale)
  - [PICO 4: File Manager e lettore video di sistema](#pico-4-file-manager-e-lettore-video-di-sistema)
  - [Altri player](#altri-player)
- [Dischi](#dischi)
- [Sul PC](#sul-pc)

---

## Dispositivi e player

### VITURE Pro XR + Pro Neckband: 3D Player ufficiale

✅ **Funziona, 3D compreso.** Il player per cui il progetto è nato.

- [ ] Apri il **3D Player**, vai nella scheda **Rete locale** e aggiungi il PC: il suo indirizzo IP (sul PC lo trovi con `hostname -I`), accesso ospite / anonimo.
- [ ] Apri **Spinema**, poi **Disks**, poi la cartella e il film (se una cartella sembra vuota, torna indietro e rientra).
- [ ] Il player riconosce il formato affiancato e passa in 3D da solo. 🎉

![La riproduzione nel 3D Player VITURE: 3D attivo, barra di avanzamento, nome del file](screenshots/viture-3d-playback.png)

Da sapere:
- **Non ha un menu delle tracce audio** e ne sceglie una da solo: per questo di base ogni lingua è un file a sé ([Lingue audio](OPTIONS.it.md#lingue-audio)).
- Carica i **file di sottotitoli esterni** accanto al video e li disegna correttamente in entrambi gli occhi.
- Taglia i nomi lunghi dei file: per questo la lingua sta all'inizio del nome.
- Apre solo file da una cartella SMB, non flussi di rete.
- **Non apre proprio un rip MKV di un Blu-ray 3D** (MVC): non parte. Qui il file SBS virtuale serve davvero.
- Chiudere il programma mentre un film è in riproduzione blocca il player per circa 20 secondi (vedi [Risoluzione dei problemi](TROUBLESHOOTING.it.md)).

### PICO 4: File Manager e lettore video di sistema

✅ **Funziona, 3D compreso, senza app aggiuntive.** Il File Manager del visore apre le cartelle di rete, e il suo lettore video riproduce il 3D affiancato in un cinema virtuale.

- [ ] Apri **File Manager** dalla barra in basso, poi **Local Network** a sinistra. Il PC compare da solo (col nome e con l'indirizzo IP).
- [ ] La prima volta un avviso **Security Risk** dice che la connessione non è cifrata: **Got it** (è la rete di casa, e la cartella è in sola lettura).
- [ ] Apri **Spinema**, poi **Disks**, poi la cartella e il film.
- [ ] Se l'immagine mostra due figure affiancate, premi il pulsante a cubo nella barra del player (**Switch Mode**): **Non-VR** e **3D SBS**.
- [ ] Nel menu a ingranaggio (**Advanced Settings → Aspect Ratio**) scegli **16:9**. 16:10 riempie di più lo schermo, ma allunga un po' l'immagine in altezza. 🎉

![Il pannello Switch Mode del lettore del PICO 4: Non-VR, 3D SBS](screenshots/pico-switch-mode.png)

![Il File Manager del PICO 4 nella cartella Blu-ray 3D: un file per lingua, con e senza sottotitoli](screenshots/pico-file-manager.png)

![Un Blu-ray 3D nel lettore video del PICO 4, nel cinema virtuale](screenshots/pico-cinema.png)

Da sapere:
- Il menu della scena (icona della montagna) sceglie la sala (per esempio **PMAX Cinema**), dove ti siedi (**Close / Centre / Far**) e la dimensione dello schermo.

### Altri player

| Dispositivo | Player | Risultato |
|---|---|---|
| Visore PICO | **VLC** | ✅ I Blu-ray 2D vanno (provato con Ready Player One). Ha il menu delle tracce audio, quindi qui tornano comodi i file di `Multi-audio/`. |
| Neckband VITURE | **VLC** | ⚠️ Riproduce, ma bisogna uscire dall'interfaccia SpaceWalker e passare alla modalità Android, avviare il video e _solo dopo_ mettere gli occhiali in 3D. Scomodo, e a volte gli occhiali sono rimasti bloccati in modalità 3D (ho dovuto staccare il cavo). |
| Neckband VITURE | **XPlayer2** | ❌ Sul mio Neckband non ha funzionato, con nessun video. |

Con VLC su un Wi-Fi debole aiuta alzare la sua cache di rete ([Rete e qualità](OPTIONS.it.md#rete-e-qualità)).

---

## Dischi

| Disco | Tipo | Note |
|---|---|---|
| **Tron: Legacy** | Blu-ray 3D | Il disco di riferimento delle prove. Il film è fatto di due clip, riprodotte in sequenza. AACS, decifrato con tutti e tre i metodi. |
| **Mad Max: Fury Road** | Blu-ray 3D | Tre lingue audio e sottotitoli; visto in 3D sul PICO 4. |
| **Ready Player One** | Blu-ray 2D | Sottotitoli dal disco; riprodotto anche in VLC su un PICO. |
| **Cowboy Bebop** (disco 1) | Blu-ray 2D | 5 episodi in un unico titolo "riproduci tutto" da 120 minuti: esce come un solo file. |
| **Rick and Morty**, stagione 1 (edizione tedesca) | Blu-ray 2D | 11 episodi in italiano e inglese, più una copia di ognuno solo in inglese e un extra: gli episodi escono come "S01E01 - Rick and Morty"…"S01E11 - Rick and Morty" (la stagione letta dal "Staffel 1" del disco), gli altri 12 titoli in `Extra/`. L'elenco degli episodi si legge aprendo il disco una volta sola (2 s invece di 50). |
| **Predator 2** | Blu-ray 2D | **BD+** (generazione 4): si vede tramite libaacs + libbdplus con la sua tabella di conversione, nessun errore di decodifica né dall'inizio né dopo un salto. MakeMKV 2.1.0 (libmmbd) lo decifra senza errori dall'inizio e dopo un salto su Linux e Windows (anche tramite Spinema, [#289](https://github.com/suppressio/spinema/issues/289): quello che arriva al decoder è identico, byte per byte, a libbdplus con la tabella; un salto richiede circa 15 s, perché MakeMKV riparte ogni volta). libbdplus senza la tabella rovina l'immagine, e così faceva MakeMKV 2.0.0 dopo un salto: senza tabella il programma passa a MakeMKV, oppure salta il disco. Vedi [#2](https://github.com/suppressio/spinema/issues/2), [#87](https://github.com/suppressio/spinema/issues/87) e [#274](https://github.com/suppressio/spinema/issues/274). |
| **Ritorno al futuro** | DVD (PAL) | Sugli occhiali come un file locale, sottotitoli OK. |
| **Utopia**, stagione 1 disco 1 | DVD (PAL) | Un disco di una serie inglese con una protezione a decine di titoli finti, e un punto rovinato: gli episodi escono giusti, il punto rovinato viene saltato. |

D'ora in poi si aggiungono solo i dischi con qualcosa di particolare: un problema, una struttura insolita, una protezione. Non ancora provati: dischi con più angolazioni, DVD **NTSC**.

---

## Sul PC

- **Linux**: Debian testing (installazione nativa); lo script di installazione verificato anche in container puliti di Debian 13 e Ubuntu 24.04 (FFmpeg 7.1 e 6.1), dove la CI installa anche il `.deb` a ogni sua modifica; e l'immagine Docker.
- **Windows**: Windows 11 in una VM (QEMU/KVM, 2 core) con il lettore SATA del PC passato alla VM, con l'[installer](../README.it.md#installare-su-windows): Predator 2 (AACS + BD+, chiavi in `%APPDATA%`) e un DVD CSS (libdvdcss scaricata dall'ultima pagina dell'installer), letti dall'utente normale; la condivisione e il DLNA raggiunti da un'altra macchina. edge264 dà gli stessi fotogrammi che su Linux (circa 4,3 volte il tempo reale su 2 core). Non ancora provati: un disco 3D riprodotto su Windows, un PC Windows vero.
- **Decifratura**: libaacs con un `KEYDB.cfg`, MakeMKV 2.0.0 (libmmbd, solo AACS) e 2.1.0 (anche BD+, misurato in [#274](https://github.com/suppressio/spinema/issues/274)); cartelle BDMV decifrate.
- **Codifica**: NVIDIA NVENC, Intel VAAPI e x264 sulla CPU (per VAAPI vedi sotto).
- **Lettore**: un lettore Blu-ray SATA interno; espulsione e inserimento mentre il programma gira.

### GPU Intel: VAAPI

✅ **Funziona, 2D e 3D.** Provato su un portatile con Intel UHD Graphics 600 (Gemini Lake), Debian testing, driver `iHD` 25.2.3, `--encoder vaapi`. Su questa generazione di GPU va caricato il firmware HuC (`options i915 enable_guc=2`), altrimenti la codifica a bitrate costante fallisce. L'immagine Docker non è provata.
