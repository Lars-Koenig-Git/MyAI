"""Andere Postfächer über IMAP und SMTP (M4g).

Any mailbox with IMAP/SMTP, e.g. Gmail (with an app password),
GMX, web.de, Posteo, iCloud or an own domain. The person gives the address
and the (app) password; MyAI finds the servers itself (known providers,
then the public Thunderbird list) and asks for them only if that fails.

Gmail's folders are labels of one mail: "Alle Nachrichten" holds everything, archiving only takes a
mail out of the inbox, and Gmail itself keeps a copy of what it sends.

Only encrypted connections (TLS or STARTTLS with certificate check). The
password is stored encrypted like the CalDAV app password. Reading never
marks a mail as read. Sending runs only from a confirmed preview.
"""

import base64
import binascii
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import email
from email import policy
from email.utils import parsedate_to_datetime
import imaplib
import ipaddress
import quopri
import re
import smtplib
import socket
import ssl
import threading
import time

from fastapi import HTTPException

from myai.mail_search import sender_address

TIMEOUT = 20
# A whole connection ends after this, even if a server drips data slowly.
DEADLINE = 300
# Kept apart from the class, which tests replace with a fake server.
_IMAP_ERROR = imaplib.IMAP4.error
_IMAP_ABORT = imaplib.IMAP4.abort
MAX_MESSAGE_BYTES = 25 * 1024 * 1024
# What one connection may read at most; the server's own size claims are not trusted.
MAX_SESSION_BYTES = MAX_MESSAGE_BYTES + 5 * 1024 * 1024
# No device name in the mail headers (EHLO).
_EHLO_NAME = '[127.0.0.1]'
MAX_SCAN = 2000
_HOST = re.compile(r'^(?=.{1,253}$)(?!-)[a-z0-9-]{1,63}(?<!-)(?:\.(?!-)[a-z0-9-]{1,63}(?<!-))+$')
_FOLDER_LIMIT = 100
_UID = re.compile(rb'UID (\d+)')
# The preview line of the list: only the start of the text part is fetched, never the whole mail.
PREVIEW_CHARS = 200
_PREVIEW_BYTES = {'plain': 2048, 'html': 8192}
_FLAGS = re.compile(rb'FLAGS \(([^)]*)\)')
# Well-known providers; the rest come from the Thunderbird list.
KNOWN = {
    **dict.fromkeys(('gmail.com', 'googlemail.com'), (('imap.gmail.com', 993, 'ssl'), ('smtp.gmail.com', 465, 'ssl'))),
    **dict.fromkeys(
        ('gmx.de', 'gmx.net', 'gmx.at', 'gmx.ch'), (('imap.gmx.net', 993, 'ssl'), ('mail.gmx.net', 465, 'ssl'))
    ),
    'web.de': (('imap.web.de', 993, 'ssl'), ('smtp.web.de', 587, 'starttls')),
    **dict.fromkeys(
        ('t-online.de', 'magenta.de'),
        (('secureimap.t-online.de', 993, 'ssl'), ('securesmtp.t-online.de', 465, 'ssl')),
    ),
    **dict.fromkeys(('posteo.de', 'posteo.net'), (('posteo.de', 993, 'ssl'), ('posteo.de', 465, 'ssl'))),
    'mailbox.org': (('imap.mailbox.org', 993, 'ssl'), ('smtp.mailbox.org', 465, 'ssl')),
    **dict.fromkeys(
        ('icloud.com', 'me.com', 'mac.com'), (('imap.mail.me.com', 993, 'ssl'), ('smtp.mail.me.com', 587, 'starttls'))
    ),
    **dict.fromkeys(
        ('yahoo.com', 'yahoo.de'), (('imap.mail.yahoo.com', 993, 'ssl'), ('smtp.mail.yahoo.com', 465, 'ssl'))
    ),
    'freenet.de': (('mx.freenet.de', 993, 'ssl'), ('mx.freenet.de', 587, 'starttls')),
}
# Outlook.com, Hotmail and Live take no password from other programs (Microsoft, 16.9.2024); only the sign-in at Microsoft.
_MICROSOFT = re.compile(r'(?:outlook|hotmail|live)\.[a-z]{2,3}(?:\.[a-z]{2})?|msn\.com')
# Whose mailbox it is, by its IMAP server; the account window shows the matching steps (myaiMailGuide.js).
_PROVIDERS = {
    'imap.gmail.com': 'gmail',
    'imap.googlemail.com': 'gmail',
    'outlook.office365.com': 'microsoft',
    'imap-mail.outlook.com': 'microsoft',
    'imap.gmx.net': 'gmx',
    'imap.web.de': 'webde',
    'imap.mail.me.com': 'icloud',
    'secureimap.t-online.de': 'telekom',
    'imap.mail.yahoo.com': 'yahoo',
}
# Their app passwords are 16 letters, shown in four groups with spaces.
_APP_PASSWORD = frozenset({'gmail', 'icloud', 'yahoo'})
_LOGIN_REFUSED = {
    'gmail': 'Google hat das Passwort nicht angenommen. Nimm die 16 Buchstaben von der Passwort-Seite, '
    'nicht dein Google-Passwort.',
    'icloud': 'Apple hat das Passwort nicht angenommen. Nimm das app-spezifische Passwort, nicht dein Apple-Passwort.',
    'yahoo': 'Yahoo hat das Passwort nicht angenommen. Nimm das App-Passwort, nicht dein Yahoo-Passwort.',
    'telekom': 'Die Telekom hat das Passwort nicht angenommen. Nimm das Passwort für E-Mail-Programme, '
    'nicht das für dein Telekom-Konto.',
    'gmx': 'GMX hat die Anmeldung nicht angenommen. Prüfe dein Passwort und ob IMAP bei GMX eingeschaltet ist.',
    'webde': 'WEB.DE hat die Anmeldung nicht angenommen. Prüfe dein Passwort und ob IMAP bei WEB.DE eingeschaltet ist.',
}
_REFUSED = (
    'Dein Mailanbieter hat die Anmeldung nicht angenommen. Prüfe Adresse und Passwort. '
    'Manche Anbieter verlangen ein App-Passwort.'
)
_BUSY = 'Dein Mailanbieter ist gerade überlastet. Bitte in ein paar Minuten erneut versuchen.'
# Gmail keeps a copy of every mail it sends by itself.
_KEEPS_SENT = frozenset({'smtp.gmail.com', 'smtp.googlemail.com'})


