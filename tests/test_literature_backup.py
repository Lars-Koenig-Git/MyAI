"""Literatur 3: the literature collection of a project in the backup."""

import copy
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from test_backup_archive import NoFiles, appdb  # noqa: F401
from test_literature_sync import _search, _state, _work
from myai import backup_archive
from myai import literature_collection as collection
from myai.base.database import (
    Base,
    Project,
    ProjectLiterature,
    ProjectLiteratureRemoved,
    ProjectLiteratureSearch,
)

REMOVED_AT = '2026-12-04T08:00:00'


def _held():
    return _state(
        [
            _work(1),
            _work(2, thumb=1, user_note='Für das Kapitel 2', changed_at='2026-12-03T09:00:00', retracted=True),
            _work(3, source_kind='search', source_id='', source_label='fasting', model_note=None, model_reason=''),
        ],
        removed=[['W9', REMOVED_AT]],
        searches=[_search(0), _search(1, kind='broad')],
    )


@pytest.fixture
def archive(appdb, tmp_path):  # noqa: F811
    appdb.add_all(
        [
            Project(id='fasten', owner='alice', name='Fasten'),
            Project(id='leer', owner='alice', name='Leer'),
            Project(id='fremd', owner='bob', name='Fremd'),
        ]
    )
    appdb.flush()
    collection.apply_state(appdb, 'alice', 'fasten', _held())
    collection.apply_state(appdb, 'bob', 'fremd', _state([_work(7, title='Nur für Bob')]))
    appdb.commit()
    (tmp_path / 'memory.json').write_text('[]')
    (tmp_path / 'user_prefs.json').write_text(json.dumps({'_users': {}}))
    return backup_archive.collect('alice', session=appdb, data_dir=tmp_path, files_helper=NoFiles)


def _restore(payload, directory):
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    target = sessionmaker(bind=engine)()
    directory.mkdir()
    (directory / 'memory.json').write_text('[]')
    (directory / 'user_prefs.json').write_text(json.dumps({'_users': {}}))
    backup_archive.prepare_restore(payload, 'carol', session=target, data_dir=directory, files_helper=NoFiles).apply()
    target.commit()
    return target, engine


def test_the_backup_holds_the_collection_of_this_person_only(archive):
    assert archive['version'] == 19
    assert set(backup_archive._LITERATURE_TABLES) <= set(archive['manifest']['included'])
    records = archive['records']
    assert sorted(row['openalex_id'] for row in records['project_literature']) == ['W1', 'W2', 'W3']
    assert [(row['openalex_id'], row['removed_at']) for row in records['project_literature_removed']] == [
        ('W9', REMOVED_AT)
    ]
    assert sorted(row['query'] for row in records['project_literature_searches']) == [
        'fasting AND memory 0',
        'fasting AND memory 1',
    ]
    for table in backup_archive._LITERATURE_TABLES:
        assert {(row['owner'], row['project_id']) for row in records[table]} == {('alice', 'fasten')}
    assert 'Nur für Bob' not in json.dumps(archive, ensure_ascii=False)


def test_a_restore_brings_the_collection_back_and_what_was_removed_stays_removed(archive, tmp_path):
    target, engine = _restore(archive, tmp_path / 'target')
    try:
        assert collection.state(target, 'fasten') == _held()
        assert collection.is_empty(collection.state(target, 'leer'))
        for model in (ProjectLiterature, ProjectLiteratureSearch, ProjectLiteratureRemoved):
            assert {row.owner for row in target.query(model)} == {'carol'}
        shown = {work['openalex_id']: work for work in collection.listing(target, 'carol', 'fasten')}
        assert (shown['W2']['thumb'], shown['W2']['note'], shown['W2']['retracted']) == (1, 'Für das Kapitel 2', True)
        # Another device that still holds the removed work does not bring it back, here or there.
        late = _state([_work(9, added_at='2026-12-01T10:00:00'), _work(4)])
        assert collection.merge_into(target, 'carol', 'fasten', late)
        assert [work['openalex_id'] for work in collection.state(target, 'fasten')['works']] == [
            'W1',
            'W2',
            'W3',
            'W4',
        ]
        assert collection.state(target, 'fasten')['removed'] == [['W9', REMOVED_AT]]
    finally:
        target.close()
        engine.dispose()


def _first(table, **changes):
    def change(records):
        records[table][0].update(changes)

    return change


def _doubled(table, **changes):
    def change(records):
        records[table].append({**records[table][0], 'id': 'second-row', **changes})

    return change


@pytest.mark.parametrize(
    ('change', 'error'),
    [
        (_first('project_literature', project_id='fremd'), 'dangling'),
        (_first('project_literature_searches', project_id='unknown'), 'dangling'),
        (_first('project_literature_removed', project_id='unknown'), 'dangling'),
        (_first('project_literature', owner='bob'), 'owner'),
        (_first('project_literature_removed', openalex_id='W1'), 'literature'),
        (_first('project_literature_removed', openalex_id='https://evil.example/W1'), 'literature'),
        (_first('project_literature_removed', removed_at='2026-12-04T08:00:00+01:00'), 'literature'),
        (_first('project_literature', thumb=5), 'literature'),
        (_first('project_literature', authors='{"a": 1}'), 'literature'),
        (_first('project_literature', dois='kein JSON'), 'literature'),
        (_first('project_literature', free_url='javascript:alert(1)'), 'literature'),
        (_first('project_literature', added_at='gestern'), 'literature'),
        (_first('project_literature', title='x' * 5000), 'literature'),
        (_first('project_literature_searches', position=-1), 'literature'),
        (_first('project_literature_searches', searched_on='irgendwann'), 'literature'),
        (_doubled('project_literature'), 'literature'),
        (_doubled('project_literature_searches'), 'literature'),
        (_doubled('project_literature_removed'), 'literature'),
    ],
)
def test_a_collection_that_this_program_would_not_have_written_is_refused(archive, tmp_path, change, error):
    broken = copy.deepcopy(archive)
    change(broken['records'])
    with pytest.raises(backup_archive.ArchiveError, match=error):
        backup_archive.validate(broken)
