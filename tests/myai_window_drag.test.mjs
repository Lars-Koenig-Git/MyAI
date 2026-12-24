import test from 'node:test';
import assert from 'node:assert/strict';

function makeClassList(onChange = () => {}) {
  const set = new Set();
  return {
    add(...tokens) { tokens.forEach(t => set.add(t)); onChange(); },
    remove(...tokens) { tokens.forEach(t => set.delete(t)); onChange(); },
    toggle(token, force) {
      if (force === undefined ? !set.has(token) : force) set.add(token);
      else set.delete(token);
      onChange();
    },
    contains(token) { return set.has(token); },
    toArray() { return [...set]; },
  };
}

function makeStyle() {
  const props = new Map();
  const proxy = new Proxy({
    cssText: '',
    setProperty(k, v) { props.set(k, String(v)); },
    getPropertyValue(k) { return props.get(k) || ''; },
    removeProperty(k) { props.delete(k); },
  }, {
    get(target, key) {
      if (key in target) return target[key];
      const kebab = String(key).replace(/[A-Z]/g, m => `-${m.toLowerCase()}`);
      return props.get(kebab) ?? '';
    },
    set(target, key, value) {
      if (key in target) { target[key] = value; return true; }
      const kebab = String(key).replace(/[A-Z]/g, m => `-${m.toLowerCase()}`);
      if (value === '' || value === null || value === undefined) props.delete(kebab);
      else props.set(kebab, String(value));
      return true;
    },
  });
  return proxy;
}

function makeEmitter() {
  const listeners = new Map();
  return {
    addEventListener(type, fn, opts) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push({ fn, capture: Boolean(opts?.capture ?? opts), once: Boolean(opts?.once) });
    },
    removeEventListener(type, fn, opts) {
      const cap = Boolean(opts?.capture ?? opts);
      const list = listeners.get(type) || [];
      listeners.set(type, list.filter(item => !(item.fn === fn && item.capture === cap)));
    },
    dispatchEvent(event) {
      const list = [...(listeners.get(event.type) || [])];
      for (const item of list) {
        if (item.once) this.removeEventListener(event.type, item.fn, { capture: item.capture });
        item.fn(event);
      }
      return true;
    },
    listenerCount(type) {
      return (listeners.get(type) || []).length;
    },
  };
}

