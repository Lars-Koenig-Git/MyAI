// Abläufe bearbeiten (myaiFlowEditor.js): Liste, Editor, UND/ODER-Filter, Aktivieren mit Änderungen, Testlauf,
// Export und Import, gegen einen Schein-Server nach dem API-Vertrag. Das kleine DOM hier kennt kein HTML: wer
// innerHTML benutzt, lässt den Test scheitern, und jeder Text kann nur als Text ankommen.
import test from 'node:test';
import assert from 'node:assert/strict';

class TextNode {
  constructor(text) { this.data = String(text); this.parent = null; this.children = []; this.dataset = {}; }
  get textContent() { return this.data; }
}

class Element {
  constructor(tag) {
    Object.assign(this, {tagName: tag.toUpperCase(), children: [], dataset: {}, attributes: {}, listeners: {}, className: '',
      parent: null, value: '', checked: false, disabled: false, hidden: false});
  }
  set innerHTML(_value) { throw new Error('innerHTML darf nicht benutzt werden'); }
  get innerHTML() { throw new Error('innerHTML darf nicht benutzt werden'); }
  set outerHTML(_value) { throw new Error('outerHTML darf nicht benutzt werden'); }
  insertAdjacentHTML() { throw new Error('insertAdjacentHTML darf nicht benutzt werden'); }
  append(...items) {
    for (const item of items) {
      const node = typeof item === 'string' ? new TextNode(item) : item;
      if (node.parent) node.parent.children = node.parent.children.filter(child => child !== node);
      node.parent = this;
      this.children.push(node);
    }
  }
  replaceChildren(...items) {
    for (const child of this.children) child.parent = null;
    this.children = [];
    this.append(...items);
  }
  remove() {
    if (!this.parent) return;
    this.parent.children = this.parent.children.filter(child => child !== this);
    this.parent = null;
  }
  get textContent() { return this.children.map(child => child.textContent).join(''); }
  set textContent(value) { this.replaceChildren(); if (String(value)) this.append(String(value)); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; }
  addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); }
  removeEventListener(type, handler) { this.listeners[type] = (this.listeners[type] || []).filter(one => one !== handler); }
  dispatch(type, extra = {}) {
    const event = {type, target: this, preventDefault() {}, stopPropagation() {}, ...extra};
    for (const handler of this.listeners[type] || []) handler(event);
    return event;
  }
  click() { if (!this.disabled) this.dispatch('click'); }
  focus() { globalThis.document.activeElement = this; }
}

const documentListeners = {};
globalThis.document = {
  createElement: tag => new Element(tag),
  body: new Element('body'),
  head: new Element('head'),
  activeElement: null,
  addEventListener: (type, handler) => { (documentListeners[type] ||= []).push(handler); },
  removeEventListener: (type, handler) => { documentListeners[type] = (documentListeners[type] || []).filter(one => one !== handler); },
};

const {
  FLOW_API, FLOW_CSS, buildBranch, buildCondition, emptyFlow, exportFileName, flowPayload, flowSummary, mountFlowEditor,
  newStepId, parseBranch, parseCondition, runWord, statusOf, stepLabel, traceWord, triggerSentence, validateClientHint,
} = await import('../myai/web/js/myaiFlowEditor.js');

// ---------------------------------------------------------------- Helpers

function* walk(node) {
  for (const child of node.children || []) {
    yield child;
    yield* walk(child);
  }
}
const all = (root, test) => [...walk(root)].filter(test);
const byKey = (root, key) => all(root, node => node.dataset?.key === key)[0] || null;
const buttons = root => all(root, node => node.tagName === 'BUTTON');
const button = (root, text) => buttons(root).find(node => node.textContent === text) || null;
const byClass = (root, name) => all(root, node => String(node.className || '').split(' ').includes(name));
const flush = () => new Promise(resolve => setTimeout(resolve, 5));
const XSS = '<img src=x onerror=alert(1)>';

function type(node, value) {
  node.value = value;
  node.dispatch('input');
}
function choose(node, value) {
  node.value = value;
  node.dispatch('change');
}
function tick(node, on = true) {
  node.checked = on;
  node.dispatch('change');
}

const PRIVATE = /^(password|token|api_key|secret|owner|owner_id|account_id|device_id|cookie|headers)$/i;
const withoutPrivate = value => JSON.parse(JSON.stringify(value), (key, part) => (PRIVATE.test(key) ? undefined : part));

