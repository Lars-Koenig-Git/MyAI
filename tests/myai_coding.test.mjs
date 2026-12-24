// Projektordner (myaiCoding.js): Ordner hinzufügen und entfernen, Datei lesen → Vorschau → Übernehmen → Rückgängig,
// Konflikte und lesende Prüfungen, gegen einen Schein-Server nach dem Vertrag von myai/coding_routes.py. Das kleine DOM
// hier kennt kein HTML: wer innerHTML benutzt, lässt den Test scheitern, und jeder Text kann nur als Text ankommen.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

class TextNode {
  constructor(text) { this.data = String(text); this.parent = null; this.children = []; this.dataset = {}; }
  get textContent() { return this.data; }
}

class Element {
  constructor(tag) {
    Object.assign(this, {tagName: tag.toUpperCase(), children: [], dataset: {}, attributes: {}, listeners: {}, className: '',
      parent: null, value: '', disabled: false, hidden: false, readOnly: false});
  }
  set innerHTML(_value) { throw new Error('innerHTML darf nicht benutzt werden'); }
  get innerHTML() { throw new Error('innerHTML darf nicht benutzt werden'); }
  set outerHTML(_value) { throw new Error('outerHTML darf nicht benutzt werden'); }
  insertAdjacentHTML() { throw new Error('insertAdjacentHTML darf nicht benutzt werden'); }
  append(...items) {
    for (const item of items) {
      const node = typeof item === 'string' ? new TextNode(item) : item;
      node.parent = this;
      this.children.push(node);
    }
  }
  replaceChildren(...items) {
    for (const child of this.children) child.parent = null;
    this.children = [];
    this.append(...items);
  }
  get textContent() { return this.children.map(child => child.textContent).join(''); }
  set textContent(value) { this.replaceChildren(); if (String(value)) this.append(String(value)); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; }
  addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); }
  dispatch(type) {
    const event = {type, target: this, preventDefault() {}};
    for (const handler of this.listeners[type] || []) handler(event);
  }
  click() { if (!this.disabled) this.dispatch('click'); }
  focus() {}
}

globalThis.document = {createElement: tag => new Element(tag), head: new Element('head')};

const {CHECKS, CODING_API, CODING_CSS, diffLines, mountCoding} = await import('../myai/web/js/myaiCoding.js');

// ---------------------------------------------------------------- Helpers

function* walk(node) {
  for (const child of node.children || []) {
    yield child;
    yield* walk(child);
  }
}
const all = (root, test) => [...walk(root)].filter(test);
const byKey = (root, key) => all(root, node => node.dataset?.key === key)[0] || null;
const byClass = (root, name) => all(root, node => String(node.className || '').split(' ').includes(name));
// Visible: neither the node nor anything above it is hidden.
const shown = node => Boolean(node) && (!node.hidden && (!node.parent || shown(node.parent)));
const seen = (root, text) => all(root, node => node.textContent === text).some(shown);
const flush = () => new Promise(resolve => setTimeout(resolve, 5));
const XSS = '<img src=x onerror=alert(1)>';

function type(node, value) {
  node.value = value;
  node.dispatch('input');
}
async function press(root, key) {
  const node = byKey(root, key);
  assert.ok(node, `no control ${key}`);
  assert.ok(shown(node), `${key} is not visible`);
  assert.ok(!node.disabled, `${key} is disabled`);
  node.click();
  await flush();
}

const ID = 'a'.repeat(32);
const sha = text => `sha:${text}`;

