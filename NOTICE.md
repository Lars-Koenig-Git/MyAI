# Herkunft und Lizenzhinweise

MyAI ist ein eigenständiges Repository. Die Anwendung wird unter
**AGPL-3.0-or-later** bereitgestellt. Den vollständigen Lizenztext findest du
in [LICENSE](LICENSE). Für übernommene Bestandteile gelten deren eigene
Copyright-Hinweise und Lizenzbedingungen weiter. Siehe auch die
[offizielle AGPL-Seite](https://www.gnu.org/licenses/agpl-3.0.html).

## Odysseus-Herkunft

MyAI enthält angepasste Odysseus-Bestandteile. Der öffentliche Upstream-
Referenzpunkt ist
[`odysseus-dev/odysseus@cf4e240ad1622da6a904f496b19d656a2b9c6393`](https://github.com/odysseus-dev/odysseus/commit/cf4e240ad1622da6a904f496b19d656a2b9c6393).
Übernommen wurde am 09.11.2026 die Python-Importmenge von `app.py` mit den
vorhandenen Oberflächen- und Rechtstexten, ohne persönliche Daten,
Zugangsdaten, Datenbanken, Modelle, Deployment-Skripte und alte Pläne. Der
übernommene und von MyAI geänderte Quellstand liegt unter
[myai/](myai/) (Python) und [licenses/](licenses/) (Lizenztexte); die Weboberfläche liegt in [myai/web/](myai/web/).

Odysseus steht unter AGPL-3.0-or-later. Der [Lizenztext](LICENSE)
entspricht dem oben genannten Stand. Diese Quellausgabe enthält den
bearbeiteten Quellcode mit den zugehörigen Urheber- und Lizenzhinweisen.
Die interne Entwicklungshistorie bleibt im Entwicklungsrepository.

Der Odysseus-Quellstand ist keine zur Laufzeit geladene Abhängigkeit und
kein Spiegel des Upstream-Baums: MyAI hat ihn unter anderem um geschützte
Profile, atomare lokale Speicherung, gespeicherte Arbeit und Freigaben,
Kontext-, Gedächtnis- und Recherchewege, Kalender-, Mail- und
Dokumentgrenzen sowie lokale Android-, Sprach- und Produktoberflächen
geändert. Persönliche Daten, Zugangsdaten, Datenbanken, Modelle, MyDL-Runner,
Rust-Integration, Repository-Historie, Deployment-Skripte und alte Pläne
wurden nicht übernommen. Eine künftige Upstream-Übernahme kommt als eigener,
nachvollziehbarer Commit mit genanntem Upstream-Stand.

Anerkennungen und mitgelieferte Lizenztexte für diese Auswahl stehen in
[licenses/ACKNOWLEDGMENTS.md](licenses/ACKNOWLEDGMENTS.md) und
[licenses/](licenses/).

## Weitere übernommene Bestandteile

Die Status- und Überschriftenfunktionen in
`myai/agent_work_state.py` sind eine angepasste Python-Portierung
der reinen Funktionen aus [Nod v0.8.2](https://github.com/n8n-io/nod/tree/0a16aa4d43aa637744fe4061f36dd89e3d529daa),
Commit `0a16aa4d43aa637744fe4061f36dd89e3d529daa`, Copyright 2026 n8n GmbH,
unter Apache-2.0. Der unveränderte
[Nod-Lizenztext](licenses/nod/LICENSE), der ursprüngliche
[NOTICE](licenses/nod/NOTICE) und die
[Quellzuordnung](licenses/nod/SOURCES.json) liegen bei. Das
Nod-NOTICE nennt weitere Sprachkomponenten; diese gehören nicht zu dieser
begrenzten Portierung.

Die Android-Bauwerkzeuge enthalten angepasste Rezepte von Python-for-Android
und einen Patch für CFFI. Die ursprünglichen MIT-Lizenztexte liegen bei. Die
[Rezept-Pins](tools/android/product-recipe-inputs.json) nennen die verwendeten
Quellen und Versionen.
[Python-for-Android](tools/android/licenses/PYTHON-FOR-ANDROID-LICENSE) ·
[CFFI](tools/android/licenses/CFFI-LICENSE)

Modellgewichte und Sprachmodellpakete gehören nicht zu dieser
Quellverteilung. Bei separat bezogenen Abhängigkeiten, Modellen und Stimmen
sind deren jeweilige Lizenzen und Hinweise gesondert zu beachten.

Das gebaute Desktop-ZIP mit Linux-Spracherkennung (nicht diese Quellausgabe)
enthält einen Whisper-CLI aus dem
unveränderten [whisper.cpp-Quellstand](https://github.com/ggml-org/whisper.cpp/tree/f92e1e4d1056700c39d4e86c1140f0a088fe1ab6).
Das [Baurezept](tools/build_desktop_whisper_linux.sh), die
[Quell- und Binärprüfsummen](docs/voice-linux.json) sowie der
[MIT-Lizenztext](docs/voice-notices/WHISPER_CPP_LICENSE) liegen bei.

## Sprache, Android und Datenbank

Diese Quellausgabe enthält die Lizenztexte der Fremdbausteine, die Android-
und Sprachbau einbinden; die gebauten Pakete tragen sie mit.

- **Android-Sprache:** sherpa-onnx (Apache-2.0), eSpeak NG (GPL-3.0 mit
  Apache-2.0-, BSD-2-Clause- und Unicode-Teilen), piper-phonemize (MIT,
  Copyright 2023 Michael Hansen), ONNX Runtime (MIT, Copyright Microsoft
  Corporation) und die Kotlin-Standardbibliothek (Apache-2.0). Texte und
  Quellen: [platforms/android/voice_notices/](platforms/android/voice_notices/),
  Herkunft in [SOURCES.md](platforms/android/voice_notices/SOURCES.md).
- **Lokale Sprach- und Sprachmodell-Brücken am Handy:** whisper.cpp und
  llama.cpp (je MIT, Copyright The ggml authors):
  [Whisper](platforms/android/voice_whisper/WHISPER-LICENSE.txt),
  [llama.cpp](platforms/android/local_llama/LLAMA-LICENSE.txt).
- **Geschützte Datenbank:** SQLCipher Community Edition (BSD-artige Lizenz,
  Copyright 2025 Zetetic LLC),
  [Lizenztext](tools/android/licenses/SQLCIPHER-COMMUNITY-LICENSE.md); die
  Python-Anbindung `sqlcipher3` steht unter einer zlib-artigen Lizenz
  (Copyright 2004–2007 Gerhard Häring).
- **Stimme am Desktop:** Piper (GPL-3.0, OHF-Voice/piper1-gpl 1.8.0, wird
  festgelegt aus PyPI bezogen, nicht mitgeliefert) und die Stimme Thorsten:
  [Herkunft](docs/voice-notices/THORSTEN-PIPER.md),
  [Piper-Lizenztext](docs/voice-notices/PIPER-COPYING),
  [Modellkarte](docs/voice-notices/MODEL_CARD.md).
- **Weitere Stimmen** werden erst geladen, wenn jemand sie wählt
  (`docs/voice-choices.json`). *Kerstin:* Datensatz CC0 (OHF-Voice
  voice-datasets), feinabgestimmt aus dem Piper-Basismodell `hifi_tts_92`;
  dessen Daten, „Hi-Fi Multi-Speaker English TTS Dataset“ von Evelina
  Bakhturina, Vitaly Lavrukhin, Boris Ginsburg und Yang Zhang (NVIDIA,
  <https://www.openslr.org/109/>), stehen unter
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); sie stammen aus
  gemeinfreien LibriVox-Hörbüchern, MyAI verändert das Modell nicht.
  *Linda:* Datensatz LJ Speech (Keith Ito, Linda Johnson,
  <https://keithito.com/LJ-Speech-Dataset/>), gemeinfrei.
- **Sprechpausen-Erkennung im Browser** (`docs/vad-runtime.json`, wird
  festgelegt geladen): Silero VAD v5.1.2 (MIT, Copyright 2020–heute Silero
  Team) und onnxruntime-web 1.20.1 (MIT, Copyright Microsoft Corporation).

Die Fotosuche nennt Orte offline aus einer gekürzten Tabelle von
[GeoNames](https://www.geonames.org) unter CC BY 4.0 (Daten © GeoNames).
[Herkunft, Änderung und Prüfsummen](licenses/geonames/README.md)

## Texterkennung und Gesichter in der Fotosuche

Beides ist freiwillig, läuft nur auf dem PC und liegt dieser Ausgabe nicht bei:
Erst die Einrichtung von Hand lädt die Dateien, mit festgelegten Prüfsummen, von
der jeweiligen Quelle. Pakete tragen ihre Lizenztexte selbst, soweit unten nichts
anderes steht.

- **Texterkennung** ([tools/prepare_photo_ocr.py](tools/prepare_photo_ocr.py)):
  - [RapidOCR](https://github.com/RapidAI/RapidOCR), `rapidocr_onnxruntime` 1.2.3
    (Apache-2.0, Copyright 2021 RapidAI), mit den PP-OCR-Modellen für Textsuche
    und Drehung aus [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)
    (Apache-2.0, Copyright PaddlePaddle Authors). Das Paket enthält keinen
    Lizenztext; es gilt der im Quellprojekt.
  - Lateinisches Lesemodell `latin_PP-OCRv5_rec_mobile` von
    [PaddlePaddle](https://huggingface.co/PaddlePaddle/latin_PP-OCRv5_mobile_rec)
    (Apache-2.0), als ONNX-Datei aus der
    [Modellsammlung von RapidOCR](https://www.modelscope.cn/models/RapidAI/RapidOCR)
    v3.10.0 (Apache-2.0).
  - `opencv-python-headless` 4.14.0.94 (OpenCV: Apache-2.0); das Paket enthält
    FFmpeg (LGPL-2.1) und weitere Bibliotheken, siehe dessen
    `LICENSE-3RD-PARTY.txt`.
  - `pyclipper` 1.4.0 (MIT, Copyright 2015 Gregor Ratajc, Lukas Treyer, Maxime
    Chalton) mit der Clipper-Bibliothek (BSL-1.0, Angus Johnson).
  - `shapely` 2.2.0 (BSD-3-Clause, Copyright 2007 Sean C. Gillies, 2019 Casper
    van der Wel, 2007–2022 Shapely Contributors); das Paket enthält GEOS
    (LGPL-2.1).
- **Gesichter** (`opencv-zoo/yunet-sface`,
  [tools/prepare_photo_faces.py](tools/prepare_photo_faces.py)): YuNet (MIT,
  Copyright 2020 Shiqi Yu) und SFace (Apache-2.0, Yaoyao Zhong) aus dem
  [OpenCV Zoo](https://github.com/opencv/opencv_zoo/tree/48b10fa505aeb51fbd127fc60a5c660040e823b7).
  [Quellen und Prüfsummen](docs/photo-faces-runtime.json)

## Beleggrenzen

Die Anerkennungen in
[licenses/ACKNOWLEDGMENTS.md](licenses/ACKNOWLEDGMENTS.md)
bewahren auch Hinweise aus dem ursprünglichen Odysseus-Projekt. Eine Erwähnung
dort beweist nicht, dass die betreffende externe Anwendung, ein Docker-Image,
eine CDN-Bibliothek oder ein Modell mit dieser Quellverteilung ausgeliefert
wird. Ausgeliefert werden nur die in Git geführten Dateien, die die
Paketierung auswählt.

Die mitgelieferten Browser-Bibliotheken und Schriften haben beigefügte
Hinweise mit Dateiprüfsummen, Versionsangaben und Links zur jeweiligen Quelle.
Die SheetJS-Datei und der Lizenztext stimmen mit der offiziellen Fassung
0.20.3 überein. Die Quellen zum Vergleich stehen im selben Eintrag.
[Browser-Bibliotheken und Schriften](licenses/web/SOURCES.json)

Der Hinweis des html2pdf-Bundles liegt unverändert neben dem Skript. Das
Bundle selbst entspricht Version 0.10.2 bis auf zwei Änderungen (Sprachbezeichnung
„Swedish (SE)“, Cache-Kennung `?v=…` an den Modulpfaden); die Prüfsumme der
unveränderten Upstream-Datei steht in [licenses/web/SOURCES.json](licenses/web/SOURCES.json). Die Schrift
OpenDyslexic (SIL OFL 1.1, Copyright Abbie Gonzalez; Lizenztext
[licenses/OpenDyslexic-OFL.txt](licenses/OpenDyslexic-OFL.txt)) ist
byte-gleich mit den Dateien aus `@fontsource/opendyslexic` 5.3.1.

Ein alter, ungenutzter Browser-QR-Code und eine mitgelieferte Schrift mit
ungeklärter Herkunft wurden am 24.11.2026 aus der Quellausgabe genommen.

## Namen und Logos

Namen und Zeichen von Modell-, Dienst- und Softwareanbietern (etwa in der
Anbieterwahl und in `myai/web/js/providers.js`) gehören ihren Inhabern. MyAI
zeigt sie nur, damit man erkennt, welchen Anbieter oder welches Programm man
gewählt hat; es besteht keine Verbindung zu den Inhabern. Als Quelle der
kleinen Vektorzeichen nennt `providers.js` [Simple Icons](https://simpleicons.org)
(CC0 1.0) und, wo es dort nichts gibt, eigene einfache Zeichnungen.

## Diagramme aus Tabellen

MyAI nutzt für die lokale Darstellung Apache ECharts 6.1.0 (Apache-2.0) mit dem
darin enthaltenen ZRender 6.1.0 (BSD-3-Clause, Copyright Baidu Inc.).
[Herkunft und Prüfsumme](licenses/web/SOURCES.json) sowie die Urhebervermerke und Lizenzen
([ECharts](licenses/web/echarts-6.1.0-Apache-2.0.txt), [ZRender](licenses/web/zrender-6.1.0-BSD-3-Clause.txt))
liegen der Anwendung bei.

Für Texte und Grafiken in Devanagari liegt Noto Sans Devanagari lokal bei
(© 2022 The Noto Project Authors, [SIL Open Font License 1.1](licenses/web/NotoSansDevanagari-OFL.txt)).

## Tabellen

Die Zusammenfassung je Spalte (`myai/tables/summary.py`) ist aus der Datenansicht
„Daten & Ergebnisse“ von MyDL Studio übernommen (`packages/data-results/src/summary.ts`
und `numeric.ts` dort), eigener Code des Projektautors, und an MyAI angepasst. Die
Ergebnisform „Wert oder Grund“ und die Rundung erst im Wortlaut in
`myai/tables/rechnen.py` folgen `numeric.ts` derselben Quelle. MyDL Studio ist nicht
Teil dieser Ausgabe. Die Tabellenansicht (`myai/web/js/myaiTablesGrid.js`, aus
`products/studio/ui/src/product/data.js` von MyDL Studio) ist eigener Code des
Projektautors und an MyAI angepasst.

## Herunterladen

Excel-Dateien schreibt MyAI mit [XlsxWriter](https://github.com/jmcnamara/XlsxWriter) 3.3.6 (BSD-2-Clause,
Copyright John McNamara), festgelegt mit Prüfsumme in `requirements-demo.lock` und `requirements-windows.lock`;
[Lizenztext](licenses/XlsxWriter-3.3.6-BSD-2-Clause.txt). Der Schutz vor Formeln in CSV-Zellen (`safe` in
`myai/tables/export.py`) ist `spreadsheetSafe` aus MyDL Studio (`packages/data-results/src/simple-export.ts`),
eigener Code des Projektautors, nach Python übertragen.
