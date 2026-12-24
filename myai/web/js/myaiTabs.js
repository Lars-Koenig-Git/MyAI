// Gemeinsame Reiterleiste für das geöffnete Projekt, den Chat oder einen Bereich.

import { closeWorkspace, openWorkspace, workspaceOpen } from './myaiShell.js?v=20261224v56';
import calendarModule from './calendar.js?v=20261224v56';
import myaiOrganizer from './myaiOrganizer.js?v=20261223v51';
import dragSortModule from './dragSort.js?v=20261208v1';
import { topPortalZ } from './toolWindowZOrder.js?v=20261210v10';
import {
  CHAT_TAB, CONTENT_TABS, MAX_SIDE, PIN_WIDTH_KEY, TAB_APPS, addTab, closeTab, extensionTab, findTab, forgetModel, loadModel, moveTab, tablesTab,
  openOrCreate, orderTabs, orphanedTabs, pickSetting, pinTab, replaceDocumentIn, replaceStoredDocument, saveModel, setTabView, sweepDrafts, sweepModels, tabLabel, touchModel, touchTab, unpinTab,
} from './myaiTabsModel.js?v=20261223v51';
import { tableTitle } from './myaiTables.js?v=20261224v56';
import { areaName, areaOf, extensions, extensionsFor, hasView, openArea, packageIcon, pageIcon, pageOf, pagesOf, viewTitle } from './myaiExtensions.js';
import { CHATS_CHANGED, openChats } from './myaiOpenChats.js?v=20261210v1';
import { hideSideChat, showSideChat } from './myaiSideChat.js?v=20261224v56';
import { MINI_EVENTS } from './myaiMiniLive.js?v=20261205v7';
import { CHAT_DELETED_EVENT } from './myaiFetch.js?v=20261212v1';

const WORKSPACE = {mail: 'mail', calendar: 'calendar', tasks: 'tasks', documents: 'documents', contacts: 'contacts', gallery: 'gallery',
  brain: 'brain', automations: 'automations', terminal: 'terminal'};
const ICONS = {
  folder: '<path d="M3 6h6l2 2h10v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  chat: '<path d="M21 15a2 2 0 0 1-2 2H8l-5 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2Z"/>',
  mail: '<rect x="2" y="4" width="20" height="16" rx="3"/><path d="m3 7 8 5.2a2 2 0 0 0 2 0L21 7"/>',
  calendar: '<rect x="3" y="4" width="18" height="17" rx="3"/><path d="M8 2v4M16 2v4M3 10h18"/>',
  tasks: '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="m8 12 2.5 2.5L16 9"/>',
  documents: '<path d="M6 2h8l4 4v16H6Z"/><path d="M14 2v5h5M9 12h6M9 16h6"/>',
  contacts: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
  gallery: '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/>',
  brain: '<path d="M12 5a3 3 0 1 0-6 0 4 4 0 0 0-2.5 6 4 4 0 0 0 .5 6.5A4 4 0 1 0 12 18Z"/><path d="M12 5a3 3 0 1 1 6 0 4 4 0 0 1 2.5 6 4 4 0 0 1-.5 6.5A4 4 0 1 1 12 18Z"/><path d="M12 5v13"/>',
  automations: '<path d="M13 2 4 14h7l-1 8 9-12h-7Z"/>',
  terminal: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3M13 15h4"/>',
  left: '<path d="M15 6l-6 6 6 6"/>',
  right: '<path d="M9 6l6 6-6 6"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  close: '<path d="M6 6l12 12M18 6 6 18"/>',
  more: '<circle cx="5" cy="12" r="1.3"/><circle cx="12" cy="12" r="1.3"/><circle cx="19" cy="12" r="1.3"/>',
  side: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M14 4v16"/>',
  document: '<path d="M6 2h8l4 4v16H6Z"/><path d="M14 2v5h5"/>',
  files: '<path d="M3 6h6l2 2h10v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  tabellen: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M3 15h18M9 4v16"/>',
  extension: '<rect x="3" y="3" width="8" height="8" rx="2"/><rect x="3" y="13" width="8" height="8" rx="2"/><rect x="13" y="13" width="8" height="8" rx="2"/><path d="M17 3v8M13 7h8"/>',
  knowledge: '<path d="M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2Z"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M5 19l2-2M17 7l2-2"/>',
};

const MODAL = {mail: 'email-lib-modal', calendar: 'calendar-modal', tasks: 'myai-organizer-modal', documents: 'doclib-modal',
  document: 'doc-editor-pane', contacts: 'myai-contacts-modal', gallery: 'gallery-modal', brain: 'memory-modal', automations: 'myai-automations-modal', terminal: 'myai-terminal-modal', conversation: 'myai-side-chat'};
const PAGE_ID = 'myai-project-view';
const EMBED_VARS = ['--myai-embed-left', '--myai-embed-top', '--myai-embed-width', '--myai-embed-height'];
// Breiten der Fenster rechts, je Anzahl: {"1": [w], "2": [w1, w2]} (früher eine einzelne Zahl für ein Fenster).
const PIN_MIN_WIDTH = 320;
const MAIN_MIN_WIDTH = 392; // 380 für den Chat plus den Spalt um seine Fläche
// So hoch ist am PC der Streifen mit den Reitern über den Flächen; derselbe Wert wie --myai-strip-size in tokens.css.
const STRIP_HEIGHT = 42;
// Der Spalt zwischen den Flächen (Chat, Fenster rechts) und zum Rand; derselbe Wert wie --myai-gap-size in tokens.css.
const PANE_GAP = 8;
const OFFER_HEIGHT = 48;
const GRIP_STEP = 40;
// Ab dieser Breite steht etwas neben dem Chat; wie viele Fenster es sind, sagt der freie Platz (capacity).
const WIDE = window.matchMedia('(min-width: 900px)');
const PHONE = window.matchMedia('(max-width: 768px)');
// Was in einem anderen Chat geschieht, steht als Punkt an seinem Reiter.
const CHAT_STATES = {running: 'antwortet gerade', new: 'neue Antwort', waiting: 'wartet auf dich', error: 'das hat nicht geklappt'};

function icon(name) {
  return `<svg class="myai-tab-icon" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name] || ICONS.documents}</svg>`;
}

function waitFor(find, timeout = 4000) {
  return new Promise(resolve => {
    const end = Date.now() + timeout;
    const look = () => {
      const found = find();
      if (found || Date.now() > end) resolve(found || null);
      else window.setTimeout(look, 40);
    };
    look();
  });
}

// Wie jede Anwendung ihre Ansicht hergibt (capture) und wieder annimmt (apply). Eine leere Ansicht heißt
// „so, wie die Anwendung neu aufgeht“.
const ADAPTERS = {
  mail: {
    reader: () => document.querySelector('#email-lib-modal .myai-mail-reader'),
    capture() { return this.reader()?.myaiView?.get() || null; },
    async apply(view) { (await waitFor(this.reader))?.myaiView?.set(view); },
  },
  calendar: {
    // carry: was ein neuer Reiter vom zuletzt benutzten übernimmt (Suche und Datum nicht).
    // fresh: was ein von MyAI geöffneter Reiter zeigt, damit ein ausgeblendeter Kalender den gezeigten Termin nicht versteckt.
    carry: ['view', 'hiddenCals', 'hiddenTypes', 'important'],
    fresh: {hiddenCals: [], hiddenTypes: [], important: false},
    capture: () => calendarModule.getCalendarView(),
    // Der Kalender geht erst auf, wenn der Knopf im Seitenmenü gewirkt hat; eine Ansicht davor ginge verloren.
    async apply(view) {
      await waitFor(() => calendarModule.isCalendarOpen());
      calendarModule.setCalendarView(view);
    },
  },
  tasks: {
    capture: () => myaiOrganizer.getView(),
    apply: view => myaiOrganizer.applyView(view),
  },
  documents: {
    carry: ['folder', 'sort'],
    capture: () => window.documentModule?.getLibraryView?.() || null,
    async apply(view) {
      await waitFor(() => document.getElementById('doclib-search'));
      window.documentModule?.setLibraryView?.(view);
    },
  },
  contacts: {
    capture: () => window.myaiContacts?.getView?.() || null,
    async apply(view) {
      await waitFor(() => document.getElementById('myai-contacts-search'));
      await window.myaiContacts?.setView?.(view);
    },
  },
  // Die Galerie behält Suche und Filter selbst, solange das Programm läuft.
  gallery: {
    capture: () => null,
    async apply() { await waitFor(() => document.getElementById('gallery-modal')); },
  },
  // Gehirn and Automationen (AU10) open as they always do; their content is the same everywhere.
  brain: {
    capture: () => null,
    async apply() { await waitFor(() => document.getElementById('memory-modal')?.checkVisibility()); },
  },
  automations: {
    capture: () => null,
    async apply() { await waitFor(() => window.myaiAutomationsArea?.isOpen()); },
  },
  terminal: {
    capture: () => null,
    async apply() { await waitFor(() => window.myaiTerminalArea?.isOpen()); },
  },
};

// Stellen: Hauptfläche (main) und, am PC, die angehefteten Fenster rechts (panes, von links nach rechts). Jede Stelle zeigt
// höchstens einen Reiter.
const state = {
  project: null, area: '', chatId: null,
  // Der gezeigte Chat (myaiOpenChats.js); ein neuer hat noch keine Kennung. `unsaved`: die Fenster solcher Chats.
  key: '',
  front: '',
  unsaved: new Map(),
  // Die Reiter der Bereiche (Dokumente, Mail …) gelten, solange das Programm läuft.
  areas: new Map(),
  model: loadModel(localStorage, null),
  active: CHAT_TAB,
  // Was der erste Reiter eines Vorhabens zeigt: eine feste Seite ({tile}), Dateien, Wissen oder Einstellungen ({app}); null: seine Übersicht.
  page: null,
  // Die Seite davor: öffnet sich gleich danach eine behaltene Ansicht, bleibt der erste Reiter, wo man war.
  before: null,
  main: null,
  panes: [],
  // Das Fenster, das gerade aufgeht.
  opening: '',
  // Ein Chat oder eine Projektseite rechts: dann tauschen Hauptfläche und Fenster die Seiten.
  flipped: false,
  ready: new Set(),
  offers: new Map(),
  last: {},
  chain: Promise.resolve(),
  lastSaved: '',
};
let bar = null;
let strip = null;

