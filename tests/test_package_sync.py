"""Stored values of add-ons travel between devices. Synthetic data only."""

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

import copy  # noqa: E402
import itertools  # noqa: E402
import json  # noqa: E402
from datetime import datetime, timedelta  # noqa: E402
from random import Random  # noqa: E402
from time import monotonic, perf_counter  # noqa: E402

import pytest  # noqa: E402
from sqlalchemy import event, func, select  # noqa: E402

from myai.app import device_project_records as records  # noqa: E402
from myai.app import device_records, device_sync_operation as operation  # noqa: E402
from myai.app.device_sync_merge import digest  # noqa: E402
from myai.app.packages import data, data_sync  # noqa: E402
from myai.base import database  # noqa: E402
from myai.base.database import PackageData, PackageErased, PackageGrant, Project, ProjectSource  # noqa: E402
from test_device_attachment_sync import _exchange, _ref, devices  # noqa: E402,F401
from test_literature_sync import OLD, _watched  # noqa: E402
from test_package_data import projects  # noqa: E402,F401
from test_package_extensions import _refused, probe, world, seed_values, stand, count  # noqa: E402,F401

LATE = datetime(2099, 1, 1)
EARLY = datetime(2026, 1, 1)


def _project(device, name='Garten', identifier='garten', area=None):
    with device['sessions'].begin() as db:
        db.add(
            Project(id=identifier, owner=device['owner'], name=name, package_id=area, created_at=OLD, updated_at=OLD)
        )


def _put(device, key, value, project='garten', package='zaehler', at=None):
    with device['sessions'].begin() as db:
        current = data.stored(db, device['owner'], package, project)[0] or 1
        data.put(db, device['owner'], package, project, current, key, value)
        if at is not None:
            db.query(PackageData).filter_by(
                owner=device['owner'], package_id=package, project_id=project, key=key
            ).update({'changed_at': at})


def _held(device, project='garten', package='zaehler'):
    with device['sessions']() as db:
        return data.stored(db, device['owner'], package, project)


def _rows(device, model=PackageData, **where):
    with device['sessions']() as db:
        return db.execute(select(func.count()).select_from(model).filter_by(owner=device['owner'], **where)).scalar()


def _sync(devices, monkeypatch, paired=True):
    return _exchange(devices, {}, monkeypatch, paired=paired)


# Joining two states -------------------------------------------------------------------------------------------


def _state(groups=(), erased=()):
    state = {
        'erased': sorted([package, when] for package, when in erased),
        'groups': sorted(
            [package, version, sorted([key, value, when] for key, (value, when) in rows.items())]
            for package, version, rows in groups
        ),
    }
    return data_sync.normalize(state) if state['erased'] or state['groups'] else state


def _t(day, second=0):
    return (datetime(2026, 12, day) + timedelta(seconds=second)).isoformat()


def test_the_later_time_wins_per_key_and_nothing_is_deleted_for_being_missing():
    a = _state([('zaehler', 1, {'a': (1, _t(1)), 'b': (2, _t(5))})])
    b = _state([('zaehler', 1, {'b': (20, _t(6)), 'c': (3, _t(2))})])
    joined = data_sync.merge_states(a, b)
    assert joined == data_sync.merge_states(b, a)
    assert joined['groups'] == [['zaehler', 1, [['a', 1, _t(1)], ['b', 20, _t(6)], ['c', 3, _t(2)]]]]
    # Equal times: the written form of the value decides, the same on both devices.
    tie = [_state([('zaehler', 1, {'a': (value, _t(1))})]) for value in ('x', 'y')]
    assert data_sync.merge_states(*tie) == data_sync.merge_states(*reversed(tie))
    assert data_sync.merge_states(*tie)['groups'][0][2] == [['a', 'y', _t(1)]]
    # 1 and true are different values.
    flags = [_state([('zaehler', 1, {'a': (value, _t(1))})]) for value in (1, True)]
    assert data_sync.merge_states(*flags) == data_sync.merge_states(*reversed(flags))


def test_the_higher_data_version_wins_as_a_whole_and_older_values_are_not_mixed_in():
    old = _state([('zaehler', 1, {'a': (1, _t(9)), 'b': (2, _t(9))})])
    new = _state([('zaehler', 2, {'a': (10, _t(1))})])
    joined = data_sync.merge_states(old, new)
    assert joined == data_sync.merge_states(new, old)
    assert joined['groups'] == [['zaehler', 2, [['a', 10, _t(1)]]]]
    # Two groups of different add-ons never touch each other.
    other = _state([('anderes', 1, {'x': (5, _t(1))})])
    assert [group[0] for group in data_sync.merge_states(old, data_sync.merge_states(new, other))['groups']] == [
        'anderes',
        'zaehler',
    ]


def test_a_deletion_mark_removes_what_is_not_newer_and_keeps_what_is():
    values = _state([('zaehler', 1, {'a': (1, _t(1)), 'b': (2, _t(5)), 'c': (3, _t(9))})])
    mark = _state(erased=[('zaehler', _t(5))])
    joined = data_sync.merge_states(values, mark)
    assert joined == data_sync.merge_states(mark, values)
    assert joined['erased'] == [['zaehler', _t(5)]] and joined['groups'] == [['zaehler', 1, [['c', 3, _t(9)]]]]
    # A mark that covers every value of the higher version leaves the lower version standing.
    both = data_sync.merge_states(
        _state([('zaehler', 2, {'a': (7, _t(2))})]), _state([('zaehler', 1, {'a': (1, _t(7))})])
    )
    assert both['groups'][0][1] == 2
    covered = data_sync.merge_states(both, mark)
    assert covered['groups'] == []
    # The later of two marks counts; marks of other add-ons do not.
    assert data_sync.merge_states(mark, _state(erased=[('zaehler', _t(3)), ('anderes', _t(8))]))['erased'] == [
        ['anderes', _t(8)],
        ['zaehler', _t(5)],
    ]


def test_joining_is_the_same_on_both_devices_in_whatever_order_and_settles():
    rng = Random(12)

    def random_state():
        groups = []
        for package in rng.sample(['alpha', 'beta', 'gamma'], rng.randint(0, 3)):
            keys = rng.sample(['a', 'b', 'c', 'd'], rng.randint(1, 4))
            rows = {key: (rng.choice([1, 2, 'x', True, None]), _t(rng.randint(1, 9))) for key in keys}
            groups.append((package, rng.randint(1, 2), rows))
        erased = [
            (package, _t(rng.randint(1, 9))) for package in rng.sample(['alpha', 'beta', 'gamma'], rng.randint(0, 2))
        ]
        return _state(groups, erased)

    states = [random_state() for _ in range(40)]
    for a, b in itertools.permutations(states[:12], 2):
        joined = data_sync.merge_states(a, b)
        assert joined == data_sync.merge_states(b, a)
        assert data_sync.merge_states(joined, a) == joined == data_sync.merge_states(joined, b)
        assert data_sync.is_empty(joined) or data_sync.normalize(copy.deepcopy(joined)) == joined
    # Devices that meet in pairs, one after the other, end with the same state, whoever starts.
    for _ in range(60):
        three = rng.sample(states, 3)
        ends = set()
        for order in itertools.permutations(range(3)):
            held = list(three)
            for first, second in ((order[0], order[1]), (order[1], order[2]), (order[0], order[1])):
                held[first] = held[second] = data_sync.merge_states(held[first], held[second])
            for first, second in ((0, 1), (1, 2), (0, 2), (0, 1)):
                held[first] = held[second] = data_sync.merge_states(held[first], held[second])
            assert held[0] == held[1] == held[2]
            ends.add(json.dumps(held[0], sort_keys=True))
        assert ends, 'the three devices agree after every order of meeting'


