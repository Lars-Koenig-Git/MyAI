"""Ablage Teil C: große Tabellen als ganze Datei im MyAI-Ordner.

Mit einem gewählten MyAI-Ordner liegt eine große Tabelle als ``Projekte/Café/kasse.csv`` ganz im Projektordner; ihre
Teile in MyAI gehen. Außen geändert sagt die Tabelle „wurde geändert“; „Daten aktualisieren“ nimmt die neue Fassung,
nie von selbst, und lässt die Datei der Person, wie sie ist. „Entfernen“ nimmt sie aus dem Ordner (zurück in MyAI,
geschützt), „Rückgängig“ legt sie wieder hinein. Nur erfundene Daten; „groß“ hier schon ab 64 KB.
"""

from datetime import date, timedelta
import hashlib
import re

import pytest

from test_assistant_credentials import database  # noqa: F401
from tables_welt import _cmd, tables, world  # noqa: F401
from test_table_files import _copies, _listed, _opened, _send, place  # noqa: F401
from test_table_jobs import fresh_jobs  # noqa: F401
from test_table_update import _preview, _rows, _take, _tables
from myai import assistant
from myai.app import guard
from myai.base.database import LibraryFile, ProjectTableCopy
from myai.engine import constants
from myai.engine.upload_handler import UploadHandler
from myai.library import place as ablage, store as library, uploads
from myai.tables import files, store as table_store


@pytest.fixture
def ordner(place, tmp_path, monkeypatch):  # noqa: F811
    """Ein gewählter MyAI-Ordner für Alice, die das Gerät verwaltet; groß ist eine Datei hier ab 64 KB."""
    monkeypatch.setattr(files, 'LARGE_BYTES', 64 * 1024)
    monkeypatch.setattr(files, 'PART_BYTES', 32 * 1024)
    LibraryFile.__table__.create(assistant.SessionLocal().get_bind(), checkfirst=True)
    data = tmp_path / 'data'
    data.mkdir()
    monkeypatch.setattr(constants, 'DATA_DIR', str(data))
    ablage.forget_cached()
    target = tmp_path / 'home' / 'Dokumente' / 'MyAI'
    target.mkdir(parents=True)
    mark = ablage.new_mark()
    ablage.write_mark(target, mark)
    ablage.save(ablage.Place(ablage.FOLDER, target, mark))
    monkeypatch.setitem(uploads._keeper, 'account', lambda: 'alice')
    yield target
    library.wait()
    ablage.forget_cached()
    guard.library_folders()


@pytest.fixture
def echt(world, place, ordner, tmp_path, monkeypatch):
    """Der echte Speicher der Anhänge, der die Ablage fragt: kleine Tabellen liegen dann ganz im Projektordner."""
    handler = UploadHandler(str(tmp_path / 'data'), str(tmp_path / 'data' / 'uploads'))
    handler.file_detector = None
    uploads.connect(handler, account=lambda: 'alice')
    world.app.state.upload_handler = handler
    table_store.use_uploads(handler)
    monkeypatch.setattr('myai.engine.tool_utils._upload_handler', handler)
    yield handler
    library.wait()


def _kasse(days=50, extra=()):
    """Eine Café-Kasse über ``days`` Tage, gut 64 KB: groß in diesem Test."""
    start = date(2026, 11, 1)
    rows = [(start + timedelta(days=day), f'B{day}-{n}', 250 + n * 10) for day in range(days) for n in range(30)]
    data = _rows([*rows, *extra])
    assert len(data) > files.LARGE_BYTES
    return data


def _store_id(revision):
    return _copies()[revision].removeprefix('store:')


