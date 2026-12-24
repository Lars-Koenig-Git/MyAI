import test from 'node:test';
import assert from 'node:assert/strict';
import { buildProposalRequest, createDocumentCollaboration, formatModelChoice, legacyReplacement, legacySuggestionStatus, locateProposal, proposalCanAccept, shiftRange, proposalMatchesDocument } from '../myai/web/js/documentCollaboration.js';
import { createEditorRecovery } from '../myai/web/js/documentRecovery.js';

test('the recovery checkpoint clears just the text that has been saved', async () => {
  const pending = [];
  const recovery = createEditorRecovery('http://localhost', () => {}, (url, request) =>
    new Promise(resolve => pending.push({ url, request, resolve })));
  const doc = { id: 'document', revision: 'a'.repeat(64), savedContent: 'saved', content: 'edit' };
  const initial = recovery.checkpoint(doc, { immediate: true });
  doc.content = 'newer edit';
  doc.savedContent = 'edit';
  doc.revision = 'b'.repeat(64);
  const latest = recovery.checkpoint(doc, { immediate: true, keepalive: true });
  assert.equal(pending[0].url, pending[1].url);
  assert.deepEqual(JSON.parse(pending[0].request.body), { content: 'edit', revision: 'a'.repeat(64), sequence: 1 });
  assert.deepEqual(JSON.parse(pending[1].request.body), { content: 'newer edit', revision: 'b'.repeat(64), sequence: 2 });
  assert.equal(pending[1].request.keepalive, true);
  pending[0].resolve({ ok: true, status: 204 });
  await initial;
  assert.equal(recovery.status(doc), '');
  pending[1].resolve({ ok: true, status: 204 });
  await latest;
  assert.equal(recovery.status(doc), 'protected');
  doc.savedContent = doc.content;
  const cleared = recovery.checkpoint(doc, { immediate: true });
  assert.equal(JSON.parse(pending[2].request.body).content, null);
  pending[2].resolve({ ok: true, status: 204 });
  await cleared;
  assert.equal(recovery.status(doc), '');
});

test('selection offsets stay in JavaScript UTF-16 units and pin the model choice', () => {
  const request = buildProposalRequest({
    selection: { start: 2, end: 6 },
    instruction: '  Make it clearer  ', revision: 7,
    model: { provider: 'openrouter', model: 'example/model', base_url: 'https://example.test', model_role: 'chat' },
  });
  assert.deepEqual(request, {
    expected_revision: '7', start: 2, end: 6, instruction: 'Make it clearer',
    provider: 'openrouter', model: 'example/model', base_url: 'https://example.test', model_role: 'chat',
  });
});

test('visible model identity includes exact model and endpoint host without URL credentials', () => {
  assert.equal(formatModelChoice({
    label: 'My provider', provider: 'openrouter', model: 'org/model',
    base_url: 'https://user:secret@example.test/v1?token=private',
  }), 'My provider · org/model · example.test');
});

test('proposal can be accepted only against its source revision and exact selected text', () => {
  const revision = 'a'.repeat(64);
  const proposal = { revision, start: 2, end: 5, original: 'cat' };
  assert.equal(proposalMatchesDocument(proposal, { revision, content: 'A cat sleeps' }), true);
  assert.equal(proposalMatchesDocument(proposal, { revision: 'b'.repeat(64), content: 'A cat sleeps' }), false);
  assert.equal(proposalMatchesDocument(proposal, { revision, content: 'A dog sleeps' }), false);
});

test('proposal comparison treats astral characters using textarea UTF-16 offsets', () => {
  const text = 'A 🐈 sleeps';
  const start = text.indexOf('🐈');
  const end = start + '🐈'.length;
  assert.equal(end - start, 2);
  const revision = 'c'.repeat(64);
  assert.equal(proposalMatchesDocument({ revision, start, end, original: '🐈' }, { revision, content: text }), true);
});

