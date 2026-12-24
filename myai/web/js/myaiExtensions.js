// Only display the signed descriptions returned for this person. All actions run on the server.
// Packages can bring their own page part (start module): MyAI loads it from the verified bytes it
// serves and hands it the small host interface below. Pinnwand, Reiter and Seitenleiste stay MyAI's own.
import {changeDocument} from './documentChange.js';
import * as tables from './myaiTables.js?v=20261224v56';
import {parseAnker} from './documentBelege.js';
import {ersetzeStelle} from './documentForm.js';

const root = '/api/myai/extensions';
let catalog = [];
let generation = 0;
export const extensions = () => catalog;
export const areaName = item => item.area.name;
// 14a: what a package's tab in one project shows (``title`` in its view, e.g. the open table's file name); '' for
// its area's name. Tab and heading follow it.
// 14c: a kept view's own tab (``tile``) has its own title.
const viewTitles = new Map();
export const viewTitle = (id, projectId, tile = '') => viewTitles.get(`${id}\n${projectId}\n${tile || ''}`) || '';
function setViewTitle(id, projectId, text, tile = '') {
  const key = `${id}\n${projectId}\n${tile || ''}`;
  const title = String(text || '').trim().slice(0, 120);
  if ((viewTitles.get(key) || '') === title) return;
  if (title) viewTitles.set(key, title); else viewTitles.delete(key);
  const item = catalog.find(entry => entry.id === id);
  for (const heading of document.querySelectorAll('[data-extension-heading]')) {
    if (heading.dataset.extensionHeading !== id || heading.dataset.projectId !== projectId
      || (heading.dataset.tile || '') !== (tile || '')) continue;
    const h1 = heading.querySelector('h1');
    if (h1) h1.textContent = title || heading.dataset.pageName || (item ? areaName(item) : h1.textContent);
    heading.classList.toggle('is-page-name', Boolean(h1) && h1.textContent === heading.dataset.pageName);
  }
  window.dispatchEvent(new CustomEvent('myai:extension-title', {detail: {id, projectId}}));
}
// Only the package of a Vorhaben contributes tiles and a tab.
export const extensionsFor = project => catalog.filter(item => item.id === project?.area);
// The package whose area a Vorhaben belongs to, while it is installed.
export const areaOf = project => (project?.area ? catalog.find(item => item.id === project.area) : undefined);

