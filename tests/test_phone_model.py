"""L1b: the model loaded on the phone is a chat model; synthetic native library, no real model."""

import asyncio
import ctypes
from dataclasses import replace
import json

import pytest
from fastapi import HTTPException

from test_assistant_credentials import database, request, save  # noqa: F401
from test_context_memory_flow import _collect, _events, _isolate
import myai.assistant as assistant
from myai import local_models, model_roles, model_setup, phone_model
from myai.app import android_local_model as runtime
from myai.app import android_model_install as install
from myai.api import prefs_routes

MODEL = 'qwen3-1.7b'
NAME = 'Qwen3 1.7B'


class Native:
    """Stands in for libmyai_llama.so: records each answer and replies with a fixed text."""

    def __init__(self, reply='Hallo vom Handy.'):
        self.reply, self.calls, self.closed, self.cancelled = reply, [], 0, False
        self.started, self.pieces = None, []

    def myai_llama_open(self, path, context, threads, callback, userdata):
        assert context == runtime.CONTEXT_LENGTH
        return 7

    def myai_llama_answer(self, model, roles, texts, count, max_tokens, callback, userdata, output, capacity):
        self.calls.append(
            {
                'messages': [{'role': roles[i].decode(), 'content': texts[i].decode()} for i in range(count)],
                'max_tokens': max_tokens,
            }
        )
        if self.reply is None:  # wait until the person stops the answer
            self.started.set()
            while not callback(None):
                pass
            self.cancelled = True
            return -2
        # Like the engine: the text grows token by token and the callback is asked before each one.
        data, used = self.reply.encode(), 0
        for piece in self.pieces or [data]:
            ctypes.memmove(ctypes.addressof(output) + used, piece + b'\0', len(piece) + 1)
            used += len(piece)
            callback(None)
        return len(data)

    def myai_llama_close(self, model):
        self.closed += 1


@pytest.fixture
def phone(monkeypatch, tmp_path, database):  # noqa: F811
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    monkeypatch.setenv('MYAI_ANDROID_LLAMA_LIB', str(tmp_path / 'libmyai_llama.so'))
    monkeypatch.setenv('MYAI_ANDROID_MODEL_DIR', str(tmp_path / 'models'))
    (tmp_path / 'libmyai_llama.so').write_bytes(b'native')
    model = local_models.BY_ID[MODEL]
    monkeypatch.setitem(local_models.BY_ID, MODEL, replace(model, phone=replace(model.phone, size=4)))
    (tmp_path / 'models').mkdir()
    (tmp_path / 'models' / model.phone.filename).write_bytes(b'gguf')
    native = Native()
    monkeypatch.setattr(runtime, '_load_library', lambda path: native)
    monkeypatch.setattr(runtime, '_hash_model', lambda path, file, cancel: None)

    def agent_loop(*args, **kwargs):
        raise AssertionError('the phone model never goes through the tool loop')

    monkeypatch.setattr('myai.engine.agent_loop.stream_agent_loop', agent_loop)
    return native


def use(owner='alice'):
    return asyncio.run(install.preference(install.Preference(enabled=True, model=MODEL), owner=owner))


def providers(owner='alice'):
    listed = assistant.providers(request(owner))['providers']
    return {item['provider']: item for item in listed}


def chat(body, owner='alice'):
    response = asyncio.run(assistant.chat(request(owner, {'provider': 'phone', 'timezone': 'Europe/Berlin', **body})))
    return _events(_collect(response))


def test_after_use_the_phone_model_is_a_chat_model_and_the_main_one(phone):
    assert providers()['phone']['configured'] is False  # loaded is not yet in use
    result = use()
    assert result['main'] is True and result['enabled'] is True
    entry = providers()['phone']
    assert entry['chat_ready'] and entry['model'] == NAME and entry['label'] == 'Auf diesem Handy'
    assert entry['models'] == [NAME] and entry['text_only'] and not entry['advanced']
    roles = model_roles.get_model_roles(request('alice'))['roles']
    assert roles['main']['provider'] == 'phone' and roles['main']['model'] == NAME and roles['main']['ready']
    assert providers('bob')['phone']['configured'] is False  # per profile


def test_use_keeps_another_working_chat_model(phone):
    save('alice', 'openai', 'gpt-4o', 'synthetic-key')
    assert use()['main'] is False
    assert providers()['phone']['chat_ready']  # selectable, but the cloud model stays the main one
    assert model_roles.get_model_roles(request('alice'))['roles']['main'] is None


def test_stop_using_takes_it_out_of_the_chat_and_the_role(phone):
    use()
    result = asyncio.run(install.preference(install.Preference(enabled=False), owner='alice'))
    assert result['main'] is False and providers()['phone']['configured'] is False
    assert model_roles.get_model_roles(request('alice'))['roles']['main']['ready'] is False
    # A loaded model that is not in use can be removed.
    assert asyncio.run(install.remove(MODEL, owner='alice'))['installed_models'] == []


