"""Ablage (myai.library): names, place, filing uploads under real names, moving between places, cancel, crash."""

from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # noqa: F401 - synthetic MyAI environment
from myai.app import brain_json, guard
from myai.app.device_upload_store import DeviceUploadStore
from myai.base import database
from myai.base.database import (
    Base,
    ChatMessage,
    ChatMessageVersion,
    LibraryFile,
    Project,
    ProjectFileVersion,
    ProjectSource,
    Session,
    TrashEntry,
)
from myai.engine import constants
from myai.engine.upload_handler import UploadHandler
from myai.library import folders, move, names, place, store, uploads
from myai.library.folders import FolderRefused

OWNER = 'anna'
KASSE = b'Datum;Betrag\n1.12.;4,20\n'


@pytest.fixture
def ablage(tmp_path, monkeypatch):
    engine = create_engine(f'sqlite:///{tmp_path / "profile.sqlite"}', connect_args={'check_same_thread': False})
    for model in (
        Session,
        ChatMessage,
        ChatMessageVersion,
        Project,
        ProjectSource,
        ProjectFileVersion,
        TrashEntry,
        LibraryFile,
    ):
        Base.metadata.tables[model.__tablename__].create(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(database, 'SessionLocal', sessions)
    data = tmp_path / 'data'
    data.mkdir()
    home = tmp_path / 'home'
    (home / 'Dokumente').mkdir(parents=True)
    monkeypatch.setattr(constants, 'DATA_DIR', str(data))
    monkeypatch.setattr(folders, 'DATA_DIR', str(data))
    monkeypatch.setattr(folders, 'home', lambda: home.resolve())
    # The test folders may lie below /dev/shm or /tmp; that one place is no system folder here.
    system = tuple(name for name in folders._POSIX_SYSTEM if not str(tmp_path).startswith(name + '/'))
    monkeypatch.setattr(folders, '_POSIX_SYSTEM', system)
    place.forget_cached()
    handler = UploadHandler(str(data), str(data / 'uploads'))
    handler.file_detector = None
    uploads.connect(handler, account=lambda: OWNER)
    monkeypatch.setattr('myai.engine.tool_utils._upload_handler', handler)
    yield handler, sessions, home, data
    store.wait()
    place.forget_cached()
    guard.library_folders()
    engine.dispose()


def upload(handler, data=KASSE, name='kasse.csv', mime='text/plain'):
    digest = hashlib.sha256(data).hexdigest()
    ident = digest[:32] + '.' + name.rsplit('.', 1)[-1]
    ref = {'attachment_id': ident, 'name': name, 'mime': mime, 'size': len(data), 'checksum_sha256': digest}
    assert DeviceUploadStore(handler).import_file(OWNER, ref, data)
    return ident


def chat(sessions, ident, *, session_id='chat-1', folder=None):
    with sessions.begin() as db:
        if db.get(Session, session_id) is None:
            db.add(Session(id=session_id, name='Chat', endpoint_url='x', model='m', owner=OWNER, folder=folder))
        db.add(
            ChatMessage(id=f'm-{ident}', session_id=session_id, role='user', content=f'[Attachment: x | id={ident}]')
        )


def in_project(sessions, ident, name='Café/Bar', title='kasse.csv'):
    with sessions.begin() as db:
        project = db.query(Project).filter_by(name=name).one_or_none()
        if project is None:
            project = Project(id=f'p-{len(name)}', owner=OWNER, name=name)
            db.add(project)
            db.flush()
        db.add(
            ProjectSource(
                id=f's-{ident}',
                project_id=project.id,
                kind='file',
                reference=ident,
                title=title,
                content='x',
                attachment=None,
                truncated=False,
            )
        )
    return project.id


def choose(handler, folder, **options):
    job = move.start(handler, folder=str(folder), **options)
    if job.thread is not None:
        job.thread.join(10)
    store.wait()
    return job


def files_below(folder, *, all_files=False):
    """The person's files below ``folder``; with ``all_files`` also the mark and the note."""
    found = sorted(path.relative_to(folder).as_posix() for path in Path(folder).rglob('*') if path.is_file())
    return found if all_files else [name for name in found if name not in (place.MARK, place.ABOUT)]


# ---- names ----


def test_real_names_are_safe_and_taken_names_get_a_number():
    assert names.file('Und in Berlin?.pdf') == 'Und in Berlin.pdf'
    assert names.folder('Café/Bar') == 'Café Bar'
    assert names.file('CON.txt') == 'CON_.txt' and names.folder('nul') == 'nul_'
    assert names.folder('  \x07 ') == 'Ohne Namen'
    assert names.free('kasse.csv', ['KASSE.csv', 'kasse (2).csv']) == 'kasse (3).csv'
    assert names.free('README', ['readme']) == 'README (2)'
    assert names.in_project('Café/Bar', 'a.pdf', ('Verträge',)) == ('Projekte', 'Café Bar', 'Verträge', 'a.pdf')
    assert names.from_chat('2026-12', 'beleg.jpg') == ('Chats', '2026-12', 'beleg.jpg')


# ---- the place ----


def test_suggestion_is_dokumente_unless_a_cloud_uploads_it(ablage, monkeypatch):
    _, _, home, _ = ablage
    if os.name == 'nt':  # Windows itself names the folder of the signed-in account, not the one of this test.
        monkeypatch.setattr(place, 'documents', lambda: home / 'Dokumente')
    assert [offer['path'] for offer in place.suggestions()] == [str((home / 'Dokumente' / 'MyAI'))]
    assert place.suggestions()[0]['display'] == str(Path('Dokumente') / 'MyAI')
    cloud = home / 'OneDrive' / 'Dokumente'
    cloud.mkdir(parents=True)
    monkeypatch.setattr(place, 'documents', lambda: cloud)
    offers = place.suggestions()
    assert [offer['path'] for offer in offers] == [str(home.resolve() / 'MyAI'), str(cloud / 'MyAI')]
    assert offers[0]['cloud'] is None
    assert 'Dieser Ordner wird von OneDrive ins Internet hochgeladen.' in offers[1]['notes']
    assert place.OPEN_SENTENCE.endswith('Wer an deinen PC kommt, kann sie lesen.')


def test_paths_show_as_in_the_file_manager(ablage):
    _, _, home, _ = ablage
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    assert place.display(folder, sep='\\') == 'Dokumente\\MyAI'
    assert place.display(folder, sep='/') == 'Dokumente/MyAI'
    if os.name != 'nt':
        assert place.display(Path('/srv/ablage/MyAI'), sep='/') == '/srv/ablage/MyAI'


def test_the_phone_keeps_its_files_in_myai_and_offers_no_folder(ablage, monkeypatch):
    from types import SimpleNamespace

    from myai.library import routes

    loopback = SimpleNamespace(client=SimpleNamespace(host='127.0.0.1'), headers={})
    assert routes._here(loopback)
    pc = routes.describe(here=True)
    assert pc['can_choose'] and not pc['on_phone'] and pc['suggestions']
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    assert not routes._here(loopback)
    phone = routes.describe(here=routes._here(loopback))
    assert phone['path'] is None and not phone['can_choose'] and phone['on_phone']
    assert 'suggestions' not in phone


def test_target_rules_empty_folder_new_myai_inside_and_refusals(ablage):
    _, _, home, data = ablage
    docs = home / 'Dokumente'
    assert place.target_for(str(docs / 'MyAI')) == docs.resolve() / 'MyAI'  # suggested, not there yet
    assert place.target_for(str(docs)) == docs.resolve()  # empty: the folder itself
    (docs / 'brief.txt').write_text('x')
    assert place.target_for(str(docs)) == docs.resolve() / 'MyAI'  # not empty: a new MyAI in it
    (home / '.versteckt').mkdir()
    for raw, reason in (
        (str(data), 'MyAI selbst'),  # the internal data folder can never be chosen
        (str(data / 'uploads'), 'MyAI selbst'),
        (str(home / '.versteckt'), 'Versteckte'),
        ('\\\\server\\freigabe', 'Netzwerkordner'),
        ('relativ', 'Bitte wähle'),
    ):
        with pytest.raises(FolderRefused, match=reason):
            place.target_for(raw)
    # Another MyAI-Ordner (the old one after a restore): taken over, with a sentence that says so.
    other = home / 'Fremd'
    other.mkdir()
    (other / place.MARK).write_text(json.dumps({'kennung': 'anders'}))
    (other / 'brief.txt').write_text('x')
    assert place.target_for(str(other)) == other.resolve() and place.adoptable(other)
    (other / 'MyAI').mkdir()
    (other / 'MyAI' / place.MARK).write_text(json.dumps({'kennung': 'alt'}))
    (other / 'MyAI' / 'notiz.txt').write_text('x')
    (other / place.MARK).unlink()
    assert place.target_for(str(other)) == other.resolve() / 'MyAI'  # its „MyAI“ is a MyAI-Ordner
    assert place.notes(other / 'MyAI')[0] == place.ADOPT_SENTENCE and place.ADOPT_SENTENCE not in place.notes(docs)


# ---- filing ----


def test_chat_and_project_files_lie_under_real_names_and_are_read_there(ablage):
    handler, sessions, home, data = ablage
    receipt = upload(handler)
    job = choose(handler, home / 'Dokumente' / 'MyAI')
    assert job.state == move.DONE
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    assert place.current().folder == folder and place.read_mark(folder) == place.current().mark
    assert files_below(folder, all_files=True) == sorted([place.MARK, place.ABOUT])
    # Uploaded, not yet named by anything: it waits in MyAI.
    assert files_below(folder) == []
    chat(sessions, receipt)
    handler.file_referenced(OWNER, [receipt], 'chat-1')
    store.wait()
    month = handler.get_upload_info(receipt)['uploaded_at'][:7]
    assert files_below(folder) == [f'Chats/{month}/kasse.csv']
    internal = Path(handler._load_upload_index()[next(iter(handler._load_upload_index()))]['path'])
    assert not internal.exists()  # taken out of MyAI's own place only after the check
    assert handler.resolve_upload(receipt, owner=OWNER)['path'] == str(folder / 'Chats' / month / 'kasse.csv')
    assert (
        DeviceUploadStore(handler).read(
            OWNER,
            {
                'attachment_id': receipt,
                'name': 'kasse.csv',
                'mime': 'text/plain',
                'size': len(KASSE),
                'checksum_sha256': hashlib.sha256(KASSE).hexdigest(),
            },
        )
        == KASSE
    )
    # It joins a project: it moves to Projekte/<Projekt>; a second „kasse.csv“ there becomes „kasse (2).csv“.
    in_project(sessions, receipt)
    handler.library.changed(OWNER, [receipt])
    other = upload(handler, b'anders\n', 'kasse.csv')
    in_project(sessions, other)
    handler.library.changed(OWNER, [other])
    store.wait()
    assert files_below(folder) == ['Projekte/Café Bar/kasse (2).csv', 'Projekte/Café Bar/kasse.csv']
    # Removed from the project and named by nothing else: it leaves the visible folder, back into MyAI.
    with sessions.begin() as db:
        db.query(ProjectSource).filter_by(reference=other).delete()
    handler.library.changed(OWNER, [other], gone=True)  # as project_sources.file_changed says it
    store.wait()
    assert 'Projekte/Café Bar/kasse (2).csv' not in files_below(folder)
    assert Path(handler.resolve_upload(other, owner=OWNER)['path']).is_relative_to(data / 'uploads')


def test_a_chat_in_the_trash_takes_its_files_out_and_back(ablage):
    from myai import trash

    handler, sessions, home, _ = ablage
    receipt = upload(handler)
    chat(sessions, receipt)
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    choose(handler, folder)
    assert any(name.endswith('kasse.csv') for name in files_below(folder))
    with sessions.begin() as db:
        trash.trash_chat(db, OWNER, 'chat-1')
    store.wait()
    assert files_below(folder) == []
    trash.restore_chat(OWNER, 'chat-1', sessions=sessions)
    store.wait()
    assert any(name.endswith('kasse.csv') for name in files_below(folder))


def test_a_file_nothing_names_goes_also_from_the_folder(ablage):
    from myai.chat_delete import _referenced, remove_files

    handler, sessions, home, data = ablage
    Base.metadata.create_all(sessions.kw['bind'])
    receipt = upload(handler)
    chat(sessions, receipt)
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    choose(handler, folder)
    assert any(name.endswith('kasse.csv') for name in files_below(folder))
    with sessions.begin() as db:
        db.query(ChatMessage).delete()
    # Where the file lies (library_files) does not keep it.
    assert _referenced(OWNER, {receipt}, sessions, str(data)) == set()
    handler.RECENT_USE = timedelta(0)
    assert remove_files(OWNER, {receipt}, handler, sessions) == 1
    assert files_below(folder) == []
    with sessions() as db:
        assert db.query(LibraryFile).count() == 0


def test_folder_away_new_files_wait_and_come_when_it_is_back(ablage):
    handler, sessions, home, _ = ablage
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    choose(handler, folder)
    folder.rename(home / 'weg')
    assert place.status()[0] == place.AWAY
    assert 'ist gerade nicht erreichbar' in place.status()[1]
    receipt = upload(handler)
    chat(sessions, receipt)
    handler.file_referenced(OWNER, [receipt], 'chat-1')
    store.wait()
    with sessions() as db:
        assert db.get(LibraryFile, (store.UPLOAD, receipt)).state == store.WARTET
    assert Path(handler.resolve_upload(receipt, owner=OWNER)['path']).read_bytes()  # still readable in MyAI
    (home / 'weg').rename(folder)
    handler.library.file_all()
    assert any(name.endswith('kasse.csv') for name in files_below(folder))


def test_a_full_drive_keeps_the_file_in_myai_with_a_sentence(ablage, monkeypatch):
    handler, sessions, home, _ = ablage
    choose(handler, home / 'Dokumente' / 'MyAI')
    receipt = upload(handler)
    chat(sessions, receipt)
    monkeypatch.setattr(store.shutil, 'disk_usage', lambda _path: type('U', (), {'free': 10})())
    handler.file_referenced(OWNER, [receipt], 'chat-1')
    store.wait()
    assert store.problem() == 'Auf dem Laufwerk ist kein Platz mehr. „kasse.csv“ wurde nicht gespeichert.'
    assert store.problem() == ''  # said once
    assert handler.resolve_upload(receipt, owner=OWNER)['path'].endswith(receipt)


# ---- moving ----


@pytest.fixture
def protected(ablage):
    _, _, _, data = ablage
    brain_json.configure(data, b'k' * 32)
    yield
    brain_json._directory = None
    brain_json._codec = None


def test_only_in_myai_says_what_it_means(ablage, protected):
    assert place.internal_note() == 'Verschlüsselt, nur mit deinem Passwort zu sehen.'
    brain_json._directory = None
    assert place.internal_note() == 'Im Datenordner von MyAI, ohne MyAI nicht zu finden.'


def test_move_decrypts_into_the_folder_and_back_into_myai(ablage, protected):
    handler, sessions, home, data = ablage
    receipt = upload(handler)
    chat(sessions, receipt)
    row = next(iter(handler._load_upload_index().values()))
    internal = Path(row['path'])
    assert internal.read_bytes().startswith(brain_json.MAGIC)  # protected in MyAI's own place
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    job = choose(handler, folder)
    assert job.state == move.DONE and job.done == job.total == 1
    [filed] = [path for path in folder.rglob('kasse.csv')]
    assert filed.read_bytes() == KASSE  # an open file under its real name
    assert not internal.exists()
    # Back to „Nur in MyAI“: protected again, the folder emptied (mark and note too), rows gone.
    job = move.start(handler, folder=None)
    job.thread.join(10)
    assert job.state == move.DONE and 'Papierkorb' in job.message
    assert place.current().kind == place.INTERNAL and place.current().folder is None
    assert internal.read_bytes().startswith(brain_json.MAGIC)
    assert brain_json.read(internal) == KASSE
    assert not folder.exists()
    with sessions() as db:
        assert db.query(LibraryFile).count() == 0


def test_folder_to_folder_keeps_the_layout(ablage):
    handler, sessions, home, _ = ablage
    receipt = upload(handler)
    in_project(sessions, receipt, 'Café')
    first = home.resolve() / 'Dokumente' / 'MyAI'
    choose(handler, first)
    second = home.resolve() / 'Zweiter'
    second.mkdir()
    job = choose(handler, second)
    assert job.state == move.DONE
    assert files_below(second) == ['Projekte/Café/kasse.csv']
    assert not first.exists()
    assert handler.resolve_upload(receipt, owner=OWNER)['path'] == str(second / 'Projekte' / 'Café' / 'kasse.csv')


def test_cancel_keeps_the_old_place_and_removes_what_was_copied(ablage, monkeypatch):
    handler, sessions, home, data = ablage
    first, second = upload(handler), upload(handler, b'zweite\n', 'notiz.txt')
    chat(sessions, first)
    chat(sessions, second)
    real = store.write_into

    def copy_then_cancel(*args, **kwargs):
        written = real(*args, **kwargs)
        move.current().cancel.set()
        return written

    monkeypatch.setattr(store, 'write_into', copy_then_cancel)
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    job = choose(handler, folder)
    assert job.state == move.CANCELLED and 'alten Ort' in job.message
    assert not place.chosen() and not folder.exists()
    assert not (data / move.JOURNAL).exists()
    for ident in (first, second):
        assert Path(handler.resolve_upload(ident, owner=OWNER)['path']).is_relative_to(data / 'uploads')


def test_a_crash_before_the_switch_is_taken_back_and_after_it_finished(ablage):
    handler, sessions, home, data = ablage
    receipt = upload(handler)
    chat(sessions, receipt)
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    # Before the switch: the copy goes, the old place counts.
    folder.mkdir()
    copied = folder / 'Chats' / 'kasse.csv'
    copied.parent.mkdir()
    copied.write_text('x')
    journal = {
        'what': move.MOVE,
        'phase': 'kopieren',
        'made': True,
        'created': [str(copied)],
        'target': {'kind': place.FOLDER, 'path': str(folder), 'mark': 'neu'},
        'before': {'kind': place.INTERNAL},
    }
    (data / move.JOURNAL).write_text(json.dumps(journal))
    move.recover()
    assert not folder.exists() and not (data / move.JOURNAL).exists() and not place.chosen()
    # After the switch (place file replaced, rows not yet written): the rows come from the journal, the old
    # copies go – only those that are still exactly what was copied.
    choose(handler, folder)
    with sessions() as db:
        (row,) = db.query(LibraryFile).all()
        written = {
            name: getattr(row, name)
            for name in ('kind', 'ident', 'owner', 'path', 'sha256', 'size', 'mtime_ns', 'state')
        }
        db.query(LibraryFile).delete()
        db.commit()
    stale = data / 'uploads' / 'liegengeblieben'
    stale.write_text('alt')
    touched = data / 'uploads' / 'geaendert'
    touched.write_text('neu von außen')
    journal.update(
        phase='leeren',
        rows=[written],
        empty=[
            [str(stale), 3, hashlib.sha256(b'alt').hexdigest()],
            [str(touched), 3, hashlib.sha256(b'alt').hexdigest()],
        ],
        target={'kind': place.FOLDER, 'path': str(folder), 'mark': place.current().mark},
    )
    (data / move.JOURNAL).write_text(json.dumps(journal))
    move.recover()
    assert not stale.exists() and touched.read_text() == 'neu von außen'
    assert place.current().folder == folder
    assert handler.resolve_upload(receipt, owner=OWNER)['path'] == str(folder / written['path'])


def test_a_refused_write_right_after_the_switch_goes_back_to_the_old_place(ablage, monkeypatch):
    """The rows cannot be written (the database is busy): the old place counts again and no copy is lost."""
    handler, sessions, home, data = ablage
    receipt = upload(handler)
    chat(sessions, receipt)
    chosen = place.chosen()

    def busy(journal):
        raise OperationalError('DELETE', {}, Exception('database is locked'))

    folder = home.resolve() / 'Dokumente' / 'MyAI'
    with monkeypatch.context() as patch:
        patch.setattr(move, '_rows', busy)
        job = choose(handler, folder)
    assert job.state == move.FAILED and 'alten Ort' in job.message
    assert place.chosen() == chosen and place.current().folder is None and not folder.exists()
    path = Path(handler.resolve_upload(receipt, owner=OWNER)['path'])
    assert path.is_relative_to(data / 'uploads') and path.read_bytes() == KASSE
    assert choose(handler, folder).state == move.DONE


def test_an_error_while_emptying_the_old_place_never_takes_the_new_copies(ablage, monkeypatch):
    handler, sessions, home, data = ablage
    receipt = upload(handler)
    chat(sessions, receipt)

    def broken(before, entries):
        raise RuntimeError('synthetisch')

    folder = home.resolve() / 'Dokumente' / 'MyAI'
    with monkeypatch.context() as patch:
        patch.setattr(move, '_empty', broken)
        job = choose(handler, folder)
    assert job.state == move.DONE and place.current().folder == folder
    path = Path(handler.resolve_upload(receipt, owner=OWNER)['path'])
    assert path.is_relative_to(folder) and path.read_bytes() == KASSE
    assert (data / move.JOURNAL).exists()  # the next start empties the old place
    move.recover()
    assert not (data / move.JOURNAL).exists() and path.read_bytes() == KASSE


def test_same_folder_at_a_new_path_is_taken_over_without_copying(ablage):
    handler, sessions, home, _ = ablage
    receipt = upload(handler)
    chat(sessions, receipt)
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    choose(handler, folder)
    moved = home.resolve() / 'Stick' / 'MyAI'
    moved.parent.mkdir()
    folder.rename(moved)
    assert place.status()[0] == place.AWAY
    with pytest.raises(FolderRefused, match='nicht erreichbar'):
        move.start(handler, folder=str(home / 'Neu'))
    job = choose(handler, moved)
    assert job.state == move.DONE and 'neuen Platz' in job.message
    assert place.current().folder == moved and place.status()[0] == place.REACHABLE
    assert Path(handler.resolve_upload(receipt, owner=OWNER)['path']).is_relative_to(moved)


def test_an_old_myai_folder_is_taken_over_by_the_bytes_without_doubling(ablage, monkeypatch):
    """After a restore the files lie in MyAI; the old MyAI-Ordner is still there (renamed, one file changed, one
    file of the person's own). Taking it over finds each file by its bytes, writes only what is not there, leaves
    the rest alone and gives the folder this place's mark."""
    from myai.library import scan

    handler, sessions, home, _ = ablage
    kasse, notiz, neu = upload(handler), upload(handler, b'Notiz\n', 'notiz.txt'), upload(handler, b'neu\n', 'neu.txt')
    in_project(sessions, kasse, 'Café')
    chat(sessions, notiz)
    old = home.resolve() / 'Alt' / 'MyAI'
    old.mkdir(parents=True)
    (old / place.MARK).write_text(json.dumps({'kennung': 'alte-kennung'}))
    (old / 'Projekte' / 'Café').mkdir(parents=True)
    (old / 'Projekte' / 'Café' / 'Kasse Dezember.csv').write_bytes(KASSE)  # renamed in the file manager
    (old / 'Projekte' / 'Café' / 'eigene.txt').write_text('von mir')  # the person's own
    chat(sessions, neu)
    # Another store's file that MyAI does not have (left out of the backup): found in the old folder by its bytes;
    # one that is not there either stays „fehlt“ and is named.
    kept = parts_store(monkeypatch, {'t1': (BIG_WISH, BIG), 't2': (('Projekte', 'Café', 'weg.csv'), b'weg\n')})
    kept.clear()
    (old / 'Projekte' / 'Café' / 'gross alt.csv').write_bytes(BIG)  # renamed in its folder
    wishes = {item.ident: item.wish for item in move.plan()}
    month = wishes[notiz]
    (old.joinpath(*month[:-1])).mkdir(parents=True)
    (old.joinpath(*month)).write_bytes(b'Notiz\n')
    before = sorted(files_below(old))
    assert place.notes(old)[0] == place.ADOPT_SENTENCE
    job = choose(handler, old)
    assert job.state == move.DONE and job.adopted == 'alte-kennung' and '3 davon waren schon dort' in job.message
    assert '„weg.csv“ fehlten am alten Ort' in job.message
    assert store.entry('teile', 't1')['path'] == 'Projekte/Café/gross alt.csv' and not kept
    assert store.entry('teile', 't2')['state'] == store.FEHLT
    assert sorted(files_below(old)) == sorted([*before, Path(*wishes[neu]).as_posix()])
    assert store.entry(store.UPLOAD, kasse)['path'] == 'Projekte/Café/Kasse Dezember.csv'
    assert store.entry(store.UPLOAD, notiz)['path'] == '/'.join(month)
    assert place.current().folder == old and place.read_mark(old) == place.current().mark != 'alte-kennung'
    own = (old / 'Projekte' / 'Café' / 'eigene.txt').stat()
    assert scan._memory()['liegen'] == {'projekte/café/eigene.txt': [own.st_size, own.st_mtime_ns]}
    # A copy never goes into another MyAI-Ordner.
    other = home.resolve() / 'Zweit'
    other.mkdir()
    (other / place.MARK).write_text(json.dumps({'kennung': 'zweit'}))
    with pytest.raises(FolderRefused, match='für die Kopie'):
        move.start(handler, folder=str(other), copy=True)


def _old_folder(home, mark='alte-kennung'):
    old = home.resolve() / 'Alt' / 'MyAI'
    (old / 'Projekte' / 'Café').mkdir(parents=True)
    (old / place.MARK).write_text(json.dumps({'kennung': mark}))
    return old


def test_an_upload_left_out_of_the_backup_is_found_in_the_old_folder(ablage):
    """Prüfbefund 1: a restore writes the row of a left-out upload without its file (``left_out``); taking the old
    folder over finds it by its bytes, and the next backup reads it there."""
    from myai import backup_files

    handler, sessions, home, data = ablage
    big = upload(handler, BIG, 'gross.csv')
    in_project(sessions, big, 'Café', title='gross.csv')
    stored = Path(data) / 'uploads' / 'uploads.json'
    index = json.loads(stored.read_text())
    (row,) = [row for row in index.values() if row['id'] == big]
    Path(row['path']).unlink()  # as a restore leaves it: the row, no file
    row['left_out'] = backup_files.LEFT_LARGE
    stored.write_text(json.dumps(index))
    _, metadata = backup_files.collect_files(OWNER, data_dir=data, records={'gallery_images': []})
    assert metadata['left_out'][big]['reason'] == backup_files.LEFT_LARGE  # still left out, never an error
    old = _old_folder(home)
    (old / 'Projekte' / 'Café' / 'gross.csv').write_bytes(BIG)
    job = choose(handler, old)
    assert job.state == move.DONE and '1 davon waren schon dort' in job.message, job.message
    assert store.entry(store.UPLOAD, big) == {**store.entry(store.UPLOAD, big), 'path': 'Projekte/Café/gross.csv',
                                              'state': store.DA}  # fmt: skip
    assert files_below(old) == ['Projekte/Café/gross.csv']
    _, metadata = backup_files.collect_files(OWNER, data_dir=data, records={'gallery_images': []})
    assert big in metadata['uploads'] and 'left_out' not in metadata


def _restored_without(handler, sessions, data, monkeypatch, forge=None):
    """A real backup whose limit leaves ``gross.csv`` out, restored into an emptied upload store (as on a new PC):
    (big, small)."""
    import shutil

    from myai import backup_files

    big = upload(handler, BIG, 'gross.csv')
    in_project(sessions, big, 'Café', title='gross.csv')
    small = upload(handler)
    in_project(sessions, small, 'Café')
    records = {'gallery_images': [], 'project_sources': [{'kind': 'file', 'reference': i} for i in (big, small)]}
    monkeypatch.setattr(backup_files, 'MAX_FILE_BYTES', len(BIG) - 1)
    files, metadata = backup_files.collect_files(OWNER, data_dir=data, records=records)
    monkeypatch.setattr(backup_files, 'MAX_FILE_BYTES', 16 * 1024 * 1024)
    assert set(metadata['left_out']) == {big}
    if forge:
        forge(metadata)
    shutil.rmtree(Path(data) / 'uploads')
    (Path(data) / 'uploads').mkdir()
    backup_files.prepare_files(files, OWNER, data_dir=data, records={**records, 'file_metadata': metadata}).apply()
    return big, small, records


def test_the_same_file_uploaded_again_after_a_restore_keeps_its_identifier(ablage, monkeypatch):
    """Nachprüfung A: the row of a left-out upload is no stale entry – the same bytes uploaded again become its file
    (the project and the chats keep naming it), and the next backup holds it."""
    import io

    from starlette.datastructures import UploadFile

    from myai import backup_files

    handler, sessions, _, data = ablage
    big, _, records = _restored_without(handler, sessions, data, monkeypatch)
    again = handler.save_upload(UploadFile(io.BytesIO(BIG), filename='gross.csv'), '127.0.0.1', owner=OWNER)
    assert again['id'] == big
    (row,) = [row for row in json.loads((Path(data) / 'uploads' / 'uploads.json').read_text()).values()
              if row['id'] == big]  # fmt: skip
    assert 'left_out' not in row and Path(row['path']).is_file()
    _, metadata = backup_files.collect_files(OWNER, data_dir=data, records=records)
    assert big in metadata['uploads'] and 'left_out' not in metadata


def test_a_file_without_its_own_copy_needs_no_room_and_keeps_its_size(ablage, monkeypatch):
    """Nachprüfung C: a left-out file (no copy in MyAI) needs no room for a move, even with a forged size; its row
    in the folder keeps the known size, so the look at the folder finds it once it lies there."""

    def forge(metadata):
        for info in metadata['left_out'].values():
            info['size'] = 10**18

    handler, sessions, home, data = ablage
    big, small, _ = _restored_without(handler, sessions, data, monkeypatch, forge)
    assert {item.ident: move._size(item) for item in move.plan()} == {big: 0, small: len(KASSE)}
    job = choose(handler, home.resolve() / 'Dokumente' / 'MyAI')
    assert job.state == move.DONE, job.message
    assert store.entry(store.UPLOAD, big)['state'] == store.FEHLT
    assert store.entry(store.UPLOAD, big)['size'] == store.MAX_FILE_BYTES  # the forged size, capped


def test_files_only_in_the_cloud_stop_taking_over_before_anything_is_written(ablage, monkeypatch):
    """Prüfbefund 2: a placeholder of a cloud folder is never read, so MyAI cannot know whose it is; taking the
    folder over waits until they are downloaded, nothing is written twice."""
    from myai.library import cloud

    handler, sessions, home, _ = ablage
    in_project(sessions, upload(handler), 'Café')
    old = _old_folder(home)
    there = old / 'Projekte' / 'Café' / 'kasse.csv'
    there.write_bytes(KASSE)
    written = there.stat().st_mtime_ns
    real = cloud.online_only
    monkeypatch.setattr(cloud, 'online_only', lambda info: getattr(info, 'st_mtime_ns', None) == written or real(info))
    with pytest.raises(FolderRefused, match='1 Datei liegt nur in der Cloud'):
        move.start(handler, folder=str(old))
    assert files_below(old) == ['Projekte/Café/kasse.csv'] and place.read_mark(old) == 'alte-kennung'
    assert not place.chosen()


def test_a_copy_elsewhere_in_the_old_folder_is_never_taken(ablage):
    """Prüfbefund 4: only the same bytes in the file's own folder are taken; a copy elsewhere is the person's (it
    would go with „Löschen“), so MyAI writes its file anew."""
    handler, sessions, home, _ = ablage
    kasse = upload(handler)
    in_project(sessions, kasse, 'Café')
    old = _old_folder(home)
    (old / 'Projekte' / 'Café' / 'kasse.csv').write_bytes(b'von mir weitergeschrieben\n')
    (old / 'Archiv').mkdir()
    (old / 'Archiv' / 'kasse original.csv').write_bytes(KASSE)
    choose(handler, old)
    assert store.entry(store.UPLOAD, kasse)['path'] == 'Projekte/Café/kasse (2).csv'
    store.forget(store.UPLOAD, kasse)
    assert files_below(old) == ['Archiv/kasse original.csv', 'Projekte/Café/kasse.csv']


def test_what_stays_in_a_folder_taken_over_is_remembered_after_a_crash(ablage):
    """Prüfbefund 5: the journal names what stays as it is before the switch; ``recover`` writes it down."""
    from myai.library import scan

    handler, sessions, home, data = ablage
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    folder.mkdir()
    (folder / place.MARK).write_text(json.dumps({'kennung': 'neu'}))
    place.save(place.Place(place.FOLDER, folder, 'neu'))
    journal = {'what': move.MOVE, 'phase': 'leeren', 'made': False, 'created': [], 'adopted': 'alt', 'rows': [],
               'empty': [], 'leave': [['Projekte/eigene.txt', 7, 123]],
               'target': {'kind': place.FOLDER, 'path': str(folder), 'mark': 'neu'}, 'before': {'kind': place.INTERNAL}}  # fmt: skip
    (data / move.JOURNAL).write_text(json.dumps(journal))
    move.recover()
    assert scan._memory()['liegen'] == {'projekte/eigene.txt': [7, 123]}


def test_taking_over_cancelled_gives_the_folder_its_mark_back(ablage, monkeypatch):
    handler, sessions, home, _ = ablage
    kasse = upload(handler)
    chat(sessions, kasse)
    chat(sessions, upload(handler, b'zweite\n', 'zweite.txt'))
    old = home.resolve() / 'Alt'
    old.mkdir()
    (old / place.MARK).write_text(json.dumps({'kennung': 'alte-kennung'}))
    (old / place.ABOUT).write_text('Über')
    (old / 'kasse.csv').write_bytes(KASSE)
    real = store.write_into

    def write_then_cancel(*args, **kwargs):
        written = real(*args, **kwargs)
        move.current().cancel.set()
        return written

    monkeypatch.setattr(store, 'write_into', write_then_cancel)
    job = choose(handler, old)
    assert job.state == move.CANCELLED and not place.chosen()
    assert files_below(old, all_files=True) == sorted([place.ABOUT, place.MARK, 'kasse.csv'])
    assert place.read_mark(old) == 'alte-kennung'


def test_copy_as_folder_leaves_the_place_as_it_is(ablage):
    handler, sessions, home, _ = ablage
    receipt = upload(handler)
    in_project(sessions, receipt, 'Café')
    target = home.resolve() / 'Kopie'
    target.mkdir()
    job = move.start(handler, folder=str(target), copy=True)
    job.thread.join(10)
    assert job.state == move.DONE
    assert files_below(target) == ['Projekte/Café/kasse.csv']
    assert not place.chosen()
    assert handler.resolve_upload(receipt, owner=OWNER)['path'].endswith(receipt)


def test_renaming_a_project_renames_its_folder(ablage):
    handler, sessions, home, _ = ablage
    receipt = upload(handler)
    in_project(sessions, receipt, 'Café')
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    choose(handler, folder)
    with sessions.begin() as db:
        db.query(Project).filter_by(name='Café').update({'name': 'Bar: neu'})
    uploads.follow_project(OWNER, 'Café', 'Bar: neu')
    store.wait()
    assert files_below(folder) == ['Projekte/Bar neu/kasse.csv']


@pytest.mark.skipif(os.name == 'nt', reason='Linux command to show a folder')
def test_guard_opens_only_the_marked_folder_and_the_fixed_show_command(tmp_path):
    import subprocess
    import sys

    home = tmp_path / 'home'
    (home / 'Dokumente' / 'MyAI').mkdir(parents=True)
    (home / 'Dokumente' / 'brief.txt').write_text('privat')
    code = '''
import os, subprocess
from pathlib import Path
from myai.app import guard
from myai.library import place, show
guard.install_demo_guard()
home = Path.home()
folder = home / 'Dokumente' / 'MyAI'
def refused(action):
    try:
        action()
    except PermissionError:
        return True
    return False
assert refused(lambda: (folder / 'a.txt').write_text('x'))
with guard.folder_writes(folder):
    place.write_mark(folder, 'kennung')
guard.library_folders(folder)
(folder / 'Projekte').mkdir()
(folder / 'Projekte' / 'a.txt').write_text('x')
os.rename(folder / 'Projekte' / 'a.txt', folder / 'Projekte' / 'b.txt')
assert (folder / 'Projekte' / 'b.txt').read_text() == 'x'
assert refused(lambda: (home / 'Dokumente' / 'brief.txt').read_text())
assert refused(lambda: (home / 'Dokumente' / 'neu.txt').write_text('x'))
assert refused(lambda: os.rename(folder / 'Projekte' / 'b.txt', home / 'Dokumente' / 'b.txt'))
assert place.read_mark(folder) == 'kennung'
guard.library_folders()
assert refused(lambda: (folder / 'Projekte' / 'b.txt').read_text())
# Only the command show() is starting right now passes, nothing else.
assert refused(lambda: subprocess.Popen(['/usr/bin/xdg-open', str(folder)]))
show._starting['argv'] = ('/usr/bin/xdg-open', str(folder))
assert show.audit_show((None, ['/usr/bin/xdg-open', str(folder)], None, None))
assert not show.audit_show((None, ['/usr/bin/xdg-open', str(home)], None, None))
assert not show.audit_show((None, ['/bin/sh', '-c', 'x'], None, None))
show._starting['argv'] = None
assert not show.audit_show((None, ['/usr/bin/xdg-open', str(folder)], None, None))
# The real start through the guard (no display here, so nothing opens).
place.current = lambda: place.Place('ordner', str(folder), 'kennung')
place.status = lambda: (place.REACHABLE, '')
assert show.show() is True
assert refused(lambda: subprocess.Popen(['/usr/bin/xdg-open', str(folder)]))
print('guard passed')
'''
    root = Path(__file__).resolve().parents[1]
    env = {name: os.environ[name] for name in ('PATH', 'TEMP', 'TMP', 'TMPDIR') if name in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home))
    result = subprocess.run([sys.executable, '-c', code], cwd=root, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


# ---- findings of the independent review (14.12.) ----


def filed(handler, sessions, home, *ident):
    """Files named by a chat, moved into Dokumente/MyAI; the folder."""
    for each in ident:
        chat(sessions, each)
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    assert choose(handler, folder).state == move.DONE
    return folder


def in_folder(folder, name='kasse.csv'):
    (found,) = [path for path in Path(folder).rglob(name)]
    return found


def test_uploading_a_file_again_keeps_the_one_in_the_folder(ablage):
    import io

    from starlette.datastructures import UploadFile

    handler, sessions, home, _ = ablage
    receipt = upload(handler)
    folder = filed(handler, sessions, home, receipt)
    again = handler.save_upload(UploadFile(io.BytesIO(KASSE), filename='kasse.csv'), '127.0.0.1', owner=OWNER)
    assert again['id'] == receipt and handler.get_upload_info(receipt)
    folder.rename(folder.with_name('weg'))  # the folder is away: still not stale
    again = handler.save_upload(UploadFile(io.BytesIO(KASSE), filename='kasse.csv'), '127.0.0.2', owner=OWNER)
    assert again['id'] == receipt and handler.get_upload_info(receipt)


def test_a_cancelled_way_back_keeps_files_already_in_myai(ablage, monkeypatch):
    handler, sessions, home, data = ablage
    first = upload(handler)
    folder = filed(handler, sessions, home, first)
    waiting = upload(handler, b'wartet\n', 'notiz.txt')
    store.wait()  # arrived with nothing naming it: it stays in MyAI's own place
    chat(sessions, waiting, session_id='chat-2')  # named, not filed yet: it lies in MyAI's own place
    internal = Path(handler.get_upload_info(waiting)['path'])
    assert internal.exists()
    real = move._write_internal

    def copy_then_cancel(*args, **kwargs):
        created = real(*args, **kwargs)
        move.current().cancel.set()
        return created

    monkeypatch.setattr(move, '_write_internal', copy_then_cancel)
    job = move.start(handler, folder=None)
    job.thread.join(10)
    assert job.state == move.CANCELLED
    assert internal.read_bytes() == b'wartet\n'  # the only copy stays
    assert in_folder(folder).read_bytes() == KASSE and place.current().folder == folder


def test_a_device_never_writes_over_a_file_changed_in_the_folder(ablage):
    handler, sessions, home, _ = ablage
    receipt = upload(handler)
    folder = filed(handler, sessions, home, receipt)
    mine = in_folder(folder)
    mine.write_bytes(b'Datum;Betrag\n1.12.;5,00\n')  # changed by the person
    assert upload(handler) == receipt  # the other device sends MyAI's version again
    assert mine.read_bytes() == b'Datum;Betrag\n1.12.;5,00\n'
    assert in_folder(folder, 'kasse (von anderem Gerät).csv').read_bytes() == KASSE
    with sessions() as db:
        assert db.get(LibraryFile, (store.UPLOAD, receipt)).state == store.GEAENDERT
    # While the folder is away nothing is touched there (and nothing made where it was).
    moved = folder.with_name('weg')
    folder.rename(moved)
    assert upload(handler) == receipt
    assert not folder.exists()


def test_only_the_account_that_manages_the_device_uses_the_ablage(ablage, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from myai.library import routes

    handler, sessions, home, _ = ablage
    theirs = upload(handler, b'von bernd\n', 'bernd.txt')
    with sessions.begin() as db:
        db.add(Session(id='chat-b', name='Chat', endpoint_url='x', model='m', owner='bernd'))
        db.add(ChatMessage(id='m-b', session_id='chat-b', role='user', content=f'[Attachment: x | id={theirs}]'))
    with sessions() as db:
        assert handler.library.plan(db) == []
    app = FastAPI()
    app.include_router(routes.router)
    app.state.upload_handler = handler
    monkeypatch.setattr(routes, '_here', lambda request: True)
    client = TestClient(app)
    monkeypatch.setattr(routes, 'require_user', lambda request: 'bernd')
    assert client.get('/api/library/place').status_code == 403
    assert client.post('/api/library/move', json={'kind': 'intern'}).status_code == 403
    monkeypatch.setattr(routes, 'require_user', lambda request: OWNER)
    assert client.get('/api/library/place').status_code == 200
    # „Nur in MyAI“ only when it is said; a folder only with its path.
    assert client.post('/api/library/move', json={}).status_code == 400
    assert client.post('/api/library/move', json={'kind': 'ordner'}).status_code == 400
    assert client.post('/api/library/move', json={'path': str(home / 'Dokumente')}).status_code == 400
    assert client.post('/api/library/copy', json={'kind': 'intern'}).status_code == 400
    assert not place.chosen()


def test_changed_and_missing_files_move_as_they_are(ablage):
    handler, sessions, home, _ = ablage
    receipt, note = upload(handler), upload(handler, b'notiz\n', 'notiz.txt')
    folder = filed(handler, sessions, home, receipt, note)
    in_folder(folder).write_bytes(b'geaendert\n')
    in_folder(folder, 'notiz.txt').unlink()
    # Back to „Nur in MyAI“ takes no changed file: nothing moves, nothing is lost.
    job = move.start(handler, folder=None)
    job.thread.join(10)
    assert job.state == move.FAILED and '„kasse.csv“ hast du außerhalb von MyAI geändert' in job.message
    assert place.current().folder == folder and in_folder(folder).read_bytes() == b'geaendert\n'
    # Into another folder: the changed file as it is, „geändert“; the missing one stays „fehlt“.
    second = home.resolve() / 'Zweiter'
    job = choose(handler, second)
    assert job.state == move.DONE and 'geändert' in job.message and '„notiz.txt“ fehlten am alten Ort.' in job.message
    assert in_folder(second).read_bytes() == b'geaendert\n' and not folder.exists()
    with sessions() as db:
        assert db.get(LibraryFile, (store.UPLOAD, receipt)).state == store.GEAENDERT
        assert db.get(LibraryFile, (store.UPLOAD, note)).state == store.FEHLT


def test_a_backup_leaves_out_what_is_changed_missing_or_away_and_names_it(ablage):
    from myai import backup_files

    handler, sessions, home, data = ablage
    receipt, note = upload(handler), upload(handler, b'notiz\n', 'notiz.txt')
    folder = filed(handler, sessions, home, receipt, note)
    in_folder(folder).write_bytes(b'geaendert\n')
    in_folder(folder, 'notiz.txt').unlink()
    _, metadata = backup_files.collect_files(OWNER, data_dir=data, records={'gallery_images': []})
    assert metadata['uploads'] == {}
    assert {ident: item['reason'] for ident, item in metadata['left_out'].items()} == {
        receipt: 'geändert',
        note: 'fehlt',
    }
    assert metadata['left_out'][receipt]['name'] == 'kasse.csv'
    backup_files._validate_metadata(metadata)
    # The backup dialog says the same before, without reading a file: changed as the Ablage last saw it.
    with sessions.begin() as db:
        db.get(LibraryFile, (store.UPLOAD, receipt)).state = store.GEAENDERT
    assert backup_files.left_out_preview(OWNER, data_dir=data, images=[]) == [
        {'name': 'kasse.csv', 'reason': 'geändert', 'kind': 'file'},
        {'name': 'notiz.txt', 'reason': 'fehlt', 'kind': 'file'},
    ]
    folder.rename(folder.with_name('weg'))
    _, metadata = backup_files.collect_files(OWNER, data_dir=data, records={'gallery_images': []})
    assert {item['reason'] for item in metadata['left_out'].values()} == {'nicht erreichbar'}


def test_a_file_grown_past_the_limit_in_the_folder_is_left_out_as_changed(ablage):
    """Prüfbefund 3: the size on the disk counts, not only the index: a file that grew past 16 MB in the folder is
    left out as „geändert“ (never read, never the whole backup stopped), before and in the backup."""
    from myai import backup_files

    handler, sessions, home, data = ablage
    receipt = upload(handler)
    folder = filed(handler, sessions, home, receipt)
    in_folder(folder).write_bytes(b'x' * (backup_files.MAX_FILE_BYTES + 1))
    assert backup_files.left_out_preview(OWNER, data_dir=data, images=[]) == [
        {'name': 'kasse.csv', 'reason': backup_files.LEFT_CHANGED, 'kind': 'file'}
    ]
    _, metadata = backup_files.collect_files(OWNER, data_dir=data, records={'gallery_images': []})
    assert metadata['left_out'][receipt]['reason'] == backup_files.LEFT_CHANGED


def test_network_paths_are_refused_before_anything_looks_at_them(ablage, monkeypatch):
    _, _, home, _ = ablage
    looked = []
    real = Path.exists
    monkeypatch.setattr(Path, 'exists', lambda self, **kw: looked.append(str(self)) or real(self, **kw))
    for raw in ('//server/freigabe/MyAI', '\\\\server\\freigabe'):
        with pytest.raises(FolderRefused, match='Netzwerkordner'):
            place.target_for(raw)
    assert looked == []
    monkeypatch.setattr(Path, 'exists', real)
    with pytest.raises(FolderRefused, match='Versteckte'):
        place.target_for(str(home / 'Dokumente' / 'AppData'))  # the rules see the cleaned-up name
    assert place.target_for(str(home / 'Dokumente' / '.geheim')) == home.resolve() / 'Dokumente' / 'geheim'
    assert place.target_for(str(home / 'Dokumente' / 'Neu?')) == home.resolve() / 'Dokumente' / 'Neu'


def test_a_folder_that_is_away_is_closed_in_the_guard(ablage):
    handler, sessions, home, _ = ablage
    receipt = upload(handler)
    folder = filed(handler, sessions, home, receipt)
    assert folder in guard._library['folders']
    moved = folder.with_name('weg')
    folder.rename(moved)
    assert place.status()[0] == place.AWAY and guard._library['folders'] == ()
    moved.rename(folder)
    assert place.status()[0] == place.REACHABLE and folder in guard._library['folders']


def test_a_path_too_long_for_the_system_waits_in_myai_and_is_named(ablage, monkeypatch):
    handler, sessions, home, _ = ablage
    short = upload(handler)
    long_name = 'eine-sehr-lange-rechnung-mit-vielen-worten.csv'
    deep = upload(handler, b'lang\n', long_name)
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    month = datetime.now().strftime('%Y-%m')
    monkeypatch.setattr(store, 'LONGEST_PATH', len(str(folder / 'Chats' / month / f'{store.TEMPORARY}{"0" * 32}')))
    for ident in (short, deep):
        chat(sessions, ident)
    job = choose(handler, folder)
    assert job.state == move.DONE and f'„{long_name}“: der Pfad wäre zu lang, sie bleiben in MyAI.' in job.message
    assert files_below(folder) == [f'Chats/{month}/kasse.csv']
    assert Path(handler.resolve_upload(deep, owner=OWNER)['path']).read_bytes() == b'lang\n'
    with sessions() as db:
        assert db.get(LibraryFile, (store.UPLOAD, deep)).state == store.WARTET


# ---- the interface for other stores (W1–W3, for large tables) ----


def parts_store(monkeypatch, files):
    """Another store that keeps its copies in parts of 4 bytes (as large tables keep theirs in 4 MB parts).
    ``files``: {ident: (wish, data)}; returns the copies MyAI keeps: {ident: [parts]}."""
    monkeypatch.setattr(store, '_kinds', dict(store._kinds))
    kept = {}

    def internal(ident):
        if ident not in files:
            return None
        data = files[ident][1]

        def read():
            if ident not in kept:
                raise FileNotFoundError(ident)
            return b''.join(kept[ident])

        def put(new):
            kept[ident] = [new[at : at + 4] for at in range(0, len(new), 4)]

        return store.Internal(
            hashlib.sha256(data).hexdigest(),
            read=read,
            put=put,
            drop=lambda: kept.pop(ident, None),
            present=lambda: ident in kept,
            size=len(data),
        )

    store.register_kind('teile', internal, plan=lambda db: [(OWNER, ident, wish) for ident, (wish, _) in files.items()])
    for ident, (_, data) in files.items():
        internal(ident).put(data)
    return kept


BIG = b'Datum;Betrag\n' * 3
BIG_WISH = ('Projekte', 'Café', 'gross.csv')


def test_another_store_moves_files_and_withdraws_through_its_own_copy(ablage, monkeypatch):
    handler, _, home, _ = ablage
    kept = parts_store(monkeypatch, {'t1': (BIG_WISH, BIG)})
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    assert choose(handler, folder).state == move.DONE  # its plan names it (W2)
    assert (folder / 'Projekte' / 'Café' / 'gross.csv').read_bytes() == BIG and 't1' not in kept
    assert store.locate('teile', 't1') == folder / 'Projekte' / 'Café' / 'gross.csv'
    assert store.withdraw('teile', 't1') and b''.join(kept['t1']) == BIG
    assert files_below(folder) == []
    assert store.file('teile', 't1', OWNER, BIG_WISH) == store.DA and 't1' not in kept
    # Folder away: it waits; back: settle files it (every store).
    store.withdraw('teile', 't1')
    moved = folder.with_name('weg')
    folder.rename(moved)
    assert store.file('teile', 't1', OWNER, BIG_WISH) == store.WARTET and 't1' in kept
    moved.rename(folder)
    assert store.settle() == 1 and 't1' not in kept
    # Back to „Nur in MyAI“: into its parts again, the folder empties.
    job = move.start(handler, folder=None)
    job.thread.join(10)
    assert job.state == move.DONE and b''.join(kept['t1']) == BIG and not folder.exists()


def test_a_cancelled_move_never_drops_another_stores_only_copy(ablage, monkeypatch):
    handler, _, home, data = ablage
    kept = parts_store(monkeypatch, {'t1': (BIG_WISH, BIG), 't2': (('Projekte', 'Café', 'zwei.csv'), b'zwei\n')})
    real = store.write_into

    def copy_then_cancel(*args, **kwargs):
        written = real(*args, **kwargs)
        move.current().cancel.set()
        return written

    monkeypatch.setattr(store, 'write_into', copy_then_cancel)
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    assert choose(handler, folder).state == move.CANCELLED
    assert b''.join(kept['t1']) == BIG and b''.join(kept['t2']) == b'zwei\n'
    assert not folder.exists() and not (data / move.JOURNAL).exists()


def test_entry_and_claim_take_a_file_already_in_the_folder(ablage, monkeypatch):
    handler, sessions, home, _ = ablage
    receipt = upload(handler)
    folder = filed(handler, sessions, home, receipt)
    before = store.entry(store.UPLOAD, receipt)
    lying = folder / before['path']
    assert before['state'] == store.DA and before['size'] == len(KASSE)
    assert before['sha256'] == hashlib.sha256(KASSE).hexdigest() and before['mtime_ns'] == lying.stat().st_mtime_ns
    assert store.entry(store.UPLOAD, 'nicht-da') is None
    # Not these bytes, not inside the folder: no.
    assert not store.claim('teile', 't9', OWNER, before['path'], hashlib.sha256(b'anders').hexdigest())
    assert not store.claim('teile', 't9', OWNER, '../aussen.csv', before['sha256'])
    stamp = lying.stat().st_mtime_ns
    assert store.claim('teile', 't9', OWNER, before['path'], before['sha256'])
    assert lying.stat().st_mtime_ns == stamp  # nothing written
    assert store.entry('teile', 't9')['state'] == store.DA
    assert store.locate('teile', 't9') == lying
    # The old file at that path „fehlt“ now and is never deleted through it.
    assert store.entry(store.UPLOAD, receipt)['state'] == store.FEHLT
    assert upload(handler) == receipt  # another device sends it: MyAI keeps it in its own place
    assert lying.read_bytes() == KASSE and not any('von anderem Gerät' in name for name in files_below(folder))
    assert store.withdraw(store.UPLOAD, receipt) and lying.read_bytes() == KASSE
    store.forget(store.UPLOAD, receipt)
    assert lying.read_bytes() == KASSE


def test_a_file_nothing_names_stays_where_it_is_and_namers_place_it(ablage, monkeypatch):
    handler, sessions, home, _ = ablage
    monkeypatch.setattr(uploads, '_namers', [])
    table = upload(handler)  # a table file of a project: an upload, but no project source
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    assert choose(handler, folder).state == move.DONE
    # (a) Filed by its store; the project is renamed: nothing names it, nothing gave it up – it stays.
    assert store.file(store.UPLOAD, table, OWNER, ('Projekte', 'Café', 'kasse.csv')) == store.DA
    uploads.follow_project(OWNER, 'Café', 'Bar')
    store.wait()
    assert files_below(folder) == ['Projekte/Café/kasse.csv']
    # (b) A namer says where it belongs: the move takes it, a rename moves it, giving up never withdraws it.
    wishes = {table: ('Projekte', 'Bar', 'kasse.csv')}
    uploads.register_namer(lambda db, owner: dict(wishes) if owner == OWNER else {})
    uploads.follow_project(OWNER, 'Café', 'Bar')
    store.wait()
    assert files_below(folder) == ['Projekte/Bar/kasse.csv']
    handler.library.changed(OWNER, [table], gone=True)
    store.wait()
    assert files_below(folder) == ['Projekte/Bar/kasse.csv']
    second = home.resolve() / 'Zweiter'
    assert choose(handler, second).state == move.DONE
    assert files_below(second) == ['Projekte/Bar/kasse.csv']
    with sessions() as db:
        assert (OWNER, table, ('Projekte', 'Bar', 'kasse.csv')) in handler.library.plan(db)


def test_release_lets_go_of_a_file_and_never_deletes_it(ablage, monkeypatch):
    handler, sessions, home, _ = ablage
    receipt = upload(handler)
    folder = filed(handler, sessions, home, receipt)
    lying = folder / store.entry(store.UPLOAD, receipt)['path']
    lying.write_bytes(b'aussen bearbeitet\n')  # „Daten aktualisieren“ took it with claim, then „Abbrechen“
    digest = hashlib.sha256(b'aussen bearbeitet\n').hexdigest()
    assert store.claim('teile', 't9', OWNER, store.entry(store.UPLOAD, receipt)['path'], digest)
    store.release('teile', 't9')
    assert store.entry('teile', 't9') is None and lying.read_bytes() == b'aussen bearbeitet\n'
    store.release('teile', 't9')  # twice is fine
    store.forget('teile', 't9')  # no row: nothing to delete
    assert lying.read_bytes() == b'aussen bearbeitet\n'


def test_find_names_where_the_same_bytes_lie_now(ablage):
    handler, sessions, home, _ = ablage
    receipt = upload(handler)
    folder = filed(handler, sessions, home, receipt)
    lying = folder / store.entry(store.UPLOAD, receipt)['path']
    digest = hashlib.sha256(KASSE).hexdigest()
    assert store.find(len(KASSE), digest) == [store.entry(store.UPLOAD, receipt)['path']]
    # Renamed and moved in the file manager: found at its new place, a copy too; other bytes are not.
    (folder / 'Ablage').mkdir()
    lying.rename(folder / 'Ablage' / 'Kasse Dezember.csv')
    (folder / 'Ablage' / 'kopie.csv').write_bytes(KASSE)
    (folder / 'Ablage' / 'gleich lang.csv').write_bytes(KASSE.replace(b'4', b'5'))
    (folder / '.versteckt').mkdir()
    (folder / '.versteckt' / 'kasse.csv').write_bytes(KASSE)
    assert store.find(len(KASSE), digest) == ['Ablage/Kasse Dezember.csv', 'Ablage/kopie.csv']
    assert store.find(len(KASSE) + 1, digest) == []
    folder.rename(folder.with_name('weg'))
    assert store.find(len(KASSE), digest) == []