// A stand-in for /api/myai/assistant/flows, following the contract the editor relies on.
function fakeServer(seed = []) {
  const flows = new Map();
  const calls = [];
  const server = {calls, flows, diff: null, trace: null, preview: {valid: true, errors: []}, failNext: null,
    run: null, runStatus: 200, runGate: null};
  let next = 1;
  for (const item of seed) flows.set(item.id, clone(item));
  const describe = trigger => ({manual: 'von Hand', schedule: 'täglich um 07:30 Uhr', mail: 'neue Mail', feed: 'neuer Eintrag im Feed',
    automation_finished: 'nach Automation'}[trigger?.kind] || 'von Hand');
  const record = item => ({id: item.id, active: clone(item.active), draft: clone(item.draft), revision: item.revision,
    updated_at: '2026-12-21T10:00:00Z'});
  server.fetchImpl = async (url, init = {}) => {
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({url, method, body});
    assert.ok(url.startsWith(FLOW_API), url);
    const path = url.slice(FLOW_API.length);
    const reply = (status, data) => ({ok: status < 400, status, json: async () => data});
    if (server.failNext) {
      const detail = server.failNext;
      server.failNext = null;
      return reply(400, {detail});
    }
    if (path === '' && method === 'GET') {
      return reply(200, {flows: [...flows.values()].map(item => {
        const flow = item.draft || item.active;
        return {id: item.id, name: flow.name, state: item.active ? 'active' : 'draft', revision: item.revision,
          has_draft: Boolean(item.active && item.draft), trigger_summary: describe(flow.trigger), step_count: flow.steps.length,
          updated_at: '2026-12-21T10:00:00Z'};
      })});
    }
    if (path === '/preview') return reply(200, {...server.preview, order: [], trigger_summary: 'von Hand'});
    if (path === '/import') {
      if (/password|token/.test(body.json)) return reply(400, {detail: 'Die Datei enthält Zugangsdaten („password“). Bitte ohne sie exportieren.'});
      const flow = JSON.parse(body.json);
      const item = {id: `f${next++}`, active: null, draft: {...flow, state: 'draft', revision: 1}, revision: 1};
      flows.set(item.id, item);
      return reply(201, record(item));
    }
    if (path === '' && method === 'POST') {
      if (!body.flow.steps.length) return reply(400, {detail: 'Ein Ablauf braucht mindestens einen Schritt.'});
      const item = {id: `f${next++}`, active: null, draft: {...body.flow, state: 'draft', revision: 1}, revision: 1};
      flows.set(item.id, item);
      return reply(201, record(item));
    }
    const [, id, action = ''] = path.match(/^\/([^/]+)(?:\/(.+))?$/) || [];
    const item = flows.get(decodeURIComponent(id || ''));
    if (!item) return reply(404, {detail: 'Diesen Ablauf gibt es nicht.'});
    if (!action && method === 'GET') return reply(200, record(item));
    if (!action && method === 'DELETE') {
      flows.delete(item.id);
      return reply(200, {deleted: true});
    }
    if (action === 'draft' && method === 'PUT') {
      item.revision += 1;
      item.draft = {...body.flow, state: 'draft', revision: item.revision};
      return reply(200, record(item));
    }
    if (action === 'activate') {
      item.active = {...item.draft, state: 'active'};
      item.draft = null;
      return reply(200, record(item));
    }
    if (action === 'discard-draft') {
      item.draft = null;
      return reply(200, record(item));
    }
    if (action === 'run') {
      if (server.runGate) await server.runGate;
      return reply(server.runStatus, server.run);
    }
    if (action === 'diff') return reply(200, {changes: server.diff || []});
    if (action === 'simulate') return reply(200, {trace: server.trace || [], summary: 'Testlauf fertig, nichts wurde verschickt.'});
    if (action === 'export') {
      const flow = withoutPrivate(item.draft || item.active);
      return reply(200, {json: JSON.stringify(flow, null, 2)});
    }
    return reply(404, {detail: 'Unbekannt'});
  };
  return server;
}
const clone = value => JSON.parse(JSON.stringify(value));

const MAIL_FLOW = {
  version: 1, state: 'active', revision: 2, name: 'Rechnungen',
  trigger: {kind: 'schedule', repeat: 'daily', time: '07:30'},
  steps: [
    {id: 'lesen', kind: 'source', place: 'mail', limit: 20},
    {id: 'filtern', kind: 'filter', input: 'lesen', match: {all: [{subject_contains: 'Rechnung'}]}},
    {id: 'wenn', kind: 'branch', if: {compare: {left: '{{steps.filtern.output.count}}', op: 'gt', right: 0}}, then: ['ausgeben'], else: []},
    {id: 'ausgeben', kind: 'output', target: 'chat', text: '{{steps.filtern.output.count}} Rechnungen'},
  ],
  limits: {max_items: 20, max_runs_per_day: 24, step_timeout_seconds: 120, max_chain: 1},
};

function mount(server, options = {}) {
  const container = new Element('div');
  const toasts = [];
  const files = [];
  const editor = mountFlowEditor(container, {fetchImpl: server.fetchImpl, onToast: text => toasts.push(text),
    saveFile: (name, text) => files.push({name, text}), checkDelay: 0, ...options});
  return {container, editor, toasts, files};
}

// ---------------------------------------------------------------- Pure helpers

test('a new flow starts empty, with the server defaults for its limits, and only its own fields are sent', () => {
  const flow = emptyFlow();
  assert.deepEqual(flow, {version: 1, state: 'draft', revision: 1, name: '', trigger: {kind: 'manual'}, steps: [],
    limits: {max_items: 20, max_runs_per_day: 24, step_timeout_seconds: 120, max_chain: 1}});
  assert.notEqual(emptyFlow().limits, flow.limits);
  assert.deepEqual(Object.keys(flowPayload({...MAIL_FLOW, owner: 'x'})), ['version', 'name', 'trigger', 'steps', 'limits']);
});

test('cards read as plain German: trigger sentence, step count and a calm status', () => {
  assert.equal(flowSummary({trigger_summary: 'täglich um 07:30 Uhr', step_count: 3}), 'Täglich um 07:30 Uhr · 3 Schritte');
  assert.equal(flowSummary({trigger: {kind: 'manual'}, steps: [{}]}), 'Startet nur auf Klick · 1 Schritt');
  assert.equal(triggerSentence({kind: 'schedule', repeat: 'weekdays', time: '08:00'}), 'Startet werktags um 08:00 Uhr');
  assert.equal(triggerSentence({kind: 'schedule', repeat: 'weekly', weekday: 2, time: '08:00'}), 'Startet jeden Mittwoch um 08:00 Uhr');
  assert.equal(triggerSentence({kind: 'schedule', repeat: 'monthly', day: 15, time: '09:00'}), 'Startet am 15. jeden Monats um 09:00 Uhr');
  assert.equal(triggerSentence({kind: 'mail', folder: 'Rechnungen', filter: {all: []}}), 'Startet bei neuer Mail in „Rechnungen“ (mit Filter)');
  assert.equal(statusOf({state: 'draft'}).word, 'Entwurf');
  assert.equal(statusOf({state: 'active', has_draft: false}).word, 'Aktiv');
  assert.equal(statusOf({state: 'active', has_draft: true}).word, 'Änderungen offen');
  assert.equal(statusOf({active: {}, draft: null}, true).word, 'Änderungen offen');
  assert.equal(statusOf(null).word, 'Entwurf');
});

test('a step is named by its kind and what it does', () => {
  assert.equal(stepLabel({kind: 'source', place: 'mail'}), 'Lesen · Mails');
  assert.equal(stepLabel({kind: 'filter', match: {any: [{unread: true}, {has_attachment: true}]}}), 'Filtern · 2 Bedingungen');
  assert.equal(stepLabel({kind: 'transform', action: 'summarize'}), 'Umformen · Zusammenfassen');
  assert.equal(stepLabel({kind: 'branch'}), 'Wenn–Dann');
  assert.equal(stepLabel({kind: 'output', target: 'document', name: '  Wochenbericht '}), 'Ausgeben · Wochenbericht');
  assert.equal(newStepId('filter', [{id: 'filtern'}, {id: 'filtern_2'}]), 'filtern_3');
  assert.equal(exportFileName('Rechnungen & Mahnungen für März'), 'ablauf-rechnungen-mahnungen-fuer-maerz.json');
  assert.equal(exportFileName(XSS), 'ablauf-img-src-x-onerror-alert-1.json');
  assert.equal(exportFileName(''), 'ablauf-ohne-namen.json');
});

