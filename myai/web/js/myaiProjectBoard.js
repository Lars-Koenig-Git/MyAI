// Die Pinnwand eines Projekts: Kacheln zum Verschieben, Entfernen und Hinzufügen. Welche Kacheln in welcher Reihenfolge
// stehen, gehört zum Projekt und liegt auf dem Server (myai/project_board.py): jede Änderung geht dorthin, derselbe
// Befehl wie im Projektchat, und die Antwort ist die neue Pinnwand. Titel und Namen sind fremde Daten und werden nur
// als Text eingesetzt.

import { extensionsFor, packageIcon, packagePart, tileHidden } from './myaiExtensions.js';
import { tablePart } from './myaiTables.js?v=20261224v56';
import { addTools, freeTools, hasTools, toolPicker } from './myaiToolPicker.js?v=20261221v1';

const LINES = 4;
// Bis 13c lag die Reihenfolge je Gerät hier; sie wird beim ersten Öffnen einmal übernommen und danach nicht mehr gelesen.
const OLD_KEY = 'myai-project-board:';
const ICON = {
  extension: '<path d="M4 20V4m0 16h16M9 16v-5m5 5V6m5 10V9"/>',
  tabelle: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M3 15h18M9 4v16"/>',
  chats: '<path d="M21 15a2 2 0 0 1-2 2H8l-5 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2Z"/>',
  files: '<path d="M3 6h6l2 2h10v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  calendar: '<rect x="3" y="4" width="18" height="17" rx="3"/><path d="M8 2v4M16 2v4M3 10h18"/>',
  tasks: '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="m8 12 2.5 2.5L16 9"/>',
  mail: '<rect x="2" y="4" width="20" height="16" rx="3"/><path d="m3 7 9 6 9-6"/>',
  note: '<path d="M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2Z"/>',
  document: '<path d="M6 2h8l4 4v16H6Z"/><path d="M14 2v5h5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  open: '<path d="M5 12h14M13 6l6 6-6 6"/>',
  remove: '<path d="M6 6l12 12M18 6 6 18"/>',
  more: '<circle cx="5" cy="12" r="1.2"/><circle cx="12" cy="12" r="1.2"/><circle cx="19" cy="12" r="1.2"/>',
};

function node(tag, className = '', text = '') {
  const made = document.createElement(tag);
  made.className = className;
  made.textContent = text;
  return made;
}

function icon(name) {
  const holder = node('span', 'myai-board-icon');
  holder.setAttribute('aria-hidden', 'true');
  holder.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">${ICON[name]}</svg>`;
  return holder;
}

function smallButton(name, label, action) {
  const button = node('button', 'myai-board-button');
  button.type = 'button';
  button.title = label;
  button.setAttribute('aria-label', label);
  button.append(icon(name));
  button.addEventListener('click', action);
  return button;
}

function row(title, action, {sign = '', detail = ''} = {}) {
  const button = node('button', 'myai-board-row');
  button.type = 'button';
  if (sign) button.append(icon(sign));
  button.append(node('span', 'myai-board-name', title));
  if (detail) button.append(node('small', '', detail));
  button.addEventListener('click', action);
  return button;
}

const hint = text => node('p', 'myai-board-empty', text);

// Wann ein Chat zuletzt lief, kurz: „14:05“ heute, „gestern“, sonst „3. Dez.“.
export function when(value, now = new Date()) {
  const at = new Date(value || NaN);
  if (Number.isNaN(at.getTime())) return '';
  const day = date => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const days = Math.round((day(now) - day(at)) / 86400000);
  if (days === 0) return at.toLocaleTimeString('de-DE', {hour: '2-digit', minute: '2-digit'});
  if (days === 1) return 'gestern';
  return at.toLocaleDateString('de-DE', {day: 'numeric', month: 'short',
    ...(at.getFullYear() === now.getFullYear() ? {} : {year: 'numeric'})});
}

async function read(url, options = {}) {
  const response = await fetch(url, {credentials: 'same-origin', cache: 'no-store', ...options,
    ...(options.body ? {headers: {'Content-Type': 'application/json'}} : {})});
  if (!response.ok) {
    const detail = await response.json().then(body => body?.detail, () => null);
    throw new Error(typeof detail === 'string' ? detail : 'Gerade nicht verfügbar.');
  }
  return response.json();
}

