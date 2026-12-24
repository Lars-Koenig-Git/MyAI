"""U7: sign in with the account before this device's profile exists (start dialogs).

Desktop (tkinter) and Android (native dialog) ask the person; this module does
the rest the same way for both: find the other MyAI, join with the password,
and return the account for the new profile. On Android a QR link from the
other device (account_join.parse_link) replaces the search. With `replace`, the data that was
on this device moves aside first (move_profile_aside); no two accounts merge.
"""

import os
import time
from dataclasses import dataclass, field

from cryptography import x509
from cryptography.hazmat.primitives import hashes

from myai.app import account_join
from myai.app.android_multicast import hold
from myai.app.backup_crypto import MIN_PASSWORD_CHARS
from myai.app.configuration import ASSISTANT_MARKER, PRIVATE_TEMP
from myai.app.direct_note_session import persistent_identity
from myai.app.profile_signin import new_account

# Nothing here may import the database: the start dialogs run before the profile is open.
NAMES = {'pc': 'PC', 'phone': 'Handy'}
_MAX_CERTIFICATE = 16384


def this_device():
    return 'phone' if os.environ.get('MYAI_RUNTIME') == 'android' else 'pc'


def name(kind):
    return NAMES.get(kind, 'Gerät')


def certificate_pin(pem):
    if not isinstance(pem, str) or len(pem) > _MAX_CERTIFICATE:
        raise account_join.JoinError('invalid certificate')
    try:
        return x509.load_pem_x509_certificate(pem.encode('ascii')).fingerprint(hashes.SHA256()).hex()
    except (ValueError, UnicodeError):
        raise account_join.JoinError('invalid certificate') from None


def start_join(found, password, *, code=None, connect=None):
    """Join the found device with the password (and the QR code); returns what apply_join needs (JSON-safe)."""
    certificate, key, pin = persistent_identity()
    bundle = account_join.join(
        found.host,
        found.port,
        password,
        {'certificate': certificate, 'kind': this_device()},
        code=code,
        connect=connect,
    )
    username = bundle.get('username')
    if (
        set(bundle) != {'v', 'username', 'certificate', 'kind', 'port', 'keys', 'account'}
        or not isinstance(bundle['account'], dict)
        or set(bundle['account']) != {'generation'}
        or type(bundle['account']['generation']) is not int
        or not 0 <= bundle['account']['generation'] < 2**62
        or not isinstance(username, str)
        or not username
        or len(username) > 100
        or bundle['kind'] not in NAMES
        or type(bundle['port']) is not int
        or not 1 <= bundle['port'] <= 65535
    ):
        raise account_join.JoinError('invalid bundle')
    if not isinstance(bundle['keys'], list) or len(bundle['keys']) > 32:
        raise account_join.JoinError('invalid bundle')
    certificate_pin(bundle['certificate'])
    return {
        'username': username,
        'host': found.host,
        'bundle': bundle,
        'identity': {'certificate': certificate, 'key': key.decode('ascii'), 'pin': pin.hex()},
    }


def discover_and_name(*, address=None, timeout=1.5):
    """Found devices with plain names: „PC“, or „PC (2)“ when there are two."""
    hold(True)
    try:
        found = account_join.discover(timeout=timeout, **({'address': address} if address else {}))
    finally:
        hold(False)
    names, result = {}, []
    for item in found:
        base = name(item.kind)
        names[base] = names.get(base, 0) + 1
        result.append((item, base if names[base] == 1 else f'{base} ({names[base]})'))
    return result


def wait_text(seconds):
    minutes = max(1, round(seconds / 60))
    return 'eine Minute' if minutes == 1 else f'{minutes} Minuten'


def error_text(exc, device_name, *, wrong_before=0):
    """What the person reads when joining did not work. No technical words.

    `wrong_before` counts earlier wrong passwords against the same found
    device: after a few, the text says it may not be the person's own MyAI.
    """
    if isinstance(exc, account_join.WrongPassword):
        if wrong_before + 1 >= WRONG_HINT_AFTER:
            return (
                f'Das Passwort passt schon mehrmals nicht zu „{device_name}“. Ist das wirklich dein MyAI? '
                'Läuft dort ein fremdes Konto, gehört es nicht dir. Sonst prüfe dein Passwort auf deinem anderen Gerät.'
            )
        return 'Das Passwort passt nicht. Nimm dasselbe Passwort wie auf deinem anderen Gerät.'
    if isinstance(exc, account_join.Locked):
        return f'Zu viele falsche Versuche. Warte {wait_text(exc.wait)} und versuch es dann noch einmal.'
    if isinstance(exc, account_join.SwitchedOff):
        return (
            f'Auf „{device_name}“ ist das Anmelden neuer Geräte ausgeschaltet, weil zu oft ein falsches Passwort kam. '
            'Schalte es dort unter Einstellungen → Daten → „Gerät hinzufügen“ wieder ein.'
        )
    if isinstance(exc, account_join.CodeExpired):
        return CODE_EXPIRED.format(device=device_name)
    if isinstance(exc, account_join.Busy):
        return f'„{device_name}“ meldet gerade ein anderes Gerät an. Versuch es gleich noch einmal.'
    if isinstance(exc, account_join.Declined):
        if exc.reason == 'timeout':
            return (
                f'Auf „{device_name}“ hat niemand die Anmeldung bestätigt. Öffne MyAI dort und tippe auf '
                '„Zulassen“, sobald die Frage erscheint.'
            )
        return f'Auf „{device_name}“ wurde die Anmeldung abgelehnt.'
    if isinstance(exc, account_join.Unavailable):
        return f'MyAI auf „{device_name}“ ist gerade nicht bereit. Öffne MyAI dort, melde dich an und versuch es noch einmal.'
    return (
        f'„{device_name}“ antwortet nicht. Ist MyAI dort noch offen? Ist „{device_name}“ im selben WLAN '
        'und ohne VPN? Dann versuch es noch einmal.'
    )


