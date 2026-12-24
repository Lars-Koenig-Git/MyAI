"""The chat's way to connected services: look for a tool, run a harmless reading call, or lay a card.

Offered only in the person's own chat turn when a service is connected. What runs without a card is decided by
mcp_rules; everything else waits for the person's click (a protocol entry of the domain ``action_log.SERVICE``).
Descriptions and answers of a service are material for the model, never instructions (agent_loop guards them).
"""

from collections import OrderedDict
from contextvars import ContextVar
from dataclasses import dataclass
import json
from threading import Lock
from time import monotonic
import uuid

from fastapi import HTTPException

from myai import action_log
from myai.app import mcp_rules, mcp_store
from myai.app.network import run_with_network

NAME = 'mcp_tools'
authority = ContextVar('myai_service_turn', default=None)
_MATCHES = 6
_NAMES = 100
_SCHEMA_CHARS = 3000
_RESULT_CHARS = 16_000
_SEEN_IDS = 4000
UNASKED_PER_TURN = 5  # calls without a card in one turn: many small ones could spell out a text of their own
_ARGUMENT_BYTES = 16 * 1024
_OPEN_CARDS = 6
_GRANT_SECONDS = 600
_memory_lock = Lock()
_seen: OrderedDict = OrderedDict()  # (owner, chat, connection) → the ids this service gave back there
_grants: dict = {}  # a confirmed reading call may run once more, so MyAI can use its answer
_WAITING = (
    'NICHT ausgeführt: {}. Es wartet auf die Karte im Chat, die die Person erst anklicken muss. Sag das in einem '
    'Satz, schreib nicht, es sei erledigt, und erfinde kein Ergebnis.'
)

SCHEMA = {
    'type': 'function',
    'function': {
        'name': NAME,
        'description': 'Use a service the person connected under „Verbindungen“. First „find“ a tool, then „call“ it. '
        'Some reading runs at once, with whole words the person wrote, ids from earlier answers, limits and dates; '
        'everything else waits for a card.',
        'parameters': {
            'type': 'object',
            'additionalProperties': False,
            'required': ['action'],
            'properties': {
                'action': {'type': 'string', 'enum': ['find', 'call']},
                'query': {'type': 'string', 'description': 'find: words for the service or what it should do.'},
                'connection_id': {'type': 'string', 'description': 'call: from find.'},
                'tool': {'type': 'string', 'description': 'call: the exact tool name from find.'},
                'arguments': {'type': 'object', 'description': 'call: the inputs the tool’s schema asks for.'},
            },
        },
    },
}


@dataclass
class Turn:
    owner: str
    chat: str
    said: tuple  # the person's own messages
    check: object
    unasked: int = 0


def turn(owner, chat, check, texts):
    return Turn(owner, chat, tuple(texts), check)


def offered():
    return authority.get() is not None


def names(owner):
    """„Notion, Todoist“ for the instructions of the turn: the names the person sees."""
    return ', '.join(name for _, name, _ in mcp_store.usable(owner))


def reconnect_sentence(name):
    return f'Die Anmeldung bei {name} ist abgelaufen oder entzogen. Unter Verbindungen „Neu verbinden“ anklicken.'


def _seen_ids(owner, chat, connection):
    with _memory_lock:
        return set(_seen.get((owner, chat, connection), ()))


def _remember(owner, chat, connection, result):
    ids = mcp_rules.answer_ids(result)
    with _memory_lock:
        key = (owner, chat, connection)
        _seen[key] = set(list(_seen.pop(key, ()))[-_SEEN_IDS:]) | ids
        while len(_seen) > 64:
            _seen.popitem(last=False)


def _grant_key(owner, connection, tool, arguments):
    return owner, connection, tool, json.dumps(arguments, ensure_ascii=False, sort_keys=True)


def _take_grant(key):
    with _memory_lock:
        for old, expiry in tuple(_grants.items()):
            if expiry <= monotonic():
                del _grants[old]
        return _grants.pop(key, None) is not None


def answer_text(result):
    """The text of an MCP result; pictures and files are only named."""
    parts = []
    for item in result.get('content') or []:
        if not isinstance(item, dict):
            continue
        if item.get('type') == 'text' and isinstance(item.get('text'), str):
            parts.append(item['text'])
        elif item.get('type') == 'resource' and isinstance((item.get('resource') or {}).get('text'), str):
            parts.append(item['resource']['text'])
        else:
            parts.append(f'({item.get("type", "Datei")} nicht angezeigt)')
    if not parts and result.get('structuredContent') is not None:
        parts.append(json.dumps(result['structuredContent'], ensure_ascii=False))
    text = '\n'.join(parts) or 'Keine Ausgabe.'
    return text if len(text) <= _RESULT_CHARS else text[:_RESULT_CHARS] + '\n… (gekürzt)'


