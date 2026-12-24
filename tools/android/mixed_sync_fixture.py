"""Cross-platform sync fixture inside the private Android emulator namespace."""

from contextlib import closing, contextmanager
from base64 import b64decode
from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import uuid
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPCookieProcessor, ProxyHandler, Request


PORT = 18766
ROOT = '/api/myai/assistant/devices/preview'
PROFILE = Path('/work/desktop-profile')
FIXTURE_USER = {'username': 'desktop-sync@myai.invalid', 'password': 'synthetic-desktop-sync-login'}
FIXTURE_PASSWORD = 'Synthetic local password for desktop to Android pairing test'
WEB_CHAT_ID = 'fixture-web-sources-chat'
WEB_LINK = 'https://example.invalid/desktop-source?edition=2026'
WEB_TITLE = 'Synthetische Desktop-Webquelle'
DOC_PROPOSAL_ID = '85e2ab7cc1d144afa9fa34de4496a950'
DOC_ORIGINAL = 'Anfang. Alte Stelle. Ende.'
DOC_ACCEPTED = 'Anfang. Neue Stelle. Ende.'
CONFLICT_ANDROID = 'Synthetische Android-Fassung.'
CONFLICT_DESKTOP = 'Synthetische Desktop-Fassung.'
CONFLICT_HISTORY = 'Synthetischer früherer Android-Text.'
DESKTOP_MEMORY = 'Synthetische Desktop-Erinnerung im direkten Abgleich.'
ANDROID_MEMORY = 'Synthetische Android-Erinnerung im direkten Abgleich.'
ANDROID_PNG = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgnvQPAAIvAZTxSOnXAAAAAElFTkSuQmCC')
DESKTOP_PNG = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4xzwJAAOWAZSR9HEXAAAAAElFTkSuQmCC')
UPDATED_PNG = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOY9I8ZAAO5AZTnj/JWAAAAAElFTkSuQmCC')


def wait_for(predicate, label, timeout=85):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := predicate():
            return result
        time.sleep(0.5)
    raise TimeoutError(f'Waiting for {label}')


