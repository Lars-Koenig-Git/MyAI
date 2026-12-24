"""The metadata of one chat message in the device sync: usage receipts, tool steps, sources."""

import json
import math
import re

from myai.conversation_context import CHECKPOINT, CHECKPOINT_VERSION, SUMMARY_CHARS
from myai.conversation_search import NAME as SEARCH_CHATS
from myai.engine import kept_steps
from myai.phone_notices import MARK as NOTICE, check as check_notice

from myai.app import device_chat_cards as cards
from myai.base.attachment_refs import normalize_ref
from myai.app.device_chat_fields import (
    RESEARCH_REPORT_FIELDS,
    WEB_RECEIPTS,
    WEB_SOURCES,
    _IMAGE_ID,
    _IMAGE_RECEIPT_FIELDS,
    _IMAGE_ROUTE,
    _LOCAL_GALLERY_URL,
    _MAX_CHAT_BYTES,
    _MAX_MESSAGES,
    _count,
    _date,
    _identity,
    _label,
    _text,
    _validate_research_report,
    _validate_web_sources,
)

_RECEIPT_FIELDS = {
    'context_usage': {
        'model',
        'provider',
        'phase',
        'target',
        'input_tokens',
        'tool_tokens',
        'input_breakdown',
        'output_reserve',
        'context_length',
        'window_source',
        'input_budget',
        'remaining_tokens',
        'context_percent',
        'estimated',
        'images_unaccounted',
        'complete',
        'over_budget',
        'blocking',
        'reason',
        'hard_budget',
        'hard_budget_source',
        'round',
    },
    'usage_metrics': {
        'response_time',
        'time_to_first_token',
        'input_tokens',
        'output_tokens',
        'tokens_per_second',
        'tps_source',
        'total_tokens',
        'request_context_tokens',
        'context_length',
        'context_percent',
        'usage_source',
        'model',
        'requested_model',
        'prefill_tps',
        'agent_prep_time',
        'agent_model_wait_time',
    },
}
_BREAKDOWN_FIELDS = {'instructions', 'conversation', 'summary', 'sources', 'tool_exchange', 'tool_schemas'}
_RECEIPT_LABELS = {
    'model',
    'requested_model',
    'provider',
    'phase',
    'window_source',
    'reason',
    'hard_budget_source',
    'tps_source',
    'usage_source',
}
_RECEIPT_FLAGS = {'estimated', 'images_unaccounted', 'complete', 'over_budget', 'blocking'}
_MESSAGE_METADATA = {'timestamp', 'model', 'edited', 'stopped', *_RECEIPT_FIELDS}


def _receipt(value, allowed):
    if not isinstance(value, dict) or not set(value) <= allowed:
        raise ValueError('unsupported chat receipt')
    clean = {}
    for key, item in value.items():
        if key in _RECEIPT_LABELS:
            clean[key] = None if item is None else _label(item)
        elif key == 'target':
            if not isinstance(item, str) or not re.fullmatch(r'[0-9a-f]{64}', item):
                raise ValueError('invalid context target hash')
            clean[key] = item
        elif key == 'input_breakdown':
            if not isinstance(item, dict) or not set(item) <= _BREAKDOWN_FIELDS:
                raise ValueError('unsupported token breakdown')
            clean[key] = {name: _count(count) for name, count in item.items()}
        elif key in _RECEIPT_FLAGS:
            if type(item) is not bool:
                raise ValueError('unsupported context flag')
            clean[key] = item
        elif (
            item is None
            or (type(item) is int and 0 <= item < 2**63)
            or (type(item) is float and math.isfinite(item) and item >= 0)
        ):
            clean[key] = item
        else:
            raise ValueError('invalid chat usage')
    return clean


_STEP_CHARS = {
    'call': kept_steps.CALL_CHARS,
    'result': kept_steps.RESULT_CHARS,
    'said': kept_steps.SAID_CHARS,
}


def _step(event, fields):
    """What a step keeps for the model (kept_steps): within its limits, and foreign or guarded text marked."""
    from myai.engine.agent_loop import GUARDED_WHEN_KEPT
    from myai.engine.prompt_security import GUARD_CLOSE, GUARD_OPEN

    for key in fields & _STEP_CHARS.keys():
        text = _text(event[key], 4 * _STEP_CHARS[key])
        if len(text) > _STEP_CHARS[key]:
            raise ValueError('chat tool step too long')
        if key in ('call', 'result') and kept_steps.without_secrets(text) != text:
            raise ValueError('chat tool step contains secret')
    if 'call' in fields:
        _call(event['call'])
    if 'call_id' in fields and not (
        isinstance(event['call_id'], str) and kept_steps.CALL_ID.fullmatch(event['call_id'])
    ):
        raise ValueError('invalid chat tool call')
    succeeded = event['exit_code'] == 0
    left_out = event['tool'] in kept_steps.PARTLY and succeeded
    body = event['result'] if 'result' in event else '' if left_out else event['output']
    # Without ``result``, ``_earlier_steps`` still clips and guards foreign tools on replay.
    needs_guard = (
        ('result' in event and event['tool'] in GUARDED_WHEN_KEPT and succeeded)
        or GUARD_OPEN in body
        or GUARD_CLOSE in body
    )
    if ('guard' in event and event['guard'] is not True) or (needs_guard and 'guard' not in event):
        raise ValueError('unguarded chat tool result')