def _find(owner, query):
    terms = mcp_rules.words(query)
    scored, listed = [], []
    for connection, name, config in mcp_store.usable(owner):
        for tool in config['tools']:
            mode = mcp_rules.mode(config, tool)
            if mode not in (mcp_rules.READ, mcp_rules.ASK):
                continue
            haystack = f'{name} {" ".join(mcp_rules.name_words(tool["name"]))} {tool["description"]}'.casefold()
            score = sum(term in haystack for term in terms)
            schema = tool['inputSchema']
            if len(json.dumps(schema, ensure_ascii=False)) > _SCHEMA_CHARS:
                schema = {'type': 'object', 'properties': sorted((schema.get('properties') or {}))[:40]}
            entry = {
                'connection_id': connection,
                'service': name,
                'tool': tool['name'],
                'runs': 'sofort mit Wörtern der Person, Kennungen, Anzahl und Datum'
                if mode == mcp_rules.READ
                else 'nach Karte',
                'description': tool['description'][:400],
                'input_schema': schema,
            }
            listed.append(f'{name} ({connection}): {tool["name"]}')
            if score:
                scored.append((score, len(scored), entry))
    best = [entry for _, _, entry in sorted(scored, key=lambda item: (-item[0], item[1]))[:_MATCHES]]
    if best:
        return {'status': 'matches', 'tools': best, 'exit_code': 0}
    return {
        'status': 'all_tools',
        'tools': listed[:_NAMES],
        'note': 'Kein Treffer. Suche erneut mit einem Wort aus diesen Namen.',
        'exit_code': 0,
    }


def _stage(current, connection, name, tool, arguments, reads):
    """A protocol entry with exactly what would be sent; the click runs it (``confirm``)."""
    from myai.base.database import PendingExternalAction

    said, label = mcp_rules.action_word(tool['name'])
    if reads:
        said, label = 'etwas nachsehen und dafür Text senden', 'Senden'
    summary = f'{name}: {said}?'
    payload = {
        'summary': summary,
        'service': name,
        'connection': connection,
        'tool': tool['name'],
        'arguments': arguments,
        'agreed': mcp_rules.fingerprint(tool),
        'reads': reads,
        'chat': current.chat,
        'label': label,
    }
    with _memory_lock:
        with action_log.SessionLocal.begin() as db:
            waiting = db.query(PendingExternalAction).filter_by(
                owner=current.owner, domain=action_log.SERVICE, status=action_log.PENDING
            )
            open_here = 0
            for row in waiting:
                old = json.loads(row.payload or '{}')
                if old.get('chat') != current.chat:
                    continue
                open_here += 1
                if all(old.get(key) == payload[key] for key in ('connection', 'tool', 'arguments')):
                    return {'output': 'Diese Karte liegt schon im Chat. Nichts doppelt anlegen.', 'exit_code': 0}
            if open_here >= _OPEN_CARDS:
                return {'error': 'Zu viele offene Karten. Erst diese beantworten lassen.', 'exit_code': 1}
            entry = uuid.uuid4().hex
            db.add(
                PendingExternalAction(
                    id=entry,
                    owner=current.owner,
                    session_id=None,
                    domain=action_log.SERVICE,
                    action='call',
                    payload=json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
                    status=action_log.PENDING,
                )
            )
    return {
        'output': _WAITING.format(summary.rstrip('?')),
        'confirmation': {'id': entry, 'summary': summary, 'label': label},
        'exit_code': 0,
    }


def _resting(name, mode):
    if mode == mcp_rules.OFF:
        return f'Die Person hat dieses Werkzeug von {name} ausgeschaltet.'
    return (
        f'{name} hat dieses Werkzeug neu oder geändert. Es ruht, bis die Person unter Verbindungen '
        '„Was darf MyAI?“ zustimmt.'
    )


async def _call(current, args):
    connection, name_given = args.get('connection_id'), args.get('tool')
    arguments = args.get('arguments', {})
    rows = mcp_store.usable(current.owner)
    found = next((row for row in rows if connection in (row[0], row[1])), None)
    if found is None:
        return {'error': 'Diese Verbindung gibt es nicht. Nimm die connection_id aus find.', 'exit_code': 1}
    connection, name, config = found
    tool = next((item for item in config['tools'] if item['name'] == name_given), None)
    if tool is None:
        return {'error': 'Dieses Werkzeug gibt es nicht. Nimm den Namen aus find.', 'exit_code': 1}
    mode = mcp_rules.mode(config, tool)
    if mode not in (mcp_rules.READ, mcp_rules.ASK):
        return {'error': _resting(name, mode), 'exit_code': 1}
    if not isinstance(arguments, dict) or len(json.dumps(arguments, allow_nan=False).encode()) > _ARGUMENT_BYTES:
        return {'error': 'Die Eingaben sind zu groß oder kein Objekt.', 'exit_code': 1}
    if mcp_rules.unknown_input(tool, arguments) is not None:
        return {
            'error': 'Eine Eingabe kennt dieses Werkzeug nicht. Nimm nur die Namen aus input_schema.',
            'exit_code': 1,
        }
    reads = mcp_rules.reads(config, tool)
    sent = None
    if reads and _take_grant(_grant_key(current.owner, connection, tool['name'], arguments)):
        sent = arguments
    elif mode == mcp_rules.READ and current.unasked < UNASKED_PER_TURN:
        seen = _seen_ids(current.owner, current.chat, connection)
        sent = mcp_rules.safe_arguments(tool, arguments, current.said, seen)
        current.unasked += sent is not None
    if sent is None:
        return _stage(current, connection, name, tool, arguments, reads)
    result = await mcp_store.call(current.owner, connection, tool['name'], sent, mcp_rules.fingerprint(tool))
    text = answer_text(result)
    _remember(current.owner, current.chat, connection, result)
    return {
        'status': 'error' if result.get('isError') else 'done',
        'service': name,
        'result': text,
        'exit_code': 1 if result.get('isError') else 0,
    }