test('legacy suggestions are eligible only for a unique literal in the unchanged saved document', () => {
  const savedContent = 'A cat sleeps';
  const suggestion = { find: 'cat', replace: 'dog' };
  const state = {savedContent, content:savedContent};
  assert.equal(legacyReplacement(suggestion, state), 'A dog sleeps');
  assert.equal(legacyReplacement({...suggestion, replace:'$&'}, state), 'A $& sleeps');
  assert.equal(legacyReplacement({...suggestion, find:'aa'}, {savedContent:'aaa',content:'aaa'}), null);
  assert.equal(legacySuggestionStatus(suggestion, { savedContent, content: savedContent }), 'ready');
  assert.equal(legacySuggestionStatus(suggestion, { savedContent, content: 'A cat rests' }), 'stale');
  assert.equal(legacySuggestionStatus({ ...suggestion, find: 'a' }, { savedContent: 'a cat and a dog', content: 'a cat and a dog' }), 'ambiguous');
  assert.equal(legacySuggestionStatus({ ...suggestion, find: 'fox' }, { savedContent, content: savedContent }), 'stale');
  assert.equal(legacySuggestionStatus({ replace: 'dog' }, { savedContent, content: savedContent }), 'unknown');
});

test('a suggestion keeps its own place through other changes and is never guessed', () => {
  // Typing before it moves it, typing after it leaves it, typing inside it ends it.
  const before = 'Montag. Wir kommen am Montag.';
  const place = { start: 22, end: 28 };
  assert.equal(before.slice(place.start, place.end), 'Montag');
  assert.deepEqual(shiftRange(place, before, 'Hallo! ' + before), { start: 29, end: 35 });
  assert.deepEqual(shiftRange(place, before, before + ' Bis dann.'), place);
  assert.equal(shiftRange(place, before, 'Montag. Wir kommen am Dienstag.'), null);
  // The first "Montag" deleted elsewhere: the suggestion for the second one still points at it.
  const after = 'Wir kommen am Montag.';
  const moved = shiftRange(place, before, after);
  assert.equal(after.slice(moved.start, moved.end), 'Montag');
  // A suggestion for the deleted first "Montag" is gone, not moved to the second.
  assert.equal(shiftRange({ start: 0, end: 6 }, before, after), null);
  const proposal = { revision: 'a'.repeat(64), start: 2, end: 5, original: 'cat' };
  assert.equal(locateProposal(proposal, { revision: 'b'.repeat(64), content: 'Now: A cat sleeps' }), null);
  assert.equal(proposalCanAccept(proposal, { revision: 'b'.repeat(64), content: 'xA cat', savedContent: 'xA cat' }, { start: 3, end: 6 }), true);
});

test('accept guard protects unsaved edits outside the selected range', () => {
  const revision = 'd'.repeat(64);
  const proposal = { revision, start: 2, end: 5, original: 'cat' };
  assert.equal(proposalCanAccept(proposal, {
    id: 'doc-1', revision, content: 'A cat sleeps', savedContent: 'A cat sleeps',
  }), true);
  assert.equal(proposalCanAccept(proposal, {
    id: 'doc-1', revision, content: 'A cat sleeps now', savedContent: 'A cat sleeps',
  }), false);
});

