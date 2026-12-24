"""What an installed add-on may do: start its signed code from memory and run its commands.

The code is official, covered by the package signature and runs with MyAI's rights. This is not a sandbox: only
its failures are contained, and an endless loop is not stopped. The loader keeps modules apart. MyAI checks the
registered area, tile kinds and named commands on JSON values against the contract.

Values are kept per person, package, project and key in the database (``data``) and outlive updates, removal and
restarts. Commands can use only values matching their declared data version.

A read permission belongs to one person and installed version, survives restarts and ends with every
update, removal, deleted or renamed account. It stays on this device. Every command and every result checks it
again; a command whose permission ended while it ran, or whose values another device changed meanwhile, keeps
nothing.

An add-on may bring files for the MyAI page below ``web/`` (``web_file``): served from the verified
bytes, to signed-in people, for the installed version only.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import timezone
import json
import logging
from hmac import compare_digest
from secrets import token_hex
from threading import Lock, RLock
from time import monotonic
from urllib.parse import quote
from uuid import uuid4

from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError, SQLAlchemyError, UnboundExecutionError

from myai.tables.befehle import deutung
from myai.tables.use import VIEW_TILE, Tables, UseError, tabled as _tabled, view_undo as _view_undo

from . import contract, data, schema, sources
from .code import ENTRY
from .format import PackageError

UNDO_SECONDS = 600  # how long deleted data can still be brought back
MAX_WRITES = 100  # values one command may change
MAX_PROJECT_CHANGES = 10  # Vorhaben one command may add or rename
logger = logging.getLogger(__name__)


ExtensionError = UseError  # one error for the tables of a command and for an add-on's own work


def _code_files(files):
    return {path: source for path, source in files.items() if path == ENTRY or path.startswith('python/')}


class Values(Tables):
    """What a command sees of the person's values in the open project.

    Read at the start of the command; ``set`` changes are kept only when the whole command succeeded. A value is
    any JSON (at most 4 KB); keys are short lower-case names (``data.KEY_RE``).

    ``set(key, None)`` empties a value: ``get`` then gives the default and ``keys`` leaves it out. It is kept as an
    empty value with its time and not deleted, because the device sync (``data_sync``) joins values key by key and
    deletes nothing that is missing on one side: only a stamped empty value reaches the other devices and wins there.
    An emptied key still counts towards ``data.MAX_KEYS``.
    """

    def __init__(self, values, projects=None, times=None, tables=None, right='read', views=None, still=None,
                 chat=False, pages=None, fetch=False, access=None):  # fmt: skip
        super().__init__(tables, right, views, still, chat)
        self._access = (
            access  # service -> 'verbunden' or 'fehlt' for the services the add-on's ``sources`` name, or None
        )
        self.fetch = fetch  # True only inside MyAI's own run (a command with a ticket, ``myai.package_runs``)
        self._pages = (
            pages  # url -> {text, abgerufen, url} of a page this chat's answer has read, or None (``seite_pruefen``)
        )
        self._values = {key: data.encode(value) for key, value in values.items()}
        self.changed = {}
        self._times = dict(times or {})
        # Contract 2: the person's Vorhaben in the add-on's own area as read at the start, {id: name}, and the
        # changes to them, kept like the values only when the whole command succeeded.
        self._projects = dict(projects or {})
        self.project_changes = []

    def zugang(self, service):
        """``'verbunden'`` or ``'fehlt'``: whether the person has saved an access for a data service that this add-on's
        ``sources`` name with a key (``myai.data_services``). Never the key itself; any other name is a ``ValueError``."""
        return 'fehlt' if self._access is None else self._access(service)

    def seite_pruefen(self, url, stelle, bezug, wert):
        """Whether ``wert`` of ``bezug`` stands in the quote ``stelle`` on the page ``url`` that this chat's answer has read
        (``myai.quote_check``), always with ``stufe`` and ``satz`` where it fails:

        * ``{'ok': True, 'abruf': 'Jahr-Monat-Tag', 'url': where the page was reached}``: every stage held,
        * ``{'ok': False, 'weich': True, 'stufe', 'satz', 'abruf', 'url'}``: the quote stands on the page, only value,
          subject or number cannot be confirmed in it: keep the value, never call it checked,
        * ``{'ok': False, 'stufe', 'satz', 'kurz', 'ausschnitt'}``: nothing to keep; ``ausschnitt`` is the place of the page
          that fits value or subject (at most 200 characters, '' if there is none),
        * ``stufe`` ``seite`` when the page was not read in this answer (a click never reads one).

        MyAI checks the page text itself; a value is never checked because the model says so."""
        from myai import quote_check

        page = self._pages(url) if self.chat and self._pages else None
        if page is None:
            return {
                'ok': False,
                'stufe': 'seite',
                'satz': 'Diese Seite hast du in dieser Antwort nicht gelesen. Lies sie zuerst.',
                'kurz': quote_check.KURZ['seite'],
                'ausschnitt': '',
            }
        found = quote_check.check(page['text'], stelle, bezug, wert, url=[url, page.get('url') or ''])
        reached = {'abruf': str(page['abgerufen'])[:10], 'url': page.get('url') or url}
        if found:
            return {'ok': True, **reached}
        gesagt = {'stufe': found.stage, 'satz': found.sentence, 'kurz': quote_check.KURZ[found.stage]}
        if found.weich:
            return {'ok': False, 'weich': True, **gesagt, **reached}
        return {'ok': False, **gesagt, 'ausschnitt': found.ausschnitt}

    def get(self, key, default=None):
        text = self._values.get(key)
        return default if text is None or text == 'null' else json.loads(text)

    def keys(self):
        return sorted(key for key, text in self._values.items() if text != 'null')

    def changed_at(self, *keys):
        """When the values ``keys`` (all, without any) last changed, as ``2026-12-13T14:05:00Z``, or None.

        A value this command sets counts as changed now. The page part shows it as „Stand: …“ (13c).
        """
        wanted = set(keys) if keys else set(self._times) | set(self.changed)
        if wanted & set(self.changed):
            return data.utcnow_naive().strftime('%Y-%m-%dT%H:%M:%SZ')
        found = [self._times[key] for key in wanted if key in self._times]
        if not found:
            return None
        return max(found).replace(tzinfo=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    def set(self, key, value):
        if type(key) is not str or not data.KEY_RE.fullmatch(key):
            raise ValueError('key')
        text = data.encode(value)
        if key not in self._values and len(self._values) >= data.MAX_KEYS:
            raise ValueError('too many keys')
        if key not in self.changed and len(self.changed) >= MAX_WRITES:
            raise ValueError('too many changes')
        self._values[key] = text
        self.changed[key] = json.loads(text)

    def projects(self):
        """The person's Vorhaben in this add-on's area, ``[{'id', 'name'}]`` by name; never any other project."""
        return [
            {'id': key, 'name': name}
            for key, name in sorted(self._projects.items(), key=lambda item: (item[1], item[0]))
        ]

    def _project_change(self):
        if len(self.project_changes) >= MAX_PROJECT_CHANGES:
            raise ValueError('too many changes')

    def add_project(self, name):
        """A new Vorhaben of this name in the add-on's area; returns ``{'id', 'name'}``."""
        from myai.project_items import clean_name

        self._project_change()
        name = clean_name(name)
        if name in self._projects.values():
            raise ValueError('name')
        key = str(uuid4())
        self._projects[key] = name
        self.project_changes.append(('add', key, name))
        return {'id': key, 'name': name}

    def rename_project(self, project_id, name):
        """Rename one of the add-on's own Vorhaben (with its chats)."""
        from myai.project_items import clean_name

        self._project_change()
        if project_id not in self._projects:
            raise ValueError('project')
        name = clean_name(name)
        # By id: on writing, MyAI checks again that it is still this add-on's own Vorhaben of this person.
        self.project_changes.append(('rename', project_id, name))
        self._projects[project_id] = name


