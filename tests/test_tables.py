"""Paket 14a (A1, A2): Tabellen erkennen, aufbereiten und nur gebunden herausgeben. Nur erfundene Daten.

Wie eine Tabelle gelesen wird (Lesart, Schicht, Zeilenarten), prüft ``test_table_reading.py``; hier liest ``PLAN``
nur so viel, wie Aufbereitung, Ablage und Rechte brauchen.
"""

from contextlib import closing
from decimal import Decimal
import hashlib
import re
import sqlite3
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from myai.base.database import (
    Base,
    Project,
    ProjectFileVersion,
    ProjectSource,
    ProjectTable,
    ProjectTableChoice,
    ProjectTableCleared,
    ProjectTableCopy,
    ProjectTableFile,
    ProjectTableReading,
    ProjectTableResult,
    ProjectTableUpdate,
    ProjectTableView,
    ProjectTableViewVersion,
)
from myai.engine.xlsx_reader import NumberValue, iter_xlsx_rows, iter_xlsx_table, xlsx_sheets
from myai.tables import formats, prepare, reading, source, store
from tools import table_samples


def _opener(path, *, read_only=False, create=False):
    mode = 'ro' if read_only else 'rwc' if create else 'rw'
    return sqlite3.connect(path.as_uri() + '?mode=' + mode, uri=True)


def _role(name, kinds, words, als=None, fallback=True):
    return {'name': name, 'kinds': kinds, 'words': words, 'as': als, 'fallback': fallback}


# Ein kleiner Rollenplan, wie ihn ein Paket mitbringt (das Beispiel-Paket hat einen größeren).
PLAN = {
    'roles': [
        _role('betrag', ['money', 'number'], ['betrag', 'amount', 'wert'], 'money'),
        _role('datum', ['date'], ['datum', 'date']),
        _role('uhrzeit', ['time'], ['zeit', 'time']),
        _role('bon', ['text', 'number'], ['bon', 'receipt'], 'text', False),
    ],
    'measure': 'betrag',
    'required': ['bon', 'datum'],
    'key': {'start': 'bon', 'extend': ['datum'], 'same': 'uhrzeit'},
    'checks': ['gesamt', 'total'],
    'fill': ['eur'],
    'weak': [],
    'headings': ['name', 'text'],
    'formats': [],
    'voids': None,
    'units': [{'unit': 'position', 'roles': ['betrag', 'bon'], 'repeat': True}],
}


def _meta(connection):
    """The meta of a prepared file; files prepared here without a source get a stand-in revision and sheet."""
    return {'revision': 'a' * 64, 'sheet_key': 'csv', **store._meta(connection)}


def _layer(target, plan=PLAN, opener=_opener):
    """MyAI's proposal for a prepared file and its layer: ``(connection, body, n, facts)``."""
    connection = opener(target)
    meta = _meta(connection)
    body, _ = reading.complete(connection, meta, plan)
    n, facts = reading.build(connection, meta, body, 1, lambda: None)
    connection.commit()
    return connection, body, n, facts


class Uploads:
    """The parts of the upload handler the tables use; files lie unencrypted in a test folder."""

    def __init__(self, root):
        self.root = root
        self.rows = {}

    def add(self, owner, data, suffix):
        upload = uuid4().hex + suffix
        path = self.root / upload
        path.write_bytes(data)
        self.rows[upload] = {'path': str(path), 'owner': owner}
        return upload

    def validate_upload_id(self, upload):
        return isinstance(upload, str) and upload in self.rows

    def reserve_upload(self, upload, *, owner, allow_admin=False):
        row = self.rows.get(upload)
        return dict(row) if row and row['owner'] == owner else None

    def _inside_upload_dir(self, path):
        return str(path).startswith(str(self.root))


@pytest.fixture
def world(tmp_path, monkeypatch):
    from myai.base import database

    engine = create_engine('sqlite:///' + str(tmp_path / 'app.db'))
    Base.metadata.create_all(
        engine,
        tables=[
            Project.__table__,
            ProjectSource.__table__,
            ProjectFileVersion.__table__,
            ProjectTable.__table__,
            ProjectTableChoice.__table__,
            ProjectTableReading.__table__,
            ProjectTableUpdate.__table__,
            ProjectTableCleared.__table__,
            ProjectTableFile.__table__,
            ProjectTableCopy.__table__,
            ProjectTableView.__table__,
            ProjectTableViewVersion.__table__,
            ProjectTableResult.__table__,
        ],
    )
    monkeypatch.setattr(database, 'SessionLocal', sessionmaker(bind=engine))
    monkeypatch.setattr(store, 'folder', lambda: tmp_path / 'tables')
    monkeypatch.setattr(store, '_opener', lambda: _opener)
    monkeypatch.setattr(store, '_line', store._Line())
    (tmp_path / 'uploads').mkdir()
    uploads = Uploads(tmp_path / 'uploads')
    store.withdraw()

    def project(owner, name):
        with database.SessionLocal() as db, db.begin():
            row = Project(id=str(uuid4()), owner=owner, name=name)
            db.add(row)
            return row.id

    def file(owner, project_id, name, data):
        upload = uploads.add(owner, data, '.' + name.rsplit('.', 1)[1])
        with database.SessionLocal() as db, db.begin():
            source = ProjectSource(
                id=str(uuid4()), project_id=project_id, kind='file', reference=upload, title=name, content=''
            )
            db.add(source)
        return upload

    yield type('World', (), {'uploads': uploads, 'project': staticmethod(project), 'file': staticmethod(file),
                             'folder': tmp_path / 'tables', 'session': database.SessionLocal})  # fmt: skip
    engine.dispose()


# ---------------------------------------------------------------- Erkennen


def test_values_in_german_and_english_writing():
    assert formats.dates('07.12.2026') == {'de': (formats.date(2026, 12, 7), None)}
    assert formats.dates('2026-12-07T09:30:00') == {'iso': (formats.date(2026, 12, 7), 570)}
    assert formats.dates('12/31/2026 9:30 pm') == {'mdy': (formats.date(2026, 12, 31), 1290)}
    assert set(formats.dates('03/04/2026')) == {'dmy', 'mdy'}
    assert formats.dates('31.02.2026') == {}
    assert (formats.minute('09:00'), formats.minute('9:30 pm'), formats.minute('12:00 am')) == (540, 1290, 0)
    assert formats.minute('24:00') is None and formats.minute('9:60') is None
    assert formats.numbers('1.234') == {'de': Decimal('1234'), 'en': Decimal('1.234')}
    assert formats.numbers('1,5') == {'de': Decimal('1.5')}
    assert formats.numbers('1,234.50') == {'en': Decimal('1234.50')}
    assert formats.numbers('12,50-') == {'de': Decimal('-12.50')}
    assert formats.amount('3,50 €') == ('EUR', {'de': Decimal('3.50')})
    assert formats.amount('€3.50') == ('EUR', {'en': Decimal('3.50')})
    assert formats.amount('EUR 1.234,56') == ('EUR', {'de': Decimal('1234.56')})
    assert formats.amount('-$1,234.56') == ('USD', {'en': Decimal('-1234.56')})
    # „3,505 €“ liest sich deutsch als 3,505 € (keine ganzen Cent) oder englisch als 3.505 €: beides bleibt offen.
    assert formats.amount('3,505 €') == ('EUR', {'de': Decimal('3.505'), 'en': Decimal('3505')})
    assert formats.ambiguous(formats.amount('3,505 €')[1]) and not formats.ambiguous(formats.amount('3,50 €')[1])
    assert formats.numbers('0012') == {} and formats.numbers('0,5') == {'de': Decimal('0.5')}  # führende Null: Text
    assert formats.amount('Euro') is None and formats.amount('€') is None
    # Excel rechnet binär; MyAI nimmt Excels eigene 15 Stellen und rechnet danach nur noch in ganzen Cent.
    assert formats.whole_units(formats.excel_number(NumberValue('22.500000000000004')), 2) == 2250
    assert formats.whole_units(Decimal('0.1'), 2) == 10 and formats.whole_units(Decimal('0.125'), 2) is None


def test_a_known_export_names_its_further_columns_by_heading_and_a_missing_one_is_just_missing():
    bericht = {
        'name': 'Bericht',
        'words': ['suchbegriff', 'kampagne', 'kosten'],
        'pins': {},
        'spalten': {
            'anfrage': ['suchbegriff'],
            'kosten': ['kosten'],
            'cpc': ['kosten pro klick'],
            'klicks': ['klicks', 'clicks'],
            'ergebnis': ['conversions'],
        },
    }
    plan = {**PLAN, 'formats': [bericht]}
    assert reading.checked_plan(plan) is plan
    heads = ['Suchbegriff', 'Kampagne', 'Kosten pro Klick', 'Kosten', 'Klicks']
    # ``Kosten`` is the heading itself, not the one that merely starts with it; a missing column is not in the answer
    assert reading.format_columns(plan, heads) == ('Bericht', {'anfrage': 1, 'kosten': 4, 'cpc': 3, 'klicks': 5})
    assert reading.format_columns(plan, ['Suchbegriff', 'Kampagne']) == (None, {})
    assert reading.format_columns({**PLAN, 'formats': []}, heads) == (None, {})
    for kaputt in ({'x y': ['a b']}, {'anfrage': []}, {'anfrage': 'suchbegriff'}, {'anfrage': ['Suchbegriff']}):
        with pytest.raises(reading.ReadingError):
            reading.checked_plan({**PLAN, 'formats': [{**bericht, 'spalten': kaputt}]})


