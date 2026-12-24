// Foto-Zusätze (myaiPhotoExtras.js) gegen einen Schein-Server: Ereignisse, Text und Beschreibung, Zusatzfunktionen.
// Das kleine DOM kennt kein HTML: Namen und erkannte Texte können nur als Text ankommen.
import test from 'node:test';
import assert from 'node:assert/strict';
import { FakeElement, allTexts, findByText, tick } from './support/fakeDom.mjs';

class Element extends FakeElement {
  constructor(tag) {
    super(tag);
    Object.defineProperty(this, 'innerHTML', { set() { throw new Error('innerHTML darf nicht benutzt werden'); } });
  }
  append(...items) {
    for (const item of items) item.parent = this;
    super.append(...items);
  }
  replaceChildren(...items) {
    for (const item of items) item.parent = this;
    super.replaceChildren(...items);
  }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(child => child !== this); }
}

globalThis.document = {
  createElement: tag => new Element(tag),
  getElementById: () => null,
  head: new Element('head'),
  body: new Element('body'),
};

const { findSha, openExtras, showEvents, showPhotoText } = await import('../myai/web/js/myaiPhotoExtras.js');

const SHA = 'a'.repeat(64);
const OTHER = 'b'.repeat(64);

function server(routes) {
  const calls = [];
  const fetchImpl = async (path, init = {}) => {
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ method, path, body });
    const route = routes[`${method} ${path}`];
    if (route === undefined) return { ok: false, json: async () => ({ detail: 'Nicht gefunden' }) };
    return { ok: true, json: async () => (typeof route === 'function' ? route(body) : route) };
  };
  return { calls, fetchImpl };
}

const settle = async () => { for (let i = 0; i < 6; i += 1) await tick(); };
const byClass = (node, name) => node.querySelectorAll(`.${name}`);

const EVENT = {
  event_id: 'ev-1', label: 'Berlin · 12.–14.08.2026', place: 'Berlin', count: 1,
  start: '2026-08-12T10:00:00', end: '2026-08-14T09:00:00', cover: SHA, photos: [SHA],
};
const PHOTO = { sha256: SHA, key: 'g:1', url: '/large', thumb: '/small', taken_at: EVENT.start };

test('events render as cards with cover, title and count, and open their photos', async () => {
  const { calls, fetchImpl } = server({
    'GET /api/photos/events': { events: [EVENT] },
    'POST /api/photos/search': { items: [PHOTO, { ...PHOTO, sha256: OTHER, thumb: '/other' }] },
    [`GET /api/photos/text/${SHA}`]: { text: '' },
    [`GET /api/photos/caption/${SHA}`]: { caption: '' },
  });
  const container = new Element('div');
  await showEvents(container, { fetchImpl });
  const [card] = byClass(container, 'photo-extras-card');
  assert.ok(findByText(card, EVENT.label));
  assert.ok(findByText(card, '1 Foto'));
  assert.equal(byClass(card, 'photo-extras-cover')[0].children[0].src, '/small');

  await card.click();
  await settle();
  const photos = byClass(container, 'photo-extras-photo');
  assert.equal(photos.length, 1, 'only the photos of this event');
  assert.deepEqual(calls.at(-1).body, { filters: { from: '2026-08-12', to: '2026-08-14' } });
  photos[0].click();
  await settle();
  const viewer = document.body.children.at(-1);
  assert.equal(viewer.tag, 'dialog');
  assert.equal(viewer.children[1].src, '/large');
});

test('without events there is one plain sentence', async () => {
  const { fetchImpl } = server({ 'GET /api/photos/events': { events: [] }, 'POST /api/photos/search': { items: [] } });
  const container = new Element('div');
  await showEvents(container, { fetchImpl });
  assert.deepEqual(allTexts(container), ['Noch keine Ereignisse: Sie entstehen von selbst aus Fotos mit Aufnahmedatum.']);
});

test('text and description stay hidden when empty', async () => {
  const { fetchImpl } = server({
    [`GET /api/photos/text/${SHA}`]: { text: '' },
    [`GET /api/photos/caption/${SHA}`]: { caption: '  ' },
  });
  const host = new Element('div');
  await showPhotoText(host, SHA, { fetchImpl });
  assert.equal(host.children.length, 0);
  await showPhotoText(host, null, { fetchImpl });
  assert.equal(host.children.length, 0);
});