// A stand-in for /api/myai/coding following coding_routes.py: same paths, bodies, answers and status codes.
function fakeServer({folders = [{id: ID, label: 'Webseite', path: '/home/u/web'}], files = {'src/app.py': 'def main():\n    return 1\n'},
  forbidden = false} = {}) {
  const server = {calls: [], folders: folders.map(item => ({...item})), files: {...files}, undo: new Map(), failList: 0,
    command: null, redacted: new Set()};
  let next = 1;
  const reply = (status, data) => ({ok: status < 400, status, json: async () => data});
  const refuse = (status, detail) => reply(status, {detail});
  server.fetchImpl = async (url, init = {}) => {
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    server.calls.push({url, method, body});
    assert.ok(url.startsWith(CODING_API), url);
    const path = url.slice(CODING_API.length).split('?')[0];
    if (forbidden) return refuse(403, 'Projektordner darf nur nutzen, wer auf diesem Gerät Befehle ausführen darf.');
    if (path === '/workspaces' && method === 'GET') {
      if (server.failList) return refuse(server.failList, 'Kaputt.');
      return reply(200, {workspaces: server.folders});
    }
    if (path === '/workspaces' && method === 'POST') {
      assert.deepEqual(Object.keys(body), ['label', 'path']);
      if (body.path === '/') return refuse(403, 'Dieser Ordner ist zu umfassend. Bitte wähle einen einzelnen Projektordner.');
      if (server.folders.some(item => item.path === body.path)) return refuse(409, 'Diesen Ordner hast du schon hinzugefügt.');
      if (!body.path.startsWith('/')) return refuse(400, 'Der Projektordner muss mit vollem Pfad angegeben sein.');
      const item = {id: String(next++).padStart(32, '0'), label: body.label, path: body.path};
      server.folders.push(item);
      return reply(200, item);
    }
    const [, id, action = ''] = path.match(/^\/workspaces\/([^/]+)(?:\/(\w+))?$/) || [];
    if (!server.folders.some(item => item.id === id)) return refuse(404, 'Diesen Projektordner gibt es nicht.');
    if (!action && method === 'DELETE') {
      server.folders = server.folders.filter(item => item.id !== id);
      return reply(200, {removed: true});
    }
    if (action === 'files' && method === 'GET') return reply(200, {files: Object.keys(server.files).sort(), truncated: false});
    assert.equal(method, 'POST');
    if (action === 'command') {
      assert.deepEqual(Object.keys(body), ['argv']);
      if (server.command) return server.command;
      return reply(200, {argv: body.argv, exit_code: 0, timed_out: false, stdout: ` M src/app.py\n${XSS}\n`, stderr: '',
        duration_ms: 120});
    }
    if (action === 'read') {
      const content = server.files[body.rel_path];
      if (content === undefined) return refuse(404, 'Diese Datei gibt es nicht.');
      return reply(200, {path: body.rel_path, content, redacted: server.redacted.has(body.rel_path)});
    }
    if (action === 'propose') {
      assert.deepEqual(Object.keys(body), ['rel_path', 'new_content']);
      const before = server.files[body.rel_path];
      if (before === body.new_content) return refuse(400, 'Die Datei hat schon diesen Inhalt.');
      const added = body.new_content.split('\n').filter(line => !before.split('\n').includes(line));
      const removed = before.split('\n').filter(line => !body.new_content.split('\n').includes(line));
      const diff = [`--- a/${body.rel_path}`, `+++ b/${body.rel_path}`, '@@ -1,2 +1,2 @@', ' def main():',
        ...removed.map(line => `-${line}`), ...added.map(line => `+${line}`), ''].join('\n');
      return reply(200, {path: body.rel_path, diff, before_sha256: sha(before), after_sha256: sha(body.new_content), existed: true,
        added_lines: added.length, removed_lines: removed.length, redacted: false});
    }
    if (action === 'apply') {
      assert.deepEqual(Object.keys(body), ['rel_path', 'expected_before_sha256', 'expected_new_content', 'existed']);
      const before = server.files[body.rel_path];
      if (body.expected_before_sha256 !== sha(before)) {
        return refuse(409, 'Die Datei wurde in der Zwischenzeit verändert. Bitte die Änderung neu ansehen.');
      }
      server.files[body.rel_path] = body.expected_new_content;
      const undoId = `u${next++}`;
      server.undo.set(undoId, {path: body.rel_path, before, after: body.expected_new_content});
      return reply(200, {undo_id: undoId, path: body.rel_path, existed: true, after_sha256: sha(body.expected_new_content),
        undo_until: '2026-12-23T10:00:00Z'});
    }
    if (action === 'undo') {
      assert.deepEqual(Object.keys(body), ['undo_id']);
      const record = server.undo.get(body.undo_id);
      if (!record) return refuse(404, 'Diese Änderung lässt sich nicht mehr zurücknehmen.');
      if (server.files[record.path] !== record.after) {
        return refuse(409, 'Die Datei wurde danach verändert. MyAI nimmt die Änderung nicht zurück, damit sie bleibt.');
      }
      server.files[record.path] = record.before;
      server.undo.delete(body.undo_id);
      return reply(200, {path: record.path, removed: false, restored: true});
    }
    return assert.fail(`unknown ${method} ${url}`);
  };
  return server;
}

