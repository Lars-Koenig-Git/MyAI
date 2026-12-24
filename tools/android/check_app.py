#!/usr/bin/env python3
"""External synthetic acceptance of a normal APK in a private emulator.

Default invocation only describes the planned run. It never contacts ADB.
"""

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

INSIDE = '--inside' in sys.argv
VOICE = '--voice' in sys.argv
BRAIN = '--brain' in sys.argv
CALDAV = '--caldav' in sys.argv
MICROSOFT_CALENDAR = '--microsoft-calendar-callback' in sys.argv
MICROSOFT_MAIL = '--microsoft-mail-callback' in sys.argv
GOOGLE_CALENDAR = '--google-calendar-unavailable' in sys.argv
GOOGLE_DRIVE = '--google-drive-unavailable' in sys.argv
GOOGLE_MAIL = '--google-mail-unavailable' in sys.argv
MAIL_RULE_FOREGROUND = '--mail-rule-foreground' in sys.argv
LOCAL_MODEL_NATIVE = '--local-model-native' in sys.argv
DOCUMENTS = '--documents' in sys.argv
EDITOR_RECOVERY = '--editor-recovery' in sys.argv
RENDERER_RECOVERY = '--renderer-recovery' in sys.argv
ALARMS = '--calendar-alarms' in sys.argv
GALLERY = '--gallery' in sys.argv
GALLERY_SAVE = '--gallery-save' in sys.argv or '--gallery-save-detail' in sys.argv
GALLERY_SAVE_DETAIL = '--gallery-save-detail' in sys.argv
SAVE_ALL = '--save-all' in sys.argv
UPGRADE = '--upgrade' in sys.argv
DESKTOP_SYNC = '--desktop-sync-inside' in sys.argv
DESKTOP_CONTACTS = '--desktop-contacts' in sys.argv
DESKTOP_NOTE_IMAGES = '--desktop-note-images' in sys.argv
DESKTOP_CALENDARS = '--desktop-calendar-catalog' in sys.argv
DESKTOP_WEB_SOURCES = '--desktop-web-sources' in sys.argv
DESKTOP_DOCUMENT_PROPOSALS = '--desktop-document-proposals' in sys.argv
DESKTOP_DOCUMENT_CONFLICTS = '--desktop-document-conflicts' in sys.argv
MANAGED_MCP = '--managed-mcp' in sys.argv
MEMORY_RECALL = '--memory-recall' in sys.argv
MEANING_SEARCH = '--meaning-search' in sys.argv
DEV_RELOAD = '--dev-reload' in sys.argv
DEV_PROBE = '<meta name="myai-dev-probe" content="synced">'
ROOT = Path(__file__).resolve().parents[2] if not INSIDE else None
sys.path.insert(0, '/opt' if INSIDE else str(ROOT / 'tools/android/corebuild'))
import emulator_probe as base
import runtime_emulator_probe as runtime

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_release import read_packaged_connections, read_private_entries, verify_connections

PACKAGE = 'org.myai.assistant'
TEST = 'org.myai.acceptance/org.myai.acceptance.Acceptance'
PORT = 18765
CALENDAR_REQUEST = 'Lege am 20. November 2026 um 11 Uhr den Termin Android-Chat-Termin an.'
SUMMARY_END = '[[MYAI_SUMMARY_COMPLETE]]'
CALENDAR_ALARM_URI = re.compile(r'myai-alarm://calendar/[0-9a-f]{64}/([0-9]{10,16})')
ALARM_ENTRY_HEADER = re.compile(
    r'^[ \t]*(?:ELAPSED(?:_WAKEUP)?|RTC(?:_WAKEUP)?)\s+#\d+:\s+Alarm\{[^\n]*$',
    re.MULTILINE,
)
CALENDAR_ALARM_TAG = re.compile(r'^[ \t]*tag=\*walarm\*:org\.myai\.CALENDAR_ALARM[ \t]*$', re.MULTILINE)
ALARM_ORIG_WHEN = re.compile(r'\borigWhen[ \t]+([0-9]{10,16})\b')
PENDING_ALARM_HEADER = re.compile(
    r'^[ \t]*(?:[0-9]+ pending alarms:|Pending alarm batches:[ \t]*[0-9]*)[ \t]*$',
    re.MULTILINE | re.IGNORECASE,
)
PENDING_ALARM_END = re.compile(
    r'^[ \t]*(?:Pending user blocked background alarms:|Alarm Stats:)[ \t]*$',
    re.MULTILINE | re.IGNORECASE,
)


def own_words(message):
    """What the person wrote: MyAI's notes (the time, ...) stand before it (engine.agent_loop._with_turn_notes)."""
    return str(message.get('content') or '').rpartition("[Nachricht der Person:]\n")[2]


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def packaged_callback_checks(
    build_tools,
    apk,
    *,
    microsoft_calendar=False,
    microsoft_mail=False,
    google_calendar=False,
    google_drive=False,
    google_mail=False,
):
    connections = read_packaged_connections(apk)
    for feature, requested in (('calendar', microsoft_calendar), ('mail', microsoft_mail)):
        if requested and connections[f'microsoft_{feature}_client_id'] is None:
            raise ValueError(f'Microsoft {feature} callback ID is missing from assets/private.tar')
    for feature, unavailable in (('calendar', google_calendar), ('drive', google_drive), ('mail', google_mail)):
        if unavailable and not connections[f'google_{feature}']:
            raise ValueError(f'Google {feature} is not packaged in assets/private.tar')
    verify_connections(build_tools, apk, connections, require_microsoft=False)
    return connections


def verify_installed_apk(serial, apk):
    paths = runtime._adb(serial, 'shell', 'pm', 'path', PACKAGE, timeout=20).stdout.splitlines()
    if len(paths) != 1 or not re.fullmatch(r'package:/data/app/[A-Za-z0-9_/~.=+-]+/base\.apk', paths[0]):
        raise RuntimeError('Unrecognized installed APK path')
    checksum = runtime._adb(serial, 'shell', 'sha256sum', paths[0].removeprefix('package:'), timeout=30).stdout.split()
    expected = digest(apk)
    if not checksum or checksum[0].lower() != expected:
        raise RuntimeError('Installed APK differs from the tested artifact')
    return expected


def verify_unpacked_sources(apk, data):
    selected = data.get('unpackedSourceFiles')
    if (
        not isinstance(selected, list)
        or not selected
        or len(selected) > 20
        or any(not isinstance(name, str) for name in selected)
        or len(set(selected)) != len(selected)
    ):
        raise RuntimeError('Missing list of unpacked sources')
    contents = read_private_entries(apk, set(selected), max_size=4 * 1024 * 1024)
    if set(contents) != set(selected):
        raise RuntimeError('APK is missing an unpacked source file')
    expected = hashlib.sha256()
    for name in selected:
        expected.update(contents[name])
    if data.get('unpackedSourceSha256') != expected.hexdigest():
        raise RuntimeError('Unpacked sources differ from the installed APK')


