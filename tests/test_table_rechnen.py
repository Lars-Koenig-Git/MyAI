"""Paket 14c (Schritt 1): Rechnen im Kern. Filter, Übersicht und Gruppen einer Auswahl (``myai.tables.query``) und
die neun Rechenarten (``myai.tables.rechnen``); Prüffälle C1–C4 und R1–R9 aus ``.work/plan-14c.md``. Nur erfundene
Daten. Die Befehle des Pakets stehen in ``test_package_beispiel.py``."""

from contextlib import closing
from datetime import date, timedelta
from fractions import Fraction
from time import perf_counter

import pytest
from test_table_reading import META, read  # noqa: F401
from test_tables import _opener

from myai.tables import prepare, query, reading, rechnen, source, store
from myai.tables.befehle import deutung
from myai.tables.prepare import TableError
from tools import table_samples

VOR_12 = {'col': 4, 'teil': 'minute', 'op': 'bereich', 'bis': 720}
NACH_WOCHENTAG = [{'col': 2, 'teil': 'wochentag'}]

PLAN = deutung.plan()


def _auswahl(*filters, gruppen=None, zeilen=('data',)):
    found = {'v': 1, 'zeilen': list(zeilen)}
    if filters:
        found['filter'] = list(filters)
    if gruppen:
        found['gruppen'] = gruppen
    return found


def _overview(found, auswahl):
    return query.overview(found.connection, found.body, found.n, auswahl)


def _groups(found, auswahl, nach='schluessel'):
    return query.groups(found.connection, found.body, found.n, auswahl, nach)


# ---------------------------------------------------------------- Form der Auswahl mit Filtern und Gruppen


def test_filters_and_groups_have_one_canonical_form_and_refuse_the_rest():
    plain = {'v': 1, 'zeilen': ['data']}
    assert query.checked({'v': 1, 'filter': [], 'gruppen': []}) == plain  # ohne Filter dieselbe Kennung wie 14b
    assert query.auswahl_id({'v': 1, 'filter': []}) == query.auswahl_id(plain)
    mixed = {'v': 1, 'filter': [
        {'col': 4, 'teil': 'minute', 'op': 'bereich', 'bis': 720},
        {'col': 2, 'teil': 'wochentag', 'op': 'eins', 'zahlen': [5, 1, 3]},
        {'col': 1, 'teil': 'text', 'op': 'eins', 'texte': ['Nord', 'Mitte']},
    ], 'gruppen': [{'col': 2, 'teil': 'wochentag'}, {'col': 1, 'teil': 'text'}]}  # fmt: skip
    canonical = query.checked(mixed)
    assert [(item['col'], item['teil']) for item in canonical['filter']] == [(1, 'text'), (2, 'wochentag'),
                                                                               (4, 'minute')]  # fmt: skip
    assert canonical['filter'][0]['texte'] == ['Mitte', 'Nord'] and canonical['filter'][1]['zahlen'] == [1, 3, 5]
    assert canonical['gruppen'] == mixed['gruppen']  # Reihenfolge der Gruppen bleibt: Stufe 1, Stufe 2
    assert query.auswahl_id(mixed) == query.auswahl_id({**mixed, 'filter': mixed['filter'][::-1]})
    for wrong in (
        {'v': 1, 'filter': {}},
        {'v': 1, 'filter': [{'col': 4, 'teil': 'minute', 'op': 'bereich'}]},  # keine Grenze
        {'v': 1, 'filter': [{'col': 4, 'teil': 'minute', 'op': 'bereich', 'von': 720, 'bis': 720}]},  # leer
        {'v': 1, 'filter': [{'col': 4, 'teil': 'minute', 'op': 'bereich', 'bis': 1441}]},
        {'v': 1, 'filter': [{'col': 4, 'teil': 'minute', 'op': 'eins', 'zahlen': [1]}]},  # Operation passt nicht
        {'v': 1, 'filter': [{'col': 2, 'teil': 'wochentag', 'op': 'eins', 'zahlen': [8]}]},
        {'v': 1, 'filter': [{'col': 2, 'teil': 'wochentag', 'op': 'eins', 'zahlen': [1, 1]}]},
        {'v': 1, 'filter': [{'col': 2, 'teil': 'tag', 'op': 'bereich', 'tag_von': '2026-02-30'}]},
        {'v': 1, 'filter': [{'col': 1, 'teil': 'text', 'op': 'eins', 'texte': [' Mitte']}]},  # Rand
        {'v': 1, 'filter': [{'col': 1, 'teil': 'text', 'op': 'eins', 'texte': ['x'] * 2}]},
        {'v': 1, 'filter': [{'col': 1, 'teil': 'text', 'op': 'enthaelt', 'text': 'x' * 81}]},
        {'v': 1, 'filter': [{'col': 1, 'teil': 'text', 'op': 'eins', 'texte': ['a'], 'zahlen': [1]}]},
        {'v': 1, 'filter': [{'col': True, 'teil': 'text', 'op': 'leer'}]},
        {'v': 1, 'filter': [{'col': 1, 'teil': 'text', 'op': 'leer'}, {'col': 1, 'teil': 'text', 'op': 'gefuellt'}]},
        {'v': 1, 'filter': [{'col': 1, 'teil': 'text', 'op': 'leer'}] * 13},
        {'v': 1, 'gruppen': [{'col': 2, 'teil': 'jahr'}]},
        {'v': 1, 'gruppen': [{'col': 2, 'teil': 'monat'}] * 2},
        {'v': 1, 'gruppen': [{'col': c, 'teil': 'text'} for c in (1, 3, 5)]},
    ):  # fmt: skip
        with pytest.raises(TableError) as refused:
            query.checked(wrong)
        assert refused.value.status == 400, wrong


