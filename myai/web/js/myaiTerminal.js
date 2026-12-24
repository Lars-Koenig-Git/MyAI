// Terminal (nur am PC): der Bereich mit der Kommandozeile dieses Computers und der Schalter dafür unter „Für Entwickler“.
// Die Shell läuft auf dem Server (myai/terminal_routes.py), xterm zeigt sie. MyAI liest nicht mit: Was hier steht, geht
// an kein Modell und wird nicht gespeichert. Es folgt immer nur das sichtbare Terminal der Ausgabe; ein anderes holt beim
// Zurückkommen nach, was fehlt.
import Modals from './modalManager.js?v=20261210v10';
import uiModule from './ui.js?v=20261223v51';
import { bindMenuDismiss } from './escMenuStack.js?v=20261223v51';

const API = '/api/myai/terminal';
const AREA = 'myai-terminal-modal';
const OFF = 'Das Terminal ist ausgeschaltet.';
const RETRY_MS = 1500;

let state = {possible: false, enabled: false, terminals: [], folders: []};
let modal = null;
let engine = null;
let front = '';
const views = new Map(); // id → {id, title, running, host, screen, fit, position, …}

async function call(path = '', {method = 'GET', body} = {}) {
  let response;
  try {
    response = await fetch(API + path, {method, credentials: 'same-origin', cache: 'no-store',
      ...(body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {})});
  } catch { throw new Error('MyAI ist gerade nicht erreichbar.'); }
  const data = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) {
    throw Object.assign(new Error(typeof data?.detail === 'string' ? data.detail : 'Das hat nicht geklappt. Bitte versuche es noch einmal.'),
      {status: response.status});
  }
  return data;
}

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

function loadEngine() {
  engine ||= (async () => {
    for (const href of ['/static/lib/xterm/xterm.css', '/static/css/terminal.css?v=20261223v51']) {
      document.head.append(el('link', {rel: 'stylesheet', href}));
    }
    const [{Terminal}, {FitAddon}] = await Promise.all([import('/static/lib/xterm/xterm.mjs'), import('/static/lib/xterm/addon-fit.mjs')]);
    return {Terminal, FitAddon};
  })();
  engine.catch(() => { engine = null; });
  return engine;
}

// xterm braucht fertige Farben; der Browser rechnet die Werte des Designs dafür um.
function colours() {
  const probe = el('span', {hidden: true});
  modal.append(probe);
  const value = name => { probe.style.color = `var(${name})`; return getComputedStyle(probe).color; };
  const theme = {background: value('--myai-canvas'), foreground: value('--myai-ink'), cursor: value('--myai-violet'),
    cursorAccent: value('--myai-canvas')};
  probe.remove();
  return theme;
}

const isOpen = () => !!modal && !modal.classList.contains('hidden') && getComputedStyle(modal).display !== 'none';
const part = name => modal.querySelector(`[data-terminal-${name}]`);

function toBytes(text) {
  const raw = atob(text);
  const bytes = new Uint8Array(raw.length);
  for (let index = 0; index < raw.length; index++) bytes[index] = raw.charCodeAt(index);
  return bytes;
}

// Tasten gehen der Reihe nach hinaus; was währenddessen getippt wird, sammelt sich.
async function send(view, text) {
  view.typed += text;
  if (view.sending) return;
  view.sending = true;
  try {
    while (view.typed) {
      const next = view.typed.slice(0, 16_000);
      view.typed = view.typed.slice(next.length);
      await call(`/sessions/${view.id}/input`, {method: 'POST', body: {text: next}});
    }
  } catch (error) {
    view.typed = '';
    if (view.running) uiModule.showError(error.message);
  } finally { view.sending = false; }
}

