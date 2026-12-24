"""Projektlage (AF3), since O1 Paket 2 part C of the project sheet: „Von MyAI gepflegt“.

Every answer in a project chat gets a short text about the project: what it is about and its topics, its files and
chats with one line each (kept by MyAI, myai.project_sheet), the next appointments, open to-dos and the mails opened
in this chat. The lists are read from the stored data on every use; the lines come from the sheet, and where MyAI
wrote none yet the list shows what the Projektlage showed before (a note's beginning, a document's change date).
The text is at most ``project_sheet.budget`` long (about half a page, less when the person's own part is long) and
is exactly the text the tab „Wissen“ shows as „Was MyAI mitbekommt“. It goes to the model as untrusted source data,
never as an instruction.

Mails: only mails the person opened in this chat, only sender and subject, and only while MyAI may
read mails and mail follows the chat model. An excerpt of the mail text is a second switch per project, off at
first. The opened mails are remembered in ``project_chat_mails`` (reference, sender, subject, date, and the
excerpt only while its switch is on); switching „Mails lesen“ off deletes them. The excerpt switch lives with
the other rights in the owner's preferences (``myai_project_mail_excerpts``: list of project ids) and, like
them, stays on this device. Switching „Mails lesen“ off also clears that list: allowing again needs a new yes.

Rights of the other areas: with „Gar nicht“ for the calendar, the to-dos or the documents (notes are documents)
that part neither goes to the model nor stands in the text; the tab says in one line which part is off.

Literature (Literatur 3): the text has one line with the number of works in the project's collection, never
a title or a name; that line follows the right for documents.
"""

from datetime import datetime, timedelta, timezone
import re
from uuid import uuid4

from myai import literature_collection
from myai.base.database import (
    CalendarEvent,
    Document,
    Note,
    Project,
    ProjectChatMail,
    ProjectEvent,
    Session,
    SessionLocal,
)

MAX_CHARS = 1500
EXCERPT_CHARS = 160
EXCERPTS = 'myai_project_mail_excerpts'
MAX_STORED_MAILS = 20
MAX_LINKED_EVENTS = 200
_DAYS_AHEAD = 90
_LABEL = 'Projektblatt'
_WEEKDAYS = ('Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So')
_OPEN = ('todo', 'doing')
_ID = re.compile(r'[A-Za-z0-9_.@:+=/-]{1,250}\Z')
RIGHT_OFF = (
    'MyAI darf deine Mails gerade nicht lesen. Darum merkt es sich hier keine Mails. '
    'Ändern kannst du das im Mailbereich unter ⋯ → „Was darf MyAI?“.'
)
OWN_MODEL = (
    'Für Mails ist ein eigenes Modell gewählt (Einstellungen → Modelle). Darum bekommt das Chatmodell hier keine Mails.'
)
# The parts of the overview that follow an area's right: (lists of the tab, the chat tool the right switches, name).
_AREAS = (
    # The literature collection is filed with the documents: only its size is ever in the text.
    (('notes', 'documents', 'literature'), 'manage_documents', 'Notizen und Dokumente'),
    (('events',), 'manage_calendar', 'Termine'),
    (('tasks',), 'manage_todos', 'Aufgaben'),
)
NO_DOCUMENTS = 'Notizen und Dokumente sind für dein Konto nicht freigegeben.'


