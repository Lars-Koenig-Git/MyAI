"""„Alle meine Daten auf diesem Gerät löschen“ (Paket 3c): the device becomes as new, nothing else changes.

The deletion happens at the next start of the profile, never through the device sync; the other devices
keep everything, and the device is no longer paired with them.
"""

import asyncio
import os
import sys
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request

import test_assistant_credentials  # noqa: F401  synthetic environment and import path
from myai import data_clear
from myai.app import device_wipe
from myai.app.backup_gate import gate
from myai.app.configuration import ASSISTANT_MARKER
from myai.app.runtime_instance import FOREGROUND_LOCK, RUNTIME_LOCK
from test_device_attachment_sync import _chat, _exchange, _ref, devices  # noqa: F401, E402


def _profile(root):
    profile = root / 'assistant'
    (profile / 'uploads').mkdir(parents=True)
    (profile / 'tmp').mkdir()
    for name, data in (
        (ASSISTANT_MARKER, b''),
        (RUNTIME_LOCK, b''),
        ('app.db', b'S' * 5000),
        ('.myai-database-key', b'K' * 120),
        ('.myai-database-key.prev', b'P' * 120),
        ('.app_key', b'A' * 44),
        ('auth.json', b'{"users": {}}'),
        ('memory.json', b'[{"text": "Erinnerung"}]'),
        ('uploads/' + 'a' * 32 + '.pdf', b'%PDF synthetic'),
        ('tmp/key.tmp', b'temporary'),
    ):
        (profile / name).write_bytes(data)
    (root / 'myai-background.log').write_text('MyAI startet', encoding='utf-8')
    return profile


def test_nothing_happens_without_the_persons_request(tmp_path):
    profile = _profile(tmp_path)
    assert device_wipe.finish(profile) is False
    assert (profile / 'app.db').is_file() and (profile / 'memory.json').is_file()


def test_the_next_start_deletes_everything_and_overwrites_the_keys_first(tmp_path, monkeypatch):
    profile = _profile(tmp_path)
    outside = tmp_path / 'woanders.txt'
    outside.write_text('bleibt', encoding='utf-8')
    if os.name == 'posix':
        (profile / 'verweis').symlink_to(outside)
    overwritten = []
    original = device_wipe._overwrite

    def record(path):
        overwritten.append(path.name)
        original(path)
        # Written through before it goes: random bytes, the same size.
        assert path.read_bytes() != b'K' * 120 or path.name != '.myai-database-key'

    monkeypatch.setattr(device_wipe, '_overwrite', record)
    device_wipe.request(profile)
    device_wipe.request(profile)  # Asked twice: one marker, no error.
    assert device_wipe.pending(profile)
    assert device_wipe.finish(profile) is True
    # The keys went first, then the database and the account; everything else was only deleted.
    keys = ['.app_key', '.myai-database-key', '.myai-database-key.prev']
    # A sync key file left in MyAI's own temporary folder is overwritten as well.
    assert overwritten == [*keys, 'app.db', 'auth.json', 'key.tmp']
    left = sorted(item.relative_to(profile).as_posix() for item in profile.rglob('*'))
    assert left == sorted([ASSISTANT_MARKER, RUNTIME_LOCK, 'tmp', FOREGROUND_LOCK])
    assert not (tmp_path / 'myai-background.log').exists()
    # A link is deleted itself, never what it points to.
    assert outside.read_text(encoding='utf-8') == 'bleibt'
    assert not device_wipe.pending(profile)
    assert device_wipe.finish(profile) is False