@dataclass(frozen=True)
class Server:
    host: str
    port: int
    tls: str  # 'ssl' or 'starttls'


@dataclass(frozen=True)
class Mailbox:
    imap: Server
    smtp: Server
    user: str
    password: str = field(repr=False)
    address: str


def _bad(message, code=422, headers=None):
    raise HTTPException(code, message, headers=headers)


def server(host, port, tls):
    host = str(host or '').strip().lower().rstrip('.')
    if not _HOST.fullmatch(host):
        _bad('Bitte einen gültigen Servernamen angeben, z. B. imap.example.org.')
    if type(port) is not int or not 1 <= port <= 65535:
        _bad('Bitte einen gültigen Port angeben.')
    if tls not in ('ssl', 'starttls'):
        _bad('MyAI verbindet nur verschlüsselt (SSL/TLS oder STARTTLS).')
    return Server(host, port, tls)


def credentials(user, password):
    """IMAP and SMTP log in with plain ASCII; refuse what could never work or would break the command."""
    if not user or not user.isascii() or any(not char.isprintable() for char in user):
        _bad('Bitte einen gültigen Benutzernamen angeben (ohne Umlaute).')
    if not password.isascii() or any(not char.isprintable() for char in password):
        _bad(
            'Dieses Passwort enthält Umlaute oder Sonderzeichen, die IMAP nicht überträgt. '
            'Bitte beim Anbieter ein App-Passwort erstellen und das eingeben.'
        )
    if password.startswith('enc:'):
        _bad('Dieses Passwort kann MyAI nicht sicher speichern. Bitte ein App-Passwort erstellen.')


def domain(address):
    return address.rsplit('@', 1)[-1].lower()


def provider(address, servers=None):
    """Whose mailbox this is: 'gmail', 'microsoft', 'gmx' … or 'other'."""
    if _MICROSOFT.fullmatch(domain(address)):
        return 'microsoft'
    return _PROVIDERS.get(servers[0].host, 'other') if servers else 'other'


def clean_password(target, password):
    """An app password as copied, without the spaces between its groups; any other password stays as typed."""
    if _PROVIDERS.get(target.host) in _APP_PASSWORD:
        compact = re.sub(r'\s+', '', password)
        if re.fullmatch(r'[A-Za-z]{16}|[A-Za-z]{4}(?:-[A-Za-z]{4}){3}', compact):
            return compact
    return password


def _login_refused(target, reason=''):
    """Why a mail server refused the sign-in, in words for the person; never the server's own text.

    Never 401: that code means "signed out of MyAI" to the page.
    """
    reason = reason.lower()
    if 'not enabled for imap' in reason:
        _bad('Dein Konto erlaubt MyAI den Zugriff nicht, oft bei Firma oder Uni. Frag dort nach „IMAP“.')
    if any(word in reason for word in ('[unavailable]', '[inuse]', '[limit]', 'too many')):
        _bad(_BUSY, 502)
    # The header makes the mail area offer „Neu verbinden“.
    _bad(_LOGIN_REFUSED.get(_PROVIDERS.get(target.host), _REFUSED), headers={'X-MyAI-Mail-Reconnect': 'password'})


async def discover(address):
    """(imap, smtp) servers for an address, or None if unknown."""
    name = domain(address)
    if name in KNOWN:
        imap, smtp = KNOWN[name]
        return server(*imap), server(*smtp)
    return await _thunderbird(name)


_LIST_SECONDS = 10
_LIST_BYTES = 200_000


