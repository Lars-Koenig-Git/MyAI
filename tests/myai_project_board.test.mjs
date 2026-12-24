import test from 'node:test';
import assert from 'node:assert/strict';
import {keepHiddenPages, refreshExtensions} from '../myai/web/js/myaiExtensions.js';
import {renderBoard, when} from '../myai/web/js/myaiProjectBoard.js';

class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.dataset = {}; this.listeners = {}; this.style = {setProperty() {}}; this.classList = {add() {}, remove() {}}; this.textContent = ''; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute(name, value) { this[name] = value; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  querySelector() { return null; }
  querySelectorAll() { return all(this).filter(element => element.tag === 'button'); }
  fire(name, extra = {}) { return this.listeners[name]?.({currentTarget: this, preventDefault() {}, ...extra}); }
}
globalThis.document = {createElement: tag => new Element(tag), getElementById: () => null, querySelectorAll: () => []};
const heard = {};
globalThis.window = {dispatchEvent() { return true; }, addEventListener(name, fn) { heard[name] = fn; }};
const store = new Map();
globalThis.localStorage = {getItem: key => store.get(key) ?? null, setItem: (key, value) => store.set(key, value), removeItem: key => store.delete(key)};
let calls, requests, answers;
const all = element => [element, ...element.children.flatMap(all)];
const find = (host, text) => all(host).find(element => element.tag === 'button' &&
  (element.textContent === text || element['aria-label'] === text || element.children.some(child => child.textContent === text)))
  || all(host).find(element => element.textContent === text);
const tile = (host, id) => all(host).find(element => element.dataset.tile === id);
const shown = host => all(host).filter(element => element.dataset.tile).map(element => element.dataset.tile);
const settle = () => new Promise(resolve => setTimeout(resolve, 5));
const NAMES = {chats: 'Chats', files: 'Dateien', calendar: 'Kalender', tasks: 'To-dos', mail: 'Mails', note: 'Notiz'};
// What the server answers (myai/project_board.py): the board as it is now; the tests give each answer.
const board = (ids, {stored = true, addable = ['mail', 'note'], index = null} = {}) => ({
  tiles: ids.map(id => ({id, kind: id.split('~')[0], name: NAMES[id] || (id.includes('notiz') ? 'Notiz zum Vorhaben' : 'Noch offen')})),
  addable: addable.map(kind => ({kind, name: NAMES[kind] || kind, multiple: false})), stored, tile: null, index,
});
const posted = () => requests.filter(([url, method]) => url.endsWith('/board') && method === 'POST').map(([, , body]) => JSON.parse(body));

function setup({id = 'p1', area = null, failFiles = false, failSave = false, extensions = [], first = board(['chats', 'files', 'calendar', 'tasks'], {stored: false})} = {}) {
  calls = []; requests = []; answers = [];
  const host = new Element('div');
  globalThis.fetch = async (url, options = {}) => {
    requests.push([url, options.method || 'GET', options.body]);
    if (url === '/api/myai/extensions') return {ok: true, json: async () => ({items: extensions})};
    if (url.endsWith('/board')) return {ok: true, json: async () => (options.method === 'POST' ? answers.shift() : structuredClone(first))};
    return {ok: !(failFiles && url.endsWith('/files')) && !(failSave && options.method === 'PUT'), json: async () => url.endsWith('/files')
      ? {files: [{id: 'file', title: 'Sehr langer Dateiname.pdf', kind: 'document', folder: null}, {id: 'in', title: 'Im Ordner.pdf', folder: 'f1'}], folders: [{id: 'f1', name: 'Vorlagen'}]}
      : {events: [{summary: 'Treffen', when: 'Morgen', dtstart: '2026-12-11T10:00:00'}], tasks: [{id: 't1', title: 'Aufgabe'}],
        notes: [{id: 'note', title: 'Notiz A'}], mail: {allowed: true}, board_mails: [{sender: 'Anna', subject: 'Brief'}]}};
  };
  const render = () => renderBoard(host, {id, area}, {
    chats: () => [{id: 'c', name: 'Chat A'}], moreChats: () => false, openChat: chat => calls.push(['chat', chat]), newChat: value => calls.push(['new', value]),
    chatMenu: chat => calls.push(['menu', chat]), openFile: file => calls.push(['file', file.id]), openSection: section => calls.push(['section', section]),
    openApp: (...args) => calls.push(args), menu: (anchor, choices) => calls.push(['choices', choices]), taskChanged: () => calls.push(['changed']),
    fail: error => calls.push(['fail', error.message]), notify: (text, undo) => calls.push(['notify', text, undo]),
  });
  return {host, render};
}