async function mount(options) {
  const server = options?.fetchImpl ? options : fakeServer(options);
  const panel = new Element('div');
  const coding = mountCoding(panel, {fetchImpl: server.fetchImpl, noteMs: 0});
  await coding.ready;
  return {server, panel, coding, card: coding.card};
}

async function openFile(card, path = 'src/app.py') {
  await press(card, `folder-${ID}`);
  await press(card, `file-${path}`);
  return byKey(card, 'content');
}

const posts = (server, action) => server.calls.filter(call => call.url.endsWith(`/${action}`));

// ---------------------------------------------------------------- Who sees it

test('without the right to run commands (403) the whole card stays away, without a message', async () => {
  const {card, server, panel} = await mount({forbidden: true});
  assert.equal(card.hidden, true);
  assert.equal(panel.children.length, 1);
  assert.equal(server.calls.length, 1);
  assert.equal(server.calls[0].url, `${CODING_API}/workspaces`);
  assert.doesNotMatch(card.textContent, /Befehle ausführen darf/);
});

test('the card shows for an allowed account, loads its stylesheet once and follows a lost right', async () => {
  const server = fakeServer();
  const {card, coding} = await mount(server);
  assert.equal(card.hidden, false);
  assert.equal(card.children[0].textContent, 'Projektordner (Programmieren)');
  assert.match(card.textContent, /Webseite\/home\/u\/web/);
  await mount(server);
  const links = document.head.children.filter(node => node.tagName === 'LINK');
  assert.deepEqual(links.map(node => node.href), [CODING_CSS]);
  server.failList = 403;
  await coding.load();
  assert.equal(card.hidden, true);
});

test('another failure shows the card with the reason and a way to try again', async () => {
  const server = fakeServer();
  server.failList = 500;
  const {card} = await mount(server);
  assert.equal(card.hidden, false);
  assert.ok(seen(card, 'Kaputt.'));
  server.failList = 0;
  await press(card, 'retry');
  assert.ok(byKey(card, `folder-${ID}`));
  assert.ok(!seen(card, 'Kaputt.'));
});

// ---------------------------------------------------------------- Folders

test('with no folder: one sentence and one button; add shows the German refusals and then the folder', async () => {
  const {card, server} = await mount({folders: []});
  assert.ok(shown(byKey(card, 'first-add')));
  assert.ok(!shown(byKey(card, 'add')));
  await press(card, 'first-add');
  const form = byClass(card, 'coding-form')[0];
  const submit = async (label, path) => {
    type(byKey(card, 'label'), label);
    type(byKey(card, 'path'), path);
    form.dispatch('submit');
    await flush();
  };
  await submit('', '/home/u/web');
  assert.ok(seen(card, 'Bitte gib einen Namen und den Ordner an.'));
  assert.equal(server.calls.length, 1, 'nothing was sent');
  await submit('Alles', '/');
  assert.ok(seen(card, 'Dieser Ordner ist zu umfassend. Bitte wähle einen einzelnen Projektordner.'));
  await submit('Rel', 'web');
  assert.ok(seen(card, 'Der Projektordner muss mit vollem Pfad angegeben sein.'));
  await submit('Webseite', '/home/u/web');
  assert.ok(!shown(form));
  assert.ok(seen(card, '„Webseite“ hinzugefügt.'));
  assert.ok(seen(card, 'Dateien & Änderungen: Webseite'), 'the new folder opens');
  assert.ok(seen(card, 'src/app.py'));
  await press(card, 'add');
  await submit('Zweimal', '/home/u/web');
  assert.ok(seen(card, 'Diesen Ordner hast du schon hinzugefügt.'));
});