async function request(path, body) {
  const response = await fetch(root + path, {credentials: 'same-origin', cache: 'no-store',
    ...(body ? {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {})});
  if (!response.ok) throw new Error('Zugriff nicht möglich. Prüfe deine Verbindungen.');
  return response.json();
}

export async function refreshExtensions() {
  const turn = ++generation;
  let items = [];
  try { items = (await request('')).items; } catch { /* No stale controls after logout or loss of access. */ }
  if (turn !== generation) return;
  if (JSON.stringify(items) === JSON.stringify(catalog)) return;
  catalog = items;
  showConnections();
  startPages();
  showAreas();
  window.dispatchEvent(new Event('myai:extensions-changed'));
}

// What a permission really allows, in the words of the page: the grant covers reading and the package's own changes,
// by click and when the person asks in the chat (P/extensions.py checks it per version for every command).
export function accessText(item) {
  const area = item.area.name;
  return `${area} darf Vorhaben in diesem Bereich anlegen und umbenennen sowie deine Angaben dort anzeigen, speichern und ändern. `
    + 'Das gilt auch für Aufträge im Chat.'
    + (item.tables ? ' Außerdem darf es CSV- und Excel-Dateien lesen, die du in einem Vorhaben als Tabelle öffnest, und sich merken, wie sie zu lesen sind.' : '');
}

const WITHDRAW = 'Du kannst das jederzeit in den Einstellungen unter Verbindungen wieder entziehen.';
// The one question before an add-on is installed: the same words as for allowing it later.
export const accessQuestion = item => `${accessText(item)} ${WITHDRAW}`;
const actionNames = item => item.commands?.map(command => command.name).join(', ') || '';

// Allowing asks once with the exact scope (AGENTS „Oberfläche“ 7: Freigaben), withdrawing works at once.
// ``shown``: the person just read that scope in the place itself (``locked``), so nothing asks a second time.
export async function setAccess(item, granted, {shown = false} = {}) {
  if (granted && !shown) {
    const ui = await import('./ui.js?v=20261223v51');
    const name = item.area.name;
    const actions = actionNames(item);
    const ok = await ui.styledConfirm(accessQuestion(item),
      {title: `${name} erlauben?`, confirmText: 'Erlauben',
        more: actions ? {label: 'Alle Aktionen', text: actions} : null});
    if (!ok) return false;
  }
  await request('/' + encodeURIComponent(item.id) + '/grant', {version: item.version, granted});
  await refreshExtensions();
  return true;
}

async function allowHere(item, button, status) {
  button.disabled = true;
  try { await setAccess(item, true, {shown: true}); }
  catch (error) { if (status) status.textContent = error.message; else void notifyError(error.message); }
  finally { button.disabled = false; }
}

function showConnections() {
  const list = document.getElementById('myai-connections');
  if (!list) return;
  list.querySelectorAll('[data-extension-connection]').forEach(row => row.remove());
  for (const item of catalog) {
    const row = document.createElement('li');
    row.className = 'myai-connection';
    row.id = 'myai-extension-' + item.id;
    row.dataset.extensionConnection = item.id;
    const info = document.createElement('div');
    info.className = 'myai-connection-text';
    const title = document.createElement('strong');
    title.textContent = item.connections[0] || areaName(item);
    const text = document.createElement('small');
    text.textContent = accessText(item);
    info.append(title, text);
    const state = document.createElement('span');
    state.className = 'myai-connection-state';
    state.setAttribute('role', 'status');
    state.dataset.state = item.granted ? 'ok' : 'none';
    state.textContent = item.granted ? 'Erlaubt' : 'Nicht erlaubt';
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'myai-connection-action';
    button.textContent = item.granted ? 'Erlaubnis entziehen' : 'Erlauben';
    button.addEventListener('click', async () => {
      button.disabled = true;
      try { await setAccess(item, !item.granted); }
      catch (error) { state.textContent = error.message; }
      finally { button.disabled = false; }
    });
    row.append(info, state, button);
    list.append(row);
  }
}

export function initExtensions() {
  window.addEventListener('myai:extension-values', event => redrawParts(event.detail));
  // A change of a table draws the add-on's page anew where the page shows the table of its Vorhaben (``tableView``).
  window.addEventListener('myai:tables-changed', event => {
    for (const key of [...tableViews]) {
      const [id, projectId] = key.split('|');
      const shown = [...document.querySelectorAll('[data-package-part]')].some(box => box.dataset.packagePart === id && box.dataset.projectId === projectId);
      if (!shown) tableViews.delete(key);
      else if (event.detail?.projectId === projectId) window.dispatchEvent(new CustomEvent('myai:extension-values', {detail: {id, projectId}}));
    }
  });
  window.addEventListener('myai:reply-finished', () => {
    if (pages.size) redrawParts();
  });
  window.addEventListener('focus', () => { if (catalog.length) void refreshExtensions(); });
  void refreshExtensions();
}

// ---------------------------------------------------------------- Contract 2: the package's own page part

// id → {item, tiles, view, area, ready}: one record per started package. A new catalog starts every page part
// again with a new host; the old host refuses everything from then on (update, removal, withdrawn access).
const pages = new Map();
// The pages of add-ons that show the table of their Vorhaben (``tableView``): "<add-on>|<project>".
const tableViews = new Set();
const live = record => pages.get(record.item.id) === record && catalog.includes(record.item);
const gone = () => new Error('Dieses Paket wurde geändert. Bitte öffne die Ansicht neu.');
export const hasStart = id => Boolean(pages.get(id)?.start);
export const hasView = id => Boolean(pages.get(id)?.view);

// The fixed pages of a package in its Vorhaben („Website“, „Zahlen“ …): always in the list of pages (myaiProjectPlace.js) and
// behind „+“ (myaiTabs.js). The package names them, MyAI draws the list and its signs.
const PAGE_ICONS = {
  overview: '<rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/><rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/>',
  globe: '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c5 5 5 12 0 17c-5-5-5-12 0-17"/>',
  shop: '<path d="M4 20V9l8-5 8 5v11zM9 20v-6h6v6"/>',
  creator: '<rect x="3" y="5" width="18" height="14" rx="4"/><path d="m10 9 5 3-5 3z"/>',
  people: '<circle cx="9" cy="8" r="3.5"/><path d="M3 20c0-4 2.7-6 6-6s6 2 6 6M15.5 5a3.5 3.5 0 0 1 0 6.5M17.5 14.5c2.2.8 3.5 2.8 3.5 5.5"/>',
  bars: '<path d="M5 20v-7M12 20V5M19 20v-11"/>',
  trend: '<path d="m3 17 6-6 4 4 8-9M15 6h6v6"/>',
  target: '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="4"/><path d="M12 12h.01"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/>',
  card: '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="8.5" cy="11" r="2"/><path d="M5.5 16c.7-1.6 5.3-1.6 6 0M14.5 10h4M14.5 14h4"/>',
  horn: '<path d="M4 10v4h3l8 4V6l-8 4zM18.5 9.5a4 4 0 0 1 0 5M7 14l1 5h2l-.7-4"/>',
  quote: '<path d="M4 5h16v11H10l-4 4v-4H4zM8 9h8M8 12.5h5"/>',
  pen: '<path d="M4 20l1-4L16 5l3 3L8 19zM14 7l3 3"/>',
  plug: '<path d="M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0zM12 17v4"/>',
  folder: '<path d="M3 6h6l2 2h10v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  book: '<path d="M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2Z"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  minus: '<path d="M5 12h14"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M5 19l2-2M17 7l2-2"/>',
  star: '<path d="m12 3.5 2.6 5.3 5.9.9-4.3 4.1 1 5.8-5.2-2.8-5.2 2.8 1-5.8-4.3-4.1 5.9-.9z"/>',
};
export const pageIcon = name => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${PAGE_ICONS[name]}</svg>`;
export const pagesOf = id => pages.get(id)?.pages || [];
/** The page a tile belongs to: itself, a part of it (a part is named by the package) or, for a kept view, the page with the views. */
export const pageOf = (id, tile = '') => pagesOf(id).find(page => page.tile === tile || page.parts.includes(tile))
  || (/^[0-9a-f]{8}$/.test(tile) ? pagesOf(id).find(page => page.views) : undefined);

// Pages a person took out of the list of a Vorhaben: project id → their keys (a page's tile; MyAI's own as „myai:files“). The
// project carries them (``hidden_pages``); nothing else of a hidden page changes.
const hiddenIn = new Map();
export const hiddenPages = projectId => hiddenIn.get(projectId) || [];
/** Remembers what the project carries; true when it differs from before. */
export function keepHiddenPages(project) {
  const now = [...(project?.hidden_pages || [])];
  const before = hiddenPages(project?.id);
  if (now.length === before.length && now.every(page => before.includes(page))) return false;
  hiddenIn.set(project.id, now);
  return true;
}
/** Whether a tile of the pinboard belongs to a hidden page: the tiles a package names for its page, „Dateien“ for MyAI's. */
export function tileHidden(project, kind) {
  const hidden = hiddenPages(project?.id);
  if (!hidden.length) return false;
  if (kind === 'files') return hidden.includes('myai:files');
  return pagesOf(project.area).some(page => hidden.includes(page.tile) && page.tiles.some(tile => kind === `package:${project.area}:${tile}`));
}

function setPages(record, list) {
  const word = value => typeof value === 'string' && /^(?:|[a-z]{3,20})$/.test(value);
  // Höchstens 16 Seiten: so viele bleiben in der Leiste überschaubar.
  if (!Array.isArray(list) || !list.length || list.length > 16 || !list.every(page => word(page?.tile) && (page.parts || []).every(word)
    && typeof page.name === 'string' && page.name.trim() && page.name.length <= 24 && Object.hasOwn(PAGE_ICONS, page.icon)
    && (page.tiles || []).every(tile => record.item.tiles.some(own => own.id === tile))
    && (page.group === undefined || (typeof page.group === 'string' && page.group.length <= 24)))) {
    throw new TypeError('seiten');
  }
  record.pages = list.map(page => Object.freeze({tile: page.tile, name: page.name.trim(), icon: page.icon, group: (page.group || '').trim(), parts: [...(page.parts || [])],
    tiles: [...(page.tiles || [])],
    words: String(page.words || ''), views: page.views === true, sources: page.sources === true,
    count: typeof page.count === 'function' ? page.count : null}));
  window.dispatchEvent(new CustomEvent('myai:extension-pages', {detail: {id: record.item.id}}));
}

function startPages() {
  pages.clear();
  for (const item of catalog) {
    if (!item.web || !item.granted) continue;
    const record = {item, tiles: new Map(), view: null, start: null, area: null, pages: []};
    pages.set(item.id, record);
    record.ready = import(item.web).then(module => {
      const start = module.default || module.start;
      if (typeof start !== 'function') throw new Error('start');
      return start(hostFor(record));
    }).then(() => true, () => false);
  }
}

async function runCommand(record, projectId, command, input = {}) {
  if (!live(record)) throw gone();
  const {item} = record;
  const path = `${root}/${encodeURIComponent(item.id)}/projects/${encodeURIComponent(projectId)}/commands/${encodeURIComponent(command)}`;
  const response = await fetch(path, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify({version: item.version, input})});
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw tables.refused(response, result, 'Das hat gerade nicht geklappt.');
  if (!live(record)) throw gone();
  if (result.changed) window.dispatchEvent(new CustomEvent('myai:extension-values', {detail: {id: item.id, projectId}}));
  return result.output;
}

// One step of one of the package's runs (``runs`` in the contract, myai/package_runs.py): MyAI checks the person, the
// permission, the version and the input, supervises a long step and answers ``stand`` and ``abbrechen`` itself. ``projectId``
// null: a step that belongs to no Vorhaben. A refusal carries ``status`` and, when something is not set up, ``missing``;
// ``changed``: the step stored something, so the tiles of the Vorhaben draw again.
async function runStep(record, projectId, run, step, input = {}, {changed = false, fallback = 'Das hat gerade nicht geklappt.'} = {}) {
  if (!live(record)) throw gone();
  const {item} = record;
  const project = projectId === null ? '' : `/projects/${encodeURIComponent(projectId)}`;
  const path = `${root}/${encodeURIComponent(item.id)}${project}/runs/${encodeURIComponent(run)}/${encodeURIComponent(step)}`;
  const response = await fetch(path, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify({version: item.version, input})});
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw tables.refused(response, result, fallback);
  if (!live(record)) throw gone();
  if (changed) {
    catalogReason.delete(item.id);  // what was refused before works again
    window.dispatchEvent(new CustomEvent('myai:extension-values', {detail: {id: item.id, projectId}}));
  }
  return result;
}

// ---------------------------------------------------------------- Contract 2: the Vorhaben of the package's area

async function areaRequest(item, path = '', options = {}) {
  const response = await fetch(`${root}/${encodeURIComponent(item.id)}/area/projects${path}`, {
    credentials: 'same-origin', cache: 'no-store', ...options,
    ...(options.body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(options.body)} : {}),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Das hat gerade nicht geklappt.');
  return result;
}

async function areaProjects(record) {
  const {projects} = await areaRequest(record.item);
  return projects;
}

function areaChanged(record) {
  redrawParts({id: record.item.id});
  window.dispatchEvent(new CustomEvent('myai:projects-updated', {detail: {area: record.item.id}}));
}

async function addProject(record, name) {
  const project = await areaRequest(record.item, '', {method: 'POST', body: {version: record.item.version, name: String(name ?? '')}});
  areaChanged(record);
  return project;
}

async function renameProject(record, projectId, name) {
  const path = '/' + encodeURIComponent(projectId);
  const project = await areaRequest(record.item, path, {method: 'PUT', body: {version: record.item.version, name: String(name ?? '')}});
  areaChanged(record);
  return project;
}

/** The one question before a project or Vorhaben is deleted, used by its area list and its settings (myaiProjectPlace.js).
 * Deleting reaches the person's other devices with the next sync, so it asks first and names what stays and what goes. */
export async function confirmProjectDeletion(project) {
  const word = project?.area ? 'Vorhaben' : 'Projekt';
  const owner = project?.area ? areaOf(project)?.area.name : '';
  const gone = ['hochgeladene Dateien', 'Ordner', 'gesammelte Literatur',
    ...(owner ? [`alles, was ${owner} dazu gespeichert hat`] : [])];
  const ui = await import('./ui.js?v=20261223v51');
  return ui.styledConfirm(
    `${word} „${project.name}“ löschen, auch auf deinen anderen Geräten? `
    + `Chats, Dokumente und To-dos bleiben und liegen danach ohne ${word}. `
    + `Mit gelöscht werden ${gone.slice(0, -1).join(', ')} und ${gone.at(-1)}. Das lässt sich nicht rückgängig machen.`,
    {title: `${word} löschen`, confirmText: `${word} löschen`, danger: true},
  );
}

export const deletedText = project => `${project?.area ? 'Vorhaben' : 'Projekt'} „${project.name}“ gelöscht. Chats, Dokumente und To-dos sind noch da.`;

// The person's own deletion through the project's deletion path, after the same question as in the settings.
async function removeProject(record, project) {
  const {item} = record;
  const target = {...project, area: item.id};
  if (!await confirmProjectDeletion(target) || !live(record)) return false;
  const path = `${root}/${encodeURIComponent(item.id)}/area/projects/${encodeURIComponent(project.id)}?version=${item.version}`;
  try {
    const response = await fetch(path, {method: 'DELETE', credentials: 'same-origin'});
    if (!response.ok) {
      const result = await response.json().catch(() => ({}));
      throw new Error(typeof result.detail === 'string' ? result.detail : 'Das Vorhaben ließ sich nicht löschen.');
    }
  } catch (error) {
    void notifyError(error.message || 'Das Vorhaben ließ sich nicht löschen.');
    return false;
  }
  if (window.myaiProjectPlace?.project()?.id === project.id) void openArea(item.id);
  redrawParts({id: item.id});
  window.dispatchEvent(new CustomEvent('myai:projects-updated', {detail: {deleted: project.name, area: item.id}}));
  void notify(deletedText(target));
  return true;
}

// „Kopie anlegen …“ (myaiProjectCopy.js): the area's list draws again after the copy and after „Rückgängig“.
async function copyProject(record, project) {
  const {copyProject: copy} = await import('./myaiProjectCopy.js?v=20261224v56');
  return copy({...project, area: record.item.id}, {changed: () => areaChanged(record)});
}

// The area of a Vorhaben changed from outside its own page (a copy of it was made or taken back).
export function projectsChanged(area) {
  redrawParts({id: area});
  window.dispatchEvent(new CustomEvent('myai:projects-updated', {detail: {area}}));
}

// A Vorhaben opens like any project (myaiProjectPlace.js): its board, its tabs, its chats.
async function openProject(projectId) {
  const home = await import('./myaiChatHome.js?v=20261224v56');
  const project = await home.findProject({id: projectId});
  if (!project) throw new Error('Dieses Vorhaben gibt es nicht mehr.');
  await home.showProject(project);
}

// Opens the project and in it the package's own tab (myaiTabs.js), as a click on its tile does; with ``tile`` the tab
// of that kept view (14c).
async function openTab(id, projectId, tile = '') {
  await openProject(projectId);
  await pages.get(id)?.ready;
  window.myaiTabs?.openExtension(id, typeof tile === 'string' ? tile : '');
}

/** „Öffnen“ at a line of „Automationen“: the Vorhaben and in it the package's own tab. */
export const openPackageTab = (id, projectId) => openTab(id, projectId);

async function notify(text, undo, duration) {
  const ui = await import('./ui.js?v=20261223v51');
  if (typeof undo === 'function') ui.showUndoToast(String(text), undo, duration ? {duration} : {});
  else ui.showToast(String(text));
}

async function notifyError(text) {
  const ui = await import('./ui.js?v=20261223v51');
  ui.showError(String(text));
}

async function promptText(text, options = {}) {
  const ui = await import('./ui.js?v=20261223v51');
  return ui.styledPrompt(String(text), options);
}

// Paket 15: MyAI's own question before something that reaches every device („Löschen …“); true when confirmed.
async function confirmText(text, {title = '', confirmText = 'OK', danger = false} = {}) {
  const ui = await import('./ui.js?v=20261223v51');
  return await ui.styledConfirm(String(text), {title: String(title), confirmText: String(confirmText),
    cancelText: 'Abbrechen', danger: Boolean(danger)}) === true;
}

async function showMenu(anchor, choices, options = {}) {
  const {choiceMenu} = await import('./myaiDownload.js?v=20261223v51');
  choiceMenu(anchor, choices, options);
}

const MAX_PROJECT_UPLOAD = 4 * 1024 * 1024;

async function uploadProjectFiles(record, projectId, fileList) {
  if (!live(record)) throw gone();
  const all = [...(fileList || [])];
  const errors = [];
  const big = all.filter(file => file.size > MAX_PROJECT_UPLOAD);
  if (big.length) {
    errors.push(`Zu groß (höchstens 4 MB): ${big.map(file => file.name).join(', ')}`);
  }
  const files = all.filter(file => file.size <= MAX_PROJECT_UPLOAD);
  // Never pick an older file by its name: every chosen file is uploaded, and the server names its content (the same
  // bytes give the same upload). Only an upload the project already holds is not linked twice.
  const known = new Set();
  if (files.length) {
    try {
      const existing = await fetch(`/api/projects/${encodeURIComponent(projectId)}/files`, {
        credentials: 'same-origin', cache: 'no-store',
      });
      if (existing.ok) {
        const data = await existing.json().catch(() => ({}));
        for (const item of data.files || []) {
          if (item.kind === 'file' && item.upload) known.add(item.upload);
        }
      }
    } catch { /* Proceed without existing-file list if lookup fails. */ }
  }
  const added = [];
  for (const file of files) {
    if (!live(record)) break;
    try {
      const form = new FormData();
      form.append('files', file);
      form.append('chat_context', 'myai');
      const up = await fetch('/api/upload', {method: 'POST', credentials: 'same-origin', body: form});
      const upData = await up.json().catch(() => ({}));
      const id = upData.files?.[0]?.id;
      if (!up.ok || !id) {
        throw new Error(typeof upData.detail === 'string' ? upData.detail : 'Die Datei ließ sich nicht speichern.');
      }
      const name = upData.files[0].name || file.name;
      if (known.has(id)) {
        if (!added.some(entry => entry.id === id)) added.push({id, name});
        continue;
      }
      const link = await fetch(`/api/projects/${encodeURIComponent(projectId)}/sources`, {
        method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({kind: 'file', reference: id}),
      });
      const linkData = await link.json().catch(() => ({}));
      if (!link.ok) {
        throw new Error(typeof linkData.detail === 'string' ? linkData.detail : 'Die Datei ließ sich nicht ins Vorhaben legen.');
      }
      known.add(id);
      added.push({id, name});
    } catch (error) {
      errors.push(`${file.name}: ${error.message}`);
    }
  }
  if (added.length) {
    window.dispatchEvent(new CustomEvent('myai:project-files-changed', {detail: {project: projectId}}));
  }
  if (errors.length) await notifyError(errors.join(' ')).catch(() => {});
  if (!live(record) && !added.length) throw gone();
  return added;
}

// Paket 16b (Auftritte): a picture the person chose is kept as a file of one of the package's own Vorhaben. It is checked
// by its content (PNG, JPEG, WebP, GIF), made smaller if big, cleaned by MyAI (no place data, nothing hidden after the
// picture) and must stay under the 4 MB of project files. The package only ever gets its id; it shows the picture as an
// <img> of /api/upload/<id>, never as a link or a download, and nothing of it goes to a document, an export or the chat.
const PICTURE_ID = /^[0-9a-f]{32}\.[a-z0-9]{2,5}$/;
const TOO_BIG_PROJECT_PICTURE = 'Das Bild ist größer als 4 MB.';

async function ownVorhaben(record, projectId) {
  if (!PROJECT_ID.test(String(projectId))) throw new TypeError('projekt');
  if (!(await areaProjects(record)).some(item => item.id === projectId)) {
    throw new Error('Dieses Vorhaben gehört nicht zu diesem Bereich.');
  }
}

async function storeImage(record, projectId, file, name) {
  if (!live(record)) throw gone();
  await ownVorhaben(record, projectId);
  if (!file || typeof file.size !== 'number' || typeof file.slice !== 'function') throw new TypeError('bild');
  const {prepareImage, uploadPrepared} = await import('./myaiDocumentImages.js?v=20261205v1');
  const ready = await prepareImage(file);
  if (ready.size > MAX_PROJECT_UPLOAD) throw new Error(TOO_BIG_PROJECT_PICTURE);
  const stored = await uploadPrepared(ready, String(name || 'bild').slice(0, 120));
  const id = String(stored.url).slice('/api/upload/'.length);
  if (!live(record)) throw gone();
  const link = await fetch(`/api/projects/${encodeURIComponent(projectId)}/sources`, {
    method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({kind: 'file', reference: id, picture: true}),
  });
  const linked = await link.json().catch(() => ({}));
  if (!link.ok) throw new Error(typeof linked.detail === 'string' ? linked.detail : 'Das Bild ließ sich nicht ablegen.');
  window.dispatchEvent(new CustomEvent('myai:project-files-changed', {detail: {project: projectId}}));
  return {id, neu: linked.created !== false};
}

// The pictures of the Vorhaben that are still among its files (ids), so that a page can say „Bild nicht mehr da“.
async function projectFiles(projectId) {
  const response = await fetch(`/api/projects/${encodeURIComponent(projectId)}/files`, {credentials: 'same-origin', cache: 'no-store'});
  if (!response.ok) throw new Error('Die Dateien ließen sich nicht laden.');
  const data = await response.json().catch(() => ({}));
  return (data.files || []).filter(item => item.kind === 'file' && PICTURE_ID.test(item.upload || ''));
}

async function projectImages(record, projectId) {
  if (!live(record)) throw gone();
  await ownVorhaben(record, projectId);
  return (await projectFiles(projectId)).map(item => item.upload);
}

// „Entfernen“ of a picture: it leaves the Vorhaben's files like a file taken out under „Dateien“ (MyAI keeps the bytes a day
// for „Rückgängig“). Resolves to whether it was among the files.
async function removeImage(record, projectId, id) {
  if (!live(record)) throw gone();
  await ownVorhaben(record, projectId);
  const found = (await projectFiles(projectId)).find(item => item.upload === id);
  if (!found) return false;
  const response = await fetch(`/api/projects/${encodeURIComponent(projectId)}/sources/${encodeURIComponent(found.id)}`, {
    method: 'DELETE', credentials: 'same-origin',
  });
  if (!response.ok) throw new Error('Das Bild ließ sich nicht entfernen.');
  window.dispatchEvent(new CustomEvent('myai:project-files-changed', {detail: {project: projectId}}));
  return true;
}

// „Rückgängig“ of ``removeImage``: the picture is among the Vorhaben's files again (while MyAI still keeps it). Resolves to
// whether it was put back (false: it was among the files already).
async function restoreImage(record, projectId, id) {
  if (!live(record)) throw gone();
  await ownVorhaben(record, projectId);
  if (!PICTURE_ID.test(String(id))) throw new TypeError('bild');
  const response = await fetch(`/api/projects/${encodeURIComponent(projectId)}/sources`, {
    method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({kind: 'file', reference: id, picture: true}),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Das Bild ließ sich nicht zurückholen.');
  window.dispatchEvent(new CustomEvent('myai:project-files-changed', {detail: {project: projectId}}));
  return data.created !== false;
}

// 14c: an answer as a picture (myaiChart.js bildBlob: title, lines, chart or a table of up to 60 rows, „Stand: …“),
// saved as PNG under ``name``.
async function saveImage(content, name) {
  const [{bildBlob}, {downloadName, saveFile}] = await Promise.all([
    import('./myaiChart.js?v=20261222v2'), import('./myaiDownload.js?v=20261223v51')]);
  return saveFile(await bildBlob(content), downloadName(name, 'Grafik'));
}

// A text the page made (a CSV, say) as a file in the download folder; ``type`` is its media type.
async function saveText(text, name, type = 'text/plain;charset=utf-8') {
  const {downloadName, saveFile} = await import('./myaiDownload.js?v=20261223v51');
  return saveFile(new Blob([String(text)], {type}), downloadName(name, 'Datei'));
}

/** 14c: the button a chat command adds under the answer (``seite``, e.g. „In der Tabelle zeigen“). A click hands
 * its state to the package's page (``host.fromChat``) and opens the package's tab in that Vorhaben; the handler may
 * answer with the tile of a kept view (14c) to open that view's tab instead. */
export function mountPackageViewCards(wrap, toolEvents, {isActive = () => true} = {}) {
  for (const event of toolEvents || []) {
    const card = event?.exit_code === 0 ? event.chat_cards : null;
    if (card?.kind === 'package_tile') { mountToolTile(wrap, card); continue; }
    if (card?.kind !== 'package_view' || typeof card.package !== 'string' || typeof card.project !== 'string'
      || typeof card.label !== 'string' || !card.label.trim() || !card.state || typeof card.state !== 'object') continue;
    const box = document.createElement('p');
    box.className = 'myai-package-view-card';
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'myai-project-btn';
    button.textContent = card.label.slice(0, 40);
    button.dataset.packageView = card.package;
    button.addEventListener('click', async () => {
      if (!isActive()) return;
      const record = pages.get(card.package);
      button.disabled = true;
      try {
        if (!record || !await record.ready || !live(record) || !record.fromChat) {
          throw new Error('Das lässt sich gerade nicht öffnen. Ist der Bereich noch installiert und erlaubt?');
        }
        const tile = await record.fromChat({project: card.project, state: card.state});
        await openTab(card.package, card.project, typeof tile === 'string' ? tile : '');
      } catch (error) {
        void notifyError(error.message);
      } finally {
        button.disabled = false;
      }
    });
    box.append(button);
    wrap.append(box);
  }
}

// Baukasten: under an answer the tool's own tile (``package_tile``), drawn by the same function as on the board, with its buttons.
// Only a kind the package announced as a tool of the Vorhaben's own add-on is shown; the card carries no state of its own.
function mountToolTile(wrap, card) {
  const item = catalog.find(entry => entry.id === card.package);
  const kind = item?.granted && item.tiles.find(tile => tile.id === card.tile && tile.tool);
  if (!kind || typeof card.project !== 'string' || !PROJECT_ID.test(card.project)) return;
  const box = document.createElement('section');
  box.className = 'myai-board-card myai-chat-tile';
  box.dataset.packageTile = card.tile;
  const head = document.createElement('div');
  head.className = 'myai-board-head';
  const title = document.createElement('h2');
  title.textContent = kind.name;
  head.append(packageIcon(item), title);
  const part = packagePart(item, `tile:${card.tile}`, card.project);
  part.addEventListener('myai:tile-title', event => { if (event.detail) title.textContent = event.detail; });
  box.append(head, part);
  wrap.append(box);
}

// „Als Aufgabe merken“: a to-do of the Vorhaben (the same to-dos as everywhere, in this project); resolves to its title.
async function addTask(record, projectId, title, text = '') {
  if (!live(record)) throw gone();
  await ownVorhaben(record, projectId);
  const name = String(title ?? '').replace(/\s+/g, ' ').trim().slice(0, 200);
  if (!name) throw new TypeError('aufgabe');
  const response = await fetch('/api/notes', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({title: name, content: String(text ?? '').slice(0, 2000) || null, note_type: 'todo', board_status: 'todo',
      project_id: projectId})});
  const saved = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof saved.detail === 'string' ? saved.detail : 'Die Aufgabe ließ sich nicht anlegen.');
  window.dispatchEvent(new CustomEvent('myai:board-changed', {detail: {project: projectId}}));
  return saved.title || name;
}

// The package's start page is answered: these tiles go on the Vorhaben's board (none: only the chats) and nothing else starts. The
// place of the Vorhaben draws its board afterwards.
async function startBoard(record, projectId, kinds = []) {
  if (!live(record)) throw gone();
  await ownVorhaben(record, projectId);
  if (!kinds.every(kind => record.item.tiles.some(tile => tile.id === kind))) throw new Error('Diese Kachelart hat das Paket nicht angemeldet.');
  const picker = await import('./myaiToolPicker.js?v=20261221v1');
  await (kinds.length ? picker.addTools(projectId, kinds.map(kind => `package:${record.item.id}:${kind}`)) : picker.skipTools(projectId));
  window.dispatchEvent(new CustomEvent('myai:board-started', {detail: {project: projectId}}));
}

async function startProjectChat(record, projectId, text = '', options = {}) {
  if (!live(record)) throw gone();
  await window.myaiProjectPlace?.newChatFor?.(projectId, text, options);
}

/** The catalog of the package's ``sources``, drawn by MyAI (myaiDataSources.js); ``focus`` opens one entry. */
async function dataSources(record, element, {focus = '', onBack} = {}) {
  const {item} = record;
  if (!Array.isArray(item.sources) || !item.sources.length) throw new Error('Dieses Paket hat keine Datenquellen.');
  if (!(element instanceof Element)) throw new TypeError('element');
  const why = catalogReason.get(item.id);
  const {dataSources: draw} = await import('./myaiDataSources.js?v=20261224v56');
  await draw(element, {entries: item.sources, focus: String(focus || ''),
    reason: why ?? null, onSolved: () => { if (catalogReason.get(item.id) === why) catalogReason.delete(item.id); },
    onBack: typeof onBack === 'function' ? onBack : null, notify: text => void notify(text)});
}

// The entry a tool asked for: the area opens the catalog at it once (``focus`` of the area's render).
const pendingCatalog = new Map();
// Why the catalog came up on its own (a refused access, no credit): {entry, text, renew}. It stays at the entry until the access works again.
const catalogReason = new Map();

function openCatalog(record, entryId, {reason = '', renew = false} = {}) {
  const {item} = record;
  if (!item.sources?.some(entry => entry.id === entryId)) throw new Error('Diese Datenquelle gibt es nicht.');
  if (reason) catalogReason.set(item.id, {entry: entryId, text: String(reason), renew: renew === true});
  // What was just refused was asked for in a sheet: the catalog never opens behind it.
  if (reason) for (const sheet of document.querySelectorAll('dialog[open]')) sheet.close();
  // In a Vorhaben its own page „Datenquellen“ opens there; everything else of it stays one tap away.
  const project = window.myaiProjectPlace?.project?.();
  const own = pagesOf(item.id).find(page => page.sources);
  if (own && project?.area === item.id && !shownArea) {
    const at = focusKey(item.id, project.id, own.tile);
    pendingFocus.set(at, entryId);
    return openTab(item.id, project.id, own.tile).then(() => {
      if (pendingFocus.has(at)) redrawParts({id: item.id, projectId: project.id});
    });
  }
  pendingCatalog.set(item.id, entryId);
  if (shownArea === item.id) redrawParts({id: item.id});
  else void openArea(item.id);
}

/** What a package's start module gets: ``export default function start(host)``. Everything runs through MyAI. */
function hostFor(record) {
  const {item} = record;
  const kinds = new Set(item.tiles.map(tile => tile.id));
  const check = () => { if (!live(record)) throw gone(); };
  const renderer = render => {
    if (typeof render !== 'function') throw new TypeError('render');
    return render;
  };
  return Object.freeze({
    id: item.id,
    version: item.version,
    // A kind of tile the package announced in register(); MyAI's board shows it and calls render({element, ...}).
    tile(kind, render) {
      check();
      if (!kinds.has(kind)) throw new Error('Diese Kachelart hat das Paket nicht angemeldet.');
      record.tiles.set(kind, renderer(render));
      redrawParts({id: item.id});
    },
    // The package's own tab in a project, its start page on empty Vorhaben, and its area in the side menu.
    view(render) { check(); record.view = renderer(render); redrawParts({id: item.id}); },
    start(render) {
      check();
      record.start = renderer(render);
      redrawParts({id: item.id});
      window.dispatchEvent(new CustomEvent('myai:extension-start', {detail: {id: item.id}}));
    },
    area(render) { check(); record.area = renderer(render); redrawParts({id: item.id}); },
    // The fixed pages of every Vorhaben: [{tile, name, icon, group, parts, words, count}]; pages of one ``group`` stand together
    // under its name in the list. ``tile`` is what the view gets ('' for the
    // page with the files; ``views``: kept views belong to it), ``parts`` its other tiles, ``words`` what „+“ also finds it by,
    // ``count(projectId)`` a number beside the name (0: none); ``sources`` marks the catalog.
    pages(list) { check(); setPages(record, list); },
    // The same checked command as the chat (POST …/commands/<name>); the tiles of the project draw again after a change.
    run(projectId, command, input) { return runCommand(record, projectId, command, input); },
    openTab(projectId, {tile = ''} = {}) { check(); return openTab(item.id, projectId, tile); },
    // One step of one of the package's runs (only the signed-in person, never a tool); see ``runStep``.
    runStep(projectId, run, step, input, options) { check(); return runStep(record, projectId, run, step, input, options); },
    // „Als Aufgabe merken“: a to-do in this Vorhaben.
    addTask(projectId, title, text) { check(); return addTask(record, projectId, title, text); },
    // The start page's own answer: these kinds of tiles go on the board (none: only the chats) and the Vorhaben has started.
    startBoard(projectId, kinds) { check(); return startBoard(record, projectId, kinds); },
    // Opens „Modelle“ in the settings: where a model is chosen when none is set up.
    openModels() { check(); window.settingsModule?.open('ai'); },
    // „Datenquellen“ (a package with ``sources``): MyAI draws the catalog into ``element`` (the key is entered there and
    // goes to MyAI only); ``openCatalog`` opens the package's area at one entry, e.g. when a tool misses an access.
    dataSources(element, options) { check(); return dataSources(record, element, options); },
    openCatalog(entryId, options) { check(); return openCatalog(record, entryId, options); },
    // The Vorhaben of the package's own area ({id, name}); MyAI keeps them as projects and never shows others.
    projects() { check(); return areaProjects(record); },
    addProject(name) { check(); return addProject(record, name); },
    renameProject(projectId, name) { check(); return renameProject(record, projectId, name); },
    // Deleting asks first (it reaches the other devices) with the same words as the project settings.
    removeProject(project) { check(); return removeProject(record, project); },
    copyProject(project) { check(); return copyProject(record, project); },
    openProject(projectId) { check(); return openProject(projectId); },
    startChat(projectId, text, options) { check(); return startProjectChat(record, projectId, text, options); },
    uploadProjectFiles(projectId, fileList) { check(); return uploadProjectFiles(record, projectId, fileList); },
    // 16b: one picture of the person as a file of the package's own Vorhaben (see ``storeImage``; ``name`` is what „Dateien“
    // call it); resolves to {id, neu} (``neu``: false when the Vorhaben held this very picture already).
    // ``projectImages``: the ids of such pictures that are still among the Vorhaben's files. ``removeImage`` takes one out
    // of the files (kept a day), ``restoreImage`` brings it back („Rückgängig“).
    storeImage(projectId, file, name) { check(); return storeImage(record, projectId, file, name); },
    projectImages(projectId) { check(); return projectImages(record, projectId); },
    removeImage(projectId, id) { check(); return removeImage(record, projectId, id); },
    restoreImage(projectId, id) { check(); return restoreImage(record, projectId, id); },
    // Tables are MyAI's own (myaiTables.js); an add-on uses the same parts: an uploaded CSV or Excel file of the project
    // opened as a table ({table: {access, name, sheet, …}, rows} or {sheets: [names]}), a file the person chose put into the
    // table directory, a job followed (``options.onProgress``, ``options.signal``) and a download job saved.
    openTable(projectId, upload, sheet, options) { check(); return tables.openTable(projectId, upload, sheet, options); },
    importTable(projectId, file, options) { check(); return tables.importTable(projectId, file, options); },
    followTable(projectId, job, options) { check(); return tables.followTable(projectId, job, options); },
    saveExport(projectId, job, options) { check(); return tables.saveExport(projectId, job, options); },
    // A table in the add-on's own page (its „Zahlen“: ``context`` as the page's view gets it) or from a state of the chat button.
    // The list of all views also shows the add-on's own rows: its ``ansichten`` answers for the page. A change of a
    // table draws the page of the add-on anew, as every change of its own values does.
    tableView(context) {
      check();
      tableViews.add(`${item.id}|${context.project}`);
      return tables.showInPage({...context, commands: {ansichten: input => runCommand(record, context.project, 'ansichten', input)}});
    },
    showTable(projectId, state) { check(); return tables.showTable(projectId, state); },
    openTableFiles(projectId, files) { check(); return tables.openFiles(projectId, files); },
    saveImage(content, name) { check(); return saveImage(content, name); },
    saveText(text, name, type) { check(); return saveText(text, name, type); },
    // What a chat command's button of the add-on (``seite``) hands over: ``handler({project, state})``, before MyAI opens the
    // add-on's tab in that Vorhaben; the handler may answer with the tile of the tab to open.
    fromChat(handler) { check(); record.fromChat = renderer(handler); },
    // MyAI's own prompt, question, menu and short message (optionally with „Rückgängig“).
    prompt(text, options) { check(); return promptText(text, options); },
    confirm(text, options) { check(); return confirmText(text, options); },
    menu(anchor, choices, options) { check(); void showMenu(anchor, choices, options); },
    notify(text, {undo} = {}) { check(); void notify(text, undo); },
    // 14c: a chart from finished numbers in the fixed form of myaiChart.js (art: saeule, linie, linien, saeulen, balken,
    // raster, ring, verlauf); ``pick(index)`` gets the tapped point (in a raster: row × number of columns + column),
    // ``head`` writes title and subtitle above the chart. Resolves to false when the chart cannot load (the element then
    // holds the numbers as a table).
    async chart(element, data, {pick, head = false} = {}) {
      check();
      const {zeichnen} = await import('./myaiChart.js?v=20261222v2');
      return zeichnen(element, data, {antippen: pick, kopf: head});
    },
    // 14c, Paket 15 Weg C: the answer as text in a document of the Vorhaben: ``title``, ``chart`` (the fixed form above,
    // drawn by MyAI as a picture), ``tabelle`` ({kopf: [text], zeilen: [[text]]}, plain text cells, at most 13 by 13: a table
    // of the document), ``lines`` of plain text and, as the last line, ``quelle`` ({text, kachel}: the line
    // that leads back to the kept view's tab, see ``viewLink``). Without ``ziel`` it is a new page (MyAI says so with
    // „Öffnen“); with ``ziel`` (the id of a document from ``documents``) it goes to the end of that document as one
    // saved version, and MyAI says so with „Rückgängig“ (that version only). Resolves to {id, title}.
    createDocument(projectId, {title, chart = null, lines = [], quelle = null, ziel = '', tabelle = null, teile = null} = {}) {
      check();
      return createDocument(projectId, {title, chart, lines, quelle, ziel, tabelle, teile});
    },
    // The documents of the Vorhaben that take such a text (Markdown), the last changed first: [{id, title}].
    documents(projectId) { check(); return projectDocuments(projectId); },
    // „In den Kalender“: opens MyAI's own appointment window with ``titel`` (at most 120 characters), ``start`` ('JJJJ-MM-TT' for
    // a whole day, 'JJJJ-MM-TT HH:MM' with a time), ``ende`` ('HH:MM', optional) and ``notiz`` filled in. The person checks and saves
    // (or cancels): nothing is entered silently. Saved in MyAI's own calendar, the appointment belongs to the Vorhaben
    // ``projectId`` („Rückgängig“ takes it out again). Resolves to true when the window opened; rejects with a German sentence for
    // a missing title or day.
    async calendarEntry(projectId, daten) {
      check();
      return (await import('./myaiCalendarEntry.js?v=20261224v56')).calendarEntry(projectId, daten);
    },
  });
}

const PROJECT_ID = /^[A-Za-z0-9_-]{1,64}$/;
// Paket 18: the field a document link names, handed once to the tab's page (``focus`` of its view).
const pendingFocus = new Map();
const focusKey = (id, projectId, tile) => `${id}\n${projectId}\n${tile}`;
/** The address that leads from a document back to a kept view: the Vorhaben and the view's eight digits (the tab's
 * name, see openExtension) or ``vergleich`` with, optionally, one field of it (``.z-xxxxx-yyyyy``, Paket 18). It opens
 * only that tab (and that field) of the person's own Vorhaben; ``parseViewLink`` reads nothing else (documentBelege.js
 * holds the one fixed form). */
export const viewLink = tables.viewLink;
export function parseViewLink(href) {
  const found = parseAnker(href);
  return found ? {projectId: found.projectId, kachel: found.kachel, ...(found.feld ? {feld: found.feld} : {})} : null;
}

/** A tap on such a link (document editor, preview, pasted address): the tab of a kept view in the person's own project, or
 * the page of its add-on that the address names. A project that is not theirs or not there says the same as a view that is
 * gone; whether the view exists and may be read is the tab's own check. True when the address was one of these. */
export async function openViewLink(href) {
  const link = parseViewLink(href);
  if (!link) return false;
  try {
    const response = await fetch('/api/projects?areas=true', {credentials: 'same-origin', cache: 'no-store'});
    const rows = response.ok ? await response.json().catch(() => []) : [];
    const project = (Array.isArray(rows) ? rows : []).find(item => item?.id === link.projectId);
    if (!project) throw new Error('Diese Ansicht gibt es nicht mehr.');
    if (/^[0-9a-f]{8}$/.test(link.kachel)) {
      await tables.openTab(project.id, {tile: link.kachel});
      return true;
    }
    if (!areaOf(project)) throw new Error('Diese Ansicht gibt es nicht mehr.');
    // A field of the add-on's page: the page opens it once (``focus``); an open tab is drawn anew for that.
    if (link.feld) pendingFocus.set(focusKey(project.area, project.id, link.kachel), link.feld);
    await openTab(project.area, project.id, link.kachel);
    if (pendingFocus.has(focusKey(project.area, project.id, link.kachel))) redrawParts({id: project.area, projectId: project.id});
  } catch (error) {
    void notifyError(error.message || 'Diese Ansicht gibt es nicht mehr.');
  }
  return true;
}

// The package that owns a Vorhaben of the person ({item, record}) or null: only their own Vorhaben of an installed,
// permitted package; ``command`` names a command it must have.
async function ownedPackage(projectId, command) {
  const response = await fetch('/api/projects?areas=true', {credentials: 'same-origin', cache: 'no-store'});
  const rows = response.ok ? await response.json().catch(() => []) : [];
  const project = (Array.isArray(rows) ? rows : []).find(entry => entry?.id === projectId);
  const item = project && areaOf(project);
  const record = item?.granted ? pages.get(item.id) : null;
  return record && item.commands?.some(entry => entry.id === command) ? {item, record} : null;
}

/** Paket 18: what ``ansicht`` says to the kept views a document names (and, in a project with an add-on, to its comparison;
 * ``bedarf`` from documentForm.js ``belegBedarf``), as documentBelege.js reads it: {projekt, vergleich, ansichten: {kachel:
 * {kurz, stand}}}. Only reading, in the document's own project; null where there is nothing to read (the hints then come
 * from the text). */
export async function belegDaten(projectId, bedarf) {
  if (!PROJECT_ID.test(String(projectId)) || !bedarf) return null;
  try {
    const daten = {projekt: projectId, vergleich: null, ansichten: {}};
    const reads = [];
    if (bedarf.vergleich) {
      const owned = await ownedPackage(projectId, 'ansicht');
      if (owned) {
        reads.push(runCommand(owned.record, projectId, 'ansicht', {art: 'vergleich', kurz: true})
          .then(out => { daten.vergleich = out?.vergleich || null; }, () => {}));
      }
    }
    for (const kachel of (bedarf.kacheln || []).slice(0, 12)) {
      if (!/^[0-9a-f]{8}$/.test(kachel)) continue;
      reads.push(tables.run(projectId, 'ansicht', {kachel}).then(out => {
        if (out?.ergebnis?.kurz) {
          // ``vorher``/``vorherKurz``: Gesamtzahl und Zeile der Fassung davor (nach „Daten aktualisieren“); nur danach ersetzt die Seite.
          daten.ansichten[kachel] = {kurz: String(out.ergebnis.kurz), stand: String(out.stand || ''),
            ...(out.veraenderung?.vorher_kurz ? {vorher: String(out.veraenderung.vorher || ''), vorherKurz: String(out.veraenderung.vorher_kurz)} : {})};
        }
      }, () => {}));
    }
    await Promise.all(reads);
    return daten.vergleich || Object.keys(daten.ansichten).length ? daten : null;
  } catch {
    return null;
  }
}

/** Paket 18, „Übernehmen“ und „Alle übernehmen“: the Stelle of each kept view (its Zahlenzeile, Grafik and Quellenzeile) made
 * anew by MyAI and put in place of the old one, all as one saved version with „Rückgängig“.
 * ``ziele`` is [{kachel, ziel: {zeile, text, href}}], ``ziel`` as ``ersetzeStelle`` finds it again. A view that cannot be
 * made anew stops the whole change, nothing is saved. */
export async function stellenAktualisieren(projectId, docId, ziele) {
  if (!PROJECT_ID.test(String(projectId)) || !Array.isArray(ziele) || !ziele.length
    || !ziele.every(eins => /^[0-9a-f]{8}$/.test(String(eins?.kachel)))) throw new TypeError('stelle');
  const neu = new Map();
  for (const kachel of new Set(ziele.map(eins => eins.kachel))) {
    neu.set(kachel, await documentParts(projectId, await tables.stelle(projectId, kachel)));
  }
  // From the last Stelle upwards: a Stelle that is replaced moves the lines after it, never the ones before it.
  const geordnet = [...ziele].sort((links, rechts) => rechts.ziel.zeile - links.ziel.zeile);
  const ersetzen = old => geordnet.reduce((stand, eins) => {
    const ersetzt = ersetzeStelle(stand.text, eins.ziel, neu.get(eins.kachel));
    return {text: ersetzt.text, anzahl: stand.anzahl + ersetzt.anzahl};
  }, {text: old, anzahl: 0});
  return changeDocument(docId, ersetzen, {
    summary: ziele.length === 1 ? 'Stelle aktualisiert' : 'Stellen aktualisiert',
    check: doc => { if (doc.project_id !== projectId || (doc.language || 'markdown') !== 'markdown') throw documentGone(); },
    said: ({anzahl}) => (anzahl < ziele.length ? `${anzahl} von ${ziele.length} Stellen aktualisiert, die anderen haben sich geändert.`
      : anzahl === 1 ? 'Stelle aktualisiert.' : `${anzahl} Stellen aktualisiert.`),
    empty: 'Diese Stelle hat sich inzwischen geändert, es wurde nichts ersetzt.',
  });
}

// Plain text in Markdown: every sign that could mean something there is escaped (as documentCharts does).
// (A space that keeps „17,50 €“ together stays.)
const markdownText = text => String(text).replace(/[^\S\u00a0]+/g, ' ').trim().replace(/([\\`*_[\]{}()#+.!|>~<-])/g, '\\$1');

export async function projectDocuments(projectId) {
  if (!PROJECT_ID.test(String(projectId))) throw new TypeError('projekt');
  const response = await fetch(`/api/documents/library?project=${encodeURIComponent(projectId)}&language=markdown&sort=recent&limit=50`,
    {credentials: 'same-origin', cache: 'no-store'});
  if (!response.ok) throw new Error('Die Dokumente ließen sich nicht laden.');
  const found = await response.json().catch(() => ({}));
  return (Array.isArray(found.documents) ? found.documents : []).filter(doc => doc.id && doc.project_id === projectId)
    .map(doc => ({id: doc.id, title: doc.title || 'Ohne Titel'}));
}

// The Markdown paragraphs of one text for a document: the chart as a picture of its own (drawn by MyAI), plain lines,
// and the source line as a link to the kept view's tab.
// A table of plain text cells (at most 13 columns and 13 rows of 120 characters each) becomes a Markdown table; its cells are
// escaped like any other text of a document.
const validTable = table => table === null || (Array.isArray(table.kopf) && table.kopf.length >= 1 && table.kopf.length <= 13
  && Array.isArray(table.zeilen) && table.zeilen.length <= 13
  && [table.kopf, ...table.zeilen].every(row => Array.isArray(row) && row.length === table.kopf.length
    && row.every(cell => typeof cell === 'string' && cell.length <= 120)));

// Ordered parts of a longer document (a report): headings, paragraphs, lists and tables of plain text, in the given order.
// Each text is escaped like any other text of a document; a table has at most 8 columns and 60 rows of 300 characters.
const TEXT_PART_MAX = 1000;
const textPart = value => typeof value === 'string' && value.length <= TEXT_PART_MAX;
const validPart = teil => {
  if (!teil || typeof teil !== 'object') return false;
  if (teil.art === 'ueberschrift') return textPart(teil.text) && Number.isInteger(teil.ebene) && teil.ebene >= 1 && teil.ebene <= 3;
  if (teil.art === 'text') return textPart(teil.text);
  if (teil.art === 'liste') return Array.isArray(teil.zeilen) && teil.zeilen.length <= 60 && teil.zeilen.every(textPart);
  if (teil.art === 'tabelle') {
    return Array.isArray(teil.kopf) && teil.kopf.length >= 1 && teil.kopf.length <= 8 && Array.isArray(teil.zeilen) && teil.zeilen.length <= 60
      && [teil.kopf, ...teil.zeilen].every(row => Array.isArray(row) && row.length === teil.kopf.length
        && row.every(cell => typeof cell === 'string' && cell.length <= 300));
  }
  return false;
};
const tableRows = (kopf, zeilen) => {
  const row = cells => `| ${cells.map(cell => markdownText(cell) || ' ').join(' | ')} |`;
  return [row(kopf), row(kopf.map(() => '---')).replaceAll('\\-', '-'), ...zeilen.map(row)].join('\n');
};
const partMarkdown = teil => {
  if (teil.art === 'ueberschrift') return `${'#'.repeat(teil.ebene)} ${markdownText(teil.text)}`;
  if (teil.art === 'liste') return teil.zeilen.map(zeile => `- ${markdownText(zeile)}`).join('\n');
  if (teil.art === 'tabelle') return tableRows(teil.kopf, teil.zeilen);
  return markdownText(teil.text);
};

async function documentParts(projectId, {chart, lines = [], quelle = null, tabelle = null, teile = null}) {
  if (!Array.isArray(lines) || lines.length > 40 || !lines.every(line => typeof line === 'string' && line.length <= 1000)
    || !validTable(tabelle ?? null)
    || (teile !== null && !(Array.isArray(teile) && teile.length <= 300 && teile.every(validPart)))
    || (quelle && !(typeof quelle.text === 'string' && quelle.text.trim() && quelle.text.length <= 300 && /^(?:[0-9a-f]{8}|[a-z]{3,20})$/.test(quelle.kachel)))) {
    throw new TypeError('Dieses Dokument hat nicht die feste Form.');
  }
  const parts = [];
  if (chart) {
    const [{bild}, {uploadImage}] = await Promise.all([import('./myaiChart.js?v=20261222v2'),
      import('./myaiDocumentImages.js?v=20261205v1')]);
    const {url} = await uploadImage(await bild(chart));
    parts.push(`![${markdownText(chart.titel)}](${url})`);
  }
  if (tabelle) {
    const row = cells => `| ${cells.map(cell => markdownText(cell) || ' ').join(' | ')} |`;
    parts.push([row(tabelle.kopf), row(tabelle.kopf.map(() => '---')).replaceAll('\\-', '-'), ...tabelle.zeilen.map(row)].join('\n'));
  }
  for (const line of lines) if (line.trim()) parts.push(markdownText(line));
  for (const teil of teile ?? []) parts.push(partMarkdown(teil));
  if (quelle) parts.push(`[${markdownText(quelle.text)}](${viewLink(projectId, quelle.kachel)})`);
  return parts;
}

export async function createDocument(projectId, {title, chart, lines, quelle, ziel, tabelle, teile}) {
  if (document.body.dataset.myaiDocuments === 'off') throw new Error('Dokumente sind in den Einstellungen ausgeschaltet.');
  const name = String(title ?? '').replace(/\s+/g, ' ').trim();
  const target = typeof ziel === 'string' ? ziel : '';
  if ((!target && (!name || name.length > 120)) || !PROJECT_ID.test(String(projectId))) throw new TypeError('Dieses Dokument hat nicht die feste Form.');
  const parts = await documentParts(projectId, {chart, lines, quelle, tabelle, teile});
  return target ? addToDocument(projectId, target, parts) : storeNewDocument(projectId, name, parts);
}

const failure = (saved, text) => new Error(typeof saved.detail === 'string' ? saved.detail : text);

async function storeNewDocument(projectId, name, parts) {
  const response = await fetch('/api/document', {method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({title: name, language: 'markdown', content: parts.join('\n\n') + '\n', project_id: projectId})});
  const saved = await response.json().catch(() => ({}));
  if (!response.ok) throw failure(saved, 'Das Dokument ließ sich nicht speichern.');
  const ui = await import('./ui.js?v=20261223v51');
  ui.showToast(`Steht jetzt in „${saved.title || name}“.`, {leadingIcon: 'check', duration: 8000, action: 'Öffnen',
    onAction: () => window.documentModule?.loadDocument(saved.id, {isCurrent: () => true})});
  return {id: saved.id, title: saved.title || name};
}

const documentGone = () => new Error('Dieses Dokument gibt es nicht mehr.');

// At the end of the document as one saved version (``changeDocument``: the version after it is ``force_version``, never
// merged into the person's typing); „Rückgängig“ brings back the version from before.
async function addToDocument(projectId, id, parts) {
  const out = await changeDocument(id, old => ({text: (old.replace(/\s+$/, '') ? `${old.replace(/\s+$/, '')}\n\n` : '') + parts.join('\n\n') + '\n', anzahl: 1}), {
    summary: 'Aus einer Auswertung eingefügt',
    check: doc => {
      if (!doc.id || doc.is_active === false || doc.project_id !== projectId || (doc.language || 'markdown') !== 'markdown') throw documentGone();
    },
    said: ({title}) => `Steht jetzt in „${title}“.`,
  });
  return out;
}

function message(text) {
  const status = document.createElement('p');
  status.className = 'myai-board-empty';
  status.setAttribute('role', 'status');
  status.textContent = text;
  return status;
}

// Without permission the place itself asks: it names the whole scope and every action, one click allows, the person stays here.
function locked(item) {
  const heading = document.createElement('h2');
  heading.className = 'myai-package-ask';
  heading.textContent = `${areaName(item)} erlauben?`;
  const scope = message(`${accessText(item)} ${WITHDRAW}`);
  const status = message('');
  const action = document.createElement('button');
  action.type = 'button';
  action.className = 'myai-project-btn is-primary';
  action.textContent = 'Erlauben';
  action.onclick = () => allowHere(item, action, status);
  const actions = document.createElement('details');
  actions.className = 'myai-package-actions';
  const summary = document.createElement('summary');
  summary.textContent = 'Alle Aktionen';
  const names = document.createElement('p');
  names.className = 'myai-board-empty';
  names.textContent = actionNames(item);
  actions.append(summary, names);
  return [heading, scope, action, status, ...(names.textContent ? [actions] : [])];
}

/** A place for one part of a package's page: a tile ('tile:<kind>'), its tab ('view') or its area ('area').
 * ``tile`` is the tile's own id on the board when the package allows its kind more than once (13c). */
export function packagePart(item, part, projectId = '', tile = '') {
  const box = document.createElement('div');
  box.className = 'myai-package-part';
  box.dataset.packagePart = item.id;
  box.dataset.part = part;
  box.dataset.projectId = projectId;
  if (tile) box.dataset.tile = tile;
  // What the person does here while the part is drawn anew counts (see ``draw``).
  for (const type of ['pointerdown', 'keydown']) box.addEventListener(type, () => { box.myaiTouched += 1; }, true);
  Object.assign(box, {myaiTouched: 0, myaiBusy: 0, myaiAgain: false});
  box.append(message('Wird geladen …'));
  void draw(box);
  return box;
}

// A part drawn anew while the person tapped or typed in it would throw that away (the tap acts on what is about to
// go). Then the new drawing is left out and the part is drawn once more when the commands started from it are done,
// from the state they leave.
function settle(box) {
  setTimeout(() => {
    if (!box.myaiAgain || box.myaiBusy) return;
    box.myaiAgain = false;
    void draw(box);
  }, 0);
}

function tracked(box, work) {
  box.myaiBusy += 1;
  return work().finally(() => {
    box.myaiBusy -= 1;
    settle(box);
  });
}

/** „Stand: heute 14:05“: when a tile's values last changed, as the package reports it (13c); '' when unreadable. */
export function standText(value, now = new Date()) {
  const when = new Date(typeof value === 'number' || typeof value === 'string' ? value : NaN);
  if (Number.isNaN(when.getTime())) return '';
  const time = when.toLocaleTimeString('de-DE', {hour: '2-digit', minute: '2-digit'});
  const day = date => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const days = Math.round((day(now) - day(when)) / 86400000);
  if (days === 0) return `Stand: heute ${time}`;
  if (days === 1) return `Stand: gestern ${time}`;
  const date = when.toLocaleDateString('de-DE', {day: 'numeric', month: 'numeric',
    ...(when.getFullYear() === now.getFullYear() ? {} : {year: 'numeric'})});
  return `Stand: ${date}, ${time}`;
}

async function draw(box) {
  const {packagePart: id, part, projectId, tile = ''} = box.dataset;
  const turn = (box.myaiTurn || 0) + 1;
  box.myaiTurn = turn;
  const touched = box.myaiTouched;
  const item = catalog.find(entry => entry.id === id);
  if (!item) return;
  if (!item.granted) { box.replaceChildren(...locked(item)); return; }
  const record = pages.get(id);
  const started = record && await record.ready;
  if (box.myaiTurn !== turn) return;
  const render = !started ? null : part === 'view' ? record.view
    : part === 'start' ? record.start
    : part === 'area' ? record.area
    : record.tiles.get(part.slice('tile:'.length));
  if (!render) { box.replaceChildren(message('Lässt sich gerade nicht anzeigen.')); return; }
  const element = document.createElement('div');
  // A tile may report when its values last changed; MyAI shows it the same way at the bottom of every tile.
  let stand = '';
  try {
    const focusAt = focusKey(id, projectId, tile);
    let focus = part === 'view' && pendingFocus.has(focusAt) ? pendingFocus.get(focusAt) : '';
    if (focus) pendingFocus.delete(focusAt);
    if (part === 'area' && pendingCatalog.has(id)) {
      focus = pendingCatalog.get(id);
      pendingCatalog.delete(id);
    }
    await render({element, project: projectId, tile, focus, hidden: [...hiddenPages(projectId)],
      run: (command, input) => tracked(box, () => runCommand(record, projectId, command, input)),
      projects: () => areaProjects(record), openTab: (target, {tile: own = ''} = {}) => openTab(id, target, own),
      openProject,
      stand: value => { stand = part.startsWith('tile:') ? standText(value) : ''; },
      // A view names its tab; a tile of a kept view (14c) names the tile's heading on the board.
      title: text => {
        if (!live(record)) return;
        if (part === 'view') setViewTitle(id, projectId, text, tile);
        else if (part.startsWith('tile:')) {
          box.dataset.tileTitle = String(text || '').trim().slice(0, 120);
          box.dispatchEvent(new CustomEvent('myai:tile-title', {bubbles: true, detail: box.dataset.tileTitle}));
        }
      }});
    if (box.myaiTurn === turn && live(record) && box.myaiTouched !== touched && box.isConnected) {
      box.myaiAgain = true;
      settle(box);
    } else if (box.myaiTurn === turn && live(record)) {
      const footer = document.createElement('p');
      footer.className = 'myai-board-stand';
      footer.textContent = stand;
      box.replaceChildren(...element.childNodes, ...(stand ? [footer] : []));
    }
  } catch (error) {
    if (box.myaiTurn === turn) box.replaceChildren(message(error?.message || 'Lässt sich gerade nicht anzeigen.'));
  }
}

function redrawParts(change) {
  for (const box of document.querySelectorAll('[data-package-part]')) {
    const {packagePart: id, projectId} = box.dataset;
    if (change?.id && change.id !== id) continue;
    if (change?.projectId && change.projectId !== projectId) continue;
    void draw(box);
  }
}

/** The tiles of a Vorhaben draw anew (its hidden pages changed); an open page stays as it is, with what is typed there. */
export function redrawTiles(id, projectId) {
  for (const box of document.querySelectorAll('[data-package-part]')) {
    if (box.dataset.packagePart === id && box.dataset.projectId === projectId && box.dataset.part.startsWith('tile:')) void draw(box);
  }
  window.dispatchEvent(new CustomEvent('myai:board-changed', {detail: {project: projectId}}));
}

// ---------------------------------------------------------------- The area of a package (side menu, Handy: „Mehr“)

export function packageIcon(item) {
  const sign = document.createElement('span');
  sign.className = 'myai-package-icon';
  sign.setAttribute('aria-hidden', 'true');
  sign.style.setProperty('--myai-package-icon', `url("${item.area.icon}")`);
  return sign;
}

/** The mark of a Vorhaben wherever it shows up outside its area: the package's sign and „<area> · <name>“ as text. */
export function areaMark(areaId, name) {
  const item = areaOf({area: areaId});
  if (!item) return null;
  const mark = document.createElement('span');
  mark.className = 'myai-project-tag myai-area-tag';
  const label = document.createElement('span');
  label.textContent = name ? `${item.area.name} · ${name}` : item.area.name;
  mark.title = label.textContent;
  mark.append(packageIcon(item), label);
  return mark;
}

export const packageAreas = () => catalog.map(item => ({id: item.id, name: item.area.name, icon: () => packageIcon(item)}));

// The nav buttons carry data-myai-workspace="package:<id>": myaiShell.js opens them like Mail or Kalender (same
// marking, same closing), myaiTabs.js gives the area its own tabs. Here only the page itself.
let shownArea = '';

function showAreas() {
  const nav = document.getElementById('myai-primary-nav');
  if (!nav) return;
  nav.querySelectorAll('[data-extension-area]').forEach(button => button.remove());
  for (const area of packageAreas()) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'myai-nav-item';
    button.dataset.myaiWorkspace = 'package:' + area.id;
    button.dataset.extensionArea = area.id;
    const label = document.createElement('span');
    label.textContent = area.name;
    button.append(area.icon(), label);
    nav.append(button);
  }
  if (!shownArea) return;
  if (packageAreas().some(area => area.id === shownArea)) fillArea(document.getElementById('myai-extension-area'));
  else void window.__myaiOpenWorkspace?.('chat', {focusComposer: false});
}

