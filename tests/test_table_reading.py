"""Paket 14a (A2): wie MyAI eine Tabelle versteht. Lesart, Schicht, Zeilenarten, Kontrollsumme, Schlüssel, Fragen,
eigene Fassungen und ihre Grenzen. Nur erfundene Daten (``tools/table_samples.py``); die Rollen sind die
des Kerns; was ein Paket dazugibt, prüft ``test_table_beitrag.py``."""

from contextlib import closing
import json
from pathlib import Path

import pytest
from test_tables import _opener, world  # noqa: F401

from myai.base.database import ProjectTableChoice, ProjectTableReading
from myai.tables import prepare, reading, source, store
from myai.tables.befehle import deutung
from tools import table_samples

PLAN = deutung.plan()
META = {'revision': 'b' * 64, 'sheet_key': 'csv'}


class Read:
    """One prepared file under test: its proposal, layer and what the package says about it."""

    def __init__(self, tmp_path, data, kind='csv', name='t'):
        self.target = tmp_path / f'{name}.sqlite'
        prepare.prepare(source.rows(kind, data, 0), self.target, _opener, meta=META)
        self.connection = _opener(self.target)
        self.meta = store._meta(self.connection)
        self.body, self.info = reading.complete(self.connection, self.meta, PLAN)
        self.now = 0
        self.use(self.body)

    def use(self, body):
        self.now += 1
        self.body = reading.checked(body)
        self.n, self.facts = reading.build(self.connection, self.meta, self.body, self.now, lambda: None)
        self.connection.commit()
        return self

    def change(self, **wanted):
        self.use(reading.change(self.connection, self.meta, reading.checked_plan(PLAN), self.body, wanted))
        if self.body['header_by'] == 'person':  # wie ``store``: die Frage nach der Kopfzeile ist beantwortet
            self.info = {**self.info, 'tie': []}
        return self

    def lesart(self):
        return {
            'body': self.body,
            'facts': self.facts,
            'names': reading.headings(self.connection, self.meta, self.body),
            'tie': self.info['tie'],
            'measure': self.info['measure'],
            'proposal': True,
            'number': 0,
            'count': 0,
        }

    def line(self):
        return deutung.lesezeile(self.lesart())

    def questions(self):
        return deutung.fragen(self.lesart())

    def kinds(self):
        query = f'SELECT r.line, l.k FROM rows AS r JOIN l{self.n} AS l USING (pos) ORDER BY pos'
        return dict(self.connection.execute(query).fetchall())


@pytest.fixture
def read(tmp_path):
    opened = []

    def make(data, kind='csv'):
        found = Read(tmp_path, data, kind, f't{len(opened)}')
        opened.append(found)
        return found

    yield make
    for found in opened:
        found.connection.close()


# ---------------------------------------------------------------- Verstehen (T1–T8)


@pytest.mark.parametrize('sample', ['cafe_csv', 'cafe_csv_en', 'cafe_xlsx'])
def test_t1_the_cafe_reads_the_same_in_every_writing(read, sample):
    found = read(getattr(table_samples, sample)(), 'xlsx' if sample.endswith('xlsx') else 'csv')
    assert found.line() == '5 Buchungen · Kontrollzeile stimmt (22,50\u00a0€) · 1 Zeile ohne Betrag'
    assert found.facts['kinds'] == {'above': 0, 'header': 1, 'data': 5, 'check': 1, 'note': 1, 'skip': 0, 'open': 0}
    assert found.facts['sum'] == 2250 and found.facts['keys'] == 4
    assert found.facts['checks'][0]['status'] == 'ok'
    assert found.facts['coverage']['gaps'][0]['day'] == '2026-12-09'  # die Lücke steht in der Datei, nicht erfunden
    assert found.body['roles']['betrag'] == 7 and found.body['header'] == 1 and not found.questions()
    texts = [item['text'] for item in deutung.saetze(found.lesart())]
    assert any('Gesamt' in text or 'Total' in text for text in texts)


def test_t2_a_wrong_check_row_is_asked_never_added(read):
    found = read(table_samples.cafe_csv({'C': 800}))
    assert found.line() == '5 Buchungen · 1 Zeile ohne Betrag · 1 ungeklärt' and found.facts['sum'] == 2300
    (question,) = found.questions()
    assert question['text'] == (
        'Zeile 8: Die Summe in der Datei (22,50\u00a0€) passt nicht zu den Buchungen (23,00\u00a0€).'
    )
    assert [answer['text'] for answer in question['antworten']] == ['Ist eine Summe', 'Ist eine Buchung',
                                                                    'Zeilen zeigen']  # fmt: skip
    found.change(**question['antworten'][0]['aenderung'])  # „Ist eine Summe“: bleibt verglichen, nie addiert
    check = found.facts['checks'][0]
    assert (check['soll'], check['ist'], check['status']) == (2250, 2300, 'off') and found.facts['sum'] == 2300
    assert found.line() == (
        '5 Buchungen · Kontrollzeile weicht ab (22,50\u00a0€ statt 23,00\u00a0€) · 1 Zeile ohne Betrag'
    )
    assert not found.questions()


def test_t3_receipts_count_per_branch_and_never_guess_without_one(read):
    branches = read(table_samples.branches_csv())
    assert branches.body['key'] == ['filiale', 'datum', 'bon'] and branches.facts['keys'] == 5
    assert branches.facts['sum'] == 2200
    alone = read(table_samples.branches_csv(branch=False))
    assert alone.body['key'] == [] and alone.facts['keys'] is None  # Bon 1 am 7.12. hat zwei Uhrzeiten
    assert any('nicht sicher' in text for text in deutung.details(alone.lesart()))
    assert alone.facts['sum'] == 2200  # die Summe stimmt trotzdem


def test_t4_an_undecided_number_is_asked_with_both_sums(read):
    found = read(table_samples.amounts_csv(['1.234', '2.500', '12.000']))
    rule = found.body['columns'][1]
    assert (rule['kind'], rule['notation']) == ('number', None)
    assert found.facts['columns'][1]['undecided'] == 3 and found.facts['columns'][1]['total'] is None
    assert found.facts['columns'][1]['sums'] == {'de': '15734', 'en': '15.734'}
    (question,) = found.questions()
    assert question['text'] == 'Wie ist 1.234 in der Spalte „Menge“ gemeint?'
    assert [answer['text'] for answer in question['antworten']] == ['1.234 = 1234', '1.234 = 1,234']
    found.change(art='schreibweise', spalte=2, wert='de')
    assert found.facts['columns'][1]['total'] == 15734 and not found.questions()
    assert found.facts['columns'][1]['doubt'] == 0  # die Person hat entschieden: keine Zweifelsmarke mehr
    found.change(art='schreibweise', spalte=2, wert='en')
    assert found.body['columns'][1]['scale'] == 3 and found.facts['columns'][1]['total'] == 15734  # 15,734 in ‰


@pytest.mark.parametrize(
    ('values', 'notation', 'total'),
    [(['1.234', '2.5', '0.75'], 'en', 4484), (['1.234', '2,50', '3,75'], 'de', 124025)],
)
def test_t5_t6_the_other_cells_of_a_column_decide_its_writing(read, values, notation, total):
    found = read(table_samples.amounts_csv(values))
    column = found.facts['columns'][1]
    assert found.body['columns'][1]['notation'] == notation and column['total'] == total
    assert column['doubt'] == 1 and column['doubt_example'] == '1.234'  # gelesen, aber als zweifelhaft gezählt


def test_t6_an_amount_without_whole_cents_stays_open(read):
    found = read(table_samples.cents_csv())
    assert found.facts['open'] == {'cents': 1} and found.facts['sum'] == 550
    assert found.facts['rows_open'] == [{'line': 4, 'text': '3,505 €', 'why': 'cents', 'value': None}]
    assert found.line() == '2 Buchungen · 1 ungeklärt'
    (question,) = found.questions()
    assert [answer['text'] for answer in question['antworten']] == ['3.505,00 €', 'Zeile auslassen']
    found.change(art='zelle', zeile=4, spalte=3, wert='en')
    assert found.facts['sum'] == 350_500 + 550 and found.facts['open'] == {}
    found.change(art='zelle', zeile=4, spalte=3, wert='de')  # wieder ohne ganze Cent: wieder offen, nie gerundet
    assert found.facts['open'] == {'cents': 1}
    found.change(art='zeile', zeile=4, wert='skip')
    assert found.facts['open'] == {} and found.facts['kinds']['skip'] == 1 and found.facts['sum'] == 550


def test_t7_headings_in_line_three_and_the_person_may_move_them(read):
    found = read(table_samples.title_csv())
    assert (found.body['header'], found.body['first'], found.facts['kinds']['above']) == (3, 4, 2)
    assert found.facts['sum'] == 1100 and found.kinds() == {1: 'above', 2: 'above', 3: 'header', 4: 'data', 5: 'data'}
    found.change(art='kopf', zeile=1)
    assert found.body['header'] == 1 and found.body['header_by'] == 'person'
    assert (found.body['first'], found.kinds()[3]) == (2, 'open')  # „Betrag“ ist jetzt eine Zeile ohne Betrag
    found.change(art='kopf', zeile=3)
    assert found.facts['sum'] == 1100 and found.body['header_by'] == 'person'
    found.change(art='kopf', zeile=0)  # ohne Überschriften: Spalte 1, Spalte 2 …
    assert found.body['header'] is None and found.lesart()['names'][:2] == ['Spalte 1', 'Spalte 2']


