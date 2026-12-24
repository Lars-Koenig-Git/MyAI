"""Paket 14c Schritt 4: Herunterladen. Ergebnis und Buchungen als Excel und CSV, als Vorgang mit Fortschritt und
„Abbrechen“, wieder eingelesen mit den Lesern, die MyAI selbst nutzt. Nur erfundene Daten.

Die Fälle heißen wie im Plan (``.work/plan-14c.md`` Abschnitt 4: C7, X1, X2, X3, X5).
"""

from decimal import Decimal
import os
import re
import tempfile
import time
import zipfile
from io import BytesIO
from types import SimpleNamespace

import pytest

from test_assistant_credentials import database  # noqa: F401
from tables_welt import (  # noqa: F401
    TABLES,
    _anmelden,
    _behalten,
    _cafe,
    _cmd,
    _open,
    _vorhaben,
    tables,
    world,
)
from test_table_files import place  # noqa: F401
from test_table_jobs import _cancel, _done, _until, fresh_jobs  # noqa: F401
from test_table_update import cafe  # noqa: F401
from myai import assistant
from myai.base.database import ProjectTable
from myai.engine.csv_reader import iter_csv_rows
from myai.engine.xlsx_reader import iter_xlsx_rows
from myai.tables import export, jobs
from tools import table_samples


def _vorschlag(world, project, key, index=0):
    return _cmd(world, project, 'vorschlag', {'tabelle': key}).json()['output']['vorschlaege'][index]


def _vor_12(world, project, key):
    """C1: „Umsatz nach Wochentag“ vor 12 Uhr."""
    erst = _vorschlag(world, project, key)
    angebote = _cmd(world, project, 'vorschlag', {'tabelle': key}).json()['output']['angebote']
    zeit = next(item for item in angebote if item['col'] == 4)
    vor_12 = next(wahl for wahl in zeit['wahl'] if wahl['text'] == 'vor 12 Uhr')
    return erst | {'auswahl': erst['auswahl'] | {'filter': [vor_12['filter']]}}


def _export(world, project, key, wahl, form, umfang):
    eingabe = {'tabelle': key, 'auswahl': wahl['auswahl'], 'rechnung': wahl['rechnung'],
               'darstellung': wahl['darstellung'], 'format': form, 'umfang': umfang}  # fmt: skip
    res = _cmd(world, project, 'export', eingabe)
    assert res.status_code == 200, res.text
    return res.json()['output']


def _file(world, project, job):
    return world.client.get(f'{TABLES}/projects/{project}/tables/imports/{job}/file')


def _fertig(world, project, key, wahl, form, umfang):
    job = _export(world, project, key, wahl, form, umfang)
    done = _done(world, project, job['job'])
    assert done['state'] == 'done', done
    res = _file(world, project, job['job'])
    assert res.status_code == 200, res.text
    return done, res


def _sheets(data):
    """{Blattname: [Zeile als Liste]} wie ``xlsx_reader`` sie liest."""
    found = {}
    for name, cells in iter_xlsx_rows(data):
        if cells is None:
            found[name] = []
            continue
        row = [''] * (max(column for column, _ in cells) if cells else 0)
        for column, value in cells:  # Spalten ab 1
            row[column - 1] = str(value)
        found[name].append(row)
    return found


def _sheet_xml(data, index=1):
    with zipfile.ZipFile(BytesIO(data)) as archive:
        return archive.read(f'xl/worksheets/sheet{index}.xml').decode()


