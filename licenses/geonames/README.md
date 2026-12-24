# GeoNames – Ortsnamen der Fotosuche

`myai/photos/places.tsv` enthält Orte ab 15 000 Einwohnern (Breite, Länge,
Name, Land) und die Ländernamen, mit deutschem Namen, wo GeoNames einen kennt.
Die Fotosuche nennt damit offline den nächsten Ort zu den Ortsdaten eines Fotos.

- Quelle: GeoNames, https://www.geonames.org (Daten von https://download.geonames.org/export/dump/)
- Lizenz: Creative Commons Namensnennung 4.0 International (CC BY 4.0),
  https://creativecommons.org/licenses/by/4.0/
- Änderung: auf Breite, Länge, Name und Land gekürzt, deutsche Namen aus `alternateNamesV2`
  übernommen (`tools/prepare_places.py`).
- Verwendete Dateien vom 6.12.2026 (SHA-256):
  - `cities15000.zip` a5ba722403370455529583fb7c92444cb53a033a2355cb43c491731b2bcb3cea
  - `alternateNamesV2.zip` 7c038d8a1d9f05bd01677d0d66e2a7152c3c5b60d3b6807c513d198b59433610
  - `countryInfo.txt` 79f8f59ea01cbb40438bf1856dd6c2ff201f03f8fc72d0530b2646aaf603ef04

GeoNames ändert diese Dateien täglich und hält keine früheren Fassungen bereit; deshalb
liegt die abgeleitete Tabelle in Git statt als Download mit Prüfsumme.
