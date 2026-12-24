"""Paket 14b: die Zusammenfassung einer Spalte über alle Buchungen (``myai.tables.summary``), nach den Regeln von
MyDL Studio „Daten & Ergebnisse“. Nur erfundene Daten.

Der Befehl ``spalte`` und seine deutsche Anzeige stehen in ``test_package_beispiel.py``."""

from fractions import Fraction
from time import perf_counter

import pytest
from test_table_query import big  # noqa: F401
from test_table_reading import META, Read, read  # noqa: F401

from myai.tables import summary
from myai.tables.befehle import deutung
from myai.tables.prepare import TableError
from tools import table_samples

PLAN = deutung.plan()


def _summary(found, col):
    return summary.column(found.connection, found.body, found.n, col)


def test_money_counts_only_bookings_exactly_in_cents(read):
    found = read(table_samples.cafe_csv())
    betrag = _summary(found, 7)
    # Kontrollzeile (22,50 €) und die Zeile ohne Betrag zählen nie mit.
    assert betrag['art'] == 'zahl' and betrag['kind'] == 'money' and betrag['stellen'] == 2
    assert (betrag['zeilen'], betrag['gueltig'], betrag['leer'], betrag['unlesbar']) == (5, 5, 0, 0)
    assert (betrag['summe'], betrag['kleinster'], betrag['groesster'], betrag['median']) == (2250, 250, 750, [400, 1])
    # Fünf Werte: 5 Fächer zu je 1 €, links geschlossen, das letzte auch rechts.
    assert betrag['histogramm'] == {
        'grenzen': ['2', '3', '4', '5', '6', '7', '8'], 'anzahl': [1, 1, 1, 1, 0, 1], 'ganz': False,
    }  # fmt: skip


def test_dates_times_and_categories_of_the_cafe(read):
    found = read(table_samples.cafe_csv())
    datum = _summary(found, 2)
    assert datum['art'] == 'zeit' and (datum['von'], datum['bis']) == ('2026-12-07', '2026-12-08')
    assert datum['wochentage'] == [3, 2, 0, 0, 0, 0, 0] and datum['stunden'] is None
    zeit = _summary(found, 4)
    assert (zeit['von'], zeit['bis'], zeit['wochentage']) == (540, 720, None)
    assert [count for count in zeit['stunden'] if count] == [2, 1, 1, 1] and zeit['stunden'][9] == 2
    bon = _summary(found, 5)
    assert bon['art'] == 'kategorie' and bon['verschieden'] == 4
    assert [(item['text'], item['anzahl']) for item in bon['werte']] == [('A', 2), ('B', 1), ('C', 1), ('D', 1)]
    assert bon['weitere'] == {'werte': 0, 'anzahl': 0}
    # Gleich oft: nach dem Text, Umlaute bei ihrem Grundbuchstaben.
    artikel = _summary(found, 6)
    assert [item['text'] for item in artikel['werte']] == [
        'Cappuccino', 'Croissant', 'Frühstück klein', 'Mittagstisch', 'Quiche'
    ]  # fmt: skip


def test_many_different_texts_are_only_counted_and_many_categories_end_in_weitere(read):
    lines = ['Name;Gruppe;Betrag']
    for index in range(60):
        # 100 bis 149 €: zwei Beträge zusammen sind nie ein einzelner, also keine Frage nach Summen.
        lines.append(f'Person {index};Gruppe {index % 25:02d};{100 + (index * 7) % 50},00 €')
    lines.append(';;1,00 €')
    found = read(('\n'.join(lines) + '\n').encode())
    name = _summary(found, 1)
    assert (name['art'], name['gueltig'], name['leer'], name['verschieden']) == ('text', 60, 1, 60)
    gruppe = _summary(found, 2)
    assert gruppe['art'] == 'kategorie' and gruppe['verschieden'] == 25 and len(gruppe['werte']) == 20
    assert gruppe['werte'][0] == {'text': 'Gruppe 00', 'anzahl': 3}  # 00 bis 09 je dreimal, dann alphabetisch
    assert gruppe['weitere'] == {'werte': 5, 'anzahl': 10} and sum(i['anzahl'] for i in gruppe['werte']) == 50