def _call(arguments):
    """A call goes back to the model as its own: one JSON object, or the provider refuses every later question."""
    try:
        valid = isinstance(json.loads(arguments), dict)
    except (ValueError, RecursionError):
        valid = False
    if not valid:
        raise ValueError('invalid chat tool call')


def _tool_receipts(metadata):
    events = metadata.get('tool_events', [])
    if not isinstance(events, list) or len(events) > kept_steps.MAX_STEPS:
        raise ValueError('invalid chat tool receipts')
    fields = {'tool', 'command', 'output', 'exit_code', 'status'}
    tools = {'manage_memory', 'manage_documents'}
    tools.update(('manage_notes', 'manage_todos', 'manage_calendar', 'delegate_task', 'ask_user', 'update_plan'))
    tools.update(WEB_RECEIPTS)
    tools.update((SEARCH_CHATS, 'read_attachment', 'mcp_tools'))
    tools.update(cards.TOOLS)
    for event in events:
        if not isinstance(event, dict) or not isinstance(event.get('tool'), str) or event['tool'] not in tools:
            raise ValueError('unsupported chat tool receipt')
        image = set(event) & _IMAGE_RECEIPT_FIELDS
        is_search = event['tool'] == SEARCH_CHATS
        source_field = {'sources'} if is_search else set()
        card_fields = set(event) & cards.EVENT_FIELDS
        step_fields = set(event) & kept_steps.FIELDS
        if set(event) - image - source_field - card_fields - step_fields not in (fields, fields | {'desc', 'round'}):
            raise ValueError('unsupported chat tool receipt')
        status, exit_code = event['status'], event['exit_code']
        if (
            status not in ('completed', 'failed')
            or type(exit_code) is not int
            or not 0 <= exit_code <= 255
            or (status == 'completed') != (exit_code == 0)
        ):
            raise ValueError('unfinished chat tool receipt')
        if 'round' in event and (
            event['desc'] != event['tool']
            or type(event['round']) is not int
            or not 1 <= event['round'] <= kept_steps.MAX_ROUND
        ):
            raise ValueError('invalid chat tool round')
        _text(event['command'], 256 * 1024)
        _text(event['output'], 256 * 1024)
        _step(event, step_fields)
        if any(
            _LOCAL_GALLERY_URL.search(event[key]) for key in ('command', 'output', *step_fields & _STEP_CHARS.keys())
        ):
            raise ValueError('unbound gallery reference')
        if image:
            identifier = event.get('image_id')
            if (
                image != _IMAGE_RECEIPT_FIELDS
                or event['tool'] != 'delegate_task'
                or status != 'completed'
                or not isinstance(identifier, str)
                or not _IMAGE_ID.fullmatch(identifier)
                or event['image_url'] != _IMAGE_ROUTE + 'by-id/' + identifier
                or not isinstance(event['image_size'], str)
                or not re.fullmatch(r'[1-9]\d{0,5}x[1-9]\d{0,5}', event['image_size'])
            ):
                raise ValueError('invalid gallery receipt')
            _text(event['image_prompt'], 64_000)
            _label(event['image_model'])
            _label(event['image_quality'])
        if is_search:
            _validate_search_receipt(event)
        if card_fields:
            cards.check_event(event, _text)
    if sum(map(kept_steps.size, events)) > kept_steps.ANSWER_CHARS:
        raise ValueError('chat tool steps too long')
    identifiers = [event['call_id'] for event in events if 'call_id' in event]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError('duplicate chat tool call')
    if 'round_texts' in metadata:
        texts = metadata['round_texts']
        if (
            not events
            or not isinstance(texts, list)
            or not 2 <= len(texts) <= kept_steps.MAX_ROUND + 1
            or texts[0] != ''
        ):
            raise ValueError('invalid chat tool text')
        for text in texts[1:]:
            _text(text, _MAX_CHAT_BYTES)
            if _LOCAL_GALLERY_URL.search(text):
                raise ValueError('unbound gallery reference')


def _validate_search_receipt(event):
    if event['status'] == 'failed':
        if 'sources' in event:
            raise ValueError('failed conversation search has sources')
        return
    sources = event.get('sources')
    if not isinstance(sources, list) or len(sources) > 4:
        raise ValueError('invalid conversation search sources')
    for source in sources:
        if not isinstance(source, dict) or set(source) != {'session_id', 'message_id'}:
            raise ValueError('invalid conversation search source')
        _identity(source['session_id'])
        _identity(source['message_id'])


