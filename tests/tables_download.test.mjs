// Paket 14c Schritt 4: „Herunterladen“ der Antwort (myai/web/js/myaiTablesDownload.js). Die Seite rechnet nichts:
// Excel und CSV schreibt MyAI als Vorgang (Befehl export), das Bild entsteht aus den fertigen Zahlen.
import assert from 'node:assert/strict';
import test from 'node:test';

import { bildName, bildVon, fortschrittText, herunterladen, laufendeZeile } from '../myai/web/js/myaiTablesDownload.js?v=20261219v4';

const STAND = Date.UTC(2026, 11, 14, 13, 2) * 1000;
const ergebnis = {
  titel: 'Umsatz nach Wochentag · Dezember 2026',
  gesamt: {text: '17,50 €', einheit: 'EUR', wert: [1750, 1]},
  gruppen: [
    {name: 'Montag', text: '10,00 €'}, {name: 'Dienstag', text: '7,50 €'}, {name: 'Mittwoch', text: 'keine Daten'},
  ],
  marken: [{text: 'vor 12 Uhr'}],
  zeile: '4 von 5 Buchungen · 3 Bons · 17,50 €',
  quelle: {name: 'kasse.csv'},
  stand: STAND,
};
const grafik = {art: 'saeule', titel: 'Umsatz: 17,50 €', punkte: [{name: 'Montag', wert: 1000}],
  achse: [{wert: 0, text: '0 €'}, {wert: 1000, text: '10 €'}]};

test('the picture says title, unit, line, marks, the chart or the numbers, and time and file at the foot', () => {
  const stand = new Date(STAND / 1000);
  const uhr = `${String(stand.getHours()).padStart(2, '0')}:${String(stand.getMinutes()).padStart(2, '0')}`;
  const mitGrafik = bildVon(ergebnis, grafik);
  assert.deepEqual(mitGrafik, {
    titel: ergebnis.titel,
    zeilen: ['Beträge in € · 4 von 5 Buchungen · 3 Bons · 17,50 €', 'vor 12 Uhr'],
    fuss: `Stand: 14.12.2026, ${uhr} · kasse.csv`,
    grafik,
  });
  assert.deepEqual(bildVon(ergebnis, null).tabelle, [
    ['Montag', '10,00 €'], ['Dienstag', '7,50 €'], ['Mittwoch', 'keine Daten'], ['Gesamt', '17,50 €'],
  ]);
  const viele = {...ergebnis, gruppen: Array.from({length: 60}, (_, index) => ({name: `Tag ${index}`, text: '1 €'}))};
  assert.equal(bildVon(viele, null), null, 'über 60 Zeilen gibt es Excel und CSV, kein Bild');
  assert.equal(bildName(ergebnis), `Umsatz nach Wochentag · Dezember 2026 – Stand 2026-12-14 ${uhr.replace(':', '-')}.png`);
});

test('the progress line counts rows of the whole', () => {
  assert.equal(fortschrittText('a.xlsx', {state: 'waiting'}), 'Wartet, bis eine andere Datei fertig ist …');
  assert.equal(fortschrittText('a.xlsx', {state: 'writing', rows: 12000, total: 200000}),
    '„a.xlsx“ wird erstellt … 12.000 von 200.000 Zeilen');
});

class Knoten {
  constructor(tag) {
    Object.assign(this, {tagName: tag, children: [], dataset: {}, attrs: {}, listeners: {}, textContent: '',
      className: '', isConnected: true, disabled: false});
  }
  append(...knoten) { this.children.push(...knoten); }
  remove() { this.entfernt = true; }
  setAttribute(name, wert) { this.attrs[name] = wert; }
  addEventListener(art, tun) { this.listeners[art] = tun; }
  click() { return this.listeners.click?.(); }
}

