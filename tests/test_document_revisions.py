import asyncio

import pytest
from fastapi import HTTPException

from test_assistant_credentials import database, request
from myai.base.database import Document, DocumentVersion
from myai import assistant
from myai.api import document_routes
from myai.api.document_helpers import (
    DocumentPatch,
    DocumentUpdate,
    DocumentRestore,
    apply_document_revision,
    document_revision,
)


@pytest.fixture
def docs(monkeypatch, database):
    Document.__table__.create(database)
    DocumentVersion.__table__.create(database)
    monkeypatch.setattr(document_routes, 'SessionLocal', assistant.SessionLocal)
    db = assistant.SessionLocal()
    db.add(Document(id='d', owner='alice', title='Synthetic', current_content='original', version_count=1))
    db.add(DocumentVersion(id='v1', document_id='d', version_number=1, content='original', source='user'))
    db.commit()
    db.close()
    router = document_routes.setup_document_routes(None)
    return {route.name: route.endpoint for route in router.routes}


def call(fn, *args, **kwargs):
    return asyncio.run(fn(*args, **kwargs))


def test_guarded_save_restore_and_owner_history(docs):
    db = assistant.SessionLocal()
    rev = document_revision(db.get(Document, 'd'))
    db.close()
    saved = call(docs['update_document'], request('alice'), 'd', DocumentUpdate(content='new', expected_revision=rev))
    assert saved['revision'] != rev
    with pytest.raises(HTTPException) as exc:
        call(docs['update_document'], request('alice'), 'd', DocumentUpdate(content='stale', expected_revision=rev))
    assert exc.value.status_code == 409
    with pytest.raises(HTTPException) as exc:
        call(docs['restore_version'], request('alice'), 'd', 1, DocumentRestore(expected_revision=rev))
    assert exc.value.status_code == 409
    restored = call(
        docs['restore_version'], request('alice'), 'd', 1, DocumentRestore(expected_revision=saved['revision'])
    )
    assert restored['current_content'] == 'original'
    rows = call(docs['list_versions'], request('alice'), 'd', metadata_only=True, limit=2, offset=0)
    assert len(rows) == 2 and all('content' not in row for row in rows)
    with pytest.raises(HTTPException) as exc:
        call(docs['list_versions'], request('bob'), 'd', metadata_only=True, limit=2, offset=0)
    assert exc.value.status_code == 404


def test_conditional_write_rejects_stale_loaded_snapshot_and_preserves_history(docs):
    first = assistant.SessionLocal()
    second = assistant.SessionLocal()
    old = first.get(Document, 'd')
    rev = document_revision(old)
    fresh = second.get(Document, 'd')
    apply_document_revision(second, fresh, 'other change', rev)
    second.commit()
    with pytest.raises(HTTPException) as exc:
        apply_document_revision(first, old, 'stale change', rev)
    assert exc.value.status_code == 409
    first.rollback()
    first.close()
    second.close()
    db = assistant.SessionLocal()
    assert db.get(Document, 'd').current_content == 'other change'
    versions = db.query(DocumentVersion).order_by(DocumentVersion.version_number).all()
    assert [(v.content, v.source) for v in versions] == [('original', 'user'), ('other change', 'ai')]
    db.close()


def test_revision_changes_when_text_returns_and_initial_version_survives(docs):
    db = assistant.SessionLocal()
    original_revision = document_revision(db.get(Document, 'd'))
    db.close()
    first = call(
        docs['update_document'],
        request('alice'),
        'd',
        DocumentUpdate(content='changed', expected_revision=original_revision),
    )
    returned = call(
        docs['update_document'],
        request('alice'),
        'd',
        DocumentUpdate(content='original', expected_revision=first['revision']),
    )
    assert returned['revision'] not in (original_revision, first['revision'])
    rows = call(docs['list_versions'], request('alice'), 'd', metadata_only=False, limit=10, offset=0)
    assert len(rows) == 2 and rows[-1]['content'] == 'original'
    with pytest.raises(HTTPException) as exc:
        call(
            docs['update_document'],
            request('alice'),
            'd',
            DocumentUpdate(content='stale', expected_revision=original_revision),
        )
    assert exc.value.status_code == 409


def test_guarded_metadata_write_and_restore_keep_a_durable_checkpoint(docs):
    original = call(docs['get_document'], request('alice'), 'd')
    patch = call(
        docs['patch_document'],
        request('alice'),
        'd',
        DocumentPatch(title='Neuer Titel', expected_revision=original['revision']),
    )
    assert patch['title'] == 'Neuer Titel' and patch['revision'] != original['revision']
    with pytest.raises(HTTPException) as exc:
        call(
            docs['patch_document'],
            request('alice'),
            'd',
            DocumentPatch(title='Alter Tab', expected_revision=original['revision']),
        )
    assert exc.value.status_code == 409
    saved = call(
        docs['update_document'],
        request('alice'),
        'd',
        DocumentUpdate(content='bearbeitet', expected_revision=patch['revision']),
    )
    restored = call(
        docs['restore_version'], request('alice'), 'd', 1, DocumentRestore(expected_revision=saved['revision'])
    )
    call(
        docs['update_document'],
        request('alice'),
        'd',
        DocumentUpdate(content='zweite Bearbeitung', expected_revision=restored['revision']),
    )
    checkpoint = call(docs['get_version'], request('alice'), 'd', restored['version_count'])
    assert checkpoint['content'] == 'original'


def test_putting_a_figure_into_a_document_is_one_version_and_undo_brings_back_exactly_that_one(docs):
    """Paket 15 Weg C: „In ein Dokument einfügen“ speichert das Ende als eigene Fassung (auch gleich nach Tippen, ohne mit
    ihm zu verschmelzen); „Rückgängig“ holt die Fassung davor zurück, solange das Dokument noch die eingefügte zeigt."""
    db = assistant.SessionLocal()
    rev = document_revision(db.get(Document, 'd'))
    db.close()
    typed = call(
        docs['update_document'],
        request('alice'),
        'd',
        DocumentUpdate(content='original getippt', expected_revision=rev),
    )
    inserted_text = 'original getippt\n\n[Quelle: Umsatz · kasse.csv · Stand 8.1.2026](#ansicht-p1-c6ed70f6)\n'
    inserted = call(
        docs['update_document'],
        request('alice'),
        'd',
        DocumentUpdate(
            content=inserted_text,
            force_version=True,
            summary='Aus einer Auswertung eingefügt',
            expected_revision=typed['revision'],
        ),
    )
    assert inserted['version_count'] == typed['version_count'] + 1, 'its own version, not merged into the typing'
    before = typed['version_count']
    # Someone else saved meanwhile: the undo does not overwrite it.
    other = call(
        docs['update_document'],
        request('alice'),
        'd',
        DocumentUpdate(content='anderes', expected_revision=inserted['revision']),
    )
    with pytest.raises(HTTPException) as exc:
        call(
            docs['restore_version'],
            request('alice'),
            'd',
            before,
            DocumentRestore(expected_revision=inserted['revision']),
        )
    assert exc.value.status_code == 409
    assert call(docs['get_document'], request('alice'), 'd')['current_content'] == 'anderes' and other['revision']
    # While it still shows the inserted text, the undo brings back exactly the version before.
    again = call(
        docs['update_document'],
        request('alice'),
        'd',
        DocumentUpdate(content=inserted_text, force_version=True, expected_revision=other['revision']),
    )
    back = call(
        docs['restore_version'], request('alice'), 'd', before, DocumentRestore(expected_revision=again['revision'])
    )
    assert back['current_content'] == 'original getippt'