def test_filters_must_fit_the_column_and_wait_for_unclear_values(read):
    found = read(table_samples.cafe_csv())
    for wrong in (
        {'col': 7, 'teil': 'minute', 'op': 'bereich', 'bis': 720},  # ein Betrag hat keine Uhrzeit
        {'col': 1, 'teil': 'wert', 'op': 'bereich', 'von': 1},  # Filiale ist Text
        {'col': 99, 'teil': 'text', 'op': 'leer'},
    ):
        with pytest.raises(TableError) as refused:
            _overview(found, _auswahl(wrong))
        assert refused.value.status == 400, wrong
    with pytest.raises(TableError) as refused:
        _groups(found, _auswahl())  # Gruppen ohne Gruppierung
    assert refused.value.status == 400
    unclear = read(table_samples.amounts_csv(['1.234', '2.500', '7.000']))
    with pytest.raises(TableError) as refused:
        _overview(unclear, _auswahl({'col': 2, 'teil': 'wert', 'op': 'bereich', 'von': 1}))
    assert refused.value.status == 409 and str(refused.value) == query._UNCLEAR


# ---------------------------------------------------------------- C1–C4: das Café


def test_c1_before_noon_counts_sums_receipts_and_leaves_wednesday_missing(read):
    found = read(table_samples.cafe_csv())
    total = _overview(found, _auswahl(VOR_12))
    assert (total['buchungen'], total['summe'], total['bons']) == (4, 1750, 3)  # Bon D (12:00) nicht dabei
    assert total['zeilen'] == 5 and total['ohne_wert'] == [0] and total['tage'] == 2
    assert total['abdeckung']['luecken'] == ['2026-12-09'] and total['abdeckung']['offen'] == 0
    groups = _groups(found, _auswahl(VOR_12, gruppen=NACH_WOCHENTAG))
    assert [(g['schluessel'], g['buchungen'], g['summe'], g['bons']) for g in groups['gruppen']] == [
        ([1], 3, 1000, 2),
        ([2], 1, 750, 1),
    ]  # Mittwoch fehlt als Gruppe, statt 0 zu sein
    assert groups['weitere'] == {'gruppen': 0, 'anzahl': 0}


def test_c2_without_a_time_filter_the_check_row_stays_out_of_every_sum(read):
    found = read(table_samples.cafe_csv())
    total = _overview(found, _auswahl())
    assert (total['buchungen'], total['summe'], total['bons']) == (5, 2250, 4)
    assert found.facts['checks'][0]['status'] == 'ok' and found.facts['checks'][0]['soll'] == 2250
    shown = _overview(found, _auswahl(zeilen=('check', 'data', 'note')))
    assert shown['anzahl'] == 7 and shown['summe'] == 2250  # Kontrollzeile gezeigt, nie mitgezählt


