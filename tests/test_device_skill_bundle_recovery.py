import base64
from pathlib import Path
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials
from myai.app import brain_json
from myai.services.memory.skills import SkillsManager
from myai.base import secret_storage

from myai.app import device_skill_bundle_recovery as r
from myai.app import device_skill_bundle_records as codec


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    monkeypatch.setattr(brain_json, '_codec', None)
    monkeypatch.setattr(brain_json, '_directory', None)
    brain_json.configure(tmp_path, b'b' * 32)
    engine = create_engine(f'sqlite:///{tmp_path / "db"}')
    yield SkillsManager(str(tmp_path)), sessionmaker(bind=engine), tmp_path
    engine.dispose()


def metadata(name='one', owner='alice'):
    return f'---\nname: {name}\ncategory: personal\nowner: {owner}\nstatus: draft\n---\nbody\n'.encode()


def setup(ctx, ident, files):
    manager, _, root = ctx
    for path, data in files.items():
        p = root / 'skills' / ident / path
        p.parent.mkdir(parents=True, exist_ok=True)
        r.atomic_write_bytes(p, data)


def stage(ctx, changes):
    manager, sessions, _ = ctx
    with sessions.begin() as db:
        r.stage_bundle_sync(db, manager, 'alice', changes)


def test_interrupted_each_write_and_deletion(ctx, monkeypatch):
    manager, sessions, root = ctx
    before = {'SKILL.md': metadata(), 'refs/old.txt': b'old', 'keep.txt': b'keep'}
    after = {'SKILL.md': metadata() + b'new', 'refs/new.txt': b'new', 'keep.txt': b'changed'}
    setup(ctx, 'personal/one', before)
    stage(ctx, [('personal/one', before, after)])
    with sessions() as db:
        (value,) = db.execute(text('select payload from myai_device_skill_bundle_intent')).one()
        assert value.startswith('enc:') and 'alice' not in value
    write = r.atomic_write_bytes

    def fail(path, data):
        if path.name == 'new.txt':
            raise OSError('injected')
        write(path, data)

    with monkeypatch.context() as m:
        m.setattr(r, 'atomic_write_bytes', fail)
        with pytest.raises(r.SkillBundleSyncRecoveryError):
            r.finish_bundle_sync(sessions, manager)
    assert r.finish_bundle_sync(sessions, manager)
    assert not r.finish_bundle_sync(sessions, manager)
    for path, data in after.items():
        p = root / 'skills/personal/one' / path
        assert p.read_bytes().startswith(brain_json.MAGIC)
        assert r.read_file_bytes(p, limit=400000) == data
    assert not (root / 'skills/personal/one/refs/old.txt').exists()


def test_unexplained_state_blocks_all_writes(ctx):
    manager, sessions, root = ctx
    a = {'SKILL.md': metadata(), 'a.txt': b'a'}
    b = {'SKILL.md': metadata('two'), 'b.txt': b'b'}
    stage(ctx, [('personal/one', None, a), ('personal/two', None, b)])
    setup(ctx, 'personal/two', b)  # second bundle after first is still missing
    with pytest.raises(r.SkillBundleSyncRecoveryError):
        r.finish_bundle_sync(sessions, manager)
    assert not (root / 'skills/personal/one').exists()
    assert r.read_file_bytes(root / 'skills/personal/two/b.txt', limit=10) == b'b'


def test_unknown_files_and_foreign_owner_preserved(ctx):
    manager, sessions, root = ctx
    before = {'SKILL.md': metadata(), 'a.txt': b'old'}
    setup(ctx, 'personal/one', before)
    stage(ctx, [('personal/one', before, None)])
    setup(ctx, 'personal/one', {'untracked.txt': b'outside'})
    with pytest.raises(r.SkillBundleSyncRecoveryError):
        r.finish_bundle_sync(sessions, manager)
    assert r.read_file_bytes(root / 'skills/personal/one/untracked.txt', limit=100) == b'outside'
    assert r.read_file_bytes(root / 'skills/personal/one/a.txt', limit=100) == b'old'


def test_invalid_later_transition_leaves_no_intent(ctx):
    _, sessions, root = ctx
    good = {'SKILL.md': metadata(), 'a.txt': b'a'}
    with pytest.raises(r.SkillBundleSyncRecoveryError):
        stage(ctx, [('personal/one', None, good), ('personal/two', None, {'SKILL.md': metadata('two'), '../x': b'x'})])
    assert not (root / 'skills/personal/one').exists()
    with sessions() as db:
        assert not r._rows(db)


@pytest.mark.parametrize('unsafe', ['../out.md', 'Refs/CON.md', 'refs/skill.md', 'nested\\file.txt'])
def test_codec_rejects_unportable_resource_paths(unsafe):
    with pytest.raises(ValueError):
        codec.validate_files({'SKILL.md': metadata(), unsafe: b'example'})


def test_codec_refuses_case_collisions_across_parent_directories_and_binary():
    before = {'SKILL.md': metadata(), 'Refs/one.txt': b'one'}
    after = {'SKILL.md': metadata(), 'refs/two.txt': b'two'}
    with pytest.raises(ValueError, match='path collision'):
        codec.validate_transition_paths(before, after)
    with pytest.raises(ValueError, match='not portable'):
        codec.validate_bundle_identity('personal/aux')


