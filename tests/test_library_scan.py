"""Ablage Teil B: changes made outside MyAI in the MyAI-Ordner – renamed, moved, changed, missing, new."""

import hashlib
import io
import os
from pathlib import Path

import pytest

from myai.base.database import Base, LibraryFile, Project, ProjectSource
from myai.library import cloud, relink, scan, store
from test_library_store import (  # noqa: F401 - the fixture and its helpers
    KASSE,
    OWNER,
    ablage,
    chat,
    choose,
    files_below,
    parts_store,
)

CSV_B = b'Datum;Betrag\n2.12.;7,50\n'


@pytest.fixture
def folder(ablage, monkeypatch):
    """Dokumente/MyAI with the whole database and no wait for new files."""
    handler, sessions, home, data = ablage
    Base.metadata.create_all(sessions.kw['bind'])
    monkeypatch.setattr(scan, 'SETTLING_NS', 0)
    monkeypatch.setattr(scan, '_notices', [])
    monkeypatch.setattr(scan, '_questions', {})
    target = home.resolve() / 'Dokumente' / 'MyAI'
    target.mkdir()
    return target


def upload(handler, data=KASSE, name='kasse.csv', mime='text/plain'):
    from test_library_store import upload as device_upload

    return device_upload(handler, data, name, mime)


def add_file(handler, sessions, ident, project, pictures=False):
    """The upload as a file of the project, as „Datei hochladen“ adds it (made if it is not there)."""
    import uuid

    from myai import project_sources as sources

    values = sources.file_values(handler, OWNER, ident, pictures=pictures)
    with sessions() as db:
        found = db.query(Project).filter_by(owner=OWNER, name=project).one_or_none()
        if found is None:
            found = Project(id=uuid.uuid4().hex, owner=OWNER, name=project)
            db.add(found)
            db.flush()
        sources.add_source(db, found, 'file', ident, values)
        db.commit()


def project_file(handler, sessions, folder, data=KASSE, name='kasse.csv', project='Café', pictures=False):
    """A project file, filed in the MyAI-Ordner; (ident, its path in the folder)."""
    ident = upload(handler, data, name, 'image/png' if pictures else 'text/plain')
    add_file(handler, sessions, ident, project, pictures)
    if place_chosen():
        handler.library.changed(OWNER, [ident], gone=True)
    else:
        assert choose(handler, folder).state == 'fertig'
    store.wait()
    return ident, folder / store.entry(store.UPLOAD, ident)['path']


def place_chosen():
    from myai.library import place

    return place.current().folder is not None


def source(sessions, ident=None, project=None):
    with sessions() as db:
        query = db.query(ProjectSource)
        if ident is not None:
            query = query.filter_by(reference=ident)
        if project is not None:
            query = query.filter_by(project_id=project)
        return query.all()


def texts(notices):
    return [notice['text'] for notice in notices]


def test_renamed_and_moved_into_a_subfolder_the_project_follows(ablage, folder):
    from myai import project_workspace as shelf

    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder)
    renamed = lying.with_name('kasse-dez.csv')
    lying.rename(renamed)
    notices = scan.scan(handler)
    assert texts(notices) == ['„kasse.csv“ heißt jetzt „kasse-dez.csv“.']
    (row,) = source(sessions, ident)
    assert row.title == 'kasse-dez.csv' and row.attachment['name'] == 'kasse-dez.csv'
    assert store.entry(store.UPLOAD, ident)['path'] == 'Projekte/Café/kasse-dez.csv'
    # Into a subfolder: the folder is made in the project too.
    (renamed.parent / 'Verträge').mkdir()
    renamed.rename(renamed.parent / 'Verträge' / 'kasse-dez.csv')
    assert scan.scan(handler) == []
    with sessions() as db:
        project = db.get(Project, row.project_id)
        assert [item['name'] for item in shelf.folders(project)] == ['Verträge']
        assert shelf.folder_of(project, row.id) == shelf.folder_named(project, 'Verträge')
    # A rename of the project keeps the person's name for the file.
    from myai.library import uploads

    uploads.follow_project(OWNER, 'Café')
    store.wait()
    assert files_below(folder) == ['Projekte/Café/Verträge/kasse-dez.csv']