test('project data and actions; removing a tile offers to bring it back at the same place', async () => {
  store.clear(); const {host, render} = setup(); render(); await settle();
  for (const name of ['Chat A', 'Mehr zu Chat A', 'Neuer Chat', 'Vorlagen', 'Sehr langer Dateiname.pdf', 'Treffen', 'To-dos als Reiter öffnen']) find(host, name).fire('click');
  assert.deepEqual(calls, [['chat', 'c'], ['menu', 'c'], ['new', ''], ['section', 'files'], ['file', 'file'], ['calendar', {date: '2026-12-11'}], ['tasks']]);
  assert.equal(find(host, 'Im Ordner.pdf'), undefined, 'a file in a folder shows in its folder');
  assert.equal(find(host, 'Dateien entfernen'), undefined, 'one way to remove a tile: its menu');
  calls = [];
  answers.push(board(['chats', 'calendar', 'tasks'], {index: 1}));
  find(host, 'Mehr zu Kachel Dateien').fire('click');
  const [, tileChoices] = calls.pop();
  assert.deepEqual(tileChoices.map(choice => choice.label), ['Nach links', 'Nach rechts', 'Ans Ende', 'Entfernen']);
  await tileChoices.at(-1).run(); await settle();
  assert.deepEqual(posted(), [{op: 'remove', tile: 'files'}]);
  assert.equal(find(host, 'Sehr langer Dateiname.pdf'), undefined);
  const [[kind, text, undo]] = calls;
  assert.deepEqual([kind, text], ['notify', '„Dateien“ entfernt.']);
  answers.push(board(['chats', 'files', 'calendar', 'tasks']));
  undo(); await settle();
  assert.deepEqual(posted().at(-1), {op: 'restore', tile: 'files', index: 1});
  assert.deepEqual(shown(host), ['chats', 'files', 'calendar', 'tasks']);
  const other = setup({id: 'p2', failFiles: true}); other.render(); await settle();
  assert.ok(find(other.host, 'Gerade nicht verfügbar.'));
});

test('move by mouse, keyboard and the title menu; a refused change says why', async () => {
  store.clear();
  const {host, render} = setup({first: board(['mail', 'note', 'files'])}); render(); await settle();
  find(host, 'Anna: Brief').fire('click'); find(host, 'Notiz A').fire('click');
  assert.deepEqual(calls, [['mail'], ['file', 'note']]);
  answers.push(board(['note', 'files', 'mail']));
  tile(host, 'mail').fire('dragstart', {dataTransfer: {setData() {}}}); tile(host, 'files').fire('drop'); await settle();
  assert.deepEqual(posted(), [{op: 'move', tile: 'mail', index: 2}]);
  assert.deepEqual(shown(host), ['note', 'files', 'mail']);
  answers.push(board(['files', 'note', 'mail']));
  await all(host).find(element => element['aria-label'] === 'Dateien: Kachel verschieben').fire('keydown', {key: 'ArrowLeft'});
  assert.deepEqual(posted().at(-1), {op: 'move', tile: 'files', index: 0});
  answers.push(board(['mail', 'files', 'note']));
  await all(host).find(element => element['aria-label'] === 'Mails: Kachel verschieben').fire('keydown', {key: 'Home'});
  assert.deepEqual(posted().at(-1), {op: 'move', tile: 'mail', index: 0}, 'Pos1 moves a tile to the front at once');
  answers.push(board(['files', 'note', 'mail']));
  await all(host).find(element => element['aria-label'] === 'Mails: Kachel verschieben').fire('keydown', {key: 'End'});
  assert.deepEqual(posted().at(-1), {op: 'move', tile: 'mail', index: 2});
  calls = [];
  all(host).find(element => element['aria-label'] === 'Mails: Kachel verschieben').fire('click');
  const [, choices] = calls.pop();
  assert.deepEqual(choices.map(choice => choice.label), ['An den Anfang', 'Nach links', 'Entfernen']);
  answers.push(board(['mail', 'files', 'note']));
  await choices[0].run();
  assert.deepEqual(posted().at(-1), {op: 'move', tile: 'mail', index: 0}, 'from the last place to the first in one step');
  answers.push(board(['files', 'note', 'mail']));
  await all(host).find(element => element['aria-label'] === 'Mails: Kachel verschieben').fire('keydown', {key: 'End'});
  globalThis.fetch = async () => ({ok: false, json: async () => ({detail: 'Diese Kachel ist nicht mehr auf der Pinnwand.'})});
  await choices[0].run();
  assert.deepEqual(calls[0], ['fail', 'Diese Kachel ist nicht mehr auf der Pinnwand.']);
});