class Desktop:
    def __init__(
        self,
        port,
        reverse,
        contacts,
        note_images=False,
        calendars=False,
        web_sources=False,
        document_proposals=False,
        document_conflicts=False,
        release=None,
    ):
        self.origin = f'http://127.0.0.1:{port}'
        self.client = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
        self.reverse = reverse
        self.preview = None
        self.pin = None
        self.check_contacts = contacts
        self.contact = None
        self.check_note_images = note_images
        self.image_note_id = None
        self.check_calendars = calendars
        self.calendar_id = None
        self.check_web_sources = web_sources
        self.check_document_proposals = document_proposals
        self.check_document_conflicts = document_conflicts
        self.release = release
        self.conflict_document_id = None
        self.document = None

    def request(self, path, method='GET', data=None, timeout=5, raw=False):
        body = json.dumps(data).encode() if data is not None else None
        headers = {'Origin': self.origin, 'Content-Type': 'application/json'}
        with self.client.open(Request(self.origin + path, body, headers, method=method), timeout=timeout) as response:
            return response.read() if raw else json.load(response)

    def ready(self):
        try:
            self.request('/api/health', timeout=1)
        except OSError:
            return False
        return True

    def seed(self):
        if self.check_contacts:
            try:
                self.request('/api/myai/contacts')
            except HTTPError as exc:
                if exc.code != 401:
                    raise
            else:
                raise RuntimeError('Contacts did not require a logged-in profile')
        for action in ('setup', 'login'):
            self.request('/api/auth/' + action, 'POST', FIXTURE_USER)
        self.note('Desktop Anfang', 'Synthetischer Start vom Computer')
        self.request('/api/memory/add', 'POST', {'text': DESKTOP_MEMORY, 'category': 'fact'})
        if self.check_note_images:
            self.image_note_id = self.request(
                '/api/notes',
                'POST',
                {
                    'title': 'Desktop Zeichnung',
                    'image_url': self.upload_image(DESKTOP_PNG),
                },
            )['id']
        if self.check_calendars:
            self.calendar_id = self.request('/api/calendar/calendars?name=Desktop%20Leer&color=%234186af', 'POST')['id']
        if self.check_document_proposals:
            self.document = self.request(
                '/api/document',
                'POST',
                {
                    'title': 'Synthetisches Synchron-Dokument',
                    'content': DOC_ORIGINAL,
                    'language': 'markdown',
                },
            )
        if self.check_contacts:
            self.check_contact_files()
            self.contact = self.request(
                '/api/myai/contacts',
                'POST',
                {
                    'name': 'Ada Desktop',
                    'emails': ['ada@example.invalid'],
                    'phones': ['+49 30 700002'],
                    'address': 'Werkstatt Desktop',
                },
            )['contact']

    def check_contact_files(self):
        endpoint = '/api/myai/contacts'
        email = 'synthetic-import@example.invalid'
        result = self.request(endpoint + '/import', 'POST', {'csv': f'Name,Email\nTest Import,{email}\n'})
        exported = self.request(endpoint + '/export?format=csv', raw=True)
        if result['imported'] != 1 or email.encode() not in exported:
            raise RuntimeError('Local contact import/export mismatch')
        imported = self.request(endpoint + '?q=' + email)['contacts']
        (identifier,) = [row['id'] for row in imported if email in row['emails']]
        self.request(endpoint + '/' + identifier, 'DELETE')
        if self.request(endpoint + '?q=' + email)['contacts']:
            raise RuntimeError('Imported fixture contact was not deleted')

    def note(self, title, content):
        self.request('/api/notes', 'POST', {'title': title, 'content': content})

    def upload_image(self, data):
        boundary = 'MYAI-Synthetic-Mixed-Sync'
        body = (
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="desktop-fixture.png"\r\n'
                'Content-Type: image/png\r\n\r\n'
            ).encode()
            + data
            + f'\r\n--{boundary}--\r\n'.encode()
        )
        headers = {'Origin': self.origin, 'Content-Type': f'multipart/form-data; boundary={boundary}'}
        with self.client.open(Request(self.origin + '/api/upload', body, headers, method='POST'), timeout=15) as result:
            (file,) = json.load(result)['files']
        return '/api/upload/' + file['id']

    def pair(self, phone):
        if self.preview is not None:
            raise ValueError('Repeated fixture pairing')
        if self.check_document_conflicts:
            identifier = phone['fixtureConflictDocumentId']
            if str(uuid.UUID(identifier)) != identifier:
                raise ValueError('Invalid synthetic document ID')
            doc = self.request(
                '/api/document',
                'POST',
                {
                    'title': 'Synthetischer Dokumentkonflikt',
                    'content': CONFLICT_DESKTOP,
                    'language': 'markdown',
                },
            )
            subprocess.run(
                [
                    str(self.release / '.venv/bin/python'),
                    '-B',
                    __file__,
                    '--rekey-fixture-document',
                    doc['id'],
                    identifier,
                ],
                cwd=self.release,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=30,
            )
            self.conflict_document_id = identifier
        offer = self.request(ROOT, 'POST', {'mode': 'sync'})
        self.preview = ROOT + '/' + offer['id']
        self.pin = phone['fingerprint']
        address = self.request(
            self.preview + '/listen',
            'POST',
            {
                'host': '127.0.0.1',
                'port': 0,
                'certificate': phone['certificate'],
                'fingerprint': self.pin,
            },
        )
        if address['host'] != '127.0.0.1' or type(address['port']) is not int:
            raise ValueError('Unexpected desktop fixture listener')
        self.reverse(address['port'])
        return {
            **address,
            'certificate': offer['certificate'],
            'fingerprint': offer['fingerprint'],
            **({'fixtureDocumentId': self.document['id']} if self.document else {}),
        }

    def complete(self):
        wait_for(self._completed_transfer, 'desktop initial transfer')
        self.request(self.preview, 'DELETE')
        notes = self.request('/api/notes?q=Lokale%20Testnotiz')
        briefing = self.request('/api/myai/briefing?day=2026-11-20&tz=Europe%2FBerlin')
        memories = self.request('/api/memory')['memory']
        checks = {
            'androidNote': 'Synthetischer Inhalt' in json.dumps(notes, ensure_ascii=False),
            'androidTask': any(task['title'] == 'Lokale Testaufgabe' for task in briefing['tasks']),
            'androidCalendar': any(event['summary'] == 'Lokaler Testtermin' for event in briefing['events']),
            'androidMemory': any(entry['text'] == ANDROID_MEMORY for entry in memories),
        }
        if self.check_contacts:
            checks['androidContact'] = self.has_android_contact('Werkstatt Android')
        if self.check_note_images:
            notes = self.request('/api/notes?q=Android%20Zeichnung')['notes']
            (image_note,) = [note for note in notes if note['title'] == 'Android Zeichnung']
            image = image_note['image_url']
            checks['androidNoteImage'] = (
                isinstance(image, str)
                and image.startswith('/api/upload/')
                and self.request(image, raw=True) == ANDROID_PNG
            )
        if self.check_calendars:
            checks['emptyAndroidCalendar'] = self.has_android_calendar('Android Leer', '#4186af')
        if not all(checks.values()):
            raise RuntimeError('Missing Android fixture data on desktop: ' + str(checks))
        self.note('Desktop Folge', 'Synthetische Desktop-Änderung ohne neue Kopplung')
        if self.contact:
            self.request(
                '/api/myai/contacts/' + self.contact['id'], 'PUT', {**self.contact, 'address': 'Neue Werkstatt Desktop'}
            )
        if self.image_note_id:
            self.request('/api/notes/' + self.image_note_id, 'PUT', {'image_url': self.upload_image(UPDATED_PNG)})
        if self.calendar_id:
            self.request('/api/calendar/calendars/' + self.calendar_id + '?name=Desktop%20Neu&color=%23275c51', 'PUT')
        return checks

    def has_android_contact(self, address):
        expected = {
            'name': 'Toni Android',
            'emails': ['toni@example.invalid'],
            'phones': ['+49 30 700001'],
            'address': address,
        }
        return any(
            all(row.get(key) == value for key, value in expected.items())
            for row in self.request('/api/myai/contacts?q=Toni%20Android')['contacts']
        )

    def has_android_calendar(self, name, color):
        return any(
            row['source'] == 'local' and row['name'] == name and row['color'] == color
            for row in self.request('/api/calendar/calendars')['calendars']
        )

    def _completed_transfer(self):
        response = self.request(self.preview)
        if response['state'] in {'failed', 'expired', 'stopped'}:
            raise RuntimeError('Desktop pairing ' + response['state'])
        return response.get('sync') if response['state'] == 'complete' else None

    def verify(self):
        def received():
            notes = self.request('/api/notes?q=Android%20Folge')
            return 'Synthetische Änderung nach der Kopplung' in json.dumps(notes, ensure_ascii=False)

        wait_for(received, 'automatic Android note')
        if self.check_contacts:
            wait_for(lambda: self.has_android_contact('Neue Werkstatt Android'), 'automatic Android contact update')
        if self.check_calendars:
            wait_for(lambda: self.has_android_calendar('Android Neu', '#275c51'), 'automatic Android calendar update')
        if self.check_web_sources:
            wait_for(
                lambda: any(
                    chat['id'] == WEB_CHAT_ID and chat['name'] == 'Webrecherche aus Android umbenannt'
                    for chat in self.request('/api/myai/assistant/sessions')['sessions']
                ),
                'automatic Android web chat rename',
            )
            history = self.request('/api/myai/assistant/sessions/' + WEB_CHAT_ID)['messages']
            if history[-1]['metadata']['web_sources'] != [{'title': WEB_TITLE, 'url': WEB_LINK}]:
                raise RuntimeError('Returned chat lost its web sources')
        if self.check_document_proposals:
            path = '/api/myai/documents/' + self.document['id'] + '/proposals'

            def accepted_document():
                doc = self.request('/api/document/' + self.document['id'])
                return doc if doc['current_content'] == DOC_ACCEPTED else None

            doc = wait_for(accepted_document, 'automatic Android document acceptance')
            if doc['revision'] == self.document['revision'] or self.request(path)['proposals']:
                raise RuntimeError('Accepted proposal revision or pending state mismatch')
            accepted = self.request(path + '/' + DOC_PROPOSAL_ID + '/accept', 'POST', {})
            versions = self.request('/api/document/' + self.document['id'] + '/versions')
            if accepted['revision'] != doc['revision'] or not any(
                version['content'] == DOC_ACCEPTED and version['source'] == 'ai' for version in versions
            ):
                raise RuntimeError('Accepted proposal or historical revision did not return to desktop')
        if self.check_document_conflicts:

            def copied_document():
                documents = self.request('/api/documents/library')['documents']
                matches = [
                    doc
                    for doc in documents
                    if doc['id'] != self.conflict_document_id and doc['title'].endswith('(lokale Fassung)')
                ]
                for item in matches:
                    doc = self.request('/api/document/' + item['id'])
                    versions = self.request('/api/document/' + item['id'] + '/versions')
                    if doc['current_content'] == CONFLICT_ANDROID and any(
                        version['content'] == CONFLICT_HISTORY for version in versions
                    ):
                        return doc
                return None

            wait_for(copied_document, 'automatic Android document copy and history')
            original = self.request('/api/document/' + self.conflict_document_id)
            if original['current_content'] != CONFLICT_DESKTOP:
                raise RuntimeError('Desktop original document changed')
        devices = self.request(ROOT + '/paired/list')['devices']
        if not any(device['pin_hex'] == self.pin and device['role'] == 'listen' for device in devices):
            raise RuntimeError('Android pairing was not persisted on desktop')
        with (PROFILE / 'app.db').open('rb') as header:
            value = header.read(16)
        if len(value) != 16 or value == b'SQLite format 3\0':
            raise RuntimeError('Desktop fixture database is not protected')
        result = {'automaticAndroidNote': True, 'desktopPairingStored': True, 'desktopProtectedProfile': True}
        if self.check_contacts:
            result['automaticAndroidContact'] = True
        if self.check_calendars:
            result['automaticAndroidCalendar'] = True
        if self.check_web_sources:
            result['automaticAndroidWebChatRenameAndSources'] = True
        if self.check_document_proposals:
            result['automaticAndroidDocumentProposalAccepted'] = True
        if self.check_document_conflicts:
            result['automaticAndroidDocumentCopyAndHistory'] = True
        return result