def test_a_large_table_lies_whole_in_the_project_folder_and_a_change_outside_waits_for_daten_aktualisieren(
    world, place, ordner
):
    data = _kasse()
    sent = _send(world, place.project, 'kasse.csv', data).json()
    assert sent['large']
    library.wait()
    datei = ordner / 'Projekte' / 'Café' / 'kasse.csv'
    assert datei.read_bytes() == data  # eine ganze Datei unter ihrem Namen
    store_id = _store_id(sent['revision'])
    assert not (files.folder() / store_id).exists()  # die Teile in MyAI sind weg
    alt = _opened(world, place.project, sent['upload'])['access']
    assert _tables(world, place)[alt]['geaendert'] is False

    # Außen geändert: die Tabelle bleibt, wie sie war, und sagt es; nichts geschieht von selbst.
    neu_data = _kasse(extra=[(date(2026, 12, 24), 'X1', 990)])
    datei.write_bytes(neu_data)
    assert _tables(world, place)[alt]['geaendert'] is True
    assert datei.read_bytes() == neu_data
    # Unter „Dateien“ wieder angetippt öffnet sie sich, wie sie war (die Aufbereitung bleibt), statt zu scheitern.
    assert _opened(world, place.project, sent['upload'])['revision'] == sent['revision']

    # „Daten aktualisieren“: die geänderte Datei wird die neue Fassung, mit Vorschau wie jede neue Datei.
    answer = _cmd(world, place.project, 'aktualisieren-aus-ordner', {'tabelle': alt})
    assert answer.status_code == 200, answer.text
    gekommen = answer.json()['output']
    assert gekommen['name'] == 'kasse.csv'  # dieselbe Datei in neuer Fassung, keine zweite
    neu = _opened(world, place.project, gekommen['upload'])['access']
    shown = _preview(world, place, alt, neu)
    assert any(zeile['was'] == 'Zeitraum' for zeile in shown['zeilen'])
    taken = _take(world, place, alt, neu, shown)
    assert taken.status_code == 200, taken.text
    library.wait()
    assert library.entry(files.LIBRARY_KIND, store_id)['sha256'] == hashlib.sha256(neu_data).hexdigest()
    listed = _tables(world, place)
    assert listed[alt]['ersetzt'] is True and listed[neu]['geaendert'] is False
    # Geöffnet nennt sie sich wie eine frühere Projektdatei (project_workspace.earlier_words).
    assert listed[alt]['frueher']['title'] == 'kasse.csv · Frühere Fassung' and 'frueher' not in listed[neu]
    assert re.fullmatch(r'Frühere Fassung vom \d{1,2}\.\d{1,2}\., \d\d:\d\d', listed[alt]['frueher']['line'])
    assert datei.read_bytes() == neu_data  # die Datei der Person bleibt, wie sie ist
    [zeile] = _listed(world, place.project)  # eine Datei, die frühere Fassung dahinter
    assert zeile['title'] == 'kasse.csv' and zeile['earlier']['note'].startswith('Frühere Fassung')

    # „Rückgängig“: die alte Tabelle gilt wieder und sagt wieder „geändert“; die Datei bleibt liegen.
    undone = _cmd(world, place.project, 'aktualisierung', {'aktion': 'verwerfen', 'alt': alt, 'neu': neu})
    assert undone.status_code == 200, undone.text
    library.wait()
    assert datei.read_bytes() == neu_data
    assert _tables(world, place)[alt]['geaendert'] is True


def test_cancel_before_taking_leaves_the_persons_file_and_the_old_table_says_changed(world, place, ordner):
    sent = _send(world, place.project, 'kasse.csv', _kasse()).json()
    library.wait()
    alt = _opened(world, place.project, sent['upload'])['access']
    datei = ordner / 'Projekte' / 'Café' / 'kasse.csv'
    neu_data = _kasse(days=51)
    datei.write_bytes(neu_data)
    gekommen = _cmd(world, place.project, 'aktualisieren-aus-ordner', {'tabelle': alt}).json()['output']
    neu = _opened(world, place.project, gekommen['upload'])['access']
    _preview(world, place, alt, neu)
    cancelled = _cmd(world, place.project, 'aktualisierung', {'aktion': 'verwerfen', 'alt': alt, 'neu': neu})
    assert cancelled.status_code == 200, cancelled.text
    library.wait()
    assert datei.read_bytes() == neu_data
    assert [item['geaendert'] for item in _tables(world, place).values()] == [True]
    assert library.entry(files.LIBRARY_KIND, _store_id(sent['revision']))['sha256'] == sent['revision']


