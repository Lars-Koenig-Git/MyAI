"""Paket 14b (Schritt 1): welche Zeilen einer Tabelle in welcher Reihenfolge. Auswahl, Ordnung, Fenster ab einem
Anker, ``bei`` und ``ende``; Prüffälle F1–F3 aus ``.work/plan-14b.md``. Nur erfundene Daten.

Die Rechte (F13) und der Befehl ``zeilen`` stehen in ``test_package_beispiel.py``."""

from contextlib import closing
import json
from time import thread_time

import pytest
from test_table_reading import META, Read, read  # noqa: F401
from test_tables import _opener

from myai.tables import prepare, query, reading, source, store
from myai.tables.befehle import deutung
from myai.tables.prepare import TableError
from tools import table_samples

ALLE = ['above', 'check', 'data', 'note', 'open', 'skip']  # alle Zeilen außer der Kopfzeile, wie die Seite sie zeigt

PLAN = deutung.plan()


def _window(found, ordnung=(), auswahl=None, **place):
    return query.window(
        found.connection, found.body, found.n, auswahl or {'v': 1, 'zeilen': ALLE}, list(ordnung), **place
    )


def _cells(window, col):
    return [row['cells'][col - 1] for row in window['rows']]


def _amounts_csv(amounts):
    """Bon, Artikel und Betrag; viele gleiche Beträge, eine Zeile ohne Betrag."""
    lines = ['Bon;Artikel;Betrag']
    for index, cents in enumerate(amounts, 1):
        lines.append(f'{index};Artikel {index};' + ('' if cents is None else f'{cents // 100},{cents % 100:02d} €'))
    return ('\n'.join(lines) + '\n').encode()


# ---------------------------------------------------------------- Form


def test_the_selection_and_order_have_one_canonical_form_and_refuse_the_rest():
    assert query.checked({'v': 1, 'zeilen': ['open', 'data']}) == {'v': 1, 'zeilen': ['data', 'open']}
    assert query.checked({'v': 1}) == {'v': 1, 'zeilen': ['data']}  # Standard: nur Buchungen
    same = query.auswahl_id({'zeilen': ['open', 'data'], 'v': 1})
    assert same == query.auswahl_id({'v': 1, 'zeilen': ['data', 'open']}) and len(same) == 64
    assert same != query.auswahl_id({'v': 1, 'zeilen': ['data']})
    for wrong in (
        None, [], {'v': 2}, {'v': True}, {'v': 1, 'zeilen': []}, {'v': 1, 'zeilen': ['data', 'data']},
        {'v': 1, 'zeilen': ['alles']}, {'v': 1, 'zeilen': 'data'}, {'v': 1, 'filter': 1}, {'v': 1, 'x': 1},
    ):  # fmt: skip
        with pytest.raises(TableError) as refused:
            query.checked(wrong)
        assert refused.value.status == 400, wrong
    assert query.checked_order([{'col': 7, 'teil': 'wert', 'ab': True}]) == [{'ab': True, 'col': 7, 'teil': 'wert'}]
    for wrong in (
        {'col': 7}, [{'col': 7, 'teil': 'wert'}], [{'col': True, 'teil': 'wert', 'ab': False}],
        [{'col': 0, 'teil': 'wert', 'ab': False}], [{'col': 7, 'teil': 'monat', 'ab': False}],
        [{'col': 7, 'teil': 'wert', 'ab': 1}], [{'col': 7, 'teil': 'wert', 'ab': False, 'x': 1}],
        [{'col': 7, 'teil': 'wert', 'ab': False}, {'col': 7, 'teil': 'wert', 'ab': True}],
        [{'col': c, 'teil': 'text', 'ab': False} for c in (1, 2, 3)],
    ):  # fmt: skip
        with pytest.raises(TableError) as refused:
            query.checked_order(wrong)
        assert refused.value.status == 400, wrong


