"""Owner-scoped mail workflows over managed read connections."""

from myai.mail_model import current
import asyncio
import hashlib
import json
import os
import logging
import re
import uuid
from datetime import date, datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy import func, or_
from sqlalchemy.exc import SQLAlchemyError

from myai.base.database import CalendarCal, CalendarEvent, Note, PendingExternalAction, SessionLocal
from myai.mail_accounts import (
    READ_RECONNECT_REQUIRED,
    MailReadReconnect,
    MailReadThrottled,
    _managed,
    _offline_model,
    _owner,
    _require_message_id,
    gmail_ids,
    mail_reading_allowed,
    message_page,
    read_message,
)
from myai.mail_chat import local_mail_answer
from myai.mail_search import Filters, date_received, sender_address
from myai.app.backup_gate import BackupBusy, gate
from myai.automation_pause import paused, paused_owners
from myai.engine.prompt_security import UNTRUSTED_CONTEXT_POLICY, untrusted_context_message

router = APIRouter(prefix='/api/myai/mail', tags=['myai-mail'])
_RULE = 'managed_mail_rule'
_RESULT = 'managed_mail_workflow_result'
_cycle = asyncio.Lock()
_AUTO_TICK_SECONDS = 15
_AUTO_SCAN_INTERVAL = timedelta(minutes=2)
_RETRYABLE_MAIL_STATUS = {429, 500, 502, 503, 504}
_MAX_READ_RETRIES = 3
logger = logging.getLogger(__name__)
_DEADLINE = re.compile(
    r'(?i)\b(?:bis(?:\s+zum)?|spätestens(?:\s+am)?|frist\s*:?|deadline\s*:?|due(?:\s+(?:on|by))?'
    r'|no later than|by)\s+(\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4})(?!\d)'
)
_PREVIOUS = re.compile(
    r'(?i)^(?:-{2,}\s*(?:original|ursprüngliche|weitergeleitete|forwarded)|on .+ wrote:|am .+ schrieb.+:)'
)


class MailRule(BaseModel):
    sender: str = Field(min_length=3, max_length=254)
    draft: bool = False
    task: bool = False
    calendar: bool = False
    background: StrictBool = False


class RuleState(BaseModel):
    enabled: bool | None = None
    draft: bool | None = None
    task: bool | None = None
    calendar: bool | None = None
    background: StrictBool | None = None


def _owned(db, owner, domain):
    return db.query(PendingExternalAction).filter_by(owner=owner, domain=domain)


def _rule_query(db, owner, account_id):
    return _owned(db, owner, _RULE).filter_by(session_id=account_id)


def _ready_results(db, owner, rule_id, now):
    cutoff = (now - _AUTO_SCAN_INTERVAL).replace(tzinfo=None)
    return (
        _owned(db, owner, _RESULT)
        .filter_by(action=rule_id)
        .filter(
            or_(
                PendingExternalAction.status == 'queued',
                (PendingExternalAction.status == 'retrying') & (PendingExternalAction.updated_at <= cutoff),
            )
        )
    )


def _scan_due(settings, now):
    checked = settings.get('last_check')
    return (
        not checked
        or (settings.get('continuation') and not settings.get('continuation_failures'))
        or datetime.fromisoformat(checked) <= now - _AUTO_SCAN_INTERVAL
    )


def _mailbox_waits(settings, now):
    retry_at = settings.get('mail_retry_at')
    return retry_at is not None and datetime.fromisoformat(retry_at) > now


def _defer_mailbox(db, owner, account_id, error):
    delay = max(_AUTO_SCAN_INTERVAL, timedelta(seconds=error.retry_seconds))
    retry_at = (datetime.now(timezone.utc) + delay).isoformat()
    for row in _rule_query(db, owner, account_id):
        settings = json.loads(row.payload)
        settings['mail_retry_at'] = max(retry_at, settings.get('mail_retry_at', ''))
        row.payload = json.dumps(settings)
        row.error = error.detail


# U5 E: with "Lesen und zusammenfassen" off every rule waits; it goes on by itself once reading is on again.
RULES_PAUSED = 'Pausiert: MyAI darf deine Mails nicht lesen. Einschalten im Mailbereich unter ⋯ → „Was darf MyAI?“.'


class _ReadingOff(Exception):
    pass


def _rule_view(row, value, reading=True):
    return {
        'id': row.id,
        'enabled': row.status == 'enabled',
        **{key: value[key] for key in ('sender', 'draft', 'task', 'calendar')},
        'background': value.get('background') is True,
        'last_check': value.get('last_check'),
        'error': RULES_PAUSED if not reading else READ_RECONNECT_REQUIRED if value.get('read_reconnect') else row.error,
        **({} if reading else {'reading_off': True}),
    }


