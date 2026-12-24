import json
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
from myai.base.database import Base, Document, Project, Session
from myai.base.atomic_io import atomic_write_bytes, atomic_write_json, read_json_bytes
from myai import context_sources as sources
from myai.app import brain_json
from myai.engine.markitdown_runtime import extract_chat_office
from myai.engine.upload_handler import UploadHandler


@pytest.fixture
def setup_sources(tmp_path, monkeypatch):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(sources, 'SessionLocal', factory)
    db = factory()
    db.add_all(
        [
            Project(id='pa', owner='alice', name='Alice Projekt', instructions='Projektregel', context='Projektdaten'),
            Project(id='pb', owner='bob', name='Bob Projekt', instructions='fremd', context='privat'),
            Session(id='sa', owner='alice', folder='Alice Projekt', name='A', endpoint_url='', model=''),
            Session(id='sb', owner='bob', folder='Bob Projekt', name='B', endpoint_url='', model=''),
            Document(id='da', owner='alice', title='Eigenes Dokument', current_content='Dokumenttext'),
            Document(id='db', owner='bob', title='Fremd', current_content='Geheim'),
        ]
    )
    db.commit()
    db.close()
    handler = UploadHandler(str(tmp_path), str(tmp_path / 'uploads'))
    return handler


def add_upload(handler, uid, owner, name, mime, data):
    path = Path(handler.upload_dir) / uid
    atomic_write_bytes(path, data)
    index_path = Path(handler.upload_dir) / 'uploads.json'
    index = json.loads(read_json_bytes(index_path)) if index_path.exists() else {}
    index[owner + ':' + uid] = {
        'id': uid,
        'owner': owner,
        'path': str(path),
        'name': name,
        'mime': mime,
        'size': len(data),
    }
    atomic_write_json(index_path, index)


def test_project_document_ownership_and_session(setup_sources):
    result = sources.resolve_sources('alice', {'project': True, 'document_id': 'da'}, 'sa', [])
    assert result['project_name'] == 'Alice Projekt'
    assert [r['id'] for r in result['receipt']] == ['pa', 'da']
    assert 'Projektdaten' in str(result['messages']) and 'Dokumenttext' in str(result['messages'])
    for selection, session in [({'project_id': 'pb'}, 'sa'), ({'document_id': 'db'}, 'sa'), ({'project': True}, 'sb')]:
        with pytest.raises(HTTPException) as error:
            sources.resolve_sources('alice', selection, session, [])
        assert error.value.status_code == 404
    for selection in ({'project_id': 'pa'}, {'document_id': 'da'}):
        with pytest.raises(HTTPException):
            sources.resolve_sources('bob', selection, 'sb', [])
    with pytest.raises(HTTPException):
        sources.resolve_sources('alice', {'background': 'unguarded'}, 'sa', [])


def test_document_selection_checks_live_privilege(setup_sources):
    allowed = {'value': True}
    check = lambda: allowed['value']
    result = sources.resolve_sources('alice', {'document_id': 'da'}, 'sa', [], document_access_check=check)
    assert 'Dokumenttext' in str(result['messages'])
    allowed['value'] = False
    with pytest.raises(HTTPException) as denied:
        sources.resolve_sources('alice', {'document_id': 'da'}, 'sa', [], document_access_check=check)
    assert denied.value.status_code == 403
    # A revoked document privilege must not stop unrelated project context.
    assert (
        sources.resolve_sources('alice', {'project_id': 'pa'}, 'sa', [], document_access_check=check)['project_name']
        == 'Alice Projekt'
    )


