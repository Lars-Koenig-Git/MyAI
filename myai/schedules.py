"""Zeitpläne (A3) and Automationen (U3): MyAI runs a saved request at set times, each in its own chat.

A planned request may do what the chat may (A1 rights, protocol,
outward actions only after a click), writes into its own chat with a notice,
runs with the current main model, and "Nachfassen" checks by a set time
whether someone answered a mail (``myai.mail_followup``, without a model).
Each run is reserved, held and ended in ``myai.schedule_runs``. Plain reminders stay calendar entries with a
reminder. Schedules run while MyAI runs; a missed time runs once when MyAI is
back (A4 later keeps MyAI running with the window closed).

Simple agent tasks for people without technical knowledge.
Each automation may pick its model, a personality and an extra instruction,
and whether it may look things up on the web or research thoroughly.

For someone who does not know what an automation is. In
plain steps the person says where MyAI looks (the web, only some pages, own
mails, documents, calendar), how the result looks, whether only news count,
where the result goes (its chat or a document kept up to date), how often it
runs (also every few hours or monthly) and when a notice comes.
"""

import asyncio
from calendar import monthrange
from contextlib import aclosing, contextmanager, nullcontext, suppress
from contextvars import Context, ContextVar
from dataclasses import dataclass, replace as changed
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import logging
import re
from types import SimpleNamespace
from typing import Literal
from urllib.parse import quote, urlsplit, urlunsplit
import uuid
from zoneinfo import ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr
from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text, event, inspect, text as sql_text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import object_session

import myai.base.database as _database
from myai.base.database import Base, ChatMessage, PendingExternalAction, Session
from myai.engine.user_time import resolve_user_timezone
from myai.wall_time import at_wall_time

from myai import phone_notices, run_completion, run_states, schedule_runs, usage_costs
from myai.assistant_context import without_thinking
from myai.assistant_turn_texts import PLACEHOLDERS
from myai.schedule_runs import DUE, MANUAL, RunBusy, RunLost, ScheduleRun

router = APIRouter(prefix='/api/myai/assistant/schedules')
logger = logging.getLogger(__name__)
TOOL = 'manage_schedules'
TASK, REPLY = 'task', 'reply_check'
DAYS = ('mo', 'di', 'mi', 'do', 'fr', 'sa', 'so')
_DAY_NAMES = ('montags', 'dienstags', 'mittwochs', 'donnerstags', 'freitags', 'samstags', 'sonntags')
POLL_SECONDS = 30
RUN_SECONDS = 15 * 60
# A run past this is held by nobody any more: every run ends after RUN_SECONDS.
LEASE = timedelta(seconds=RUN_SECONDS + 300)
MAX_PER_OWNER = 50
_ADDRESS = re.compile(r'^[^@\s<>"]{1,64}@[^@\s<>"]{1,255}$')
# Set while a schedule runs: a planned request does not plan further ones.
running = ContextVar('myai_schedule_running', default=None)


class Schedule(Base):
    __tablename__ = 'myai_schedules'
    id = Column(String(36), primary_key=True)
    owner = Column(String, nullable=False, index=True)
    title = Column(String(120), nullable=False)
    kind = Column(String(16), nullable=False)
    request = Column(Text, nullable=False, default='')
    sender = Column(String(320))
    since = Column(DateTime)
    repeat = Column(String(8), nullable=False)
    weekdays = Column(String(20), nullable=False, default='')
    day = Column(String(10))
    local_time = Column(String(5), nullable=False)
    timezone_name = Column(String(80), nullable=False)
    active = Column(Boolean, nullable=False, default=True)
    next_run = Column(DateTime)
    last_run = Column(DateTime)
    last_result = Column(String(300))
    session_id = Column(String(100))
    created_at = Column(DateTime, nullable=False)
    # U3: how it runs. Empty provider = the main model; empty persona = none.
    provider = Column(String(40), nullable=False, default='')
    persona = Column(String(100), nullable=False, default='')
    instruction = Column(Text, nullable=False, default='')
    research = Column(String(8), nullable=False, default='web')
    # A6: a published skill the automation applies each time; empty = none.
    skill = Column(String(120), nullable=False, default='')
    # U3b: own places to look (mail, documents, calendar), only these pages,
    # the shape of the result, only news, notice and where the result goes.
    sources = Column(String(40), nullable=False, default='')
    sites = Column(Text, nullable=False, default='')
    style = Column(String(10), nullable=False, default='')
    only_new = Column(Boolean, nullable=False, default=False)
    notify = Column(String(8), nullable=False, default='always')
    output = Column(String(8), nullable=False, default='chat')
    # U3b: every few hours (from local_time until end_time) or monthly on a day.
    every_hours = Column(Integer, nullable=False, default=0)
    end_time = Column(String(5), nullable=False, default='')
    month_day = Column(Integer, nullable=False, default=0)
    # Monthly without a fixed day: the last day of the month, or its first or last working day (MONTH_RULES).
    month_rule = Column(String(16), nullable=False, default='')
    # Paused until this day (YYYY-MM-DD in the automation's time zone): next_run lies behind it; '' = no such pause.
    paused_until = Column(String(10), nullable=False, default='')
    # The document a "Dokument" automation keeps up to date; made on the first run.
    document_id = Column(String(36))
    # "Nur Neues" without a model: a fingerprint of the places looked at, from the last finished run.
    source_mark = Column(String(64), nullable=False, default='')
    # „Nur wenn wichtig“ (notify = important): what counts as important in the person's words; '' = the usual things.
    important = Column(String(300), nullable=False, default='')
    # The one mailbox it reads (EmailAccount.id); '' = every connected one.
    mailbox_id = Column(String(80), nullable=False, default='')
    # The document was the person's own choice: its heading stays theirs.
    document_chosen = Column(Boolean, nullable=False, default=False)


# off: no web; web: may look things up when web access is allowed (as before U3);
# deep: thorough research with sources (the chat's deep research).
RESEARCH = ('off', 'web', 'deep')
HOW = {
    'provider': '',
    'persona': '',
    'instruction': '',
    'research': 'web',
    'skill': '',
    'sources': '',
    'sites': '',
    'style': '',
    'only_new': False,
    'notify': 'always',
    'important': '',
    'output': 'chat',
    'mailbox_id': '',
}
WHEN = {'every_hours': 0, 'end_time': '', 'month_day': 0, 'month_rule': ''}
# Older rows and protocol entries lack the newer fields: they had these values.
DEFAULTS = {**HOW, **WHEN}
REPEATS = ('once', 'daily', 'weekly', 'hourly', 'monthly')
HOURS = (1, 2, 3, 4, 6, 8, 12)
# A day of each month that is no fixed number. Working days are Monday to Friday; public holidays are not known here.
MONTH_RULES = {'last': 'letzten Tag', 'first_workday': 'ersten Arbeitstag', 'last_workday': 'letzten Arbeitstag'}
# How many of the next times the card and the form name, and how long a pause with an end may last.
NEXT_RUNS = 3
MAX_PAUSE = timedelta(days=366)
SOURCES = ('mail', 'documents', 'calendar')
STYLES = ('', 'short', 'detailed', 'headlines', 'table')
NOTIFY = ('always', 'new', 'important', 'never')
OUTPUTS = ('chat', 'replace', 'append')
MAX_SITES = 10
NOTHING_NEW = 'Nichts Neues.'
NOTHING_IMPORTANT = 'Nichts Wichtiges.'
# „Nur wenn wichtig“ without the person's own words.
IMPORTANT = 'eine Frist, eine deutliche Änderung oder etwas, das ich tun oder entscheiden muss'
# Plain words only: the person reads this request in the automation's chat; the model finds the
# matching tools by their German descriptions.
_SOURCE_TEXT = {
    'mail': 'meinen Mails',
    'documents': 'meinen Dokumenten und Notizen',
    'calendar': 'meinem Kalender und meinen Aufgaben',
}
_STYLE_TEXT = {
    'short': 'Fasse das Ergebnis in 3 bis 5 kurzen Stichpunkten zusammen.',
    'detailed': 'Schreibe einen übersichtlichen Bericht mit kurzen Abschnitten und Zwischenüberschriften.',
    'headlines': 'Nenne nur die Überschriften, je eine Zeile.',
    'table': 'Stelle das Ergebnis als Tabelle dar.',
}
# A collecting document keeps the newest results; older ones fall off the end.
DOCUMENT_LIMIT = 400_000
# A result starts with its date line; older results are cut off only there.
_RESULT_START = re.compile(r'^## \d{2}\.\d{2}\.\d{4}, \d{2}:\d{2}$', re.MULTILINE)
DEFINITION = (
    'title',
    'kind',
    'request',
    'sender',
    'repeat',
    'weekdays',
    'day',
    'local_time',
    'timezone_name',
    *WHEN,
    *HOW,
)
_PERSONA = re.compile(r'user-[A-Za-z0-9_-]{1,80}|[a-z][a-z0-9_]{0,39}')
_PROVIDER = re.compile(r'[a-z][a-z0-9_-]{0,39}')


def init_store(db):
    schedule_runs.init_store(db)
    run_completion.init_store(db)
    Schedule.__table__.create(db.connection(), checkfirst=True)
    columns = {column['name'] for column in inspect(db.connection()).get_columns(Schedule.__tablename__)}
    for name, kind in (
        ('provider', "VARCHAR(40) NOT NULL DEFAULT ''"),
        ('persona', "VARCHAR(100) NOT NULL DEFAULT ''"),
        ('instruction', "TEXT NOT NULL DEFAULT ''"),
        ('research', "VARCHAR(8) NOT NULL DEFAULT 'web'"),
        ('skill', "VARCHAR(120) NOT NULL DEFAULT ''"),
        ('sources', "VARCHAR(40) NOT NULL DEFAULT ''"),
        ('sites', "TEXT NOT NULL DEFAULT ''"),
        ('style', "VARCHAR(10) NOT NULL DEFAULT ''"),
        ('only_new', 'BOOLEAN NOT NULL DEFAULT 0'),
        ('notify', "VARCHAR(8) NOT NULL DEFAULT 'always'"),
        ('output', "VARCHAR(8) NOT NULL DEFAULT 'chat'"),
        ('every_hours', 'INTEGER NOT NULL DEFAULT 0'),
        ('end_time', "VARCHAR(5) NOT NULL DEFAULT ''"),
        ('month_day', 'INTEGER NOT NULL DEFAULT 0'),
        ('month_rule', "VARCHAR(16) NOT NULL DEFAULT ''"),
        ('paused_until', "VARCHAR(10) NOT NULL DEFAULT ''"),
        ('document_id', 'VARCHAR(36)'),
        ('source_mark', "VARCHAR(64) NOT NULL DEFAULT ''"),
        ('important', "VARCHAR(300) NOT NULL DEFAULT ''"),
        ('mailbox_id', "VARCHAR(80) NOT NULL DEFAULT ''"),
        ('document_chosen', 'BOOLEAN NOT NULL DEFAULT 0'),
    ):
        if name not in columns:
            db.execute(sql_text(f'ALTER TABLE myai_schedules ADD COLUMN {name} {kind}'))


def _db():
    return _database.SessionLocal()


def _now():
    return datetime.now(timezone.utc)


def _naive(instant):
    return instant.astimezone(timezone.utc).replace(tzinfo=None) if instant else None


def _aware(value):
    return value.replace(tzinfo=timezone.utc) if value else None


def _bad(message, code=422):
    raise HTTPException(code, message)


def next_run(plan, after):
    """The next run after `after` (aware), or None when nothing is left."""
    zone = resolve_user_timezone(plan['timezone_name'])
    at = time.fromisoformat(plan['local_time'])
    if plan['repeat'] == 'once':
        instant = at_wall_time(date.fromisoformat(plan['day']), at, zone)
        return instant if instant and instant > after else None
    start = after.astimezone(zone).date()
    if plan['repeat'] == 'monthly':
        year, month = start.year, start.month
        for _ in range(14):
            day = _month_date(plan, year, month)
            instant = at_wall_time(day, at, zone) if day >= start else None
            if instant and instant > after:
                return instant
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        return None
    weekdays = plan['weekdays'].split(',') if plan['weekdays'] else []
    every_day = plan['repeat'] not in ('weekly', 'hourly') or not weekdays
    days = set(range(7)) if every_day else {DAYS.index(name) for name in weekdays}
    for offset in range(8):
        day = start + timedelta(days=offset)
        if day.weekday() not in days:
            continue
        for slot in _slots(plan, at):
            instant = at_wall_time(day, slot, zone)
            if instant and instant > after:
                return instant
    return None


def next_runs(plan, after, count=NEXT_RUNS):
    """The next runs after `after`, at most ``count``; a one-time plan has only one."""
    runs = []
    while len(runs) < count and (upcoming := next_run(plan, after)) is not None:
        runs.append(upcoming)
        after = upcoming
    return runs


def _month_date(plan, year, month):
    """The day of this month a monthly plan runs on."""
    rule = plan.get('month_rule')
    if not rule:
        return date(year, month, plan['month_day'])
    days = [date(year, month, number + 1) for number in range(monthrange(year, month)[1])]
    if rule == 'last':
        return days[-1]
    workdays = [day for day in days if day.weekday() < 5]
    return workdays[0 if rule == 'first_workday' else -1]


def month_runs(plan):
    """How often it runs in an average month; None for what runs only once (or never, a damaged row)."""
    if plan['repeat'] == 'monthly':
        return 1
    if plan['repeat'] == 'once':
        return None
    days = len(plan['weekdays'].split(',')) if plan['weekdays'] else 7
    try:
        week = days * len(_slots(plan, time.fromisoformat(plan['local_time'])))
    except ValueError:
        return None
    return round(week * 365.25 / 7 / 12) or None


def _slots(plan, at):
    """The times of one day: one, or every few hours from the start until the end time."""
    if plan['repeat'] != 'hourly':
        return [at]
    end = time.fromisoformat(plan.get('end_time') or '23:59')
    if plan['every_hours'] not in HOURS:
        return []  # a damaged row never runs instead of looping
    wall, slots = datetime.combine(date(2000, 1, 1), at), []
    while wall.day == 1 and wall.time() <= end:
        slots.append(wall.time())
        wall += timedelta(hours=plan['every_hours'])
    return slots


def _text(value, name, limit, *, required=True):
    if value is None and not required:
        return ''
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        _bad(f'{name} fehlt oder ist zu lang (höchstens {limit} Zeichen).')
    if any(ord(char) < 32 and char not in '\n\t' for char in value):
        _bad(f'{name} enthält ungültige Zeichen.')
    return value.strip()


