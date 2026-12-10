# Zabbix Talk

Zabbix Talk integra un modulo di configurazione nel frontend Zabbix e un bridge Telegram locale per notifiche e operazioni sugli incidenti.

Le slice #1–#8 e lo stile Telegram #16 sono integrate. La slice [#7](https://github.com/Capobuf/Zabbix-Talk/issues/7) aggiunge lo snooze condiviso del singolo incidente nella destinazione Telegram. Il comportamento corrente è descritto in fondo; le sezioni delle slice precedenti documentano anche le rispettive prove storiche.

La [slice #8](https://github.com/Capobuf/Zabbix-Talk/issues/8) aggiunge esclusione e riattivazione del singolo trigger, conferma Telegram, motivazione tramite campo di risposta nativo e pagina **Controlli esclusi**.

## Riferimenti di progetto

- [Specifiche v0.10 — sintesi temporanea; copia integrale ancora da importare](docs/Zabbix-Talk-Specifica-v0.10.md)
- [Demo UI/UX indicativa (HTML completo)](docs/Zabbix-Talk-Demo-UI-UX.html)
- [Documentazione ufficiale dei moduli Zabbix 7.4](https://www.zabbix.com/documentation/7.4/en/devel/modules/tutorials/module)
- [Regole di lavoro per l'agent](AGENTS.md)
- [Skill UI/UX per frontend Zabbix](.agents/skills/zabbix-frontend-ux/SKILL.md)

## Navigazione frontend

Il modulo usa una navigazione orizzontale nativa, senza nuove dipendenze:

- **Panoramica**: stato essenziale di bridge, bot, destinazioni, conflitti e notifiche, con collegamenti alle configurazioni.
- **Destinazioni**: tabella delle destinazioni registrate, collegamento tramite comando Telegram, creazione esplicita di topic, associazioni dei gruppi host e scelte per i conflitti. I gruppi non associati e l’anteprima degli altri host sono espandibili.
- **Notifiche**: severità, politica corrente 24/7 e stato reale delle risorse gestite. Gli identificativi tecnici sono espandibili.
- **Controlli esclusi**: ricerca dei trigger esclusi da Telegram, stato riletto da Zabbix e riattivazione con conferma.
- **Impostazioni**: token del bot, verifica della connessione e diagnostica del bridge.
- **Collaudi**: destinazione selezionata e prove distinte Telegram, Webhook ed evento PROBLEM/RECOVERY; eventi, ricevute e audit sono nei dettagli avanzati.

Destinazioni e Notifiche condividono un unico form: il passaggio tra queste due sezioni conserva le modifiche locali. **Salva destinazioni e notifiche** invia sempre associazioni, scelte per host e severità, con la stessa conferma e lo stesso provisioning precedenti. Per uscire con modifiche non salvate viene mostrato l’avviso del browser. Anteprima e salvataggio conservano anche la sezione nell’URL; le altre operazioni ritornano alla sezione di origine con il feedback nativo. I ritorni firmati di Zabbix conservano CSRF e non vengono interpretati come salvataggi vuoti.

Percorsi relativi al frontend `/zabbix/`: `zabbix.php?action=zabbix.talk.overview&section=overview`, `zabbix.php?action=zabbix.talk.destinations&section=destinations`, `zabbix.php?action=zabbix.talk.destinations&section=notifications`, `zabbix.php?action=zabbix.talk.overview&section=settings`, `zabbix.php?action=zabbix.talk.overview&section=tests`. Le sezioni storiche sotto documentano le prove delle slice precedenti, con la navigazione dell’epoca.

Anteprima approvata il 28 ottobre 2026. Verificati sul frontend reale il salvataggio da Notifiche senza perdita di associazioni, scelte per host, severità, ID delle risorse o host di prova; il mantenimento dei dati dopo anteprima ed errore per mancata conferma; l’aggiornamento dello stato senza perdere il token non inviato; i ritorni alla sezione corretta e il rifiuto dei POST senza CSRF. Le cinque schermate sono state controllate a 1366 px con tema chiaro e a 1024 px con il foglio di stile scuro nativo, senza scorrimento orizzontale della pagina. Nessun nuovo messaggio Telegram o evento di prova generato durante questa rifinitura.

## Struttura

- `frontend/`: modulo PHP nativo del frontend Zabbix.
- `bridge/`: health endpoint, Webhook autenticato, long polling e controllo Telegram, Python senza dipendenze esterne.
- `scripts/`: installazione/aggiornamento idempotente e rollback sulla VM.
- `systemd/`: servizio con utenza dedicata e privilegi minimi.

## Verifica Zabbix 8.0.0 — 8 novembre 2026

Verificati server **8.0.0**, revisione **c81e276e505** (build del 4 novembre 2026, pacchetto `2:8.0.0-1+ubuntu24.04`), frontend/API **8.0.0** e PHP **8.3.6** sia Apache sia CLI. Non è una build `devel`; questa prova non certifica altre versioni 8.x. Le prove 7.4.15 riportate sotto restano storiche.

- Il confronto delle risorse normalizza in memoria, su entrambi i lati, soltanto le aggiunte verificate in 8.0: modalità proxy migrate a **0**, redirect, dispositivi e nuove voci UI/azioni del ruolo. I valori già presenti restano confrontati; una GET non risalva `observed`.
- I nuovi trapper di collaudo ammettono esplicitamente l’IP HTTP nativo dell’operatore e i loopback locali, necessari anche al controllo dell’origine in 7.4. Con client IP `172.16.100.7`, verificati il rifiuto del default `{$TRAPPER.ALLOWED_HOSTS}` (`127.0.0.1,::1`) e l’accettazione della lista stretta. La fixture preesistente, migrata a `0.0.0.0/0,::/0`, è stata conservata con il suo storico; nessuna macro globale modificata.
- Superati `php tests/notifications.php` (snapshot 7.4/8.0, permessi e campi protetti, payload fixture), lint dei PHP modificati e **39 test** Python (i 38 preesistenti più la regressione snooze). Navigazione, CSRF e aggiornamento parziale della pagina verificati senza errori PHP/JS osservati. Due salvataggi riusano tutti gli ID; una vera modifica dell’Action blocca ancora il salvataggio.
- Corretto anche un difetto Telegram preesistente emerso nel collaudo: lo snooze personalizzato distingue i thread ordinari dai topic tramite `is_topic_message`, conservando i controlli su account, destinazione e messaggio originale. Superati anche i **46 test** dell’anteprima locale.
- Nel gruppo Telegram di prova verificato **test-bot**: Webhook separato → messaggio **17**; host isolato **10818**, item **75495**, trigger **34604**, PROBLEM **14102** → Action **15** → bridge → messaggio **14**. ACK reale dell’operatore (**acknowledgeid 25**, `action=6`, utente tecnico 5) confermato in Zabbix e sul messaggio; snooze reale di **1 minuto** dopo la correzione; RECOVERY **14103** confermato sullo stesso messaggio **14**, senza nuovo messaggio durante lo snooze. Evento lasciato risolto. Il primo tentativo, contemporaneo alla rotazione del token durante il salvataggio, è stato rifiutato; riuscito dopo la fine dei salvataggi.

Il collaudo della compatibilità 8.0 ha usato l’anteprima locale della #8 (ruolo Admin e sei metodi API già presenti); il fix di compatibilità non ha ampliato i permessi. La nuova registrazione del widget **Scatter plot**, modulo **35**, accesso **0**, è stata accettata puntualmente nello snapshot con autorizzazione dell’operatore, senza ignorare genericamente nuovi moduli.

Limiti: prova live in un supergruppo senza topic; topic e promemoria a scadenza verificati con API controllate. Nessun nuovo collaudo reale su 7.4.

Sorgenti verificati: [migrazioni 8.0.0](https://github.com/zabbix/zabbix/blob/8.0.0/src/libs/zbxdbupgrade/dbupgrade_7050.c), [ruoli 8.0.0](https://github.com/zabbix/zabbix/blob/8.0.0/ui/include/classes/api/services/CRole.php), [history.push 8.0.0](https://github.com/zabbix/zabbix/blob/8.0.0/src/zabbix_server/trapper/trapper_history_push.c), [messaggi Telegram e topic](https://core.telegram.org/bots/api#message).

## Installazione e sviluppo

La VM Zabbix è anche l'ambiente di sviluppo. Rilevamenti del 26 ottobre 2026:

| Componente | Valore rilevato |
| --- | --- |
| Zabbix server / frontend | 7.4.15 |
| PHP | 8.3.6, modulo Apache, estensione cURL disponibile |
| Python | 3.12.3, sole librerie standard |
| Web server | Apache 2.4.58, processi PHP come `www-data` |
| Frontend reale | `/usr/share/zabbix/ui`, alias Apache `/zabbix` in `/etc/zabbix/apache.conf` |
| Checkout di sviluppo | `/opt/zabbix-talk`, proprietario `super:super` |
| Link del modulo | `/usr/share/zabbix/ui/modules/zabbix-talk` → `/opt/zabbix-talk/frontend` |
| Bridge | `zabbix-talk.service`, utenza/gruppo `zabbix-talk`, shell `nologin` |
| Health | `http://127.0.0.1:8765/health` |

Accesso LAN: `http://172.16.100.7/zabbix/`. Apache configura anche `https://zabbix.nirolabel.it/zabbix/`, con certificato valido sulla VM; durante il lavoro il nome DNS non si risolve dalla VM. La topologia non richiede modifiche al codice core Zabbix né riavvii di Apache o Zabbix server.

Solo `frontend/` è collegato alla webroot. `/etc/zabbix-talk` è riservata alla configurazione (`root:zabbix-talk`, `0750`); `/var/lib/zabbix-talk` allo stato (`zabbix-talk:zabbix-talk`, `0750`). Host e porta health sono fissi. La configurazione Telegram (token, identità bot, destinazione, offset del polling e ultimo test) è salvata atomicamente in `/var/lib/zabbix-talk/telegram.json`, proprietario `zabbix-talk`, modo `0600`. Il token non è restituito alla UI. Non inserire segreti nel checkout o nel frontend. L'utenza web non ha accesso alle due directory; il bridge può scrivere nella directory di stato, nella directory runtime e nei percorsi temporanei privati concessi da systemd. Il frontend accede al controllo tramite `/run/zabbix-talk/control.sock`, modo `0660`, gruppo `www-data`; le operazioni di controllo non sono esposte su TCP. Il solo endpoint di notifica `POST http://127.0.0.1:8765/notify` richiede una chiave locale, conservata in `/var/lib/zabbix-talk/channel.key` (modo `0600`) e nella macro globale segreta Zabbix `{$ZABBIX_TALK_CHANNEL_KEY}`; il Media Type contiene soltanto il riferimento alla macro. Il token bot resta esclusivamente nel bridge. Le ricevute persistono in `/var/lib/zabbix-talk/notifications.sqlite3`, nella stessa directory privata. Il servizio appartiene anche al gruppo `www-data` per assegnare il socket. Il repository appartiene all'utente di sviluppo e `.git` ha permessi `0700`.

### Prima installazione

Il repository pubblico usa HTTPS: clone e pull non richiedono credenziali o chiavi da salvare sulla VM. Il push resta soggetto alla revisione prevista da [AGENTS.md](AGENTS.md).

```bash
sudo install -d -o super -g super -m 0755 /opt/zabbix-talk
sudo -u super git clone https://github.com/Capobuf/Zabbix-Talk.git /opt/zabbix-talk
cd /opt/zabbix-talk
# Verifica il percorso nel file Apache prima di passarlo allo script.
sudo ./scripts/install.sh /usr/share/zabbix/ui super
```

Prerequisiti: systemd, Python in `/usr/bin/python3`, PHP CLI con cURL e cURL anche nel PHP del web server, `curl`, utenza web `www-data`. Lo script è limitato al checkout `/opt/zabbix-talk` e a questa topologia Debian/Ubuntu. Richiede la directory frontend esplicita, verifica i file Zabbix, rifiuta link o unità preesistenti estranei, imposta proprietà/permessi e riavvia solo il bridge. Può essere ripetuto senza creare link, utenti o servizi duplicati e senza cancellare configurazione o stato.

Come Super Admin, apri **Administration → General → Modules**, premi **Scan directory** e abilita **Zabbix Talk**. Il link compare nel menu principale; la pagina è `zabbix.php?action=zabbix.talk.overview`. Le successive installazioni non richiedono una nuova registrazione se il modulo è già abilitato.

### Pagina e permessi

La pagina usa i componenti nativi della versione installata (`CHtmlPage`, `CTableInfo`, `CLink`, `CSpan`). Menu e controller richiedono un **Super Admin**. Zabbix applica inoltre le regole native di accesso ai moduli del ruolo; nessun permesso viene modificato dall'installer.

Ogni apertura e **Aggiorna stato** legge lo stato dal socket locale con timeout di due secondi. **Bridge raggiungibile** conferma il canale locale, non la connessione Telegram. La pagina mostra separatamente identità verificata con `getMe`, ultima verifica, ricezione long polling ed eventuali errori. Il health HTTP verifica soltanto il processo locale. I pulsanti **Aggiorna stato** e **Ho inviato il comando: aggiorna collegamento** leggono lo stato tramite la route autenticata `zabbix.talk.status` e aggiornano i dati e i pulsanti nella pagina senza navigazione, conservando un eventuale token ancora in corso di inserimento. L’aggiornamento è manuale. Le modifiche richiedono POST, CSRF nativo e Super Admin; il token non è conservato nei dati di ripopolamento dei form.

### Aggiornamento e sviluppo

Il symlink rende visibili le modifiche PHP del branch attivo. Non cambiare branch durante la revisione di un'altra anteprima. Per aggiornare un branch già pubblicato, dall'account `super`:

```bash
cd /opt/zabbix-talk
git status --short --branch
git pull --ff-only
sudo ./scripts/install.sh /usr/share/zabbix/ui super
```

Il branch di sviluppo della slice #8 è `issue/8-trigger-exclusions`. Dopo il merge usa `main` per gli aggiornamenti. Non sovrascrivere modifiche locali. Per modifiche al solo Python basta `sudo systemctl restart zabbix-talk`; per PHP aggiorna la pagina. Quando cambiano unità systemd, socket o permessi, riesegui l’installer. La VM usa il codice del checkout, senza build, container o dipendenze Python esterne.

```bash
systemctl status zabbix-talk --no-pager
sudo journalctl -u zabbix-talk -n 50 --no-pager
sudo journalctl -u zabbix-talk -f
curl --noproxy '*' --fail http://127.0.0.1:8765/health
ss -ltn 'sport = :8765'
readlink -f /usr/share/zabbix/ui/modules/zabbix-talk
```

I log di avvio/errori vanno al journal; il bridge non registra URL o header delle richieste. Per errori PHP consulta `/var/log/apache2/error.log` o `/var/log/apache2/zabbix-ssl-error.log`, in base al virtual host. Se manca il menu, verifica abilitazione del modulo e ruolo dell'utente.

Per provare il cambio reale di stato, apri la pagina, esegui `sudo systemctl stop zabbix-talk` e premi **Aggiorna stato**: deve comparire **Bridge non raggiungibile**. Esegui `sudo systemctl start zabbix-talk` e premi di nuovo **Aggiorna stato**: deve comparire **Bridge raggiungibile**. La porta 8765 non deve rispondere usando l'indirizzo LAN della VM. `/notify` senza autenticazione restituisce HTTP 401; `/status`, `/channel` e `/action` non sono esposti su TCP.

### Rollback

Per annullare un aggiornamento, conserva il riferimento alla revisione precedente con `git rev-parse HEAD` prima del pull. Ferma il bridge, torna alla revisione funzionante con `git switch --detach <revisione>` (solo con checkout pulito), poi riesegui l'installer di quella revisione. Se la revisione precede questa slice, usa invece la rimozione seguente prima del cambio branch.

Per rimuovere il bootstrap, disabilita **Zabbix Talk** nella pagina Modules e poi:

```bash
cd /opt/zabbix-talk
sudo ./scripts/rollback.sh /usr/share/zabbix/ui
```

Lo script verifica di gestire il proprio link e la propria unità, ferma/disabilita il bridge e rimuove solo questi due elementi. Conserva checkout, utenza di servizio, configurazione e stato. Torna in **Modules → Scan directory** per rimuovere la registrazione nativa. Per reinstallare usa `install.sh` e registra/abilita nuovamente il modulo.

### Verifiche eseguite sulla VM

Il 26 ottobre 2026 il modulo è stato registrato e abilitato dalla pagina nativa Modules. La pagina è stata aperta in Chromium tramite l'indirizzo LAN, senza errori PHP o JavaScript osservati. Fermando il servizio e premendo **Aggiorna stato** è comparso **Bridge non raggiungibile**; riavviandolo, attendendo la risposta health e aggiornando nuovamente è tornato **Bridge raggiungibile**. Il servizio è lasciato abilitato e attivo.

Verificati inoltre: health HTTP 200 con JSON atteso, HTTP 404 su percorsi diversi, socket solo su `127.0.0.1:8765` e connessione rifiutata su `172.16.100.7:8765`; accesso senza login privo dello stato del bridge; `.git`, configurazione e stato non leggibili da `www-data`. Eseguiti rollback, reinstallazione e una seconda installazione consecutiva, mantenendo le directory di configurazione/stato e senza duplicare il modulo. Controllati sintassi PHP/Python/Bash e validità dell'unità systemd.

Le verifiche browser usano strumenti temporanei fuori dal checkout; non sono dipendenze del modulo. L'anteprima sulla VM è stata approvata prima della pubblicazione del branch, come previsto dalle regole di progetto.


### Collegamento Telegram e prova Rich Message (slice #2)

1. Apri **Zabbix Talk** come Super Admin tramite HTTPS (il virtual host configurato è `https://zabbix.nirolabel.it/zabbix/`; richiede risoluzione del nome dal client). Inserisci il token di un bot dedicato e premi **Salva e verifica bot**. Il campo torna vuoto anche in caso di errore. Un token errato non sostituisce la configurazione funzionante. Cambiare bot azzera destinazione e test; salvare lo stesso token li conserva.
2. Aggiungi il bot a un gruppo esistente e consentigli di inviare messaggi. Nel passaggio **2. Collega il gruppo o il topic**, premi **Genera comando di collegamento**, poi **Copia comando**. La pagina conferma la copia tramite il controllo clipboard nativo Zabbix. Incolla e invia esattamente il comando, compreso `@username`, nel gruppo o nel topic esistente scelto, dal tuo account di amministratore Telegram. Il codice è monouso, scade dopo dieci minuti e viene invalidato al riavvio. Poi premi **Ho inviato il comando: aggiorna collegamento**: lo stato cambia senza ricaricare la pagina. L'ID del topic viene ricavato dal messaggio; la UI mostra l'ID effettivo senza inventare un nome o enumerare topic. Per un gruppo senza topic, il thread è assente. La slice conserva una destinazione per volta; collegarne una diversa azzera l'ultimo test.
3. Premi **Verifica collegamento e permessi**, poi **Invia notifica di prova**: il bridge chiama `sendRichMessage` con `rich_message.html` marcato **TEST TRASPORTO**. Annota il `message_id` restituito dalla pagina e controlla Telegram. Premi **Aggiorna notifica di prova**: viene chiamato solo `editMessageText` con `rich_message` sullo stesso ID. Ogni modifica incrementa la revisione visibile. Un nuovo invio crea un nuovo test, senza cancellare lo storico della chat.

Per verificare entrambi i casi, collega prima un gruppo senza topic, esegui invio/modifica, poi collega un topic esistente e ripeti. Eliminando manualmente l'ultimo test in Telegram, **Aggiorna notifica di prova** deve mostrare l'errore API reale senza inviare un messaggio sostitutivo. Non servono Media Type, utenti tecnici o Action Zabbix.

Il bot necessita di membership e `can_send_messages` per Rich Messages di solo testo; non richiede permessi per creare/gestire topic o modificare messaggi altrui. Il comando di registrazione richiede l'identità personale di un amministratore del gruppo; un amministratore anonimo viene rifiutato. Telegram garantisce `getChatMember` per altri utenti quando il bot è amministratore: se il controllo dell'operatore non riesce con un bot membro, la UI mostra l'errore; è possibile rendere il bot amministratore senza assegnare ulteriori capacità non necessarie. Topic chiusi, rimossi o non accessibili producono l'errore effettivo durante il test.

Il servizio mantiene un solo thread long polling e un lock di processo. Offset e ultimo test sopravvivono al riavvio. Non utilizzare lo stesso token con altri poller: gli errori 409 sono visibili. Un webhook preesistente blocca il collegamento e non viene rimosso automaticamente. I rate limit 429 mostrano `retry_after` e sospendono le richieste per quel tempo. Nessun reinvio automatico dei test: se rete o risposta si interrompono dopo l'invio, controlla Telegram prima di riprovare. Le risposte e gli errori non includono token; URL, header e corpi delle richieste non vengono registrati.

Riferimenti API ufficiali: [sendRichMessage](https://core.telegram.org/bots/api#sendrichmessage), [InputRichMessage](https://core.telegram.org/bots/api#inputrichmessage), [editMessageText](https://core.telegram.org/bots/api#editmessagetext), [getUpdates](https://core.telegram.org/bots/api#getupdates), [getChatMember](https://core.telegram.org/bots/api#getchatmember), [ChatPermissions](https://core.telegram.org/bots/api#chatpermissions).

Verifica mirata del bridge: `python3 -m unittest discover -s tests -v`. Questi test usano risposte Telegram controllate e verificano topic/gruppo, ID invariato dopo riavvio, errore su messaggio eliminato senza secondo invio, comando scaduto/non autorizzato, mantenimento della configurazione con token respinto e attesa del rate limit. Non sostituiscono la prova con il bot reale.


#### Prove della slice #2 sulla VM

Il 26 ottobre 2026 la pagina è stata aperta nel frontend Zabbix effettivo, con login Super Admin e HTTPS. Verificati POST con CSRF nativo, rifiuto del POST senza CSRF, assenza dei controlli per accessi anonimi e campo token vuoto dopo il salvataggio. Il socket di controllo è accessibile a `www-data` e nega l'accesso a un utente locale estraneo; `/status` su TCP restituisce 404. Le pagine conservano il layout nativo Zabbix, incluso lo scorrimento orizzontale alle larghezze inferiori al minimo della piattaforma.

Con il bot reale configurato dall'amministratore, registrato un topic esistente (`message_thread_id 223`): invio Rich Message riuscito, `message_id 351`; modifica riuscita sullo stesso `message_id`, revisione 1. Nessun errore JavaScript osservato nel percorso. Il token non compare nella risposta di stato del bridge o nel campo della pagina.

Ripetuta la prova con un gruppo reale senza topic: thread assente, invio e modifica sullo stesso `message_id 19`, revisione 1.

Riavviato il servizio reale e ripetuta la modifica del test nel gruppo senza topic: `message_id 19` conservato, revisione 2. I tre passaggi della UI sono numerati. Verificati nel browser aggiornamento manuale senza navigazione (anche conservando un token non ancora inviato), copia esatta del comando con feedback e pulsante di aggiornamento accanto al comando, senza errori JavaScript osservati.

Il nuovo aggiornamento parziale è stato verificato anche fermando e riavviando il servizio reale: stato e disponibilità dei test si aggiornano senza navigazione. Verificato inoltre il rifiuto dell’accesso anonimo alla route JSON.


### Notifiche PROBLEM reali (slice #3)

Nella stessa pagina **Zabbix Talk**, il punto **4. Attiva le notifiche reali** permette di scegliere un solo gruppo host, le severità numeriche abilitate e la destinazione Telegram già collegata al punto 2. Le notifiche sono 24/7. Spunta la conferma amministratore e premi **Salva e attiva notifiche**: senza conferma, Super Admin e CSRF l'operazione è rifiutata. Il gruppo include gli host secondo le condizioni native Zabbix, non un filtro aggiuntivo del bridge.

Il modulo crea Media Type **Zabbix Talk - Webhook**, Action **Zabbix Talk - PROBLEM**, utente **zabbix-talk-notify**, gruppo utenti e ruolo **Zabbix Talk - Notify**, macro globale segreta **{$ZABBIX_TALK_CHANNEL_KEY}**. L'utente tecnico ha una password casuale non conservata, frontend disabilitato, API disabilitata e sola lettura sul gruppo scelto. Il suo media è attivo 24/7 per tutte le severità; il filtro delle severità è soltanto nell'Action. L'operazione PROBLEM ha un solo passo e un solo destinatario. La slice #4 aggiunge una recovery operation nativa «Notify all involved» per il destinatario già notificato; nessuna update operation.

Gli ID e lo stato osservato delle risorse sono salvati nella configurazione nativa del modulo nel database Zabbix, insieme alle risorse nella stessa transazione. Il salvataggio concorrente è serializzato sulla riga del modulo. Il salvataggio ripetuto riutilizza gli ID. Prima di aggiornare vengono rilette le risorse: modifiche esterne bloccano la sovrascrittura e sono mostrate in pagina. Un oggetto omonimo non registrato come gestito non viene adottato. Le altre Action e gli altri canali non vengono modificati. Un errore API o di permessi annulla la transazione; nessuna Action viene attivata senza filtro gruppo e almeno una severità.

Il Webhook usa `HttpRequest` del server Zabbix e invia i soli dati necessari su loopback, con autenticazione Bearer. Nessuna chiamata Telegram proviene dal Media Type. Il bridge usa `sendRichMessage` e mostra host, problema, gravità e data/ora Zabbix; eventid e hostid rimangono interni. I testi sono escapati prima di comporre l'HTML. La chiave di canale non è restituita dal frontend, dai messaggi o dalla diagnostica del bridge. La macro di tipo Secret text non restituisce il valore tramite API/UI e Zabbix ne maschera l'audit. La configurazione del modulo conserva soltanto i metadati della macro, mai il valore. Non registrare i parametri risolti nel debug del Webhook. Il test del trasporto recupera la chiave soltanto dal socket protetto, perché il test nativo non espande le macro.

Il punto **5. Verifica trasporto ed evento reale** offre due prove distinte:

1. **Test trasporto Webhook** esegue il Media Type sul server tramite `CZabbixServer::testMediaType`, usando la sessione corrente. Invia un Rich Message **TEST TRASPORTO**, con esito effettivo e message_id. Non verifica trigger, filtro gruppo, severità o Action.
2. **Crea host di prova** crea soltanto un host isolato `Zabbix-Talk-Test-<moduleid>`, un item trapper `zabbix.talk.test` e un trigger alla severità massima abilitata, nel gruppo scelto. Attendi circa un minuto per la cache del server e premi **Genera PROBLEM di prova**: `history.push` invia il valore 1. Un valore accettato non è ancora una prova completa: premi **Aggiorna stato** dopo l'elaborazione e confronta l'eventid nativo con la ricevuta PROBLEM del bridge e il message_id effettivo in Telegram. Ripetere 1 mentre il trigger è già in PROBLEM non genera un nuovo evento.
3. **Ripristina e rimuovi host di prova** elimina quell'host con item, trigger e storico, senza modificare host operativi. Se contiene nuovi item, trigger o gruppi aggiunti esternamente, la rimozione automatica viene bloccata. Per ripetere la prova, ricrea l'host. Altre Action già applicabili al gruppo possono reagire anche all'host di prova: scegliere preferibilmente un gruppo dedicato al collaudo.

Il server deve accettare `history.push` dalla sessione amministratore per la prova completa. Gli errori per cache non aggiornata, permessi o server non raggiungibile restano visibili; non vengono convertiti in successi. Il modulo non usa né conserva un token Super Admin.

Le ultime otto ricevute mostrano separatamente test del trasporto ed eventi, con stato, errore e message_id. Le ricevute persistono dopo riavvio e un eventid già confermato non produce un secondo invio. Il Media Type fa fino a tre tentativi, a 30 secondi l’uno dall’altro (issue #25). Le letture API del bridge hanno un timeout di 10 secondi. Un errore prima dell’invio Telegram, per esempio l’API Zabbix lenta durante il routing, non lascia ricevute: il tentativo successivo invia normalmente. Un eventid già confermato risponde come duplicato. In caso di rete interrotta o risposta ambigua da Telegram il bridge conserva «invio non confermato» e rifiuta i tentativi successivi; controllare Telegram e **Reports → Action log**. Questo evita duplicazioni senza promettere consegna garantita in caso di guasto. Il recupero/reinvio esplicito degli invii incerti non fa parte di questa slice.

Dopo il cambio del bot o del gruppo/topic Telegram, salva nuovamente il punto 4. Fino ad allora il bridge rifiuta nuovi PROBLEM per la configurazione precedente. I RECOVERY di eventi già inviati restano nella destinazione originale, come descritto per la slice #4. Il routing multiplo resta fuori scope.


Riferimenti ufficiali per il canale locale: [parametri Webhook e macro](https://www.zabbix.com/documentation/7.4/en/manual/config/notifications/media/webhook), [macro segrete](https://www.zabbix.com/documentation/7.4/en/manual/config/macros/secret_macros), [linee guida Webhook e limiti del test](https://www.zabbix.com/documentation/guidelines/en/webhooks).

#### Prove della slice #3 sulla VM

Il 27 ottobre 2026 sono stati verificati nel frontend reale:

- Setup dalla pagina del modulo, usando il gruppo isolato **Zabbix Talk - Test slice 3** (ID 25). Salvataggi ripetuti conservano Media Type 110, utente 5, gruppo utenti 16, ruolo 6 e Action 15; il setup finale include anche l'ID della macro segreta. Nessuna configurazione operativa preesistente è stata modificata.
- Test del trasporto finale riuscito: Rich Message `message_id 22` nel gruppo Telegram collegato senza topic specifico.
- PROBLEM nativo `8671`, sull'host isolato `10811`, trigger `34566`: Rich Message `message_id 23`. La precedente prova `8639` aveva prodotto un solo alert nativo inviato (alert 120), senza errori; un PROBLEM `8642` su un host esterno al gruppo selezionato non aveva prodotto alert Zabbix Talk.
- Riavvio del servizio e riconsegna autenticata dell'evento `8671`: restituito `message_id 23`, `duplicate: true`, senza nuovo invio.
- Modifica controllata del nome della sola Action gestita: rilevata e salvataggio bloccato senza sovrascriverla. Nome ripristinato al termine della verifica.
- POST senza CSRF rifiutato; `/notify` senza autenticazione restituisce 401. Token bot e chiave corrente assenti da pagina e risposta JSON di stato. Macro segreta priva del valore nella risposta API, nessuna chiave corrente nei parametri salvati del Media Type o nella configurazione del modulo, zero corrispondenze della chiave corrente nell'audit Zabbix. La chiave del collaudo iniziale è stata revocata prima del passaggio alla macro segreta.
- Aggiornamento di evento/ricevute senza navigazione, conservando un token non ancora inviato nel campo. Nessun errore JavaScript osservato. Controllate le sezioni su desktop e a 1024 px; sotto il minimo nativo resta lo scorrimento orizzontale della piattaforma.
- Host di prova interno rimosso tramite il pulsante della pagina; host e gruppo della prova esterna eliminati. Il gruppo selezionato e le risorse del setup restano pronti per la revisione. Le ricevute dei messaggi di collaudo rimangono consultabili; gli eventi degli host eliminati non restano nella prova corrente.

I nove test del bridge sono superati, inclusi topic, riconsegna dopo riavvio, escaping del testo, payload respinto, invio incerto e chiave vuota/non valida. La slice #3 è stata provata dal vivo nel gruppo attualmente collegato senza topic; il caso topic è coperto dai test del bridge e dalle prove Telegram della slice #2, non da un nuovo evento reale della slice #3.

Per ritirare questa slice, disabilitare prima **Zabbix Talk - PROBLEM** in **Alerts → Actions → Trigger actions**, quindi fermare/rimuovere il bridge o tornare alla revisione precedente. Il rollback del servizio conserva le risorse Zabbix e lo stato locale; non elimina automaticamente Action, account o macro.

### Ripristino sul messaggio originale (slice #4)

Al punto **4. Attiva le notifiche reali**, conferma e premi **Salva e attiva notifiche** per aggiornare le risorse gestite esistenti. Gli ID restano invariati e il controllo delle modifiche esterne rimane attivo. Il Media Type distingue `problem` e `recovery` tramite `{ALERT.MESSAGE}`; i dati del ripristino usano `{EVENT.RECOVERY.ID}`, `{EVENT.RECOVERY.VALUE}`, data e ora native. La recovery operation notifica chi ha ricevuto il PROBLEM; Zabbix decide quando il problema è risolto.

Il bridge conserva in SQLite eventid, hostid, identità del bot, chat/topic, message_id e contenuto originale. Al RECOVERY chiama `editMessageText` con `rich_message` sullo stesso messaggio: titolo **🟢 RISOLTO**, inizio e ripristino Zabbix, durata quando disponibile. Gli ID restano interni. Per impostazione predefinita esegue solo la modifica. Con l’opzione **Ripristino** attiva (Notifiche → Politica notifiche), per la severità originale 4/5 invia anche un Rich Message **RISOLTO** in risposta all’originale, salvo snooze attivo; l’opzione si applica dopo il salvataggio delle destinazioni. Fino al 10/12/2026 questo invio era sempre attivo.

Per provare il flusso dalla pagina:

1. Al punto 5 crea l’host isolato, attendi l’aggiornamento della cache Zabbix e genera il PROBLEM. Premi **Aggiorna stato** finché compare la ricevuta e controlla Telegram.
2. Premi **Genera RECOVERY di prova**. Il valore 0 va all’item trapper; attendi l’elaborazione e aggiorna lo stato. Confronta eventid PROBLEM/RECOVERY e message_id originale. Con l’opzione Ripristino attiva, per Alta/Disastro la ricevuta mostra anche il nuovo message_id di ripristino.
3. Per verificare la sola modifica, rimuovi l’host, abilita una severità 0–3 al punto 4 e ricrea la prova. Il test usa sempre la massima severità selezionata. Al termine genera il RECOVERY prima di rimuovere l’host e ripristina le severità desiderate.

Le associazioni e la deduplicazione di entrambi gli eventi sopravvivono al riavvio. Un cambio della destinazione Telegram non sposta i vecchi messaggi: anche il messaggio aggiuntivo opzionale va nella chat/topic originale. Il bot deve restare lo stesso e poter operare nella vecchia destinazione; un cambio bot viene segnalato senza usare il nuovo bot per modificare messaggi altrui.

Le ricevute precedenti alla slice #4 restano consultabili; non contengono tutti i dati necessari al RECOVERY e non vengono ricostruite per supposizione. Per questi eventi il ripristino è rifiutato con errore visibile nell’Action log. Nessun messaggio sostitutivo se manca l’originale. In caso di messaggio eliminato o errore Telegram, la ricevuta non dichiara successo. Se l’originale è stato aggiornato ma il nuovo ripristino opzionale non è confermato, il dettaglio distingue i due esiti. Prima di ogni chiamata è salvato lo stato in corso: dopo errori o interruzioni non si ritenta automaticamente, evitando doppi invii; controlla Telegram e **Reports → Action log**.

Riferimenti ufficiali: [recovery operation](https://www.zabbix.com/documentation/7.4/en/manual/api/reference/action/object#action-recovery-operation), [macro evento e ripristino](https://www.zabbix.com/documentation/7.4/en/manual/appendix/macros/supported_by_location), [editMessageText](https://core.telegram.org/bots/api#editmessagetext).

#### Prove della slice #4 sulla VM

Il 26 ottobre 2026 (27 ottobre nell’orario del frontend) sono stati verificati dal browser nel frontend reale e tramite Bot API:

- PROBLEM Disaster `8676`, host isolato `10812`, trigger `34567` → Rich Message `25`. Dopo riavvio del bridge, RECOVERY nativo `8677` → modifica confermata dello stesso messaggio `25` e singolo nuovo ripristino `26`. Riconsegna autenticata del RECOVERY → `duplicate: true`, stessi ID, nessun nuovo invio.
- PROBLEM Media `8679`, host isolato `10814`, trigger `34569` → messaggio `27`; RECOVERY `8680` → modifica confermata di `27`, senza messaggio aggiuntivo.
- Salvataggi ripetuti riutilizzano Media Type `110`, Action `15`, utente `5`, gruppo utenti `16`, ruolo `6`, macro `4`. Una sola recovery operation nativa «Notify all involved». Il timeout Webhook è 60 secondi: copre le tre letture API del routing e le chiamate Telegram, comprese le due del recovery 4/5.
- Aggiornamento parziale di eventi/ricevute conserva il testo del token non ancora inviato; nessun errore JavaScript osservato. Controllata la sezione di collaudo su desktop e a 1024 px, con lo scorrimento orizzontale nativo sotto la larghezza minima Zabbix.

I 14 test del bridge sono superati: includono tutte le severità 0–5, destinazione originale dopo cambio chat/topic, deduplicazione dopo riavvio, originale eliminato, fallimento del solo messaggio aggiuntivo e migrazione delle ricevute della slice #3. Le prove reali usano il gruppo collegato senza topic; topic e cambio destinazione sono verificati con risposte API controllate. Le prove non configurano un secondo gruppo Telegram.

Gli host di collaudo sono stati rimossi dalla pagina e le severità ripristinate a 2, 3, 4, 5. Le risorse gestite restano attive per la revisione; le ricevute conservano gli esiti. La PR #14 della dipendenza #3 è ancora aperta; la slice #4 resta sul branch locale fino all’approvazione dell’anteprima.

### Stile delle notifiche Telegram — issue #16

La [issue #16](https://github.com/Capobuf/Zabbix-Talk/issues/16), sviluppata sul branch `issue/16-telegram-notification-style`, introduce il formato approvato dall’utente nel client Telegram, inclusi gli altri tipi di notifica e il RECOVERY compatto.

I **PROBLEM di tutte le severità** mostrano LED e host come titolo `h3`, descrizione completa in `blockquote` e orario nel `footer`. L’host ha maggiore rilievo tipografico del problema. I LED standard sono ⚪, 🔵, 🟡, 🟠, 🔴, 🔴 per le severità 0–5. Non compaiono etichette ridondanti di gravità, identificativi tecnici o pulsanti. Dimensioni e aspetto dei blocchi sono gestiti dal client Telegram.

Gli hostname oltre 32 caratteri sono abbreviati solo nella presentazione: primi 10 e ultimi 10 caratteri, con `-…-` al centro e rimozione dei separatori duplicati alle giunzioni. Per esempio, `SW-MILANO-PRODUZIONE-ARMADIO-NORD-ACCESSO-03` diventa `SW-MILANO-…-ACCESSO-03`. Il nome originale rimane nei dati e nelle ricevute. La larghezza e il ritorno a capo restano decisi dal client Telegram; non è garantita una sola riga.

Il footer formatta esclusivamente gli orari ricevuti da Zabbix, senza conversioni di fuso: `Inizio | 27/10 | 03:34`. Anno e secondi restano nei dati originali. Per il RECOVERY mostra `27/10 | 03:34 → 03:36`; se cambia giorno, include anche la seconda data, per esempio `26/10 | 23:59 → 27/10 | 00:01`. I formati temporali non riconosciuti sono conservati e sottoposti a escaping come gli altri testi. Il rilevamento automatico di link e menzioni resta disabilitato.

Il **RECOVERY** usa il titolo **🟢 RISOLTO**, senza hostname né segno di spunta; il footer conserva la durata quando disponibile da Zabbix. Il messaggio originale viene aggiornato. Il messaggio aggiuntivo opzionale per High/Disaster usa `reply_parameters.message_id` per rispondere all’originale. **UPDATE** usa la stessa struttura con **AGGIORNAMENTO**: è solo un rendering, il canale operativo continua a rifiutarlo. **TEST TRASPORTO** usa titolo e citazione per lo scopo della verifica, senza host o orari inventati; la modifica mostra la revisione nel footer. Action, routing e decisioni sugli eventi restano quelli esistenti.

Su richiesta dell’utente sono stati eliminati sia il set Telegram della custom emoji sia i relativi file locali; la cancellazione del set è stata confermata dall’API. Non viene utilizzato alcun effetto luminoso CSS o animato. Titolo, citazione e footer sono elementi Rich HTML nativi, non effetti della demo HTML.

Riferimenti: [Rich HTML ufficiale Telegram](https://core.telegram.org/bots/api#rich-html-style), [sendRichMessage](https://core.telegram.org/bots/api#sendrichmessage), [ReplyParameters](https://core.telegram.org/bots/api#replyparameters).

#### Prova e revisione sulla VM

Nel gruppo Telegram collegato **test-bot** sono disponibili gli esempi aggiornati con dati storici letti da Zabbix. Host, descrizione, gravità e orari sono quelli effettivi; la data è stata verificata nella pagina nativa degli eventi, nel fuso mostrato dal frontend.

| Esempio | Footer | Evento Zabbix | Messaggio Telegram |
| --- | --- | --- | --- |
| NAS-2, risolto dopo indisponibilità ICMP | 27/10 \| 03:34 → 03:36 | [8782](https://zabbix.nirolabel.it/zabbix/tr_events.php?triggerid=33638&eventid=8782), ripristino 8783 | 66 risposta al PROBLEM 59 |
| NAS-1, Faulty state of volume 3 | Inizio \| 27/10 \| 02:01 | [8735](https://zabbix.nirolabel.it/zabbix/tr_events.php?triggerid=33716&eventid=8735) | 60 |
| NAS-1, Faulty state of volume 4 | Inizio \| 12/10 \| 02:01 | [3035](https://zabbix.nirolabel.it/zabbix/tr_events.php?triggerid=33717&eventid=3035) | 61 |
| Zabbix server, utilizzo icmp pinger oltre 75%, severità Media | Inizio \| 27/10 \| 22:35 | 8906 | 62; 64 per il solo rendering UPDATE |
| Test del collegamento | Revisione \| 1 | Nessun evento | 65 |

Gli esempi storici non hanno generato eventi, eseguito Action o inserito ricevute operative. Il test 58 è stato inviato e modificato tramite il bridge in esecuzione. Il gruppo privato non offre link pubblici ai singoli messaggi; gli esempi precedenti restano nello storico della chat.

Per la revisione dal telefono:

1. Apri **test-bot** e confronta i messaggi **NAS-1**: LED accanto all’host, problema nella citazione e data senza anno nel footer.
2. Controlla **NAS-2**, con titolo **🟢 RISOLTO**, intervallo compatto e risposta al messaggio originale.
3. Confronta **Zabbix server**, **AGGIORNAMENTO** e **TEST TRASPORTO** per la gerarchia comune.

Telegram ha confermato i blocchi `heading` con dimensione 3, `blockquote`, `footer` e i testi aggiornati. Il messaggio 66 risponde al PROBLEM 59; la successiva modifica usa la freccia tipografica `→`. L’utente ha approvato la resa visiva finale e autorizzato push e merge. Superati i 18 test del bridge; il servizio è stato riavviato con il nuovo formato.

Durante la lettura dello storico MariaDB risultava fermo e Zabbix server già in arresto. È stato avviato il solo database per consentire la lettura API e delle pagine evento; successivamente MariaDB risultava nuovamente inattivo e Zabbix server ancora in arresto. Il ripristino di questi servizi resta fuori da questa rifinitura; le prove Telegram descritte sono state confermate.


### Destinazioni multiple e conflitti — slice #5

Apri **Zabbix Talk → 4. Destinazioni e notifiche reali → Gestisci associazioni, anteprima host e conflitti** (`zabbix.php?action=zabbix.talk.destinations`). Il punto 2 registra più destinazioni tramite il comando monouso inviato da un amministratore Telegram; ogni chat/topic rimane disponibile. La selezione nella panoramica riguarda prove e creazione topic, senza cambiare le associazioni salvate.

1. Associa ciascun gruppo host alla chat/topic registrata, oppure scegli **Nessuna associazione**. Sono inclusi i sottogruppi, come nelle condizioni native delle Action Zabbix.
2. Premi **Anteprima**: mostra host e appartenenze attuali. Più gruppi verso la medesima coppia chat/topic equivalgono a una destinazione unica. Per destinazioni diverse compare **Conflitto: invio bloccato**; puoi scegliere esplicitamente una delle candidate per quell'host.
3. Conferma e premi **Salva e attiva routing**. Il salvataggio ricalcola l'anteprima. Puoi salvare conflitti irrisolti: quegli host restano bloccati, gli altri possono notificare. Una scelta non più candidata non viene utilizzata.

Il setup riusa una sola Action con condizioni OR sui gruppi e OR sulle severità, combinate in AND, un solo destinatario tecnico e un solo passo. Le severità rimangono filtrate esclusivamente da Zabbix. Rimuovere tutte le associazioni disabilita l'Action conservando condizioni di gruppo: non crea un'Action attiva senza filtro. Come per ogni disabilitazione nativa, non promette l'elaborazione dei RECOVERY pendenti: completa il collaudo prima di disattivare il canale.

Prima di ogni nuovo PROBLEM, il bridge legge evento, gruppi associati e appartenenze dell'host tramite API Zabbix. Il ruolo tecnico ammette soltanto `event.get`, `hostgroup.get`, `host.get`, con lettura sui gruppi autorizzati e frontend disabilitato. Il token generato per l'utente tecnico viene rinnovato al salvataggio e conservato soltanto nel file privato del bridge; nel modulo resta l'ID del token. Nessun token Super Admin. Per consentire i RECOVERY nativi dopo una modifica delle associazioni sono conservati i precedenti diritti di lettura; gli altri gruppi non vengono concessi automaticamente. Se un host viene spostato fuori da tutti i gruppi leggibili, i permessi nativi possono impedire anche il RECOVERY.

Un cambio di appartenenza viene verificato al successivo PROBLEM, senza dipendere dall'ultima anteprima. Zero candidate produce silenzio; conflitto o API non disponibile bloccano l'invio e restituiscono un errore all'Action log. L'anteprima si ricalcola riaprendo la pagina. Eventi con più host sono rifiutati: questa slice non sceglie arbitrariamente il primo host del trigger. I nomi dei gruppi associati vengono riletti, evitando routing basato su vecchi prefissi dopo una rinomina. La revisione del routing nel Media Type e nel bridge deve coincidere: una sincronizzazione incompleta blocca i nuovi PROBLEM; correggi il bridge e salva nuovamente. I messaggi già confermati restano deduplicati e i RECOVERY usano chat/topic/message_id originali.

Per creare un topic, seleziona nella panoramica una destinazione appartenente a un forum, indica il nome e premi **Crea topic nel gruppo selezionato**. Richiede bot amministratore con `can_manage_topics`; un errore resta visibile, senza successo simulato o retry automatico. Per un topic esistente usa il comando dal topic: non viene tentata alcuna enumerazione dei topic.

Le risorse modificate esternamente continuano a bloccare il salvataggio. Anche l'ereditarietà dei permessi applicata da Zabbix alla creazione di sottogruppi può cambiare il gruppo utenti gestito e richiedere il ripristino esplicito della configurazione osservata. Per nuovi sottogruppi controlla i diritti reali e salva nuovamente; non sono ampliati dal bridge durante un invio.

#### Prove sulla VM del 27 ottobre 2026

- Pagina reale aperta e salvata via HTTPS e CSRF nativo. Riutilizzati Media Type 110, Action 15, utente 5, gruppo utenti 16, ruolo 6, macro 4. Il token di lettura ha interrogato realmente le appartenenze dell'host isolato 10816.
- PROBLEM nativo 9382 → messaggio 67; RECOVERY 9383 → modifica del 67 e risposta 68. La risposta cita il messaggio originale già aggiornato a RISOLTO: la specifica prescrive aggiornamento più nuovo messaggio per severità 4/5, mentre la citazione è una scelta di presentazione della #16.
- Host isolato appartenente ai gruppi 25 e 27 (sottogruppo), entrambi verso `test-bot`: PROBLEM 9386 → un solo alert Zabbix Talk 157, confermato senza errori, e un solo messaggio 69. RECOVERY 9387 → modifica del 69 e risposta 70. Al termine ripristinata l'appartenenza originale per riusare i pulsanti del collaudo.
- Rimozione completa delle associazioni → confermata Action disabilitata dal salvataggio; poi ripristinate le due associazioni di prova. Aggiornamento parziale della panoramica riuscito. Verificata la pagina su desktop e a 1024 px con i componenti nativi.
- Superati 22 test del bridge: includono destinazioni differenti, conflitto dopo cambio di appartenenza, scelta esplicita/stale, sottogruppi, silenzio senza associazioni, revisione obsoleta, errore API, evento multi-host, persistenza e permessi di creazione topic. Sintassi PHP verificata sui file modificati.

La prova live usa un solo gruppo Telegram senza topic. Due chat/topic differenti, conflitti fra destinazioni e creazione di topic sono verificati con risposte API controllate, non con un secondo cliente reale. L'host isolato rimane risolto e disponibile per la revisione; i due gruppi di collaudo restano associati. Nessun push o PR prima dell'approvazione dell'anteprima.

Riferimenti: [condizioni e sottogruppi nelle Action](https://www.zabbix.com/documentation/7.4/en/manual/config/notifications/action/conditions), [host.get](https://www.zabbix.com/documentation/7.4/en/manual/api/reference/host/get), [token.generate](https://www.zabbix.com/documentation/7.4/en/manual/api/reference/token/generate), [createForumTopic](https://core.telegram.org/bots/api#createforumtopic).

### ACK nativo da Telegram — slice #6

1. Rendi il bot amministratore di ogni gruppo Telegram associato. È il requisito di `getChatMember` per verificare in modo affidabile gli altri membri; non sono richiesti permessi di eliminazione messaggi, gestione utenti o promozione amministratori.
2. Apri **Zabbix Talk → Gestisci associazioni, anteprima host e conflitti**, conferma e premi **Salva e attiva routing**. Il controllo dei permessi Telegram precede le modifiche Zabbix. Il salvataggio riusa l’account tecnico, aggiunge soltanto `event.acknowledge` alla lista API consentita e abilita le due azioni native ACK/commento. Restano sola lettura sui gruppi autorizzati, frontend disabilitato e token nel file privato del bridge. Nessun token Super Admin.
3. Nei nuovi Rich Message **PROBLEM**, premi **Riconosci**. Ogni membro attuale può agire, anche senza privilegi di amministratore Telegram. Il bridge verifica bot, identità personale, membership corrente, messaggio originale, chat/topic, evento/host e routing attuale. Chat private, copie inoltrate, messaggi inaccessibili, utenti usciti/espulsi, gruppi o topic differenti e conflitti sono rifiutati.
4. Dopo la conferma Zabbix, lo stesso messaggio mostra **Riconosciuto in Zabbix** e rimuove il pulsante. Se il riconoscimento deriva da questa interazione, mostra l’identità Telegram; se era già riconosciuto esternamente, non lo attribuisce a chi ha appena premuto. Un evento già risolto non viene riconosciuto né ridisegnato come aperto. Il RECOVERY continua a modificare il messaggio originale e rimuove il pulsante.

L’operazione nativa è `event.acknowledge` con azione `6` (ACK e commento). Il commento specifica nome, eventuale username, **Telegram ID**, chat/topic e identificativo dell’operazione. Zabbix registra tecnicamente il service account; il commento distingue la persona che ha richiesto l’ACK. Non viene introdotto uno stato «In lavorazione».

**Zabbix Talk → 5. Verifica trasporto ed evento reale** mostra lo stato ACK letto da Zabbix per l’evento di prova e le ultime otto operazioni Telegram nell’**audit**, aggiornabili con **Aggiorna stato**. L’audit completo persiste nella tabella `audit` di `/var/lib/zabbix-talk/notifications.sqlite3`: operazione, evento, identità Telegram, destinazione/messaggio, istanti di richiesta/aggiornamento ed esito. Registra anche i rifiuti; non conserva token. Callback e chiavi dei pulsanti non sono esposte dalla route di stato.

La richiesta viene registrata prima della chiamata Zabbix. Dopo riavvio o riconsegna non viene ripetuto automaticamente un ACK incerto: si rilegge Zabbix. Se risulta riconosciuto, si può aggiornare la presentazione senza aggiungere un secondo commento. Se l’esito resta incerto e l’evento non risulta riconosciuto, l’operazione rimane bloccata e richiede controllo dello storico Zabbix e dell’audit locale. Un rifiuto esplicito dell’API consente un nuovo tentativo dopo aver corretto il problema. ACK riuscito con modifica Telegram fallita è segnalato separatamente, senza annullare l’ACK o inviare un messaggio sostitutivo.

Il pulsante compare solo nei nuovi PROBLEM dopo il salvataggio aggiornato. Lo storico non viene modificato in massa. Dopo un cambio di routing, il vecchio messaggio può riconoscere l’evento soltanto se la sua destinazione resta quella attualmente autorizzata per l’host; il RECOVERY mantiene invece la destinazione originale. Il polling estende quello esistente a `callback_query`, senza endpoint Telegram pubblico.

Verifica automatizzata: **30 test del bridge superati**, inclusi membro ordinario, contesto contraffatto, membership e permessi persi, routing rimosso, ACK esterno, evento risolto, API negata, modifica Telegram fallita, persistenza dell’offset e risposta ACK incerta dopo riavvio. Sono prove con API controllate, non click reali dal telefono.

Anteprima VM: verificata la pagina reale via HTTPS, senza errori JavaScript osservati, e il rifiuto del salvataggio con bot semplice membro. Aggiornamento parziale riuscito, con il testo non inviato nel campo token conservato; sezione di collaudo controllata a 1440 e 1024 px, con lo scorrimento orizzontale nativo della piattaforma. L’API del service account ha letto correttamente ACK e storico dell’evento reale 9386, risolto dall’evento 9387.

Il 28 ottobre 2026 l’amministratore ha promosso il bot in **test-bot**. Telegram ha convertito il gruppo `-5346449149` nel supergruppo `-1004258910115`, comunicato tramite `ResponseParameters.migrate_to_chat_id`. Verificati bot amministratore e identità del nuovo supergruppo; aggiornato il collegamento locale e salvate dalla pagina le due associazioni dei gruppi di collaudo 25 e 27 verso il nuovo ID. Riutilizzati ruolo 6, gruppo utenti 16, Media Type 110, utente 5, Action 15 e macro 4. La migrazione è stata gestita operativamente durante questa prova; non è introdotto un meccanismo automatico di migrazione delle ricevute storiche.

Il PROBLEM di prova 9666, tentato sul vecchio ID, conserva l’errore di migrazione e non è stato reinviato. Risolto con RECOVERY nativo 9667; il bridge non ha inviato un ripristino sostitutivo per un originale non confermato. Nuovo PROBLEM **9668**, host 10816 e trigger 34575 → Rich Message **2** confermato nel supergruppo, con pulsante **Riconosci**.

L’operatore ha premuto il pulsante dal proprio account Telegram: callback reale elaborata dal polling, ACK **24** con azione **6**, `acknowledged=1` riletto con il token del service account. Il commento Zabbix identifica **CeSa (@capobuf), Telegram ID 6763365**, chat e operazione; il `userid` tecnico resta correttamente 5. Audit locale confermato e messaggio **2** aggiornato. Anche la pagina reale mostra **riconosciuto in Zabbix** e l’identità dell’operatore nell’audit, senza errori JavaScript osservati. Il caso di un membro ordinario e i casi di rifiuto sono coperti dai test controllati; il click reale è dell’amministratore del gruppo.

L’utente ha approvato l’anteprima il 28 ottobre 2026, autorizzando la pubblicazione e il merge. Al termine della revisione l’evento di collaudo è stato risolto tramite il pulsante della pagina: RECOVERY **9673**, modifica dello stesso messaggio **2** e nuovo ripristino **5**, entrambi confermati. Host di prova e audit rimangono disponibili, senza un PROBLEM di collaudo aperto.

Riferimenti ufficiali: [event.acknowledge](https://www.zabbix.com/documentation/7.4/en/manual/api/reference/event/acknowledge), [getChatMember](https://core.telegram.org/bots/api#getchatmember), [CallbackQuery](https://core.telegram.org/bots/api#callbackquery), [answerCallbackQuery](https://core.telegram.org/bots/api#answercallbackquery).


### Snooze per incidente e destinazione — slice #7

Nei nuovi PROBLEM Telegram, **Sospendi 30 min / 2 ore / 8 ore / 24 ore** sospende quell’incidente nella sua chat/topic per tutti i membri. Durata scelta, scadenza e operatore sono mostrati nello stesso messaggio; un altro membro può scegliere una nuova durata, che sostituisce la precedente. ACK e snooze restano disponibili insieme: riconoscere l’evento non annulla la sospensione. I requisiti di bot amministratore, membership personale e routing corrente sono gli stessi dell’ACK; nessun nuovo ruolo o permesso API Zabbix.

**Durata personalizzata** mostra le istruzioni Telegram: rispondi al **PROBLEM originale** dal tuo account con `/snooze@nomebot 45m`, `3h` oppure `2d`. Sono accettate durate intere da un minuto a 30 giorni, con unità `m`, `h`, `d`. Il comando riceve una risposta con durata e scadenza; anche la conferma dei pulsanti e il messaggio originale mostrano questi dati. La durata scelta è conservata dopo il riavvio. Un comando fuori contesto, anonimo o di un non membro non sospende l’incidente. Il fuso della scadenza Telegram è esplicito, **UTC**; il frontend mostra la stessa scadenza nel proprio fuso configurato.

La sospensione non modifica Action, trigger, ACK o altri canali Zabbix. Non riguarda altri eventi, nemmeno sullo stesso host o topic. Un PROBLEM già consegnato resta deduplicato. Un RECOVERY ricevuto durante lo snooze aggiorna l’originale a **RISOLTO**, rimuove i pulsanti e sopprime il nuovo messaggio normalmente previsto per severità 4/5. Non viene inviato più tardi un ripristino arretrato.

Alla scadenza il polling esistente legge lo stato effettivo via `event.get`: problema risolto → nessun promemoria; aperto e ancora autorizzato nella destinazione originale → un solo Rich Message **PROMEMORIA**, in risposta all’originale. Il promemoria fotografa lo stato verificato in quell’istante; le operazioni successive e il RECOVERY restano sul messaggio originale. Non sposta messaggi dopo un cambio di routing. Un conflitto o un errore API blocca l’invio; le verifiche fallite vengono riprovate dopo almeno 60 secondi. Non esiste un servizio scheduler separato né un controllo degli orari delle Action nel bridge. In condizioni normali il controllo avviene entro il successivo ciclo di long polling (circa 25 secondi, oltre al tempo delle API).

La tabella `snoozes` nel database privato esistente conserva evento, chat/topic, operatore, scadenza, stato e ricevuta del promemoria. Le scadenze sopravvivono al riavvio; le callback riconsegnate non prolungano lo snooze. Prima di inviare è persistito lo stato in corso: se la risposta Telegram è ambigua o il processo si interrompe, il promemoria resta **non confermato**, senza reinvio automatico. Questo evita duplicazioni, ma non garantisce la consegna in caso di guasto: controlla Telegram e la diagnostica prima di richiedere un nuovo snooze.

In **Zabbix Talk → Collaudi → Diagnostica avanzata · eventi, ricevute e audit**, **Snooze per incidente e destinazione** mostra le ultime otto sospensioni (attive per prime), scadenze ed esiti. **Aggiorna stato** aggiorna anche questi dati senza navigazione. Non è un secondo form di gestione dello snooze.

Verifica mirata: `python3 -m unittest discover -s tests -q`. I 38 test del bridge comprendono durate rapide e personalizzate, membri diversi, callback duplicate, persistenza e scadenza dopo riavvio, problema già risolto, RECOVERY silenziato, routing rimosso, errore Zabbix, invio Telegram incerto e convivenza con ACK. Sono risposte API controllate, distinte dalla prova reale.

Riferimenti ufficiali: [reply_to_message](https://core.telegram.org/bots/api#message), [pulsanti inline](https://core.telegram.org/bots/api#inlinekeyboardbutton), [event.get e stato di ripristino](https://www.zabbix.com/documentation/7.4/en/manual/api/reference/event/get).


#### Anteprima della slice #7 sulla VM — 28 ottobre 2026

Il servizio è stato riavviato con la nuova versione, health HTTP 200 e polling senza errori osservati. Dal frontend reale **Zabbix Talk → Collaudi** è stato generato il PROBLEM nativo **9733** sull’host isolato **10816**, trigger **34575**: Telegram ha confermato il Rich Message **6** nel supergruppo **test-bot**, senza topic. Non sono state modificate risorse Action, account tecnici o altri canali.

La pagina reale è stata aperta via HTTPS, controllata a 1366 e 1024 px e aggiornata con **Aggiorna stato**, senza errori JavaScript osservati. Il nuovo campo snooze è stato verificato prima nello stato vuoto e poi con lo snooze reale attivo. Superati i 38 test del bridge e la verifica di sintassi dei due file PHP modificati.

L’operatore **CeSa (@capobuf), Telegram ID 6763365**, ha premuto realmente **Sospendi 2 ore** sul messaggio **6**. Il polling ha salvato la sospensione fino alle **11:15:22 UTC**; un successivo riavvio del servizio ha conservato la stessa scadenza e lo stesso operatore, senza errori di polling osservati.

La durata personalizzata e il promemoria per problema aperto a scadenza sono verificati con API controllate, non con un comando personale e una scadenza reale. La prova live usa un supergruppo senza topic; isolamento dei topic e membri ordinari sono coperti dai test controllati.

Il branch della slice è `issue/7-telegram-snooze`. L’utente ha approvato l’anteprima con la durata esplicita il 28 ottobre 2026, autorizzando pubblicazione e merge.


Correzione dell’anteprima: aggiunta la durata esplicita alla conferma Telegram e al PROBLEM originale, insieme alla scadenza. Verificati gli otto test mirati dello snooze, comprese le etichette delle quattro durate rapide e di un minuto personalizzato. Dopo il successivo snooze reale di otto ore dell’operatore, il messaggio **6** è stato aggiornato tramite Bot API con **Snooze di 8 ore · fino al 28/10/2026 18:16 UTC**, mantenendo invariata la scadenza salvata (**18:16:38 UTC**). Telegram ha confermato la modifica; nessun nuovo incidente o messaggio di prova creato per questa correzione.


Al termine della revisione è stato generato il RECOVERY nativo **9936** dalla pagina **Collaudi**, mentre lo snooze di otto ore era ancora attivo: Telegram ha confermato la modifica dello stesso messaggio **6**, senza nuovo messaggio di ripristino (`recovery_message_id` assente). Lo snooze risulta **resolved**, senza promemoria previsto; il polling non mostra errori. Il PROBLEM di prova **9733** è risolto e l’host isolato rimane disponibile. Prima della pubblicazione sono stati confermati i 38 test del bridge e la sintassi dei due file PHP modificati.


### Esclusione e riattivazione del singolo controllo — slice #8

Salva **Destinazioni e notifiche** per aggiornare le risorse gestite e abilitare le operazioni sui controlli. Il setup riusa lo stesso ruolo e account tecnico: `trigger.update` richiede il tipo **Admin** e scrittura sui gruppi host autorizzati. Le sole API consentite sono `host.get`, `hostgroup.get`, `event.get`, `event.acknowledge`, `trigger.get`, `trigger.update`; le azioni di ruolo sono limitate ad ACK e commento. Il frontend dell’account resta disabilitato. Per gruppi precedentemente associati e poi rimossi si conserva soltanto la lettura necessaria ai RECOVERY. Non viene introdotto un ruolo Telegram supplementare.

1. Nel PROBLEM originale premi **Escludi questo problema**. La conferma mostra host, nome del controllo ed effetto; nessun ID tecnico o comando nel testo principale. Il controllo sarà disattivato in Zabbix per tutti i canali. Gli item e gli altri trigger non vengono modificati.
2. Puoi premere **Escludi controllo**, **Annulla** oppure **Aggiungi un motivo (facoltativo)**. Quest’ultimo apre il campo di risposta nativo Telegram: scrivi normalmente, senza comandi. Il bot usa `ForceReply` per l’operatore che ha premuto il pulsante, accetta da 1 a 500 caratteri e riporta il motivo nella conferma finale del messaggio originale. Scrivere il motivo non applica ancora l’esclusione. Richiesta del motivo e conferma scadono dopo cinque minuti; conferma, identità personale, membership e routing vengono verificati nuovamente prima della modifica.
3. Dopo `trigger.update`, il bridge rilegge stato e identità del trigger. Solo uno stato disabilitato verificato viene presentato come esclusione riuscita. Il messaggio mostra **Controllo escluso in Zabbix** e il pulsante **Riattiva questo controllo**; la riattivazione richiede una nuova conferma. Può restare disponibile anche dopo un RECOVERY, senza ridisegnare l’incidente come aperto.
4. In **Zabbix Talk → Controlli esclusi** (`zabbix.php?action=zabbix.talk.exclusions`) un Super Admin può cercare per host, controllo, ID o operatore e premere **Riattiva**. La conferma nativa precede il POST protetto da CSRF. Stato e identità vengono riletti prima e dopo la modifica. Le riattivazioni frontend registrano l’utente Zabbix effettivo, senza attribuirle a una persona Telegram.

L’identità parte dall’evento Zabbix, non dal testo del pulsante. Sono verificati trigger concreto, host unico, item appartenenti allo stesso host e, per LLD, prototipo di origine e discovery rule sullo stesso host. Il bridge modifica soltanto `triggerid` e `status`: nessun aggiornamento a template, prototipi, item o discovery rule. Trigger su template, scope multi-host, discovery persa, permessi insufficienti e identità modificata sono rifiutati esplicitamente. Un controllo già disabilitato esternamente non viene adottato come esclusione gestita.

Esclusioni e audit persistono nello SQLite privato esistente. L’audit registra operazione, identità Telegram reale o utente Zabbix, istanti, destinazione, messaggio, evento, host, trigger, motivo, stato prima/dopo ed esito. **Collaudi → Diagnostica avanzata → Operazioni Telegram** mostra le ultime otto operazioni, comprese le riattivazioni frontend; lo storico completo resta nel database privato. Le conferme e le risposte duplicate non ripetono la modifica. Le richieste in corso o incerte sopravvivono al riavvio e bloccano nuovi tentativi automatici: verificare stato e audit nativi prima di intervenire dalla configurazione Zabbix. Un aggiornamento Telegram fallito viene segnalato separatamente da una modifica Zabbix riuscita.

Limiti: l’esclusione non chiude artificialmente un evento aperto. La normale rediscovery dello stesso trigger LLD conserva la disabilitazione manuale; cancellazione e ricreazione producono invece una nuova identità, che non viene esclusa automaticamente. Modifiche a espressione, item, origine o host bloccano la riattivazione gestita; una disabilitazione effettuata dalla discovery non viene annullata automaticamente. Se il routing o i diritti di scrittura sono stati rimossi, il frontend segnala il limite: occorre ripristinare l’associazione oppure intervenire nella configurazione nativa Zabbix. Il bridge non impone periodicamente lo stato e non crea un secondo motore di monitoraggio.

#### Anteprima sulla VM — 29 ottobre 2026

- Salvato il setup dalla pagina reale, riutilizzando ruolo 6, gruppo utenti 16, Media Type 110, utente 5, Action 15 e macro 4. Verificati tipo Admin, lista delle sei API, sole azioni ACK/commento, frontend disabilitato e scrittura sui gruppi di collaudo 25 e 27.
- Creato l’host isolato **10817**, `Zabbix-Talk-LLD-Test-8`, senza modificare la fixture precedente 10816. La discovery trapper **75444** e il prototipo **34580** hanno generato i controlli porta 13 (**34581**) e porta 14 (**34582**), con item **75446** e **75447**. PROBLEM nativi **10266** e **10267** → Rich Message **7** e **8** nel supergruppo **test-bot**, senza topic.
- Collaudo API locale, distinto da un click umano: disabilitato soltanto 34581 tramite il codice del bridge e il suo service account. Successiva discovery elaborata con creazione della porta 15 (**34583**, item **75448**): 34581 ancora disabilitato, controlli 34582/34583 e item ancora abilitati. Riattivato 34581 dalla pagina reale, con conferma accettata e audit dell’utente Zabbix; verificata anche l’annullabilità della conferma. Il collaudo locale è identificato come tale nell’audit.
- L’operatore **CeSa (@capobuf), Telegram ID 6763365**, ha realmente richiesto e confermato da Telegram l’esclusione della porta 14, trigger **34582**, evento **10267**. Stato disabilitato riletto in Zabbix e riga corrispondente verificata nella pagina reale. Durante la revisione il testo della conferma è stato semplificato e il motivo facoltativo è stato spostato nel campo di risposta nativo.
- Pagina controllata a 1366 e 1024 px senza scorrimento orizzontale della pagina. Verificati ricerca con risultato e stato vuoto, rifiuto del POST senza CSRF prima del bridge e assenza dei dati del controllo per accessi anonimi. Dopo la correzione della conferma frontend non sono stati osservati errori JavaScript nel flusso di riattivazione.
- **44 test del bridge superati**: comprendono conferme vincolate all’operatore, membership, scope, stato cambiato, scadenza, duplicati, persistenza, errore incerto, riattivazione dopo RECOVERY e motivo scritto in risposta con controllo dell’identità. Il campo del motivo e la riattivazione Telegram dopo RECOVERY sono verificati con API controllate; la prova personale del nuovo campo del motivo resta da confermare. Sintassi PHP verificata sui file modificati.

Riferimenti ufficiali: [trigger.update e tipo Admin](https://www.zabbix.com/documentation/7.4/en/manual/api/reference/trigger/update), [trigger.get e dati LLD](https://www.zabbix.com/documentation/7.4/en/manual/api/reference/trigger/get), [ForceReply](https://core.telegram.org/bots/api#forcereply).

Correzione del motivo durante la revisione: una risposta reale nello stesso supergruppo senza topic conteneva `message_thread_id` del messaggio originale. Il confronto diretto lo interpretava erroneamente come un altro topic. Il flusso ora distingue i topic tramite `is_topic_message`, conserva la destinazione registrata per la conferma e non passa un thread ordinario ai parametri di invio per forum. Superati i due test mirati: risposta in un thread ordinario accettata fino alla conferma finale; identità differente, invio anonimo e topic forum diverso ancora rifiutati. La verifica dal telefono della correzione resta da ripetere.


#### Verifica prima della pubblicazione — 8 novembre 2026

La versione pubblicata include il fix di compatibilità Zabbix **8.0.0** già su `main`. Superati **46 test del bridge**, regressioni PHP sulle notifiche e lint dei PHP della slice. Restano valide come prove storiche 7.4 le esclusioni reali, la rediscovery LLD e la riattivazione frontend del 29 ottobre descritte sopra.

Durante il collaudo su 8.0.0, l’operatore ha usato realmente il campo del motivo sul messaggio **14**, evento **14102**: risposta personale ricevuta nello stesso supergruppo senza topic, motivo riportato nella conferma finale e richiesta poi annullata senza cambiare il trigger. Questo completa la verifica dal telefono della correzione dei thread ordinari. La persistenza del motivo dopo conferma e la riattivazione Telegram dopo RECOVERY restano verificate con API controllate. Il PROBLEM 14102 è stato risolto dal RECOVERY **14103**; nessun nuovo evento generato per la pubblicazione.
