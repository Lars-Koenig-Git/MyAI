"""Schritt 3, Teil B3: eine zweite Datei mit gleichem Aufbau wird erkannt („Gleicher Aufbau wie …“); entschieden wird
mit „Daten aktualisieren“ (die Vorschau zeigt Zeitraum, Summe und Überschneidung). Nur erfundene Daten
(``tests/table_formats.py``, synthetisch und am echten Export ungeprüft)."""

from datetime import date

import table_formats

from test_assistant_credentials import database  # noqa: F401
from tables_welt import _cmd, tables, world  # noqa: F401
from test_table_files import _listed, _opened, _send, place  # noqa: F401
from test_table_jobs import _done, _start, fresh_jobs  # noqa: F401
from test_table_update import _lines, _preview, _show, _table, _take


def _sample(world, place, sample):
    """Die Datei kommt ins Vorhaben und wird gelesen (wie beim Öffnen der Tabelle)."""
    access = _table(world, place, sample.filename, sample.data)
    _show(world, place, access)
    return access


def _listing(world, place):
    return {item['name']: item for item in _cmd(world, place.project, 'tabellen', {}).json()['output']['tabellen']}


def test_a_second_file_built_the_same_way_is_named_and_a_different_one_is_not(world, place):  # noqa: F811
    januar = table_formats.kasse(60, filename='Kasse Januar.csv')
    februar = table_formats.kasse(60, start=date(2026, 2, 2), filename='Kasse Februar.csv')
    _sample(world, place, januar)
    assert 'aehnlich' not in _listing(world, place)['Kasse Januar.csv']
    neu = _sample(world, place, februar)
    gelistet = _listing(world, place)
    assert 'aehnlich' not in gelistet['Kasse Januar.csv']
    assert gelistet['Kasse Februar.csv']['aehnlich']['name'] == 'Kasse Januar.csv'
    alt = gelistet['Kasse Februar.csv']['aehnlich']['tabelle']
    shown = _preview(world, place, alt, neu)
    zeilen = _lines(shown)
    assert zeilen['Zeitraum'] == 'neu 2.2. bis 11.2., bisher 5.1. bis 14.1.'
    # Der Chat sieht es auch (ohne Zelltext).
    stand = _cmd(world, place.project, 'tabelle-stand', {}).json()['output']['tabellen']
    assert {item['datei']: item.get('gleicher_aufbau_wie') for item in stand} == {
        'Kasse Januar.csv': None,
        'Kasse Februar.csv': 'Kasse Januar.csv',
    }
    # Eine Datei mit anderem Aufbau bekommt kein Angebot; auch die neueste nicht, wenn sie schon etwas ersetzt hat.
    _sample(world, place, table_formats.shop(8))
    assert all('aehnlich' not in item for item in _listing(world, place).values())


def test_a_file_that_lost_the_amount_column_gets_no_offer(world, place):  # noqa: F811
    _sample(world, place, table_formats.kasse(30, filename='Kasse Januar.csv'))
    februar = table_formats.kasse(30, start=date(2026, 2, 2), filename='Kasse Februar.csv')
    umbenannt = februar.data.replace('Betrag'.encode(), 'Umsatz'.encode(), 1)
    _sample(world, place, februar._replace(data=umbenannt))
    assert all('aehnlich' not in item for item in _listing(world, place).values())


def test_ratios_get_no_sum_in_the_column_summary(world, place):  # noqa: F811
    alt = _sample(world, place, table_formats.ads(8))
    spalten = _show(world, place, alt)['spalten']
    namen = {spalte['name']: spalte['nr'] for spalte in spalten}
    assert {'CTR', 'Durchschn. CPC', 'Kosten'} <= set(namen)

    def kennwerte(name):
        antwort = _cmd(world, place.project, 'spalte', {'tabelle': alt, 'spalte': namen[name]}).json()['output']
        return {kenn['name'] for kenn in antwort['kennwerte']}

    assert 'Summe' in kennwerte('Kosten')
    assert 'Summe' not in kennwerte('CTR') and 'Summe' not in kennwerte('Durchschn. CPC')


def test_the_refund_question_is_asked_once_through_the_commands_and_the_answer_stays(world, place):  # noqa: F811
    shop = table_formats.shop(12)
    access = _table(world, place, shop.filename, shop.data)
    gezeigt = _show(world, place, access)
    assert gezeigt['lesezeile'].startswith('Gelesen als: Shop, Bestellungen')
    frage = next(item for item in gezeigt['fragen'] if item['id'] == 'erstattung')
    assert [antwort['text'] for antwort in frage['antworten']] == ['Ja, abziehen', 'Nein, mitzählen']
    antwort = _cmd(
        world,
        place.project,
        'deutung-aendern',
        {'tabelle': access, 'erwartet': gezeigt['lesart'], 'aenderung': frage['antworten'][0]['aenderung']},
    )
    assert antwort.status_code == 200, antwort.text
    danach = antwort.json()['output']
    assert all(item['id'] != 'erstattung' for item in danach['fragen'])
    assert 'abgezogen' in danach['lesezeile']
    assert 'abgezogen' in _show(world, place, access)['lesezeile']


def test_once_the_newer_file_replaced_the_older_one_nothing_more_is_offered(world, place):  # noqa: F811
    _sample(world, place, table_formats.kasse(20, start=date(2025, 12, 1), filename='Kasse Dezember.csv'))
    _sample(world, place, table_formats.kasse(60, filename='Kasse Januar.csv'))
    neu = _sample(world, place, table_formats.kasse(60, start=date(2026, 2, 2), filename='Kasse Februar.csv'))
    alt = _listing(world, place)['Kasse Februar.csv']['aehnlich']['tabelle']
    taken = _take(world, place, alt, neu, _preview(world, place, alt, neu))
    assert taken.status_code == 200, taken.text
    listing = _listing(world, place)
    assert all('aehnlich' not in item for item in listing.values()), listing
