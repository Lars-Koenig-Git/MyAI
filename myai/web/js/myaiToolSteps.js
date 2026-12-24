// Plain-language lines for tool steps. Raw input and output stay available behind "Details"; failures name the
// reason and a next step. One evaluation (`stepRow`, `stepRows`) feeds the live turn, the saved answer and the
// closing line, so a step reads the same while it runs and after the turn is saved. Outcomes come from the
// structured fields of a step (`status`, `exit_code`, `confirmation`, `pending`), never from the words of its output.
import { PROJECT_TOOL, openLines, stepTitle } from './myaiProjectSteps.js?v=20261223v51';

const TOOL_LABELS = {
  manage_calendar: 'Kalender',
  manage_tasks: 'Aufgaben',
  manage_todos: 'Aufgaben',
  manage_notes: 'Notizen',
  manage_memory: 'Erinnerungen',
  manage_skills: 'Arbeitsweisen',
  manage_documents: 'Dokumente',
  make_file: 'Datei erstellen',
  manage_schedules: 'Automationen',
  manage_mail: 'Mails',
  manage_contacts: 'Kontakte',
  suggest_theme: 'Aussehen',
  coding_workspace: 'Projektordner',
  mcp_tools: 'Verbundener Dienst',
  search_photos: 'Fotos',
  search_chats: 'Frühere Chats',
  delegate_task: 'Spezialist',
  delegate_team: 'Team',
  start_work: 'Auftrag',
  project_action: 'Projekt aktualisieren',
  read_attachment: 'Datei lesen',
  web_search: 'Websuche',
  web_fetch: 'Quelle lesen',
  search_literature: 'Fachliteratur',
  plan_literature_review: 'Literaturrecherche',
  create_document: 'Dokument anlegen',
  update_document: 'Dokument ändern',
  edit_document: 'Dokument ändern',
  suggest_document: 'Änderung vorschlagen',
  read_file: 'Datei lesen',
  write_file: 'Datei schreiben',
  apply_patch: 'Dateien ändern',
  ask_user: 'Rückfrage',
  update_plan: 'Plan aktualisieren',
  list_emails: 'Mailliste lesen',
  read_email: 'Mail lesen',
  send_email: 'Mail vorbereiten',
  reply_to_email: 'Antwort vorbereiten',
  mcp__email__list_emails: 'Mailliste lesen',
  mcp__email__read_email: 'Mail lesen',
  mcp__email__send_email: 'Mail vorbereiten',
  mcp__email__reply_to_email: 'Antwort vorbereiten',
};

function friendlyToolLabel(raw) {
  const name = String(raw || 'Arbeitsschritt');
  if (TOOL_LABELS[name]) return TOOL_LABELS[name];
  return name
    .replace(/^mcp__[^_]+__/, '')
    .replaceAll('_', ' ')
    .replace(/\b\w/g, letter => letter.toUpperCase());
}

const SEARCH_KEY = 'BRAVE_SEARCH_KEY_REQUIRED';
// search_settings.search_setup_message: nothing went wrong, the search is only not set up yet.
const SEARCH_SETUP = /^(?:Öffne „Websuche“|Für die Suche (?:über|mit) \S+ fehlt )/;
// MyAI tries another way and tells what is missing; a note is only needed where a setting is missing.
const LOOKUPS = [
  'web_search', 'web_fetch', 'search_literature', 'search_chats', 'read_attachment', 'search_photos',
  'read_file', 'read_email', 'list_emails', 'search_emails', 'mcp__email__list_emails', 'mcp__email__read_email',
  'ask_user', 'update_plan',
];
// Actions of mixed tools that only read or search: a slip without a missing setting needs no card.
const READ_ACTIONS = {
  manage_documents: ['read', 'read_many', 'search', 'list'],
  make_file: ['form', 'read'],
  manage_todos: ['list', 'get', 'search', 'show', 'read'],
  manage_notes: ['list', 'get', 'search', 'show', 'read'],
  manage_tasks: ['list', 'get', 'search', 'show', 'read'],
  manage_calendar: ['list_events', 'list_calendars', 'list', 'get_event', 'get', 'search'],
  manage_memory: ['search', 'list', 'get', 'recall'],
  manage_mail: ['search', 'list', 'read', 'folders'],
  manage_contacts: ['search', 'list', 'get'],
  manage_schedules: ['list', 'get', 'show'],
};
// An unfinished step that only read changed nothing: it was broken off, its outcome is not open.
const ONLY_READS = [...LOOKUPS];
const LITERATURE_KEY = 'OPENALEX_KEY_REQUIRED';
const LITERATURE_SETUP = /^Für die Suche nach Fachliteratur fehlt noch der kostenlose OpenAlex-Schlüssel\./;

