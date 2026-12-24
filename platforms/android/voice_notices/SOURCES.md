# Herkunft der Android-Sprache

- Whisper-Laufzeit und Adapter sind im [Baubeleg](../voice_whisper/README.md)
  gebunden. Eingebunden sind die vorhandenen mehrsprachigen
  [small-q5_1-Gewichte](https://huggingface.co/ggerganov/whisper.cpp/tree/5359861c739e955e79d9a303bcbc70fb988958b1)
  und die Modellkarte. Laufzeit und Modell haben separate Lizenzhinweise.
- Die Java-Bindings stammen aus dem offiziellen Android-Archiv von Sherpa
  1.12.23 mit SHA-256
  `a051bbb75282302f9b2703001232a4a24a8badd5d42ce2e387fd5fcacb1f7960`.
  [Sherpa-Release](https://github.com/k2-fsa/sherpa-onnx/releases/tag/v1.12.23)
- Beim Bau mit `--voice-runtime` stammt die native Sherpa-Bibliothek aus
  dem angegebenen Sherpa-Quellstand. Sie lädt `libonnxruntime.so` 1.23.2
  aus Microsofts Android-Archiv. Das NuGet-Paket enthält dieses Android-Archiv
  bytegleich zum Maven-Download sowie die dazugehörigen Lizenztexte. Die
  APK enthält das Manifest `SHERPA-RUNTIME-BUILD-INPUTS.json` und die
  Lizenz- und Urheberhinweise der festgelegten Quellen.
  [Microsofts Paket und Quellcommit](https://www.nuget.org/packages/Microsoft.ML.OnnxRuntime/1.23.2)
- Die frühere Paketierung verwendet die JNI-Bibliothek aus dem offiziellen
  Sherpa-Archiv mit statischer ONNX Runtime. Die Buildskripte der Android-ABIs
  nennen ONNX Runtime 1.17.1 aus dem
  [onnxruntime-libs-Release](https://github.com/csukuangfj/onnxruntime-libs/releases/tag/v1.17.1).
  Für diesen älteren Bau stammen die ONNX-Hinweise aus dem gleichversionierten
  Linux-Wheel mit SHA-256
  `fd7fddb4311deb5a7d3390cd8e9b3912d4d963efbe4dfe075edbaf18d01c024e`.
  Die vollständige Lizenzkette dieses älteren Android-Binärpakets bleibt
  zu prüfen. [Linux-Wheel](https://pypi.org/project/onnxruntime/1.17.1/#files)
- Das [Thorsten-high-Modellpaket](https://github.com/k2-fsa/sherpa-onnx/releases/tag/tts-models)
  von sherpa-onnx enthält die gesondert ausgelieferte Modellkarte und
  Phonemisierung für Deutsch. Archiv-SHA-256
  `dd4ed1b0d42c30a1a4862fc2b243e8044d52b8889c9ff3d1e99e92028888bc4a`,
  Modell-SHA-256
  `415d684c60de8ed8107610d0188ad9a858c983b8198fae3c8f01e23c9f1472b7`.
  Die ONNX-Datei unterscheidet sich vom Desktop-Export. Alle 506 enthaltenen
  benannten Tensoren mit Rohdaten stimmen mit dem Desktop-Modell überein.
  Dessen Graph enthält fünf weitere Konstanten. Die Modellkarte nennt CC0
  für den Trainingsdatensatz und die Lessac-Stimme als Trainingsbasis.
- Für die experimentelle Scratch-Variante nennt die
  [Modellkarte von Thorsten Piper Scratch](https://huggingface.co/Thorsten-Voice/Piper-Scratch/tree/d3a970797980dbc61b50bba8852a1728426d46bc)
  eigene CC0-Aufnahmen und Training ohne fremden Ausgangscheckpoint.
  Der Herausgeber stellt die experimentellen Gewichte unter CC0 1.0 und
  beschreibt Schwächen bei Aussprache und Betonung. Das ONNX-Modell hat
  SHA-256 `96704e8b515096e84662182599e6c955eb3c5a10341b15619c18eff92ef83f75`.
  Die Piper-Konfiguration hat SHA-256
  `d5909431612ff35daa899ed89c26fffa0de037a64559a9e4aecd80c7fddb9c41`.
  Die gepinnten Dateien erzeugten unter Linux mit Piper 1.8.0 eine WAV-Datei
  aus einem künstlichen Testsatz. Die Android-Aufbereitung ergänzt Metadaten
  für Sherpa und erzeugt seine Tokenliste bei unverändertem ONNX-Graph.
  Die fünf zusammengesetzten Laute aus der Konfiguration entfallen als
  eigene Token. Die Einzellaute behalten ihre Modell-IDs.
  [Sherpas Token-Parser](https://github.com/k2-fsa/sherpa-onnx/blob/v1.12.23/sherpa-onnx/csrc/piper-phonemize-lexicon.cc)

  Die Scratch-APK enthält die Originalmodellkarte. Für ältere Bauabläufe
  akzeptiert MyAI das eigenständige eSpeak-Datenarchiv von Sherpa mit SHA-256
  `4135ccf82e1f40613491c0874d4945ae9e9c7840933d8e25a6f9e003d9ebf533`.
  Alle 355 enthaltenen Dateien sind bytegleich mit dem eSpeak-Verzeichnis
  aus dem Thorsten-high-Archiv. Der neue Bau aus festgelegten Quellen erzeugt
  die Daten unter SHA-256 `91f0b5d51dc5bc4bdac3869bcdded8772b0333ae2c5155d8e4047ecb0892ffc0`.
  Die Packquittung nennt den verwendeten Hash. 343 der 355 Dateien
  stimmen mit dem bisherigen Archiv überein. Dazu gehören Deutsch, Englisch,
  die gemeinsamen Lauttabellen und die Intonation. Zwölf Wörterbücher
  anderer Sprachen unterscheiden sich. Die Hörabnahme am Telefon steht aus.
  [Eigenständiges Datenarchiv](https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/espeak-ng-data.tar.bz2)
- Für `--voice-medium` verwendet MyAI die neu trainierte Thorsten-Fassung
  aus der angegebenen Modellrevision. Die Herausgeber nennen Thorsten-Voice
  und die von Grund auf trainierte flämische Stimme rdh als Basis der
  Trainingskette. Beide Aufnahmesammlungen stehen laut Modellkarte unter CC0.
  Die APK enthält die originale Modellkarte sowie das README des
  Modellrepositoriums mit seiner Lizenzangabe. Die Aufbereitung übernimmt
  `noise_scale=0.5`, `noise_w=0.333` und `length_scale=1.0` aus der
  Originalkonfiguration. [Modellrevision](https://huggingface.co/rhasspy/piper-voices/commit/cf910fb59f1d79ab3b625a63993a108751c6c25d)
- Sherpa gibt dem Piper-Phonemizer das bereits konfigurierte eSpeak-NG aus
  Commit `f6fed6c58b5e0998b8e68c6610125e2d07d595a7` vor. Denselben Stand
  verwendet das MyAI-Skript zum Bauen der Daten. Die beigefügten eSpeak-Texte
  stammen aus diesem Quellarchiv. Die GPL-3.0-or-later des Projekts und die
  Apache-, BSD- und Unicode-Hinweise zu Teilen des Quellbaums liegen bei.
  [Sherpas eSpeak-Einbindung](https://github.com/k2-fsa/sherpa-onnx/blob/v1.12.23/cmake/espeak-ng-for-piper.cmake) ·
  [eSpeak-Quellstand](https://github.com/csukuangfj/espeak-ng/tree/f6fed6c58b5e0998b8e68c6610125e2d07d595a7)
- [Piper-Phonemizer](https://github.com/csukuangfj/piper-phonemize/tree/78a788e0b719013401572d70fef372e77bff8e43)
  trägt die MIT-Lizenz. Kotlin-stdlib 2.1.0 stammt aus dem vorbereiteten
  Android-SDK-Cache und trägt die Apache-2.0-Lizenz.
  [Kotlin-Lizenz](https://github.com/JetBrains/kotlin/blob/v2.1.0/license/LICENSE.txt)
