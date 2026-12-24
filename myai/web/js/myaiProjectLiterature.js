// Reiter „Projekt“, Abschnitt „Literatur“ (Literatur 3): the literature collection of the project.
// Each work with its warning signs (zurückgezogen, Preprint), how often it is cited, the free version,
// what MyAI said about it (marked as MyAI's estimate), the person's own thumb and note, and „Entfernen“.
// From six works on: a search field and a sort order. „Exportieren“ gives the list as a file.
// Titles, names, journals and abstracts are other people's text: only ever set as text; links only as https.

export const LITERATURE_CHANGED = 'myai:literature-changed';
export const TOOLS_FROM = 6;
const COUNT = new Intl.NumberFormat('de-DE');
const SORTS = [['new', 'Neueste zuerst'], ['year', 'Nach Jahr'], ['cited', 'Meist zitiert']];
const EXPORTS = [
  ['ris', 'Für Zotero, Citavi oder EndNote'],
  ['bibtex', 'Für LaTeX (BibTeX)'],
  ['csv', 'Als Tabelle (CSV)'],
];

const text = value => (typeof value === 'string' ? value : '');

/** „Beispiel, Probe u. a.“ */
export function authorsText(work) {
  const names = (Array.isArray(work?.authors) ? work.authors : []).map(text).filter(Boolean);
  const shown = names.slice(0, 3).join(', ');
  return shown && (names.length > 3 || work.more_authors) ? `${shown} u. a.` : shown;
}

export function citedText(count) {
  const cited = Number.isInteger(count) && count >= 0 ? count : 0;
  return cited === 1 ? '1-mal zitiert' : `${COUNT.format(cited)}-mal zitiert`;
}

/** The works in the chosen order; the list from the server is newest first. */
export function sortWorks(works, sort) {
  const rows = [...works];
  if (sort === 'year') rows.sort((a, b) => (b.year || 0) - (a.year || 0));
  else if (sort === 'cited') rows.sort((a, b) => (b.cited_by || 0) - (a.cited_by || 0));
  return rows;
}

/** The works that have every word of the search in title, authors, journal, year or the own note. */
export function filterWorks(works, query) {
  const words = text(query).toLocaleLowerCase('de-DE').split(/\s+/u).filter(Boolean);
  if (!words.length) return works;
  return works.filter(work => {
    const hay = [work.title, ...(Array.isArray(work.authors) ? work.authors : []), work.journal, work.year, work.note]
      .map(part => String(part ?? '')).join(' ').toLocaleLowerCase('de-DE');
    return words.every(word => hay.includes(word));
  });
}

/** „Passt zu deiner Frage?“: the own thumb first, MyAI's estimate beside it; '' when there is neither. */
export function fitText(work) {
  const own = work?.thumb === 1 ? 'du hast „Passt“ gewählt' : work?.thumb === -1 ? 'du hast „Passt nicht“ gewählt' : '';
  const estimate = text(work?.fit);
  if (own) return `Passt zu deiner Frage: ${own}${estimate ? ` · MyAI schätzt: ${estimate}` : ''}`;
  return estimate ? `Passt zu deiner Frage: ${estimate} (MyAI schätzt)` : '';
}

function safeLink(value) {
  if (typeof value !== 'string' || value.length > 2048) return '';
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : '';
  } catch (_) {
    return '';
  }
}

function el(tag, className = '', content = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content) node.textContent = content;
  return node;
}

// Text that is not MyAI's own wording (a title, a name, an abstract, a note): the check for German leaves it alone.
function foreign(node) {
  node.dataset.myaiUserContent = '';
  return node;
}

function button(label, className, run) {
  const node = el('button', className, label);
  node.type = 'button';
  node.addEventListener('click', () => run(node));
  return node;
}

function link(label, href, className = '') {
  const node = el('a', className, label);
  node.setAttribute('href', href);
  node.setAttribute('target', '_blank');
  node.setAttribute('rel', 'noopener noreferrer');
  return node;
}

