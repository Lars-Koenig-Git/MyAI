"""14a (A2) Schritt 6: how a project's tables are read goes into the backup (archive version 16). Synthetic data only."""

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

import copy  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402

import pytest  # noqa: E402

from myai import backup_archive  # noqa: E402
from myai.base.database import Project, ProjectTableChoice, ProjectTableReading  # noqa: E402
from myai.tables import reading, store  # noqa: E402
from test_backup_archive import NoFiles, appdb  # noqa: E402,F401
from test_package_backup import _stores, _target  # noqa: E402
from test_table_sync import KASSE, LAGER, _body, _id  # noqa: E402

K1, K2 = _body(word='K1'), _body(word='K2')


def _keep(db, owner, project, body, at, current=True, revision=KASSE):
    db.add(ProjectTableReading(owner=owner, project_id=project, id=_id(body), revision=revision, sheet_key='',
                               body=reading.canonical(body), at=at))  # fmt: skip
    choice = db.get(ProjectTableChoice, (owner, project, revision, ''))
    if choice is None:
        choice = ProjectTableChoice(owner=owner, project_id=project, revision=revision, sheet_key='', name='kasse.csv')
        db.add(choice)
    if current:
        choice.current = _id(body)
    choice.at = at


@pytest.fixture
def held(appdb, tmp_path):  # noqa: F811
    """alice's café follows K2 and keeps K1; a table of bob's stays out of alice's archive."""
    appdb.add_all([Project(id='cafe', owner='alice', name='Café'), Project(id='boot', owner='bob', name='Boot')])
    appdb.flush()
    _keep(appdb, 'alice', 'cafe', K1, 1)
    _keep(appdb, 'alice', 'cafe', K2, 2)
    _keep(appdb, 'bob', 'boot', _body(LAGER), 3, revision=LAGER)
    appdb.commit()
    _stores(tmp_path)
    return backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)


def test_readings_come_back_with_the_version_followed_into_an_empty_account(held, tmp_path):
    """T12: with readings the archive is version 19; a restore brings K1, K2 and the choice, waiting for the file."""
    assert held['version'] == backup_archive.VERSION == 19
    assert {row['id'] for row in held['records']['project_table_readings']} == {_id(K1), _id(K2)}
    assert [row['current'] for row in held['records']['project_table_choices']] == [_id(K2)]
    assert 'package_data' in held['records']
    engine, target = _target(tmp_path)
    try:
        backup_archive.prepare_restore(
            held, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
        ).apply()
        choice = target.query(ProjectTableChoice).one()
        assert (choice.owner, choice.project_id, choice.current, choice.name) == ('carol', 'cafe', _id(K2), 'kasse.csv')
        stored = {row.id: (row.owner, row.at, reading.checked(json.loads(row.body)))
                  for row in target.query(ProjectTableReading)}  # fmt: skip
        assert stored == {_id(K1): ('carol', 1, K1), _id(K2): ('carol', 2, K2)}
    finally:
        target.close()
        engine.dispose()


def test_the_name_of_a_known_export_and_the_answer_about_refunds_come_back_with_the_restore(appdb, tmp_path):  # noqa: F811
    """Teil B: ``format`` and ``voids`` (with the answer) stay in the reading through the archive."""
    appdb.add(Project(id='cafe', owner='alice', name='Café'))
    appdb.flush()
    voids = {'role': 'status', 'words': ['refunded', 'voided'], 'partial': [], 'answer': 'skip'}
    shop = _body(word='Shop', format='Shop, Bestellungen', voids=voids, roles={'status': 1})
    _keep(appdb, 'alice', 'cafe', shop, 1)
    appdb.commit()
    _stores(tmp_path)
    archive = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert json.loads(archive['records']['project_table_readings'][0]['body'])['voids'] == voids
    engine, target = _target(tmp_path)
    try:
        backup_archive.prepare_restore(
            archive, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
        ).apply()
        body = json.loads(target.query(ProjectTableReading).one().body)
        assert body['format'] == 'Shop, Bestellungen' and body['voids'] == voids
        assert reading.checked(body) == shop
    finally:
        target.close()
        engine.dispose()