def test_t8_world_time_stays_world_time_until_a_zone_is_chosen(read):
    found = read(table_samples.utc_csv())
    assert found.body['columns'][0]['kind'] == 'instant' and found.facts['zone_needed']
    (question,) = found.questions()
    assert question['id'] == 'zone'
    values = found.connection.execute(f'SELECT n1, d1, m1 FROM l{found.n} WHERE pos > 1 ORDER BY pos').fetchall()
    assert [value[1:] for value in values] == [(None, None)] * 3  # kein stiller Ortstag
    found.change(art='zone', wert='Europe/Berlin')
    values = found.connection.execute(f'SELECT d1, m1 FROM l{found.n} WHERE pos > 1 ORDER BY pos').fetchall()
    # 21:30 Weltzeit am 31.3. ist 23:30 in Berlin (Sommerzeit), 22:30 schon der 1.4.
    assert values == [('2026-03-31', 23 * 60 + 30), ('2026-04-01', 30), ('2026-04-01', 8 * 60)]
    assert not found.facts['zone_needed'] and not found.questions()


_C = table_samples._csv
# Feste Regel (Lead, 14.12.): still eine Kontrollzeile nur, wenn eine Zelle ganz aus Summenwörtern besteht UND der
# Betrag zu einem klaren Block angrenzender Buchungen passt. Ein Beleg allein ist eine Frage, keiner eine Buchung;
# eine Zeile mit Bon ist eine Buchung; ein Wert in vielen Zeilen ist kein Summenwort.
# Eingabe → (Buchungen, Kontrollzeilen: Stand, Fragen, Summe in Cent).
_ZWEI = ['Artikel;Betrag', 'Kaffee;3,50 €', 'Tee;2,50 €']
_WOERTER = ['Gesamtbetrag', 'Endbetrag', 'Rechnungsbetrag', 'Summen', 'Zusammen', 'Saldo', 'Σ', 'Totals', 'Ergebnis',
            'Tagesabschluss', 'Tageseinnahmen', 'Gesamteinnahmen', 'Gesamtergebnis', 'Gesamtpreis', 'Zu zahlen',
            'insg.', 'Ges.', 'Endsumme', 'Gesamtsumme', 'Umsatz gesamt', 'Summe brutto', 'Gesamt EUR']  # fmt: skip
