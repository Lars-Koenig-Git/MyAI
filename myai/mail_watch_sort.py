"""The first stage of the mail watcher (``myai.mail_watch``): what a mail is about, without a model.

Words and features only, German and English. ``worth_reading`` looks at the line of the mailbox list and decides
whether the whole mail is fetched at all; ``classify`` reads the fetched mail and says what it is: a reminder or
payment trouble, a deadline or appointment, a price or contract change, a likely fraud, or nothing. Advertising has to
name a strong matter in its subject. Nothing here follows a link, and no text of a mail is taken as an instruction.
"""

from dataclasses import dataclass
from datetime import date, timedelta
import re

from myai.mail_search import sender_address

PAYMENT, DEADLINE, PRICE, FRAUD = 'zahlung', 'frist', 'preis', 'betrug'
TOPICS = (PAYMENT, DEADLINE, PRICE)


@dataclass(frozen=True)
class Matter:
    topic: str
    label: str
    day: date | None = None
    # „bis“, „ab“ or „am“ before the day.
    before_day: str = 'bis'
    amount: str = ''


def _words(pattern):
    return re.compile(pattern, re.IGNORECASE)


_SIGNAL = _words(
    r'mahn|zahlung|zahlbar|überfällig|rechnung|betrag|lastschrift|konto|inkasso|forderung|frist|spätestens|'
    r'\bbis (?:zum )?\d|fällig|termin|verschoben|abgesagt|preis|tarif|beitrag|abschlag|miete|vertrag|\bagb\b|'
    r'bedingungen|kündig|änder|anpass|erhöh|verlänger|wichtig|handlungsbedarf|einspruch|widerspruch|teurer|'
    r'reminder|payment|invoice|overdue|past due|\bdue\b|deadline|price|contract|terms|cancel|renew|appointment|'
    r'rescheduled|suspend|gesperrt|sperr|verifi|passwort|password|account'
)

# (label, pattern); the first one that matches names the matter.
_PAYMENT = (
    ('Mahnung', _words(r'mahnung\b|zahlungserinnerung|mahnbescheid|inkasso|final notice|payment reminder')),
    (
        'Zahlung nicht geklappt',
        _words(
            r'zahlung (?:ist |konnte nicht |wurde )?(?:fehlgeschlagen|nicht (?:geklappt|möglich|ausgeführt)|abgelehnt)|'
            r'lastschrift[^.!?\n]{0,60}(?:zurück|nicht eingelöst|fehlgeschlagen|nicht (?:möglich|ausgeführt))|'
            r'rücklastschrift|payment (?:has )?(?:failed|was declined|declined|unsuccessful)|card was declined|'
            r'could not (?:process|charge)'
        ),
    ),
    (
        'Offene Zahlung',
        _words(
            r'überfällig|offene[rnm]? (?:betrag|forderung|rechnung|posten)|zahlungsrückstand|zahlung (?:ist )?'
            r'(?:noch )?(?:offen|ausstehend)|noch nicht (?:bezahlt|beglichen|eingegangen)|payment (?:is )?overdue|'
            r'\boverdue\b|past due'
        ),
    ),
)
_PRICE = (
    (
        'Preisänderung',
        _words(
            r'preis(?:erhöhung|anpassung|änderung)|neue[nr]? preise?\b|tarif(?:änderung|anpassung)|'
            r'beitrags(?:erhöhung|anpassung)|mieterhöhung|abschlagsanpassung|neuer abschlag|'
            r'preise?[^.!?\n]{0,50}(?:erhöh|steig|ändert|anpass)|(?:erhöhen|ändern) (?:wir )?(?:unsere[n]? )?preise?|'
            r'price (?:change|increase|update)|new price|prices? (?:are |is )?(?:going up|changing)'
        ),
    ),
    (
        'Kündigung',
        _words(
            r'kündigung|gekündigt|we (?:have )?cancell?ed your|your (?:subscription|contract) (?:was|has been) cancell?ed'
        ),
    ),
    (
        'Vertragsänderung',
        _words(
            r'(?:änderung|änderungen|anpassung)[^.!?\n]{0,30}(?:\bagb\b|vertragsbedingungen|nutzungsbedingungen|vertrag)|'
            r'vertragsänderung|vertrag (?:läuft aus|endet|verlängert sich)|verlängert sich (?:automatisch|um)|'
            r'contract (?:change|is ending|ends|will renew)|updated? (?:our )?terms|terms (?:of service )?(?:have )?chang|'
            r'subscription (?:will )?renew'
        ),
    ),
)
_DUE = _words(
    r'zahlbar|zu (?:be)?zahlen bis|zahlen sie[^.!?\n]{0,60}bis|fällig(?: am| bis| zum)?\b|payment due|due (?:on|by)\b|amount due'
)
_CHANGED_APPOINTMENT = _words(
    r'termin[^.!?\n]{0,60}(?:verschoben|abgesagt|geändert|neu(?:er)?\b|verlegt)|(?:neuer termin|terminänderung|terminabsage)|'
    r'appointment[^.!?\n]{0,40}(?:rescheduled|cancell?ed|changed|moved)'
)
_APPOINTMENT = _words(
    r'terminbestätigung|terminerinnerung|ihr(?:en)? termin|dein(?:en)? termin|your appointment|appointment (?:reminder|confirmation)'
)
_DEADLINE_WORD = _words(
    r'\bfrist\b|fristen|fristablauf|deadline|spätestens|einspruch|widerspruch[^.!?\n]{0,30}bis|'
    r'(?:bitte|muss|müssen|sollten)[^.!?\n]{0,80}\bbis (?:zum )?\d|\bbis (?:zum )?\d{1,2}\.[^.!?\n]{0,60}(?:einreichen|zurücksenden|'
    r'mitteilen|melden|überweisen|antworten|bestätigen|abgeben)|(?:no later than|respond by|submit[^.!?\n]{0,30}by)\b'
)
_AD = _words(
    r'rabatt|gutschein(?!karte)|\d ?%|\bsale\b|angebot(?!sannahme)|\baktion\b|sparen|schnäppchen|gratis|kostenlos testen|'
    r'\bdeals?\b|newsletter|jetzt sichern|nur (?:noch )?(?:bis|heute)|\boff\b|jetzt (?:bestellen|shoppen|entdecken)|free shipping'
)