@pytest.mark.parametrize('resource', ['AB==', 'AA===', 'AA==\n', 'dGV4dA==', '_w==', ''])
def test_binary_wire_rejects_noncanonical_base64(resource):
    record = {
        'kind': 'skill',
        'id': 'personal/one',
        'values': {
            'markdown': metadata(owner=codec._PLACEHOLDER).decode(),
            'binary_resources': {'ref.dat': resource},
        },
    }
    with pytest.raises(ValueError):
        codec.normalize(record)


def test_binary_wire_enforces_decoded_sizes_and_rejects_overlapping_paths():
    data = b'\0' * codec.MAX_RESOURCE_BYTES
    key = 'references/figure.bin'
    values = {
        'markdown': metadata(owner=codec._PLACEHOLDER).decode(),
        'binary_resources': {key: base64.b64encode(data).decode('ascii')},
    }
    record = {'kind': 'skill', 'id': 'personal/one', 'values': values}
    assert codec.normalize(record) == record
    for other in (key, key.upper(), key + '/child.txt'):
        values['resources'] = {other: 'text'}
        with pytest.raises(ValueError):
            codec.normalize(record)
    del values['resources']
    values['binary_resources'][key] = base64.b64encode(data + b'\0').decode('ascii')
    with pytest.raises(ValueError):
        codec.normalize(record)


def test_binary_journal_recovers_updated_encrypted_bytes(ctx, monkeypatch):
    manager, sessions, root = ctx
    path = root / 'skills/personal/one/refs/chart.bin'
    before = {'SKILL.md': metadata(), 'refs/chart.bin': b'old\0\xff'}
    after = {**before, 'refs/chart.bin': b'new\0\x8f', 'refs/table.dat': b'parts\0next'}
    setup(ctx, 'personal/one', before)
    stage(ctx, [('personal/one', before, after)])
    with sessions() as db:
        (row,) = r._rows(db)
        assert '"version":2' in row.payload
    original = r.atomic_write_bytes

    def interrupted(file, content):
        if file.name == 'table.dat':
            raise OSError('injected')
        original(file, content)

    with monkeypatch.context() as m:
        m.setattr(r, 'atomic_write_bytes', interrupted)
        with pytest.raises(r.SkillBundleSyncRecoveryError):
            r.finish_bundle_sync(sessions, manager)
    assert r.finish_bundle_sync(sessions, manager)
    assert not r.finish_bundle_sync(sessions, manager)
    assert path.read_bytes().startswith(brain_json.MAGIC)
    assert r.read_file_bytes(path, limit=100) == after['refs/chart.bin']
    assert r.read_file_bytes(path.with_name('table.dat'), limit=100) == b'parts\0next'
    assert manager.read_skill_reference('one', 'refs/table.dat', owner='alice') is None


def test_delete_interruption_cleans_only_recorded_directories(ctx, monkeypatch):
    manager, sessions, root = ctx
    before = {'SKILL.md': metadata(), 'refs/a.txt': b'a', 'refs/b.txt': b'b'}
    setup(ctx, 'personal/one', before)
    stage(ctx, [('personal/one', before, None)])
    original = Path.unlink

    def fail(path, *args, **kwargs):
        if path.name == 'b.txt':
            raise OSError('injected')
        return original(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(Path, 'unlink', fail)
        with pytest.raises(r.SkillBundleSyncRecoveryError):
            r.finish_bundle_sync(sessions, manager)
    assert r.finish_bundle_sync(sessions, manager)
    assert not (root / 'skills/personal/one').exists()


def test_foreign_owner_rejected_without_resource_read(ctx, monkeypatch):
    manager, sessions, root = ctx
    before = {'SKILL.md': metadata(), 'a.txt': b'old'}
    setup(ctx, 'personal/one', before)
    stage(ctx, [('personal/one', before, None)])
    setup(ctx, 'personal/one', {'SKILL.md': metadata(owner='bob')})
    original = r.read_file_bytes

    def read(path, **kwargs):
        assert path.name != 'a.txt'
        return original(path, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(r, 'read_file_bytes', read)
        with pytest.raises(r.SkillBundleSyncRecoveryError):
            r.finish_bundle_sync(sessions, manager)
    assert r.read_file_bytes(root / 'skills/personal/one/a.txt', limit=100) == b'old'


def test_symlink_and_new_empty_directory_block_replay(ctx):
    manager, sessions, root = ctx
    after = {'SKILL.md': metadata(), 'refs/a.txt': b'a'}
    stage(ctx, [('personal/one', None, after)])
    bundle = root / 'skills/personal/one'
    bundle.mkdir(parents=True)
    (bundle / 'untracked').mkdir()
    with pytest.raises(r.SkillBundleSyncRecoveryError):
        r.finish_bundle_sync(sessions, manager)
    (bundle / 'untracked').rmdir()
    (bundle / 'refs').symlink_to(root, target_is_directory=True)
    with pytest.raises(r.SkillBundleSyncRecoveryError):
        r.finish_bundle_sync(sessions, manager)
    assert not (bundle / 'SKILL.md').exists()
