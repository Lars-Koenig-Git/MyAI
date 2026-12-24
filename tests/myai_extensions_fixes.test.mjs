import test from 'node:test';
import assert from 'node:assert/strict';

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.dataset = {};
    this.listeners = {};
    this.classList = {
      _set: new Set(),
      add: (...c) => c.forEach(x => this.classList._set.add(x)),
      remove: (...c) => c.forEach(x => this.classList._set.delete(x)),
      toggle: (c, on) => (on ? this.classList._set.add(c) : this.classList._set.delete(c)),
      contains: c => this.classList._set.has(c),
    };
    this.style = {setProperty() {}};
    this.textContent = '';
  }
  append(...children) { this.children.push(...children); }
  appendChild(child) { this.children.push(child); return child; }
  replaceChildren(...children) { this.children = children; }
  setAttribute(name, value) { this[name] = value; }
  removeAttribute(name) { delete this[name]; }
  addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); }
  querySelector(selector) {
    if (selector === '#myai-protocol-list') return this._list || null;
    if (selector === '#myai-protocol-status') return this._status || null;
    return null;
  }
  querySelectorAll(selector) {
    if (selector === '.myai-protocol-entry') return this._list?.children || [];
    return [];
  }
  closest(selector) {
    if (selector === '.myai-protocol-entry') return this._entry || null;
    return null;
  }
  fire(name, extra = {}) {
    for (const fn of this.listeners[name] || []) fn({currentTarget: this, preventDefault() {}, ...extra});
  }
}

const events = [];
const listeners = new Map();
const toast = new Element('div');
toast.id = 'toast';
const chatHistory = new Element('div');
globalThis.MutationObserver = class { observe() {} };
globalThis.document = {
  createElement: tag => new Element(tag),
  getElementById: id => (id === 'toast' ? toast : id === 'chat-history' ? chatHistory : null),
  querySelector: () => null,
  querySelectorAll: () => [],
  addEventListener() {},
  body: new Element('body'),
};
globalThis.window = {
  innerWidth: 1280,
  addEventListener(name, fn) { (listeners.get(name) || listeners.set(name, []).get(name)).push(fn); },
  dispatchEvent(event) {
    events.push(event);
    for (const fn of listeners.get(event.type) || []) fn(event);
    return true;
  },
  requestAnimationFrame(fn) { fn(); },
};

const {initMyaiProtocol} = await import('../myai/web/js/myaiProtocol.js');
const {accessText, confirmProjectDeletion, hasStart, refreshExtensions} = await import('../myai/web/js/myaiExtensions.js');

const settle = () => new Promise(resolve => setTimeout(resolve, 15));

test('protocol undo with package_changed dispatches myai:extension-values', async () => {
  events.length = 0;
  const panel = new Element('div');
  const list = new Element('ul');
  const status = new Element('p');
  panel._list = list;
  panel._status = status;

  let entries = [
    {id: 'e1', area: 'local_package', action: 'beispiel:vergleich-aendern', summary: 'Test', status: 'ausgeführt', at: '2026-12-13T10:00:00', can_undo: true},
    {id: 'e2', area: 'local_todo', action: 'add', summary: 'Aufgabe', status: 'ausgeführt', at: '2026-12-13T10:00:00', can_undo: true},
  ];
  const fetchImpl = async (url, options = {}) => {
    if (url === '/api/myai/assistant/protocol' && !options.method) {
      return {ok: true, json: async () => ({entries})};
    }
    if (url === '/api/myai/assistant/protocol/e1/undo') {
      entries[0] = {...entries[0], status: 'rückgängig gemacht', can_undo: false};
      return {ok: true, json: async () => ({status: 'rückgängig gemacht', package_changed: true})};
    }
    if (url === '/api/myai/assistant/protocol/e2/undo') {
      return {ok: false, status: 409, json: async () => ({detail: 'Seitdem geändert.'})};
    }
    return {ok: true, json: async () => ({})};
  };

  initMyaiProtocol(panel, {fetchImpl});
  await settle();
  const row1 = list.children[0];
  const row2 = list.children[1];
  const undo1 = row1.children.find(c => c.className === 'myai-protocol-undo');
  const undo2 = row2.children.find(c => c.className === 'myai-protocol-undo');
  undo1._entry = row1;
  undo2._entry = row2;

  undo2.fire('click');
  await settle();
  assert.equal(events.filter(e => e.type === 'myai:extension-values').length, 0);

  undo1.fire('click');
  await settle();
  assert.equal(events.filter(e => e.type === 'myai:extension-values').length, 1);
});

