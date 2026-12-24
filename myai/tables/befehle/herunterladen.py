"""Herunterladen (14c): die Antwort als Ergebnistabelle oder ihre Buchungen als Excel- oder CSV-Datei.

MyAI schreibt die Datei als Vorgang (``daten.export``, Fortschritt und „Abbrechen“) aus genau der Fassung, die die
Antwort gelesen hat. Dieses Modul gibt ihm die Zahlen der Antwort so, wie ``auswertung.auswerten`` sie gerechnet hat
(Brüche; gerundet wird erst in der Datei, wie im Wortlaut), und die Zeilen für das Blatt „Angaben“: Titel, Zeitraum,
Filter, Überblick und Rechnung. Fehlend ist nie 0: eine Gruppe ohne Buchungen steht mit „keine Daten“ in der Datei.
"""

from . import ansichten, auswertung

FORMATE = ('csv', 'xlsx')
UMFAENGE = ('ergebnis', 'buchungen')
GRUPPE = {'wochentag': 'Wochentag', 'tag': 'Tag', 'monat': 'Monat', 'stunde': 'Uhrzeit', 'minute': 'Uhrzeit'}
JE = {'buchung': 'Buchung', 'bon': 'Bon', 'tag': 'Tag'}


def _zahl(wert):
    return {'wert': list(wert)}


def _ganz(anzahl):
    return {'wert': [anzahl, 1]}


def _spalten(lage, ergebnis, auswahl, rechnung):
    gruppen = auswahl.get('gruppen', [])
    namen = [GRUPPE.get(item['teil']) or lage.name(item['col']) for item in gruppen]
    spalten = [{'name': ' · '.join(namen) or 'Auswahl', 'art': 'text'}, {'name': 'Buchungen', 'art': 'zahl'}]
    bons = 'bons' in ergebnis['zaehlung'] or any('bons' in eintrag for eintrag in ergebnis['gruppen'])
    if bons:
        spalten.append({'name': 'Bons', 'art': 'zahl'})
    gesamt = ergebnis['gesamt']
    if rechnung['art'] != 'anzahl':
        wort = lage.wort if rechnung['art'] == 'summe' else f'{lage.wort} je {JE[rechnung["je"]]}'
        stellen = int(gesamt['stellen'])
        # Gerundet wie im Wortlaut: Geld auf Cent, ein Mittel anderer Zahlen auf höchstens zwei Stellen mehr.
        runden = stellen + 2 if rechnung['art'] == 'mittel' and not lage.geld else stellen
        spalte = {'name': wort, 'art': 'zahl', 'stellen': stellen, 'runden': min(6, runden)}
        spalten.append(spalte | ({'waehrung': gesamt['einheit']} if lage.geld else {}))
    return spalten, bons


def _zeilen(ergebnis, bons, mit_wert):
    """Je Gruppe Name, Buchungen, Bons und Wert; danach „weitere“ und „Gesamt“."""
    zeilen = []
    for eintrag in ergebnis['gruppen']:
        fehlt = 'wert' not in eintrag
        zeile = [eintrag['name'], None if eintrag['anzahl'] == 0 else _ganz(eintrag['anzahl'])]
        if bons:
            zeile.append(_ganz(eintrag['bons']) if 'bons' in eintrag else None)
        if mit_wert:
            zeile.append(eintrag['text'] if fehlt else _zahl(eintrag['wert']))
        elif fehlt:
            zeile[1] = eintrag['text']
        zeilen.append(zeile)
    weitere = ergebnis['weitere']
    if weitere['gruppen']:
        zeile = [f'weitere {weitere["gruppen"]} Gruppen', _ganz(weitere['anzahl'])]
        zeilen.append(zeile + [None] * (bons + mit_wert))
    zaehlung, gesamt = ergebnis['zaehlung'], ergebnis['gesamt']
    zeile = ['Gesamt', _ganz(zaehlung['zeilen'])]
    if bons:
        zeile.append(_ganz(zaehlung['bons']) if 'bons' in zaehlung else 'unbekannt')
    if mit_wert:
        zeile.append(_zahl(gesamt['wert']) if 'wert' in gesamt else gesamt['text'])
    zeilen.append(zeile)
    return zeilen


def _angaben(ergebnis):
    abdeckung = ergebnis['abdeckung']
    angaben = [['Titel', ergebnis['titel']]]
    if abdeckung['von']:
        angaben.append(['Zeitraum', auswertung._zeitraum(abdeckung['von'], abdeckung['bis'])])
    angaben.append(['Filter', ' · '.join(marke['text'] for marke in ergebnis['marken']) or 'keine'])
    angaben.append(['Überblick', ergebnis['zeile']])
    if ergebnis['rechenweg']:
        angaben.append(['Rechnung', ergebnis['rechenweg'][0]])
    return angaben


def export(daten, eingabe):
    """``export``: die Antwort zu ``auswahl``, ``rechnung`` und ``darstellung`` als Datei (``format`` csv oder xlsx,
    ``umfang`` ergebnis oder buchungen), als Vorgang, dem die Seite folgt. Mit ``view_id`` und ``view_revision``
    (eine Kachel, wie sie auf der Pinnwand liegt) gilt genau die Wahl dieser Fassung, die Datei heißt wie die Kachel
    und „Angaben“ nennt Ansicht und Fassung."""
    zugriff = eingabe['tabelle']
    wahl, ansicht, name = eingabe, None, None
    if eingabe.get('view_id'):
        gemerkt = daten.view(eingabe['view_id'], eingabe.get('view_revision'))
        wahl, ansicht, name = (
            ansichten._wahl(gemerkt['body']),
            (gemerkt['id'], gemerkt['revision']),
            gemerkt['body']['titel'],
        )
    antwort = auswertung.auswerten(
        daten, zugriff, wahl['auswahl'], wahl.get('rechnung', {'art': 'summe'}),
        wahl.get('darstellung', {'art': 'saeule'}),
    )  # fmt: skip
    ergebnis, auswahl, rechnung = antwort['ergebnis'], antwort['auswahl'], antwort['rechnung']
    name = name or ergebnis['titel']
    lage = auswertung.Lage(daten, zugriff)
    angaben = _angaben(ergebnis)
    if eingabe['umfang'] == 'buchungen':
        return daten.export(lage.tabelle, eingabe['format'], 'buchungen', auswahl=auswahl, angaben=angaben,
                            titel=f'{name} – Buchungen', view=ansicht)  # fmt: skip
    spalten, bons = _spalten(lage, ergebnis, auswahl, rechnung)
    tabelle = {'spalten': spalten, 'zeilen': _zeilen(ergebnis, bons, rechnung['art'] != 'anzahl')}
    return daten.export(lage.tabelle, eingabe['format'], 'ergebnis', ergebnis=tabelle, angaben=angaben,
                        titel=name, view=ansicht)  # fmt: skip
