"""Durable agent work on the application's existing owner-scoped database."""

import hashlib
import json
import uuid
from contextlib import contextmanager

from fastapi import HTTPException
from sqlalchemy import or_, text
from sqlalchemy.orm import object_session

from myai.base.database import (
    AgentWork,
    AgentWorkInput,
    AgentWorkRun,
    PendingExternalAction,
    Session,
    not_in_trash,
    utcnow_naive,
)

CHAT_CREATION_PREFIX = 'chat-work:'
# An open job whose last turn ended so does nothing until the person answers, continues or stops it.
# „partial“: the answer reached the step limit and holds what was found so far.
RESTING = ('waiting', 'interrupted', 'failed', 'partial')
# Set aside on purpose: 'paused' by the person, 'held' by „Alle anhalten“ (which „Alle fortsetzen“ takes back).
SET_ASIDE = ('paused', 'held')
RESUME_ATTEMPTS = 3
RESTARTED = 'Nach einem Neustart geht es hier weiter.'
CAP_REACHED = 'Monatsgrenze erreicht. Unter Automationen änderst du sie; „Weiter“ macht trotzdem weiter.'
UNCLEAR = (
    'Unklar, ob die letzte Aktion schon ausgeführt wurde. Prüfe das Ziel; mit „Weiter“ geht es weiter, '
    'ohne sie zu wiederholen.'
)


def _heading(goal):
    """The job's name in lists: the goal, shortened between two words."""
    return goal if len(goal) <= 60 else goal[:58].rsplit(' ', 1)[0] + ' …'


def _bad(message, code=400):
    raise HTTPException(status_code=code, detail=message)


def _string(value, name, limit, *, required=False):
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        _bad(f'{name} muss ein {"nicht leerer " if required else ""}Text mit höchstens {limit} Zeichen sein')
    return value


def _request(value):
    return _string(value, 'request_id', 128, required=True)


def _revision(value):
    if type(value) is not int or value < 0:
        _bad('Revision muss eine nicht negative ganze Zahl sein')
    return value


def _digest(value):
    try:
        data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    except (TypeError, ValueError):
        _bad('Anfrage muss gültige JSON-Werte enthalten')
    return hashlib.sha256(data.encode()).hexdigest()


@contextmanager
def _transaction():
    # Resolve lazily so tests and the existing application share the same factory.
    from myai import assistant

    db = assistant.SessionLocal()
    try:
        # A write lock before reading makes check-and-update atomic across connections.
        if db.get_bind().dialect.name == 'sqlite':
            db.execute(text('BEGIN IMMEDIATE'))
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def _owned(db, owner, work_id):
    row = (
        db.query(AgentWork)
        .join(Session, AgentWork.session_id == Session.id)
        .filter(AgentWork.id == work_id, AgentWork.owner == owner, Session.owner == owner)
        .first()
    )
    if row is None:
        _bad('Agentenauftrag nicht gefunden', 404)
    return row


def _dto(row):
    from myai.agent_work_state import status

    derived = status(
        {'state': row.state, 'turn_status': row.turn_status, 'answered': False, 'waiting_for': None, 'next_check': None}
    )
    return {
        'id': row.id,
        'session_id': row.session_id,
        'parent_session_id': row.parent_session_id,
        'from_chat': row.creation_id.startswith(CHAT_CREATION_PREFIX),
        'title': row.title,
        'goal': row.goal,
        'done_when': row.done_when,
        'now': row.now_text,
        'plan': row.plan,
        'question': row.question,
        'result': row.result,
        'state': row.state,
        'turn_status': row.turn_status,
        'status': derived,
        'revision': row.revision,
        'applied_revision': row.applied_revision,
        'uncertain_action': bool(row.uncertain_action),
        'waiting_card': _waiting_card(row),
        'capped': row.turn_status == 'paused' and row.now_text == CAP_REACHED,
        'created_at': row.created_at.isoformat() if row.created_at else None,
        'updated_at': row.updated_at.isoformat() if row.updated_at else None,
    }


