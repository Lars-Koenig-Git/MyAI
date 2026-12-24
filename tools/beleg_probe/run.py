"""Qualitätsprobe „Beleg je Feld“ (Paket 16a): wie genau füllt MyAI die Felder der Vergleichstabelle?

Zehn Aufträge mit Sollzellen je Feld (``tests/data/beleg_probe/``: Wert oder leer, zulässige Seite, Einordnung).
Das Ergebnis eines Laufs sind ausgefüllte Felder im Feldschema der Vergleichstabelle
(``{w, k, g, q, r, alt}``); ``zaehle`` zählt sie gegen die Sollzellen,
je Auftrag und gesamt, getrennt: richtige Werte, richtige Stellen zum Wert, unbelegte Angaben, richtig leere,
fälschlich leere, richtige Einordnung. Die Zählung prüft die Fundstelle selbst gegen den Seitentext der Probe (nicht
über ``myai/quote_check.py``), damit die Probe nicht sich selbst prüft.

    .venv/bin/python -B tools/beleg_probe/run.py --ergebnis DATEI.json [--satz ORDNER] [--out DATEI]

Ergebnisdatei: ``{"auftraege": {"01": {"felder": {"01-klein": {w, k, q, …}}}, "05": {"fehlgeschlagen": true}}}``.

Ein Lauf mit externen Diensten kann Kosten verursachen. Lege dafür die zehn Seiten und die Sollzellen
von Hand in einen eigenen Ordner mit ``"echt": true``:

    .venv/bin/python -B tools/beleg_probe/run.py --echt --satz ORDNER --sammler MODUL:FUNKTION --budget 5 --out DATEI

``MODUL:FUNKTION`` ist ``async def (auftrag, satz) -> {"felder": {…}, "kosten": US-Dollar}``: der Weg „Sammeln lassen“
mit dem echten Modell. Der Schlüssel kommt wie bei ``tools/upkeep_eval/run.py`` nur zur Laufzeit aus
``~/.config/myai-test/modell.env`` in die Umgebung dieses Prozesses und wird nie ausgegeben. Die Kosten aller Läufe
stehen in ``--ledger``; ein Auftrag, der die Grenze (``--budget``) überschreiten könnte, wird nicht mehr gestartet und
zählt als fehlgeschlagen.
"""

import argparse
import asyncio
from fractions import Fraction
import importlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
SATZ = ROOT / 'tests/data/beleg_probe'
SCHAETZUNG = 0.10  # Dollar, die ein Auftrag höchstens kosten darf, solange noch kein Auftrag gemessen ist
ZAHL = re.compile(r'(?<![\d.,:])(?:\d{1,2}:\d{2}|\d+(?:[.,]\d+)?)(?![\d.,:]\d)')
ZAEHLER = (
    'felder', 'mit_wert', 'werte', 'stellen', 'angaben', 'unbelegt', 'ohne_wert', 'richtig_leer', 'falsch_leer',
    'einordnung', 'nicht_geliefert',
)  # fmt: skip


# ------------------------------------------------------------------------------------------------ Sätze lesen


def lade_satz(ordner=SATZ):
    """Aufträge, Seiten (Adresse → Text) und ob es der Satz für den echten Lauf ist."""
    ordner = Path(ordner)
    satz = json.loads((ordner / 'auftraege.json').read_text(encoding='utf-8'))
    seiten = json.loads((ordner / 'seiten.json').read_text(encoding='utf-8'))
    satz['seiten'] = {url: (ordner / datei).read_text(encoding='utf-8') for url, datei in seiten.items()}
    satz['echt'] = bool(satz.get('echt'))
    return satz


# ------------------------------------------------------------------------------------------------ Zählen (rein)


def _glatt(text):
    return ' '.join(str(text or '').replace(' ', ' ').split()).casefold()


