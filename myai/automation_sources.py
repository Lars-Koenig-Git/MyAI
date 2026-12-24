"""Where an automation may look: what its runs may use, which rights that needs, and whether anything changed there.

The chosen places are a limit, not only a wish: ``open_tools`` names the tools of a run, and everything else is neither
offered nor run (``myai.specialists.allowed_tools``, and ``refusal`` at every single call). Chosen pages stay with
``myai.web_sites``. ``missing_right`` says before anything is read whether the person or the personality still allows
every chosen place.

Whether a place was looked at says ``Evidence``: MyAI's own tools note there what they really read. What an answer names
as its source, the title of a page or a mere search hit is no proof.

„Nur Neues“ without a model: has anything changed where an automation looks?

Assistants review (3.12.), list 1 no. 5: frequent checks must cost almost
nothing. Before an automation with „Nur Neues“ asks the model, MyAI takes a
fingerprint of every place it looks: the inbox (the newest messages), the
watched pages (their readable text), the calendar with tasks, the documents.
When the fingerprint equals the one of the last finished run, the run ends
with „Nichts Neues“ and no model is asked. Mailbox and calendar
count for at most one calendar day, a calendar automation running several
times a day and
„Jetzt ausführen“ always ask the model.

Only places MyAI can read itself count. A web search, thorough research, a
skill or an automation without own places always goes to the model, as does
any place that cannot be read just now: news must never be lost.
"""

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import logging
import re
from urllib.parse import urlsplit

from fastapi import HTTPException
from sqlalchemy import or_

import myai.base.database as _database
from myai.base.database import CalendarCal, CalendarEvent, Document, EmailAccount, Note
from myai.engine.user_time import resolve_user_timezone

logger = logging.getLogger(__name__)
INBOX_DEPTH = 20
# The tools of the automation run going on here; nothing is open in a run that named none.
tools = ContextVar('myai_automation_tools', default=frozenset())
# The one mailbox the automation running here may read (EmailAccount.id); '' = every connected one.
mailbox = ContextVar('myai_automation_mailbox', default='')
# In every run: what MyAI remembers of the person (named in the preview, ``personal``) and helpers, which have only the web.
_ALWAYS = frozenset({'manage_memory', 'delegate_task'})
_WEB = frozenset({'web_search', 'web_fetch', 'search_literature', 'plan_literature_review'})
# Which tools a chosen place opens, and what the person calls it.
_PLACES = {
    'mail': (('manage_mail',), 'Mails'),
    # Notes are documents; the to-dos belong to the calendar.
    'documents': (('manage_documents',), 'Dokumente und Notizen'),
    'calendar': (('manage_calendar', 'manage_todos'), 'Kalender und Aufgaben'),
}


@dataclass
class Evidence:
    """What MyAI itself read during one run."""

    # When the last run began that looked everywhere with success; the mailbox has to be seen back to then.
    since: datetime | None = None
    pages: set = field(default_factory=set)
    mail: bool = False

    def saved(self):
        return json.dumps({'pages': sorted(self.pages), 'mail': self.mail})

    @classmethod
    def load(cls, text):
        kept = json.loads(text or '{}')
        return cls(pages=set(kept.get('pages', ())), mail=kept.get('mail') is True)


evidence = ContextVar('myai_automation_evidence', default=None)


def page_read(*addresses):
    """A page was opened and its text read (``web_access.execute_fetch``), by the run itself or by its helper."""
    if (seen := evidence.get()) is not None:
        seen.pages.update(addresses)


@dataclass(frozen=True)
class Problem:
    """Something a run would lack, in the person's words together with the way to fix it."""

    about: str  # model, persona, skill, web, mail, documents, calendar or output
    text: str
    blocks: bool = True  # the run would not look anywhere; otherwise it runs with a gap
    refuses: bool = False  # a choice that does not exist: the automation is not saved like this

    def view(self):
        return {'about': self.about, 'text': self.text, 'blocks': self.blocks}


CHANGE = 'Ändern lässt es sich in der Automation unter „Wo nachsehen“.'
NO_WORK = (
    'Eine Automation startet keine weiteren Aufträge im Hintergrund: Sie liefen ohne ihre Grenzen weiter, auch wenn du '
    'die Automation stoppst. Erledige es in diesem Durchgang.'
)
MAIL_NEEDED = (
    'Für Mails braucht es ein verbundenes Postfach, das dem Chatmodell folgt. '
    'Bitte unter Mail einrichten oder „In deinen Mails“ abwählen.'
)