def test_moved_into_another_project_with_undo(ablage, folder):
    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder)
    add_file(handler, sessions, upload(handler, b'anders\n', 'notiz.txt'), 'Bar-Neu')
    with sessions() as db:
        bar = db.query(Project).filter_by(name='Bar-Neu').one()
        cafe = db.query(Project).filter_by(name='Café').one()
    elsewhere = folder / 'Projekte' / 'Bar-Neu' / 'kasse.csv'
    elsewhere.parent.mkdir(parents=True, exist_ok=True)
    lying.rename(elsewhere)
    notices = scan.scan(handler)
    assert texts(notices) == ['„kasse.csv“ gehört jetzt zum Projekt „Bar-Neu“.'] * 2
    assert [row.project_id for row in source(sessions, ident)] == [bar.id]
    assert {notice['project'] for notice in notices} == {bar.id, cafe.id}
    assert relink.undo(handler, OWNER, notices[0]['undo']) == []
    assert [row.project_id for row in source(sessions, ident)] == [cafe.id]
    assert lying.read_bytes() == KASSE and not elsewhere.exists()
    with pytest.raises(relink.Refused):
        relink.undo(handler, OWNER, notices[0]['undo'])  # once


def test_a_picture_of_a_vorhaben_changed_outside_is_read_as_a_picture_and_not_asked_for_a_pdf(ablage, folder):
    from PIL import Image

    def png(color):
        out = io.BytesIO()
        Image.new('RGB', (24, 16), color).save(out, 'PNG')
        return out.getvalue()

    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder, png((200, 10, 10)), 'anzeige.png', pictures=True)
    seen = store.entry(store.UPLOAD, ident)['mtime_ns']
    scan.scan(handler)
    lying.write_bytes(png((10, 10, 200)))
    os.utime(lying, ns=(seen, seen))
    assert texts(scan.scan(handler)) == ['„anzeige.png“ wurde geändert. MyAI hat die Datei neu gelesen.']
    (row,) = source(sessions)
    assert row.reference != ident and row.content == '' and row.attachment['mime'] == 'image/png'
    # Etwas, das kein Bild mehr ist, sagt es, statt eine PDF zu verlangen.
    seen = store.entry(store.UPLOAD, row.reference)['mtime_ns']
    lying.write_bytes(b'Kein Bild mehr.')
    os.utime(lying, ns=(seen, seen))
    (notice,) = scan.scan(handler)
    assert 'kein Bild' in notice['text'] and 'PDF' not in notice['text']


def test_a_changed_project_file_is_read_anew_and_a_chat_attachment_counts_as_changed(ablage, folder):
    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder)
    seen = store.entry(store.UPLOAD, ident)['mtime_ns']
    scan.scan(handler)  # MyAI has looked once ...
    lying.write_bytes(CSV_B)  # ... then the person saves: same size, and (FAT, a busy PC) the same time
    os.utime(lying, ns=(seen, seen))
    notices = scan.scan(handler)
    assert texts(notices) == ['„kasse.csv“ wurde geändert. MyAI hat die Datei neu gelesen.']
    (row,) = source(sessions)
    assert row.reference != ident and '7,50' in row.content
    assert store.entry(store.UPLOAD, ident) is None  # the old version is no longer the folder's file
    fresh = store.entry(store.UPLOAD, row.reference)
    assert fresh['state'] == store.DA and fresh['path'] == 'Projekte/Café/kasse.csv'
    assert handler.get_upload_info(ident)  # nothing deleted: other devices still know the old file
    assert lying.read_bytes() == CSV_B and files_below(folder) == ['Projekte/Café/kasse.csv']
    # A chat attachment: „geändert“, its new bytes are what MyAI reads.
    note = upload(handler, b'notiz\n', 'notiz.txt')
    chat(sessions, note)
    handler.file_referenced(OWNER, [note], 'chat-1')
    store.wait()
    attached = folder / store.entry(store.UPLOAD, note)['path']
    attached.write_bytes(b'neue notiz\n')
    scan.scan(handler)
    assert store.entry(store.UPLOAD, note)['state'] == store.GEAENDERT
    assert Path(handler.resolve_upload(note, owner=OWNER)['path']).read_bytes() == b'neue notiz\n'


