"""Umbaupaket 11d–e: add-on data in the backup, restorable without the add-on.

Synthetic data only.
"""

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

import asyncio  # noqa: E402
import base64  # noqa: E402
import copy  # noqa: E402
import json  # noqa: E402
from time import monotonic, perf_counter  # noqa: E402

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from sqlalchemy import create_engine, func, select, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from myai import backup_archive, backup_files  # noqa: E402
from myai.app import backup_routes  # noqa: E402
from myai.app.packages import data, data_sync  # noqa: E402
from myai.base import database  # noqa: E402
from myai.base.database import PackageData, PackageGrant, Project, ProjectSource  # noqa: E402
from test_backup_archive import NoFiles, appdb  # noqa: E402,F401
from test_backup_integration import PASSWORD, create, request, stores  # noqa: E402,F401
from test_backup_files import SOURCE_OWNER  # noqa: E402
from test_package_extensions import ENTRY, _refused, count, probe, seed_values, stand, world  # noqa: E402,F401

PROJECTS, KEYS = 50, 300
_PACKAGE_TABLES = ('package_data', 'package_grants')


def _values(n):
    return {'a': n, 'b': 2 * n, **{f'k{i}': n * 1000 + i for i in range(KEYS - 2)}}


def _count(sessions, model=PackageData, **where):
    with sessions() as db:
        return db.execute(select(func.count()).select_from(model).filter_by(**where)).scalar()


def _stores(directory):
    directory.mkdir(exist_ok=True)
    (directory / 'memory.json').write_text('[]')
    (directory / 'user_prefs.json').write_text(json.dumps({'_users': {}}))


@pytest.fixture
def projects(tmp_path, monkeypatch):
    """The source device: 50 projects of alice with 300 values each, and one project of bob."""
    engine = create_engine('sqlite:///' + str(tmp_path / 'source.db'))
    database.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as db:
        for n in range(PROJECTS):
            db.add(Project(id=f'p{n:02}', owner='alice', name=f'Projekt {n}', package_id='test'))
        db.add(Project(id='boat', owner='bob', name='Boot', package_id='test'))
    with sessions.begin() as db:
        for n in range(PROJECTS):
            seed_values(db, 'alice', 'test', f'p{n:02}', 1, _values(n))
        seed_values(db, 'bob', 'test', 'boat', 1, {'a': 7})
    monkeypatch.setattr(database, 'SessionLocal', sessions)
    yield sessions
    engine.dispose()


