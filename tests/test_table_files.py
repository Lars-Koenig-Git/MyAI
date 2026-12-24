"""Paket 14a A3, Schritt 3: große Ablage und Tabellen-Verzeichnis. Eine Datei, die als Tabelle hochgeladen wird,
ist keine Projektquelle; bis 4 MB liegt sie bei den Anhängen, darüber in Teilen nur auf diesem PC. Nur erfundene
Daten.

Die Fälle heißen wie im Plan (R1, R7, R9, R10, R11, R22).
"""

import hashlib
from io import BytesIO
import json
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from test_assistant_credentials import database  # noqa: F401
from tables_welt import TABLES, _anmelden, _cmd, _Uploads, _vorhaben, tables, world  # noqa: F401
from test_table_jobs import _all_rows, _done, _start, fresh_jobs  # noqa: F401
from myai import assistant
from myai.library import place as ablage
from myai.base.database import LibraryFile, ProjectSource, ProjectTable, ProjectTableCopy, ProjectTableFile
from myai.tables import files, store as table_store

MiB = 1024 * 1024
MARKER = 'ZELLTEXT-NUR-IN-DER-TABELLE'


class _Saving(_Uploads):
    """The test uploads with what the table directory uses to keep a normal file among the attachments."""

    def save_upload(self, upload, client_ip, owner):
        data = upload.file.read()
        return {'id': self.add(owner, data, upload.filename), 'name': upload.filename, 'mime': 'text/csv',
                'size': len(data), 'checksum_sha256': hashlib.sha256(data).hexdigest()}  # fmt: skip


@pytest.fixture
def place(world, tables, tmp_path, monkeypatch):  # noqa: F811
    bind = assistant.SessionLocal().get_bind()
    for model in (ProjectTableFile, ProjectTableCopy, LibraryFile):
        model.__table__.create(bind, checkfirst=True)
    uploads = _Saving(tmp_path / 'uploads')
    world.app.state.upload_handler = uploads
    table_store.use_uploads(uploads)
    removed = []
    monkeypatch.setattr('myai.chat_delete.remove_files', lambda owner, ids, handler, sessions=None: removed.append(
        (owner, set(ids))))  # fmt: skip
    from myai.api import project_routes
    from myai.engine.auth_helpers import require_user

    # Wer angemeldet ist, darf hier Dokumente nutzen (die Rechteprüfung selbst prüfen eigene Tests).
    monkeypatch.setattr(project_routes, 'require_privilege', lambda request, key, **options: require_user(request))
    _anmelden(world, 'alice')
    return SimpleNamespace(uploads=uploads, removed=removed, project=_vorhaben(world, 'Café'))


def _send(world, project, name, data, **headers):
    return world.client.post(
        f'{TABLES}/projects/{project}/table-files?name={quote(name)}', content=data, headers=headers
    )


def _csv(size, marker='Kasse'):
    """A CSV of exactly ``size`` bytes: two columns, the last line filled up."""
    out, number = bytearray(b'Nr;Text\n'), 1
    while size - len(out) > 64:
        out += f'{number};{marker}\n'.encode()
        number += 1
    last = f'{number};'.encode()
    out += last + b'x' * (size - len(out) - len(last) - 1) + b'\n'
    assert len(out) == size
    return bytes(out)


def _opened(world, project, upload):
    ended = _done(world, project, _start(world, project, upload).json()['job'])
    assert ended['state'] == 'done', ended
    return ended['result']['table']


def _copies():
    with assistant.SessionLocal() as db:
        return {copy.revision: copy.place for copy in db.query(ProjectTableCopy)}


def _originals():
    place = files.folder()
    return sorted(path.name for path in place.iterdir()) if place.is_dir() else []


def _listed(world, project):
    answer = world.client.get(f'/api/projects/{project}/files')
    assert answer.status_code == 200, answer.text
    return [item for item in answer.json()['files'] if item['kind'] == 'table']


# ---------------------------------------------------------------- R10 · Grenze große Datei


