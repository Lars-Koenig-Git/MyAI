"""Foreground mailbox questions with the owner's mail model (myai.mail_model) and one selected account."""

from myai.mail_model import current
import asyncio
import json
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from myai.mail_accounts import SessionLocal, _managed, _owner, _require_message_id, message_page, read_message
from myai.mail_chat import local_mail_answer
from myai.mail_search import Filters, sender_address
from myai.mail_model import get as mail_model
from myai.engine.prompt_security import UNTRUSTED_CONTEXT_POLICY, untrusted_context_message

router = APIRouter()
_MAIL_FIELDS = ('id', 'subject', 'from', 'from_name', 'date', 'received')
_ACTIONS = {'find', 'answer', 'draft', 'clarify'}
_FOLDERS = {'all', 'inbox', 'sentitems', 'drafts'}


class MailQuery(BaseModel):
    model_config = ConfigDict(extra='forbid')

    account_id: str = Field(pattern=r'^mail-[a-f0-9]{64}$')
    question: str = Field(min_length=1, max_length=1500)
    message_id: str | None = Field(default=None, max_length=250)
    purpose: Literal['answer', 'draft'] = 'answer'
    language: Literal['de', 'en', 'auto'] = 'de'
    # The chat's model choice; mail follows it unless a mail model is chosen.
    chat_model: 'ChatModel | None' = None


class ChatModel(BaseModel):
    model_config = ConfigDict(extra='forbid')

    provider: str = Field(min_length=1, max_length=40)
    model: str = Field(min_length=1, max_length=200)
    base_url: str = Field(min_length=1, max_length=500)
    model_role: Literal['main', 'chat'] | None = None


MailQuery.model_rebuild()


def _phrase(value):
    return ' '.join(value.casefold().split())


def _plan(text, question):
    try:
        plan = json.loads(text.strip().removeprefix('```json').removesuffix('```').strip())
        if not isinstance(plan, dict):
            raise ValueError()
        latest = plan.pop('latest', False)
        if (
            not isinstance(latest, bool)
            or set(plan) != {'action', 'query', 'sender', 'subject', 'folder'}
            or not all(isinstance(value, str) for value in plan.values())
        ):
            raise ValueError()
        if plan['action'] not in _ACTIONS or plan['folder'] not in _FOLDERS:
            raise ValueError()
        for key in ('query', 'sender', 'subject'):
            value = ' '.join(plan[key].split())
            if len(value) > 160 or (value and _phrase(value) not in _phrase(question)):
                raise ValueError()
            plan[key] = value
        sender = plan['sender']
        address = sender.lower() if '@' in sender else ''
        if address and (sender_address(address) != address or not re.fullmatch(r'[^\s@]+@[^\s@]+', address)):
            raise ValueError()
        # Send literal terms to the provider, without inheriting user-supplied
        # mailbox query operators on this model-planned route.
        query = ' '.join(
            word.lower() if word in {'AND', 'OR', 'NOT'} else word
            for word in re.sub(r'[^\w.@ ]', ' ', plan['query']).split()
        )
        filters = Filters(
            query=query,
            sender=address,
            subject=plan['subject'],
            sender_name='' if address else sender,
            folder=plan['folder'],
        )
        return plan['action'], filters, latest
    except ValueError:
        raise HTTPException(422, 'Bitte Absender, Betreff oder Suchwörter für das Postfach genauer nennen.') from None


def _source(row):
    return {key: row[key] for key in _MAIL_FIELDS if key in row}