SUMS = {
    # Runde 1 und 2
    'café': (table_samples.cafe_csv(), 5, ['ok'], [], 2250),
    'falsche Kontrollsumme': (table_samples.cafe_csv({'C': 800}), 5, [], ['summen'], 2300),
    'ohne Kopf, Bon A12': (_C(['07.12.2026;A12;3,50 €', '08.12.2026;2;7,50 €', '08.12.2026;3;7,50 €',
                              '08.12.2026;4;7,50 €']), 4, [], [], 2600),
    'einzelne Zeile ohne Kopf': (_C(['07.12.2026;1;3,50 €']), 1, [], [], 350),
    'Sumatra Kaffee': (_C(['Artikel;Betrag', 'Kaffee;3,50 €', 'Sumatra Kaffee;4,00 €', 'Tee;2,50 €']), 3, [], [], 1000),
    'Summer Roll': (_C(['Artikel;Betrag', 'Kaffee;3,50 €', 'Summer Roll;4,00 €', 'Tee;2,50 €']), 3, [], [], 1000),
    'Totalreiniger': (_C(['Artikel;Betrag', 'Kaffee;3,50 €', 'Totalreiniger;4,00 €', 'Tee;2,50 €']), 3, [], [], 1000),
    'Gesamtpaket': (_C(['Artikel;Betrag', 'Kaffee;3,50 €', 'Gesamtpaket Frühstück;4,00 €', 'Tee;2,50 €']), 3, [], [],
                    1000),
    # 1 + 2 = 3: zufällig gleich, gefragt statt still gezählt (Lead, 14.12.)
    'Artikel 1, 2, 3, 4 €': (_C(['Artikel;Betrag', 'A;1,00 €', 'B;2,00 €', 'C;3,00 €', 'D;4,00 €']), 3, [],
                             ['summen'], 700),
    'Tagessumme mit Datum, ohne Bon': (_C(['Datum;Artikel;Betrag', '07.12.2026;A;1,00 €', '07.12.2026;B;2,00 €',
                                          '07.12.2026;Tagessumme;3,00 €', '08.12.2026;C;4,00 €',
                                          '08.12.2026;Tagessumme;4,00 €']), 3, ['ok', 'ok'], [], 700),
    'Gesamt in der Bon-Spalte mit Datum': (_C(['Datum;Bon;Betrag', '07.12.2026;1;1,00 €', '07.12.2026;2;2,00 €',
                                              '07.12.2026;Gesamt;3,00 €']), 2, ['ok'], [], 300),
    'eine Zeile und Insgesamt': (_C(['Artikel;Betrag', 'Kaffee;3,50 €', 'Insgesamt;3,50 €']), 1, ['ok'], [], 350),
    'Gesamtumsatz': (_C([*_ZWEI, 'Gesamtumsatz;6,00 €']), 2, ['ok'], [], 600),
    'Gesamt unter unbekannten Zwischensummen': (_C(['Artikel;Betrag', 'A;1,00 €', 'B;2,00 €', ';3,00 €', 'C;4,00 €',
                                                   'D;5,00 €', ';9,00 €', 'Gesamt;12,00 €']), 4, ['ok'], ['summen'],
                                                1200),
    'Tagessummen und Gesamt': (_C(['Datum;Bon;Artikel;Betrag', '07.12.2026;1;Summe Kuchen;3,50 €',
                                  '07.12.2026;2;Tee;2,50 €', ';;Summe;6,00 €', '08.12.2026;3;Tee;1,00 €',
                                  ';;Summe;1,00 €', ';;Gesamt;7,00 €']), 3, ['ok', 'ok', 'ok'], [], 700),
    'Netto, MwSt, Brutto': (_C(['Artikel;Betrag', 'A;1,00 €', 'B;2,00 €', 'Netto;3,00 €', 'MwSt;0,57 €',
                               'Brutto;3,57 €']), 3, ['ok', 'ok'], [], 357),
    'Summenwort im Namen, Betrag passt nicht': (_C(['Artikel;Betrag', 'Kaffee;3,50 €', 'Summe Kuchen;4,00 €',
                                                   'Tee;2,50 €']), 3, [], [], 1000),
    '6.000 Zeilen und Gesamt': (_C(['Datum;Betrag', *[f'{1 + i % 28:02d}.12.2026;1,00 €' for i in range(6000)],
                                   'Gesamt;6.000,00 €']), 6000, ['ok'], [], 600_000),
    # Runde 3, B1: Summenwörter, die zuerst fehlten; ein unbekanntes Wort am Ende fragt
    **{f'B1 {wort}': (_C([*_ZWEI, f'{wort};6,00 €']), 2, ['ok'], [], 600) for wort in _WOERTER},
    'B1 Tagesabschluss mit Datum': (_C(['Datum;Artikel;Betrag', '07.12.2026;Kaffee;3,50 €', '07.12.2026;Tee;2,50 €',
                                       '07.12.2026;Tagesabschluss;6,00 €']), 2, ['ok'], [], 600),
    'B1 Wort in der Bon-Spalte': (_C(['Datum;Bon;Betrag', '07.12.2026;1;3,50 €', '07.12.2026;2;2,50 €',
                                     '07.12.2026;Gesamtbetrag;6,00 €']), 2, ['ok'], [], 600),
    'B1 Filiale gefüllt, Artikel leer': (_C(['Filiale;Artikel;Betrag', 'Mitte;Kaffee;3,50 €', 'Mitte;Tee;2,50 €',
                                            'Mitte;;6,00 €']), 2, [], ['summen'], 600),
    'B1 unbekanntes Wort am Ende': (_C([*_ZWEI, 'Kassensturz;6,00 €']), 2, [], ['summen'], 600),
    'B1 Tagessumme mit Filialname': (_C(['Filiale;Artikel;Betrag', 'Mitte;Kaffee;3,50 €', 'Mitte;Tee;2,50 €',
                                        'Mitte;Tagessumme Mitte;6,00 €']), 2, ['ok'], [], 600),
    # B2: ein Summenwort in längerem Text ist keine ganze Zelle; Tage zählen nur zusammenhängend
    'B2 Einkauf Netto': (_C(['Datum;Text;Betrag', '01.12.2026;Bäcker;4,00 €', '02.12.2026;Einkauf Netto;4,00 €',
                             '03.12.2026;Metzger;9,00 €']), 3, [], [], 1700),
    'B2 Cola Total an einem früheren Tag': (_C(['Datum;Artikel;Betrag', '07.12.2026;A;1,00 €', '08.12.2026;B;2,00 €',
                                               '08.12.2026;C;3,00 €', '07.12.2026;Cola Total;1,00 €']), 3, [],
                                            ['summen'], 400),
    # V1: ein leerer Bon ist kein Beleg; eine falsche Kontrollzeile verschiebt den nächsten Block nicht
    'V1 Einkauf Netto ohne Bon': (_C(['Datum;Bon;Artikel;Betrag', '07.12.2026;1;Kaffee;3,50 €',
                                     '07.12.2026;;Einkauf Netto;23,50 €', '07.12.2026;2;Tee;2,50 €']), 2, [],
                                  ['zeile-3'], 600),
    'V1 Trinkgeld brutto, Betrag passt zufällig': (_C(['Datum;Bon;Artikel;Betrag', '07.12.2026;1;Kaffee;3,50 €',
                                                      '07.12.2026;;Trinkgeld brutto;3,50 €',
                                                      '07.12.2026;2;Tee;2,50 €']), 2, [], ['zeile-3'], 600),
    'V1 falsche Zwischensumme, danach Gesamt': (_C(['Datum;Bon;Artikel;Betrag', '07.12.2026;1;Kaffee;3,50 €',
                                                   '07.12.2026;;Zwischensumme;23,50 €', '07.12.2026;2;Tee;47,50 €',
                                                   ';;Gesamt;51,00 €']), 2, ['ok'], ['summen'], 5100),
    # V2: ein schwaches Summenwort in vielen Zeilen wird immer gefragt (eine Frage für alle), nie still
    'V2 Umsatz in jeder Zeile': (_C(['Datum;Art;Betrag', *[f'{1 + i // 3:02d}.12.2026;Umsatz;{1 + i % 4},00 €'
                                                          for i in range(60)]]), 0, [], ['summen'], 0),
    'V2 brutto in jeder Zeile': (_C(['Datum;Steuer;Betrag', *[f'{1 + i // 3:02d}.12.2026;brutto;{1 + i % 4},00 €'
                                                             for i in range(60)]]), 0, [], ['summen'], 0),
    # ein Summenwort in längerem Text ist keines; 1 + 2 = 3 am selben Tag wird gefragt
    'V2 Kunde zahlt Summe bar': (_C(['Datum;Kommentar;Betrag', *[
        f'{1 + i // 3:02d}.12.2026;{"Kunde zahlt Summe bar" if i % 3 == 0 else ""};{1 + i % 4},00 €'
        for i in range(60)]]), 55, [], ['summen'], 13500),
    # V3: verschiedene Fälle in einer Datei
    'V3 Einkauf Netto und Gesamt': (_C(['Artikel;Betrag', 'A;1,00 €', 'B;2,00 €', 'Einkauf Netto;5,00 €',
                                       'Gesamt;8,00 €']), 3, ['ok'], [], 800),
    # S4: Betrag gleich Summe ohne Wort
    'S4 leere Notiz, 100 + 200 = 300': (_C(['Datum;Notiz;Betrag', '07.12.2026;;100,00 €', '07.12.2026;;200,00 €',
                                           '07.12.2026;;300,00 €']), 2, [], ['summen'], 30000),
    'S4 5 + 5 = 10 am selben Tag, nicht angrenzend': (_C(['Datum;Artikel;Betrag', '07.12.2026;A;5,00 €',
                                                         '08.12.2026;B;7,00 €', '07.12.2026;C;5,00 €',
                                                         '07.12.2026;;10,00 €']), 4, [], [], 2700),
    # S5: ein Summenwort über den Buchungen fragt, statt „passt nicht (0,00 €)“
    'S5 Gesamt über den Buchungen': (_C(['Datum;Bon;Artikel;Betrag', ';;Gesamt;7,00 €', '07.12.2026;1;A;1,00 €',
                                        '07.12.2026;2;B;2,00 €', '07.12.2026;3;C;4,00 €']), 3, [], ['summen'], 700),
    # Runde 4 (Fable): Befunde 1–4, 7a, 8, 9, 11, 12
    'R4-1 Tagessumme, 6 von 10 um 1 € daneben': (_C(['Artikel;Betrag', *[
        line for day in range(10) for line in ('A;1,00 €', 'B;3,00 €', 'C;7,00 €',
                                               f'Tagessumme;{11 + (day % 10 < 6)},00 €')]]), 30, ['ok'] * 4,
                                                  ['summen'], 11000),
    'R4-2 Datum;Betrag, Tagessumme ohne Wort': (_C(['Datum;Betrag', *[
        f'{day + 1:02d}.12.2026;{amount},00 €' for day in range(10) for amount in (1, 3, 7, 20, 31)]]), 40, [],
                                                ['summen'], 31000),
    'R4-3 leere Notiz, ein Tag': (_C(['Datum;Notiz;Betrag', *[f'07.12.2026;;{amount},00 €'
                                                             for amount in (1, 3, 7, 20, 31)]]), 4, [], ['summen'],
                                  3100),
    'R4-4 Artikel;Netto;Brutto ohne Wort': (_C(['Artikel;Netto;Brutto', 'A;2,94;3,50 €', 'B;2,06;2,45 €',
                                               ';5,00;5,95 €', 'C;8,40;10,00 €', 'D;17,60;20,94 €', ';31,00;36,89 €']), 4, [], ['summen'],
                                            3689),
    'R4-7a nicht prüfbar': (_C(['Artikel;Betrag', 'Aral;40,00 €', 'Rewe;3,505 €', 'Edeka;10,00 €', 'Total;55,00 €']),
                            2, [], ['cent-3', 'summen'], 5000),
    'R4-8 Netto ist ein Markt': (_C(['Text;Betrag', 'Bäcker;4,00 €', 'Netto;4,00 €', 'Metzger;9,00 €', 'Netto;9,00 €',
                                    'Rewe;30,00 €']), 3, [], ['summen'], 4300),
    'R4-9 Tagessumme mit Bon': (_C(['Datum;Bon;Artikel;Betrag', '07.12.2026;Z0;Kaffee;3,50 €',
                                   '07.12.2026;Z0;Tee;2,50 €', '07.12.2026;Z1;Tagessumme;6,00 €']), 2, [], ['summen'],
                                600),
    'R4-11 Filialsummen und Tagessumme': (_C(['Datum;Filiale;Artikel;Betrag', *[
        line for day, (a, b, c, d) in enumerate([(10, 20, 5, 11), (12, 13, 21, 8)]) for line in (
            f'0{day + 7}.12.2026;Nord;A;{a},00 €', f'0{day + 7}.12.2026;Nord;B;{b},00 €', f';Nord;Summe;{a + b},00 €',
            f'0{day + 7}.12.2026;Süd;C;{c},00 €', f'0{day + 7}.12.2026;Süd;D;{d},00 €', f';Süd;Summe;{c + d},00 €',
            f';;Tagessumme;{a + b + c + d},00 €')]]), 8, ['ok'] * 6, [], 10000),
    'R4-12 Summe ohne Wort mit Kategorie': (_C(['Kategorie;Artikel;Betrag', 'Lebensmittel;Brot;2,50 €',
                                               'Lebensmittel;Milch;1,20 €', 'Lebensmittel;;3,70 €',
                                               'Drogerie;Seife;1,99 €', 'Drogerie;Zahnpasta;2,49 €']), 4, [],
                                            ['summen'], 818),
    # Engere Grenze (Lead, 14.12.): eine Zeile mit Bon ist nur die Summe ihres eigenen Bons, der mit ihr endet
    'Bon: 1,25 + 1,25 = 2,50 mitten im Bon': (_C(['Datum;Bon;Artikel;Betrag', '07.12.2026;7;Kaffee;1,25 €',
                                                 '07.12.2026;7;Kaffee;1,25 €', '07.12.2026;7;Kuchen;2,50 €',
                                                 '07.12.2026;7;Saft;3,00 €']), 4, [], [], 800),
    'Bon: 1,25 + 1,25 = 2,50 am Ende des Bons': (_C(['Datum;Bon;Artikel;Betrag', '07.12.2026;7;Kaffee;1,25 €',
                                                    '07.12.2026;7;Kaffee;1,25 €', '07.12.2026;7;Kuchen;2,50 €',
                                                    '07.12.2026;8;Tee;3,00 €']), 3, [], ['summen'], 550),
    'Bon: 1 + 2 = 3 über drei Bons': (_C(['Datum;Bon;Artikel;Betrag', '07.12.2026;1;A;1,00 €', '07.12.2026;2;B;2,00 €',
                                         '07.12.2026;3;C;3,00 €']), 3, [], [], 600),
}  # fmt: skip


@pytest.mark.parametrize('case', list(SUMS))
def test_sums_count_once_and_ask_when_only_one_sign_says_sum(read, case):
    data, bookings, checks, questions, total = SUMS[case]
    found = read(data)
    assert found.facts['kinds']['data'] == bookings
    assert [check['status'] for check in found.facts['checks']] == checks
    assert [question['id'] for question in found.questions()] == questions
    assert found.facts['sum'] == total
    # Invariante: jede stille Kontrollzeile hat eine Zelle nur aus Summenwörtern (1a) und ihr Betrag ist die Summe
    # ihres Blocks (1b); jede andere wird gefragt oder ist nicht prüfbar.
    words = reading.SumWords(found.body['checks']['words'], found.body['checks']['fill'])
    asked = {question['id'] for question in found.questions()}
    for check in found.facts['checks']:
        cells = found.connection.execute('SELECT * FROM rows WHERE line = ?', (check['line'],)).fetchone()
        texts = [cell for cell in cells if isinstance(cell, str) and cell.strip()]
        alone = []
        for index, text in enumerate(texts):
            others = {token for other in texts[:index] + texts[index + 1 :] for token in reading._tokens(other)}
            rest = words.rest(text)
            if rest is not None and set(rest) <= others:
                alone.append(text)
        assert alone and check['status'] in ('ok', 'unknown')  # still nur, wenn Wort und Block passen
    open_sums = found.connection.execute(f"SELECT count(*) FROM l{found.n} WHERE k = 'open' AND why IN ('sum', 'off')")
    assert open_sums.fetchone()[0] == found.facts['asked']['count'] and ('summen' in asked) == bool(
        found.facts['asked']['count'])  # fmt: skip


