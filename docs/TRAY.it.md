🌐 [English](TRAY.md) | **Italiano**

# L'icona nel vassoio (tray)

> Guida corrente a spinema-tray, il companion opzionale nel vassoio (#251), e a
> come contribuire un disco a TheDiscDB da lì. L'installazione è trattata in
> [INSTALLATION.it.md](INSTALLATION.it.md) (Linux) e [WINDOWS.it.md](WINDOWS.it.md);
> le opzioni che il file del tray può contenere sono in [OPTIONS.it.md](OPTIONS.it.md).

spinema-tray è un'icona accanto all'orologio: avvia e ferma Spinema, mostra cosa
fa il lettore, espelle il disco e apre la pagina del disco su
[TheDiscDB](https://thediscdb.com). Non tocca mai il lettore né la condivisione:
legge un file di stato che Spinema avviato tiene aggiornato, e si limita ad
avviare e fermare il programma. Senza di lui, Spinema funziona uguale dalla sua
scorciatoia.

## Avviare il tray

**Linux.** Dopo l'installazione ([`.deb`](INSTALLATION.it.md) oppure
`install.sh --tray`), il menu delle applicazioni ha la voce "Spinema tray"; il
comando è `spinema-tray`. Per averlo a ogni accesso, copia il suo launcher
nella cartella di autostart (su tua scelta, mai fatto per te):

```bash
cp /usr/local/share/applications/spinema-tray.desktop ~/.config/autostart/
```

GNOME mostra gli indicatori delle applicazioni solo con l'estensione
AppIndicator installata (su Debian e Ubuntu:
`gnome-shell-extension-appindicator`); KDE Plasma e gli altri desktop la
mostrano da sola.

**Windows.** L'[installer](WINDOWS.it.md) aggiunge una scorciatoia "Spinema
tray" al menu Start (`pythonw.exe`, quindi senza finestra di console). In una
sua pagina l'installer chiede se il tray deve partire all'accesso: la casella è
deselezionata, e solo una spunta crea la scorciatoia nella cartella Startup.
Né la pagina del tray né le altre cambiano qualcosa in un'installazione silenziosa.

## L'icona e i suoi stati

L'icona è il disco di Spinema, disegnata dal programma stesso:

| Stato | Icona |
|---|---|
| Spinema non avviato | disco grigio |
| Avviato, nessun disco nel lettore | disco a colori |
| Lettura di un disco | disco a colori, pallino giallo |
| Disco pronto | disco a colori, pallino verde |
| Errore su un disco | disco a colori, pallino rosso |
| Opzioni cambiate, Spinema non ancora riavviato | un "!" arancione alto, a sinistra, sopra uno qualsiasi degli stati qui sopra |

Il tooltip mostra la stessa riga del titolo nel menu: "Spinema non è avviato",
il titolo del disco, "Lettura del disco..." o l'errore.

## Il menu

| Voce | Cosa fa |
|---|---|
| titolo | Il titolo del disco, oppure lo stato qui sopra. Non cliccabile. |
| Apri su TheDiscDB / Aggiungi questo disco a TheDiscDB | Apre la pagina del disco su TheDiscDB (vedi sotto). Solo con un disco nel lettore. |
| Avvia Spinema / Ferma Spinema | Avvia Spinema tramite il tray, o ferma quello avviato dal tray. Se Spinema è stato avviato a mano, la voce diventa "Avviato altrove" e non avvia una seconda copia. |
| Riavvia Spinema | Ferma e riavvia; solo per uno Spinema avviato dal tray. Dopo una modifica alle opzioni diventa "! Riavvia (necessario per le nuove opzioni)". |
| Espelli disco | Chiede al lettore di espellere il disco; mentre Spinema lo sta ancora leggendo, il lettore può rifiutare. |
| Opzioni | Un sottomenu che imposta le opzioni più usate (vedi sotto). |
| Mostra output / Nascondi output | Apre e chiude la finestra del log (vedi sotto). |
| Esci | Ferma Spinema se è del tray, poi chiude il tray. |

Dopo "Ferma Spinema", se il programma non si chiude perché il lettore è
bloccato in lettura, il titolo del menu e il tooltip dicono "Spinema non si
chiude: il lettore è bloccato in lettura" finché il programma non esce. La
voce "Ferma Spinema" resta cliccabile per riprovare. Lo stesso avviso viene
scritto nel log di Spinema, così è anche nella finestra dell'output
("Mostra output").

## Il menu Opzioni

Il sottomenu Opzioni imposta le opzioni di Spinema più usate. Le sue voci e
`options.txt` sono la stessa cosa: una scelta nel menu riscrive la riga di
quell'opzione nel file, e una riga scritta a mano compare nel menu entro un
paio di secondi.

| Voce | Opzione ([OPTIONS.it.md](OPTIONS.it.md)) |
|---|---|
| Condivisione Samba, Condivisione DLNA | `--share`; una delle due resta sempre attiva |
| Cerca su TheDiscDB | `--lookup` |
| Lingue per file: Una per file / Tutte in un file / Entrambi | `--audio-files` |
| Lingue audio | `--audio-lang` |
| Sottotitoli | `--subs` |
| Copie Light, Copie Heavy | `--light` / `--no-light`, `--heavy` |
| Opzioni avanzate... | apre la finestra delle opzioni avanzate (sotto) |

Gli elenchi delle lingue sono corti apposta: "Tutte" ("Tutti" e "Nessuno" per i
sottotitoli), la lingua del sistema, l'inglese, le lingue già scelte e tutte le
lingue di tutti i dischi che Spinema ha aperto, anche quelle che ora non sono
offerte. La tray le tiene in `seen-languages.json`, accanto al file di stato:
una lingua vista una volta resta nel menu. Le lingue del disco nel lettore
hanno il simbolo del disco (◉), così tra tante vedi quali ha questo disco. Su un
disco con varianti regionali sono elencate le lingue di ogni variante. Spunta
una lingua e Spinema riproduce la variante che la contiene. Per avere una
lingua di un disco nuovo, inseriscilo, apri il menu e spuntala.

Un'opzione cambiata vale dal riavvio di Spinema: fino ad allora l'icona mostra
il "!" arancione e la voce di riavvio lo dice. Con Spinema fermo non c'è niente da
riavviare: il prossimo avvio legge il file.

## Il file delle opzioni e i log

"Opzioni avanzate..." apre una finestra con le opzioni che non rientrano nel
menu: encoder (`--encoder`), profondità dei sottotitoli 3D (`--sub-depth`),
animazioni di caricamento (`--loader`, `--loader-3d`), porta DLNA/HTTP
(`--http-port`), cartella dei dischi (`--mount`), log (`--log`, `--log-file`,
`--debug`). Che cosa fa ognuna è in [OPTIONS.it.md](OPTIONS.it.md).

Un valore sbagliato viene segnalato in fondo alla finestra, con il nome del
campo, e finché c'è non si può salvare.

Menu e finestra scrivono lo stesso file, `options.txt`, nella cartella delle
impostazioni dell'utente (`~/.config/spinema/` su Linux, `%APPDATA%\spinema\`
su Windows): un'opzione per riga. Cambiano solo le righe delle opzioni
modificate; i commenti (`#`) e le altre opzioni restano come sono. Un'opzione
riportata al suo valore predefinito viene tolta, insieme a un commento sulla sua
riga. `--lookup` è presente per impostazione predefinita.

