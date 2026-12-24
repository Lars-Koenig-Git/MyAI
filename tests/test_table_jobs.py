"""Paket 14a A3, Schritt 1: Öffnen, neu Aufbauen und Verstehen einer Tabelle als Vorgang mit Fortschritt und
„Abbrechen“; am PC im eigenen Prozess mit dem Schlüssel nur dieser Datei. Nur erfundene Daten.

Die Fälle heißen wie im Plan (R2, R3, R4, R6, R12, R13, R14).
"""

from contextlib import closing
from functools import partial
import os
from pathlib import Path
import threading
import time

import pytest

from test_assistant_credentials import database  # noqa: F401
from tables_welt import ALLE_ARTEN, TABLES, _anmelden, _cmd, _done, _status, _until, _vorhaben, tables, world  # noqa: F401
from myai import assistant
from myai.base.database import ProjectSource, ProjectTable
from myai.tables import jobs, prepare as preparing, worker

MARKER = 'GEHEIMER-KUNDENNAME-A3'


@pytest.fixture(autouse=True)
def fresh_jobs(monkeypatch):
    """Each test starts without jobs and with jobs in threads (as on the phone); a test switches processes on."""
    monkeypatch.setattr(jobs, '_jobs', {})
    jobs.use_processes(False)
    yield
    for job in list(jobs._jobs.values()):
        job.cancel()
    jobs.use_processes(False)


def _start(world, project, upload, sheet=None):
    body = {'upload': upload} | ({} if sheet is None else {'sheet': sheet})
    return world.client.post(f'{TABLES}/projects/{project}/tables/imports', json=body)


def _cancel(world, project, job):
    return world.client.delete(f'{TABLES}/projects/{project}/tables/imports/{job}')


def _all_rows(key):
    """Input of ``zeilen``: every kind of row from the start, in the file's order."""
    return {'tabelle': key, 'auswahl': {'v': 1, 'zeilen': ALLE_ARTEN}, 'ordnung': []}


def _big_csv(rows=140_000):
    """A CSV just under 4 MiB with many short cells: some seconds in the process."""
    data = ('Nr;A;B;C;D;E;Betrag;Name\n' + ''.join(f'{n};{n % 7};{n % 3};{n % 9};{n % 5};{n % 2};{n % 97},50;'
                                                   f'{MARKER if n % 50 == 0 else "Kasse"}\n'
                                                   for n in range(rows))).encode()  # fmt: skip
    assert len(data) < 4 * 2**20
    return data


def _children(folder):
    wanted = '\0'.join(worker.command(folder)).encode() + b'\0'
    found = []
    for entry in os.listdir('/proc'):
        if entry.isdecimal():
            try:
                with open(f'/proc/{entry}/cmdline', 'rb') as source:
                    if source.read(4096) == wanted:
                        found.append(int(entry))
            except OSError:
                pass
    return found


def _leftovers(folder):
    return sorted(path.name for path in folder.iterdir() if path.name.endswith(('.part', '-journal')))


def _rss():
    with open('/proc/self/statm') as source:
        return int(source.read().split()[1]) * os.sysconf('SC_PAGE_SIZE')


needs_process = pytest.mark.skipif(not worker.available(), reason='Der Tabellenprozess läuft nur am PC (Linux).')


# ---------------------------------------------------------------- R12: Fortschritt und Warten


