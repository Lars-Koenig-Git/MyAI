import test from 'node:test';
import assert from 'node:assert/strict';
import {register} from 'node:module';

// „Kopie anlegen …“ (myaiProjectCopy.js): the question, the message and its two buttons. The page's own dialogs and the
// server are stand-ins that answer the way ui.js and /api/projects/<id>/copy do.
const log = [];
globalThis.__copy = {log, answer: null};
const stubs = {
  ui: `export const styledPrompt = async (message, options) => { globalThis.__copy.log.push(['prompt', message, options]); return globalThis.__copy.answer; };
    export const showUndoToast = (text, undo, options) => globalThis.__copy.log.push(['toast', text, undo, options]);
    export const showToast = text => globalThis.__copy.log.push(['short', text]);
    export const showError = text => globalThis.__copy.log.push(['error', text]);`,
  myaiChatHome: `export const findProject = async match => { globalThis.__copy.log.push(['find', match.id]); return {id: match.id, name: 'Kopie'}; };
    export const showProject = async project => globalThis.__copy.log.push(['show', project.id]);`,
};
register('data:text/javascript,' + encodeURIComponent(`const stubs = ${JSON.stringify(stubs)};
export async function resolve(specifier, context, next) {
  const name = /^\\.\\/(\\w+)\\.js/.exec(specifier)?.[1];
  if (context.parentURL?.includes('/myaiProjectCopy.js') && name in stubs) {
    return {url: 'data:text/javascript,' + encodeURIComponent(stubs[name]), shortCircuit: true};
  }
  return next(specifier, context);
}`));

const {copyProject, copyText} = await import('../myai/web/js/myaiProjectCopy.js');

const calls = [];
let refusal = null;
globalThis.window = {myaiProjectPlace: {project: () => ({id: 'neu'}), leave: () => log.push(['leave'])}};
globalThis.fetch = async (path, options = {}) => {
  calls.push([options.method || 'GET', path, options.body ? JSON.parse(options.body) : null]);
  const fail = refusal && refusal(path, options);
  if (fail) return {ok: false, json: async () => ({detail: fail})};
  const body = path.endsWith('/undo') ? {removed: true}
    : options.method === 'POST' ? {project: {id: 'neu', name: 'Café – Februar', area: 'beispiel'}, undo: 'a'.repeat(64),
      counts: {files: 3, views: 2, documents: 1}}
      : {name: 'Café – Februar'};
  return {ok: true, json: async () => body};
};

test.beforeEach(() => { log.length = 0; calls.length = 0; refusal = null; globalThis.__copy.answer = null; });

test('the message names what came along, the plural right, and what there is not stays out', () => {
  assert.equal(copyText({files: 3, views: 2, documents: 1}, 'beispiel'), 'Kopie angelegt: 3 Dateien, 2 Ansichten, 1 Bericht. Chats wurden nicht kopiert.');
  assert.equal(copyText({files: 1, views: 0, documents: 2}, ''), 'Kopie angelegt: 1 Datei, 2 Dokumente. Chats wurden nicht kopiert.');
  assert.equal(copyText({files: 0, views: 1, documents: 0}, null), 'Kopie angelegt: 1 Ansicht. Chats wurden nicht kopiert.');
  assert.equal(copyText({files: 0, views: 0, documents: 0}, 'beispiel'), 'Kopie angelegt. Chats wurden nicht kopiert.');
  assert.equal(copyText(undefined, ''), 'Kopie angelegt. Chats wurden nicht kopiert.');
});

test('the name is asked with the proposal, the copy is made under the chosen one and the message has both buttons', async () => {
  globalThis.__copy.answer = '  Café   – Februar  ';
  let changed = 0;
  const made = await copyProject({id: 'p 1', name: 'Café – Januar', area: 'beispiel'}, {changed: () => { changed += 1; }});
  assert.equal(made.project.id, 'neu');
  assert.deepEqual(calls[0], ['GET', '/api/projects/p%201/copy', null]);
  const [, , options] = log.find(entry => entry[0] === 'prompt');
  assert.equal(options.defaultValue, 'Café – Februar');
  assert.equal(options.confirmText, 'Kopie anlegen');
  assert.deepEqual(calls[1], ['POST', '/api/projects/p%201/copy', {name: 'Café – Februar'}]);
  assert.equal(changed, 1);
  const [, text, undo, shown] = log.find(entry => entry[0] === 'toast');
  assert.equal(text, 'Kopie angelegt: 3 Dateien, 2 Ansichten, 1 Bericht. Chats wurden nicht kopiert.');
  assert.equal(shown.also.label, 'Öffnen');
  // „Öffnen“ shows the copy
  shown.also.onAction();
  for (let wait = 0; wait < 50 && !log.some(entry => entry[0] === 'show'); wait += 1) await new Promise(resolve => setTimeout(resolve, 2));
  assert.deepEqual(log.filter(entry => ['find', 'show'].includes(entry[0])), [['find', 'neu'], ['show', 'neu']]);
  // „Rückgängig“ sends what the copy answered with, leaves the copy if it is open and draws the lists again
  await undo();
  assert.deepEqual(calls[2], ['POST', '/api/projects/neu/copy/undo', {undo: 'a'.repeat(64)}]);
  assert.equal(changed, 2);
  assert.ok(log.some(entry => entry[0] === 'leave') && log.some(entry => entry[0] === 'short' && entry[1] === 'Kopie wieder entfernt.'));
});

test('cancelling makes nothing, and a refusal is said in the words of the server', async () => {
  globalThis.__copy.answer = null;
  assert.equal(await copyProject({id: 'p', name: 'x'}), null);
  assert.equal(calls.length, 1);  // only the proposal was asked for
  globalThis.__copy.answer = 'Belegt';
  refusal = (path, options) => options.method === 'POST' && 'Diesen Namen gibt es schon. Wähle bitte einen anderen.';
  assert.equal(await copyProject({id: 'p', name: 'x'}), null);
  assert.deepEqual(log.filter(entry => entry[0] === 'error'), [['error', 'Diesen Namen gibt es schon. Wähle bitte einen anderen.']]);
  assert.ok(!log.some(entry => entry[0] === 'toast'));
});

test('a copy that was worked in stays, and the person is told why', async () => {
  globalThis.__copy.answer = 'Neu';
  await copyProject({id: 'p', name: 'x'});
  const undo = log.find(entry => entry[0] === 'toast')[2];
  log.length = 0;
  refusal = path => path.endsWith('/undo') && 'In der Kopie wurde schon weitergearbeitet.';
  await undo();
  assert.deepEqual(log, [['error', 'In der Kopie wurde schon weitergearbeitet.']]);
});
