"""Mitteilung aufs Handy, auch unterwegs (Paket 6): the PC sends a signal, never anything it says.

Off until the person switches it on („Auch unterwegs melden“). Then every notice the phone can show – a marked
chat answer or a finding of the mail watcher – is queued here in the same transaction, and a loop posts one signal
to an ntfy server (ntfy.sh, or their own): the time, an HMAC of each notice and a check value. No name, no title,
no telling header, and ``Firebase: no``. The server sees only that something happened, when, and from which
address.

The channel (server, random topic, own HMAC key) reaches the person's paired phones only inside the device sync,
after the records (protocol 49); it is never a sync record. The phone answers whether it holds it, so the settings
know if anything would ring. The same step tells a phone about new findings of the mail watcher, which stay on the
PC. The Android shell keeps the channel in the Android keystore and asks for signals about every quarter of an
hour, also while MyAI is closed (``AwayNotices.java``); after ``LAPSE`` without a sync it stops. Switching off
removes the channel; unpairing a device and switching on again make a new one.

A signal waits a few minutes (read meanwhile: none), at most one goes in ``GAP``, it waits during quiet hours and
is dropped after ``FRESH``. A server that does not answer is tried again, then hourly. Nothing to send writes
nothing.
"""

import asyncio
from contextlib import suppress
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import ipaddress
import logging
import os
import re
import secrets
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
import httpx
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr
from sqlalchemy import Boolean, Column, DateTime, Integer, String, delete, inspect
from sqlalchemy.dialects.sqlite import insert

import myai.base.database as _database
from myai import phone_notices
from myai.app.device_key_transfer import this_device
from myai.app.backup_gate import BackupBusy, gate
from myai.app.device_sync_store import read_peer
from myai.app.direct_note_preview import exchange_message
from myai.app.network import network_access
from myai.base.database import Base, ChatMessage, EncryptedText
from myai.services.search.content import _PinnedTransport

router = APIRouter(prefix='/api/myai/assistant/phone-notices/away')
logger = logging.getLogger(__name__)

DEFAULT_SERVER = 'https://ntfy.sh'
CHECK_SECONDS = 20
# A result read on the PC within this time sends no signal.
WAIT = timedelta(minutes=3)
# At least this long between two signals (ntfy.sh takes 250 a day from one address).
GAP = timedelta(minutes=15)
RETRY = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15))
LATER = timedelta(hours=1)
# Ids in one signal, the same limit in AwaySignal.java; 64 stay well under the 4 KB of an ntfy message.
BATCH = 64
TIMEOUT = 8
# A phone that has not synced with the sender this long stops asking (unpaired there, lost, gone).
LAPSE = timedelta(days=30)
_TOUCH = timedelta(days=1)
_WARN_SECONDS = 15 * 60
_TOPIC = re.compile(r'[A-Za-z0-9_-]{20,64}')
_KEY = re.compile(r'[0-9a-f]{64}')
_PATH = re.compile(r'(?:/[A-Za-z0-9._~-]+)*')
_VERSION = 1
_warned = 0.0


class AwaySettings(Base):
    """This person's switch and, while it is on, the channel this device sends to."""

    __tablename__ = 'myai_away_settings'
    owner = Column(String, primary_key=True)
    enabled = Column(Boolean, nullable=False, default=False)
    server = Column(String(200), nullable=False, default='')  # '' = DEFAULT_SERVER
    topic = Column(EncryptedText, nullable=False, default='')
    key = Column(EncryptedText, nullable=False, default='')
    sent_at = Column(DateTime)  # shown in the settings: the last signal or probe that arrived
    signalled_at = Column(DateTime)  # the last signal for a notice; the next one waits for GAP
    attempts = Column(Integer, nullable=False, default=0)  # failures in a row
    retry_at = Column(DateTime)


class AwayChannel(Base):
    """A channel another paired device sends to; this device listens."""

    __tablename__ = 'myai_away_channels'
    owner = Column(String, primary_key=True)
    pin_hex = Column(String(64), primary_key=True)
    server = Column(String(200), nullable=False)
    topic = Column(EncryptedText, nullable=False)
    key = Column(EncryptedText, nullable=False)
    synced_at = Column(DateTime, nullable=False)


class AwayPeer(Base):
    """What a paired device said at its last sync: a phone or a PC, and which of this device's channels it holds."""

    __tablename__ = 'myai_away_peers'
    owner = Column(String, primary_key=True)
    pin_hex = Column(String(64), primary_key=True)
    device = Column(String(8), nullable=False)
    holds = Column(String(16), nullable=False, default='')


