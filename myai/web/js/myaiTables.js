// Tabellen als Grundfunktion von MyAI: eine CSV- oder Excel-Datei eines Projekts öffnet sich als Tabelle, MyAI sagt, wie
// es sie versteht, rechnet eine Auswertung und lässt sie eingrenzen, behalten, auf die Pinnwand legen und herunterladen.
// Die Seite rechnet nichts: alles geht über dieselben geprüften Befehle wie im Chat (``/api/myai/tables/projects/<id>/commands``).
// Dieses Modul ist die Anbindung: Befehle, Vorgänge (Öffnen, Hochladen, Herunterladen), der Reiter „Tabellen“, die Kachel einer
// behaltenen Ansicht, der Knopf unter einer Chat-Antwort. Gezeichnet wird in myaiTablesTab.js und seinen Modulen.

import { ansicht, ausChat, dateienOeffnen } from './myaiTablesTab.js?v=20261219v4';
import { kachel as kachelBauen } from './myaiTablesTile.js?v=20261219v4';
import { dokument } from './myaiTablesAnswer.js?v=20261221v1';

const ROOT = '/api/myai/tables/projects';
const base = projectId => `${ROOT}/${encodeURIComponent(projectId)}`;
const PROJECT_ID = /^[A-Za-z0-9_-]{1,64}$/;
const VIEW_TILE = /^(?:[0-9a-f]{8}|alle)$/;
const JOB_POLL_MS = 500;
const TABLE_FILE_LIMIT = 64 * 1024 * 1024;

export const isTableFile = name => /\.(csv|xlsx)$/iu.test(String(name || ''));
export const JOB_CANCELLED = 'Abgebrochen. Es wurde nichts übernommen.';

function ensureStyles() {
  if (typeof document === 'undefined' || !document.head) return;
  const href = '/static/css/tables.css?v=20261219v5';
  if (document.head.querySelector(`link[data-tables-css="${href}"]`)) return;
  const link = document.createElement('link');
  link.rel = 'stylesheet';
  link.href = href;
  link.dataset.tablesCss = href;
  document.head.append(link);
}

// A refusal keeps its HTTP status (404: the table is gone, 409: changed meanwhile) and, while a table is being prepared
// again, the work it waits for (``preparing``), so that a page can tell these apart without the wording.
export function refused(response, result, fallback) {
  const error = new Error(typeof result.detail === 'string' ? result.detail : fallback);
  error.status = response.status;
  const missing = response.headers?.get?.('X-Myai-Missing');
  if (missing) error.missing = missing;
  if (result.preparing !== undefined) error.preparing = result.preparing;
  return error;
}

/** The same checked command as the chat; the tiles that show tables draw again after a change. */
export async function run(projectId, command, input = {}) {
  const response = await fetch(`${base(projectId)}/commands/${encodeURIComponent(command)}`, {method: 'POST',
    credentials: 'same-origin', cache: 'no-store', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({input})});
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw refused(response, result, 'Das hat gerade nicht geklappt.');
  if (result.changed) window.dispatchEvent(new CustomEvent('myai:tables-changed', {detail: {projectId}}));
  return result.output;
}

const pause = (ms, signal) => new Promise(resolve => {
  const timer = setTimeout(resolve, ms);
  signal?.addEventListener('abort', () => { clearTimeout(timer); resolve(); }, {once: true});
});

const filesChanged = project => window.dispatchEvent(new CustomEvent('myai:project-files-changed', {detail: {project}}));
// Projects whose files are being opened from „Dateien“ ({count, failed}): „Dateien“ loads again (and MyAI follows a
// moved file) only when every page has asked where its file is, or it would offer no way to it.
const opening = new Map();

/** A table job (opening a file, building it anew, working out how it is read), asked every half second. ``onProgress``
 * hears {state, kind, name, rows}; ``signal`` (AbortController) cancels it on the server. Resolves with the finished job;
 * rejects with the job's sentence (``cancelled`` true when it was called off). */
export async function followTable(projectId, job, {onProgress, signal} = {}) {
  const path = `${base(projectId)}/tables/imports/${encodeURIComponent(job.job)}`;
  let current = job;
  for (;;) {
    if (signal?.aborted && !['done', 'failed', 'cancelled'].includes(current.state)) {
      const response = await fetch(path, {method: 'DELETE', credentials: 'same-origin', cache: 'no-store'});
      current = await response.json().catch(() => current);
    }
    onProgress?.(current);
    if (current.state === 'done') return current;
    if (current.state === 'failed' || current.state === 'cancelled') {
      const error = new Error(current.message || 'Die Tabelle ließ sich nicht öffnen.');
      error.cancelled = current.state === 'cancelled';
      error.status = current.status;
      throw error;
    }
    await pause(JOB_POLL_MS, signal);
    const response = await fetch(path, {credentials: 'same-origin', cache: 'no-store'});
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Die Tabelle ließ sich nicht öffnen.');
    current = result;
  }
}