test('the five ways to download: MyAI writes the file in a job, the line shows how far it got, „Abbrechen“ stops it',
  async () => {
    globalThis.document = {createElement: tag => new Knoten(tag)};
    try {
      const menues = [];
      const gesagt = [];
      const gespeichert = [];
      let weiter;
      const host = {
        menu: (_anker, eintraege, optionen) => menues.push({eintraege, optionen}),
        notify: text => gesagt.push(text),
        saveImage: async (bild, name) => gespeichert.push({bild, name}),
        saveExport: (projekt, vorgang, {signal, onProgress}) => new Promise((fertig, fehler) => {
          onProgress({...vorgang, state: 'writing', rows: 2000, total: 4000});
          weiter = () => fertig(vorgang.name);
          signal.addEventListener('abort', () => fehler(Object.assign(new Error('Abgebrochen.'), {cancelled: true})));
        }),
      };
      const gefragt = [];
      const run = async (befehl, eingabe) => {
        gefragt.push([befehl, eingabe]);
        return {job: 'j', kind: 'export', state: 'waiting', name: 'Umsatz.xlsx', rows: 0, total: 0};
      };
      const box = new Knoten('section');
      const wahl = {auswahl: {v: 1, zeilen: ['data']}, rechnung: {art: 'summe'}, darstellung: {art: 'saeule'}};
      const kontext = {run, projekt: 'p1', zugriff: 'k'.repeat(24), wahl, ergebnis, grafik, box};
      herunterladen(host, null, kontext);
      const {eintraege, optionen} = menues.at(-1);
      assert.equal(optionen.title, 'Herunterladen');
      assert.deepEqual(eintraege.map(eintrag => eintrag.label), ['Ergebnis als Excel', 'Ergebnis als CSV',
        'Grafik als Bild', 'Buchungen als Excel', 'Buchungen als CSV']);

      await eintraege[2].run();
      assert.equal(gespeichert[0].bild.grafik, grafik);

      const laeuft = eintraege[3].run();
      await new Promise(fertig => setTimeout(fertig, 700));
      assert.deepEqual(gefragt[0], ['export', {tabelle: 'k'.repeat(24), ...wahl, format: 'xlsx', umfang: 'buchungen'}]);
      const [zeile] = laufendeZeile(box);
      assert.equal(zeile.children[0].textContent, '„Umsatz.xlsx“ wird erstellt … 2.000 von 4.000 Zeilen');
      await eintraege[4].run();
      assert.deepEqual(gesagt, ['Es wird schon eine Datei erstellt.'], 'eine Datei je Antwort zur Zeit');
      zeile.children[1].click();  // „Abbrechen“
      await laeuft;
      assert.deepEqual(gesagt.at(-1), 'Herunterladen abgebrochen.');
      assert.ok(zeile.entfernt && laufendeZeile(box).length === 0);

      const fertig = eintraege[1].run();
      await new Promise(warten => setTimeout(warten, 0));
      weiter();
      await fertig;
      assert.equal(gefragt.at(-1)[1].umfang, 'ergebnis');
      assert.equal(gesagt.length, 2, 'die Meldung, wo die Datei liegt, kommt von MyAI');

      herunterladen(host, null, {...kontext, grafik: null});
      assert.equal(menues.at(-1).eintraege[2].label, 'Tabelle als Bild');

      // An einer Kachel, wie sie auf der Pinnwand liegt: genau ihre Fassung, Bild und Datei heißen wie sie.
      const gemerkt = {id: 'v'.repeat(32), current: 'f'.repeat(64), titel: 'Vormittag'};
      herunterladen(host, null, {...kontext, box: new Knoten('section'), gemerkt});
      const anKachel = menues.at(-1).eintraege;
      await anKachel[2].run();
      assert.match(gespeichert.at(-1).name, /^Vormittag – Stand /);
      const kachelLaeuft = anKachel[0].run();
      await new Promise(warten => setTimeout(warten, 0));
      assert.deepEqual(gefragt.at(-1)[1], {tabelle: 'k'.repeat(24), ...wahl, view_id: gemerkt.id,
        view_revision: gemerkt.current, format: 'xlsx', umfang: 'ergebnis'});
      weiter();
      await kachelLaeuft;
    } finally {
      delete globalThis.document;
    }
  });
