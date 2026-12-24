// Handy-Leiste (O1 Paket 3a): am Handy steht unten eine feste Leiste mit vier Reitern – Chat, Projekte,
// Dateien (Dokumente, Galerie) und Mehr (Mail, Kalender, To-dos, Kontakte, Gehirn, Automationen, Suche,
// Einstellungen, Konto, Bereiche installierter Pakete). Wischen nach links oder rechts wechselt den Reiter. Langes Drücken auf „Dateien“ zeigt
// zuletzt Benutztes. Die Bereiche sind die echten Anwendungen; die Leiste öffnet sie nur über deren eigene Wege.
// Namen von Chats, Projekten und Dateien sind fremde Daten: sie werden nur als Text eingesetzt.

import { openWorkspace } from './myaiShell.js?v=20261224v56';
import { createProject, loadProjects, relativeTime, showProject } from './myaiChatHome.js?v=20261224v56';
import { topPortalZ } from './toolWindowZOrder.js?v=20261210v10';
import { CHATS_CHANGED, openChats } from './myaiOpenChats.js?v=20261210v1';
import { packageAreas } from './myaiExtensions.js';

const PHONE = window.matchMedia('(max-width: 768px)');
const ORDER = ['chat', 'projects', 'files', 'more'];
const LABEL = {chat: 'Chat', projects: 'Projekte', files: 'Dateien', more: 'Mehr'};
const ICON = {
  chat: '<path d="M21 15a2 2 0 0 1-2 2H8l-5 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2Z"/>',
  projects: '<path d="M3 6h6l2 2h10v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  files: '<path d="M6 2h8l4 4v16H6Z"/><path d="M14 2v5h5M9 12h6M9 16h6"/>',
  more: '<circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/>',
  mail: '<rect x="2" y="4" width="20" height="16" rx="3"/><path d="m3 7 8 5.2a2 2 0 0 0 2 0L21 7"/>',
  calendar: '<rect x="3" y="4" width="18" height="17" rx="3"/><path d="M8 2v4M16 2v4M3 10h18"/>',
  tasks: '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="m8 12 2.5 2.5L16 9"/>',
  contacts: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
  brain: '<path d="M12 5a3 3 0 1 0-6 0 4 4 0 0 0-2.5 6 4 4 0 0 0 .5 6.5A4 4 0 1 0 12 18Z"/><path d="M12 5a3 3 0 1 1 6 0 4 4 0 0 1 2.5 6 4 4 0 0 1-.5 6.5A4 4 0 1 1 12 18Z"/><path d="M12 5v13"/>',
  automations: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z"/>',
  gallery: '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  extensions: '<path d="M10 4a2 2 0 0 1 4 0v2h4v4h2a2 2 0 0 1 0 4h-2v4h-4v-2a2 2 0 0 0-4 0v2H6v-4H4a2 2 0 0 1 0-4h2V6h4Z"/>',
};
// Was unter „Mehr“ steht: dieselben Bereiche wie im Seitenmenü am PC, dazu Suche und Einstellungen.
const MORE = [
  {key: 'mail', label: 'Mail', run: () => workspace('mail'), dot: 'myai-mail-dot'},
  {key: 'calendar', label: 'Kalender', run: () => workspace('calendar')},
  {key: 'tasks', label: 'To-dos', run: () => workspace('tasks'), dot: 'myai-tasks-dot'},
  {key: 'contacts', label: 'Kontakte', run: () => workspace('contacts')},
  {key: 'brain', label: 'Wissen und Verhalten', run: () => workspace('brain'), dot: 'myai-brain-dot'},
  {key: 'automations', label: 'Automationen', run: () => workspace('automations')},
  {key: 'extensions', overlay: true, label: 'Erweiterungen', run: () => clickId('myai-nav-extensions'), only: 'myai-nav-extensions'},
  {key: 'search', overlay: true, label: 'Suche', run: () => clickId('sidebar-search-btn')},
  {key: 'settings', overlay: true, label: 'Einstellungen', run: () => clickId('user-bar-settings')},
];
const FILES = {documents: 'Dokumente', gallery: 'Galerie'};
const FILES_KEY = 'myai-phone-files';
const LONG_PRESS_MS = 500;
// Wischen nie in Eingabefeldern, Karten, Kalender, Fotos und allem, was selbst seitlich läuft oder eigene Reiter hat.
const NO_SWIPE = 'input, textarea, select, [contenteditable="true"], .chat-input-bar, .myai-chat-card, .myai-mini-mail,'
  + ' .myai-mini-calendar, #calendar-modal, #gallery-modal, canvas, pre, table, dialog, [data-no-swipe],'
  + ' #myai-phone-bar, #myai-phone-sheet, #myai-tabbar, #myai-phone-files';