async function call(url, {method = 'GET', body = null} = {}) {
  const response = await fetch(url, {
    method, cache: 'no-store', credentials: 'same-origin',
    ...(body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {}),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(typeof data.detail === 'string' ? data.detail : 'Das hat gerade nicht geklappt. Bitte noch einmal versuchen.');
  }
  return data;
}

// What the section shows, kept while the tab is drawn anew: one project at a time.
const state = {project: '', source: null, count: 0, works: null, limit: 1000, failed: '', query: '', sort: 'new', exporting: false,
  abstracts: new Map(), noteFor: '', turn: 0};
let box = null;
let hooks = null;

function announce() {
  try { window.dispatchEvent(new CustomEvent(LITERATURE_CHANGED, {detail: {project: state.project, source: 'project'}})); } catch (_) {}
}

async function load() {
  const project = state.project;
  const turn = ++state.turn;
  try {
    const data = await call(`/api/projects/${encodeURIComponent(project)}/literature`);
    if (turn !== state.turn || project !== state.project) return;
    state.works = Array.isArray(data.works) ? data.works : [];
    if (Number.isInteger(data.limit)) state.limit = data.limit;
    state.failed = '';
  } catch (error) {
    if (turn !== state.turn || project !== state.project) return;
    state.failed = error.message;
  }
  // A note being written is not drawn over; the list comes when the form closes.
  if (!state.noteFor) draw();
}

function exportMenu(project) {
  const menu = el('div', 'myai-project-export');
  menu.dataset.projectExport = '';
  menu.append(el('p', 'myai-project-sub', 'Die Liste als Datei, zum Beispiel für dein Literaturprogramm:'));
  for (const [format, label] of EXPORTS) {
    const item = el('a', 'myai-project-btn', label);
    item.setAttribute('href', `/api/projects/${encodeURIComponent(project)}/literature/export?format=${format}`);
    item.setAttribute('download', '');
    item.dataset.projectExportFormat = format;
    // The common download way (also in the Android app); it says where the file went.
    item.addEventListener('click', event => {
      event.preventDefault();
      import('./myaiDownload.js?v=20261223v51').then(files => files.saveUrl(item.href)).catch(() => {});
    });
    menu.append(item);
  }
  return menu;
}

function noteForm(work) {
  const form = el('form', 'myai-project-form');
  form.dataset.projectForm = 'literature-note';
  const input = el('textarea');
  input.rows = 3;
  input.maxLength = 2000;
  input.value = text(work.note);
  input.placeholder = 'Was willst du dir zu dieser Arbeit merken?';
  input.setAttribute('aria-label', 'Meine Notiz zu dieser Arbeit');
  const actions = el('div', 'myai-project-form-actions');
  const submit = el('button', 'myai-project-btn is-primary', 'Speichern');
  submit.type = 'submit';
  const close = () => {
    state.noteFor = '';
    hooks.unlock();
    focusIn(work, '[data-project-note]');
  };
  actions.append(submit, button('Abbrechen', 'myai-project-btn', close));
  form.append(input, actions);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    submit.disabled = true;
    try {
      const changed = await call(`/api/projects/${encodeURIComponent(state.project)}/literature/${encodeURIComponent(work.id)}`,
        {method: 'PATCH', body: {note: input.value}});
      replace(changed);
      hooks.note(changed.note ? 'Die Notiz ist gespeichert.' : 'Die Notiz ist gelöscht.');
      close();
    } catch (error) {
      submit.disabled = false;
      hooks.note(error.message, true);
    }
  });
  window.setTimeout(() => input.focus(), 0);
  return form;
}

// After the list was drawn anew: the focus goes back to the control that was used.
function focusIn(work, selector) {
  const row = [...(box?.querySelectorAll('[data-project-work]') || [])].find(node => node.dataset.projectWork === work.openalex_id);
  row?.querySelector(selector)?.focus();
}