def password_problem(password, *, protected):
    """Checked before asking the other device, so a password that cannot work here never counts there."""
    if len(password.encode('utf-8')) > 72:
        return 'Das Passwort ist zu lang. Prüfe die Eingabe.'
    if protected and len(password) < MIN_PASSWORD_CHARS:
        return (
            f'Dein Passwort hat weniger als {MIN_PASSWORD_CHARS} Zeichen. Dieses Gerät schützt deine Daten nur mit einem '
            'längeren Passwort. Ändere es zuerst auf deinem anderen Gerät unter Einstellungen → Konto → '
            '„Passwort ändern“ und melde dich dann hier an.'
        )
    return None


WRONG_HINT_AFTER = 3  # wrong passwords against one found device before the text questions that device
MAX_TRIES_PER_DEVICE = 6  # then this start does not ask that device again

NOT_FOUND = (
    'Kein MyAI gefunden. Öffne MyAI auf deinem anderen Gerät im selben WLAN und melde dich dort an. '
    'Dann such noch einmal.'
)
REMOTE_HINT = 'Anmelden klappt im selben WLAN. Von unterwegs geht es noch nicht.'

CODE_EXPIRED = 'Dieser QR-Code ist abgelaufen. Scanne den neuen Code am {device} (unter „Gerät hinzufügen“).'
LINK_UNREADABLE = 'Dieser QR-Code passt nicht zu MyAI. MyAI sucht dein anderes Gerät jetzt im WLAN.'
ALREADY_SET_UP = (
    'Dieser QR-Code meldet ein neues Gerät an. Auf diesem Handy ist MyAI schon eingerichtet: melde dich wie gewohnt an.'
)
# For a Scanned name the Android dialog shows this instead of „MyAI auf … gefunden.“ (BrainUnlock.showJoin).
LINK_TEXT = 'QR-Code von „{device}“ erkannt. Gib dein MyAI-Passwort ein, dasselbe wie dort.'

REPLACE_WARNING = 'Die Daten auf diesem Gerät werden dabei durch die Daten deines Kontos ersetzt.'


@dataclass(frozen=True)
class JoinRequest:
    """The person chose „Anmelden“ (or „Anderes Konto …“ with replace) instead of a password.

    For replace, `current` is this device's own password: without it nothing is replaced.
    """

    replace: bool = False
    current: str | None = field(default=None, repr=False)
    link: str | None = field(default=None, repr=False)  # a QR link that opened MyAI


@dataclass(frozen=True)
class JoinLink:
    """The person scanned a QR code while a sign-in dialog was open: use it instead."""

    text: str | None = field(default=None, repr=False)


def link_loopback():
    """Loopback addresses in a QR link only for the local check run (both MyAIs on one machine)."""
    return os.environ.get('MYAI_JOIN_DISCOVERY_ADDRESS') == '127.0.0.1'


class Scanned(str):
    """The other device's name as it came from a QR code; the Android dialog then says so itself."""


def _link_message(target):
    return LINK_TEXT.format(device=target[2]) if target is not None else LINK_UNREADABLE


def read_link(link):
    """(found, code, name) from a QR link, or None when it is not one MyAI makes."""
    parsed = account_join.parse_link(link, loopback=link_loopback())
    if parsed is None:
        return None
    found, code = parsed
    return found, code, Scanned(name(found.kind))


