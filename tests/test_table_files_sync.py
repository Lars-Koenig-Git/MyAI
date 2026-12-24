"""14a (A3) Schritt 5: the table directory and „Daten aktualisieren“ travel with the project (protocol 43).

Normal files (up to 4 MB) come with their bytes the way project files do; large ones never travel, the other device
says where they lie. Synthetic data only.
"""

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

import copy  # noqa: E402
import hashlib  # noqa: E402
import itertools  # noqa: E402
import json  # noqa: E402

import pytest  # noqa: E402

from myai.app.device_attachment_refs import record_attachment_refs  # noqa: E402
from myai.base.database import ProjectTableCopy, ProjectTableFile, ProjectTableUpdate  # noqa: E402
from myai.tables import files, store, sync  # noqa: E402
from test_device_attachment_sync import devices  # noqa: E402,F401
from test_table_sync import KASSE, LAGER, _body, _keep, _marked, _part, _project, _sync  # noqa: E402

CSV = b'Datum;Betrag\n07.12.2026;2,50\n08.12.2026;3,00\n'
NEU = b'Datum;Betrag\n07.12.2026;2,50\n08.12.2026;3,00\n09.12.2026;4,00\n'
GROSS = 'c' * 64
MiB = 1024 * 1024


def _ref(data, name='kasse.csv', identifier='e' * 32 + '.csv'):
    return {'type': 'attachment_ref', 'attachment_id': identifier, 'name': name, 'mime': 'text/csv',
            'size': len(data), 'checksum_sha256': hashlib.sha256(data).hexdigest()}  # fmt: skip


def _item(data=CSV, name='kasse.csv', at=10, state='here', attachment=True):
    """A normal file as it travels."""
    return {'revision': hashlib.sha256(data).hexdigest(), 'name': name, 'kind': 'csv', 'size': len(data),
            'large': False, 'home': 'pc', 'home_name': 'PC', 'state': state, 'at': at,
            'attachment': _ref(data, name) if attachment and state == 'here' else None}  # fmt: skip


def _large(at=10, state='here'):
    return {'revision': GROSS, 'name': 'gross.csv', 'kind': 'csv', 'size': 40 * MiB, 'large': True, 'home': 'pc',
            'home_name': 'PC', 'state': state, 'at': at, 'attachment': None}  # fmt: skip


def _with(files=(), updates=(), cleared=0):
    part = _part({}, cleared)
    part['files'] = sorted(files, key=lambda item: item['revision'])
    part['updates'] = sorted(updates, key=lambda item: (item['revision'], item['sheet']))
    return part


def _replaced(old, new, at=20):
    return {'revision': old, 'sheet': '', 'to_revision': new, 'to_sheet': '', 'at': at}


def _put(device, data=CSV, name='kasse.csv', identifier='e' * 32 + '.csv', at=10, project='cafe'):
    """A normal table file opened on this device: entry, bytes in the attachment store, copy row."""
    owner, revision, ref = device['owner'], hashlib.sha256(data).hexdigest(), _ref(data, name, identifier)
    assert device['uploads'].import_file(owner, ref, data)
    with device['sessions'].begin() as db:
        db.add(ProjectTableFile(owner=owner, project_id=project, revision=revision, name=name, kind='csv',
                                size=len(data), large=False, home='pc', home_name='PC', state='here', at=at))  # fmt: skip
        db.add(ProjectTableCopy(owner=owner, revision=revision, place='upload:' + identifier, size=len(data),
                                absent=False, attachment=json.dumps(ref)))  # fmt: skip
    return revision, ref


def _put_large(device, at=10, project='cafe'):
    owner = device['owner']
    with device['sessions'].begin() as db:
        db.add(ProjectTableFile(owner=owner, project_id=project, revision=GROSS, name='gross.csv', kind='csv',
                                size=40 * MiB, large=True, home='pc', home_name='PC', state='here', at=at))  # fmt: skip
        db.add(ProjectTableCopy(owner=owner, revision=GROSS, place='store:' + 'f' * 32, size=40 * MiB, absent=False))


