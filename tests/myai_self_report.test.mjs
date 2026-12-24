import test from 'node:test';
import assert from 'node:assert/strict';

// A small DOM: enough for the fixed cards and their undo.
class Element {
  constructor(tag) {
    this.tag = tag; this.children = []; this.listeners = {}; this.textContent = ''; this.dataset = {};
    this.parent = null; this.disabled = false; this.className = '';
  }
  append(...items) { for (const item of items) { item.parent = this; this.children.push(item); } }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(item => item !== this); this.parent = null; }
  replaceChildren(...items) { this.children = []; this.append(...items); }
  get isConnected() { return true; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  setAttribute(name, value) { this[name] = value; }
  querySelectorAll() { return []; }
  click() { return this.listeners.click?.(); }
}
globalThis.document = {createElement: tag => new Element(tag), createTextNode: text => ({textContent: text, children: []})};
const all = (node, out = []) => { out.push(node); for (const child of node.children || []) all(child, out); return out; };
const text = node => all(node).map(item => item.textContent).join(' ');
const byText = (node, wanted) => all(node).find(item => item.textContent === wanted);
const settle = () => new Promise(resolve => setTimeout(resolve, 0));

const {mountSelfReport, savedReport, showAccess} = await import('../myai/web/js/myaiSelfReport.js');

const id = 'c'.repeat(32);
// A local time on a day relative to today, as the server sends it (UTC).
const at = (daysAgo, hour) => {
  const date = new Date();
  date.setDate(date.getDate() - daysAgo);
  date.setHours(hour, 14, 0, 0);
  return date.toISOString().replace(/\.\d{3}Z$/, 'Z');
};
const access = {
  name: 'Jarvis',
  rights: [{key: 'myai_allow_todos', label: 'Aufgaben', state: 'yes', text: 'Darf ändern'},
    {key: 'myai_allow_calendar', label: 'Termine im Kalender von Jarvis', state: 'read', text: 'Nur lesen'},
    {key: 'myai_allow_documents', label: 'Dokumente anlegen', state: 'no', text: 'Gar nicht'},
    {key: 'myai_memory_writes', label: 'Sich etwas merken', state: 'read', text: 'Aus'}],
  memory: true,
  mail: {read: true, accounts: [{label: 'alice@example.org', provider: 'Google', send: false, tidy: false}]},
  calendars: [{label: 'Familie', provider: 'Google', prepare: false}],
  web: {on: false, search: false},
  models: [{label: 'OpenRouter', model: 'synthetic-model', use: 'Chat', where: 'internet', where_text: 'bei OpenRouter im Internet'},
    {label: 'OpenAI', model: 'image-model', use: 'Bilder erzeugen', where: 'internet', where_text: 'bei OpenAI im Internet'}],
  services: [{label: 'Notizdienst', host: 'notes.example.org', granted: 2, rights: ['lesen', 'ändern']}],
  devices: ['Handy'],
  leaves: ['Was du im Chat schreibst, geht an OpenRouter im Internet.'],
};

function server(routes) {
  const calls = [];
  const fetchImpl = async (url, options = {}) => {
    calls.push({url, options});
    const hit = Object.entries(routes).find(([path]) => url.startsWith(path));
    if (!hit) return {ok: false, status: 404, json: async () => ({})};
    return {ok: true, status: 200, json: async () => hit[1]};
  };
  return {calls, fetchImpl};
}

test('only a well-formed report saved by the server shows a card', () => {
  const since = '2026-12-02T23:00:00Z', until = '2026-12-03T09:15:00Z';
  assert.deepEqual(savedReport({role: 'assistant', metadata: {self_report: {kind: 'access'}}}), {kind: 'access'});
  assert.deepEqual(savedReport({role: 'assistant', metadata: {self_report: {kind: 'activity', span: 'today', since, until}}}),
    {kind: 'activity', span: 'today', since, until});
  // A question in the person's own message, or odd data, never makes a card.
  assert.equal(savedReport({role: 'user', metadata: {self_report: {kind: 'access'}}}), null);
  assert.equal(savedReport({role: 'assistant', content: 'Worauf hast du Zugriff?'}), null);
  assert.equal(savedReport({role: 'assistant', metadata: {self_report: {kind: 'activity', since: 'gestern', until}}}), null);
  assert.equal(savedReport({role: 'assistant', metadata: {self_report: {kind: 'keys'}}}), null);
});