/** A CSV or Excel file into the project's table directory. The body is the file itself; ``onProgress`` hears
 * {state: 'uploading', sent, total}, ``signal`` stops it. ``revision``: „Datei zuordnen“ takes only exactly this file.
 * Resolves with {upload, name, size, large}. */
export function importTable(projectId, file, {onProgress, signal, revision} = {}) {
  const path = `${base(projectId)}/table-files?name=${encodeURIComponent(file.name)}`
    + (revision ? `&revision=${encodeURIComponent(revision)}` : '');
  if (file.size > TABLE_FILE_LIMIT) {
    return Promise.reject(new Error('Diese Datei ist größer als 64 MB. So große Tabellen lassen sich noch nicht öffnen.'));
  }
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    const stopped = () => {
      const error = new Error(JOB_CANCELLED);
      error.cancelled = true;
      reject(error);
    };
    if (signal?.aborted) { stopped(); return; }
    request.open('POST', path);
    request.withCredentials = true;
    request.responseType = 'json';
    request.upload.onprogress = event => onProgress?.({state: 'uploading', sent: event.loaded, total: event.total || file.size});
    request.onload = () => {
      const result = request.response || {};
      if (request.status >= 200 && request.status < 300) {
        filesChanged(projectId);
        resolve(result);
      } else reject(new Error(typeof result.detail === 'string' ? result.detail : 'Die Datei ließ sich nicht hochladen.'));
    };
    request.onerror = () => reject(new Error('Die Datei ließ sich nicht hochladen. Bitte noch einmal versuchen.'));
    request.onabort = stopped;
    signal?.addEventListener('abort', () => request.abort(), {once: true});
    onProgress?.({state: 'uploading', sent: 0, total: file.size});
    request.send(file);
  });
}