def _sites(item):
    return [site for site in (item.get('sites') or '').split('\n') if site]


def _own(item):
    return [source for source in (item.get('sources') or '').split(',') if source in _PLACES]


def places(item):
    """The person's own places this automation looks into, as the person calls them."""
    return [_PLACES[source][1] for source in _own(item)]


def open_tools(item):
    """The tools a run of this automation may use at all; the person's rights only ever take away from them."""
    chosen = set(_ALWAYS)
    if item.get('research') != 'off':
        chosen |= _WEB
    for source in _own(item):
        chosen.update(_PLACES[source][0])
    return frozenset(chosen)


def _running():
    from myai.schedules import running

    return bool(running.get())


def only_mailbox(account_id):
    """Whether the automation running here may read this mailbox (``mail_tool`` asks for each one)."""
    chosen = mailbox.get() if _running() else ''
    return not chosen or account_id == chosen


def narrowed(allowed):
    """Of these tools those the automation running here may use; outside of one all of them."""
    return allowed & tools.get() if _running() else allowed


def refusal(tool):
    """The tool result for what the running automation may not use; None when its places are not the reason."""
    if not _running() or tool in tools.get():
        return None
    if tool == 'start_work':
        text = NO_WORK
    elif tool in _WEB:
        text = f'Diese Automation darf nicht ins Web. {CHANGE}'
    elif name := next((name for names, name in _PLACES.values() if tool in names), ''):
        text = f'Diese Automation darf hier nicht nachsehen oder ändern: {name}. {CHANGE}'
    else:
        text = 'Das geht in einer Automation nicht.'
    return {'error': f'{text} Nichts ausgeführt.', 'exit_code': 1, 'blocked': True}


def instruction():
    """What the model is told about the places of the automation running here, or ''."""
    if not _running():
        return ''
    chosen = tools.get()
    places = [name for names, name in _PLACES.values() if chosen.issuperset(names)] + ['Web'] * bool(chosen & _WEB)
    where = (
        f'Diese Automation darf nur hier nachsehen: {", ".join(places)}.'
        if places
        else (
            'Diese Automation darf nirgends nachsehen, weder im Web noch in Mails, Dokumenten, Kalender oder Aufgaben.'
        )
    )
    if 'manage_mail' in chosen:
        where += (
            ' Such in den Mails zuerst einmal mit search ganz ohne query, sender, unread und since: Nur so gilt das '
            'Postfach als geprüft. Danach kannst du genauer suchen.'
        )
    return f'{where} Braucht der Auftrag mehr, sag das kurz. {CHANGE}'


def personal(owner):
    """What of the person goes along with every run besides the chosen places, for the preview."""
    from myai import about_me
    from myai.assistant import _owner_preferences

    remembered = _owner_preferences(owner).get('memory_enabled') is not False
    told = about_me.chat_messages(owner, None, in_project=False, memories=remembered, learned=remembered)
    return ['deine Erinnerungen'] * remembered + ['deine Angaben über dich'] * bool(told)


def missing_right(item, documents_allowed=True):
    """Why this run may not look at every chosen place, as one sentence for the person; '' when it may.

    The one check before MyAI reads anything itself and before the model is asked. It only ever stops a run and never
    opens anything.
    """
    return next((problem.text for problem in missing_rights(item, documents_allowed) if problem.blocks), '')


def missing_rights(item, documents_allowed=True):
    """Everything the chosen places lack, at most one ``Problem`` for each, with the personality's rights in force
    (``persona_rights.current``). Only settings are read, no place."""
    found = [_web_problem(item)] if item.get('research') != 'off' else []
    found += [_own_problem(item['owner'], source, documents_allowed) for source in _own(item)]
    return [problem for problem in found if problem]


def _web_problem(item):
    from myai import persona_rights
    from myai.assistant_context import WEB_DISABLED, web_enabled_for
    from myai.search_settings import search_available, search_setup_message

    owner, deep, sites = item['owner'], item.get('research') == 'deep', _sites(item)
    # Without chosen pages the automation may do without the web; the person decides that, not MyAI.
    free = not deep and not sites
    otherwise = ' Oder nimm das Web in der Automation unter „Wo nachsehen“ heraus.' if free else ''
    if not web_enabled_for(owner):
        return Problem('web', WEB_DISABLED + otherwise)
    if not persona_rights.allows('web'):
        return Problem('web', persona_rights.sentence('web') + otherwise)
    if (deep or free) and not search_available(owner):
        # Thorough research cannot begin without a search; an ordinary task still answers, without the web.
        text = f'MyAI kann noch nicht im Web suchen. {search_setup_message(owner)}{otherwise}'
        return Problem('web', text, blocks=deep)
    return None


