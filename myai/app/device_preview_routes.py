"""One-shot, authenticated comparison of notes on two personal devices."""

import hashlib
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from sqlalchemy.exc import SQLAlchemyError

from myai.base.database import Note, SessionLocal
from myai import away_notices
from myai.assistant import _owner
from myai.app import account_store, tailnet
from myai.app import device_key_transfer as keys
from myai.app.device_attachment_transfer import discard_partial
from myai.app.direct_note_preview import snapshot
from myai.app.direct_note_session import PreviewSession, persistent_identity
from myai.app.device_sync_operation import DeviceSync
from myai.app.device_sync_store import (
    get_identity,
    list_peers,
    read_away,
    read_away_proof,
    read_peer,
    remove_peer,
    save_peer,
)

router = APIRouter(prefix='/api/myai/assistant/devices/preview')
_ACTIVE = {'ready', 'starting', 'listening', 'connecting', 'finishing'}
_ENTRIES_LOCK = threading.Lock()
_ENTRY_LIFETIME = 600


@dataclass
class Entry:
    owner: str
    browser: bytes
    session: PreviewSession
    created_at: float


_entries: dict[str, Entry] = {}


class StartRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['compare', 'sync'] = 'compare'


class KeyChoice(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: StrictStr = Field(pattern=r'^[a-z0-9][a-z0-9-]{0,63}$')


class ConflictChoice(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: StrictStr = Field(pattern=r'^[a-f0-9]{64}$')


class Peer(BaseModel):
    model_config = ConfigDict(extra='forbid')
    host: StrictStr = Field(min_length=1, max_length=45)
    port: StrictInt = Field(ge=0, le=65535)
    certificate: StrictStr = Field(min_length=1, max_length=4096)
    fingerprint: StrictStr = Field(pattern=r'^[a-fA-F0-9]{64}$')

    def connection(self):
        return {
            'host': self.host,
            'port': self.port,
            'peer_certificate': self.certificate,
            'peer_fingerprint': self.fingerprint,
        }


def _browser(request, owner):
    auth = getattr(request.app.state, 'auth_manager', None)
    token = request.cookies.get('odysseus_session')
    if not auth or not token or auth.get_username_for_token(token) != owner:
        raise HTTPException(401, 'Bitte melde dich für den Gerätevergleich an.')
    return hashlib.sha256(token.encode('utf-8')).digest(), lambda: auth.get_username_for_token(token) == owner


def _entry(preview_id, request, owner):
    browser, _ = _browser(request, owner)
    with _ENTRIES_LOCK:
        entry = _entries.get(preview_id)
        if entry and entry.owner == owner and secrets.compare_digest(entry.browser, browser):
            return entry.session
    raise HTTPException(404, 'Vergleich nicht gefunden. Starte einen neuen Vergleich.')


def manual_active(owner):
    with _ENTRIES_LOCK:
        return any(
            entry.owner == owner and entry.session.status(include_result=False)['state'] in _ACTIVE
            for entry in _entries.values()
        )


@router.post('', status_code=201)
def create(request: Request, options: StartRequest | None = None, owner=Depends(_owner)):
    browser, authorize = _browser(request, owner)
    with _ENTRIES_LOCK:
        now = time.monotonic()
        for key, entry in list(_entries.items()):
            if now - entry.created_at > _ENTRY_LIFETIME:
                entry.session.stop()
                del _entries[key]
        for entry in _entries.values():
            if entry.owner == owner:
                state = entry.session.status(include_result=False)['state']
                if state in _ACTIVE or (entry.session.transfers_records and state == 'complete'):
                    raise HTTPException(
                        409,
                        'Für dieses Profil läuft bereits eine Geräteverbindung. Beende sie oder warte auf ihren Ablauf.',
                    )
        # Keep at most one completed result per browser profile. Nothing is written to disk.
        for key, entry in list(_entries.items()):
            if entry.owner == owner:
                entry.session.stop()
                del _entries[key]
        if len(_entries) >= 16:
            raise HTTPException(429, 'Zu viele Gerätevergleiche. Versuche es später erneut.')
        try:
            with SessionLocal.begin() as db:
                if options is not None and options.mode == 'sync':
                    memory = getattr(request.app.state, 'device_memory', None)
                    uploads = getattr(request.app.state, 'device_uploads', None)
                    gallery = getattr(request.app.state, 'device_gallery', None)
                    skills = getattr(request.app.state, 'device_skills', None)
                    preferences = getattr(request.app.state, 'device_preferences_path', None)
                    payload = {
                        'synchronize': DeviceSync(
                            owner,
                            SessionLocal,
                            memory_manager=memory,
                            upload_store=uploads,
                            preferences_path=preferences,
                            gallery_store=gallery,
                            skills_manager=skills,
                        ),
                        'identity': get_identity(db, owner, persistent_identity),
                    }
                else:
                    payload = {'notes': snapshot(db, Note, owner=owner)}
            session = PreviewSession(owner=owner, authorize=authorize, ready_timeout=240, **payload)
        except (ValueError, SQLAlchemyError, OSError):
            raise HTTPException(
                422, 'Die lokalen Daten konnten nicht für die Geräteverbindung vorbereitet werden.'
            ) from None
        key = secrets.token_urlsafe(24)
        _entries[key] = Entry(owner, browser, session, now)
        return {'id': key, **session.offer}


@router.post('/{preview_id}/listen')
def listen(preview_id: str, peer: Peer, request: Request, owner=Depends(_owner)):
    session = _entry(preview_id, request, owner)
    if peer.port != 0:
        raise HTTPException(422, 'Beim Warten wählt MyAI den Port.')
    try:
        return session.start_listener(**peer.connection())
    except (ValueError, OSError):
        raise HTTPException(
            422, 'Vergleiche den Gerätecode und prüfe die lokale IP-Adresse. Starte bei Bedarf einen neuen Vergleich.'
        ) from None


@router.post('/{preview_id}/connect')
def connect(preview_id: str, peer: Peer, request: Request, owner=Depends(_owner)):
    session = _entry(preview_id, request, owner)
    try:
        session.start_connect(**peer.connection())
    except (ValueError, OSError):
        raise HTTPException(
            422, 'Vergleiche den Gerätecode und prüfe Adresse und Port. Starte bei Bedarf einen neuen Vergleich.'
        ) from None
    return {'state': 'connecting'}


@router.get('/{preview_id}')
def status(preview_id: str, request: Request, owner=Depends(_owner)):
    session = _entry(preview_id, request, owner)
    value = session.status()
    result = value.get('result')
    response = {'state': value['state']}
    if result is not None and value['state'] == 'complete':
        if session.transfers_records:
            return {**response, 'sync': result}
        same = sum(item['status'] == 'already_equal' for item in result)
        response['matching'] = same
        response['different'] = len(result) - same
    return response


@router.get('/paired/list')
def paired(request: Request, owner=Depends(_owner)):
    _browser(request, owner)
    with SessionLocal() as db:
        peers = list_peers(db, owner)
        aways = {
            peer['pin_hex']: (read_away(db, owner, peer['pin_hex']), read_away_proof(db, owner, peer['pin_hex']))
            for peer in peers
        }
    runner = getattr(request.app.state, 'device_sync', None)
    here = tailnet.own_address()
    return {
        'devices': [
            {**_paired_status(owner, device, runner), 'away': _away(owner, device, runner, here, aways)}
            for device in peers
        ]
    }


def _away(owner, peer, runner, here, aways):
    """„Auch unterwegs verbinden“: set up once both devices have told each other their Tailscale address, and only
    a checked connection between just these two addresses says that it works."""
    there, proven = aways[peer['pin_hex']]
    if there is None:
        state = 'setup'
    elif here is None:
        state = 'off'
    elif runner is not None and runner.unreachable(owner, peer['pin_hex']):
        state = 'unreachable'
    elif proven == f'{here} {there}':
        state = 'ready'
    elif runner is not None and runner.proof_failed(owner, peer['pin_hex'], f'{here} {there}'):
        state = 'blocked'
    else:
        state = 'untried'
    return {'state': state, 'here': here, 'there': there}


def _paired_status(owner, peer, runner):
    pin = peer['pin_hex']
    last = runner.result(owner, pin) if runner else None
    queued = peer['choices']
    shown = set()
    if last and last.get('conflict_details'):
        details = []
        for row in last['conflict_details']:
            resolution = row.get('resolution')
            if resolution and resolution['token'] == queued.get(_conflict_key(row)):
                row = {**row, 'resolution': {**resolution, 'state': 'queued'}}
                shown.add(_conflict_key(row))
            details.append(row)
        last = {**last, 'conflict_details': details}
    return {
        'pin_hex': pin,
        'role': peer['role'],
        'host': peer['host'],
        'port': peer['port'],
        'last': last,
        'pending_conflict_choices': [
            {'kind': key[0], 'reference': key[1], 'token': queued[key]} for key in sorted(queued.keys() - shown)[:24]
        ],
        'pending_conflict_count': len(queued) - len(shown),
        'keys': keys.status(owner, pin),
    }


def _conflict_key(row):
    return ('note' if row['kind'] == 'task' else row['kind'], row['reference'])


def _paired_pin(pin):
    if len(pin) != 64 or any(char not in 'abcdef0123456789' for char in pin):
        raise HTTPException(404, 'Gekoppeltes Gerät nicht gefunden.')


def _change_choice(owner, pin, change):
    try:
        with SessionLocal.begin() as db:
            peer = read_peer(db, owner, pin)
            if peer is None:
                raise HTTPException(404, 'Gekoppeltes Gerät nicht gefunden.')
            updated = change(dict(peer['choices']))
            if updated != peer['choices']:
                save_peer(
                    db,
                    owner,
                    peer['certificate'],
                    pin,
                    peer['baseline'],
                    expected=peer,
                    role=peer['role'],
                    host=peer['host'],
                    port=peer['port'],
                    pending=peer['pending'],
                    choices=updated,
                )
    except (ValueError, SQLAlchemyError):
        raise HTTPException(409, 'Der Abgleich wurde inzwischen geändert. Aktualisiere die Geräteübersicht.') from None


@router.post('/paired/{pin}/conflicts')
def choose_conflict(pin: str, body: ConflictChoice, request: Request, owner=Depends(_owner)):
    _browser(request, owner)
    _paired_pin(pin)
    runner = getattr(request.app.state, 'device_sync', None)
    last = runner.result(owner, pin) if runner else None
    detail = next(
        (
            item
            for item in (last or {}).get('conflict_details', ())
            if item.get('resolution', {}).get('token') == body.token
        ),
        None,
    )

    def queue(choices):
        if detail is None:
            raise HTTPException(409, 'Diese Fassung ist nicht mehr aktuell. Vergleiche die Einträge erneut.')
        choices[_conflict_key(detail)] = body.token
        return choices

    _change_choice(owner, pin, queue)
    return {'state': 'queued'}


@router.delete('/paired/{pin}/conflicts/{token}')
def cancel_conflict(pin: str, token: str, request: Request, owner=Depends(_owner)):
    _browser(request, owner)
    _paired_pin(pin)

    def cancel(choices):
        updated = {key: value for key, value in choices.items() if value != token}
        if updated == choices:
            raise HTTPException(404, 'Diese Vormerkung ist nicht mehr offen.')
        return updated

    _change_choice(owner, pin, cancel)
    return {'state': 'cancelled'}


@router.post('/paired/wake', status_code=202)
def wake(request: Request, owner=Depends(_owner)):
    """The person opened MyAI or the device list: connect now instead of waiting out a long pause."""
    _browser(request, owner)
    runner = getattr(request.app.state, 'device_sync', None)
    if runner is not None:
        with SessionLocal() as db:
            for peer in list_peers(db, owner):
                runner.wake(owner, peer['pin_hex'])
    return {'state': 'waiting'}


@router.get('/paired/keys')
def local_keys(request: Request, owner=Depends(_owner)):
    """U6: which keys this device can send, and the latest keys it took over. Never a key value."""
    _browser(request, owner)
    with SessionLocal() as db:
        return {'keys': keys.local_keys(db, owner), 'received': keys.received_notices(db, owner)}


@router.post('/paired/{pin}/keys', status_code=202)
def send_key(pin: str, body: KeyChoice, request: Request, owner=Depends(_owner)):
    """U6: send one key to one paired device with the next connection, after the person confirmed."""
    _browser(request, owner)
    _paired_pin(pin)
    try:
        with SessionLocal() as db:
            keys.queue(db, owner, pin, body.name)
    except KeyError:
        raise HTTPException(409, 'Dieser Schlüssel ist auf diesem Gerät nicht gespeichert.') from None
    except LookupError:
        raise HTTPException(404, 'Gekoppeltes Gerät nicht gefunden.') from None
    runner = getattr(request.app.state, 'device_sync', None)
    if runner is not None:
        runner.wake(owner, pin)
    return {'state': 'waiting'}


@router.delete('/paired/{pin}')
def unpair(pin: str, request: Request, owner=Depends(_owner)):
    _browser(request, owner)
    _paired_pin(pin)
    with SessionLocal.begin() as db:
        expected = read_peer(db, owner, pin)
        removed = remove_peer(db, owner, pin, expected=expected)
        if removed:
            account_store.forget_peer(db, owner, pin)
            away_notices.forget_peer(db, owner, pin)
    if not removed:
        raise HTTPException(404, 'Gekoppeltes Gerät nicht gefunden.')
    keys.forget(owner, pin)
    for name in ('device_uploads', 'device_gallery'):
        if (store := getattr(request.app.state, name, None)) is not None:
            discard_partial(store, owner, bytes.fromhex(pin))
    return {'state': 'removed'}


@router.delete('/{preview_id}')
def stop(preview_id: str, request: Request, owner=Depends(_owner)):
    session = _entry(preview_id, request, owner)
    session.stop()
    with _ENTRIES_LOCK:
        _entries.pop(preview_id, None)
    return {'state': 'stopped'}


def close_all():
    with _ENTRIES_LOCK:
        entries = list(_entries.values())
        _entries.clear()
    for entry in entries:
        entry.session.stop()
