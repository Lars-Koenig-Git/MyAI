import asyncio
import copy
from datetime import datetime
import hashlib
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, null
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # only the established synthetic import setup
from assistant_patch import patch_assistant
from myai.base.database import (
    Base,
    CalendarCal,
    CalendarEvent,
    ChatMessage,
    ChatMessageVersion,
    Contact,
    Document,
    DocumentEditorRecovery,
    DocumentProposal,
    GalleryAlbum,
    GalleryImage,
    Note,
    Project,
    ProjectChatMail,
    ProjectEvent,
    ProjectSource,
    ProviderAuthSession,
    Session,
)
from myai import backup_archive, backup_files
from myai.app import backup_routes, backup_gate
from myai.api.document_helpers import document_revision
from test_backup_files import _source_data, SOURCE_OWNER, UPLOAD_ID

PASSWORD = 'synthetic restore password 2026'
DOC_ID = 'b4a967e2-f088-460e-a7a4-784b5a629910'


def request(owner, body):
    async def stream():
        yield json.dumps(body).encode()

    return SimpleNamespace(state=SimpleNamespace(current_user=owner, api_token=False), stream=stream)


@pytest.fixture
def stores(tmp_path, monkeypatch, request):
    protected = getattr(request, 'param', False)

    def open_fixture(directory):
        path = directory / 'app.db'
        if not protected:
            return create_engine('sqlite:///' + str(path))
        pytest.importorskip('sqlcipher3')
        from myai.app import brain_database

        cipher, opener, _ = brain_database.unlock(directory, 'Synthetic local profile password', create=True)
        if directory.name == 'target':
            monkeypatch.setattr(brain_database, '_database', (path, cipher))
            monkeypatch.setattr(brain_database, '_opener', opener)
        return create_engine('sqlite:///' + str(path), module=cipher, creator=lambda: opener(path))

    source = tmp_path / 'source'
    metadata = _source_data(source)
    source_engine = open_fixture(source)
    Base.metadata.create_all(source_engine)
    source_factory = sessionmaker(bind=source_engine)
    db = source_factory()
    db.add(
        Session(
            id='own-session',
            owner=SOURCE_OWNER,
            name='My own conversation',
            model='test',
            endpoint_url='https://secret.example',
            headers={'Authorization': 'excluded'},
        )
    )
    image = metadata['gallery_images'][0]
    db.add_all(
        [
            GalleryAlbum(id='own-album', owner=SOURCE_OWNER, name='Trip', cover_id=image['id'], description=null()),
            GalleryAlbum(id='foreign-album', owner='other-user', name='Foreign album details'),
            Contact(
                id='local-person',
                owner=SOURCE_OWNER,
                name='Local person',
                emails='["person@example.invalid"]',
                phones='+49 30 700001',
                address='Local\0street',
            ),
            Contact(id='foreign-person', owner='other-user', name='Foreign private contact'),
            Contact(id='unassigned-person', owner='', name='Unassigned private contact'),
            Contact(id='external-person', owner=SOURCE_OWNER, source='external', name='Excluded external contact'),
        ]
    )
    document = Document(
        id=DOC_ID,
        owner=SOURCE_OWNER,
        title='Writing fixture',
        language='markdown',
        current_content='Original text',
        project_id='project-backup',
    )
    db.add(document)
    db.add(Project(id='project-backup', owner=SOURCE_OWNER, name='Synthetic research'))
    db.flush()
    db.add(
        ProjectSource(
            id='project-saved-answer',
            project_id='project-backup',
            kind='answer',
            reference='own-message',
            title='Research',
            content='Synthetic project evidence',
        )
    )
    upload_content = b"synthetic upload bytes\x00"
    db.add(
        ProjectSource(
            id='project-upload',
            project_id='project-backup',
            kind='file',
            reference=UPLOAD_ID,
            title='report.txt',
            content='Synthetic extracted project text',
            attachment={
                'type': 'attachment_ref',
                'attachment_id': UPLOAD_ID,
                'name': 'report.txt',
                'mime': 'text/plain',
                'size': len(upload_content),
                'checksum_sha256': hashlib.sha256(upload_content).hexdigest(),
            },
        )
    )
    revision = document_revision(document)
    db.add_all(
        [
            DocumentProposal(
                id='pending-edit',
                owner=SOURCE_OWNER,
                document_id=DOC_ID,
                revision=revision,
                start=0,
                end=8,
                original='Original',
                replacement='Improved',
            ),
            DocumentProposal(
                id='past-edit',
                owner=SOURCE_OWNER,
                document_id=DOC_ID,
                revision='a' * 64,
                start=0,
                end=4,
                original='',
                replacement='',
                state='discarded',
            ),
            DocumentEditorRecovery(
                owner=SOURCE_OWNER,
                document_id=DOC_ID,
                editor_id='original-device',
                revision=revision,
                sequence=1,
                content='Device-only unsaved draft',
            ),
        ]
    )
    db.add_all(
        [
            ChatMessage(
                id='own-message',
                session_id='own-session',
                role='user',
                content=f'Private upload odysseus://attachment/{UPLOAD_ID}',
            ),
            # CA1: an earlier answer the chat does not show right now, and one of another account.
            ChatMessageVersion(
                id='own-version',
                session_id='own-session',
                parent_id='own-message',
                position=1,
                created_at=datetime(2026, 1, 2, 3, 4, 6),
                messages=json.dumps(
                    [
                        {
                            'id': 'earlier-answer',
                            'role': 'assistant',
                            'content': 'Earlier answer',
                            'metadata': json.dumps({'stopped': True}),
                            'timestamp': '2026-01-02T03:04:05',
                        }
                    ]
                ),
            ),
            Session(id='foreign-session', owner='other-user', name='Foreign', model='', endpoint_url='', headers={}),
            ChatMessageVersion(
                id='foreign-version',
                session_id='foreign-session',
                parent_id=None,
                position=1,
                messages=json.dumps(
                    [
                        {
                            'id': 'foreign-earlier',
                            'role': 'user',
                            'content': 'Foreign earlier question',
                            'metadata': None,
                            'timestamp': None,
                        }
                    ]
                ),
            ),
            Note(id='own-note', owner=SOURCE_OWNER, title='Private task', content='Own private content'),
            Note(
                id='own-project-task',
                owner=SOURCE_OWNER,
                title='Filed task',
                note_type='todo',
                board_status='todo',
                project_id='project-backup',
            ),
            # A project that is gone here means "Ohne Projekt"; the backup says so.
            Note(id='own-loose-task', owner=SOURCE_OWNER, title='Loose task', note_type='todo', project_id='gone'),
            Note(id='foreign-note', owner='other-user', title='Must never enter cloud'),
            GalleryImage(**{**image, 'album_id': 'own-album'}),
            GalleryImage(
                id='removed-photo',
                album_id='own-album',
                owner=SOURCE_OWNER,
                filename='removed-photo.png',
                is_active=False,
            ),
        ]
    )
    db.commit()
    # An appointment filed in the project travels with the archive; a mail remembered for the
    # project chat, a filing of a connected calendar and another person's filing do not.
    start = datetime(2026, 12, 9, 9)
    db.add_all(
        [
            CalendarCal(id='own-calendar', owner=SOURCE_OWNER, name='Privat', source='local'),
            CalendarCal(id='own-connected', owner=SOURCE_OWNER, name='Verbunden', source='google', remote_id='r'),
            CalendarCal(id='foreign-calendar', owner='other-user', name='Fremd', source='local'),
            Project(id='foreign-project', owner='other-user', name='Foreign project'),
        ]
    )
    db.flush()
    db.add_all(
        [
            CalendarEvent(uid='own-visit', calendar_id='own-calendar', summary='Visit', dtstart=start, dtend=start),
            CalendarEvent(uid='own-remote', calendar_id='own-connected', summary='Remote', dtstart=start, dtend=start),
            CalendarEvent(uid='foreign-visit', calendar_id='foreign-calendar', summary='F', dtstart=start, dtend=start),
            ProjectEvent(event_uid='own-visit', owner=SOURCE_OWNER, project_id='project-backup'),
            ProjectEvent(event_uid='own-remote', owner=SOURCE_OWNER, project_id='project-backup'),
            ProjectEvent(event_uid='foreign-visit', owner='other-user', project_id='foreign-project'),
            ProjectChatMail(
                id='remembered-mail',
                owner=SOURCE_OWNER,
                session_id='own-session',
                account_id='mail-1',
                message_id='m1',
                sender='Remembered sender',
                subject='Remembered subject stays on the device',
            ),
        ]
    )
    db.commit()
    db.close()
    (source / 'memory.json').write_text(
        json.dumps(
            [
                {'id': 'own-memory', 'owner': SOURCE_OWNER, 'text': 'My private preference'},
                {'id': 'foreign-memory', 'owner': 'other-user', 'text': 'Foreign private preference'},
            ]
        )
    )
    (source / 'user_prefs.json').write_text(
        json.dumps({'_users': {SOURCE_OWNER: {'memory_enabled': True}, 'other-user': {'memory_enabled': False}}})
    )
    target = tmp_path / 'target'
    target.mkdir()
    target_engine = open_fixture(target)
    Base.metadata.create_all(target_engine)
    target_factory = sessionmaker(bind=target_engine)
    db = target_factory()
    db.add_all(
        [
            Note(id='preserved-foreign', owner='bob', title='Keep B intact'),
            Contact(id='preserved-person', owner='bob', name='Keep foreign contact'),
        ]
    )
    db.commit()
    db.close()
    (target / 'memory.json').write_text(json.dumps([{'id': 'preserved-memory', 'owner': 'bob', 'text': 'Preserve B'}]))
    (target / 'user_prefs.json').write_text(json.dumps({'_users': {'bob': {'memory_enabled': False}}}))
    state = {'directory': source, 'factory': source_factory, 'frame': None, 'protected': protected}
    monkeypatch.setattr(backup_routes, 'require_demo_environment', lambda: state['directory'])
    monkeypatch.setattr(backup_routes, 'SessionLocal', lambda: state['factory']())
    gate = backup_gate.BackupGate()
    monkeypatch.setattr(backup_routes, 'gate', gate)

    async def upload(owner, frame, *, request):
        assert owner == SOURCE_OWNER
        assert b'private' not in frame and b'Must never' not in frame
        state['frame'] = frame
        return {'id': 'synthetic-drive-file', 'size': str(len(frame))}

    async def download(owner, ident, *, request):
        assert ident == 'synthetic-drive-file'
        return state['frame']

    monkeypatch.setattr(backup_routes.drive_backup, 'upload_backup', upload)
    monkeypatch.setattr(backup_routes.drive_backup, 'download_backup', download)
    yield state, target, target_factory, gate
    source_engine.dispose()
    target_engine.dispose()