def test_order_and_anchor_must_fit_the_table(read):
    found = read(table_samples.cafe_csv())
    for ordnung in (
        [{'col': 99, 'teil': 'text', 'ab': False}],  # keine solche Spalte
        [{'col': 7, 'teil': 'text', 'ab': False}],  # Betrag ist kein Text
        [{'col': 1, 'teil': 'wert', 'ab': False}],  # Filiale ist kein Betrag
        [{'col': 4, 'teil': 'tag', 'ab': False}],  # eine Uhrzeit hat keinen Tag
    ):
        with pytest.raises(TableError) as refused:
            _window(found, ordnung)
        assert refused.value.status == 400, ordnung
    money = [{'col': 7, 'teil': 'wert', 'ab': False}]
    for anker in ('', 'x', '[]', '[1,350,2]', '[1,0,0,350,2]', '[0,0,350,2]', '[1,0,350,"2"]', '[1,0,1.5,2]', '[1,0,350,0]',
                  json.dumps([1, 0, 'a' * 1000, 2]), '[1,' * 2000):  # fmt: skip
        with pytest.raises(TableError) as refused:
            _window(found, money, anker=anker)
        assert refused.value.status == 400, anker
    for place in ({'bei': 0}, {'bei': True}, {'ende': 1}, {'ende': True, 'bei': 2}, {'richtung': 'seitwaerts'},
                  {'limit': 0}, {'limit': 201}, {'chars': 0}):  # fmt: skip
        with pytest.raises(TableError) as refused:
            _window(found, money, **place)
        assert refused.value.status == 400, place
    # Ein gefälschter Anker mit Text wird nur verglichen (Text steht nach jeder Zahl): danach kommen nur die Zeilen
    # ohne Betrag, und die Tabelle bleibt.
    forged = json.dumps([1, 0, "'; DROP TABLE rows; --", 1])
    assert [row['pos'] for row in _window(found, money, anker=forged)['rows']] == [7]
    assert _window(found, money)['treffer'] == 7
    # Die Kopfzeile gehört nicht zu ALLE: ``bei`` auf sie gibt es nicht.
    with pytest.raises(TableError) as refused:
        _window(found, money, bei=1)
    assert refused.value.status == 404


def test_unclear_values_are_refused_until_the_question_is_answered(read):
    found = read(table_samples.amounts_csv(['1.234', '2.500', '12.000', '15']))
    menge = [{'col': 2, 'teil': 'wert', 'ab': False}]
    with pytest.raises(TableError) as refused:
        _window(found, menge)
    assert refused.value.status == 409 and 'Frage' in str(refused.value)
    found.change(art='schreibweise', spalte=2, wert='de')
    assert _cells(_window(found, menge), 2) == ['15', '1.234', '2.500', '12.000']
    utc = read(table_samples.utc_csv())
    col = next(rule['col'] for rule in utc.body['columns'] if rule['kind'] == 'instant')
    _window(utc, [{'col': col, 'teil': 'tag', 'ab': False}])  # der Zeitpunkt selbst braucht keine Ortszeit
    with pytest.raises(TableError) as refused:
        _window(utc, [{'col': col, 'teil': 'minute', 'ab': False}])
    assert refused.value.status == 409 and 'Ortszeit' in str(refused.value)


# ---------------------------------------------------------------- F1: seitenweise, gleiche Werte, vor und zurück


def test_f1_sorted_by_amount_every_row_once_equal_amounts_in_file_order(read):
    amounts = [350, 250, 350, None, 100, 350, 250, 900, 100, 350] * 13 + [None, 1]
    found = read(_amounts_csv(amounts))
    expected = sorted((cents, pos) for pos, cents in enumerate(amounts, 2) if cents is not None)
    up = [{'col': 3, 'teil': 'wert', 'ab': False}]
    down = [{'col': 3, 'teil': 'wert', 'ab': True}]
    data = {'v': 1, 'zeilen': ['data']}

    def pages(ordnung, limit):
        window = query.window(found.connection, found.body, found.n, data, ordnung, limit=limit)
        seen = [window]
        while window['nachher']:
            window = query.window(found.connection, found.body, found.n, data, ordnung,
                                  anker=window['rows'][-1]['anker'], limit=limit)  # fmt: skip
            seen.append(window)
        return seen

    forward = pages(up, 7)
    rows = [row for window in forward for row in window['rows']]
    assert [row['pos'] for row in rows] == [pos for _, pos in expected]  # gleiche Beträge in Dateireihenfolge
    assert len({row['pos'] for row in rows}) == len(rows) == len(expected)  # jede Zeile genau einmal
    assert [window['platz'] for window in forward] == list(range(1, len(expected) + 1, 7))
    assert forward[0]['vorher'] is False and forward[-1]['nachher'] is False
    assert {window['treffer'] for window in forward} == {len(expected)}
    # Rückwärts vom Ende bis zum Anfang: dieselben Fenster in umgekehrter Folge.
    window, back = forward[-1], []
    while window['vorher']:
        window = query.window(found.connection, found.body, found.n, data, up, anker=window['rows'][0]['anker'],
                              richtung='zurueck', limit=7)  # fmt: skip
        back.append(window)
    assert [row['pos'] for window in reversed(back) for row in window['rows']] == [
        row['pos'] for window in forward[:-1] for row in window['rows']
    ]
    assert back[-1]['platz'] == 1
    # Absteigend: größte zuerst, gleiche weiter in Dateireihenfolge, Leere wieder am Ende.
    everything = query.window(found.connection, found.body, found.n, {'v': 1, 'zeilen': ['data', 'note']}, down)
    values = [row['values'][3][0] for row in everything['rows']]
    assert values[:13] == [900] * 13 and values[-2:] == [None, None]
    assert [row['pos'] for row in everything['rows'] if row['values'][3][0] == 350][:3] == [2, 4, 7]
    # Zweimal dieselbe Abfrage: zeilengleich.
    assert pages(up, 7) == forward


