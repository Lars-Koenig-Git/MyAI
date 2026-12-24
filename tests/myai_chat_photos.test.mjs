import test from 'node:test';
import assert from 'node:assert/strict';
import {mountPhotoCards, photosMissing, photoSearches, savePhotoSearch, wordsLine, wordsOf} from '../myai/web/js/myaiChatPhotos.js';
import {FakeElement, allTexts, findByText, tick} from './support/fakeDom.mjs';

FakeElement.prototype.remove = function () { this.className = 'gone'; };
const READY = {ready: true, folders: [{}], photos: 30};
const answer = (body, ok = true) => ({ok, json: async () => body});
const settle = async () => { for (let i = 0; i < 6; i++) await tick(); };

function card(message, replies) {
  const wrap = new FakeElement('div');
  const calls = [];
  mountPhotoCards(wrap, message, {fetchImpl: async (url, options) => {
    calls.push([url, options?.body ? JSON.parse(options.body) : null]);
    return replies[url];
  }});
  return {wrap, calls};
}

test.beforeEach(() => { globalThis.document = {createElement: tag => new FakeElement(tag)}; });

test('the saved search and what MyAI searched on request, each once', () => {
  const event = (query, extra = {}) => ({tool: 'search_photos', exit_code: 0, chat_cards: {kind: 'photos', query}, ...extra});
  assert.deepEqual(photoSearches({role: 'assistant', metadata: {photo_search: {query: ' Urlaub '}}}), ['Urlaub']);
  assert.deepEqual(photoSearches({role: 'user', metadata: {photo_search: {query: 'Urlaub'}}}), []);
  assert.deepEqual(photoSearches({role: 'assistant', metadata: {tool_events: [event('Hund'), event('Hund'), event('See', {exit_code: 1}), {tool: 'manage_mail'}]}}), ['Hund']);
  assert.deepEqual(photoSearches({}), []);
});

test('eight pictures and the way to all of them', async () => {
  const items = Array.from({length: 12}, (_, index) => ({key: `f:${index}`, thumb: `/t/${index}`, url: `/u/${index}`}));
  const {wrap, calls} = card({role: 'assistant', metadata: {photo_search: {query: '<b>Urlaub</b>'}}},
    {'/api/photos/status': answer(READY), '/api/photos/search': answer({items, total: 23, waiting: 0})});
  await settle();
  assert.deepEqual(calls[1], ['/api/photos/search', {text: '<b>Urlaub</b>', limit: 8}]);
  assert.equal(wrap.querySelectorAll('.myai-photo-tile').length, 8);
  assert(findByText(wrap, 'Alle 23 ansehen') && findByText(wrap, 'Fotos: „<b>Urlaub</b>“'));
});

test('the person\'s own words show calmly as plain text, once, and only when there are any', async () => {
  assert.deepEqual(wordsOf({labels: ['hund', ' urlaub ', '', 5, null]}), ['hund', 'urlaub']);
  assert.deepEqual(wordsOf({labels: 'hund'}), []);
  assert.equal(wordsLine([{labels: []}, {}]), '');
  assert.equal(wordsLine([{labels: ['hund', 'strand']}, {labels: ['hund']}]), 'Deine Stichwörter: hund · strand');
  const many = [{labels: Array.from({length: 10}, (_, index) => `wort${index}`)}];
  assert(wordsLine(many).endsWith('wort7 und 2 weitere'));
  const items = [{key: 'f:0', thumb: '/t/0', labels: ['<b>hund</b>', 'strand']}, {key: 'f:1', thumb: '/t/1', labels: []}];
  const {wrap} = card({role: 'assistant', metadata: {photo_search: {query: 'Hund'}}},
    {'/api/photos/status': answer(READY), '/api/photos/search': answer({items, total: 2, waiting: 0})});
  await settle();
  assert(findByText(wrap, 'Deine Stichwörter: <b>hund</b> · strand'));
  const [first, second] = wrap.querySelectorAll('.myai-photo-tile');
  assert.equal(first.title, '<b>hund</b>, strand');
  assert(first.attributes['aria-label'].endsWith('Stichwörter: <b>hund</b>, strand'));
  assert.equal(second.title ?? '', '');
  assert(!second.attributes['aria-label'].includes('Stichwörter'));
});