test('text and description show when present, the text can be copied', async () => {
  const { fetchImpl } = server({
    [`GET /api/photos/text/${SHA}`]: { text: 'Bäckerei <b>Öffnungszeiten</b>' },
    [`GET /api/photos/caption/${SHA}`]: { caption: 'Ein Schild an einer Tür.' },
  });
  const copied = [];
  const host = new Element('div');
  await showPhotoText(host, Promise.resolve(SHA), { fetchImpl, copy: async text => { copied.push(text); } });
  const texts = allTexts(host);
  for (const wanted of ['Text im Bild', 'Bäckerei <b>Öffnungszeiten</b>', 'Beschreibung', 'Ein Schild an einer Tür.']) {
    assert.ok(texts.includes(wanted), wanted);
  }
  const copy = findByText(host, 'Kopieren');
  await copy.click();
  assert.deepEqual(copied, ['Bäckerei <b>Öffnungszeiten</b>']);
  assert.equal(copy.textContent, 'Kopiert');
});

test('a late answer for a photo that was left shows nothing', async () => {
  let answer;
  const held = new Promise(resolve => { answer = resolve; });
  const signals = [];
  const fetchImpl = async (path, init) => {
    signals.push(init.signal);
    await held;
    return { ok: true, json: async () => ({ text: 'Altes Schild', caption: 'Altes Foto.' }) };
  };
  const left = new AbortController();
  const host = new Element('div');
  const shown = showPhotoText(host, SHA, { fetchImpl, signal: left.signal });
  await tick();
  left.abort();
  answer();
  await shown;
  assert.equal(host.children.length, 0);
  assert.deepEqual(signals, [left.signal, left.signal], 'both requests can be stopped');
});

test('the fingerprint of a gallery picture comes from the photo search', async () => {
  const { calls, fetchImpl } = server({ 'POST /api/photos/search': { items: [PHOTO] } });
  assert.equal(await findSha({ id: 1, taken_at: '2026-08-12T10:00:00' }, { fetchImpl }), SHA);
  assert.deepEqual(calls[0].body, { filters: { from: '2026-08-12', to: '2026-08-12' } });
});

const STATUS = {
  ocr: { ready: true, reason: '' },
  caption: { ready: false, reason: 'Pakete der Bildbeschreibung sind nicht eingerichtet' },
  people: { available: false, enabled: false, reason: 'Personen laufen nur auf dem PC' },
};

test('the extras say honestly what works, without download buttons', async () => {
  const { fetchImpl } = server({
    'GET /api/photos/extras/status': STATUS,
    'GET /api/photos/people/settings': { enabled: false },
  });
  const dialog = openExtras({ fetchImpl });
  await dialog.loaded;
  const texts = allTexts(dialog);
  for (const wanted of ['Texterkennung im Bild', 'Verfügbar', 'Bildbeschreibung', 'Noch nicht eingerichtet',
    'Personen laufen nur auf dem PC.', 'Pakete der Bildbeschreibung sind nicht eingerichtet']) {
    assert.ok(texts.includes(wanted), wanted);
  }
  assert.equal(findByText(dialog, 'Personen erkennen'), null, 'nothing to switch on without face detection');
  const buttons = allTexts(dialog).filter(text => /laden|installieren/i.test(text));
  assert.deepEqual(buttons, []);
});

function peopleServer(more = {}) {
  const state = { enabled: true, people: [{ id: 'p1', name: 'Mia', photos: 2 }] };
  return server({
    'GET /api/photos/extras/status': { ...STATUS, people: { available: true, enabled: true, reason: '' } },
    'GET /api/photos/people/settings': () => ({ enabled: state.enabled }),
    'POST /api/photos/people/settings': body => { state.enabled = body.enabled; return { enabled: body.enabled }; },
    'GET /api/photos/people': () => ({ enabled: true, people: state.people }),
    'POST /api/photos/people': body => { state.people.push({ id: 'p2', name: body.name, photos: 0 }); return {}; },
    'PATCH /api/photos/people/p1': body => { state.people[0].name = body.name; return {}; },
    'DELETE /api/photos/people/p1': () => { state.people.shift(); return { ok: true }; },
    ...more,
  });
}

const toggleOf = dialog => byClass(dialog, 'photo-extras-toggle')[0].children[0];
const submit = async form => { form.listeners.submit({ preventDefault() {} }); await settle(); };

test('switching people off asks first and then wipes', async () => {
  const { calls, fetchImpl } = peopleServer();
  const dialog = openExtras({ fetchImpl });
  await dialog.loaded;
  const posts = () => calls.filter(call => call.method === 'POST');
  const off = () => { const toggle = toggleOf(dialog); toggle.checked = false; toggle.listeners.change(); return toggle; };

  assert.equal(off().checked, true, 'stays on until confirmed');
  assert.ok(findByText(dialog, 'Gespeicherte Gesichtsdaten werden dabei gelöscht.'));
  findByText(dialog, 'Abbrechen').click();
  assert.equal(findByText(dialog, 'Gespeicherte Gesichtsdaten werden dabei gelöscht.'), null);
  assert.equal(posts().length, 0);

  off();
  findByText(dialog, 'Ausschalten').click();
  await settle();
  assert.deepEqual(posts()[0].body, { enabled: false, wipe: true });
  assert.equal(toggleOf(dialog).checked, false);
  assert.equal(findByText(dialog, 'Mia'), null);

  const toggle = toggleOf(dialog);
  toggle.checked = true;
  toggle.listeners.change();
  await settle();
  assert.deepEqual(posts()[1].body, { enabled: true });
});