def test_document_context_distinguishes_visible_text_and_binds_full_revision(setup_sources):
    from myai.api.document_helpers import document_revision

    db = sources.SessionLocal()
    doc = db.get(Document, 'da')
    doc.current_content = 'X' * sources.MAX_INLINE_ATTACHMENT_CHARS + 'Erster Schluss'
    db.commit()
    doc = db.get(Document, 'da')
    revision = document_revision(doc)
    first = sources.resolve_sources('alice', {'document_id': 'da'}, 'sa', [])
    [message] = first['messages']
    assert message['metadata']['trusted'] is False
    assert f'"revision": "{revision}"' in message['content']
    assert f'"next_offset": {sources.MAX_INLINE_ATTACHMENT_CHARS}' in message['content']
    assert '"document_id": "da"' in message['content']
    assert 'Erster Schluss' not in message['content']
    doc.current_content = 'X' * sources.MAX_INLINE_ATTACHMENT_CHARS + 'Neuer Schluss'
    db.commit()
    second = sources.resolve_sources('alice', {'document_id': 'da'}, 'sa', [])
    assert second['messages'] != first['messages']
    assert second['receipt'] == first['receipt']
    doc.archived = True
    db.commit()
    db.close()
    with pytest.raises(HTTPException) as gone:
        sources.resolve_sources('alice', {'document_id': 'da'}, 'sa', [])
    assert gone.value.status_code == 404


@pytest.mark.parametrize('protected', [False, True], ids=['ordinary', 'protected'])
def test_upload_text_pdf_image_and_owner(setup_sources, monkeypatch, protected):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    import io

    handler = setup_sources
    if protected:
        monkeypatch.setattr(brain_json, '_directory', None)
        monkeypatch.setattr(brain_json, '_codec', None)
        brain_json.configure(Path(handler.upload_dir).parent, b'x' * 32)
    text_id, pdf_id, image_id, foreign_id = [
        c * 32 + ext for c, ext in [('a', '.txt'), ('b', '.pdf'), ('c', '.png'), ('d', '.txt')]
    ]
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
    font = DictionaryObject(
        {
            NameObject('/Type'): NameObject('/Font'),
            NameObject('/Subtype'): NameObject('/Type1'),
            NameObject('/BaseFont'): NameObject('/Helvetica'),
        }
    )
    page[NameObject('/Resources')] = DictionaryObject(
        {NameObject('/Font'): DictionaryObject({NameObject('/F1'): writer._add_object(font)})}
    )
    stream = DecodedStreamObject()
    stream.set_data(b'BT /F1 12 Tf 20 100 Td (PDF Testtext) Tj ET')
    page[NameObject('/Contents')] = writer._add_object(stream)
    out = io.BytesIO()
    writer.write(out)
    add_upload(handler, text_id, 'alice', 'a.txt', 'text/plain', b'Textinhalt')
    add_upload(handler, pdf_id, 'alice', 'b.pdf', 'application/pdf', out.getvalue())
    add_upload(handler, image_id, 'alice', 'c.png', 'image/png', b'png-synthetic')
    add_upload(handler, foreign_id, 'bob', 'd.txt', 'text/plain', b'private')
    result = sources.resolve_sources('alice', {}, 'sa', [text_id, pdf_id, image_id], upload_handler=handler)
    assert 'Textinhalt' in str(result['messages']) and 'PDF Testtext' in str(result['messages'])
    assert result['content_blocks'][0]['image_url']['url'].startswith('data:image/png;base64,')
    assert len(result['attachments']) == 3 and 'base64' not in str(result['attachments'])
    with pytest.raises(HTTPException):
        sources.resolve_sources('bob', {}, 'sb', [text_id], upload_handler=handler)
    for bad in [foreign_id, '../uploads/' + text_id, 'https://example.org/file']:
        with pytest.raises(HTTPException):
            sources.resolve_sources('alice', {}, 'sa', [bad], upload_handler=handler)