test('remove says that the files stay, closes the open folder and can be taken back', async () => {
  const {card, server} = await mount();
  await press(card, `folder-${ID}`);
  await press(card, `remove-${ID}`);
  assert.deepEqual(server.folders, []);
  assert.equal(server.calls.find(call => call.method === 'DELETE').url, `${CODING_API}/workspaces/${ID}`);
  assert.ok(seen(card, '„Webseite“ entfernt. Dateien auf der Festplatte bleiben unberührt.'));
  assert.ok(!seen(card, 'Dateien & Änderungen: Webseite'));
  assert.equal(byKey(card, `remove-${ID}`), null);
  await press(card, 'restore-folder');
  assert.equal(server.folders.length, 1);
  assert.ok(seen(card, '„Webseite“ ist wieder da.'));
});

// ---------------------------------------------------------------- One change

test('read → preview → take over → undo, with exactly the bodies the routes expect', async () => {
  const {card, server} = await mount();
  const field = await openFile(card);
  assert.equal(field.value, 'def main():\n    return 1\n');
  assert.equal(field.readOnly, false);
  assert.equal(byKey(card, 'check').disabled, true, 'nothing changed yet');
  type(field, 'def main():\n    return 2\n');
  await press(card, 'check');
  assert.deepEqual(posts(server, 'propose')[0].body, {rel_path: 'src/app.py', new_content: 'def main():\n    return 2\n'});
  assert.ok(seen(card, 'Vorschau, noch nicht gespeichert: 1 Zeile neu, 1 Zeile weg.'));
  const diff = byClass(card, 'coding-diff')[0];
  assert.deepEqual(diff.children.map(line => [line.className.split(' ')[1], line.textContent]), [
    ['coding-line-place', '… ab Zeile 1'], ['coding-line-same', ' def main():'],
    ['coding-line-removed', '-    return 1'], ['coding-line-added', '+    return 2'],
  ]);
  assert.ok(!shown(byKey(card, 'check')), 'one main action: take over');
  assert.equal(server.files['src/app.py'], 'def main():\n    return 1\n', 'nothing written yet');
  await press(card, 'apply');
  assert.deepEqual(posts(server, 'apply')[0].body, {rel_path: 'src/app.py',
    expected_before_sha256: sha('def main():\n    return 1\n'), expected_new_content: 'def main():\n    return 2\n', existed: true});
  assert.equal(server.files['src/app.py'], 'def main():\n    return 2\n');
  assert.ok(seen(card, 'Gespeichert.'));
  assert.ok(seen(card, 'Zuletzt gespeichert: src/app.py'));
  assert.ok(!shown(diff));
  await press(card, 'undo');
  assert.deepEqual(Object.keys(posts(server, 'undo')[0].body), ['undo_id']);
  assert.equal(server.files['src/app.py'], 'def main():\n    return 1\n');
  assert.equal(byKey(card, 'content').value, 'def main():\n    return 1\n');
  assert.ok(seen(card, 'Rückgängig gemacht.'));
  assert.ok(!shown(byKey(card, 'undo')));
});

test('discard puts the file back into the field and can itself be taken back; typing drops an old preview', async () => {
  const {card, server} = await mount();
  const field = await openFile(card);
  type(field, 'neu\n');
  await press(card, 'check');
  await press(card, 'discard');
  assert.equal(field.value, 'def main():\n    return 1\n');
  assert.ok(!shown(byClass(card, 'coding-preview')[0]));
  await press(card, 'bring-back');
  assert.equal(field.value, 'neu\n');
  await press(card, 'check');
  type(field, 'noch anders\n');
  assert.ok(!shown(byKey(card, 'apply')), 'the preview no longer fits the field');
  assert.equal(posts(server, 'apply').length, 0);
});

