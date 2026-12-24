"""Synthetische Beispieldateien für sechs häufige Exporte (Schritt 3, Teil B „Häufige Formate“).

SYNTHETISCH, AM ECHTEN EXPORT UNGEPRÜFT: Die Kopfzeilen sind nach den Hilfeseiten der Anbieter und nach bestem
Wissen gebaut. Sobald echte Kopfzeilen vorliegen (nur die Spaltennamen, keine Daten), werden sie hier ersetzt.
Alle Werte sind erfunden (Café-Beispiel, Januar 2026); es gibt keine echten Kundendaten.

Jede Datei kommt mit ihrer Wahrheit (``truth``), die der Erzeuger aus den eigenen Zeilen rechnet, nicht mit einer
Funktion von MyAI: Zeilen, Summe in der kleinsten Einheit (Cent, Klicks), Bons oder Bestellungen, Zeitraum, Kontroll-
und Lückenzeilen. Tests vergleichen damit, was MyAI liest.
"""

import csv
from datetime import date, timedelta
from io import BytesIO, StringIO
from typing import NamedTuple
import zipfile

from tools import table_samples

START = date(2026, 1, 5)
MONATE = ('Januar', 'Februar', 'März', 'April', 'Mai', 'Juni', 'Juli', 'August', 'September', 'Oktober', 'November',
          'Dezember')  # fmt: skip


class Sample(NamedTuple):
    name: str  # kasse, shop, search_console, analytics, ads, meta
    filename: str
    kind: str  # csv | xlsx
    data: bytes
    truth: dict


def _euro_de(cents, zeichen=' €'):
    vorzeichen = '-' if cents < 0 else ''
    ganz, rest = divmod(abs(cents), 100)
    return f'{vorzeichen}{ganz:,}'.replace(',', '.') + f',{rest:02d}{zeichen}'


def _punkt(cents):
    vorzeichen = '-' if cents < 0 else ''
    return f'{vorzeichen}{abs(cents) // 100}.{abs(cents) % 100:02d}'


def _csv(zeilen, trenner=','):
    out = StringIO()
    csv.writer(out, delimiter=trenner, lineterminator='\r\n').writerows(zeilen)
    return out.getvalue()


def _ganz_de(zahl):
    return f'{zahl:,}'.replace(',', '.')


# ---------------------------------------------------------------- Kasse


def kasse(rows=8, start=START, filename='kasse.csv'):
    """Bon, Datum, Uhrzeit, Artikel, Menge, Betrag; Bon über mehrere Zeilen, Storno als eigener Bon mit negativem
    Betrag, nach jedem Tag eine Zeile „Tagesabschluss“ mit der Tagessumme (Kontrollzeile). Windows-1252, Semikolon,
    Dezimalkomma, TT.MM.JJJJ."""
    artikel = (('Cappuccino', 350), ('Croissant', 250), ('Quiche', 400), ('Frühstück klein', 750), ('Filterkaffee', 300),
               ('Mittagstisch', 950), ('Apfelkuchen', 380))  # fmt: skip
    zeilen = [['Bon', 'Datum', 'Uhrzeit', 'Artikel', 'Menge', 'Betrag']]
    groessen = (3, 1, 2, 1)
    summe = tag_summe = bon_nr = nr = 0
    bons, tage, kontrolle, minus = set(), [], 0, 0
    bon_am_tag = 0
    heute = start
    letzter_tag = None

    def abschluss():
        nonlocal tag_summe, kontrolle
        zeilen.append(['Tagesabschluss', '', '', '', '', _euro_de(tag_summe)])
        kontrolle += 1
        tag_summe = 0

    while nr < rows:
        if bon_am_tag == 4:
            abschluss()
            bon_am_tag, heute = 0, heute + timedelta(days=1)
            if heute.weekday() == 6:
                heute += timedelta(days=1)  # sonntags geschlossen
        bon_nr += 1
        bon_am_tag += 1
        storno = bon_am_tag == 4
        gross = 1 if storno else groessen[(bon_nr - 1) % 3]
        gross = min(gross, rows - nr)
        uhr = f'{8 + (bon_am_tag * 2) % 9:02d}:{(bon_nr * 7) % 60:02d}'
        for k in range(gross):
            name, preis = artikel[(bon_nr + k) % len(artikel)]
            menge = 1 + (nr % 2)
            betrag = -preis if storno else preis * menge
            if storno:
                name, menge = f'Storno {name}', -1
            zeilen.append([f'{1000 + bon_nr}', f'{heute:%d.%m.%Y}', uhr, name, str(menge), _euro_de(betrag)])
            summe += betrag
            tag_summe += betrag
            minus += storno
            bons.add(bon_nr)
            if letzter_tag != heute:
                tage.append(heute)
                letzter_tag = heute
            nr += 1
    abschluss()
    daten = ('\r\n'.join(';'.join(z) for z in zeilen) + '\r\n').encode('cp1252')
    wahrheit = {
        'zeilen': rows, 'summe': summe, 'bons': len(bons), 'von': tage[0].isoformat(), 'bis': tage[-1].isoformat(),
        'tage': len(tage), 'kontrollzeilen': kontrolle, 'storno': minus, 'luecken': 0, 'erstattet': 0,
    }  # fmt: skip
    return Sample('kasse', filename, 'csv', daten, wahrheit)