const pinHeads = [];
let offerBar = null;
let dragging = false;
let menu = null;
let menuOwner = null;
let observer = null;

const body = () => document.body;
const chatContainer = () => document.getElementById('chat-container');

// Der Chat, mit dem die Seite aufgeht (bis myaiAssistant.js die offenen Chats kennt).
function savedChatId() {
  if (openChats.shown()) return openChats.shown().id;
  try { return sessionStorage.getItem('myai-assistant-session') || null; } catch (_) { return null; }
}

function lookup(id) {
  if (id === CHAT_TAB && state.area) return {id, app: state.area, view: {}};
  if (id === CHAT_TAB && state.project) {
    if (!state.page) return {id, app: 'start', view: {}};
    return state.page.app ? {id, app: state.page.app, view: {}} : {id, app: 'extension', view: {extension: state.project.area, tile: state.page.tile}};
  }
  return findTab(state.model, id);
}

const extensionOf = tab => extensions().find(item => item.id === tab.view.extension);
// Die Pakete, die hierher gehören: im Vorhaben sein eigenes, im normalen Projekt nur solche ohne Bereich.
const ownExtensions = () => (state.project ? extensionsFor(state.project) : extensions());
// Der Reiter eines Bereichs zeigt sich erst und nur, solange sein Paket da ist (nach dem Neuladen lädt die Liste noch).
function offeredTabs() {
  const gone = orphanedTabs(state.model, ownExtensions().map(item => item.id));
  return state.model.tabs.filter(tab => !gone.includes(tab));
}

function ownerId() {
  if (state.area) return null;
  return state.project ? 'project:' + state.project.id : state.chatId;
}

function persist() {
  const text = JSON.stringify(state.model);
  const owner = ownerId();
  if (!owner || text === state.lastSaved) return;
  state.lastSaved = text;
  saveModel(localStorage, owner, state.model);
}

// Wo die Flächen neben dem Seitenmenü beginnen (steht der Chat rechts, ist er um --myai-flip verschoben).
function leftEdge() {
  const left = chatContainer()?.getBoundingClientRect().left || 0;
  return left - (parseFloat(document.documentElement.style.getPropertyValue('--myai-flip')) || 0);
}

// Platz für die Flächen: vom Seitenmenü bis zum rechten Rand.
const room = () => Math.max(0, window.innerWidth - leftEdge());

// Wie viele Fenster rechts neben die Hauptfläche passen (0 am Handy), höchstens MAX_SIDE.
function capacity() {
  if (!WIDE.matches) return 0;
  return Math.max(0, Math.min(MAX_SIDE, Math.floor((room() - MAIN_MIN_WIDTH) / PIN_MIN_WIDTH)));
}

// Die angehefteten Reiter, die gerade rechts stehen: die zuletzt angehefteten, so viele passen, in der Reihenfolge der Leiste.
function shownSide() {
  const cap = capacity();
  const ids = cap ? state.model.side.filter(id => lookup(id)).slice(-cap) : [];
  return [CHAT_TAB, ...offeredTabs().map(tab => tab.id)].filter(id => ids.includes(id));
}

// Was gerade zu sehen ist: die angehefteten Reiter (PC) rechts und der aktive Reiter in der Hauptfläche. Dieselbe
// Anwendung kann nicht zweimal offen sein: dann gewinnt das angeheftete Fenster.
const sectionTab = app => ['start', 'files', 'tabellen', 'knowledge', 'settings', 'extension'].includes(app);
// Die Seite, die myaiProjectPlace.js für diesen Reiter zeigt.
const sectionOf = tab => (tab.app === 'extension'
  ? 'extension:' + tab.view.extension + (tab.view.tile ? '~' + tab.view.tile : '')
  : tab.app === 'tabellen' ? 'tabellen' + (tab.view.tile ? '~' + tab.view.tile : '') : tab.app);

// Was ein Reiter zeigt: „chat“ und „page“ (Projektseite) stehen in der Hauptfläche, „app“ in einem eigenen Fenster.
function kind(id) {
  const app = lookup(id)?.app;
  if (app === 'conversation' || (!app && id === CHAT_TAB)) return 'chat';
  return sectionTab(app) ? 'page' : 'app';
}

// Die linke Fläche, solange rechts eine steht.
const leftTab = () => (flippedNow() ? state.model.side[0] : state.active);
const flippedNow = () => state.flipped && state.model.side.length === 1 && shownSide().length === 1;
// Dasselbe gibt es nur einmal: dieselbe Anwendung, das Dokument, eine Seite des Projekts. Nur Chats gibt es mehrere.
const twins = (a, b) => kind(a) === 'page' ? kind(b) === 'page' : kind(a) === 'app' && lookup(a)?.app === lookup(b)?.app;
const canPin = id => id !== state.active && !shownSide().includes(id) && !twins(id, leftTab());

function desired() {
  const panes = shownSide();
  const apps = panes.map(id => lookup(id).app);
  const tab = lookup(state.active);
  // Ein Bereich ohne weitere Reiter zeigt seine ganze Seite selbst.
  const alone = state.area && state.active === CHAT_TAB && !state.model.tabs.length;
  const own = tab && !alone && tab.app !== 'conversation' && !sectionTab(tab.app);
  return {main: own && !panes.includes(state.active) && !apps.includes(tab.app) ? state.active : null, panes};
}

const openIds = () => [state.main, ...state.panes].filter(Boolean);
const tabOpen = id => Boolean(id) && openIds().includes(id);

function captureTab(id) {
  const tab = id ? lookup(id) : null;
  if (id === CHAT_TAB || !tab || !ADAPTERS[tab.app] || !tabOpen(id) || !state.ready.has(id)) return;
  let view = null;
  try { view = ADAPTERS[tab.app].capture(); } catch (_) { view = null; }
  if (view) {
    setTabView(state.model, tab.id, view);
    rememberSetting(tab.app, view);
    persist();
  }
}

// Ein neuer Reiter startet mit der Einstellung (Ordner, Sortierung, sichtbare Kalender …), die zuletzt benutzt wurde, danach
// gilt seine eigene. Nach dem Neuladen ist das die gemerkte Ansicht eines Reiters derselben Anwendung in diesem Chat.
function rememberSetting(app, view) {
  if (ADAPTERS[app]?.carry) state.last[app] = pickSetting(view, ADAPTERS[app].carry);
}

function startSetting(app) {
  if (state.last[app]) return state.last[app];
  const same = state.model.tabs.filter(tab => tab.app === app && Object.keys(tab.view || {}).length);
  return same.length ? pickSetting(same[same.length - 1].view, ADAPTERS[app]?.carry) : {};
}

function captureEmbedded() {
  for (const id of openIds()) captureTab(id);
}

// ---------------------------------------------------------------- Aufbau der Leiste

// Am linken Rand jedes Fensters rechts: der Griff, mit dem man seine Breite zieht.
function pinHead(index) {
  if (pinHeads[index]) return pinHeads[index];
  const head = document.createElement('div');
  head.className = 'myai-pin-head';
  head.id = index ? `myai-pin-head-${index + 1}` : 'myai-pin-head';
  head.hidden = true;
  head.innerHTML = '<div class="myai-pin-grip" role="separator" aria-orientation="vertical" tabindex="0" title="Ziehen, um die Breite zu ändern" aria-label="Breite des Fensters ändern"></div>';
  document.body.append(head);
  wirePinGrip(head.querySelector('.myai-pin-grip'), index);
  pinHeads[index] = head;
  return head;
}

function ensureBar() {
  if (bar) return bar;
  const container = chatContainer();
  if (!container) return null;
  bar = document.createElement('div');
  bar.className = 'myai-tabbar';
  bar.id = 'myai-tabbar';
  bar.innerHTML = '<div class="myai-tabs" id="myai-tabs-strip" role="tablist" aria-label="Geöffnet" aria-describedby="myai-tabs-keys"></div>'
    + '<span id="myai-tabs-keys" hidden>Pfeiltasten wechseln den Reiter, Strg+Umschalt+Pfeil verschiebt ihn, Entf schließt ihn.</span>'
    + `<button type="button" class="myai-tab-add" id="myai-tab-add" aria-haspopup="menu" aria-expanded="false" aria-label="Öffnen" title="Öffnen">${icon('plus')}</button>
      <button type="button" class="myai-tab-add" id="myai-tab-side" aria-haspopup="menu" aria-label="Nebeneinander">${icon('side')}<span class="myai-tab-add-label">Nebeneinander</span></button>`;
  const topBar = container.querySelector('.chat-top-bar');
  if (topBar) topBar.after(bar); else container.prepend(bar);
  strip = bar.querySelector('#myai-tabs-strip');
  bar.addEventListener('click', onStripClick);
  bar.addEventListener('keydown', onStripKey);
  strip.addEventListener('scroll', markOverflow, {passive: true});
  strip.addEventListener('contextmenu', event => {
    const tab = event.target.closest('[data-tab]');
    if (!tab || tab.dataset.tab === CHAT_TAB) return;
    event.preventDefault();
    openTabMenu(tab.dataset.tab, tab);
  });
  bar.querySelector('#myai-tab-add').addEventListener('click', event => {
    event.stopPropagation();
    openAddMenu(event.currentTarget);
  });
  bar.querySelector('#myai-tab-side').addEventListener('click', event => {
    event.stopPropagation();
    openSideMenu(event.currentTarget);
  });
  // Reiter ziehen (Maus): erst nach ein paar Pixeln, damit ein Klick ein Klick bleibt. Der Chat bleibt vorne.
  dragSortModule.enable('myai-tabs-strip', '.myai-tab', {
    instanceKey: 'myai-tabs',
    axis: 'x',
    threshold: 6,
    touch: false,
    handleSelector: '.myai-tab-main',
    excludeSelector: `[data-tab="${CHAT_TAB}"]`,
    onStart: () => { dragging = true; closeMenu(); },
    onReorder: items => {
      dragging = false;
      if (orderTabs(state.model, items.map(item => item.dataset.tab))) persist();
      render();
      schedule();
      strip.querySelector('.is-active .myai-tab-main')?.focus({preventScroll: true});
    },
  });

  // Der Vorschlag von MyAI für einen Reiter, in dem schon eine eigene Ansicht steht.
  offerBar = document.createElement('div');
  offerBar.className = 'myai-tab-offer';
  offerBar.id = 'myai-tab-offer';
  offerBar.hidden = true;
  offerBar.innerHTML = '<button type="button" class="myai-tab-offer-apply" data-offer="apply"></button>'
    + '<button type="button" class="myai-tab-offer-close" data-offer="dismiss" aria-label="Vorschlag ausblenden" title="Vorschlag ausblenden">'
    + `${icon('close')}</button>`;
  document.body.append(offerBar);
  offerBar.addEventListener('click', event => {
    const action = event.target.closest('[data-offer]')?.dataset.offer;
    const id = offerBar.dataset.tab;
    if (!action || !id) return;
    if (action === 'apply') applyOffer(id); else dismissOffer(id);
  });
  return bar;
}

