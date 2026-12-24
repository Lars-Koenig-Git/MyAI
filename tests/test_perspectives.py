"""Perspektiven (B1): chosen models answer the same question; nothing else goes out."""

import test_assistant_credentials  # noqa: F401  synthetic environment and import path
from assistant_patch import patch_assistant

import asyncio  # noqa: E402
import json  # noqa: E402

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from myai import perspectives  # noqa: E402

RECORDS = {
    'openai': {'model': 'gpt-x', 'key': 'k1', 'base_url': 'https://api.openai.com/v1'},
    'anthropic': {'model': 'claude-x', 'key': 'k2', 'base_url': 'https://api.anthropic.com/v1'},
    'together': {'model': 'mix', 'key': 'k3', 'base_url': 'https://api.together.xyz/v1'},
}


@pytest.fixture
def models(monkeypatch):
    calls = []

    async def stream(url, model, messages, **kwargs):
        from myai.assistant_context import approved_model

        assert approved_model.get() == (url, model)
        calls.append((model, messages))
        if model == 'mix':
            yield 'event: error\ndata: {}\n\n'
            return
        yield 'data: ' + json.dumps({'delta': f'Antwort von {model}'}) + '\n\n'
        yield 'data: [DONE]\n\n'

    def record(owner, body):
        assert owner == 'alice'
        return RECORDS.get(body['provider'])

    patch_assistant(monkeypatch, '_request_model', record)
    monkeypatch.setattr('myai.engine.llm_core.stream_llm', stream)
    patch_assistant(monkeypatch, '_owner', lambda request: 'alice')
    return calls


def ask(**values):
    body = perspectives.Question(**{'message': 'Tee oder Kaffee?', 'timezone': 'Europe/Berlin', **values})
    return asyncio.run(perspectives.compare(body, None))


def test_each_chosen_model_answers_only_the_question(models):
    result = ask(providers=['openai', 'anthropic', 'together'])
    answers = {item['provider']: item for item in result['answers']}
    assert answers['openai']['text'] == 'Antwort von gpt-x' and answers['anthropic']['text'] == 'Antwort von claude-x'
    assert 'error' in answers['together'] and 'text' not in answers['together']
    assert 'k1' not in json.dumps(result)
    for _, messages in models:
        assert [message['role'] for message in messages] == ['system', 'user']
        assert messages[1]['content'] == 'Tee oder Kaffee?'


def test_choice_is_checked(models, monkeypatch):
    for providers, code in ((['openai', 'openai'], 422), (['openai', 'unknown'], 422)):
        with pytest.raises(HTTPException) as refused:
            ask(providers=providers)
        assert refused.value.status_code == code
    patch_assistant(monkeypatch, '_request_model', lambda owner, body: None)
    with pytest.raises(HTTPException) as missing:
        ask(providers=['openai', 'anthropic'])
    assert missing.value.status_code == 409
    for providers in (['openai'], ['openai', 'anthropic', 'together', 'local']):
        with pytest.raises(ValueError):
            perspectives.Question(message='x', providers=providers)
    assert models == []


def test_a_hanging_model_times_out_alone(models, monkeypatch):
    async def slow(url, model, messages, **kwargs):
        if model == 'gpt-x':
            await asyncio.sleep(5)
        yield 'data: ' + json.dumps({'delta': 'schnell'}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.llm_core.stream_llm', slow)
    monkeypatch.setattr(perspectives, 'TIMEOUT', 0.2)
    answers = {item['provider']: item for item in ask(providers=['openai', 'anthropic'])['answers']}
    assert 'rechtzeitig' in answers['openai']['error'] and answers['anthropic']['text'] == 'schnell'


def test_no_model_is_asked_during_a_restore(models, monkeypatch):
    from myai.app.backup_gate import BackupBusy

    class Busy:
        def request(self):
            raise BackupBusy('Sicherung läuft')

    monkeypatch.setattr('myai.app.backup_gate.gate', Busy())
    with pytest.raises(HTTPException) as busy:
        ask(providers=['openai', 'anthropic'])
    assert busy.value.status_code == 409 and models == []