def test_an_interrupted_deletion_goes_on_at_the_next_start(tmp_path, monkeypatch):
    profile = _profile(tmp_path)
    device_wipe.request(profile)
    original = device_wipe._remove
    calls = []

    def stop_halfway(path):
        calls.append(path.name)
        if len(calls) == 4:
            raise OSError('Strom weg')
        original(path)

    monkeypatch.setattr(device_wipe, '_remove', stop_halfway)
    with pytest.raises(OSError):
        device_wipe.finish(profile)
    assert device_wipe.pending(profile)
    monkeypatch.setattr(device_wipe, '_remove', original)
    assert device_wipe.finish(profile) is True
    assert not (profile / 'memory.json').exists() and not (profile / 'uploads').exists()


def test_a_running_myai_keeps_its_profile(tmp_path):
    from myai.app.runtime_instance import ProfileBusyError, _lock

    profile = _profile(tmp_path)
    device_wipe.request(profile)
    held = _lock(profile / RUNTIME_LOCK)
    try:
        with pytest.raises(ProfileBusyError):
            device_wipe.finish(profile, timeout=0.3)
    finally:
        os.close(held)
    assert (profile / 'app.db').is_file() and device_wipe.pending(profile)


def test_a_folder_without_myais_profile_mark_is_never_emptied(tmp_path):
    """A deletion marker alone (copied, made by hand) empties nothing and leaves no lock file behind."""
    folder = tmp_path / 'fremd'
    folder.mkdir()
    (folder / device_wipe.MARKER).write_text('{}', encoding='utf-8')
    (folder / 'brief.txt').write_text('bleibt', encoding='utf-8')
    assert not device_wipe.pending(folder)
    assert device_wipe.finish(folder) is False
    assert sorted(item.name for item in folder.iterdir()) == [device_wipe.MARKER, 'brief.txt']
    with pytest.raises(ValueError):
        device_wipe.request(folder)
    if os.name == 'posix':
        # The profile mark as a link counts as no mark, as for a start (validate_data_directory).
        (tmp_path / 'echte-marke').write_bytes(b'')
        (folder / ASSISTANT_MARKER).symlink_to(tmp_path / 'echte-marke')
        assert device_wipe.finish(folder) is False and (folder / 'brief.txt').exists()
        # A profile reached through a link is the real folder behind it, checked there.
        profile = _profile(tmp_path / 'echt')
        device_wipe.request(profile)
        (tmp_path / 'verweis').symlink_to(profile)
        assert device_wipe.pending(tmp_path / 'verweis')
        assert device_wipe.finish(tmp_path / 'verweis') is True
        assert not (profile / 'app.db').exists() and (tmp_path / 'verweis').is_symlink()


def test_the_deletion_waits_for_a_background_run_to_end(tmp_path):
    import threading

    from myai.app.runtime_instance import _lock

    profile = _profile(tmp_path)
    device_wipe.request(profile)
    held = _lock(profile / RUNTIME_LOCK)  # A background run still fetches mail.
    threading.Timer(0.4, os.close, (held,)).start()
    assert device_wipe.finish(profile, timeout=10) is True
    assert not (profile / 'app.db').exists() and not device_wipe.pending(profile)


def test_no_background_run_in_a_profile_that_is_to_be_deleted(tmp_path, monkeypatch):
    from myai.app import background_once

    profile = _profile(tmp_path)
    device_wipe.request(profile)
    monkeypatch.setattr(background_once, 'require_demo_environment', lambda: profile)

    def must_not_open(directory):
        raise AssertionError('the profile to be deleted is not opened')

    monkeypatch.setattr(background_once, 'profile_mode', must_not_open)
    try:
        assert asyncio.run(background_once.run()) == 0
    finally:
        background_once.close()
    assert (profile / 'app.db').is_file() and device_wipe.pending(profile)


def test_every_file_named_for_a_secret_is_overwritten(tmp_path, monkeypatch):
    profile = _profile(tmp_path)
    for name in ('model_egress_runner_credential.json', '.myai-password-changes', 'mail-token.json'):
        (profile / name).write_bytes(b'geheim')
    overwritten = []
    monkeypatch.setattr(device_wipe, '_overwrite', lambda path: overwritten.append(path.name))
    device_wipe.request(profile)
    device_wipe.finish(profile)
    assert {'model_egress_runner_credential.json', '.myai-password-changes', 'mail-token.json'} <= set(overwritten)
    assert 'memory.json' not in overwritten


