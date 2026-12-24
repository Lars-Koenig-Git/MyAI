import json
from copy import deepcopy
from datetime import datetime

import pytest
from sqlalchemy import create_engine, event, null
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # synthetic database and import settings
from myai.base.database import (
    Base,
    Document,
    DocumentEditorRecovery,
    DocumentProposal,
    DocumentVersion,
    PendingExternalAction,
    Session,
)
from myai.action_log import DOMAINS
from myai.app import device_document_records as records


@pytest.fixture
def devices():
    engines = [create_engine('sqlite:///:memory:') for _ in range(2)]
    for engine in engines:

        @event.listens_for(engine, 'connect')
        def foreign_keys(connection, _):
            connection.execute('PRAGMA foreign_keys=ON')

        Base.metadata.create_all(engine)
    yield [sessionmaker(bind=engine, expire_on_commit=False) for engine in engines]
    for engine in engines:
        engine.dispose()


def document(db, identifier='doc', owner='alice', **extra):
    stamp = datetime(2026, 11, 23, 9, 30, 15, 123456)
    db.add(
        Document(
            id=identifier,
            owner=owner,
            title='Ä 😀',
            language='markdown',
            current_content='new\n',
            version_count=2,
            is_active=True,
            archived=False,
            tidy_verdict='keep',
            created_at=stamp,
            updated_at=stamp,
            **extra,
        )
    )
    db.add_all(
        [
            DocumentVersion(
                id=identifier + '-v1',
                document_id=identifier,
                version_number=1,
                content='old\n',
                summary='Created',
                source='user',
                created_at=stamp,
            ),
            DocumentVersion(
                id=identifier + '-v2',
                document_id=identifier,
                version_number=2,
                content='new\n',
                summary='Manual edit',
                source='user',
                created_at=stamp,
            ),
        ]
    )


def exported(db):
    result, blocked = records.export_with_blocked(db, 'alice', limit=20)
    assert not blocked
    return result[0]


def test_roundtrip_history_and_archive_removed(devices):
    a, b = devices
    with a.begin() as db:
        document(db)
    with a() as db:
        original = exported(db)
        assert records.identifiers(db, 'alice', limit=20) == ['doc']
    with b.begin() as db:
        assert records.apply_change(db, 'bob', None, original)
        assert records.current(db, 'bob', original) == 'same'
    changed = deepcopy(original)
    changed['values']['archived'] = True
    changed['values']['is_active'] = False
    changed['values']['versions'][1]['content'] = 'coalesced'
    changed['values']['current_content'] = 'coalesced'
    with b.begin() as db:
        assert records.apply_change(db, 'bob', original, changed)
        assert records.current(db, 'bob', changed) == 'same'
        row = db.get(Document, 'doc')
        assert row.archived and not row.is_active and row.tidy_verdict == 'keep'
        assert db.get(DocumentVersion, 'doc-v1').content == 'old\n'
    with b.begin() as db:
        assert records.apply_change(db, 'bob', changed, None)
        assert db.get(Document, 'doc') is None and db.get(DocumentVersion, 'doc-v1') is None


def test_conflict_history_and_version_collision(devices):
    a, b = devices
    with a.begin() as db:
        document(db)
    with a() as db:
        original = exported(db)
    with b.begin() as db:
        assert records.apply_change(db, 'alice', None, original)
        document(db, 'other', owner='other')
    missing = deepcopy(original)
    missing['values']['versions'].pop()
    collision = deepcopy(original)
    collision['values']['version_count'] = 3
    collision['values']['versions'].append(dict(collision['values']['versions'][0], id='other-v1', version_number=3))
    with b.begin() as db:
        assert not records.apply_change(db, 'alice', original, missing)
        assert not records.apply_change(db, 'alice', original, collision)
        assert records.current(db, 'alice', original) == 'same'
        db.get(DocumentVersion, 'doc-v1').content = 'local edit'
        db.flush()
        assert not records.apply_change(db, 'alice', original, None)
        assert db.get(DocumentVersion, 'doc-v1').content == 'local edit'