def test_missing_is_never_an_order_to_delete(ablage, folder):
    from myai.app.device_upload_store import DeviceUploadStore

    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder)
    lying.unlink()
    assert scan.scan(handler) == []
    assert store.entry(store.UPLOAD, ident)['state'] == store.FEHLT
    assert source(sessions, ident) and handler.get_upload_info(ident)  # the entry stays
    from myai import project_workspace as shelf

    with sessions() as db:
        project = db.query(Project).filter_by(name='Café').one()
        (item,) = shelf.listing(db, OWNER, project)['files']
    assert item['state'] == 'fehlt'
    # The same bytes uploaded again, or sent by another device: the index keeps the file, MyAI has it again.
    from starlette.datastructures import UploadFile

    again = handler.save_upload(UploadFile(io.BytesIO(KASSE), filename='kasse.csv'), '127.0.0.1', owner=OWNER)
    assert again['id'] == ident and handler.get_upload_info(ident)
    assert relink.missing(ident)['restorable']
    assert upload(handler) == ident and not lying.exists()
    # „Wieder holen“ puts it back where it was.
    assert relink.restore(OWNER, ident) == []
    assert lying.read_bytes() == KASSE and store.entry(store.UPLOAD, ident)['state'] == store.DA
    # While the folder is away nothing becomes „fehlt“.
    away = folder.with_name('weg')
    folder.rename(away)
    assert scan.scan(handler) == []
    assert store.entry(store.UPLOAD, ident)['state'] == store.DA
    away.rename(folder)
    assert DeviceUploadStore(handler).available(
        OWNER,
        {
            'attachment_id': ident,
            'name': 'kasse.csv',
            'mime': 'text/plain',
            'size': len(KASSE),
            'checksum_sha256': hashlib.sha256(KASSE).hexdigest(),
        },
    )


def test_datei_zuordnen_finds_the_same_bytes_and_takes_them(ablage, folder):
    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder)
    lying.unlink()
    scan.scan(handler)
    # The person copies it back somewhere MyAI does not follow (Chats is left alone): found by its bytes.
    put = folder / 'Chats' / 'gerettet.csv'
    put.parent.mkdir()
    put.write_bytes(KASSE)
    (folder / 'Chats' / 'anders.csv').write_bytes(KASSE.replace(b'4', b'9'))
    found = relink.missing(ident)
    assert [item['path'] for item in found['found']] == ['Chats/gerettet.csv']
    with pytest.raises(relink.Refused):
        relink.assign(handler, OWNER, ident, 'Chats/anders.csv')
    relink.assign(handler, OWNER, ident, 'Chats/gerettet.csv')
    entry = store.entry(store.UPLOAD, ident)
    assert entry['state'] == store.DA and entry['path'] == 'Chats/gerettet.csv'
    (row,) = source(sessions, ident)
    assert row.title == 'gerettet.csv'


def test_another_version_replaces_a_missing_project_file(ablage, folder):
    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder)
    lying.unlink()
    scan.scan(handler)
    other = upload(handler, CSV_B, 'kasse.csv')
    relink.assign_other(handler, OWNER, ident, other)
    store.wait()
    (row,) = source(sessions)
    assert row.reference == other and '7,50' in row.content
    assert lying.read_bytes() == CSV_B and store.entry(store.UPLOAD, ident) is None