def test_progress_and_waiting_hold_no_thread_and_cancel_frees_the_place(world, tables, monkeypatch):  # noqa: F811
    """Zwei Personen, drei Dateien: wer wartet, belegt keinen Thread; Alices weitere Datei wird mit dem A1-Satz
    abgelehnt; Abbrechen aus dem Warten gibt den Platz frei; die Zustände laufen waiting → reading → understanding →
    done, und die Seite sieht nie einen Zelltext."""
    store = tables.store
    _anmelden(world, 'alice')
    world.as_user('bob')
    b = _vorhaben(world, 'B')
    bobs = tables.file('bob', b, 'bob.csv', b'Nr;Betrag\n4;5,50\n')
    world.as_user('alice')
    a = _vorhaben(world, 'A')
    first = tables.file(
        'alice', a, 'eins.csv', ('Nr;Betrag\n' + ''.join(f'{n};{n},50\n' for n in range(2_000))).encode()
    )
    second = tables.file('alice', a, 'zwei.csv', b'Nr;Betrag\n2;3,50\n')
    states = []
    real_report = jobs.Job.report

    def recorded(job, phase=None, rows=None, cells=None):
        if phase and (not states or states[-1] != (job.name, phase)):
            states.append((job.name, phase))
        return real_report(job, phase, rows, cells)

    monkeypatch.setattr(jobs.Job, 'report', recorded)
    held = store.Turn('carol')
    assert held.enter()  # Carol liest gerade eine große Datei
    shown = _start(world, a, first).json()
    assert shown['state'] == 'waiting' and shown['name'] == 'eins.csv' and set(shown) == {
        'job', 'kind', 'state', 'name', 'rows', 'cells'}  # fmt: skip
    bob = world.client.post(f'{TABLES}/projects/{b}/tables/imports', json={'upload': bobs},
                            headers={'cookie': 'odysseus_session=bob', 'x-test-user': 'bob'}).json()  # fmt: skip
    _until(lambda: len(store._line.waiting) == 2)
    _until(lambda: not any(thread.name == 'myai-table-job' for thread in threading.enumerate()))
    assert _status(world, a, shown['job']).json()['state'] == 'waiting'

    # Eine weitere Datei derselben Person: sofort mit dem Satz aus A1, ohne gelesen zu werden.
    refused = _done(world, a, _start(world, a, second).json()['job'])
    assert refused['state'] == 'failed' and refused['status'] == 429
    assert refused['message'].startswith('Es wird schon eine Datei gelesen')

    # Abbrechen aus dem Warten gibt den Platz frei; dieselbe Datei wartet danach wieder.
    cancelled = _cancel(world, a, shown['job']).json()
    assert cancelled['state'] == 'cancelled' and cancelled['message'] == jobs.CANCELLED
    assert [turn.owner for turn in store._line.waiting] == ['bob']
    again = _start(world, a, first).json()
    _until(lambda: len(store._line.waiting) == 2)
    held.leave()
    for project, job, who in ((b, bob['job'], 'bob'), (a, again['job'], 'alice')):
        done = _until(lambda: (lambda s: s if s['state'] in jobs.FINISHED else None)(
            _status(world, project, job, cookie=f'odysseus_session={who}', **{'x-test-user': who}).json()))  # fmt: skip
        assert done['state'] == 'done', done
    finished = _status(world, a, again['job']).json()
    key = finished['result']['table']['access']
    assert finished['rows'] == 2_001 and MARKER not in str(finished)
    assert _cmd(world, a, 'deutung', {'tabelle': key}).status_code == 200
    mine = [phase for name, phase in states if name == 'eins.csv']
    assert mine[-2:] == ['reading', 'understanding'] and 'waiting' not in mine  # Warten setzt der Vorgang selbst
    assert store._line.running is None and store._line.waiting == []


# ---------------------------------------------------------------- R13: Lesen ohne Aufbereitung


def test_a_file_read_before_the_answer_left_answers_with_its_table(world, tables, monkeypatch):  # noqa: F811
    """Eine kleine Datei ist manchmal fertig, bevor die Antwort auf „Öffnen“ oder „Abbrechen“ entsteht: dann steht die
    Tabelle schon darin, denn die Seite fragt nach „done“ nicht noch einmal."""
    real_start = jobs.start

    def finished_at_once(*args, **options):
        job = real_start(*args, **options)
        assert job.wait(30)
        return job

    monkeypatch.setattr(jobs, 'start', finished_at_once)
    _anmelden(world, 'alice')
    project = _vorhaben(world, 'A')
    small = tables.file('alice', project, 'klein.csv', b'Nr;Betrag\n1;2,50\n')
    opened = _start(world, project, small).json()
    assert opened['state'] == 'done'
    assert opened['result']['table']['name'] == 'klein.csv'
    assert (
        _cancel(world, project, opened['job']).json()['result']['table']['revision']
        == opened['result']['table']['revision']
    )


