import test from 'node:test';
import assert from 'node:assert/strict';
import {
  ARTEN, ausgabeKopf, alleBestaetigen, alsArt, annahmenGruppen, belegBedarf, bestaetigen, ersetzeStelle, formArt, hinweise, naechsteArt,
  kopieTitel, offenes, parseForm, vorlage,
} from '../myai/web/js/documentForm.js';
import { parseAnker, standTag, zahlen } from '../myai/web/js/documentBelege.js';

const BILD = '![Kleines Frühstück je Café](/api/upload/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.png)';
const ZAHLEN = 'Café Lindner: 6,50 €, Café Sonne: 7,20 €.';
const QUELLE = '[Quelle: Kleines Frühstück · lindner\\.example · Stand 12\\.12\\.2026](#ansicht-p1-vergleich)';

// Eine Analyse so, wie MyAI sie schreibt: Stelle mit Grafik, Zahlenzeile und Quellenzeile.
const analyse = (zusatz = '') => [
  '# Analyse Nachbarschaft', '', 'Art: Analyse · 14.12.2026 · Aufwand: keiner', '',
  'Frage: Was kostet das Frühstück nebenan?', '', 'Empfehlung: Preis halten.', '', 'Ziel: Mehr Gäste am Vormittag', '',
  '## Aussagen', '', BILD, '', ZAHLEN, '', QUELLE, '',
  '## Grafiken', '',
  '## Annahmen', '', '- [ ] Die Gäste bleiben gleich', '- [ ] Der Einkauf kostet 400 € mehr', '- [x] Der Laden bleibt offen', '',
  '## Grenzen', '', 'Nur zwei Cafés verglichen.', '',
  '## Quellen', '', zusatz,
].join('\n');

test('vier Vorlagen: dieselben Überschriften, andere Art, leeres Gerüst', () => {
  assert.deepEqual(ARTEN, ['Analyse', 'Plan', 'Arbeitsauftrag', 'Erfolgsbericht']);
  const namen = [];
  for (const art of ARTEN) {
    const {title, text} = vorlage(art, {datum: '15.12.2026'});
    assert.equal(title, art);
    assert.equal(formArt(text), art);
    const form = parseForm(text);
    assert.equal(form.datum, '15.12.2026');
    namen.push(form.abschnitte.map(abschnitt => abschnitt.name).join('|'));
    assert.deepEqual(hinweise(text), [], 'ein leeres Gerüst hat keine Hinweise');
    assert.deepEqual(form.stellen, []);
  }
  assert.equal(new Set(namen).size, 1);
  assert.equal(namen[0], 'Aussagen|Grafiken|Annahmen|Grenzen|Quellen');
  assert.match(vorlage('Plan', {datum: '1.1.2026'}).text, /Art: Plan · 1\.1\.2026 · Aufwand: Stunden und Euro/);
  assert.throws(() => vorlage('Wunsch'), TypeError);
  assert.equal(naechsteArt('Analyse'), 'Plan');
  assert.equal(naechsteArt('Arbeitsauftrag'), 'Erfolgsbericht');
  assert.equal(naechsteArt('Erfolgsbericht'), null);
  assert.equal(naechsteArt(null), null, 'ohne den Aufbau gibt es nichts weiterzuführen');
  assert.equal(naechsteArt('Wunsch'), null);
});

test('parseForm liest Art, Felder, Stellen und Annahmen; ein Dokument ohne Kopfzeile bleibt unberührt', () => {
  const form = parseForm(analyse());
  assert.equal(form.art, 'Analyse');
  assert.equal(form.datum, '14.12.2026');
  assert.equal(form.felder.frage, 'Was kostet das Frühstück nebenan?');
  assert.equal(form.felder.ziel, 'Mehr Gäste am Vormittag');
  assert.equal(form.stellen.length, 1);
  assert.deepEqual([form.stellen[0].bild, form.stellen[0].zahlen, form.stellen[0].alt], [true, true, 'Kleines Frühstück je Café']);
  assert.equal(form.stellen[0].quelle.href, '#ansicht-p1-vergleich');
  assert.deepEqual(form.annahmen.map(eine => [eine.text, eine.offen, eine.euro]),
    [['Die Gäste bleiben gleich', true, false], ['Der Einkauf kostet 400 € mehr', true, true], ['Der Laden bleibt offen', false, false]]);
  assert.equal(parseForm('# Einkauf\n\n- [ ] Milch\n\nPreis 3,50 €'), null);
  assert.deepEqual(hinweise('# Einkauf\n\n- [ ] Milch\n\nPreis 3,50 €'), []);
  assert.equal(formArt('Art: Wunsch · 1.1.2026'), null);
  assert.equal(formArt('Hallo\n\nArt: Plan'), 'Plan');
});

