"""Synthetic IMAP/SMTP server for the tests and the dedicated test launcher only.

No network is used; mails, folders and sent mail live in this instance's
memory. Never mount this helper in the normal application.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
import imaplib
import re

ADDRESS = 'jonas@example-mail.de'
PASSWORD = 'app-passwort-123'
GMAIL_ADDRESS = 'jonas.beispiel@gmail.com'
GMAIL_PASSWORD = 'abcdefghijklmnop'


def _internal(item, parsed):
    """When the server received a mail: 'internal' (a timestamp), else its Date header."""
    return item.get('internal') or parsedate_to_datetime(str(parsed['Date'])).timestamp()


def mail(uid, subject, sender='Anna <anna@example.org>', body='Hallo Jonas', attachment=None, html=None):
    message = EmailMessage()
    message['From'] = sender
    message['To'] = ADDRESS
    message['Subject'] = subject
    message['Date'] = f'Mon, 0{uid} Dec 2026 09:00:00 +0100'
    message['Message-ID'] = f'<m{uid}@example.org>'
    message.set_content(body)
    if html:
        message.add_alternative(html, subtype='html')
    if attachment:
        message.add_attachment(attachment, maintype='application', subtype='octet-stream', filename='Plan.txt')
    return message.as_bytes()


def _parsed(item):
    return BytesParser(policy=policy.default).parsebytes(item['raw'])


def _head(item):
    """From, Subject, Date and Message-ID, read once: a mailbox in real size (tools/alltag) is searched again and again."""
    if 'head' not in item:
        parsed = _parsed(item)
        item['head'] = {name: str(parsed[name]) for name in ('From', 'Subject', 'Date', 'Message-ID')}
    return item['head']


def _structure(part):
    """BODYSTRUCTURE the way a server reports it: the parts, each text part with charset, encoding and size."""
    if part.is_multipart():
        return f'({"".join(_structure(item) for item in part.iter_parts())} "{part.get_content_subtype().upper()}")'
    charset = part.get_content_charset()
    params = f'("CHARSET" "{charset}")' if charset else 'NIL'
    encoding = str(part['Content-Transfer-Encoding'] or '7bit').upper()
    lines = ' 1' if part.get_content_maintype() == 'text' else ''
    disposition = '("attachment" ("FILENAME" "Plan.txt"))' if part.get_content_disposition() == 'attachment' else 'NIL'
    kind = f'"{part.get_content_maintype().upper()}" "{part.get_content_subtype().upper()}"'
    return f'({kind} {params} NIL NIL "{encoding}" {len(_encoded_body(part))}{lines} NIL {disposition} NIL NIL)'


def _encoded_body(part):
    return str(part.get_payload()).encode('ascii', 'surrogateescape')


def _part(message, number):
    """The body part with this IMAP number, e.g. 1 or 1.2."""
    for index in str(number).split('.'):
        message = list(message.iter_parts())[int(index) - 1] if message.is_multipart() else message
    return message


class FakeImap:
    """Just enough IMAP for MyAI, with UIDs per folder and the \\Seen flag."""

    def __init__(self, server, error):
        self.server = server
        self.error = error
        self.selected = None
        server['connections'] += 1

    def starttls(self, ssl_context=None):
        self.server['tls'] = 'starttls'

    def login(self, user, password):
        self.server['logins'].append(user)
        if (user.strip('"'), password) != self.server['login']:
            raise self.error(self.server['refusal'])
        return 'OK', [b'Logged in']

    def capability(self):
        return 'OK', [' '.join(['IMAP4rev1', *self.server['abilities']]).encode()]

    def response(self, code):
        return code, [str(self.server['validity']).encode()] if code == 'UIDVALIDITY' else [None]

    def logout(self):
        return 'BYE', []

    def list(self):
        names = [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Sent) "/" "Gesendet"']
        names += [f'(\\HasNoChildren {flag}) "/" "{name}"'.encode() for name, flag in self.server['special'].items()]
        return 'OK', names

    def select(self, name, readonly=False):
        self.server['readonly'].append(readonly)
        self.selected = name.strip('"')
        if self.selected not in self.server['folders']:
            return 'NO', [b'no such folder']
        return 'OK', [str(len(self._here())).encode()]

    def _here(self):
        """The UIDs in the open folder; their place in this list is the mail's number."""
        return [uid for uid, item in enumerate(self.server['folders'][self.selected], 1) if not item.get('gone')]

    def append(self, name, flags, when, data):
        self.server['folders'][name.strip('"')].append({'raw': data, 'seen': True})
        return 'OK', []

    def _move(self, uid, target, copy=False):
        item = self.server['folders'][self.selected][int(uid) - 1]
        self.server['folders'][target.strip('"')].append(dict(item))
        if not copy:
            item['gone'] = True

    def uid(self, command, *args):
        messages = self.server['folders'][self.selected]
        if command in ('MOVE', 'COPY'):
            if command == 'MOVE' and 'MOVE' not in self.server['abilities']:
                raise self.error('BAD unknown command')  # like imaplib on a BAD reply
            self._move(args[0], args[1], copy=command == 'COPY')
            return 'OK', []
        if command == 'STORE':
            item = messages[int(args[0]) - 1]
            flag = args[2].strip('()')
            if flag == '\\Seen':
                item['seen'] = args[1] == '+FLAGS'
            elif flag == '\\Deleted':
                item['deleted'] = True
            return 'OK', []
        if command == 'EXPUNGE':
            if 'UIDPLUS' not in self.server['abilities']:
                raise self.error('BAD unknown command')
            item = messages[int(args[0]) - 1]
            if item.get('deleted'):
                item['gone'] = True
            return 'OK', []
        if command == 'SEARCH':
            self.server['searches'].append(args)
            literal, self.literal = getattr(self, 'literal', None), None
            if args[:2] == ('CHARSET', 'UTF-8'):
                if 'no-umlauts' in self.server['abilities']:
                    return 'NO', [b'[BADCHARSET] no']
                args = (*args[2:], literal.decode())
            hits = []
            for place, uid in enumerate(self._here(), 1):
                item = messages[uid - 1]
                parsed = _head(item)
                words = list(args)
                ok = True
                while words:
                    word = words.pop(0)
                    if word == 'HEADER':
                        words.pop(0)
                        ok &= words.pop(0).strip('"') == str(parsed['Message-ID'])
                    elif word.endswith(':*'):
                        ok &= place >= int(word[:-2])
                    elif word == 'X-GM-MSGID':
                        ok &= words.pop(0) == str(item.get('msgid'))
                    elif word == 'UNDELETED':
                        ok &= not item.get('deleted')
                    elif word == 'UNSEEN':
                        ok &= not item['seen']
                    elif word in ('FROM', 'SUBJECT', 'TEXT'):
                        value = words.pop(0).strip('"').lower()
                        field = {'FROM': str(parsed['From']), 'SUBJECT': str(parsed['Subject'])}.get(word)
                        text = str(parsed['Subject']) + item['raw'].decode(errors='replace')
                        ok &= value in (field or text).lower()
                    elif word in ('SINCE', 'BEFORE'):
                        # Like a server: whole days of the received date (here in UTC), the time of day ignored.
                        day = datetime.strptime(words.pop(0), '%d-%b-%Y').date()
                        received = datetime.fromtimestamp(_internal(item, parsed), timezone.utc).date()
                        ok &= received >= day if word == 'SINCE' else received < day
                hits.append(uid) if ok else None
            return 'OK', [' '.join(map(str, hits)).encode()]
        assert command == 'FETCH'
        uids, what = args
        result = []
        for uid in [int(value) for value in str(uids).split(',')]:
            item = messages[uid - 1]
            raw = item['raw']
            if what == '(RFC822.SIZE)':
                result.append(f'{uid} (UID {uid} RFC822.SIZE {len(raw)})'.encode())
            elif what == '(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])':
                header = (
                    f"Message-ID: {BytesParser(policy=policy.default).parsebytes(raw)['Message-ID']}\r\n\r\n".encode()
                )
                result += [
                    (f'{uid} (UID {uid} BODY[HEADER.FIELDS (MESSAGE-ID)] {{{len(header)}}}'.encode(), header),
                    b')',
                ]
            elif what == '(INTERNALDATE BODY.PEEK[HEADER])':
                # Abwesenheit: only the head and when the server received the mail ('internal', else its Date).
                head = raw.replace(b'\r\n', b'\n').split(b'\n\n', 1)[0] + b'\n\n'
                parsed = _parsed(item)
                stamp = imaplib.Time2Internaldate(_internal(item, parsed))
                prefix = f'{uid} (UID {uid} INTERNALDATE {stamp} BODY[HEADER] {{{len(head)}}}'
                result += [(prefix.encode(), head), b')']
            elif what == '(UID INTERNALDATE)':
                parsed = _parsed(item)
                stamp = imaplib.Time2Internaldate(_internal(item, parsed))
                result.append(f'{uid} (UID {uid} INTERNALDATE {stamp})'.encode())
            elif what == '(X-GM-MSGID)':
                result.append(f'{uid} (X-GM-MSGID {item["msgid"]} UID {uid})'.encode())
            elif what == '(INTERNALDATE BODY.PEEK[])':
                stamp = imaplib.Time2Internaldate(_internal(item, BytesParser(policy=policy.default).parsebytes(raw)))
                result += [(f'{uid} (UID {uid} INTERNALDATE {stamp} BODY[] {{{len(raw)}}}'.encode(), raw), b')']
            elif partial := re.fullmatch(r'\(UID BODY\.PEEK\[([0-9.]+)\]<0\.(\d+)>\)', what):
                self.server['partial'].append((uid, partial[1], int(partial[2])))
                if 'no-partial' in self.server['abilities']:
                    return 'NO', [b'partial fetch refused']
                start = _encoded_body(_part(BytesParser(policy=policy.default).parsebytes(raw), partial[1]))
                start = start[: int(partial[2])]
                # Like many servers, the UID follows the text.
                result += [(f'{uid} (BODY[{partial[1]}]<0> {{{len(start)}}}'.encode(), start), f' UID {uid})'.encode()]
            else:
                header = raw.split(b'\n\n', 1)[0] + b'\n\n'
                flags = '\\Seen' if item['seen'] else ''
                parsed = _parsed(item)
                structure = _structure(parsed)
                stamp = imaplib.Time2Internaldate(_internal(item, parsed))
                prefix = f'{uid} (UID {uid} FLAGS ({flags}) INTERNALDATE {stamp} BODYSTRUCTURE {structure} BODY[HEADER.FIELDS (FROM SUBJECT DATE)] {{{len(header)}}}'
                result += [(prefix.encode(), header), b')']
        return 'OK', result