test('Windows line ends stay: what is sent back has them again', async () => {
  const {card, server} = await mount({files: {'a.txt': 'eins\r\nzwei\r\n'}});
  const field = await openFile(card, 'a.txt');
  assert.equal(field.value, 'eins\nzwei\n');
  assert.equal(byKey(card, 'check').disabled, true);
  type(field, 'eins\ndrei\n');
  await press(card, 'check');
  assert.equal(posts(server, 'propose')[0].body.new_content, 'eins\r\ndrei\r\n');
});

test('typed text is still there after looking at another file', async () => {
  const {card} = await mount({files: {'a.txt': 'a\n', 'b.txt': 'b\n'}});
  const field = await openFile(card, 'a.txt');
  type(field, 'mein Text\n');
  await press(card, 'file-b.txt');
  assert.equal(field.value, 'b\n');
  await press(card, 'file-a.txt');
  assert.equal(field.value, 'mein Text\n');
  assert.ok(seen(card, 'Dein noch nicht gespeicherter Text ist wieder da.'));
});

test('a file with hidden secrets can only be looked at', async () => {
  const server = fakeServer({files: {'config.ini': 'password=[entfernt]\n'}});
  server.redacted.add('config.ini');
  const {card} = await mount(server);
  const field = await openFile(card, 'config.ini');
  assert.equal(field.readOnly, true);
  assert.ok(!shown(byKey(card, 'check')));
  assert.ok(seen(card, 'Passwörter oder Schlüssel sind verdeckt ([entfernt]). Diese Datei lässt sich hier nur ansehen.'));
});

test('409 on take over: nothing is written, the reason is said and the current file can be loaded', async () => {
  const {card, server} = await mount();
  const field = await openFile(card);
  type(field, 'meins\n');
  await press(card, 'check');
  server.files['src/app.py'] = 'von außen\n';
  await press(card, 'apply');
  assert.equal(server.files['src/app.py'], 'von außen\n');
  assert.ok(seen(card, 'Die Datei wurde in der Zwischenzeit verändert. Bitte die Änderung neu ansehen.'));
  assert.equal(field.value, 'meins\n', 'the typed text stays');
  assert.ok(!shown(byKey(card, 'apply')));
  assert.ok(!shown(byKey(card, 'undo')));
  await press(card, 'load-current');
  assert.equal(field.value, 'von außen\n');
  await press(card, 'bring-back');
  assert.equal(field.value, 'meins\n');
});

test('409 on undo: the file changed outside stays as it is and the reason is said', async () => {
  const {card, server} = await mount();
  const field = await openFile(card);
  type(field, 'neu\n');
  await press(card, 'check');
  await press(card, 'apply');
  server.files['src/app.py'] = 'von Hand weiter\n';
  await press(card, 'undo');
  assert.equal(server.files['src/app.py'], 'von Hand weiter\n');
  assert.ok(seen(card, 'Die Datei wurde danach verändert. MyAI nimmt die Änderung nicht zurück, damit sie bleibt.'));
  await press(card, 'load-changed');
  assert.equal(field.value, 'von Hand weiter\n');
  // Too old or already gone: the offer to undo goes away.
  server.undo.clear();
  await press(card, 'undo');
  assert.ok(seen(card, 'Diese Änderung lässt sich nicht mehr zurücknehmen.'));
  assert.ok(!shown(byKey(card, 'undo')));
});

// ---------------------------------------------------------------- Checks