def definition(values, tz, *, now=False):
    """Check one plan from the chat tool or the settings form. ``now``: once, at this very moment."""
    if not isinstance(values, dict):
        _bad('Ungültiger Zeitplan.')
    if now:
        try:
            moment = _now().astimezone(resolve_user_timezone(tz))
        except (ValueError, ZoneInfoNotFoundError):
            _bad('Die Zeitzone wird nicht erkannt.')
        values = {**values, 'repeat': 'once', 'date': moment.date().isoformat(), 'time': moment.strftime('%H:%M')}
    kind = values.get('kind', TASK)
    if kind not in (TASK, REPLY):
        _bad('Unbekannte Art von Zeitplan.')
    plan = {'kind': kind, 'title': _text(values.get('title'), 'Der Name', 120)}
    # With a skill the request may stay empty: the skill says what to do.
    with_skill = kind == TASK and isinstance(values.get('skill'), str) and bool(values['skill'].strip())
    plan['request'] = _text(values.get('request'), 'Der Auftrag', 4000, required=not with_skill) if kind == TASK else ''
    plan['sender'] = None
    if kind == REPLY:
        sender = values.get('sender')
        if not isinstance(sender, str) or not _ADDRESS.fullmatch(sender.strip()):
            _bad('Bitte die vollständige Mailadresse angeben, von der die Antwort kommen soll.')
        plan['sender'] = sender.strip().lower()
    repeat = 'once' if kind == REPLY else values.get('repeat', 'once')
    if repeat not in REPEATS:
        _bad('Wiederholung muss einmal, täglich, wöchentlich, alle paar Stunden oder monatlich sein.')
    plan['repeat'] = repeat
    weekdays = values.get('weekdays') or []
    if repeat in ('weekly', 'hourly'):
        if (
            not isinstance(weekdays, list)
            or (repeat == 'weekly' and not weekdays)
            or any(day not in DAYS for day in weekdays)
        ):
            _bad('Bitte die Wochentage angeben (mo, di, mi, do, fr, sa, so).')
        plan['weekdays'] = ','.join(day for day in DAYS if day in weekdays)
    else:
        plan['weekdays'] = ''
    at = values.get('time')
    if not _clock(at):
        _bad('Bitte eine Uhrzeit wie 08:00 angeben.')
    plan['local_time'] = at
    plan.update(WHEN)
    if repeat == 'hourly':
        hours, end = values.get('every_hours'), values.get('end_time') or ''
        if not isinstance(hours, int) or isinstance(hours, bool) or hours not in HOURS:
            _bad('Bitte angeben, alle wie viele Stunden (1, 2, 3, 4, 6, 8 oder 12).')
        if end and (not _clock(end) or end <= at):
            _bad('Die Endzeit muss eine Uhrzeit nach dem Start sein, z. B. 20:00.')
        plan['every_hours'], plan['end_time'] = hours, end
    if repeat == 'monthly':
        day, rule = values.get('month_day'), values.get('month_rule') or ''
        if rule:
            if not isinstance(rule, str) or rule not in MONTH_RULES or day:
                _bad('Bitte einen Tag von 1 bis 28, den letzten Tag oder den ersten oder letzten Arbeitstag wählen.')
        elif not isinstance(day, int) or isinstance(day, bool) or not 1 <= day <= 28:
            _bad('Bitte einen Tag im Monat von 1 bis 28 angeben.')
        plan['month_day'], plan['month_rule'] = 0 if rule else day, rule
    plan['day'] = None
    if repeat == 'once':
        try:
            plan['day'] = date.fromisoformat(values.get('date')).isoformat()
        except (TypeError, ValueError):
            _bad('Bitte ein Datum wie 2026-12-24 angeben.')
    try:
        resolve_user_timezone(tz)
    except (ValueError, ZoneInfoNotFoundError):
        _bad('Die Zeitzone wird nicht erkannt.')
    plan['timezone_name'] = tz
    plan.update(_how(values) if kind == TASK else HOW)
    plan['mailbox_id'] = _mailbox_choice(values, kind == REPLY or 'mail' in plan['sources'].split(','))
    if not now and next_run(plan, _now()) is None:
        _bad('Dieser Zeitpunkt liegt in der Vergangenheit.')
    return plan


def _mailbox_choice(values, reads_mail):
    """The one mailbox to read, as its account id; '' = all. Whether it is still there says ``preflight``."""
    from myai.mail_accounts import _ACCOUNT_ID

    value = values.get('mailbox_id') or ''
    if not isinstance(value, str) or (value and not _ACCOUNT_ID.fullmatch(value)):
        _bad('Unbekanntes Postfach.')
    return value if reads_mail else ''


def _clock(value):
    return isinstance(value, str) and re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', value) is not None


def _site(value):
    """A site or one page to look at: heise.de, or a full web address (checked like the site lists)."""
    from myai.web_sites import entry

    if not isinstance(value, str) or not value.strip() or len(value) > 300 or any(ord(char) < 32 for char in value):
        _bad('Bitte Webseiten wie heise.de oder https://example.org/preise angeben.')
    value = value.strip()
    if not re.match(r'https?://', value, re.IGNORECASE) and '/' in value.rstrip('/'):
        value = 'https://' + value  # "shop.de/produkt/1" means that page
    page = re.match(r'https?://', value, re.IGNORECASE)
    try:
        site = entry(value)
    except ValueError:
        _bad(
            f'„{value[:80]}“ ist keine gültige Webadresse.'
            if page
            else f'„{value[:80]}“ ist keine Webadresse wie heise.de.'
        )
    if not page:
        return site
    # A page is read directly: keep its address as typed, with a clean host.
    parts = urlsplit(value)
    host, port = (parts.hostname or '').rstrip('.'), parts.port
    netloc = host if port is None else f'{host}:{port}'
    safe = "/%:@&=+$,;~!*'()-._"
    path, query = quote(parts.path, safe=safe), quote(parts.query, safe=safe + '?')
    return urlunsplit((parts.scheme.lower(), netloc, path, query, ''))


def _how(values):
    """Model, personality, instruction and research of one automation (U3)."""
    how = {}
    for key, pattern in (('provider', _PROVIDER), ('persona', _PERSONA)):
        value = values.get(key) or ''
        if not isinstance(value, str) or (value and not pattern.fullmatch(value)):
            _bad('Unbekanntes Modell.' if key == 'provider' else 'Unbekannte Persönlichkeit.')
        how[key] = value
    how['instruction'] = _text(values.get('instruction') or '', 'Die Anweisung', 2000, required=False)
    how['skill'] = _text(values.get('skill') or '', 'Die Arbeitsweise', 120, required=False)
    if any(char in how['skill'] for char in '\n\t„“"»«'):
        _bad('Ungültiger Name der Arbeitsweise.')
    research = values.get('research') or HOW['research']
    if research not in RESEARCH:
        _bad('Recherche muss aus, Web oder gründlich sein.')
    how['research'] = research
    sources = values.get('sources') or []
    if not isinstance(sources, list) or any(source not in SOURCES for source in sources):
        _bad('Unbekannte Quelle. Erlaubt sind Mails, Dokumente und Kalender.')
    how['sources'] = ','.join(source for source in SOURCES if source in sources)
    sites = values.get('sites') or []
    if not isinstance(sites, list) or len(sites) > MAX_SITES:
        _bad(f'Bitte höchstens {MAX_SITES} Webseiten angeben.')
    how['sites'] = '\n'.join(dict.fromkeys(_site(site) for site in sites))
    if how['sites'] and research == 'off':
        _bad('Für bestimmte Webseiten muss MyAI im Web nachsehen dürfen.')
    if how['sources'] and research == 'deep':
        _bad('Gründliche Recherche sucht nur im Web. Für Mails, Dokumente oder Kalender bitte ohne „gründlich“.')
    for key, allowed, message in (
        ('style', STYLES, 'Unbekannte Form für das Ergebnis.'),
        ('notify', NOTIFY, 'Die Mitteilung kommt immer, nur bei Neuem, nur wenn wichtig oder nie.'),
        ('output', OUTPUTS, 'Das Ergebnis geht in den Chat oder in ein Dokument.'),
    ):
        value = values.get(key) or HOW[key]
        if value not in allowed:
            _bad(message)
        how[key] = value
    only_new = values.get('only_new', False)
    if not isinstance(only_new, bool):
        _bad('Ungültige Angabe für „Nur Neues“.')
    # A notice only for news needs MyAI to tell news from the last result.
    how['only_new'] = only_new or how['notify'] == 'new'
    if how['only_new'] and research == 'deep':
        # Thorough research starts without the chat's earlier results, so it cannot tell what is new.
        _bad('„Nur Neues“ geht nicht mit gründlicher Recherche. Bitte eins von beiden abwählen.')
    important = _text(values.get('important') or '', 'Was wichtig ist', 300, required=False)
    if '\n' in important:
        _bad('Bitte in einer Zeile sagen, was wichtig ist.')
    how['important'] = important if how['notify'] == 'important' else ''
    if how['notify'] == 'important' and research == 'deep':
        # Thorough research writes its report whatever it finds.
        _bad('„Nur wenn wichtig“ geht nicht mit gründlicher Recherche. Bitte eins von beiden abwählen.')
    return how


def preflight(owner, plan, *, documents_allowed=True, prefs=None):
    """What a run of this plan would use and what it would lack: ({'label', 'model'} or None, [Problem]).

    The one check for the form, the card, „Prüfen (ohne zu starten)“ and before saving, made of the same parts a run
    checks. It looks only at settings: no place is read, no model asked and nothing written.
    """
    from myai.assistant import _owner_preferences
    from myai.automation_sources import Problem, missing_rights
    from myai.engine.image_model_ids import looks_like_image_generation_model

    if plan['kind'] == REPLY:
        return None, _mailbox_problems(owner) + _chosen_box(owner, plan)
    prefs = _owner_preferences(owner) if prefs is None else prefs
    model, persona, found = shown_model(owner, plan, prefs), None, []
    chosen = bool(plan['provider'])
    if model.get('error'):
        found.append(Problem('model', model['error'], refuses=chosen))
    elif looks_like_image_generation_model(model['model']):
        found.append(Problem('model', 'Dieses Modell erzeugt Bilder. Bitte ein Chatmodell wählen.', refuses=chosen))
    try:
        persona = _personality(plan, prefs)
    except HTTPException as error:
        found.append(Problem('persona', str(error.detail), refuses=True))
    if plan['skill'] and (text := _skill_missing(owner, plan['skill'], prefs)):
        found.append(Problem('skill', text, refuses=prefs.get('skills_enabled') is not False))
    with _own_rights(owner, persona, prefs):
        found += missing_rights({**plan, 'owner': owner}, documents_allowed)
    found += _chosen_box(owner, plan)
    if plan['output'] != 'chat' and not documents_allowed:
        text = 'Dein Konto darf keine Dokumente anlegen. Das Ergebnis steht dann nur im Chat.'
        found.append(Problem('output', text, blocks=False))
    if not model.get('error'):
        if text := _over_cap({**plan, 'owner': owner}, prefs):
            found.append(Problem('budget', text))
        elif text := _unpriced_under_cap({**plan, 'owner': owner}, prefs):
            found.append(Problem('budget', text, blocks=False))
    return None if model.get('error') else model, found


def _unpriced_under_cap(item, prefs):
    """Warn when a cap is set and a paid model lists no price, so the cap cannot estimate or count it."""
    from myai.usage_costs import cap, expected, provider_for

    owner = item['owner']
    if cap(owner) is None:
        return ''
    record = _paying_model(owner, item, prefs)
    if not provider_for(record.get('base_url')):
        return ''
    kind = 'research' if item.get('research') == 'deep' else 'automation'
    if expected(owner, kind, record)['usd'] is not None:
        return ''
    return 'Der Anbieter nennt für dieses Modell keinen Preis – deine Monatsgrenze kann hier nicht greifen.'


def _paying_model(owner, item, prefs):
    """The model a run asks, with its address; raises HTTPException when there is none."""
    from myai.assistant import read_provider

    record = _model(owner, item, prefs)
    return record if record.get('base_url') else read_provider(owner, record['provider']) or record


def _capped(item, prefs):
    """(kind, model) of a run the person's spending cap holds for, or None: no cap, or a run that costs nothing because
    neither its model nor one its helpers may use is paid."""
    from myai.model_roles import resolve_role
    from myai.usage_costs import cap, provider_for

    owner = item['owner']
    if cap(owner) is None:
        return None
    record = _paying_model(owner, item, prefs)
    helpers = [resolve_role(owner, role, inherit_chat=False) for role in ('research', 'deep_research', 'images')]
    if not any(provider_for(used.get('base_url')) for used in (record, *helpers) if used):
        return None
    return 'research' if item.get('research') == 'deep' else 'automation', record


def _over_cap(item, prefs):
    """Why the person's own spending cap keeps a run from asking its model now, or ''."""
    from myai.usage_costs import over_cap

    capped = _capped(item, prefs)
    return over_cap(item['owner'], *capped) if capped else ''


def _claim_cap(item, prefs):
    """``_over_cap`` for the run starting now: (sentence, None), or ('', token) while its cost is set aside."""
    from myai.usage_costs import claim

    capped = _capped(item, prefs)
    return claim(item['owner'], *capped) if capped else ('', None)


def _solution(owner, plan, about, prefs):
    """What the person can do about this problem, as a word the page knows its button for; None: nothing here."""
    from myai import persona_rights
    from myai.assistant_context import web_enabled_for
    from myai.context_preferences import blocked_tools
    from myai.mail_followup import mailboxes

    if about == 'model':
        return 'edit_model' if plan['provider'] else 'model'
    if about in ('persona', 'skill', 'mailbox', 'document'):
        return 'edit_' + about
    if about == 'budget':
        return about
    if about == 'web':
        if not web_enabled_for(owner):
            return 'rights'
        return 'search' if persona_rights.allows('web') else 'persona'
    tools = {
        'mail': ('manage_mail',),
        'documents': ('manage_documents',),
        'calendar': ('manage_calendar', 'manage_todos'),
    }
    if any(persona_rights.missing(tool) for tool in tools.get(about, ())):
        return 'persona'
    if about == 'mail' and _mail_reading(owner):
        # A mailbox that is there but closed to this model: mail has a model of its own.
        return 'model' if mailboxes(owner) else 'mail'
    return 'rights' if about == 'mail' or not blocked_tools(owner).isdisjoint(tools.get(about, ())) else None


def _shown_problems(owner, plan, problems, prefs):
    try:
        persona = _personality(plan, prefs)
    except HTTPException:
        persona = None  # gone; it takes no rights away any more
    with _own_rights(owner, persona, prefs):
        return [{**problem.view(), 'solution': _solution(owner, plan, problem.about, prefs)} for problem in problems]


def _mailbox_problems(owner):
    from myai.automation_sources import Problem
    from myai.mail_followup import mailboxes

    if not _mail_reading(owner):
        return [Problem('mail', FOLLOW_UP_PAUSED)]
    return (
        [] if mailboxes(owner) else [Problem('mail', 'Dafür braucht MyAI dein Postfach. Bitte unter Mail verbinden.')]
    )


def _chosen_box(owner, plan):
    """The one mailbox chosen is still connected."""
    from myai.automation_sources import Problem
    from myai.mail_followup import mailboxes

    chosen = plan.get('mailbox_id') or ''
    if not chosen or chosen in dict(mailboxes(owner)):
        return []
    text = 'Das gewählte Postfach ist nicht mehr verbunden. Bitte ein anderes wählen.'
    return [Problem('mailbox', text, refuses=True)]


def _skill_missing(owner, name, prefs):
    """Why this way of working cannot be used, or ''."""
    if prefs.get('skills_enabled') is False:
        return 'Arbeitsweisen sind ausgeschaltet. Bitte einschalten oder die Automation bearbeiten.'
    if _published_skill(owner, name) is None:
        return f'Die Arbeitsweise „{name}“ gibt es nicht mehr oder sie ist nicht übernommen.'
    return ''


def check_choices(owner, plan):
    """The chosen model, personality, way of working and mailbox exist for this person. What else a run would lack is
    named (``preflight``), not refused: a right or a service can still follow."""
    for problem in preflight(owner, plan)[1]:
        if problem.refuses:
            _bad(problem.text, 409)


def _published_skill(owner, name):
    from myai.skill_recall import same_skill
    from myai.services.memory.skills import SkillsManager
    from myai.engine.constants import DATA_DIR

    for skill in SkillsManager(str(DATA_DIR)).load(owner=owner):
        if skill.get('status') == 'published' and same_skill(skill.get('name'), name):
            return skill
    return None


def _persona_template(prefs, key):
    if key.startswith('user-'):
        templates = prefs.get('persona_templates', [])
        return (
            next(
                (item for item in templates if isinstance(item, dict) and item.get('id') == key),
                None,
            )
            if isinstance(templates, list)
            else None
        )
    from myai.assistant_persona import STYLES

    # AU8: the chat's everyday styles.
    return STYLES.get(key)


_NOTIFY_WORDS = {'new': 'Mitteilung nur bei Neuem', 'important': 'Mitteilung nur, wenn wichtig'}