def test_15000_values_come_back_without_the_add_on_for_the_restored_account_only(
    world, projects, tmp_path, monkeypatch
):
    # The add-on is installed and allowed while the backup is made: its file and permission stay out.
    world.put()
    world.use.grant('alice', 'test', 1, True)
    assert count(world.use, 'alice', 'test', 'p00', 1, 'a') == {'a': 1, 'b': 0}
    with projects() as db:
        held = {f'p{n:02}': data.stored(db, 'alice', 'test', f'p{n:02}') for n in range(PROJECTS)}
        token = data.grant(db, 'alice', 'test')[1]
    assert sum(len(values) for _, values in held.values()) == PROJECTS * KEYS == 15000
    _stores(tmp_path)

    started = perf_counter()
    with projects() as db:
        payload = backup_archive.collect('alice', session=db, data_dir=tmp_path, files_helper=backup_files)
    raw = backup_routes._serialize(payload)
    seconds_backup = perf_counter() - started
    records_bytes = len(json.dumps(payload['records'], ensure_ascii=True, allow_nan=False).encode())

    assert payload['version'] == 19
    rows = payload['records']['package_data']
    assert len(rows) == 15000 and {row['owner'] for row in rows} == {'alice'}
    assert 'package_data' in payload['manifest']['included']
    assert not set(_PACKAGE_TABLES[1:]) & (set(payload['records']) | set(payload['manifest']['included']))
    assert payload['files'] == [] and (tmp_path / 'addon-test.myai').is_file()
    assert token.encode() not in raw and b'addon-' not in raw and b'package_probe' not in raw
    assert base64.b64encode(ENTRY.encode()) not in raw
    assert records_bytes < backup_archive.MAX_RECORDS_BYTES // 4

    world.store.change('test', 'remove')
    assert not (tmp_path / 'addon-test.myai').exists() and _count(projects, PackageGrant) == 0

    # An empty device without the add-on and without its tables yet; bob already uses it.
    target = tmp_path / 'target'
    _stores(target)
    target_engine = create_engine('sqlite:///' + str(target / 'app.db'))
    database.Base.metadata.create_all(
        target_engine, tables=[t for t in database.Base.metadata.sorted_tables if t.name not in _PACKAGE_TABLES]
    )
    target_sessions = sessionmaker(bind=target_engine)
    with target_sessions.begin() as db:
        db.add(Project(id='own', owner='bob', name='Eigenes', package_id='test'))
    started = perf_counter()
    with target_sessions() as db:
        backup_archive.prepare_restore(
            json.loads(raw), 'carol', session=db, data_dir=target, files_helper=backup_files
        ).apply()
    seconds_restore = perf_counter() - started
    print(
        f'\n15.000 Paketwerte: Archiv {len(raw) / 1e6:.2f} MB (Datensätze {records_bytes / 1e6:.2f} MB von '
        f'{backup_archive.MAX_RECORDS_BYTES / 1e6:.2f} MB), sichern {seconds_backup:.2f} s, '
        f'wiederherstellen {seconds_restore:.2f} s'
    )
    try:
        assert _count(target_sessions, owner='carol') == 15000
        assert _count(target_sessions, owner='alice') == _count(target_sessions, owner='bob') == 0
        assert _count(target_sessions, PackageGrant) == 0
        with target_sessions() as db:
            assert {project: data.stored(db, 'carol', 'test', project) for project in held} == held

        # Only after reinstalling and granting access can the add-on read the restored values.
        monkeypatch.setattr(database, 'SessionLocal', target_sessions)
        _refused(409, stand, world.use, 'carol', 'test', 'p07')
        world.put()
        _refused(403, stand, world.use, 'carol', 'test', 'p07')
        world.use.grant('carol', 'test', 1, True)
        assert stand(world.use, 'carol', 'test', 'p00') == {'a': 1, 'b': 0}
        assert stand(world.use, 'carol', 'test', 'p07') == {'a': 7, 'b': 14}

        world.use.grant('bob', 'test', 1, True)
        _refused(404, stand, world.use, 'bob', 'test', 'p07')
        assert stand(world.use, 'bob', 'test', 'own') == {'a': 0, 'b': 0}
        assert _count(target_sessions, owner='bob') == 0
    finally:
        target_engine.dispose()


@pytest.fixture
def small(appdb, tmp_path):  # noqa: F811
    appdb.add_all(
        [
            Project(id='fasten', owner='alice', name='Fasten'),
            Project(id='leer', owner='alice', name='Leer'),
            Project(id='fremd', owner='bob', name='Fremd'),
        ]
    )
    appdb.flush()
    seed_values(appdb, 'alice', 'zaehler', 'fasten', 1, {'a': 1, 'b': 2.5, 'c': {'liste': [1, 'zwei']}})
    seed_values(appdb, 'alice', 'notizen', 'leer', 3, {'text': 'Grüße'})
    seed_values(appdb, 'bob', 'zaehler', 'fremd', 1, {'a': 99})
    data.allow(appdb, 'alice', 'zaehler', 1)
    appdb.commit()
    _stores(tmp_path)
    return backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)


def _target(tmp_path):
    engine = create_engine('sqlite:///:memory:')
    database.Base.metadata.create_all(engine)
    _stores(tmp_path / 'target')
    return engine, sessionmaker(bind=engine)()


