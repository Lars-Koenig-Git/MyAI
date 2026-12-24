"""Portable attachments and preferences over pinned TLS between local profiles."""

import base64
import hashlib
import json
import time
from datetime import datetime
from io import BytesIO
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # configures the synthetic import settings and synthetic database settings
from myai.base.database import (
    AgentWork,
    AgentWorkInput,
    Base,
    CalendarCal,
    CalendarEvent,
    ChatMessage,
    Contact,
    Document,
    DocumentProposal,
    DocumentVersion,
    GalleryAlbum,
    GalleryImage,
    Note,
    Project,
    ProjectSource,
    Session,
)
from myai.app import device_attachment_transfer
from myai.app.device_gallery_files import DeviceGalleryFiles
from myai.app.device_sync_operation import DeviceSync
from myai.app.device_sync_runner import DeviceSyncRunner
from myai.app.device_sync_store import get_identity, init_store, read_peer, save_peer
from myai.app.device_upload_store import DeviceUploadStore
from myai.app.direct_note_session import PreviewSession, persistent_identity
from myai.base import secret_storage
from myai.engine.memory import MemoryManager
from myai.engine.upload_handler import UploadHandler
from myai.services.memory.skills import SkillsManager


@pytest.fixture
def devices(tmp_path, monkeypatch):
    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'synthetic-key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    devices, engines = [], []
    for owner in ('phone', 'desktop'):
        root = tmp_path / owner
        root.mkdir()
        engine = create_engine(f'sqlite:///{root / "test.sqlite"}')
        engines.append(engine)
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine)
        with sessions.begin() as db:
            init_store(db)
            identity = get_identity(db, owner, persistent_identity)
        devices.append(
            {
                'owner': owner,
                'sessions': sessions,
                'identity': identity,
                'memory': MemoryManager(str(root / 'brain')),
                'root': root,
                'uploads': _store(root),
                'preferences': root / 'user_prefs.json',
                'gallery': DeviceGalleryFiles(sessions, root / 'generated_images'),
                'skills': SkillsManager(str(root)),
            }
        )
    yield devices
    for engine in engines:
        engine.dispose()


def sync_stores(sessions, root, memory=None):
    root.mkdir(exist_ok=True)
    return dict(
        memory_manager=memory or MemoryManager(str(root / 'brain')),
        upload_store=_store(root),
        preferences_path=root / 'user_prefs.json',
        gallery_store=DeviceGalleryFiles(sessions, root / 'generated_images'),
        skills_manager=SkillsManager(str(root)),
    )


def _store(root):
    handler = UploadHandler(str(root), str(root / 'uploads'))
    handler.file_detector = None
    return DeviceUploadStore(handler)


def _ref(identifier, data):
    return {
        'type': 'attachment_ref',
        'attachment_id': identifier,
        'name': 'synthetic.txt',
        'mime': 'text/plain',
        'size': len(data),
        'checksum_sha256': hashlib.sha256(data).hexdigest(),
    }


def _chat(device, ref):
    created = datetime(2026, 1, 2, 3, 4, 5)
    with device['sessions'].begin() as db:
        db.add(
            Session(
                id='attachment-chat',
                owner=device['owner'],
                name='Synthetic chat',
                model='synthetic-model',
                endpoint_url='',
                headers={},
                mode='chat',
                created_at=created,
                last_message_at=created,
            )
        )
        db.add(
            ChatMessage(
                id='attachment-message',
                session_id='attachment-chat',
                role='user',
                content='Please read the synthetic attachment.',
                timestamp=created,
                meta_data=json.dumps(
                    {
                        'attachment_refs': [ref],
                        'context_receipt': [
                            {'type': 'attachment', 'id': ref['attachment_id'], 'name': ref['name'], 'truncated': True}
                        ],
                    }
                ),
            )
        )