test('host.start dispatches myai:extension-start and uploadProjectFiles handles partial failure without duplicates', async () => {
  events.length = 0;
  globalThis.__testHost = null;
  const webModule = 'data:text/javascript,' + encodeURIComponent(
    'export default function start(host) { globalThis.__testHost = host; host.start(() => {}); }'
  );
  const items = [{
    id: 'pkg1',
    name: 'Testpaket',
    version: 1,
    contract: 2,
    area: {name: 'Test', icon: '/icon.svg'},
    tiles: [{id: 't1', name: 'T1', default: true}],
    commands: [],
    connections: [],
    web: webModule,
    granted: true,
  }];

  const projectSources = [];
  // Like the server (upload_handler.save_upload): the same bytes give the same upload id, other bytes a new one.
  const uploadsByContent = new Map();
  globalThis.fetch = async (url, options = {}) => {
    if (url === '/api/myai/extensions') return {ok: true, json: async () => ({items})};
    if (url === '/api/projects/p1/files') {
      return {
        ok: true,
        json: async () => ({files: projectSources.map(s => ({id: s.id, kind: 'file', title: s.name, upload: s.id}))}),
      };
    }
    if (url === '/api/upload') {
      const file = options.body.get('files');
      if (file.name === 'bad.exe') {
        return {ok: false, status: 400, json: async () => ({detail: 'Dateityp nicht erlaubt.'})};
      }
      const content = await file.text();
      if (!uploadsByContent.has(content)) uploadsByContent.set(content, {id: `u${uploadsByContent.size + 1}`, name: file.name});
      const stored = uploadsByContent.get(content);
      return {ok: true, json: async () => ({files: [{id: stored.id, name: stored.name}]})};
    }
    if (url === '/api/projects/p1/sources') {
      const payload = JSON.parse(options.body);
      const name = [...uploadsByContent.values()].find(entry => entry.id === payload.reference).name;
      projectSources.push({id: payload.reference, name});
      return {ok: true, json: async () => ({id: payload.reference})};
    }
    return {ok: false, status: 404, json: async () => ({})};
  };

  await refreshExtensions();
  await settle();
  assert.equal(hasStart('pkg1'), true);
  const order = events.map(e => e.type);
  assert.ok(order.indexOf('myai:extensions-changed') < order.indexOf('myai:extension-start'));
  assert.ok(globalThis.__testHost);

  const big = {name: 'huge.pdf', size: 5 * 1024 * 1024};
  const bad = new File(['bad'], 'bad.exe');
  const good = new File(['a;b\n1;2\n'], 'good.csv', {type: 'text/csv'});
  const second = new File(['c;d\n3;4\n'], 'second.csv', {type: 'text/csv'});

  // Partial failure: huge.pdf + bad.exe filtered/reported, good.csv uploaded and project-files-changed fired.
  const firstResult = await globalThis.__testHost.uploadProjectFiles('p1', [big, good, bad]);
  assert.deepEqual(firstResult, [{id: 'u1', name: 'good.csv'}]);
  assert.equal(projectSources.length, 1);
  assert.ok(events.some(e => e.type === 'myai:project-files-changed' && e.detail.project === 'p1'));
  assert.ok(toast.children.some(c => c.textContent.includes('huge.pdf') && c.textContent.includes('bad.exe')));

  // Retry with good.csv + second.csv: good.csv is not duplicated.
  const retryResult = await globalThis.__testHost.uploadProjectFiles('p1', [good, second]);
  assert.deepEqual(retryResult, [{id: 'u1', name: 'good.csv'}, {id: 'u2', name: 'second.csv'}]);
  assert.deepEqual(projectSources, [{id: 'u1', name: 'good.csv'}, {id: 'u2', name: 'second.csv'}]);

  // Same name, new content (the February file after the January one): never the old file, a new one beside it.
  const february = new File(['a;b\n9;9\n'], 'good.csv', {type: 'text/csv'});
  assert.deepEqual(await globalThis.__testHost.uploadProjectFiles('p1', [february]), [{id: 'u3', name: 'good.csv'}]);
  assert.deepEqual(projectSources.map(source => source.id), ['u1', 'u2', 'u3'], 'the older file stays reachable');

  // Two files of the same name in one selection: each its own; the same content twice only once.
  const one = new File(['x\n1\n'], 'Monat.csv');
  const other = new File(['x\n2\n'], 'Monat.csv');
  const again = new File(['x\n1\n'], 'Monat.csv');
  assert.deepEqual((await globalThis.__testHost.uploadProjectFiles('p1', [one, other, again])).map(entry => entry.id), ['u4', 'u5']);
  assert.deepEqual(projectSources.map(source => source.id), ['u1', 'u2', 'u3', 'u4', 'u5']);
  clearTimeout(toast._hideTimer);
});

test('16b: storeImage keeps a picture as a file of the package\'s own Vorhaben only, checked by content and size', async () => {
  const host = globalThis.__testHost;
  assert.ok(host, 'the host of the test above');
  const calls = [];
  const linked = [];
  const names = [];
  let known = false;
  const removed = [];
  const upload = `${'c'.repeat(32)}.png`;
  let bitmaps = 0;
  globalThis.createImageBitmap = async () => { bitmaps += 1; return {width: 20, height: 20, close() {}}; };
  globalThis.fetch = async (url, options = {}) => {
    calls.push(url);
    if (url === '/api/myai/extensions/pkg1/area/projects') return {ok: true, json: async () => ({projects: [{id: 'p1', name: 'Café'}]})};
    if (url === '/api/myai/documents/images') {
      names.push(options.body.get('file').name);
      return {ok: true, json: async () => ({id: upload, url: `/api/upload/${upload}`, mime: 'image/png', size: 70, width: 20, height: 20})};
    }
    if (url === '/api/projects/p1/sources') {
      linked.push(JSON.parse(options.body));
      return {ok: true, json: async () => ({id: 'source-1', created: !known})};
    }
    if (url === '/api/projects/p1/sources/s1' && options.method === 'DELETE') {
      removed.push(url);
      return {ok: true, json: async () => ({removed: true})};
    }
    if (url === '/api/projects/p1/files') {
      return {ok: true, json: async () => ({files: [
        {id: 's1', kind: 'file', title: 'bild.png', upload},
        {id: 's2', kind: 'file', title: 'kasse.csv', upload: 'u9'},
        {id: 'd1', kind: 'document', title: 'Text'},
      ]})};
    }
    return {ok: false, status: 404, json: async () => ({})};
  };
  const png = new File([Uint8Array.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 0])], 'IMG_0001.png', {type: 'image/png'});
  events.length = 0;
  assert.deepEqual(await host.storeImage('p1', png, 'Anzeige Café Lindner 15.12.'), {id: upload, neu: true});
  assert.equal(bitmaps, 1, 'the picture is read and made ready once');
  assert.deepEqual(names, ['Anzeige Café Lindner 15.12.'], 'the name the person will see under „Dateien“ is sent');
  assert.deepEqual(linked, [{kind: 'file', reference: upload, picture: true}], 'a picture says so: the general way refuses photos');
  known = true;
  assert.deepEqual(await host.storeImage('p1', png), {id: upload, neu: false}, 'a picture the Vorhaben held already is not new');
  assert.equal(names.at(-1), 'bild');
  known = false;
  assert.ok(events.some(event => event.type === 'myai:project-files-changed' && event.detail.project === 'p1'));

  // Only the package's own Vorhaben, only pictures by their content, only up to 4 MB: nothing is sent before it is clear.
  const refused = async (project, file, pattern) => {
    calls.length = 0;
    await assert.rejects(() => host.storeImage(project, file), pattern);
    assert.equal(calls.includes('/api/myai/documents/images'), false, 'nothing is sent');
    assert.equal(calls.some(url => String(url).endsWith('/sources')), false);
  };
  await refused('p9', png, /gehört nicht zu diesem Bereich/);
  await refused('../x', png, TypeError);
  await refused('p1', 'kein Bild', TypeError);
  await refused('p1', new File([Uint8Array.from([0x25, 0x50, 0x44, 0x46, 0x2d, 0x31, 0x2e, 0x37, 0, 0, 0, 0])], 'ad.png', {type: 'image/png'}), /Nur Bilder/);
  await refused('p1', new File([Uint8Array.from([0, 0, 0, 0x18, 0x66, 0x74, 0x79, 0x70, 0x68, 0x65, 0x69, 0x63])], 'IMG.heic'), /JPEG/);
  const gif = new Uint8Array(4 * 1024 * 1024 + 1);
  gif.set([0x47, 0x49, 0x46, 0x38, 0x39, 0x61]);
  await refused('p1', new File([gif], 'big.gif', {type: 'image/gif'}), /größer als 4 MB/);

  // A server refusal (not a Vorhaben of an add-on, too big) says its sentence and fires nothing.
  const before = events.length;
  const plain = globalThis.fetch;
  globalThis.fetch = async (url, options) => url === '/api/projects/p1/sources'
    ? {ok: false, status: 415, json: async () => ({detail: 'Nur Bilder dieser Art.'})} : plain(url, options);
  await assert.rejects(() => host.storeImage('p1', png), /Nur Bilder dieser Art/);
  assert.equal(events.length, before);
  globalThis.fetch = plain;

  // Which pictures are still among the files (the page says „Bild nicht mehr da“ for the others).
  assert.deepEqual(await host.projectImages('p1'), [upload]);
  await assert.rejects(() => host.projectImages('p9'), /gehört nicht zu diesem Bereich/);

  // „Entfernen“ takes the picture out of the files (once), „Rückgängig“ puts it back by its id.
  events.length = 0;
  assert.equal(await host.removeImage('p1', upload), true);
  assert.deepEqual(removed, ['/api/projects/p1/sources/s1']);
  assert.equal(await host.removeImage('p1', `${'d'.repeat(32)}.png`), false, 'what is not among the files is left alone');
  assert.equal(removed.length, 1);
  assert.ok(events.some(event => event.type === 'myai:project-files-changed'));
  linked.length = 0;
  await host.restoreImage('p1', upload);
  assert.deepEqual(linked, [{kind: 'file', reference: upload, picture: true}]);
  await assert.rejects(() => host.restoreImage('p1', '../x'), TypeError);
  await assert.rejects(() => host.removeImage('p9', upload), /gehört nicht zu diesem Bereich/);
});