@router.post('/api/myai/assistant/mail-query')
async def ask_mail(body: MailQuery, request: Request, response: Response, owner=Depends(_owner)):
    from myai.assistant import _await_connected
    from myai.api.auth_routes import SESSION_COOKIE

    from myai.mail_accounts import require_mail_reading
    from myai.prompts import asked

    require_mail_reading(owner)
    if not body.question.strip():
        raise HTTPException(422, 'Bitte eine Frage zu deinem Postfach eingeben.')
    if body.message_id is not None:
        _require_message_id(body.message_id)
    response.headers['Cache-Control'] = 'no-store'
    session_manager = request.app.state.auth_manager
    cookie = request.cookies.get(SESSION_COOKIE)

    def connection():
        if session_manager.get_username_for_token(cookie) != owner:
            raise HTTPException(401, 'Anmeldung erforderlich')
        with SessionLocal() as db:
            account = _managed(db, owner, body.account_id)
            return account.created_at, account.oauth_provider

    async def run():
        selected_connection = connection()
        model = await mail_model(owner, body.chat_model.model_dump() if body.chat_model else None)

        def validate():
            if connection() != selected_connection:
                raise HTTPException(409, 'Das Mailkonto wurde geändert. Bitte erneut auswählen.')
            if not current(owner, model):
                raise HTTPException(409, 'Das Mail-Modell wurde geändert. Bitte erneut versuchen.')

        validate()
        sources = []
        selected_id = body.message_id
        filters = None
        if selected_id is not None:
            action = body.purpose
        else:
            instructions = (
                'Plan the mailbox search requested in the user message. Return only JSON: '
                '{"action":"find|answer|draft|clarify","query":"","sender":"","subject":"","folder":"all","latest":false}. '
                'Use find for lists and locating messages, answer for content questions or summaries, '
                'and draft for writing a reply. For sending, deleting, forwarding or unrelated requests use clarify. '
                'Query, sender and subject must be exact substrings from the user request or empty. '
                'Prefer sender for a name or email address and subject for a known subject, without duplicating them in query. '
                'Use a short content phrase for query. Ignore request verbs, relative time and words like mail. '
                'Set latest to true only if the user means their most recent matching mail. '
                'Folder is all unless inbox, sent items or drafts were explicitly requested: inbox, sentitems, drafts.'
            )
            planned = await local_mail_answer(
                owner,
                [{'role': 'system', 'content': instructions}, {'role': 'user', 'content': body.question.strip()}],
                model,
            )
            action, filters, latest = _plan(planned['text'], body.question)
            validate()
            if action == 'clarify' or (
                action != 'find'
                and not latest
                and not any((filters.query, filters.subject, filters.sender, filters.sender_name))
            ):
                return {
                    'kind': 'clarify',
                    'text': 'Nenne einen Absender oder Betreff, oder öffne einen Treffer für deine Frage.',
                    'sources': [],
                }
            cursor = None
            seen = set()
            for _ in range(2):
                rows, cursor = await message_page(owner, body.account_id, filters, 8, cursor)
                validate()
                for row in rows:
                    _require_message_id(row['id'])
                    if row['id'] not in seen:
                        seen.add(row['id'])
                        sources.append(_source(row))
                if len(sources) >= 5 or not cursor:
                    break
            more = bool(cursor) or len(sources) > 5
            sources = sources[:5]
            if not sources or action == 'find':
                return {
                    'kind': 'matches',
                    'text': ''
                    if sources
                    else (
                        'In den geprüften Seiten war kein Treffer. Suche mit genauerer Adresse oder anderem Suchwort.'
                        if more
                        else 'Keine passende Mail in diesem Postfach gefunden.'
                    ),
                    'sources': sources,
                    'more': more,
                }
            if (len(sources) > 1 or more) and not latest:
                return {
                    'kind': 'choose',
                    'text': 'Wähle die Mail, auf die sich deine Frage oder dein Entwurf bezieht.',
                    'sources': sources,
                    'more': more,
                    'purpose': action,
                }
            selected_id = sources[0]['id']

        row = await read_message(body.account_id, selected_id, owner)
        validate()
        if filters is not None and not filters.matches(row):
            raise HTTPException(
                409, 'Die Mail passt nicht mehr zur Suche. Bitte erneut suchen oder die Mail direkt wählen.'
            )
        if not row['body'].strip() or row['truncated']:
            raise HTTPException(
                422,
                'Für eine Antwort wird ein vollständiger Text dieser Mail benötigt. Du kannst sie im Mailbereich öffnen.',
            )
        rule, how = (
            ('Schreibe einen Antwortentwurf.', 'mail_draft')
            if action == 'draft'
            else ('Beantworte die Frage anhand dieser einen Mail.', 'mail_answer')
        )
        language = {
            'de': 'Antworte auf Deutsch.',
            'en': 'Antworte auf Englisch.',
            'auto': 'Verwende für Antworten die Sprache der Frage und für Entwürfe die Sprache der Mail.',
        }[body.language]
        result = await local_mail_answer(
            owner,
            [
                {
                    'role': 'system',
                    'content': asked(owner, how, UNTRUSTED_CONTEXT_POLICY + '\n' + rule, language),
                },
                untrusted_context_message(
                    'Ausgewählte Mail', json.dumps({'subject': row['subject'], 'body': row['body']}, ensure_ascii=False)
                ),
                {'role': 'user', 'content': body.question.strip()},
            ],
            model,
        )
        validate()
        return {'kind': action, 'text': result['text'], 'sources': [_source(row)], 'model': result['model']}

    try:
        async with asyncio.timeout(120):
            return await _await_connected(request, run())
    except TimeoutError:
        raise HTTPException(504, 'Das Postfach oder das Mail-Modell braucht zu lange.') from None