def _metadata(value, *, message_id):
    allowed = _MESSAGE_METADATA | {'context_receipt', 'attachment_refs'}
    allowed = allowed | {'context_receipt', 'attachment_refs'}
    allowed = allowed | {'memory_proposals', 'tool_events', 'round_texts'}
    allowed = allowed | {CHECKPOINT, 'context_checkpoint_used'}
    allowed = allowed | RESEARCH_REPORT_FIELDS
    allowed = allowed | {WEB_SOURCES}
    allowed = allowed | {NOTICE}
    allowed = allowed | cards.MESSAGE_FIELDS
    if not isinstance(value, dict) or not set(value) <= allowed:
        raise ValueError('unsupported message metadata')
    clean = dict(value)
    if NOTICE in clean:
        clean[NOTICE] = check_notice(clean[NOTICE])
    if RESEARCH_REPORT_FIELDS.intersection(clean):
        _validate_research_report(clean)
    if WEB_SOURCES in clean:
        _validate_web_sources(clean[WEB_SOURCES])
    cards.check_message(clean, _text)
    if CHECKPOINT in clean:
        checkpoint = clean[CHECKPOINT]
        if (
            not isinstance(checkpoint, dict)
            or set(checkpoint) != {'version', 'through_id', 'prefix_hash', 'summary'}
            or type(checkpoint['version']) is not int
            or checkpoint['version'] != CHECKPOINT_VERSION
            or checkpoint['through_id'] != message_id
            or not isinstance(checkpoint['prefix_hash'], str)
            or not re.fullmatch(r'[0-9a-f]{64}', checkpoint['prefix_hash'])
        ):
            raise ValueError('invalid chat compaction checkpoint')
        summary = _text(checkpoint['summary'], 4 * SUMMARY_CHARS)
        if not summary.strip() or len(summary) > SUMMARY_CHARS or (_LOCAL_GALLERY_URL.search(summary)):
            raise ValueError('invalid chat summary')
    if 'context_checkpoint_used' in clean:
        receipt = clean['context_checkpoint_used']
        if (
            not isinstance(receipt, dict)
            or set(receipt) != {'through_id', 'summarized_count'}
            or type(receipt['summarized_count']) is not int
            or not 1 <= receipt['summarized_count'] <= _MAX_MESSAGES
        ):
            raise ValueError('invalid chat compaction receipt')
        _identity(receipt['through_id'])
    if 'attachment_refs' in clean:
        refs = clean['attachment_refs']
        if (not isinstance(refs, list)) or (len(refs) > 10):
            raise ValueError('chat contains attachments')
        clean['attachment_refs'] = [normalize_ref(ref) for ref in refs]
        if len({ref['attachment_id'] for ref in clean['attachment_refs']}) != len(refs):
            raise ValueError('duplicate attachment reference')
    if 'context_receipt' in clean:
        receipts = clean['context_receipt']
        if not isinstance(receipts, list) or len(receipts) > (64):
            raise ValueError('unsupported chat context receipt')
        allowed_sources = ('project', 'document')
        for receipt in receipts:
            if (
                (isinstance(receipt, dict))
                and (receipt.get('type') == 'project_source')
                and (set(receipt) == {'type', 'id', 'name', 'truncated'})
                and (type(receipt['truncated']) is bool)
            ):
                _identity(receipt['id'])
                _text(receipt['name'], 255)
                continue
            if (isinstance(receipt, dict)) and (receipt.get('type') == 'attachment'):
                fields = {'type', 'id', 'name'}
                if (
                    set(receipt) not in (fields, fields | {'truncated'})
                    or type(receipt.get('truncated', False)) is not bool
                ):
                    raise ValueError('invalid attachment context receipt')
                _identity(receipt['id'])
                _text(receipt['name'], 4096)
                continue
            if (
                (isinstance(receipt, dict))
                and (set(receipt) == {'type', 'id', 'name'})
                and (receipt['type'] == 'memory')
                and (receipt['name'] == 'Erinnerung')
            ):
                _identity(receipt['id'])
                continue
            if (
                not isinstance(receipt, dict)
                or set(receipt) != {'type', 'id', 'name', 'truncated'}
                or receipt['type'] not in allowed_sources
                or type(receipt['truncated']) is not bool
            ):
                raise ValueError('unsupported chat context receipt')
            _identity(receipt['id'])
            if receipt['type'] == 'document':
                _text(receipt['name'], 4096)
            else:
                if not isinstance(receipt['name'], str) or not 0 < len(receipt['name']) <= 120:
                    raise ValueError('invalid project name')
                receipt['name'].encode('utf-8')
    _tool_receipts(clean)
    for key in ('edited', 'stopped'):
        if key in clean and type(clean[key]) is not bool:
            raise ValueError('invalid message flag')
    if 'model' in clean:
        _label(clean['model'])
    if 'timestamp' in clean:
        _date(clean['timestamp'], metadata=True)
    for key, allowed in _RECEIPT_FIELDS.items():
        if key in clean:
            clean[key] = _receipt(clean[key], allowed)
    return clean
