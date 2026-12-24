"""The seven fixed ways to calculate (14c), after MyDL Studio „Daten & Ergebnisse“
(``products/studio/packages/data-results/src/numeric.ts``, from MyDL Studio by the same author): exact fractions throughout, a result is
always „a value or a reason“, and rounding happens only in the wording.

A result is ``{'wert': [numerator, denominator] | None, 'grund', 'einheit', 'stellen'}``: the exact value in whole
units of ``10**-stellen`` of its unit (cents of a money unit with ``stellen`` 2, percent with ``einheit`` '%'), or no
value and a sentence why (``grund``). Missing is never 0: a share of nothing has no value, it is not „0 %“. Some
results carry more: ``veraenderung`` the difference (``differenz``) and, between two percentages, the change in
percentage points (``punkte``). An add-on may bring ways of its own and rules about columns that cannot be added up
(``ergaenzen``).

Units: a currency (``WAEHRUNGEN``), '' for a plain number, '%', 'Pp' (percentage points), counted things
(``Buchungen``, ``Bons``, ``Verkäufe``) and any other word a column names (``Besucher``, ``kg``), written after the number. Operands of the same calculation must have the same unit; money is never
added to a count. ``text`` writes a result in German, rounded half away from zero as ``numeric.ts`` does
(``roundedQuotient``): money to its cents, percent and percentage points to one place, other numbers to their own
places and a mean to at most two more. ``RECHNEN`` names this set of rules; it goes with every stored result.
"""

from decimal import Decimal, InvalidOperation
from fractions import Fraction
import math
import re

from .summary import _STEPS, _exponent

RECHNEN = 1
ARTEN = ('anzahl', 'summe', 'mittel', 'differenz', 'anteil', 'verhaeltnis', 'veraenderung')
WAEHRUNGEN = {'EUR': '€', 'USD': '$', 'GBP': '£', 'CHF': 'CHF'}
GEZAEHLT = {'Buchungen': ('Buchung', 'Buchungen'), 'Bons': ('Bon', 'Bons'), 'Verkäufe': ('Verkauf', 'Verkäufe'),
            'Tage': ('Tag', 'Tage')}  # fmt: skip
MAX_DIGITS = 60  # an operand or result beyond this has no value (``numeric.ts``: NumericUnsupported)
# Which columns cannot be added up, by their headings (``summierbar``): ``woerter`` as whole words or, with
# ``ganz`` False, anywhere in the heading; ``geld_ausnahme``: words that also name real amounts (Betrag Position,
# Monatliche Rate): in a column of money they add up, unless a word of another rule stands beside them. An add-on
# brings more rules (``ergaenzen``).
REGELN_KERN = (
    {'woerter': ('position', 'rate', 'quote', 'durchschn', 'durchschnitt', 'durchschnittlich', 'average', 'avg'),
     'ganz': True, 'geld_ausnahme': ('position', 'rate'),
     'grund': 'Anteile und Durchschnitte lassen sich nicht zusammenzählen. Rechne sie aus den Summen.'},
)  # fmt: skip
_regeln = {}  # Kennung der Erweiterung -> ihre Regeln
_arten = {}  # Kennung der Erweiterung -> {Art: {'braucht', 'run'}}
_SAETZE = {
    'nenner': 'Kein Wert: Es gibt nichts, worauf sich das bezieht (0).',
    'einheit': 'Kein Wert: Die Zahlen haben verschiedene Einheiten.',
    'gross': 'Kein Wert: Die Zahlen sind zu groß für eine genaue Rechnung.',
    'fehlt': 'Kein Wert: Es fehlt eine Zahl.',
}


def ergebnis(wert, einheit='', stellen=0, grund=''):
    """A result: ``wert`` a Fraction (or int) in whole units of ``10**-stellen``, or None with ``grund``."""
    if wert is not None:
        wert = Fraction(wert)
        if len(str(abs(wert.numerator))) > MAX_DIGITS or len(str(wert.denominator)) > MAX_DIGITS:
            wert, grund = None, _SAETZE['gross']
    if wert is None and not grund:
        grund = _SAETZE['fehlt']
    return {'wert': None if wert is None else [wert.numerator, wert.denominator], 'grund': '' if wert is not None
            else grund, 'einheit': einheit, 'stellen': stellen}  # fmt: skip