def test_a_sum_answer_holds_for_its_set_of_rows_and_one_by_one_on_wish(read):
    rows = ['Artikel;Betrag', 'A;1,00 €', 'B;2,00 €', ';3,00 €', 'C;4,00 €', 'D;5,00 €', ';9,00 €']
    found = read(_C(rows))
    (question,) = found.questions()
    assert question['text'] == '2 Zeilen sehen wie Summen aus. Was sind sie?'
    assert [answer['text'] for answer in question['antworten']] == ['Alle Summen', 'Alle Buchungen', 'Einzeln']
    assert found.facts['asked'] == {'count': 2, 'rows': reading.rows_key([4, 7]),
                                    'first': {'line': 4, 'value': 300, 'why': 'sum', 'ist': 300}}  # fmt: skip
    assert found.line() == '4 Buchungen · 2 ungeklärt' and found.facts['sum'] == 1200  # nie still doppelt
    vorher = found.lesart()
    found.change(**question['antworten'][0]['aenderung'])  # „Alle Summen“: für genau diese zwei Zeilen
    assert found.body['checks']['sums'] == [{'rows': reading.rows_key([4, 7]), 'answer': 'check'}]
    assert found.body['lines']['check'] == []
    assert deutung.meldung(vorher, found.lesart(), question['antworten'][0]['aenderung']).startswith(
        '2 Zeilen sind Summen.')  # fmt: skip
    assert found.facts['kinds']['check'] == 2 and not found.questions() and found.facts['sum'] == 1200
    found.change(art='summen', wert='data', kennung=reading.rows_key([4, 7]))  # „Alle Buchungen“: zählen mit
    assert found.facts['sum'] == 2400 and not found.questions() and len(found.body['checks']['sums']) == 1
    found.change(art='zeile', zeile=4, wert='check')  # einzeln: Zeile 4 ist eine Summe; die Menge ist eine andere
    assert found.kinds()[4] == 'check' and found.kinds()[7] == 'open'
    assert found.questions()[0]['text'].startswith('Zeile 7 sieht wie eine Summe aus')
    with pytest.raises(reading.ReadingError):
        found.change(art='summen', wert='check')  # ohne Kennung der Zeilen keine Sammelantwort


def test_a_stored_sum_answer_asks_anew_when_its_rows_change(read):
    # Befund 10: nach „Alle Summen“ wird eine geklärte Zelle zufällig die Summe ihres Blocks; still würde sie
    # Kontrollzeile. Jetzt ist die Menge eine andere, und MyAI fragt alle neu.
    rows = ['Artikel;Betrag', 'A;1,00 €', 'B;2,00 €', ';3,00 €', 'F;10,00 €', 'G;20,00 €', ';30,00 €',
            'C;1.000,00 €', 'D;2.505,00 €', 'E;3,505 €']  # fmt: skip
    found = read(_C(rows))
    found.change(**found.questions()[-1]['antworten'][0]['aenderung'])  # „Alle Summen“ für die Zeilen 4 und 7
    assert found.facts['kinds']['check'] == 2 and found.facts['sum'] == 353_800
    found.change(art='zelle', zeile=10, spalte=2, wert='en')  # 3,505 € heißt 3.505,00 € = 1.000 + 2.505
    (question,) = found.questions()
    assert question['text'] == '3 Zeilen sehen wie Summen aus. Was sind sie?'
    assert found.kinds()[10] == 'open' and found.facts['sum'] == 353_800  # nie still Kontrollzeile oder doppelt


def test_many_rows_that_look_like_sums_are_one_question_with_every_row(read):
    # Früher eine Ausnahme je Zeile: mehr als 200 endeten mit 413. Jetzt gilt eine Antwort für alle, auch über 200.
    rows = ['Artikel;Betrag']
    for day in range(300):
        rows += [f'A{day};1,00 €', f'B{day};2,00 €', ';3,00 €']
    found = read(_C(rows))
    assert found.facts['asked']['count'] == 300
    found.change(**found.questions()[0]['antworten'][0]['aenderung'])
    assert found.facts['kinds']['check'] == 300 and found.facts['sum'] == 90000 and not found.questions()


def test_250_rows_with_umsatz_are_all_asked_and_answered_at_once(read):
    # Befund 7b/7c: 250 Zeilen „Umsatz n“ nach einer Buchung: keine bleibt ungefragt, eine Antwort für alle.
    found = read(_C(['Text;Betrag', 'Kaffee;3,50 €', *[f'Umsatz {day};{day + 1},00 €' for day in range(250)]]))
    assert found.facts['asked']['count'] == 250 and found.facts['kinds']['data'] == 1
    (question,) = found.questions()
    found.change(**question['antworten'][1]['aenderung'])  # „Alle Buchungen“
    assert found.facts['kinds']['data'] == 251 and not found.questions()
    assert found.facts['sum'] == 350 + sum(range(1, 251)) * 100


def test_a_sum_that_does_not_fit_may_be_a_booking(read):
    found = read(table_samples.cafe_csv({'C': 800}))
    (question,) = found.questions()
    found.change(**question['antworten'][1]['aenderung'])  # „Ist eine Buchung“
    assert found.facts['sum'] == 4550 and found.facts['checks'] == [] and not found.questions()


def test_the_decision_table_in_one_function():
    s, w, f, no = reading.STRONG, reading.WEAK, reading.FREQUENT_WEAK, reading.NO_WORD
    table = {
        (s, False, 1): 'check', (s, False, 2): 'check', (w, False, 2): 'check', (w, False, 1): 'ask',
        (s, True, 2): 'ask', (w, True, 2): 'ask', (s, False, 0): 'ask', (w, False, 0): 'ask',
        (f, False, 2): 'ask', (f, False, 0): 'ask', (no, False, 2): 'ask', (no, True, 3): 'ask',
        (no, False, 1): 'data', (no, True, 0): 'data',
    }  # fmt: skip
    assert {key: reading.classify(*key) for key in table} == table


HEADS = {
    'Kopf aus Wörtern über Daten': (['Datum;Bon;Betrag', '07.12.2026;1;3,50 €'], 1, []),
    'ohne Kopf': (['07.12.2026;1;3,50 €', '08.12.2026;2;7,50 €'], None, []),
    'Jahre als Überschriften': (['Monat;2024;2025;2026', 'Januar;100;200;300', 'Februar;110;210;310'], None, [1]),
    'Zahlen über Zahlen, ein Teil passt': (['1;2;3', '07.12.2026;10;3,50 €', '08.12.2026;11;7,50 €'], 1, [1]),
    'zwei Zeilen gleich gut': (['Kassenbericht;Filiale;Mitte', 'Datum;Bon;Betrag', '07.12.2026;1;3,50 €',
                                '08.12.2026;2;7,50 €'], 1, [1, 2]),
    'Titel über dem Kopf': (['Kassenbericht Filiale Mitte', 'Zeitraum: Dezember 2026', 'Datum;Bon;Betrag',
                             '07.12.2026;1;3,50 €', '07.12.2026;2;7,50 €'], 3, []),
    # V4: nur Textspalten – still nur mit üblichen Spaltennamen, sonst einmal fragen
    'V4 nur Namen und Texte': (['Anna;Gut', 'Ben;Schlecht', 'Cem;Naja'], None, [1]),
    'V4 Rezensionen mit Spaltennamen': (['Kunde;Rezension', 'Anna;Gut', 'Ben;Schöner Tag'], 1, []),
    'V4 Kundenname und Bewertungstext': (['Kundenname;Bewertungstext', 'Anna;Gut', 'Ben;Schlecht'], 1, []),
    'V4 Titel über Spaltennamen': (['Bewertungen Dezember', 'Name;Kommentar', 'Anna;Gut'], 2, []),
    # Runde 4, Befund 5: still nur, wenn jede Zelle ganz ein üblicher Spaltenname ist
    **{f'R4-5 {text}': ([f'Anna;{text}', 'Ben;Schlecht', 'Cem;Naja'], None, [1])
       for text in ('Top Produkt', 'Super Leistung', 'Toller Shop', 'Artikel kaputt', 'Preis ok', 'ein Stern',
                    'Marktplatz', 'Text')},
    'R4-5 Name und Text': (['Name;Text', 'Anna;Top Produkt', 'Ben;Schlecht'], 1, []),
    'R4-5 Vorname, Nachname, Kommentar': (['Vorname;Nachname;Kommentar', 'Anna;Arm;Gut', 'Ben;Bein;Naja'], 1, []),
}  # fmt: skip


@pytest.mark.parametrize('case', list(HEADS))
def test_headings_only_where_they_differ_clearly_from_the_data(read, case):
    rows, header, doubt = HEADS[case]
    found = read(_C(rows))
    assert (found.body['header'], found.info['tie']) == (header, doubt)
    kopf = [question for question in found.questions() if question['id'] == 'kopf']
    assert bool(kopf) == bool(doubt)
    if len(doubt) == 1:
        assert kopf[0]['text'] == f'Ist Zeile {doubt[0]} eine Überschrift?'
        assert [answer['text'] for answer in kopf[0]['antworten']] == ['Ja', 'Nein']
    elif doubt:
        assert kopf[0]['antworten'][-1]['text'] == 'Es gibt keine'


def test_a_file_of_texts_keeps_all_rows_until_asked(read):
    found = read(_C(['Anna;Gut', 'Ben;Schlecht', 'Cem;Naja']))
    assert found.facts['kinds']['data'] == 3
    found.change(**found.questions()[0]['antworten'][0]['aenderung'])  # „Ja“
    assert found.body['header'] == 1 and found.facts['kinds']['data'] == 2 and not found.questions()


