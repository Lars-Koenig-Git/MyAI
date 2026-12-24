"""Ablage: a project file changed in the MyAI-Ordner of one PC arrives on the other PC as the same file in its new
version, at the same place; the one before stays in MyAI as the earlier version. A file the person changed on the
other PC meanwhile is never written over. Both PCs go through the real device sync (project records, file bytes)."""

from io import BytesIO
import re

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from starlette.datastructures import UploadFile

from myai import project_sources as sources
from myai.app import device_project_records as records
from myai.app.device_attachment_refs import record_attachment_refs
from myai.app.device_upload_store import DeviceUploadStore
from myai.base.database import Base, Project, ProjectSource
from myai.engine.upload_handler import UploadHandler
from myai.library import scan, store
from test_library_scan import CSV_B, KASSE, OWNER, ablage, folder, project_file  # noqa: F401
from test_library_store import files_below


@pytest.fixture
def other_pc(tmp_path):
    """The first PC: its own profile and attachment store, no MyAI-Ordner here (what it does in its folder is the
    Ablage's own tests); what it changes travels through the device sync."""
    root = tmp_path / 'pc1'
    root.mkdir()
    engine = create_engine(f'sqlite:///{root / "profile.sqlite"}')
    Base.metadata.create_all(engine)
    handler = UploadHandler(str(root), str(root / 'uploads'))
    handler.file_detector = None
    yield sessionmaker(bind=engine, expire_on_commit=False), handler
    engine.dispose()


def _record(sessions):
    with sessions() as db:
        [record] = records.export_with_blocked(db, OWNER, limit=10)[0]
    return record


def _saved_again_on_the_first_pc(ablage, other_pc, data):
    """Once more a new version of kasse.csv on the first PC, through the device sync to this one."""
    handler, sessions, _, _ = ablage
    first, first_handler = other_pc
    new = first_handler.save_upload(UploadFile(BytesIO(data), filename='kasse.csv'), 'test', owner=OWNER)['id']
    with first.begin() as db:
        sources.take_version(db.query(ProjectSource).one(), new, sources.file_values(first_handler, OWNER, new))
    incoming = _record(first)
    with sessions.begin() as db:
        assert records.apply_change(db, OWNER, _record(sessions), incoming)
    store.wait()
    assert DeviceUploadStore(handler).import_file(OWNER, record_attachment_refs(incoming)[new], data)
    store.wait()
    return new


def _changed_on_the_first_pc(ablage, other_pc, edit_here=None):
    """The project with kasse.csv on both PCs; on the first one the person saves a new version of it, which travels
    to this PC – first the project, then the file's bytes. ``edit_here``: what the person saved on this PC first."""
    handler, sessions, _, _ = ablage
    first, first_handler = other_pc
    here = _record(sessions)
    with first.begin() as db:
        assert records.apply_change(db, OWNER, None, here)
    old = here['values']['sources'][0]['reference']
    ref = record_attachment_refs(here)[old]
    assert DeviceUploadStore(first_handler).import_file(OWNER, ref, KASSE)
    # On the first PC: the file was saved anew in its folder; the project reads the new version.
    stored = first_handler.save_upload(UploadFile(BytesIO(CSV_B), filename='kasse.csv'), 'test', owner=OWNER)
    new = stored['id']
    values = sources.file_values(first_handler, OWNER, new)
    with first.begin() as db:
        source = db.query(ProjectSource).one()
        sources.take_version(source, new, values)
    if edit_here is not None:
        edit_here()
    incoming = _record(first)
    with sessions.begin() as db:
        assert records.apply_change(db, OWNER, _record(sessions), incoming)
    store.wait()
    assert DeviceUploadStore(handler).import_file(OWNER, record_attachment_refs(incoming)[new], CSV_B)
    store.wait()
    return old, new


def test_the_new_version_takes_the_files_place_and_the_old_one_stays_as_the_earlier(ablage, folder, other_pc):
    from myai import project_workspace as shelf

    handler, sessions, _, _ = ablage
    project_file(handler, sessions, folder)
    old, new = _changed_on_the_first_pc(ablage, other_pc)
    assert files_below(folder) == ['Projekte/Café/kasse.csv']  # no „kasse (2).csv“ beside it
    assert (folder / 'Projekte' / 'Café' / 'kasse.csv').read_bytes() == CSV_B
    assert (
        store.entry(store.UPLOAD, new)['path'] == 'Projekte/Café/kasse.csv' and store.entry(store.UPLOAD, old) is None
    )
    assert open(handler.get_upload_info(old)['path'], 'rb').read() == KASSE  # kept in MyAI
    with sessions() as db:
        project = db.query(Project).one()
        (item,) = shelf.listing(db, OWNER, project)['files']
    assert item['upload'] == new and item['earlier']['upload'] == old
    assert item['earlier']['version']['title'] == 'kasse.csv · Frühere Fassung'
    assert re.fullmatch(r'Frühere Fassung vom \d{1,2}\.\d{1,2}\., \d\d:\d\d', item['earlier']['version']['line'])
    assert [notice['text'] for notice in scan.take(project.id)] == [
        '„kasse.csv“ kam in einer neueren Fassung von deinem anderen Gerät. Die bisherige öffnest du über '
        '„⋯ → Frühere Fassung öffnen“.'
    ]
    # Synced again: the earlier version stays.
    with sessions.begin() as db:
        assert records.apply_change(db, OWNER, _record(sessions), _record(other_pc[0]))
    with sessions() as db:
        (item,) = shelf.listing(db, OWNER, db.query(Project).one())['files']
    assert item['earlier']['upload'] == old


