// Abläufe (Phase 8B): die Liste der Abläufe und ein ruhiger Editor für Auslöser, Schritte, Filter und Grenzen, mit
// Änderungen ansehen, Testlauf, „Jetzt ausführen“, Export und Import. Geprüft und ausgeführt wird nur auf dem Server
// (myai/automation_flow.py); hier entstehen nur die Angaben. Jeder Text landet als Text im DOM (textContent, value),
// nie als HTML.

export const FLOW_API = '/api/myai/assistant/flows';
export const FLOW_CSS = '/static/css/flow.css?v=20261222v2';

const MAX_STEPS = 20;
const LIMITS = {
  max_items: {label: 'Höchstens Einträge je Lauf', min: 1, max: 100, value: 20},
  max_runs_per_day: {label: 'Höchstens Läufe am Tag', min: 1, max: 48, value: 24},
  step_timeout_seconds: {label: 'Zeitgrenze je Schritt (Sekunden)', min: 5, max: 600, value: 120},
  max_chain: {label: 'Höchstens verkettete Automationen', min: 0, max: 3, value: 1},
};
export const TRIGGER_KINDS = [
  ['manual', 'Nur auf Klick'],
  ['schedule', 'Zeitplan'],
  ['mail', 'Neue Mail'],
  ['feed', 'Feed / RSS'],
  ['automation_finished', 'Nach einer anderen Automation'],
];
const REPEATS = [['hourly', 'stündlich'], ['daily', 'täglich'], ['weekdays', 'werktags'], ['weekly', 'wöchentlich'], ['monthly', 'monatlich']];
const WEEKDAYS = ['Montag', 'Dienstag', 'Mittwoch', 'Donnerstag', 'Freitag', 'Samstag', 'Sonntag']
  .map((label, index) => [String(index), label]);
const MONTH_DAYS = Array.from({length: 28}, (_, index) => [String(index + 1), `${index + 1}.`]);
const STEP_KINDS = [
  ['source', 'Lesen', 'Mails, Dokumente, Kalender oder Feed'],
  ['filter', 'Filtern', 'Nur passende Einträge behalten'],
  ['transform', 'Umformen', 'Zusammenfassen, Felder herausziehen oder Vorlage'],
  ['branch', 'Wenn–Dann', 'Je nach Ergebnis weitermachen'],
  ['output', 'Ausgeben', 'Im Chat, als Dokument oder als Hinweis'],
];
const KIND_LABELS = Object.fromEntries(STEP_KINDS.map(([kind, label]) => [kind, label]));
const STEP_IDS = {source: 'lesen', filter: 'filtern', transform: 'umformen', branch: 'wenn', output: 'ausgeben'};
const PLACES = [['mail', 'Mails'], ['documents', 'Dokumente'], ['calendar', 'Kalender'], ['feed', 'Feed / RSS']];
const TRANSFORMS = [['summarize', 'Zusammenfassen'], ['extract', 'Felder herausziehen'], ['format', 'In eine Vorlage bringen']];
const TARGETS = [['chat', 'Chat'], ['document', 'Dokument'], ['notice', 'Hinweis']];
const OPS = [
  ['gt', 'ist größer als'], ['ge', 'ist mindestens'], ['lt', 'ist kleiner als'], ['le', 'ist höchstens'],
  ['eq', 'ist gleich'], ['ne', 'ist nicht'], ['contains', 'enthält'], ['empty', 'ist leer'], ['not_empty', 'ist nicht leer'],
];
const OUTPUT_FIELDS = {count: 'Anzahl', text: 'Text', decision: 'Entscheidung'};
// Rules of the mail filter: [key, label, kind of value, placeholder]
const RULES = [
  ['subject_contains', 'Betreff enthält', 'text', 'z. B. Rechnung'],
  ['sender_equals', 'Absender ist genau', 'text', 'name@beispiel.de'],
  ['sender_domain', 'Absender kommt von', 'text', 'beispiel.de'],
  ['body_contains', 'Text enthält', 'text', 'Wort oder Satz'],
  ['has_attachment', 'Hat einen Anhang', 'bool', ''],
  ['unread', 'Ist ungelesen', 'bool', ''],
  ['folder_equals', 'Liegt im Ordner', 'text', 'Posteingang'],
];
const FIELD_RULE = ['field_contains', 'Feld enthält', 'field', 'Wort'];
const ITEM_FIELDS = [['subject', 'Betreff'], ['sender', 'Absender'], ['title', 'Titel'], ['summary', 'Kurztext'], ['body', 'Text']];
// Made-up entries for the test run, per place: [field, label, kind]
const SAMPLE_FIELDS = {
  mail: [['sender', 'Absender', 'text'], ['subject', 'Betreff', 'text'], ['body', 'Text', 'text'],
    ['has_attachment', 'Mit Anhang', 'bool'], ['unread', 'Ungelesen', 'bool']],
  feed: [['title', 'Titel', 'text'], ['summary', 'Text', 'text'], ['link', 'Link', 'text']],
  documents: [['title', 'Titel', 'text'], ['text', 'Text', 'text']],
  calendar: [['title', 'Titel', 'text'], ['start', 'Beginn', 'text']],
};
const SAMPLES = {
  mail: [
    {sender: 'anna@beispiel.de', subject: 'Rechnung März', body: 'Anbei die Rechnung.', has_attachment: true, unread: true},
    {sender: 'neu@laden.example', subject: 'Angebote der Woche', body: 'Neue Angebote', has_attachment: false, unread: false},
  ],
  feed: [{title: 'Neuer Beitrag', summary: 'Ein kurzer Text', link: 'https://beispiel.de/1'}],
  documents: [{title: 'Notiz', text: 'Ein kurzer Text'}],
  calendar: [{title: 'Termin', start: '2026-12-22T09:00'}],
};
const ITEM_REF = /^\{\{\s*item\.([A-Za-z0-9][A-Za-z0-9_-]{0,63})\s*\}\}$/;
const STEP_REF = /^\{\{\s*steps\.([a-z][a-z0-9_]{0,31})\.output\.([A-Za-z0-9][A-Za-z0-9_-]{0,63})\s*\}\}$/;

// ---------------------------------------------------------------- Pure helpers

const isObject = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const clone = value => (value === undefined ? undefined : JSON.parse(JSON.stringify(value)));
const labelOf = (pairs, key) => pairs.find(([value]) => value === key)?.[1] || '';
const steps = count => (count === 1 ? '1 Schritt' : `${count} Schritte`);
const capital = text => (text ? text[0].toUpperCase() + text.slice(1) : text);

export function emptyFlow() {
  const limits = Object.fromEntries(Object.entries(LIMITS).map(([key, limit]) => [key, limit.value]));
  return {version: 1, state: 'draft', revision: 1, name: '', trigger: {kind: 'manual'}, steps: [], limits};
}

// What is sent: only the flow's own fields; state and revision are the server's.
export function flowPayload(flow) {
  const {version = 1, name = '', trigger, steps: list = [], limits = {}} = flow;
  return clone({version, name, trigger, steps: list, limits});
}

export function triggerSentence(trigger) {
  const kind = trigger?.kind;
  if (kind === 'schedule') {
    const time = trigger.time && trigger.repeat !== 'hourly' ? ` um ${trigger.time} Uhr` : '';
    let often = labelOf(REPEATS, trigger.repeat) || 'nach Zeitplan';
    if (trigger.repeat === 'weekly') often = `jeden ${labelOf(WEEKDAYS, String(trigger.weekday ?? 0))}`;
    if (trigger.repeat === 'monthly') often = `am ${trigger.day ?? 1}. jeden Monats`;
    return `Startet ${often}${time}`;
  }
  if (kind === 'mail') {
    const folder = trigger.folder ? ` in „${trigger.folder}“` : '';
    return `Startet bei neuer Mail${folder}${trigger.filter ? ' (mit Filter)' : ''}`;
  }
  if (kind === 'feed') return 'Startet bei neuem Eintrag im Feed';
  if (kind === 'automation_finished') return 'Startet nach einer anderen Automation';
  return 'Startet nur auf Klick';
}

// One line for a list card: the plain-German trigger and how many steps; from the list entry or from a flow.
export function flowSummary(entry) {
  const trigger = entry?.trigger_summary ? capital(String(entry.trigger_summary)) : triggerSentence(entry?.trigger);
  const count = Number.isInteger(entry?.step_count) ? entry.step_count : (entry?.steps || []).length;
  return `${trigger} · ${steps(count)}`;
}

// „Aktiv“, „Entwurf“ or „Änderungen offen“ for a list entry or an opened flow (with local unsaved changes).
export function statusOf(record, dirty = false) {
  const active = record ? Boolean(record.active) || record.state === 'active' : false;
  if (!active) return {word: 'Entwurf', tone: 'draft'};
  if (dirty || record.draft || record.has_draft) return {word: 'Änderungen offen', tone: 'open'};
  return {word: 'Aktiv', tone: 'active'};
}

function countRules(rule) {
  if (!isObject(rule)) return 0;
  const [[key, value] = []] = Object.entries(rule);
  if (key === 'all' || key === 'any') return (Array.isArray(value) ? value : []).reduce((sum, part) => sum + countRules(part), 0);
  if (key === 'not') return countRules(value);
  return 1;
}