def _own_problem(owner, source, documents_allowed):
    from myai import persona_rights
    from myai.context_preferences import blocked_tools
    from myai.mail_accounts import MAIL_READING_OFF
    from myai.mail_tool import available

    names, label = _PLACES[source]
    mail = source == 'mail'
    for tool in names:
        if tool in blocked_tools(owner):
            if text := persona_rights.missing(tool):
                return Problem(source, text)
            return Problem(
                source,
                MAIL_READING_OFF
                if mail
                else f'MyAI darf hier gerade nicht nachsehen: {label}. Ändern unter Einstellungen → Protokoll und Rechte.',
                refuses=mail,
            )
    if source == 'documents' and not documents_allowed:
        return Problem(source, 'Dein Konto darf keine Dokumente nutzen.')
    if mail and not available(owner):
        return Problem(source, MAIL_NEEDED, refuses=True)
    return None


def reads(item, problems):
    """Every place a run would look at, by name, and whether it can: for „Prüfen (ohne zu starten)“."""
    from myai.mail_followup import mailboxes

    closed = {problem.about for problem in problems}
    if item['kind'] == 'reply_check':
        sources, web = ['mail'], []
    else:
        sources, web = _own(item), []
        if item['research'] != 'off':
            web = [_site_name(site) for site in _sites(item)] or ['Im ganzen Web']
    shown = [{'name': name, 'open': 'web' not in closed} for name in web]
    for source in sources:
        name = _PLACES[source][1]
        chosen = item.get('mailbox_id') or ''
        boxes = [box for account, box in mailboxes(item['owner']) if not chosen or account == chosen]
        if source == 'mail' and boxes:
            name += f' ({", ".join(boxes)})'
        shown.append({'name': name, 'open': source not in closed})
    return shown


def checkable(item):
    """Every place of this automation can be read without the model."""
    if not item.get('only_new') or item.get('skill'):
        return False
    research = item.get('research') or 'web'
    sites, sources = _sites(item), _own(item)
    if research == 'deep' or not (sites or sources):
        return False
    # A calendar automation that runs more than once a day is about "now": the model always looks.
    if 'calendar' in sources and item.get('repeat') == 'hourly':
        return False
    # A plain host means "search on this site": only whole page addresses can be read directly.
    return research == 'off' or (bool(sites) and all(site.startswith('https://') for site in sites))


async def source_mark(item, missing=None):
    """The fingerprint of all places, or None when the model has to look.

    ``missing`` is asked again right before each place: a right taken away meanwhile ends the reading there."""
    if not checkable(item):
        return None
    missing = missing or (lambda: missing_right(item))
    parts, sources = {}, _own(item)
    if 'mail' in sources or 'calendar' in sources:
        # "Today" moves on: a mailbox or calendar result is saved for at most one calendar day.
        zone = resolve_user_timezone(item['timezone_name'])
        parts['day'] = datetime.now(timezone.utc).astimezone(zone).date().isoformat()
    for place in [*_sites(item), *sources]:
        if await asyncio.to_thread(missing):
            return None
        try:
            parts[place] = await _fingerprint(item, place)
        except Exception:  # noqa: BLE001 - whatever fails, the model looks itself
            logger.debug('Quelle ließ sich nicht ohne Modell prüfen.', exc_info=True)
            return None
        if parts[place] is None:
            return None
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


async def _fingerprint(item, place):
    from myai.web_access import page_digest
    from myai.web_sites import run_sites

    owner = item['owner']
    if place == 'mail':
        return await _inbox(owner, item.get('mailbox_id') or '')
    if place == 'calendar':
        return await asyncio.to_thread(_calendar, owner)
    if place == 'documents':
        return await asyncio.to_thread(_documents, owner, item.get('document_id'))
    return await asyncio.to_thread(page_digest, owner, place, run_sites(_sites(item)))