def kein(grund, einheit='', stellen=0):
    return ergebnis(None, einheit, stellen, grund)


def bruch(result):
    """The exact value of a result as a fraction of the unit itself (17,50 € → 35/2), or None."""
    if result['wert'] is None:
        return None
    return Fraction(*result['wert']) / 10 ** result['stellen']


_THOUSANDS = re.compile(r'[-+]?\d{1,3}(\.\d{3})+')


def _decimal(text):
    """``text`` as a Decimal, or None: German writing (``1.234,5``); a point with exactly three digits after it and
    no comma groups thousands (``1.000``, ``12.345.678``); a float goes through its shortest decimal form."""
    if type(text) is bool or text is None:
        return None
    if type(text) is int:
        return Decimal(text)
    if type(text) is float:
        if not math.isfinite(text):
            return None
        text = repr(text)
    elif type(text) is str:
        text = text.strip().replace('\u00a0', '').replace(' ', '')
        if ',' in text:
            text = text.replace('.', '').replace(',', '.')
        elif _THOUSANDS.fullmatch(text):
            text = text.replace('.', '')
    else:
        return None
    try:
        found = Decimal(text)
    except InvalidOperation:
        return None
    if not found.is_finite() or abs(found.adjusted()) > MAX_DIGITS:
        return None
    return found


def zahl(text):
    """A number as the chat or a person gives it (``400``, ``0.1``, ``'12,5'``, ``'1.000'``) as an exact fraction;
    None for anything else. A float goes through its shortest decimal form, so 0.1 stays one tenth."""
    found = _decimal(text)
    return None if found is None else Fraction(found)


def stellen_von(*zahlen, hoechstens=6):
    """The most places after the comma the given numbers have (``0,1`` and ``2,25`` → 2), up to ``hoechstens``."""
    found = 0
    for text in zahlen:
        number = _decimal(text)
        if number:
            found = max(found, -min(0, number.normalize().as_tuple().exponent))
    return min(found, hoechstens)


# ---------------------------------------------------------------- The nine ways


def anzahl(n, einheit='Buchungen', grund=''):
    """How many bookings or receipts; None (with ``grund``) when they cannot be counted surely."""
    return ergebnis(n, einheit, 0, grund) if n is not None else kein(grund or 'Bons unbekannt.', einheit)


def _woerter(name):
    return re.findall(r'[^\W_]+', str(name or '').casefold())


def _aktive(eintraege):
    from myai.tables.befehle import deutung

    return deutung.aktive_kennungen(eintraege)


def regeln():
    aktive = _aktive(_regeln)
    return [*REGELN_KERN, *(regel for kennung in sorted(aktive) for regel in aktive[kennung])]


def _trifft(regel, folded, woerter, geld):
    wanted = set(regel['woerter']) - (set(regel.get('geld_ausnahme', ())) if geld else set())
    return bool(woerter & wanted) if regel['ganz'] else any(wort in folded for wort in wanted)


def _verbot(name, geld=False):
    """The rule that keeps a column of this heading from being added up, or None."""
    folded = ' '.join(_woerter(name))
    woerter = set(folded.split())
    return next((regel for regel in regeln() if _trifft(regel, folded, woerter, geld)), None)


def summierbar(name, geld=False):
    """Whether a column of this heading may be added up (``regeln``: ratios and averages, and what an add-on names,
    such as reach that counts the same people again). „Position“ and „Rate“ also name real amounts (Betrag Position,
    Monatliche Rate): in a column of money (``geld``) they add up, unless a word of a ratio stands beside them."""
    return _verbot(name, geld) is None


def summe(einheiten, einheit='EUR', stellen=2, name=''):
    """The sum of a measure in whole units of ``10**-stellen`` (cents); refused for a column that cannot be added up
    (``summierbar``)."""
    geld = einheit not in ('', '%')
    verbot = _verbot(name, geld)
    if verbot is not None:
        return kein(verbot['grund'], einheit, stellen)
    return ergebnis(einheiten, einheit, stellen)


def _gleich(*results):
    return len({(item['einheit'], item['stellen']) for item in results}) == 1


