"""Explicit, authenticated encrypted backups: as a file on this PC or in Google Drive.

Both ways seal the same password envelope (backup_crypto) around the same archive (backup_archive);
checking and restoring a file take exactly the steps a Drive backup takes.
"""

import json
import os
import struct

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.exc import SQLAlchemyError

from myai.app.configuration import require_demo_environment
from myai.app.backup_crypto import (
    MAX_ENVELOPE_BYTES,
    MAX_PAYLOAD_BYTES,
    PASSWORD_MAGIC,
    PASSWORD_VERSION,
    seal_with_password,
    open_with_password,
)
from myai.app.backup_gate import gate, BackupBusy
from myai.app.brain_database import journal_opener
from myai.app import backup_journal
from myai.base.database import SessionLocal
from myai.assistant import _owner
from myai import backup_archive, backup_files, drive_backup

router = APIRouter(prefix='/api/myai/assistant/backup')


MAX_FIELDS_BYTES = 16384
# A backup file: „MyAI-Sicherung 2026-12-07 14-30.myai“, the same envelope as in Google Drive.
FILE_SUFFIX = '.myai'
FILE_TYPE = 'application/octet-stream'
NOT_A_BACKUP = 'Diese Datei ist keine MyAI-Sicherung. Der lokale Bestand bleibt unverändert.'
WRONG_PASSWORD = 'Passwort falsch oder Sicherung beschädigt. Der lokale Bestand bleibt unverändert.'
TOO_LARGE = 'Die Datei ist zu groß für eine MyAI-Sicherung (höchstens 64 MB). Der lokale Bestand bleibt unverändert.'


async def _body(request, fields):
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_FIELDS_BYTES:
            raise HTTPException(413, 'Die Anfrage ist zu groß.')
    return _fields(raw, fields)


def _fields(raw, fields):
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(422, 'Ungültige Sicherungsanfrage.') from None
    if not isinstance(body, dict) or set(body) != set(fields):
        raise HTTPException(422, 'Ungültige Sicherungsanfrage.')
    password = body.get('password')
    if not isinstance(password, str) or not 12 <= len(password) <= 1024:
        raise HTTPException(422, 'Das Wiederherstellungspasswort muss 12 bis 1024 Zeichen haben.')
    try:
        if len(password.encode('utf-8')) > 4096:
            raise ValueError()
    except (ValueError, UnicodeError):
        raise HTTPException(422, 'Ungültiges Wiederherstellungspasswort.') from None
    return body


def _serialize(payload):
    try:
        data = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
    except (ValueError, TypeError, UnicodeError):
        raise HTTPException(422, 'Der lokale Bestand konnte nicht vollständig gesichert werden.') from None
    if len(data) > MAX_PAYLOAD_BYTES:
        raise HTTPException(413, 'Die Sicherung wäre größer als 64 MB. Es wurde nichts gespeichert.')
    return data


def _summary(payload):
    return {
        'included': payload['manifest']['included'],
        'excluded': payload['manifest']['excluded'],
        'records': {key: len(value) for key, value in payload['records'].items() if isinstance(value, list)},
        'files': len(payload['files']),
        'add_ons': backup_archive.add_ons(payload['records']),
        # 14a A3: table files the backup left out (large, or bytes gone); the dialog names them, never „complete“.
        'omitted': [
            {'name': item['name'], 'size': item['size'], 'reason': item['reason']}
            for item in payload['manifest']['omitted_files']
        ],
        # Ablage F: files of uploads and the gallery left out (too large, no room left, changed or missing in the
        # MyAI-Ordner); the dialog names them.
        'left_out': backup_files.left_out_files(payload['records']['file_metadata']),
    }


def _restart_note():
    if os.environ.get('MYAI_RUNTIME') == 'android':
        return 'Wiederhergestellt. Schließe MyAI und öffne die App erneut.'
    return 'Wiederhergestellt. Schließe MyAI ganz und starte es neu, dann sind deine Daten da.'


@router.get('/status')
def status(request: Request):
    _owner(request)
    return {
        'restart_required': gate.restart_required,
        'target': 'google-drive',
        'maximum_payload_bytes': MAX_PAYLOAD_BYTES,
        'password_minimum_characters': 12,
        'credentials_included': False,
        'automatic_backup': False,
        'restore_requires_empty_account': True,
        'android_host': os.environ.get('MYAI_RUNTIME') == 'android',
    }


