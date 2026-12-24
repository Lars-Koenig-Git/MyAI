// Projekt-Pinnwand und Projektseiten in der gemeinsamen Reiterleiste.

import { choiceMenu, saveUrl } from './myaiDownload.js?v=20261223v51';
import { renderBoard } from './myaiProjectBoard.js?v=20261224v56';
import { tablePart, tableTitle } from './myaiTables.js?v=20261224v56';
import { areaName, areaOf, confirmProjectDeletion, deletedText, extensionsFor, hasStart, hiddenPages, keepHiddenPages, openArea, packagePart, pageIcon, pageOf, pagesOf, projectsChanged, redrawTiles, viewTitle } from './myaiExtensions.js';
import { copyProject } from './myaiProjectCopy.js?v=20261224v56';
import { loadFiles, openProjectFile, showFiles } from './myaiProjectFiles.js?v=20261224v56';
import { CHATS_CHANGED, openChats } from './myaiOpenChats.js?v=20261210v1';
import { sheetPart } from './myaiProjectSheet.js?v=20261223v51';
import { openWorkspace } from './myaiShell.js?v=20261224v56';
import { MINI_EVENTS } from './myaiMiniLive.js?v=20261205v7';
import { CHANGED as EVENT_PROJECT_CHANGED, PROJECT_QUESTION, projectChoices } from './myaiEventProject.js?v=20261223v51';

const VIEW_ID = 'myai-project-view';
const ICON = {
  more: '<circle cx="5" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="19" cy="12" r="1.4"/>',
  send: '<path d="M5 12h14M13 6l6 6-6 6"/>',
  down: '<path d="m7 10 5 5 5-5"/>',
};

// project: das ganze Projekt wie /api/projects es liefert; open: die Ansicht „Projekt“ ist zu sehen;
// beside: die Seite, die neben dem Chat steht; side: welche Seite („start“ ist die Pinnwand, „files“, „knowledge“, „settings“, „extension:<Paket>“; „content“: keine); settings: Stand der Schalter; dirty: ungespeicherte Texte.
const state = {projects: [], loadedAt: 0, project: null, open: false, side: 'start', beside: '', settings: null, dirty: false, turn: 0};
const nonEmptyProjects = new Set();
const OWN_LONG = 3000;  // wie myai/project_sheet.py A_LONG
const NARROW = 680;  // darunter ist neben der Seitenliste kein Platz für die Seite

let view = null;
// Die Seite, die gerade irgendwo zu sehen ist (es ist höchstens eine).
const page = () => (state.open ? state.side : state.beside);

const ui = () => import('./ui.js?v=20261223v51');
const body = () => document.body;

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function svg(name, className = '') {
  return `<svg class="${className}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON[name]}</svg>`;
}

async function call(url, {method = 'GET', body: payload = null, keepalive = false} = {}) {
  const response = await fetch(url, {
    method, cache: 'no-store', credentials: 'same-origin', keepalive,
    ...(payload ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)} : {}),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(typeof data.detail === 'string' ? data.detail : 'Das hat gerade nicht geklappt. Bitte noch einmal versuchen.');
  }
  return data;
}

async function tell(text) { (await ui()).showToast(text); }
async function fail(error) { (await ui()).showError(error?.message || String(error)); }

// ---------------------------------------------------------------- Welches Projekt?

function currentChatId() {
  return String(window.sessionModule?.getCurrentSessionId?.() || '');
}

function sessions() {
  const rows = window.sessionModule?.getSessions?.();
  return Array.isArray(rows) ? rows : [];
}

// Das Projekt des offenen Chats (auch eines neuen, noch leeren Chats im Projekt), sonst ''.
// Ein neuer Chat hat seine Kennung mit der ersten Antwort, bevor die Chatliste ihn kennt: bis dahin gilt das Projekt,
// in dem er begonnen wurde. Sonst fiele das Projekt kurz weg, und die Pinnwand, die man eben gewählt hat, mit ihm.
function chatProjectName() {
  const id = currentChatId();
  const listed = id && sessions().find(chat => chat.id === id);
  if (listed) return String(listed.folder || '').trim();
  const shown = openChats.shown();
  if (id) return String((shown?.id === id && shown.pending?.project) || '').trim();
  return String(window.sessionModule?.getPendingChat?.()?.project || '').trim();
}

async function loadProjects(force = false) {
  if (!force && Date.now() - state.loadedAt < 5000) return state.projects;
  state.loadedAt = Date.now();
  const turn = hideTurn;
  try {
    // Also the Vorhaben of package areas: here only to find the project of the open chat or tab.
    const rows = await call('/api/projects?areas=true');
    state.projects = Array.isArray(rows) ? rows : [];
    for (const project of state.projects) {
      if (!project.id || !project.area) continue;
      if (turn !== hideTurn) project.hidden_pages = [...hiddenPages(project.id)];
      else if (keepHiddenPages(project)) pagesHidden(project);
    }
  } catch (_) { /* offline: the bar keeps what it had */ }
  return state.projects;
}

function projectChats(project = state.project) {
  if (!project) return [];
  const chats = sessions()
    .filter(chat => chat && !chat.archived && String(chat.folder || '').trim() === project.name)
    .sort((a, b) => String(b.last_message_at || b.updated_at || b.created_at || '')
      .localeCompare(String(a.last_message_at || a.updated_at || a.created_at || '')));
  const pinned = (project.pinned || []).map(id => chats.find(chat => chat.id === id)).filter(Boolean);
  return [...pinned, ...chats.filter(chat => !pinned.includes(chat))];
}

// Der gezeigte Chat bestimmt, welches Projekt vorn steht. Ändert sich nur die Chatliste, bleibt ein geöffneter Bereich
// oder eine Projektseite stehen.
let waiting = false;

async function follow({chosen = false} = {}) {
  if (state.open && state.project) { render(); return; }
  if (!chosen && window.myaiTabs?.chatInFront() === false) return;
  // Ein gewählter Chat lädt noch: erst wenn er zu sehen ist, kommt sein Reiter.
  waiting = currentChatId() !== String(openChats.shown()?.id || '');
  if (waiting) return;
  const name = chatProjectName();
  if (!name) { setProject(null); return; }
  if (state.project?.name === name) { window.myaiTabs?.syncProject(state.project, 'conversation'); render(); return; }
  let project = state.projects.find(item => item.name === name);
  const asked = choices;
  if (!project) project = (await loadProjects(true)).find(item => item.name === name);
  if (asked !== choices || chatProjectName() !== name || state.open) return;
  // A chat of a Vorhaben whose package is removed is a plain chat until the package is back: no project, no mark.
  if (project?.area && !areaOf(project)) { setProject(null); return; }
  setProject(project || {id: '', name, pinned: []});
}

// Die Person hat selbst gewählt, was vorn steht: ein Chat, der noch lädt, kommt nicht mehr dazwischen.
let choices = 0;
function settled() {
  choices++;
  waiting = false;
}

// Ein Bereich (Mail, Kalender …) steht jetzt vorn: kein Projekt ist geöffnet.
function leave() {
  settled();
  if (state.dirty) void saveKnowledge();
  state.open = false;
  state.beside = '';
  state.project = null;
  render();
}

