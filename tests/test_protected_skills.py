import sqlite3
import sys
from pathlib import Path

import pytest

from myai.app import brain_json
from myai.backup_files import collect_files, prepare_files
from myai.services.memory.skills import SkillsManager


@pytest.fixture
def storage(monkeypatch):
    monkeypatch.setattr(brain_json, '_directory', None)
    monkeypatch.setattr(brain_json, '_codec', None)
    return lambda path: brain_json.configure(path, b'k' * 32)


def test_v1_upgrade_recovers_from_interruption_and_rejects_path_swap(tmp_path, monkeypatch, storage):
    storage(tmp_path)
    skill = tmp_path / 'skills' / 'general' / 'example' / 'SKILL.md'
    skill.parent.mkdir(parents=True)
    skill.write_bytes(b'Private skill text')
    usage = tmp_path / 'skills' / '_usage.json'
    usage.write_bytes(b'{"private": {}}')
    legacy = tmp_path / 'skills.json'
    legacy.write_bytes(b'[{"title":"private legacy"}]')
    conn = sqlite3.connect(':memory:')
    conn.execute('PRAGMA user_version = 1')
    original_sync = brain_json._sync_dir

    def interrupt(path):
        if path == skill.parent:
            raise OSError('interrupted')
        original_sync(path)

    with monkeypatch.context() as m:
        m.setattr(brain_json, '_sync_dir', interrupt)
        with pytest.raises(OSError, match='interrupted'):
            brain_json.upgrade_media(tmp_path, conn)
    assert conn.execute('PRAGMA user_version').fetchone() == (1,)
    brain_json.upgrade_media(tmp_path, conn)
    assert conn.execute('PRAGMA user_version').fetchone() == (2,)
    for path in (skill, usage, legacy):
        assert path.read_bytes().startswith(brain_json.MAGIC)
        assert b'private' not in path.read_bytes().lower()
    assert brain_json.read(skill) == b'Private skill text'
    other = skill.parent / 'other.md'
    other.write_bytes(skill.read_bytes())
    with pytest.raises(brain_json.BrainFileError):
        brain_json.read(other)


def test_protected_bundle_usage_rename_and_backup_restore(tmp_path, storage):
    source = tmp_path / 'source'
    source.mkdir()
    storage(source)
    manager = SkillsManager(str(source))
    manager.import_bundle_from_files(
        {
            'SKILL.md': '---\nname: guide\ndescription: Synthetic secret\ncategory: imported\n---\n\n# Guide\n',
            'references/example.txt': 'private reference',
        },
        owner='alice',
    )
    manager.record_use('guide', owner='alice')
    assert manager.read_skill_reference('guide', 'references/example.txt', owner='alice') == 'private reference'
    assert manager.update_skill('guide', {'name': 'new-guide'}, owner='alice')
    assert manager.read_skill_reference('new-guide', 'references/example.txt', owner='alice') == 'private reference'
    assert manager.load('alice')[0]['uses'] == 1
    for path in (source / 'skills').rglob('*'):
        if path.is_file():
            assert path.read_bytes().startswith(brain_json.MAGIC)
            assert b'private' not in path.read_bytes().lower()
    records = {'gallery_images': [], 'sessions': [], 'projects': [], 'notes': [], 'calendars': [], 'documents': []}
    files, metadata = collect_files('alice', data_dir=source, records=records)
    target = tmp_path / 'target'
    target.mkdir()
    storage(target)
    plan = prepare_files(files, 'bob', data_dir=target, records={**records, 'file_metadata': metadata})
    plan.apply()
    restored = SkillsManager(str(target))
    assert restored.load('bob')[0]['name'] == 'new-guide'
    assert restored.load('bob')[0]['uses'] == 1
    assert restored.read_skill_reference('new-guide', 'references/example.txt', owner='bob') == 'private reference'
    for path in (target / 'skills').rglob('*'):
        if path.is_file():
            assert path.read_bytes().startswith(brain_json.MAGIC)
            assert b'private' not in path.read_bytes().lower()


@pytest.mark.parametrize('protected', [False, True])
def test_user_rename_preserves_skill_and_usage(tmp_path, storage, protected):
    from myai.api.auth_routes import _rename_skill_files

    if protected:
        storage(tmp_path)
    manager = SkillsManager(str(tmp_path))
    manager.add_skill(name='example', description='Example', owner='alice', source='user')
    manager.record_use('example', owner='alice')
    _rename_skill_files(tmp_path / 'skills', 'alice', 'bob')
    assert manager.load('alice') == []
    assert manager.load('bob')[0]['uses'] == 1
    for path in (tmp_path / 'skills').rglob('*'):
        if path.is_file():
            assert path.read_bytes().startswith(brain_json.MAGIC) is protected