def test_a_folder_link_that_cannot_be_unlinked_goes_as_a_folder_entry(tmp_path, monkeypatch):
    """A Windows junction: ``unlink`` refuses it, ``rmdir`` removes the entry, never what is behind it."""
    junction = tmp_path / 'verbindung'
    junction.mkdir()
    original = device_wipe.is_link
    monkeypatch.setattr(device_wipe, 'is_link', lambda path: path == junction or original(path))
    device_wipe._remove(junction)  # unlink on a folder fails here as on Windows; rmdir takes it.
    assert not junction.exists()


def test_earlier_data_from_an_account_change_is_named_and_kept(tmp_path):
    profile = _profile(tmp_path)
    earlier = tmp_path / 'assistant-vorher-20261201-101010'
    earlier.mkdir()
    (earlier / 'app.db').write_bytes(b'alt')
    assert device_wipe.previous_folders(profile) == [earlier.name]
    device_wipe.request(profile)
    device_wipe.finish(profile)
    assert (earlier / 'app.db').read_bytes() == b'alt'


# ---------------------------------------------------------------- the launcher starts as the first time


def test_the_launcher_deletes_and_starts_again_as_the_first_time(tmp_path, monkeypatch):
    import run_myai

    profile = _profile(tmp_path)
    starts = []

    def start(args, parser, background_log):
        starts.append(sorted(item.name for item in profile.iterdir()))
        if len(starts) == 1:
            device_wipe.request(profile)  # The person confirmed; the server ended.
        return 0

    monkeypatch.setattr(run_myai, '_start', start)
    monkeypatch.setattr(run_myai, 'running_instance', lambda port, path: False)
    monkeypatch.setattr(sys, 'argv', ['run_myai.py', '--data-dir', str(profile), '--port', '8999'])
    assert run_myai.main() == 0
    assert len(starts) == 2
    assert 'app.db' in starts[0] and 'app.db' not in starts[1] and 'auth.json' not in starts[1]


def test_in_the_background_the_launcher_only_deletes(tmp_path, monkeypatch):
    import run_myai

    profile = _profile(tmp_path)
    starts = []

    def start(args, parser, background_log):
        starts.append(1)
        device_wipe.request(profile)
        return 0

    monkeypatch.setattr(run_myai, '_start', start)
    monkeypatch.setattr(run_myai, 'running_instance', lambda port, path: False)
    monkeypatch.setattr(sys, 'argv', ['run_myai.py', '--data-dir', str(profile), '--port', '8999', '--background'])
    assert run_myai.main() == 0
    assert starts == [1] and not (profile / 'app.db').exists() and not device_wipe.pending(profile)


# ---------------------------------------------------------------- the route in the settings


class _Auth:
    def __init__(self, users):
        self.users = users

    def get_username_for_token(self, token):
        return token

    def is_admin(self, username):
        return self.users.get(username, {}).get('is_admin', False)

    def list_users(self):
        return [{'username': name} for name in self.users]

    def verify_password(self, username, password):
        return password == 'synthetisches-passwort'

    def get_privileges(self, username):
        return {}


@pytest.fixture
def wipe_app(tmp_path, monkeypatch):
    profile = _profile(tmp_path)
    stopped = []
    monkeypatch.setattr(data_clear, '_profile_directory', lambda: profile)
    monkeypatch.setattr(data_clear, '_stop_soon', lambda: stopped.append(True))
    monkeypatch.setattr(data_clear, '_wipe_attempts', [])
    monkeypatch.setattr(gate, 'restart_required', False)
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    app = FastAPI()
    app.state.auth_manager = _Auth({'alice': {'is_admin': True}})

    @app.middleware('http')
    async def identity(http_request: Request, call_next):
        http_request.state.current_user = http_request.cookies.get('odysseus_session')
        http_request.state.api_token = False
        return await call_next(http_request)

    app.include_router(data_clear.router)
    return SimpleNamespace(app=app, profile=profile, stopped=stopped)