function replace(changed) {
  if (!changed || typeof changed.id !== 'string' || !state.works) return;
  state.works = state.works.map(work => (work.id === changed.id ? changed : work));
}

async function setThumb(work, value, node) {
  node.disabled = true;
  try {
    const wanted = work.thumb === value ? 0 : value;
    replace(await call(`/api/projects/${encodeURIComponent(state.project)}/literature/${encodeURIComponent(work.id)}`,
      {method: 'PATCH', body: {thumb: wanted}}));
    hooks.note(wanted === 1 ? 'Als passend markiert.' : wanted === -1 ? 'Als unpassend markiert.' : 'Die Markierung ist weg.');
  } catch (error) {
    hooks.note(error.message, true);
  }
  draw();
  focusIn(work, `[data-project-thumb="${value}"]`);
}

async function toggleAbstract(work, node) {
  if (state.abstracts.has(work.id)) state.abstracts.delete(work.id);
  else {
    node.disabled = true;
    try {
      const data = await call(`/api/projects/${encodeURIComponent(state.project)}/literature/${encodeURIComponent(work.id)}`);
      state.abstracts.set(work.id, text(data.abstract));
    } catch (error) {
      hooks.note(error.message, true);
    }
  }
  draw();
  focusIn(work, '[data-project-summary]');
}

async function remove(work, node) {
  // „Rückgängig statt Rückfrage“: removed at once, the message below brings it back.
  node.disabled = true;
  const project = state.project;
  try {
    const removed = await call(`/api/projects/${encodeURIComponent(project)}/literature/${encodeURIComponent(work.id)}`, {method: 'DELETE'});
    state.works = (state.works || []).filter(item => item.id !== work.id);
    state.abstracts.delete(work.id);
    // „Rückgängig“ as everywhere in MyAI: the work comes back with thumb and note, also on the other devices.
    hooks.undo('Die Arbeit ist nicht mehr in der Sammlung.', () => void restore(project, removed.undo));
    announce();
    hooks.changed();
  } catch (error) {
    hooks.note(error.message, true);
  }
  draw();
}

async function restore(project, key) {
  try {
    await call(`/api/projects/${encodeURIComponent(project)}/literature/restore`, {method: 'POST', body: {undo: key}});
    hooks.note('Die Arbeit ist wieder in der Sammlung.');
    if (state.project === project) await load();
    announce();
    hooks.changed();
  } catch (error) {
    hooks.note(error.message, true);
  }
}

// „Wie belastbar?“: the level, then its reasons as a list; the server works them out from the stored work.
export function reliabilityNode(reliability) {
  const box = el('div', 'myai-project-work-reliable');
  const level = text(reliability?.level);
  box.dataset.projectReliable = level;
  box.append(el('p', 'myai-project-work-model', `Wie belastbar: ${level}`));
  const reasons = (Array.isArray(reliability?.reasons) ? reliability.reasons : []).map(text).filter(Boolean);
  if (reasons.length) {
    const list = el('ul', 'myai-project-work-reasons');
    for (const reason of reasons) list.append(el('li', '', reason));
    box.append(list);
  }
  return box;
}