const BAR_MODALS = '#email-lib-modal, #doclib-modal, #myai-organizer-modal, #memory-modal, #myai-contacts-modal, #myai-automations-modal';
const INNER_TABS = '.memory-tabs';

const state = {page: '', projects: [], filesApp: readFilesApp(), sheet: '', suppressClick: false};
let bar = null;
let page = null;
let filesSwitch = null;
let sheet = null;
let newChatButton = null;

const byId = id => document.getElementById(id);
const body = () => document.body;
const clickId = id => byId(id)?.click();
const svg = name => `<svg viewBox="0 0 24 24" aria-hidden="true">${ICON[name]}</svg>`;

function readFilesApp() {
  try { return localStorage.getItem(FILES_KEY) === 'gallery' ? 'gallery' : 'documents'; } catch (_) { return 'documents'; }
}

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function workspace(name) {
  document.querySelector(`.myai-primary-nav [data-myai-workspace="${name}"]`)?.click();
}

function visible(node) {
  return Boolean(node) && !node.classList.contains('hidden') && node.getClientRects().length > 0
    && getComputedStyle(node).display !== 'none';
}

function contactsOpen() {
  return visible(byId('myai-contacts-modal'));
}

// ---------------------------------------------------------------- Welcher Reiter ist an?

function activeTab() {
  if (state.page) return state.page;
  const shown = body().dataset.myaiArea || (body().dataset.myaiEmbedded ? 'chat' : body().dataset.myaiWorkspace || 'chat');
  if (shown === 'documents' || shown === 'gallery') return 'files';
  if (['mail', 'calendar', 'tasks', 'contacts', 'brain', 'automations'].includes(shown) || shown.startsWith('package:')
    || contactsOpen()) return 'more';
  if (shown === 'chat' && body().dataset.myaiProject) return body().dataset.myaiProjectArea ? 'more' : 'projects';
  return 'chat';
}

function render() {
  if (!bar) return;
  const active = activeTab();
  if (body().dataset.myaiPhoneTab !== active) body().dataset.myaiPhoneTab = active;
  const projectsLink = byId('myai-sidebar-all-projects');
  if (state.page === 'projects') projectsLink?.setAttribute('aria-current', 'page');
  else projectsLink?.removeAttribute('aria-current');
  bar.querySelectorAll('[data-phone-tab]').forEach(button => {
    const on = button.dataset.phoneTab === active;
    button.classList.toggle('is-active', on);
    if (on) button.setAttribute('aria-current', 'page'); else button.removeAttribute('aria-current');
  });
  page.hidden = !state.page;
  page.querySelectorAll('[data-phone-page]').forEach(part => { part.hidden = part.dataset.phonePage !== state.page; });
  const files = active === 'files' ? (body().dataset.myaiWorkspace === 'gallery' ? 'gallery' : 'documents') : '';
  // Nur ein offener Reiter (Dokument) braucht den Platz selbst; über den Listen steht der Umschalter, mit Reitern darunter.
  filesSwitch.hidden = !files || body().dataset.myaiEmbedded === 'document';
  filesSwitch.querySelectorAll('[data-phone-files]').forEach(button => {
    button.setAttribute('aria-selected', String(button.dataset.phoneFiles === files));
  });
  const news = openChats.all().some(chat => chat.mark && chat !== openChats.shown());
  bar.querySelector('[data-phone-tab="chat"]')?.classList.toggle('has-dot', news);
  const dot = MORE.some(item => item.dot && byId(item.dot)?.classList.contains('visible'));
  bar.querySelector('[data-phone-tab="more"]')?.classList.toggle('has-dot', dot);
  page.querySelectorAll('[data-phone-more]').forEach(row => {
    const item = MORE.find(entry => entry.key === row.dataset.phoneMore);
    row.classList.toggle('has-dot', Boolean(item?.dot && byId(item.dot)?.classList.contains('visible')));
  });
}