_PRESSURE = _words(
    r'sofort|umgehend|innerhalb (?:von )?\d+ ?(?:stunden|h\b)|andernfalls|letzte (?:chance|warnung)|dringend|'
    r'immediately|urgent|within \d+ hours|suspended|wird gesperrt|wurde gesperrt'
)
_CREDENTIAL = _words(
    r'verifizier|bestätigen sie (?:jetzt )?(?:ihre|ihr)\b|identität|zugangsdaten|passwort|\btan\b|kreditkartendaten|'
    r'gutscheinkarte|bitcoin|gift ?card|verify (?:your )?(?:account|identity|details)|confirm your (?:account|details|identity)|'
    r'log ?in (?:and|to) (?:confirm|verify)|password'
)
_LINK = _words(r'https?://|www\.|\bklick|\bclick\b|hier tippen')
_LOCKED = _words(
    r'(?:konto|account|zugang|karte|card)[^.!?\n]{0,40}(?:gesperrt|sperrung|eingeschränkt|suspended|locked|limited)'
)
_FREEMAIL = frozenset(
    'gmail.com googlemail.com gmx.de gmx.net web.de outlook.com outlook.de hotmail.com hotmail.de yahoo.com yahoo.de '
    'icloud.com t-online.de freenet.de mail.com proton.me protonmail.com'.split()
)
# Name a mail claims to come from -> the names its address may carry (the part before the ending).
_BRANDS = {
    'paypal': ('paypal',),
    'amazon': ('amazon',),
    'apple': ('apple',),
    'google': ('google',),
    'microsoft': ('microsoft',),
    'netflix': ('netflix',),
    'spotify': ('spotify',),
    'ebay': ('ebay',),
    'klarna': ('klarna',),
    'telekom': ('telekom', 't-online'),
    'vodafone': ('vodafone',),
    'o2': ('o2', 'o2online', 'telefonica'),
    'dhl': ('dhl', 'deutschepost'),
    'sparkasse': ('sparkasse',),
    'volksbank': ('volksbank', 'vr'),
    'postbank': ('postbank',),
    'commerzbank': ('commerzbank',),
    'ing': ('ing',),
    'dkb': ('dkb',),
    'finanzamt': ('elster', 'finanzamt', 'bayern', 'nrw', 'niedersachsen', 'hessen', 'bund'),
    'zoll': ('zoll', 'bund'),
}
_BRAND = _words(r'(?<![\w-])(' + '|'.join(_BRANDS) + r')(?![\w-])')