// Ein Chat heißt, wie er gerade heißt; seine gemerkte Überschrift gilt nur, bis die Chatliste da ist.
function labelOf(tab) {
  if (tab.id === CHAT_TAB) return rootLabel();
  if (tab.app === 'extension') {
    const item = extensionOf(tab);
    return (item && (viewTitle(item.id, state.project?.id, tab.view.tile) || areaName(item))) || tabLabel(state.model, tab);
  }
  if (tab.app === 'tabellen') return tableTitle(state.project?.id, tab.view.tile) || tabLabel(state.model, tab);
  if (tab.app !== 'conversation') return tabLabel(state.model, tab);
  const chat = chatOf(tab);
  return (chat && openChats.label(chat)) || tabLabel(state.model, tab);
}

// Ein Bereich aus dem Menü: Mail, Kalender … oder der Bereich eines installierten Pakets („package:<id>“).
function areaLabel(area) {
  const item = area?.startsWith('package:') && extensions().find(entry => 'package:' + entry.id === area);
  return TAB_APPS[area]?.label || (item ? areaName(item) : '');
}

function rootLabel() {
  const chat = openChats.shown();
  return state.project?.name || areaLabel(state.area) || (chat && openChats.label(chat)) || 'Neuer Chat';
}

const chatOf = tab => (tab.view.session ? openChats.byId(tab.view.session) : openChats.byKey(tab.view.key));

function render() {
  if (!ensureBar() || dragging) return;
  const focused = bar.contains(document.activeElement) ? document.activeElement.closest('.myai-tab')?.dataset : null;
  const {model, project, area} = state;
  const items = [{id: CHAT_TAB, label: rootLabel(), icon: project ? 'folder' : area?.startsWith('package:') ? 'extension' : area || 'chat'},
    ...offeredTabs().map(tab => ({
      id: tab.id, label: labelOf(tab), icon: tab.app === 'conversation' ? 'chat' : tab.app,
      status: tab.app === 'conversation' ? openChats.stateOf(tab.view.session) : '',
    }))];
  bar.hidden = !project && items.length === 1;
  if (bar.hidden) body().removeAttribute('data-myai-tabs'); else body().dataset.myaiTabs = '';
  if (area) body().dataset.myaiArea = area; else body().removeAttribute('data-myai-area');
  bar.querySelector('#myai-tab-side').hidden = !capacity() || items.length === 1;
  const {panes} = desired();
  const active = state.active;
  fillStrip(strip, items.map(item => {
    const selected = item.id === active;
    const holder = document.createElement('div');
    const pinned = panes.includes(item.id);
    holder.className = 'myai-tab' + (selected ? ' is-active' : '') + (pinned ? ' is-pinned' : '');
    holder.dataset.tab = item.id;
    const target = lookup(item.id);
    if (target?.app === 'document') holder.dataset.documentId = target.view.document;
    if (item.status) holder.dataset.state = item.status;
    const main = document.createElement('button');
    main.type = 'button';
    main.className = 'myai-tab-main';
    main.setAttribute('role', 'tab');
    main.setAttribute('aria-selected', String(selected));
    main.tabIndex = selected ? 0 : -1;
    main.innerHTML = `${icon(item.icon)}<span class="myai-tab-label"></span>`;
    main.querySelector('.myai-tab-label').textContent = item.label;
    // A Vorhaben carries the sign of its package's area (Umbaupaket 13).
    const area = item.id === CHAT_TAB && areaOf(project);
    if (area) main.querySelector('svg').replaceWith(packageIcon(area));
    if (item.status) {
      main.querySelector('svg').outerHTML = '<span class="myai-chat-state" aria-hidden="true"></span>';
      main.setAttribute('aria-label', item.label + ', ' + CHAT_STATES[item.status]);
    }
    main.title = item.label;
    holder.append(main);
    if (item.id !== CHAT_TAB) {
      // Das Dokument hat sein ⋯ am Reiter; alle anderen zeigen dasselbe Menü mit der rechten Maustaste.
      if (target?.app === 'document') {
        const more = document.createElement('button');
        more.type = 'button';
        more.className = 'myai-tab-more';
        more.dataset.tabAction = 'menu';
        more.setAttribute('aria-label', `Mehr zu ${item.label}`);
        more.setAttribute('aria-haspopup', 'menu');
        more.innerHTML = icon('more');
        holder.append(more);
      }
      const close = document.createElement('button');
      close.type = 'button';
      close.className = 'myai-tab-close';
      close.dataset.tabAction = 'close';
      close.setAttribute('aria-label', `${item.label} schließen`);
      close.title = `${item.label} schließen`;
      close.innerHTML = icon('close');
      holder.append(close);
    }
    return holder;
  }));
  if (focused?.tab) bar.querySelector(`[data-tab="${CSS.escape(focused.tab)}"] .myai-tab-main`)?.focus({preventScroll: true});
  // Der gezeigte Chat und das gezeigte Fenster kommen in den sichtbaren Teil ihrer Leiste, sobald sie wechseln.
  const front = `${state.key} ${active}`;
  keepFrontInView(front !== state.front);
  state.front = front;
}

// Danach bleiben sie dort, wenn ihre Leiste schmaler oder länger wird; wer sie selbst wegschiebt, behält seine Stelle.
function keepFrontInView(changed) {
  if (changed || state.frontInView) {
    for (const tab of frontTabs()) tab.scrollIntoView?.({block: 'nearest', inline: 'nearest'});
  }
  markOverflow();
}

const frontTabs = () => [...bar.querySelectorAll('.myai-tab.is-active')];

function fillStrip(part, tabs) {
  const left = part.scrollLeft;
  part.replaceChildren(...tabs);
  part.scrollLeft = left;
}

// Sind Reiter seitlich versteckt, blendet die Leiste dort aus: man sieht, dass sie sich schieben lässt.
function markOverflow() {
  for (const part of [strip]) {
    if (!part) continue;
    const room = part.scrollWidth - part.clientWidth;
    part.classList.toggle('has-more-left', room > 2 && part.scrollLeft > 2);
    part.classList.toggle('has-more-right', room > 2 && part.scrollLeft < room - 2);
  }
  state.frontInView = frontTabs().every(tab => {
    const [box, part] = [tab, tab.parentElement].map(node => node.getBoundingClientRect());
    return box.left >= part.left - 1 && box.right <= part.right + 1;
  });
}

// ---------------------------------------------------------------- Bedienung

function onStripClick(event) {
  const holder = event.target.closest('.myai-tab');
  if (!holder) return;
  const action = event.target.closest('[data-tab-action]')?.dataset.tabAction;
  if (action === 'close') { closeHolder(holder); return; }
  if (action === 'menu') { openTabMenu(holder.dataset.tab, holder); return; }
  showHolder(holder);
}

function closeHolder(holder) {
  closeTabById(holder.dataset.tab);
}

function showHolder(holder) {
  activate(holder.dataset.tab);
}

function onStripKey(event) {
  const buttons = [...bar.querySelectorAll('.myai-tab-main')];
  const index = buttons.indexOf(document.activeElement);
  if (index < 0) return;
  const holder = buttons[index].closest('.myai-tab');
  const id = holder.dataset.tab;
  // Strg+Umschalt+Pfeil verschiebt den Reiter, Entf schließt ihn (der Chat bleibt immer vorne und offen).
  if (event.ctrlKey && event.shiftKey && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) {
    event.preventDefault();
    if (id !== CHAT_TAB) shiftTab(id, event.key === 'ArrowLeft' ? -1 : 1);
    return;
  }
  if (event.key === 'Delete' && !event.ctrlKey && !event.altKey && !event.metaKey) {
    event.preventDefault();
    if (!holder.querySelector('.myai-tab-close')) return;
    const next = (buttons[index + 1] || buttons[index - 1])?.closest('.myai-tab').dataset;
    closeHolder(holder);
    if (next) bar.querySelector(`[data-tab="${CSS.escape(next.tab)}"] .myai-tab-main`)?.focus();
    return;
  }
  let target = -1;
  if (event.key === 'ArrowRight') target = (index + 1) % buttons.length;
  else if (event.key === 'ArrowLeft') target = (index - 1 + buttons.length) % buttons.length;
  else if (event.key === 'Home') target = 0;
  else if (event.key === 'End') target = buttons.length - 1;
  if (target < 0) return;
  event.preventDefault();
  buttons[target].focus();
  showHolder(buttons[target].closest('.myai-tab'));
}

