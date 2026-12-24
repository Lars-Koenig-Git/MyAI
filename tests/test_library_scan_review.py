"""Ablage Teil B after the independent review: a look and MyAI's own writing never overtake each other, nothing
of the person's is taken away by „Rückgängig“, a chat keeps its file, and what does not fit is said once."""

import os

import pytest

from myai.base.database import Project
from myai.library import cloud, relink, scan, store, uploads
from test_library_scan import (  # noqa: F401 - the fixtures and their helpers
    CSV_B,
    KASSE,
    OWNER,
    ablage,
    add_file,
    chat,
    folder,
    project_file,
    source,
    texts,
    upload,
)
from test_library_store import files_below


def old(path, seconds=60):
    """Written a while ago: finished, and not „just written“ for the look."""
    stamp = path.stat().st_mtime_ns - seconds * 10**9
    os.utime(path, ns=(stamp, stamp))


def test_a_copy_of_a_project_file_stays_in_the_folder_and_undo_takes_nothing(ablage, folder):
    from myai import project_workspace as shelf

    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder)
    before = [(row.id, row.title) for row in source(sessions)]
    copy = lying.with_name('kasse - Kopie.csv')
    copy.write_bytes(KASSE)
    (lying.parent / 'Alt').mkdir()
    (lying.parent / 'Alt' / 'kasse.csv').write_bytes(KASSE)
    old(copy), old(lying.parent / 'Alt' / 'kasse.csv')
    notices = scan.scan(handler)
    assert texts(notices) == [
        '2 Dateien bleiben nur im Ordner: „kasse.csv“, „kasse - Kopie.csv“. Denselben Inhalt hat schon „kasse.csv“.'
    ]
    assert [item['undo'] for item in notices] == [None]
    assert [(row.id, row.title) for row in source(sessions)] == before  # the original stays as it was
    with sessions() as db:
        (row,) = source(sessions)
        assert shelf.folder_of(db.get(Project, row.project_id), row.id) is None  # not moved into „Alt“
    assert store.entry(store.UPLOAD, ident)['path'] == 'Projekte/Café/kasse.csv'
    assert scan.scan(handler) == []  # said once


def test_a_file_filed_while_the_look_walks_is_not_missing(ablage, folder):
    from myai import project_workspace as shelf

    handler, sessions, _, _ = ablage
    first, lying = project_file(handler, sessions, folder)
    disk, complete = scan.walk(folder)  # the look has walked the folder …
    ident, fresh = project_file(handler, sessions, folder, b'neu\n', 'neu.txt')  # … MyAI files an upload …
    with sessions() as db:  # … and moves another into a project folder
        project = db.query(Project).one()
        (row,) = source(sessions, first)
        shelf.place(project, row.id, shelf.ensure_folder(project, 'Verträge'), present={row.id})
        db.commit()
    uploads.follow_project(OWNER, 'Café')
    store.wait()
    assert store.entry(store.UPLOAD, first)['path'] == 'Projekte/Café/Verträge/kasse.csv'
    scan._compare(folder, disk, scan._memory()['zuletzt'], complete)  # the older picture of the folder
    assert store.entry(store.UPLOAD, ident)['state'] == store.DA and fresh.exists()
    assert store.entry(store.UPLOAD, first)['state'] == store.DA


def test_a_file_that_is_also_a_chat_attachment_keeps_its_upload_when_it_is_changed(ablage, folder):
    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder)
    chat(sessions, ident)
    lying.write_bytes(CSV_B + b'3.12.;1,00\n')
    assert texts(scan.scan(handler)) == ['„kasse.csv“ wurde geändert. MyAI hat die Datei neu gelesen.']
    (row,) = source(sessions)
    assert row.reference == ident and '1,00' in row.content  # the project reads the new bytes …
    entry = store.entry(store.UPLOAD, ident)
    assert entry['state'] == store.GEAENDERT and entry['path'] == 'Projekte/Café/kasse.csv'  # … the chat too
    assert open(handler.get_upload_info(ident)['path'], 'rb').read() == CSV_B + b'3.12.;1,00\n'


