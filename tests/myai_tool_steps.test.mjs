import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { actionReceiptElement, actionReceiptSummary, rowText, stepHeaderHtml, stepOutcome, stepProblem, stepProblemsElement, stepRow,
  stepRows, stepSummary, trackStep } from '../myai/web/js/myaiToolSteps.js';

test('saved steps read as plain sentences', () => {
  assert.equal(stepSummary({tool: 'manage_todos', command: '{"action": "add", "title": "Browser-Aufgabe", "note_type": "todo"}'}),
    'Aufgabe „Browser-Aufgabe“ angelegt');
  assert.equal(stepSummary({tool: 'manage_calendar', command: '{"action": "create_event", "summary": "Zahnarzt", "dtstart": "tomorrow 10am"}',
    output: 'Termin erstellt: Zahnarzt: 2026-12-03 10:00 bis 2026-12-03 11:00'}), 'Termin „Zahnarzt“ am 3.12. um 10 Uhr angelegt');
  assert.equal(stepSummary({tool: 'web_search', command: 'Öffnungszeiten Bürgerbüro'}), 'Im Web gesucht: „Öffnungszeiten Bürgerbüro“');
  assert.equal(stepSummary({tool: 'start_work', command: '{"goal": "Reise planen"}'}), 'Auftrag „Reise planen“ gestartet');
  assert.equal(stepSummary({tool: 'web_fetch', command: '{"url": "https://www.example.com/a"}'}), 'Webseite gelesen: example.com');
});

test('the memory tool runs on lines; its step says what was kept', () => {
  assert.equal(stepSummary({tool: 'manage_memory', command: 'add\nDie Schwester heißt Klara.\nfact\nmeine Schwester heißt Klara'}),
    'Gemerkt: „Die Schwester heißt Klara.“');
  assert.equal(stepSummary({tool: 'manage_memory', command: 'add\nMag Tee', output: 'Gespeichert.', confirmation: {id: 'a'.repeat(32), summary: 'Merken?'}}),
    'Etwas zum Merken vorgeschlagen');
  assert.equal(stepSummary({tool: 'manage_memory', command: 'propose\nMag Tee'}), 'Etwas zum Merken vorgeschlagen');
  // The words of the output decide nothing.
  assert.equal(stepSummary({tool: 'manage_memory', command: 'add\nMag Tee', output: 'Noch nicht gespeichert: Text'}), 'Gemerkt: „Mag Tee“');
  assert.equal(stepSummary({tool: 'manage_memory', command: 'search\nSchwester'}), 'Erinnerungen durchsucht');
});

test('the header hides raw data behind Details and never says "Erledigt"', () => {
  const html = stepHeaderHtml({tool: 'manage_todos', command: '{"action": "add", "title": "<b>X</b>"}', exit_code: 0});
  assert.match(html, /Aufgabe „&lt;b&gt;X&lt;\/b&gt;“ angelegt/);
  assert.match(html, />Details</);
  assert.doesNotMatch(html, /Erledigt|"action"/);
  assert.match(stepHeaderHtml({tool: 'manage_calendar', exit_code: 1}), /Kalender: hat nicht geklappt/);
  assert.match(stepHeaderHtml({tool: 'manage_calendar', status: 'failed', exit_code: 2}), /Kalender: hat nicht geklappt/);
  // A broken off step that only read has no open outcome; one that changes something may have one.
  assert.match(stepHeaderHtml({tool: 'web_fetch', status: 'started'}), /– abgebrochen/);
  assert.match(stepHeaderHtml({tool: 'manage_calendar', status: 'started'}), /– Ergebnis offen/);
});