test('add a tile from its choice', async () => {
  store.clear();
  const {host, render} = setup({first: board(['chats'], {addable: ['files', 'calendar', 'tasks', 'mail', 'note']})}); render(); await settle();
  find(host, 'Kachel hinzufügen').fire('click');
  const [, choices] = calls.pop();
  assert.deepEqual(choices.map(choice => choice.label), ['Dateien', 'Kalender', 'To-dos', 'Mails', 'Notiz']);
  answers.push(board(['chats', 'note']));
  await choices.at(-1).run();
  assert.deepEqual(posted(), [{op: 'add', kind: 'note'}]);
  assert.ok(find(host, 'Notiz A'));
  const full = setup({first: board(['chats'], {addable: []})}); full.render(); await settle();
  assert.equal(find(full.host, 'Kachel hinzufügen'), undefined, 'nothing more to add');
});

test('a kept view off the board is offered with its file, and „Alle Ansichten …“ opens the tab with all', async () => {
  store.clear();
  const kind = 'tabelle';
  const first = {...board(['chats'], {addable: []}), addable: [
    {kind, tile: `${kind}~0a0b0c0d`, name: 'Umsatz vormittags', detail: 'kasse.csv', multiple: false},
    {kind, all: true, name: 'Alle Ansichten …', multiple: false}]};
  const {host, render} = setup({first}); render(); await settle();
  const opened = [];
  window.myaiTabs = {openTables: (...args) => opened.push(args)};
  find(host, 'Kachel hinzufügen').fire('click');
  const [, choices] = calls.pop();
  assert.deepEqual(choices.map(choice => choice.label), ['Umsatz vormittags · kasse.csv', 'Alle Ansichten …']);
  answers.push(board(['chats']));
  await choices[0].run();
  assert.deepEqual(posted(), [{op: 'add', kind, tile: `${kind}~0a0b0c0d`}]);
  await choices[1].run();
  assert.deepEqual(opened, [['alle']]);
  delete window.myaiTabs;
});

test('the order this device kept before is taken over once and then forgotten', async () => {
  store.clear(); store.set('myai-project-board:p1', JSON.stringify(['tasks', 'chats']));
  const first = setup(); answers.push(board(['tasks', 'chats'])); first.render(); await settle();
  assert.deepEqual(posted(), [{op: 'adopt', order: ['tasks', 'chats']}]);
  assert.deepEqual(shown(first.host), ['tasks', 'chats']);
  assert.equal(store.has('myai-project-board:p1'), false);
  // A project whose board is already stored never takes the old order: the key only goes.
  store.set('myai-project-board:p3', JSON.stringify(['mail']));
  const stored = setup({id: 'p3', first: board(['chats'])}); stored.render(); await settle();
  assert.deepEqual(posted(), []);
  assert.equal(store.has('myai-project-board:p3'), false);
});

test('tick a to-do; a failed save goes back', async () => {
  for (const failSave of [false, true]) {
    store.clear(); const {host, render} = setup({failSave}); render(); await settle();
    const box = all(tile(host, 'tasks')).find(element => element.tag === 'input');
    box.checked = true; box.fire('change'); await settle();
    assert.deepEqual(requests.at(-1), ['/api/notes/t1', 'PUT', '{"board_status":"done"}']);
    assert.equal(box.checked, !failSave);
    assert.deepEqual(calls, [failSave ? ['fail', 'Gerade nicht verfügbar.'] : ['changed']]);
  }
});

