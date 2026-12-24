"""14c Schritt 3: behaltene Ansichten im Abgleich (``myai.tables.views``): Prüfung und Zusammenführen."""

import functools
import itertools

import pytest

from myai.tables import sync, views

REV = 'a' * 64
TILE = 'package:beispiel:ansicht'


def _body(titel='Umsatz vormittags', vorher='', filt=None):
    auswahl = {'v': 1, 'zeilen': ['data'], **({'filter': [filt]} if filt else {})}
    return {'v': 1, 'quelle': {'revision': REV, 'sheet': '0', 'name': 'kasse.csv'}, 'lesart': '', 'auswahl': auswahl,
            'rechnung': {'art': 'summe', 'wert': {'col': 8}}, 'darstellung': {'art': 'saeule', 'schluessel': 'wochentag'},
            'titel': titel, 'vorher': vorher}  # fmt: skip


def _result(text):
    return {'v': 1, 'gesamt': {'text': text}, 'gruppen': [{'name': 'Montag', 'wert': [1000, 1]}]}


def _view(identity, versions, current, at, tile=True):
    return {'id': identity, 'tile': views.tile_of(TILE, identity) if tile else '', 'current': current, 'at': at,
            'versions': sorted(versions, key=lambda item: item['id'])}  # fmt: skip


def _version(body, at):
    return {'id': views.version_id(body), 'body': body, 'at': at}


def _res(identity, revision, body, at):
    return {'id': views.result_id(body), 'view': identity, 'revision': revision, 'body': body, 'at': at}


def _part(view_list, results, cleared=0):
    return {'choices': [], 'readings': [], 'views': view_list, 'results': results, 'files': [], 'updates': [],
            'cleared': cleared}  # fmt: skip


def test_two_devices_changing_one_view_end_alike_in_either_order():
    """V3: beide Geräte ändern dieselbe Ansicht; der spätere Stand gilt auf beiden, die Fassungen beider bleiben."""
    identity = views.view_id('p', _body(), 'klick-0001')
    first = _version(_body(), 10)
    mine = _version(_body(titel='Januar', vorher=first['id']), 20)
    theirs = _version(_body(titel='Februar', vorher=first['id']), 30)
    a = _part([_view(identity, [first, mine], mine['id'], 20)], [_res(identity, mine['id'], _result('17,50 €'), 20)])
    b = _part([_view(identity, [first, theirs], theirs['id'], 30)],
              [_res(identity, theirs['id'], _result('18,00 €'), 30)])  # fmt: skip
    a, b = sync.normalize(a), sync.normalize(b)
    ab, ba = sync.merge_states(a, b), sync.merge_states(b, a)
    assert ab == ba and sync.normalize(ab) == ab
    (view,) = ab['views']
    assert view['current'] == theirs['id']
    assert {item['id'] for item in view['versions']} == {first['id'], mine['id'], theirs['id']}
    assert [item['revision'] for item in ab['results']] == sorted([mine['id'], theirs['id']])


def test_a_view_keeps_the_version_shown_and_the_three_newest_others():
    identity = views.view_id('p', _body(), 'klick-0001')
    versions = [_version(_body(titel=f'Fassung {n}'), 10 + n) for n in range(6)]
    shown = versions[0]
    joined, _ = views.merge([_view(identity, versions[:3], shown['id'], 50)], [],
                            [_view(identity, [shown, *versions[3:]], shown['id'], 40)], [], 0)  # fmt: skip
    kept = {item['id'] for item in joined[0]['versions']}
    assert kept == {shown['id'], versions[5]['id'], versions[4]['id'], versions[3]['id']}


def test_all_files_cleared_takes_views_from_before_on_every_device():
    """V6 im Abgleich: „Alle Dateien löschen“ (die Marke ``cleared``) nimmt Ansichten von davor mit."""
    old = views.view_id('p', _body(), 'klick-0001')
    new = views.view_id('p', _body(titel='Neu'), 'klick-0002')
    before = _version(_body(), 10)
    after = _version(_body(titel='Neu'), 30)
    a = _part([_view(old, [before], before['id'], 10), _view(new, [after], after['id'], 30)], [])
    a['views'].sort(key=lambda item: item['id'])
    b = _part([], [], cleared=20)
    merged = sync.merge_states(sync.normalize(a), sync.normalize(b))
    assert [item['id'] for item in merged['views']] == [new]