def _waiting_card(row):
    """Whether a change of this job still waits for the person's click."""
    db = object_session(row)
    if db is None or not row.creation_id.startswith(CHAT_CREATION_PREFIX):
        return False
    from myai.action_log import PENDING
    from myai.permission_ask import ASK

    cards = db.query(PendingExternalAction.action, PendingExternalAction.payload).filter(
        PendingExternalAction.owner == row.owner,
        PendingExternalAction.status == PENDING,
    )
    # A question in the job's chat, or a card (also „Kontakt anlegen?“) that names the job.
    return any(row.id in raw or action == ASK and row.session_id in raw for action, raw in cards if raw)


def create(owner, goal, done_when, request_id, parent_session_id=None):
    _string(owner, 'owner', 256, required=True)
    goal = _string(goal, 'goal', 8000, required=True)
    done_when = _string(done_when, 'done_when', 8000)
    _request(request_id)
    if parent_session_id is not None:
        _string(parent_session_id, 'parent_session_id', 128, required=True)
    digest = _digest({'goal': goal, 'done_when': done_when, 'parent_session_id': parent_session_id})
    with _transaction() as db:
        folder = None
        if parent_session_id is not None:
            parent = db.query(Session.folder).filter_by(id=parent_session_id, owner=owner).first()
            if parent is None:
                _bad('Gespräch nicht gefunden', 404)
            folder = parent.folder
        previous = (
            db.query(AgentWork)
            .join(Session, AgentWork.session_id == Session.id)
            .filter(AgentWork.owner == owner, Session.owner == owner, AgentWork.creation_id == request_id)
            .first()
        )
        if previous:
            if previous.creation_digest != digest:
                _bad('Anfragekennung bereits mit anderen Daten verwendet', 409)
            return _dto(previous)
        sid = str(uuid.uuid4())
        # The job belongs where its chat does: in the same project, and without memory as that one.
        from myai.about_me import inherit_quiet

        inherit_quiet(owner, parent_session_id, sid)
        db.add(Session(id=sid, owner=owner, name=_heading(goal), endpoint_url='', model='', headers={}, folder=folder))
        db.flush()
        row = AgentWork(
            id=str(uuid.uuid4()),
            owner=owner,
            session_id=sid,
            parent_session_id=parent_session_id,
            creation_id=request_id,
            creation_digest=digest,
            title=_heading(goal),
            goal=goal,
            done_when=done_when,
            now_text='',
            plan='',
            result='',
            state='open',
            turn_status='queued',
            revision=0,
            applied_revision=0,
            uncertain_action=False,
        )
        db.add(row)
        db.flush()
        return _dto(row)


def list_work(owner, session_id=None):
    with _transaction() as db:
        query = (
            db.query(AgentWork)
            .join(Session, AgentWork.session_id == Session.id)
            .filter(AgentWork.owner == owner, Session.owner == owner)
        )
        if session_id is not None:
            if not db.query(Session.id).filter_by(id=session_id, owner=owner).first():
                _bad('Gespräch nicht gefunden', 404)
            query = query.filter(or_(AgentWork.session_id == session_id, AgentWork.parent_session_id == session_id))
        rows = query.order_by(AgentWork.updated_at.desc()).all()
        return [_dto(row) for row in rows]


def get(owner, work_id):
    with _transaction() as db:
        return _dto(_owned(db, owner, work_id))


def fixed_persona(owner, work_id, offered):
    """P1: the personality this work answers as. Fixed at its first run (``offered``, None = MyAI); every later run,
    after a question or a restart, answers as that one, whatever is chosen in the browser now."""
    with _transaction() as db:
        row = _owned(db, owner, work_id)
        if not isinstance(row.persona, dict) or 'value' not in row.persona:
            row.persona = {'value': offered if isinstance(offered, dict) else None}
        return row.persona['value']


