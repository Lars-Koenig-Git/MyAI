"""Device-local installations. What is offered comes from one signed list whose address and public key are fixed
release values (``official``); the same key signs every package the list names.

The list is fetched only when the person opens „Erweiterungen“; the last checked one is kept in the profile and
checked again at every read. A downloaded package is kept as it came and checked at every load, so installed
add-ons run without a network and without the list."""

from concurrent.futures import Future
from dataclasses import dataclass, replace
from hashlib import sha256
from hmac import compare_digest
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from time import monotonic
from urllib.parse import urlsplit

import httpx

from myai.app.backup_journal import _is_link
from myai.app.brain_json import read_bounded
from myai.app.configuration import private_temp_directory
from myai.app.network import network_access
from myai.base.atomic_io import atomic_write_bytes
from .extensions import ENTRY, Extensions
from .format import (
    MAX_LIST_BYTES,
    MAX_PACKAGE_BYTES,
    PACKAGE_ID_RE,
    IncompatiblePackage,
    PackageError,
    verify_list,
    verify_package,
)


@dataclass(frozen=True)
class Offer:
    id: str
    name: str
    url: str = ''
    public_key: bytes = b''
    art: str = 'erweiterung'
    braucht: tuple[str, ...] = ()
    # For the one question before installing: whether the add-on may read tables.
    tabellen: bool = False
    # What only the list says. ``version`` 0: nothing names one (an offer given at construction, or only installed).
    nutzen: str = ''
    version: int = 0
    min_app: int = 0
    max_app: int = 0


DOWNLOAD_SECONDS = 30
LIST_NAME = 'offers.myai'
OFFLINE = 'Die Liste ließ sich gerade nicht laden. Prüfe deine Internetverbindung.'
LIST_REFUSED = 'Die neue Liste ist nicht gültig. Du siehst die letzte geprüfte Liste.'
logger = logging.getLogger(__name__)


def download(url: str, limit: int | None = None) -> bytes:
    limit = limit or MAX_PACKAGE_BYTES
    parsed = urlsplit(url)
    if (
        parsed.scheme != 'https'
        or not parsed.hostname
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
    ):
        raise PackageError('Die Adresse der Erweiterung ist ungültig.')
    deadline = monotonic() + DOWNLOAD_SECONDS
    body = bytearray()
    with (
        network_access(url, public_only=True),
        httpx.Client(
            trust_env=False, follow_redirects=False, timeout=10, headers={'Accept-Encoding': 'identity'}
        ) as client,
        client.stream('GET', url) as response,
    ):
        if response.status_code != 200 or response.headers.get('content-encoding', 'identity') != 'identity':
            raise PackageError('Die Erweiterung konnte nicht heruntergeladen werden.')
        for part in response.iter_raw():
            if monotonic() > deadline or len(body) + len(part) > limit:
                raise PackageError('Der Download dauert zu lange oder die Erweiterung ist zu groß.')
            body.extend(part)
    return bytes(body)


