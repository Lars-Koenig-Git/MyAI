// Die Karte zu einem Änderungsvorschlag im Chat (myaiCodingCard.js): Unterschied nur als Text, Übernehmen → Rückgängig,
// Konflikt und Verwerfen, gegen einen Schein-Server nach dem Vertrag von myai/coding_routes.py. Das kleine DOM hier
// kennt kein HTML: wer innerHTML benutzt, lässt den Test scheitern.
import test, {beforeEach} from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFile} from 'node:fs/promises';

class Element {
  constructor(tag) {
    Object.assign(this, {tagName: tag.toUpperCase(), children: [], dataset: {}, attributes: {}, listeners: {}, className: '',
      hidden: false, disabled: false, text: ''});
  }
  set innerHTML(_value) { throw new Error('innerHTML darf nicht benutzt werden'); }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  get textContent() { return this.text + this.children.map(child => child.textContent).join(''); }
  set textContent(value) { this.children = []; this.text = String(value); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); }
  click() { if (!this.disabled) for (const handler of this.listeners.click || []) handler({}); }
}

const store = new Map();
Object.defineProperty(globalThis, 'localStorage', {configurable: true, value: {
  getItem: key => store.get(key) ?? null, setItem: (key, value) => store.set(key, value)}});
globalThis.document = {createElement: tag => new Element(tag), head: new Element('head'),
  getElementById(id) { return this.head.children.find(item => item.id === id) || null; }};
beforeEach(() => store.clear());

const {mountCodingProposal} = await import('../myai/web/js/myaiCodingCard.js');

const XSS = '<img src=x onerror=alert(1)>';
const ID = 'a'.repeat(32);
const sha = text => createHash('sha256').update(text).digest('hex');
const BEFORE = 'eins\nzwei\n';
const AFTER = `eins\n${XSS}\n`;
const proposal = (over = {}) => ({proposal_id: 'b'.repeat(32), workspace_id: ID, workspace_label: 'Webseite',
  rel_path: 'src/app.py', diff: `--- a/src/app.py\n+++ b/src/app.py\n@@ -1,2 +1,2 @@\n eins\n-zwei\n+${XSS}\n`,
  redacted: false, before_sha256: sha(BEFORE), after_sha256: sha(AFTER), existed: true, new_content: AFTER,
  summary: 'Änderung: 1 Zeile neu, 1 Zeile weg.', ...over});

// The answers of coding_routes.py for one file.
function fakeServer(content = BEFORE) {
  const server = {content, calls: [], undo: null, offline: false};
  const reply = (status, data) => ({ok: status < 400, status, json: async () => data});
  server.fetchImpl = async (url, init) => {
    if (server.offline) throw new TypeError('offline');
    const body = JSON.parse(init.body);
    server.calls.push({url, method: init.method, body});
    if (url.endsWith('/apply')) {
      if (body.expected_before_sha256 !== sha(server.content)) {
        return reply(409, {detail: 'Die Datei wurde in der Zwischenzeit verändert. Bitte die Änderung neu ansehen.'});
      }
      server.undo = {id: 'u1', before: server.content, after: body.expected_new_content};
      server.content = body.expected_new_content;
      return reply(200, {undo_id: 'u1', path: body.rel_path, existed: body.existed, after_sha256: sha(server.content)});
    }
    if (body.undo_id !== server.undo?.id) return reply(404, {detail: 'Diese Änderung lässt sich nicht mehr zurücknehmen.'});
    if (server.content !== server.undo.after) return reply(409, {detail: 'Die Datei wurde danach verändert.'});
    server.content = server.undo.before;
    server.undo = null;
    return reply(200, {path: 'src/app.py', removed: false, restored: true});
  };
  return server;
}