def describe_how(plan, personal=()):
    """How it works, in plain German, for the protocol card. ``personal``: what of the person goes along as well."""
    from myai.automation_sources import places

    parts = [{'off': 'ohne Web', 'web': 'darf im Web nachsehen', 'deep': 'gründliche Recherche'}[plan['research']]]
    if own := places(plan):
        parts.append(f'liest {", ".join(own)}')
    if personal and plan['research'] != 'deep':
        parts.append(f'nutzt {" und ".join(personal)}')
    if plan.get('only_new'):
        parts.append('nur Neues')
    notify = plan.get('notify') or 'always'
    if notify != 'always':
        parts.append(_NOTIFY_WORDS.get(notify, 'ohne Mitteilung'))
    return ', '.join(parts)


def describe(plan):
    """When it runs, in plain German."""
    at = plan['local_time']
    names = [_DAY_NAMES[DAYS.index(day)] for day in plan['weekdays'].split(',')] if plan['weekdays'] else []
    days = 'werktags' if names == list(_DAY_NAMES[:5]) else ', '.join(names)
    if plan['repeat'] == 'daily':
        return f'täglich {at}'
    if plan['repeat'] == 'weekly':
        return f'{days} {at}'
    if plan['repeat'] == 'hourly':
        every = 'stündlich' if plan['every_hours'] == 1 else f'alle {plan["every_hours"]} Stunden'
        return f'{every} {at}–{plan.get("end_time") or "23:59"}' + (f', {days}' if days else '')
    if plan['repeat'] == 'monthly':
        day = MONTH_RULES.get(plan.get('month_rule')) or f'{plan["month_day"]}.'
        return f'monatlich am {day} um {at}'
    return f'am {date.fromisoformat(plan["day"]).strftime("%d.%m.%Y")} {at}'


def _plan(row):
    return {key: getattr(row, key) for key in DEFINITION}


def _same(row, expected):
    """Protocol entries from before U3 lack the how-fields: they had the defaults."""
    same = all(getattr(row, key) == expected.get(key, DEFAULTS.get(key)) for key in DEFINITION)
    return same and _mail(row) == (expected.get('mail') or '')


def _resumes(plan, day):
    """When a pause until this day ends: its first moment in the automation's own time zone."""
    return at_wall_time(date.fromisoformat(day), time(), resolve_user_timezone(plan['timezone_name']))


def _coming(plan, paused_until='', count=NEXT_RUNS):
    """The next runs from now on; a pause until a day leaves out everything before that day. [] for a damaged plan."""
    try:
        after = _now()
        if paused_until:
            # The day's very first moment already belongs to it again.
            after = max(after, _resumes(plan, paused_until) - timedelta(microseconds=1))
        return next_runs(plan, after, count)
    except (ValueError, ZoneInfoNotFoundError):
        return []


def _upcoming(plan, paused_until=''):
    return next(iter(_coming(plan, paused_until, 1)), None)


def _local(plan, runs):
    """These times as the automation's own clock shows them."""
    zone = resolve_user_timezone(plan['timezone_name']) if runs else None
    return [run.astimezone(zone).isoformat() for run in runs]


def _paused_until(row):
    """The day the automation runs again by itself while it is paused until then, else None."""
    if not row.active or not row.paused_until:
        return None
    try:
        return row.paused_until if _resumes(_plan(row), row.paused_until) > _now() else None
    except (ValueError, ZoneInfoNotFoundError):
        return None


def _pause_day(plan, value):
    """The checked day of „Pause bis“."""
    try:
        day = date.fromisoformat(value).isoformat()
        ends = _resumes(plan, day)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        _bad('Bitte ein Datum wie 2026-12-24 angeben.')
    now = _now()
    if not now < ends <= now + MAX_PAUSE:
        _bad('Bitte einen Tag ab morgen und höchstens ein Jahr voraus wählen.')
    return day


def _subject(plan):
    """What is asked and where, whatever the time, shape or model: only such results are compared with each other."""
    asked = {key: plan.get(key) or '' for key in ('kind', 'request', 'sender', 'skill', 'sources', 'sites', 'research')}
    return hashlib.sha256(json.dumps(asked, sort_keys=True).encode()).hexdigest()


def _mail(row):
    """The sent mail whose answer a follow-up awaits, as JSON text; empty = any mail from the address."""
    version = object_session(row).get(schedule_runs.ScheduleVersion, row.id)
    return version.mail if version is not None else ''


def _mail_view(row):
    mail = json.loads(_mail(row) or 'null') if row.kind == REPLY else None
    return {key: mail[key] for key in ('account', 'id', 'subject')} if mail else None


def view(row):
    plan = _plan(row)
    db = object_session(row)
    last = schedule_runs.latest(db, row.id)
    going = schedule_runs.latest(db, row.id, *run_states.IN_FLIGHT)
    return {
        'id': row.id,
        'title': row.title,
        'kind': row.kind,
        'request': row.request,
        'sender': row.sender,
        'mail': _mail_view(row),
        'repeat': row.repeat,
        'weekdays': row.weekdays.split(',') if row.weekdays else [],
        'date': row.day,
        'time': row.local_time,
        'timezone': row.timezone_name,
        'when': describe(plan),
        'active': row.active,
        'done': _done(row),
        'can_resume': not row.active and not _done(row) and going is None and _upcoming(plan) is not None,
        'next_run': _aware(row.next_run).isoformat() if row.active and row.next_run else None,
        'next_runs': _local(plan, _coming(plan, row.paused_until)) if row.active else [],
        'paused_until': _paused_until(row),
        'running': going is not None,
        'last_run': _aware(row.last_run).isoformat() if row.last_run else None,
        'last_result': row.last_result,
        # How the last run of the automation as it is now ended (run_states), for the word on its card.
        'last_state': last.state if last is not None else None,
        'last_checked': last.checked if last is not None else 0,
        'last_planned': last.planned if last is not None else 0,
        'last_outcome': last.outcome if last is not None else '',
        'month_runs': month_runs(plan),
        'session_id': row.session_id,
        'document_id': row.document_id,
        **{key: getattr(row, key) for key in DEFAULTS},
        'sources': row.sources.split(',') if row.sources else [],
        'sites': row.sites.split('\n') if row.sites else [],
    }


# U5 E: a follow-up reads the mailbox; with "Lesen und zusammenfassen" off it waits until reading is on again.
FOLLOW_UP_PAUSED = 'Pausiert: MyAI darf deine Mails nicht lesen. Einschalten im Mailbereich unter ⋯ → „Was darf MyAI?“.'


def _mail_reading(owner):
    from myai.mail_accounts import mail_reading_allowed

    return mail_reading_allowed(owner)


def _snapshot(row):
    return {
        'id': row.id,
        'session_id': row.session_id,
        'document_id': row.document_id,
        'document_chosen': row.document_chosen,
        'since': row.since.isoformat() if row.since else None,
        'mail': _mail(row),
        'paused_until': _paused_until(row) or '',
        **_plan(row),
    }


def _owned(db, owner, schedule_id, *, lock=False):
    """This person's automation. ``lock``: to change or run it; it then stays as read until the commit."""
    if lock:
        schedule_runs.lock(db)
    row = db.query(Schedule).filter_by(id=schedule_id, owner=owner).one_or_none() if schedule_id else None
    if row is None:
        _bad('Zeitplan nicht gefunden.', 404)
    return row


def _done(row):
    """A one-time plan or follow-up that has run."""
    return row.repeat == 'once' and not row.active and row.last_run is not None


def _room(db, owner):
    rows = db.query(Schedule).filter_by(owner=owner).all()
    if sum(not _done(row) for row in rows) >= MAX_PER_OWNER:
        _bad(f'Es gibt schon {MAX_PER_OWNER} Zeitpläne. Bitte zuerst alte löschen.', 409)


def _new(db, owner, plan, *, mail, since, active):
    _room(db, owner)
    now = _now()
    row = Schedule(
        id=str(uuid.uuid4()),
        owner=owner,
        **plan,
        since=_naive(since or now) if plan['kind'] == REPLY else None,
        active=active,
        next_run=_naive(next_run(plan, now)) if active else None,
        created_at=_naive(now),
    )
    db.add(row)
    db.flush()
    schedule_runs.version(db, row.id).mail = mail
    return row


NEW_DOCUMENT = 'new'


def _choose_document(db, owner, row, document):
    """The document the person chose for the results: ``NEW_DOCUMENT`` for one the next run makes, the id of one of
    their documents, or '' for no change."""
    from myai.base.database import Document

    if not document or row.output == 'chat':
        return
    if document == NEW_DOCUMENT:
        row.document_id, row.document_chosen = None, False
        return
    if document == row.document_id:
        row.document_chosen = True
        return
    doc = db.get(Document, document)
    if doc is None or doc.owner != owner or not doc.is_active:
        _bad('Dieses Dokument gibt es nicht mehr. Bitte ein anderes wählen.', 409)
    row.document_id, row.document_chosen = doc.id, True


def create(owner, plan, *, mail='', since=None, document=''):
    with _db() as db:
        row = _new(db, owner, plan, mail=mail, since=since, active=True)
        _choose_document(db, owner, row, document)
        db.commit()
        return view(row), _snapshot(row)


def create_running(owner, plan):
    """„Jetzt einmal ausführen“: a one-time automation without a time to come; its only run is reserved with it."""
    with _db() as db:
        row = _new(db, owner, plan, mail='', since=None, active=False)
        item = _reserved(db, row, MANUAL)
        db.commit()
        return view(row), item


def history(owner, schedule_id):
    """„Verlauf“: the newest runs, as the typed words the code keeps and the short sentence of each."""
    with _db() as db:
        row = _owned(db, owner, schedule_id)
        revision = schedule_runs.version(db, row.id).revision
        return [
            {
                'id': run.id,
                'trigger': run.trigger,
                'state': run.state,
                'outcome': run.outcome,
                'step': run.step,
                **{
                    key: _aware(value).isoformat() if (value := getattr(run, key)) else None
                    for key in ('created_at', 'started_at', 'ended_at')
                },
                'checked': run.checked,
                'planned': run.planned,
                'result': run.result,
                'delivery': run.delivery,
                'revision': run.revision,
                # Ran as the automation is set up now, not as it was before a change.
                'current': run.revision == revision,
            }
            for run in schedule_runs.history(db, row.id, owner)
        ]


def list_schedules(owner):
    from myai.usage_costs import by_automation

    with _db() as db:
        rows = db.query(Schedule).filter_by(owner=owner).order_by(Schedule.created_at).all()
        items = [view(row) for row in rows]
    costs = by_automation(owner)
    # What the automation's requests cost this month (numbers only); None before its first paid run.
    return [{**item, 'cost_month': costs.get(item['id'])} for item in items]


def _stop_in(db, runs, text, state=run_states.CANCELLED):
    """End these runs in the caller's transaction and, once it is saved, the work going on for them.

    A run that has just finished keeps its own result. Returns the ids of the runs ended here."""
    now, ids = _naive(_now()), []
    for run in runs:
        message = db.get(ChatMessage, run.message_id) if run.message_id else None
        # A change it had begun: its outcome is open, not just „abgebrochen“.
        unclear = message is not None and _action_unclear(_meta(message))
        ends, says = (run_states.OUTCOME_UNCLEAR, 'Abgebrochen. ' + UNCLEAR) if unclear else (state, text)
        if not schedule_runs.stop(db, [run], ends, says, now):
            continue
        ids.append(run.id)
        db.execute(update(Schedule).where(Schedule.id == run.schedule_id).values(last_result=says[:300], last_run=now))
        # Once the run writes its output, the answer is whole and stays as it is.
        if message is not None and run.step == schedule_runs.ASKING:
            _close_answer(message, says)
    if ids:
        event.listen(db, 'after_commit', lambda session: _cancel_tasks(ids), once=True)
    return ids


def _close_answer(message, text):
    """The run writes nothing into its answer any more (``schedule_runs.fence``): it ends here and says why."""
    begun = (message.content or '').strip()
    message.content = text if begun in ('', *PLACEHOLDERS) else f'{begun}\n\n{text}'
    meta = {**_meta(message), 'stopped': True}
    if 'round_texts' in meta:
        meta['round_texts'] = ['', message.content]
    message.meta_data = json.dumps(meta, ensure_ascii=False)


def _changed(db, row, text):
    """The automation is another one now: its results still on the way belong to the old one and are dropped."""
    stopped = _stop_in(db, schedule_runs.in_flight(db, schedule_id=row.id), text)
    row.source_mark = ''
    return stopped, schedule_runs.raise_revision(db, row.id)


CHANGED = 'Abgebrochen: Die Automation wurde geändert.'
PAUSED = 'Abgebrochen: Die Automation wurde angehalten.'
STOPPED_BY_HAND = 'Abgebrochen: Du hast diesen Durchgang gestoppt.'


def set_active(owner, schedule_id, active, until=None):
    """The switch of an automation. Off means off: what it is doing right now ends as well.

    ``until``: off only until this day. Its next time then lies behind the pause, so nothing in between runs or is
    caught up, and it goes on by itself; switching it on earlier ends the pause.
    """
    with _db() as db:
        row = _owned(db, owner, schedule_id, lock=True)
        plan = _plan(row)
        until = _pause_day(plan, until) if until is not None else ''
        upcoming = _upcoming(plan, until) if active or until else None
        if active and upcoming is None:
            _bad('Dieser Zeitpunkt ist vorbei. Bitte einen neuen Zeitplan anlegen.', 409)
        if until and upcoming is None:
            _bad('Bis dahin ist der Termin vorbei. Bitte einen früheren Tag wählen oder ohne Datum anhalten.', 409)
        row.active, row.paused_until, row.next_run = active or bool(until), until, _naive(upcoming)
        stopped = [] if active else _stop_in(db, schedule_runs.in_flight(db, schedule_id=row.id), PAUSED)
        # Off also means that no document changes any more.
        if not active and schedule_runs.drop_outputs(db, row.id) and not stopped:
            row.last_result = schedule_runs.ONLY_IN_CHAT
        db.commit()
        db.refresh(row)
        return {**view(row), 'stopped_run': bool(stopped)}


async def stop_run(owner, schedule_id):
    """„Diesen Lauf stoppen“: only the run going on now; the times to come stay as they are."""

    def stop():
        with _db() as db:
            row = _owned(db, owner, schedule_id, lock=True)
            stopped = _stop_in(db, schedule_runs.in_flight(db, schedule_id=row.id), STOPPED_BY_HAND)
            db.commit()
            return stopped

    stopped = await asyncio.to_thread(stop)
    await _ended(stopped)

    def read():
        with _db() as db:
            return view(_owned(db, owner, schedule_id))

    return {**await asyncio.to_thread(read), 'stopped_run': bool(stopped)}


def edit(owner, schedule_id, plan, *, mail='', since=None, document=''):
    """The person changed an automation in the settings; a paused one stays paused."""
    with _db() as db:
        row = _owned(db, owner, schedule_id, lock=True)
        if plan['kind'] != row.kind:
            _bad('Die Art einer Automation lässt sich nicht ändern. Bitte neu anlegen.', 409)
        resume, stopped = row.active or _done(row), []
        other_mail = mail != _mail(row)
        # Another address or mail is a new follow-up; a later deadline still counts from the first day.
        waits_anew = plan['kind'] == REPLY and (row.since is None or other_mail or plan['sender'] != row.sender)
        if other_mail or any(getattr(row, key) != value for key, value in plan.items()):
            stopped, version = _changed(db, row, CHANGED)
            version.mail = mail
            # A one-time plan taken for its run and stopped by this change still has its time to come.
            resume = resume or (row.repeat == 'once' and bool(stopped))
            db.flush()
            db.refresh(row)
            # A changed plan starts fresh: an old run must not mark it done, nor count as "nothing new".
            row.last_run = row.last_result = None
        for key, value in plan.items():
            setattr(row, key, value)
        if waits_anew:
            row.since = _naive(since or _now())
        upcoming = _upcoming(plan, row.paused_until) if resume else None
        if resume and upcoming is None:
            _bad('Bis dahin ist die Automation angehalten. Bitte einen späteren Tag wählen oder sie einschalten.', 409)
        row.active, row.next_run = resume, _naive(upcoming)
        _choose_document(db, owner, row, document)
        db.commit()
        return {**view(row), 'stopped_run': bool(stopped)}


