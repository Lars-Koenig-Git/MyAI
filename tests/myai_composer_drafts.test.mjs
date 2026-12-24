import {setImmediate as tick} from 'node:timers/promises';
import assert from 'node:assert/strict';
import test from 'node:test';
import {initComposerDrafts} from '../myai/web/js/myaiComposerDrafts.js';
import {slashKey} from '../myai/web/js/myaiChatCommands.js';

function store(initial = []) {
  const stored = new Map(initial.map(([key, text]) => [key, {text, revision: 'initial-' + key}]));
  const writes = [];
  const empty = {text: '', revision: null};
  const response = (value, status = 200) => ({ok: status === 200, status, json: async () => value});
  async function request(path, options) {
    if (options.method !== 'PUT') {
      const id = new URL(path, 'http://localhost').searchParams.get('session_id');
      return response(stored.get(id) || empty);
    }
    const {session_id: id, text, expected_revision: revision, writer, sequence} = JSON.parse(options.body);
    writes.push({id, text, revision, keepalive: options.keepalive});
    const current = stored.get(id) || empty;
    if (current.writer === writer ? sequence <= current.sequence : current.revision !== revision) {
      return response({}, 409);
    }
    const value = {text, revision: 'revision-' + writes.length, writer, sequence};
    stored.set(id, value);
    return response(value);
  }
  return {stored, writes, request, response};
}

function browser(request, options = {}) {
  globalThis.window = new EventTarget();
  globalThis.document = new EventTarget();
  const input = new EventTarget();
  input.value = '';
  const notice = {hidden: true};
  const controller = initComposerDrafts({input, notice, request, delay: 1, ...options});
  function type(text) {
    input.value = text;
    input.dispatchEvent(new Event('input'));
  }
  return {controller, input, notice, type, window};
}

test('each conversation and the new composer reopen their own locally saved text', async () => {
  const profile = store([['a', 'A stored draft']]);
  const {controller, input, type, notice} = browser(profile.request);
  controller.show('a');
  await tick();
  assert.equal(input.value, 'A stored draft');
  assert.equal(notice.hidden, true);
  type('Dictated text for A');
  assert.equal(await controller.saveNow(), true);
  assert.equal(notice.hidden, true);
  controller.show('b');
  await tick();
  assert.equal(input.value, '');
  controller.show(null);
  await tick();
  type('Unsent new question');
  assert.equal(await controller.saveNow(), true);
  controller.show('a');
  await tick();
  assert.equal(input.value, 'Dictated text for A');
  const reloaded = browser(profile.request);
  reloaded.controller.show(null);
  await tick();
  assert.equal(reloaded.input.value, 'Unsent new question');
  assert.deepEqual(profile.writes.map(row => [row.id, row.text]), [
    ['a', 'Dictated text for A'], [null, 'Unsent new question'],
  ]);
});

test('an old read finishing after a chat switch cannot reveal its text in the open composer', async () => {
  const profile = store([['a', 'Old chat only'], ['b', 'Current chat only']]);
  let release;
  const waiting = new Promise(resolve => { release = resolve; });
  const {controller, input} = browser(async (path, options) => {
    if (path.endsWith('=a')) await waiting;
    return profile.request(path, options);
  });
  controller.show('a');
  controller.show('b');
  await tick();
  assert.equal(input.value, 'Current chat only');
  release();
  await tick();
  assert.equal(input.value, 'Current chat only');
  assert.equal(profile.writes.length, 0);
});

test('a confirmed message clears only its matching text and carries a new edit into the created chat', async () => {
  const profile = store();
  const {controller, type, input} = browser(profile.request);
  controller.show(null);
  await tick();
  type('Message that is being sent');
  await controller.saveNow();
  type('Next question typed meanwhile');
  controller.sent(null, 'Message that is being sent', 'created');
  await controller.saveNow();
  await tick();
  assert.equal(input.value, 'Next question typed meanwhile');
  assert.equal(profile.stored.get('created').text, 'Next question typed meanwhile');
  assert.equal(profile.stored.get(null).text, '');
  controller.sent('created', 'Next question typed meanwhile', 'created');
  await controller.saveNow();
  assert.equal(input.value, '');
  assert.equal(profile.stored.get('created').text, '');
});

test('a concurrent edit keeps the other tab’s durable text and the current editable text', async () => {
  const profile = store([['a', 'Before editing']]);
  const {controller, input, type, notice} = browser(profile.request);
  controller.show('a');
  await tick();
  profile.stored.set('a', {text: 'From the other window', revision: 'other'});
  type('This window');
  assert.equal(await controller.saveNow(), false);
  assert.equal(input.value, 'This window');
  assert.equal(profile.stored.get('a').text, 'From the other window');
  assert.match(notice.textContent, /anderen Fenster/);
});