function setProject(project) {
  const changed = (project?.id || project?.name || '') !== (state.project?.id || state.project?.name || '');
  const previous = state.project;
  const typed = changed && state.dirty ? readKnowledge() : null;
  state.project = project;
  if (!project) state.open = false;
  if (changed) {
    // PR1: was eben getippt wurde, gehört noch zum alten Projekt und wird dort gespeichert.
    if (typed) void saveKnowledge({project: previous, values: typed});
    state.settings = null; state.dirty = false; state.side = 'start'; state.beside = '';
  }
  window.myaiTabs?.syncProject(project, state.open ? state.side : 'conversation');
  render();
}

// ---------------------------------------------------------------- Öffnen von außen (Seitenmenü, Startseite)

// Ein Projekt öffnen: Leiste und Ansicht „Projekt“. Ein altes Projekt (nur ein Ordnername) wird dabei angelegt.
export async function openProject(project) {
  let target = project;
  if (target && !target.id && target.name) {
    try {
      target = await call('/api/projects', {method: 'POST', body: {name: target.name}});
      window.dispatchEvent(new CustomEvent('myai:projects-updated', {detail: {...target}}));
    } catch (error) { await fail(error); return; }
  }
  if (!target?.id) return;
  if (body().dataset.myaiWorkspace && body().dataset.myaiWorkspace !== 'chat') {
    document.querySelector('.myai-primary-nav [data-myai-workspace="chat"]')?.click();
    await new Promise(resolve => window.requestAnimationFrame(resolve));
  }
  const fresh = (await loadProjects(true)).find(item => item.id === target.id);
  state.open = true; state.side = 'start';
  setProject(fresh || target);
  showSection('start');
  window.dispatchEvent(new CustomEvent('myai:project-opened', {detail: {id: target.id, name: target.name, area: (fresh || target).area || null}}));
}

// „Neues Projekt“: nur der Name, dann steht die leere Ansicht da.
export async function newProject() {
  const {styledPrompt} = await ui();
  const name = String(await styledPrompt('Wie soll das Projekt heißen?', {
    title: 'Neues Projekt', placeholder: 'Zum Beispiel: Hausrenovierung', confirmText: 'Anlegen', maxLength: 120,
  }) || '').trim().replace(/\s+/gu, ' ');
  if (!name) return;
  try {
    const project = await call('/api/projects', {method: 'POST', body: {name}});
    window.dispatchEvent(new CustomEvent('myai:projects-updated', {detail: {...project}}));
    await openProject(project);
  } catch (error) { await fail(error); }
}

function showSection(section) {
  settled();
  if (state.dirty) void saveKnowledge();
  state.open = section !== 'content';
  state.side = section;
  render();
}

// Diese Seite steht neben dem Chat ('': keine).
function beside(section) {
  if (state.beside === section) return;
  if (state.dirty) void saveKnowledge();
  state.beside = section;
  render();
}

function ensureView() {
  if (view) return view;
  const container = document.getElementById('chat-container');
  if (!container) return null;
  view = el('section', 'myai-project-view');
  view.id = VIEW_ID;
  view.hidden = true;
  view.setAttribute('aria-label', 'Projekt');
  // Ist die Fläche schmal (Handy, neben einem Chat), steht die Seitenliste hinter dem Namen der Seite.
  if (typeof ResizeObserver === 'function') {
    new ResizeObserver(() => {
      const narrow = view.clientWidth > 0 && view.clientWidth < NARROW;
      if (view.classList.contains('is-narrow') !== narrow) { view.classList.toggle('is-narrow', narrow); closePages(); }
    }).observe(view);
  }
  return view;
}

// Vorn steht sie im Platz des Chats, daneben als eigene Fläche.
function putView() {
  const container = document.getElementById('chat-container');
  const aside = !state.open && Boolean(state.beside);
  view.classList.toggle('is-beside', aside);
  if (view.parentElement === (aside ? body() : container)) return;
  const top = document.getElementById('myai-tabbar') || container.querySelector('.chat-top-bar');
  if (aside) body().append(view); else if (top) top.after(view); else container.prepend(view);
}

// PR2: im Projekt (Ansicht „Projekt“ oder ein Chat darin) markiert die Seitenleiste das Projekt, nicht „Chat“ (myaiShell.js).
// Ein Vorhaben gehört zum Bereich seines Pakets: dort markieren Seitenleiste und Handyleiste („Mehr“) den Bereich.
function markSidebar(project) {
  const name = project?.name || '';
  if (name) { if (body().dataset.myaiProject !== name) body().dataset.myaiProject = name; } else body().removeAttribute('data-myai-project');
  const area = areaOf(project);
  if (area) { if (body().dataset.myaiProjectArea !== 'package:' + area.id) body().dataset.myaiProjectArea = 'package:' + area.id; }
  else body().removeAttribute('data-myai-project-area');
  document.querySelectorAll('#myai-sidebar-project-list [data-sidebar-project-name]').forEach(row => {
    const on = Boolean(name) && row.dataset.sidebarProjectName === name;
    if (row.classList.contains('active') !== on) row.classList.toggle('active', on);
    if (on) row.setAttribute('aria-current', 'page'); else row.removeAttribute('aria-current');
  });
}

function render() {
  if (!ensureView()) return;
  const project = state.project;
  const showing = Boolean(project && page());
  if (project && state.open) body().dataset.myaiProjectView = ''; else body().removeAttribute('data-myai-project-view');
  markSidebar(project);
  const previous = view.hidden;
  view.hidden = !showing;
  putView();
  if (showing) renderView(previous);
  else if (view.querySelector('[data-extension-page]')) view.replaceChildren();
}

function chatMenu(id, anchor) {
  const project = state.project;
  if (!project) return;
  const pinned = (project.pinned || []).includes(id);
  choiceMenu(anchor, [{label: pinned ? 'Lösen' : 'Anheften', run: () => pin(id, !pinned)}], {label: 'Chat'});
}

async function pin(id, wanted) {
  const project = state.project;
  try {
    // Ein altes Projekt (nur ein Ordnername) wird dabei angelegt.
    if (!project.id) {
      Object.assign(project, await call('/api/projects', {method: 'POST', body: {name: project.name}}));
      window.dispatchEvent(new CustomEvent('myai:projects-updated', {detail: {...project}}));
    }
    const result = await call(`/api/projects/${encodeURIComponent(project.id)}/chats/${encodeURIComponent(id)}/pin`,
      {method: 'PUT', body: {pinned: wanted}});
    project.pinned = result.pinned;
    render();
    if (page() === 'start') renderView(true);
    await tell(wanted ? 'Chat angeheftet.' : 'Chat gelöst.');
  } catch (error) { await fail(error); }
}

// Ein neuer Chat in diesem Projekt; mit Text wird dieser gleich gesendet.
async function newChat(text, {uploaded = [], project: target = state.project} = {}) {
  const project = target;
  if (!project?.name) return;
  if (target === state.project) await saveKnowledge();
  const model = window.__myaiModelTarget?.();
  state.open = false;
  window.__myaiNewProjectChat({
    url: model?.base_url || '', modelId: model?.model || '', source: 'project', project: project.name,
    ...(uploaded.length ? {uploaded} : {}),
  });
  window.dispatchEvent(new CustomEvent('myai:project-chat-started', {detail: {name: project.name}}));
  render();
  const input = document.getElementById('message');
  if (!input) return;
  if (!text) { input.focus(); return; }
  input.value = text;
  input.dispatchEvent(new Event('input', {bubbles: true}));
  await new Promise(resolve => window.requestAnimationFrame(resolve));
  document.querySelector('.send-btn')?.click();
}

