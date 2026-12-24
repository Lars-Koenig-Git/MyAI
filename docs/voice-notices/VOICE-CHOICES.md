# Weitere Stimmen: Herkunft und Namensnennung

MyAI lädt diese Piper-Stimmen erst, wenn jemand sie wählt (`docs/voice-choices.json`,
rhasspy/piper-voices, Stand `cf910fb59f1d79ab3b625a63993a108751c6c25d`). Die Modellkarte
jeder Stimme (`MODEL_CARD`) wird mitgeladen.

## Kerstin (de_DE-kerstin-medium)

- Datensatz: Kerstin, OHF-Voice voice-datasets, Lizenz CC0.
- Feinabgestimmt aus dem Piper-Basismodell `hifi_tts_92` (Stimme von Cori Samuel, Sprecherin 92
  im Hi-Fi-TTS-Datensatz). Namensnennung nach CC BY 4.0
  (https://creativecommons.org/licenses/by/4.0/):
  „Hi-Fi Multi-Speaker English TTS Dataset“ von Evelina Bakhturina, Vitaly Lavrukhin,
  Boris Ginsburg und Yang Zhang (NVIDIA), https://www.openslr.org/109/, Lizenz CC BY 4.0.
  Die Aufnahmen stammen aus gemeinfreien LibriVox-Hörbüchern. MyAI verändert das Modell nicht.

## Linda (en_US-ljspeech-medium)

- Datensatz: LJ Speech (Keith Ito, Linda Johnson), https://keithito.com/LJ-Speech-Dataset/,
  gemeinfrei (Public Domain). Modell von Bryce Beattie, aus dem Datensatz trainiert.

## Piper

- Die Stimmen laufen mit der vorhandenen Piper-Laufzeit (siehe `PIPER-COPYING` und
  `THORSTEN-PIPER.md`).