test('the access card shows the settings as they are, with a way to change them', async () => {
  const {calls, fetchImpl} = server({'/api/myai/assistant/self/access': access});
  const wrap = new Element('div');
  const opened = [];
  mountSelfReport(wrap, {role: 'assistant', metadata: {self_report: {kind: 'access'}}},
    {fetchImpl, openSettings: tab => opened.push(tab)});
  await settle(); await settle();
  assert.equal(calls[0].url, '/api/myai/assistant/self/access');
  const card = wrap.children[0];
  assert.equal(card.dataset.selfReport, 'access');
  const shown = text(card);
  for (const expected of ['Was Jarvis darf', 'nicht von der KI formuliert', 'Aufgaben', 'Darf ändern', 'Nur lesen', 'Gar nicht',
    'alice@example.org (Google)',
    'Lesen: ja · Antworten vorbereiten: ja · Senden: nicht freigegeben · Aufräumen: nein',
    'Bilder erzeugen: Image Model (OpenAI)', 'Verbundene Dienste', 'Notizdienst',
    'darf lesen, ändern · ändern und senden erst nach deinem Klick', 'Verbundene Geräte', 'Handy',
    'Familie (Google)', 'Termine eintragen nach deinem Klick: nein', 'Im Web suchen und Seiten lesen', 'aus',
    'Synthetic Model (OpenRouter)', 'bei OpenRouter im Internet', 'Was dein Gerät verlässt']) {
    assert.ok(shown.includes(expected), expected);
  }
  byText(card, 'Einstellungen öffnen').click();
  byText(card, 'Alle Verbindungen ansehen').click();
  assert.deepEqual(opened, ['protocol', 'connections']);
});

test('the activity card lists the protocol with undo at each change', async () => {
  // The span is today, so its end shows only the time like today's entries.
  const since = at(1, 23);
  const until = at(0, 10);
  const report = {kind: 'activity', span: 'today', since, until};
  const items = [
    {id, at: at(0, 9), text: 'Aufgabe „Milch kaufen“ angelegt', status: 'ausgeführt', can_undo: true, undone: false},
    {id: 'd'.repeat(32), at: at(0, 8), text: 'Termin „Arzt“ angelegt', status: 'rückgängig gemacht',
      can_undo: false, undone: true},
    {id: 'not-an-id', at: at(3, 7), text: 'Mail-Aktion', status: 'abgebrochen', can_undo: true, undone: false},
  ];
  const {calls, fetchImpl} = server({
    '/api/myai/assistant/self/activity': {items, waiting: {protocol: 1, mail: 1, device: 0, total: 2}},
    '/api/myai/assistant/protocol': {entries: []},
  });
  const wrap = new Element('div');
  const went = [];
  mountSelfReport(wrap, {role: 'assistant', metadata: {self_report: report}},
    {fetchImpl, openSettings: tab => went.push(tab), openMail: () => went.push('mail')});
  await settle(); await settle();
  assert.equal(calls[0].url, `/api/myai/assistant/self/activity?${new URLSearchParams({since, until})}`);
  const card = wrap.children[0];
  const shown = text(card);
  assert.ok(shown.includes('Was ich heute für dich erledigt habe'));
  assert.ok(shown.includes('Aufgabe „Milch kaufen“ angelegt'));
  assert.ok(shown.includes('2 Anfragen warten auf deine Freigabe.'));
  assert.ok(shown.includes('abgebrochen'));
  // Each kind of waiting request has a way to where it is decided; dates show for other days.
  byText(card, 'Im Protokoll entscheiden').click();
  byText(card, 'Zu den Mails').click();
  assert.deepEqual(went, ['protocol', 'mail']);
  assert.ok(!byText(card, 'Neues Gerät ansehen'));
  assert.match(shown, /\d+\.\d+\., \d\d:\d\d Uhr/);
  assert.equal((shown.match(/\d+\.\d+\., /g) || []).length, 1, 'today only the time');
  const rows = all(card).filter(node => node.className === 'myai-activity-item');
  assert.equal(rows.length, 3);
  assert.ok(byText(rows[0], 'Rückgängig'), 'a change still as MyAI left it can be undone');
  assert.ok(byText(rows[1], 'Rückgängig gemacht') && !byText(rows[1], 'Rückgängig'));
  assert.ok(!byText(rows[2], 'Rückgängig'), 'no button without a real protocol entry');
  await byText(rows[0], 'Rückgängig').click();
  assert.equal(calls.at(-1).url, `/api/myai/assistant/protocol/${id}/undo`);
  assert.equal(calls.at(-1).options.method, 'POST');
});

test('a failed load says where to look instead of guessing', async () => {
  const {fetchImpl} = server({});
  const wrap = new Element('div');
  mountSelfReport(wrap, {role: 'assistant', metadata: {self_report: {kind: 'access'}}}, {fetchImpl});
  await settle(); await settle();
  assert.match(text(wrap), /Einstellungen → Protokoll und Rechte/);
  const body = new Element('div');
  const title = new Element('h4');
  await showAccess(body, {fetchImpl: server({'/api/myai/assistant/self/access': access}).fetchImpl, title});
  assert.equal(title.textContent, 'Was Jarvis darf');
  assert.match(text(body), /Darf ändern/);
});
