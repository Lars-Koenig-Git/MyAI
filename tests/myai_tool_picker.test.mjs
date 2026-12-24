// „Werkzeug hinzufügen“ (myai/web/js/myaiToolPicker.js): Werkzeuge als Karten, mehrere wählbar, keins vorgewählt; Überspringen geht.
import assert from 'node:assert/strict';
import test from 'node:test';

class Element {
  constructor(tag) { Object.assign(this, {tag, children: [], dataset: {}, listeners: {}, className: '', textContent: '', disabled: false, type: ''}); }
  append(...children) { this.children.push(...children); }
  setAttribute(name, value) { this[name] = value; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  fire(name) { return this.listeners[name]?.({}); }
  find(check) { return [this, ...this.children.flatMap(child => child.find(check))].filter(check); }
  querySelectorAll() { return this.find(element => element.tag === 'button'); }
}
globalThis.document = {createElement: tag => new Element(tag)};
const requests = [];
globalThis.fetch = async (url, options) => {
  requests.push([url, JSON.parse(options.body)]);
  return {ok: true, json: async () => ({tiles: []})};
};
const {addTools, freeTools, hasTools, skipTools, toolPicker} = await import('../myai/web/js/myaiToolPicker.js');

const ITEM = {id: 'beispiel', tiles: [{id: 'website', name: 'Website prüfen', tool: 'Ist deine Seite gut zu finden?'},
  {id: 'zahlen', name: 'Zahlen auswerten', tool: 'Eine Datei auswerten.'}, {id: 'ansicht', name: 'Ansicht', views: true}]};
const BOARD = {addable: [{kind: 'files', name: 'Dateien'}, {kind: 'package:beispiel:website', name: 'Website prüfen'},
  {kind: 'package:beispiel:ansicht', name: 'Umsatz', tile: 'package:beispiel:ansicht~0a0b0c0d'}, {kind: 'package:beispiel:zahlen', name: 'Zahlen auswerten'}]};

test('only what the package calls a tool and what is not on the board yet is offered, with its sentence', () => {
  assert.equal(hasTools(ITEM), true);
  assert.equal(hasTools({tiles: [{id: 'x', name: 'X'}]}), false);
  assert.deepEqual(freeTools(ITEM, BOARD), [
    {kind: 'package:beispiel:website', name: 'Website prüfen', satz: 'Ist deine Seite gut zu finden?'},
    {kind: 'package:beispiel:zahlen', name: 'Zahlen auswerten', satz: 'Eine Datei auswerten.'},
  ]);
  assert.deepEqual(freeTools(ITEM, {addable: []}), []);
});

test('nothing is chosen at first; several can be chosen; the main button counts them and sends them in the order of the cards', async () => {
  let gewaehlt = null;
  const box = toolPicker({title: 'Werkzeug hinzufügen', tools: freeTools(ITEM, BOARD), onPick: async kinds => { gewaehlt = kinds; }});
  const [go] = box.find(element => 'toolPickerGo' in element.dataset);
  const karten = box.find(element => element.dataset.tool);
  assert.equal(go.disabled, true);
  assert.deepEqual(karten.map(karte => karte['aria-pressed']), ['false', 'false']);
  karten[1].fire('click');
  karten[0].fire('click');
  assert.equal(go.textContent, 'Hinzufügen (2)');
  karten[1].fire('click');
  assert.equal(go.textContent, 'Hinzufügen (1)');
  karten[1].fire('click');
  await go.fire('click');
  assert.deepEqual(gewaehlt, ['package:beispiel:website', 'package:beispiel:zahlen']);
});

test('a board started without tools keeps only the chats; the tools go on one after the other', async () => {
  await skipTools('p1');
  assert.deepEqual(requests.at(-1), ['/api/projects/p1/board', {op: 'adopt', order: ['chats']}]);
  requests.length = 0;
  await addTools('p1', ['package:beispiel:website', 'package:beispiel:zahlen']);
  assert.deepEqual(requests.map(([, body]) => body), [{op: 'add', kind: 'package:beispiel:website'}, {op: 'add', kind: 'package:beispiel:zahlen'}]);
});
