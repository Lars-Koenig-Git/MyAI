// To-do views over the existing owner-scoped task records.

import { bindMenuDismiss, dismissOrRemove, escCloses } from './escMenuStack.js?v=20261223v51';
import { emptyHtml } from './myaiEmpty.js?v=20261223v51';
import { dueText } from './myaiShortText.js?v=20261222v20';
import {
  ALL, NONE, RECENT, RECENT_DAYS, chooseProject, emptyFolderText, fileItem, loadProjects, movedText,
  projectTag, renderFolders, validFolder,
} from './myaiProjectFolders.js?v=20261223v51';

const FOLDER_KEY = 'myai-todos-folder';

const VIEWS = ['todos', 'board', 'list'];
const LANES = [
  ['todo', 'Offen'],
  ['doing', 'In Arbeit'],
  ['done', 'Erledigt'],
];

let state = {
  notes: [],
  view: 'todos',
  search: '',
  selectedId: null,
  loading: false,
  // "recent", "all", "none" or a project id; remembered per browser.
  folder: (() => { try { return localStorage.getItem(FOLDER_KEY) || ALL; } catch (_) { return ALL; } })(),
  projects: [],
};

const byId = id => document.getElementById(id);

function escapeHtml(value) {
  const node = document.createElement('div');
  node.textContent = String(value ?? '');
  return node.innerHTML;
}

function normalizedLane(note) {
  const lane = String(note?.board_status || '').toLowerCase();
  return LANES.some(([id]) => id === lane) ? lane : 'todo';
}

function isTask(note) {
  const type = String(note?.note_type || 'note').toLowerCase();
  // Older chat and mail-created tasks may have a note type and a task status.
  if (!note || type === 'document_alias') return false;
  return ['checklist', 'todo', 'goal'].includes(type) || Boolean(note.due_date)
    || Boolean(note.items?.length) || LANES.some(([id]) => id === note.board_status);
}

const dueLabel = raw => dueText(raw) || String(raw || '');
const isDay = value => /^\d{4}-\d{2}-\d{2}$/.test(value);

export function dueDateInputValue(raw) {
  if (!raw) return '';
  const value = String(raw);
  // Legacy values are naive server-local wall times. Keep their components as
  // stored; converting them through Date can normalize DST gaps or folds.
  if (!/(?:[zZ]|[+-]\d{2}:\d{2})$/.test(value)) return value.slice(0, 16);
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value.slice(0, 16);
  const two = part => String(part).padStart(2, '0');
  return `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())}T${two(date.getHours())}:${two(date.getMinutes())}`;
}

export function dueDateForSave(note, initialValue, currentValue) {
  if (note && currentValue === initialValue) return note.due_date;
  if (!currentValue || isDay(currentValue)) return currentValue;
  const time = new Date(currentValue);
  if (Number.isNaN(time.getTime()) || dueDateInputValue(time.toISOString()) !== currentValue) {
    throw new RangeError('Diese Uhrzeit gibt es an dem Tag nicht. Wähle bitte eine andere.');
  }
  return time.toISOString();
}

function compactText(note) {
  if (note.content) return String(note.content).trim();
  if (Array.isArray(note.items)) return note.items.map(item => item?.text || '').filter(Boolean).join(' · ');
  return '';
}

// O1 TO2: the same messages as everywhere else in MyAI (the toast at the top, „Rückgängig“ where it helps).
// window.uiModule is the app's ui.js (app.js), shared by all areas.
const ui = () => window.uiModule;
function notify(message, error = false) {
  if (error) ui()?.showError(message);
  else ui()?.showToast(message, 3500);
}
function showUndoToast(message, onUndo) {
  if (ui()?.showUndoToast) ui().showUndoToast(message, onUndo);
  else notify(message);
}

async function request(url, options = {}) {
  const response = await fetch(url, {
    credentials: 'same-origin',
    ...options,
    headers: options.body ? { 'Content-Type': 'application/json', ...(options.headers || {}) } : options.headers,
  });
  let body = null;
  try { body = await response.json(); } catch (_) {}
  if (!response.ok) throw new Error(body?.detail || `Das hat nicht geklappt (Fehler ${response.status}).`);
  return body;
}