def test_a_column_needs_nearly_all_cells_and_ambiguous_dates_stay_text():
    def kind(values, heading='', default='de'):
        stats = formats.Stats(heading)
        for value in values:
            stats.add(value)
        return stats.reading(default)

    assert kind(['07.12.2026'] * 9 + ['Gesamt']).kind == 'datum'
    assert kind(['07.12.2026'] * 8 + ['x', 'y']).kind == 'text'
    assert kind(['03/04/2026', '05/06/2026']).kind == 'text'  # Tag/Monat oder Monat/Tag: nicht raten
    assert kind(['03/04/2026', '13/06/2026']) == formats.Reading('datum', order='dmy')
    assert kind(['3,50', '2,50'], 'Betrag (€)') == formats.Reading('geld', 'de', None, 'EUR', 2, True)
    assert kind(['3,50', '2,55']) == formats.Reading('zahl', 'de', scale=2)
    assert kind(['1.234', '2.500'], default='en') == formats.Reading('zahl', 'en', scale=3)
    assert kind(['1.234', '2.500'], default='de') == formats.Reading('zahl', 'de', scale=0)
    assert kind(['3,50 €', '2,00 $']).kind == 'text'  # zwei Währungen in einer Spalte
    assert kind(['A', 'B']).kind == 'text'
    assert kind(['0012', '0013', '0100']).kind == 'text'  # Kennungen mit führender Null bleiben, wie sie sind
    # Nur mehrdeutige Beträge: eine Geldspalte nach der Schreibweise der Datei, aber ohne erfundene Werte.
    assert kind(['3,505 €', '2,505 €']) == formats.Reading('geld', 'de', None, 'EUR', 2, False)
    assert formats.typed(kind(['3,505 €', '2,505 €']), '3,505 €') == (None, None, None, None, True)
    assert kind(['3,505 €', '2,505 €'], default='en') == formats.Reading('geld', 'en', None, 'EUR', 2, False)
    assert formats.typed(kind(['3,505 €'], default='en'), '3,505 €') == (350500, None, None, None, True)


def test_doubtful_cells_keep_their_text_and_say_so(tmp_path):
    rows = ['Betrag'] + ['1.234,50 €'] * 9 + ['3,505 €']
    target = tmp_path / 't.sqlite'
    prepare.prepare(source.rows('csv', '\n'.join(rows).encode(), 0), target, _opener)
    connection, body, n, facts = _layer(target)
    with closing(connection):
        assert body['columns'][0]['kind'] == 'money' and body['columns'][0]['currency'] == 'EUR'
        found = connection.execute(
            f'SELECT r.t0, l.n1, l.s1, l.k FROM rows AS r JOIN l{n} AS l USING (pos) ORDER BY pos'
        ).fetchall()
    assert found[1] == ('1.234,50 €', 123450, None, 'data')
    # Weder 3,51 € noch 3.505,00 €: der Text bleibt, die Zeile ist ungeklärt (keine ganzen Cent).
    assert found[-1] == ('3,505 €', None, reading.CENTS, 'open') and facts['open'] == {'cents': 1}


# ---------------------------------------------------------------- Aufbereiten


def _prepared(path):
    with closing(sqlite3.connect(path)) as connection:
        columns = connection.execute('SELECT position, source, long FROM columns').fetchall()
        rows = connection.execute('SELECT * FROM rows ORDER BY pos').fetchall()
        meta = dict(connection.execute('SELECT key, value FROM meta'))
    return columns, rows, meta


@pytest.mark.parametrize('sample', ['cafe_csv', 'cafe_csv_en', 'cafe_xlsx'])
def test_cafe_sample_gives_the_same_cents_dates_and_minutes(sample, tmp_path):
    data = getattr(table_samples, sample)()
    kind = 'xlsx' if sample.endswith('xlsx') else 'csv'
    target = tmp_path / 'cafe.sqlite'
    # Format 3: die Aufbereitung hält jede Zeile mit Text, auch die Kopfzeile; gelesen wird erst mit einer Lesart.
    assert prepare.prepare(source.rows(kind, data, 0), target, _opener) == {'rows': 8, 'columns': 7}
    _, rows, meta = _prepared(target)
    connection, body, n, facts = _layer(target)
    with closing(connection):
        assert [rule['kind'] for rule in body['columns']] == ['date', 'time', 'text', 'money']
        assert body['roles'] == {'betrag': 7, 'datum': 2, 'uhrzeit': 4, 'bon': 5}
        found = connection.execute(f'SELECT n7, d2, w2, m4, k FROM l{n} ORDER BY pos').fetchall()
        assert connection.execute(f"SELECT sum(n7) FROM l{n} WHERE m4 < 720 AND k = 'data'").fetchone() == (1750,)
        assert connection.execute(f'SELECT typeof(n7) FROM l{n} WHERE pos = 2').fetchone() == ('integer',)
    assert found[0][4] == 'header'
    assert found[1:6] == [
        (350, '2026-12-07', 1, 540, 'data'),
        (250, '2026-12-07', 1, 540, 'data'),
        (400, '2026-12-07', 1, 690, 'data'),
        (750, '2026-12-08', 2, 600, 'data'),
        (500, '2026-12-08', 2, 720, 'data'),
    ]
    assert found[6] == (None, '2026-12-09', 3, None, 'note')  # die Datenlücke am Mittwoch bleibt eine Lücke
    assert found[7] == (2250, None, None, None, 'check')  # die Kontrollzeile wird gegengerechnet, nie addiert
    assert facts['sum'] == 2250 and facts['checks'][0]['status'] == 'ok'
    lines = [row[1] for row in rows]
    # CSV: Satznummer (Kopf ist Satz 1). XLSX: echte Zeilennummern mit Leerzeile 7 und „Gesamt“ in Zeile 9 (A9).
    assert lines == ([1, 2, 3, 4, 5, 6, 7, 8] if kind == 'csv' else [1, 2, 3, 4, 5, 6, 8, 9])
    assert meta['format'] == str(prepare.FORMAT) == '4' and meta['rows'] == '8' and meta['width'] == '7'


def test_xlsx_keeps_sheet_keys_hidden_sheets_out_and_row_from_cell_address():
    data = table_samples.cafe_xlsx()
    assert xlsx_sheets(data) == [('Verkäufe', '3'), ('Notizen', '2')]  # „Intern“ ist ausgeblendet
    rows = list(iter_xlsx_table(data, 0))
    assert [line for line, _ in rows] == [1, 2, 3, 4, 5, 6, 8, 9]
    # Die Zeile „Gesamt“ hat keine eigene Nummer; ihre Zellen A9 und G9 nennen sie.
    assert rows[-1][1] == ['Gesamt', '', '', '', '', '', '22.5']


def test_row_numbers_never_guess(tmp_path):
    def sheet(rows):
        return table_samples._sheet(rows)

    def book(rows):
        from io import BytesIO
        import zipfile

        out = BytesIO()
        with zipfile.ZipFile(out, 'w') as archive:
            archive.writestr('xl/worksheets/sheet1.xml', sheet(rows))
        return out.getvalue()

    t = table_samples._text
    # Lücke vor D42: die Zeile ohne r, ihre Zelle nennt D42; die nächste Zeile ohne jede Angabe ist 43.
    data = book([f'<row r="1">{t("A1", "Kopf")}</row>', f'<row>{t("D42", "x")}</row>', '<row><c><v>5</v></c></row>'])
    assert list(iter_xlsx_table(data, 0)) == [(1, ['Kopf']), (42, ['', '', '', 'x']), (43, ['5'])]
    # Widersprüche ergeben keine Zeile, sondern eine abgelehnte Datei.
    for rows in (
        [f'<row r="5">{t("A5", "a")}</row>', f'<row r="5">{t("A5", "b")}</row>'],
        [f'<row r="5">{t("A6", "a")}</row>'],
        [f'<row r="9">{t("A9", "a")}</row>', f'<row>{t("A3", "b")}</row>'],
    ):
        with pytest.raises(ValueError):
            list(iter_xlsx_table(book(rows), 0))


def test_duplicate_headings_keep_their_original_and_coordinates(tmp_path):
    data = 'Betrag;Betrag;;Notiz\n3,50 €;2,00 €;x;' + 'lang ' * 40 + '\n'
    target = tmp_path / 't.sqlite'
    prepare.prepare(source.rows('csv', data.encode(), 0), target, _opener)
    columns, _, _ = _prepared(target)
    assert [column[1] for column in columns] == [1, 2, 3, 4]
    connection, body, _, _ = _layer(target)
    with closing(connection):
        names = reading.headings(connection, _meta(connection), body)
    assert names == ['Betrag', 'Betrag (2)', 'Spalte 3', 'Notiz']
    # Die Lesart hält die Überschrift wie geschrieben; die zweite Spalte mit Beträgen wird ohne Rolle mitgelesen.
    assert [rule['heading'] for rule in body['columns']] == ['Betrag', 'Betrag']


def test_cancel_and_failure_leave_no_part_file_and_keep_the_old_table(tmp_path):
    target = tmp_path / 't.sqlite'
    prepare.prepare(source.rows('csv', table_samples.cafe_csv(), 0), target, _opener)
    before = target.read_bytes()
    many = ('a;b\n' + '1;2\n' * 12_000).encode()
    with pytest.raises(prepare.Cancelled):
        prepare.prepare(source.rows('csv', many, 0), target, _opener, cancel=lambda: True)
    with pytest.raises(prepare.TableError):
        prepare.prepare(source.rows('csv', b'', 0), target, _opener)
    assert target.read_bytes() == before
    assert sorted(path.name for path in tmp_path.iterdir()) == ['t.sqlite']


# ---------------------------------------------------------------- Ablage und Rechte


def _files(world):
    return sorted(path.name for path in world.folder.iterdir())