class FakeGmail(FakeImap):
    """Gmail's way: one mail under several labels, "Alle Nachrichten" holds all of it, German folder names."""

    ALL, SENT, TRASH, SPAM = '[Gmail]/Alle Nachrichten', '[Gmail]/Gesendet', '[Gmail]/Papierkorb', '[Gmail]/Spam'
    FOLDERS = {
        'INBOX': '\\HasNoChildren',
        '[Gmail]': '\\HasChildren \\Noselect',
        ALL: '\\All \\HasNoChildren',
        '[Gmail]/Entw&APw-rfe': '\\Drafts \\HasNoChildren',
        SENT: '\\HasNoChildren \\Sent',
        '[Gmail]/Markiert': '\\Flagged \\HasNoChildren',
        TRASH: '\\HasNoChildren \\Trash',
        SPAM: '\\HasNoChildren \\Junk',
        # A label the person made, with a misleading name.
        'Archiv': '\\HasNoChildren',
    }

    def list(self):
        return 'OK', [f'({flags}) "/" "{name}"'.encode() for name, flags in self.FOLDERS.items()]

    def append(self, name, flags, when, data):
        raise AssertionError('Gmail keeps its own copy of a sent mail')

    def _move(self, uid, target, copy=False):
        item = self.server['folders'][self.selected][int(uid) - 1]
        target = target.strip('"')
        folders = self.server['folders']
        hidden = (self.TRASH, self.SPAM)
        if target in hidden:  # leaves every other folder
            for name, items in folders.items():
                for other in items:
                    if other['msgid'] == item['msgid'] and name != target:
                        other['gone'] = True
        elif not copy or self.selected in hidden:
            if self.selected == self.ALL:
                raise AssertionError('a mail never leaves "Alle Nachrichten" for another label')
            item['gone'] = True
        for name in {target} if target in hidden else {target, self.ALL}:
            if not any(other['msgid'] == item['msgid'] and not other.get('gone') for other in folders[name]):
                folders[name].append({**item, 'gone': False})

    def uid(self, command, *args):
        if command == 'STORE':
            # Read or unread is the mail's, whichever label it is looked at through.
            item = self.server['folders'][self.selected][int(args[0]) - 1]
            assert args[2] == '(\\Seen)', args
            for other in (other for items in self.server['folders'].values() for other in items):
                if other['msgid'] == item['msgid']:
                    other['seen'] = args[1] == '+FLAGS'
            return 'OK', []
        return super().uid(command, *args)


