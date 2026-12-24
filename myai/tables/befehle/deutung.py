"""Wie MyAI eine Tabelle versteht (14a, A2): Rollen, Lesezeile, Sätze und Fragen.

MyAI liest die Datei und hält die Lesart (``myai.tables.reading``); dieser Plan sagt, welche Rollen es kennt und woran
es sie erkennt (``plan()``), und macht aus dem, was MyAI zählt, Sätze für die Person. Eine Erweiterung kann den Plan
ergänzen (``ergaenzen``: weitere Rollen, Formate, Einheiten und Rechenarten); ohne sie gilt der Kern allein. Alle
Beträge kommen als ganze Cent und werden hier ohne Kommazahl-Umweg geschrieben.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from decimal import Decimal
import re
from threading import Lock

ROLLEN = (
    # Name, Arten, Kopfwörter, gelesen als, ohne Kopfwort die einzige passende Spalte nehmen
    ('betrag', ['money', 'number'], ['betrag', 'positionsbetrag', 'umsatz', 'brutto', 'preis', 'summe', 'amount',
                                      'price', 'revenue', 'sales', 'total', 'kosten', 'cost', 'spend',
                                      'bestellsumme'], 'money', True),
    ('datum', ['date', 'instant'], ['datum', 'date', 'tag', 'day', 'zeitpunkt', 'timestamp', 'buchungsdatum',
                                    'bestelldatum', 'erstellt am', 'created at', 'startdatum', 'beginn'], None, True),
    ('uhrzeit', ['time'], ['uhrzeit', 'zeit', 'time', 'uhr'], None, True),
    ('bon', ['text', 'number'], ['bon', 'bonnummer', 'bonnr', 'beleg', 'belegnummer', 'receipt', 'transaktion',
                                 'transaction', 'bestellnummer', 'bestellung', 'order'], 'text', False),
    ('filiale', ['text', 'number'], ['filiale', 'standort', 'branch', 'store', 'shop', 'markt'], 'text', False),
    ('kasse', ['text', 'number'], ['kasse', 'kassennummer', 'till', 'register'], 'text', False),
    ('artikel', ['text'], ['artikel', 'produkt', 'item', 'article', 'product', 'bezeichnung', 'leistung'], None,
     False),
    ('menge', ['number'], ['menge', 'anzahl', 'stück', 'stk', 'qty', 'quantity', 'count'], None, False),
    ('status', ['text'], ['status'], None, False),
    ('sterne', ['number'], ['sterne', 'stern', 'stars', 'rating', 'bewertung', 'punkte'], None, False),
    ('bewertungstext', ['text'], ['text', 'bewertungstext', 'kommentar', 'rezension', 'review', 'comment',
                                  'meinung'], None, False),
)  # fmt: skip

# Bekannte Exporte (reine Daten, kein Importer): ein Name in Alltagsworten, mindestens drei Kopfwörter (jedes der
# Anfang einer Überschrift der Kopfzeile) und ``pins``: aus welcher dieser Spalten MyAI eine Rolle nimmt, ohne zu
# fragen. SYNTHETISCH, AM ECHTEN EXPORT UNGEPRÜFT: nach den Hilfeseiten der Anbieter und nach bestem Wissen; sobald
# echte Kopfzeilen vorliegen, werden Wörter hier ersetzt. Weitere Exporte bringen Erweiterungen mit (``ergaenzen``).
SHOP = 'Shop, Bestellungen'
FORMATE = (
    {'name': 'Kasse', 'words': ['bon', 'datum', 'artikel', 'menge', 'betrag'], 'pins': {}},
    {
        'name': SHOP,
        'words': ['name', 'financial status', 'created at', 'total', 'lineitem name', 'lineitem quantity'],
        'pins': {
            'bon': 'name',
            'status': 'financial status',
            'datum': 'created at',
            'betrag': 'total',
            'artikel': 'lineitem name',
            'menge': 'lineitem quantity',
        },
    },  # fmt: skip
)

# Statuswörter von Bestellungen, die zurückgegeben oder abgebrochen sind (nur bei Beträgen über 0). „Teilweise erstattet“
# zählt ganz mit; wie viel erstattet ist, steht nicht in der Zeile, und die Lesezeile sagt es.
ERSTATTET = ['refunded', 'voided', 'cancelled', 'canceled', 'erstattet', 'storniert', 'storno', 'rückerstattet',
             'rückerstattung', 'abgebrochen', 'wc-refunded', 'wc-cancelled']  # fmt: skip
TEILWEISE = ['partially refunded', 'partially_refunded', 'teilweise erstattet', 'wc-partially-refunded']

_KERN = {
    'roles': [
        {
            'name': name,
            'kinds': kinds,
            'words': words,
            'as': als,
            'fallback': fallback,
        }
        for name, kinds, words, als, fallback in ROLLEN
    ],
    'measure': 'betrag',
    'required': ['bon', 'datum'],
    'key': {'start': 'bon', 'extend': ['filiale', 'kasse', 'datum'], 'same': 'uhrzeit'},
    # Summenwörter: eine Zelle nur aus ihnen (und Füllwörtern, Zahlen, Datum) ist ein Beleg für eine Summe.
    'checks': [
        'summe',
        'summen',
        'gesamt',
        'insgesamt',
        'insg',
        'ges',
        'total',
        'totals',
        'zwischensumme',
        'tagessumme',
        'endsumme',
        'endbetrag',
        'gesamtbetrag',
        'gesamtsumme',
        'gesamtpreis',
        'gesamtergebnis',
        'gesamteinnahmen',
        'gesamtumsatz',
        'rechnungsbetrag',
        'saldo',
        'zusammen',
        'ergebnis',
        'σ',
        'zu zahlen',
        'tagesabschluss',
        'tageseinnahmen',
        'umsatz',
        'netto',
        'brutto',
        'zwischenstand',
        'sum',
        'subtotal',
        'grand total',
        'amount due',
    ],
    # Füllwörter neben Summenwörtern („Summe brutto“, „Gesamt EUR“, „Tagessumme Montag“).
    'fill': [
        'eur',
        'euro',
        'chf',
        'usd',
        'inkl',
        'exkl',
        'mwst',
        'ust',
        'tag',
        'tage',
        'woche',
        'monat',
        'jahr',
        'alle',
        'aller',
        'der',
        'des',
        'die',
        'am',
        'vom',
        'für',
        'pro',
        'je',
        'bar',
        'karte',
        'montag',
        'dienstag',
        'mittwoch',
        'donnerstag',
        'freitag',
        'samstag',
        'sonntag',
        'januar',
        'februar',
        'märz',
        'april',
        'mai',
        'juni',
        'juli',
        'august',
        'september',
        'oktober',
        'november',
        'dezember',
        'day',
        'month',
        'week',
        'year',
        'of',
        'all',
        'konto',
        'ergebnisse',
    ],
    # Schwache Summenwörter: auch Namen (Netto als Markt) oder Arten einer Buchung. Eine Zelle nur aus ihnen ist still
    # eine Kontrollzeile nur, wenn ihr Betrag die Summe von mindestens zwei Buchungen davor ist; sonst fragt MyAI.
    'weak': ['netto', 'brutto', 'umsatz', 'total', 'ergebnis', 'zusammen', 'saldo'],
    # Übliche Spaltennamen: ist in der ersten Zeile einer Datei nur aus Text jede Zelle ganz einer davon (oder ein
    # Kopfwort einer Rolle), ist sie die Überschrift.
    'headings': [
        'name',
        'kundenname',
        'vorname',
        'nachname',
        'email',
        'e mail',
        'telefon',
        'adresse',
        'ort',
        'stadt',
        'firma',
        'status',
        'nummer',
        'nr',
        'id',
        'betreff',
        'nachricht',
        'bemerkung',
        'kunde',
        'kundin',
        'datum',
        'text',
        'kommentar',
        'bewertung',
        'sterne',
        'rezension',
        'titel',
        'artikel',
        'autor',
        'nutzer',
        'quelle',
        'überschrift',
        'beschreibung',
        'notiz',
        'kategorie',
        'author',
        'customer',
        'date',
        'title',
        'rating',
        'review',
        'comment',
        'description',
        'category',
        'user',
        'source',
    ],
    'units': [
        {'unit': 'bewertung', 'roles': ['sterne'], 'repeat': False},
        {'unit': 'position', 'roles': ['betrag', 'bon'], 'repeat': True},
        {'unit': 'bon', 'roles': ['betrag', 'bon'], 'repeat': False},
        {'unit': 'buchung', 'roles': ['betrag'], 'repeat': False},
    ],
    'formats': [{key: f[key] for key in ('name', 'words', 'pins', 'terms', 'spalten') if key in f} for f in FORMATE],
    'voids': {'role': 'status', 'words': ERSTATTET, 'partial': TEILWEISE},
}

# ---------------------------------------------------------------- Was Erweiterungen zum Plan beitragen

ZUSATZ_FELDER = frozenset({
    'roles', 'words', 'counts', 'fill', 'headings', 'units', 'formats', 'names', 'einheit_saetze', 'einheit_woerter',
    'einheiten', 'relativ', 'summierbar', 'rechnen',
})  # fmt: skip
# Wo der Beitrag einer Erweiterung gilt: ``'ueberall'`` (in jedem Projekt) oder ``'im-paket'`` (nur in Projekten ihres
# Bereichs). Die Wahl steht nur hier; ``aktive_kennungen`` ist die einzige Stelle, die sie liest.
BEITRAG_GILT = 'im-paket'
_bereich = ContextVar('tabellen_bereich', default=None)
_sperre = Lock()
_ergaenzungen = {}  # Kennung der Erweiterung -> ihr Beitrag (``ergaenzen``)
_gemerkt = {}  # aktive Kennungen -> die zusammengesetzte Fassung, solange sich nichts ändert


@contextmanager
def in_bereich(kennung):
    """Lässt beim Lesen und Rechnen in diesem Aufruf nur den Beitrag des Bereichs ``kennung`` gelten (die Kennung der
    Erweiterung eines Projekts, oder ``None`` für normale Projekte)."""
    token = _bereich.set(kennung)
    try:
        yield
    finally:
        _bereich.reset(token)


def aktive_kennungen(eintraege):
    """Die Einträge aus ``eintraege`` (Kennung -> Wert), die hier und jetzt gelten (``BEITRAG_GILT``)."""
    if BEITRAG_GILT != 'im-paket':
        return eintraege
    bereich = _bereich.get()
    return {bereich: eintraege[bereich]} if bereich in eintraege else {}


def beitraege():
    """Die Beiträge, die beim Lesen gelten (Kennung der Erweiterung -> Beitrag)."""
    return aktive_kennungen(_ergaenzungen)


def _zusammen(beitraege):
    """Der Plan des Kerns mit den Beiträgen der Erweiterungen, in der Reihenfolge der Kennungen."""
    plan = deepcopy(_KERN)
    namen = dict(_ROLLEN_NAMEN_KERN)
    saetze = dict(_EINHEIT_SATZ_KERN)
    woerter, einheiten, relativ = {}, [], {}
    for _kennung, zusatz in sorted(beitraege.items()):
        plan['roles'] += deepcopy(zusatz.get('roles', []))
        for rolle, mehr in zusatz.get('words', {}).items():
            next(eine for eine in plan['roles'] if eine['name'] == rolle)['words'] += list(mehr)
        for rolle, mehr in zusatz.get('counts', {}).items():
            eine = next(eine for eine in plan['roles'] if eine['name'] == rolle)
            eine['counts'] = [*eine.get('counts', []), *mehr]
        plan['fill'] += list(zusatz.get('fill', []))
        plan['headings'] += list(zusatz.get('headings', []))
        plan['units'] = [*plan['units'][:-1], *deepcopy(zusatz.get('units', [])), *plan['units'][-1:]]
        plan['formats'] += deepcopy(zusatz.get('formats', []))
        namen.update(zusatz.get('names', {}))
        saetze.update(zusatz.get('einheit_saetze', {}))
        woerter.update({art: tuple(wort) for art, wort in zusatz.get('einheit_woerter', {}).items()})
        einheiten += [(tuple(eine['woerter']), eine['einheit']) for eine in zusatz.get('einheiten', [])]
        relativ.update({eine['format']: eine for eine in zusatz.get('relativ', [])})
    return {'plan': plan, 'namen': namen, 'saetze': saetze, 'woerter': woerter, 'einheiten': einheiten,
            'relativ': relativ}  # fmt: skip


def _fassung():
    with _sperre:
        aktive = beitraege()
        key = tuple(sorted(aktive))
        if key not in _gemerkt:
            _gemerkt[key] = _zusammen(aktive)
        return _gemerkt[key]


def pruefen(zusatz):
    """ValueError, wenn ``zusatz`` (der Beitrag einer Erweiterung zum Plan) nicht passt: unbekannte Felder, ein Plan,
    den MyAI nicht lesen kann (``myai.tables.reading.checked_plan``), oder eine Rechenart ohne Aufruf."""
    from myai.tables import reading

    if type(zusatz) is not dict or not set(zusatz) <= ZUSATZ_FELDER:
        raise ValueError('reading')
    try:
        reading.checked_plan(_zusammen({'probe': zusatz})['plan'])
    except (reading.ReadingError, KeyError, StopIteration, TypeError):
        raise ValueError('reading') from None
    from myai.tables import rechnen

    rechnen.pruefen(zusatz.get('summierbar'), zusatz.get('rechnen'))
    return zusatz


def ergaenzen(kennung, zusatz):
    """Eine Erweiterung gibt MyAI ihr Wissen zu Tabellen mit: weitere Rollen (``roles``, ``words`` und ``counts`` für
    schon bekannte), Füllwörter, übliche Spaltennamen (``headings``), Einheiten (``units``), bekannte Exporte (``formats``), Namen und Sätze dazu, Überschriften
    von Zahlen mit eigener Einheit (``einheiten``), Formate mit relativen Werten (``relativ``) und Regeln und Arten zum
    Rechnen (``summierbar``, ``rechnen``). Gilt, bis ``entfernen`` sie wieder nimmt."""
    from myai.tables import rechnen

    pruefen(zusatz)
    with _sperre:
        _ergaenzungen[kennung] = zusatz
        _gemerkt.clear()
    rechnen.ergaenzen(kennung, zusatz.get('summierbar'), zusatz.get('rechnen'))


def entfernen(kennung):
    from myai.tables import rechnen

    with _sperre:
        _ergaenzungen.pop(kennung, None)
        _gemerkt.clear()
    rechnen.entfernen(kennung)


def plan():
    """Der Plan der Rollen, den MyAI beim Lesen einer Tabelle nimmt: der Kern und, was Erweiterungen ergänzen."""
    return _fassung()['plan']


def rollen_namen():
    return _fassung()['namen']


def einheit_saetze():
    return _fassung()['saetze']


def einheit_aus(name):
    """Die Einheit einer Spalte mit Gezähltem aus ihrer Überschrift („Besucher“, „Klicks gesamt“ → Klicks), sonst ''
    (die Zahl allein): zuerst die Überschriften, die eine Erweiterung mit eigener Einheit nennt, dann die gezählten Wörter
    der Betragsspalte (``counts``)."""
    gesamt = _fassung()
    folded = name.casefold()
    for woerter, einheit in gesamt['einheiten']:
        if any(wort in folded for wort in woerter):
            return einheit
    gezaehlt = next((rolle.get('counts', []) for rolle in gesamt['plan']['roles'] if rolle['name'] == 'betrag'), [])
    for wort in re.findall(r'[a-zäöüß]+', folded):
        for eins in gezaehlt:
            if wort.startswith(eins) or wort.endswith(eins):
                return eins.capitalize()
    return ''


def relativ(format_name):
    """``{'format', 'hinweis', 'unlesbar'}`` eines Formats, dessen Werte relativ sind (Anteile an einem Höchstwert: nie
    zusammenzählen, auch kein Mittelwert; ``unlesbar``: wie die Zeilen heißen, die nicht als Zahl zu lesen sind), sonst
    None."""
    return _fassung()['relativ'].get(format_name)


_ROLLEN_NAMEN_KERN = {
    'betrag': 'Betrag',
    'datum': 'Datum',
    'uhrzeit': 'Uhrzeit',
    'bon': 'Bonnummer',
    'filiale': 'Filiale',
    'kasse': 'Kasse',
    'artikel': 'Artikel',
    'menge': 'Menge',
    'status': 'Status',
    'sterne': 'Sterne',
    'bewertungstext': 'Bewertungstext',
}
KERN_ROLLEN = tuple(_ROLLEN_NAMEN_KERN)


def rollenname(body, rolle):
    """Wie die Rolle in der Oberfläche heißt: im Shop ist der „Bon“ eine Bestellung."""
    if rolle == 'bon' and body.get('format') == SHOP:
        return 'Bestellung'
    return rollen_namen().get(rolle, rolle)


WAEHRUNG = {'EUR': '€', 'USD': '$', 'GBP': '£', 'CHF': 'CHF'}
WAEHRUNG_NAME = {'EUR': 'Euro', 'USD': 'US-Dollar', 'GBP': 'Britisches Pfund', 'CHF': 'Schweizer Franken'}
_EINHEIT_SATZ_KERN = {
    'position': 'Jede Zeile ist eine Position auf einem Bon.',
    'bon': 'Jede Zeile ist ein Bon.',
    'buchung': 'Jede Zeile ist eine Buchung.',
    'bewertung': 'Jede Zeile ist eine Bewertung.',
    'zeile': 'Jede Zeile ist ein Eintrag.',
}
WOCHENTAG = ('Montag', 'Dienstag', 'Mittwoch', 'Donnerstag', 'Freitag', 'Samstag', 'Sonntag')
ZONEN = (
    ('Europe/Berlin', 'Deutschland'),
    ('Europe/Vienna', 'Österreich'),
    ('Europe/Zurich', 'Schweiz'),
    ('Europe/London', 'Großbritannien'),
    ('America/New_York', 'New York'),
    ('UTC', 'Weltzeit'),
)


def _gruppiert(ganz):
    text = str(ganz)
    teile = []
    while len(text) > 3:
        text, rest = text[:-3], text[-3:]
        teile.insert(0, rest)
    return '.'.join([text, *teile])


def zahl(einheiten, stellen=0):
    """Ganze Einheiten von ``10**-stellen`` deutsch geschrieben (``1.234,50``), ohne Kommazahl-Umweg."""
    vorzeichen = '-' if einheiten < 0 else ''
    ganz, rest = divmod(abs(einheiten), 10**stellen)
    return vorzeichen + _gruppiert(ganz) + (f',{rest:0{stellen}d}' if stellen else '')


def geld(cent, waehrung='EUR'):
    """``22,50\u00a0€``: zwischen Betrag und Zeichen ein geschütztes Leerzeichen, damit nichts umbricht."""
    zeichen = WAEHRUNG.get(waehrung or '', '')
    return f'{zahl(cent, 2)}\u00a0{zeichen}' if zeichen else zahl(cent, 2)


def dezimal(text, schreibweise):
    """Ein genauer Dezimaltext (``15734.5``) in deutscher (``15.734,5``) oder englischer (``15,734.5``) Schreibweise."""
    wert = Decimal(text)
    vorzeichen = '-' if wert < 0 else ''
    ganz, _, rest = format(abs(wert), 'f').partition('.')
    ganz = _gruppiert(int(ganz or '0'))
    if schreibweise == 'en':
        return vorzeichen + ganz.replace('.', ',') + ('.' + rest if rest else '')
    return vorzeichen + ganz + (',' + rest if rest else '')


def _tag(iso, mit_jahr=False):
    jahr, monat, tag = iso[:10].split('-')
    return f'{int(tag)}.{int(monat)}.{jahr if mit_jahr else ""}'


def _anzahl(n, eins, mehr):
    return f'{zahl(n)} {eins if n == 1 else mehr}'


def _spalte(lesart, rolle):
    col = lesart['body']['roles'].get(rolle)
    return None if col is None else next(rule for rule in lesart['body']['columns'] if rule['col'] == col)


def _ueberschrift(lesart, col):
    namen = lesart['names']
    return namen[col - 1] if 0 < col <= len(namen) else f'Spalte {col}'


def _einheit_wort(lesart, n):
    body = lesart['body']
    if body['unit'] == 'bewertung':
        return _anzahl(n, 'Bewertung', 'Bewertungen')
    if body['unit'] in _fassung()['woerter']:
        return _anzahl(n, *_fassung()['woerter'][body['unit']])
    if body['measure']:
        return _anzahl(n, 'Buchung', 'Buchungen')
    return _anzahl(n, 'Zeile', 'Zeilen')


def betrag_text(lesart, wert):
    """Ein Wert der Betragsspalte (ganze Einheiten): Geld mit Zeichen, bei Gezähltem (Klicks, Aufrufe) eine Zahl."""
    regel = _spalte(lesart, 'betrag')
    if regel is not None and regel['kind'] == 'number':
        return zahl(wert, regel['scale'])
    return geld(wert, regel.get('currency') if regel else None)


def _kontrolle(pruefung, lesart):
    if pruefung['status'] == 'ok':
        return f'Kontrollzeile stimmt ({betrag_text(lesart, pruefung["soll"])})'
    if pruefung['status'] == 'off':
        return (f'Kontrollzeile weicht ab ({betrag_text(lesart, pruefung["soll"])} statt '
                f'{betrag_text(lesart, pruefung["ist"])})')  # fmt: skip
    return 'Kontrollzeile nicht prüfbar'


def _erstattet(lesart):
    """``(Zeilen, Summe)`` der erstatteten oder stornierten Bestellungen laut Status, oder None."""
    gefunden = lesart['facts'].get('voids')
    return (gefunden['rows'], gefunden['sum']) if gefunden and gefunden['rows'] else None


def lesezeile(lesart):
    """Das Ergebnis in einer Zeile, ohne Zelltext: ``5 Buchungen · Kontrollzeile stimmt (22,50 €) · 1 Zeile ohne
    Betrag``."""
    fakten, body = lesart['facts'], lesart['body']
    arten = fakten['kinds']
    teile = [f'Gelesen als: {body["format"]}'] if body['format'] else []
    teile.append(_einheit_wort(lesart, arten['data']))
    pruefungen = fakten['checks']
    if len(pruefungen) == 1:
        teile.append(_kontrolle(pruefungen[0], lesart))
    elif pruefungen:
        gut = sum(p['status'] == 'ok' for p in pruefungen)
        teile.append(f'{gut} von {len(pruefungen)} Kontrollzeilen stimmen')
    if arten['note'] and body['measure']:
        teile.append(_anzahl(arten['note'], 'Zeile ohne Betrag', 'Zeilen ohne Betrag'))
    elif arten['note']:
        teile.append(_anzahl(arten['note'], 'Hinweiszeile', 'Hinweiszeilen'))
    erstattet = _erstattet(lesart)
    antwort = (body['voids'] or {}).get('answer')
    if erstattet and antwort == 'skip':
        teile.append(f'{zahl(erstattet[0])} erstattet oder storniert, abgezogen')
    elif erstattet and antwort == 'data':
        teile.append(f'{zahl(erstattet[0])} erstattet oder storniert, mitgezählt')
    teilweise = (fakten.get('voids') or {}).get('partial') or 0
    if teilweise:
        teile.append(f'{zahl(teilweise)} teilweise erstattet, ganz mitgezählt (die Datei sagt nicht, wie viel)')
    ausgelassen = arten['skip'] - (erstattet[0] if erstattet and antwort == 'skip' else 0)
    if arten['open']:
        teile.append(f'{zahl(arten["open"])} ungeklärt')
    if ausgelassen > 0:
        teile.append(f'{zahl(ausgelassen)} ausgelassen')
    sterne = _spalte(lesart, 'sterne')
    if sterne and not body['measure']:
        werte = next((c for c in fakten['columns'] if c['col'] == sterne['col']), {})
        if werte.get('low') is not None:
            teile.append(f'{zahl(werte["low"], sterne["scale"])} bis {zahl(werte["high"], sterne["scale"])} Sterne')
    if not body['roles'] or (len(teile) == 1 and not body['measure'] and not sterne and not body['format']):
        breite = len(lesart['names'])
        return f'{_anzahl(arten["data"], "Zeile", "Zeilen")} · {_anzahl(breite, "Spalte", "Spalten")}'
    return ' · '.join(teile)


def _rollen_satz(lesart):
    teile = []
    for rolle in rollen_namen():
        wort = 'Bon' if rolle == 'bon' and lesart['body'].get('format') != SHOP else rollenname(lesart['body'], rolle)
        regel = _spalte(lesart, rolle)
        if regel is None:
            continue
        name = _ueberschrift(lesart, regel['col'])
        if regel['kind'] == 'money' and regel.get('currency'):
            name += f' ({WAEHRUNG_NAME.get(regel["currency"], regel["currency"])})'
        teile.append(wort if name.casefold() == wort.casefold() else f'{wort}: {name}')  # nicht „Datum: Datum“
    return ' · '.join(teile)


def saetze(lesart):
    """„So habe ich die Datei verstanden“: je Satz ``{'text', 'art', 'zeilen'?}`` (``art`` sagt, was „Ändern“
    öffnet; ``zeilen`` die Zeilenart, die „Zeilen zeigen“ zeigt)."""
    body, fakten = lesart['body'], lesart['facts']
    arten = fakten['kinds']
    liste = [{'text': einheit_saetze().get(body['unit'], einheit_saetze()['zeile']), 'art': 'rolle'}]
    if body['header'] is None:
        liste.append({'text': 'Die Datei hat keine Überschriften.', 'art': 'kopf'})
    else:
        satz = f'Überschriften stehen in Zeile {body["header"]}.'
        if arten['above']:
            satz += f' Darüber {_anzahl(arten["above"], "Titelzeile", "Titelzeilen")}.'
        liste.append({'text': satz, 'art': 'kopf'})
    rollen = _rollen_satz(lesart)
    if rollen:
        liste.append({'text': rollen, 'art': 'rolle'})
    liste.append({'text': f'{_einheit_wort(lesart, arten["data"])} verwendet', 'art': 'zeile', 'zeilen': 'data'})
    for pruefung in fakten['checks']:
        stand = {'ok': 'stimmt', 'off': f'weicht ab, Buchungen ergeben {betrag_text(lesart, pruefung["ist"])}',
                 'unknown': 'nicht prüfbar, weil eine Zeile ungeklärt ist' if pruefung['ist'] is not None
                 else 'nicht prüfbar, weil davor keine Buchungen stehen'}[pruefung['status']]  # fmt: skip
        liste.append({
            'text': f'Kontrollzeile {pruefung["line"]}: {pruefung["label"]} {betrag_text(lesart, pruefung["soll"] or 0)} – '
                    f'{stand}',
            'art': 'zeile', 'zeilen': 'check',
        })  # fmt: skip
    if arten['note']:
        abdeckung = fakten.get('coverage') or {}
        luecken = abdeckung.get('gaps') or []
        if luecken and len(luecken) == arten['note']:
            for luecke in luecken[:3]:
                tag = luecke['day']
                wochentag = WOCHENTAG[_wochentag(tag)]
                text = f' „{luecke["text"]}“' if luecke['text'] else ''
                liste.append({
                    'text': f'1 Zeile ohne Betrag: {wochentag}, {_tag(tag)}{text}' if body['measure']
                    else f'1 Hinweiszeile: {wochentag}, {_tag(tag)}{text}',
                    'art': 'zeile', 'zeilen': 'note',
                })  # fmt: skip
        else:
            liste.append({'text': _anzahl(arten['note'], 'Zeile ohne Betrag', 'Zeilen ohne Betrag')
                          if body['measure'] else _anzahl(arten['note'], 'Hinweiszeile', 'Hinweiszeilen'),
                          'art': 'zeile', 'zeilen': 'note'})  # fmt: skip
    if arten['open']:
        liste.append({'text': f'{_anzahl(arten["open"], "Zeile", "Zeilen")} ungeklärt', 'art': 'zeile',
                      'zeilen': 'open'})  # fmt: skip
    if arten['skip']:
        liste.append({'text': f'{_anzahl(arten["skip"], "Zeile", "Zeilen")} ausgelassen', 'art': 'zeile',
                      'zeilen': 'skip'})  # fmt: skip
    return liste


def _wochentag(iso):
    from datetime import date

    return date.fromisoformat(iso[:10]).weekday()


def details(lesart):
    """Was unter „Details“ steht: Dezimalzeichen, Währung, Datumsform, Zeitzone, Bon-Schlüssel, Spalten, Fassung."""
    body, fakten = lesart['body'], lesart['facts']
    zeilen = []
    for regel in body['columns']:
        name = _ueberschrift(lesart, regel['col'])
        spalte = _spaltenbuchstabe(regel['col'])
        if regel['kind'] in ('number', 'money'):
            schreibweise = {'de': 'Komma als Dezimalzeichen (1.234,50)', 'en': 'Punkt als Dezimalzeichen (1,234.50)',
                            None: 'noch nicht eindeutig'}[regel['notation']]  # fmt: skip
            satz = f'{name} (Spalte {spalte}): {schreibweise}'
            if regel['kind'] == 'money':
                satz += f', {WAEHRUNG_NAME.get(regel["currency"], "Währung offen")}'
            werte = next((c for c in fakten['columns'] if c['col'] == regel['col']), {})
            if werte.get('doubt') and regel['notation']:
                beispiel = werte.get('doubt_example') or '1.234'
                lesung = 'als Tausender' if regel['notation'] == 'de' else 'mit Dezimalpunkt'
                satz += f'; {_anzahl(werte["doubt"], "Wert", "Werte")} wie {beispiel} {lesung} gelesen'
            zeilen.append(satz)
        elif regel['kind'] == 'date':
            form = {'dmy': 'Tag/Monat/Jahr', 'mdy': 'Monat/Tag/Jahr', None: 'TT.MM.JJJJ oder JJJJ-MM-TT'}[
                regel['order']
            ]
            zeilen.append(f'{name} (Spalte {spalte}): Datum als {form}, Ortszeit der Datei')
        elif regel['kind'] == 'instant':
            zone = dict(ZONEN).get(body['zone'], body['zone']) if body['zone'] else 'noch nicht gewählt'
            zeilen.append(f'{name} (Spalte {spalte}): Zeitpunkte mit Zeitzone; gerechnet in: {zone}')
        elif regel['kind'] == 'time':
            zeilen.append(f'{name} (Spalte {spalte}): Uhrzeit, Ortszeit der Datei')
        else:
            zeilen.append(f'{name} (Spalte {spalte}): Text')
    if body['key']:
        namen = [rollenname(body, rolle) for rolle in body['key']]
        if len(namen) == 1:
            zeilen.append(f'{namen[0]} eindeutig in der ganzen Datei')
        else:
            zeilen.append(f'{namen[-1]} eindeutig je {" und ".join(namen[:-1])}')
        if fakten['keys'] is not None:
            zeilen.append(_anzahl(fakten['keys'], 'Bestellung', 'Bestellungen') if body.get('format') == SHOP
                          else _anzahl(fakten['keys'], 'Bon', 'Bons'))  # fmt: skip
    elif 'bon' in body['roles']:
        zeilen.append('Bons lassen sich nicht sicher zählen: Derselbe Bon kommt zu verschiedenen Uhrzeiten vor.')
    abdeckung = fakten.get('coverage')
    if abdeckung and abdeckung.get('from'):
        zeilen.append(
            f'Zeitraum {_tag(abdeckung["from"], True)} bis {_tag(abdeckung["to"], True)}, '
            f'{_anzahl(abdeckung["days"], "Tag", "Tage")} mit Buchungen'
            + (f', {_anzahl(len(abdeckung["gaps"]), "Lücke", "Lücken")} laut Datei' if abdeckung['gaps'] else '')
        )
    if lesart['proposal']:
        zeilen.append('Fassung: Vorschlag von MyAI')
    else:
        zeilen.append(f'Fassung {lesart["number"]} von {lesart["count"]}')
    return zeilen


def _spaltenbuchstabe(col):
    text = ''
    while col:
        col, rest = divmod(col - 1, 26)
        text = chr(65 + rest) + text
    return text


def fragen(lesart):
    """Die Fragen, ohne deren Antwort MyAI die Datei nicht sicher lesen kann, eine nach der anderen. Jede Antwort
    ist eine typisierte Änderung (``aenderung``) oder zeigt Zeilen (``zeigen``)."""
    body, fakten = lesart['body'], lesart['facts']
    liste = []
    if len(lesart['tie']) == 1:
        zeile = lesart['tie'][0]
        liste.append({
            'id': 'kopf',
            'text': f'Ist Zeile {zeile} eine Überschrift?',
            'antworten': [{'text': 'Ja', 'aenderung': {'art': 'kopf', 'zeile': zeile}},
                          {'text': 'Nein', 'aenderung': {'art': 'kopf', 'zeile': 0}}],
        })  # fmt: skip
    elif lesart['tie']:
        liste.append({
            'id': 'kopf',
            'text': 'In welcher Zeile stehen die Überschriften?',
            'antworten': [{'text': f'Zeile {zeile}', 'aenderung': {'art': 'kopf', 'zeile': zeile}}
                          for zeile in lesart['tie'][:5]] + [{'text': 'Es gibt keine',
                                                               'aenderung': {'art': 'kopf', 'zeile': 0}}],
        })  # fmt: skip
    if len(lesart['measure']) > 1:
        liste.append({
            'id': 'betrag',
            'text': 'Welche Spalte ist der Betrag einer Buchung?',
            'antworten': [{'text': _ueberschrift(lesart, col), 'aenderung': {'art': 'rolle', 'spalte': col,
                                                                              'rolle': 'betrag'}}
                          for col in lesart['measure'][:4]] + [
                {'text': 'Keine', 'aenderung': {'art': 'rolle', 'spalte': body['roles']['betrag'], 'rolle': ''}}],
        })  # fmt: skip
    for werte in fakten['columns']:
        regel = next(rule for rule in body['columns'] if rule['col'] == werte['col'])
        name = _ueberschrift(lesart, regel['col'])
        if werte.get('sums'):
            beispiel = werte.get('example') or '1.234'
            ganz = beispiel.replace('.', '').replace(',', '')
            liste.append({
                'id': f'schreibweise-{regel["col"]}',
                'text': f'Wie ist {beispiel} in der Spalte „{name}“ gemeint?',
                'antworten': [
                    {'text': f'{beispiel} = {ganz}', 'unter': f'Summe der Spalte {dezimal(werte["sums"]["de"], "de")}',
                     'aenderung': {'art': 'schreibweise', 'spalte': regel['col'], 'wert': 'de'}},
                    {'text': f'{beispiel} = {beispiel.replace(".", ",")}',
                     'unter': f'Summe der Spalte {dezimal(werte["sums"]["en"], "de")}',
                     'aenderung': {'art': 'schreibweise', 'spalte': regel['col'], 'wert': 'en'}},
                ],
                'spaeter': True,
            })  # fmt: skip
        if werte.get('order'):
            beispiel = werte.get('example') or ''
            erste, zweite = (int(teil) for teil in beispiel.split('/')[:2]) if beispiel.count('/') >= 2 else (3, 4)
            monate = ('Januar', 'Februar', 'März', 'April', 'Mai', 'Juni', 'Juli', 'August', 'September', 'Oktober',
                      'November', 'Dezember')  # fmt: skip
            liste.append({
                'id': f'reihenfolge-{regel["col"]}',
                'text': f'{beispiel} – welcher Tag ist das?',
                'antworten': [
                    {'text': f'{erste}. {monate[zweite - 1]}',
                     'aenderung': {'art': 'reihenfolge', 'spalte': regel['col'], 'wert': 'dmy'}},
                    {'text': f'{zweite}. {monate[erste - 1]}',
                     'aenderung': {'art': 'reihenfolge', 'spalte': regel['col'], 'wert': 'mdy'}},
                ],
            })  # fmt: skip
        if regel['kind'] == 'money' and regel.get('currency') is None and regel['col'] == body['roles'].get('betrag'):
            liste.append({
                'id': f'waehrung-{regel["col"]}',
                'text': 'In welcher Währung sind die Beträge?',
                'antworten': [{'text': 'Euro', 'aenderung': {'art': 'waehrung', 'spalte': regel['col'],
                                                             'wert': 'EUR'}}],
                'andere': [{'text': WAEHRUNG_NAME[code], 'aenderung': {'art': 'waehrung', 'spalte': regel['col'],
                                                                       'wert': code}}
                           for code in ('USD', 'GBP', 'CHF')],
            })  # fmt: skip
    betrag = _spalte(lesart, 'betrag')
    for zeile in fakten['rows_open']:
        if zeile['why'] == 'cents':
            text = zeile['text']
            liste.append({
                'id': f'cent-{zeile["line"]}',
                'text': f'Zeile {zeile["line"]}: „{text}“ ist kein Betrag in ganzen Cent.',
                'antworten': [
                    {'text': _tausender(text), 'aenderung': {'art': 'zelle', 'zeile': zeile['line'],
                                                             'spalte': betrag['col'], 'wert': 'en'}},
                    {'text': 'Zeile auslassen', 'aenderung': {'art': 'zeile', 'zeile': zeile['line'], 'wert': 'skip'}},
                ],
            })  # fmt: skip
        elif (zeile['why'] or '').startswith('required:'):
            rolle = zeile['why'].split(':', 1)[1]
            wert = f' ({zeile["text"]})' if zeile['text'] else ''
            if zeile['value'] is not None:
                wert = f' ({betrag_text(lesart, zeile["value"])})'
            fehlt = {'bon': 'keinen Bon', 'datum': 'kein Datum'}.get(rolle, f'kein {rollen_namen().get(rolle, rolle)}')
            liste.append({
                'id': f'zeile-{zeile["line"]}',
                'text': f'Zeile {zeile["line"]} hat einen Betrag{wert}, aber {fehlt}. Was ist das?',
                'antworten': [
                    {'text': 'Eine Summe', 'aenderung': {'art': 'zeile', 'zeile': zeile['line'], 'wert': 'check'}},
                    {'text': 'Eine Buchung', 'aenderung': {'art': 'zeile', 'zeile': zeile['line'], 'wert': 'data'}},
                    {'text': 'Auslassen', 'aenderung': {'art': 'zeile', 'zeile': zeile['line'], 'wert': 'skip'}},
                ],
            })  # fmt: skip
    gefragt = fakten['asked']
    if gefragt['count'] == 1:
        erste = gefragt['first']
        zeile = erste['line']
        if erste['why'] == 'off' and erste['ist'] is not None:
            text = (f'Zeile {zeile}: Die Summe in der Datei ({betrag_text(lesart, erste["value"])}) passt nicht zu den '
                    f'Buchungen ({betrag_text(lesart, erste["ist"])}).')  # fmt: skip
        else:
            text = f'Zeile {zeile} sieht wie eine Summe aus. Was ist sie?'
        liste.append({
            'id': 'summen',
            'text': text,
            'antworten': [
                {'text': 'Ist eine Summe', 'aenderung': {'art': 'zeile', 'zeile': zeile, 'wert': 'check'}},
                {'text': 'Ist eine Buchung', 'aenderung': {'art': 'zeile', 'zeile': zeile, 'wert': 'data'}},
                {'text': 'Zeilen zeigen', 'zeigen': ['data', 'open']},
            ],
        })  # fmt: skip
    elif gefragt['count']:
        # Eine Antwort für genau diese Zeilen (``kennung``); kommen andere hinzu, fragt MyAI neu.
        kennung = gefragt['rows']
        liste.append({
            'id': 'summen',
            'text': f'{zahl(gefragt["count"])} Zeilen sehen wie Summen aus. Was sind sie?',
            'antworten': [
                {'text': 'Alle Summen', 'aenderung': {'art': 'summen', 'wert': 'check', 'kennung': kennung}},
                {'text': 'Alle Buchungen', 'aenderung': {'art': 'summen', 'wert': 'data', 'kennung': kennung}},
                {'text': 'Einzeln', 'einzeln': True},
            ],
        })  # fmt: skip
    erstattet = _erstattet(lesart)
    if erstattet and body['voids']['answer'] is None:
        wort = 'Bestellung ist' if erstattet[0] == 1 else 'Bestellungen sind'
        liste.append({
            'id': 'erstattung',
            'text': f'{zahl(erstattet[0])} {wort} erstattet oder storniert ({betrag_text(lesart, erstattet[1])}). '
                    'Erstattungen abziehen?',
            'antworten': [
                {'text': 'Ja, abziehen', 'aenderung': {'art': 'erstattung', 'wert': 'skip'}},
                {'text': 'Nein, mitzählen', 'aenderung': {'art': 'erstattung', 'wert': 'data'}},
            ],
        })  # fmt: skip
    if fakten['zone_needed']:
        liste.append({
            'id': 'zone',
            'text': 'Die Uhrzeiten stehen in Weltzeit. In welcher Ortszeit soll MyAI rechnen?',
            'antworten': [
                {'text': 'Deutschland', 'aenderung': {'art': 'zone', 'wert': 'Europe/Berlin'}},
                {'text': 'Weltzeit', 'aenderung': {'art': 'zone', 'wert': 'UTC'}},
            ],
            'andere': [{'text': name, 'aenderung': {'art': 'zone', 'wert': zone}} for zone, name in ZONEN
                       if zone not in ('Europe/Berlin', 'UTC')],
        })  # fmt: skip
    return liste


def summenzeile(lesart, zeile):
    """Eine Zeile, nach der MyAI wegen einer Summe fragt, in einer Zeile: ``Zeile 7 · Tagessumme · 9,00 €`` (der Text
    mit einem Summenwort, sonst der erste Text der Zeile)."""
    body = lesart['body']
    regeln = {regel['col']: regel for regel in body['columns']}
    betrag = body['roles'].get('betrag')
    texte = [
        zelle.strip() for col, zelle in enumerate(zeile['cells'], 1)
        if zelle.strip() and col != betrag and (regeln.get(col, {'kind': 'text'})['kind'] == 'text'
                                                or (zeile['values'].get(col) or (None,) * 5)[:2] == (None, None))
    ]  # fmt: skip
    woerter = plan()['checks']
    name = next((text for text in texte if any(teil == wort or (len(wort) >= 5 and teil.endswith(wort))
                                               for teil in _woerter(text) for wort in woerter)),
                texte[0] if texte else '')  # fmt: skip
    wert = (zeile['values'].get(betrag) or (None,))[0] if betrag else None
    teile = [f'Zeile {zeile["line"]}', name[:60], betrag_text(lesart, wert) if wert is not None else '']
    return ' · '.join(teil for teil in teile if teil)


def _woerter(text):
    return ''.join(zeichen if zeichen.isalnum() else ' ' for zeichen in text.casefold()).split()


def _tausender(text):
    """``3,505 €`` als Tausender gelesen: ``3.505,00 €``."""
    ziffern = ''.join(zeichen for zeichen in text if zeichen.isdigit())
    zeichen = next((z for z in ('€', '$', '£') if z in text), '€')
    return f'{zahl(int(ziffern or 0) * 100, 2)} {zeichen}'


def spalte_unter(lesart, regel):
    """Was unter einer Überschrift steht: die Rolle, nur wo der Name sie nicht schon sagt („Betrag (€)“ unter
    „Spalte G“, nur „€“ unter „Positionsbetrag“, nichts unter „Bonnummer“); ungeklärt „noch nicht eindeutig“."""
    rolle = next((name for name, col in lesart['body']['roles'].items() if col == regel['col']), None)
    if regel['kind'] in ('number', 'money') and regel.get('notation') is None:
        return 'noch nicht eindeutig'
    if rolle is None:
        return ''
    zeichen = WAEHRUNG.get(regel['currency'], regel['currency']) if regel['kind'] == 'money' and regel.get(
        'currency') else ''  # fmt: skip
    if _sagt_rolle(_ueberschrift(lesart, regel['col']), rolle):
        return zeichen
    wort = rollenname(lesart['body'], rolle)
    return f'{wort} ({zeichen})' if zeichen else wort


def _sagt_rolle(name, rolle):
    """Ob der Spaltenname die Rolle schon nennt (eines ihrer Kopfwörter, am Anfang oder Ende eines Wortes)."""
    woerter = next((spec[2] for spec in ROLLEN if spec[0] == rolle), [])
    teile = [teil for teil in ''.join(z if z.isalnum() else ' ' for z in name.casefold()).split() if teil]
    return any(
        teil == wort or (len(wort) >= 3 and (teil.startswith(wort) or teil.endswith(wort)))
        for wort in [*woerter, rolle, rollen_namen().get(rolle, rolle).casefold()] for teil in teile
    )  # fmt: skip


def meldung(vorher, nachher, aenderung):
    """Die kurze Meldung nach einer Änderung, mit ihrer Wirkung (``Zeile 6 ausgelassen. 4 Buchungen, 17,50 €.``)."""
    art = aenderung.get('art')
    wirkung = _einheit_wort(nachher, nachher['facts']['kinds']['data'])
    if nachher['facts']['sum'] is not None:
        wirkung += f', {betrag_text(nachher, nachher["facts"]["sum"])}'
    if art == 'zeile':
        wert = aenderung.get('wert')
        satz = {
            'skip': f'Zeile {aenderung["zeile"]} ausgelassen.',
            'data': f'Zeile {aenderung["zeile"]} zählt als Buchung.',
            'check': f'Zeile {aenderung["zeile"]} ist eine Summe.',
            'note': f'Zeile {aenderung["zeile"]} ist ein Hinweis ohne Betrag.',
            '': f'Zeile {aenderung["zeile"]} liest MyAI wieder selbst.',
        }[wert]
        return f'{satz} {wirkung}.'
    if art == 'summen':
        anzahl = vorher['facts']['asked']['count']
        satz = {
            'check': f'{_anzahl(anzahl, "Zeile ist eine Summe", "Zeilen sind Summen")}.',
            'data': f'{_anzahl(anzahl, "Zeile zählt als Buchung", "Zeilen zählen als Buchungen")}.',
        }[aenderung['wert']]
        return f'{satz} {wirkung}.'
    if art == 'schreibweise':
        name = _ueberschrift(nachher, aenderung['spalte'])
        regel = next(rule for rule in nachher['body']['columns'] if rule['col'] == aenderung['spalte'])
        if aenderung['wert'] == 'de':
            lesung = (
                'als ganze Zahl'
                if regel['kind'] == 'number' and regel['scale'] == 0
                else 'mit Komma als Dezimalzeichen'
            )
        else:
            lesung = 'mit Punkt als Dezimalzeichen'
        return f'„{name}“ wird {lesung} gelesen.'
    if art == 'kopf':
        if aenderung['zeile'] == 0:
            return 'Die Datei hat jetzt keine Überschriften.'
        return f'Überschriften stehen jetzt in Zeile {aenderung["zeile"]}.'
    if art == 'rolle':
        name = _ueberschrift(nachher, aenderung['spalte'])
        if not aenderung['rolle']:
            return f'„{name}“ hat jetzt keine Rolle. {wirkung}.'
        return f'„{name}“ ist jetzt {rollenname(nachher["body"], aenderung["rolle"])}. {wirkung}.'
    if art == 'erstattung':
        satz = (
            'Erstattete und stornierte Bestellungen werden abgezogen.'
            if aenderung['wert'] == 'skip'
            else 'Erstattete und stornierte Bestellungen zählen mit.'
        )
        return f'{satz} {wirkung}.'
    if art == 'zone':
        return f'Gerechnet wird jetzt in: {dict(ZONEN).get(aenderung["wert"], aenderung["wert"])}.'
    if art == 'waehrung':
        return f'Beträge in {WAEHRUNG_NAME.get(aenderung["wert"], aenderung["wert"])}.'
    if art == 'reihenfolge':
        return (
            'Datum wird jetzt als '
            + ('Tag/Monat/Jahr' if aenderung['wert'] == 'dmy' else 'Monat/Tag/Jahr')
            + ' gelesen.'
        )
    if art == 'zelle':
        return f'Zeile {aenderung["zeile"]} gelesen. {wirkung}.'
    return f'Geändert. {wirkung}.'