// Ein Reiter rückt um step Stellen (−1 nach links, +1 nach rechts); angeheftete Fenster folgen der Reihenfolge der Leiste.
function shiftTab(id, step) {
  closeMenu();
  const index = state.model.tabs.findIndex(tab => tab.id === id);
  if (index < 0 || !moveTab(state.model, id, index + step)) return;
  persist();
  render();
  schedule();
  strip.querySelector(`[data-tab="${CSS.escape(id)}"] .myai-tab-main`)?.focus();
}

// Ein angeheftetes Fenster derselben Anwendung (die es nur einmal gibt) macht Platz: der neue Reiter tritt an seine Stelle.
function replaceTwin(id) {
  const tab = lookup(id);
  const twin = shownSide().find(other => other !== id && lookup(other).app === tab.app);
  if (!twin) return false;
  state.model.side = state.model.side.map(other => (other === twin ? id : other));
  return true;
}

// Links und rechts je eine Fläche. Der Chat oder die Projektseite (es gibt nur eine Hauptfläche) bestimmt, wo diese steht;
// von zwei Chats ist `live` der, in dem man schreibt, den anderen liest man mit.
function arrange(left, right = '', live = left) {
  const alone = !right || right === left || !capacity() || twins(left, right);
  const [first, second] = [kind(left), kind(right)];
  state.flipped = !alone && (second === 'chat' ? first !== 'chat' || live === right : second === 'page' && first !== 'chat');
  state.active = state.flipped ? right : left;
  state.model.side = alone ? [] : [state.flipped ? left : right];
}

// Dieser Reiter kommt nach vorn. Steht etwas daneben, bleibt die rechte Fläche stehen; wer auf sie klickt, sieht sie allein.
function bringToFront(id) {
  touchTab(state.model, id);
  const side = state.model.side;
  if (side.length === 1 && shownSide().length) {
    const left = leftTab();
    const right = left === state.active ? side[0] : state.active;
    if (id === right) arrange(id);
    else if (id === left) arrange(left, right);
    else if (kind(id) === kind(right) && kind(id) !== 'app' && kind(left) !== kind(id)) arrange(left, id, id);
    else arrange(id, right);
    return;
  }
  state.flipped = false;
  state.active = id;
  state.model.side = side.filter(other => other !== id && !twins(other, id));
}

// Im Projekt: die Hauptfläche zeigt die Seite oder den Chat des vorderen Reiters.
function showFront() {
  if (state.project) {
    const tab = lookup(state.active);
    window.myaiProjectPlace?.showSection(sectionTab(tab?.app) ? sectionOf(tab) : 'content');
    if (tab?.app === 'conversation') {
      const chat = chatOf(tab);
      if (chat && chat !== openChats.shown()) window.__myaiShowChat(chat.key);
      else if (!chat && tab.view.session) void window.sessionModule?.selectSession(tab.view.session);
    }
  }
  settle();
}

function settle() {
  persist();
  render();
  schedule();
}

function activate(id) {
  closeMenu();
  if (!lookup(id) && id !== CHAT_TAB) return;
  bringToFront(id);
  showFront();
}

function documentTab(id) {
  return state.model.tabs.find(tab => tab.app === 'document' && tab.view.document === id);
}

function openDocument(id, title) {
  if (!id) return;
  const tab = documentTab(id) || addTab(state.model, 'document');
  dropGoneTabs();
  tab.view = {document: id, title: title || tab.view.title || 'Ohne Titel'};
  const source = lookup(state.active);
  const besideChat = !state.area && ((!state.project && state.active === CHAT_TAB) || source?.app === 'conversation');
  if (capacity() && besideChat) pinTabById(tab.id, state.active);
  else activate(tab.id);
}

function replaceDocument(oldId, id, title) {
  for (const model of [...state.areas.values(), ...state.unsaved.values()]) replaceDocumentIn(model, oldId, id, title);
  replaceStoredDocument(localStorage, oldId, id, title);
  if (!replaceDocumentIn(state.model, oldId, id, title)) return;
  persist(); render(); layout();
}

// Eine feste Seite des Vorhabens im ersten Reiter (null: die Übersicht); steht er schon da, auch neben einem Chat, wechselt nur
// sein Inhalt.
function showPage(page) {
  state.page = page;
  state.before = null;
  if (state.active === CHAT_TAB || shownSide().includes(CHAT_TAB)) {
    closeMenu();
    showFront();
  } else activate(CHAT_TAB);
}

function openProjectSection(app) {
  if (!state.project || !sectionTab(app) || app === 'extension') return;
  if (app === 'start') { showPage(null); return; }
  // Im Vorhaben stehen sie mit den festen Seiten in der Liste und wechseln wie sie im selben Reiter.
  if (pagesOf(state.project.area).length) { showPage({app}); return; }
  const tab = state.model.tabs.find(item => item.app === app) || addTab(state.model, app);
  activate(tab.id);
}

// Ein installierter Bereich als Reiter des Projekts (aus „+“ oder seiner Kachel); mit ``tile`` der Reiter einer
// behaltenen Ansicht (14c).
function openExtension(extensionId, tile = '') {
  const item = ownExtensions().find(entry => entry.id === extensionId);
  if (!item || !state.project?.id) return;
  // ``tile``: the tab of a kept view (its eight digits, 14c) or a named page of the add-on („alle“, Paket 15).
  const named = /^(?:[0-9a-f]{8}|[a-z]{3,20})$/.test(tile) ? tile : '';
  // Die festen Seiten wechseln im ersten Reiter; nur eine behaltene Ansicht bekommt einen eigenen.
  if (state.project.area === extensionId && pageOf(extensionId, named) && !/^[0-9a-f]{8}$/.test(named)) {
    showPage({tile: named});
    return;
  }
  state.page = state.before || state.page;
  const tab = extensionTab(state.model, item, Math.random, named);
  dropGoneTabs();
  activate(tab.id);
}

// Die Tabellen des Projekts als Reiter (aus „+“, aus „Dateien“, einer Kachel oder einem Knopf im Chat); mit ``tile`` der Reiter einer
// behaltenen Ansicht (acht Ziffern) oder „alle“. Hat der Bereich des Vorhabens eine Seite für Tabellen („Zahlen“), öffnet sie sich dort.
function openTables(tile = '') {
  if (!state.project?.id) return;
  const named = /^(?:[0-9a-f]{8}|alle)$/.test(tile) ? tile : '';
  const area = state.project.area ? areaOf(state.project) : null;
  const own = area?.granted ? pagesOf(area.id).find(page => page.views) : null;
  if (own) { openExtension(area.id, named || own.tile); return; }
  state.page = state.before || state.page;
  const tab = tablesTab(state.model, Math.random, named);
  dropGoneTabs();
  activate(tab.id);
}

// Installiert, entfernt oder Zugriff geändert: Reiter entfernter Pakete schließen, die übrigen neu beschriften.
function followExtensions() {
  closeMenu();
  for (const tab of orphanedTabs(state.model, ownExtensions().map(item => item.id))) void closeTabById(tab.id);
  settle();
}

async function closeTabById(id, {released = false} = {}) {
  const tab = lookup(id);
  if (!tab || id === CHAT_TAB) return;
  if (!released && tab.app === 'document' && await window.documentModule?.releaseTabDocument?.(tab.view.document) === false) return;
  if (lookup(id) !== tab) return;

  closeMenu();
  captureTab(id);
  const wasActive = state.active === id;
  const index = state.model.tabs.indexOf(tab);
  // Bleibt nach dem Schließen nur die andere Fläche, steht sie allein da.
  const [beside] = state.model.side;
  const partner = state.flipped || (beside && kind(beside) !== 'app')
    ? (wasActive ? beside : beside === id ? state.active : '') : '';
  if (!closeTab(state.model, id)) return;
  state.offers.delete(id);
  if (partner) {
    arrange(partner);
    showFront();
    return;
  }
  if (wasActive) {
    const left = state.model.tabs[Math.max(0, index - 1)];
    activate(left && !state.model.side.includes(left.id) ? left.id : CHAT_TAB);
    return;
  }
  persist();
  render();
  schedule();
}

// Dieser Reiter kommt rechts neben den linken. Mehr als eines rechts gibt es nur mit Fenstern, nicht mit Chats und Seiten.
function pinTabById(id, left = leftTab()) {
  closeMenu();
  const cap = capacity();
  if (!cap || id === left || shownSide().includes(id)) return;
  const only = state.flipped || [id, ...shownSide()].some(other => kind(other) !== 'app');
  if (!only && replaceTwin(id)) state.flipped = false;
  else if (only || twins(id, left)) {
    if (state.flipped && twins(id, state.model.side[0])) state.model.side = [id];
    else arrange(left, id, id);
  } else {
    // Was nicht mehr daneben passt, geht zurück in die Leiste: der zuerst angeheftete Reiter.
    const shown = shownSide();
    state.model.side = state.model.side.filter(other => shown.includes(other));
    pinTab(state.model, id);
    while (state.model.side.length > cap) state.model.side.shift();
  }
  showFront();
}

function showAlone(id) {
  closeMenu();
  arrange(id);
  showFront();
}

// Ein neuer Reiter kann bei zwölf Reitern den am längsten unbenutzten verdrängt haben: Reste von ihm räumen wir weg.
function dropGoneTabs() {
  for (const id of [...state.offers.keys()]) if (!lookup(id)) state.offers.delete(id);
  if (state.active !== CHAT_TAB && !lookup(state.active)) state.active = CHAT_TAB;
}

function addApp(app, view = {}) {
  const tab = state.model.tabs.find(item => item.app === app) || addTab(state.model, app, {...startSetting(app), ...view});
  dropGoneTabs();
  if (!tab) return null;
  activate(tab.id);
  return tab;
}