def _unlink(world, upload):
    with world.session() as db, db.begin():
        db.query(ProjectSource).filter_by(reference=upload).delete()


def test_same_content_is_the_same_version_other_content_a_new_one(world):
    alice = world.project('alice', 'Café')
    first = world.file('alice', alice, 'kasse.csv', table_samples.cafe_csv())
    opened = store.open_table('alice', alice, world.uploads, first)['table']
    assert opened.revision == hashlib.sha256(table_samples.cafe_csv()).hexdigest()
    assert store.open_table('alice', alice, world.uploads, first)['table'].id == opened.id
    changed = world.file('alice', alice, 'kasse.csv', table_samples.cafe_csv().replace(b'7,50', b'8,00'))
    newer = store.open_table('alice', alice, world.uploads, changed)['table']
    assert newer.id != opened.id and newer.revision != opened.revision
    listed = store.listing('alice', alice)
    assert [(item['name'], item['version'], item['versions']) for item in listed] == [
        ('kasse.csv', 2, 2),
        ('kasse.csv', 1, 2),
    ]
    assert _files(world) == sorted(f'{row.prepared}.sqlite' for row in (opened, newer))
    # Derselbe Inhalt unter anderem Upload: dieselbe Fassung, nichts wird doppelt aufbereitet; die Tabelle
    # liest danach aus der zuletzt geöffneten Datei und bleibt erreichbar, wenn die erste aus dem Vorhaben fliegt.
    again = world.file('alice', alice, 'kasse-kopie.csv', table_samples.cafe_csv())
    assert store.open_table('alice', alice, world.uploads, again)['table'].id == opened.id
    _unlink(world, first)
    listed = store.listing('alice', alice)
    assert [(item['name'], item['revision']) for item in listed] == [
        ('kasse.csv', newer.revision),
        ('kasse-kopie.csv', opened.revision),
    ]
    assert len(_files(world)) == 2


def test_the_source_binding_follows_the_project_files(world):
    """Same content in two projects: one prepared file, two bindings; each ends with its own project's files."""
    a, b = world.project('alice', 'A'), world.project('alice', 'B')
    in_a = world.file('alice', a, 'kasse.csv', table_samples.cafe_csv())
    in_b = world.file('alice', b, 'kasse.csv', table_samples.cafe_csv())
    first = store.open_table('alice', a, world.uploads, in_a)['table']
    second = store.open_table('alice', b, world.uploads, in_b)['table']
    assert first.id != second.id and first.prepared == second.prepared and len(_files(world)) == 1
    key_b = store.described('alice', b, second)['access']
    # Die zweite Kopie (in B) fliegt raus: B verliert seinen Zugriff, A behält die Tabelle und die Aufbereitung.
    _unlink(world, in_b)
    with pytest.raises(store.TableError):
        store.table('alice', b, key_b)
    assert store.listing('alice', b) == []
    assert store.tidy() == 0 and len(_files(world)) == 1
    assert [item['revision'] for item in store.listing('alice', a)] == [first.revision]
    # Derselbe Upload kommt mit einer neuen Quelle wieder in B: dieselbe Bindung, frisch erreichbar; der alte
    # Schlüssel bleibt zurückgezogen, ein neuer gilt.
    with world.session() as db, db.begin():
        db.add(ProjectSource(id=str(uuid4()), project_id=b, kind='file', reference=in_b, title='kasse.csv', content=''))
    again = store.open_table('alice', b, world.uploads, in_b)['table']
    assert again.id == second.id and again.uploads == [in_b]
    with pytest.raises(store.TableError):
        store.table('alice', b, key_b)
    fresh = store.described('alice', b, again)['access']
    assert fresh != key_b and store.table('alice', b, fresh).count() == 8
    # Ohne jede Bindung geht auch die Aufbereitung.
    with world.session() as db, db.begin():
        db.query(ProjectTable).delete()
    assert store.tidy() == 1 and _files(world) == []


def test_two_open_tables_and_a_withdrawal_while_reading(world, monkeypatch):
    a = world.project('alice', 'A')
    kasse = world.file('alice', a, 'kasse.csv', table_samples.cafe_csv())
    mappe = world.file('alice', a, 'cafe.xlsx', table_samples.cafe_xlsx())
    one = store.open_table('alice', a, world.uploads, kasse)['table']
    two = store.open_table('alice', a, world.uploads, mappe, 0)['table']
    t1 = store.table('alice', a, store.described('alice', a, one)['access'])
    t2 = store.table('alice', a, store.described('alice', a, two)['access'])
    assert (t1.count(), t2.count()) == (8, 8)
    t1.reading(PLAN), t2.reading(PLAN)
    # Die Excel-Datei fliegt aus dem Vorhaben, während ihre Zeilen schon gelesen werden: nichts davon kommt heraus.
    real = store.Table._connect

    def connect_then_remove(self):
        connection = real(self)
        if self is t2:
            _unlink(world, mappe)
        return connection

    monkeypatch.setattr(store.Table, '_connect', connect_then_remove)
    with pytest.raises(store.TableError) as gone:
        t2.rows(1, 3)
    assert gone.value.status == 404
    with pytest.raises(store.TableError):
        t2.cell(1, 1)
    assert t1.rows(2, 2)[0]['line'] == 2  # die andere Tabelle liest weiter
    assert [item['name'] for item in store.listing('alice', a)] == ['kasse.csv']


def test_percent_cells_keep_their_unit_and_twin_sheet_ids_are_refused(world):
    data = table_samples._changed(
        table_samples.cafe_xlsx(),
        'xl/styles.xml',
        lambda text: text.replace('<cellXfs count="4">', '<cellXfs count="5">').replace(
            '<xf numFmtId="164"/></cellXfs>', '<xf numFmtId="164"/><xf numFmtId="10"/></cellXfs>'
        ),
    )
    data = table_samples._changed(
        data,
        'xl/worksheets/sheet3.xml',
        lambda text: text.replace('</sheetData>', '<row r="3"><c r="A3" s="4"><v>0.019</v></c></row></sheetData>'),
    )
    value = list(iter_xlsx_table(data, 1))[-1][1][0]
    assert isinstance(value, NumberValue) and value == '0.019' and value.percent and value.currency == ''
    a = world.project('alice', 'A')
    row = store.open_table('alice', a, world.uploads, world.file('alice', a, 'cafe.xlsx', data), 1)['table']
    table = store.table('alice', a, store.described('alice', a, row)['access'])
    table.reading(PLAN)
    found = table.rows(3, 3)
    assert (found[0]['line'], found[0]['cells'], found[0]['units']) == (3, ['0.019'], ['%'])
    with pytest.raises(ValueError, match='Invalid sheet id'):
        xlsx_sheets(table_samples.twin_sheets_xlsx())
    with pytest.raises(store.TableError) as twins:
        store.open_table(
            'alice', a, world.uploads, world.file('alice', a, 'zwei.xlsx', table_samples.twin_sheets_xlsx())
        )
    assert twins.value.status == 422


def test_workbook_asks_for_the_sheet_and_keeps_its_key(world):
    alice = world.project('alice', 'Café')
    upload = world.file('alice', alice, 'cafe.xlsx', table_samples.cafe_xlsx())
    assert store.open_table('alice', alice, world.uploads, upload) == {'sheets': ['Verkäufe', 'Notizen']}
    notes = store.open_table('alice', alice, world.uploads, upload, 1)['table']
    sales = store.open_table('alice', alice, world.uploads, upload, 0)['table']
    assert (notes.sheet_key, notes.sheet_name, sales.sheet_key, sales.sheet_name) == ('2', 'Notizen', '3', 'Verkäufe')
    with pytest.raises(store.TableError) as missing:
        store.open_table('alice', alice, world.uploads, upload, 2)
    assert missing.value.status == 404


def test_broken_and_foreign_files_are_refused_with_a_reason(world):
    alice = world.project('alice', 'Café')
    for name, data, status, text in (
        ('kaputt.xlsx', table_samples.broken_xlsx(), 422, 'Diese Excel-Datei lässt sich nicht als Tabelle lesen'),
        ('leer.csv', b'', 422, 'keine Tabelle'),
        ('leer.xlsx', table_samples.empty_xlsx(), 422, 'In dieser Datei steht keine Tabelle.'),
        ('bericht.pdf', b'%PDF-1.4', 415, 'CSV- und Excel-Dateien'),
    ):
        upload = world.file('alice', alice, name, data)
        with pytest.raises(store.TableError) as refused:
            store.open_table('alice', alice, world.uploads, upload)
        assert refused.value.status == status and text in str(refused.value)
    assert not world.folder.exists() or not any(world.folder.iterdir())


def test_a_table_of_project_a_is_unreachable_from_b_even_with_its_key(world):
    a, b = world.project('alice', 'A'), world.project('alice', 'B')
    upload = world.file('alice', a, 'kasse.csv', table_samples.cafe_csv())
    row = store.open_table('alice', a, world.uploads, upload)['table']
    key = store.described('alice', a, row)['access']
    assert store.table('alice', a, key).count() == 8
    for owner, project in (('alice', b), ('bob', a)):
        with pytest.raises(store.TableError) as refused:
            store.table(owner, project, key)
        assert refused.value.status == 404
    # Auch der Upload selbst öffnet sich in B nicht, und Bob kann Alices Upload nicht nehmen.
    with pytest.raises(store.TableError):
        store.open_table('alice', b, world.uploads, upload)
    bob = world.project('bob', 'Bob')
    with pytest.raises(store.TableError):
        store.open_table('bob', bob, world.uploads, upload)
    # Eine Datei aus dem Vorhaben genommen: die Tabelle ist dort nicht mehr erreichbar.
    with world.session() as db, db.begin():
        db.query(ProjectSource).filter_by(reference=upload).delete()
    with pytest.raises(store.TableError):
        store.table('alice', a, key)
    assert store.listing('alice', a) == []