// ---------------------------------------------------------------- Reiter wählen

function leaveProjectView() {
  if (window.myaiProjectPlace?.shown?.()) void window.myaiProjectPlace.showChat();
}

async function select(tab) {
  closeSheet();
  if (tab === 'chat') {
    state.page = '';
    leaveProjectView();
    if (body().dataset.myaiWorkspace !== 'chats') {
      await openWorkspace('chats', {focusComposer: false});
    }
  } else if (tab === 'projects') {
    leaveProjectView();
    await openWorkspace('chat', {focusComposer: false});
    state.page = 'projects';
    void renderProjects();
  } else if (tab === 'files') {
    state.page = '';
    leaveProjectView();
    if (!['documents', 'gallery'].includes(body().dataset.myaiWorkspace) || body().dataset.myaiEmbedded) {
      await openFiles(state.filesApp);
    }
  } else if (tab === 'more') {
    leaveProjectView();
    await openWorkspace('chat', {focusComposer: false});
    window.myaiContacts?.close?.();
    state.page = 'more';
    renderAccount();
  }
  render();
}

async function openFiles(app) {
  state.filesApp = app;
  try { localStorage.setItem(FILES_KEY, app); } catch (_) {}
  state.page = '';
  workspace(app);
  render();
}

function go(step) {
  const index = ORDER.indexOf(activeTab());
  const next = ORDER[index + step];
  if (next) void select(next);
}

// ---------------------------------------------------------------- Seiten „Projekte“ und „Mehr“

function row({icon, title, meta = '', data = {}}) {
  const button = el('button', 'myai-phone-row');
  button.type = 'button';
  Object.entries(data).forEach(([key, value]) => { button.dataset[key] = value; });
  button.innerHTML = `<span class="myai-phone-row-icon">${svg(icon)}</span><span class="myai-phone-row-copy"><strong></strong>${meta ? '<small></small>' : ''}</span>`;
  button.querySelector('strong').textContent = title;
  if (meta) button.querySelector('small').textContent = meta;
  return button;
}

function projectMeta(project) {
  const count = Number(project.chat_count || 0);
  return [`${count} ${count === 1 ? 'Chat' : 'Chats'}`, project.updated_at ? relativeTime(project.updated_at) : ''].filter(Boolean).join(' · ');
}

async function renderProjects() {
  const part = page.querySelector('[data-phone-page="projects"]');
  const list = part.querySelector('[data-phone-projects]');
  const message = part.querySelector('[data-phone-projects-empty]');
  try {
    state.projects = (await loadProjects()).slice()
      .sort((a, b) => a.name.localeCompare(b.name, 'de'));
    list.replaceChildren(...state.projects.map(project => row({
      icon: 'projects', title: project.name, meta: projectMeta(project), data: {phoneProject: project.id || project.name},
    })));
    message.textContent = 'Noch keine Projekte.';
    message.hidden = state.projects.length > 0;
  } catch (_) {
    message.textContent = 'Projekte konnten nicht geladen werden.';
    message.hidden = false;
  }
}

async function openProjectById(id) {
  const project = state.projects.find(item => (item.id || item.name) === id);
  if (!project) return;
  await showProject(project);
  if (body().hasAttribute('data-myai-project-view')) state.page = '';
  render();
}

async function addProject() {
  await createProject();
  if (body().hasAttribute('data-myai-project-view')) state.page = '';
  render();
}

function renderAccount() {
  const account = page.querySelector('[data-phone-account]');
  if (!account) return;
  account.querySelector('strong').textContent = byId('user-bar-name')?.textContent?.trim() || 'Konto';
  const avatar = account.querySelector('.myai-phone-avatar');
  avatar.textContent = byId('user-bar-avatar')?.textContent?.trim() || '';
}

