"""Die Läufe einer Erweiterung: sie bringt sie mit, MyAI beaufsichtigt sie.

Ein Paket meldet mit ``runs`` im Vertrag (``myai.app.packages.contract``) benannte Läufe an. Jeder Lauf hat **Schritte**
(async Funktionen ``fn(lauf, eingabe) -> Ergebnis`` mit geprüfter Eingabe, ``lauf`` ist ``Run``), die die Seite über eine
allgemeine Adresse ruft, und kann einen Schritt ``tick`` haben, den MyAI zu Zeiten selbst ruft (``schedule``).

MyAI behält die Aufsicht, für jeden Lauf gleich:

* nur die angemeldete Person im Browser, nie der Chat oder ein Werkzeug (``app.packages.routes``);
* Freigabe und Fassung vor dem Start und vor jedem Speichern (``check_ticket``, ``Run.still``, jeder Befehl mit Ticket);
* bei Schritten mit ``alone`` ein Lauf je Vorhaben und Art, Abbruch beim Trennen, bei Entzug, Update und Entfernen,
  Zeitgrenze und Webschalter (``package_job.Job``); ``stand`` und ``abbrechen`` beantwortet MyAI selbst;
* die Monatsgrenze (``data_budget``) und der Höchstbetrag eines Laufs (``package_job.anfrage``);
* Fehler als Satz mit Status (``package_job.Failed``).

Der Zeitplan (``Kind``, beim Läufer ``upkeep.runner``) ruft ``tick`` für jedes Vorhaben, dessen Wert ``{'an': bool,
'rhythmus': 'tag' | 'woche', 'zuletzt': 'JJJJ-MM-TT'}`` fällig ist. ``s`` (warum er hält) und ``z`` (``g``: die Zusage für
dieses Gerät, ``Run.allow_standing``) halten ihn an. Die Zeilen unter „Automationen“ (``lines``) sind dieselben Angaben;
ihre Texte bringt das Paket mit. Installieren, Aktualisieren und Entfernen melden alles von selbst an und ab, weil Läufe
nur aus der geladenen Registrierung gelesen werden.
"""

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import logging
import re
from types import MappingProxyType

from myai import data_budget, package_job, upkeep
from myai.app.packages import schema

logger = logging.getLogger(__name__)

NAME = 'laeufe'
GAP = 6 * upkeep.HOUR
RHYTHMS = ('tag', 'woche')
STEP_SECONDS = 120  # a step that is not ``alone``
RESERVED = ('stand', 'abbrechen')
TICK = 'tick'
_DAY = re.compile(r'\d{4}-\d{2}-\d{2}\Z')
_STEP = re.compile(r'[a-z][a-z0-9-]{0,31}\Z')
_FLAGS = ('alone', 'keeps', 'stays', 'project', 'offline')
_LIMITS = ('seconds', 'again', 'late', 'cancelled')  # what a run with ``shares`` takes over unless it says its own


@dataclass(frozen=True)
class Step:
    input: dict  # checked schema
    run: object  # async (Run, input) -> dict
    alone: bool = False  # the long run: one at a time per Vorhaben, cancellable, time limit
    keeps: bool = False  # „Abbrechen“ keeps what is done (``Run.halt``)
    project: bool = True  # False: called without a Vorhaben
    stays: bool = False  # a long step that goes on when the page is closed
    offline: bool = False  # a long step that also runs with the web switch off; what needs the web checks it itself


@dataclass(frozen=True)
class Schedule:
    key: str  # the value of a Vorhaben that says whether it is on, how often and when last
    title: str  # the line under „Automationen“
    how: str  # what MyAI does, after its name; ``{rhythmus}`` stands for „jeden Tag“ or „jede Woche“
    page: str  # where the person finds it again, in the package
    done: str = 'gelaufen'  # „Zuletzt … am“
    rhythms: tuple = RHYTHMS
    switch: bool = False  # „Automationen“ may switch it on (else only off)
    paid: bool = False  # costs money (said on the line)


@dataclass(frozen=True)
class Spec:
    id: str
    command: str  # the package's command (only for its page) with which the run stores
    steps: MappingProxyType
    seconds: int = 90
    again: str = 'Das läuft gerade schon.'
    late: str = 'Das hat zu lange gedauert.'
    cancelled: str = package_job.CANCELLED
    schedule: Schedule | None = None
    shares: str = ''  # the run whose slot it takes: one at a time with it, and its „Stand“ and „Abbrechen“ answer


def _text(raw, key, limit, default=None):
    value = raw.get(key, default)
    if type(value) is not str or not 0 < len(value.strip()) <= limit:
        raise ValueError('runs')
    return value