test('lokale Hinweise: Quelle fehlt, Grafik ohne Aussage, offene Annahme; die Stelle selbst ist in Ordnung', () => {
  const gut = hinweise(analyse());
  assert.deepEqual(gut.map(eins => eins.art), ['annahme-offen', 'annahme-offen'], 'die Stelle mit Zahl und Quelle gibt keinen Hinweis');
  assert.equal(gut[0].stelle.text, 'Die Gäste bleiben gleich');
  assert.equal(gut[0].satz, 'Annahme noch offen: Die Gäste bleiben gleich');
  assert.match(gut[1].satz, /^Annahme mit Euro noch offen/);

  // Eine Zahl in „Aussagen“ ohne Quelle, ein Satz mit Link ist belegt, Zahlen in „Grenzen“ zählen nicht.
  const lose = analyse().replace('## Grafiken', '- Das Frühstück kostet 9,50 € und 12 % mehr.\n- Das Frühstück kostet 8,00 € ([Lindner](https://lindner.example/karte)).\n\n## Grafiken')
    .replace('Nur zwei Cafés verglichen.', 'Preise zwischen 5,00 € und 9,00 €.');
  const fehlt = hinweise(lose).filter(eins => eins.art === 'quelle-fehlt');
  assert.equal(fehlt.length, 1);
  assert.equal(fehlt[0].satz, 'Bei „Das Frühstück kostet 9,50 € und 12 % mehr.“ fehlt die Quelle.');

  // Grafik außerhalb einer Stelle, und eine Stelle ohne Zahlenzeile.
  const ohneSatz = analyse().replace(`${ZAHLEN}\n\n`, '');
  assert.deepEqual(hinweise(ohneSatz).filter(eins => eins.art === 'grafik-ohne-aussage').map(eins => eins.stelle.text), ['Kleines Frühstück je Café']);
  const fremd = analyse().replace('## Grafiken\n', '## Grafiken\n\n![Fremd](/api/upload/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb.png)\n');
  const grafik = hinweise(fremd).filter(eins => eins.art === 'grafik-ohne-aussage');
  assert.equal(grafik.length, 1);
  assert.equal(grafik[0].satz, 'Zur Grafik „Fremd“ fehlt der Satz mit der Zahl und der Quelle.');
  // In der Reihenfolge des Dokuments, jeder Hinweis nennt art, stelle, satz (so hängt Bauteil B weitere an).
  for (const eins of hinweise(fremd)) assert.deepEqual(Object.keys(eins).sort(), ['art', 'satz', 'stelle']);
  const zeilen = hinweise(fremd).map(eins => eins.stelle.zeile);
  assert.deepEqual(zeilen, [...zeilen].sort((a, b) => a - b));
  // Code und Tabellen werden nicht als Aussage gelesen.
  assert.deepEqual(hinweise(analyse().replace('## Grafiken', '```\n9,50 €\n```\n\n| a |\n| 8,00 € |\n\n## Grafiken')).filter(eins => eins.art === 'quelle-fehlt'), []);
});

test('„Alle bestätigen“ lässt Annahmen mit Euro offen; einzeln bestätigt genau diese Zeile', () => {
  const text = analyse();
  const gruppen = annahmenGruppen(hinweise(text));
  assert.deepEqual(gruppen.alle.map(eins => eins.stelle.text), ['Die Gäste bleiben gleich']);
  assert.deepEqual(gruppen.einzeln.map(eins => eins.stelle.text), ['Der Einkauf kostet 400 € mehr']);

  const alle = alleBestaetigen(text);
  assert.equal(alle.anzahl, 1);
  assert.ok(alle.text.includes('- [x] Die Gäste bleiben gleich'));
  assert.ok(alle.text.includes('- [ ] Der Einkauf kostet 400 € mehr'), 'Geld wird nie mit „Alle“ bestätigt');
  assert.equal(alle.text.replace('- [x] Die Gäste bleiben gleich', '- [ ] Die Gäste bleiben gleich'), text, 'sonst ändert sich nichts');
  assert.equal(alleBestaetigen(alle.text).anzahl, 0);

  const einzeln = bestaetigen(alle.text, [gruppen.einzeln[0].stelle]);
  assert.equal(einzeln.anzahl, 1);
  assert.deepEqual(hinweise(einzeln.text), []);
  // Hat sich das Dokument inzwischen bewegt, wird die Annahme an ihrem Wortlaut gefunden; fehlt sie, bleibt alles.
  const verschoben = `Neue Zeile\n${alle.text}`;
  assert.equal(bestaetigen(verschoben, [gruppen.einzeln[0].stelle]).anzahl, 1);
  assert.equal(bestaetigen(alle.text, [{zeile: 3, text: 'Etwas anderes'}]).text, alle.text);
  assert.equal(bestaetigen('kein Aufbau', [{zeile: 0, text: 'x'}]).anzahl, 0);
});

test('„Als Plan weiterführen“ ist eine Kopie: alle Stellen und Quellenzeilen bleiben Zeichen für Zeichen', () => {
  const quelle = analyse('[Lindner Karte](https://lindner.example/karte)');
  const plan = alsArt(quelle, 'Plan', {datum: '15.12.2026'});
  assert.equal(plan.title, 'Plan Nachbarschaft');
  assert.equal(formArt(plan.text), 'Plan');
  const vorher = parseForm(quelle);
  const nachher = parseForm(plan.text);
  assert.deepEqual(nachher.stellen, vorher.stellen, 'die Stellen sind dieselben');
  assert.ok(plan.text.includes(`${BILD}\n\n${ZAHLEN}\n\n${QUELLE}\n`), 'Grafik, Zahlenzeile und Quellenzeile unverändert');
  assert.ok(plan.text.includes('[Lindner Karte](https://lindner.example/karte)'));
  assert.equal(plan.text.slice(plan.text.indexOf('## Aussagen')), quelle.slice(quelle.indexOf('## Aussagen')).replace(/\s+$/, '') + '\n',
    'alles ab der ersten Überschrift bleibt');
  assert.equal(nachher.felder.frage, vorher.felder.frage);
  assert.equal(nachher.felder.ziel, vorher.felder.ziel);
  assert.equal(nachher.felder.empfehlung, '', 'die Empfehlung beginnt neu');
  assert.equal(nachher.datum, '15.12.2026');
  assert.match(plan.text, /Aufwand: Stunden und Euro/);
  assert.deepEqual(hinweise(plan.text).map(eins => eins.art), ['annahme-offen', 'annahme-offen'], 'die Annahmen gehen mit');
  // Die Kette geht weiter, aus anderen Titeln wird „Art: Titel“, fehlende Abschnitte kommen leer dazu.
  assert.equal(alsArt(plan.text, 'Arbeitsauftrag').title, 'Arbeitsauftrag Nachbarschaft');
  assert.equal(alsArt('# Café\n\nArt: Plan · 1.1.2026', 'Arbeitsauftrag').title, 'Arbeitsauftrag Café');
  assert.equal(parseForm(alsArt('# Café\n\nArt: Plan · 1.1.2026', 'Erfolgsbericht').text).abschnitte.length, 5);
  assert.throws(() => alsArt('# Nichts', 'Plan'), /aufbau/);
});