def test_an_unchanged_file_is_not_taken_twice_and_a_missing_one_says_so(world, place, ordner):
    sent = _send(world, place.project, 'kasse.csv', _kasse()).json()
    library.wait()
    alt = _opened(world, place.project, sent['upload'])['access']
    same = _cmd(world, place.project, 'aktualisieren-aus-ordner', {'tabelle': alt})
    assert same.status_code == 409 and same.json()['detail'] == 'Die Datei ist unverändert.'
    (ordner / 'Projekte' / 'Café' / 'kasse.csv').unlink()
    assert _tables(world, place)[alt]['geaendert'] is False
    gone = _cmd(world, place.project, 'aktualisieren-aus-ordner', {'tabelle': alt})
    assert gone.status_code == 404 and 'fehlt in deinem MyAI-Ordner' in gone.json()['detail']


def test_removing_takes_the_file_out_of_the_folder_into_myai_and_undo_puts_it_back(world, place, ordner):
    data = _kasse()
    sent = _send(world, place.project, 'kasse.csv', data).json()
    library.wait()
    datei = ordner / 'Projekte' / 'Café' / 'kasse.csv'
    store_id = _store_id(sent['revision'])
    assert datei.is_file()
    removed = world.client.delete(f'/api/projects/{place.project}/tables/{sent["revision"]}')
    assert removed.status_code == 200, removed.text
    library.wait()
    assert not datei.exists() and not (ordner / 'Projekte').exists()  # der Ordner räumt auf, was MyAI leerte
    parts = sorted((files.folder() / store_id).iterdir())
    assert len(parts) == -(-len(data) // files.PART_BYTES)
    assert files.Original(parts=parts, size=len(data)).whole() == data  # zurück in MyAI, ganz
    restored = world.client.post(f'/api/projects/{place.project}/tables/{sent["revision"]}/restore')
    assert restored.status_code == 200, restored.text
    library.wait()
    assert datei.read_bytes() == data and not (files.folder() / store_id).exists()


def test_a_normal_table_file_is_named_for_its_project_folder(world, place, ordner):
    small = _rows([(date(2026, 12, 7), 'A', 350)])
    sent = _send(world, place.project, 'klein.csv', small).json()
    assert not sent['large']
    upload_id = _copies()[sent['revision']].removeprefix('upload:')
    with assistant.SessionLocal() as db:
        assert files._named(db, 'alice') == {upload_id: ('Projekte', 'Café', 'klein.csv')}
        assert files._named(db, 'bob') == {}
    world.client.delete(f'/api/projects/{place.project}/tables/{sent["revision"]}')
    with assistant.SessionLocal() as db:
        assert files._named(db, 'alice') == {}  # entfernt: kein Platz mehr im Projektordner


def test_only_in_myai_keeps_the_parts_and_reads_them(world, place, tmp_path, monkeypatch):
    """„Nur in MyAI“: wie bisher in Teilen in MyAI (geschützt im geschützten Profil, siehe R2), nichts im Ordner."""
    monkeypatch.setattr(files, 'LARGE_BYTES', 64 * 1024)
    monkeypatch.setattr(files, 'PART_BYTES', 32 * 1024)
    LibraryFile.__table__.create(assistant.SessionLocal().get_bind(), checkfirst=True)
    data_dir = tmp_path / 'data'
    data_dir.mkdir()
    monkeypatch.setattr(constants, 'DATA_DIR', str(data_dir))
    ablage.forget_cached()
    ablage.save(ablage.Place(ablage.INTERNAL))
    try:
        data = _kasse()
        sent = _send(world, place.project, 'kasse.csv', data).json()
        library.wait()
        store_id = _store_id(sent['revision'])
        assert len(list((files.folder() / store_id).iterdir())) == -(-len(data) // files.PART_BYTES)
        assert library.entry(files.LIBRARY_KIND, store_id) is None
        assert files.read('alice', sent['revision'], place.uploads).whole() == data
    finally:
        ablage.forget_cached()


def test_a_file_moved_outside_myai_is_followed_and_one_put_back_is_found_by_its_content(world, place, ordner):
    """Außen verschoben und umbenannt folgt MyAI der Datei beim nächsten Durchsehen. Fehlt sie und liegt danach
    wieder im Ordner, sucht „Datei zuordnen“ zuerst selbst an ihrem Inhalt; erst „Übernehmen“ nimmt sie, dort, wo
    sie jetzt liegt. Nichts wird neu hingelegt."""
    data = _kasse()
    sent = _send(world, place.project, 'kasse.csv', data).json()
    library.wait()
    datei = ordner / 'Projekte' / 'Café' / 'kasse.csv'
    (ordner / 'Projekte' / 'Café' / 'Alt').mkdir()
    verschoben = ordner / 'Projekte' / 'Café' / 'Alt' / 'kasse alt.csv'
    datei.rename(verschoben)
    (ordner / 'Projekte' / 'anders.csv').write_bytes(_kasse(days=51))  # gleicher Name, anderer Inhalt: zählt nicht
    assert [item['state'] for item in _listed(world, place.project)] == ['here']
    pfad = 'Projekte/Café/Alt/kasse alt.csv'
    assert library.entry(files.LIBRARY_KIND, _store_id(sent['revision']))['path'] == pfad
    # Sagte die Tabelle eben noch „fehlt“, nennt „Datei zuordnen“ den Ort, an den MyAI ihr gefolgt ist.
    found = _cmd(world, place.project, 'datei-zuordnen', {'datei': sent['upload']})
    assert found.status_code == 200 and found.json()['output'] == {'gefunden': pfad}
    assert _opened(world, place.project, sent['upload'])['revision'] == sent['revision']

    zurueck = ordner.parent / 'kasse.csv'
    verschoben.rename(zurueck)  # aus dem MyAI-Ordner hinaus: fehlt
    assert [item['state'] for item in _listed(world, place.project)] == ['missing']
    stand = _cmd(world, place.project, 'datei-stand', {'datei': sent['upload']}).json()['output']
    assert stand == {'zustand': 'missing', 'satz': 'Fehlt in deinem MyAI-Ordner.'}
    zurueck.rename(verschoben)  # wieder hineingelegt, noch vor dem nächsten Durchsehen
    found = _cmd(world, place.project, 'datei-zuordnen', {'datei': sent['upload']})
    assert found.status_code == 200 and found.json()['output'] == {'gefunden': pfad}
    wrong = _cmd(world, place.project, 'datei-zuordnen', {'datei': sent['upload'], 'pfad': 'Projekte/anders.csv'})
    assert wrong.status_code == 409 and 'liegt dort nicht mehr' in wrong.json()['detail']
    taken = _cmd(world, place.project, 'datei-zuordnen', {'datei': sent['upload'], 'pfad': pfad})
    assert taken.status_code == 200 and taken.json()['output'] == {'upload': sent['upload'], 'name': 'kasse.csv'}
    library.wait()
    assert [item['state'] for item in _listed(world, place.project)] == ['here']
    assert library.entry(files.LIBRARY_KIND, _store_id(sent['revision']))['path'] == pfad
    assert _opened(world, place.project, sent['upload'])['revision'] == sent['revision']
    assert not datei.exists()


def test_a_file_left_out_of_a_backup_is_found_in_the_folder_and_nothing_is_written(world, place, ordner):
    data = _kasse()
    sent = _send(world, place.project, 'kasse.csv', data).json()
    library.wait()
    datei = ordner / 'Projekte' / 'Café' / 'kasse.csv'
    with assistant.SessionLocal.begin() as db:  # wie nach einer Rücksicherung ohne die große Datei
        db.query(ProjectTableCopy).delete()
        db.query(LibraryFile).delete()
        db.add(ProjectTableCopy(owner='alice', revision=sent['revision'], place='', size=len(data), absent=True))
    assert [item['state'] for item in _listed(world, place.project)] == ['omitted']
    found = _cmd(world, place.project, 'datei-zuordnen', {'datei': sent['upload']}).json()['output']
    assert found == {'gefunden': 'Projekte/Café/kasse.csv'}
    taken = _cmd(world, place.project, 'datei-zuordnen', {'datei': sent['upload'], 'pfad': found['gefunden']})
    assert taken.status_code == 200, taken.text
    library.wait()
    assert [item['state'] for item in _listed(world, place.project)] == ['here']
    assert _opened(world, place.project, sent['upload'])['revision'] == sent['revision']
    assert datei.read_bytes() == data and not (files.folder() / _store_id(sent['revision'])).exists()


def test_a_read_from_the_parts_goes_on_from_the_folder_when_the_ablage_filed_the_file_meanwhile(world, place, ordner):
    """Gleich nach dem Hochladen liest das Öffnen die Teile, während die Ablage die Datei in den Ordner legt und die
    Teile wegnimmt: das Lesen geht mit denselben Bytes aus der Datei im Ordner weiter."""
    data = _kasse()
    sent = _send(world, place.project, 'kasse.csv', data).json()
    library.wait()
    parts = files._parts_of(_store_id(sent['revision']), len(data))
    assert not any(path.exists() for path in parts)
    reading = files.Original(parts=parts, size=len(data))
    assert reading.revision == sent['revision']
    assert reading.file().read() == data


def _klein(*extra):
    return _rows([(date(2026, 12, 7), 'A', 350), *extra])


def test_a_small_table_changed_outside_says_so_and_daten_aktualisieren_keeps_its_name(world, place, echt, ordner):
    """Kleine Tabellen wie große: außen geändert öffnet sie sich wie vorher und sagt es; „Übernehmen“ nimmt die Datei
    als neue Fassung desselben Namens, „Rückgängig“ lässt sie liegen und die alte sagt wieder „geändert“."""
    sent = _send(world, place.project, 'klein.csv', _klein()).json()
    assert not sent['large']
    library.wait()
    datei = ordner / 'Projekte' / 'Café' / 'klein.csv'
    assert datei.read_bytes() == _klein()
    alt = _opened(world, place.project, sent['upload'])['access']
    assert _tables(world, place)[alt]['geaendert'] is False

    neu_data = _klein((date(2026, 12, 8), 'B', 420))
    datei.write_bytes(neu_data)
    assert _tables(world, place)[alt]['geaendert'] is True
    assert _opened(world, place.project, sent['upload'])['revision'] == sent['revision']

    gekommen = _cmd(world, place.project, 'aktualisieren-aus-ordner', {'tabelle': alt}).json()['output']
    assert gekommen['name'] == 'klein.csv'
    neu = _opened(world, place.project, gekommen['upload'])['access']
    taken = _take(world, place, alt, neu, _preview(world, place, alt, neu))
    assert taken.status_code == 200, taken.text
    library.wait()
    listed = _tables(world, place)
    assert listed[alt]['ersetzt'] is True and listed[neu]['geaendert'] is False
    assert datei.read_bytes() == neu_data

    neue_fassung = gekommen['upload'].removeprefix('file:')
    anhang = _copies()[neue_fassung].removeprefix('upload:')
    undone = _cmd(world, place.project, 'aktualisierung', {'aktion': 'verwerfen', 'alt': alt, 'neu': neu})
    assert undone.status_code == 200, undone.text
    library.wait()
    assert datei.read_bytes() == neu_data
    assert _tables(world, place)[alt]['geaendert'] is True
    # Die neue Fassung hat keine eigenen Bytes mehr: ihre Kopie und ihr Anhang gehen gleich, nichts nennt sie.
    assert neue_fassung not in _copies() and ('alice', {anhang}) in place.removed
    assert [(item['title'], item['earlier']) for item in _listed(world, place.project)] == [('klein.csv', None)]


def test_cancelling_a_small_update_from_the_folder_leaves_the_persons_file(world, place, echt, ordner):
    sent = _send(world, place.project, 'klein.csv', _klein()).json()
    library.wait()
    alt = _opened(world, place.project, sent['upload'])['access']
    datei = ordner / 'Projekte' / 'Café' / 'klein.csv'
    neu_data = _klein((date(2026, 12, 9), 'C', 120))
    datei.write_bytes(neu_data)
    gekommen = _cmd(world, place.project, 'aktualisieren-aus-ordner', {'tabelle': alt}).json()['output']
    neu = _opened(world, place.project, gekommen['upload'])['access']
    _preview(world, place, alt, neu)
    library.wait()
    cancelled = _cmd(world, place.project, 'aktualisierung', {'aktion': 'verwerfen', 'alt': alt, 'neu': neu})
    assert cancelled.status_code == 200, cancelled.text
    library.wait()
    assert datei.read_bytes() == neu_data
    assert [item['geaendert'] for item in _tables(world, place).values()] == [True]


# ---------------------------------------------------------------- Prüfbefunde (unabhängige Prüfung von C)


def _entfernen(world, place, revision):
    removed = world.client.delete(f'/api/projects/{place.project}/tables/{revision}')
    assert removed.status_code == 200, removed.text
    library.wait()


def _zurueck(world, place, revision):
    restored = world.client.post(f'/api/projects/{place.project}/tables/{revision}/restore')
    assert restored.status_code == 200, restored.text
    library.wait()


def test_b1_a_large_file_gone_outside_stays_missing_through_remove_and_undo_and_heals(world, place, ordner):
    """Befund 1: außen gelöscht → Entfernen → Rückgängig: „Fehlt in deinem MyAI-Ordner.“ statt einer Fassung ohne
    Bytes; dieselbe Datei wieder hochgeladen heilt sie."""
    data = _kasse()
    sent = _send(world, place.project, 'kasse.csv', data).json()
    library.wait()
    (ordner / 'Projekte' / 'Café' / 'kasse.csv').unlink()
    _entfernen(world, place, sent['revision'])
    _zurueck(world, place, sent['revision'])
    [zeile] = _listed(world, place.project)
    assert (zeile['state'], zeile['note']) == ('missing', 'Fehlt in deinem MyAI-Ordner.')
    again = _send(world, place.project, 'kasse.csv', data)
    assert again.status_code == 200, again.text
    library.wait()
    assert [item['state'] for item in _listed(world, place.project)] == ['here']
    assert _opened(world, place.project, sent['upload'])['revision'] == sent['revision']


def test_b1_a_large_file_changed_outside_survives_remove_and_undo_says_why(world, place, ordner):
    """Entfernt, nachdem die Datei außen geändert wurde: ihr alter Inhalt ist nirgends mehr. „Rückgängig“ sagt es,
    statt eine Fassung ohne Bytes zurückzuholen; die Datei der Person bleibt und lässt sich neu hochladen."""
    data = _kasse()
    sent = _send(world, place.project, 'kasse.csv', data).json()
    library.wait()
    datei = ordner / 'Projekte' / 'Café' / 'kasse.csv'
    neu_data = _kasse(days=51)
    datei.write_bytes(neu_data)
    _entfernen(world, place, sent['revision'])
    assert datei.read_bytes() == neu_data  # die Fassung der Person bleibt im Ordner
    restored = world.client.post(f'/api/projects/{place.project}/tables/{sent["revision"]}/restore')
    assert restored.status_code == 410 and 'außerhalb von MyAI geändert' in restored.json()['detail']
    again = _send(world, place.project, 'kasse.csv', neu_data).json()
    library.wait()
    assert again['name'] == 'kasse.csv' and datei.read_bytes() == neu_data
    assert _opened(world, place.project, again['upload'])['revision'] == again['revision']


def test_b1_moving_to_only_in_myai_with_a_missing_file_says_so_and_heals(world, place, echt, ordner):
    from myai.library import move

    data = _kasse()
    _send(world, place.project, 'kasse.csv', data)
    library.wait()
    (ordner / 'Projekte' / 'Café' / 'kasse.csv').unlink()
    job = move.start(echt, folder=None)
    if job.thread is not None:
        job.thread.join(10)
    library.wait()
    assert ablage.current().folder is None
    [zeile] = _listed(world, place.project)
    assert (zeile['state'], zeile['note']) == ('missing', 'Die Datei fehlt auf diesem PC.')
    assert _send(world, place.project, 'kasse.csv', data).status_code == 200
    assert [item['state'] for item in _listed(world, place.project)] == ['here']


def test_b2_a_folder_that_is_away_makes_nothing_missing_and_an_upload_keeps_its_row(world, place, ordner):
    data = _kasse()
    sent = _send(world, place.project, 'kasse.csv', data).json()
    library.wait()
    store_id = _store_id(sent['revision'])
    weg = ordner.parent / 'weg'
    ordner.rename(weg)
    try:
        assert ablage.status()[0] == ablage.AWAY
        assert [item['state'] for item in _listed(world, place.project)] == ['here']
        again = _send(world, place.project, 'kasse.csv', data)
        assert again.status_code == 200, again.text
        library.wait()
        assert library.entry(files.LIBRARY_KIND, store_id) is not None
        assert _copies()[sent['revision']] == 'store:' + store_id
    finally:
        weg.rename(ordner)


def test_b3_a_renamed_project_takes_its_large_file_to_its_new_folder(world, place, echt, ordner):
    from myai.base.database import Project

    sent = _send(world, place.project, 'kasse.csv', _kasse()).json()
    library.wait()
    with assistant.SessionLocal.begin() as db:
        db.get(Project, place.project).name = 'Bar'
    uploads.follow_project('alice', 'Café', 'Bar')
    library.wait()
    assert (ordner / 'Projekte' / 'Bar' / 'kasse.csv').is_file()
    assert library.entry(files.LIBRARY_KIND, _store_id(sent['revision']))['path'] == 'Projekte/Bar/kasse.csv'


def test_b4_undo_after_taking_a_small_file_gives_it_back_as_changed_and_never_deletes_it(world, place, echt, ordner):
    sent = _send(world, place.project, 'klein.csv', _klein()).json()
    library.wait()
    alt = _opened(world, place.project, sent['upload'])['access']
    datei = ordner / 'Projekte' / 'Café' / 'klein.csv'
    neu_data = _klein((date(2026, 12, 8), 'B', 420))
    datei.write_bytes(neu_data)
    gekommen = _cmd(world, place.project, 'aktualisieren-aus-ordner', {'tabelle': alt}).json()['output']
    neu = _opened(world, place.project, gekommen['upload'])['access']
    assert _take(world, place, alt, neu, _preview(world, place, alt, neu)).status_code == 200
    library.wait()
    alt_anhang = _copies()[sent['revision']].removeprefix('upload:')
    with assistant.SessionLocal() as db:  # Befund 8: die alte Fassung nennt keinen Anhang ohne Bytes mehr
        assert db.get(ProjectTableCopy, ('alice', sent['revision'])).attachment is None
    assert (
        _cmd(world, place.project, 'aktualisierung', {'aktion': 'verwerfen', 'alt': alt, 'neu': neu}).status_code == 200
    )
    library.wait()
    known = library.entry(library.UPLOAD, alt_anhang)
    assert (known['state'], known['sha256']) == (library.GEAENDERT, sent['revision'])
    library.forget(library.UPLOAD, alt_anhang)  # was die Ablage für MyAIs Fassung hielte, löschte sie hier
    assert datei.read_bytes() == neu_data


def test_b5_a_table_row_no_copy_names_does_not_hide_the_found_file(world, place, ordner):
    data = _kasse()
    sent = _send(world, place.project, 'kasse.csv', data).json()
    library.wait()
    datei = ordner / 'Projekte' / 'Café' / 'kasse.csv'
    (ordner / 'Projekte' / 'Café' / 'Alt').mkdir()
    datei.rename(ordner / 'Projekte' / 'Café' / 'Alt' / 'kasse.csv')
    with assistant.SessionLocal.begin() as db:  # nach einem Absturz zwischen Übernehmen und Aufschreiben
        db.add(LibraryFile(kind=files.LIBRARY_KIND, ident='f' * 32, owner='alice', path='Projekte/Café/Alt/kasse.csv',
                           size=len(data), mtime_ns=0, sha256=sent['revision'], state=library.DA))  # fmt: skip
    found = _cmd(world, place.project, 'datei-zuordnen', {'datei': sent['upload']}).json()['output']
    assert found == {'gefunden': 'Projekte/Café/Alt/kasse.csv'}


def test_b6_a_double_tap_on_uebernehmen_takes_the_file_once(world, place, ordner, monkeypatch):
    import threading

    from myai.tables import store as table_store

    data = _kasse()
    sent = _send(world, place.project, 'kasse.csv', data).json()
    library.wait()
    with assistant.SessionLocal.begin() as db:  # wie nach einer Rücksicherung ohne die große Datei
        db.query(ProjectTableCopy).delete()
        db.query(LibraryFile).delete()
        db.add(ProjectTableCopy(owner='alice', revision=sent['revision'], place='', size=len(data), absent=True))
    pfad = 'Projekte/Café/kasse.csv'
    claim, second = library.claim, {}

    def slow_claim(*args):
        if not second:  # der zweite Tipp kommt, während der erste die Datei nimmt
            second['thread'] = threading.Thread(target=lambda: second.setdefault('result', _try_assign()))
            second['thread'].start()
            second['thread'].join(0.5)
        return claim(*args)

    def _try_assign():
        try:
            return table_store.assign_file('alice', place.project, sent['upload'], pfad)
        except Exception as error:
            return error

    monkeypatch.setattr(library, 'claim', slow_claim)
    assert table_store.assign_file('alice', place.project, sent['upload'], pfad)['name'] == 'kasse.csv'
    second['thread'].join(5)
    assert second['result'] == {'upload': sent['upload'], 'name': 'kasse.csv'}  # der zweite Tipp nimmt dieselbe
    with assistant.SessionLocal() as db:
        rows = db.query(LibraryFile).filter_by(kind=files.LIBRARY_KIND).all()
    assert [(row.ident, row.path) for row in rows] == [(_store_id(sent['revision']), pfad)]


def test_b7_reading_asks_the_folder_again_when_the_parts_went_meanwhile(world, place, ordner, monkeypatch):
    data = _kasse()
    sent = _send(world, place.project, 'kasse.csv', data).json()
    library.wait()
    datei = ordner / 'Projekte' / 'Café' / 'kasse.csv'
    answers = iter([None, datei])  # beim ersten Fragen lag sie noch in Teilen, die dann gingen
    monkeypatch.setattr(files, 'in_folder', lambda store_id: next(answers, datei))
    assert files.read('alice', sent['revision'], None).whole() == data