def _exchange(devices, versions, monkeypatch, *, paired=False):
    original = DeviceSync.__call__

    def record_version(self, conn, **kwargs):
        versions[self.owner] = kwargs['protocol_version']
        return original(self, conn, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(DeviceSync, '__call__', record_version)
        peers = [
            PreviewSession(
                owner=d['owner'],
                identity=d['identity'],
                ready_timeout=10,
                synchronize=DeviceSync(
                    d['owner'],
                    d['sessions'],
                    paired_only=paired,
                    memory_manager=d['memory'],
                    upload_store=d['uploads'],
                    preferences_path=d.get('preferences'),
                    gallery_store=d.get('gallery'),
                    skills_manager=d.get('skills'),
                ),
            )
            for d in devices
        ]
        left, right = peers
        try:
            port = 0
            if paired:
                with devices[0]['sessions']() as db:
                    port = read_peer(db, devices[0]['owner'], devices[1]['identity'][2])['port']
            address = left.start_listener(
                host='127.0.0.1',
                port=port,
                peer_certificate=devices[1]['identity'][0],
                peer_fingerprint=devices[1]['identity'][2].hex(),
            )
            right.start_connect(
                **address, peer_certificate=devices[0]['identity'][0], peer_fingerprint=devices[0]['identity'][2].hex()
            )
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                states = [peer.status() for peer in peers]
                if all(state['state'] in ('complete', 'failed') for state in states):
                    break
                time.sleep(0.025)
            assert [state['state'] for state in states] == ['complete', 'complete'], states
            assert versions == dict.fromkeys(('phone', 'desktop'), 50)
            return states
        finally:
            for peer in peers:
                peer.stop()


def test_chunk_resume_after_peer_restart_and_healthy_repass(devices, monkeypatch):
    phone, desktop = devices
    monkeypatch.setattr(device_attachment_transfer, '_PARTS_PER_PASS', 1)
    monkeypatch.setattr(device_attachment_transfer, '_FILES_SECONDS', 0)
    data = b'synthetic text line\n' * 70000  # More than one 1 MiB part.
    ref = _ref('a' * 32 + '.txt', data)
    unreferenced = _ref('b' * 32 + '.txt', b'not referenced by any chat')
    assert phone['uploads'].import_file(phone['owner'], ref, data)
    assert phone['uploads'].import_file(phone['owner'], unreferenced, b'not referenced by any chat')
    _chat(phone, ref)
    versions = {}
    _exchange(devices, versions, monkeypatch)
    with desktop['sessions']() as db:
        assert db.get(Session, 'attachment-chat') is None
    parts = list((desktop['root'] / 'uploads' / '.paired-sync').rglob('part-00'))
    assert len(parts) == 1 and parts[0].read_bytes() == data[: device_attachment_transfer.PART_BYTES]
    assert not desktop['uploads'].available(desktop['owner'], ref)

    # A fresh upload bridge and fresh TLS sessions model a peer process restart.
    desktop['uploads'] = _store(desktop['root'])
    _exchange(devices, versions, monkeypatch)
    assert desktop['uploads'].read(desktop['owner'], ref) == data
    with desktop['sessions']() as db:
        chat = db.get(Session, 'attachment-chat')
        message = db.get(ChatMessage, 'attachment-message')
        assert chat is not None and chat.owner == desktop['owner']
        assert json.loads(message.meta_data)['attachment_refs'] == [ref]
    _exchange(devices, versions, monkeypatch)
    assert desktop['uploads'].read(desktop['owner'], ref) == data
    assert not desktop['uploads'].available(desktop['owner'], unreferenced)


@pytest.mark.parametrize('damage', ['missing', 'changed-bytes'])
def test_settled_chat_repairs_damaged_receiver_file(devices, monkeypatch, damage):
    phone, desktop = devices
    data = b'synthetic file for recovery\n'
    ref = _ref('c' * 32 + '.txt', data)
    assert phone['uploads'].import_file(phone['owner'], ref, data)
    _chat(phone, ref)
    versions = {}
    _exchange(devices, versions, monkeypatch)
    _exchange(devices, versions, monkeypatch)  # Acknowledge the pending baseline.
    assert desktop['uploads'].read(desktop['owner'], ref) == data
    row = next(iter(desktop['uploads'].handler._load_upload_index().values()))
    path = Path(row['path'])
    if damage == 'missing':
        path.unlink()
    else:
        assert desktop['uploads'].available(desktop['owner'], ref)
        path.write_bytes(b'x' * len(data))
    assert not desktop['uploads'].available(desktop['owner'], ref)
    desktop['uploads'] = _store(desktop['root'])
    _exchange(devices, versions, monkeypatch)
    assert desktop['uploads'].read(desktop['owner'], ref) == data
    with desktop['sessions']() as db:
        assert db.get(Session, 'attachment-chat').owner == desktop['owner']


def test_preferences_use_existing_owner_store_and_keep_independent_edits(devices, monkeypatch):
    phone, desktop = devices
    sender, receiver = (dev['root'] / 'user_prefs.json' for dev in devices)
    for dev, filename in zip(devices, (sender, receiver)):
        dev['preferences'] = filename
    first = {
        '_users': {
            'phone': {
                'persona_custom': {'name': 'Synthetische Persona'},
                'myai_memory_threshold': 0.42,
                'myai_context_auto_compact': False,
                'myai_memory_semantic': True,
                'device_key': 'nur-telefon',
            },
            'other': {'myai_context_compact_at': 0.65},
        }
    }
    second = {'_users': {'desktop': {'myai_memory_semantic': False, 'device_key': 'nur-desktop'}}}
    sender.write_text(json.dumps(first), encoding='utf-8')
    receiver.write_text(json.dumps(second), encoding='utf-8')
    versions = {}
    for legacy in (b'{"myai_memory_writes":false,"local-flag":true}', b'{broken'):
        receiver.write_bytes(legacy)
        _exchange(devices, versions, monkeypatch)
        assert receiver.read_bytes() == legacy
        saved = json.loads(sender.read_bytes())['_users']
        assert saved['other'] == first['_users']['other']
        assert first['_users']['phone'].items() <= saved['phone'].items()
    receiver.write_text(json.dumps(second), encoding='utf-8')
    _exchange(devices, versions, monkeypatch)
    _exchange(devices, versions, monkeypatch)
    result = json.loads(receiver.read_bytes())
    assert result['_users']['desktop']['persona_custom']['name'] == 'Synthetische Persona'
    assert result['_users']['desktop']['myai_memory_threshold'] == 0.42
    assert result['_users']['desktop']['myai_context_auto_compact'] is False
    assert result['_users']['desktop']['myai_memory_semantic'] is False
    assert result['_users']['desktop']['device_key'] == 'nur-desktop'
    assert 'other' not in result['_users']
    assert 'myai_context_compact_at' not in result['_users']['desktop']

    first['_users']['phone']['myai_memory_threshold'] = 0.62
    result['_users']['desktop']['myai_memory_threshold'] = 0.72
    del first['_users']['phone']['myai_context_auto_compact']
    sender.write_text(json.dumps(first), encoding='utf-8')
    receiver.write_text(json.dumps(result), encoding='utf-8')
    states = _exchange(devices, versions, monkeypatch)
    assert all(state['result']['conflicts'] == 1 for state in states)
    assert json.loads(sender.read_bytes())['_users']['phone']['myai_memory_threshold'] == 0.62
    destination = json.loads(receiver.read_bytes())['_users']['desktop']
    assert destination['myai_memory_threshold'] == 0.72
    assert 'myai_context_auto_compact' not in destination


def test_document_waits_for_file_used_only_in_an_older_version(devices, monkeypatch):
    monkeypatch.setattr(device_attachment_transfer, '_FILES_SECONDS', 0)  # one file each time
    from pypdf import PdfWriter

    phone, desktop = devices
    for device in devices:
        device['preferences'] = device['root'] / 'user_prefs.json'
    png = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOQnJYCAAHfARTP5Tw8AAAAAElFTkSuQmCC'
    )
    pdf_bytes = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(pdf_bytes)
    files = [('a' * 32 + '.png', 'image/png', png), ('b' * 32 + '.pdf', 'application/pdf', pdf_bytes.getvalue())]
    refs = [{**_ref(identifier, data), 'name': identifier, 'mime': mime} for identifier, mime, data in files]
    for ref, (_, _, data) in zip(refs, files):
        assert phone['uploads'].import_file(phone['owner'], ref, data)
    image, pdf = [identifier for identifier, _, _ in files]
    body = f'![Beispiel](/api/upload/{image})'
    previous = f'<!-- pdf_source upload_id="{pdf}" -->'
    with phone['sessions'].begin() as db:
        db.add(
            Document(
                id='portable',
                owner=phone['owner'],
                title='Synthetischer Text',
                language='markdown',
                current_content=body,
                version_count=2,
                is_active=True,
                archived=False,
            )
        )
        db.add_all(
            [
                DocumentVersion(id='history-1', document_id='portable', version_number=1, content=previous),
                DocumentVersion(id='history-2', document_id='portable', version_number=2, content=body),
            ]
        )

    versions = {}
    with monkeypatch.context() as patch:
        patch.setattr(desktop['uploads'], 'import_file', lambda *_args: False)
        rejected = _exchange(devices, versions, monkeypatch)
    assert not any(state['result'].get('attachments_progress') for state in rejected)
    assert not desktop['uploads'].available(desktop['owner'], refs[0])
    progressed = _exchange(devices, versions, monkeypatch)
    assert all(state['result']['attachments_progress'] for state in progressed)
    assert sum(desktop['uploads'].available(desktop['owner'], ref) for ref in refs) == 1
    with desktop['sessions']() as db:
        assert db.get(Document, 'portable') is None
    desktop['uploads'] = _store(desktop['root'])
    _exchange(devices, versions, monkeypatch)
    with desktop['sessions']() as db:
        assert db.get(Document, 'portable').current_content == body
        assert db.get(DocumentVersion, 'history-1').content == previous
    assert desktop['uploads'].read(desktop['owner'], refs[0]) == png
    assert desktop['uploads'].read(desktop['owner'], refs[1]) == files[1][2]


def test_gallery_v11_syncs_album_and_owned_bytes_and_removes_retired_copy(devices, monkeypatch):
    phone, desktop = devices
    for device in devices:
        device['preferences'] = device['root'] / 'user_prefs.json'
    phone['gallery'] = DeviceGalleryFiles(phone['sessions'], phone['root'] / 'generated_images')
    source = phone['gallery'].staging_root
    source.mkdir()
    png = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOQnJYCAAHfARTP5Tw8AAAAAElFTkSuQmCC'
    )
    names = {'image-first': 'c' * 32 + '.png', 'image-cover': 'd' * 32 + '.png'}
    for name in names.values():
        (source / name).write_bytes(png)
    with phone['sessions'].begin() as db:
        db.add(GalleryAlbum(id='album-photos', owner='phone', name='Synthetisches Album', cover_id='image-cover'))
        db.add_all(
            GalleryImage(
                id=identifier,
                owner='phone',
                filename=name,
                prompt=identifier,
                caption='Synthetisches Bild',
                album_id='album-photos',
            )
            for identifier, name in names.items()
        )

    versions = {}
    gallery = desktop['gallery'] = DeviceGalleryFiles(desktop['sessions'], desktop['root'] / 'generated_images')
    received = set()
    for _ in range(4):
        _exchange(devices, versions, monkeypatch)
        with desktop['sessions']() as db:
            album = db.get(GalleryAlbum, 'album-photos')
            images = db.query(GalleryImage).all()
            if album is None:
                assert not images
            else:
                assert album.owner == 'desktop' and album.cover_id == 'image-cover'
                assert db.get(GalleryImage, album.cover_id) is not None
            for row in images:
                assert row.album_id == 'album-photos' and row.owner == 'desktop'
                assert row.filename != names[row.id]
                assert gallery.read('desktop', gallery.reference('desktop', row)) == png
                assert gallery.reference('phone', row) is None
                received.add(row.id)
    assert received == set(names)

    with desktop['sessions']() as db:
        retired = gallery.staging_root / db.get(GalleryImage, 'image-cover').filename
    with phone['sessions'].begin() as db:
        db.get(GalleryImage, 'image-cover').is_active = False
    (source / names['image-cover']).unlink()
    _exchange(devices, versions, monkeypatch)
    with desktop['sessions']() as db:
        assert not db.get(GalleryImage, 'image-cover').is_active
        assert db.get(GalleryAlbum, 'album-photos').cover_id == 'image-cover'
        assert db.get(GalleryImage, 'image-first').is_active
    assert not retired.exists()