def _schedule(raw, key_pattern, steps):
    if (
        type(raw) is not dict
        or not {'key', 'title', 'how', 'page'} <= raw.keys()
        or not raw.keys() <= {'key', 'title', 'how', 'page', 'done', 'rhythms', 'switch', 'paid'}
        or type(raw['key']) is not str
        or not key_pattern.fullmatch(raw['key'])
        or TICK not in steps
    ):
        raise ValueError('schedule')
    rhythms = tuple(raw.get('rhythms', RHYTHMS))
    if not rhythms or not set(rhythms) <= set(RHYTHMS) or type(raw.get('switch', False)) is not bool:
        raise ValueError('schedule')
    if raw.get('switch') and 'schalten' not in steps:
        raise ValueError('schedule')
    if type(raw.get('paid', False)) is not bool:
        raise ValueError('schedule')
    return Schedule(
        raw['key'],
        _text(raw, 'title', 80),
        _text(raw, 'how', 300),
        _text(raw, 'page', 60),
        _text(raw, 'done', 30, Schedule.done),
        rhythms,
        raw.get('switch', False),
        raw.get('paid', False),
    )


def specs(raw, commands, key_pattern):
    """``{id: Spec}`` of the registration's ``runs``; ``ValueError`` when something does not fit."""
    if type(raw) not in (list, tuple) or not 0 < len(raw) <= 16:
        raise ValueError('runs')
    found = {}
    named = {item['id']: item for item in raw if type(item) is dict and type(item.get('id')) is str}
    for item in raw:
        if type(item) is dict and 'shares' in item:
            place = named.get(item['shares']) if type(item['shares']) is str else None
            if place is None or 'shares' in place:
                raise ValueError('runs')
            item = {**{key: place[key] for key in _LIMITS if key in place}, **item}
        if (
            type(item) is not dict
            or not {'id', 'command', 'steps'} <= item.keys()
            or not item.keys()
            <= {'id', 'command', 'steps', 'seconds', 'again', 'late', 'cancelled', 'schedule', 'shares'}
            or type(item['id']) is not str
            or not key_pattern.fullmatch(item['id'])
            or item['id'] in found
            or type(item['command']) is not str
            or item['command'] not in commands
            or commands[item['command']].chat
            or type(item['steps']) is not dict
            or not 0 < len(item['steps']) <= 12
        ):
            raise ValueError('runs')
        steps = {}
        for name, step in item['steps'].items():
            if (
                type(name) is not str
                or not _STEP.fullmatch(name)
                or name in RESERVED
                or type(step) is not dict
                or not {'run'} <= step.keys() <= {'run', 'input', *_FLAGS}
                or not asyncio.iscoroutinefunction(step['run'])
                or any(type(step.get(flag, False)) is not bool for flag in _FLAGS)
            ):
                raise ValueError('runs')
            given = schema.checked(step.get('input', {'type': 'object'}))
            if given['type'] != 'object':
                raise ValueError('runs')
            steps[name] = Step(
                given,
                step['run'],
                alone=step.get('alone', False),
                keeps=step.get('keeps', False),
                stays=step.get('stays', False),
                project=step.get('project', True),
                offline=step.get('offline', False),
            )
        seconds = item.get('seconds', 90)
        if type(seconds) is not int or not 1 <= seconds <= 1800:
            raise ValueError('runs')
        schedule = _schedule(item['schedule'], key_pattern, steps) if 'schedule' in item else None
        found[item['id']] = Spec(
            item['id'],
            item['command'],
            MappingProxyType(steps),
            seconds,
            _text(item, 'again', 200, Spec.again),
            _text(item, 'late', 200, Spec.late),
            _text(item, 'cancelled', 200, Spec.cancelled),
            schedule,
            item.get('shares', item['id']),
        )
    return MappingProxyType(found)


def day_of(seconds):
    """The day of a time as ``2026-12-15``, local time."""
    return datetime.fromtimestamp(seconds).date().isoformat()


def _day(text):
    try:
        return date.fromisoformat(text) if isinstance(text, str) and _DAY.match(text) else None
    except ValueError:
        return None


def state_of(value):
    """``(an, rhythmus, zuletzt)`` of a stored value of a scheduled run; whatever is not understood counts as off and
    never done (``rhythmus`` None when it is none of ``RHYTHMS``)."""
    if not isinstance(value, dict):
        return False, None, None
    rhythm, last = value.get('rhythmus'), value.get('zuletzt')
    rhythm = rhythm if rhythm in RHYTHMS else None
    return value.get('an') is True and rhythm is not None, rhythm, last if _day(last) else None


def is_due(value, now):
    """On, and the last run lies before today (``tag``) or before this week's Monday (``woche``, Monday 0:00)."""
    on, rhythm, last = state_of(value)
    if not on:
        return False
    today = datetime.fromtimestamp(now).date()
    since = today if rhythm == 'tag' else today - timedelta(days=today.weekday())
    return last is None or _day(last) < since


