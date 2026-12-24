"""Owner-bound HTTP flow and real one-shot TLS between synthetic profiles."""

import time
from datetime import datetime

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # prepare the synthetic import settings
from myai.base.database import Note
from myai.app import device_preview_routes as devices


def test_real_comparison_is_bound_to_browser_and_leaves_notes_unchanged(monkeypatch, tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "notes.sqlite"}')
    Note.__table__.create(engine)
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as db:
        db.add(Note(id='note-on-pc', owner='pc', title='Synthetic private text', content='one'))
        db.add(Note(id='note-on-phone', owner='phone', title='Synthetic phone text', content='two'))
        db.add(Note(id='not-participating', owner='other', title='Other account', created_at=datetime(2026, 1, 1)))
    monkeypatch.setattr(devices, 'SessionLocal', sessions)

    class Auth:
        def get_username_for_token(self, token):
            return {'pc1': 'pc', 'pc2': 'pc', 'phone': 'phone'}.get(token)

    app = FastAPI()
    app.state.auth_manager = Auth()
    app.include_router(devices.router)

    def owner(request: Request):
        return request.headers.get('X-Test-Owner', '')

    app.dependency_overrides[devices._owner] = owner
    path = '/api/myai/assistant/devices/preview'

    def browser(account, token):
        return TestClient(app, headers={'X-Test-Owner': account}, cookies={'odysseus_session': token})

    try:
        with browser('pc', 'pc1') as pc, browser('phone', 'phone') as phone, browser('pc', 'pc2') as other_tab:
            assert pc.get(path + '/missing').status_code == 404
            assert TestClient(app).post(path).status_code == 401
            first = pc.post(path).json()
            second = phone.post(path).json()
            first_path, second_path = (path + '/' + value['id'] for value in (first, second))
            assert pc.get(first_path).json() == {'state': 'ready'}
            assert other_tab.get(first_path).status_code == 404
            assert phone.delete(first_path).status_code == 404
            assert pc.post(path).status_code == 409
            offer = {
                'host': '127.0.0.1',
                'port': 0,
                'certificate': second['certificate'],
                'fingerprint': second['fingerprint'],
            }
            assert pc.post(first_path + '/listen', json={**offer, 'fingerprint': '0' * 64}).status_code == 422
            assert pc.post(first_path + '/listen', json={**offer, 'host': '8.8.8.8'}).status_code == 422
            accepted = pc.post(first_path + '/listen', json=offer)
            assert accepted.status_code == 200, accepted.text
            connected = phone.post(
                second_path + '/connect',
                json={
                    **accepted.json(),
                    'certificate': first['certificate'],
                    'fingerprint': first['fingerprint'],
                },
            )
            assert connected.status_code == 200, connected.text
            deadline = time.monotonic() + 8
            statuses = [None, None]
            while time.monotonic() < deadline:
                statuses = [pc.get(first_path).json(), phone.get(second_path).json()]
                if all(value['state'] == 'complete' for value in statuses):
                    break
                time.sleep(0.03)
            assert statuses == [{'state': 'complete', 'matching': 0, 'different': 2}] * 2
            assert pc.delete(first_path).json() == {'state': 'stopped'}
            assert pc.get(first_path).status_code == 404
        with sessions() as db:
            assert sorted(db.scalars(select(Note.title))) == [
                'Other account',
                'Synthetic phone text',
                'Synthetic private text',
            ]
    finally:
        devices.close_all()
        engine.dispose()


def test_key_routes_need_the_browser_session_and_never_return_a_key(monkeypatch, tmp_path):
    from myai.base.database import Base, ModelEndpoint
    from myai.assistant import _endpoint_id
    from myai.app import device_key_transfer as keys
    from myai.app.device_sync_store import init_store, save_peer
    from myai.app.direct_note_session import persistent_identity
    from myai.base import secret_storage

    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'synthetic-key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    engine = create_engine(f'sqlite:///{tmp_path / "keys.sqlite"}')
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    certificate, _, pin = persistent_identity()
    with sessions.begin() as db:
        init_store(db)
        save_peer(db, 'pc', certificate, pin.hex(), {}, expected=None, role='connect', host='127.0.0.1', port=9)
        db.add(
            ModelEndpoint(
                id=_endpoint_id('pc', 'openai'),
                owner='pc',
                name='OpenAI',
                base_url='https://api.openai.com/v1',
                api_key='sk-synthetic-route-key',
            )
        )
    monkeypatch.setattr(devices, 'SessionLocal', sessions)

    class Auth:
        def get_username_for_token(self, token):
            return 'pc' if token == 'pc1' else None

    class Runner:
        woken = []

        def wake(self, owner, pin):
            self.woken.append((owner, pin))

        def result(self, owner, pin):
            return None

    app = FastAPI()
    app.state.auth_manager = Auth()
    app.state.device_sync = Runner()
    app.include_router(devices.router)
    app.dependency_overrides[devices._owner] = lambda: 'pc'
    path = '/api/myai/assistant/devices/preview'
    with TestClient(app, cookies={'odysseus_session': 'pc1'}) as browser, TestClient(app) as token_only:
        listed = browser.get(path + '/paired/keys')
        assert listed.json() == {'keys': [{'name': 'openai', 'label': 'OpenAI-Schlüssel'}], 'received': []}
        assert token_only.get(path + '/paired/keys').status_code == 401
        assert token_only.post(f'{path}/paired/{pin.hex()}/keys', json={'name': 'openai'}).status_code == 401
        assert browser.post(f'{path}/paired/{"a" * 64}/keys', json={'name': 'openai'}).status_code == 404
        assert browser.post(f'{path}/paired/{pin.hex()}/keys', json={'name': 'anthropic'}).status_code == 409
        assert browser.post(f'{path}/paired/{pin.hex()}/keys', json={'name': 'Open AI!'}).status_code == 422
        sent = browser.post(f'{path}/paired/{pin.hex()}/keys', json={'name': 'openai'})
        assert sent.status_code == 202 and Runner.woken == [('pc', pin.hex())]
        status = browser.get(path + '/paired/list')
        assert status.json()['devices'][0]['keys'] == {'openai': 'waiting'}
        assert 'sk-synthetic' not in listed.text + sent.text + status.text
        assert browser.delete(f'{path}/paired/{pin.hex()}').status_code == 200
        assert keys.status('pc', pin.hex()) == {}
    engine.dispose()
