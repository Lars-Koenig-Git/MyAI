import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from myai import context_preferences
from myai.api import prefs_routes


def request(owner, body=None):
    async def payload():
        return body

    return SimpleNamespace(state=SimpleNamespace(current_user=owner, api_token=False), json=payload)


def test_context_switches_share_owner_preferences_without_exposing_persona(monkeypatch, tmp_path):
    path = tmp_path / 'prefs.json'
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(path))
    prefs_routes._save_for_user('alice', {'persona_custom': {'system_prompt': 'Private style'}, 'skills_enabled': True})
    assert context_preferences.get_preferences(request('alice')) == {
        'memory_enabled': True,
        'skills_enabled': True,
        'myai_memory_writes': True,
        'myai_memory_semantic': True,
        'myai_skill_learning': False,
        'myai_previous_chats': True,
    }
    asyncio.run(context_preferences.set_preference('memory_enabled', request('alice', {'value': False})))
    assert context_preferences.get_preferences(request('alice'))['memory_enabled'] is False
    assert context_preferences.get_preferences(request('bob'))['memory_enabled'] is True
    assert prefs_routes._load_for_user('alice')['persona_custom']['system_prompt'] == 'Private style'
    assert 'Private style' not in json.dumps(context_preferences.get_preferences(request('alice')))
    for gone in ('myai_memory_auto', 'myai_memory_suggestions', 'myai_memory_local_review'):
        with pytest.raises(HTTPException):
            asyncio.run(context_preferences.set_preference(gone, request('alice', {'value': True})))
    asyncio.run(context_preferences.set_preference('myai_memory_writes', request('alice', {'value': False})))
    values = context_preferences.get_preferences(request('alice'))
    assert not values['myai_memory_writes'] and not values['memory_enabled']
    assert context_preferences.get_preferences(request('bob'))['myai_memory_writes']
    assert context_preferences.get_preferences(request('bob'))['myai_memory_semantic'] is True
    with pytest.raises(HTTPException):
        asyncio.run(context_preferences.set_preference('memory_enabled', request('alice', {'value': 'false'})))
    with pytest.raises(HTTPException):
        context_preferences.get_preference('persona_custom', request('bob'))


def test_legacy_unowned_prefs_are_not_used_as_personal_context_switches(monkeypatch, tmp_path):
    path = tmp_path / 'prefs.json'
    path.write_text(json.dumps({'memory_enabled': False, 'auto_memory': True, 'private': 'legacy'}))
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(path))
    assert context_preferences.get_preferences(request('bob'))['memory_enabled'] is True


def test_semantic_memory_preference_is_owner_scoped_and_requires_readiness(monkeypatch, tmp_path):
    path = tmp_path / 'prefs.json'
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(path))
    status = {'ready': False, 'reason': 'synthetic unavailable'}
    monkeypatch.setattr('myai.memory_recall.semantic_status', lambda: dict(status))
    background = []
    monkeypatch.setattr('myai.memory_recall.precompute', lambda owner: background.append(('on', owner)))
    monkeypatch.setattr('myai.memory_recall.stop_precompute', lambda owner: background.append(('off', owner)))

    # The read-only status endpoint requires an authenticated owner.
    assert context_preferences.semantic_status(request('alice')) == status
    anonymous = request(None)
    anonymous.app = SimpleNamespace(state=SimpleNamespace(auth_manager=SimpleNamespace(is_configured=True)))
    anonymous.client = SimpleNamespace(host='192.0.2.10')
    with pytest.raises(HTTPException) as unauthenticated:
        context_preferences.semantic_status(anonymous)
    assert unauthenticated.value.status_code == 401

    with pytest.raises(HTTPException) as not_ready:
        asyncio.run(context_preferences.set_preference('myai_memory_semantic', request('alice', {'value': True})))
    assert not_ready.value.status_code == 409
    # Refused: nothing is stored, so the default stands (meaning search on once set up).
    assert 'myai_memory_semantic' not in prefs_routes._load_for_user('alice')

    # Turning the feature off is always possible, even if assets disappeared.
    asyncio.run(context_preferences.set_preference('myai_memory_semantic', request('alice', {'value': False})))
    status = {'ready': True, 'reason': 'synthetic ready'}
    assert context_preferences.semantic_status(request('alice')) == status
    asyncio.run(context_preferences.set_preference('myai_memory_semantic', request('alice', {'value': True})))
    assert context_preferences.get_preferences(request('alice'))['myai_memory_semantic'] is True
    assert prefs_routes._load_for_user('alice')['myai_memory_semantic'] is True
    # Switching on starts encoding the existing memories in the background.
    assert background == [('off', 'alice'), ('on', 'alice')]
    assert 'myai_memory_semantic' not in prefs_routes._load_for_user('bob')

    token_request = request('alice')
    token_request.state.api_token = True
    with pytest.raises(HTTPException) as token_rejected:
        context_preferences.semantic_status(token_request)
    assert token_rejected.value.status_code == 403