test('Kopfzeile für Word: Fassung und Datum, „Vorläufig“ solange Annahmen oder Quellen offen sind', () => {
  const kopf = ausgabeKopf(analyse(), {fassung: 7, datum: new Date(2026, 11, 15)});
  assert.deepEqual(kopf, {fassung: 'Fassung 7 · 15.12.2026', vorlaeufig: 'Vorläufig: 2 Annahmen offen'});
  assert.deepEqual(offenes(analyse()), {annahmen: 2, quellen: 0, pruefen: 0});
  assert.equal(ausgabeKopf(analyse(), {fassung: 1, datum: new Date(2026, 0, 2)}).fassung, 'Fassung 1 · 02.01.2026');
  const ohneGeld = alleBestaetigen(analyse()).text;
  const fertig = bestaetigen(ohneGeld, annahmenGruppen(hinweise(ohneGeld)).einzeln.map(eins => eins.stelle)).text;
  assert.equal(ausgabeKopf(fertig, {fassung: 8, datum: new Date(2026, 11, 15)}).vorlaeufig, '', 'nichts offen: keine Zeile');
  const quellen = analyse().replace('## Grafiken', '- Es kostet 9,50 €.\n- Es kostet 7,50 €.\n\n## Grafiken');
  assert.match(ausgabeKopf(quellen, {fassung: 2}).vorlaeufig, /^Vorläufig: 2 Annahmen offen, 2 Quellen fehlen$/);
  assert.equal(ausgabeKopf('# Einkauf\n\nBrot', {fassung: 3}), null, 'Dokumente ohne den Aufbau behalten ihre Ausgabe');
});

// ---------------------------------------------------------------- Bauteil B: Hinweise aus Daten

const feld = (a, s, w, mehr = {}) => ({a: `a-${a}`, s: `s-${s}`, k: 'beleg', w, von: 'chat', quelle: 'Karte', abruf: '2026-12-12',
  url: `https://${a === 'lindn' ? 'lindner' : a}.example/karte`, ...mehr});
const DATEN = (felder, mehr = {}) => ({
  projekt: 'p1', heute: new Date(2026, 11, 15), ansichten: {},
  vergleich: {
    anbieter: [{key: 'a-lindn', name: 'Café Lindner'}, {key: 'a-sonne', name: 'Café Sonne'}],
    spalten: [{key: 's-fruhs', name: 'Kleines Frühstück', bezug: 'Werktag'}, {key: 's-wocht', name: 'Wochenende'}, {key: 's-kaen', name: 'Kännchen'}],
    felder,
  },
  ...mehr,
});
const stelleMit = (zeile, link) => analyse().replace(`${ZAHLEN}\n\n${QUELLE}`, `${zeile}\n\n${link}`);
const LINDNER = '[Quelle: lindner\\.example · Karte · abgerufen 12\\.12\\.2026](https://lindner.example/karte)';
const datenBeleg = () => DATEN([feld('lindn', 'fruhs', '9,50 €', {url: 'https://lindner.example/karte'}), feld('lindn', 'wocht', '6,50 €',
  {url: 'https://lindner.example/karte'}), feld('sonne', 'fruhs', '7,20 €', {url: 'https://sonne.example/karte'})]);
const arten = (text, daten) => hinweise(text, daten).map(eins => eins.art).filter(art => art !== 'annahme-offen');

test('Zahlen: nur € , % und Dezimalkomma werden geprüft; Datum und Tausenderpunkt sind keine Kommazahl', () => {
  assert.deepEqual(zahlen('Preis 9,50 € und 12 % mehr, 1.200,50 EUR, Stand 12.12.2026, 40 Gäste').map(eins => [eins.wert, eins.einheit, eins.prueft]),
    [['9.5', '€', true], ['12', '%', true], ['1200.5', '€', true], ['12', '', false], ['40', '', false]]);
  assert.equal(zahlen('9,5 €')[0].wert, zahlen('9,50 €')[0].wert, '9,5 und 9,50 sind dieselbe Zahl');
  assert.equal(standTag('gültig bis 3/2025'), Date.UTC(2025, 2, 31));
  assert.equal(standTag('Stand 12.3.2026'), Date.UTC(2026, 2, 12));
  assert.equal(standTag('Preise 2025'), Date.UTC(2025, 11, 31));
  assert.equal(standTag('Karte'), null);
});