test('people can be added, renamed and removed', async () => {
  const { calls, fetchImpl } = peopleServer();
  const dialog = openExtras({ fetchImpl });
  await dialog.loaded;

  const [add] = byClass(dialog, 'photo-extras-form');
  add.children[0].value = '  Opa ';
  await submit(add);
  assert.deepEqual(calls.find(call => call.method === 'POST').body, { name: 'Opa' });
  assert.ok(findByText(dialog, 'Opa'));

  findByText(dialog, 'Umbenennen').click();
  const [rename] = byClass(dialog, 'photo-extras-form');
  rename.children[0].value = 'Maria';
  await submit(rename);
  assert.deepEqual(calls.find(call => call.method === 'PATCH').body, { name: 'Maria' });
  assert.ok(findByText(dialog, 'Maria'));

  findByText(dialog, 'Entfernen').click();
  assert.equal(calls.filter(call => call.method === 'DELETE').length, 0);
  findByText(dialog, 'Ja, entfernen').click();
  await settle();
  assert.equal(findByText(dialog, 'Maria'), null);
});

test('a person opens their photos, with a way back', async () => {
  const { fetchImpl } = peopleServer({
    'GET /api/photos/people/p1/photos': { photos: [SHA] },
    'POST /api/photos/search': { items: [PHOTO, { ...PHOTO, sha256: OTHER, thumb: '/other' }] },
  });
  const dialog = openExtras({ fetchImpl });
  await dialog.loaded;

  findByText(dialog, 'Mia').click();
  await settle();
  const photos = byClass(dialog, 'photo-extras-photo');
  assert.equal(photos.length, 1, 'only the photos of this person');
  assert.equal(photos[0].children[0].src, '/small');
  assert.equal(findByText(dialog, 'Bildbeschreibung'), null);

  findByText(dialog, '‹ Zurück').click();
  await settle();
  assert.ok(findByText(dialog, 'Bildbeschreibung'));
  assert.equal(byClass(dialog, 'photo-extras-photo').length, 0);
});

test('a person without faces has one plain sentence', async () => {
  const { calls, fetchImpl } = peopleServer({ 'GET /api/photos/people/p1/photos': { photos: [] } });
  const dialog = openExtras({ fetchImpl });
  await dialog.loaded;
  findByText(dialog, 'Mia').click();
  await settle();
  assert.ok(findByText(dialog, 'Noch keine Fotos: Sie erscheinen hier, sobald Gesichter zugeordnet sind.'));
  assert.equal(calls.filter(call => call.path === '/api/photos/search').length, 0);
});

test('a photo older than the newest search results is fetched through its event', async () => {
  const newest = Array.from({ length: 500 }, (_, index) => ({ ...PHOTO, sha256: `n${index}` }));
  const { fetchImpl } = peopleServer({
    'GET /api/photos/people/p1/photos': { photos: [SHA] },
    'GET /api/photos/events': { events: [EVENT] },
    'POST /api/photos/search': body => ({ items: body.filters.from ? [PHOTO] : newest }),
  });
  const dialog = openExtras({ fetchImpl });
  await dialog.loaded;
  findByText(dialog, 'Mia').click();
  await settle();
  assert.equal(byClass(dialog, 'photo-extras-photo').length, 1);
});

const GROUP = {
  faces: ['f1', 'f2'], photos: [SHA, OTHER], suggested_person: null, similarity: null, suggested_name: null,
};

// Wie der echte Server: was zugeordnet ist, wird nicht mehr vorgeschlagen.
function facesServer(group = GROUP) {
  const assigned = new Set();
  const post = body => { assigned.add(body.face_id); return { ok: true }; };
  return peopleServer({
    'GET /api/photos/people/unassigned': () => ({ groups: assigned.size ? [] : [group] }),
    'POST /api/photos/search': { items: [PHOTO, { ...PHOTO, sha256: OTHER, url: '/other-large' }] },
    [`GET /api/photos/faces/${SHA}`]: { sha256: SHA, faces: [
      { id: 'f1', box: [0.25, 0.25, 0.25, 0.5], person_id: null },
      { id: 'fremd', box: [0, 0, 0.1, 0.1], person_id: null },
    ] },
    [`GET /api/photos/faces/${OTHER}`]: { sha256: OTHER, faces: [{ id: 'f2', box: [0, 0, 0.5, 0.5], person_id: null }] },
    'POST /api/photos/people/assign': post,
    'POST /api/photos/people/unassign': body => { assigned.delete(body.face_id); return { ok: true }; },
    'POST /api/photos/people': body => ({ id: 'p9', name: body.name }),
    'DELETE /api/photos/people/p9': () => { assigned.clear(); return { ok: true }; },
  });
}