test('hints name what is still missing, in everyday words', () => {
  assert.deepEqual(validateClientHint(emptyFlow()), ['Füge einen Schritt hinzu.']);
  const hints = validateClientHint({trigger: {kind: 'feed', url: ''}, steps: [
    {id: 'filtern', kind: 'filter', input: '', match: {all: [{subject_contains: ' '}]}},
    {id: 'wenn', kind: 'branch', if: {}, then: [], else: []},
  ]});
  assert.deepEqual(hints, [
    'Trage beim Auslöser die Feed-Adresse ein.',
    'Füge einen Schritt „Ausgeben“ hinzu, damit der Ablauf etwas zeigt.',
    'Schritt 1 (Filtern): Wähle, woher die Einträge kommen.',
    'Schritt 1 (Filtern): Fülle jede Bedingung aus.',
    'Schritt 2 (Wenn–Dann): Wähle Schritte für „Dann“ oder „Sonst“.',
  ]);
  assert.deepEqual(validateClientHint(MAIL_FLOW), []);
});

test('the AND/OR builder reads and writes the server condition and keeps what it cannot show', () => {
  const rule = {any: [{sender_domain: 'bank.de'}, {has_attachment: true}, {compare: {left: '{{item.title}}', op: 'contains', right: 'Neu'}}]};
  const model = parseCondition(rule, {compare: true});
  assert.deepEqual(model, {mode: 'any', rules: [{type: 'sender_domain', value: 'bank.de'}, {type: 'has_attachment', value: true},
    {type: 'field_contains', field: 'title', value: 'Neu'}]});
  assert.deepEqual(buildCondition(model), rule);
  assert.equal(parseCondition(rule), null, 'a comparison is not offered in a pure mail filter');
  assert.deepEqual(parseCondition({unread: false}), {mode: 'all', rules: [{type: 'unread', value: false}]});
  assert.equal(parseCondition({all: [{not: {unread: true}}]}), null);
  assert.equal(parseCondition({all: [{any: [{unread: true}]}]}), null);
  const branch = parseBranch({compare: {left: '{{steps.filtern.output.count}}', op: 'ge', right: 2}});
  assert.deepEqual(branch, {step: 'filtern', field: 'count', op: 'ge', right: 2});
  assert.deepEqual(buildBranch({...branch, right: '3'}), {compare: {left: '{{steps.filtern.output.count}}', op: 'ge', right: 3}});
  assert.deepEqual(buildBranch({...branch, op: 'empty'}), {compare: {left: '{{steps.filtern.output.count}}', op: 'empty'}});
  assert.equal(parseBranch({all: []}), null);
  assert.deepEqual(traceWord({status: 'skipped'}), {word: 'Übersprungen', tone: 'skipped'});
  assert.equal(traceWord({kind: 'branch', status: 'ran', decision: false}).word, 'Entschieden: Sonst');
  assert.equal(traceWord({kind: 'output', status: 'ran'}).word, 'Erledigt');
});

// ---------------------------------------------------------------- List

test('with no flows the list shows one sentence and one button; the stylesheet loads once', async () => {
  const server = fakeServer();
  const {container, editor} = mount(server);
  await editor.load();
  const empty = byClass(container, 'flow-empty')[0];
  assert.equal(empty.children.length, 2);
  assert.equal(empty.children[0].textContent, 'Noch keine Abläufe – ein Ablauf erledigt Schritt für Schritt etwas für dich.');
  assert.deepEqual(buttons(container).filter(node => node.className.includes('flow-primary')).map(node => node.textContent), ['+ Neuer Ablauf']);
  assert.equal(server.calls[0].url, FLOW_API);
  const links = document.head.children.filter(node => node.tagName === 'LINK');
  assert.deepEqual(links.map(node => node.href), [FLOW_CSS]);
  mount(server);
  assert.equal(document.head.children.filter(node => node.tagName === 'LINK').length, 1);
});

test('cards show name, trigger, steps and status; secondary actions sit in „⋯“', async () => {
  const server = fakeServer([
    {id: 'a', active: MAIL_FLOW, draft: null, revision: 2},
    {id: 'b', active: MAIL_FLOW, draft: {...MAIL_FLOW, name: 'Neu'}, revision: 3},
    {id: 'c', active: null, draft: {...MAIL_FLOW, name: ''}, revision: 1},
  ]);
  const {container, editor} = mount(server);
  await editor.load();
  const cards = byClass(container, 'flow-card');
  assert.deepEqual(cards.map(card => byClass(card, 'flow-pill')[0].textContent), ['Aktiv', 'Änderungen offen', 'Entwurf']);
  assert.equal(byClass(cards[2], 'flow-card-name')[0].textContent, 'Ohne Namen');
  assert.equal(byClass(cards[0], 'flow-card-line')[0].textContent, 'Täglich um 07:30 Uhr · 4 Schritte');
  assert.equal(button(container, 'Löschen'), null);
  const more = byKey(container, 'fe-card-a');
  assert.equal(more.getAttribute('aria-label'), 'Weitere Möglichkeiten');
  more.click();
  assert.equal(byKey(container, 'fe-card-a').getAttribute('aria-expanded'), 'true');
  assert.equal(document.activeElement, byKey(container, 'fe-card-a-0'), 'the first entry gets the focus');
  // Keyboard: arrows move, Escape closes and returns to „⋯“.
  const menu = byClass(container, 'flow-menu')[0];
  menu.dispatch('keydown', {key: 'ArrowDown'});
  assert.equal(document.activeElement.textContent, 'Löschen');
  menu.dispatch('keydown', {key: 'Escape'});
  assert.equal(byClass(container, 'flow-menu').length, 0);
  assert.equal(document.activeElement, byKey(container, 'fe-card-a'));
  // Deleting asks once (it is gone on every device), then the list reloads.
  byKey(container, 'fe-card-a').click();
  byKey(container, 'fe-card-a-1').click();
  assert.match(byClass(container, 'flow-confirm')[0].textContent, /„Rechnungen“ auf allen Geräten löschen\?/);
  byKey(container, 'fe-card-del-a').click();
  await flush();
  assert.equal(server.calls.at(-2).method, 'DELETE');
  assert.equal(server.calls.at(-2).url, `${FLOW_API}/a`);
  assert.equal(byClass(container, 'flow-card').length, 2);
});