def test_new_files_in_a_project_folder_join_it_with_undo(ablage, folder):
    handler, sessions, _, _ = ablage
    project_file(handler, sessions, folder)
    (folder / 'Projekte' / 'Café' / 'Belege').mkdir()
    (folder / 'Projekte' / 'Café' / 'neu.csv').write_bytes(CSV_B)
    (folder / 'Projekte' / 'Café' / 'Belege' / 'beleg.txt').write_bytes(b'Beleg 12\n')
    (folder / 'Projekte' / 'Café' / 'archiv.zip').write_bytes(b'PK\x03\x04')
    (folder / 'Chats' / 'liegen.txt').parent.mkdir()
    (folder / 'Chats' / 'liegen.txt').write_bytes(b'bleibt\n')
    notices = scan.scan(handler)
    joined = [notice for notice in notices if notice['undo']]
    assert texts(joined) == ['2 neue Dateien im Projekt „Café“.']
    assert any('archiv.zip' in text or 'PDF' in text for text in texts(notices))  # stays, with its reason
    titles = sorted(row.title for row in source(sessions))
    assert titles == ['beleg.txt', 'kasse.csv', 'neu.csv']
    for row in source(sessions):
        entry = store.entry(store.UPLOAD, row.reference)
        assert entry['state'] == store.DA
        assert store.internal(store.UPLOAD, row.reference).there() is False  # the folder's file is the one
    assert scan.scan(handler) == []  # said once, nothing added twice
    relink.undo(handler, OWNER, joined[0]['undo'])
    assert sorted(row.title for row in source(sessions)) == ['kasse.csv']
    assert (folder / 'Projekte' / 'Café' / 'neu.csv').read_bytes() == CSV_B  # the files stay
    assert scan.scan(handler) == []  # and are left alone
    assert (folder / 'Chats' / 'liegen.txt').read_bytes() == b'bleibt\n'


def test_a_new_folder_under_projekte_is_asked_about_once(ablage, folder):
    handler, sessions, _, _ = ablage
    project_file(handler, sessions, folder)
    tax = folder / 'Projekte' / 'Steuer 2026'
    tax.mkdir()
    (tax / 'a.txt').write_bytes(b'eins\n')
    (tax / 'b.txt').write_bytes(b'zwei\n')
    scan.scan(handler)
    assert scan.questions() == [{'name': 'Steuer 2026', 'count': 2}]
    relink.answer(OWNER, 'Steuer 2026', True)
    with sessions() as db:
        made = db.query(Project).filter_by(name='Steuer 2026').one()
    assert sorted(row.title for row in source(sessions, project=made.id)) == ['a.txt', 'b.txt']
    assert scan.questions() == []
    other = folder / 'Projekte' / 'Privat'
    other.mkdir()
    (other / 'c.txt').write_bytes(b'drei\n')
    scan.scan(handler)
    relink.answer(OWNER, 'Privat', False)
    scan.scan(handler)
    assert scan.questions() == []


def test_cloud_placeholders_are_never_read(ablage, folder, monkeypatch):
    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder)
    online = folder / 'Projekte' / 'Café' / 'nur-online.csv'
    online.write_bytes(CSV_B)
    lying.write_bytes(CSV_B + b'x')
    monkeypatch.setattr(cloud, 'online_only', lambda info: True)
    real = scan._sha

    def never(path):
        raise AssertionError(f'read {path}')

    monkeypatch.setattr(scan, '_sha', never)
    assert scan.scan(handler) == []
    assert store.entry(store.UPLOAD, ident)['state'] == store.DA
    assert [row.title for row in source(sessions)] == ['kasse.csv']
    monkeypatch.setattr(scan, '_sha', real)


def test_scan_leaves_other_peoples_and_unknown_rows_alone(ablage, folder):
    handler, sessions, _, _ = ablage
    project_file(handler, sessions, folder)
    with sessions.begin() as db:
        db.add(
            LibraryFile(
                kind='teile',
                ident='t1',
                owner=OWNER,
                path='Projekte/Café/gross.csv',
                sha256='0' * 64,
                size=3,
                mtime_ns=0,
                state=store.DA,
            )
        )
    scan.scan(handler)
    assert store.entry('teile', 't1')['state'] == store.FEHLT  # missing, nothing else


def test_a_look_that_runs_already_is_waited_for():
    import threading
    import time

    scan._running.acquire()
    threading.Timer(0.3, scan._running.release).start()
    started = time.monotonic()
    assert scan.scan(wait=5) == []
    assert time.monotonic() - started >= 0.25
    assert scan._running.acquire(blocking=False)
    scan._running.release()