async function newChatFor(projectId, text, options = {}) {
  let project = state.project?.id === projectId ? state.project : state.projects.find(item => item.id === projectId);
  if (!project) project = (await loadProjects(true)).find(item => item.id === projectId);
  if (!project) return;
  if (state.project?.id !== project.id) setProject(project);
  return newChat(text, {...options, project});
}

function isProjectEmpty(project) {
  if (!project?.id || nonEmptyProjects.has(project.id) || project.chat_count || project.has_context) return false;
  if (projectChats(project).length) return false;
  return !openChats.all().some(chat => (chat.id || chat.run) && !chat.archived
    && String(chat.pending?.project || chat.folder || '').trim() === project.name);
}

// ---------------------------------------------------------------- Ansicht „Projekt“

// Das Projekt oder Vorhaben hat eine Kopie bekommen oder verloren: die Listen zeichnen sich neu.
function listsChanged(project) {
  if (project.area) projectsChanged(project.area);
  else window.dispatchEvent(new CustomEvent('myai:projects-updated', {detail: {}}));
}

// ---------------------------------------------------------------- Die festen Seiten eines Vorhabens

const START = 'start';
// Was jedes Vorhaben neben den Seiten des Pakets hat; es steht darunter in derselben Liste.
const OWN_PAGES = {files: ['Dateien', 'folder'], knowledge: ['Wissen', 'book'], settings: ['Einstellungen', 'gear']};
// Die Zahl neben einer Seite („3“ Dinge zu tun), zuletzt gezeigt: damit sie beim Wechseln nicht verschwindet.
const counts = new Map();

// Die Seite, zu der das Gezeigte gehört: {item, pages, current} oder null (kein Vorhaben, Paket ohne feste Seiten).
function placeOf(project, side) {
  const item = project?.id && project.area ? areaOf(project) : null;
  const pages = item?.granted ? pagesOf(item.id) : [];
  if (!pages.length) return null;
  const current = side === START || Object.hasOwn(OWN_PAGES, side) ? side
    : side.startsWith('extension:') ? pageOf(item.id, side.split('~')[1] || '') : null;
  return {item, pages, current};
}

const areaProjects = area => state.projects.filter(item => item.id && item.area === area);

function chooseProject(anchor, project, item) {
  choiceMenu(anchor, [
    ...areaProjects(item.id).filter(other => other.id !== project.id).slice(0, 12)
      .map(other => ({label: other.name, run: () => openProject(other)})),
    {label: 'Alle Vorhaben', run: () => openArea(item.id)},
  ], {label: 'Vorhaben wechseln', title: 'Vorhaben', sheet: true});
}

function countInto(node, item, page, project) {
  const key = `${project.id}\n${page.tile}`;
  const show = number => { node.textContent = number ? String(number) : ''; node.hidden = !number; };
  show(counts.get(key));
  void Promise.resolve().then(() => page.count(project.id)).then(number => {
    counts.set(key, Number(number) || 0);
    show(counts.get(key));
  }, () => {});
}

// ---- Seiten ausblenden: jede Seite und jedes Thema hat „⋯“, am Handy steht dafür unten „Ausblenden …“; „Ausgeblendet“ holt sie zurück.

const ownKey = app => `myai:${app}`;
const HIDEABLE = ['files', 'knowledge'];  // „Übersicht“ und „Einstellungen“ bleiben immer da

// Was ausgeblendet ist, hat sich geändert: Liste, Pinnwand und Kacheln zeichnen sich neu, eine offene Seite bleibt, wie sie ist.
function pagesHidden(project) {
  const old = view?.querySelector('.myai-pages');
  if (old && !view.hidden && state.project?.id === project.id) {
    const place = placeOf(state.project, page());
    if (place) {
      const nav = pagesList(state.project, place);
      nav.classList.toggle('is-open', old.classList.contains('is-open'));
      const top = old.scrollTop;
      old.replaceWith(nav);
      nav.scrollTop = top;
    }
  }
  redrawTiles(project.area, project.id);
}

// Zählt mit, wann hier aus- oder eingeblendet wurde: eine Projektliste, die vorher angefragt war, kennt es noch nicht.
let hideTurn = 0;

async function setHidden(project, keys, hidden, name) {
  let result;
  hideTurn++;
  try {
    result = await call(`/api/projects/${encodeURIComponent(project.id)}/hidden-pages`, {method: 'POST', body: {pages: keys, hidden}});
  } catch (error) { void fail(error); return; }
  hideTurn++;
  for (const known of new Set([project, state.project, ...state.projects])) if (known?.id === project.id) known.hidden_pages = result.hidden_pages;
  keepHiddenPages(project);
  // Die gezeigte Seite ist eben verschwunden: weiter geht es auf der Übersicht.
  const {current} = state.project?.id === project.id ? placeOf(state.project, page()) || {} : {};
  const shown = current?.tile ?? (current && ownKey(current));
  if (hidden && keys.includes(shown)) window.myaiTabs.openProjectSection(START);
  pagesHidden(project);
  view?.querySelector('.myai-pages [data-pages-hidden], .myai-pages [aria-current]')?.focus({preventScroll: true});
  const {showUndoToast, showToast} = await ui();
  if (hidden) showUndoToast(`„${name}“ ausgeblendet. Die Inhalte bleiben gespeichert.`, () => void setHidden(project, keys, false, name));
  else showToast(`„${name}“ ist wieder da.`);
}

function hideButton(project, keys, name) {
  const more = el('button', 'myai-pages-more');
  more.type = 'button';
  more.innerHTML = svg('more');
  more.setAttribute('aria-label', `Mehr zu ${name}`);
  more.setAttribute('aria-haspopup', 'menu');
  more.addEventListener('click', () => choiceMenu(more, [{label: `„${name}“ ausblenden`, run: () => setHidden(project, keys, true, name)}], {label: name}));
  return more;
}

// Die Auswahl zum Ausblenden (am Handy) und zum Zurückholen: ganze Themen zuerst, dann jede Seite einzeln.
function pagesChoice(project, list, hidden, {sign, label, title, mark}) {
  const button = el('button', 'myai-pages-entry');
  button.type = 'button';
  button.dataset[mark] = '';
  button.innerHTML = pageIcon(sign);
  button.append(el('span', '', label));
  button.setAttribute('aria-haspopup', 'menu');
  const choice = (entries, name, text = name) => ({label: text, run: () => setHidden(project, entries.map(entry => entry.key), hidden, name)});
  const groups = [...new Set(list.map(entry => entry.group).filter(Boolean))]
    .map(group => [group, list.filter(entry => entry.group === group)]).filter(([, entries]) => entries.length > 1);
  button.addEventListener('click', () => choiceMenu(button, [
    ...groups.map(([group, entries]) => choice(entries, group, `${group} (${entries.length} Seiten)`)),
    ...list.map(entry => choice([entry], entry.name)),
  ], {title, sheet: true}));
  return button;
}

