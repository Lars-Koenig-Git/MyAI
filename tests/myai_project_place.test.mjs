import test from 'node:test';
import assert from 'node:assert/strict';
import {register} from 'node:module';

// The neighbours of the project place (board, files, packages, shell …) are stand-ins: only what it calls exists.
const NEIGHBOURS = {
  myaiDownload: 'export const choiceMenu = () => {}; export const saveUrl = () => {};',
  myaiProjectBoard: 'export const renderBoard = () => {};',
  myaiExtensions: `export const areaName = () => ''; export const areaOf = () => null; export const confirmProjectDeletion = async () => false;
    export const deletedText = () => ''; export const extensionsFor = () => []; export const hiddenPages = () => []; export const keepHiddenPages = () => false; export const redrawTiles = () => {};
    export const openArea = () => {}; export const pageIcon = () => ''; export const pageOf = () => undefined; export const pagesOf = () => [];
    export const hasStart = () => false; export const packagePart = () => null; export const projectsChanged = () => {};
    export const viewTitle = () => '';`,
  myaiProjectCopy: 'export const copyProject = async () => null;',
  myaiProjectFiles: 'export const loadFiles = async () => {}; export const openProjectFile = () => {}; export const showFiles = async () => {};',
  myaiProjectSheet: 'export const sheetPart = () => null;',
  myaiShell: 'export const openWorkspace = async () => {};',
  myaiMiniLive: "export const MINI_EVENTS = {change: 'myai:mini-change'};",
  myaiEventProject: "export const CHANGED = 'myai:event-project'; export const PROJECT_QUESTION = ''; export const projectChoices = () => [];",
};
const hooks = `const stubs = ${JSON.stringify(NEIGHBOURS)};
export async function resolve(specifier, context, next) {
  const name = /^\\.\\/(\\w+)\\.js/.exec(specifier)?.[1];
  if (context.parentURL?.includes('/myaiProjectPlace.js') && name in stubs) {
    return {url: 'data:text/javascript,' + encodeURIComponent(stubs[name]), shortCircuit: true};
  }
  return next(specifier, context);
}`;
register('data:text/javascript,' + encodeURIComponent(hooks));

// A small page: the project place (myaiProjectPlace.js) runs with its real listeners; the tab bar, the chat list
// and the server are stand-ins that answer the way myaiTabs.js, sessions.js and /api/projects do.
class Element {
  constructor(tag) {
    this.tag = tag; this.children = []; this.dataset = {}; this.style = {setProperty() {}}; this.hidden = false;
    this.parentElement = null; this.textContent = ''; this.isConnected = true;
    this.classList = {add() {}, remove() {}, toggle() {}, contains: () => false};
  }
  append(...children) { for (const child of children) if (child && typeof child === 'object') child.parentElement = this; this.children.push(...children); }
  prepend(...children) { this.append(...children); }
  after() {}
  replaceChildren(...children) { this.children = []; this.append(...children); }
  setAttribute(name, value) { this[name] = value; }
  removeAttribute(name) { delete this[name]; }
  addEventListener() {}
  querySelector() { return null; }
  querySelectorAll() { return []; }
  focus() {}
}

const listeners = new Map();
const container = new Element('div');
const body = new Element('body');
globalThis.document = {
  readyState: 'complete', body,
  createElement: tag => new Element(tag),
  getElementById: id => (id === 'chat-container' ? container : null),
  querySelector: () => null, querySelectorAll: () => [],
  addEventListener() {},
};
globalThis.window = {
  addEventListener(type, fn) { listeners.set(type, [...(listeners.get(type) || []), fn]); },
  dispatchEvent(event) { for (const fn of listeners.get(event.type) || []) fn(event); return true; },
  setTimeout: (fn, ms) => setTimeout(fn, ms),
  setInterval: () => 0,
  requestAnimationFrame: fn => setTimeout(fn),
};
globalThis.localStorage = {getItem: () => null, setItem() {}, removeItem() {}};

const PROJECT = {id: 'p1', name: 'Sommerfest', pinned: []};
globalThis.fetch = async url => {
  const data = String(url).startsWith('/api/projects?') ? [PROJECT] : {};
  return {ok: true, status: 200, json: async () => data};
};

// The chat list as sessions.js has it: a new chat only appears once it is loaded again after its first answer.
const chats = {current: null, pending: null, listed: []};
window.sessionModule = {
  getCurrentSessionId: () => chats.current,
  getSessions: () => chats.listed,
  getPendingChat: () => chats.pending,
};

// The tab bar as myaiTabs.js keeps it: which project it shows and what stands in front.
const bar = {project: null, front: 'chat', calls: []};
window.myaiTabs = {
  syncProject(project, page) {
    bar.calls.push([project?.name || null, page]);
    bar.project = project;
    if (project && page === 'conversation') bar.front = 'conversation';
    else if (project && page === 'start') bar.front = 'start';
  },
  chatInFront: () => !bar.project || bar.front === 'conversation',
  // The first tab of a project is its board; without a project it is the plain chat.
  clickFirstTab() {
    bar.front = 'start';
    if (bar.project) window.myaiProjectPlace.showSection('start');
  },
};

const {openChats, CHATS_CHANGED} = await import('../myai/web/js/myaiOpenChats.js?v=20261210v1');
await import('../myai/web/js/myaiProjectPlace.js?v=20261223v2');
const settle = () => new Promise(resolve => setTimeout(resolve, 10));

test('the board chosen right after an answer stays in front while the chat list catches up', async () => {
  // A new chat in the project, started from its board.
  const chat = openChats.fresh();
  chat.pending = {project: PROJECT.name};
  chats.pending = chat.pending;
  openChats.show(chat);
  window.dispatchEvent(new CustomEvent('myai:session-changed', {detail: {id: null, project: PROJECT.name, shown: true}}));
  await settle();
  assert.equal(bar.project?.name, PROJECT.name);
  assert.equal(bar.front, 'conversation');

  // Its first answer is stored: the chat has its id, the chat list does not know it yet.
  openChats.adopt(chat, 's1');
  chats.current = 's1';
  chats.pending = null;
  window.dispatchEvent(new CustomEvent(CHATS_CHANGED));
  await settle();
  assert.equal(bar.project?.name, PROJECT.name, 'the chat stays in its project while the list is loading');

  // The person goes to the board; then the reloaded chat list arrives.
  window.myaiTabs.clickFirstTab();
  const clicked = bar.calls.length;
  chats.listed = [{id: 's1', folder: PROJECT.name}];
  window.dispatchEvent(new CustomEvent('myai:sessions-updated', {detail: {count: 1}}));
  window.dispatchEvent(new CustomEvent(CHATS_CHANGED));
  await settle();

  assert.equal(window.myaiProjectPlace.shown(), true, 'the board is shown');
  assert.equal(bar.front, 'start');
  assert.deepEqual(bar.calls.slice(clicked).filter(([, page]) => page === 'conversation'), [], 'no late call brings the chat back');
});