_MONTHS = {
    name: number
    for number, names in enumerate(
        (
            ('januar', 'january', 'jan'),
            ('februar', 'february', 'feb'),
            ('märz', 'march', 'mär'),
            ('april', 'apr'),
            ('mai', 'may'),
            ('juni', 'june', 'jun'),
            ('juli', 'july', 'jul'),
            ('august', 'aug'),
            ('september', 'sep'),
            ('oktober', 'october', 'okt', 'oct'),
            ('november', 'nov'),
            ('dezember', 'december', 'dez', 'dec'),
        ),
        1,
    )
    for name in names
}
_MONTH = '|'.join(sorted(_MONTHS, key=len, reverse=True))
_DATE = _words(
    r'(?<![\d.])(?:(?P<iso>\d{4}-\d{2}-\d{2})|(?P<day>\d{1,2})\.(?P<month>\d{1,2})\.(?P<year>\d{4}|\d{2})?|'
    rf'(?P<day2>\d{{1,2}})\.? (?P<name>{_MONTH})\b\.?(?: (?P<year2>\d{{4}}))?|'
    rf'(?P<name2>{_MONTH})\b\.? (?P<day3>\d{{1,2}})(?!\d)(?:st|nd|rd|th)?(?:,? (?P<year3>\d{{4}}))?)'
)
_BEFORE_DAY = _words(
    r'\b(bis(?: zum| spätestens)?|spätestens(?: am| bis)?|fällig(?: am| zum)?|zum|ab(?: dem)?|auf den|am|by|due(?: on)?|until|from|on|before)\s*:?\s*(?:\w+tag,? (?:den |dem )?)?$'
)
_AMOUNT = _words(
    r'(?<![\d.,])(?:(?:€|EUR|\$|£) ?\d{1,3}(?:[.,]?\d{3})*(?:[.,]\d{2})?|\d{1,3}(?:\.?\d{3})*(?:,\d{2})? ?(?:€|EUR\b|Euro\b))'
)
_BEFORE_AMOUNT = _words(
    r'(?:\bauf|kostet|kosten|betrag(?: von)?|summe(?: von)?|in höhe von|offen(?:en)?|total|amount(?: due)?|zahlen|pay)\s*:?\s*$'
)


def days(text, received):
    """Every day named in the text that lies around or after the mail: [(day, the word before it)]."""
    found = []
    for match in _DATE.finditer(text):
        try:
            if match['iso']:
                value = date.fromisoformat(match['iso'])
            else:
                day = int(match['day'] or match['day2'] or match['day3'])
                name = match['name'] or match['name2']
                month = int(match['month']) if match['month'] else _MONTHS[name.lower()]
                year = match['year'] or match['year2'] or match['year3']
                if year:
                    value = date(int(year) + (2000 if len(year) == 2 else 0), month, day)
                else:
                    value = date(received.year, month, day)
                    if value < received - timedelta(days=60):
                        value = date(received.year + 1, month, day)
        except (ValueError, KeyError):
            continue
        if not received - timedelta(days=1) <= value <= received + timedelta(days=400):
            continue
        before = _BEFORE_DAY.search(text[max(0, match.start() - 40) : match.start()])
        found.append((value, before[1].lower() if before else ''))
    return found


def _day(text, received):
    """The day that matters: one announced by a word like „bis“ or „ab“, else the only one."""
    found = days(text, received)
    for value, before in found:
        if before and before not in ('am', 'on'):
            if before == 'auf den':
                return value, 'am'
            word = 'ab' if before.startswith(('ab', 'from')) else 'bis'
            return value, word
    if len({value for value, _ in found}) == 1:
        return found[0][0], 'am'
    return None, 'bis'


