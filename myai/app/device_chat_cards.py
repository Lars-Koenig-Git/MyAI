"""Chats mit Karten im Geräteabgleich (N1 a).

A card under an answer keeps only filters, IDs and small fields: the to-dos it shows (``ids``), the appointments
(``rows``), where and what was searched in the mail or which mail was opened, the works of a literature search, the
plan and the run of a Literaturrecherche. Such a chat travels with its cards, checked here
strictly: known kinds and fields, bounded lengths and counts, only plain values, links only http(s). No card is ever
shown as HTML (every field is set as text), so „<Ihr Name>“ in a mail draft is just text. A card that does not pass
stays back on its device; the chat goes without it. The same step carries
the tools whose receipts hold such cards (mail, automations, literature and its plan from the chat, team work,
saved tasks; the research helper's receipt carries a literature card) and three small
fields of an answer: which personality answered, the fixed card of a self report and the mail search of a mail
question.

The shown reasoning of an answer (``thinking``), what it ``cost`` and the words of a photo search (``photo_search``)
stay on its device, as do the receipts of looking up contacts and of the photo search (``LOCAL_TOOLS``): they name
people and pictures of this device and their cards work only here. Two fields of a receipt do too, always:
„Rückgängig“ (``myai_log``) and an open question
(``confirmation``) point into this device's own action log. Like an open question, „Starten“ of a literature plan
stays on the device that made the plan: a copy that arrives from another device shows the plan without it.
"""

import copy
import json
import math
import re

CARDS = 'chat_cards'
MAIL_DRAFT = 'mail_draft'
EVENT_FIELDS = frozenset({CARDS, MAIL_DRAFT})
# A literature plan that came from another device is started only there (nothing is paid twice): its copy here
# carries ``elsewhere`` on its receipt.
ELSEWHERE = 'elsewhere'
# How many of the things a question took along another device takes.
MAX_RECEIPTS = 64
LOCAL_MESSAGE_FIELDS = ('thinking', 'cost', 'photo_search', 'charts')
LOCAL_TOOLS = frozenset({'manage_contacts', 'search_photos', 'suggest_theme', 'coding_workspace'})
LOCAL_EVENT_FIELDS = frozenset({'myai_log', 'confirmation', 'ask_user', 'partial', 'reconnect', ELSEWHERE})
MESSAGE_FIELDS = frozenset({'persona_name', 'self_report', 'mail_query'})
# The tools whose receipts carry cards (besides the research helper, ``delegate_task``).
TOOLS = frozenset(
    {
        'manage_mail',
        'manage_schedules',
        'search_literature',
        'plan_literature_review',
        'delegate_team',
        'start_work',
        'make_file',
    }
)
# The fields each kind of card may have (myai.engine.tools.notes/calendar, myai.mail_tool, myai.literature_tool,
# myai.literature_review, myai.project_action).
KINDS = {
    'todo': frozenset({'kind', 'ids'}),
    # „Tabelle öffnen“ under a table command's answer (myai.project_action._table_card).
    'table_view': frozenset({'kind', 'project', 'label', 'state'}),
    # 14c: a package command's button under its answer (myai.project_action._page_card).
    'package_view': frozenset({'kind', 'package', 'project', 'label', 'state'}),
    # Baukasten: the tile of one of the add-on's tools itself under the answer (myai.project_action._page_card).
    'package_tile': frozenset({'kind', 'package', 'project', 'tile'}),
    'calendar': frozenset({'kind', 'rows'}),
    # A finished file (myai.filemaker); its bytes travel with the chat like an attachment (device_attachment_refs).
    'file': frozenset(
        {
            'kind',
            'id',
            'name',
            'title',
            'format',
            'size',
            'version',
            'family',
            'ref',
            'preview',
            'note',
            'spec',
            'undone',
        }
    ),
    'mail': frozenset({'kind', 'accounts', 'filters', 'limit', 'open'}),
    'literature': frozenset({'kind', 'works', 'total', 'query', 'note'}),
    'literature_plan': frozenset(
        {
            'kind',
            'id',
            'state',
            'original',
            'questions',
            'question',
            'year_from',
            'year_to',
            'language',
            'minutes',
            'cost',
            'euros',
            'confirm',
            'model_tag',
            'subtopics',
            'searches',
        }
    ),
    'literature_review': frozenset(
        {
            'kind',
            'id',
            'state',
            'question',
            'year_from',
            'year_to',
            'language',
            'date',
            'subtopics',
            'filter',
            'searches',
            'counts',
            'works',
            'rated',
        }
    ),
}
_KEY = re.compile(r'[A-Za-z0-9_.:-]{1,64}\Z')
_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
MAX_DEPTH = 6
MAX_ITEMS = 256
MAX_KEYS = 64
# A mail draft may have 20 000 characters (mail_tool._draft), up to 4 bytes each.
MAX_TEXT = 4 * 20_000
MAX_CARD = 256 * 1024
MAX_NAME = 100