def test_blocked_linkage_and_missing_are_distinct(devices):
    a, _ = devices
    with a.begin() as db:
        db.add(Session(id='session', owner='alice', name='Session', model='synthetic', endpoint_url='', headers={}))
        db.flush()
        document(db, 'portable')
        document(db, 'linked', session_id='session')
        document(db, 'proposal')
        document(db, 'email', source_email_uid='uid')
        document(db, 'foreign', owner='bob')
        document(db, 'file')
        db.flush()
        db.add(
            DocumentProposal(
                id='p',
                document_id='proposal',
                owner='alice',
                revision='x',
                start=0,
                end=0,
                original='',
                replacement='x',
                state='pending',
            )
        )
        db.get(DocumentVersion, 'file-v1').content = '<!-- pdf_source upload_id="x.pdf" -->'
    with a() as db:
        result, blocked = records.export_with_blocked(db, 'alice', limit=20, known_ids={'foreign', 'missing'})
        assert [x['id'] for x in result] == ['linked', 'portable']
        assert set(blocked) == {'proposal', 'email', 'foreign', 'file'}
        record = result[0]
        for identifier in blocked:
            candidate = dict(record, id=identifier)
            assert records.current(db, 'alice', candidate) == 'blocked'
        assert records.current(db, 'alice', dict(record, id='missing')) == 'missing'


def test_bounds_and_untrusted_input(devices):
    a, _ = devices
    with a.begin() as db:
        document(db)
    with a() as db:
        record = exported(db)
        assert records.export_with_blocked(db, 'alice', limit=20, byte_budget=1) == ([], ['doc'])
        oversized = deepcopy(record)
        oversized['values']['current_content'] = 'x' * (records._MAX_BYTES + 1)
        with pytest.raises(ValueError):
            records.normalize(oversized)
        duplicate = deepcopy(record)
        duplicate['values']['versions'][1]['version_number'] = 1
        with pytest.raises(ValueError):
            records.normalize(duplicate)
        aware = deepcopy(record)
        aware['values']['updated_at'] += '+00:00'
        with pytest.raises(ValueError):
            records.normalize(aware)


def test_document_approval_guard_is_scoped(devices):
    a, _ = devices
    with a.begin() as db:
        document(db, 'one')
        document(db, 'two')
        db.add(
            PendingExternalAction(
                id='calendar', owner='alice', domain='calendar_write', action='create', status='pending', payload='{}'
            )
        )
        db.add(
            PendingExternalAction(
                id='foreign', owner='bob', domain='workspace_action', action='delete', status='pending', payload='bad'
            )
        )
        db.add(
            PendingExternalAction(
                id='document-action',
                owner='alice',
                domain='workspace_action',
                action='delete',
                status='pending',
                payload=json.dumps(
                    {'tool': 'manage_documents', 'content': json.dumps({'action': 'delete', 'document_id': 'one'})}
                ),
            )
        )
    with a() as db:
        result, blocked = records.export_with_blocked(db, 'alice', limit=20)
        assert [r['id'] for r in result] == ['two']
        assert blocked == ['one']
    with a.begin() as db:
        db.get(PendingExternalAction, 'document-action').payload = json.dumps(
            {'tool': 'edit_document', 'content': '{}'}
        )
    with a() as db:
        assert records.export_with_blocked(db, 'alice', limit=20) == ([], ['one', 'two'])


def test_no_open_entry_of_the_protocol_holds_documents_back(devices):
    a, _ = devices
    with a.begin() as db:
        document(db, 'one')
        for domain in DOMAINS:
            db.add(
                PendingExternalAction(
                    id=domain, owner='alice', domain=domain, action='call', status='pending', payload='{"x":1}'
                )
            )
    with a() as db:
        result, blocked = records.export_with_blocked(db, 'alice', limit=20)
        assert ([r['id'] for r in result], blocked) == (['one'], [])


def test_nullable_version_timestamp_stays_null(devices):
    a, b = devices
    with a.begin() as db:
        document(db)
        db.flush()
        db.get(DocumentVersion, 'doc-v1').created_at = null()
    with a() as db:
        record = exported(db)
        assert record['values']['versions'][0]['created_at'] is None
    with b.begin() as db:
        assert records.apply_change(db, 'alice', None, record)
        db.flush()
        assert records.current(db, 'alice', record) == 'same'
        assert db.get(DocumentVersion, 'doc-v1').created_at is None