test('a failed step names the reason, the next step and the matching setting', () => {
  const calendar = stepProblem({tool: 'manage_calendar', exit_code: 1,
    output: 'Verbinde und wähle zuerst einen Kalender dieses Anbieters in den Kalenderkonten aus.'});
  assert.equal(calendar.setting.target, 'calendar');
  assert.match(calendar.reason, /Kalenderkonten/);
  assert.equal(stepProblem({tool: 'web_search', exit_code: 1, code: 'BRAVE_SEARCH_KEY_REQUIRED', output: 'Schlüssel fehlt.'}).setting.target, 'search');
  assert.equal(stepProblem({tool: 'manage_calendar', exit_code: 1,
    output: 'Es gibt mehrere Kalender dieses Anbieters. Nenne den gewünschten Kalender in Anführungszeichen.'}).setting, null);
  assert.equal(stepProblem({tool: 'web_search', exit_code: 1, output: 'Brave meldet ein Suchlimit.'}).setting, null);
  const raw = stepProblem({tool: 'delegate_task', exit_code: 1, output: '{"error": "x"}'});
  assert.equal(raw.reason, 'Der Schritt konnte nicht abgeschlossen werden.');
  assert.equal(raw.setting, null);
  assert.match(raw.next, /noch einmal/);
});

test('a first change that only asked never reads as done (U5 B)', () => {
  assert.equal(stepSummary({tool: 'manage_todos', command: '{"action": "add", "title": "Einkauf", "note_type": "todo"}',
    confirmation: {kind: 'ask', id: 'a'.repeat(32), summary: 'Darf ich …?'}}), 'Gefragt, ob ich das künftig direkt darf');
});

test('a search or page that failed needs no note of its own, a missing setting does', () => {
  const failed = {exit_code: 1, output: 'Die Webseite konnte nicht gelesen werden.'};
  assert.equal(stepProblemsElement([{...failed, tool: 'web_fetch'}, {...failed, tool: 'web_search'}, {...failed, tool: 'search_literature'}]), null);
  assert.equal(stepProblemsElement([{tool: 'web_search', exit_code: 1, output: 'Die Suchanfrage enthält etwas, das wie ein Passwort, ein Zugangscode, eine IBAN oder eine Kartennummer aussieht. Suche ohne diese Angabe.'}]), null);
  const before = globalThis.document, window = globalThis.window;
  const node = () => ({append() {}, setAttribute() {}});
  globalThis.document = {createElement: node};
  globalThis.window = {};
  try {
    assert.ok(stepProblemsElement([{...failed, tool: 'manage_todos'}]));
    assert.ok(stepProblemsElement([{tool: 'web_search', exit_code: 1, output: 'Brave hat den Suchschlüssel abgelehnt.'}]));
  } finally { globalThis.document = before; globalThis.window = window; }
});

test('a search that is not set up yet is a plain hint, not a failure', () => {
  const missing = {tool: 'web_search', exit_code: 1, status: 'failed',
    output: 'Öffne „Websuche“ und richte einen Suchdienst ein oder wähle einen vorhandenen aus.'};
  for (const event of [missing, {...missing, output: 'Für die Suche mit Brave fehlt der Brave-Schlüssel. Öffne „Websuche“ und trage ihn ein.'}]) {
    const html = stepHeaderHtml(event);
    assert.match(html, /Websuche: noch nicht eingerichtet/);
    assert.doesNotMatch(html, /geklappt|✗/);
    assert.equal(stepProblem(event).missing, true);
    assert.equal(stepProblem(event).setting.label, 'Websuche einrichten');
  }
  const rejected = stepProblem({tool: 'web_search', exit_code: 1, output: 'Brave hat den Suchschlüssel abgelehnt.'});
  assert.ok(!rejected.missing && rejected.setting);
  assert.match(stepHeaderHtml({tool: 'manage_todos', exit_code: 1}), /hat nicht geklappt/);
  const before = globalThis.document, window = globalThis.window;
  const made = [];
  globalThis.document = {createElement() { const node = {dataset: {}, append() {}, setAttribute() {}, addEventListener() {}}; made.push(node); return node; }};
  globalThis.window = {__myaiStepSettings: {search() {}}};
  try {
    assert.ok(stepProblemsElement([missing]));
    const texts = made.map(node => node.textContent).join('|');
    assert.ok(made.some(node => node.className === 'myai-step-problem is-hint'));
    assert.match(texts, /Die Websuche ist noch nicht eingerichtet\./);
    assert.doesNotMatch(texts, /geklappt/);
  } finally { globalThis.document = before; globalThis.window = window; }
});