def test_a_read_without_its_prepared_file_answers_at_once_with_the_job(world, tables, monkeypatch):  # noqa: F811
    """Fehlt die Aufbereitung, baut der Befehl sie nie selbst: sofort 409 mit dem Vorgang („wird neu aufgebaut“);
    danach liefert derselbe Befehl dieselben Zeilen wie vorher."""
    from myai.app import table_routes

    store = tables.store
    _anmelden(world, 'alice')
    world.as_user('alice')
    a = _vorhaben(world, 'A')
    upload = tables.file('alice', a, 'kasse.csv', tables.samples.cafe_csv())
    opened = _done(world, a, _start(world, a, upload).json()['job'])
    key = opened['result']['table']['access']
    before = _cmd(world, a, 'zeilen', _all_rows(key)).json()['output']
    for path in store.folder().iterdir():
        path.unlink()
    gate, real_build = threading.Event(), store._build
    monkeypatch.setattr(store, '_build', lambda *args: gate.wait(30) and real_build(*args))
    monkeypatch.setattr(table_routes, 'COMMAND_WAIT_SECONDS', 0)
    for command, data in (('zeilen', _all_rows(key)), ('tabelle-stand', {})):
        started = time.monotonic()
        answer = _cmd(world, a, command, data, follow=False)
        assert time.monotonic() - started < 0.5, command  # QUICK_SECONDS, nie die Dauer des Aufbaus
        assert answer.status_code == 409, answer.text
        assert 'wird gerade neu aufgebaut' in answer.json()['detail']
        job = answer.json()['preparing']
        assert job['kind'] == 'rebuild' and job['name'] == 'kasse.csv'
    gate.set()
    assert _done(world, a, job['job'])['state'] == 'done'
    monkeypatch.setattr(table_routes, 'COMMAND_WAIT_SECONDS', 1.0)
    assert _cmd(world, a, 'zeilen', _all_rows(key)).json()['output'] == before


# ---------------------------------------------------------------- R14: Sicherungspunkt


def test_a_rolled_back_project_delete_keeps_the_access_key(world, tables):  # noqa: F811
    """Ein Abgleich löscht ein Vorhaben in einer Gruppe, die zurückgenommen wird: Schlüssel und Aufbereitung
    bleiben. Wird es wirklich gelöscht, enden sie."""
    store = tables.store
    _anmelden(world, 'alice')
    world.as_user('alice')
    a = _vorhaben(world, 'A')
    upload = tables.file('alice', a, 'kasse.csv', tables.samples.cafe_csv())
    key = _done(world, a, _start(world, a, upload).json()['job'])['result']['table']['access']
    files = sorted(path.name for path in store.folder().iterdir())
    with assistant.SessionLocal() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        group = db.begin_nested()
        store.forget_project(db, a)
        group.rollback()
        db.commit()
    assert _cmd(world, a, 'zeilen', _all_rows(key)).status_code == 200
    assert sorted(path.name for path in store.folder().iterdir()) == files
    with assistant.SessionLocal() as db, db.begin():
        store.forget_project(db, a)
    assert _cmd(world, a, 'zeilen', _all_rows(key)).status_code == 404
    assert list(store.folder().iterdir()) == []


# ---------------------------------------------------------------- Prozess (am PC)


def test_only_the_fixed_table_process_is_approved():
    """Die Freigabe in ``guard`` gilt genau für den einen Start mit festem Befehl, Ordner und Umgebung."""
    folder = Path('/dev/shm/myai-tables-test')
    assert worker.audit_table_process(('/bin/sh', ['/bin/sh'], None, None)) is False  # kein Tabellenstart
    approved = (worker.command(folder), worker._directory(), worker._environment())
    token = worker._approval.set(approved)
    try:
        argv = approved[0]
        assert worker.audit_table_process((argv[0], argv, approved[1], approved[2])) is True
        for changed in (
            (argv[0], [*argv, '--mehr'], approved[1], approved[2]),
            ('/bin/sh', ['/bin/sh', '-c', 'true'], approved[1], approved[2]),
            (argv[0], argv, '/tmp', approved[2]),
            (argv[0], argv, approved[1], {**approved[2], 'LD_PRELOAD': 'x'}),
        ):
            with pytest.raises(PermissionError):
                worker.audit_table_process(changed)
    finally:
        worker._approval.reset(token)