function args(command) {
  if (command && typeof command === 'object') return command;
  if (typeof command !== 'string' || !command.trim()) return {};
  try {
    const value = JSON.parse(command);
    return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
  } catch (_) { return {text: command.trim()}; }
}

// The memory tool runs on lines: the action, then the text.
function memoryArgs(command) {
  const value = args(command);
  if (value.action || typeof command !== 'string') return value;
  const [action, text] = command.trim().split('\n');
  return {action, text};
}

function short(value, limit = 60) {
  if (typeof value !== 'string') return '';
  const text = value.replace(/\s+/g, ' ').trim();
  return text.length > limit ? text.slice(0, limit - 1).trimEnd() + '…' : text;
}

const quoted = value => (value ? ` „${short(value)}“` : '');

// "2026-12-03 10:00", "2026-12-03T10:00" → "am 3.12. um 10 Uhr".
function when(...sources) {
  for (const source of sources) {
    const match = typeof source === 'string' && source.match(/(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2}))?/);
    if (!match) continue;
    const day = `${Number(match[3])}.${Number(match[2])}.`;
    if (!match[4]) return ` am ${day}`;
    const minutes = match[5] === '00' ? '' : `:${match[5]}`;
    return ` am ${day} um ${Number(match[4])}${minutes} Uhr`;
  }
  return '';
}

function host(url) {
  try { return new URL(url).hostname.replace(/^www\./, ''); } catch (_) { return short(url, 50); }
}

// One short sentence for a step that worked.
export function stepSummary(event) {
  const tool = String(event?.tool || '');
  const a = tool === 'manage_memory' ? memoryArgs(event?.command) : args(event?.command);
  const action = String(a.action || '');
  const output = typeof event?.output === 'string' ? event.output : '';
  const title = a.title || a.name || a.summary || '';
  const task = tool === 'manage_notes' && a.note_type !== 'todo' ? 'Notiz' : 'Aufgabe';
  // U5 B: a first change of its kind only asked; nothing happened yet.
  if (event?.confirmation?.kind === 'ask') return 'Gefragt, ob ich das künftig direkt darf';
  switch (tool) {
    case 'manage_todos': case 'manage_notes': case 'manage_tasks':
      if (['add', 'create'].includes(action)) return `${task}${quoted(title)} angelegt`;
      if (['update', 'edit', 'toggle_item', 'complete'].includes(action)) return `${task}${quoted(title)} geändert`;
      if (action === 'delete') return `${task}${quoted(title)} gelöscht`;
      return task === 'Notiz' ? 'Notizen angesehen' : 'Aufgaben angesehen';
    case 'manage_calendar':
      if (['create_event', 'create'].includes(action)) return `Termin${quoted(a.summary || title)}${when(a.dtstart, output)} angelegt`;
      if (action === 'update_event') return `Termin${quoted(a.summary || title)} geändert`;
      if (action === 'delete_event') return `Termin${quoted(a.summary || title)} gelöscht`;
      if (action === 'list_calendars') return 'Kalender angesehen';
      return 'Termine angesehen';
    case 'manage_documents':
      if (action === 'create') return `Dokument${quoted(title)} angelegt`;
      if (action === 'propose') return 'Änderung für ein Dokument vorgeschlagen';
      if (action === 'read_many') return 'Dokumente gelesen';
      if (action === 'read') return 'Dokument gelesen';
      if (action === 'delete') return 'Dokument gelöscht';
      return 'Dokumente durchsucht';
    case 'make_file':
      if (action === 'form') return 'Datei vorbereitet';
      if (action === 'read') return 'Datei gelesen';
      return event?.confirmation ? `Datei${quoted(title)} vorgeschlagen` : `Datei${quoted(title)} erstellt`;
    case 'manage_memory':
      if (isMemoryWaiting(event)) return 'Etwas zum Merken vorgeschlagen';
      if (action === 'add') return `Gemerkt:${quoted(a.text)}`;
      if (action === 'edit') return 'Erinnerung geändert';
      if (action === 'delete') return 'Erinnerung gelöscht';
      return 'Erinnerungen durchsucht';
    case 'manage_schedules':
      if (action === 'create') return `Automation${quoted(title)} angelegt`;
      if (action === 'follow_up') return `Nachfassen${quoted(title)}${when(a.date ? `${a.date} ${a.time || ''}` : '')} geplant`;
      if (action === 'delete') return 'Automation gelöscht';
      return 'Automationen angesehen';
    case 'manage_mail':
      if (action === 'draft') return 'Antwortentwurf vorbereitet';
      if (action === 'read') return 'Mail gelesen';
      return 'Postfach durchsucht';
    case 'manage_contacts':
      if (action === 'add') return event?.confirmation ? 'Kontakt vorbereitet' : 'Kontakt angesehen';
      return `In den Kontakten gesucht:${quoted(a.name)}`;
    case 'search_photos': return `Fotos gesucht:${quoted(a.query)}`;
    case 'web_search': return `Im Web gesucht:${quoted(a.query || a.text)}`;
    case 'web_fetch': return `Webseite gelesen: ${host(a.url || a.text || '')}`;
    case 'search_literature': return `Fachliteratur gesucht:${quoted(a.query || a.text)}`;
    case 'plan_literature_review': return 'Literaturrecherche geplant';
    case 'read_attachment': return a.find ? `In der Datei gesucht:${quoted(a.find)}` : 'In der Datei gelesen';
    case 'search_chats': return `In früheren Chats gesucht:${quoted(a.query || a.text)}`;
    case 'delegate_task': return 'Spezialist hat zugearbeitet';
    case 'start_work': return `Auftrag${quoted(a.goal || title || a.text)} gestartet`;
    case PROJECT_TOOL: return stepTitle([event]);
    default: return `Schritt „${friendlyToolLabel(tool)}“ ausgeführt`;
  }
}

