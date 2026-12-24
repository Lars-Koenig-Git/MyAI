"""Device-local, owner-scoped unsent chat text and mail drafts."""

import json
import secrets
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, ValidationError
from sqlalchemy import Column, ForeignKey, Integer, String, Text, inspect, or_, select, update
from sqlalchemy.dialects.sqlite import insert
from starlette.concurrency import run_in_threadpool

from myai.base.database import Base, Session as ChatSession, SessionLocal
from myai.assistant import _owner
from myai.app.device_preview_routes import _browser

# A draft may be longer than one message (myai.assistant.MAX_MESSAGE_CHARS): a long paste is kept
# until the person shortens it or adds it as a file or document (Funktionsprüfung 3.12.).
MAX_TEXT_CHARS = 100000
MAX_REQUEST_BYTES = 524288
MAX_MAIL_REQUEST_BYTES = 1048576
# 'mail': the mail window of one chat conversation; 'mailbox': the mail window of the mail area.
DraftKind = Literal['chat', 'mail', 'mailbox']
MAIL_KINDS = ('mail', 'mailbox')
router = APIRouter(prefix='/api/myai/assistant/composer-draft')


class ComposerDraft(Base):
    __tablename__ = 'myai_composer_drafts'
    owner = Column(String, primary_key=True)
    scope = Column(String, primary_key=True)
    session_id = Column(String, ForeignKey('sessions.id', ondelete='CASCADE'), nullable=True)
    text = Column(Text, nullable=False)
    revision = Column(String(32), nullable=False)
    writer = Column(String(32))
    sequence = Column(Integer)


def init_store(db):
    ComposerDraft.__table__.create(db.connection(), checkfirst=True)


class DraftInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    session_id: StrictStr | None = Field(max_length=256)
    text: StrictStr
    expected_revision: StrictStr | None = Field(pattern=r'^[0-9a-f]{32}$')
    writer: StrictStr | None = Field(default=None, pattern=r'^[0-9a-f]{32}$')
    sequence: int | None = Field(default=None, strict=True, ge=1, le=9007199254740991)


class MailReply(BaseModel):
    """The mail a draft answers; recipients and thread come from it when the preview is built."""

    model_config = ConfigDict(extra='forbid')
    message_id: StrictStr = Field(min_length=1, max_length=250)
    all: StrictBool
    label: StrictStr = Field(max_length=1000)
    subject: StrictStr = Field(max_length=998)


class MailDraft(BaseModel):
    model_config = ConfigDict(extra='forbid')
    account: StrictStr = Field(pattern=r'^(?:mail-[0-9a-f]{64})?$')
    to: StrictStr = Field(max_length=8000)
    cc: StrictStr = Field(max_length=8000)
    bcc: StrictStr = Field(max_length=8000)
    subject: StrictStr = Field(max_length=998)
    body: StrictStr = Field(max_length=100000)
    # 'markdown': the body is the mail editor's Markdown (6.12.); a draft without it is plain text
    # from before and the window turns it into Markdown that shows the same text.
    body_format: Literal['markdown'] | None = None
    send_approval_id: StrictStr | None = Field(default=None, pattern=r'^[0-9a-f]{32}$')
    # The mail window's id for this mail (myai.mail_compose): whether „Senden“ asks first.
    compose_id: StrictStr | None = Field(default=None, pattern=r'^[0-9a-f]{32}$')
    reply: MailReply | None = None
    # How the mail was started, the quoted mail kept apart from the person's own text, and the
    # names of attachments the browser could not keep (they have to be attached again).
    mode: Literal['new', 'reply', 'replyAll', 'forward'] | None = None
    quote: StrictStr | None = Field(default=None, max_length=100000)
    attachment_names: list[Annotated[StrictStr, Field(min_length=1, max_length=180)]] = Field(
        default_factory=list, max_length=8
    )


def _scope(db, owner, session_id):
    if session_id is None:
        return 'new'
    chat = db.get(ChatSession, session_id)
    if (
        chat is None
        or chat.owner != owner
        or (chat.name or '').strip() in ('Nobody', 'Incognito')
        or chat.mode not in (None, 'chat', 'research')
    ):
        raise HTTPException(404, 'Chat nicht gefunden.')
    return 'session:' + session_id