// ---------------------------------------------------------------- Editor

test('a new flow is built without JSON, saved as a draft and then offered for activation', async () => {
  const server = fakeServer();
  const {container, editor, toasts} = mount(server);
  await editor.load();
  button(container, '+ Neuer Ablauf').click();
  assert.equal(document.activeElement, byKey(container, 'fe-name'));
  assert.equal(byKey(container, 'fe-main').textContent, 'Speichern');
  assert.equal(byClass(container, 'flow-pill')[0].textContent, 'Entwurf');
  await flush();
  assert.equal(byClass(container, 'flow-check')[0].textContent, 'Noch nicht fertig: Füge einen Schritt hinzu.');
  type(byKey(container, 'fe-name'), 'Rechnungen sammeln');
  // Trigger: schedule with time
  tick(byKey(container, 'fe-trigger-schedule'));
  // Weekly asks for the weekday, monthly for the day; only the chosen repeat keeps its own.
  choose(byKey(container, 'fe-repeat'), 'weekly');
  assert.equal(byKey(container, 'fe-weekday').value, '0');
  choose(byKey(container, 'fe-weekday'), '2');
  assert.equal(byKey(container, 'fe-weekday').value, '2');
  choose(byKey(container, 'fe-repeat'), 'monthly');
  assert.equal(byKey(container, 'fe-weekday'), null);
  choose(byKey(container, 'fe-day'), '15');
  assert.equal(byKey(container, 'fe-day').value, '15');
  choose(byKey(container, 'fe-repeat'), 'weekdays');
  assert.equal(byKey(container, 'fe-day'), null);
  type(byKey(container, 'fe-time'), '07:15');
  // Steps: read mails, then output
  byKey(container, 'fe-add').click();
  assert.equal(document.activeElement, byKey(container, 'fe-add-source'));
  assert.deepEqual(byClass(container, 'flow-kind-name').map(node => node.textContent), ['Lesen', 'Filtern', 'Umformen', 'Wenn–Dann', 'Ausgeben']);
  byKey(container, 'fe-add-source').click();
  assert.equal(document.activeElement, byKey(container, 'fe-step-lesen-name'));
  type(byKey(container, 'fe-step-lesen-folder'), 'Rechnungen');
  byKey(container, 'fe-add').click();
  byKey(container, 'fe-add-output').click();
  const text = byKey(container, 'fe-step-ausgeben-text');
  type(text, 'Neu: ');
  text.selectionStart = 5;
  choose(byKey(container, 'fe-step-ausgeben-text-insert'), '{{steps.lesen.output.count}}');
  assert.equal(text.value, 'Neu: {{steps.lesen.output.count}}');
  assert.equal(document.activeElement, text);
  await flush();
  assert.equal(byClass(container, 'flow-check')[0].hidden, true);
  assert.equal(server.calls.filter(call => call.url.endsWith('/preview')).length > 0, true);
  byKey(container, 'fe-main').click();
  await flush();
  const created = server.calls.find(call => call.method === 'POST' && call.url === FLOW_API);
  assert.deepEqual(created.body.flow, {
    version: 1, name: 'Rechnungen sammeln', trigger: {kind: 'schedule', repeat: 'weekdays', time: '07:15'},
    steps: [{id: 'lesen', kind: 'source', place: 'mail', limit: 20, folder: 'Rechnungen'},
      {id: 'ausgeben', kind: 'output', target: 'chat', text: 'Neu: {{steps.lesen.output.count}}'}],
    limits: {max_items: 20, max_runs_per_day: 24, step_timeout_seconds: 120, max_chain: 1},
  });
  assert.deepEqual(toasts, ['Gespeichert.']);
  assert.equal(byKey(container, 'fe-main').textContent, 'Aktivieren');
  assert.equal(byClass(container, 'flow-pill')[0].textContent, 'Entwurf');
  // Editing again turns the main action back into „Speichern“ and saves the draft in place.
  type(byKey(container, 'fe-name'), 'Rechnungen');
  assert.equal(byKey(container, 'fe-main').textContent, 'Speichern');
  byKey(container, 'fe-limits').parent.open = true;
  type(byKey(container, 'fe-limit-max_items'), '5');
  byKey(container, 'fe-main').click();
  await flush();
  const put = server.calls.find(call => call.method === 'PUT');
  assert.equal(put.url, `${FLOW_API}/f1/draft`);
  assert.equal(put.body.flow.name, 'Rechnungen');
  assert.equal(put.body.flow.limits.max_items, 5);
});

test('the server explains what is wrong, calmly and in place; back saves first', async () => {
  const server = fakeServer([{id: 'a', active: null, draft: MAIL_FLOW, revision: 1}]);
  const {container, editor} = mount(server);
  await editor.openFlow('a');
  server.preview = {valid: false, errors: ['Verweis auf unbekannten Schritt „x“.']};
  type(byKey(container, 'fe-name'), 'Andere');
  await flush();
  assert.equal(byClass(container, 'flow-check')[0].textContent, 'Noch nicht fertig: Verweis auf unbekannten Schritt „x“.');
  server.failNext = 'Die Uhrzeit steht als SS:MM, etwa 07:30.';
  byKey(container, 'fe-back').click();
  await flush();
  const alert = all(container, node => node.getAttribute?.('role') === 'alert')[0];
  assert.match(alert.textContent, /Die Uhrzeit steht als SS:MM/);
  assert.ok(button(container, 'Ohne Speichern zurück'));
  assert.equal(byClass(container, 'flow-edit').length, 1, 'still in the editor');
  byKey(container, 'fe-back').click();
  await flush();
  assert.equal(server.flows.get('a').draft.name, 'Andere');
  assert.equal(byClass(container, 'flow-list').length, 1);
});

