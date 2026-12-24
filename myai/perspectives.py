"""Perspektiven (B1): one question, several of the person's models side by side.

Odysseus compared two models through its own chat stream. MyAI asks only the
models the person ticks for this question, each without tools, memories or
other context, and keeps nothing: the comparison is a look, not a chat turn.
"""

import asyncio
from contextlib import aclosing
from datetime import datetime
import json
import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictStr

router = APIRouter(prefix='/api/myai/assistant/perspectives')
logger = logging.getLogger(__name__)
MAX_MODELS = 3
MAX_CHARS = 8000
TIMEOUT = 120


class Question(BaseModel):
    model_config = ConfigDict(extra='forbid')
    message: StrictStr = Field(min_length=1, max_length=4000)
    providers: list[StrictStr] = Field(min_length=2, max_length=MAX_MODELS)
    timezone: StrictStr | None = Field(default=None, max_length=80)


def _records(owner, providers):
    from myai import phone_model
    from myai.assistant import _PROVIDER_SPECS, _request_model

    if len(set(providers)) != len(providers):
        raise HTTPException(422, 'Bitte verschiedene Modelle wählen.')
    records = []
    for provider in providers:
        if provider not in _PROVIDER_SPECS:
            raise HTTPException(422, 'Unbekanntes Modell.')
        if provider == phone_model.PROVIDER:
            raise phone_model.unsupported('Perspektiven')
        record = _request_model(owner, {'provider': provider})
        if not record or not record['model'] or (_PROVIDER_SPECS[provider]['requires_api_key'] and not record['key']):
            raise HTTPException(409, f'{_PROVIDER_SPECS[provider]["label"]} ist nicht eingerichtet.')
        records.append((provider, _PROVIDER_SPECS[provider]['label'], record))
    return records


async def _answer(owner, label, record, message, today):
    """One model's answer; an error stays with that model."""
    from myai.assistant_context import approved_model
    from myai.context_usage import with_thinking_room
    from myai.engine.endpoint_resolver import build_headers
    from myai.engine.llm_core import stream_llm
    from myai.prompts import asked

    url, model = record['base_url'], record['model']
    messages = [
        {
            'role': 'system',
            'content': asked(owner, 'perspectives', after=f'Heute ist {today}. Du hast keine Werkzeuge.'),
        },
        {'role': 'user', 'content': message},
    ]
    token = approved_model.set((url, model))
    parts, done = [], False
    try:
        async with asyncio.timeout(TIMEOUT):
            async with aclosing(
                stream_llm(
                    url,
                    model,
                    messages,
                    headers=build_headers(record['key'], url),
                    max_tokens=with_thinking_room(record, 2000),
                )
            ) as stream:
                async for chunk in stream:
                    if chunk.startswith('event: error'):
                        raise RuntimeError
                    if chunk.startswith('data: [DONE]'):
                        done = True
                        continue
                    if not chunk.startswith('data: '):
                        continue
                    try:
                        event = json.loads(chunk[6:])
                    except ValueError:
                        continue
                    if event.get('error'):
                        raise RuntimeError
                    if isinstance(event.get('delta'), str) and not event.get('thinking'):
                        parts.append(event['delta'])
                        if sum(map(len, parts)) > MAX_CHARS:
                            parts.append(' …')
                            done = True
                            break
    except TimeoutError:
        return {'error': f'{label} hat nicht rechtzeitig geantwortet.'}
    except Exception as error:  # noqa: BLE001 - one failing model must not hide the others
        logger.warning('Perspektive %s ohne Antwort: %s', label, type(error).__name__)
        return {'error': f'{label} hat keine Antwort geliefert. Bitte Anbieter prüfen.'}
    finally:
        approved_model.reset(token)
    text = ''.join(parts).strip()
    if not done or not text:
        return {'error': f'{label} hat keine vollständige Antwort geliefert.'}
    return {'text': text}


@router.post('')
async def compare(body: Question, request: Request):
    from myai.assistant import _owner
    from myai.app.backup_gate import BackupBusy, gate
    from myai.engine.user_time import resolve_user_timezone

    owner = _owner(request)
    try:
        zone = resolve_user_timezone(body.timezone or 'Europe/Berlin')
    except Exception:  # noqa: BLE001 - an unknown zone only changes the date line
        zone = None
    today = datetime.now(zone).strftime('%d.%m.%Y')
    from myai.usage_costs import payer

    paying = payer.set(owner)
    try:
        with gate.request():
            # Keys are read inside the gate: never during a restore.
            records = _records(owner, body.providers)
            answers = await asyncio.gather(
                *(_answer(owner, label, record, body.message, today) for _, label, record in records)
            )
    except BackupBusy as error:
        raise HTTPException(409, str(error)) from None
    finally:
        payer.reset(paying)
    return {
        'answers': [
            {'provider': provider, 'label': label, 'model': record['model'], **answer}
            for (provider, label, record), answer in zip(records, answers)
        ]
    }
