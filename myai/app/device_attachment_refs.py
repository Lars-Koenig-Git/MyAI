"""Bounded portable references to files, never local paths or file content."""

from myai.base.attachment_refs import normalize_ref


def every_message(record):
    """The shown messages of a chat record and those of its other versions (protocol 29)."""
    yield from record['values']['messages']
    for version in record['values'].get('versions', ()):
        yield from version['messages']


def attachment_refs(record):
    """Return references by ID, rejecting conflicting claims across a chat."""
    refs = {}
    for message in every_message(record):
        for value in message['metadata'].get('attachment_refs', []):
            ref = normalize_ref(value)
            identifier = ref['attachment_id']
            if identifier in refs:
                prior = refs[identifier]
                if any(prior[key] != ref[key] for key in ('size', 'mime', 'checksum_sha256')):
                    raise ValueError('conflicting attachment references')
            else:
                refs[identifier] = ref
    return refs


def file_card_refs(record):
    """The files MyAI made under the answers of a chat (card kind „file“): their bytes travel like attachments."""
    refs = {}
    for message in every_message(record):
        events = message['metadata'].get('tool_events')
        for event in events if isinstance(events, list) else ():
            card = event.get('chat_cards') if isinstance(event, dict) else None
            if isinstance(card, dict) and card.get('kind') == 'file' and isinstance(card.get('ref'), dict):
                try:
                    ref = normalize_ref(card['ref'])
                except ValueError:
                    continue
                refs.setdefault(ref['attachment_id'], ref)
    return refs


def record_attachment_refs(record):
    if record['kind'] == 'chat':
        return {**file_card_refs(record), **attachment_refs(record)}
    if record['kind'] == 'project':
        refs = {
            source['reference']: source['attachment']
            for source in record['values'].get('sources', ())
            if source['kind'] == 'file'
        }
        # 14a A3, protocol 43: the normal files of the table directory travel like project files (myai.tables.sync).
        tables = record['values'].get('tables')
        for item in tables.get('files', ()) if isinstance(tables, dict) else ():
            if item['attachment'] is not None:
                refs.setdefault(item['attachment']['attachment_id'], item['attachment'])
        return refs
    if record['kind'] == 'document':
        return {ref['attachment_id']: ref for ref in record['values'].get('attachment_refs', ())}
    if record['kind'] in ('note', 'task') and (ref := record['values'].get('image_ref')):
        return {ref['attachment_id']: ref}
    return {}