test('an explicit chat edit prepares a proposal and a superseded chat cannot start it', async t => {
  const original = {document: globalThis.document, window: globalThis.window, fetch: globalThis.fetch};
  t.after(() => Object.assign(globalThis, original));
  const fields = new Map();
  const field = selector => {
    if (!fields.has(selector)) fields.set(selector, {dataset:{}, textContent:'', value:'', append() {}, replaceChildren() {}});
    return fields.get(selector);
  };
  const panel = {hidden:true, isConnected:true, setAttribute() {}, querySelector:field};
  const content = 'Ein Satz.';
  const doc = {id:'doc-1', revision:'d'.repeat(64), content, language:'markdown'};
  globalThis.document = {
    getElementById: id => ({
      'doc-editor-pane':{}, 'doc-editor-wrap':{before() {}}, 'doc-proposal-styles':{},
      'doc-editor-textarea':{value:content, selectionStart:0, selectionEnd:content.length},
    })[id],
    createElement: name => name === 'section' ? panel : {dataset:{}},
  };
  globalThis.window = {
    addEventListener() {},
    async __myaiDocumentModel() { return {provider:'fixture', model:'test', base_url:'https://example.test'}; },
  };
  const calls = [];
  let holdList = false;
  let holdGeneration = false;
  let releaseList;
  let releaseGeneration;
  globalThis.fetch = async (url, options = {}) => {
    if (!options.method) {
      if (holdList) await new Promise(resolve => { releaseList = resolve; });
      return {ok:true, json:async () => ({proposals:[]})};
    }
    calls.push({url, request:JSON.parse(options.body)});
    const id = `draft-${calls.length}`;
    if (holdGeneration) await new Promise((resolve, reject) => {
      releaseGeneration = resolve;
      options.signal?.addEventListener('abort', () => reject(options.signal.reason), {once:true});
    });
    return {ok:true, json:async () => ({id, revision:doc.revision, start:0, end:content.length,
                                      original:content, replacement:'Kürzer.', state:'pending'})};
  };
  const editor = createDocumentCollaboration({getContext:() => doc, save:async () => true,
    apply:() => assert.fail('Preparing a proposal may not change the document')});
  assert.equal(await editor.open('Kürze den Satz', {generateNow:true}), true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].request.instruction, 'Kürze den Satz');
  assert.equal(calls[0].request.expected_revision, doc.revision);
  assert.equal(doc.content, content);
  assert.equal(field('[data-proposal-status]').textContent, 'Prüfe beide Fassungen, bevor du den Vorschlag übernimmst.');

  await editor.open('Ein anderer Chat', {generateNow:true, isCurrent:() => false});
  assert.equal(calls.length, 1);

  holdGeneration = true;
  const writing = editor.open('Kürze den Satz weiter', {generateNow:true});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.length, 2);
  holdList = true;
  const oldList = editor.refresh();
  releaseGeneration();
  await writing;
  releaseList();
  await oldList;
  assert.equal(field('[data-proposal-status]').textContent, 'Prüfe beide Fassungen, bevor du den Vorschlag übernimmst.');

  holdList = false;
  const controller = new AbortController();
  const stopped = editor.open('Diese Änderung stoppen', {
    generateNow:true, isCurrent:() => !controller.signal.aborted, signal:controller.signal,
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.length, 3);
  controller.abort();
  await stopped;
  assert.equal(field('[data-proposal-status]').textContent, '');
  assert.equal(doc.content, content);
});