def test_a_chat_answer_comes_from_the_phone_without_tools(phone):
    use()
    events = chat(
        {
            'message': 'Wie heißt die Hauptstadt von Frankreich?',
            'model_role': 'main',
            'model': NAME,
            'base_url': phone_model.BASE_URL,
        }
    )
    assert not [event for event in events if event.get('error')], events
    assert ''.join(event['delta'] for event in events if 'delta' in event) == 'Hallo vom Handy.'
    assert any(event.get('type') == 'model_progress' for event in events)
    usage = next(event['data'] for event in events if event.get('type') == 'context_usage')
    assert usage['context_length'] == runtime.CONTEXT_LENGTH and usage['tool_tokens'] == 0
    (call,) = phone.calls
    assert [m['role'] for m in call['messages']] == ['system', 'user']
    assert 'keinen Zugriff auf Kalender' in call['messages'][0]['content']
    assert call['messages'][0]['content'].endswith('/no_think')
    assert call['messages'][-1]['content'] == 'Wie heißt die Hauptstadt von Frankreich?'
    assert call['max_tokens'] == runtime.MAX_OUTPUT_TOKENS
    assert phone.closed == 1
    session_id = next(event['session_id'] for event in events if 'session_id' in event)
    history = assistant.session_history(session_id, request('alice'))['messages']
    assert [m['content'] for m in history] == ['Wie heißt die Hauptstadt von Frankreich?', 'Hallo vom Handy.']
    # The next turn carries the conversation.
    chat({'message': 'Und von Italien?', 'session_id': session_id})
    assert [m['content'] for m in phone.calls[-1]['messages'][1:]] == [
        'Wie heißt die Hauptstadt von Frankreich?',
        'Hallo vom Handy.',
        'Und von Italien?',
    ]


def test_thinking_is_not_shown(phone):
    use()
    phone.reply = '<think>\nerst überlegen\n</think>\n\nParis.'
    events = chat({'message': 'Hauptstadt von Frankreich?'})
    assert ''.join(event['delta'] for event in events if 'delta' in event) == 'Paris.'


def test_the_answer_arrives_word_by_word_and_its_time_is_measured(phone):
    use()
    phone.reply = '<think>\n\n</think>\n\nParis ist die Hauptstadt.'
    phone.pieces = [b'<thi', b'nk>\n\n</think>\n\n', b'Paris', b' ist die', b' Hauptstadt.']
    events = chat({'message': 'Hauptstadt von Frankreich?'})
    deltas = [event['delta'] for event in events if 'delta' in event]
    assert len(deltas) > 1 and deltas[0] == 'Paris' and ''.join(deltas) == 'Paris ist die Hauptstadt.'
    measured = runtime.measured_seconds()
    assert set(measured) == {MODEL} and 0 < measured[MODEL] < 60
    listed = asyncio.run(local_models.local_models(owner='alice'))
    reason = next(item['reason'] for item in listed['models'] if item['id'] == MODEL)
    assert reason.endswith('je Antwort (gemessen).'), reason


def test_half_a_thinking_mark_is_not_shown():
    assert phone_model._visible('<thi') == ''
    assert phone_model._visible('<think>\nüberlegen') == ''
    assert phone_model._visible('<think>x</think>\n\nHallo <') == 'Hallo '
    assert phone_model._visible('Hallo') == 'Hallo'


@pytest.mark.parametrize(
    'message',
    [
        'Trag morgen um 10 Uhr einen Termin beim Zahnarzt in meinen Kalender ein.',
        'Was ist neu in meinem Postfach?',
        'Erinnere mich morgen an den Müll.',
        'Lege eine neue Aufgabe an: Steuer machen',
        'Schick die Mail an Klara ab.',
        'Such im Internet nach dem Wetter.',
    ],
)
def test_a_request_that_needs_tools_gets_one_plain_sentence(phone, message):
    use()
    events = chat({'message': message})
    assert not [event for event in events if event.get('error')], events
    assert ''.join(event['delta'] for event in events if 'delta' in event) == phone_model.TEXT_ONLY
    assert phone.calls == []  # the model is not even asked


@pytest.mark.parametrize(
    'message',
    ['Schreib mir eine kurze Mail an meinen Chef, dass ich krank bin.', 'Was ist ein Kalender?', 'Erzähl einen Witz.'],
)
def test_plain_writing_is_not_mistaken_for_a_tool_request(message):
    assert not phone_model.needs_tools(message)