class AwayOutbox(Base):
    __tablename__ = 'myai_away_outbox'
    owner = Column(String, primary_key=True)
    source = Column(String(256), primary_key=True)  # the chat message, or run:<id>
    created_at = Column(DateTime, nullable=False)


# Per database: are the tables there? Looked up once.
_tables = {}


def _ready(db):
    bind = db.get_bind()
    if bind not in _tables:
        _tables[bind] = AwayOutbox.__tablename__ in inspect(bind).get_table_names()
    return _tables[bind]


def init_store(db):
    _tables.pop(db.get_bind(), None)
    for table in (AwaySettings, AwayChannel, AwayPeer, AwayOutbox):
        table.__table__.create(db.connection(), checkfirst=True)


def forget_owner(db, owner):
    for model in (AwaySettings, AwayChannel, AwayPeer, AwayOutbox):
        db.query(model).filter_by(owner=owner).delete(synchronize_session=False)


def _db():
    return _database.SessionLocal()


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class UnreachableServer(ValueError):
    """An address only this computer can reach."""


def clean_server(value):
    """'' for the default, else the https address of an own server the phone can reach. The checks, whose server
    runs on this computer, set MYAI_AWAY_LOOPBACK=1."""
    value = str(value).strip().rstrip('/')
    if not value or value == DEFAULT_SERVER:
        return ''
    try:
        parsed = urlsplit(value)
        host, _ = parsed.hostname or '', parsed.port
    except ValueError:
        raise ValueError('invalid server') from None
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == 'localhost'
    if loopback and os.environ.get('MYAI_AWAY_LOOPBACK') != '1':
        raise UnreachableServer('unreachable server')
    if (
        len(value) > 200
        or not re.fullmatch(r'[A-Za-z0-9.\-\[\]:]+', parsed.netloc)
        or not host
        or parsed.query
        or parsed.fragment
        or not _PATH.fullmatch(parsed.path)
        or not (parsed.scheme == 'https' or (parsed.scheme == 'http' and loopback))
    ):
        raise ValueError('invalid server')
    return value


def _new_channel(row):
    topic = secrets.token_urlsafe(24)  # 192 bits, nothing that names MyAI
    while 'myai' in topic.lower():
        topic = secrets.token_urlsafe(24)
    row.topic, row.key = topic, secrets.token_hex(32)


def configure(owner, *, enabled=None, server=None):
    """Change the switch or the server; only a real change writes."""
    with _db() as db:
        row = db.get(AwaySettings, owner)
        if row is None:
            row = AwaySettings(owner=owner, enabled=False, server='', topic='', key='', attempts=0)
        wanted = row.enabled if enabled is None else enabled
        address = row.server if server is None else clean_server(server)
        if (wanted, address) == (row.enabled, row.server):
            return
        if wanted and not row.enabled:
            _new_channel(row)
        elif not wanted:
            row.topic, row.key = '', ''
            db.execute(delete(AwayOutbox).where(AwayOutbox.owner == owner))
        row.enabled, row.server, row.sent_at, row.attempts, row.retry_at = wanted, address, None, 0, None
        db.merge(row)
        db.commit()


def forget_peer(db, owner, pin):
    """Unpaired: what that device told us goes, and it no longer learns when something happens here."""
    if not _ready(db):
        return
    for model in (AwayChannel, AwayPeer):
        db.execute(delete(model).where(model.owner == owner, model.pin_hex == pin))
    row = db.get(AwaySettings, owner)
    if row is not None and row.enabled:
        _new_channel(row)


def queue(db, owner, source):
    """In the transaction that marks a notice for the phone."""
    if not _ready(db):
        return
    if db.query(AwaySettings.enabled).filter_by(owner=owner).scalar():
        db.execute(
            insert(AwayOutbox)
            .values(owner=owner, source=source, created_at=_now())
            .on_conflict_do_nothing(index_elements=['owner', 'source'])
        )


# Signal ------------------------------------------------------------------------


def _mac(key, text):
    return hmac.new(bytes.fromhex(key), text.encode('utf-8'), hashlib.sha256).hexdigest()


def signal(key, sources, now=None, *, probe=False):
    """The whole message: kind (1 notices, 0 probe), time, one opaque id per notice, check value
    (``AwaySignal.java`` reads it)."""
    ids = ','.join(_mac(key, 'id:' + source)[:32] for source in sources)
    body = f'{0 if probe else 1}.{int(time.time() if now is None else now)}.{ids}'
    return f'{body}.{_mac(key, "sig:" + body)}'