test('Hinweise aus Daten: stimmt alles, gibt es keinen; ohne Daten bleibt die Liste die aus dem Text', () => {
  const text = stelleMit('Café Lindner: Kleines Frühstück 9,50 €.', LINDNER);
  assert.deepEqual(arten(text, datenBeleg()), []);
  assert.deepEqual(hinweise(text), hinweise(text, null));
  // Die Stelle der ersten Analyse (Lindner 6,50 €, Sonne 7,20 €, Link auf den ganzen Vergleich) stimmt gegen die Daten.
  assert.deepEqual(arten(analyse(), datenBeleg()), []);
});

test('Zahl passt nicht zur Quelle: 6,50 beim falschen Angebot (dort 9,50)', () => {
  const eins = DATEN([feld('lindn', 'fruhs', '9,50 €')]);
  const falsch = hinweise(stelleMit('Café Lindner: Kleines Frühstück 6,50 €.', LINDNER), eins).filter(h => h.art !== 'annahme-offen');
  assert.deepEqual(falsch.map(h => h.art), ['zahl-passt-nicht']);
  assert.equal(falsch[0].satz, 'Bei „Café Lindner: Kleines Frühstück 6,50 €.“ passt 6,50 € nicht zur Quelle (dort: 9,50 €).');
  assert.deepEqual(falsch[0].stelle, {zeile: falsch[0].stelle.zeile, text: 'Café Lindner: Kleines Frühstück 6,50 €.'});
  // Dieselbe Seite hat auch das Wochenende mit 6,50 €: der Satz nennt das Frühstück, also gilt 9,50 €.
  const beide = datenBeleg();
  assert.deepEqual(arten(stelleMit('Café Lindner: Kleines Frühstück 6,50 €.', LINDNER), beide), ['zahl-passt-nicht']);
  assert.deepEqual(arten(stelleMit('Café Lindner: Wochenende 6,50 €.', LINDNER), beide), []);
  // Auch die Zahl am Feld selbst (Anker auf genau dieses Feld) zählt.
  const anker = '[Quelle: Karte](#ansicht-p1-vergleich.z-lindn-fruhs)';
  assert.deepEqual(arten(stelleMit('Café Lindner: Kleines Frühstück 6,50 €.', anker), beide), ['zahl-passt-nicht']);
  assert.deepEqual(arten(stelleMit('Café Lindner: Kleines Frühstück 9,50 €.', anker), beide), []);
  // Ein Anker aus einem anderen Vorhaben oder ein unbekannter Link prüft nichts.
  assert.deepEqual(arten(stelleMit('Preis 1,00 €.', '[Quelle: x](#ansicht-fremd-vergleich.z-lindn-fruhs)'), beide), []);
  assert.deepEqual(arten(stelleMit('Preis 1,00 €.', '[Quelle: x](https://unbekannt.example/a)'), beide), []);
  // Eine Ableitung (nicht veraltet) darf die Zahl sein, eine veraltete nicht.
  const rechnung = DATEN([feld('lindn', 'fruhs', '9,50 €'), feld('lindn', 'wocht', '6,50 €'),
    {a: 'a-lindn', s: 's-kaen', k: 'ableitung', w: '3,00 €', von: 'chat', rechnung: {art: 'differenz', aus: ['z-lindn-fruhs', 'z-lindn-wocht']}}]);
  const drei = 'Café Lindner: Unterschied 3,00 €.';
  assert.deepEqual(arten(stelleMit(drei, LINDNER), rechnung), []);
  rechnung.vergleich.felder[2].veraltet = true;
  assert.deepEqual(arten(stelleMit(drei, LINDNER), rechnung), ['zahl-passt-nicht']);
});

test('Zahl hat sich geändert: die Quelle ist neuer als die Quellenzeile; sonst passt sie einfach nicht', () => {
  const daten = DATEN([feld('lindn', 'fruhs', '9,50 €', {abruf: '2026-12-12'})]);
  const alt = '[Quelle: lindner\\.example · Karte · abgerufen 1\\.12\\.2026](https://lindner.example/karte)';
  const geaendert = hinweise(stelleMit('Café Lindner: Kleines Frühstück 8,50 €.', alt), daten).filter(h => h.art !== 'annahme-offen');
  assert.deepEqual(geaendert.map(h => h.art), ['zahl-geaendert']);
  assert.match(geaendert[0].satz, /hat sich die Zahl geändert: 8,50 € stand in der Quelle, jetzt 9,50 €/);
  assert.equal(geaendert[0].aktualisieren, undefined, 'ein Feld lässt sich nicht aus einer Ansicht erneuern');
  assert.deepEqual(arten(stelleMit('Café Lindner: Kleines Frühstück 8,50 €.', LINDNER), daten), ['zahl-passt-nicht'], 'gleicher Tag: nicht geändert, falsch');
});

