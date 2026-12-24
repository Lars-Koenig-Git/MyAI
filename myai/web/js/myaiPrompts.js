// In „Wissen und Verhalten“ stehen die eigenen Regeln, unter „Weitere Anweisungen“ die Texte von MyAI.
// Was ein Schloss trägt, kommt aus der Vorschau (myai/turn_preview.py) und lässt sich nur ansehen.

import { styledConfirm } from './ui.js?v=20261223v51';
import uiModule from './ui.js?v=20261223v51';

const API = '/api/myai/prompts';
const box = document.getElementById('myai-prompts');
const rules = document.getElementById('myai-brain-own-rules');

let data = null;  // {prompts, limit}
let locked = null;  // was fest mitgeht, oder null
let loading = null;
let writing = false;
const drafts = new Map();  // Kennung -> angefangener Text; er bleibt, bis er gespeichert oder verworfen ist
const open = new Set();  // aufgeklappte Zeilen
let taking = false;  // der frühere Antwortstil steht schon im Feld der eigenen Regeln
const originals = new Set();  // Zeilen, die gerade das Original zeigen

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function button(className, text, run) {
  const node = el('button', className, text);
  node.type = 'button';
  node.addEventListener('click', run);
  return node;
}

async function ask(path = '', method = 'GET', body) {
  let response;
  try {
    response = await fetch(API + path, {method, cache: 'no-store', credentials: 'same-origin',
      ...(body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {})});
  } catch (_) { throw new Error('MyAI ist gerade nicht erreichbar. Bitte noch einmal versuchen.'); }
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof answer.detail === 'string' ? answer.detail : 'Das hat gerade nicht geklappt. Bitte noch einmal versuchen.');
  return answer;
}

// Einen Text ablegen; text null heißt „auf Original“.
const put = (key, text) => ask(`/${key}`, ...(text === null ? ['DELETE'] : ['PUT', {text}]));

function took(answer) {
  data = answer;
  render();
  window.dispatchEvent(new CustomEvent('myai:prompts-changed'));
}

const own = item => item.changed ? item.text : null;

async function write(run, saved = () => {}) {
  if (writing) return false;
  writing = true;
  try {
    const answer = await run();
    saved();
    took(answer);
    return true;
  } catch (error) {
    uiModule.showError(error.message);
    return false;
  } finally {
    writing = false;
  }
}

async function store(item, text, said, saved) {
  const before = own(item);
  if (!await write(() => put(item.key, text), saved)) return false;
  uiModule.showUndoToast(said, () => write(() => put(item.key, before)));
  return true;
}

function done(item) {
  drafts.delete(item.key);
  originals.delete(item.key);
}

async function save(item, text) {
  const draft = drafts.get(item.key);
  const former = taking && item.group === 'rules' && text.trim();
  const said = text.trim() ? `„${item.name}“ gespeichert. Gilt ab der nächsten Nachricht.` : `„${item.name}“ ist aus.`;
  if (await store(item, text, item.group === 'rules' && !text.trim() ? 'Eigene Regeln gelöscht.' : said, () => {
    if (drafts.get(item.key) === draft) done(item);
  })) {
    if (former) await dropFormer();
  }
}

async function reset(item) {
  await store(item, null, `„${item.name}“ ist wieder wie am Anfang.`, () => done(item));
}

// Textfeld mit Zähler, sobald es eng wird; `run` speichert, `stop` verwirft.
function editor(item, {rows, placeholder, stop, label}) {
  const part = el('div', 'myai-prompt-edit');
  const field = el('textarea');
  field.rows = rows;
  field.value = drafts.get(item.key) ?? item.text;
  field.placeholder = placeholder;
  if (label) field.setAttribute('aria-label', label);
  const note = el('p', 'myai-prompt-note');
  note.setAttribute('role', 'status');
  const keep = button('confirm-btn confirm-btn-primary', 'Speichern', async () => {
    keep.disabled = true;
    await save(item, field.value);
    check();
  });
  const drop = button('memory-toolbar-btn', 'Abbrechen', stop);
  const actions = el('div', 'myai-prompt-actions');
  actions.append(keep, drop);
  function check() {
    const length = [...field.value].length;
    const over = length > data.limit;
    note.hidden = length < data.limit * 0.9;
    note.textContent = over
      ? `Zu lang: ${length.toLocaleString('de-DE')} von höchstens ${data.limit.toLocaleString('de-DE')} Zeichen.`
      : `${length.toLocaleString('de-DE')} von ${data.limit.toLocaleString('de-DE')} Zeichen`;
    note.classList.toggle('is-wrong', over);
    keep.disabled = over || field.value === item.text;
    drop.hidden = field.value === item.text;
  }
  field.addEventListener('input', () => { drafts.set(item.key, field.value); check(); });
  part.append(field, note, actions);
  check();
  return {part, field, actions, check};
}