def test_access_keys_end_with_withdrawal_and_time(world, monkeypatch):
    a = world.project('alice', 'A')
    row = store.open_table('alice', a, world.uploads, world.file('alice', a, 'k.csv', table_samples.cafe_csv()))[
        'table'
    ]
    key = store.described('alice', a, row)['access']
    store.withdraw(owner='alice')
    with pytest.raises(store.TableError):
        store.table('alice', a, key)
    key = store.described('alice', a, row)['access']
    clock = [store.monotonic() + store.GRANT_SECONDS + 1]
    monkeypatch.setattr(store, 'monotonic', lambda: clock[0])
    with pytest.raises(store.TableError):
        store.table('alice', a, key)


def test_rows_cells_and_rebuild_from_the_original(world):
    a = world.project('alice', 'A')
    upload = world.file('alice', a, 'cafe.xlsx', table_samples.cafe_xlsx())
    row = store.open_table('alice', a, world.uploads, upload, 0)['table']
    table = store.table('alice', a, store.described('alice', a, row)['access'])
    described = table.describe()
    assert (described['rows'], described['sheet'], described['revision'], described['width']) == (
        8, 'Verkäufe', row.revision, 7
    )  # fmt: skip
    with pytest.raises(store.TableError) as first_the_reading:
        table.rows(1, 2)
    assert first_the_reading.value.status == 409
    assert table.reading(PLAN)['body']['columns'][-1]['kind'] == 'money'
    first = table.rows(2, 3, chars=4)
    assert first[0]['line'] == 2 and first[0]['cells'][5] == 'Capp' and 5 in first[0]['cut']
    assert first[0]['values'][2][1:4] == ('2026-12-07', 1, None) and first[0]['values'][4][3] == 540
    assert first[0]['values'][7][0] == 350 and first[0]['kind'] == 'data'
    assert table.cell(2, 5) == 'Cappuccino'
    with pytest.raises(store.TableError):
        table.rows(1, 1 + store.MAX_ROWS)
    # Die Aufbereitung ist nur ein Zwischenstand: gelöscht, wird sie aus dem Original neu gebaut.
    (world.folder / f'{row.prepared}.sqlite').unlink()
    store.use_uploads(world.uploads)
    assert table.count() == 8
    # Ein geändertes Original unter demselben Upload wird nicht still übernommen.
    (world.folder / f'{row.prepared}.sqlite').unlink()
    (world.uploads.root / upload).write_bytes(table_samples.cafe_csv())
    with pytest.raises(store.TableError) as changed:
        table.count()
    assert changed.value.status == 409


def test_tidy_removes_part_files_and_tables_of_deleted_projects(world):
    a = world.project('alice', 'A')
    row = store.open_table('alice', a, world.uploads, world.file('alice', a, 'k.csv', table_samples.cafe_csv()))[
        'table'
    ]
    (world.folder / 'abc.sqlite.1234.part').write_bytes(b'half')
    assert store.tidy() == 1
    with world.session() as db, db.begin():
        db.query(Project).filter_by(id=a).delete()
    assert store.tidy() == 1
    assert list(world.folder.iterdir()) == []
    with world.session() as db:
        assert db.get(ProjectTable, row.id) is None


def test_a_deleted_account_takes_its_tables_along(world):
    a, b = world.project('alice', 'A'), world.project('bob', 'B')
    alices = store.open_table('alice', a, world.uploads, world.file('alice', a, 'k.csv', table_samples.cafe_csv()))
    bobs = store.open_table('bob', b, world.uploads, world.file('bob', b, 'k.csv', table_samples.cafe_csv()))
    key = store.described('alice', a, alices['table'])['access']
    store.forget_owner('alice')
    with pytest.raises(store.TableError):
        store.table('alice', a, key)
    assert _files(world) == [f'{bobs["table"].prepared}.sqlite']


# ---------------------------------------------------------------- Grenzen (unabhängige Prüfung 14.12.)


def _book(sheet_xml, shared=None):
    """A workbook of one sheet without manifest, optionally with shared texts."""
    from io import BytesIO
    import zipfile

    out = BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        archive.writestr('xl/worksheets/sheet1.xml', f'<worksheet xmlns="{table_samples._MAIN}"><sheetData>'
                         + sheet_xml + '</sheetData></worksheet>')  # fmt: skip
        if shared is not None:
            texts = ''.join(f'<si><t>{text}</t></si>' for text in shared)
            archive.writestr('xl/sharedStrings.xml', f'<sst xmlns="{table_samples._MAIN}">{texts}</sst>')
    return out.getvalue()


def test_a_tiny_workbook_cannot_fill_the_disk(world):
    """769 Byte, ein geteilter Text von 100.000 Zeichen in 2.000 Zellen: 200 Millionen Zeichen – abgelehnt."""
    head = '<row r="1">' + '<c t="s"><v>0</v></c>' * 50 + '</row>'
    data = _book(head + ('<row>' + '<c t="s"><v>1</v></c>' * 50 + '</row>') * 40, ['h', 'a' * 100_000])
    assert len(data) < 2_000
    a = world.project('alice', 'A')
    with pytest.raises(store.TableError) as refused:
        store.open_table('alice', a, world.uploads, world.file('alice', a, 'klein.xlsx', data))
    assert refused.value.status == 422 and 'zu groß für die Vorschau' in str(refused.value)
    assert not world.folder.exists() or _files(world) == []


def test_the_limits_of_one_prepared_table(tmp_path, monkeypatch):
    def run(rows):
        target = tmp_path / 't.sqlite'
        try:
            return prepare.prepare(iter(rows), target, _opener)
        finally:
            assert [path.name for path in tmp_path.iterdir() if path.suffix == '.part'] == []

    # Die Prüfgröße aus dem Plan passt: 20.000 Rezensionen à 2.000 Zeichen, auch ganz aus Emojis.
    assert 20_000 * 2_000 <= prepare.MAX_TEXT_CHARS and 20_000 * 2_000 * 4 < prepare.MAX_FILE_BYTES
    review = ('Grüße aus dem Café ☕😀 ' * 100)[:2_000]
    assert run([(1, ['Nr', 'Rezension'])] + [(n, [str(n), review]) for n in range(2, 2_002)]) == {
        'rows': 2_001,
        'columns': 2,
    }
    with pytest.raises(prepare.TableError, match='Zelle in Zeile 2 ist zu lang'):
        run([(1, ['Text']), (2, ['x' * (prepare.MAX_CELL_CHARS + 1)])])
    monkeypatch.setattr(prepare, 'MAX_ROWS', 3)
    with pytest.raises(prepare.TableError, match='mehr als 3 Zeilen'):
        run([(1, ['a'])] + [(n, ['1']) for n in range(2, 6)])
    monkeypatch.undo()
    # Wird die Datei selbst zu groß (oder ist der Speicher voll), sagt MyAI das, statt abzustürzen.
    monkeypatch.setattr(prepare, 'MAX_FILE_BYTES', 2 * 1024 * 1024)
    with pytest.raises(prepare.TableError) as full:
        run([(1, ['Text'])] + [(n, ['x' * 1_000]) for n in range(2, 5_000)])
    assert full.value.status == 507 and 'zu groß' in str(full.value)


def test_huge_exponents_stay_text_with_doubt(world):
    cells = ''.join(f'<row r="{n}"><c r="A{n}"><v>{n}.5</v></c></row>' for n in range(2, 11))
    a = world.project('alice', 'A')
    for text in ('1E999999999', '1E+999999', '1E-999999999', '-1E+400'):
        data = _book(f'<row r="1"><c r="A1" t="inlineStr"><is><t>Wert</t></is></c></row>{cells}'
                     f'<row r="11"><c r="A11"><v>{text}</v></c></row>')  # fmt: skip
        row = store.open_table('alice', a, world.uploads, world.file('alice', a, f'{abs(hash(text))}.xlsx', data))
        table = store.table('alice', a, store.described('alice', a, row['table'])['access'])
        assert table.reading(PLAN)['body']['columns'][0]['kind'] == 'money'  # die einzige Zahlenspalte: Betrag
        last = table.rows(11, 11)[0]
        assert (last['cells'], last['values'][1][0], last['values'][1][4]) == ([text], None, reading.UNREADABLE)
        assert last['kind'] == 'open'  # keine stille Zahl, keine stille Lücke
    assert formats.excel_number(NumberValue('1E+30')) == Decimal('1E+30')
    assert formats.excel_number(NumberValue('1E+31')) is None and formats.excel_number(NumberValue('1E-31')) is None


def test_sheet_keys_are_digits_and_unique_over_all_sheets(world):
    # Blatt-Kennung als Pfad eines anderen Blatts ohne Kennung: früher derselbe Schlüssel für zwei Blätter.
    as_path = table_samples._changed(
        table_samples.cafe_xlsx(),
        'xl/workbook.xml',
        lambda text: text.replace(
            'name="Verkäufe" sheetId="3"', 'name="Verkäufe" sheetId="xl/worksheets/sheet3.xml"'
        ).replace('name="Notizen" sheetId="2"', 'name="Notizen"'),
    )
    hidden_twin = table_samples._changed(
        table_samples.cafe_xlsx(), 'xl/workbook.xml', lambda text: text.replace('sheetId="1"', 'sheetId="3"')
    )
    for data in (as_path, hidden_twin):
        with pytest.raises(ValueError, match='Invalid sheet id'):
            xlsx_sheets(data)
    without_ids = table_samples._changed(
        table_samples.cafe_xlsx(), 'xl/workbook.xml', lambda text: re.sub(r' sheetId="\d+"', '', text)
    )
    assert xlsx_sheets(without_ids) == [('Verkäufe', 'path:xl/worksheets/sheet1.xml'),
                                        ('Notizen', 'path:xl/worksheets/sheet3.xml')]  # fmt: skip