function buildPage() {
  page = el('section', 'myai-phone-page');
  page.id = 'myai-phone-page';
  page.hidden = true;
  page.setAttribute('aria-label', 'Bereich');

  const projects = el('div', 'myai-phone-page-part');
  projects.dataset.phonePage = 'projects';
  const head = el('div', 'myai-phone-page-head');
  head.append(el('h2', '', 'Projekte'));
  const add = el('button', 'myai-phone-primary', '＋ Neues Projekt');
  add.type = 'button';
  add.dataset.phoneNewProject = '';
  head.append(add);
  const empty = el('p', 'myai-phone-empty');
  empty.dataset.phoneProjectsEmpty = '';
  empty.hidden = true;
  const list = el('div', 'myai-phone-list');
  list.dataset.phoneProjects = '';
  projects.append(head, empty, list);

  const more = el('div', 'myai-phone-page-part');
  more.dataset.phonePage = 'more';
  const moreHead = el('div', 'myai-phone-page-head');
  moreHead.append(el('h2', '', 'Mehr'));
  const account = el('button', 'myai-phone-row myai-phone-account');
  account.type = 'button';
  account.dataset.phoneAccount = '';
  account.innerHTML = '<span class="myai-phone-avatar" aria-hidden="true"></span><span class="myai-phone-row-copy"><strong>Konto</strong><small>Profil, Passwort, Abmelden</small></span>';
  const moreList = el('div', 'myai-phone-list');
  moreList.append(...MORE.map(item => {
    const button = row({icon: item.key, title: item.label, data: {phoneMore: item.key}});
    button.insertAdjacentHTML('beforeend', '<span class="myai-phone-dot" aria-hidden="true"></span>');
    return button;
  }));
  // Bereiche installierter Pakete stehen hinter den festen Bereichen (myaiExtensions.js).
  const areas = el('div', 'myai-phone-list');
  areas.dataset.phoneAreas = '';
  more.append(moreHead, account, moreList, areas);

  page.append(projects, more);
  page.addEventListener('click', event => {
    if (event.target.closest('[data-phone-new-project]')) { void addProject(); return; }
    const project = event.target.closest('[data-phone-project]');
    if (project) { void openProjectById(project.dataset.phoneProject); return; }
    // Konto, Automationen, Suche und Einstellungen gehen als Fenster über „Mehr“ auf; geschlossen ist man wieder dort.
    if (event.target.closest('[data-phone-account]')) { clickId('user-bar-profile'); return; }
    const area = event.target.closest('[data-phone-area]')?.dataset.phoneArea;
    if (area) {
      state.page = '';
      render();
      workspace('package:' + area);
      window.requestAnimationFrame(render);
      return;
    }
    const item = MORE.find(entry => entry.key === event.target.closest('[data-phone-more]')?.dataset.phoneMore);
    if (!item) return;
    if (item.overlay) { item.run(); return; }
    state.page = '';
    render();
    item.run();
    window.requestAnimationFrame(render);
  });
  byId('chat-container').append(page);
}

// Eine Zeile mit ``only`` steht unter „Mehr“ nur, wenn ihr Eintrag im Seitenmenü für diese Person da ist.
function renderEntries() {
  for (const item of MORE) {
    if (!item.only) continue;
    const row = page?.querySelector(`[data-phone-more="${item.key}"]`);
    if (row) row.hidden = byId(item.only)?.hidden !== false;
  }
}

function renderAreas() {
  const list = page?.querySelector('[data-phone-areas]');
  if (!list) return;
  list.replaceChildren(...packageAreas().map(area => {
    const button = row({icon: 'more', title: area.name, data: {phoneArea: area.id}});
    button.querySelector('.myai-phone-row-icon').replaceChildren(area.icon());
    return button;
  }));
}

// ---------------------------------------------------------------- Langes Drücken: zuletzt Benutztes

function closeSheet() {
  if (!sheet || sheet.hidden) return;
  sheet.hidden = true;
  state.sheet = '';
  if (bar) bar.style.zIndex = '';
  bar?.querySelectorAll('[aria-expanded="true"]').forEach(button => button.setAttribute('aria-expanded', 'false'));
}

async function recentDocuments() {
  try {
    const response = await fetch('/api/documents/library?sort=recent&limit=6', {credentials: 'same-origin', cache: 'no-store'});
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return (await response.json()).documents || [];
  } catch (_) {
    return [];
  }
}