def test_deep_research_says_plainly_what_the_phone_model_cannot_do(phone):
    use()
    with pytest.raises(HTTPException) as refused:
        chat({'message': 'Recherchiere Wärmepumpen', 'mode': 'deep_research'})
    assert refused.value.status_code == 409 and refused.value.detail == phone_model.TEXT_ONLY
    with pytest.raises(HTTPException) as research:
        asyncio.run(
            model_roles.set_model_roles(
                request(
                    'alice',
                    {'roles': {'research': {'provider': 'phone', 'model': NAME, 'base_url': phone_model.BASE_URL}}},
                )
            )
        )
    assert research.value.status_code == 422 and research.value.detail == phone_model.TEXT_ONLY


def test_stop_cancels_the_native_answer(phone):
    from myai.run_lifecycle import cancel_run

    use()
    phone.reply = None

    async def scenario():
        phone.started = asyncio.Event()
        loop = asyncio.get_running_loop()
        started = phone.started
        phone.started = type('Started', (), {'set': lambda self: loop.call_soon_threadsafe(started.set)})()
        response = await assistant.chat(
            request('alice', {'provider': 'phone', 'message': 'Erzähl eine lange Geschichte.'})
        )
        chunks = []

        async def read():
            async for chunk in response.body_iterator:
                chunks.append(chunk)

        reader = asyncio.create_task(read())
        await asyncio.wait_for(started.wait(), 5)
        run = next(json.loads(c[6:]) for c in chunks if '"run_started"' in c)
        assert await cancel_run('alice', run['run_id'], run['run_token'])
        await asyncio.wait_for(reader, 5)
        return _events(chunks)

    events = asyncio.run(scenario())
    assert phone.cancelled and phone.closed == 1
    assert any(event.get('error') == 'Antwort gestoppt.' for event in events), events


def test_a_long_conversation_is_cut_to_the_phone_window():
    long_turns = [
        {'role': 'user' if i % 2 == 0 else 'assistant', 'content': f'Turn {i} ' + 'x' * 2000} for i in range(12)
    ]
    messages = [
        {'role': 'system', 'content': 'Antworte auf Deutsch.'},
        *long_turns,
        {'role': 'user', 'content': 'Jetzt?'},
    ]
    prepared, reply = phone_model.prepare(messages, MODEL, max_tokens=4096)
    assert reply == runtime.MAX_OUTPUT_TOKENS
    assert prepared[0]['role'] == 'system' and 'Antworte auf Deutsch.' in prepared[0]['content']
    assert prepared[-1] == {'role': 'user', 'content': 'Jetzt?'}
    assert prepared[1]['role'] == 'user' and 2 < len(prepared) < len(messages)
    from myai.engine.model_context import estimate_tokens

    assert estimate_tokens(prepared) + reply <= runtime.CONTEXT_LENGTH
    with pytest.raises(HTTPException) as too_long:
        phone_model.prepare([{'role': 'user', 'content': 'y' * 20000}], MODEL, max_tokens=1024)
    assert too_long.value.status_code == 413 and too_long.value.detail == phone_model.TOO_LONG


def test_a_large_memory_takes_neither_itself_nor_the_conversation_away(phone):
    from myai import turn_preview
    from myai.engine import constants

    use()
    entries = [{'id': f'm{i}', 'owner': 'alice', 'text': f'Satz {i}: ' + 'Wald ' * 14} for i in range(95)]
    with open(constants.MEMORY_FILE, 'w', encoding='utf-8') as file:
        json.dump([*entries, {'id': 'hund', 'owner': 'alice', 'text': 'Der Hund heißt Bello.', 'pinned': True}], file)
    assert 7000 < sum(len(entry['text']) for entry in entries) < 8000
    first = chat({'message': 'Merke: Paris.', 'context': {'memories': True}})
    sid = next(event['session_id'] for event in first if 'session_id' in event)
    body = {'message': 'Und der Wald?', 'session_id': sid, 'context': {'memories': True}}
    chat(body)
    sent = [message['content'] for message in phone.calls[-1]['messages']]
    assert 'Merke: Paris.' in sent and 'Hallo vom Handy.' in sent and sent[-1] == 'Und der Wald?'
    memories = '\n'.join(text for text in sent[1:] if text.startswith('['))
    assert 'Bello' in memories and memories.count('Wald ') * 5 < phone_model.MEMORY_CHARS
    # The preview shows exactly what goes along, and nothing of it as „immer“.
    body = {'provider': 'phone', 'model': NAME, 'base_url': phone_model.BASE_URL, 'timezone': 'Europe/Berlin', **body}
    asked = request('alice', body)
    asked.headers = {}
    shown = asyncio.run(turn_preview.preview(asked))
    listed = [item for item in shown['items'] if item['kind'] == 'memory']
    assert listed and all(item['fits'] and item['name'] in memories for item in listed)