def test_a_small_archive_carries_exactly_the_persons_values(small, tmp_path):
    assert small['version'] == 19
    assert sorted((row['package_id'], row['project_id'], row['key']) for row in small['records']['package_data']) == [
        ('notizen', 'leer', 'text'),
        ('zaehler', 'fasten', 'a'),
        ('zaehler', 'fasten', 'b'),
        ('zaehler', 'fasten', 'c'),
    ]
    engine, target = _target(tmp_path)
    try:
        backup_archive.prepare_restore(
            small, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
        ).apply()
        assert data.stored(target, 'carol', 'notizen', 'leer') == (3, {'text': 'Grüße'})
        assert data.stored(target, 'carol', 'zaehler', 'fasten') == (1, {'a': 1, 'b': 2.5, 'c': {'liste': [1, 'zwei']}})
        assert target.query(PackageGrant).count() == 0
    finally:
        target.close()
        engine.dispose()


def test_deletion_marks_travel_in_the_backup_even_without_values_and_come_back_with_the_restore(  # noqa: F811
    appdb, tmp_path
):
    appdb.add_all([Project(id='fasten', owner='alice', name='Fasten'), Project(id='fremd', owner='bob', name='Fremd')])
    appdb.flush()
    data.put(appdb, 'alice', 'zaehler', 'fasten', 1, 'a', 1)
    data.erase(appdb, 'alice', 'zaehler')
    data.put(appdb, 'bob', 'zaehler', 'fremd', 1, 'a', 1)
    data.erase(appdb, 'bob', 'zaehler')
    appdb.commit()
    _stores(tmp_path)
    payload = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert payload['version'] == 19 and payload['records']['package_data'] == []
    assert [(row['owner'], row['package_id']) for row in payload['records']['package_erased']] == [('alice', 'zaehler')]
    engine, target = _target(tmp_path)
    try:
        backup_archive.prepare_restore(
            payload, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
        ).apply()
        assert data.marks(target, 'carol') == {'zaehler': data.marks(appdb, 'alice')['zaehler']}
        assert data.marks(target, 'alice') == {} and data.marks(target, 'bob') == {}
        target.commit()
        with pytest.raises(backup_archive.RestoreConflict):
            backup_archive.prepare_restore(
                payload, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
            )
    finally:
        target.close()
        engine.dispose()


def test_a_backup_made_while_a_deletion_can_be_undone_does_not_carry_it(appdb, tmp_path):  # noqa: F811
    """Deleted, backed up, undone, the backup put on a second device: the sync keeps what came back."""
    appdb.add(Project(id='fasten', owner='alice', name='Fasten'))
    appdb.flush()
    data.put(appdb, 'alice', 'zaehler', 'fasten', 1, 'a', 1)
    data.put(appdb, 'alice', 'notizen', 'fasten', 1, 'text', 'bleibt')
    appdb.commit()
    rows = data.erase(appdb, 'alice', 'zaehler', monotonic() + 600)
    appdb.commit()
    _stores(tmp_path)
    payload = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert payload['records']['package_erased'] == [], 'the deletion is not final yet'
    assert data.restore(appdb, 'alice', 'zaehler', rows) == 1
    appdb.commit()
    engine, target = _target(tmp_path)
    try:
        backup_archive.prepare_restore(
            payload, 'alice', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
        ).apply()
        target.commit()
        data_sync.merge_into(appdb, 'alice', 'fasten', data_sync.state(target, 'alice', 'fasten'))
        appdb.commit()
        assert data.stored(appdb, 'alice', 'zaehler', 'fasten') == (1, {'a': 1})
    finally:
        target.close()
        engine.dispose()