function* walk(node) {
  for (const child of node.children) if (!child.hidden) { yield child; yield* walk(child); }
}
const visible = card => [...walk(card)];
const text = card => visible(card).map(node => node.text).filter(Boolean).join('\n');
const keys = card => visible(card).filter(node => node.tagName === 'BUTTON').map(node => node.dataset.key);
// Until the card has its answer: while a request runs, its buttons are disabled.
async function settled(card) {
  do await new Promise(resolve => setTimeout(resolve, 1));
  while (visible(card).some(node => node.disabled));
}
async function press(card, key) {
  const node = visible(card).find(item => item.dataset.key === key);
  assert.ok(node, `no button ${key}`);
  node.click();
  await settled(card);
}
function mount(server = fakeServer(), over = {}) {
  const container = new Element('div');
  const toasts = [];
  const card = mountCodingProposal(container, {proposal: proposal(over), fetchImpl: server.fetchImpl,
    onToast: message => toasts.push(message)});
  return {server, container, card, toasts};
}

test('shows folder, file and the change, all as plain text', async () => {
  const {card, container, server} = mount(undefined, {workspace_label: XSS, rel_path: XSS});
  assert.equal(container.children[0], card);
  assert.ok(text(card).includes(`Projektordner: ${XSS}`));
  const lines = visible(card).filter(node => node.className.startsWith('coding-line '));
  assert.deepEqual(lines.map(node => [node.className.split('coding-line-')[1], node.textContent]),
    [['place', '… ab Zeile 1'], ['same', ' eins'], ['removed', '-zwei'], ['added', `+${XSS}`]]);
  assert.ok(!visible(card).some(node => ['IMG', 'SCRIPT'].includes(node.tagName)));
  assert.deepEqual(keys(card), ['apply', 'discard']);
  assert.equal(server.calls.length, 0, 'nothing is written by showing the card');
  assert.equal(document.head.children.filter(node => node.id === 'myai-coding-styles').length, 1);
  const source = await readFile(new URL('../myai/web/js/myaiCodingCard.js', import.meta.url), 'utf8');
  assert.doesNotMatch(source, /innerHTML|outerHTML|insertAdjacentHTML|document\.write/);
});

test('hidden passwords are named; a broken proposal shows nothing', () => {
  assert.match(text(mount(undefined, {redacted: true}).card), /verdeckt/);
  assert.doesNotMatch(text(mount(undefined, {proposal_id: 'c'}).card), /verdeckt/);
  for (const over of [{new_content: undefined}, {diff: 1}, {existed: 'ja'}, {before_sha256: null}, {existed: false}]) {
    const {card, container} = mount(undefined, over);
    assert.equal(card, null);
    assert.equal(container.children.length, 0);
  }
  assert.equal(mountCodingProposal(new Element('div'), {}), null);
});

test('Übernehmen sends exactly the shown change, Rückgängig takes it back', async () => {
  const {card, server, toasts} = mount();
  await press(card, 'apply');
  assert.equal(server.content, AFTER);
  assert.deepEqual(server.calls, [{url: `/api/myai/coding/workspaces/${ID}/apply`, method: 'POST', body: {
    rel_path: 'src/app.py', expected_before_sha256: sha(BEFORE), expected_new_content: AFTER, existed: true}}]);
  assert.match(text(card), /Übernommen\./);
  assert.deepEqual(keys(card), ['undo']);
  await press(card, 'undo');
  assert.equal(server.content, BEFORE);
  assert.deepEqual(server.calls[1], {url: `/api/myai/coding/workspaces/${ID}/undo`, method: 'POST', body: {undo_id: 'u1'}});
  assert.match(text(card), /Rückgängig gemacht\./);
  assert.deepEqual(keys(card), []);
  assert.deepEqual(toasts, ['Gespeichert: src/app.py', 'Rückgängig gemacht: src/app.py']);
});