def coverage(item, meta, seen):
    """The places the person chose for this run, and those of them it did not read, both as plain names.

    Chosen places are required, also the free web when MyAI could not get there at all; whether it needs a look there
    the model decides. Memories and earlier chats are extras: missing them is no gap. Read means that MyAI itself
    (``seen``, the run's ``Evidence``) or a step of this answer looked there and reached all of it, never what the
    answer says about itself.
    """
    sites = _sites(item) if item.get('research') != 'off' else []
    steps = [step for step in (meta.get('tool_events') or ()) if isinstance(step, dict)]
    own = _own(item)
    chosen = [_site_name(site) for site in sites] + places(item)
    missed = [_site_name(site) for site in sites if not _site_read(site, seen.pages)]
    missed += [_PLACES[source][1] for source in own if not _own_read(source, steps, seen)]
    if item.get('research') == 'web' and not sites and not _web_reached(item['owner'], steps):
        chosen, missed = ['Web', *chosen], ['Web', *missed]
    return chosen, missed


def _own_read(source, steps, seen):
    """A step looked into the place without changing it and reached all of it."""
    from myai.engine.kept_steps import reads_only

    if source == 'mail':
        # One opened mail or a search for something is not the mailbox (mail_tool._search says when it was seen).
        return seen.mail
    return any(
        step.get('exit_code') == 0
        and step.get('tool') in _PLACES[source][0]
        and not step.get('partial')
        and reads_only(step['tool'], step.get('call') or step.get('command'))
        for step in steps
    )


def _web_reached(owner, steps):
    """The free web answered this run, or the run did not need it although it could have had it."""
    from myai.assistant_context import web_enabled_for
    from myai.search_settings import search_available

    tried = [step for step in steps if step.get('tool') in _WEB or step.get('tool') == 'delegate_task']
    if tried:
        return any(step.get('exit_code') == 0 for step in tried)
    return web_enabled_for(owner) and search_available(owner)


def _site_name(site):
    return re.sub(r'^https?://', '', site, flags=re.IGNORECASE).rstrip('/')


def _site_read(site, pages):
    """Exactly this page was opened, or for a whole site any page of it."""
    from myai.web_addresses import page_key
    from myai.web_sites import covers

    def exact(address):
        return page_key(address), urlsplit(address).port

    if '://' in site:
        return any(exact(site) == exact(page) for page in pages)
    return any(covers(site, page) for page in pages)


def _digest(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


async def _inbox(owner, chosen=''):
    """The newest inbox messages of every mailbox, or of the one chosen; None while reading is off or a mailbox does
    not answer."""
    from myai.mail_accounts import _ACCOUNT_ID, mail_reading_allowed, message_page
    from myai.mail_search import Filters

    with _database.SessionLocal() as db:
        accounts = sorted(
            row.id
            for row in db.query(EmailAccount)
            .filter_by(owner=owner, enabled=True)
            .filter(EmailAccount.id.like('mail-%'))
            if _ACCOUNT_ID.fullmatch(row.id) and (not chosen or row.id == chosen)
        )
    if not accounts:
        return None
    seen = []
    for account_id in accounts:
        if not await asyncio.to_thread(mail_reading_allowed, owner):
            return None
        try:
            rows, _ = await message_page(owner, account_id, Filters(folder='inbox'), INBOX_DEPTH)
        except (HTTPException, OSError):
            return None
        seen.append([account_id, sorted(str(row.get('id')) for row in rows)])
    return _digest(seen)


def _calendar(owner):
    """Events and tasks as they are; written notes are not looked at, they belong to the documents."""
    from myai.engine.tools.notes import task_rows
    from myai.legacy_notes import ALIAS

    with _database.SessionLocal() as db:
        events = (
            db.query(CalendarEvent)
            .join(CalendarCal, CalendarCal.id == CalendarEvent.calendar_id)
            .filter(CalendarCal.owner == owner)
            .all()
        )
        kind = or_(Note.note_type.is_(None), Note.note_type != ALIAS)
        tasks = db.query(Note).filter(Note.owner == owner, kind, task_rows()).all()
        return _digest(
            [
                sorted(
                    [
                        event.uid,
                        event.calendar_id,
                        event.summary,
                        event.location,
                        event.description,
                        event.dtstart,
                        event.dtend,
                        event.all_day,
                        event.rrule,
                        event.recurrence_exdates,
                        event.status,
                    ]
                    for event in events
                ),
                _tasks(tasks),
            ]
        )


def _tasks(notes):
    return sorted(
        [note.id, note.title, note.content, note.items, note.board_status, note.due_date, note.archived]
        for note in notes
    )


def _documents(owner, own_document):
    """Documents; the automation's own result document does not count as news."""
    with _database.SessionLocal() as db:
        documents = (
            db.query(Document.id, Document.title, Document.updated_at)
            .filter(Document.owner == owner, Document.is_active.is_(True))
            .all()
        )
        return _digest(sorted([row.id, row.title, row.updated_at] for row in documents if row.id != own_document))