# ---------------------------------------------------------------- F3: Text mit Umlauten und Leeren


def test_f3_text_order_puts_umlauts_beside_their_letter_and_empty_cells_last(read):
    words = ['Zucker', 'Äpfel', '', 'apfel', 'Birne', '  ', 'Öl', 'oliven', 'Straße', 'strasse', 'Ähre', 'éclair']
    lines = ['Bon;Artikel;Betrag'] + [f'{n};{word};1,00 €' for n, word in enumerate(words, 1)]
    found = read(('\n'.join(lines) + '\n').encode())
    up = _window(found, [{'col': 2, 'teil': 'text', 'ab': False}])
    assert _cells(up, 2) == ['Ähre', 'Äpfel', 'apfel', 'Birne', 'éclair', 'Öl', 'oliven', 'Straße', 'strasse', 'Zucker',
                             '', '  ']  # fmt: skip
    down = _window(found, [{'col': 2, 'teil': 'text', 'ab': True}])
    assert _cells(down, 2) == ['Zucker', 'Straße', 'strasse', 'oliven', 'Öl', 'éclair', 'Birne', 'Äpfel', 'apfel',
                               'Ähre', '', '  ']  # fmt: skip
    # Zwei Sortierungen: nach Betrag (alle gleich), dann nach Text.
    both = _window(found, [{'col': 3, 'teil': 'wert', 'ab': False}, {'col': 2, 'teil': 'text', 'ab': False}])
    assert _cells(both, 2) == _cells(up, 2)
    assert query.order_key('  Äpfel ') == 'apfel' and query.order_key('Straße') == 'strasse'
    assert query.order_key(' ') is None and query.order_key(None) is None


def test_dates_and_times_sort_by_their_values_not_their_writing(read):
    found = read(table_samples.cafe_csv())
    newest = _window(found, [{'col': 2, 'teil': 'tag', 'ab': True}, {'col': 4, 'teil': 'minute', 'ab': True}])
    assert [(row['cells'][1], row['cells'][3]) for row in newest['rows']] == [
        ('09.12.2026', ''),  # der Tag ohne Uhrzeit
        ('08.12.2026', '12:00'),
        ('08.12.2026', '10:00'),
        ('07.12.2026', '11:30'),
        ('07.12.2026', '09:00'),
        ('07.12.2026', '09:00'),
        ('', ''),  # „Gesamt“: ohne Datum am Ende
    ]
    weekday = _window(found, [{'col': 2, 'teil': 'wochentag', 'ab': False}], auswahl={'v': 1, 'zeilen': ['data']})
    assert [row['values'][2][2] for row in weekday['rows']] == [1, 1, 1, 2, 2]


# ---------------------------------------------------------------- bei, ende, Grenzen


def test_around_a_row_and_at_the_end_with_their_places(read):
    amounts = [(pos * 37) % 500 + 100 for pos in range(1, 61)]
    found = read(_amounts_csv(amounts))
    up = [{'col': 3, 'teil': 'wert', 'ab': False}]
    data = {'v': 1, 'zeilen': ['data']}
    everything = query.window(found.connection, found.body, found.n, data, up)
    order = [row['pos'] for row in everything['rows']]
    target = order[30]
    around = query.window(found.connection, found.body, found.n, data, up, bei=target, limit=10)
    assert [row['pos'] for row in around['rows']] == order[25:35]
    assert around['platz'] == 26 and around['vorher'] and around['nachher']
    first = query.window(found.connection, found.body, found.n, data, up, bei=order[1], limit=10)
    assert [row['pos'] for row in first['rows']] == order[:10] and first['platz'] == 1 and not first['vorher']
    last = query.window(found.connection, found.body, found.n, data, up, bei=order[-1], limit=10)
    assert [row['pos'] for row in last['rows']] == order[-6:] and last['platz'] == 55 and not last['nachher']
    end = query.window(found.connection, found.body, found.n, data, up, ende=True, limit=10)
    assert [row['pos'] for row in end['rows']] == order[-10:] and end['platz'] == 51
    assert end['vorher'] and not end['nachher']
    # Vom Ende zurück und wieder vor: die Plätze bleiben stimmig.
    back = query.window(found.connection, found.body, found.n, data, up, anker=end['rows'][0]['anker'],
                        richtung='zurueck', limit=10)  # fmt: skip
    assert [row['pos'] for row in back['rows']] == order[40:50] and back['platz'] == 41
    # Zellen gekürzt wie in der Vorschau.
    short = query.window(found.connection, found.body, found.n, data, up, limit=2, chars=3)
    assert short['rows'][0]['cells'][1] == 'Art' and short['rows'][0]['cut'] == [1, 2]
    empty = query.window(found.connection, found.body, found.n, {'v': 1, 'zeilen': ['skip']}, up)
    assert empty == {
        'auswahl': {'v': 1, 'zeilen': ['skip']},
        'auswahl_id': query.auswahl_id({'v': 1, 'zeilen': ['skip']}),
        'ordnung': [{'ab': False, 'col': 3, 'teil': 'wert'}],
        'rows': [],
        'platz': 0,
        'treffer': 0,
        'vorher': False,
        'nachher': False,
    }


