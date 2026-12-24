"""What the person decided on the cards of a chat, for the model's next answer.

The chat keeps what the model said at the time („bitte klicke noch auf die Karte“); the click itself is only in the
protocol (myai.action_log). So the next message brings along what became of the cards, read afresh from there.
Nothing is stored, and the text of a memory stays out as it does elsewhere in the history.
"""

import re

MOST_CARDS = 20  # the newest cards of a chat that are looked up
MOST_LINES = 8
_LABEL = 'Was die Person auf den Karten dieses Chats entschieden hat'
_ID = re.compile(r"[A-Za-z0-9_.:@-]{1,100}\Z")
_DONE = {'executed', 'approved', 'sent', 'done', 'allowed', 'allowed_once'}
_UNDONE = {'undone'}
_REFUSED = {'refused', 'declined', 'cancelled'}


def _cards(history):
    """(id, what it was about, is it a question) of the cards in the chat, newest first."""
    for message in reversed(history):
        metadata = message.get('metadata')
        events = metadata.get('tool_events') if isinstance(metadata, dict) else None
        for event in reversed(events) if isinstance(events, list) and message.get('role') == 'assistant' else ():
            if not isinstance(event, dict):
                continue
            asked, done = event.get('confirmation'), event.get('myai_log')
            if isinstance(asked, dict):
                yield asked.get('id'), asked.get('action') or asked.get('summary'), True
            if isinstance(done, dict):
                yield done.get('id'), None, False
            cards = event.get('chat_cards')
            for row in cards.get('rows') or () if isinstance(cards, dict) else ():
                # An appointment for a connected calendar waits with a preview.
                if isinstance(row, dict) and isinstance(row.get('review'), dict):
                    yield row['review'].get('id'), None, True


def _became(entry, states):
    status = entry['state']
    if status == 'pending':
        return 'wartet noch auf ihren Klick'
    if status in _UNDONE:
        return 'von ihr rückgängig gemacht'
    if status in _REFUSED:
        return 'von ihr abgelehnt, nichts geändert'
    if status == 'lapsed':
        return 'nicht entschieden und verfallen, nichts geändert'
    if status.endswith('failed'):
        return 'erlaubt, hat aber nicht geklappt'
    if status not in _DONE:
        return 'Ausgang unklar'
    results = [result for result in entry.get('results') or () if isinstance(result, dict)]
    later = [states.get(result.get('id')) for result in results]
    if later and all(item and item['state'] in _UNDONE for item in later):
        return 'von ihr erlaubt und erledigt, danach von ihr rückgängig gemacht'
    items = [str(result['item']) for result in results if isinstance(result.get('item'), str)]
    items = [item for item in items if _ID.match(item)][:5]
    return 'von ihr erlaubt und erledigt' + (f' (id {", ".join(items)})' if items else '')


def lines(owner, history):
    """Short facts, oldest first; [] when the person decided nothing."""
    from myai.action_log import MEMORY, states as protocol

    found, seen = [], set()
    for ident, about, question in _cards(history):
        if isinstance(ident, str) and _ID.match(ident) and ident not in seen:
            seen.add(ident)
            found.append((ident, about, question))
        if len(found) == MOST_CARDS:
            break
    entries = protocol(owner, seen)
    results = {
        result.get('id')
        for entry in entries.values()
        for result in entry.get('results') or ()
        if isinstance(result, dict) and isinstance(result.get('id'), str)
    }
    states = {**protocol(owner, results - entries.keys()), **entries}
    texts = []
    for ident, about, question in found:
        entry = entries.get(ident)
        # A change that ran at once is news only once it was taken back. After a week the protocol no longer knows what
        # came of it, so nothing is said.
        if entry is None or entry['state'].startswith('expired') or not question and entry['state'] not in _UNDONE:
            continue
        if entry['area'] == MEMORY:
            about = about if question else 'Eine Erinnerung'
        else:
            about = about or entry['summary']
        texts.append(
            (f'- {" ".join(str(about or "").split())[:200].rstrip("?")}: {_became(entry, states)}.', entry['state'])
        )
    texts = texts[:MOST_LINES]
    if all(state == 'pending' for _, state in texts):
        return []
    return [text for text, _ in reversed(texts)]


def message(owner, history):
    """The facts as a message before the person's new one, or None."""
    from myai.engine.prompt_security import untrusted_context_message

    found = lines(owner, history)
    if not found:
        return None
    text = 'Stand jetzt; was du vorher über offene Karten gesagt hast, gilt nicht mehr.\n' + '\n'.join(found)
    # The model may have taken a title over from a page, a mail or a file.
    return untrusted_context_message(_LABEL, text)
