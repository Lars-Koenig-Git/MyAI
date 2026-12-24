# MyAI für Android bauen

Die Android-Hülle startet MyAI als Dienst im App-Profil und öffnet die lokale
Oberfläche in einem WebView. In diesem Verzeichnis liegen der Quellcode für die
Hülle, den Passwortdialog, die Sprachanbindung und Kalendererinnerungen sowie die
Hinweise auf ihre Fremdkomponenten. [Hinweise zur Sprachlaufzeit](../../platforms/android/voice_notices/SOURCES.md)

Es gibt kein fertiges APK zum Herunterladen. Wer MyAI auf Android haben will,
baut es selbst aus diesem Quellordner. Der Bau braucht Linux x86-64, Python 3.13
und vorbereitete Werkzeuge und Bibliotheken (Android-SDK und NDK, Rust,
Gradle, native Python-Laufzeit). Diese Eingaben liegen nicht im Quellordner;
die Abschnitte unten nennen sie samt Prüfsummen. Wie du MyAI am Computer
startest, steht in der [README](../../README.md).

Die Entwicklungsfassungen werden für ARM64 und x86-64 gebaut. Ein
x86-64-Emulatortest prüft das Update mit einem geschützten Profil. Der direkte
Abgleich wurde auch zwischen der Android-App im Emulator und dem installierten
Linux-Desktop mit künstlichen Profilen geprüft. Die gemeinsame Abnahme auf dem
physischen Telefon und dem Computer steht aus.

Wenn Android ein mitgeliefertes Archiv nur teilweise entpacken kann,
meldet MyAI den Fehler beim Start. Nach dem Schließen und erneuten Öffnen
versucht die App das Archiv erneut. Das Profil liegt separat von den
entpackten App-Dateien.

Der lokale Bau aus einer frischen Quellfassung wurde unter Linux für x86-64
und ARM64 geprüft. Im x86-64-Emulator ließ sich ein geschütztes Profil anlegen
und nach dem Neustart wieder öffnen. Der ARM64-Bau verwendete die unten
beschriebenen vorbereiteten Sprachmodelle und Bibliotheken. Für eine
öffentliche Android-Ausgabe stehen die Prüfung der mitgelieferten Binärteile,
Modelle und Stimmen sowie die Release-Signatur aus. Einstiegspunkte für die
Quellprüfung sind `main.py`, `HostWebView.java` und `patch_activity.py`.
Die Whisper-Brücke lässt sich mit den angegebenen Versionen von NDK und
CMake für ARM64 und x86-64 bauen. Die Werkzeuge und das vollständige
APK-Packaging sind separat erforderlich. [Whisper-Bauanleitung](../../platforms/android/voice_whisper/README.md)