async function follow(view) {
  if (view.follower) return;
  const follower = view.follower = new AbortController();
  try {
    while (!follower.signal.aborted && view.running) {
      try {
        const response = await fetch(`${API}/sessions/${view.id}/output?after=${view.position}`,
          {credentials: 'same-origin', cache: 'no-store', signal: follower.signal});
        if (response.status === 404 || response.status === 403) { ended(view); break; }
        if (!response.ok) throw new Error(String(response.status));
        const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
        let rest = '';
        for (;;) {
          const {value, done} = await reader.read();
          if (done) break;
          const lines = (rest + value).split('\n');
          rest = lines.pop();
          for (const line of lines) if (line.startsWith('data: ')) await show(view, JSON.parse(line.slice(6)));
        }
      } catch {
        if (follower.signal.aborted) break;
      }
      if (view.running) await new Promise(resolve => setTimeout(resolve, RETRY_MS));
    }
  } finally { if (view.follower === follower) view.follower = null; }
}

// Ausgabe, die schon einmal zu sehen war, enthält womöglich Fragen eines Programms an das Terminal. Die sind längst
// beantwortet: Beim Nachholen antwortet xterm deshalb nicht noch einmal (es sähe aus wie getippter Text).
async function show(view, event) {
  if (event.ended) { ended(view); return; }
  if ('seen' in event) { view.seen = event.seen; return; }
  if (event.from > view.position && view.position) view.screen.reset();
  const bytes = toBytes(event.data);
  const old = Math.max(0, Math.min(bytes.length, view.seen - event.from));
  view.position = event.from + bytes.length;
  if (old) {
    view.silent = true;
    await new Promise(resolve => view.screen.write(bytes.subarray(0, old), resolve));
    view.silent = false;
  }
  if (old < bytes.length) await new Promise(resolve => view.screen.write(bytes.subarray(old), resolve));
}

function ended(view) {
  if (!view.running) return;
  view.running = false;
  view.screen.options.disableStdin = true;
  view.screen.options.cursorBlink = false;
  drawTabs();
  drawNote();
}

function fit(view) {
  if (!isOpen() || view.id !== front || !view.host.clientWidth || !view.host.clientHeight) return;
  view.fit.fit();
}

async function addView(info) {
  const {Terminal, FitAddon} = await loadEngine();
  const host = el('div', {className: 'myai-terminal-screen', hidden: true});
  host.setAttribute('role', 'tabpanel');
  host.setAttribute('aria-label', info.title);
  part('screens').append(host);
  const screen = new Terminal({fontFamily: getComputedStyle(modal).getPropertyValue('--font-mono') || 'monospace', fontSize: 14,
    cursorBlink: true, scrollback: 5000, theme: colours(), minimumContrastRatio: 4.5});
  const view = {...info, host, screen, fit: new FitAddon(), position: 0, seen: 0, silent: false, typed: '', sending: false, follower: null};
  screen.loadAddon(view.fit);
  screen.open(host);
  screen.textarea?.setAttribute('aria-label', `${info.title}, Eingabe`);
  screen.onData(text => { if (!view.silent && view.running) void send(view, text); });
  screen.onResize(({cols, rows}) => {
    if (view.running) call(`/sessions/${view.id}/size`, {method: 'POST', body: {cols, rows}}).catch(() => {});
  });
  // Wie in üblichen Terminals: Strg+C kopiert, solange etwas markiert ist, sonst hält es das Programm an.
  screen.attachCustomKeyEventHandler(event => {
    if (event.type !== 'keydown' || !event.ctrlKey || event.altKey || event.metaKey) return true;
    const key = event.key.toLowerCase();
    if (key === 'v') return false;  // das Einfügen übernimmt der Browser
    if (key === 'c' && screen.hasSelection()) {
      event.preventDefault();
      navigator.clipboard.writeText(screen.getSelection()).catch(() => uiModule.showError('Kopieren hat nicht geklappt.'));
      screen.clearSelection();
      return false;
    }
    if (key === 'c' && event.shiftKey) { event.preventDefault(); return false; }
    return true;
  });
  new ResizeObserver(() => fit(view)).observe(host);
  views.set(view.id, view);
  return view;
}

function dropView(view) {
  view.follower?.abort();
  view.screen.dispose();
  view.host.remove();
  views.delete(view.id);
}