const groupForm = dialog => byClass(byClass(dialog, 'photo-extras-group')[0], 'photo-extras-form')[0];
const writes = calls => calls.filter(call => call.method !== 'GET' && call.path.startsWith('/api/photos/people'))
  .map(call => [call.method, call.path, call.body]);

test('a group of faces is shown cut out and assigned only on request, with undo', async () => {
  const { calls, fetchImpl } = facesServer();
  const dialog = openExtras({ fetchImpl });
  await dialog.loaded;

  assert.ok(findByText(dialog, 'Gesichter zuordnen'));
  assert.ok(findByText(dialog, '2 Gesichter'));
  const crops = byClass(dialog, 'photo-extras-face');
  assert.equal(crops.length, 2, 'only the faces of this group');
  const [image] = crops[0].children;
  assert.equal(image.src, '/large');
  Object.assign(image, { naturalWidth: 400, naturalHeight: 200 });
  image.listeners.load();
  assert.deepEqual(image.style, { width: '285.71%', height: '142.86%', left: '-57.14%', top: '-21.43%' });

  const form = groupForm(dialog);
  const [select] = form.children;
  await submit(form);
  assert.ok(findByText(dialog, 'Bitte wähle aus, wer das ist.'));
  assert.deepEqual(writes(calls), []);

  select.value = 'p1';
  await submit(form);
  assert.deepEqual(writes(calls), [
    ['POST', '/api/photos/people/assign', { face_id: 'f1', person_id: 'p1' }],
    ['POST', '/api/photos/people/assign', { face_id: 'f2', person_id: 'p1' }],
  ]);
  assert.ok(findByText(dialog, '2 Gesichter zu „Mia“ zugeordnet.'));
  assert.equal(findByText(dialog, 'Gesichter zuordnen'), null);

  findByText(dialog, 'Rückgängig').click();
  await settle();
  assert.deepEqual(writes(calls).slice(2).map(([, path, body]) => [path, body.face_id]), [
    ['/api/photos/people/unassign', 'f1'], ['/api/photos/people/unassign', 'f2'],
  ]);
  assert.ok(findByText(dialog, 'Gesichter zuordnen'));
});

test('a group can become a new person; undo takes the person away again', async () => {
  const { calls, fetchImpl } = facesServer();
  const dialog = openExtras({ fetchImpl });
  await dialog.loaded;
  const form = groupForm(dialog);
  const [select, input] = form.children;
  assert.equal(input.hidden, true);
  select.value = 'new';
  select.listeners.change();
  assert.equal(input.hidden, false);
  await submit(form);
  assert.ok(findByText(dialog, 'Bitte gib einen Namen ein.'));
  input.value = ' Opa ';
  await submit(form);
  assert.deepEqual(writes(calls), [
    ['POST', '/api/photos/people', { name: 'Opa' }],
    ['POST', '/api/photos/people/assign', { face_id: 'f1', person_id: 'p9' }],
    ['POST', '/api/photos/people/assign', { face_id: 'f2', person_id: 'p9' }],
  ]);
  findByText(dialog, 'Rückgängig').click();
  await settle();
  assert.deepEqual(writes(calls).at(-1), ['DELETE', '/api/photos/people/p9', undefined]);
});

test('a suggested person is only preselected', async () => {
  const { calls, fetchImpl } = facesServer({ ...GROUP, suggested_person: 'p1', suggested_name: 'Mia' });
  const dialog = openExtras({ fetchImpl });
  await dialog.loaded;
  assert.equal(groupForm(dialog).children[0].value, 'p1');
  assert.ok(findByText(dialog, '2 Gesichter · vielleicht Mia'));
  assert.deepEqual(writes(calls), []);
});

test('without unassigned faces, or without their pictures, there is nothing to assign', async () => {
  for (const more of [
    { 'GET /api/photos/people/unassigned': { groups: [] } },
    { 'GET /api/photos/people/unassigned': { groups: [GROUP] }, 'POST /api/photos/search': { items: [] } },
    {},
  ]) {
    const { fetchImpl } = peopleServer(more);
    const dialog = openExtras({ fetchImpl });
    await dialog.loaded;
    assert.ok(findByText(dialog, 'Mia'));
    assert.equal(findByText(dialog, 'Gesichter zuordnen'), null);
    assert.equal(findByText(dialog, 'Zuordnen'), null);
  }
});
