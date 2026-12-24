"""Schritt 3, Teil B „Häufige Formate“: die Exporte des Kerns (Kasse, Shop) werden an ihren Spalten
erkannt und richtig gelesen; Erstattungen werden einmal gefragt und die Antwort wandert mit; fehlend ist nie 0. Die
Formate des Beispiel-Pakets prüft ``test_beispiel_lesen.py``.

Die Dateien sind synthetisch und am echten Export ungeprüft (``tests/table_formats.py``). Die Summen rechnet der Test
noch einmal selbst aus den Zeilen der Datei (``_unabhaengig``), nicht mit einer Funktion von MyAI.
"""

import csv
from decimal import Decimal
from io import StringIO

import pytest
import table_formats
from test_tables import _opener
from test_tables import world as world  # noqa: F401

from myai.tables import carry, prepare, reading, rechnen, source, store
from myai.tables.befehle import deutung

META = {'revision': 'c' * 64, 'sheet_key': 'csv'}
ZEILEN = (8, 200)

# Was erkannt sein muss (die Formate des Kerns; die eines Pakets stehen bei dem Paket): Rolle -> Überschrift in der Datei, und der Name in „Gelesen als“.
ERWARTET = {
    'kasse': ('Kasse', {'betrag': 'Betrag', 'datum': 'Datum', 'uhrzeit': 'Uhrzeit', 'bon': 'Bon', 'artikel': 'Artikel',
                        'menge': 'Menge'}),
    'shop': ('Shop, Bestellungen', {'betrag': 'Total', 'datum': 'Created at', 'bon': 'Name',
                                    'artikel': 'Lineitem name', 'menge': 'Lineitem quantity',
                                    'status': 'Financial Status'}),
}  # fmt: skip


class Gelesen:
    """Eine Beispieldatei durch die echte Lesart (``reading.complete`` mit dem Plan, der gerade gilt)."""

    def __init__(self, tmp_path, sample, name, sheet=0):
        self.sample = sample
        self.target = tmp_path / f'{name}.sqlite'
        prepare.prepare(source.rows(sample.kind, sample.data, sheet), self.target, _opener, meta=META)
        self.connection = _opener(self.target)
        self.meta = store._meta(self.connection)
        self.body, self.info = reading.complete(self.connection, self.meta, deutung.plan())
        self.now = 0
        self.use(self.body)

    def use(self, body):
        self.now += 1
        self.body = reading.checked(body)
        self.n, self.facts = reading.build(self.connection, self.meta, self.body, self.now, lambda: None)
        self.connection.commit()
        return self

    def change(self, **wanted):
        self.use(reading.change(self.connection, self.meta, reading.checked_plan(deutung.plan()), self.body, wanted))
        if self.body['header_by'] == 'person':
            self.info = {**self.info, 'tie': []}
        return self

    def lesart(self):
        return {
            'body': self.body, 'facts': self.facts, 'names': reading.headings(self.connection, self.meta, self.body),
            'tie': self.info['tie'], 'measure': self.info['measure'], 'proposal': True, 'number': 0, 'count': 0,
        }  # fmt: skip

    def fragen(self):
        return deutung.fragen(self.lesart())

    def rollen(self):
        namen = self.lesart()['names']
        return {rolle: namen[col - 1] for rolle, col in self.body['roles'].items()}

    def zeile(self):
        return deutung.lesezeile(self.lesart())

    def beantworten(self, erstattung='data'):
        """Beantwortet jede offene Frage mit der erwartbaren Antwort (Euro, Berlin, Erstattungen wie gewünscht)."""
        for _ in range(8):
            fragen = self.fragen()
            if not fragen:
                return self
            frage = fragen[0]
            art = frage['id'].split('-')[0]
            if art == 'erstattung':
                antwort = next(a for a in frage['antworten'] if a['aenderung']['wert'] == erstattung)
            else:
                antwort = frage['antworten'][0]
            self.change(**antwort['aenderung'])
        raise AssertionError(f'Fragen bleiben offen: {self.fragen()}')


@pytest.fixture
def lesen(tmp_path):
    offen = []

    def machen(sample, sheet=0):
        gefunden = Gelesen(tmp_path, sample, f'f{len(offen)}', sheet)
        offen.append(gefunden)
        return gefunden

    yield machen
    for gefunden in offen:
        gefunden.connection.close()