def test_a_chat_file_in_aus_chats_stays_the_chats_when_renamed(ablage, folder):
    handler, sessions, _, _ = ablage
    project_file(handler, sessions, folder)
    ident = upload(handler, b'beleg\n', 'beleg.txt')
    chat(sessions, ident, folder='Café')
    handler.library.referenced(OWNER, [ident], 'chat-1')
    store.wait()
    lying = folder / store.entry(store.UPLOAD, ident)['path']
    assert lying.parent.name == 'Aus Chats'
    lying.rename(lying.with_name('beleg-neu.txt'))
    assert scan.scan(handler) == []  # not a project file now, nothing to undo
    assert source(sessions, ident) == []
    entry = store.entry(store.UPLOAD, ident)
    assert entry['state'] == store.DA and entry['path'].endswith('Aus Chats/beleg-neu.txt')
    (lying.parent / 'neu-hineingelegt.txt').write_bytes(b'hinein\n')
    old(lying.parent / 'neu-hineingelegt.txt')
    assert scan.scan(handler) == [] and len(source(sessions)) == 1


def test_undo_never_gives_up_a_chats_file(ablage, folder):
    handler, sessions, _, _ = ablage
    project_file(handler, sessions, folder)
    ident = upload(handler, b'beleg\n', 'beleg.txt')
    chat(sessions, ident)
    handler.library.referenced(OWNER, [ident], 'chat-1')
    store.wait()
    lying = folder / store.entry(store.UPLOAD, ident)['path']
    target = folder / 'Projekte' / 'Café' / 'beleg.txt'
    lying.rename(target)  # laid into the project's folder: it joins the project
    notices = scan.scan(handler)
    assert texts(notices) == ['„beleg.txt“ ist jetzt im Projekt „Café“.']
    relink.undo(handler, OWNER, notices[0]['undo'])
    assert source(sessions, ident) == []
    assert store.entry(store.UPLOAD, ident)['state'] == store.DA  # the chat's file is still MyAI's


def test_the_bytes_of_another_project_file_are_said_once(ablage, folder):
    handler, sessions, _, _ = ablage
    a, lying_a = project_file(handler, sessions, folder)
    project_file(handler, sessions, folder, CSV_B, 'andere.csv')
    lying_a.write_bytes(CSV_B)
    assert texts(scan.scan(handler)) == [
        '„kasse.csv“ hat jetzt denselben Inhalt wie „andere.csv“ und bleibt, wie es war.'
    ]
    assert scan.scan(handler) == []
    assert {row.title for row in source(sessions)} == {'kasse.csv', 'andere.csv'}


def test_deleted_then_a_new_version_under_the_same_name_is_a_change(ablage, folder):
    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder)
    lying.unlink()
    scan.scan(handler)
    assert store.entry(store.UPLOAD, ident)['state'] == store.FEHLT
    lying.write_bytes(CSV_B)
    old(lying)
    assert texts(scan.scan(handler)) == ['„kasse.csv“ wurde geändert. MyAI hat die Datei neu gelesen.']
    (row,) = source(sessions)
    assert row.reference != ident and '7,50' in row.content


def test_more_files_than_a_project_holds_are_said_once_with_their_names(ablage, folder):
    handler, sessions, _, _ = ablage
    project_file(handler, sessions, folder)
    for index in range(30):
        path = folder / 'Projekte' / 'Café' / f'n{index:02d}.txt'
        path.write_bytes(f'inhalt {index}\n'.encode())
        old(path)
    notices = scan.scan(handler)
    assert len(source(sessions)) == 24
    assert texts(notices)[0].startswith('7 Dateien bleiben nur im Ordner: „n23.txt“, „n24.txt“')
    assert 'und 2 weitere. Im Projekt „Café“ ist kein Platz mehr' in texts(notices)[0]
    assert texts(notices)[1] == '23 neue Dateien im Projekt „Café“.'
    assert not any('rate limit' in text for text in texts(notices))
    assert not any(key.startswith('projekte/café/n2') for key in scan._memory()['liegen'])  # tried again later
    assert scan.scan(handler) == []