// ------------------------------------------------------------------------------------------------ eigene Regeln

function rulesPart(item) {
  const part = el('section', 'myai-prompt-rules');
  const title = el('label', '', 'So soll MyAI sich verhalten');
  title.htmlFor = 'myai-prompt-rules-text';
  const edit = editor(item, {rows: 3, placeholder: 'z. B. Sieze mich und antworte kurz.',
    stop: () => { done(item); taking = false; render(); }});
  edit.field.id = 'myai-prompt-rules-text';
  const show = () => { edit.actions.hidden = edit.field.value === item.text; };
  edit.field.addEventListener('input', show);
  show();
  part.append(title, edit.part, ...formerPart(item));
  return part;
}

// Was früher unter „Antwortstil“ stand („Vor/Nach jeder Nachricht“) und keine Regel geworden ist: Es wirkt nicht mehr,
// geht aber erst weg, wenn die Person es übernimmt oder verwirft.
function formerPart(item) {
  if (!data.former) return [];
  const part = el('div', 'myai-prompt-former');
  const actions = el('div', 'myai-prompt-actions');
  actions.append(button('memory-toolbar-btn', 'In meine Regeln übernehmen', () => {
    drafts.set(item.key, [drafts.get(item.key) ?? item.text, data.former].filter(Boolean).join('\n\n'));
    taking = true;
    render();
    document.getElementById('myai-prompt-rules-text').focus();
  }), button('myai-brain-link', 'Verwerfen', async () => {
    if (!await styledConfirm('Diesen Text verwerfen? Er ist dann weg.', {confirmText: 'Verwerfen', danger: true})) return;
    await dropFormer();
  }));
  part.append(el('p', 'myai-prompt-note', 'Das stand früher unter „Antwortstil“. Es gilt gerade nicht:'), words(data.former));
  // Übernommen, aber noch nicht gespeichert: Der Text steht oben im Feld.
  if (!taking) part.append(actions);
  return [part];
}

async function dropFormer() {
  await write(() => ask('/former', 'DELETE'), () => { taking = false; });
}

// ------------------------------------------------------------------------------------------------ eine Anweisung

function words(text) {
  const node = el('pre', '', text);
  node.dataset.myaiUserContent = '';
  return node;
}

function lockSign() {
  const sign = el('span', 'myai-prompt-lock');
  sign.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>';
  return sign;
}

function line(id, name, said, marks = []) {
  const node = el('details', 'myai-brain-text myai-prompt');
  node.dataset.prompt = id;
  node.open = open.has(id);
  node.addEventListener('toggle', () => { if (node.open) open.add(id); else open.delete(id); });
  const title = el('summary');
  title.append(el('strong', '', name), ...marks, el('small', '', said));
  node.append(title);
  return node;
}

function fold(item) {
  const marks = [];
  if (item.changed) marks.push(el('em', item.text ? 'is-changed' : 'is-off', item.text ? 'von dir geändert' : 'aus, von dir geleert'));
  const node = line(item.key, item.name, item.use, marks);
  const part = el('div', 'myai-prompt-body');
  node.append(part);
  if (originals.has(item.key)) part.append(...originalPart(item));
  else part.append(...editPart(item));
  return node;
}

function redraw(item, focus) {
  const before = box.querySelector(`[data-prompt="${item.key}"]`);
  open.add(item.key);
  const node = fold(item);
  before.replaceWith(node);
  if (focus) node.querySelector(focus)?.focus({preventScroll: true});
  node.scrollIntoView({block: 'nearest'});
}

// Merken: Themen stehen an einem anderen Ort als die Anweisung.
function more(item) {
  if (item.key !== 'learn') return [];
  const note = el('p', 'myai-prompt-note', 'Hier steht, wie MyAI aussucht und aufschreibt. Einzelne Themen nennst du unter ');
  note.append(button('myai-brain-link', 'Was MyAI sich merken soll →', () => window.__myaiOpenBrain?.('rules')));
  return [note];
}

function fixedNote(item) {
  if (!item.fixed) return [];
  const note = el('p', 'myai-prompt-note');
  note.append(lockSign(), el('span', '', item.fixed));
  return [note];
}

function editPart(item) {
  const edit = editor(item, {rows: Math.min(12, Math.max(4, Math.ceil(item.text.length / 70))),
    placeholder: 'Leer heißt: MyAI bekommt dazu keine Anweisung.', label: item.name,
    stop: () => { done(item); redraw(item, 'textarea'); }});
  if (item.changed) edit.actions.append(button('myai-brain-link', 'Auf Original zurücksetzen', () => {
    originals.add(item.key);
    redraw(item, 'button');
  }));
  const notes = item.original_changed
    ? [el('p', 'myai-prompt-note', 'MyAI bringt hier inzwischen ein anderes Original mit. Dein Text gilt weiter.')]
    : [];
  return [...notes, edit.part, ...fixedNote(item), ...more(item)];
}