def test_c7_result_and_bookings_read_back_with_the_same_values(world, tables):
    """C7: CSV und Excel des Cafés vor 12 Uhr, wieder eingelesen: dieselben Werte; Geld als Zahl 17,5 mit zwei
    Stellen, nicht als Text; Mittwoch „keine Daten“, nie 0; die Angaben nennen die Fassung."""
    projekt, key = _cafe(world, tables)
    wahl = _vor_12(world, projekt, key)

    done, res = _fertig(world, projekt, key, wahl, 'csv', 'ergebnis')
    assert re.fullmatch(r'Umsatz nach Wochentag · Dezember 2026 – Stand \d{4}-\d\d-\d\d \d\d-\d\d\.csv', done['file'])
    assert res.headers['content-type'] == 'text/csv; charset=utf-8'
    assert "filename*=UTF-8''Umsatz%20nach%20Wochentag" in res.headers['content-disposition']
    assert res.content.startswith('﻿'.encode()) and b'\r\n' in res.content
    assert list(iter_csv_rows(res.content)) == [
        ['Wochentag', 'Buchungen', 'Bons', 'Umsatz'],
        ['Montag', '3', '2', '10,00'],
        ['Dienstag', '1', '1', '7,50'],
        ['Mittwoch', '', '', 'keine Daten'],
        ['Gesamt', '4', '3', '17,50'],
    ]

    done, res = _fertig(world, projekt, key, wahl, 'xlsx', 'ergebnis')
    assert done['file'].endswith('.xlsx') and done['total'] == done['rows'] == 4
    sheets = _sheets(res.content)
    assert list(sheets) == ['Ergebnis', 'Angaben']
    assert sheets['Ergebnis'][4] == ['Gesamt', '4', '3', '17.5']
    xml = _sheet_xml(res.content)
    assert '<f>' not in xml
    gesamt = re.search(r'<c r="D5" s="(\d+)"><v>([^<]+)</v></c>', xml)  # eine Zahl, kein Text (kein t="s")
    assert gesamt and Decimal(gesamt[2]) == Decimal('17.5')
    with zipfile.ZipFile(BytesIO(res.content)) as archive:
        styles = archive.read('xl/styles.xml').decode()
    assert '#,##0.00 &quot;€&quot;' in styles
    angaben = dict(row[:2] for row in sheets['Angaben'][1:])
    assert angaben['Titel'] == 'Umsatz nach Wochentag · Dezember 2026'
    assert angaben['Filter'] == 'vor 12 Uhr' and angaben['Datei'] == 'kasse.csv'
    assert angaben['Zeitraum'] == 'Mo 7.12.–Di 8.12.2026'
    assert len(angaben['Fassung der Datei']) == 64 and len(angaben['Lesart']) == 64

    done, res = _fertig(world, projekt, key, wahl, 'csv', 'buchungen')
    rows = list(iter_csv_rows(res.content))
    assert rows[0] == ['Filiale', 'Datum', 'Tag', 'Zeit', 'Bon', 'Artikel', 'Positionsbetrag']
    assert rows[1:] == [
        ['Mitte', '07.12.2026', 'Montag', '09:00', 'A', 'Cappuccino', '3,50'],
        ['Mitte', '07.12.2026', 'Montag', '09:00', 'A', 'Croissant', '2,50'],
        ['Mitte', '07.12.2026', 'Montag', '11:30', 'B', 'Quiche', '4,00'],
        ['Mitte', '08.12.2026', 'Dienstag', '10:00', 'C', 'Frühstück klein', '7,50'],
    ]

    done, res = _fertig(world, projekt, key, wahl, 'xlsx', 'buchungen')
    sheets = _sheets(res.content)
    assert list(sheets) == ['Buchungen', 'Angaben'] and len(sheets['Buchungen']) == 5
    # Datum und Uhrzeit als Datumszellen: der Leser gibt sie in ISO-Form zurück.
    assert sheets['Buchungen'][1] == ['Mitte', '2026-12-07', 'Montag', '09:00:00', 'A', 'Cappuccino', '3.5']
    angaben = dict(row[:2] for row in sheets['Angaben'][1:])
    assert angaben['Zeilen'] == '4' and len(angaben['Auswahl']) == 64