async function refreshProjects() {
  try {
    state.projects = await loadProjects();
  } catch (_) {
    state.projects = [];
  }
  state.folder = validFolder(state.folder, state.projects);
}

async function loadData() {
  state.loading = true;
  renderBody();
  try {
    const [result] = await Promise.all([request('/api/notes'), refreshProjects()]);
    state.notes = result?.notes || [];
    state.loading = false;
    render();
  } catch (error) {
    state.notes = [];
    state.loading = false;
    render();
    notify(error.message || 'To-dos konnten nicht geladen werden.', true);
  }
  return state.notes;
}

function ensureModal() {
  let modal = byId('myai-organizer-modal');
  if (modal) return modal;
  modal = document.createElement('div');
  modal.id = 'myai-organizer-modal';
  modal.className = 'modal hidden myai-organizer-modal';
  modal.setAttribute('aria-hidden', 'true');
  modal.innerHTML = `
    <div class="modal-content myai-organizer-content" role="dialog" aria-modal="true" aria-labelledby="myai-organizer-title">
      <div class="modal-header myai-organizer-header">
        <div class="myai-organizer-heading">
          <h4 id="myai-organizer-title">To-dos</h4>
        </div>
        <label class="myai-organizer-search"><span aria-hidden="true">⌕</span><input type="search" placeholder="Alle To-dos durchsuchen" aria-label="Alle To-dos durchsuchen"></label>
        <button type="button" class="myai-organizer-add">+ Neues To-do</button>
        <button type="button" class="close-btn" id="myai-organizer-close" aria-label="To-dos schließen">✖</button>
      </div>
      <div class="myai-organizer-tabs" role="tablist" aria-label="Ansicht">
        <button type="button" role="tab" data-organizer-view="todos">Karten</button>
        <button type="button" role="tab" data-organizer-view="board">Spalten</button>
        <button type="button" role="tab" data-organizer-view="list">Liste</button>
      </div>
      <div class="myai-organizer-layout">
        <div class="myai-folders-host" id="myai-organizer-folders"></div>
        <main class="myai-organizer-body"></main>
      </div>
      <button type="button" class="myai-fab" aria-label="Neues To-do" title="Neues To-do">+</button>
      <div class="myai-organizer-editor-layer hidden" aria-hidden="true"></div>
    </div>`;
  document.body.appendChild(modal);

  byId('myai-organizer-close')?.addEventListener('click', close);
  modal.querySelectorAll('.myai-organizer-add, .myai-fab').forEach(button => button.addEventListener('click', () => openEditor()));
  modal.querySelector('.myai-organizer-search input')?.addEventListener('input', event => {
    state.search = event.target.value || '';
    renderFolderList();
    renderBody();
  });
  modal.querySelector('.myai-organizer-tabs')?.addEventListener('click', event => {
    const button = event.target.closest('[data-organizer-view]');
    if (!button) return;
    setView(button.dataset.organizerView);
  });
  modal.querySelector('.myai-organizer-body')?.addEventListener('click', handleBodyClick);
  modal.querySelector('.myai-organizer-body')?.addEventListener('change', handleBodyChange);
  modal.querySelector('.myai-organizer-body')?.addEventListener('keydown', event => {
    if (event.key !== 'Enter' || event.target.closest('button, select, input, textarea')) return;
    const id = event.target.closest('[data-note-id]')?.dataset.noteId;
    const note = state.notes.find(item => item.id === id);
    if (note) {
      event.preventDefault();
      selectItem(id);
      openEditor(note);
    }
  });
  modal.querySelector('.myai-organizer-body')?.addEventListener('dragstart', event => {
    const card = event.target.closest('[data-note-id]');
    if (card) event.dataTransfer?.setData('text/plain', card.dataset.noteId);
  });
  modal.querySelector('.myai-organizer-body')?.addEventListener('dragover', event => {
    if (event.target.closest('[data-board-lane]')) event.preventDefault();
  });
  modal.querySelector('.myai-organizer-body')?.addEventListener('drop', async event => {
    const lane = event.target.closest('[data-board-lane]')?.dataset.boardLane;
    const id = event.dataTransfer?.getData('text/plain');
    if (!lane || !id) return;
    event.preventDefault();
    await moveItem(id, lane);
  });
  modal.addEventListener('click', event => {
    if (event.target === modal) close();
  });
  return modal;
}