@router.get('/overview')
def overview(request: Request):
    """What a backup would hold now, counted (Chats 12 · Dokumente 30 · Erinnerungen 8)."""
    owner = _owner(request)
    db = SessionLocal()
    try:
        counts = backup_archive.overview(owner, session=db, data_dir=require_demo_environment())
        add_ons = backup_archive.add_on_overview(owner, session=db)
        large = backup_archive.left_out_tables(owner, session=db)
        left_out = backup_archive.left_out_files(owner, session=db, data_dir=require_demo_environment())
    except (backup_archive.ArchiveError, ValueError, OSError, SQLAlchemyError):
        raise HTTPException(422, 'Was gesichert wird, ließ sich gerade nicht zählen.') from None
    finally:
        db.close()
    return {'records': counts, 'add_ons': add_ons, 'omitted': large, 'left_out': left_out, 'folder': _folder(owner)}


def _folder(owner):
    """Ablage F: the person's MyAI-Ordner and how many files lie in it, or None („Nur in MyAI“)."""
    from myai.library import place, store, uploads

    folder = place.current().folder
    if folder is None or owner != uploads.keeper():
        return None
    counts = store.counts()
    return {'display': place.display(folder), 'files': counts.get(store.DA, 0) + counts.get(store.GEAENDERT, 0)}


@router.get('/google/files')
async def list_files(request: Request):
    return {'backups': await drive_backup.list_backups(_owner(request), request=request)}


async def _seal_and(request, deliver):
    """Collect and seal the owner's data under the exclusive gate, then hand it to deliver."""
    owner = _owner(request)
    body = await _body(request, {'password', 'confirm_password'})
    if body['password'] != body['confirm_password']:
        raise HTTPException(422, 'Die Wiederherstellungspasswörter stimmen nicht überein.')
    try:
        async with gate.exclusive():
            db = SessionLocal()
            try:
                payload = backup_archive.collect(
                    owner, session=db, data_dir=require_demo_environment(), files_helper=backup_files
                )
            finally:
                db.close()
            summary = _summary(payload)
            encrypted = seal_with_password(_serialize(payload), body['password'])
            del payload
            return await deliver(owner, encrypted, summary)
    except BackupBusy as exc:
        raise HTTPException(409, str(exc)) from None
    except (backup_archive.ArchiveError, ValueError, OSError, SQLAlchemyError):
        raise HTTPException(
            422,
            'Der Bestand konnte nicht vollständig gesichert werden. Es wurde keine vollständige Sicherung bestätigt.',
        ) from None


@router.post('/create')
async def create_backup(request: Request):
    async def upload(owner, encrypted, summary):
        uploaded = await drive_backup.upload_backup(owner, encrypted, request=request)
        return {'saved': True, 'backup': uploaded, 'summary': summary}

    return await _seal_and(request, upload)


@router.post('/file')
async def save_file(request: Request):
    """The same encrypted envelope as a download; the browser names it with its own date and time."""

    async def download(_owner, encrypted, summary):
        # The large table files left out: the first three by name and how many (a header stays short).
        counts = {'records': summary['records'], 'files': summary['files'], 'omitted': summary['omitted'][:3],
                  'omitted_count': len(summary['omitted']), 'left_out': summary['left_out'][:3],
                  'left_out_count': len(summary['left_out'])}  # fmt: skip
        return Response(
            content=encrypted,
            media_type=FILE_TYPE,
            headers={
                'Content-Disposition': f'attachment; filename="MyAI-Sicherung{FILE_SUFFIX}"',
                'Cache-Control': 'no-store',
                'X-Content-Type-Options': 'nosniff',
                'X-MyAI-Backup-Summary': json.dumps(counts, separators=(',', ':')),
            },
        )

    return await _seal_and(request, download)


async def _upload(request, fields):
    """„Datei prüfen“ and „Aus Datei wiederherstellen“: 4 bytes (big-endian) with the length of the JSON
    fields, the fields (password, …), then the backup file itself.

    The password travels in the body only. Read in memory with a hard limit; nothing goes to disk.
    """
    declared = request.headers.get('content-length')
    if declared is not None:
        try:
            size = int(declared)
        except ValueError:
            raise HTTPException(400, 'Ungültige Sicherungsanfrage.') from None
        if size > 4 + MAX_FIELDS_BYTES + MAX_ENVELOPE_BYTES:
            raise HTTPException(413, TOO_LARGE)
    raw = bytearray()
    limit = None
    async for chunk in request.stream():
        raw.extend(chunk)
        if limit is None and len(raw) >= 4:
            (length,) = struct.unpack('>I', raw[:4])
            if not 2 <= length <= MAX_FIELDS_BYTES:
                raise HTTPException(422, 'Ungültige Sicherungsanfrage.')
            limit = 4 + length + MAX_ENVELOPE_BYTES
        if len(raw) > (limit or 4 + MAX_FIELDS_BYTES):
            raise HTTPException(413, TOO_LARGE)
    if limit is None:
        raise HTTPException(422, 'Ungültige Sicherungsanfrage.')
    end = limit - MAX_ENVELOPE_BYTES
    if len(raw) < end:
        raise HTTPException(422, 'Ungültige Sicherungsanfrage.')
    body = _fields(bytes(raw[4:end]), fields)
    del raw[:end]
    return body, bytes(raw)