def gmail_deliver(state, raw, *labels, seen=False, **extra):
    """A mail in this Gmail: in "Alle Nachrichten" and under its labels (or only in trash or spam)."""
    state['msgid'] += 1
    places = labels if {FakeGmail.TRASH, FakeGmail.SPAM} & set(labels) else {*labels, FakeGmail.ALL}
    for name in places:
        state['folders'][name].append(
            {'raw': raw, 'seen': seen, 'msgid': 1870000000000000000 + state['msgid'], **extra}
        )


def new_gmail_state():
    state = new_state() | {
        'imap': FakeGmail,
        'login': (GMAIL_ADDRESS, GMAIL_PASSWORD),
        'refusal': '[ALERT] Application-specific password required: https://support.google.com/accounts/answer/185833',
        'folders': {name: [] for name in FakeGmail.FOLDERS if name != '[Gmail]'},
        'abilities': ['MOVE', 'UIDPLUS', 'X-GM-EXT-1', 'SPECIAL-USE'],
        'msgid': 0,
    }
    for uid, subject, labels, seen in (
        (1, 'Archivierte Reise', (), True),
        (2, 'Gesendeter Gruß', (FakeGmail.SENT,), True),
        (3, 'Alter Papierkorb', (FakeGmail.TRASH,), True),
        (4, 'Gewinnspiel', (FakeGmail.SPAM,), False),
        (5, 'Rechnung vom Gärtner', ('INBOX',), True),
    ):
        gmail_deliver(state, mail(uid, subject), *labels, seen=seen)
    plan = mail(6, 'Projektplan Müller', attachment=b'Inhalt 123', html='<p>Hallo <b>Jonas</b></p><script>x()</script>')
    gmail_deliver(state, plan, 'INBOX')
    return state