function noteTexts(events) {
  const before = globalThis.document, window = globalThis.window;
  const made = [];
  globalThis.document = {createElement() { const node = {dataset: {}, append() {}, setAttribute() {}, addEventListener() {}}; made.push(node); return node; }};
  globalThis.window = {};
  try {
    return stepProblemsElement(events) ? made.map(node => node.textContent).filter(Boolean).join('|') : null;
  } finally { globalThis.document = before; globalThis.window = window; }
}

const documents = (action, fields, exit_code, output = '') =>
  ({tool: 'manage_documents', command: JSON.stringify({action, ...fields}), exit_code, output});
const refused = 'Ungültige Dokumentaktion: Unbekannte Felder: limit. Für read: document_id.';
const failedRead = documents('read', {document_id: 'a', limit: 5}, 1, refused);
const read = documents('read', {document_id: 'a'}, 0, 'Dokument gelesen.');

test('only unresolved write failures or missing settings show a card under the answer', () => {
  assert.equal(noteTexts([failedRead]), null);
  assert.equal(noteTexts([{tool: 'search_chats', exit_code: 1, output: 'Ungültige Suche in früheren Gesprächsnachrichten.'}]), null);
  assert.equal(noteTexts([{tool: 'read_attachment', exit_code: 1, output: 'Konnte nicht gelesen werden.'}]), null);
  assert.equal(noteTexts([{tool: 'manage_memory', command: 'search\nKaffee', exit_code: 1, output: 'Keine Treffer.'}]), null);
  assert.equal(noteTexts([{...failedRead, output: 'Dokumentzugriff ist nicht erlaubt.'}, read]), 'Dokumente: Das hat nicht geklappt.|Dokumentzugriff ist nicht erlaubt.|Versuch es noch einmal oder formuliere die Bitte anders.');
  const failedPropose = documents('propose', {document_id: 'a'}, 1, refused);
  const okPropose = documents('propose', {document_id: 'a'}, 0, 'Vorschlag gespeichert.');
  assert.equal(noteTexts([failedPropose, failedPropose, okPropose]), null);
  assert.equal(noteTexts([documents('create', {}, 1, refused), documents('create', {}, 0)]), null);
  for (const events of [
    [failedPropose],
    [okPropose, failedPropose],
    [failedPropose, {...okPropose, pending: true}],
    [documents('propose', {document_id: 'a'}, 1, 'Die Textstelle passt nicht.'), documents('propose', {document_id: 'b'}, 0)],
    [documents('create', {}, 1, refused)],
  ]) assert.ok(noteTexts(events), JSON.stringify(events));
});

test('a request that stays wrong tells the person what did not happen without blaming them', () => {
  const reads = stepProblem(failedRead);
  assert.match(reads.reason, /Das Dokument konnte nicht gelesen werden\./);
  assert.match(reads.reason, /nichts verändert/);
  assert.doesNotMatch(reads.reason, /limit|Unbekannte Felder|Ungültig/);
  assert.doesNotMatch(reads.next, /Sag noch einmal/);
  assert.match(stepProblem(documents('create', {}, 1, refused)).reason, /nicht angelegt/);
  assert.match(stepProblem(documents('propose', {document_id: 'a'}, 1, refused)).reason, /nicht vorgeschlagen/);
  assert.match(stepProblem(documents('search', {}, 1, refused)).reason, /Suche/);
  assert.match(noteTexts([documents('propose', {document_id: 'a'}, 1, refused)]), /Dokumente: Das hat nicht geklappt\./);
  // Other document failures keep their own words.
  assert.equal(stepProblem(documents('read', {document_id: 'a'}, 1, 'Dokument nicht gefunden.')).reason, 'Dokument nicht gefunden.');
});

