"""Turn one sheet of a table file into a prepared SQLite file (14a).

The rows stream in once: their text goes into a part file next to the target (``<name>.<random>.part``), and each
column's different short values with how often they occur. The part file is renamed to the target only when
everything is written. ``cancel()`` and the emergency brake (``MAX_SECONDS``) are checked (``Watch``) every
``CHECK_EVERY`` rows, cells or values, empty ones too, within every long database step and, by the reader, after
every piece of the file; so a run stops within about a second. A cancelled or failed run leaves no part file and
never touches an existing target. Nothing of the cells is kept in memory after a run.

Format 3 of the prepared file holds the original only, nothing read into it (A2): which row holds the headings, and
how a column is read, is decided by a reading (``myai.tables.reading``), and its typed values lie in a layer of their
own beside the rows. Format 4 (A3) is the same with a key of its own per file in a protected profile
(``brain_database.table_key``); a file of format 3 is prepared anew when it is next opened::

    meta(key, value)        format, rows, width, and what the caller adds (revision, sheet, line kind)
    columns(position, source, long)      ``long``: filled cells longer than ``TYPED_CHARS`` (always text)
    rows(pos, line, t0, x0 … tN, xN)     every row with any text, title and heading rows too
    vals(p, t, x, n)        per column the different short values (``t`` as written, ``x`` its unit or '~' for a
                            text cell) and how many cells hold them

``t<i>`` is a cell's text as written (an Excel number as stored), ``x<i>`` the unit of an Excel number cell ('%',
a currency, '' for none) and NULL for any other cell. ``pos`` counts the rows with any text from 1 (the order of the
file), ``line`` is where the row stands in the original (the CSV record number, the Excel row number), ``source``
the column's number in the original (1 is column A or the first field), so that every cell keeps its coordinate.
Column names in SQL are made from positions only, never from the file.
"""

from pathlib import Path
from secrets import token_hex
from time import monotonic
import shutil

from myai.app.backup_journal import _sync_dir, _sync_file
from myai.engine.xlsx_reader import NumberValue

FORMAT = 4
MAX_COLUMNS = 256
# What one prepared file may hold at most (provisional values). The work is bounded by these
# budgets, the same on every device: every cell read counts (empty and blank ones inside a row too, and the padding
# of a written row up to the table's width), so do rows (empty ones too), the text written (a small workbook can
# repeat one shared text in every cell) and the file. 20,000 reviews of 2,000 characters fit, also of four-byte
# emoji, and so does Probe B (200,000 × 9).
MAX_ROWS = 1_048_576  # as many as a worksheet has
MAX_CELLS = 2_000_000
MAX_CELL_CHARS = 131_072  # as a CSV field may have (csv.field_size_limit)
MAX_TEXT_CHARS = 50_000_000
MAX_FILE_BYTES = 256 * 1024 * 1024
TYPED_CHARS = 100  # a longer text is text: no date, time, amount or number is written that long
CHECK_EVERY = 20_000
# Only an emergency brake (a stalled disk, a machine under far too much load): what the budgets let through takes a
# fraction of this. It is no size limit and says so.
MAX_SECONDS = 120
# The budget of the PC (A3): only for a large file (over 4 MB), which only a PC opens, in a child process
# of its own (``myai.tables.worker``). Every file up to 4 MB has the budget above on every device, so that phone and
# PC decide alike. 200 million characters, so that 8 million cells of an ordinary till export fit (Probe C). The
# Excel limits of the PC are in ``myai.tables.source``.
PC = {'cells': 8_000_000, 'chars': 200_000_000, 'file_bytes': 512 * 1024 * 1024, 'seconds': 600}
BUDGETS = ('normal', 'pc')
_BATCH = 1000
STEPS = 200_000  # database steps between two checks within one statement (some milliseconds)
TEXT = '~'  # the unit of a text cell among the values (an Excel number has '', '%' or a currency)


class Cancelled(Exception):
    """The import was called off; nothing of it stays."""


class TableError(ValueError):
    """A file or table that cannot be used, with a sentence for the person and the matching HTTP status."""

    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


def limit(budget, name):
    """One limit of a budget ('normal' or 'pc'): ``cells``, ``rows``, ``chars``, ``file_bytes`` or ``seconds``."""
    if budget not in BUDGETS:
        raise ValueError('budget')
    normal = {'cells': MAX_CELLS, 'rows': MAX_ROWS, 'chars': MAX_TEXT_CHARS, 'file_bytes': MAX_FILE_BYTES,
              'seconds': MAX_SECONDS}  # fmt: skip
    return (PC if budget == 'pc' else {}).get(name, normal[name])