def test_fallback_column_names_are_unique(tmp_path):
    assert reading.names(['Spalte 3', '', ''], 4) == ['Spalte 3', 'Spalte 2', 'Spalte 3 (2)', 'Spalte 4']


def test_a_too_long_csv_field_says_so(world):
    a = world.project('alice', 'A')
    data = ('Text;Betrag\nkurz;1,50 €\n"' + 'ä' * 140_000 + '";1,50 €\n').encode()
    with pytest.raises(store.TableError, match='Ein Feld dieser CSV-Datei ist zu lang'):
        store.open_table('alice', a, world.uploads, world.file('alice', a, 'lang.csv', data))


def test_removed_files_take_their_prepared_copy_along(world):
    a, b = world.project('alice', 'A'), world.project('alice', 'B')
    in_a = world.file('alice', a, 'kasse.csv', table_samples.cafe_csv())
    in_b = world.file('alice', b, 'kasse.csv', table_samples.cafe_csv())
    store.open_table('alice', a, world.uploads, in_a)
    store.open_table('alice', b, world.uploads, in_b)
    # Aus A entfernt: A verliert seine Bindung, B behält Tabelle und Aufbereitung.
    _unlink(world, in_a)
    assert store.forget_unreachable(a) == 1 and len(_files(world)) == 1
    assert [item['name'] for item in store.listing('alice', b)] == ['kasse.csv']
    # Auch aus B entfernt: nichts bleibt liegen.
    _unlink(world, in_b)
    assert store.forget_unreachable() == 1 and _files(world) == []
    with world.session() as db:
        assert db.query(ProjectTable).count() == 0
    # Ein Vorhaben, das der Geräteabgleich löscht, nimmt seine Tabellen mit, sobald gespeichert ist.
    c = world.project('alice', 'C')
    store.open_table('alice', c, world.uploads, world.file('alice', c, 'kasse.csv', table_samples.cafe_csv()))
    with world.session() as db, db.begin():
        store.forget_project(db, c)
        assert len(_files(world)) == 1
    assert _files(world) == []


def test_the_real_encrypted_opener(tmp_path):
    """Mit SQLCipher (wie im geschützten Profil): nichts Lesbares in Teil- und Zieldatei, nur mit Schlüssel lesbar."""
    cipher = pytest.importorskip('sqlcipher3').dbapi2
    from functools import partial
    import os

    from myai.app import brain_database

    opener = partial(brain_database._connect, cipher=cipher, key=os.urandom(32))
    marker = 'GEHEIMER-KUNDENNAME-12345'

    def rows():
        yield 1, ['Name', 'Betrag']
        for line in range(2, 12_002):
            if line % 5_000 == 0:
                for path in tmp_path.iterdir():
                    assert marker.encode() not in path.read_bytes(), path.name
            yield line, [marker, '3,50 €']

    target = tmp_path / ('a' * 32 + '.sqlite')
    assert prepare.prepare(rows(), target, opener) == {'rows': 12_001, 'columns': 2}
    # Die Schicht einer Lesart liegt in derselben verschlüsselten Datei; auch ihr Bau lässt nichts Lesbares liegen.
    connection, body, n, facts = _layer(target, opener=opener)
    connection.close()
    assert facts['kinds']['data'] == 12_000 and facts['sum'] == 4_200_000
    raw = target.read_bytes()
    assert raw[:16] != b'SQLite format 3\0' and marker.encode() not in raw
    assert [path.name for path in tmp_path.iterdir()] == [target.name]
    with pytest.raises(sqlite3.DatabaseError), closing(sqlite3.connect(target)) as plain:
        plain.execute('SELECT count(*) FROM rows').fetchone()
    with closing(opener(target, read_only=True)) as connection:
        assert connection.execute(f"SELECT count(*), sum(n2) FROM l{n} WHERE k = 'data'").fetchone() == (
            12_000,
            4_200_000,
        )


# ---------------------------------------------------------------- Budgets und Löschwege (zweite Nachprüfung 14.12.)


def test_empty_cells_and_rows_count_against_the_budgets(tmp_path, monkeypatch):
    def run(rows, cancel=None):
        target = tmp_path / 't.sqlite'
        try:
            return prepare.prepare(iter(rows), target, _opener, cancel=cancel)
        finally:
            assert [path.name for path in tmp_path.iterdir() if path.suffix == '.part'] == []

    # Die Prüfgrößen passen: Probe B (200.000 × 9), 20.000 Rezensionen; die Werte stehen im Bericht.
    assert 200_000 * 9 <= prepare.MAX_CELLS and 200_000 <= prepare.MAX_ROWS
    assert prepare.MAX_SECONDS == 120 and not hasattr(prepare, 'MAX_DISTINCT')
    # Breit und fast leer: jede Zeile hat nur in der letzten Spalte etwas, die leeren Zellen zählen mit …
    monkeypatch.setattr(prepare, 'MAX_CELLS', 1_000)
    with pytest.raises(prepare.TableError, match=r'mehr als 1\.000 Zellen'):
        run([(1, ['a'])] + [(n, [''] * 49 + ['x']) for n in range(2, 40)])
    # … ebenso Zeilen nur aus Leerraum, die gar nicht geschrieben werden.
    with pytest.raises(prepare.TableError, match=r'mehr als 1\.000 Zellen'):
        run([(1, ['a'])] + [(n, [' '] * 50) for n in range(2, 40)])
    # Leere Zeilen zählen als gelesene Zeilen …
    monkeypatch.setattr(prepare, 'MAX_ROWS', 100)
    with pytest.raises(prepare.TableError, match='mehr als 100 Zeilen'):
        run([(1, ['a'])] + [(n, []) for n in range(2, 1_000)])
    monkeypatch.undo()
    # … und auch zwischen leeren Zeilen wird nach Abbruch und Zeit gefragt.
    monkeypatch.setattr(prepare, 'CHECK_EVERY', 10)
    consumed = []

    def empty_rows():
        yield 1, ['a']
        for n in range(2, 10_000):
            consumed.append(n)
            yield n, []

    with pytest.raises(prepare.Cancelled):
        run(empty_rows(), cancel=lambda: True)
    assert len(consumed) < 20
    # Eine eindeutige Kennung je Zeile ist kein Grund zur Ablehnung.
    assert run([(1, ['Nr'])] + [(n, [str(100_000 + n)]) for n in range(2, 500)])['rows'] == 499
    # Die Uhr ist nur Notbremse: Sie lehnt nicht als „zu groß“ ab, sondern bittet um einen neuen Versuch.
    clock = iter(range(0, 100_000, 10))
    monkeypatch.setattr(prepare, 'monotonic', lambda: next(clock))
    with pytest.raises(prepare.TableError, match='nicht in 120 Sekunden') as braked:
        run([(1, ['a'])] + [(n, ['gleich']) for n in range(2, 500)])
    assert braked.value.status == 503 and 'zu groß' not in str(braked.value)


@pytest.mark.parametrize(
    'head',
    [
        ['Spalte 2', '', 'Spalte 2', ''],
        ['', 'Spalte 1', 'Spalte 1'],
        ['', 'Spalte 1 (2)', 'Spalte 1', 'Spalte 1'],
        ['spalte 3', '', '', 'SPALTE 3'],
    ],
)
def test_all_column_names_are_unique_stand_ins_too(head):
    names = reading.names(head, len(head) + 1)
    assert len({name.casefold() for name in names}) == len(names)
    assert [name for name, cell in zip(names, head) if cell][:1] == [cell for cell in head if cell][:1]


def test_the_listing_names_the_file_still_there(world):
    a = world.project('alice', 'A')
    first = world.file('alice', a, 'kasse.csv', table_samples.cafe_csv())
    second = world.file('alice', a, 'kasse-kopie.csv', table_samples.cafe_csv())
    store.open_table('alice', a, world.uploads, first)
    store.open_table('alice', a, world.uploads, second)
    assert [item['name'] for item in store.listing('alice', a)] == ['kasse-kopie.csv']
    _unlink(world, second)
    assert store.forget_unreachable(a) == 0
    assert [item['name'] for item in store.listing('alice', a)] == ['kasse.csv']


def test_device_sync_that_drops_a_file_unbinds_its_table(world):
    from myai.app import device_project_records as records
    from myai.base.database import Session

    Session.__table__.create(world.session().get_bind(), checkfirst=True)
    a = world.project('alice', 'A')
    kasse = world.file('alice', a, 'kasse.csv', table_samples.cafe_csv())
    mappe = world.file('alice', a, 'cafe.xlsx', table_samples.cafe_xlsx())
    store.open_table('alice', a, world.uploads, kasse)
    store.open_table('alice', a, world.uploads, mappe, 0)
    assert len(_files(world)) == 2
    with world.session() as db, db.begin():  # wie hochgeladene Dateien: mit Anhangsangaben, die der Abgleich trägt
        for source in db.query(ProjectSource):
            data = (world.uploads.root / source.reference).read_bytes()
            source.content = 'Tabelle'
            source.attachment = {'type': 'attachment_ref', 'attachment_id': source.reference, 'name': source.title,
                                 'mime': 'text/csv', 'size': len(data),
                                 'checksum_sha256': hashlib.sha256(data).hexdigest()}  # fmt: skip
    with world.session() as db:
        [before] = records.export_with_blocked(db, 'alice', limit=5)[0]
    after = {**before, 'values': dict(before['values'])}
    after['values']['sources'] = [item for item in before['values']['sources'] if item['reference'] != kasse]
    with world.session() as db, db.begin():
        assert records.apply_change(db, 'alice', before, after)
    assert [item['name'] for item in store.listing('alice', a)] == ['cafe.xlsx']
    with world.session() as db:
        assert [row.name for row in db.query(ProjectTable)] == ['cafe.xlsx']
    assert len(_files(world)) == 1