function actionOf(event) {
  const tool = String(event?.tool || '');
  const parsed = tool === 'manage_memory' ? memoryArgs(event?.command) : args(event?.command);
  return String(parsed.action || '');
}

function isLookupStep(event) {
  const tool = String(event?.tool || '');
  if (LOOKUPS.includes(tool)) return true;
  const reads = READ_ACTIONS[tool];
  return Boolean(reads && reads.includes(actionOf(event)));
}

// A memory the person still has to confirm: proposed, or added behind a question card.
const isMemoryWaiting = event => actionOf(event) === 'propose' || (actionOf(event) === 'add' && Boolean(event?.confirmation));

// Structured outcome of one step: still open, failed, or done.
const isPending = event => event?.status === 'started' || event?.pending === true;
const isFailed = event => !isPending(event)
  && (event?.status === 'failed' || (event?.exit_code != null && event.exit_code !== 0));
export function stepOutcome(event) {
  return isPending(event) ? 'pending' : isFailed(event) ? 'failed' : 'ok';
}

const ID_FIELDS = ['document_id', 'event_id', 'uid', 'id', 'note_id', 'todo_id', 'task_id', 'schedule_id', 'memory_id',
  'contact_id', 'item_id'];
const TITLE_FIELDS = ['title', 'summary', 'name', 'subject', 'text'];
const DATE_FIELDS = ['dtstart', 'date', 'due', 'due_date', 'start'];

// What a call is about: its id, its title and its day, as far as the call names them.
function targetOf(event) {
  const tool = String(event?.tool || '');
  const a = tool === 'manage_memory' ? memoryArgs(event?.command) : args(event?.command);
  const output = typeof event?.output === 'string' ? event.output : '';
  // A refused call may name a wrong id; only the title can say what it was about.
  const malformed = tool === 'manage_documents' && /^Ungültige Dokumentaktion/.test(output);
  const field = names => names.map(name => a[name]).find(value => ['string', 'number'].includes(typeof value) && String(value).trim());
  const id = malformed ? undefined : field(ID_FIELDS);
  const title = field(TITLE_FIELDS);
  const day = String(field(DATE_FIELDS) ?? '').match(/\d{4}-\d{2}-\d{2}/);
  return {
    id: id === undefined ? '' : String(id).trim(),
    title: title === undefined ? '' : String(title).replace(/\s+/g, ' ').trim().toLowerCase(),
    day: day ? day[0] : '',
  };
}

// 'different': a named detail disagrees; 'same': they share a detail and none disagrees; 'unknown': nothing to compare.
function relation(first, second) {
  let shared = false;
  for (const key of ['id', 'title', 'day']) {
    if (!first[key] || !second[key]) continue;
    if (first[key] !== second[key]) return 'different';
    shared = true;
  }
  return shared ? 'same' : 'unknown';
}

// A failed step is settled when a later call of the same tool and action succeeded for the same target.
// Without a comparable target only the very next attempt counts as the retry; a success for another target
// never hides the failure. Permission and setup errors are never cleared.
function settledLaterStep(event, index, events) {
  const output = typeof event?.output === 'string' ? event.output : '';
  if (/nicht erlaubt|freigabe|schlüssel|einricht/i.test(output)) return false;
  const tool = String(event?.tool || '');
  const action = actionOf(event);
  const mine = targetOf(event);
  let next = true;
  for (const later of events.slice(index + 1)) {
    if (later?.tool !== tool || actionOf(later) !== action) continue;
    if (isPending(later)) { next = false; continue; }
    if (isFailed(later)) continue;
    const match = relation(mine, targetOf(later));
    if (match === 'same' || (match === 'unknown' && next)) return true;
    next = false;
  }
  return false;
}