def test_without_readings_the_archive_keeps_its_version(appdb, tmp_path):  # noqa: F811
    appdb.add(Project(id='cafe', owner='alice', name='Café'))
    appdb.commit()
    _stores(tmp_path)
    payload = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert payload['version'] == 19
    assert payload['manifest']['omitted_files'] == []
    for name in (*backup_archive._TABLE_PARTS, 'package_data', 'package_erased'):
        assert payload['records'][name] == []
        assert name in payload['manifest']['included']
        broken = copy.deepcopy(payload)
        del broken['records'][name]
        with pytest.raises(backup_archive.ArchiveError, match='record collections'):
            backup_archive.validate(broken)


def _first(collection, **changes):
    def change(payload):
        payload['records'][collection][0].update(changes)

    return change


@pytest.mark.parametrize(
    'change',
    [
        pytest.param(_first('project_table_readings', id='f' * 64), id='id-not-the-hash'),
        pytest.param(_first('project_table_readings', body='{}'), id='body-no-reading'),
        pytest.param(_first('project_table_readings', revision=LAGER), id='body-of-another-table'),
        pytest.param(
            lambda payload: payload['records']['project_table_readings'][0].update(
                body=' ' + payload['records']['project_table_readings'][0]['body']
            ),
            id='body-not-canonical',
        ),
        pytest.param(_first('project_table_choices', current='c' * 64), id='followed-version-missing'),
        pytest.param(_first('project_table_choices', current=''), id='empty-instead-of-none'),
        pytest.param(_first('project_table_choices', project_id='boot'), id='foreign-project'),
        pytest.param(_first('project_table_choices', owner='bob'), id='foreign-owner'),
        pytest.param(_first('project_table_readings', extra=1), id='unknown-field'),
        pytest.param(lambda payload: payload['records']['project_table_choices'].clear(), id='reading-without-table'),
        pytest.param(lambda payload: payload['records'].pop('project_table_choices'), id='collection-missing'),
        pytest.param(lambda payload: payload.update(version=15), id='readings-in-version-15'),
    ],
)
def test_readings_this_program_would_not_have_written_are_refused_before_anything_is_written(held, change):
    broken = copy.deepcopy(held)
    change(broken)
    with pytest.raises(backup_archive.ArchiveError):
        backup_archive.validate(broken)


def test_more_versions_than_a_table_keeps_are_refused(held):
    broken = copy.deepcopy(held)
    rows = broken['records']['project_table_readings']
    for n in range(store.MAX_VERSIONS):
        body = _body(word=f'W{n}')
        rows.append({**rows[0], 'id': _id(body), 'body': reading.canonical(body), 'at': 10 + n})
    with pytest.raises(backup_archive.ArchiveError):
        backup_archive.validate(broken)


def test_a_damaged_reading_leaves_out_only_its_project(appdb, tmp_path):  # noqa: F811
    appdb.add_all([Project(id='cafe', owner='alice', name='Café'), Project(id='lager', owner='alice', name='Lager')])
    appdb.flush()
    _keep(appdb, 'alice', 'cafe', K1, 1)
    _keep(appdb, 'alice', 'lager', _body(LAGER), 2, revision=LAGER)
    appdb.flush()
    appdb.get(ProjectTableReading, ('alice', 'cafe', _id(K1))).body = '{"kaputt": '
    appdb.commit()
    _stores(tmp_path)
    payload = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert payload['version'] == 19
    assert {row['project_id'] for row in payload['records']['project_table_choices']} == {'lager'}
    assert {row['project_id'] for row in payload['records']['project_table_readings']} == {'lager'}