test('steps are added, moved and removed with undo; references to a removed step are cleared', async () => {
  const server = fakeServer();
  const {container, editor} = mount(server);
  editor.openNew();
  for (const kind of ['source', 'filter', 'output', 'branch']) {
    byKey(container, 'fe-add').click();
    byKey(container, `fe-add-${kind}`).click();
  }
  const ids = () => byClass(container, 'flow-step')
    .map(node => all(node, one => /^fe-step-.+-name$/.test(one.dataset?.key || ''))[0].dataset.key.replace(/^fe-step-|-name$/g, ''));
  assert.deepEqual(ids(), ['lesen', 'filtern', 'ausgeben', 'wenn']);
  assert.equal(byKey(container, 'fe-step-filtern-input').value, 'lesen', 'a new filter reads from the step before it');
  assert.equal(byKey(container, 'fe-step-lesen-up').disabled, true);
  assert.equal(byKey(container, 'fe-step-wenn-down').disabled, true);
  // The branch: „Wenn Anzahl aus Filtern > 0, dann Ausgeben“
  choose(byKey(container, 'fe-step-wenn-if-step'), 'filtern');
  choose(byKey(container, 'fe-step-wenn-if-op'), 'ge');
  type(byKey(container, 'fe-step-wenn-if-right'), '2');
  tick(byKey(container, 'fe-step-wenn-then-ausgeben'));
  // Move „Wenn–Dann“ up twice: after Lesen.
  byKey(container, 'fe-step-wenn-up').click();
  assert.equal(document.activeElement, byKey(container, 'fe-step-wenn-up'));
  byKey(container, 'fe-step-wenn-up').click();
  assert.deepEqual(ids(), ['lesen', 'wenn', 'filtern', 'ausgeben']);
  byKey(container, 'fe-step-lesen-down').click();
  assert.deepEqual(ids(), ['wenn', 'lesen', 'filtern', 'ausgeben']);
  // Remove the filter: the branch and nothing else lose it, and „Rückgängig“ brings everything back.
  byKey(container, 'fe-step-filtern-remove').click();
  assert.deepEqual(ids(), ['wenn', 'lesen', 'ausgeben']);
  assert.equal(byClass(container, 'flow-undo')[0].children[0].textContent, 'Schritt „Filtern · 1 Bedingung“ entfernt.');
  assert.equal(document.activeElement, byKey(container, 'fe-undo'));
  byKey(container, 'fe-undo').click();
  assert.deepEqual(ids(), ['wenn', 'lesen', 'filtern', 'ausgeben']);
  assert.equal(byClass(container, 'flow-undo').length, 0);
  byKey(container, 'fe-step-ausgeben-remove').click();
  assert.equal(byKey(container, 'fe-step-wenn-then-ausgeben'), null);
  byKey(container, 'fe-undo').click();
  type(byKey(container, 'fe-step-ausgeben-text'), 'Viele Rechnungen');
  byKey(container, 'fe-main').click();
  await flush();
  const sent = server.calls.find(call => call.method === 'POST' && call.url === FLOW_API).body.flow.steps;
  assert.deepEqual(sent.map(step => step.id), ['wenn', 'lesen', 'filtern', 'ausgeben']);
  assert.deepEqual(sent[0], {id: 'wenn', kind: 'branch',
    if: {compare: {left: '{{steps.filtern.output.count}}', op: 'ge', right: 2}}, then: ['ausgeben'], else: []});
});

test('the mail filter is built with „Alle“ or „Mindestens eine“ from everyday rules', async () => {
  const server = fakeServer();
  const {container, editor} = mount(server);
  editor.openNew();
  tick(byKey(container, 'fe-trigger-mail'));
  assert.deepEqual(byClass(container, 'flow-chip').map(node => node.textContent),
    ['Nur auf Klick', 'Zeitplan', 'Neue Mail', 'Feed / RSS', 'Nach einer anderen Automation']);
  type(byKey(container, 'fe-mail-folder'), 'Posteingang');
  tick(byKey(container, 'fe-mail-only'));
  assert.equal(byKey(container, 'fe-mail-mode-all'), null, 'one rule needs no AND/OR choice');
  type(byKey(container, 'fe-mail-r0-value'), 'bank.de');
  byKey(container, 'fe-mail-add').click();
  assert.equal(document.activeElement, byKey(container, 'fe-mail-r1-type'));
  const labels = byKey(container, 'fe-mail-r1-type').children.map(option => option.textContent);
  assert.deepEqual(labels, ['Betreff enthält', 'Absender ist genau', 'Absender kommt von', 'Text enthält', 'Hat einen Anhang',
    'Ist ungelesen', 'Liegt im Ordner']);
  type(byKey(container, 'fe-mail-r1-value'), 'Rechnung');
  byKey(container, 'fe-mail-add').click();
  choose(byKey(container, 'fe-mail-r2-type'), 'has_attachment');
  choose(byKey(container, 'fe-mail-r2-value'), 'false');
  assert.deepEqual(byClass(container, 'flow-chip').slice(5).map(node => node.textContent),
    ['Alle Bedingungen müssen passen', 'Mindestens eine muss passen']);
  tick(byKey(container, 'fe-mail-mode-any'));
  assert.equal(byKey(container, 'fe-mail-mode-any').checked, true);
  byKey(container, 'fe-add').click();
  byKey(container, 'fe-add-output').click();
  type(byKey(container, 'fe-step-ausgeben-text'), 'Neue Mail');
  byKey(container, 'fe-main').click();
  await flush();
  const trigger = server.calls.find(call => call.method === 'POST' && call.url === FLOW_API).body.flow.trigger;
  assert.deepEqual(trigger, {kind: 'mail', folder: 'Posteingang',
    filter: {any: [{sender_domain: 'bank.de'}, {subject_contains: 'Rechnung'}, {has_attachment: false}]}});
  // Removing rules and switching the trigger off the filter
  byKey(container, 'fe-mail-r0-remove').click();
  assert.equal(byKey(container, 'fe-mail-r0-value').value, 'Rechnung');
  tick(byKey(container, 'fe-mail-only'), false);
  assert.equal(byKey(container, 'fe-mail-add'), null);
});

test('a filter built some other way is kept as it is', async () => {
  const flow = clone(MAIL_FLOW);
  flow.steps[1].match = {not: {unread: true}};
  const server = fakeServer([{id: 'a', active: null, draft: flow, revision: 1}]);
  const {container, editor} = mount(server);
  await editor.openFlow('a');
  assert.ok(all(container, node => node.textContent === 'Diese Bedingung wurde anders gebaut und bleibt, wie sie ist.').length);
  type(byKey(container, 'fe-name'), 'Ungelesene');
  byKey(container, 'fe-main').click();
  await flush();
  assert.deepEqual(server.flows.get('a').draft.steps[1].match, {not: {unread: true}});
});