export function stepLabel(step) {
  const kind = KIND_LABELS[step?.kind] || 'Schritt';
  const name = typeof step?.name === 'string' ? step.name.trim() : '';
  if (name) return `${kind} · ${name}`;
  let detail = '';
  if (step?.kind === 'source') detail = labelOf(PLACES, step.place);
  else if (step?.kind === 'filter') {
    const count = countRules(step.match);
    detail = count === 1 ? '1 Bedingung' : `${count} Bedingungen`;
  } else if (step?.kind === 'transform') detail = labelOf(TRANSFORMS, step.action);
  else if (step?.kind === 'output') detail = {chat: 'in den Chat', document: 'als Dokument', notice: 'als Hinweis'}[step.target] || '';
  return detail ? `${kind} · ${detail}` : kind;
}

function emptyRule(rule) {
  if (!isObject(rule)) return true;
  const [[key, value] = []] = Object.entries(rule);
  if (key === 'all' || key === 'any') return !Array.isArray(value) || !value.length || value.some(emptyRule);
  if (key === 'not') return emptyRule(value);
  if (key === 'compare') return !isObject(value) || !String(value.left || '').trim();
  return typeof value === 'string' && !value.trim();
}

// Short German hints for what is still missing, before the server checks everything; [] when nothing obvious is.
export function validateClientHint(flow) {
  const hints = [];
  const trigger = flow?.trigger || {};
  if (trigger.kind === 'feed' && !String(trigger.url || '').trim()) hints.push('Trage beim Auslöser die Feed-Adresse ein.');
  if (trigger.kind === 'automation_finished' && !String(trigger.automation || '').trim()) {
    hints.push('Wähle beim Auslöser die Automation, nach der dieser Ablauf startet.');
  }
  if (trigger.kind === 'mail' && trigger.filter && emptyRule(trigger.filter)) hints.push('Fülle beim Auslöser jede Filter-Bedingung aus.');
  const list = Array.isArray(flow?.steps) ? flow.steps : [];
  if (!list.length) hints.push('Füge einen Schritt hinzu.');
  else if (!list.some(step => step.kind === 'output')) hints.push('Füge einen Schritt „Ausgeben“ hinzu, damit der Ablauf etwas zeigt.');
  if (list.length > MAX_STEPS) hints.push(`Ein Ablauf hat höchstens ${MAX_STEPS} Schritte.`);
  list.forEach((step, index) => {
    const where = `Schritt ${index + 1} (${KIND_LABELS[step.kind] || 'Schritt'})`;
    if (step.kind === 'source' && step.place === 'feed' && !String(step.url || '').trim()) hints.push(`${where}: Trage die Feed-Adresse ein.`);
    if ((step.kind === 'filter' || step.kind === 'transform') && !step.input) hints.push(`${where}: Wähle, woher die Einträge kommen.`);
    if (step.kind === 'filter' && emptyRule(step.match)) hints.push(`${where}: Fülle jede Bedingung aus.`);
    if (step.kind === 'transform' && step.action === 'format' && !String(step.template || '').trim()) hints.push(`${where}: Schreibe die Vorlage.`);
    if (step.kind === 'transform' && step.action === 'extract' && !(step.fields || []).length) hints.push(`${where}: Nenne mindestens ein Feld.`);
    if (step.kind === 'branch' && !(step.then || []).length && !(step.else || []).length) hints.push(`${where}: Wähle Schritte für „Dann“ oder „Sonst“.`);
    if (step.kind === 'output' && !String(step.text || '').trim()) hints.push(`${where}: Schreibe, was ausgegeben wird.`);
  });
  return hints;
}

function parseRule(node, compare) {
  if (!isObject(node) || Object.keys(node).length !== 1) return null;
  const [[key, value]] = Object.entries(node);
  const known = RULES.find(([name]) => name === key);
  if (known) return (known[2] === 'bool' ? typeof value === 'boolean' : typeof value === 'string') ? {type: key, value} : null;
  if (compare && key === 'compare' && isObject(value) && value.op === 'contains' && typeof value.right === 'string') {
    const match = ITEM_REF.exec(String(value.left || ''));
    if (match) return {type: 'field_contains', field: match[1], value: value.right};
  }
  return null;
}

// The AND/OR builder reads a condition as {mode: 'all' | 'any', rules: [...]}; null if it was built otherwise
// (nested groups, „nicht“, other comparisons) and is then kept unchanged.
export function parseCondition(rule, {compare = false} = {}) {
  if (rule === undefined || rule === null) return {mode: 'all', rules: []};
  const one = parseRule(rule, compare);
  if (one) return {mode: 'all', rules: [one]};
  if (!isObject(rule) || Object.keys(rule).length !== 1) return null;
  const [[key, parts]] = Object.entries(rule);
  if ((key !== 'all' && key !== 'any') || !Array.isArray(parts)) return null;
  const rules = parts.map(part => parseRule(part, compare));
  return rules.every(Boolean) ? {mode: key, rules} : null;
}

export function buildCondition(model) {
  const rules = (model?.rules || []).map(rule => (rule.type === 'field_contains'
    ? {compare: {left: `{{item.${rule.field || ''}}}`, op: 'contains', right: rule.value ?? ''}}
    : {[rule.type]: rule.value}));
  return {[model?.mode === 'any' ? 'any' : 'all']: rules};
}

const newRule = type => {
  if (type === 'field_contains') return {type, field: 'title', value: ''};
  return {type, value: RULES.find(([name]) => name === type)?.[2] === 'bool' ? true : ''};
};

export function newStepId(kind, list) {
  const base = STEP_IDS[kind] || 'schritt';
  const used = new Set((list || []).map(step => step.id));
  if (!used.has(base)) return base;
  let number = 2;
  while (used.has(`${base}_${number}`)) number += 1;
  return `${base}_${number}`;
}

const itemStep = step => ['source', 'filter', 'transform'].includes(step?.kind);

function outputFields(step) {
  if (step.kind === 'branch') return ['decision'];
  if (step.kind === 'transform') return step.action === 'summarize' ? ['text'] : step.action === 'format' ? ['count', 'text'] : ['count'];
  return step.kind === 'output' ? [] : ['count'];
}

export function newStep(kind, list) {
  const id = newStepId(kind, list);
  const before = [...(list || [])].reverse();
  const input = before.find(itemStep)?.id || '';
  if (kind === 'source') return {id, kind, place: 'mail', limit: 20};
  if (kind === 'filter') return {id, kind, input, match: {all: [newRule('subject_contains')]}};
  if (kind === 'transform') return {id, kind, input, action: 'summarize'};
  if (kind === 'branch') {
    const last = before.find(step => outputFields(step).length);
    const field = last ? outputFields(last)[0] : 'count';
    const left = `{{steps.${last?.id || ''}.output.${field}}}`;
    return {id, kind, if: {compare: field === 'decision' ? {left, op: 'eq', right: true} : {left, op: 'gt', right: 0}}, then: [], else: []};
  }
  return {id, kind, target: 'chat', text: ''};
}

// The simple form of a „Wenn“: one comparison of an earlier step's value; null if it was built otherwise.
export function parseBranch(rule) {
  const value = isObject(rule) && Object.keys(rule).length === 1 ? rule.compare : null;
  if (!isObject(value)) return null;
  const match = STEP_REF.exec(String(value.left || ''));
  if (!match || !OPS.some(([op]) => op === value.op)) return null;
  return {step: match[1], field: match[2], op: value.op, right: value.right ?? ''};
}

export function buildBranch(model) {
  const compare = {left: `{{steps.${model.step}.output.${model.field}}}`, op: model.op};
  if (model.op !== 'empty' && model.op !== 'not_empty') compare.right = typedValue(model.right);
  return {compare};
}

function typedValue(raw) {
  if (typeof raw !== 'string') return raw;
  const text = raw.trim();
  if (/^-?\d+(?:[.,]\d+)?$/.test(text)) return Number(text.replace(',', '.'));
  if (text === 'ja') return true;
  if (text === 'nein') return false;
  return raw;
}

const shownValue = value => (value === true ? 'ja' : value === false ? 'nein' : value === null || value === undefined ? '' : String(value));

export function exportFileName(name) {
  const slug = String(name || '').toLowerCase()
    .replace(/ä/g, 'ae').replace(/ö/g, 'oe').replace(/ü/g, 'ue').replace(/ß/g, 'ss')
    .replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40).replace(/-+$/, '');
  return `ablauf-${slug || 'ohne-namen'}.json`;
}

function sampleFor(step) {
  if (step.kind === 'transform') return {text: 'Kurze Zusammenfassung zum Testen.'};
  return clone(SAMPLES[step.place] || SAMPLES.documents);
}

export function traceWord(entry) {
  if (entry?.status === 'skipped') return {word: 'Übersprungen', tone: 'skipped'};
  if (entry?.kind === 'branch' && typeof entry.decision === 'boolean') {
    return {word: entry.decision ? 'Entschieden: Dann' : 'Entschieden: Sonst', tone: 'decision'};
  }
  return {word: 'Erledigt', tone: 'done'};
}

const STEP_STATES = {
  succeeded: {word: 'Erledigt', tone: 'done'},
  skipped: {word: 'Übersprungen', tone: 'skipped'},
  needs_user: {word: 'Braucht dich', tone: 'decision'},
  outcome_unclear: {word: 'Unklar', tone: 'decision'},
  failed: {word: 'Fehlgeschlagen', tone: 'failed'},
};