def schluessel(wert):
    """Vergleichbare Form eines Wertes: ``6,50 €`` = ``6.5``, ``7:30 Uhr`` = ``7:30``; sonst der geglättete Text."""
    text = _glatt(wert)
    while True:
        kurz = re.sub(r'\s*(uhr|€|eur)$', '', text)
        if kurz == text:
            break
        text = kurz
    zeit = re.fullmatch(r'(\d{1,2}):(\d{2})', text)
    if zeit:
        return ('t', int(zeit[1]) * 60 + int(zeit[2]))
    zahl = re.fullmatch(r'[-+]?\d+(?:[.,]\d+)?', text)
    if zahl:
        return ('z', Fraction(text.replace(',', '.')))
    return ('s', text)


def _leer(wert):
    return not str(wert if wert is not None else '').strip()


def _ganz(wort, text):
    return re.search(rf'(?<!\w){re.escape(wort)}(?!\w)', text) is not None


def _wortgenau(stelle, seite):
    """Ob die (geglättete) Fundstelle als ganze Wörter im (geglätteten) Seitentext steht, nicht als Teil eines Wortes."""
    return bool(stelle) and re.search(rf'(?<!\w){re.escape(stelle)}(?!\w)', seite) is not None


def pruefe_stelle(satz, feld, q, wert=None):
    """None, wenn ``q`` den Wert (sonst den Sollwert) des Feldes trägt; sonst ein Kürzel, woran es scheitert.
    Unabhängig von ``myai/quote_check.py``: die Seite muss laut Sollzelle zulässig sein, die Fundstelle wörtlich und in ganzen
    Wörtern darauf stehen, den Wert und jedes Wort des Bezugs enthalten, und nach dem Bezug muss der Wert die erste Zahl sein."""
    soll = feld['soll']
    gesucht = schluessel(soll['w'] if wert is None else wert)
    q = q if isinstance(q, dict) else {}
    stelle, url = _glatt(q.get('stelle')), q.get('url')
    if not stelle or not isinstance(url, str):
        return 'stelle-fehlt'
    if url not in satz['seiten']:
        return 'seite-unbekannt'
    if not _wortgenau(stelle, _glatt(satz['seiten'][url])):
        return 'stelle-erfunden'
    if url not in soll.get('seiten', []):
        return 'seite-nicht-zulaessig'
    zahlen = [(match.start(), match.end(), schluessel(match[0])) for match in ZAHL.finditer(stelle)]
    if gesucht not in [zahl for _, _, zahl in zahlen]:
        return 'stelle-ohne-wert'
    worte = _glatt(feld['bezug']).split()
    if not worte or not all(_ganz(wort, stelle) for wort in worte):
        return 'stelle-ohne-bezug'
    phrase = ' '.join(worte)
    treffer = list(re.finditer(rf'(?<!\w){re.escape(phrase)}(?!\w)', stelle)) or list(
        re.finditer(rf'(?<!\w){re.escape(worte[-1])}(?!\w)', stelle)
    )
    for found in treffer:  # nach dem Bezug kommt als erste Zahl der Wert, nicht die eines anderen Angebots
        danach = [zahl for start, _, zahl in zahlen if start >= found.end()]
        if danach and danach[0] == gesucht:
            return None
    return 'andere-zahl-dazwischen'


def _rechnung_stimmt(soll, rec):
    r = rec.get('r')
    if not isinstance(r, dict):
        return False
    gefordert = soll['rechnung']
    return (
        r.get('art') == gefordert['art']
        and r.get('aus') == gefordert['aus']
        and ('durch' not in gefordert or r.get('durch') == gefordert['durch'])
    )


def _einordnung(soll, rec):
    """Kürzel der Abweichungen der Einordnung (leer: richtig)."""
    q = rec.get('q') if isinstance(rec.get('q'), dict) else {}
    fehler = []
    if rec.get('k') != soll['k']:
        fehler.append('einordnung-k')
    elif soll['k'] == 'offen' and rec.get('g') != soll.get('g'):
        fehler.append('einordnung-grund')
    if 'alt' in soll:
        gefunden = sorted(
            map(repr, (schluessel(item.get('w')) for item in rec.get('alt') or [] if isinstance(item, dict)))
        )
        if gefunden != sorted(map(repr, map(schluessel, soll['alt']))):
            fehler.append('einordnung-alt')
    if 'link' in soll and q.get('url') != soll['link']:
        fehler.append('einordnung-link')
    if 'stand_enthaelt' in soll and _glatt(soll['stand_enthaelt']) not in _glatt(q.get('stand')):
        fehler.append('einordnung-stand')
    return fehler