@needs_process
def test_the_phone_and_windows_read_in_a_thread_with_the_same_code(world, tables, monkeypatch):  # noqa: F811
    """Wo kein Prozess laufen kann, liest der Vorgang im eigenen Thread: dieselbe Funktion, dasselbe Ergebnis."""
    _anmelden(world, 'alice')
    world.as_user('alice')
    a = _vorhaben(world, 'A')
    data = tables.samples.cafe_csv()
    jobs.use_processes(True)
    with_process = _done(world, a, _start(world, a, tables.file('alice', a, 'pc.csv', data)).json()['job'])
    monkeypatch.setattr(worker, 'available', lambda: False)
    monkeypatch.setattr(worker.subprocess, 'Popen', None)  # kein Prozess
    in_thread = _done(world, a, _start(world, a, tables.file('alice', a, 'handy.csv', data + b'\n')).json()['job'])
    assert with_process["state"] == "done", with_process
    assert with_process["state"] == in_thread['state'] == 'done' and with_process['rows'] == in_thread['rows']


@needs_process
def test_r2_protected_profile_one_key_per_file_and_nothing_readable(world, tables, monkeypatch, tmp_path):  # noqa: F811
    """Geschütztes Konto: jede Aufbereitung hat ihren eigenen Schlüssel aus dem des Profils; der Prozess bekommt nur
    ihn. Weder im Datenordner noch in /tmp steht ein Text aus der Datei, auch nicht nach hartem Ende des Prozesses
    mitten im Lesen; eine Aufbereitung im Format 3 wird neu gebaut."""
    cipher = pytest.importorskip('sqlcipher3').dbapi2
    import json
    import signal
    import sqlite3
    import tempfile

    from myai.app import brain_database

    profile_key = os.urandom(32)
    monkeypatch.setattr(brain_database, '_opener', partial(brain_database._connect, cipher=cipher, key=profile_key))
    store = tables.store
    monkeypatch.setattr(store, '_opener', brain_database.table_opener)
    jobs.use_processes(True)
    one, other = 'a' * 32, 'b' * 32
    assert brain_database.table_key(one) != brain_database.table_key(other)
    assert profile_key not in (brain_database.table_key(one), brain_database.table_key(other))
    headers, real_dumps = [], json.dumps
    monkeypatch.setattr(
        worker.json, 'dumps', lambda value, **kw: (headers.append(value) if type(value) is dict and 'kind' in value
                                                   else None) or real_dumps(value, **kw))  # fmt: skip

    _anmelden(world, 'alice')
    world.as_user('alice')
    a = _vorhaben(world, 'A')
    folder = store.folder()
    since = time.time()
    seen = []
    real_report = jobs.Job.report

    def looked(job, phase=None, rows=None, cells=None):
        if rows and folder.is_dir():
            for path in folder.iterdir():
                if path.is_file():
                    assert MARKER.encode() not in path.read_bytes(), path.name
                    seen.append(path.name)
        return real_report(job, phase, rows, cells)

    monkeypatch.setattr(jobs.Job, 'report', looked)
    upload = tables.file('alice', a, 'kunden.csv', _big_csv())
    job = _start(world, a, upload).json()['job']
    _until(lambda: _children(folder))
    _until(lambda: _status(world, a, job).json()['rows'] > 20_000)
    for pid in _children(folder):
        os.kill(pid, signal.SIGKILL)  # hartes Ende mitten im Lesen
    stopped = _done(world, a, job)
    assert stopped['state'] == 'failed' and _leftovers(folder) == [] and any(name.endswith('.part') for name in seen)

    done = _done(world, a, _start(world, a, upload).json()['job'])
    assert done['state'] == 'done'
    (header,) = [item for item in headers if item.get('key') and 'part' in item][-1:]
    prepared = header['target'].split('.')[0]
    assert bytes.fromhex(header['key']) == brain_database.table_key(prepared) != profile_key
    assert set(header) == {'kind', 'sheet', 'target', 'part', 'budget', 'meta', 'key', 'size'}
    for path in [*folder.iterdir(), *(Path(tempfile.gettempdir()).iterdir())]:
        try:
            if path.is_file() and path.stat().st_mtime >= since and path.stat().st_size < 64 * 2**20:
                assert MARKER.encode() not in path.read_bytes(), path
        except OSError:
            continue
    target = folder / f'{prepared}.sqlite'
    with pytest.raises(sqlite3.DatabaseError), closing(sqlite3.connect(target)) as plain:
        plain.execute('SELECT count(*) FROM rows').fetchone()
    with pytest.raises(cipher.DatabaseError):
        with closing(brain_database._connect(target, cipher=cipher, key=profile_key, read_only=True)) as wrong:
            wrong.execute('SELECT count(*) FROM rows').fetchone()

    # Format 3 (mit dem Schlüssel des Profils, wie bis A2): wird beim Lesen neu gebaut, im Format 4.
    key = done['result']['table']['access']
    target.unlink()
    preparing.prepare(iter([(1, ['Nr']), (2, ['1'])]), target,
                      partial(brain_database._connect, cipher=cipher, key=profile_key),
                      meta={'revision': 'x', 'sheet_key': 'csv'})  # fmt: skip
    answer = _cmd(world, a, 'zeilen', _all_rows(key))
    assert answer.status_code == 200, answer.text
    with closing(store._opener()(target, read_only=True)) as connection:
        assert store._meta(connection)['format'] == '4'