test('Quelle über ein Jahr alt, Quellen widersprechen sich, Wert ohne Quelle', () => {
  const text = stelleMit('Café Lindner: Kleines Frühstück 9,50 €.', LINDNER);
  assert.deepEqual(arten(text, DATEN([feld('lindn', 'fruhs', '9,50 €', {abruf: '2025-12-14'})])), ['quelle-alt']);
  assert.deepEqual(arten(text, DATEN([feld('lindn', 'fruhs', '9,50 €', {abruf: '2025-12-15'})])), [], 'genau ein Jahr ist noch nicht darüber');
  assert.deepEqual(arten(text, DATEN([feld('lindn', 'fruhs', '9,50 €', {stand: 'gültig bis 3/2025'})])), ['quelle-alt'], 'auch der Stand der Seite zählt');
  assert.deepEqual(arten(text, DATEN([feld('lindn', 'fruhs', '9,50 €', {stand: 'gültig bis 3/2026'})])), []);
  const zwei = feld('lindn', 'fruhs', '', {k: 'offen', g: 'widerspruch', alt: [{w: '9,50 €', abruf: '2026-12-12'}, {w: '8,90 €', abruf: '2026-12-12'}]});
  assert.deepEqual(arten(text, DATEN([zwei])), ['quellen-widersprechen']);
  assert.deepEqual(arten(text, DATEN([feld('lindn', 'fruhs', '9,50 €', {k: 'ohne', url: 'https://lindner.example/karte'})])), ['quelle-fehlt']);
  // Auf einen ganzen Vergleich ohne Namen zeigt der Link: nur die Felder mit der Zahl sprechen mit.
  const breit = stelleMit('Preise 9,50 € und 7,20 €.', '[Quelle: Vergleich](#ansicht-p1-vergleich)');
  assert.deepEqual(arten(breit, DATEN([feld('lindn', 'fruhs', '9,50 €'), feld('sonne', 'fruhs', '7,20 €'),
    feld('sonne', 'wocht', '5,00 €', {abruf: '2024-01-01'})])), []);
  assert.deepEqual(arten(breit, DATEN([feld('lindn', 'fruhs', '9,50 €', {abruf: '2024-01-01'}), feld('sonne', 'fruhs', '7,20 €')])), ['quelle-alt']);
});

test('gemerkte Ansicht: eine neue Zahl nennt „war … jetzt …“ und bietet das Übernehmen, nur bei einer Zahlenzeile mit einer Zahl', () => {
  const link = '[Quelle: Umsatz vormittags · kasse\\.csv · Stand 8\\.1\\.2026](#ansicht-p1-c6ed70f6)';
  const text = stelleMit('Umsatz vormittags 4.230,50 €.', link);
  const frueher = {vorher: '4.230,50 €', vorherKurz: 'Umsatz vormittags 4.230,50 €.'};
  const daten = ansicht => DATEN([], {ansichten: {c6ed70f6: {...frueher, ...ansicht}}});
  assert.deepEqual(arten(text, daten({kurz: 'Umsatz vormittags 4.230,50 €', stand: '2026-01-08T10:00:00Z'})), []);
  const neuer = hinweise(text, daten({kurz: 'Umsatz vormittags 5.100,00 €', stand: '2026-02-01T10:00:00Z'})).filter(h => h.art !== 'annahme-offen');
  assert.deepEqual(neuer.map(h => h.art), ['zahl-geaendert']);
  assert.deepEqual(neuer[0].aktualisieren, {kachel: 'c6ed70f6'});
  assert.equal(neuer[0].satz, 'Umsatz vormittags: war 4.230,50 €, jetzt 5.100,00 €');
  assert.deepEqual([neuer[0].vorher, neuer[0].jetzt], ['4.230,50 €', '5.100,00 €']);
  // Steht vor der Zahl nichts („17,50 € · Mo …“), nennt die Quellenzeile den Titel der Ansicht; fehlt auch der, steht kein Name da.
  const ohneName = hinweise(stelleMit('4.230,50 € · Mo 7.12.–Di 8.12.2026.', link), daten({kurz: '5.100,00 €', stand: '2026-02-01T10:00:00Z',
    vorherKurz: '4.230,50 € · Mo 7.12.–Di 8.12.2026.'}))
    .find(h => h.art === 'zahl-geaendert');
  assert.equal(ohneName.satz, 'Umsatz vormittags: war 4.230,50 €, jetzt 5.100,00 €');
  const kahl = hinweise(stelleMit('4.230,50 €.', '[Stand 8\\.1\\.2026](#ansicht-p1-c6ed70f6)'), daten({kurz: '5.100,00 €', stand: '2026-02-01T10:00:00Z',
    vorherKurz: '4.230,50 €.'}))
    .find(h => h.art === 'zahl-geaendert');
  assert.equal(kahl.satz, 'War 4.230,50 €, jetzt 5.100,00 €');
  const gleich = hinweise(text, daten({kurz: 'Umsatz vormittags 5.100,00 €', stand: '2026-01-08T10:00:00Z', vorherKurz: undefined}))
    .filter(h => h.art !== 'annahme-offen');
  assert.deepEqual(gleich.map(h => h.art), ['zahl-passt-nicht']);
  assert.equal(gleich[0].aktualisieren, undefined, 'stimmte die Zahl nie, gibt es nichts zu übernehmen: nur „Zur Stelle“');
  assert.deepEqual(arten(text, daten({kurz: 'Umsatz vormittags 4.230,50 €', stand: '2024-01-08T10:00:00Z'})), ['quelle-alt']);
  // Zwei Absätze vor der Quellenzeile, mehrere Zahlen in der Stelle oder in der Ansicht: nichts wird geraten, nur „Zur Stelle“.
  const zwei = stelleMit('Einleitung.\n\nUmsatz vormittags 4.230,50 €.', link);
  assert.equal(hinweise(zwei, daten({kurz: 'Umsatz vormittags 5.100,00 €', stand: '2026-02-01T10:00:00Z'})).find(h => h.art === 'zahl-geaendert')?.aktualisieren, undefined);
  const mehrere = hinweise(stelleMit('Umsatz vormittags 4.230,50 €, Trinkgeld 12,50 €.', link),
    daten({kurz: 'Umsatz vormittags 5.100,00 €', stand: '2026-02-01T10:00:00Z'})).find(h => h.art === 'zahl-geaendert');
  assert.equal(mehrere.aktualisieren, undefined);
  assert.equal(mehrere.vorher, undefined);
  const zweiJetzt = hinweise(text, daten({kurz: 'Umsatz vormittags 5.100,00 € · Trinkgeld 12,50 €', stand: '2026-02-01T10:00:00Z'}))
    .find(h => h.art === 'zahl-geaendert');
  assert.equal(zweiJetzt.aktualisieren, undefined, 'die Ansicht nennt zwei Zahlen: es gibt kein einzelnes „jetzt“');
});