test('two tiles of one kind each get their own id for the package', async () => {
  store.clear();
  const {host, render} = setup({
    id: 'm1',
    area: 'beispiel',
    first: board(['package:beispiel:website', 'package:beispiel:notiz~0a1b2c3d', 'package:beispiel:notiz~9f8e7d6c']),
    extensions: [{
      id: 'beispiel',
      contract: 2,
      area: {name: 'Beispiel', icon: '/icon.svg'},
      tiles: [{id: 'website', name: 'Website prüfen'}, {id: 'notiz', name: 'Notiz zum Vorhaben', multiple: true}],
      commands: [],
      connections: [],
      web: null,
      granted: true,
    }],
  });
  await refreshExtensions();
  render();
  await settle();
  const parts = all(host).filter(element => element.dataset.packagePart);
  assert.deepEqual(parts.map(part => [part.dataset.part, part.dataset.tile]),
    [['tile:website', undefined], ['tile:notiz', '0a1b2c3d'], ['tile:notiz', '9f8e7d6c']]);
  assert.equal(find(host, 'Website prüfen als Reiter öffnen'), undefined);
});

test('side by side a tile moves left and right, in one column up and down', async () => {
  store.clear();
  const first = board(['chats', 'files', 'mail']);
  const {host, render} = setup({first}); render(); await settle();
  globalThis.getComputedStyle = () => ({gridTemplateColumns: '300px'});
  try {
    render(); await settle();
    calls = [];
    find(host, 'Mehr zu Kachel Dateien').fire('click');
    assert.deepEqual(calls.pop()[1].map(choice => choice.label), ['Nach oben', 'Nach unten', 'Entfernen']);
  } finally {
    delete globalThis.getComputedStyle;
  }
});

test('the tools of an area are picked as cards from „Werkzeug hinzufügen“; nothing is chosen at first', async () => {
  store.clear();
  const kind = 'package:beispiel:website';
  const first = {...board(['chats'], {addable: []}), addable: [
    {kind, name: 'Website prüfen', multiple: false}, {kind: 'package:beispiel:aktion', name: 'Aktion planen', multiple: false},
    {kind: 'files', name: 'Dateien', multiple: false}]};
  const {host, render} = setup({id: 'm2', area: 'beispiel', first, extensions: [{id: 'beispiel', contract: 2, area: {name: 'Beispiel', icon: '/icon.svg'},
    tiles: [{id: 'website', name: 'Website prüfen', tool: 'Ist deine Seite gut zu finden?'}, {id: 'aktion', name: 'Aktion planen', tool: 'Was kostet eine Aktion?'}],
    commands: [], connections: [], web: null, granted: true}]});
  await refreshExtensions();
  render(); await settle();
  find(host, 'Werkzeug hinzufügen').fire('click');
  const cards = all(host).filter(element => element.dataset.tool);
  assert.deepEqual(cards.map(card => card.dataset.tool), [kind, 'package:beispiel:aktion']);
  const go = all(host).find(element => 'toolPickerGo' in element.dataset);
  assert.equal(go.disabled, true, 'keins vorgewählt, der Hauptknopf wartet');
  assert.ok(cards.every(card => card['aria-pressed'] === 'false'));
  cards[1].fire('click');
  assert.equal(cards[1]['aria-pressed'], 'true');
  assert.equal(go.textContent, 'Hinzufügen (1)');
  assert.ok(find(host, 'Dateien'), 'MyAIs übrige Kacheln stehen abgesetzt darunter');
  answers.push(board(['chats', 'package:beispiel:aktion']));
  go.fire('click'); await settle();
  assert.deepEqual(posted(), [{op: 'add', kind: 'package:beispiel:aktion'}]);
});

test('under a chat answer the real tile of a tool appears; a kind that is no tool shows nothing', async () => {
  store.clear();
  setup({extensions: [{id: 'beispiel', contract: 2, area: {name: 'Beispiel', icon: '/icon.svg'},
    tiles: [{id: 'website', name: 'Website prüfen', tool: 'Ist deine Seite gut zu finden?'}, {id: 'ansicht', name: 'Ansicht', views: true}],
    commands: [], connections: [], web: null, granted: true}]});
  await refreshExtensions();
  const {mountPackageViewCards} = await import('../myai/web/js/myaiExtensions.js');
  const wrap = new Element('div');
  const card = tile => ({exit_code: 0, chat_cards: {kind: 'package_tile', package: 'beispiel', project: 'p1', tile}});
  mountPackageViewCards(wrap, [card('website'), card('ansicht'), card('erfunden')]);
  assert.deepEqual(wrap.children.map(box => box.dataset.packageTile), ['website']);
  const parts = all(wrap).filter(element => element.dataset.packagePart);
  assert.deepEqual(parts.map(part => [part.dataset.part, part.dataset.projectId]), [['tile:website', 'p1']]);
  assert.ok(find(wrap, 'Website prüfen'));
});