def _view_kinds(package_id, registration):
    """(the kind of a kept view's tile, project -> the kinds of tiles there) for ``myai.tables.views``: the view tile is
    MyAI's own (``tabelle``); the add-on's other tiles are known on the board of its own Vorhaben."""
    listing = {
        'id': package_id,
        'contract': 2,
        'tiles': [
            {'id': key, 'name': name, 'default': key in registration.default_tiles,
             'multiple': key in registration.multiple_tiles}
            for key, name in registration.tiles
        ],
    }  # fmt: skip

    def known(project):
        from myai import project_board

        return project_board.kinds(project, [listing])

    return VIEW_TILE, known


def _session():
    from myai.base import database

    return database.SessionLocal()


def _clear_protocol(owner, package_id=None):
    """Strip stored package undo copies from the action log once package data or the account is gone."""
    from myai import action_log
    from myai.base.database import PendingExternalAction

    try:
        with action_log.SessionLocal() as db:
            if not inspect(db.get_bind()).has_table(PendingExternalAction.__tablename__):
                return
    except UnboundExecutionError:
        return
    action_log.expire(owner, domains=(action_log.PACKAGE,), everything=True, package_id=package_id)


def _works_in(owner, project_id, package_id):
    """An add-on works only in its own Vorhaben."""
    from myai.project_items import project_for

    with _session() as db:
        return project_for(db, owner, project_id, package_id)


def _area_project(row):
    return {'id': row.id, 'name': row.name}


_NAME_TAKEN = 'Diesen Namen gibt es schon. Wähle bitte einen anderen.'


def _project_refused(exc):
    if exc.status == 409:
        # Never which kind of project holds the name: an add-on learns nothing about the person's other projects.
        return ExtensionError(409, _NAME_TAKEN)
    return ExtensionError(exc.status, str(exc).replace('Projekt', 'Vorhaben'))


def _person(owner):
    if not owner:
        raise ExtensionError(401, 'Anmeldung erforderlich')


def _outdated():
    return ExtensionError(409, 'Diese Erweiterung wurde geändert. Bitte öffne die Ansicht neu.')


def _erased():
    return ExtensionError(409, 'Deine gespeicherten Daten wurden gerade gelöscht. Bitte versuche es noch einmal.')


def _synced():
    return ExtensionError(
        409,
        'Deine Daten wurden gerade von einem anderen Gerät aktualisiert. Bitte versuche es noch einmal.',
        art='abgleich',
        transient=True,
    )


def _web_address(package, path):
    return f'/api/myai/extensions/{package.id}/web/{package.version}/{quote(path[len(contract.WEB) :], safe="/")}'


