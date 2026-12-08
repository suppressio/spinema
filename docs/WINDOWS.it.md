🌐 [English](WINDOWS.md) | **Italiano**

# Spinema su Windows

> Guida per l'utente, aggiornata (installer Windows, in sviluppo per la v1.8): cosa cambia l'installer sul PC per condividere i dischi in rete, come tornare indietro, aggiornare e disinstallare. Installare e avviare Spinema: il [README](../README.it.md#installare-su-windows). La pagina *Network share* dell'installer porta qui.

Torna al [README](../README.it.md).

## La condivisione di rete

Gli altri dispositivi della rete (gli occhiali, un visore, una TV) leggono i dischi dalla cartella `C:\Program Files\Spinema\share`, condivisa come `\\<nome del PC>\Spinema`. Windows decide chi può leggere una cartella condivisa con due impostazioni dell'intero PC, entrambe in *Impostazioni → Rete e Internet → Impostazioni di rete avanzate → Impostazioni di condivisione avanzate*:

- **Condivisione file e stampanti**: se questo PC condivide cartelle, per ogni tipo di rete (privata, pubblica).
- **Condivisione protetta da password**: attiva, un dispositivo deve entrare con un account di questo PC; disattivata, chiunque sia in rete legge ogni cartella condivisa con *Everyone*, senza password (Windows lo fa con il suo account *Guest*).

La pagina *Network share* dell'installer mostra entrambe e offre tre scelte.

| Scelta | Cosa cambia sul PC |
|---|---|
| **Keep this PC's sharing as it is** (predefinita) | Nient'altro che la nuova condivisione in sola lettura `Spinema`. I dispositivi la leggono come già funziona questo PC: da ospiti se la condivisione protetta da password è disattivata, altrimenti entrando con un account di questo PC. Possibile solo con la condivisione file attiva per le reti private. |
| **Accesso guest (senza password)** | Condivisione protetta da password **disattivata per tutto il PC**: l'account Guest viene attivato, quindi ogni cartella del PC condivisa con *Everyone* diventa leggibile senza password, non solo quella di Spinema. Condivisione file attivata per le reti private. |
| **Condivisione protetta da password** | Condivisione protetta da password **attiva per tutto il PC** (account Guest disattivato), e un utente locale `spinema` con la password che scegli, usato solo dalla rete: non può accedere a questo PC. I dispositivi entrano come `spinema`. Condivisione file attivata per le reti private. |

In ogni caso la condivisione è in sola lettura, e il media server di Spinema (DLNA, TCP 8201 e UDP 1900) passa dal firewall di Windows solo sulle reti private.

## Cambiare dopo

*Spinema - share* nel menu Start apre una finestra PowerShell come amministratore e mostra cosa è impostato ora. Scrivi uno di questi comandi, nella stessa finestra:

```powershell
& "C:\Program Files\Spinema\tools\spinema-share.ps1" follow     # segue la condivisione del PC com'è
& "C:\Program Files\Spinema\tools\spinema-share.ps1" guest      # tutto il PC ad accesso guest
& "C:\Program Files\Spinema\tools\spinema-share.ps1" password   # tutto il PC a condivisione protetta da password
& "C:\Program Files\Spinema\tools\spinema-share.ps1" restore    # le impostazioni del PC come prima di Spinema
```

Un cambio chiude ciò che i dispositivi hanno aperto sulla condivisione: uno a metà film deve riaprirla, con la nuova scelta.

## Aggiornare

Prima ferma Spinema (chiudi la sua finestra), poi esegui l'installer della versione nuova: sostituisce il programma e rimette le regole del firewall. La sua pagina *Network share* parte dalla scelta che corrisponde al PC com'è adesso. Se i dispositivi entrano come `spinema`, tieni *Change the whole PC to password protected sharing* e scrivi di nuovo la password (la stessa o una nuova): *Keep this PC's sharing as it is* toglierebbe l'utente `spinema`.

## Disinstallare

Il disinstallatore rimuove la condivisione, l'utente `spinema` e le regole del firewall. Le impostazioni di condivisione del PC restano come sono: se Spinema le aveva cambiate, le elenca e chiede se rimetterle com'erano prima di Spinema (predefinito: no). Una disinstallazione silenziosa (`/S`) non le cambia mai.

Restano sul PC anche: WinFsp (può servire ad altri programmi; se non serve, toglilo da *Impostazioni → App*), le tue chiavi in `%APPDATA%\aacs\` e `%APPDATA%\bdplus\`, e il log in `%LOCALAPPDATA%\spinema\`.
