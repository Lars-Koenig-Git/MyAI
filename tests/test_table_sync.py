"""14a (A2) Schritt 5: how a project's tables are read travels between devices (protocol 43, myai.tables.sync)."""

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

import copy  # noqa: E402
import itertools  # noqa: E402
import json  # noqa: E402
from random import Random  # noqa: E402

import pytest  # noqa: E402

from myai.app import device_project_records as records  # noqa: E402
from myai.app import device_records  # noqa: E402
from myai.app.device_sync_merge import digest  # noqa: E402
from myai.base.database import Project, ProjectTableChoice, ProjectTableCleared, ProjectTableReading  # noqa: E402
from myai.tables import reading, store, sync  # noqa: E402
from test_device_attachment_sync import _exchange, devices  # noqa: E402,F401
from test_literature_sync import OLD  # noqa: E402
from test_tables import world  # noqa: E402,F401

KASSE = 'a' * 64
LAGER = 'b' * 64


def _body(revision=KASSE, word='Betrag', size=0, format=None, voids=None, roles=None):
    """A reading of the form ``reading.checked`` accepts; ``word`` makes versions differ, ``size`` makes it large."""
    columns = [{'col': 1, 'heading': word, 'kind': 'text', 'by': 'person'}]
    columns += [{'col': 2 + n, 'heading': f'{word} {n:03d}' + 'x' * 90, 'kind': 'text', 'by': 'person'}
                for n in range(size)]  # fmt: skip
    body = {
        'v': reading.V, 'source': {'revision': revision, 'sheet': ''}, 'detector': 1, 'header': 1, 'header_by': 'proposal',
        'first': 2,
        'columns': columns, 'roles': roles or {}, 'unit': 'zeile', 'measure': None, 'required': [], 'key': [], 'zone': None,
        'checks': {'words': [], 'fill': [], 'weak': [], 'sums': []},
        'lines': {kind: [] for kind in reading.EXCEPTIONS}, 'cells': [], 'format': format, 'voids': voids,
    }  # fmt: skip
    return reading.checked(body)


def _id(body):
    return reading.reading_id(body)


def _part(tables, cleared=0):
    """``{revision: (current or None, at, [(body, at)])}`` as it travels."""
    choices, readings = [], []
    for revision, (current, at, versions) in sorted(tables.items()):
        choices.append({'revision': revision, 'sheet': '', 'name': f'{revision[0]}.csv',
                        'current': _id(current) if current else '', 'at': at})  # fmt: skip
        readings += [{'id': _id(body), 'body': body, 'at': when} for body, when in versions]
    readings = sorted(readings, key=lambda item: item['id'])
    return {'choices': choices, 'readings': readings, 'views': [], 'results': [], 'files': [], 'updates': [],
            'cleared': cleared}  # fmt: skip


def _project(device, name='Café', identifier='cafe'):
    with device['sessions'].begin() as db:
        db.add(Project(id=identifier, owner=device['owner'], name=name, created_at=OLD, updated_at=OLD))


def _keep(device, versions, current=None, at=1, revision=KASSE, project='cafe', name='kasse.csv'):
    """Store these versions ``[(body, at)]`` of one table and let it follow ``current`` (a body or None)."""
    owner = device['owner']
    with device['sessions'].begin() as db:
        for body, when in versions:
            if db.get(ProjectTableReading, (owner, project, _id(body))) is None:
                db.add(ProjectTableReading(owner=owner, project_id=project, id=_id(body), revision=revision,
                                           sheet_key='', body=reading.canonical(body), at=when))  # fmt: skip
        choice = db.get(ProjectTableChoice, (owner, project, revision, ''))
        if choice is None:
            choice = ProjectTableChoice(owner=owner, project_id=project, revision=revision, sheet_key='', name=name)
            db.add(choice)
        choice.current, choice.at, choice.name = (_id(current) if current else None), at, name


def _held(device, project='cafe'):
    """What one device holds of a project: {revision: (current, name, at)}, {id: at}."""
    with device['sessions']() as db:
        choices = {row.revision: (row.current, row.name, row.at)
                   for row in db.query(ProjectTableChoice).filter_by(project_id=project)}  # fmt: skip
        readings = {row.id: row.at for row in db.query(ProjectTableReading).filter_by(project_id=project)}
    return choices, readings


def _sync(devices, monkeypatch, *, paired=True):
    return _exchange(devices, {}, monkeypatch, paired=paired)


# Form of what travels -----------------------------------------------------------------------------------------