@pytest.mark.parametrize(
    'spoil',
    [
        pytest.param(lambda part: part['views'][0].update(id='z' * 32), id='wrong-id'),
        pytest.param(lambda part: part['views'][0].update(tile=TILE + '~00000000'), id='foreign-tile'),
        pytest.param(lambda part: part['views'][0]['versions'][0]['body'].update(titel='Anders'), id='hash'),
        pytest.param(lambda part: part['views'][0].update(current='b' * 64), id='current-missing'),
        pytest.param(lambda part: part['results'][0].update(revision='b' * 64), id='result-without-version'),
        pytest.param(lambda part: part['results'][0]['body'].update(gross='x' * 20000), id='result-too-big'),
        pytest.param(lambda part: part['views'][0]['versions'][0]['body']['auswahl'].update(v=2), id='selection'),
        pytest.param(lambda part: part['views'][0]['versions'][0]['body'].update(extra=1), id='field'),
        pytest.param(lambda part: part['views'].extend([part['views'][0]] * 200), id='too-many'),
        pytest.param(lambda part: part['results'][0].update(view=5), id='result-view-type'),
        pytest.param(lambda part: part['results'][0].update(revision=['x']), id='result-revision-type'),
        pytest.param(lambda part: part['views'][0].update(current={'x': 1}), id='current-type'),
    ],
)
def test_a_part_that_does_not_pass_is_refused_whole(spoil):
    """V5: falsche Kennung, zu großes Ergebnis, zu viele Ansichten: der Teil wird abgelehnt."""
    identity = views.view_id('p', _body(), 'klick-0001')
    version = _version(_body(), 10)
    part = _part([_view(identity, [version], version['id'], 10)], [_res(identity, version['id'], _result('1'), 10)])
    assert sync.normalize(part)
    spoil(part)
    with pytest.raises(ValueError):
        sync.normalize(part)


def test_the_same_click_gives_the_same_view_and_another_click_another():
    assert views.view_id('p', _body(), 'klick-0001') == views.view_id('p', _body(), 'klick-0001')
    assert views.view_id('p', _body(), 'klick-0001') != views.view_id('p', _body(), 'klick-0002')
    assert views.view_id('p', _body(), 'klick-0001') != views.view_id('q', _body(), 'klick-0001')


def _reading(*heads, roles=None):
    return {'roles': roles or {}, 'columns': [{'col': nr, 'heading': head} for nr, head in enumerate(heads, 1)]}


def test_a_view_follows_its_columns_by_role_and_heading_and_stays_when_one_is_gone():
    """Schritt 6: „Daten aktualisieren“ findet die Spalten einer Ansicht in der neuen Datei wieder."""
    alt = _reading('Datum', 'Zeit', 'Filiale', 'Betrag', roles={'datum': 1, 'betrag': 4})
    neu = _reading('Betrag', 'Datum', 'filiale ', 'Zeit', roles={'datum': 2, 'betrag': 1})
    body = _body(filt={'col': 2, 'teil': 'minute', 'op': 'bereich', 'bis': 720})
    body['rechnung'] = {'art': 'summe', 'wert': {'col': 4}}
    body['auswahl']['gruppen'] = [{'col': 1, 'teil': 'wochentag'}, {'col': 3, 'teil': 'text'}]
    teile = views.carry_parts(body, alt, neu)
    assert teile['auswahl']['filter'] == [{'col': 4, 'teil': 'minute', 'op': 'bereich', 'bis': 720}]
    assert teile['auswahl']['gruppen'] == [{'col': 2, 'teil': 'wochentag'}, {'col': 3, 'teil': 'text'}]
    assert teile['rechnung'] == {'art': 'summe', 'wert': {'col': 1}} and teile['titel'] == body['titel']
    # Die Uhrzeit fehlt in der neuen Datei: die Ansicht bleibt, wie sie ist.
    assert views.carry_parts(body, alt, _reading('Betrag', 'Datum', 'Filiale', roles={'datum': 2, 'betrag': 1})) is None
    # Zwei Spalten mit derselben Überschrift: unklar, also nicht still eine davon.
    zwei = _reading('Betrag', 'Datum', 'Zeit', 'Zeit', 'Filiale', roles={'datum': 2, 'betrag': 1})
    assert views.carry_parts(body, alt, zwei) is None
    # Ohne Überschriften bleibt eine Spalte an ihrem Platz.
    ohne = _reading('', '', '', '', roles={'datum': 1, 'betrag': 4})
    assert (
        views.carry_parts(body, _reading('', '', '', '', roles={'datum': 1, 'betrag': 4}), ohne)['auswahl']
        == body['auswahl']
    )


@pytest.mark.parametrize(
    'spoil',
    [
        pytest.param(lambda body, result: body['darstellung'].update(ziel=1.5), id='comma-number'),
        pytest.param(lambda body, result: body['rechnung'].update({'kaputter Schlüssel!': 1}), id='broken-key'),
        pytest.param(lambda body, result: result['gesamt'].update(text='17,50\x00€'), id='control-character'),
        pytest.param(lambda body, result: result.update(gruppen=[{'name': 'Mo', 'wert': [0.5, 1]}]), id='float'),
    ],
)
def test_the_json_check_of_body_and_result_holds(spoil):
    """Fassung und Ergebnis sind nur schlichtes JSON: Kommazahl, Steuerzeichen, kaputter Schlüssel → abgelehnt."""
    body, result = _body(), _result('17,50 €')
    views.checked_body(_body())
    views.checked_result(_result('17,50 €'))
    spoil(body, result)
    with pytest.raises(ValueError):
        views.checked_body(body)
        views.checked_result(result)


