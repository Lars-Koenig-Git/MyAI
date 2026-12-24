"""Synthetic owner-bound checks for the in-process private-model path."""

import asyncio
import json
import sys
import types
from pathlib import Path

import pytest
from fastapi import HTTPException

from myai import offline_model, mail_chat


def test_embedded_mail_revocation(monkeypatch):
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    model = {'kind': 'android-llama', 'model': 'synthetic', 'context_length': 4096, 'identity': 'one'}
    state = {'enabled': True, 'output': 'Antwort', 'revoke': False}
    calls = []

    def record(owner):
        return model.copy() if owner == 'alice' and state['enabled'] else None

    async def answer(owner, selected, messages, *, max_tokens):
        assert owner == 'alice' and selected == model
        calls.append((messages, max_tokens))
        if state['revoke']:
            state['enabled'] = False
        return state['output']

    monkeypatch.setitem(
        sys.modules, 'myai.app.android_local_model', types.SimpleNamespace(record=record, answer=answer)
    )

    async def scenario():
        selected = await offline_model.get('alice')
        result = await mail_chat.local_mail_answer('alice', [{'role': 'user', 'content': 'Test'}], selected)
        assert result == {'text': 'Antwort', 'model': 'synthetic'}
        state.update(output='Antwort', revoke=True)
        with pytest.raises(HTTPException) as exc:
            await mail_chat.local_mail_answer('alice', [{'role': 'user', 'content': 'Test'}], selected)
        assert exc.value.status_code == 409
        assert not offline_model.current('alice', selected)
        assert not offline_model.current('bob', selected)

    asyncio.run(scenario())
    assert [call[1] for call in calls] == [1024, 1024]


def test_android_mail_query_checks_revocation_after_planning(monkeypatch, fixture):
    from myai import mail_query

    ask, state, _ = fixture
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    model = {'kind': 'android-llama', 'model': 'synthetic', 'context_length': 4096, 'identity': 'one'}
    enabled = {'value': True, 'revoke': False}

    def record(owner):
        return model.copy() if owner == 'alice' and enabled['value'] else None

    async def answer(owner, selected, messages, *, max_tokens):
        assert owner == 'alice' and selected == model
        if enabled['revoke']:
            enabled['value'] = False
        if len(messages) == 2:
            return json.dumps(
                {'action': 'answer', 'sender': 'Klara', 'subject': '', 'query': '', 'folder': 'all', 'latest': True}
            )
        return 'Antwort zur Mail'

    monkeypatch.setitem(
        sys.modules, 'myai.app.android_local_model', types.SimpleNamespace(record=record, answer=answer)
    )
    monkeypatch.setattr(mail_query, 'mail_model', lambda owner, chat_model=None: offline_model.get(owner))
    monkeypatch.setattr(mail_query, 'local_mail_answer', mail_chat.local_mail_answer)
    response = ask('Was steht in der letzten Mail von Klara?')
    assert response.status_code == 200 and response.json()['text'] == 'Antwort zur Mail'
    state['calls'].clear()
    enabled['revoke'] = True
    response = ask()
    assert response.status_code == 409
    assert not any(call[0] in {'search', 'read'} for call in state['calls'])


from test_mail_query import fixture