def test_explicit_project_instructions_and_truncation(setup_sources):
    db = sources.SessionLocal()
    project = db.query(Project).filter_by(id='pa').one()
    project.instructions = 'Vom Nutzer gewählt'
    project.context = 'H' * (sources.MAX_INLINE_ATTACHMENT_CHARS + 1)
    document = db.query(Document).filter_by(id='da').one()
    document.current_content = 'D' * (sources.MAX_INLINE_ATTACHMENT_CHARS + 1)
    db.commit()
    db.close()
    result = sources.resolve_sources('alice', {'project_id': 'pa', 'document_id': 'da'}, 'sa', [])
    assert result['messages'][0]['role'] == 'system'
    assert 'Vom Nutzer gewählt' in result['messages'][0]['content']
    assert result['messages'][1].get('metadata', {}).get('trusted') is False
    assert all(item['truncated'] for item in result['receipt'])
    handler = setup_sources
    uid = 'e' * 32 + '.txt'
    add_upload(handler, uid, 'alice', 'lang.txt', 'text/plain', b'x' * 40000)
    result = sources.resolve_sources('alice', {}, 'sa', [uid], upload_handler=handler)
    assert result['receipt'][0]['truncated'] is True


def office_archive(entries):
    from io import BytesIO
    from zipfile import ZipFile, ZIP_DEFLATED

    output = BytesIO()
    with ZipFile(output, 'w', ZIP_DEFLATED) as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return output.getvalue()


def xlsx_sheet(row):
    xml = (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{row}</sheetData></worksheet>'
    )
    return office_archive([('xl/worksheets/sheet1.xml', xml)])


@pytest.mark.parametrize(
    'row,expected',
    [
        ('<row><c r="A1"><v>left</v></c><c r="C1"><v>right</v></c></row>', 'left\t\tright\n'),
        ('<row><c r="A1"><v>0</v></c><c r="B1"><v>0.0</v></c></row>', '0\t0.0\n'),
        ('<row><c r="B2"/><c><v>0</v></c></row>', '\t\t0\n'),
        ('<row><c r="Z1"><v>z</v></c><c r="AA1"><v>aa</v></c></row>', '\t' * 25 + 'z\taa\n'),
        ('<row><c><v>first</v></c><c><v>second</v></c></row>', 'first\tsecond\n'),
    ],
)
def test_xlsx_cells_follow_column_addresses(row, expected):
    assert extract_chat_office(xlsx_sheet(row), '.xlsx', 100) == (expected, False)


@pytest.mark.parametrize(
    'cells',
    [
        '<c r="A1"><v>a</v></c><c r="A1"><v>b</v></c>',
        '<c r="B1"><v>b</v></c><c r="A1"><v>a</v></c>',
        '<c r="A2"><v>wrong row</v></c>',
        '<c r="XFD1"/><c><v>overflow</v></c>',
        '<c r="A0"><v>a</v></c>',
        '<c r="XFE1"><v>too far</v></c>',
        '<c r="not-a-cell"><v>bad</v></c>',
    ],
)
def test_xlsx_rejects_invalid_or_unbounded_cell_addresses(cells):
    with pytest.raises(ValueError):
        extract_chat_office(xlsx_sheet(f'<row r="1">{cells}</row>'), '.xlsx', 20000)


def test_xlsx_address_gaps_stay_within_preview_budget():
    data = xlsx_sheet('<row><c r="XFD1"><v>end</v></c></row>')
    assert extract_chat_office(data, '.xlsx', 3) == ('\t\t\t', True)


@pytest.mark.parametrize('protected', [False, True])
@pytest.mark.parametrize(
    'extension,entries,expected',
    [
        (
            '.docx',
            [
                (
                    'word/document.xml',
                    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Word Inhalt</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Tabelle</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>',
                )
            ],
            'Word Inhalt\nTabelle',
        ),
        (
            '.pptx',
            [
                (
                    'ppt/slides/slide2.xml',
                    '<p:sld xmlns:p="p" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:p><a:r><a:t>Folie zwei</a:t></a:r></a:p></p:sld>',
                ),
                (
                    'ppt/slides/slide1.xml',
                    '<p:sld xmlns:p="p" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:p><a:r><a:t>Folie eins</a:t></a:r></a:p></p:sld>',
                ),
            ],
            'Folie eins\nFolie zwei',
        ),
        (
            '.xlsx',
            [
                (
                    'xl/sharedStrings.xml',
                    '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>Produkt</t></si></sst>',
                ),
                (
                    'xl/worksheets/sheet1.xml',
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row><c t="s"><v>0</v></c><c><v>42</v></c><c t="inlineStr"><is><t>Text</t></is></c></row></sheetData></worksheet>',
                ),
            ],
            'Produkt\t42\tText',
        ),
    ],
)
def test_modern_office_uploads(setup_sources, monkeypatch, protected, extension, entries, expected):
    handler = setup_sources
    if protected:
        monkeypatch.setattr(brain_json, '_directory', None)
        monkeypatch.setattr(brain_json, '_codec', None)
        brain_json.configure(Path(handler.upload_dir).parent, b'x' * 32)
    uid = 'f' * 32 + extension
    add_upload(handler, uid, 'alice', 'test' + extension, 'application/octet-stream', office_archive(entries))
    result = sources.resolve_sources('alice', {}, 'sa', [uid], upload_handler=handler)
    assert expected in result['messages'][0]['content']
    assert result['messages'][0].get('metadata', {}).get('trusted') is False
    assert result['receipt'][0]['truncated'] is False
    with pytest.raises(HTTPException) as denied:
        sources.resolve_sources('bob', {}, 'sb', [uid], upload_handler=handler)
    assert denied.value.status_code == 404