def test_c3_the_monday_bar_is_exactly_its_three_bookings(read):
    found = read(table_samples.cafe_csv())
    monday = _auswahl(VOR_12, {'col': 2, 'teil': 'wochentag', 'op': 'eins', 'zahlen': [1]})
    window = query.window(found.connection, found.body, found.n, monday, [])
    assert window['treffer'] == 3 and [row['values'][7][0] for row in window['rows']] == [350, 250, 400]
    assert sum(row['values'][7][0] for row in window['rows']) == _overview(found, monday)['summe'] == 1000
    again = _groups(found, _auswahl(VOR_12, gruppen=NACH_WOCHENTAG))
    assert again['auswahl_id'] == query.auswahl_id(_auswahl(VOR_12, gruppen=NACH_WOCHENTAG))  # zurück: dieselbe


@pytest.mark.parametrize(
    ('changed', 'total', 'status', 'morning'),
    [
        ({'C': 800}, 2300, 'ok', 1800),  # korrigiert mit passender Kontrollsumme
        ({'C': 800}, 2250, 'off', 1800),  # korrigiert, alte Kontrollsumme: der Widerspruch bleibt sichtbar
        ({}, 2300, 'off', 1750),  # falsche Kontrollsumme in der Datei
    ],
)
def test_c4_a_check_sum_that_differs_is_named_never_added(read, changed, total, status, morning):
    found = read(table_samples.cafe_csv(changed, total))
    bookings = sum(changed.get(sale[5], sale[7]) for sale in table_samples.SALES)
    whole = _overview(found, _auswahl(zeilen=('check', 'data', 'open')))
    assert whole['summe'] == bookings  # nur Buchungen, nie die Kontrollsumme
    if status == 'ok':
        assert found.facts['checks'][0]['status'] == 'ok' and found.facts['checks'][0]['soll'] == total
    else:  # weicht ab: als offene Zeile gefragt, nie in der Summe
        assert found.facts['kinds']['open'] == 1 and found.facts['asked']['first']['value'] == total
        assert whole['abdeckung']['offen'] == 1
    assert _overview(found, _auswahl(VOR_12))['summe'] == morning


def test_empty_and_unreadable_values_fall_out_of_a_range_and_are_counted(read):
    data = ('Datum;Zeit;Bon;Betrag\r\n07.12.2026;09:00;1;1,00 €\r\n07.12.2026;;2;2,00 €\r\n'
            '07.12.2026;kaputt;3;3,00 €\r\n07.12.2026;13:00;4;4,00 €\r\n').encode()  # fmt: skip
    found = read(data)
    total = _overview(found, _auswahl({'col': 2, 'teil': 'minute', 'op': 'bereich', 'bis': 720}))
    assert (total['buchungen'], total['summe'], total['ohne_wert']) == (1, 100, [2])
    empty = _overview(found, _auswahl({'col': 2, 'teil': 'minute', 'op': 'leer'}))
    assert empty['summe'] == 200


def test_text_filters_compare_exactly_or_contain_without_case(read):
    found = read(table_samples.cafe_csv())
    assert _overview(found, _auswahl({'col': 6, 'teil': 'text', 'op': 'eins', 'texte': ['Quiche']}))['summe'] == 400
    assert _overview(found, _auswahl({'col': 6, 'teil': 'text', 'op': 'eins', 'texte': ['quiche']}))['anzahl'] == 0
    contains = _overview(found, _auswahl({'col': 6, 'teil': 'text', 'op': 'enthaelt', 'text': 'FRÜH'}))
    assert contains['summe'] == 750
    groups = _groups(found, _auswahl(gruppen=[{'col': 6, 'teil': 'text'}]), nach='summe')
    assert [g['schluessel'][0] for g in groups['gruppen']][:2] == ['Frühstück klein', 'Mittagstisch']