function workRow(work) {
  const row = el('article', 'myai-project-work' + (work.retracted ? ' is-retracted' : ''));
  row.dataset.projectWork = text(work.openalex_id);
  const title = text(work.title) || 'Ohne Titel';
  const target = safeLink(work.doi) || safeLink(work.free_url);
  row.append(foreign(target ? link(title, target, 'myai-project-work-title') : el('strong', 'myai-project-work-title', title)));
  const year = Number.isInteger(work.year) ? String(work.year) : '';
  row.append(foreign(el('p', 'myai-project-work-meta', [authorsText(work), year, text(work.journal)].filter(Boolean).join(' · '))));
  if (work.retracted) {
    row.append(el('p', 'myai-project-work-warn is-retracted',
      '⚠ Zurückgezogen: Diese Arbeit wurde zurückgenommen. Ihre Ergebnisse gelten nicht mehr als verlässlich.'));
  }
  if (work.preprint) row.append(el('p', 'myai-project-work-warn', '⚠ Preprint, nicht begutachtet'));
  const facts = el('p', 'myai-project-work-facts');
  facts.append(el('span', '', citedText(work.cited_by)));
  const free = safeLink(work.free_url);
  if (free) facts.append(link('frei lesbar', free));
  row.append(facts);
  row.append(reliabilityNode(work.reliability));
  const fit = fitText(work);
  if (fit) row.append(el('p', 'myai-project-work-model', fit));
  if (text(work.model?.reason)) row.append(foreign(el('p', 'myai-project-work-model', `Grund von MyAI: ${work.model.reason}`)));
  if (state.noteFor !== work.id && work.note) {
    const own = el('p', 'myai-project-work-note');
    own.append(el('strong', '', 'Meine Notiz: '), foreign(el('span', '', text(work.note))));
    row.append(own);
  }
  if (state.abstracts.has(work.id)) {
    const summary = foreign(el('p', 'myai-project-work-abstract', state.abstracts.get(work.id) || 'Zusammenfassung fehlt.'));
    summary.dataset.projectAbstract = '';
    row.append(summary);
  }
  if (state.noteFor === work.id) {
    row.append(noteForm(work));
    return row;
  }
  const actions = el('div', 'myai-project-work-actions');
  // Words, no pictures: a thumb sign is an empty box where the device has no such font.
  for (const [value, label] of [[1, 'Passt'], [-1, 'Passt nicht']]) {
    const thumb = button(label, 'myai-project-btn myai-project-thumb', node => setThumb(work, value, node));
    thumb.setAttribute('aria-pressed', String(work.thumb === value));
    thumb.dataset.projectThumb = String(value);
    actions.append(thumb);
  }
  const note = button(work.note ? 'Notiz ändern' : 'Notiz', 'myai-project-btn', () => {
    state.noteFor = work.id;
    hooks.lock();
  });
  note.dataset.projectNote = '';
  actions.append(note);
  if (work.has_abstract) {
    const shown = state.abstracts.has(work.id);
    const summary = button(shown ? 'Zusammenfassung ausblenden' : 'Zusammenfassung zeigen', 'myai-project-btn',
      node => toggleAbstract(work, node));
    summary.setAttribute('aria-expanded', String(shown));
    summary.dataset.projectSummary = '';
    actions.append(summary);
  } else {
    actions.append(el('span', 'myai-project-work-missing', 'Zusammenfassung fehlt'));
  }
  // Its spoken name carries the title, which is not MyAI's own wording.
  const gone = foreign(button('Entfernen', 'myai-project-btn myai-project-work-remove', node => remove(work, node)));
  gone.setAttribute('aria-label', `„${title.slice(0, 120)}“ aus der Sammlung nehmen`);
  actions.append(gone);
  row.append(actions);
  return row;
}

function tools(shown, total) {
  const bar = el('div', 'myai-project-work-tools');
  const search = el('input');
  search.type = 'search';
  search.value = state.query;
  search.maxLength = 100;
  search.placeholder = 'In der Literatur suchen';
  search.setAttribute('aria-label', 'In der Literatur suchen');
  search.dataset.projectLiteratureSearch = '';
  search.addEventListener('input', () => {
    state.query = search.value;
    drawList();
  });
  const sort = el('select');
  sort.setAttribute('aria-label', 'Reihenfolge');
  sort.dataset.projectLiteratureSort = '';
  for (const [value, label] of SORTS) {
    const option = el('option', '', label);
    option.value = value;
    sort.append(option);
  }
  sort.value = state.sort;
  sort.addEventListener('change', () => {
    state.sort = sort.value;
    drawList();
  });
  bar.append(search, sort);
  const found = el('p', 'myai-project-sub');
  found.dataset.projectLiteratureFound = '';
  found.setAttribute('role', 'status');
  if (state.query.trim()) found.textContent = shown === 1 ? `1 von ${total} passt` : `${shown} von ${total} passen`;
  return [bar, found];
}