def test_a_view_that_leaves_in_the_sync_takes_its_tile_off_the_board(monkeypatch):
    """Fällt eine Ansicht beim Zusammenführen weg (Marke „Alle Dateien löschen“, Grenzen), geht ihre Kachel mit."""
    from types import SimpleNamespace

    from myai import project_board

    gone, stays = views.view_id('p', _body(), 'klick-0001'), views.view_id('p', _body(titel='Neu'), 'klick-0002')
    rows = [SimpleNamespace(id=gone, tile=views.tile_of(TILE, gone), owner='o', project_id='p'),
            SimpleNamespace(id=stays, tile=views.tile_of(TILE, stays), owner='o', project_id='p')]  # fmt: skip
    project = SimpleNamespace(id='p')
    taken_off = []

    class Query:
        def __init__(self, found):
            self.found = found

        def filter_by(self, **_):
            return self

        def one_or_none(self):
            return project

        def __iter__(self):
            return iter(self.found)

        def delete(self, **_):
            return 0

    class Db:
        def query(self, model):
            return Query(rows if model is views.ProjectTableView else [])

        def add(self, _item):
            pass

        def flush(self):
            pass

    monkeypatch.setattr(project_board, 'unpin', lambda found, _known, tile: taken_off.append((found, tile)))
    views.write_joined(
        Db(), 'o', 'p', [{'id': stays, 'tile': rows[1].tile, 'current': 'c', 'at': 1, 'versions': []}], []
    )
    assert taken_off == [(project, rows[0].tile)]


# ---------------------------------------------------------------- Paket 15 · Weg A: Löschmarke je Ansicht


def _mark(identity, at):
    return {'id': identity, 'tile': views.tile_of(TILE, identity), 'current': '', 'at': at, 'versions': []}


def test_a_deleted_view_stays_deleted_on_both_devices_in_either_order():
    """Gelöscht auf dem einen Gerät, unverändert auf dem anderen: die spätere Marke gilt, auf beiden, in jeder
    Reihenfolge; ihr Ergebnis reist nicht mehr."""
    identity = views.view_id('p', _body(), 'klick-0001')
    version = _version(_body(), 10)
    kept = _part([_view(identity, [version], version['id'], 10)], [_res(identity, version['id'], _result('1'), 10)])
    gone = _part([_mark(identity, 20)], [])
    kept, gone = sync.normalize(kept), sync.normalize(gone)
    ab, ba = sync.merge_states(kept, gone), sync.merge_states(gone, kept)
    assert ab == ba and sync.normalize(ab) == ab
    assert ab['views'] == [_mark(identity, 20)] and ab['results'] == []


def test_a_change_after_the_mark_brings_the_view_back_without_the_versions_before_it():
    """Wer die Ansicht nach dem Löschen neu behält (später), hat sie wieder; die Fassungen davor sind weg, auch wenn
    ein Gerät ohne die Marke sie noch hält (in jeder Reihenfolge)."""
    identity = views.view_id('p', _body(), 'klick-0001')
    first = _version(_body(), 10)
    second = _version(_body(titel='Januar', vorher=first['id']), 15)
    again = _version(_body(), 30)  # dieselbe Wahl noch einmal behalten: dieselbe Fassung, neue Zeit
    back = _part([_view(identity, [again], again['id'], 30)], [_res(identity, again['id'], _result('1'), 30)])
    gone = _part([_mark(identity, 20)], [])
    unaware = _part([_view(identity, [first, second], second['id'], 15)],
                    [_res(identity, second['id'], _result('2'), 15)])  # fmt: skip
    parts = [sync.normalize(part) for part in (gone, back, unaware)]
    for order in itertools.permutations(parts):
        merged = functools.reduce(sync.merge_states, order)
        (view,) = merged['views']
        assert view['current'] == again['id'] and view['versions'] == [again]
        assert [item['revision'] for item in merged['results']] == [again['id']]


def test_marks_count_in_the_limit_and_give_way_to_views_oldest_first():
    real = [views.view_id('p', _body(titel=f'V{n}'), f'klick-{n:04d}') for n in range(views.MAX_VIEWS - 2)]
    marks = [views.view_id('p', _body(titel=f'M{n}'), f'marke-{n:04d}') for n in range(4)]
    items = [_view(identity, [_version(_body(titel=f'V{n}'), 5)], _version(_body(titel=f'V{n}'), 5)['id'], 5)
             for n, identity in enumerate(real)]  # fmt: skip
    joined, _ = views.merge(items, [], [_mark(identity, 10 + n) for n, identity in enumerate(marks)], [], 0)
    assert len(joined) == views.MAX_VIEWS
    assert {item['id'] for item in joined if not item['current']} == set(marks[2:])  # die zwei neuesten Marken


@pytest.mark.parametrize(
    'spoil',
    [
        pytest.param(lambda part: part['views'][0]['versions'].append(part['views'][0]), id='mark-with-version'),
        pytest.param(
            lambda part: part['results'].append(_res(part['views'][0]['id'], 'b' * 64, _result('1'), 9)),
            id='mark-with-result',
        ),  # fmt: skip
    ],
)
def test_a_mark_carries_nothing(spoil):
    part = _part([_mark(views.view_id('p', _body(), 'klick-0001'), 10)], [])
    assert sync.normalize(part)
    spoil(part)
    with pytest.raises(ValueError):
        sync.normalize(part)