# What is refused ---------------------------------------------------------------------------------------------


def _good():
    return {
        'erased': [['anderes', _t(2)]],
        'groups': [['zaehler', 1, [['a', {'n': 1}, _t(1)], ['b', 'zwei', _t(1)]]]],
    }


def _edit(change):
    def edited(value):
        change(value)
        return value

    return edited


@pytest.mark.parametrize(
    'broken',
    [
        _edit(lambda v: v.update(token='geheim')),
        _edit(lambda v: v.pop('erased')),
        _edit(lambda v: (v.update(erased=[]), v.update(groups=[]))),
        _edit(lambda v: v.update(groups='alles')),
        _edit(lambda v: v['groups'][0][2][0].__setitem__(0, 'Gross')),
        _edit(lambda v: v['groups'][0][2][0].__setitem__(0, 'a' * 33)),
        _edit(lambda v: v['groups'][0][2][0].__setitem__(0, 7)),
        _edit(lambda v: v['groups'][0][2][0].__setitem__(1, 'x' * data.MAX_VALUE_BYTES)),
        _edit(lambda v: v['groups'][0][2][0].__setitem__(1, float('nan'))),
        _edit(lambda v: v['groups'][0][2][0].__setitem__(1, float('inf'))),
        _edit(lambda v: v['groups'][0][2][0].__setitem__(2, 'gestern')),
        _edit(lambda v: v['groups'][0][2][0].__setitem__(2, '2026-12-01 10:00:00')),
        _edit(lambda v: v['groups'][0][2][0].__setitem__(2, '2026-12-01T10:00:00+00:00')),
        _edit(lambda v: v['groups'][0][2][0].__setitem__(2, '1999-12-31T23:59:59')),
        _edit(lambda v: v['groups'][0][2][0].__setitem__(2, '9999-12-31T23:59:59')),
        _edit(lambda v: v['groups'][0][2][0].__setitem__(2, 5)),
        _edit(lambda v: v['groups'][0][2].append(list(v['groups'][0][2][0]))),
        _edit(lambda v: v['groups'][0][2].reverse()),
        _edit(lambda v: v['groups'][0][2][0].append('mehr')),
        _edit(lambda v: v['groups'][0].__setitem__(1, 0)),
        _edit(lambda v: v['groups'][0].__setitem__(1, True)),
        _edit(lambda v: v['groups'][0].__setitem__(1, data.MAX_DATA_VERSION + 1)),
        _edit(lambda v: v['groups'][0].__setitem__(1, 1.0)),
        _edit(lambda v: v['groups'][0].__setitem__(2, [])),
        _edit(
            lambda v: v['groups'][0].__setitem__(
                2, [[f'k{i:05}'.replace('0', 'a'), 1, _t(1)] for i in range(data.MAX_KEYS + 1)]
            )
        ),
        _edit(lambda v: v['groups'][0].__setitem__(0, 'Zaehler')),
        _edit(lambda v: v['groups'][0].__setitem__(0, '../addon-x')),
        _edit(lambda v: v['groups'][0].__setitem__(0, 'z' * 49)),
        _edit(lambda v: v['groups'].append(copy.deepcopy(v['groups'][0]))),
        _edit(lambda v: v['groups'].insert(0, ['zzz', 1, [['a', 1, _t(1)]]])),
        _edit(lambda v: v['erased'].append(['anderes', _t(3)])),
        _edit(lambda v: v['erased'].insert(0, ['zzz', _t(3)])),
        _edit(lambda v: v['erased'][0].__setitem__(1, 'gestern')),
        _edit(lambda v: v['erased'].__setitem__(0, ['Anderes', _t(3)])),
        _edit(
            lambda v: v.update(
                erased=[[f'p{chr(97 + i // 26)}{chr(97 + i % 26)}', _t(1)] for i in range(data.MAX_ERASED + 1)]
            )
        ),
        _edit(
            lambda v: v.update(
                groups=[
                    [f'p{chr(97 + i // 26)}{chr(97 + i % 26)}', 1, [['a', 1, _t(1)]]]
                    for i in range(data_sync.MAX_GROUPS + 1)
                ]
            )
        ),
    ],
)
def test_values_this_program_would_not_have_written_are_refused(broken):
    assert data_sync.normalize(_good()) == _good()
    value = broken(_good())
    with pytest.raises(ValueError):
        data_sync.normalize(value)
    record = {'id': 'garten', 'kind': 'project', 'values': _project_values(value)}
    with pytest.raises(ValueError):
        records.normalize(record)


def _project_values(packages=None):
    values = {
        'name': 'Garten',
        'instructions': '',
        'context': '',
        'created_at': '2025-01-02T03:04:05',
        'updated_at': '2025-01-02T03:04:05',
        'sources': [],
    }
    if packages is not None:
        values[records.PACKAGES] = packages
    return values


def test_packages_travel_outside_the_project_hash():
    plain = {'id': 'garten', 'kind': 'project', 'values': _project_values()}
    packed = {'id': 'garten', 'kind': 'project', 'values': _project_values(_good())}
    assert records.normalize(packed) == packed
    assert digest(packed) == digest(plain)
    packet = {
        'version': 50,
        'records': [packed],
        'excluded': 0,
        'blocked': [],
        'baseline': [],
        'pending': None,
        device_records.CHAT_BASES: [],
    }
    assert device_records.normalize_packet(packet)['records'] == [packed]
    broken = copy.deepcopy(packed)
    broken['values'][records.PACKAGES]['groups'][0][2][0][0] = 'Gross'
    with pytest.raises(ValueError):
        device_records.normalize_packet({**packet, 'records': [broken]})


def test_values_for_a_project_that_is_not_the_persons_or_not_valid_are_never_stored(devices):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _project(phone, 'Beet', 'beet')
    with phone['sessions'].begin() as db:
        db.add(Project(id='fremd', owner='someone', name='Fremd'))
    good = data_sync.normalize(_good())
    for project, owner in (('fremd', 'phone'), ('unbekannt', 'phone'), ('beet', 'desktop')):
        with phone['sessions'].begin() as db:
            assert data_sync.merge_into(db, owner, project, good) == set()
    assert _rows(phone) == 0 and _rows(phone, PackageErased) == 0
    remote = {'records': [{'kind': 'project', 'id': 'beet', 'values': {'packages': {**_good(), 'extra': 1}}}]}
    operation._take_packages(phone['sessions'], 'phone', remote)
    assert _rows(phone) == 0 and _rows(phone, PackageErased) == 0
    remote['records'][0]['values']['packages'] = _good()
    operation._take_packages(phone['sessions'], 'phone', remote)
    assert _held(phone, 'beet') == (1, {'a': {'n': 1}, 'b': 'zwei'}) and _rows(phone, PackageErased) == 1


# Two devices ---------------------------------------------------------------------------------------------------