def _open(frame, password):
    """Decrypt a backup (from a file or from Drive) and read its archive; one message for every failure."""
    head = len(PASSWORD_MAGIC)
    if len(frame) <= head or frame[:head] != PASSWORD_MAGIC:
        raise HTTPException(422, NOT_A_BACKUP)
    if frame[head] != PASSWORD_VERSION:
        raise HTTPException(422, 'Diese Sicherung stammt von einer neueren MyAI. Bitte zuerst MyAI aktualisieren.')
    try:
        raw = open_with_password(frame, password)
        return backup_archive.validate_envelope(raw)[0]
    except (ValueError, TypeError):
        raise HTTPException(422, WRONG_PASSWORD) from None


async def _read(owner, body, request):
    frame = await drive_backup.download_backup(owner, body['file_id'], request=request)
    return _open(frame, body['password'])


async def _verify(read):
    try:
        async with gate.exclusive():
            payload = await read()
            backup_archive.validate(payload)
            backup_files.validate_files(
                payload['files'], records=payload['records'], source_owner=payload['source_owner']
            )
            summary = _summary(payload)
            # Never „nothing is missing“ where files were left out; the dialog names them right after.
            whole = 'die Datei ist unbeschädigt' if summary['omitted'] or summary['left_out'] else 'es fehlt nichts'
            return {
                'authenticated': True,
                'summary': summary,
                'note': f'Die Sicherung ist in Ordnung: Das Passwort stimmt und {whole}.',
            }
    except BackupBusy as exc:
        raise HTTPException(409, str(exc)) from None
    except (backup_archive.ArchiveError, backup_files.BackupFilesError):
        raise HTTPException(422, 'Die Sicherung ist unvollständig oder wird nicht unterstützt.') from None


@router.post('/verify')
async def verify_backup(request: Request):
    owner = _owner(request)
    body = await _body(request, {'file_id', 'password'})
    return await _verify(lambda: _read(owner, body, request))


@router.post('/file/verify')
async def verify_file(request: Request):
    _owner(request)
    body, frame = await _upload(request, {'password'})

    async def read():
        return _open(frame, body['password'])

    return await _verify(read)


async def _restore(owner, body, read):
    if body['confirmed'] is not True:
        raise HTTPException(422, 'Bitte die Wiederherstellung ausdrücklich bestätigen.')
    try:
        async with gate.exclusive():
            payload = await read()
            db = SessionLocal()
            try:
                data_dir = require_demo_environment()
                plan = backup_archive.prepare_restore(
                    payload, owner, session=db, data_dir=data_dir, files_helper=backup_files
                )
                try:
                    with backup_journal.transaction(data_dir, plan.mutable_paths, open_database=journal_opener()):
                        try:
                            plan.apply()
                            db.commit()
                        except BaseException:
                            db.rollback()
                            raise
                except BaseException:
                    # A failed rollback may leave a PREPARED journal. Keep all
                    # ordinary APIs closed until startup recovery completes.
                    gate.require_restart()
                    raise
            finally:
                db.close()
            gate.require_restart()
            return {'restored': True, 'restart_required': True, 'summary': _summary(payload), 'note': _restart_note()}
    except BackupBusy as exc:
        raise HTTPException(409, str(exc)) from None
    except (backup_archive.RestoreConflict, backup_files.RestoreConflict):
        raise HTTPException(
            409,
            'In diesem MyAI sind schon Daten. Wiederherstellen geht nur in ein leeres MyAI, zum Beispiel auf einem '
            'neuen PC. Es wurde nichts ersetzt.',
        ) from None
    except (backup_archive.ArchiveError, backup_journal.JournalError, ValueError, OSError, SQLAlchemyError):
        raise HTTPException(
            422,
            'Die Wiederherstellung wurde nicht abgeschlossen. Schließe MyAI ganz und starte es neu, bevor du es '
            'noch einmal versuchst.',
        ) from None


@router.post('/restore')
async def restore_backup(request: Request):
    owner = _owner(request)
    body = await _body(request, {'file_id', 'password', 'confirmed'})
    return await _restore(owner, body, lambda: _read(owner, body, request))


@router.post('/file/restore')
async def restore_file(request: Request):
    owner = _owner(request)
    body, frame = await _upload(request, {'password', 'confirmed'})

    async def read():
        return _open(frame, body['password'])

    return await _restore(owner, body, read)