def test_document_attachment_history_manifest_and_availability(devices):
    a, b = devices
    identifier = 'a' * 32 + '.png'
    ref = {
        'type': 'attachment_ref',
        'attachment_id': identifier,
        'name': identifier,
        'mime': 'image/png',
        'size': 7,
        'checksum_sha256': 'b' * 64,
    }

    class Store:
        def __init__(self, ready=True):
            self.ready = ready

        def document_reference(self, owner, ident):
            return dict(ref) if owner == 'alice' and ident == identifier else None

        def available(self, owner, candidate):
            return self.ready and owner == 'alice' and candidate == ref

    with a.begin() as db:
        document(db)
        db.flush()
        db.get(DocumentVersion, 'doc-v1').content = f'![old](/api/upload/{identifier})'
    with a() as db:
        assert records.export_with_blocked(db, 'alice', limit=20) == ([], ['doc'])
        assert records.export_with_blocked(db, 'alice', limit=20) == ([], ['doc'])
        result, blocked = records.export_with_blocked(db, 'alice', limit=20, upload_store=Store(ready=False))
        assert not blocked
        record = result[0]
        assert record['values']['attachment_refs'] == [ref]
    for modify in ('missing', 'extra', 'wrong', 'duplicate'):
        bad = deepcopy(record)
        refs = bad['values']['attachment_refs']
        if modify == 'missing':
            refs.clear()
        elif modify == 'extra':
            refs.append(dict(ref, attachment_id='c' * 32 + '.png', name='c' * 32 + '.png'))
        elif modify == 'wrong':
            refs[0]['name'] = 'untrusted.png'
        else:
            refs.append(dict(ref))
        with pytest.raises(ValueError):
            records.normalize(bad)
    with b.begin() as db:
        assert not records.apply_change(db, 'alice', None, record, upload_store=Store(False))
        assert db.get(Document, 'doc') is None
        assert records.apply_change(db, 'alice', None, record, upload_store=Store())
        assert records.current(db, 'alice', record, upload_store=Store()) == 'same'
        assert db.get(DocumentVersion, 'doc-v1').content == f'![old](/api/upload/{identifier})'


def test_document_attachment_parser_keeps_old_plain_text_and_blocks_unsupported(devices):
    a, _ = devices
    with a.begin() as db:
        document(db)
    with a() as db:
        record = exported(db)
    plain = deepcopy(record)
    plain['values']['current_content'] = 'hash ' + 'a' * 32 + ' and 25%'
    assert records.normalize(plain) == records.normalize(plain)
    for value in (
        '![x](/api/upload/bad)',
        '![x](data:image/png;base64,AAAA)',
        '![x](/api/gallery/picture)',
        'odysseus://attachment/' + 'a' * 32 + '.png',
        '<!-- pdf_source upload_id="bad" -->',
    ):
        bad = deepcopy(record)
        bad['values']['current_content'] = value
        with pytest.raises(ValueError):
            records.normalize(bad)
    for marker in ('<!-- pdf_source upload_id="{id}" -->', '<!-- pdf_form_source upload_id="{id}" fields="4" -->'):
        ident = 'c' * 32 + '.pdf'
        item = deepcopy(record)
        item['values']['current_content'] = marker.format(id=ident)
        item['values']['attachment_refs'] = [
            {
                'type': 'attachment_ref',
                'attachment_id': ident,
                'name': ident,
                'mime': 'application/pdf',
                'size': 5,
                'checksum_sha256': 'a' * 64,
            }
        ]
        assert records.normalize(item) == item