function bringUp(id, {focus = true} = {}) {
  front = views.has(id) ? id : [...views.keys()].at(-1) || '';
  for (const view of views.values()) {
    view.host.hidden = view.id !== front;
    if (view.id !== front) view.follower?.abort();
  }
  drawTabs();
  drawNote();
  const view = views.get(front);
  if (!view) return;
  fit(view);
  if (view.running && isOpen()) void follow(view);
  if (focus) view.screen.focus();
}

function drawTabs() {
  const list = part('tabs');
  list.replaceChildren(...[...views.values()].map((view, index, all) => {
    const same = all.filter(other => other.title === view.title);
    const name = same.length > 1 ? `${view.title} ${same.indexOf(view) + 1}` : view.title;
    const tab = el('button', {type: 'button', className: 'myai-terminal-tab', textContent: view.running ? name : `${name} (beendet)`,
      onclick: () => bringUp(view.id)});
    tab.setAttribute('role', 'tab');
    tab.setAttribute('aria-selected', String(view.id === front));
    const close = el('button', {type: 'button', className: 'myai-terminal-end', textContent: '×', title: `${name} beenden`,
      onclick: () => void end(view, name)});
    close.setAttribute('aria-label', `${name} beenden`);
    return el('span', {className: 'myai-terminal-entry'}, tab, close);
  }));
}

function drawNote() {
  const note = part('note');
  const view = views.get(front);
  const button = (text, run) => el('button', {type: 'button', className: 'confirm-btn confirm-btn-primary', textContent: text, onclick: run});
  let content = [];
  if (!state.enabled) {
    content = [el('p', {textContent: OFF}), button('In den Einstellungen einschalten', () => {
      void import('./settings.js?v=20261223v51').then(module => module.open('developer'));
    })];
  } else if (!view) content = [el('p', {textContent: 'Kein Terminal offen.'}), button('Neues Terminal', () => void begin())];
  else if (!view.running) content = [el('p', {textContent: 'Dieses Terminal ist beendet.'}), button('Neues Terminal', () => void begin())];
  note.replaceChildren(...content);
  note.hidden = !content.length;
  part('new').hidden = !state.enabled;
}

async function begin(folder = null) {
  const button = part('new');
  if (button.disabled) return;
  button.disabled = true;
  try {
    const info = await call('/sessions', {method: 'POST', body: folder ? {folder} : {}});
    await addView(info);
    bringUp(info.id);
  } catch (error) { uiModule.showError(error.message); }
  finally { button.disabled = false; }
}

async function end(view, name) {
  if (view.running && !await uiModule.styledConfirm('Was darin noch läuft, wird beendet.',
    {title: `„${name}“ beenden?`, confirmText: 'Beenden', cancelText: 'Abbrechen', danger: true})) return;
  try { await call(`/sessions/${view.id}`, {method: 'DELETE'}); }
  catch (error) { if (error.status !== 404) { uiModule.showError(error.message); return; } }
  dropView(view);
  bringUp(front);
}

// „+“: ohne Projektordner sofort, sonst mit der Wahl, wo das Terminal beginnt.
function chooseNew(event) {
  if (!state.folders.length) { void begin(); return; }
  event.stopPropagation();
  const button = part('new');
  if (button.getAttribute('aria-expanded') === 'true') return;
  const menu = el('div', {className: 'myai-terminal-menu'});
  menu.setAttribute('role', 'menu');
  const close = bindMenuDismiss(menu, () => { menu.remove(); button.setAttribute('aria-expanded', 'false'); });
  for (const folder of [{id: null, label: 'Persönlicher Ordner'}, ...state.folders]) {
    const item = el('button', {type: 'button', textContent: folder.label, onclick: () => { close(); void begin(folder.id); }});
    item.setAttribute('role', 'menuitem');
    menu.append(item);
  }
  button.setAttribute('aria-expanded', 'true');
  button.after(menu);
  menu.firstElementChild.focus();
}

async function refresh() {
  try { state = await call(); } catch { return false; }
  const entry = document.querySelector('.myai-primary-nav [data-myai-workspace="terminal"]');
  if (entry) entry.hidden = !state.enabled;
  return true;
}