test('checks send fixed read only commands and show plain output, code and the note about tests', async () => {
  const {card, server} = await mount();
  await press(card, `folder-${ID}`);
  assert.ok(seen(card, 'Tests werden hier nicht gestartet, weil sie Projektcode ausführen.'));
  for (const item of CHECKS) await press(card, `run-${item.key}`);
  assert.deepEqual(posts(server, 'command').map(call => call.body.argv), [
    ['git', 'status'], ['git', 'diff'], ['git', 'log', '-n', '10', '--oneline'], ['ruff', 'check'],
  ]);
  const output = byClass(card, 'coding-output')[0];
  assert.ok(seen(output, 'ruff check: fertig mit Code 0 (0,1 s)'));
  const pre = all(output, node => node.tagName === 'PRE');
  assert.equal(pre.length, 1);
  assert.equal(pre[0].textContent, ` M src/app.py\n${XSS}\n`);
  assert.equal(all(card, node => node.tagName === 'IMG').length, 0);
  server.command = {ok: false, status: 404, json: async () => ({detail: 'Das Programm „ruff“ ist auf diesem Gerät nicht installiert.'})};
  await press(card, 'run-ruff');
  assert.ok(seen(output, 'ruff check: Das Programm „ruff“ ist auf diesem Gerät nicht installiert.'));
  server.command = {ok: true, status: 200, json: async () => ({argv: [], exit_code: -9, timed_out: true, stdout: '', stderr: '',
    duration_ms: 30000})};
  await press(card, 'run-diff');
  assert.ok(seen(output, 'git diff: abgebrochen, weil es zu lange dauerte (30 s)'));
  assert.ok(seen(output, 'Keine Ausgabe.'));
});

// ---------------------------------------------------------------- Safety and shape

test('file names, folder names and diff lines only ever arrive as text', async () => {
  const {card} = await mount({folders: [{id: ID, label: XSS, path: XSS}], files: {[XSS]: `${XSS}\n`}});
  const field = await openFile(card, XSS);
  type(field, `<script>alert(2)</script>\n`);
  await press(card, 'check');
  assert.ok(seen(card, XSS));
  assert.ok(seen(card, '+<script>alert(2)</script>'));
  assert.equal(all(card, node => ['IMG', 'SCRIPT'].includes(node.tagName)).length, 0);
  const js = await readFile(new URL('../myai/web/js/myaiCoding.js', import.meta.url), 'utf8');
  assert.doesNotMatch(js, /innerHTML|outerHTML|insertAdjacentHTML|document\.write/);
});

test('the diff keeps removed and added lines that start with dashes or pluses', () => {
  assert.deepEqual(diffLines('--- a/x\n+++ b/x\n@@ -1 +1 @@\n---- alt\n+++ neu\n\\ No newline at end of file\n'), [
    {kind: 'place', text: '… ab Zeile 1'}, {kind: 'removed', text: '---- alt'}, {kind: 'added', text: '+++ neu'},
    {kind: 'place', text: 'Am Ende fehlt ein Zeilenumbruch.'},
  ]);
});

test('every button and field can be named, and the card sits in the developer page', async () => {
  const {card} = await mount();
  await openFile(card);
  for (const node of all(card, one => one.tagName === 'BUTTON')) {
    assert.ok(node.textContent.trim() || node.getAttribute('aria-label'), node.dataset.key);
  }
  for (const node of all(card, one => ['INPUT', 'TEXTAREA'].includes(one.tagName))) {
    assert.ok(node.getAttribute('aria-label') || node.parent?.tagName === 'LABEL', node.dataset.key);
  }
  const developer = await readFile(new URL('../myai/web/js/myaiDeveloper.js', import.meta.url), 'utf8');
  assert.match(developer, /import \{mountCoding\} from '\.\/myaiCoding\.js\?v=/);
  assert.match(developer, /mountCoding\(panel\)/);
});

test('the stylesheet uses only shared design values and 44 px touch targets', async () => {
  const css = await readFile(new URL('../myai/web/css/coding.css', import.meta.url), 'utf8');
  const rules = css.replace(/\/\*[\s\S]*?\*\//g, '');
  assert.doesNotMatch(rules, /#[0-9a-f]{3,8}\b|rgba?\(/i, 'colours come from tokens.css');
  assert.doesNotMatch(rules, /font-family:(?!\s*var\()/, 'fonts come from tokens.css');
  assert.doesNotMatch(rules, /border-radius:\s*\d/, 'corners come from tokens.css');
  assert.match(rules, /min-height: 44px/);
  assert.match(rules, /@media \(max-width: 520px\)/);
});