# ---------------------------------------------------------------- Die Gegenprobe aus den Zeilen der Datei


def _zahl(text):
    """``1.234,56`` (deutsch) oder ``1234.56`` als ``Decimal``; ``--`` und leer sind keine Zahl (None)."""
    text = text.strip().replace(' ', '').replace('€', '').replace('%', '').strip()
    if text in ('', '--'):
        return None
    if ',' in text:
        text = text.replace('.', '').replace(',', '.')
    elif text.count('.') == 1 and len(text.split('.')[1]) == 3 and text.split('.')[0].isdigit():
        text = text.replace('.', '')  # 1.412 = tausendvierhundertzwölf (Klicks, Impressionen)
    return Decimal(text)


def _unabhaengig(sample, ohne_erstattet=False):
    """Die Summe der Messspalte aus den Zeilen der Datei, in der kleinsten Einheit (Cent oder ganze Zahl). Jede Art
    Datei wird von Hand gelesen: Kontrollzeilen, Titelzeilen und Zeilen ohne Betrag zählen nie mit."""
    text = sample.data.decode('cp1252' if sample.name == 'kasse' else 'utf-8-sig')
    trenner = ';' if sample.name == 'kasse' else ','
    zeilen = [z for z in csv.reader(StringIO(text), delimiter=trenner) if z and not z[0].startswith(('# ', '#\r'))
              and z[0] != '#']  # fmt: skip
    kopf = next(i for i, z in enumerate(zeilen) if len(z) > 3)
    namen, daten = zeilen[kopf], zeilen[kopf + 1 :]
    messung = {'kasse': 'Betrag', 'shop': 'Total', 'search_console': 'Klicks', 'analytics': 'Aufrufe',
               'ads': 'Kosten', 'meta': 'Ausgegebener Betrag (EUR)'}[sample.name]  # fmt: skip
    spalte = namen.index(messung)
    summe = 0
    for zeile in daten:
        if zeile[0].startswith(('Tagesabschluss', 'Gesamt', 'Ergebnisse gesamt')):
            continue
        if sample.name == 'shop' and ohne_erstattet and zeile[namen.index('Financial Status')] == 'refunded':
            continue
        zahl = _zahl(zeile[spalte])
        if zahl is not None:
            summe += int(zahl * (1 if sample.name in ('search_console', 'analytics') else 100))
    return summe


# ---------------------------------------------------------------- Erkennen, Rollen, Summen (Formate × 8 und 200 Zeilen)


def format_pruefen(lesen, erwartet, name, zeilen):
    sample = table_formats.FORMATE[name](zeilen)
    gefunden = lesen(sample)
    format_, rollen = erwartet[name]
    assert gefunden.body['format'] == format_ and gefunden.zeile().startswith(f'Gelesen als: {format_}')
    assert gefunden.rollen() == rollen
    assert gefunden.body['measure'] == 'betrag'
    gefunden.beantworten(erstattung='data')
    assert gefunden.fragen() == []
    wahrheit = sample.truth
    assert gefunden.facts['sum'] == wahrheit['summe'] == _unabhaengig(sample)
    assert gefunden.facts['kinds']['data'] + gefunden.facts['kinds']['note'] >= wahrheit['zeilen']
    if wahrheit['bons'] is not None:
        assert gefunden.facts['keys'] == wahrheit['bons']
    else:
        assert gefunden.facts['keys'] is None  # ohne sicheren Schlüssel nur Summen und Zeiträume
    assert len(gefunden.facts['checks']) == wahrheit['kontrollzeilen']
    assert all(check['status'] == 'ok' for check in gefunden.facts['checks'])
    abdeckung = gefunden.facts['coverage']
    if name in ('kasse', 'analytics', 'meta') or (name == 'shop' and gefunden.body['zone']):
        assert abdeckung['from'] == wahrheit['von']
    if name in ('kasse', 'analytics'):
        assert abdeckung['to'] == wahrheit['bis'] and abdeckung['days'] == wahrheit['tage']


@pytest.mark.parametrize('zeilen', ZEILEN)
@pytest.mark.parametrize('name', list(ERWARTET))
def test_each_format_is_named_read_with_its_roles_and_adds_up(lesen, name, zeilen):
    format_pruefen(lesen, ERWARTET, name, zeilen)


# ---------------------------------------------------------------- Sonderfälle (B4)