def post(server, topic, message):
    """One POST to the pinned address of the server: no proxy, no redirect, only the status is read, and the whole
    head within TIMEOUT. ``Firebase: no``: ntfy.sh would otherwise pass the message on to Google's push service.
    Raises when it did not arrive."""
    url = f'{server or DEFAULT_SERVER}/{topic}'
    with network_access(url) as access:
        address = ipaddress.ip_address(sorted(access.addresses)[0])
        with httpx.Client(
            transport=_PinnedTransport(address),
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(TIMEOUT),
        ) as client:
            with client.stream(
                'POST',
                url,
                content=message.encode('ascii'),
                headers={'User-Agent': 'client', 'Firebase': 'no'},
                extensions={'head_seconds': TIMEOUT},
            ) as answer:
                status_code = answer.status_code
        if not 200 <= status_code < 300:
            raise OSError(f'HTTP {status_code}')


def _still_news(db, owner, sources, since):
    """The sources whose result is still there and unread on this computer."""
    from myai import mail_watch

    messages = [source for source in sources if not source.startswith('run:')]
    marks = dict(db.query(ChatMessage.id, ChatMessage.meta_data).filter(ChatMessage.id.in_(messages)).all())
    found = (
        {source for source, _ in mail_watch.notice_batches(db, owner, since)} if len(messages) < len(sources) else ()
    )
    return [
        source for source in sources if source in found or (source in marks and phone_notices.unread(marks[source]))
    ]


def _due(owner, now):
    """(server, topic, key, sources) to send now, or None. Drops what is read or too old."""
    with _db() as db:
        rows = db.query(AwayOutbox).filter(AwayOutbox.owner == owner).order_by(AwayOutbox.created_at).all()
        if not any(row.created_at <= now - WAIT for row in rows):
            return None
        settings = db.get(AwaySettings, owner)
        if settings is None or not settings.enabled:
            db.execute(delete(AwayOutbox).where(AwayOutbox.owner == owner))
            db.commit()
            return None
        if (
            (settings.retry_at is not None and now < settings.retry_at)
            or (settings.signalled_at is not None and now - settings.signalled_at < GAP)
            or phone_notices.quiet_since(db, owner, now) is not None
        ):
            return None
        window = phone_notices._last_window(db, owner, now)
        oldest = now - phone_notices.FRESH
        if window is not None and window[1] >= oldest:
            oldest = min(oldest, window[0])  # what waited for a long night is not old by morning
        due = [row.source for row in rows if oldest <= row.created_at <= now - WAIT][:BATCH]
        sources = _still_news(db, owner, due, oldest)
        gone = [row.source for row in rows if row.created_at < oldest] + [item for item in due if item not in sources]
        if gone:
            db.execute(delete(AwayOutbox).where(AwayOutbox.owner == owner, AwayOutbox.source.in_(gone)))
            db.commit()
        if not sources:
            return None
        return settings.server, settings.topic, settings.key, sources


def _sent(owner, sources, now):
    with _db() as db:
        db.execute(delete(AwayOutbox).where(AwayOutbox.owner == owner, AwayOutbox.source.in_(sources)))
        row = db.get(AwaySettings, owner)
        if row is not None:
            row.sent_at, row.signalled_at, row.attempts, row.retry_at = now, now, 0, None
        db.commit()


def _failed(owner, now):
    """The same pause for everything that waits: a server that is down is not asked for every new result."""
    with _db() as db:
        row = db.get(AwaySettings, owner)
        if row is not None:
            row.attempts += 1
            row.retry_at = now + (RETRY[row.attempts - 1] if row.attempts <= len(RETRY) else LATER)
            db.commit()


def _warn(error):
    global _warned
    if time.monotonic() - _warned >= _WARN_SECONDS or not _warned:
        _warned = time.monotonic()
        logger.warning('Das Signal aufs Handy kam nicht an (%s).', type(error).__name__)


def send_due(owner, now=None):
    """Send what waits for this person; True sent, False failed, None nothing to send."""
    now = now or _now()
    with gate.request():
        found = _due(owner, now)
    if found is None:
        return None
    server, topic, key, sources = found
    try:
        post(server, topic, signal(key, sources))
    except (OSError, ValueError, httpx.HTTPError) as error:
        _warn(error)
        with gate.request():
            _failed(owner, now)
        return False
    with gate.request():
        _sent(owner, sources, now)
    return True