def test_synced_skill_preserves_draft_and_local_conflicting_edit(devices, monkeypatch):
    phone, desktop = devices
    for device in devices:
        device['preferences'] = device['root'] / 'user_prefs.json'
        device['gallery'] = DeviceGalleryFiles(device['sessions'], device['root'] / 'generated_images')
    phone['skills'] = SkillsManager(str(phone['root']))
    desk_skills = SkillsManager(str(desktop['root']))
    name = phone['skills'].add_skill(
        owner='phone',
        name='daily-brief',
        category='personal',
        version='2.1.0',
        description='Witnessed preference',
        procedure=['Use synthetic details'],
    )['name']
    versions = {}
    desktop['skills'] = desk_skills
    _exchange(devices, versions, monkeypatch)
    (local,) = desk_skills.load('desktop')
    assert (local['name'], local['owner'], local['source'], local['status'], local['version']) == (
        name,
        'desktop',
        'learned',
        'draft',
        '2.1.0',
    )
    assert desk_skills.load('phone') == []
    _exchange(devices, versions, monkeypatch)
    assert phone['skills'].update_skill(name, {'description': 'Synthetischer Stand vom Telefon'}, owner='phone')
    _exchange(devices, versions, monkeypatch)
    assert desk_skills.load('desktop')[0]['description'] == 'Synthetischer Stand vom Telefon'
    _exchange(devices, versions, monkeypatch)
    assert desk_skills.update_skill(name, {'description': 'Eigene lokale Bearbeitung'}, owner='desktop')
    assert phone['skills'].delete_skill(name, owner='phone')
    states = _exchange(devices, versions, monkeypatch)
    assert all(state['result']['conflicts'] == 1 for state in states)
    assert desk_skills.load('desktop')[0]['description'] == 'Eigene lokale Bearbeitung'
    assert phone['skills'].load('phone') == []


def test_skill_deletion_removes_an_unchanged_peer_file(devices, monkeypatch):
    for device in devices:
        device['preferences'] = device['root'] / 'user_prefs.json'
        device['gallery'] = DeviceGalleryFiles(device['sessions'], device['root'] / 'generated_images')
        device['skills'] = SkillsManager(str(device['root']))
    phone, desktop = devices
    name = phone['skills'].add_skill(owner='phone', name='old-draft', description='Synthetic skill')['name']
    versions = {}
    _exchange(devices, versions, monkeypatch)
    _exchange(devices, versions, monkeypatch)
    assert desktop['skills'].load('desktop')[0]['name'] == name
    assert phone['skills'].delete_skill(name, owner='phone')
    _exchange(devices, versions, monkeypatch)
    assert desktop['skills'].load('desktop') == []
    assert not (desktop['root'] / 'skills/general' / name).exists()


def _finished_work(device):
    with device['sessions'].begin() as db:
        for identifier in ('work-conversation', 'original-conversation'):
            db.add(
                Session(id=identifier, owner=device['owner'], name=identifier, model='', endpoint_url='', headers={})
            )
        db.flush()
        work = AgentWork(
            id='completed-work',
            owner=device['owner'],
            title='Synthetischer Auftrag',
            goal='Nur synthetische Daten lesen',
            result='Beschreibung des erledigten Auftrags',
            session_id='work-conversation',
            parent_session_id='original-conversation',
            creation_id='work-request',
            creation_digest='a' * 64,
            state='done',
            revision=1,
            applied_revision=1,
        )
        db.add(work)
        db.flush()
        db.add(
            AgentWorkInput(
                id='work-input',
                owner=device['owner'],
                work_id=work.id,
                request_id='work-input-request',
                payload_digest='b' * 64,
                revision=1,
                text='Arbeitsauftrag präzisiert',
            )
        )
        db.add(
            ChatMessage(
                id='work-message',
                session_id='work-conversation',
                role='assistant',
                content='Ausgeführt.',
                meta_data=json.dumps(
                    {
                        'tool_events': [
                            {
                                'tool': 'manage_notes',
                                'command': '{}',
                                'output': 'Erledigt.',
                                'exit_code': 0,
                                'status': 'completed',
                            }
                        ],
                        'round_texts': ['', 'Erste Runde', 'Zweite Runde'],
                    }
                ),
            )
        )


_GENERATED_ID = '00000000-0000-4000-8000-000000000021'
_ORIGINAL_FILENAME = 'a' * 32 + '.png'
_GENERATED_URL_ROOT = '/api/myai/assistant/images/'
_GENERATED_BYTES = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOQnJYCAAHfARTP5Tw8AAAAAElFTkSuQmCC',
)


def _image_work(devices):
    phone = devices[0]
    _finished_work(phone)
    folder = phone['gallery'].staging_root
    folder.mkdir()
    (folder / _ORIGINAL_FILENAME).write_bytes(_GENERATED_BYTES)
    with phone['sessions'].begin() as db:
        db.add(GalleryAlbum(id='image-album', owner='phone', name='Album', cover_id=_GENERATED_ID))
        db.add(
            GalleryImage(
                id=_GENERATED_ID,
                owner='phone',
                filename=_ORIGINAL_FILENAME,
                album_id='image-album',
                session_id='work-conversation',
                prompt='Synthetisches Foto',
                model='synthetic-image',
            )
        )
        message = db.get(ChatMessage, 'work-message')
        metadata = json.loads(message.meta_data)
        metadata['tool_events'].append(
            {
                'tool': 'delegate_task',
                'command': '{}',
                'output': 'Bild erstellt',
                'exit_code': 0,
                'status': 'completed',
                'image_id': _GENERATED_ID,
                'image_url': _GENERATED_URL_ROOT + _ORIGINAL_FILENAME,
                'image_prompt': 'Synthetisches Foto',
                'image_model': 'synthetic-image',
                'image_size': '1x1',
                'image_quality': '',
            }
        )
        message.meta_data = json.dumps(metadata)


def test_syncs_generated_image_legacy_link_and_cover_with_work_and_deletion(devices, monkeypatch):

    _image_work(devices)
    phone, desktop = devices
    results = _exchange(devices, {}, monkeypatch)
    assert results[1]['result']['added'] == 5
    with desktop['sessions']() as db:
        image = db.get(GalleryImage, _GENERATED_ID)
        assert (image.owner, image.session_id) == ('desktop', 'work-conversation')
        assert image.filename != _ORIGINAL_FILENAME
        ref = desktop['gallery'].reference('desktop', image)
        assert desktop['gallery'].read('desktop', ref) == _GENERATED_BYTES
        assert db.get(GalleryAlbum, 'image-album').cover_id == _GENERATED_ID
        event = json.loads(db.get(ChatMessage, 'work-message').meta_data)['tool_events'][-1]
        assert event['image_url'] == _GENERATED_URL_ROOT + 'by-id/' + _GENERATED_ID
    repeated = _exchange(devices, {}, monkeypatch)
    assert all(state['result']['conflicts'] == 0 and state['result']['updated'] == 0 for state in repeated)
    with phone['sessions'].begin() as db:
        image = db.get(GalleryImage, _GENERATED_ID)
        image.session_id = None
        image.is_active = False
        for model, name in (
            (ChatMessage, 'work-message'),
            (AgentWorkInput, 'work-input'),
            (AgentWork, 'completed-work'),
            (Session, 'work-conversation'),
        ):
            db.delete(db.get(model, name))
            db.flush()
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        assert db.get(Session, 'work-conversation') is None
        image = db.get(GalleryImage, _GENERATED_ID)
        assert not image.is_active and image.session_id is None
        assert not (desktop['gallery'].staging_root / image.filename).exists()


def test_missing_generated_bytes_leave_linked_records_local(devices, monkeypatch):
    _image_work(devices)
    phone, desktop = devices
    (phone['gallery'].staging_root / _ORIGINAL_FILENAME).unlink()
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        for model, identifier in (
            (GalleryAlbum, 'image-album'),
            (GalleryImage, _GENERATED_ID),
            (Session, 'work-conversation'),
            (Session, 'original-conversation'),
            (AgentWork, 'completed-work'),
        ):
            assert db.get(model, identifier) is None


def test_foreign_gallery_identity_leaves_entire_group_unchanged(devices, monkeypatch):
    _image_work(devices)
    _, desktop = devices
    with desktop['sessions'].begin() as db:
        db.add(GalleryImage(id=_GENERATED_ID, filename='foreign.png', owner='other', prompt='Foreign image'))
    states = _exchange(devices, {}, monkeypatch)
    # The receiver cannot bind the bytes and must leave both conversations and Work intact.
    assert states[1]['result']['excluded'] == 5 or states[1]['result']['conflicts'] == 5
    with desktop['sessions']() as db:
        assert db.get(GalleryImage, _GENERATED_ID).owner == 'other'
        assert db.get(GalleryAlbum, 'image-album') is None
        assert db.get(Session, 'work-conversation') is None
        assert db.get(Session, 'original-conversation') is None
        assert db.get(AgentWork, 'completed-work') is None


