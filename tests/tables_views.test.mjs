// Paket 15, Weg A: „Alle Ansichten“ (myai/web/js/myaiTablesViews.js). Die Seite rechnet und sucht nichts: Suche,
// Seiten, Pinnwand-Zustand und Löschen kommen aus den Befehlen ``ansichten`` und ``ansicht-verwalten``.
import assert from 'node:assert/strict';
import test from 'node:test';

class Knoten {
  constructor(tag) {
    Object.assign(this, {tagName: tag, children: [], dataset: {}, attrs: {}, listeners: {}, className: '', hidden: false,
      value: '', type: '', placeholder: '', innerHTML: ''});
    this._text = '';
  }
  get textContent() { return this._text || this.children.map(kind => kind.textContent).join(''); }
  set textContent(wert) { this._text = String(wert); this.children = []; }
  get childElementCount() { return this.children.length; }
  append(...knoten) { this.children.push(...knoten); }
  replaceChildren(...knoten) { this._text = ''; this.children = knoten; }
  setAttribute(name, wert) { this.attrs[name] = wert; }
  addEventListener(art, tun) { this.listeners[art] = tun; }
  click() { return this.listeners.click?.(); }
  alle(prüfen, gefunden = []) {
    for (const kind of this.children) { if (prüfen(kind)) gefunden.push(kind); kind.alle(prüfen, gefunden); }
    return gefunden;
  }
  mitKlasse(name) { return this.alle(knoten => knoten.className.split(' ').includes(name)); }
}
globalThis.document = {createElement: tag => new Knoten(tag)};

const {alleAnsichten, herkunftZeile} = await import('../myai/web/js/myaiTablesViews.js?v=20261219v4');

const zeile = (n, extra = {}) => ({view_id: `id${n}`, kachel: `0000000${n}`, current: `rev${n}`, titel: `Umsatz Woche ${n}`,
  datei: 'kasse.csv', zahl: '17,50 €', marken: 'vor 12 Uhr', stand: 'Stand 8.1.', auf_pinnwand: false, ...extra});

function aufbau(antwort) {
  const aufrufe = [];
  const meldungen = [];
  let frage = true;
  const host = {
    openTab: async (project, tab) => { aufrufe.push(['openTab', project, tab]); },
    notify: (text, optionen) => meldungen.push([text, optionen]),
    menu: (anker, auswahl, optionen) => { host.letztes = {auswahl, optionen}; },
    confirm: async (text) => { host.frage = text; return frage; },
    prompt: async () => 'Neuer Name',
  };
  const run = async (befehl, eingabe) => { aufrufe.push([befehl, eingabe]); return antwort(befehl, eingabe); };
  return {host, run, aufrufe, meldungen, antwortOffen: wert => { frage = wert; }};
}

test('the origin line names file, marks and stand, whatever is there', () => {
  assert.equal(herkunftZeile(zeile(1)), 'kasse.csv · vor 12 Uhr · Stand 8.1.');
  assert.equal(herkunftZeile({datei: 'kasse.csv', marken: '', stand: ''}), 'kasse.csv');
});

test('nothing kept yet: one sentence, one button to the tables, and no search field', async () => {
  const {host, run, aufrufe} = aufbau(() => ({ansichten: [], gesamt: 0, alle: 0}));
  const wrap = await alleAnsichten(host, {project: 'p', run, title() {}});
  const [leer] = wrap.mitKlasse('myai-tbl-views-empty');
  assert.equal(leer.children[0].textContent, 'Hier steht alles, was du aus einer Tabelle behalten hast.');
  assert.equal(leer.children.length, 2);
  assert.equal(leer.children[1].textContent, 'Tabelle öffnen');
  assert.equal(wrap.mitKlasse('myai-tbl-views-search')[0].hidden, true);
  await leer.children[1].click();
  assert.deepEqual(aufrufe.find(([befehl]) => befehl === 'openTab'), ['openTab', 'p', undefined]);
});

test('a row shows title, number, origin and where it lies; tapping opens its tab, ⋯ offers the menu', async () => {
  const {host, run, aufrufe} = aufbau(() => ({ansichten: [zeile(1, {auf_pinnwand: true}), zeile(2)], gesamt: 2, alle: 2}));
  const wrap = await alleAnsichten(host, {project: 'p', run, title() {}});
  const zeilen = wrap.mitKlasse('myai-tbl-views-row');
  assert.equal(zeilen.length, 2);
  assert.equal(zeilen[0].mitKlasse('myai-tbl-views-title')[0].textContent, 'Umsatz Woche 1');
  assert.equal(zeilen[0].mitKlasse('myai-tbl-views-number')[0].textContent, '17,50 €');
  assert.equal(zeilen[0].mitKlasse('myai-tbl-views-source')[0].textContent, 'kasse.csv · vor 12 Uhr · Stand 8.1.');
  assert.equal(zeilen[0].mitKlasse('myai-tbl-views-pinned').length, 1);
  assert.equal(zeilen[1].mitKlasse('myai-tbl-views-pinned').length, 0);
  await zeilen[1].mitKlasse('myai-tbl-views-open')[0].click();
  assert.deepEqual(aufrufe.at(-1), ['openTab', 'p', {tile: '00000002'}]);
  zeilen[0].mitKlasse('myai-tbl-views-more')[0].click();
  assert.deepEqual(host.letztes.auswahl.map(item => item.label), ['Von der Pinnwand nehmen', 'Umbenennen …', 'Löschen …']);
  zeilen[1].mitKlasse('myai-tbl-views-more')[0].click();
  assert.equal(host.letztes.auswahl[0].label, 'Auf die Pinnwand');
  assert.equal(host.letztes.optionen.sheet, true);
});