class FakeSmtp:
    def __init__(self, server):
        self.server = server

    def starttls(self, context=None):
        pass

    def login(self, user, password):
        if (user, password) != self.server['login']:
            import smtplib

            raise smtplib.SMTPAuthenticationError(535, b'no')

    def sendmail(self, sender, recipients, data):
        self.server['sent'].append((sender, list(recipients), data))
        if self.server['imap'] is FakeGmail:
            gmail_deliver(self.server, data, FakeGmail.SENT, seen=True)
        return {}

    def quit(self):
        pass


def new_state():
    return {
        'imap': FakeImap,
        'login': (ADDRESS, PASSWORD),
        'refusal': 'AUTHENTICATIONFAILED',
        'folders': {
            'INBOX': [
                {'raw': mail(1, 'Rechnung Dezember', body='Bitte zahlen'), 'seen': True},
                {
                    'raw': mail(
                        2, 'Projektplan', attachment=b'Inhalt 123', html='<p>Hallo <b>Jonas</b></p><script>x()</script>'
                    ),
                    'seen': False,
                },
            ],
            'Gesendet': [],
            'Archiv': [],
            'Papierkorb': [],
        },
        'special': {'Archiv': '\\Archive', 'Papierkorb': '\\Trash'},
        'abilities': ['MOVE', 'UIDPLUS'],
        'sent': [],
        'searches': [],
        'partial': [],
        'readonly': [],
        'connections': 0,
        'tls': 'ssl',
        'targets': [],
        'logins': [],
        'validity': 7,
    }


def install(mail_imap, state, setattr_=setattr, gmail=None):
    """Point mail_imap at the fake server, and at gmail (new_gmail_state) for Gmail's servers.

    setattr_ may be pytest's monkeypatch.setattr.
    """

    def at(host):
        return gmail if gmail is not None and host.endswith('.gmail.com') else state

    def imap(host, *args, **options):
        return at(host)['imap'](at(host), mail_imap._IMAP_ERROR)

    setattr_(mail_imap.imaplib, 'IMAP4_SSL', imap)
    setattr_(mail_imap.imaplib, 'IMAP4', imap)
    setattr_(mail_imap.smtplib, 'SMTP_SSL', lambda host, *a, **k: FakeSmtp(at(host)))
    setattr_(mail_imap.smtplib, 'SMTP', lambda host, *a, **k: FakeSmtp(at(host)))

    @contextmanager
    def no_network(target):
        at(target.host)['targets'].append((target.host, target.port, target.tls))
        yield

    setattr_(mail_imap, '_network', no_network)