async function sheetRows(tab) {
  if (tab === 'files') {
    const documents = await recentDocuments();
    return {title: 'Zuletzt benutzt', rows: [
      ...documents.map(doc => ({icon: 'files', title: doc.title || 'Dokument ohne Titel',
        meta: doc.updated_at ? relativeTime(doc.updated_at) : '',
        run: () => { state.page = ''; leaveProjectView(); render(); void window.documentModule?.openLibraryDocument?.(doc); }})),
      {icon: 'files', title: 'Alle Dokumente', run: () => void openFiles('documents')},
      {icon: 'gallery', title: 'Galerie', run: () => void openFiles('gallery')},
    ], empty: documents.length ? '' : 'Noch keine Dokumente.'};
  }
  return null;
}

async function openSheet(tab, anchor) {
  const content = await sheetRows(tab);
  if (!content) return;
  if (!sheet) {
    sheet = el('div', 'myai-phone-sheet');
    sheet.id = 'myai-phone-sheet';
    sheet.hidden = true;
    sheet.setAttribute('role', 'dialog');
    sheet.innerHTML = '<div class="myai-phone-sheet-backdrop" data-phone-sheet-close></div><div class="myai-phone-sheet-panel"><h3></h3><p class="myai-phone-empty" hidden></p><div class="myai-phone-list"></div></div>';
    sheet.addEventListener('click', event => {
      if (event.target.closest('[data-phone-sheet-close]')) { closeSheet(); return; }
      const button = event.target.closest('[data-phone-sheet-row]');
      if (!button) return;
      const action = sheet.actions?.[Number(button.dataset.phoneSheetRow)];
      closeSheet();
      action?.();
    });
    document.body.append(sheet);
  }
  sheet.querySelector('h3').textContent = content.title;
  sheet.setAttribute('aria-label', content.title);
  const empty = sheet.querySelector('.myai-phone-empty');
  empty.textContent = content.empty;
  empty.hidden = !content.empty;
  sheet.actions = content.rows.map(item => item.run);
  sheet.querySelector('.myai-phone-list').replaceChildren(...content.rows.map((item, index) =>
    row({icon: item.icon, title: item.title, meta: item.meta || '', data: {phoneSheetRow: String(index)}})));
  state.sheet = tab;
  sheet.dataset.tab = tab;
  // Fenster steigen beim Nach-vorn-Holen immer höher (toolWindowZOrder.js): die Liste liegt über allen, die Leiste darüber.
  const z = topPortalZ();
  sheet.style.zIndex = String(z);
  if (bar) bar.style.zIndex = String(z + 1);
  sheet.hidden = false;
  anchor?.setAttribute('aria-expanded', 'true');
  sheet.querySelector('[data-phone-sheet-row]')?.focus({preventScroll: true});
}

// ---------------------------------------------------------------- Leiste

function wireLongPress(button) {
  let timer = 0;
  let start = null;
  const cancel = () => { window.clearTimeout(timer); timer = 0; start = null; };
  button.addEventListener('pointerdown', event => {
    if (event.button > 0) return;
    cancel();
    start = {x: event.clientX, y: event.clientY};
    timer = window.setTimeout(() => {
      timer = 0;
      state.suppressClick = true;
      void openSheet(button.dataset.phoneTab, button);
    }, LONG_PRESS_MS);
  });
  button.addEventListener('pointermove', event => {
    if (start && Math.hypot(event.clientX - start.x, event.clientY - start.y) > 10) cancel();
  });
  ['pointerup', 'pointercancel', 'pointerleave'].forEach(type => button.addEventListener(type, cancel));
  // Kein Kontextmenü des Browsers beim langen Drücken.
  button.addEventListener('contextmenu', event => event.preventDefault());
}