test('without a selection a request covers the whole document; preview text must map uniquely', async t => {
  const original = {document: globalThis.document, window: globalThis.window, fetch: globalThis.fetch};
  t.after(() => Object.assign(globalThis, original));
  const fields = new Map();
  const field = selector => {
    if (!fields.has(selector)) fields.set(selector, {dataset:{}, textContent:'', value:'', append() {}, replaceChildren() {}});
    return fields.get(selector);
  };
  const panel = {hidden:true, isConnected:true, setAttribute() {}, querySelector:field};
  const content = 'Erster Satz. Zweiter Satz. Erster Satz.';
  const doc = {id:'doc-1', revision:'e'.repeat(64), content, language:'markdown'};
  const editor = {value:content, selectionStart:3, selectionEnd:3};
  const preview = {style:{display:'none'}, contains: node => node === 'preview-text'};
  let onSelection = null;
  let picked = '';
  globalThis.document = {
    getElementById: id => ({
      'doc-editor-pane':{}, 'doc-editor-wrap':{before() {}}, 'doc-proposal-styles':{},
      'doc-editor-textarea':editor, 'doc-md-preview':preview,
    })[id],
    createElement: name => name === 'section' ? panel : {dataset:{}},
    addEventListener: (name, handler) => { if (name === 'selectionchange') onSelection = handler; },
  };
  globalThis.window = {
    addEventListener() {},
    getSelection: () => ({rangeCount:1, anchorNode:'preview-text', toString: () => picked}),
    async __myaiDocumentModel() { return {provider:'fixture', model:'test', base_url:'https://example.test'}; },
  };
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    if (!options.method) return {ok:true, json:async () => ({proposals:[]})};
    const request = JSON.parse(options.body);
    calls.push(request);
    return {ok:true, json:async () => ({id:`p-${calls.length}`, revision:doc.revision, start:request.start, end:request.end,
      original:content.slice(request.start, request.end), replacement:'Kurz.', state:'pending'})};
  };
  const collaboration = createDocumentCollaboration({getContext:() => doc, save:async () => true, apply() {}});
  // Nothing marked: the whole document, not an error about a changed selection.
  await collaboration.open('Kürze den Text', {generateNow:true});
  assert.deepEqual([calls[0].start, calls[0].end], [0, content.length]);

  // Marked in the formatted view: used when the text occurs once.
  preview.style.display = '';
  picked = 'Zweiter Satz.';
  onSelection();
  await collaboration.open('Kürze den Satz', {generateNow:true});
  assert.deepEqual([calls[1].start, calls[1].end], [13, 26]);

  // Occurs twice: the person is asked to mark it while writing.
  picked = 'Erster Satz.';
  onSelection();
  await collaboration.open('Kürze den Satz', {generateNow:true});
  assert.equal(calls.length, 2);
  assert.equal(field('[data-proposal-status]').textContent, 'Bitte die Stelle noch einmal genau markieren.');
});

test('Vorschlag erstellen waits until the panel shows the chat model', async t => {
  const original = {document: globalThis.document, window: globalThis.window, fetch: globalThis.fetch};
  t.after(() => Object.assign(globalThis, original));
  const fields = new Map();
  const field = selector => {
    if (!fields.has(selector)) fields.set(selector, {dataset:{}, textContent:'', value:'', append() {}, replaceChildren() {}});
    return fields.get(selector);
  };
  const panel = {hidden:true, isConnected:true, setAttribute() {}, querySelector:field};
  const doc = {id:'doc-1', revision:'f'.repeat(64), content:'Ein Satz.', language:'markdown'};
  globalThis.document = {
    getElementById: id => ({
      'doc-editor-pane':{}, 'doc-editor-wrap':{before() {}}, 'doc-proposal-styles':{},
      'doc-editor-textarea':{value:doc.content, selectionStart:0, selectionEnd:doc.content.length},
    })[id],
    createElement: name => name === 'section' ? panel : {dataset:{}},
  };
  let answer;
  globalThis.window = {
    addEventListener() {},
    __myaiDocumentModel: () => new Promise((resolve, reject) => { answer = {resolve, reject}; }),
  };
  globalThis.fetch = async () => ({ok:true, json:async () => ({proposals:[]})});
  const settle = () => new Promise(resolve => setImmediate(resolve));
  const collaboration = createDocumentCollaboration({getContext:() => doc, save:async () => true, apply() {}});
  const button = field('[data-proposal-generate]');

  assert.equal(collaboration.open(''), true);
  await settle();
  assert.equal(button.disabled, true, 'no model shown yet: the button stays off');
  answer.resolve({provider:'fixture', model:'test', base_url:'https://example.test'});
  await settle();
  assert.equal(button.disabled, false);
  assert.equal(field('[data-proposal-model]').dataset.model, 'test');

  // A model that cannot be loaded leaves the button off; the line says why.
  collaboration.close();
  collaboration.open('');
  answer.reject(new Error('Das Chatmodell konnte noch nicht geladen werden.'));
  await settle();
  assert.equal(button.disabled, true);
  assert.equal(field('[data-proposal-model]').textContent, 'Das Chatmodell konnte noch nicht geladen werden.');
});
