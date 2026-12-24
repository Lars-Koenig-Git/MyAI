import test from 'node:test';
import assert from 'node:assert/strict';

// A small DOM: enough for the question card and its undo.
class Element {
  constructor(tag) {
    this.tag = tag; this.children = []; this.listeners = {}; this.textContent = ''; this.dataset = {};
    this.parent = null; this.disabled = false; this.className = '';
  }
  append(...items) { for (const item of items) { item.parent = this; this.children.push(item); } }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(item => item !== this); this.parent = null; }
  replaceChildren(...items) { this.children = []; this.append(...items); }
  get isConnected() { let node = this; while (node.parent) node = node.parent; return node.root === true; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  dispatchEvent() { return true; }
  setAttribute(name, value) { this[name] = value; }
  querySelectorAll() { return []; }
  click() { return this.listeners.click?.(); }
}
function all(node, out = []) { out.push(node); for (const child of node.children) all(child, out); return out; }
const byText = (node, text) => all(node).find(item => item.textContent === text);

const id = 'a'.repeat(32);
const result = 'b'.repeat(32);

async function setup(answerResponse) {
  globalThis.document = {createElement: tag => new Element(tag)};
  globalThis.CustomEvent = class { constructor(name, init) { this.name = name; this.detail = init?.detail; } };
  const calls = [];
  const entries = [{id, can_answer: true, status: 'wartet auf deine Erlaubnis'},
    {id: result, can_undo: true, status: 'ausgeführt'}];
  const fetchImpl = async (url, options = {}) => {
    calls.push({url, options});
    if (url.endsWith('/answer')) return {ok: true, status: 200, json: async () => answerResponse};
    if (url.endsWith('/undo')) return {ok: true, status: 200, json: async () => ({status: 'rückgängig gemacht'})};
    const own = entries.find(entry => url === `/api/myai/assistant/protocol/${entry.id}`);
    if (own) return {ok: true, status: 200, json: async () => ({entry: own})};
    return {ok: true, status: 200, json: async () => ({entries})};
  };
  const module = await import('../myai/web/js/myaiChatConfirmations.js');
  const wrap = new Element('div'); wrap.root = true;
  module.mountConfirmations(wrap, [{confirmation: {id, kind: 'ask', summary: 'Darf ich Aufgaben künftig direkt anlegen, ändern und löschen?',
    action: 'Aufgabe „Einkauf“ anlegen'}}], {isActive: () => true, fetchImpl});
  await new Promise(resolve => setTimeout(resolve, 0));
  return {wrap, calls};
}

test('the question offers three answers and only the click answers it', async () => {
  const {wrap, calls} = await setup({status: 'nur dieses Mal erlaubt', message: 'Nur dieses Mal erlaubt.',
    results: [{id: result, summary: 'Aufgabe „Einkauf“ angelegt', item: 'task-1'}], cards: []});
  assert.ok(byText(wrap, 'Darf ich Aufgaben künftig direkt anlegen, ändern und löschen?'));
  assert.ok(byText(wrap, 'Jetzt: Aufgabe „Einkauf“ anlegen'));
  for (const label of ['Ja, künftig ohne Fragen', 'Nur dieses Mal', 'Nein']) assert.ok(byText(wrap, label), label);
  assert.ok(!calls.some(call => call.url.endsWith('/answer')), 'nothing is answered on its own');
  await byText(wrap, 'Nur dieses Mal').click();
  const answer = calls.find(call => call.url.endsWith('/answer'));
  assert.equal(answer.url, `/api/myai/assistant/protocol/${id}/answer`);
  assert.deepEqual(JSON.parse(answer.options.body), {choice: 'once'});
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.ok(!byText(wrap, 'Nein'), 'the answers are gone after the click');
  assert.ok(byText(wrap, 'Nur dieses Mal erlaubt.'));
  assert.ok(byText(wrap, 'Aufgabe „Einkauf“ angelegt'), 'the change shows on the card');
  await byText(wrap, 'Rückgängig').click();
  assert.ok(calls.some(call => call.url === `/api/myai/assistant/protocol/${result}/undo`));
  assert.ok(byText(wrap, 'Rückgängig gemacht'));
});

const tick = (ms = 0) => new Promise(resolve => setTimeout(resolve, ms));
const staged = 'c'.repeat(32);
const waiting = {id: staged, can_confirm: true, status: 'wartet auf deine Freigabe',
  details: {old: 'Meine Lieblingsfrucht ist Sternapfel.'}};
const buttonsOf = wrap => all(wrap).filter(node => node.tag === 'button');