def claim(owner, work_id, expected_revision, request_id, payload, process_id):
    _revision(expected_revision)
    _request(request_id)
    _string(process_id, 'process_id', 128, required=True)
    if not isinstance(payload, dict):
        _bad('Anfrage muss ein Objekt sein')
    input_text = _string(payload.get('input', ''), 'input', 8000)
    digest = _digest(payload)
    with _transaction() as db:
        row = _owned(db, owner, work_id)
        previous = db.query(AgentWorkInput).filter_by(owner=owner, work_id=work_id, request_id=request_id).first()
        if previous:
            if previous.payload_digest != digest:
                _bad('Anfragekennung bereits mit anderen Daten verwendet', 409)
            return _dto(row), None, True
        if row.revision != expected_revision:
            _bad('Der Auftrag wurde zwischenzeitlich geändert', 409)
        if row.uncertain_action:
            _go_on_despite(row, payload.get('despite_unclear'))
        if row.state != 'open':
            _bad('Erledigte oder gestoppte Aufträge benötigen einen neuen Auftrag', 409)
        if row.run_id or row.turn_status == 'running':
            _bad('Auftrag läuft bereits', 409)
        run_id = str(uuid.uuid4())
        row.revision += 1
        row.applied_revision = row.revision
        row.run_id, row.process_id, row.turn_status = run_id, process_id, 'running'
        # Keep the durable question through preflight failures and process loss.
        # Only a successfully consumed answer clears it at turn completion.
        row.updated_at = utcnow_naive()
        db.add(
            AgentWorkInput(
                id=str(uuid.uuid4()),
                owner=owner,
                work_id=work_id,
                request_id=request_id,
                payload_digest=digest,
                revision=row.revision,
                text=input_text,
            )
        )
        db.flush()
        return _dto(row), run_id, False


def _go_on_despite(row, wanted):
    """Only the person goes on after an unclear action; MyAI then never repeats that action."""
    if wanted is not True:
        _bad(UNCLEAR, 409)
    pending = row.pending_tool or {}
    hashes = [*pending.get('unclear', []), *([pending['command_hash']] if 'command_hash' in pending else [])]
    row.pending_tool = {'unclear': hashes} if hashes else None
    row.uncertain_action = False


def unclear(owner, work_id):
    """Whether an action of this job may have run without MyAI knowing; then it is not repeated."""
    with _transaction() as db:
        return bool((_owned(db, owner, work_id).pending_tool or {}).get('unclear'))


def _current(row, run_id, revision):
    return (
        type(revision) is int
        and isinstance(run_id, str)
        and bool(run_id)
        and row.state == 'open'
        and row.turn_status == 'running'
        and row.run_id == run_id
        and row.revision == revision
    )


def is_current(owner, work_id, run_id, revision):
    with _transaction() as db:
        return _current(_owned(db, owner, work_id), run_id, revision)


def _question(value):
    if not isinstance(value, dict) or not isinstance(value.get('options'), list) or not 2 <= len(value['options']) <= 6:
        _bad('Die Frage benötigt zwei bis sechs Optionen')
    _string(value.get('question'), 'question text', 4000, required=True)
    for option in value['options']:
        if not isinstance(option, dict):
            _bad('Die Frageoptionen müssen Objekte sein')
        _string(option.get('label'), 'option label', 500, required=True)
        if 'description' in option:
            _string(option['description'], 'option description', 1000)
    if 'multi' in value and type(value['multi']) is not bool:
        _bad('Die Mehrfachauswahl muss wahr oder falsch sein')
    if len(json.dumps(value, ensure_ascii=False)) > 8192:
        _bad('Die Frage ist zu lang')
    _digest(value)


def checkpoint(owner, work_id, run_id, revision, plan=None, question=None, now_text=None):
    if plan is not None:
        _string(plan, 'plan', 8192)
    if question is not None:
        _question(question)
    if now_text is not None:
        _string(now_text, 'now_text', 8000)
    with _transaction() as db:
        row = _owned(db, owner, work_id)
        if not _current(row, run_id, revision):
            return False
        if plan is not None:
            row.plan = plan
        if question is not None:
            row.question = question
        if now_text is not None:
            row.now_text = now_text
        row.updated_at = utcnow_naive()
        return True


def _end(row, result, success=None, *, partial=False):
    pending_effect = bool(row.pending_tool and row.pending_tool.get('effectful'))
    if pending_effect:
        row.uncertain_action = True
        row.turn_status = 'interrupted'
    elif success is None:
        row.turn_status = 'interrupted'
    elif not success:
        row.turn_status = 'failed'
    elif row.question:
        row.turn_status = 'waiting'
    elif partial:
        row.turn_status = 'partial'
    else:
        row.state, row.turn_status = 'done', None
    row.result = result
    row.run_id = row.process_id = None
    row.updated_at = utcnow_naive()
    if row.state != 'open':
        _forget(row)