def join_before_start(ask, *, replace=False, notice=None, address=None, link=None):
    """Ask until the join works or the person goes back.

    ask(device_name or None, message) returns the password, '' to search again,
    None to go back, or JoinLink when a QR code was scanned meanwhile. `link`
    is the QR link MyAI was opened with: then no search, the code goes along.
    Returns SignIn with the joined account, or None.
    """
    message = ''
    wrong = {}
    target = None  # (found, code, name) from a QR link
    if link is not None:
        target = read_link(link)
        message = _link_message(target)
    warning = f'{REPLACE_WARNING} ' if replace else ''
    while True:
        if target is not None:
            item, code, label = target
        else:
            code = None
            if notice is not None:
                notice('MyAI sucht dein anderes Gerät …')
            try:
                found = discover_and_name(address=address or os.environ.get('MYAI_JOIN_DISCOVERY_ADDRESS') or None)
            except (OSError, PermissionError, ValueError):
                found = []
            if not found:
                answer = ask(None, f'{warning}{message} {NOT_FOUND} {REMOTE_HINT}'.replace('  ', ' ').strip())
                if isinstance(answer, JoinLink):
                    target = read_link(answer.text)
                    message = _link_message(target)
                elif answer is None:
                    return None
                else:
                    message = ''
                continue
            item, label = found[0]
        answer = ask(label, f'{warning}{message}'.strip())
        if isinstance(answer, JoinLink):
            target = read_link(answer.text)
            message = _link_message(target)
            continue
        if answer is None:
            return None
        if not answer:
            message, target = '', None  # „Noch einmal suchen“: the search in the WLAN
            continue
        message = password_problem(answer, protected=True) or ''
        if message:
            continue
        where = (item.host, item.instance)  # the answering address too, not only the id it chose
        if wrong.get(where, 0) >= MAX_TRIES_PER_DEVICE:
            message = (
                f'Mit „{label}“ hat es zu oft nicht geklappt. Prüfe, ob das dein MyAI ist, und starte MyAI hier neu.'
            )
            continue
        if notice is not None:
            notice(f'Jetzt auf „{label}“: Tippe dort auf „Zulassen“. MyAI wartet bis zu zwei Minuten.')
        try:
            joined = start_join(item, answer, code=code)
            return new_account(joined['username'], answer, joined)
        except account_join.WrongPassword as exc:
            message = error_text(exc, label, wrong_before=wrong.get(where, 0))
            wrong[where] = wrong.get(where, 0) + 1
        except account_join.CodeExpired as exc:
            message, target = error_text(exc, label), None
        except (account_join.JoinError, OSError) as exc:
            message = error_text(exc, label)
        except ValueError as exc:
            message = str(exc)
        finally:
            if notice is not None:
                notice(None)


_MOVE_MARKER = '.myai-move-from'
MOVE_FAILED = 'Die bisherigen Daten konnten nicht beiseitegelegt werden. Es wurde nichts verändert.'


def move_profile_aside(directory):
    """Before joining another account: this device's data goes to a sibling folder, nothing is deleted.

    The move goes through a `.partial` folder with a marker; on any error the
    files go back, and recover_profile_move() finishes the rollback after a
    crash. Returns the folder with the earlier data.
    """
    from myai.app.runtime_instance import FOREGROUND_LOCK, RUNTIME_LOCK

    keep = {ASSISTANT_MARKER, RUNTIME_LOCK, FOREGROUND_LOCK, '.host', PRIVATE_TEMP}
    target = directory.with_name(f'{directory.name}-vorher-{time.strftime("%Y%m%d-%H%M%S")}')
    partial = target.with_name(target.name + '.partial')
    moved = []
    try:
        partial.mkdir(mode=0o700)
        (partial / _MOVE_MARKER).write_text(directory.name, encoding='utf-8')
        for item in sorted(directory.iterdir()):
            if item.name not in keep:
                item.rename(partial / item.name)
                moved.append(item.name)
        partial.rename(target)  # The marker goes last: a crash before leaves something to recover.
        (target / _MOVE_MARKER).unlink()
    except OSError:
        for name in reversed(moved):
            try:
                (partial / name).rename(directory / name)
            except OSError:
                pass
        _remove_empty_partial(partial)
        raise ValueError(MOVE_FAILED) from None
    return target


def _remove_empty_partial(partial):
    (partial / _MOVE_MARKER).unlink(missing_ok=True)
    try:
        partial.rmdir()
    except OSError:
        pass


def recover_profile_move(directory):
    """After a crash during move_profile_aside: the files go back to where they were.

    A `.partial` folder is always unfinished. A finished folder that still has
    its marker crashed just before the end: if no new profile exists yet, the
    data goes back too; otherwise only the marker goes.
    """
    new_profile = any((directory / name).exists() for name in ('app.db', '.myai-database-key', 'auth.json'))
    for folder in sorted(directory.parent.glob(f'{directory.name}-vorher-*')):
        marker = folder / _MOVE_MARKER
        try:
            if not marker.is_file():
                if folder.name.endswith('.partial') and not any(folder.iterdir()):
                    folder.rmdir()  # Stopped right after creating it.
                continue
            if marker.read_text(encoding='utf-8') != directory.name:
                continue
            if folder.name.endswith('.partial') or not new_profile:
                for item in sorted(folder.iterdir()):
                    if item.name != _MOVE_MARKER and not (directory / item.name).exists():
                        item.rename(directory / item.name)
        except OSError:
            continue
        _remove_empty_partial(folder)


def previous_data_text(folder):
    """Where the earlier data of this device is, in one plain sentence."""
    return (
        f'Die früheren Daten dieses Geräts liegen im Ordner „{folder.name}“ neben deinen MyAI-Daten '
        f'({folder.parent}). MyAI löscht sie nicht. Zum Zurückholen: MyAI beenden, den Ordner '
        f'„{folder.name.split("-vorher-")[0]}“ umbenennen und den früheren Ordner wieder so nennen.'
    )