test('14a A3: importTable sends the file itself with progress, says the server\'s sentence and stops on cancel', async () => {
  assert.ok(globalThis.__testHost, 'the host of the test above');
  const sent = [];
  let answer = {status: 200, response: {upload: 'file:' + 'a'.repeat(64), name: 'kasse.csv', size: 9, large: false}};
  globalThis.XMLHttpRequest = class {
    constructor() { this.upload = {}; sent.push(this); }
    open(method, url) { this.method = method; this.url = url; }
    send(body) {
      this.body = body;
      if (answer === 'hold') return;
      this.upload.onprogress?.({loaded: 5, total: 9});
      Object.assign(this, answer);
      this.onload();
    }
    abort() { this.onabort?.(); }
  };
  events.length = 0;
  const file = new File(['a;b\n1;2\n'], 'Kasse März.csv');
  const progress = [];
  const kept = await globalThis.__testHost.importTable('p1', file, {onProgress: step => progress.push(step)});
  assert.equal(kept.upload, 'file:' + 'a'.repeat(64));
  assert.equal(sent[0].method, 'POST');
  assert.equal(sent[0].url, '/api/myai/tables/projects/p1/table-files?name=Kasse%20M%C3%A4rz.csv');
  assert.equal(sent[0].body, file, 'the file itself is the body, no form');
  assert.deepEqual(progress, [{state: 'uploading', sent: 0, total: file.size}, {state: 'uploading', sent: 5, total: 9}]);
  assert.ok(events.some(e => e.type === 'myai:project-files-changed' && e.detail.project === 'p1'));

  answer = {status: 413, response: {detail: 'Auf dem Handy lassen sich Tabellen bis 4 MB öffnen. Größere bitte am PC öffnen.'}};
  await assert.rejects(globalThis.__testHost.importTable('p1', file), /bis 4 MB öffnen/u);

  const tooBig = {name: 'riesig.csv', size: 64 * 1024 * 1024 + 1};
  const before = sent.length;
  await assert.rejects(globalThis.__testHost.importTable('p1', tooBig), /größer als 64 MB/u);
  assert.equal(sent.length, before, 'nothing is sent');

  answer = 'hold';
  const stop = new AbortController();
  const pending = globalThis.__testHost.importTable('p1', file, {signal: stop.signal});
  stop.abort();
  await assert.rejects(pending, error => error.cancelled === true && error.message === 'Abgebrochen. Es wurde nichts übernommen.');
  delete globalThis.XMLHttpRequest;
});