function setView(view) {
  state.view = VIEWS.includes(view) ? view : 'todos';
  render();
}

function projectOf(note) {
  // A project that is unknown here (deleted, or not yet synced) means "Ohne Projekt".
  return state.projects.some(project => project.id === note.project_id) ? note.project_id : null;
}

function isRecent(note) {
  const value = String(note.updated_at || note.created_at || '');
  const changed = Date.parse(/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`);
  return Number.isFinite(changed) && Date.now() - changed < RECENT_DAYS * 86400000;
}

function shownFolder() {
  return state.search.trim() ? ALL : state.folder;
}

function inFolder(note, folder) {
  if (folder === ALL) return true;
  if (folder === RECENT) return isRecent(note);
  return projectOf(note) === (folder === NONE ? null : folder);
}

function folderCounts() {
  const items = state.notes.filter(isTask);
  const projects = {};
  for (const note of items) {
    const project = projectOf(note);
    if (project) projects[project] = (projects[project] || 0) + 1;
  }
  return {
    all: items.length,
    recent: items.filter(isRecent).length,
    none: items.filter(note => !projectOf(note)).length,
    projects,
  };
}

function renderFolderList() {
  renderFolders(byId('myai-organizer-folders'), {
    selected: shownFolder(),
    counts: folderCounts(),
    projects: state.projects,
    kind: 'To-dos',
    onSelect: selectFolder,
  });
}

function selectFolder(key) {
  state.folder = validFolder(key, state.projects);
  try { localStorage.setItem(FOLDER_KEY, state.folder); } catch (_) {}
  const search = byId('myai-organizer-modal')?.querySelector('.myai-organizer-search input');
  if (search && state.search) {
    search.value = '';
    state.search = '';
  }
  render();
}

// Erledigte ans Ende, sonst bleibt die Reihenfolge.
export function doneLast(notes) {
  const done = note => normalizedLane(note) === 'done';
  return [...notes.filter(note => !done(note)), ...notes.filter(done)];
}

// A search always looks through every to-do ("Alle").
function visibleNotes() {
  const query = state.search.trim().toLowerCase();
  const items = state.notes.filter(isTask).filter(note => query || inFolder(note, state.folder));
  const found = query ? items.filter(note => [note.title, note.content, note.label, compactText(note)]
    .some(value => String(value || '').toLowerCase().includes(query))) : items;
  return doneLast(found);
}

function noteMeta(note, includeLane = true) {
  // The tick box shows open or done; the kind stands once, at the top of the card.
  const bits = [];
  if (includeLane && isTask(note) && normalizedLane(note) === 'doing') bits.push(`<span>${escapeHtml(LANES.find(([id]) => id === normalizedLane(note))[1])}</span>`);
  const tag = projectTag(projectOf(note), state.projects, shownFolder());
  if (tag) bits.unshift(tag);
  if (note.label) bits.push(`<span>${escapeHtml(note.label)}</span>`);
  // A repeating to-do shows its next date (next_due), not the first one long past.
  if (note.due_date) bits.push(`<span class="due">Fällig ${escapeHtml(dueLabel(note.next_due || note.due_date))}</span>`);
  return bits.join('');
}

// From the sixth step on, a long list shows five steps and one line to show all; the choice stays while ticking.
const STEPS_SHOWN = 5;
const allStepsOpen = new Set();

function checklistHtml(note) {
  if (!Array.isArray(note.items) || !note.items.length) return '';
  const total = note.items.length;
  const long = total > STEPS_SHOWN;
  const open = allStepsOpen.has(note.id);
  const rows = note.items.map((item, index) => ({ item, index })).slice(0, long && !open ? STEPS_SHOWN : total);
  const toggle = long
    ? `<button type="button" class="myai-organizer-steps-toggle" data-steps-toggle aria-expanded="${open}">${open ? 'Weniger zeigen' : `Alle ${total} Schritte zeigen`}</button>`
    : '';
  return `<ul class="myai-organizer-checklist">${rows.map(({ item, index }) => {
    const done = Boolean(item?.done || item?.checked);
    return `
    <li class="${done ? 'done' : ''}">
      <button type="button" data-check-index="${index}" aria-label="${done ? 'Wieder öffnen' : 'Abhaken'}: ${escapeHtml(item?.text || 'Schritt')}"><i aria-hidden="true">${done ? '✓' : ''}</i></button>
      <span>${escapeHtml(item?.text || '')}</span>
    </li>`;
  }).join('')}</ul>${toggle}`;
}

// O1 TO1: every card has its tick box, as in the list.
function doneBox(note) {
  // The label around the box is the tap area.
  return `<label class="myai-organizer-done"><input type="checkbox" data-done-toggle aria-label="Erledigt: ${escapeHtml(note.title || 'Ohne Titel')}"${normalizedLane(note) === 'done' ? ' checked' : ''}></label>`;
}

function itemCard(note, { board = false } = {}) {
  const preview = compactText(note);
  const done = normalizedLane(note) === 'done';
  return `<article class="myai-organizer-card${state.selectedId === note.id ? ' selected' : ''}${done ? ' done' : ''}" data-note-id="${escapeHtml(note.id)}" ${board ? 'draggable="true"' : ''} tabindex="0">
    <div class="myai-organizer-card-top">${doneBox(note)}${note.pinned ? '<span title="Angeheftet">●</span>' : ''}</div>
    <h3>${escapeHtml(note.title || 'Ohne Titel')}</h3>
    ${preview && !(Array.isArray(note.items) && note.items.length) ? `<p>${escapeHtml(preview)}</p>` : ''}
    ${checklistHtml(note)}
    <div class="myai-organizer-meta">${noteMeta(note, !board)}</div>
    <div class="myai-organizer-card-actions"><button type="button" data-card-action="ask">MyAI fragen</button><button type="button" data-card-action="archive">Archivieren</button><button type="button" class="myai-organizer-more" data-card-action="more" aria-label="Weitere Aktionen" title="Weitere Aktionen">···</button></div>
  </article>`;
}

function emptyText() {
  if (state.search.trim()) return 'Nichts gefunden';
  if (!state.notes.some(isTask)) return 'Noch keine To-dos';
  return emptyFolderText(state.folder, state.projects, 'To-dos') || 'Noch keine To-dos';
}

function notesView(notes) {
  if (!notes.length) return emptyState(emptyText());
  return `<div class="myai-organizer-grid">${notes.map(note => itemCard(note)).join('')}</div>`;
}

function boardView(notes) {
  return `<div class="myai-organizer-board">${LANES.map(([lane, label]) => {
    const items = notes.filter(note => normalizedLane(note) === lane);
    return `<section class="myai-organizer-lane" data-board-lane="${lane}">
      <header><strong>${label}</strong><span>${items.length}</span></header>
      <div class="myai-organizer-lane-items">${items.map(note => itemCard(note, { board: true })).join('') || '<p class="myai-organizer-drop-hint">Hierher ziehen</p>'}</div>
    </section>`;
  }).join('')}</div>`;
}

function listView(notes) {
  if (!notes.length) return notesView(notes);
  return `<div class="myai-organizer-list" role="list">${notes.map(note => `
    <article role="listitem" data-note-id="${escapeHtml(note.id)}" class="${state.selectedId === note.id ? 'selected' : ''}" tabindex="0">
      <span>${doneBox(note)}</span>
      <div><strong>${escapeHtml(note.title || 'Ohne Titel')}</strong>${projectTag(projectOf(note), state.projects, shownFolder())}<small>${escapeHtml(compactText(note).slice(0, 140))}</small></div>
      <span>${note.due_date ? escapeHtml(dueLabel(note.next_due || note.due_date)) : 'Ohne Fälligkeit'}</span>
      <select data-lane-select aria-label="Status von ${escapeHtml(note.title || 'Ohne Titel')}">${LANES.map(([lane, label]) => `<option value="${lane}"${normalizedLane(note) === lane ? ' selected' : ''}>${label}</option>`).join('')}</select>
      <span class="myai-organizer-row-actions"><button type="button" data-card-action="ask">MyAI fragen</button><button type="button" class="myai-organizer-more" data-card-action="more" aria-label="Weitere Aktionen" title="Weitere Aktionen">···</button></span>
    </article>`).join('')}</div>`;
}

function emptyState(title) {
  // Only the very first time there is something to start: a search or an empty folder just says so.
  const first = title === 'Noch keine To-dos';
  return `<div class="myai-organizer-empty">${emptyHtml({ icon: '✓', title,
    text: first ? 'Schreib auf, was du nicht vergessen willst.' : '',
    action: first ? 'Neues To-do' : '', attrs: 'data-empty-new' })}</div>`;
}

function renderBody() {
  const body = ensureModal().querySelector('.myai-organizer-body');
  if (!body) return;
  if (state.loading) {
    body.innerHTML = '<div class="myai-organizer-loading" role="status"><span></span><p>Wird geladen …</p></div>';
    return;
  }
  const notes = visibleNotes();
  if (state.view === 'board') body.innerHTML = boardView(notes);
  else if (state.view === 'list') body.innerHTML = listView(notes);
  else body.innerHTML = notesView(notes);
}

function render() {
  const modal = ensureModal();
  renderFolderList();
  modal.querySelectorAll('[data-organizer-view]').forEach(button => {
    const active = button.dataset.organizerView === state.view;
    button.classList.toggle('active', active);
    button.setAttribute('aria-selected', active ? 'true' : 'false');
  });
  renderBody();
}

function selectItem(id) {
  state.selectedId = id || null;
  try { window.dispatchEvent(new CustomEvent('myai:organizer-selection', { detail: { id } })); } catch (_) {}
}

async function handleBodyClick(event) {
  if (event.target.closest('[data-empty-new]')) { openEditor(); return; }
  const card = event.target.closest('[data-note-id]');
  if (!card) return;
  const id = card.dataset.noteId;
  const note = state.notes.find(item => item.id === id);
  if (!note) return;
  // The list tick box is handled on change, like the chat task card.
  if (event.target.closest('.myai-organizer-done')) return;
  if (event.target.closest('[data-steps-toggle]')) {
    event.stopPropagation();
    if (!allStepsOpen.delete(id)) allStepsOpen.add(id);
    renderBody();
    return;
  }
  const check = event.target.closest('[data-check-index]');
  if (check) {
    event.stopPropagation();
    try {
      const result = await request(`/api/notes/${encodeURIComponent(id)}/items/${check.dataset.checkIndex}/toggle`, { method: 'POST' });
      note.items = result.items || note.items;
      selectItem(id);
      renderBody();
    } catch (error) { notify(error.message, true); }
    return;
  }
  const actionButton = event.target.closest('[data-card-action]');
  const action = actionButton?.dataset.cardAction;
  selectItem(id);
  if (action === 'more') {
    event.stopPropagation();
    openMoreMenu(actionButton, note);
    return;
  }
  if (action === 'ask') {
    renderBody();
    window.__myaiOpenWorkspaceAssistant?.('tasks');
    return;
  }
  if (action === 'archive') {
    try {
      await request(`/api/notes/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify({ archived: true }) });
      state.notes = state.notes.filter(item => item.id !== id);
      renderBody();
      showUndoToast(`„${note.title || 'Ohne Titel'}“ archiviert`, async () => {
        try {
          await request(`/api/notes/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify({ archived: false }) });
          if (!state.notes.some(item => item.id === id)) state.notes.unshift(note);
          render();
          notify(`„${note.title || 'Ohne Titel'}“ ist wieder da.`);
        } catch (error) { notify(error.message, true); }
      });
    } catch (error) { notify(error.message, true); }
    return;
  }
  openEditor(note);
}

async function handleBodyChange(event) {
  const done = event.target.closest('[data-done-toggle]');
  if (done) {
    const id = done.closest('[data-note-id]')?.dataset.noteId;
    if (id) await moveItem(id, done.checked ? 'done' : 'todo');
    return;
  }
  const select = event.target.closest('[data-lane-select]');
  if (!select) return;
  const id = select.closest('[data-note-id]')?.dataset.noteId;
  if (id) await moveItem(id, select.value);
}

function closeMoreMenu() {
  dismissOrRemove(document.querySelector('.myai-organizer-menu'));
}

function openMoreMenu(anchor, note) {
  closeMoreMenu();
  const menu = document.createElement('div');
  menu.className = 'myai-organizer-menu';
  menu.setAttribute('role', 'menu');
  menu.innerHTML = '<button type="button" role="menuitem" data-menu="project">In Projekt verschieben</button>';
  menu.addEventListener('click', event => {
    event.stopPropagation();
    if (event.target.closest('[data-menu="project"]')) {
      closeMoreMenu();
      void moveToProject(note);
    }
  });
  document.body.appendChild(menu);
  const rect = anchor.getBoundingClientRect();
  const width = menu.offsetWidth;
  menu.style.left = `${Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8))}px`;
  menu.style.top = `${Math.min(rect.bottom + 4, window.innerHeight - menu.offsetHeight - 8)}px`;
  menu.querySelector('button')?.focus();
  bindMenuDismiss(menu, () => {
    // Escape leaves the focus in the menu: give it back to the button that opened it.
    const inside = menu.contains(document.activeElement);
    menu.remove();
    if (inside) anchor.focus();
  });
}

async function moveToProject(note) {
  const chosen = await chooseProject({ current: projectOf(note), projects: state.projects, itemName: note.title || 'Ohne Titel' });
  if (chosen === undefined) return;
  try {
    await fileItem('task', note.id, chosen);
    note.project_id = chosen;
    await refreshProjects();
    render();
    notify(movedText(chosen, state.projects));
  } catch (error) {
    notify(error.message || 'Verschieben hat nicht geklappt.', true);
  }
}

async function moveItem(id, lane, { undo = true } = {}) {
  const note = state.notes.find(item => item.id === id);
  if (!note || !LANES.some(([value]) => value === lane)) return;
  const previous = note.board_status;
  const before = normalizedLane(note);
  note.board_status = lane;
  selectItem(id);
  renderBody();
  try {
    await request(`/api/notes/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify({ board_status: lane }) });
    const title = `„${note.title || 'Ohne Titel'}“`;
    const message = lane === 'done' ? `${title} ist erledigt.` : before === 'done' && lane === 'todo' ? `${title} ist wieder offen.`
      : `${title}: ${LANES.find(([value]) => value === lane)?.[1]}.`;
    if (undo && before !== lane) showUndoToast(message, () => moveItem(id, before, { undo: false }));
    else notify(message);
  } catch (error) {
    note.board_status = previous;
    renderBody();
    notify(error.message, true);
  }
}