def test_no_look_while_a_move_runs(folder, monkeypatch):
    from myai.library import move

    (folder / 'Projekte' / 'Umzug').mkdir(parents=True)
    (folder / 'Projekte' / 'Umzug' / 'neu.txt').write_text('mitten im Umzug')
    monkeypatch.setattr(move, 'running', lambda: True)
    assert scan.scan() == []
    assert scan.questions() == []


def test_a_file_seen_long_ago_is_not_read_again(ablage, folder, monkeypatch):
    handler, sessions, _, _ = ablage
    _, lying = project_file(handler, sessions, folder)
    old = lying.stat().st_mtime_ns - 86_400 * 10**9
    os.utime(lying, ns=(old, old))
    scan.scan(handler)  # the time differs: read once, all is well
    reads = []
    real = scan._sha
    monkeypatch.setattr(scan, '_sha', lambda path: reads.append(path) or real(path))
    assert scan.scan(handler) == [] and reads == []  # size and time as seen, and clearly older than the last look


def test_a_file_changed_while_it_was_read_is_read_again(ablage, folder, monkeypatch):
    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder)
    lying.write_bytes(CSV_B + b'3.12.;1,00\n')
    real = scan._read
    monkeypatch.setattr(scan, '_read', lambda folder, relative: b'mitten im Speichern')
    assert scan.scan(handler) == []  # changed again while MyAI read it: not taken
    monkeypatch.setattr(scan, '_read', real)
    assert texts(scan.scan(handler)) == ['„kasse.csv“ wurde geändert. MyAI hat die Datei neu gelesen.']
    (row,) = source(sessions)
    assert row.reference != ident and '1,00' in row.content


def test_the_chat_says_when_an_attachment_was_changed_in_the_folder(ablage, folder):
    from myai.assistant_sessions import _file_states

    handler, sessions, _, _ = ablage
    note = upload(handler, b'notiz\n', 'notiz.txt')
    chat(sessions, note)
    assert choose(handler, folder).state == 'fertig'
    (folder / store.entry(store.UPLOAD, note)['path']).write_bytes(b'neue notiz\n')
    scan.scan(handler)
    messages = [
        {'metadata': {'attachment_refs': [{'attachment_id': note}, {'attachment_id': 'a' * 32}]}},
        {'metadata': ['kein Verzeichnis']},
        {},
    ]
    _file_states(OWNER, messages)
    refs = messages[0]['metadata']['attachment_refs']
    assert refs[0]['state'] == 'geändert' and 'state' not in refs[1]
    theirs = [{'metadata': {'attachment_refs': [{'attachment_id': note}]}}]
    _file_states('bernd', theirs)  # only the account that manages the device has the Ablage
    assert 'state' not in theirs[0]['metadata']['attachment_refs'][0]