def test_a_receipt_with_three_positions_is_one_receipt_a_storno_lowers_the_sum_and_each_day_is_checked(lesen):
    sample = table_formats.kasse(8)
    gefunden = lesen(sample)
    positionen = [z for z in csv.reader(StringIO(sample.data.decode('cp1252')), delimiter=';') if z[0].isdigit()]
    erster = positionen[0][0]
    assert sum(1 for z in positionen if z[0] == erster) == 3 and len({z[0] for z in positionen}) == 5
    assert gefunden.facts['keys'] == 5 and gefunden.facts['kinds']['data'] == 8
    storno = [z for z in positionen if z[5].startswith('-')]
    assert len(storno) == 1 == sample.truth['storno']
    ohne_storno = sum(int(_zahl(z[5]) * 100) for z in positionen if not z[5].startswith('-'))
    assert gefunden.facts['sum'] == ohne_storno + int(_zahl(storno[0][5]) * 100) == sample.truth['summe']
    assert [c['label'] for c in gefunden.facts['checks']] == ['Tagesabschluss', 'Tagesabschluss']


def test_refunds_are_asked_once_and_the_answer_goes_with_a_file_built_the_same_way(lesen):
    sample = table_formats.shop(8)
    gefunden = lesen(sample)
    wahrheit = sample.truth
    (frage,) = [f for f in gefunden.fragen() if f['id'] == 'erstattung']
    assert frage['text'].endswith('Erstattungen abziehen?')
    assert [a['text'] for a in frage['antworten']] == ['Ja, abziehen', 'Nein, mitzählen']
    assert gefunden.facts['voids']['rows'] == wahrheit['erstattet'] == 1
    assert gefunden.facts['open'] == {'void': 1}  # bis zur Antwort zählen sie nicht mit
    assert gefunden.facts['sum'] == wahrheit['summe_ohne_erstattet']
    gefunden.beantworten(erstattung='skip')
    assert gefunden.facts['sum'] == wahrheit['summe_ohne_erstattet'] == _unabhaengig(sample, ohne_erstattet=True)
    assert gefunden.facts['kinds']['skip'] == 1 and 'erstattet oder storniert, abgezogen' in gefunden.zeile()
    # Eine zweite Datei mit gleichem Aufbau (mehr Bestellungen, andere Zahlen): dieselbe Antwort, keine neue Frage.
    zweite = table_formats.shop(30)
    neu = lesen(zweite)
    assert [f['id'] for f in neu.fragen() if f['id'] == 'erstattung']
    body, fragen, _ = carry.carry(gefunden.body, neu.connection, neu.meta, reading.checked_plan(deutung.plan()))
    assert fragen == [] and body['voids']['answer'] == 'skip'
    neu.use(body)
    assert [f['id'] for f in neu.fragen() if f['id'] == 'erstattung'] == []
    assert neu.facts['sum'] == zweite.truth['summe_ohne_erstattet'] == _unabhaengig(zweite, ohne_erstattet=True)
    # Die andere Antwort zählt mit: die Summe ist die ganze Summe.
    mit = lesen(sample).beantworten(erstattung='data')
    assert mit.facts['sum'] == wahrheit['summe'] and mit.facts['kinds']['skip'] == 0
    assert 'mitgezählt' in mit.zeile()


def test_a_shop_order_has_its_total_once_and_the_other_lines_have_no_amount_not_zero(lesen):
    sample = table_formats.shop(8)
    gefunden = lesen(sample).beantworten(erstattung='data')
    assert gefunden.facts['kinds']['note'] == sample.truth['zeilen_ohne_betrag'] == 4
    assert gefunden.facts['kinds']['data'] == sample.truth['bons'] == 4 and gefunden.facts['keys'] == 4
    assert gefunden.body['zone'] == 'Europe/Berlin' and gefunden.facts['coverage']['from'] == sample.truth['von']


def test_a_dash_is_no_amount_never_0_and_the_period_in_the_title_is_not_a_date_column(lesen):
    sample = table_formats.ads(8)
    gefunden = lesen(sample).beantworten()
    assert gefunden.facts['kinds']['above'] == 2 and gefunden.body['header'] == 3
    assert gefunden.facts['kinds']['note'] == sample.truth['ohne_angabe'] == 1  # Kosten „--“
    assert gefunden.facts['kinds']['data'] == 7 and gefunden.facts['kinds']['open'] == 0
    assert gefunden.facts['sum'] == sample.truth['summe'] == _unabhaengig(sample)
    assert gefunden.facts['coverage'] is None  # der Zeitraum steht nur in der Titelzeile (``zeitraum_im_titel``)
    assert gefunden.facts['checks'][0]['label'] == 'Gesamt: Konto'