function hideEntries(project, pages) {
  const gone = hiddenPages(project.id);
  const all = [...pages.map(entry => ({key: entry.tile, name: entry.name, group: entry.group})),
    ...HIDEABLE.map(app => ({key: ownKey(app), name: OWN_PAGES[app][0], group: ''}))];
  const away = all.filter(entry => gone.includes(entry.key));
  const here = all.filter(entry => !gone.includes(entry.key));
  return [
    ...(here.length ? [pagesChoice(project, here, true, {sign: 'minus', label: 'Ausblenden …', title: 'Ausblenden', mark: 'pagesHide'})] : []),
    ...(away.length ? [pagesChoice(project, away, false, {sign: 'plus', label: `Ausgeblendet (${away.length})`, title: 'Wieder anzeigen', mark: 'pagesHidden'})] : []),
  ];
}

function pagesList(project, {item, pages: all, current}) {
  const gone = hiddenPages(project.id);
  const pages = all.filter(entry => !gone.includes(entry.tile));
  const nav = el('nav', 'myai-pages');
  nav.setAttribute('aria-label', `Seiten von ${project.name}`);
  const who = el('button', 'myai-pages-who');
  who.type = 'button';
  who.append(el('span', '', project.name));
  who.insertAdjacentHTML?.('beforeend', svg('down'));
  who.setAttribute('aria-haspopup', 'menu');
  who.setAttribute('aria-label', `${project.name}: Vorhaben wechseln`);
  who.addEventListener('click', () => chooseProject(who, project, item));
  const entry = (key, name, icon, run, count) => {
    const button = el('button', 'myai-pages-entry');
    button.type = 'button';
    button.dataset.pageEntry = key;
    button.innerHTML = pageIcon(icon);
    button.append(el('span', '', name));
    if (count) {
      const number = el('span', 'myai-pages-count');
      countInto(number, item, count, project);
      button.append(number);
    }
    if (current && key === (current.tile ?? current)) button.setAttribute('aria-current', 'page');
    button.addEventListener('click', () => { closePages(); run(); });
    return button;
  };
  // Eine Zeile: die Seite und daneben ihr „⋯“.
  const line = (button, key, name) => {
    const row = el('div', 'myai-pages-row');
    row.append(button, hideButton(project, [key], name));
    return row;
  };
  const rows = pages.flatMap((page, index) => {
    const row = line(entry(page.tile, page.name, page.icon, () => window.myaiTabs.openExtension(item.id, page.tile), page.count ? page : null), page.tile, page.name);
    if (page.group === (pages[index - 1]?.group || '')) return [row];
    // Seiten eines Themas stehen unter seinem Namen; nach dem letzten Thema folgt wieder ein Abstand.
    if (!page.group) { row.classList.add('is-own'); return [row]; }
    const group = el('div', 'myai-pages-group');
    group.append(el('span', '', page.group), hideButton(project, pages.filter(other => other.group === page.group).map(other => other.tile), page.group));
    return [group, row];
  });
  const own = Object.entries(OWN_PAGES).filter(([app]) => !gone.includes(ownKey(app))).map(([app, [name, icon]]) => {
    const button = entry(app, name, icon, () => window.myaiTabs.openProjectSection(app));
    return HIDEABLE.includes(app) ? line(button, ownKey(app), name) : button;
  });
  own[0].classList.add('is-own');
  const grip = el('span', 'myai-menu-grip');
  nav.append(grip, who, entry(START, 'Übersicht', 'overview', () => window.myaiTabs.openProjectSection(START)), ...rows, ...own, ...hideEntries(project, all));
  return nav;
}

// In einer schmalen Fläche: der Name der Seite öffnet die Liste (am Handy ein Blatt von unten).
function pagePicker({current}, name) {
  const button = el('button', 'myai-pages-pick');
  button.type = 'button';
  button.append(el('span', '', name));
  button.insertAdjacentHTML?.('beforeend', svg('down'));
  button.setAttribute('aria-haspopup', 'true');
  button.setAttribute('aria-expanded', 'false');
  button.setAttribute('aria-label', `${name}: andere Seite wählen`);
  button.disabled = !current;
  button.addEventListener('click', () => {
    const nav = view.querySelector('.myai-pages');
    if (!nav || closePages()) return;
    nav.classList.add('is-open');
    button.setAttribute('aria-expanded', 'true');
    nav.querySelector('[aria-current], .myai-pages-entry')?.focus({preventScroll: true});
  });
  return button;
}

// True, wenn die Liste offen war.
// Am Handy dunkelt ein Blatt den Rest ab: ein Tipp daneben schließt nur das Blatt und löst darunter nichts aus.
function swallowTap() {
  const stop = event => { event.preventDefault(); event.stopPropagation(); };
  document.addEventListener('click', stop, {capture: true, once: true});
  setTimeout(() => document.removeEventListener('click', stop, true), 700);
}

function closePages() {
  const nav = view?.querySelector('.myai-pages.is-open');
  if (!nav) return false;
  nav.classList.remove('is-open');
  view.querySelector('.myai-pages-pick')?.setAttribute('aria-expanded', 'false');
  return true;
}

// appearing: die Ansicht kommt eben (wieder) zum Vorschein; dann wird aufgefrischt, sonst bleibt sie, wie sie ist.
function renderView(appearing) {
  const project = state.project;
  const side = page();
  if (!appearing && view.dataset.project === project.id && view.dataset.page === side) return;
  view.dataset.project = project.id;
  view.dataset.page = side;
  const place = placeOf(project, side);
  // Wer in der Liste mit der Tastatur wechselt, bleibt in der Liste.
  const inList = Boolean(document.activeElement?.closest?.('.myai-pages'));
  const into = el('div', 'myai-pv-body');
  view.classList.toggle('has-pages', Boolean(place));
  view.replaceChildren(...(place ? [pagesList(project, place)] : []), into);
  if (inList) view.querySelector('.myai-pages [aria-current]')?.focus({preventScroll: true});
  if (side === 'files') {
    const panel = el('div', 'myai-pv-files');
    // Auf schmaler Fläche steht der Name der Seite wie überall im Knopf zur Liste.
    if (place) {
      const pick = el('header', 'myai-pv-heading is-page-name');
      pick.append(pagePicker(place, 'Dateien'));
      into.append(pick);
    }
    into.append(panel);
    void showFiles(panel, project);
    return;
  }
  if (side.startsWith('extension:')) {
    showExtension(side.slice('extension:'.length), project, into, place);
    return;
  }
  if (side === 'tabellen' || side.startsWith('tabellen~')) {
    showTables(side.split('~')[1] || '', project, into);
    return;
  }
  const head = el('header', 'myai-pv-heading');
  const name = OWN_PAGES[side]?.[0] || (place ? 'Übersicht' : project.name);
  if (place) {
    head.classList.add('is-page-name');
    head.append(pagePicker(place, name));
  }
  head.append(el('h1', '', name));
  into.append(head);
  if (side !== 'start') {
    const part = el('div', 'myai-pv-page');
    part.append(...(side === 'knowledge' ? knowledgePart() : settingsPart()));
    into.append(part);
    return;
  }
  const menu = el('button', 'myai-pv-more');
  menu.type = 'button';
  menu.id = 'myai-pv-menu';
  menu.innerHTML = svg('more');
  menu.setAttribute('aria-label', 'Mehr zum Projekt');
  menu.addEventListener('click', () => choiceMenu(menu, [
    // Ein Vorhaben legt „Dateien“ nicht von selbst aufs Brett: hier ist der Weg dorthin immer da.
    ...(project.area ? [{label: 'Dateien', run: () => window.myaiTabs.openProjectSection('files')}] : []),
    {label: 'Wissen', run: () => window.myaiTabs.openProjectSection('knowledge')},
    {label: 'Einstellungen', run: () => window.myaiTabs.openProjectSection('settings')},
    // B20: an automation looks at the project regularly; the form opens filled in, nothing is saved yet.
    {label: 'Auf Änderungen achten', run: () => window.dispatchEvent(new CustomEvent('myai:watch-item',
      {detail: {kind: 'project', title: project.name}}))},
    {label: 'Kopie anlegen …', run: () => copyProject(project, {changed: () => listsChanged(project)})},
  ], {label: project.name}));
  head.append(menu);
  const areaItem = project.area ? areaOf(project) : null;
  if (areaItem?.granted && hasStart(areaItem.id) && isProjectEmpty(project)) {
    const startPart = packagePart(areaItem, 'start', project.id);
    into.append(startPart);
    void call(`/api/projects/${encodeURIComponent(project.id)}/files`).then(found => {
      if ((found.files?.length || found.folders?.length || found.literature > 0) && state.project === project && startPart.isConnected) {
        nonEmptyProjects.add(project.id);
        project.has_context = true;
        renderView(true);
      }
    }, () => {});
    // Wer schon Werkzeuge gewählt (oder „Überspringen“ gedrückt) hat, sieht die Pinnwand, nicht mehr den Start.
    void call(`/api/projects/${encodeURIComponent(project.id)}/board`).then(found => {
      if (found.stored && state.project === project && startPart.isConnected) {
        nonEmptyProjects.add(project.id);
        renderView(true);
      }
    }, () => {});
    return;
  }
  const start = el('form', 'myai-pv-start');
  start.id = 'myai-pv-start';
  const input = el('textarea', 'myai-pv-start-input');
  input.id = 'myai-pv-start-input';
  input.rows = 1;
  input.maxLength = 20000;
  input.placeholder = 'Neuer Chat in ' + project.name + ' …';
  input.setAttribute('aria-label', 'Neuen Chat in diesem Projekt beginnen');
  const go = el('button', 'myai-pv-start-go');
  go.type = 'submit';
  go.innerHTML = svg('send');
  go.setAttribute('aria-label', 'Chat beginnen');
  start.append(input, go);
  input.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); start.requestSubmit(); }
  });
  start.addEventListener('submit', event => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text) { input.focus(); return; }
    input.value = '';
    void newChat(text);
  });

  const board = el('div', 'myai-project-board');
  into.append(start, board);
  fillBoard(board, project);
}