def test_device_sync_tidies_after_its_commit_and_never_waits_inside(world):
    """Der Abgleich schreibt in Gruppen mit Sicherungspunkten (``device_records``): Aufgeräumt wird erst nach dem
    äußeren Speichern, und innerhalb seiner Schreibtransaktion wartet er nie auf die Sperre der Tabellen, die
    ``open_table`` vor der Datenbank nimmt."""
    import threading

    a, c = world.project('alice', 'A'), world.project('alice', 'C')
    kasse = world.file('alice', a, 'kasse.csv', table_samples.cafe_csv())
    store.open_table('alice', a, world.uploads, kasse)
    store.open_table('alice', c, world.uploads, world.file('alice', c, 'k.csv', table_samples.cafe_csv_en()))
    reached, seen = threading.Event(), {}

    def sync():
        with world.session() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            with db.begin_nested():
                db.query(ProjectSource).filter_by(reference=kasse).delete()
                store.forget_unreachable_later(db, a)
                store.forget_project(db, c)
            with db.begin_nested():  # eine spätere Gruppe desselben Abgleichs
                db.flush()
            seen['inside'] = len(_files(world))
            reached.set()
            db.commit()

    with store._lock:
        worker = threading.Thread(target=sync)
        worker.start()
        assert reached.wait(5)
    worker.join(10)
    assert not worker.is_alive() and seen['inside'] == 2 and _files(world) == []
    with world.session() as db:
        assert db.query(ProjectTable).count() == 0


def test_tidying_while_a_table_is_bound_keeps_its_fresh_file(world, monkeypatch):
    a = world.project('alice', 'A')
    upload = world.file('alice', a, 'kasse.csv', table_samples.cafe_csv())
    real = store._ready

    def ready_then_tidy(row, data, cancel=None, turn=None):
        real(row, data, cancel, turn)
        assert store.tidy() == 0  # jemand anderes räumt gerade auf

    monkeypatch.setattr(store, '_ready', ready_then_tidy)
    row = store.open_table('alice', a, world.uploads, upload)['table']
    assert _files(world) == [f'{row.prepared}.sqlite']
    assert store.tidy() == 0 and _files(world) == [f'{row.prepared}.sqlite']


# ---------------------------------------------------------------- Schneller Leseweg (dritte Nachprüfung 14.12.)

_EXTRA_STYLES = table_samples._STYLES.replace(
    '<cellXfs count="4"><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="20"/><xf numFmtId="164"/></cellXfs>',
    '<cellXfs count="6"><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="20"/><xf numFmtId="164"/>'
    '<xf numFmtId="10"/><xf numFmtId="22"/></cellXfs>',
)


def _workbook(sheet, shared=None, *, date1904=False, root=None):
    """One sheet with the café styles (1 date, 2 time, 3 euro, 4 percent, 5 date and time), optionally shared
    strings (raw ``si`` XML) and the 1904 date system."""
    from io import BytesIO
    import zipfile

    main, rel = table_samples._MAIN, table_samples._REL
    out = BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('xl/workbook.xml', f'<workbook xmlns="{main}" xmlns:r="{rel}">'
                         + ('<workbookPr date1904="1"/>' if date1904 else '')
                         + '<sheets><sheet name="Blatt" sheetId="1" r:id="rId1"/></sheets></workbook>')  # fmt: skip
        archive.writestr('xl/_rels/workbook.xml.rels', f'<Relationships xmlns="{table_samples._PKG}">'
                         f'<Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/>'
                         '</Relationships>')  # fmt: skip
        archive.writestr('xl/styles.xml', _EXTRA_STYLES)
        archive.writestr(
            'xl/worksheets/sheet1.xml', root or f'<worksheet xmlns="{main}"><sheetData>{sheet}</sheetData></worksheet>'
        )
        if shared is not None:
            archive.writestr('xl/sharedStrings.xml', shared if shared.startswith('<') and not shared.startswith('<si')
                             else f'<sst xmlns="{main}">{shared}</sst>')  # fmt: skip
    return out.getvalue()


def _both(data, sheet=0):
    """The texts the element-tree reader (preview, charts) and the fast table reader make of ``data``, by row and
    column (dense from A); what the fast reader adds (row numbers, number units) is checked on its own."""
    look = str

    def full():
        found = []
        for _, cells in iter_xlsx_rows(data, sheet=sheet):
            if cells is not None:
                dense = [''] * (cells[-1][0] if cells else 0)
                for column, value in cells:
                    dense[column - 1] = value
                found.append([look(value) for value in dense])
        return found

    def fast():
        return [[look(value) for value in cells] for _, cells in iter_xlsx_table(data, sheet)]

    results = []
    for read in (full, fast):
        try:
            results.append(read())
        except ValueError:
            results.append('abgelehnt')
    return results


_ODD_SHEET = (
    '<row r="1"><c r="A1" t="inlineStr"><is><t>Text</t></is></c><c r="B1" t="s"><v>0</v></c><c r="C1" t="s"><v>1</v>'
    '</c><c r="D1" t="s"><v>2</v></c></row>'
    '<row r="2"><c r="A2" s="1"><v>46000</v></c><c r="B2" s="2"><v>0.5</v></c><c r="C2" s="3"><v>3.5</v></c>'
    '<c r="D2" s="4"><v>0.019</v></c><c r="E2" s="5"><v>46000.75</v></c><c r="F2" s="1"><v>-1</v></c></row>'
    '<row><c t="b"><v>1</v></c><c t="e"><v>#DIV/0!</v></c><c t="str"><f>A1</f><v>Text</v></c><c><f>1+1</f></c>'
    '<c><v/></c><c/><c t="inlineStr"><is><r><t>fe</t></r><r><rPr><b/></rPr><t xml:space="preserve"> tt </t></r>'
    '<rPh><t>ph</t></rPh></is></c></row>'
    '<row r="7"><c r="C7"><v>1E+31</v></c><c r="E7"><v>1<!-- Notiz -->2</v></c><c r="F7"><v>3<x/>4</v></c>'
    '<c r="G7" t="inlineStr"><is><t><![CDATA[a<b]]> &amp; &#x20AC;</t></is></c></row>'
    '<row r="9"/><row><c><v>5</v></c></row><row><c r="B11"><v>6</v></c><c><v>7</v></c></row>'
    '<other><row r="99"><c><v>9</v></c></row></other>'
)
_ODD_SHARED = (
    '<si><t>Betrag €</t></si><si><r><t>Ri</t></r><r><t>ch</t></r></si><si><t>Kana</t><rPh><t>ka</t></rPh></si>'
)


@pytest.mark.parametrize(
    'data',
    [
        pytest.param(table_samples.cafe_xlsx(), id='cafe'),
        pytest.param(_workbook(_ODD_SHEET, _ODD_SHARED), id='odd'),
        pytest.param(_workbook(_ODD_SHEET, _ODD_SHARED, date1904=True), id='date1904'),
        pytest.param(
            _workbook(
                '',
                root=f'<x:worksheet xmlns:x="{table_samples._MAIN}"><x:sheetData><x:row r="2">'
                '<x:c r="B2"><x:v>4.5</x:v></x:c></x:row></x:sheetData></x:worksheet>',
            ),
            id='prefix',
        ),  # fmt: skip
        pytest.param(_book('<row r="1"><c r="A1"><v>1E999999999</v></c><c><v>x</v></c></row>'), id='exponent'),
    ],
)
def test_fast_excel_reader_reads_what_the_full_reader_reads(data):
    full, fast = _both(data)
    assert full != 'abgelehnt' and fast == full
    if len(full) > 1:
        assert any(full)


def test_fast_excel_reader_numbers_rows_and_keeps_number_units():
    def look(value):
        kind = type(value).__name__
        return (kind, str(value), value.currency, value.percent) if kind == 'NumberValue' else (kind, str(value))

    rows = [
        (line, [look(value) for value in cells])
        for line, cells in iter_xlsx_table(_workbook(_ODD_SHEET, _ODD_SHARED), 0)
    ]
    assert [line for line, _ in rows] == [1, 2, 3, 7, 9, 10, 11]
    assert rows[1][1][2:4] == [('NumberValue', '3.5', 'EUR', False), ('NumberValue', '0.019', '', True)]
    assert rows[1][1][0][0] == rows[1][1][4][0] == 'DisplayValue'  # Datum, Datum mit Uhrzeit
    assert rows[3][1][2] == ('NumberValue', '1E+31', '', False) and rows[3][1][4] == ('NumberValue', '12', '', False)
    assert rows[2][1][2:4] == [('str', 'Text'), ('str', '[Formel ohne gespeichertes Ergebnis]')]