def _clip(value, limit):
    text = ' '.join(str(value or '').split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + '…'


def mail_state(owner):
    """(allowed, why not): may mails opened in a chat be kept and go into the overview?"""
    from fastapi import HTTPException

    from myai import mail_model
    from myai.mail_accounts import mail_reading_allowed

    if not owner or not mail_reading_allowed(owner):
        return False, RIGHT_OFF
    try:
        source = mail_model._source(owner)
    except HTTPException:
        return False, OWN_MODEL
    if source in (mail_model._DEVICE, mail_model._ROLE):
        # Mail was kept away from the chat model on purpose; the overview goes to the chat model.
        return False, OWN_MODEL
    return True, ''


def areas_off(owner, documents_permitted=True):
    """(lists that stay out of the overview, one plain line for the tab; '' when everything may go in).

    An area set to „Gar nicht“ (the same rights the chat tools follow) is not handed to the model here either;
    „Nur lesen“ and „Fragt beim ersten Mal“ may be read. Without the account's document privilege the notes and
    documents are not even listed.
    """
    from myai.context_preferences import blocked_tools

    blocked = blocked_tools(owner)
    keys, names = set(), []
    for lists, tool, name in _AREAS:
        if tool == 'manage_documents' and not documents_permitted:
            keys.update(lists)
        elif tool in blocked:
            keys.update(lists)
            names.append(name)
    lines = []
    if names:
        listed = names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' und ' + names[-1]
        lines.append(
            f'Nicht im Text oben: {listed}. Das darf MyAI gerade gar nicht nutzen. '
            'Ändern kannst du das unter Einstellungen → Protokoll und Rechte.'
        )
    if not documents_permitted:
        lines.append(NO_DOCUMENTS)
    return keys, ' '.join(lines)


def _has_tables(db):
    """Some callers hold a database that was made before these tables (their own transaction, never ours)."""
    from sqlalchemy import inspect

    inspector = inspect(db.connection())
    return inspector.has_table(ProjectChatMail.__tablename__) and inspector.has_table(ProjectEvent.__tablename__)


def _excerpt_projects(owner):
    from myai.assistant import _owner_preferences

    value = _owner_preferences(owner).get(EXCERPTS)
    return {item for item in value if isinstance(item, str)} if isinstance(value, list) else set()


def excerpts_enabled(owner, project_id):
    return project_id in _excerpt_projects(owner)


def set_excerpts(owner, project_id, enabled, *, db=None):
    """The project's second switch. Off also deletes every stored excerpt that no switch covers any more.

    ``db``: the caller's open transaction (device sync); without it the deletion runs in its own.
    """
    from myai.api.prefs_routes import _update_for_user
    from myai.assistant import _lock

    def change(prefs):
        current = prefs.get(EXCERPTS)
        chosen = {item for item in current if isinstance(item, str)} if isinstance(current, list) else set()
        chosen.add(project_id) if enabled else chosen.discard(project_id)
        if chosen:
            prefs[EXCERPTS] = sorted(chosen)
        else:
            prefs.pop(EXCERPTS, None)

    if enabled or project_id in _excerpt_projects(owner):
        with _lock:
            _update_for_user(owner, change, inherit_legacy=False)
    if enabled:
        return
    if db is not None:
        prune_excerpts(db, owner)
        return
    with SessionLocal.begin() as own:
        prune_excerpts(own, owner)


def prune_excerpts(db, owner):
    """Delete every stored excerpt that no switch covers any more (in the caller's transaction).

    An excerpt may stay only while its chat is in a project whose excerpt switch is on. Called when a switch
    goes off, when a chat changes or leaves its project, when a project goes, and before the tab reads.
    """
    if not owner or not _has_tables(db):
        return
    kept = _excerpt_projects(owner)
    stale = db.query(ProjectChatMail).filter(ProjectChatMail.owner == owner, ProjectChatMail.excerpt.is_not(None))
    if kept:
        names = db.query(Project.name).filter(Project.owner == owner, Project.id.in_(kept))
        covered = db.query(Session.id).filter(Session.owner == owner, Session.folder.in_(names))
        stale = stale.filter(ProjectChatMail.session_id.not_in(covered))
    stale.update({ProjectChatMail.excerpt: None}, synchronize_session=False)


def _project_mails(db, owner, project):
    chats = db.query(Session.id).filter(Session.owner == owner, Session.folder == project.name)
    return db.query(ProjectChatMail).filter(ProjectChatMail.owner == owner, ProjectChatMail.session_id.in_(chats))


def chat_project(db, owner, session_id):
    """The project row of the owner's chat, or None."""
    from myai.project_items import chat_project as project_id_of

    project_id = project_id_of(db, owner, session_id)
    return db.get(Project, project_id) if project_id else None


def _sender(message):
    name = str(message.get('from_name') or '').strip()
    if not name:
        name = re.sub(r'<[^>]*>', '', str(message.get('from') or '')).replace('"', '').strip()
    return _clip(name or message.get('from') or 'Unbekannt', 120)


def _excerpt(message):
    return _clip(message.get('body'), EXCERPT_CHARS) or None


def may_remember_mail(owner, session_id):
    """Is this the owner's chat of a project, and may MyAI read mails for the chat model? (before any mailbox read)"""
    if not owner or not isinstance(session_id, str) or not _ID.fullmatch(session_id) or not mail_state(owner)[0]:
        return False
    with SessionLocal() as db:
        return chat_project(db, owner, session_id) is not None


def record_opened_mail(owner, session_id, account_id, message_id, message):
    """Remember a mail the person just opened in a project chat. Does nothing without the right or a project."""
    if not owner or not isinstance(session_id, str) or not _ID.fullmatch(session_id):
        return False
    if not _ID.fullmatch(str(account_id or '')) or not _ID.fullmatch(str(message_id or '')):
        return False
    if not mail_state(owner)[0]:
        return False
    with SessionLocal.begin() as db:
        project = chat_project(db, owner, session_id)
        if project is None:
            return False
        row = (
            db.query(ProjectChatMail)
            .filter_by(owner=owner, session_id=session_id, account_id=account_id, message_id=message_id)
            .one_or_none()
        )
        if row is None:
            row = ProjectChatMail(
                id=str(uuid4()), owner=owner, session_id=session_id, account_id=account_id, message_id=message_id
            )
            db.add(row)
        row.sender = _sender(message)
        row.subject = _clip(message.get('subject'), 200)
        row.received = _clip(message.get('received') or message.get('date'), 40)
        row.excerpt = _excerpt(message) if excerpts_enabled(owner, project.id) else None
        row.opened_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.flush()
        old = (
            db.query(ProjectChatMail)
            .filter_by(owner=owner, session_id=session_id)
            .order_by(ProjectChatMail.opened_at.desc(), ProjectChatMail.id)
            .offset(MAX_STORED_MAILS)
            .all()
        )
        for extra in old:
            db.delete(extra)
        # A chat deleted without its rows (a bulk delete) leaves nothing behind.
        db.query(ProjectChatMail).filter(ProjectChatMail.session_id.not_in(db.query(Session.id))).delete(
            synchronize_session=False
        )
        prune_excerpts(db, owner)
    return True


def forget_mails(owner):
    """„Mails lesen“ was switched off: the remembered mails go, and so does every project's excerpt switch.

    Allowing mails again later starts without excerpts; they need a new yes per project.
    """
    from myai.api.prefs_routes import _update_for_user
    from myai.assistant import _lock

    with SessionLocal.begin() as db:
        db.query(ProjectChatMail).filter_by(owner=owner).delete(synchronize_session=False)
    if _excerpt_projects(owner):
        with _lock:
            _update_for_user(owner, lambda prefs: prefs.pop(EXCERPTS, None), inherit_legacy=False)


def forget_chat(db, owner, session_id):
    """A chat deleted without its rows (device sync deletes it in one statement) leaves no mails behind."""
    if _has_tables(db):
        db.query(ProjectChatMail).filter_by(owner=owner, session_id=session_id).delete(synchronize_session=False)


def forget_mail_account(db, owner, account_id):
    """A removed mailbox takes the mails remembered from it along (in the caller's transaction)."""
    if _has_tables(db):
        db.query(ProjectChatMail).filter_by(owner=owner, account_id=account_id).delete(synchronize_session=False)


async def fill_excerpts(owner, session_id):
    """With the excerpt switch on, mails opened before it get their excerpt (read again from the mailbox)."""
    with SessionLocal.begin() as db:
        # What no switch covers any more goes first (a chat may have changed its project on another path).
        prune_excerpts(db, owner)
        prune_events(db, owner)
    if not mail_state(owner)[0]:
        return
    with SessionLocal() as db:
        project = chat_project(db, owner, session_id)
        if project is None or not excerpts_enabled(owner, project.id):
            return
        missing = [
            (row.id, row.account_id, row.message_id)
            for row in db.query(ProjectChatMail).filter_by(owner=owner, session_id=session_id, excerpt=None).limit(8)
        ]
    from myai.mail_accounts import read_message

    for row_id, account_id, message_id in missing:
        try:
            excerpt = _excerpt(await read_message(account_id, message_id, owner)) or ''
        except Exception:  # noqa: BLE001 - a mail that cannot be read stays without an excerpt
            # Marked as tried ('' instead of nothing), so the mailbox is not asked again with every look at the
            # tab. Opening the mail in the chat again reads it anew.
            excerpt = ''
        with SessionLocal.begin() as db:
            row = db.get(ProjectChatMail, row_id)
            # The switch, the right or the chat's project may have changed while the mailbox answered.
            if row is not None and row.owner == owner and mail_state(owner)[0]:
                row.excerpt = excerpt
                prune_excerpts(db, owner)


def file_chat_event(owner, session_id, uid):
    """An appointment MyAI entered in a project chat belongs to that project."""
    if not owner or not session_id or not isinstance(uid, str) or not uid:
        return
    with SessionLocal.begin() as db:
        project = chat_project(db, owner, session_id)
        if project is not None and db.get(ProjectEvent, uid) is None:
            db.add(ProjectEvent(event_uid=uid, owner=owner, project_id=project.id))


def _owned_event(db, owner, uid):
    from myai.base.database import CalendarCal

    return (
        db.query(CalendarEvent)
        .join(CalendarCal, CalendarCal.id == CalendarEvent.calendar_id)
        .filter(CalendarEvent.uid == uid, CalendarCal.owner == owner)
        .one_or_none()
    )


def file_event(db, owner, project, uid, filed=True):
    """File an own appointment in the project, or take it out again. False: no such appointment of this person."""
    link = db.get(ProjectEvent, uid)
    if link is not None and link.owner != owner:
        return False
    if not filed:
        if link is not None and link.project_id == project.id:
            db.delete(link)
        return True
    if _owned_event(db, owner, uid) is None:
        return False
    if link is None:
        if db.query(ProjectEvent).filter_by(owner=owner, project_id=project.id).count() >= MAX_LINKED_EVENTS:
            raise ValueError(f'Ein Projekt kann bis zu {MAX_LINKED_EVENTS} Termine enthalten.')
        db.add(ProjectEvent(event_uid=uid, owner=owner, project_id=project.id))
    else:
        link.project_id = project.id
    return True


def filed_project(db, owner, uid):
    """The project this person's appointment is filed in, or None."""
    if not owner or not uid or not _has_tables(db):
        return None
    return db.query(ProjectEvent.project_id).filter_by(event_uid=uid, owner=owner).scalar()


def refile_event(db, owner, uid, project_id):
    """„Rückgängig“ brought a deleted appointment back: file it where it was, if that project is still there."""
    if not project_id or not _has_tables(db) or db.get(ProjectEvent, uid) is not None:
        return
    if db.query(Project.id).filter_by(id=project_id, owner=owner).first() is not None:
        db.add(ProjectEvent(event_uid=uid, owner=owner, project_id=project_id))


def forget_calendar_events(db, calendar_ids):
    """Whole calendars are being removed: the filing of their appointments goes too (in the caller's
    transaction, before the appointments are deleted). A single deleted appointment takes its filing along
    by itself (myai.base.database._unfile_deleted_event)."""
    ids = [item for item in calendar_ids if item]
    if ids and _has_tables(db):
        gone = db.query(CalendarEvent.uid).filter(CalendarEvent.calendar_id.in_(ids))
        db.query(ProjectEvent).filter(ProjectEvent.event_uid.in_(gone)).delete(synchronize_session=False)


def prune_events(db, owner):
    """Drop filings whose appointment no longer exists for this person (in the caller's transaction)."""
    from myai.base.database import CalendarCal

    if not owner or not _has_tables(db):
        return
    own = db.query(CalendarEvent.uid).join(CalendarCal, CalendarCal.id == CalendarEvent.calendar_id)
    db.query(ProjectEvent).filter(
        ProjectEvent.owner == owner, ProjectEvent.event_uid.not_in(own.filter(CalendarCal.owner == owner))
    ).delete(synchronize_session=False)


def forget_project(db, owner, project):
    """A project is being deleted: its appointments stay in the calendar, only the filing goes, and the
    mails remembered for its chats go. Call before the chats leave the project."""
    if not _has_tables(db):
        return
    db.query(ProjectEvent).filter_by(owner=owner, project_id=project.id).delete(synchronize_session=False)
    _project_mails(db, owner, project).delete(synchronize_session=False)


def _zone(timezone_name):
    from myai.engine.user_time import resolve_user_timezone

    try:
        return resolve_user_timezone(timezone_name)
    except (ValueError, KeyError, OSError):
        return timezone.utc


def _day(value):
    return f'{_WEEKDAYS[value.weekday()]} {value.day}.{value.month}.'


def _events(db, owner, project, zone):
    """The project's appointments from today on, soonest first."""
    from myai.api.calendar_routes import read_calendar_events

    uids = {row.event_uid for row in db.query(ProjectEvent.event_uid).filter_by(owner=owner, project_id=project.id)}
    if not uids:
        return []
    # From the start of today (the person's day), so the text does not change with every minute.
    today = datetime.now(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    local = today.replace(tzinfo=None)
    utc = today.astimezone(timezone.utc).replace(tzinfo=None)
    days = timedelta(days=_DAYS_AHEAD)
    found = read_calendar_events(db, owner, local, local + days, utc_start=utc, utc_end=utc + days)['events']
    rows = []
    for event in found:
        uid = str(event.get('series_uid') or event.get('uid') or '').split('::')[0]
        if uid not in uids:
            continue
        start = str(event.get('dtstart') or '')
        try:
            if event.get('all_day'):
                when = _day(datetime.fromisoformat(start[:10]))
            else:
                instant = datetime.fromisoformat(start.replace('Z', '+00:00'))
                if instant.tzinfo is not None:
                    instant = instant.astimezone(zone)
                when = f'{_day(instant)} {instant:%H:%M}'
        except ValueError:
            continue
        rows.append(
            {
                'uid': uid,
                'summary': _clip(event.get('summary') or 'Ohne Titel', 80),
                'location': _clip(event.get('location'), 60),
                'when': when,
                'dtstart': start,
                'all_day': bool(event.get('all_day')),
            }
        )
    return rows[:20]


def _due(value, zone):
    """(sortable day, day as text) of a to-do's due date in the person's zone; two empty texts without one."""
    try:
        instant = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return '', ''
    if instant.tzinfo is not None:
        instant = instant.astimezone(zone)
    return instant.strftime('%Y-%m-%d'), f'{instant.day}.{instant.month}.{instant.year}'


def _documents(db, owner, project):
    """(notes, documents): a note is a document that began as a note (see myai.legacy_notes)."""
    from myai.legacy_notes import ALIAS, document_id

    rows = (
        db.query(Document)
        .filter(
            Document.owner == owner,
            Document.project_id == project.id,
            Document.is_active.is_(True),
            Document.archived.is_not(True),
        )
        .order_by(Document.updated_at.desc(), Document.id)
        .limit(40)
        .all()
    )
    from_notes = set()
    if rows:
        from_notes = {
            document_id(note_id)
            for (note_id,) in db.query(Note.id).filter(Note.owner == owner, Note.note_type == ALIAS)
        }
    notes, documents = [], []
    for row in rows:
        changed = row.updated_at or row.created_at
        item = {
            'id': row.id,
            'title': _clip(row.title or 'Ohne Titel', 80),
            'changed': f'{changed.day}.{changed.month}.{changed.year}' if changed else '',
        }
        if row.id in from_notes:
            notes.append({**item, 'text': _clip(row.current_content, 140)})
        else:
            documents.append(item)
    return notes, documents


def _tasks(db, owner, project, zone):
    from myai.legacy_notes import ALIAS

    rows = (
        db.query(Note)
        .filter(
            Note.owner == owner,
            Note.project_id == project.id,
            Note.archived.is_not(True),
            Note.note_type != ALIAS,
        )
        .order_by(Note.pinned.desc(), Note.sort_order, Note.updated_at.desc(), Note.id)
        .limit(200)
        .all()
    )
    tasks = []
    for row in rows:
        status = (row.board_status or '').lower() or ('notes' if (row.note_type or 'note') == 'note' else 'todo')
        if status not in _OPEN and not (status == 'notes' and (row.due_date or row.items not in (None, '', '[]'))):
            continue
        day, due = _due(row.due_date, zone) if row.due_date else ('', '')
        tasks.append({'id': row.id, 'title': _clip(row.title or 'Ohne Titel', 80), 'due': due, 'day': day})
    # Soonest due first, then the ones without a date in their own order.
    tasks.sort(key=lambda task: (not task['day'], task['day']))
    return tasks


def _in_trash(db, session_id):
    """Papierkorb: the mails remembered for a chat there are not shown or sent until it comes back."""
    from sqlalchemy import inspect as inspect_db

    from myai.trash import chat_in_trash

    return inspect_db(db.connection()).has_table('myai_trash') and chat_in_trash(db, session_id)


def _mails(db, owner, session_id):
    rows = (
        db.query(ProjectChatMail)
        .filter_by(owner=owner, session_id=session_id)
        .order_by(ProjectChatMail.opened_at.desc(), ProjectChatMail.id)
        .limit(MAX_STORED_MAILS)
        .all()
    )
    return [
        {
            'account_id': row.account_id,
            'message_id': row.message_id,
            'sender': row.sender,
            'subject': row.subject or '(Ohne Betreff)',
            'received': row.received,
            'excerpt': row.excerpt or '',
        }
        for row in rows
    ]


def collect(db, owner, project, session_id, timezone_name=None, documents_permitted=True):
    """Everything the tab „Projekt“ lists for this chat; the overview text is built from the same lists.

    ``off`` names the lists whose area MyAI may not use at all: the person still sees their own things in the
    tab, but they are in no line of the text. ``documents_permitted`` is the account's document privilege.
    """
    allowed, reason = mail_state(owner)
    excerpts = allowed and excerpts_enabled(owner, project.id)
    off, off_text = areas_off(owner, documents_permitted)
    notes, documents = _documents(db, owner, project) if documents_permitted else ([], [])
    zone = _zone(timezone_name)
    mails = _mails(db, owner, session_id) if allowed and session_id and not _in_trash(db, session_id) else []
    if not excerpts:
        for mail in mails:
            mail['excerpt'] = ''
    data = {
        'project': {'id': project.id, 'name': project.name},
        'notes': notes,
        'documents': documents,
        'events': _events(db, owner, project, zone),
        'tasks': _tasks(db, owner, project, zone),
        'mails': mails,
        # Literatur 3: the tab loads the collection itself; the text only says how many works it holds.
        'literature': literature_collection.count(db, owner, project.id),
        'mail': {'allowed': allowed, 'reason': reason, 'excerpts': bool(excerpts)},
        'off': sorted(off),
        'off_text': off_text,
    }
    from myai import project_sheet

    sheet = project_sheet.sections(db, owner, project, permitted=documents_permitted and 'documents' not in off)
    excerpts = {item['id']: item['text'] for item in notes}
    for item in sheet['files']:
        item['excerpt'] = excerpts.get(item['id'], '')
    data.update(sheet)
    data['limit'] = project_sheet.budget(project)
    data['text'] = build_text({**data, **{key: 0 if key == 'literature' else [] for key in off}})
    # Project board: metadata only, never add these rows to the model's overview text.
    data['board_mails'] = []
    if allowed and session_id is None:
        rows = (
            _project_mails(db, owner, project)
            .order_by(ProjectChatMail.opened_at.desc(), ProjectChatMail.id)
            .limit(MAX_STORED_MAILS)
            .all()
        )
        data['board_mails'] = [
            {'sender': row.sender, 'subject': row.subject or '(Ohne Betreff)', 'received': row.received}
            for row in rows
            if not _in_trash(db, row.session_id)
        ]
    data['has_background'] = bool((project.instructions or '').strip() or (project.context or '').strip())
    return data


def _file(item):
    if item['text']:
        return f'{item["title"]} – {item["text"]}'
    if item.get('excerpt'):
        return f'{item["title"]}: {_clip(item["excerpt"], 100)}'
    changed = _changed_day(item.get('changed'))
    return f'{item["title"]} (geändert {changed})' if changed else item['title']


def _changed_day(value):
    try:
        day = datetime.fromisoformat(str(value or '').rstrip('Z'))
    except ValueError:
        return ''
    return f'{day.day}.{day.month}.{day.year}'


_SECTIONS = (
    ('files', 'Dateien', 8, _file),
    ('chats', 'Chats', 6, lambda item: f'{item["title"]} – {item["text"]}' if item['text'] else item['title']),
    (
        'events',
        'Nächste Termine',
        5,
        lambda item: f'{item["when"]} {item["summary"]}' + (f' ({item["location"]})' if item['location'] else ''),
    ),
    ('tasks', 'Offene Aufgaben', 6, lambda item: item['title'] + (f' (fällig {item["due"]})' if item['due'] else '')),
    (
        'mails',
        'Im Chat geöffnete Mails',
        5,
        lambda item: (
            f'{_clip(item["sender"], 40)}: „{_clip(item["subject"], 80)}“'
            + (f' – Auszug: {item["excerpt"]}' if item['excerpt'] else '')
        ),
    ),
)


def build_text(data):
    """The text as plain lines, at most ``data['limit']`` (MAX_CHARS without one). What does not fit is counted,
    never cut mid-line; a line the person deleted is not in it."""
    limit = data.get('limit') or MAX_CHARS
    lines = [f'Projekt „{_clip(data["project"]["name"], 80)}“']
    room = limit - len(lines[0])
    for key, title in (('about', 'Worum es geht'), ('topics', 'Themen')):
        entry = data.get(key) or {}
        if entry.get('text') and room > len(entry['text']) + 20:
            lines.append(f'{title}: {entry["text"]}')
            room -= len(lines[-1]) + 1
    for key, title, shown, line in _SECTIONS:
        items = [item for item in data.get(key) or [] if not item.get('gone')]
        if not items:
            continue
        head = f'{title} ({len(items)}):'
        if room < len(head) + 40:
            break
        block, used = [head], len(head) + 1
        for item in items[:shown]:
            text = '- ' + line(item)
            # Room stays for the line that says how many more there are.
            if used + len(text) + 1 > room - 24:
                break
            block.append(text)
            used += len(text) + 1
        left = len(items) - (len(block) - 1)
        if left:
            more = f'- und {left} weitere'
            block.append(more)
            used += len(more) + 1
        lines.extend(block)
        room -= used
    works = data.get('literature') or 0
    line = f'Literatur: {works} Arbeit{"" if works == 1 else "en"} in der Sammlung'
    if works and room >= len(line) + 1:
        lines.append(line)
    return '\n'.join(lines) if len(lines) > 1 else ''


def overview_message(db, owner, project, session_id, timezone_name=None, documents_permitted=True):
    """The message for the model: the overview as untrusted source data. None while the project is empty."""
    from myai.engine.prompt_security import untrusted_context_message

    if not _has_tables(db):
        return None  # a database made before these tables (see _has_tables)
    text = collect(db, owner, project, session_id, timezone_name, documents_permitted)['text']
    return untrusted_context_message(_LABEL, text) if text else None