test('activating shows the changes first, in plain German', async () => {
  const server = fakeServer([{id: 'a', active: MAIL_FLOW, draft: {...MAIL_FLOW, name: 'Rechnungen neu'}, revision: 3}]);
  server.diff = ['Name: „Rechnungen“ → „Rechnungen neu“', 'Schritt „ausgeben“: Text geändert'];
  const {container, editor, toasts} = mount(server);
  await editor.openFlow('a');
  assert.equal(byClass(container, 'flow-pill')[0].textContent, 'Änderungen offen');
  assert.equal(byKey(container, 'fe-main').textContent, 'Aktivieren');
  byKey(container, 'fe-menu').click();
  assert.deepEqual(byClass(container, 'flow-menu-item').map(node => node.textContent),
    ['Änderungen ansehen', 'Testlauf', 'Einmal prüfen (nichts speichern)', 'Als Datei speichern', 'Entwurf verwerfen', 'Löschen']);
  byClass(container, 'flow-menu')[0].dispatch('keydown', {key: 'Escape'});
  assert.equal(document.activeElement, byKey(container, 'fe-menu'));
  byKey(container, 'fe-main').click();
  await flush();
  assert.equal(server.calls.at(-1).url, `${FLOW_API}/a/diff`);
  const panel = byClass(container, 'flow-panel')[0];
  assert.equal(byKey(panel, 'fe-panel-title').textContent, 'Das ändert sich');
  assert.deepEqual(byClass(panel, 'flow-changes')[0].children.map(node => node.textContent), server.diff);
  button(panel, 'Jetzt aktivieren').click();
  await flush();
  assert.equal(server.calls.at(-1).url, `${FLOW_API}/a/activate`);
  assert.equal(byClass(container, 'flow-pill')[0].textContent, 'Aktiv');
  assert.equal(byKey(container, 'fe-main').textContent, 'Gespeichert');
  assert.equal(byKey(container, 'fe-main').disabled, true);
  assert.equal(byClass(container, 'flow-panel').length, 0);
  assert.equal(toasts.at(-1), 'Der Ablauf ist aktiv.');
  byKey(container, 'fe-menu').click();
  assert.deepEqual(byClass(container, 'flow-menu-item').map(node => node.textContent),
    ['Testlauf', 'Einmal prüfen (nichts speichern)', 'Als Datei speichern', 'Löschen']);
});

test('a first activation says when it will start; discarding a draft keeps the active version', async () => {
  const server = fakeServer([
    {id: 'a', active: null, draft: MAIL_FLOW, revision: 1},
    {id: 'b', active: MAIL_FLOW, draft: {...MAIL_FLOW, name: 'Weg damit'}, revision: 2},
  ]);
  const {container, editor} = mount(server);
  await editor.openFlow('a');
  byKey(container, 'fe-main').click();
  await flush();
  assert.equal(byKey(container, 'fe-panel-title').textContent, 'Ablauf aktivieren');
  assert.ok(all(container, node => node.textContent === 'Danach gilt: Startet täglich um 07:30 Uhr.').length);
  assert.equal(server.calls.some(call => call.url.endsWith('/diff')), false);
  await editor.openFlow('b');
  byKey(container, 'fe-menu').click();
  button(container, 'Entwurf verwerfen').click();
  button(container, 'Verwerfen').click();
  await flush();
  assert.equal(server.calls.at(-1).url, `${FLOW_API}/b/discard-draft`);
  assert.equal(byKey(container, 'fe-name').value, 'Rechnungen');
  assert.equal(byClass(container, 'flow-pill')[0].textContent, 'Aktiv');
});

test('the test run uses editable made-up entries and shows each step calmly', async () => {
  const server = fakeServer([{id: 'a', active: MAIL_FLOW, draft: null, revision: 2}]);
  server.trace = [
    {id: 'lesen', kind: 'source', status: 'ran', input: 'Testdaten: 2 Einträge', decision: null,
      output: {items: [{subject: 'Rechnung März'}], count: 2}, note: 'Nichts gelesen; Testdaten benutzt.'},
    {id: 'filtern', kind: 'filter', status: 'ran', input: '2 Einträge aus „lesen“', decision: null,
      output: {items: [{subject: 'Rechnung April'}], count: 1}, note: '1 von 2 passen.'},
    {id: 'wenn', kind: 'branch', status: 'ran', input: 'Bedingung geprüft', decision: true, output: {decision: true}, note: 'Weiter mit „Dann“.'},
    {id: 'ausgeben', kind: 'output', status: 'skipped', input: '', decision: null, output: null, note: 'Anderer Zweig von „wenn“ gewählt.'},
  ];
  const {container, editor} = mount(server);
  await editor.openFlow('a');
  byKey(container, 'fe-menu').click();
  button(container, 'Testlauf').click();
  await flush();
  assert.equal(document.activeElement, byKey(container, 'fe-panel-title'));
  assert.equal(byKey(container, 'fe-sample-lesen-0-subject').value, 'Rechnung März');
  type(byKey(container, 'fe-sample-lesen-0-subject'), 'Rechnung April');
  tick(byKey(container, 'fe-sample-lesen-1-unread'));
  byKey(container, 'fe-sample-lesen-add').click();
  assert.equal(document.activeElement, byKey(container, 'fe-sample-lesen-2-sender'));
  byKey(container, 'fe-sample-lesen-2-remove').click();
  assert.equal(byKey(container, 'fe-main').textContent, 'Gespeichert', 'sample data does not change the flow');
  button(container, 'Testlauf starten').click();
  await flush();
  const call = server.calls.at(-1);
  assert.equal(call.url, `${FLOW_API}/a/simulate`);
  assert.equal(call.body.sample.steps.lesen.length, 2);
  assert.equal(call.body.sample.steps.lesen[0].subject, 'Rechnung April');
  assert.equal(call.body.sample.steps.lesen[1].unread, true);
  assert.deepEqual(Object.keys(call.body.sample), ['trigger', 'steps']);
  const items = byClass(container, 'flow-trace-item');
  assert.deepEqual(items.map(item => byClass(item, 'flow-pill')[0].textContent), ['Erledigt', 'Erledigt', 'Entschieden: Dann', 'Übersprungen']);
  assert.deepEqual(items.map(item => byClass(item, 'flow-trace-name')[0].textContent),
    ['1. Lesen · Mails', '2. Filtern · 1 Bedingung', '3. Wenn–Dann', '4. Ausgeben · in den Chat']);
  assert.equal(byClass(items[3], 'flow-trace-note')[0].textContent, 'Anderer Zweig von „wenn“ gewählt.');
  assert.equal(byClass(items[1], 'flow-trace-items')[0].textContent, 'Rechnung April');
  assert.equal(document.activeElement, byKey(container, 'fe-trace-title'));
  assert.ok(all(container, node => node.textContent === 'Testlauf fertig, nichts wurde verschickt.').length);
  // Only the simulate call: nothing is saved or activated by a test run.
  assert.deepEqual(server.calls.map(one => one.method), ['GET', 'POST']);
});

