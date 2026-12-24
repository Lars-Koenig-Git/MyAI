"""„Wartet auf dich“: everything that waits for the signed-in person, in one list.

It gathers what other modules keep and decides nothing: each item names the place (``target``) where the person sees
the whole matter and answers it. „Läuft gerade“ lists beside it what works right now, and what the person set aside;
stopping and going on there use the routes of the module concerned.

- Saved jobs (``myai.agent_work``) that rest until the person answers, continues or stops them.
- Permission cards in a chat (``myai.permission_ask``) that nobody answered yet: „Darf ich … künftig direkt …?“.
- Automations (``myai.schedules``) whose newest run, as the automation is now, waits for the person or left open
  whether a change took effect. A deleted automation has no runs, a changed one starts afresh.
- Questions „Darf ich mir das merken?“ (``myai.about_me``).

A project sheet asks nothing (``myai.project_sheet`` keeps no open questions), so it adds nothing here.
"""

from datetime import timedelta, timezone
import json
import re

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

import myai.base.database as _database
from myai import about_me, action_log, agent_work, run_lifecycle, run_states, schedule_runs, schedules
from myai.automation_pause import paused
from myai.base.database import AgentWork, ChatMessage, PendingExternalAction, Session, TrashEntry, utcnow_naive
from myai.permission_ask import ASK
from myai.schedules import Schedule

router = APIRouter(prefix='/api/myai/assistant/waiting')
WORK, PERMISSION, AUTOMATION, LEARNING = 'work', 'permission', 'automation', 'learning'
RESEARCH = 'research'
MOST = 50
TITLE_CHARS = 120
REASON_CHARS = 240
UNCERTAIN = 'Unklar, ob eine Aktion schon ausgeführt wurde. Prüfe das Ziel; im Gespräch geht es weiter.'
FAILED = 'Nicht fertig geworden. Sag, wie es weitergeht, oder stoppe den Auftrag.'
INTERRUPTED = 'Unterbrochen. Sag, wie es weitergeht, oder stoppe den Auftrag.'
PARTIAL = 'Noch nicht fertig. Sieh dir den Zwischenstand an; mit „Weiter“ geht es weiter.'


def _short(text, limit):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + '…'


def _item(kind, ident, title, reason, at, target):
    return {
        'id': f'{kind}:{ident}',
        'kind': kind,
        'title': _short(title, TITLE_CHARS),
        'reason': _short(reason, REASON_CHARS),
        'at': at,
        'target': target,
    }


def _iso(moment):
    """The database keeps UTC without saying so."""
    return moment.replace(tzinfo=timezone.utc).isoformat() if moment else None


def _in_trash(owner):
    from myai.trash import CHAT

    return select(TrashEntry.item_id).where(TrashEntry.kind == CHAT, TrashEntry.owner == owner)


def _work_reason(row):
    if row.uncertain_action:
        return UNCERTAIN
    question = row.question.get('question') if isinstance(row.question, dict) else None
    return question or {'failed': FAILED, 'partial': PARTIAL}.get(row.turn_status, INTERRUPTED)


def _work(db, owner):
    # Only the columns shown here: a job's result can be long.
    rows = (
        db.query(
            AgentWork.id,
            AgentWork.title,
            AgentWork.session_id,
            AgentWork.parent_session_id,
            AgentWork.question,
            AgentWork.uncertain_action,
            AgentWork.turn_status,
            AgentWork.updated_at,
        )
        .join(Session, AgentWork.session_id == Session.id)
        .filter(
            AgentWork.owner == owner,
            Session.owner == owner,
            AgentWork.state == 'open',
            AgentWork.turn_status.in_(agent_work.RESTING),
            Session.id.not_in(_in_trash(owner)),
        )
        .all()
    )
    deleted = set(db.scalars(_in_trash(owner)))
    return [
        _item(
            WORK,
            row.id,
            row.title,
            _work_reason(row),
            _iso(row.updated_at),
            # The card with the question stands in the chat the job was given in.
            {'type': 'chat', 'session_id': row.parent_session_id or row.session_id, 'work_id': row.id},
        )
        for row in rows
        if row.parent_session_id not in deleted
    ]


