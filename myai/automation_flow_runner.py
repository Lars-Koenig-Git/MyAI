"""Automations in steps (Phase 8C): one real run of a flow from ``myai.automation_flow``.

The plan, filters, branches, templates and feed reading stay in ``automation_flow``; here they meet the places MyAI
reads and writes. Everything outside is reached through ``FlowAdapters``, plain callables, so a test hands in made-up
mailboxes and feeds while ``default_adapters`` wires MyAI's own read helpers.

A run reads only what a step names and only with the person's right for that place; without it, or over the spending
cap, the run stops with ``NEEDS_USER`` and says why. Every step has the flow's time limit, every place gives at most
``max_items`` entries. A step that fails leaves out the steps that need it; the run then ends ``PARTIAL`` when an output
was still written, else ``FAILED``, never ``SUCCEEDED``. When the feeds bring nothing new, summaries and outputs that
only live on them are left out (``NO_NEW``); a branch that looks at the feed may still say so. Text read from mails, documents, calendars and feeds goes to
the model only as untrusted data, and nothing a run shows or writes keeps a password or key.
"""

import asyncio
import contextvars
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import functools
import hashlib
import json
import threading
import time
from typing import Callable
import uuid

from myai import run_states
from myai.automation_flow import (
    FLOW_VERSION,
    LIMITS,
    MAX_FEED_BYTES,
    MAX_RENDERED,
    FeedError,
    FlowError,
    condition_holds,
    may_continue_chain,
    new_entries,
    parse_feed,
    plan_flow,
    references,
    render_template,
    validate_flow,
)
from myai.engine.kept_steps import without_secrets
from myai.engine.prompt_security import UNTRUSTED_CONTEXT_POLICY, untrusted_context_message

SUMMARY_CHARS = 2000  # one summary from the model
SOURCE_CHARS = 20_000  # foreign text handed to the model for one summary
SHOWN_ITEMS = 10  # entries kept in the trace of one step
SUMMARY_TOKENS = 1024
CANCEL_SECONDS = 0.2  # how often a running model request looks whether its step was given up
TITLE_CHARS = 120
SUMMARIZE_DEFAULT = 'Fasse die folgenden Einträge kurz und sachlich auf Deutsch zusammen.'
_PLACE_LABELS = {'mail': 'Mails', 'documents': 'Dokumente', 'calendar': 'Termine', 'feed': 'Feed'}
_TARGET_LABELS = {'chat': 'Chat', 'document': 'Dokument', 'notice': 'Hinweis'}
NO_NEW = 'Nichts Neues'
_STOPPED = 'Der Schritt wurde abgebrochen.'
GONE = 'Diesen Ablauf oder sein Konto gibt es nicht mehr.'
_FEED_KINDS = {
    '',
    'application/rss+xml',
    'application/atom+xml',
    'application/rdf+xml',
    'application/xml',
    'text/xml',
    'text/plain',
}
_CANCELLABLE = {'summarize', 'emit'}  # adapters that cost or write: they get the ``cancel`` event
_MAIL_FOLDERS = {
    '': 'all',
    'all': 'all',
    'alle': 'all',
    'inbox': 'inbox',
    'posteingang': 'inbox',
    'sentitems': 'sentitems',
    'gesendet': 'sentitems',
    'drafts': 'drafts',
    'entwürfe': 'drafts',
}


@dataclass(frozen=True)
class FlowAdapters:
    """What a run may do outside, each a plain callable; a missing one makes its steps fail with a reason.

    ``check_right(place)`` gives ``''`` when the run may go on, else the sentence for the person. ``claim_budget()``
    gives ``(sentence, token)``: ``('', token)`` sets the cost of one summary aside, a sentence stops the run;
    ``release_budget(token)`` gives it back when the summary has really ended, whatever happened; after a timeout that
    is later than the step, and in the summary's own thread. ``fetch_feed(url)`` gives the feed's bytes;
    ``read_mail(query, folder, limit)``, ``read_documents(query, limit)`` and ``read_calendar(limit)`` give lists of
    dicts. ``summarize(messages, max_chars, cancel)`` gets the instruction and the foreign text as separate messages,
    the latter framed as untrusted; ``emit(target, title, text, cancel)`` writes. ``cancel`` is a
    ``threading.Event`` set when the step ran out of time: a slow adapter looks at it and stops without costing or
    writing more."""

    check_right: Callable[[str], str] | None = None
    fetch_feed: Callable[[str], bytes] | None = None
    read_mail: Callable[[str, str | None, int], list] | None = None
    read_documents: Callable[[str, int], list] | None = None
    read_calendar: Callable[[int], list] | None = None
    claim_budget: Callable[[], tuple] | None = None
    release_budget: Callable[[object], None] | None = None
    summarize: Callable[[list, int, threading.Event], str] | None = None
    emit: Callable[[str, str, str, threading.Event], object] | None = None