def test_what_a_device_holds_travels_in_one_canonical_form():
    one, two = _body(word='Betrag'), _body(word='Summe')
    part = _part({KASSE: (two, 5, [(one, 1), (two, 2)]), LAGER: (None, 3, [(_body(LAGER), 4)])})
    assert sync.normalize(part) == part
    assert sync.normalize(copy.deepcopy(part)) == part and sync.mark(part) == sync.mark(copy.deepcopy(part))
    assert sync.is_empty({**{name: [] for name in sync.LISTS}, 'cleared': 0})


def _broken(change):
    part = _part({KASSE: (_body(word='Summe'), 5, [(_body(), 1), (_body(word='Summe'), 2)])})
    change(part)
    return part


@pytest.mark.parametrize(
    'change',
    [
        pytest.param(lambda part: part['readings'][0].update(id='f' * 64), id='id-not-the-hash'),
        pytest.param(lambda part: part['readings'][0]['body'].update(unit='Zeile'), id='body-no-reading'),
        pytest.param(lambda part: part['readings'][0].update(extra=1), id='unknown-field-in-reading'),
        pytest.param(lambda part: part.update(inputs=[]), id='unknown-list'),
        pytest.param(lambda part: part['views'].append({'id': 'f' * 64, 'body': {}, 'at': 1}), id='views-not-yet'),
        pytest.param(lambda part: part['choices'][0].update(current='c' * 64), id='followed-version-missing'),
        pytest.param(lambda part: part['choices'].clear(), id='reading-without-its-table'),
        pytest.param(lambda part: part['choices'][0].update(at=-1), id='time-below-zero'),
        pytest.param(lambda part: part['choices'][0].update(at=True), id='time-not-a-number'),
        pytest.param(lambda part: part['choices'][0].update(name=''), id='name-empty'),
        pytest.param(lambda part: part['choices'][0].update(name='kasse\x00.csv'), id='name-control-character'),
        pytest.param(lambda part: part['choices'][0].update(name='kasse\ud800.csv'), id='name-lone-surrogate'),
        pytest.param(lambda part: part['choices'][0].update(at=sync.MAX_STAMP), id='time-past-the-end'),
        pytest.param(lambda part: part['readings'].reverse(), id='not-sorted'),
        pytest.param(lambda part: part['readings'].append(part['readings'][0]), id='double'),
    ],
)
def test_a_part_this_program_would_not_have_written_is_refused(change):
    with pytest.raises(ValueError):
        sync.normalize(_broken(change))


def test_the_limits_of_a_project_hold_on_arrival(monkeypatch):
    many = [(_body(word=f'W{n}'), n) for n in range(store.MAX_VERSIONS + 1)]
    with pytest.raises(ValueError):
        sync.normalize(_part({KASSE: (None, 1, many)}))  # more versions than a table keeps
    assert sync.normalize(_part({KASSE: (None, 1, many[1:])}))
    with pytest.raises(ValueError):
        sync.normalize(_part({KASSE: (None, 1, [(_body(size=80), 1)])}))  # over 8 KB: no reading
    monkeypatch.setattr(store, 'MAX_TABLES', 1)
    with pytest.raises(ValueError):
        sync.normalize(_part({KASSE: (None, 1, []), LAGER: (None, 1, [])}))
    monkeypatch.setattr(store, 'MAX_TABLES', 200)
    monkeypatch.setattr(store, 'MAX_PROJECT_BYTES', 1000)
    with pytest.raises(ValueError):
        sync.normalize(_part({KASSE: (None, 1, [(_body(size=10), 1)])}))


def _project_values(tables=None):
    values = {'name': 'Café', 'instructions': '', 'context': '', 'created_at': '2025-01-02T03:04:05',
              'updated_at': '2025-01-02T03:04:05', 'sources': []}  # fmt: skip
    if tables is not None:
        values[records.TABLES] = tables
    return values