def test_transfers_bounded_research_receipts_without_running_tools(devices, monkeypatch):
    from myai import assistant

    phone, desktop = devices
    events = [
        {
            'tool': 'web_search',
            'command': '{"query":"Testfrage"}',
            'exit_code': 0,
            'status': 'completed',
            'output': 'Brave-Suche für diese Antwort ausgeführt. Roh-Treffer werden nicht dauerhaft gespeichert.',
        },
        {
            'tool': 'web_fetch',
            'command': '{"url":"https://example.test/article"}',
            'exit_code': 0,
            'status': 'completed',
            'output': 'Quelle: synthetischer Prüfungstext',
        },
    ]
    with phone['sessions'].begin() as db:
        for identifier in ('research', 'interrupted'):
            db.add(Session(id=identifier, owner='phone', name=identifier, endpoint_url='', model='synthetic'))
        db.add(
            ChatMessage(
                id='result',
                session_id='research',
                role='assistant',
                content='Ergebnis mit Quelle.',
                meta_data=json.dumps({'tool_events': events}),
            )
        )
        db.add(
            ChatMessage(
                id='pending',
                session_id='interrupted',
                role='assistant',
                content='Angefangen.',
                meta_data=json.dumps({'tool_events': [events[1] | {'exit_code': None, 'status': 'started'}]}),
            )
        )
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        message = db.get(ChatMessage, 'result')
        assert message.content == 'Ergebnis mit Quelle.'
        assert json.loads(message.meta_data)['tool_events'] == events
        replay = assistant._history_for_model(
            [{'role': message.role, 'content': message.content, 'metadata': json.loads(message.meta_data)}]
        )
        assert any('synthetischer Prüfungstext' in (row['content'] or '') for row in replay)
        assert db.get(Session, 'interrupted') is None


def test_transfers_skill_references_then_updates_and_deletes(devices, monkeypatch):

    phone, desktop = devices
    skill = phone['skills'].add_skill(
        owner='phone',
        name='test-outline',
        category='personal',
        status='draft',
        description='Synthetic briefing reference',
    )
    relative = 'references/outline.txt'
    folder = f"skills/personal/{skill['name']}"
    origin = phone['root'] / folder / relative
    origin.parent.mkdir()
    origin.write_bytes('Künstliches Beispiel.\r\n'.encode('utf-8'))
    _exchange(devices, {}, monkeypatch)
    (target,) = desktop['skills'].load('desktop')
    assert target['name'] == skill['name'] and target['status'] == 'draft'
    assert desktop['skills'].load('phone') == []
    destination = desktop['root'] / folder / relative
    assert destination.read_bytes() == origin.read_bytes()
    _exchange(devices, {}, monkeypatch)
    destination.write_bytes(b'Revised outline')
    _exchange(devices, {}, monkeypatch)
    assert origin.read_bytes() == b'Revised outline'
    _exchange(devices, {}, monkeypatch)

    assert phone['skills'].update_skill(skill['name'], {'category': 'work'}, owner='phone')
    moved = 'skills/work/' + skill['name']
    moved_origin = phone['root'] / moved / relative
    moved_origin.write_bytes(b'X' * (129 * 1024))
    _exchange(devices, {}, monkeypatch)
    assert destination.read_bytes() == b'Revised outline'
    assert not (desktop['root'] / moved).exists()
    moved_origin.write_bytes(b'Revised outline')
    _exchange(devices, {}, monkeypatch)
    assert not (desktop['root'] / folder).exists()
    assert (desktop['root'] / moved / relative).read_bytes() == b'Revised outline'
    _exchange(devices, {}, monkeypatch)
    assert phone['skills'].delete_skill(skill['name'], owner='phone')
    _exchange(devices, {}, monkeypatch)
    assert not (desktop['root'] / moved).exists()


def test_keeps_search_reference_ids_and_blocks_private_sources(devices, monkeypatch):
    from myai import assistant

    phone, desktop = devices
    with phone['sessions'].begin() as db:
        for identifier, label in (
            ('earlier', 'Original chat'),
            ('private', ' Incognito '),
            ('followup', 'Followup'),
            ('blocked', 'Private source followup'),
        ):
            db.add(Session(id=identifier, owner='phone', name=label, endpoint_url='', model='synthetic'))
        for identifier in ('earlier', 'private'):
            db.add(
                ChatMessage(id=identifier + '-message', session_id=identifier, role='user', content='Synthetic source')
            )
        for identifier, source in (('followup', 'earlier'), ('blocked', 'private')):
            event = {
                'tool': 'search_chats',
                'command': 'Nordsee',
                'status': 'completed',
                'exit_code': 0,
                'output': 'Frühere Gespräche für diese Antwort durchsucht.',
                'sources': [{'session_id': source, 'message_id': source + '-message'}],
            }
            db.add(
                ChatMessage(
                    id=identifier + '-message',
                    session_id=identifier,
                    role='assistant',
                    content='Synthetic answer',
                    meta_data=json.dumps({'tool_events': [event]}),
                )
            )
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        actual = db.get(ChatMessage, 'followup-message')
        stored = json.loads(actual.meta_data)
        links = stored['tool_events'][0]['sources']
        assert links == [{'session_id': 'earlier', 'message_id': 'earlier-message'}]
        assert db.get(ChatMessage, links[0]['message_id']).session_id == 'earlier'
        assert db.get(Session, 'blocked') is None
        assert db.get(Session, 'private') is None
        # The model sees that the search happened, not what it found.
        replay = assistant._history_for_model([{'role': actual.role, 'content': actual.content, 'metadata': stored}])
        assert [row['role'] for row in replay] == ['assistant', 'tool', 'assistant']
        assert replay[0]['tool_calls'][0]['function']['name'] == 'search_chats'
        assert 'Synthetic source' not in json.dumps(replay) and replay[-1]['content'] == 'Synthetic answer'


def test_preserves_binary_resources_and_keeps_older_rounds_safe(devices, monkeypatch):

    phone, desktop = devices
    for name in ('with-binary', 'with-text'):
        phone['skills'].add_skill(
            owner='phone', name=name, category='personal', status='draft', description='Synthetic skill references'
        )
    source = phone['root'] / 'skills/personal/with-binary/refs/chart.dat'
    source.parent.mkdir()
    source.write_bytes(b'\xa1\0\xff')
    text = phone['root'] / 'skills/personal/with-text/references.txt'
    text.write_bytes(b'Synthetic text')
    _exchange(devices, {}, monkeypatch)
    local = desktop['root'] / 'skills/personal/with-binary/refs/chart.dat'
    assert local.read_bytes() == b'\xa1\0\xff'
    assert desktop['skills'].read_skill_reference('with-binary', 'refs/chart.dat', owner='desktop') is None
    _exchange(devices, {}, monkeypatch)
    local.write_bytes(b'only text now')
    _exchange(devices, {}, monkeypatch)
    assert source.read_bytes() == b'only text now'
    _exchange(devices, {}, monkeypatch)
    assert phone['skills'].delete_skill('with-binary', owner='phone')
    _exchange(devices, {}, monkeypatch)
    assert not local.exists()


def test_transfers_saved_research_sources_and_blocks_unfinished_reports(devices, monkeypatch):

    phone, desktop = devices
    sources = [{'url': 'https://example.test/research', 'title': 'Quelle', 'image': 'https://example.test/photo.png'}]
    findings = [{'url': 'https://example.test/research', 'title': 'Quelle', 'summary': 'Ergebnis A.'}]
    metadata = {'research': True, 'model': 'test-model', 'research_sources': sources, 'research_findings': findings}
    outcomes = (
        ('completed', 'Finished Research', 'research', metadata),
        ('no-report', 'No final report', 'research', {}),
        ('pending', 'Clarification', 'research_pending', {}),
        ('private-research', 'Incognito', 'research', metadata),
    )
    with phone['sessions'].begin() as db:
        for identifier, name, mode, receipt in outcomes:
            db.add(Session(id=identifier, owner='phone', name=name, endpoint_url='', model='test-model', mode=mode))
            db.add(
                ChatMessage(
                    id=identifier + '-query',
                    session_id=identifier,
                    role='user',
                    content='Prüfanfrage',
                    timestamp=datetime(2026, 1, 2, 3, 4, 5),
                )
            )
            db.add(
                ChatMessage(
                    id=identifier + '-answer',
                    session_id=identifier,
                    role='assistant',
                    content='Prüfbericht',
                    timestamp=datetime(2026, 1, 2, 3, 4, 6),
                    meta_data=json.dumps(receipt),
                )
            )
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        assert db.get(Session, 'completed').mode == 'research'
        message = db.get(ChatMessage, 'completed-answer')
        assert message.content == 'Prüfbericht' and json.loads(message.meta_data) == metadata
        assert all(db.get(Session, identifier) is None for identifier in ('no-report', 'pending', 'private-research'))