test('Übernehmen nur bei der unveränderten eingefügten Zeile mit der früheren Gesamtzahl; eigene Sätze und Teilwerte bleiben', () => {
  const link = '[Quelle: Umsatz · kasse\\.csv · Stand 8\\.1\\.2026](#ansicht-p1-c6ed70f6)';
  const ansicht = {kurz: '41.200,00 € · 1.–28.2.2026', stand: '2026-02-01T10:00:00Z', vorher: '38.900,00 €', vorherKurz: '38.900,00 € · 1.–31.1.2026'};
  const geaendert = (zeile, mehr = {}) => hinweise(stelleMit(zeile, link), DATEN([], {ansichten: {c6ed70f6: {...ansicht, ...mehr}}}))
    .filter(h => h.art === 'zahl-geaendert');
  // Die Zeile, so wie MyAI sie eingefügt hat (Markdown-Zeichen geschützt): „war …, jetzt …“ mit „Übernehmen“.
  const standard = geaendert('38\\.900,00 € · 1\\.–31\\.1\\.2026');
  assert.equal(standard.length, 1);
  assert.deepEqual(standard[0].aktualisieren, {kachel: 'c6ed70f6'});
  assert.deepEqual([standard[0].vorher, standard[0].jetzt], ['38.900,00 €', '41.200,00 €']);
  // Eigene Sätze und Teilwerte: nur der Hinweis mit „Zur Stelle“, ohne eine neue Zahl zu behaupten.
  for (const eigen of ['Umsatz im Januar 38\\.900,00 €\\. Das lag am neuen Brunch\\.', 'Der Montag brachte 5\\.200,00 €', 'Ziel für Februar: 45\\.000 €',
    '38\\.900,00 € · 1\\.–31\\.1\\.2026 und mehr']) {
    const hin = geaendert(eigen);
    assert.equal(hin.length, 1, eigen);
    assert.equal(hin[0].aktualisieren, undefined, eigen);
    assert.equal(hin[0].vorher, undefined, eigen);
    assert.ok(!hin[0].satz.includes('41.200'), `„${hin[0].satz}“ nennt keine neue Zahl`);
  }
  // Auch die richtige Zeile mit einer Zahl, die nicht die frühere Gesamtzahl ist, oder ohne Angabe der früheren Zeile.
  assert.equal(geaendert('38\\.900,00 € · 1\\.–31\\.1\\.2026', {vorher: '37.000,00 €'})[0].aktualisieren, undefined);
  assert.equal(geaendert('38\\.900,00 € · 1\\.–31\\.1\\.2026', {vorher: undefined, vorherKurz: undefined})[0].aktualisieren, undefined);
  // Am selben Tag wie die Quellenzeile (Bericht und neue Datei): mit der passenden früheren Zeile ist es eine Änderung mit „Übernehmen“,
  // sonst weiter „passt nicht zur Quelle“ ohne Knopf.
  const selbenTag = (zeile, mehr = {}) => hinweise(stelleMit(zeile, link), DATEN([], {ansichten: {c6ed70f6: {...ansicht, stand: '2026-01-08T10:00:00Z', ...mehr}}}))
    .filter(h => h.art === 'zahl-geaendert' || h.art === 'zahl-passt-nicht');
  const gleich = selbenTag('38\\.900,00 € · 1\\.–31\\.1\\.2026');
  assert.deepEqual(gleich.map(h => h.art), ['zahl-geaendert']);
  assert.deepEqual([gleich[0].aktualisieren, gleich[0].vorher, gleich[0].jetzt], [{kachel: 'c6ed70f6'}, '38.900,00 €', '41.200,00 €']);
  for (const [zeile, mehr] of [['38\\.900,00 € · 1\\.–31\\.1\\.2026', {vorherKurz: undefined}], ['38\\.900,00 € · 1\\.–31\\.1\\.2026', {vorherKurz: '38.900,00 € · 1.–30.1.2026'}],
    ['Der Montag brachte 5\\.200,00 €', {}]]) {
    const hin = selbenTag(zeile, mehr);
    assert.deepEqual(hin.map(h => h.art), ['zahl-passt-nicht'], zeile);
    assert.equal(hin[0].aktualisieren, undefined, zeile);
  }
  // Der ältere Weg: eine Zahl, die nie stimmte (kein neuerer Stand), bietet kein „Übernehmen“.
  const nieGestimmt = hinweise(stelleMit('38\\.900,00 € · 1\\.–31\\.1\\.2026', link), DATEN([], {ansichten: {c6ed70f6: {...ansicht, stand: '2026-01-02T10:00:00Z', vorherKurz: undefined}}}));
  assert.deepEqual(nieGestimmt.filter(h => h.art === 'zahl-passt-nicht').map(h => h.aktualisieren), [undefined]);
});