Il file si può anche modificare a mano. Una riga che Spinema rifiuta gli
impedisce di partire: il motivo è in `spinema-console.log`, accanto al log di
Spinema (`~/.local/state/spinema/` su Linux, `%LOCALAPPDATA%\spinema\` su
Windows). Se riguarda un'opzione della finestra, si corregge anche da lì.

"Mostra output" apre una piccola finestra scura con il log di Spinema, gli
stessi file che apriresti a mano. Chiuderla lo nasconde soltanto.

## Contribuire un disco a TheDiscDB

Con un disco nel lettore, la voce del menu apre
`https://thediscdb.com/search/disc?dischash=<l'hash del contenuto del disco>`
nel browser:

1. Se TheDiscDB conosce il disco, questa è la sua pagina: niente da fare.
2. Se non lo conosce, il sito propone **"Submit this disc"**. TheDiscDB chiede
   al browser di leggere la cartella del disco (Chrome e Edge lo supportano);
   la scansione avviene interamente dal lato del sito — l'URL che Spinema ha
   aperto porta solo l'hash del contenuto, e da qui in poi Spinema non c'entra
   più nulla.
3. Accedi con un account GitHub, controlla ciò che il sito propone, invia. Il
   disco viene riveduto come ogni contributo TheDiscDB; una volta accettato,
   `--lookup` e il tray lo trovano al prossimo inserimento.

L'hash identifica il disco dal suo contenuto (la dimensione dei suoi file di
stream), quindi non contiene titoli né nulla di personale;
[OPTIONS.it.md](OPTIONS.it.md#ricerca-online-degli-episodi) descrive come viene
calcolato.