test('pagehide flushes a short draft with keepalive and large recognized text uses a normal request', async () => {
  const profile = store();
  const {controller, type, window} = browser(profile.request);
  controller.show('a');
  await tick();
  type('Finish this question later');
  window.dispatchEvent(new Event('pagehide'));
  await tick();
  assert.equal(profile.writes[0].keepalive, true);
  const long = '🌻'.repeat(19000);
  type(long);
  assert.equal(await controller.saveNow(), true);
  assert.equal(profile.writes.at(-1).keepalive, false);
  assert.equal(profile.stored.get('a').text, long);
});

for (const updated of [false, true]) {
  test(`pagehide protects ${updated ? 'a newer' : 'the same'} edit while a normal write is pending`, async () => {
    const profile = store();
    let start;
    let release;
    const started = new Promise(resolve => { start = resolve; });
    const waiting = new Promise(resolve => { release = resolve; });
    const {controller, type, window} = browser(async (path, options) => {
      if (options.method === 'PUT' && !options.keepalive) {
        start();
        await waiting;
      }
      return profile.request(path, options);
    });
    controller.show('a');
    await tick();
    type('First input');
    // Keep Node alive even when the only write is scheduled by the debouncer.
    const timeout = setTimeout(release, 500);
    await started;
    const expected = updated ? 'Latest input' : 'First input';
    if (updated) type(expected);
    window.dispatchEvent(new Event('pagehide'));
    await tick();
    try {
      assert.equal(profile.writes[0].keepalive, true);
      assert.equal(profile.stored.get('a').text, expected);
    } finally {
      clearTimeout(timeout);
      release();
    }
    await tick();
    assert.equal(profile.writes.length, 2);
    assert.equal(profile.stored.get('a').text, expected);
  });
}

test('reopening reads the stored draft again and ends a conflict instead of locking (U5 Nr. 36)', async () => {
  const profile = store([['a', 'first']]);
  const {controller, input, type, notice} = browser(profile.request);
  await controller.show('a');
  type('mine');
  assert.equal(controller.isSaved(), false);
  assert.equal(await controller.saveNow(), true);
  assert.equal(controller.isSaved(), true);
  // Another window saves; this one writes on top and gets the conflict.
  profile.stored.set('a', {text: 'from the other window', revision: 'other'});
  type('mine again');
  assert.equal(await controller.saveNow(), false);
  assert.equal(notice.hidden, false);
  assert.equal(controller.isSaved(), false);
  assert.equal(await controller.reload(), true);
  assert.equal(input.value, 'from the other window');
  assert.equal(notice.hidden, true);
  type('continued');
  assert.equal(await controller.saveNow(), true);
  assert.equal(profile.stored.get('a').text, 'continued');
  // A draft removed on the server (its mailbox was removed) reopens empty.
  profile.stored.delete('a');
  assert.equal(await controller.reload(), true);
  assert.equal(input.value, '');
});

test('a text too long for a draft says so plainly and stays in the input (Funktionsprüfung 3.12.)', async () => {
  const profile = store();
  const request = async (path, options) => (options.method === 'PUT' ? profile.response({}, 413) : profile.request(path, options));
  const {controller, input, notice, type} = browser(request);
  controller.show(null);
  await tick();
  type('x'.repeat(120000));
  assert.equal(await controller.saveNow(), false);
  assert.equal(notice.hidden, false);
  assert.equal(notice.textContent,
    'Dieser Text ist zu lang, um ihn als Entwurf zu sichern. Er bleibt im Eingabefeld, solange diese Seite offen ist.');
  assert.equal(input.value.length, 120000);
});

test('a key typed after „/“ is never stored as a draft (CA2a)', async () => {
  const profile = store();
  const {controller, type} = browser(profile.request, {withheld: slashKey});
  controller.show(null);
  await tick();
  // Typed letter by letter: the part before it is recognised may be stored for a moment …
  const key = '/setup 3f9a8b7c6d5e4f3a2b1c0d9e8f7a1b2c';
  type(key.slice(0, 19));
  assert.equal(await controller.saveNow(), true);
  assert.equal(profile.stored.get(null)?.text ?? profile.stored.get('null')?.text, key.slice(0, 19));
  // … and is replaced by an empty draft once it looks like a key; the key itself never goes out.
  type(key);
  assert.equal(await controller.saveNow(), true);
  assert.deepEqual(profile.writes.map(write => write.text), [key.slice(0, 19), '']);
  type(key + ' ');
  assert.equal(await controller.saveNow(), true);
  assert.equal(profile.writes.length, 2);
  type('Eine normale Frage');
  assert.equal(await controller.saveNow(), true);
  assert.deepEqual(profile.writes.map(write => write.text), [key.slice(0, 19), '', 'Eine normale Frage']);
});