const RUN = {state: 'partial', outcome: 'result', reason: XSS, new_keys: [], steps: [
  {id: 'lesen', kind: 'source', state: 'succeeded', summary: '2 Mails gelesen.'},
  {id: 'filtern', kind: 'filter', state: 'failed', summary: XSS},
  {id: 'wenn', kind: 'branch', state: 'skipped', summary: 'Übersprungen, weil „filtern“ fehlt.'},
  {id: 'ausgeben', kind: 'output', state: 'needs_user', summary: 'Dein Konto darf keine Dokumente nutzen.'},
]};

test('a whole run ends in one plain word', () => {
  const word = (state, outcome = 'result') => runWord({state, outcome}).word;
  assert.deepEqual([word('succeeded'), word('succeeded', 'nothing'), word('partial'), word('needs_user'), word('outcome_unclear'), word('failed')],
    ['Erledigt', 'Nichts Neues', 'Teilweise', 'Braucht dich', 'Braucht dich', 'Fehlgeschlagen']);
});

test('„Jetzt ausführen“ only for an active flow; it runs once and shows every step', async () => {
  const server = fakeServer([
    {id: 'a', active: MAIL_FLOW, draft: null, revision: 2},
    {id: 'b', active: null, draft: MAIL_FLOW, revision: 1},
  ]);
  const {container, editor, toasts} = mount(server);
  await editor.openFlow('b');
  assert.equal(byKey(container, 'fe-run'), null);
  byKey(container, 'fe-menu').click();
  assert.equal(button(container, 'Einmal prüfen (nichts speichern)'), null);
  await editor.openFlow('a');
  assert.equal(byKey(container, 'fe-main').hidden, true, 'one main action: nothing to save');
  assert.match(byKey(container, 'fe-run').className, /flow-primary/);
  let release;
  server.runGate = new Promise(resolve => { release = resolve; });
  server.run = RUN;
  byKey(container, 'fe-run').click();
  assert.equal(byKey(container, 'fe-run').textContent, 'Läuft …');
  assert.equal(byKey(container, 'fe-run').disabled, true);
  byKey(container, 'fe-menu').click();
  button(container, 'Einmal prüfen (nichts speichern)').click();
  release();
  await flush();
  assert.deepEqual(server.calls.filter(call => call.url.endsWith('/run')), [{url: `${FLOW_API}/a/run`, method: 'POST', body: {dry_run: false}}]);
  const card = byClass(container, 'flow-run')[0];
  assert.deepEqual(byClass(card, 'flow-pill').map(node => node.textContent),
    ['Teilweise', 'Erledigt', 'Fehlgeschlagen', 'Übersprungen', 'Braucht dich']);
  assert.deepEqual(byClass(card, 'flow-trace-note').map(node => node.textContent), [XSS, ...RUN.steps.map(step => step.summary)]);
  assert.equal(byClass(card, 'flow-trace-name')[0].textContent, '1. Lesen · Mails');
  assert.equal(toasts.at(-1), 'Lauf: Teilweise.');
  assert.equal(byKey(container, 'fe-run').textContent, 'Jetzt ausführen');
  button(card, 'Schließen').click();
  assert.equal(byClass(container, 'flow-run').length, 0);
});

test('„Einmal prüfen“ saves nothing; refusals and a lost connection are said calmly', async () => {
  const server = fakeServer([{id: 'a', active: MAIL_FLOW, draft: {...MAIL_FLOW, name: 'Neu'}, revision: 3}]);
  let offline = false;
  const fetchImpl = (...args) => (offline ? Promise.reject(new Error('down')) : server.fetchImpl(...args));
  const {container, editor} = mount(server, {fetchImpl});
  await editor.openFlow('a');
  assert.doesNotMatch(byKey(container, 'fe-run').className, /flow-primary/, '„Aktivieren“ stays the main action');
  assert.equal(byKey(container, 'fe-main').hidden, false);
  server.run = {state: 'succeeded', outcome: 'nothing', reason: 'Nichts auszugeben.', steps: [], new_keys: []};
  byKey(container, 'fe-menu').click();
  button(container, 'Einmal prüfen (nichts speichern)').click();
  await flush();
  assert.deepEqual(server.calls.at(-1).body, {dry_run: true});
  const text = byClass(container, 'flow-run')[0].textContent;
  for (const part of ['Einmal geprüft', 'Nichts Neues', 'Nichts wurde gespeichert.', 'ohne deine offenen Änderungen']) assert.ok(text.includes(part), part);
  for (const detail of ['Dieser Ablauf läuft gerade schon.', 'Schalte den Ablauf zuerst ein.']) {
    server.runStatus = 409;
    server.run = {detail};
    byKey(container, 'fe-run').click();
    await flush();
    assert.equal(byClass(byClass(container, 'flow-run')[0], 'flow-error')[0].textContent, detail);
    assert.equal(byKey(container, 'fe-run').disabled, false);
  }
  offline = true;
  byKey(container, 'fe-run').click();
  await flush();
  assert.match(byClass(container, 'flow-run')[0].textContent, /Keine Verbindung/);
});