def test_two_devices_change_different_keys_and_both_end_with_both(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _put(desktop, 'a', 1)
    _put(desktop, 'b', 2)
    states = _sync(devices, monkeypatch, paired=False)
    assert all(state['result']['conflicts'] == 0 for state in states)
    assert _held(phone) == _held(desktop) == (1, {'a': 1, 'b': 2})
    with phone['sessions']() as db:
        assert db.get(PackageData, ('phone', 'zaehler', 'garten', 'a')).owner == 'phone', 'stored under its own account'
    _put(phone, 'c', {'liste': [1, 2.5, None]})
    _put(desktop, 'b', 20)
    states = _sync(devices, monkeypatch)
    assert all(state['result']['conflicts'] == 0 for state in states)
    expected = (1, {'a': 1, 'b': 20, 'c': {'liste': [1, 2.5, None]}})
    assert _held(phone) == _held(desktop) == expected
    # Nothing left to exchange, and the project itself never became a conflict.
    states = _sync(devices, monkeypatch)
    assert _held(phone) == _held(desktop) == expected


def test_for_the_same_key_the_later_change_wins_on_both_devices(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _put(desktop, 'a', 1)
    _sync(devices, monkeypatch, paired=False)
    _put(phone, 'a', 'vom Handy')
    _put(desktop, 'a', 'vom PC', at=LATE)
    _sync(devices, monkeypatch)
    assert _held(phone) == _held(desktop) == (1, {'a': 'vom PC'})
    # A change made afterwards wins although this clock is far behind the time of the earlier one: a new value is
    # always stamped later than the value it replaces.
    _put(phone, 'a', 'danach am Handy')
    _sync(devices, monkeypatch)
    assert _held(desktop) == _held(phone) == (1, {'a': 'danach am Handy'})


def test_the_higher_data_version_wins_as_a_whole_on_both_devices(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _sync(devices, monkeypatch, paired=False)
    with desktop['sessions'].begin() as db:
        data.put(db, 'desktop', 'zaehler', 'garten', 2, 'a', 10)
    _put(phone, 'b', 2)
    _put(phone, 'c', 3, at=LATE)  # a newer value of the old version on the other device
    _sync(devices, monkeypatch)
    assert _held(phone) == _held(desktop) == (2, {'a': 10})
    _sync(devices, monkeypatch)
    assert _held(phone) == _held(desktop) == (2, {'a': 10})


def test_a_comparison_provider_deleted_on_one_device_stays_deleted_on_the_other(devices, monkeypatch):  # noqa: F811
    """Paket 16a: der Vergleich der Nachbarn besteht aus Schlüsseln der Paketdaten (a-…, s-…, z-…); ein gelöschter
    Anbieter (er und seine Felder leer gestempelt) bleibt auf dem zweiten Gerät gelöscht, auch wenn dieses das Feld
    vorher noch einmal geändert hat; ein Anbieter, den nur das zweite Gerät hat, bleibt."""
    phone, desktop = devices
    _project(desktop, 'Café am Markt', 'cafe', area='beispiel')
    lindner = {'n': 'Café Lindner', 'l': 'https://lindner.example/', 'o': 1}
    haas = {'n': 'Café Haas', 'o': 2}
    preis = {'n': 'Preis', 'b': 'Kleines Frühstück', 'o': 1}
    feld = {
        'w': '6,50 €',
        'k': 'beleg',
        'q': {'von': 'hand', 'url': 'https://lindner.example/karte', 'abruf': '2026-12-14'},
    }
    for key, value in (('a-lindn', lindner), ('a-haas1', haas), ('s-preis', preis), ('z-lindn-preis', feld)):
        _put(desktop, key, value, project='cafe', package='beispiel')
    _sync(devices, monkeypatch, paired=False)
    assert _held(phone, 'cafe', 'beispiel') == _held(desktop, 'cafe', 'beispiel')
    assert set(_held(phone, 'cafe', 'beispiel')[1]) == {'a-lindn', 'a-haas1', 's-preis', 'z-lindn-preis'}
    # Das Handy nimmt Café Lindner weg (er und sein Feld); der PC ändert das Feld noch, ohne es zu wissen.
    for key in ('z-lindn-preis', 'a-lindn'):
        _put(phone, key, None, project='cafe', package='beispiel')
    _put(desktop, 'z-lindn-preis', {**feld, 'w': '6,60 €'}, project='cafe', package='beispiel', at=EARLY)
    _put(desktop, 'a-neu01', {'n': 'Moll', 'o': 3}, project='cafe', package='beispiel')
    for _again in range(2):
        _sync(devices, monkeypatch)
        for device in (phone, desktop):
            alive = {key: value for key, value in _held(device, 'cafe', 'beispiel')[1].items() if value is not None}
            assert set(alive) == {'a-haas1', 's-preis', 'a-neu01'}, 'Café Lindner bleibt gelöscht, Moll kommt dazu'
        assert _held(phone, 'cafe', 'beispiel') == _held(desktop, 'cafe', 'beispiel')


def test_an_ad_and_its_picture_file_reach_the_other_device_and_leave_it_when_taken_away(devices, monkeypatch):  # noqa: F811
    """Paket 16b: eine Anzeige der Nachbarschaft ist ein Schlüssel der Paketdaten (m-…), ihr Bild eine Datei des Vorhabens ohne
    Text; beides reist mit dem Vorhaben, das Bild mit seinen Bytes, und geht auch wieder weg."""
    import base64

    phone, desktop = devices
    png = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
    )
    ident = 'a' * 32 + '.png'
    ref = {**_ref(ident, png), 'name': 'bild.png', 'mime': 'image/png'}
    assert phone['uploads'].import_file('phone', ref, png)
    _project(phone, 'Café am Markt', 'cafe', area='beispiel')
    with phone['sessions'].begin() as db:
        db.add(ProjectSource(id='bild-quelle', project_id='cafe', kind='file', reference=ident, title='bild.png',
                             content='', attachment=ref, truncated=False))  # fmt: skip
    anzeige = {'a': 'a-lindn', 'w': 'Brunch am Bahnhof', 'b': ident, 'k': 'beleg',
               'q': {'von': 'hand', 'herkunft': 'Haltestelle Bahnhof', 'abruf': '2026-12-10'}}  # fmt: skip
    _put(phone, 'a-lindn', {'n': 'Café Lindner', 'o': 1}, project='cafe', package='beispiel')
    _put(phone, 'm-bahnh', anzeige, project='cafe', package='beispiel')
    _sync(devices, monkeypatch, paired=False)
    assert desktop['uploads'].read('desktop', ref) == png
    with desktop['sessions']() as db:
        quelle = db.get(ProjectSource, 'bild-quelle')
        assert (quelle.content, quelle.attachment['mime'], quelle.reference) == ('', 'image/png', ident)
    assert _held(desktop, 'cafe', 'beispiel')[1]['m-bahnh'] == anzeige
    # Die Anzeige wird auf dem PC geändert, das Bild auf dem Handy aus dem Vorhaben genommen: beides kommt an.
    _put(desktop, 'm-bahnh', {**anzeige, 'w': 'Brunch jeden Tag'}, project='cafe', package='beispiel', at=LATE)
    with phone['sessions'].begin() as db:
        db.delete(db.get(ProjectSource, 'bild-quelle'))
    for _again in range(2):
        _sync(devices, monkeypatch)
    assert _held(phone, 'cafe', 'beispiel')[1]['m-bahnh']['w'] == 'Brunch jeden Tag'
    with desktop['sessions']() as db:
        assert db.get(ProjectSource, 'bild-quelle') is None
    # Die Anzeige wird auf dem Handy entfernt (leer gestempelt) und bleibt auf dem PC entfernt.
    _put(phone, 'm-bahnh', None, project='cafe', package='beispiel', at=LATE + timedelta(days=1))
    for _again in range(2):
        _sync(devices, monkeypatch)
    assert _held(desktop, 'cafe', 'beispiel')[1].get('m-bahnh') is None


def test_a_deletion_reaches_the_other_device_and_nothing_brings_the_values_back(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _project(desktop, 'Beet', 'beet')
    for key, value in (('a', 1), ('b', 2)):
        _put(desktop, key, value)
        _put(desktop, key, value, project='beet')
    _put(desktop, 'a', 5, package='anderes')
    _sync(devices, monkeypatch, paired=False)
    assert _rows(phone) == 5
    # The phone writes a value the desktop does not know yet; then the desktop deletes everything of „zaehler“.
    _put(phone, 'unterwegs', 9)
    with desktop['sessions'].begin() as db:
        erased = data.erase(db, 'desktop', 'zaehler')
    assert len(erased) == 4
    _sync(devices, monkeypatch)
    for device in (phone, desktop):
        assert _held(device) == (None, {}) and _held(device, 'beet') == (None, {})
        assert _held(device, package='anderes') == (1, {'a': 5}), 'only the add-on that was deleted'
        assert _rows(device, PackageErased) == 1
    for _again in range(2):
        _sync(devices, monkeypatch)
        assert _held(phone) == _held(desktop) == (None, {}) and _rows(desktop) == _rows(phone) == 1
    # What is stored after the deletion stays, on both devices.
    _put(phone, 'neu', 1)
    _sync(devices, monkeypatch)
    assert _held(phone) == _held(desktop) == (1, {'neu': 1})


def test_a_device_that_was_away_cannot_bring_deleted_values_back(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _put(desktop, 'a', 1)
    _sync(devices, monkeypatch, paired=False)
    with desktop['sessions'].begin() as db:
        data.erase(db, 'desktop', 'zaehler')
    # The phone knows nothing of it and keeps working on an old value; its time is before the deletion.
    _put(phone, 'a', 2, at=EARLY)
    _put(phone, 'b', 3, at=EARLY)
    for _again in range(2):
        _sync(devices, monkeypatch)
        assert _held(phone) == _held(desktop) == (None, {})
    # A value the phone wrote after the deletion survives it, and the deletion mark does not hide it.
    _put(phone, 'c', 4, at=LATE)
    _sync(devices, monkeypatch)
    assert _held(phone) == _held(desktop) == (1, {'c': 4})


def _erase_held(device, package='zaehler'):
    """A deletion as the page makes it: held on this device while „Rückgängig“ is possible."""
    with device['sessions'].begin() as db:
        return data.erase(db, device['owner'], package, monotonic() + 600)


def _restore(device, rows, package='zaehler'):
    with device['sessions'].begin() as db:
        return data.restore(db, device['owner'], package, rows)


def _marks(device):
    with device['sessions']() as db:
        return data.marks(db, device['owner'])


def test_a_held_deletion_and_its_undo_keep_a_value_only_the_other_device_has(devices, monkeypatch):  # noqa: F811
    """H5: deleted and undone before the time is up; a sync in between deletes nothing on the other device."""
    phone, desktop = devices
    _project(desktop)
    _put(desktop, 'a', 1)
    _sync(devices, monkeypatch, paired=False)
    _put(phone, 'b', 2)  # only the phone has it, older than the deletion
    erased = _erase_held(desktop)
    assert _held(desktop) == (None, {})
    for _again in range(2):  # a sync while the deletion can still be undone
        _sync(devices, monkeypatch)
        assert _held(phone) == (1, {'a': 1, 'b': 2}), 'nothing deleted there yet'
        assert _held(desktop) == (None, {}), 'still deleted here'
        assert _marks(phone) == {}
    assert _restore(desktop, erased) == 1
    assert _marks(desktop) == {}, 'no mark is left of an undone deletion'
    for _again in range(2):
        _sync(devices, monkeypatch)
        assert _held(phone) == _held(desktop) == (1, {'a': 1, 'b': 2})
    # The other way round: the phone deletes and undoes, the desktop keeps what only it has.
    _put(desktop, 'c', 3)
    erased = _erase_held(phone)
    _sync(devices, monkeypatch)
    assert _held(desktop) == (1, {'a': 1, 'b': 2, 'c': 3}) and _held(phone) == (None, {})
    assert _restore(phone, erased) == 2
    _sync(devices, monkeypatch)
    assert _held(phone) == _held(desktop) == (1, {'a': 1, 'b': 2, 'c': 3})


def test_an_undo_keeps_an_earlier_real_deletion_in_force(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _put(desktop, 'alt', 0)
    _sync(devices, monkeypatch, paired=False)
    with desktop['sessions'].begin() as db:
        data.erase(db, 'desktop', 'zaehler')  # a real deletion: it reaches the phone
    _sync(devices, monkeypatch)
    earlier = _marks(desktop)['zaehler']
    assert _marks(phone) == {'zaehler': earlier} and _held(phone) == (None, {})
    _put(desktop, 'a', 1)
    _sync(devices, monkeypatch)
    _put(phone, 'b', 2)
    _put(phone, 'vorher', 9, at=EARLY)  # from before the real deletion: it stays gone
    erased = _erase_held(desktop)
    _sync(devices, monkeypatch)
    assert _marks(phone) == {'zaehler': earlier}, 'the held deletion did not travel'
    assert _restore(desktop, erased) == 1
    assert _marks(desktop) == {'zaehler': earlier}
    for _again in range(2):
        _sync(devices, monkeypatch)
        assert _held(phone) == _held(desktop) == (1, {'a': 1, 'b': 2})
        assert _marks(phone) == _marks(desktop) == {'zaehler': earlier}


def test_a_deletion_from_the_other_device_while_held_stays_in_force_after_the_undo(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _put(desktop, 'a', 1, at=EARLY)
    _sync(devices, monkeypatch, paired=False)
    erased = _erase_held(desktop)
    with phone['sessions'].begin() as db:
        data.erase(db, 'phone', 'zaehler')  # the phone deletes as well, for real
    _put(phone, 'b', 2, at=LATE)  # and writes again afterwards
    _sync(devices, monkeypatch)
    assert _held(desktop) == (1, {'b': 2})
    with pytest.raises(data.DataError):
        _restore(desktop, erased)  # newer values arrived: nothing comes back
    phone_mark = _marks(phone)['zaehler']
    _put(desktop, 'b', 2)
    with desktop['sessions'].begin() as db:
        db.query(PackageData).filter_by(owner='desktop').delete()
    assert _restore(desktop, erased) == 0, 'what the other device deleted stays deleted'
    assert _marks(desktop) == {'zaehler': phone_mark}


def test_a_held_deletion_reaches_the_other_device_once_the_undo_is_over_or_after_a_restart(  # noqa: F811
    devices, monkeypatch
):
    phone, desktop = devices
    _project(desktop)
    _put(desktop, 'a', 1)
    _sync(devices, monkeypatch, paired=False)
    _put(phone, 'b', 2)
    _erase_held(desktop)
    _sync(devices, monkeypatch)
    assert _held(phone) == (1, {'a': 1, 'b': 2})
    later = monotonic() + 600 + data.GRACE
    monkeypatch.setattr(data, 'monotonic', lambda: later)  # the time for „Rückgängig“ is over
    for _again in range(2):
        _sync(devices, monkeypatch)
        assert _held(phone) == _held(desktop) == (None, {})
    monkeypatch.undo()
    # A restart ends the hold (and the undo with it): the deletion travels.
    _put(phone, 'c', 3, at=EARLY)
    _put(desktop, 'd', 4)
    _erase_held(desktop)
    monkeypatch.setattr(data, '_BOOT', 'neu')
    _sync(devices, monkeypatch)
    assert _held(phone) == _held(desktop) == (None, {})


def _undo_in(projects, owner='alice', package='zaehler', rows=None):  # noqa: F811
    """„Rückgängig“ as the page sends it, in its own session and transaction."""
    with projects.begin() as db:
        return data.restore(db, owner, package, rows)


@pytest.mark.parametrize('after', [1, 2, 3, 4, 5, 6])
def test_an_undo_while_the_values_are_being_sent_never_sends_the_mark_with_the_values_back(  # noqa: F811
    projects, after
):
    """The undo lands after any read of the export (WAL: it need not wait for the export): what is sent never
    deletes what came back."""
    with projects() as db:
        db.connection().exec_driver_sql('PRAGMA journal_mode=WAL')
    with projects.begin() as db:
        data.put(db, 'alice', 'zaehler', 'garden', 1, 'a', 1)
        rows = data.erase(db, 'alice', 'zaehler', monotonic() + 600)
    engine = projects.kw['bind']
    seen = []

    def undo_now(conn, cursor, statement, *args):
        if 'package_' in statement and conn.info.get('export'):
            seen.append(statement)
            if len(seen) == after:
                assert _undo_in(projects, rows=rows) == 1

    event.listen(engine, 'after_cursor_execute', undo_now)
    try:
        with projects() as db:
            db.connection().info['export'] = True
            sent = data_sync.state(db, 'alice', 'garden')
            db.connection().info['export'] = False
    finally:
        event.remove(engine, 'after_cursor_execute', undo_now)
    if len(seen) < after:
        assert _undo_in(projects, rows=rows) == 1  # after the export
    if not data_sync.is_empty(sent):
        with projects.begin() as db:
            data_sync.merge_into(db, 'alice', 'garden', sent)
    with projects() as db:
        assert data.stored(db, 'alice', 'zaehler', 'garden') == (1, {'a': 1}), sent


def test_a_mark_heard_in_a_join_that_is_rolled_back_does_not_change_the_undo(projects):  # noqa: F811
    with projects.begin() as db:
        data.put(db, 'alice', 'zaehler', 'garden', 1, 'a', 1)
        rows = data.erase(db, 'alice', 'zaehler', monotonic() + 600)
    incoming = {'erased': [['zaehler', LATE.isoformat()]], 'groups': []}
    with pytest.raises(RuntimeError), projects.begin() as db:
        data_sync.merge_into(db, 'alice', 'garden', incoming)
        raise RuntimeError('the join is not saved')
    assert _undo_in(projects, rows=rows) == 1
    with projects() as db:
        assert data.stored(db, 'alice', 'zaehler', 'garden') == (1, {'a': 1})
        assert data.marks(db, 'alice') == {}


def test_replacing_a_held_deletion_limits_final_marks_immediately(projects, monkeypatch):  # noqa: F811
    monkeypatch.setattr(data, 'MAX_ERASED', 1)
    with projects.begin() as db:
        data.put(db, 'alice', 'alt', 'garden', 1, 'a', 1)
        data.erase(db, 'alice', 'alt')
        data.put(db, 'alice', 'neu', 'garden', 1, 'a', 2)
        data.erase(db, 'alice', 'neu', monotonic() + 600)
        first = data.marks(db, 'alice')['neu']
        data.put(db, 'alice', 'neu', 'garden', 1, 'a', 3)
        rows = data.erase(db, 'alice', 'neu', monotonic() + 600)
        assert data.final_marks(db, 'alice') == data.shared_marks(db, 'alice') == {'neu': first}
        assert data.restore(db, 'alice', 'neu', rows) == 1
        assert data.stored(db, 'alice', 'neu', 'garden') == (1, {'a': 3})


def test_a_held_deletion_pushes_no_older_mark_out_and_its_undo_keeps_all_fifty(projects, monkeypatch):  # noqa: F811
    with projects.begin() as db:
        for number in range(data.MAX_ERASED):
            data.put(db, 'alice', f'p{number:03}', 'garden', 1, 'a', 1)
            data.erase(db, 'alice', f'p{number:03}')
        before = data.marks(db, 'alice')
        data.put(db, 'alice', 'neu', 'garden', 1, 'a', 1)
    with projects.begin() as db:
        rows = data.erase(db, 'alice', 'neu', monotonic() + 600)
    with projects() as db:
        assert data_sync.state(db, 'alice', 'garden')['erased'] == [
            [package, when.isoformat()] for package, when in sorted(before.items())
        ], 'the other devices keep getting all fifty'
    incoming = {'erased': [], 'groups': [['anderes', 1, [['x', 1, _t(1)]]]]}
    with projects.begin() as db:
        data_sync.merge_into(db, 'alice', 'garden', incoming)  # a sync while held
    assert _undo_in(projects, package='neu', rows=rows) == 1
    with projects() as db:
        assert data.marks(db, 'alice') == before
        assert data.stored(db, 'alice', 'neu', 'garden') == (1, {'a': 1})
    # Not undone: once final the new mark travels and the oldest one goes, here and in what is sent.
    with projects.begin() as db:
        data.erase(db, 'alice', 'neu', monotonic() + 600)
    later = monotonic() + 600 + data.GRACE
    monkeypatch.setattr(data, 'monotonic', lambda: later)
    with projects() as db:
        shared = data.shared_marks(db, 'alice')
    assert len(shared) == data.MAX_ERASED and 'neu' in shared and 'p000' not in shared
    with projects.begin() as db:
        data_sync.merge_into(db, 'alice', 'garden', incoming)
    with projects() as db:
        assert data.final_marks(db, 'alice') == data.marks(db, 'alice') == shared


def test_a_project_without_any_add_on_values_does_not_wait(projects):  # noqa: F811
    waiting = set()
    with projects() as db:
        found, _ = records.export_with_blocked(db, 'alice', limit=100, packages_waiting=waiting)
    assert waiting == set() and all(records.PACKAGES not in record['values'] for record in found)


def test_merging_two_large_sets_of_different_keys_drops_none_of_them():
    each = data.MAX_KEYS * 3 // 5
    a = _state([('zaehler', 1, {f'pc{i}': (i, _t(1)) for i in range(each)})])
    b = _state([('zaehler', 1, {f'handy{i}': (i, _t(2)) for i in range(each)})])
    joined = data_sync.merge_states(a, b)
    assert joined == data_sync.merge_states(b, a) and len(joined['groups'][0][2]) == 2 * each


def _fill_group(device, values, project='garten'):
    with device['sessions'].begin() as db:
        db.query(PackageData).filter_by(owner=device['owner'], package_id='zaehler', project_id=project).delete()
        seed_values(db, device['owner'], 'zaehler', project, 1, values)


def test_values_too_many_together_stay_apart_on_both_devices_and_are_named(devices, monkeypatch):  # noqa: F811
    """Each three fifths of the limit, and one less than the limit + 2 different keys; nothing is lost, the device view names the project."""
    phone, desktop = devices
    _project(desktop, 'Café am Markt')
    _project(desktop, 'Beet', 'beet')
    _sync(devices, monkeypatch, paired=False)
    each, full = data.MAX_KEYS * 3 // 5, data.MAX_KEYS
    pc = {f'pc{i}': i for i in range(each)}
    handy = {f'handy{i}': i for i in range(each)}
    _fill_group(desktop, pc)
    _fill_group(phone, handy)
    for _again in range(2):
        states = _sync(devices, monkeypatch)
        assert _held(desktop) == (1, pc) and _held(phone) == (1, handy)
        assert [state['result'].get('packages_crowded') for state in states] == [['Café am Markt']] * 2
    # Fewer on one device: the two join, and the notice is gone.
    _fill_group(phone, {key: handy[key] for key in list(handy)[: full - each]})
    states = _sync(devices, monkeypatch)
    assert _held(desktop) == _held(phone) and len(_held(phone)[1]) == full
    assert all('packages_crowded' not in state['result'] for state in states)
    # One less than the limit + 2: both devices hold the same keys, each adds one more of its own.
    _fill_group(desktop, {f'k{i}': i for i in range(full - 1)}, 'beet')
    _sync(devices, monkeypatch)
    assert len(_held(phone, 'beet')[1]) == full - 1
    _put(desktop, 'nur-pc', 1, project='beet')
    _put(phone, 'nur-handy', 1, project='beet')
    states = _sync(devices, monkeypatch)
    assert [state['result'].get('packages_crowded') for state in states] == [['Beet']] * 2
    assert 'nur-pc' in _held(desktop, 'beet')[1] and 'nur-handy' in _held(phone, 'beet')[1]
    assert len(_held(desktop, 'beet')[1]) == len(_held(phone, 'beet')[1]) == full


def test_a_deleted_project_takes_its_values_along_on_the_other_device(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _project(desktop, 'Beet', 'beet')
    _put(desktop, 'a', 1)
    _put(desktop, 'a', 2, project='beet')
    _sync(devices, monkeypatch, paired=False)
    assert _held(phone) == (1, {'a': 1})
    with desktop['sessions'].begin() as db:
        data.forget_project(db, 'desktop', 'garten')
        db.delete(db.get(Project, 'garten'))
    _put(phone, 'b', 3)  # the phone stored a value meanwhile; the project is deleted all the same
    _sync(devices, monkeypatch)
    with phone['sessions']() as db:
        assert db.get(Project, 'garten') is None
    assert _rows(phone, project_id='garten') == _rows(desktop, project_id='garten') == 0
    assert _held(phone, 'beet') == _held(desktop, 'beet') == (1, {'a': 2})
    # Nothing creates the project again from values that arrive late.
    _sync(devices, monkeypatch)
    with phone['sessions']() as db:
        assert db.get(Project, 'garten') is None


def test_a_device_without_the_add_on_stores_the_values_and_reads_them_after_installing_it(  # noqa: F811
    devices, monkeypatch, world, projects
):
    phone, desktop = devices
    _project(desktop, area='test')
    for key, value in (('a', 4), ('b', 5)):
        _put(desktop, key, value, package='test')
    _sync(devices, monkeypatch, paired=False)
    assert _held(phone, package='test') == (1, {'a': 4, 'b': 5})
    monkeypatch.setattr(database, 'SessionLocal', phone['sessions'])
    assert world.store.load('test') is None
    _refused(409, stand, world.use, 'phone', 'test', 'garten')  # not installed here
    assert world.use.entries('phone')[0] == {'id': 'test', 'entries': 2, 'projects': 1}
    world.put()
    world.use.grant('phone', 'test', 1, True)
    assert stand(world.use, 'phone', 'test', 'garten') == {'a': 4, 'b': 5}
    assert count(world.use, 'phone', 'test', 'garten', 1, 'a') == {'a': 5, 'b': 5}
    _sync(devices, monkeypatch)
    assert _held(desktop, package='test') == (1, {'a': 5, 'b': 5})


def test_permissions_never_travel(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _put(desktop, 'a', 1)
    with desktop['sessions'].begin() as db:
        token = data.allow(db, 'desktop', 'zaehler', 3)[1]
        (record,), _ = records.export_with_blocked(db, 'desktop', limit=10)
    assert token not in json.dumps(record) and 'grant' not in json.dumps(record)
    _sync(devices, monkeypatch, paired=False)
    _sync(devices, monkeypatch)
    assert _held(phone) == (1, {'a': 1})
    assert _rows(phone, PackageGrant) == 0 and _rows(desktop, PackageGrant) == 1
    with phone['sessions'].begin() as db:
        data.allow(db, 'phone', 'zaehler', 1)
    _sync(devices, monkeypatch)
    with desktop['sessions']() as db:
        assert data.grant(db, 'desktop', 'zaehler')[0] == 3


def test_the_record_carries_the_values_only_while_there_are_any_and_outside_its_hash(devices):  # noqa: F811
    _, desktop = devices
    _project(desktop)

    def export():
        with desktop['sessions'].begin() as db:
            (record,), _ = records.export_with_blocked(db, 'desktop', limit=10)
            return record

    plain = export()
    assert records.PACKAGES not in plain['values']
    _put(desktop, 'a', 1)
    with desktop['sessions'].begin() as db:
        data.erase(db, 'desktop', 'anderes')  # nothing to delete: no mark
    assert records.PACKAGES in export()['values']
    packed = export()
    assert digest(packed) == digest(plain) and packed['values'][records.PACKAGES]['erased'] == []
    with desktop['sessions'].begin() as db:
        assert records.current(db, 'desktop', packed) == 'same'
    # With a mark, even a project without values carries it.
    with desktop['sessions'].begin() as db:
        data.erase(db, 'desktop', 'zaehler')
    marked = export()
    assert marked['values'][records.PACKAGES]['groups'] == [] and len(marked['values'][records.PACKAGES]['erased']) == 1
    assert data_sync.mark(marked['values'][records.PACKAGES]) != data_sync.mark(packed['values'][records.PACKAGES])


def test_a_group_that_does_not_fit_waits_while_the_project_and_the_marks_still_travel(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _project(desktop, 'Beet', 'beet')
    for number in range(300):
        _put(desktop, f'k{number}', number)  # a group of about 20 KB
    _put(desktop, 'a', 1, project='beet')
    with desktop['sessions'].begin() as db:
        data.put(db, 'desktop', 'anderes', 'beet', 1, 'x', 1)
        data.erase(db, 'desktop', 'anderes')  # a mark that every project carries
    sent, turn = _watched(monkeypatch, 6_000)
    states = _sync(devices, monkeypatch, paired=False)
    assert all(state['result']['excluded'] == 0 for state in states)
    assert [state['result'].get('packages_waiting') for state in states] == [None, ['Garten']], 'named where they wait'
    with phone['sessions']() as db:
        assert {row.name for row in db.query(Project)} == {'Garten', 'Beet'}
    assert _held(phone) == (None, {}) and _held(phone, 'beet') == (1, {'a': 1}), 'the large group waits'
    assert _rows(phone, PackageErased) == 1, 'the mark did not wait'
    assert _held(desktop)[0] == 1 and len(_held(desktop)[1]) == 300, 'nothing is lost where the values are'
    # While it still does not fit, the devices agree on what they compare and send nothing.
    _sync(devices, monkeypatch)
    rounds = len(sent)
    for now in (0, 1, 2):
        turn['now'] = now
        _sync(devices, monkeypatch)
    assert len(sent) == rounds and max(sent) <= 6_000
    assert _held(phone) == (None, {})
    assert _sync(devices, monkeypatch)[1]['result']['packages_waiting'] == ['Garten'], 'also with nothing to send'
    monkeypatch.setattr(device_records, '_PROJECT_FRAME_BUDGET', 4 * 1024 * 1024)
    states = _sync(devices, monkeypatch)
    assert _held(phone) == _held(desktop) and len(_held(phone)[1]) == 300
    assert all('packages_waiting' not in state['result'] for state in states)


# Command that is running while values arrive ------------------------------------------------------------------


def test_a_command_running_while_values_arrive_stores_nothing_on_top_of_them(world, projects, probe):  # noqa: F811
    world.put()
    world.use.grant('alice', 'test', 1, True)
    for _ in range(2):
        count(world.use, 'alice', 'test', 'garden', 1, 'a')
    incoming = {'erased': [], 'groups': [['test', 1, [['a', 40, LATE.isoformat()], ['b', 7, LATE.isoformat()]]]]}
    remote = {'records': [{'kind': 'project', 'id': 'garden', 'values': {'packages': incoming}}]}

    def arrives():
        operation._take_packages(projects, 'alice', remote)

    probe.during = arrives
    _refused(409, count, world.use, 'alice', 'test', 'garden', 1, 'a')
    probe.during = lambda: None
    with projects() as db:
        assert data.stored(db, 'alice', 'test', 'garden') == (1, {'a': 40, 'b': 7}), 'no half state, nothing lost'
    assert count(world.use, 'alice', 'test', 'garden', 1, 'a') == {'a': 41, 'b': 7}
    # A read while values arrive is no write: it only shows what was stored.
    probe.during = lambda: None
    assert stand(world.use, 'alice', 'test', 'garden') == {'a': 41, 'b': 7}
    # The same values again change nothing and void nothing.
    before = data.moved('alice', 'test')
    with projects() as db:
        remote['records'][0]['values']['packages'] = data_sync.state(db, 'alice', 'garden')
    operation._take_packages(projects, 'alice', remote)
    assert data.moved('alice', 'test') == before


# The deletion mark itself -------------------------------------------------------------------------------------


def test_a_value_written_or_brought_back_after_a_deletion_is_later_than_its_mark(projects):  # noqa: F811
    with projects.begin() as db:
        data.put(db, 'alice', 'zaehler', 'garden', 1, 'a', 1)
        erased = data.erase(db, 'alice', 'zaehler')
        mark = data.marks(db, 'alice')['zaehler']
    assert mark > erased[0][4]
    # A clock that is behind: the value is stamped after the mark all the same.
    with projects.begin() as db:
        db.query(PackageErased).update({'erased_at': LATE})
        data.put(db, 'alice', 'zaehler', 'garden', 1, 'a', 2)
        data.put(db, 'alice', 'zaehler', 'house', 1, 'a', 2)
        assert db.get(PackageData, ('alice', 'zaehler', 'garden', 'a')).changed_at > LATE
        data.put(db, 'alice', 'zaehler', 'house', 1, 'a', 3)
        assert db.get(PackageData, ('alice', 'zaehler', 'house', 'a')).changed_at > LATE
    with projects.begin() as db:
        mark = data.marks(db, 'alice')['zaehler']
        rows = data.erase(db, 'alice', 'zaehler', monotonic() + 600)
        assert data.marks(db, 'alice')['zaehler'] > LATE + timedelta(microseconds=1)
        assert data.erase(db, 'alice', 'zaehler') == [], 'nothing to delete, no new mark'
        data.restore(db, 'alice', 'zaehler', rows)
        assert data.marks(db, 'alice')['zaehler'] == mark, 'the mark from before is back'
        assert db.get(PackageData, ('alice', 'zaehler', 'garden', 'a')).changed_at > mark


def test_at_most_fifty_marks_are_kept_the_newest_ones_and_the_account_takes_them_along(projects):  # noqa: F811
    with projects.begin() as db:
        for number in range(data.MAX_ERASED + 5):
            package = f'p{number:03}'
            data.put(db, 'alice', package, 'garden', 1, 'a', 1)
            data.erase(db, 'alice', package)
        marks = data.marks(db, 'alice')
        assert len(marks) == data.MAX_ERASED and 'p000' not in marks and 'p054' in marks
        data.erase(db, 'bob', 'p000')
        data.put(db, 'bob', 'p000', 'boat', 1, 'a', 1)
        data.erase(db, 'bob', 'p000')
        assert set(data.marks(db, 'bob')) == {'p000'}
        data.forget_owner(db, 'alice')
        assert data.marks(db, 'alice') == {} and set(data.marks(db, 'bob')) == {'p000'}


# Clocks and times out of range --------------------------------------------------------------------------------


def _export(db, owner):
    found, _ = records.export_with_blocked(db, owner, limit=100)
    return {record['id']: record['values'].get(records.PACKAGES) for record in found}


def test_a_later_edit_wins_against_a_value_that_came_from_a_clock_running_ahead(projects):  # noqa: F811
    ahead = (datetime.utcnow() + timedelta(hours=1)).isoformat()
    incoming = {'erased': [], 'groups': [['zaehler', 1, [['a', 5, ahead], ['b', 1, ahead]]]]}
    with projects.begin() as db:
        data_sync.merge_into(db, 'alice', 'garden', incoming)
    with projects.begin() as db:
        data.put(db, 'alice', 'zaehler', 'garden', 1, 'a', 6)
        local = data_sync.state(db, 'alice', 'garden')
    assert datetime.fromisoformat(local['groups'][0][2][0][2]) > datetime.fromisoformat(ahead)
    for first, second in ((local, incoming), (incoming, local)):
        assert dict((key, value) for key, value, _ in data_sync.merge_states(first, second)['groups'][0][2])['a'] == 6
    # And so is a deletion mark; an undo brings the values back exactly as they were and takes the mark away.
    with projects.begin() as db:
        rows = data.erase(db, 'alice', 'zaehler', monotonic() + 600)
        assert data.marks(db, 'alice')['zaehler'] > datetime.fromisoformat(ahead)
        data.restore(db, 'alice', 'zaehler', rows)
        assert db.get(PackageData, ('alice', 'zaehler', 'garden', 'a')).changed_at == rows[0][4]
        assert data.marks(db, 'alice') == {}


def test_a_time_out_of_range_never_stops_the_other_values_from_travelling(projects):  # noqa: F811
    with projects.begin() as db:
        data.put(db, 'alice', 'zaehler', 'garden', 1, 'a', 1)
        data.put(db, 'alice', 'zaehler', 'garden', 1, 'b', 2)
        data.put(db, 'alice', 'zaehler', 'house', 1, 'a', 1)
        data.put(db, 'alice', 'other', 'house', 1, 'a', 1)
        db.add(PackageErased(owner='alice', package_id='alt', erased_at=datetime(1999, 1, 1)))
        db.add(PackageErased(owner='alice', package_id='fern', erased_at=datetime.max))
        db.flush()
        db.query(PackageData).filter_by(project_id='garden', key='b').update({'changed_at': datetime(1970, 1, 1)})
        db.query(PackageData).filter_by(package_id='other').update({'changed_at': datetime.max})
    with projects() as db:
        sent = _export(db, 'alice')
    assert sent['garden']['groups'] == [['zaehler', 1, [['a', 1, sent['garden']['groups'][0][2][0][2]]]]]
    assert [group[0] for group in sent['house']['groups']] == ['zaehler'] and sent['house']['erased'] == []


def test_stamps_stay_inside_the_range_also_at_its_end_and_with_a_clock_long_ago(projects, monkeypatch):  # noqa: F811
    incoming = {'erased': [], 'groups': [['zaehler', 1, [['a', 5, data.LATEST.isoformat()]]]]}
    with projects.begin() as db:
        data_sync.merge_into(db, 'alice', 'garden', incoming)
        data.put(db, 'alice', 'other', 'house', 1, 'b', 1)
    with projects.begin() as db:
        data.put(db, 'alice', 'zaehler', 'garden', 1, 'a', 6)  # cannot be later than the end of the range
        assert db.get(PackageData, ('alice', 'zaehler', 'garden', 'a')).changed_at == data.LATEST
        data.erase(db, 'alice', 'zaehler')
        assert data.marks(db, 'alice') == {'zaehler': data.LATEST}
    with projects() as db:
        sent = _export(db, 'alice')
    assert sent['house'] is not None and sent['house']['groups'][0][0] == 'other'
    monkeypatch.setattr(data, 'utcnow_naive', lambda: datetime(1970, 1, 1))
    with projects.begin() as db:
        data.put(db, 'alice', 'third', 'house', 1, 'a', 1)
        assert db.get(PackageData, ('alice', 'third', 'house', 'a')).changed_at == data.EARLIEST
    with projects() as db:
        assert 'third' in [group[0] for group in _export(db, 'alice')['house']['groups']]


def test_extreme_stored_times_do_not_break_writing(projects):  # noqa: F811
    with projects.begin() as db:
        db.add(PackageErased(owner='alice', package_id='zaehler', erased_at=datetime.max))
    with projects.begin() as db:
        data.put(db, 'alice', 'zaehler', 'garden', 1, 'a', 1)
        data.put(db, 'alice', 'zaehler', 'garden', 1, 'a', 2)
        assert db.get(PackageData, ('alice', 'zaehler', 'garden', 'a')).changed_at == data.LATEST
        data.erase(db, 'alice', 'zaehler')
        assert data.marks(db, 'alice')['zaehler'] == data.LATEST
    with projects.begin() as db:
        db.query(PackageErased).delete()
        data.put(db, 'alice', 'zaehler', 'garden', 1, 'a', 1)
        db.query(PackageData).update({'changed_at': datetime.max})
    with projects.begin() as db:
        data.put(db, 'alice', 'zaehler', 'garden', 1, 'a', 2)
        assert db.get(PackageData, ('alice', 'zaehler', 'garden', 'a')).changed_at == data.LATEST


# Large amounts -------------------------------------------------------------------------------------------------


def _fill(device, projects, keys):
    with device['sessions'].begin() as db:
        for number in range(projects):
            db.add(Project(id=f'p{number:02}', owner=device['owner'], name=f'Projekt {number}'))
    with device['sessions'].begin() as db:
        for number in range(projects):
            seed_values(
                db,
                device['owner'],
                'zaehler',
                f'p{number:02}',
                1,
                {f'k{i}': number * 1000 + i for i in range(keys)},
            )


def _everything(device):
    with device['sessions']() as db:
        rows = db.execute(select(PackageData).where(PackageData.owner == device['owner'])).scalars()
        return sorted((row.project_id, row.key, row.data_version, row.value, row.changed_at) for row in rows)


def test_fifteen_thousand_values_travel_both_ways_and_both_devices_end_alike(devices, monkeypatch, capsys):  # noqa: F811
    phone, desktop = devices
    _fill(desktop, 50, 300)
    started = perf_counter()
    _sync(devices, monkeypatch, paired=False)
    first = perf_counter() - started
    assert _everything(phone) == _everything(desktop) and len(_everything(desktop)) == 15_000
    for number in range(10):
        _put(phone, 'k0', -number, project=f'p{number:02}')
        _put(phone, 'neu-phone', number, project=f'p{number:02}')
        _put(desktop, 'k1', -number, project=f'p{number:02}')
    started = perf_counter()
    _sync(devices, monkeypatch)
    _sync(devices, monkeypatch)
    second = perf_counter() - started
    assert _everything(phone) == _everything(desktop) and len(_everything(desktop)) == 15_010
    assert _held(phone, 'p07')[1]['k0'] == -7 and _held(desktop, 'p07')[1]['k1'] == -7
    with capsys.disabled():
        print(
            f'\nPaketdaten 50 x 300: erster Abgleich {first:.1f} s (1 Abgleich), '
            f'dann 30 Änderungen in 10 Projekten in {second:.1f} s (2 Abgleiche)'
        )


def test_fifteen_thousand_values_arrive_over_several_syncs_when_there_is_room_for_little(  # noqa: F811
    devices, monkeypatch, capsys
):
    phone, desktop = devices
    _fill(desktop, 50, 300)
    _fill_phone = {number: f'p{number:02}' for number in range(50)}
    for project in _fill_phone.values():
        with phone['sessions'].begin() as db:
            db.add(Project(id=project, owner='phone', name=f'Projekt {int(project[1:])}'))
    _sent, turn = _watched(monkeypatch, 150_000)  # the projects themselves need about 20 KB
    started = perf_counter()
    rounds = 0
    while _everything(phone) != _everything(desktop) or not _everything(phone):
        rounds += 1
        assert rounds <= 40, 'the devices do not agree'
        turn['now'] = rounds * 7
        _sync(devices, monkeypatch, paired=rounds > 1)
    # After the first sync both hold equal projects; from here on both add values in ten of them.
    for number in range(10):
        _put(phone, 'neu-phone', number, project=f'p{number:02}')
        _put(desktop, 'neu-pc', number, project=f'p{number:02}')
    changes = 0
    while _everything(phone) != _everything(desktop):
        changes += 1
        assert changes <= 40, 'the devices do not agree'
        turn['now'] = (rounds + changes) * 7
        _sync(devices, monkeypatch)
    seconds = perf_counter() - started
    assert len(_everything(desktop)) == 15_020 and _held(phone, 'p09')[1]['neu-pc'] == 9
    assert rounds > 1, 'a small budget needs more than one sync'
    with capsys.disabled():
        print(f'\nPaketdaten 50 x 300 bei 150 KB je Abgleich: {rounds} + {changes} Abgleiche, {seconds:.1f} s zusammen')