test('dieselbe Ansicht an zwei Stellen: je Stelle ein Hinweis, mit der eigenen Zeile', () => {
  const link = '[Quelle: Umsatz Montag · kasse\\.csv · Stand 8\\.1\\.2026](#ansicht-p1-c6ed70f6)';
  const text = analyse().replace(`${BILD}\n\n${ZAHLEN}\n\n${QUELLE}`, `Umsatz Montag 38.900,00 €.\n\n${link}\n\nUmsatz Montag 38.900,00 €.\n\n${link}`);
  const daten = DATEN([], {ansichten: {c6ed70f6: {kurz: 'Umsatz Montag 41.200,00 €', stand: '2026-02-01T10:00:00Z', vorher: '38.900,00 €',
    vorherKurz: 'Umsatz Montag 38.900,00 €.'}}});
  const geaendert = hinweise(text, daten).filter(h => h.art === 'zahl-geaendert');
  assert.equal(geaendert.length, 2);
  assert.equal(new Set(geaendert.map(h => h.stelle.zeile)).size, 2);
  assert.deepEqual(geaendert.map(h => h.satz), Array(2).fill('Umsatz Montag: war 38.900,00 €, jetzt 41.200,00 €'));
  assert.ok(geaendert.every(h => h.aktualisieren?.kachel === 'c6ed70f6'));
});

test('belegBedarf: was die Seite lesen muss', () => {
  assert.equal(belegBedarf('# Notiz\n\nhttps://x.example'), null, 'ohne den Aufbau gibt es nichts zu lesen');
  assert.equal(belegBedarf(vorlage('Analyse').text), null);
  assert.deepEqual(belegBedarf(stelleMit('Preis 9,50 €.', LINDNER)), {vergleich: true, kacheln: []});
  assert.deepEqual(belegBedarf(stelleMit('Preis 9,50 €.', '[Quelle: x](#ansicht-p1-c6ed70f6)')), {vergleich: false, kacheln: ['c6ed70f6']});
  assert.equal(belegBedarf(stelleMit('Preis 9,50 €.', '[Quelle: x](#ansicht-p1-aktion)')), null, 'die Aktion hat keine behaltene Ansicht zu lesen');
});

test('Anker: nur die feste Form (Kachel mit acht Ziffern, Aktion oder Vergleich, optional ein Feld)', () => {
  assert.deepEqual(parseAnker('#ansicht-p1-c6ed70f6'), {projectId: 'p1', kachel: 'c6ed70f6', feld: ''});
  assert.deepEqual(parseAnker('#ansicht-p1-vergleich'), {projectId: 'p1', kachel: 'vergleich', feld: ''});
  assert.deepEqual(parseAnker('#ansicht-p1-aktion'), {projectId: 'p1', kachel: 'aktion', feld: ''});
  assert.deepEqual(parseAnker('#ansicht-3f2b-4c11-vergleich.z-abcde-fgh23'), {projectId: '3f2b-4c11', kachel: 'vergleich', feld: 'z-abcde-fgh23'});
  for (const fremd of ['', null, 42, '#ansicht-p1-alle', '#ansicht-p1-auftritte', '#ansicht-p1-Vergleich', '#ansicht-p1-vergleich.', '#ansicht-p1-vergleich.z-abcd-fgh23',
    '#ansicht-p1-vergleich.z-ABCDE-fgh23', '#ansicht-p1-vergleich.z-abcde-fgh23x', '#ansicht-p1-vergleich.x', '#ansicht-p1-c6ed70f6.z-abcde-fgh23',
    '#ansicht-p1-vergleich.z-abcde-fgh23.z-abcde-fgh23', '#ansicht-p1-vergleich/../x', 'javascript:alert(1)', 'https://x.example/#ansicht-p1-vergleich',
    '#ansicht--vergleich']) {
    assert.equal(parseAnker(fremd), null, String(fremd));
  }
});