test('searching asks the command, and no hit says so with the word', async () => {
  const gefragt = [];
  const {host, run} = aufbau((befehl, eingabe) => {
    gefragt.push(eingabe);
    return eingabe.suche ? {ansichten: [], gesamt: 0, alle: 3} : {ansichten: [zeile(1)], gesamt: 1, alle: 3};
  });
  const wrap = await alleAnsichten(host, {project: 'suche', run, title() {}});
  const feld = wrap.mitKlasse('myai-tbl-views-search')[0];
  feld.value = 'Quittung';
  const warteDann = globalThis.setTimeout;
  globalThis.setTimeout = tun => { tun(); return 0; };
  try { feld.listeners.input(); } finally { globalThis.setTimeout = warteDann; }
  await new Promise(fertig => setImmediate(fertig));
  assert.deepEqual(gefragt.at(-1), {suche: 'Quittung', seite: 0});
  assert.equal(wrap.mitKlasse('myai-tbl-views-empty')[0].textContent, 'Keine Ansicht passt zu „Quittung“.');
  assert.equal(feld.hidden, false);
});

test('more than a page: „Weitere zeigen“ asks for the next one and adds its rows', async () => {
  const {host, run, aufrufe} = aufbau((befehl, eingabe) => ({
    ansichten: eingabe.seite ? [zeile(51)] : [zeile(1), zeile(2)], gesamt: 3, alle: 3}));
  const wrap = await alleAnsichten(host, {project: 'seiten', run, title() {}});
  const weiter = wrap.mitKlasse('myai-tbl-views-next')[0];
  assert.ok(weiter);
  await weiter.click();
  assert.deepEqual(aufrufe.at(-1), ['ansichten', {suche: '', seite: 1}]);
  assert.equal(wrap.mitKlasse('myai-tbl-views-row').length, 3);
  assert.equal(wrap.mitKlasse('myai-tbl-views-next').length, 0);
});

test('deleting asks once, names the view, sends the version shown and says it is deleted', async () => {
  const {host, run, aufrufe, meldungen, antwortOffen} = aufbau((befehl) =>
    befehl === 'ansicht-verwalten' ? {meldung: '„Umsatz Woche 1“ ist gelöscht.'} : {ansichten: [zeile(1)], gesamt: 1, alle: 1});
  const wrap = await alleAnsichten(host, {project: 'loeschen', run, title() {}});
  const mehr = () => wrap.mitKlasse('myai-tbl-views-more')[0];
  mehr().click();
  const loeschen = host.letztes.auswahl.find(item => item.label === 'Löschen …');
  antwortOffen(false);
  await loeschen.run();
  assert.equal(host.frage, '„Umsatz Woche 1“ auf allen Geräten löschen?');
  assert.ok(!aufrufe.some(([befehl]) => befehl === 'ansicht-verwalten'), 'refused: nothing is sent');
  antwortOffen(true);
  await loeschen.run();
  assert.deepEqual(aufrufe.find(([befehl]) => befehl === 'ansicht-verwalten'),
    ['ansicht-verwalten', {view_id: 'id1', aktion: 'loeschen', erwartet: 'rev1'}]);
  assert.equal(meldungen.at(-1)[0], '„Umsatz Woche 1“ ist gelöscht.');
  assert.equal(meldungen.at(-1)[1].undo, undefined, 'deleting on every device has no „Rückgängig“');
});

test('taking it off the board and putting it on again each lead to „Rückgängig“', async () => {
  const {host, run, aufrufe, meldungen} = aufbau((befehl, eingabe) =>
    befehl === 'ansicht-verwalten' ? {meldung: eingabe.aktion} : {ansichten: [zeile(1, {auf_pinnwand: true})], gesamt: 1, alle: 1});
  const wrap = await alleAnsichten(host, {project: 'pinnwand', run, title() {}});
  wrap.mitKlasse('myai-tbl-views-more')[0].click();
  await host.letztes.auswahl[0].run();
  assert.deepEqual(aufrufe.find(([befehl]) => befehl === 'ansicht-verwalten')[1], {view_id: 'id1', aktion: 'abnehmen'});
  await meldungen.at(-1)[1].undo();
  assert.deepEqual(aufrufe.filter(([befehl]) => befehl === 'ansicht-verwalten').at(-1)[1], {view_id: 'id1', aktion: 'zurueck'});
});