Die lokale Paketierung entfernt zwei bekannte, von den gepinnten Android-Werkzeugen
neu erzeugte SDK-Metadatendateien nur nach Prüfung ihrer festen SHA-256-Werte.
Derselbe Cache kann nach einem nativen Bau Python-Bytecode des NDK enthalten.
Die nächste Prüfung räumt passende Import-Zwischenspeicher auf und vergleicht
das entpackte NDK erneut bytegenau mit seinem geprüften Archiv.
Dafür wird kein historischer Buildbeleg benötigt. Andere oder verlinkte Dateien
werden nicht entfernt; bei Abweichungen bricht die Bereinigung ab. Diese Änderung
allein stellt die noch fehlenden Build-Eingaben nicht bereit.
Der Paketierer akzeptiert eine vorbereitete Linux-Bauumgebung über
`--build-root` und ein passendes Distributionsmanifest über `--manifest`.
Er prüft den nativen Baubeleg, die Dateihashes und die Architektur der
Distribution. Das Quellpaket enthält die Prüfroutinen und deren Pins.
Der Archivquellcode, der Treiber und die nativen Bibliotheken von SQLCipher
haben eigene Pins je Architektur. Der Staging-Helfer kann diese Eingaben aus
einem vorbereiteten Ordner übernehmen. [SQLCipher-Pins](../../tools/android/sqlcipher-build-inputs.json)
Der Paketierer kann vorbereitete Spracharchive, Gewichte und die
ABI-spezifische Whisper-Bibliothek über Dateipfade übernehmen.
Der Paketierer prüft die gepinnten Inhalte vor dem Einbetten. Für die
öffentliche APK steht die Freigabe der mitgelieferten Bestandteile aus.
Die Thorsten-Modellkarte nennt Lessac als Basis. Die Lessac-Modellkarte
verweist auf einen Datensatz mit Lizenz für Forschungszwecke. Die Freigabe
der daraus trainierten Stimme für eine Veröffentlichung ist gesondert zu
prüfen. [Lessac-Modellkarte](https://huggingface.co/rhasspy/piper-voices/blob/main/en/en_US/lessac/high/MODEL_CARD) · [Lizenz des Trainingsdatensatzes](https://www.cstr.ed.ac.uk/projects/blizzard/2013/lessac_blizzard2013/license.html)
Das APK enthält die verfügbaren Lizenztexte und ein Verzeichnis mit ihren
Prüfsummen. Dazu zählen die Hinweise für MyAI, Python, OpenSSL und SQLite
sowie bei geschützten Profilen der Python-Treiber und SQLCipher Community.
[Originale SQLCipher-Lizenz](https://github.com/sqlcipher/sqlcipher/blob/v4.20.0/LICENSE.md)

## APK aus vorbereiteten Eingaben bauen

Lege im entpackten Quellordner unter Linux eine `.venv` mit Python 3.13 an.
Installiere die mitgelieferten Abhängigkeiten mit `--require-hashes`.

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements-demo.lock -r requirements-brain-db.lock
.venv/bin/python tools/android/package_app.py --help
```

Setze `MYAI_ANDROID_CACHE` auf den absoluten Pfad der vorbereiteten
Build-Umgebung und `MYAI_ANDROID_MANIFEST` auf deren Manifest für ARM64.
Verwende den Cache an dem Ort, an dem seine Werkzeuge eingerichtet wurden.
Der native Baubeleg verweist auf das zugehörige Rust-Sysroot. Wähle einen
neuen Namen für den Arbeitsordner im Cache.

```sh
.venv/bin/python tools/android/package_app.py --package --arch arm64-v8a \
  --build-root "$MYAI_ANDROID_CACHE" --manifest "$MYAI_ANDROID_MANIFEST" \
  --work "$MYAI_ANDROID_CACHE/myai-app-package-arm64"
```

Für Offline-Sprache ergänzt du `--voice` mit den passenden Archiv-, Modell-
und Bibliothekspfaden. Für das geschützte Profil ergänzt du `--brain` und die
SQLCipher-Eingaben. `--installable` erzeugt eine lokal signierte Fassung mit
einem eigenen Entwicklungsschlüssel in der Build-Umgebung und verlangt ohne
`--isolated-test` die Microsoft-Anschlüsse (`--microsoft-mail-client-id` oder
`MYAI_ENTRA_APP_ID`, optional zusätzlich `--microsoft-calendar-client-id`;
`--require-microsoft` erzwingt diese Pflicht auch bei anderen Bauen). Die
öffentliche Release-Signierung erfolgt separat.

Wenn du die native Python- und OpenSSL-Laufzeit selbst gebaut hast, verwende
`--brain --brain-build-driver --brain-source-archive PFAD` mit dem festgelegten
SQLCipher-Quellarchiv. Die Paketierung baut den Treiber gegen die Bibliotheken
dieser Distribution und prüft ihre Hashes vor dem Einbetten.
[Version, Quelladresse und Prüfsumme von SQLCipher](../../tools/android/sqlcipher-build-inputs.json)

### Thorsten Scratch als experimentelle Offline-Stimme

Die optionale Scratch-Stimme verwendet laut Modellkarte eigene CC0-Aufnahmen
des Autors und einen eigenen Trainingsstart. Der Autor beschreibt Unterschiede
bei Aussprache und Betonung. `--voice` allein wählt weiterhin Thorsten-high.
[Modellkarte](https://huggingface.co/Thorsten-Voice/Piper-Scratch/blob/d3a970797980dbc61b50bba8852a1728426d46bc/README.md)

Lade `de_DE-thorsten_scratch-medium.onnx` (rund 64 MB),
`de_DE-thorsten_scratch-medium.onnx.json` und `README.md` aus der festgelegten
Revision in denselben neuen Ordner. Die Umwandlung prüft die drei Eingaben
und erzeugt ein ONNX-Modell mit Sherpa-Metadaten, die Tokenliste und die
originale Modellkarte. Der folgende Lock gilt für Linux x86-64 mit Python 3.13
und baut auf der oben eingerichteten `.venv` auf.
[Dateien der Modellrevision](https://huggingface.co/Thorsten-Voice/Piper-Scratch/tree/d3a970797980dbc61b50bba8852a1728426d46bc) ·
[Prüfsummen](../../tools/android/scratch-voice-inputs.json)

```sh
.venv/bin/python -m pip install --no-deps --require-hashes -r tools/android/scratch-voice-conversion.lock
.venv/bin/python tools/android/prepare_scratch_voice.py \
  --input "$MYAI_SCRATCH_DOWNLOADS" --output "$MYAI_SCRATCH_PREPARED"
```

Baue die eSpeak-Daten unter Linux aus dem angegebenen Quellarchiv. Der
geprüfte Bau lief mit CMake 4.4.5, GCC 13 und Make. Der Helfer prüft die
Quelle und die erzeugte Datei per SHA-256. Als Ausgabe verwende einen
neuen Pfad. [Quelle, Optionen und Prüfsummen](../../tools/android/espeak-data-inputs.json)

```sh
.venv/bin/python tools/android/build_espeak_data.py --cmake "$MYAI_CMAKE" \
  --source-archive "$MYAI_ESPEAK_SOURCE" --output "$MYAI_ESPEAK_DATA"
```

Ergänze beim APK-Bau `--voice --voice-scratch "$MYAI_SCRATCH_PREPARED"`
und `--voice-espeak-data "$MYAI_ESPEAK_DATA"`. Zum Nachbauen der älteren
Entwicklungsausgabe akzeptiert MyAI auch das gepinnte Datenarchiv von Sherpa.
Ohne Dateipfad erwartet MyAI das Archiv unter
`runtime-assets/android-voice/espeak-ng-data.tar.bz2`. Die Hörabnahme auf
dem Telefon steht aus.
[Älteres Datenarchiv](https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/espeak-ng-data.tar.bz2) ·
[Herkunft der Laufzeit](../../platforms/android/voice_notices/SOURCES.md)

### Neu trainiertes Thorsten-medium erproben

Lade Modell, Konfiguration und `MODEL_CARD` aus der festgelegten Revision
herunter. Speichere das in den Bau-Pins verlinkte README des Repositoriums
als `UPSTREAM-README.md` im gleichen Ordner. Die gleichen festgelegten
ONNX-Bauwerkzeuge wie bei Scratch bereiten die Stimme vor. Dabei übernimmt
das Skript die Sprechparameter aus der Originalkonfiguration.
[Modelldateien und Prüfsummen](../../tools/android/medium-voice-inputs.json)

```sh
.venv/bin/python tools/android/prepare_scratch_voice.py --variant medium \
  --input "$MYAI_MEDIUM_DOWNLOADS" --output "$MYAI_MEDIUM_PREPARED"
```

Wähle beim APK-Bau `--voice --voice-medium "$MYAI_MEDIUM_PREPARED"` mit
`--voice-espeak-data "$MYAI_ESPEAK_DATA"`. Die Bauquittung nennt die gewählte
Stimme. Der Geräteversuch prüft die Hörqualität getrennt vom Paketbau.

### Native Vorlesebibliothek aus festgelegten Quellen bauen

Speichere die Quellarchive mit den Dateinamen aus den Bau-Pins in einem
Ordner. Speichere Microsofts NuGet-Paket 1.23.2 dort als
`onnxruntime.nupkg`. Der Helfer prüft die Archivbytes, baut Sherpas Android-JNI
offline und prüft die beiden Bibliotheken samt Lizenzdateien. Verwende den
festgelegten Android-NDK sowie die in den Bau-Pins genannten CMake- und
Ninja-Versionen. [Bau-Pins und Downloads](../../tools/android/sherpa-runtime-inputs.json)

```sh
.venv/bin/python tools/android/build_sherpa_runtime.py --arch arm64-v8a \
  --inputs "$MYAI_SHERPA_INPUTS" --ndk "$MYAI_ANDROID_NDK" \
  --cmake "$MYAI_CMAKE" --ninja "$MYAI_NINJA" --output "$MYAI_SHERPA_RUNTIME"
```

Ergänze beim APK-Bau `--voice --voice-runtime "$MYAI_SHERPA_RUNTIME"`
mit den passenden Stimm- und Sprachdaten. Die Java-Bindings kommen aus dem
geprüften Sherpa-Archiv und sind weiterhin eine Eingabe. Die Packquittung
nennt beide nativen Bibliotheken. Das Herkunftsmanifest und die Lizenztexte
liegen im APK bei den übrigen Sprachdateien.
[Herkunft der Bibliotheken](../../platforms/android/voice_notices/SOURCES.md)

## Release zum Signieren vorbereiten

Bereite die Release-Abhängigkeiten im Gradle-Cache vor. Baue mit
`--unsigned-release`, einem expliziten Android-Versionscode und den
Microsoft-Anschlüssen (`--microsoft-mail-client-id` oder `MYAI_ENTRA_APP_ID`,
optional getrennt `--microsoft-calendar-client-id`). Dieser Weg verlangt
Calendar und Mail wie auch `--installable` ohne `--isolated-test` als
Produktpaket, führt den Release-Lint aus, prüft `android_promised_connections.json`
samt Manifest-Callbacks und übergibt eine unsignierte APK mit Baubeleg.

```sh
python3 tools/android/prepare_gradle.py --prepare --release --arch arm64-v8a
.venv/bin/python tools/android/package_app.py --package --arch arm64-v8a \
  --build-root "$MYAI_ANDROID_CACHE" --manifest "$MYAI_ANDROID_MANIFEST" \
  --work "$MYAI_ANDROID_CACHE/myai-app-package-release" \
  --unsigned-release --numeric-version "$MYAI_ANDROID_VERSION" \
  --microsoft-mail-client-id "$MYAI_ENTRA_APP_ID"
```

Richte vor der Signierung die APK mit `zipalign -P 16 4` aus. Verwende dann
`apksigner sign` mit dem Veröffentlichungsschlüssel auf dem dafür vorgesehenen
Rechner. Verwende einen neuen Ausgabepfad und behalte die unsignierte APK.
MyAI prüft danach den Inhalt, das Zertifikat, die Paketkennung und die
Ausrichtung. Lege dafür auch das originale `provenance.json` und den
Lint-XML-Bericht der Release-Variante zur Bauquittung. [Signierwerkzeug](https://developer.android.com/tools/apksigner) · [Ausrichtungswerkzeug](https://developer.android.com/tools/zipalign)

```sh
python3 tools/android/verify_release.py --build-tools "$MYAI_ANDROID_BUILD_TOOLS" \
  --unsigned-apk "$MYAI_UNSIGNED_APK" --signed-apk "$MYAI_SIGNED_APK" \
  --receipt "$MYAI_PACKAGE_RECEIPT" --lint-report "$MYAI_RELEASE_LINT_XML" \
  --provenance "$MYAI_BUILD_PROVENANCE" --signer-sha256 "$MYAI_RELEASE_CERT_SHA256"
```

Ergänze für ein direktes Update `--previous-apk "$MYAI_PREVIOUS_APK"` mit
der bisher verwendeten APK für dieselbe Architektur. Der Prüfer kontrolliert
auch deren Signatur und vergleicht Zertifikat, Paketkennung und Versionscode.
Verwende einen höheren Versionscode als zuvor. Der Bericht bindet beide
APK-Dateien per SHA-256. Maßgeblich für das Installieren ist die tatsächlich
installierte Fassung. Eine Prüfung des Datenbestands auf dem Zielgerät folgt
nach dem APK-Vergleich.

Eine Entwicklungsfassung und eine spätere Veröffentlichung mit anderem
Zertifikat brauchen einen eigenen Umstiegsweg. Sichere den lokalen
Entwicklungsbestand vor dem Wechsel und prüfe die Wiederherstellung auf
einem getrennten Testprofil. Die Sicherung findest du in der App unter **Einstellungen → Daten → Sicherung und Wiederherstellung**.

## Microsoft-Kalender beim Paketbau einrichten

Für Releases (`--unsigned-release`), installierbare Produktpakete
(`--installable` ohne `--isolated-test`) und Bauten mit `--require-microsoft`
sind Microsoft-Kalender und Outlook Pflicht; bei Debug- und Emulator-Bauten
(`--isolated-test`) bleiben sie optional. Registriere in Microsoft
Entra einen öffentlichen Client unter **Mobile and desktop applications**.
Hinterlege `msal<ANWENDUNGS-ID>://auth` als benutzerdefinierte Rückgabe-URI.
Wähle die Kontotypen passend zur Installation und verwende für den Kalender
die delegierten Rechte `User.Read` und `Calendars.Read`. Die App fordert
zusätzlich `offline_access` für die Erneuerung des Lesezugriffs an.
[Anwendungsregistrierung](https://learn.microsoft.com/en-us/entra/identity-platform/how-to-add-redirect-uri) · [Autorisierung mit PKCE](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow)

Setze `--microsoft-mail-client-id "$MYAI_ENTRA_APP_ID"` (oder
`MYAI_ENTRA_APP_ID` in der Umgebung); ohne gesondertes
`--microsoft-calendar-client-id` verwendet der Kalender automatisch dieselbe
Anwendungs-ID. Ergänze `--microsoft-calendar-client-id` nur für eine eigene
Kalenderregistrierung. Richte in der genutzten Entra-Anwendung die geforderten
Kalenderrechte ein. Beide Schalter nehmen eine Anwendungs-ID im UUID-Format an.
Danach erscheint der Anschluss unter **Kalender → Konto verbinden → Microsoft
Kalender**. Die Anmeldung öffnet den Systembrowser und führt in dieselbe
MyAI-Sitzung zurück. Bei einem Prozessneustart beginne die Anmeldung erneut.
Der Client benötigt kein Clientgeheimnis. Die echten Microsoft-Konten und Geräte
stehen noch zur Abnahme aus.

## Outlook auf Android einrichten

Setze beim Paketbau `MYAI_ENTRA_APP_ID` auf die öffentliche Anwendungs-ID.
Mit `--microsoft-mail-client-id` kannst du für einen einzelnen Bau eine andere
Anwendungs-ID wählen.
Registriere den öffentlichen Entra-Client und `msal<ANWENDUNGS-ID>://auth`
wie beim Microsoft-Kalender. Kalender und Outlook können dieselbe App-ID
verwenden. MyAI fordert für das Postfach `User.Read`, `Mail.Read` und
`offline_access` an. **Senden erlauben** fordert `Mail.Send` separat
an und bindet die Freigabe an das ausgewählte Konto. Bei einzelnen Nachrichten
bestätigst du Empfänger und Inhalt. Für eine Abwesenheitsantwort gibst du
Postfach, Text und Zeitraum einmal frei. MyAI antwortet dann automatisch.
[Entra-Client und Rückgabe-URI](https://learn.microsoft.com/en-us/entra/identity-platform/how-to-add-redirect-uri) · [Microsoft-Graph-Berechtigungen](https://learn.microsoft.com/en-us/graph/permissions-reference)

## Google-Kalender beim Paketbau einrichten

Registriere die Paketkennung und den SHA-1-Fingerabdruck des vorgesehenen APK-
Zertifikats als Android-OAuth-Client bei Google. Aktiviere die Calendar API
und richte den Zustimmungsbildschirm ein. Bereite die festgelegten Gradle-
Abhängigkeiten mit `python3 tools/android/prepare_gradle.py --prepare --google-auth`
vor und ergänze beim Paketbau `--google-calendar`. `--google-mail` enthält den
Kalenderanschluss bereits. Gmail und Kalender fragen jeweils ihre eigene Freigabe ab.
[Google-Einrichtung](https://developer.android.com/identity/authorization)

Auf einem Gerät mit Google Play-Diensten öffnet **Kalender → Konto verbinden →
Google Kalender** die native Autorisierung. MyAI fragt nach Leserechten für
Kalenderliste und Termine. Die gewählten Kalender werden nach der Freigabe
in MyAI ausgewählt. Die App verwendet einen kurzlebigen Zugriffstoken. Wenn
der Zugriff abläuft, kannst du den Google-Anschluss erneut öffnen. Der
Echtbetrieb und die Freigabe der SDK-Bestandteile für die Veröffentlichung
stehen aus. [Kalenderrechte](https://developers.google.com/workspace/calendar/api/auth)

## Google Drive für Sicherungen vorbereiten

Ein APK mit `--google-mail` enthält auch Google Drive. Ohne Gmail kannst du
Drive beim Paketbau einzeln mit `--google-drive` einschalten. Die Google-
Anschlüsse verwenden die mit `tools/android/prepare_gradle.py --prepare
--google-auth` vorbereiteten Play-Dienste. Registriere den Android-OAuth-
Client für `org.myai.assistant` und den SHA-1-Fingerabdruck der APK-Signatur.
Aktiviere die Drive API und erlaube `drive.appdata` in der Google-App. Für
das Wiederfinden von Desktop-Sicherungen verwende dasselbe Google-Konto und
OAuth-Clients im selben Google-Cloud-Projekt. Prüfe den Zugriff zwischen den
Geräten mit einer Testsicherung vor der Freigabe. [Play-Dienste und OAuth](https://developer.android.com/identity/authorization) · [Versteckter App-Datenbereich](https://developers.google.com/workspace/drive/api/guides/appdata)

Unter **Sicherung und Wiederherstellung** kannst du eine verschlüsselte Datei
in **Downloads** speichern oder eine Sicherungsdatei auswählen. Das geht auch
in einem Paket ohne Drive. **Google Drive verbinden** öffnet
die Google-Freigabe. MyAI zeigt das Konto an, hält den Zugriff kurz im
Arbeitsspeicher und verwendet dieselben verschlüsselten Archive wie auf dem
Computer. Nach erfolgreicher Rücksicherung **MyAI schließen** wählen und
die App erneut öffnen. Zum Öffnen der Sicherung brauchst du weiterhin das
Wiederherstellungspasswort. Hinterlegte Sicherungen können durch Löschen der
App-Daten in Google Drive verloren gehen. [Google-Drive-App-Daten](https://developers.google.com/workspace/drive/api/guides/appdata)

Für die automatische Cloud-Sicherung und die Geräteübertragung von Android
schließt das Paket seinen lokalen Datenbestand aus. MyAI bietet den direkten
Geräteabgleich und seine verschlüsselte Drive-Sicherung in der App an.
[Android-Sicherungsregeln](https://developer.android.com/identity/data/autobackup)

## Gmail beim Paketbau einrichten

Für ein APK mit Gmail verwende `--google-mail`. Bereite die gleichen
Gradle-Abhängigkeiten für Google Play-Dienste vor. Registriere Paketkennung und
SHA-1 des tatsächlichen APK-Zertifikats als Android-OAuth-Client, aktiviere die
Gmail API und richte die Einwilligung für die Gmail-Rechte ein. Google führt
`gmail.readonly` als eingeschränktes und `gmail.send` als sensibles Recht.
Für eine öffentliche Freigabe ist die passende Google-Prüfung nötig.
[Google-Einrichtung](https://developer.android.com/identity/authorization) · [Gmail-Berechtigungen](https://developers.google.com/workspace/gmail/api/auth/scopes)

Unter **Mail → Postfach verbinden → Andere Anmeldung → Google-Anmeldung** erteilst du Zugriff auf das Postfach. Du
kannst danach Nachrichten suchen, filtern und Anhänge öffnen. **Mailversand
verbinden** fragt separat nach dem Versandrecht für das gewählte Konto.
Einzelne Nachrichten bestätigst du vor dem Versand. Freigegebene
Abwesenheitsantworten sendet MyAI im gewählten Zeitraum automatisch. Android
speichert die kurzlebigen Zugriffe verschlüsselt. Läuft einer davon ab,
öffne die zugehörige Gmail-Freigabe erneut. Trennen entfernt den jeweiligen
Zugriff aus MyAI auf diesem Gerät. In deinem Google-Konto kannst du auch die
Google-Freigabe für MyAI insgesamt entfernen. Das betrifft alle Google-Dienste
derselben App. [Autorisierung verwalten](https://developer.android.com/identity/authorization)

## Native Bauumgebung vorbereiten

### Eingebautes Modell für private Helfer erproben

Für private Mailentwürfe, Aufgabenvorschläge und die Hintergrundprüfung
neuer Erinnerungsvorschläge kann MyAI ein Modell direkt im Android-Prozess
ausführen. Baue zuerst die ABI-spezifische Bibliothek aus dem gepinnten
llama.cpp-Quellarchiv. Verwende dann beim APK-Bau
`--local-llama-library PFAD/libmyai_llama.so`.
[Bauanleitung für die Bibliothek](../../platforms/android/local_llama/README.md)

Öffne in MyAI **Modell und API-Schlüssel → Lokales Modell für private Helfer**
und wähle **Modell laden**. Der Download von Qwen2.5 1.5B Q4_K_M braucht
etwa 1,12 GB. MyAI prüft die Datei vor der Installation. **Aktivieren**
schaltet das Modell für das aktuelle Profil ein. Die Helfer erhalten ihre
Antwort direkt vom Modell auf deinem Gerät. Eine vorgeschlagene Aufgabe wird
erst nach deiner Bestätigung in die To-do-Liste übernommen. Für den normalen Chat wählst du
den API-Anbieter weiterhin in der Modellauswahl. Geschwindigkeit und
Ergebnisqualität auf dem Galaxy S21 stehen zur Abnahme aus.
[Modell und Lizenz](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF)

Die Planung läuft aus dem Quellcheckout. Die folgenden Befehle prüfen die
Pins oder zeigen die benötigten Werkzeuge, ohne SDK-Archive herunterzuladen
oder eine Distribution zu bauen.

```sh
python3 tools/android/corebuild/provision_toolchain.py
python3 tools/android/corebuild/run_core_build.py --arch arm64-v8a
python3 tools/android/corebuild/run_product_core_build.py --arch arm64-v8a
```

Für die Vorbereitung unter Linux x86-64 setze `MYAI_NATIVE_PYTHON` auf eine
vorhandene CPython-3.13.4-Datei und `MYAI_RUST_SYSROOT` auf eine Rust-Installation
mit dem Ziel `x86_64-linux-android`. Der folgende Ablauf verwendet x86-64 für
den Emulator. Für ARM64 verwende `aarch64-linux-android` und `--arch arm64-v8a`.
Der Toolchain-Schritt lädt vier gebundene Android-Archive. Die beiden
Lockdateien liefern die Prüfsummen für die Python-Abhängigkeiten.

```sh
MYAI_ANDROID_CACHE="$PWD/.work/android/core-build"
python3 tools/android/corebuild/provision_toolchain.py --prepare
python3 tools/android/corebuild/prepare_build_env.py --prepare \
  --python "$MYAI_NATIVE_PYTHON" --rust-sysroot "$MYAI_RUST_SYSROOT" \
  --rust-target x86_64-linux-android
MYAI_ANDROID_HOST_PY="$MYAI_ANDROID_CACHE/host-env/host-python/venv/bin/python"
"$MYAI_ANDROID_HOST_PY" -m pip --isolated install --require-hashes --only-binary=:all: \
  -r tools/android/corebuild/host-build-requirements.lock
"$MYAI_ANDROID_HOST_PY" -m pip --isolated download --require-hashes --only-binary=:all: \
  -r tools/android/corebuild/android-recipe-build.lock \
  --dest "$MYAI_ANDROID_CACHE/android-recipe-build/wheelhouse"
python3 tools/android/corebuild/build_host_tools.py --rust-sysroot "$MYAI_RUST_SYSROOT"
"$MYAI_ANDROID_HOST_PY" tools/android/corebuild/prepare_product_build_wheels.py --prepare
```

`prepare_product_build_wheels.py --prepare` prüft die aufgelösten
Linux-Host-Wheels gegen die [festen SHA-256-Werte](../../tools/android/build-wheel-inputs.json).
Die [Rezepte für den Android-Kern](../../tools/android/product-recipe-inputs.json)
enthalten ebenfalls feste Quell-URLs und Prüfsummen. Der native Bau setzt
die vorbereiteten SDK-, Python-, Rust-, Gradle- und Rezept-Eingaben voraus.

```sh
python3 tools/android/corebuild/run_core_build.py --build --arch x86_64 \
  --rust-sysroot "$MYAI_RUST_SYSROOT"
python3 tools/android/corebuild/run_product_core_build.py --build --arch x86_64 \
  --rust-sysroot "$MYAI_RUST_SYSROOT"
```

Bei einem erfolgreichen Produktbau schreibt `run_product_core_build.py --build`
neben den Baubeleg auch `dist-manifest.json`. Das Manifest verzeichnet die
Dateihashes der geprüften Distribution und bindet sie an diesen Baubeleg.
Gib seinen Pfad beim anschließenden Paketieren mit `--manifest` an.
Vor dem ersten Offline-Packaging kann `prepare_gradle.py` den isolierten
Gradle-Cache über einen kleinen Android-Testbau füllen. Der Vorgang bezieht
Gradle 8.14.3 und die Abhängigkeiten des festgelegten Android-Plugins. Der
Wrapper prüft Gradle gegen die veröffentlichte SHA-256-Prüfsumme.
[Veröffentlichte Gradle-Prüfsummen](https://gradle.org/release-checksums/)

```sh
python3 tools/android/prepare_gradle.py --prepare --arch x86_64
```

Das Offline-Packaging mit frisch gebauter Kerndistribution und neu
kompiliertem SQLCipher-Treiber wurde für beide Architekturen geprüft.
Der Nachweis für ARM64 umfasst die Paketprüfung. Der Lauf auf einem
physischen Telefon steht aus.