def test_an_even_count_has_the_middle_of_the_two_middle_values_and_whole_numbers_one_bin_each(read):
    found = read(table_samples.amounts_csv(['3', '4', '4', '9'], heading='Menge'))
    menge = next(rule for rule in found.body['columns'] if rule['kind'] == 'number')
    col = _summary(found, menge['col'])
    assert col['median'] == [4, 1] and col['summe'] == 20 and col['stellen'] == 0
    assert col['histogramm']['grenzen'] == [str(value) for value in range(3, 11)]
    assert col['histogramm']['anzahl'] == [1, 2, 0, 0, 0, 0, 1]
    found = read(table_samples.amounts_csv(['1,5', '2', '2,5', '3'], heading='Menge'))
    menge = next(rule for rule in found.body['columns'] if rule['kind'] == 'number')
    col = _summary(found, menge['col'])
    assert col['stellen'] == 1 and Fraction(*col['median']) == Fraction(45, 2)  # 2,25 in Zehnteln


@pytest.mark.parametrize(
    ('low', 'high', 'count', 'whole', 'expected'),
    [
        (Fraction(0), Fraction(20), 100, True, list(range(0, 22))),  # kurze Spanne ganzer Zahlen: je Zahl ein Fach
        (Fraction(0), Fraction(100), 100, True, list(range(0, 101, 10)) + [110]),  # 8 Fächer → Breite 12,5 → 20
        (Fraction(1, 2), Fraction(3), 4, False, [Fraction(1, 2) * i for i in range(1, 8)]),
    ],
)
def test_histogram_bounds_are_round_and_cover_every_value(low, high, count, whole, expected):
    found = summary.bounds(low, high, count, whole)
    if whole and high - low > 20:
        step = found[1] - found[0]
        assert step in (10, 20, 25, 50) and found[0] <= low < found[1] and found[-2] <= high <= found[-1]
        assert 5 <= len(found) - 1 <= 20
    else:
        assert found == expected


def test_unclear_columns_wait_for_their_answer_and_wrong_columns_are_refused(read):
    found = read(table_samples.amounts_csv(['1.234', '2.500', '12.000']))
    menge = next(rule for rule in found.body['columns'] if rule['kind'] == 'number')
    with pytest.raises(TableError) as refused:
        _summary(found, menge['col'])
    assert refused.value.status == 409 and 'noch nicht eindeutig' in str(refused.value)
    found.change(art='schreibweise', spalte=menge['col'], wert='de')
    assert _summary(found, menge['col'])['summe'] == 15734
    for wrong in (0, 99, True, '2'):
        with pytest.raises(TableError) as refused:
            _summary(found, wrong)
        assert refused.value.status == 400
    utc = read(table_samples.utc_csv())
    with pytest.raises(TableError) as refused:
        _summary(utc, 1)
    assert refused.value.status == 409 and 'Ortszeit' in str(refused.value)
    utc.change(art='zone', wert='Europe/Berlin')
    zeitpunkt = _summary(utc, 1)
    assert (zeitpunkt['von'], zeitpunkt['bis']) == ('2026-03-31', '2026-04-01') and sum(zeitpunkt['stunden']) == 3


def test_200000_rows_are_summed_at_once(big):  # noqa: F811
    connection, body, n = big
    for col in (1, 2, 3, 4, 5):
        start = perf_counter()
        found = summary.column(connection, body, n, col)
        took = perf_counter() - start
        assert found['gueltig'] == 200_000 and took < 1.0, (col, took)
    betrag = summary.column(connection, body, n, 5)
    assert betrag['groesster'] == 777_777 and sum(betrag['histogramm']['anzahl']) == 200_000
    artikel = summary.column(connection, body, n, 4)
    assert artikel['art'] == 'kategorie' and artikel['weitere'] == {'werte': 0, 'anzahl': 0}