test('a new file is applied without an earlier fingerprint', async () => {
  const calls = [];
  const {card} = mount({fetchImpl: async (_url, init) => {
    calls.push(JSON.parse(init.body));
    return {ok: true, status: 200, json: async () => ({undo_id: 'u1'})};
  }}, {existed: false, before_sha256: null});
  await press(card, 'apply');
  assert.deepEqual([calls[0].existed, calls[0].expected_before_sha256], [false, null]);
});

test('a file changed in between (409) is not overwritten and the card says so', async () => {
  const {card, server} = mount(fakeServer('von Hand geändert\n'));
  await press(card, 'apply');
  assert.equal(server.content, 'von Hand geändert\n');
  assert.match(text(card), /in der Zwischenzeit verändert.*Es wurde nichts überschrieben.*neuen Vorschlag/);
  assert.deepEqual(keys(card), ['discard']);
});

test('undo after a later change (409) keeps the button, an expired one (404) does not', async () => {
  const {card, server} = mount();
  await press(card, 'apply');
  server.content = 'danach geändert\n';
  await press(card, 'undo');
  assert.match(text(card), /danach verändert/);
  assert.deepEqual(keys(card), ['undo']);
  server.undo = null;
  await press(card, 'undo');
  assert.match(text(card), /nicht mehr zurücknehmen/);
  assert.deepEqual(keys(card), []);
  assert.deepEqual(keys(mount(server).card), []);
});

test('offline or refused: the change stays open and can be tried again', async () => {
  const {card, server} = mount();
  server.offline = true;
  await press(card, 'apply');
  assert.match(text(card), /nicht erreichbar/);
  server.offline = false;
  await press(card, 'apply');
  assert.equal(server.content, AFTER);
});

test('a double tap writes once', async () => {
  const {card, server} = mount();
  const apply = visible(card).find(node => node.dataset.key === 'apply');
  apply.click();
  for (const handler of apply.listeners.click) handler({});
  await settled(card);
  assert.equal(server.calls.length, 1);
});

test('a text that no longer fits its fingerprint is never sent', async () => {
  const {card, server} = mount(undefined, {new_content: 'etwas anderes\n'});
  await press(card, 'apply');
  assert.equal(server.calls.length, 0);
  assert.match(text(card), /nicht mehr vollständig/);
});

test('Verwerfen writes nothing and can be taken back', async () => {
  const {card, server} = mount();
  await press(card, 'discard');
  assert.match(text(card), /Verworfen, nichts gespeichert/);
  await press(card, 'bring-back');
  assert.deepEqual(keys(card), ['apply', 'discard']);
  assert.equal(server.calls.length, 0);
});

test('a chat opened again knows what was answered; another proposal is asked anew', async () => {
  const {card, server} = mount();
  await press(card, 'apply');
  const again = mount(server).card;
  assert.match(text(again), /Übernommen\./);
  assert.deepEqual(keys(mount(server, {proposal_id: 'c'.repeat(32)}).card), ['apply', 'discard']);
  await press(again, 'undo');
  assert.equal(server.content, BEFORE);
  assert.deepEqual(keys(mount(server).card), []);
  const other = {proposal_id: 'd'.repeat(32)};
  await press(mount(server, other).card, 'discard');
  assert.deepEqual(keys(mount(server, other).card), ['bring-back']);
});

test('the saved answer takes over a card whose request is still under way, so it cannot be applied twice', async () => {
  const server = fakeServer();
  let release;
  const held = new Promise(resolve => { release = resolve; });
  const {card} = mount({fetchImpl: async (...args) => { await held; return server.fetchImpl(...args); }});
  const apply = visible(card).find(node => node.dataset.key === 'apply');
  apply.click();
  const saved = mount(server); // the same proposal, drawn again with the saved answer
  assert.equal(saved.card, card);
  assert.equal(saved.container.children[0], card);
  release();
  await settled(card);
  assert.deepEqual(keys(card), ['undo']);
  assert.equal(server.calls.length, 1);
  assert.notEqual(mount(server).card, card, 'an answered card is drawn anew');
});