@pytest.mark.parametrize(
    ('change', 'error'),
    [
        (lambda rows: rows[0].update(package_id='Zaehler'), 'package'),
        (lambda rows: rows[0].update(package_id=7), 'package'),
        (lambda rows: rows[0].update(owner='bob'), 'owner'),
        (lambda rows: rows[0].update(erased_at='gestern'), 'date'),
        (lambda rows: rows[0].update(erased_at='1999-12-31T23:59:59'), 'date'),
        (lambda rows: rows[0].update(erased_at='8999-12-31T23:59:59.000001'), 'date'),
        (lambda rows: rows[0].update(erased_at='9999-12-31T23:59:59.999999'), 'date'),
        (lambda rows: rows[0].update(erased_at='2026-12-01T10:00:00+01:00'), 'date'),
        (lambda rows: rows[0].update(erased_at=None), 'date'),
        (lambda rows: rows[0].update(token='geheim'), 'fields'),
        (lambda rows: rows[0].update(project_id='fasten', data_version=2), 'fields'),
        (lambda rows: rows.append(dict(rows[0])), 'package'),
        (lambda rows: rows.extend({**rows[0], 'package_id': f'p{i}'} for i in range(data.MAX_ERASED)), 'deletion'),
    ],
)
def test_deletion_marks_this_program_would_not_have_written_are_refused(small, tmp_path, change, error):
    assert small['records']['package_erased'] == []
    broken = copy.deepcopy(small)
    broken['records']['package_erased'] = [
        {
            'owner': 'alice',
            'package_id': 'zaehler',
            'erased_at': '2026-12-01T10:00:00.000001',
        }
    ]
    backup_archive.validate(broken)
    change(broken['records']['package_erased'])
    with pytest.raises(backup_archive.ArchiveError, match=error):
        backup_archive.validate(broken)
    broken['records'].pop('package_erased')
    with pytest.raises(backup_archive.ArchiveError, match='record collections'):
        backup_archive.validate(broken)


def test_add_on_data_and_personality_rights_travel_together(appdb, tmp_path):  # noqa: F811
    plain = {"id": "user-helfer", "name": "Helfer", "system_prompt": "", "inject_prefix": "", "inject_suffix": ""}
    restricted = {**plain, "id": "user-pruefer", "name": "Prüfer", "rights": {"calendar": "read", "mail": False}}
    appdb.add(Project(id='fasten', owner='alice', name='Fasten'))
    appdb.commit()
    _stores(tmp_path)

    (tmp_path / 'user_prefs.json').write_text(json.dumps({'_users': {'alice': {'persona_templates': [restricted]}}}))
    seed_values(appdb, 'alice', 'zaehler', 'fasten', 1, {'a': 1})
    appdb.commit()
    payload = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert payload['records']['preferences']['persona_templates'] == [restricted]
    backup_archive.validate(payload)


def test_a_comparison_comes_back_with_its_deleted_provider_without_the_add_on_installed(appdb, tmp_path):  # noqa: F811
    """Paket 16a: der Vergleich der Nachbarn liegt in den Paketdaten des Vorhabens; die Sicherung trägt ihn mit dem
    leer gestempelten Anbieter, und die Wiederherstellung braucht das Paket dafür nicht."""
    appdb.add(Project(id='cafe', owner='alice', name='Café am Markt', package_id='beispiel'))
    appdb.flush()
    feld = {
        'w': '6,50 €',
        'k': 'beleg',
        'q': {'von': 'hand', 'url': 'https://haas.example/karte', 'abruf': '2026-12-14'},
    }
    seed_values(appdb, 'alice', 'beispiel', 'cafe', 1, {
        'a-lindn': {'n': 'Café Lindner', 'o': 1}, 'a-haas1': {'n': 'Café Haas', 'o': 2},
        's-preis': {'n': 'Preis', 'b': 'Kleines Frühstück', 'o': 1}, 'z-lindn-preis': feld, 'z-haas1-preis': feld,
    })  # fmt: skip
    for key in ('a-lindn', 'z-lindn-preis'):  # Café Lindner wurde gelöscht: leer gestempelt, nicht weg
        data.put(appdb, 'alice', 'beispiel', 'cafe', 1, key, None)
    appdb.commit()
    _stores(tmp_path)
    payload = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    rows = {row['key']: row['value'] for row in payload['records']['package_data'] if row['package_id'] == 'beispiel'}
    assert rows['a-lindn'] == rows['z-lindn-preis'] == 'null' and set(rows) == {'a-lindn', 'a-haas1', 's-preis',
                                                                                'z-lindn-preis', 'z-haas1-preis'}  # fmt: skip
    engine, target = _target(tmp_path)
    try:
        backup_archive.prepare_restore(
            payload, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
        ).apply()
        version, stored = data.stored(target, 'carol', 'beispiel', 'cafe')
        assert version == 1 and stored['a-lindn'] is None and stored['z-lindn-preis'] is None
        assert stored['a-haas1'] == {'n': 'Café Haas', 'o': 2} and stored['z-haas1-preis'] == feld
        assert target.query(PackageGrant).count() == 0
    finally:
        target.close()
        engine.dispose()