def mittel(gesamt, nenner, je='Buchung', grund=''):
    """``gesamt`` ÷ ``nenner`` (bookings, receipts, days); no value when the denominator is 0 or unknown."""
    if gesamt['wert'] is None:
        return dict(gesamt)
    if nenner is None:
        return kein(grund or f'Kein Wert: Wie viele {je} es sind, ist nicht bekannt.', gesamt['einheit'],
                    gesamt['stellen'])  # fmt: skip
    if nenner == 0:
        return kein(_SAETZE['nenner'], gesamt['einheit'], gesamt['stellen'])
    return ergebnis(Fraction(*gesamt['wert']) / nenner, gesamt['einheit'], gesamt['stellen'])


def differenz(a, b):
    """``a`` − ``b``, same unit only."""
    if a['wert'] is None or b['wert'] is None:
        return kein(a['grund'] or b['grund'], a['einheit'], a['stellen'])
    if not _gleich(a, b):
        return kein(_SAETZE['einheit'], a['einheit'], a['stellen'])
    return ergebnis(Fraction(*a['wert']) - Fraction(*b['wert']), a['einheit'], a['stellen'])


def anteil(teil, gesamt):
    """``teil`` ÷ ``gesamt`` as percent; no value when the whole is 0 (never „0 %“)."""
    if teil['wert'] is None or gesamt['wert'] is None:
        return kein(teil['grund'] or gesamt['grund'], '%')
    if not _gleich(teil, gesamt):
        return kein(_SAETZE['einheit'], '%')
    if gesamt['wert'][0] == 0:
        return kein('Kein Anteil: Das Ganze ist 0.', '%')
    return ergebnis(Fraction(*teil['wert']) / Fraction(*gesamt['wert']) * 100, '%')


def verhaeltnis(a, b, prozent=False):
    """Sum ``a`` ÷ sum ``b`` (never the mean of the rows' own quotients); as percent with ``prozent`` (orders per
    visit). The unit is ``a``'s per ``b``'s, or none when both are the same."""
    if a['wert'] is None or b['wert'] is None:
        return kein(a['grund'] or b['grund'], '%' if prozent else '')
    if b['wert'][0] == 0:
        return kein(_SAETZE['nenner'], '%' if prozent else '')
    quotient = bruch(a) / bruch(b)
    if prozent:
        return ergebnis(quotient * 100, '%')
    if a['einheit'] == b['einheit']:
        return ergebnis(quotient, '')
    return ergebnis(quotient * 10 ** a['stellen'], a['einheit'], a['stellen'])


def veraenderung(alt, neu, unvollstaendig=''):
    """From ``alt`` to ``neu``: the change in percent (``wert``), the difference (``differenz``) and, between two
    percentages, the change in percentage points (``punkte``: „1 Prozentpunkt mehr, das sind 50 % mehr“). No
    relative change when ``alt`` is 0; nothing at all when a period is incomplete (``unvollstaendig`` says which)."""
    if unvollstaendig:
        return {**kein(unvollstaendig, '%'), 'differenz': kein(unvollstaendig, neu['einheit'], neu['stellen'])}
    unterschied = differenz(neu, alt)
    if unterschied['wert'] is None:
        return {**kein(unterschied['grund'], '%'), 'differenz': unterschied}
    found = {'differenz': unterschied}
    if neu['einheit'] == '%':
        found['punkte'] = {**unterschied, 'einheit': 'Pp'}
    if alt['wert'][0] == 0:
        return {**kein('Keine Veränderung in Prozent: Der frühere Wert ist 0.', '%'), **found}
    relativ = (Fraction(*neu['wert']) - Fraction(*alt['wert'])) / Fraction(*alt['wert']) * 100
    return {**ergebnis(relativ, '%'), **found}


def kosten(posten):
    """The total of cost items ``[(name, result)]``; the same item (same name, same amount) counts once, the same
    name with another amount has no total. ``(result, counted names)``."""
    seen, total, names = {}, None, []
    for name, betrag in posten:
        key = ' '.join(str(name).casefold().split())
        if betrag['wert'] is None:
            return kein(betrag['grund']), names
        if key in seen:
            if seen[key] != betrag['wert']:
                return kein(f'Kein Wert: „{name}“ steht mit zwei verschiedenen Beträgen da.', betrag['einheit'],
                            betrag['stellen']), names  # fmt: skip
            continue
        seen[key] = betrag['wert']
        names.append(str(name))
        total = betrag if total is None else _plus(total, betrag)
        if total['wert'] is None:
            return total, names
    return (total or kein(_SAETZE['fehlt'])), names