def test_a_query_that_takes_too_long_stops_with_a_sentence(read, monkeypatch):
    found = read(table_samples.cafe_csv())
    monkeypatch.setattr(query, 'MAX_SECONDS', -1)
    monkeypatch.setattr(query, 'STEPS', 1)
    with pytest.raises(TableError) as stopped:
        _window(found, [{'col': 6, 'teil': 'text', 'ab': False}])
    assert stopped.value.status == 503 and str(stopped.value) == query._SLOW


# ---------------------------------------------------------------- F2: 200.000 Zeilen, Ende, Zeit


@pytest.fixture(scope='module')
def big(tmp_path_factory):
    """200.000 Positionen × 5 Spalten wie aus einer Kasse; die letzte Zeile trägt eine Prüfmarke."""
    folder = tmp_path_factory.mktemp('gross')
    lines = ['Datum;Zeit;Filiale;Artikel;Betrag']
    articles = ['Espresso', 'Äpfel', 'Brötchen', 'Kuchen', 'Zimtschnecke', 'apfel', 'Öl']
    for index in range(200_000):
        day = 1 + index // 7000
        cents = 90 + (index * 7919) % 4000
        lines.append(f'{day:02d}.01.2026;{6 + index % 14:02d}:{index % 60:02d};{"Mitte" if index % 3 else "Nord"};'
                     f'{articles[index % 7]};{cents // 100},{cents % 100:02d} €')  # fmt: skip
    lines[-1] = '29.01.2026;19:59;Nord;Prüfmarke Ende;7.777,77 €'
    target = folder / 'gross.sqlite'
    prepare.prepare(source.rows('csv', ('\n'.join(lines) + '\n').encode(), 0), target, _opener, meta=META)
    connection = _opener(target)
    meta = store._meta(connection)
    body, _ = reading.complete(connection, meta, PLAN)
    n, _ = reading.build(connection, meta, body, 1, lambda: None)
    connection.commit()
    with closing(connection):
        yield connection, body, n


def _work(call):
    start = thread_time()
    result = call()
    return result, thread_time() - start


def _timed(call):
    """Seconds of the best of three runs, as on a free machine: a busy one slows a known sum down just as much."""
    times = []
    for _ in range(3):
        slower = max(1, min(_work(lambda: sum(range(3_000_000)))[1] for _ in range(2)) / 0.08)
        result, took = _work(call)
        times.append(took / slower)
    return result, min(times)


def test_f2_the_end_of_200000_rows_comes_at_once(big):
    connection, body, n = big
    alle = {'v': 1, 'zeilen': ALLE}
    end, took = _timed(lambda: query.window(connection, body, n, alle, [], ende=True, limit=131, chars=80))
    assert end['treffer'] == 200_000 and end['platz'] == 200_000 - 130 and not end['nachher']
    assert end['rows'][-1]['cells'][3] == 'Prüfmarke Ende' and end['rows'][-1]['line'] == 200_001
    assert took < 0.5, took
    money = [{'col': 5, 'teil': 'wert', 'ab': True}]
    top, took = _timed(lambda: query.window(connection, body, n, alle, money, limit=131, chars=80))
    assert top['rows'][0]['cells'][3] == 'Prüfmarke Ende' and top['platz'] == 1
    assert took < 0.5, took
    middle = top
    for _ in range(3):
        middle = query.window(connection, body, n, alle, money, anker=middle['rows'][-1]['anker'], limit=131)
    assert middle['platz'] == 3 * 131 + 1
    text = [{'col': 4, 'teil': 'text', 'ab': False}]
    first, took = _timed(lambda: query.window(connection, body, n, alle, text, limit=131, chars=80))
    assert {row['cells'][3] for row in first['rows']} == {'Äpfel', 'apfel'}  # Ä steht bei A
    assert took < 0.5, took
    after, took = _timed(lambda: query.window(connection, body, n, alle, text, anker=first['rows'][-1]['anker'],
                                              limit=131))  # fmt: skip
    assert after['platz'] == 132 and took < 0.5, took
    around, took = _timed(lambda: query.window(connection, body, n, alle, money, bei=200_001, limit=131))
    assert around['rows'][0]['pos'] == 200_001 and around['platz'] == 1 and took < 0.5, took