// Only the rows: typing in the search field keeps the field and its cursor.
function drawList() {
  const list = box?.querySelector('[data-project-literature-list]');
  if (!list) return;
  const works = state.works || [];
  const shown = sortWorks(filterWorks(works, state.query), state.sort);
  list.replaceChildren(...shown.map(workRow));
  if (works.length && !shown.length) list.append(el('p', 'myai-project-none', 'Keine Arbeit passt zu dieser Suche.'));
  const found = box.querySelector('[data-project-literature-found]');
  if (found) found.textContent = state.query.trim() ? (shown.length === 1 ? `1 von ${works.length} passt` : `${shown.length} von ${works.length} passen`) : '';
}

function draw() {
  if (!box) return;
  const works = state.works;
  const count = works ? works.length : state.count;
  const title = el('h4', '', count ? `Literatur (${COUNT.format(count)})` : 'Literatur');
  // MyAI only ever learns how many works there are; without the right for documents not even that.
  if (hooks.off) title.append(el('small', 'myai-project-kept', 'MyAI erfährt davon nichts'));
  const head = el('div', 'myai-project-work-head');
  head.append(title);
  const parts = [head];
  if (works?.length) {
    // At the top: a long list does not hide it.
    const out = button(state.exporting ? 'Exportieren schließen' : 'Exportieren', 'myai-project-btn', () => {
      state.exporting = !state.exporting;
      draw();
      box.querySelector('[data-project-export-open]')?.focus();
    });
    out.setAttribute('aria-expanded', String(state.exporting));
    out.dataset.projectExportOpen = '';
    head.append(out);
    if (state.exporting) parts.push(exportMenu(state.project));
  }
  if (state.failed) parts.push(el('p', 'myai-project-none', state.failed));
  else if (!works) parts.push(el('p', 'myai-project-none', 'Die Literatur wird geladen …'));
  else if (!works.length) {
    parts.push(el('p', 'myai-project-none',
      'Noch keine Literatur. Unter einer Literaturrecherche im Chat steht „Ins Projekt übernehmen“, bei gefundener Fachliteratur „Zur Sammlung“.'));
  } else {
    if (works.length >= state.limit) {
      parts.push(el('p', 'myai-project-work-warn', `Die Sammlung ist voll (${COUNT.format(state.limit)} Arbeiten). Entferne Arbeiten, bevor du neue aufnimmst.`));
    }
    if (works.length >= TOOLS_FROM) parts.push(...tools(filterWorks(works, state.query).length, works.length));
    const list = el('div', 'myai-project-work-list');
    list.dataset.projectLiteratureList = '';
    parts.push(list);
  }
  box.replaceChildren(...parts);
  drawList();
}

/**
 * The section for the tab. ``data``: the project overview (its ``literature`` is the number of works).
 * ``given``: ``note(text, failed)`` for the tab's status line, ``undo(text, run)`` (the message with „Rückgängig“),
 * ``lock()`` / ``unlock()`` while a note is written (the tab is not drawn anew then), ``changed()`` after
 * a removal (the box above counts the works), ``off``: MyAI may not use documents.
 */
export function literatureSection(data, given) {
  hooks = given;
  const project = String(data.project.id);
  if (state.project !== project) {
    Object.assign(state, {project, source: null, works: null, failed: '', query: '', sort: 'new', exporting: false, noteFor: ''});
    state.abstracts.clear();
  }
  state.count = Number.isInteger(data.literature) ? data.literature : 0;
  box = el('section', 'myai-project-section is-wide myai-project-literature');
  box.dataset.projectSection = 'literature';
  if (state.source !== data) {
    // A new overview: the list is read anew, too. Nothing to read when the project holds no work.
    state.source = data;
    if (state.count || state.works?.length) void load();
    else { state.turn++; state.works = []; state.failed = ''; }
  }
  draw();
  return box;
}