function originalPart(item) {
  const actions = el('div', 'myai-prompt-actions');
  actions.append(button('confirm-btn confirm-btn-primary', 'Original nehmen', () => void reset(item)),
    button('memory-toolbar-btn', 'Meinen Text behalten', async () => {
      // Noch einmal gespeichert, gehört dein Text zum neuen Original: Der Hinweis ist weg.
      if (item.original_changed) {
        await write(() => put(item.key, item.text), () => originals.delete(item.key));
      } else {
        originals.delete(item.key);
        redraw(item, 'textarea');
      }
    }));
  return [el('p', 'myai-prompt-note', 'Das ist das Original:'), words(item.original), actions];
}

// ------------------------------------------------------------------------------------------------ die Seite

function list(title, said, nodes) {
  const part = el('section', 'myai-prompt-part');
  const head = el('h3', '', title);
  if (said) head.append(el('small', '', said));
  const rows = el('div', 'myai-brain-texts');
  rows.append(...nodes);
  part.append(head, rows);
  return part;
}

function lockedLine(item) {
  const node = line(`lock:${item.key}`, item.name, item.why);
  node.classList.add('is-locked');
  node.querySelector('strong').prepend(lockSign());
  const part = el('div', 'myai-prompt-body');
  part.append(words(item.text));
  node.append(part);
  return node;
}

function changedPart(items) {
  if (!items.length) return [];
  const part = el('p', 'myai-prompt-changed', items.length === 1 ? `Von dir geändert: „${items[0].name}“. ` : `${items.length} Texte sind von dir geändert. `);
  part.append(button('myai-brain-link', 'Alles auf Original', () => void resetAll(items)));
  return [part];
}

async function resetAll(items) {
  const names = items.map(item => `„${item.name}“`).join(', ');
  if (!await styledConfirm(`Alles auf Original? ${names} ${items.length === 1 ? 'ist' : 'sind'} dann wieder wie am Anfang. Deine eigenen Regeln bleiben.`,
    {confirmText: 'Auf Original', title: 'Alles auf Original'})) return;
  if (await write(() => ask('', 'DELETE'), () => items.forEach(done))) {
    uiModule.showToast('Alles ist wieder wie am Anfang.');
  }
}

function render() {
  if (!data) return;
  const group = name => data.prompts.filter(item => item.group === name);
  const changed = data.prompts.filter(item => item.changed && item.group !== 'rules');
  rules.replaceChildren(...group('rules').map(rulesPart));
  box.replaceChildren(
    ...changedPart(changed),
    list('So arbeitet MyAI', 'Das liest ein Modell, bevor es dir antwortet. Ein Modell auf dem Handy liest davon nur „Sprache und Ton“, dazu „Modell auf dem Handy“ weiter unten.', [...group('system').map(fold), ...(locked || []).map(lockedLine)]),
    list('Prompts für andere Aufgaben', 'Anweisungen für alles, was MyAI außer Antworten noch schreibt.', group('task').map(fold)));
}

async function loadLocked() {
  if (!window.__myaiTurnBody) return null;
  const wanted = await window.__myaiTurnBody('');
  const response = await fetch('/api/myai/brain/preview', {method: 'POST', cache: 'no-store', credentials: 'same-origin',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify(wanted)});
  return response.ok ? (await response.json()).locked : null;
}

function load() {
  if (loading) return loading;
  const said = text => {
    for (const part of [rules, box]) part.replaceChildren(el('p', 'myai-brain-note', text));
  };
  if (!data) said('Wird geladen …');
  const before = data;
  loading = ask().then(answer => {
    if (writing || data !== before || JSON.stringify(data) === JSON.stringify(answer)) return;
    data = answer;
    render();
  }).catch(error => { if (!data) said(error.message); }).finally(() => { loading = null; });
  return loading;
}

async function loadPage() {
  await load();
  locked = await loadLocked().catch(() => null);
  const list = box.querySelector('.myai-brain-texts');
  list?.querySelectorAll('.myai-prompt.is-locked').forEach(node => node.remove());
  list?.append(...(locked || []).map(lockedLine));
}

// Öffnet die Seite gleich bei einer Anweisung.
window.__myaiOpenPrompt = key => {
  open.add(key);
  window.__myaiOpenBrain?.('prompt');
  void load().then(() => box.querySelector(`[data-prompt="${key}"]`)?.scrollIntoView({block: 'start'}));
};

window.addEventListener('myai:brain-page', ({detail}) => {
  if (detail.page === 'prompt') void loadPage();
  if (detail.page === 'main' && !rules.closest('#memory-modal').classList.contains('hidden')) void load();
});