def test_an_empty_result_is_no_0_and_the_total_row_is_checked(lesen):
    sample = table_formats.meta(8)
    gefunden = lesen(sample)
    assert gefunden.fragen() == [] and len(gefunden.facts['checks']) == 1
    assert gefunden.facts['sum'] == sample.truth['summe'] == _unabhaengig(sample)
    leer = [z for z in csv.reader(StringIO(sample.data.decode())) if z[0].startswith('Kampagne') and z[-1] == '']
    assert len(leer) == sample.truth['ohne_angabe'] == 2 and gefunden.facts['kinds']['data'] == 8  # leer bleibt leer


def test_a_day_without_dashes_20260105_is_a_date(lesen):
    gefunden = lesen(table_formats.analytics(8))
    assert gefunden.facts['coverage']['from'] == '2026-01-05' and gefunden.facts['kinds']['above'] == 7
    assert next(c for c in gefunden.body['columns'] if c['heading'] == 'Datum')['kind'] == 'date'


def test_an_unknown_export_stays_unnamed_and_asks_rather_than_guesses(lesen):
    sample = table_formats.shop(8)
    umbenannt = sample._replace(
        data=sample.data.replace(b'Financial Status', b'Zahlstand')
        .replace(b'Fulfillment Status', b'Versand')
        .replace(b'Total', b'Summe')
    )
    gefunden = lesen(umbenannt)
    assert gefunden.body['format'] is None and 'Gelesen als' not in gefunden.zeile()
    assert gefunden.body['voids'] is None  # ohne Statusspalte gibt es keine Erstattungsfrage


def test_in_a_shop_export_the_receipt_is_an_order_and_in_a_till_export_it_stays_a_receipt(lesen):
    shop = lesen(table_formats.shop(8)).beantworten(erstattung='data').lesart()
    kasse = lesen(table_formats.kasse(8)).beantworten().lesart()
    assert (
        deutung.rollenname(shop['body'], 'bon') == 'Bestellung'
        and deutung.rollenname(kasse['body'], 'bon') == 'Bonnummer'
    )
    assert deutung.rollenname(shop['body'], 'betrag') == 'Betrag'
    shown = ' '.join(str(item) for item in (deutung.details(shop), deutung.saetze(shop), deutung.lesezeile(shop)))
    assert 'Bonnummer' not in shown and 'Bestellung' in shown
    assert 'Bestellung' not in str(deutung.details(kasse)) and 'Bon' in str(deutung.details(kasse))


# ---------------------------------------------------------------- Prüfung Schritt 3: Storno mit Minusbetrag


def _bestellungen(*zeilen):
    """Eine kleine Shop-Datei (je Bestellung eine Zeile) aus ``(Nummer, Status, Gesamtbetrag)``."""
    kopf = table_formats.SHOP_KOPF
    daten = [list(kopf)]
    for nummer, status, gesamt in zeilen:
        daten.append([nummer, 'kunde@example.test', status, '2026-01-05 10:00:00 +0100', 'fulfilled', 'EUR', gesamt, '0.00', '0.00',
                      gesamt, '2026-01-05 09:00:00 +0100', '1', 'Kaffee', gesamt])  # fmt: skip
    return table_formats.Sample('shop', 'bestellungen.csv', 'csv', ('﻿' + table_formats._csv(daten)).encode('utf-8'), {})