test('the closing receipt line reports only real tool outcomes', () => {
  // Pure lookups and questions need no closing line.
  assert.equal(actionReceiptSummary([]), null);
  assert.equal(actionReceiptSummary([
    {tool: 'web_search', exit_code: 0},
    {tool: 'search_chats', exit_code: 1, output: 'Fehler'},
    {tool: 'manage_calendar', command: '{"action":"list_events"}', exit_code: 0},
  ]), null);

  assert.deepEqual(actionReceiptSummary([
    {tool: 'manage_calendar', command: '{"action":"create_event"}', exit_code: 0},
  ]), {tone: 'ok', text: '✓ Termin eingetragen'});

  assert.deepEqual(actionReceiptSummary([
    {tool: 'manage_calendar', command: '{"action":"create_event"}', exit_code: 0},
    {tool: 'manage_mail', command: '{"action":"draft"}', exit_code: 0},
  ]), {tone: 'waiting', text: '✓ Termin eingetragen · Mail-Entwurf wartet · nichts gesendet'});

  assert.deepEqual(actionReceiptSummary([
    {tool: 'manage_todos', command: '{"action":"add"}', exit_code: 0},
    {tool: 'manage_todos', command: '{"action":"add"}', exit_code: 0},
  ]), {tone: 'ok', text: '✓ 2 Aufgaben angelegt'});

  assert.deepEqual(actionReceiptSummary([
    documents('propose', {document_id: 'a'}, 1, refused),
    documents('propose', {document_id: 'a'}, 0),
  ]), {tone: 'waiting', text: 'Änderungsvorschlag wartet'});

  assert.deepEqual(actionReceiptSummary([
    {tool: 'manage_memory', command: 'add\nMag Tee', exit_code: 0, confirmation: {kind: 'ask'}},
  ]), {tone: 'waiting', text: 'Freigabe wartet auf dich'});

  assert.deepEqual(actionReceiptSummary([
    {tool: 'manage_memory', command: 'add\nMag Tee', exit_code: 0, confirmation: {id: 'a'}},
  ]), {tone: 'waiting', text: 'Merken wartet auf dich'});

  assert.deepEqual(actionReceiptSummary([
    {tool: 'manage_memory', command: 'propose\nMag Tee', exit_code: 0},
  ]), {tone: 'waiting', text: 'Merken wartet auf dich'});

  assert.deepEqual(actionReceiptSummary([
    {tool: 'manage_todos', command: '{"action":"add"}', exit_code: 0, confirmation: {kind: 'ask'}},
  ]), {tone: 'waiting', text: 'Freigabe wartet auf dich'});

  assert.deepEqual(actionReceiptSummary([
    documents('create', {}, 1, refused),
  ]), {tone: 'error', text: '✗ Dokument nicht angelegt'});

  // Mixed: no check mark, both sides named with their counts.
  assert.deepEqual(actionReceiptSummary([
    documents('create', {title: 'A'}, 0),
    {tool: 'manage_todos', command: '{"action":"add","title":"B"}', exit_code: 1, output: 'Datenbank voll'},
  ]), {tone: 'partial', text: 'Teilweise geklappt: 1 Dokument angelegt · 1 Aufgabe nicht angelegt'});

  // An open write may or may not have happened: say so.
  assert.deepEqual(actionReceiptSummary([
    {tool: 'manage_calendar', command: '{"action":"create_event"}', status: 'started'},
  ]), {tone: 'waiting', text: 'Ergebnis offen: bitte nachsehen, ob es gespeichert wurde'});
  assert.deepEqual(actionReceiptSummary([
    {tool: 'manage_calendar', command: '{"action":"create_event","summary":"A"}', exit_code: 0},
    {tool: 'manage_calendar', command: '{"action":"create_event","summary":"B"}', status: 'started'},
  ]), {tone: 'partial', text: 'Noch nicht alles bestätigt: 1 Termin eingetragen · Ergebnis offen: bitte nachsehen, ob es gespeichert wurde'});

  const before = globalThis.document;
  const made = [];
  globalThis.document = {createElement() { const node = {setAttribute() {}}; made.push(node); return node; }};
  try {
    const el = actionReceiptElement([{tool: 'manage_calendar', command: '{"action":"create_event"}', exit_code: 0}]);
    assert.equal(el.className, 'myai-action-receipt is-ok');
    assert.equal(el.textContent, '✓ Termin eingetragen');
  } finally { globalThis.document = before; }
});