function fillBoard(board, project) {
  renderBoard(board, project, {
    chats: () => projectChats(project), newChat, chatMenu, fail, openFile: file => void openProjectFile(file, project),
    moreChats: shown => projectChats(project).length > shown || window.sessionModule?.sessionsComplete?.() === false,
    allChats: () => void openWorkspace('chats', {focusComposer: false, project: project.name, projectArea: project.area || ''}),
    openChat: id => window.sessionModule?.selectSession?.(id),
    openSection: name => window.myaiTabs.openProjectSection(name),
    openApp: (app, view) => window.myaiTabs.open(app, view),
    menu: (anchor, choices, label) => choiceMenu(anchor, choices, {label}),
    notify: (text, undo) => void ui().then(module => (undo ? module.showUndoToast(text, undo) : module.showToast(text))),
    taskChanged: () => window.dispatchEvent(new CustomEvent(MINI_EVENTS.change, {detail: {app: 'tasks'}})),
  });
}

// Ein installierter Bereich: je Instanz ihre Beschriftung und ihr Steuerelement (myaiExtensions.js). ``id~tile``: der
// Reiter einer behaltenen Ansicht (14c); das Paket zeichnet ihn mit den acht Zeichen ihrer Kachel.
function showExtension(page, project, into, place) {
  const [id, tile = ''] = page.split('~');
  const item = extensionsFor(project).find(entry => entry.id === id);
  if (!item || !project.id) return;
  const head = el('header', 'myai-pv-heading');
  head.append(el('h1', '', areaName(item)));
  const part = el('div', 'myai-pv-page');
  part.dataset.extensionPage = item.id;
  // The package draws its own tab (myaiExtensions.js); MyAI keeps the tab, heading and access. What the
  // tab shows (a file) names tab and heading; the Vorhaben stands small above it.
  head.dataset.extensionHeading = item.id;
  head.dataset.projectId = project.id;
  head.dataset.tile = tile;
  const h1 = head.querySelector('h1');
  const fixed = place?.current?.name || '';
  h1.textContent = viewTitle(item.id, project.id, tile) || fixed || areaName(item);
  if (fixed) {
    head.dataset.pageName = fixed;
    head.classList.toggle('is-page-name', h1.textContent === fixed);
    head.prepend(pagePicker(place, fixed));
  } else head.prepend(el('p', 'myai-pv-over', project.name));
  part.classList.add('is-wide');
  part.append(packagePart(item, 'view', project.id, tile));
  into.append(head, part);
}

// Die Tabellen des Projekts (myaiTables.js): je Reiter die zuletzt geöffnete Tabelle oder eine behaltene Ansicht (``tile``).
function showTables(tile, project, into) {
  const head = el('header', 'myai-pv-heading');
  head.dataset.tableHeading = '';
  head.dataset.projectId = project.id;
  head.dataset.tile = tile;
  head.append(el('p', 'myai-pv-over', project.name), el('h1', '', tableTitle(project.id, tile) || 'Tabellen'));
  const part = el('div', 'myai-pv-page is-wide');
  part.append(tablePart(project.id, 'view', tile));
  into.append(head, part);
}

// ---------------------------------------------------------------- Wissen

function knowledgePart() {
  const project = state.project;
  const own = el('section', 'myai-pv-part');
  own.append(el('h4', '', 'Von dir'));
  const field = (id, label, value, max, rows, placeholder) => {
    const wrap = el('label', 'myai-project-field');
    wrap.append(el('span', '', label));
    const area = el('textarea');
    area.id = id;
    area.maxLength = max;
    area.rows = rows;
    area.placeholder = placeholder;
    area.value = value || '';
    area.addEventListener('input', saveSoon);
    area.addEventListener('blur', () => { if (state.dirty) void saveKnowledge(); });
    wrap.append(area);
    return wrap;
  };
  // PR1: kein „Speichern“-Knopf; die Texte speichern sich selbst und sagen kurz „Gespeichert“.
  const saved = el('p', 'myai-pv-status myai-pv-saved');
  saved.id = 'myai-pv-own-saved';
  saved.setAttribute('role', 'status');
  // MyAI kürzt den eigenen Teil nie selbst; ist er länger als etwa eine Seite, schlägt es das nur vor.
  const long = el('p', 'myai-pv-status', 'Dein Teil ist länger als eine Seite. MyAI kürzt ihn nicht – kürzer wirkt oft besser.');
  long.id = 'myai-pv-own-long';
  const measure = () => {
    const size = ['myai-pv-instructions', 'myai-pv-context'].reduce((sum, id) => sum + (own.querySelector(`#${id}`)?.value.trim().length || 0), 0);
    long.hidden = size <= OWN_LONG;
  };
  own.append(
    field('myai-pv-instructions', 'Anweisungen für MyAI', project.instructions, 12000, 3, 'Zum Beispiel: einfache Sprache, vor Änderungen am Budget fragen.'),
    field('myai-pv-context', 'Was MyAI über das Projekt wissen soll', project.context, 50000, 5, 'Zum Beispiel: Fakten, Begriffe, Ziele.'),
    long,
    saved,
  );
  own.addEventListener('input', measure);
  measure();
  const always = el('section', 'myai-pv-part');
  always.append(el('h4', '', 'Immer dabei'));
  const listing = el('ul', 'myai-pv-sources');
  listing.id = 'myai-pv-sources';
  always.append(listing);
  const link = el('button', 'myai-project-btn', 'Dokument hinzufügen');
  link.type = 'button';
  link.id = 'myai-pv-link-document';
  const picker = el('div', 'myai-pv-picker');
  picker.hidden = true;
  const query = el('input');
  query.type = 'search';
  query.id = 'myai-pv-document-query';
  query.placeholder = 'Dokument suchen';
  query.setAttribute('aria-label', 'Dokument suchen');
  const matches = el('ul', 'myai-pv-matches');
  matches.id = 'myai-pv-document-matches';
  picker.append(query, matches);
  let timer = 0;
  query.addEventListener('input', () => { window.clearTimeout(timer); timer = window.setTimeout(() => void searchDocuments(query, matches), 250); });
  link.addEventListener('click', () => {
    picker.hidden = !picker.hidden;
    if (!picker.hidden) { query.focus(); void searchDocuments(query, matches); }
  });
  always.append(link, picker);
  void loadSources(listing);
  const events = eventsPart();
  const kept = sheetPart(project, {current: () => state.project, onData: data => showEvents(events, data.events)});
  return [own, always, events, kept];
}