@pytest.mark.parametrize(
    'sheet, shared',
    [
        ('<row r="2"><c><v>1</v></c></row><row r="2"><c><v>2</v></c></row>', None),  # Zeile doppelt
        ('<row r="3"/><row r="2"/>', None),
        ('<row r="0"><c><v>1</v></c></row>', None),
        ('<row r="x"><c><v>1</v></c></row>', None),
        ('<row><c r="a1"><v>1</v></c></row>', None),
        ('<row><c r="A0"><v>1</v></c></row>', None),
        ('<row><c r="A1048577"><v>1</v></c></row>', None),
        ('<row r="2"><c r="A3"><v>1</v></c></row>', None),
        ('<row r="05"><c r="A5"><v>1</v></c></row>', None),
        ('<row><c r="B1"><v>1</v></c><c r="A1"><v>2</v></c></row>', None),
        ('<row><c t="s"><v>3</v></c></row>', '<si><t>a</t></si>'),
        ('<row><c t="s"><v>x</v></c></row>', '<si><t>a</t></si>'),
        ('<row><c t="s"/></row>', '<si><t>a</t></si>'),
        ('<row><c s="x"><v>1</v></c></row>', None),
        ('<row><c t="s"><v>0</v></c></row>', '<!DOCTYPE sst [<!ENTITY a "b">]><sst><si><t>&a;</t></si></sst>'),
    ],
)
def test_fast_excel_reader_refuses_contradictions(sheet, shared):
    with pytest.raises(ValueError):
        list(iter_xlsx_table(_workbook(sheet, shared), 0))


@pytest.mark.parametrize(
    'root',
    [
        '<!DOCTYPE worksheet [<!ENTITY a "aaaaaaaaaa">]><worksheet xmlns="{main}"><sheetData><row><c t="inlineStr">'
        '<is><t>&a;</t></is></c></row></sheetData></worksheet>',
        '<!DOCTYPE worksheet SYSTEM "http://example.invalid/x.dtd"><worksheet xmlns="{main}"/>',
        '<?xml version="1.0"?><!DOCTYPE w [<!ENTITY e SYSTEM "file:///etc/hostname">]><worksheet xmlns="{main}">'
        '<sheetData><row><c t="inlineStr"><is><t>&e;</t></is></c></row></sheetData></worksheet>',
        '<sheet xmlns="{main}"><sheetData><row><c><v>1</v></c></row></sheetData></sheet>',
    ],
)
def test_fast_excel_reader_refuses_declarations_and_foreign_roots(root):
    data = _workbook('', root=root.format(main=table_samples._MAIN))
    assert _both(data) == ['abgelehnt', 'abgelehnt']


def test_typed_values_and_doubt_of_single_cells():
    texts = ['', ' ', '7', '0012', '1.234', '1,234', '1.234,5', '1,234.5', '3,50 €', '€3.50', '3,505 €', '-$1,234.56',
             'EUR 1.234,56', '12 CHF', '07.12.2026', '2026-12-07', '03/04/2026', '12/31/2026 9:30 pm', '9:30',
             '09:30:15', '9:30 Uhr', '25:00', 'Café', 'ſ12', '1 234,5', '−3,5', '3,5-', '١٢٣']  # fmt: skip
    numbers = [('3.5', '', False), ('0.019', '', True), ('3.505', 'EUR', False), ('1E+31', '', False),
               ('12', 'USD', False)]  # fmt: skip
    cells = texts + []
    for text, currency, percent in numbers:
        cell = NumberValue(text)
        cell.currency, cell.percent = currency, percent
        cells.append(cell)
    readings = [formats.Reading(kind) for kind in formats.KINDS] + [
        formats.Reading('datum', order='mdy'), formats.Reading('datum', order='dmy'),
        formats.Reading('geld', notation='en', currency='USD', scale=2),
        formats.Reading('geld', notation='de', currency='EUR', scale=2, plain=True),
        formats.Reading('zahl', notation='en', scale=1), formats.Reading('zahl', notation='de', scale=3),
    ]  # fmt: skip
    found = {(reading, cell, type(cell)): formats.typed(reading, cell) for reading in readings for cell in cells}
    assert all(len(values) == 5 for values in found.values())
    usd, eur, en, de = readings[-4:]
    number = cells[len(texts) :]
    assert found[usd, '-$1,234.56', str] == (-123456, None, None, None, False)
    assert found[usd, '3,50 €', str] == (None, None, None, None, False)  # andere Währung
    assert found[eur, '3,505 €', str] == (None, None, None, None, True)  # 3,505 € hat keine ganzen Cent, doppeldeutig
    assert found[eur, '1.234,5', str] == (123450, None, None, None, False)  # ohne Zeichen: Überschrift nennt €
    assert found[usd, '1.234,5', str] == (None, None, None, None, False)  # dort nicht
    assert found[en, '1.234', str] == (None, None, None, None, True)  # 1,234 hat keine ganzen Zehntel
    assert found[de, '1.234', str] == (1234000, None, None, None, True)
    assert found[eur, number[0], NumberValue] == (350, None, None, None, False)
    assert found[eur, number[2], NumberValue] == (None, None, None, None, False)  # keine ganzen Cent: nicht gerundet
    assert found[eur, number[4], NumberValue] == (None, None, None, None, False)  # Excel-Zahl in Dollar
    assert found[de, number[1], NumberValue] == (None, None, None, None, False)  # Prozent bleibt Text
    datum, mdy, dmy = (formats.Reading('datum'), *readings[len(formats.KINDS) : len(formats.KINDS) + 2])
    assert found[datum, '07.12.2026', str] == (None, '2026-12-07', 1, None, False)
    assert found[mdy, '03/04/2026', str] == (None, '2026-03-04', 3, None, True)
    assert found[dmy, '03/04/2026', str] == (None, '2026-04-03', 5, None, True)
    assert found[mdy, '12/31/2026 9:30 pm', str] == (None, '2026-12-31', 4, 1290, False)
    assert found[formats.Reading('uhrzeit'), '9:30 Uhr', str][3] == 570
    assert all(
        values == (None, None, None, None, False) for (reading, *_), values in found.items() if reading.kind == 'text'
    )
    for text in texts:
        if text.strip() and formats._DIGIT.search(text):
            text = text.strip()
            found = formats.dates(text)
            values = formats.numbers(text)
            assert formats._look(text) == (
                tuple(found), 'dmy' in found or 'mdy' in found or bool(formats._SLASH.fullmatch(text)),
                formats.minute(text) is not None,
                not found and formats.minute(text) is None and formats.instant(text) is not None,
                formats.amount(text), values,
                {notation: formats.scale(number) for notation, number in values.items()},
            )  # fmt: skip


def test_no_cell_text_stays_in_memory_after_an_import(tmp_path):
    import gc
    import tracemalloc

    from myai.engine import csv_reader, xlsx_reader

    for module in (formats, prepare, store, xlsx_reader, csv_reader):
        assert not [name for name, value in vars(module).items() if hasattr(value, 'cache_info')], module

    def rows():
        yield 1, ['Nr', 'Datum', 'Betrag', 'Rezension']
        for n in range(2, 5_002):
            yield n, [str(n), f'{1 + n % 28:02d}.12.2026', f'{n},50 €', f'Rezension {n} ' + 'ä' * 500]

    prepare.prepare(rows(), tmp_path / 'warm.sqlite', _opener)
    gc.collect()
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        prepare.prepare(rows(), tmp_path / 't.sqlite', _opener)
        gc.collect()
        left = tracemalloc.get_traced_memory()[0] - before
    finally:
        tracemalloc.stop()
    assert left < 256 * 1024  # die Texte waren rund 2,6 Millionen Zeichen


def test_three_imports_at_once_all_finish_one_after_the_other(world):
    """Drei Personen öffnen gleichzeitig je eine Datei: alle kommen an, nacheinander aufbereitet (nebeneinander
    warteten sie aufeinander bei jedem Schritt der Datenbank)."""
    import threading
    import time

    people = ('alice', 'bob', 'carol')
    projects = [world.project(owner, 'A') for owner in people]
    uploads = []
    for n, (owner, a) in enumerate(zip(people, projects)):
        data = ('Bon;Zeit;Betrag\n' + ''.join(f'{100_000 + k};{1 + k % 28:02d}.12.2026 {8 + k % 12:02d}:{k % 60:02d};'
                                               f'{k % 97 + n},{k % 100:02d}\n' for k in range(20_000))).encode()  # fmt: skip
        uploads.append((owner, a, world.file(owner, a, f'kasse{n}.csv', data)))
    results, running, most = {}, [0], [0]
    real = prepare.prepare

    def counted(*args, **kwargs):
        running[0] += 1
        most[0] = max(most[0], running[0])
        try:
            return real(*args, **kwargs)
        finally:
            running[0] -= 1

    def run(owner, a, upload):
        try:
            results[upload] = store.open_table(owner, a, world.uploads, upload)['table'].name
        except Exception as error:  # noqa: BLE001 – the test shows what went wrong
            results[upload] = repr(error)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(prepare, 'prepare', counted)
        start = time.monotonic()
        workers = [threading.Thread(target=run, args=item) for item in uploads]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(120)
    assert sorted(results.values()) == ['kasse0.csv', 'kasse1.csv', 'kasse2.csv'] and most[0] == 1
    assert time.monotonic() - start < 30
    assert len(_files(world)) == 3


def test_blank_cells_and_foreign_xml_count_against_the_budgets(world, monkeypatch):
    a = world.project('alice', 'A')
    monkeypatch.setattr(prepare, 'MAX_CELLS', 5_000)
    blank = _book('<row r="1"><c t="s"><v>0</v></c></row>' + ('<row>' + '<c t="s"><v>1</v></c>' * 256 + '</row>') * 40,
                  ['h', ' '])  # fmt: skip
    with pytest.raises(store.TableError, match=r'mehr als 5\.000 Zellen'):
        store.open_table('alice', a, world.uploads, world.file('alice', a, 'leer.xlsx', blank))
    monkeypatch.setattr(source, 'MAX_ELEMENTS', 1_000)
    foreign = _book('<row r="1"><c t="s"><v>0</v></c></row>' + ('<row><c><v>1</v></c>' + '<x/>' * 40 + '</row>') * 100,
                    ['h'])  # fmt: skip
    with pytest.raises(store.TableError, match='Das Blatt enthält zu viel'):
        store.open_table('alice', a, world.uploads, world.file('alice', a, 'fremd.xlsx', foreign))
    assert not world.folder.exists() or _files(world) == []