def _directory(device, project='cafe'):
    """{revision: (name, state, at)} and the copies {revision: place} of one device."""
    with device['sessions']() as db:
        entries = {row.revision: (row.name, row.state, row.at)
                   for row in db.query(ProjectTableFile).filter_by(project_id=project)}  # fmt: skip
        copies = {row.revision: row.place for row in db.query(ProjectTableCopy)}
    return entries, copies


def _links(device):
    with device['sessions']() as db:
        return {(row.revision, row.to_revision, row.at) for row in db.query(ProjectTableUpdate)}


def _state(device, revision, project='cafe', here='phone'):
    with device['sessions']() as db:
        entry = db.get(ProjectTableFile, (device['owner'], project, revision))
        return files.state(entry, db.get(ProjectTableCopy, (device['owner'], revision)), here)


# Form ------------------------------------------------------------------------------------------------------------


def test_the_directory_travels_in_one_canonical_form():
    part = _with([_item(), _large(), _item(NEU, 'kasse (2).csv', 30, attachment=False)],
                 [_replaced(KASSE, LAGER), _replaced(LAGER, '', 40)])  # fmt: skip
    assert sync.normalize(part) == part
    assert sync.mark(part) == sync.mark(copy.deepcopy(part))
    assert not sync.is_empty(_with([_large()]))


@pytest.mark.parametrize(
    'change',
    [
        pytest.param(lambda item: item.update(attachment=_ref(NEU)), id='reference-of-other-bytes'),
        pytest.param(lambda item: item['attachment'].update(size=1), id='reference-of-other-size'),
        pytest.param(lambda item: item.update(state='removed'), id='removed-with-reference'),
        pytest.param(lambda item: item.update(large=True), id='large-but-small'),
        pytest.param(lambda item: item.update(kind='xlsx'), id='kind-not-the-name'),
        pytest.param(lambda item: item.update(name='ordner/kasse.csv'), id='name-with-folder'),
        pytest.param(lambda item: item.update(name='kasse.pdf'), id='no-table'),
        pytest.param(lambda item: item.update(home='tablet'), id='unknown-device'),
        pytest.param(lambda item: item.update(home_name='Büro'), id='device-name-not-its-kind'),
        pytest.param(lambda item: item.update(state='gone'), id='unknown-state'),
        pytest.param(lambda item: item.update(size=65 * MiB), id='above-64-mb'),
        pytest.param(lambda item: item.update(origin='import'), id='unknown-field'),
    ],
)
def test_a_file_this_program_would_not_have_written_is_refused(change):
    part = _with([_item()])
    change(part['files'][0])
    with pytest.raises(ValueError):
        sync.normalize(part)


def test_a_large_file_never_carries_its_bytes_and_limits_hold(monkeypatch):
    with pytest.raises(ValueError):
        sync.normalize(_with([_large() | {'attachment': _ref(CSV)}]))
    with pytest.raises(ValueError):
        sync.normalize(_with(updates=[_replaced(KASSE, '') | {'to_sheet': 'Blatt'}]))  # half taken back
    monkeypatch.setattr(files, 'MAX_FILES', 1)
    with pytest.raises(ValueError):
        sync.normalize(_with([_item(), _large()]))


def test_the_project_record_names_the_bytes_of_normal_files_only():
    record = {'kind': 'project', 'values': {'sources': [], 'tables': _with([_item(), _large()])}}
    assert record_attachment_refs(record) == {'e' * 32 + '.csv': _ref(CSV)}
    assert record_attachment_refs({'kind': 'project', 'values': {'sources': [], 'tables': sync.REFUSED}}) == {}


# Joining ---------------------------------------------------------------------------------------------------------


def test_the_later_entry_wins_and_the_reference_comes_from_where_the_bytes_lie():
    here = _with([_item(at=10)])
    removed = _with([_item(at=20, state='removed')])
    assert sync.merge_states(here, removed)['files'] == removed['files']
    renamed = _with([_item(name='kasse alt.csv', at=30, attachment=False)])  # on a device without the bytes
    assert sync.merge_states(here, renamed)['files'] == [_item(name='kasse alt.csv', at=30) | {'attachment': _ref(CSV)}]