async def _thunderbird(name):
    """The public Thunderbird list (only the domain leaves the device)."""
    import asyncio

    import httpx
    from defusedxml import ElementTree
    from defusedxml.common import DefusedXmlException

    from myai.app.network import network_access

    if not _HOST.fullmatch(name):
        return None
    url = f'https://autoconfig.thunderbird.net/v1.1/{name}'
    try:
        content = b''
        # Nothing packed: what arrives is what is counted.
        headers = {'Accept-Encoding': 'identity'}
        async with (
            asyncio.timeout(_LIST_SECONDS),
            httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=_LIST_SECONDS) as client,
        ):
            with network_access(url, public_only=True):
                async with client.stream('GET', url, headers=headers) as response:
                    if response.status_code != 200:
                        return None
                    async for part in response.aiter_raw():
                        content += part
                        if len(content) > _LIST_BYTES:
                            return None
        root = ElementTree.fromstring(content)
    except (httpx.HTTPError, OSError, ValueError, PermissionError, DefusedXmlException, ElementTree.ParseError):
        return None
    found = {}
    for kind, tag in (('imap', 'incomingServer'), ('smtp', 'outgoingServer')):
        for item in root.iter(tag):
            if item.get('type') != kind:
                continue
            tls = {'SSL': 'ssl', 'STARTTLS': 'starttls'}.get((item.findtext('socketType') or '').strip().upper())
            try:
                found.setdefault(kind, server(item.findtext('hostname'), int(item.findtext('port') or 0), tls))
            except (HTTPException, ValueError):
                continue
    return (found['imap'], found['smtp']) if {'imap', 'smtp'} <= set(found) else None


@contextmanager
def _network(target):
    from myai.app.network import network_access

    entered = False
    try:
        # The guard binds DNS and the connection to exactly this host and port.
        with network_access(f'https://{target.host}:{target.port}') as access:
            entered = True
            for address in access.addresses:
                ip = ipaddress.ip_address(address)
                # A mail server in the own network is fine; this device and special addresses are not.
                if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
                    _bad(f'Der Mailserver {target.host} zeigt auf keine erlaubte Adresse.', 502)
            yield
    except (OSError, ValueError):
        if entered:
            raise  # errors while talking to the server are the caller's to judge
        _bad(f'Der Mailserver {target.host} ist nicht erreichbar.', 502)


def _context():
    import certifi

    # The same certificate list as all other MyAI connections, also on Android.
    return ssl.create_default_context(cafile=certifi.where())


