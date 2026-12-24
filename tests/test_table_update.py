"""Paket 14a A3, Schritt 4: „Daten aktualisieren“. Eine neue Datei ersetzt eine Tabelle erst nach der Vorschau und
„Übernehmen“; nichts wird zusammengezählt, nichts still ersetzt. Nur erfundene Daten (Café-Beispiel).

Die Fälle heißen wie im Plan (R16–R21).
"""

from datetime import date

import pytest

from test_assistant_credentials import database  # noqa: F401
from tables_welt import _cmd, tables, world  # noqa: F401
from test_table_files import _listed, _opened, _send, place  # noqa: F401
from test_table_jobs import _done, _start, fresh_jobs  # noqa: F401
from myai import assistant
from myai.base.database import ProjectTableFile, ProjectTableUpdate
from tools import table_samples

HEADING = table_samples.HEADING


def _rows(rows, heading=HEADING, above=()):
    """Eine Kassendatei wie ``cafe_csv``: ``rows`` je (Tag, Bon, Cent), wahlweise mit weiteren Zellen (dict)."""
    lines = [*above, ';'.join(heading)]
    for day, bon, cents, *more in rows:
        cells = {'Filiale': 'Mitte', 'Datum': f'{day:%d.%m.%Y}', 'Tag': 'Tag', 'Zeit': '10:00', 'Bon': bon,
                 'Artikel': 'Kaffee', 'Positionsbetrag': f'{cents // 100},{cents % 100:02d} €', **dict(*more)}  # fmt: skip
        amount = cells['Positionsbetrag']
        lines.append(';'.join(cells.get(name, amount if name in ('Kosten', 'Preis') else '') for name in heading))
    return ('\r\n'.join(lines) + '\r\n').encode('cp1252')


def _table(world, place, name, data):
    table = _opened(world, place.project, _send(world, place.project, name, data).json()['upload'])
    return table['access']


def _show(world, place, access):
    answer = _cmd(world, place.project, 'deutung', {'tabelle': access})
    assert answer.status_code == 200, answer.text
    return answer.json()['output']


def _preview(world, place, alt, neu, **zuordnung):
    answer = _cmd(world, place.project, 'aktualisieren-vorschau', {'alt': alt, 'neu': neu, 'zuordnung': zuordnung})
    assert answer.status_code == 200, answer.text
    return answer.json()['output']


def _take(world, place, alt, neu, shown, **zuordnung):
    return _cmd(world, place.project, 'aktualisierung', {'aktion': 'uebernehmen', 'alt': alt, 'neu': neu, 'erwartet': shown['erwartet'],
                                                             'lesart': shown['lesart'], 'zuordnung': zuordnung})  # fmt: skip


def _lines(shown):
    return {zeile['was']: zeile['text'] for zeile in shown['zeilen']}


def _tables(world, place):
    return {item['tabelle']: item for item in _cmd(world, place.project, 'tabellen', {}).json()['output']['tabellen']}


def _links():
    """Replacements in force; one taken back stays as a row without a newer table (so that it travels)."""
    with assistant.SessionLocal() as db:
        return db.query(ProjectTableUpdate).filter(ProjectTableUpdate.to_revision != '').count()


@pytest.fixture
def cafe(world, place):  # noqa: F811
    alt = _table(world, place, 'kasse.csv', table_samples.cafe_csv())
    assert _show(world, place, alt)['zaehlung']['data'] == 5
    return alt


# ---------------------------------------------------------------- R16 · Aktualisieren, Café


def test_r16_update_shows_what_changes_takes_it_once_and_undo_brings_back_the_old(world, place, cafe):
    vorher = _show(world, place, cafe)
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    shown = _preview(world, place, cafe, neu)
    lines = _lines(shown)
    assert lines['Zeitraum'] == '7.12. bis 9.12. (wie bisher)'
    assert lines['Summe'] == '23,00 € statt 22,50 €'
    assert lines['Bons'] == '3 unverändert, 1 geändert'
    assert lines['Geändert'] == 'Bon C: 8,00 € statt 7,50 €'
    assert 'Kontrollzeile stimmt (23,00 €)' in lines['So gelesen']
    assert shown['fragen'] == [] and shown['hinweise'] == []
    assert shown['erwartet'] == vorher['lesart']
    assert _links() == 0 and _show(world, place, cafe)['lesart'] == vorher['lesart']  # die Vorschau ändert nichts

    for _ in range(2):  # derselbe Befehl zweimal: eine Aktualisierung
        taken = _take(world, place, cafe, neu, shown)
        assert taken.status_code == 200, taken.text
        assert taken.json()['output']['meldung'] == '„kasse.csv“ aktualisiert.'
    assert _links() == 1
    listed = _tables(world, place)
    assert listed[cafe]['ersetzt'] is True and listed[neu]['ersetzt'] is False
    after = _show(world, place, neu)
    assert after['lesart'] == shown['lesart'] and after['vorschlag'] is False and after['fragen'] == []
    # „Dateien“ zeigt nur die neue Fassung; die frühere liegt dahinter („⋯ → Frühere Fassung öffnen“).
    [current] = [item for item in _listed(world, place.project) if item['title'].startswith('kasse')]
    assert (current['title'], current['note']) == ('kasse-neu.csv', '')
    assert (current['earlier']['title'], current['earlier']['note']) == ('kasse.csv', 'Frühere Fassung')

    undone = _cmd(world, place.project, 'aktualisierung', {'aktion': 'verwerfen', 'alt': cafe, 'neu': neu})
    assert undone.status_code == 200, undone.text
    assert _links() == 0
    assert [item['name'] for item in _tables(world, place).values()] == ['kasse.csv']
    assert _show(world, place, cafe)['lesart'] == vorher['lesart']
    assert [item['title'] for item in _listed(world, place.project)] == ['kasse.csv']


def test_the_update_command_needs_a_known_action_and_for_taking_the_preview(world, place, cafe):
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}))
    ohne_aktion = _cmd(world, place.project, 'aktualisierung', {'alt': cafe, 'neu': neu})
    unbekannt = _cmd(world, place.project, 'aktualisierung', {'aktion': 'abbrechen', 'alt': cafe, 'neu': neu})
    assert (ohne_aktion.status_code, unbekannt.status_code) == (400, 400)
    # Ohne die Vorschau (erwartet, lesart) wird nichts übernommen; die Tabelle bleibt.
    ohne_vorschau = _cmd(world, place.project, 'aktualisierung', {'aktion': 'uebernehmen', 'alt': cafe, 'neu': neu})
    assert ohne_vorschau.status_code == 409
    assert _cmd(world, place.project, 'daten-aktualisieren', {'alt': cafe, 'neu': neu}).status_code == 404
    assert _cmd(world, place.project, 'aktualisierung-verwerfen', {'alt': cafe, 'neu': neu}).status_code == 404