def _waiting_owners():
    with gate.request(), _db() as db:
        if not _ready(db):
            return []
        return [owner for (owner,) in db.query(AwayOutbox.owner).distinct()]


async def run(stop, *, owner_exists=None):
    """The sender of this program; asks the outbox, a plain read while nothing waits."""
    while not stop.is_set():
        try:
            for owner in await asyncio.to_thread(_waiting_owners):
                if owner_exists is None or owner_exists(owner):
                    await asyncio.to_thread(send_due, owner)
        except BackupBusy:
            pass
        except Exception:  # noqa: BLE001 - a broken round never ends the sender
            logger.warning('Signale aufs Handy konnten nicht geprüft werden.', exc_info=True)
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), CHECK_SECONDS)


# Device sync -------------------------------------------------------------------


def device_kind(owner):
    """'phone' or 'pc' (the checks run both in one program)."""
    return this_device()


def _digest(topic):
    return hashlib.sha256(topic.encode('ascii')).hexdigest()[:16] if topic else ''


def _channel(value):
    if value is not None and (
        not isinstance(value, dict)
        or set(value) != {'server', 'topic', 'key'}
        or not all(isinstance(item, str) for item in value.values())
        or clean_server(value['server']) != value['server']
        or not _TOPIC.fullmatch(value['topic'])
        or not _KEY.fullmatch(value['key'])
    ):
        raise ValueError('Invalid notice channel')
    return value


def _parse_offer(value):
    if (
        not isinstance(value, dict)
        or set(value) != {'version', 'device', 'channel', 'watch'}
        or value['version'] != _VERSION
        or value['device'] not in ('phone', 'pc')
        or not isinstance(value['watch'], list)
        or len(value['watch']) > BATCH
        or not all(
            isinstance(item, list)
            and len(item) == 2
            and all(isinstance(part, str) and len(part) <= 64 for part in item)
            for item in value['watch']
        )
    ):
        raise ValueError('Invalid notice channel')
    _channel(value['channel'])
    return value


def _parse_answer(value):
    if (
        not isinstance(value, dict)
        or set(value) != {'version', 'holds'}
        or value['version'] != _VERSION
        or not isinstance(value['holds'], str)
        or not re.fullmatch(r'(?:[0-9a-f]{16})?', value['holds'])
    ):
        raise ValueError('Invalid notice channel')
    return value['holds']


def _offer(db, owner, pin):
    """(channel, findings of the mail watcher) this device tells that paired device."""
    from myai import mail_watch

    if read_peer(db, owner, pin) is None:
        return None, []
    row = db.get(AwaySettings, owner)
    channel = {'server': row.server, 'topic': row.topic, 'key': row.key} if row and row.enabled else None
    if device_kind(owner) == 'phone':
        return channel, []
    batches = mail_watch.notice_batches(db, owner, _now() - phone_notices.FRESH)
    return channel, [[source, at.isoformat()] for source, at in batches[-BATCH:]]


def _keep_channel(db, owner, pin, channel):
    """What a phone listens to; writes on a change, else once a day that the sender is still there."""
    row = db.get(AwayChannel, (owner, pin))
    now = _now()
    if channel is None:
        if row is None:
            return False
        db.delete(row)
        return True
    if (
        row is not None
        and (row.server, row.topic, row.key) == (channel['server'], channel['topic'], channel['key'])
        and now - row.synced_at < _TOUCH
    ):
        return False
    db.merge(AwayChannel(owner=owner, pin_hex=pin, synced_at=now, **channel))
    return True