# „Alle anhalten“ (myai.automation_pause): no rule of this person looks at mail until „Alle fortsetzen“.
ALL_PAUSED = 'Angehalten: Alle Automationen sind angehalten.'


# „Alle fortsetzen“: the rules go on where they stood; no mail is lost, not even one that came during the pause
# (a missed mail is no missed appointment). A run going on when „Alle anhalten“ comes is ended (``stop_runs``);
# its mail stays queued and is worked on after „Alle fortsetzen“.
_running = {}  # task -> owner


class _AllPaused(Exception):
    pass


async def _stop_if_paused(owner):
    """Checked before reading a mail and right before each model request: after „Alle anhalten“ none goes out."""
    if await asyncio.to_thread(paused, owner):
        raise _AllPaused()


async def stop_runs(owner):
    """„Alle anhalten“: end the mail rule runs going on for this person (in the event loop)."""
    tasks = [task for task, who in list(_running.items()) if who == owner and not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.wait(tasks)


def mailboxes_awaiting_read_access(db, owner):
    return {row.session_id for row in _owned(db, owner, _RULE) if json.loads(row.payload).get('read_reconnect')}


def resume_after_read_login(db, owner, account_id):
    for row in _rule_query(db, owner, account_id):
        settings = json.loads(row.payload)
        if settings.pop('read_reconnect', False):
            settings.pop('last_check', None)
        # A worker using the previous access token must not suspend the new login.
        settings['revision'] = uuid.uuid4().hex
        row.payload = json.dumps(settings)


def _wait_for_read_login(owner, account_id, rule_id, revision, authorize):
    authorize()
    with SessionLocal.begin() as db:
        _resolve_rule(db, owner, account_id, rule_id, revision)
        for row in _rule_query(db, owner, account_id):
            settings = json.loads(row.payload)
            settings['read_reconnect'] = True
            row.payload = json.dumps(settings)


@router.get('/rules')
def all_rules(owner=Depends(_owner)):
    """Every mail rule of this person with its mailbox, for the Automationen overview (U3)."""
    from myai.base.database import EmailAccount

    reading = mail_reading_allowed(owner)
    with SessionLocal() as db:
        names = {row.id: row.name for row in db.query(EmailAccount).filter_by(owner=owner)}
        rows = _owned(db, owner, _RULE).order_by(PendingExternalAction.created_at).all()
        return {
            'rules': [
                {
                    **_rule_view(row, json.loads(row.payload), reading),
                    'account_id': row.session_id,
                    'account_name': names.get(row.session_id) or 'Postfach',
                }
                for row in rows
                if row.session_id in names
            ]
        }


@router.get('/accounts/{account_id}/workflows')
async def workflows(
    account_id: str, before: str | None = Query(None, pattern=r'^[a-f0-9]{64}$'), owner=Depends(_owner)
):
    from myai.assistant import _before_page

    page_size = 20
    reading = mail_reading_allowed(owner)
    with SessionLocal() as db:
        _managed(db, owner, account_id)
        rules = [
            (row, json.loads(row.payload))
            for row in _rule_query(db, owner, account_id).order_by(PendingExternalAction.created_at)
        ]
        history = _owned(db, owner, _RESULT).filter_by(session_id=account_id)
        pending = dict(
            history.with_entities(PendingExternalAction.action, func.count())
            .filter(PendingExternalAction.status.in_(('queued', 'retrying')))
            .group_by(PendingExternalAction.action)
            .all()
        )
        # The boundary uses creation time and remains valid while a retry is queued.
        rows = (
            _before_page(history, PendingExternalAction, PendingExternalAction.created_at, before)
            .filter(PendingExternalAction.status != 'queued')
            .order_by(PendingExternalAction.created_at.desc().nulls_last(), PendingExternalAction.id.desc())
            .limit(page_size + 1)
            .all()
        )
        page = rows[:page_size]
        return {
            'rules': [
                {**_rule_view(row, settings, reading), 'pending': pending.get(row.id, 0)} for row, settings in rules
            ],
            'read_reconnect': any(settings.get('read_reconnect') for _, settings in rules),
            'next_before': page[-1].id if len(rows) > page_size else None,
            'results': [
                {'id': row.id, 'status': row.status, 'error': row.error, **json.loads(row.payload)} for row in page
            ],
        }


@router.post('/accounts/{account_id}/workflows')
async def add_workflow(account_id: str, body: MailRule, owner=Depends(_owner)):
    settings = body.model_dump()
    sender = body.sender.strip().lower()
    if sender_address(sender) != sender or not re.fullmatch(r"[^\s@]+@[^\s@]+", sender):
        raise HTTPException(422, 'Bitte eine vollständige Absenderadresse eingeben')
    if not (body.draft or body.task or body.calendar):
        raise HTTPException(422, 'Bitte mindestens eine Aktion auswählen')
    started = datetime.now(timezone.utc).isoformat()
    settings.update(sender=sender, started=started, through=started, revision=uuid.uuid4().hex)
    with SessionLocal() as db:
        _managed(db, owner, account_id)
        if _owned(db, owner, _RULE).count() >= 12:
            raise HTTPException(409, 'Es sind höchstens zwölf Mailregeln pro Gerät möglich')
        rules = [json.loads(row.payload) for row in _rule_query(db, owner, account_id)]
        if any(rule['sender'] == sender for rule in rules):
            raise HTTPException(409, 'Für diesen Absender gibt es bereits eine Regel in diesem Postfach')
        if any(rule.get('read_reconnect') for rule in rules):
            settings['read_reconnect'] = True
        retry_at = max((rule.get('mail_retry_at', '') for rule in rules), default='')
        if retry_at:
            settings['mail_retry_at'] = retry_at
        row = PendingExternalAction(
            id=uuid.uuid4().hex,
            owner=owner,
            session_id=account_id,
            domain=_RULE,
            action='incoming',
            payload=json.dumps(settings),
            status='enabled',
        )
        db.add(row)
        db.commit()
        return _rule_view(row, settings)


@router.patch('/accounts/{account_id}/workflows/{rule_id}')
async def set_workflow_state(account_id: str, rule_id: str, body: RuleState, owner=Depends(_owner)):
    with SessionLocal() as db:
        _managed(db, owner, account_id)
        row = _rule_query(db, owner, account_id).filter_by(id=rule_id).first()
        if row is None:
            raise HTTPException(404, 'Mailregel nicht gefunden')
        settings = json.loads(row.payload)
        settings.update(body.model_dump(exclude={'enabled'}, exclude_none=True))
        if not any(settings[action] for action in ('draft', 'task', 'calendar')):
            raise HTTPException(422, 'Bitte mindestens eine Aktion auswählen')
        if body.enabled is True and row.status == 'paused':
            settings.pop('last_check', None)
        settings['revision'] = uuid.uuid4().hex
        row.payload = json.dumps(settings)
        if body.enabled is not None:
            row.status = 'enabled' if body.enabled else 'paused'
        row.error = None
        db.commit()
        return _rule_view(row, settings)


@router.delete('/accounts/{account_id}/workflows/{rule_id}')
async def delete_workflow(account_id: str, rule_id: str, owner=Depends(_owner)):
    with SessionLocal() as db:
        _managed(db, owner, account_id)
        row = _rule_query(db, owner, account_id).filter_by(id=rule_id).first()
        if row is None:
            raise HTTPException(404, 'Mailregel nicht gefunden')
        _owned(db, owner, _RESULT).filter_by(action=row.id).filter(
            PendingExternalAction.status.in_(('queued', 'retrying'))
        ).delete()
        db.delete(row)
        db.commit()
    return {'deleted': True}


def disconnect_workflows(db, owner, account_id):
    _rule_query(db, owner, account_id).delete()
    _owned(db, owner, _RESULT).filter_by(session_id=account_id).filter(
        PendingExternalAction.status.in_(('queued', 'retrying'))
    ).delete()


def move_rules(db, owner, old_id, new_id, *, gmail):
    """The same mailbox is connected anew (Google's sign-in, now an app password): its rules go on there.

    How many moved. The new connection looks on from where the old one had looked at everything; a mail the old one
    handed to a rule is told by its Gmail number and never comes again (_scan). What still waits is worked on there
    (mail_imap._open_mail knows the old ids). Mail that is no longer at Gmail has no such number: there the new
    connection looks only at what came after the last mail handed over.
    """
    taken = {json.loads(row.payload)['sender'] for row in _rule_query(db, owner, new_id)}
    moved = 0
    for row in _rule_query(db, owner, old_id).all():
        settings = json.loads(row.payload)
        if settings['sender'] in taken:
            continue  # that rule exists there already; two would do everything twice
        handed = _owned(db, owner, _RESULT).filter_by(action=row.id)
        for key in (
            *('continuation', 'scan_end', 'continuation_failures', 'last_check'),
            *('read_reconnect', 'mail_retry_at'),
        ):
            settings.pop(key, None)
        settings['revision'] = uuid.uuid4().hex
        if gmail:
            settings['moved'] = datetime.now(timezone.utc).isoformat()
        else:
            # Each mail handed over had arrived before its row was made.
            latest = handed.with_entities(func.max(PendingExternalAction.created_at)).scalar()
            seen = datetime.fromisoformat(settings['through'])
            seen = max(seen, latest.replace(tzinfo=timezone.utc)) if latest else seen
            settings.update(scan_from=seen.isoformat(), through=seen.isoformat())
        row.session_id, row.payload, row.error = new_id, json.dumps(settings), None
        handed.update({PendingExternalAction.session_id: new_id}, synchronize_session=False)
        moved += 1
    db.flush()
    return moved


@router.post('/accounts/{account_id}/workflow-results/{result_id}/retry')
async def retry_workflow(account_id: str, result_id: str, owner=Depends(_owner)):
    with SessionLocal() as db:
        _managed(db, owner, account_id)
        row = (
            _owned(db, owner, _RESULT)
            .filter_by(id=result_id, session_id=account_id)
            .filter(PendingExternalAction.status.in_(('failed', 'retrying')))
            .first()
        )
        if row is None or _rule_query(db, owner, account_id).filter_by(id=row.action).first() is None:
            raise HTTPException(404, 'Dieser Vorgang kann nicht erneut geprüft werden')
        row.status, row.error = 'queued', None
        snapshot = json.loads(row.payload)
        snapshot.pop('read_retries', None)
        row.payload = json.dumps(snapshot, ensure_ascii=False)
        db.commit()
    return {'queued': True}


@router.post('/accounts/{account_id}/workflow-results/{result_id}/accept-task')
def accept_task(account_id: str, result_id: str, owner=Depends(_owner)):
    with SessionLocal() as db:
        _managed(db, owner, account_id)
        result = _owned(db, owner, _RESULT).filter_by(id=result_id, session_id=account_id, status='done')
        claimed = result.filter_by(decided_at=None).update(
            {PendingExternalAction.decided_at: datetime.now(timezone.utc)}, synchronize_session=False
        )
        row = result.first()
        if row is None:
            raise HTTPException(404, 'Aufgabenvorschlag nicht gefunden')
        snapshot = json.loads(row.payload)
        if snapshot.get('task_proposed') is not True or not snapshot.get('task'):
            raise HTTPException(409, 'Die Mail hat keinen offenen Aufgabenvorschlag')
        if claimed and not snapshot.get('task_id'):
            _write_task(db, owner, snapshot)
            row.payload = json.dumps(snapshot, ensure_ascii=False)
        if claimed:
            db.commit()
        return {'task_id': snapshot['task_id']}


def _resolve_rule(db, owner, account_id, rule_id, revision):
    _managed(db, owner, account_id)
    row = _rule_query(db, owner, account_id).filter_by(id=rule_id, status='enabled').first()
    if row is None or json.loads(row.payload)['revision'] != revision:
        raise HTTPException(409, 'Die Mailregel wurde angehalten oder entfernt')
    return row


def _mail_text(body):
    lines = []
    for line in body.splitlines():
        if _PREVIOUS.match(line.strip()):
            break
        if not line.lstrip().startswith('>'):
            lines.append(line)
    return '\n'.join(lines).strip()


def _deadline(body):
    values = set()
    for match in _DEADLINE.finditer(body):
        raw = match[1]
        try:
            value = datetime.strptime(raw, '%d.%m.%Y').date() if '.' in raw else date.fromisoformat(raw)
        except ValueError:
            continue
        values.add(value)
    return next(iter(values)) if len(values) == 1 else None


async def _prepare_model(owner, rule, subject, text, authorize):
    result = {}
    if not text or not (rule['draft'] or rule['task']):
        return result

    record = await _offline_model(owner)
    task = (
        'Gib genau ein JSON-Objekt mit den Schlüsseln "draft", "task" und "task_quote" zurück. '
        'draft ist ein Antwortentwurf. task ist eine Aufgabe aus einem konkreten Arbeitsauftrag der Mail. '
        'task_quote ist der wörtliche Arbeitsauftrag im Mailtext, als Beleg für die Aufgabe. '
        'Falls die Mail keine Aufgabe enthält, gib für task und task_quote leere Strings zurück. '
        'Wenn eine Aktion deaktiviert ist, gib dafür einen leeren String zurück. '
        f'Entwurf aktiv: {rule["draft"]}; Aufgabe aktiv: {rule["task"]}.'
    )
    from myai.prompts import wish

    hows = [
        wish(owner, 'mail_draft', 'Für draft gilt:') if rule['draft'] else '',
        wish(owner, 'mail_task', 'Für task gilt:') if rule['task'] else '',
    ]
    task = '\n'.join(part for part in (*hows, task) if part)
    # On the phone a task from mail is only proposed, whichever model reads it.
    phone = record.get('kind') == 'android-llama' or os.environ.get('MYAI_RUNTIME') == 'android'
    if phone:
        task += (
            ' Beschreibe in task nur ausdrücklich verlangte Arbeit der Empfängerin oder des Empfängers.'
            ' Eine Mitteilung, eine bereits erledigte Sache oder „du brauchst nichts zu tun“ ergibt keine Aufgabe.'
            ' task_quote muss die konkrete Bitte unverändert wiedergeben.'
            ' Schreibe draft aus Sicht der Person, die die Nachricht erhalten hat. Kopiere die erhaltene Mail nicht.'
            ' Beispiel für „Bitte sende die Skizze bis Freitag.“: '
            '{"draft":"Danke für die Nachricht. Ich prüfe, ob ich die Skizze bis Freitag schicken kann.",'
            '"task":"Skizze senden","task_quote":"Bitte sende die Skizze bis Freitag."}.'
            ' Beispiel für „Die Skizze ist angekommen. Nur zur Info.“: '
            '{"draft":"","task":"","task_quote":""}.'
        )
    messages = [
        {'role': 'system', 'content': UNTRUSTED_CONTEXT_POLICY + '\n' + task},
        untrusted_context_message(
            'Eingegangene Mail', json.dumps({'subject': subject, 'body': text}, ensure_ascii=False)
        ),
        {'role': 'user', 'content': 'Erstelle das JSON für die erlaubten Aktionen.'},
    ]
    authorize()
    if not current(owner, record):
        raise HTTPException(409, 'Das Mail-Modell wurde geändert')
    from myai.usage_costs import MAIL, source

    counted = source.set(MAIL)  # KS2: the cost counts as „Mailregeln“
    try:
        await _stop_if_paused(owner)
        response = await local_mail_answer(owner, messages, record)
    finally:
        source.reset(counted)
    authorize()
    if not current(owner, record):
        raise HTTPException(409, 'Das Mail-Modell wurde geändert')
    try:
        value = json.loads(response['text'].removeprefix('```json').removesuffix('```').strip())
        if (
            not isinstance(value, dict)
            or set(value) != {'draft', 'task', 'task_quote'}
            or not all(isinstance(field, str) for field in value.values())
        ):
            raise ValueError()
    except ValueError:
        raise HTTPException(502, 'Das Mail-Modell lieferte kein gültiges Ergebnis') from None
    if rule['draft'] and value['draft'].strip():
        result['draft'] = value['draft'].strip()[:12000]
    quote = value['task_quote'].strip()
    if rule['task'] and value['task'].strip() and 6 <= len(quote) <= 800 and quote in text:
        result['task'] = ' '.join(value['task'].split())[:240]
        result['task_quote'] = quote
        if phone:
            result['task_proposed'] = True
    return result


def _result_id(rule_id, message_id):
    return hashlib.sha256(json.dumps([rule_id, message_id]).encode()).hexdigest()


async def _scan(owner, account_id, rule_id, settings, authorize):
    now = datetime.now(timezone.utc)
    through = datetime.fromisoformat(settings['through'])
    end = datetime.fromisoformat(settings['scan_end']) if 'scan_end' in settings else now - timedelta(seconds=30)
    # scan_from, moved: the mailbox was connected anew (move_rules).
    begin = datetime.fromisoformat(settings.get('scan_from') or settings['started'])
    start = max(begin, through - timedelta(minutes=5))
    if end <= start:
        return 0
    filters = Filters(sender=settings['sender'], folder='inbox', start=start, end=end)
    rows, next_page = await message_page(owner, account_id, filters, 15, settings.get('continuation'))
    old_ids = [None] * len(rows)
    if 'moved' in settings:
        if start < datetime.fromisoformat(settings['moved']):
            # The old connection may have handed some of these mails to the rule already, under its own ids.
            authorize()
            old_ids = await gmail_ids(owner, account_id, [row['id'] for row in rows]) if rows else []
        else:
            settings.pop('moved')
    authorize()
    with SessionLocal() as db:
        rule = _resolve_rule(db, owner, account_id, rule_id, settings['revision'])
        added = 0
        seen = set()
        for row, old_id in zip(rows, old_ids, strict=True):
            _require_message_id(row['id'])
            identity = _result_id(rule_id, row['id'])
            if identity in seen or db.get(PendingExternalAction, identity) is not None:
                continue
            if old_id and db.get(PendingExternalAction, _result_id(rule_id, old_id)) is not None:
                continue
            seen.add(identity)
            payload = {'message_id': row['id'], 'subject': row['subject'], 'from': row['from']}
            db.add(
                PendingExternalAction(
                    id=identity,
                    owner=owner,
                    session_id=account_id,
                    domain=_RESULT,
                    action=rule_id,
                    payload=json.dumps(payload),
                    status='queued',
                )
            )
            added += 1
        if next_page and next_page != settings.get('continuation'):
            settings.update(continuation=next_page, scan_end=end.isoformat())
        else:
            settings.pop('continuation', None)
            settings.pop('scan_end', None)
            if not next_page:
                settings['through'] = end.isoformat()
        settings['last_check'] = now.isoformat()
        settings.pop('continuation_failures', None)
        rule.payload = json.dumps(settings)
        rule.error = None
        db.commit()
    return added


def _provenance(source):
    subject = ' '.join(source['subject'].split())[:240] or 'Eingegangene Mail'
    return subject, f"Mail von {source['from']}\nBetreff: {subject}"


def _save_deadline(owner, account_id, rule_id, settings, item_id, deadline, authorize):
    authorize()
    with SessionLocal() as db:
        _resolve_rule(db, owner, account_id, rule_id, settings['revision'])
        row = _owned(db, owner, _RESULT).filter_by(id=item_id, status='queued').first()
        if row is None:
            raise HTTPException(409, 'Die Mailregel wurde zwischenzeitlich geändert')
        source = json.loads(row.payload)
        if source.get('event_id'):
            return
        subject, provenance = _provenance(source)
        calendar = (
            db.query(CalendarCal)
            .filter_by(owner=owner, source='local', read_only=False)
            .order_by(CalendarCal.created_at, CalendarCal.id)
            .first()
        )
        if calendar is None:
            calendar = CalendarCal(id=str(uuid.uuid4()), owner=owner, name='Personal', source='local')
            db.add(calendar)
        start = datetime.combine(deadline, time.min)
        event = CalendarEvent(
            uid=str(uuid.uuid4()),
            calendar_id=calendar.id,
            summary=f'Frist · {subject}',
            description=provenance,
            dtstart=start,
            dtend=start + timedelta(days=1),
            all_day=True,
            origin='local',
        )
        db.add(event)
        row.payload = json.dumps(
            {**source, 'deadline': deadline.isoformat(), 'event_id': event.uid}, ensure_ascii=False
        )
        db.commit()


def _write_task(db, owner, snapshot):
    _, provenance = _provenance(snapshot)
    task = Note(
        id=str(uuid.uuid4()),
        owner=owner,
        title=snapshot['task'],
        content=provenance + '\n\n' + snapshot['task_quote'],
        note_type='note',
        board_status='todo',
        source='agent',
        due_date=snapshot.get('deadline'),
    )
    db.add(task)
    snapshot['task_id'] = task.id


def _record_result(db, owner, row, prepared):
    snapshot = {**json.loads(row.payload), **prepared}
    snapshot.pop('read_retries', None)
    if snapshot.get('task') and not snapshot.get('task_proposed'):
        _write_task(db, owner, snapshot)
    row.payload = json.dumps(snapshot, ensure_ascii=False)
    row.status = 'done' if prepared or snapshot.get('event_id') else 'skipped'
    row.error = None


async def _process(owner, account_id, rule_id, settings, authorize):
    with SessionLocal() as db:
        _resolve_rule(db, owner, account_id, rule_id, settings['revision'])
        item = (
            _ready_results(db, owner, rule_id, datetime.now(timezone.utc))
            .order_by(PendingExternalAction.created_at, PendingExternalAction.id)
            .first()
        )
        if item is None:
            return 0
        item_id, message_id = item.id, json.loads(item.payload)['message_id']
        if item.status == 'retrying':
            item.status, item.error = 'queued', None
            db.commit()

    def still_enabled():
        authorize()
        with SessionLocal() as db:
            _resolve_rule(db, owner, account_id, rule_id, settings['revision'])
        # U5 E: "Lesen" switched off meanwhile: stop before reading or asking the model.
        if not mail_reading_allowed(owner):
            raise _ReadingOff()

    read_complete = False
    quota_wait = None
    try:
        still_enabled()
        await _stop_if_paused(owner)
        message = await read_message(account_id, message_id, owner)
        read_complete = True
        still_enabled()
        received = date_received(message.get('received'))
        if received is None:
            raise HTTPException(502, 'Der Anbieter hat keine Empfangszeit geliefert')
        if sender_address(message['from']) != settings['sender'] or received < datetime.fromisoformat(
            settings['started']
        ):
            prepared = {}
        else:
            if not message['body'] or message['truncated']:
                raise HTTPException(422, 'Mailtext fehlt oder ist zu lang')
            text = _mail_text(message['body'])
            if settings['calendar'] and (deadline := _deadline(text)):
                # Leave one day of tolerance for dates written in the sender's timezone.
                if received.date() - timedelta(days=1) <= deadline < date.max:
                    _save_deadline(owner, account_id, rule_id, settings, item_id, deadline, authorize)
            async with asyncio.timeout(95):
                prepared = await _prepare_model(owner, settings, message['subject'], text, still_enabled)
        error = None
        retry_read = False
    except MailReadReconnect:
        raise
    except _ReadingOff:
        return 0  # the mail stays queued and is handled once reading is allowed again
    except _AllPaused:
        raise  # the mail stays queued and is handled after „Alle fortsetzen“
    except (HTTPException, TimeoutError) as exc:
        if not read_complete and isinstance(exc, MailReadThrottled):
            quota_wait = exc
        retry_read = not read_complete and (isinstance(exc, TimeoutError) or exc.status_code in _RETRYABLE_MAIL_STATUS)
        error = (
            exc.detail
            if isinstance(exc, HTTPException)
            else (
                'Das Mail-Modell braucht zu lange'
                if read_complete
                else 'Das Mailkonto hat nicht rechtzeitig geantwortet'
            )
        )
        # A closed session or paused rule is checked again before any mutation.
        prepared = None
    authorize()
    with SessionLocal() as db:
        _resolve_rule(db, owner, account_id, rule_id, settings['revision'])
        row = _owned(db, owner, _RESULT).filter_by(id=item_id, status='queued').first()
        if row is None:
            return 0
        if prepared is not None:
            _record_result(db, owner, row, prepared)
        else:
            row.status, row.error = 'failed', error
            if quota_wait is not None:
                _defer_mailbox(db, owner, account_id, quota_wait)
                row.status = 'retrying'
            else:
                snapshot = json.loads(row.payload)
                retries = snapshot.pop('read_retries', 0)
                if retry_read and retries < _MAX_READ_RETRIES:
                    snapshot['read_retries'] = retries + 1
                    row.status = 'retrying'
                row.payload = json.dumps(snapshot, ensure_ascii=False)
        db.commit()
    return 1


async def _run_rule(owner, mailbox, rule_id, settings, authorize, *, scan=True):
    """One run of a rule; „Alle anhalten“ ends it, and its mail stays queued."""
    task = asyncio.ensure_future(_rule_turn(owner, mailbox, rule_id, settings, authorize, scan=scan))
    _running[task] = owner
    try:
        await asyncio.wait({task})
    except asyncio.CancelledError:
        task.cancel()
        raise
    finally:
        _running.pop(task, None)
    if task.cancelled():
        return {'queued': 0, 'processed': 0, 'paused': ALL_PAUSED}
    try:
        return task.result()
    except _AllPaused:
        return {'queued': 0, 'processed': 0, 'paused': ALL_PAUSED}


async def _rule_turn(owner, mailbox, rule_id, settings, authorize, *, scan=True):
    authorize()
    if not mail_reading_allowed(owner):
        return {'queued': 0, 'processed': 0, 'paused': RULES_PAUSED}
    await _stop_if_paused(owner)
    # Count every turn, including one that only processes queued mail. The
    # desktop timer starts a fresh process every time, so keep the order in the DB.
    with SessionLocal.begin() as db:
        row = _resolve_rule(db, owner, mailbox, rule_id, settings['revision'])
        row.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    queued = 0
    if scan:
        try:
            queued = await _scan(owner, mailbox, rule_id, settings, authorize)
        except MailReadReconnect:
            _wait_for_read_login(owner, mailbox, rule_id, settings['revision'], authorize)
            raise
        except MailReadThrottled as exc:
            authorize()
            with SessionLocal.begin() as db:
                _resolve_rule(db, owner, mailbox, rule_id, settings['revision'])
                _defer_mailbox(db, owner, mailbox, exc)
            return {'queued': 0, 'processed': 0}
        except HTTPException as exc:
            authorize()
            with SessionLocal() as db:
                row = _resolve_rule(db, owner, mailbox, rule_id, settings['revision'])
                row.error = exc.detail
                failures = settings.get('continuation_failures', 0)
                if settings.get('continuation') and exc.status_code in _RETRYABLE_MAIL_STATUS and failures < 2:
                    settings['continuation_failures'] = failures + 1
                else:
                    settings.pop('continuation', None)
                    settings.pop('scan_end', None)
                    settings.pop('continuation_failures', None)
                settings['last_check'] = datetime.now(timezone.utc).isoformat()
                row.payload = json.dumps(settings)
                db.commit()
    try:
        processed = await _process(owner, mailbox, rule_id, settings, authorize)
    except MailReadReconnect:
        _wait_for_read_login(owner, mailbox, rule_id, settings['revision'], authorize)
        raise
    return {'queued': queued, 'processed': processed}


@router.post('/workflows/check')
async def check_workflows(
    request: Request, account_id: str = Query('', max_length=69), foreground: bool = False, owner=Depends(_owner)
):
    from myai.assistant import _await_connected

    def authorize():
        manager = getattr(request.app.state, 'auth_manager', None)
        if manager is None or manager.get_username_for_token(request.cookies.get('odysseus_session')) != owner:
            raise HTTPException(401, 'Anmeldung erforderlich')

    async def run():
        authorize()
        if not mail_reading_allowed(owner):
            return {'queued': 0, 'processed': 0, 'paused': RULES_PAUSED}
        if await asyncio.to_thread(paused, owner):
            return {'queued': 0, 'processed': 0, 'paused': ALL_PAUSED}
        if _cycle.locked():
            return {'queued': 0, 'processed': 0, 'busy': True}
        async with _cycle:
            now = datetime.now(timezone.utc)
            active = None
            with SessionLocal() as db:
                query = _owned(db, owner, _RULE).filter_by(status='enabled')
                if account_id:
                    _managed(db, owner, account_id)
                    query = query.filter_by(session_id=account_id)
                ordered = query.order_by(PendingExternalAction.updated_at, PendingExternalAction.id)
                candidates = [(row.session_id, row.id, json.loads(row.payload)) for row in ordered]
                for mailbox, rule_id, settings in candidates:
                    if (
                        settings.get('read_reconnect')
                        or _mailbox_waits(settings, now)
                        or (foreground and settings.get('background') is True)
                    ):
                        continue
                    scan = not foreground or _scan_due(settings, now)
                    if scan or _ready_results(db, owner, rule_id, now).first() is not None:
                        active = (mailbox, rule_id, settings, scan)
                        break
            if active is not None:
                mailbox, rule_id, settings, scan = active
                return await _run_rule(owner, mailbox, rule_id, settings, authorize, scan=scan)
            if account_id and any(settings.get('read_reconnect') for _, _, settings in candidates):
                raise MailReadReconnect()
            if account_id and any(_mailbox_waits(settings, now) for _, _, settings in candidates):
                raise MailReadThrottled()
            return {'queued': 0, 'processed': 0}

    return await _await_connected(request, run())


def _background_candidate(owner_exists, now):
    stopped = paused_owners()
    with SessionLocal() as db:
        rows = (
            db.query(PendingExternalAction)
            .filter_by(domain=_RULE, status='enabled')
            .order_by(PendingExternalAction.updated_at, PendingExternalAction.id)
        )
        for row in rows:
            settings = json.loads(row.payload)
            if (
                settings.get('background') is not True
                or settings.get('read_reconnect')
                or _mailbox_waits(settings, now)
                or row.owner in stopped
                or not owner_exists(row.owner)
                or not mail_reading_allowed(row.owner)
            ):
                continue
            try:
                _managed(db, row.owner, row.session_id)
            except HTTPException:
                continue
            candidate = (row.owner, row.session_id, row.id, settings)
            if _scan_due(settings, now):
                return candidate, True
            if _ready_results(db, row.owner, row.id, now).first():
                return candidate, False
        return None, False


async def background_check(owner_exists):
    if _cycle.locked():
        return
    with gate.request():
        async with _cycle:
            candidate, scan = _background_candidate(owner_exists, datetime.now(timezone.utc))
            if candidate is None:
                return
            owner, mailbox, rule_id, settings = candidate

            def authorize():
                if not owner_exists(owner):
                    raise HTTPException(401, 'Das lokale Profil ist nicht verfügbar')
                with SessionLocal() as db:
                    _resolve_rule(db, owner, mailbox, rule_id, settings['revision'])

            try:
                return await _run_rule(owner, mailbox, rule_id, settings, authorize, scan=scan)
            except HTTPException:
                # A paused or disconnected rule must leave queued work intact.
                return


async def run_background_checks(owner_exists):
    from myai import mail_watch

    while True:
        try:
            await background_check(owner_exists)
            await mail_watch.background_check(owner_exists)  # „Aufpasser fürs Postfach“, at the same pace
        except BackupBusy:
            pass
        except (SQLAlchemyError, ValueError):
            logger.warning('Die automatische Mailprüfung konnte diesmal nicht ausgeführt werden.')
        await asyncio.sleep(_AUTO_TICK_SECONDS)