def test_an_ad_and_its_picture_file_come_back_without_the_add_on_installed(appdb, tmp_path):  # noqa: F811
    """Paket 16b: die Anzeige (Schlüssel m-…) liegt in den Paketdaten, ihr Bild als Datei des Vorhabens ohne Text in dessen
    Quellen; die Sicherung trägt beides, die Wiederherstellung braucht das Paket nicht."""
    ident = 'a' * 32 + '.png'
    ref = {'type': 'attachment_ref', 'attachment_id': ident, 'name': 'bild.png', 'mime': 'image/png', 'size': 70,
           'checksum_sha256': 'b' * 64}  # fmt: skip
    appdb.add(Project(id='cafe', owner='alice', name='Café am Markt', package_id='beispiel'))
    appdb.flush()
    appdb.add(ProjectSource(id='bild', project_id='cafe', kind='file', reference=ident, title='bild.png', content='',
                            attachment=ref, truncated=False))  # fmt: skip
    anzeige = {
        'a': 'a-lindn',
        'w': 'Brunch am Bahnhof',
        'b': ident,
        'k': 'ohne',
        'q': {'von': 'hand', 'abruf': '2026-12-10'},
    }
    seed_values(appdb, 'alice', 'beispiel', 'cafe', 1, {'a-lindn': {'n': 'Café Lindner', 'o': 1}, 'm-bahnh': anzeige})
    appdb.commit()
    _stores(tmp_path)
    payload = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    rows = {row['key']: json.loads(row['value']) for row in payload['records']['package_data']}
    assert rows['m-bahnh'] == anzeige
    engine, target = _target(tmp_path)
    try:
        backup_archive.prepare_restore(
            payload, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
        ).apply()
        assert data.stored(target, 'carol', 'beispiel', 'cafe')[1]['m-bahnh'] == anzeige
        quelle = target.query(ProjectSource).one()
        assert (quelle.reference, quelle.content, quelle.attachment['mime']) == (ident, '', 'image/png')
        assert target.query(PackageGrant).count() == 0
    finally:
        target.close()
        engine.dispose()


def _first(**changes):
    def change(rows):
        rows[0].update(changes)

    return change


def _too_many(rows):
    group = [row for row in rows if row['project_id'] == 'fasten']
    rows.extend({**group[0], 'key': f'x{i}'} for i in range(data.MAX_KEYS + 1 - len(group)))