def _payload(raw):
    try:
        value = json.loads(raw or '{}')
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _open_asks(db, owner):
    """The unanswered permission cards of this person: id → what the card holds."""
    return {
        ident: _payload(raw)
        for ident, raw in db.query(PendingExternalAction.id, PendingExternalAction.payload).filter(
            PendingExternalAction.owner == owner,
            PendingExternalAction.action == ASK,
            PendingExternalAction.status == action_log.PENDING,
            PendingExternalAction.created_at >= utcnow_naive() - timedelta(days=action_log.UNDO_DAYS),
        )
    }


def _run_cards(db, run):
    """The ids of the permission cards this run's answer in the chat carries."""
    meta = _payload(db.query(ChatMessage.meta_data).filter_by(id=run.message_id).scalar())
    cards = [event.get('confirmation') for event in meta.get('tool_events') or () if isinstance(event, dict)]
    return {card.get('id') for card in cards if isinstance(card, dict)}


def _permission_open(waiting, own):
    """Whether the card with the permission this run asked for is still unanswered."""
    # Everything in the background shares one open question per area: this run's may stand on an earlier run's card.
    return bool(own & waiting.keys()) if own else any(payload.get('background') for payload in waiting.values())


def _automations(db, owner, waiting, listed):
    """``listed`` collects the cards of the runs shown here, so the chat's own list does not show them twice."""
    found, resting = [], paused(owner)
    for row in db.query(Schedule).filter_by(owner=owner).all():
        run = schedule_runs.latest(db, row.id, *run_states.ENDED, *run_states.IN_FLIGHT)
        if run is None or run.state not in (run_states.NEEDS_USER, run_states.OUTCOME_UNCLEAR):
            continue
        # The answer began: what is open stands in the chat. Otherwise a setting is missing, which the card names.
        in_chat = run.step != schedule_runs.CHECKING and run.message_id is not None
        if run.state == run_states.NEEDS_USER:
            own = _run_cards(db, run) if in_chat else set()
            if in_chat and not _permission_open(waiting, own):
                continue
            listed |= own
            # Switched off on its own or with „Alle anhalten“ it needs no setting; a one-time plan has just run.
            if not in_chat and (resting or not (row.active or schedules._done(row))):
                continue
        chat = in_chat and (
            db.query(Session.id)
            .filter(Session.id == run.session_id, Session.owner == owner, Session.id.not_in(_in_trash(owner)))
            .scalar()
        )
        target = {'type': 'automation', 'schedule_id': row.id, 'session_id': chat or None}
        found.append(_item(AUTOMATION, row.id, row.title, run.result, _iso(run.ended_at), target))
    return found


def _permissions(db, owner, waiting, listed):
    """Cards in a chat the person is in: the chat's own question, not one of an automation or a saved job."""
    asks = {
        ident: payload
        for ident, payload in waiting.items()
        if ident not in listed and not payload.get('background') and isinstance(payload.get('chat'), str)
    }
    if not asks:
        return []
    rows = db.query(PendingExternalAction.id, PendingExternalAction.created_at).filter(
        PendingExternalAction.id.in_(asks), PendingExternalAction.owner == owner
    )
    chats = set(
        db.scalars(
            select(Session.id).where(
                Session.owner == owner,
                Session.id.in_({payload['chat'] for payload in asks.values()}),
                Session.id.not_in(_in_trash(owner)),
            )
        )
    )
    # Only what the card itself shows: its question and what it would do now; never what it holds to run.
    return [
        _item(
            PERMISSION,
            ident,
            asks[ident].get('summary') or asks[ident].get('question') or '',
            asks[ident].get('question'),
            _iso(created),
            {'type': 'chat', 'session_id': asks[ident]['chat'], 'entry_id': ident},
        )
        for ident, created in rows
        if asks[ident]['chat'] in chats
    ]


def _learning(owner):
    return [
        _item(
            LEARNING,
            asked['key'],
            f'Über dich: {asked["name"]}',
            asked['text'],
            about_me._datetime(asked['at']),
            {'type': 'about_me', 'key': asked['key']},
        )
        for asked in about_me.asked_list(about_me.stored(owner))
    ]


def waiting_items(owner, *, learning=True):
    """All that waits for this person: first what stands still without them, then what MyAI would like to remember;
    the newest first in each. ``learning``: whether the person may manage what MyAI remembers."""
    with _database.SessionLocal() as db:
        waiting, listed = _open_asks(db, owner), set()
        work = _work(db, owner) + _automations(db, owner, waiting, listed) + _permissions(db, owner, waiting, listed)
    questions = _learning(owner) if learning else []
    return [
        item for group in (work, questions) for item in sorted(group, key=lambda item: item['at'] or '', reverse=True)
    ]