def test_r16_a_check_row_that_no_longer_fits_is_said_and_may_still_be_taken(world, place, cafe):
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}))
    shown = _preview(world, place, cafe, neu)
    # „Gesamt“ passt nicht mehr zu den Buchungen: eine offene Frage, nie still addiert (A2).
    assert _lines(shown)['So gelesen'] == '5 Buchungen · 1 Zeile ohne Betrag · 1 ungeklärt'
    assert _take(world, place, cafe, neu, shown).status_code == 200
    assert _show(world, place, neu)['lesezeile'] == '5 Buchungen · 1 Zeile ohne Betrag · 1 ungeklärt'


# ---------------------------------------------------------------- R17 · Genau einmal


def test_r17_the_same_file_changes_nothing_and_a_stale_page_is_refused(world, place, cafe):
    same = _cmd(world, place.project, 'aktualisieren-vorschau', {'alt': cafe, 'neu': cafe})
    assert same.status_code == 409
    assert same.json()['detail'] == 'Das ist dieselbe Datei wie bisher. Es ändert sich nichts.'
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    shown = _preview(world, place, cafe, neu)
    old = _show(world, place, cafe)
    changed = _cmd(world, place.project, 'deutung-aendern', {'tabelle': cafe, 'erwartet': old['lesart'],
                                                            'aenderung': {'art': 'zeile', 'zeile': 2, 'wert': 'skip'}})  # fmt: skip
    assert changed.status_code == 200, changed.text
    stale = _take(world, place, cafe, neu, shown)  # die Lesart der alten Tabelle hat sich seither geändert
    assert stale.status_code == 409 and _links() == 0


def test_r16_a_changed_receipt_says_what_changed_and_never_the_same_amount_twice(world, place, cafe):
    """Bon A mit anderem Artikel, gleicher Betrag: „Artikel geändert“, nicht „6,00 € statt 6,00 €“; ändert sich auch
    der Betrag, steht beides da."""
    artikel = _table(world, place, 'kasse-artikel.csv', table_samples.cafe_csv().replace(b'Croissant', b'Brezel'))
    lines = _lines(_preview(world, place, cafe, artikel))
    assert lines['Summe'] == '22,50\u00a0€ (wie bisher)' and lines['Bons'] == '3 unverändert, 1 geändert'
    assert lines['Geändert'] == 'Bon A: Artikel geändert'
    beides = table_samples.cafe_csv({'C': 800}, total=2300).replace('Frühstück klein'.encode('cp1252'), b'Toast')
    lines = _lines(_preview(world, place, cafe, _table(world, place, 'kasse-beides.csv', beides)))
    assert lines['Geändert'] == 'Bon C: 8,00\u00a0€ statt 7,50\u00a0€, Artikel geändert'


# ---------------------------------------------------------------- R18 · Überschneidung mit Schlüssel


# Bon C und D wie im Café (``table_samples.SALES``): Zeile für Zeile gleich.
C_WIE_CAFE = {'Tag': 'Dienstag', 'Zeit': '10:00', 'Artikel': 'Frühstück klein'}
D_WIE_CAFE = {'Tag': 'Dienstag', 'Zeit': '12:00', 'Artikel': 'Mittagstisch'}


def _overlap(heading=HEADING):
    return _rows([(date(2026, 12, 8), 'C', 750, C_WIE_CAFE), (date(2026, 12, 8), 'D', 500, D_WIE_CAFE),
                  (date(2026, 12, 10), 'E', 600)], heading)  # fmt: skip


def test_r18_overlapping_exports_name_what_goes_and_comes_never_a_sum_of_both(world, place, cafe):
    neu = _table(world, place, 'kasse-8-10.csv', _overlap())
    shown = _preview(world, place, cafe, neu)
    lines = _lines(shown)
    assert lines['Zeitraum'] == 'neu 8.12. bis 10.12., bisher 7.12. bis 9.12.'
    assert lines['Entfallen würde'] == '7.12. (3 Buchungen, 10,00 €)'
    assert lines['Neu'] == '10.12. (1 Buchung, 6,00 €)'
    assert lines['Summe'] == '18,50 € statt 22,50 €'
    assert lines['Bons'] == '2 unverändert, 1 neu, 2 entfallen'
    assert not any('41,00' in text for text in lines.values())  # nie addiert
    assert _show(world, place, cafe)['zaehlung']['data'] == 5  # ohne Antwort bleibt die Tabelle, wie sie war
    # „Als eigene Tabelle öffnen“: beide bleiben, je mit eigener Summe
    listed = _tables(world, place)
    assert not listed[cafe]['ersetzt'] and not listed[neu]['ersetzt']
    assert _show(world, place, neu)['zaehlung']['data'] == 3 and _links() == 0


def test_r18_a_receipt_is_unchanged_only_when_each_of_its_rows_is(world, place, cafe):
    """Prüfbefund 8: Bon C hat in der neuen Datei dieselbe Zeilenzahl und Summe, aber einen anderen Tag; das ist eine
    Änderung, nicht „unverändert“."""
    moved = _rows([(date(2026, 12, 10), 'C', 750, C_WIE_CAFE), (date(2026, 12, 8), 'D', 500, D_WIE_CAFE),
                   (date(2026, 12, 10), 'E', 600)])  # fmt: skip
    neu = _table(world, place, 'kasse-c-verschoben.csv', moved)
    assert _lines(_preview(world, place, cafe, neu))['Bons'] == '1 unverändert, 1 geändert, 1 neu, 2 entfallen'


# ---------------------------------------------------------------- R19 · Überschneidung ohne Schlüssel


def test_r19_without_a_key_only_sums_and_periods(world, place):
    heading = tuple(name for name in HEADING if name != 'Bon')
    days = [(date(2026, 12, 7), '', 350), (date(2026, 12, 7), '', 250), (date(2026, 12, 7), '', 400),
            (date(2026, 12, 8), '', 750), (date(2026, 12, 8), '', 500)]  # fmt: skip
    alt = _table(world, place, 'ohne-bon.csv', _rows(days, heading))
    _show(world, place, alt)
    neu = _table(world, place, 'ohne-bon-neu.csv', _overlap(heading))
    shown = _preview(world, place, alt, neu)
    lines = _lines(shown)
    assert shown['hinweise'] == ['Die Buchungen lassen sich nicht eindeutig zuordnen.']
    assert 'Bons' not in lines and 'Geändert' not in lines
    assert lines['Summe'] == '18,50 € statt 22,50 €'
    assert lines['Zeitraum'] == 'neu 8.12. bis 10.12., bisher 7.12. bis 8.12.'