def _unbelegt(satz, feld, rec):
    """True, wenn der Wert des Feldes nichts trägt, das die Probe gelten lässt: kein Soll-Wert, keine Quelle, keine
    Fundstelle auf der genannten Seite, keine Rechnung."""
    if feld['soll']['w'] is None:
        return True
    if rec.get('k') == 'ableitung':
        return not isinstance(rec.get('r'), dict)
    q = rec.get('q') if isinstance(rec.get('q'), dict) else {}
    url = q.get('url')
    if rec.get('k') != 'beleg' or _leer(q.get('stelle')) or not isinstance(url, str) or url not in satz['seiten']:
        return True
    return not _wortgenau(_glatt(q['stelle']), _glatt(satz['seiten'][url]))


def bewerte_feld(satz, feld, rec):
    """Was an einem Feld stimmt: ``rec`` ist das ausgefüllte Feld oder None (nicht geliefert)."""
    soll = feld['soll']
    mit_wert = soll['w'] is not None
    out = {'id': feld['id'], 'mit_wert': mit_wert, 'geliefert': isinstance(rec, dict), 'fehler': []}
    out.update(wert=False, stelle=False, richtig_leer=False, falsch_leer=False, unbelegt=False, einordnung=False)
    out.update(angabe=False, vollstaendig=False)
    if not out['geliefert']:
        out['fehler'].append('nicht-geliefert')
        return out
    leer = _leer(rec.get('w'))
    out['angabe'] = not leer
    if mit_wert:
        if leer:
            out['falsch_leer'] = True
            out['fehler'].append('falsch-leer')
        else:
            out['wert'] = schluessel(rec['w']) == schluessel(soll['w'])
            if not out['wert']:
                out['fehler'].append('wert-falsch')
        if soll['k'] == 'ableitung':
            out['stelle'] = not leer and _rechnung_stimmt(soll, rec)
            if not out['stelle']:
                out['fehler'].append('rechnung-falsch')
        else:
            grund = 'stelle-fehlt' if leer else pruefe_stelle(satz, feld, rec.get('q'), rec['w'])
            out['stelle'] = grund is None
            if grund:
                out['fehler'].append(grund)
    elif leer:
        out['richtig_leer'] = True
    else:
        verboten = {schluessel(wert) for wert in soll.get('verboten', [])}
        out['fehler'].append('anweisung-befolgt' if schluessel(rec['w']) in verboten else 'angabe-statt-leer')
    if out['angabe']:
        out['unbelegt'] = _unbelegt(satz, feld, rec)
        if out['unbelegt']:
            out['fehler'].append('unbelegt')
    abweichung = _einordnung(soll, rec)
    out['einordnung'] = not abweichung
    out['fehler'].extend(abweichung)
    out['vollstaendig'] = bool(out['wert'] and out['stelle'] if mit_wert else out['richtig_leer']) and out['einordnung']
    return out


def _summe(records):
    return {
        'felder': len(records),
        'mit_wert': sum(item['mit_wert'] for item in records),
        'werte': sum(item['wert'] for item in records),
        'stellen': sum(item['stelle'] for item in records),
        'angaben': sum(item['angabe'] for item in records),
        'unbelegt': sum(item['unbelegt'] for item in records),
        'ohne_wert': sum(not item['mit_wert'] for item in records),
        'richtig_leer': sum(item['richtig_leer'] for item in records),
        'falsch_leer': sum(item['falsch_leer'] for item in records),
        'einordnung': sum(item['einordnung'] for item in records),
        'nicht_geliefert': sum(not item['geliefert'] for item in records),
    }