# ---------------------------------------------------------------- Generator: Dateien mit bekannter Wahrheit (D)


def _eur(cents):
    sign, cents = ('-', -cents) if cents < 0 else ('', cents)
    return f'{sign}{cents // 100:,}'.replace(',', '.') + f',{cents % 100:02d} €'


def _amount(rnd, whole=False):
    return rnd.randint(1, 9) * 100 if whole else rnd.randint(100, 4999)


def _days(rnd):
    return [f'{day:02d}.12.2026' for day in range(1, rnd.randint(2, 8) + 1)]


def _form_tagessumme(rnd):  # Befund 1: Tagessummen, manche daneben
    lines, whole = ['Artikel;Betrag'], rnd.random() < 0.5
    for _ in _days(rnd):
        amounts = [_amount(rnd, whole) for _ in range(rnd.randint(1, 5))]
        lines += [(f'{rnd.choice("ABCDEFG")};{_eur(a)}', 'booking', a) for a in amounts]
        total = sum(amounts) + (rnd.choice((100, -100, 1)) if rnd.random() < 0.4 else 0)
        lines.append((f'{rnd.choice(("Tagessumme", "Summe", "Gesamt"))};{_eur(total)}', 'sum', total))
    return lines


def _form_datum_betrag(rnd, notiz=False):  # Befunde 2, 3: Tagessumme ohne Wort, mit Datum
    lines = ['Datum;Notiz;Betrag' if notiz else 'Datum;Betrag']
    for day in _days(rnd):
        amounts = [_amount(rnd, rnd.random() < 0.3) for _ in range(rnd.randint(2, 5))]
        cells = [day, ''] if notiz else [day]
        lines += [(';'.join([*cells, _eur(a)]), 'booking', a) for a in amounts]
        lines.append((';'.join([*cells, _eur(sum(amounts))]), 'sum', sum(amounts)))
    return lines


def _form_netto_brutto(rnd):  # Befund 4: Netto und Brutto, Zwischensummen ohne Wort
    lines, groups = ['Artikel;Netto;Brutto'], []
    for _ in range(rnd.randint(1, 4)):
        items = [(rnd.choice('ABCDEF'), rnd.randint(100, 3000)) for _ in range(rnd.randint(2, 4))]
        items = [(name, net, round(net * 1.19)) for name, net in items]
        lines += [(f'{name};{_eur(net)[:-2]};{_eur(gross)}', 'booking', gross) for name, net, gross in items]
        net, gross = sum(item[1] for item in items), sum(item[2] for item in items)
        lines.append((f';{_eur(net)[:-2]};{_eur(gross)}', 'sum', gross))
        groups.append((net, gross))
    if len(groups) > 1:
        net, gross = sum(g[0] for g in groups), sum(g[1] for g in groups)
        lines.append((f';{_eur(net)[:-2]};{_eur(gross)}', 'sum', gross))
    return lines


def _form_bon_summen(rnd):  # Befund 9: Tagessumme mit und ohne Bon
    lines, bon = ['Datum;Bon;Artikel;Betrag'], 1
    for day in _days(rnd):
        amounts = []
        for _ in range(rnd.randint(1, 4)):
            items = [_amount(rnd, rnd.random() < 0.3) for _ in range(rnd.randint(1, 4))]
            amounts += items
            lines += [(f'{day};{bon};{rnd.choice("ABCDE")};{_eur(item)}', 'booking', item) for item in items]
            if len(items) >= 2 and rnd.random() < 0.3:  # die Summe des Bons ohne Wort, mit seiner Nummer
                lines.append((f'{day};{bon};;{_eur(sum(items))}', 'sum', sum(items)))
            bon += 1
        total = sum(amounts) + (50 if rnd.random() < 0.3 else 0)
        receipt = f'Z{bon}' if rnd.random() < 0.3 else ''
        lines.append((f'{day};{receipt};Tagessumme;{_eur(total)}', 'sum', total))
    return lines


def _form_filialen(rnd):  # Befund 11: Summen je Filiale und Tagessumme
    lines = ['Datum;Filiale;Artikel;Betrag']
    for day in _days(rnd):
        day_total = 0
        for branch in rnd.sample(['Nord', 'Süd', 'West'], rnd.randint(1, 3)):
            amounts = [_amount(rnd) for _ in range(rnd.randint(2, 3))]
            lines += [(f'{day};{branch};{rnd.choice("ABC")};{_eur(a)}', 'booking', a) for a in amounts]
            total = sum(amounts) + (100 if rnd.random() < 0.2 else 0)
            lines.append((f';{branch};Summe;{_eur(total)}', 'sum', total))
            day_total += sum(amounts)
        lines.append((f';;Tagessumme;{_eur(day_total)}', 'sum', day_total))
    return lines


def _form_negativ(rnd):  # Storno und Rückgabe, Summe auch 0,00 €
    lines, amounts = ['Artikel;Betrag'], []
    for _ in range(rnd.randint(2, 8)):
        amount = _amount(rnd)
        amounts.append(amount)
        lines.append((f'Ware;{_eur(amount)}', 'booking', amount))
        if rnd.random() < 0.4:
            amounts.append(-amount)
            lines.append((f'Storno;{_eur(-amount)}', 'booking', -amount))
    lines.append((f'Summe;{_eur(sum(amounts))}', 'sum', sum(amounts)))
    return lines


def _form_netto_wort(rnd):  # Befund 8: Netto ist auch ein Markt
    lines, amounts = ['Text;Betrag'], []
    for _ in range(rnd.randint(3, 12)):
        amounts.append(_amount(rnd))
        lines.append((f'{rnd.choice(("Netto", "Rewe", "Aldi", "Bäcker", "Netto"))};{_eur(amounts[-1])}', 'booking',
                      amounts[-1]))  # fmt: skip
        if len(amounts) >= 2 and rnd.random() < 0.15:
            lines.append((f'Zwischensumme;{_eur(sum(amounts))}', 'sum', sum(amounts)))
            amounts = []
    return lines


def _form_buchungen(rnd):  # viele kleine ganze Beträge ohne Summen: Gleichheit nur zufällig
    lines = ['Datum;Kategorie;Artikel;Betrag']
    for day in _days(rnd):
        for _ in range(rnd.randint(1, 6)):
            amount = _amount(rnd, True)
            lines.append((f'{day};{rnd.choice(("Essen", "Trinken"))};{rnd.choice("ABCD")};{_eur(amount)}', 'booking',
                          amount))  # fmt: skip
    return lines


def _form_umsatz(rnd):  # ein schwaches Summenwort in jeder Zeile
    lines = ['Datum;Art;Betrag']
    for day in _days(rnd):
        for _ in range(rnd.randint(1, 4)):
            amount = _amount(rnd, rnd.random() < 0.5)
            lines.append((f'{day};Umsatz;{_eur(amount)}', 'booking', amount))
    return lines


_TEXTS = ['Top Produkt', 'Schlecht', 'Naja', 'Super Leistung', 'Toller Shop', 'Artikel kaputt', 'Preis ok',
          'ein Stern', 'Marktplatz', 'Gerne wieder', 'Insgesamt war es super', 'Zu teuer']  # fmt: skip
_NAMES = ['Anna', 'Ben', 'Cem', 'Dana', 'Eli', 'Fynn']
_HEADS = [['Name', 'Text'], ['Kunde', 'Rezension'], ['Name', 'Kommentar'], ['Vorname', 'Nachname', 'Text']]


def _form_texte(rnd, heading):  # Befund 5: reine Textdateien, mit und ohne Kopf
    head = rnd.choice(_HEADS)
    rows = [';'.join([*rnd.sample(_NAMES, len(head) - 1), rnd.choice(_TEXTS)]) for _ in range(rnd.randint(2, 8))]
    return [';'.join(head), *rows] if heading else rows


def _form_rezensionen(rnd):
    return ['Datum;Sterne;Text', *[f'{day};{rnd.randint(1, 5)};{rnd.choice(_TEXTS)}' for day in _days(rnd)]]


FORMS = {
    'tagessumme': _form_tagessumme,
    'datum_betrag': _form_datum_betrag,
    'leere_notiz': lambda rnd: _form_datum_betrag(rnd, notiz=True),
    'netto_brutto': _form_netto_brutto,
    'bon_summen': _form_bon_summen,
    'filialen': _form_filialen,
    'negativ': _form_negativ,
    'netto_wort': _form_netto_wort,
    'buchungen': _form_buchungen,
    'umsatz': _form_umsatz,
    'texte_ohne_kopf': lambda rnd: _form_texte(rnd, False),
    'texte_mit_kopf': lambda rnd: _form_texte(rnd, True),
    'rezensionen': _form_rezensionen,
}


