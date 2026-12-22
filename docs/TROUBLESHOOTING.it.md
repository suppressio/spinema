🌐 [English](TROUBLESHOOTING.md) | **Italiano**

# Risoluzione dei problemi

> Guida per l'utente, aggiornata: i problemi noti con la soluzione, e come segnalarne uno nuovo. Prima i problemi di tutte le piattaforme, poi quelli di Linux e di Windows.

Torna al [README](../README.it.md).

## I log del programma

- **Il log del programma**: `~/.local/state/spinema/spinema.log` su Linux, `%LOCALAPPDATA%\spinema\spinema.log` su Windows, `docker compose logs` con Docker.
- **Il log delle pipeline** (decodifica e codifica): `/tmp/bd3d-pipeline.log` su Linux, `%TEMP%\bd3d-pipeline.log` su Windows; con Docker resta dentro il container: `docker exec spinema cat /tmp/bd3d-pipeline.log`.

## Tutte le piattaforme

- **Il film non compare e il log dice `cannot decrypt`**: nessuna chiave funzionante per quel disco. Aggiorna il `KEYDB.cfg`, oppure installa MakeMKV (non con Docker) e aprilo una volta per far partire il periodo di prova o inserire una chiave: installato ma mai attivato non decifra niente, e un disco che libaacs non apre può restare bloccato per minuti ([Decifratura](../README.it.md#decifratura-le-chiavi-le-porti-tu)).
- **Un Blu-ray non compare, il log dice `BD+ disc: not decrypted`**: il disco ha la protezione BD+ e libbdplus non è partito, perché manca la sua configurazione `vm0/` ([Decifratura](../README.it.md#decifratura-le-chiavi-le-porti-tu) dice dove va), e MakeMKV non è installato o non è riuscito ad aprirlo nemmeno lui. Aggiungi `vm0/` e la tabella del disco, oppure installa MakeMKV 2.1.0 o successivo.
- **Un Blu-ray non compare, il log dice `BD+ disc: no conversion table`**: libbdplus parte, ma in `convtab/` non c'è la tabella di questo disco. Senza, libbdplus eseguirebbe da solo il programma BD+ del disco, che sui dischi più recenti fallisce e rovina l'immagine, quindi il programma passa a MakeMKV, e salta il disco se MakeMKV non è installato. Aggiungi gli aggiornamenti dell'archivio che comprendono il tuo disco, oppure installa MakeMKV 2.1.0 o successivo. Se il messaggio aggiunge `MakeMKV (libmmbd) could not open it either`, MakeMKV è installato ma non ha decifrato il disco: aprilo una volta e controlla che sia attivato (vedi [Decifratura](../README.it.md#decifratura-le-chiavi-le-porti-tu)).
- **Un DVD non compare, il log dice `encrypted (CSS) and libdvdcss is missing` o `cannot open the DVD: libdvdcss is missing`**: installa libdvdcss ([Decifratura](../README.it.md#decifratura-le-chiavi-le-porti-tu); su Windows, *Spinema - get libdvdcss* nel menu Start).
- **Chiudendo il programma mentre guardi, l'immagine resta ferma una ventina di secondi**: è il player che aspetta prima di arrendersi al file sparito (il programma si ferma in un secondo). Ferma prima il video sul dispositivo, poi il programma.
- **La riproduzione si ferma ogni pochi secondi**: il log dice se è la rete troppo lenta per quel file (allora aprilo da `Light/`) o se il disco non tiene il passo (un graffio o un'impronta: puliscilo); di più in [Rete e qualità](OPTIONS.it.md#rete-e-qualità).
- **L'immagine va a scatti**: controlla prima il Wi-Fi (5 GHz, vicino al router). Poi il log delle pipeline.
- **Un file nuovo nella cartella dei film non compare**: le cartelle vengono lette all'avvio. Riavvia il programma o il container (i lettori invece sono controllati di continuo).
- **Dopo un salto compare per qualche secondo un'animazione di caricamento, e il film riparte un po' dopo il punto scelto**: il lettore si sta spostando nel nuovo punto. [OPTIONS.it.md](OPTIONS.it.md#animazione-di-caricamento-dopo-un-salto-o-allinizio) spiega perché, e come toglierla.

## Linux

- **Inserendo il disco non succede niente**: verifica che il lettore sia quello che hai indicato (`lsblk -d -o NAME,MODEL | grep sr`), che il tuo utente possa leggerlo (`ls -l /dev/sr0`, gruppo `cdrom`) e, con Docker, che il dispositivo sia passato al container.
- **Il dispositivo non vede la cartella condivisa**: verifica che PC e dispositivo siano sulla stessa rete, e il firewall ([porte](INSTALLATION.it.md#porte-del-firewall)). Da un altro PC Linux: `smbclient -N -L //<ip-del-pc>` elenca le condivisioni.
- **La cartella condivisa chiede una password, o la rifiuta**: `sudo spinema-share status` dice come è aperta. Con `password`, entra come `spinema` (non con il tuo utente); `sudo spinema-share password` imposta una password nuova, `sudo spinema-share guest` la toglie ([OPTIONS](OPTIONS.it.md#accesso-alla-condivisione-ospite-o-password)).
- **Un film con BD+ parte ma si rovina dopo un salto**: lo decifra un MakeMKV precedente alla 2.1.0, le cui correzioni BD+ sbagliano dopo un salto (il log dice `decrypted with MakeMKV (libmmbd)`; anche `libbdplus.so.0` potrebbe essere un link a `libmmbd` di MakeMKV, una vecchia ricetta di MakeMKV). Il programma non sa distinguere le versioni di MakeMKV; aggiorna MakeMKV alla 2.1.0 o successiva.

## Windows

- **Inserendo il disco non succede niente**: il log elenca una riga `watching <unità>: insert a disc` per ogni lettore trovato all'avvio; verifica che la lettera del tuo lettore ci sia.
- **Il dispositivo non vede la cartella condivisa**: verifica che PC e dispositivo siano sulla stessa rete, e che la rete sia impostata come *Privata* (*Impostazioni → Rete e Internet*, le proprietà della rete): la condivisione file attivata dall'installer e le regole DLNA di Spinema valgono solo per le reti private. *Spinema - share* nel menu Start dice se la condivisione file è attiva e come è aperta la cartella ([WINDOWS.it.md](WINDOWS.it.md)).
- **I player DLNA non trovano Spinema**: il server DLNA parte solo con `--share dlna` o `--share both` (*Spinema* nel menu Start avvia solo la condivisione SMB). Se è avviato, un avviso del firewall di Windows per Python, annullato o lasciato senza risposta, può aver lasciato regole di *blocco* chiamate *Python*, che vincono su quelle di Spinema. Cancellale in *Windows Defender Firewall con sicurezza avanzata → Regole connessioni in entrata*.

## Segnalare un problema

[Apri una issue](https://github.com/suppressio/spinema/issues/new/choose) con il modulo **Something does not work**. Chiede la versione (`spinema --version`, su Windows `spinema.cmd --version`), il disco, il player e il log del programma intorno al problema ([dove si trova](#i-log-del-programma)). Se riesci a farlo ripetere, avvia il programma con `--debug`. Non incollare mai chiavi.