def test_contact_sync_keeps_foreign_row_and_shows_all_conflicting_fields(devices):
    from myai.app.device_conflict_resolution import describe
    from myai.app.device_contact_records import apply_change, normalize

    record = normalize(
        {
            'kind': 'contact',
            'id': 'occupied',
            'values': {
                'name': 'Synthetischer Kontakt',
                'emails': [],
                'phones': ['+' + '7' * 450 + str(index) for index in range(12)],
                'address': 'Adresse ganz am Ende',
            },
        }
    )
    assert describe('test-pin', ('contact', 'occupied'), None, record, project_names={})['peer'].endswith(
        'Adresse ganz am Ende'
    )
    with devices[0]['sessions'].begin() as db:
        db.add(Contact(id='occupied', owner='other', name='Andere Person'))
        db.flush()
        assert not apply_change(db, 'phone', None, record)
        assert db.get(Contact, 'occupied').name == 'Andere Person'


def test_ports_local_contacts_and_keeps_divergent_edits_until_review(devices, monkeypatch):
    from myai.app import device_contact_records as contacts

    phone, desktop = devices
    with phone['sessions'].begin() as db:
        db.add(
            Contact(
                id='synthetic-contact',
                owner='phone',
                name='Änne Test',
                emails='["anne@example.invalid"]',
                phones='["+49 30 700000"]',
                address='Teststraße 42',
            )
        )
        db.add(Contact(id='account-contact', owner='phone', name='Provider contact', source='microsoft'))
        db.add(Contact(id='foreign-contact', owner='other', name='Other profile'))
    with phone['sessions']() as db:
        assert contacts.identifiers(db, 'phone', limit=10) == ['synthetic-contact']
        assert contacts.export_with_blocked(db, 'phone', limit=10, byte_budget=10000)[1] == []
        assert contacts.export_with_blocked(db, 'phone', limit=10, byte_budget=10000, known_ids={'account-contact'})[
            1
        ] == ['account-contact']
    for _ in range(2):
        _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        (contact,) = db.query(Contact).all()
        assert (contact.id, contact.owner, contact.name, contact.address) == (
            'synthetic-contact',
            'desktop',
            'Änne Test',
            'Teststraße 42',
        )
        assert json.loads(contact.emails) == ['anne@example.invalid']
        assert json.loads(contact.phones) == ['+49 30 700000']

    with phone['sessions'].begin() as db:
        db.get(Contact, 'synthetic-contact').address = 'Einseitig bearbeitete Adresse'
    for _ in range(2):
        _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        assert db.get(Contact, 'synthetic-contact').address == 'Einseitig bearbeitete Adresse'

    for device, name in ((phone, 'Telefon Fassung'), (desktop, 'Desktop Fassung')):
        with device['sessions'].begin() as db:
            db.get(Contact, 'synthetic-contact').name = name

    # Pairing already has an address. This test needs no discovery socket.
    monkeypatch.setattr('myai.app.device_sync_runner.DiscoveryResponder.update', lambda *_: None)

    def paired_pass():
        runners = [
            DeviceSyncRunner(
                d['sessions'],
                lambda _: False,
                memory_manager=d['memory'],
                upload_store=d['uploads'],
                preferences_path=d['preferences'],
                gallery_store=d['gallery'],
                skills_manager=d['skills'],
            )
            for d in devices
        ]
        try:
            for _ in range(240):
                for runner in runners:
                    runner.tick()
                results = [
                    runner.result(device['owner'], peer['identity'][2].hex())
                    for runner, device, peer in zip(runners, devices, reversed(devices))
                ]
                if all(result is not None for result in results):
                    return results
                time.sleep(0.05)
            raise AssertionError('Paired contact transfer did not complete')
        finally:
            for runner in runners:
                runner.close()

    phone_state, desktop_state = paired_pass()
    assert phone_state['conflicts'] == desktop_state['conflicts'] == 1
    (detail,) = desktop_state['conflict_details']
    assert detail['kind'] == 'contact'
    assert 'Desktop Fassung' in detail['resolution']['local'] and 'Telefon Fassung' in detail['resolution']['peer']
    with desktop['sessions'].begin() as db:
        assert db.get(Contact, 'synthetic-contact').name == 'Desktop Fassung'
        peer = read_peer(db, 'desktop', phone['identity'][2])
        save_peer(
            db,
            'desktop',
            peer['certificate'],
            peer['pin_hex'],
            peer['baseline'],
            expected=peer,
            role=peer['role'],
            host=peer['host'],
            port=peer['port'],
            pending=peer['pending'],
            choices={('contact', 'synthetic-contact'): detail['resolution']['token']},
        )
    for _ in range(2):
        _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        assert db.get(Contact, 'synthetic-contact').name == 'Telefon Fassung'
    with phone['sessions'].begin() as db:
        db.delete(db.get(Contact, 'synthetic-contact'))
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        assert db.get(Contact, 'synthetic-contact') is None


def test_transfers_and_repairs_task_images_then_removes_reference(devices, monkeypatch):
    from myai.app.device_note_records import export_with_blocked

    phone, desktop = devices
    png = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOQnJYCAAHfARTP5Tw8AAAAAElFTkSuQmCC'
    )
    identifier = 'd' * 32 + '.png'
    ref = {**_ref(identifier, png), 'name': identifier, 'mime': 'image/png'}
    url = '/api/upload/' + identifier
    assert phone['uploads'].import_file('phone', ref, png)
    with phone['sessions'].begin() as db:
        db.add_all(
            (
                Note(id='illustrated', owner='phone', title='Synthetisch', image_url=url, note_type='todo'),
                Note(id='external', owner='phone', image_url='https://example.invalid/photo.png'),
                Note(id='embedded', owner='phone', image_url='data:image/png;base64,AA=='),
                Note(id='foreign-file', owner='other', image_url=url),
            )
        )
    with phone['sessions']() as db:
        records, blocked = export_with_blocked(db, 'phone', limit=10, upload_store=phone['uploads'])
        assert [r['values']['image_ref'] for r in records] == [ref]
        assert blocked == ['embedded', 'external']
        assert export_with_blocked(db, 'other', limit=10, upload_store=phone['uploads']) == (
            [],
            ['foreign-file'],
        )

    for _ in range(2):
        _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        (row,) = db.query(Note).all()
        assert (row.id, row.owner, row.image_url) == ('illustrated', 'desktop', url)
    assert desktop['uploads'].read('desktop', ref) == png
    assert desktop['uploads'].read('other', ref) is None

    (registered,) = desktop['uploads'].handler._load_upload_index().values()
    Path(registered['path']).unlink()
    assert not desktop['uploads'].available('desktop', ref)
    _exchange(devices, {}, monkeypatch)
    assert desktop['uploads'].read('desktop', ref) == png

    with phone['sessions'].begin() as db:
        db.get(Note, 'illustrated').image_url = None
    for _ in range(2):
        _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        assert db.get(Note, 'illustrated').image_url is None
    assert desktop['uploads'].read('desktop', ref) == png