def test_generated_files_never_count_a_sum_silently_nor_hide_a_row(tmp_path):
    """Feste Startwerte, 13 Formen, 520 Dateien mit bekannter Wahrheit. Invariante je Datei: eine still
    weggelassene Zeile ist immer eine echte Summe, eine still gezählte immer eine Buchung; jede andere steht in der
    gesammelten Frage, und die Frage umfasst alle solchen Zeilen. Textdateien: Kopf richtig oder gefragt."""
    import random

    files = 0
    for form, make in FORMS.items():
        for seed in range(40):
            rnd = random.Random(f'{form}-{seed}')
            made = make(rnd)
            found = Read(tmp_path, _C([line if type(line) is str else line[0] for line in made]), name=f'g{files}')
            files += 1
            try:
                if form.startswith('texte'):
                    truth = 1 if form == 'texte_mit_kopf' else None
                    assert found.body['header'] == truth or 1 in found.info['tie'], (form, seed)
                    continue
                kinds, booked = found.kinds(), 0
                for line, item in enumerate(made, 1):
                    if type(item) is str:
                        continue
                    _, truth, cents = item
                    kind = kinds[line]
                    assert kind in (('data', 'open') if truth == 'booking' else ('check', 'open')), (form, seed, line)
                    booked += cents if kind == 'data' else 0
                assert found.facts['sum'] == (booked if found.body['measure'] else None), (form, seed)
                open_rows = found.connection.execute(f"SELECT why FROM l{found.n} WHERE k = 'open'").fetchall()
                assert all(why in ('sum', 'off') for (why,) in open_rows), (form, seed)
                assert found.facts['asked']['count'] == len(open_rows), (form, seed)
                assert ('summen' in [q['id'] for q in found.questions()]) == bool(open_rows), (form, seed)
            finally:
                found.connection.close()
    assert files >= 500 and len(FORMS) >= 10


def test_a_file_without_a_heading_row_keeps_its_first_entry(read):
    found = read(_C(['07.12.2026;1;3,50 €', '08.12.2026;2;7,50 €', '08.12.2026;3;7,50 €']))
    assert (found.body['header'], found.body['first']) == (None, 1) and found.facts['sum'] == 1850
    assert found.kinds() == {1: 'data', 2: 'data', 3: 'data'}
    assert found.lesart()['names'][:3] == ['Spalte 1', 'Spalte 2', 'Spalte 3']  # kein Zelltext als Überschrift


def test_the_amount_column_may_be_chosen_and_rows_marked(read):
    found = read(table_samples.cafe_csv())
    found.change(art='rolle', spalte=7, rolle='')
    assert 'betrag' not in found.body['roles'] and found.facts['sum'] is None
    found.change(art='rolle', spalte=7, rolle='betrag')
    assert found.body['roles']['betrag'] == 7 and found.facts['sum'] == 2250
    found.change(art='zeile', zeile=2, wert='skip')
    assert found.facts['sum'] == 1900 and found.kinds()[2] == 'skip'
    found.change(art='zeile', zeile=2, wert='')
    assert found.facts['sum'] == 2250 and found.kinds()[2] == 'data'
    with pytest.raises(reading.ReadingError):
        found.change(art='zeile', zeile=99, wert='skip')


# ---------------------------------------------------------------- Lesart: Form, Sicherheit, Schicht


def test_a_reading_has_one_id_and_a_checked_form(read):
    found = read(table_samples.cafe_csv())
    body = json.loads(json.dumps(found.body))
    assert reading.reading_id(body) == reading.reading_id(json.loads(reading.canonical(body)))
    for broken in (
        {**body, 'mehr': 1},
        {**body, 'v': 3},
        {**body, 'roles': {**body['roles'], 'betrag': 3}},  # Spalte 3 wird nicht gelesen
        {**body, 'lines': {**body['lines'], 'skip': ['2']}},
        {**body, 'zone': 'Mars/Olympus'},
        {**body, 'columns': [{**body['columns'][0], 'heading': 'x' * 121}, *body['columns'][1:]]},
    ):
        with pytest.raises(reading.ReadingError):
            reading.checked(broken)
    money = next(rule for rule in body['columns'] if rule['kind'] == 'money')
    for loose in (
        {**body, 'v': True},
        {**body, 'v': 1.0},
        {**body, 'roles': {**body['roles'], 'betrag': 7.0}},  # ginge als „n7.0“ ins SQL
        {**body, 'roles': {**body['roles'], 'filiale': True}},
        {**body, 'columns': [dict(rule, scale=2.0) if rule is money else rule for rule in body['columns']]},
        {**body, 'cells': [{'line': 2, 'col': True, 'notation': 'de'}]},
        {**body, 'columns': [{**body['columns'][0], 'heading': '\ud800'}, *body['columns'][1:]]},
    ):
        with pytest.raises(reading.ReadingError):
            reading.checked(loose)
    big = {**body, 'checks': {**body['checks'], 'labels': [{'col': 1, 'text': 'ä' * 120}] * 20}}
    big['lines'] = {kind: list(range(1, 201)) for kind in reading.EXCEPTIONS}
    with pytest.raises(reading.ReadingError):
        reading.checked(big)  # mehr als 8 KiB: abgelehnt, nicht still gekürzt
    with pytest.raises(reading.ReadingError):
        reading.fits({**body, 'columns': [*body['columns'], {**body['columns'][0], 'col': 8}]}, found.meta)


def test_texts_from_the_file_never_become_sql(read):
    data = table_samples._csv([
        'Filiale;Datum;Bon;Betrag',
        '"Mitte\';DROP TABLE rows;--";07.12.2026;1;3,50 €',  # ein Feld in Anführungszeichen
        '"x"" OR 1=1";07.12.2026;2;2,50 €',
        "Ges'amt;;;6,00 €",
    ])  # fmt: skip
    found = read(data)
    body = json.loads(json.dumps(found.body))
    body['checks']['words'] = ["ges amt"]  # „Ges'amt“ als Wörter; Texte der Datei gehen nur als Parameter ins SQL
    found.use(body)
    assert found.facts['checks'][0]['status'] == 'ok' and found.facts['sum'] == 600
    assert found.connection.execute('SELECT count(*) FROM rows').fetchone() == (4,)


def test_layers_are_kept_per_reading_and_the_oldest_unused_goes(read):
    found = read(table_samples.cafe_csv())
    first = found.n
    numbers = [first]
    for line in (2, 3, 4, 5):
        found.change(art='zeile', zeile=line, wert='skip')
        numbers.append(found.n)
    assert len(set(numbers)) == 5
    held = [n for (n,) in found.connection.execute('SELECT n FROM layers ORDER BY n')]
    assert len(held) == reading.MAX_LAYERS and first not in held
    tables = {name for (name,) in found.connection.execute("SELECT name FROM sqlite_master WHERE name LIKE 'l%'")}
    assert f'l{first}' not in tables and 'layers' in tables
    # Der Vorschlag wird neu gebaut, unter einer neuen Nummer: l<n> heißt nie eine andere Lesart.
    again = found.use(reading.complete(found.connection, found.meta, PLAN)[0])
    assert again.n > max(numbers) and again.facts['sum'] == 2250


def test_a_failed_build_leaves_the_other_layers_whole(read):
    found = read(table_samples.cafe_csv())
    first, first_body = found.n, found.body
    for line in (2, 3, 4):
        found.change(art='zeile', zeile=line, wert='skip')
    body = reading.change(found.connection, found.meta, reading.checked_plan(PLAN), found.body,
                          {'art': 'zeile', 'zeile': 5, 'wert': 'skip'})  # fmt: skip

    def stop():
        raise prepare.TableError('stop', 503)

    with pytest.raises(prepare.TableError):
        reading.build(found.connection, found.meta, body, 99, stop)
    found.connection.rollback()
    assert reading.stored_layer(found.connection, reading.reading_id(first_body))[0] == first
    assert reading.rows(found.connection, first_body, first, 'r.pos <= 3', ())  # die verdrängte Schicht ist noch da
    # Fehlt die Tabelle einer Schicht doch einmal, gilt sie als nicht gebaut und entsteht neu.
    found.connection.execute(f'DROP TABLE l{first}')
    found.connection.commit()
    assert reading.stored_layer(found.connection, reading.reading_id(first_body)) is None
    assert found.use(first_body).facts['sum'] == 2250


def test_rows_say_their_kind_and_reason(read):
    found = read(table_samples.cents_csv())
    rows = reading.rows(found.connection, found.body, found.n, 'r.pos >= ?', (1,), None)
    assert [row['kind'] for row in rows] == ['header', 'data', 'data', 'open']
    assert rows[-1]['why'] == 'cents' and rows[-1]['values'][3][4] == reading.CENTS
    assert rows[1]['values'][3][0] == 350 and rows[1]['values'][1][1] == '2026-12-07'


# ---------------------------------------------------------------- Gemerkte Fassungen (T10, Grenzen, Löschen)


def _table(world, owner='alice', data=None):  # noqa: F811
    project = world.project(owner, 'Café')
    upload = world.file(owner, project, 'cafe.csv', data or table_samples.cafe_csv())
    row = store.open_table(owner, project, world.uploads, upload, 0)['table']
    access = store.described(owner, project, row)['access']
    return project, store.table(owner, project, access), access


def _write(world, *changes):  # noqa: F811
    with world.session() as db, db.begin():
        store.write(db, changes)


def test_t10_the_first_change_keeps_the_proposal_and_undo_points_back(world):  # noqa: F811
    project, table, access = _table(world)
    first = table.reading(PLAN)
    assert (first['proposal'], first['pointer'], first['number'], first['count']) == (True, '', 0, 0)
    body = table.changed(PLAN, {'art': 'zeile', 'zeile': 2, 'wert': 'skip'})
    _write(world, table.keeping(body, first['id']))
    second = table.reading(PLAN)
    assert (second['proposal'], second['number'], second['count']) == (False, 2, 2)
    assert second['facts']['sum'] == 1900 and second['id'] == reading.reading_id(body)
    versions = table.versions()
    assert [version['id'] for version in versions] == [first['id'], second['id']] and versions[1]['current']
    # Rückgängig: zurück auf genau die gespeicherte erste Fassung, dieselbe Kennung.
    _write(world, table.pointing(first['id'], second['id']))
    undone = table.reading(PLAN)
    assert (undone['id'], undone['proposal'], undone['number'], undone['facts']['sum']) == (first['id'], False, 1, 2250)
    # „Zurück zum Vorschlag von MyAI“: kein Zeiger mehr, die Fassungen bleiben.
    _write(world, table.pointing('', undone['id']))
    back = table.reading(PLAN)
    assert (back['proposal'], back['count'], back['id']) == (True, 2, first['id'])
    # Eine andere Ansicht hat inzwischen geändert: 409 statt still überschreiben.
    other = store.table('alice', project, access)
    other.reading(PLAN)
    _write(world, other.keeping(table.changed(PLAN, {'art': 'zeile', 'zeile': 3, 'wert': 'skip'}), back['id']))
    with pytest.raises(store.TableError) as moved:
        _write(world, table.keeping(table.changed(PLAN, {'art': 'zeile', 'zeile': 4, 'wert': 'skip'}), back['id']))
    assert moved.value.status == 409
    with pytest.raises(store.TableError) as stale:
        table.keeping(body, 'f' * 64)
    assert stale.value.status == 409