def test_office_limits_and_invalid_input(setup_sources):
    handler = setup_sources
    uid = 'a' * 32 + '.docx'
    prefix = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:t>'
    suffix = '</w:t></w:p></w:document>'
    add_upload(
        handler,
        uid,
        'alice',
        'test.docx',
        'application/octet-stream',
        office_archive([('word/document.xml', prefix + 'x' * 25000 + suffix)]),
    )
    result = sources.resolve_sources('alice', {}, 'sa', [uid], upload_handler=handler)
    assert result['receipt'][0]['truncated'] is True
    for xml in ['<!DOCTYPE x [<!ENTITY a "boom">]><x>&a;</x>', prefix + 'x' * (8 * 1024 * 1024) + suffix]:
        add_upload(
            handler, uid, 'alice', 'test.docx', 'application/octet-stream', office_archive([('word/document.xml', xml)])
        )
        with pytest.raises(HTTPException) as invalid:
            sources.resolve_sources('alice', {}, 'sa', [uid], upload_handler=handler)
        assert invalid.value.status_code == 400
    add_upload(handler, uid, 'alice', 'test.docx', 'application/octet-stream', b'broken')
    with pytest.raises(HTTPException):
        sources.resolve_sources('alice', {}, 'sa', [uid], upload_handler=handler)


def test_advertised_text_extension_with_generic_mime(setup_sources):
    handler = setup_sources
    uid = 'a' * 32 + '.yaml'
    add_upload(handler, uid, 'alice', 'config.yaml', 'application/octet-stream', b'key: value')
    result = sources.resolve_sources('alice', {}, 'sa', [uid], upload_handler=handler)
    assert 'key: value' in result['messages'][0]['content']


@pytest.mark.parametrize(
    'extension,body,expected',
    [
        ('.odt', '<text:p>Text im Dokument</text:p>', 'Text im Dokument'),
        ('.odp', '<text:p>Text auf Folie</text:p>', 'Text auf Folie'),
        (
            '.ods',
            '<table:table-row><table:table-cell office:value="42"/><table:table-cell><text:p>Produkt</text:p></table:table-cell></table:table-row>',
            '42\tProdukt',
        ),
    ],
)
def test_opendocument_uploads(setup_sources, extension, body, expected):
    xml = (
        '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0">' + body + '</office:document-content>'
    )
    uid = 'b' * 32 + extension
    add_upload(
        setup_sources,
        uid,
        'alice',
        'test' + extension,
        'application/octet-stream',
        office_archive([('content.xml', xml)]),
    )
    result = sources.resolve_sources('alice', {}, 'sa', [uid], upload_handler=setup_sources)
    assert expected in result['messages'][0]['content']