def test_joining_files_and_replacements_is_the_same_in_any_order():
    parts = [
        _with([_item(at=10), _large(at=5)], [_replaced(KASSE, LAGER, 20)]),
        _with([_item(at=30, state='removed')], [_replaced(KASSE, '', 40)]),
        _with([_item(NEU, 'neu.csv', 15, attachment=False), _large(at=50, state='removed')], [], cleared=1),
    ]
    results = set()
    for order in itertools.permutations(parts):
        joined = order[0]
        for part in order[1:]:
            joined = sync.merge_states(joined, part)
        results.add(sync.mark(sync.normalize(joined)))
    assert len(results) == 1


def test_above_the_limit_of_files_the_removed_and_oldest_go_first(monkeypatch):
    monkeypatch.setattr(files, 'MAX_FILES', 2)
    joined = sync.merge_states(_with([_item(at=10), _large(at=5, state='removed')]),
                               _with([_item(NEU, 'neu.csv', 3, attachment=False)]))  # fmt: skip
    assert {item['name'] for item in joined['files']} == {'kasse.csv', 'neu.csv'}


# Between two devices ---------------------------------------------------------------------------------------------


def test_r23_a_normal_file_comes_with_its_bytes_a_large_one_says_where_it_lies(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    revision, ref = _put(desktop)
    _put_large(desktop)
    _sync(devices, monkeypatch, paired=False)
    _sync(devices, monkeypatch)
    entries, copies = _directory(phone)
    assert entries == _directory(desktop)[0] == {revision: ('kasse.csv', 'here', 10), GROSS: ('gross.csv', 'here', 10)}
    assert copies == {revision: 'upload:' + ref['attachment_id']}, 'the bytes came, the large file did not'
    assert phone['uploads'].read('phone', ref) == CSV
    assert _state(phone, revision) == ('here', '')
    assert _state(phone, GROSS) == ('on_pc', 'Diese Datei liegt auf dem PC.')
    # Settled: another round changes nothing.
    before = _directory(phone), _directory(desktop)
    _sync(devices, monkeypatch)
    assert (_directory(phone), _directory(desktop)) == before


def test_r23_removing_and_undo_travel_and_so_does_a_replacement_taken_back(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    old, _ = _put(desktop)
    new, _ = _put(desktop, NEU, 'kasse-neu.csv', 'a' * 32 + '.csv', at=11)
    with desktop['sessions'].begin() as db:
        db.add(ProjectTableUpdate(owner='desktop', project_id='cafe', revision=old, sheet_key='', to_revision=new,
                                  to_sheet_key='', at=12))  # fmt: skip
    _sync(devices, monkeypatch, paired=False)  # the project waits for the bytes of its files
    _sync(devices, monkeypatch)
    assert _links(phone) == {(old, new, 12)}
    # On the phone: „Rückgängig“ of the update (taken back, the new file removed).
    with phone['sessions'].begin() as db:
        link = db.get(ProjectTableUpdate, ('phone', 'cafe', old, ''))
        link.to_revision, link.to_sheet_key, link.at = '', '', 30
        entry = db.get(ProjectTableFile, ('phone', 'cafe', new))
        entry.state, entry.at = 'removed', 30
    _sync(devices, monkeypatch)
    assert _links(desktop) == _links(phone) == {(old, '', 30)}
    assert _directory(desktop)[0][new] == ('kasse-neu.csv', 'removed', 30)
    # „Rückgängig“ of the removal on the PC travels back.
    with desktop['sessions'].begin() as db:
        entry = db.get(ProjectTableFile, ('desktop', 'cafe', new))
        entry.state, entry.at = 'here', 40
    _sync(devices, monkeypatch)
    assert _directory(phone)[0][new] == ('kasse-neu.csv', 'here', 40)


def test_r26_clearing_all_files_takes_the_directory_on_the_other_device_too(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _put(desktop)
    _put_large(desktop)
    _sync(devices, monkeypatch, paired=False)
    assert len(_directory(phone)[0]) == 2
    from myai.tables import files as table_files

    with desktop['sessions'].begin() as db:
        table_files.forget(db, owner='desktop')
        store.clear_readings(db, 'desktop')
    _sync(devices, monkeypatch)
    assert _directory(phone)[0] == _directory(desktop)[0] == {}
    assert _marked(phone) == _marked(desktop) > 0


def test_readings_and_files_travel_together(devices, monkeypatch):  # noqa: F811
    """The reading of a file arrives with it; the phone follows the same version."""
    phone, desktop = devices
    _project(desktop)
    revision, _ = _put(desktop)
    body = _body(revision)
    _keep(desktop, [(body, 1)], current=body, at=10, revision=revision)
    _sync(devices, monkeypatch, paired=False)
    with phone['sessions']() as db:
        held = sync.state(db, 'phone', 'cafe')
    with desktop['sessions']() as db:
        assert held == sync.state(db, 'desktop', 'cafe')


def test_a_replacement_holds_on_a_device_without_the_new_table(tmp_path, monkeypatch):
    """Prüfbefund 4: am Handy gibt es die neue (große) Tabelle nie, nur ihren Verzeichniseintrag. Die alte gilt dort
    trotzdem als ersetzt („Frühere Fassung“), die neue nennt sich mit „liegt auf dem PC“, auch für den Chat."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from myai.base import database
    from myai.base.database import Project, ProjectTable

    from myai.tables.befehle import tabellen

    engine = create_engine('sqlite:///' + str(tmp_path / 'phone.db'))
    database.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(store, '_session', sessions)
    monkeypatch.setattr(files, 'phone', lambda: True)
    old = hashlib.sha256(CSV).hexdigest()
    with sessions.begin() as db:
        db.add(Project(id='cafe', owner='alice', name='Café'))
        db.flush()
        db.add(ProjectTableFile(owner='alice', project_id='cafe', revision=old, name='kasse.csv', kind='csv',
                                size=len(CSV), large=False, home='pc', home_name='PC', state='here', at=10))  # fmt: skip
        db.add(ProjectTableFile(owner='alice', project_id='cafe', revision=GROSS, name='gross.csv', kind='csv',
                                size=40 * MiB, large=True, home='pc', home_name='PC', state='here', at=20))  # fmt: skip
        db.add(ProjectTableCopy(owner='alice', revision=old, place='upload:' + 'e' * 32 + '.csv', size=len(CSV),
                                absent=False))  # fmt: skip
        db.add(ProjectTableUpdate(owner='alice', project_id='cafe', revision=old, sheet_key='', to_revision=GROSS,
                                  to_sheet_key='', at=20))  # fmt: skip
        db.add(ProjectTable(id='t-old', owner='alice', project_id='cafe', name='kasse.csv', revision=old,
                            sheet_key='', uploads=['file:' + old], prepared='p' * 32))  # fmt: skip
    with sessions() as db:
        row = db.get(ProjectTable, 't-old')
        assert store._replaced(db, row) == {'revision': GROSS, 'sheet_key': ''}
        [listed] = files.listed(db, 'alice', 'cafe')
    assert (listed['title'], listed['note']) == ('gross.csv', 'Diese Datei liegt auf dem PC.')
    assert (listed['earlier']['title'], listed['earlier']['note']) == ('kasse.csv', 'Frühere Fassung')
    assert store.elsewhere('alice', 'cafe') == [
        {'name': 'gross.csv', 'state': 'on_pc', 'note': 'Diese Datei liegt auf dem PC.'}
    ]

    class _Daten:
        tables = staticmethod(lambda: [{'replaced': True}])
        tables_elsewhere = staticmethod(lambda: store.elsewhere('alice', 'cafe'))

    shown = tabellen.stand(_Daten())
    assert shown['tabellen'] == [] and shown['anderswo'] == [
        {'datei': 'gross.csv', 'zustand': 'Diese Datei liegt auf dem PC.'}
    ]
    with sessions.begin() as db:  # „Rückgängig“ kam an: die alte gilt wieder
        db.get(ProjectTableUpdate, ('alice', 'cafe', old, '')).to_revision = ''
    with sessions() as db:
        assert store._replaced(db, db.get(ProjectTable, 't-old')) is None