def test_a_file_the_person_changed_here_is_never_written_over(ablage, folder, other_pc):
    handler, sessions, _, _ = ablage
    _, lying = project_file(handler, sessions, folder)
    old, new = _changed_on_the_first_pc(ablage, other_pc, edit_here=lambda: lying.write_bytes(b'meine Fassung\n'))
    assert lying.read_bytes() == b'meine Fassung\n'
    assert (folder / 'Projekte' / 'Café' / 'kasse (2).csv').read_bytes() == CSV_B
    with sessions() as db:
        project = db.query(Project).one().id
    assert [notice['text'] for notice in scan.take(project)] == [
        '„kasse.csv“ kam in einer neueren Fassung von deinem anderen Gerät. Weil du die Datei hier geändert hast, '
        'liegt die neue daneben: „kasse (2).csv“. MyAI nutzt ab jetzt „kasse (2).csv“, deine Fassung bleibt im Ordner.'
    ]


def _released(handler, ident):
    info = handler.get_upload_info(ident)
    return info is None or handler.RELEASED in info


def test_only_the_newest_earlier_version_stays_the_others_are_released(ablage, folder, other_pc):
    from myai.base.database import ProjectFileVersion

    handler, sessions, _, _ = ablage
    project_file(handler, sessions, folder)
    first, second = _changed_on_the_first_pc(ablage, other_pc)
    third = _saved_again_on_the_first_pc(ablage, other_pc, b'Datum;Betrag\n5.12.;7,00\n')
    assert files_below(folder) == ['Projekte/Café/kasse.csv']
    with sessions() as db:
        assert [row.upload for row in db.query(ProjectFileVersion)] == [second]
        assert db.query(ProjectSource).one().reference == third
    assert _released(handler, first) and not _released(handler, second)


def test_the_earlier_version_goes_with_its_file_or_project(ablage, folder, other_pc):
    from myai import project_items

    handler, sessions, _, _ = ablage
    project_file(handler, sessions, folder)
    old, new = _changed_on_the_first_pc(ablage, other_pc)
    # Deleting the project releases it like the project's files.
    with sessions() as db:
        name = db.query(Project).one().name
    with sessions.begin() as db:
        project_items.remove(db, OWNER, name)
    store.wait()
    assert _released(handler, old)


def test_all_files_cleared_takes_the_earlier_versions_too(ablage, folder, other_pc):
    from myai import data_clear

    handler, sessions, _, _ = ablage
    project_file(handler, sessions, folder)
    old, new = _changed_on_the_first_pc(ablage, other_pc)
    data_clear.clear_attachments(OWNER, sessions=sessions, upload_handler=handler)
    store.wait()
    assert _released(handler, old) and _released(handler, new)  # gone, or noted for tidying once their day is over


def test_a_file_open_in_a_program_keeps_its_place_and_the_new_version_waits(ablage, folder, other_pc, monkeypatch):
    """Windows: the earlier version is open in a program, so it cannot leave the folder. It stays, row and all; the
    new version waits in MyAI and takes the place at the next look – never two „kasse.csv“, never „(2)“."""
    from pathlib import Path

    handler, sessions, _, _ = ablage
    _, lying = project_file(handler, sessions, folder)
    unlink = Path.unlink

    def in_use(self, missing_ok=False):
        if self == lying:
            raise PermissionError(13, 'in use')
        return unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, 'unlink', in_use)
    old, new = _changed_on_the_first_pc(ablage, other_pc)
    assert files_below(folder) == ['Projekte/Café/kasse.csv'] and lying.read_bytes() == KASSE
    assert (
        store.entry(store.UPLOAD, old)['state'] == store.DA and store.entry(store.UPLOAD, new)['state'] == store.WARTET
    )
    scan.scan(handler)
    store.wait()
    assert files_below(folder) == ['Projekte/Café/kasse.csv']  # still open: nothing new as a project file
    with sessions() as db:
        assert [source.reference for source in db.query(ProjectSource)] == [new]
    monkeypatch.setattr(Path, 'unlink', unlink)  # closed in the program
    scan.scan(handler)
    store.wait()
    assert files_below(folder) == ['Projekte/Café/kasse.csv'] and lying.read_bytes() == CSV_B
    assert store.entry(store.UPLOAD, new)['state'] == store.DA and store.entry(store.UPLOAD, old) is None


def test_back_to_the_version_before_keeps_the_other_as_the_earlier(ablage, folder, other_pc):
    from myai.base.database import ProjectFileVersion

    handler, sessions, _, _ = ablage
    first, first_handler = other_pc
    project_file(handler, sessions, folder)
    old, new = _changed_on_the_first_pc(ablage, other_pc)
    with first.begin() as db:
        sources.take_version(db.query(ProjectSource).one(), old, sources.file_values(first_handler, OWNER, old))
    with first() as db:
        assert [row.upload for row in db.query(ProjectFileVersion)] == [new]
    with sessions.begin() as db:
        assert records.apply_change(db, OWNER, _record(sessions), _record(first))
    store.wait()
    with sessions() as db:
        assert [row.upload for row in db.query(ProjectFileVersion)] == [new]