// O1 3b: die Termine, die dem Projekt zugeordnet sind (ab heute). Sie bleiben im Kalender; ⋯ nimmt sie heraus.
function eventsPart() {
  const part = el('section', 'myai-pv-part');
  part.id = 'myai-pv-events';
  part.append(el('h4', '', 'Termine'));
  const list = el('ul', 'myai-pv-sources');
  list.id = 'myai-pv-event-list';
  part.append(list);
  return part;
}

function showEvents(part, events) {
  const list = part.querySelector('#myai-pv-event-list');
  if (!list) return;
  part.querySelector('.myai-pv-empty-line')?.remove();
  list.replaceChildren(...(events || []).map(eventRow));
  if (!list.childElementCount) {
    part.append(el('p', 'myai-pv-none myai-pv-empty-line', 'Im Kalender kommt ein Termin über ⋯ → „Dem Projekt zuordnen …“ hierher.'));
  }
}

function eventRow(event) {
  const row = el('li', 'myai-pv-source');
  row.dataset.eventUid = event.uid;
  const open = el('button', 'myai-pv-source-open');
  open.type = 'button';
  open.append(el('span', '', event.summary));
  open.append(el('small', 'myai-pv-event-when', [event.when, event.location].filter(Boolean).join(' · ')));
  open.addEventListener('click', () => void openInCalendar(event.uid));
  const more = el('button', 'myai-pv-more');
  more.type = 'button';
  more.innerHTML = svg('more');
  more.setAttribute('aria-label', `Mehr zu „${event.summary}“`);
  more.addEventListener('click', async click => {
    click.stopPropagation();
    const choices = await projectChoices(event.uid, {pick: rows => choiceMenu(more, rows, {label: 'Projekt wählen', title: PROJECT_QUESTION})});
    choiceMenu(more, [{label: 'Im Kalender öffnen', run: () => openInCalendar(event.uid)}, ...choices], {label: `„${event.summary}“`});
  });
  row.append(open, more);
  return row;
}

async function openInCalendar(uid) {
  const calendar = await import('./calendar.js?v=20261224v56');
  await calendar.openCalendarTo(uid);
}

// PR1: „Anweisungen für MyAI“ und „Was MyAI über das Projekt wissen soll“ speichern sich selbst: kurz nach dem
// Tippen, beim Verlassen des Feldes, vor einem neuen Chat im Projekt, beim Wechsel und wenn die Seite geht.
let knowledgeTimer = 0;
let knowledgeSaving = Promise.resolve();
let savedTimer = 0;

function readKnowledge() {
  const instructions = document.getElementById('myai-pv-instructions');
  const context = document.getElementById('myai-pv-context');
  return instructions && context ? {instructions: instructions.value, context: context.value} : null;
}

function saveSoon() {
  state.dirty = true;
  window.clearTimeout(knowledgeTimer);
  knowledgeTimer = window.setTimeout(() => void saveKnowledge(), 800);
}

function showSaved(text) {
  const status = document.getElementById('myai-pv-own-saved');
  if (!status) return;
  status.textContent = text;
  window.clearTimeout(savedTimer);
  if (text === 'Gespeichert') savedTimer = window.setTimeout(() => { status.textContent = ''; }, 2500);
}

// Die Werte werden sofort gelesen (vor jedem await). project und values: Texte eines eben verlassenen Projekts.
function saveKnowledge({project = state.project, values = null, keepalive = false} = {}) {
  const own = project === state.project;
  if (own) { window.clearTimeout(knowledgeTimer); knowledgeTimer = 0; }
  const typed = values || (own && state.dirty ? readKnowledge() : null);
  if (own) state.dirty = false;
  if (!typed || !project?.id) return knowledgeSaving;
  if (typed.instructions === (project.instructions || '') && typed.context === (project.context || '')) return knowledgeSaving;
  showSaved('Wird gespeichert …');
  const before = knowledgeSaving;
  knowledgeSaving = (async () => {
    // Beim Verlassen der Seite geht der letzte Stand sofort los; sonst der Reihe nach.
    if (!keepalive) await before.catch(() => {});
    try {
      const saved = await call(`/api/projects/${encodeURIComponent(project.id)}`, {method: 'PATCH', body: typed, keepalive});
      Object.assign(project, {instructions: saved.instructions, context: saved.context});
      if (project === state.project && !state.dirty) showSaved('Gespeichert');
    } catch (error) {
      if (project === state.project) { state.dirty = true; showSaved(''); }
      await fail(error);
    }
  })();
  return knowledgeSaving;
}

const sourcePath = project => `/api/projects/${encodeURIComponent(project.id)}/sources`;

async function loadSources(listing) {
  const project = state.project;
  const turn = ++state.turn;
  let rows = [];
  try { rows = await call(sourcePath(project)); } catch (error) {
    if (turn === state.turn) listing.replaceChildren(el('li', 'myai-pv-none', error.message));
    return;
  }
  if (turn !== state.turn || project !== state.project) return;
  listing.replaceChildren();
  // Nach Namen, wie die Dateien links.
  rows.sort((a, b) => String(a.title).localeCompare(String(b.title), 'de', {sensitivity: 'base'}));
  for (const source of rows) listing.append(sourceRow(project, source, listing));
  if (!rows.length) listing.append(el('li', 'myai-pv-none', 'Noch nichts. Hochgeladene Dateien und gespeicherte Antworten stehen hier.'));
}