def test_the_mark_of_clearing_all_files_comes_back_with_the_restore(appdb, tmp_path):  # noqa: F811
    from myai.base.database import ProjectTableCleared

    appdb.add(Project(id='cafe', owner='alice', name='Café'))
    appdb.flush()
    store.clear_readings(appdb, 'alice')
    appdb.commit()
    mark = appdb.get(ProjectTableCleared, ('alice', 'cafe')).at
    _stores(tmp_path)
    payload = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert payload['version'] == 19 and payload['records']['project_table_cleared'][0]['at'] == mark
    broken = copy.deepcopy(payload)
    broken['records']['project_table_cleared'].append(dict(broken['records']['project_table_cleared'][0]))
    with pytest.raises(backup_archive.ArchiveError):
        backup_archive.validate(broken)
    engine, target = _target(tmp_path)
    try:
        backup_archive.prepare_restore(
            payload, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
        ).apply()
        assert target.get(ProjectTableCleared, ('carol', 'cafe')).at == mark
    finally:
        target.close()
        engine.dispose()


ID = 'e' * 32 + '.csv'
CSV = b'Datum;Betrag\n07.12.2026;2,50\n'
GROSS = 'c' * 64


class _Uploads:
    """The archive's uploads: one normal table file's bytes under ``ID``."""

    @staticmethod
    def collect_files(owner, *, data_dir, records):
        return [], {'source_owner': owner, 'uploads': {ID: {}}}

    @staticmethod
    def prepare_files(files, owner, *, data_dir, records):
        return type('FilePlan', (), {'mutable_paths': (), 'apply': lambda self: None})()


@pytest.fixture
def directory(appdb, tmp_path):  # noqa: F811
    """alice's café holds a normal file (bytes among the uploads) and a large one (40 MB, never in a backup)."""
    from myai.base.database import ProjectTableCopy, ProjectTableFile

    revision = hashlib.sha256(CSV).hexdigest()
    ref = {'type': 'attachment_ref', 'attachment_id': ID, 'name': 'kasse.csv', 'mime': 'text/csv', 'size': len(CSV),
           'checksum_sha256': revision}  # fmt: skip
    appdb.add(Project(id='cafe', owner='alice', name='Café'))
    appdb.flush()
    for name, rev, size, large in (('kasse.csv', revision, len(CSV), False), ('gross.csv', GROSS, 40 << 20, True)):
        appdb.add(ProjectTableFile(owner='alice', project_id='cafe', revision=rev, name=name, kind='csv', size=size,
                                   large=large, home='pc', home_name='PC', state='here', at=5))  # fmt: skip
    appdb.add(ProjectTableCopy(owner='alice', revision=revision, place='upload:' + ID, size=len(CSV), absent=False,
                               attachment=json.dumps(ref)))  # fmt: skip
    appdb.add(ProjectTableCopy(owner='alice', revision=GROSS, place='store:' + 'f' * 32, size=40 << 20, absent=False))
    appdb.commit()
    _stores(tmp_path)
    return revision


