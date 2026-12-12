# Da verificare sull'hardware reale

Aggiornato al 2026-12-09. Tutto quello che sta sotto è scritto e superato dai test automatici (simulatore, `nmcli` e libgphoto2 finti),
ma **non ancora confermato su Z50II + Raspberry Pi 3A+**. Spunta e annota l'esito quando lo provi.

## Già confermato sull'hardware
- [x] Controllo via USB (live view, scatto, impostazioni)
- [x] Bridge sul Raspberry Pi, installazione, token
- [x] Velocità del live view via Wi-Fi attraverso il bridge: ottima
- [x] Riconnessione dopo spegnimento/scollegamento della camera
- [x] Click sull'immagine per l'autofocus (dopo la correzione della griglia 6000x4000)
- [x] Hotspot `CameraDeck-Setup` e cambio di rete dalla pagina web
- [x] RAW + JPEG: dopo il riavvio del servizio lo scatto funziona
- [x] Interfaccia web sulla rete Wi-Fi: Chrome su Mac (tutto, live view compreso) e Chrome su iPhone (live view dopo la correzione dello stream `octet-stream`)

## Scatto e qualità
- [ ] RAW + JPEG con download: sul PC arriva il `.JPG` (non il `.NEF`)? Sulla scheda ci sono tutti e due i file?
- [ ] RAW + JPEG: quanto tempo in più impiega lo scatto (attesa del JPEG fino a 8 s)? Pesa nel timelapse?
- [ ] Tutte e sette le voci del menu Qualità dell'app producono sulla camera quella giusta (Basic, Normal, Fine, RAW, RAW+Basic, RAW+Normal, RAW+Fine)
- [ ] Solo RAW con download attivo: il file non viene scritto sulla scheda (target "Internal RAM"). **Rischio:** se il download fallisce la foto è persa. Valutare l'opzione "PC + scheda"
- [ ] Le qualità con stella (★) della camera non sono raggiungibili dalla libreria: confermare che non servano
- [ ] Bracketing e timelapse in RAW via Wi-Fi: tempi di trasferimento reali (un NEF pesa 25-30 MB)

## Autofocus
- [ ] Il riquadro dell'app e quello sul display della camera coincidono per click ai quattro angoli e al centro (la griglia 6000x4000 è una stima a occhio; il JPEG di anteprima potrebbe avere un rapporto d'aspetto diverso dal 3:2 della griglia)
- [ ] Con area AF su Auto/Ampia il click viene ignorato dalla camera? (serve Punto singolo)
- [ ] AF su soggetto in movimento: l'AF-S non segue, la camera non espone AF-C da remoto

## Focus peaking
- [ ] Le soglie (ripidità 0,5, contrasto minimo 22) su JPEG reali: macchie rosse da rumore ad ISO alto? Troppo severo/largo?
- [ ] Costo CPU del peaking a 960 px sul PC reale (misurato ~19 ms su macchina di sviluppo)

## Wi-Fi del Raspberry Pi
- [ ] **Hotspot non visibile nell'altro posto:** causa ignota. Alla prossima occasione: `journalctl -u cameradeck-wifi-setup -b --no-pager | tail -40` (o `-b -1` dopo un riavvio)
- [ ] Password sbagliata nella pagina: l'hotspot torna da solo dopo circa un minuto e la pagina mostra l'errore
- [ ] La pagina di setup si apre da sola sull'iPhone (portale captive, redirect DNS `address=/#/10.42.0.1`)? Altrimenti `http://10.42.0.1/`
- [ ] Reinserire una rete già nota crea un profilo doppio (`NomeRete 1`)? Innocuo, ma da controllare con `nmcli connection show`
- [ ] Le reti vecchie restano salvate dopo un cambio (il codice non le cancella; verificare con `nmcli connection show`)
- [ ] Dopo il cambio di rete il nome `cameraserver.local` si risolve dal PC (mDNS) o serve l'IP?
- [ ] CPU del servizio `cameradeck-wifi-setup`: 21,9 s in 17 min con controllo ogni 3 s è troppo per un 3A+; portare il controllo a ~10 s da online
- [ ] Hotspot "per tutta la sessione": una volta aperto non si spegne da solo (nemmeno dopo ore senza dispositivi) finché non scegli una rete o riavvii il Pi. Verificare lasciando la web UI aperta oltre 10 minuti
- [ ] Con il router spento al riavvio il Pi resta in hotspot e non ritenta le reti note (di proposito); per rientrare scegli la rete dalla pagina o riavvia con il router acceso
- [ ] Il nome della Wi-Fi mostrato in alto nell'app corrisponde alla rete reale; si aggiorna solo alla connessione (non durante la sessione)
- [ ] Istruzioni `nmcli` dell'hotspot permanente nel README (modalità precedente): mai provate