def _forget(row):
    """What a job needs to go on (the request with its words, what it must not repeat) goes when it is over."""
    row.pending_tool = None
    object_session(row).query(AgentWorkRun).filter_by(work_id=row.id).delete(synchronize_session=False)


def finish(owner, work_id, run_id, revision, success, result, *, clear_question=False, partial=False):
    if type(success) is not bool:
        _bad('Erfolg muss wahr oder falsch sein')
    _string(result, 'result', 64000)
    with _transaction() as db:
        row = _owned(db, owner, work_id)
        if not _current(row, run_id, revision):
            return False
        if success and clear_question:
            row.question = None
        _end(row, result, success, partial=partial)
        return True


def interrupt(owner, work_id, run_id, revision, result=''):
    _string(result, 'result', 64000)
    with _transaction() as db:
        row = _owned(db, owner, work_id)
        if not _current(row, run_id, revision):
            return False
        _end(row, result)
        return True


def stop(owner, work_id, expected_revision=None):
    if expected_revision is not None:
        _revision(expected_revision)
    with _transaction() as db:
        row = _owned(db, owner, work_id)
        if expected_revision is not None and row.revision != expected_revision:
            _bad('Der Auftrag wurde zwischenzeitlich geändert', 409)
        if row.state == 'open':
            if row.pending_tool and row.pending_tool.get('effectful'):
                row.uncertain_action = True
            row.revision += 1
            row.state, row.turn_status = 'cancelled', None
            row.run_id = row.process_id = None
            row.updated_at = utcnow_naive()
            _forget(row)
            db.flush()
        return _dto(row)


def _leave(row, status, now_text=None):
    """End the running turn of an open job without ending the job."""
    if row.pending_tool and row.pending_tool.get('effectful'):
        row.uncertain_action = True
    row.revision += 1
    row.turn_status = status
    row.run_id = row.process_id = None
    row.updated_at = utcnow_naive()
    if now_text is not None:
        row.now_text = now_text


def pause(owner, work_id, *, held=False, reason=None):
    """Set a job aside; its running turn is no longer current. Another status stays as it is for „Alle anhalten“: a job
    that waits for an answer or failed is not the switch's to take back."""
    with _transaction() as db:
        row = _owned(db, owner, work_id)
        if row.state != 'open' or row.turn_status == 'paused' or held and row.turn_status not in ('queued', 'running'):
            return _dto(row), False
        _leave(row, 'held' if held else 'paused', reason)
        db.flush()
        return _dto(row), True


def queue(owner, work_id, message, *, expected=None, despite_unclear=None, cap_month=None):
    """The next run of an open job: ``message`` is what the person said ('' goes on where it was). The running turn,
    if any, ends here. A click or a word of the person renews the automatic resumes."""
    message = _string(message, 'input', 8000)
    with _transaction() as db:
        row = _owned(db, owner, work_id)
        if expected is not None and row.revision != expected:
            _bad('Der Auftrag wurde zwischenzeitlich geändert', 409)
        if row.state != 'open':
            _bad('Erledigte oder gestoppte Aufträge benötigen einen neuen Auftrag', 409)
        if row.uncertain_action or row.pending_tool and row.pending_tool.get('effectful'):
            _go_on_despite(row, despite_unclear)
        run = db.get(AgentWorkRun, work_id)
        if run is None:
            _bad('Dieser Auftrag läuft nur im Gespräch weiter.', 409)
        if not message.strip() and row.turn_status == 'waiting' and row.question:
            _bad('Bitte zuerst auf die Frage antworten.', 422)
        run.message, run.attempts = message or run.message, 0
        run.cap_month = cap_month or run.cap_month
        _leave(row, 'queued')
        db.flush()
        return _dto(row)


def save_run(owner, work_id, body, message):
    with _transaction() as db:
        _owned(db, owner, work_id)
        run = db.get(AgentWorkRun, work_id)
        if run is None:
            db.add(AgentWorkRun(work_id=work_id, owner=owner, body=body, message=message, attempts=0))


def take_run(owner, work_id):
    """What the next run of a queued job gets: (body, message, revision), or None when it is not to be started."""
    with _transaction() as db:
        row = _owned(db, owner, work_id)
        run = db.get(AgentWorkRun, work_id)
        if run is None or row.state != 'open' or row.turn_status != 'queued' or row.uncertain_action:
            return None
        return dict(run.body), run.message, row.revision