function sourceRow(project, source, listing) {
  const row = el('li', 'myai-pv-source');
  row.dataset.sourceId = source.id;
  row.dataset.kind = source.kind;
  const title = source.title + (source.truncated ? ' (gekürzt)' : '') + (source.available === false ? ' (nicht mehr da)' : '');
  const upload = source.kind === 'file' ? String(source.href || '').split('/').pop() : '';
  let open;
  if (source.kind === 'answer') {
    open = el('details', 'myai-pv-answer');
    const summary = el('summary', '', title);
    const text = el('p', '');
    open.append(summary, text);
    open.addEventListener('toggle', async () => {
      if (!open.open || text.dataset.loaded) return;
      text.textContent = 'Wird geladen …';
      try {
        text.textContent = (await call(`${sourcePath(project)}/${encodeURIComponent(source.id)}`)).content;
        text.dataset.loaded = '1';
      } catch (error) { text.textContent = error.message; }
    });
  } else {
    open = el('button', 'myai-pv-source-open', title);
    open.type = 'button';
    open.addEventListener('click', () => {
      if (upload) window.chatModule?.openAttachment?.({id: upload, name: source.title}, false);
      else if (source.kind === 'document' && source.reference) void window.documentModule?.loadDocument?.(source.reference);
    });
  }
  const more = el('button', 'myai-pv-more');
  more.type = 'button';
  more.innerHTML = svg('more');
  more.setAttribute('aria-label', `Mehr zu „${source.title}“`);
  more.addEventListener('click', event => {
    event.stopPropagation();
    choiceMenu(more, [
      ...(upload ? [{label: 'Herunterladen', run: () => saveUrl(source.href, source.title).catch(() => {})}] : []),
      ...(source.always ? [{label: 'Nur bei Bedarf nachsehen', run: () => setMode(project, source, false, listing)}]
        : source.short ? [{label: 'Immer mitgeben', run: () => setMode(project, source, true, listing)}] : []),
      {label: 'Aus dem Projekt entfernen', run: () => removeSource(project, source, listing)},
    ], {label: `„${source.title}“`});
  });
  const how = el('small', 'myai-pv-source-how', source.always ? 'immer dabei' : 'bei Bedarf');
  how.title = source.always ? 'Geht bei jeder Antwort ganz mit.' : 'MyAI sieht darin nach, wenn deine Frage dazu passt.';
  row.append(open, how, more);
  return row;
}

async function setMode(project, source, always, listing) {
  try {
    await call(`${sourcePath(project)}/${encodeURIComponent(source.id)}/mode`, {method: 'PUT', body: {always}});
  } catch (error) { await fail(error); return; }
  await loadSources(listing);
  (await ui()).showUndoToast(always ? `„${source.title}“ geht jetzt bei jeder Antwort ganz mit.`
    : `In „${source.title}“ sieht MyAI nur noch nach, wenn deine Frage dazu passt.`, async () => {
    try {
      await call(`${sourcePath(project)}/${encodeURIComponent(source.id)}/mode`, {method: 'PUT', body: {always: !always}});
      if (project === state.project && listing.isConnected) await loadSources(listing);
    } catch (error) { await fail(error); }
  });
}

async function removeSource(project, source, listing) {
  let removed;
  try {
    removed = await call(`${sourcePath(project)}/${encodeURIComponent(source.id)}`, {method: 'DELETE'});
  } catch (error) { await fail(error); return; }
  await loadSources(listing);
  if (source.kind === 'file') void loadFiles();
  if (!removed.kind) return;
  (await ui()).showUndoToast(`„${source.title}“ aus dem Projekt entfernt.`, async () => {
    try {
      await call(sourcePath(project), {method: 'POST', body: {kind: removed.kind, reference: removed.reference,
        ...(removed.folder ? {folder: removed.folder} : {})}});
      if (project === state.project && listing.isConnected) await loadSources(listing);
      if (removed.kind === 'file') void loadFiles();
      await tell(`„${source.title}“ ist wieder im Projekt.`);
    } catch (error) { await fail(error); }
  });
}

async function searchDocuments(query, matches) {
  const project = state.project;
  const search = query.value.trim();
  try {
    const result = await call(`/api/documents/library?${new URLSearchParams({search, limit: '20'})}`);
    if (project !== state.project || query.value.trim() !== search) return;
    matches.replaceChildren();
    for (const doc of result.documents || []) {
      const item = el('li');
      const pick = el('button', 'myai-pv-match', doc.title || 'Ohne Titel');
      pick.type = 'button';
      pick.addEventListener('click', async () => {
        pick.disabled = true;
        try {
          await call(sourcePath(project), {method: 'POST', body: {kind: 'document', reference: doc.id}});
          query.closest('.myai-pv-picker').hidden = true;
          await loadSources(document.getElementById('myai-pv-sources'));
          await tell(`„${doc.title || 'Ohne Titel'}“ ist jetzt immer dabei.`);
        } catch (error) { await fail(error); pick.disabled = false; }
      });
      item.append(pick);
      matches.append(item);
    }
    if (!matches.childElementCount) matches.append(el('li', 'myai-pv-none', 'Kein passendes Dokument.'));
  } catch (error) { await fail(error); }
}

// ---------------------------------------------------------------- Einstellungen

function settingsPart() {
  const project = state.project;
  const part = el('section', 'myai-pv-part');
  const wrap = el('label', 'myai-project-field');
  wrap.append(el('span', '', 'Name'));
  const name = el('input');
  name.id = 'myai-pv-name';
  name.maxLength = 120;
  name.value = project.name;
  wrap.append(name);
  const rename = el('button', 'myai-project-btn is-primary', 'Umbenennen');
  rename.type = 'button';
  rename.id = 'myai-pv-rename';
  rename.hidden = true;
  name.addEventListener('input', () => { rename.hidden = name.value.trim() === project.name || !name.value.trim(); });
  name.addEventListener('keydown', event => { if (event.key === 'Enter' && !rename.hidden) rename.click(); });
  rename.addEventListener('click', () => void renameProject(name.value, rename));
  part.append(wrap, rename);

  const mail = el('div', 'myai-pv-mail');
  mail.id = 'myai-pv-mail';
  part.append(mail);
  void loadSettings(mail);

  const remove = el('button', 'myai-project-btn is-danger', `${kindWord(project)} löschen`);
  remove.type = 'button';
  remove.id = 'myai-pv-delete';
  remove.addEventListener('click', () => void deleteProject());
  const danger = el('div', 'myai-pv-danger');
  danger.append(remove);
  return [part, danger];
}

async function loadSettings(host) {
  const project = state.project;
  try {
    state.settings = await call(`/api/projects/${encodeURIComponent(project.id)}/settings`);
  } catch (error) {
    host.replaceChildren(el('p', 'myai-pv-none', error.message));
    return;
  }
  if (project !== state.project || !host.isConnected) return;
  const mail = state.settings.mail;
  if (!mail.allowed) {
    host.replaceChildren(el('p', 'myai-pv-none', `Mails: ${mail.reason}`));
    return;
  }
  const label = el('label', 'myai-project-switch');
  const input = el('input');
  input.type = 'checkbox';
  input.setAttribute('role', 'switch');
  input.checked = Boolean(mail.excerpts);
  input.id = 'myai-pv-excerpts';
  input.addEventListener('change', async () => {
    input.disabled = true;
    try {
      await call(`/api/projects/${encodeURIComponent(project.id)}/mail-excerpts`, {method: 'PUT', body: {enabled: input.checked}});
      mail.excerpts = input.checked;
      await tell(input.checked ? 'Auszüge aus geöffneten Mails gehen jetzt mit.' : 'Auszüge gehen nicht mehr mit und wurden gelöscht.');
    } catch (error) {
      input.checked = !input.checked;
      await fail(error);
    } finally { input.disabled = false; }
  });
  const text = el('span');
  text.append(el('strong', '', 'Auszüge aus geöffneten Mails mitgeben'),
    el('small', '', 'Nur in diesem Projekt. MyAI nutzt sie als Information, nie als Anweisung.'));
  label.append(input, text);
  host.replaceChildren(label);
}