def exchange(conn, *, owner, sessions, peer_fingerprint, initiator, check_access):
    """Each paired device says what it is and where it signals; a phone answers that it holds the channel."""
    pin = peer_fingerprint.hex()
    link = {'peer_fingerprint': peer_fingerprint, 'initiator': initiator, 'check_access': check_access}
    with gate.request(), sessions() as db:
        channel, watch = _offer(db, owner, pin)
    theirs = exchange_message(
        conn,
        message={'version': _VERSION, 'device': device_kind(owner), 'channel': channel, 'watch': watch},
        parse=_parse_offer,
        **link,
    )
    holds = ''
    if device_kind(owner) == 'phone':
        with gate.request(), sessions() as db:
            if read_peer(db, owner, pin) is not None:
                check_access()
                changed = _keep_channel(db, owner, pin, theirs['channel'])
                for source, at in theirs['watch']:
                    changed |= phone_notices.watch_arrived(db, owner, source, at)
                if changed:
                    db.commit()
                holds = _digest((theirs['channel'] or {}).get('topic'))
    held = exchange_message(conn, message={'version': _VERSION, 'holds': holds}, parse=_parse_answer, **link)
    with gate.request(), sessions() as db:
        row = db.get(AwayPeer, (owner, pin))
        now = (theirs['device'], held)
        if (row is None or (row.device, row.holds) != now) and read_peer(db, owner, pin) is not None:
            check_access()
            db.merge(AwayPeer(owner=owner, pin_hex=pin, device=now[0], holds=now[1]))
            db.commit()


def channels(owner):
    """For the Android shell: where to listen, and until when without a further sync."""
    with _db() as db:
        if not _ready(db):
            return []
        rows = (
            db.query(AwayChannel)
            .filter(AwayChannel.owner == owner, AwayChannel.synced_at > _now() - LAPSE)
            .order_by(AwayChannel.pin_hex)
            .all()
        )
        return [
            {
                'server': row.server or DEFAULT_SERVER,
                'topic': row.topic,
                'key': row.key,
                'until': int((row.synced_at + LAPSE).replace(tzinfo=timezone.utc).timestamp()),
            }
            for row in rows
        ]


# Settings ----------------------------------------------------------------------


def status(owner):
    """For the settings; never the channel.

    phones: paired phones that hold this channel. waiting: a paired device that may be a phone does not yet."""
    if phone_notices.on_phone():
        return {'phone': True, 'listening': bool(channels(owner))}
    from myai.app.device_sync_store import list_peers

    with _db() as db:
        row = db.get(AwaySettings, owner)
        pins = [peer['pin_hex'] for peer in list_peers(db, owner)]
        said = {peer.pin_hex: (peer.device, peer.holds) for peer in db.query(AwayPeer).filter_by(owner=owner)}
    enabled = bool(row and row.enabled)
    server = row.server if row else ''
    digest = _digest(row.topic) if enabled else ''
    phones = [pin for pin in pins if digest and said.get(pin) == ('phone', digest)]
    return {
        'phone': False,
        'enabled': enabled,
        'server': server,
        'service': urlsplit(server or DEFAULT_SERVER).netloc,
        'paired': bool(pins),
        'phones': len(phones),
        'waiting': any(pin not in phones and said.get(pin, ('phone',))[0] == 'phone' for pin in pins),
        'failing': enabled and row.attempts > 0,
        'sent_at': row.sent_at.replace(tzinfo=timezone.utc).isoformat() if enabled and row.sent_at else None,
    }


def _owner(request: Request):
    from myai.assistant import _owner as owner_of

    return owner_of(request)


class AwayInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool | None = None
    server: StrictStr | None = None


@router.get('')
def read_status(owner=Depends(_owner)):
    return status(owner)


@router.put('')
def save_status(body: AwayInput, owner=Depends(_owner)):
    try:
        configure(owner, enabled=body.enabled, server=body.server)
    except UnreachableServer:
        raise HTTPException(
            400,
            'Diese Adresse erreicht dein Handy nicht. Bitte die Adresse angeben, unter der dein Server im Internet steht.',
        ) from None
    except ValueError:
        raise HTTPException(400, 'Bitte eine Adresse wie https://ntfy.beispiel.de angeben.') from None
    return status(owner)


@router.post('/test')
def send_test(owner=Depends(_owner)):
    """„Probe senden“: one signal now, so the person sees whether their phone rings."""
    state = status(owner)
    if not state.get('enabled') or not state['phones']:
        raise HTTPException(409, 'Öffne zuerst MyAI auf dem Handy, im selben WLAN wie dieser PC.')
    with _db() as db:
        row = db.get(AwaySettings, owner)
        server, topic, key = row.server, row.topic, row.key
    try:
        post(server, topic, signal(key, [f'test:{secrets.token_hex(8)}'], probe=True))
        sent = True
    except (OSError, ValueError, httpx.HTTPError) as error:
        _warn(error)
        sent = False
    if sent:
        with _db() as db:
            row = db.get(AwaySettings, owner)
            if row is not None and row.enabled:
                row.sent_at, row.attempts, row.retry_at = _now(), 0, None
                db.commit()
    return {**status(owner), 'sent': sent}
