// Paket 14c: die Antwort über der Tabelle (myai/web/js/myaiTablesAnswer.js). Die Seite rechnet nichts: sie macht
// aus dem fertigen Ergebnis die Grafikdaten, setzt und entfernt Marken und zeigt nur die neueste Antwort (G5).
import assert from 'node:assert/strict';
import test from 'node:test';

import { antwort, dokument, grafikDaten, mitMarke, ohneMarke } from '../myai/web/js/myaiTablesAnswer.js?v=20261221v1';

const LESART = 'a'.repeat(64);
const vor12 = {col: 4, op: 'bereich', teil: 'minute', bis: 720};
const ergebnis = {
  titel: 'Umsatz nach Wochentag · Dezember 2026',
  auswahl_id: 'b'.repeat(64),
  gesamt: {text: '22,50 €', wert: [2250, 1]},
  grafik: 'saeule',
  gruppen: [
    {schluessel: ['1'], name: 'Montag', kurz: 'Mo', teil: false, anzahl: 3, text: '10,00 €', wert: [1000, 1]},
    {schluessel: ['2'], name: 'Dienstag', kurz: 'Di', teil: false, anzahl: 2, text: '12,50 €', wert: [1250, 1]},
    {schluessel: ['3'], name: 'Mittwoch', kurz: 'Mi', teil: false, anzahl: 0, text: 'keine Daten'},
  ],
  achse: {striche: [{wert: [0, 1], text: '0 €'}, {wert: [500, 1], text: '5 €'}, {wert: [1000, 1], text: '10 €'},
    {wert: [1500, 1], text: '15 €'}]},
  marken: [],
  zeile: '5 Buchungen · 4 Bons · 22,50 €',
  kurz: '22,50 € · Mo 7.12.–Di 8.12.2026 · vor 12 Uhr · Mittwoch 9.12. fehlen Daten',
  rechenweg: ['Summe der Spalte „Positionsbetrag“ über 5 Buchungen.'],
};

test('the chart gets the finished numbers, a gap for a missing day and the goal as a line', () => {
  const daten = grafikDaten({...ergebnis, ziel: {wert: [1200, 1], text: 'Ziel 12,00 €'}});
  assert.deepEqual(daten.punkte, [
    {name: 'Montag', kurz: 'Mo', wert: 1000, hell: false},
    {name: 'Dienstag', kurz: 'Di', wert: 1250, hell: false},
    {name: 'Mittwoch', kurz: 'Mi', wert: null, hell: false},
  ]);
  assert.deepEqual(daten.achse.map(strich => strich.text), ['0 €', '5 €', '10 €', '15 €']);
  assert.deepEqual(daten.linien, [{text: 'Ziel 12,00 €', werte: 1200}]);
  assert.equal(daten.titel, 'Umsatz nach Wochentag · Dezember 2026: 22,50 €');
  assert.equal(grafikDaten({...ergebnis, grafik: 'tabelle'}), null, 'MyAI zeigt die Zahlen als Tabelle');
  const vorjahr = grafikDaten({...ergebnis, gruppen: ergebnis.gruppen.map((gruppe, index) => (index === 1
    ? {...gruppe, vorjahr: [900, 1]} : gruppe))});
  assert.deepEqual(vorjahr.linien, [{text: 'Vorjahr', werte: [null, 900, null]}]);
});

