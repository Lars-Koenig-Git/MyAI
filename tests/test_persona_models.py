"""P1: own personalities answer with their own model."""

import test_assistant_credentials  # noqa: F401  synthetic environment and import path
from assistant_patch import patch_assistant

import asyncio  # noqa: E402

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from myai import assistant  # noqa: E402


class Body:
    def __init__(self, value):
        self.value = value

    async def json(self):
        return self.value


def test_each_personality_keeps_its_own_model(monkeypatch):
    prefs = {}
    patch_assistant(monkeypatch, '_owner', lambda request: 'alice')
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: prefs.get(owner, {}))
    monkeypatch.setattr(
        'myai.api.prefs_routes._update_for_user',
        lambda owner, change, inherit_legacy: change(prefs.setdefault(owner, {})),
    )
    patch_assistant(
        monkeypatch,
        'read_provider',
        lambda owner, name: (
            {'model': 'm', 'key': 'k', 'base_url': 'https://x', 'models': []} if name == 'openai' else None
        ),
    )
    put = lambda value: asyncio.run(assistant.set_persona_model(Body(value)))  # noqa: E731
    assert put({'template_id': 'user-analyst', 'provider': 'openai'})['provider'] == 'openai'
    assert assistant.get_persona_models(None) == {'models': {'user-analyst': 'openai'}}
    for bad, code in (
        ({'template_id': 'brainstorm', 'provider': 'openai'}, 422),
        ({'template_id': 'user-a', 'provider': 'nope'}, 422),
        ({'template_id': 'user-a', 'provider': 'together'}, 409),
    ):
        with pytest.raises(HTTPException) as refused:
            put(bad)
        assert refused.value.status_code == code
    put({'template_id': 'user-analyst', 'provider': ''})
    assert assistant.get_persona_models(None) == {'models': {}}