// ---- Honest receipts, target-aware retries, one shared step status ----

const calendar = (summary, exit_code, extra = {}) => ({tool: 'manage_calendar', exit_code,
  command: JSON.stringify({action: 'create_event', summary, ...extra.fields}), output: exit_code ? 'Der Kalender war nicht erreichbar.' : 'Termin erstellt.',
  ...extra.event});
const todo = (title, exit_code) => ({tool: 'manage_todos', command: JSON.stringify({action: 'add', title}), exit_code,
  output: exit_code ? 'Datenbank voll' : 'Angelegt.'});

// A tree of plain nodes: enough to count cards, next steps and buttons.
function problemBox(events, settings = {}) {
  const before = globalThis.document, window = globalThis.window;
  const node = () => ({dataset: {}, children: [], className: '', append(...items) { this.children.push(...items); },
    setAttribute() {}, addEventListener() {}});
  globalThis.document = {createElement: node};
  globalThis.window = {__myaiStepSettings: settings};
  try { return stepProblemsElement(events); } finally { globalThis.document = before; globalThis.window = window; }
}
const flat = box => [box, ...(box.children || []).flatMap(flat)].filter(Boolean);

test('a later success for another target never hides the failure (Termin A fails, Termin B works)', () => {
  const events = [calendar('Termin A', 1), calendar('Termin B', 0)];
  assert.equal(stepRow(events[0], {events, index: 0}).state, 'failed');
  assert.equal(stepRow(events[1], {events, index: 1}).state, 'ok');
  assert.match(noteTexts(events), /Kalender: Das hat nicht geklappt\.\|Der Kalender war nicht erreichbar\./);
  const receipt = actionReceiptSummary(events);
  assert.deepEqual(receipt, {tone: 'partial', text: 'Teilweise geklappt: 1 Termin eingetragen · 1 Termin nicht eingetragen'});
  assert.doesNotMatch(receipt.text, /✓/);
  // The other order is the same.
  assert.equal(actionReceiptSummary([calendar('Termin B', 0), calendar('Termin A', 1)]).tone, 'partial');
});

test('a retry for the same target settles the failure, and the step says so', () => {
  const events = [calendar('Zahnarzt', 1), calendar('  zahnarzt ', 0)];
  assert.equal(noteTexts(events), null);
  assert.deepEqual(actionReceiptSummary(events), {tone: 'ok', text: '✓ Termin eingetragen'});
  const row = stepRow(events[0], {events, index: 0});
  assert.equal(row.state, 'retried');
  assert.equal(row.tone, 'retried');
  assert.equal(row.text, 'Kalender: erst nicht geklappt, dann gelungen');
  assert.doesNotMatch(rowText(row), /✓/);
  // A first try with a date the calendar could not read, fixed afterwards, is the same appointment.
  assert.equal(noteTexts([calendar('Zahnarzt', 1, {fields: {dtstart: 'morgen früh'}}),
    calendar('Zahnarzt', 0, {fields: {dtstart: '2026-12-03 10:00'}})]), null);
  // The same title on another day is another appointment.
  assert.ok(noteTexts([calendar('Training', 1, {fields: {dtstart: '2026-12-03 10:00'}}),
    calendar('Training', 0, {fields: {dtstart: '2026-12-05 10:00'}})]));
});