def test_r10_up_to_4_mb_lies_with_the_attachments_above_on_this_pc_in_parts(world, place):
    sent = {}
    for size in (4 * MiB - 1, 4 * MiB, 4 * MiB + 1):
        answer = _send(world, place.project, f'kasse-{size}.csv', _csv(size))
        assert answer.status_code == 200, answer.text
        sent[size] = answer.json()
        assert sent[size]['upload'] == 'file:' + sent[size]['revision'] and sent[size]['size'] == size
    assert [sent[size]['large'] for size in sorted(sent)] == [False, False, True]
    copies = _copies()
    assert copies[sent[4 * MiB - 1]['revision']].startswith('upload:')
    assert copies[sent[4 * MiB]['revision']].startswith('upload:')
    store_id = copies[sent[4 * MiB + 1]['revision']].removeprefix('store:')
    assert _originals() == [store_id]
    assert sorted(path.name for path in (files.folder() / store_id).iterdir()) == ['0000', '0001']
    assert len(place.uploads.rows) == 2  # die große liegt nicht bei den Anhängen
    for size in sorted(sent):
        table = _opened(world, place.project, sent[size]['upload'])
        assert table['name'] == f'kasse-{size}.csv'
    with assistant.SessionLocal() as db:
        assert db.query(ProjectSource).count() == 0  # keine Projektquelle
    listed = {item['title']: item for item in _listed(world, place.project)}
    assert listed[f'kasse-{4 * MiB + 1}.csv']['note'] == 'Nur auf diesem PC · 4 MB'
    assert listed[f'kasse-{4 * MiB}.csv']['note'] == '' and listed[f'kasse-{4 * MiB}.csv']['state'] == 'here'