test('a message on its way empties the input, stays stored, and comes back when it fails', async () => {
  const profile = store();
  const {controller, input, type} = browser(profile.request);
  controller.show('a');
  await tick();
  type('Frage an A');
  assert.equal(await controller.saveNow(), true);
  controller.sending('Frage an A');
  input.value = '';
  controller.show('b');
  await tick();
  assert.equal(input.value, '');
  assert.equal(profile.stored.get('a').text, 'Frage an A');
  controller.release('a', 'Frage an A');
  assert.equal(input.value, '', 'the other chat on screen is not touched');
  controller.show('a');
  await tick();
  assert.equal(input.value, 'Frage an A');
});

test('two new chats in a row keep their texts apart', async () => {
  const profile = store();
  const {controller, input, type} = browser(profile.request);
  controller.show(null);
  await tick();
  type('Erste Frage');
  assert.equal(await controller.saveNow(), true);
  controller.sending('Erste Frage');
  input.value = '';
  controller.detach('new:1');
  controller.show(null);
  await tick();
  type('Zweite Frage');
  assert.equal(await controller.saveNow(), true);
  controller.sent('new:1', 'Erste Frage', 'a');
  await tick();
  assert.equal(input.value, 'Zweite Frage');
  assert.equal(profile.stored.get(null).text, 'Zweite Frage');
  assert.equal(profile.stored.get('a')?.text || '', '');
});

test('a further new chat stands next to the unsent text of a new chat', async () => {
  const profile = store([[null, 'Angefangener Text']]);
  const {controller, input, type} = browser(profile.request);
  controller.show('a');
  controller.aside('new:2');
  controller.show('new:2');
  await tick();
  assert.equal(input.value, '');
  type('Arbeitsweise ausführen');
  controller.sending('Arbeitsweise ausführen');
  input.value = '';
  controller.sent('new:2', 'Arbeitsweise ausführen', 'b');
  await tick();
  assert.equal(profile.stored.get(null).text, 'Angefangener Text');
  controller.show(null);
  await tick();
  assert.equal(input.value, 'Angefangener Text');
  assert(!profile.stored.has('new:2'), 'nothing is stored under the number of a tab');
});

test('the text of a further new chat can be kept and comes back after loading again', async () => {
  const before = browser(store().request);
  before.controller.aside('c2');
  before.controller.show('c2');
  before.type('Angefangen im Projekt');
  assert.equal(before.controller.own('c2'), 'Angefangen im Projekt');
  before.controller.sending('Angefangen im Projekt');
  assert.equal(before.controller.own('c2'), '', 'on its way it is no draft');
  const after = browser(store().request);
  after.controller.own('c5', 'Angefangen im Projekt');
  after.controller.show('c5');
  await tick();
  assert.equal(after.input.value, 'Angefangen im Projekt');
  assert.equal(after.controller.own(null), '');
});

test('what was begun in an answering new chat goes on with it and leaves the next new chat empty', async () => {
  const profile = store();
  const {controller, input, type} = browser(profile.request);
  controller.show(null);
  await tick();
  type('Mail aus Chat A');
  assert.equal(await controller.saveNow(), true);
  controller.detach('new:1');
  // The next new chat never opens it.
  controller.move('new:1', 'a');
  for (let wait = 0; wait < 5; wait++) await tick();
  assert.equal(profile.stored.get('a').text, 'Mail aus Chat A');
  assert.equal(profile.stored.get(null).text, '');
  controller.show(null);
  await tick();
  assert.equal(input.value, '');
});

test('a message found stored after loading the page again uses up its draft only if it is the same text', async () => {
  const profile = store([['a', 'Gesendet'], ['b', 'Noch nicht']]);
  const {controller} = browser(profile.request);
  controller.show(null);
  await controller.settle('a', 'Gesendet');
  await controller.settle('b', 'Gesendet');
  await tick();
  await tick();
  assert.equal(profile.stored.get('a').text, '');
  assert.equal(profile.stored.get('b').text, 'Noch nicht');
});

test('the draft of the chat beside can be read without showing it', async () => {
  const profile = store([['a', 'Links'], ['b', 'Rechts']]);
  const {controller, input, type} = browser(profile.request);
  controller.show('a');
  await controller.ready();
  assert.equal(await controller.peek('b'), 'Rechts');
  assert.equal(input.value, 'Links');
  type('Links weiter');
  controller.show('b');
  await controller.ready();
  assert.equal(await controller.peek('a'), 'Links weiter');
  assert.equal(input.value, 'Rechts');
});