def delete(owner, schedule_id):
    from myai.usage_costs import fold_deleted

    with _db() as db:
        row = _owned(db, owner, schedule_id, lock=True)
        snapshot = _snapshot(row)
        _remove(db, row)
        db.commit()
    # Its counts stay in the month's sum, under no automation's name.
    fold_deleted(owner, snapshot['id'])
    return snapshot


def _remove(db, row):
    _stop_in(db, schedule_runs.in_flight(db, schedule_id=row.id), CHANGED)
    schedule_runs.forget(db, row.id)
    db.delete(row)


def forget_owner(owner):
    """A deleted person: their automations with every run, and what the protocol holds of them, go with them. What
    is going on ends. A new account of the same name begins without any."""
    from myai.action_log import SCHEDULE

    with _db() as db:
        schedule_runs.lock(db)
        for row in db.query(Schedule).filter_by(owner=owner).all():
            _remove(db, row)
        db.query(ScheduleRun).filter_by(owner=owner).delete(synchronize_session=False)
        run_completion.forget_owner(db, owner)
        db.query(PendingExternalAction).filter_by(owner=owner, domain=SCHEDULE).delete(synchronize_session=False)
        db.commit()


def replace(db, owner, schedule_id, expected, wanted):
    """Protocol confirm and undo: swap the plan only while it is as MyAI left it."""
    from myai.action_log import _CHANGED

    schedule_runs.lock(db)
    current = db.query(Schedule).filter_by(id=schedule_id, owner=owner).populate_existing().one_or_none()
    if (current is None) != (expected is None) or (current is not None and not _same(current, expected)):
        raise HTTPException(409, _CHANGED)
    if wanted is None:
        _remove(db, current)
        return
    if current is not None:
        # A changed instruction (feedback) and its undo: the same automation keeps its chat, document and time.
        _changed(db, current, CHANGED)
        for key in DEFINITION:
            setattr(current, key, wanted.get(key, DEFAULTS.get(key)))
        if isinstance(wanted.get('feedback_message'), str):
            _unrated(db, owner, current, wanted['feedback_message'])
        return
    _room(db, owner)
    now = _now()
    plan = {key: wanted.get(key, DEFAULTS.get(key)) for key in DEFINITION}
    paused_until = wanted.get('paused_until') or ''
    upcoming = _upcoming(plan, paused_until)
    db.add(
        Schedule(
            id=wanted['id'],
            owner=owner,
            **plan,
            since=datetime.fromisoformat(wanted['since']) if wanted.get('since') else None,
            session_id=wanted.get('session_id'),
            document_id=wanted.get('document_id'),
            document_chosen=wanted.get('document_chosen') is True,
            paused_until=paused_until,
            active=upcoming is not None,
            next_run=_naive(upcoming),
            created_at=_naive(now),
        )
    )
    schedule_runs.version(db, wanted['id']).mail = wanted.get('mail') or ''


# Feedback on a result (assistants review no. 6) -------------------------------
#
# Under each result the person says „Passt so“ or „Bitte anders …“. A wish
# becomes a proposed instruction they see and may edit; only their click on
# „Übernehmen“ changes the automation, with an entry in the protocol and undo.
# Nothing a run read (mails, pages) can reach this: the model has no tool for
# it and the chat tool never sets an instruction.

MAX_WISH = 500


def propose_instruction(current, wish):
    """The person's wish added to the instruction, as they typed it."""
    wish = _text(wish, 'Dein Wunsch', MAX_WISH)
    proposal = f'{current.strip()}\n{wish}' if current.strip() else wish
    if len(proposal) > 2000:
        _bad('Anweisung und Wunsch sind zusammen zu lang (höchstens 2000 Zeichen). Bitte kürzen.')
    return proposal


def _result_message(db, owner, row, message_id):
    """This automation's result in its own chat: the given one, else the newest."""
    query = (
        db.query(ChatMessage)
        .join(Session, Session.id == ChatMessage.session_id)
        .filter(ChatMessage.session_id == row.session_id, Session.owner == owner, ChatMessage.role == 'assistant')
    )
    rows = (
        [query.filter(ChatMessage.id == message_id).one_or_none()]
        if message_id
        else query.order_by(ChatMessage.timestamp.desc()).limit(30).all()
    )
    for message in rows:
        meta = _meta(message)
        if (meta.get('automation') or {}).get('id') == row.id:
            return message, meta
    return None, {}


def _meta(message):
    try:
        meta = json.loads(message.meta_data) if message is not None and message.meta_data else {}
    except ValueError:
        meta = {}
    return meta if isinstance(meta, dict) else {}


def _rated(db, owner, row, message_id, verdict):
    message, meta = _result_message(db, owner, row, message_id)
    if message is None:
        return None
    meta['automation'] = {**meta['automation'], 'feedback': verdict}
    message.meta_data = json.dumps(meta, ensure_ascii=False)
    return message.id


def _unrated(db, owner, row, message_id):
    """The result asks again „Wie passt dir das Ergebnis?“ (after an undone change)."""
    message, meta = _result_message(db, owner, row, message_id)
    if message is not None and 'feedback' in meta['automation']:
        meta['automation'] = {key: value for key, value in meta['automation'].items() if key != 'feedback'}
        message.meta_data = json.dumps(meta, ensure_ascii=False)


def rate(owner, schedule_id, message_id):
    """„Passt so“: the result stays as it is; the buttons under it say thanks."""
    with _db() as db:
        row = _owned(db, owner, schedule_id)
        if _rated(db, owner, row, message_id, 'ok') is None:
            _bad('Dieses Ergebnis gibt es nicht mehr.', 404)
        db.commit()
    return {'feedback': 'ok'}


def latest_result(owner, schedule_id):
    """The newest result of an automation and its feedback, for the bar above its document."""
    with _db() as db:
        row = _owned(db, owner, schedule_id)
        message, meta = _result_message(db, owner, row, '')
        return {
            'message_id': message.id if message is not None else None,
            'feedback': (meta.get('automation') or {}).get('feedback'),
            'instruction': row.instruction,
        }


def change_instruction(owner, schedule_id, instruction, current, message_id=''):
    """The person's click on „Übernehmen“: the new instruction counts from the next run on."""
    from myai.action_log import SCHEDULE, _short, logged
    from myai.assistant import _owner_preferences

    with _db() as db:
        row = _owned(db, owner, schedule_id, lock=True)
        if row.kind != TASK:
            _bad('Nur Automationen mit Auftrag haben eine Anweisung.', 409)
        if row.instruction != current:
            _bad('Die Anweisung wurde inzwischen geändert. Bitte die Automation neu öffnen.', 409)
        instruction = _text(instruction, 'Die Anweisung', 2000, required=False)
        if instruction == row.instruction:
            _bad('Die Anweisung ist unverändert.')
        before = _snapshot(row)
        _personality({**_plan(row), 'instruction': instruction}, _owner_preferences(owner))
        # The next run asks the model again, also when nothing changed where it looks.
        _changed(db, row, CHANGED)
        row.instruction = instruction
        after = _snapshot(row)
        rated = _rated(db, owner, row, message_id, 'changed')
        if rated:
            # Undo in the protocol also takes the result's feedback back.
            before['feedback_message'] = after['feedback_message'] = rated
        db.commit()
        title = row.title
    summary = f'Anweisung der Automation „{title}“ geändert: „{_short(instruction) or "keine"}“'
    entry, line = logged(owner, SCHEDULE, 'edit', summary, before=before, after=after, item_id=schedule_id)
    return {'protocol': entry, 'line': line, 'instruction': instruction}


# Chat tool -----------------------------------------------------------------

SCHEMA = {
    'type': 'function',
    'function': {
        'name': TOOL,
        'description': 'Plan work MyAI does by itself later: a request that runs at a set time or repeatedly '
        '(e.g. every Monday 08:00 "What is on this week?"), each in its own chat with a notice, or a follow-up '
        'that checks by a set time whether a mail from an address arrived and tells the user only if not. '
        'Dates and times are local to the user. A plain reminder is a calendar event instead.',
        'parameters': {
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'enum': ['create', 'follow_up', 'list', 'delete']},
                'title': {'type': 'string', 'description': 'Short name, e.g. "Wochenüberblick".'},
                'request': {'type': 'string', 'description': 'create: what MyAI should do each time.'},
                'repeat': {'type': 'string', 'enum': list(REPEATS)},
                'weekdays': {
                    'type': 'array',
                    'items': {'type': 'string', 'enum': list(DAYS)},
                    'description': 'weekly: the days; hourly: optional, empty = every day.',
                },
                'every_hours': {'type': 'integer', 'enum': list(HOURS), 'description': 'hourly: every N hours.'},
                'end_time': {
                    'type': 'string',
                    'description': 'hourly: HH:MM of the last run of a day (default 23:59).',
                },
                'month_day': {'type': 'integer', 'description': 'monthly: day of the month, 1-28.'},
                'month_rule': {
                    'type': 'string',
                    'enum': list(MONTH_RULES),
                    'description': 'monthly instead of month_day: the last day of the month, or its first or last '
                    'working day (Monday to Friday).',
                },
                'notify': {
                    'type': 'string',
                    'enum': list(NOTIFY),
                    'description': 'create: always (default); new = only tell the user when there is something new; '
                    'important = only when something important came up (a deadline, a clear change, something to do); '
                    'never = no notice.',
                },
                'date': {'type': 'string', 'description': 'YYYY-MM-DD for once and follow_up.'},
                'time': {'type': 'string', 'description': 'HH:MM local time (hourly: the first run of a day).'},
                'sender': {'type': 'string', 'description': 'follow_up: full mail address of the expected reply.'},
                'mailbox': {'type': 'integer', 'description': 'follow_up: mailbox number of the sent mail.'},
                'message_id': {
                    'type': 'string',
                    'description': 'follow_up: id of the sent mail whose answer is awaited, from a manage_mail search '
                    'in the sent folder. Without it any mail from the address counts.',
                },
                'research': {
                    'type': 'string',
                    'enum': list(RESEARCH),
                    'description': 'create: off = no web; web = may look things up (default); '
                    'deep = thorough research with sources, e.g. a weekly news summary on a topic.',
                },
                'sources': {
                    'type': 'array',
                    'items': {'type': 'string', 'enum': list(SOURCES)},
                    'description': "create: every own place the request needs, to read or to change: mail; documents = "
                    'documents and notes; calendar = calendar and tasks; [] = none. Always needed for create (not with '
                    'research=deep). A run can use no place that is missing here; the user sees them on the card.',
                },
                'id': {'type': 'string', 'description': 'delete: the id from list.'},
            },
            'required': ['action'],
            'additionalProperties': False,
        },
    },
}


SOURCES_NEEDED = (
    'Gib mit sources an, wo der Auftrag nachsehen muss: mail, documents, calendar, oder [] für nichts davon. '
    'Ist es unklar, frag die Person. Ohne diese Angabe fehlten der Automation Dinge, mit denen die Person rechnet.'
)


def _protocol(owner, action, summary, *, before=None, after=None, item_id=None):
    from myai.action_log import SCHEDULE, logged

    return logged(owner, SCHEDULE, action, summary, before=before, after=after, item_id=item_id)[1]


def _propose(owner, plan, mail='', since=None):
    """A plan from the chat waits for the person's click: its text later runs as their request.

    The card shows the whole request, so nothing a read mail or page slipped
    into the chat can hide behind a title.
    """
    from myai.action_log import SCHEDULE, stage
    from myai.automation_sources import personal

    schedule_id = str(uuid.uuid4())
    snapshot = {
        'id': schedule_id,
        'session_id': None,
        'since': _naive(since or _now()).isoformat() if plan['kind'] == REPLY else None,
        'mail': mail,
        **plan,
    }
    what = 'Nachfassen' if plan['kind'] == REPLY else 'Zeitplan'
    how = f', {describe_how(plan, personal(owner))}' if plan['kind'] == TASK else ''
    if mail:
        how = f', Antwort auf „{json.loads(mail)["subject"]}“'
    summary = f'{what} „{plan["title"]}“ anlegen: {describe(plan)}{how}'
    entry = stage(owner, None, SCHEDULE, 'create', summary, after=snapshot, item_id=schedule_id)
    return {
        'output': 'Noch nicht angelegt. Die Karte im Chat zeigt den ganzen Auftrag und wartet auf den Klick.',
        'confirmation': {'id': entry, 'summary': summary + '?', 'label': 'Anlegen'},
        'exit_code': 0,
    }


def _chat_mail(owner, values):
    """The sent mail the chat names for a follow-up, checked in the mailbox itself."""
    if not values.get('message_id'):
        return '', None
    from myai import mail_followup
    from myai.briefing import _run
    from myai.mail_tool import _box

    _, account_id, _ = _box(owner, values)
    return _run(lambda: mail_followup.anchor(owner, account_id, values['message_id']), 60)


def _state_word(item):
    if item['paused_until']:
        return f', pausiert bis {date.fromisoformat(item["paused_until"]).strftime("%d.%m.%Y")}'
    return '' if item['active'] else ', erledigt' if item['done'] else ', pausiert'


def tool(content, owner):
    """Run one manage_schedules call; changes go into the protocol with undo (A1)."""
    from myai.engine.user_time import get_user_tz_name

    try:
        values = json.loads(content)
    except (TypeError, ValueError):
        values = None
    if not isinstance(values, dict):
        return {'error': 'Bitte JSON mit action angeben.', 'exit_code': 1}
    action = values.pop('action', None)
    try:
        if running.get():
            _bad('Ein geplanter Auftrag legt keine weiteren Zeitpläne an.', 409)
        if action == 'list':
            items = list_schedules(owner)
            lines = [f'- {item["title"]} ({item["when"]}{_state_word(item)}) id={item["id"]}' for item in items]
            return {'output': '\n'.join(lines) or 'Keine Zeitpläne.', 'exit_code': 0}
        if action == 'delete':
            snapshot = delete(owner, values.get('id'))
            line = _protocol(
                owner, 'delete', f'Zeitplan „{snapshot["title"]}“ gelöscht', before=snapshot, item_id=snapshot['id']
            )
            return {'output': f'Zeitplan gelöscht. {line}', 'exit_code': 0}
        if action not in ('create', 'follow_up'):
            _bad('Unbekannte Aktion. Erlaubt: create, follow_up, list, delete.')
        values['kind'] = REPLY if action == 'follow_up' else TASK
        if action == 'create' and values.get('research') != 'deep' and not isinstance(values.get('sources'), list):
            _bad(SOURCES_NEEDED)
        # Model, personality, instruction, pages and output only from the settings, where the person sees them. The own
        # places stand on the card.
        for key in ('provider', 'persona', 'instruction', 'skill', 'sites', 'style', 'only_new', 'output', 'important'):
            values.pop(key, None)
        for key in ('mailbox_id', 'document'):
            values.pop(key, None)
        from myai.persona_rights import answering_template

        # P1: an automation a personality proposes runs as that personality, never with more rights.
        values['persona'] = answering_template()
        plan = definition(values, get_user_tz_name() or 'Europe/Berlin')
        return _propose(owner, plan, *(_chat_mail(owner, values) if action == 'follow_up' else ()))
    except HTTPException as error:
        return {'error': str(error.detail), 'exit_code': 1}
    except (OSError, SQLAlchemyError, ValueError):
        return {'error': 'Der Zeitplan konnte gerade nicht vorbereitet werden.', 'exit_code': 1}


# Runner --------------------------------------------------------------------


class _Request:
    """The owner's own planned request, handed to the normal chat route."""

    def __init__(self, app, owner, body):
        self.app = app
        self.state = SimpleNamespace(current_user=owner, api_token=False)
        self.cookies, self.headers, self._body = {}, {}, body

    async def json(self):
        return self._body

    async def is_disconnected(self):
        return False