# ---------------------------------------------------------------- R20 · Lesart übernehmen


def test_r20_columns_are_found_by_their_headings_and_questions_come_where_unsure(world, place, cafe):
    sales = [(date(2026, 12, 7), 'A', 600), (date(2026, 12, 7), 'B', 400), (date(2026, 12, 8), 'C', 750),
             (date(2026, 12, 8), 'D', 500)]  # fmt: skip
    # Andere Reihenfolge, Kopf erst in Zeile 3: ohne Frage, richtige Spalten.
    moved = ('Positionsbetrag', 'Bon', 'Artikel', 'Datum', 'Zeit', 'Filiale', 'Tag')
    neu = _table(world, place, 'umgestellt.csv', _rows(sales, moved, above=('Kassenexport', '')))
    shown = _preview(world, place, cafe, neu)
    assert shown['fragen'] == [] and _lines(shown)['Summe'] == '22,50 € (wie bisher)'

    # Umbenannt: Frage; die Antwort setzt die Spalte.
    renamed = tuple('Preis' if name == 'Positionsbetrag' else name for name in HEADING)
    neu = _table(world, place, 'umbenannt.csv', _rows(sales, renamed))
    shown = _preview(world, place, cafe, neu)
    assert [frage['rolle'] for frage in shown['fragen']] == ['betrag'] and shown['zeilen'] == []
    frage = shown['fragen'][0]
    assert frage['text'] == 'Die Spalte „Positionsbetrag“ fehlt in der neuen Datei. Welche Spalte ist jetzt „Betrag“?'
    assert {'text': 'Spalte 7: Preis', 'spalte': 7} in frage['antworten'] and frage['antworten'][-1]['spalte'] == 0
    refused = _take(world, place, cafe, neu, shown)
    assert refused.status_code == 409 and refused.json()['detail'] == 'Erst die offenen Fragen beantworten.'
    answered = _preview(world, place, cafe, neu, betrag=7)
    assert answered['fragen'] == [] and _lines(answered)['Summe'] == '22,50 € (wie bisher)'
    assert _take(world, place, cafe, neu, answered, betrag=7).status_code == 200

    # Zweimal „Preis“ (so heißt die Spalte jetzt) an anderer Stelle: Frage mit beiden Spalten.
    twice = ('Preis', 'Filiale', 'Datum', 'Tag', 'Zeit', 'Bon', 'Artikel', 'Preis')
    other = _table(world, place, 'doppelt.csv', _rows(sales, twice))
    shown = _preview(world, place, neu, other)
    frage = shown['fragen'][0]
    assert frage['text'] == '„Preis“ kommt mehrfach vor. Welche Spalte ist „Betrag“?'
    assert [antwort['spalte'] for antwort in frage['antworten']] == [1, 8, 0]


def test_r20_rules_go_along_and_exceptions_per_row_do_not(world, place, cafe):
    old = _show(world, place, cafe)
    changed = _cmd(world, place.project, 'deutung-aendern', {'tabelle': cafe, 'erwartet': old['lesart'],
                                                            'aenderung': {'art': 'zeile', 'zeile': 6, 'wert': 'skip'}})  # fmt: skip
    assert changed.status_code == 200, changed.text
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    shown = _preview(world, place, cafe, neu)
    assert shown['hinweise'] == ['1 Ausnahme der bisherigen Datei gilt nicht mehr: Zeilennummern der alten Datei '
                                 'passen nicht zur neuen.']  # fmt: skip
    assert _lines(shown)['Summe'] == '23,00 € statt 17,50 €'  # Zeile 6 zählt in der neuen Datei wieder
    # Englische Schreibweise in der neuen Datei: nichts wird umgedeutet, die Werte bleiben offen.
    lines = table_samples.cafe_csv_en().decode().split('\n')
    lines[0] = ','.join(HEADING)  # deutsche Überschriften, Werte in englischer Schreibweise
    english = _table(world, place, 'kasse-en.csv', '\n'.join(lines).encode())
    shown = _preview(world, place, cafe, english)
    assert 'ungeklärt' in _lines(shown)['So gelesen']


# ---------------------------------------------------------------- R21 · Abbruch


def test_r21_cancel_leaves_the_table_as_it_was_and_lets_the_new_file_go(world, place, cafe):
    vorher = _show(world, place, cafe)
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    _preview(world, place, cafe, neu)
    cancelled = _cmd(world, place.project, 'aktualisierung', {'aktion': 'verwerfen', 'alt': cafe, 'neu': neu})
    assert cancelled.status_code == 200, cancelled.text
    assert [item['name'] for item in _tables(world, place).values()] == ['kasse.csv']
    assert [item['title'] for item in _listed(world, place.project)] == ['kasse.csv']
    assert _show(world, place, cafe)['lesart'] == vorher['lesart'] and _links() == 0


def _sheet(world, place, upload, sheet):
    ended = _done(world, place.project, _start(world, place.project, upload, sheet).json()['job'])
    assert ended['state'] == 'done', ended
    return ended['result']['table']['access']


def test_cancel_keeps_a_file_another_table_of_the_vorhaben_reads(world, place, cafe):
    """Prüfbefund 2: „Verkäufe“ aus buch.xlsx ist eine eigene Tabelle; „Notizen“ derselben Mappe als neue Daten
    angesehen und abgebrochen: buch.xlsx bleibt, „Verkäufe“ öffnet sich weiter. Der Server entscheidet."""
    upload = _send(world, place.project, 'buch.xlsx', table_samples.cafe_xlsx()).json()['upload']
    sales = _sheet(world, place, upload, 0)
    notes = _sheet(world, place, upload, 1)
    cancelled = _cmd(world, place.project, 'aktualisierung', {'aktion': 'verwerfen', 'alt': cafe, 'neu': notes})
    assert cancelled.status_code == 200, cancelled.text
    assert sorted(item['title'] for item in _listed(world, place.project)) == ['buch.xlsx', 'kasse.csv']
    assert _show(world, place, sales)['zaehlung']['data'] == 5


def test_cancel_keeps_a_table_that_was_there_before_the_update(world, place, cafe):
    """Prüfbefund 2: eine Tabelle, die schon vorher im Vorhaben war, als neue Daten gewählt und abgebrochen: sie
    bleibt; nur eine Datei, die für diese Aktualisierung kam, geht wieder."""
    data = table_samples.cafe_csv({'C': 800}, total=2300)
    before = _table(world, place, 'kasse-alt.csv', data)
    again = _table(world, place, 'kasse-alt.csv', data)  # dieselbe Datei noch einmal für „Daten aktualisieren“
    assert again == before
    cancelled = _cmd(world, place.project, 'aktualisierung', {'aktion': 'verwerfen', 'alt': cafe, 'neu': again})
    assert cancelled.status_code == 200, cancelled.text
    assert sorted(item['title'] for item in _listed(world, place.project)) == ['kasse-alt.csv', 'kasse.csv']