function fillArea(page) {
  const item = catalog.find(entry => entry.id === page.dataset.extensionAreaPage);
  const head = document.createElement('div');
  head.className = 'myai-phone-page-head myai-package-area-head';
  const title = document.createElement('h2');
  title.textContent = item.area.name;
  head.append(packageIcon(item), title);
  const content = document.createElement('div');
  content.className = 'myai-package-area-content';
  content.append(head, packagePart(item, 'area'));
  page.replaceChildren(content);
}

/** Opens a package's area the way the side menu does (Handy: „Mehr“). */
export function openArea(id) {
  return window.__myaiOpenWorkspace?.('package:' + id);
}

// Called by myaiShell.js only.
function showArea(id) {
  if (!catalog.some(item => item.id === id)) return false;
  let page = document.getElementById('myai-extension-area');
  if (!page) {
    page = document.createElement('section');
    page.id = 'myai-extension-area';
    page.className = 'myai-package-area';
    page.setAttribute('aria-label', 'Bereich');
    document.body.append(page);
  }
  if (shownArea !== id || page.hidden) {
    page.dataset.extensionAreaPage = id;
    fillArea(page);
  }
  page.hidden = false;
  shownArea = id;
  return true;
}

function closeArea() {
  const page = document.getElementById('myai-extension-area');
  shownArea = '';
  if (!page || page.hidden) return;
  page.hidden = true;
  page.replaceChildren();
}

globalThis.myaiExtensionArea = {show: showArea, close: closeArea, shown: () => shownArea};