def _model(owner, item, prefs):
    """The automation's own model; else for thorough research the research model; else the model its personality
    answers with in the chat; else the main model.

    Without a saved main role it is the model chatted with last. The card and the estimate ask here too
    (``shown_model``), so they name the model that will run.
    """
    from myai.assistant import _PROVIDER_SPECS, read_provider
    from myai.mail_model import LAST_CHAT
    from myai.model_roles import resolve_role

    provider = item.get('provider') or ''
    if provider:
        record = read_provider(owner, provider)
        spec = _PROVIDER_SPECS.get(provider)
        if not record or not record['model'] or not spec or (spec['requires_api_key'] and not record['key']):
            _bad('Das gewählte Modell ist nicht mehr eingerichtet. Bitte die Automation bearbeiten.', 409)
        return {'provider': provider, 'model': record['model'], 'base_url': record['base_url']}
    if item.get('research') == 'deep':
        record = resolve_role(owner, 'deep_research', inherit_chat=False)
        if record is not None:
            return {key: record[key] for key in ('provider', 'model', 'base_url')} | {'model_role': 'deep_research'}
    own = prefs.get('myai_persona_models')
    own = own.get(item.get('persona') or '') if isinstance(own, dict) else None
    if own:
        return _model(owner, {'provider': own}, prefs)
    record = resolve_role(owner, 'main', inherit_chat=False)
    if record is not None:
        return {key: record[key] for key in ('provider', 'model', 'base_url')} | {'model_role': 'main'}
    if isinstance(prefs.get(LAST_CHAT), dict) and isinstance(prefs[LAST_CHAT].get('provider'), str):
        return {'provider': prefs[LAST_CHAT]['provider']}
    _bad('Bitte zuerst ein Chatmodell einrichten.', 409)


def shown_model(owner, item, prefs=None):
    """The model a run would use now: {'label', 'model'}, or {'error'} with the reason it could not run."""
    from myai.assistant import _PROVIDER_SPECS, _owner_preferences, read_provider

    try:
        record = _model(owner, item, _owner_preferences(owner) if prefs is None else prefs)
        name = record.get('model') or (read_provider(owner, record['provider']) or {}).get('model') or ''
    except HTTPException as error:
        return {'error': str(error.detail)}
    return {'label': (_PROVIDER_SPECS.get(record['provider']) or {}).get('label') or '', 'model': name}


def _personality(item, prefs):
    """The chosen personality plus the automation's own instruction, as the chat's persona."""
    key, instruction = item.get('persona') or '', item.get('instruction') or ''
    if not key and not instruction:
        return None
    persona = {'name': '', 'system_prompt': '', 'inject_prefix': '', 'inject_suffix': '', 'temperature': 1.0}
    persona['max_tokens'] = 0
    if key:
        template = _persona_template(prefs, key)
        if template is None:
            _bad('Die gewählte Persönlichkeit gibt es nicht mehr. Bitte die Automation bearbeiten.', 409)
        for field, default in tuple(persona.items()):
            value = template.get(field, default)
            persona[field] = value if isinstance(value, type(default)) or field == 'temperature' else default
        if key.startswith('user-'):
            persona['id'] = key  # P1: its rights are found by id, also after a rename
    if instruction:
        prompt = 'Anweisung für diese Automation:\n' + instruction
        persona['system_prompt'] = f'{persona["system_prompt"]}\n\n{prompt}' if persona['system_prompt'] else prompt
    if len(persona['system_prompt']) > 10000:
        _bad('Persönlichkeit und Anweisung sind zusammen zu lang.', 409)
    return persona | {'enabled': True}


def _chat_body(owner, item, session_id):
    from myai.assistant import _owner_preferences
    from myai.assistant_context import web_enabled_for

    prefs = _owner_preferences(owner)
    model = _model(owner, item, prefs)
    research = item.get('research') or HOW['research']
    web = research != 'off' and web_enabled_for(owner)
    # Only the request goes to the model, not the automation's whole chat; „Nur Neues“ adds the last results.
    context = {
        'chat_history': False,
        'memories': prefs.get('memory_enabled') is not False,
        'skills': prefs.get('skills_enabled') is not False,
        'web': web,
    }
    skill = item.get('skill') or ''
    if skill and (missing := _skill_missing(owner, skill, prefs)):
        _bad(missing, 409)
    earlier = _earlier_results(item | {'owner': owner}, session_id) if item.get('only_new') else ''
    since = _period(item, _now(), _last_look(item | {'owner': owner}))
    task = _task(item, research, earlier=bool(earlier), since=since, box=_box_name(owner, item))
    message = f'{AUTOMATIC}{item["title"]}“ (automatisch gestartet):\n{task}'
    body = {
        **model,
        'message': message,
        'session_id': session_id,
        'timezone': item['timezone_name'],
        'response_language': 'de',
        'context': context,
    }
    if earlier:
        # Never part of the request: they may repeat what a page or a mail said (assistant_turn_prepare marks them).
        body['earlier_results'] = earlier
    if research == 'deep':
        body['mode'] = 'deep_research'
    sites = [site for site in (item.get('sites') or '').split('\n') if site]
    if web and sites:
        # „Nur auf bestimmten Seiten“: the run may read only these sites (web_sites.check_page).
        body['web_sites'] = sites
    persona = _personality(item, prefs)
    if persona is not None:
        body['persona'] = persona
    return body


def _box_name(owner, item):
    """The name of the one mailbox this automation reads, or ''."""
    from myai.mail_followup import mailboxes

    chosen = item.get('mailbox_id') or ''
    return dict(mailboxes(owner)).get(chosen, '') if chosen else ''


# How far back a run looks at most, also after a long pause.
PERIOD_LIMIT = timedelta(days=31)
_WEEKDAYS = ('Montag', 'Dienstag', 'Mittwoch', 'Donnerstag', 'Freitag', 'Samstag', 'Sonntag')


def _period(item, now, last):
    """Since when a repeating run looks, so nothing between two runs is left out: on a Monday after the working days
    also the weekend. ``last``: when the last run that looked everywhere began; without one the planned time before
    this run. None for a one-time plan."""
    if item['repeat'] == 'once':
        return None
    since = last
    if since is None:
        try:
            slots = []
            moment = now - PERIOD_LIMIT
            while (upcoming := next_run(item, moment)) is not None and upcoming <= now:
                slots.append(upcoming)
                moment = upcoming
        except (ValueError, ZoneInfoNotFoundError):
            return None
        # A due run is itself the newest planned time; a run started by hand comes after it.
        slots = slots if item.get('manual') else slots[:-1]
        since = slots[-1] if slots else None
    return None if since is None else max(since, now - PERIOD_LIMIT)


def _since_words(item, since):
    moment = since.astimezone(resolve_user_timezone(item['timezone_name']))
    return f'{_WEEKDAYS[moment.weekday()]}, {moment.strftime("%d.%m., %H:%M")}'


def _task(item, research, *, earlier=False, since=None, box=''):
    """The request with where to look, the shape of the result and "only news", in plain words."""
    skill = item.get('skill') or ''
    parts = [skill and f'Wende den Skill „{skill}“ an.', item['request']]
    sites = [site for site in (item.get('sites') or '').split('\n') if site]
    if sites:
        hosts = [site for site in sites if '://' not in site]
        line = f'Quellen: Sieh nur auf diesen Webseiten nach: {", ".join(sites)}.'
        if hosts:
            line += ' Suche dafür im Web mit ' + ' bzw. '.join(f'site:{host}' for host in hosts)
            line += ' und öffne die passenden Seiten. Findest du keine, öffne '
            line += ' bzw. '.join(f'https://{host}' for host in hosts) + '.'
        if len(hosts) < len(sites):
            line += ' Lies die genannten Adressen direkt.'
        parts.append(line)
    own = [_SOURCE_TEXT[source] for source in (item.get('sources') or '').split(',') if source in _SOURCE_TEXT]
    if box:
        own = [f'{text} im Postfach „{box}“' if text == _SOURCE_TEXT['mail'] else text for text in own]
    if own:
        parts.append(f'Sieh {"außerdem " if research != "off" else ""}nach in {", ".join(own)}.')
    style = item.get('style') or ''
    if style:
        parts.append(_STYLE_TEXT[style] + (' Nenne die Quellen mit Link.' if research != 'off' else ''))
    if item.get('only_new'):
        parts.append(
            'Nur Neues: Vergleiche mit den früheren Ergebnissen und nenne nur, was seitdem neu ist. '
            f'Gibt es nichts Neues, antworte nur mit „{NOTHING_NEW}“ – genau diese zwei Wörter, '
            'ohne Überschrift, Datum oder weiteren Satz.'
            + ('' if earlier else ' Es gibt noch kein früheres Ergebnis: Nenne alles, was zum Auftrag passt.')
        )
    if since is not None:
        parts.append(f'Zeitraum: alles seit {_since_words(item, since)}, damit zwischen zwei Durchgängen nichts fehlt.')
    if item.get('notify') == 'important':
        parts.append(
            f'Nur wenn wichtig: Wichtig ist für mich {item.get("important") or IMPORTANT}. Ist nichts davon dabei, '
            f'antworte nur mit „{NOTHING_IMPORTANT}“ – genau diese zwei Wörter, ohne Überschrift oder weiteren Satz.'
        )
    return '\n'.join(part for part in parts if part)


EARLIER_LIMIT = 6000
AUTOMATIC = 'Geplanter Auftrag „'


def _earlier_results(item, session_id):
    """The automation's earlier results, newest first and dated, as data to compare with; '' when there are none.

    Several, not only the last one: news from an earlier run is not news again. Only whole results of its own runs
    with the same question count, never a failed run, a chat about a result or an answer to an older request.
    """
    with _db() as db:
        rows = (
            db.query(ChatMessage.content, ChatMessage.timestamp)
            .join(Session, Session.id == ChatMessage.session_id)
            .join(ScheduleRun, ScheduleRun.message_id == ChatMessage.id)
            .filter(
                ScheduleRun.schedule_id == item['id'],
                ScheduleRun.state == run_states.SUCCEEDED,
                ScheduleRun.outcome == run_states.RESULT,
                ScheduleRun.subject == _subject(item),
                ChatMessage.session_id == session_id,
                Session.owner == item['owner'],
            )
            .order_by(ScheduleRun.created_at.desc())
            .limit(50)
            .all()
        )
    zone, parts, room = resolve_user_timezone(item['timezone_name']), [], EARLIER_LIMIT
    for row in rows:
        text = without_thinking(row.content or '').strip()
        if not text:
            continue
        stamp = _aware(row.timestamp).astimezone(zone).strftime('%d.%m.%Y, %H:%M') if row.timestamp else ''
        part = f'[{stamp}]\n{text}' if stamp else text
        if len(part) > room:
            if not parts:
                parts.append(part[:room] + ' […]')
            break
        parts.append(part)
        room -= len(part) + 2
    return '\n\n'.join(parts)


def nothing_new(text, words='nichts neues'):
    """The answer is exactly "Nichts Neues" (case, punctuation and markup aside).

    Anything more, even "Nichts Neues, aber …", counts as news: news must never be lost.
    """
    return re.sub(r'[\W_]+', ' ', text or '').strip().lower() == words


def nothing_important(text):
    """„Nur wenn wichtig“: the answer is exactly "Nichts Wichtiges"; anything more is worth a notice."""
    return nothing_new(text, 'nichts wichtiges')


def _answer(owner, message_id):
    """The answer of a run by its message id: (text, metadata), or None when it is not (or no longer) in the chat.

    Reasoning (<think>…</think>) never goes into the document nor counts as news.
    """
    with _db() as db:
        row = (
            db.query(ChatMessage)
            .join(Session, Session.id == ChatMessage.session_id)
            .filter(ChatMessage.id == (message_id or ''), Session.owner == owner)
            .one_or_none()
        )
        return None if row is None else (without_thinking(row.content or ''), _meta(row))


def _tag(db, message_id, item):
    """Mark the answer as this automation's result: the chat offers „Passt so“ / „Bitte anders“ under it."""
    row = db.get(ChatMessage, message_id)
    if row is not None:
        meta = {**_meta(row), 'automation': {'id': item['id'], 'title': item['title']}}
        row.meta_data = json.dumps(meta, ensure_ascii=False)
        db.flush()


def _document_text(item, text, meta, gap):
    """One result as a dated section, with its research sources as links; ``gap`` says what it lacks."""
    stamp = _now().astimezone(resolve_user_timezone(item['timezone_name'])).strftime('%d.%m.%Y, %H:%M')
    links = []
    for source in meta.get('research_sources') or []:
        url = source.get('url') if isinstance(source, dict) else None
        if isinstance(url, str) and url.startswith('https://') and not any(char.isspace() for char in url):
            title = ' '.join(str(source.get('title') or url).replace('[', '').replace(']', '').split())[:200]
            links.append(f'- [{title}]({url.replace("(", "%28").replace(")", "%29")})')
    body = text.strip() + (('\n\n### Quellen\n' + '\n'.join(links)) if links else '')
    note = f'> Unvollständig: {gap}\n\n' if gap else ''
    return f'## {stamp}\n\n{note}{body}\n'


def _target(db, row, owner):
    """The automation's document and whether it can be written: (document or None, 'ok' | 'gone' | 'trash').

    Archived only means put aside: it keeps being updated. In the trash it waits for the person; gone means gone."""
    from myai.base.database import Document

    doc = db.get(Document, row.document_id) if row.document_id else None
    if doc is None or doc.owner != owner:
        return None, 'gone' if row.document_id else 'ok'
    return doc, 'ok' if doc.is_active else 'trash'


def _write_document(db, row, item, end):
    """Keep the automation's document up to date: replace it, or put the newest result on top; returns (document,
    what the person should know or '').

    A document that is gone is made anew, and the result says so; a document in the trash is never written (the caller
    checks ``_target`` first). Part of the transaction that ends the run (``_save_end``), which holds the database:
    nobody saves the document in between.
    """
    from myai.api.document_helpers import add_document, apply_document_revision, document_revision

    head = f'# {item["title"]}\n\n'
    section = _document_text(item, end.text, end.meta, end.gap)
    doc, found = _target(db, row, item['owner'])
    if doc is None:
        doc = add_document(
            db, owner=item['owner'], title=item['title'], content=head + section, language='markdown', source='ai'
        )
        db.flush()
        row.document_id, row.document_chosen = doc.id, False
        return doc, 'Das bisherige Dokument gab es nicht mehr, es ist neu angelegt.' if found == 'gone' else ''
    old, note = doc.current_content or '', ''
    if row.document_chosen:
        # The person's own document keeps its heading; the result goes right below it.
        head = old.split('\n', 1)[0] + '\n\n' if old.startswith('# ') else ''
    if item['output'] == 'replace':
        content = head + section
    else:
        # The first line is the heading: the automation's, also when its title changed meanwhile, or the person's own.
        rest = old.split('\n', 1)[1] if old.startswith('# ') and '\n' in old else old
        content = head + section + ('\n' + rest.lstrip('\n') if rest.strip() else '')
        if len(content) > DOCUMENT_LIMIT:
            starts = [
                match.start()
                for match in _RESULT_START.finditer(content, len(head) + 1)
                if match.start() <= DOCUMENT_LIMIT
            ]
            content = content[: starts[-1] if starts else DOCUMENT_LIMIT].rstrip() + '\n'
            note = FULL
    apply_document_revision(
        db, doc, content, document_revision(doc), source='ai', summary=f'Automation „{item["title"]}“'
    )
    return doc, note


# A collecting document that holds this much is about full: older results start to fall off (``DOCUMENT_LIMIT``).
NEARLY_FULL = 0.9
FULL = 'Das Dokument ist voll: Die ältesten Ergebnisse sind herausgefallen, im Verlauf des Dokuments stehen sie noch.'


def _document_problem(owner, item):
    """What keeps the automation's document from taking its results as the person expects, for the card."""
    from myai.automation_sources import Problem

    if item['output'] == 'chat' or not item.get('document_id'):
        return []
    with _db() as db:
        row = SimpleNamespace(document_id=item['document_id'])
        doc, found = _target(db, row, owner)
        if found == 'trash':
            text = f'Das Dokument „{doc.title}“ liegt im Papierkorb. Ergebnisse kommen bis dahin nur in den Chat.'
            return [Problem('document', text, blocks=False)]
        full = doc is not None and len(doc.current_content or '') >= NEARLY_FULL * DOCUMENT_LIMIT
        if full and item['output'] == 'append':
            text = f'Das Dokument „{doc.title}“ ist fast voll. Die ältesten Ergebnisse fallen bald heraus.'
            return [Problem('document', text, blocks=False)]
    return []