def _plus(a, b):
    if not _gleich(a, b):
        return kein(_SAETZE['einheit'], a['einheit'], a['stellen'])
    return ergebnis(Fraction(*a['wert']) + Fraction(*b['wert']), a['einheit'], a['stellen'])


def zusammen(results):
    """The sum of several results of the same unit (no value when one has none or the units differ)."""
    total = results[0]
    for result in results[1:]:
        if total['wert'] is None:
            return total
        if result['wert'] is None:
            return kein(result['grund'], total['einheit'], total['stellen'])
        total = _plus(total, result)
    return total


def arten():
    """The ways to calculate: the seven fixed ones and those an add-on brings (``ergaenzen``)."""
    aktive = _aktive(_arten)
    return (*ARTEN, *(art for kennung in sorted(aktive) for art in aktive[kennung]))


def art_von(art):
    """``{'braucht', 'run', 'felder'?}`` of a way an add-on brought (``felder``: the numbers it takes besides ``zahlen``,
    ``{name: {'type': 'number'}}``), or None."""
    aktive = _aktive(_arten)
    return next((aktive[kennung][art] for kennung in sorted(aktive) if art in aktive.get(kennung, {})), None)


def pruefen(summierbar, rechnen):
    """ValueError unless the rules about columns and the ways to calculate an add-on brings are well formed."""
    for regel in summierbar or ():
        if (
            type(regel) is not dict
            or not {'woerter', 'ganz', 'grund'} <= set(regel) <= {'woerter', 'ganz', 'grund', 'geld_ausnahme'}
            or type(regel['ganz']) is not bool
            or type(regel['grund']) is not str
            or not regel['grund'].strip()
            or not regel['woerter']
            or not all(type(wort) is str and wort == wort.casefold() and wort for wort in regel['woerter'])
        ):
            raise ValueError('summierbar')
    from myai.tables.befehle import liste

    belegt = set(liste.BEFEHLE['rechnen'].input['properties'])  # was MyAI selbst von ``rechnen`` annimmt
    for art, eine in (rechnen or {}).items():
        if (
            type(art) is not str
            or not re.fullmatch(r'[a-z]{3,20}', art)
            or art in ARTEN
            or type(eine) is not dict
            or not {'braucht', 'run'} <= set(eine) <= {'braucht', 'run', 'felder'}
            or type(eine['braucht']) is not str
            or not callable(eine['run'])
            or type(eine.get('felder', {})) is not dict
            or not all(
                re.fullmatch(r'[a-z]{3,20}', name) and name not in belegt and schema == {'type': 'number'}
                for name, schema in eine.get('felder', {}).items()
            )
        ):
            raise ValueError('rechnen')


def felder():
    """The numbers the ways of add-ons take besides ``zahlen``: ``{name: {'type': 'number'}}``."""
    aktive = _aktive(_arten)
    return {name: schema for kennung in sorted(aktive) for eine in aktive[kennung].values()
            for name, schema in eine.get('felder', {}).items()}  # fmt: skip


def ergaenzen(kennung, summierbar, rechnen):
    """Rules and ways of calculating an add-on brings, until ``entfernen``."""
    pruefen(summierbar, rechnen)
    _regeln[kennung] = tuple(summierbar or ())
    _arten[kennung] = dict(rechnen or {})


def entfernen(kennung):
    _regeln.pop(kennung, None)
    _arten.pop(kennung, None)


# ---------------------------------------------------------------- Axis


def schritte(tief, hoch, striche=4):
    """Round steps of an axis from ``tief`` to ``hoch`` (exact values of the unit itself): about ``striche`` steps of
    1, 2, 2,5 or 5 times a power of ten, as the bins of ``summary.bounds``. Always includes 0. ``[Fraction]``."""
    tief, hoch = min(Fraction(0), Fraction(tief)), max(Fraction(0), Fraction(hoch))
    if tief == hoch:
        hoch = tief + 1
    roh = (hoch - tief) / striche
    potenz = Fraction(10) ** _exponent(roh)
    schritt = next(faktor * potenz for faktor in _STEPS if faktor * potenz >= roh)
    erster = math.floor(tief / schritt) * schritt
    found = [erster]
    while found[-1] < hoch:
        found.append(found[-1] + schritt)
    return found


# ---------------------------------------------------------------- Wording