test('Diese Stelle aktualisieren: ersetzt genau die Absätze einer Stelle, alles andere bleibt', () => {
  const text = analyse();
  const dort = parseForm(text).stellen[0];
  const ziel = {zeile: dort.zeile, text: dort.erste, href: dort.quelle.href};
  const neu = ersetzeStelle(text, ziel, ['![Neu](/api/upload/cccccccccccccccccccccccccccccccc.png)', 'Café Lindner: 9,50 €.', '[Quelle: neu](#ansicht-p1-vergleich)']);
  assert.equal(neu.anzahl, 1);
  assert.ok(neu.text.includes('Café Lindner: 9,50 €.\n\n[Quelle: neu](#ansicht-p1-vergleich)'));
  assert.ok(!neu.text.includes(ZAHLEN));
  assert.equal(neu.text.replace(/!\[Neu\][^]*?\[Quelle: neu\]\(#ansicht-p1-vergleich\)/, `${BILD}\n\n${ZAHLEN}\n\n${QUELLE}`), text, 'alles außerhalb der Stelle bleibt');
  // Hat sich das Dokument bewegt, wird die Stelle an ihrer Quellenzeile gefunden; fehlt sie, bleibt alles.
  assert.equal(ersetzeStelle(`Neue Zeile\n\n${text}`, ziel, ['x']).anzahl, 1);
  assert.equal(ersetzeStelle(text, {...ziel, text: 'Etwas anderes'}, ['x']).text, text);
  assert.equal(ersetzeStelle(text, ziel, []).anzahl, 0);
});

test('Diese Stelle aktualisieren: gleicher Text an anderer Stelle, andere Adresse oder ein ergänzter Absatz ersetzt nichts', () => {
  const quelleA = '[Quelle: Umsatz · kasse\\.csv · Stand 8\\.1\\.2026](#ansicht-p1-aaaaaaaa)';
  const quelleB = '[Quelle: Umsatz · kasse\\.csv · Stand 8\\.1\\.2026](#ansicht-p1-bbbbbbbb)';
  const zeile = '38\\.900,00 €';
  const mit = (...teile) => analyse().replace(`${BILD}\n\n${ZAHLEN}\n\n${QUELLE}`, teile.join('\n\n'));
  const ziel = {zeile: parseForm(mit(zeile, quelleA)).stellen[0].zeile, text: '38.900,00 €', href: '#ansicht-p1-aaaaaaaa'};
  const neu = ['41\\.200,00 €', quelleA];
  assert.equal(ersetzeStelle(mit(zeile, quelleA), ziel, neu).anzahl, 1, 'so wie sie war');
  // An der Zeile steht inzwischen die Stelle einer anderen Ansicht mit demselben Text: sie bleibt, wie sie ist.
  const andere = mit(zeile, quelleB);
  assert.equal(ersetzeStelle(andere, ziel, neu).text, andere);
  assert.equal(ersetzeStelle(andere, ziel, neu).anzahl, 0);
  // Ein inzwischen ergänzter Absatz zwischen Zahlenzeile und Quellenzeile wird nicht mit gelöscht.
  const ergaenzt = mit(zeile, 'Das lag am neuen Brunch.', quelleA);
  assert.equal(ersetzeStelle(ergaenzt, ziel, neu).text, ergaenzt);
  // Die Stelle ist verrutscht und es gibt zwei mit demselben Text und derselben Adresse: nicht eindeutig, also nichts.
  const doppelt = mit(zeile, quelleA, zeile, quelleA);
  assert.equal(ersetzeStelle(doppelt, {...ziel, zeile: 99}, neu).anzahl, 0);
  assert.equal(ersetzeStelle(doppelt, ziel, neu).anzahl, 1, 'an ihrer Zeile ist sie eindeutig');
  assert.equal(ersetzeStelle(`Neue Zeile\n\n${mit(zeile, quelleA)}`, {...ziel, zeile: 99}, neu).anzahl, 1, 'verrutscht, aber die einzige');
});

test('„Vorläufig“ zählt auch die Hinweise aus Daten, mit derselben Sammelfunktion wie das Blatt', () => {
  const text = stelleMit('Café Lindner: Kleines Frühstück 9,50 €.', LINDNER);
  const zwei = feld('lindn', 'fruhs', '', {k: 'offen', g: 'widerspruch', alt: [{w: '9,50 €', abruf: '2026-12-12'}, {w: '8,90 €', abruf: '2026-12-12'}]});
  const alt = feld('lindn', 'fruhs', '9,50 €', {abruf: '2025-01-02'});
  const stand = {fassung: 3, datum: new Date(2026, 11, 15)};
  assert.equal(ausgabeKopf(text, stand).vorlaeufig, 'Vorläufig: 2 Annahmen offen', 'ohne Daten nur aus dem Text');
  assert.equal(ausgabeKopf(text, {...stand, daten: DATEN([zwei])}).vorlaeufig, 'Vorläufig: 2 Annahmen offen, 1 Hinweis zu prüfen');
  assert.equal(ausgabeKopf(text, {...stand, daten: DATEN([alt])}).vorlaeufig, 'Vorläufig: 2 Annahmen offen, 1 Hinweis zu prüfen');
  assert.deepEqual(offenes(text, DATEN([zwei])), {annahmen: 2, quellen: 0, pruefen: 1});
  const fertig = alleBestaetigen(text).text.replace('- [ ] Der Einkauf kostet 400 € mehr', '- [x] Der Einkauf kostet 400 € mehr');
  assert.equal(ausgabeKopf(fertig, {...stand, daten: DATEN([zwei])}).vorlaeufig, 'Vorläufig: 1 Hinweis zu prüfen', 'ein Widerspruch macht es allein vorläufig');
  assert.equal(ausgabeKopf(fertig, {...stand, daten: DATEN([feld('lindn', 'fruhs', '9,50 €')])}).vorlaeufig, '', 'stimmt alles, ist es endgültig');
});

test('„Kopie anlegen“ heißt im selben Vorhaben „Plan Plakate (2)“, dann (3), und Namen anderer Vorhaben zählen nicht', () => {
  assert.equal(kopieTitel('Plan Plakate', ['Plan Plakate']), 'Plan Plakate (2)');
  assert.equal(kopieTitel('Plan Plakate (2)', ['Plan Plakate', 'Plan Plakate (2)']), 'Plan Plakate (3)');
  assert.equal(kopieTitel('Plan Plakate', ['Plan Plakate', 'Plan Plakate (2)', 'Plan Plakate (3)']), 'Plan Plakate (4)');
  assert.equal(kopieTitel('Plan Plakate', []), 'Plan Plakate', 'ohne Vergleichsnamen bleibt der Name');
  assert.equal(kopieTitel('', ['Ohne Titel']), 'Ohne Titel (2)');
});