test('a refused command keeps its status and, while a table is prepared again, what it waits for', async () => {
  const answers = {
    zeilen: {status: 404, body: {detail: 'Diese Tabelle gibt es in diesem Vorhaben nicht mehr.'}},
    ordnung: {status: 409, body: {detail: 'Diese Spalte ist noch nicht eindeutig gelesen.'}},
    aufbau: {status: 409, body: {detail: 'Die Tabelle wird neu aufbereitet.', preparing: {job: 'j1', done: 0.4}}},
    kaputt: {status: 500},
  };
  globalThis.fetch = async url => {
    const name = String(url).split('/').pop();
    const answer = answers[name];
    if (!answer) return {ok: false, status: 404, json: async () => ({})};
    return {ok: false, status: answer.status, json: async () => answer.body ?? Promise.reject(new Error('kein JSON'))};
  };
  const caught = async command => globalThis.__testHost.run('p1', command, {}).then(() => null, error => error);
  const gone = await caught('zeilen');
  assert.equal(gone.status, 404);
  assert.equal(gone.message, 'Diese Tabelle gibt es in diesem Vorhaben nicht mehr.');
  assert.equal('preparing' in gone, false);
  const unclear = await caught('ordnung');
  assert.equal(unclear.status, 409);
  assert.equal('preparing' in unclear, false);
  const preparing = await caught('aufbau');
  assert.deepEqual([preparing.status, preparing.preparing], [409, {job: 'j1', done: 0.4}]);
  const broken = await caught('kaputt');
  assert.deepEqual([broken.status, broken.message], [500, 'Das hat gerade nicht geklappt.']);
  answers.imports = {status: 404, body: {detail: 'Diese Datei liegt nicht in diesem Vorhaben.'}};
  const notOpened = await globalThis.__testHost.openTable('p1', 'u1').then(() => null, error => error);
  assert.deepEqual([notOpened.status, notOpened.message], [404, 'Diese Datei liegt nicht in diesem Vorhaben.']);
});

test('the permission names what the package may really do, click and chat, its own changes included', () => {
  const beispiel = {id: 'beispiel', name: 'Beispiel', version: 1, contract: 2, area: {name: 'Beispiel', icon: '/i.svg'},
    commands: [{id: 'a', name: 'Noch offen zeigen'}, {id: 'b', name: 'Frage-Stand ändern'}]};
  const text = accessText(beispiel);
  assert.match(text, /Beispiel darf Vorhaben in diesem Bereich anlegen und umbenennen/);
  assert.match(text, /im Chat/);
  assert.match(text, /anzeigen, speichern und ändern/);
  assert.doesNotMatch(text, /Lesen/);
  assert.doesNotMatch(text, /Tabelle/);
  assert.match(accessText({...beispiel, tables: true}),
    /Außerdem darf es CSV- und Excel-Dateien lesen, die du in einem Vorhaben als Tabelle öffnest, und sich merken, wie sie zu lesen sind\./);
});

test('deleting a project or Vorhaben asks once, with what stays, what goes and the other devices', async () => {
  const part = () => Object.assign(new Element('x'), {removeEventListener() {}, focus() {}, after() {}, parentNode: null});
  const confirmDom = {
    'styled-confirm-overlay': Object.assign(part(), {parentNode: globalThis.document.body}),
    'styled-confirm-msg': part(), 'styled-confirm-title': part(), 'styled-confirm-ok': part(),
    'styled-confirm-cancel': part(), 'styled-confirm-alt': part(),
  };
  const previous = globalThis.document.getElementById;
  globalThis.document.getElementById = id => confirmDom[id] ?? previous(id);
  globalThis.document.removeEventListener = () => {};
  const ask = async (project, answer) => {
    const asked = confirmProjectDeletion(project);
    await settle();
    const text = confirmDom['styled-confirm-msg'].textContent;
    confirmDom[answer ? 'styled-confirm-ok' : 'styled-confirm-cancel'].fire('click');
    return {text, title: confirmDom['styled-confirm-title'].textContent, result: await asked};
  };
  try {
    // pkg1 („Test“) is installed by the test before: its Vorhaben name what the package kept as lost.
    const vorhaben = await ask({id: 'v', name: 'Café am Markt', area: 'pkg1'}, true);
    assert.equal(vorhaben.result, true);
    assert.equal(vorhaben.title, 'Vorhaben löschen');
    assert.match(vorhaben.text, /^Vorhaben „Café am Markt“ löschen, auch auf deinen anderen Geräten\? /);
    assert.match(vorhaben.text, /Chats, Dokumente und To-dos bleiben und liegen danach ohne Vorhaben\./);
    assert.match(vorhaben.text, /Mit gelöscht werden hochgeladene Dateien, Ordner, gesammelte Literatur und alles, was Test dazu gespeichert hat\./);
    const project = await ask({id: 'p', name: 'Sommerfest'}, false);
    assert.equal(project.result, false, 'Abbrechen keeps it');
    assert.match(project.text, /^Projekt „Sommerfest“ löschen, auch auf deinen anderen Geräten\? /);
    assert.match(project.text, /Mit gelöscht werden hochgeladene Dateien, Ordner und gesammelte Literatur\./);
  } finally {
    globalThis.document.getElementById = previous;
  }
});

test('the restore message distinguishes missing, partial and complete results', async () => {
  const {restoredText} = await import('../myai/web/js/myaiPackages.js');
  assert.match(restoredText(0, 3), /keine Einträge/);
  assert.match(restoredText(1, 3), /1 von 3/);
  assert.match(restoredText(3, 3), /wieder da/);
});

// ---------------------------------------------------------------- Paket 15 Weg C: ins Dokument einfügen, zurück zur Quelle

const toastAction = label => {
  const walk = node => (node.dataset?.toastAction === label ? node : node.children.map(walk).find(Boolean));
  return walk(toast);
};