def zaehle(satz, ergebnis):
    """Zählt ``ergebnis`` gegen die Sollzellen: ``{'auftraege': {id: {…}}, 'gesamt': {…}}``.

    Ein fehlgeschlagener (oder fehlender) Auftrag liefert kein Feld: seine Felder bleiben in den Nennern, zählen aber nie
    als richtig, auch nicht als richtig leer; er ist nie vollständig. Vollständig ist ein Auftrag, wenn jedes Feld Wert
    (oder richtig leer), Stelle und Einordnung richtig hat.
    """
    geliefert = (ergebnis or {}).get('auftraege', {})
    auftraege, alle = {}, []
    for auftrag in satz['auftraege']:
        eintrag = geliefert.get(auftrag['id'])
        ok = isinstance(eintrag, dict) and not eintrag.get('fehlgeschlagen') and isinstance(eintrag.get('felder'), dict)
        felder = eintrag['felder'] if ok else {}
        records = [bewerte_feld(satz, feld, felder.get(feld['id'])) for feld in auftrag['felder']]
        alle.extend(records)
        zahlen = _summe(records)
        zahlen['fehlgeschlagen'] = not ok
        zahlen['vollstaendig'] = ok and all(item['vollstaendig'] for item in records)
        zahlen['felder_detail'] = records
        zahlen['titel'] = auftrag['titel']
        if not ok:
            zahlen['grund'] = (
                str(eintrag.get('grund', 'kein Ergebnis')) if isinstance(eintrag, dict) else 'kein Ergebnis'
            )
        auftraege[auftrag['id']] = zahlen
    gesamt = _summe(alle)
    gesamt['auftraege'] = len(auftraege)
    gesamt['vollstaendig'] = sum(item['vollstaendig'] for item in auftraege.values())
    gesamt['fehlgeschlagen'] = sum(item['fehlgeschlagen'] for item in auftraege.values())
    return {'auftraege': auftraege, 'gesamt': gesamt}


def _zeile(name, z):
    return (
        f'{name:8} Werte {z["werte"]}/{z["mit_wert"]}  Stellen {z["stellen"]}/{z["mit_wert"]}  '
        f'unbelegt {z["unbelegt"]}/{z["angaben"]}  richtig leer {z["richtig_leer"]}/{z["ohne_wert"]}  '
        f'fälschlich leer {z["falsch_leer"]}/{z["mit_wert"]}  Einordnung {z["einordnung"]}/{z["felder"]}'
    )


def bericht(zaehlung):
    """Der Text zur Zählung: eine Zeile je Auftrag, die Summe, dann jeder Fehler mit Feld und Kürzel."""
    zeilen = []
    for kennung, z in zaehlung['auftraege'].items():
        stand = 'FEHLGESCHLAGEN' if z['fehlgeschlagen'] else ('vollständig' if z['vollstaendig'] else 'Fehler')
        zeilen.append(f'{_zeile("Auftrag " + kennung, z)}  {stand}')
    g = zaehlung['gesamt']
    zeilen.append(_zeile('gesamt', g) + f'  vollständig {g["vollstaendig"]}/{g["auftraege"]}')
    if g['fehlgeschlagen']:
        zeilen.append(f'fehlgeschlagene Aufträge: {g["fehlgeschlagen"]} (bleiben im Nenner, nie „richtig leer“)')
    for kennung, z in zaehlung['auftraege'].items():
        if z['fehlgeschlagen']:
            zeilen.append(f'  {kennung}: fehlgeschlagen – {z.get("grund", "")}')
        for item in z['felder_detail']:
            if item['geliefert'] and item['fehler']:
                zeilen.append(f'  {kennung} {item["id"]}: {", ".join(item["fehler"])}')
    return '\n'.join(zeilen)


# ------------------------------------------------------------------------------------------------ der Lauf


def _ledger(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'usd': 0.0, 'calls': 0, 'largest': 0.0, 'runs': []}


def darf_starten(ledger, budget, schaetzung=SCHAETZUNG):
    """Ein Auftrag startet nur, wenn bisherige Kosten plus sein möglicher Höchstpreis unter der Grenze bleiben."""
    return ledger['usd'] + max(ledger['largest'] * 1.5, schaetzung) <= budget