export const stepStateWord = state => STEP_STATES[state] || STEP_STATES.failed;

// How a whole run of the active version ended, in one word.
export function runWord(result) {
  if (result?.state === 'succeeded') {
    return result.outcome === 'nothing' ? {word: 'Nichts Neues', tone: 'draft'} : {word: 'Erledigt', tone: 'done'};
  }
  if (result?.state === 'partial') return {word: 'Teilweise', tone: 'decision'};
  if (result?.state === 'needs_user' || result?.state === 'outcome_unclear') return {word: 'Braucht dich', tone: 'decision'};
  return {word: 'Fehlgeschlagen', tone: 'failed'};
}

function errorText(data, status) {
  const detail = data?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail)) return 'Bitte prüfe die Angaben.';
  if (status === 404) return 'Diesen Ablauf gibt es nicht mehr.';
  return 'Das hat nicht geklappt. Bitte versuche es noch einmal.';
}

// ---------------------------------------------------------------- DOM

function el(tag, options = {}, ...children) {
  const node = document.createElement(tag);
  const {className, text, attrs, data, on, ...props} = options;
  if (className) node.className = className;
  for (const [key, value] of Object.entries(props)) node[key] = value;
  if (text !== undefined && text !== null) node.textContent = String(text);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value !== undefined && value !== null && value !== false) node.setAttribute(key, value === true ? '' : String(value));
  }
  for (const [key, value] of Object.entries(data || {})) node.dataset[key] = String(value);
  for (const [name, handler] of Object.entries(on || {})) node.addEventListener(name, handler);
  for (const child of children.flat()) if (child !== null && child !== undefined && child !== false) node.append(child);
  return node;
}