def forget_mail_account(db, owner, account_id):
    """A removed mailbox takes its mail drafts along; they may quote its mail."""
    if not inspect(db.connection()).has_table(ComposerDraft.__tablename__):
        return
    rows = db.scalars(
        select(ComposerDraft).where(
            ComposerDraft.owner == owner, or_(ComposerDraft.scope == 'mailbox', ComposerDraft.scope.like('mail:%'))
        )
    )
    for row in rows.all():
        try:
            account = json.loads(row.text).get('account') if row.text else None
        except (ValueError, AttributeError):
            continue
        if account == account_id:
            db.delete(row)


def _draft_scope(db, owner, session_id, kind):
    if kind == 'mailbox':
        # One draft for the mail area, not tied to a chat.
        if session_id is not None:
            raise HTTPException(404, 'Chat nicht gefunden.')
        return 'mailbox'
    scope = _scope(db, owner, session_id)
    return 'mail:' + scope if kind == 'mail' else scope


@router.get('')
def get_draft(
    request: Request,
    session_id: str | None = Query(default=None, min_length=1, max_length=256),
    kind: DraftKind = 'chat',
    owner=Depends(_owner),
):
    _browser(request, owner)
    with SessionLocal() as db:
        scope = _draft_scope(db, owner, session_id, kind)
        row = db.get(ComposerDraft, (owner, scope))
        return {'text': row.text, 'revision': row.revision} if row else {'text': '', 'revision': None}


@router.put('')
async def put_draft(request: Request, kind: DraftKind = 'chat', owner=Depends(_owner)):
    _browser(request, owner)
    body = bytearray()
    limit = MAX_MAIL_REQUEST_BYTES if kind in MAIL_KINDS else MAX_REQUEST_BYTES
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, 'Entwurf ist zu groß.')
        body.extend(chunk)
    try:
        data = DraftInput.model_validate_json(body)
        if (
            data.session_id == ''
            or (kind == 'chat' and len(data.text) > MAX_TEXT_CHARS)
            or (data.writer is None) != (data.sequence is None)
        ):
            raise ValueError('invalid size')
        if kind in MAIL_KINDS and data.text:
            MailDraft.model_validate_json(data.text)
    except (ValidationError, ValueError, UnicodeError):
        raise HTTPException(422, 'Ungültiger Entwurf.') from None
    return await run_in_threadpool(_save_draft, owner, data, kind)


def _save_draft(owner, data, kind='chat'):
    revision = secrets.token_hex(16)
    with SessionLocal.begin() as db:
        connection = db.connection()
        if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql('BEGIN IMMEDIATE')
        scope = _draft_scope(db, owner, data.session_id, kind)
        values = dict(text=data.text, revision=revision, writer=data.writer, sequence=data.sequence)
        newer_for_writer = None
        if data.writer is not None:
            newer_for_writer = (ComposerDraft.writer == data.writer) & (ComposerDraft.sequence < data.sequence)
        if data.expected_revision is None:
            stmt = insert(ComposerDraft).values(owner=owner, scope=scope, session_id=data.session_id, **values)
            if newer_for_writer is None:
                stmt = stmt.on_conflict_do_nothing()
            else:
                stmt = stmt.on_conflict_do_update(
                    index_elements=['owner', 'scope'], set_=values, where=newer_for_writer
                )
        else:
            valid_revision = ComposerDraft.revision == data.expected_revision
            if newer_for_writer is not None:
                valid_revision = or_(
                    valid_revision & ComposerDraft.writer.is_distinct_from(data.writer), newer_for_writer
                )
            stmt = (
                update(ComposerDraft)
                .where(ComposerDraft.owner == owner, ComposerDraft.scope == scope, valid_revision)
                .values(**values)
            )
        if db.execute(stmt).rowcount != 1:
            raise HTTPException(409, 'Der Entwurf wurde inzwischen geändert.')
    return {'text': data.text, 'revision': revision}