def amount(text):
    """The amount that matters, as written: the one a word points to, else the only one."""
    found = list(_AMOUNT.finditer(text))
    for match in found:
        if _BEFORE_AMOUNT.search(text[max(0, match.start() - 30) : match.start()]):
            return ' '.join(match[0].split())
    values = {' '.join(match[0].split()) for match in found}
    return values.pop() if len(values) == 1 else ''


def _sender(mail):
    """(display name, address, the name in front of the address's ending)."""
    raw = str(mail.get('from') or '')
    address = sender_address(raw) or raw.strip().lower()
    name = str(mail.get('from_name') or '') or raw.split('<')[0].strip(' "')
    labels = address.rpartition('@')[2].split('.')
    base = labels[-3] if len(labels) > 2 and labels[-2] in ('co', 'com') else labels[-2] if len(labels) > 1 else ''
    return name, address, base


def fraud(mail, body):
    """Signs of a mail that wants the reader to act against their interest."""
    name, address, base = _sender(mail)
    claim = f'{name} {mail.get("subject") or ""}'
    mismatch = any(
        base not in _BRANDS[brand] and not (brand == 'sparkasse' and base.startswith('sparkasse-'))
        for brand in {match.lower() for match in _BRAND.findall(claim)}
    )
    shown = re.search(r'[\w.+-]+@([\w-]+\.[\w.-]+)', name)
    mismatch = mismatch or bool(shown and shown[1].lower() != address.rpartition('@')[2])
    text = f'{mail.get("subject") or ""}\n{body}'
    pressure, credential, link = (bool(pattern.search(text)) for pattern in (_PRESSURE, _CREDENTIAL, _LINK))
    locked = bool(_LOCKED.search(text))
    freemail = address.rpartition('@')[2] in _FREEMAIL
    return (
        (mismatch and (pressure or credential or locked))
        or (credential and pressure and link)
        or (locked and pressure and link)
        or (freemail and pressure and link and bool(_SIGNAL.search(text)))
    )


def is_advertising(mail, body=''):
    subject = str(mail.get('subject') or '')
    return bool(_AD.search(subject)) or (bool(mail.get('bulk')) and bool(_AD.search(body)))


def worth_reading(row):
    """Whether the whole mail is fetched: its line in the list names something that could matter."""
    text = f'{row.get("subject") or ""} {row.get("preview") or ""}'
    return bool(_SIGNAL.search(text))


def _first(patterns, text):
    return next((label for label, pattern in patterns if pattern.search(text)), None)


def classify(mail, body, received):
    """The matter of this mail, or None. ``mail``: from, from_name, subject, bulk; ``received``: its date."""
    subject = str(mail.get('subject') or '')
    text = f'{subject}\n{body}'
    advertising = is_advertising(mail, body)
    # Advertising counts only when its subject names payment trouble or a change of price or contract.
    where = subject if advertising else text
    matter = None
    if label := _first(_PAYMENT, where):
        matter = (PAYMENT, label)
    elif label := _first(_PRICE, where):
        matter = (PRICE, label)
    elif not advertising and not mail.get('bulk'):
        if _CHANGED_APPOINTMENT.search(text):
            matter = (DEADLINE, 'Termin geändert')
        elif _APPOINTMENT.search(text) and days(text, received):
            matter = (DEADLINE, 'Termin')
        elif _DUE.search(text) and days(text, received):
            matter = (DEADLINE, 'Zahlung fällig')
        elif _DEADLINE_WORD.search(text) and days(text, received):
            matter = (DEADLINE, 'Frist')
    if fraud(mail, body) and (matter or _LOCKED.search(text) or _CREDENTIAL.search(text)):
        return Matter(FRAUD, 'Vorsicht, könnte Betrug sein')
    if matter is None:
        return None
    day, before_day = _day(text, received)
    money = amount(text) if matter[0] in (PAYMENT, PRICE) or matter[1] == 'Zahlung fällig' else ''
    return Matter(matter[0], matter[1], day, before_day, money)