@needs_process
def test_r3_withdrawal_while_reading_ends_the_process_within_a_second(world, tables):  # noqa: F811
    """Freigabe weg mitten im Lesen: Prozess in höchstens 1 s beendet, kein Teil, keine Bindung, der Satz der
    Freigabe; nach erneuter Freigabe ist die vorige Tabelle da, ihr alter Schlüssel bleibt ungültig."""
    store = tables.store
    jobs.use_processes(True)
    _anmelden(world, 'alice')
    world.as_user('alice')
    a = _vorhaben(world, 'A')
    small = tables.file('alice', a, 'klein.csv', tables.samples.cafe_csv())
    old_key = _done(world, a, _start(world, a, small).json()['job'])['result']['table']['access']
    big = tables.file('alice', a, 'gross.csv', _big_csv())
    job = _start(world, a, big).json()['job']
    folder = store.folder()
    _until(lambda: _status(world, a, job).json()['rows'] > 60_000)
    children = _children(folder)
    assert children
    tables.store.withdraw(owner='alice')
    withdrawn = time.monotonic()
    _until(lambda: not _children(folder), seconds=5)
    assert time.monotonic() - withdrawn <= 1.0
    with assistant.SessionLocal() as db:
        assert [row.name for row in db.query(ProjectTable)] == ['klein.csv']
    ended = jobs._jobs[job]
    assert ended.wait(5) and ended.state == 'failed' and ended.message == 'Bitte melde dich neu an.'
    assert _status(world, a, job).json()['state'] == 'failed'  # die Person sieht das Ende, nicht einen Absturz
    assert _leftovers(folder) == [] and len(list(folder.iterdir())) == 1
    listed = _cmd(world, a, 'tabellen', {}).json()['output']['tabellen']
    assert [item['name'] for item in listed] == ['klein.csv']
    assert _cmd(world, a, 'zeilen', _all_rows(old_key)).status_code == 404