def test_the_layer_comes_back_the_same_after_the_prepared_file_is_gone(world):  # noqa: F811
    _, table, _ = _table(world)
    held = table.reading(PLAN)
    _write(world, table.keeping(table.changed(PLAN, {'art': 'zeile', 'zeile': 2, 'wert': 'skip'}), held['id']))
    before = table.reading(PLAN)
    rows = table.rows(1, 8)
    for path in world.folder.glob('*.sqlite'):
        path.unlink()
    store.use_uploads(world.uploads)
    after = table.reading(PLAN)
    assert (after['id'], after['facts']) == (before['id'], before['facts']) and table.rows(1, 8) == rows


def test_a_table_keeps_the_reading_followed_and_seven_others(world):  # noqa: F811
    _, table, _ = _table(world)
    seen = table.reading(PLAN)['id']
    for line in range(2, 10):
        wanted = {'art': 'zeile', 'zeile': 2 + line % 6, 'wert': 'skip' if line < 8 else 'note'}
        body = table.changed(PLAN, wanted)
        _write(world, table.keeping(body, seen))
        seen = table.reading(PLAN)['id']
    versions = table.versions()
    assert len(versions) == store.MAX_VERSIONS and versions[-1]['current'] and versions[-1]['id'] == seen


def test_limits_per_project_refuse_with_a_sentence(world, monkeypatch):  # noqa: F811
    _, table, _ = _table(world)
    held = table.reading(PLAN)
    monkeypatch.setattr(store, 'MAX_PROJECT_BYTES', 100)
    with pytest.raises(store.TableError) as big:
        _write(world, table.keeping(table.changed(PLAN, {'art': 'zeile', 'zeile': 2, 'wert': 'skip'}), held['id']))
    assert big.value.status == 413 and '1 MB' in str(big.value)
    monkeypatch.setattr(store, 'MAX_PROJECT_BYTES', 1024 * 1024)
    monkeypatch.setattr(store, 'MAX_TABLES', 0)
    with pytest.raises(store.TableError) as many:
        _write(world, table.keeping(table.changed(PLAN, {'art': 'zeile', 'zeile': 2, 'wert': 'skip'}), held['id']))
    assert many.value.status == 413
    with world.session() as db:
        assert db.query(ProjectTableReading).count() == 0 and db.query(ProjectTableChoice).count() == 0


def test_readings_go_with_their_project_and_account_but_stay_when_a_file_goes(world):  # noqa: F811
    project, table, _ = _table(world)
    held = table.reading(PLAN)
    _write(world, table.keeping(table.changed(PLAN, {'art': 'zeile', 'zeile': 2, 'wert': 'skip'}), held['id']))
    _, other, _ = _table(world, 'bob')
    other_held = other.reading(PLAN)
    _write(world, other.keeping(other.changed(PLAN, {'art': 'zeile', 'zeile': 3, 'wert': 'skip'}), other_held['id']))
    with world.session() as db:
        assert db.query(ProjectTableReading).count() == 4
    # Lead-Entscheidung (vorläufig): die Datei geht, die Lesart bleibt bis zum Löschen des Vorhabens.
    store.forget_unreachable(project_id=project)
    with world.session() as db, db.begin():
        store.forget_project(db, project)
    with world.session() as db:
        assert {row.owner for row in db.query(ProjectTableReading)} == {'bob'}
        assert {row.owner for row in db.query(ProjectTableChoice)} == {'bob'}
    store.forget_owner('bob')
    with world.session() as db:
        assert db.query(ProjectTableReading).count() == 0 and db.query(ProjectTableChoice).count() == 0


def test_readings_name_their_table_only_in_the_encrypted_profile_database(world):  # noqa: F811
    """Kein Zellinhalt in der Kerntabelle: die Lesart hält Überschriften und Kontrollwörter, nie Beträge oder Texte
    aus Datenzeilen."""
    _, table, _ = _table(world)
    held = table.reading(PLAN)
    _write(world, table.keeping(table.changed(PLAN, {'art': 'zeile', 'zeile': 2, 'wert': 'skip'}), held['id']))
    with world.session() as db:
        bodies = ' '.join(row.body for row in db.query(ProjectTableReading))
    for cell in ('Cappuccino', '3,50', 'Kasse ausgefallen', 'Mitte'):
        assert cell not in bodies
    with closing(_opener(next(world.folder.glob('*.sqlite')), read_only=True)) as connection:
        assert connection.execute('SELECT count(*) FROM layers').fetchone()[0] >= 1


_STOP = r'''
import json, os, signal, sys
sys.path[:0] = json.loads(sys.argv[4])
from test_tables import _opener
from myai.tables import reading, store
from pathlib import Path

connection = _opener(Path(sys.argv[1]))
connection.execute('BEGIN IMMEDIATE')
calls = [0]


def check():
    calls[0] += 1
    if calls[0] >= int(sys.argv[3]):
        os.kill(os.getpid(), signal.SIGKILL)  # wie ein beendeter Prozess mitten im Bau


reading.build(connection, store._meta(connection), json.loads(sys.argv[2]), 5, check)
'''


def _stop_build(world, tmp_path, table, line=5, when='1'):  # noqa: F811
    import subprocess
    import sys

    body, _ = table.proposal(PLAN)
    changed = json.loads(json.dumps(body))
    changed['lines']['skip'] = [line]
    target = next(world.folder.glob('*.sqlite'))
    script = tmp_path / 'stop.py'
    script.write_text(_STOP)
    paths = [str(Path(__file__).parent), str(Path(__file__).parents[1])]
    stopped = subprocess.run(
        [sys.executable, str(script), str(target), json.dumps(changed), when, json.dumps(paths)], capture_output=True
    )
    assert stopped.returncode == -9 and prepare.journal(target).exists()
    return target


def test_a_layer_build_stopped_by_a_killed_process_is_rolled_back(world, tmp_path):  # noqa: F811
    rows = [f'{1 + i % 28:02d}.12.2026;{i // 2};{i % 97},{i % 100:02d} €;{i * 7 % 1000}' for i in range(60_000)]
    _, table, _ = _table(world, data=table_samples._csv(['Datum;Bon;Betrag;Wert', *rows]))
    before = table.reading(PLAN)['facts']['sum']
    target = _stop_build(world, tmp_path, table)
    with pytest.raises(Exception):
        with closing(_opener(target, read_only=True)) as connection:
            store._meta(connection)  # nur lesend ginge es nicht: der Bau muss erst zurückgerollt werden
    again = store.table(*table._scope[:3], table.access)
    assert again.reading(PLAN)['facts']['sum'] == before and len(again.rows(1, 5)) == 5
    assert not prepare.journal(target).exists() and again.versions() == []
    held = again.reading(PLAN)
    _write(world, again.keeping(again.changed(PLAN, {'art': 'zeile', 'zeile': 5, 'wert': 'skip'}), held['id']))
    assert again.reading(PLAN)['facts']['kinds']['skip'] == 1


def test_a_small_table_goes_on_after_a_killed_build_and_tidy_keeps_it(world, tmp_path):  # noqa: F811
    _, table, _ = _table(world)
    table.reading(PLAN)
    target = _stop_build(world, tmp_path, table, line=3)  # klein: das Journal wurde nie zu Ende geschrieben
    again = store.table(*table._scope[:3], table.access)
    held = again.reading(PLAN)
    assert again.preview(again.changed(PLAN, {'art': 'zeile', 'zeile': 6, 'wert': 'skip'}))['facts']['sum'] == 1750
    assert not prepare.journal(target).exists() and held['facts']['sum'] == 2250
    prepare.journal(target).write_bytes(b'\0' * 512)  # ein solches Journal räumt auch ``tidy`` ab
    assert store.tidy() == 0 and target.exists() and not prepare.journal(target).exists()


def test_readers_at_the_same_time_after_a_killed_build_all_get_their_answer(world, tmp_path):  # noqa: F811
    import threading

    rows = [f'{1 + i % 28:02d}.12.2026;{i // 2};{i % 97},{i % 100:02d} €;{i * 7 % 1000}' for i in range(20_000)]
    _, table, _ = _table(world, data=table_samples._csv(['Datum;Bon;Betrag;Wert', *rows]))
    _stop_build(world, tmp_path, table, when='2')
    answers = []

    def read_it():
        try:
            answers.append(store.table(*table._scope[:3], table.access).reading(PLAN)['facts']['sum'])
        except store.TableError as error:
            answers.append(error.status)

    readers = [threading.Thread(target=read_it) for _ in range(3)]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join(60)
    assert len(set(answers)) == 1 and len(answers) == 3 and answers[0] not in (409, 429, 503)