def test_the_part_is_only_known_from_protocol_43_is_no_part_of_the_hash_and_a_bad_one_stays_out():
    plain = {'id': 'cafe', 'kind': 'project', 'values': _project_values()}
    packed = {'id': 'cafe', 'kind': 'project', 'values': _project_values(_part({KASSE: (None, 1, [(_body(), 1)])}))}
    assert records.normalize(packed) == packed
    assert digest(packed) == digest(plain)
    packet = {'version': 50, 'records': [packed], 'excluded': 0, 'blocked': [], 'baseline': [], 'pending': None,
              device_records.CHAT_BASES: []}  # fmt: skip
    assert device_records.normalize_packet(packet)['records'] == [packed]
    with pytest.raises(ValueError):
        device_records.normalize_packet({**packet, 'version': 42})
    # A part with a wrong id is refused: nothing of it is kept, the project itself and the rest of the sync go on.
    broken = copy.deepcopy(packed)
    broken['values'][records.TABLES]['readings'][0]['id'] = 'f' * 64
    (arrived,) = device_records.normalize_packet({**packet, 'records': [broken]})['records']
    assert arrived['values'][records.TABLES] == sync.REFUSED and digest(arrived) == digest(plain)
    assert records.normalize(arrived) == arrived


# Joining ------------------------------------------------------------------------------------------------------


def test_the_later_choice_wins_and_versions_of_both_sides_stay():
    k1, k2, k3 = _body(word='K1'), _body(word='K2'), _body(word='K3')
    a = _part({KASSE: (k2, 20, [(k1, 1), (k2, 2)])})
    b = _part({KASSE: (k3, 30, [(k1, 5), (k3, 3)])})
    joined = sync.merge_states(a, b)
    assert joined == sync.merge_states(b, a)
    assert joined['choices'][0]['current'] == _id(k3)
    assert {item['id']: item['at'] for item in joined['readings']} == {_id(k1): 1, _id(k2): 2, _id(k3): 3}
    # Equal times: the written form decides, the same on both sides.
    c = _part({KASSE: (k1, 30, [(k1, 1)])})
    assert sync.merge_states(b, c) == sync.merge_states(c, b)


def test_after_joining_the_version_followed_and_the_seven_newest_others_stay():
    old = _body(word='alt')
    newer = [(_body(word=f'N{n}'), 10 + n) for n in range(7)]
    a = _part({KASSE: (old, 50, [(old, 1), *newer[:4]])})
    b = _part({KASSE: (None, 40, [(_body(word='N9'), 30), *newer[4:]])})
    joined = sync.merge_states(a, b)
    ids = {item['id'] for item in joined['readings']}
    assert _id(old) in ids, 'the version followed always stays'
    assert len(ids) == store.MAX_VERSIONS and _id(newer[0][0]) not in ids, 'the oldest other one goes'


def _random_part(rnd, bodies):
    tables = {}
    for revision in (KASSE, LAGER):
        if rnd.random() < 0.3:
            continue
        held = rnd.sample(bodies[revision], rnd.randint(0, 5))
        held = [(body, at) for body, at in held]
        current = rnd.choice([None, *[body for body, _ in held]]) if held else None
        tables[revision] = (current, rnd.randint(1, 6), held)
    return _part(tables) if tables else {**{name: [] for name in sync.LISTS}, 'cleared': 0}


def test_joining_is_the_same_in_any_order_and_all_devices_agree_once_all_pairs_have_met():
    rnd = Random(43)
    bodies = {revision: [(_body(revision, f'V{n}'), n % 4 + 1) for n in range(12)] for revision in (KASSE, LAGER)}
    for _ in range(200):
        parts = [_random_part(rnd, bodies) for _ in range(3)]
        a, b, c = parts
        assert sync.merge_states(a, b) == sync.merge_states(b, a)
        everything = sync.merge_states(sync.merge_states(a, b), c)
        # Three devices meeting in pairs, in every order: after one more round each holds the same.
        for order in itertools.permutations(range(3)):
            held = list(parts)
            for left, right in [order[:2], order[1:], order[::2], order[:2]]:
                held[left] = held[right] = sync.merge_states(held[left], held[right])
            assert held[0] == held[1] == held[2]
            assert held[0]['choices'] == everything['choices'], 'the same version is followed in every order'


# Two devices --------------------------------------------------------------------------------------------------


def test_the_second_device_gets_the_versions_and_follows_the_same_one(devices, monkeypatch):  # noqa: F811
    """T11: A follows K1 and keeps K2; B holds the same afterwards. A sets K2, B later K3: both end with K3."""
    phone, desktop = devices
    _project(desktop)
    k1, k2, k3 = _body(word='K1'), _body(word='K2'), _body(word='K3')
    _keep(desktop, [(k1, 1), (k2, 2)], current=k1, at=10)
    _sync(devices, monkeypatch, paired=False)
    assert _held(phone) == _held(desktop) == ({KASSE: (_id(k1), 'kasse.csv', 10)}, {_id(k1): 1, _id(k2): 2})
    _keep(desktop, [], current=k2, at=20)
    _keep(phone, [(k3, 3)], current=k3, at=30)
    states = _sync(devices, monkeypatch)
    assert _held(phone) == _held(desktop) == ({KASSE: (_id(k3), 'kasse.csv', 30)}, {_id(k1): 1, _id(k2): 2, _id(k3): 3})
    assert all('tables_dropped' not in state['result'] for state in states)
    # Settled: nothing changes in another round.
    before = _held(desktop)
    _sync(devices, monkeypatch)
    assert _held(desktop) == _held(phone) == before