def test_cancel_keeps_a_file_that_lay_in_the_vorhaben_before_without_a_table(world, place, cafe):
    """Prüfbefund 2 (Nachtrag): kasse-feb.csv liegt schon unter „Dateien“ (hochgeladen, nie als Tabelle geöffnet);
    „Daten aktualisieren“ mit genau dieser Datei und „Abbrechen“ lässt sie liegen. Entschieden wird beim Annehmen,
    nicht über Uhrzeiten."""
    data = table_samples.cafe_csv({'C': 800}, total=2300)
    assert _send(world, place.project, 'kasse-feb.csv', data).status_code == 200
    neu = _table(world, place, 'kasse-feb.csv', data)
    cancelled = _cmd(world, place.project, 'aktualisierung', {'aktion': 'verwerfen', 'alt': cafe, 'neu': neu})
    assert cancelled.status_code == 200, cancelled.text
    assert sorted(item['title'] for item in _listed(world, place.project)) == ['kasse-feb.csv', 'kasse.csv']


def test_cancel_takes_out_a_new_file_also_after_a_clock_ahead(world, place, cafe):
    """Prüfbefund 2 (Nachtrag): kam eine Marke aus der Zukunft, geht eine wirklich neue Datei nach „Abbrechen“
    trotzdem wieder."""
    from myai.base.database import ProjectTableCleared
    from myai.tables import files

    with assistant.SessionLocal.begin() as db:
        db.merge(ProjectTableCleared(owner='alice', project_id=place.project, at=files._now() + 10**12))
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    cancelled = _cmd(world, place.project, 'aktualisierung', {'aktion': 'verwerfen', 'alt': cafe, 'neu': neu})
    assert cancelled.status_code == 200, cancelled.text
    assert [item['title'] for item in _listed(world, place.project)] == ['kasse.csv']


def test_a_file_that_was_a_version_before_is_not_taken_again(world, place, cafe):
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    assert _take(world, place, cafe, neu, _preview(world, place, cafe, neu)).status_code == 200
    back = _cmd(
        world,
        place.project,
        'aktualisierung',
        {
            'aktion': 'uebernehmen',
            'alt': neu,
            'neu': cafe,
            **{key: value for key, value in _preview(world, place, neu, cafe).items() if key in ('erwartet', 'lesart')},
        },
    )
    assert back.status_code == 409
    assert back.json()['detail'] == 'Diese Datei war schon einmal eine Fassung dieser Tabelle.'
    assert (
        _cmd(world, place.project, 'aktualisierung', {'aktion': 'verwerfen', 'alt': neu, 'neu': cafe}).status_code
        == 409
    )


def test_a_clock_ahead_on_another_device_never_holds_the_directory_back(world, place):
    """Prüfbefund 5: kam „Alle Dateien löschen“ von einem Gerät mit vorgehender Uhr, liegen Hochladen, Übernehmen,
    Rückgängig, Entfernen und Wiederherstellen trotzdem nach der Marke; der Teil für den Abgleich bleibt gültig."""
    from myai.base.database import ProjectTableCleared, ProjectTableFile
    from myai.tables import files, sync

    future = files._now() + 10**12  # elf Tage voraus
    with assistant.SessionLocal.begin() as db:
        db.add(ProjectTableCleared(owner='alice', project_id=place.project, at=future))
    alt = _table(world, place, 'kasse.csv', table_samples.cafe_csv())
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    assert _take(world, place, alt, neu, _preview(world, place, alt, neu)).status_code == 200
    undone = _cmd(world, place.project, 'aktualisierung', {'aktion': 'verwerfen', 'alt': alt, 'neu': neu})
    assert undone.status_code == 200, undone.text
    with assistant.SessionLocal() as db:
        revision = db.query(ProjectTableFile).filter_by(name='kasse.csv').one().revision
    assert world.client.delete(f'/api/projects/{place.project}/tables/{revision}').status_code == 200
    assert world.client.post(f'/api/projects/{place.project}/tables/{revision}/restore').status_code == 200
    with assistant.SessionLocal() as db:
        part = sync.normalize(sync.state(db, 'alice', place.project))
    stamps = [item['at'] for name in ('files', 'updates', 'choices') for item in part[name]]
    assert part['files'] and part['updates'] and all(at > future for at in stamps)


# ---------------------------------------------------------------- 14c, Schritt 6 · Ansichten gehen mit (C5, C6)


def _vor12(world, place, access, titel, auftrag=None):
    """Eine Ansicht „vor 12 Uhr“ behalten; ohne ``titel`` (None) gibt MyAI den Titel, sonst ist es der der Person."""
    erst = _cmd(world, place.project, 'vorschlag', {'tabelle': access}).json()['output']['vorschlaege'][0]
    marke = _cmd(world, place.project, 'marke', {'tabelle': access, 'col': 4, 'teil': 'minute', 'eingabe': 'vor 12'})
    wahl = {**erst, 'auswahl': {**erst['auswahl'], 'filter': [marke.json()['output']['filter']]}}
    gewaehlt = {'tabelle': access, 'schluessel': wahl['schluessel'], 'auswahl': wahl['auswahl'],
                'rechnung': wahl['rechnung'], 'darstellung': wahl['darstellung'], 'auftrag': auftrag or f'klick-{titel}'}  # fmt: skip
    kept = _cmd(world, place.project, 'ansicht-behalten', {**gewaehlt, **({} if titel is None else {'titel': titel})})
    assert kept.status_code == 200, kept.text
    return kept.json()['output']['view_id']


def _gezeigt(world, place, view_id):
    answer = _cmd(world, place.project, 'ansicht', {'view_id': view_id})
    assert answer.status_code == 200, answer.text
    return answer.json()['output']


