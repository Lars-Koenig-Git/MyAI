# MyAI

MyAI ist ein persönlicher Assistent, der auf deinem eigenen Rechner läuft. Du
stellst eine Frage, MyAI recherchiert im Web und schreibt einen Bericht mit
Quellenlinks. Den Bericht legst du in einem Projekt ab und leitest daraus
To-dos mit Terminen ab. Chats, Dokumente, Kalender, Mail und Erinnerungen
stehen in derselben Oberfläche im Browser.

**Zum Selbstbetreiben.** Dieses Repository stellt ausschließlich den Quellcode
mit Dokumentation und Beispielen bereit. Du betreibst MyAI selbst und trägst
die [Kosten deiner Installation und Dienste](#eigenbetrieb-und-kosten).

<!-- screenshots -->
<p align="center">
  <img src="docs/screenshots/chat-pc-hell.png" alt="MyAI am Computer im hellen Design: ein Chat mit einer Recherche, unter der Antwort stehen die Quellen" width="75%">
  <img src="docs/screenshots/chat-mobil-dunkel.png" alt="Derselbe Chat auf dem Handy im dunklen Design" width="21.6%">
</p>

<details>
<summary>Alle Ansichten, hell und dunkel: Chat, Projekt, Dokument und To-do</summary>

| Ansicht am Computer | Hell | Dunkel |
| --- | --- | --- |
| Chat mit Recherche und Quellen | <img src="docs/screenshots/chat-pc-hell.png" alt="Chat mit Recherche und Quellen am Computer, hell" width="400"> | <img src="docs/screenshots/chat-pc-dunkel.png" alt="Chat mit Recherche und Quellen am Computer, dunkel" width="400"> |
| Projekt | <img src="docs/screenshots/projekt-pc-hell.png" alt="Projekt am Computer, hell" width="400"> | <img src="docs/screenshots/projekt-pc-dunkel.png" alt="Projekt am Computer, dunkel" width="400"> |
| Dokument | <img src="docs/screenshots/dokument-pc-hell.png" alt="Dokument am Computer, hell" width="400"> | <img src="docs/screenshots/dokument-pc-dunkel.png" alt="Dokument am Computer, dunkel" width="400"> |
| To-do | <img src="docs/screenshots/todo-pc-hell.png" alt="To-do am Computer, hell" width="400"> | <img src="docs/screenshots/todo-pc-dunkel.png" alt="To-do am Computer, dunkel" width="400"> |

| Ansicht auf dem Handy | Hell | Dunkel |
| --- | --- | --- |
| Chat mit Recherche und Quellen | <img src="docs/screenshots/chat-mobil-hell.png" alt="Chat mit Recherche und Quellen auf dem Handy, hell" width="200"> | <img src="docs/screenshots/chat-mobil-dunkel.png" alt="Chat mit Recherche und Quellen auf dem Handy, dunkel" width="200"> |
| Projekt | <img src="docs/screenshots/projekt-mobil-hell.png" alt="Projekt auf dem Handy, hell" width="200"> | <img src="docs/screenshots/projekt-mobil-dunkel.png" alt="Projekt auf dem Handy, dunkel" width="200"> |
| Dokument | <img src="docs/screenshots/dokument-mobil-hell.png" alt="Dokument auf dem Handy, hell" width="200"> | <img src="docs/screenshots/dokument-mobil-dunkel.png" alt="Dokument auf dem Handy, dunkel" width="200"> |
| To-do | <img src="docs/screenshots/todo-mobil-hell.png" alt="To-do auf dem Handy, hell" width="200"> | <img src="docs/screenshots/todo-mobil-dunkel.png" alt="To-do auf dem Handy, dunkel" width="200"> |

</details>

*Alle Bilder zeigen erfundene Beispiele, keine echten Konten oder Nachrichten. Die Handy-Bilder zeigen MyAI in einem Browserfenster von 390 Pixeln Breite.*
<!-- /screenshots -->

[Was du damit machst](#was-du-damit-machst) ·
[Schnellstart](#schnellstart) ·
[Datenschutz und Kosten](#datenschutz-und-kosten) ·
[Stand und Grenzen](#stand-und-grenzen) ·
[Entwickeln und prüfen](#entwickeln-und-prüfen)

## Was du damit machst

Die Bilder zeigen ein Beispiel mit einem Testmodell. Antworten, Angebote und
Quellen sind erfunden. So kannst du eine eigene Recherche starten.

1. **Recherchieren.** Wähle am Eingabefeld **Deep Research** und frage zum
   Beispiel „Lohnt sich ein Balkonkraftwerk für eine Mietwohnung?“ MyAI sucht im Web, liest
   die Seiten und schreibt einen Bericht. Die Quellen stehen als Links dabei,
   sodass du sie nachprüfen kannst.
2. **Im Projekt festhalten.** Speichere den Bericht als Quelle in einem
   Projekt wie „Balkonkraftwerk“. Ein Projekt sammelt Chats, Dateien (PDF, Office, OpenDocument,
   Text) und gespeicherte Antworten. Spätere Antworten im Projekt greifen auf
   diese Quellen zurück und nennen die verwendeten Titel.
3. **To-dos anlegen.** Lege aus dem Ergebnis Aufgaben mit Schritten und
   Terminen an, etwa „Angebote vergleichen“ mit den Schritten „Garantie prüfen“
   und „Halterung klären“. Im Chat zeigt „Zeig meine offenen Aufgaben“ den aktuellen
   Stand.

Dazu kommt, was ein Assistent im Alltag braucht.

- **Dokumente und Tabellen schreiben.** Texte, Markdown und Tabellen liegen
  auf deinem Rechner. Änderungsvorschläge, Versionen und ungespeicherte
  Entwürfe bleiben nachvollziehbar.
- **Dateien aus dem Chat erstellen.** MyAI baut auf Wunsch Excel-, PowerPoint-,
  Word- und PDF-Dateien. Folien und Word-Dateien haben dabei MyAIs eigenes Design.
- **PDFs ausfüllen und unterschreiben.** Du öffnest ein Dokument und setzt deine
  Unterschrift mit Finger, Maus oder als Foto ein. Es ist ein Bild deiner
  Unterschrift, keine qualifizierte elektronische Signatur.
- **Fotos vom Handy aus suchen.** Das Handy fragt dafür deinen gekoppelten PC,
  der die Fotos durchsucht hat.
- **Terminal am PC (optional).** Unter „Für Entwickler“ schaltest du ein Terminal
  ein. Das Modell kann es weder lesen noch bedienen.
- **Kalender und Mail im Blick behalten.** Es gibt einen lokalen Kalender.
  Kalender von Google, Outlook, iCloud und CalDAV lassen sich anbinden oder mit
  allen Terminen **ganz in MyAI übernehmen**. Kalenderdateien (ICS) kannst du
  importieren. Mails suchst und liest du
  in MyAI, Antworten bereitet MyAI vor. Einzelne Nachrichten bestätigst du vor dem Versand. Wenn du eine
  Abwesenheitsantwort freigibst, antwortet MyAI im gewählten Zeitraum
  automatisch mit deinem Text.
- **Erinnerungen finden.** MyAI merkt sich, was du ihm anvertraust, und findet
  es per Stichwort wieder. Je Thema stellst du ein, ob MyAI nachfragt, selbst
  speichert oder nichts merkt.
- **Mit der Stimme arbeiten (optional).** Nach Einrichtung der Sprachdateien liest MyAI
  lokal vor und erkennt Diktate standardmäßig mit Whisper auf deinem Rechner.
  Mit einem hinterlegten Mistral-Schlüssel kannst du für Diktate „Über Mistral“ wählen.
- **Geräte abgleichen und sichern.** Zwei MyAI im selben Netz gleichen sich
  direkt ab. Eine verschlüsselte Sicherung speicherst du als Datei oder in
  Google Drive.
- **Eigene Werkzeuge anbinden.** Über MCP lassen sich weitere Dienste
  freigeben, Werkzeug für Werkzeug und mit Vorschau vor jedem Aufruf.
- **Erweiterungen installieren.** Unter **Erweiterungen** (am Handy unter
  „Mehr“) stehen zusätzliche Bereiche. Sie liegen in einem eigenen Repository und
  gehören nicht zu diesem Quellcode. MyAI installiert nur, was mit dem
  Schlüssel des Projekts unterschrieben ist, und erst, wenn du zustimmst.

## Eigenbetrieb und Kosten

Du installierst und verwaltest MyAI auf deinen Geräten. Das Projekt betreibt
keine Server für deine Installation und stellt weder Konten noch API-Schlüssel,
Modellzugänge oder Guthaben bereit. Für den lokalen Start am Computer brauchst
du weder ein Google- noch ein Microsoft-Konto.

| Wenn du diese Funktion nutzen möchtest | Was du selbst einrichtest |
|---|---|
| Chat | Ein lokal betriebenes Modell oder einen eigenen Zugang bei einem Modellanbieter |
| Websuche und Recherche | Einen Suchdienst mit deinem eigenen Zugang |
| Mail ohne eigene Registrierung | Ein Passwort für andere Programme (App-Passwort) bei deinem Mailanbieter, etwa Gmail, GMX, WEB.DE, iCloud, Telekom oder Yahoo. MyAI führt durch die Schritte. |
| Kalender ohne eigene Registrierung | Die private Kalenderadresse von Google, Outlook oder iCloud (nur lesen) oder einen CalDAV-Zugang |
| Gmail, Google Kalender oder Google Drive über die Google-Anmeldung | In deinem eigenen Google-Cloud-Projekt die benötigten APIs aktivieren und [MyAI als OAuth-Anwendung registrieren](https://developers.google.com/identity/protocols/oauth2/native-app) |
| Outlook oder Microsoft-Kalender über die Microsoft-Anmeldung | [MyAI in Microsoft Entra registrieren](https://learn.microsoft.com/de-de/entra/identity-platform/quickstart-register-app) und die benötigten Berechtigungen einrichten |

Für die Anmeldung über Google oder Microsoft reicht dein persönliches Konto
allein nicht aus. Du verwendest die Anmeldedaten deiner eigenen App-Registrierung.
Outlook, Hotmail und Live nehmen kein Passwort von anderen Programmen an. Ohne
Registrierung bleibt dort nur, die Mails an ein anderes Postfach weiterzuleiten.
Hinweise zur Konfiguration findest du unter [Stand und Grenzen](#stand-und-grenzen)
und in der [Android-Anleitung](platforms/android/README.md).

**Du trägst die Kosten** für den Betrieb und für alle externen Dienste, die du
nutzt. Prüfe vorab die Preise und Nutzungslimits deiner Anbieter. Das Projekt
übernimmt keine Gebühren und sagt weder Support noch Verfügbarkeit, Wartung
oder künftige Updates zu. Es gilt die [Lizenz](LICENSE).

## Schnellstart

MyAI bringt kein Modell mit. Du richtest im ersten Schritt ein Modell bei
einem Anbieter mit eigenem Schlüssel ein oder verbindest ein Modell, das auf
deinem Rechner läuft.

**Voraussetzungen**

- Linux x86-64 mit Python 3.13 oder Windows x64 mit Python 3.14
- Internet für die Installation der Pakete
- ein Browser
- Node.js 22 in der aktuellen Fassung, nur für die JavaScript-Tests

### Linux

Öffne im Quellordner ein Terminal und richte die Pythonumgebung ein.

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: --require-hashes \
  -r requirements-demo.lock -r requirements-brain-db.lock
```

Das ist dieselbe Einrichtung wie in der Prüfung des Projekts. Jede Datei wird
gegen ihre Prüfsumme geprüft. Starte danach MyAI.

```sh
sh start_myai.sh
```

Mit `sh` funktioniert der Start auch dann, wenn die Datei nach dem Entpacken
kein Ausführungsbit hat. Ist es gesetzt, genügt `./start_myai.sh`. Beim ersten
Start fragt das Skript nach einem Benutzernamen und einem Passwort. Es legt ein
geschütztes Profil mit verschlüsselter Datenbank an und öffnet MyAI im Browser
unter `http://127.0.0.1:8765`. Ohne grafische Oberfläche fragt es im Terminal.
Die Daten liegen in `runtime-data/assistant` im Quellordner.

Ob die Voraussetzungen erfüllt sind, zeigt dieser Befehl. Er legt keine Daten
an.

```sh
.venv/bin/python run_myai.py --check
```

`bash setup_myai_linux.sh` richtet dieselbe Umgebung ein und legt zusätzlich
einen Eintrag im Anwendungsmenü an.

### Windows

Öffne im Quellordner eine Eingabeaufforderung. Du brauchst Python 3.14.

```bat
setup_myai_windows.cmd
start_myai.cmd
```

Das Setup legt die Pythonumgebung unter `%LOCALAPPDATA%\MyAI\venv` an und
lädt eine geprüfte Programmdatei für die lokale Spracherkennung, aber keine
Modelle. Die Daten liegen unter `%LOCALAPPDATA%\MyAI\assistant`.

Ob die Voraussetzungen erfüllt sind, zeigt dieser Befehl in der
Eingabeaufforderung. Er legt keine Daten an.

```bat
"%LOCALAPPDATA%\MyAI\venv\Scripts\python.exe" run_myai.py --check
```

### Android

Es gibt kein fertiges Paket zum Herunterladen. Die Android-Quellen und die
Bauanleitung für das Galaxy S21 stehen in
[platforms/android/README.md](platforms/android/README.md). Der Bau braucht
vorbereitete Werkzeuge und Bibliotheken und ist als Entwicklungsfassung
gedacht.

### Erste Schritte in MyAI

1. **Modell einrichten.** Öffne die Modellauswahl und wähle **Anbieter
   verbinden oder verwalten**. Trage den Schlüssel deines Anbieters ein und
   wähle ein Modell. Oder verbinde ein Modell, das auf deinem Rechner läuft.
2. **Websuche einrichten.** Unter **Einstellungen → Verbindungen → Websuche**
   wählst du einen Suchdienst und trägst seinen Schlüssel ein. MyAI nutzt nur
   den Dienst, den du dort eingestellt hast. **Verbindung testen** prüft den
   Schlüssel.
3. **Loslegen.** Stelle im Chat eine Frage oder lege ein Projekt an.

## Datenschutz und Kosten

MyAI läuft lokal. Welche Daten andere Dienste erhalten, hängt von den
Modellen, Verbindungen und Automationen ab, die du einrichtest.

**Auf dem Gerät gespeichert** sind Chats, Dokumente, To-dos, Termine,
Erinnerungen, hochgeladene Dateien, lokale Kopien von Mail und Kalender sowie
die Zugangsdaten zu deinen Konten. Die Zugangsdaten liegen verschlüsselt. Ein
Profil, das mit `start_myai.sh` oder `start_myai.cmd` angelegt wurde, hat
zusätzlich ein Passwort und eine verschlüsselte Datenbank.

Die wichtigsten Datenflüsse im Überblick

| Was | Wohin | Wann |
|---|---|---|
| Deine Nachricht und der Verlauf | zum Modell, das du gewählt hast | bei jeder Antwort. Bei einem Modell auf deinem Rechner bleibt es dort. |
| Freigegebene Inhalte und Erinnerungen | mit der Anfrage zum Modell | wenn MyAI sie für die Antwort heranzieht. Was dafür freigegeben ist, steuerst du unter „Was MyAI darf“ und im Bereich „Wissen und Verhalten“. Bei einem Modell im Netz liegen sie danach auch beim Anbieter, nach dessen Bedingungen. |
| Deine Sprachaufnahme | an Mistral (`voxtral-mini-transcribe-3-1`) | nur bei „Über Mistral“. MyAI zeigt dann „Deine Aufnahme geht zur Erkennung an Mistral.“ |
| Suchbegriffe | zum Suchdienst, den du gewählt hast | bei Websuche und Recherche |
| Abgerufene Seiten | von der jeweiligen Website auf deinen Rechner, der gelesene Text danach zum Modell | bei Recherche und beim Lesen von Links. Unter „Websuche“ legst du fest, welche Seiten MyAI nie oder nur besucht. |
| Mail und Kalender | zwischen deinem Rechner und deinem Anbieter | nach deiner Anmeldung. Angemeldete Kalender werden etwa einmal pro Minute abgeglichen, Kalenderadressen etwa alle 15 Minuten, solange MyAI läuft. Wer eine Kalenderadresse kennt, sieht alle Termine darin. Freigegebene Abwesenheitsantworten werden automatisch versendet. |
| Automationen | wie im Chat zu Modell, Suchdienst und Anbietern | im Hintergrund, solange MyAI läuft, auch wenn du keinen Chat geöffnet hast |
| Gekoppelte Geräte | direkt zwischen deinen Geräten | beim Abgleich. Geräte desselben Kontos gleichen Modell- und Suchschlüssel automatisch ab. Bei manuell gekoppelten Geräten gibst du jeden Schlüssel einzeln frei. |
| Fotosuche vom Handy | Suchwörter zu deinem PC, gefundene Bilder zurück auf das Handy | wenn du am Handy suchst und der PC gekoppelt und erreichbar ist |
| Externe Sicherung | in eine Datei oder in deinen Google Drive | nur wenn du sicherst. MyAI verschlüsselt die Kopie vorher auf dem Gerät mit deinem Wiederherstellungspasswort. Die Zugangsdaten sind nicht im Archiv. |
| Externe Werkzeuge (MCP) | zum verbundenen Dienst | wenn du einen Aufruf mit den angezeigten Eingaben freigibst |
| Liste der Erweiterungen | von GitHub auf deinen Rechner | wenn du „Erweiterungen“ öffnest. GitHub sieht dabei wie bei jedem Abruf deine IP-Adresse. Welche Dienste eine Erweiterung nutzt, zeigt sie selbst. |
| Downloads | vom jeweiligen Server auf deinen Rechner | bei der Installation und bei Dateien, die du selbst anstößt |

**Diktieren über Mistral** kostet je nach Tarif etwa 0,0035–0,008 US-Dollar
pro Minute. Laut Mistral liegen die Daten in der EU. Im Gratistarif darf
Mistral Eingaben zum Training nutzen. Bei bezahltem Zugang kannst du dem
unter „Privacy“ widersprechen. Ohne Netz oder bei einem Ausfall übernimmt
Whisper die Erkennung dieser Aufnahme auf deinem Rechner.

**Verbrauch im Blick behalten.** Eine gründliche Recherche kann mehrere
kostenpflichtige Anfragen auslösen. Auch Automationen im Hintergrund oder
mehrere gleichzeitig laufende Chats können Kosten verursachen.

**Wenig weitergeben.** Wer möglichst wenig senden will, wählt ein Modell auf
dem eigenen Rechner und schaltet unter **Websuche** den **Webzugriff** aus.
Prüfe auch die Modellauswahl für Hintergrundaufgaben und Automationen.
Verbundene Konten, externe Werkzeuge, Geräteabgleich und die Drive-Sicherung
arbeiten unabhängig vom Schalter für die Websuche.

Schütze den Datenordner und deine Sicherungen auch dann, wenn das Profil
verschlüsselt ist. Mehr dazu steht in [SECURITY.md](SECURITY.md).

## Stand und Grenzen

Diese Quellausgabe ist ein Zwischenstand. Getestet wurde mit
erfundenen Daten und einem künstlichen Modellanbieter. Die Qualität mit echten
Modellen ist nicht abgenommen.

**Konten und Anmeldung**

- **Google.** Googles Freigabe für weitere Nutzer fehlt. Bei einer eigenen
  Registrierung im Testmodus können sich nur eingetragene Testnutzer anmelden.
- **Outlook unter Windows.** Die letzte Anmeldung bei Outlook-Mail endete mit
  „Bad Request“. Die Ursache ist noch offen. Der Microsoft-Kalender ist
  eingebaut, wurde aber nicht mit einem echten Konto abgenommen.
- **Kalender übernehmen.** Die Übernahme wurde mit erfundenen Kalendern geprüft,
  nicht mit echten Konten. Behalte den alten Kalender, bis du deine Termine in
  MyAI durchgesehen hast.
- **Eigene Clients.** Der Quellstand bringt keine Anmelde-Clients für Google
  und Microsoft mit und führt nicht durch ihre Einrichtung. Wer diese Dienste
  nutzen will, legt beim Anbieter einen eigenen Client an. Er wird über die
  Umgebungsvariablen `MYAI_MAIL_GOOGLE_CLIENT_ID`,
  `MYAI_MAIL_MICROSOFT_CLIENT_ID` und die gleich benannten
  `MYAI_CALENDAR_…`-Variablen übergeben. Für die Drive-Sicherung trägst du
  den Client in der Sicherungsansicht ein.
- **Weitere Anbieter.** iCloud, andere CalDAV-Kalender, Kalenderadressen und
  IMAP/SMTP-Postfächer sind eingebaut, aber nicht mit echten Konten geprüft.

**Android**

- Die App ist eine Entwicklungsfassung. Sie wurde nicht auf einem
  physischen Galaxy S21 abgenommen. Das gilt auch für die Google- und
  Microsoft-Anbindung.
- Für eine öffentliche Ausgabe fehlen ein Veröffentlichungszertifikat und die
  Freigabe der mitgelieferten Sprachdateien.

**Sonstiges**

- Das Design von Folien und Word-Dateien aus dem Chat lässt sich in MyAI nicht
  ändern. Eine hochgeladene Datei wird nicht direkt bearbeitet: MyAI erstellt
  eine neue, das Design des Originals geht dabei nicht mit.
- Das Terminal wurde in der fertigen Windows-App noch nicht geprüft, die
  Fotosuche vom Handy noch nicht auf einem echten Gerät.
- Lokale Sprache, Fotosuche und Suche nach Bedeutung brauchen zusätzliche
  Modelldateien, die dieser Quellordner nicht enthält.
- Mailregeln, Briefings im Hintergrund und der Geräteabgleich sind eingebaut,
  aber nur mit Testkonten geprüft.
- Die Oberfläche ist deutsch.

## Entwickeln und prüfen

Für die Quellprüfung brauchst du Node.js 22 und die Pythonumgebung aus
dem Schnellstart. Unter Linux verwendest du diesen Befehl.

```sh
.venv/bin/python tools/check_source.py
```

Unter Windows verwendest du die Eingabeaufforderung.

```bat
"%LOCALAPPDATA%\MyAI\venv\Scripts\python.exe" tools\check_source.py
```

Der Befehl exportiert den Quellstand in einen temporären Ordner und führt
dort die Python-Tests (`pytest`) und die JavaScript-Tests (`node --test`, mit
Node.js 22) mit erfundenen Daten aus. Unter Linux laufen alle Python-Tests,
unter Windows die Teile, die sich dort anders verhalten, etwa Installation,
Start, Verschlüsselung, Dateien, Abgleich und Sicherung. Der Workflow
**Source verification** unter `.github/workflows` tut dasselbe auf Ubuntu mit
Python 3.13 und auf Windows mit Python 3.14.

Die Weboberfläche liegt in `myai/web`, die Anwendung in `myai/app`. Die
Android-Hülle steht in `platforms/android`, die Werkzeuge zum Paketbau in
`tools`.

## Lizenz und Herkunft

MyAI steht unter der **AGPL-3.0-or-later** ([LICENSE](LICENSE)) und baut auf
Odysseus auf. Herkunft und Änderungen beschreibt [NOTICE.md](NOTICE.md).
Eingebettete Bestandteile behalten ihre eigenen Lizenzen und Hinweise,
nachzulesen in [licenses/ACKNOWLEDGMENTS.md](licenses/ACKNOWLEDGMENTS.md) und
[licenses/](licenses/).

[Mitwirken](CONTRIBUTING.md) · [Sicherheit](SECURITY.md)