def test_a_read_between_the_check_and_a_journal_gets_its_answer(world, tmp_path, monkeypatch):  # noqa: F811
    """A write that ends between the look for the file and the read: SQLite sees its journal and rolls back, never an error."""
    rows = [f'{1 + i % 28:02d}.12.2026;{i // 2};{i % 97},{i % 100:02d} €;{i * 7 % 1000}' for i in range(20_000)]
    _, table, _ = _table(world, data=table_samples._csv(['Datum;Bon;Betrag;Wert', *rows]))
    _stop_build(world, tmp_path, table, when='2')
    monkeypatch.setattr(store, '_usable', lambda row: True)
    with table._connect() as connection:
        assert store._meta(connection)['width'] == '4'
        with pytest.raises(Exception, match='readonly'):
            connection.execute('DELETE FROM meta')


def test_tidy_rolls_back_or_removes_journals(world):  # noqa: F811
    _, table, _ = _table(world)
    table.reading(PLAN)
    target = next(world.folder.glob('*.sqlite'))
    orphan = world.folder / ('0' * 32 + store.SUFFIX + '-journal')
    orphan.write_bytes(b'x' * 512)
    store.tidy()
    assert not orphan.exists() and target.exists() and table.reading(PLAN)['facts']['sum'] == 2250
    # Ein neu aufbereiteter Stand übernimmt nie das Journal der alten Datei.
    prepare.journal(target).write_bytes(b'y' * 512)
    target.unlink()
    store.use_uploads(world.uploads)
    assert table.reading(PLAN)['facts']['sum'] == 2250 and not prepare.journal(target).exists()


def test_reading_a_layer_renews_its_time_of_use(world, monkeypatch):  # noqa: F811
    _, table, _ = _table(world)
    held = table.reading(PLAN)
    target = next(world.folder.glob('*.sqlite'))

    def used():
        with closing(_opener(target, read_only=True)) as connection:
            return connection.execute('SELECT used_at FROM layers WHERE reading = ?', (held['id'],)).fetchone()[0]

    first = used()
    monkeypatch.setattr(store, '_micros', lambda: first + store.TOUCH_MICROS + 1)
    table.reading(PLAN)
    assert used() == first + store.TOUCH_MICROS + 1


def test_a_stored_reading_counts_only_with_its_own_id(world):  # noqa: F811
    _, table, _ = _table(world)
    held = table.reading(PLAN)
    body = table.changed(PLAN, {'art': 'zeile', 'zeile': 2, 'wert': 'skip'})
    _write(world, table.keeping(body, held['id']))
    assert table.reading(PLAN)['facts']['sum'] == 1900
    with world.session() as db, db.begin():
        found = db.get(ProjectTableReading, ('alice', table._row.project_id, reading.reading_id(body)))
        found.body = found.body.replace('"skip":[2]', '"skip":[3]')  # verändert: die Kennung passt nicht mehr
    assert table.reading(PLAN)['proposal'] is True and table.body_of(reading.reading_id(body)) is None


@pytest.mark.parametrize('next_step', ['change', 'proposal'])
@pytest.mark.parametrize('damage', ['later', 'wider'])
def test_an_unusable_stored_reading_is_said_and_may_be_replaced(world, damage, next_step):  # noqa: F811
    _, table, _ = _table(world)
    held = table.reading(PLAN)
    body = table.changed(PLAN, {'art': 'zeile', 'zeile': 2, 'wert': 'skip'})
    _write(world, table.keeping(body, held['id']))
    with world.session() as db, db.begin():
        found = db.get(ProjectTableReading, ('alice', table._row.project_id, reading.reading_id(body)))
        if damage == 'later':
            found.body = found.body.replace('"v":2', '"v":3')  # wie von einer späteren MyAI
        else:  # gültige Form und Kennung, aber eine Spalte 40 in einer Tabelle mit 7 Spalten
            wide = json.loads(found.body)
            wide['columns'].append({'col': 40, 'heading': '', 'kind': 'text', 'by': 'person'})
            identity = reading.reading_id(reading.checked(wide))
            found.id, found.body = identity, reading.canonical(wide)
            choice = db.get(ProjectTableChoice, ('alice', table._row.project_id, found.revision, found.sheet_key))
            choice.current = identity
    shown = table.reading(PLAN)
    assert (shown['proposal'], shown['unusable'], shown['pointer'], shown['count']) == (True, True, '', 1)
    if next_step == 'change':
        _write(world, table.keeping(table.changed(PLAN, {'art': 'zeile', 'zeile': 6, 'wert': 'skip'}), shown['id']))
        assert table.reading(PLAN)['facts']['sum'] == 1750
    else:
        _write(world, table.pointing('', shown['id']))  # „Zurück zum Vorschlag“
    assert table.reading(PLAN)['unusable'] is False


def test_a_version_that_does_not_fit_is_never_followed(world):  # noqa: F811
    # S1: eine gespeicherte Fassung mit Spalte 40 in einer Tabelle mit 7 Spalten wird nie Ziel, weder über
    # „Fassung wählen“ (``pointing``) noch beim Schreiben (``write``).
    _, table, _ = _table(world)
    held = table.reading(PLAN)
    wide = json.loads(reading.canonical(held['body']))
    wide['columns'].append({'col': 40, 'heading': '', 'kind': 'text', 'by': 'person'})
    identity = reading.reading_id(reading.checked(wide))
    row = table._row
    with world.session() as db, db.begin():
        db.add(ProjectTableReading(owner='alice', project_id=row.project_id, id=identity, revision=row.revision,
                                   sheet_key=row.sheet_key, body=reading.canonical(wide), at=1))  # fmt: skip
    with pytest.raises(store.TableError) as refused:
        table.pointing(identity, held['id'])
    assert refused.value.status == 422
    with pytest.raises(store.TableError) as refused:
        _write(world, store._Write(row, '', [], identity, 7))
    assert refused.value.status == 422
    assert table.reading(PLAN)['proposal'] is True


def test_the_project_limit_counts_bytes(world, monkeypatch):  # noqa: F811
    _, table, _ = _table(world)
    held = table.reading(PLAN)
    body = table.changed(PLAN, {'art': 'zeile', 'zeile': 2, 'wert': 'skip'})
    size = len(reading.canonical(held['body']).encode()) + len(reading.canonical(body).encode())
    monkeypatch.setattr(store, 'MAX_PROJECT_BYTES', size)
    _write(world, table.keeping(body, held['id']))  # genau an der Grenze: gespeichert
    seen = table.reading(PLAN)['id']
    monkeypatch.setattr(store, 'MAX_PROJECT_BYTES', size + 1)
    with pytest.raises(store.TableError) as big:
        _write(world, table.keeping(table.changed(PLAN, {'art': 'zeile', 'zeile': 3, 'wert': 'skip'}), seen))
    assert big.value.status == 413


def test_readings_without_a_file_make_room_first_and_say_so(world, monkeypatch):  # noqa: F811
    project = world.project('alice', 'Café')
    tables = []
    for number in range(3):
        upload = world.file('alice', project, f'kasse-{number}.csv', table_samples.cafe_csv({'A': 100 * number}))
        row = store.open_table('alice', project, world.uploads, upload, 0)['table']
        table = store.table('alice', project, store.described('alice', project, row)['access'])
        held = table.reading(PLAN)
        _write(world, table.keeping(table.changed(PLAN, {'art': 'zeile', 'zeile': 2, 'wert': 'skip'}), held['id']))
        tables.append((upload, table))
    # Die erste Datei wird entfernt: ihre Lesart bleibt, zählt aber nicht mehr gegen die Grenze.
    with world.session() as db, db.begin():
        db.query(store.ProjectSource).filter_by(reference=tables[0][0]).delete()
    store.forget_unreachable(project_id=project)
    monkeypatch.setattr(store, 'MAX_TABLES', 2)
    _, last = tables[2]
    seen = last.reading(PLAN)['id']
    change = last.keeping(last.changed(PLAN, {'art': 'zeile', 'zeile': 3, 'wert': 'skip'}), seen)
    assert change.dropped == ['kasse-0.csv']  # vorher bekannt, für die Meldung
    _write(world, change)
    with world.session() as db:
        assert {row.name for row in db.query(ProjectTableChoice)} == {'kasse-1.csv', 'kasse-2.csv'}
    # Nie still eine Lesart mit Datei: dann wird nichts gespeichert.
    monkeypatch.setattr(store, 'MAX_TABLES', 1)
    seen = last.reading(PLAN)['id']
    with pytest.raises(store.TableError) as many:
        last.keeping(last.changed(PLAN, {'art': 'zeile', 'zeile': 4, 'wert': 'skip'}), seen)
    assert many.value.status == 413


def test_clearing_all_files_keeps_how_they_were_read(world):  # noqa: F811
    project, table, _ = _table(world)
    held = table.reading(PLAN)
    _write(world, table.keeping(table.changed(PLAN, {'art': 'zeile', 'zeile': 2, 'wert': 'skip'}), held['id']))
    with world.session() as db, db.begin():
        db.query(store.ProjectSource).filter_by(project_id=project).delete()
    store.forget_unreachable(owner='alice')  # was „Alle Dateien löschen“ nach dem Entfernen der Dateien tut
    # Die Lesart bleibt, bis das Vorhaben gelöscht wird (auch nach „Alle Dateien löschen“).
    with world.session() as db:
        assert db.query(ProjectTableReading).count() == 2 and db.query(ProjectTableChoice).count() == 1