def standing_subject(package_id, run, project_id):
    return f'{package_id}:{run}:{project_id}'


_jobs = {}  # (package, run whose slot it is) -> {(owner, package, project): Running}, also across versions


def _job(package_id, spec, step, poll):
    return package_job.Job(
        _jobs.setdefault((package_id, spec.shares), {}),
        seconds=spec.seconds,
        again=spec.again,
        late=spec.late,
        cancelled=spec.cancelled,
        poll=poll,
        keeps=step.keeps,
        stays=step.stays,
    )


def _running(owner, package_id, project_id, run_id):
    return _jobs.get((package_id, run_id), {}).get((owner, package_id, project_id))


POLL = 0.5


class Run:
    """What a step of a package's run gets: who it is for, the package's command within the ticket the run started with,
    the progress line and the person's „Abbrechen“. ``scheduled``: MyAI called it by itself."""

    def __init__(self, store, owner, package_id, project_id, spec, ticket, *, scheduled=False, state=None):
        self.store = store
        self.owner = owner
        self.package_id = package_id
        self.project_id = project_id
        self.spec = spec
        self.ticket = ticket
        self.version = ticket.version
        self.scheduled = scheduled
        self.state = state or package_job.Running()

    @property
    def halt(self):
        return self.state.halt

    def progress(self, phase, step, total):
        self.state.phase, self.state.step, self.state.total = phase, step, total

    def command(self, given):
        """The package's command of this Vorhaben with ``given``; nothing is stored once the permission or the add-on
        changed meanwhile."""
        use = self.store.extensions
        return use.command(
            self.owner, self.package_id, self.project_id, self.ticket.version, self.ticket.command, given,
            ticket=self.ticket,
        )['output']  # fmt: skip

    def still(self):
        """The sentence why this run must not go on (permission withdrawn, add-on changed, data deleted), else None."""
        return self.store.extensions.check_still(self.owner, self.package_id, self.ticket)

    def rows(self):
        """The Vorhaben of this person with this run's schedule value (``Extensions.check_rows``)."""
        return self.store.extensions.check_rows(self.owner, kind=self.spec.id)

    def other(self, run_id):
        """The same Vorhaben with another run of this package (its ticket and command)."""
        ticket = self.store.extensions.check_ticket(self.owner, self.package_id, kind=run_id)
        _package, registration = self.store.extensions._current(self.package_id, ticket.version)
        return Run(
            self.store, self.owner, self.package_id, self.project_id, registration.runs[run_id], ticket,
            scheduled=self.scheduled, state=self.state,
        )  # fmt: skip

    def _subject(self):
        return standing_subject(self.package_id, self.spec.id, self.project_id)

    def allow_standing(self):
        """The person's yes to this run going by itself on this device; its sign for the stored value."""
        return data_budget.allow_standing(self.owner, self._subject())

    def end_standing(self):
        data_budget.end_standing(self.owner, self._subject())

    def here(self, token):
        """Whether the yes stored in the Vorhaben (``token``) was given on this device."""
        return bool(token) and data_budget.standing(self.owner, self._subject()) == token


def _open(store, owner, package_id, project_id, run_id, step_name, version):
    """Everything checked before a step runs: the package's run and step, permission, version and Vorhaben."""
    from myai.app.packages.extensions import ExtensionError, _works_in

    use = store.extensions
    ticket = use.check_ticket(owner, package_id, kind=run_id)
    if version is not None and ticket.version != version:
        raise package_job.Failed('Diese Erweiterung wurde geändert. Bitte öffne die Ansicht neu.', 409)
    _package, registration = use._current(package_id, ticket.version)
    spec = registration.runs[run_id]
    step = spec.steps.get(step_name)
    if step is None:
        raise ExtensionError(404, 'Diese Erweiterung kann das nicht.')
    if step.project != (project_id is not None):
        raise ExtensionError(404, 'Diesen Lauf gibt es hier nicht.')
    if project_id is not None and not _works_in(owner, project_id, package_id):
        raise ExtensionError(404, 'Dieses Projekt gibt es nicht.')
    return ticket, spec, step


def stand(owner, package_id, project_id, run_id):
    """``{'lauf': bool, 'phase', 'schritt', 'von'}``: where the run going on is."""
    state = _running(owner, package_id, project_id, run_id)
    if state is None:
        return {'lauf': False}
    return {'lauf': True, 'phase': state.phase, 'schritt': state.step, 'von': state.total}


def cancel(owner, package_id, project_id, run_id):
    state = _running(owner, package_id, project_id, run_id)
    if state is not None:
        state.cancel()
    return {'abgebrochen': state is not None}