def _answered(answer=None):
    """A reading of a known export with the question about refunds (answered or not)."""
    voids = {'role': 'status', 'words': ['refunded', 'voided'], 'partial': [], 'answer': answer}
    return _body(word='Shop', format='Shop, Bestellungen', voids=voids, roles={'status': 1})


def test_the_name_of_a_known_export_and_the_answer_about_refunds_travel_to_the_other_device(devices, monkeypatch):  # noqa: F811
    """Teil B: ``format`` and ``voids`` (with the answer) are part of the reading; the second device holds exactly the
    body of the first, and a later answer there comes back as the newer version."""
    phone, desktop = devices
    _project(desktop)
    asked, skip = _answered(), _answered('skip')
    assert reading.checked(skip)['voids']['answer'] == 'skip' and _id(asked) != _id(skip)
    _keep(desktop, [(asked, 1), (skip, 2)], current=skip, at=10)
    _sync(devices, monkeypatch, paired=False)
    with phone['sessions']() as db:
        stored = {row.id: json.loads(row.body) for row in db.query(ProjectTableReading).filter_by(project_id='cafe')}
    assert stored == {_id(asked): asked, _id(skip): skip}
    assert stored[_id(skip)]['format'] == 'Shop, Bestellungen' and stored[_id(skip)]['voids']['answer'] == 'skip'
    assert _held(phone) == _held(desktop)
    data = _answered('data')
    _keep(phone, [(data, 3)], current=data, at=20)
    _sync(devices, monkeypatch)
    assert _held(desktop) == _held(phone) == ({KASSE: (_id(data), 'kasse.csv', 20)},
                                              {_id(asked): 1, _id(skip): 2, _id(data): 3})  # fmt: skip


def test_together_the_tables_chosen_last_stay_and_what_goes_is_named_once(devices, monkeypatch):  # noqa: F811
    """Keep the newest tables and report each removal once on the device that held the table."""
    phone, desktop = devices
    _project(desktop)
    _sync(devices, monkeypatch, paired=False)
    monkeypatch.setattr(store, 'MAX_TABLES', 2)
    dritte = 'c' * 64
    _keep(desktop, [(_body(), 1)], current=_body(), at=10)
    _keep(desktop, [(_body(LAGER), 1)], current=_body(LAGER), at=30, revision=LAGER, name='lager.csv')
    _keep(phone, [(_body(dritte), 1)], current=_body(dritte), at=20, revision=dritte, name='dritte.csv')
    states = _sync(devices, monkeypatch)
    assert [state['result'].get('tables_dropped') for state in states] == [None, ['kasse.csv']]
    assert set(_held(desktop)[0]) == set(_held(phone)[0]) == {LAGER, dritte}
    assert _held(desktop) == _held(phone)
    states = _sync(devices, monkeypatch)
    assert all('tables_dropped' not in state['result'] for state in states), 'named once'


def test_the_newest_tables_also_stay_within_the_bytes_of_a_project(monkeypatch):
    monkeypatch.setattr(store, 'MAX_PROJECT_BYTES', 6000)
    old = _part({KASSE: (None, 10, [(_body(size=30), 1)])})
    new = _part({LAGER: (None, 20, [(_body(LAGER, size=30), 1)])})
    for joined in (sync.merge_states(old, new), sync.merge_states(new, old)):
        assert [item['revision'] for item in joined['choices']] == [LAGER]
        assert sync.normalize(joined) == joined