def _url(value):
    """A link of a card (a work's page or PDF): http(s), no credentials, no spaces; '' or None for none."""
    if value in (None, ''):
        return
    if (
        not isinstance(value, str)
        or len(value) > 4096
        or not re.match(r'https?://[^/\s@]+(?:[/?#]\S*)?\Z', value, re.I)
        or '\\' in value
    ):
        raise ValueError('invalid card link')


def small(value, text, *, depth=0, key=None):
    """Plain values only (text, numbers, yes/no, lists, objects), bounded; ``text`` checks each string."""
    if depth > MAX_DEPTH:
        raise ValueError('card nested too deep')
    if value is None or type(value) is bool:
        return
    if type(value) is int:
        if abs(value) > 2**53:
            raise ValueError('card number out of range')
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError('card number out of range')
        return
    if isinstance(value, str):
        text(value, MAX_TEXT)
        if _CONTROL.search(value):
            raise ValueError('control character in card')
        if key is not None and key.lower().endswith('url'):
            _url(value)
        return
    if isinstance(value, list):
        if len(value) > MAX_ITEMS:
            raise ValueError('card list too long')
        for item in value:
            small(item, text, depth=depth + 1)
        return
    if isinstance(value, dict):
        if len(value) > MAX_KEYS:
            raise ValueError('card has too many fields')
        for name, item in value.items():
            if not isinstance(name, str) or not _KEY.fullmatch(name):
                raise ValueError('invalid card field')
            small(item, text, depth=depth + 1, key=name)
        return
    raise ValueError('unsupported card value')


def _bounded(value):
    if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')) > MAX_CARD:
        raise ValueError('card too large')


def check_card(card, text):
    if not isinstance(card, dict) or card.get('kind') not in KINDS or not set(card) <= KINDS[card['kind']]:
        raise ValueError('unsupported chat card')
    small(card, text)
    _bounded(card)


def check_event(event, text):
    """The card fields of one tool receipt."""
    if CARDS in event:
        check_card(event[CARDS], text)
    if MAIL_DRAFT in event:
        draft = event[MAIL_DRAFT]
        if event['tool'] != 'manage_mail' or not isinstance(draft, dict):
            raise ValueError('invalid mail draft')
        small(draft, text)
        _bounded(draft)


def check_message(metadata, text):
    """The answer fields of protocol 36, in place."""
    if 'persona_name' in metadata:
        name = metadata['persona_name']
        if not isinstance(name, str) or not 0 < len(name) <= MAX_NAME:
            raise ValueError('invalid personality name')
        small(name, text)
    for key in ('self_report', 'mail_query'):
        if key in metadata:
            if not isinstance(metadata[key], dict):
                raise ValueError('invalid answer field')
            small(metadata[key], text)
            _bounded(metadata[key])


def drop_invalid(metadata, text):
    """What does not pass the check stays back on its device, the rest of the answer goes: a card, a draft, a field."""
    events = metadata.get('tool_events')
    for event in events if isinstance(events, list) else ():
        if not isinstance(event, dict):
            continue
        for key in EVENT_FIELDS & event.keys():
            try:
                check_event({'tool': event.get('tool'), key: event[key]}, text)
            except (ValueError, RecursionError):
                del event[key]
    for key in MESSAGE_FIELDS & metadata.keys():
        try:
            check_message({key: metadata[key]}, text)
        except (ValueError, RecursionError):
            del metadata[key]


def _receipts(receipt):
    """What a question took along, for the other device: without the person's own working styles and too many memories.

    Everything else stays, also what the other device does not take (an appointment, a working style with a stranger's
    words): such a chat stays here, since without the mark the other device would take it for the person's own words.
    Memories with a stranger's words stand before the others (assistant_model_context.stored_receipt).
    """
    kept = [
        item
        for item in receipt
        if not (isinstance(item, dict) and item.get('type') == 'skill' and item.get('own') is True)
    ]
    memories = [item for item in kept if isinstance(item, dict) and item.get('type') == 'memory']
    room = max(MAX_RECEIPTS - (len(kept) - len(memories)), 0)
    left_out = {id(item) for item in memories[room:]}
    return [item for item in kept if id(item) not in left_out]