def _keeps_whole_state(db, row):
    """An „immer aktuell“ document that shows a whole result: an incomplete one does not replace it."""
    from myai.base.database import Document

    doc = db.get(Document, row.document_id) if row.document_id else None
    if doc is None or not doc.is_active:
        return False
    written = (
        db.query(ScheduleRun.state)
        .filter_by(schedule_id=row.id, document_id=doc.id, delivery=schedule_runs.DELIVERED)
        .order_by(ScheduleRun.created_at.desc())
        .first()
    )
    return written is None or written.state != run_states.PARTIAL


def _documents_allowed(app, owner):
    """The person may still use documents: checked at each run, not only when saved."""
    manager = getattr(getattr(app, 'state', None), 'auth_manager', None)
    if manager is None:
        return True  # a profile without accounts has one person with every right
    try:
        privileges = manager.get_privileges(owner)
    except Exception:  # noqa: BLE001 - unknown means no
        return False
    return isinstance(privileges, dict) and privileges.get('can_use_documents', True) is not False


def _session(item):
    """The schedule's own chat; made again if the person deleted it.

    A chat in the Papierkorb counts as deleted: the run writes into a new, visible chat, not into the
    hidden one (which would refuse the turn for 30 days).
    """
    from myai.trash import chat_in_trash

    with _db() as db:
        run = schedule_runs.hold(db, item['run_id'])
        row = db.get(Schedule, item['id'])
        known = row.session_id and db.query(Session.id).filter_by(id=row.session_id, owner=row.owner).first()
        if not known or chat_in_trash(db, row.session_id):
            session_id = str(uuid.uuid4())
            db.add(Session(id=session_id, owner=row.owner, name=row.title, endpoint_url='', model='', headers={}))
            db.flush()
            row.session_id = session_id
        run.session_id = row.session_id
        db.commit()
        return run.session_id


def _post(owner, session_id, text):
    """A short MyAI line in a chat, without a model; returns its message id."""
    from myai.chat_versions import writing

    # CA1: while the person replaces a version in this chat, the line waits for that turn to end.
    with writing(session_id), _db() as db:
        message_id = _line(db, owner, session_id, text)
        db.commit()
    return message_id


def _line(db, owner, session_id, text):
    if db.query(Session.id).filter_by(id=session_id, owner=owner).first() is None:
        return None  # the person deleted the chat meanwhile
    message_id, now = str(uuid.uuid4()), _naive(_now())
    db.add(ChatMessage(id=message_id, session_id=session_id, role='assistant', content=text, timestamp=now))
    db.execute(update(Session).where(Session.id == session_id, Session.owner == owner).values(last_message_at=now))
    db.flush()
    return message_id


@dataclass(frozen=True)
class End:
    """How a run ended, before it is saved."""

    state: str
    result: str
    outcome: str = ''
    message_id: str | None = None
    line: str = ''  # what MyAI writes into the automation's chat itself
    notify: bool = False
    seen: bool = False  # every place was read and its result is out: the next run may compare with this state
    again: bool = False  # the time was not used up: due again
    checked: int = 0
    planned: int = 0
    delivery: str = schedule_runs.NO_DELIVERY
    document: bool = False  # the text below goes into the document
    text: str = ''
    meta: dict | None = None
    gap: str = ''


UNCLEAR = 'Ob eine begonnene Änderung geklappt hat, ist unklar. Bitte im Chat nachsehen.'
_READING = {'delegate_task', 'delegate_team', 'ask_user', 'update_plan', 'plan_literature_review'}


def _action_unclear(meta):
    """A step that changes something was begun and never reported back."""
    from myai.engine.kept_steps import reads_only

    return any(
        isinstance(step, dict)
        and step.get('status') in ('started', 'outcome_unknown')
        and step.get('tool') not in _READING
        and not reads_only(step.get('tool'), step.get('call') or step.get('command'))
        for step in (meta or {}).get('tool_events') or ()
    )


def _step_failed(meta):
    events = meta.get('tool_events') if isinstance(meta, dict) else None
    return any(
        isinstance(event, dict)
        and (
            event.get('exit_code') not in (None, 0)
            or event.get('error')
            or event.get('partial')
            or event.get('status') in ('error', 'failed', 'outcome_unknown')
        )
        for event in events or ()
    )


def _begin(item):
    with _db() as db:
        if not schedule_runs.take(db, item['run_id'], now=_naive(_now()), lease=LEASE):
            raise RunLost(item['run_id'])
        db.commit()


def _progress(run_id, **values):
    """Note how far the run got; raises RunLost when it was stopped or its automation changed."""
    with _db() as db:
        run = schedule_runs.hold(db, run_id)
        for key, value in values.items():
            setattr(run, key, value)
        db.commit()


async def _run_task(app, item, session_id):
    """The normal chat turn. Its after-work (memory proposals, skill learning) stays with live chats.

    Returns (answer message id, error); the error is empty when the answer is complete.
    """
    from myai.assistant import chat
    from myai.chat_versions import free

    # CA1: while the person replaces a version in this chat, the run waits for that turn to end.
    await free(session_id)
    response = await chat(_Request(app, item['owner'], _chat_body(item['owner'], item, session_id)))
    done, errors, message_id = False, [], ''
    async with aclosing(response.body_iterator) as stream:
        async for chunk in stream:
            for line in (chunk.decode() if isinstance(chunk, bytes) else chunk).splitlines():
                if line == 'data: [DONE]':
                    done = True
                elif line.startswith('data: '):
                    try:
                        event = json.loads(line[6:])
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    if event.get('error'):
                        errors.append(str(event['error']))
                    if event.get('type') == 'run_started' and isinstance(event.get('message_id'), str):
                        # Kept at once: after a crash this message says what the run had begun.
                        message_id = event['message_id']
                        await asyncio.to_thread(_progress, item['run_id'], message_id=message_id)
    return message_id, '' if done and not errors else errors[0] if errors else 'nicht fertig geworden'


async def _check_reply(item):
    """Read only: did the awaited mail arrive since the plan was made? (``myai.mail_followup``)"""
    from myai import mail_followup

    about, sender = f'Nachfassen „{item["title"]}“: ', item['sender']
    if not _mail_reading(item['owner']):
        # Reading went off after the plan was taken: it is not used up and runs once reading is back.
        text = about + FOLLOW_UP_PAUSED
        return End(run_states.NEEDS_USER, text, line=text, notify=True, again=True)
    mail = json.loads(item['mail']) if item.get('mail') else None
    since = _aware(item['since'])
    found = await mail_followup.check(item['owner'], sender, since, mail, item.get('mailbox_id') or '')
    day = since.astimezone(resolve_user_timezone(item['timezone_name'])).strftime('%d.%m.')
    counts = {'checked': found.mailboxes - len(found.unread), 'planned': found.mailboxes}
    state, notify = run_states.SUCCEEDED, True
    if found.answered:
        outcome, notify = run_states.REPLY_FOUND, False
        text = f'{sender} hat auf „{mail["subject"]}“ geantwortet. Nichts zu tun.'
    elif found.seen and not mail:
        outcome, notify = run_states.MAIL_FOUND, False
        text = f'Seit {day} ist eine Mail von {sender} da. Ob es die erwartete Antwort ist, siehst du im Postfach.'
    elif not counts['checked']:
        state, outcome = run_states.FAILED, run_states.UNCHECKED
        text = 'Das Postfach ließ sich nicht prüfen. Bitte selbst nachsehen.'
    elif found.unread:
        state, outcome = run_states.PARTIAL, run_states.UNCHECKED
        text = (
            f'Bisher nichts von {sender} gefunden. Nicht ganz geprüft: {", ".join(found.unread)}. '
            'Bitte dort selbst nachsehen.'
        )
    else:
        outcome = run_states.NO_REPLY
        what = f'auf „{mail["subject"]}“ ' if mail else ''
        text = f'Von {sender} kam {what}seit {day} keine Antwort.'
        if found.seen:
            text += ' Eine andere Mail von dieser Adresse ist da.'
    return End(state, about + text, outcome, line=about + text, notify=notify, **counts)


def _says(item, news):
    mode = item.get('notify') or 'always'
    # What did not work speaks up unless the person wants no notices at all.
    return mode != 'never' and (mode == 'always' or news)


@contextmanager
def _own_rights(owner, persona, prefs):
    """The rights of the automation's personality, as its answer gets them (assistant_turn_prepare._chat_turn)."""
    from myai import persona_rights

    token = persona_rights.current.set(persona_rights.for_turn(prefs, persona, owner=owner))
    try:
        yield
    finally:
        persona_rights.current.reset(token)


async def _task_run(app, item, session_id):
    """One run through the chat; with one mailbox chosen it reads no other."""
    from myai.assistant import _owner_preferences
    from myai.automation_sources import mailbox

    prefs = _owner_preferences(item['owner'])
    box_token = mailbox.set(item.get('mailbox_id') or '')
    try:
        return await _task_steps(app, item, session_id, prefs)
    finally:
        mailbox.reset(box_token)


async def _task_steps(app, item, session_id, prefs):
    from myai.automation_sources import Evidence, evidence, missing_right, open_tools, source_mark, tools
    from myai.permission_ask import held

    def missing():
        _progress(item['run_id'])  # stopped or changed meanwhile: nothing more is read
        return missing_right(item, _documents_allowed(app, item['owner']))

    with _own_rights(item['owner'], _personality(item, prefs), prefs):
        # Nothing is read before this check, and it holds once more for the model: reading may have taken a while.
        wanted = await asyncio.to_thread(missing)
        mark = None if wanted else await source_mark(item, missing)
        wanted = wanted or await asyncio.to_thread(missing)
    if wanted:
        notify = _says(item, True)
        return End(run_states.NEEDS_USER, wanted[:300], line=wanted if notify else '', notify=notify)
    # „Jetzt ausführen“ always asks the model: the person wants a fresh result.
    if mark is not None and mark == item.get('source_mark') and not item.get('manual'):
        # Nothing changed where the automation looks: „Nichts Neues“ without asking the model. Whoever wants a
        # notice each time also finds the line in the automation's chat.
        always = _says(item, False)
        line = NOTHING_NEW if always else ''
        return End(run_states.SUCCEEDED, 'Nichts Neues', run_states.NOTHING, line=line, notify=always)
    over, budget = await asyncio.to_thread(_claim_cap, item, prefs)
    if over:
        # Said once in a month: an hourly automation does not repeat it every hour. Who starts it by hand hears it.
        notify = _says(item, True) and (bool(item.get('manual')) or not await asyncio.to_thread(_cap_told, item))
        line = over if notify else ''
        return End(run_states.NEEDS_USER, over, schedule_runs.OVER_BUDGET, line=line, notify=notify)
    asked, held_token, tools_token, seen_token = [], None, None, None
    try:
        seen = Evidence(since=await asyncio.to_thread(_last_look, item))
        held_token, tools_token, seen_token = held.set(asked), tools.set(open_tools(item)), evidence.set(seen)
        await asyncio.to_thread(_progress, item['run_id'], step=schedule_runs.ASKING, source_mark=mark or '')
        message_id, error = await _run_task(app, item, session_id)
    finally:
        if seen_token is not None:
            evidence.reset(seen_token)
        if tools_token is not None:
            tools.reset(tools_token)
        if held_token is not None:
            held.reset(held_token)
        if budget is not None:
            usage_costs.release(item['owner'], budget)
    if error:
        return await asyncio.to_thread(_broken, item, f'Fehler: {error}')
    # U5 B: a first change nobody allowed yet did not happen; the question waits for the next open.
    waits = ('Wartet auf deine Erlaubnis: ' + '; '.join(asked))[:300] if asked else ''
    # Kept with the run: after a crash its output is judged by what was really read.
    kept = {'step': schedule_runs.DELIVERING, 'result': waits, 'evidence': seen.saved()}
    await asyncio.to_thread(_progress, item['run_id'], **kept)
    return await asyncio.to_thread(_judge, app, item, message_id, waits)


def _cap_told(item):
    with _db() as db:
        return schedule_runs.told_over_budget(db, item['run_id'], _now().strftime('%Y-%m'))


def _last_look(item):
    """When the last run with the same question began that looked everywhere with success."""
    with _db() as db:
        began = (
            db.query(ScheduleRun.started_at)
            .filter_by(schedule_id=item['id'], subject=_subject(item), state=run_states.SUCCEEDED)
            .order_by(ScheduleRun.created_at.desc())
            .limit(1)
            .scalar()
        )
    return _aware(began)


def _evidence(run_id):
    from myai.automation_sources import Evidence

    with _db() as db:
        return Evidence.load(db.query(ScheduleRun.evidence).filter_by(id=run_id).scalar())


def _broken(item, text, state=run_states.FAILED):
    """The run did not come to its end: say so, and whether something it had begun is left open."""
    with _db() as db:
        message_id = db.query(ScheduleRun.message_id).filter_by(id=item['run_id']).scalar()
    found = _answer(item['owner'], message_id)
    if found and _action_unclear(found[1]):
        state, text = run_states.OUTCOME_UNCLEAR, UNCLEAR
    # Its line in the chat also carries the notice to the phone.
    notify = _says(item, True)
    line = '' if found or not notify else 'Das hat nicht geklappt. ' + text.removeprefix('Fehler: ')
    return End(state, text[:300], message_id=message_id if found else None, line=line, notify=notify)


def _judge(app, item, message_id, waits=''):
    """What the finished answer is worth: whole or with gaps, news or not, and where it goes."""
    from myai.automation_sources import coverage

    text, meta = _answer(item['owner'], message_id) or ('', {})
    chosen, missed = coverage(item, meta, _evidence(item['run_id'])) if message_id else ([], [])
    unimportant = item.get('notify') == 'important' and nothing_important(text)
    nothing = (bool(item.get('only_new')) and nothing_new(text)) or unimportant
    gap = _gap(chosen, missed) or ('MyAI ist nicht ganz fertig geworden.' if meta.get('stopped') else '')
    end = End(
        run_states.PARTIAL if gap else run_states.SUCCEEDED,
        gap or ('Nichts Wichtiges' if unimportant else 'Nichts Neues' if nothing else 'Erledigt'),
        run_states.NOTHING if nothing else run_states.RESULT,
        message_id=message_id or None,
        notify=_says(item, not nothing),
        checked=len(chosen) - len(missed),
        planned=len(chosen),
        text=text,
        meta=meta,
        gap=gap,
    )
    if waits:
        end = changed(end, state=run_states.NEEDS_USER, result=waits, notify=_says(item, True))
    elif _action_unclear(meta):
        return changed(end, state=run_states.OUTCOME_UNCLEAR, result=UNCLEAR, notify=_says(item, True))
    # A place that could not be read in this run (a failed step) must be looked at again next time.
    end = changed(end, seen=not gap and not waits and not _step_failed(meta))
    if nothing or not text.strip() or item.get('output') not in ('replace', 'append'):
        return end
    if not _documents_allowed(app, item['owner']):
        if waits:
            return changed(end, delivery=schedule_runs.CHAT_ONLY)
        text = 'Erledigt; dein Konto darf keine Dokumente anlegen, das Ergebnis steht im Chat'
        return changed(end, state=run_states.PARTIAL, result=text, delivery=schedule_runs.CHAT_ONLY)
    return changed(end, document=True)


def _gap(chosen, missed):
    if not missed:
        return ''
    names = ', '.join(missed)
    if len(chosen) == 1:
        return f'Nicht geprüft: {names}.'
    return f'{len(chosen) - len(missed)} von {len(chosen)} Quellen geprüft. Nicht geprüft: {names}.'