// A delete card with a fetch that answers its own request as `reply` says.
async function deleteCard(reply) {
  globalThis.document = {createElement: tag => new Element(tag)};
  const calls = [];
  const fetchImpl = async (url, options = {}) => {
    calls.push({url, options});
    if (options.method === 'POST') return {ok: true, status: 200, json: async () => ({status: 'ausgeführt'})};
    // The list never holds this request: it is older than the newest entries.
    if (url.includes('?limit=')) return {ok: true, status: 200, json: async () => ({entries: []})};
    return reply(url);
  };
  const module = await import('../myai/web/js/myaiChatConfirmations.js');
  const wrap = new Element('div'); wrap.root = true;
  module.mountConfirmations(wrap, [{confirmation: {id: staged, summary: 'Diese Erinnerung löschen?', label: 'Löschen'}}],
    {isActive: () => true, fetchImpl});
  return {wrap, calls, module};
}

for (const [name, reply] of [
  ['reading fails', async () => { throw new Error('offline'); }],
  ['the server fails', async () => ({ok: false, status: 500, json: async () => ({detail: 'Fehler'})})],
  ['the request is not found', async () => ({ok: false, status: 404, json: async () => ({detail: 'Eintrag nicht gefunden.'})})],
]) {
  test(`the delete card stays locked when ${name}`, async () => {
    const {wrap, calls, module} = await deleteCard(reply);
    await tick(400);
    assert.equal(calls.filter(call => call.url === `/api/myai/assistant/protocol/${staged}`).length, 2, 'it reads once more');
    assert.ok(buttonsOf(wrap).length === 2 && buttonsOf(wrap).every(button => button.disabled), 'both buttons locked');
    assert.ok(byText(wrap, module.NOT_LOADED), 'it says where to decide instead');
    await byText(wrap, 'Löschen').click();
    assert.ok(!calls.some(call => call.options.method === 'POST'), 'a click changes nothing');
  });
}

test('the delete card only works once its own request and the whole text are there', async () => {
  let arrive;
  const arrived = new Promise(resolve => { arrive = resolve; });
  const {wrap, calls} = await deleteCard(async () => {
    await arrived;
    return {ok: true, status: 200, json: async () => ({entry: waiting})};
  });
  await tick();
  assert.ok(buttonsOf(wrap).every(button => button.disabled), 'locked while loading');
  await byText(wrap, 'Löschen').click();
  assert.ok(!calls.some(call => call.options.method === 'POST'), 'a click before the text arrives changes nothing');
  arrive();
  await tick();
  assert.ok(byText(wrap, 'Meine Lieblingsfrucht ist Sternapfel.'), 'the whole memory shows, also when older than the list');
  assert.ok(buttonsOf(wrap).every(button => !button.disabled), 'then the buttons work');
  await byText(wrap, 'Löschen').click();
  assert.ok(calls.some(call => call.url === `/api/myai/assistant/protocol/${staged}/confirm`));
});

test('a waiting change whose text the server keeps but does not deliver stays locked', async () => {
  const {wrap, module} = await deleteCard(async () => ({ok: true, status: 200,
    json: async () => ({entry: {...waiting, details: {old: ''}}})}));
  await tick();
  assert.ok(buttonsOf(wrap).every(button => button.disabled));
  assert.ok(byText(wrap, module.NOT_LOADED));
});

test('the question stays locked until its request is loaded', async () => {
  globalThis.document = {createElement: tag => new Element(tag)};
  const calls = [];
  const fetchImpl = async (url, options = {}) => {
    calls.push({url, options});
    return {ok: false, status: 500, json: async () => ({})};
  };
  const module = await import('../myai/web/js/myaiChatConfirmations.js');
  const wrap = new Element('div'); wrap.root = true;
  module.mountQuestion(wrap, {id, summary: 'Darf ich Aufgaben künftig direkt anlegen, ändern und löschen?'}, {fetchImpl});
  await byText(wrap, 'Nur dieses Mal').click();
  await tick(400);
  assert.ok(buttonsOf(wrap).length === 3 && buttonsOf(wrap).every(button => button.disabled));
  assert.ok(byText(wrap, module.NOT_LOADED));
  assert.ok(!calls.some(call => call.url.endsWith('/answer')), 'nothing is answered');
});

test('an undo for a change made after a recent protocol read still appears', async () => {
  globalThis.document = {createElement: tag => new Element(tag)};
  const later = 'd'.repeat(32);
  const entries = [{id: result, can_undo: true, status: 'ausgeführt'}];
  const fetchImpl = async () => ({ok: true, status: 200, json: async () => ({entries: [...entries]})});
  const module = await import('../myai/web/js/myaiChatConfirmations.js');
  const wrap = new Element('div'); wrap.root = true;
  // The previous answer's undo read the protocol a moment ago ...
  module.mountUndo(wrap, [{id: result, summary: 'Gemerkt'}], {fetchImpl});
  await tick(5);
  // ... then the next answer changed something else.
  entries.push({id: later, can_undo: true, status: 'ausgeführt'});
  const next = new Element('div'); next.root = true;
  module.mountUndo(next, [{id: later, summary: 'Aufgabe angelegt'}], {fetchImpl});
  await tick();
  assert.ok(byText(next, 'Rückgängig'), 'the new change can be undone at its card');
});
