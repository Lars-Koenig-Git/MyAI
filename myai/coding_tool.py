"""Projektordner im Chat (``coding_workspace``): ansehen, prüfen und eine Änderung vorschlagen, geschrieben wird nie.

Das Modell arbeitet nur in Ordnern, die die Person selbst unter „Für Entwickler“ hinzugefügt hat, und nennt sie mit
ihrer ID, nie mit einem Pfad. Es gelten dieselben Rechte und Grenzen wie in ``myai.coding_routes``. Eine Änderung
kommt als Karte in den Chat; erst „Übernehmen“ dort schreibt sie (``/api/myai/coding/workspaces/…/apply``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import sys

from myai import coding_routes as routes, coding_workspace as cw
from myai.app.guard import folder_reads
from myai.engine.kept_steps import _SECRETS, CLIP_HINT, GONE, without_secrets

log = logging.getLogger(__name__)

TOOL = 'coding_workspace'
MAX_FILES = 1000
# A proposal is stored with the chat. A file the model cannot read whole is never replaced by what it saw of it.
MAX_CONTENT_CHARS = 60_000
MAX_DIFF_CHARS = 100_000
CHECK_SECONDS = 60
CHECKS = {
    'git_status': ('git', 'status'),
    'git_diff': ('git', 'diff'),
    'git_log': ('git', 'log', '-n', '10', '--oneline'),
    'ruff_check': ('ruff', 'check'),
}

SCHEMA = {
    'type': 'function',
    'function': {
        'name': TOOL,
        'description': 'Arbeitet in den Projektordnern, die die Person in MyAI hinzugefügt hat: Ordner und Dateien '
        'auflisten, eine Datei lesen, nur lesende Prüfungen, eine Änderung vorschlagen. Schreibt NIE etwas: '
        'propose_edit zeigt eine Karte, gespeichert wird erst, wenn die Person auf „Übernehmen“ klickt. Behaupte nie, '
        'eine Datei sei schon geändert. Beginne mit list_workspaces und lies eine Datei, bevor du sie änderst. Stellen '
        f'mit {GONE} sind verdeckte Passwörter oder Schlüssel; Dateien mit solchen Stellen kannst du nicht ändern, '
        'solange der Platzhalter im neuen Inhalt steht. Tests lassen sich hier nicht starten.',
        'parameters': {
            'type': 'object',
            'properties': {
                'action': {
                    'type': 'string',
                    'enum': ['list_workspaces', 'list_files', 'read_file', 'run_check', 'propose_edit'],
                },
                'workspace_id': {
                    'type': 'string',
                    'description': 'ID aus list_workspaces; bei allen anderen Aktionen nötig.',
                },
                'rel_path': {
                    'type': 'string',
                    'description': 'Datei innerhalb des Projektordners, zum Beispiel src/app.py '
                    '(read_file, propose_edit).',
                },
                'check': {'type': 'string', 'enum': list(CHECKS), 'description': 'Welche Prüfung (run_check).'},
                'new_content': {
                    'type': 'string',
                    'maxLength': MAX_CONTENT_CHARS,
                    'description': 'Der ganze neue Inhalt der Datei, nicht nur die geänderte Stelle (propose_edit).',
                },
            },
            'required': ['action'],
            'additionalProperties': False,
        },
    },
}

_FIELDS = {
    'list_workspaces': (),
    'list_files': ('workspace_id',),
    'read_file': ('workspace_id', 'rel_path'),
    'run_check': ('workspace_id', 'check'),
    'propose_edit': ('workspace_id', 'rel_path', 'new_content'),
}
_NOT_ALLOWED = 'Projektordner darf nur nutzen, wer auf diesem Gerät Befehle ausführen darf.'
_TOO_LARGE = 'Diese Datei ist zu groß, um sie im Chat zu ändern.'


def _auth_manager():
    """The accounts of the running MyAI. Never loads the application: where it does not run, nobody may."""
    application = sys.modules.get('myai.app.application')
    return getattr(getattr(getattr(application, 'app', None), 'state', None), 'auth_manager', None)


def _allowed(owner) -> bool:
    return isinstance(owner, str) and bool(owner) and routes._may_run_commands(_auth_manager(), owner) is True


def _workspaces(owner):
    return routes.list_workspaces(owner=owner)['workspaces']


def offered(owner) -> bool:
    """Only for a person who may run commands on this device and has added a project folder; no when unsure."""
    try:
        return _allowed(owner) and bool(_workspaces(owner))
    except Exception:  # noqa: BLE001 - unsure means no
        log.warning('Projektordner im Chat: ließ sich nicht klären.', exc_info=True)
        return False


def _error(message):
    return {'error': message, 'exit_code': 1}


def _done(output, **more):
    return {'output': output, 'exit_code': 0, **more}


def _list_workspaces(owner):
    found = [{'id': item['id'], 'label': item['label']} for item in _workspaces(owner)]
    if not found:
        return _done('Noch kein Projektordner. Die Person fügt ihn in den Einstellungen unter „Für Entwickler“ hinzu.')
    return _done(json.dumps({'workspaces': found}, ensure_ascii=False))


def _list_files(owner, workspace_id):
    root = routes._root(owner, workspace_id)
    with folder_reads(root):
        found = cw.list_files(root, max_entries=MAX_FILES)
    if not found['files']:
        return _done('In diesem Ordner sind keine Dateien, die MyAI zeigen darf.')
    more = f'\n(Nur die ersten {MAX_FILES} Dateien.)' if found['truncated'] else ''
    return _done('\n'.join(found['files']) + more)


def _read_file(owner, workspace_id, rel_path):
    root = routes._root(owner, workspace_id)
    with folder_reads(root):
        content = cw.read_scoped(root, rel_path)
    shown = without_secrets(content)
    notes = []
    if shown != content:
        notes.append(f'Passwörter oder Schlüssel sind verdeckt ({GONE}).')
    if len(content) > MAX_CONTENT_CHARS:
        shown = shown[:MAX_CONTENT_CHARS]
        notes.append(f'Nur die ersten {MAX_CONTENT_CHARS} Zeichen. {_TOO_LARGE}')
    return _done(f'{rel_path}{": " + " ".join(notes) if notes else ""}\n\n{shown}')


def _run_check(owner, workspace_id, check):
    if check not in CHECKS:
        raise cw.CodingWorkspaceError(f'Diese Prüfung gibt es nicht. Möglich sind: {", ".join(CHECKS)}.')
    root = routes._root(owner, workspace_id)
    with folder_reads(root):
        result = cw.run_command_scoped(
            root, list(CHECKS[check]), timeout_seconds=CHECK_SECONDS, allow_project_code=False
        )
    if result['timed_out']:
        return _error('Die Prüfung dauerte zu lange und wurde abgebrochen.')
    # The code of the program is a finding (ruff: 1), not a failure of this tool.
    parts = [f'{" ".join(CHECKS[check])}: fertig mit Code {result["exit_code"]}']
    parts += [text for text in (result['stdout'], result['stderr']) if text.strip()]
    return _done(without_secrets('\n\n'.join(parts if len(parts) > 1 else [*parts, 'Keine Ausgabe.'])))


def _current(root, rel_path):
    """The file as it is now, or None for a new one."""
    try:
        return cw.read_scoped(root, rel_path, max_bytes=cw.MAX_EDIT_BYTES)
    except cw.CodingWorkspaceError as error:
        if error.status == 404:
            return None
        raise


def _refuse_unsafe(new_content, current):
    """No stand-in for something hidden or left out may reach a file, and no key may be kept with the chat."""
    before = current or ''
    if new_content.count(GONE) > before.count(GONE):
        raise cw.CodingWorkspaceError(
            f'Im neuen Inhalt steht der Platzhalter {GONE} für ein verdecktes Passwort oder einen Schlüssel. '
            'Er würde den echten Wert ersetzen, deshalb schlägt MyAI diese Änderung nicht vor.'
        )
    if new_content.count(CLIP_HINT.strip()) > before.count(CLIP_HINT.strip()):
        raise cw.CodingWorkspaceError('Der neue Inhalt ist gekürzt. Bitte den ganzen Inhalt der Datei angeben.')
    if any(pattern.search(new_content) for pattern, _ in _SECRETS) or without_secrets(new_content) != new_content:
        raise cw.CodingWorkspaceError(
            'Im neuen Inhalt sieht etwas wie ein Passwort oder Schlüssel aus. '
            'Solche Werte trägt die Person am besten selbst in die Datei ein.'
        )
    if current is not None and (
        any(pattern.search(current) for pattern, _ in _SECRETS) or without_secrets(current) != current
    ):
        raise cw.CodingWorkspaceError(
            'Diese Datei enthält Passwörter oder Schlüssel. Bitte ändere sie direkt auf deinem Computer, '
            'nicht über den Chat.'
        )


def _refuse_added_secret(diff):
    added = '\n'.join(line[1:] for line in diff.splitlines() if line.startswith('+') and not line.startswith('+++'))
    if without_secrets(added) != added:
        raise cw.CodingWorkspaceError(
            'In einer neuen Zeile sieht etwas wie ein Passwort oder Schlüssel aus. '
            'Solche Werte trägt die Person am besten selbst in die Datei ein.'
        )


def _lines(count):
    return '1 Zeile' if count == 1 else f'{count} Zeilen'


def _propose_edit(owner, workspace_id, rel_path, new_content):
    if len(new_content) > MAX_CONTENT_CHARS:
        raise cw.CodingWorkspaceError(
            f'Der neue Inhalt ist zu groß für einen Vorschlag im Chat (höchstens {MAX_CONTENT_CHARS} Zeichen).'
        )
    root = routes._root(owner, workspace_id)
    with folder_reads(root):
        current = _current(root, rel_path)
        if current is not None and len(current) > MAX_CONTENT_CHARS:
            raise cw.CodingWorkspaceError(_TOO_LARGE)
        _refuse_unsafe(new_content, current)
        if current and '\r\n' in current and '\r' not in new_content:
            new_content = new_content.replace('\n', '\r\n')  # a Windows file keeps its line ends
        proposal = cw.propose_edit(root, rel_path, new_content)
        routes._refuse_hidden_written_back(root, rel_path, new_content)
    _refuse_added_secret(proposal['diff'])
    # Redact before building the displayed diff so diff prefixes (+/-) cannot split a multiline key.
    shown_before = without_secrets(current or '')
    shown_after = without_secrets(new_content)
    shown_diff = (
        cw._diff(proposal['path'], shown_before, shown_after, proposal['existed'])['diff']
        if (shown_before != (current or '') or shown_after != new_content)
        else without_secrets(proposal['diff'])
    )
    diff = shown_diff
    if len(diff) > MAX_DIFF_CHARS:
        raise cw.CodingWorkspaceError(
            'Diese Änderung ist zu groß für einen Vorschlag im Chat. Bitte kleiner aufteilen.'
        )
    label = next((item['label'] for item in _workspaces(owner) if item['id'] == workspace_id), '')
    added, removed = _lines(proposal['added_lines']), _lines(proposal['removed_lines'])
    summary = f'Änderung: {added} neu, {removed} weg.' if proposal['existed'] else f'Neue Datei: {added}.'
    return _done(
        f'Nur ein Vorschlag, noch nichts gespeichert. {proposal["path"]}: {summary} Die Karte im Chat wartet auf „Übernehmen“.',
        coding_proposal={
            'proposal_id': secrets.token_hex(16),  # so a chat opened again knows which card was answered
            'workspace_id': workspace_id,
            'workspace_label': label,
            'rel_path': proposal['path'],
            'diff': diff,
            'redacted': diff != proposal['diff'],
            'before_sha256': proposal['before_sha256'],
            'after_sha256': proposal['after_sha256'],
            'existed': proposal['existed'],
            'new_content': new_content,
            'summary': summary,
        },
    )


_ACTIONS = {
    'list_workspaces': _list_workspaces,
    'list_files': _list_files,
    'read_file': _read_file,
    'run_check': _run_check,
    'propose_edit': _propose_edit,
}


def _run(content, owner):
    # Asked again for every call: the right may have been taken away since the tool was offered.
    if not _allowed(owner):
        return _error(_NOT_ALLOWED)
    try:
        values = json.loads(content or '{}')
    except (ValueError, RecursionError):
        values = None
    if not isinstance(values, dict) or not all(isinstance(value, str) for value in values.values()):
        return _error('Diese Angaben sind unvollständig oder falsch.')
    action = values.pop('action', None)
    if action not in _ACTIONS:
        return _error(f'Diese Aktion gibt es nicht. Möglich sind: {", ".join(_ACTIONS)}.')
    if set(values) != set(_FIELDS[action]):
        needed = ', '.join(_FIELDS[action]) or 'keine weiteren Angaben'
        return _error(f'{action} braucht genau: {needed}.')
    try:
        return _ACTIONS[action](owner, **values)
    except cw.CodingWorkspaceError as error:
        return _error(str(error))
    except UnicodeError:
        return _error('Diese Angaben sind unvollständig oder falsch.')
    except PermissionError:
        return _error('MyAI darf das auf diesem Gerät gerade nicht.')
    except OSError:
        return _error('MyAI konnte die Datei oder den Ordner nicht benutzen.')


async def tool(content: str, owner: str) -> dict:
    """Run one ``coding_workspace`` call from the agent loop, in one thread: ``folder_reads`` belongs to a thread."""
    return await asyncio.to_thread(_run, content, owner)
