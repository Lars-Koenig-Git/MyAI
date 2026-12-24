# Piper und Thorsten: lokale Entwicklungsdateien

Piper: OHF-Voice/piper1-gpl v1.8.0, GPL-3.0; Lizenztext in
`PIPER-COPYING`. Quelle: https://github.com/OHF-Voice/piper1-gpl/tree/v1.8.0
Das unveränderte Linux-x86_64-Python-Wheel und seine installierten Dateien sind
in `docs/voice-runtime.json` einzeln gebunden. Zusätzliche Paket- und mitgelieferte
Drittanbieterhinweise liegen in den jeweiligen `.dist-info`-Verzeichnissen der
lokalen Runtime. Die für Python 3.13 verwendeten Wheels wurden mit den SHA-256
Werten der jeweiligen PyPI-Release-Dateien verglichen. Es werden nur die
festgehaltenen Versionen verwendet, keine stillen Updates.

Stimme: `de_DE-thorsten-high` aus
https://huggingface.co/rhasspy/piper-voices/tree/cf910fb59f1d79ab3b625a63993a108751c6c25d/de/de_DE/thorsten/high
Modell-SHA-256: `9df1c43c61149ef9b39e618e2b861fbe41e1fcea9390b2dac62e8761573ea4f1`.
Die mitgespeicherte Modellkarte nennt den Trainingsdatensatz CC0 und beschreibt
Feinabstimmung aus einer englischen Lessac-Stimme. Das Repository selbst nennt
MIT. Diese Aussagen sind getrennt zu betrachten und keine darüber hinausgehende
pauschale Lizenzfreigabe. Modell, Konfiguration und Modellkarte sind ebenfalls
im Laufzeitmanifest gebunden.