def test_c5_a_chosen_view_follows_the_new_file_and_says_what_changed_the_others_keep_their_stand(world, place, cafe):
    mit = _vor12(world, place, cafe, 'Vormittags')
    ohne = _vor12(world, place, cafe, 'Vormittags 2')
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    shown = _preview(world, place, cafe, neu)
    assert {item['view_id'] for item in shown['ansichten']} == {mit, ohne}
    vorher = _gezeigt(world, place, mit)['ansicht']['current']
    zeile_vorher = _gezeigt(world, place, mit)['ergebnis']['kurz']
    taken = _cmd(world, place.project, 'aktualisierung', {'aktion': 'uebernehmen', 'alt': cafe, 'neu': neu, 'erwartet': shown['erwartet'],
                                                              'lesart': shown['lesart'], 'ansichten': [mit]})  # fmt: skip
    assert taken.status_code == 200, taken.text
    (getragen,) = taken.json()['output']['ansichten']
    assert getragen['view_id'] == mit and getragen['vorher'] == vorher

    jetzt = _gezeigt(world, place, mit)
    assert jetzt['ergebnis']['gesamt']['text'] == '18,00 €' and jetzt['frisch'] is True and jetzt['zustand'] == ''
    assert jetzt['ansicht']['quelle']['name'] == 'kasse-neu.csv' and jetzt['tabelle']
    assert jetzt['veraenderung']['text'].startswith('+0,50 € seit ')
    assert jetzt['veraenderung']['gruppen'] == [{'name': 'Dienstag', 'vorher': '7,50 €', 'jetzt': '8,00 €'}]
    # Die Seite erkennt daran die Zeile, die MyAI früher eingefügt hat (und ersetzt nur diese).
    assert jetzt['veraenderung']['vorher_kurz'] == zeile_vorher and zeile_vorher.startswith('17,50')
    # Nicht gewählt: der alte Stand, und das steht da.
    alt = _gezeigt(world, place, ohne)
    assert alt['ergebnis']['gesamt']['text'] == '17,50 €' and alt['tabelle'] == ''
    assert alt['zustand'].endswith('Die Datei wurde inzwischen aktualisiert.') and 'veraenderung' not in alt
    # Derselbe Befehl zweimal: nichts doppelt.
    again = _cmd(world, place.project, 'aktualisierung', {'aktion': 'uebernehmen', 'alt': cafe, 'neu': neu, 'erwartet': shown['erwartet'],
                                                              'lesart': shown['lesart'], 'ansichten': [mit]})  # fmt: skip
    assert again.status_code == 200 and again.json()['output']['ansichten'] == []
    assert _gezeigt(world, place, mit)['ansicht']['current'] == getragen['revision']

    # Eine andere Wahl danach („Änderung behalten“) ist keine Veränderung der Zahlen.
    gewechselt = _cmd(world, place.project, 'ansicht-aendern', {'view_id': mit, 'erwartet': getragen['revision'],
                                                               'titel': 'Morgens'})  # fmt: skip
    assert gewechselt.status_code == 200 and 'veraenderung' not in _gezeigt(world, place, mit)
    zurueck = {'view_id': mit, 'erwartet': gewechselt.json()['output']['revision'], 'ziel': getragen['revision']}
    assert _cmd(world, place.project, 'ansicht-zurueck', zurueck).status_code == 200
    assert 'veraenderung' in _gezeigt(world, place, mit)

    # C6: „Rückgängig“ bringt 17,50 € zurück.
    zurueck = {'view_id': mit, 'erwartet': getragen['revision'], 'ziel': getragen['vorher']}
    undone = _cmd(
        world, place.project, 'aktualisierung', {'aktion': 'verwerfen', 'alt': cafe, 'neu': neu, 'zurueck': [zurueck]}
    )
    assert undone.status_code == 200, undone.text
    wieder = _gezeigt(world, place, mit)
    assert wieder['ergebnis']['gesamt']['text'] == '17,50 €' and wieder['frisch'] is True
    assert wieder['ansicht']['current'] == vorher and 'veraenderung' not in wieder


def test_15b_the_chat_reads_the_same_number_as_the_tile_before_and_after_updating_the_data(world, place, cafe):
    """Weg B: „Was hat sich seit dem Aktualisieren geändert?“ gibt vorher und nachher; die Zahl im Chat ist die der
    Kachel, auch für die Ansicht, die beim alten Stand blieb (mit dem Satz dazu)."""
    mit = _vor12(world, place, cafe, 'Vormittags')
    ohne = _vor12(world, place, cafe, 'Vormittags 2')

    def kurz(view_id):
        answer = _cmd(world, place.project, 'ansicht', {'view_id': view_id, 'kurz': True})
        assert answer.status_code == 200, answer.text
        return answer.json()['output']

    assert kurz(mit)['gesamt'] == _gezeigt(world, place, mit)['ergebnis']['gesamt']['text'] == '17,50\u00a0€'
    assert 'veraenderung' not in kurz(mit)
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    shown = _preview(world, place, cafe, neu)
    taken = _cmd(world, place.project, 'aktualisierung', {'aktion': 'uebernehmen', 'alt': cafe, 'neu': neu, 'erwartet': shown['erwartet'],
                                                              'lesart': shown['lesart'], 'ansichten': [mit]})  # fmt: skip
    assert taken.status_code == 200, taken.text

    jetzt = kurz(mit)
    assert jetzt['gesamt'] == _gezeigt(world, place, mit)['ergebnis']['gesamt']['text'] == '18,00\u00a0€'
    assert jetzt['datei'] == 'kasse-neu.csv' and jetzt['veraenderung']['vorher'] == '17,50\u00a0€'
    assert jetzt['veraenderung']['text'].startswith('+0,50\u00a0€ seit ')
    assert jetzt['veraenderung']['gruppen'] == [{'name': 'Dienstag', 'vorher': '7,50\u00a0€', 'jetzt': '8,00\u00a0€'}]
    assert 'vorher_kurz' not in jetzt['veraenderung'], 'der Chat braucht die frühere Zeile nicht'
    # Die nicht mitgenommene Ansicht zeigt ihre alte Zahl und sagt, dass die Datei aktualisiert wurde.
    alt = kurz(ohne)
    assert alt['gesamt'] == '17,50\u00a0€' and alt['datei'] == 'kasse.csv' and 'veraenderung' not in alt
    assert alt['zustand'].endswith('Die Datei wurde inzwischen aktualisiert.')
    assert alt['seite']['knopf'] == 'Ansicht öffnen'
    # Die Suche nach der Zahl findet die Ansicht mit der neuen Zahl, nicht die alte.
    gefunden = _cmd(world, place.project, 'ansichten', {'suche': '18,00'}).json()['output']
    assert [item['view_id'] for item in gefunden['ansichten']] == [mit]
    # Die Liste nennt die Zahl davor, nur bei der Ansicht, die mitgenommen wurde und deren Zahl eine andere ist.
    liste = {
        item['view_id']: item for item in _cmd(world, place.project, 'ansichten', {}).json()['output']['ansichten']
    }
    assert liste[mit]['zahl'] == '18,00\u00a0€' and liste[mit]['vorher'] == '17,50\u00a0€'
    assert 'vorher' not in liste[ohne]