def create(state):
    result = asyncio.run(
        backup_routes.create_backup(request(SOURCE_OWNER, {'password': PASSWORD, 'confirm_password': PASSWORD}))
    )
    assert result['saved'] and result['summary']['files'] >= 4
    return result


@pytest.mark.parametrize('stores', [False, True], indirect=True, ids=['sqlite', 'sqlcipher'])
def test_actual_owner_archive_crypto_routes_files_and_journal_roundtrip(stores, monkeypatch):
    state, target, factory, gate = stores
    create(state)
    from myai.app.backup_crypto import open_with_password

    raw = open_with_password(state['frame'], PASSWORD)
    assert b'Must never enter cloud' not in raw and b'Foreign private preference' not in raw
    assert b'https://secret.example' not in raw and b'Authorization' not in raw
    assert b'Foreign album details' not in raw
    assert all(
        text not in raw
        for text in (
            b'Foreign private contact',
            b'Unassigned private contact',
            b'Excluded external contact',
            b'Device-only unsaved draft',
            b'Foreign earlier question',
        )
    )
    payload = json.loads(raw)
    assert payload['version'] == backup_archive.VERSION
    assert [row['id'] for row in payload['records']['chat_message_versions']] == ['own-version']
    assert payload['records']['project_events'] == [
        {'event_uid': 'own-visit', 'owner': SOURCE_OWNER, 'project_id': 'project-backup'}
    ]
    assert 'project_chat_mails' not in payload['records'] and b'Remembered s' not in raw
    for field, value in (('project_id', 'unknown-project'), ('event_uid', 'own-remote')):
        loose = copy.deepcopy(payload)
        loose['records']['project_events'][0][field] = value
        with pytest.raises(backup_archive.ArchiveError, match='dangling'):
            backup_archive.validate(loose)
    filed = {row['id']: row['project_id'] for row in payload['records']['notes']}
    assert filed['own-project-task'] == 'project-backup' and filed['own-loose-task'] is None
    for change, error in (
        (lambda row: row.update(messages='[]'), 'invalid chat version messages'),
        (lambda row: row.update(position=0), 'invalid chat version position'),
        (lambda row: row.update(session_id='foreign-session'), 'dangling'),
        (
            lambda row: row.update(messages=row['messages'].replace('earlier-answer', 'own-message')),
            'duplicate message identifier',
        ),
    ):
        broken = copy.deepcopy(payload)
        change(broken['records']['chat_message_versions'][0])
        with pytest.raises(backup_archive.ArchiveError, match=error):
            backup_archive.validate(broken)
    dangling = copy.deepcopy(payload)
    dangling['records']['notes'][0]['project_id'] = 'unknown-project'
    with pytest.raises(backup_archive.ArchiveError, match='dangling'):
        backup_archive.validate(dangling)
    assert payload['records']['file_metadata']['version'] == 4
    assert 'removed-photo' not in payload['records']['file_metadata']['generated_images']
    state.update(directory=target, factory=factory)
    checked = asyncio.run(
        backup_routes.verify_backup(request('restored-user', {'file_id': 'synthetic-drive-file', 'password': PASSWORD}))
    )
    assert checked['authenticated']
    restored = asyncio.run(
        backup_routes.restore_backup(
            request('restored-user', {'file_id': 'synthetic-drive-file', 'password': PASSWORD, 'confirmed': True})
        )
    )
    assert restored['restored'] and restored['restart_required'] and gate.restart_required
    factory.kw['bind'].dispose()
    with (target / 'app.db').open('rb') as stream:
        assert (stream.read(16) != b'SQLite format 3\0') == state['protected']
    db = factory()
    try:
        assert db.get(Session, 'own-session').owner == 'restored-user'
        assert db.get(Project, 'project-backup').owner == 'restored-user'
        assert db.get(ProjectSource, 'project-saved-answer').content == 'Synthetic project evidence'
        assert db.get(ProjectSource, 'project-upload').reference == UPLOAD_ID
        assert db.get(ChatMessage, 'own-message').content.endswith(UPLOAD_ID)
        version = db.get(ChatMessageVersion, 'own-version')
        assert (version.session_id, version.parent_id, version.position) == ('own-session', 'own-message', 1)
        assert json.loads(version.messages)[0]['content'] == 'Earlier answer'
        assert version.created_at == datetime(2026, 1, 2, 3, 4, 6)
        assert db.get(ChatMessageVersion, 'foreign-version') is None
        assert db.get(Note, 'own-note').owner == 'restored-user'
        assert db.get(Note, 'own-project-task').project_id == 'project-backup'
        assert db.get(Note, 'own-loose-task').project_id is None
        assert db.get(Document, DOC_ID).project_id == 'project-backup'
        filing = db.get(ProjectEvent, 'own-visit')
        assert (filing.owner, filing.project_id) == ('restored-user', 'project-backup')
        assert db.query(ProjectEvent).count() == 1 and db.get(CalendarEvent, 'own-visit').summary == 'Visit'
        assert db.query(ProjectChatMail).count() == 0
        assert db.get(Note, 'preserved-foreign').title == 'Keep B intact'
        album = db.get(GalleryAlbum, 'own-album')
        assert (album.owner, album.name, album.description) == ('restored-user', 'Trip', None)
        assert db.get(GalleryImage, album.cover_id).album_id == album.id
        removed = db.get(GalleryImage, 'removed-photo')
        assert (removed.owner, removed.album_id, removed.is_active) == ('restored-user', album.id, False)
        person = db.get(Contact, 'local-person')
        assert (person.owner, person.name, person.address) == ('restored-user', 'Local person', 'Local\0street')
        assert json.loads(person.emails) == ['person@example.invalid']
        assert person.phones == '+49 30 700001'
        assert db.get(Contact, 'preserved-person').owner == 'bob'
        proposal = db.get(DocumentProposal, 'pending-edit')
        assert (proposal.owner, proposal.state, proposal.replacement) == ('restored-user', 'pending', 'Improved')
        assert proposal.revision == document_revision(db.get(Document, DOC_ID))
        assert db.get(DocumentProposal, 'past-edit').state == 'discarded'
        assert db.query(DocumentEditorRecovery).count() == 0
    finally:
        db.close()
    index = json.loads((target / 'uploads/uploads.json').read_text())
    upload = next(r for r in index.values() if r['id'] == UPLOAD_ID)
    assert upload['owner'] == 'restored-user' and Path(upload['path']).read_bytes() == b'synthetic upload bytes\x00'
    assert (target / 'generated_images' / ('d' * 32 + '.png')).read_bytes() == b'synthetic png bytes'
    assert not (target / 'generated_images' / 'removed-photo.png').exists()
    assert 'owner: "restored-user"' in (target / 'skills/general/quick-skill/SKILL.md').read_text()
    assert not list((target / '.backup-restore').iterdir())
    with pytest.raises(backup_gate.BackupBusy):
        with gate.request():
            pass
    # The normal edit route can apply the restored proposal after reopening.
    from uuid import UUID
    from myai import document_collaboration

    monkeypatch.setattr(document_collaboration, 'SessionLocal', factory)
    monkeypatch.setattr(document_collaboration, '_document_owner', lambda request: request.state.current_user)
    edit_request = SimpleNamespace(
        state=SimpleNamespace(current_user='restored-user'), app=SimpleNamespace(state=SimpleNamespace())
    )
    result = document_collaboration.accept_document_proposal(edit_request, UUID(DOC_ID), 'pending-edit')
    assert result['current_content'] == 'Improved text'