class _TooSlow(Exception):
    pass


class _NeedsUser(Exception):
    """Only the person can let the run go on: a right or the spending cap."""


class _Missing(Exception):
    """No adapter for this: the step cannot run here."""


def _clean(node):
    """A copy with every text scrubbed of passwords and keys."""
    if isinstance(node, dict):
        return {key: _clean(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_clean(value) for value in node]
    return without_secrets(node) if isinstance(node, str) else node


def _listed(items):
    return {'items': items, 'count': len(items)}


def _shown(output):
    if isinstance(output.get('items'), list) and len(output['items']) > SHOWN_ITEMS:
        output = {**output, 'items': output['items'][:SHOWN_ITEMS]}
    return _clean(output)


def _rows(value, most):
    """At most ``most`` dict rows from what an adapter gave; anything else is left out."""
    if not isinstance(value, (list, tuple)):
        raise ValueError('Die Quelle lieferte keine Liste von Einträgen.')
    return [dict(row) for row in value if isinstance(row, dict)][:most]


def _item_text(item):
    if isinstance(item, dict) and isinstance(item.get('text'), str):
        return item['text']
    if isinstance(item, str):
        return item
    return json.dumps(item, ensure_ascii=False, default=str)


def _message(exc):
    """What a failed step tells the person: MyAI's own messages as they are, anything else in plain words."""
    if isinstance(exc, (FeedError, FlowError, PermissionError, ValueError)) and str(exc):
        return str(exc)
    return 'Dieser Schritt ist fehlgeschlagen.'


class _Run:
    def __init__(self, owner, flow, plan, adapters, trigger_input, seen_keys, dry_run, clock):
        self.owner = owner
        self.flow = flow
        self.plan = plan
        self.adapters = adapters
        self.seen_keys = frozenset(seen_keys or ())
        self.dry_run = dry_run
        self.clock = clock
        self.by_id = {step['id']: step for step in flow['steps']}
        self.most = flow['limits']['max_items']
        self.seconds = flow['limits']['step_timeout_seconds']
        self.outputs = {}
        self.fresh = set()  # steps whose entries come only from feeds, which give each entry once
        self.idle = set()  # those of them that have nothing new
        self.quiet = False  # something was left out because of that
        self.context = {'trigger': dict(trigger_input or {}), 'steps': self.outputs}
        self.deadline = 0.0

    # ------------------------------------------------------------ Calls outside, within the step's time

    def call(self, name, *args, ended=None):
        """Run one adapter in its own thread within the step's time. ``summarize`` and ``emit`` also get a ``cancel``
        event, set when the time is up, so a late worker neither goes on costing nor writes.

        ``ended()`` is called once when the adapter has really ended, also long after the step gave up on it, or at once
        when it never started."""
        try:
            worker, cancel, box, remaining = self._start(name, args, ended)
        except BaseException:
            if ended is not None:
                ended()
            raise
        worker.join(remaining)
        if worker.is_alive():
            cancel.set()
            raise _TooSlow
        if 'error' in box:
            raise box['error']
        if self.clock() > self.deadline:
            cancel.set()
            raise _TooSlow  # an answer after the limit is not used
        return box['value']

    def _start(self, name, args, ended):
        fn = getattr(self.adapters, name)
        if fn is None:
            raise _Missing(name)
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            raise _TooSlow
        cancel = threading.Event()
        if name in _CANCELLABLE:
            args += (cancel,)
        box = {}
        context = contextvars.copy_context()

        def work():
            try:
                if not cancel.is_set():
                    box['value'] = context.run(fn, *args)
            except BaseException as exc:  # noqa: BLE001 - handed to the step, which says what failed
                box['error'] = exc
            finally:
                if ended is not None:
                    ended()

        worker = threading.Thread(target=work, name='myai-flow-step', daemon=True)
        worker.start()
        return worker, cancel, box, remaining

    def right(self, place):
        reason = self.call('check_right', place)
        if reason:
            raise _NeedsUser(str(reason))

    # ------------------------------------------------------------ Steps

    def source(self, step):
        place = step['place']
        most = min(step['limit'], self.most)
        query = render_template(step.get('query', ''), self.context)
        self.right(place)
        new_keys = []
        if place == 'feed':
            data = self.call('fetch_feed', step['url'])
            if not isinstance(data, (bytes, bytearray, str)):
                raise ValueError('Der Feed lieferte keinen lesbaren Inhalt.')
            entries = new_entries(parse_feed(data, base_url=step['url'])['entries'], self.seen_keys)[:most]
            new_keys = [entry['entry_key'] for entry in entries]
            items = entries
        elif place == 'mail':
            items = _rows(self.call('read_mail', query, step.get('folder'), most), most)
        elif place == 'documents':
            items = _rows(self.call('read_documents', query, most), most)
        else:
            items = _rows(self.call('read_calendar', most), most)
        label = _PLACE_LABELS[place]
        note = f'{len(items)} neue Einträge gelesen ({label}).' if place == 'feed' else f'{len(items)} {label} gelesen.'
        return _listed(items), note, new_keys

    def filter(self, step):
        items = self.outputs[step['input']].get('items', [])
        kept = [item for item in items if condition_holds(step['match'], item, self.context)]
        return _listed(kept), f'{len(kept)} von {len(items)} passen.', []

    def branch(self, step):
        decision = condition_holds(step['if'], None, self.context)
        return {'decision': decision}, 'Weiter mit „Dann“.' if decision else 'Weiter mit „Sonst“.', []

    def transform(self, step):
        items = self.outputs[step['input']].get('items', [])
        action = step['action']
        if action == 'format':
            texts = [render_template(step['template'], {**self.context, 'item': item}) for item in items]
            output = {**_listed([{'text': text} for text in texts]), 'text': '\n'.join(texts)[:MAX_RENDERED]}
            return output, f'Vorlage für {len(texts)} Einträge ausgefüllt.', []
        if action == 'extract':
            rows = [
                {field: item.get(field) if isinstance(item, dict) else None for field in step['fields']}
                for item in items
            ]
            return _listed(rows), f'Felder aus {len(rows)} Einträgen herausgezogen.', []
        return self.summarize(step, items), f'{len(items)} Einträge zusammengefasst.', []

    def summarize(self, step, items):
        messages = self._summary_messages(step, items)
        reason, token = self._claim_budget()
        if reason:
            raise _NeedsUser(reason)
        # A summary that ran out of time may still cost: its share stays set aside until its thread has ended.
        release = functools.partial(self.adapters.release_budget, token)
        text = self.call('summarize', messages, SUMMARY_CHARS, ended=release)
        if not isinstance(text, str):
            raise ValueError('Die Zusammenfassung kam leer zurück.')
        return {'text': without_secrets(text)[:SUMMARY_CHARS]}

    def _claim_budget(self):
        """Set the cost of one summary aside, so runs starting together cannot all slip under the cap. Called straight,
        not in a worker: a claim that came back late would never be given back."""
        claim = self.adapters.claim_budget
        if claim is None or self.adapters.release_budget is None:
            raise _Missing('claim_budget')
        reason, token = claim()
        return str(reason or ''), token

    def _summary_messages(self, step, items):
        instruction, values = self._instruction(step.get('instruction') or SUMMARIZE_DEFAULT)
        parts = [_item_text(item) for item in items] + values
        source = without_secrets('\n\n'.join(parts))[:SOURCE_CHARS]
        return [
            {'role': 'user', 'content': instruction, 'metadata': {'trusted': True, 'source': 'automation'}},
            untrusted_context_message(f'Einträge aus „{step["input"]}“', source),
        ]

    def _instruction(self, template):
        """The person's instruction stays trusted; what its references bring in is data and goes with the rest."""
        values = []
        for path in dict.fromkeys(references(template)):
            value = render_template('{{' + path + '}}', self.context)
            values.append(f'[Wert {len(values) + 1}] {value}')
            template = template.replace('{{' + path + '}}', f'[Wert {len(values)}]')
            template = template.replace('{{ ' + path + ' }}', f'[Wert {len(values)}]')
        return without_secrets(template), values

    def output(self, step):
        target = step['target']
        title = without_secrets(render_template(step.get('title', ''), self.context))
        text = without_secrets(render_template(step['text'], self.context))
        output = {'target': target, 'title': title, 'text': text, 'written': False}
        if self.dry_run:
            return output, f'Testlauf: nichts geschrieben ({_TARGET_LABELS[target]}).', []
        if target == 'document':
            self.right('documents')  # a document is written only for an account that may use documents
        self.call('emit', target, title, text)
        output['written'] = True
        return output, f'Geschrieben: {_TARGET_LABELS[target]}.', []

    # ------------------------------------------------------------ Nothing new

    def note_news(self, step, output):
        """Remember whether the step's entries come from feeds alone, and whether any are left."""
        own = step['id']
        if step['kind'] == 'source':
            fresh = step['place'] == 'feed'
        elif step['kind'] == 'filter' or step.get('action') in ('format', 'extract'):
            fresh = step['input'] in self.fresh
        else:
            return
        if fresh:
            self.fresh.add(own)
            if not output['items']:
                self.idle.add(own)

    def nothing_new(self, step):
        """Whether a summary or an output has nothing to work on because its feeds brought nothing new. An output in a
        branch that looked at the feed was chosen on purpose („sonst: heute nichts“) and is written."""
        own, summary = step['id'], step.get('action') == 'summarize'
        if not self.idle or not (summary or step['kind'] == 'output'):
            return False
        branch = own
        while not summary and branch in self.plan.gate:
            branch = self.plan.gate[branch][0]
            if self.plan.needs[branch] & self.idle:
                return False
        needs = self.plan.needs[own]
        data = {need for need in needs if self.by_id[need]['kind'] in ('source', 'filter', 'transform')}
        if data:
            return data <= self.idle
        if needs or own in self.plan.gate:
            return False
        return {step_id for step_id, other in self.by_id.items() if other['kind'] == 'source'} <= self.idle

    # ------------------------------------------------------------ The run

    def run(self):
        trace, skipped, stop = [], set(), None
        new_keys = []
        for step_id in self.plan.order:
            step = self.by_id[step_id]
            entry = {
                'id': step_id,
                'kind': step['kind'],
                'state': run_states.SKIPPED,
                'duration_ms': 0,
                'summary': '',
                'output_count': 0,
                'new_keys': [],
                'outputs': None,
                'error': None,
            }
            reason = stop or self.plan.skip_reason(step_id, self.outputs, skipped)
            if reason:
                skipped.add(step_id)
                trace.append({**entry, 'summary': without_secrets(reason)})
                continue
            if self.nothing_new(step):
                self.quiet = True
                if step['kind'] == 'output':
                    skipped.add(step_id)
                else:  # an empty summary, without asking the model: a step with other places too still runs
                    self.outputs[step_id] = {'text': ''}
                    self.idle.add(step_id)
                trace.append({**entry, 'summary': f'{NO_NEW}.'})
                continue
            started = self.clock()
            self.deadline = started + self.seconds
            try:
                output, note, keys = getattr(self, step['kind'])(step)
            except _NeedsUser as need:
                text = without_secrets(str(need))
                entry.update(state=run_states.NEEDS_USER, summary=text, error=text)
                stop = 'Der Lauf wartet auf dich; dieser Schritt lief nicht.'
                skipped.add(step_id)
            except _Missing:
                text = 'Das kann MyAI hier noch nicht.'
                entry.update(state=run_states.FAILED, summary=text, error=text)
                skipped.add(step_id)
            except _TooSlow:
                text = f'Der Schritt brauchte länger als {self.seconds} Sekunden.'
                if step['kind'] == 'output' and not self.dry_run:
                    # It may have been written all the same: nobody knows.
                    text += ' Ob etwas geschrieben wurde, ist unklar.'
                    entry.update(state=run_states.OUTCOME_UNCLEAR, summary=text, error=text)
                else:
                    entry.update(state=run_states.FAILED, summary=text, error=text)
                skipped.add(step_id)
            except Exception as exc:  # noqa: BLE001 - one failed step never ends the whole run unseen
                text = without_secrets(_message(exc))
                entry.update(state=run_states.FAILED, summary=text, error=text)
                skipped.add(step_id)
            else:
                self.outputs[step_id] = output
                self.note_news(step, output)
                count = output.get('count', 1 if output.get('text') else 0) if isinstance(output, dict) else 0
                entry.update(
                    state=run_states.SUCCEEDED,
                    summary=without_secrets(note),
                    output_count=count,
                    new_keys=keys,
                    outputs=_shown(output),
                )
                new_keys.extend(keys)
            entry['duration_ms'] = max(0, round((self.clock() - started) * 1000))
            trace.append(entry)
        return _result(trace, new_keys, self.quiet)


def _result(trace, new_keys, quiet=False):
    states = [entry['state'] for entry in trace]
    written = any(entry['kind'] == 'output' and entry['state'] == run_states.SUCCEEDED for entry in trace)
    problems = [entry for entry in trace if entry['state'] not in (run_states.SUCCEEDED, run_states.SKIPPED)]
    if run_states.NEEDS_USER in states:
        state = run_states.NEEDS_USER
    elif run_states.OUTCOME_UNCLEAR in states:
        state = run_states.OUTCOME_UNCLEAR
    elif run_states.FAILED in states:
        state = run_states.PARTIAL if written else run_states.FAILED
    else:
        state = run_states.SUCCEEDED
    if problems:
        reason = problems[0]['error']
    elif written:
        reason = ''
    else:
        reason = NO_NEW if quiet else 'Nichts auszugeben.'
    return {
        'state': state,
        'outcome': run_states.RESULT if written else run_states.NOTHING,
        'reason': reason,
        'steps': trace,
        # The caller keeps these as seen only after a run that did not fail, so nothing new gets lost.
        'new_keys': new_keys,
    }


def _refused(reason):
    return {'state': run_states.FAILED, 'outcome': run_states.NOTHING, 'reason': reason, 'steps': [], 'new_keys': []}


def run_flow(
    owner,
    flow,
    *,
    adapters,
    trigger_input=None,
    seen_keys=(),
    chain_depth=0,
    now=None,
    dry_run=False,
):
    """Run ``flow`` once for ``owner`` and give what happened.

    ``trigger_input`` is what the trigger brought (``{{trigger.…}}``), ``seen_keys`` the feed entries already handled,
    ``chain_depth`` how many automations started one another before this one, ``now`` a clock in seconds (default
    ``time.monotonic``). ``dry_run`` reads for real but writes nothing.

    Returns ``{'state', 'outcome', 'reason', 'steps', 'new_keys'}``: ``state`` from ``myai.run_states``, ``steps`` one
    entry per step in run order with ``id``, ``kind``, ``state``, ``duration_ms``, ``summary``, ``output_count``,
    ``new_keys``, ``outputs`` and ``error``."""
    try:
        checked = validate_flow(flow)
        plan = plan_flow(checked)
    except FlowError as error:
        return _refused(str(error))
    if not may_continue_chain(chain_depth, checked['limits']):
        return _refused('Zu viele Automationen haben nacheinander gestartet; diese läuft deshalb nicht.')
    run = _Run(owner, checked, plan, adapters, trigger_input, seen_keys, dry_run, now or time.monotonic)
    return run.run()


def look_for_news(owner, trigger, *, adapters, seen_keys, since, seconds):
    """What a ``feed`` or ``mail`` trigger brings right now: ``(result, trigger_input, keys)``.

    The look is a small flow of its own that writes nothing, so rights, limits and time limits are those of a source
    step. ``trigger_input`` holds the newest entry's fields, ``items`` (the first ``SHOWN_ITEMS``) and ``count``; it is
    ``None`` when nothing is new or the look failed, and ``result`` then says which. ``keys`` name everything found; a
    mail counts from ``since`` on, in the inbox unless the trigger names a folder."""
    from myai.mail_search import date_received

    kind, most, mail_keys = trigger['kind'], LIMITS['max_items'][1], []
    source = {'id': 'neues', 'kind': 'source', 'place': kind, 'limit': most}
    if kind == 'feed':
        source['url'] = trigger['url']
    else:
        source['folder'] = trigger.get('folder') or 'inbox'
        read, rule, seen = adapters.read_mail, trigger.get('filter'), set(seen_keys)

        def read_new_mail(query, folder, limit):
            fresh = []
            for mail in read(query, folder, limit):
                received, key = date_received(mail.get('date')), _mail_key(mail)
                if received is None or received < since or key in seen:
                    continue
                if rule is None or condition_holds(rule, mail):
                    fresh.append(mail)
                    mail_keys.append(key)
            return fresh

        adapters = replace(adapters, read_mail=read_new_mail)
    flow = {
        'version': FLOW_VERSION,
        'trigger': {'kind': 'manual'},
        'steps': [
            source,
            {'id': 'zahl', 'kind': 'output', 'target': 'chat', 'text': '{{steps.neues.output.count}}'},
        ],
        'limits': {'max_items': most, 'step_timeout_seconds': seconds},
    }
    result = run_flow(owner, flow, adapters=adapters, seen_keys=seen_keys, dry_run=True)
    looked = result['steps'][0]
    if looked['state'] != run_states.SUCCEEDED:
        return result, None, []
    if not looked['output_count']:
        nothing = {'state': run_states.SUCCEEDED, 'outcome': run_states.NOTHING, 'reason': NO_NEW}
        return {**nothing, 'steps': [], 'new_keys': []}, None, []
    found = looked['outputs']
    return result, {**found['items'][0], **found}, mail_keys or looked['new_keys']


def _mail_key(mail):
    basis = '\x00'.join(str(mail.get(field) or '') for field in ('id', 'date', 'sender', 'subject'))
    return 'mail:' + hashlib.sha256(basis.encode('utf-8', 'replace')).hexdigest()[:32]


# ---------------------------------------------------------------- MyAI's own helpers


def _feed_reader(response, url, authorize):
    """The raw bytes of a feed answer, unpacked within ``MAX_FEED_BYTES``; ``web_access`` checked every hop."""
    from myai.web_pages import MAX_SECONDS, _Unpacker

    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError('Der Feed lieferte keine lesbare Antwort.')
    kind = response.headers.get('content-type', '').split(';')[0].strip().lower()
    if kind not in _FEED_KINDS:
        raise ValueError('Diese Adresse liefert keinen Feed.')
    unpack = _Unpacker(response.headers.get('content-encoding', '').strip().lower())
    body = bytearray()
    deadline = time.monotonic() + MAX_SECONDS
    for chunk in response.iter_raw():
        authorize()
        if time.monotonic() > deadline:
            raise ValueError('Der Feed antwortet zu langsam.')
        body += unpack(chunk, MAX_FEED_BYTES - len(body) + 1)
        if len(body) > MAX_FEED_BYTES:
            raise FeedError('Der Feed ist zu groß (höchstens 2 MB).')
    return bytes(body)


def _mail_row(row, folder):
    sender = str(row.get('from') or '')
    return {
        'id': str(row.get('id') or ''),
        'sender': sender,
        'subject': str(row.get('subject') or ''),
        'body': str(row.get('preview') or ''),
        'date': str(row.get('received') or row.get('date') or ''),
        'unread': row.get('unread') is True,
        'has_attachment': row.get('has_attachments') is True,
        'folder': folder,
    }


def configured_model(owner):
    """The person's chat model with its connection, as their other automations use it; ValueError when none is ready.

    Contains the key: only for the request itself, never for a trace."""
    from fastapi import HTTPException

    from myai import phone_model
    from myai.assistant import _PROVIDER_SPECS, _owner_preferences, _request_model
    from myai.schedules import _model

    try:
        choice = _model(owner, {}, _owner_preferences(owner))
        record = _request_model(owner, choice)
        if choice['provider'] == phone_model.PROVIDER:
            raise phone_model.unsupported('Zusammenfassen')
    except HTTPException as error:
        raise ValueError(str(error.detail)) from None
    if (
        not record
        or not record['model']
        or (_PROVIDER_SPECS[choice['provider']]['requires_api_key'] and not record['key'])
    ):
        raise ValueError('Bitte zuerst ein Chatmodell einrichten.')
    return record


def add_chat(db, owner, name):
    """A new, empty chat for what a flow says, in the caller's transaction; returns its id."""
    from myai.base.database import Session

    session_id = str(uuid.uuid4())
    db.add(Session(id=session_id, owner=owner, name=name, endpoint_url='', model='', headers={}))
    db.flush()
    return session_id


def _go_on(cancel):
    if cancel.is_set():
        raise ValueError(_STOPPED)


def _one_line(text):
    """A title: one printable line without passwords and keys."""
    text = ' '.join(''.join(char if char.isprintable() else ' ' for char in without_secrets(text)).split())
    return text[:TITLE_CHARS]


async def _asked(record, messages, cancel):
    """The model's answer; the request ends as soon as ``cancel`` is set, so it does not go on costing."""
    from myai.literature_terms import ask_model

    # One try: only one summary was set aside under the cap.
    asking = asyncio.create_task(ask_model(record, messages, max_tokens=SUMMARY_TOKENS, timeout=600, tries=1))
    while not (await asyncio.wait({asking}, timeout=CANCEL_SECONDS))[0]:
        if cancel.is_set():
            asking.cancel()
            await asyncio.gather(asking, return_exceptions=True)
            raise ValueError(_STOPPED)
    return asking.result()


def default_adapters(owner, *, documents_allowed=False, model=None, name='', chat=None, still_there=None):
    """MyAI's own helpers for a run of ``owner``: the web under the person's site lists, the connected mailboxes,
    documents and calendar, each behind the person's rights, the spending cap, the model and the places to write.

    ``documents_allowed`` is the account's right to use documents (``can_use_documents``): a bool or a callable asked
    at every step, so a right taken away later stops the run; unsure or missing means no. ``model`` is the record of
    the model the summaries ask (with its key), by default ``configured_model``, looked up once for these adapters: the
    model whose probable cost is set aside under the cap is the one asked. Make new adapters for every run. The cost
    counts for the automation in ``myai.schedules.running``.

    ``name`` is the flow's name, for chats, documents and notices without a title. ``chat()`` gives the id of the chat
    the flow writes into and asks ``still_there`` itself before it makes one; without it every output gets a new chat. A notice is a line in that chat that also speaks up
    on the desktop and the phone: notices themselves show fixed words, never what was found. Nothing here sends a mail.

    ``still_there(db)`` says whether the account and its flow still exist; it is asked before every output and, with the
    session that writes, once more right before the commit. Anything but a clear yes writes nothing.
    """
    name = _one_line(name) or 'Ablauf'

    @functools.cache
    def chosen_model():
        return model or configured_model(owner)

    def check_there(db=None):
        if still_there is not None and still_there(db) is not True:
            raise PermissionError(GONE)

    def may_use_documents():
        try:
            return (documents_allowed() if callable(documents_allowed) else documents_allowed) is True
        except Exception:  # noqa: BLE001 - unknown means no
            return False

    def check_right(place):
        from myai import persona_rights
        from myai.assistant_context import WEB_DISABLED, web_enabled_for
        from myai.automation_sources import missing_right

        if place == 'feed':
            if not web_enabled_for(owner):
                return WEB_DISABLED
            return '' if persona_rights.allows('web') else persona_rights.sentence('web')
        return missing_right({'owner': owner, 'sources': place, 'research': 'off'}, may_use_documents())

    def fetch_feed(url):
        from myai import persona_rights
        from myai.assistant_context import WEB_DISABLED, web_enabled_for
        from myai.web_access import _download, encrypted
        from myai.web_sites import check_page

        def allowed():
            if not web_enabled_for(owner) or not persona_rights.allows('web'):
                raise PermissionError(WEB_DISABLED)

        return _download(
            encrypted(url),
            authorize=allowed,
            pages=lambda current, addresses=(): check_page(current, owner, (), addresses),
            reader=_feed_reader,
        )

    def read_mail(query, folder, limit):
        from myai.mail_accounts import mail_reading_allowed, message_page
        from myai.mail_followup import mailboxes
        from myai.mail_search import Filters

        place = _MAIL_FOLDERS.get((folder or '').strip().casefold())
        if place is None:
            raise ValueError('Diesen Mailordner kann eine Automation noch nicht lesen.')
        rows = []
        for account_id, _name in mailboxes(owner):
            if not mail_reading_allowed(owner):
                raise PermissionError('MyAI darf deine Mails gerade nicht lesen.')
            found, _ = asyncio.run(message_page(owner, account_id, Filters(query=query, folder=place), limit))
            rows += [_mail_row(row, place) for row in found if isinstance(row, dict)]
        rows.sort(key=lambda row: row['date'], reverse=True)
        return rows[:limit]

    def read_documents(query, limit):
        import myai.base.database as database
        from myai.base.database import Document

        with database.SessionLocal() as db:
            found = db.query(Document).filter(Document.owner == owner, Document.is_active.is_(True))
            if query.strip():
                words = f'%{query.strip()}%'
                found = found.filter(Document.title.ilike(words) | Document.current_content.ilike(words))
            rows = found.order_by(Document.updated_at.desc()).limit(limit).all()
            return [{'id': row.id, 'title': row.title, 'text': (row.current_content or '')[:4000]} for row in rows]

    def read_calendar(limit):
        import myai.base.database as database
        from myai.base.database import CalendarCal, CalendarEvent

        start = datetime.now(timezone.utc).replace(tzinfo=None)
        with database.SessionLocal() as db:
            rows = (
                db.query(CalendarEvent)
                .join(CalendarCal, CalendarCal.id == CalendarEvent.calendar_id)
                .filter(CalendarCal.owner == owner, CalendarEvent.dtend >= start)
                .order_by(CalendarEvent.dtstart)
                .limit(limit)
                .all()
            )
            return [
                {
                    'id': row.uid,
                    'title': row.summary,
                    'start': row.dtstart.isoformat(),
                    'end': row.dtend.isoformat(),
                    'all_day': bool(row.all_day),
                    'location': row.location or '',
                    'text': (row.description or '')[:2000],
                }
                for row in rows
            ]

    def claim_budget():
        from myai.usage_costs import claim

        return claim(owner, 'automation', chosen_model())

    def release_budget(token):
        from myai.usage_costs import release

        if token is not None:
            release(owner, token)

    def summarize(messages, max_chars, cancel):
        from myai.assistant_context import approved_model
        from myai.literature_terms import ModelFailure
        from myai.usage_costs import payer

        record = chosen_model()
        rules = f'{UNTRUSTED_CONTEXT_POLICY}\nAntworte nur mit dem fertigen Text, höchstens {max_chars} Zeichen.'
        approved = approved_model.set((record['base_url'], record['model']))
        paying = payer.set(owner)
        try:
            _go_on(cancel)
            text = asyncio.run(_asked(record, [{'role': 'system', 'content': rules}, *messages], cancel))
        except ModelFailure as error:
            raise ValueError(str(error)) from None
        finally:
            payer.reset(paying)
            approved_model.reset(approved)
        _go_on(cancel)
        return without_secrets(text)[:max_chars]

    def write_document(title, text, cancel):
        import myai.base.database as database
        from myai.api.document_helpers import add_document

        title = title or name
        with database.SessionLocal() as db:
            add_document(
                db, owner=owner, title=title, content=f'# {title}\n\n{text}\n', language='markdown', source='ai'
            )
            db.flush()
            check_there(db)
            _go_on(cancel)
            db.commit()

    def write_chat(title, text, cancel, notice):
        import myai.base.database as database
        from myai import run_completion
        from myai.chat_versions import writing
        from myai.schedules import _line

        if chat is not None:
            session_id = chat()
        else:
            with database.SessionLocal.begin() as db:
                check_there(db)
                session_id = add_chat(db, owner, name)
        # While the person replaces a version in this chat, the line waits for that turn to end.
        with writing(session_id), database.SessionLocal() as db:
            message_id = _line(db, owner, session_id, f'**{title}**\n\n{text}' if title else text)
            if message_id is None:
                raise ValueError('Der Chat dieses Ablaufs wurde gerade gelöscht.')
            if notice:
                ended = (run_states.SUCCEEDED, run_states.RESULT)
                place = {'title': name, 'chat': session_id, 'message_id': message_id}
                run_completion.mark(db, owner, message_id, *ended, **place)
            check_there(db)
            _go_on(cancel)
            db.commit()
        if notice and not cancel.is_set():
            asyncio.run(run_completion.tell(owner, run_states.SUCCEEDED))

    def emit(target, title, text, cancel):
        from myai.schedules import NOTHING_NEW

        _go_on(cancel)
        check_there()
        title, text = _one_line(title), without_secrets(text).strip() or NOTHING_NEW
        if target == 'document':
            if reason := check_right('documents'):
                raise PermissionError(reason)
            write_document(title, text, cancel)
        elif target in ('chat', 'notice'):
            write_chat(title, text, cancel, target == 'notice')
        else:
            raise ValueError('Dieses Ziel kennt MyAI nicht.')

    return FlowAdapters(
        check_right=check_right,
        fetch_feed=fetch_feed,
        read_mail=read_mail,
        read_documents=read_documents,
        read_calendar=read_calendar,
        claim_budget=claim_budget,
        release_budget=release_budget,
        summarize=summarize,
        emit=emit,
    )