def test_a_project_with_as_many_tables_as_it_keeps_opens_no_further_one(world, monkeypatch):  # noqa: F811
    from tools import table_samples

    monkeypatch.setattr(store, 'MAX_TABLES', 1)
    project = world.project('alice', 'Café')
    first = world.file('alice', project, 'kasse.csv', table_samples.cafe_csv())
    second = world.file('alice', project, 'lager.csv', table_samples.cafe_csv({'A': 100}))
    store.open_table('alice', project, world.uploads, first, 0)
    with pytest.raises(store.TableError) as full:
        store.open_table('alice', project, world.uploads, second, 0)
    assert full.value.status == 413
    assert str(full.value) == 'Dieses Projekt hat schon 1 Tabellen. Entferne eine, um eine neue zu öffnen.'
    assert store.open_table('alice', project, world.uploads, first, 0)['table'], 'the same one opens again'
    with world.session() as db, db.begin():
        db.query(store.ProjectSource).filter_by(reference=first).delete()
    store.forget_unreachable(project_id=project)
    assert store.open_table('alice', project, world.uploads, second, 0)['table'], 'after removing one'


def test_a_part_that_does_not_fit_waits_while_the_project_travels(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _keep(desktop, [(_body(word=f'W{n}', size=20), n + 1) for n in range(3)], at=10)  # about 7 KB
    monkeypatch.setattr(device_records, '_PROJECT_FRAME_BUDGET', 3000)
    states = _sync(devices, monkeypatch, paired=False)
    assert [state['result'].get('tables_waiting') for state in states] == [None, ['Café']]
    with phone['sessions']() as db:
        assert db.get(Project, 'cafe') is not None
    assert _held(phone) == ({}, {})
    monkeypatch.setattr(device_records, '_PROJECT_FRAME_BUDGET', 4 * 1024 * 1024)
    states = _sync(devices, monkeypatch)
    assert _held(phone) == _held(desktop) and all('tables_waiting' not in state['result'] for state in states)


def test_a_deleted_project_takes_its_readings_along_on_the_other_device(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _keep(desktop, [(_body(), 1)], current=_body(), at=10)
    _sync(devices, monkeypatch, paired=False)
    assert _held(phone)[1]
    with desktop['sessions'].begin() as db:
        store.forget_kept(db, project_id='cafe')
        db.delete(db.get(Project, 'cafe'))
    _sync(devices, monkeypatch)
    with phone['sessions']() as db:
        assert db.get(Project, 'cafe') is None
    assert _held(phone) == ({}, {})


def test_readings_for_a_project_that_is_not_the_persons_are_never_stored(devices):  # noqa: F811
    phone, _ = devices
    with phone['sessions'].begin() as db:
        db.add(Project(id='fremd', owner='someone-else', name='Fremd', created_at=OLD, updated_at=OLD))
    part = _part({KASSE: (None, 1, [(_body(), 1)])})
    with phone['sessions'].begin() as db:
        assert sync.merge_into(db, 'phone', 'fremd', part) is False
        assert sync.merge_into(db, 'phone', 'fehlt', part) is False
    assert _held(phone, 'fremd') == ({}, {})


def test_a_part_refused_on_arrival_is_named_and_nothing_of_it_is_stored(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _keep(desktop, [(_body(), 1)], current=_body(), at=10)
    add = records._add_tables

    def broken(db, owner, found, budget, waiting=None):
        left = add(db, owner, found, budget, waiting)
        for record in found:
            if owner == 'desktop' and records.TABLES in record['values']:
                record['values'][records.TABLES]['readings'][0]['id'] = 'f' * 64  # a damaged copy on the way
        return left

    monkeypatch.setattr(records, '_add_tables', broken)
    states = _sync(devices, monkeypatch, paired=False)
    assert [state['result'].get('tables_refused') for state in states] == [['Café'], None]
    with phone['sessions']() as db:
        assert db.get(Project, 'cafe') is not None, 'the project itself still travels'
    assert _held(phone) == ({}, {})


# A clock running ahead ----------------------------------------------------------------------------------------


def test_a_choice_from_a_clock_running_ahead_does_not_win_for_good(world):  # noqa: F811
    """The phone chooses K2 with a clock a year ahead; then the person chooses K1 on the PC: K1 wins everywhere."""
    from test_table_reading import PLAN, _table, _write

    project, table, _ = _table(world)
    held = table.reading(PLAN)
    k1 = table.changed(PLAN, {'art': 'zeile', 'zeile': 2, 'wert': 'skip'})
    _write(world, table.keeping(k1, held['id']))
    k2 = table.changed(PLAN, {'art': 'zeile', 'zeile': 3, 'wert': 'skip'})
    ahead = store._micros() + 365 * 86_400 * 1_000_000
    with world.session() as db:
        pc = sync.normalize(sync.state(db, 'alice', project))
    phone = copy.deepcopy(pc)
    phone['readings'] = sorted([*phone['readings'], {'id': _id(k2), 'body': k2, 'at': ahead}], key=lambda r: r['id'])
    phone['choices'][0].update(current=_id(k2), at=ahead)
    with world.session() as db, db.begin():
        assert sync.merge_into(db, 'alice', project, phone)
    assert table.reading(PLAN)['id'] == _id(k2)
    _write(world, table.pointing(_id(k1), _id(k2)))  # the person chooses K1 again, on the PC with the right clock
    with world.session() as db:
        pc = sync.normalize(sync.state(db, 'alice', project))
    assert pc['choices'][0]['at'] > ahead
    for joined in (sync.merge_states(pc, phone), sync.merge_states(phone, pc)):
        assert joined['choices'][0]['current'] == _id(k1)
    with world.session() as db, db.begin():
        sync.merge_into(db, 'alice', project, phone)  # the phone's old choice arrives again: it stays K1
    assert table.reading(PLAN)['id'] == _id(k1)


def test_a_time_at_the_end_is_not_passed_and_not_fixed_for_good(world, monkeypatch):  # noqa: F811
    from test_table_reading import PLAN, _table, _write

    project, table, _ = _table(world)
    held = table.reading(PLAN)
    k1 = table.changed(PLAN, {'art': 'zeile', 'zeile': 2, 'wert': 'skip'})
    _write(world, table.keeping(k1, held['id']))
    with world.session() as db, db.begin():
        db.query(ProjectTableChoice).update({'at': sync.MAX_STAMP - 1})
    assert table.reading(PLAN)['id'] == _id(k1)
    _write(world, table.pointing('', _id(k1)))
    with world.session() as db:
        assert sync.normalize(sync.state(db, 'alice', project))['choices'][0]['at'] == sync.MAX_STAMP - 1


# „Alle Dateien löschen“ on every device ----------------------------------------------------------------------


def _marked(device, project='cafe'):
    with device['sessions']() as db:
        mark = db.get(ProjectTableCleared, (device['owner'], project))
        return mark.at if mark is not None else 0


def test_clearing_all_files_reaches_the_offline_device_and_keeps_only_what_came_after(devices, monkeypatch):  # noqa: F811
    """The PC clears all files while the phone is offline; the phone then chooses an old reading and
    opens a new table. After the sync nothing old is left on either device; the new table stays."""
    phone, desktop = devices
    _project(desktop)
    k1, k2 = _body(word='K1'), _body(word='K2')
    _keep(desktop, [(k1, 1), (k2, 2)], current=k2, at=10)
    _sync(devices, monkeypatch, paired=False)
    assert _held(phone) == _held(desktop)
    with desktop['sessions'].begin() as db:
        store.clear_readings(db, 'desktop')
    mark = _marked(desktop)
    assert mark and _held(desktop) == ({}, {})
    later = mark + 1_000
    _keep(phone, [], current=k1, at=later)  # an old reading chosen again, after the mark
    new = _body(LAGER, 'neu')
    _keep(phone, [(new, later)], current=new, at=later, revision=LAGER, name='lager.csv')  # opened after the mark
    states = _sync(devices, monkeypatch)
    assert all('tables_dropped' not in state['result'] for state in states), 'the mark is no limit'
    assert _held(phone) == _held(desktop) == ({LAGER: (_id(new), 'lager.csv', later)}, {_id(new): later})
    assert _marked(phone) == _marked(desktop) == mark
    _sync(devices, monkeypatch)
    assert _held(phone) == _held(desktop) == ({LAGER: (_id(new), 'lager.csv', later)}, {_id(new): later})


def test_a_part_with_anything_from_before_its_mark_is_refused_and_the_later_mark_holds():
    part = _part({KASSE: (None, 10, [(_body(), 10)])}, cleared=5)
    assert sync.normalize(part) == part
    with pytest.raises(ValueError):
        sync.normalize(_part({KASSE: (None, 10, [(_body(), 5)])}, cleared=5))
    with pytest.raises(ValueError):
        sync.normalize(_part({KASSE: (None, 5, [])}, cleared=5))
    only = {**{name: [] for name in sync.LISTS}, 'cleared': 7}
    assert sync.normalize(only) == only and not sync.is_empty(only)
    for joined in (sync.merge_states(part, only), sync.merge_states(only, part)):
        assert joined == {**part, 'cleared': 7}
    late = {**{name: [] for name in sync.LISTS}, 'cleared': 20}
    assert sync.merge_states(part, late) == late


def test_after_a_mark_from_a_clock_running_ahead_the_next_choice_still_counts(world):  # noqa: F811
    from test_table_reading import PLAN, _table, _write

    project, table, _ = _table(world)
    held = table.reading(PLAN)
    ahead = store._micros() + 365 * 86_400 * 1_000_000
    with world.session() as db, db.begin():
        db.add(ProjectTableCleared(owner='alice', project_id=project, at=ahead))
    _write(world, table.keeping(table.changed(PLAN, {'art': 'zeile', 'zeile': 2, 'wert': 'skip'}), held['id']))
    with world.session() as db:
        part = sync.normalize(sync.state(db, 'alice', project))
    assert part['cleared'] == ahead and all(item['at'] > ahead for item in (*part['choices'], *part['readings']))


# Paket 15, Weg A: eine einzelne Ansicht löschen (Marke) ---------------------------------------------------------


VIEW_AREA = {'id': 'beispiel', 'contract': 2, 'tiles': [{'id': 'ansicht', 'name': 'Ansicht', 'views': True}]}


def _view_world(devices, monkeypatch):
    """Both devices hold the project „Café“ of the Beispiel add-on, the desktop kept one view (its tile on the
    board), and both have met."""
    from myai import project_board
    from myai.tables import views
    from test_table_views import TILE, _body as view_body, _result

    phone, desktop = devices
    for device in devices:
        with device['sessions'].begin() as db:
            db.add(Project(id='cafe', owner=device['owner'], name='Café', package_id='beispiel', created_at=OLD,
                           updated_at=OLD))  # fmt: skip

    def known(project):
        return project_board.kinds(project, [VIEW_AREA])

    body = view_body()
    with desktop['sessions'].begin() as db:
        keep = views.Keep('desktop', 'cafe', body, _result('17,50 €'), 'klick-0001', TILE, known)
        store.write(db, [keep])
    _sync(devices, monkeypatch, paired=False)
    return known, keep.id, views.version_id(body), keep.tile


def _marked_view(device, identity):
    from myai.base.database import ProjectTableResult, ProjectTableView

    with device['sessions']() as db:
        row = db.get(ProjectTableView, (device['owner'], 'cafe', identity))
        results = db.query(ProjectTableResult).filter_by(project_id='cafe', view_id=identity).count()
    return None if row is None else (row.current, results)


def _on_board(device, tile):
    from myai import project_workspace as shelf

    with device['sessions']() as db:
        project = db.query(Project).filter_by(id='cafe').one()
        return bool((shelf.board(project) or {}).get(tile, {}).get('on'))


@pytest.mark.parametrize('on_the_first', [True, False], ids=['deleted-on-the-keeper', 'deleted-on-the-other'])
def test_a_deleted_view_does_not_come_back_from_the_other_device(devices, monkeypatch, on_the_first):  # noqa: F811
    """Paket 15: „Löschen“ and „Rückgängig“ after „Auf die Pinnwand“ leave a mark; the other device, which still
    holds the view, takes the mark and does not send the view back (in either direction)."""
    from myai.tables import views

    known, identity, revision, tile = _view_world(devices, monkeypatch)
    phone, desktop = devices
    assert _marked_view(phone, identity) == (revision, 1) and _on_board(phone, tile)
    deleter = desktop if on_the_first else phone
    with deleter['sessions'].begin() as db:
        store.write(db, [views.Drop(deleter['owner'], 'cafe', identity, revision, known)])
    assert _marked_view(deleter, identity) == ('', 0) and not _on_board(deleter, tile)
    _sync(devices, monkeypatch)
    for device in devices:
        assert _marked_view(device, identity) == ('', 0), device['owner']
        assert not _on_board(device, tile)
    _sync(devices, monkeypatch)  # settled: neither side revives it
    assert all(_marked_view(device, identity) == ('', 0) for device in devices)


def test_undo_after_keeping_leaves_no_view_on_the_other_device_that_comes_back_unseen(devices, monkeypatch):  # noqa: F811
    from myai.tables import views

    known, identity, revision, tile = _view_world(devices, monkeypatch)
    phone, desktop = devices
    with desktop['sessions'].begin() as db:
        store.write(db, [views.Back('desktop', 'cafe', identity, revision, None, known)])
    _sync(devices, monkeypatch)
    assert _marked_view(phone, identity) == ('', 0) and not _on_board(phone, tile)
    assert _marked_view(desktop, identity) == ('', 0)


def test_a_view_kept_again_after_its_mark_is_alive_on_both(devices, monkeypatch):  # noqa: F811
    from myai.tables import views
    from test_table_views import TILE, _body as view_body, _result

    known, identity, revision, tile = _view_world(devices, monkeypatch)
    phone, desktop = devices
    with desktop['sessions'].begin() as db:
        store.write(db, [views.Drop('desktop', 'cafe', identity, revision, known)])
    _sync(devices, monkeypatch)
    with phone['sessions'].begin() as db:
        again = views.Keep('phone', 'cafe', view_body(), _result('17,50 €'), 'klick-0001', TILE, known)
        store.write(db, [again])
    assert again.id == identity and _marked_view(phone, identity) == (revision, 1)
    _sync(devices, monkeypatch)
    assert all(_marked_view(device, identity) == (revision, 1) for device in devices)
    assert _on_board(desktop, tile) and _on_board(phone, tile)


def test_a_view_kept_without_the_board_has_its_tile_name_and_no_tile_on_the_board(devices, monkeypatch):  # noqa: F811
    from myai.tables import views
    from test_table_views import TILE, _body as view_body, _result

    known, *_ = _view_world(devices, monkeypatch)
    phone, _ = devices
    body = view_body(titel='Nur im Dokument')
    with phone['sessions'].begin() as db:
        keep = views.Keep('phone', 'cafe', body, _result('4,00 €'), 'klick-0002', TILE, known, pin=False)
        store.write(db, [keep])
    assert keep.fresh and keep.tile and not _on_board(phone, keep.tile)
    assert _marked_view(phone, keep.id) == (views.version_id(body), 1)
    with phone['sessions'].begin() as db:  # the same click twice changes nothing and does not pin it
        again = views.Keep('phone', 'cafe', body, _result('4,00 €'), 'klick-0002', TILE, known, pin=False)
        store.write(db, [again])
    assert not again.fresh and not again.repinned and not _on_board(phone, keep.tile)


def _keeping(device, known, titel, pin=False):
    from myai.tables import views
    from test_table_views import TILE, _body as view_body, _result

    with device['sessions'].begin() as db:
        keep = views.Keep(device['owner'], 'cafe', view_body(titel=titel), _result('1,00 €'), f'klick-{titel}', TILE,
                          known, pin=pin)  # fmt: skip
        store.write(db, [keep])
    return keep


def _alive(device):
    from myai.base.database import ProjectTableView

    with device['sessions']() as db:
        return {row.id for row in db.query(ProjectTableView).filter_by(project_id='cafe') if row.current}


def test_a_full_project_keeps_nothing_more_and_no_view_goes_unseen(devices, monkeypatch):  # noqa: F811
    """Grenze sichtbar statt still löschen: bei der Höchstzahl wird eine weitere Ansicht abgelehnt (413, mit dem
    nächsten Schritt), auch eine ohne Kachel geht nicht heimlich; eine gelöschte macht wieder Platz."""
    from myai.tables import views
    from myai.tables.prepare import TableError

    known, identity, revision, _ = _view_world(devices, monkeypatch)
    _, desktop = devices
    monkeypatch.setattr(views, 'MAX_VIEWS', 3)
    mine = {identity, _keeping(desktop, known, 'Zwei').id, _keeping(desktop, known, 'Drei', pin=True).id}
    assert _alive(desktop) == mine
    with pytest.raises(TableError) as refused:
        _keeping(desktop, known, 'Vier')
    assert refused.value.status == 413 and str(refused.value) == views.FULL
    assert 'Alle Ansichten' in views.FULL and _alive(desktop) == mine, 'nothing was lost'
    with desktop['sessions'].begin() as db:
        store.write(db, [views.Drop('desktop', 'cafe', identity, revision, known)])
    assert _keeping(desktop, known, 'Vier').fresh and len(_alive(desktop)) == 3, 'the mark made room'


def test_a_project_full_of_bytes_keeps_nothing_more_and_no_view_goes_unseen(devices, monkeypatch):  # noqa: F811
    from myai.tables import views
    from myai.tables.prepare import TableError

    known, *_ = _view_world(devices, monkeypatch)
    _, desktop = devices
    with desktop['sessions']() as db:
        used = views._bytes(*views.state(db, 'desktop', 'cafe'))
    monkeypatch.setattr(views, 'MAX_PROJECT_BYTES', used + 100)
    before = _alive(desktop)
    with pytest.raises(TableError) as refused:
        _keeping(desktop, known, 'Noch eine')
    assert refused.value.status == 413 and str(refused.value) == views.FULL_BYTES
    assert 'Alle Ansichten' in views.FULL_BYTES and _alive(desktop) == before