function makeElement(tag, { id = '', classes = [], ownerDoc = null } = {}) {
  const emitter = makeEmitter();
  const el = {
    tagName: tag.toUpperCase(),
    id,
    className: classes.join(' '),
    classList: makeClassList(),
    style: makeStyle(),
    dataset: {},
    children: [],
    parentNode: null,
    isConnected: true,
    _rect: { left: 200, top: 120, width: 520, height: 420, right: 720, bottom: 540 },
    addEventListener: emitter.addEventListener.bind(emitter),
    removeEventListener: emitter.removeEventListener.bind(emitter),
    dispatchEvent: emitter.dispatchEvent.bind(emitter),
    listenerCount: emitter.listenerCount.bind(emitter),
    getAnimations() { return []; },
    getBoundingClientRect() {
      const left = parseFloat(el.style.left) || el._rect.left;
      const top = parseFloat(el.style.top) || el._rect.top;
      const width = parseFloat(el.style.width) || el._rect.width;
      const height = parseFloat(el.style.height) || el._rect.height;
      return { left, top, width, height, right: left + width, bottom: top + height };
    },
    appendChild(child) {
      child.parentNode = el;
      child.isConnected = true;
      el.children.push(child);
      if (ownerDoc) ownerDoc._all.add(child);
      return child;
    },
    remove() {
      if (el.parentNode) {
        el.parentNode.children = el.parentNode.children.filter(c => c !== el);
      }
      el.parentNode = null;
      el.isConnected = false;
      if (ownerDoc) ownerDoc._all.delete(el);
    },
    contains(other) {
      let cur = other;
      while (cur) {
        if (cur === el) return true;
        cur = cur.parentNode;
      }
      return false;
    },
    matches(selector) {
      return selector.split(',').some((part) => {
        const s = part.trim();
        if (!s) return false;
        if (s.startsWith('#')) return el.id === s.slice(1);
        const m = s.match(/\.([a-zA-Z0-9_-]+)/g);
        if (m) return m.every(c => el.classList.contains(c.slice(1)));
        return el.tagName.toLowerCase() === s.toLowerCase();
      });
    },
    closest(selector) {
      let cur = el;
      while (cur) {
        if (cur.matches?.(selector)) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    querySelector(selector) {
      return el.querySelectorAll(selector)[0] || null;
    },
    querySelectorAll(selector) {
      const out = [];
      const visit = (node) => {
        for (const child of node.children || []) {
          if (child.matches?.(selector)) out.push(child);
          visit(child);
        }
      };
      visit(el);
      return out;
    },
  };
  classes.forEach(c => el.classList.add(c));
  Object.defineProperty(el, 'className', {
    get() { return el.classList.toArray().join(' '); },
    set(val) {
      for (const old of el.classList.toArray()) el.classList.remove(old);
      String(val || '').split(/\s+/).filter(Boolean).forEach(t => el.classList.add(t));
    },
  });
  return el;
}

function createMockEnvironment() {
  const docEmitter = makeEmitter();
  const winEmitter = makeEmitter();
  const doc = {
    _all: new Set(),
    readyState: 'complete',
    documentElement: null,
    body: null,
    addEventListener: docEmitter.addEventListener.bind(docEmitter),
    removeEventListener: docEmitter.removeEventListener.bind(docEmitter),
    dispatchEvent: docEmitter.dispatchEvent.bind(docEmitter),
    listenerCount: docEmitter.listenerCount.bind(docEmitter),
    createElement(tag) {
      const node = makeElement(tag, { ownerDoc: doc });
      doc._all.add(node);
      return node;
    },
    getElementById(id) {
      for (const el of doc._all) if (el.id === id) return el;
      return null;
    },
    querySelector(selector) { return doc.querySelectorAll(selector)[0] || null; },
    querySelectorAll(selector) {
      const out = [];
      for (const el of doc._all) if (el.matches?.(selector)) out.push(el);
      return out;
    },
  };
  doc.documentElement = makeElement('html', { ownerDoc: doc });
  doc.body = makeElement('body', { ownerDoc: doc });
  doc._all.add(doc.documentElement);
  doc._all.add(doc.body);

  const storage = new Map();
  const win = {
    innerWidth: 1400,
    innerHeight: 900,
    addEventListener: winEmitter.addEventListener.bind(winEmitter),
    removeEventListener: winEmitter.removeEventListener.bind(winEmitter),
    dispatchEvent: winEmitter.dispatchEvent.bind(winEmitter),
  };
  globalThis.window = win;
  globalThis.document = doc;
  globalThis.localStorage = {
    getItem: (k) => storage.get(k) ?? null,
    setItem: (k, v) => storage.set(k, String(v)),
  };
  globalThis.MutationObserver = class {
    observe() {}
    disconnect() {}
  };
  globalThis.getComputedStyle = (el) => ({
    display: el.style.display || 'block',
    zIndex: el.style.zIndex || '250',
    getPropertyValue: (k) => el.style.getPropertyValue(k),
  });
  globalThis.requestAnimationFrame = (fn) => { fn(); return 1; };
  return { doc, win };
}

function drag(header, doc, { from, moves, to }) {
  header.dispatchEvent({
    type: 'mousedown',
    clientX: from[0],
    clientY: from[1],
    target: header,
    preventDefault() {},
  });
  for (const [x, y] of moves) {
    doc.dispatchEvent({ type: 'mousemove', clientX: x, clientY: y, preventDefault() {} });
  }
  doc.dispatchEvent({ type: 'mouseup', clientX: to[0], clientY: to[1], preventDefault() {} });
}

test('windowDrag enforces one strategy per window and protects shell-managed areas', async () => {
  const { doc } = createMockEnvironment();
  doc.documentElement.classList.add('myai-profile');

  const { makeWindowDraggable } = await import(`../myai/web/js/windowDrag.js?test=${Date.now()}`);

  // 1. Shell-managed modal inside html.myai-profile stays unmanaged by windowDrag
  const calModal = doc.createElement('div');
  calModal.id = 'calendar-modal';
  calModal.classList.add('modal');
  const calContent = doc.createElement('div');
  calContent.classList.add('modal-content');
  const calHeader = doc.createElement('div');
  calHeader.classList.add('modal-header');
  calContent.appendChild(calHeader);
  calModal.appendChild(calContent);
  doc.body.appendChild(calModal);

  const shellHandle = makeWindowDraggable(calModal, { content: calContent, header: calHeader });
  assert.equal(shellHandle.snap, 'shell');
  assert.equal(calHeader.style.cursor, '');
  assert.equal(calHeader.listenerCount('mousedown'), 0);

  // 2. snap: 'none' moves freely without docking or tiling
  const renameModal = doc.createElement('div');
  renameModal.id = 'rename-session-modal';
  renameModal.classList.add('modal');
  const renameContent = doc.createElement('div');
  renameContent.classList.add('modal-content');
  const renameHeader = doc.createElement('div');
  renameHeader.classList.add('modal-header');
  renameContent.appendChild(renameHeader);
  renameModal.appendChild(renameContent);
  doc.body.appendChild(renameModal);

  const noneHandle = makeWindowDraggable(renameModal, {
    content: renameContent,
    header: renameHeader,
    snap: 'none',
    enableResize: false,
  });
  assert.equal(noneHandle.snap, 'none');
  drag(renameHeader, doc, { from: [300, 140], moves: [[1390, 140]], to: [1390, 140] });
  assert.equal(renameContent.style.left, '1290px');
  assert.equal(renameModal.classList.contains('modal-right-docked'), false);
  assert.equal(renameContent.dataset._tileZone, undefined);
  assert.equal(doc.querySelector('#tile-ghost')?.classList.contains('visible') || false, false);
  noneHandle.reset();
  assert.equal(renameContent.style.left, '');

  // 3. snap: 'dock' docks on the left and right edge via modalSnap (no tile ghost)
  const settingsModal = doc.createElement('div');
  settingsModal.id = 'settings-modal';
  settingsModal.classList.add('modal');
  const settingsContent = doc.createElement('div');
  settingsContent.classList.add('modal-content', 'settings-modal-content');
  const settingsHeader = doc.createElement('div');
  settingsHeader.classList.add('modal-header');
  settingsContent.appendChild(settingsHeader);
  settingsModal.appendChild(settingsContent);
  doc.body.appendChild(settingsModal);

  const dockHandle = makeWindowDraggable(settingsModal, {
    content: settingsContent,
    header: settingsHeader,
    snap: 'dock',
    enableResize: false,
  });
  assert.equal(dockHandle.snap, 'dock');

  drag(settingsHeader, doc, { from: [300, 140], moves: [[10, 140]], to: [10, 140] });
  assert.equal(settingsModal.classList.contains('modal-left-docked'), true);
  assert.equal(settingsContent.dataset._tileZone, undefined);
  dockHandle.reset();
  assert.equal(doc.body.classList.contains('left-dock-active'), false);

  // Right edge docks exclusively via modalSnap (no #tile-ghost)
  settingsContent.style.left = '200px';
  drag(settingsHeader, doc, { from: [300, 140], moves: [[1380, 140]], to: [1380, 140] });
  assert.equal(settingsModal.classList.contains('modal-right-docked'), true);
  assert.equal(doc.body.classList.contains('right-dock-active'), true);
  assert.equal(settingsContent.dataset._tileZone, undefined);
  assert.equal(doc.querySelector('#tile-ghost')?.classList.contains('visible') || false, false);

  // Pulling further than UNSNAP_PX away from right edge undocks smoothly
  drag(settingsHeader, doc, { from: [1300, 140], moves: [[1100, 140]], to: [1100, 140] });
  assert.equal(settingsModal.classList.contains('modal-right-docked'), false);
  assert.equal(doc.body.classList.contains('right-dock-active'), false);

  // Immediately clicking close button inside header after drag must NOT be swallowed
  const closeBtn = doc.createElement('button');
  closeBtn.classList.add('close-btn');
  settingsHeader.appendChild(closeBtn);
  let closedAfterDrag = false;
  closeBtn.addEventListener('click', () => { closedAfterDrag = true; });
  drag(settingsHeader, doc, { from: [400, 140], moves: [[500, 140]], to: [500, 140] });
  settingsHeader.dispatchEvent({
    type: 'click',
    target: closeBtn,
    isTrusted: true,
    stopPropagation() { assert.fail('close button click must not be stopped'); },
    preventDefault() { assert.fail('close button click must not be prevented'); },
  });
  closeBtn.dispatchEvent({ type: 'click', target: closeBtn, isTrusted: true });
  assert.equal(closedAfterDrag, true);

  // Reset tears down dock completely
  drag(settingsHeader, doc, { from: [300, 140], moves: [[1380, 140]], to: [1380, 140] });
  assert.equal(settingsModal.classList.contains('modal-right-docked'), true);
  dockHandle.reset();
  assert.equal(settingsModal.classList.contains('modal-right-docked'), false);
  assert.equal(doc.body.classList.contains('right-dock-active'), false);
  assert.equal(settingsContent.style.width, '');

  // 4. snap: 'tile' uses tileManager exclusively (never modalSnap)
  const toolModal = doc.createElement('div');
  toolModal.id = 'custom-tool-modal';
  toolModal.classList.add('modal');
  const toolContent = doc.createElement('div');
  toolContent.classList.add('modal-content');
  const toolHeader = doc.createElement('div');
  toolHeader.classList.add('modal-header');
  toolContent.appendChild(toolHeader);
  toolModal.appendChild(toolContent);
  doc.body.appendChild(toolModal);

  const tileHandle = makeWindowDraggable(toolModal, {
    content: toolContent,
    header: toolHeader,
    snap: 'tile',
    enableResize: false,
  });
  assert.equal(tileHandle.snap, 'tile');
  drag(toolHeader, doc, { from: [300, 140], moves: [[1390, 200]], to: [1390, 200] });
  assert.equal(toolContent.dataset._tileZone, 'right-half');
  assert.equal(toolModal.classList.contains('modal-right-docked'), false);
  assert.equal(doc.body.classList.contains('right-dock-active'), false);

  // Dragging away unsnaps tile cleanly
  drag(toolHeader, doc, { from: [1100, 200], moves: [[800, 220]], to: [800, 220] });
  assert.equal(toolContent.dataset._tileZone, undefined);
  tileHandle.reset();
});

function makeDialog(doc, id) {
  const modal = doc.createElement('div');
  modal.id = id;
  modal.classList.add('modal');
  const content = doc.createElement('div');
  content.classList.add('modal-content');
  const header = doc.createElement('div');
  header.classList.add('modal-header');
  content.appendChild(header);
  modal.appendChild(content);
  doc.body.appendChild(modal);
  return { modal, content, header };
}

test('theme window docks at the sides and fills the screen above the top edge', async () => {
  const { doc } = createMockEnvironment();
  const { makeWindowDraggable } = await import(`../myai/web/js/windowDrag.js?test=theme${Date.now()}`);
  const { modal, content, header } = makeDialog(doc, 'theme-modal');
  const handle = makeWindowDraggable(modal, { content, header, tileZones: ['fullscreen'], enableResize: false });

  drag(header, doc, { from: [600, 140], moves: [[600, 0]], to: [600, 0] });
  assert.equal(content.dataset._tileZone, 'fullscreen');
  assert.equal(modal.classList.contains('modal-right-docked'), false);

  drag(header, doc, { from: [600, 10], moves: [[600, 300]], to: [600, 300] });
  assert.equal(content.dataset._tileZone, undefined);

  drag(header, doc, { from: [600, 140], moves: [[1390, 140]], to: [1390, 140] });
  assert.equal(modal.classList.contains('modal-right-docked'), true);
  assert.equal(content.dataset._tileZone, undefined);
  handle.reset();
});

test('dialogs without own wiring tile at the edge, wired and shell-managed ones are left alone', async () => {
  const { doc } = createMockEnvironment();
  doc.documentElement.classList.add('myai-profile');
  const { makeWindowDraggable, tileUnwiredDialogs } = await import(`../myai/web/js/windowDrag.js?test=unwired${Date.now()}`);
  tileUnwiredDialogs(doc);
  const press = (header, to) => {
    doc.dispatchEvent({ type: 'mousedown', button: 0, clientX: 600, clientY: 140, target: header });
    doc.dispatchEvent({ type: 'mousemove', clientX: to[0], clientY: to[1] });
    doc.dispatchEvent({ type: 'mouseup', clientX: to[0], clientY: to[1] });
  };

  const help = makeDialog(doc, 'myai-help-modal');
  press(help.header, [620, 150]);
  assert.equal(help.content.dataset._tileZone, undefined);
  assert.equal(help.content.style.left || '', '', 'no free movement');
  press(help.header, [1390, 200]);
  assert.equal(help.content.dataset._tileZone, 'right-half');

  const shell = makeDialog(doc, 'calendar-modal');
  press(shell.header, [1390, 200]);
  assert.equal(shell.content.dataset._tileZone, undefined);

  const wired = makeDialog(doc, 'wired-modal');
  makeWindowDraggable(wired.modal, { content: wired.content, header: wired.header, snap: 'none', enableResize: false });
  press(wired.header, [1390, 200]);
  assert.equal(wired.content.dataset._tileZone, undefined);
});