def test_invalid_contacts_and_proposals_are_rejected_and_contact_target_is_not_empty(stores):
    state, target, factory, _ = stores
    with state['factory']() as db:
        payload = backup_archive.collect(
            SOURCE_OWNER, session=db, data_dir=state['directory'], files_helper=backup_files
        )
    for collection, field, value in [
        ('contacts', 'source', 'external'),
        ('contacts', 'emails', '{"invalid":"addresses"}'),
        ('contacts', 'owner', 'foreign'),
        ('document_proposals', 'document_id', 'foreign-document'),
        ('document_proposals', 'revision', 'invalid'),
        ('document_proposals', 'state', 'running'),
    ]:
        bad = copy.deepcopy(payload)
        bad['records'][collection][0][field] = value
        with pytest.raises(backup_archive.ArchiveError):
            backup_archive.validate(bad)
    with factory.begin() as db:
        db.add(Contact(id='existing-local-contact', owner='restored-user', name='Keep local contact'))
    with factory() as db:
        with pytest.raises(backup_archive.RestoreConflict, match='target already has data'):
            backup_archive.prepare_restore(
                payload, 'restored-user', session=db, data_dir=target, files_helper=backup_files
            )
        assert db.get(Contact, 'existing-local-contact').name == 'Keep local contact'