def _kasse(world, tables, lines, name='notizen.csv'):
    _anmelden(world, 'alice')
    project = _vorhaben(world, 'Kasse')
    upload = tables.file('alice', project, name, ('\r\n'.join(lines) + '\r\n').encode())
    return project, _open(world, project, upload).json()['table']['access']


def test_x1_a_cell_never_runs_as_a_formula(world, tables):
    """X1: ``=1+2``, ``+49 …`` und ``@x`` bekommen im CSV ein Apostroph, ``-3`` bleibt eine Zahl; in Excel sind alle
    vier Textzellen, keine Formel."""
    notizen = ['=1+2', '+49 170 1234567', '-3', '@x', 'Kaffee']
    project, key = _kasse(
        world,
        tables,
        [
            'Datum;Zeit;Bon;Notiz;Betrag',
            *(f'07.12.2026;09:{index:02d};{index + 1};{notiz};{index + 1},50 €' for index, notiz in enumerate(notizen)),
        ],
    )
    wahl = _vorschlag(world, project, key)
    _, res = _fertig(world, project, key, wahl, 'csv', 'buchungen')
    rows = list(iter_csv_rows(res.content))
    assert [row[3] for row in rows[1:]] == ["'=1+2", "'+49 170 1234567", '-3', "'@x", 'Kaffee']
    assert [row[4] for row in rows[1:]] == ['1,50', '2,50', '3,50', '4,50', '5,50']
    _, res = _fertig(world, project, key, wahl, 'xlsx', 'buchungen')
    xml = _sheet_xml(res.content)
    assert '<f>' not in xml
    for row in range(2, 7):
        assert re.search(rf'<c r="D{row}" t="s"', xml)  # Text, als geteilte Zeichenkette
    assert [row[3] for row in _sheets(res.content)['Buchungen'][1:]] == notizen
    assert export.safe(' \t=SUMME(A1)') == "' \t=SUMME(A1)" and export.safe('-0,5') == '-0,5'


def _angehalten(monkeypatch):
    """Hält den Export nach dem ersten Stück Buchungen an, bis ``weiter`` gesetzt ist."""
    import threading

    from myai.tables import store

    gelesen, weiter = threading.Event(), threading.Event()
    real = store.Table.bookings

    def bookings(self, fixed, auswahl, after, limit):
        found = real(self, fixed, auswahl, after, limit)
        if after:
            gelesen.set()
            assert weiter.wait(30)
        return found

    monkeypatch.setattr(export, 'CHUNK', 2)
    monkeypatch.setattr(store.Table, 'bookings', bookings)
    return gelesen, weiter


def _schichten_weg():
    """Die Schichten aller Lesarten verschwinden aus den aufbereiteten Dateien (wie verdrängt, ``reading.MAX_LAYERS``)."""
    import sqlite3
    from contextlib import closing

    from myai.tables import store

    with assistant.SessionLocal() as db:
        prepared = {row.prepared for row in db.query(ProjectTable)}
    for name in prepared:
        with closing(sqlite3.connect(store._path(name))) as connection:
            connection.execute('DELETE FROM layers')
            connection.commit()