async def call(
    store, owner, package_id, project_id, run_id, step_name, given, *, version=None, disconnected=None, scheduled=False
):
    """One step of a package's run, supervised. Raises ``package_job.Failed``, ``ExtensionError``, ``upkeep.Stopped`` and
    ``upkeep.TooSoon``."""
    from myai.app.packages.extensions import ExtensionError
    from myai.assistant_context import WEB_DISABLED, web_enabled_for

    if step_name == 'stand':
        return stand(owner, package_id, project_id, run_id)
    if step_name == 'abbrechen':
        return cancel(owner, package_id, project_id, run_id)
    ticket, spec, step = await asyncio.to_thread(
        _open, store, owner, package_id, project_id, run_id, step_name, version
    )
    if not schema.fits(step.input, given):
        raise ExtensionError(400, 'Die Angaben passen nicht: ' + schema.misfit(step.input, given))
    if step.alone and not step.offline and not await asyncio.to_thread(web_enabled_for, owner):
        if scheduled:
            return {'angehalten': WEB_DISABLED}
        raise package_job.Failed(WEB_DISABLED, 409)

    async def work(state):
        run = Run(store, owner, package_id, project_id, spec, ticket, scheduled=scheduled, state=state)
        output = await step.run(run, given)
        if not isinstance(output, dict):
            raise package_job.Failed('Die Erweiterung konnte das nicht ausführen.')
        return output

    try:
        if not step.alone:
            try:
                return await asyncio.wait_for(work(package_job.Running()), STEP_SECONDS)
            except TimeoutError:
                raise package_job.Failed(spec.late, 504) from None
        job = _job(package_id, spec, step, POLL)
        return await job.run(
            (owner, package_id, project_id),
            work,
            still=lambda: store.extensions.check_still(owner, package_id, ticket),
            disconnected=disconnected,
        )
    except PermissionError as exc:
        raise ExtensionError(403, str(exc)) from None


class Kind:
    """The schedule of every package's runs (``upkeep.runner``): every Vorhaben whose run is on and due, whose yes (if
    it needs one) was given on this device and that does not wait for the person."""

    name = NAME
    gap = GAP

    def __init__(self):
        self.store = None

    def _rows(self, owner=None):
        """``(run id, row)`` of every Vorhaben with a scheduled run of an installed package."""
        use = self.store.extensions
        for package_id in list(self.store.offers):
            try:
                _package, registration = use._current(package_id)
            except Exception:  # noqa: BLE001, S112 - not installed or not usable: it has no runs
                continue
            for spec in registration.runs.values():
                if spec.schedule is not None:
                    for row in use.check_rows(owner, kind=spec.id, package_id=package_id):
                        yield spec, row

    def due(self, now, owner_exists=None):
        """(owner, (package id, run id, project id)) of every Vorhaben whose run is due."""
        if self.store is None:
            return []
        try:
            found = []
            for spec, row in self._rows():
                value = row['value']
                if not is_due(value, now) or value.get('s'):
                    continue
                consent = value.get('z')
                if spec.schedule.paid or isinstance(consent, dict):
                    # What costs money goes by itself only where the person said yes on this device.
                    sign = consent.get('g') if isinstance(consent, dict) else None
                    subject = standing_subject(row['package'], spec.id, row['project'])
                    if not sign or data_budget.standing(row['owner'], subject) != sign:
                        continue
                if owner_exists is None or owner_exists(row['owner']):
                    found.append((row['owner'], (row['package'], spec.id, row['project'])))
            return found
        except Exception:  # noqa: BLE001 - the other texts are looked at all the same
            logger.warning('Die Läufe konnten diesmal nicht gelesen werden.', exc_info=True)
            return []

    async def look(self, owner, subject, app, forced):
        package_id, run_id, project_id = subject
        return await call(self.store, owner, package_id, project_id, run_id, TICK, {}, scheduled=not forced)

    def lines(self, owner):
        """What „Automationen“ shows: a line for every Vorhaben of the person with a run switched on, and with a run
        „Automationen“ can switch on."""
        out = []
        if self.store is None:
            return out
        for spec, row in self._rows(owner):
            plan = spec.schedule
            on, rhythm, last = state_of(row['value'])
            if not (on or plan.switch):
                continue
            out.append(
                {
                    'package': row['package'],
                    'run': spec.id,
                    'project': row['project'],
                    'name': row['name'],
                    'version': row['version'],
                    'an': on,
                    'rhythmus': rhythm,
                    'zuletzt': last,
                    'grund': str(row['value'].get('s') or '')[:300] if isinstance(row['value'], dict) else '',
                    'title': plan.title,
                    'how': plan.how,
                    'page': plan.page,
                    'done': plan.done,
                    'rhythmen': list(plan.rhythms),
                    'schalten': plan.switch,
                    'bezahlt': plan.paid,
                }
            )
        return out


kind = Kind()
upkeep.runner.add(kind)


def attach(store):
    """The package store of the running server (``app.state.packages``): what the schedule reads and calls."""
    kind.store = store