test('a monthly course keeps a missing month as a gap, with its unit, goal and last year, also in the document', () => {
  const monat = (schluessel, kurz, text, wert, mehr) => ({schluessel: [schluessel], name: kurz, kurz, teil: false,
    anzahl: 1, text, wert: [wert, 1], ...mehr});
  const verlauf = {...ergebnis, titel: 'Besucher im Verlauf · 2026', grafik: 'linie',
    gesamt: {text: '5.200 Besucher', wert: [5200, 1]},
    gruppen: [monat('2026-01', 'Jan', '2.000 Besucher', 2000, {vorjahr: [1800, 1], vorjahr_text: '1.800 Besucher'}),
      {schluessel: ['2026-02'], name: 'Februar 2026', kurz: 'Feb', teil: false, anzahl: 0, grund: 'keine Daten',
        text: 'keine Daten'},
      monat('2026-03', 'Mär', '3.200 Besucher', 3200, {vorjahr: [2900, 1], vorjahr_text: '2.900 Besucher (ab 7.)'})],
    achse: {striche: [{wert: [0, 1], text: '0'}, {wert: [2000, 1], text: '2.000'}, {wert: [4000, 1], text: '4.000'}]},
    ziel: {wert: [3000, 1], text: 'Ziel 3.000 Besucher'}, quelle: {name: 'besucher.csv'},
    kurz: '5.200 Besucher · Do 1.1.–Di 31.3.2026 · Februar 2026 fehlen Daten'};
  const daten = grafikDaten(verlauf);
  assert.deepEqual(daten.punkte.map(punkt => punkt.wert), [2000, null, 3200], 'Februar ist eine Lücke, keine 0');
  assert.deepEqual(daten.linien, [{text: 'Ziel 3.000 Besucher', werte: 3000},
    {text: 'Vorjahr', werte: [1800, null, 2900]}]);
  assert.equal(daten.titel, 'Besucher im Verlauf · 2026: 5.200 Besucher');
  const seite = dokument({...verlauf, stand: Date.UTC(2026, 3, 8, 10, 0) * 1000}, {titel: 'Besucher', kachel: 'ab12cd34'});
  assert.deepEqual(seite.lines, [verlauf.kurz]);
  assert.deepEqual(seite.chart, daten);
});

test('a mark replaces one on the same column and part, ✕ removes it', () => {
  const auswahl = {v: 1, zeilen: ['data'], gruppen: [{col: 2, teil: 'wochentag'}]};
  const mit = mitMarke(auswahl, vor12);
  assert.deepEqual(mit.filter, [vor12]);
  const acht = {...vor12, von: 480};
  assert.deepEqual(mitMarke(mit, acht).filter, [acht]);
  const mitte = {col: 1, op: 'eins', teil: 'text', texte: ['Mitte']};
  assert.deepEqual(mitMarke(mit, mitte).filter, [vor12, mitte]);
  assert.deepEqual(ohneMarke(mitMarke(mit, mitte), 0).filter, [mitte]);
  assert.deepEqual(ohneMarke(mit, 0), auswahl, 'ohne Filter fällt die Liste weg');
});

// ---------------------------------------------------------------- Ein kleines DOM für die Antwort

class Knoten {
  constructor(tag) {
    Object.assign(this, {tagName: tag, children: [], dataset: {}, attrs: {}, listeners: {}, textContent: '',
      className: '', isConnected: true});
  }
  append(...knoten) { this.children.push(...knoten.map(item => (typeof item === 'string' ? Object.assign(new Knoten('#text'), {textContent: item}) : item))); }
  replaceChildren(...knoten) { this.children = []; this.append(...knoten); }
  setAttribute(name, wert) { this.attrs[name] = wert; }
  addEventListener(art, tun) { this.listeners[art] = tun; }
  click() { return this.listeners.click?.({stopPropagation() {}}); }
  set innerHTML(_wert) {}
  createTBody() { const k = new Knoten('tbody'); this.append(k); return k; }
  insertRow() { const k = new Knoten('tr'); this.append(k); return k; }
  insertCell() { const k = new Knoten('td'); this.append(k); return k; }
  finden(passt) {
    if (passt(this)) return this;
    for (const kind of this.children) {
      const gefunden = kind.finden(passt);
      if (gefunden) return gefunden;
    }
    return null;
  }
  get text() { return this.textContent + this.children.map(kind => kind.text).join(' '); }
}