def test_a_placeholder_of_a_cloud_folder_is_not_read_to_find_a_file(ablage, folder, monkeypatch):
    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder)
    lying.unlink()
    scan.scan(handler)
    (folder / 'Chats').mkdir(exist_ok=True)
    (folder / 'Chats' / 'wolke.csv').write_bytes(b'#' * len(KASSE))
    monkeypatch.setattr(cloud, 'online_only', lambda info: True)
    read = []
    monkeypatch.setattr(store, '_sha', lambda path: read.append(path) or '')
    assert relink.missing(ident)['found'] == [] and read == []


def test_a_folder_seen_only_in_part_makes_nothing_missing(ablage, folder, monkeypatch):
    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder)
    (folder / 'Zzz').mkdir()
    for index in range(30):
        (folder / 'Zzz' / f'f{index}.txt').write_bytes(b'x')
    monkeypatch.setattr(scan, 'WALK_LIMIT', 20)
    scan.scan(handler)
    assert store.entry(store.UPLOAD, ident)['state'] == store.DA
    monkeypatch.setattr(scan, 'WALK_LIMIT', 100_000)
    real = os.scandir

    def away(path):
        raise OSError('Laufwerk weg')

    monkeypatch.setattr(scan.os, 'scandir', away)
    scan.scan(handler)
    monkeypatch.setattr(scan.os, 'scandir', real)
    assert store.entry(store.UPLOAD, ident)['state'] == store.DA and lying.exists()


def test_a_deeper_folder_the_person_made_is_kept(ablage, folder):
    handler, sessions, _, _ = ablage
    project_file(handler, sessions, folder)
    deep = folder / 'Projekte' / 'Café' / 'A' / 'B'
    deep.mkdir(parents=True)
    (deep / 'tief.txt').write_bytes(b'tief\n')
    old(deep / 'tief.txt')
    assert texts(scan.scan(handler)) == ['„tief.txt“ ist jetzt im Projekt „Café“.']
    uploads.follow_project(OWNER, 'Café')
    store.wait()
    assert 'Projekte/Café/A/B/tief.txt' in files_below(folder)


def test_opening_the_files_does_not_wait_for_a_long_look(ablage, folder, monkeypatch):
    import threading
    import time

    handler, sessions, _, _ = ablage
    project_file(handler, sessions, folder)
    go = threading.Event()
    real = scan._look
    monkeypatch.setattr(scan, '_look', lambda *args: go.wait(10) and real(*args))
    started = time.monotonic()
    assert scan.soon(handler, wait=0.2) is False
    assert time.monotonic() - started < 2
    go.set()
    store.wait()


@pytest.mark.parametrize('mit_chat', [True, False])
def test_a_file_changed_in_the_folder_is_read_anew_by_every_project_that_names_it(ablage, folder, mit_chat):
    # Original und Kopie nennen dieselbe Datei (Vorhaben kopieren); ein Chat nennt sie vielleicht auch.
    handler, sessions, _, _ = ablage
    ident, lying = project_file(handler, sessions, folder)
    add_file(handler, sessions, ident, 'Café – Februar')
    if mit_chat:
        chat(sessions, ident)
    assert len(source(sessions, ident)) == 2
    lying.write_bytes(CSV_B + b'3.12.;1,00\n')
    assert texts(scan.scan(handler))[0] == '„kasse.csv“ wurde geändert. MyAI hat die Datei neu gelesen.'
    rows = source(sessions)
    assert len(rows) == 2
    assert all('1,00' in row.content for row in rows), 'jedes Projekt hat den neuen Text'
    assert len({row.reference for row in rows}) == 1, 'beide nennen dieselbe (neue) Datei'
    # Nichts Zweites entsteht, wenn nichts mehr geändert wird.
    assert scan.scan(handler) == []