def test_a_cancellation_booked_as_a_minus_amount_is_a_booking_not_a_voided_order(lesen):
    # 10,00 + 4,50 + 3,00 bezahlt und −4,50 „storniert“ sind 13,00; das Wort „storniert“ gilt nur für einen Betrag über 0.
    gefunden = lesen(
        _bestellungen(
            ('#1', 'paid', '10.00'), ('#2', 'paid', '4.50'), ('#3', 'paid', '3.00'), ('#4', 'storniert', '-4.50')
        )
    )
    assert [f['id'] for f in gefunden.fragen() if f['id'] == 'erstattung'] == [], (
        'die Minuszeile ist keine erstattete Bestellung'
    )
    assert gefunden.facts['voids']['rows'] == 0 and gefunden.facts['sum'] == 1300
    assert 'erstattet' not in gefunden.zeile()
    # Gibt es daneben eine echte erstattete Bestellung (Betrag über 0), zählt nur sie: Anzahl und Summe in der Frage und der Zeile.
    gemischt = lesen(_bestellungen(('#1', 'paid', '10.00'), ('#2', 'paid', '4.50'), ('#3', 'paid', '3.00'), ('#4', 'storniert', '-4.50'),
                                   ('#5', 'refunded', '20.00')))  # fmt: skip
    (frage,) = [f for f in gemischt.fragen() if f['id'] == 'erstattung']
    assert frage['text'].startswith('1 Bestellung ist erstattet oder storniert (20,00') and gemischt.facts['voids'] == {
        'rows': 1,
        'sum': 2000,
        'partial': 0,
    }
    gemischt.beantworten(erstattung='skip')
    assert gemischt.facts['sum'] == 1300, (
        'abgezogen wird nur die erstattete Bestellung, die Minuszeile bleibt eine Buchung'
    )
    assert gemischt.facts['kinds']['skip'] == 1
    mitgezaehlt = lesen(
        _bestellungen(('#1', 'paid', '10.00'), ('#2', 'refunded', '20.00'), ('#3', 'storniert', '-4.50'))
    ).beantworten(erstattung='data')
    assert mitgezaehlt.facts['sum'] == 2550


# ---------------------------------------------------------------- Prüfung Schritt 3: welche Spalte zu welchem Kopfwort


def test_the_earlier_word_of_the_list_wins_not_the_column_further_left(lesen):
    # Kopfwörter: „umsatz“ steht vor „kosten“, „datum“ vor „beginn“, „bon“ vor „bestellung“.
    daten = 'Bestellung;Beginn;Kosten;Datum;Umsatz;Bon\n' + ''.join(
        f'{tag};0{tag}.01.2026;{tag * 10},00;0{tag}.01.2026;{tag * 100},00;B{tag}\n' for tag in range(1, 6)
    )
    rollen = lesen(table_formats.Sample('x', 'x.csv', 'csv', daten.encode('utf-8'), {})).rollen()
    assert (rollen['betrag'], rollen['datum'], rollen['bon']) == ('Umsatz', 'Datum', 'Bon')


# ---------------------------------------------------------------- Prüfung Schritt 3: Erstattungswörter


@pytest.mark.parametrize('status', ['Storno', 'STORNO', 'Rückerstattung', 'RÜCKERSTATTUNG', 'Abgebrochen', 'ABGEBROCHEN', 'RÜCKERSTATTET',
                                    'Storniert'])  # fmt: skip
def test_more_words_for_a_refunded_order_in_any_case_with_umlauts(lesen, status):
    gefunden = lesen(_bestellungen(('#1', 'paid', '10.00'), ('#2', status, '20.00')))
    (frage,) = [f for f in gefunden.fragen() if f['id'] == 'erstattung']
    assert frage['text'].startswith('1 Bestellung ist erstattet oder storniert (20,00')
    gefunden.beantworten(erstattung='skip')
    assert gefunden.facts['sum'] == 1000


@pytest.mark.parametrize('status', ['partially_refunded', 'Teilweise erstattet', 'TEILWEISE ERSTATTET'])
def test_partly_refunded_counts_in_full_and_the_line_says_the_file_does_not_say_how_much(lesen, status):
    gefunden = lesen(_bestellungen(('#1', 'paid', '10.00'), ('#2', status, '20.00'), ('#3', 'paid', '3.00')))
    assert [f['id'] for f in gefunden.fragen() if f['id'] == 'erstattung'] == [], (
        'keine Frage: die Zeile zählt ganz mit'
    )
    assert gefunden.facts['sum'] == 3300 and gefunden.facts['kinds']['data'] == 3
    assert gefunden.facts['voids'] == {'rows': 0, 'sum': 0, 'partial': 1}
    assert '1 teilweise erstattet, ganz mitgezählt (die Datei sagt nicht, wie viel)' in gefunden.zeile()
    # Ohne solche Zeile steht nichts davon da.
    assert 'teilweise' not in lesen(_bestellungen(('#1', 'paid', '10.00'))).zeile()


# ---------------------------------------------------------------- Keyword-Planer (Datenquellen Teil 3)