def test_sixty_typed_columns_get_their_values(tmp_path):
    """So viele gelesene Spalten, wie SQLite in einer Anweisung verknüpft (60 von 64): alle bekommen ihre Werte;
    mehr erlaubt die Lesart nicht."""
    target = tmp_path / 't.sqlite'
    head = [f'Tag {n}' for n in range(256)]
    rows = [(1, head)] + [(line, [f'{line:02d}.12.2026'] * 256) for line in range(2, 6)]
    assert prepare.prepare(iter(rows), target, _opener) == {'rows': 5, 'columns': 256}
    with closing(_opener(target)) as connection:
        meta = _meta(connection)
        body, _ = reading.complete(connection, meta, PLAN)
        rule = {'kind': 'date', 'by': 'person', 'order': None}
        body['columns'] = [dict(rule, col=col, heading=f'Tag {col - 1}') for col in range(1, reading.MAX_TYPED + 1)]
        n, _ = reading.build(connection, meta, reading.checked(body), 1, lambda: None)
        assert connection.execute(f'SELECT d1, w1, d60, w60 FROM l{n} WHERE pos = 5').fetchone() == (
            '2026-12-05', 6, '2026-12-05', 6
        )  # fmt: skip
        body['columns'].append(dict(rule, col=61, heading='Tag 60'))
        with pytest.raises(reading.ReadingError):
            reading.checked(body)


def _raw_book(sheet_xml, shared_xml):
    """A workbook of one sheet without manifest and the shared strings exactly as given."""
    from io import BytesIO
    import zipfile

    main = table_samples._MAIN
    out = BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        archive.writestr(
            'xl/worksheets/sheet1.xml', f'<worksheet xmlns="{main}"><sheetData>{sheet_xml}</sheetData></worksheet>'
        )
        archive.writestr('xl/sharedStrings.xml', f'<sst xmlns="{main}">{shared_xml}</sst>')
    return out.getvalue()


@pytest.mark.parametrize('depth', [20_000, 30_000])
def test_nested_shared_strings_are_refused_at_once(world, depth):
    """Ein ``si`` in einem anderen wiederholte dessen Text in jedem: 1–1,4 KB Datei, Minuten und Gigabytes. Jetzt
    abgelehnt, ehe etwas wächst, in beiden Lesern."""
    import time
    import tracemalloc

    data = _raw_book('<row><c t="s"><v>0</v></c></row>', '<si>' * depth + '<t>a</t>' * depth + '</si>' * depth)
    assert len(data) < 1_500
    start = time.monotonic()
    tracemalloc.start()
    try:
        with pytest.raises(ValueError) as refused:
            list(source.rows('xlsx', data, 0))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert str(refused.value.__cause__ or refused.value) == 'Nested shared string'
    assert time.monotonic() - start < 2 and peak < 16 * 2**20
    with pytest.raises(ValueError):
        list(iter_xlsx_rows(data))
    a = world.project('alice', 'A')
    with pytest.raises(store.TableError, match='beschädigt'):
        store.open_table('alice', a, world.uploads, world.file('alice', a, 'tief.xlsx', data))
    assert _files(world) == []


def test_shared_strings_count_against_the_element_budget_and_depth():
    from myai.engine.xlsx_reader import iter_xlsx_table

    flat = _raw_book('<row><c t="s"><v>0</v></c></row>', '<si><t>a</t></si>' * 40)
    assert list(iter_xlsx_table(flat, 0, max_elements=90))[0] == (1, ['a'])
    with pytest.raises(ValueError, match='Worksheet too large'):
        list(iter_xlsx_table(flat, 0, max_elements=70))  # 81 Elemente in den Zeichenketten, 3 im Blatt
    deep = _raw_book('<row><c t="s"><v>0</v></c></row>', '<si>' + '<r>' * 70 + '</r>' * 70 + '</si>')
    with pytest.raises(ValueError):
        list(iter_xlsx_table(deep, 0))


def test_reading_checks_also_where_no_row_comes():
    """Fremdes XML ohne Zeilen, in den Zeichenketten wie im Blatt: geprüft wird nach jedem Stück, nicht erst bei der
    nächsten Zeile; eine Prüfung, die abbricht, beendet das Lesen."""
    from myai.engine.xlsx_reader import iter_xlsx_table

    data = _raw_book('<x/>' * 90_000 + '<row><c><v>1</v></c></row>', '<si><t>a</t></si>' + '<x/>' * 100_000)
    calls = []
    assert list(iter_xlsx_table(data, 0, check=lambda: calls.append(1))) == [(1, ['1'])]
    assert len(calls) >= 10  # 400 KB Zeichenketten und 360 KB Blatt in Stücken zu 64 KB

    class Stop(Exception):
        pass

    def stop():
        calls.append(1)
        if len(calls) > 3:
            raise Stop()

    calls.clear()
    with pytest.raises(Stop):
        list(iter_xlsx_table(data, 0, check=stop))
    assert len(calls) == 4


def test_every_step_of_an_import_checks_within_a_second(tmp_path, monkeypatch):
    """Auch lange Schritte der Datenbank (Einfügen, das Schreiben der erkannten Werte) prüfen Abbruch und Notbremse
    zwischendurch; ein Abbruch mitten in einem solchen Schritt hinterlässt nichts."""
    import sys
    import time

    rows = [(n + 1, [f'{n % 9000},{n % 100:02d} €', f'{1 + n % 28:02d}.12.2026', f'{n * 7}', f'Text {n % 50}'])
            for n in range(120_000)]  # fmt: skip
    rows.insert(0, (0, ['Betrag', 'Datum', 'Nummer', 'Notiz']))
    marks = []

    def cancel():
        marks.append((time.monotonic(), sys._getframe(2).f_code.co_name))
        return False

    start = time.monotonic()
    prepare.prepare(rows, tmp_path / 't.sqlite', _opener, cancel=cancel)
    marks.append((time.monotonic(), 'end'))
    times = [start] + [at for at, _ in marks]
    assert max(b - a for a, b in zip(times, times[1:])) < 1.0
    assert 'step' in {where for _, where in marks}  # auch aus SQLite heraus

    monkeypatch.setattr(prepare, 'CHECK_EVERY', 10**9)  # nur noch die Prüfung in den Schritten der Datenbank
    calls = []

    def cancel_in_the_database():
        calls.append(sys._getframe(2).f_code.co_name)
        return len(calls) > 2

    with pytest.raises(prepare.Cancelled):
        prepare.prepare(rows, tmp_path / 'u.sqlite', _opener, cancel=cancel_in_the_database)
    assert calls[-1] == 'step' and sorted(path.name for path in tmp_path.iterdir()) == ['t.sqlite']


def test_the_sheet_list_reads_no_styles_and_one_file_of_a_person_at_a_time(world, monkeypatch):
    """Die Blattübersicht liest keine Formatvorlagen (20 KB Datei mit 8 MB davon); vor ihrem Zug wird je Person nur
    eine Datei gelesen, und wer schon eine wartende hat, bekommt sofort die Absage, ohne dass gelesen wird."""
    from io import BytesIO
    import threading
    import tracemalloc
    import zipfile

    main = table_samples._MAIN
    out = BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('xl/worksheets/sheet1.xml', f'<worksheet xmlns="{main}"><sheetData/></worksheet>')
        archive.writestr('xl/styles.xml', f'<styleSheet xmlns="{main}"><cellXfs>' + '<xf numFmtId="14"/>' * 400_000
                         + '</cellXfs></styleSheet>')  # fmt: skip
    assert len(out.getvalue()) < 40_000
    tracemalloc.start()
    try:
        assert xlsx_sheets(out.getvalue()) == [(None, 'path:xl/worksheets/sheet1.xml')]
        assert tracemalloc.get_traced_memory()[1] < 2 * 2**20
    finally:
        tracemalloc.stop()

    a, b = world.project('alice', 'A'), world.project('bob', 'B')
    first, second = (world.file('alice', a, f'{name}.csv', b'Nr\n1\n') for name in ('eins', 'zwei'))
    bobs = world.file('bob', b, 'bob.csv', b'Nr\n2\n')
    looking, go, read = threading.Event(), threading.Event(), []
    real_sheets, real_original = store._sheets, store._original

    def slow_sheets(kind, data):
        looking.set()
        go.wait(10)
        return real_sheets(kind, data)

    monkeypatch.setattr(store, '_sheets', slow_sheets)
    monkeypatch.setattr(
        store, '_original', lambda handler, owner, upload: read.append(upload) or real_original(handler, owner, upload)
    )
    results = {}
    worker = threading.Thread(target=lambda: results.update(eins=store.open_table('alice', a, world.uploads, first)))
    worker.start()
    assert looking.wait(10)
    with pytest.raises(store.TableError, match='Es wird schon eine Datei gelesen') as busy:
        store.open_table('alice', a, world.uploads, second)
    assert busy.value.status == 429 and read == [first]
    go.set()
    assert 'table' in store.open_table('bob', b, world.uploads, bobs)  # eine andere Person liest daneben
    worker.join(10)
    assert 'table' in results['eins']

    running, waiting = store.Turn('bob'), store.Turn('alice')
    assert running.enter() and not waiting.enter()
    read.clear()
    with pytest.raises(store.TableError, match='Es wird schon eine Datei gelesen'):
        store.open_table('alice', a, world.uploads, second)
    assert read == []
    waiting.leave()
    running.leave()
    assert 'table' in store.open_table('alice', a, world.uploads, second)