@pytest.mark.parametrize('kind', ['proposal', 'editor-draft'])
def test_restored_document_cannot_bind_existing_orphan_reference(stores, kind):
    state, target, factory, _ = stores
    with state['factory']() as db:
        payload = backup_archive.collect(
            SOURCE_OWNER, session=db, data_dir=state['directory'], files_helper=backup_files
        )
    fields = {'document_id': DOC_ID, 'owner': 'bob', 'revision': 'd' * 64}
    # A legacy database may have accepted dangling rows with FK checks off.
    with factory.begin() as db:
        db.connection().exec_driver_sql('PRAGMA foreign_keys=OFF')
        if kind == 'proposal':
            db.add(DocumentProposal(id='other-edit', start=0, end=1, original='A', replacement='B', **fields))
        else:
            db.add(DocumentEditorRecovery(editor_id='other-device', sequence=1, content='B', **fields))
        db.flush()
    factory.kw['bind'].dispose()
    with factory() as db:
        with pytest.raises(backup_archive.RestoreConflict, match='restored document would bind'):
            backup_archive.prepare_restore(
                payload, 'restored-user', session=db, data_dir=target, files_helper=backup_files
            )
        assert db.get(Document, DOC_ID) is None


def test_bad_password_and_nonempty_target_do_not_mutate(stores):
    state, target, factory, gate = stores
    create(state)
    state.update(directory=target, factory=factory)
    before = (target / 'memory.json').read_bytes()
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            backup_routes.restore_backup(
                request(
                    'restored-user',
                    {'file_id': 'synthetic-drive-file', 'password': 'wrong password 2026', 'confirmed': True},
                )
            )
        )
    assert error.value.status_code == 422 and (target / 'memory.json').read_bytes() == before
    db = factory()
    db.add(Note(id='existing-own', owner='restored-user', title='Keep my existing note'))
    db.commit()
    db.close()
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            backup_routes.restore_backup(
                request('restored-user', {'file_id': 'synthetic-drive-file', 'password': PASSWORD, 'confirmed': True})
            )
        )
    assert error.value.status_code == 409 and (target / 'memory.json').read_bytes() == before
    assert not gate.restart_required