def test_a_contains_filter_may_name_several_words_any_of_them_counts_and_text_xor_texte(read):
    found = read(table_samples.cafe_csv())
    one = lambda text: _overview(found, _auswahl({'col': 6, 'teil': 'text', 'op': 'enthaelt', 'text': text}))  # noqa: E731
    several = _overview(found, _auswahl({'col': 6, 'teil': 'text', 'op': 'enthaelt', 'texte': ['FRÜH', 'mittag']}))
    assert one('FRÜH')['anzahl'] > 0 and one('mittag')['anzahl'] > 0
    assert several['anzahl'] == one('FRÜH')['anzahl'] + one('mittag')['anzahl']  # oder, nicht und; keine Zeile doppelt
    assert several['summe'] == one('FRÜH')['summe'] + one('mittag')['summe']
    canonical = query.checked(_auswahl({'col': 6, 'teil': 'text', 'op': 'enthaelt', 'texte': ['mittag', 'Früh']}))
    assert canonical['filter'][0]['texte'] == [
        'Früh',
        'mittag',
    ]  # in fester Reihenfolge, damit gleiche Wörter gleich heißen
    for wrong in (
        {'text': 'a', 'texte': ['b']},  # genau eines von beiden
        {},
        {'texte': []},
        {'texte': ['a', 'A']},  # dasselbe Wort
        {'texte': ['x'] * 2},
        {'texte': [f'wort{n}' for n in range(51)]},
        {'texte': ['x' * 81]},
        {'texte': [' ']},
        {'texte': [' Früh']},  # der Rand gehört nicht dazu (wie bei „eins“)
    ):
        with pytest.raises(TableError) as refused:
            query.checked({'v': 1, 'filter': [{'col': 6, 'teil': 'text', 'op': 'enthaelt', **wrong}]})
        assert refused.value.status == 400, wrong


def test_groups_by_month_hour_and_two_levels(read):
    found = read(table_samples.cafe_csv())
    hours = _groups(found, _auswahl(gruppen=[{'col': 4, 'teil': 'stunde'}]))
    assert [(g['schluessel'][0], g['summe']) for g in hours['gruppen']] == [(9, 600), (10, 750), (11, 400), (12, 500)]
    months = _groups(found, _auswahl(gruppen=[{'col': 2, 'teil': 'monat'}]))
    assert months['gruppen'][0]['schluessel'] == ['2026-12'] and months['gruppen'][0]['tage'] == 2
    two = _groups(found, _auswahl(gruppen=[{'col': 2, 'teil': 'wochentag'}, {'col': 4, 'teil': 'stunde'}]))
    assert [g['schluessel'] for g in two['gruppen']] == [[1, 9], [1, 11], [2, 10], [2, 12]]


# ---------------------------------------------------------------- 200.000 Buchungen: R8 und der Probe-D-Wert