def test_a_view_with_the_title_myai_gave_gets_the_title_of_the_new_result_a_renamed_one_keeps_its_own(
    world, place, cafe
):
    von_myai = _vor12(world, place, cafe, None)
    eigener = _vor12(world, place, cafe, 'Mein Morgen')
    nachgezogen = _vor12(world, place, cafe, None, auftrag='klick-zweite')
    alter_titel = _gezeigt(world, place, von_myai)['ergebnis']['titel']
    assert (
        alter_titel.endswith('Dezember 2026') and _gezeigt(world, place, nachgezogen)['ansicht']['titel'] == alter_titel
    )
    november = table_samples.cafe_csv({'C': 800}, total=2300).replace(b'.12.2026', b'.11.2026')
    neu = _table(world, place, 'kasse-november.csv', november)
    shown = _preview(world, place, cafe, neu)
    taken = _cmd(world, place.project, 'aktualisierung', {'aktion': 'uebernehmen', 'alt': cafe, 'neu': neu, 'erwartet': shown['erwartet'],
                                                              'lesart': shown['lesart'], 'ansichten': [von_myai, eigener]})  # fmt: skip
    assert taken.status_code == 200, taken.text
    neuer_titel = _gezeigt(world, place, von_myai)['ergebnis']['titel']
    assert neuer_titel.endswith('November 2026') and neuer_titel != alter_titel
    assert _gezeigt(world, place, von_myai)['ansicht']['titel'] == neuer_titel
    assert _gezeigt(world, place, eigener)['ansicht']['titel'] == 'Mein Morgen'
    # Der einzelne Weg („Auf neue Daten umstellen“) macht es ebenso, und die Meldung nennt den neuen Titel.
    stand = _gezeigt(world, place, nachgezogen)['ansicht']['current']
    gezogen = _cmd(world, place.project, 'ansicht-nachziehen', {'view_id': nachgezogen, 'erwartet': stand})
    assert gezogen.status_code == 200, gezogen.text
    assert gezogen.json()['output']['meldung'] == f'„{neuer_titel}“ zeigt jetzt die neuen Daten.'
    assert _gezeigt(world, place, nachgezogen)['ansicht']['titel'] == neuer_titel
    # „Rückgängig“ bringt den alten Titel zurück.
    (getragen,) = [item for item in taken.json()['output']['ansichten'] if item['view_id'] == von_myai]
    zurueck = {'view_id': von_myai, 'erwartet': getragen['revision'], 'ziel': getragen['vorher']}
    assert _cmd(world, place.project, 'ansicht-zurueck', zurueck).status_code == 200
    assert _gezeigt(world, place, von_myai)['ansicht']['titel'] == alter_titel


def test_15a_a_view_left_behind_is_brought_to_the_new_data_and_back(world, place, cafe):
    mit = _vor12(world, place, cafe, 'Vormittags')
    ohne = _vor12(world, place, cafe, 'Vormittags 2')
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    shown = _preview(world, place, cafe, neu)
    taken = _cmd(world, place.project, 'aktualisierung', {'aktion': 'uebernehmen', 'alt': cafe, 'neu': neu, 'erwartet': shown['erwartet'],
                                                              'lesart': shown['lesart'], 'ansichten': [mit]})  # fmt: skip
    assert taken.status_code == 200, taken.text
    stehen = _gezeigt(world, place, ohne)
    assert stehen['nachziehbar'] is True and 'neu_anlegen' not in stehen
    assert _gezeigt(world, place, mit)['nachziehbar'] is False
    vorher = stehen['ansicht']['current']
    falsch = _cmd(world, place.project, 'ansicht-nachziehen', {'view_id': ohne, 'erwartet': 'x' * len(vorher)})
    assert falsch.status_code == 409

    gezogen = _cmd(world, place.project, 'ansicht-nachziehen', {'view_id': ohne, 'erwartet': vorher})
    assert gezogen.status_code == 200, gezogen.text
    out = gezogen.json()['output']
    assert out['vorher'] == vorher and out['meldung'] == '„Vormittags 2“ zeigt jetzt die neuen Daten.'
    jetzt = _gezeigt(world, place, ohne)
    assert jetzt['ergebnis']['gesamt']['text'] == '18,00 €' and jetzt['zustand'] == '' and jetzt['tabelle']
    assert jetzt['ansicht']['quelle']['name'] == 'kasse-neu.csv' and jetzt['nachziehbar'] is False

    zurueck = {'view_id': ohne, 'erwartet': out['revision'], 'ziel': vorher}
    assert _cmd(world, place.project, 'ansicht-zurueck', zurueck).status_code == 200
    wieder = _gezeigt(world, place, ohne)
    assert wieder['ergebnis']['gesamt']['text'] == '17,50 €' and wieder['nachziehbar'] is True


def test_15a_without_the_old_file_here_the_view_asks_to_be_made_anew(world, place, cafe):
    ohne = _vor12(world, place, cafe, 'Vormittags')
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    shown = _preview(world, place, cafe, neu)
    taken = _cmd(world, place.project, 'aktualisierung', {'aktion': 'uebernehmen', 'alt': cafe, 'neu': neu, 'erwartet': shown['erwartet'],
                                                              'lesart': shown['lesart'], 'ansichten': []})  # fmt: skip
    assert taken.status_code == 200, taken.text
    with assistant.SessionLocal() as db:
        revision = db.query(ProjectTableFile).filter_by(name='kasse.csv').one().revision
    assert world.client.delete(f'/api/projects/{place.project}/tables/{revision}').status_code == 200
    stehen = _gezeigt(world, place, ohne)
    assert stehen['nachziehbar'] is False and stehen['zustand'] == 'Die ursprüngliche Datei fehlt.'
    vorher = stehen['ansicht']['current']
    gezogen = _cmd(world, place.project, 'ansicht-nachziehen', {'view_id': ohne, 'erwartet': vorher})
    assert gezogen.status_code == 409 and 'Bitte neu anlegen' in gezogen.text