// Plain reason, next step and the matching setting for a failed step.
export function stepProblem(event) {
  const tool = String(event?.tool || '');
  const raw = typeof event?.output === 'string' ? event.output.trim() : '';
  // Readable tool messages are shown; raw data or traces are not.
  const readable = raw && raw.length <= 400 && !/^[[{<]|Traceback|Error:|\n\s+at /.test(raw);
  const reason = readable ? raw : 'Der Schritt konnte nicht abgeschlossen werden.';
  let setting = null;
  // P1: a personality without the right says it in one sentence; the note shows that sentence, not the model's instruction.
  const persona = reason.match(/^.*? darf [^.]*\. Ändern unter (?:Wissen und Verhalten → Persönlichkeit|Einstellungen → Modelle → Persönlichkeiten)\./);
  if (persona) {
    return {label: friendlyToolLabel(tool), reason: persona[0], next: 'Erlaube es dort, wenn sie das darf.',
      setting: {target: 'personas', label: 'Persönlichkeiten öffnen'}};
  }
  if (tool === 'manage_documents' && reason.startsWith('Das Dokument wurde inzwischen geändert')) {
    return {label: friendlyToolLabel(tool), reason: 'Das Dokument wurde inzwischen geändert.',
      next: 'Lass MyAI die aktuelle Fassung noch einmal lesen.', setting: null};
  }
  if (tool === 'manage_documents' && /^Ungültige Dokumentaktion/.test(reason)) {
    const action = String(args(event?.command).action || '');
    const missed = {
      read: 'Das Dokument konnte nicht gelesen werden.',
      read_many: 'Die Dokumente konnten nicht gelesen werden.',
      create: 'Das neue Dokument wurde nicht angelegt.',
      propose: 'Die Änderung wurde nicht vorgeschlagen.',
      search: 'Die Suche in deinen Dokumenten ist nicht gelungen.',
    }[action] || 'MyAI konnte den Schritt nicht ausführen.';
    return {label: friendlyToolLabel(tool), reason: `${missed} Bei diesem Schritt wurde nichts verändert.`,
      next: 'Versuch es noch einmal; falls es erneut scheitert, nenne das Dokument direkt.', setting: null};
  }
  const needsSearch = event?.code === SEARCH_KEY || (tool === 'web_search' && SEARCH_SETUP.test(reason));
  if (needsSearch || (tool === 'web_search' && /schlüssel|einricht/i.test(reason))) {
    setting = {target: 'search', label: 'Websuche einrichten'};
    if (needsSearch) {
      return {label: 'Websuche', reason, next: 'Frag danach einfach noch einmal.', setting, missing: true};
    }
  }
  // Only the missing key: live events carry the code, saved steps the exact setup sentence (no new stored field).
  else if (['search_literature', 'plan_literature_review'].includes(tool)
    && (event?.code === LITERATURE_KEY || LITERATURE_SETUP.test(reason))) {
    setting = {target: 'literature', label: 'Fachliteratur einrichten'};
  }
  else if (tool === 'manage_calendar' && /kalenderkont|kalender.*verbind|schreibfreigabe/i.test(reason)) {
    setting = {target: 'calendar', label: 'Kalenderkonten öffnen'};
  } else if (/mailkont|postfach.*verbind/i.test(reason)) setting = {target: 'mail', label: 'Mailkonten öffnen'};
  else if (tool !== 'manage_calendar' && /ki-anbieter|anbieter und modell|api-schlüssel|kein (?:chat)?modell/i.test(reason)) {
    setting = {target: 'provider', label: 'KI verbinden'};
  }
  const next = setting ? 'Richte das ein und frag dann noch einmal.' : 'Versuch es noch einmal oder formuliere die Bitte anders.';
  return {label: friendlyToolLabel(tool), reason, next, setting};
}

const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

const UNSURE_NOTE = 'Es ist unklar, ob das gespeichert wurde. Schau bitte nach, bevor du es noch einmal versuchst.';

// One line per step, the same for the running turn, the saved answer and the closing note:
// {state, tone, icon, text, note}. ``running(event, count)`` gives the words for a step that is still running
// (live turn only); without it an open step is "Ergebnis offen" (or "abgebrochen" when it only read).
export function stepRow(event, {events = [], index = -1, running = null} = {}) {
  const tool = String(event?.tool || '');
  const label = friendlyToolLabel(tool);
  if (isPending(event)) {
    const live = typeof running === 'function' ? running(event, 1) : '';
    if (live) return {state: 'running', tone: 'pending', icon: '', text: live, note: ''};
    const aborted = ONLY_READS.includes(tool);
    return {state: aborted ? 'aborted' : 'unsure', tone: 'pending', icon: '?',
      text: `${label} – ${aborted ? 'abgebrochen' : 'Ergebnis offen'}`, note: aborted ? '' : UNSURE_NOTE};
  }
  if (isFailed(event)) {
    const problem = stepProblem(event);
    if (problem.missing) {
      return {state: 'setup', tone: 'hint', icon: 'i', text: 'Websuche: noch nicht eingerichtet', note: problem.reason};
    }
    if (index >= 0 && !isLookupStep(event) && settledLaterStep(event, index, events)) {
      return {state: 'retried', tone: 'retried', icon: '↻', text: `${label}: erst nicht geklappt, dann gelungen`,
        note: problem.reason};
    }
    return {state: 'failed', tone: 'error', icon: '✗', text: `${label}: hat nicht geklappt`, note: problem.reason};
  }
  return {state: 'ok', tone: 'ok', icon: '✓', text: stepSummary(event), note: ''};
}

// Consecutive commands of the project are one row that counts along.
export function projectRow(events, {running = null} = {}) {
  const waiting = events.some(isPending);
  const failedAll = !waiting && events.every(isFailed);
  if (waiting) {
    const live = typeof running === 'function' ? running(events.at(-1), events.length) : '';
    if (live) return {state: 'running', tone: 'pending', icon: '', text: live, note: '', project: true};
    return {state: 'unsure', tone: 'pending', icon: '?', text: 'Projekt aktualisieren – Ergebnis offen', note: '', project: true};
  }
  if (failedAll) {
    return {state: 'failed', tone: 'error', icon: '✗', text: 'Projekt aktualisieren: hat nicht geklappt', note: '', project: true};
  }
  return {state: 'ok', tone: 'ok', icon: '✓', text: stepTitle(events), note: '', project: true};
}

// The rows of a whole reply in order. Items with ``note`` are plain progress lines (no tool step).
export function stepRows(items, {running = null} = {}) {
  const all = items || [];
  const rows = [];
  let group = null;
  all.forEach((event, index) => {
    if (!event) return;
    if (event.note) {
      group = null;
      rows.push({state: 'note', tone: 'pending', icon: '', text: String(event.note), note: ''});
    } else if (event.tool === PROJECT_TOOL) {
      if (!group) { group = []; rows.push({group}); }
      group.push(event);
    } else {
      group = null;
      rows.push(stepRow(event, {events: all, index, running}));
    }
  });
  return rows.map(row => (row.group ? projectRow(row.group, {running}) : row));
}

// The running list of a turn: a step starts ('start'), is settled by its result ('result', also when no start came
// first) or is turned away ('drop'). The result takes the place of the start of the same tool, in order.
export function trackStep(items, phase, event) {
  const open = items.findIndex(item => item.status === 'started' && item.tool === event.tool);
  if (phase === 'start') items.push({...event, status: 'started'});
  else if (phase === 'drop') { if (open >= 0) items.splice(open, 1); }
  else if (open >= 0) items[open] = event;
  else items.push(event);
  return items;
}

// The text of a row as one line, for the live list.
export const rowText = row => (row.icon ? `${row.icon} ${row.text}` : row.text);

export function rowHeaderHtml(row) {
  return `<span class="agent-thread-icon">${escape(row.icon)}</span><span class="agent-thread-summary">${escape(row.text)}</span>`
    + '<span class="agent-thread-chevron" title="Rohdaten dieses Schritts">Details</span>';
}

// Die Überschrift eines Schritts oder einer Gruppe aufeinanderfolgender Befehle des Projekts.
export const projectHeaderHtml = events => rowHeaderHtml(projectRow(events));

// Header markup for a saved step; the content stays the raw details. ``events``/``index``: the reply it belongs to.
export const stepHeaderHtml = (event, context) => rowHeaderHtml(stepRow(event, context));

const isPermissionRefusal = text => /nicht erlaubt|nicht freigegeben|freigabe|keine berechtigung/i.test(String(text || ''));

function visibleFailures(events) {
  const all = events || [];
  return all.filter((event, index) => {
    // An expired sign-in has its own card with „Neu verbinden“ (myaiChatConfirmations.js).
    if (!event || !isFailed(event) || event.tool === PROJECT_TOOL || event.reconnect) return false;
    const problem = stepProblem(event);
    if (problem.setting || isPermissionRefusal(problem.reason)) return true;
    if (isLookupStep(event)) return false;
    return !settledLaterStep(event, index, all);
  });
}

// What a step did, by its saved action; null when it only reads or has no line of its own.
function receiptKey(event) {
  const tool = String(event.tool || '');
  const action = actionOf(event);
  const isNote = tool === 'manage_notes' && args(event.command).note_type !== 'todo';
  switch (tool) {
    case 'manage_calendar':
      if (['create_event', 'create'].includes(action)) return 'cal_add';
      if (action === 'update_event') return 'cal_edit';
      if (action === 'delete_event') return 'cal_del';
      return null;
    case 'manage_todos': case 'manage_notes': case 'manage_tasks':
      if (['add', 'create'].includes(action)) return isNote ? 'note_add' : 'todo_add';
      if (['update', 'edit', 'toggle_item', 'complete'].includes(action)) return isNote ? 'note_edit' : 'todo_edit';
      if (action === 'delete') return isNote ? 'note_del' : 'todo_del';
      return null;
    case 'manage_documents':
      if (action === 'create') return 'doc_add';
      if (action === 'propose') return 'doc_prop';
      if (action === 'delete') return 'doc_del';
      return null;
    case 'manage_memory':
      if (isMemoryWaiting(event)) return 'mem_wait';
      if (action === 'add') return 'mem_add';
      if (action === 'edit') return 'mem_edit';
      if (action === 'delete') return 'mem_del';
      return null;
    case 'manage_schedules':
      if (action === 'create') return 'sched_add';
      if (action === 'follow_up') return 'follow_add';
      if (action === 'delete') return 'sched_del';
      return null;
    case 'manage_mail': return action === 'draft' ? 'draft' : null;
    case 'manage_contacts':
      if (action !== 'add') return null;
      return event.confirmation ? 'contact_wait' : 'contact_add';
    case 'start_work': return 'work';
    case PROJECT_TOOL: return 'project';
    default: return null;
  }
}

const DONE_LABELS = {
  cal_add: ['Termin eingetragen', 'Termine eingetragen'],
  cal_edit: ['Termin geändert', 'Termine geändert'],
  cal_del: ['Termin gelöscht', 'Termine gelöscht'],
  todo_add: ['Aufgabe angelegt', 'Aufgaben angelegt'],
  todo_edit: ['Aufgabe geändert', 'Aufgaben geändert'],
  todo_del: ['Aufgabe gelöscht', 'Aufgaben gelöscht'],
  note_add: ['Notiz angelegt', 'Notizen angelegt'],
  note_edit: ['Notiz geändert', 'Notizen geändert'],
  note_del: ['Notiz gelöscht', 'Notizen gelöscht'],
  doc_add: ['Dokument angelegt', 'Dokumente angelegt'],
  doc_del: ['Dokument gelöscht', 'Dokumente gelöscht'],
  mem_add: ['Gemerkt', 'Erinnerungen gemerkt'],
  mem_edit: ['Erinnerung geändert', 'Erinnerungen geändert'],
  mem_del: ['Erinnerung gelöscht', 'Erinnerungen gelöscht'],
  sched_add: ['Automation angelegt', 'Automationen angelegt'],
  sched_del: ['Automation gelöscht', 'Automationen gelöscht'],
  follow_add: ['Nachfassen geplant', 'Nachfass-Termine geplant'],
  contact_add: ['Kontakt angelegt', 'Kontakte angelegt'],
  work: ['Auftrag gestartet', 'Aufträge gestartet'],
};
const WAITING_LABELS = {
  ask: ['Freigabe wartet auf dich', 'Freigaben warten auf dich'],
  doc_prop: ['Änderungsvorschlag wartet', 'Änderungsvorschläge warten'],
  mem_wait: ['Merken wartet auf dich', 'Erinnerungen warten auf dich'],
  contact_wait: ['Kontakt wartet auf dich', 'Kontakte warten auf dich'],
};
// What did not work, named like what did.
const FAILED_LABELS = {
  cal_add: ['Termin nicht eingetragen', 'Termine nicht eingetragen'],
  cal_edit: ['Termin nicht geändert', 'Termine nicht geändert'],
  cal_del: ['Termin nicht gelöscht', 'Termine nicht gelöscht'],
  todo_add: ['Aufgabe nicht angelegt', 'Aufgaben nicht angelegt'],
  todo_edit: ['Aufgabe nicht geändert', 'Aufgaben nicht geändert'],
  todo_del: ['Aufgabe nicht gelöscht', 'Aufgaben nicht gelöscht'],
  note_add: ['Notiz nicht angelegt', 'Notizen nicht angelegt'],
  note_edit: ['Notiz nicht geändert', 'Notizen nicht geändert'],
  note_del: ['Notiz nicht gelöscht', 'Notizen nicht gelöscht'],
  doc_add: ['Dokument nicht angelegt', 'Dokumente nicht angelegt'],
  doc_prop: ['Änderungsvorschlag nicht gespeichert', 'Änderungsvorschläge nicht gespeichert'],
  doc_del: ['Dokument nicht gelöscht', 'Dokumente nicht gelöscht'],
  mem_add: ['Nicht gemerkt', 'Erinnerungen nicht gemerkt'],
  mem_wait: ['Nicht gemerkt', 'Erinnerungen nicht gemerkt'],
  mem_edit: ['Erinnerung nicht geändert', 'Erinnerungen nicht geändert'],
  mem_del: ['Erinnerung nicht gelöscht', 'Erinnerungen nicht gelöscht'],
  sched_add: ['Automation nicht angelegt', 'Automationen nicht angelegt'],
  sched_del: ['Automation nicht gelöscht', 'Automationen nicht gelöscht'],
  follow_add: ['Nachfassen nicht geplant', 'Nachfass-Termine nicht geplant'],
  contact_add: ['Kontakt nicht angelegt', 'Kontakte nicht angelegt'],
  contact_wait: ['Kontakt nicht angelegt', 'Kontakte nicht angelegt'],
  draft: ['Mail-Entwurf nicht vorbereitet', 'Mail-Entwürfe nicht vorbereitet'],
  work: ['Auftrag nicht gestartet', 'Aufträge nicht gestartet'],
  other: ['Änderung nicht geklappt', 'Änderungen nicht geklappt'],
  service: ['Verbundener Dienst hat nicht geklappt', 'Schritte beim verbundenen Dienst nicht geklappt'],
  no_access: ['Zugriff nicht erlaubt', 'Zugriffe nicht erlaubt'],
};
const counted = (count, [one, many]) => (count === 1 ? one : `${count} ${many}`);
const numbered = (count, [one, many]) => `${count} ${count === 1 ? one : many}`;
const CHECK_NOTE = 'bitte nachsehen, ob es gespeichert wurde';

// One honest line under the answer built only from the saved tool results, never from model text.
// Returns null for pure questions and lookups (no action attempted). Anything that did not fully work is named
// with its count and never carries a check mark.
export function actionReceiptSummary(events) {
  const all = events || [];
  const done = new Map();
  const waiting = new Map();
  const failed = new Map();
  let draftReady = false;
  let openCount = 0;
  let projectDone = false;
  const bump = (map, label) => map.set(label, (map.get(label) || 0) + 1);
  for (const event of all) {
    if (!event) continue;
    if (isLookupStep(event) && event.confirmation?.kind !== 'ask') continue;
    if (isPending(event)) { openCount += 1; continue; }
    if (isFailed(event)) continue;
    if (event.confirmation?.kind === 'ask') { bump(waiting, 'ask'); continue; }
    const key = receiptKey(event);
    if (key === 'draft') draftReady = true;
    else if (key === 'project') projectDone = true;
    else if (key in WAITING_LABELS) bump(waiting, key);
    else if (key) bump(done, key);
  }
  for (const event of visibleFailures(all)) {
    if (stepProblem(event).missing) continue;
    const key = receiptKey(event);
    const unnamed = event.tool === 'mcp_tools' ? 'service' : isLookupStep(event) ? 'no_access' : 'other';
    bump(failed, key in FAILED_LABELS ? key : unnamed);
  }
  const failedCount = [...failed.values()].reduce((sum, count) => sum + count, 0);
  const projectOpen = openLines(all).length;
  const hasDone = done.size > 0 || (projectDone && !projectOpen);
  const unsure = failedCount > 0 || openCount > 0 || projectOpen > 0;
  const mixed = hasDone && unsure;
  const say = mixed ? numbered : counted;
  const parts = [];
  for (const [key, count] of done) parts.push(say(count, DONE_LABELS[key]));
  if (projectDone && !projectOpen) parts.push('Projekt aktualisiert');
  for (const [key, count] of waiting) parts.push(say(count, WAITING_LABELS[key]));
  if (draftReady) parts.push('Mail-Entwurf wartet', 'nichts gesendet');
  if (openCount) parts.push(`${openCount === 1 ? 'Ergebnis' : `${openCount} Ergebnisse`} offen: ${CHECK_NOTE}`);
  for (const [key, count] of failed) parts.push(say(count, FAILED_LABELS[key]));
  if (projectOpen) parts.push('Projekt nicht vollständig aktualisiert');
  if (!parts.length) return null;
  if (mixed) {
    return {tone: 'partial', text: `${failedCount || projectOpen ? 'Teilweise geklappt' : 'Noch nicht alles bestätigt'}: ${parts.join(' · ')}`};
  }
  const tone = failedCount || projectOpen ? 'error' : hasDone && !waiting.size && !draftReady && !openCount ? 'ok' : 'waiting';
  const prefix = hasDone ? '✓ ' : failedCount || projectOpen ? '✗ ' : '';
  return {tone, text: prefix + parts.join(' · ')};
}

// Cards the person has decided, and the lines that still count one as waiting.
const decidedCards = new Set();
const waitingLines = new Set();
let listening = false;

function paintReceipt(line, events) {
  const summary = actionReceiptSummary(events.filter(event => !decidedCards.has(event?.confirmation?.id)));
  line.hidden = !summary;
  line.className = `myai-action-receipt is-${summary?.tone || 'ok'}`;
  line.textContent = summary?.text || '';
}

export function actionReceiptElement(events) {
  if (!actionReceiptSummary(events)) return null;
  const line = document.createElement('p');
  line.setAttribute('role', 'status');
  paintReceipt(line, events);
  if (events.some(event => event?.confirmation?.id)) {
    waitingLines.add({line, events});
    if (!listening && document.addEventListener) {
      listening = true;
      // Sent by a card once it is decided, by a click now or earlier (``myaiChatConfirmations.js``).
      document.addEventListener('myai:question-answered', event => {
        decidedCards.add(event.detail.id);
        for (const entry of waitingLines) {
          if (entry.line.isConnected === false) waitingLines.delete(entry);
          else paintReceipt(entry.line, entry.events);
        }
      });
    }
  }
  return line;
}

const PROBLEM_LIMIT = 3;

// One note under the answer for everything that failed or is not set up, with one next step and at most one
// button. The receipt line above counts; this note names the reasons.
export function stepProblemsElement(events) {
  // Befehle des Projekts: nur, was am Ende der Antwort offen bleibt, einmal, mit dem Grund (``myaiProjectSteps.js``).
  const failed = visibleFailures(events);
  const open = openLines(events);
  if (!failed.length && !open.length) return null;
  const problems = [];
  const seen = new Set();
  for (const event of failed) {
    const problem = stepProblem(event);
    const key = problem.label + '\n' + problem.reason;
    if (seen.has(key)) continue;
    seen.add(key);
    problems.push(problem);
  }
  const box = document.createElement('div');
  box.className = 'myai-step-problems';
  box.setAttribute('role', 'note');
  const card = document.createElement('div');
  card.className = 'myai-step-problem' + (!open.length && problems.every(problem => problem.missing) ? ' is-hint' : '');
  const entry = (title, ...lines) => {
    const item = document.createElement('div');
    item.className = 'myai-step-problem-entry';
    const heading = document.createElement('strong');
    heading.textContent = title;
    item.append(heading);
    for (const line of lines) {
      const reason = document.createElement('p');
      reason.textContent = line;
      item.append(reason);
    }
    card.append(item);
    return item;
  };
  if (open.length) entry('Projekt: Nicht alles ist eingetragen.', ...open).dataset.projectOpen = '';
  for (const problem of problems.slice(0, PROBLEM_LIMIT)) {
    entry(problem.missing ? 'Die Websuche ist noch nicht eingerichtet.' : `${problem.label}: Das hat nicht geklappt.`, problem.reason);
  }
  const more = problems.length - PROBLEM_LIMIT;
  if (more > 0) {
    const rest = document.createElement('p');
    rest.textContent = more === 1 ? 'Und 1 weiteres Problem.' : `Und ${more} weitere Probleme.`;
    card.append(rest);
  }
  // One way forward: the first problem a setting can fix, else the plain retry.
  const fixable = problems.find(problem => problem.setting && typeof window.__myaiStepSettings?.[problem.setting.target] === 'function');
  const lead = fixable || problems.find(problem => problem.setting) || problems[0];
  if (lead) {
    const next = document.createElement('p');
    next.className = 'myai-step-problem-next';
    next.textContent = lead.next;
    card.append(next);
  }
  if (fixable) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn-secondary myai-step-problem-action';
    button.dataset.setting = fixable.setting.target;
    button.textContent = fixable.setting.label;
    button.addEventListener('click', () => window.__myaiStepSettings[fixable.setting.target]());
    card.append(button);
  }
  box.append(card);
  return box;
}