@pytest.fixture(scope='module')
def kasse(tmp_path_factory):
    """200.000 Positionen einer Kasse mit zwei Filialen über 2026, Bons aus 1–3 Positionen; dazu die Sollwerte des
    Generators: Summe gesamt und Mo–Fr vor 12 Uhr in Mitte (Anzahl, Summe, Bons)."""
    lines = ['Datum;Uhrzeit;Bonnummer;Filiale;Kasse;Artikel;Betrag']
    soll = {'summe': 0, 'anzahl': 0, 'morgen': 0, 'bons': set()}
    index, bon = 0, 0
    while index < 200_000:
        day = date(2026, 1, 1) + timedelta(days=(bon // 250) % 365)
        branch = 'Mitte' if bon % 2 else 'Nord'
        minute = 360 + (bon * 37) % 840
        for _ in range(1 + bon % 3):
            if index == 200_000:
                break
            cents = 10 + (index * 7919) % 4000
            lines.append(f'{day:%d.%m.%Y};{minute // 60:02d}:{minute % 60:02d};{bon % 997};{branch};1;Artikel '
                         f'{index % 40};{cents // 100},{cents % 100:02d}')  # fmt: skip
            soll['summe'] += cents
            if day.weekday() < 5 and minute < 720 and branch == 'Mitte':
                soll['anzahl'] += 1
                soll['morgen'] += cents
                soll['bons'].add((bon % 997, day))
            index += 1
        bon += 1
    target = tmp_path_factory.mktemp('kasse') / 'kasse.sqlite'
    prepare.prepare(source.rows('csv', ('\n'.join(lines) + '\n').encode(), 0), target, _opener, meta=META)
    connection = _opener(target)
    meta = store._meta(connection)
    body, _ = reading.complete(connection, meta, PLAN)
    n, facts = reading.build(connection, meta, body, 1, lambda: None)
    connection.commit()
    with closing(connection):
        yield connection, body, n, facts, soll


def test_r8_sums_of_200000_amounts_are_exact_and_the_probe_d_question_is_fast(kasse):
    connection, body, n, facts, soll = kasse
    assert facts['keys'] is not None  # sicherer Bon-Schlüssel
    whole = query.overview(connection, body, n, _auswahl())
    assert whole['summe'] == soll['summe'] and whole['buchungen'] == 200_000
    morning = _auswahl(
        {'col': 1, 'teil': 'wochentag', 'op': 'eins', 'zahlen': [1, 2, 3, 4, 5]},
        {'col': 2, 'teil': 'minute', 'op': 'bereich', 'bis': 720},
        {'col': 4, 'teil': 'text', 'op': 'eins', 'texte': ['Mitte']},
    )
    times = []
    for _ in range(3):
        start = perf_counter()
        found = query.overview(connection, body, n, morning)
        times.append(perf_counter() - start)
    assert (found['buchungen'], found['summe'], found['bons']) == (soll['anzahl'], soll['morgen'], len(soll['bons']))
    assert sorted(times)[1] < 0.5, times
    grouped = query.groups(connection, body, n, {**morning, 'gruppen': [{'col': 1, 'teil': 'wochentag'}]})
    assert sum(g['summe'] for g in grouped['gruppen']) == soll['morgen'] and len(grouped['gruppen']) == 5
    days = query.groups(connection, body, n, _auswahl(gruppen=[{'col': 1, 'teil': 'tag'}]))
    assert len(days['gruppen']) == 365 and days['weitere']['gruppen'] == 0


def test_more_than_400_groups_are_counted_not_dropped(kasse):
    connection, body, n, _, soll = kasse
    found = query.groups(connection, body, n, _auswahl(gruppen=[{'col': 1, 'teil': 'tag'}, {'col': 4,
                                                                                            'teil': 'text'}]))  # fmt: skip
    assert len(found['gruppen']) == query.MAX_GROUPS and found['weitere']['gruppen'] == 730 - 400
    assert sum(g['anzahl'] for g in found['gruppen']) + found['weitere']['anzahl'] == 200_000


# ---------------------------------------------------------------- R1–R9: die Rechenarten


def _eur(cents):
    return rechnen.ergebnis(cents, 'EUR', 2)


def _zahl(value):
    return rechnen.ergebnis(value, '', 0)


def test_a_unit_named_by_the_column_stands_after_the_number():
    assert rechnen.text(rechnen.ergebnis(42_000, 'Besucher', 0)) == '42.000 Besucher'
    assert rechnen.text(rechnen.ergebnis(42_000, '', 0)) == '42.000'


def test_r1_a_rate_is_the_ratio_of_the_sums_never_the_mean_of_the_rates():
    klicks, einblendungen = _zahl(100 + 90), _zahl(1_000 + 9_000)
    rate = rechnen.verhaeltnis(klicks, einblendungen, prozent=True)
    assert rechnen.text(rate) == '1,9 %'
    zeilen = (Fraction(100, 1_000) + Fraction(90, 9_000)) / 2 * 100  # was nie herauskommen darf
    assert rechnen.bruch(rate) != zeilen == Fraction(11, 2)


def test_r2_percentage_points_and_percent_come_together():
    change = rechnen.veraenderung(rechnen.ergebnis(2, '%'), rechnen.ergebnis(3, '%'))
    assert rechnen.veraenderung_text(change) == '1 Prozentpunkt mehr, das sind 50 % mehr'
    down = rechnen.veraenderung(_eur(1750), _eur(1700))
    assert rechnen.veraenderung_text(down) == '0,50 € weniger (2,9 % weniger)'


def test_r4_the_same_cost_item_counts_once():
    total, names = rechnen.kosten([('Druck Flyer', _eur(40_000)), ('Anzeige', _eur(10_000)),
                                   ('Druck  flyer', _eur(40_000))])  # fmt: skip
    assert rechnen.text(total) == '500,00 €' and names == ['Druck Flyer', 'Anzeige']
    clash, _ = rechnen.kosten([('Druck', _eur(40_000)), ('Druck', _eur(30_000))])
    assert clash['wert'] is None and '„Druck“' in clash['grund']


def test_r6_a_zero_denominator_gives_a_reason_never_zero_percent():
    zero = _eur(0)
    for found in (
        rechnen.anteil(_eur(100), zero),
        rechnen.verhaeltnis(_zahl(5), _zahl(0), prozent=True),
        rechnen.mittel(_eur(100), 0),
        rechnen.veraenderung(zero, _eur(100)),
    ):
        assert found['wert'] is None and found['grund'] and '0 %' not in rechnen.text(found)
    assert rechnen.text(rechnen.mittel(_eur(1000), None, je='Tage')).startswith('Kein Wert')
    assert rechnen.text(rechnen.anteil(_eur(1000), _eur(1750))) == '57,1 %'
    assert rechnen.text(rechnen.mittel(_eur(1000), 3)) == '3,33 €'


def test_r8_small_amounts_add_up_exactly_and_numbers_from_the_chat_stay_exact():
    tenth, fifth = rechnen.zahl(0.1), rechnen.zahl('0,20')
    assert tenth + fifth == Fraction(3, 10)
    total = rechnen.summe(int((tenth + fifth) * 100), 'EUR', 2)
    assert rechnen.text(total) == '0,30 €'
    assert rechnen.zahl('1.234,5') == Fraction(24_69, 2) and rechnen.zahl('x') is None
    assert (
        rechnen.zahl('1.000') == 1000
        and rechnen.zahl('12.345.678') == 12_345_678
        and rechnen.zahl('1.5') == Fraction(3, 2)
    )
    assert rechnen.zahl(1.234) == Fraction(1234, 1000)  # eine Zahl aus dem Chat ist nie ein Tausenderpunkt
    assert rechnen.stellen_von(0.1, '2,25', 400) == 2 and rechnen.stellen_von('1.000') == 0
    assert rechnen.zahl(float('nan')) is None and rechnen.zahl(True) is None
    assert rechnen.text(rechnen.ergebnis(-25, 'EUR', 2)) == '-0,25 €'
    assert rechnen.text(rechnen.ergebnis(Fraction(1, 2), 'EUR', 2)) == '0,01 €'  # Hälfte von der Null weg
    assert rechnen.text(rechnen.ergebnis(Fraction(-1, 2), 'EUR', 2)) == '-0,01 €'


def test_r9_an_incomplete_period_gives_no_change_in_percent():
    found = rechnen.veraenderung(_eur(30_000), _eur(90_000), unvollstaendig='Januar ist erst ab dem 5. erfasst.')
    assert found['wert'] is None and found['differenz']['wert'] is None
    assert rechnen.veraenderung_text(found) == 'Januar ist erst ab dem 5. erfasst.'


def test_results_say_their_unit_and_refuse_mixed_ones():
    assert rechnen.differenz(_eur(100), _zahl(1))['grund'] == rechnen._SAETZE['einheit']
    assert rechnen.text(rechnen.anzahl(3, 'Bons')) == '3 Bons' and rechnen.text(rechnen.anzahl(1, 'Bons')) == '1 Bon'
    assert rechnen.anzahl(None, 'Bons')['grund'] == 'Bons unbekannt.'
    huge = rechnen.ergebnis(Fraction(10**70), 'EUR', 2)
    assert huge['wert'] is None and 'zu groß' in huge['grund']
    assert set(rechnen.ARTEN) == {'anzahl', 'summe', 'mittel', 'differenz', 'anteil', 'verhaeltnis', 'veraenderung'}  # fmt: skip