// Für Code, der einen Reiter mit Startansicht öffnen will (etwa eine kleine Live-Ansicht im Chat mit „Vergrößern“):
// gibt es die Anwendung in diesem Chat schon, wird nur zu ihr gewechselt. Eine selbst eingegebene Suche bleibt, im
// Reiter steht dann ein Knopf, der die Ansicht von MyAI einsetzt.
export function openTab(app, view = {}, {offerLabel = ''} = {}) {
  captureEmbedded();
  const preferred = openIds().map(id => lookup(id)).find(tab => tab?.app === app)?.id || '';
  const {tab, created, offer, adopted} = openOrCreate(state.model, app, view, Math.random, preferred);
  dropGoneTabs();
  if (!tab) return null;
  if ((created || adopted) && ADAPTERS[tab.app]?.fresh) setTabView(state.model, tab.id, {...ADAPTERS[tab.app].fresh, ...tab.view});
  if (adopted && tabOpen(tab.id) && state.ready.has(tab.id)) void ADAPTERS[tab.app].apply(tab.view);
  if (offer) state.offers.set(tab.id, {view: {...view}, label: String(offerLabel || '').slice(0, 120) || 'Ansicht von MyAI einsetzen'});
  else state.offers.delete(tab.id);
  activate(tab.id);
  return {id: tab.id, created, offered: offer};
}

function applyOffer(id) {
  const tab = lookup(id);
  const offer = state.offers.get(id);
  state.offers.delete(id);
  if (!tab || !offer) { layout(); return; }
  const view = {...tab.view, ...offer.view};
  // Die Mail, die im Reiter gerade offen war, gehört nicht zur Suche von MyAI.
  if (!('open' in offer.view)) delete view.open;
  setTabView(state.model, id, view);
  persist();
  if (tabOpen(id) && state.ready.has(id)) void ADAPTERS[tab.app].apply(view);
  layout();
}

function dismissOffer(id) {
  state.offers.delete(id);
  layout();
}

// ---------------------------------------------------------------- Menüs

// Am Handy dunkelt ein Blatt den Rest ab: ein Tipp daneben schließt nur das Blatt und löst darunter nichts aus.
function swallowTap() {
  const stop = event => { event.preventDefault(); event.stopPropagation(); };
  document.addEventListener('click', stop, {capture: true, once: true});
  setTimeout(() => document.removeEventListener('click', stop, true), 700);
}

function closeMenu() {
  menu?.remove();
  menu = null;
  menuOwner?.setAttribute?.('aria-expanded', 'false');
  menuOwner = null;
}

function showMenu(anchor, rows, label) {
  closeMenu();
  menu = document.createElement('div');
  menu.className = 'myai-tab-popup';
  // Über jeder eingehängten Anwendung: die Fenster heben sich beim Öffnen selbst nach vorne.
  menu.style.zIndex = String(topPortalZ());
  menu.setAttribute('role', 'menu');
  menu.setAttribute('aria-label', label);
  for (const row of rows) {
    const button = document.createElement('button');
    button.type = 'button';
    button.setAttribute('role', 'menuitem');
    button.innerHTML = `${row.icon ? icon(row.icon) : ''}<span><strong></strong>${row.hint ? '<small></small>' : ''}</span>${row.keys ? '<kbd></kbd>' : ''}`;
    button.querySelector('strong').textContent = row.label;
    if (row.hint) button.querySelector('small').textContent = row.hint;
    if (row.keys) button.querySelector('kbd').textContent = row.keys;
    button.addEventListener('click', () => { closeMenu(); row.run(); });
    menu.append(button);
  }
  document.body.append(menu);
  const rect = anchor.getBoundingClientRect();
  const width = menu.offsetWidth;
  menu.style.top = `${Math.round(rect.bottom + 4)}px`;
  menu.style.left = `${Math.round(Math.max(8, Math.min(window.innerWidth - width - 8, rect.right - width)))}px`;
  menuOwner = anchor;
  anchor.setAttribute?.('aria-expanded', 'true');
  menu.querySelector('button')?.focus();
}

// Was „+“ anbietet, in Gruppen: zuerst das geöffnete Projekt oder Vorhaben mit allen seinen Seiten, dann MyAI; in einem normalen
// Chat dazu die Vorhaben jedes Bereichs.
function addGroups() {
  const groups = [];
  const {project} = state;
  if (project) {
    const items = [];
    const area = project.id ? areaOf(project) : null;
    const pages = area?.granted ? pagesOf(area.id) : [];
    if (pages.length) {
      items.push({sign: pageIcon('overview'), label: 'Übersicht', words: 'Pinnwand Kacheln', run: () => openProjectSection('start')});
      for (const page of pages) {
        items.push({sign: pageIcon(page.icon), label: page.name, words: page.words, run: () => openExtension(area.id, page.tile)});
      }
    } else if (project.id) {
      for (const item of extensionsFor(project)) {
        if (hasView(item.id)) items.push({icon: 'extension', label: areaName(item), run: () => openExtension(item.id)});
      }
    }
    items.push({icon: 'chat', label: 'Neuer Chat', run: () => window.myaiProjectPlace.newChat('')});
    for (const app of ['files', 'tabellen', 'knowledge', 'settings']) {
      if (app === 'tabellen' && pages.some(page => page.views)) continue;  // „Zahlen“ ist dort schon die Seite für Tabellen
      items.push({icon: app, label: CONTENT_TABS[app], run: () => (app === 'tabellen' ? openTables() : openProjectSection(app))});
    }
    // Was der Bereich bietet, ist in jedem Vorhaben gleich: die Gruppe heißt nach ihm, nicht nach dem Vorhaben.
    groups.push({name: area ? areaName(area) : 'Projekt', items});
  }
  groups.push({name: 'MyAI', items: Object.entries(TAB_APPS)
    .filter(([app]) => app !== state.area && (app !== 'terminal' || window.myaiTerminalArea?.offered()))
    .map(([app, info]) => ({icon: app, label: info.label, words: info.hint, run: () => addApp(app)}))});
  if (!project && !state.area) {
    for (const item of extensions()) {
      const found = (window.myaiProjectPlace?.areaProjects?.(item.id) || []).slice(0, 6);
      groups.push({name: areaName(item), items: [
        ...found.map(own => ({node: packageIcon(item), label: own.name, words: areaName(item), run: () => window.myaiProjectPlace.open(own)})),
        {node: packageIcon(item), label: found.length ? 'Alle Vorhaben' : `${areaName(item)} öffnen`, words: areaName(item), run: () => void openArea(item.id)},
      ]});
    }
  }
  return groups;
}

// „+“: alles auf einen Blick, nach Gruppen, mit Suche; am Handy ein Blatt von unten.
function openAddMenu(anchor) {
  closeMenu();
  menu = document.createElement('div');
  menu.className = 'myai-tab-popup is-choice';
  menu.style.zIndex = String(topPortalZ());
  menu.setAttribute('role', 'dialog');
  menu.setAttribute('aria-label', 'Öffnen');
  const search = document.createElement('input');
  search.type = 'search';
  search.className = 'myai-tab-search';
  search.placeholder = 'Suchen';
  search.autocomplete = 'off';
  search.setAttribute('aria-label', 'Seite oder Anwendung suchen');
  const list = document.createElement('div');
  list.className = 'myai-tab-choices';
  const groups = addGroups();
  const draw = () => {
    const words = search.value.toLowerCase().trim().split(/\s+/u).filter(Boolean);
    const parts = [];
    for (const group of groups) {
      const items = group.items.filter(item => words.every(word => `${item.label} ${item.words || ''}`.toLowerCase().includes(word)));
      if (!items.length) continue;
      const part = document.createElement('section');
      const heading = document.createElement('h3');
      heading.textContent = group.name;
      const rows = document.createElement('div');
      rows.className = 'myai-tab-choice-rows';
      for (const item of items) {
        const button = document.createElement('button');
        button.type = 'button';
        button.innerHTML = item.icon ? icon(item.icon) : item.sign || '';
        if (item.node) button.append(item.node);
        const name = document.createElement('strong');
        name.textContent = item.label;
        button.append(name);
        button.addEventListener('click', () => { closeMenu(); item.run(); });
        rows.append(button);
      }
      part.append(heading, rows);
      parts.push(part);
    }
    if (!parts.length) {
      const none = document.createElement('p');
      none.className = 'myai-tab-choice-none';
      none.textContent = 'Nichts gefunden.';
      parts.push(none);
    }
    list.replaceChildren(...parts);
  };
  search.addEventListener('input', draw);
  menu.addEventListener('keydown', event => {
    const buttons = [...list.querySelectorAll('button')];
    const at = buttons.indexOf(document.activeElement);
    if (event.key === 'Enter' && document.activeElement === search && search.value.trim()) {
      event.preventDefault();
      buttons[0]?.click();
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const next = at + (event.key === 'ArrowDown' ? 1 : -1);
      (next < 0 ? search : buttons[Math.min(next, buttons.length - 1)])?.focus();
    }
  });
  draw();
  const grip = document.createElement('span');
  grip.className = 'myai-menu-grip';
  menu.append(grip, search, list);
  document.body.append(menu);
  if (!PHONE.matches) {
    const rect = anchor.getBoundingClientRect();
    const top = Math.round(rect.bottom + 4);
    menu.style.top = `${top}px`;
    menu.style.left = `${Math.round(Math.max(8, Math.min(window.innerWidth - menu.offsetWidth - 8, rect.left - 16)))}px`;
    menu.style.maxHeight = `${Math.max(200, window.innerHeight - top - 12)}px`;
    search.focus();
  }
  menuOwner = anchor;
  anchor.setAttribute?.('aria-expanded', 'true');
}

function openSideMenu(anchor) {
  const rows = [CHAT_TAB, ...offeredTabs().map(tab => tab.id)].filter(canPin).map(id => {
    const tab = lookup(id) || {id, app: 'conversation'};
    return {icon: {conversation: 'chat', start: 'folder'}[tab.app] || tab.app, label: labelOf(tab) + ' rechts zeigen', run: () => pinTabById(id)};
  });
  if (shownSide().length) rows.push({icon: 'close', label: 'Nur eins zeigen', run: () => showAlone(leftTab())});
  if (!rows.length) rows.push({icon: 'plus', label: 'Reiter öffnen', run: () => openAddMenu(anchor)});
  showMenu(anchor, rows, 'Nebeneinander');
}