test('Weg C: a text goes to the end of a document as one saved version and „Rückgängig“ takes exactly that version back', async () => {
  events.length = 0;
  globalThis.__testHostC = null;
  const webModule = 'data:text/javascript,' + encodeURIComponent(
    'export default function start(host) { globalThis.__testHostC = host; host.start(() => {}); }');
  const items = [{id: 'pkg3', name: 'Dokumentpaket', version: 1, contract: 2, area: {name: 'Test', icon: '/icon.svg'},
    tiles: [{id: 't1', name: 'T1', default: true}], commands: [], connections: [], web: webModule, granted: true}];
  const calls = [];
  const doc = {id: 'd2', title: 'Angebot Frühstück', language: 'markdown', is_active: true, project_id: 'p1',
    current_content: 'Wir bieten an.\n\n', revision: 'rev-1', version_count: 3};
  globalThis.fetch = async (url, options = {}) => {
    calls.push([options.method || 'GET', url, options.body ? JSON.parse(options.body) : null]);
    if (url === '/api/myai/extensions') return {ok: true, json: async () => ({items})};
    if (url.startsWith('/api/documents/library?')) {
      return {ok: true, json: async () => ({documents: [{id: 'd2', title: 'Angebot Frühstück', project_id: 'p1'},
        {id: 'x9', title: 'Anderes Vorhaben', project_id: 'p2'}, {id: 'd1', title: '', project_id: 'p1'}]})};
    }
    if (url === '/api/document/d2' && !options.method) return {ok: true, status: 200, json: async () => doc};
    if (url === '/api/document/d2' && options.method === 'PUT') {
      return {ok: true, status: 200, json: async () => ({...doc, revision: 'rev-2', version_count: 4})};
    }
    if (url === '/api/document/d2/restore/3') return {ok: true, status: 200, json: async () => ({...doc, revision: 'rev-3'})};
    if (url === '/api/document/other' && !options.method) return {ok: true, json: async () => ({...doc, id: 'other', project_id: 'p2'})};
    return {ok: false, status: 404, json: async () => ({})};
  };
  await refreshExtensions();
  await settle();
  const host = globalThis.__testHostC;

  assert.deepEqual(await host.documents('p1'), [{id: 'd2', title: 'Angebot Frühstück'}, {id: 'd1', title: 'Ohne Titel'}],
    'only the documents of this Vorhaben');
  assert.ok(calls.at(-1)[1].includes('language=markdown') && calls.at(-1)[1].includes('project=p1'));

  const quelle = {text: 'Quelle: Umsatz vormittags · kasse.csv · Stand 8.1.2026', kachel: 'c6ed70f6'};
  const saved = await host.createDocument('p1', {title: 'Umsatz', lines: ['Montag: 10,00 €'], quelle, ziel: 'd2'});
  assert.deepEqual(saved, {id: 'd2', title: 'Angebot Frühstück'});
  const put = calls.find(call => call[0] === 'PUT');
  assert.equal(put[2].expected_revision, 'rev-1');
  assert.equal(put[2].force_version, true, 'its own version: never merged into the person\'s typing');
  assert.equal(put[2].content, 'Wir bieten an.\n\nMontag: 10,00 €\n\n'
    + '[Quelle: Umsatz vormittags · kasse\\.csv · Stand 8\\.1\\.2026](#ansicht-p1-c6ed70f6)\n');
  assert.ok(toast.children.some(child => child.textContent === 'Steht jetzt in „Angebot Frühstück“.'));

  // Paket 18: was MyAI so einfügt, ist für den gemeinsamen Aufbau eine Stelle (Zahlenzeile und Quellenzeile): kein Hinweis.
  const {hinweise, parseForm} = await import('../myai/web/js/documentForm.js');
  const aufbau = `# Analyse\n\nArt: Analyse · 15.12.2026 · Aufwand: keiner\n\n## Aussagen\n\n${put[2].content}`;
  assert.equal(parseForm(aufbau).stellen.length, 1);
  assert.deepEqual(hinweise(aufbau), []);
  assert.deepEqual(hinweise(aufbau.replace(/\n\n\[Quelle.*\n$/, '\n')).map(eins => eins.art), ['quelle-fehlt'], 'ohne Quellenzeile fehlt die Quelle');

  toastAction('Rückgängig').listeners.click[0]({stopPropagation() {}, preventDefault() {}});
  await settle();
  const back = calls.find(call => call[1] === '/api/document/d2/restore/3');
  assert.deepEqual(back.slice(0, 1).concat([back[2]]), ['POST', {expected_revision: 'rev-2'}],
    'the version from before, only while the document still shows the inserted one');

  // Only a document of this Vorhaben, and only the fixed form of a source line.
  await assert.rejects(host.createDocument('p1', {title: 'x', lines: [], ziel: 'other'}), /gibt es nicht mehr/);
  await assert.rejects(host.createDocument('p1', {title: 'x', lines: [], ziel: 'd2',
    quelle: {text: 'Quelle', kachel: 'javascript:alert(1)'}}), /feste Form/);
  await assert.rejects(host.createDocument('p1/../x', {title: 'x', lines: []}), /feste Form/);
  // Eine Tabelle aus Text (höchstens 13 mal 13 Zellen) wird eine Markdown-Tabelle; ihre Zellen sind wie jeder Text maskiert.
  calls.length = 0;
  await host.createDocument('p1', {title: 'Vergleich', lines: ['Quellen'], ziel: 'd2',
    tabelle: {kopf: ['Betrieb', 'Preis'], zeilen: [['Café | Lindner', '6,50 €'], ['Haas', '']]},
    quelle: {text: 'Vergleich der Nachbarn in MyAI', kachel: 'vergleich'}});
  const tabelle = calls.find(call => call[0] === 'PUT')[2].content;
  assert.ok(tabelle.includes('| Betrieb | Preis |\n| --- | --- |\n| Café \\| Lindner | 6,50 € |\n| Haas |   |\n\nQuellen'), tabelle);
  assert.ok(tabelle.endsWith('(#ansicht-p1-vergleich)\n'));
  for (const schlecht of [{kopf: [], zeilen: []}, {kopf: ['a'], zeilen: [['a', 'b']]}, {kopf: ['a'], zeilen: [[1]]},
    {kopf: new Array(14).fill('a'), zeilen: []}, {kopf: ['a'], zeilen: [['x'.repeat(121)]]}]) {
    await assert.rejects(host.createDocument('p1', {title: 'x', lines: [], ziel: 'd2', tabelle: schlecht}), /feste Form/);
  }
  clearTimeout(toast._hideTimer);
});

test('Weg C: the link in a document opens one view tab of the person\'s own Vorhaben and nothing else', async () => {
  const {parseViewLink, viewLink, openViewLink} = await import('../myai/web/js/myaiExtensions.js');
  assert.equal(viewLink('p1', 'c6ed70f6'), '#ansicht-p1-c6ed70f6');
  assert.deepEqual(parseViewLink('#ansicht-p1-c6ed70f6'), {projectId: 'p1', kachel: 'c6ed70f6'});
  assert.deepEqual(parseViewLink('#ansicht-3f2b-4c11-a9e0-c6ed70f6'), {projectId: '3f2b-4c11-a9e0', kachel: 'c6ed70f6'});
  // Everything that is not exactly this form triggers nothing: other addresses, commands, scripts, other tiles' names.
  for (const fremd of ['', null, undefined, 42, '#document-abc', '#ansicht-p1-C6ED70F6', '#ansicht-p1-c6ed70f', '#ansicht-p1-c6ed70f6x',
    '#ansicht-p1-alle', '#ansicht-p1-c6ed70f6#x', 'javascript:alert(1)', 'https://x.example/#ansicht-p1-c6ed70f6',
    '#ansicht--c6ed70f6', '#ansicht-p1/../-c6ed70f6', '#ansicht-p1 -c6ed70f6', '/api/x#ansicht-p1-c6ed70f6']) {
    assert.equal(parseViewLink(fremd), null, String(fremd));
    assert.equal(await openViewLink(fremd), false, `${fremd} opens nothing`);
  }
  // A Vorhaben that is not the person's own (not in their list) opens nothing and says so.
  const asked = [];
  globalThis.fetch = async url => {
    asked.push(url);
    if (url.startsWith('/api/projects')) return {ok: true, json: async () => [{id: 'p1', name: 'Eigenes', area: 'pkg1'}]};
    return {ok: false, status: 404, json: async () => ({})};
  };
  const opened = [];
  globalThis.window.myaiTabs = {openExtension: (id, tile) => opened.push([id, tile])};
  globalThis.window.myaiProjectPlace = {open: async () => {}, shown: () => false};
  assert.equal(await openViewLink('#ansicht-fremd-c6ed70f6'), true);
  await settle();
  assert.deepEqual(opened, []);
  assert.ok(asked.some(url => url.startsWith('/api/projects')), 'it asked for the person\'s own Vorhaben only');
  assert.ok(toast.children.some(child => child.textContent === 'Diese Ansicht gibt es nicht mehr.'));
  delete globalThis.window.myaiTabs;
  delete globalThis.window.myaiProjectPlace;
  clearTimeout(toast._hideTimer);
});

test('Paket 18: der Anker kennt nur Kachel, Aktion oder Vergleich mit optional einem Feld; fremder Text löst nichts anderes aus', async () => {
  const {parseViewLink, openViewLink} = await import('../myai/web/js/myaiExtensions.js');
  assert.deepEqual(parseViewLink('#ansicht-p1-vergleich'), {projectId: 'p1', kachel: 'vergleich'});
  assert.deepEqual(parseViewLink('#ansicht-p1-aktion'), {projectId: 'p1', kachel: 'aktion'});
  assert.deepEqual(parseViewLink('#ansicht-p1-vergleich.z-abcde-fgh23'), {projectId: 'p1', kachel: 'vergleich', feld: 'z-abcde-fgh23'});
  for (const fremd of ['#ansicht-p1-vergleich.z-abcde-fgh23x', '#ansicht-p1-vergleich.z-abcde', '#ansicht-p1-vergleich.../x',
    '#ansicht-p1-vergleich.z-abcde-fgh23.x', '#ansicht-p1-auftritte', '#ansicht-p1-alle', '#ansicht-p1-vergleich?x=1',
    '#ansicht-p1-c6ed70f6.z-abcde-fgh23', '#ansicht-p1-aktion.z-abcde-fgh23', '#ansicht-p1-aktion?x=1', '#ansicht-p1-Aktion',
    'javascript:alert(1)#ansicht-p1-vergleich', '#ansicht-p1-vergleich.z-ABCDE-fgh23']) {
    assert.equal(parseViewLink(fremd), null, fremd);
    assert.equal(await openViewLink(fremd), false, `${fremd} öffnet nichts`);
  }
  const opened = [];
  const asked = [];
  globalThis.fetch = async url => {
    asked.push(url);
    if (url.startsWith('/api/projects')) return {ok: true, json: async () => [{id: 'p1', name: 'Eigenes', area: 'pkg1'}]};
    return {ok: false, status: 404, json: async () => ({})};
  };
  globalThis.window.myaiTabs = {openExtension: (id, tile) => opened.push([id, tile])};
  globalThis.window.myaiProjectPlace = {open: async () => {}, shown: () => false};
  // Ein Vorhaben, das nicht der Person gehört, öffnet nichts, auch mit der festen Form.
  assert.equal(await openViewLink('#ansicht-fremd-vergleich.z-abcde-fgh23'), true);
  await settle();
  assert.deepEqual(opened, []);
  assert.ok(toast.children.some(child => child.textContent === 'Diese Ansicht gibt es nicht mehr.'));
  assert.deepEqual(asked, ['/api/projects?areas=true'], 'es wird nur die eigene Liste gelesen');
  delete globalThis.window.myaiTabs;
  delete globalThis.window.myaiProjectPlace;
  clearTimeout(toast._hideTimer);
});

test('Paket 18: die Seite liest für die Hinweise nur ansicht im eigenen Projekt; „Übernehmen“ und „Alle übernehmen“ sind eine Fassung mit Rückgängig', async () => {
  events.length = 0;
  globalThis.__testHostS = null;
  const webModule = 'data:text/javascript,' + encodeURIComponent(`export default function start(host) { globalThis.__testHostS = host;
    host.start(() => {}); }`);
  const items = [{id: 'pkg4', name: 'Belegpaket', version: 1, contract: 2, area: {name: 'Test', icon: '/icon.svg'},
    tiles: [{id: 't1', name: 'T1', default: true}], commands: [{id: 'ansicht', name: 'Ansicht'}], connections: [], web: webModule, granted: true}];
  const calls = [];
  const alt = ['# Analyse', '', 'Art: Analyse · 15.12.2026 · Aufwand: keiner', '', '## Aussagen', '', 'Umsatz vormittags 4.230,50 €',
    '', '[Quelle: Umsatz vormittags · kasse\\.csv · Stand 8\\.1\\.2026](#ansicht-p1-c6ed70f6)', '', '## Annahmen', '', '- [ ] Alles bleibt gleich', ''].join('\n');
  const doc = {id: 'd5', title: 'Analyse', language: 'markdown', is_active: true, project_id: 'p1', current_content: alt, revision: 'rev-1', version_count: 2};
  globalThis.fetch = async (url, options = {}) => {
    calls.push([options.method || 'GET', url, options.body ? JSON.parse(options.body) : null]);
    if (url === '/api/myai/extensions') return {ok: true, json: async () => ({items})};
    if (url.startsWith('/api/projects')) return {ok: true, json: async () => [{id: 'p1', name: 'Eigenes', area: 'pkg4'}, {id: 'p9', name: 'Anderes', area: 'pkg4'}]};
    if (url === '/api/myai/extensions/pkg4/projects/p1/commands/ansicht') {
      const eingabe = JSON.parse(options.body).input;
      if (eingabe.art === 'vergleich') return {ok: true, json: async () => ({output: {vergleich: {anbieter: [], spalten: [], felder: []}}})};
    }
    if (url === '/api/myai/tables/projects/p1/commands/ansicht') {
      const eingabe = JSON.parse(options.body).input;
      if (eingabe.kachel === 'c6ed70f6') return {ok: true, json: async () => ({output: {ansicht: {titel: 'Umsatz vormittags'},
        ergebnis: {titel: 'Umsatz', kurz: 'Umsatz vormittags 5.100,00 €', grafik: 'zahl', gruppen: [], achse: {striche: []},
          stand: 1769940000000000, quelle: {name: 'kasse.csv'}},
        stand: '2026-02-01T10:00:00Z',
        veraenderung: {text: '+870,50 € seit 8.1.', vorher: '4.230,50 €', vorher_kurz: 'Umsatz vormittags 4.230,50 €', gruppen: []}}})};
      return {ok: false, status: 409, json: async () => ({detail: 'Diese Ansicht gibt es nicht mehr.'})};
    }
    if (url === '/api/document/d5' && !options.method) return {ok: true, status: 200, json: async () => doc};
    if (url === '/api/document/d5' && options.method === 'PUT') return {ok: true, status: 200, json: async () => ({...doc, revision: 'rev-2', version_count: 3})};
    if (url === '/api/document/d5/restore/2') return {ok: true, status: 200, json: async () => ({...doc, revision: 'rev-3'})};
    return {ok: false, status: 404, json: async () => ({})};
  };
  await refreshExtensions();
  await settle();
  const {belegDaten, stellenAktualisieren} = await import('../myai/web/js/myaiExtensions.js');
  const {belegBedarf, hinweise} = await import('../myai/web/js/documentForm.js');

  // Gelesen wird nur ``ansicht`` (gemerkte Ansichten, im Vorhaben auch der Vergleich) im eigenen Projekt; sonst nichts.
  assert.equal(await belegDaten('p2', belegBedarf(alt)), null, 'ein Projekt, das nicht in der eigenen Liste steht');
  assert.equal(await belegDaten('p1/../x', belegBedarf(alt)), null);
  assert.equal(await belegDaten('p1', null), null);
  const daten = await belegDaten('p1', belegBedarf(alt));
  assert.deepEqual(daten.ansichten, {c6ed70f6: {kurz: 'Umsatz vormittags 5.100,00 €', stand: '2026-02-01T10:00:00Z', vorher: '4.230,50 €',
    vorherKurz: 'Umsatz vormittags 4.230,50 €'}});
  assert.equal(daten.vergleich, null, 'der Text nennt keinen Vergleich, also wird er nicht gelesen');
  assert.ok(calls.filter(call => call[1].includes('/commands/')).every(call => call[1].endsWith('/commands/ansicht')));
  const geaendert = hinweise(alt, daten).find(eins => eins.art === 'zahl-geaendert');
  assert.deepEqual(geaendert.aktualisieren, {kachel: 'c6ed70f6'});

  // „Übernehmen“: genau diese Absätze, eine Fassung, Rückgängig bringt die Fassung davor.
  calls.length = 0;
  toast.children.length = 0;
  const gemacht = await stellenAktualisieren('p1', 'd5', [{kachel: 'c6ed70f6', ziel: {zeile: geaendert.stelle.zeile, text: geaendert.stelle.text, href: '#ansicht-p1-c6ed70f6'}}]);
  assert.deepEqual(gemacht, {id: 'd5', title: 'Analyse'});
  const put = calls.find(call => call[0] === 'PUT');
  assert.equal(put[2].force_version, true);
  assert.equal(put[2].expected_revision, 'rev-1');
  assert.equal(put[2].content, alt.replace(/Umsatz vormittags 4\.230,50 €\n\n\[Quelle[^\n]*\n/, 'Umsatz vormittags 5\\.100,00 €\n\n[Quelle: Umsatz vormittags · kasse\\.csv · Stand 1\\.2\\.2026](#ansicht-p1-c6ed70f6)\n'),
  'alles außerhalb der Stelle bleibt');
  assert.deepEqual(hinweise(put[2].content, daten).filter(eins => eins.art !== 'annahme-offen'), [], 'danach stimmt die Zahl');
  assert.ok(toast.children.some(child => child.textContent === 'Stelle aktualisiert.'));
  toastAction('Rückgängig').listeners.click[0]({stopPropagation() {}, preventDefault() {}});
  await settle();
  assert.deepEqual(calls.find(call => call[1] === '/api/document/d5/restore/2').slice(0, 1).concat([calls.find(call => call[1] === '/api/document/d5/restore/2')[2]]),
    ['POST', {expected_revision: 'rev-2'}]);
  // Eine Ansicht, die es nicht mehr gibt, oder eine Stelle, die verschwunden ist, ändert nichts.
  calls.length = 0;
  const ziel = (kachel, text, zeile = 6) => ({kachel, ziel: {zeile, text, href: `#ansicht-p1-${kachel}`}});
  await assert.rejects(stellenAktualisieren('p1', 'd5', [ziel('deadbeef', 'x')]), /nicht mehr/);
  assert.equal(await stellenAktualisieren('p1', 'd5', [ziel('c6ed70f6', 'Etwas anderes')]), null);
  assert.ok(!calls.some(call => call[0] === 'PUT'));
  await assert.rejects(stellenAktualisieren('p1', 'd5', [ziel('nicht-acht', 'x')]), TypeError);
  await assert.rejects(stellenAktualisieren('p1', 'd5', []), TypeError);
  // „Alle übernehmen“: zwei Stellen derselben Ansicht, eine Fassung; ist eine Ansicht weg, wird nichts gespeichert.
  const quelle = '[Quelle: Umsatz vormittags · kasse\\.csv · Stand 8\\.1\\.2026](#ansicht-p1-c6ed70f6)';
  doc.current_content = alt.replace(`Umsatz vormittags 4.230,50 €\n\n${quelle}\n`, `Umsatz vormittags 4.230,50 €\n\n${quelle}\n\nUmsatz abends 4.230,50 €\n\n${quelle}\n`);
  const zwei = hinweise(doc.current_content, daten).filter(eins => eins.art === 'zahl-geaendert');
  assert.equal(zwei.length, 2);
  calls.length = 0;
  toast.children.length = 0;
  const beide = await stellenAktualisieren('p1', 'd5', zwei.map(eins => ({kachel: 'c6ed70f6', ziel: {zeile: eins.stelle.zeile, text: eins.stelle.text, href: '#ansicht-p1-c6ed70f6'}})));
  assert.deepEqual(beide, {id: 'd5', title: 'Analyse'});
  const puts = calls.filter(call => call[0] === 'PUT');
  assert.equal(puts.length, 1, 'eine Fassung für beide Stellen');
  assert.equal(calls.filter(call => call[1].endsWith('/commands/ansicht')).length, 1, 'die Stelle kommt aus einem Lesen je Ansicht');
  assert.equal(puts[0][2].content.split('Umsatz vormittags 5\\.100,00 €').length, 3, 'beide Stellen zeigen die neue Zahl');
  assert.ok(!puts[0][2].content.includes('4.230,50'));
  assert.ok(toast.children.some(child => child.textContent === '2 Stellen aktualisiert.'));
  calls.length = 0;
  await assert.rejects(stellenAktualisieren('p1', 'd5', [ziel('c6ed70f6', zwei[0].stelle.text, zwei[0].stelle.zeile), ziel('deadbeef', 'x')]), /nicht mehr/);
  assert.ok(!calls.some(call => call[0] === 'PUT'));
  // Während das Blatt offen war, kam ein Absatz in die erste Stelle: sie bleibt, die zweite wird ersetzt, und das steht da.
  doc.current_content = doc.current_content.replace(`Umsatz vormittags 4.230,50 €\n\n${quelle}`, `Umsatz vormittags 4.230,50 €\n\nDas lag am neuen Brunch.\n\n${quelle}`);
  toast.children.length = 0;
  calls.length = 0;
  await stellenAktualisieren('p1', 'd5', zwei.map(eins => ({kachel: 'c6ed70f6', ziel: {zeile: eins.stelle.zeile, text: eins.stelle.text, href: '#ansicht-p1-c6ed70f6'}})));
  const teils = calls.find(call => call[0] === 'PUT')[2].content;
  assert.ok(teils.includes('Das lag am neuen Brunch.') && teils.includes('Umsatz vormittags 4.230,50 €'), 'die geänderte Stelle bleibt ganz');
  assert.ok(toast.children.some(child => child.textContent === '1 von 2 Stellen aktualisiert, die anderen haben sich geändert.'));
  clearTimeout(toast._hideTimer);
});

test('host.runStep goes to the one address of a run, says the server\'s sentence and draws the tiles again only after a change', async () => {
  events.length = 0;
  globalThis.__testHostR = null;
  const webModule = 'data:text/javascript,' + encodeURIComponent(
    'export default function start(host) { globalThis.__testHostR = host; host.start(() => {}); }');
  const items = [{id: 'pkg4', name: 'Laufpaket', version: 3, contract: 2, area: {name: 'Test', icon: '/icon.svg'},
    tiles: [{id: 't1', name: 'T1', default: true}], commands: [], connections: [], web: webModule, granted: true}];
  const calls = [];
  let answer = {ok: true, status: 200, json: async () => ({satz: 'Fertig.', zahl: 2})};
  globalThis.fetch = async (url, options = {}) => {
    calls.push([options.method || 'GET', url, options.body ? JSON.parse(options.body) : null]);
    return url === '/api/myai/extensions' ? {ok: true, json: async () => ({items})} : answer;
  };
  await refreshExtensions();
  await settle();
  const host = globalThis.__testHostR;
  const changes = () => events.filter(event => event.type === 'myai:extension-values').length;

  assert.deepEqual(await host.runStep('p 1', 'sammeln', 'plan'), {satz: 'Fertig.', zahl: 2});
  assert.deepEqual(calls.at(-1), ['POST', '/api/myai/extensions/pkg4/projects/p%201/runs/sammeln/plan', {version: 3, input: {}}]);
  assert.equal(changes(), 0);
  await host.runStep(null, 'sammeln', 'suche', {suche: 'Ideen'});
  assert.deepEqual(calls.at(-1), ['POST', '/api/myai/extensions/pkg4/runs/sammeln/suche', {version: 3, input: {suche: 'Ideen'}}]);
  await host.runStep('p1', 'sammeln', 'start', {}, {changed: true});
  assert.equal(changes(), 1);

  answer = {ok: false, status: 409, json: async () => ({detail: 'Das läuft gerade schon.'})};
  await assert.rejects(host.runStep('p1', 'sammeln', 'start', {}, {changed: true}),
    error => error.status === 409 && /gerade schon/.test(error.message));
  answer = {ok: false, status: 503, json: async () => ({})};
  await assert.rejects(host.runStep('p1', 'sammeln', 'plan', {}, {fallback: 'Die Kosten lassen sich gerade nicht nennen.'}), /Kosten/);
  assert.equal(changes(), 1, 'a refused step changes nothing');
});