function buildBar() {
  bar = el('nav', 'myai-phone-bar');
  bar.id = 'myai-phone-bar';
  bar.setAttribute('aria-label', 'Bereiche');
  bar.append(...ORDER.map(tab => {
    const button = el('button', 'myai-phone-tab');
    button.type = 'button';
    button.dataset.phoneTab = tab;
    if (tab === 'files') {
      wireLongPress(button);
      button.setAttribute('aria-haspopup', 'dialog');
      button.setAttribute('aria-expanded', 'false');
    }
    button.innerHTML = `${svg(tab)}<span>${LABEL[tab]}</span><span class="myai-phone-dot" aria-hidden="true"></span>`;
    return button;
  }));
  bar.addEventListener('click', event => {
    const button = event.target.closest('[data-phone-tab]');
    if (!button) return;
    if (state.suppressClick) { state.suppressClick = false; return; }
    const tab = button.dataset.phoneTab;
    void select(tab);
  });
  document.body.append(bar);

  // Dateien: Dokumente und Galerie, umschaltbar oben.
  filesSwitch = el('div', 'myai-phone-files');
  filesSwitch.id = 'myai-phone-files';
  filesSwitch.hidden = true;
  filesSwitch.setAttribute('role', 'tablist');
  filesSwitch.setAttribute('aria-label', 'Dateien');
  filesSwitch.append(...Object.entries(FILES).map(([app, label]) => {
    const button = el('button', '', label);
    button.type = 'button';
    button.setAttribute('role', 'tab');
    button.dataset.phoneFiles = app;
    return button;
  }));
  filesSwitch.addEventListener('click', event => {
    const app = event.target.closest('[data-phone-files]')?.dataset.phoneFiles;
    if (app && body().dataset.myaiWorkspace !== app) void openFiles(app);
  });
  document.body.append(filesSwitch);
}

// Oben im Chat: „＋ Neuer Chat“ (am Handy; im Projekt hat die Leiste des Projekts ihren eigenen).
function buildNewChat() {
  const top = document.querySelector('#chat-container .chat-top-bar');
  if (!top) return;
  newChatButton = el('button', 'myai-phone-new-chat');
  newChatButton.type = 'button';
  newChatButton.id = 'myai-phone-new-chat';
  newChatButton.innerHTML = `${svg('plus')}<span>Neuer Chat</span>`;
  newChatButton.addEventListener('click', () => clickId('sidebar-new-chat-btn'));
  top.append(newChatButton);

}

// ---------------------------------------------------------------- Wischen

function scrollsSideways(node) {
  for (let item = node; item && item !== document.body; item = item.parentElement) {
    const style = getComputedStyle(item);
    if (/(auto|scroll)/.test(style.overflowX) && item.scrollWidth > item.clientWidth + 2) return true;
  }
  return false;
}

function swipeAllowed(target) {
  if (!PHONE.matches || !(target instanceof Element) || target.closest(NO_SWIPE)) return false;
  if (sheet && !sheet.hidden) return false;
  if (document.querySelector('dialog[open]')) return false;
  const modal = target.closest('.modal');
  // In anderen Fenstern (Einstellungen, Fragen …) wischt die Leiste nicht.
  if (modal && !modal.matches(BAR_MODALS)) return false;
  if (!modal && target.closest('[role="dialog"], [aria-modal="true"]')) return false;
  return !scrollsSideways(target);
}

// Hat das Fenster eigene Reiter (Automationen), blättert Wischen erst dort (app.js);
// erst am letzten bzw. ersten eigenen Reiter geht es zum nächsten Leisten-Reiter.
function innerTabs(target) {
  const shown = node => node.checkVisibility();
  const strip = [...(target.closest('.modal')?.querySelectorAll(INNER_TABS) || [])].find(shown);
  const tabs = strip ? [...strip.querySelectorAll('.memory-tab')].filter(shown) : [];
  if (tabs.length < 2) return null;
  const index = Math.max(0, tabs.findIndex(tab => tab.classList.contains('active')));
  return {first: index === 0, last: index === tabs.length - 1};
}

function wireSwipe() {
  let start = null;
  document.addEventListener('touchstart', event => {
    start = event.touches.length === 1 && swipeAllowed(event.target)
      ? {x: event.touches[0].clientX, y: event.touches[0].clientY, at: Date.now(), inner: innerTabs(event.target)} : null;
  }, {passive: true});
  document.addEventListener('touchmove', event => {
    if (!start) return;
    if (event.touches.length !== 1) { start = null; return; }
    const dx = Math.abs(event.touches[0].clientX - start.x);
    const dy = Math.abs(event.touches[0].clientY - start.y);
    if (!start.sideways) {
      if (dx < 10 && dy < 10) return;
      // Nach oben/unten blättert die Seite; seitwärts gehört die Geste der Leiste, nicht dem Browser („Zurück“).
      if (dy >= dx) { start = null; return; }
      start.sideways = true;
    }
    if (event.cancelable) event.preventDefault();
  }, {passive: false});
  document.addEventListener('touchend', event => {
    const from = start;
    start = null;
    const point = event.changedTouches[0];
    if (!from || !point || Date.now() - from.at > 800) return;
    const dx = point.clientX - from.x;
    const dy = point.clientY - from.y;
    if (Math.abs(dx) < 70 || Math.abs(dx) < Math.abs(dy) * 2) return;
    if (from.inner && !(dx < 0 ? from.inner.last : from.inner.first)) return;
    // Daumen nach links: der Reiter rechts daneben, wie beim Blättern.
    go(dx < 0 ? 1 : -1);
  }, {passive: true});
}

