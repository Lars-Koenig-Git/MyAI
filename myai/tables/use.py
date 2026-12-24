"""What a command may do with the tables of a Vorhaben: open, read, understand, keep views, download (14a to 14c).

The one place the core's own table commands (``myai.tables.befehle``) and an add-on with ``tables`` (``Values`` in
``myai.app.packages.extensions``) share: ``Tables`` is what a command sees of the tables, ``TableUse`` one table. Both
act for one person in one of their projects; a short-lived access key (``myai.tables.store.grant``) names a table, never
a path or a query of its own.
"""

from typing import NamedTuple

from myai.app.packages.format import PackageError

MAX_TABLE_CHANGES = 4
# „Daten aktualisieren“ takes up to 20 chosen views along (the command's schema), each a change of its own.
MAX_VIEW_CHANGES = 20
VIEW_TILE = 'tabelle'  # the kind of the pinboard tile of a kept view (``myai.project_board``): MyAI's own


class UseError(PackageError):
    """A refused or failed use of the tables, with the matching HTTP status; ``preparing`` names the table job a
    read waits for (14a A3, ``myai.tables.jobs``): the page follows it and asks again."""

    def __init__(self, status, message, preparing=None, art=None, kurz=None, *, transient=False):
        super().__init__(message)
        self.status = status
        self.preparing = preparing
        self.art = art  # the kind of reason in one word (``Tables.conflict``), for the log; never a value or a text
        # Only MyAI sets this (never an add-on, ``Tables.conflict`` has no way to): the refusal wrote nothing and asking
        # again can fix it (another device changed the values a moment ago, the database was busy).
        self.transient = transient
        self.kurz = kurz  # the same reason in one short sentence for the person, without page text


class Refusal(NamedTuple):
    """What a refused part of a command says: ``satz`` (for the model), ``art`` (one word for the log) and ``kurz`` (for the
    person)."""

    satz: str
    art: str
    kurz: str


def _session():
    from myai.base import database

    return database.SessionLocal()


def tabled(call, *args):
    """Run a table operation; its refusal reaches the page as what it is, not as a failed add-on. A read that waits
    for a job (``store.Preparing``) says which one."""
    from myai.tables.store import Preparing, TableError

    from myai.tables.prepare import Cancelled

    try:
        return call(*args)
    except Preparing as exc:
        raise UseError(exc.status, str(exc), exc.job.public()) from None
    except TableError as exc:
        raise UseError(exc.status, str(exc)) from None
    except Cancelled:
        raise UseError(409, 'Das Öffnen der Tabelle wurde abgebrochen.') from None


def of_view(change):
    from myai.tables import views

    return isinstance(change, (views.Keep, views.Change, views.Back, views.Pin, views.Drop))


def view_body(parts, source, lesart):
    if type(parts) is not dict or set(parts) != {'auswahl', 'rechnung', 'darstellung', 'titel'}:
        raise UseError(400, 'Diese Ansicht lässt sich so nicht behalten.')
    title = parts['titel'].strip() if type(parts['titel']) is str else parts['titel']
    return {'v': 1, 'quelle': source, 'lesart': lesart, 'auswahl': parts['auswahl'], 'rechnung': parts['rechnung'],
            'darstellung': parts['darstellung'], 'titel': title, 'vorher': ''}  # fmt: skip


def view_undo(table_changes):
    """What „Rückgängig“ in the chat's log needs for a kept or changed view: ``{'id', 'before', 'after'}`` (``before``
    None: the view was new); None without a view change, False with more than one (no undo then)."""
    from myai.tables import views

    found = [change for change in table_changes if isinstance(change, (views.Keep, views.Change))]
    if not found:
        return None
    if len(found) > 1 or any(not isinstance(change, (views.Keep, views.Change)) for change in table_changes):
        return False
    change = found[0]
    if isinstance(change, views.Keep):
        if change.repinned:  # the removed tile is back: „Rückgängig“ takes only the tile off again
            return {'id': change.id, 'before': change.repinned, 'after': change.repinned}
        return {'id': change.id, 'before': None, 'after': change.revision} if change.fresh else None
    return {'id': change.id, 'before': change.expected, 'after': change.revision}