// The steps field of a to-do: lines in, items out. A step that is still there keeps its tick and any other
// stored fields; the same text twice is told apart by order (the n-th line with a text takes its n-th old step).
export function stepsForSave(oldItems, lines) {
  const queues = new Map();
  for (const item of Array.isArray(oldItems) ? oldItems : []) {
    if (!item || typeof item !== 'object') continue;
    const text = String(item.text || '');
    if (!queues.has(text)) queues.set(text, []);
    queues.get(text).push(item);
  }
  return lines.map(line => {
    const item = queues.get(line)?.shift();
    return item ? { ...item, text: line, done: Boolean(item.done || item.checked) } : { text: line, done: false };
  });
}

function openEditor(note = null) {
  const modal = ensureModal();
  const layer = modal.querySelector('.myai-organizer-editor-layer');
  const items = Array.isArray(note?.items) ? note.items.map(item => item?.text || '').join('\n') : '';
  const due = dueDateInputValue(note?.due_date);
  const lane = normalizedLane(note);
  // A new to-do takes the open project folder.
  const project = note ? projectOf(note) || '' : (state.projects.some(item => item.id === state.folder) ? state.folder : '');
  layer.innerHTML = `<form class="myai-organizer-editor" data-note-id="${escapeHtml(note?.id || '')}">
    <header><h3>${note ? escapeHtml(note.title || 'Ohne Titel') : 'Neues To-do'}</h3><button type="button" data-editor-close aria-label="Schließen">×</button></header>
    <label><span>Titel</span><input name="title" value="${escapeHtml(note?.title || '')}" placeholder="z. B. Wochenende planen" autofocus></label>
    <label><span>Details</span><textarea name="content" rows="4" placeholder="Notizen, Links oder Gedanken …">${escapeHtml(note?.content || '')}</textarea></label>
    <label><span>Projekt</span><select name="project_id"><option value="">Ohne Projekt</option>${state.projects.map(item => `<option value="${escapeHtml(item.id)}"${item.id === project ? ' selected' : ''}>${escapeHtml(item.name)}</option>`).join('')}</select></label>
    <label class="myai-organizer-steps"><span>Schritte <small>freiwillig</small></span><textarea name="items" rows="3" placeholder="Ein Schritt pro Zeile">${escapeHtml(items)}</textarea></label>
    <div class="myai-organizer-editor-row">
      <label><span>Status</span><select name="board_status">${LANES.map(([id, label]) => `<option value="${id}"${lane === id ? ' selected' : ''}>${label}</option>`).join('')}</select></label>
      <label><span>Fällig am <small>freiwillig</small></span><input type="${isDay(due) ? 'date' : 'datetime-local'}" name="due_date" value="${escapeHtml(due)}"></label>
      <label><span>Stichwort <small>freiwillig</small></span><input name="label" value="${escapeHtml(note?.label || '')}" placeholder="z. B. Privat"></label>
    </div>
    <footer><button type="button" data-editor-close>Abbrechen</button><button type="submit" class="primary">Speichern</button></footer>
  </form>`;
  layer.classList.remove('hidden');
  layer.setAttribute('aria-hidden', 'false');
  const form = layer.querySelector('form');
  form.dataset.initialDueDate = due;
  form.dataset.initialProject = project;
  // Abbrechen and Escape close the dialog; what was typed or chosen can be brought back.
  const entered = () => JSON.stringify([...new FormData(form)]);
  const untouched = entered();
  const leave = () => {
    const changed = entered() !== untouched;
    closeEditor();
    if (changed) showUndoToast('Entwurf verworfen', () => {
      layer.replaceChildren(form);
      layer.classList.remove('hidden');
      layer.setAttribute('aria-hidden', 'false');
      escCloses(form, leave);
      form.elements.title.focus();
    });
  };
  escCloses(form, leave);
  form.querySelectorAll('[data-editor-close]').forEach(button => button.addEventListener('click', leave));
  form.addEventListener('submit', saveEditor);
  window.setTimeout(() => form.elements.title?.focus(), 0);
}