def test_reviewed_task_image_choice_survives_an_incomplete_file_pass(devices, monkeypatch):
    from myai.app.device_conflict_resolution import choice_token
    from myai.app.device_note_records import export_with_blocked

    phone, desktop = devices
    with phone['sessions'].begin() as db:
        db.add(Note(id='chosen-image', owner='phone', title='Synthetische Aufgabe', note_type='todo'))
    for _ in range(2):
        _exchange(devices, {}, monkeypatch)
    png = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOQnJYCAAHfARTP5Tw8AAAAAElFTkSuQmCC'
    )
    identifier = 'e' * 32 + '.png'
    ref = {**_ref(identifier, png), 'name': identifier, 'mime': 'image/png'}
    url = '/api/upload/' + identifier
    assert phone['uploads'].import_file('phone', ref, png)
    with phone['sessions'].begin() as db:
        db.get(Note, 'chosen-image').image_url = url
        (peer_record,), _ = export_with_blocked(db, 'phone', limit=10, upload_store=phone['uploads'])
    with desktop['sessions'].begin() as db:
        db.get(Note, 'chosen-image').title = 'Meine zweite Fassung'
        (local_record,), _ = export_with_blocked(db, 'desktop', limit=10, upload_store=desktop['uploads'])
        peer = read_peer(db, 'desktop', phone['identity'][2])
        key = ('note', 'chosen-image')
        token = choice_token(peer['pin_hex'], key, local_record, peer_record)
        save_peer(
            db,
            'desktop',
            peer['certificate'],
            peer['pin_hex'],
            peer['baseline'],
            expected=peer,
            role=peer['role'],
            host=peer['host'],
            port=peer['port'],
            pending=peer['pending'],
            choices={key: token},
        )

    monkeypatch.setattr(device_attachment_transfer, 'PART_BYTES', 48)
    monkeypatch.setattr(device_attachment_transfer, '_PARTS_PER_PASS', 1)
    monkeypatch.setattr(device_attachment_transfer, '_FILES_SECONDS', 0)
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        assert db.get(Note, 'chosen-image').title == 'Meine zweite Fassung'
        assert read_peer(db, 'desktop', phone['identity'][2])['choices'] == {key: token}
    assert not desktop['uploads'].available('desktop', ref)
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        note = db.get(Note, 'chosen-image')
        assert (note.title, note.image_url) == ('Synthetische Aufgabe', url)
        assert read_peer(db, 'desktop', phone['identity'][2])['choices'] == {}
    assert desktop['uploads'].read('desktop', ref) == png


def test_migrated_notes_roundtrip_as_one_document_with_an_existing_photo(devices, monkeypatch):
    from myai.legacy_notes import ALIAS, document_id, migrate, resolve
    from myai.api.document_helpers import apply_document_revision, document_revision

    phone, desktop = devices
    image = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOQnJYCAAHfARTP5Tw8AAAAAElFTkSuQmCC'
    )
    identifier = 'c' * 32 + '.png'
    ref = {**_ref(identifier, image), 'name': identifier, 'mime': 'image/png'}
    assert phone['uploads'].import_file('phone', ref, image)
    with phone['sessions'].begin() as db:
        db.add_all(
            [
                Note(
                    id='old-shared-note',
                    owner='phone',
                    title='Gemeinsame Notiz',
                    content='Gemeinsamer Text',
                    source='agent',
                    created_at=datetime(2026, 1, 2),
                    updated_at=datetime(2026, 1, 2),
                ),
                Note(
                    id='old-photo-note',
                    owner='phone',
                    title='Bildnotiz',
                    content='Mit Bild',
                    image_url='/api/upload/' + identifier,
                ),
                Note(id='old-reminder', owner='phone', title='Erinnerung', due_date='2026-12-01T10:00:00'),
            ]
        )
        db.flush()
        migrate(db, 'phone')
        migrate(db, 'phone')
        assert db.query(Document).count() == 2
        assert db.get(Note, 'old-shared-note').note_type == ALIAS
        assert db.get(Note, 'old-shared-note').content is None
    with desktop['sessions'].begin() as db:
        db.add(
            Note(
                id='old-shared-note',
                owner='desktop',
                title='Gemeinsame Notiz',
                content='Gemeinsamer Text',
                created_at=datetime(2026, 1, 5),
                updated_at=datetime(2026, 1, 5),
            )
        )
        db.flush()
        migrate(db, 'desktop')
    for _ in range(3):
        _exchange(devices, {}, monkeypatch)
    with desktop['sessions'].begin() as db:
        assert db.query(Document).count() == 2
        assert resolve(db, 'desktop', 'old-photo-note') == {'document_id': document_id('old-photo-note')}
        assert db.get(Note, 'old-reminder').due_date == '2026-12-01T10:00:00'
        photo = db.get(Document, document_id('old-photo-note'))
        assert identifier in photo.current_content
        doc = db.get(Document, document_id('old-shared-note'))
        assert doc.created_at == datetime(2026, 1, 2)
        apply_document_revision(db, doc, 'Auf dem Desktop ergänzt.', document_revision(doc), source='user')
    assert desktop['uploads'].read('desktop', ref) == image
    for _ in range(2):
        _exchange(devices, {}, monkeypatch)
    with phone['sessions']() as db:
        doc = db.get(Document, document_id('old-shared-note'))
        assert doc.current_content == 'Auf dem Desktop ergänzt.'
        assert db.query(Document).count() == 2
        assert [version.content for version in doc.versions] == ['Gemeinsamer Text', 'Auf dem Desktop ergänzt.']


def _local_calendar(device, identifier, *, event=None):
    with device['sessions'].begin() as db:
        db.add(CalendarCal(id=identifier, owner=device['owner'], name=identifier, color='#4186af', source='local'))
        if event:
            db.flush()
            db.add(
                CalendarEvent(
                    uid=event,
                    calendar_id=identifier,
                    summary='Synthetischer Termin',
                    dtstart=datetime(2026, 11, 26, 9),
                    dtend=datetime(2026, 11, 26, 10),
                )
            )


def test_syncs_web_chat_sources_and_pins_compatibility(devices, monkeypatch):
    from myai import web_access

    phone, desktop = devices
    sources = [
        {'title': 'Synthetische Quelle', 'url': 'https://example.test/page?edition=2026'},
        {
            'title': 'Ältere Quelle',
            'url': 'https://foo_bar.example.test/' + '漢' * 1500,
            'snippet': 'Gespeicherter Ausschnitt aus der älteren Websuche.',
        },
    ]
    receipt = {
        'round': 1,
        'tool': 'web_search',
        'desc': 'web_search',
        'command': '{"query":"Beispiel"}',
        'output': 'Synthetischer Werkzeugbeleg',
        'exit_code': 0,
        'status': 'completed',
    }
    metadata = {'tool_events': [receipt], 'round_texts': ['', 'Ergebnis mit Beleg.'], 'web_sources': sources}
    with phone['sessions'].begin() as db:
        for identifier, title in (
            ('search', 'Websuche'),
            ('private-search', 'Incognito'),
            ('invalid-search', 'Historie mit lokaler Quelle'),
            ('plain', 'Einfacher Chat'),
        ):
            db.add(
                Session(
                    id=identifier,
                    owner='phone',
                    name=title,
                    endpoint_url='',
                    model='synthetic',
                    headers={'Authorization': 'synthetic-device-only'} if identifier == 'search' else {},
                )
            )
            stored = (
                metadata
                if identifier != 'invalid-search'
                else {
                    **metadata,
                    'web_sources': [{'title': 'Lokal', 'url': 'http://127.0.0.1/'}],
                }
            )
            db.add(
                ChatMessage(
                    id=identifier + '-answer',
                    session_id=identifier,
                    role='assistant',
                    content='Ergebnis mit Beleg.',
                    meta_data=json.dumps(stored) if identifier != 'plain' else None,
                )
            )

    def no_web_request(*args, **kwargs):
        pytest.fail('Reading transferred history must not call the web connector')

    monkeypatch.setattr(web_access, '_download', no_web_request)
    for _ in range(2):
        _exchange(devices, {}, monkeypatch)
    with desktop['sessions'].begin() as db:
        chat = db.get(Session, 'search')
        assert (chat.owner, chat.headers, chat.endpoint_url) == ('desktop', {}, '')
        answer = db.get(ChatMessage, 'search-answer')
        assert json.loads(answer.meta_data) == metadata
        assert db.get(Session, 'private-search') is None
        assert db.get(Session, 'invalid-search') is None
        chat.name = 'Recherche am Desktop umbenannt'
    _exchange(devices, {}, monkeypatch)
    with phone['sessions']() as db:
        assert db.get(Session, 'search').name == 'Recherche am Desktop umbenannt'
        assert db.get(Session, 'search').headers == {'Authorization': 'synthetic-device-only'}
        assert json.loads(db.get(ChatMessage, 'search-answer').meta_data) == metadata