def test_archive_checks_album_ownership_and_existing_cover_references(stores):
    state, target, factory, _ = stores
    with state['factory']() as db:
        payload = backup_archive.collect(
            SOURCE_OWNER, session=db, data_dir=state['directory'], files_helper=backup_files
        )
    for collection, field, value in [
        ('gallery_albums', 'owner', 'different-user'),
        ('gallery_albums', 'cover_id', 'unowned-photo'),
        ('gallery_images', 'album_id', 'foreign-album'),
    ]:
        bad = copy.deepcopy(payload)
        bad['records'][collection][0][field] = value
        with pytest.raises(backup_archive.ArchiveError):
            backup_archive.validate(bad)

    with factory.begin() as db:
        db.add(
            GalleryAlbum(
                id='preserved-album',
                owner='bob',
                name='Keep B intact',
                cover_id=payload['records']['gallery_albums'][0]['cover_id'],
            )
        )
    with factory() as db:
        with pytest.raises(backup_archive.RestoreConflict, match='existing reference'):
            backup_archive.prepare_restore(
                payload, 'restored-user', session=db, data_dir=target, files_helper=backup_files
            )
        assert db.get(GalleryAlbum, 'preserved-album').owner == 'bob'


@pytest.mark.parametrize('stores', [False, True], indirect=True, ids=['sqlite', 'sqlcipher'])
def test_failure_after_file_writes_rolls_back_entire_database_and_files(stores, monkeypatch):
    state, target, factory, gate = stores
    create(state)
    state.update(directory=target, factory=factory)
    before = (target / 'memory.json').read_bytes()
    apply = backup_files.RestorePlan.apply

    def fail(plan):
        apply(plan)
        raise OSError('synthetic I/O failure after file writes')

    monkeypatch.setattr(backup_files.RestorePlan, 'apply', fail)
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            backup_routes.restore_backup(
                request('restored-user', {'file_id': 'synthetic-drive-file', 'password': PASSWORD, 'confirmed': True})
            )
        )
    assert error.value.status_code == 422 and gate.restart_required
    assert (target / 'memory.json').read_bytes() == before
    assert not (target / 'uploads/uploads.json').exists()
    db = factory()
    try:
        assert db.get(Note, 'own-note') is None
        assert db.get(Note, 'preserved-foreign').title == 'Keep B intact'
        assert db.get(GalleryAlbum, 'own-album') is None
        assert db.get(GalleryImage, 'removed-photo') is None
        assert db.get(Contact, 'local-person') is None
        assert db.get(DocumentProposal, 'pending-edit') is None
    finally:
        db.close()