@needs_process
def test_r4_broken_files_say_why_and_the_server_stays(world, tables):  # noqa: F811
    """Defekte Dateien: je ein verständlicher Satz, der Prozess endet mit Fehler, der Server läuft weiter und wächst
    um weniger als 20 MiB."""
    from io import BytesIO
    import zipfile

    from test_tables import _raw_book

    jobs.use_processes(True)
    _anmelden(world, 'alice')
    world.as_user('alice')
    a = _vorhaben(world, 'A')
    book = tables.samples.cafe_xlsx()
    declared = BytesIO()
    with zipfile.ZipFile(declared, 'w') as archive:
        archive.writestr('xl/worksheets/sheet1.xml', f'<!DOCTYPE x [<!ENTITY a "aaaa">]><worksheet xmlns='
                         f'"{tables.samples._MAIN}"><sheetData><row><c t="inlineStr"><is><t>&a;</t></is></c></row>'
                         '</sheetData></worksheet>')  # fmt: skip
    depth = 20_000
    cases = {
        'abgeschnitten.xlsx': book[: len(book) // 2],
        'dtd.xlsx': declared.getvalue(),
        'nul.csv': b'Nr;Betrag\n1;2\x00,50\n',
        'verschachtelt.xlsx': _raw_book(
            '<row><c t="s"><v>0</v></c></row>', '<si>' * depth + '<t>a</t>' * depth + '</si>' * depth
        ),  # fmt: skip
    }
    before = _rss()
    said = {}
    for name, data in cases.items():
        ended = _done(world, a, _start(world, a, tables.file('alice', a, name, data)).json()['job'])
        assert ended['state'] == 'failed' and 400 <= ended['status'] < 500, (name, ended)
        said[name] = ended['message']
    assert all('Datei' in sentence and len(sentence) < 300 for sentence in said.values()), said
    assert _children(tables.store.folder()) == [] and _leftovers(tables.store.folder()) == []
    assert _rss() - before < 20 * 2**20
    good = _done(
        world, a, _start(world, a, tables.file('alice', a, 'gut.csv', tables.samples.cafe_csv())).json()['job']
    )
    assert good['state'] == 'done'


@needs_process
@pytest.mark.parametrize('share', [0.1, 0.5, 0.9])
def test_r6_cancel_leaves_nothing_and_the_table_before_stays(world, tables, share, monkeypatch):  # noqa: F811
    """„Abbrechen“ bei 10, 50 und 90 %: kein Teil, kein Journal, kein Prozess; die vorige Tabelle bleibt lesbar.

    The large file reaches the process in small pieces and stops at ``share`` of its bytes until „Abbrechen“ is in:
    the process can never be done before (no race with the clock under load)."""
    reached, go = threading.Event(), threading.Event()
    real_build = worker.build

    class Held:
        """The original as the process gets it: in pieces, stopping at ``share`` of a large file's bytes."""

        def __init__(self, original):
            self.original, self.size = original, original.size

        def chunks(self):
            sent = 0
            for chunk in self.original.chunks():
                for start in range(0, len(chunk), 64 * 1024):
                    piece = chunk[start : start + 64 * 1024]
                    if self.size > 2**20 and not reached.is_set() and sent >= self.size * share:
                        reached.set()
                        assert go.wait(30)
                    sent += len(piece)
                    yield piece

    monkeypatch.setattr(
        worker, 'build', lambda kind, original, *args, **options: real_build(kind, Held(original), *args, **options)
    )
    store = tables.store
    jobs.use_processes(True)
    _anmelden(world, 'alice')
    world.as_user('alice')
    a = _vorhaben(world, 'A')
    small = tables.file('alice', a, 'klein.csv', tables.samples.cafe_csv())
    key = _done(world, a, _start(world, a, small).json()['job'])['result']['table']['access']
    before = _cmd(world, a, 'zeilen', _all_rows(key)).json()['output']
    rows = 140_000
    job = _start(world, a, tables.file('alice', a, 'gross.csv', _big_csv(rows))).json()['job']
    try:
        assert reached.wait(30)
        assert _cancel(world, a, job).json()['state'] == 'reading'  # the process runs and has part of the file
    finally:
        go.set()
    ended = _done(world, a, job)
    assert ended['state'] == 'cancelled' and ended['message'] == jobs.CANCELLED
    folder = store.folder()
    _until(lambda: not _children(folder), seconds=2)
    assert _leftovers(folder) == [] and len(list(folder.iterdir())) == 1
    with assistant.SessionLocal() as db:
        assert [row.name for row in db.query(ProjectTable)] == ['klein.csv']
    assert _cmd(world, a, 'zeilen', _all_rows(key)).json()['output'] == before


@needs_process
def test_r6_tidy_after_a_hard_end_removes_parts_journals_and_a_left_process(world, tables):  # noqa: F811
    """Nach einem harten Ende des Servers: ``tidy`` räumt Teile und Journale weg und beendet einen verwaisten
    Tabellenprozess; die Datei liegt weiter im Vorhaben und lässt sich öffnen."""
    import subprocess

    store = tables.store
    jobs.use_processes(True)
    _anmelden(world, 'alice')
    world.as_user('alice')
    a = _vorhaben(world, 'A')
    upload = tables.file('alice', a, 'kasse.csv', tables.samples.cafe_csv())
    folder = store.folder()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f'{"c" * 32}.sqlite.0badc0de.part').write_bytes(b'halb')
    (folder / f'{"d" * 32}.sqlite-journal').write_bytes(b'halb')
    argv = worker.command(folder)
    left = subprocess.Popen(argv, cwd=worker._directory(), env=worker._environment(), stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    try:
        _until(lambda: left.pid in _children(folder), seconds=10)
        store.tidy()
        assert left.wait(5) == -9
    finally:
        if left.poll() is None:
            left.kill()
        left.stdin.close()
    assert _leftovers(folder) == []
    with assistant.SessionLocal() as db:
        assert db.query(ProjectSource).filter_by(reference=upload).count() == 1
    assert _done(world, a, _start(world, a, upload).json()['job'])['state'] == 'done'


# ---------------------------------------------------------------- Schritt 2: Text und Grenzen (R5, R15)


def _source_build(tmp_path, kind, data, budget='normal'):
    """``source.build`` as the phone and the process run it, into a fresh file."""
    from myai.tables import source

    import sqlite3

    def opener(path, *, read_only=False, create=False):
        mode = 'ro' if read_only else 'rwc' if create else 'rw'
        return sqlite3.connect(Path(path).as_uri() + '?mode=' + mode, uri=True)

    folder = tmp_path / 'tables'
    folder.mkdir(exist_ok=True)
    target = folder / f'{os.urandom(16).hex()}.sqlite'
    watch = preparing.Watch(seconds=preparing.limit(budget, 'seconds'))
    meta = {'revision': 'r', 'sheet_key': 'k', 'sheet_name': '', 'line': 'row'}
    return source.build(kind, data, 0, target, opener, watch=watch, meta=meta, budget=budget), target, opener


@pytest.mark.parametrize(('kind', 'longest'), [('csv', 350), ('xlsx', 350), ('csv', 2_000), ('xlsx', 2_000)])
def test_r15_twenty_thousand_reviews_open_with_every_character(tmp_path, kind, longest):
    """20.000 Bewertungen mit Texten bis 350 und bis 2.000 Zeichen, als CSV und als Excel: je Stern 4.000 Zeilen,
    die markierte letzte Zelle kommt zeichengleich zurück, Emojis und Umlaute auch."""
    from tools import table_samples

    data = (table_samples.reviews_xlsx if kind == 'xlsx' else table_samples.reviews_csv)(20_000, longest)
    summary, target, opener = _source_build(tmp_path, kind, data)
    assert summary == {'rows': 20_001, 'columns': 3}
    with closing(opener(target, read_only=True)) as db:
        stars = dict(db.execute('SELECT t1, count(*) FROM rows WHERE pos > 1 GROUP BY t1').fetchall())
        last = db.execute('SELECT t2 FROM rows ORDER BY pos DESC LIMIT 1').fetchone()[0]
        emojis = db.execute("SELECT count(*) FROM rows WHERE t2 LIKE '%Größe passt 😀%'").fetchone()[0]
    assert sorted(stars.values()) == [4_000] * 5
    assert last == 'ä' * 80 + 'LETZTE-REZENSION Ende'
    assert emojis > 19_000


def test_r5_shared_texts_over_their_limit_are_refused_at_once_with_their_own_sentence(tmp_path):
    """Gemeinsame Texte entpackt über 128 MB: abgelehnt, ehe gelesen wird, mit eigenem Satz; über 50 Mio. Zeichen
    (darunter entpackt) ebenso, ohne dass der Speicher wächst."""
    import tracemalloc

    from tools import table_samples

    main = table_samples._MAIN
    big = tmp_path / 'gross.xlsx'
    with zipfile_for(big) as archive:
        archive.writestr('xl/workbook.xml', f'<workbook xmlns="{main}" xmlns:r="{table_samples._REL}"><sheets>'
                         '<sheet name="A" sheetId="1" r:id="rId1"/></sheets></workbook>')  # fmt: skip
        archive.writestr('xl/_rels/workbook.xml.rels', f'<Relationships xmlns="{table_samples._PKG}"><Relationship '
                         f'Id="rId1" Type="{table_samples._REL}/worksheet" Target="worksheets/sheet1.xml"/>'
                         '</Relationships>')  # fmt: skip
        archive.writestr('xl/worksheets/sheet1.xml', table_samples._sheet([]))
        with archive.open('xl/sharedStrings.xml', 'w', force_zip64=True) as strings:
            block = b' ' * 2**20
            for _ in range(129):
                strings.write(block)
    started = time.monotonic()
    with pytest.raises(preparing.TableError) as refused:
        _source_build(tmp_path, 'xlsx', big.read_bytes())
    assert (
        str(refused.value) == 'In dieser Excel-Datei steht mehr Text, als sich öffnen lässt (entpackt mehr als 128 MB).'
    )
    assert time.monotonic() - started < 5
    tracemalloc.start()
    try:
        with pytest.raises(preparing.TableError) as refused:
            _source_build(tmp_path, 'xlsx', table_samples.too_much_text_xlsx())
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert (
        str(refused.value)
        == 'In dieser Excel-Datei steht mehr Text, als sich öffnen lässt (mehr als 50.000.000 Zeichen).'
    )
    assert peak < 128 * 2**20  # nie alle Texte zugleich (ohne Grenze wären es über 50 Mio. Zeichen)
    assert list((tmp_path / 'tables').iterdir()) == []


def zipfile_for(path):
    import zipfile

    return zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED, compresslevel=9)