def _listing(package, registration, granted):
    """What the MyAI page and the chat learn of an add-on."""
    return {
        'id': package.id,
        'name': package.name,
        'version': package.version,
        'contract': 2,
        'area': {'name': registration.area, 'icon': _web_address(package, registration.icon)},
        'tiles': [
            {
                'id': key,
                'name': name,
                **({'default': True} if key in registration.default_tiles else {}),
                **({'multiple': True} if key in registration.multiple_tiles else {}),
                **({'tool': registration.tools[key]} if key in registration.tools else {}),
            }
            for key, name in registration.tiles
        ],
        'commands': [
            {
                'id': command.id,
                'name': command.name,
                'description': command.description,
                'input': command.input,
                'output': command.output,
                **({} if command.chat else {'chat': False}),
            }
            for command in registration.commands.values()
        ],
        'connections': list(registration.connections),
        **({'sources': sources.listing(registration.sources)} if registration.sources else {}),
        **({'tables': True} if registration.tables else {}),
        'web': None if registration.web is None else _web_address(package, registration.web),
        'granted': granted,
    }


@dataclass(frozen=True)
class _Grant:
    """One permission; a new token after every revocation, so earlier commands cannot use it."""

    version: int
    token: str


@dataclass(frozen=True)
class CheckTicket:
    """What a step of a run started with (``Extensions.check_ticket``): the version,
    the permission and the state of the package and its data. A command run with it, and ``check_still``, refuse once
    any of it changed."""

    version: int
    grant: _Grant
    stamp: tuple
    command: str
    key: str
    kind: str