async function open() {
  if (!modal) build();
  modal.style.display = '';
  modal.classList.remove('hidden');
  modal.removeAttribute('aria-hidden');
  await refresh();
  if (!state.enabled) { drawTabs(); drawNote(); return; }
  try {
    for (const info of state.terminals) if (!views.has(info.id)) await addView(info);
  } catch { uiModule.showError('Das Terminal ließ sich nicht laden. Bitte die Seite neu laden.'); return; }
  if (!isOpen()) return;
  if (views.size) bringUp(front);
  else await begin();
}

function close() {
  if (!modal) return;
  modal.classList.add('hidden');
  modal.setAttribute('aria-hidden', 'true');
  for (const view of views.values()) view.follower?.abort();
}

function build() {
  void loadEngine().catch(() => {});
  modal = el('div', {id: AREA, className: 'modal hidden'});
  modal.innerHTML = `<div class="modal-content"><div class="modal-header"><h4>Terminal</h4>
      <button type="button" class="close-btn" id="myai-terminal-close" aria-label="Terminal schließen">✖</button></div>
    <div class="modal-body">
      <div class="myai-terminal-bar"><div class="myai-terminal-tabs" role="tablist" aria-label="Offene Terminals" data-terminal-tabs></div>
        <span class="myai-terminal-add"><button type="button" class="myai-terminal-new" data-terminal-new title="Neues Terminal"
          aria-label="Neues Terminal" aria-expanded="false">+</button></span></div>
      <div class="myai-terminal-note" data-terminal-note hidden></div>
      <div class="myai-terminal-screens" data-terminal-screens></div>
    </div></div>`;
  document.body.append(modal);
  modal.querySelector('#myai-terminal-close').addEventListener('click', close);
  part('new').addEventListener('click', chooseNew);
  Modals.register(AREA, {closeFn: close});
  // Ein anderes Design gilt auch für offene Terminals.
  new MutationObserver(() => { for (const view of views.values()) view.screen.options.theme = colours(); })
    .observe(document.documentElement, {attributes: true, attributeFilter: ['class', 'style', 'data-myai-look']});
}

window.myaiTerminalArea = {open, close, isOpen, offered: () => state.enabled};

/** Der Schalter unter „Für Entwickler“; wo es kein Terminal geben kann (Handy, fehlendes Recht), bleibt die Karte weg. */
export function mountTerminalSwitch(panel) {
  const card = el('div', {className: 'admin-card', hidden: true});
  card.innerHTML = `<h2>Terminal</h2>
    <label class="myai-developer-toggle"><input type="checkbox" id="myai-terminal-enabled"> Terminal im Menü zeigen</label>
    <p class="small">Die Kommandozeile dieses Computers, z. B. um eigene Programme zu starten. Befehle laufen mit deinen Rechten.
      MyAI liest nicht mit und führt dort nichts aus.</p>`;
  panel.querySelector('.settings-panel-intro').after(card);
  const box = card.querySelector('input');
  async function load() {
    if (!await refresh()) return;
    card.hidden = !state.possible;
    box.checked = state.enabled;
  }
  box.addEventListener('change', async () => {
    const enabled = box.checked;
    const running = state.terminals.some(item => item.running) || [...views.values()].some(view => view.running);
    if (!enabled && running && !await uiModule.styledConfirm('Was darin noch läuft, wird beendet.',
      {title: 'Terminal ausschalten?', confirmText: 'Ausschalten', cancelText: 'Abbrechen', danger: true})) { box.checked = true; return; }
    box.disabled = true;
    try {
      await call('', {method: 'PUT', body: {enabled}});
      if (!enabled) {
        for (const view of [...views.values()]) dropView(view);
        front = '';
      }
      uiModule.showToast(enabled ? 'Das Terminal steht jetzt im Menü.' : 'Terminal ausgeschaltet.');
    } catch (error) { uiModule.showError(error.message); }
    finally { box.disabled = false; await load(); if (isOpen()) void open(); }
  });
  return {load};
}

if (!/\bMyAIAndroid\b/.test(navigator.userAgent)) void refresh();