def _chat_with_a_file_of_its_own(state, monkeypatch, used='2026-12-01T09:00:00'):
    """A chat whose second question names a file nothing else names, and whose third names the project's file."""
    import myai.assistant as assistant
    from myai.engine.upload_handler import UploadHandler

    source = state['directory']
    only_id, only = 'e' * 32 + '.txt', b'Zitronenfalter-Beleg, nur an der geloeschten Frage'
    path = source / 'uploads' / '2026' / '11' / '10' / only_id
    path.write_bytes(only)
    checksum = hashlib.sha256(only).hexdigest()
    index_path = source / 'uploads' / 'uploads.json'
    index = json.loads(index_path.read_text(encoding='utf-8'))
    index[f'{SOURCE_OWNER}:{checksum}'] = {
        'id': only_id,
        'path': str(path),
        'mime': 'text/plain',
        'size': len(only),
        'name': only_id,
        'hash': checksum,
        'checksum_sha256': checksum,
        'original_name': 'beleg.txt',
        'uploaded_at': '2026-12-01T09:00:00',
        'created_at': '2026-12-01T09:00:00',
        'last_accessed': used,
        'owner': SOURCE_OWNER,
        'client_ip': '192.0.2.10',
    }
    index_path.write_text(json.dumps(index), encoding='utf-8')

    def ref(identifier, data):
        return {
            'type': 'attachment_ref',
            'attachment_id': identifier,
            'name': 'beleg.txt',
            'mime': 'text/plain',
            'size': len(data),
            'checksum_sha256': hashlib.sha256(data).hexdigest(),
        }

    start = datetime(2026, 12, 1, 9)
    with state['factory'].begin() as db:
        db.add(Session(id='delete-chat', owner=SOURCE_OWNER, name='Belege', model='test', endpoint_url='', mode='chat'))
        db.flush()
        rows = [
            ('keep-q', 'user', 'Bleibt stehen', None),
            ('keep-a', 'assistant', 'Bleibt auch', None),
            ('gone-q', 'user', 'Geheimwort Zitronenfalter', [ref(only_id, only)]),
            ('gone-a', 'assistant', 'Antwort zum Zitronenfalter', None),
            # This question names the file the project also keeps as a source.
            ('shared-q', 'user', 'Noch einmal Zitronenfalter', [ref(UPLOAD_ID, b'synthetic upload bytes\x00')]),
        ]
        for minute, (ident, role, content, refs) in enumerate(rows):
            db.add(
                ChatMessage(
                    id=ident,
                    session_id='delete-chat',
                    role=role,
                    content=content,
                    timestamp=start.replace(minute=minute),
                    meta_data=json.dumps({'attachment_refs': refs}) if refs else None,
                )
            )
    patch_assistant(monkeypatch, 'SessionLocal', state['factory'])
    return UploadHandler(str(source), str(source / 'uploads')), path, only_id