class Extensions:
    """The one Python way for chat and HTTP. ``owner`` is the person the caller has already authenticated.

    Calls read the package from disk and may run its code; call from a worker thread in async code.
    """

    def __init__(self, store):
        self.store = store
        # Guards the dictionaries below and every permission check together with the write it allows;
        # never held while package code runs or while waiting for it (Code.close does not wait).
        self._lock = Lock()
        # The offers change with the list and with installations, so both start on first use.
        self._loading = defaultdict(Lock)
        self._changes = defaultdict(int)
        self._registered = {}
        self._ready = False  # every installed add-on's reading plan is with MyAI (``prepare``)
        self._running = {}  # (owner, package, project): one command at a time
        self._erased = {}  # (owner, package): how often the stored data was deleted or brought back
        self._undo = {}  # (owner, package): (token, deleted rows, expiry) of the last deletion

    def register(self, package, changes=None):
        """Start the add-on once per store and version; later calls share the outcome.

        ``changes`` is the change count from before the package was read from disk. Code of a package that was
        updated or removed since never runs, and an outcome reached while that happened is dropped.
        """
        key = package.id, package.version
        source = _code_files(package.files)
        with self._lock:
            loading = self._loading[package.id]
        with loading:
            with self._lock:
                if changes is None:
                    changes = self._changes[package.id]
                if self._changes[package.id] != changes:
                    raise _outdated()
                cached = self._registered.get(key)
            if cached is None or cached[0] != source:
                if cached is not None and cached[1] is not None:
                    cached[1].code.close()
                loaded = contract.load(package.id, package.files, art=package.art)
                with self._lock:
                    if self._changes[package.id] != changes:
                        if loaded is not None:
                            loaded.code.close()
                        raise _outdated()
                    if loaded is not None and loaded.service:
                        from myai import data_services

                        svc = loaded.service
                        if svc['id'] != package.id:
                            loaded.code.close()
                            self._registered[key] = (source, None)
                            raise ExtensionError(502, 'Die Erweiterung lässt sich nicht starten.')
                        try:
                            data_services.register(
                                data_services.Service(
                                    id=svc['id'],
                                    name=svc['name'],
                                    check=svc['check'],
                                    fields=svc['fields'],
                                    limit=svc['limit'],
                                    description=svc['description'],
                                    base_url=svc['base_url'],
                                    package_id=package.id,
                                    adapter=svc['adapter'],
                                )
                            )
                        except ValueError:
                            loaded.code.close()
                            self._registered[key] = (source, None)
                            raise ExtensionError(502, 'Die Erweiterung lässt sich nicht starten.') from None
                    cached = source, loaded
                    self._registered[key] = cached
                    if loaded is not None and loaded.reading:
                        deutung.ergaenzen(package.id, loaded.reading)
        if cached[1] is None:
            raise ExtensionError(502, 'Die Erweiterung lässt sich nicht starten.')
        return cached[1]

    def prepare(self):
        """Before tables are read: what the installed add-ons add to the core reading plan is known (once per change)."""
        with self._lock:
            if self._ready:
                return
        # Service packages register first so extensions referencing them in ``sources`` validate cleanly.
        ordered = sorted(self.store.offers.values(), key=lambda offer: 0 if offer.art == 'dienst' else 1)
        for offer in ordered:
            try:
                self._current(offer.id)
            except ExtensionError:
                continue  # not installed or not usable: it adds nothing
        with self._lock:
            self._ready = True

    def invalidate(self, package_id, keep=()):
        """Before and after an update or removal: all permissions and running commands are void.

        The stored data stays. Raises when the permissions cannot be removed.
        """
        with self._lock:
            self._changes[package_id] += 1
            self._ready = False
            for key in [k for k in self._registered if k[0] == package_id and k[1] not in keep]:
                _, registration = self._registered.pop(key)
                if registration is not None:
                    registration.code.close()
            # What the add-on adds to the reading plan stays with the version that is still registered.
            valid = [
                value[1] for key, value in self._registered.items() if key[0] == package_id and value[1] is not None
            ]
            if valid and valid[-1].reading:
                deutung.ergaenzen(package_id, valid[-1].reading)
            else:
                deutung.entfernen(package_id)
            from myai import data_services

            if valid and valid[-1].service:
                svc = valid[-1].service
                data_services.register(
                    data_services.Service(
                        id=svc['id'],
                        name=svc['name'],
                        check=svc['check'],
                        fields=svc['fields'],
                        limit=svc['limit'],
                        description=svc['description'],
                        base_url=svc['base_url'],
                        package_id=package_id,
                        adapter=svc['adapter'],
                    )
                )
            else:
                for sid in [s.id for s in list(data_services.SERVICES.values()) if s.package_id == package_id]:
                    data_services.unregister(sid, package_id=package_id)
            try:
                with _session() as db, db.begin():
                    data.withdraw(db, package_id=package_id)
            except UnboundExecutionError:
                pass  # No database is open, so no permission was ever stored.

    def tidy_tables(self):
        """After removing an add-on: tables whose files left their Vorhaben go (the others belong to the Vorhaben)."""
        from myai.tables import store as tables

        try:
            tables.forget_unreachable()
        except UnboundExecutionError:
            pass  # No database is open, so no table was ever opened.
        except Exception:
            logger.warning('Tables of removed files stay until the next start.', exc_info=True)

    def forget_owner(self, owner):
        """A deleted account: its permissions and data go with it; its table access keys end."""
        from myai.tables import store as tables

        tables.withdraw(owner=owner)
        with self._lock, _session() as db, db.begin():
            data.forget_owner(db, owner)
            for key in [key for key in self._undo if key[0] == owner]:
                del self._undo[key]
            for key in [key for key in self._erased if key[0] == owner]:
                self._erased[key] += 1
        _clear_protocol(owner)

    def erased_count(self, owner, package_id):
        """How often stored values of this person and add-on were deleted or brought back."""
        with self._lock:
            return self._erased.get((owner, package_id), 0)

    def forget_grants(self, owner, new_owner=None):
        """A renamed account: the freed name carries no permission; the data and an open undo move with it."""
        from myai.tables import store as tables

        tables.withdraw(owner=owner)
        with self._lock, _session() as db, db.begin():
            data.withdraw(db, owner=owner)
            for key in [key for key in self._undo if key[0] == owner]:
                kept = self._undo.pop(key)
                if new_owner:
                    self._undo[new_owner, key[1]] = kept

    def _ensure_deps(self, package_id):
        from myai import data_services

        offer = self.store.offers.get(package_id)
        if offer is None:
            return
        for dep in offer.braucht:
            current = data_services.SERVICES.get(dep)
            if current is not None and current.package_id == dep:
                continue
            dep_offer = self.store.offers.get(dep)
            if dep_offer is None or dep_offer.art != 'dienst' or dep_offer.braucht or dep == package_id:
                continue
            try:
                self._current(dep)
            except ExtensionError:
                continue

    def starts(self, package_id):
        """Whether the installed add-on can be started. An install or removal running meanwhile is no failure."""
        with self._lock:
            changes = self._changes[package_id]
        try:
            self._current(package_id)
        except PackageError:
            with self._lock:
                return self._changes[package_id] != changes
        return True

    def _current(self, package_id, version=None):
        if package_id not in self.store.offers:
            raise ExtensionError(404, 'Diese Erweiterung gibt es nicht.')
        self._ensure_deps(package_id)
        with self._lock:
            changes = self._changes[package_id]
        try:
            package = self.store.load(package_id)
        except PackageError:
            raise ExtensionError(409, 'Diese Erweiterung ist gerade nicht nutzbar.') from None
        if package is None or (version is not None and package.version != version):
            raise _outdated()
        if ENTRY not in package.files:
            raise ExtensionError(404, 'Diese Erweiterung hat keine Funktion.')
        return package, self.register(package, changes)

    def _grant(self, owner, package_id):
        with _session() as db:
            found = data.grant(db, owner, package_id)
            db.commit()
        return None if found is None else _Grant(*found)

    def _stamp(self, owner, package_id):
        """What a command must still find unchanged when it stores its result. Call with the lock held."""
        return self._changes[package_id], self._erased.get((owner, package_id), 0), data.moved(owner, package_id)

    def _require(self, owner, package_id, version, changes, grant=None, *, unmoved=False):
        """Call with the lock held. ``grant`` pins the permission a running command started with; ``unmoved``
        also requires that no other device has changed the values since (only a write needs that)."""
        current_stamp = self._stamp(owner, package_id)
        if current_stamp[0] != changes[0]:
            raise _outdated()
        if current_stamp[1] != changes[1]:
            raise _erased()
        if unmoved and current_stamp[2] != changes[2]:
            raise _synced()
        current = self._grant(owner, package_id)
        if current is None or current.version != version or grant not in (None, current):
            raise ExtensionError(403, 'Bitte erlaube zuerst den Zugriff.')
        return current

    def _open(self, owner, package_id, project_id, version=None):
        """Everything checked before reading or running: person, own project of the right kind (``_works_in``),
        installed version, permission."""
        _person(owner)
        with self._lock:
            changes = self._stamp(owner, package_id)
        package, registration = self._current(package_id, version)
        if not _works_in(owner, project_id, package_id):
            raise ExtensionError(404, 'Dieses Projekt gibt es nicht.')
        with self._lock:
            grant = self._require(owner, package_id, package.version, changes)
            running = self._running.setdefault((owner, package_id, project_id), RLock())
        return registration, grant, changes, running

    def _commit(self, owner, package_id, grant, changes, write):
        """Store ``write``'s change only while the permission the command started with still holds and no other
        device has changed the values meanwhile (``data.GUARD``: the device sync counts its changes under it)."""
        with self._lock, data.GUARD:
            self._require(owner, package_id, grant.version, changes, grant, unmoved=True)
            try:
                with _session() as db, db.begin():
                    write(db)
            except IntegrityError:
                raise ExtensionError(404, 'Dieses Projekt gibt es nicht.') from None
            except data.DataError:
                raise _outdated() from None
            except SQLAlchemyError as exc:
                logger.warning('Add-on %s: data not stored (%s)', package_id, type(exc).__name__)
                raise ExtensionError(
                    503,
                    'Deine Daten ließen sich gerade nicht speichern. Sie bleiben unverändert.',
                    art='speichern',
                    transient=True,
                ) from None

    def _values(self, owner, package_id, project_id, registration):
        try:
            with _session() as db:
                version, values = data.stored(db, owner, package_id, project_id)
                db.commit()
            if version is not None and version != registration.data_version:
                raise data.DataError('data version')
        except data.DataError:
            raise ExtensionError(
                409,
                'Die gespeicherten Daten passen nicht zu dieser Version der Erweiterung. Sie bleiben unverändert. '
                'Du kannst sie in den Einstellungen unter „Erweiterungen“ mit „Daten in allen Vorhaben löschen“ entfernen und neu beginnen.',
            ) from None
        return values

    def not_copied(self, package_id):
        """The beginnings of the keys a copy of a Vorhaben leaves behind; none for an add-on that cannot be used here."""
        if package_id not in self.store.offers:
            return ()
        try:
            return self._current(package_id)[1].not_copied
        except PackageError:
            return ()

    def check_rows(self, owner=None, *, kind, package_id=None):
        """The Vorhaben whose add-on has a scheduled run ``kind`` (``myai.package_runs``) and keeps its value:
        ``[{'owner', 'package', 'project', 'name', 'version', 'value'}]`` (for one person with ``owner``, one add-on with
        ``package_id``). Only where the person's permission fits the installed version; the value is the add-on's own,
        read here without running its code."""
        rows = []
        for found_id in [package_id] if package_id else self.store.offers:
            try:
                package, registration = self._current(found_id)
            except PackageError:
                continue
            spec = registration.runs.get(kind)
            if spec is None or spec.schedule is None:
                continue
            with _session() as db:
                found = data.key_values(db, found_id, spec.schedule.key, registration.data_version, owner)
                grants = {who: data.grant(db, who, found_id) for who in {row[0] for row in found}}
                db.commit()
            rows += [
                {
                    'owner': who,
                    'package': found_id,
                    'project': project,
                    'name': name,
                    'version': package.version,
                    'value': value,
                }  # fmt: skip
                for who, project, name, value in found
                if grants[who] is not None and grants[who][0] == package.version
            ]
        return rows

    def check_ticket(self, owner, package_id, *, kind):
        """The start of one step of the run ``kind`` of the add-on (``myai.package_runs``): ``CheckTicket``. 404 without
        that run, 403 without the person's permission for the installed version."""
        _person(owner)
        package, registration = self._current(package_id)
        spec = registration.runs.get(kind)
        if spec is None:
            raise ExtensionError(404, 'Diese Erweiterung kann das nicht.')
        key = spec.schedule.key if spec.schedule else ''
        with self._lock:
            stamp = self._stamp(owner, package_id)
            grant = self._require(owner, package_id, package.version, stamp)
        return CheckTicket(package.version, grant, stamp, spec.command, key, kind)

    def check_still(self, owner, package_id, ticket):
        """The sentence why a check that started with ``ticket`` must not go on (permission withdrawn, add-on changed
        or its data deleted), else None."""
        with self._lock:
            try:
                self._require(owner, package_id, ticket.version, ticket.stamp, ticket.grant)
            except ExtensionError as exc:
                return str(exc)
        return None

    def listings(self, owner):
        """Usable add-ons only; data packages and broken ones are left out."""
        _person(owner)
        items = []
        for package_id in self.store.offers:
            try:
                package, registration = self._current(package_id)
            except PackageError:
                continue
            if registration.service is not None:
                continue
            grant = self._grant(owner, package_id)
            granted = grant is not None and grant.version == package.version
            items.append(_listing(package, registration, granted))
        return items

    def grant(self, owner, package_id, version, granted, authenticated=None):
        """Allow or withdraw reading for this person and version. Withdrawing always works, at once."""
        _person(owner)
        if not granted:
            with self._lock, _session() as db, db.begin():
                data.withdraw(db, owner=owner, package_id=package_id)
            return False
        changes = self._changes[package_id]
        self._current(package_id, version)
        with self._lock:
            if self._changes[package_id] != changes:
                raise _outdated()
            # Recheck after reading the file: an account may have been removed in the meantime.
            if authenticated is not None and not authenticated():
                raise ExtensionError(403, 'Bitte melde dich erneut an.')
            current = self._grant(owner, package_id)
            if current is None or current.version != version:
                with _session() as db, db.begin():
                    data.allow(db, owner, package_id, version)
        return True

    def entries(self, owner):
        """How many values and Vorhaben the person has kept for each offered add-on, installed or not, and for those
        nobody offers any more (their data can still be deleted)."""
        _person(owner)
        with _session() as db:
            stored = data.entries(db, owner)
            db.commit()
        projects = self.area_counts(owner)
        return [
            {'id': package_id, 'entries': stored.get(package_id, 0), 'projects': projects.get(package_id, 0)}
            for package_id in dict.fromkeys((*self.store.offers, *stored, *projects))
        ]

    def _known(self, owner, package_id):
        """An offered add-on, or one the person still has (or just deleted) values of."""
        _person(owner)
        if package_id in self.store.offers or (owner, package_id) in self._undo:
            return
        with _session() as db:
            stored = data.entries(db, owner)
            db.commit()
        if not stored.get(package_id):
            raise ExtensionError(404, 'Diese Erweiterung gibt es nicht.')

    def erase(self, owner, package_id):
        """Delete all of the person's stored values for the add-on, in every project, in one transaction.

        Permission and add-on stay. A command that started before cannot store its result afterwards.
        ``undo`` is the token for ``restore``, or None when there was nothing to delete. Until the undo is over
        the deletion stays on this device (``data.erase`` with ``until``): values only another device has are kept
        there.
        """
        self._known(owner, package_id)
        with self._lock, data.GUARD:
            until = monotonic() + UNDO_SECONDS
            try:
                with _session() as db, db.begin():
                    rows = data.erase(db, owner, package_id, until)
            except SQLAlchemyError as exc:
                logger.warning('Add-on %s: data not deleted (%s)', package_id, type(exc).__name__)
                raise ExtensionError(
                    503, 'Deine Daten ließen sich gerade nicht löschen. Sie bleiben unverändert.'
                ) from None
            key = owner, package_id
            if not rows:
                _clear_protocol(owner, package_id)
                return {'erased': 0, 'undo': None}
            self._erased[key] = self._erased.get(key, 0) + 1
            now = monotonic()
            for stale in [stale for stale, (_, _, expires) in self._undo.items() if expires < now]:
                del self._undo[stale]
            token = token_hex(16)
            self._undo[key] = token, rows, until
            _clear_protocol(owner, package_id)
            return {'erased': len(rows), 'undo': token}

    def restore(self, owner, package_id, token):
        """Bring back what ``erase`` deleted, exactly as it was, while nothing newer has been stored."""
        self._known(owner, package_id)
        gone = ExtensionError(409, 'Das lässt sich nicht mehr rückgängig machen.')
        with self._lock, data.GUARD:
            kept = self._undo.get((owner, package_id))
            if kept is None or kept[2] < monotonic() or not compare_digest(kept[0].encode(), token.encode()):
                raise gone
            try:
                with _session() as db, db.begin():
                    count = data.restore(db, owner, package_id, kept[1])
            except data.DataError as exc:
                if str(exc) == 'not held':
                    raise gone from None
                raise ExtensionError(
                    409, 'Seitdem wurden neue Daten gespeichert. Das lässt sich nicht mehr rückgängig machen.'
                ) from None
            except SQLAlchemyError as exc:
                logger.warning('Add-on %s: data not restored (%s)', package_id, type(exc).__name__)
                raise ExtensionError(503, 'Deine Daten ließen sich gerade nicht zurückholen.') from None
            del self._undo[owner, package_id]
            self._erased[owner, package_id] = self._erased.get((owner, package_id), 0) + 1
            return {'restored': count}

    def chat_hint(self, owner, package_id):
        """The short chat hint of an installed, granted add-on for its own Vorhaben, or None."""
        _person(owner)
        if package_id not in self.store.offers:
            return None
        with self._lock:
            changes = self._stamp(owner, package_id)
        try:
            package, registration = self._current(package_id)
        except ExtensionError:
            return None
        if not registration.chat_hint:
            return None
        with self._lock:
            if self._stamp(owner, package_id) != changes:
                return None
            grant = self._grant(owner, package_id)
        if grant is None or grant.version != package.version:
            return None
        return registration.area, registration.chat_hint

    def _run_command(self, owner, package_id, project_id, version, name, given, chat=False, pages=None, ticket=None):
        self.prepare()
        opened = self._open(owner, package_id, project_id, version)
        registration, grant, changes, running = opened
        if ticket is not None and (grant != ticket.grant or changes[:2] != ticket.stamp[:2]):
            raise ExtensionError(403, 'Bitte erlaube zuerst den Zugriff.')
        command = registration.commands.get(name)
        if command is None:
            raise ExtensionError(404, 'Diesen Befehl gibt es nicht.')
        if not schema.fits(command.input, given):
            raise ExtensionError(
                400, 'Die Angaben passen nicht zu diesem Befehl: ' + schema.misfit(command.input, given)
            )
        with running:
            with self._lock:
                self._require(owner, package_id, version, changes, grant)
            stored = self._values(owner, package_id, project_id, registration)
            with _session() as db:
                times = data.times(db, owner, package_id, project_id)
            tables = (owner, project_id) if registration.tables and command.tables else None

            def still():
                with self._lock:
                    try:
                        self._require(owner, package_id, version, changes, grant)
                    except ExtensionError as exc:
                        return str(exc)
                return None

            keyed = sources.keyed(registration.sources)

            def access(service):
                from myai import data_services

                if service not in keyed:
                    raise ValueError('service')
                return data_services.state(owner, service)

            values = Values(stored, self._own_projects(owner, package_id), times, tables, command.tables,
                            views=_view_kinds(package_id, registration), still=still, chat=chat, pages=pages,
                            fetch=ticket is not None, access=access)  # fmt: skip
            try:
                with deutung.in_bereich(package_id):
                    output = command.run(values, json.loads(json.dumps(given)))
                    if not schema.fits(command.output, output):
                        logger.warning(
                            'Add-on %s: command %s: output does not fit (%s)', package_id, name,
                            schema.misfit(command.output, output),
                        )  # fmt: skip
                        raise ValueError('output')
            except ExtensionError:
                raise
            except (Exception, SystemExit) as exc:
                logger.warning('Add-on %s: command %s failed (%s)', package_id, name, type(exc).__name__)
                raise ExtensionError(502, 'Die Erweiterung konnte den Befehl nicht ausführen.') from exc
            output = json.loads(json.dumps(output))
            with deutung.in_bereich(package_id):
                values.tables_still_readable()
            if not values.changed and not values.project_changes and not values.table_changes:
                with self._lock:
                    self._require(owner, package_id, version, changes, grant)
                return {'output': output, 'changed': False}

            def write(db):
                from myai import project_items

                # The Vorhaben first: a name taken meanwhile is a clear refusal, never a lost project.
                try:
                    for change, key, project_name in values.project_changes:
                        if change == 'add':
                            project_items.add_area_project(db, owner, package_id, project_name, project_id=key)
                        else:
                            project = project_items.area_project(db, owner, package_id, key)
                            project_items.rename(db, owner, project.name, project_name)
                    db.flush()
                except project_items.ProjectError as exc:
                    raise _project_refused(exc) from None
                except IntegrityError:
                    raise ExtensionError(409, _NAME_TAKEN) from None
                for key, value in values.changed.items():
                    data.put(db, owner, package_id, project_id, registration.data_version, key, value)
                if values.table_changes:
                    from myai.tables import store as tables

                    _tabled(tables.write, db, values.table_changes)

            self._commit(owner, package_id, grant, changes, write)
            result = {'output': output, 'changed': True}
            view = _view_undo(values.table_changes)
            if command.undo and (values.changed or view) and not values.project_changes and view is not False:
                result['undo'] = {
                    'area': registration.area,
                    'command_name': command.name,
                    'erased': changes[1],
                    'before': {key: stored.get(key) for key in values.changed},
                    'after': dict(values.changed),
                    **({'view': view} if view else {}),
                }
            return result

    def command(self, owner, package_id, project_id, version, name, given, ticket=None):
        """Run one named command of an add-on in the person's project: ``{'output', 'changed'}``, the
        checked output and whether the command changed stored values.

        Click and chat both come here. The input is checked before, the output and every change after the command;
        the changes are kept only while the permission it started with still holds. With a ``ticket`` (a run) the
        permission must be the very one the run started with.
        """
        res = self._run_command(owner, package_id, project_id, version, name, given, ticket=ticket)
        return {'output': res['output'], 'changed': res['changed']}

    def command_for_chat(self, owner, package_id, project_id, version, name, given, pages=None):
        """Run one command for the project chat and include ``undo`` data when the command opted into undo. A command
        only for the add-on's page (``chat`` False) is refused. ``pages`` (url -> the page this answer has read) is what
        ``Values.seite_pruefen`` checks a quote against."""
        _package, registration = self._current(package_id, version)
        command = registration.commands.get(name)
        if command is not None and not command.chat:
            raise ExtensionError(404, 'Diesen Befehl gibt es hier nicht.')
        return self._run_command(owner, package_id, project_id, version, name, given, chat=True, pages=pages)

    def restore_keys(self, owner, package_id, project_id, version, expected, wanted, *, erased=None):
        """Restore logged package values only while every key still holds ``expected``."""
        opened = self._open(owner, package_id, project_id, version)
        registration, grant, changes, running = opened
        with running:
            with self._lock:
                self._require(owner, package_id, version, changes, grant)
                if erased is not None and self._erased.get((owner, package_id), 0) != erased:
                    raise ExtensionError(
                        409,
                        'Deine gespeicherten Daten wurden inzwischen gelöscht. Das lässt sich nicht mehr rückgängig machen.',
                    )
            current = self._values(owner, package_id, project_id, registration)
            for key, expected_value in expected.items():
                if key not in current or current[key] != expected_value:
                    raise ExtensionError(409, 'Seitdem geändert; MyAI überschreibt das nicht. Bitte selbst anpassen.')

            def write(db):
                for key in expected:
                    data.put(db, owner, package_id, project_id, registration.data_version, key, wanted.get(key))

            self._commit(owner, package_id, grant, changes, write)
        return {'restored': True}

    def restore_view(self, owner, package_id, project_id, version, expected, wanted):
        """„Rückgängig“ in the chat's log (14c): the view shows ``wanted['revision']`` again (None: it goes with its
        tile) only while it still shows ``expected['revision']``."""
        from myai.tables import store as tables
        from myai.tables import views

        if (
            not isinstance(expected, dict)
            or not isinstance(wanted, dict)
            or type(expected.get('id')) is not str
            or expected.get('id') != wanted.get('id')
            or type(expected.get('revision')) is not str
            or not (wanted.get('revision') is None or type(wanted.get('revision')) is str)
        ):
            raise ExtensionError(409, 'Seitdem geändert; MyAI überschreibt das nicht. Bitte selbst anpassen.')
        opened = self._open(owner, package_id, project_id, version)
        registration, grant, changes, running = opened
        if not registration.tables:
            raise ExtensionError(403, 'Diese Erweiterung darf keine Tabellen lesen.')
        back = views.Back(owner, project_id, expected['id'], expected['revision'], wanted['revision'],
                          _view_kinds(package_id, registration)[1])  # fmt: skip
        with running:
            with self._lock:
                self._require(owner, package_id, version, changes, grant)
            self._commit(owner, package_id, grant, changes, lambda db: _tabled(tables.write, db, [back]))
        return {'restored': True}

    # ------------------------------------------------------------ The Vorhaben of a package's own area (contract 2)

    def _own_projects(self, owner, package_id):
        from myai.project_items import area_projects

        with _session() as db:
            return {row.id: row.name for row in area_projects(db, owner, package_id)}

    def _area(self, owner, package_id, version=None):
        """Person, installed add-on of contract 2 (``version``: exactly that one) and its permission."""
        _person(owner)
        with self._lock:
            changes = self._stamp(owner, package_id)
        package, _ = self._current(package_id, version)
        with self._lock:
            grant = self._require(owner, package_id, package.version, changes)
        return grant, changes

    def _change(self, owner, package_id, area, write):
        """One change of the area's Vorhaben, only while the permission it was asked with still holds."""
        from myai import project_items

        grant, changes = area
        with self._lock:
            self._require(owner, package_id, grant.version, changes, grant)
            try:
                with _session() as db, db.begin():
                    return write(db)
            except project_items.ProjectError as exc:
                raise _project_refused(exc) from None
            except IntegrityError:
                raise ExtensionError(409, _NAME_TAKEN) from None
            except SQLAlchemyError as exc:
                logger.warning('Add-on %s: project not changed (%s)', package_id, type(exc).__name__)
                raise ExtensionError(
                    503, 'Das ließ sich gerade nicht speichern. Bitte versuche es noch einmal.'
                ) from None

    def area_projects(self, owner, package_id):
        """The person's Vorhaben in the add-on's area, ``[{'id', 'name'}]`` by name. Never another project."""
        self._area(owner, package_id)
        return [{'id': key, 'name': name} for key, name in self._own_projects(owner, package_id).items()]

    def add_project(self, owner, package_id, version, name):
        """A new, empty Vorhaben in the add-on's area: a project with its own board, tabs, files and chats."""
        from myai import project_items

        return self._change(
            owner,
            package_id,
            self._area(owner, package_id, version),
            lambda db: _area_project(project_items.add_area_project(db, owner, package_id, name)),
        )

    def rename_project(self, owner, package_id, version, project_id, name):
        from myai import project_items

        def write(db):
            project = project_items.area_project(db, owner, package_id, project_id)
            project_items.rename(db, owner, project.name, name)
            return _area_project(project)

        return self._change(owner, package_id, self._area(owner, package_id, version), write)

    def remove_project(self, owner, package_id, version, project_id, upload_handler=None):
        """Delete one of the add-on's Vorhaben the way a project is deleted (``project_items.remove``): its chats,
        documents and to-dos stay and lie without a project afterwards."""
        from myai import project_items

        def write(db):
            project = project_items.area_project(db, owner, package_id, project_id)
            return project_items.remove(db, owner, project.name)

        removed, files = self._change(owner, package_id, self._area(owner, package_id, version), write)
        project_items.after_remove(owner, removed, files, upload_handler)
        return {'deleted': True}

    def area_counts(self, owner):
        """``{package id: number of Vorhaben}`` of the person, installed or not."""
        from sqlalchemy import func

        from myai.base.database import Project

        with _session() as db:
            rows = (
                db.query(Project.package_id, func.count(Project.id))
                .filter(Project.owner == owner, Project.package_id.isnot(None))
                .group_by(Project.package_id)
            )
            return dict(rows.all())

    def web_file(self, owner, package_id, version, path):
        """``(bytes, content type)`` of a file below ``web/`` of the installed add-on; 404 otherwise."""
        _person(owner)
        missing = ExtensionError(404, 'Diese Datei gibt es nicht.')
        try:
            package, registration = self._current(package_id, version)
        except ExtensionError:
            raise missing from None
        name = contract.WEB + path
        kind = contract.web_type(name)
        if kind is None or name not in package.files:
            raise missing
        return package.files[name], kind