def _send(app, method, url, user='alice', **kwargs):
    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url='http://myai.test', cookies={'odysseus_session': user}
        ) as client:
            return await client.request(method, url, **kwargs)

    return asyncio.run(run())


URL = '/api/myai/assistant/data/device-wipe'


def test_the_word_and_the_password_are_needed_and_then_myai_restarts(wipe_app):
    app = wipe_app.app
    assert _send(app, 'GET', URL).json() == {'offered': True, 'others': [], 'previous': []}
    wrong_word = _send(app, 'POST', URL, json={'confirm': 'ja', 'password': 'synthetisches-passwort'})
    assert wrong_word.status_code == 422
    wrong = _send(app, 'POST', URL, json={'confirm': 'LÖSCHEN', 'password': 'falsch'})
    assert wrong.status_code == 403 and 'nichts gelöscht' in wrong.json()['detail']
    assert not device_wipe.pending(wipe_app.profile) and not gate.restart_required and not wipe_app.stopped
    done = _send(app, 'POST', URL, json={'confirm': 'löschen', 'password': 'synthetisches-passwort'})
    assert done.json() == {'state': 'restarting'}
    assert device_wipe.pending(wipe_app.profile) and gate.restart_required and wipe_app.stopped == [True]
    # Nothing is deleted while MyAI runs: that is the next start's work.
    assert (wipe_app.profile / 'app.db').is_file()


def test_wrong_passwords_are_limited(wipe_app):
    for _ in range(data_clear._WIPE_TRIALS):
        assert _send(wipe_app.app, 'POST', URL, json={'confirm': 'LÖSCHEN', 'password': 'x'}).status_code == 403
    blocked = _send(wipe_app.app, 'POST', URL, json={'confirm': 'LÖSCHEN', 'password': 'synthetisches-passwort'})
    assert blocked.status_code == 429 and not device_wipe.pending(wipe_app.profile)


def test_passwords_tried_at_the_same_time_count_as_well(wipe_app, monkeypatch):
    import time

    slow = _Auth.verify_password

    def verify(self, username, password):
        time.sleep(0.2)
        return slow(self, username, password)

    monkeypatch.setattr(_Auth, 'verify_password', verify)

    async def run():
        transport = httpx.ASGITransport(app=wipe_app.app)
        async with httpx.AsyncClient(
            transport=transport, base_url='http://myai.test', cookies={'odysseus_session': 'alice'}
        ) as client:
            body = {'confirm': 'LÖSCHEN', 'password': 'x'}
            return await asyncio.gather(*(client.post(URL, json=body) for _ in range(data_clear._WIPE_TRIALS + 4)))

    codes = sorted(answer.status_code for answer in asyncio.run(run()))
    assert codes == [403] * data_clear._WIPE_TRIALS + [429] * 4
    # The right password after that waits as well; a right one before does not count.
    done = _send(wipe_app.app, 'POST', URL, json={'confirm': 'LÖSCHEN', 'password': 'synthetisches-passwort'})
    assert done.status_code == 429 and not device_wipe.pending(wipe_app.profile)


def test_a_right_password_is_not_counted(wipe_app, monkeypatch):
    monkeypatch.setattr(device_wipe, 'request', lambda directory: None)
    for _ in range(data_clear._WIPE_TRIALS + 1):
        body = {'confirm': 'LÖSCHEN', 'password': 'synthetisches-passwort'}
        assert _send(wipe_app.app, 'POST', URL, json=body).json() == {'state': 'restarting'}
    assert data_clear._wipe_attempts == []