test('five quick mark changes with a slow first answer show the last choice (G5)', async () => {
  globalThis.document = {createElement: tag => new Knoten(tag)};
  try {
    const wochentage = ['Mo', 'Di', 'Mi', 'Do', 'Fr'];
    const angebote = [{col: 2, teil: 'wochentag', name: 'Wochentag', andere: 'Andere …', beispiel: 'Mo–Fr',
      wahl: wochentage.map((tag, index) => ({text: tag, filter: {col: 2, op: 'eins', teil: 'wochentag',
        zahlen: [index + 1]}}))}];
    const vorschlag = {schluessel: 'wochentag', titel: 'Umsatz nach Wochentag',
      auswahl: {v: 1, zeilen: ['data'], gruppen: [{col: 2, teil: 'wochentag'}]},
      rechnung: {art: 'summe', je: 'buchung', wert: {col: 7}}, darstellung: {art: 'tabelle'}};
    const gefragt = [];
    let langsam = null;
    const run = async (befehl, eingabe) => {
      if (befehl === 'vorschlag') return {lesart: LESART, vorschlaege: [vorschlag], angebote};
      gefragt.push(eingabe);
      const filter = eingabe.auswahl.filter || [];
      const fertig = {
        ergebnis: {...ergebnis, grafik: 'tabelle', titel: `Umsatz ${filter.map(f => wochentage[f.zahlen[0] - 1]).join('')}`,
          marken: filter.map(f => ({text: wochentage[f.zahlen[0] - 1], col: 2, teil: 'wochentag'}))},
        auswahl: eingabe.auswahl, rechnung: eingabe.rechnung, darstellung: eingabe.darstellung,
        moeglich: {je_tag: true, vorjahr: false},
      };
      if (gefragt.length === 2) return new Promise(weiter => { langsam = () => weiter(fertig); });
      return fertig;
    };
    const menues = [];
    const host = {menu: (_anker, eintraege) => menues.push(eintraege), notify() {}, prompt: async () => '',
      chart: async () => true};
    const ansicht = {ordnung: [], nur: null, ganz: {}, antwort: null, eng: null};
    const box = await antwort(host, {run, zugriff: 'k'.repeat(24), deutung: {lesart: LESART}, ansicht,
      neuZeichnen: async () => {}});
    assert.equal(box.finden(k => k.className === 'myai-tbl-result-title').textContent, 'Umsatz ');

    const plus = box.finden(k => k.dataset.tblMarkAdd === '');
    const laufend = [];
    for (let index = 0; index < 5; index += 1) {
      plus.click();
      menues.at(-1)[0].run();  // „Wochentag“
      laufend.push(menues.at(-1)[index].run());  // Mo, Di, Mi, Do, Fr: jeder ersetzt den vorigen
    }
    await new Promise(weiter => setTimeout(weiter, 0));
    assert.equal(gefragt.length, 2, 'eine läuft, die übrigen warten als eine');
    langsam();
    await Promise.all(laufend);
    assert.equal(gefragt.length, 3, 'nur die neueste Wahl wird danach noch gefragt');
    assert.deepEqual(gefragt.at(-1).auswahl.filter, [{col: 2, op: 'eins', teil: 'wochentag', zahlen: [5]}]);
    assert.equal(box.finden(k => k.className === 'myai-tbl-result-title').textContent, 'Umsatz Fr');
    assert.deepEqual(ansicht.antwort.wahl.auswahl.filter, gefragt.at(-1).auswahl.filter);
  } finally {
    delete globalThis.document;
  }
});