class Tables:
    """What a command sees of the tables of one project of one person (``tables`` is ``(owner, project)``, None when
    the command has no right to tables), and what it may do with them: ``right`` is 'read', 'views' or 'change'."""

    def __init__(self, tables=None, right='read', views=None, still=None, chat=False):
        self._tables = tables
        self._still = still  # () -> the sentence why the command may not go on, or None (``export``)
        self._right = right
        # 14c: (the kind of a view's tile, project -> the kinds of tiles there) for keeping views.
        self._views = views or (None, None)
        self.chat = chat  # True when the project chat runs the command, False for a click
        self._read = []  # the tables this command read: checked again before its answer leaves
        self._carried = {}  # access key -> (following, carried_from) of a table replaced in this command (14c)
        self.table_changes = []  # readings to store (``store._Write``), written with the other changes

    @property
    def rechnen(self):
        """The fixed ways to calculate (``myai.tables.rechnen``, 14c): pure functions on exact fractions, a result is
        a value or a reason, rounded only in its wording. The same rules for every add-on and every device."""
        from myai.tables import rechnen

        return rechnen

    def tables(self):
        """The tables the person opened in this Vorhaben, newest first, each with a short-lived access key."""
        from myai.tables import store

        if self._tables is None:
            raise UseError(403, 'Dieses Paket darf keine Tabellen lesen.')
        return store.listing(*self._tables)

    def tables_elsewhere(self):
        """The table files of this Vorhaben whose bytes are not on this device, with their state in words."""
        from myai.tables import store

        if self._tables is None:
            raise UseError(403, 'Dieses Paket darf keine Tabellen lesen.')
        return store.elsewhere(self._tables[0], self._tables[1])

    def file_state(self, upload):
        """How a table file of this Vorhaben is on this device, as „Dateien“ says it (``{'state', 'note'}``, or
        None): a page asks after the file could not open (e.g. it went missing in the MyAI-Ordner)."""
        from myai.tables import store

        if self._tables is None:
            raise UseError(403, 'Dieses Paket darf keine Tabellen lesen.')
        return store.file_state(self._tables[0], self._tables[1], upload)

    def find_file(self, upload):
        """Ablage C, „Datei zuordnen“: where in the MyAI-Ordner a large file of this Vorhaben that is missing here
        lies now with exactly its content (a path from the folder), or None. Changes nothing."""
        from myai.tables import store

        if self._tables is None:
            raise UseError(403, 'Dieses Paket darf keine Tabellen lesen.')
        return tabled(store.found_file, self._tables[0], self._tables[1], upload)

    def assign_file(self, upload, path):
        """„Übernehmen“ after ``find_file``: the file found at ``path`` is this Vorhaben's file ``upload`` again
        (``{'upload', 'name'}``). Only with ``'tables': 'change'``."""
        from myai.tables import store

        if self._tables is None or self._right != 'change':
            raise UseError(403, 'Dieser Befehl darf nur lesen.')
        return tabled(store.assign_file, self._tables[0], self._tables[1], upload, path)

    def bild_da(self, upload):
        """16b: whether ``upload`` is a picture among this Vorhaben's own files (not another Vorhaben's, not an upload of
        the person's elsewhere): a command takes a picture's id only after this says yes. Only with ``'tables'``."""
        from myai.base.database import Project, ProjectSource
        from myai.project_sources import is_picture

        if self._tables is None:
            raise UseError(403, 'Dieser Befehl darf die Dateien des Vorhabens nicht lesen.')
        owner, project_id = self._tables
        if type(upload) is not str or not upload:
            return False
        with _session() as db:
            if db.query(Project.id).filter_by(id=project_id, owner=owner).first() is None:
                return False
            row = db.query(ProjectSource).filter_by(project_id=project_id, kind='file', reference=upload).first()
            return row is not None and is_picture(row)

    def table(self, access):
        """One of these tables by its access key (``TableUse``); refused for any other person or Vorhaben."""
        from myai.tables import store

        if self._tables is None:
            raise UseError(403, 'Dieses Paket darf keine Tabellen lesen.')
        found = tabled(store.table, *self._tables, access, store.QUICK_SECONDS)
        if access in self._carried:  # replaced in this command: read through the reading carried over
            found.following, found.carried_from = self._carried[access]
        self._read.append(found)
        return TableUse(found, self if self._right == 'change' else None, self if self._may_keep() else None)

    # ------------------------------------------------------------ 14c: views of tables (myai.tables.views)

    def _may_keep(self):
        return self._tables is not None and self._right in ('views', 'change')

    def _view_change(self, change):
        if not self._may_keep():
            raise UseError(403, 'Dieser Befehl darf keine Ansichten behalten.')
        if sum(of_view(item) for item in self.table_changes) >= MAX_VIEW_CHANGES:
            raise ValueError('too many changes')
        self.table_changes.append(change)

    def _view_read(self, work):
        from myai.tables import views

        if self._tables is None:
            raise UseError(403, 'Dieses Paket darf keine Tabellen lesen.')
        owner, project_id = self._tables
        with _session() as db:
            return tabled(work, views, db, owner, project_id)

    def views(self, results=False):
        """The views kept in this Vorhaben, changed last first: ``[{'id', 'tile', 'current', 'at', 'titel',
        'quelle', 'pinned', 'vorher'}]`` (``tile`` the eight digits of its pinboard tile, ``pinned`` whether it is on the
        board); with ``results`` also the ``result`` of the version shown (None while none came) and ``result_at``."""
        found = self._view_read(
            lambda views, db, owner, project_id: views.listing(db, owner, project_id, results=results)
        )
        return [{**item, 'tile': item['tile'].rpartition('~')[2]} for item in found]

    def view(self, identity, revision=None):
        """One view in the version shown, or a stored former ``revision`` (only to read); with its result."""
        found = self._view_read(lambda views, db, owner, project_id: views.shown(db, owner, project_id, identity,
                                                                                 revision))  # fmt: skip
        return {**found, 'tile': found['tile'].rpartition('~')[2]}

    def change_view(self, identity, expected, parts, result, table=None):
        """„Änderung behalten“: a new version of the view (``parts`` as for ``keep_view``) while it still shows
        ``expected``; with ``table`` (a ``TableUse`` of the table worked out with) MyAI names that table and its
        reading, without, the version keeps the former one's. Returns the new version's id."""
        from myai.tables import views

        before = self.view(identity, expected)['body']
        if table is not None:
            source, lesart = tabled(table._table.view_source)
        else:
            source, lesart = before['quelle'], before['lesart']
        body = view_body(parts, source, lesart)
        try:
            change = views.Change(self._tables[0], self._tables[1], identity, expected, body, result)
        except ValueError:
            raise UseError(400, 'Diese Ansicht lässt sich so nicht behalten.') from None
        self._view_change(change)
        return change.revision

    def carry_view(self, table, identity, old=None):
        """„Daten aktualisieren“ (14c): the parts of a view of the replaced table with its columns found again in the
        new one (``views.carry_parts``), for a new version through ``change_view(..., table=table)``; ``{'current',
        'parts', 'of'}`` with ``parts`` None when a column of the view is not found again or the view is not of the
        old table (``of``: 'old', 'new' when it follows the new one already, 'other').

        Later (Paket 15, „Auf die neuen Daten bringen“): ``table`` replaced ``old`` (a ``TableUse``) earlier, both
        read with ``reading(plan)`` in this command; the view's columns are found through the reading it was worked
        out with: the stored one it names, or the proposal while ``old`` still follows it. Is that reading gone,
        ``parts`` is None too (the person keeps the view anew)."""
        from myai.tables import views

        carried = table._table.carried_from
        if carried is None and old is not None:
            carried = tabled(table._table.carried_later, old._table, self.view(identity)['body']['lesart'])
        if carried is None:
            raise UseError(409, 'Erst die Daten aktualisieren.')
        revision, sheet, old_reading = carried
        shown = self.view(identity)
        source = shown['body']['quelle']['revision'], shown['body']['quelle']['sheet']
        row = table._table._row
        of = 'old' if source == (revision, sheet) else 'new' if source == (row.revision, row.sheet_key) else 'other'
        new_reading = table._table.following[1] if table._table.following else table._table.held_body()
        parts = views.carry_parts(shown['body'], old_reading, new_reading) if of == 'old' and old_reading else None
        return {'current': shown['current'], 'parts': parts, 'of': of}

    def pin_view(self, identity, on, old_place=False):
        """„Auf die Pinnwand“ / „Von der Pinnwand nehmen“ for a view kept already: only its tile on the board; with
        ``old_place`` the tile goes back to where it stood."""
        from myai.tables import views

        if self._tables is None:
            raise UseError(403, 'Dieses Paket darf keine Tabellen lesen.')
        self._view_change(
            views.Pin(self._tables[0], self._tables[1], identity, bool(on), self._views[1], bool(old_place))
        )

    def drop_view(self, identity, expected):
        """„Löschen“: the view goes on every device, while it still shows ``expected`` (409 otherwise)."""
        from myai.tables import views

        if self._tables is None:
            raise UseError(403, 'Dieses Paket darf keine Tabellen lesen.')
        self._view_change(views.Drop(self._tables[0], self._tables[1], identity, expected, self._views[1]))

    def view_back(self, identity, expected, to=None):
        """„Rückgängig“: the view shows its version ``to`` again while it still shows ``expected``; ``to`` None
        takes the view back with its tile."""
        from myai.tables import views

        if self._tables is None:
            raise UseError(403, 'Dieses Paket darf keine Tabellen lesen.')
        self._view_change(views.Back(self._tables[0], self._tables[1], identity, expected, to, self._views[1]))

    def keep_view(self, table, parts, result, auftrag, pin=True):
        from myai.tables import views

        if type(auftrag) is not str or not 8 <= len(auftrag) <= 64:
            raise ValueError('auftrag')
        source, lesart = tabled(table._table.view_source)
        body = view_body({**parts}, source, lesart)
        kind, known = self._views
        try:
            change = views.Keep(self._tables[0], self._tables[1], body, result, auftrag, kind, known, bool(pin))
        except ValueError:
            raise UseError(400, 'Diese Ansicht lässt sich so nicht behalten.') from None
        self._view_change(change)
        return {'id': change.id, 'tile': change.tile.rpartition('~')[2] if change.tile else '',
                'revision': change.revision}  # fmt: skip

    def export(self, tabelle, format, umfang, *, auswahl=None, ergebnis=None, angaben=(), titel='', view=None):
        """Herunterladen (14c, ``myai.tables.export``): write ``tabelle`` (a ``TableUse`` this command read, after
        ``reading``) as a file in a job: ``format`` 'csv' or 'xlsx', ``umfang`` 'ergebnis' (the finished
        ``ergebnis``: ``{'spalten', 'zeilen'}``) or 'buchungen' (the rows of ``auswahl``). ``angaben``: lines
        ``[label, text]`` for the sheet „Angaben“; ``titel`` names the file. ``view``: ``(id, revision)`` of the kept
        view the answer is (its parts as ``view`` gives them); it has to be of this table, „Angaben“ names it. Returns
        the job as the page follows it (``import_status``); the job ends when the permission does, the file comes
        over its own route."""
        from myai.tables import export

        if self._tables is None:
            raise UseError(403, 'Dieses Paket darf keine Tabellen lesen.')
        if not isinstance(tabelle, TableUse) or not any(found is tabelle._table for found in self._read):
            raise ValueError('tabelle')
        if view is not None:
            angaben = [*angaben, *self._view_facts(tabelle, *view)]
        owner, project_id = self._tables
        job = tabled(lambda: export.start(
            tabelle._table, owner, project_id, format, umfang, auswahl=auswahl, ergebnis=ergebnis,
            angaben=angaben, titel=titel, stop=self._still,
        ))  # fmt: skip
        return job.public()

    def _view_facts(self, tabelle, identity, revision):
        shown = self.view(identity, revision)
        body = shown['body']
        source, lesart = tabled(tabelle._table.view_source)
        if (body['quelle']['revision'], body['quelle']['sheet']) != (source['revision'], source['sheet']):
            raise UseError(409, 'Diese Ansicht gehört zu einer anderen Tabelle.')
        facts = [('Ansicht', body['titel']), ('Fassung der Ansicht', shown['revision'])]
        if body['lesart'] != lesart:
            facts.append(('Hinweis', 'Die Spalten werden inzwischen anders gelesen als beim Behalten der Ansicht.'))
        return facts

    def tables_still_readable(self):
        """Before an answer with table contents leaves: every table read is still allowed and in the Vorhaben."""
        for found in self._read:
            tabled(found.check)

    def conflict(self, message=None, art=None, kurz=None):
        """Refuse cleanly (409) when stored data changed since the person clicked. ``art``: the kind of reason in one word
        (``stufe-bezug``), which the log of a refused chat command names instead of any value; ``kurz``: the reason in one
        short sentence for the person (the chat shows it instead of the message, which may carry text of a page)."""
        raise UseError(
            409, message or 'Seitdem geändert; MyAI überschreibt das nicht. Bitte selbst anpassen.', art=art, kurz=kurz
        )

    def versuchen(self, tun):
        """Runs ``tun()`` and gives ``(result, None)``, or ``(None, Refusal)`` when it refused with ``conflict``: for a
        command that does many things at once and keeps what worked (``feld-setzen`` with ``felder``)."""
        try:
            return tun(), None
        except UseError as exc:
            return None, Refusal(str(exc), exc.art or '', exc.kurz or str(exc))


