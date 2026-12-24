import asyncio

import pytest
from fastapi import HTTPException

import test_assistant_credentials  # synthetic environment only
from myai import context_usage, context_preferences, memory_recall
from myai.api import prefs_routes
from test_assistant_credentials import request


def test_unknown_window_is_not_reported_as_empty_or_zero_percent(monkeypatch):
    from myai.engine import model_context

    monkeypatch.setattr(model_context, '_context_cache', {})
    monkeypatch.setattr(model_context, '_lookup_known', lambda model: None)
    monkeypatch.setattr('myai.engine.settings.get_setting', lambda key, default=None: default)
    value = context_usage.snapshot(
        [{'role': 'user', 'content': 'Guten Morgen'}],
        {'base_url': 'https://api.together.xyz/v1', 'model': 'synthetic-model'},
        max_tokens=4096,
    )
    assert value['context_length'] is None and value['context_percent'] is None
    assert value['remaining_tokens'] is None and value['input_budget'] == context_usage.UNKNOWN_WINDOW_TARGET
    assert value['estimated'] and value['input_tokens'] > 0


def test_local_or_custom_instance_does_not_inherit_base_model_window(monkeypatch):
    from myai.engine import model_context

    monkeypatch.setattr(model_context, '_lookup_known', lambda model: 1000000)
    monkeypatch.setattr(model_context, '_context_cache', {('http://127.0.0.1:11434/v1', 'llama-test'): (1000000, True)})
    assert context_usage.window_info({'base_url': 'http://127.0.0.1:11434/v1', 'model': 'llama-test'}) == (
        None,
        'unknown',
    )
    assert context_usage.window_info({'base_url': 'https://own.example/v1', 'model': 'llama-test'}) == (None, 'unknown')


def test_schema_budget_reserves_answer_and_binds_target(monkeypatch):
    from myai.engine import model_context

    monkeypatch.setattr(
        model_context, '_context_cache', {('https://api.openai.com/v1', 'synthetic-model'): (8000, True)}
    )
    monkeypatch.setattr('myai.engine.settings.get_setting', lambda key, default=None: default)
    record = {'base_url': 'https://api.openai.com/v1', 'model': 'synthetic-model'}
    messages = [{'role': 'user', 'content': 'Frage'}]
    plain = context_usage.snapshot(messages, record, max_tokens=4000)
    with_schema = context_usage.snapshot(messages, record, max_tokens=4000, tools=[{'description': 'x' * 14000}])
    assert plain['context_length'] == 8000 and plain['input_budget'] == 4000
    assert with_schema['input_tokens'] > plain['input_tokens'] and with_schema['tool_tokens'] > 0
    assert with_schema['over_budget'] and not plain['over_budget']
    assert with_schema['target'] == plain['target']
    assert (
        context_usage.snapshot(messages, {**record, 'base_url': 'https://own.example/v1'})['target'] != plain['target']
    )


def test_images_are_not_claimed_to_be_fully_counted():
    value = context_usage.snapshot(
        [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AA=='}}]}],
        {'base_url': 'https://own.example/v1', 'model': 'synthetic'},
    )
    assert value['images_unaccounted'] and not value['complete']


def test_breakdown_partitions_existing_estimate_without_exposing_content():
    from myai.engine.model_context import estimate_tokens
    from myai.engine.prompt_security import untrusted_context_message

    summary = untrusted_context_message('A summary', 'Previous decisions that should carry over.')
    summary['metadata']['context_kind'] = 'summary'
    messages = [
        {'role': 'system', 'content': 'Follow the selected instructions.'},
        summary,
        {'role': 'user', 'content': 'Can you help?'},
        untrusted_context_message('Selected memory', 'Synthetic source text.'),
        untrusted_context_message('tool execution results', 'Returned synthetic calendar data.'),
        {'role': 'assistant', 'tool_calls': [{'function': {'name': 'calendar', 'arguments': '{}'}}]},
    ]
    value = context_usage.snapshot(
        messages,
        {'base_url': 'https://own.example/v1', 'model': 'synthetic'},
        tools=[{'name': 'tool', 'description': 'protocol instruction'}],
    )
    assert value['input_breakdown'] == {
        'instructions': estimate_tokens(messages[:1]),
        'summary': estimate_tokens([messages[1]]),
        'conversation': estimate_tokens([messages[2]]),
        'sources': estimate_tokens([messages[3]]),
        'tool_exchange': estimate_tokens(messages[4:]),
        'tool_schemas': value['tool_tokens'],
    }
    assert value['input_tokens'] == estimate_tokens(messages) + value['tool_tokens']
    assert 'Synthetic' not in str(value)


def test_retrieval_options_are_typed_scoped_and_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'preferences.json'))
    for key, value in [
        ('myai_memory_threshold', 0.35),
        ('myai_memory_context_chars', 20000),
        ('myai_context_auto_compact', False),
        ('myai_context_compact_at', 0.75),
    ]:
        asyncio.run(context_preferences.set_preference(key, request('alice', {'value': value})))
    values = context_preferences.context_settings('alice')
    assert values['myai_memory_threshold'] == 0.35 and values['myai_memory_context_chars'] == 20000
    assert not values['myai_context_auto_compact']
    assert context_preferences.context_settings('bob')['myai_memory_threshold'] == memory_recall.DEFAULT_LEVEL
    assert context_preferences.context_settings('bob')['myai_context_compact_at'] == 0.95
    assert values['myai_context_compact_at'] == 0.75
    for key, value in [
        ('myai_memory_threshold', True),
        ('myai_memory_threshold', float('nan')),
        ('myai_memory_context_chars', 40001),
        ('myai_memory_context_chars', 1000.5),
        ('myai_context_auto_compact', 1),
        ('myai_context_compact_at', 1.0),
    ]:
        with pytest.raises(HTTPException) as error:
            asyncio.run(context_preferences.set_preference(key, request('alice', {'value': value})))
        assert error.value.status_code == 422