@pytest.mark.parametrize(
    ('change', 'error'),
    [
        (_first(key='Gross'), 'key'),
        (_first(key='a' * 33), 'key'),
        (_first(key=7), 'key'),
        (_first(value=json.dumps('x' * data.MAX_VALUE_BYTES)), 'value'),
        (_first(value='kein JSON'), 'value'),
        (_first(value='NaN'), 'value'),
        (_first(value='{"a":1,"a":2}'), 'value'),
        (_first(value='{"a": 1}'), 'value'),
        (_first(value=1), 'value'),
        (_first(project_id='fremd'), 'dangling'),
        (_first(project_id='unbekannt'), 'dangling'),
        (_first(project_id=None), 'dangling'),
        (_first(package_id='../addon-x'), 'package'),
        (_first(package_id='Zaehler'), 'package'),
        (_first(package_id='z' * 49), 'package'),
        (_first(owner='bob'), 'owner'),
        (_first(data_version=0), 'data version'),
        (_first(data_version=True), 'data version'),
        (_first(data_version=10_001), 'data version'),
        (_first(data_version=2), 'mixed'),
        (_first(changed_at='gestern'), 'date'),
        (_first(changed_at='1999-12-31T23:59:59'), 'date'),
        (_first(changed_at='9999-12-31T23:59:59.999999'), 'date'),
        (_first(changed_at='2026-12-01T10:00:00+01:00'), 'date'),
        (_first(changed_at=None), 'date'),
        (_first(token='geheim'), 'fields'),
        (lambda rows: rows.append(dict(rows[0])), 'duplicate'),
        (_too_many, 'too many'),
    ],
)
def test_add_on_data_this_program_would_not_have_written_is_refused_and_nothing_is_written(
    small, tmp_path, change, error
):
    broken = copy.deepcopy(small)
    rows = broken['records']['package_data']
    rows.sort(key=lambda row: (row['project_id'] != 'fasten', row['key']))
    change(rows)
    with pytest.raises(backup_archive.ArchiveError, match=error):
        backup_archive.validate(broken)
    engine, target = _target(tmp_path)
    try:
        with pytest.raises(backup_archive.ArchiveError, match=error):
            backup_archive.prepare_restore(
                broken, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
            )
        target.rollback()
        assert target.query(PackageData).count() == target.query(Project).count() == 0
    finally:
        target.close()
        engine.dispose()


def test_a_pending_deletion_must_not_erase_data_after_restoring_a_backup(small, tmp_path):
    engine, target = _target(tmp_path)
    try:
        project = Project(id='weg', owner='carol', name='Alt')
        target.add(project)
        target.flush()
        data.put(target, 'carol', 'zaehler', 'weg', 1, 'a', 5)
        data.erase(target, 'carol', 'zaehler', monotonic() + 600)
        target.delete(project)
        target.commit()
        assert not data.erased(target, 'carol')
        with pytest.raises(backup_archive.RestoreConflict, match='add-on data'):
            backup_archive.prepare_restore(
                small, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
            )
        assert not target.query(Project).count()
    finally:
        target.close()
        engine.dispose()


def test_an_account_that_already_keeps_add_on_data_is_not_a_restore_target(small, tmp_path):
    engine, target = _target(tmp_path)
    try:
        # A value left without its project, as only a database without foreign keys can hold.
        target.execute(text('PRAGMA foreign_keys=OFF'))
        target.add(PackageData(owner='carol', package_id='zaehler', project_id='weg', key='a', value='5'))
        target.commit()
        with pytest.raises(backup_archive.RestoreConflict):
            backup_archive.prepare_restore(
                small, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
            )
    finally:
        target.close()
        engine.dispose()