_STEP = re.compile(r'^\s*(?:[-*]\s*)?\[([ xX])\]', re.M)
_WORKING = ('queued', 'running') + agent_work.SET_ASIDE


def _stand(row, waits_for_switch):
    """Where a job stands, in everyday words."""
    if row.turn_status == 'paused':
        return row.now_text if row.now_text == agent_work.CAP_REACHED else 'Angehalten.'
    if row.turn_status == 'held' or waits_for_switch and row.turn_status == 'queued':
        return 'Angehalten, weil „Alle anhalten“ an ist.'
    marks = _STEP.findall(row.plan or '')
    done = f'{sum(mark in "xX" for mark in marks)} von {len(marks)} Schritten erledigt. ' if marks else ''
    if row.turn_status == 'queued':
        return done + (row.now_text or 'Startet gleich.')
    return done + (row.now_text or 'Arbeitet daran.')


def _running_work(db, owner, waits_for_switch):
    rows = (
        db.query(
            AgentWork.id,
            AgentWork.title,
            AgentWork.session_id,
            AgentWork.parent_session_id,
            AgentWork.plan,
            AgentWork.now_text,
            AgentWork.turn_status,
            AgentWork.revision,
            AgentWork.uncertain_action,
            AgentWork.updated_at,
        )
        .join(Session, AgentWork.session_id == Session.id)
        .filter(
            AgentWork.owner == owner,
            Session.owner == owner,
            AgentWork.state == 'open',
            AgentWork.turn_status.in_(_WORKING),
            Session.id.not_in(_in_trash(owner)),
        )
        .order_by(AgentWork.updated_at.desc())
        .limit(MOST)
        .all()
    )
    found = []
    for row in rows:
        aside = row.turn_status in agent_work.SET_ASIDE or waits_for_switch and row.turn_status == 'queued'
        item = _item(
            WORK,
            row.id,
            row.title,
            _stand(row, waits_for_switch),
            _iso(row.updated_at),
            {'type': 'chat', 'session_id': row.parent_session_id or row.session_id, 'work_id': row.id},
        )
        # A job with an open action stays where the person checks it; nothing goes on from the list.
        capped = row.turn_status == 'paused' and row.now_text == agent_work.CAP_REACHED
        item.update(work_id=row.id, revision=row.revision, aside=aside, steer=not row.uncertain_action, capped=capped)
        found.append(item)
    return found


def _running_automations(db, owner):
    found = []
    for run in schedule_runs.in_flight(db, owner=owner):
        row = db.get(Schedule, run.schedule_id)
        if row is None or row.owner != owner:
            continue
        stand = 'Wartet, bis es an der Reihe ist.' if run.state == run_states.QUEUED else 'Läuft gerade.'
        item = _item(
            AUTOMATION,
            row.id,
            row.title,
            stand,
            _iso(run.started_at or run.created_at),
            {'type': 'automation', 'schedule_id': row.id, 'session_id': None},
        )
        item['schedule_id'] = row.id
        found.append(item)
    return found


def _running_research(owner):
    found = []
    for session_id, question in run_lifecycle.researches(owner):
        item = _item(
            RESEARCH, session_id, question, 'Recherchiert gerade.', None, {'type': 'chat', 'session_id': session_id}
        )
        item['session_id'] = session_id
        found.append(item)
    return found


def running_items(owner):
    """What works for this person right now, and the jobs set aside. Reads only."""
    with _database.SessionLocal() as db:
        work = _running_work(db, owner, paused(owner))
        return work + _running_automations(db, owner) + _running_research(owner)


@router.post('/research/{session_id}/stop')
async def stop_research(session_id: str, request: Request):
    from myai.assistant import _owner

    owner = _owner(request)
    if session_id not in {sid for sid, _ in run_lifecycle.researches(owner)}:
        raise HTTPException(404, 'Diese Recherche läuft nicht mehr.')
    await run_lifecycle.cancel_owned_run(owner, session_id)
    return {'stopped': True}


@router.get('')
def read_waiting(request: Request):
    from myai.assistant import _owner

    owner = _owner(request)
    try:
        about_me._person(request)
        learning = True
    except HTTPException:
        learning = False  # „Über dich“ is closed to this person or caller; the rest is not
    items = waiting_items(owner, learning=learning)
    return {
        'items': items[:MOST],
        'total': len(items),
        'truncated': len(items) > MOST,
        'running': running_items(owner),
    }