def strip_local(metadata):
    """What stays on this device: LOCAL_MESSAGE_FIELDS, the receipts of LOCAL_TOOLS, the action-log links of the others."""
    for key in LOCAL_MESSAGE_FIELDS:
        metadata.pop(key, None)
    receipt = metadata.get('context_receipt')
    if isinstance(receipt, list):
        metadata['context_receipt'] = _receipts(receipt)
    events = metadata.get('tool_events')
    if isinstance(events, list):
        kept = [
            {key: value for key, value in event.items() if key not in LOCAL_EVENT_FIELDS}
            if isinstance(event, dict)
            else event
            for event in events
            if not isinstance(event, dict) or event.get('tool') not in LOCAL_TOOLS
        ]
        if kept or not events:
            metadata['tool_events'] = kept
        else:
            # None of its receipts travels: the answer goes as plain text.
            metadata.pop('tool_events')
            metadata.pop('round_texts', None)


def _ready_plan(event):
    card = event.get(CARDS) if isinstance(event, dict) else None
    return (
        card
        if isinstance(card, dict) and card.get('kind') == 'literature_plan' and card.get('state') == 'ready'
        else None
    )


def _same(card):
    return json.dumps(card, sort_keys=True, ensure_ascii=False, default=str)


def arrived(metadata, own=None):
    """A message from the peer: a ready literature plan in it is started on the device that made it. Only a plan this
    device holds itself without the mark (``own``: its stored metadata), card for card the same, stays startable
    here; a plan that arrives later or changed in any field keeps or gets the mark."""
    events = metadata.get('tool_events')
    if not isinstance(events, list):
        return metadata
    mine = own.get('tool_events') if isinstance(own, dict) else None
    # The whole card, not its id: the same plan with another question, cost or without the question over 1 € is
    # not this device's plan.
    ours = {
        _same(card)
        for event in (mine if isinstance(mine, list) else ())
        if (card := _ready_plan(event)) is not None and event.get(ELSEWHERE) is not True
    }
    marked = []
    for event in events:
        card = _ready_plan(event)
        if card is not None and _same(card) not in ours and event.get(ELSEWHERE) is not True:
            event = {**event, ELSEWHERE: True}
        marked.append(event)
    return {**metadata, 'tool_events': marked}


def keep_own(incoming, own, text):
    """What a message stores that arrives from the peer: ``incoming`` as the peer sent it, ``own`` the metadata this
    device holds for it (None when it is new here).

    A message the other device moved (into a stored version and back) or wrote again keeps what that device cannot
    carry: „Rückgängig“ and open questions. The receipts count as unchanged when
    they arrive as this device would have sent them."""
    if own is None:
        return arrived(incoming)
    seen = copy.deepcopy(own)
    strip_local(seen)
    drop_invalid(seen, text)
    # What the peer never got: an answer field it cannot carry, or one that did not pass.
    kept = dict(incoming)
    kept.update((key, own[key]) for key in LOCAL_MESSAGE_FIELDS if key in own)
    kept.update((key, own[key]) for key in MESSAGE_FIELDS if key in own and key not in seen and key not in kept)
    if own.get('context_receipt') != seen.get('context_receipt') == incoming.get('context_receipt'):
        kept['context_receipt'] = own['context_receipt']
    if 'tool_events' in own and all(seen.get(key) == incoming.get(key) for key in ('tool_events', 'round_texts')):
        kept['tool_events'] = own['tool_events']
        if 'round_texts' in own:
            kept['round_texts'] = own['round_texts']
    elif isinstance(own.get('tool_events'), list) and isinstance(kept.get('tool_events'), list):
        from myai.engine import kept_steps

        by_id = {
            item['call_id']: item
            for item in own['tool_events']
            if isinstance(item, dict) and isinstance(item.get('call_id'), str)
        }
        if by_id:
            restored = []
            for event in kept['tool_events']:
                if not isinstance(event, dict):
                    restored.append(event)
                    continue
                local = by_id.get(event.get('call_id'))
                if (
                    local
                    and local.get('tool') == event.get('tool')
                    and local.get('exit_code') == event.get('exit_code')
                    and isinstance(local.get('result'), str)
                ):
                    inc = event.get('result')
                    is_trimmed = inc is None or (
                        isinstance(inc, str) and kept_steps.CLIP_HINT in inc and len(local['result']) > len(inc)
                    )
                    if is_trimmed:
                        event = {**event, 'result': local['result']}
                        if local.get('guard') is True:
                            event['guard'] = True
                restored.append(event)
            kept['tool_events'] = restored
    return arrived(kept, own)