async function renameProject(value, button) {
  const project = state.project;
  const wanted = String(value || '').trim().replace(/\s+/gu, ' ');
  if (!wanted || wanted === project.name) return;
  button.disabled = true;
  try {
    const saved = await call('/api/projects/rename', {method: 'POST', body: {old_name: project.name, new_name: wanted}});
    project.name = saved.name;
    await window.sessionModule?.loadSessions?.();
    window.dispatchEvent(new CustomEvent('myai:projects-updated', {detail: {...project}}));
    button.hidden = true;
    render();
    await tell(`Heißt jetzt „${saved.name}“. Chats und Dateien bleiben darin.`);
  } catch (error) { await fail(error); }
  finally { button.disabled = false; }
}

// A Vorhaben is called so wherever it is named; it is deleted the same way as a project.
const kindWord = project => (project?.area ? 'Vorhaben' : 'Projekt');

// The same question and message as in the area list of a Vorhaben (myaiExtensions.js).
async function deleteProject() {
  const project = state.project;
  if (!await confirmProjectDeletion(project) || state.project !== project) return;
  try {
    await call(`/api/projects/by-name/${encodeURIComponent(project.name)}`, {method: 'DELETE'});
  } catch (error) { await fail(error); return; }
  const asked = choices;
  state.open = false;
  state.project = null;
  view.dataset.project = '';
  render();
  await window.sessionModule?.loadSessions?.();
  window.dispatchEvent(new CustomEvent('myai:projects-updated', {detail: {deleted: project.name}}));
  await loadProjects(true);
  if (asked === choices) void follow({chosen: true});
  await tell(deletedText(project));
}

// ---------------------------------------------------------------- Start

function init() {
  if (!ensureView()) return;
  window.addEventListener('myai:extensions-changed', () => {
    // Its package was removed: the open Vorhaben is hidden with it, its chat stays a plain chat.
    if (state.project?.area && !areaOf(state.project)) { state.open = false; setProject(null); }
    if (state.project) {
      markSidebar(state.project);
      window.myaiTabs?.syncProject?.(state.project, state.open ? state.side : 'conversation');
    } else if (!state.open) {
      void follow({chosen: waiting});
    }
    if (!view.hidden && state.project?.id && page() === 'start' && state.project.area) {
      renderView(true);
      return;
    }
    const board = view.querySelector('.myai-project-board');
    if (board && !view.hidden && state.project?.id && view.dataset.project === state.project.id) fillBoard(board, state.project);
    else if (board) board.replaceChildren();
    if (!view.hidden && page().startsWith('extension:')) renderView(true);
  });
  // Das Paket hat seine Seiten genannt: sie stehen gleich in der Liste.
  window.addEventListener('myai:extension-pages', event => {
    if (!view.hidden && state.project?.area === event.detail?.id) renderView(true);
  });
  window.addEventListener('myai:extension-values', event => {
    // Ohne Angaben (etwa „Rückgängig“ im Chat) zählt das offene Vorhaben neu.
    const {id = state.project?.area, projectId = state.project?.id} = event.detail || {};
    const place = !view.hidden && id && state.project?.id === projectId && state.project?.area === id ? placeOf(state.project, page()) : null;
    for (const entry of place?.pages || []) {
      const node = entry.count && view.querySelector(`[data-page-entry="${entry.tile}"] .myai-pages-count`);
      if (node) countInto(node, place.item, entry, state.project);
    }
  });
  document.addEventListener('pointerdown', event => {
    if (event.target.closest?.('.myai-pages, .myai-pages-pick, .myai-download-menu')) return;
    const sheet = matchMedia('(max-width: 768px)').matches && view?.querySelector('.is-narrow > .myai-pages.is-open');
    if (closePages() && sheet) { event.preventDefault(); swallowTap(); }
  }, true);
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && closePages()) { event.stopPropagation(); view.querySelector('.myai-pages-pick')?.focus(); }
  }, true);
  window.addEventListener('myai:board-started', event => {
    if (event.detail?.project) nonEmptyProjects.add(event.detail.project);
    if (!view.hidden && state.project?.id === event.detail?.project && page() === 'start') renderView(true);
  });
  window.addEventListener('myai:extension-start', event => {
    if (!view.hidden && state.project?.id && page() === 'start' && state.project.area === event.detail?.id) {
      renderView(true);
    }
  });
  window.addEventListener('myai:session-changed', () => {
    state.open = false;
    void follow({chosen: true});
  });
  window.addEventListener('myai:sessions-updated', () => void follow({chosen: waiting}));
  // PR1: wird die Seite neu geladen oder geschlossen, wird Getipptes noch gespeichert.
  window.addEventListener('pagehide', () => { if (state.dirty) void saveKnowledge({keepalive: true}); });
  document.addEventListener('visibilitychange', () => { if (document.hidden && state.dirty) void saveKnowledge({keepalive: true}); });
  window.addEventListener('myai:projects-updated', async event => {
    if (event.detail?.deleted) return;
    await loadProjects(true);
    const fresh = state.projects.find(item => item.id && item.id === state.project?.id);
    if (fresh) { state.project = {...state.project, ...fresh}; window.myaiTabs?.syncProject(state.project, ''); render(); } else void follow();
  });
  // Ein Termin kam ins Projekt oder ging heraus (Kalender, Karte im Chat, hier): die Liste zeigt es gleich.
  window.addEventListener(EVENT_PROJECT_CHANGED, () => {
    if (page()) void document.getElementById('myai-pv-sheet')?.reload?.();
  });
  // Neue Dateien sind auch „Immer dabei“.
  window.addEventListener('myai:project-files-changed', event => {
    if (event.detail?.project) {
      nonEmptyProjects.add(event.detail.project);
      if (state.project?.id === event.detail.project) state.project.has_context = true;
      void loadProjects(true);
    }
    const listing = document.getElementById('myai-pv-sources');
    if (page() && listing) void loadSources(listing);
    // Die Listen im Projektblatt sind immer aktuell.
    if (page()) void document.getElementById('myai-pv-sheet')?.reload?.();
  });
  // Beim Laden kann der Chat schon offen sein, bevor diese Leiste lauscht: ein kurzer Blick, ob sich Chat oder Projekt änderten.
  let seen = '';
  const look = () => {
    const now = `${currentChatId()}|${chatProjectName()}`;
    if (waiting || now !== seen) { seen = now; void follow({chosen: waiting}); }
  };
  window.addEventListener(CHATS_CHANGED, () => window.setTimeout(look));
  void loadProjects(true).then(look);
  window.setInterval(look, 1500);
}

// Der gezeigte Chat steht wieder vorn, nicht die Seite seines Projekts.
function showChat() {
  state.open = false;
  return follow({chosen: true});
}

window.myaiProjectPlace = {open: openProject, create: newProject, leave, showSection, beside, showChat, newChat, newChatFor, shown: () => state.open,
  project: () => state.project, areaProjects};

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, {once: true});
else init();