def stage_dev_source(target):
    """The packaged sources as dev_sync.py pushes them, with one marked start page."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import dev_sync

    target.mkdir(mode=0o700)
    manifest, _ = dev_sync.stage(target)
    page = target / 'myai/web/index.html'
    text = page.read_text(encoding='utf-8')
    if '<head>' not in text:
        raise ValueError('Start page without <head>')
    page.write_text(text.replace('<head>', '<head>' + DEV_PROBE, 1), encoding='utf-8')
    manifest['files']['myai/web/index.html'] = digest(page)
    (target / 'manifest.json').write_text(json.dumps(manifest, sort_keys=True), encoding='utf-8')


def google_drive_packaged(apk):
    return read_packaged_connections(apk)['google_drive']


def validate_scratch_root(path):
    """Create or validate one owner-private directory on a known tmpfs."""
    root = base.no_symlinks(Path(path))
    if root.parent not in {Path('/dev/shm'), Path('/run/lock')}:
        raise ValueError('Scratch root must be a direct child of /dev/shm or /run/lock')
    mount = subprocess.run(
        ['findmnt', '-n', '-o', 'FSTYPE', '-T', str(root.parent)], capture_output=True, text=True, timeout=5
    )
    if mount.returncode or mount.stdout.strip() != 'tmpfs':
        raise ValueError('Scratch root must be on tmpfs')
    try:
        root.mkdir(mode=0o700)
    except FileExistsError:
        pass
    info = root.stat(follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError('Scratch root must be an owner-private directory (mode 0700)')
    return root


class Fixture(BaseHTTPRequestHandler):
    requests = []
    mcp_calls = []

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        self.send_error(405)

    def mcp_response(self, payload):
        if self.headers.get('Authorization') != 'Bearer android-synthetic-mcp-token':
            self.send_error(401)
            return
        method = payload.get('method')
        if method == 'notifications/initialized':
            self.send_response(202)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if method == 'initialize':
            result = {
                'protocolVersion': payload['params']['protocolVersion'],
                'capabilities': {'tools': {}},
                'serverInfo': {'name': 'test-mcp', 'version': '1'},
            }
        elif method == 'tools/list':
            result = {
                'tools': [
                    {
                        'name': 'echo',
                        'description': 'Synthetischer Test',
                        'inputSchema': {'type': 'object', 'properties': {'message': {'type': 'string'}}},
                    }
                ]
            }
        elif method == 'tools/call':
            arguments = payload.get('params', {})
            if arguments != {'name': 'echo', 'arguments': {'message': 'Synthetische Anfrage'}}:
                self.send_error(400)
                return
            self.mcp_calls.append('echo')
            result = {'isError': False, 'content': [{'type': 'text', 'text': 'Antwort des künstlichen MCP-Servers'}]}
        else:
            self.send_error(404)
            return
        body = json.dumps({'jsonrpc': '2.0', 'id': payload['id'], 'result': result}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def calendar_response(self, payload):
        messages = payload.get('messages', [])
        user = next(
            (index for index in range(len(messages) - 1, -1, -1) if messages[index].get('role') == 'user'), None
        )
        if user is None or own_words(messages[user]) != CALENDAR_REQUEST:
            return None
        if any(message.get('role') == 'tool' for message in messages[user + 1 :]):
            return [{'choices': [{'delta': {'content': 'Kalenderauftrag bearbeitet.'}}]}]
        if not any(tool.get('function', {}).get('name') == 'manage_calendar' for tool in payload.get('tools', [])):
            return [{'choices': [{'delta': {'content': 'Kalenderwerkzeug fehlt.'}}]}]
        arguments = {'action': 'create_event', 'summary': 'Android-Chat-Termin', 'dtstart': '2026-11-20T11:00:00'}
        call = {
            'index': 0,
            'id': 'android-calendar-test',
            'type': 'function',
            'function': {
                'name': 'manage_calendar',
                'arguments': json.dumps(arguments),
            },
        }
        return [
            {'choices': [{'delta': {'tool_calls': [call]}}]},
            {'choices': [{'delta': {}, 'finish_reason': 'tool_calls'}]},
        ]

    def do_POST(self):
        length = int(self.headers.get('Content-Length', '0'))
        if length > 1024 * 1024:
            self.send_error(413)
            return
        try:
            payload = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeError):
            self.send_error(400)
            return
        if MANAGED_MCP and self.path == '/mcp':
            self.mcp_response(payload)
            return
        if self.path != '/v1/chat/completions' or payload.get('model') != 'synthetic-model':
            self.send_error(404)
            return
        self.requests.append({'path': self.path, 'model': payload['model'], 'stream': payload.get('stream')})
        messages = payload.get('messages', [])
        system = messages[0].get('content', '') if messages else ''
        writing = 'Überarbeite ausschließlich' in system or 'Schreibe einen Entwurf' in system
        text = 'Android Ersatztext.' if 'Überarbeite ausschließlich' in system else 'Android Entwurfstext.'
        if 'Finish with the exact marker ' + SUMMARY_END in system:
            frames = [
                {
                    'choices': [
                        {'delta': {'content': 'Frühere synthetische Testfragen wurden beantwortet. ' + SUMMARY_END}}
                    ]
                }
            ]
        elif any(
            message.get('role') == 'user' and own_words(message) == 'Wann muss Jana für die Kontrolle zum Zahnarzt?'
            for message in messages
        ):
            content = json.dumps(messages, ensure_ascii=False)
            if (
                'Jana hat am Freitag einen Kontrolltermin beim Zahnarzt.' not in content
                or 'Martin muss den Vorgang für die Gruppe festhalten.' in content
            ):
                self.send_error(400)
                return
            frames = [{'choices': [{'delta': {'content': 'Synthetischer Erinnerungstreffer'}}]}]
        elif any(
            message.get('role') == 'user' and own_words(message) == 'Habe ich eine Nussallergie?'
            for message in messages
        ):
            # Meaning search: the question shares no word with the matching memory.
            content = json.dumps(messages, ensure_ascii=False)
            if 'Ich bin allergisch gegen Haselnüsse.' not in content or 'Martin muss den Vorgang' in content:
                self.send_error(400)
                return
            frames = [{'choices': [{'delta': {'content': 'Synthetischer Bedeutungstreffer'}}]}]
        else:
            frames = (
                [{'choices': [{'delta': {'content': text}}]}] if writing else self.calendar_response(payload)
            ) or [{'choices': [{'delta': {'content': 'Synthetische HTTP-Antwort.'}}]}]
        body = (''.join(f'data: {json.dumps(frame)}\n\n' for frame in frames) + 'data: [DONE]\n\n').encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _alarm_instrument(serial, phase):
    response = runtime._adb(
        serial,
        'shell',
        'am',
        'instrument',
        '-w',
        '-e',
        'phase',
        phase,
        '-e',
        'alarms',
        'true',
        '-e',
        'brain',
        'true' if BRAIN else 'false',
        TEST,
        timeout=180,
    )
    output = response.stdout
    Path('/work/instrumentation-' + phase + '.txt').write_text(output)
    if 'INSTRUMENTATION_CODE: -1' not in output or '"passed"' not in output.replace('\\"', '"'):
        raise RuntimeError('Native-alarm instrumentation failed: ' + output[:12000])
    match = re.search(r'^INSTRUMENTATION_RESULT: result=(.+)$', output, re.MULTILINE)
    if not match:
        raise RuntimeError('Native-alarm instrumentation result missing')
    result = json.loads(match.group(1))
    if result.get('status') != 'passed' or result.get('phase') != phase:
        raise RuntimeError('Native-alarm fixture result invalid')
    return result


def _pending_calendar_alarms(serial, capture=None):
    output = runtime._adb(serial, 'shell', 'dumpsys', 'alarm', timeout=20).stdout
    headers = list(PENDING_ALARM_HEADER.finditer(output))
    if not headers:
        raise RuntimeError('AlarmManager pending-batches section missing from dumpsys output')
    start = headers[-1].end()
    end = PENDING_ALARM_END.search(output, start)
    if end is None:
        raise RuntimeError('AlarmManager pending-batches section end missing from dumpsys output')
    section = output[start : end.start()]
    if capture is not None:
        capture.write_text(section)
    # Older Android dumps print the PendingIntent URI. Newer AlarmManager
    # dumps redact it, but retain an app-owned Alarm block with its tag/time.
    result = {int(match.group(1)) for match in CALENDAR_ALARM_URI.finditer(section)}
    entries = list(ALARM_ENTRY_HEADER.finditer(section))
    for index, entry in enumerate(entries):
        end = entries[index + 1].start() if index + 1 < len(entries) else len(section)
        block = section[entry.start() : end]
        if PACKAGE not in entry.group(0) or not CALENDAR_ALARM_TAG.search(block):
            continue
        instant = ALARM_ORIG_WHEN.search(entry.group(0))
        if instant:
            result.add(int(instant.group(1)))
    return result


def _wait_for_calendar_alarms(serial, expected, timeout, capture=None):
    deadline = time.monotonic() + timeout
    latest = set()
    while time.monotonic() < deadline:
        latest = _pending_calendar_alarms(serial, capture)
        if latest == expected:
            return latest
        time.sleep(2)
    raise TimeoutError('Calendar alarm registrations did not converge: ' + json.dumps(sorted(latest)))


def native_alarm_acceptance(serial):
    """Exercise native Android alarm delivery using only synthetic local events."""
    runtime._adb(serial, 'shell', 'pm', 'grant', PACKAGE, 'android.permission.POST_NOTIFICATIONS', timeout=20)
    prepared = _alarm_instrument(serial, 'alarm-prepare')
    # Erinnerungen are on by default; a switch that was off must have been turned on with a real tap.
    if prepared.get('reminderSwitchOn') is not True and prepared.get('nativeUiTapped') is not True:
        raise RuntimeError('Reminder activation did not use the native UI tap')
    if prepared.get('reminderSwitchInSettings') is not True:
        raise RuntimeError('The reminder switch is not in Einstellungen → Benachrichtigungen')
    alarm_at = prepared.get('alarmAtEpochMs')
    cancel_at = prepared.get('cancelAtEpochMs')
    if (
        not isinstance(alarm_at, int)
        or not isinstance(cancel_at, int)
        or alarm_at <= int(time.time() * 1000) + 60000
        or cancel_at <= alarm_at
    ):
        raise RuntimeError('Synthetic calendar alarm timestamps are invalid')

    captured_pending = Path('/work/calendar-alarm-pending.txt') if INSIDE else None
    scheduled = _wait_for_calendar_alarms(serial, {alarm_at, cancel_at}, 45, captured_pending)
    cancelled = _alarm_instrument(serial, 'alarm-cancel')
    if cancelled.get('cancelRequested') is not True:
        raise RuntimeError('Synthetic calendar alarm deletion was not confirmed')
    remaining = _wait_for_calendar_alarms(serial, {alarm_at}, 40, captured_pending)

    runtime._adb(serial, 'shell', 'input', 'keyevent', '3', timeout=10)
    activity_dump = runtime._adb(serial, 'shell', 'dumpsys', 'activity', 'activities', timeout=20).stdout
    resumed = [
        line.strip()
        for line in activity_dump.splitlines()
        if ('mResumedActivity' in line or 'topResumedActivity' in line)
    ]
    if not resumed or any(PACKAGE in line for line in resumed):
        raise RuntimeError('Home key did not background MyAI: ' + '\n'.join(resumed[:4]))

    # Exact where Android allows it (USE_EXACT_ALARM); without it setAndAllowWhileIdle is inexact
    # (dumpsys showed a roughly 110-second window on the pinned emulator). Allow bounded OS delay.
    due_deadline = alarm_at / 1000 + 180
    notification = ''
    while time.time() < due_deadline:
        notification = runtime._adb(serial, 'shell', 'dumpsys', 'notification', '--noredact', timeout=20).stdout
        if (
            # After unlocking the title and time show; the lock screen keeps the neutral public version.
            'Synthetischer Android Alarm um ' in notification and 'pkg=' + PACKAGE in notification
        ):
            break
        time.sleep(3)
    else:
        raise TimeoutError('Native calendar notification was not delivered after alarm time')

    return {
        'synthetic_event_created': True,
        'native_ui_navigation_tapped': prepared.get('nativeUiTapped') is True,
        'reminder_switch_was_on': prepared.get('reminderSwitchOn') is True,
        'reminder_switch_in_settings': True,
        'viewport_css_px': prepared.get('viewport'),
        'native_tap_screen_point_px': prepared.get('nativeTapScreenPoint'),
        'native_unlock_prompt_handled': prepared.get('nativeUnlockPromptHandled'),
        'registered_alarm_instants_epoch_ms': sorted(scheduled),
        'deleted_event_alarm_removed': sorted(remaining) == [alarm_at],
        'app_backgrounded_with_home': True,
        'notification_delivered': True,
        'notification_text_starts': 'Synthetischer Android Alarm um ',
    }


def mixed_sync_after_boot():
    from mixed_sync_fixture import PORT as sync_port, bridge, start_desktop

    serial = base.SERIAL
    stabilization = runtime.settle_boot(serial)
    runtime._adb(serial, 'install', '/opt/app.apk', timeout=120)
    runtime._adb(serial, 'install', '/opt/acceptance.apk', timeout=120)
    installed = verify_installed_apk(serial, Path('/opt/app.apk'))

    def reverse(port):
        runtime._adb(serial, 'reverse', f'tcp:{port}', f'tcp:{port}', timeout=20)

    reverse(sync_port)
    release = Path(os.environ['MYAI_SYNC_DESKTOP'])
    with (
        start_desktop(
            release,
            reverse,
            contacts=DESKTOP_CONTACTS,
            note_images=DESKTOP_NOTE_IMAGES,
            calendars=DESKTOP_CALENDARS,
            web_sources=DESKTOP_WEB_SOURCES,
            document_proposals=DESKTOP_DOCUMENT_PROPOSALS,
            document_conflicts=DESKTOP_DOCUMENT_CONFLICTS,
        ) as desktop,
        bridge(desktop) as evidence,
    ):
        output = runtime._adb(
            serial,
            'shell',
            'am',
            'instrument',
            '-w',
            '-e',
            'phase',
            'first',
            '-e',
            'brain',
            'true',
            '-e',
            'desktopSync',
            'true',
            '-e',
            'desktopContacts',
            str(DESKTOP_CONTACTS).lower(),
            '-e',
            'desktopNoteImages',
            str(DESKTOP_NOTE_IMAGES).lower(),
            '-e',
            'desktopCalendarCatalog',
            str(DESKTOP_CALENDARS).lower(),
            '-e',
            'desktopWebSources',
            str(DESKTOP_WEB_SOURCES).lower(),
            '-e',
            'desktopDocumentProposals',
            str(DESKTOP_DOCUMENT_PROPOSALS).lower(),
            '-e',
            'desktopDocumentConflicts',
            str(DESKTOP_DOCUMENT_CONFLICTS).lower(),
            TEST,
            timeout=420,
        ).stdout
        Path('/work/instrumentation-sync.txt').write_text(output)
        match = re.search(r'^INSTRUMENTATION_RESULT: result=(.+)$', output, re.M)
        if 'INSTRUMENTATION_CODE: -1' not in output or match is None:
            return {'status': 'failed', 'error': output[-4000:], 'desktop_steps': evidence}
        response = json.loads(match[1])
        if response.get('status') != 'passed' or not evidence.get('initial') or not evidence.get('automatic'):
            raise RuntimeError('Incomplete direct sync evidence')
    return {
        'status': 'passed',
        'boot_stabilization': stabilization,
        'installed_android_sha256': installed,
        'desktop_manifest_sha256': digest(release / 'DESKTOP-RELEASE.json'),
        'desktop_version': release.name,
        'round_trip': response,
        'desktop_steps': evidence,
    }


def after_boot():
    if DESKTOP_SYNC:
        return mixed_sync_after_boot()
    serial = base.SERIAL
    server = HTTPServer(('127.0.0.1', PORT), Fixture)
    Fixture.requests = []
    Fixture.mcp_calls = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    result = {'status': 'failed'}
    try:
        result['boot_stabilization'] = runtime.settle_boot(serial)
        runtime._adb(serial, 'install', '/opt/previous.apk' if UPGRADE else '/opt/app.apk', timeout=120)
        runtime._adb(serial, 'install', '/opt/acceptance.apk', timeout=120)
        if LOCAL_MODEL_NATIVE:
            verify_installed_apk(serial, Path('/opt/app.apk'))
            probe = runtime._adb(
                serial, 'shell', 'am', 'instrument', '-w', '-e', 'phase', 'local-model-native', TEST, timeout=180
            ).stdout
            Path('/work/instrumentation-local-model-native.txt').write_text(probe)
            match = re.search(r'^INSTRUMENTATION_RESULT: result=(.+)$', probe, re.MULTILINE)
            if 'INSTRUMENTATION_CODE: -1' not in probe or not match:
                raise RuntimeError('Native local model instrumentation failed: ' + probe[:12000])
            model_result = json.loads(match.group(1))
            if (
                model_result.get('status') != 'passed'
                or model_result.get('phase') != 'local-model-native'
                or model_result.get('cancelled') is not True
                or not isinstance(model_result.get('generatedBytes'), int)
                or model_result['generatedBytes'] < 1
                or model_result.get('fixtureSha256')
                != '270cba1bd5109f42d03350f60406024560464db173c0e387d91f0426d3bd256d'
            ):
                raise RuntimeError('Invalid native local model result')
            result['local_model_native'] = model_result
        runtime._adb(serial, 'reverse', f'tcp:{PORT}', f'tcp:{PORT}', timeout=20)
        runs = []
        for phase in ('seed' if UPGRADE else 'first', 'reopen'):
            if phase == 'reopen':
                runtime._adb(serial, 'shell', 'am', 'force-stop', PACKAGE, timeout=20)
                if DEV_RELOAD:
                    # The same transfer as tools/android/dev_sync.py: files first, the manifest last.
                    transfer = '/data/local/tmp/myai-dev-sync'
                    runtime._adb(serial, 'shell', 'mkdir', '-p', transfer, timeout=20)
                    staged = [f'/work/dev-source/{name}' for name in ('myai', 'licenses')]
                    runtime._adb(serial, 'push', *staged, transfer + '/', timeout=300)
                    runtime._adb(serial, 'push', '/work/dev-source/manifest.json', transfer + '/', timeout=20)
                    runtime._adb(
                        serial,
                        'shell',
                        f'cd {transfer} && tar -cf - myai licenses | run-as {PACKAGE} sh -c '
                        "'mkdir -p files/dev-source && tar -xf - -C files/dev-source'"
                        f' && cat {transfer}/manifest.json | run-as {PACKAGE} sh -c '
                        "'cat > files/dev-source/manifest.json.new && mv files/dev-source/manifest.json.new "
                        "files/dev-source/manifest.json'",
                        timeout=120,
                    )
                if UPGRADE:
                    runtime._adb(serial, 'install', '-r', '/opt/app.apk', timeout=120)
            if phase == 'reopen':
                # On upgrade runs, check the current candidate after replacing the seed APK.
                package_info = runtime._adb(serial, 'shell', 'dumpsys', 'package', PACKAGE, timeout=30).stdout
                declared = 'android.permission.RECORD_AUDIO' in package_info
                audio_settings = 'android.permission.MODIFY_AUDIO_SETTINGS' in package_info
                bluetooth_connect = 'android.permission.BLUETOOTH_CONNECT' in package_info
                if declared != VOICE or audio_settings != VOICE or bluetooth_connect != VOICE:
                    raise RuntimeError('Unexpected audio permission declarations in current APK')
                result['microphone_permission_declared'] = declared
                result['audio_settings_permission_declared'] = audio_settings
                result['bluetooth_connect_permission_declared'] = bluetooth_connect
                notifications_declared = 'android.permission.POST_NOTIFICATIONS' in package_info
                if ALARMS and not notifications_declared:
                    raise RuntimeError('Current APK does not declare POST_NOTIFICATIONS')
                result['notification_permission_declared'] = notifications_declared
            installed = Path('/opt/previous.apk' if phase == 'seed' else '/opt/app.apk')
            drive_packaged = google_drive_packaged(installed)
            response = runtime._adb(
                serial,
                'shell',
                'am',
                'instrument',
                '-w',
                '-e',
                'phase',
                phase,
                '-e',
                'emulatorNavBar',
                'true',
                '-e',
                'voice',
                'true' if VOICE else 'false',
                '-e',
                'brain',
                'true' if BRAIN else 'false',
                '-e',
                'caldav',
                'true' if CALDAV else 'false',
                '-e',
                'microsoftCalendar',
                'true' if MICROSOFT_CALENDAR else 'false',
                '-e',
                'microsoftMail',
                'true' if MICROSOFT_MAIL else 'false',
                '-e',
                'googleCalendarUnavailable',
                'true' if GOOGLE_CALENDAR else 'false',
                '-e',
                'googleDriveUnavailable',
                'true' if GOOGLE_DRIVE else 'false',
                '-e',
                'googleDrivePackaged',
                'true' if drive_packaged else 'false',
                '-e',
                'googleMailUnavailable',
                'true' if GOOGLE_MAIL else 'false',
                '-e',
                'localModelSetup',
                'true' if LOCAL_MODEL_NATIVE and phase == 'first' else 'false',
                '-e',
                'mailRuleForeground',
                'true' if MAIL_RULE_FOREGROUND and phase in ('first', 'reopen') else 'false',
                '-e',
                'documents',
                'true' if DOCUMENTS else 'false',
                '-e',
                'managedMcp',
                'true' if MANAGED_MCP and phase == 'first' else 'false',
                '-e',
                'memoryRecall',
                'true' if MEMORY_RECALL and phase == 'first' else 'false',
                '-e',
                'meaningSearch',
                'true' if MEANING_SEARCH and phase == 'first' else 'false',
                '-e',
                'devReload',
                'true' if DEV_RELOAD and phase == 'reopen' else 'false',
                '-e',
                'editorRecovery',
                'true' if EDITOR_RECOVERY and phase == 'reopen' else 'false',
                '-e',
                'rendererRecovery',
                'true' if RENDERER_RECOVERY and phase == 'reopen' else 'false',
                '-e',
                'gallery',
                'true' if GALLERY and UPGRADE and phase == 'reopen' else 'false',
                '-e',
                'gallerySave',
                'true' if GALLERY_SAVE and UPGRADE and phase == 'reopen' else 'false',
                '-e',
                'gallerySaveDetail',
                'true' if GALLERY_SAVE_DETAIL and UPGRADE and phase == 'reopen' else 'false',
                '-e',
                'saveAll',
                'true' if SAVE_ALL and phase == 'first' else 'false',
                '-e',
                'verifyUpdate',
                'true' if UPGRADE else 'false',
                TEST,
                timeout=900,
            )
            output = response.stdout
            Path('/work/instrumentation-' + phase + '.txt').write_text(output)
            if 'INSTRUMENTATION_CODE: -1' not in output or '"passed"' not in output.replace('\\"', '"'):
                raise RuntimeError('Instrumentation failed: ' + output[:12000])
            match = re.search(r'^INSTRUMENTATION_RESULT: result=(.+)$', output, re.MULTILINE)
            if not match:
                raise RuntimeError('Instrumentation result missing')
            data = json.loads(match.group(1))
            if data.get('status') != 'passed' or data.get('phase') != phase:
                raise RuntimeError('Invalid fixture result')
            if phase == 'first' and data.get('recreated') is not True:
                raise RuntimeError('Activity recreation missing')
            if MICROSOFT_CALENDAR and phase == 'first' and data.get('microsoftCalendarNativeReturn') is not True:
                raise RuntimeError('Missing Microsoft Calendar browser return evidence')
            if MICROSOFT_MAIL and phase == 'first' and data.get('microsoftMailNativeReturn') is not True:
                raise RuntimeError('Missing Microsoft Outlook browser return evidence')
            if GOOGLE_CALENDAR and phase == 'first' and data.get('googleCalendarUnavailable') is not True:
                raise RuntimeError('Missing Google Play services fallback evidence')
            if GOOGLE_DRIVE and phase == 'first' and data.get('googleDriveUnavailable') is not True:
                raise RuntimeError('Missing Google Drive Play services fallback evidence')
            if GOOGLE_MAIL and phase == 'first' and data.get('googleMailUnavailable') is not True:
                raise RuntimeError('Missing Gmail Play services fallback evidence')
            if LOCAL_MODEL_NATIVE and phase == 'first' and data.get('localModelSetup') is not True:
                raise RuntimeError('Missing initial device model setup evidence')
            if (
                MAIL_RULE_FOREGROUND
                and phase in ('first', 'reopen')
                and data.get('mailRuleForeground')
                != {
                    'initial': True,
                    'paused': False,
                    'resumed': True,
                    'nativePause': True,
                    'nativeResume': True,
                    'audioForegroundSignal': True,
                }
            ):
                raise RuntimeError('Missing native mail rule foreground lifecycle evidence')
            if (
                MANAGED_MCP
                and phase == 'first'
                and (data.get('managedMcp') is not True or Fixture.mcp_calls != ['echo'])
            ):
                raise RuntimeError('Missing exact single Android MCP tool execution evidence')
            if MEMORY_RECALL and phase == 'first' and data.get('memoryRecall') is not True:
                raise RuntimeError('Missing selected Android memory in model input')
            if MEANING_SEARCH and phase == 'first' and data.get('meaningSearch') is not True:
                raise RuntimeError('Android meaning search did not find the paraphrased memory')
            if DEV_RELOAD and phase == 'reopen' and data.get('devReload') is not True:
                raise RuntimeError('The app did not run the synced development sources')
            if phase in ('first', 'reopen') and data.get('nativeBackSearch') != {
                'searchFoundChat': True,
                'searchClosed': True,
                'historyReturned': True,
            }:
                raise RuntimeError('Android Back search/history evidence missing')
            if UPGRADE:
                data['installed_apk_sha256'] = verify_installed_apk(serial, installed)
                verify_unpacked_sources(installed, data)
            runs.append(data)
        if any(runs[0].get(key) != runs[1].get(key) for key in ('origin', 'session')):
            raise RuntimeError('Restart changed origin or session')
        if not all(run.get('localOrganizer') is True for run in runs):
            raise RuntimeError('Missing local organizer evidence')
        if not all(run.get('calendarChat') is True for run in runs):
            raise RuntimeError('Missing calendar chat evidence')
        if DOCUMENTS and (runs[0].get('documentPending') is not True or runs[1].get('documentCompleted') is not True):
            raise RuntimeError('Missing document collaboration evidence')
        if DOCUMENTS and runs[1].get('chatAttachmentReopened') is not True:
            raise RuntimeError('Missing saved chat attachment evidence')
        if DOCUMENTS and runs[1].get('documentImageRestored') is not True:
            raise RuntimeError('Missing historical document image evidence')
        if EDITOR_RECOVERY and runs[1].get('editorRecovery') is not True:
            raise RuntimeError('Missing device-local editor recovery evidence')
        if RENDERER_RECOVERY and runs[1].get('rendererRecovery') is not True:
            raise RuntimeError('Missing Android renderer recovery evidence')
        if CALDAV and not all(
            run.get('caldavFormAndPrivateTargetGuard') is True for run in runs if run['phase'] != 'seed'
        ):
            raise RuntimeError('Missing Android CalDAV form and address guard evidence')
        if GALLERY:
            gallery_result = runs[1].get('gallery') if UPGRADE else None
            if not isinstance(gallery_result, dict) or not all(
                gallery_result.get(key) is True
                for key in (
                    'albumCreated',
                    'imageUploaded',
                    'galleryViewVisible',
                    'imageLoaded',
                    'imageBytesMatch',
                    'imageDeleted',
                )
            ):
                raise RuntimeError('Missing synthetic Gallery image acceptance on upgrade candidate reopen')
            result['gallery_upgrade_probe'] = gallery_result
            if GALLERY_SAVE:
                save = runs[1].get('gallerySave')
                if (
                    not isinstance(save, dict)
                    or save.get('createDocumentReceiverInvoked') is not True
                    or save.get('saveTapped') is not True
                    or save.get('pickerPackage') not in {'com.google.android.documentsui', 'com.android.documentsui'}
                ):
                    raise RuntimeError(
                        'ACTION_CREATE_DOCUMENT receiver was not invoked and completed through DocumentsUI Downloads'
                    )
                expected_entry_point = 'photo_detail' if GALLERY_SAVE_DETAIL else 'card'
                if save.get('entryPoint') != expected_entry_point:
                    raise RuntimeError('Gallery save acceptance used the wrong Download entry point')
                filename = save.get('filename', '')
                if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,122}\.png', filename):
                    raise RuntimeError('Synthetic gallery save filename is invalid')
                saved_path = '/sdcard/Download/' + filename
                expected = '9a9c85d5bec9bdc6fa7f84765fe2452bb92e1f11b6b33aaba6ba0146cc584b31'
                actual = []
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    response = runtime._adb(serial, 'shell', 'sha256sum', saved_path, timeout=20, check=False)
                    actual = response.stdout.split()
                    if response.returncode == 0 and actual and actual[0].lower() == expected:
                        break
                    time.sleep(0.5)
                if len(actual) < 1 or actual[0].lower() != expected:
                    raise RuntimeError('Saved Downloads PNG bytes differ from fixture: ' + repr(actual[:2]))
                runtime._adb(serial, 'shell', 'rm', '-f', saved_path, timeout=20)
                removed = runtime._adb(serial, 'shell', 'test', '!', '-e', saved_path, timeout=20, check=False)
                if removed.returncode != 0:
                    raise RuntimeError('Synthetic gallery PNG could not be removed after byte verification')
                result['gallery_save_acceptance'] = {
                    'action_create_document_receiver_invoked': True,
                    'receiver': save['pickerPackage'],
                    'downloads_selected': True,
                    'save_tapped': True,
                    'entry_point': expected_entry_point,
                    'filename': filename,
                    'expected_sha256': expected,
                    'saved_file_sha256': actual[0].lower(),
                    'fixture_file_removed_after_verification': removed.returncode == 0,
                }
        if SAVE_ALL:
            # Ablage F: „Alle Dateien speichern“ tapped twice; the files in Documents/MyAI as the shell sees them.
            save = next((run.get('saveAllNative') for run in runs if run.get('phase') == 'first'), None)
            if (
                not isinstance(save, dict)
                or save.get('written') is not True
                or save.get('overwritten') is not True
                or save.get('projectFiles') != ['kasse.csv']
                or save.get('screenshot') is not True
            ):
                raise RuntimeError('Missing Documents/MyAI save-all evidence: ' + json.dumps(save)[:2000])
            listed = runtime._adb(serial, 'shell', 'ls', '-lR', '/sdcard/Documents/MyAI', timeout=20, check=False)
            Path('/work/save-all-files.txt').write_text(listed.stdout)
            if 'kasse.csv' not in listed.stdout or 'Einkaufsliste.html' not in listed.stdout:
                raise RuntimeError('Documents/MyAI does not show the saved files: ' + listed.stdout[-2000:])
            screen = subprocess.run(
                ['/opt/platform-tools/adb', '-P', base.PORT, '-s', serial, 'exec-out', 'cat',
                 '/sdcard/Android/data/' + PACKAGE + '/files/save-all.png'],
                capture_output=True, timeout=30, check=False,
            )  # fmt: skip
            if not screen.stdout.startswith(b'\x89PNG\r\n\x1a\n'):
                raise RuntimeError('Save-all screenshot missing')
            Path('/work/save-all-screen.png').write_bytes(screen.stdout)
            result['save_all_acceptance'] = {**save, 'shell_listing': listed.stdout[-4000:]}
        if (
            not isinstance(runs[0].get('pid'), int)
            or not isinstance(runs[1].get('pid'), int)
            or runs[0]['pid'] == runs[1]['pid']
        ):
            raise RuntimeError('No distinct process after force-stop')
        if len(Fixture.requests) < (3 if VOICE and not UPGRADE else 1):
            raise RuntimeError('Missing synthetic model HTTP requests')
        if UPGRADE:
            if runs[0]['installed_apk_sha256'] == runs[1]['installed_apk_sha256']:
                raise RuntimeError('Expected the update to install a different APK')
            result['update_retained_profile'] = True
        if BRAIN:
            if not (
                all(run.get('nativeUnlock') is True for run in runs) and runs[1].get('wrongPasswordRejected') is True
            ):
                raise RuntimeError('Incomplete native password acceptance')
            if runs[1].get('protectedDatabaseHeader') is not True:
                raise RuntimeError('App database is not in the protected format')
            result['protected_database_header'] = True
        if VOICE and not UPGRADE:
            evidence = runs[0].get('voice') or {}
            if not (
                runs[0].get('localDictation') is True
                and evidence.get('recognized') is True
                and evidence.get('injectedMediaStream') is True
                and evidence.get('playbackStopped') is True
                and evidence.get('dialogSentOnPause') is True
                and evidence.get('uiPlaybackStarted', 0) > 0
                and evidence.get('uiPlaybackEnded', 0) > 0
            ):
                raise RuntimeError('Incomplete voice evidence')
            native = runtime._adb(serial, 'logcat', '-d', '-s', 'sherpa-onnx:*', timeout=15, check=False)
            config = re.search(
                r'OfflineTtsVitsModelConfig\(model="([^"]+)"[^)]+?'
                r'noise_scale=([\d.eE+-]+), noise_scale_w=([\d.eE+-]+), length_scale=([\d.eE+-]+)\)',
                native.stdout,
            )
            if config:
                result['native_synthesis_config'] = {
                    'model': Path(config[1]).name,
                    'noise_scale': float(config[2]),
                    'noise_w': float(config[3]),
                    'length_scale': float(config[4]),
                }
        if ALARMS:
            result['native_calendar_alarms'] = native_alarm_acceptance(serial)
        result.update(status='passed', runs=runs, synthetic_http_requests=Fixture.requests)
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
        if isinstance(exc, subprocess.CalledProcessError):
            result['command_stdout'] = (exc.stdout or '')[-6000:]
            result['command_stderr'] = (exc.stderr or '')[-6000:]
        if BRAIN:
            try:
                status = runtime._adb(
                    serial,
                    'shell',
                    'run-as',
                    PACKAGE,
                    'cat',
                    'files/myai-data/.host/status.json',
                    timeout=10,
                    check=False,
                )
                if status.returncode == 0:
                    result['local_host_status'] = json.loads(status.stdout)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        if VOICE or BRAIN or ALARMS:
            # The VM holds only this run's synthetic input. Keep native errors
            # from the speech runtime alongside the WebView failure stage.
            try:
                logs = runtime._adb(
                    serial,
                    'logcat',
                    '-d',
                    '-s',
                    'python:*',
                    'AndroidRuntime:*',
                    'sherpa-onnx:*',
                    'chromium:W',
                    'libc:F',
                    'MyAIProbe:I',
                    # Why the app left the screen: which Activity came to front, and kills for want of memory.
                    'ActivityManager:I',
                    'ActivityTaskManager:I',
                    'lowmemorykiller:*',
                    'lmkd:*',
                    timeout=15,
                    check=False,
                )
                log_name = 'voice-logcat.txt' if VOICE else ('brain-logcat.txt' if BRAIN else 'alarm-logcat.txt')
                Path('/work', log_name).write_text(logs.stdout[-24000:])
            except (OSError, subprocess.SubprocessError):
                pass
        try:
            screenshot = subprocess.run(
                ['/opt/platform-tools/adb', '-P', base.PORT, '-s', serial, 'exec-out', 'screencap', '-p'],
                capture_output=True,
                timeout=20,
                check=True,
            )
            if screenshot.stdout.startswith(b'\x89PNG\r\n\x1a\n'):
                Path('/work/failure-screen.png').write_bytes(screenshot.stdout)
        except (OSError, subprocess.SubprocessError):
            pass
        result.update(error_type=type(exc).__name__, error=str(exc)[:12000])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    return result


def desktop_mounts(folder, manifest_sha):
    sys.path.insert(0, str(ROOT / 'tools'))
    from install_desktop_release import checked_payload, manifest_files

    folder = base.no_symlinks(folder).resolve(strict=True)
    if digest(folder / 'DESKTOP-RELEASE.json') != manifest_sha:
        raise ValueError('Desktop manifest SHA-256 mismatch')
    version, files, _ = manifest_files(folder)
    if folder.name != str(version) or folder.parent.name != 'releases':
        raise ValueError('Select an installed release directory under releases/')
    for name, expected in files.items():
        checked_payload(folder, name, expected)
    python = folder / '.venv/bin/python'
    prefix, runtime = map(
        Path,
        subprocess.check_output(
            [str(python), '-I', '-B', '-c', 'import sys; print(sys.base_prefix); print(sys._base_executable)'],
            text=True,
            timeout=10,
        ).splitlines(),
    )
    prefix = prefix.resolve(strict=True)
    dest = f'/work/desktop/releases/{version}'
    result = [
        '--ro-bind',
        str(folder),
        dest,
        '--ro-bind',
        str(ROOT / 'tools/android/mixed_sync_fixture.py'),
        '/opt/mixed_sync_fixture.py',
    ]
    if not prefix.is_relative_to('/usr'):
        if not runtime.resolve(strict=True).is_relative_to(prefix / 'bin') or len(prefix.parts) < 4:
            raise ValueError('Unexpected desktop Python runtime prefix')
        result.extend(['--ro-bind', str(prefix), str(prefix)])
    return result, dest


def run(
    apk,
    apk_sha,
    test_apk,
    test_sha,
    voice=False,
    brain=False,
    previous=None,
    caldav=False,
    documents=False,
    scratch_root=None,
    alarms=False,
    gallery=False,
    gallery_save=False,
    gallery_save_detail=False,
    editor_recovery=False,
    save_all=False,
    renderer_recovery=False,
    microsoft_calendar=False,
    google_calendar=False,
    google_drive=False,
    microsoft_mail=False,
    google_mail=False,
    mail_rule_foreground=False,
    local_model_native=False,
    desktop_release=None,
    desktop_manifest_sha=None,
    desktop_contacts=False,
    desktop_note_images=False,
    desktop_calendars=False,
    desktop_web_sources=False,
    desktop_document_proposals=False,
    desktop_document_conflicts=False,
    managed_mcp=False,
    memory_recall=False,
    meaning_search=False,
    dev_reload=False,
):
    packages = [(apk, apk_sha, 'app.apk'), (test_apk, test_sha, 'acceptance.apk')]
    if previous:
        packages.append((*previous, 'previous.apk'))
    sources = [(base.no_symlinks(Path(path)).resolve(strict=True), sha, name) for path, sha, name in packages]
    for path, sha, _ in sources:
        if len(sha) != 64 or digest(path) != sha:
            raise ValueError('APK SHA-256 mismatch')
    build_tools = ROOT / '.work/android/core-build/sdk/build-tools/35.0.0'
    connections = packaged_callback_checks(
        build_tools,
        apk,
        microsoft_calendar=microsoft_calendar,
        microsoft_mail=microsoft_mail,
        google_calendar=google_calendar,
        google_drive=google_drive,
        google_mail=google_mail,
    )
    if not previous and desktop_release is None:
        microsoft_calendar = bool(connections['microsoft_calendar_client_id'])
        microsoft_mail = bool(connections['microsoft_mail_client_id']) and not connections['google_mail']
    signer = build_tools / 'apksigner'
    certs = []
    for path, _, _ in sources:
        output = subprocess.run(
            [str(signer), 'verify', '--print-certs', str(path)], check=True, capture_output=True, text=True, timeout=30
        ).stdout
        matches = re.findall(r'Signer #\d+ certificate SHA-256 digest: ([0-9a-fA-F]+)', output)
        if len(matches) != 1:
            raise ValueError('Expected exactly one APK signer')
        certs.append(matches[0].lower())
    if len(set(certs)) != 1:
        raise ValueError('Test and product APK signer mismatch')
    resources = base.host_resources()
    inputs = base.verify_inputs()
    work_base = (
        validate_scratch_root(scratch_root) if scratch_root is not None else base.CORE / 'app-acceptance-emulator-runs'
    )
    work = base.prepare_work(work_base)
    if dev_reload:
        stage_dev_source(work / 'dev-source')
    for source, sha, name in sources:
        dest = work / name
        with source.open('rb') as src, dest.open('xb') as dst:
            shutil.copyfileobj(src, dst)
        if digest(dest) != sha:
            raise ValueError('Copied APK SHA-256 mismatch')
        dest.chmod(0o444)
    cmd = base.bwrap_command(work)
    old = ['--ro-bind', str(Path(base.__file__).resolve()), '/opt/controller.py']
    pos = next(i for i in range(len(cmd)) if cmd[i : i + len(old)] == old)
    bindings = [
        '--ro-bind',
        str(Path(base.__file__).resolve()),
        '/opt/emulator_probe.py',
        '--ro-bind',
        str(Path(runtime.__file__).resolve()),
        '/opt/runtime_emulator_probe.py',
        '--ro-bind',
        str(Path(__file__).resolve()),
        '/opt/check_app.py',
        '--ro-bind',
        str(Path(__file__).with_name('verify_release.py').resolve()),
        '/opt/verify_release.py',
    ]
    for _, _, name in sources:
        bindings.extend(['--ro-bind', str(work / name), '/opt/' + name])
    cmd[pos : pos + len(old)] = bindings
    if desktop_release is not None:
        mounts, dest = desktop_mounts(desktop_release, desktop_manifest_sha)
        index = cmd.index('--clearenv') + 1
        cmd[index:index] = mounts + ['--setenv', 'MYAI_SYNC_DESKTOP', dest]
    cmd[-4:] = (
        ['/usr/bin/python3', '-B', '/opt/check_app.py', '--inside']
        + (['--voice'] if voice else [])
        + (['--brain'] if brain else [])
        + (['--upgrade'] if previous else [])
        + (['--caldav'] if caldav else [])
        + (['--microsoft-calendar-callback'] if microsoft_calendar else [])
        + (['--microsoft-mail-callback'] if microsoft_mail else [])
        + (['--google-calendar-unavailable'] if google_calendar else [])
        + (['--google-drive-unavailable'] if google_drive else [])
        + (['--google-mail-unavailable'] if google_mail else [])
        + (['--mail-rule-foreground'] if mail_rule_foreground else [])
        + (['--local-model-native'] if local_model_native else [])
        + (['--desktop-sync-inside'] if desktop_release is not None else [])
        + (['--desktop-contacts'] if desktop_contacts else [])
        + (['--desktop-note-images'] if desktop_note_images else [])
        + (['--desktop-calendar-catalog'] if desktop_calendars else [])
        + (['--desktop-web-sources'] if desktop_web_sources else [])
        + (['--desktop-document-proposals'] if desktop_document_proposals else [])
        + (['--desktop-document-conflicts'] if desktop_document_conflicts else [])
        + (['--managed-mcp'] if managed_mcp else [])
        + (['--memory-recall'] if memory_recall else [])
        + (['--meaning-search'] if meaning_search else [])
        + (['--dev-reload'] if dev_reload else [])
        + (['--documents'] if documents else [])
        + (['--calendar-alarms'] if alarms else [])
        + (['--editor-recovery'] if editor_recovery else [])
        + (['--renderer-recovery'] if renderer_recovery else [])
        + (['--gallery'] if gallery else [])
        + (['--gallery-save'] if gallery_save else [])
        + (['--gallery-save-detail'] if gallery_save_detail else [])
        + (['--save-all'] if save_all else [])
    )
    process = subprocess.run(cmd, capture_output=True, text=True, timeout=2000, env={'PATH': '/usr/bin:/bin'})
    try:
        guest = json.loads(process.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        guest = {'error': 'no JSON result', 'stderr': process.stderr[-4000:]}
    passed = process.returncode == 0 and guest.get('runtime_probe', {}).get('status') == 'passed'
    result = {
        'status': 'passed' if passed else 'failed',
        'apk_sha256': apk_sha,
        'test_apk_sha256': test_sha,
        'previous_apk_sha256': previous[1] if previous else None,
        'voice_mode': voice,
        'protected_profile': brain,
        'signer_sha256': certs[0],
        'inputs': inputs,
        'caldav_form': caldav,
        'microsoft_calendar_callback': microsoft_calendar,
        'google_calendar_unavailable': google_calendar,
        'microsoft_mail_callback': microsoft_mail,
        'google_drive_unavailable': google_drive,
        'google_mail_unavailable': google_mail,
        'mail_rule_foreground': mail_rule_foreground,
        'local_model_native': local_model_native,
        'android_linux_desktop_sync': desktop_release is not None,
        'android_linux_contacts_sync': desktop_contacts,
        'android_linux_note_image_sync': desktop_note_images,
        'android_linux_calendar_catalog_sync': desktop_calendars,
        'android_linux_web_source_sync': desktop_web_sources,
        'android_linux_document_proposal_sync': desktop_document_proposals,
        'android_linux_document_conflict_sync': desktop_document_conflicts,
        'managed_mcp': managed_mcp,
        'memory_recall': memory_recall,
        'meaning_search': meaning_search,
        'documents': documents,
        'editor_recovery': editor_recovery,
        'renderer_recovery': renderer_recovery,
        'calendar_alarms': alarms,
        'gallery': gallery,
        'gallery_save': gallery_save,
        'gallery_save_detail': gallery_save_detail,
        'save_all': save_all,
        'resources': resources,
        'guest': guest,
        'limits': (
            'Synthetic x86_64 VM and installed Linux desktop. ADB carries loopback TCP; physical Wi-Fi, discovery and real device acceptance are separate.'
            if desktop_release is not None
            else 'Synthetic x86_64 VM only; no real cloud, physical device, ARM64, physical microphone or audible listening. Provider setup uses the visible WebView dialog.'
        ),
    }
    (work / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if passed else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--voice', action='store_true', help='Exercise synthetic local voice on a voice-enabled APK')
    parser.add_argument(
        '--brain', action='store_true', help='Exercise Android protected-profile creation and reopening'
    )
    parser.add_argument('--documents', action='store_true', help='Exercise document proposals, restore and drafts')
    parser.add_argument(
        '--editor-recovery', action='store_true', help='Exercise review and saving of device-local editor snapshots'
    )
    parser.add_argument(
        '--renderer-recovery',
        action='store_true',
        help='End the isolated WebView renderer and reopen through the native UI',
    )
    parser.add_argument(
        '--caldav', action='store_true', help='Exercise the Android CalDAV form and private address rejection'
    )
    parser.add_argument(
        '--microsoft-calendar-callback',
        action='store_true',
        help='Intercept Microsoft browser launch and return a synthetic cancellation via Android',
    )
    parser.add_argument(
        '--microsoft-mail-callback',
        action='store_true',
        help='Intercept Outlook browser launch and return a synthetic cancellation via Android',
    )
    parser.add_argument(
        '--google-calendar-unavailable',
        action='store_true',
        help='Test the Google Calendar dialog on the AOSP guest without Play services',
    )
    parser.add_argument(
        '--google-drive-unavailable',
        action='store_true',
        help='Test the Google Drive dialog on the AOSP guest without Play services',
    )
    parser.add_argument(
        '--google-mail-unavailable',
        action='store_true',
        help='Test Gmail connection on an AOSP guest without Play services',
    )
    parser.add_argument(
        '--mail-rule-foreground',
        action='store_true',
        help='Check native pause and resume foreground signals for mail rules on the candidate APK',
    )
    parser.add_argument(
        '--local-model-native',
        action='store_true',
        help='Run the packaged x86_64 native model with a pinned synthetic fixture in the test APK',
    )
    parser.add_argument(
        '--calendar-alarms', action='store_true', help='Exercise synthetic native Android calendar alarm delivery'
    )
    parser.add_argument(
        '--gallery',
        action='store_true',
        help='On upgrade runs, exercise the authenticated synthetic gallery after candidate reopen',
    )
    parser.add_argument(
        '--gallery-save',
        action='store_true',
        help='Tap a gallery Download button, save through ACTION_CREATE_DOCUMENT to Downloads, and verify the PNG bytes',
    )
    parser.add_argument(
        '--gallery-save-detail',
        action='store_true',
        help='Exercise the photo detail Download link through ACTION_CREATE_DOCUMENT and verify the saved PNG bytes',
    )
    parser.add_argument(
        '--save-all',
        action='store_true',
        help='Ablage F: tap „Alle Dateien speichern“ twice and verify Documents/MyAI (written, then written over)',
    )
    parser.add_argument('--apk')
    parser.add_argument('--apk-sha256')
    parser.add_argument('--test-apk')
    parser.add_argument('--test-apk-sha256')
    parser.add_argument('--upgrade-from', help='Previous APK to seed before installing the new APK in place')
    parser.add_argument('--upgrade-from-sha256')
    parser.add_argument('--scratch-root', help='Owner-private RAM directory under /dev/shm or /run/lock')
    parser.add_argument(
        '--desktop-release', help='Run direct sync with an installed Linux desktop release in the same private network'
    )
    parser.add_argument('--desktop-manifest-sha256')
    parser.add_argument('--desktop-contacts', action='store_true', help='Also exercise contacts in sync protocol 20')
    parser.add_argument(
        '--desktop-note-images', action='store_true', help='Also exercise note images in sync protocol 21'
    )
    parser.add_argument(
        '--desktop-calendar-catalog',
        action='store_true',
        help='Also exercise empty calendars and metadata updates in sync protocol 22',
    )
    parser.add_argument(
        '--desktop-web-sources',
        action='store_true',
        help='Also exercise saved web sources and the Android chat renderer in sync protocol 23',
    )
    parser.add_argument(
        '--desktop-document-proposals',
        action='store_true',
        help='Also exercise saved document proposals in sync protocol 24',
    )
    parser.add_argument(
        '--desktop-document-conflicts',
        action='store_true',
        help='Review and resolve a synthetic saved document conflict',
    )
    parser.add_argument(
        '--managed-mcp', action='store_true', help='Confirm one synthetic MCP tool through the Android host'
    )
    parser.add_argument(
        '--memory-recall',
        action='store_true',
        help='Verify that only the relevant saved memory reaches the synthetic model',
    )
    parser.add_argument(
        '--meaning-search',
        action='store_true',
        help='With --memory-recall: switch on local meaning search and find a paraphrased memory',
    )
    parser.add_argument(
        '--dev-reload',
        action='store_true',
        help='APK built with --dev-reload: sync sources with a marked start page and see the app run them on reopen',
    )
    args = parser.parse_args()
    if not args.run:
        print(json.dumps({'status': 'plan_only', 'no_emulator_started': True, 'private_adb': True}))
        return 0
    if not all((args.apk, args.apk_sha256, args.test_apk, args.test_apk_sha256)):
        parser.error('both APKs and SHA-256 hashes required')
    if bool(args.desktop_release) != bool(args.desktop_manifest_sha256):
        parser.error('desktop release and its manifest SHA-256 must be provided together')
    if (
        args.desktop_contacts
        or args.desktop_note_images
        or args.desktop_calendar_catalog
        or args.desktop_web_sources
        or args.desktop_document_proposals
        or args.desktop_document_conflicts
    ) and not args.desktop_release:
        parser.error('desktop data checks require --desktop-release')
    if args.desktop_release:
        allowed = {
            'run',
            'apk',
            'apk_sha256',
            'test_apk',
            'test_apk_sha256',
            'scratch_root',
            'brain',
            'desktop_release',
            'desktop_manifest_sha256',
            'desktop_contacts',
            'desktop_note_images',
            'desktop_calendar_catalog',
            'desktop_web_sources',
            'desktop_document_proposals',
            'desktop_document_conflicts',
        }
        if not args.brain or any(value for key, value in vars(args).items() if key not in allowed):
            parser.error('desktop sync uses --brain and a fresh profile without other probes')
    if bool(args.upgrade_from) != bool(args.upgrade_from_sha256):
        parser.error('previous APK and its SHA-256 must be provided together')
    if args.gallery and not args.upgrade_from:
        parser.error('--gallery requires --upgrade-from so it runs only after the candidate APK is reopened')
    if args.gallery_save and (not args.gallery or not args.upgrade_from):
        parser.error('--gallery-save requires --gallery and --upgrade-from')
    if args.gallery_save_detail and (not args.gallery or not args.upgrade_from):
        parser.error('--gallery-save-detail requires --gallery and --upgrade-from')
    if args.gallery_save and args.gallery_save_detail:
        parser.error('Run card and detail save probes separately')
    if args.editor_recovery and not args.documents:
        parser.error('--editor-recovery requires --documents')
    if args.renderer_recovery and not args.upgrade_from:
        parser.error('--renderer-recovery requires --upgrade-from')
    if args.microsoft_calendar_callback and args.upgrade_from:
        parser.error('Microsoft Calendar callback requires a fresh test profile')
    if args.microsoft_mail_callback and args.upgrade_from:
        parser.error('Microsoft Outlook callback requires a fresh test profile')
    if args.google_calendar_unavailable and args.upgrade_from:
        parser.error('Google Calendar fallback requires a fresh test profile')
    if args.google_drive_unavailable and args.upgrade_from:
        parser.error('Google Drive fallback requires a fresh test profile')
    if args.google_mail_unavailable and args.upgrade_from:
        parser.error('Gmail fallback requires a fresh test profile')
    if args.google_mail_unavailable and args.microsoft_mail_callback:
        parser.error('Run Gmail fallback and Outlook callback separately: Outlook expects Gmail to be disabled')
    if args.local_model_native and args.upgrade_from:
        parser.error('--local-model-native requires a fresh candidate installation')
    if args.managed_mcp and args.upgrade_from:
        parser.error('--managed-mcp requires a fresh candidate installation')
    if args.memory_recall and args.upgrade_from:
        parser.error('--memory-recall requires a fresh candidate installation')
    if args.dev_reload and args.upgrade_from:
        parser.error('--dev-reload requires a fresh candidate installation')
    if args.meaning_search and not args.memory_recall:
        parser.error('--meaning-search requires --memory-recall')
    previous = (args.upgrade_from, args.upgrade_from_sha256) if args.upgrade_from else None
    return run(
        args.apk,
        args.apk_sha256,
        args.test_apk,
        args.test_apk_sha256,
        args.voice,
        args.brain,
        previous,
        args.caldav,
        args.documents,
        args.scratch_root,
        args.calendar_alarms,
        args.gallery,
        args.gallery_save,
        args.gallery_save_detail,
        editor_recovery=args.editor_recovery,
        renderer_recovery=args.renderer_recovery,
        save_all=args.save_all,
        microsoft_calendar=args.microsoft_calendar_callback,
        google_calendar=args.google_calendar_unavailable,
        google_drive=args.google_drive_unavailable,
        microsoft_mail=args.microsoft_mail_callback,
        google_mail=args.google_mail_unavailable,
        mail_rule_foreground=args.mail_rule_foreground,
        local_model_native=args.local_model_native,
        desktop_release=args.desktop_release,
        desktop_manifest_sha=args.desktop_manifest_sha256,
        desktop_contacts=args.desktop_contacts,
        desktop_note_images=args.desktop_note_images,
        desktop_calendars=args.desktop_calendar_catalog,
        desktop_web_sources=args.desktop_web_sources,
        desktop_document_proposals=args.desktop_document_proposals,
        desktop_document_conflicts=args.desktop_document_conflicts,
        managed_mcp=args.managed_mcp,
        memory_recall=args.memory_recall,
        meaning_search=args.meaning_search,
        dev_reload=args.dev_reload,
    )


if __name__ == '__main__':
    try:
        if INSIDE:
            print(json.dumps(base.inside(after_boot=after_boot), ensure_ascii=False))
        else:
            sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(json.dumps({'status': 'failed', 'error_type': type(exc).__name__, 'error': str(exc)[:1000]}))
        sys.exit(1)
