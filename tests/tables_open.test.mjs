// Eine Datei des Projekts als Tabelle öffnen (myai/web/js/myaiTablesTab.js): was der Reiter sagt, wenn sie eben noch fehlte.
import assert from 'node:assert/strict';
import test from 'node:test';

class Knoten {
  constructor(tag) { Object.assign(this, {tagName: tag, children: [], dataset: {}, isConnected: true, _text: ''}); }
  get textContent() { return this._text || this.children.map(kind => kind.textContent).join(' '); }
  set textContent(wert) { this._text = String(wert); }
  append(...knoten) { this.children.push(...knoten); }
  replaceChildren(...knoten) { this.children = knoten; }
  setAttribute() {}
  addEventListener() {}
}
globalThis.document = {createElement: tag => new Knoten(tag)};

const {ansicht, dateienOeffnen} = await import('../myai/web/js/myaiTablesTab.js?v=20261219v4');

const FEHLT = () => Object.assign(new Error('Die Datei fehlt in deinem MyAI-Ordner.'), {status: 404});
const TABELLE = {table: {revision: 'r1', sheet_key: 'b1', name: 'kasse.csv'}, rows: 3};

function aufbau({antworten, zustand}) {
  const versuche = [];
  const host = {
    openTable: async (project, upload) => {
      versuche.push(upload);
      const antwort = antworten[Math.min(versuche.length, antworten.length) - 1];
      if (antwort instanceof Error) throw antwort;
      return antwort;
    },
    run: async (project, befehl) => { assert.equal(befehl, 'datei-stand'); return {zustand, satz: 'Fehlt in deinem MyAI-Ordner.'}; },
    openTab: async () => {},
    notify: () => {},
  };
  return {host, versuche};
}
const oeffnen = host => dateienOeffnen(host, 'p', [{id: 'file:r1', name: 'kasse.csv', state: 'here'}]);

test('a file MyAI found again in the meantime opens at the second try', async () => {
  const {host, versuche} = aufbau({antworten: [FEHLT(), TABELLE], zustand: 'here'});
  assert.deepEqual(await oeffnen(host), [{name: 'kasse.csv', tabelle: TABELLE.table}]);
  assert.deepEqual(versuche, ['file:r1', 'file:r1']);
});

test('a file that stays away is said once, and no error is tried twice', async () => {
  const weg = aufbau({antworten: [FEHLT()], zustand: 'missing'});
  assert.deepEqual(await oeffnen(weg.host), [{name: 'kasse.csv', woanders: 'Fehlt in deinem MyAI-Ordner.'}]);
  assert.equal(weg.versuche.length, 1);
  const immer = aufbau({antworten: [FEHLT()], zustand: 'here'});
  assert.equal((await oeffnen(immer.host))[0].fehler, 'Die Datei fehlt in deinem MyAI-Ordner.');
  assert.equal(immer.versuche.length, 2);
  const kaputt = aufbau({antworten: [Object.assign(new Error('Kaputt.'), {status: 400})], zustand: 'here'});
  assert.equal((await oeffnen(kaputt.host))[0].fehler, 'Kaputt.');
  assert.equal(kaputt.versuche.length, 1);
});

test('the line with the progress stands at once in an open tab, before the server answered anything', async () => {
  const element = new Knoten('div');
  const nie = new Promise(() => {});
  const {host} = aufbau({antworten: [TABELLE], zustand: 'here'});
  await ansicht(host, {element, project: 'q', title: () => {}, run: async () => ({tabellen: []})});
  assert.ok(!element.textContent.includes('wird hochgeladen'));
  host.openTab = () => nie;
  host.importTable = (project, datei, {onProgress}) => { onProgress({state: 'uploading', sent: 4e6, total: 40e6}); return nie; };
  void dateienOeffnen(host, 'q', [{datei: {name: 'gross.csv'}, name: 'gross.csv'}]);
  assert.match(element.textContent, /gross\.csv wird hochgeladen … 4 von 40 MB/u);
  assert.match(element.textContent, /Abbrechen/u);
});
