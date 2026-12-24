"""„Daten aktualisieren“ (14a A3): a new file of a table follows the old one's reading, and what would change is
compared before anything is kept.

Nothing is ever merged or added up: the new file replaces the old one in the project or stays a table of its own;
the person decides after seeing the comparison. ``carry`` makes the new file's reading from the old one: the heading
row and each role's column are found again by their headings, and the rules of these columns (kind, notation,
currency, order of day and month) and the time zone go along unchanged, so that no value is read another way without
a question. What does not fit stays open with its reason. Exceptions per row and answers about sum rows (each for
its set of rows) do not go along: line numbers of the old file say nothing about the new one. ``compare`` reads both layers with SQL and gives
counts, sums, days and at most ``MAX_EXAMPLES`` keys, never other cell text.
"""

import hashlib
from itertools import groupby

from . import reading

MAX_EXAMPLES = 5
MAX_KEY = 40
SHARED = 0.6  # of the old file's read headings, at least this share must stand in the new file's heading row


def _plain(text):
    return ' '.join(str(text or '').split()).casefold()


def _head_rows(connection, width):
    """The first rows as their headings would read (``reading.headings`` cuts the same way)."""
    return [
        (line, [_plain(reading._cut(text)) for text in cells])
        for _, line, cells in reading._row_cells(connection, width, 'pos <= ?', (reading.HEAD_ROWS,))
    ]


def same_build(old_body, connection, meta):
    """Whether the file open in ``connection`` is built like the one ``old_body`` read: a row among its first rows
    holds the heading of every role of the old reading once (so ``carry`` would ask nothing) and most of the old
    file's other read headings. Only the first ``reading.HEAD_ROWS`` rows are looked at, nothing is read or kept."""
    if old_body['header'] is None or old_body['measure'] is None or not old_body['roles']:
        return False
    rules = {rule['col']: rule for rule in old_body['columns']}
    heads = [_plain(rules[col]['heading']) for col in old_body['roles'].values()]
    wanted = [head for head in (_plain(rule['heading']) for rule in old_body['columns']) if head]
    if not all(heads) or not wanted:
        return False
    for _, texts in _head_rows(connection, int(meta['width'])):
        if all(texts.count(head) == 1 for head in heads) and sum(head in texts for head in wanted) >= SHARED * len(
            wanted
        ):
            return True
    return False


def carry(old_body, connection, meta, plan, chosen=None):
    """The reading ``old_body`` carried to the new file open in ``connection``: ``(body, questions, dropped)``.

    ``chosen`` ({role: column, 0 for none}) are the person's answers. ``questions``: ``[{'role', 'why', 'cols'}]``
    for a role whose heading is missing (``why`` 'missing') or stands more than once (``twice``, with the columns);
    such a role belongs to no column until answered. ``dropped`` counts the old file's exceptions per row."""
    chosen = chosen or {}
    width = int(meta['width'])
    rules = {rule['col']: rule for rule in old_body['columns']}
    heads = {role: _plain(rules[col]['heading']) for role, col in old_body['roles'].items()}
    by_heading = old_body['header'] is not None and any(heads.values())
    line, cells = None, []
    if by_heading:
        best = 0
        for found, texts in _head_rows(connection, width):
            hits = sum(1 for head in heads.values() if head and head in texts)
            if hits > best:
                best, line, cells = hits, found, texts
    fixed, questions, moved = {}, [], {}
    for role, old_col in old_body['roles'].items():
        if role in chosen:
            col = chosen[role] or None
        elif not by_heading:
            col = old_col if old_col <= width else None  # no headings to go by: the same place
            if col is None:
                questions.append({'role': role, 'why': 'missing', 'cols': []})
        else:
            cols = [index + 1 for index, text in enumerate(cells) if heads[role] and text == heads[role]]
            col = cols[0] if len(cols) == 1 else old_col if old_col in cols else None
            if col is None:
                questions.append({'role': role, 'why': 'twice' if cols else 'missing', 'cols': cols})
        if col is not None and col in moved and role not in chosen:  # two roles under one heading
            questions.append({'role': role, 'why': 'twice', 'cols': [col]})
            col = None
        if col is not None and (col > width or col in moved):
            raise reading.ReadingError('Diese Spalte gehört schon zu einer anderen Angabe.')
        fixed[role] = col
        if col is not None:
            moved[col] = rules[old_col]
    if by_heading:
        header = line  # None when no heading is found: MyAI looks for the row, the roles are asked
    else:
        header = 0
    keep = {
        **old_body,
        'columns': [],
        'checks': {**old_body['checks'], 'sums': []},
        'lines': {kind: [] for kind in reading.EXCEPTIONS},
        'cells': [],
    }
    body, _ = reading.complete(connection, meta, plan, header, fixed, keep)
    body['columns'] = [
        {**moved[rule['col']], 'col': rule['col'], 'heading': rule['heading']} if rule['col'] in moved else rule
        for rule in body['columns']
    ]
    dropped = sum(len(lines) for lines in old_body['lines'].values())
    dropped += len(old_body['checks']['sums']) + len(old_body['cells'])
    return reading.checked(body), questions, dropped