def test_a_normal_table_file_comes_back_with_its_upload_and_a_large_one_waits_to_be_assigned(
    appdb, directory, tmp_path
):  # noqa: F811,E501
    """A3 Schritt 6: the normal file's copy names its upload; the large one is named in ``omitted_files`` and comes
    back as „War nicht in der Sicherung“ until „Datei zuordnen“."""
    from myai.base.database import ProjectTableCopy, ProjectTableFile
    from myai.tables import files

    payload = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=_Uploads)
    assert payload['version'] == 19
    assert payload['manifest']['omitted_files'] == [
        {'project': 'cafe', 'name': 'gross.csv', 'size': 40 << 20, 'revision': GROSS, 'reason': 'large'}
    ]
    assert [row['revision'] for row in payload['records']['project_table_copies']] == [directory]
    assert backup_archive.left_out_tables('alice', session=appdb) == [
        {'name': 'gross.csv', 'size': 40 << 20, 'reason': 'large'}
    ]
    engine, target = _target(tmp_path)
    try:
        backup_archive.prepare_restore(
            payload, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=_Uploads
        ).apply()
        assert {row.revision: row.state for row in target.query(ProjectTableFile)} == {directory: 'here', GROSS: 'here'}
        copies = {row.revision: (row.place, row.absent) for row in target.query(ProjectTableCopy)}
        assert copies == {directory: ('upload:' + ID, False), GROSS: ('', True)}
        absent = target.get(ProjectTableCopy, ('carol', GROSS))
        assert files.state(target.get(ProjectTableFile, ('carol', 'cafe', GROSS)), absent)[0] == 'omitted'
        assert 'nicht in der Sicherung' in str(files._elsewhere(target, 'carol', GROSS, absent))
        with pytest.raises(backup_archive.RestoreConflict):
            backup_archive.prepare_restore(payload, 'carol', session=target, data_dir=tmp_path / 'target',
                                           files_helper=_Uploads)  # fmt: skip
    finally:
        target.close()
        engine.dispose()


class _NoUploads(_Uploads):
    """The normal file's upload is gone: nothing of it comes into the archive."""

    @staticmethod
    def collect_files(owner, *, data_dir, records):
        return [], {'source_owner': owner, 'uploads': {}}


def test_a_normal_file_whose_bytes_are_gone_is_named_as_left_out_and_waits_after_the_restore(
    appdb,  # noqa: F811
    directory,
    tmp_path,
):
    """Prüfbefund 3: fehlen die Bytes einer normalen Datei, nennt das Archiv sie (``missing``), die Prüfung sagt nie
    „es fehlt nichts“, und nach der Rücksicherung wartet sie auf „Datei zuordnen“."""
    from myai.app import backup_routes
    from myai.base.database import ProjectTableCopy

    payload = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=_NoUploads)
    assert sorted((item['name'], item['reason']) for item in payload['manifest']['omitted_files']) == [
        ('gross.csv', 'large'),
        ('kasse.csv', 'missing'),
    ]
    assert payload['records']['project_table_copies'] == []
    assert {item['reason'] for item in backup_routes._summary(payload)['omitted']} == {'large', 'missing'}
    engine, target = _target(tmp_path)
    try:
        backup_archive.prepare_restore(
            payload, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=_NoUploads
        ).apply()
        copies = {row.revision: (row.place, row.absent) for row in target.query(ProjectTableCopy)}
        assert copies == {directory: ('', True), GROSS: ('', True)}
    finally:
        target.close()
        engine.dispose()


def _copy(**changes):
    def change(payload):
        payload['records']['project_table_copies'][0].update(changes)

    return change


@pytest.mark.parametrize(
    'change',
    [
        pytest.param(lambda payload: payload['manifest']['omitted_files'].clear(), id='large-file-not-named'),
        pytest.param(lambda payload: payload['manifest'].pop('omitted_files'), id='no-omitted-list'),
        pytest.param(lambda payload: payload['records']['file_metadata']['uploads'].clear(), id='upload-missing'),
        pytest.param(_copy(place='upload:' + 'd' * 32 + '.csv'), id='another-upload'),
        pytest.param(_copy(size=1), id='size-differs'),
        pytest.param(_copy(absent=True), id='absent-copy'),
        pytest.param(
            lambda payload: payload['records']['project_table_files'].pop(
                next(n for n, row in enumerate(payload['records']['project_table_files']) if not row['large'])
            ),
            id='copy-without-its-file',
        ),
        pytest.param(
            lambda payload: payload['records']['project_table_files'][0].update(size=1 << 40), id='file-too-big'
        ),
    ],
)
def test_a_table_directory_this_program_would_not_have_written_is_refused(directory, appdb, tmp_path, change):  # noqa: F811
    payload = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=_Uploads)
    backup_archive.validate(payload)
    broken = copy.deepcopy(payload)
    change(broken)
    with pytest.raises(backup_archive.ArchiveError):
        backup_archive.validate(broken)