def test_a_large_file_opens_with_the_budget_of_the_pc(world, place):
    """20 Spalten, gut 2,3 Mio. Zellen: bis 4 MB lehnt das normale Budget das ab, eine große Datei öffnet sich."""
    line = ';'.join(['1'] * 20) + '\n'
    big = (';'.join(f'S{n}' for n in range(20)) + '\n' + line * (4 * MiB // len(line) + 1000)).encode()
    small = big[: 4 * MiB - len(line) * 3000]
    small = small[: small.rindex(b'\n') + 1]
    refused = _done(world, place.project, _start(world, place.project, _send(world, place.project, 'klein.csv',
                                                                             small).json()['upload']).json()['job'])  # fmt: skip
    assert refused['state'] == 'failed' and 'mehr als 2.000.000 Zellen' in refused['message']
    table = _opened(world, place.project, _send(world, place.project, 'gross.csv', big).json()['upload'])
    assert table['name'] == 'gross.csv'


def test_a_large_workbook_is_looked_into_part_by_part(world, place, monkeypatch):
    """Eine Excel-Datei über 4 MB: Blätter und Lesen kommen aus den Teilen, nie aus der ganzen Datei auf einmal."""
    data = place_samples_book()
    assert len(data) > 4 * MiB
    upload = _send(world, place.project, 'jahr.xlsx', data).json()['upload']
    read = []
    real = files.read_part
    monkeypatch.setattr(files, 'read_part', lambda path: read.append(path.name) or real(path))
    assert _opened(world, place.project, upload)['name'] == 'jahr.xlsx'
    assert read and set(read) == {'0000', '0001'}


def place_samples_book():
    from tools import table_samples

    return table_samples.cash_xlsx(125_000, 7)


# ---------------------------------------------------------------- R9 · Vorab ablehnen


def test_r9_too_big_is_refused_before_the_first_byte_is_kept(world, place, monkeypatch):
    assert files.MAX_PC_BYTES == 64 * MiB and files.MAX_PHONE_BYTES == 4 * MiB
    monkeypatch.setattr(files, 'MAX_PC_BYTES', 5 * MiB)
    answer = _send(world, place.project, 'riesig.csv', _csv(5 * MiB + 1))
    assert answer.status_code == 413
    assert (
        answer.json()['detail'] == 'Diese Datei ist größer als 64 MB. So große Tabellen lassen sich noch nicht öffnen.'
    )
    assert _originals() == [] and _copies() == {} and place.uploads.rows == {}

    def stream():  # ohne angekündigte Größe: abgelehnt, sobald es zu viel wird
        for _ in range(6):
            yield b'1;2\n' * (MiB // 4)

    answer = _send(world, place.project, 'riesig.csv', stream())
    assert answer.status_code == 413 and _originals() == [] and _copies() == {}

    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    answer = _send(world, place.project, 'handy.csv', _csv(4 * MiB + 1))
    assert answer.status_code == 413
    assert answer.json()['detail'] == 'Auf dem Handy lassen sich Tabellen bis 4 MB öffnen. Größere bitte am PC öffnen.'
    monkeypatch.delenv('MYAI_RUNTIME')

    with monkeypatch.context() as patched:  # nötig: Original, zweimal sein Inhalt und 64 MB
        patched.setattr(files.shutil, 'disk_usage', lambda path: SimpleNamespace(free=70 * MiB))
        answer = _send(world, place.project, 'eng.csv', _csv(4 * MiB + 1))
    assert (
        answer.status_code == 507
        and answer.json()['detail'] == 'Auf diesem Gerät ist zu wenig Platz frei (nötig etwa 76 MB).'
    )
    assert _originals() == [] and _copies() == {}


def test_r9_large_originals_of_one_person_stay_under_their_total(world, place, monkeypatch):
    monkeypatch.setattr(files, 'MAX_LARGE_TOTAL', 9 * MiB)
    assert _send(world, place.project, 'eins.csv', _csv(5 * MiB)).status_code == 200
    answer = _send(world, place.project, 'zwei.csv', _csv(5 * MiB, 'Bar'))
    assert answer.status_code == 507 and '2 GB' in answer.json()['detail']
    assert len(_originals()) == 1 and len(_copies()) == 1  # die Teile der zweiten sind weg


def test_r9_uploads_side_by_side_stay_under_the_total_before_their_first_part(world, place, monkeypatch):
    """Prüfbefund 6: zwei große Dateien gleichzeitig dürfen die 2 GB nicht gemeinsam überschreiten; die zweite wird
    abgewiesen, bevor sie einen Teil schreibt, und gibt ihren Platz frei, wenn sie endet."""
    monkeypatch.setattr(files, 'LARGE_BYTES', 64 * 1024)
    monkeypatch.setattr(files, 'PART_BYTES', 32 * 1024)
    monkeypatch.setattr(files, 'MAX_LARGE_TOTAL', 300 * 1024)
    first, second = files.Receiving('alice', None), files.Receiving('alice', None)
    try:
        first.add(b'x' * 200 * 1024)
        written = _originals()
        with pytest.raises(files.TableError, match='2 GB') as refused:
            second.add(b'y' * 120 * 1024)
        assert refused.value.status == 507 and _originals() == written
    finally:
        first.close()
        second.close()
    third = files.Receiving('alice', None)  # beide beendet: der Platz ist wieder frei
    try:
        third.add(b'z' * 120 * 1024)
    finally:
        third.close()
    assert files._COMING == {}


def test_r9_without_an_announced_size_the_room_is_checked_again_once_the_file_is_large(world, place, monkeypatch):
    """Prüfbefund 6: ohne Content-Length prüft der Anfang nur 4 MB; wird die Datei groß, zählt vor dem ersten Teil der
    Platz für die größte Datei, die sie werden darf."""
    monkeypatch.setattr(files, 'LARGE_BYTES', 64 * 1024)
    monkeypatch.setattr(files, 'PART_BYTES', 32 * 1024)
    needed = []
    monkeypatch.setattr(files.shutil, 'disk_usage', lambda path: needed.append(path) or SimpleNamespace(free=10 * MiB))
    receiving = files.Receiving('alice', None)
    try:
        receiving.add(b'x' * 32 * 1024)  # noch klein: nichts geprüft
        assert needed == []
        with pytest.raises(files.TableError, match='zu wenig Platz') as refused:
            receiving.add(b'x' * 64 * 1024)
        assert refused.value.status == 507 and _originals() == []
    finally:
        receiving.close()


def test_names_and_kinds_are_checked(world, place):
    assert _send(world, place.project, 'bild.png', b'1;2\n').status_code == 415
    assert _send(world, place.project, 'leer.csv', b'').status_code == 400
    answer = _send(world, place.project, '../../ordner/kasse.csv', b'Nr\n1\n')
    assert answer.status_code == 200 and answer.json()['name'] == 'kasse.csv'
    wrong = _send(world, place.project, 'kurz.csv', b'Nr\n1\n2\n', **{'content-length': '4'})
    assert wrong.status_code in (400, 413) and len(_copies()) == 1


def test_another_file_of_the_same_name_gets_a_number(world, place, tables):  # noqa: F811
    names = [
        _send(world, place.project, name, data).json()['name']
        for name, data in (
            ('kasse.csv', b'Nr\n1\n'),
            ('kasse.csv', b'Nr\n2\n'),
            ('kasse.csv', b'Nr\n1\n'),
            ('KASSE.csv', b'Nr\n3\n'),
        )
    ]
    assert names == ['kasse.csv', 'kasse (2).csv', 'kasse.csv', 'KASSE (3).csv']  # derselbe Inhalt behält seinen Namen
    tables.file('alice', place.project, 'bar.csv', b'Nr\n4\n')  # auch eine hochgeladene Projektdatei zählt
    assert _send(world, place.project, 'bar.csv', b'Nr\n5\n').json()['name'] == 'bar (2).csv'
    assert sorted((item['title'] for item in _listed(world, place.project)), key=str.casefold) == [
        'bar (2).csv',
        'kasse (2).csv',
        'KASSE (3).csv',
        'kasse.csv',
    ]


# ---------------------------------------------------------------- R1 · fremdes Vorhaben


def test_r1_a_file_of_another_vorhaben_or_person_is_never_read(world, place):
    sent = _send(world, place.project, 'kasse.csv', _csv(5 * MiB, MARKER)).json()
    small = _send(world, place.project, 'klein.csv', b'Nr;Text\n1;' + MARKER.encode() + b'\n').json()
    other = _vorhaben(world, 'Bar')
    for upload in (sent['upload'], small['upload'], 'file:' + 'f' * 64, sent['revision'], 'store:' + 'a' * 32):
        answer = _start(world, other, upload)
        assert answer.status_code == 404, (upload, answer.text)
    assert world.client.delete(f'/api/projects/{other}/tables/{sent["revision"]}').status_code == 404
    assert _listed(world, other) == []
    world.as_user('bob')
    bobs = _vorhaben(world, 'Bobs')
    for project in (bobs, place.project):
        for upload in (sent['upload'], small['upload']):
            assert _start(world, project, upload).status_code == 404
        assert world.client.delete(f'/api/projects/{project}/tables/{sent["revision"]}').status_code == 404
    assert _send(world, place.project, 'fremd.csv', b'Nr\n1\n').status_code == 404
    world.as_user('alice')
    assert {item['title'] for item in _listed(world, place.project)} == {'kasse.csv', 'klein.csv'}


# ---------------------------------------------------------------- R11 · 24 belegte Plätze


def test_r11_tables_take_no_place_among_the_project_files_and_no_text_into_the_project(world, place):
    from myai import project_workspace as shelf
    from myai.base.database import Project

    for number in range(24):
        upload = place.uploads.add('alice', f'Datei {number}'.encode(), f'notiz-{number}.txt')
        with assistant.SessionLocal() as db, db.begin():
            db.add(ProjectSource(id=f'quelle-{number}', project_id=place.project, kind='file', reference=upload,
                                 title=f'notiz-{number}.txt', content=f'Datei {number}'))  # fmt: skip
    for month in range(1, 25):
        data = f'Monat;Betrag;Text\n{month};{month},50 €;{MARKER}\n'.encode()
        upload = _send(world, place.project, f'kasse-{month:02d}.csv', data).json()['upload']
        assert _opened(world, place.project, upload)['name'] == f'kasse-{month:02d}.csv'
    with assistant.SessionLocal() as db:
        assert db.query(ProjectSource).filter_by(project_id=place.project).count() == 24
        project = db.get(Project, place.project)
        shown = json.dumps(shelf.project_files(db, 'alice', project), ensure_ascii=False)
        sources = ' '.join(row.content or '' for row in db.query(ProjectSource))
    assert MARKER not in shown and MARKER not in sources and 'kasse-01.csv' not in shown
    assert len(_listed(world, place.project)) == 24


# ---------------------------------------------------------------- Dieselbe Datei


def test_the_same_content_is_kept_once(world, place):
    first = _send(world, place.project, 'kasse.csv', _csv(5 * MiB)).json()
    again = _send(world, place.project, 'kasse-kopie.csv', _csv(5 * MiB)).json()
    other = _vorhaben(world, 'Bar')
    elsewhere = _send(world, other, 'kasse.csv', _csv(5 * MiB)).json()
    assert first['revision'] == again['revision'] == elsewhere['revision']
    assert len(_originals()) == 1 and len(_copies()) == 1
    assert [item['title'] for item in _listed(world, place.project)] == ['kasse-kopie.csv']
    assert [item['title'] for item in _listed(world, other)] == ['kasse.csv']


def test_a_file_left_out_of_the_backup_is_assigned_again_only_with_exactly_its_content(world, place, monkeypatch):
    """A3 Schritt 6, „Datei zuordnen“: after a restore the large file waits (an absent copy); another file is refused
    and leaves nothing behind, the same one is here again."""
    monkeypatch.setattr(files, 'LARGE_BYTES', 64 * 1024)  # groß ab 64 KB: derselbe Weg, ein Bruchteil der Zeit
    monkeypatch.setattr(files, 'PART_BYTES', 32 * 1024)
    data = _csv(200 * 1024)
    sent = _send(world, place.project, 'gross.csv', data).json()
    with assistant.SessionLocal.begin() as db:  # wie nach einer Rücksicherung ohne die große Datei
        db.query(ProjectTableCopy).delete()
        db.add(ProjectTableCopy(owner='alice', revision=sent['revision'], place='', size=len(data), absent=True))
    [listed] = _listed(world, place.project)
    assert listed['state'] == 'omitted'
    assert _start(world, place.project, sent['upload']).status_code == 404

    def assign(content):
        return world.client.post(
            f'{TABLES}/projects/{place.project}/table-files?name=anders.csv&revision={sent["revision"]}',
            content=content,
        )

    before = _originals()
    wrong = assign(_csv(200 * 1024, marker='Lager'))
    assert wrong.status_code == 409 and 'andere Datei' in wrong.json()['detail']
    assert _originals() == before and list(_copies().values()) == ['']
    assert [item['title'] for item in _listed(world, place.project)] == ['gross.csv']
    right = assign(data)
    assert right.status_code == 200 and right.json()['revision'] == sent['revision']
    [listed] = _listed(world, place.project)
    assert (listed['title'], listed['state']) == ('gross.csv', 'here')
    assert _opened(world, place.project, sent['upload'])['name'] == 'gross.csv'


# ---------------------------------------------------------------- R7 · Löschwege (auf diesem Gerät)


def test_r7_removing_a_file_keeps_it_a_day_for_undo(world, place, monkeypatch):
    monkeypatch.setattr(files, 'LARGE_BYTES', 64 * 1024)  # groß ab 64 KB: derselbe Weg, ein Bruchteil der Zeit
    monkeypatch.setattr(files, 'PART_BYTES', 32 * 1024)
    sent = _send(world, place.project, 'kasse.csv', _csv(200 * 1024)).json()
    assert sent['large']
    table = _opened(world, place.project, sent['upload'])
    assert _cmd(world, place.project, 'zeilen', _all_rows(table['access'])).status_code == 200
    removed = world.client.delete(f'/api/projects/{place.project}/tables/{sent["revision"]}')
    assert removed.status_code == 200 and removed.json()['name'] == 'kasse.csv'
    assert _listed(world, place.project) == []
    assert _cmd(world, place.project, 'zeilen', _all_rows(table['access'])).status_code == 404
    with assistant.SessionLocal() as db:
        assert db.query(ProjectTable).count() == 0
    assert len(_originals()) == 1  # „Rückgängig“ geht noch
    assert _start(world, place.project, sent['upload']).status_code == 404
    restored = world.client.post(f'/api/projects/{place.project}/tables/{sent["revision"]}/restore')
    assert restored.status_code == 200
    assert [item['title'] for item in _listed(world, place.project)] == ['kasse.csv']
    assert _opened(world, place.project, sent['upload'])['name'] == 'kasse.csv'

    world.client.delete(f'/api/projects/{place.project}/tables/{sent["revision"]}')
    table_store.tidy()
    assert len(_originals()) == 1
    later = files._now() + files.KEEP_REMOVED_SECONDS * 1_000_000 + 1
    monkeypatch.setattr(files, '_now', lambda: later)
    table_store.tidy()
    assert _originals() == [] and _copies() == {}
    restored = world.client.post(f'/api/projects/{place.project}/tables/{sent["revision"]}/restore')
    assert restored.status_code == 410
    assert _send(world, place.project, 'kasse.csv', _csv(200 * 1024)).status_code == 200  # wieder hochladen geht


def test_r7_a_normal_file_leaves_the_attachments_when_nothing_names_it(world, place, monkeypatch):
    sent = _send(world, place.project, 'klein.csv', b'Nr\n1\n').json()
    upload = _copies()[sent['revision']].removeprefix('upload:')
    world.client.delete(f'/api/projects/{place.project}/tables/{sent["revision"]}')
    later = files._now() + files.KEEP_REMOVED_SECONDS * 1_000_000 + 1
    monkeypatch.setattr(files, '_now', lambda: later)
    table_store.tidy()
    assert place.removed == [('alice', {upload})] and _copies() == {}


def test_r7_project_and_account_take_the_directory(world, place):
    sent = _send(world, place.project, 'kasse.csv', _csv(5 * MiB)).json()
    _opened(world, place.project, sent['upload'])
    assert [item['title'] for item in _listed(world, place.project)] == ['kasse.csv'] and len(_originals()) == 1
    assert _opened(world, place.project, sent['upload'])['name'] == 'kasse.csv'
    gone = world.client.delete('/api/projects/by-name/Café')
    assert gone.status_code == 200, gone.text
    table_store.tidy()
    with assistant.SessionLocal() as db:
        assert db.query(ProjectTableFile).count() == 0
    assert _originals() == [] and _copies() == {}


def test_r7_forgetting_an_account_takes_its_large_originals(world, place):
    _send(world, place.project, 'kasse.csv', _csv(5 * MiB))
    table_store.forget_owner('alice')
    assert _originals() == [] and _copies() == {}


def test_receiving_stopped_half_way_leaves_nothing(world, place):
    receiving = files.Receiving('alice', None)
    receiving.add(b'x' * (9 * MiB))
    assert len(_originals()) == 1
    receiving.close()
    assert _originals() == []


# ---------------------------------------------------------------- R22 · Zustände


@pytest.mark.parametrize('entry_state', ['here', 'removed'])
@pytest.mark.parametrize('large', [False, True])
@pytest.mark.parametrize('copy', ['local', 'absent', 'none'])
@pytest.mark.parametrize('home', ['pc', 'phone'])
def test_r22_every_combination_has_exactly_one_state(entry_state, large, copy, home, monkeypatch):
    monkeypatch.setattr(files, '_lost', lambda copy: False)  # eine fehlende große Datei prüfen eigene Fälle
    found = SimpleNamespace(
        state=entry_state,
        large=large,
        home=home,
        home_name='Büro' if home == 'pc' else 'Handy',
        size=38_000_000,
        at=1_765_276_800_000_000,
    )  # 9.12.2025 · fmt: skip
    kept = None if copy == 'none' else SimpleNamespace(absent=copy == 'absent', place='store:' + '0' * 32)
    code, words = files.state(found, kept, 'pc')
    expected = (
        ('removed', 'Am 9.12. entfernt.') if entry_state == 'removed'
        else ('here', f'Nur auf diesem {found.home_name} · 38 MB' if large else '') if copy == 'local'
        else ('omitted', 'War nicht in der Sicherung.') if copy == 'absent'
        else ('on_pc', 'Diese Datei liegt auf dem anderen PC.') if large
        else ('coming', 'Kommt beim nächsten Abgleich.')  # Prüfbefund 7: auch auf einem zweiten PC
    )  # fmt: skip
    assert (code, words) == expected


def test_parts_read_as_one_file(tmp_path, monkeypatch):
    monkeypatch.setattr(files, 'PART_BYTES', 10)
    monkeypatch.setattr(files, 'read_part', lambda path: path.read_bytes())
    data = bytes(range(37))
    parts = []
    for index in range(4):
        path = tmp_path / f'{index:04d}'
        path.write_bytes(data[index * 10 : index * 10 + 10])
        parts.append(path)
    original = files.Original(parts=parts, size=len(data))
    handle = original.file()
    handle.seek(-5, 2)
    assert handle.read() == data[-5:]
    handle.seek(8)
    assert handle.read(5) == data[8:13] and handle.tell() == 13
    assert b''.join(original.chunks()) == data == original.whole()
    assert original.revision == files.Original(data).revision
    parts[2].write_bytes(b'kurz')
    with pytest.raises(files.TableError):
        list(files.Original(parts=parts, size=len(data)).chunks())
    assert BytesIO(data).read() == data


def test_r2_parts_of_a_large_file_are_never_plain_text_in_a_protected_profile(tmp_path, monkeypatch):
    """Prüfbefund 1: im geschützten Profil liegt jeder Teil verschlüsselt, auch was ein hartes Ende liegen lässt;
    lässt sich ein Teil nicht schützen, gibt es einen Fehler statt Klartext."""
    from myai.app import brain_json

    monkeypatch.setattr(brain_json, '_directory', None)
    monkeypatch.setattr(brain_json, '_codec', None)
    brain_json.configure(tmp_path, b'k' * 32)
    monkeypatch.setattr(files, 'folder', lambda: tmp_path / 'tables' / 'originals')
    monkeypatch.setattr(files.Receiving, '_reserve', lambda self: None)  # Platz und 2 GB prüfen eigene Fälle
    monkeypatch.setattr(files, 'LARGE_BYTES', 64)
    monkeypatch.setattr(files, 'PART_BYTES', 32)
    data = (MARKER + ';1\n').encode() * 8
    receiving = files.Receiving('alice', None)
    receiving.add(data)  # ein hartes Ende hier: die Teile bleiben liegen, nie lesbar
    # Nur die Teile: der Ordner der Datei hat einen zufälligen Namen und kann selbst mit „0“ beginnen.
    written = sorted(path for path in (tmp_path / 'tables' / 'originals').rglob('0*') if path.is_file())
    assert written and all(MARKER.encode() not in path.read_bytes() for path in written)
    assert all(path.read_bytes().startswith(brain_json.MAGIC) for path in written)
    assert b''.join(files.read_part(path) for path in written) == data[: 32 * len(written)]
    monkeypatch.setattr(files, 'folder', lambda: tmp_path.parent / 'woanders' / 'originals')
    with pytest.raises(files.TableError, match='nicht geschützt'):
        files.Receiving('alice', None).add(data)
    assert not (tmp_path.parent / 'woanders' / 'originals').exists() or not any(
        path.is_file() and MARKER.encode() in path.read_bytes() for path in (tmp_path.parent / 'woanders').rglob('*')
    )


# ---------------------------------------------------------------- Ablage C · große Tabelle als ganze Datei


def test_a_large_original_in_the_myai_folder_is_read_from_there_and_says_when_it_changed(world, place, tmp_path,
                                                                                         monkeypatch):  # fmt: skip
    """Liegt das Original im MyAI-Ordner, liest MyAI es dort als ganze Datei; außen geändert sagt es das (409),
    gelöscht „fehlt“ (404). Die Teile in MyAI braucht es dann nicht."""
    data = _csv(4 * MiB + 1)
    sent = _send(world, place.project, 'kasse.csv', data).json()
    store_id = _copies()[sent['revision']].removeprefix('store:')
    folder_file = tmp_path / 'MyAI' / 'Projekte' / 'Café' / 'kasse.csv'
    folder_file.parent.mkdir(parents=True)
    folder_file.write_bytes(data)
    monkeypatch.setattr(files, 'in_folder', lambda found: folder_file if found == store_id else None)
    monkeypatch.setattr(ablage, 'current', lambda: SimpleNamespace(folder=tmp_path / 'MyAI'))
    monkeypatch.setattr(ablage, 'status', lambda: (ablage.REACHABLE, ''))
    for part in (files.folder() / store_id).iterdir():
        part.unlink()
    original = files.read('alice', sent['revision'], place.uploads)
    assert original.whole() == data and original.revision == sent['revision']
    assert b''.join(original.chunks()) == data and original.file().read() == data
    folder_file.write_bytes(data[:-1] + b'y')
    with pytest.raises(files.TableError) as changed:
        files.read('alice', sent['revision'], place.uploads)
    assert changed.value.status == 409 and 'außerhalb von MyAI geändert' in str(changed.value)
    folder_file.unlink()
    with pytest.raises(files.TableError) as missing:
        files.read('alice', sent['revision'], place.uploads)
    assert missing.value.status == 404 and 'fehlt in deinem MyAI-Ordner' in str(missing.value)