test('another view chosen while the tab draws itself anew is the one that shows', async () => {
  globalThis.document = {createElement: tag => new Knoten(tag)};
  try {
    const auswertung = (schluessel, titel) => ({schluessel, titel, auswahl: {v: 1, zeilen: ['data'], gruppen: [{col: 2, teil: schluessel}]},
      rechnung: {art: 'summe', je: 'buchung', wert: {col: 7}}, darstellung: {art: 'tabelle'}});
    const vorschlaege = [auswertung('wochentag', 'Umsatz nach Wochentag'), auswertung('uhrzeit', 'Umsatz nach Uhrzeit')];
    let halten = false;
    const offen = [];
    const run = async (befehl, eingabe) => {
      if (befehl === 'vorschlag') return {lesart: LESART, vorschlaege, angebote: []};
      const {teil} = eingabe.auswahl.gruppen[0];
      const fertig = {ergebnis: {...ergebnis, grafik: 'tabelle', titel: `Umsatz ${teil}`, marken: []}, auswahl: eingabe.auswahl,
        rechnung: eingabe.rechnung, darstellung: eingabe.darstellung, moeglich: {je_tag: true, vorjahr: false}};
      return halten ? new Promise(weiter => { offen.push(() => weiter(fertig)); }) : fertig;
    };
    const host = {menu() {}, notify() {}, prompt: async () => '', chart: async () => true};
    const ansicht = {ordnung: [], nur: null, ganz: {}, antwort: null, eng: null};
    const bauen = () => antwort(host, {run, zugriff: 'k'.repeat(24), deutung: {lesart: LESART}, ansicht, neuZeichnen: async () => {}});
    const alt = await bauen();
    halten = true;
    const neu = bauen();  // der Reiter zeichnet sich neu und fragt noch nach der alten Auswertung …
    const klick = alt.finden(k => k.dataset.tblProposal === 'uhrzeit').click();  // … da wählt die Person eine andere
    alt.isConnected = false;
    halten = false;
    offen.forEach(weiter => weiter());
    await klick;
    const box = await neu;
    assert.equal(box.finden(k => k.className === 'myai-tbl-result-title').textContent, 'Umsatz uhrzeit');
    assert.equal(ansicht.antwort.wahl.auswahl.gruppen[0].teil, 'uhrzeit');
    assert.ok(box.finden(k => k.dataset.tblProposal === 'wochentag') && !box.finden(k => k.dataset.tblProposal === 'uhrzeit'));
  } finally {
    delete globalThis.document;
  }
});

test('the answer as text for a document: its chart, one line of numbers and a source line that leads to the view', () => {
  const stand = Date.UTC(2026, 0, 8, 10, 0) * 1000;
  const seite = dokument({...ergebnis, marken: [{text: 'vor 12 Uhr'}], weitere: {gruppen: 0}, stand,
    quelle: {name: 'kasse.csv'}}, {titel: 'Umsatz vormittags', kachel: 'c6ed70f6'});
  assert.equal(seite.title, 'Umsatz nach Wochentag · Dezember 2026');
  assert.deepEqual(seite.lines, [ergebnis.kurz], 'eine Zahlenzeile in Alltagssprache, ohne Rechenweg und Gruppenzeilen');
  assert.deepEqual(seite.quelle, {text: 'Quelle: Umsatz vormittags · kasse.csv · Stand 8.1.2026', kachel: 'c6ed70f6'});
  assert.deepEqual(seite.chart, grafikDaten(ergebnis));
  assert.equal(dokument({...ergebnis, marken: [], quelle: {name: 'kasse.csv'}}).quelle, null, 'ohne Ansicht keine Quellenzeile');
});