## Errori e messaggi
- [ ] Camera scollegata dal Pi: l'app mostra `the bridge answers, but it has no camera: no camera found on USB…`? (coperti i codici -105 e -52 di libgphoto2; la tua versione potrebbe usarne un altro)
- [ ] Un errore di scatto indica il passo (`capture failed at shutter release` oppure `at download`)

## Finestra Wi-Fi dell'app (nuova)
- [ ] Il pulsante in barra apre la finestra con le reti visibili e la potenza del segnale
- [ ] Cambio verso una rete già nota e verso una nuova con password
- [ ] Il Pi esce davvero dalla rete corrente e il PC lo ritrova dopo essersi spostato sulla stessa rete
- [ ] Il permesso di `nmcli` per l'utente del servizio è sufficiente per cambiare rete dal bridge. L'installer aggiunge `/etc/sudoers.d/cameradeck-nmcli` (solo `nmcli`, validato con `visudo`): controllare che il file esista (`sudo ls -l /etc/sudoers.d/cameradeck-nmcli`) e che il cambio funzioni davvero. Se polkit non basta e `sudo -n` fallisce, l'errore di `nmcli` compare nella finestra
- [ ] Cambio verso una rete **salvata** fuori portata: l'app mostra l'errore e il Pi torna alla rete precedente
- [ ] Password sbagliata su rete nuova: il profilo errato viene cancellato (`nmcli connection show`) e il Pi torna alla rete di prima
- [ ] Se il cambio lascia il Pi senza rete per più di 45 s, compare `CameraDeck-Setup` (rete di sicurezza)
- [ ] La scansione manuale ("Scan") non rovina il live view (la scheda radio è una sola; si aspetta qualche scatto di latenza)
- [ ] I valori di segnale in percentuale sono plausibili rispetto all'app del telefono (barre verde ≥ 60, ambra ≥ 35, rosso sotto)
- [ ] La finestra si aggiorna da sola ogni 10 s senza bloccare l'interfaccia; "out of range" per le reti salvate non visibili
- [ ] Rischio noto: la password della rete nuova viaggia in HTTP semplice sulla rete locale (protetta solo dal token)
- [ ] **Add network…** (rete nuova o nascosta): "Save" salva senza cambiare rete e il Pi non si sposta; la rete compare come "Saved / out of range" (`nmcli connection show`)
- [ ] "Save and switch now" su una rete nascosta con password: il Pi la raggiunge (profilo con `802-11-wireless.hidden yes`)
- [ ] Reinserire il nome di una rete già salvata aggiorna la password senza creare un doppione (`NomeRete 1`)
- [ ] Rete aperta (senza password) aggiunta e raggiunta
- [ ] **Password Wi-Fi nel registro:** una versione precedente la scriveva in chiaro (`sudo … nmcli … password …`). Dopo l'aggiornamento: (a) cambia la password della rete interessata, (b) pulisci il registro (`sudo journalctl --rotate && sudo journalctl --vacuum-time=1s`), (c) dopo un cambio rete controlla che `sudo journalctl -n 50 --no-pager | grep -i password` non mostri più la password
- [ ] L'helper esiste e funziona: `ls -l /usr/local/lib/cameradeck/nm-helper` (root, 755), `sudo -l` mostra solo quel programma, `/etc/sudoers.d/cameradeck-nmcli` non esiste più
- [ ] "Save and switch now" su una rete appena comparsa (non ancora in cache): il Pi la raggiunge al primo tentativo (non più `No network with SSID … found`)
- [ ] Il permesso su `nmcli` basta anche per `connection add` / `connection modify` (come per il cambio rete; altrimenti il messaggio d'errore compare nella finestra)
- [ ] Cambio rete fallito: la finestra mostra il motivo ("The Pi could NOT join…") entro un paio di minuti, e il Pi risulta tornato sulla rete precedente. Il motivo è anche nel log: `journalctl -u cameradeck-bridge -n 30 --no-pager | grep wifi`
- [ ] "Save" da solo non sposta il Pi (comportamento voluto di NetworkManager); il messaggio lo dice
- [ ] Non coperto: reti WPA-Enterprise e WPA3-SAE (solo WPA/WPA2 con password e reti aperte)

## Interfaccia web (nuova)
- [ ] Live view della web: fps reali sul telefono (mostrati in basso a sinistra) e su Safari, se lo usi
- [ ] Su iPhone: il tocco per l'AF funziona; il pinch-zoom non fa scorrere la pagina
- [ ] Lo scatto dalla web lascia la foto **sulla scheda** (nessun download) e serve la scheda nella camera
- [ ] Autofocus a tocco dalla web: il riquadro ambra e quello sul display della camera coincidono
- [ ] Impostazioni (tempo, ISO, qualità...) con i nomi corretti della Z50II, anche dalla web
- [ ] Timelapse sul Pi: continua con il telefono bloccato o la pagina chiusa; al ritorno la barra mostra l'avanzamento
- [ ] Bracketing dalla web: il valore di compensazione originale viene ripristinato
- [ ] Web aperta insieme all'app desktop: la camera risponde a entrambe, quanti fps restano a ciascuna
- [ ] Su `CameraDeck-Setup` (hotspot): la pagina web si apre a `http://10.42.0.1:8080/`
- [ ] Lo scatto durante lo stream non fa perdere la live view (il lettore dei fotogrammi la riattiva da solo)
- [ ] Chiudendo la pagina la camera esce dalla live view (non resta accesa a consumare batteria)
- [ ] Carico sul Pi 3A+ con 1 e con 2 browser aperti (CPU, `top`)
- [ ] Peaking e istogramma nel browser: velocità su un telefono vero (calcolo in JavaScript a 640 px)

## Riconoscimento uccelli (app desktop)
- [ ] `pip install onnxruntime` e "Download detection model" funzionano sul tuo PC; il riquadro verde compare sugli uccelli nel live view (anche solo inquadrando una foto o uno schermo)
- [ ] Con uccelli veri a distanza reale: quanto piccolo può essere perché lo riconosca (regola "Minimum size")? Falsi allarmi (foglie, rami, ombre)?
- [ ] Velocità: la finestra resta fluida con il rilevamento acceso (6 analisi al secondo); CPU del PC
- [ ] **"Autofocus on the bird" attivo:** il punto AF cade al centro del riquadro dell'uccello (stessa mappatura del click-AF, griglia 6000x4000) e la camera mette a fuoco lì prima di OGNI foto
- [ ] **"Camera decides" (solo autofocus, nessuna area):** con la camera su AF-area Auto e rilevamento Animali, il comando di messa a fuoco ricevuto dal PC porta il fuoco sull'occhio? **Non so se la Z50II usa il rilevamento soggetto quando l'AF viene comandato dal PC**; se non lo usa, questa modalità metterà a fuoco al centro o dove decide la camera
- [ ] Serie di più foto: il fuoco segue l'uccello che si sposta tra una foto e l'altra (il punto cambia a ogni foto); quanto tempo aggiunge ogni messa a fuoco
- [ ] Il centro del riquadro non è l'occhio: valutare sulle foto vere se la nitidezza sul soggetto basta, o se serve altro (la "camera decide" con rilevamento soggetto è stata tolta: non so se funzionasse da remoto)
- [ ] **Opzione disattivata:** il programma non manda nessun comando di fuoco; un clic sul live view sceglie il punto e resta segnato (riquadro tratteggiato); le foto del rilevamento usano quel punto
- [ ] Con l'opzione disattivata la camera, allo scatto, rimette a fuoco nel punto scelto da te (comportamento dell'AF della camera): confermare
- [ ] Sequenza allarme, fuoco, scatto: tempi reali, e se la messa a fuoco ha finito prima dello scatto
- [ ] Scatti multipli (1-10): la camera li regge senza errori
- [ ] L'immagine di rilevamento ha data e ora leggibili ed è salvata anche con "Download pictures" spento; cartella e nomi `bird_AAAAMMGG_HHMMSS_mmm.jpg`
- [ ] **Il PC non si sospende** con il rilevamento acceso (lascialo inattivo più del tempo di sospensione): `systemd-inhibit --list` mostra "Camera Deck" mentre è acceso e non più dopo averlo spento. Su Ubuntu anche `gnome-session-inhibit`. (Provato in questo ambiente solo con strumenti simulati: qui non c'è logind)
- [ ] Il blocco sparisce se l'app viene chiusa di colpo (`kill -9`): nessun processo `systemd-inhibit` rimasto
- [ ] Il timer di standby della Z50II e il limite di tempo del live view sono su "nessun limite": il live view non si ferma da solo durante una lunga attesa
- [ ] Il suono si sente sul tuo PC (prova col pulsante Test); con il tuo file WAV
- [ ] "Pause after a bird": un uccello fermo sul ramo non fa scattare di continuo
- [x] Foto di prova `tests/data/images.webp` (pettirosso): riconosciuto con 0,85; il ramo secco in alto a sinistra viene scambiato per un uccello con 0,64 (falso positivo). Per questo la certezza minima predefinita è 70 %
- [ ] Falsi positivi su rami, foglie e ombre con la camera vera: se sono troppi, passare a un modello più grande (YOLOX-s, più preciso, più lento)

## Nuova interfaccia (desktop e telefono)
- [ ] Desktop: barra laterale, pannelli per funzione, striscia scatti, barra con valori grandi: tutto leggibile alla tua risoluzione e con il tema/font reali del tuo sistema (Noto Sans / DejaVu non sono garantiti)
- [ ] Desktop: pannello "non collegata" e fascia d'errore con le tre cause (nessuna camera sul Pi, bridge non raggiungibile, token) e il pulsante Riprova
- [ ] Desktop: la pagina Uccelli entra nella finestra alla tua altezza (altrimenti scorre); gli interruttori e i cursori si usano bene con il mouse
- [ ] Modalità mirino (tasto V, Esc per uscire): a tutto schermo, i pannelli non coprono il soggetto, il menu dei valori di esposizione si apre sopra il pulsante, il tasto Spazio scatta, il clic sull'immagine mette a fuoco
- [ ] Modalità mirino con due monitor / HiDPI: posizioni dei pannelli corrette dopo il cambio di dimensione
- [ ] Telefono (iPhone): barra in basso, tocco sui valori, tasto di scatto, foglio impostazioni con le cinque schede; il foglio non sposta la pagina; la barra non finisce sotto la barra di Safari/Chrome
- [ ] Telefono: scheda Wi-Fi: elenco, cambio di rete con password; l'elenco si vede solo con NetworkManager sul Pi (altrimenti messaggio d'errore)
- [ ] Telefono in orizzontale: layout utilizzabile (la barra occupa 300 px: valutare)
- [ ] L'immagine su telefono verticale è mostrata intera con bande nere: accettabile, o preferisci ritagliata a pieno schermo?

## Limiti noti (non risolvibili con questa libreria)
- Wi-Fi diretto camera-PC (PTP/IP): la Z50II espone solo il trasferimento file, niente scatto né live view. La via wireless è il Pi.
- `focusmode` (AF-S/AF-C) è in sola lettura via PTP: si imposta sulla camera.
- libgphoto2 del Pi è vecchia: non conosce la Z50II (usa il driver PTP generico) e sbaglia i nomi della qualità; la tabella di correzione è nel codice.