def _measure(body):
    """The layer column with the amounts, or None."""
    col = body['roles'].get(body['measure']) if body['measure'] else None
    rule = reading._rule(body, col) if col else None
    return col if rule is not None and rule['kind'] in ('number', 'money') else None


def _days(connection, body, n, facts):
    """``{day: (rows, sum)}`` of the data rows, or None without a date."""
    coverage = facts.get('coverage')
    if not coverage:
        return None
    day, measure = int(coverage['col']), _measure(body)
    total = f'sum(n{measure})' if measure else 'NULL'
    return {
        found: (rows, amount)
        for found, rows, amount in connection.execute(
            f"SELECT d{day}, count(*), {total} FROM l{int(n)} WHERE k = 'data' AND d{day} IS NOT NULL GROUP BY 1"
        )
    }


def _span(days, wanted):
    picked = sorted(day for day in days if day in wanted)
    if not picked:
        return None
    amounts = [days[day][1] for day in picked]
    return {
        'days': len(picked),
        'from': picked[0],
        'to': picked[-1],
        'rows': sum(days[day][0] for day in picked),
        'sum': None if any(amount is None for amount in amounts) else sum(amounts),
    }


def _keys(connection, body, n, compared):
    """The data rows grouped by the key, ordered by it: ``(key texts, rows, sum, content, cells)`` one at a time.
    ``content`` stands for every row of the key: the texts of the roles both files have (``compared``) and the amount
    as a number, whatever order the rows come in; a receipt is unchanged only when each of its rows is. ``cells``:
    the rows themselves (amount first), to tell what changed in a changed key."""
    roles, measure = body['roles'], _measure(body)
    group = ', '.join(f"trim(coalesce(r.t{roles[name] - 1}, ''))" for name in body['key'])
    texts = [f"trim(coalesce(r.t{roles[name] - 1}, ''))" for name in compared]
    amount = f'l.n{measure}' if measure else 'NULL'
    width = len(body['key'])
    found = connection.execute(
        f'SELECT {group}, {amount}, {", ".join(texts) or "NULL"} FROM l{int(n)} AS l JOIN rows AS r ON r.pos = l.pos '
        f"WHERE l.k = 'data' ORDER BY {group}"
    )
    for key, rows in groupby(found, key=lambda row: tuple(row[:width])):
        rows = [row[width:] for row in rows]
        amounts = [row[0] for row in rows if row[0] is not None]
        content = hashlib.sha256(repr(sorted(rows, key=repr)).encode('utf-8')).hexdigest()
        yield key, len(rows), (sum(amounts) if amounts else None), content, rows