function openTabMenu(id, holder) {
  const tab = lookup(id);
  if (!tab) return;
  if (tab.app === 'document') {
    window.documentModule?.documentTabMenu(tab.view.document, holder.querySelector('.myai-tab-more') || holder);
    return;
  }
  const pinned = shownSide().includes(id);
  const index = state.model.tabs.indexOf(tab);
  const rows = [];
  if (pinned) rows.push({icon: 'side', label: 'Einzeln zeigen', run: () => showAlone(id)});
  else if (capacity() && canPin(id)) rows.push({icon: 'side', label: 'Rechts zeigen', run: () => pinTabById(id)});
  if (index > 0) rows.push({icon: 'left', label: 'Nach links', keys: 'Strg+Umschalt+←', run: () => shiftTab(id, -1)});
  if (index < state.model.tabs.length - 1) rows.push({icon: 'right', label: 'Nach rechts', keys: 'Strg+Umschalt+→', run: () => shiftTab(id, 1)});
  rows.push({icon: 'close', label: 'Schließen', keys: 'Entf', run: () => closeTabById(id)});
  showMenu(holder.querySelector('.myai-tab-more') || holder, rows, `${labelOf(tab)}: Menü`);
}

// ---------------------------------------------------------------- Anwendungen ein- und aushängen

function schedule() {
  state.chain = state.chain.then(reconcile).catch(error => {
    // Eine fehlgeschlagene Anwendung darf die Leiste nicht blockieren.
    console.error('Reiter konnte nicht umgestellt werden', error);
  });
  return state.chain;
}

// data-myai-pane nennt die Anwendungen rechts, durch Leerzeichen getrennt (CSS: [data-myai-pane~="mail"]).
function setSlotAttributes() {
  const appOf = id => (id ? lookup(id)?.app : '') || '';
  const main = appOf(state.main);
  const panes = state.panes.map(appOf).filter(Boolean).join(' ');
  if (main) {
    if (body().dataset.myaiEmbedded !== main) body().dataset.myaiEmbedded = main;
  } else if ('myaiEmbedded' in body().dataset) {
    body().removeAttribute('data-myai-embedded');
  }
  if (panes) {
    if (body().dataset.myaiPane !== panes) body().dataset.myaiPane = panes;
  } else if ('myaiPane' in body().dataset) {
    body().removeAttribute('data-myai-pane');
  }
}

let reconciling = false;

// Ein zweiter Chat oder eine Projektseite neben dem Chat.
function showBeside() {
  const page = state.panes.find(id => kind(id) === 'page');
  window.myaiProjectPlace?.beside(page ? sectionOf(lookup(page)) : '');
  const second = state.panes.find(id => kind(id) === 'chat');
  if (!second) { state.second = ''; hideSideChat(); return; }
  if (state.second === second) return;
  state.second = second;
  const tab = lookup(second);
  void showSideChat({session: tab.view.session, key: tab.view.key, label: labelOf(tab), choose: () => {
    const left = leftTab();
    arrange(left, left === second ? state.active : second, second);
    showFront();
  }});
}

async function reconcile() {
  const want = desired();
  const wanted = [...want.panes, want.main].filter(Boolean);
  if (want.main === state.main && want.panes.join() === state.panes.join()) { showBeside(); layout(); return; }
  const mainTab = want.main ? lookup(want.main) : null;
  reconciling = true;
  try {
    const had = openIds();
    // Die Ansicht jedes Reiters, der geht, wird zuerst gemerkt.
    for (const id of had) if (!wanted.includes(id)) captureTab(id);
    const opening = wanted.filter(id => !had.includes(id));
    for (const id of had) if (!wanted.includes(id)) state.ready.delete(id);
    for (const id of opening) state.ready.delete(id);
    const hadEditor = state.renderedEditor;
    state.renderedEditor = wanted.some(id => lookup(id)?.app === 'document');
    if (hadEditor && !state.renderedEditor) window.documentModule?.hideTabEditor();
    state.main = want.main;
    state.panes = want.panes;
    showBeside();
    setSlotAttributes();
    layout();
    // Zuerst die angehefteten Fenster (ohne data-myai-workspace zwischenzeitlich umzuschalten), danach die Hauptfläche.
    const keep = wanted.map(id => WORKSPACE[lookup(id)?.app]).filter(Boolean);
    for (const id of opening) {
      const tab = lookup(id);
      if (!tab || kind(id) !== 'app') continue;
      // Inzwischen steht etwas anderes vorn: der nächste Durchgang räumt auf.
      const now = desired();
      if (id !== now.main && !now.panes.includes(id)) continue;
      state.opening = WORKSPACE[tab.app] || '';
      const isFront = id === want.main;
      if (tab.app === 'document') {
        await openWorkspace('chat', {focusComposer: false, keep, activate: isFront});
        const pendingDoc = window.documentModule?.showTabDocument(tab.view.document);
        layout();
        await pendingDoc;
      } else {
        await openWorkspace(WORKSPACE[tab.app], {focusComposer: false, keep, activate: isFront});
        layout();
        await ADAPTERS[tab.app].apply(tab.view);
      }
      state.ready.add(id);
    }
    // Die Hauptfläche bestimmt zuletzt, was sie zeigt (auch wenn ein Fenster nur den Platz wechselte oder rechts aufging).
    if (!want.main || !opening.includes(want.main)) {
      const area = state.area && state.active === CHAT_TAB ? state.area : 'chat';
      await openWorkspace(WORKSPACE[mainTab?.app] || (want.main ? 'chat' : area), {focusComposer: false, keep});
    }
    state.opening = '';
    layout();
  } finally {
    state.opening = '';
    reconciling = false;
    syncOpenModalsObserver();
    scheduleEmbeddedSync();
  }
  // Zurück im Chat: im Reiter kann sich etwas geändert haben, die Mini-Ansichten zeigen den neuen Stand.
  if (!mainTab) window.dispatchEvent(new CustomEvent(MINI_EVENTS.refresh, {detail: {force: true}}));
}

function storedWidths() {
  let raw = null;
  try { raw = localStorage.getItem(PIN_WIDTH_KEY); } catch (_) { /* Speicher gesperrt */ }
  let data = null;
  try { data = JSON.parse(raw || 'null'); } catch (_) { data = null; }
  if (typeof data === 'number') return {1: [data]};
  return data && typeof data === 'object' && !Array.isArray(data) ? data : {};
}

function storeWidths(widths) {
  const all = storedWidths();
  all[widths.length] = widths.map(Math.round);
  try { localStorage.setItem(PIN_WIDTH_KEY, JSON.stringify(all)); } catch (_) { /* Speicher gesperrt */ }
}

// Die Breiten der Fenster rechts (von links nach rechts): gemerkt je Anzahl, jedes mindestens PIN_MIN_WIDTH, und die
// Hauptfläche behält MAIN_MIN_WIDTH.
function fitWidths(wanted) {
  const count = wanted.length;
  const total = Math.max(count * PIN_MIN_WIDTH, room() - MAIN_MIN_WIDTH);
  let widths = wanted.map(value => Math.max(PIN_MIN_WIDTH, Number(value) || 0));
  const sum = widths.reduce((all, value) => all + value, 0);
  if (sum > total) widths = widths.map(value => PIN_MIN_WIDTH + (value - PIN_MIN_WIDTH) * (total - count * PIN_MIN_WIDTH) / Math.max(1, sum - count * PIN_MIN_WIDTH));
  return widths.map(Math.round);
}

function paneWidths(count) {
  if (!count) return [];
  const stored = storedWidths()[count];
  // Ohne gemerkte Breite: ein Fenster nimmt die Hälfte des Platzes, zwei teilen ihn mit dem Chat zu gleichen Dritteln.
  const share = count === 1 ? 0.5 : 1 / 3;
  const wanted = Array.from({length: count}, (_, index) => (Array.isArray(stored) && Number(stored[index])) || Math.round(room() * share));
  return fitWidths(wanted);
}

function modalOf(id) {
  const app = id ? lookup(id)?.app : '';
  if (app === 'document') return document.querySelector('#doc-pdf-pane:not([hidden])') || document.getElementById('doc-editor-pane');
  if (sectionTab(app)) return document.getElementById(PAGE_ID);
  return app ? document.getElementById(MODAL[app]) : null;
}