class Watch:
    """``cancel()`` and the emergency brake of one run: calling it raises Cancelled or TableError (503). The clock
    starts with the Watch; a reader may call it too (``myai.tables.store``). ``rows`` and ``cells`` say how far the
    run got; ``report(watch)``, if given, hears it at every call."""

    def __init__(self, cancel=None, *, seconds=None, report=None):
        self._cancel = cancel or (lambda: False)
        self._seconds = MAX_SECONDS if seconds is None else seconds
        self._deadline = monotonic() + self._seconds
        self._report = report
        self.stopped = None  # what ended a database step
        self.rows = self.cells = 0

    def __call__(self):
        if self._report is not None:
            self._report(self)
        if self._cancel():
            raise Cancelled()
        if monotonic() > self._deadline:
            raise TableError(
                f'Die Tabelle ließ sich nicht in {self._seconds} Sekunden aufbereiten. Bitte später noch einmal öffnen.',
                503,
            )

    def step(self):
        """For SQLite's progress handler: nonzero ends the running statement; why is kept in ``stopped``."""
        try:
            self()
        except BaseException as error:
            self.stopped = error
            return 1
        return 0


def _number(value):
    return f'{value:,}'.replace(',', '.')


def _disk_left(folder):
    """Whether the disk still has room (then a full database means ``MAX_FILE_BYTES`` was reached)."""
    try:
        return shutil.disk_usage(folder).free > 64 * 1024 * 1024
    except OSError:
        return False


def database_error(error):
    """Whether ``error`` comes from the database (SQLite or SQLCipher): disk full, file too big, I/O."""
    return type(error).__module__.split('.')[0] in ('sqlite3', 'sqlcipher3')


def unit(cell):
    """'%' for a percentage, the currency its format names, '' for a plain Excel number."""
    return '%' if cell.percent else cell.currency


def cell(text, kept):
    """A cell as the reader gave it, from its text and unit (``kept``: None for a text cell)."""
    if kept is None or kept == TEXT:
        return text or ''
    cell = NumberValue(text or '')
    cell.percent = kept == '%'
    cell.currency = '' if cell.percent else kept
    return cell


def journal(path):
    """The rollback journal SQLite keeps next to ``path`` while a write runs (left behind when it was stopped)."""
    path = Path(path)
    return path.with_name(path.name + '-journal')


def part_of(target):
    """A new part file next to ``target``, where its rows are written until all of them are there."""
    target = Path(target)
    return target.with_name(f'{target.name}.{token_hex(4)}.part')


def prepare(rows, target, opener, *, cancel=None, meta=None, budget='normal', part=None):
    """Write the rows ``(line, [cells])`` as a prepared table to ``target``; returns ``{'rows', 'columns'}``.

    ``cells[i]`` is the cell in column ``i + 1`` of the original. ``opener(path, create=True)`` opens the part file
    the way the profile stores its databases (SQLCipher in a protected profile, with the file's own key). ``meta``
    ({key: text}) is kept with the table. ``cancel`` is a function or the ``Watch`` the reader of ``rows`` uses too.
    ``budget`` names the limits (``limit``); ``part`` the part file (``part_of``) when the caller must know it.
    Raises TableError, Cancelled.
    """
    target = Path(target)
    watch = cancel if isinstance(cancel, Watch) else Watch(cancel, seconds=limit(budget, 'seconds'))
    part = Path(part) if part is not None else part_of(target)
    file_bytes = limit(budget, 'file_bytes')
    connection = opener(part, create=True)
    try:
        try:
            connection.set_progress_handler(watch.step, STEPS)
            summary = _write(connection, rows, watch, meta or {}, budget)
            connection.set_progress_handler(None, 0)
        except Exception as error:
            if watch.stopped is not None:
                raise watch.stopped from None
            if not database_error(error):
                raise
            full = 'full' in str(error).lower()
            raise TableError(
                f'Die Tabelle ist zu groß für die Vorschau (mehr als {file_bytes // 2**20} MB aufbereitet).'
                if full and _disk_left(part.parent)
                else 'Die Tabelle ließ sich nicht ablegen. Vielleicht ist der Speicher voll.',
                507 if full else 500,
            ) from None
        connection.commit()
        connection.close()
        _sync_file(part)
        journal(target).unlink(missing_ok=True)  # a stopped write's journal belongs to the file replaced
        part.replace(target)
        _sync_dir(target.parent)
        return summary
    except BaseException:
        connection.close()
        part.unlink(missing_ok=True)
        raise