# ---------------------------------------------------------------- Shop (Bestellliste im Stil von Shopify)

SHOP_KOPF = ('Name', 'Email', 'Financial Status', 'Paid at', 'Fulfillment Status', 'Currency', 'Subtotal', 'Shipping',
             'Taxes', 'Total', 'Created at', 'Lineitem quantity', 'Lineitem name', 'Lineitem price')  # fmt: skip


def shop(rows=8, erstattet_je=3):
    """Eine Bestellung hat eine bis drei Zeilen; ``Total`` steht nur in der ersten Zeile der Bestellung (die übrigen
    haben keinen Betrag, nicht 0). Zeit mit Offset +0100, Punkt als Dezimalzeichen, Komma als Trenner, UTF-8 mit
    BOM; jede ``erstattet_je``-te Bestellung ist „refunded“."""
    waren = (('Kaffee 250 g', 1290), ('Kaffee 1 kg', 4290), ('Tasse', 1490), ('Filter', 690), ('Geschenkset', 3990))
    zeilen = [list(SHOP_KOPF)]
    nr = bestellung = 0
    summe = summe_ohne = erstattet = 0
    tage = set()
    while nr < rows:
        bestellung += 1
        gross = min((2, 1, 3)[(bestellung - 1) % 3], rows - nr)
        tag = START + timedelta(days=(bestellung - 1) // 2)
        positionen = [(waren[(bestellung + k) % len(waren)], 1 + k % 2) for k in range(gross)]
        zwischen = sum(preis * menge for (_, preis), menge in positionen)
        versand = 490
        gesamt = zwischen + versand
        steuer = round(gesamt * 19 / 119)
        status = 'refunded' if bestellung % erstattet_je == 0 else 'paid'
        for k, ((name, preis), menge) in enumerate(positionen):
            erste = k == 0
            zeilen.append([
                f'#{1000 + bestellung}',
                f'kunde{bestellung}@example.test' if erste else '',
                status if erste else '',
                f'{tag.isoformat()} 10:{bestellung % 60:02d}:00 +0100' if erste and status == 'paid' else '',
                'fulfilled' if erste else '',
                'EUR' if erste else '',
                _punkt(zwischen) if erste else '',
                _punkt(versand) if erste else '',
                _punkt(steuer) if erste else '',
                _punkt(gesamt) if erste else '',
                f'{tag.isoformat()} 09:{bestellung % 60:02d}:30 +0100' if erste else '',
                str(menge),
                name,
                _punkt(preis),
            ])  # fmt: skip
            nr += 1
        summe += gesamt
        if status == 'refunded':
            erstattet += 1
        else:
            summe_ohne += gesamt
        tage.add(tag)
    daten = ('﻿' + _csv(zeilen)).encode('utf-8')
    wahrheit = {
        'zeilen': rows, 'summe': summe, 'summe_ohne_erstattet': summe_ohne, 'bons': bestellung,
        'von': min(tage).isoformat(), 'bis': max(tage).isoformat(), 'tage': len(tage), 'kontrollzeilen': 0,
        'storno': 0, 'luecken': 0, 'erstattet': erstattet,
        'zeilen_ohne_betrag': rows - bestellung,
    }  # fmt: skip
    return Sample('shop', 'bestellungen.csv', 'csv', daten, wahrheit)


# ---------------------------------------------------------------- Search Console (Leistung)

ANFRAGEN = ('kaffee rösterei', 'café am markt', 'frühstück in der nähe', 'quiche rezept', 'kaffee online kaufen',
            'filterkaffee', 'cappuccino tasse', 'bester kuchen', 'brunch am sonntag', 'kaffeebohnen 1 kg',
            'café öffnungszeiten', 'mittagstisch', 'torte bestellen', 'cold brew', 'barista kurs')  # fmt: skip
SEITEN = ('https://example.test/', 'https://example.test/speisekarte', 'https://example.test/kontakt',
          'https://example.test/shop/kaffee', 'https://example.test/blog/brunch')  # fmt: skip


def _prozent_de(anteil):
    zehntel = round(anteil * 1000)
    return f'{zehntel // 10},{zehntel % 10} %'


def search_console(rows=8, variante='suchanfragen'):
    """Leistungsbericht: ``suchanfragen`` (``Top-Suchanfragen``), ``seiten`` (``Seiten``) oder ``datum`` (``Datum``
    als Diagramm-Tabelle). Klicks und Impressionen sind Zahlen, CTR und Position stehen mit Dezimalkomma; CTR und
    Position werden nie addiert."""
    erste = {'suchanfragen': 'Top-Suchanfragen', 'seiten': 'Seiten', 'datum': 'Datum'}[variante]
    zeilen = [[erste, 'Klicks', 'Impressionen', 'CTR', 'Position']]
    klicks = impressionen = 0
    tage = []
    for i in range(rows):
        k = max(3, 240 - i * 11 - (i * i) % 17)
        imp = k * (9 + i % 7) + 31 * i
        pos = 3 + (i * 13) % 80 / 10
        if variante == 'datum':
            tag = START + timedelta(days=i)
            tage.append(tag)
            schluessel = tag.isoformat()
        else:
            quelle = ANFRAGEN if variante == 'suchanfragen' else SEITEN
            schluessel = quelle[i % len(quelle)] + (f' {i // len(quelle) + 1}' if i >= len(quelle) else '')
        zeilen.append([schluessel, str(k), str(imp), _prozent_de(k / imp), f'{pos:.1f}'.replace('.', ',')])
        klicks += k
        impressionen += imp
    wahrheit = {
        'zeilen': rows, 'summe': klicks, 'impressionen': impressionen, 'bons': None,
        'von': tage[0].isoformat() if tage else None, 'bis': tage[-1].isoformat() if tage else None,
        'tage': len(tage), 'kontrollzeilen': 0, 'storno': 0, 'luecken': 0, 'erstattet': 0,
    }  # fmt: skip
    return Sample('search_console', f'leistung-{variante}.csv', 'csv', _csv(zeilen).encode('utf-8'), wahrheit)


def search_console_xlsx(rows=8):
    """Die Excel-Fassung des Leistungsberichts: drei Blätter („Diagramm“, „Abfragen“, „Seiten“); das erste ist die
    Tagesreihe, das zweite die Abfragen. Die Wahrheit gilt für das Blatt „Abfragen“."""
    abfragen = search_console(rows, 'suchanfragen')
    diagramm = search_console(rows, 'datum')
    seiten = search_console(rows, 'seiten')

    def blatt(sample):
        lese = list(csv.reader(StringIO(sample.data.decode('utf-8'))))
        zeilen = []
        for nr, zeile in enumerate(lese, 1):
            zellen = []
            for col, wert in zip('ABCDE', zeile):
                ref = f'{col}{nr}'
                if nr > 1 and col in 'BC':
                    zellen.append(table_samples._number(ref, int(wert), 0))
                else:
                    zellen.append(table_samples._text(ref, wert))
            zeilen.append(f'<row r="{nr}">{"".join(zellen)}</row>')
        return table_samples._sheet(zeilen)

    namen = ('Diagramm', 'Abfragen', 'Seiten')
    blaetter = [blatt(diagramm), blatt(abfragen), blatt(seiten)]
    arbeitsmappe = (
        f'<workbook xmlns="{table_samples._MAIN}" xmlns:r="{table_samples._REL}"><sheets>'
        + ''.join(f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"/>' for i, name in enumerate(namen, 1))
        + '</sheets></workbook>'
    )
    verweise = (
        f'<Relationships xmlns="{table_samples._PKG}">'
        + ''.join(
            f'<Relationship Id="rId{i}" Type="{table_samples._REL}/worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i in (1, 2, 3)
        )
        + f'<Relationship Id="rId9" Type="{table_samples._REL}/styles" Target="styles.xml"/></Relationships>'
    )
    wurzel = (
        f'<Relationships xmlns="{table_samples._PKG}"><Relationship Id="rId1" '
        f'Type="{table_samples._REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    )
    teile = [
        ('_rels/.rels', wurzel),
        ('xl/workbook.xml', arbeitsmappe),
        ('xl/_rels/workbook.xml.rels', verweise),
        ('xl/styles.xml', table_samples._STYLES),
        *((f'xl/worksheets/sheet{i}.xml', sheet) for i, sheet in enumerate(blaetter, 1)),
    ]
    out = BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        for teil, text in teile:
            archive.writestr(zipfile.ZipInfo(teil, (2026, 12, 14, 0, 0, 0)), text.encode('utf-8'), zipfile.ZIP_DEFLATED)
    return Sample('search_console', 'leistung.xlsx', 'xlsx', out.getvalue(), abfragen.truth)


# ---------------------------------------------------------------- Analytics (Bericht-CSV)

PFADE = ('/', '/speisekarte', '/kontakt', '/shop/kaffee', '/blog/brunch', '/ueber-uns')


def analytics(rows=8):
    """Bericht-CSV im Stil von Google Analytics 4: Kommentarzeilen mit ``#``, Start- und Enddatum, dann die Tabelle
    mit Seite, Datum (``20260105``), Aufrufe, Aktive Nutzer, Ereignisanzahl. Nutzer werden nie über Zeilen addiert."""
    tage = max(1, -(-rows // len(PFADE)))
    ende = START + timedelta(days=tage - 1)
    kopf = [
        '# ----------------------------------------', '# Seiten und Bildschirme: Seitenpfad und Bildschirmklasse',
        '# Konto: Café am Markt (synthetisch)', f'# Startdatum: {START:%Y%m%d}', f'# Enddatum: {ende:%Y%m%d}',
        '# ----------------------------------------', '#',
    ]  # fmt: skip
    zeilen = [['Seitenpfad und Bildschirmklasse', 'Datum', 'Aufrufe', 'Aktive Nutzer', 'Ereignisanzahl']]
    aufrufe = 0
    benutzte = set()
    for i in range(rows):
        tag = START + timedelta(days=i // len(PFADE))
        a = 40 + (i * 37) % 90
        zeilen.append([PFADE[i % len(PFADE)], f'{tag:%Y%m%d}', str(a), str(a // 2 + 3), str(a * 3 + 5)])
        aufrufe += a
        benutzte.add(tag)
    text = '\r\n'.join(kopf) + '\r\n' + _csv(zeilen)
    wahrheit = {
        'zeilen': rows, 'summe': aufrufe, 'bons': None, 'von': min(benutzte).isoformat(),
        'bis': max(benutzte).isoformat(), 'tage': len(benutzte), 'kontrollzeilen': 0, 'storno': 0, 'luecken': 0,
        'erstattet': 0,
    }  # fmt: skip
    return Sample('analytics', 'analytics-seiten.csv', 'csv', text.encode('utf-8'), wahrheit)


# ---------------------------------------------------------------- Google Ads (Kampagnenbericht)

KAMPAGNEN = ('Marke', 'Kaffee online', 'Brunch lokal', 'Catering', 'Gutscheine', 'Retargeting', 'Wettbewerber')


def ads(rows=8, monat=(2026, 1)):
    """Kampagnenbericht: zwei Titelzeilen (Berichtsname und Zeitraum), dann die Tabelle; Zahlen mit Dezimalkomma
    in Anführungszeichen, ``--`` wo es keinen Wert gibt (Kosten und Conversions einer pausierten Kampagne,
    Durchschn. CPC ohne Klicks), eine Zeile „Gesamt: Konto“ als
    Kontrollsumme. Der Zeitraum steht nur in der Titelzeile."""
    jahr, mon = monat
    letzter = (date(jahr + (mon == 12), mon % 12 + 1, 1) - timedelta(days=1)).day
    zeilen = [['Kampagnenbericht'], [f'1. {MONATE[mon - 1]} {jahr} - {letzter}. {MONATE[mon - 1]} {jahr}'],
              ['Kampagne', 'Kampagnenstatus', 'Impr.', 'Klicks', 'CTR', 'Durchschn. CPC', 'Kosten', 'Conversions']]  # fmt: skip
    kosten = klicks = impressionen = conv = 0
    ohne_klicks = 0
    for i in range(rows):
        name = KAMPAGNEN[i % len(KAMPAGNEN)] + (f' {i // len(KAMPAGNEN) + 1}' if i >= len(KAMPAGNEN) else '')
        pausiert = i % 5 == 4
        imp = 0 if pausiert else 1200 + (i * 731) % 9000
        k = 0 if pausiert else 20 + (i * 53) % 400
        cpc = 35 + (i * 17) % 60
        kost = k * cpc
        c = 0 if pausiert else (i * 3) % 14
        zeilen.append([
            name, 'Pausiert' if pausiert else 'Aktiv', _ganz_de(imp), _ganz_de(k),
            '--' if not imp else _prozent_de(k / imp).replace(' ', ''),
            '--' if not k else _euro_de(cpc, ''), '--' if pausiert else _euro_de(kost, ''),
            '--' if pausiert else _euro_de(c * 100, ''),
        ])  # fmt: skip
        ohne_klicks += pausiert
        kosten += kost
        klicks += k
        impressionen += imp
        conv += c
    zeilen.append(['Gesamt: Konto', '--', _ganz_de(impressionen), _ganz_de(klicks),
                   _prozent_de(klicks / impressionen).replace(' ', ''), '--', _euro_de(kosten, ''),
                   _euro_de(conv * 100, '')])  # fmt: skip
    wahrheit = {
        'zeilen': rows, 'summe': kosten, 'klicks': klicks, 'impressionen': impressionen, 'bons': None,
        'von': f'{jahr}-{mon:02d}-01', 'bis': f'{jahr}-{mon:02d}-{letzter}', 'tage': letzter, 'kontrollzeilen': 1,
        'storno': 0, 'luecken': 0, 'erstattet': 0, 'ohne_angabe': ohne_klicks,
    }  # fmt: skip
    return Sample('ads', 'kampagnen.csv', 'csv', _csv(zeilen).encode('utf-8'), wahrheit)


# ---------------------------------------------------------------- Meta (Werbeanzeigen-Export)


def meta(rows=8):
    """Export aus dem Werbeanzeigen-Manager: ``Zeitraum Beginn`` und ``Zeitraum Ende`` je Zeile (ISO), ``Ausgegebener
    Betrag (EUR)``, Reichweite, Impressionen, Ergebnisse (leer, wo es keine gab), eine Zeile „Ergebnisse gesamt“
    als Kontrollsumme. Reichweite wird nie addiert."""
    zeilen = [['Kampagnenname', 'Zeitraum Beginn', 'Zeitraum Ende', 'Ausgegebener Betrag (EUR)', 'Reichweite',
               'Impressionen', 'Ergebnisse']]  # fmt: skip
    betrag = ergebnisse = impressionen = 0
    tage = set()
    leer = 0
    for i in range(rows):
        beginn = START + timedelta(days=(i // 2) * 7)
        ende = beginn + timedelta(days=6)
        b = 1500 + (i * 2371) % 20000
        reich = 800 + (i * 977) % 6000
        imp = reich * 2 + 111 * i
        erg = (i * 5) % 17 if i % 4 != 3 else None
        zeilen.append([f'Kampagne {i + 1}', beginn.isoformat(), ende.isoformat(), _punkt(b), str(reich), str(imp),
                       '' if erg is None else str(erg)])  # fmt: skip
        betrag += b
        impressionen += imp
        ergebnisse += erg or 0
        leer += erg is None
        tage.add(beginn)
    zeilen.append(['Ergebnisse gesamt', '', '', _punkt(betrag), '', str(impressionen), str(ergebnisse)])
    von = min(tage)
    bis = max(tage) + timedelta(days=6)
    wahrheit = {
        'zeilen': rows, 'summe': betrag, 'impressionen': impressionen, 'bons': None, 'von': von.isoformat(),
        'bis': bis.isoformat(), 'tage': len(tage), 'kontrollzeilen': 1, 'storno': 0, 'luecken': 0, 'erstattet': 0,
        'ohne_angabe': leer,
    }  # fmt: skip
    return Sample('meta', 'werbeanzeigen.csv', 'csv', _csv(zeilen).encode('utf-8'), wahrheit)


def keyword_planer(rows=8, sprache='en', spannen=None):
    """Export der Keyword-Ideen: UTF-16 mit Tab, eine Titelzeile und eine leere Zeile über der Überschrift. Ohne ``spannen`` hat nur
    jeder dritte Begriff eine genaue Suchmenge, die anderen nur eine Spanne („100 – 1K“): wie bei einem Konto ohne laufende Anzeigen;
    sonst sind genau die Zeilen in ``spannen`` Spannen. Die Wahrheit zählt nur die genauen Mengen, eine Spanne nie."""
    if sprache == 'de':
        kopf = ['Keyword', 'Währung', 'Durchschnittl. monatliche Suchanfragen', 'Änderung über drei Monate',
                'Veränderung im Jahresvergleich', 'Wettbewerb', 'Wettbewerb (indexierter Wert)',
                'Gebot für Anzeige oben auf der Seite (unterer Bereich)']  # fmt: skip
        titel, komma = 'Keyword-Statistiken 01.01.2026 - 31.12.2026', ','
    else:
        kopf = ['Keyword', 'Currency', 'Avg. monthly searches', 'Three month change', 'YoY change', 'Competition',
                'Competition (indexed value)', 'Top of page bid (low range)']  # fmt: skip
        titel, komma = 'Keyword Stats 2026-01-01 - 2026-12-31', '.'
    spanne_text = ['100 – 1K', '1K – 10K', '10 – 100']
    zeilen = [[titel], [], kopf]
    summe = genau = 0
    for i in range(rows):
        if (i not in spannen) if spannen is not None else (i % 3 == 0):
            menge = str(300 + i * 70)
            summe += 300 + i * 70
            genau += 1
        else:
            menge = spanne_text[i % 3]
        gebot = f'{0.4 + i * 0.05:.2f}'.replace('.', komma)
        zeilen.append(
            [f'töpferkurs {i}', 'EUR', menge, '0 %', '0 %', ('Low', 'Medium', 'High')[i % 3], str(10 + i * 7), gebot]
        )
    text = '\r\n'.join('\t'.join(zeile) for zeile in zeilen) + '\r\n'
    wahrheit = {'zeilen': rows, 'summe': summe, 'genau': genau, 'spannen': rows - genau}
    return Sample('keyword_planer', f'keyword-planer-{sprache}.csv', 'csv', text.encode('utf-16'), wahrheit)


FORMATE = {
    'kasse': kasse,
    'shop': shop,
    'search_console': search_console,
    'analytics': analytics,
    'ads': ads,
    'meta': meta,
}


def alle(rows=8):
    """Die sechs Formate mit je ``rows`` Zeilen, in der Reihenfolge von ``FORMATE``."""
    return [maker(rows) for maker in FORMATE.values()]