def _cut(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


@contextmanager
def _deadline(conn):
    sock = getattr(conn, 'sock', None)
    timer = threading.Timer(DEADLINE, _cut, (sock,)) if sock is not None else None
    if timer:
        timer.daemon = True
        timer.start()
    try:
        yield
    finally:
        if timer:
            timer.cancel()


def _limit(conn):
    """Stop reading once a connection has read more than MAX_SESSION_BYTES."""
    budget = [MAX_SESSION_BYTES]
    for name in ('read', 'readline'):
        original = getattr(conn, name, None)
        if original is None:
            continue

        def limited(*args, _original=original, _name=name):
            if _name == 'read' and args and args[0] > budget[0]:
                raise _IMAP_ABORT('Der Mailserver sendet zu viele Daten.')
            data = _original(*args)
            budget[0] -= len(data)
            if budget[0] < 0:
                raise _IMAP_ABORT('Der Mailserver sendet zu viele Daten.')
            return data

        setattr(conn, name, limited)


@contextmanager
def imap(mailbox):
    target = mailbox.imap
    context = _context()
    credentials(mailbox.user, mailbox.password)
    with _network(target):
        try:
            if target.tls == 'ssl':
                conn = imaplib.IMAP4_SSL(target.host, target.port, ssl_context=context, timeout=TIMEOUT)
            else:
                conn = imaplib.IMAP4(target.host, target.port, timeout=TIMEOUT)
                conn.starttls(ssl_context=context)
        except (OSError, _IMAP_ERROR, ssl.SSLError):
            _bad(f'Der Mailserver {target.host} ist nicht erreichbar.', 502)
        _limit(conn)
        try:
            with _deadline(conn):
                try:
                    # imaplib quotes only the password; the user name needs it too.
                    conn.login(_quote(mailbox.user), mailbox.password)
                except (_IMAP_ABORT, OSError, UnicodeError):
                    _bad(f'Der Mailserver {target.host} hat die Anmeldung nicht angenommen.', 502)
                except _IMAP_ERROR as error:
                    _login_refused(target, str(error))
                try:
                    yield conn
                except (_IMAP_ERROR, OSError) as error:
                    raise HTTPException(
                        502, f'Der Mailserver {target.host} hat nicht wie erwartet geantwortet.'
                    ) from error
        finally:
            try:
                conn.logout()
            except (OSError, _IMAP_ERROR):
                pass


@contextmanager
def smtp(mailbox):
    target = mailbox.smtp
    context = _context()
    credentials(mailbox.user, mailbox.password)
    with _network(target):
        try:
            if target.tls == 'ssl':
                conn = smtplib.SMTP_SSL(
                    target.host, target.port, local_hostname=_EHLO_NAME, context=context, timeout=TIMEOUT
                )
            else:
                conn = smtplib.SMTP(target.host, target.port, local_hostname=_EHLO_NAME, timeout=TIMEOUT)
                conn.starttls(context=context)
        except (OSError, smtplib.SMTPException, ssl.SSLError):
            _bad(f'Der Versandserver {target.host} ist nicht erreichbar.', 502)
        try:
            with _deadline(conn):
                try:
                    conn.login(mailbox.user, mailbox.password)
                except smtplib.SMTPAuthenticationError as error:
                    if 400 <= error.smtp_code < 500:
                        _bad(_BUSY, 502)  # e.g. 454 „Too many login attempts“: nothing is wrong with the password
                    _login_refused(mailbox.imap, str(error.smtp_error))
                except (OSError, UnicodeError, smtplib.SMTPException):
                    _bad(f'Der Versandserver {target.host} bietet keine passende Anmeldung an.', 502)
                yield conn
        finally:
            try:
                conn.quit()
            except (OSError, smtplib.SMTPException):
                pass


def verify(mailbox):
    """Log in to both servers before anything is stored."""
    with imap(mailbox) as conn:
        _check(conn.select('INBOX', readonly=True))
    with smtp(mailbox):
        pass


def _check(result):
    status, data = result
    if status != 'OK':
        raise _IMAP_ERROR(str(data)[:200])
    return data


def _quote(value):
    if any(char in value for char in '\r\n\0'):
        _bad('Ungültiges Suchwort.')
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


def _mailbox_name(raw):
    """The mailbox name from one LIST line, and its flags."""
    text = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else str(raw)
    match = re.match(r'\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) (?P<name>.+)$', text)
    if not match:
        return None, ''
    name = match['name'].strip()
    if name.startswith('"') and name.endswith('"'):
        name = name[1:-1].replace('\\"', '"').replace('\\\\', '\\')
    return name, match['flags'].lower()


_FALLBACK = {
    'sentitems': ('Sent', 'Gesendet', 'INBOX.Sent', 'Sent Items', 'Sent Messages', 'Gesendete Objekte'),
    'drafts': ('Drafts', 'Entwürfe', 'INBOX.Drafts', 'Entwuerfe'),
    # Names as the server lists them (modified UTF-7 for umlauts).
    'archive': ('Archive', 'Archiv', 'Archives', 'INBOX.Archive'),
    'trash': ('Trash', 'Papierkorb', 'Deleted Items', 'Deleted Messages', 'Gel&APY-scht', 'Bin', 'INBOX.Trash'),
}
# What a folder is for, as the server marks it (RFC 6154); its name only counts where it marks nothing.
_SPECIAL = {'all': '\\all', 'sentitems': '\\sent', 'drafts': '\\drafts', 'archive': '\\archive', 'trash': '\\trash'}
_OTHER_USE = frozenset({*_SPECIAL.values(), '\\junk', '\\flagged', '\\important', '\\noselect', '\\nonexistent'})
_GMAIL = 'X-GM-EXT-1'


def folder(conn, kind):
    """INBOX, or the server's folder for all, sent, archived … mail; None if it has none."""
    if kind == 'inbox':
        return 'INBOX'
    marked, names = {}, []
    for raw in _check(conn.list()) or []:
        name, flags = _mailbox_name(raw)
        flags = set(flags.split())
        if not name or flags & {'\\noselect', '\\nonexistent'}:
            continue
        for flag in flags:
            marked.setdefault(flag, name)
        if not flags & _OTHER_USE:
            names.append(name)
    if _SPECIAL[kind] in marked:
        return marked[_SPECIAL[kind]]
    if kind == 'all':
        return 'INBOX'
    if kind == 'archive' and '\\all' in marked and _GMAIL in _capabilities(conn):
        return marked['\\all']  # Gmail has no archive folder: archived mail is in „Alle Nachrichten“ only
    # Archive and trash only at the top or directly under INBOX, never a person's own subfolder.
    nested = kind in ('sentitems', 'drafts')
    for wanted in _FALLBACK[kind]:
        wanted = wanted.lower()
        for name in names:
            lower = name.lower()
            if lower == wanted or lower in ('inbox.' + wanted, 'inbox/' + wanted):
                return name
            if nested and lower.endswith(('.' + wanted, '/' + wanted)):
                return name
    return None


def covers_all_mail(mailbox):
    """Whether this mailbox has one folder holding all mail; without it a search sees the inbox only."""
    with imap(mailbox) as conn:
        return folder(conn, 'all') != 'INBOX'


def _encoded(name):
    """Folder names go to the server in quotes; non-ASCII names are left out (rare)."""
    if not name.isascii() or len(name) > _FOLDER_LIMIT:
        _bad('Dieser Ordner wird noch nicht unterstützt.')
    return _quote(name)


def message_id(name, uid, validity):
    """UID plus the folder's UIDVALIDITY, so an id never opens a different mail after a server reset."""
    return f'{uid}-{validity}-{name.encode().hex()}'


def _parse_id(value):
    match = re.fullmatch(r'(\d{1,10})-(\d{1,10})-([0-9a-f]{2,200})', value or '')
    if not match:
        _bad('Nachricht nicht gefunden.', 404)
    try:
        return bytes.fromhex(match[3]).decode(), match[1], match[2]
    except (ValueError, UnicodeDecodeError):
        _bad('Nachricht nicht gefunden.', 404)


def _open_mail(conn, mailbox, value, readonly=True):
    """Open the folder of this mail; (folder, its UID there)."""
    if _PROVIDERS.get(mailbox.imap.host) == 'gmail' and re.fullmatch(r'[0-9a-f]{1,16}', value or ''):
        # Seen through the old Google sign-in: its id is Gmail's own number of the mail, in hexadecimal.
        name = folder(conn, 'all')
        _select(conn, name, readonly)
        found = _uids(_check(conn.uid('SEARCH', 'X-GM-MSGID', str(int(value, 16)))))
        return (name, str(max(found))) if found else _bad('Nachricht nicht gefunden.', 404)
    name, uid, validity = _parse_id(value)
    if _select(conn, name, readonly) != validity:
        _bad('Nachricht nicht gefunden.', 404)
    return name, uid


def gmail_ids(mailbox, values):
    """How Google's own sign-in names these mails: Gmail's number of each, in hexadecimal."""
    with imap(mailbox) as conn:
        return [format(_gmail_number(conn, _open_mail(conn, mailbox, value)[1]), 'x') for value in values]


def _gmail_number(conn, uid):
    data = _check(conn.uid('FETCH', uid, '(X-GM-MSGID)'))
    match = re.search(rb'X-GM-MSGID (\d{1,20})', data[0] if data and isinstance(data[0], bytes) else b'')
    return int(match[1]) if match else _bad('Nachricht nicht gefunden.', 404)


def _select(conn, name, readonly=True):
    """Open a folder; returns its UIDVALIDITY."""
    _check(conn.select(_encoded(name), readonly=readonly))
    return _validity(conn)


def _criteria(filters):
    """(search words, [(key, text)] of the texts with umlauts, which go to the server one by one)."""
    # Mails only marked deleted (moved without MOVE/UIDPLUS) are gone for the person.
    words, special = ['UNDELETED'], []
    if filters.unread:
        words.append('UNSEEN')
    for key, value in (
        ('FROM', filters.sender or filters.sender_name),
        ('SUBJECT', filters.subject),
        # A server takes several words as one phrase; the person means mails with all of them („Stadtwerke Mahnung“).
        *(('TEXT', word) for word in filters.query.split()),
    ):
        if value:
            quoted = _quote(value)
            if value.isascii():
                words += [key, quoted]
            else:
                special.append((key, value))
    # IMAP compares whole days in the server's own time zone: a day more on each side, then _in_period.
    if filters.start:
        words += ['SINCE', _day(filters.start, -1)]
    if filters.end:
        words += ['BEFORE', _day(filters.end, 2)]
    return words, special


def _day(moment, days):
    return (moment.astimezone(timezone.utc) + timedelta(days=days)).strftime('%d-%b-%Y')


def _search(conn, filters, count):
    """UIDs of the matching mails in the open folder, newest first."""
    words, special = _criteria(filters)
    if words == ['UNDELETED'] and not special and count > MAX_SCAN:
        # A folder may hold a hundred thousand mails; the list never shows more than the newest.
        words.insert(0, f'{count - MAX_SCAN + 1}:*')
    if not special:
        found = _uids(_check(conn.uid('SEARCH', *words)))
    else:
        found = None
        for key, value in special:
            # Text with umlauts goes as a literal, which can only stand at the end.
            conn.literal = value.encode()
            try:
                hits = _uids(_check(conn.uid('SEARCH', 'CHARSET', 'UTF-8', *words, key)))
            except _IMAP_ABORT:
                raise
            except _IMAP_ERROR:
                _bad('Dieses Postfach kann nicht nach Wörtern mit Umlauten suchen. Bitte ohne Umlaute suchen.')
            found = hits if found is None else found & hits
    found = sorted(found, reverse=True)[:MAX_SCAN]
    return _in_period(conn, found, filters) if filters.start or filters.end else found


def _uids(data):
    return {int(uid) for uid in (data[0] if data and data[0] else b'').split()}


def _in_period(conn, uids, filters):
    """Only the mails the server received within the searched time."""
    kept = set()
    for start in range(0, len(uids), 500):
        chunk = uids[start : start + 500]
        for line in _check(conn.uid('FETCH', ','.join(map(str, chunk)), '(UID INTERNALDATE)')):
            uid = _UID.search(line) if isinstance(line, bytes) else None
            received = _server_time(line) if uid else None
            if received is None:
                continue
            moment = datetime.fromisoformat(received)
            if (not filters.start or moment >= filters.start) and (not filters.end or moment < filters.end):
                kept.add(int(uid[1]))
    return [uid for uid in uids if uid in kept]


_INTERNALDATE = re.compile(rb'INTERNALDATE "([^"]{1,64})"')


def _server_time(raw):
    """When the server received a mail (ISO, UTC), from one FETCH answer; None if it does not say."""
    stamp = _INTERNALDATE.search(raw)
    try:
        moment = imaplib.Internaldate2tuple(b'INTERNALDATE "' + stamp[1] + b'"') if stamp else None
        return datetime.fromtimestamp(time.mktime(moment), timezone.utc).isoformat() if moment else None
    except (ValueError, KeyError, OverflowError, OSError):  # KeyError: a month that does not exist
        return None


def _header(value):
    try:
        return str(email.header.make_header(email.header.decode_header(value or '')))[:1000]
    except (ValueError, LookupError, email.errors.HeaderParseError):
        return str(value or '')[:1000]


def _received(value):
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()


def _structure(raw):
    """The BODYSTRUCTURE of one FETCH answer as nested lists; None if it cannot be read."""
    start = raw.find(b'BODYSTRUCTURE ')
    if start < 0:
        return None
    text = raw[start + 14 :].decode('utf-8', 'replace')
    stack, index = [[]], 0
    while index < len(text):
        char = text[index]
        if char == '(':
            stack.append([])
        elif char == ')':
            if len(stack) < 2:
                return None
            done = stack.pop()
            stack[-1].append(done)
            if len(stack) == 1:
                return done
        elif char == '"':
            end, value = index + 1, []
            while end < len(text) and text[end] != '"':
                if text[end] == '\\':
                    end += 1
                value.append(text[end : end + 1])
                end += 1
            stack[-1].append(''.join(value))
            index = end
        elif not char.isspace():
            end = index
            while end < len(text) and not text[end].isspace() and text[end] not in '()':
                end += 1
            atom = text[index:end]
            stack[-1].append(None if atom.upper() == 'NIL' else atom)
            index = end - 1
        index += 1
        if len(stack) > 20:
            return None
    return None  # cut off, e.g. by a literal inside the structure


def _text_part(structure, path=''):
    """(part number, kind, encoding, charset) of the first text part that is no attachment: plain before HTML."""
    if not isinstance(structure, list) or not structure:
        return None
    if isinstance(structure[0], list):
        found = [
            _text_part(part, f'{path}.{number}' if path else str(number))
            for number, part in enumerate((part for part in structure if isinstance(part, list)), 1)
        ]
        found = [item for item in found if item]
        return next((item for item in found if item[1] == 'plain'), found[0] if found else None)
    if len(structure) < 7 or not all(isinstance(structure[index], str) for index in (0, 1)):
        return None
    kind = structure[1].lower()
    disposition = structure[9] if len(structure) > 9 else None
    attached = isinstance(disposition, list) and disposition and str(disposition[0]).lower() == 'attachment'
    if structure[0].lower() != 'text' or kind not in _PREVIEW_BYTES or attached:
        return None
    params = structure[2] if isinstance(structure[2], list) else []
    charset = next((value for key, value in zip(params[::2], params[1::2]) if str(key).lower() == 'charset'), None)
    return path or '1', kind, str(structure[5] or '7bit').lower(), str(charset or 'utf-8')


def _preview_text(data, kind, encoding, charset):
    """The start of a text part as one line; the bytes may end anywhere."""
    try:
        if encoding == 'base64':
            data = b''.join(data.split())
            data = base64.b64decode(data[: len(data) // 4 * 4])
        elif encoding == 'quoted-printable':
            data = quopri.decodestring(re.sub(rb'=[0-9A-Fa-f]?\Z', b'', data))
        text = data.decode(charset, 'replace')
    except (binascii.Error, ValueError, LookupError):
        return ''
    text = text.rstrip('\ufffd')
    if kind == 'html':
        from myai.mail_accounts import _html_to_text

        # A tag cut in the middle is no text.
        text = _html_to_text(re.sub(r'<[^>]*\Z', '', text))
    lines = (line.strip() for line in text.splitlines())
    return ' '.join(' '.join(line for line in lines if line and not line.startswith('>')).split())[:PREVIEW_CHARS]


def _previews(conn, parts):
    """{uid: preview} from one small partial FETCH per part number and kind; a failure costs only the preview.

    Mails differ in encoding and character set, so each cut text is decoded with its own mail's values.
    """
    groups = {}
    for uid, (number, kind, _encoding, _charset) in parts.items():
        groups.setdefault((number, kind), []).append(uid)
    found = {}
    for (number, kind), uids in groups.items():
        if not re.fullmatch(r'\d{1,3}(\.\d{1,3}){0,8}', number):
            continue
        try:
            data = _check(
                conn.uid('FETCH', ','.join(map(str, uids)), f'(UID BODY.PEEK[{number}]<0.{_PREVIEW_BYTES[kind]}>)')
            )
        except (_IMAP_ERROR, OSError):
            continue
        for index, item in enumerate(data):
            if not isinstance(item, tuple) or len(item) < 2 or not isinstance(item[1], bytes):
                continue
            # Servers put the UID before or after the text.
            after = data[index + 1] if index + 1 < len(data) and isinstance(data[index + 1], bytes) else b''
            uid = _UID.search(item[0]) or _UID.search(after)
            if uid and int(uid[1]) in uids:
                _number, _kind, encoding, charset = parts[int(uid[1])]
                found[int(uid[1])] = _preview_text(item[1][: _PREVIEW_BYTES[kind]], kind, encoding, charset)
    return found


def page(mailbox, filters, limit, continuation=None):
    """Newest first; the continuation is the number of mails already shown."""
    offset = int(continuation) if continuation and str(continuation).isdigit() else 0
    with imap(mailbox) as conn:
        name = folder(conn, filters.folder)
        if name is None:
            return [], None
        count = _check(conn.select(_encoded(name), readonly=True))[0]
        validity = _validity(conn)
        uids = _search(conn, filters, int(count) if count and count.isdigit() else 0)
        chosen = uids[offset : offset + limit]
        rows = []
        if chosen:
            data = _check(
                conn.uid(
                    'FETCH',
                    ','.join(map(str, chosen)),
                    '(UID FLAGS INTERNALDATE BODYSTRUCTURE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])',
                )
            )
            by_uid, parts = {}, {}
            for item in data:
                if not isinstance(item, tuple) or len(item) < 2:
                    continue
                uid = _UID.search(item[0])
                if not uid:
                    continue
                flags = _FLAGS.search(item[0])
                headers = email.message_from_bytes(item[1], policy=policy.compat32)
                by_uid[int(uid[1])] = {
                    'id': message_id(name, int(uid[1]), validity),
                    'subject': _header(headers.get('Subject')),
                    'from': _header(headers.get('From')),
                    'date': _header(headers.get('Date')),
                    'received': _server_time(item[0]) or _received(headers.get('Date')),
                    'unread': not (flags and b'\\seen' in flags[1].lower()),
                    'has_attachments': b'"attachment"' in item[0].lower(),
                }
                if part := _text_part(_structure(item[0])):
                    parts[int(uid[1])] = part
            for number, preview in _previews(conn, parts).items():
                if preview:
                    by_uid[number]['preview'] = preview
            rows = [by_uid[uid] for uid in chosen if uid in by_uid]
            if filters.sender:
                # The server finds the address as part of other ones („evil-anna@…“): only the exact sender stays.
                rows = [row for row in rows if sender_address(row['from']) == filters.sender]
        following = offset + limit
        return rows, (str(following) if following < len(uids) else None)


def fetch(mailbox, value):
    """The whole message, without marking it read."""
    return _message(mailbox, value)[0]


def _message(mailbox, value):
    """The whole message and when the server received it; never marks it read."""
    with imap(mailbox) as conn:
        _, uid = _open_mail(conn, mailbox, value)
        size = _check(conn.uid('FETCH', uid, '(RFC822.SIZE)'))
        match = re.search(rb'RFC822\.SIZE (\d+)', size[0] if size and isinstance(size[0], bytes) else b'')
        if not match:
            _bad('Nachricht nicht gefunden.', 404)
        if int(match[1]) > MAX_MESSAGE_BYTES:
            _bad('Diese Nachricht ist zu groß zum Öffnen.', 413)
        data = _check(conn.uid('FETCH', uid, '(INTERNALDATE BODY.PEEK[])'))
    found = next((item for item in data if isinstance(item, tuple) and len(item) > 1), None)
    if found is None:
        _bad('Nachricht nicht gefunden.', 404)
    return email.message_from_bytes(found[1], policy=policy.default), _server_time(found[0])


MAX_HEADER_BYTES = 256 * 1024


def headers(mailbox, value):
    """Only the header of a mail and when the server received it (Abwesenheit); never marks it read."""
    name, uid, validity = _parse_id(value)
    with imap(mailbox) as conn:
        if _select(conn, name) != validity:
            _bad('Nachricht nicht gefunden.', 404)
        data = _check(conn.uid('FETCH', uid, '(INTERNALDATE BODY.PEEK[HEADER])'))
    item = next((item for item in data if isinstance(item, tuple) and len(item) > 1), None)
    if item is None:
        _bad('Nachricht nicht gefunden.', 404)
    if len(item[1]) > MAX_HEADER_BYTES:
        _bad('Der Kopf dieser Nachricht ist zu groß.', 413)
    return email.message_from_bytes(item[1], policy=policy.compat32), _server_time(item[0])


def read(mailbox, value):
    """The message for MyAI; '_html' is the raw HTML, sanitized by the caller for display only."""
    from myai.mail_accounts import _html_to_text, _plain_body

    message, received = _message(mailbox, value)
    plain = message.get_body(preferencelist=('plain',))
    html = message.get_body(preferencelist=('html',))
    try:
        text = plain.get_content() if plain is not None else ''
        markup = html.get_content() if html is not None else ''
    except (LookupError, ValueError):
        text, markup = '', ''
    body = text or (_html_to_text(markup) if markup else '')
    return {
        'id': value,
        'subject': _header(message.get('Subject')),
        'from': _header(message.get('From')),
        'date': _header(message.get('Date')),
        'received': received or _received(message.get('Date')),
        'unread': False,
        **_plain_body(body),
        'has_plain_text': bool(body),
        **({'bulk': True} if message.get('List-Unsubscribe') else {}),
        '_html': markup,
    }


_TARGETS = {'archive': 'archive', 'delete': 'trash'}
_NO_GMAIL_FOLDER = {
    'archive': 'Gmail zeigt MyAI den Ordner „Alle Nachrichten“ nicht. Öffne Gmail im Browser → Einstellungen → Labels '
    'und hake bei „Alle Nachrichten“ das Kästchen „In IMAP anzeigen“ an.',
    'trash': 'Gmail zeigt MyAI den Papierkorb nicht. Öffne Gmail im Browser → Einstellungen → Labels und hake bei '
    '„Papierkorb“ das Kästchen „In IMAP anzeigen“ an.',
}
_NO_FOLDER = {
    'archive': 'Dieses Postfach hat keinen Archivordner. Bitte beim Anbieter einen Ordner „Archiv“ anlegen.',
    'trash': 'Dieses Postfach hat keinen Papierkorb; MyAI löscht nichts endgültig.',
}


def change(mailbox, value, action, origin=None):
    """Archive, move to the trash, back where it was, or mark (un)read.

    Returns (id afterwards, changed, origin): origin is the folder to restore to.
    """
    with imap(mailbox) as conn:
        name, uid = _open_mail(conn, mailbox, value, readonly=False)
        if action in ('read', 'unread'):
            _check(conn.uid('STORE', uid, '+FLAGS' if action == 'read' else '-FLAGS', '(\\Seen)'))
            return value, True, None
        abilities = _capabilities(conn)
        gmail = _GMAIL in abilities
        keep = False
        if action == 'restore':
            target = _origin(origin)
            # In „Alle Nachrichten“ a mail always stays: going back only adds the other place.
            keep = gmail and name == folder(conn, 'all')
        else:
            target = folder(conn, _TARGETS[action])
            if target is None:
                _bad((_NO_GMAIL_FOLDER if gmail else _NO_FOLDER)[_TARGETS[action]], 409)
            if gmail and name not in ('INBOX', target if action == 'delete' else ''):
                # The same mail may also be in the inbox; only there can it be archived, and undo brings it back there.
                inbox = _gmail_inbox(conn, name, uid)
                if inbox:
                    name, uid = 'INBOX', inbox
                elif action == 'archive':
                    return value, False, None
        if target == name:
            return value, False, None
        found = _check(conn.uid('FETCH', uid, '(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])'))
        raw = next((item[1] for item in found if isinstance(item, tuple) and len(item) > 1), None)
        if raw is None:
            _bad('Nachricht nicht gefunden.', 404)
        header = email.message_from_bytes(raw, policy=policy.compat32).get('Message-ID', '').strip()
        if keep:
            _check(conn.uid('COPY', uid, _encoded(target)))
        elif 'MOVE' in abilities:
            _check(conn.uid('MOVE', uid, _encoded(target)))
        else:
            # Without MOVE: copy, then mark the original deleted; remove only that one, and only with UIDPLUS.
            _check(conn.uid('COPY', uid, _encoded(target)))
            _check(conn.uid('STORE', uid, '+FLAGS', '(\\Deleted)'))
            if 'UIDPLUS' in abilities:
                _check(conn.uid('EXPUNGE', uid))
        try:
            moved = _find(conn, target, header)
        except HTTPException:
            moved = None  # the move worked; only finding it again did not
        return moved, True, name.encode().hex()


def _gmail_inbox(conn, name, uid):
    """The UID of this mail in Gmail's inbox, which is then open; None (and the folder open as before) if not there."""
    number = _gmail_number(conn, uid)
    _check(conn.select('INBOX'))
    if found := _uids(_check(conn.uid('SEARCH', 'X-GM-MSGID', str(number)))):
        return str(max(found))
    _check(conn.select(_encoded(name)))
    return None


def _origin(value):
    try:
        name = bytes.fromhex(value or '').decode('ascii')
    except (ValueError, UnicodeDecodeError):
        name = ''
    if not name:
        _bad('Unbekannter Ursprungsordner.', 422)
    return name


def _capabilities(conn):
    """The server's abilities after login (some only tell them then)."""
    status, data = conn.capability()
    words = data[0] if status == 'OK' and data else b''
    words = words.decode('ascii', 'replace') if isinstance(words, bytes) else str(words)
    return set(words.upper().split())


def _validity(conn):
    _, data = conn.response('UIDVALIDITY')
    value = data[0] if data else None
    value = value.decode() if isinstance(value, bytes) else str(value or '')
    return value if value.isdigit() and len(value) <= 10 else '0'


def _find(conn, name, header):
    """The id of a moved mail in its new folder, by its Message-ID; None if it has none."""
    if not header or not header.isascii() or len(header) > 900:
        return None
    validity = _select(conn, name)
    found = _check(conn.uid('SEARCH', 'HEADER', 'MESSAGE-ID', _quote(header)))
    uids = [int(item) for item in (found[0] or b'').split()]
    return message_id(name, max(uids), validity) if uids else None


def attachments(mailbox, value):
    """(index, name, size, content type, bytes) of each real attachment."""
    message = fetch(mailbox, value)
    result = []
    for index, part in enumerate(message.iter_attachments()):
        if part.get_content_disposition() == 'inline' and not part.get_filename():
            continue
        content = part.get_payload(decode=True) or b''
        result.append(
            (str(index), part.get_filename() or f'Anhang {index + 1}', len(content), part.get_content_type(), content)
        )
    return result


def send(mailbox, recipients, data):
    """'sent', 'failed' or 'unknown'; a copy goes to the sent folder (best effort).

    data is the finished message without a Bcc line; recipients include Bcc.
    """
    try:
        with smtp(mailbox) as conn:
            refused = conn.sendmail(mailbox.address, recipients, data)
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused):
        return 'failed'
    except smtplib.SMTPDataError as error:
        # A permanent refusal after the text means the mail was not accepted.
        return 'failed' if 500 <= error.smtp_code < 600 else 'unknown'
    except HTTPException:
        return 'failed'  # not connected or login refused: nothing left the device
    except (OSError, smtplib.SMTPException):
        return 'unknown'  # the mail may have left: never resend automatically
    if mailbox.smtp.host in _KEEPS_SENT:
        return 'unknown' if refused else 'sent'
    try:
        with imap(mailbox) as conn:
            name = folder(conn, 'sentitems')
            if name:
                conn.append(_encoded(name), '(\\Seen)', imaplib.Time2Internaldate(time.time()), data)
    except (HTTPException, OSError, _IMAP_ERROR, socket.timeout):
        pass
    return 'unknown' if refused else 'sent'


def servers_of(row):
    """(imap, smtp) of an account row."""
    return (
        server(row.imap_host, row.imap_port, 'starttls' if row.imap_starttls else 'ssl'),
        server(row.smtp_host, row.smtp_port, row.smtp_security),
    )


def from_row(row):
    """The stored mailbox of an account row; the password stays encrypted at rest."""
    from myai.base.secret_storage import decrypt

    imap_server, smtp_server = servers_of(row)
    return Mailbox(
        imap=imap_server,
        smtp=smtp_server,
        user=row.imap_user,
        password=decrypt(row.imap_password),
        address=row.from_address,
    )
