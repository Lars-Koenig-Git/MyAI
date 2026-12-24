"""Accept an explicitly reviewed peer revision on this device's next sync."""

import hashlib
import json

from myai.app.device_sync_merge import Plan, digest, identity

RESOLVABLE = frozenset({'note', 'calendar', 'contact', 'calendar_catalog'})
_PREVIEW_CHARS = 4096


def resolution_action(key, local, peer):
    if key[0] in RESOLVABLE:
        return 'take_peer'
    if (key[0] == 'document') and (local is not None) and (peer is not None):
        return 'keep_document_copy'
    return None


def choice_token(pin, key, local, peer):
    observation = json.dumps([pin, key, digest(local), digest(peer)], ensure_ascii=False)
    return hashlib.sha256(b'myai-local-conflict-v1\0' + observation.encode('utf-8')).hexdigest()


def _project_line(values, project_names):
    """Which project an entry is filed in; an unknown one means none."""
    name = project_names.get(values.get('project_id'))
    return f'Projekt: {name}' if name else 'Ohne Projekt'


def _preview(record, project_names):
    if record is None:
        return 'Der Eintrag ist auf diesem Gerät gelöscht oder fehlt.'
    values = record['values']
    if record['kind'] == 'calendar':
        event = values['event']
        lines = [
            event['summary'] or '(Ohne Titel)',
            f"{event['dtstart']} bis {event['dtend']}",
            'Ganztägig' if event['all_day'] else 'UTC' if event['is_utc'] else 'Lokale Zeit',
            f"Kalender: {values['calendar']['name']}",
            event['location'],
            event['description'],
        ]
        if event['rrule']:
            lines.append(f"Wiederholung: {event['rrule']}")
        if event['recurrence_exdates'] and event['recurrence_exdates'] != '[]':
            lines.append(f"Ausnahmen: {event['recurrence_exdates']}")
        if event['reminder_minutes'] is not None:
            lines.append(f"Erinnerung: {event['reminder_minutes']} Min. vorher")
        for field, label in (
            ('status', 'Status'),
            ('importance', 'Priorität'),
            ('event_type', 'Kategorie'),
            ('color', 'Farbe'),
        ):
            if event[field]:
                lines.append(f'{label}: {event[field]}')
        lines.append(_project_line(values, project_names))
    elif record['kind'] == 'contact':
        lines = [
            values['name'] or '(Ohne Namen)',
            *(f'E-Mail: {mail}' for mail in values['emails']),
            *(f'Telefon: {phone}' for phone in values['phones']),
            values['address'],
        ]
    elif record['kind'] == 'calendar_catalog':
        lines = [values['name'], f"Farbe: {values['color']}" if values['color'] else 'Standardfarbe']
    elif record['kind'] == 'document':
        proposals = values.get('proposals', ())
        labels = {'pending': 'Offen', 'accepted': 'Angenommen', 'discarded': 'Verworfen'}
        lines = [values['title'] or '(Ohne Titel)', f"{len(values['versions'])} gespeicherte Versionen"]
        if proposals:
            lines.append(f'{len(proposals)} Bearbeitungsvorschläge')
        for proposal in proposals[:8]:
            lines.append(f"{labels[proposal['state']]} · {proposal['id'][:12]}")
            if proposal['state'] == 'pending':
                lines.append(proposal['original'][:96] + ' → ' + proposal['replacement'][:96])
        if len(proposals) > 8:
            lines.append('Weitere Vorschläge in dieser Fassung.')
        lines.append(_project_line(values, project_names))
        lines.extend(['Dokumenttext', values['current_content']])
    else:
        note_type = {'note': 'Notiz', 'todo': 'Aufgabe', 'checklist': 'Checkliste', 'goal': 'Ziel'}[values['note_type']]
        lines = [values['title'] or '(Ohne Titel)', f'Typ: {note_type}', values['content']]
        if reference := values.get('image_ref'):
            lines.insert(2, f"Bild (Kennung {reference['checksum_sha256'][:12]})")
        for item in values['items'] or ():
            lines.append(('✓ ' if item['done'] else '○ ') + item['text'])
        if record['kind'] == 'task':
            state = {'doing': 'In Arbeit', 'done': 'Erledigt'}.get(values['board_status'], 'Offen')
            lines.append(f'Status: {state}')
        for field, label in (
            ('due_date', 'Fällig'),
            ('repeat', 'Wiederholung'),
            ('label', 'Schlagwort'),
            ('color', 'Farbe'),
        ):
            if values[field]:
                lines.append(f'{label}: {values[field]}')
        lines.append(_project_line(values, project_names))
        if values['pinned']:
            lines.append('Angeheftet')
        if values['archived']:
            lines.append('Archiviert')
        if values['sort_order']:
            lines.append(f"Position: {values['sort_order']}")
    preview = '\n'.join(line for line in lines if line)
    if record['kind'] != 'contact' and len(preview) > _PREVIEW_CHARS:
        preview = preview[:_PREVIEW_CHARS] + '\n… Vorschau gekürzt.'
    return preview


def describe(pin, key, local, peer, *, project_names, action='take_peer'):
    """project_names: {id: name} of the projects both devices sent."""
    details = {
        'token': choice_token(pin, key, local, peer),
        'state': 'ready',
        'local': _preview(local, project_names),
        'peer': _preview(peer, project_names),
    }
    if action == 'keep_document_copy':
        details['action'] = action
    return details


def apply_reviewed_choices(merge, *, pin, local, peer, choices, blocked):
    """Extend the merge with choices whose two observed revisions still match.

    The caller still rechecks the local snapshot and pairing in the write
    transaction. A peer never sends, receives, or executes this preference.
    """
    if not choices:
        return merge, choices
    candidate_keys = set(choices).intersection(merge.conflicts)
    local_records = {identity(record): record for record in local if identity(record) in candidate_keys}
    peer_records = {identity(record): record for record in peer if identity(record) in candidate_keys}
    approved = set()
    changes = list(merge.changes)
    baseline = dict(merge.baseline)
    for key in sorted(candidate_keys):
        before, after = local_records.get(key), peer_records.get(key)
        if resolution_action(key, before, after) and choices[key] == choice_token(pin, key, before, after):
            changes.append((before, after))
            approved.add(key)
            baseline[key] = digest(after)
    # An excluded record cannot yet be checked. Every other choice is either
    # consumed, superseded by a different revision, or already settled.
    remaining = {key: token for key, token in choices.items() if (key in blocked)}
    unresolved = tuple(key for key in merge.conflicts if key not in approved)
    return Plan(tuple(changes), unresolved, baseline), remaining
