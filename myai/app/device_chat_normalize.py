"""Check a chat record in the device sync format and bring it into its one canonical form."""

from myai.conversation_context import CHECKPOINT, _checkpoint

from myai.app.device_memory_proposals import normalize_proposals
from myai.app.device_attachment_refs import attachment_refs
from myai.app.device_chat_fields import (
    DELETED,
    PRIVATE_CHAT_NAMES,
    RESEARCH_REPORT_FIELDS,
    TRASHED,
    TooLarge,
    VERSIONS,
    WEB_SOURCES,
    _CHAT_FIELDS,
    _LOCAL_GALLERY_URL,
    _MAX_CHAT_BYTES,
    _MAX_DELETED,
    _MAX_MESSAGES,
    _MAX_VERSIONS,
    _MESSAGE_FIELDS,
    _VERSION_FIELDS,
    _count,
    _date,
    _identity,
    _label,
    _text,
    _wire_size,
)
from myai.app.device_chat_metadata import _metadata


def normalize(record):
    from myai.base.session_manager import _parse_msg_content

    if not isinstance(record, dict) or set(record) != {'id', 'kind', 'values'} or record['kind'] != 'chat':
        raise ValueError('invalid chat record')
    identifier = record['id']
    _identity(identifier)
    values = record['values']
    if not isinstance(values, dict) or set(values) - {VERSIONS, DELETED, TRASHED} != _CHAT_FIELDS:
        raise ValueError('invalid chat fields')
    values = dict(values)
    trashed = values.pop(TRASHED, None)
    if trashed is not None and (trashed is not True):
        raise ValueError('invalid chat trash mark')
    # Protocol 31: the field exists only while something was deleted in the chat.
    deleted = values.pop(DELETED, None)
    if deleted is not None:
        if (not isinstance(deleted, list)) or (not 0 < len(deleted) <= _MAX_DELETED):
            raise ValueError('invalid chat deletions')
        for item in deleted:
            _identity(item)
        if deleted != sorted(set(deleted)):
            raise ValueError('invalid chat deletions')
    # Protocol 29: the field exists only while the chat has other versions.
    stored_versions = values.pop(VERSIONS, None)
    if stored_versions is not None and (
        (not isinstance(stored_versions, list))
        or (not stored_versions)
        or (any(not isinstance(item, dict) or set(item) != _VERSION_FIELDS for item in stored_versions))
        or (any(not isinstance(item['messages'], list) or not item['messages'] for item in stored_versions))
    ):
        raise ValueError('invalid chat versions')
    if stored_versions is not None and len(stored_versions) > _MAX_VERSIONS:
        raise TooLarge('chat exceeds sync limit')
    _text(values['name'], 4096)
    if values['name'].strip() in PRIVATE_CHAT_NAMES:
        raise ValueError('private chat')
    _label(values['model'])
    if values['mode'] not in (None, 'chat') and (values['mode'] != 'research'):
        raise ValueError('unsupported chat mode')
    if values['folder'] not in (None, ''):
        _identity(values['folder'])
    if any(type(values[key]) is not bool for key in ('archived', 'is_important')):
        raise ValueError('invalid chat flags')
    for key in ('created_at', 'last_message_at'):
        values[key] = _date(values[key])
    if values['created_at'] is None:
        raise ValueError('missing chat creation date')
    for key in ('total_input_tokens', 'total_output_tokens'):
        _count(values[key])
    messages = values['messages']
    if not isinstance(messages, list):
        raise ValueError('invalid chat message count')
    if len(messages) + sum(len(item['messages']) for item in stored_versions or ()) > _MAX_MESSAGES:
        raise TooLarge('chat exceeds sync limit')
    seen = set()

    def clean_message(message):
        if not isinstance(message, dict) or set(message) != _MESSAGE_FIELDS:
            raise ValueError('invalid message fields')
        _identity(message['id'])
        if message['id'] in seen or message['role'] not in ('user', 'assistant'):
            raise ValueError('duplicate or unsupported message')
        seen.add(message['id'])
        content = _text(message['content'], _MAX_CHAT_BYTES)
        if _LOCAL_GALLERY_URL.search(content):
            raise ValueError('unbound gallery reference')
        try:
            parsed = _parse_msg_content(content)
        except RecursionError as error:
            raise ValueError('invalid nested chat message') from error
        if not isinstance(parsed, str):
            raise ValueError('multimodal chat message')
        metadata = _metadata(message['metadata'], message_id=message['id'])
        if WEB_SOURCES in metadata and message['role'] != 'assistant':
            raise ValueError('web sources require an assistant message')
        return {**message, 'metadata': metadata, 'timestamp': _date(message['timestamp'])}

    def in_order(items):
        # The foreground chat uses timestamp followed by message ID, including ties.
        return sorted(items, key=lambda item: (item['timestamp'] or '', item['id']))

    clean = [clean_message(message) for message in messages]
    versions = []
    version_ids = set()
    for item in stored_versions or ():
        _identity(item['id'])
        if item['parent'] is not None:
            _identity(item['parent'])
        if item['id'] in version_ids or type(item['position']) is not int or not 1 <= item['position'] <= _MAX_VERSIONS:
            raise ValueError('invalid chat version')
        version_ids.add(item['id'])
        versions.append({**item, 'messages': in_order(clean_message(message) for message in item['messages'])})
    places = set()
    for item in versions:
        # A version follows the start of the chat or a message of this chat that it does not hold itself,
        # and each place after a message is taken once.
        place = (item['parent'], item['position'])
        if (
            place in places
            or (item['parent'] is not None and item['parent'] not in seen)
            or any(message['id'] == item['parent'] for message in item['messages'])
        ):
            raise ValueError('invalid chat version place')
        places.add(place)
    versions.sort(key=lambda item: (item['parent'] or '', item['position'], item['id']))
    everything = clean + [message for item in versions for message in item['messages']]
    if deleted and not seen.isdisjoint(deleted):
        raise ValueError('deleted message in chat')
    if any(
        RESEARCH_REPORT_FIELDS.intersection(message['metadata'])
        and (message['role'] != 'assistant' or not message['content'].strip())
        for message in everything
    ):
        raise ValueError('missing assistant research report')
    for message in everything:
        metadata = message['metadata']
        refs = metadata.get('attachment_refs', [])
        receipts = [r for r in metadata.get('context_receipt', []) if r['type'] == 'attachment']
        if (refs or receipts) and message['role'] != 'user':
            raise ValueError('attachments require user message')
        if [(r['attachment_id'], r['name']) for r in refs] != [(r['id'], r['name']) for r in receipts]:
            raise ValueError('attachment receipt mismatch')
    values['messages'] = in_order(clean)
    if values['mode'] == 'research' and (
        not values['messages'] or values['messages'][-1]['metadata'].get('research') is not True
    ):
        raise ValueError('unfinished research conversation')
    # The legacy app fills this derived column again at startup. Base the
    # newer wire format on the messages so reopening cannot create an edit.
    values['last_message_at'] = max(
        (item['timestamp'] for item in clean if item['timestamp']), default=values['created_at']
    )
    if any('memory_proposals' in item['metadata'] for item in everything):
        # A proposal in another version can quote a question the shown conversation still has.
        checked = normalize_proposals(values['messages'] + [m for item in versions for m in item['messages']])
        values['messages'] = checked[: len(clean)]
        at = len(clean)
        for item in versions:
            item['messages'] = checked[at : at + len(item['messages'])]
            at += len(item['messages'])
    if any(CHECKPOINT in item['metadata'] for item in clean):
        messages = values['messages']
        checkpoint_index, _ = _checkpoint(messages)
        # Only the active summary belongs to the portable conversation. Older
        # summaries can contain text the user has since edited or removed.
        for index, message in enumerate(messages):
            if index != checkpoint_index:
                message['metadata'].pop(CHECKPOINT, None)
    for item in versions:
        # A summary belongs to the conversation that is shown; a version shown again gets a new one.
        for message in item['messages']:
            message['metadata'].pop(CHECKPOINT, None)
    if versions:
        values[VERSIONS] = versions
    if deleted:
        values[DELETED] = deleted
    if trashed:
        values[TRASHED] = True
    result = {'id': identifier, 'kind': 'chat', 'values': values}
    refs = attachment_refs(result)
    if any(m['metadata'].get('context_usage', {}).get('images_unaccounted') for m in everything) and not any(
        r['mime'].lower() in ('image/png', 'image/jpeg', 'image/gif', 'image/webp') for r in refs.values()
    ):
        raise ValueError('image usage without image attachment')
    if _wire_size(result) > _MAX_CHAT_BYTES:
        raise TooLarge('chat exceeds sync limit')
    return result
