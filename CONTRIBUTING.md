# Mitwirken

Änderungen und Fehlerberichte sind willkommen. Beschreibe bei einem Fehler,
was du getan hast, was du erwartet hast und was stattdessen passiert ist.
Verwende für Beispiele erfundene Daten und veröffentliche keine Schlüssel,
Kontodaten, Profile, Gesprächsverläufe oder privaten Dateien. Für
Sicherheitslücken gilt [SECURITY.md](SECURITY.md).

## Einrichten und prüfen

Die Einrichtung steht in der [README](README.md#schnellstart). Prüfe deine
Änderung mit

```sh
.venv/bin/python tools/check_source.py
```

Der Befehl exportiert den Quellstand in einen temporären Ordner und führt dort
die Python-Tests und die JavaScript-Tests (Node.js 22) mit erfundenen Daten
aus. Dieselbe Prüfung läuft als Workflow **Source verification** auf Ubuntu
und Windows. Nenne in deiner Änderung den Befehl und das Ergebnis.

## Änderungen einreichen

- Halte Änderungen überschaubar und prüfe die betroffenen Wege selbst.
- Kennzeichne übernommene Fremdarbeiten mit Quelle, Version, Lizenz und
  nötigen Hinweisen. Übernimm nur Material, für dessen Einbringung du die
  erforderlichen Rechte hast. Bestehende Copyright- und Lizenzhinweise bleiben
  erhalten.
- Die Lizenz des Projekts ist **AGPL-3.0-or-later**: [LICENSE](LICENSE).
  Hinweise zu eingebetteten Bestandteilen stehen in [NOTICE.md](NOTICE.md).