def test_proposals_roundtrip_update_preserves_local_recovery_and_attachment(devices):
    a, b = devices
    identifier = 'a' * 32 + '.png'
    ref = {
        'type': 'attachment_ref',
        'attachment_id': identifier,
        'name': identifier,
        'mime': 'image/png',
        'size': 7,
        'checksum_sha256': 'b' * 64,
    }
    stamp = datetime(2026, 11, 23, 9, 30, 15, 123456)

    class Store:
        def document_reference(self, owner, ident):
            return dict(ref) if owner in ('alice', 'bob') and ident == identifier else None

        def available(self, owner, candidate):
            return owner in ('alice', 'bob') and candidate == ref

    options = {'upload_store': Store()}
    with a.begin() as db:
        document(db)
        db.flush()
        db.get(DocumentVersion, 'doc-v1').content = f'![old](/api/upload/{identifier})'
        db.add(
            DocumentProposal(
                id='proposal',
                document_id='doc',
                owner='alice',
                revision='a' * 64,
                start=0,
                end=3,
                original='new',
                replacement=f'![new](/api/upload/{identifier})',
                state='pending',
                created_at=stamp,
            )
        )
    with a() as db:
        assert records.export_with_blocked(db, 'alice', limit=20)[1] == ['doc']
        result, blocked = records.export_with_blocked(db, 'alice', limit=20, **options)
        assert not blocked
        original = result[0]
        assert original['values']['attachment_refs'] == [ref]
        assert original['values']['proposals'] == [
            {
                'id': 'proposal',
                'revision': 'a' * 64,
                'start': 0,
                'end': 3,
                'original': 'new',
                'replacement': f'![new](/api/upload/{identifier})',
                'state': 'pending',
                'applied_revision': None,
                'created_at': stamp.isoformat(),
            }
        ]
    with b.begin() as db:
        assert records.apply_change(db, 'bob', None, original, **options)
        db.flush()
        row = db.get(DocumentProposal, 'proposal')
        assert (row.owner, row.document_id, row.state, row.replacement) == (
            'bob',
            'doc',
            'pending',
            f'![new](/api/upload/{identifier})',
        )
        assert records.current(db, 'bob', original, **options) == 'same'
        db.add(
            DocumentEditorRecovery(
                owner='bob',
                document_id='doc',
                editor_id='local',
                revision='b' * 64,
                sequence=7,
                content='unsaved local text',
                updated_at=stamp,
            )
        )
    changed = deepcopy(original)
    changed['values']['title'] = 'Changed'
    changed['values']['proposals'][0].update(state='accepted', applied_revision='c' * 64, original='', replacement='')
    with b.begin() as db:
        assert records.apply_change(db, 'bob', original, changed, **options)
        db.flush()
        row = db.get(DocumentProposal, 'proposal')
        assert (row.state, row.applied_revision, row.owner, row.document_id) == ('accepted', 'c' * 64, 'bob', 'doc')
        recovery = db.get(DocumentEditorRecovery, ('bob', 'doc', 'local'))
        assert (recovery.revision, recovery.sequence, recovery.content, recovery.updated_at) == (
            'b' * 64,
            7,
            'unsaved local text',
            stamp,
        )
        assert records.current(db, 'bob', changed, **options) == 'same'
        assert not records.apply_change(db, 'bob', changed, original, **options)
        assert records.current(db, 'bob', changed, **options) == 'same'


@pytest.mark.parametrize(('other_document', 'other_owner'), [('other', 'alice'), ('other', 'bob'), ('doc', 'bob')])
def test_proposal_id_collision_rejects_before_any_change(devices, other_document, other_owner):
    a, b = devices
    with a.begin() as db:
        document(db)
    with a() as db:
        original = exported(db)
    with b.begin() as db:
        assert records.apply_change(db, 'alice', None, original)
        if other_document != 'doc':
            document(db, other_document, owner=other_owner)
        db.flush()
        db.add(
            DocumentProposal(
                id='collision',
                document_id=other_document,
                owner=other_owner,
                revision='a' * 64,
                start=0,
                end=3,
                original='new',
                replacement='untouched',
                state='pending',
            )
        )
    changed = deepcopy(original)
    changed['values']['title'] = 'Must not be written'
    changed['values']['proposals'] = [
        {
            'id': 'collision',
            'revision': 'b' * 64,
            'start': 0,
            'end': 3,
            'original': 'new',
            'replacement': 'incoming',
            'state': 'pending',
            'applied_revision': None,
            'created_at': '2026-11-23T09:30:15.123456',
        }
    ]
    with b.begin() as db:
        assert not records.apply_change(db, 'alice', original, changed)
        db.flush()
        assert db.get(Document, 'doc').title == original['values']['title']
        row = db.get(DocumentProposal, 'collision')
        assert (row.document_id, row.owner, row.replacement) == (other_document, other_owner, 'untouched')
        if other_document != 'doc':
            assert records.current(db, 'alice', original) == 'same'


def test_proposal_fields_are_optional_and_empty_lists_are_omitted(devices):
    a, _ = devices
    with a.begin() as db:
        document(db)
    with a() as db:
        record = exported(db)
    empty = deepcopy(record)
    empty['values']['proposals'] = []
    assert records.normalize(empty) == record
    assert records.normalize(record) == record
    with a.begin() as db:
        assert records.current(db, 'alice', record) == 'same'