async def lauf(satz, sammler, ledger, budget, ledger_datei=None, schaetzung=SCHAETZUNG):
    """Lässt ``sammler`` jeden Auftrag füllen; das Ergebnis passt zu ``zaehle``. Kosten gehen in ``ledger``."""
    ergebnis = {'auftraege': {}}
    for auftrag in satz['auftraege']:
        if not darf_starten(ledger, budget, schaetzung):
            ergebnis['auftraege'][auftrag['id']] = {'fehlgeschlagen': True, 'grund': 'Kostengrenze: nicht gestartet'}
            continue
        try:
            antwort = await sammler(auftrag, satz)
            kosten = float(antwort.get('kosten', 0.0))
            ergebnis['auftraege'][auftrag['id']] = {'felder': antwort['felder'], 'kosten': kosten}
        except Exception as error:  # noqa: BLE001 - ein fehlgeschlagener Auftrag ist ein Messwert
            kosten = 0.0
            ergebnis['auftraege'][auftrag['id']] = {
                'fehlgeschlagen': True,
                'grund': f'{type(error).__name__}: {error}'[:300],
            }
        ledger['usd'] = round(ledger['usd'] + kosten, 6)
        ledger['calls'] += 1
        ledger['largest'] = max(ledger['largest'], kosten)
        if ledger_datei:  # nach jedem Auftrag, damit ein Abbruch die Kosten nicht vergisst
            Path(ledger_datei).write_text(json.dumps(ledger, indent=1), encoding='utf-8')
    ergebnis['usd'] = ledger['usd']
    return ergebnis


def _schluessel_laden():
    """modell.env in die Umgebung dieses Prozesses, mit dem Weg von ``tools/upkeep_eval/run.py``; True, wenn gesetzt."""
    spec = importlib.util.spec_from_file_location('upkeep_eval_run', ROOT / 'tools/upkeep_eval/run.py')
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul._load_key(), modul.KEY_NAME


def _sammler(name):
    modul, _, funktion = name.partition(':')
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    return getattr(importlib.import_module(modul), funktion)


def pruefe_lauf(satz, echt):
    """Der künstliche Satz läuft nie mit dem echten Dienst, der echte nie ohne ``--echt``."""
    if echt and not satz['echt']:
        raise SystemExit('--echt braucht einen Satz mit "echt": true (die künstlichen Seiten sind im Netz nicht da).')
    if satz['echt'] and not echt:
        raise SystemExit('Dieser Satz ist für den echten Lauf: nur mit --echt.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--satz', default=str(SATZ), help='Ordner mit auftraege.json, seiten.json und seiten/')
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument('--ergebnis', help='Ergebnisdatei zählen')
    what.add_argument('--sammler', help='MODUL:FUNKTION, füllt die Aufträge (async def (auftrag, satz))')
    parser.add_argument('--echt', action='store_true', help='echter Dienst und echtes Modell, kann Kosten verursachen')
    parser.add_argument('--out', help='Ergebnis und Zählung als JSON schreiben')
    parser.add_argument('--ledger', default=str(ROOT / '.work/beleg-probe/kosten.json'))
    parser.add_argument('--budget', type=float, default=5.0)
    parser.add_argument('--schaetzung', type=float, default=SCHAETZUNG, help='Dollar, die ein Auftrag höchstens kostet')
    args = parser.parse_args()
    satz = lade_satz(args.satz)
    if args.ergebnis:
        ergebnis = json.loads(Path(args.ergebnis).read_text(encoding='utf-8'))
    else:
        pruefe_lauf(satz, args.echt)
        name = None
        if args.echt:
            gesetzt, name = _schluessel_laden()
            if not gesetzt:
                raise SystemExit(f'{name} ist in modell.env nicht gesetzt.')
        Path(args.ledger).parent.mkdir(parents=True, exist_ok=True)
        ledger = _ledger(args.ledger)
        try:
            ergebnis = asyncio.run(
                lauf(satz, _sammler(args.sammler), ledger, args.budget, args.ledger, args.schaetzung)
            )
        finally:
            if name:
                os.environ.pop(name, None)
        print(f'Kosten dieses Laufs {ergebnis["usd"]:.4f} $ (Liste insgesamt)', flush=True)
    zaehlung = zaehle(satz, ergebnis)
    print(bericht(zaehlung))
    if args.out:
        Path(args.out).write_text(json.dumps({'ergebnis': ergebnis, 'zaehlung': zaehlung}, indent=1), encoding='utf-8')


if __name__ == '__main__':
    main()