function storage() {
  try { return globalThis.localStorage || null; } catch (_) { return null; }
}

// Zuletzt gezeigte Pinnwand je Projekt: beim erneuten Öffnen sofort da, der Server bestätigt sie gleich danach.
const seen = new Map();

// Eine geöffnete Pinnwand liest ihre Kacheln neu, wenn der Chat, das Protokoll oder ein Befehl eines Pakets (eine
// Ansicht auf die Pinnwand gelegt, heruntergenommen oder gelöscht) sie geändert haben kann.
const open = new Map();
function listen() {
  if (listen.done) return;
  listen.done = true;
  const again = () => {
    for (const [host, reload] of open) {
      if (host.isConnected === false) open.delete(host);
      else reload();
    }
  };
  globalThis.window?.addEventListener?.('myai:reply-finished', again);
  globalThis.window?.addEventListener?.('myai:board-changed', again);
  globalThis.window?.addEventListener?.('myai:extension-values', again);
  globalThis.window?.addEventListener?.('myai:tables-changed', again);
}

/** actions: chats, moreChats, allChats, openChat, newChat, chatMenu, openFile, openSection, openApp, menu, notify, taskChanged,
 * fail (myaiProjectPlace.js). */
export function renderBoard(host, project, actions) {
  const turn = {};
  host._myaiBoard = turn;
  const path = `/api/projects/${encodeURIComponent(project.id)}/board`;
  const extra = new Map();
  const controls = new Map();
  for (const item of extensionsFor(project)) {
    for (const kind of item.tiles) extra.set('package:' + item.id + ':' + kind.id, {item, part: 'tile:' + kind.id});
  }
  let board = seen.get(project.id) || null;
  const data = {files: null, overview: null, filesError: '', overviewError: ''};
  const done = new Set();
  let dragged = '';
  let picking = false;  // „Werkzeug hinzufügen“ is open
  const toolArea = extensionsFor(project).find(item => item.granted && hasTools(item));

  const current = () => host._myaiBoard === turn;

  // Jede Änderung geht an den Server; seine Antwort ist die Pinnwand, wie sie jetzt ist.
  async function send(change, {redraw = true} = {}) {
    try {
      const result = await read(path, {method: 'POST', body: JSON.stringify(change)});
      seen.set(project.id, result);
      if (current()) { board = result; if (redraw) draw(); }
      return result;
    } catch (error) {
      actions.fail(error);
      void load();
      return null;
    }
  }

  async function load() {
    let found;
    try { found = await read(path); } catch (error) { if (current() && !board) host.replaceChildren(hint(error.message)); return; }
    const keep = storage();
    const key = OLD_KEY + project.id;
    let old = null;
    try { old = JSON.parse(keep?.getItem(key) ?? 'null'); } catch (_) { /* unlesbar: nichts zu übernehmen */ }
    // Auch eine früher ganz geleerte Pinnwand ([]) wird übernommen, sonst kämen die Standardkacheln zurück.
    if (!found.stored && Array.isArray(old)) {
      try { found = await read(path, {method: 'POST', body: JSON.stringify({op: 'adopt', order: old.slice(0, 60).map(String)})}); }
      catch (_) { old = null; }
    }
    if (old !== null || found.stored) { try { keep?.removeItem(key); } catch (_) { /* gesperrt */ } }
    seen.set(project.id, found);
    if (!current()) return;
    board = found;
    if (!picking) draw();
  }

  async function moveTo(tile, target) {
    const order = board.tiles.map(item => item.id);
    const from = order.indexOf(tile);
    if (from < 0 || target < 0 || target >= order.length || from === target) return;
    await send({op: 'move', tile, index: target});
  }

  // „Entfernen“ im Kachelmenü: sofort weg, die Meldung holt die Kachel an dieselbe Stelle zurück. Eine behaltene
  // Ansicht bleibt dabei erhalten; die Meldung sagt, wo sie wieder zu holen ist (Paket 15).
  async function remove(tile) {
    const result = await send({op: 'remove', tile: tile.id});
    const text = tile.view
      ? `„${tile.name}“ ist von der Pinnwand. Über „${toolArea ? 'Werkzeug' : 'Kachel'} hinzufügen“ holst du sie zurück.`
      : `„${tile.name}“ entfernt.`;
    if (result) actions.notify(text, () => void send({op: 'restore', tile: tile.id, index: result.index, since: result.at}));
  }

  const body = {
    chats() {
      const chats = actions.chats();
      return [...chats.slice(0, LINES).map(chat => {
        const name = chat.name || 'Neuer Chat';
        const line = node('div', 'myai-board-chat');
        line.append(row(name, () => actions.openChat(chat.id),
          {sign: 'chats', detail: when(chat.last_message_at || chat.updated_at || chat.created_at)}),
        smallButton('more', `Mehr zu ${name}`, event => actions.chatMenu(chat.id, event.currentTarget)));
        return line;
      }), ...(actions.moreChats(LINES) ? [row('Alle Chats', () => actions.allChats(), {sign: 'chats'})] : []),
      row('Neuer Chat', () => actions.newChat(''), {sign: 'plus'})];
    },
    files() {
      if (data.filesError) return [hint(data.filesError)];
      if (!data.files) return [hint('Wird geladen …')];
      const {files = [], folders = []} = data.files;
      if (!files.length && !folders.length) return [row('Datei hinzufügen', () => actions.openSection('files'), {sign: 'plus'})];
      const inside = id => files.filter(file => file.folder === id).length;
      return [
        ...folders.map(folder => row(folder.name, () => actions.openSection('files'), {sign: 'files', detail: String(inside(folder.id))})),
        ...files.filter(file => !file.folder).map(file => row(file.title, () => actions.openFile(file), {sign: 'document'})),
      ].slice(0, LINES);
    },
    calendar() {
      const events = data.overview.events || [];
      if (!events.length) return [hint('Keine anstehenden Termine.')];
      return events.slice(0, LINES).map(event => row(event.summary,
        () => actions.openApp('calendar', {date: event.dtstart?.slice(0, 10)}), {detail: event.when}));
    },
    tasks() {
      const tasks = data.overview.tasks || [];
      if (!tasks.length) return [hint('Keine offenen To-dos.')];
      return tasks.slice(0, LINES).map(task => {
        const line = node('label', 'myai-board-row myai-board-task');
        const box = node('input');
        box.type = 'checkbox';
        box.checked = done.has(task.id);
        box.addEventListener('change', () => void tick(task, box));
        line.append(box, node('span', 'myai-board-name', task.title));
        if (task.due) line.append(node('small', '', task.due));
        return line;
      });
    },
    mail() {
      const {mail, board_mails: mails = []} = data.overview;
      if (!mail?.allowed) return [hint(mail?.reason || 'Mails sind nicht verfügbar.')];
      if (!mails.length) return [hint('Noch keine Mails aus diesem Projekt.')];
      return mails.slice(0, LINES).map(item => row(`${item.sender}: ${item.subject}`, () => actions.openApp('mail'), {detail: item.received}));
    },
    note() {
      const notes = data.overview.notes || [];
      if (!notes.length) return [row('Notiz hinzufügen', () => actions.openSection('files'), {sign: 'plus'})];
      return notes.slice(0, LINES).map(item => row(item.title,
        () => actions.openFile({id: item.id, kind: 'document', title: item.title}), {sign: 'document'}));
    },
  };

  async function tick(task, box) {
    box.disabled = true;
    try {
      await read(`/api/notes/${encodeURIComponent(task.id)}`, {method: 'PUT', body: JSON.stringify({board_status: box.checked ? 'done' : 'todo'})});
      if (box.checked) done.add(task.id); else done.delete(task.id);
      actions.taskChanged();
    } catch (error) {
      box.checked = !box.checked;
      actions.fail(error);
    } finally { box.disabled = false; }
  }

  function content(tile) {
    const {kind} = tile;
    if (kind === 'tabelle') {
      // Eine behaltene Ansicht einer Tabelle (myaiTables.js); die Kachel trägt ihre eigene Kennung.
      if (!controls.has(tile.id)) controls.set(tile.id, tablePart(project.id, 'tile', tile.id.split('~')[1] || ''));
      return [controls.get(tile.id)];
    }
    if (extra.has(kind)) {
      const {item, part} = extra.get(kind);
      // Das Paket bekommt die eigene Kennung der Kachel (bei mehrfach erlaubten Arten acht Zeichen).
      if (!controls.has(tile.id)) {
        controls.set(tile.id, packagePart(item, part, project.id, tile.id.split('~')[1] || ''));
      }
      return [controls.get(tile.id)];
    }
    if (!body[kind]) return [hint('Lässt sich gerade nicht anzeigen.')];
    if (kind !== 'chats' && kind !== 'files') {
      if (data.overviewError) return [hint(data.overviewError)];
      if (!data.overview) return [hint('Wird geladen …')];
    }
    return body[kind]();
  }

  // Was die Kachel als eigenen Reiter öffnet (→ in ihrem Kopf).
  const opens = {files: () => actions.openSection('files'), calendar: () => actions.openApp('calendar'),
    tasks: () => actions.openApp('tasks'), mail: () => actions.openApp('mail')};

  // Kacheln ausgeblendeter Seiten bleiben gespeichert und stehen nicht da; mit der Seite kommen sie zurück.
  const visible = () => board.tiles.filter(tile => !tileHidden(project, tile.kind));
  const addable = () => ({...board, addable: board.addable.filter(item => !tileHidden(project, item.kind))});

  function card(tile, place, order) {
    const {id, kind, name} = tile;
    // Verschoben wird auf der ganzen Pinnwand: die Stelle einer sichtbaren Kachel ist ihre Stelle dort.
    const index = board.tiles.indexOf(tile);
    // Nach der Kennung: die Pinnwand kann neu geladen sein, während das Menü offen ist.
    const at = number => board.tiles.findIndex(other => other.id === order[number]?.id);
    const made = node('section', 'myai-board-card');
    made.dataset.kind = kind;
    made.dataset.tile = id;
    made.draggable = true;
    made.addEventListener('dragstart', event => {
      dragged = id;
      made.classList.add('is-dragged');
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('text/plain', name);
    });
    made.addEventListener('dragover', event => { if (dragged && dragged !== id) event.preventDefault(); });
    made.addEventListener('drop', event => {
      event.preventDefault();
      const from = dragged;
      dragged = '';
      void moveTo(from, index);
    });
    made.addEventListener('dragend', () => { dragged = ''; made.classList.remove('is-dragged'); });

    // Mit der Maus zieht man die Kachel; Finger und Tastatur verschieben sie über ihr Menü (Titel oder ⋯), die
    // Tastatur auch mit den Pfeiltasten auf dem Titel. „An den Anfang“ und „Ans Ende“ führen weit in einem Schritt.
    const title = node('div', 'myai-board-title');
    title.tabIndex = 0;
    title.setAttribute('role', 'button');
    title.setAttribute('aria-label', `${name}: Kachel verschieben`);
    const source = extra.get(kind);
    const own = source ? node('span', 'myai-board-icon') : icon(ICON[kind] ? kind : 'extension');
    if (source) own.append(packageIcon(source.item));
    const heading = node('h2', '', name);
    title.append(own, heading);
    // A kept view's tile (14c) carries the view's title; the package reports it when it draws.
    made.addEventListener('myai:tile-title', event => {
      if (!event.detail) return;
      heading.textContent = event.detail;
      title.setAttribute('aria-label', `${event.detail}: Kachel verschieben`);
    });
    const focus = () => [...host.querySelectorAll?.('[data-tile]') || []].find(other => other.dataset.tile === id)
      ?.querySelector('.myai-board-title')?.focus();
    const move = async (event) => {
      const step = {ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1}[event.key];
      const far = {Home: 0, End: at(order.length - 1)}[event.key];
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); menu(title); return; }
      if (!step && far === undefined) return;
      event.preventDefault();
      await moveTo(id, far ?? at(place + step));
      focus();
    };
    const last = order.length - 1;
    // Nebeneinander heißt es „links/rechts“, einspaltig (Handy) „oben/unten“ – so, wie es beim Öffnen des Menüs liegt.
    const single = () => (globalThis.getComputedStyle?.(host)?.gridTemplateColumns || '').split(' ').filter(Boolean).length === 1;
    const menu = anchor => actions.menu(anchor, [
      ...(place > 1 ? [{label: 'An den Anfang', run: () => moveTo(id, 0)}] : []),
      ...(place ? [{label: single() ? 'Nach oben' : 'Nach links', run: () => moveTo(id, at(place - 1))}] : []),
      ...(place < last ? [{label: single() ? 'Nach unten' : 'Nach rechts', run: () => moveTo(id, at(place + 1))}] : []),
      ...(place < last - 1 ? [{label: 'Ans Ende', run: () => moveTo(id, at(last))}] : []),
      {label: 'Entfernen', run: () => remove({...tile, name: heading.textContent})},
    ], name);
    title.addEventListener('keydown', move);
    title.addEventListener('click', () => menu(title));

    const head = node('div', 'myai-board-head');
    head.append(title);
    if (opens[kind]) head.append(smallButton('open', `${name} als Reiter öffnen`, opens[kind]));
    const more = smallButton('more', `Mehr zu Kachel ${name}`, event => menu(event.currentTarget));
    more.setAttribute('aria-haspopup', 'menu');
    head.append(more);
    made.append(head, ...content(tile));
    const named = controls.get(id)?.dataset?.tileTitle;
    if (named) heading.textContent = named;
    return made;
  }

  // Paket 15: behaltene Ansichten, die nicht auf der Pinnwand liegen („Umsatz vormittags · kasse.csv“), und darunter
  // „Alle Ansichten …“, der Reiter mit allen.
  const choice = item => {
    if (item.all) return {label: item.name, run: () => window.myaiTabs?.openTables('alle')};
    if (item.tile) return {label: `${item.name} · ${item.detail}`, run: () => send({op: 'add', kind: item.kind, tile: item.tile})};
    return {label: item.name, run: () => send({op: 'add', kind: item.kind})};
  };

  // Mit Werkzeugen (Baukasten): dieselbe Auswahl wie im neuen Vorhaben, darunter abgesetzt MyAIs übrige Kacheln.
  function picker() {
    const tools = freeTools(toolArea, addable());
    const close = () => { picking = false; draw(); };
    return toolPicker({
      title: 'Werkzeug hinzufügen',
      tools,
      empty: 'Alle Werkzeuge liegen schon auf der Pinnwand.',
      more: addable().addable.filter(item => !item.kind.startsWith('package:') || item.tile || item.all)
        .map(item => ({label: choice(item).label, run: async () => { picking = false; await choice(item).run(); }})),
      onPick: async kinds => {
        try {
          const result = await addTools(project.id, kinds);
          if (result) { seen.set(project.id, result); board = result; }
        } catch (error) { actions.fail(error); void load(); }
        picking = false;
        draw();
      },
      onCancel: close,
    });
  }

  function adder() {
    const free = addable().addable;
    if (!free.length) return [];
    if (picking && toolArea) {
      const card = node('section', 'myai-board-card myai-board-picker');
      card.append(picker());
      return [card];
    }
    const add = node('button', 'myai-board-card myai-board-add');
    add.type = 'button';
    add.append(icon('plus'), node('span', '', toolArea ? 'Werkzeug hinzufügen' : 'Kachel hinzufügen'));
    if (toolArea) add.addEventListener('click', () => { picking = true; draw(); });
    else add.addEventListener('click', () => actions.menu(add, free.map(choice), 'Kachel hinzufügen'));
    return [add];
  }

  function draw() {
    if (!current() || !board) return;
    host.classList.add('myai-board');
    const shown = new Set(board.tiles.map(tile => tile.id));
    for (const id of controls.keys()) if (!shown.has(id)) controls.delete(id);
    host.replaceChildren(...visible().map(card), ...adder());
  }

  listen();
  draw();
  open.set(host, () => { if (current()) void load(); else open.delete(host); });
  void load();
  void read(`/api/projects/${encodeURIComponent(project.id)}/files`)
    .then(found => { data.files = found; }, error => { data.filesError = error.message; }).then(() => { if (!picking) draw(); });
  void read('/api/projects/overview', {method: 'POST',
    body: JSON.stringify({project_id: project.id, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || null})})
    .then(found => { data.overview = found; }, error => { data.overviewError = error.message; }).then(() => { if (!picking) draw(); });
}