def test_proposal_reference_cannot_export_another_owned_upload(devices):
    a, _ = devices
    upload_id = 'a' * 32 + '.png'

    class Store:
        def document_reference(self, owner, ident):
            pytest.fail('An ID from the suggestion alone may not request a file')

    with a.begin() as db:
        document(db)
        db.flush()
        db.add(
            DocumentProposal(
                id='proposal',
                document_id='doc',
                owner='alice',
                revision='a' * 64,
                start=0,
                end=3,
                original='new',
                replacement=f'![x](/api/upload/{upload_id})',
            )
        )
    with a() as db:
        assert records.export_with_blocked(db, 'alice', limit=20, upload_store=Store()) == ([], ['doc'])


@pytest.mark.parametrize('collision', [False, True])
def test_reviewed_change_copies_saved_branch_atomically_and_keeps_editor_recovery(devices, monkeypatch, collision):
    a, _ = devices
    stamp = datetime(2026, 11, 23, 9, 30, 15, 123456)
    with a.begin() as db:
        document(db)
        document(db, 'other', owner='bob')
        db.flush()
        for state in ('pending', 'accepted', 'discarded'):
            db.add(
                DocumentProposal(
                    id='proposal-' + state,
                    document_id='doc',
                    owner='alice',
                    revision='a' * 64,
                    start=0,
                    end=3,
                    original='new' if state == 'pending' else '',
                    replacement='local' if state == 'pending' else '',
                    state=state,
                    applied_revision='b' * 64 if state == 'accepted' else None,
                    created_at=stamp,
                )
            )
        db.add(
            DocumentEditorRecovery(
                owner='alice',
                document_id='doc',
                editor_id='local',
                revision='c' * 64,
                sequence=7,
                content='unsaved local text',
                updated_at=stamp,
            )
        )
    with a() as db:
        original = records.export_with_blocked(db, 'alice', limit=20)[0][0]
    incoming = deepcopy(original)
    incoming['values']['title'] = 'Incoming'
    incoming['values']['current_content'] = 'peer text'
    incoming['values']['version_count'] = 1
    incoming['values']['versions'] = [
        dict(original['values']['versions'][0], id='other-v1' if collision else 'peer-v1', content='peer text')
    ]
    incoming['values'].pop('proposals')

    calls = []
    apply_change = records.apply_change

    def tracked_apply(*args, **kwargs):
        result = apply_change(*args, **kwargs)
        calls.append(result)
        return result

    monkeypatch.setattr(records, 'apply_change', tracked_apply)
    with a.begin() as db:
        assert records.apply_reviewed_change(db, 'alice', original, incoming) is not collision
        db.flush()
        assert calls == [True, not collision]
        recovery = db.get(DocumentEditorRecovery, ('alice', 'doc', 'local'))
        assert (recovery.revision, recovery.sequence, recovery.content, recovery.updated_at) == (
            'c' * 64,
            7,
            'unsaved local text',
            stamp,
        )
        assert db.get(DocumentVersion, 'other-v1').document_id == 'other'
        exported_records, blocked = records.export_with_blocked(db, 'alice', limit=20)
        assert not blocked
        if collision:
            assert exported_records == [original]
            assert records.current(db, 'alice', original) == 'same'
        else:
            assert records.current(db, 'alice', incoming) == 'same'
            assert len(exported_records) == 2
            copied = next(row for row in exported_records if row['id'] != 'doc')
            assert copied['values']['title'] == original['values']['title'] + ' (lokale Fassung)'
            for key in original['values'].keys() - {'title', 'versions', 'proposals'}:
                assert copied['values'][key] == original['values'][key]
            for field in ('versions', 'proposals'):
                before = [{k: v for k, v in row.items() if k != 'id'} for row in original['values'][field]]
                after = [{k: v for k, v in row.items() if k != 'id'} for row in copied['values'][field]]
                assert sorted(after, key=str) == sorted(before, key=str)
                assert {row['id'] for row in copied['values'][field]}.isdisjoint(
                    {row['id'] for row in original['values'][field]}
                )
            assert db.query(DocumentEditorRecovery).filter_by(document_id=copied['id']).count() == 0