class TableUse:
    """What an add-on may do with one table (``myai.tables.store.Table``): read its description, how MyAI reads it
    (``reading(plan)`` first) and its rows through that reading; with ``'tables': 'change'`` also keep the person's
    own reading or go back to an earlier one; with ``'views'`` or ``'change'`` keep a view of it (14c)."""

    def __init__(self, table, changes=None, keeper=None):
        self._table = table
        self._changes = changes  # the command's ``Values`` when it may change readings
        self._keeper = keeper  # the command's ``Values`` when it may keep views
        self.access = table.access

    def keep_view(self, parts, result, auftrag, pin=True):
        """„Auf die Pinnwand“: a view of this table (``parts``: ``{'auswahl', 'rechnung', 'darstellung', 'titel'}``)
        with its first result, its tile on the pinboard (with ``pin`` False not: the view is only under „Alle
        Ansichten“); ``auftrag`` (8 to 64 characters, new per click) makes a double click keep one view. Returns
        ``{'id', 'tile', 'revision'}``; stored with the command's other changes."""
        if self._keeper is None:
            raise UseError(403, 'Dieser Befehl darf keine Ansichten behalten.')
        return self._keeper.keep_view(self, parts, result, auftrag, pin)

    def describe(self):
        return tabled(self._table.describe)

    def count(self):
        return tabled(self._table.count)

    def reading(self, plan):
        return tabled(self._table.reading, plan)

    def rows(self, start, stop, chars=None):
        return tabled(self._table.rows, start, stop, chars)

    def rows_of(self, kinds, start=1, limit=100, chars=None):
        return tabled(self._table.rows_of, kinds, start, limit, chars)

    def window(self, auswahl, ordnung, anker=None, richtung='vor', bei=None, ende=False, limit=200, chars=None):
        """Rows of a selection in an order, in windows from an anchor (``myai.tables.query.window``)."""
        return tabled(self._table.window, auswahl, ordnung, anker, richtung, bei, ende, limit, chars)

    def overview(self, auswahl):
        """Counts, sums and coverage of a selection (``myai.tables.query.overview``)."""
        return tabled(self._table.overview, auswahl)

    def groups(self, auswahl, nach='schluessel'):
        """The groups of a selection with key, count, sum, receipts and days (``myai.tables.query.groups``)."""
        return tabled(self._table.groups, auswahl, nach)

    def summary(self, col):
        """The summary of one column over all bookings (``myai.tables.summary.column``)."""
        return tabled(self._table.summary, col)

    def cell(self, pos, column):
        return tabled(self._table.cell, pos, column)

    def versions(self):
        return tabled(self._table.versions)

    def changed(self, plan, wanted):
        """A new reading with one typed change (``myai.tables.reading.change``); nothing is stored yet."""
        return tabled(self._table.changed, plan, wanted)

    def preview(self, body):
        """What a reading would make of this table (``{'id', 'body', 'facts', 'names'}``), nothing stored."""
        return tabled(self._table.preview, body)

    def _change(self, name, *args):
        if self._changes is None:
            raise UseError(403, 'Dieser Befehl darf nur lesen.')
        if sum(not of_view(item) for item in self._changes.table_changes) >= MAX_TABLE_CHANGES:
            raise ValueError('too many changes')
        change = tabled(getattr(self._table, name), *args)
        self._changes.table_changes.append(change)
        return list(change.dropped)

    def keep(self, body, expected):
        """Follow ``body`` from now on; ``expected`` is the reading id the person saw (409 when another is followed
        by now). Stored with the command's other changes. Returns the names of tables without a file whose readings
        go to make room (``store.write``), for the person to be told."""
        return self._change('keeping', body, expected)

    def point(self, identity, expected):
        """Follow the stored reading ``identity`` ('' for MyAI's proposal) from now on; returns like ``keep``."""
        return self._change('pointing', identity, expected)

    def updating(self, old, plan, chosen=None):
        """„Daten aktualisieren“: what replacing the table ``old`` (a ``TableUse``) by this one would show, nothing
        kept (``myai.tables.store.Table.updating``)."""
        return tabled(self._table.updating, old._table, plan, chosen)

    def same_build(self, olds, plan):
        """Gleicher Aufbau: the index of the first of the tables ``olds`` (``TableUse``) whose reading this table's
        headings fit (``myai.tables.carry.same_build``), or None. Reads nothing but the first rows."""
        return self._table.same_build([old._table for old in olds], plan)

    def replace(self, old, plan, chosen, expected, identity):
        """„Übernehmen“: this table replaces ``old`` in the project with the reading carried over; ``expected`` and
        ``identity`` are the old and new reading ids the page showed. Returns like ``keep``. For the rest of the
        command this table is read through the reading carried over (also as ``data.table`` of its key)."""
        dropped = self._change('replacing', old._table, plan, chosen, expected, identity)
        self._changes._carried[self.access] = self._table.following, self._table.carried_from
        return dropped

    def carry_view(self, identity, old=None):
        """After ``replace``: a view of the old table with its columns in this one (``Values.carry_view``); with
        ``old`` (the table this one replaced earlier) the view's columns are found through its own reading."""
        if self._keeper is None:
            raise UseError(403, 'Dieser Befehl darf keine Ansichten behalten.')
        return self._keeper.carry_view(self, identity, old)

    def can_carry(self, old, lesart):
        """Whether a view of ``old`` worked out with ``lesart`` can be carried over to this table (see
        ``carry_view``); decided from what is stored, nothing is read or worked out."""
        return tabled(self._table.can_carry, old._table, lesart)

    def discard(self, old):
        """„Abbrechen“ or „Rückgängig“: a replacement of ``old`` by this table is taken back and this new file leaves
        the project. Returns like ``keep``."""
        return self._change('discarding', old._table)

    def from_folder(self):
        """Ablage C: the file of this table in the MyAI-Ordner was changed outside MyAI; its content becomes a new
        file of the Vorhaben for „Daten aktualisieren“ (``{'upload', 'name'}``). Only with ``'tables': 'change'``."""
        if self._changes is None:
            raise UseError(403, 'Dieser Befehl darf nur lesen.')
        return tabled(self._table.from_folder)