def _save_end(item, end):
    """Everything a run leaves behind, in one transaction that first checks the run is still ours: its line in the
    chat, the document, how it ended, the state of its places and the notice for the phone. Returns the result line.
    """
    from myai.chat_versions import writing

    # CA1: while the person replaces a version in this chat, the line waits for that turn to end.
    with writing(item['session_id']) if end.line else nullcontext(), _db() as db:
        run = schedule_runs.hold(db, item['run_id'])
        row, now = db.get(Schedule, item['id']), _naive(_now())
        state, result, delivery, message_id = end.state, end.result, end.delivery, end.message_id
        document = None
        trashed = _target(db, row, item['owner']) if end.document else (None, '')
        if end.document and trashed[1] == 'trash':
            # Never into a document the person put into the trash, and never quietly into a new one instead.
            delivery = schedule_runs.CHAT_ONLY
            state = run_states.PARTIAL if state == run_states.SUCCEEDED else state
            text = f'Das Dokument „{trashed[0].title}“ liegt im Papierkorb. Das Ergebnis steht im Chat.'
            result = text if state == run_states.PARTIAL and not end.gap else f'{result} {text}'
        elif end.document and end.gap and item['output'] == 'replace' and _keeps_whole_state(db, row):
            delivery = schedule_runs.CHAT_ONLY
            result += ' Das Dokument zeigt weiter den letzten vollständigen Stand.'
        elif end.document:
            (document, note), delivery = _write_document(db, row, item, end), schedule_runs.DELIVERED
            if state == run_states.SUCCEEDED:
                result = f'Erledigt, im Dokument „{document.title}“'
            if note:
                result = f'{result}. {note}' if state == run_states.SUCCEEDED else f'{result} {note}'
            for older in schedule_runs.undelivered(db, row.id):
                older.delivery = schedule_runs.CHAT_ONLY  # never over a newer result
        elif delivery == schedule_runs.PENDING and run.attempts >= schedule_runs.MAX_ATTEMPTS:
            delivery, result = schedule_runs.CHAT_ONLY, schedule_runs.ONLY_IN_CHAT
        if end.line:
            message_id = _line(db, row.owner, item['session_id'], end.line)
        elif message_id and end.outcome == run_states.RESULT:
            _tag(db, message_id, item)
        document_id = document.id if document is not None else None
        schedule_runs.end(
            run,
            state,
            result,
            now,
            outcome=end.outcome,
            message_id=message_id,
            document_id=document_id,
            delivery=delivery,
            checked=end.checked,
            planned=end.planned,
        )
        row.last_result, row.last_run = result[:300], now
        # Only now, with the result out, does the next run compare with what this one saw.
        if end.seen and run.source_mark:
            row.source_mark = run.source_mark
        if end.again and run.trigger == DUE:
            row.active, row.next_run = True, now
        if end.notify:
            run_completion.mark(
                db,
                row.owner,
                run.id,
                state,
                end.outcome,
                title=item['title'],
                chat=item['session_id'],
                message_id=message_id,
                document_id=document_id,
            )
        db.commit()
        return result[:300]


async def _conclude(item, end):
    """The one end of every run, good or bad. Raises RunLost when the run is no longer ours."""
    try:
        result = await asyncio.to_thread(_save_end, item, end)
    except (HTTPException, SQLAlchemyError):
        if not end.document:
            raise
        # The result is safe in the chat; only the document is still missing. No new question to the model.
        logger.warning('Das Dokument der Automation ließ sich nicht schreiben.', exc_info=True)
        end = changed(end, document=False, seen=False)
        if end.state == run_states.NEEDS_USER:
            end = changed(end, delivery=schedule_runs.CHAT_ONLY)
        else:
            text = 'Das Ergebnis steht im Chat. Ins Dokument kommt es beim nächsten Versuch.'
            end = changed(end, state=run_states.PARTIAL, result=text, delivery=schedule_runs.PENDING)
        result = await asyncio.to_thread(_save_end, item, end)
    if end.notify:
        await run_completion.tell(item['owner'], end.state, item['id'])
    return result


async def execute(app, item):
    """Run one reserved schedule; returns the short result line. Raises RunLost when the run was taken from it."""
    await asyncio.to_thread(_begin, item)
    token, run_token = running.set(item['id']), schedule_runs.current.set(item['run_id'])
    try:
        item = {**item, 'session_id': await asyncio.to_thread(_session, item)}
        if item['kind'] == REPLY:
            end = await _check_reply(item)
        else:
            end = await _task_run(app, item, item['session_id'])
    except HTTPException as error:
        end = await asyncio.to_thread(_broken, item, f'Fehler: {error.detail}')
    finally:
        schedule_runs.current.reset(run_token)
        running.reset(token)
    return await _conclude(item, end)


def _item(row, run=None):
    """What a run works with: the plan as it is now and, once reserved, the run itself."""
    item = {**_snapshot(row), 'owner': row.owner, 'since': row.since, 'source_mark': row.source_mark or ''}
    return item if run is None else {**item, 'run_id': run.id, 'manual': run.trigger == MANUAL}


def _reserved(db, row, trigger):
    """Reserve a run of this automation. The database was locked before ``row`` was read (or made), so the run gets
    the plan as it is now and never one that was changed, paused or deleted meanwhile."""
    now = _naive(_now())
    subject = _subject(_plan(row))
    run = schedule_runs.reserve(db, row.id, row.owner, trigger=trigger, subject=subject, now=now, lease=LEASE)
    return _item(row, run)


def reserve(owner, schedule_id, trigger=MANUAL):
    """Reserve the automation's one run, for good, before anybody is told that it starts."""
    with _db() as db:
        try:
            item = _reserved(db, _owned(db, owner, schedule_id, lock=True), trigger)
        except RunBusy:
            _bad('Dieser Zeitplan läuft gerade.', 409)
        db.commit()
        return item


def claim_next(now, owner_exists=None):
    """Move one due plan on to its next time and reserve its run in the same step: a crash never repeats it, and the
    reserved run says that it was due."""
    from myai.automation_pause import paused_owners

    with _db() as db:
        # Reserved earlier, but a backup or the end of MyAI came first.
        schedule_runs.lock(db)
        waiting = schedule_runs.claim_waiting(db, _naive(now), LEASE, owner_exists)
        if waiting is not None:
            item = _item(db.get(Schedule, waiting.schedule_id), waiting)
            db.commit()
            return item
        db.rollback()
        is_due = (Schedule.active.is_(True), Schedule.next_run.is_not(None), Schedule.next_run <= _naive(now))
        found = db.query(Schedule.id, Schedule.owner, Schedule.kind).filter(*is_due).order_by(Schedule.next_run).all()
        # „Alle anhalten“: nothing of a paused person runs by itself; it stays due until „Alle fortsetzen“.
        paused = paused_owners() if found else set()
        for schedule_id, owner, kind in found:
            db.rollback()
            if owner in paused or (owner_exists is not None and not owner_exists(owner)):
                continue
            if kind == REPLY and not _mail_reading(owner):
                continue  # stays due and runs once reading is allowed again
            # Changed, paused, deleted or taken since the look above? From here on it stays as it is read.
            schedule_runs.lock(db)
            row = db.query(Schedule).filter(Schedule.id == schedule_id, *is_due).one_or_none()
            if row is None:
                continue
            try:
                upcoming = None if row.repeat == 'once' else next_run(_plan(row), now)
            except (ValueError, ZoneInfoNotFoundError):
                row.active = False
                _without_run(db, row, run_states.FAILED, 'Fehler: Die Zeitzone wird nicht mehr erkannt.')
                db.commit()
                continue
            row.next_run, row.active = _naive(upcoming), upcoming is not None
            db.flush()
            try:
                item = _reserved(db, row, DUE)
            except RunBusy:
                continue  # started by hand just now: it stays due (the step above is undone with the reservation)
            db.commit()
            return item
    return None


def _without_run(db, row, state, text):
    """A time that brought no run still says on the card what became of it."""
    now = _naive(_now())
    run = ScheduleRun(
        id=str(uuid.uuid4()),
        schedule_id=row.id,
        owner=row.owner,
        revision=schedule_runs.version(db, row.id).revision,
        trigger=DUE,
        created_at=now,
    )
    schedule_runs.end(run, state, text, now)
    db.add(run)
    row.last_run, row.last_result = now, text


SKIPPED = 'Ausgelassen: Alle Automationen waren angehalten.'
STOPPED = 'Abgebrochen: Alle Automationen wurden angehalten.'


def skip_missed(owner, now, since):
    """„Alle fortsetzen“: a run whose time fell into the pause (``since`` to ``now``) is not caught up; the plan
    waits for its next time. What was due or waiting already before the pause stays as it is."""
    with _db() as db:
        schedule_runs.lock(db)
        rows = (
            db.query(Schedule)
            .filter(
                Schedule.owner == owner,
                Schedule.active.is_(True),
                Schedule.next_run.is_not(None),
                Schedule.next_run >= _naive(since),
                Schedule.next_run <= _naive(now),
            )
            .all()
        )
        for row in rows:
            upcoming = _upcoming(_plan(row)) if row.repeat != 'once' else None
            if upcoming is None:
                # A one-time plan or follow-up whose time passed: done, with a word why nothing came.
                row.active = False
                _without_run(db, row, run_states.SKIPPED, SKIPPED)
            row.next_run = _naive(upcoming)
        db.commit()


async def stop_runs(owner):
    """„Alle anhalten“ ends this person's runs going on right now; each says so on its card."""

    def stop():
        with _db() as db:
            schedule_runs.lock(db)
            stopped = _stop_in(db, schedule_runs.in_flight(db, owner=owner), STOPPED)
            db.commit()
            return stopped

    await _ended(await asyncio.to_thread(stop))


def tidy(now):
    """Done one-time plans stay a week for a look at the result, then go."""
    with _db() as db:
        schedule_runs.lock(db)
        cutoff = _naive(now - timedelta(days=7))
        for row in db.query(Schedule).filter(Schedule.repeat == 'once', Schedule.active.is_(False)).all():
            if _done(row) and row.last_run < cutoff and not schedule_runs.in_flight(db, schedule_id=row.id):
                schedule_runs.forget(db, row.id)
                db.delete(row)
        schedule_runs.prune(db)
        db.commit()


# Run id -> the work going on for it. Who may run is decided in the database (schedule_runs), never here.
_tasks = {}


def _cancel_tasks(run_ids):
    """Ask the work of these runs to end, from any thread."""
    for task in [_tasks[run_id] for run_id in run_ids if run_id in _tasks]:
        with suppress(RuntimeError):  # its loop is closed already
            task.get_loop().call_soon_threadsafe(task.cancel)


async def _ended(run_ids):
    tasks = [_tasks[run_id] for run_id in run_ids if run_id in _tasks]
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def _give_back(run_id):
    with _db() as db:
        schedule_runs.release(db, run_id)
        db.commit()


async def _guarded(app, item):
    """One reserved run from start to end, like a chat request: a backup waits for it."""
    from myai.app.backup_gate import BackupBusy, gate
    from myai.automation_pause import paused

    limit = asyncio.timeout(RUN_SECONDS)
    trouble = None
    try:
        # „Alle anhalten“ between taking the plan and starting it: no request goes out any more. „Jetzt ausführen“
        # and „Speichern und testen“ (manual) run anyway: the person asked for them.
        if not item.get('manual') and await asyncio.to_thread(paused, item['owner']):
            _tasks.pop(item['run_id'], None)  # ends by itself, nobody has to cancel it
            await asyncio.to_thread(_stop_reserved, item['run_id'])
            return
        with gate.request():
            async with limit:
                await execute(app, item)
    except BackupBusy:
        # Nothing has begun: the run stays reserved and starts after the backup.
        await asyncio.to_thread(_give_back, item['run_id'])
    except RunLost:
        logger.info('Ein Lauf endete ohne Ergebnis: Er wurde gestoppt oder seine Automation geändert.')
    except TimeoutError:
        trouble = 'Fehler: zu lange gelaufen' if limit.expired() else 'Fehler: Zeitüberschreitung'
    except Exception:
        # The loop keeps serving the other plans; the person sees the failure.
        logger.warning('Zeitplan-Lauf fehlgeschlagen.', exc_info=True)
        trouble = 'Fehler: Der Lauf ist abgebrochen.'
    if trouble:
        await _end_broken(item, trouble)


async def _end_broken(item, text, state=run_states.FAILED):
    with suppress(RunLost):
        item = {**item, 'session_id': await asyncio.to_thread(_session, item)}
        await _conclude(item, await asyncio.to_thread(_broken, item, text, state))


def _stop_reserved(run_id):
    with _db() as db:
        schedule_runs.lock(db)
        _stop_in(db, db.query(ScheduleRun).filter_by(id=run_id).all(), STOPPED)
        db.commit()


def _start(app, item):
    # A fresh context: nothing of one run leaks into the next.
    task = asyncio.create_task(_guarded(app, item), context=Context())
    _tasks[item['run_id']] = task
    task.add_done_callback(lambda done: _tasks.pop(item['run_id'], None))
    return task


def _drop_ownerless(db, runs, owner_exists):
    """What was left of a person who is gone is neither gone on with nor written anywhere."""
    left = []
    for run in runs:
        if owner_exists is None or owner_exists(run.owner):
            left.append(run)
        else:
            db.delete(run)
    return left


def _left_behind(now, owner_exists=None):
    """Runs nobody works on any more, after a crash or the end of MyAI; what became clear is settled at once.

    Returns those that have to say so: (item, sentence, state). A run that had asked nobody yet, and a follow-up,
    which only reads, simply start again; one whose answer is there gets its missing output; the others are named
    honestly and never repeated, because nobody knows what a second run would do twice.
    """
    told = []
    with _db() as db:
        schedule_runs.lock(db)
        _drop_ownerless(db, schedule_runs.undelivered(db), owner_exists)
        for run in _drop_ownerless(db, schedule_runs.orphans(db, _naive(now)), owner_exists):
            row = db.get(Schedule, run.schedule_id)
            harmless = row.kind == REPLY or run.step == schedule_runs.CHECKING
            if run.state == run_states.RUNNING and run.step == schedule_runs.DELIVERING and not harmless:
                run.state, run.delivery = run_states.PARTIAL, schedule_runs.PENDING
            elif run.trigger == DUE and harmless and run.attempts < schedule_runs.MAX_ATTEMPTS:
                schedule_runs.release(db, run.id)
            else:
                run.state, run.holder = run_states.RUNNING, schedule_runs.PROCESS
                run.lease_until = _naive(now) + LEASE
                told.append((_item(row, run), 'Unterbrochen: MyAI wurde mittendrin beendet.', run_states.INTERRUPTED))
        db.commit()
    return told


async def recover(app, owner_exists=None):
    for item, text, state in await asyncio.to_thread(_left_behind, _now(), owner_exists):
        await _end_broken(item, text, state)
    await deliver_waiting(app)


async def deliver_waiting(app, schedule_id=None):
    """Make up outputs that are still missing, from the answer kept in the chat and without a model.

    By itself (without ``schedule_id``) not while „Alle anhalten“ holds: they wait for „Alle fortsetzen“."""
    from myai.automation_pause import paused

    def take(item):
        with _db() as db:
            taken = schedule_runs.take(db, item['run_id'], now=_naive(_now()), lease=LEASE, again=True)
            if not taken or (schedule_id is None and paused(item['owner'])):
                return False
            db.commit()
            return True

    def waiting():
        with _db() as db:
            runs = schedule_runs.undelivered(db, schedule_id)
            pairs = [(run, db.get(Schedule, run.schedule_id)) for run in runs]
            return [
                (_item(row, run) | {'session_id': run.session_id}, run.message_id, run.result, run.ended_at is None)
                for run, row in pairs
            ]

    for item, message_id, result, first in await asyncio.to_thread(waiting):
        if not await asyncio.to_thread(take, item):
            continue
        # A run cut off right after its answer has told nobody yet; a second try for the document stays quiet.
        end = await asyncio.to_thread(_judge, app, item, message_id, result if first else '')
        if not end.text:
            end = changed(end, state=run_states.PARTIAL, result='Das Ergebnis gibt es im Chat nicht mehr.', seen=False)
        with suppress(RunLost):
            await _conclude(item, changed(end, notify=end.notify and first))


