"""Stage an entry for a connected calendar the model named through the existing approval."""

from contextvars import ContextVar
from datetime import timezone
import json
import re

from fastapi import HTTPException
from pydantic import ValidationError


# The record of a chat turn that may enter appointments (it keeps the preview of this turn); None anywhere else.
turn = ContextVar('myai_calendar_chat_turn', default=None)
ONE_AT_A_TIME = 'Für verbundene Kalender bitte einen einzelnen Termin mit action=create_event vorbereiten.'
_PROVIDER_NAMES = {'google': 'google', 'outlook': 'microsoft', 'microsoft': 'microsoft'}


def connected_target(owner, args):
    """The connected calendars a create call names in „calendar“; None: the entry belongs into MyAI's own calendar."""
    from myai.base.database import CalendarCal, SessionLocal
    from myai.calendar_write_access import list_targets

    named = args.get('calendar_href') or args.get('calendar')
    if not owner or not isinstance(named, str) or not named.strip():
        return None
    named = ' '.join(named.casefold().split())
    with SessionLocal() as db:
        own = db.query(CalendarCal).filter_by(owner=owner, source='local').all()
        if any(named == (cal.name or '').casefold() or cal.id.casefold().startswith(named) for cal in own):
            return None
    targets = list_targets(owner)
    exact = [
        item
        for item in targets
        if named == item['name'].casefold() or (len(named) >= 8 and item['calendar_id'].casefold().startswith(named))
    ]
    if exact:
        return exact
    providers = {_PROVIDER_NAMES[word] for word in re.findall(r'google|outlook|microsoft', named)}
    if not providers:
        return None
    found = [item for item in targets if item['provider'] in providers]
    return [item for item in found if item['name'].casefold() in named] or found


def batch_names_connected(owner, args):
    """Whether one of several entries at once names a connected calendar, itself or through the call."""
    outer = {key: args[key] for key in ('calendar_href', 'calendar') if args.get(key)}
    return any(
        connected_target(owner, event if event.get('calendar_href') or event.get('calendar') else {**event, **outer})
        is not None
        for event in args['events']
        if isinstance(event, dict)
    )


async def stage_chat_event(owner, targets, args, start, end, *, all_day, is_utc):
    from myai.calendar_write import Appointment, PreviewRequest, stage
    from myai.engine.user_time import user_timezone

    def error(text):
        return {'error': text, 'exit_code': 1}

    current = turn.get()
    if current is None:
        return error('Termine für verbundene Kalender bereitet MyAI nur im Chat vor.')
    wanted = json.dumps([args.get('summary'), str(start), str(end), args.get('calendar')])
    if current.get('wanted') == wanted:
        return current['result']
    if current:
        return error('Bitte bereite einen einzelnen Termin pro Vorschau vor.')
    if any(args.get(key) for key in ('rrule', 'attendees', 'guests')) or args.get('reminder_minutes') is not None:
        return error(
            'Die Vorschau für verbundene Kalender unterstützt einfache Einzeltermine ohne Gäste oder Erinnerungen.'
        )
    if not targets:
        return error('Verbinde und wähle zuerst einen Kalender dieses Anbieters in den Kalenderkonten aus.')
    if len(targets) > 1:
        names = ', '.join(f'„{item["name"]}“' for item in targets[:8])
        return error(f'Es gibt mehrere passende Kalender: {names}. Frage, in welchen der Termin soll.')
    [calendar] = targets
    if not calendar['authorized']:
        return error('Erteile diesem Kalender in den Kalenderkonten die Schreibfreigabe.')

    def stamp(value):
        if all_day:
            return value.date().isoformat()
        zone = timezone.utc if is_utc else user_timezone()
        return value.replace(tzinfo=zone).astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')

    try:
        event = Appointment(
            summary=args.get('summary'),
            dtstart=stamp(start),
            dtend=stamp(end),
            all_day=all_day,
            location=args.get('location') or '',
            description=args.get('description') or '',
        )
        preview = await stage(calendar['calendar_id'], PreviewRequest(action='create', event=event), owner)
    except HTTPException as exc:
        return error(exc.detail if isinstance(exc.detail, str) else 'Terminvorschau konnte nicht erstellt werden.')
    except (ValidationError, ValueError, OverflowError):
        return error('Titel, Zeit oder Details des Termins sind ungültig.')
    row = {
        'action': 'create',
        'status': 'pending approval',
        'summary': preview['event']['title'],
        'dtstart': event.dtstart,
        'dtend': event.dtend,
        'all_day': all_day,
        'calendar': preview['calendar'],
        'location': event.location,
        'review': {'id': preview['id']},
    }
    result = {
        'response': 'Terminvorschau bereit. Der Termin wird erst nach deiner Bestätigung gespeichert.',
        'chat_cards': {'kind': 'calendar', 'rows': [row]},
        'exit_code': 0,
    }
    current.update(wanted=wanted, result=result)
    return result