@pytest.mark.parametrize('stores', [False, True], indirect=True, ids=['sqlite', 'sqlcipher'])
def test_backup_after_deleting_a_message_runs_and_restores_without_it(stores, monkeypatch):
    """CA2b: the deleted pair and its file are in no later backup; what was deleted stays known."""
    from myai import chat_delete
    from myai.base.database import ChatDeletedMessage

    state, target, factory, gate = stores
    source = state['directory']
    handler, path, only_id = _chat_with_a_file_of_its_own(state, monkeypatch)
    for message in ('gone-a', 'shared-q'):
        chat_delete.delete(SOURCE_OWNER, 'delete-chat', message, upload_handler=handler)
    # The file only the deleted question named is gone; the one the project still uses stays.
    assert not path.exists() and (source / 'uploads' / '2026' / '11' / '10' / UPLOAD_ID).exists()

    create(state)
    from myai.app.backup_crypto import open_with_password

    raw = open_with_password(state['frame'], PASSWORD)
    assert b'Zitronenfalter' not in raw and only_id.encode() not in raw
    payload = json.loads(raw)
    assert sorted(row['message_id'] for row in payload['records']['chat_deleted_messages']) == [
        'gone-a',
        'gone-q',
        'shared-q',
    ]
    state.update(directory=target, factory=factory)
    restored = asyncio.run(
        backup_routes.restore_backup(
            request('restored-user', {'file_id': 'synthetic-drive-file', 'password': PASSWORD, 'confirmed': True})
        )
    )
    assert restored['restored']
    factory.kw['bind'].dispose()
    with factory() as db:
        shown = db.query(ChatMessage).filter_by(session_id='delete-chat').order_by(ChatMessage.timestamp)
        assert [row.id for row in shown] == ['keep-q', 'keep-a']
        assert chat_delete.deleted_ids(db, 'delete-chat') == ['gone-a', 'gone-q', 'shared-q']
        assert db.query(ChatDeletedMessage).count() == 3
        assert db.get(ProjectSource, 'project-upload').reference == UPLOAD_ID
    index = json.loads((target / 'uploads/uploads.json').read_text())
    assert [row['id'] for row in index.values() if row['owner'] == 'restored-user'] == [UPLOAD_ID]


@pytest.mark.parametrize('kept_by', ['memory', 'recent use'])
def test_a_file_a_memory_names_or_that_was_just_used_stays_and_the_backup_runs(stores, monkeypatch, kept_by):
    """CA2b: the backup checks file references in memories too; a fresh upload may wait in an input field."""
    from myai import chat_delete
    from myai.app.backup_crypto import open_with_password

    state, target, factory, gate = stores
    source = state['directory']
    used = datetime.now().isoformat() if kept_by == 'recent use' else '2026-12-01T09:00:00'
    handler, path, only_id = _chat_with_a_file_of_its_own(state, monkeypatch, used=used)
    if kept_by == 'memory':
        memories = json.loads((source / 'memory.json').read_text(encoding='utf-8'))
        memories.append(
            {'id': 'file-memory', 'owner': SOURCE_OWNER, 'text': f'Der Beleg liegt in odysseus://attachment/{only_id}'}
        )
        (source / 'memory.json').write_text(json.dumps(memories), encoding='utf-8')
    chat_delete.delete(SOURCE_OWNER, 'delete-chat', 'gone-q', upload_handler=handler)
    with state['factory']() as db:
        assert [row.id for row in db.query(ChatMessage).filter_by(session_id='delete-chat')] == [
            'keep-q',
            'keep-a',
            'shared-q',
        ]
    assert path.exists()
    index = json.loads((source / 'uploads' / 'uploads.json').read_text(encoding='utf-8'))
    assert any(row['id'] == only_id for row in index.values())
    # The backup that follows is complete: it would stop at a file something still names and cannot find.
    create(state)
    payload = json.loads(open_with_password(state['frame'], PASSWORD))
    assert 'Geheimwort' not in json.dumps(payload['records']['chat_messages'])
    assert (only_id in json.dumps(payload['records']['memories'])) == (kept_by == 'memory')