test('a chain of failed tries is settled only for the target that worked', () => {
  const events = [calendar('A', 1), calendar('B', 1), calendar('B', 0)];
  assert.equal(stepRow(events[0], {events, index: 0}).state, 'failed');
  assert.equal(stepRow(events[1], {events, index: 1}).state, 'retried');
  assert.deepEqual(actionReceiptSummary(events), {tone: 'partial', text: 'Teilweise geklappt: 1 Termin eingetragen · 1 Termin nicht eingetragen'});
  // Ids beat titles.
  const byId = (id, exit_code) => documents('read', {document_id: id}, exit_code, exit_code ? 'Dokument nicht gefunden.' : 'Gelesen.');
  assert.equal(noteTexts([byId('a', 1), byId('b', 0)]), null, 'a failed read needs no card');
  const edit = (id, exit_code) => documents('delete', {document_id: id}, exit_code, exit_code ? 'Nicht gefunden.' : '');
  assert.ok(noteTexts([edit('a', 1), edit('b', 0)]));
  assert.equal(noteTexts([edit('a', 1), edit('a', 0)]), null);
});

test('without a target only the very next attempt counts as the retry', () => {
  const bare = exit_code => ({tool: 'manage_todos', command: '{"action":"add"}', exit_code, output: exit_code ? 'Fehler' : 'Angelegt.'});
  assert.equal(noteTexts([bare(1), bare(0)]), null);
  assert.equal(noteTexts([bare(1), bare(1), bare(0)]), null);
  // Another attempt between them is still open: the failure stays visible.
  assert.ok(noteTexts([bare(1), {...bare(0), pending: true}, bare(0)]));
  // A named target against a call without one is no proof either.
  assert.ok(noteTexts([todo('Einkauf', 1), {tool: 'manage_calendar', command: '{"action":"create_event"}', exit_code: 0}]));
  assert.ok(noteTexts([todo('Einkauf', 1), todo('Steuer', 0)]));
});

test('a mixed receipt names both sides, with counts, and never shows a check mark', () => {
  const mixed = actionReceiptSummary([todo('A', 0), todo('B', 0), todo('C', 1)]);
  assert.deepEqual(mixed, {tone: 'partial', text: 'Teilweise geklappt: 2 Aufgaben angelegt · 1 Aufgabe nicht angelegt'});
  assert.doesNotMatch(mixed.text, /[✓✗]/);
  assert.deepEqual(actionReceiptSummary([todo('A', 1), todo('B', 1)]), {tone: 'error', text: '✗ 2 Aufgaben nicht angelegt'});
  assert.deepEqual(actionReceiptSummary([todo('A', 0), todo('B', 0)]), {tone: 'ok', text: '✓ 2 Aufgaben angelegt'});
  // Done next to a write whose outcome is unknown: asked to check, no check mark.
  const unsure = actionReceiptSummary([todo('A', 0), {tool: 'manage_calendar', command: '{"action":"create_event"}', status: 'started'}]);
  assert.equal(unsure.tone, 'partial');
  assert.match(unsure.text, /^Noch nicht alles bestätigt: 1 Aufgabe angelegt · Ergebnis offen: bitte nachsehen, ob es gespeichert wurde$/);
  // A failure that is not a change of a known kind is counted all the same.
  assert.equal(actionReceiptSummary([todo('A', 0), {tool: 'delegate_task', exit_code: 1, output: 'Fehler'}]).text,
    'Teilweise geklappt: 1 Aufgabe angelegt · 1 Änderung nicht geklappt');
  // The element carries the tone for styling.
  const before = globalThis.document;
  globalThis.document = {createElement() { return {setAttribute() {}}; }};
  try { assert.equal(actionReceiptElement([todo('A', 0), todo('C', 1)]).className, 'myai-action-receipt is-partial'); }
  finally { globalThis.document = before; }
});