test('no hit, no folder, not set up, phone: one sentence and one button each', async () => {
  const none = card({role: 'assistant', metadata: {photo_search: {query: 'Einhorn'}}},
    {'/api/photos/status': answer(READY), '/api/photos/search': answer({items: [], total: 0, waiting: 0})});
  await settle();
  assert(allTexts(none.wrap).includes('Keine passenden Fotos gefunden.') && findByText(none.wrap, 'In der Galerie suchen'));
  const empty = card({role: 'assistant', metadata: {photo_search: {query: 'Hund'}}},
    {'/api/photos/status': answer({ready: true, folders: [], photos: 0})});
  await settle();
  assert(findByText(empty.wrap, 'Fotoordner hinzufügen') && empty.calls.length === 1);
  assert.equal(photosMissing(READY, {phone: false}), null);
  assert.match(photosMissing({ready: false, folders: [], photos: 0}, {phone: false}).text, /noch nicht eingerichtet/);
  const pc = {state: 'ok', ready: true, folders: 1, photos: 30};
  assert.equal(photosMissing(pc, {phone: true}), null);
  for (const [status, words, button] of [
    [{state: 'unreachable'}, /nicht erreichbar/, 'Nochmal versuchen'],
    [{state: 'no_pc'}, /kein PC verbunden/, 'Geräte öffnen'],
    [{state: 'ok', ready: false}, /noch nicht eingerichtet/, 'Nochmal versuchen'],
    [{state: 'ok', ready: true, folders: 0, photos: 0}, /kein Fotoordner/, 'Nochmal versuchen'],
    [null, /nicht geklappt/, 'Nochmal versuchen'],
  ]) {
    const missing = photosMissing(status, {phone: true});
    assert.match(missing.text, words);
    assert.equal(missing.label, button);
  }
  assert.match(photosMissing(null, {phone: false}).text, /nicht erreichbar/);
});

test('/fotos keeps nothing when there is nothing to search, else the words in the open chat', async () => {
  const calls = [];
  const fetchImpl = status => async (url, options) => {
    calls.push([url, options?.body]);
    return url.endsWith('/status') ? answer(status) : answer({session_id: 's1'});
  };
  assert((await savePhotoSearch('Hund', {fetchImpl: fetchImpl({ready: true, folders: [], photos: 0})})).missing);
  assert.equal(calls.length, 1);
  assert.deepEqual(await savePhotoSearch('Hund', {sessionId: 's1', fetchImpl: fetchImpl(READY)}), {sessionId: 's1'});
  assert.deepEqual(JSON.parse(calls.at(-1)[1]), {text: 'Hund', session_id: 's1'});
  await assert.rejects(savePhotoSearch('Hund', {fetchImpl: async url => url.endsWith('/status') ? answer(READY)
    : answer({detail: {code: 'x', message: 'Warte kurz.'}}, false)}), /Warte kurz/);
});

test('on the phone the card asks the paired PC and says why when it cannot', async () => {
  const before = globalThis.navigator;
  Object.defineProperty(globalThis, 'navigator', {value: {userAgent: 'MyAIAndroid'}, configurable: true});
  try {
    const items = [{key: 'f:0', thumb: 'data:image/jpeg;base64,AA=='}];
    const found = card({role: 'assistant', metadata: {photo_search: {query: 'Hund'}}}, {
      '/api/photos/remote/status': answer({state: 'ok', ready: true, folders: 1, photos: 3}),
      '/api/photos/remote/search': answer({state: 'ok', items, total: 1, waiting: 0}),
    });
    await settle();
    assert.equal(found.wrap.querySelectorAll('.myai-photo-tile').length, 1);
    assert.deepEqual(found.calls.map(([url]) => url), ['/api/photos/remote/status', '/api/photos/remote/search']);
    const away = card({role: 'assistant', metadata: {photo_search: {query: 'Hund'}}},
      {'/api/photos/remote/status': answer({state: 'unreachable'})});
    await settle();
    assert(findByText(away.wrap, 'Nochmal versuchen') && allTexts(away.wrap).some(text => /nicht erreichbar/.test(text)));
    assert.equal(away.calls.length, 1);
  } finally {
    Object.defineProperty(globalThis, 'navigator', {value: before, configurable: true});
  }
});