def test_myai_chat_upload_rejects_unsupported_before_save_but_general_upload_unchanged(setup_sources, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from myai.api import upload_routes
    import mimetypes

    handler = setup_sources
    monkeypatch.setattr(
        handler, 'detect_content_type', lambda file, name: mimetypes.guess_type(name)[0] or 'application/octet-stream'
    )
    monkeypatch.setattr(upload_routes, 'effective_user', lambda request: 'alice')
    monkeypatch.setattr(handler, 'is_image_file', lambda *args: False)
    calls = []

    def save(upload, client_ip, owner=None):
        calls.append(upload.filename)
        return {
            'id': 'c' * 32 + '.xls',
            'name': upload.filename,
            'mime': 'application/vnd.ms-excel',
            'size': 4,
            'hash': 'x',
            'uploaded_at': 'today',
        }

    monkeypatch.setattr(handler, 'save_upload', save)
    app = FastAPI()
    app.include_router(upload_routes.setup_upload_routes(handler))
    client = TestClient(app)
    files = [('files', ('old.xls', b'data', 'application/vnd.ms-excel'))]
    rejected = client.post('/api/upload', data={'chat_context': 'myai'}, files=files)
    assert rejected.status_code == 400 and '.XLS' in rejected.json()['detail']
    assert not calls
    accepted = client.post('/api/upload', files=files)
    assert accepted.status_code == 200 and calls == ['old.xls']
    bad_office = client.post(
        '/api/upload',
        data={'chat_context': 'myai'},
        files=[('files', ('bad.docx', b'broken', 'application/octet-stream'))],
    )
    assert bad_office.status_code == 400 and calls == ['old.xls']
    bad_csv = client.post(
        '/api/upload',
        data={'chat_context': 'myai'},
        files=[('files', ('bad.csv', b'Tee;3\x00', 'text/csv'))],
    )
    assert bad_csv.status_code == 400 and calls == ['old.xls']


def test_project_sources_follow_membership_and_can_be_removed(setup_sources, monkeypatch):
    from hashlib import sha256
    from types import SimpleNamespace
    from myai.base.database import ChatMessage
    from myai.app import device_project_records
    from myai.app.device_attachment_refs import record_attachment_refs
    from myai.api import project_routes, upload_routes

    handler = setup_sources
    factory = sources.SessionLocal
    monkeypatch.setattr(project_routes, 'SessionLocal', factory)
    monkeypatch.setattr(upload_routes, 'SessionLocal', factory)
    monkeypatch.setattr(project_routes, 'require_privilege', lambda request, *_, **__: request.owner)
    request = SimpleNamespace(owner='alice', app=SimpleNamespace(state=SimpleNamespace(upload_handler=handler)))
    with factory.begin() as db:
        db.add_all(
            [
                Session(
                    id='same-project', owner='alice', folder='Alice Projekt', name='Second', endpoint_url='', model=''
                ),
                Session(id='outside', owner='alice', folder=None, name='Outside', endpoint_url='', model=''),
            ]
        )
        db.flush()
        db.add_all(
            [
                ChatMessage(
                    id='user-decision', session_id='sa', role='user', content='Nordlichtfarbe für den Entwurf: Türkis.'
                ),
                ChatMessage(
                    id='report',
                    session_id='sa',
                    role='assistant',
                    content='Recherche: Zedernkampagne startet im September.',
                ),
                ChatMessage(id='outside-answer', session_id='outside', role='assistant', content='Andere Daten.'),
            ]
        )
    upload_id = 'e' * 32 + '.txt'
    data = ('Allgemeine Einleitung. ' * 180 + 'Nordlichtbudget beträgt 12.340 Euro.').encode()
    add_upload(handler, upload_id, 'alice', 'Briefing.txt', 'text/plain', data)
    index_path = Path(handler.upload_dir) / 'uploads.json'
    index = json.loads(index_path.read_text())
    old_key, item = next((key, row) for key, row in index.items() if row['id'] == upload_id)
    del index[old_key]
    item.update(hash=sha256(data).hexdigest(), last_accessed='2026-11-26T19:00:00')
    index[f'alice:{item["hash"]}'] = item
    atomic_write_json(index_path, index)

    def add(kind, reference, project='pa'):
        return project_routes.create_source(
            project, project_routes.ProjectSourceWrite(kind=kind, reference=reference), request
        )

    file = add('file', upload_id)
    assert add('file', upload_id)['id'] == file['id']
    assert file['href'] == '/api/upload/' + upload_id
    linked = add('document', 'da')
    report = add('answer', 'report')
    assert 'Zedernkampagne' in project_routes.preview_source('pa', report['id'], request)['content']
    for kind, reference, project in [
        ('document', 'db', 'pa'),
        ('answer', 'outside-answer', 'pa'),
        ('file', upload_id, 'pb'),
    ]:
        with pytest.raises(HTTPException) as invalid:
            add(kind, reference, project)
        assert invalid.value.status_code == 404

    def resolved(session_id, selection, question='Wie hoch ist das Nordlichtbudget?', **kwargs):
        out = sources.resolve_sources('alice', selection, session_id, [], question=question, **kwargs)
        return str(out['messages']), out['receipt']

    # O1 Paket 2: a short source goes along whole with every answer, until the person says „Nur bei Bedarf
    # nachsehen“; a long one only when the question fits.
    assert 'Zedernkampagne' in resolved('sa', {'project_id': 'pa'})[0]
    assert {row['id']: (row['always'], row['short']) for row in project_routes.list_sources('pa', request)} == {
        file['id']: (False, False),
        linked['id']: (True, True),
        report['id']: (True, True),
    }
    project_routes.set_source_mode('pa', report['id'], project_routes.SourceMode(always=False), request)
    with pytest.raises(HTTPException) as too_long:
        project_routes.set_source_mode('pa', file['id'], project_routes.SourceMode(always=True), request)
    assert too_long.value.status_code == 409
    for session in ('sa', 'same-project'):
        context, receipt = resolved(session, {'project_id': 'pa'})
        assert '12.340 Euro' in context
        assert 'Zedernkampagne' not in context
        assert any(item['type'] == 'project_source' and item['name'] == 'Briefing.txt' for item in receipt)
    assert '12.340 Euro' not in resolved('outside', {})[0]
    with pytest.raises(HTTPException) as cross_project:
        resolved('outside', {'project_id': 'pa'})
    assert cross_project.value.status_code == 404
    assert '12.340 Euro' not in resolved('sa', {'project_id': 'pa'}, document_access_check=lambda: False)[0]
    assert 'Türkis' in resolved('same-project', {'project_id': 'pa'}, 'Nordlichtfarbe?', project_history=True)[0]
    assert 'Türkis' not in resolved('same-project', {'project_id': 'pa'}, 'Nordlichtfarbe?')[0]
    assert 'September' in resolved('same-project', {'project': True}, 'Zedernkampagne?')[0]
    with factory.begin() as db:
        db.get(Document, 'da').current_content = 'Kieselentwurf: Fassung B'
    assert 'Fassung B' in resolved('sa', {'project': True}, 'Kieselentwurf?')[0]

    with factory.begin() as db:
        [record] = device_project_records.export_with_blocked(db, 'alice', limit=10)[0]
        assert record_attachment_refs(record)[upload_id]['size'] == len(data)
        db.delete(db.get(Project, 'pa'))
    with factory.begin() as db:
        assert device_project_records.apply_change(db, 'alice', None, record) is False
        # Simulate a peer with no existing chat folders for this project.
        db.query(Session).filter_by(owner='alice', folder='Alice Projekt').update({Session.folder: None})
        assert device_project_records.apply_change(db, 'alice', None, record)
        assert len(device_project_records.export_with_blocked(db, 'alice', limit=10)[0][0]['values']['sources']) == 3
        db.query(Session).filter(Session.id.in_(['sa', 'same-project'])).update({Session.folder: 'Alice Projekt'})
    removed = project_routes.remove_source('pa', file['id'], request)
    assert {item['id'] for item in project_routes.list_sources('pa', request)} == {linked['id'], report['id']}
    for session in ('sa', 'same-project'):
        assert '12.340 Euro' not in resolved(session, {'project': True})[0]

    # P3: the answer names the source for „Rückgängig“. The file is noted for tidying, counted from
    # now (its old last use does not count), so it cannot go while the message is shown.
    from datetime import datetime, timedelta
    from myai import chat_delete

    assert removed == {'removed': True, 'kind': 'file', 'reference': upload_id, 'folder': None}
    row = next(row for row in json.loads(index_path.read_text()).values() if row['id'] == upload_id)
    assert handler.RELEASED in row
    assert datetime.fromisoformat(row['last_accessed']) > datetime.now() - timedelta(minutes=1)
    assert handler.released('alice') == []
    assert chat_delete.tidy(handler, 'alice', sessions=factory) == 0
    assert Path(row['path']).is_file()
    # „Rückgängig“ adds it again: the note goes, the project knows the file again.
    again = add(removed['kind'], removed['reference'])
    assert again['title'] == 'Briefing.txt'
    row = next(row for row in json.loads(index_path.read_text()).values() if row['id'] == upload_id)
    assert handler.RELEASED not in row
    assert '12.340 Euro' in resolved('sa', {'project_id': 'pa'})[0]
    # Removing something that is not there any more changes nothing.
    assert project_routes.remove_source('pa', 'missing', request) == {'removed': True}


@pytest.mark.parametrize('encoding', ['utf-8-sig', 'utf-16', 'cp1252'])
def test_chat_and_project_keep_the_same_csv_text(setup_sources, encoding):
    from myai.project_sources import file_values

    from io import BytesIO
    from fastapi import UploadFile

    text = 'Name;Preis\nTee;3 €\n'
    upload = UploadFile(BytesIO(text.encode(encoding)), filename='Café.csv')
    uid = setup_sources.save_upload(upload, '127.0.0.1', 'alice')['id']
    project = file_values(setup_sources, 'alice', uid)
    chat = sources.resolve_sources('alice', {}, 'sa', [uid], upload_handler=setup_sources)
    assert project['content'] == text
    assert text in chat['messages'][0]['content']
    assert not project['truncated'] and not chat['receipt'][0]['truncated']


@pytest.mark.parametrize(
    ('bom', 'encoding'),
    [
        (b'\xef\xbb\xbf', 'utf-8'),
        (b'\xff\xfe', 'utf-16-le'),
        (b'\xfe\xff', 'utf-16-be'),
    ],
)
def test_chat_and_project_keep_the_same_multilingual_csv_text(setup_sources, bom, encoding):
    from myai.project_sources import file_values

    from io import BytesIO
    from fastapi import UploadFile

    text = (
        'Script;Text\n'
        'Latin;Café\n'
        'Arabic;مَرْحَبًا\n'
        'Hebrew;שלום\n'
        'Cyrillic;Привет\n'
        'Chinese;你好\n'
        'Devanagari;नमस्ते\n'
        'Combining;e\u0301\n'
        'Empty;\n'
        'Zero;0\n'
        'Emoji;🧪🚀\n'
        'Direction;\u2067שלום 123\u2069\n'
    )
    upload = UploadFile(BytesIO(bom + text.encode(encoding)), filename='Café.csv')
    uid = setup_sources.save_upload(upload, '127.0.0.1', 'alice')['id']
    project = file_values(setup_sources, 'alice', uid)
    chat = sources.resolve_sources('alice', {}, 'sa', [uid], upload_handler=setup_sources)
    assert project['content'] == text
    assert text in chat['messages'][0]['content']
    assert not project['truncated'] and not chat['receipt'][0]['truncated']


def test_chat_and_project_keep_multilingual_xlsx_shared_strings(setup_sources):
    from io import BytesIO
    from fastapi import UploadFile
    from myai.project_sources import file_values

    expected_rows = [
        ('Script', 'Text'),
        ('Latin', 'Café'),
        ('Arabic', 'مَرْحَبًا'),
        ('Hebrew', 'שלום'),
        ('Cyrillic', 'Привет'),
        ('Chinese', '你好'),
        ('Devanagari', 'नमस्ते'),
        ('Combining', 'e\u0301'),
        ('Empty', '', '0'),
        ('Emoji', '🧪🚀'),
        ('Direction', '\u2067שלום 123\u2069'),
    ]
    strings, rows = [], []
    for row in expected_rows:
        cells = []
        for value in row:
            if value == '0':
                cells.append('<c><v>0</v></c>')
            else:
                cells.append(f'<c t="s"><v>{len(strings)}</v></c>')
                strings.append(f'<si><t>{value}</t></si>')
        rows.append('<row>' + ''.join(cells) + '</row>')
    shared = '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">' + ''.join(strings) + '</sst>'
    worksheet_rows = ''.join(rows)
    data = office_archive(
        [
            ('xl/sharedStrings.xml', shared),
            (
                'xl/worksheets/sheet1.xml',
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f'<sheetData>{worksheet_rows}</sheetData></worksheet>',
            ),
        ]
    )
    upload = UploadFile(BytesIO(data), filename='Mehrsprachig.xlsx')
    uid = setup_sources.save_upload(upload, '127.0.0.1', 'alice')['id']
    project = file_values(setup_sources, 'alice', uid)
    chat = sources.resolve_sources('alice', {}, 'sa', [uid], upload_handler=setup_sources)
    expected = ''.join('\t'.join(row) + '\n' for row in expected_rows)

    assert project['content'] == expected
    assert expected in chat['messages'][0]['content']
    assert not project['truncated'] and not chat['receipt'][0]['truncated']


def test_xlsx_project_and_chat_agree_on_missing_formula_and_zero(setup_sources):
    from io import BytesIO
    from fastapi import UploadFile
    from myai.project_sources import file_values

    data = xlsx_sheet('<row><c r="A1"><f>1+1</f></c><c r="C1"><v>0</v></c></row>')
    upload = UploadFile(BytesIO(data), filename='Lager.xlsx')
    uid = setup_sources.save_upload(upload, '127.0.0.1', 'alice')['id']
    project = file_values(setup_sources, 'alice', uid)
    chat = sources.resolve_sources('alice', {}, 'sa', [uid], upload_handler=setup_sources)
    assert project['content'] == '[Formel ohne gespeichertes Ergebnis]\t\t0\n'
    assert project['content'] in chat['messages'][0]['content']


def test_corrupt_csv_never_silently_changes_values(setup_sources):
    from io import BytesIO
    from fastapi import UploadFile
    from myai.project_sources import file_values

    upload = UploadFile(BytesIO(b'Name;Preis\nTee;3\x00'), filename='Lager.csv')
    uid = setup_sources.save_upload(upload, '127.0.0.1', 'alice')['id']
    with pytest.raises(HTTPException) as invalid:
        file_values(setup_sources, 'alice', uid)
    assert invalid.value.status_code == 422
    with pytest.raises(HTTPException) as invalid:
        sources.resolve_sources('alice', {}, 'sa', [uid], upload_handler=setup_sources)
    assert invalid.value.status_code == 400


def test_short_workbook_preview_does_not_limit_later_read(tmp_path):
    from myai import chat_files

    path = tmp_path / 'x.xlsx'
    path.write_bytes(xlsx_sheet('<row><c><v>Start</v></c></row><row><c><v>Ende</v></c></row>'))
    assert chat_files.text_of(path, path.name, 'office', prefix_limit=3) == ('Sta', True)
    assert 'Ende' in chat_files.text_of(path, path.name, 'office')[0]


def test_ambiguous_alphabet_prompts_for_utf8_in_chat_and_project(setup_sources):
    from io import BytesIO
    from fastapi import UploadFile
    from myai.project_sources import file_values

    upload = UploadFile(BytesIO('Город;Цена\nМосква;10\n'.encode('cp1251')), filename='Orte.csv')
    uid = setup_sources.save_upload(upload, '127.0.0.1', 'alice')['id']
    with pytest.raises(HTTPException, match='UTF-8'):
        file_values(setup_sources, 'alice', uid)
    with pytest.raises(HTTPException, match='UTF-8'):
        sources.resolve_sources('alice', {}, 'sa', [uid], upload_handler=setup_sources)