def test_15a_with_the_new_file_here_but_the_reading_gone_the_view_asks_to_be_made_anew(world, place, cafe):
    """Die neue Datei liegt hier, aber die Lesart der Ansicht ist weg (die alte Tabelle folgt nicht mehr MyAIs
    Vorschlag): kein Knopf „Auf die neuen Daten bringen“ (er würde scheitern), sondern der Satz „Bitte neu anlegen“;
    ein Klick, der trotzdem käme, endet mit 409."""
    ohne = _vor12(world, place, cafe, 'Vormittags')
    lesart = _show(world, place, cafe)['lesart']
    changed = _cmd(world, place.project, 'deutung-aendern', {'tabelle': cafe, 'erwartet': lesart,
                                                            'aenderung': {'art': 'zeile', 'zeile': 6, 'wert': 'skip'}})  # fmt: skip
    assert changed.status_code == 200, changed.text
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    shown = _preview(world, place, cafe, neu)
    taken = _cmd(world, place.project, 'aktualisierung', {'aktion': 'uebernehmen', 'alt': cafe, 'neu': neu, 'erwartet': shown['erwartet'],
                                                              'lesart': shown['lesart'], 'ansichten': []})  # fmt: skip
    assert taken.status_code == 200, taken.text
    stehen = _gezeigt(world, place, ohne)
    assert stehen['nachziehbar'] is False and stehen['zustand'].endswith('Die Datei wurde inzwischen aktualisiert.')
    assert 'Bitte neu anlegen' in stehen['neu_anlegen']
    gezogen = _cmd(
        world, place.project, 'ansicht-nachziehen', {'view_id': ohne, 'erwartet': stehen['ansicht']['current']}
    )
    assert gezogen.status_code == 409 and stehen['neu_anlegen'] in gezogen.text


def test_c6_undo_keeps_a_change_made_meanwhile_and_says_so(world, place, cafe):
    mit = _vor12(world, place, cafe, 'Vormittags')
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    shown = _preview(world, place, cafe, neu)
    taken = _cmd(world, place.project, 'aktualisierung', {'aktion': 'uebernehmen', 'alt': cafe, 'neu': neu, 'erwartet': shown['erwartet'],
                                                              'lesart': shown['lesart'], 'ansichten': [mit]})  # fmt: skip
    (getragen,) = taken.json()['output']['ansichten']
    # Inzwischen (etwa auf einem anderen Gerät) umbenannt.
    renamed = _cmd(world, place.project, 'ansicht-aendern', {'view_id': mit, 'erwartet': getragen['revision'],
                                                            'titel': 'Früh'})  # fmt: skip
    assert renamed.status_code == 200, renamed.text
    zurueck = {'view_id': mit, 'erwartet': getragen['revision'], 'ziel': getragen['vorher']}
    undone = _cmd(
        world, place.project, 'aktualisierung', {'aktion': 'verwerfen', 'alt': cafe, 'neu': neu, 'zurueck': [zurueck]}
    )
    assert undone.status_code == 200, undone.text
    assert '„Früh“ wurde inzwischen anderswo geändert und bleibt so.' in undone.json()['output']['meldung']
    assert _gezeigt(world, place, mit)['ansicht']['titel'] == 'Früh'


def test_c5_columns_of_a_view_are_found_again_by_their_headings_in_another_order(world, place, cafe):
    mit = _vor12(world, place, cafe, 'Vormittags')
    anders = [HEADING[0], HEADING[1], HEADING[2], HEADING[6], HEADING[4], HEADING[5], HEADING[3]]  # Zeit hinten
    data = _rows([(date(2026, 12, 7), 'A', 350), (date(2026, 12, 8), 'B', 400)], heading=anders)
    neu = _table(world, place, 'kasse-neu.csv', data)
    shown = _preview(world, place, cafe, neu)
    assert shown['fragen'] == []
    taken = _cmd(world, place.project, 'aktualisierung', {'aktion': 'uebernehmen', 'alt': cafe, 'neu': neu, 'erwartet': shown['erwartet'],
                                                              'lesart': shown['lesart'], 'ansichten': [mit]})  # fmt: skip
    assert taken.status_code == 200, taken.text
    jetzt = _gezeigt(world, place, mit)
    marken = jetzt['ergebnis']['marken']
    assert [marke['text'] for marke in marken] == ['vor 12 Uhr'] and marken[0]['col'] == 7
    assert jetzt['ergebnis']['gesamt']['text'] == '7,50 €'


# ---------------------------------------------------------------- 14c, Schritt 7 · Übergabeprobe (plan-15 P15:71)