def test_what_is_too_large_is_skipped_and_the_conversation_comes_first():
    def source(text):
        return {'role': 'user', 'content': text, 'metadata': {'trusted': True, 'source': 'relevante Erinnerung'}}

    talk = [
        {'role': 'user', 'content': 'Erste Frage'},
        {'role': 'assistant', 'content': 'Erste Antwort'},
    ]
    large, small = source('Wald ' * 4000), source('Ich heiße Lea.')
    rules = {'role': 'system', 'content': 'Regel. ' * 3000}
    messages = [rules, {'role': 'system', 'content': 'Antworte auf Deutsch.'}, *talk, large, small, talk[0]]
    prepared, _reply = phone_model.prepare(messages, MODEL, max_tokens=1024)
    assert [message['content'] for message in prepared[1:]] == [
        'Erste Frage',
        'Erste Antwort',
        'Ich heiße Lea.',
        'Erste Frage',
    ]
    # A too long instruction yields, the others stay.
    assert 'Antworte auf Deutsch.' in prepared[0]['content'] and 'Regel.' not in prepared[0]['content']
    long_talk = [{'role': role, 'content': 'x' * 1500} for role in ('user', 'assistant') * 8]
    prepared, _reply = phone_model.prepare([*long_talk, source('y' * 1500), talk[0]], MODEL, max_tokens=1024)
    assert len(prepared) > 4 and not any('y' in message['content'][:5] for message in prepared)


def test_the_phone_model_stays_on_the_phone(phone):
    from myai.app import device_preference_records as records

    use()
    assert not model_setup.shared_provider('phone') and model_setup.on_device(phone_model.BASE_URL)
    prefs = prefs_routes._load_for_user('alice')
    assert prefs['myai_model_roles']['main']['provider'] == 'phone'
    exported, blocked = records.export_with_blocked(prefs, limit=50)
    assert 'model-role-main' in blocked and not any(item['id'] == 'model-role-main' for item in exported)
    assert 'model-provider-phone' not in {item['id'] for item in exported}
    with pytest.raises(ValueError):
        model_setup.clean_role('main', {'provider': 'phone', 'model': NAME, 'base_url': phone_model.BASE_URL})


def test_mail_on_the_phone_chat_model_runs_on_the_phone(phone):
    from myai import mail_model

    use()
    record = asyncio.run(mail_model.get('alice'))
    assert record['kind'] == 'android-llama' and record['model_id'] == MODEL


def test_the_pc_lists_no_phone_model(monkeypatch, tmp_path, database):  # noqa: F811
    _isolate(monkeypatch, tmp_path)
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    assert 'phone' not in providers()
    assert assistant.read_provider('alice', 'phone') is None


def test_an_ollama_model_used_on_the_pc_can_chat(monkeypatch, tmp_path, database):  # noqa: F811
    """Desktop: „Verwenden“ gives the model a window, so the chat no longer refuses it."""
    from myai.context_usage import window_info

    _isolate(monkeypatch, tmp_path)
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)

    async def ollama_state():
        return {'version': '0.20.0', 'installed': {'qwen3:4b'}}

    monkeypatch.setattr(local_models, 'ollama_state', ollama_state)
    result = asyncio.run(local_models.use(local_models.Use(model='qwen3-4b'), owner='alice'))
    assert result == {'selected': 'qwen3-4b', 'main': True}
    entry = providers()['local']
    assert entry['chat_ready'] and entry['model'] == 'qwen3:4b'
    record = assistant._request_model(
        'alice', {'provider': 'local', 'model_role': 'main', 'model': 'qwen3:4b', 'base_url': entry['base_url']}
    )
    assert window_info(record) == (local_models.OLLAMA_WINDOW, 'user_setting')
    calls = []

    async def loop(origin, model, messages, **kwargs):
        calls.append((origin, model, kwargs['context_length']))
        yield 'data: {"delta":"Hallo vom PC."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_agent_loop', loop)
    response = asyncio.run(
        assistant.chat(
            request(
                'alice',
                {
                    'provider': 'local',
                    'message': 'Hallo',
                    'model_role': 'main',
                    'model': 'qwen3:4b',
                    'base_url': entry['base_url'],
                },
            )
        )
    )
    events = _events(_collect(response))
    assert ''.join(event['delta'] for event in events if 'delta' in event) == 'Hallo vom PC.'
    assert calls == [('http://127.0.0.1:11434/api', 'qwen3:4b', local_models.OLLAMA_WINDOW)]
    # A window the person set stays.
    from myai.context_usage import target_key

    key = target_key({'provider': 'local', 'base_url': 'http://127.0.0.1:11434/api', 'model': 'qwen3:4b'})
    prefs_routes._update_for_user(
        'alice', lambda p: p['myai_context_windows'].update({key: 4096}), inherit_legacy=False
    )
    asyncio.run(local_models.use(local_models.Use(model='qwen3-4b'), owner='alice'))
    assert prefs_routes._load_for_user('alice')['myai_context_windows'][key] == 4096