@pytest.mark.parametrize(('budget', 'limit'), [('normal', 128), ('pc', 512)])
def test_r5_a_sheet_unpacking_beyond_its_limit_says_so(tmp_path, budget, limit):
    """Ein Blatt, das sich über seine Grenze entpackt (128 MB, am PC 512 MB): abgelehnt, ehe gelesen wird."""
    from tools import table_samples

    big = tmp_path / 'blatt.xlsx'
    with zipfile_for(big) as archive:
        archive.writestr('xl/workbook.xml', f'<workbook xmlns="{table_samples._MAIN}" xmlns:r="{table_samples._REL}">'
                         '<sheets><sheet name="A" sheetId="1" r:id="rId1"/></sheets></workbook>')  # fmt: skip
        archive.writestr('xl/_rels/workbook.xml.rels', f'<Relationships xmlns="{table_samples._PKG}"><Relationship '
                         f'Id="rId1" Type="{table_samples._REL}/worksheet" Target="worksheets/sheet1.xml"/>'
                         '</Relationships>')  # fmt: skip
        with archive.open('xl/worksheets/sheet1.xml', 'w', force_zip64=True) as sheet:
            block = b' ' * 2**20
            for _ in range(limit + 1):
                sheet.write(block)
    assert big.stat().st_size < 2 * 2**20
    started = time.monotonic()
    with pytest.raises(preparing.TableError) as refused:
        _source_build(tmp_path, 'xlsx', big.read_bytes(), budget)
    assert str(refused.value) == (f'Die Blätter dieser Excel-Datei sind entpackt größer als {limit} MB. So große Tabellen '
                                  'lassen sich noch nicht öffnen.')  # fmt: skip
    assert time.monotonic() - started < 5


def test_r5_too_many_cells_end_within_seconds_and_the_file_stays_small(tmp_path):
    """9 Mio. Zellen: am Budget (2 Mio. Zellen) beendet, in wenigen Sekunden, mit dem Satz der Grenze; nichts bleibt."""
    data = ('\n'.join(';'.join('a' * 20) for _ in range(450_000)) + '\n').encode()
    started = time.monotonic()
    with pytest.raises(preparing.TableError, match='mehr als 2.000.000 Zellen'):
        _source_build(tmp_path, 'csv', data)
    assert time.monotonic() - started < 5
    assert list((tmp_path / 'tables').iterdir()) == []