// ---------------------------------------------------------------- Tastatur

// Beim Tippen geht am Handy die Tastatur auf: die Seite wird deutlich niedriger. Dann tritt die Leiste zur Seite.
// Ein Feld, das nur den Fokus hat (ohne Tastatur), lässt sie stehen.
const TYPING = 'textarea, [contenteditable="true"], input:not([type="checkbox"], [type="radio"], [type="button"], [type="submit"],'
  + ' [type="reset"], [type="range"], [type="file"], [type="color"])';
const room = {height: 0, width: 0};

function syncTyping() {
  const height = Math.round(window.visualViewport?.height || window.innerHeight);
  const field = PHONE.matches && Boolean(document.activeElement?.matches?.(TYPING));
  if (window.innerWidth !== room.width) { room.width = window.innerWidth; room.height = height; }
  if (!field) room.height = height;
  const typing = field && height < room.height - 120;
  if (body().classList.contains('myai-phone-typing') !== typing) body().classList.toggle('myai-phone-typing', typing);
}

function wireTyping() {
  document.addEventListener('focusin', syncTyping);
  document.addEventListener('focusout', () => window.setTimeout(syncTyping, 0));
  window.visualViewport?.addEventListener('resize', syncTyping);
  window.addEventListener('resize', syncTyping);
  syncTyping();
}

// ---------------------------------------------------------------- Start

function onEscape(event) {
  if (event.key !== 'Escape') return;
  if (sheet && !sheet.hidden) {
    event.preventDefault();
    event.stopImmediatePropagation();
    closeSheet();
  } else if (state.page && !document.querySelector('.modal:not(.hidden) > .modal-content, dialog[open], #search-overlay:not(.hidden)')) {
    // Android „Zurück“ auf „Projekte“ oder „Mehr“ führt zum Chat.
    event.preventDefault();
    event.stopImmediatePropagation();
    state.page = '';
    render();
  }
}

function init() {
  if (bar) return;
  buildBar();
  buildPage();
  byId('myai-sidebar-all-projects')?.addEventListener('click', () => void select('projects'));
  buildNewChat();
  wireSwipe();
  wireTyping();
  render();
  window.addEventListener('myai:workspace-changed', event => {
    // Ein Bereich, der von woanders aufgeht (Suche, Karte im Chat …), schließt die Seiten der Leiste.
    if (event.detail?.workspace && event.detail.workspace !== 'chat') state.page = '';
    render();
  });
  window.addEventListener('myai:project-opened', () => {
    state.page = '';
    render();
  });
  window.addEventListener('myai:session-changed', () => {
    if (state.page) { state.page = ''; }
    render();
  });
  window.addEventListener(CHATS_CHANGED, render);
  window.addEventListener('myai:extensions-changed', renderAreas);
  window.addEventListener('myai:extension-entry', renderEntries);
  renderAreas();
  renderEntries();
  window.addEventListener('myai:projects-updated', () => { if (state.page === 'projects') void renderProjects(); });
  window.addEventListener('keydown', onEscape, true);
  const observer = new MutationObserver(() => window.requestAnimationFrame(render));
  observer.observe(document.body, {attributes: true, attributeFilter: ['class', 'data-myai-workspace', 'data-myai-embedded', 'data-myai-project-view', 'data-myai-project-area', 'data-myai-area', 'data-myai-tabs']});
  for (const item of MORE) {
    const dot = item.dot && byId(item.dot);
    if (dot) observer.observe(dot, {attributes: true, attributeFilter: ['class']});
  }
  PHONE.addEventListener?.('change', () => { if (!PHONE.matches) { state.page = ''; closeSheet(); } render(); });
}

window.myaiPhoneBar = {select, openSheet, active: activeTab};

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, {once: true});
else init();