// Der Platz der Anwendungen: in der Mitte des Chats (zwischen Leiste und Eingabefeld) und, am PC, rechts als Fenster.
function layout() {
  const root = document.documentElement.style;
  const container = chatContainer();
  if (!bar || !container) return;
  const paneIds = state.panes, mainId = state.main;
  body().dataset.myaiEmbedMode = paneIds.length ? 'pane' : mainId ? 'full' : '';
  body().classList.toggle('myai-tabs-pinned', paneIds.length > 0);
  // Fremde Änderungen an offenen Fenstern noch beachten; die eigenen am Ende verwerfen, sonst ruft sich layout() selbst.
  if (modalAttrObserver?.takeRecords().length) scheduleEmbeddedSync();
  // Ein Vorschlag von MyAI steht über der Anwendung, deren Reiter ihn trägt.
  const offerId = [mainId, ...paneIds].find(id => id && state.offers.has(id)) || '';
  const offerHeight = offerId ? OFFER_HEIGHT : 0;
  const place = (id, left, top, width, height) => {
    const shift = id === offerId ? offerHeight : 0;
    if (shift) {
      offerBar.style.left = `${left}px`;
      offerBar.style.top = `${top}px`;
      offerBar.style.width = `${width}px`;
    }
    return [left, top + shift, width, Math.max(120, height - shift)];
  };
  const values = (left, top, width, height) => [left, top, width, height].map(value => `${Math.round(value)}px`);
  for (const node of [...Object.values(MODAL), PAGE_ID].map(id => document.getElementById(id))) {
    if (!node) continue;
    for (const name of EMBED_VARS) node.style.removeProperty(name);
    delete node.dataset.myaiCard;
  }
  const widths = paneWidths(paneIds.length);
  const total = widths.reduce((all, value) => all + value, 0);
  root.setProperty('--myai-pin-w', `${total}px`);
  const start = leftEdge();
  const flip = paneIds.length === 1 && flippedNow();
  body().classList.toggle('myai-tabs-flipped', flip);
  root.setProperty('--myai-flip', `${flip ? total - PANE_GAP / 2 : 0}px`);
  let left = flip ? start - PANE_GAP / 2 : window.innerWidth - total;
  pinHeads.forEach((head, index) => { if (index >= paneIds.length) { head.hidden = true; delete head.dataset.tab; } });
  // Jedes Fenster rechts ist eine eigene Fläche: zwischen zwei Flächen bleibt ein Spalt (je halb auf jeder Seite),
  // oben, unten und rechts zum Rand ein ganzer.
  const gap = PANE_GAP;
  const top = gap + STRIP_HEIGHT;
  paneIds.forEach((id, index) => {
    const width = widths[index];
    const tab = lookup(id);
    const head = pinHead(index);
    const edgeRight = index === paneIds.length - 1 ? gap : gap / 2;
    const cardLeft = left + gap / 2, cardWidth = width - gap / 2 - edgeRight;
    head.hidden = false;
    head.dataset.tab = id;
    // Der Griff liegt auf dem Spalt zur Hauptfläche.
    head.style.left = `${flip ? cardLeft + cardWidth + gap : cardLeft}px`;
    head.style.top = `${top}px`;
    head.style.width = `${cardWidth}px`;
    const label = labelOf(tab);
    const grip = head.querySelector('.myai-pin-grip');
    grip.setAttribute('aria-label', `Breite von ${label} ändern`);
    grip.setAttribute('aria-valuenow', String(width));
    grip.setAttribute('aria-valuemin', String(PIN_MIN_WIDTH));
    const rect = place(id, cardLeft, top, cardWidth, window.innerHeight - gap - top);
    const node = modalOf(id);
    if (node) {
      node.dataset.myaiCard = 'pane';
      EMBED_VARS.forEach((name, slot) => node.style.setProperty(name, values(...rect)[slot]));
    }
    left += width;
  });
  if (!PHONE.matches) {
    bar.style.left = `${start}px`;
    bar.style.width = `${Math.max(0, window.innerWidth - start - gap)}px`;
  } else bar.removeAttribute('style');
  if (mainId) {
    // Am PC die ganze Fläche des Chats; am Handy alles unter der Reiterleiste.
    const box = container.getBoundingClientRect();
    const from = PHONE.matches ? Math.round(bar.getBoundingClientRect().bottom) : box.top;
    const rect = place(mainId, box.left, from, box.width, box.bottom - from);
    EMBED_VARS.forEach((name, index) => root.setProperty(name, values(...rect)[index]));
    const node = modalOf(mainId);
    if (node && !PHONE.matches) node.dataset.myaiCard = 'main';
  }
  if (offerId) {
    const offer = state.offers.get(offerId);
    offerBar.dataset.tab = offerId;
    offerBar.querySelector('.myai-tab-offer-apply').textContent = offer.label;
    offerBar.hidden = false;
  } else {
    offerBar.hidden = true;
    delete offerBar.dataset.tab;
  }
  modalAttrObserver?.takeRecords();
}

// Der Griff links an Fenster index verschiebt die Grenze zu seinem linken Nachbarn: beim ersten Fenster ist das die
// Hauptfläche (sie gibt Platz ab oder bekommt ihn), sonst das Fenster davor (die beiden teilen sich ihren Platz).
function resizeAt(index, startWidths, shift) {
  const widths = [...startWidths];
  if (index === 0) {
    widths[0] = startWidths[0] + shift;
  } else {
    const pair = startWidths[index - 1] + startWidths[index];
    widths[index] = Math.max(PIN_MIN_WIDTH, Math.min(pair - PIN_MIN_WIDTH, startWidths[index] + shift));
    widths[index - 1] = pair - widths[index];
  }
  storeWidths(fitWidths(widths));
  layout();
}

function wirePinGrip(grip, index) {
  let start = null;
  grip.addEventListener('pointerdown', event => {
    start = {x: event.clientX, widths: paneWidths(state.panes.length)};
    grip.setPointerCapture(event.pointerId);
    body().classList.add('myai-tabs-resizing');
    event.preventDefault();
  });
  grip.addEventListener('pointermove', event => {
    if (start) resizeAt(index, start.widths, (start.x - event.clientX) * (flippedNow() ? -1 : 1));
  });
  const stop = () => { start = null; body().classList.remove('myai-tabs-resizing'); };
  grip.addEventListener('pointerup', stop);
  grip.addEventListener('pointercancel', stop);
  grip.addEventListener('keydown', event => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    resizeAt(index, paneWidths(state.panes.length), (event.key === 'ArrowLeft') !== flippedNow() ? GRIP_STEP : -GRIP_STEP);
  });
}

// ---------------------------------------------------------------- Chat wechseln, Chat löschen

function changeOwner(project, area, chat) {
  captureEmbedded();
  if (state.area) state.areas.set(state.area, state.model);
  else if (!ownerId() && state.key) state.unsaved.set(state.key, state.model);
  tearDown({paneToo: true});
  state.project = project;
  state.area = area;
  state.chatId = chat?.id || null;
  state.key = chat?.key || '';
  const owner = ownerId();
  state.model = (area ? state.areas.get(area) : !owner && state.unsaved.get(state.key)) || loadModel(localStorage, owner);
  state.unsaved.delete(state.key);
  state.offers.clear();
  state.active = CHAT_TAB;
  state.page = null;
  state.before = null;
  state.flipped = false;
  // Neben der Hauptfläche stehen beim Wiederkommen nur Fenster.
  state.model.side = state.model.side.filter(id => kind(id) === 'app');
  state.lastSaved = JSON.stringify(state.model);
  tidyConversations();
  if (owner && state.model.tabs.length) touchModel(localStorage, owner);
  closeMenu();
}

// Die Chat-Reiter eines Projekts: ein neuer Chat bekommt mit seiner ersten Antwort eine Kennung; was es nicht mehr gibt
// oder in ein anderes Projekt gezogen ist, fällt weg.
function tidyConversations(gone = []) {
  const sessions = window.sessionModule?.getSessions?.() || [];
  for (const tab of [...state.model.tabs]) {
    if (tab.app !== 'conversation') continue;
    const chat = chatOf(tab);
    if (chat?.id && !tab.view.session) tab.view = {session: chat.id, title: openChats.label(chat)};
    const row = sessions.find(item => item.id === tab.view.session);
    const moved = row && state.project && String(row.folder || '').trim() !== state.project.name;
    if (moved || gone.includes(tab.view.session) || (!tab.view.session && !chat)) {
      closeTab(state.model, tab.id);
      if (state.active === tab.id) state.active = CHAT_TAB;
    }
  }
}

function conversationTab(chat) {
  tidyConversations();
  const tab = state.model.tabs.find(item => item.app === 'conversation' &&
    (chat.id ? item.view.session === chat.id : item.view.key === chat.key)) || addTab(state.model, 'conversation');
  tab.view = chat.id ? {session: chat.id, title: openChats.label(chat)} : {key: chat.key, title: openChats.label(chat)};
  dropGoneTabs();
  return tab;
}

// Das Projekt (oder keines) gehört jetzt nach vorn: page ist seine Seite oder „conversation“ für den gezeigten Chat.
function syncProject(project, page) {
  const chat = openChats.shown();
  if (project?.id !== state.project?.id || state.area) changeOwner(project, '', chat);
  else if (!project && chat && state.key && chat.key !== state.key) changeOwner(null, '', chat);
  state.project = project;
  if (project && page === 'conversation' && chat) {
    const {id} = conversationTab(chat);
    if (id !== state.active) bringToFront(id);
  } else if (project && page === 'start') {
    state.before = state.page;
    state.page = null;
    if (state.model.side.some(id => kind(id) !== 'app') || state.flipped) arrange(CHAT_TAB);
    else state.active = CHAT_TAB;
  }
  settle();
}

// Ein Bereich aus dem Menü (Mail, Kalender, Alle Chats …): er hat eigene Reiter.
function enterArea(area) {
  if (state.area !== area) {
    changeOwner(null, area, openChats.shown());
    window.myaiProjectPlace?.leave?.();
  } else state.active = CHAT_TAB;
  render(); schedule();
}

function followChats() {
  const chat = openChats.shown();
  if (!chat) return;
  if (state.project) tidyConversations();
  else if (!state.area) {
    if (state.key && chat.key !== state.key) changeOwner(null, '', chat);
    else {
      state.key = chat.key;
      if (state.chatId !== chat.id) {
        state.chatId = chat.id; state.lastSaved = '';
      }
    }
  }
  for (const [key, model] of state.unsaved) {
    const saved = openChats.byKey(key);
    if (saved && !saved.id) continue;
    if (saved) saveModel(localStorage, saved.id, model);
    state.unsaved.delete(key);
  }
  settle();
}

// Löscht jemand einen Chat (an welcher Stelle auch immer), verschwindet sein Eintrag.
function forgetDeletedChats(rawIds) {
  const ids = [...new Set((rawIds || []).map(id => String(id || '')).filter(Boolean))];
  if (!ids.length) return;
  let resetActive = false;
  for (const chat of ids) {
    forgetModel(localStorage, chat);
    openChats.forget(chat);
    if (!state.project && !state.area && chat === state.chatId) {
      state.model.tabs.length = 0;
      state.model.side = [];
      state.lastSaved = '';
      resetActive = true;
    }
  }
  tidyConversations(ids);
  if (resetActive) state.active = CHAT_TAB;
  settle();
}

// ---------------------------------------------------------------- Start

let syncFrame = 0;
let modalAttrObserver = null;
let structureObserver = null;
let observedModals = [];

function syncOpenModalsObserver() {
  if (!modalAttrObserver) return;
  const targets = openIds().map(modalOf).filter(Boolean);
  if (targets.length === observedModals.length && targets.every((node, index) => node === observedModals[index])) return;
  observedModals = targets;
  modalAttrObserver.disconnect();
  for (const node of targets) {
    modalAttrObserver.observe(node, { attributes: true, attributeFilter: ['class', 'style', 'hidden'] });
  }
}