def delivered(owner, work_id, message):
    """The run has the person's words in its chat: a later resume goes on where the job stands."""
    with _transaction() as db:
        run = db.get(AgentWorkRun, work_id)
        if run is not None and run.owner == owner and run.message == message:
            run.message = ''


def cap_allowed(owner, work_id, month):
    with _transaction() as db:
        run = db.get(AgentWorkRun, work_id)
        return bool(run and run.owner == owner and run.cap_month == month)


def trashed_chats(owner):
    """Chats in the Papierkorb that still have a job to stop."""
    with _transaction() as db:
        rows = db.query(AgentWork.session_id, AgentWork.parent_session_id).filter(
            AgentWork.owner == owner, AgentWork.state == 'open', AgentWork.turn_status.in_(('queued', 'running'))
        )
        wanted = {chat for row in rows for chat in row if chat}
        kept = db.query(Session.id).filter(Session.id.in_(wanted), not_in_trash(Session.id))
        return sorted(wanted - {chat for (chat,) in kept})


def pause_for_session(owner, session_id):
    """The chat of jobs goes into the Papierkorb: those that run or wait to start are paused. Returns their ids."""
    with _transaction() as db:
        rows = db.query(AgentWork).filter(
            AgentWork.owner == owner,
            AgentWork.state == 'open',
            AgentWork.turn_status.in_(('queued', 'running', 'held')),
            or_(AgentWork.session_id == session_id, AgentWork.parent_session_id == session_id),
        )
        found = []
        for row in rows:
            _leave(row, 'paused')
            found.append(row.id)
        return found


def forget_owner(owner):
    """A deleted account keeps no saved request."""
    with _transaction() as db:
        db.query(AgentWorkRun).filter_by(owner=owner).delete(synchronize_session=False)


def queued(owner=None):
    """(owner, id) of the jobs waiting to start, the longest waiting first. Reads only."""
    from myai import assistant

    with assistant.SessionLocal() as db:
        query = (
            db.query(AgentWork.owner, AgentWork.id)
            .join(AgentWorkRun, AgentWorkRun.work_id == AgentWork.id)
            .filter(
                AgentWork.state == 'open',
                AgentWork.turn_status == 'queued',
                not_in_trash(AgentWork.session_id),
                or_(AgentWork.parent_session_id.is_(None), not_in_trash(AgentWork.parent_session_id)),
            )
        )
        if owner is not None:
            query = query.filter(AgentWork.owner == owner)
        return [tuple(row) for row in query.order_by(AgentWork.updated_at)]


def resumed(owner, work_id):
    """Whether the next run of this job would be one MyAI starts by itself after a restart."""
    with _transaction() as db:
        _owned(db, owner, work_id)
        run = db.get(AgentWorkRun, work_id)
        return bool(run and run.attempts)


def release_held(owner):
    """„Alle fortsetzen“: the jobs that switch set aside wait to start again."""
    with _transaction() as db:
        rows = db.query(AgentWork).filter_by(owner=owner, state='open', turn_status='held').all()
        for row in rows:
            row.turn_status = 'queued'
            row.updated_at = utcnow_naive()
        return len(rows)


def held(owner, work_id):
    """A job created while „Alle anhalten“ is on waits with the others."""
    with _transaction() as db:
        row = _owned(db, owner, work_id)
        if row.state == 'open' and row.turn_status == 'queued':
            row.turn_status = 'held'
        return _dto(row)


def recover(process_id):
    _string(process_id, 'process_id', 128, required=True)
    with _transaction() as db:
        rows = (
            db.query(AgentWork)
            .join(Session, AgentWork.session_id == Session.id)
            .filter(AgentWork.owner == Session.owner, AgentWork.state == 'open', AgentWork.turn_status == 'running')
            .all()
        )
        count = 0
        for row in rows:
            if row.process_id == process_id:
                continue
            count += 1
            run = db.get(AgentWorkRun, row.id)
            unclear = row.uncertain_action or row.pending_tool and row.pending_tool.get('effectful')
            if run is None or unclear or run.attempts >= RESUME_ATTEMPTS:
                _end(row, row.result)
                continue
            run.attempts += 1
            _leave(row, 'queued', RESTARTED)
        return count