function closeEditor() {
  const layer = ensureModal().querySelector('.myai-organizer-editor-layer');
  layer.classList.add('hidden');
  layer.setAttribute('aria-hidden', 'true');
  layer.innerHTML = '';
}

async function saveEditor(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const id = form.dataset.noteId;
  const title = form.elements.title.value.trim();
  const content = form.elements.content.value.trim();
  const lines = form.elements.items.value.split('\n').map(line => line.trim()).filter(Boolean);
  if (!title && !content && !lines.length) {
    form.elements.title.focus();
    notify('Gib einen Titel, Details oder einen Schritt ein.', true);
    return;
  }
  const old = id ? state.notes.find(item => item.id === id) : null;
  let dueDate;
  try {
    dueDate = dueDateForSave(old, form.dataset.initialDueDate, form.elements.due_date.value);
  } catch (error) {
    form.elements.due_date.focus();
    notify(error.message, true);
    return;
  }
  const payload = {
    title,
    content,
    // Steps decide the stored kind: with steps a checklist, without a plain to-do.
    note_type: lines.length ? 'checklist' : 'todo',
    items: stepsForSave(old?.items, lines),
    board_status: form.elements.board_status.value,
    due_date: dueDate,
    label: form.elements.label.value.trim(),
  };
  const project = form.elements.project_id.value || null;
  if (!id) payload.project_id = project;
  const submit = form.querySelector('[type="submit"]');
  submit.disabled = true;
  submit.textContent = 'Wird gespeichert …';
  try {
    const saved = await request(id ? `/api/notes/${encodeURIComponent(id)}` : '/api/notes', {
      method: id ? 'PUT' : 'POST',
      body: JSON.stringify(payload),
    });
    if (id && (project || '') !== form.dataset.initialProject) {
      await fileItem('task', id, project);
      saved.project_id = project;
    }
    const index = state.notes.findIndex(item => item.id === saved.id);
    if (index >= 0) state.notes[index] = saved;
    else state.notes.unshift(saved);
    selectItem(saved.id);
    closeEditor();
    render();
    notify('Gespeichert.');
  } catch (error) {
    submit.disabled = false;
    submit.textContent = 'Speichern';
    notify(error.message, true);
  }
}