test('„In ein Dokument einfügen …“ keeps the view without a tile once, then writes to the chosen document', async () => {
  globalThis.document = {createElement: tag => new Knoten(tag)};
  try {
    const vorschlag = {schluessel: 'wochentag', titel: 'Umsatz nach Wochentag',
      auswahl: {v: 1, zeilen: ['data'], gruppen: [{col: 2, teil: 'wochentag'}]},
      rechnung: {art: 'summe', je: 'buchung', wert: {col: 7}}, darstellung: {art: 'tabelle'}};
    const befehle = [];
    const run = async (befehl, eingabe) => {
      befehle.push([befehl, eingabe]);
      if (befehl === 'vorschlag') return {lesart: LESART, vorschlaege: [vorschlag], angebote: []};
      if (befehl === 'ansicht-behalten') return {view_id: 'v'.repeat(32), kachel: 'c6ed70f6', revision: 'r'.repeat(16),
        titel: 'Umsatz vormittags', meldung: ''};
      return {ergebnis: {...ergebnis, grafik: 'tabelle', quelle: {name: 'kasse.csv'}, marken: []}, auswahl: eingabe.auswahl,
        rechnung: eingabe.rechnung, darstellung: eingabe.darstellung, moeglich: {je_tag: false, vorjahr: false}};
    };
    const menues = [];
    const geschrieben = [];
    const host = {menu: (_anker, eintraege, optionen) => menues.push({eintraege, optionen}), notify() {}, prompt: async () => '',
      chart: async () => true,
      documents: async projekt => { assert.equal(projekt, 'p1'); return [{id: 'd2', title: 'Angebot Frühstück'}]; },
      createDocument: async (projekt, inhalt) => { geschrieben.push([projekt, inhalt]); return {id: inhalt.ziel || 'neu'}; }};
    const ansicht = {ordnung: [], nur: null, ganz: {}, antwort: null, eng: null};
    const box = await antwort(host, {run, projekt: 'p1', zugriff: 'k'.repeat(24), deutung: {lesart: LESART}, ansicht,
      neuZeichnen: async () => {}});
    box.finden(k => k.dataset.tblAnswerMore === '').click();
    const mehr = menues.at(-1).eintraege.map(eintrag => eintrag.label);
    assert.ok(mehr.includes('In ein Dokument einfügen …') && !mehr.includes('Als Dokument speichern'));
    const wahl = async () => {
      await menues.at(-1).eintraege.find(eintrag => eintrag.label === 'In ein Dokument einfügen …').run();
      return menues.at(-1);
    };

    const blatt = await wahl();
    assert.deepEqual(blatt.eintraege.map(eintrag => eintrag.label), ['Neues Dokument', 'Angebot Frühstück']);
    assert.equal(blatt.optionen.sheet, true);
    await blatt.eintraege[1].run();
    const behalten = befehle.filter(([befehl]) => befehl === 'ansicht-behalten');
    assert.equal(behalten.length, 1);
    assert.equal(behalten[0][1].pin, false, 'ohne Kachel: die Pinnwand bleibt, wie sie ist');
    assert.equal(geschrieben[0][1].ziel, 'd2');
    assert.match(geschrieben[0][1].quelle.text, /^Quelle: Umsatz vormittags · kasse\.csv · Stand \d{1,2}\.\d{1,2}\.\d{4}$/);
    assert.equal(geschrieben[0][1].quelle.kachel, 'c6ed70f6');

    box.finden(k => k.dataset.tblAnswerMore === '').click();
    await (await wahl()).eintraege[0].run();  // dieselbe Antwort noch einmal, als neues Dokument
    const noch = befehle.filter(([befehl]) => befehl === 'ansicht-behalten');
    assert.equal(noch[1][1].auftrag, noch[0][1].auftrag, 'dieselbe Kennung: eine Ansicht, nicht zwei');
    assert.equal(geschrieben[1][1].ziel, '');
    assert.equal(ansicht.gemerkt, undefined, 'die Pinnwand zeigt die Ansicht nicht als angeheftet');

    // „Auf die Pinnwand“ danach legt genau diese Ansicht auf die Pinnwand (dieselbe Kennung).
    await box.finden(k => k.dataset.tblKeep === '').click();
    const pin = befehle.filter(([befehl]) => befehl === 'ansicht-behalten').at(-1)[1];
    assert.equal(pin.auftrag, noch[0][1].auftrag);
    assert.equal(pin.pin, undefined);
  } finally {
    delete globalThis.document;
  }
});