@pytest.mark.parametrize('stores', [False, True], indirect=True, ids=['sqlite', 'sqlcipher'])
def test_an_interrupted_restore_leaves_the_add_on_data_as_it_was(stores, monkeypatch):
    state, target, factory, gate = stores
    with state['factory'].begin() as db:
        seed_values(db, SOURCE_OWNER, 'zaehler', 'project-backup', 1, {'a': 1, 'b': 2})
    with factory.begin() as db:
        db.add(Project(id='bobs-project', owner='bob', name='Bob'))
        db.flush()
        seed_values(db, 'bob', 'zaehler', 'bobs-project', 4, {'a': 40})
        data.allow(db, 'bob', 'zaehler', 1)
    create(state)
    state.update(directory=target, factory=factory)
    apply = backup_files.RestorePlan.apply

    def fail(plan):
        apply(plan)
        raise OSError('synthetic I/O failure after the add-on data was written')

    monkeypatch.setattr(backup_files.RestorePlan, 'apply', fail)
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            backup_routes.restore_backup(
                request('restored-user', {'file_id': 'synthetic-drive-file', 'password': PASSWORD, 'confirmed': True})
            )
        )
    assert error.value.status_code == 422 and gate.restart_required
    with factory() as db:
        assert db.query(PackageData).count() == 1
        assert data.stored(db, 'bob', 'zaehler', 'bobs-project') == (4, {'a': 40})
        assert data.grant(db, 'bob', 'zaehler')[0] == 1
        assert db.get(Project, 'project-backup') is None


def test_the_dialog_counts_add_on_projects_once_and_only_the_persons(appdb, tmp_path):  # noqa: F811
    appdb.add_all(
        [
            Project(id='haus', owner='alice', name='Haus'),
            Project(id='laden', owner='alice', name='Laden', package_id='beispiel'),
            Project(id='cafe', owner='alice', name='Café', package_id='beispiel'),
            Project(id='fasten', owner='alice', name='Fasten'),
            Project(id='fremd', owner='bob', name='Fremd', package_id='beispiel'),
            Project(id='boot', owner='bob', name='Boot'),
        ]
    )
    appdb.flush()
    # A Vorhaben with values counts once, a project with values of two add-ons counts once.
    seed_values(appdb, 'alice', 'beispiel', 'cafe', 1, {'a': 1, 'b': 2})
    seed_values(appdb, 'alice', 'zaehler', 'fasten', 1, {'a': 1})
    seed_values(appdb, 'alice', 'notizen', 'fasten', 1, {'text': 'x'})
    seed_values(appdb, 'bob', 'zaehler', 'boot', 1, {'a': 99})
    appdb.commit()
    _stores(tmp_path)
    payload = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    expected = {'vorhaben': 2, 'projects': 1}
    assert backup_routes._summary(payload)['add_ons'] == expected
    assert backup_archive.add_on_overview('alice', session=appdb) == expected
    assert backup_archive.overview('alice', session=appdb, data_dir=tmp_path)['projects'] == 4
    assert backup_archive.add_on_overview('bob', session=appdb) == {'vorhaben': 1, 'projects': 1}
    assert backup_archive.add_on_overview('carol', session=appdb) == {'vorhaben': 0, 'projects': 0}


def test_vorhaben_come_back_in_their_area_without_values(appdb, tmp_path):  # noqa: F811
    appdb.add_all(
        [
            Project(id='normal', owner='alice', name='Haus'),
            Project(id='vorhaben', owner='alice', name='Töpferei', package_id='beispiel'),
            Project(id='fremd', owner='bob', name='Fremd', package_id='beispiel'),
        ]
    )
    appdb.commit()
    _stores(tmp_path)
    payload = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert payload['version'] == 19
    assert payload['records']['package_data'] == [] and payload['records']['package_erased'] == []
    assert {row['id']: row['package_id'] for row in payload['records']['projects']} == {
        'normal': None,
        'vorhaben': 'beispiel',
    }
    backup_archive.validate(payload)
    engine, target = _target(tmp_path)
    try:
        backup_archive.prepare_restore(
            copy.deepcopy(payload), 'carol', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
        ).apply()
        assert {row.name: row.package_id for row in target.query(Project)} == {'Haus': None, 'Töpferei': 'beispiel'}
    finally:
        target.close()
        engine.dispose()

    missing = copy.deepcopy(payload)
    del missing['records']['projects'][0]['package_id']
    with pytest.raises(backup_archive.ArchiveError, match='table fields'):
        backup_archive.validate(missing)
    for wrong in ('../x', 'Beispiel', 7, ''):
        changed = copy.deepcopy(payload)
        changed['records']['projects'][1]['package_id'] = wrong
        with pytest.raises(backup_archive.ArchiveError, match='project area'):
            backup_archive.validate(changed)