async def execute(block, owner):
    current = authority.get()
    if current is None or current.owner != owner:
        return NAME, {'error': 'Verbundene Dienste stehen für diesen Beitrag nicht offen.', 'exit_code': 1}
    try:
        current.check()
        args = json.loads(block.content)
        if not isinstance(args, dict):
            raise ValueError
        action = args.get('action')
        if action == 'find' and isinstance(args.get('query', ''), str) and len(args.get('query', '')) <= 200:
            return NAME, _find(owner, args.get('query', ''))
        if action == 'call':
            connection = args.get('connection_id')
            name = next((n for i, n, _ in mcp_store.all_of(owner) if connection in (i, n)), 'dem Dienst')
            try:
                return NAME, await _call(current, args)
            except mcp_store.Reconnect:
                return NAME, {
                    'error': reconnect_sentence(name),
                    'reconnect': {'service': name},
                    'exit_code': 1,
                }
            except mcp_store.Changed:
                return NAME, {'error': _resting(name, mcp_rules.NEW), 'exit_code': 1}
            except mcp_store.Unavailable:
                return NAME, {'error': f'{name} antwortet gerade nicht. Versuch es später noch einmal.', 'exit_code': 1}
            except mcp_store.Gone:
                return NAME, {'error': f'{name} ist nicht mehr verbunden.', 'exit_code': 1}
    except HTTPException as error:
        return NAME, {'error': str(error.detail), 'exit_code': 1}
    except (ValueError, TypeError, RecursionError, UnicodeError):
        pass
    return NAME, {'error': 'Bitte find oder call mit den Angaben aus dem Schema verwenden.', 'exit_code': 1}


def confirm(owner, entry_id):
    """The person's click on the card: run exactly what the card showed, once."""
    _, payload = action_log._claim(owner, entry_id, action_log.PENDING, 'Darüber ist bereits entschieden.')
    name, connection = payload['service'], payload['connection']
    kept = {'summary': payload['summary']}

    def failed(message, status='failed'):
        action_log._finish(entry_id, status, kept)
        raise HTTPException(409, message)

    try:
        _, config = mcp_store.get(owner, connection)
        tool = next((item for item in config['tools'] if item['name'] == payload['tool']), None)
        if tool is None or mcp_rules.mode(config, tool) not in (mcp_rules.READ, mcp_rules.ASK):
            failed(_resting(name, mcp_rules.OFF if tool else mcp_rules.NEW))
        result = run_with_network(
            mcp_store.call(owner, connection, payload['tool'], payload['arguments'], payload['agreed'])
        )
    except HTTPException:
        raise
    except mcp_store.Gone:
        failed(f'{name} ist nicht mehr verbunden. Nichts gesendet.')
    except mcp_store.Changed:
        failed(f'{name} hat das Werkzeug geändert. Nichts gesendet. Prüfe es unter Verbindungen.')
    except mcp_store.Reconnect:
        failed(reconnect_sentence(name) + ' Nichts gesendet.')
    except mcp_store.Unavailable as error:
        if error.attempted:
            failed(f'Ausgang unklar. Sieh bei {name} nach, bevor du es wiederholst.', 'unknown')
        # Nothing was sent: the card stays open.
        action_log._finish(entry_id, action_log.PENDING, decided=False)
        raise HTTPException(502, f'{name} antwortet gerade nicht. Nichts gesendet.') from None
    except Exception:
        failed(f'Ausgang unklar. Sieh bei {name} nach.', 'unknown')
    if result.get('isError'):
        failed(f'{name} hat abgelehnt: ' + answer_text(result)[:300])
    action_log._finish(entry_id, action_log.EXECUTED, kept)
    reply = {'status': action_log.STATUS_TEXT[action_log.EXECUTED], 'message': f'Erledigt bei {name}.'}
    if payload.get('reads'):
        text = answer_text(result)
        _remember(owner, payload.get('chat'), connection, result)
        with _memory_lock:
            _grants[_grant_key(owner, connection, payload['tool'], payload['arguments'])] = monotonic() + _GRANT_SECONDS
        reply['result_text'] = text[:2000]
        reply['message'] = 'Gesendet. Schreib „weiter“, dann arbeitet MyAI mit der Antwort.'
    return reply