def test_only_the_devices_administrator_and_never_over_other_persons(wipe_app):
    app = wipe_app.app
    app.state.auth_manager = _Auth({'alice': {'is_admin': True}, 'bob': {}})
    body = {'confirm': 'LÖSCHEN', 'password': 'synthetisches-passwort'}
    # Bob uses this device too: he is not asked, so nothing of his goes.
    assert _send(app, 'GET', URL).json() == {'offered': True, 'others': ['bob'], 'previous': []}
    assert _send(app, 'POST', URL, json=body).status_code == 409
    # Bob himself manages nothing here.
    assert _send(app, 'GET', URL, user='bob').json() == {'offered': False}
    assert _send(app, 'POST', URL, user='bob', json=body).status_code == 403
    assert not device_wipe.pending(wipe_app.profile) and not wipe_app.stopped


def test_not_offered_on_the_phone_yet(wipe_app, monkeypatch):
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    assert _send(wipe_app.app, 'GET', URL).json() == {'offered': False}
    body = {'confirm': 'LÖSCHEN', 'password': 'synthetisches-passwort'}
    assert _send(wipe_app.app, 'POST', URL, json=body).status_code == 409
    assert not device_wipe.pending(wipe_app.profile)


# ---------------------------------------------------------------- two devices


def test_the_other_device_keeps_everything_and_this_one_is_no_longer_paired(devices, monkeypatch):  # noqa: F811
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from myai.app.device_sync_store import DevicePeer, get_identity, init_store
    from myai.app.direct_note_session import persistent_identity
    from myai.base.database import Base, ChatMessage, Session

    phone, desktop = devices
    data = b'synthetic file before the deletion\n'
    ref = _ref('c' * 32 + '.txt', data)
    assert phone['uploads'].import_file(phone['owner'], ref, data)
    _chat(phone, ref)
    _exchange(devices, {}, monkeypatch)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert desktop['uploads'].read(desktop['owner'], ref) == data
    # „Alle meine Daten auf diesem Gerät löschen“ on the phone: its profile folder goes at the next start.
    phone['sessions'].kw['bind'].dispose()
    (phone['root'] / ASSISTANT_MARKER).touch()
    device_wipe.request(phone['root'])
    assert device_wipe.finish(phone['root'])
    assert sorted(item.name for item in phone['root'].iterdir()) == sorted(
        [ASSISTANT_MARKER, RUNTIME_LOCK, FOREGROUND_LOCK]
    )
    # The desktop keeps the chat and the file: the deletion never went through the sync.
    with desktop['sessions']() as db:
        assert db.get(Session, 'attachment-chat') is not None
        assert db.get(ChatMessage, 'attachment-message') is not None
        assert db.query(DevicePeer).one().pin_hex == phone['identity'][2].hex()
    assert desktop['uploads'].read(desktop['owner'], ref) == data
    # The phone starts as new: another identity and no paired device, so nothing comes back by itself,
    # and the desktop's pairing names an identity that no longer exists.
    engine = create_engine(f'sqlite:///{phone["root"] / "test.sqlite"}')
    Base.metadata.create_all(engine)
    fresh = sessionmaker(bind=engine)
    with fresh.begin() as db:
        init_store(db)
        identity = get_identity(db, phone['owner'], persistent_identity)
        assert db.query(DevicePeer).count() == 0 and db.query(Session).count() == 0
    engine.dispose()
    assert identity[2] != phone['identity'][2]


def test_the_start_check_deletes_nothing(tmp_path, monkeypatch):
    import run_myai

    profile = _profile(tmp_path)
    device_wipe.request(profile)
    monkeypatch.setattr(run_myai, '_start', lambda args, parser, background_log: 0)
    monkeypatch.setattr(sys, 'argv', ['run_myai.py', '--data-dir', str(profile), '--port', '8999', '--check'])
    assert run_myai.main() == 0
    assert device_wipe.pending(profile) and (profile / 'app.db').is_file()