def test_a_cloud_placeholder_is_never_fetched_by_myai_itself(ablage, folder, monkeypatch):
    import json

    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient

    from myai import backup_files, chat_files
    from myai.api import upload_routes
    from myai.app import device_upload_store
    from myai.base.database import ChatMessage, Session

    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder)
    monkeypatch.setattr(cloud, 'online_only', lambda path: Path(path) == lying)
    reads = []

    def offline(real):
        # Without a connection Windows cannot fetch a placeholder: reading it fails.
        def read(path, *args, **kwargs):
            reads.append(Path(path))
            if Path(path) == lying:
                raise OSError(362, 'Der Clouddateianbieter wird nicht ausgeführt.')
            return real(path, *args, **kwargs)

        return read

    for module in (chat_files, upload_routes, device_upload_store):
        monkeypatch.setattr(module, 'read_file_bytes', offline(module.read_file_bytes))
    # Opened by the person: one sentence instead of an error; a preview never reads it.
    from fastapi import APIRouter

    # The module's router keeps the routes of earlier tests (with their handlers): a fresh one for this handler.
    monkeypatch.setattr(upload_routes, 'router', APIRouter(prefix='/api/upload'))
    app = FastAPI()
    app.include_router(upload_routes.setup_upload_routes(handler))
    client = TestClient(app)
    preview = client.get(f'/api/upload/{ident}?thumb=1')
    assert preview.status_code == 409 and preview.json()['detail'] == cloud.ONLY_ONLINE and reads == []
    opened = client.get(f'/api/upload/{ident}')
    assert opened.status_code == 503 and opened.json()['detail'] == cloud.ONLY_ONLINE
    with pytest.raises(HTTPException) as said:
        chat_files.load(str(lying))
    assert said.value.detail == cloud.ONLY_ONLINE
    reads.clear()
    # MyAI on its own: earlier files of a chat, the sync to other devices, a backup – none of them fetch it.
    with sessions.begin() as db:
        db.add(Session(id='chat-c', name='Chat', endpoint_url='x', model='m', owner=OWNER))
        refs = [{'type': 'attachment_ref', 'attachment_id': ident, 'name': 'kasse.csv'}]
        db.add(
            ChatMessage(
                id='m-c',
                session_id='chat-c',
                role='user',
                content='hier',
                meta_data=json.dumps({'attachment_refs': refs}),
            )
        )
    from myai import assistant

    monkeypatch.setattr(assistant, 'SessionLocal', sessions)
    messages, files = chat_files.earlier(OWNER, 'chat-c', handler, set(), 100_000)
    assert 'kasse.csv (file_id ' in messages[-1]['content'] and 'nur in der Cloud' in messages[-1]['content']
    row = next(row for row in handler._load_upload_index().values() if row.get('id') == ident)
    ref = {'size': row['size'], 'mime': row['mime'], 'checksum_sha256': row['checksum_sha256']}
    assert device_upload_store.DeviceUploadStore(handler)._read_row(row, OWNER, ref) is None
    with pytest.raises(backup_files._LeftOut) as left:
        backup_files._located("upload", ident)
    assert left.value.reason == backup_files.LEFT_CLOUD
    assert reads == [] and lying.read_bytes() == KASSE


PIC = b'\x89PNG synthetisches Bild'