test('export downloads the server file as it is; import always lands as a draft', async () => {
  const secret = {...MAIL_FLOW, owner: 'lars', steps: MAIL_FLOW.steps.map(step => ({...step}))};
  const server = fakeServer([{id: 'a', active: secret, draft: null, revision: 2}]);
  const {container, editor, files, toasts} = mount(server);
  await editor.load();
  byKey(container, 'fe-card-a').click();
  button(container, 'Als Datei speichern').click();
  await flush();
  assert.equal(server.calls.at(-1).url, `${FLOW_API}/a/export`);
  assert.equal(files.length, 1);
  assert.equal(files[0].name, 'ablauf-rechnungen.json');
  assert.doesNotMatch(files[0].text, /owner|lars|password|token/);
  assert.deepEqual(JSON.parse(files[0].text).steps, MAIL_FLOW.steps);
  assert.equal(toasts.at(-1), 'Datei gespeichert – ohne Zugangsdaten.');
  // Import: empty → hint, no request; with secrets → the server's reason; clean → editor as draft.
  byKey(container, 'fe-list-menu').click();
  button(container, 'Ablauf importieren').click();
  assert.equal(document.activeElement, byKey(container, 'fe-panel-title'));
  const before = server.calls.length;
  button(container, 'Importieren').click();
  await flush();
  assert.equal(server.calls.length, before);
  assert.equal(all(container, node => node.getAttribute?.('role') === 'alert')[0].textContent, 'Wähle eine Datei oder füge den Inhalt ein.');
  type(byKey(container, 'fe-import-text'), JSON.stringify({...MAIL_FLOW, password: 'geheim'}));
  button(container, 'Importieren').click();
  await flush();
  assert.match(all(container, node => node.getAttribute?.('role') === 'alert')[0].textContent, /enthält Zugangsdaten/);
  assert.equal(byClass(container, 'flow-list').length, 1);
  const file = byKey(container, 'fe-import-file');
  file.files = [{text: async () => files[0].text}];
  file.dispatch('change');
  await flush();
  assert.equal(byKey(container, 'fe-import-text').value, files[0].text);
  button(container, 'Importieren').click();
  await flush();
  assert.deepEqual(server.calls.at(-1), {url: `${FLOW_API}/import`, method: 'POST', body: {json: files[0].text}});
  assert.equal(byClass(container, 'flow-edit').length, 1);
  assert.equal(byClass(container, 'flow-pill')[0].textContent, 'Entwurf');
  assert.equal(byKey(container, 'fe-main').textContent, 'Aktivieren');
  assert.equal(toasts.at(-1), 'Als Entwurf übernommen. Er läuft erst, wenn du ihn aktivierst.');
});

test('names, steps, changes and test notes with HTML stay literal text', async () => {
  const evil = clone(MAIL_FLOW);
  evil.name = XSS;
  evil.steps[0].name = XSS;
  evil.trigger = {kind: 'mail', folder: XSS};
  const server = fakeServer([{id: 'a', active: evil, draft: {...evil}, revision: 2}]);
  server.diff = [`Name: „${XSS}“ → „x“`];
  server.trace = [{id: 'lesen', kind: 'source', status: 'ran', input: XSS, decision: null,
    output: {text: XSS, items: []}, note: XSS}];
  const {container, editor, toasts} = mount(server);
  await editor.load();
  assert.equal(byClass(container, 'flow-card-name')[0].textContent, XSS);
  await editor.openFlow('a');
  assert.equal(byKey(container, 'fe-name').value, XSS);
  assert.equal(byKey(container, 'fe-step-lesen-name').value, XSS);
  assert.equal(byKey(container, 'fe-mail-folder').value, XSS);
  byKey(container, 'fe-main').click();
  await flush();
  assert.equal(byClass(container, 'flow-changes')[0].children[0].textContent, `Name: „${XSS}“ → „x“`);
  button(container, 'Abbrechen').click();
  byKey(container, 'fe-menu').click();
  button(container, 'Testlauf').click();
  await flush();
  button(container, 'Testlauf starten').click();
  await flush();
  assert.equal(byClass(container, 'flow-trace-note')[0].textContent, XSS);
  assert.equal(byClass(container, 'flow-trace-text')[0].textContent, XSS);
  assert.equal(byClass(container, 'flow-trace-name')[0].textContent, `1. Lesen · ${XSS}`);
  server.failNext = XSS;
  byKey(container, 'fe-menu').click();
  button(container, 'Löschen').click();
  button(container, 'Löschen').click();
  await flush();
  assert.equal(all(container, node => node.getAttribute?.('role') === 'alert')[0].children[0].textContent, XSS);
  // Nothing was ever parsed as HTML: no image element exists, no handler attribute was set.
  assert.equal(all(container, node => node.tagName === 'IMG').length, 0);
  assert.equal(all(container, node => Object.keys(node.attributes || {}).some(name => name.startsWith('on'))).length, 0);
  assert.ok(toasts.every(text => typeof text === 'string'));
});

test('touch targets and labels: every button and field can be reached and named', async () => {
  const server = fakeServer([{id: 'a', active: MAIL_FLOW, draft: null, revision: 2}]);
  const {container, editor} = mount(server);
  await editor.openFlow('a');
  for (const node of buttons(container)) assert.ok(node.textContent.trim() || node.getAttribute('aria-label'), node.dataset.key);
  for (const node of all(container, one => ['INPUT', 'SELECT', 'TEXTAREA'].includes(one.tagName))) {
    const labelled = node.getAttribute('aria-label') || node.parent?.tagName === 'LABEL' || node.parent?.parent?.tagName === 'LABEL';
    assert.ok(labelled, node.dataset.key);
  }
  assert.equal(byKey(container, 'fe-step-lesen-remove').getAttribute('aria-label'), 'Schritt entfernen');
  const listening = documentListeners.click.length;
  editor.destroy();
  assert.equal(container.children.length, 0);
  assert.equal(documentListeners.click.length, listening - 1, 'the outside click listener is gone');
});

test('the stylesheet uses only shared design values and 44 px touch targets', async () => {
  const {readFile} = await import('node:fs/promises');
  const css = await readFile(new URL('../myai/web/css/flow.css', import.meta.url), 'utf8');
  const rules = css.replace(/\/\*[\s\S]*?\*\//g, '');
  assert.doesNotMatch(rules, /#[0-9a-f]{3,8}\b|rgba?\(/i, 'colours come from tokens.css');
  assert.doesNotMatch(rules, /font-family:(?!\s*var\()/, 'fonts come from tokens.css');
  assert.doesNotMatch(rules, /border-radius:\s*\d/, 'corners come from tokens.css');
  assert.match(rules, /min-height: 44px/);
  assert.match(rules, /@media \(max-width: 520px\)/);
  const js = await readFile(new URL('../myai/web/js/myaiFlowEditor.js', import.meta.url), 'utf8');
  assert.doesNotMatch(js, /innerHTML|outerHTML|insertAdjacentHTML|document\.write/);
});