def test_handover_a_former_stand_never_shows_the_newest_numbers_under_its_old_date(world, place, cafe):
    """CSV und XLSX zeigen denselben Ergebnisstand. Danach C korrigieren (gleicher Dateiname), nur die Lesart ändern,
    die Aufbereitung löschen und neu bauen, die Kachel entfernen: jeder frühere Stand bleibt, wie er war, und die
    Kachel zeigt nie neue Zahlen unter altem Datum. (Der Export kommt mit Schritt 4 dazu.)"""
    from myai.tables import store

    csv_view = _vor12(world, place, cafe, 'Vormittags')
    upload = _send(world, place.project, 'cafe.xlsx', table_samples.cafe_xlsx()).json()['upload']
    blaetter = _done(world, place.project, _start(world, place.project, upload).json()['job'])['result']['sheets']
    opened = _done(world, place.project, _start(world, place.project, upload, blaetter.index('Verkäufe')).json()['job'])
    xlsx = opened['result']['table']['access']
    xlsx_view = _vor12(world, place, xlsx, 'Vormittags Excel')
    beide = [_gezeigt(world, place, view)['ergebnis'] for view in (csv_view, xlsx_view)]
    assert beide[0]['gesamt'] == beide[1]['gesamt'] and beide[0]['gesamt']['text'] == '17,50 €'
    assert beide[0]['zeile'] == beide[1]['zeile'] and beide[0]['abdeckung'] == beide[1]['abdeckung']
    erster = _gezeigt(world, place, csv_view)

    # C korrigiert, gleicher Dateiname: die Ansicht geht mit, der frühere Stand bleibt lesbar wie er war.
    neu = _table(world, place, 'kasse.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    shown = _preview(world, place, cafe, neu)
    taken = _cmd(world, place.project, 'aktualisierung', {'aktion': 'uebernehmen', 'alt': cafe, 'neu': neu, 'erwartet': shown['erwartet'],
                                                              'lesart': shown['lesart'], 'ansichten': [csv_view]})  # fmt: skip
    assert taken.status_code == 200, taken.text
    jetzt = _gezeigt(world, place, csv_view)
    assert jetzt['ergebnis']['gesamt']['text'] == '18,00 €'
    frueher = _cmd(world, place.project, 'ansicht', {'view_id': csv_view, 'revision': erster['ansicht']['current']})
    frueher = frueher.json()['output']
    assert frueher['ergebnis']['gesamt']['text'] == '17,50 €' and frueher['stand'] == erster['stand']
    assert frueher['frisch'] is False and jetzt['stand'] >= erster['stand']

    # Nur die Lesart geändert: die Kachel zeigt ihren Stand und sagt es, nie neue Zahlen unter altem Datum.
    lesart = _show(world, place, neu)['lesart']
    changed = _cmd(world, place.project, 'deutung-aendern', {'tabelle': neu, 'erwartet': lesart,
                                                            'aenderung': {'art': 'zeile', 'zeile': 2, 'wert': 'skip'}})  # fmt: skip
    assert changed.status_code == 200, changed.text
    veraltet = _gezeigt(world, place, csv_view)
    assert veraltet['ergebnis']['gesamt']['text'] == '18,00 €' and veraltet['stand'] == jetzt['stand']
    assert veraltet['frisch'] is False and veraltet['zustand'].endswith('Seitdem geändert.')
    zurueck = _cmd(world, place.project, 'deutung-setzen', {'tabelle': neu, 'fassung': changed.json()['output']['vorher'],
                                                           'erwartet': _show(world, place, neu)['lesart']})  # fmt: skip
    assert zurueck.status_code == 200, zurueck.text
    assert _gezeigt(world, place, csv_view)['frisch'] is True

    # Die Aufbereitung gelöscht und neu gebaut: derselbe Stand, wieder frisch.
    for path in store.folder().iterdir():
        path.unlink()
    rebuilt = _cmd(world, place.project, 'deutung', {'tabelle': neu})
    if rebuilt.status_code == 409:
        assert _done(world, place.project, rebuilt.json()['preparing']['job'])['state'] == 'done'
    wieder = _gezeigt(world, place, csv_view)
    assert wieder['ergebnis'] == jetzt['ergebnis'] and wieder['stand'] == jetzt['stand'] and wieder['frisch'] is True

    # Die Kachel entfernt: die Ansicht und ihr früherer Stand bleiben (für Paket 15).
    tile = f'tabelle~{jetzt["ansicht"]["kachel"]}'
    from myai import project_board
    from myai.base.database import Project

    with assistant.SessionLocal.begin() as db:
        project = db.get(Project, place.project)
        kinds = project_board.kinds(project, project_board.listings(world.app.state.packages, 'alice'))
        project_board.change(project, kinds, 'remove', tile=tile)
    from tables_welt import _board

    assert tile not in _board(place.project)
    assert csv_view in {
        item['view_id'] for item in _cmd(world, place.project, 'ansichten', {}).json()['output']['ansichten']
    }
    danach = _cmd(world, place.project, 'ansicht', {'view_id': csv_view, 'revision': erster['ansicht']['current']})
    assert danach.json()['output']['ergebnis']['gesamt']['text'] == '17,50 €'


def test_c7_a_view_that_no_longer_fits_stays_and_the_others_go_on(monkeypatch):
    """Passt eine gewählte Ansicht nicht mehr zur neuen Datei (die Auswertung lehnt ab), bleibt sie beim alten Stand
    und wird genannt; die anderen bekommen ihre neue Fassung."""
    from myai.tables.befehle import ansichten

    teile = {'auswahl': {'v': 1}, 'rechnung': {'art': 'summe'}, 'darstellung': {'art': 'saeule'}, 'titel': 'T'}

    def auswerten(daten, zugriff, auswahl, rechnung, darstellung):
        if daten.jetzt == 'kaputt':
            raise ValueError('Diese Spalte ist keine Zahl mehr.')
        return {
            'auswahl': auswahl,
            'rechnung': rechnung,
            'darstellung': darstellung,
            'ergebnis': {'v': 1, 'titel': 'T neu'},
        }

    class Tabelle:
        def carry_view(self, view_id):
            daten.jetzt = view_id
            return {'of': 'old', 'current': f'alt-{view_id}', 'parts': teile}

    class Daten:
        jetzt = ''

        def table(self, zugriff):
            return Tabelle()

        def views(self):
            return [{'id': 'kaputt'}, {'id': 'gut'}]

        def view(self, view_id):
            return {'body': {'titel': f'Ansicht {view_id}'}, 'result': {'titel': 'T'}}

        def change_view(self, view_id, current, parts, result, table=None):
            return f'neu-{view_id}'

    daten = Daten()
    monkeypatch.setattr(ansichten.auswertung, 'auswerten', auswerten)
    mit, stehen = ansichten.mitnehmen(daten, 'k' * 24, ['kaputt', 'gut'])
    assert mit == [{'view_id': 'gut', 'revision': 'neu-gut', 'vorher': 'alt-gut'}]
    assert stehen == ['Ansicht kaputt']


def test_c5_five_chosen_views_all_follow_the_new_file(world, place, cafe):
    """Mehr als vier gewählte Ansichten: alle bekommen ihre neue Fassung (eigene Grenze, nicht die der Tabellen)."""
    gewaehlt = [_vor12(world, place, cafe, f'Vormittags {n}') for n in range(5)]
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    shown = _preview(world, place, cafe, neu)
    taken = _cmd(world, place.project, 'aktualisierung', {'aktion': 'uebernehmen', 'alt': cafe, 'neu': neu, 'erwartet': shown['erwartet'],
                                                              'lesart': shown['lesart'], 'ansichten': gewaehlt})  # fmt: skip
    assert taken.status_code == 200, taken.text
    assert sorted(item['view_id'] for item in taken.json()['output']['ansichten']) == sorted(gewaehlt)
    assert all(_gezeigt(world, place, view)['ergebnis']['gesamt']['text'] == '18,00\u00a0€' for view in gewaehlt)


def test_c5_a_busy_pc_never_leaves_a_chosen_view_behind(world, place, cafe, monkeypatch):
    """Ist die neue Datei noch nicht fertig gelesen (``Preparing``), wartet MyAI und wiederholt den Befehl. Das heißt
    nie „passt nicht zur neuen Datei“ oder „Bitte neu anlegen“."""
    from myai.tables import store

    mit, ohne = (_vor12(world, place, cafe, name) for name in ('Mit', 'Ohne'))
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    shown = _preview(world, place, cafe, neu)
    monkeypatch.setattr(store, 'QUICK_SECONDS', 0)
    taken = _cmd(world, place.project, 'aktualisierung', {'aktion': 'uebernehmen', 'alt': cafe, 'neu': neu, 'erwartet': shown['erwartet'],
                                                              'lesart': shown['lesart'], 'ansichten': [mit]})  # fmt: skip
    assert taken.status_code == 200, taken.text
    assert 'alten Stand' not in taken.json()['output']['meldung']
    assert _gezeigt(world, place, mit)['ergebnis']['gesamt']['text'] == '18,00 €'
    stand = _gezeigt(world, place, ohne)['ansicht']['current']
    gezogen = _cmd(world, place.project, 'ansicht-nachziehen', {'view_id': ohne, 'erwartet': stand})
    assert gezogen.status_code == 200, gezogen.text
    assert _gezeigt(world, place, ohne)['ergebnis']['gesamt']['text'] == '18,00 €'