def gerundet(wert, stellen):
    """A fraction in whole units of ``10**-stellen``, halves away from zero (``numeric.ts`` ``roundedQuotient``)."""
    skaliert = Fraction(wert) * 10**stellen
    ganz, rest = divmod(abs(skaliert.numerator), skaliert.denominator)
    if rest * 2 >= skaliert.denominator:
        ganz += 1
    return -ganz if skaliert < 0 else ganz


def _gruppiert(ganz):
    text = str(ganz)
    teile = []
    while len(text) > 3:
        text, rest = text[:-3], text[-3:]
        teile.insert(0, rest)
    return '.'.join([text, *teile])


def deutsch(einheiten, stellen=0):
    """Whole units of ``10**-stellen`` in German writing (``1.234,50``)."""
    vorzeichen = '-' if einheiten < 0 else ''
    ganz, rest = divmod(abs(einheiten), 10**stellen)
    return vorzeichen + _gruppiert(ganz) + (f',{rest:0{stellen}d}' if stellen else '')


def _stellen(result, mehr):
    """Places shown: money to its cents, percent and points to one, a count whole, other numbers to their own places
    (with ``mehr`` up to two more, only as many as needed)."""
    einheit = result['einheit']
    if einheit in WAEHRUNGEN:
        return result['stellen'], result['stellen']
    if einheit in ('%', 'Pp'):
        return 1, 1
    if einheit in GEZAEHLT:
        return 0, 0
    return result['stellen'], result['stellen'] + (2 if mehr else 0)


def text(result, mehr=False):
    """The result in German: ``17,50 €``, ``1,9 %``, ``1 Prozentpunkt``, ``3 Bons``; its reason when it has no
    value. ``mehr``: a mean or quotient (up to two more places for plain numbers)."""
    if result['wert'] is None:
        return result['grund']
    wenigstens, hoechstens = _stellen(result, mehr)
    wert = Fraction(*result['wert']) / 10 ** result['stellen']
    shown = hoechstens
    einheiten = gerundet(wert, shown)
    while shown > wenigstens and einheiten % 10 == 0:
        einheiten, shown = einheiten // 10, shown - 1
    if result['einheit'] in ('%', 'Pp') and einheiten % 10 == 0:
        einheiten, shown = einheiten // 10, 0  # „50 %“, nicht „50,0 %“
    zahl_ = deutsch(einheiten, shown)
    einheit = result['einheit']
    if einheit in WAEHRUNGEN:
        return f'{zahl_} {WAEHRUNGEN[einheit]}'
    if einheit == '%':
        return f'{zahl_} %'
    if einheit == 'Pp':
        return f'{zahl_} {"Prozentpunkt" if abs(einheiten) == 10**shown else "Prozentpunkte"}'
    if einheit in GEZAEHLT:
        eins, mehrere = GEZAEHLT[einheit]
        return f'{zahl_} {eins if einheiten == 1 else mehrere}'
    return f'{zahl_} {einheit}' if einheit else zahl_  # eine Einheit aus der Spalte („Besucher“, „kg“)


def mit_text(result, mehr=False):
    """The result with its wording (``text``), as it is stored and shown."""
    return {**result, 'text': text(result, mehr)}


def veraenderung_text(result):
    """„1 Prozentpunkt mehr, das sind 50 % mehr“ · „0,50 € mehr (2,9 % mehr)“ · the reason without a value."""
    unterschied = result['differenz']
    if unterschied['wert'] is None:
        return unterschied['grund'] or result['grund']
    richtung = 'mehr' if unterschied['wert'][0] > 0 else 'weniger' if unterschied['wert'][0] < 0 else 'gleich'
    betrag = {**unterschied, 'wert': [abs(unterschied['wert'][0]), unterschied['wert'][1]]}
    if richtung == 'gleich':
        return 'Unverändert.'
    if 'punkte' in result:
        vorne = f'{text({**betrag, "einheit": "Pp"})} {richtung}'
    else:
        vorne = f'{text(betrag)} {richtung}'
    if result['wert'] is None:
        return f'{vorne}. {result["grund"]}'
    relativ = {**result, 'wert': [abs(result['wert'][0]), result['wert'][1]]}
    if 'punkte' in result:
        return f'{vorne}, das sind {text(relativ)} {richtung}'
    return f'{vorne} ({text(relativ)} {richtung})'