def test_kept_views_and_their_results_come_back_with_the_restore(appdb, tmp_path):  # noqa: F811
    """14c: behaltene Ansichten mit Fassungen und Ergebnis gehen in die Sicherung und kommen zurück; eine Sicherung,
    deren Fassung nicht zu ihrer Kennung passt, wird abgelehnt."""
    from myai.base.database import ProjectTableResult, ProjectTableView, ProjectTableViewVersion
    from myai.tables import views
    from test_table_views import TILE, _body as view_body, _result

    appdb.add_all([Project(id='cafe', owner='alice', name='Café')])
    appdb.flush()
    body = view_body()
    identity = views.view_id('cafe', body, 'klick-0001')
    revision = views.version_id(body)
    result = _result('17,50 €')
    appdb.add(ProjectTableView(owner='alice', project_id='cafe', id=identity, tile=views.tile_of(TILE, identity),
                               current=revision, at=5))  # fmt: skip
    appdb.add(ProjectTableViewVersion(owner='alice', project_id='cafe', view_id=identity, id=revision,
                                      body=views.canonical(body), at=5))  # fmt: skip
    appdb.add(ProjectTableResult(owner='alice', project_id='cafe', view_id=identity, revision=revision,
                                 id=views.result_id(result), body=views.canonical(result), at=5))  # fmt: skip
    appdb.commit()
    _stores(tmp_path)
    archive = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert [row['id'] for row in archive['records']['project_table_views']] == [identity]
    engine, target = _target(tmp_path)
    try:
        backup_archive.prepare_restore(
            archive, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
        ).apply()
        view = target.query(ProjectTableView).one()
        assert (view.owner, view.current) == ('carol', revision)
        assert json.loads(target.query(ProjectTableResult).one().body) == result
    finally:
        target.close()
        engine.dispose()
    broken = copy.deepcopy(archive)
    broken['records']['project_table_view_versions'][0]['body'] = views.canonical(view_body(titel='Anders'))
    with pytest.raises(backup_archive.ArchiveError):
        backup_archive.validate(broken)


def test_the_mark_of_a_deleted_view_comes_back_with_the_restore(appdb, tmp_path):  # noqa: F811
    """Paket 15, Weg A: eine gelöschte Ansicht bleibt als Marke (ohne Fassungen und Ergebnis) in der Sicherung und
    kommt zurück; eine Marke mit Fassung wird abgelehnt."""
    from myai.base.database import ProjectTableView
    from myai.tables import views
    from test_table_views import TILE, _body as view_body

    appdb.add_all([Project(id='cafe', owner='alice', name='Café')])
    appdb.flush()
    identity = views.view_id('cafe', view_body(), 'klick-0001')
    appdb.add(ProjectTableView(owner='alice', project_id='cafe', id=identity, tile=views.tile_of(TILE, identity),
                               current='', at=7))  # fmt: skip
    appdb.commit()
    _stores(tmp_path)
    archive = backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)
    assert [(row['id'], row['current']) for row in archive['records']['project_table_views']] == [(identity, '')]
    engine, target = _target(tmp_path)
    try:
        backup_archive.prepare_restore(
            archive, 'carol', session=target, data_dir=tmp_path / 'target', files_helper=NoFiles
        ).apply()
        view = target.query(ProjectTableView).one()
        assert (view.owner, view.current, view.at) == ('carol', '', 7)
    finally:
        target.close()
        engine.dispose()
    broken = copy.deepcopy(archive)
    broken['records']['project_table_view_versions'] = [
        {'owner': 'alice', 'project_id': 'cafe', 'view_id': identity, 'id': 'a' * 64, 'body': '{}', 'at': 7}
    ]
    with pytest.raises(backup_archive.ArchiveError):
        backup_archive.validate(broken)