async def run_scheduler(stop, app, *, owner_exists=None):
    from myai.app.backup_gate import BackupBusy, gate

    while not stop.is_set():
        try:
            with gate.request():
                await recover(app, owner_exists)
            while not stop.is_set():
                with gate.request():
                    item = await asyncio.to_thread(claim_next, _now(), owner_exists)
                if item is None:
                    break
                await _start(app, item)
            with gate.request():
                await asyncio.to_thread(tidy, _now())
                await run_completion.tell_waiting()
        except BackupBusy:
            pass
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            # „Diesen Lauf stoppen“ ended only the run waited for; the planner goes on.
        except Exception:
            # Never end the loop: the next poll tries again.
            logger.warning('Zeitpläne konnten diesmal nicht geprüft werden.', exc_info=True)
        try:
            await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
        except TimeoutError:
            continue


async def shutdown():
    # What is cut off here stays marked as running; the next start names it honestly (recover).
    tasks = tuple(_tasks.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


# Routes ----------------------------------------------------------------------


class PlanInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    title: StrictStr = Field(max_length=120)
    kind: StrictStr = TASK
    request: StrictStr = Field(default='', max_length=4000)
    sender: StrictStr | None = Field(default=None, max_length=320)
    repeat: StrictStr = 'once'
    weekdays: list[StrictStr] = Field(default_factory=list, max_length=7)
    date: StrictStr | None = None
    time: StrictStr
    timezone: StrictStr = Field(max_length=80)
    provider: StrictStr = Field(default='', max_length=40)
    persona: StrictStr = Field(default='', max_length=100)
    instruction: StrictStr = Field(default='', max_length=2000)
    research: StrictStr = HOW['research']
    skill: StrictStr = Field(default='', max_length=120)
    sources: list[StrictStr] = Field(default_factory=list, max_length=len(SOURCES))
    sites: list[StrictStr] = Field(default_factory=list, max_length=MAX_SITES)
    style: StrictStr = ''
    only_new: StrictBool = False
    notify: StrictStr = HOW['notify']
    output: StrictStr = HOW['output']
    every_hours: int = 0
    end_time: StrictStr = ''
    month_day: int = 0
    month_rule: StrictStr = ''
    # Nachfassen: the sent mail whose answer is awaited (mailbox and mail as in the mail list); empty = any mail.
    mail_account: StrictStr = Field(default='', max_length=80)
    mail_id: StrictStr = Field(default='', max_length=250)
    important: StrictStr = Field(default='', max_length=300)
    mailbox_id: StrictStr = Field(default='', max_length=80)
    # Where the results go: 'new' for a document the next run makes, the id of one of the person's, '' = unchanged.
    document: StrictStr = Field(default='', max_length=40)
    # now: „Jetzt einmal ausführen“ – run once at once, nothing stays planned.
    start: Literal['plan', 'now'] = 'plan'


def _form_plan(request, owner, body):
    values = body.model_dump()
    if body.start == 'now' and body.kind != TASK:
        _bad('Nur ein Auftrag lässt sich sofort einmal ausführen.')
    plan = definition(values, values.pop('timezone'), now=body.start == 'now')
    check_choices(owner, plan)
    if plan['output'] != 'chat':
        from myai.engine.auth_helpers import require_privilege

        require_privilege(request, 'can_use_documents', fail_closed=True)
    return plan


class StateInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    active: StrictBool
    # Paused until this day (YYYY-MM-DD); only together with active = false.
    until: StrictStr | None = Field(default=None, max_length=10)


def _owner(request):
    from myai.assistant import _owner as require_owner

    return require_owner(request)


def _id(schedule_id):
    if not re.fullmatch(r'[0-9a-f-]{36}', schedule_id or ''):
        _bad('Zeitplan nicht gefunden.', 404)
    return schedule_id


@router.get('')
def read_schedules(request: Request):
    from myai.assistant import _owner_preferences
    from myai.automation_sources import personal

    from myai.app.desktop_notice import notice_command

    owner = _owner(request)
    prefs = _owner_preferences(owner)
    allowed = _documents_allowed(getattr(request, 'app', None), owner)
    items = []
    for item in list_schedules(owner):
        plan = {**item, 'sources': ','.join(item['sources']), 'sites': '\n'.join(item['sites'])}
        model, problems = preflight(owner, plan, documents_allowed=allowed, prefs=prefs)
        problems += _document_problem(owner, item)
        shown = _shown_problems(owner, plan, problems, prefs)
        # What is over needs nothing any more.
        items.append({**item, 'model': model, 'problems': [] if item['done'] else shown})
    # notices: this computer can show a notice at all (a phone shows them by itself).
    return {'schedules': items, 'personal': personal(owner), 'notices': notice_command() is not None}


@router.get('/documents')
def read_documents(request: Request):
    """The person's documents a result may go into, newest first."""
    from myai.base.database import Document

    owner = _owner(request)
    with _db() as db:
        rows = (
            db.query(Document.id, Document.title)
            .filter(Document.owner == owner, Document.is_active.is_(True), Document.archived.is_not(True))
            .order_by(Document.updated_at.desc())
            .limit(100)
            .all()
        )
    return {'documents': [{'id': row.id, 'title': row.title or 'Ohne Titel'} for row in rows]}


@router.post('/notice-test')
def test_notice(request: Request):
    """„Mitteilung testen“: one fixed notice on this computer, so the person sees whether notices reach them.
    shown: True, False (this computer shows none) or None (unclear); quiet: their quiet hours hold right now."""
    from myai.app.desktop_notice import notify_desktop
    from myai.assistant_name import name_for

    owner = _owner(request)
    shown = notify_desktop(schedule='test', name=name_for(owner))
    with _db() as db:
        quiet = phone_notices.quiet_since(db, owner) is not None
    return {'shown': shown, 'quiet': quiet}


@router.get('/model')
def read_model(request: Request, provider: str = '', persona: str = '', research: str = ''):
    """The model an automation with these choices would use, for the form."""
    return shown_model(_owner(request), {'provider': provider, 'persona': persona, 'research': research})


def _month(owner, plan, schedule_id, prefs):
    """How often it runs in a month, what that will probably cost and what it has cost so far."""
    from myai.automation_sources import checkable
    from myai.usage_costs import by_automation, expected

    runs = month_runs(plan)
    if plan['kind'] == REPLY:
        return {'runs': runs, 'free': True, 'least': 0.0, 'most': 0.0, 'spent': None}
    try:
        one = expected(
            owner, 'research' if plan['research'] == 'deep' else 'automation', _paying_model(owner, plan, prefs)
        )
    except HTTPException:
        one = {'usd': None, 'free': False}
    most = None if one['usd'] is None else round(one['usd'] * (runs or 1), 6)
    return {
        'runs': runs,
        'free': one['free'],
        # Where nothing changed since the last time, no model is asked and the run costs nothing.
        'least': 0.0 if most is not None and checkable(plan) else most,
        'most': most,
        'spent': by_automation(owner).get(schedule_id) if schedule_id else None,
    }


def preview_run(owner, plan, *, schedule_id='', paused_until='', documents_allowed=True):
    """„Prüfen (ohne zu starten)“: what the next run would do and what it would lack. Only settings are looked at."""
    from myai.assistant import _owner_preferences
    from myai.automation_sources import personal, reads

    prefs = _owner_preferences(owner)
    model, problems = preflight(owner, plan, documents_allowed=documents_allowed, prefs=prefs)
    persona = _persona_template(prefs, plan['persona']) if plan['persona'] else None
    alone = plan['kind'] == REPLY or plan['research'] == 'deep'
    return {
        'when': describe(plan),
        'next_runs': _local(plan, _coming(plan, paused_until)),
        'model': model,
        'persona': (persona or {}).get('name') or '',
        'places': reads({**plan, 'owner': owner}, problems),
        'personal': [] if alone else personal(owner),
        'problems': _shown_problems(owner, plan, problems, prefs),
        'month': _month(owner, plan, schedule_id, prefs),
    }


class PreviewInput(PlanInput):
    # The saved automation this form changes: its pause holds for the times shown.
    id: StrictStr = Field(default='', max_length=36)


def _pause_of(owner, schedule_id):
    with _db() as db:
        row = _owned(db, owner, _id(schedule_id))
        return _plan(row), row.paused_until


@router.post('/preview-run')
def preview_form(body: PreviewInput, request: Request):
    """What the automation in the form would do, before it is saved."""
    owner = _owner(request)
    values = body.model_dump()
    plan = definition(values, values.pop('timezone'))
    paused_until = _pause_of(owner, body.id)[1] if body.id else ''
    allowed = _documents_allowed(getattr(request, 'app', None), owner)
    return preview_run(owner, plan, schedule_id=body.id, paused_until=paused_until, documents_allowed=allowed)


@router.post('/{schedule_id}/preview-run')
def preview_saved(schedule_id: str, request: Request):
    owner = _owner(request)
    plan, paused_until = _pause_of(owner, schedule_id)
    allowed = _documents_allowed(getattr(request, 'app', None), owner)
    return preview_run(owner, plan, schedule_id=schedule_id, paused_until=paused_until, documents_allowed=allowed)


class BudgetInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    # US dollars, as every amount MyAI counts; null: no cap.
    limit: StrictFloat | StrictInt | None


@router.get('/budget')
def read_budget(request: Request):
    from myai.usage_costs import cap_state

    return cap_state(_owner(request))


@router.put('/budget')
def save_budget(body: BudgetInput, request: Request):
    from myai.usage_costs import MAX_CAP, cap_state, set_cap

    owner = _owner(request)
    try:
        set_cap(owner, body.limit)
    except ValueError:
        _bad(f'Bitte einen Betrag von 0 bis {int(MAX_CAP)} Dollar angeben, zum Beispiel 5.')
    return cap_state(owner)


class QuietInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    # Both null: no quiet hours. An end before the start lies on the next day (22:00 to 07:00).
    start: StrictStr | None
    end: StrictStr | None
    timezone: StrictStr = Field(default='', max_length=80)


@router.get('/quiet-hours')
def read_quiet_hours(request: Request):
    return phone_notices.quiet_hours(_owner(request))


@router.put('/quiet-hours')
def save_quiet_hours(body: QuietInput, request: Request):
    owner = _owner(request)
    if (body.start, body.end) != (None, None):
        if not _clock(body.start) or not _clock(body.end):
            _bad('Bitte zwei Uhrzeiten wie 22:00 und 07:00 angeben.')
        if body.start == body.end:
            _bad('Beginn und Ende der Ruhezeit müssen verschieden sein.')
        try:
            resolve_user_timezone(body.timezone)
        except (ValueError, OSError, ZoneInfoNotFoundError):
            _bad('Die Zeitzone wird nicht erkannt.')
    phone_notices.set_quiet_hours(owner, body.start, body.end, body.timezone)
    return phone_notices.quiet_hours(owner)


@router.get('/{schedule_id}/runs')
def read_runs(schedule_id: str, request: Request):
    return {'runs': history(_owner(request), _id(schedule_id))}


@router.get('/sent-mails')
async def read_sent_mails(request: Request, address: str):
    """Mails sent to this address, to choose the one whose answer is awaited."""
    from myai.mail_followup import sent_to

    address = address.strip().lower()
    if not _ADDRESS.fullmatch(address):
        _bad('Bitte die vollständige Mailadresse angeben.')
    return await sent_to(_owner(request), address)


async def _awaited_mail(owner, plan, body, current=''):
    if plan['kind'] != REPLY or not body.mail_id:
        return '', None
    known = json.loads(current or 'null') or {}
    if (known.get('account'), known.get('id')) == (body.mail_account, body.mail_id):
        return current, None
    from myai.mail_followup import anchor

    return await anchor(owner, body.mail_account, body.mail_id)


@router.post('', status_code=201)
async def add_schedule(body: PlanInput, request: Request):
    owner = _owner(request)
    plan = await asyncio.to_thread(_form_plan, request, owner, body)
    if body.start == 'now':
        shown, item = await asyncio.to_thread(create_running, owner, plan)
        _start(request.app, item)
        return shown
    mail, since = await _awaited_mail(owner, plan, body)
    return (await asyncio.to_thread(create, owner, plan, mail=mail, since=since, document=body.document))[0]


@router.put('/{schedule_id}')
async def edit_schedule(schedule_id: str, body: PlanInput, request: Request):
    owner, schedule_id = _owner(request), _id(schedule_id)
    if body.start == 'now':
        _bad('Eine gespeicherte Automation startet über „Jetzt ausführen“.')
    plan = await asyncio.to_thread(_form_plan, request, owner, body)

    def current():
        with _db() as db:
            return _mail(_owned(db, owner, schedule_id))

    mail, since = await _awaited_mail(owner, plan, body, await asyncio.to_thread(current))
    return await asyncio.to_thread(edit, owner, schedule_id, plan, mail=mail, since=since, document=body.document)


@router.patch('/{schedule_id}')
def change_schedule(schedule_id: str, body: StateInput, request: Request):
    if body.active and body.until is not None:
        _bad('Ein Datum gehört nur zum Anhalten.')
    return set_active(_owner(request), _id(schedule_id), body.active, body.until)


@router.delete('/{schedule_id}')
def remove_schedule(schedule_id: str, request: Request):
    """Deleted at once, with „Rückgängig“: the protocol entry brings it back with its chat, document and times."""
    owner = _owner(request)
    snapshot = delete(owner, _id(schedule_id))
    summary = f'Automation „{snapshot["title"]}“ gelöscht'
    from myai.action_log import SCHEDULE, logged

    entry, _ = logged(owner, SCHEDULE, 'delete', summary, before=snapshot, item_id=snapshot['id'])
    return {'deleted': True, 'protocol': entry}


class FeedbackInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    verdict: StrictStr
    message_id: StrictStr = Field(default='', max_length=100)
    wish: StrictStr = Field(default='', max_length=MAX_WISH)


class InstructionInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    instruction: StrictStr = Field(max_length=2000)
    current: StrictStr = Field(max_length=2000)
    message_id: StrictStr = Field(default='', max_length=100)


@router.get('/{schedule_id}/feedback')
def read_feedback(schedule_id: str, request: Request):
    return latest_result(_owner(request), _id(schedule_id))


@router.post('/{schedule_id}/feedback')
def give_feedback(schedule_id: str, body: FeedbackInput, request: Request):
    """„Passt so“ is kept; „Bitte anders …“ only proposes, nothing changes before „Übernehmen“."""
    owner, schedule_id = _owner(request), _id(schedule_id)
    if body.verdict == 'ok':
        return rate(owner, schedule_id, body.message_id)
    if body.verdict != 'change':
        _bad('Bitte „Passt so“ oder „Bitte anders“ wählen.')
    with _db() as db:
        row = _owned(db, owner, schedule_id)
        if row.kind != TASK:
            _bad('Nur Automationen mit Auftrag haben eine Anweisung.', 409)
        current = row.instruction
    return {'current': current, 'proposal': propose_instruction(current, body.wish)}


@router.put('/{schedule_id}/instruction')
def save_instruction(schedule_id: str, body: InstructionInput, request: Request):
    return change_instruction(_owner(request), _id(schedule_id), body.instruction, body.current, body.message_id)


@router.post('/{schedule_id}/run', status_code=202)
async def run_now(schedule_id: str, request: Request):
    """Run once now; the time plan stays as it is. The answer comes once the run is reserved."""
    owner, schedule_id = _owner(request), _id(schedule_id)
    with _db() as db:
        _owned(db, owner, schedule_id)
    # An output still missing from the last run is made up first, so a document keeps its order.
    await deliver_waiting(request.app, schedule_id)
    _start(request.app, await asyncio.to_thread(reserve, owner, schedule_id))
    return {'started': True}


@router.post('/{schedule_id}/stop')
async def stop_now(schedule_id: str, request: Request):
    """„Diesen Lauf stoppen“: ends what runs right now; the automation itself stays switched on."""
    return await stop_run(_owner(request), _id(schedule_id))