def _merged(old, new):
    """Both ordered key lists side by side: ``(key, old or None, new or None)`` (SQLite orders texts by their UTF-8
    bytes, which is the order of their code points, as in Python)."""
    a, b = next(old, None), next(new, None)
    while a is not None or b is not None:
        if b is None or (a is not None and a[0] < b[0]):
            yield a[0], a[1:], None
            a = next(old, None)
        elif a is None or b[0] < a[0]:
            yield b[0], None, b[1:]
            b = next(new, None)
        else:
            yield a[0], a[1:], b[1:]
            a, b = next(old, None), next(new, None)


def _differing(before, after, names):
    """The roles (``names``, the amount first) whose cells differ between the rows of one key in the old and the new
    file, each column compared whatever order the rows come in."""
    columns = zip(names, zip(*before) if before else [()] * len(names), zip(*after) if after else [()] * len(names))
    return [name for name, old, new in columns if sorted(old, key=repr) != sorted(new, key=repr)]


def _side(facts):
    coverage = facts.get('coverage') or {}
    return {'rows': facts['kinds']['data'], 'sum': facts['sum'], 'from': coverage.get('from'),
            'to': coverage.get('to')}  # fmt: skip


def compare(old, new):
    """What replacing the old table by the new one would change; ``old`` and ``new`` are ``(connection, body, layer
    n, facts)`` of each table's reading.

    ``{'old', 'new'}`` (rows, sum, first and last day), ``gone``/``added`` (days only in the old or only in the new
    file: number of days, first and last, rows, sum) and, only when both readings have the same sure key, ``keys``:
    how many keys are the same, changed, added or gone, with up to ``MAX_EXAMPLES`` changed ones (``changed``: the
    roles whose cells differ, the amount's role first)."""
    (old_connection, old_body, old_n, old_facts), (new_connection, new_body, new_n, new_facts) = old, new
    for connection in (old_connection, new_connection):
        connection.execute('PRAGMA temp_store = MEMORY')  # grouping and sorting never write cell text to disk
    result = {'old': _side(old_facts), 'new': _side(new_facts), 'gone': None, 'added': None, 'keys': None}
    old_days = _days(old_connection, old_body, old_n, old_facts)
    new_days = _days(new_connection, new_body, new_n, new_facts)
    if old_days is not None and new_days is not None:
        result['gone'] = _span(old_days, set(old_days) - set(new_days))
        result['added'] = _span(new_days, set(new_days) - set(old_days))
    if not old_body['key'] or old_body['key'] != new_body['key']:
        return result
    counts = {'same': 0, 'changed': 0, 'added': 0, 'gone': 0}
    examples = []
    # Compared row by row: the roles both readings have besides the amount (day, article, time …); the amount where
    # both have one, else only how many rows.
    both = sorted((set(old_body['roles']) & set(new_body['roles'])) - {old_body['measure'], new_body['measure']})
    priced = _measure(old_body) is not None and _measure(new_body) is not None
    old_body_used = old_body if priced else {**old_body, 'measure': None}
    new_body_used = new_body if priced else {**new_body, 'measure': None}
    names = [old_body['measure'] if priced else '', *both]
    pairs = _merged(
        _keys(old_connection, old_body_used, old_n, both), _keys(new_connection, new_body_used, new_n, both)
    )
    for key, before, after in pairs:
        if after is None:
            counts['gone'] += 1
        elif before is None:
            counts['added'] += 1
        elif before[:3] == after[:3]:
            counts['same'] += 1
        else:
            counts['changed'] += 1
            if len(examples) < MAX_EXAMPLES:
                examples.append({'key': ' · '.join(key)[:MAX_KEY], 'old': before[1], 'new': after[1],
                                 'old_rows': before[0], 'new_rows': after[0],
                                 'changed': _differing(before[3], after[3], names)})  # fmt: skip
    result['keys'] = {**counts, 'examples': examples}
    return result