@contextmanager
def start_desktop(
    release,
    reverse,
    *,
    contacts,
    note_images=False,
    calendars=False,
    web_sources=False,
    document_proposals=False,
    document_conflicts=False,
):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    desktop = Desktop(
        port, reverse, contacts, note_images, calendars, web_sources, document_proposals, document_conflicts, release
    )
    with Path('/work/desktop.log').open('wb') as log:
        process = subprocess.Popen(
            [str(release / '.venv/bin/python'), '-B', __file__, '--desktop-host', str(port)],
            cwd=release,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:

            def ready():
                if process.poll() is not None:
                    raise RuntimeError('Desktop fixture exited. See desktop.log')
                return desktop.ready()

            wait_for(ready, 'desktop startup')
            desktop.seed()
            if document_proposals:
                subprocess.run(
                    [
                        str(release / '.venv/bin/python'),
                        '-B',
                        __file__,
                        '--seed-document-proposal',
                        desktop.document['id'],
                        desktop.document['revision'],
                    ],
                    cwd=release,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    check=True,
                    timeout=30,
                )
            if web_sources:
                subprocess.run(
                    [str(release / '.venv/bin/python'), '-B', __file__, '--seed-web-chat'],
                    cwd=release,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    check=True,
                    timeout=30,
                )
            yield desktop
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


@contextmanager
def bridge(desktop):
    evidence = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length < 8192:
                    raise ValueError('Invalid fixture request size')
                request = json.loads(self.rfile.read(length))
                if self.path == '/pair':
                    response = desktop.pair(request)
                elif self.path == '/complete':
                    response = evidence['initial'] = desktop.complete()
                elif self.path == '/verify':
                    response = evidence['automatic'] = desktop.verify()
                else:
                    self.send_error(404)
                    return
            except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
                evidence['error'] = f'{type(exc).__name__}: {exc}'
                self.send_error(422, 'Synthetic sync step failed')
                return
            payload = json.dumps(response).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_):
            pass

    with HTTPServer(('127.0.0.1', PORT), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield evidence
        finally:
            server.shutdown()
            thread.join(timeout=5)


def start_host(port):
    sys.path.insert(0, str(Path.cwd()))
    import run_myai

    run_myai._profile_password = lambda **_: FIXTURE_PASSWORD.encode()
    sys.argv = ['run_myai.py', '--port', port, '--data-dir', str(PROFILE), '--protect-new-profile']
    return run_myai.main()


def seed_web_chat():
    # The protected profile belongs to this isolated run. Seed the shape stored
    # by the web tool without contacting a model or Search API.
    sys.path.insert(0, str(Path.cwd()))
    from myai.app.brain_database import unlock

    _, opener, _ = unlock(PROFILE, FIXTURE_PASSWORD)
    first = '2026-11-20 12:00:00'
    second = '2026-11-20 12:01:00'
    reply = 'Synthetische Antwort mit Webquelle.'
    metadata = {
        'tool_events': [
            {
                'tool': 'web_search',
                'desc': 'web_search',
                'round': 1,
                'command': '{"query":"Beispiel"}',
                'output': 'Synthetisches Suchprotokoll',
                'status': 'completed',
                'exit_code': 0,
            }
        ],
        'round_texts': ['', reply],
        'web_sources': [{'title': WEB_TITLE, 'url': WEB_LINK}],
    }
    with closing(opener(PROFILE / 'app.db')) as db, db:
        db.execute(
            '''INSERT INTO sessions (id, name, endpoint_url, model, owner, rag, archived, headers,
                      created_at, updated_at, last_message_at, message_count, is_important, mode)
                      VALUES (?, ?, '', 'synthetic', ?, 0, 0, '{}', ?, ?, ?, 2, 0, 'chat')''',
            (WEB_CHAT_ID, 'Synthetische Webrecherche', FIXTURE_USER['username'], first, second, second),
        )
        db.executemany(
            'INSERT INTO chat_messages (id, session_id, role, content, metadata, timestamp) VALUES (?, ?, ?, ?, ?, ?)',
            [
                ('web-fixture-question', WEB_CHAT_ID, 'user', 'Suche das Beispiel.', None, first),
                ('web-fixture-answer', WEB_CHAT_ID, 'assistant', reply, json.dumps(metadata), second),
            ],
        )


def seed_document_proposal(doc_id, revision):
    # Seed only the isolated, synthetic protected profile created for this run.
    sys.path.insert(0, str(Path.cwd()))
    from myai.app.brain_database import unlock

    _, opener, _ = unlock(PROFILE, FIXTURE_PASSWORD)
    with closing(opener(PROFILE / 'app.db')) as db, db:
        db.execute(
            '''INSERT INTO document_proposals
                   (id, document_id, owner, revision, start, end, original, replacement, state, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)''',
            (
                DOC_PROPOSAL_ID,
                doc_id,
                FIXTURE_USER['username'],
                revision,
                8,
                19,
                'Alte Stelle',
                'Neue Stelle',
                'pending',
            ),
        )


def rekey_fixture_document(old_id, new_id):
    # Only the fresh isolated fixture profile is opened, before pairing starts.
    sys.path.insert(0, str(Path.cwd()))
    from myai.app.brain_database import unlock

    _, opener, _ = unlock(PROFILE, FIXTURE_PASSWORD)
    with closing(opener(PROFILE / 'app.db')) as db, db:
        db.execute('PRAGMA foreign_keys = OFF')
        db.execute('UPDATE document_versions SET document_id = ? WHERE document_id = ?', (new_id, old_id))
        cursor = db.execute(
            'UPDATE documents SET id = ? WHERE id = ? AND owner = ?', (new_id, old_id, FIXTURE_USER['username'])
        )
        if cursor.rowcount != 1:
            raise ValueError('Synthetic document not found')


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--desktop-host':
        raise SystemExit(start_host(sys.argv[2]))
    if len(sys.argv) == 4 and sys.argv[1] == '--seed-document-proposal':
        seed_document_proposal(sys.argv[2], sys.argv[3])
    if sys.argv[1:] == ['--seed-web-chat']:
        seed_web_chat()

    if len(sys.argv) == 4 and sys.argv[1] == '--rekey-fixture-document':
        rekey_fixture_document(sys.argv[2], sys.argv[3])