def _tool(name, command):
    _string(name, 'name', 128, required=True)
    if isinstance(command, str):
        try:
            args = json.loads(command)
        except (ValueError, TypeError):
            args = None
    else:
        args = command
    digest = _digest(command)
    action = args.get('action', '') if isinstance(args, dict) else ''
    action = action.replace('-', '_').strip().lower() if isinstance(action, str) else ''
    safe = (
        name
        in {
            'web_search',
            'web_fetch',
            'search_chats',
            'search_literature',
            'read_attachment',
            'ask_user',
            'update_plan',
            'delegate_team',
        }
        # A mail draft only opens in the mail window; nothing is saved at the provider (mail_tool._draft).
        or name == 'manage_mail'
        and action in {'search', 'read', 'draft', 'show'}
        or name == 'manage_documents'
        and action in {'search', 'read', 'read_many'}
        or name in {'manage_notes', 'manage_todos'}
        and action in {'list', 'search', 'find', 'view', 'read'}
        or name == 'manage_calendar'
        and action in {'list_calendars', 'list_events', 'get_event'}
        or name == 'manage_memory'
        and action in {'list', 'search'}
        or name == 'manage_contacts'
        and action == 'find'
        or name == 'delegate_task'
        and isinstance(args, dict)
        and args.get('role') in {'research', 'deep_research'}
    )
    return {'name': name, 'command_hash': digest, 'description': name[:128], 'effectful': not safe}


def tool_started(owner, work_id, run_id, revision, name, command):
    pending = _tool(name, command)
    with _transaction() as db:
        row = _owned(db, owner, work_id)
        if not _current(row, run_id, revision):
            return False
        before = row.pending_tool or {}
        if before.get('effectful'):
            row.uncertain_action = True
            return False
        if row.creation_id.startswith(CHAT_CREATION_PREFIX):
            # A job from a chat changes nothing by itself (permission_ask): no outcome of it could be unclear.
            pending['effectful'] = False
        if pending['effectful'] and pending['command_hash'] in before.get('unclear', []):
            return False
        if before.get('unclear'):
            pending['unclear'] = before['unclear']
        row.pending_tool = pending
        row.updated_at = utcnow_naive()
        return True


def tool_finished(owner, work_id, run_id, revision, name, command, exit_code, *, not_run=False):
    pending = _tool(name, command)
    with _transaction() as db:
        row = _owned(db, owner, work_id)
        if not _current(row, run_id, revision):
            return False
        if (
            not row.pending_tool
            or row.pending_tool.get('name') != name
            or row.pending_tool.get('command_hash') != pending['command_hash']
        ):
            return False
        if type(exit_code) is int and exit_code == 0 or not_run or not row.pending_tool.get('effectful'):
            earlier = row.pending_tool.get('unclear')
            row.pending_tool = {'unclear': earlier} if earlier else None
        else:
            row.uncertain_action = True
        row.updated_at = utcnow_naive()
        return True


def retire_for_session(db, owner, session_id):
    """Retire work tied to an owned session in the caller's transaction.

    Return owner/work pairs to revoke only after that transaction commits.
    """
    if not db.query(Session.id).filter_by(id=session_id, owner=owner).first():
        return []
    owned = db.query(AgentWork).filter_by(owner=owner, session_id=session_id).all()
    children = (
        db.query(AgentWork)
        .join(Session, AgentWork.session_id == Session.id)
        .filter(AgentWork.owner == owner, Session.owner == owner, AgentWork.parent_session_id == session_id)
        .all()
    )
    affected = {(row.owner, row.id) for row in owned + children}
    for row in children:
        if row.state == 'open':
            if row.pending_tool and row.pending_tool.get('effectful'):
                row.uncertain_action = True
            row.revision += 1
            row.state, row.turn_status = 'cancelled', None
            row.run_id = row.process_id = None
            row.updated_at = utcnow_naive()
            row.pending_tool = None
        row.parent_session_id = None
    for row in owned:
        db.query(AgentWorkInput).filter_by(work_id=row.id).delete(synchronize_session=False)
        db.query(AgentWorkRun).filter_by(work_id=row.id).delete(synchronize_session=False)
        db.delete(row)
    db.flush()
    return list(affected)