@pytest.mark.parametrize('parallel_discard', [False, True], ids=['accept', 'offline-conflict'])
def test_syncs_document_proposals_without_replaying_the_edit(devices, monkeypatch, parallel_discard):
    from types import SimpleNamespace
    from uuid import UUID

    from myai import document_collaboration
    from myai.api.document_helpers import document_revision

    phone, desktop = devices
    identifier = 'a44f0433-0415-451b-8f4d-fd8ecab33128'
    with phone['sessions'].begin() as db:
        doc = Document(
            id=identifier,
            title='Synthetic shared draft',
            owner='phone',
            language='markdown',
            current_content='📄 Original saved text',
        )
        db.add(doc)
        db.flush()
        db.add(
            DocumentProposal(
                id='synthetic-edit',
                document_id=doc.id,
                owner='phone',
                revision=document_revision(doc),
                start=3,
                end=11,
                original='Original',
                replacement='Improved',
            )
        )

    for _ in range(2):
        _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        assert db.get(Document, identifier).current_content == '📄 Original saved text'
        row = db.get(DocumentProposal, 'synthetic-edit')
        assert (row.owner, row.replacement, row.state) == ('desktop', 'Improved', 'pending')

    monkeypatch.setattr(document_collaboration, '_document_owner', lambda request: request.state.owner)
    monkeypatch.setattr(document_collaboration, 'SessionLocal', desktop['sessions'])
    request = SimpleNamespace(state=SimpleNamespace(owner='desktop'), app=SimpleNamespace(state=SimpleNamespace()))
    accepted = document_collaboration.accept_document_proposal(request, UUID(identifier), 'synthetic-edit')
    accepted_text = '📄 Improved saved text'
    assert accepted['current_content'] == accepted_text
    if parallel_discard:
        png = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOQnJYCAAHfARTP5Tw8AAAAAElFTkSuQmCC'
        )
        image_id = 'e' * 32 + '.png'
        attachment = {**_ref(image_id, png), 'name': image_id, 'mime': 'image/png'}
        assert desktop['uploads'].import_file('desktop', attachment, png)
        accepted_text += f'\n![Local image](/api/upload/{image_id})'
        with desktop['sessions'].begin() as db:
            # An edit made after accepting the suggestion exists only on the PC.
            db.get(Document, identifier).current_content = accepted_text
            db.query(DocumentVersion).filter_by(document_id=identifier).one().content = accepted_text
        monkeypatch.setattr(document_collaboration, 'SessionLocal', phone['sessions'])
        request.state.owner = 'phone'
        assert document_collaboration.discard_document_proposal(request, UUID(identifier), 'synthetic-edit') == {
            'state': 'discarded',
        }

    for _ in range(2):
        states = _exchange(devices, {}, monkeypatch)
        assert all(side['result']['conflicts'] == int(parallel_discard) for side in states)
    for device in devices:
        discarded = device is phone and parallel_discard
        with device['sessions']() as db:
            doc = db.get(Document, identifier)
            row = db.get(DocumentProposal, 'synthetic-edit')
            assert row.state == ('discarded' if discarded else 'accepted')
            assert row.original == row.replacement == ''
            assert row.applied_revision == (None if discarded else accepted['revision'])
            assert doc.current_content == ('📄 Original saved text' if discarded else accepted_text)
            assert (doc.version_count, db.query(DocumentVersion).filter_by(document_id=identifier).count()) == (
                (1, 0) if discarded else (2, 1)
            )
    if not parallel_discard:
        return

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from myai.app import device_preview_routes

    pin = phone['identity'][2].hex()
    app = FastAPI()
    app.state.auth_manager = SimpleNamespace(
        get_username_for_token=lambda token: 'desktop' if token == 'desk' else None
    )
    app.state.device_sync = SimpleNamespace(
        result=lambda owner, peer_pin: last if (owner, peer_pin) == ('desktop', pin) else None
    )
    app.include_router(device_preview_routes.router)
    app.dependency_overrides[device_preview_routes._owner] = lambda: 'desktop'
    monkeypatch.setattr(device_preview_routes, 'SessionLocal', desktop['sessions'])
    url = f'/api/myai/assistant/devices/preview/paired/{pin}/conflicts'

    def exchange():
        return _exchange(devices, {}, monkeypatch, paired=True)[1]['result']

    last = exchange()
    resolution = last['conflict_details'][0]['resolution']
    assert resolution['action'] == 'keep_document_copy'
    assert 'Angenommen' in resolution['local']
    assert '📄 Improved saved text' in resolution['local']
    assert 'Verworfen' in resolution['peer'] and '📄 Original saved text' in resolution['peer']
    with TestClient(app, cookies={'odysseus_session': 'desk'}) as browser:
        assert browser.post(url, json={'token': resolution['token']}).json() == {'state': 'queued'}
        with phone['sessions'].begin() as db:
            db.get(Document, identifier).title = 'A later change on the phone'
        last = exchange()
        assert last['conflicts'] == 1
        with desktop['sessions']() as db:
            assert db.query(Document).count() == 1
            assert read_peer(db, 'desktop', pin)['choices'] == {}
        assert browser.post(url, json={'token': resolution['token']}).status_code == 409
        token = last['conflict_details'][0]['resolution']['token']
        assert browser.post(url, json={'token': token}).json() == {'state': 'queued'}
        assert browser.post(url, json={'token': token}).json() == {'state': 'queued'}

    applied = exchange()
    assert (applied['added'], applied['updated'], applied['conflicts']) == (1, 1, 0)
    for _ in range(3):
        assert exchange()['conflicts'] == 0
    copy_ids = set()
    for device in devices:
        with device['sessions']() as db:
            original = db.get(Document, identifier)
            assert original.current_content == '📄 Original saved text'
            assert original.title == 'A later change on the phone'
            assert db.get(DocumentProposal, 'synthetic-edit').state == 'discarded'
            assert not original.versions
            branch = db.query(Document).filter(Document.id != identifier).one()
            copy_ids.add(branch.id)
            assert branch.current_content == accepted_text
            assert branch.title.endswith('(lokale Fassung)')
            assert [(row.version_number, row.content) for row in branch.versions] == [(2, branch.current_content)]
            copied_proposal = db.query(DocumentProposal).filter_by(document_id=branch.id).one()
            assert copied_proposal.id != 'synthetic-edit' and copied_proposal.owner == device['owner']
            assert copied_proposal.state == 'accepted' and copied_proposal.applied_revision == accepted['revision']
        assert device['uploads'].read(device['owner'], attachment) == png
    assert len(copy_ids) == 1


def test_syncs_empty_calendars_and_merges_rename_independently_of_event_changes(devices, monkeypatch):

    phone, desktop = devices
    _local_calendar(phone, 'Leer')
    _local_calendar(phone, 'Arbeit', event='event-1')
    with phone['sessions'].begin() as db:
        db.add(CalendarCal(id='externally-managed', owner='phone', name='External', source='google'))
    for _ in range(2):
        _exchange(devices, {}, monkeypatch)
    with desktop['sessions'].begin() as db:
        assert {row.id for row in db.query(CalendarCal)} == {'Arbeit', 'Leer'}
        assert db.get(CalendarCal, 'Leer').owner == 'desktop'
        db.get(CalendarEvent, 'event-1').summary = 'Termintext auf dem Desktop'
    with phone['sessions'].begin() as db:
        calendar = db.get(CalendarCal, 'Arbeit')
        calendar.name = 'Meine Arbeit'
        calendar.color = '#275c51'

    _exchange(devices, {}, monkeypatch)
    for device in devices:
        with device['sessions']() as db:
            calendar = db.get(CalendarCal, 'Arbeit')
            assert (calendar.name, calendar.color) == ('Meine Arbeit', '#275c51')
            assert db.get(CalendarEvent, 'event-1').summary == 'Termintext auf dem Desktop'


def test_calendar_deletion_leaves_other_device_events_until_group_can_be_applied(devices, monkeypatch):
    phone, desktop = devices
    _local_calendar(phone, 'Arbeit', event='paired-event')
    for _ in range(2):
        _exchange(devices, {}, monkeypatch)
    with phone['sessions'].begin() as db:
        db.delete(db.get(CalendarCal, 'Arbeit'))
    with desktop['sessions'].begin() as db:
        db.add(
            CalendarEvent(
                uid='additional-event',
                calendar_id='Arbeit',
                summary='New desktop event',
                dtstart=datetime(2026, 11, 26, 11),
                dtend=datetime(2026, 11, 26, 12),
            )
        )

    result = _exchange(devices, {}, monkeypatch)
    assert all(side['result']['conflicts'] for side in result)
    with desktop['sessions'].begin() as db:
        assert db.get(CalendarCal, 'Arbeit') is not None
        assert {row.uid for row in db.query(CalendarEvent)} == {'paired-event', 'additional-event'}
        db.delete(db.get(CalendarEvent, 'additional-event'))
    with phone['sessions']() as db:
        assert not db.query(CalendarCal).count()
        assert not db.query(CalendarEvent).count()

    _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        assert not db.query(CalendarCal).count()
        assert not db.query(CalendarEvent).count()


