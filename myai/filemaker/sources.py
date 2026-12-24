"""Echte Daten für die neue Datei: CSV/Excel dieses Chats oder seines Projekts, Tabellen des Projekts, Dokumente.

Zahlen kommen aus diesen Dateien, nie aus dem Text des Modells: ``table`` liest die Zeilen, ``chart`` rechnet Summen oder
Anzahlen je Beschriftung.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

from myai.engine.xlsx_reader import NumberValue
from myai.filemaker import values
from myai.filemaker.spec import MAX_DOCUMENT, SpecError
from myai.tables import formats, source as table_source

MAX_SOURCE_BYTES = 16 * 1024 * 1024
MAX_SOURCE_ROWS = 100_000
_KINDS = {'datum': 'date', 'geld': 'currency', 'zahl': 'number'}


class Sources:
    """``files``: {Kennung: Name} der Anhänge dieses Chats; alles andere wird über ``owner`` und ``session_id`` geholt."""

    def __init__(self, owner, session_id, handler, files):
        self.owner, self.session_id, self.handler = owner, session_id, handler
        self.files = dict(files or {})
        self._read = {}
        self.used = False  # something of the person's files was looked at: its names may stand in an error

    # ---- finding a file ----

    def _project(self, db):
        from myai.base.database import Project, Session

        name = db.query(Session.folder).filter_by(id=self.session_id, owner=self.owner).scalar()
        return db.query(Project).filter_by(owner=self.owner, name=name).first() if name else None

    def _candidates(self):
        """``[(name, key, reader)]``: chat attachments, then the project's files and tables."""
        from myai.base.database import ProjectSource, ProjectTableFile, SessionLocal

        files = self.files or self._attached()
        found = [(name, ident, lambda ident=ident: self._upload(ident)) for ident, name in files.items()]
        with SessionLocal() as db:
            project = self._project(db)
            if project is None:
                return found
            for row in db.query(ProjectSource).filter_by(project_id=project.id, kind='file'):
                found.append((row.title, row.reference, lambda ident=row.reference: self._upload(ident)))
            tables = db.query(ProjectTableFile).filter_by(owner=self.owner, project_id=project.id, state='here')
            for row in tables.order_by(ProjectTableFile.at.desc()):
                found.append((row.name, row.revision, lambda revision=row.revision: self._table_file(revision)))
        return found

    def _attached(self):
        """Outside a running answer (the „Ja“ on the question card): the files attached in this chat."""
        from myai import chat_files
        from myai.base.attachment_refs import upload_display_name

        identifiers = chat_files._attached(self.owner, self.session_id)
        rows = chat_files._rows(self.owner, self.handler, identifiers) if identifiers else {}
        return {ident: upload_display_name(rows[ident]) for ident in identifiers if ident in rows}

    def _upload(self, ident):
        from myai import chat_files

        row = chat_files._rows(self.owner, self.handler, [ident]).get(ident)
        if row is None:
            raise SpecError('Diese Datei ist nicht mehr da.')
        try:
            return chat_files.load(row['path'])
        except Exception as error:
            raise SpecError(str(getattr(error, 'detail', '')) or 'Die Datei konnte nicht gelesen werden.') from None

    def _table_file(self, revision):
        from myai.tables import files as table_files

        try:
            original = table_files.read(self.owner, revision, self.handler)
            if original.size > MAX_SOURCE_BYTES:
                raise SpecError('Diese Tabelle ist zu groß, um sie ganz in eine neue Datei zu übernehmen.')
            return original.whole()
        except SpecError:
            raise
        except Exception as error:
            raise SpecError(str(error) or 'Die Tabelle konnte nicht gelesen werden.') from None

    def _open(self, wanted):
        """The bytes and name of the file the model means by ``file`` (a name or an id)."""
        self.used = True
        candidates = self._candidates()
        matches = [item for item in candidates if wanted in (item[1], item[0])]
        if not matches and isinstance(wanted, str):
            matches = [item for item in candidates if item[0].casefold() == wanted.casefold()]
        if not matches and wanted is None:
            matches = [item for item in candidates if item[0].lower().endswith(('.csv', '.xlsx'))]
            matches = matches if len({item[1] for item in matches}) == 1 else []
        if not matches:
            names = '; '.join(sorted({item[0] for item in candidates if item[0].lower().endswith(('.csv', '.xlsx'))}))
            raise SpecError(f'Diese Tabelle gibt es hier nicht. Vorhanden: {names or "keine CSV- oder Excel-Datei"}.')
        name, key, read = matches[0]
        if not name.lower().endswith(('.csv', '.xlsx')):
            raise SpecError(f'„{name}“ ist keine CSV- oder Excel-Datei.')
        if key not in self._read:
            self._read[key] = read()
        return name, self._read[key]

    # ---- reading the rows ----

    def _rows(self, name, data, sheet):
        """``(headers, rows)``; the first row with a text is the header."""
        kind = 'csv' if name.lower().endswith('.csv') else 'xlsx'
        try:
            sheets = table_source.sheets(kind, data)
            index = 0
            if sheet is not None:
                titles = [title for title, _ in sheets]
                if sheet in titles:
                    index = titles.index(sheet)
                elif type(sheet) is int and 0 <= sheet < len(sheets):
                    index = sheet
                else:
                    raise SpecError(f'Blatt „{sheet}“ gibt es nicht. Blätter: {", ".join(str(t) for t in titles)}.')
            headers, rows = None, []
            for _line, cells in table_source.rows(kind, data, index):
                if not any(str(cell).strip() for cell in cells):
                    continue
                if headers is None:
                    headers = [str(cell).strip() for cell in cells]
                    continue
                rows.append(cells)
                if len(rows) > MAX_SOURCE_ROWS:
                    raise SpecError(f'„{name}“ hat zu viele Zeilen für eine neue Datei.')
        except SpecError:
            raise
        except Exception as error:
            raise SpecError(str(table_source.unreadable(kind, error))) from None
        if not headers:
            raise SpecError(f'„{name}“ ist leer.')
        while headers and not headers[-1]:
            headers.pop()
        headers = [head or f'Spalte {i + 1}' for i, head in enumerate(headers)]
        seen = Counter()
        for i, head in enumerate(headers):
            seen[head] += 1
            if seen[head] > 1:
                headers[i] = f'{head} ({seen[head]})'
        return headers, [[row[i] if i < len(row) else '' for i in range(len(headers))] for row in rows]

    @staticmethod
    def _wanted_columns(headers, names):
        if not names:
            return list(range(len(headers)))
        found = []
        for name in names:
            matches = [i for i, head in enumerate(headers) if head.casefold() == str(name).casefold()]
            if not matches:
                raise SpecError(f'Spalte „{name}“ gibt es nicht. Spalten: {", ".join(headers)}.')
            found.append(matches[0])
        return found

    @staticmethod
    def _column(headers, rows, index):
        """The type of one column as its cells say it, and how its cells are read."""
        stats = formats.Stats(headers[index])
        for row in rows:
            stats.add(row[index])
        reading = stats.reading()
        percent = rows and all(
            not str(row[index]).strip()
            or getattr(row[index], 'percent', False)
            or str(row[index]).strip().endswith('%')
            for row in rows
        )
        kind = 'percent' if percent else _KINDS.get(reading.kind, 'text')
        return kind, reading

    def _typed(self, kind, reading, cell):
        if kind == 'text':
            return values.clean(cell) or None
        try:
            if kind == 'date' and reading.order and not isinstance(cell, NumberValue):
                found = formats.dates(str(cell).strip())
                if reading.order in found:
                    return found[reading.order][0]
            return values.parse(kind, cell, notation=reading.notation)
        except values.Unreadable:
            return values.clean(cell) or None

    def table(self, wanted, *, max_rows, max_columns):
        name, data = self._open(wanted.get('file'))
        headers, rows = self._rows(name, data, wanted.get('sheet'))
        chosen = self._wanted_columns(headers, wanted.get('columns'))
        if len(chosen) > max_columns:
            raise SpecError(
                f'„{name}“ hat {len(chosen)} Spalten, hier passen höchstens {max_columns}. Nenne mit „columns“ die '
                f'gewünschten: {", ".join(headers)}.'
            )
        if len(rows) > max_rows:
            raise SpecError(
                f'„{name}“ hat {len(rows):,} Zeilen, hier passen höchstens {max_rows:,}. Fasse zusammen (Diagramm mit '
                '„from“) oder nimm eine Excel-Datei.'.replace(',', '.')
            )
        columns, cells = [], []
        for index in chosen:
            kind, reading = self._column(headers, rows, index)
            columns.append({'name': headers[index], 'type': kind, 'currency': reading.currency or 'EUR'})
            cells.append([self._typed(kind, reading, row[index]) for row in rows])
        for column, column_cells in zip(columns, cells):
            # A cell the column's type cannot read (a note among the amounts) keeps the column as text.
            if column['type'] != 'text' and any(isinstance(value, str) for value in column_cells):
                column['type'] = 'text'
                column_cells[:] = [
                    None if value is None else values.shown(_kind_of(value), value) for value in column_cells
                ]
        return {'columns': columns, 'rows': [list(row) for row in zip(*cells)]}

    def chart(self, wanted, *, max_labels, max_series):
        name, data = self._open(wanted.get('file'))
        headers, rows = self._rows(name, data, wanted.get('sheet'))
        label_index = self._wanted_columns(headers, [wanted.get('labels')])[0]
        operation = wanted.get('operation') or 'sum'
        if operation not in ('sum', 'count', 'value'):
            raise SpecError('„operation“ ist sum, count oder value.')
        names = wanted.get('values') or []
        names = [names] if isinstance(names, str) else names
        if operation != 'count' and not (isinstance(names, list) and 0 < len(names) <= max_series):
            raise SpecError(f'„values“: 1 bis {max_series} Spaltennamen mit Zahlen.')
        label_kind, label_reading = self._column(headers, rows, label_index)
        labels = [
            values.shown(label_kind, self._typed(label_kind, label_reading, row[label_index])) or 'leer' for row in rows
        ]
        indexes = self._wanted_columns(headers, names) if operation != 'count' else []
        totals, order = {}, []
        unit = ''
        readings = []
        for index in indexes:
            kind, reading = self._column(headers, rows, index)
            if kind == 'text':
                raise SpecError(f'Spalte „{headers[index]}“ enthält keine Zahlen.')
            unit = unit or (
                '€' if kind == 'currency' and reading.currency == 'EUR' else '%' if kind == 'percent' else ''
            )
            readings.append((kind, reading, index))
        for row, label in zip(rows, labels):
            if label not in totals:
                if operation == 'value' and len(order) >= max_labels:
                    raise SpecError(f'Höchstens {max_labels} Werte im Diagramm; nimm „sum“ je Gruppe.')
                totals[label] = [Decimal(0)] * max(1, len(readings))
                order.append(label)
            if operation == 'count':
                totals[label][0] += 1
                continue
            for position, (kind, reading, index) in enumerate(readings):
                number = self._typed(kind, reading, row[index])
                if isinstance(number, Decimal):
                    totals[label][position] += number
        if len(order) > max_labels:
            raise SpecError(
                f'Die Spalte „{headers[label_index]}“ hat {len(order)} verschiedene Werte; höchstens {max_labels} passen ins Diagramm.'
            )
        if operation == 'count':
            series = [{'name': 'Anzahl', 'values': [float(totals[label][0]) for label in order]}]
        else:
            series = [
                {'name': headers[index], 'values': [float(totals[label][position]) for label in order]}
                for position, (_kind, _reading, index) in enumerate(readings)
            ]
        return order, series, unit

    def document(self, identifier):
        self.used = True
        from myai.base.database import Document, SessionLocal

        with SessionLocal() as db:
            row = (
                db.query(Document.title, Document.current_content, Document.language)
                .filter(Document.id == str(identifier), Document.owner == self.owner, Document.is_active.is_(True))
                .first()
            )
        if row is None:
            raise SpecError('Dieses Dokument gibt es nicht.')
        if (row.language or 'markdown') not in ('markdown', 'text'):
            raise SpecError('Nur Textdokumente lassen sich in eine Datei verwandeln.')
        if len(row.current_content or '') > MAX_DOCUMENT:
            raise SpecError('Dieses Dokument ist zu lang für eine Datei.')
        return row.title, row.current_content or ''


def _kind_of(value):
    return 'date' if hasattr(value, 'isoformat') else 'number' if isinstance(value, Decimal) else 'text'