/** Opens an uploaded file of the project as a table: {table: {access, name, sheet, …}, rows} or {sheets: [names]}. */
export async function openTable(projectId, upload, sheet, options = {}) {
  const body = {upload: String(upload ?? ''), ...(Number.isInteger(sheet) ? {sheet} : {})};
  const response = await fetch(`${base(projectId)}/tables/imports`, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const job = await response.json().catch(() => ({}));
  if (!response.ok) throw refused(response, job, 'Die Tabelle ließ sich nicht öffnen.');
  const done = await followTable(projectId, job, options).catch(error => {
    // The file may have gone from the MyAI folder meanwhile; „Dateien“ shows its state anew.
    if (!error.cancelled) {
      const busy = opening.get(projectId);
      if (busy) busy.failed = true;
      else filesChanged(projectId);
    }
    throw error;
  });
  return {...done.result, rows: done.rows};
}

/** A download job of a command (``herunterladen``) followed and its file saved where MyAI puts every file. Resolves with
 * the file's name; a failed download rejects with ``said`` true (the message was shown). */
export async function saveExport(projectId, job, options = {}) {
  const done = await followTable(projectId, job, options);
  const path = `${base(projectId)}/tables/imports/${encodeURIComponent(job.job)}/file`;
  const {saveUrl} = await import('./myaiDownload.js?v=20261223v51');
  try {
    return await saveUrl(path, done.file);
  } catch (error) {
    error.said = true;
    throw error;
  }
}

// ---------------------------------------------------------------- Titel der Reiter

const titles = new Map();
/** What the project's table tab shows (the open file's name; a kept view's title); '' for „Tabellen“. */
export const tableTitle = (projectId, tile = '') => titles.get(`${projectId}\n${tile || ''}`) || '';

function setTitle(projectId, text, tile = '') {
  const key = `${projectId}\n${tile || ''}`;
  const title = String(text || '').trim().slice(0, 120);
  if ((titles.get(key) || '') === title) return;
  if (title) titles.set(key, title); else titles.delete(key);
  for (const heading of document.querySelectorAll('[data-table-heading]')) {
    if (heading.dataset.projectId !== projectId || (heading.dataset.tile || '') !== (tile || '')) continue;
    const h1 = heading.querySelector('h1');
    if (h1) h1.textContent = title || 'Tabellen';
  }
  window.dispatchEvent(new CustomEvent('myai:tables-title', {detail: {projectId}}));
}

// ---------------------------------------------------------------- Die Anbindung für die Module

async function openProject(projectId) {
  const home = await import('./myaiChatHome.js?v=20261224v56');
  const project = await home.findProject({id: projectId});
  if (!project) throw new Error('Dieses Projekt gibt es nicht mehr.');
  await home.showProject(project);
  return project;
}

/** Opens the project and in it its table tab (``tile``: a kept view's eight digits, „alle“ for all views, '' for the open
 * table). Another tile is a page of the project's add-on and opens there. */
export async function openTab(projectId, {tile = ''} = {}) {
  const project = await openProject(projectId);
  const tab = typeof tile === 'string' ? tile : '';
  if (tab && !VIEW_TILE.test(tab)) {
    window.myaiTabs?.openExtension(project.area, tab);
    return;
  }
  window.myaiTabs?.openTables(tab);
}

async function notify(text, undo, duration) {
  const ui = await import('./ui.js?v=20261223v51');
  if (typeof undo === 'function') ui.showUndoToast(String(text), undo, duration ? {duration} : {});
  else ui.showToast(String(text));
}

/** What the table modules get as ``host``: the same small set of MyAI's own helpers for every table page. */
export const host = Object.freeze({
  run,
  openTable,
  importTable,
  followTable,
  saveExport,
  openTab,
  notify: (text, {undo} = {}) => void notify(text, undo),
  async prompt(text, options = {}) {
    const ui = await import('./ui.js?v=20261223v51');
    return ui.styledPrompt(String(text), options);
  },
  async confirm(text, {title = '', confirmText = 'OK', danger = false} = {}) {
    const ui = await import('./ui.js?v=20261223v51');
    return await ui.styledConfirm(String(text), {title: String(title), confirmText: String(confirmText),
      cancelText: 'Abbrechen', danger: Boolean(danger)}) === true;
  },
  menu(anchor, choices, options = {}) {
    void import('./myaiDownload.js?v=20261223v51').then(({choiceMenu}) => choiceMenu(anchor, choices, options));
  },
  async chart(element, data, {pick, head = false} = {}) {
    const {zeichnen} = await import('./myaiChart.js?v=20261222v2');
    return zeichnen(element, data, {antippen: pick, kopf: head});
  },
  async saveImage(content, name) {
    const [{bildBlob}, {downloadName, saveFile}] = await Promise.all([
      import('./myaiChart.js?v=20261222v2'), import('./myaiDownload.js?v=20261223v51')]);
    return saveFile(await bildBlob(content), downloadName(name, 'Grafik'));
  },
  async startChat(projectId, text = '', options = {}) {
    await window.myaiProjectPlace?.newChatFor?.(projectId, text, options);
  },
  async createDocument(projectId, content) {
    return (await import('./myaiExtensions.js')).createDocument(projectId, content);
  },
  async documents(projectId) {
    return (await import('./myaiExtensions.js')).projectDocuments(projectId);
  },
});

// ---------------------------------------------------------------- Ein Platz für eine Seite der Tabellen

const message = text => {
  const status = document.createElement('p');
  status.className = 'myai-board-empty';
  status.setAttribute('role', 'status');
  status.textContent = text;
  return status;
};

// A part drawn anew while the person tapped or typed in it would throw that away (the tap acts on what is about to go).
// Then the new drawing is left out and the part is drawn once more when the commands started from it are done.
function settle(box) {
  setTimeout(() => {
    if (!box.tableAgain || box.tableBusy) return;
    box.tableAgain = false;
    void draw(box);
  }, 0);
}

const tracked = (box, work) => {
  box.tableBusy += 1;
  return work().finally(() => {
    box.tableBusy -= 1;
    settle(box);
  });
};

async function draw(box) {
  const {tablePart: part, projectId, tile = ''} = box.dataset;
  const turn = (box.tableTurn || 0) + 1;
  box.tableTurn = turn;
  const touched = box.tableTouched;
  const element = document.createElement('div');
  let stand = '';
  const context = {element, project: projectId, tile, focus: '',
    run: (command, input) => tracked(box, () => run(projectId, command, input)),
    openTab: (target, {tile: own = ''} = {}) => openTab(target, {tile: own}),
    stand: value => { stand = value; },
    title: text => {
      if (part === 'view') setTitle(projectId, text, tile);
      else {
        box.dataset.tileTitle = String(text || '').trim().slice(0, 120);
        box.dispatchEvent(new CustomEvent('myai:tile-title', {bubbles: true, detail: box.dataset.tileTitle}));
      }
    }};
  try {
    if (part === 'view') await ansicht(host, context);
    else await kachelBauen(host, context);
    if (box.tableTurn !== turn) return;
    if (box.tableTouched !== touched && box.isConnected) {
      box.tableAgain = true;
      settle(box);
      return;
    }
    const footer = document.createElement('p');
    footer.className = 'myai-board-stand';
    footer.textContent = part === 'tile' && stand ? (await import('./myaiExtensions.js')).standText(stand) : '';
    box.replaceChildren(...element.childNodes, ...(footer.textContent ? [footer] : []));
  } catch (error) {
    if (box.tableTurn === turn) box.replaceChildren(message(error?.message || 'Lässt sich gerade nicht anzeigen.'));
  }
}

/** A place for the table tab of a project (``part`` ``view``; ``tile`` a kept view, „alle“ or '') or for the tile of a kept
 * view on its board (``part`` ``tile``). It draws again when the project's tables change. */
export function tablePart(projectId, part, tile = '') {
  ensureStyles();
  const box = document.createElement('div');
  box.className = 'myai-package-part';
  box.dataset.tablePart = part;
  box.dataset.projectId = projectId;
  if (tile) box.dataset.tile = tile;
  for (const type of ['pointerdown', 'keydown']) box.addEventListener(type, () => { box.tableTouched += 1; }, true);
  Object.assign(box, {tableTouched: 0, tableBusy: 0, tableAgain: false});
  box.append(message('Wird geladen …'));
  void draw(box);
  return box;
}

if (typeof window !== 'undefined') {
  window.addEventListener('myai:tables-changed', event => {
    for (const box of document.querySelectorAll('[data-table-part]')) {
      if (!event.detail?.projectId || box.dataset.projectId === event.detail.projectId) void draw(box);
    }
  });
}

/** A table of a project inside the page of an add-on (its own „Zahlen“): the same tab, drawn with MyAI's own commands. */
export function showInPage({element, project, title, tile = '', commands}) {
  ensureStyles();
  const own = (command, input) => (commands?.[command] ? commands[command](input) : run(project, command, input));
  return ansicht(host, {element, project, title, tile, run: own});
}

/** Files the person chose on this device ({datei, name}) opened as tables in the project: uploaded first, then shown. */
export function openFiles(projectId, files) {
  ensureStyles();
  return dateienOeffnen(host, projectId, files);
}

/** A table the add-on's page wants shown from a state of the chat button (e.g. a trend file): opens its tab. */
export const showTable = (projectId, state) => { ensureStyles(); return ausChat(host, projectId, state); };

// ---------------------------------------------------------------- Dateien, Chat, Dokumente

/** A CSV or Excel file of a project opens as a table (true); every other file keeps its way. */
export async function openTableFile(project, file) {
  const table = file?.kind === 'table' || (file?.kind === 'file' && isTableFile(file.title));
  if (!table || !project?.id) return false;
  ensureStyles();
  const busy = opening.get(project.id) || {count: 0, failed: false};
  busy.count += 1;
  opening.set(project.id, busy);
  try {
    await dateienOeffnen(host, project.id, [{id: file.upload, name: file.title, state: file.state || 'here', note: file.note || ''}]);
  } finally {
    busy.count -= 1;
    if (!busy.count) {
      opening.delete(project.id);
      if (busy.failed) filesChanged(project.id);
    }
  }
  return true;
}

/** Under a chat answer about a table: the button („Tabelle öffnen“, „Ansicht öffnen“) opens the table with exactly the
 * answer and marks from the chat, or the tab of the kept view. */
export function mountTableCards(wrap, toolEvents, {isActive = () => true, notifyError} = {}) {
  for (const event of toolEvents || []) {
    const card = event?.exit_code === 0 ? event.chat_cards : null;
    if (card?.kind !== 'table_view' || typeof card.project !== 'string' || !PROJECT_ID.test(card.project)
      || typeof card.label !== 'string' || !card.label.trim() || !card.state || typeof card.state !== 'object') continue;
    const box = document.createElement('p');
    box.className = 'myai-package-view-card';
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'myai-project-btn';
    button.textContent = card.label.slice(0, 40);
    button.dataset.tableCard = '';
    button.addEventListener('click', async () => {
      if (!isActive()) return;
      button.disabled = true;
      try {
        ensureStyles();
        const tile = await ausChat(host, card.project, card.state);
        if (typeof tile === 'string' && tile) await openTab(card.project, {tile});
      } catch (error) {
        (notifyError || (text => notify(text)))(error.message);
      } finally {
        button.disabled = false;
      }
    });
    box.append(button);
    wrap.append(box);
  }
}

/** The address that leads from a document back to a kept view: the project and the view's eight digits. */
export const viewLink = (projectId, kachel) => `#ansicht-${projectId}-${kachel}`;

/** „Diese Stelle aktualisieren“: the place of one kept view made anew, in the form ``createDocument`` takes. */
export async function stelle(projectId, kachel) {
  const gelesen = await run(projectId, 'ansicht', {kachel});
  if (!gelesen.ergebnis) throw new Error('Diese Ansicht hat noch keine Zahl.');
  return dokument(gelesen.ergebnis, {titel: gelesen.ansicht.titel, kachel});
}