def _write(connection, rows, check, meta, budget='normal'):
    max_rows, max_cells, max_chars = (limit(budget, name) for name in ('rows', 'cells', 'chars'))
    connection.execute('PRAGMA journal_mode = OFF')
    connection.execute('PRAGMA synchronous = OFF')
    connection.execute('PRAGMA temp_store = MEMORY')  # sorting and lookup tables never land unencrypted on disk
    page = int(connection.execute('PRAGMA page_size').fetchone()[0])
    connection.execute(f'PRAGMA max_page_count = {limit(budget, "file_bytes") // page}')
    connection.execute('CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
    connection.execute(
        'CREATE TABLE columns (position INTEGER PRIMARY KEY, source INTEGER NOT NULL, long INTEGER NOT NULL)'
    )
    connection.execute('CREATE TABLE rows (pos INTEGER PRIMARY KEY, line INTEGER NOT NULL)')
    connection.execute(
        'CREATE TABLE vals (p INTEGER NOT NULL, t TEXT NOT NULL, x TEXT NOT NULL, n INTEGER NOT NULL, '
        'PRIMARY KEY (p, t, x)) WITHOUT ROWID'
    )
    width, count, batch, chars = 0, 0, [], 0
    # Per column, for this run only: how often each different short value occurs (a number cell by its text and
    # unit), and how many long texts are filled. Written to ``vals`` at the end, then dropped.
    seen, long = [], []
    read = used = 0
    next_check = CHECK_EVERY

    def too_many_cells():
        return TableError(
            f'Die Tabelle ist zu groß für die Vorschau: mehr als {_number(max_cells)} Zellen (Zeilen mal Spalten,'
            ' leere mitgezählt).'
        )

    def widen(wanted):
        nonlocal width
        if wanted > MAX_COLUMNS:
            raise TableError(f'Die Tabelle hat mehr als {MAX_COLUMNS} Spalten. So viele lassen sich noch nicht öffnen.')
        for position in range(width, wanted):
            connection.execute(f'ALTER TABLE rows ADD COLUMN t{position} TEXT')
            connection.execute(f'ALTER TABLE rows ADD COLUMN x{position} TEXT')
            seen.append({})
            long.append(0)
        width = max(width, wanted)

    def flush():
        if batch:
            size = 2 * width + 2
            marks = ', '.join('?' * size)
            connection.executemany(
                f'INSERT INTO rows VALUES ({marks})', [row + [None] * (size - len(row)) for row in batch]
            )
            batch.clear()

    # Every row as written. Each cell read counts against the budget, empty and blank ones too, and so does every
    # written cell of a row narrower than the table.
    for line, cells in rows:
        read += 1
        used += len(cells)
        if read + used >= next_check:
            check.rows, check.cells = read, used
            check()
            next_check = read + used + CHECK_EVERY
        if read > max_rows:
            raise TableError(f'Die Tabelle hat mehr als {_number(max_rows)} Zeilen. So viele lassen sich nicht öffnen.')
        if used > max_cells:
            raise too_many_cells()
        if not cells:
            continue
        sizes = list(map(len, cells))
        if max(sizes) > MAX_CELL_CHARS:
            raise TableError(f'Eine Zelle in Zeile {line} ist zu lang (mehr als {_number(MAX_CELL_CHARS)} Zeichen).')
        chars += sum(sizes)
        if chars > max_chars:
            raise TableError(
                f'Die Tabelle ist zu groß für die Vorschau (mehr als {max_chars // 1_000_000} Millionen Zeichen Text).'
            )
        read_here = len(cells)
        end = read_here
        while end and not cells[end - 1].strip():
            end -= 1
        if not end:
            continue
        if end < read_here:
            cells = cells[:end]
        if len(cells) > width:
            flush()
            widen(len(cells))
        if width > read_here:
            used += width - read_here
            if used > max_cells:
                raise too_many_cells()
        count += 1
        items = [None] * (2 * len(cells))
        items[0::2] = cells
        for position, cell in enumerate(cells):
            if type(cell) is NumberValue:
                kept = unit(cell)
                items[2 * position + 1] = kept
                key = str(cell), kept
            elif sizes[position] > TYPED_CHARS:
                if cell.strip():
                    long[position] += 1
                continue
            else:
                key = cell
            counts = seen[position]
            counts[key] = counts.get(key, 0) + 1
        batch.append([count, line, *items])
        if len(batch) >= _BATCH:
            flush()
    flush()
    if not count:
        raise TableError('In dieser Datei steht keine Tabelle.')
    check.rows, check.cells = read, used
    check()

    values, looked = [], 0
    for position, counts in enumerate(seen):
        seen[position] = None  # each column's counts go once written
        for key, times in counts.items():
            text, kept = key if type(key) is tuple else (key, TEXT)
            if not text.strip():
                continue
            values.append((position, text, kept, times))
            looked += 1
            if len(values) >= _BATCH:
                connection.executemany('INSERT INTO vals VALUES (?, ?, ?, ?)', values)
                values.clear()
            if looked >= next_check:
                check()
                next_check = looked + CHECK_EVERY
    connection.executemany('INSERT INTO vals VALUES (?, ?, ?, ?)', values)
    seen = counts = values = None
    connection.executemany(
        'INSERT INTO columns VALUES (?, ?, ?)', [(position, position + 1, long[position]) for position in range(width)]
    )
    connection.executemany(
        'INSERT INTO meta VALUES (?, ?)',
        [
            *((str(key), str(value)) for key, value in meta.items()),
            ('format', str(FORMAT)),
            ('rows', str(count)),
            ('width', str(width)),
        ],
    )
    return {'rows': count, 'columns': width}