class PackageStore:
    """``list_url`` and ``public_key`` are the release values of ``official``; ``offers`` are further fixed offers,
    which MyAI itself has none of (tests give their own)."""

    def __init__(self, directory: Path, version: int, offers: tuple[Offer, ...] = (), fetch=download,
                 *, list_url: str = '', public_key: bytes = b''):  # fmt: skip
        self.directory = directory
        self.version = version
        self.fixed = {offer.id: offer for offer in offers}
        self.fetch = fetch
        self.list_url = list_url
        self.public_key = public_key
        self._lock = Lock()
        self._list_lock = Lock()
        self._pending = None
        self._pending_list = None
        # package id -> (SHA-256 of the file's bytes, public key, VerifiedPackage): the check is reused only for
        # exactly these bytes.
        self._verified = {}
        self._list = None  # (SHA-256 of the list's bytes, VerifiedList)
        self._facts = {}  # package id -> (mark of the installed file, public key, what its package says)
        self.extensions = Extensions(self)

    def _receive(self, slot, url, *limit):
        # DNS can outlive HTTP timeouts. At most one unfinished download of a kind per device,
        # with no permission to commit a result after the caller has stopped waiting.
        pending = getattr(self, slot)
        if pending is not None and not pending.done():
            raise PackageError('Der vorherige Download ist noch nicht beendet.')
        result = Future()
        setattr(self, slot, result)

        def receive():
            try:
                result.set_result(self.fetch(url, *limit))
            except Exception as exc:
                result.set_exception(exc)

        Thread(target=receive, daemon=True, name='package-download').start()
        try:
            return result.result(timeout=DOWNLOAD_SECONDS)
        except TimeoutError:
            raise PackageError('Der Download dauert zu lange. Bitte versuche es später erneut.') from None
        finally:
            if result.done():
                setattr(self, slot, None)

    def _list_path(self):
        path = self.directory / LIST_NAME
        if _is_link(self.directory) or _is_link(path):
            raise PackageError('Der Speicherort der Erweiterung ist ungültig.')
        return path

    def _stored_list(self):
        """The last list this device accepted, checked again at every read; None without one that holds."""
        if not self.public_key:
            return None
        try:
            raw = read_bounded(self._list_path(), MAX_LIST_BYTES)
            digest = sha256(raw).digest()
            known = self._list
            if known is not None and compare_digest(known[0], digest):
                return known[1]
            found = verify_list(raw, public_key=self.public_key)
        except FileNotFoundError:
            return None
        except (ValueError, OSError):
            logger.warning('The stored list of add-ons is not usable.')
            return None
        self._list = digest, found
        return found

    def refresh(self):
        """Fetch the list. Returns None, or the sentence why the list on this device stays as it is.

        Only the address is sent. A list that is not newer by its number never replaces the stored one.
        """
        if not self.list_url or not self.public_key:
            return None
        if not self._list_lock.acquire(blocking=False):
            return None  # already being fetched
        try:
            try:
                raw = self._receive('_pending_list', self.list_url, MAX_LIST_BYTES)
            except (PackageError, OSError, ValueError, httpx.HTTPError):
                return OFFLINE
            try:
                new = verify_list(raw, public_key=self.public_key)
                old = self._stored_list()
                if old is not None and new.number < old.number:
                    return LIST_REFUSED
                if old is None or new.number > old.number:
                    atomic_write_bytes(self._list_path(), raw)
            except PackageError:
                return LIST_REFUSED
            except OSError:
                return 'Die Liste ließ sich nicht speichern. Bitte versuche es später erneut.'
            return None
        finally:
            self._list_lock.release()

    def _listed(self):
        """What can be installed or updated: the offers given at construction and the entries of the stored list."""
        offers = dict(self.fixed)
        stored = self._stored_list()
        for entry in stored.items if stored else ():
            offers[entry.id] = Offer(
                entry.id,
                entry.name,
                entry.url,
                self.public_key,
                entry.art,
                entry.braucht,
                entry.tabellen,
                entry.nutzen,
                entry.version,
                entry.min_app,
                entry.max_app,
            )
        return offers

    def _installed_ids(self):
        found = []
        for path in sorted(self.directory.glob('addon-*.myai')):
            package_id = path.name[len('addon-') : -len('.myai')]
            if PACKAGE_ID_RE.fullmatch(package_id):
                found.append(package_id)
        return found

    @property
    def offers(self) -> dict[str, Offer]:
        """Every add-on MyAI knows: the listed ones, and the installed ones, also those no list names any more.

        For an installed one, name, kind and needs are what its own signed package says: it keeps running as it is
        while the list moves on.
        """
        offers = self._listed()
        for package_id in self._installed_ids():
            listed = offers.get(package_id)
            key = listed.public_key if listed else self.public_key
            facts = self._installed_facts(package_id, key)
            if facts is not None:
                name, art, needs = facts
                base = listed or Offer(package_id, name, public_key=key)
                offers[package_id] = replace(base, name=name, art=art, braucht=needs)
            elif listed is None:
                offers[package_id] = Offer(package_id, package_id, public_key=key)
        return offers

    def _installed_facts(self, package_id, public_key):
        try:
            info = self._file(package_id).stat()
            mark = info.st_size, info.st_mtime_ns, info.st_ino
            known = self._facts.get(package_id)
            if known is not None and known[:2] == (mark, public_key):
                return known[2]
            package = self._read(package_id, public_key)
        except (PackageError, OSError):
            return None
        if package is None:
            return None
        facts = package.name, package.art, package.braucht
        self._facts[package_id] = mark, public_key, facts
        return facts

    def _file(self, package_id):
        if not PACKAGE_ID_RE.fullmatch(package_id):
            raise PackageError('Diese Erweiterung wird nicht angeboten.')
        # One file directly below the locked, validated profile root. No package-selected paths.
        path = self.directory / f'addon-{package_id}.myai'
        if _is_link(self.directory) or _is_link(path):
            raise PackageError('Der Speicherort der Erweiterung ist ungültig.')
        return path

    def _path(self, package_id):
        if package_id not in self.offers:
            raise PackageError('Diese Erweiterung wird nicht angeboten.')
        return self._file(package_id)

    def _verify(self, raw, public_key, package_id):
        if self.version <= 0:
            raise PackageError('Die Version von MyAI ist unbekannt.')
        return verify_package(raw, public_key=public_key, app_version=self.version, expected_id=package_id)

    def _matching(self, offer, package):
        """A download must be what was offered."""
        if package.name != offer.name:
            raise PackageError('Der Name der Erweiterung stimmt nicht mit dem Angebot überein.')
        if (
            package.art != offer.art
            or tuple(package.braucht) != tuple(offer.braucht)
            or (offer.version and package.version != offer.version)
        ):
            raise PackageError('Die Erweiterung passt nicht zum Angebot.')
        return package

    def _read(self, package_id, public_key):
        path = self._file(package_id)
        try:
            raw = read_bounded(path, MAX_PACKAGE_BYTES)
        except FileNotFoundError:
            return None
        except (ValueError, OSError) as exc:
            raise PackageError('Die gespeicherte Erweiterung ist nicht lesbar.') from exc
        # Every load reads the file again: a replaced or changed file never matches the bytes checked before.
        digest = sha256(raw).digest()
        known = self._verified.get(package_id)
        if known is not None and compare_digest(known[0], digest) and known[1] == public_key:
            return known[2]
        self._verified.pop(package_id, None)
        package = self._verify(raw, public_key, package_id)
        self._verified[package_id] = digest, public_key, package
        return package

    def load(self, package_id):
        """The installed package, or None."""
        offer = self.offers.get(package_id)
        if offer is None:
            raise PackageError('Diese Erweiterung wird nicht angeboten.')
        return self._read(package_id, offer.public_key)

    def _auto_path(self):
        path = self.directory / 'auto-services.json'
        if _is_link(self.directory) or _is_link(path):
            raise PackageError('Der Speicherort der Erweiterung ist ungültig.')
        return path

    def _auto_services(self):
        try:
            raw = json.loads(read_bounded(self._auto_path(), 16 * 1024).decode('utf-8'))
        except (FileNotFoundError, ValueError, OSError):
            return set()
        if type(raw) is not list:
            return set()
        return {item for item in raw if type(item) is str and PACKAGE_ID_RE.fullmatch(item)}

    def _save_auto_services(self, ids):
        path = self._auto_path()
        if not ids:
            path.unlink(missing_ok=True)
            return
        payload = json.dumps(sorted(ids), ensure_ascii=False).encode('utf-8')
        atomic_write_bytes(path, payload)

    def _is_installed(self, package_id, *, count_unreadable=False):
        try:
            return self.load(package_id) is not None
        except IncompatiblePackage:
            return True
        except PackageError:
            if not count_unreadable:
                return False
            try:
                return self._file(package_id).exists()
            except PackageError:
                return True

    def _users_of(self, service_id, *, installed_only=False):
        users = []
        for offer in self.offers.values():
            if service_id not in offer.braucht:
                continue
            if not installed_only or self._is_installed(offer.id, count_unreadable=True):
                users.append(offer.name)
        return sorted(users)

    def _needs_of(self, package_id, offers, seen=()):
        if package_id in seen:
            raise PackageError('Erweiterungen dürfen sich nicht gegenseitig brauchen.')
        offer = offers.get(package_id)
        if offer is None:
            return ()
        ordered = []
        for dep in offer.braucht:
            if dep not in offers:
                raise PackageError(f'Der benötigte Dienst „{dep}“ wird nicht angeboten.')
            if offers[dep].art != 'dienst':
                raise PackageError('Abhängigkeiten müssen Dienste sein.')
            for nested in self._needs_of(dep, offers, (*seen, package_id)):
                if nested not in ordered:
                    ordered.append(nested)
            if dep not in ordered:
                ordered.append(dep)
        return tuple(ordered)

    def _fits(self, offer):
        """None, or why this version of MyAI cannot install what the list offers."""
        if not offer.version:
            return None
        if self.version < offer.min_app:
            return 'Dafür brauchst du eine neuere Version von MyAI.'
        if self.version > offer.max_app:
            return 'Diese Erweiterung passt noch nicht zu deiner Version von MyAI.'
        return None

    def _installed_version(self, package_id):
        """The installed version, also of a package this MyAI is too new or old for; None otherwise."""
        try:
            package = self.load(package_id)
        except IncompatiblePackage as exc:
            return exc.version
        except PackageError:
            return None
        return None if package is None else package.version

    def _newer(self, offer):
        """Whether the list offers a newer, fitting version of this installed add-on."""
        version = self._installed_version(offer.id)
        return version is not None and offer.version > version and self._fits(offer) is None

    def _updatable(self, offer, listed):
        """Whether „Aktualisieren“ has something to do and everything it would fetch fits this MyAI."""
        try:
            deps = self._needs_of(offer.id, listed)
        except PackageError:
            return False
        missing = [dep for dep in deps if not self._is_installed(dep)]
        return (
            (self._newer(offer) or offer.version == self._installed_version(offer.id))
            and all(self._fits(listed[dep]) is None for dep in missing)
            and (bool(missing) or any(self._newer(listed[dep]) for dep in (offer.id, *deps)))
        )

    def listings(self):
        offers, listed = self.offers, self._listed()
        items = []
        installed = {oid: self._is_installed(oid) for oid in offers}
        for offer in offers.values():
            available = listed.get(offer.id)
            item = {
                'id': offer.id,
                'name': offer.name,
                'nutzen': offer.nutzen,
                'version': None,
                'update': False,
                'error': None,
                'art': offer.art,
                'tabellen': available.tabellen if available else offer.tabellen,
                'braucht': [
                    {
                        'id': dep,
                        'name': offers[dep].name if dep in offers else dep,
                        'nutzen': offers[dep].nutzen if dep in offers else '',
                        'installed': installed.get(dep, False),
                    }
                    for dep in offer.braucht
                ],
                'genutzt_von': self._users_of(offer.id),
            }
            try:
                package = self.load(offer.id)
                if package:
                    item['version'] = package.version
            except IncompatiblePackage as exc:
                item.update(version=exc.version, error=str(exc))
            except PackageError as exc:
                item['error'] = str(exc)
            try:
                item['installed'] = self._file(offer.id).is_file()
            except PackageError:
                item['installed'] = False
            if available and not item['installed']:
                needed = [offer.id, *(dep for dep in available.braucht if not installed.get(dep))]
                item['error'] = item['error'] or next(
                    (why for why in (self._fits(listed[dep]) for dep in needed if dep in listed) if why), None
                )
            elif available:
                item['update'] = not (item['error'] and item['version'] == available.version) and self._updatable(
                    available, listed
                )
            items.append(item)
        return items

    def _install_one(self, package_id, action, offer):
        self._verified.pop(package_id, None)
        compatible = True
        try:
            current = self.load(package_id)
            version = current.version if current else 0
        except IncompatiblePackage as exc:
            version = exc.version
            compatible = False
        if action != ('update' if version else 'install'):
            raise PackageError('Der Stand der Erweiterung hat sich geändert. Bitte öffne die Einstellungen erneut.')
        # The list names the version: nothing is downloaded that could not replace the installed one.
        if offer.version and version:
            if compatible and offer.version == version:
                return 'Die Erweiterung ist bereits aktuell.'
            if offer.version <= version:
                raise PackageError('Es gibt keine neuere passende Version.')
        if why := self._fits(offer):
            raise PackageError(why)
        raw = self._receive('_pending', offer.url)
        candidate = self._matching(offer, self._verify(raw, offer.public_key, package_id))
        if candidate.version < version or (candidate.version == version and not compatible):
            raise PackageError('Es gibt keine neuere passende Version.')
        if candidate.version == version:
            return 'Die Erweiterung ist bereits aktuell.'
        # A broken entry never replaces the installed version.
        if ENTRY in candidate.files:
            registration = self.extensions.register(candidate)
            # The question before installing says what the list says.
            if offer.version and registration is not None and registration.tables and not offer.tabellen:
                self.extensions.invalidate(package_id, keep=(version,))
                raise PackageError('Die Erweiterung passt nicht zum Angebot.')
        # Permissions end before and after the new version arrives; the person's data stays.
        self.extensions.invalidate(package_id, keep=(version, candidate.version))
        self._write(package_id, raw)
        self.extensions.invalidate(package_id, keep=(candidate.version,))
        return 'Erweiterung aktualisiert.' if version else 'Erweiterung installiert.'

    def _write(self, package_id, raw):
        # The normal startup cleanup owns this private temporary folder after a crash.
        with TemporaryDirectory(dir=private_temp_directory(self.directory)) as staging:
            candidate_path = Path(staging) / 'package'
            atomic_write_bytes(candidate_path, raw)
            candidate_path.replace(self._file(package_id))

    def _remove_one(self, package_id):
        self._verified.pop(package_id, None)
        path = self._file(package_id)
        # Permissions end before and after the file goes; the person's data stays.
        self.extensions.invalidate(package_id)
        path.unlink(missing_ok=True)
        self.extensions.invalidate(package_id)
        self.extensions.tidy_tables()

    def _drop_unused_services(self, auto, names):
        """Removes the services that came along and that no installed add-on needs any more."""
        removed = []
        for dep in list(auto):
            if not self._users_of(dep, installed_only=True):
                if self._is_installed(dep, count_unreadable=True):
                    self._remove_one(dep)
                    removed.append(names.get(dep, dep))
                auto.discard(dep)
        return removed

    def _restore(self, package_id, raw):
        self._verified.pop(package_id, None)
        self._write(package_id, raw)
        self.extensions.invalidate(package_id)

    def _install(self, package_id, action):
        """Installs or updates the add-on, with the services it needs; on a failure everything is as before."""
        listed = self._listed()
        offer = listed.get(package_id)
        if offer is None:
            raise PackageError('Diese Erweiterung wird nicht angeboten.')
        deps = self._needs_of(package_id, listed)
        auto = self._auto_services()
        installed_dep_ids = []
        replaced = []  # (dep, its bytes before the update)
        pending_dep = None
        try:
            for dep in deps:
                if not self._is_installed(dep):
                    pending_dep = dep
                    auto.add(dep)
                    self._save_auto_services(auto)
                    self._install_one(dep, 'install', listed[dep])
                    installed_dep_ids.append(dep)
                    pending_dep = None
                elif self._newer(listed[dep]):
                    before = read_bounded(self._file(dep), MAX_PACKAGE_BYTES)
                    self._install_one(dep, 'update', listed[dep])
                    replaced.append((dep, before))
            message = self._install_one(package_id, action, offer)
        except Exception:
            if pending_dep is not None:
                if self._is_installed(pending_dep):
                    try:
                        self._remove_one(pending_dep)
                    except Exception:
                        logger.warning('Could not roll back pending service %s.', pending_dep)
                auto.discard(pending_dep)
            for dep_id in reversed(installed_dep_ids):
                try:
                    self._remove_one(dep_id)
                except Exception:
                    logger.warning('Could not roll back service %s.', dep_id)
                auto.discard(dep_id)
            for dep_id, before in reversed(replaced):
                try:
                    self._restore(dep_id, before)
                except Exception:
                    logger.warning('Could not roll back the update of service %s.', dep_id)
            try:
                self._save_auto_services(auto)
            except Exception:
                logger.warning('Could not update auto-services marker during rollback.')
            raise
        if action == 'update':
            if replaced or installed_dep_ids:
                message = 'Erweiterung aktualisiert.'
            self._drop_unused_services(auto, {})
        self._save_auto_services(auto)
        if installed_dep_ids and action == 'install' and message == 'Erweiterung installiert.':
            names = ', '.join(listed[dep_id].name for dep_id in installed_dep_ids)
            return f'Erweiterung installiert (mit: {names}).'
        return message

    def change(self, package_id, action):
        if not self._lock.acquire(blocking=False):
            raise PackageError('Eine Änderung an den Erweiterungen läuft bereits. Bitte kurz warten.')
        try:
            self._verified.pop(package_id, None)
            self._path(package_id)  # validates offer + storage path before anything else
            if action == 'remove':
                users = self._users_of(package_id, installed_only=True)
                if users:
                    raise PackageError(f'Wird noch von „{", ".join(users)}“ genutzt. Entferne zuerst die Erweiterung.')
                names = {oid: offer.name for oid, offer in self.offers.items()}
                self._remove_one(package_id)
                auto = self._auto_services()
                auto.discard(package_id)
                removed_deps = self._drop_unused_services(auto, names)
                self._save_auto_services(auto)
                if removed_deps:
                    return f'Erweiterung entfernt (mit: {", ".join(removed_deps)}). Deine Daten und Zugänge bleiben erhalten.'
                return 'Erweiterung entfernt. Deine Daten bleiben erhalten.'
            if action not in ('install', 'update'):
                raise PackageError('Diese Änderung gibt es nicht.')
            return self._install(package_id, action)
        finally:
            self._verified.pop(package_id, None)
            self._lock.release()