def test_a_backup_is_made_and_restored_while_a_file_waits_to_be_tidied(stores, monkeypatch):
    """CA2b Nachräumen: the note lies in the upload index only; no backup carries it, and it stops none."""
    from myai import chat_delete
    from myai.app.backup_crypto import open_with_password

    state, target, factory, gate = stores
    source = state['directory']
    handler, path, only_id = _chat_with_a_file_of_its_own(state, monkeypatch, used=datetime.now().isoformat())
    chat_delete.delete(SOURCE_OWNER, 'delete-chat', 'gone-q', upload_handler=handler)

    def rows(directory, owner):
        index = json.loads((directory / 'uploads' / 'uploads.json').read_text(encoding='utf-8'))
        return {row['id']: row for row in index.values() if row['owner'] == owner}

    assert path.exists() and 'released_at' in rows(source, SOURCE_OWNER)[only_id]
    create(state)
    raw = open_with_password(state['frame'], PASSWORD)
    assert b'released_at' not in raw and json.loads(raw)['version'] == backup_archive.VERSION
    # The source keeps its note; the copy of the file in the backup has none.
    assert 'released_at' in rows(source, SOURCE_OWNER)[only_id]
    state.update(directory=target, factory=factory)
    restored = asyncio.run(
        backup_routes.restore_backup(
            request('restored-user', {'file_id': 'synthetic-drive-file', 'password': PASSWORD, 'confirmed': True})
        )
    )
    assert restored['restored']
    factory.kw['bind'].dispose()
    with factory() as db:
        assert [row.id for row in db.query(ChatMessage).filter_by(session_id='delete-chat')] == [
            'keep-q',
            'keep-a',
            'shared-q',
        ]
    # A backup carries every file of the account, this one too. Restored, it has no note and stays.
    assert only_id in rows(target, 'restored-user')
    assert all('released_at' not in row for row in rows(target, 'restored-user').values())
    # A day later the source tidies the file away, and the next backup is made without it.
    index_path = source / 'uploads' / 'uploads.json'
    index = json.loads(index_path.read_text(encoding='utf-8'))
    for row in index.values():
        if row['id'] == only_id:
            row.update(dict.fromkeys(('uploaded_at', 'created_at', 'last_accessed'), '2020-01-01T00:00:00'))
    index_path.write_text(json.dumps(index), encoding='utf-8')
    assert chat_delete.tidy(handler, SOURCE_OWNER) == 1
    assert not path.exists() and only_id not in rows(source, SOURCE_OWNER)


@pytest.mark.parametrize('holder', ['the account itself', 'another account'])
def test_an_archive_does_not_go_onto_a_device_that_calls_its_message_deleted(stores, holder):
    """CA2b: such a restore stops as a whole, says so in plain German and leaves nothing half done."""
    from myai.base.database import ChatDeletedMessage

    state, target, factory, gate = stores
    create(state)
    # On this device the first question of the archive counts as deleted.
    owner = 'restored-user' if holder == 'the account itself' else 'bob'
    with factory.begin() as db:
        db.add(Session(id='chat-here', owner=owner, name='Hier', model='test', endpoint_url='', mode='chat'))
        db.flush()
        db.add(ChatMessage(id='kept-here', session_id='chat-here', role='user', content='Bleibt'))
        db.add(ChatDeletedMessage(session_id='chat-here', message_id='own-message'))
    state.update(directory=target, factory=factory)
    before = (target / 'memory.json').read_bytes()
    with pytest.raises(HTTPException) as refused:
        asyncio.run(
            backup_routes.restore_backup(
                request('restored-user', {'file_id': 'synthetic-drive-file', 'password': PASSWORD, 'confirmed': True})
            )
        )
    assert refused.value.status_code == 409
    assert refused.value.detail == (
        'In diesem MyAI sind schon Daten. Wiederherstellen geht nur in ein leeres MyAI, zum Beispiel auf einem neuen PC. Es wurde nichts ersetzt.'
    )
    assert not gate.restart_required and (target / 'memory.json').read_bytes() == before
    assert not (target / 'uploads' / 'uploads.json').exists()
    with factory() as db:
        assert [row.id for row in db.query(Session).order_by(Session.id)] == ['chat-here']
        assert [row.id for row in db.query(ChatMessage)] == ['kept-here']
        assert [row.message_id for row in db.query(ChatDeletedMessage)] == ['own-message']
        assert db.query(Project).count() == 0 and db.query(Document).count() == 0