def test_x2_a_running_export_keeps_its_version_or_ends_with_a_sentence(world, place, cafe, monkeypatch):
    """X2: Während der Export läuft, kommt eine neue Fassung der Datei: die Datei hat genau die alte Fassung und nennt
    sie. Verschwindet die Schicht der Lesart währenddessen, endet der Export mit einem Satz und ohne Datei."""
    from test_table_update import _preview, _take, _table

    key, project = cafe, place.project
    wahl = _vorschlag(world, project, key)
    alt_revision = _cmd(world, project, 'tabellen', {}).json()['output']['tabellen'][0]['quelle']
    neu = _table(world, place, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    shown = _preview(world, place, key, neu)
    gelesen, weiter = _angehalten(monkeypatch)
    job = _export(world, project, key, wahl, 'xlsx', 'buchungen')
    assert gelesen.wait(30)
    assert _take(world, place, key, neu, shown).status_code == 200  # Januar geändert, während der Export läuft
    weiter.set()
    done = _done(world, project, job['job'])
    assert done['state'] == 'done', done
    sheets = _sheets(_file(world, project, job['job']).content)
    angaben = dict(row[:2] for row in sheets['Angaben'][1:])
    assert angaben['Fassung der Datei'] == alt_revision
    assert [row[6] for row in sheets['Buchungen'][1:]] == ['3.5', '2.5', '4', '7.5', '5']  # C noch 7,50 €

    gelesen.clear()
    weiter.clear()
    job = _export(world, project, key, wahl, 'csv', 'buchungen')
    assert gelesen.wait(30)
    _schichten_weg()
    weiter.set()
    done = _done(world, project, job['job'])
    assert (done['state'], done['message']) == ('failed', export.CHANGED)
    assert _file(world, project, job['job']).status_code == 404
    assert not (export.folder() / job['job']).exists()


def test_x6_a_kept_view_downloads_exactly_its_version(world, tables):
    """X6: „Herunterladen“ an einer Kachel schreibt genau die genannte Fassung der Ansicht (nicht, was die Seite
    sonst schickt); die Datei heißt wie die Kachel, „Angaben“ nennt Ansicht und Fassung und sagt, wenn die Spalten
    inzwischen anders gelesen werden. Eine Kachel einer anderen Tabelle gilt hier nicht."""
    projekt, key = _cafe(world, tables)
    erst = _vorschlag(world, projekt, key)
    vor_12 = _vor_12(world, projekt, key)
    out = _behalten(world, projekt, key, vor_12, titel='Vormittag').json()['output']
    neu = _cmd(world, projekt, 'ansicht-aendern', {'view_id': out['view_id'], 'erwartet': out['revision'],
                                                   'tabelle': key, 'auswahl': erst['auswahl']})  # fmt: skip
    assert neu.status_code == 200, neu.text

    def an_der_kachel(revision, form='xlsx', umfang='ergebnis', tabelle=key):
        eingabe = {'tabelle': tabelle, 'auswahl': erst['auswahl'], 'format': form, 'umfang': umfang,
                   'view_id': out['view_id'], 'view_revision': revision}  # fmt: skip
        return _cmd(world, projekt, 'export', eingabe)

    job = an_der_kachel(out['revision']).json()['output']
    done = _done(world, projekt, job['job'])
    assert done['state'] == 'done' and done['file'].startswith('Vormittag – Stand '), done
    sheets = _sheets(_file(world, projekt, job['job']).content)
    assert sheets['Ergebnis'][-1] == ['Gesamt', '4', '3', '17.5']
    angaben = dict(row[:2] for row in sheets['Angaben'][1:])
    assert angaben['Ansicht'] == 'Vormittag' and angaben['Fassung der Ansicht'] == out['revision']
    assert angaben['Filter'] == 'vor 12 Uhr' and 'Hinweis' not in angaben

    # Die jetzige Fassung (ohne Marke), nachdem die Spalten anders gelesen werden: der Hinweis steht dabei.
    lesart = _cmd(world, projekt, 'deutung', {'tabelle': key}).json()['output']['lesart']
    anders = _cmd(world, projekt, 'deutung-aendern', {'tabelle': key, 'erwartet': lesart,
                                                     'aenderung': {'art': 'zeile', 'zeile': 2, 'wert': 'skip'}})  # fmt: skip
    assert anders.status_code == 200, anders.text
    job = an_der_kachel(neu.json()['output']['revision'], 'csv', 'buchungen').json()['output']
    done = _done(world, projekt, job['job'])
    assert done['state'] == 'done' and done['file'].startswith('Vormittag – Buchungen – Stand '), done
    job = an_der_kachel(neu.json()['output']['revision']).json()['output']
    angaben = dict(
        row[:2]
        for row in _sheets(_file(world, projekt, _done(world, projekt, job['job'])['job']).content)['Angaben'][1:]
    )
    assert angaben['Filter'] == 'keine' and angaben['Fassung der Ansicht'] == neu.json()['output']['revision']
    assert angaben['Hinweis'] == 'Die Spalten werden inzwischen anders gelesen als beim Behalten der Ansicht.'

    upload = tables.file('alice', projekt, 'kasse-neu.csv', table_samples.cafe_csv({'C': 800}, total=2300))
    andere = _open(world, projekt, upload).json()['table']['access']
    fremd = an_der_kachel(out['revision'], tabelle=andere)
    assert (fremd.status_code, fremd.json()['detail']) == (409, 'Diese Ansicht gehört zu einer anderen Tabelle.')


def test_x5_withdrawing_the_permission_leaves_no_file(world, tables, monkeypatch):
    """X5: Endet die Erlaubnis während des Exports, gibt es keine Datei, und die Zwischendatei ist weg."""
    projekt, key = _cafe(world, tables)
    wahl = _vorschlag(world, projekt, key)
    gelesen, weiter = _angehalten(monkeypatch)
    job = _export(world, projekt, key, wahl, 'xlsx', 'buchungen')
    assert gelesen.wait(30)
    tables.store.withdraw(owner='alice')
    vorgang = jobs._jobs[job['job']]
    assert (vorgang.state, vorgang.status) == ('failed', 403)  # sofort, nicht erst nach dem Packen
    weiter.set()
    _until(lambda: not (export.folder() / job['job']).exists())
    assert _file(world, projekt, job['job']).status_code == 404  # die Seite findet den Vorgang nicht mehr


def test_the_file_lies_protected_in_a_protected_profile_and_goes_when_no_job_holds_it(
    world, tables, tmp_path, monkeypatch
):
    """Im geschützten Profil liegen die Teile der fertigen Datei nur verschlüsselt; die Route gibt sie lesbar aus.
    Was kein Vorgang mehr hält, räumt ``tidy`` weg (beim Start alles)."""
    import os

    from myai.app import brain_json

    projekt, key = _cafe(world, tables)
    wahl = _vorschlag(world, projekt, key)
    monkeypatch.setattr(brain_json, '_directory', None)
    monkeypatch.setattr(brain_json, '_codec', None)
    brain_json.configure(tmp_path, os.urandom(32))
    job = _export(world, projekt, key, wahl, 'csv', 'buchungen')
    assert _done(world, projekt, job['job'])['state'] == 'done'
    teile = list((export.folder() / job['job']).iterdir())
    assert [teil.name for teil in teile] == ['0000']
    roh = teile[0].read_bytes()
    assert roh.startswith(brain_json.MAGIC) and b'Cappuccino' not in roh
    assert 'Cappuccino' in _file(world, projekt, job['job']).content.decode('utf-8-sig')

    liegen = export.folder() / 'liegengeblieben'
    liegen.mkdir()
    export.tidy()
    assert sorted(path.name for path in export.folder().iterdir()) == [job['job']]  # der fertige bleibt
    monkeypatch.setattr(jobs, '_jobs', {})  # wie nach einem Neustart
    export.tidy()
    assert list(export.folder().iterdir()) == []


def test_limits_are_said_before_any_file_is_written(world, tables, monkeypatch):
    """Zu viele Zellen oder Zeilen für Excel: ein Satz statt einer Datei; als CSV geht es. Falsche Angaben des
    Pakets lehnt MyAI ab."""
    projekt, key = _cafe(world, tables)
    wahl = _vorschlag(world, projekt, key)
    monkeypatch.setattr(export, 'MAX_XLSX_CELLS', 20)
    res = _cmd(world, projekt, 'export', {'tabelle': key, 'auswahl': wahl['auswahl'], 'format': 'xlsx',
                                           'umfang': 'buchungen'})  # fmt: skip
    assert (res.status_code, res.json()['detail']) == (413, export.TOO_BIG)
    monkeypatch.setattr(export, 'MAX_SHEET_ROWS', 4)
    res = _cmd(world, projekt, 'export', {'tabelle': key, 'auswahl': wahl['auswahl'], 'format': 'xlsx',
                                           'umfang': 'buchungen'})  # fmt: skip
    assert (res.status_code, res.json()['detail']) == (413, export.TOO_MANY)
    assert _fertig(world, projekt, key, wahl, 'csv', 'buchungen')[0]['state'] == 'done'
    assert not export.folder().exists() or len(list(export.folder().iterdir())) == 1
    for falsch in (
        {'spalten': [], 'zeilen': []},
        {'spalten': [{'name': 'A', 'art': 'zahl'}], 'zeilen': [[{'wert': [1, 0]}]]},
        {'spalten': [{'name': 'A', 'art': 'text'}], 'zeilen': [['a', 'b']]},
    ):
        with pytest.raises(export.TableError):
            export._result(falsch)


# X3 mit 20.000 Buchungen; die Messung mit 200.000 macht ``tools/export_probe.py`` mit demselben Test.
X3_ZEILEN = int(os.environ.get('MYAI_EXPORT_ROWS', '20000'))


def test_x3_bookings_as_excel_with_progress_cancel_and_no_temporary_file(world, place, tmp_path, monkeypatch):
    """X3: viele Buchungen als Excel: der Fortschritt zählt, „Abbrechen“ wirkt sofort und lässt nichts liegen, die
    letzte Zeile ist in der Datei. XlsxWriter legt dabei keine Datei im Temp-Ordner an. Die Zeit steht in der
    Ausgabe des Tests."""
    from test_table_files import _opened, _send

    leer = tmp_path / 'temp'
    leer.mkdir()
    monkeypatch.setattr(tempfile, 'tempdir', str(leer))
    data = table_samples.cash_csv(X3_ZEILEN, 9)
    key = _opened(world, place.project, _send(world, place.project, 'kasse-gross.csv', data).json()['upload'])['access']
    wahl = {
        'auswahl': {'v': 1, 'zeilen': ['data']},
        'rechnung': {'art': 'anzahl', 'je': 'buchung'},
        'darstellung': {'art': 'tabelle'},
    }  # alle Buchungen

    job = _export(world, place.project, key, wahl, 'xlsx', 'buchungen')
    gesehen = _until(lambda: (lambda shown: shown if shown['rows'] > 0 else None)(
        jobs._jobs[job['job']].public()))  # fmt: skip
    assert gesehen['state'] == 'writing' and gesehen['total'] == X3_ZEILEN
    vorher = time.monotonic()
    assert _cancel(world, place.project, job['job']).json()['state'] == 'cancelled'
    assert time.monotonic() - vorher < 1
    _until(lambda: job['job'] not in export._writing)
    assert not (export.folder() / job['job']).exists()

    start = time.monotonic()
    job = _export(world, place.project, key, wahl, 'xlsx', 'buchungen')
    done = _done(world, place.project, job['job'], seconds=60 + X3_ZEILEN // 1000)
    res = _file(world, place.project, job['job'])
    dauer = time.monotonic() - start
    zeilen = f'{X3_ZEILEN:,}'.replace(',', '.')
    print(f'X3: {zeilen} Buchungen × 9 Spalten als Excel in {dauer:.1f} s, {len(res.content) / 1e6:.1f} MB')
    assert done['rows'] == done['total'] == X3_ZEILEN
    letzte = None
    for name, cells in iter_xlsx_rows(res.content, sheet=0):
        if cells:
            letzte = cells
    n = X3_ZEILEN - 1  # die letzte Buchung (table_samples._cash_row)
    assert [str(value) for _, value in letzte][:2] == [str(100_000 + n), f'2026-12-{1 + n % 28:02d}']
    assert list(leer.iterdir()) == []