function reveal(view) {
  const modal = ensureModal();
  if (VIEWS.includes(view)) state.view = view;
  modal.classList.remove('hidden');
  modal.style.removeProperty('display');
  modal.setAttribute('aria-hidden', 'false');
  render();
  try { window.dispatchEvent(new CustomEvent('odysseus:modal-opened', { detail: { id: 'myai-organizer-modal' } })); } catch (_) {}
}

async function open({view} = {}) {
  reveal(view);
  await loadData();
}

function close() {
  const modal = byId('myai-organizer-modal');
  if (!modal) return;
  closeEditor();
  closeMoreMenu();
  modal.classList.add('hidden');
  modal.style.display = 'none';
  modal.setAttribute('aria-hidden', 'true');
}

function activeContext() {
  const note = state.notes.find(item => item.id === state.selectedId);
  if (!note) return null;
  return { kind: 'task', id: String(note.id), label: `To-do: ${note.title || 'Ohne Titel'}` };
}

async function openItem(id) {
  if (!id) return false;
  const result = await request('/api/notes');
  const items = (result.notes || []).filter(isTask);
  const exact = items.find(note => note.id === id);
  const matches = exact ? [exact] : items.filter(note => note.id.startsWith(id));
  if (matches.length !== 1) return false;
  const item = matches[0];
  state.notes = items;
  state.search = '';
  reveal('todos');
  byId('myai-organizer-modal').querySelector('.myai-organizer-search input').value = '';
  selectItem(item.id);
  openEditor(item);
  return true;
}

// Reiter in einem Chat: Ansicht (Liste, Tafel …), Suche und Ordner lassen sich lesen und wieder einsetzen.
function getView() {
  return { view: state.view, search: state.search, folder: state.folder };
}

function applyView(view = {}) {
  const modal = byId('myai-organizer-modal');
  if (!modal || modal.classList.contains('hidden')) return;
  if (VIEWS.includes(view.view)) state.view = view.view;
  state.search = typeof view.search === 'string' ? view.search.slice(0, 300) : '';
  if (typeof view.folder === 'string' && view.folder) state.folder = state.projects.length ? validFolder(view.folder, state.projects) : view.folder;
  const search = modal.querySelector('.myai-organizer-search input');
  if (search) search.value = state.search;
  render();
}

const organizer = { open, close, openItem, setView, activeContext, refresh: loadData, getView, applyView };
window.myaiOrganizer = organizer;

export { open, close, setView, activeContext, isTask };
export default organizer;