test('a tile says when its values last changed, the same way in every tile', async () => {
  const {standText} = await import('../myai/web/js/myaiExtensions.js');
  const now = new Date(2026, 11, 13, 18, 30);
  assert.equal(standText(new Date(2026, 11, 13, 14, 5).toISOString(), now), 'Stand: heute 14:05');
  assert.equal(standText(new Date(2026, 11, 12, 9, 0).getTime(), now), 'Stand: gestern 09:00');
  assert.equal(standText(new Date(2026, 10, 3, 9, 0).toISOString(), now), 'Stand: 3.11., 09:00');
  assert.equal(standText(new Date(2025, 10, 3, 9, 0).toISOString(), now), 'Stand: 3.11.2025, 09:00');
  for (const wrong of ['gestern', null, {}, undefined]) assert.equal(standText(wrong, now), '');
});

test('an empty chat tile still offers „Neuer Chat“; a chat says when it last ran', async () => {
  store.clear();
  const host = new Element('div'); calls = []; requests = []; answers = [];
  globalThis.fetch = async url => ({ok: true, json: async () => (url.endsWith('/board') ? board(['chats']) : {files: [], folders: []})});
  renderBoard(host, {id: 'e1'}, {chats: () => [], moreChats: () => false, newChat: value => calls.push(['new', value]),
    menu() {}, fail() {}, notify() {}, openSection() {}, openApp() {}});
  await settle();
  find(host, 'Neuer Chat').fire('click');
  assert.deepEqual(calls, [['new', '']]);
  const now = new Date(2026, 11, 13, 18, 0);
  assert.equal(when(new Date(2026, 11, 13, 9, 5).toISOString(), now), '09:05');
  assert.equal(when(new Date(2026, 11, 12, 9, 5).toISOString(), now), 'gestern');
  assert.equal(when(new Date(2026, 11, 3, 9, 5).toISOString(), now), '3. Dez.');
  assert.equal(when('', now), '');
});

test('the tiles of a hidden page stay away and keep their place; the rest moves past them', async () => {
  store.clear();
  const web = 'data:text/javascript,' + encodeURIComponent(`export default host => {
    host.pages([{tile: 'website', name: 'Website', icon: 'globe', tiles: ['webseite']}, {tile: 'suche', name: 'Suche', icon: 'search'}]);
  }`);
  const item = {id: 'blume', version: 1, granted: true, web, area: {name: 'Blume', icon: ''}, connections: [], commands: [],
    tiles: [{id: 'webseite', name: 'Webseite', tool: 'Prüft.'}, {id: 'andere', name: 'Andere', tool: 'Zeigt.'}]};
  const kinds = ['chats', 'package:blume:webseite', 'tasks'];
  const {host, render} = setup({id: 'v1', area: 'blume', extensions: [item], first: board(kinds, {addable: ['files', 'package:blume:andere']})});
  await refreshExtensions(); await settle();
  assert.equal(keepHiddenPages({id: 'v1', hidden_pages: ['website', 'myai:files']}), true);
  assert.equal(keepHiddenPages({id: 'v1', hidden_pages: ['website', 'myai:files']}), false);
  render(); await settle();
  assert.deepEqual(shown(host), ['chats', 'tasks']);
  find(host, 'Mehr zu Kachel Chats').fire('click');
  const choices = calls.pop()[1];
  assert.deepEqual(choices.map(choice => choice.label), ['Nach rechts', 'Entfernen']);
  // The board is read again while the menu is open; the move still arrives.
  heard['myai:board-changed'](); await settle();
  answers.push(board(['package:blume:webseite', 'tasks', 'chats']));
  await choices[0].run(); await settle();
  assert.deepEqual(posted().at(-1), {op: 'move', tile: 'chats', index: 2});
  assert.deepEqual(shown(host), ['tasks', 'chats']);
  keepHiddenPages({id: 'v1', hidden_pages: []});
  render(); await settle();
  assert.deepEqual(shown(host), kinds);
});
