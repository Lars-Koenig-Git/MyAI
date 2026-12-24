"""Answer a question about explicitly selected mail with the owner's mail model (myai.mail_model)."""

from myai.mail_model import current
import asyncio
import json
from contextlib import aclosing

from fastapi import HTTPException

from myai.mail_accounts import _offline_model, _require_message_id, read_message, require_connected_account


async def answer_selected_mail(account_id, message_ids, question, request, owner):
    # Validate independently of the HTTP model; callers must never widen the scope.
    if (
        not isinstance(owner, str)
        or not owner
        or not isinstance(message_ids, list)
        or not 1 <= len(message_ids) <= 3
        or not all(isinstance(i, str) for i in message_ids)
        or len(set(message_ids)) != len(message_ids)
        or not isinstance(question, str)
        or not 1 <= len(question.strip()) <= 1500
    ):
        raise HTTPException(422, 'Bitte eine Frage und bis zu drei verschiedene Nachrichten auswählen')
    for message_id in message_ids:
        _require_message_id(message_id)
    from myai.mail_accounts import require_mail_reading

    require_mail_reading(owner)

    from myai.assistant import _await_connected
    from myai.engine.prompt_security import UNTRUSTED_CONTEXT_POLICY, untrusted_context_message
    from myai.prompts import asked

    async def run():
        require_connected_account(owner, account_id)
        record = await _offline_model(owner)
        selected = []
        for message_id in message_ids:
            message = await read_message(account_id, message_id, owner)
            if not message['body'] or message['truncated']:
                raise HTTPException(422, 'Für die Auswertung werden vollständige Nachrichtentexte benötigt')
            selected.append({key: message[key] for key in ('id', 'subject', 'from', 'date', 'body')})
        if sum(len(m['body']) for m in selected) > 24000:
            raise HTTPException(413, 'Bitte weniger Nachrichten für eine Frage auswählen')
        require_connected_account(owner, account_id)
        if not current(owner, record):
            raise HTTPException(409, 'Das Mail-Modell wurde geändert. Bitte erneut versuchen.')
        messages = [
            {
                'role': 'system',
                'content': asked(
                    owner,
                    'mail_answer',
                    UNTRUSTED_CONTEXT_POLICY + '\nBeantworte die Frage anhand der ausgewählten Nachrichten. '
                    'Unterscheide sie anhand ihrer ID.',
                ),
            },
            untrusted_context_message('Ausgewählte Mails', json.dumps(selected, ensure_ascii=False)),
            {'role': 'user', 'content': question.strip()},
        ]
        result = await local_mail_answer(owner, messages, record)
        require_connected_account(owner, account_id)
        return {**result, 'message_ids': message_ids}

    try:
        async with asyncio.timeout(120):
            return await _await_connected(request, run())
    except TimeoutError:
        raise HTTPException(504, 'Das Mail-Modell braucht zu lange') from None


async def local_mail_answer(owner, messages, record):
    from myai.assistant import _with_context_window
    from myai.offline_model import with_context
    from myai.assistant_context import approved_model, without_thinking
    from myai.context_usage import snapshot, window_override, with_thinking_room
    from myai.engine.endpoint_resolver import build_headers
    from myai.engine.llm_core import stream_llm

    if not current(owner, record):
        raise HTTPException(409, 'Das Mail-Modell wurde geändert. Bitte erneut versuchen.')
    if record.get('kind') == 'android-llama':
        effective = with_context(owner, record)
        from myai.app.android_local_model import answer

        limit = snapshot(messages, effective, max_tokens=1024, phase='request')
        if not limit['context_length'] or limit['input_tokens'] > limit['input_budget']:
            raise HTTPException(
                413, 'Bitte weniger Nachrichten oder ein Mail-Modell mit größerem Kontextfenster wählen'
            )
        output = await answer(owner, record, messages, max_tokens=1024)
        if not current(owner, record):
            raise HTTPException(409, 'Das Mail-Modell wurde geändert. Bitte erneut versuchen.')
        if not isinstance(output, str) or not output.strip() or len(output) > 12000:
            raise HTTPException(502, 'Das Mail-Modell lieferte keinen vollständigen Text')
        return {'text': output.strip(), 'model': record['model']}
    url, model = record['base_url'], record['model']
    effective = _with_context_window(owner, {**record, 'provider': record.get('provider', 'local')})
    target = approved_model.set((url, model))
    window = window_override.set(effective)
    from myai.usage_costs import payer

    paying = payer.set(owner)
    try:
        answer_tokens = with_thinking_room(effective, 1024)
        limit = snapshot(messages, effective, max_tokens=answer_tokens, phase='request')
        if not limit['context_length'] or limit['input_tokens'] > limit['input_budget']:
            raise HTTPException(
                413, 'Bitte weniger Nachrichten oder ein Mail-Modell mit größerem Kontextfenster wählen'
            )
        output, complete = '', False
        async with aclosing(
            stream_llm(
                url,
                model,
                messages,
                headers=build_headers(record['key'], url),
                temperature=0.2,
                max_tokens=answer_tokens,
            )
        ) as stream:
            async for chunk in stream:
                if chunk.startswith('event: error'):
                    raise HTTPException(502, 'Das Mail-Modell konnte die Mails nicht auswerten')
                for line in chunk.splitlines():
                    if line == 'data: [DONE]':
                        complete = True
                    elif line.startswith('data: {'):
                        try:
                            value = json.loads(line[6:])
                        except ValueError:
                            raise HTTPException(502, 'Das Mail-Modell lieferte ungültige Daten') from None
                        if not isinstance(value, dict):
                            raise HTTPException(502, 'Das Mail-Modell lieferte ungültige Daten')
                        if value.get('error'):
                            raise HTTPException(502, 'Das Mail-Modell konnte die Mails nicht auswerten')
                        if isinstance(value.get('delta'), str) and not value.get('thinking'):
                            output += value['delta']
                            if len(output) > 12000:
                                raise HTTPException(502, 'Das Mail-Modell lieferte zu viel Text')
        if not complete or not output.strip():
            raise HTTPException(502, 'Das Mail-Modell lieferte keinen vollständigen Text')
        if not current(owner, record):
            raise HTTPException(409, 'Das Mail-Modell wurde geändert. Bitte erneut versuchen.')
        return {'text': without_thinking(output).strip(), 'model': model}
    finally:
        window_override.reset(window)
        approved_model.reset(target)
        payer.reset(paying)