def test_calendar_choice_survives_savepoint_rejection(devices, monkeypatch):
    from myai.app.device_calendar_records import export_with_blocked
    from myai.app.device_conflict_resolution import choice_token

    phone, desktop = devices
    _local_calendar(phone, 'Arbeit', event='edited')
    for _ in range(2):
        _exchange(devices, {}, monkeypatch)
    with phone['sessions'].begin() as db:
        db.delete(db.get(CalendarCal, 'Arbeit'))
    with desktop['sessions'].begin() as db:
        db.get(CalendarEvent, 'edited').summary = 'Changed on desktop'
        db.add(
            CalendarEvent(
                uid='blocked',
                calendar_id='Arbeit',
                summary='Not portable',
                origin='google',
                dtstart=datetime(2026, 11, 26, 11),
                dtend=datetime(2026, 11, 26, 12),
            )
        )
        db.flush()
        (record,), blocked = export_with_blocked(db, 'desktop', limit=10)
        assert blocked == ['blocked']
        key = ('calendar', 'edited')
        peer = read_peer(db, 'desktop', phone['identity'][2])
        token = choice_token(peer['pin_hex'], key, record, None)
        save_peer(
            db,
            'desktop',
            peer['certificate'],
            peer['pin_hex'],
            peer['baseline'],
            expected=peer,
            role=peer['role'],
            host=peer['host'],
            port=peer['port'],
            pending=peer['pending'],
            choices={key: token},
        )
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions'].begin() as db:
        assert read_peer(db, 'desktop', phone['identity'][2])['choices'] == {key: token}
        assert {row.uid for row in db.query(CalendarEvent)} == {'edited', 'blocked'}
        db.delete(db.get(CalendarEvent, 'blocked'))
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        assert read_peer(db, 'desktop', phone['identity'][2])['choices'] == {}
        assert db.get(CalendarCal, 'Arbeit') is None


def test_calendar_conflict_window_prioritizes_choices_not_yet_reviewed(devices):
    from myai.app.device_calendar_records import export_with_blocked
    from myai.app.device_conflict_resolution import choice_token
    from myai.app.device_sync_operation import _conflict_details

    phone = devices[0]
    _local_calendar(phone, 'Arbeit', event='base')
    with phone['sessions']() as db:
        (record,), _ = export_with_blocked(db, 'phone', limit=10)
    records = [{**record, 'id': f'event-{index:02}'} for index in range(26)]
    keys = {('calendar', row['id']) for row in records}
    pin = devices[1]['identity'][2].hex()
    queued = {('calendar', row['id']): choice_token(pin, ('calendar', row['id']), row, None) for row in records[:24]}
    details = _conflict_details(
        {'records': records}, {'records': []}, keys, set(), unresolved=keys, queued=queued, pin=pin
    )
    assert [row['reference'] for row in details[:2]] == ['event-24', 'event-25']
    assert all('resolution' in row for row in details)
    with phone['sessions'].begin() as db:
        other = devices[1]['identity']
        all_choices = {
            ('calendar', row['id']): choice_token(pin, ('calendar', row['id']), row, None) for row in records
        }
        save_peer(
            db,
            'phone',
            other[0],
            other[2],
            {},
            expected=None,
            role='connect',
            host='127.0.0.1',
            port=42000,
            choices=all_choices,
        )
        assert read_peer(db, 'phone', pin)['choices'] == all_choices


def test_transfers_finished_work_with_chats_and_input_then_removes_it(devices, monkeypatch):
    phone, desktop = devices
    _finished_work(phone)
    versions = {}
    _exchange(devices, versions, monkeypatch)
    _exchange(devices, versions, monkeypatch)
    with desktop['sessions']() as db:
        work = db.get(AgentWork, 'completed-work')
        assert work.state == 'done' and work.owner == 'desktop' and work.run_id is None
        assert db.get(Session, 'original-conversation').owner == 'desktop'
        assert db.get(Session, 'work-conversation').owner == 'desktop'
        assert db.get(AgentWorkInput, 'work-input').text == 'Arbeitsauftrag präzisiert'
        assert json.loads(db.get(ChatMessage, 'work-message').meta_data)['tool_events'][0]['tool'] == 'manage_notes'
    with phone['sessions'].begin() as db:
        db.delete(db.get(AgentWorkInput, 'work-input'))
        db.flush()
        db.delete(db.get(AgentWork, 'completed-work'))
        db.delete(db.get(ChatMessage, 'work-message'))
        db.flush()
        db.delete(db.get(Session, 'work-conversation'))
    _exchange(devices, versions, monkeypatch)
    with desktop['sessions']() as db:
        assert db.get(AgentWork, 'completed-work') is None
        assert db.get(AgentWorkInput, 'work-input') is None
        assert db.get(Session, 'work-conversation') is None
        assert db.get(Session, 'original-conversation') is not None


def test_parent_chat_conflict_preserves_all_linked_work_data(devices, monkeypatch):
    phone, desktop = devices
    _finished_work(phone)
    versions = {}
    _exchange(devices, versions, monkeypatch)
    _exchange(devices, versions, monkeypatch)
    with phone['sessions'].begin() as db:
        db.get(Session, 'original-conversation').name = 'Synthetische Telefon-Fassung'
        db.get(AgentWork, 'completed-work').result = 'Synthetischer neuer Arbeitsstand'
    with desktop['sessions'].begin() as db:
        db.get(Session, 'original-conversation').name = 'Unabhängige Desktop-Fassung'
    states = _exchange(devices, versions, monkeypatch)
    assert all(state['result']['conflicts'] == 3 for state in states)
    with desktop['sessions']() as db:
        assert db.get(AgentWork, 'completed-work').result == 'Beschreibung des erledigten Auftrags'
        assert db.get(Session, 'original-conversation').name == 'Unabhängige Desktop-Fassung'


def test_foreign_terminal_work_id_vetoes_both_chat_inserts(devices, monkeypatch):
    phone, desktop = devices
    _finished_work(phone)
    with desktop['sessions'].begin() as db:
        db.add(
            Session(
                id='foreign-conversation',
                owner='other',
                name='Unrelated profile',
                model='',
                endpoint_url='',
                headers={},
            )
        )
        db.flush()
        db.add(
            AgentWork(
                id='completed-work',
                owner='other',
                session_id='foreign-conversation',
                title='Different work',
                goal='Unrelated objective',
                creation_id='foreign-request',
                creation_digest='c' * 64,
                state='done',
            )
        )
    states = _exchange(devices, {}, monkeypatch)
    assert states[1]['result']['conflicts'] == 3
    with desktop['sessions']() as db:
        assert db.get(AgentWork, 'completed-work').owner == 'other'
        assert db.get(Session, 'work-conversation') is None
        assert db.get(Session, 'original-conversation') is None
        assert db.get(ChatMessage, 'work-message') is None


def test_project_sources_transfer_original_and_remove_from_peer(devices, monkeypatch):
    phone, desktop = devices
    data = b'Synthetic project briefing.'
    ref = _ref('d' * 32 + '.txt', data)
    assert phone['uploads'].import_file('phone', ref, data)
    with phone['sessions'].begin() as db:
        db.add(Project(id='brand-project', owner='phone', name='Studio'))
        db.flush()
        db.add(
            ProjectSource(
                id='briefing-source',
                project_id='brand-project',
                kind='file',
                reference=ref['attachment_id'],
                title='Briefing',
                content=data.decode(),
                attachment=ref,
            )
        )

    def sync():
        return _exchange(devices, {}, monkeypatch)

    sync()
    assert desktop['uploads'].read('desktop', ref) == data
    with desktop['sessions']() as db:
        assert db.get(Project, 'brand-project').owner == 'desktop'
        assert db.get(ProjectSource, 'briefing-source').content == data.decode()
    sync()  # Commit the shared baseline.
    with phone['sessions'].begin() as db:
        db.delete(db.get(ProjectSource, 'briefing-source'))
    sync()
    with desktop['sessions']() as db:
        assert db.get(ProjectSource, 'briefing-source') is None
        assert db.get(Project, 'brand-project').name == 'Studio'