def test_a_vorhaben_restored_without_its_add_on_shows_board_views_and_sources_once_it_is_installed(appdb, tmp_path):  # noqa: F811
    """Alte Fassungen entfernen, „Fertig“: a current Vorhaben is saved and restored where its add-on is not installed;
    nothing of it is lost, and once the add-on is installed again its pinboard, kept views and sources are there."""
    from myai import project_board as pinboard
    from myai.base.database import ProjectSource, ProjectTableResult, ProjectTableView, ProjectTableViewVersion
    from myai.tables import views
    from test_table_views import TILE, _body as view_body, _result

    body, result = view_body(), _result('17,50 €')
    identity, revision = views.view_id('cafe', body, 'klick-0001'), views.version_id(body)
    tile = views.tile_of(TILE, identity)
    board = {
        'folders': {},
        'places': {},
        'pinned': {},
        'board': {
            'package:beispiel:noch-offen': {'on': True, 'pos': 10, 'at': 5},
            tile: {'on': True, 'pos': 20, 'at': 6},
            'files': {'on': True, 'pos': 30, 'at': 7},
        },
    }
    appdb.add(Project(id='cafe', owner='alice', name='Café am Markt', package_id='beispiel', workspace=board))
    appdb.flush()
    appdb.add(ProjectSource(id='quelle', project_id='cafe', kind='answer', reference='own-message', title='Mitbewerber',
                            content='Zwei von fünf Cafés öffnen vor 10 Uhr.'))  # fmt: skip
    appdb.add(ProjectTableView(owner='alice', project_id='cafe', id=identity, tile=tile, current=revision, at=5))
    appdb.add(ProjectTableViewVersion(owner='alice', project_id='cafe', view_id=identity, id=revision,
                                      body=views.canonical(body), at=5))  # fmt: skip
    appdb.add(ProjectTableResult(owner='alice', project_id='cafe', view_id=identity, revision=revision,
                                 id=views.result_id(result), body=views.canonical(result), at=5))  # fmt: skip
    appdb.commit()
    _stores(tmp_path)
    payload = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert payload['version'] == 19
    engine, target = _target(tmp_path)
    try:
        backup_archive.prepare_restore(
            payload, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
        ).apply()
        project = target.query(Project).one()
        assert (project.owner, project.package_id, project.workspace) == ('carol', 'beispiel', board)
        # Without the add-on only MyAI's own tiles show; the add-on's stay stored, nothing is dropped.
        assert [item['id'] for item in pinboard.shown(project, pinboard.kinds(project))['tiles']] == ['files']
        # Installed again (its listing as MyAI gives it): the pinboard is as it was, with the kept view.
        beispiel = {'id': 'beispiel', 'contract': 2, 'tiles': [
            {'id': 'noch-offen', 'name': 'Noch offen', 'default': True},
            {'id': 'ansicht', 'name': 'Ansicht', 'views': True},
        ]}  # fmt: skip
        shown = pinboard.shown(project, pinboard.kinds(project, [beispiel]))['tiles']
        assert [item['id'] for item in shown] == ['package:beispiel:noch-offen', tile, 'files']
        view = target.query(ProjectTableView).one()
        assert (view.owner, view.tile, view.current) == ('carol', tile, revision)
        assert json.loads(target.query(ProjectTableResult).one().body) == result
        source = target.query(ProjectSource).one()
        assert (source.project_id, source.title, source.content) == (
            'cafe',
            'Mitbewerber',
            'Zwei von fünf Cafés öffnen vor 10 Uhr.',
        )
    finally:
        target.close()
        engine.dispose()