function downloadFile(name, text) {
  const url = URL.createObjectURL(new Blob([text], {type: 'application/json'}));
  const link = el('a', {href: url, download: name, hidden: true});
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

let stylesAdded = false;
function addStyles() {
  if (stylesAdded || !document.head) return;
  stylesAdded = true;
  document.head.append(el('link', {id: 'myai-flow-styles', rel: 'stylesheet', href: FLOW_CSS}));
}

export function mountFlowEditor(container, {fetchImpl = (...args) => fetch(...args), onBack = null, onToast = null,
  saveFile = downloadFile, checkDelay = 600} = {}) {
  addStyles();
  const state = {
    view: 'list', flows: [], loaded: false, loadError: '', record: null, flow: null, dirty: false, busy: false,
    panel: null, panelData: {}, error: '', leaveBlocked: false, check: '', undo: null, adding: false, menu: null,
    confirm: null, limitsOpen: false, sample: {}, importText: '', stash: {}, runs: new Map(),
  };
  const live = el('p', {className: 'flow-live', attrs: {role: 'status', 'aria-live': 'polite'}});
  const view = el('div', {className: 'flow-view'});
  const root = el('div', {className: 'flow-editor'}, view, live);
  container.replaceChildren(root);
  let keys = new Map();
  let painters = [];
  let toastTimer = null;
  let checkTimer = null;
  let checkRun = 0;
  let destroyed = false;

  // ---------------------------------------------- Server

  async function api(path, {method = 'GET', body} = {}) {
    const init = {method, credentials: 'same-origin', headers: {Accept: 'application/json'}};
    if (body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetchImpl(FLOW_API + path, init);
    } catch {
      throw new Error('Keine Verbindung. Bitte versuche es gleich noch einmal.');
    }
    const data = await response.json().catch(() => null);
    if (!response.ok) throw new Error(errorText(data, response.status));
    return data || {};
  }
  const flowPath = (id, rest = '') => `/${encodeURIComponent(id)}${rest}`;

  // ---------------------------------------------- Feedback and drawing

  function say(text) {
    if (onToast) {
      onToast(text);
      return;
    }
    live.textContent = text;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { live.textContent = ''; }, 4000);
  }

  function reg(key, node) {
    node.dataset.key = key;
    keys.set(key, node);
    return node;
  }

  function focusKey(key) {
    // A saved active flow has no „Speichern“ to show; „Jetzt ausführen“ stands in its place.
    const node = keys.get(key === 'fe-main' && keys.get(key)?.hidden ? 'fe-run' : key);
    if (node) node.focus();
  }

  function render(focus) {
    if (destroyed) return;
    const before = focus || document.activeElement?.dataset?.key;
    keys = new Map();
    painters = [];
    view.replaceChildren(state.view === 'list' ? listView() : editorView());
    if (before) focusKey(before);
  }

  const paint = () => painters.forEach(painter => painter());

  function button(key, text, onClick, {className = 'flow-button', label, disabled} = {}) {
    return reg(key, el('button', {type: 'button', className, text, disabled: Boolean(disabled),
      attrs: {'aria-label': label}, on: {click: event => {
        event?.stopPropagation?.();
        if (state.menu && !ownMenuKey(key)) state.menu = null;
        onClick(event);
      }}}));
  }

  // The „⋯“ button of the open menu and its entries (`<menu>-<number>`) keep it; any other button closes it.
  function ownMenuKey(key) {
    return key === state.menu || (key.startsWith(`${state.menu}-`) && /^\d+$/.test(key.slice(state.menu.length + 1)));
  }

  function menu(key, items) {
    const open = state.menu === key;
    const opener = button(key, '⋯', () => {
      state.menu = open ? null : key;
      render(open ? key : `${key}-0`);
    }, {className: 'flow-button flow-more', label: 'Weitere Möglichkeiten'});
    opener.setAttribute('aria-haspopup', 'menu');
    opener.setAttribute('aria-expanded', open ? 'true' : 'false');
    const wrap = el('div', {className: 'flow-menu-wrap'}, opener);
    if (!open) return wrap;
    const list = el('div', {className: 'flow-menu', attrs: {role: 'menu'}, on: {keydown: event => {
      const index = Number(String(document.activeElement?.dataset?.key || '').split('-').pop());
      if (event.key === 'Escape') {
        event.preventDefault?.();
        closeMenu();
      } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault?.();
        const step = event.key === 'ArrowDown' ? 1 : items.length - 1;
        focusKey(`${key}-${((Number.isInteger(index) ? index : -1) + step) % items.length}`);
      } else if (event.key === 'Tab') closeMenu(false);
    }}});
    items.forEach((item, index) => {
      const entry = button(`${key}-${index}`, item.label, () => {
        state.menu = null;
        render(key);
        item.action();
      }, {className: item.danger ? 'flow-menu-item flow-danger-text' : 'flow-menu-item'});
      entry.setAttribute('role', 'menuitem');
      list.append(entry);
    });
    wrap.append(list);
    return wrap;
  }

  function closeMenu(refocus = true) {
    if (!state.menu) return;
    const key = state.menu;
    state.menu = null;
    render(refocus ? key : undefined);
  }

  function onDocumentClick() {
    if (state.menu) closeMenu(false);
  }
  document.addEventListener?.('click', onDocumentClick);

  function pill(status) {
    return el('span', {className: `flow-pill flow-pill-${status.tone}`, text: status.word});
  }

  // ---------------------------------------------- List

  async function load() {
    state.view = 'list';
    state.panel = null;
    state.menu = null;
    try {
      const data = await api('');
      state.flows = Array.isArray(data.flows) ? data.flows : [];
      state.loadError = '';
    } catch (error) {
      state.loadError = error.message;
    }
    state.loaded = true;
    render('fe-title');
  }

  function listView() {
    const head = el('div', {className: 'flow-head'},
      onBack ? button('fe-list-back', '← Zurück', () => onBack(), {className: 'flow-button flow-quiet'}) : null,
      reg('fe-title', el('h2', {className: 'flow-title', text: 'Abläufe', attrs: {tabindex: '-1'}})),
      el('span', {className: 'flow-spacer'}),
      state.flows.length ? button('fe-new', '+ Neuer Ablauf', () => openNew(), {className: 'flow-button flow-primary'}) : null,
      menu('fe-list-menu', [{label: 'Ablauf importieren', action: () => openPanel('import')}]));
    const body = el('div', {className: 'flow-body'});
    if (state.panel === 'import') body.append(importPanel());
    if (state.loadError) {
      body.append(el('div', {className: 'flow-error', attrs: {role: 'alert'}}, el('span', {text: state.loadError}),
        button('fe-retry', 'Noch einmal versuchen', () => load())));
    } else if (!state.loaded) {
      body.append(el('p', {className: 'flow-muted', text: 'Lädt …'}));
    } else if (!state.flows.length) {
      body.append(el('div', {className: 'flow-empty'},
        el('p', {text: 'Noch keine Abläufe – ein Ablauf erledigt Schritt für Schritt etwas für dich.'}),
        button('fe-new', '+ Neuer Ablauf', () => openNew(), {className: 'flow-button flow-primary'})));
    } else {
      body.append(el('ul', {className: 'flow-cards'}, ...state.flows.map(flowCard)));
    }
    return el('section', {className: 'flow-list', attrs: {'aria-label': 'Abläufe'}}, head, body);
  }

  function flowCard(entry) {
    const id = String(entry.id);
    const name = String(entry.name || '').trim() || 'Ohne Namen';
    const card = el('li', {className: 'flow-card'});
    const open = button(`fe-open-${id}`, '', () => openFlow(id), {className: 'flow-card-open'});
    open.append(el('span', {className: 'flow-card-name', text: name}), el('span', {className: 'flow-card-line', text: flowSummary(entry)}),
      pill(statusOf(entry)));
    card.append(el('div', {className: 'flow-card-row'}, open,
      menu(`fe-card-${id}`, [
        {label: 'Als Datei speichern', action: () => exportFlow(id, name)},
        {label: 'Löschen', danger: true, action: () => { state.confirm = id; render(`fe-card-del-${id}`); }},
      ])));
    if (state.confirm === id) {
      card.append(el('div', {className: 'flow-confirm', attrs: {role: 'group', 'aria-label': 'Löschen bestätigen'}},
        el('span', {text: `„${name}“ auf allen Geräten löschen?`}),
        button(`fe-card-del-${id}`, 'Löschen', () => removeFlow(id), {className: 'flow-button flow-danger'}),
        button(`fe-card-keep-${id}`, 'Abbrechen', () => { state.confirm = null; render(`fe-open-${id}`); })));
    }
    return card;
  }

  // ---------------------------------------------- Opening

  function openWith(record, flow) {
    if (record && !state.runs.get(record.id)?.running) state.runs.delete(record.id);
    Object.assign(state, {view: 'editor', record, flow, dirty: false, panel: null, panelData: {}, error: '', leaveBlocked: false,
      check: '', undo: null, adding: false, menu: null, confirm: null, sample: {}, stash: {}});
    render('fe-name');
  }

  function openNew() {
    openWith(null, emptyFlow());
  }

  async function openFlow(id) {
    try {
      const record = await api(flowPath(id));
      openWith(record, clone(record.draft || record.active) || emptyFlow());
    } catch (error) {
      say(error.message);
    }
  }

  // ---------------------------------------------- Editor

  function touch() {
    state.dirty = true;
    state.error = '';
    state.leaveBlocked = false;
    paint();
    scheduleCheck();
  }

  function change(focus) {
    state.undo = null;
    touch();
    render(focus);
  }

  function hintText() {
    const hints = validateClientHint(state.flow);
    const first = hints[0] || state.check;
    return first ? `Noch nicht fertig: ${first}` : '';
  }

  function scheduleCheck() {
    clearTimeout(checkTimer);
    const run = ++checkRun;
    if (validateClientHint(state.flow).length) {
      state.check = '';
      return;
    }
    checkTimer = setTimeout(async () => {
      let result;
      try {
        result = await api('/preview', {method: 'POST', body: {flow: flowPayload(state.flow)}});
      } catch {
        return;
      }
      if (run !== checkRun || destroyed) return;
      const errors = Array.isArray(result.errors) ? result.errors : [];
      state.check = result.valid === false ? String(errors[0] || 'Bitte prüfe die Angaben.') : '';
      paint();
    }, checkDelay);
  }

  function mainAction() {
    if (state.dirty || !state.record) return {label: 'Speichern', run: () => save()};
    if (state.record.draft) return {label: 'Aktivieren', run: () => openActivate()};
    return {label: 'Gespeichert', run: null};
  }

  function editorView() {
    const flow = state.flow;
    const name = reg('fe-name', el('input', {type: 'text', className: 'flow-name', value: flow.name || '', placeholder: 'Ohne Namen',
      maxLength: 120, attrs: {'aria-label': 'Name des Ablaufs'}}));
    name.addEventListener('input', () => { flow.name = name.value; touch(); });
    const status = el('span', {className: 'flow-pill'});
    const main = reg('fe-main', el('button', {type: 'button', className: 'flow-button flow-primary'}));
    main.addEventListener('click', event => { event?.stopPropagation?.(); mainAction().run?.(); });
    const check = el('p', {className: 'flow-check'});
    const record = state.record;
    const run = record?.active ? reg('fe-run', el('button', {type: 'button', on: {click: event => {
      event?.stopPropagation?.();
      state.menu = null;
      startRun(false);
    }}})) : null;
    const runCard = el('div');
    painters.push(() => {
      const word = statusOf(state.record, state.dirty);
      status.className = `flow-pill flow-pill-${word.tone}`;
      status.textContent = word.word;
      const action = mainAction();
      main.textContent = action.label;
      main.disabled = !action.run || state.busy;
      main.hidden = !action.run && Boolean(run);
      if (run) {
        const running = Boolean(state.runs.get(record.id)?.running);
        run.textContent = running ? 'Läuft …' : 'Jetzt ausführen';
        run.disabled = running;
        run.className = action.run ? 'flow-button' : 'flow-button flow-primary';
      }
      const card = runPanel();
      runCard.replaceChildren(...(card ? [card] : []));
      runCard.hidden = !card;
      const text = hintText();
      check.textContent = text;
      check.hidden = !text;
    });
    const items = [];
    if (record?.active && (record.draft || state.dirty)) items.push({label: 'Änderungen ansehen', action: () => openActivate()});
    items.push({label: 'Testlauf', action: () => openTest()});
    if (record?.active) items.push({label: 'Einmal prüfen (nichts speichern)', action: () => startRun(true)});
    if (record) items.push({label: 'Als Datei speichern', action: () => exportFlow(record.id, flow.name)});
    if (record?.active && record.draft) items.push({label: 'Entwurf verwerfen', action: () => openPanel('discard')});
    if (record) items.push({label: 'Löschen', danger: true, action: () => openPanel('delete')});
    const head = el('div', {className: 'flow-head flow-editor-head'},
      el('div', {className: 'flow-head-row'},
        button('fe-back', '← Zurück', () => back(), {className: 'flow-button flow-quiet', label: 'Zurück zur Liste'}), name),
      el('div', {className: 'flow-head-row'}, status, el('span', {className: 'flow-spacer'}), main, run,
        menu('fe-menu', items)));
    const body = el('div', {className: 'flow-body'}, check, runCard);
    if (state.error) {
      body.append(el('div', {className: 'flow-error', attrs: {role: 'alert'}}, el('span', {text: state.error}),
        state.leaveBlocked ? button('fe-leave', 'Ohne Speichern zurück', () => load()) : null));
    }
    const panel = {activate: activatePanel, test: testPanel, delete: confirmPanel, discard: confirmPanel}[state.panel];
    if (panel) body.append(panel());
    body.append(triggerSection(), stepsSection(), limitsSection());
    paint();
    return el('section', {className: 'flow-edit', attrs: {'aria-label': 'Ablauf bearbeiten'}}, head, body);
  }

  // ---------------------------------------------- Fields

  function field(label, control, className = 'flow-field') {
    return el('label', {className}, el('span', {className: 'flow-label', text: label}), control);
  }

  function textInput(key, value, onValue, {type = 'text', placeholder = '', label, multiline = false, attrs = {}} = {}) {
    const node = reg(key, el(multiline ? 'textarea' : 'input', multiline
      ? {className: 'flow-input', value: value ?? '', placeholder, rows: 3}
      : {type, className: 'flow-input', value: value ?? '', placeholder}));
    for (const [name, attr] of Object.entries({...attrs, 'aria-label': label})) if (attr !== undefined) node.setAttribute(name, String(attr));
    node.addEventListener('input', () => { onValue(node.value); touch(); });
    return node;
  }

  function selectInput(key, options, value, onValue, {label, empty} = {}) {
    const node = reg(key, el('select', {className: 'flow-input'}));
    if (label) node.setAttribute('aria-label', label);
    const all = empty !== undefined ? [['', empty], ...options] : options;
    if (value && !all.some(([option]) => option === value)) all.push([value, value]);
    for (const [option, text] of all) node.append(el('option', {value: option, text, selected: option === (value ?? '')}));
    node.value = value ?? '';
    node.addEventListener('change', () => { onValue(node.value); change(key); });
    return node;
  }

  function numberInput(key, value, onValue, {min, max, label}) {
    const node = textInput(key, value === undefined ? '' : String(value), raw => {
      const text = String(raw).trim();
      onValue(text === '' ? undefined : Number(text));
    }, {type: 'number', label, attrs: {min, max, step: 1, inputmode: 'numeric'}});
    return node;
  }

  function choiceChip(key, group, text, checked, onPick) {
    const input = reg(key, el('input', {type: 'radio', name: group, checked, className: 'flow-radio'}));
    input.addEventListener('change', () => { if (input.checked) onPick(); });
    return el('label', {className: checked ? 'flow-chip flow-chip-on' : 'flow-chip'}, input, el('span', {text}));
  }

  function checkbox(key, text, checked, onValue) {
    const input = reg(key, el('input', {type: 'checkbox', checked, className: 'flow-check-box'}));
    input.addEventListener('change', () => { onValue(input.checked); change(key); });
    return el('label', {className: 'flow-toggle'}, input, el('span', {text}));
  }

  function insertSelect(key, target, choices, onValue) {
    if (!choices.length) return null;
    const node = reg(key, el('select', {className: 'flow-input flow-insert', attrs: {'aria-label': 'Wert einfügen'}}));
    node.append(el('option', {value: '', text: '+ Wert einfügen', selected: true}));
    for (const [value, text] of choices) node.append(el('option', {value, text}));
    node.value = '';
    node.addEventListener('change', () => {
      const token = node.value;
      if (!token) return;
      const text = target.value || '';
      const at = Number.isInteger(target.selectionStart) ? target.selectionStart : text.length;
      target.value = text.slice(0, at) + token + text.slice(at);
      node.value = '';
      onValue(target.value);
      touch();
      target.focus();
    });
    return node;
  }

  function referenceChoices(self) {
    const choices = [];
    state.flow.steps.forEach((step, index) => {
      if (step.id === self.id) return;
      for (const name of outputFields(step)) {
        choices.push([`{{steps.${step.id}.output.${name}}}`, `${index + 1}. ${stepLabel(step)}: ${OUTPUT_FIELDS[name]}`]);
      }
    });
    return choices;
  }

  // ---------------------------------------------- Trigger

  function triggerSection() {
    const flow = state.flow;
    const trigger = flow.trigger || (flow.trigger = {kind: 'manual'});
    const pick = kind => {
      state.stash[trigger.kind] = trigger;
      const defaults = {schedule: {repeat: 'daily', time: '08:00'}, feed: {url: '', every_minutes: 60}, automation_finished: {automation: ''}};
      flow.trigger = state.stash[kind] || {kind, ...(defaults[kind] || {})};
      change(`fe-trigger-${kind}`);
    };
    const chips = el('div', {className: 'flow-chips', attrs: {role: 'radiogroup', 'aria-label': 'Auslöser'}},
      ...TRIGGER_KINDS.map(([kind, label]) => choiceChip(`fe-trigger-${kind}`, 'fe-trigger', label, trigger.kind === kind, () => pick(kind))));
    const fields = el('div', {className: 'flow-fields'});
    if (trigger.kind === 'schedule') {
      fields.append(field('Wie oft', selectInput('fe-repeat', REPEATS, trigger.repeat, value => {
        trigger.repeat = value;
        if (value === 'hourly') delete trigger.time;
        else if (!trigger.time) trigger.time = '08:00';
        delete trigger.weekday;
        delete trigger.day;
        if (value === 'weekly') trigger.weekday = 0;
        if (value === 'monthly') trigger.day = 1;
      })));
      if (trigger.repeat === 'weekly') {
        fields.append(field('Wochentag', selectInput('fe-weekday', WEEKDAYS, String(trigger.weekday ?? 0),
          value => { trigger.weekday = Number(value); })));
      }
      if (trigger.repeat === 'monthly') {
        fields.append(field('Tag im Monat', selectInput('fe-day', MONTH_DAYS, String(trigger.day ?? 1),
          value => { trigger.day = Number(value); })));
      }
      if (trigger.repeat !== 'hourly') {
        fields.append(field('Uhrzeit', textInput('fe-time', trigger.time || '', value => {
          if (value) trigger.time = value;
          else delete trigger.time;
        }, {type: 'time'})));
      }
    } else if (trigger.kind === 'mail') {
      fields.append(field('Ordner', textInput('fe-mail-folder', trigger.folder || '', value => {
        if (value.trim()) trigger.folder = value;
        else delete trigger.folder;
      }, {placeholder: 'Alle Ordner'})));
      fields.append(checkbox('fe-mail-only', 'Nur bestimmte Mails', Boolean(trigger.filter), on => {
        if (on) trigger.filter = buildCondition({mode: 'all', rules: [newRule('sender_domain')]});
        else delete trigger.filter;
      }));
      if (trigger.filter) {
        fields.append(ruleEditor('fe-mail', trigger.filter, rule => { trigger.filter = rule; }, false));
      }
    } else if (trigger.kind === 'feed') {
      fields.append(field('Feed-Adresse', textInput('fe-feed-url', trigger.url || '', value => { trigger.url = value; },
        {type: 'url', placeholder: 'https://…'})));
      fields.append(field('Alle … Minuten nachsehen', numberInput('fe-feed-every', trigger.every_minutes, value => {
        if (value === undefined) delete trigger.every_minutes;
        else trigger.every_minutes = value;
      }, {min: 15, max: 1440})));
    } else if (trigger.kind === 'automation_finished') {
      const others = state.flows.filter(entry => String(entry.id) !== String(state.record?.id || ''))
        .map(entry => [String(entry.id), String(entry.name || '').trim() || 'Ohne Namen']);
      fields.append(field('Nach welcher Automation?', others.length
        ? selectInput('fe-after', others, trigger.automation || '', value => { trigger.automation = value; }, {empty: 'Bitte wählen'})
        : textInput('fe-after', trigger.automation || '', value => { trigger.automation = value; }, {placeholder: 'Name der Automation'})));
    }
    return el('fieldset', {className: 'flow-section'}, el('legend', {className: 'flow-section-title', text: 'Auslöser'}), chips,
      fields.children.length ? fields : null);
  }

  // ---------------------------------------------- Mail filter (AND / OR)

  function ruleEditor(keyBase, rule, onRule, compare) {
    const model = parseCondition(rule, {compare});
    const box = el('div', {className: 'flow-rules'});
    if (!model) {
      box.append(el('p', {className: 'flow-muted', text: 'Diese Bedingung wurde anders gebaut und bleibt, wie sie ist.'}),
        button(`${keyBase}-reset`, 'Neu festlegen', () => {
          onRule(buildCondition({mode: 'all', rules: [newRule('subject_contains')]}));
          change(`${keyBase}-r0-type`);
        }));
      return box;
    }
    const commit = structural => {
      onRule(buildCondition(model));
      if (structural) change(structural);
      else touch();
    };
    if (model.rules.length > 1) {
      box.append(el('div', {className: 'flow-chips', attrs: {role: 'radiogroup', 'aria-label': 'Wie die Bedingungen gelten'}},
        ...[['all', 'Alle Bedingungen müssen passen'], ['any', 'Mindestens eine muss passen']].map(([mode, text]) =>
          choiceChip(`${keyBase}-mode-${mode}`, `${keyBase}-mode`, text, model.mode === mode, () => {
            model.mode = mode;
            commit(`${keyBase}-mode-${mode}`);
          }))));
    }
    const types = [...RULES, ...(compare ? [FIELD_RULE] : [])];
    const list = el('ul', {className: 'flow-rule-list'});
    model.rules.forEach((one, index) => {
      const base = `${keyBase}-r${index}`;
      const [, , kind, placeholder] = types.find(([name]) => name === one.type) || FIELD_RULE;
      const type = reg(`${base}-type`, el('select', {className: 'flow-input', attrs: {'aria-label': `Bedingung ${index + 1}`}}));
      for (const [name, text] of types) type.append(el('option', {value: name, text, selected: name === one.type}));
      type.value = one.type;
      type.addEventListener('change', () => {
        const fresh = newRule(type.value);
        if (typeof one.value === 'string' && typeof fresh.value === 'string') fresh.value = one.value;
        model.rules[index] = fresh;
        commit(`${base}-type`);
      });
      const row = el('li', {className: 'flow-rule'}, type);
      if (kind === 'bool') {
        const yes = reg(`${base}-value`, el('select', {className: 'flow-input', attrs: {'aria-label': 'ja oder nein'}},
          el('option', {value: 'true', text: 'ja', selected: one.value === true}),
          el('option', {value: 'false', text: 'nein', selected: one.value === false})));
        yes.value = one.value ? 'true' : 'false';
        yes.addEventListener('change', () => { one.value = yes.value === 'true'; commit(); });
        row.append(yes);
      } else {
        if (kind === 'field') {
          row.append(textInput(`${base}-field`, one.field, value => { one.field = value.trim(); commit(); },
            {label: 'Feld', placeholder: 'title'}));
        }
        row.append(textInput(`${base}-value`, one.value, value => { one.value = value; commit(); }, {label: 'Wert', placeholder}));
      }
      row.append(button(`${base}-remove`, '✕', () => {
        model.rules.splice(index, 1);
        commit(model.rules.length ? `${keyBase}-r${Math.max(0, index - 1)}-type` : `${keyBase}-add`);
      }, {className: 'flow-button flow-icon', label: `Bedingung ${index + 1} entfernen`}));
      list.append(row);
    });
    box.append(list, button(`${keyBase}-add`, '+ Bedingung', () => {
      model.rules.push(newRule(compare ? 'field_contains' : 'subject_contains'));
      commit(`${keyBase}-r${model.rules.length - 1}-type`);
    }, {className: 'flow-button flow-quiet'}));
    return box;
  }

  // ---------------------------------------------- Steps

  function stepsSection() {
    const list = state.flow.steps;
    const section = el('section', {className: 'flow-section', attrs: {'aria-label': 'Schritte'}},
      el('h3', {className: 'flow-section-title', text: 'Schritte'}));
    if (state.undo) {
      section.append(el('div', {className: 'flow-undo', attrs: {role: 'status'}}, el('span', {text: state.undo.text}),
        button('fe-undo', 'Rückgängig', () => {
          state.flow.steps = state.undo.steps;
          const focus = `fe-step-${state.undo.id}-up`;
          state.undo = null;
          touch();
          render(focus);
        }, {className: 'flow-button flow-quiet'})));
    }
    if (!list.length) section.append(el('p', {className: 'flow-muted', text: 'Noch keine Schritte.'}));
    else section.append(el('ol', {className: 'flow-steps'}, ...list.map(stepCard)));
    if (list.length < MAX_STEPS) {
      section.append(button('fe-add', '+ Schritt hinzufügen', () => {
        state.adding = !state.adding;
        render(state.adding ? 'fe-add-source' : 'fe-add');
      }, {className: 'flow-button flow-quiet flow-add'}));
      if (state.adding) {
        section.append(el('div', {className: 'flow-kinds', attrs: {role: 'group', 'aria-label': 'Art des Schritts'}},
          ...STEP_KINDS.map(([kind, text, hint]) => {
            const choice = button(`fe-add-${kind}`, '', () => addStep(kind), {className: 'flow-kind'});
            choice.append(el('span', {className: 'flow-kind-name', text}), el('span', {className: 'flow-kind-hint', text: hint}));
            return choice;
          })));
      }
    }
    return section;
  }

  function addStep(kind) {
    const step = newStep(kind, state.flow.steps);
    state.flow.steps.push(step);
    state.adding = false;
    change(kind === 'branch' ? `fe-step-${step.id}-if-step` : `fe-step-${step.id}-name`);
  }

  function moveStep(index, by) {
    const list = state.flow.steps;
    const to = index + by;
    if (to < 0 || to >= list.length) return;
    [list[index], list[to]] = [list[to], list[index]];
    const key = `fe-step-${list[to].id}-${by < 0 ? 'up' : 'down'}`;
    change(keys.has(key) && (by < 0 ? to > 0 : to < list.length - 1) ? key : `fe-step-${list[to].id}-name`);
  }

  function removeStep(index) {
    const before = clone(state.flow.steps);
    const [gone] = state.flow.steps.splice(index, 1);
    for (const step of state.flow.steps) {
      if (step.input === gone.id) step.input = '';
      if (step.kind === 'branch') {
        step.then = (step.then || []).filter(id => id !== gone.id);
        step.else = (step.else || []).filter(id => id !== gone.id);
      }
    }
    touch();
    state.undo = {steps: before, id: gone.id, text: `Schritt „${stepLabel(gone)}“ entfernt.`};
    render('fe-undo');
  }

  function stepCard(step, index) {
    const list = state.flow.steps;
    const base = `fe-step-${step.id}`;
    const head = el('div', {className: 'flow-step-head'},
      el('span', {className: 'flow-step-no', text: String(index + 1), attrs: {'aria-hidden': 'true'}}),
      el('span', {className: 'flow-step-kind', text: KIND_LABELS[step.kind] || 'Schritt'}),
      el('span', {className: 'flow-spacer'}),
      button(`${base}-up`, '↑', () => moveStep(index, -1), {className: 'flow-button flow-icon', label: 'Nach oben', disabled: index === 0}),
      button(`${base}-down`, '↓', () => moveStep(index, 1),
        {className: 'flow-button flow-icon', label: 'Nach unten', disabled: index === list.length - 1}),
      button(`${base}-remove`, '✕', () => removeStep(index), {className: 'flow-button flow-icon', label: 'Schritt entfernen'}));
    const body = el('div', {className: 'flow-fields'},
      field('Name', textInput(`${base}-name`, step.name || '', value => {
        if (value.trim()) step.name = value;
        else delete step.name;
      }, {placeholder: stepLabel({...step, name: ''})})));
    const builders = {source: sourceFields, filter: filterFields, transform: transformFields, branch: branchFields, output: outputFieldsOf};
    builders[step.kind]?.(step, base, body);
    return el('li', {className: 'flow-step', attrs: {'aria-label': `Schritt ${index + 1}: ${stepLabel(step)}`}}, head, body);
  }

  function inputChoices(step) {
    return state.flow.steps.map((other, index) => [other, index]).filter(([other]) => other.id !== step.id && itemStep(other))
      .map(([other, index]) => [other.id, `${index + 1}. ${stepLabel(other)}`]);
  }

  function sourceFields(step, base, body) {
    body.append(field('Woher', selectInput(`${base}-place`, PLACES, step.place, value => {
      step.place = value;
      if (value !== 'mail') delete step.folder;
      if (value === 'feed') step.url = step.url || '';
      else delete step.url;
    })));
    if (step.place === 'mail') {
      body.append(field('Ordner', textInput(`${base}-folder`, step.folder || '', value => {
        if (value.trim()) step.folder = value;
        else delete step.folder;
      }, {placeholder: 'Alle Ordner'})));
    }
    if (step.place === 'feed') {
      body.append(field('Feed-Adresse', textInput(`${base}-url`, step.url || '', value => { step.url = value; },
        {type: 'url', placeholder: 'https://…'})));
    }
    body.append(field('Suche', textInput(`${base}-query`, step.query || '', value => {
      if (value) step.query = value;
      else delete step.query;
    }, {placeholder: 'Leer lassen für alles'})));
    body.append(field('Höchstens Einträge', numberInput(`${base}-limit`, step.limit, value => {
      if (value === undefined) delete step.limit;
      else step.limit = value;
    }, {min: 1, max: 100})));
  }

  function filterFields(step, base, body) {
    body.append(field('Einträge aus', selectInput(`${base}-input`, inputChoices(step), step.input || '', value => { step.input = value; },
      {empty: 'Bitte wählen'})));
    body.append(el('div', {className: 'flow-field'}, el('span', {className: 'flow-label', text: 'Behalten, wenn'}),
      ruleEditor(base, step.match, rule => { step.match = rule; }, true)));
  }

  function transformFields(step, base, body) {
    body.append(field('Einträge aus', selectInput(`${base}-input`, inputChoices(step), step.input || '', value => { step.input = value; },
      {empty: 'Bitte wählen'})));
    body.append(field('Was tun', selectInput(`${base}-action`, TRANSFORMS, step.action, value => {
      step.action = value;
      for (const key of ['instruction', 'fields', 'template']) delete step[key];
      if (value === 'format') step.template = '';
      if (value === 'extract') step.fields = [];
    })));
    if (step.action === 'summarize') {
      body.append(field('Worauf achten', textInput(`${base}-instruction`, step.instruction || '', value => {
        if (value.trim()) step.instruction = value;
        else delete step.instruction;
      }, {multiline: true, placeholder: 'z. B. Nur Beträge und Fristen'})));
    } else if (step.action === 'extract') {
      body.append(field('Felder (mit Komma getrennt)', textInput(`${base}-fields`, (step.fields || []).join(', '), value => {
        step.fields = value.split(',').map(part => part.trim()).filter(Boolean);
      }, {placeholder: 'subject, sender'})));
    } else if (step.action === 'format') {
      const area = textInput(`${base}-template`, step.template || '', value => { step.template = value; },
        {multiline: true, placeholder: 'z. B. {{item.subject}}'});
      body.append(field('Vorlage', area), insertSelect(`${base}-template-insert`, area,
        ITEM_FIELDS.map(([name, text]) => [`{{item.${name}}}`, `Eintrag: ${text}`]).concat(referenceChoices(step)),
        value => { step.template = value; }));
    }
  }

  function branchFields(step, base, body) {
    const model = parseBranch(step.if);
    if (!model) {
      body.append(el('div', {className: 'flow-field'}, el('span', {className: 'flow-label', text: 'Wenn'}),
        el('p', {className: 'flow-muted', text: 'Diese Bedingung wurde anders gebaut und bleibt, wie sie ist.'}),
        button(`${base}-if-reset`, 'Neu festlegen', () => {
          step.if = newStep('branch', state.flow.steps.filter(other => other.id !== step.id)).if;
          change(`${base}-if-step`);
        })));
    } else {
      const commit = () => { step.if = buildBranch(model); touch(); };
      const sources = state.flow.steps.map((other, index) => [other, index])
        .filter(([other]) => other.id !== step.id && outputFields(other).length)
        .map(([other, index]) => [other.id, `${index + 1}. ${stepLabel(other)}`]);
      const chosen = state.flow.steps.find(other => other.id === model.step);
      const fields = (chosen ? outputFields(chosen) : ['count']).map(name => [name, OUTPUT_FIELDS[name]]);
      const stepSelect = selectInput(`${base}-if-step`, sources, model.step, value => {
        model.step = value;
        const next = state.flow.steps.find(other => other.id === value);
        if (next && !outputFields(next).includes(model.field)) model.field = outputFields(next)[0];
        step.if = buildBranch(model);
      }, {label: 'Wert aus Schritt', empty: 'Bitte wählen'});
      const fieldSelect = selectInput(`${base}-if-field`, fields, model.field, value => { model.field = value; step.if = buildBranch(model); },
        {label: 'Welcher Wert'});
      const opSelect = selectInput(`${base}-if-op`, OPS, model.op, value => { model.op = value; step.if = buildBranch(model); },
        {label: 'Vergleich'});
      const row = el('div', {className: 'flow-rule'}, stepSelect, fieldSelect, opSelect);
      if (model.op !== 'empty' && model.op !== 'not_empty') {
        row.append(textInput(`${base}-if-right`, shownValue(model.right), value => { model.right = value; commit(); },
          {label: 'Vergleichswert', placeholder: '0'}));
      }
      body.append(el('div', {className: 'flow-field'}, el('span', {className: 'flow-label', text: 'Wenn'}), row));
    }
    const others = state.flow.steps.map((other, index) => [other, index]).filter(([other]) => other.id !== step.id);
    for (const [arm, text, opposite] of [['then', 'Dann', 'else'], ['else', 'Sonst', 'then']]) {
      const group = el('fieldset', {className: 'flow-arm'}, el('legend', {className: 'flow-label', text}));
      if (!others.length) group.append(el('p', {className: 'flow-muted', text: 'Füge zuerst weitere Schritte hinzu.'}));
      for (const [other, index] of others) {
        group.append(checkbox(`${base}-${arm}-${other.id}`, `${index + 1}. ${stepLabel(other)}`, (step[arm] || []).includes(other.id), on => {
          step[arm] = (step[arm] || []).filter(id => id !== other.id);
          if (on) {
            step[arm].push(other.id);
            step[opposite] = (step[opposite] || []).filter(id => id !== other.id);
          }
        }));
      }
      body.append(group);
    }
  }

  function outputFieldsOf(step, base, body) {
    body.append(field('Wohin', selectInput(`${base}-target`, TARGETS, step.target, value => { step.target = value; })));
    if (step.target !== 'chat') {
      body.append(field('Titel', textInput(`${base}-title`, step.title || '', value => {
        if (value) step.title = value;
        else delete step.title;
      })));
    }
    const area = textInput(`${base}-text`, step.text || '', value => { step.text = value; },
      {multiline: true, placeholder: 'Was soll erscheinen?'});
    body.append(field('Text', area));
    const insert = insertSelect(`${base}-text-insert`, area, referenceChoices(step), value => { step.text = value; });
    if (insert) body.append(insert);
  }

  // ---------------------------------------------- Limits

  function limitsSection() {
    const limits = state.flow.limits || (state.flow.limits = {});
    const details = el('details', {className: 'flow-section flow-limits', open: state.limitsOpen},
      reg('fe-limits', el('summary', {className: 'flow-section-title', text: 'Details & Grenzen'})));
    details.addEventListener('toggle', () => { state.limitsOpen = details.open; });
    const fields = el('div', {className: 'flow-fields'});
    for (const [key, limit] of Object.entries(LIMITS)) {
      fields.append(field(`${limit.label} (${limit.min}–${limit.max})`, numberInput(`fe-limit-${key}`, limits[key], value => {
        if (value === undefined) delete limits[key];
        else limits[key] = value;
      }, {min: limit.min, max: limit.max})));
    }
    details.append(fields);
    return details;
  }

  // ---------------------------------------------- Panels

  function openPanel(name, data = {}) {
    state.panel = name;
    state.panelData = data;
    render('fe-panel-title');
  }

  function closePanel(focus = state.view === 'list' ? 'fe-list-menu' : 'fe-main') {
    state.panel = null;
    state.panelData = {};
    render(focus);
  }

  function panelFrame(title, ...content) {
    return el('section', {className: 'flow-panel', attrs: {'aria-label': title}},
      el('div', {className: 'flow-panel-head'},
        reg('fe-panel-title', el('h3', {className: 'flow-section-title', text: title, attrs: {tabindex: '-1'}})),
        el('span', {className: 'flow-spacer'}),
        button('fe-panel-close', 'Schließen', () => closePanel(), {className: 'flow-button flow-quiet'})),
      ...content);
  }

  async function ensureSaved() {
    if (state.record && !state.dirty) return true;
    return save();
  }

  async function save() {
    if (state.busy) return false;
    state.busy = true;
    paint();
    try {
      const body = {flow: flowPayload(state.flow)};
      const record = state.record
        ? await api(flowPath(state.record.id, '/draft'), {method: 'PUT', body})
        : await api('', {method: 'POST', body});
      state.record = record;
      state.flow = clone(record.draft || record.active) || state.flow;
      state.dirty = false;
      state.error = '';
      say('Gespeichert.');
      return true;
    } catch (error) {
      state.error = error.message;
      return false;
    } finally {
      state.busy = false;
      render();
    }
  }

  async function back() {
    if (state.dirty && !(await save())) {
      state.leaveBlocked = true;
      render('fe-leave');
      return;
    }
    await load();
  }

  async function openActivate() {
    if (!(await ensureSaved())) return;
    const active = Boolean(state.record?.active);
    openPanel('activate', {loading: active, changes: null, error: ''});
    if (!active) return;
    try {
      const result = await api(flowPath(state.record.id, '/diff'));
      state.panelData = {changes: Array.isArray(result.changes) ? result.changes.map(String) : []};
    } catch (error) {
      state.panelData = {error: error.message};
    }
    render();
  }

  function activatePanel() {
    const data = state.panelData;
    const active = Boolean(state.record?.active);
    const content = [];
    if (!active) content.push(el('p', {text: `Danach gilt: ${triggerSentence(state.flow.trigger)}.`}));
    else if (data.loading) content.push(el('p', {className: 'flow-muted', text: 'Lädt …'}));
    else if (data.error) content.push(el('p', {className: 'flow-error', attrs: {role: 'alert'}, text: data.error}));
    else if (!data.changes?.length) content.push(el('p', {className: 'flow-muted', text: 'Keine Änderungen gegenüber der aktiven Fassung.'}));
    else content.push(el('ul', {className: 'flow-changes'}, ...data.changes.map(line => el('li', {text: line}))));
    content.push(el('div', {className: 'flow-actions'},
      button('fe-activate', 'Jetzt aktivieren', () => activate(), {className: 'flow-button flow-primary', disabled: Boolean(data.loading)}),
      button('fe-activate-cancel', 'Abbrechen', () => closePanel())));
    return panelFrame(active ? 'Das ändert sich' : 'Ablauf aktivieren', ...content);
  }

  async function activate() {
    try {
      const record = await api(flowPath(state.record.id, '/activate'), {method: 'POST'});
      state.record = record;
      state.flow = clone(record.active || record.draft) || state.flow;
      state.dirty = false;
      state.panel = null;
      state.error = '';
      say('Der Ablauf ist aktiv.');
      render('fe-main');
    } catch (error) {
      state.panelData = {...state.panelData, error: error.message};
      render();
    }
  }

  function confirmPanel() {
    const name = String(state.flow.name || '').trim() || 'Ohne Namen';
    if (state.panel === 'delete') {
      return panelFrame('Ablauf löschen?', el('p', {text: `„${name}“ wird auf allen Geräten gelöscht.`}),
        el('div', {className: 'flow-actions'},
          button('fe-confirm', 'Löschen', () => removeFlow(state.record.id), {className: 'flow-button flow-danger'}),
          button('fe-confirm-cancel', 'Abbrechen', () => closePanel())));
    }
    return panelFrame('Entwurf verwerfen?', el('p', {text: 'Die aktive Fassung bleibt; deine Änderungen gehen verloren.'}),
      el('div', {className: 'flow-actions'},
        button('fe-confirm', 'Verwerfen', () => discardDraft(), {className: 'flow-button flow-danger'}),
        button('fe-confirm-cancel', 'Abbrechen', () => closePanel())));
  }

  async function discardDraft() {
    try {
      const record = await api(flowPath(state.record.id, '/discard-draft'), {method: 'POST'});
      state.record = record;
      state.flow = clone(record.active) || state.flow;
      state.dirty = false;
      state.panel = null;
      state.undo = null;
      say('Entwurf verworfen.');
      render('fe-main');
    } catch (error) {
      state.error = error.message;
      closePanel();
    }
  }

  async function removeFlow(id) {
    try {
      await api(flowPath(id), {method: 'DELETE'});
      state.confirm = null;
      say('Ablauf gelöscht.');
      await load();
    } catch (error) {
      if (state.view === 'editor') {
        state.error = error.message;
        closePanel();
      } else say(error.message);
    }
  }

  // ---------------------------------------------- Test run

  async function openTest() {
    if (!(await ensureSaved())) return;
    openPanel('test', {trace: null, summary: '', error: '', running: false});
  }

  function sampleSteps() {
    return state.flow.steps.filter(step => step.kind === 'source' || (step.kind === 'transform' && step.action === 'summarize'));
  }

  function sampleOf(step) {
    if (!(step.id in state.sample)) state.sample[step.id] = sampleFor(step);
    return state.sample[step.id];
  }

  function testPanel() {
    const data = state.panelData;
    const inputs = el('div', {className: 'flow-samples'});
    for (const step of sampleSteps()) {
      const index = state.flow.steps.indexOf(step);
      const group = el('fieldset', {className: 'flow-sample'}, el('legend', {className: 'flow-label', text: `${index + 1}. ${stepLabel(step)}`}));
      const base = `fe-sample-${step.id}`;
      if (step.kind === 'transform') {
        const sample = sampleOf(step);
        const area = reg(`${base}-text`, el('textarea', {className: 'flow-input', value: sample.text ?? '', rows: 3}));
        area.addEventListener('input', () => { sample.text = area.value; });
        group.append(field('Beispiel-Ergebnis', area));
      } else {
        const items = sampleOf(step);
        const fields = SAMPLE_FIELDS[step.place] || SAMPLE_FIELDS.documents;
        items.forEach((item, row) => {
          const entry = el('div', {className: 'flow-sample-item'});
          for (const [name, text, kind] of fields) {
            const key = `${base}-${row}-${name}`;
            if (kind === 'bool') {
              const box = reg(key, el('input', {type: 'checkbox', checked: Boolean(item[name]), className: 'flow-check-box'}));
              box.addEventListener('change', () => { item[name] = box.checked; });
              entry.append(el('label', {className: 'flow-toggle'}, box, el('span', {text})));
            } else {
              const input = reg(key, el('input', {type: 'text', className: 'flow-input', value: item[name] ?? ''}));
              input.addEventListener('input', () => { item[name] = input.value; });
              entry.append(field(text, input));
            }
          }
          entry.append(button(`${base}-${row}-remove`, 'Beispiel entfernen', () => {
            items.splice(row, 1);
            render(`${base}-add`);
          }, {className: 'flow-button flow-quiet'}));
          group.append(entry);
        });
        group.append(button(`${base}-add`, '+ Beispiel', () => {
          items.push(Object.fromEntries(fields.map(([name, , kind]) => [name, kind === 'bool' ? false : ''])));
          render(`${base}-${items.length - 1}-${fields[0][0]}`);
        }, {className: 'flow-button flow-quiet'}));
      }
      inputs.append(group);
    }
    const content = [el('p', {className: 'flow-muted', text: 'Mit Beispieldaten: liest und schreibt nichts und kostet nichts.'})];
    if (inputs.children.length) content.push(inputs);
    content.push(el('div', {className: 'flow-actions'},
      button('fe-test-run', data.running ? 'Läuft …' : 'Testlauf starten', () => runTest(),
        {className: 'flow-button flow-primary', disabled: Boolean(data.running)})));
    if (data.error) content.push(el('p', {className: 'flow-error', attrs: {role: 'alert'}, text: data.error}));
    if (data.trace) content.push(traceList(data));
    return panelFrame('Testlauf', ...content);
  }

  async function runTest() {
    const stepsSample = {};
    for (const step of sampleSteps()) stepsSample[step.id] = clone(sampleOf(step));
    state.panelData = {...state.panelData, running: true, error: ''};
    render('fe-test-run');
    try {
      const result = await api(flowPath(state.record.id, '/simulate'), {method: 'POST', body: {sample: {trigger: {}, steps: stepsSample}}});
      state.panelData = {trace: Array.isArray(result.trace) ? result.trace : [], summary: typeof result.summary === 'string' ? result.summary : ''};
    } catch (error) {
      state.panelData = {trace: null, error: error.message};
    }
    render('fe-trace-title');
  }

  function itemLine(item) {
    if (!isObject(item)) return String(item ?? '');
    const text = item.subject || item.title || item.text || item.sender || Object.values(item).find(value => typeof value === 'string') || '';
    return String(text);
  }

  function traceList(data) {
    const byId = Object.fromEntries(state.flow.steps.map((step, index) => [step.id, [step, index]]));
    const list = el('ol', {className: 'flow-trace'});
    for (const entry of data.trace) {
      const [step, index] = byId[entry.id] || [{kind: entry.kind}, -1];
      const word = traceWord(entry);
      const item = el('li', {className: `flow-trace-item flow-trace-${word.tone}`},
        el('div', {className: 'flow-trace-head'},
          el('span', {className: 'flow-trace-name', text: index >= 0 ? `${index + 1}. ${stepLabel(step)}` : stepLabel(step)}),
          el('span', {className: `flow-pill flow-pill-${word.tone}`, text: word.word})));
      if (entry.input) item.append(el('p', {className: 'flow-muted', text: String(entry.input)}));
      if (entry.note) item.append(el('p', {className: 'flow-trace-note', text: String(entry.note)}));
      const output = isObject(entry.output) ? entry.output : null;
      if (output && typeof output.text === 'string' && output.text.trim()) {
        item.append(el('pre', {className: 'flow-trace-text', text: output.text}));
      } else if (output && Array.isArray(output.items) && output.items.length) {
        item.append(el('ul', {className: 'flow-trace-items'}, ...output.items.slice(0, 5).map(one => el('li', {text: itemLine(one)}))));
      }
      list.append(item);
    }
    return el('div', {className: 'flow-trace-wrap'},
      reg('fe-trace-title', el('h4', {className: 'flow-label', text: 'Ergebnis · nur ein Test, nichts wurde verschickt oder geändert', attrs: {tabindex: '-1'}})),
      data.summary ? el('p', {text: data.summary}) : null,
      list);
  }

  // ---------------------------------------------- „Jetzt ausführen“: the active version, for real or only checked

  async function startRun(dry) {
    const id = state.record.id;
    if (state.runs.get(id)?.running) return;
    state.runs.set(id, {running: true, dry});
    paint();
    let done;
    try {
      done = {dry, result: await api(flowPath(id, '/run'), {method: 'POST', body: {dry_run: dry}})};
    } catch (error) {
      done = {dry, error: error.message};
    }
    if (destroyed) return;
    state.runs.set(id, done);
    say(done.result ? `${dry ? 'Prüfung' : 'Lauf'}: ${runWord(done.result).word}.` : done.error);
    if (state.view !== 'editor' || state.record?.id !== id) return;
    // Only the card is redrawn, so someone typing meanwhile keeps their place.
    const at = document.activeElement?.dataset?.key;
    paint();
    if (!at || ['fe-run', 'fe-menu', 'fe-run-title'].includes(at)) focusKey('fe-run-title');
  }

  function runPanel() {
    const id = state.record?.id;
    const data = state.runs.get(id);
    if (!data) return null;
    const title = data.dry ? 'Einmal geprüft' : 'Ausgeführt';
    const head = el('div', {className: 'flow-panel-head'},
      reg('fe-run-title', el('h3', {className: 'flow-section-title', text: data.running ? 'Läuft …' : title, attrs: {tabindex: '-1'}})),
      el('span', {className: 'flow-spacer'}),
      data.running ? null : button('fe-run-close', 'Schließen', () => {
        state.runs.delete(id);
        paint();
        focusKey('fe-run');
      }, {className: 'flow-button flow-quiet'}));
    const card = el('section', {className: 'flow-panel flow-run', attrs: {'aria-label': 'Ergebnis'}}, head);
    if (data.running) return card;
    if (data.error) {
      card.append(el('p', {className: 'flow-error', attrs: {role: 'alert'}, text: data.error}));
      return card;
    }
    const {result} = data;
    card.append(el('div', {}, pill(runWord(result))));
    if (data.dry) card.append(el('p', {className: 'flow-muted', text: 'Nichts wurde gespeichert.'}));
    if (state.record.draft || state.dirty) {
      card.append(el('p', {className: 'flow-muted', text: 'Es gilt die aktive Fassung, ohne deine offenen Änderungen.'}));
    }
    if (result.reason) card.append(el('p', {className: 'flow-trace-note', text: String(result.reason)}));
    const byId = Object.fromEntries((state.record.active.steps || []).map((step, index) => [step.id, [step, index]]));
    card.append(el('ol', {className: 'flow-trace'}, ...(Array.isArray(result.steps) ? result.steps : []).map(entry => {
      const [step, index] = byId[entry.id] || [{kind: entry.kind}, -1];
      const word = stepStateWord(entry.state);
      return el('li', {className: `flow-trace-item flow-trace-${word.tone}`},
        el('div', {className: 'flow-trace-head'},
          el('span', {className: 'flow-trace-name', text: index >= 0 ? `${index + 1}. ${stepLabel(step)}` : stepLabel(step)}),
          pill(word)),
        entry.summary ? el('p', {className: 'flow-trace-note', text: String(entry.summary)}) : null);
    })));
    return card;
  }

  // ---------------------------------------------- Export and import

  async function exportFlow(id, name) {
    try {
      if (state.view === 'editor' && !(await ensureSaved())) return;
      const result = await api(flowPath(id, '/export'));
      if (typeof result.json !== 'string' || !result.json) throw new Error('Der Ablauf konnte nicht gespeichert werden.');
      saveFile(exportFileName(name), result.json);
      say('Datei gespeichert – ohne Zugangsdaten.');
    } catch (error) {
      say(error.message);
    }
  }

  function importPanel() {
    const data = state.panelData;
    const area = reg('fe-import-text', el('textarea', {className: 'flow-input', value: state.importText, rows: 5,
      placeholder: 'Oder Inhalt hier einfügen', attrs: {'aria-label': 'Inhalt der Datei'}}));
    area.addEventListener('input', () => { state.importText = area.value; });
    const file = reg('fe-import-file', el('input', {type: 'file', className: 'flow-file', accept: '.json,application/json'}));
    file.addEventListener('change', async () => {
      const chosen = file.files?.[0];
      if (!chosen) return;
      if (chosen.size > 64 * 1024) {
        data.error = 'Die Datei ist zu groß (höchstens 64 KB).';
        draw();
        return;
      }
      state.importText = await chosen.text();
      area.value = state.importText;
    });
    return panelFrame('Ablauf importieren',
      field('Datei wählen', file),
      area,
      data.error ? el('p', {className: 'flow-error', attrs: {role: 'alert'}, text: data.error}) : null,
      el('div', {className: 'flow-actions'},
        button('fe-import', 'Importieren', () => importFlow(), {className: 'flow-button flow-primary'})));
  }

  async function importFlow() {
    const json = String(state.importText || '');
    if (!json.trim()) {
      state.panelData = {error: 'Wähle eine Datei oder füge den Inhalt ein.'};
      render('fe-import-text');
      return;
    }
    try {
      const record = await api('/import', {method: 'POST', body: {json}});
      state.importText = '';
      openWith(record, clone(record.draft) || emptyFlow());
      say('Als Entwurf übernommen. Er läuft erst, wenn du ihn aktivierst.');
    } catch (error) {
      state.panelData = {error: error.message};
      render('fe-import');
    }
  }

  function destroy() {
    destroyed = true;
    clearTimeout(toastTimer);
    clearTimeout(checkTimer);
    document.removeEventListener?.('click', onDocumentClick);
    container.replaceChildren();
  }

  render();
  return {load, openFlow, openNew, destroy};
}