test('outcomes come from structured fields, never from the words of the output', () => {
  assert.equal(stepOutcome({tool: 'manage_todos', status: 'started'}), 'pending');
  assert.equal(stepOutcome({tool: 'manage_todos', pending: true}), 'pending');
  assert.equal(stepOutcome({tool: 'manage_todos', status: 'failed', exit_code: 1}), 'failed');
  assert.equal(stepOutcome({tool: 'manage_todos', exit_code: 3, output: 'Alles gut.'}), 'failed');
  assert.equal(stepOutcome({tool: 'manage_todos', status: 'completed', exit_code: 0, output: 'Fehler: kaputt'}), 'ok');
  // A text that sounds like waiting does not wait.
  assert.deepEqual(actionReceiptSummary([{tool: 'manage_memory', command: 'add\nMag Tee', exit_code: 0, output: 'Wartet noch'}]),
    {tone: 'ok', text: '✓ Gemerkt'});
  // A step that is still open at the end says that the result is open and what to do.
  const open = stepRow({tool: 'manage_calendar', status: 'started'});
  assert.equal(open.text, 'Kalender – Ergebnis offen');
  assert.match(open.note, /unklar, ob das gespeichert wurde/);
  assert.equal(stepRow({tool: 'web_fetch', status: 'started'}).note, '');
});

test('a failed step reads the same as the saved answer, from the first start to the reopened chat', () => {
  const running = (event, count) => ({manage_calendar: 'Kalender wird bearbeitet …', project_action: `Projekt … (${count})`}[event.tool] || '');
  const items = [];
  const seen = [];
  const feed = (phase, event) => { trackStep(items, phase, event); seen.push(stepRows(items, {running}).map(rowText)); };
  // What the stream sends (no `status` on results) ...
  feed('start', {tool: 'manage_calendar', command: calendar('A', 0).command});
  feed('result', {tool: 'manage_calendar', command: calendar('A', 1).command, output: 'Der Kalender war nicht erreichbar.', exit_code: 1});
  feed('start', {tool: 'manage_calendar', command: calendar('B', 0).command});
  assert.deepEqual(seen.at(-1), ['✗ Kalender: hat nicht geklappt', 'Kalender wird bearbeitet …']);
  feed('result', {tool: 'manage_calendar', command: calendar('B', 0).command, output: 'Termin erstellt.', exit_code: 0});
  feed('start', {tool: 'project_action', command: '{}'});
  feed('result', {tool: 'project_action', command: '{}', output: 'Fertig.', exit_code: 0});
  const live = stepRows(items, {running}).map(rowText);
  // ... and what the saved answer holds (with `status`).
  const saved = [
    {...calendar('A', 1), status: 'failed', round: 1},
    {...calendar('B', 0), status: 'completed', round: 1},
    {tool: 'project_action', command: '{}', output: 'Fertig.', exit_code: 0, status: 'completed', round: 1},
  ];
  assert.deepEqual(stepRows(saved).map(rowText), live);
  assert.deepEqual(live.length, 3);
  // The same line as the header of the saved step.
  const header = stepHeaderHtml(saved[0], {events: saved, index: 0});
  assert.ok(header.includes('Kalender: hat nicht geklappt') && header.includes('✗'));
  // The result before its start (an early result) lands in the same place.
  const early = [];
  trackStep(early, 'result', {tool: 'manage_calendar', command: calendar('A', 0).command, output: 'x', exit_code: 1});
  assert.deepEqual(stepRows(early).map(rowText), ['✗ Kalender: hat nicht geklappt']);
  // A step that was turned away is gone; one that never finished stays open.
  trackStep(items, 'start', {tool: 'manage_todos', command: '{"action":"add"}'});
  assert.equal(stepRows(items, {running}).at(-1).text, 'Aufgaben – Ergebnis offen');
  trackStep(items, 'drop', {tool: 'manage_todos'});
  assert.equal(stepRows(items).length, 3);
});

