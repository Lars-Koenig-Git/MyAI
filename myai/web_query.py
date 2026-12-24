"""What a web search may contain: the model words it freely; only what looks like a secret stays back.

The check for secrets is a backstop, not a wall: a disguised or split secret is not recognised. What
keeps a search harmless is the instruction to the model and that the words reach only the search service
the person chose, never the author of a mail or page.
"""

import re
import unicodedata
from urllib.parse import unquote, urlsplit

MAX_QUERY = 400
SECRET = (
    'Die Suchanfrage enthält etwas, das wie ein Passwort, ein Zugangscode, eine IBAN oder eine Kartennummer aussieht. '
    'Suche ohne diese Angabe.'
)

SECRET_ADDRESS = (
    'Die Adresse enthält etwas, das wie ein Passwort, ein Zugangscode, eine IBAN oder eine Kartennummer aussieht. '
    'Öffne sie ohne diese Angabe.'
)


class RejectedCall(ValueError):
    """Wrong arguments: nothing was sent, and the call does not count against the limit of the answer."""


# Beginnings that only real keys have, followed by a long unbroken run („sk-hynix-hbm4“ is a product).
_KEY = re.compile(
    r'-----BEGIN|\beyJ[\w-]{10,}\.[\w-]{10,}|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bAIza[\w-]{30,}'
    r'|\b(?:sk-|sk_live_|sk_test_|rk_live_|ghp_|gho_|ghu_|ghs_|github_pat_|glpat-|hf_|tvly-|xox[abpr]-)[\w-]*?[A-Za-z0-9]{16,}'
)
# „Passwort: geheim“, „Passwort ist Sommer24“, „PIN: 4711“; a label without a value („Passwort Windows11
# zurücksetzen“, „tan 30°“) is an ordinary search.
_LABELLED = re.compile(
    r'\b(?:(?:passwort|password|kennwort|passphrase)\s*(?:[:=]\s*\S{4,}|(?:ist|lautet|is)\s+(?=\S*\d)\S{4,})'
    r'|(?:zugangscode|pin|tan|cvv|cvc)\s*(?:[:=]|ist\b|lautet\b)\s*\d{3,8}\b'
    r'|(?:token|secret|api[-_ ]?key|schlüssel)\s*(?:[:=]|ist\b|lautet\b|is\b)\s*(?=\S*\d)[^\s,;]{8,})',
    re.I,
)
_WORD = re.compile(r'\S+')
_PLAIN = re.compile(r'[A-Za-z0-9]{16,}')
_CARD = re.compile(r'(?<![\d-])\d(?:[ -]?\d){13,15}(?![\d-])')
_IBAN = re.compile(r'\b[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]){11,30}', re.I)
_IBAN_LENGTH = {
    **dict.fromkeys(('NO',), 15),
    **dict.fromkeys(('BE',), 16),
    **dict.fromkeys(('DK', 'FI', 'NL'), 18),
    **dict.fromkeys(('SI',), 19),
    **dict.fromkeys(('AT', 'EE', 'LT', 'LU'), 20),
    **dict.fromkeys(('CH', 'HR', 'LI', 'LV'), 21),
    **dict.fromkeys(('BG', 'DE', 'GB', 'IE'), 22),
    **dict.fromkeys(('CZ', 'ES', 'RO', 'SE', 'SK'), 24),
    **dict.fromkeys(('PT',), 25),
    **dict.fromkeys(('IS', 'TR'), 26),
    **dict.fromkeys(('FR', 'GR', 'IT', 'MC'), 27),
    **dict.fromkeys(('CY', 'HU', 'PL'), 28),
    **dict.fromkeys(('MT',), 31),
}


def _plain(text):
    """Spelled out: invisible characters gone, look-alike forms joined."""
    text = unicodedata.normalize('NFKC', text)
    return ''.join(char for char in text if unicodedata.category(char) != 'Cf')


def _is_iban(found):
    text = re.sub(r'[ -]', '', found).upper()
    text = text[: _IBAN_LENGTH.get(text[:2], 0)]
    if len(text) != _IBAN_LENGTH.get(text[:2]):
        return False
    return int(''.join(str(int(char, 36)) for char in text[4:] + text[:4])) % 97 == 1


def _is_card(found):
    digits = [int(char) for char in found if char.isdigit()]
    if digits[0] not in (3, 4, 5, 6):
        return False
    doubled = sum(sum(divmod(2 * digit, 10)) for digit in digits[-2::-2])
    return (doubled + sum(digits[-1::-2])) % 10 == 0


def _is_random(text):
    """A run of letters and digits no word looks like: a key or an access code. A checksum (hex) is not."""
    if re.fullmatch(r'[0-9a-f]+|[0-9A-F]+', text):
        return False
    kinds = [char.isdigit() for char in text]
    changes = sum(a != b for a, b in zip(kinds, kinds[1:]))
    mixed = any(char.islower() for char in text) and any(char.isupper() for char in text)
    return changes >= 3 and (mixed or len(text) >= 24)


def _is_password(word):
    """Letters, digits and signs all mixed up; „Windows11?“, „#Landtagswahl2026“ and „US$100Mio“ are not."""
    word = word.strip('.,;:()"\'„“')
    if not 8 <= len(word) <= 64 or '/' in word or '@' in word:
        return False
    kinds = ['digit' if char.isdigit() else 'letter' if char.isalpha() else 'sign' for char in word]
    return (
        any(char in '!$%^*~#&?' for char in word[1:-1])
        and sum(a != b for a, b in zip(kinds, kinds[1:])) >= 4
        and any(char.islower() for char in word)
        and any(char.isupper() for char in word)
    )


def secrets_in(text):
    """The parts of a text that look like a password, key, IBAN or card number."""
    found = [match[0] for pattern in (_KEY, _LABELLED) for match in pattern.finditer(text)]
    found += [match[0] for match in _IBAN.finditer(text) if _is_iban(match[0])]
    found += [match[0] for match in _CARD.finditer(text) if _is_card(match[0])]
    found += [match[0] for match in _PLAIN.finditer(text) if _is_random(match[0])]
    found += [word for word in _WORD.findall(text) if _is_password(word)]
    return found


def checked_address(url):
    """An address the model knows by itself, as it is opened; RejectedCall when it carries more than a place."""
    parts = urlsplit(url)
    if parts.query:
        raise RejectedCall('Öffne die Adresse ohne den Teil ab dem Fragezeichen.')
    if len(url) > MAX_QUERY:
        raise RejectedCall('Diese Adresse ist zu lang.')
    # Once as it stands and once word by word: slashes and dashes join what would be noticed alone.
    text = _plain(unquote(url))
    if secrets_in(text) or secrets_in(re.sub(r'[/._~+-]+', ' ', text)):
        raise RejectedCall(SECRET_ADDRESS)
    return url


def checked_query(query, request):
    """The query as it goes to the search service; RejectedCall in plain words otherwise."""
    if not isinstance(query, str):
        raise RejectedCall('Bitte eine Suchanfrage angeben.')
    query = ' '.join(_plain(query).split())
    if not query or len(query) > MAX_QUERY or any(unicodedata.category(char) == 'Cc' for char in query):
        raise RejectedCall(f'Bitte eine Suchanfrage mit höchstens {MAX_QUERY} Zeichen angeben.')
    typed = None
    for piece in secrets_in(query):
        typed = typed or ' '.join(_plain(str(request.get('message') or '')).split())
        # What the person typed into this question may be looked up.
        if piece not in typed:
            raise RejectedCall(SECRET)
    return query