function runEmbeddedSync() {
  syncFrame = 0;
  if (!reconciling && !state.opening) {
    lookAfterEmbedded();
    syncOpenModalsObserver();
  }
  if (openIds().length) layout();
}

function scheduleEmbeddedSync() {
  if (syncFrame) return;
  syncFrame = window.requestAnimationFrame(runEmbeddedSync);
}

// Hat jemand sonst eine Anwendung geschlossen (etwa „Zurück zum Chat“ oder Escape), kehrt der Reiter zum Chat zurück.
function lookAfterEmbedded() {
  captureEmbedded();
  const main = state.main ? lookup(state.main) : null;
  if (main && WORKSPACE[main.app] && state.ready.has(main.id) && body().dataset.myaiWorkspace !== WORKSPACE[main.app]) {
    state.ready.delete(main.id);
    state.main = null;
    if (state.active === main.id) state.active = CHAT_TAB;
    setSlotAttributes();
    render();
    layout();
  }
  const gone = state.panes.map(id => lookup(id))
    .filter(pane => pane && WORKSPACE[pane.app] && state.ready.has(pane.id) && !workspaceOpen(WORKSPACE[pane.app]));
  if (gone.length) {
    for (const pane of gone) {
      state.ready.delete(pane.id);
      unpinTab(state.model, pane.id);
    }
    state.panes = state.panes.filter(id => !gone.some(pane => pane.id === id));
    persist();
    setSlotAttributes();
    render();
    layout();
  }
}

// Was die Reiter angehängt haben, wird weggeräumt (das Seitenmenü öffnet eine ganze Ansicht): mit paneToo auch die
// angehefteten Fenster, sonst nur die Hauptfläche.
function tearDown({paneToo}) {
  captureEmbedded();
  const ids = [state.main, ...(paneToo ? state.panes : [])].filter(Boolean);
  const apps = ids.map(id => lookup(id)?.app).filter(Boolean);
  for (const id of ids) state.ready.delete(id);
  state.main = null;
  if (paneToo) state.panes = [];
  setSlotAttributes();
  if (apps.includes('document')) window.documentModule?.hideTabEditor();
  state.renderedEditor = false;
  for (const app of apps) if (WORKSPACE[app]) closeWorkspace(WORKSPACE[app]);
  layout();
}

function init() {
  if (!ensureBar()) return;
  sweepDrafts(localStorage);
  state.chatId = savedChatId();
  state.key = openChats.shown()?.key || '';
  state.model = loadModel(localStorage, state.chatId);
  state.model.side = state.model.side.filter(id => kind(id) === 'app');
  if (state.model.tabs.length) touchModel(localStorage, state.chatId);
  state.lastSaved = JSON.stringify(state.model);
  render();
  // Am Handy zeigt sich die Reiterleiste erst mit einem Fenster; hinzufügen geht über das ⌄ neben dem Titel (O1 3a).
  document.getElementById('export-window-btn')?.addEventListener('click', event => {
    event.stopPropagation();
    document.getElementById('export-dropdown-menu')?.classList.remove('open');
    openAddMenu(document.getElementById('export-dl-btn') || bar.querySelector('#myai-tab-add'));
  });

  observer = typeof ResizeObserver === 'function' ? new ResizeObserver(() => { layout(); keepFrontInView(false); }) : null;
  for (const node of [chatContainer(), document.getElementById('sidebar'), bar, strip, document.querySelector('.chat-input-bar')]) {
    if (node) observer?.observe(node);
  }
  if (typeof MutationObserver === 'function') {
    modalAttrObserver = new MutationObserver(scheduleEmbeddedSync);
    structureObserver = new MutationObserver(scheduleEmbeddedSync);
    structureObserver.observe(document.body, { childList: true });
    if (chatContainer()) structureObserver.observe(chatContainer(), { childList: true });
    const sidebarEl = document.getElementById('sidebar');
    if (sidebarEl) structureObserver.observe(sidebarEl, { attributes: true, attributeFilter: ['class', 'style'] });
    syncOpenModalsObserver();
  }
  // Ein schmaleres oder breiteres Fenster kann Platz für mehr oder weniger Fenster rechts haben.
  window.addEventListener('resize', () => {
    if (desired().panes.join() !== state.panes.join()) { render(); schedule(); } else layout();
  });
  for (const size of [WIDE, PHONE]) size.addEventListener('change', () => { closeMenu(); render(); schedule(); });

  window.addEventListener(CHATS_CHANGED, followChats);
  window.addEventListener('myai:extensions-changed', followExtensions);
  window.addEventListener('myai:extension-title', render);
  window.addEventListener('myai:tables-title', render);
  // Der gezeigte Chat noch einmal gewählt (Chatliste) oder „Neuer Chat“ im leeren Chat: er kommt vor seine Fenster.
  window.addEventListener('myai:session-changed', event => {
    if (!state.project && !state.area && state.active !== CHAT_TAB && (event.detail?.id ?? null) === state.chatId) activate(CHAT_TAB);
  });
  window.addEventListener('myai:sessions-updated', event => {
    // Die Chatliste ist vollständig geladen: Reiter von Chats, die es nicht mehr gibt, und kaputte Einträge fallen weg.
    if (Array.isArray(event.detail?.chatIds)) sweepModels(localStorage, event.detail.chatIds);
  });
  window.addEventListener('myai:workspace-changed', event => {
    const workspace = event.detail?.workspace || 'chat';
    scheduleEmbeddedSync();
    if (workspace === 'chat') {
      // „Zurück zum Chat“ oder Escape im Bereich: der Chat (oder sein Projekt) steht wieder da.
      if (state.area && state.active === CHAT_TAB) window.myaiProjectPlace?.showChat?.();
      schedule();
      return;
    }
    const ours = [...new Set([...openIds(), ...desired().panes, desired().main].filter(Boolean))].map(id => WORKSPACE[lookup(id)?.app]);
    // Auch ein Fenster, das gerade aufgeht und schon wieder verlassen ist, gehört hierher.
    if (workspace !== state.area && workspace !== state.opening && !ours.includes(workspace)) enterArea(workspace);
  });
  window.addEventListener('odysseus:modal-opened', scheduleEmbeddedSync);
  window.addEventListener('modal-dismissed', scheduleEmbeddedSync);
  window.addEventListener('myai-chats-trashed', event => {
    forgetDeletedChats(event.detail?.ids);
  });
  window.addEventListener(CHAT_DELETED_EVENT, event => {
    forgetDeletedChats(event.detail?.id ? [event.detail.id] : []);
  });
  document.addEventListener('click', event => {
    const area = event.target.closest?.('.myai-primary-nav .myai-nav-item')?.dataset.myaiWorkspace;
    if (area) enterArea(area);
  }, true);
  document.addEventListener('pointerdown', event => {
    if (!menu || menu.contains(event.target) || event.target.closest?.('#myai-tab-add, #myai-tab-side, .myai-tab-more')) return;
    const sheet = matchMedia('(max-width: 768px)').matches && menu.classList.contains('is-choice');
    closeMenu();
    if (sheet) { event.preventDefault(); swallowTap(); }
  }, true);
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && menu) { event.stopPropagation(); const owner = menuOwner; closeMenu(); owner?.focus?.(); return; }
    if (event.key === 'Tab' && event.ctrlKey && !event.altKey) {
      const tabs = [...bar.querySelectorAll('.myai-tab')];
      if (tabs.length < 2) return;
      const index = tabs.findIndex(tab => tab.classList.contains('is-active'));
      event.preventDefault();
      showHolder(tabs[(index + (event.shiftKey ? tabs.length - 1 : 1)) % tabs.length]);
    }
  }, true);
  // Änderungen in den eingehängten Fenstern werden laufend gemerkt, damit ein Wechsel nichts verliert. Steht ein Fenster
  // neben dem Chat, zeigen die kleinen Live-Ansichten im Chat die Änderung kurz danach.
  let captureTimer = 0;
  let refreshTimer = 0;
  for (const type of ['click', 'input', 'change', 'keydown']) {
    document.addEventListener(type, event => {
      if (!openIds().length) return;
      window.clearTimeout(captureTimer);
      captureTimer = window.setTimeout(captureEmbedded, 120);
      // Tippen (etwa in die Suche) ändert keine Daten: nur Klicks und Änderungen in einem angehefteten Fenster laden die
      // Mini-Ansichten derselben Anwendung neu, nicht jede Tipp-Pause alle Karten.
      const pane = (type === 'input' || type === 'keydown') ? null : state.panes.find(id => modalOf(id)?.contains(event.target));
      if (!pane) return;
      const app = lookup(pane)?.app || '';
      window.clearTimeout(refreshTimer);
      refreshTimer = window.setTimeout(() => window.dispatchEvent(new CustomEvent(MINI_EVENTS.refresh, {detail: {app, force: true}})), 700);
    }, true);
  }
  // Eine kleine Live-Ansicht hat etwas geändert: ein offenes Fenster derselben Anwendung lädt neu.
  window.addEventListener(MINI_EVENTS.change, event => {
    if (event.detail?.app === 'tasks' && openIds().some(id => lookup(id)?.app === 'tasks')) {
      void myaiOrganizer.refresh();
    }
  });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') captureEmbedded();
  });
  window.addEventListener('pagehide', captureEmbedded);
  schedule();
}

window.myaiTabs = {open: openTab, openDocument, replaceDocument,
  renameDocument: (id, title) => replaceDocument(id, id, title),
  closeDocument: id => { const tab = documentTab(id); if (tab) void closeTabById(tab.id, {released: true}); },
  syncProject, openProjectSection, openExtension, openTables,
  // Steht gerade ein Chat vorn (kein Bereich, keine Seite eines Projekts)?
  chatInFront: () => !state.area && (!state.project || lookup(state.active)?.app === 'conversation')};

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, {once: true});
else init();