test('running commands of the project are one row that counts along, finished or not', () => {
  const step = (extra = {}) => ({tool: 'project_action', command: '{}', output: 'Fertig.', exit_code: 0, ...extra});
  const running = (event, count) => `Projekt wird aktualisiert (${count})`;
  assert.deepEqual(stepRows([step(), step({status: 'started', exit_code: null})], {running}).map(rowText), ['Projekt wird aktualisiert (2)']);
  const done = stepRows([step(), step(), step({exit_code: 1, output: 'Nein.'})]);
  assert.equal(done.length, 1);
  assert.equal(done[0].state, 'ok');
  assert.equal(stepRows([step({exit_code: 1}), step({exit_code: 1})])[0].state, 'failed');
  // A plain progress line is its own row and breaks no group.
  assert.deepEqual(stepRows([{note: 'Deep Research sucht …'}, step()]).map(rowText), ['Deep Research sucht …', '✓ Projekt aktualisiert']);
});

test('all problems end in one note with one next step and at most one button', () => {
  const opened = [];
  const settings = {search() { opened.push('search'); }, calendar() { opened.push('calendar'); }};
  const events = [
    {tool: 'web_search', exit_code: 1, output: 'Brave hat den Suchschlüssel abgelehnt.'},
    {tool: 'manage_calendar', exit_code: 1, output: 'Verbinde und wähle zuerst einen Kalender dieses Anbieters in den Kalenderkonten aus.'},
    todo('A', 1), todo('B', 1),
    {tool: 'manage_documents', command: '{"action":"create"}', exit_code: 1, output: 'Dokumentzugriff ist nicht erlaubt.'},
  ];
  const box = problemBox(events, settings);
  const nodes = flat(box);
  assert.equal(nodes.filter(node => node.className?.startsWith('myai-step-problem ')).length
    + nodes.filter(node => node.className === 'myai-step-problem').length, 1, 'one card');
  assert.equal(nodes.filter(node => node.className === 'myai-step-problem-next').length, 1, 'one next step');
  assert.equal(nodes.filter(node => node.dataset?.setting).length, 1, 'one button');
  assert.equal(nodes.filter(node => node.className === 'myai-step-problem-entry').length, 3, 'three reasons, the rest counted');
  const button = nodes.find(node => node.dataset?.setting);
  assert.equal(button.dataset.setting, 'search');
  assert.equal(button.textContent, 'Websuche einrichten');
  // No setting to open: the retry sentence stands alone, without a button.
  const plain = flat(problemBox([todo('A', 1)]));
  assert.equal(plain.filter(node => node.className === 'myai-step-problem-next').length, 1);
  assert.equal(plain.filter(node => node.dataset?.setting).length, 0);
});

test('long mixed receipts and error cards wrap on a phone', async () => {
  const css = await readFile(new URL('../myai/web/myai.css', import.meta.url), 'utf8');
  const rule = selector => css.split('}').filter(block => block.includes(selector + ' {')).join('\n');
  assert.match(rule('.myai-step-problem'), /overflow-wrap: anywhere/);
  assert.match(rule('.myai-action-receipt'), /overflow-wrap: anywhere/);
  assert.match(rule('.myai-process li'), /overflow-wrap: anywhere/);
  assert.match(css, /\.myai-action-receipt\.is-error, \.myai-action-receipt\.is-partial/);
});

test('the line stops saying that a card waits once the person has decided it, also after a reload', () => {
  const listeners = [];
  const before = globalThis.document;
  globalThis.document = {
    createElement: () => ({setAttribute() {}, textContent: '', hidden: false, className: ''}),
    addEventListener: (name, run) => listeners.push(run),
  };
  try {
    const line = actionReceiptElement([{tool: 'manage_todos', exit_code: 0, confirmation: {kind: 'ask', id: 'card-1'}}]);
    assert.equal(line.textContent, 'Freigabe wartet auf dich');
    // The card says so on the click, and again when it finds itself decided while loading.
    listeners.forEach(run => run({detail: {id: 'card-1'}}));
    assert.deepEqual([line.hidden, line.textContent], [true, '']);
  } finally {
    globalThis.document = before;
  }
});