def test_another_store_and_another_top_folder_join_the_look(ablage, folder, monkeypatch):
    from myai.library import move

    handler, _, _, _ = ablage
    monkeypatch.setattr(scan, '_hooks', dict(scan._hooks))
    monkeypatch.setattr(scan, '_areas', dict(scan._areas))
    monkeypatch.setattr(relink, '_undos', dict(relink._undos))
    kept = parts_store(monkeypatch, {'b1': (('Bilder', 'urlaub.jpg'), PIC)})
    calls = {'follow': [], 'changed': [], 'arrived': [], 'undo': []}
    failing = [True]

    def follow(owner, ident, old, new):
        calls['follow'].append((owner, ident, old, new, scan.handler() is handler))
        return [scan.notice(None, f'„{old}“ ist jetzt „{new}“.', scan.remember({'do': 'bild', 'ident': ident}))]

    def changed(owner, folder, ident, relative, digest):
        if failing.pop() if failing else False:
            raise RuntimeError('noch nicht')  # the next look tries again
        calls['changed'].append((ident, relative, digest))
        return []

    scan.register('teile', follow=follow, changed=changed)
    scan.register_area('Bilder', lambda owner, folder, items: calls['arrived'].append(items) or [])
    relink.register_undo('bild', lambda handler, owner, action: calls['undo'].append(action['ident']) or [])
    assert choose(handler, folder).state == move.DONE and (folder / 'Bilder' / 'urlaub.jpg').read_bytes() == PIC
    # Renamed, and new files: one finished, one still being written, one only in the cloud, one elsewhere.
    (folder / 'Bilder' / 'urlaub.jpg').rename(folder / 'Bilder' / 'Urlaub 2026.jpg')
    for name in ('neu.jpg', 'halb.jpg', 'wolke.jpg'):
        (folder / 'Bilder' / name).write_bytes(name.encode())
    (folder / 'Anderes').mkdir()
    (folder / 'Anderes' / 'x.jpg').write_bytes(b'x')
    old = (folder / 'Bilder' / 'neu.jpg').stat().st_mtime_ns - 60 * 10**9
    for path in (folder / 'Bilder' / 'neu.jpg', folder / 'Bilder' / 'wolke.jpg', folder / 'Anderes' / 'x.jpg'):
        os.utime(path, ns=(old, old))
    monkeypatch.setattr(cloud, 'online_only', lambda info: getattr(info, 'st_size', 0) == len(b'wolke.jpg'))
    monkeypatch.setattr(scan, 'SETTLING_NS', 3 * 10**9)
    notices = scan.scan(handler)
    assert calls['follow'] == [(OWNER, 'b1', 'Bilder/urlaub.jpg', 'Bilder/Urlaub 2026.jpg', True)]
    assert [[relative for relative, _ in items] for items in calls['arrived']] == [['Bilder/neu.jpg']]
    assert texts(notices) == ['„Bilder/urlaub.jpg“ ist jetzt „Bilder/Urlaub 2026.jpg“.']
    assert relink.undo(handler, OWNER, notices[0]['undo']) == [] and calls['undo'] == ['b1']
    # Changed: a hook that fails is asked again by the next look.
    (folder / 'Bilder' / 'Urlaub 2026.jpg').write_bytes(PIC + b' bearbeitet')
    scan.scan(handler)
    assert calls['changed'] == []
    scan.scan(handler)
    digest = hashlib.sha256(PIC + b' bearbeitet').hexdigest()
    assert calls['changed'] == [('b1', 'Bilder/Urlaub 2026.jpg', digest)]
    # Missing: „Datei zuordnen“ by its bytes and „Wieder holen“ through the store's own copy.
    (folder / 'Bilder' / 'Urlaub 2026.jpg').unlink()
    scan.scan(handler)
    assert store.entry('teile', 'b1')['state'] == store.FEHLT
    assert relink.missing('b1', 'teile') == {'found': [], 'restorable': False}
    store.internal('teile', 'b1').put(PIC)
    assert relink.missing('b1', 'teile')['restorable'] and 'b1' in kept
    assert relink.restore(OWNER, 'b1', 'teile') == []
    assert (folder / 'Bilder' / 'Urlaub 2026.jpg').read_bytes() == PIC and store.entry('teile', 'b1')[
        'state'
    ] == store.DA
    (folder / 'Bilder' / 'Urlaub 2026.jpg').rename(folder / 'Anderes' / 'gefunden.jpg')
    from myai.base.database import SessionLocal

    with SessionLocal() as db:
        db.get(LibraryFile, ('teile', 'b1')).state = store.FEHLT  # missing before the next look relinks it itself
        db.commit()
    assert [item['path'] for item in relink.missing('b1', 'teile')['found']] == ['Anderes/gefunden.jpg']
    calls['follow'].clear()
    relink.assign(handler, OWNER, 'b1', 'Anderes/gefunden.jpg', 'teile')
    assert calls['follow'] == [(OWNER, 'b1', 'Bilder/Urlaub 2026.jpg', 'Anderes/gefunden.jpg', True)]
    assert store.entry('teile', 'b1')['path'] == 'Anderes/gefunden.jpg'


def test_the_missing_routes_take_the_store_of_the_file(ablage, folder, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from myai.library import move, routes

    handler, _, _, _ = ablage
    parts_store(monkeypatch, {'b1': (('Bilder', 'urlaub.jpg'), PIC)})
    assert choose(handler, folder).state == move.DONE
    (folder / 'Bilder' / 'urlaub.jpg').unlink()
    scan.scan(handler)
    app = FastAPI()
    app.include_router(routes.router)
    app.state.upload_handler = handler
    monkeypatch.setattr(routes, '_here', lambda request: True)
    monkeypatch.setattr(routes, 'require_user', lambda request: OWNER)
    client = TestClient(app)
    assert client.get('/api/library/missing/b1?kind=unbekannt').status_code == 400
    assert client.get('/api/library/missing/b2?kind=teile').status_code == 404
    assert client.get('/api/library/missing/b1?kind=teile').json() == {'found': [], 'restorable': False}
    assert client.post('/api/library/missing/b1/assign?kind=teile', json={'upload': 'a' * 32}).status_code == 400
    refused = client.post('/api/library/missing/b1/restore?kind=teile')
    assert refused.status_code == 409 and 'MyAI hat diese Datei nicht mehr' in refused.json()['detail']
