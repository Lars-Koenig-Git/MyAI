// Die Seite „Dateien“ eines Projekts: alles, was in ihm liegt, in Ordnern. Dateien sind die hochgeladenen Dateien,
// die Dokumente, die im Projekt liegen, und die als Tabelle hochgeladenen Dateien (14a A3, mit ihrem Zustand). Hochladen, Ordner anlegen, umbenennen und löschen, Dateien ziehen (am Handy
// „Verschieben nach …“), antippen zum Ansehen, entfernen mit „Rückgängig“. Ablage B: was im MyAI-Ordner außen
// geschah, sagt ein Hinweis (mit „Rückgängig“); eine dort fehlende Datei steht als „Datei fehlt“ mit „Datei zuordnen“.
// Titel und Namen sind fremde Daten: sie werden nur als Text eingesetzt.

import { choiceMenu, saveUrl } from './myaiDownload.js?v=20261223v51';
import { openTableFile } from './myaiTables.js?v=20261224v56';
import { LITERATURE_CHANGED, literatureSection } from './myaiProjectLiterature.js?v=20261223v51';

export const MAX_UPLOAD_BYTES = 4 * 1024 * 1024;
const DRAG_TYPE = 'application/x-myai-project-file';
const KIND_LABEL = {file: 'Datei', document: 'Dokument', note: 'Notiz', table: 'Tabelle'};
const ICON = {
  file: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/>',
  document: '<path d="M6 2h8l4 4v16H6Z"/><path d="M14 2v5h5M9 12h6M9 16h6"/>',
  note: '<path d="M4 4h16v12l-4 4H4z"/><path d="M16 20v-4h4M8 9h8M8 13h5"/>',
  table: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M3 15h18M9 4v16"/>',
  folder: '<path d="M3 6h6l2 2h10v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  more: '<circle cx="5" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="19" cy="12" r="1.4"/>',
};

const state = {project: null, data: null, turn: 0, collapsed: new Set(), writing: false, host: null, inFolder: false, stale: false};

// „Daten aktualisieren“ makes a newer file of a table: the list kept from before no longer offers the right choices (its „⋯“ lacks
// „Frühere Fassung öffnen“), so the page starts with the files as they are now.
window.addEventListener('myai:tables-changed', event => {
  if (event.detail?.projectId === state.project?.id) state.stale = true;
});

const ui = () => import('./ui.js?v=20261223v51');
const library = () => import('./myaiLibraryPlace.js?v=20261224v56');

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function svg(name) {
  return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON[name]}</svg>`;
}

async function call(url, {method = 'GET', body = null, form = null} = {}) {
  const response = await fetch(url, {
    method, cache: 'no-store', credentials: 'same-origin',
    ...(form ? {body: form} : body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {}),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(typeof data.detail === 'string' ? data.detail : 'Das hat gerade nicht geklappt. Bitte noch einmal versuchen.');
  }
  return data;
}

const base = () => `/api/projects/${encodeURIComponent(state.project.id)}`;
const folderName = id => state.data?.folders.find(folder => folder.id === id)?.name || '';

async function tell(text) { (await ui()).showToast(text); }
async function fail(error) { (await ui()).showError(error?.message || String(error)); }

/** Show the files of this project in host (its own page in the tabs). */
export function showFiles(host, project) {
  const changed = state.project?.id !== project.id;
  state.host = host;
  state.project = project;
  if (changed) state.collapsed.clear();
  if (changed || state.stale) state.data = null;
  render();
  return loadFiles();
}

export async function loadFiles() {
  const project = state.project;
  if (!project) return;
  const turn = ++state.turn;
  state.stale = false;
  try {
    const [data, inFolder] = await Promise.all([
      call(`${base()}/files?notices=1`), library().then(place => place.canShowInFolder()).catch(() => false),
    ]);
    if (turn !== state.turn || project !== state.project) return;
    state.data = data;
    state.inFolder = inFolder;
    void sayNotices(data.notices || []);
  } catch (error) {
    if (turn !== state.turn || project !== state.project) return;
    state.data = state.data || {folders: [], files: [], literature: 0, failed: error.message};
  }
  if (!state.writing) render();
}

function render() {
  const host = state.host;
  if (!host) return;
  const data = state.data;
  const head = el('header', 'myai-pv-heading');
  const title = el('h1', '', 'Dateien');
  title.id = 'myai-pv-files-title';
  const actions = el('div', 'myai-pv-files-actions');
  const upload = el('button', 'myai-project-btn', 'Hochladen');
  upload.type = 'button';
  upload.id = 'myai-pv-upload';
  upload.addEventListener('click', () => pickFiles(null));
  const folder = el('button', 'myai-project-btn', 'Neuer Ordner');
  folder.type = 'button';
  folder.id = 'myai-pv-new-folder';
  folder.addEventListener('click', () => void newFolder());
  actions.append(upload, folder);
  head.append(title, actions);
  const parts = [head];
  if (!data) {
    parts.push(status('Wird geladen …'));
  } else if (data.failed && !data.files.length) {
    parts.push(status(data.failed));
  } else if (!data.files.length && !data.folders.length) {
    // Leer: ein Satz und ein Knopf.
    head.querySelector('.myai-pv-files-actions').hidden = true;
    const empty = el('div', 'myai-pv-empty');
    empty.dataset.projectFilesEmpty = '';
    empty.append(el('p', '', 'Hier liegen die Dateien dieses Projekts.'));
    const add = el('button', 'myai-project-btn is-primary', 'Dateien hinzufügen');
    add.type = 'button';
    add.addEventListener('click', () => pickFiles(null));
    empty.append(add);
    parts.push(empty);
  } else {
    parts.push(list(null, data.files.filter(file => !file.folder)));
    for (const item of data.folders) parts.push(folderBox(item, data.files.filter(file => file.folder === item.id)));
  }
  if (data?.literature > 0) parts.push(literature(data));
  host.replaceChildren(...parts);
}

function status(text) {
  const node = el('p', 'myai-pv-status', text);
  node.setAttribute('role', 'status');
  return node;
}

// ---------------------------------------------------------------- Listen und Ordner

function list(folderId, files) {
  const node = el('ul', 'myai-pv-list');
  node.dataset.folder = folderId || '';
  node.setAttribute('aria-label', folderId ? `Dateien in „${folderName(folderId)}“` : 'Dateien ohne Ordner');
  for (const file of files) node.append(fileRow(file));
  if (folderId && !files.length) node.append(el('li', 'myai-pv-none', 'Leer. Zieh eine Datei hierher.'));
  dropTarget(node, folderId);
  return node;
}

function folderBox(folder, files) {
  const box = el('section', 'myai-pv-folder');
  box.dataset.folderId = folder.id;
  const open = !state.collapsed.has(folder.id);
  const head = el('div', 'myai-pv-folder-head');
  const toggle = el('button', 'myai-pv-folder-toggle');
  toggle.type = 'button';
  toggle.setAttribute('aria-expanded', String(open));
  toggle.innerHTML = `${svg('folder')}<span class="myai-pv-folder-name"></span><small></small>`;
  toggle.querySelector('.myai-pv-folder-name').textContent = folder.name;
  toggle.querySelector('small').textContent = String(files.length);
  toggle.addEventListener('click', () => {
    if (open) state.collapsed.add(folder.id); else state.collapsed.delete(folder.id);
    render();
  });
  const more = moreButton(`Mehr zum Ordner „${folder.name}“`);
  more.addEventListener('click', event => {
    event.stopPropagation();
    choiceMenu(more, [
      {label: 'Dateien hierher hochladen', run: () => pickFiles(folder.id)},
      {label: 'Umbenennen', run: () => renameFolder(folder)},
      {label: 'Ordner löschen', run: () => removeFolder(folder)},
    ], {label: `Ordner „${folder.name}“`});
  });
  head.append(toggle, more);
  dropTarget(head, folder.id);
  box.append(head);
  if (open) box.append(list(folder.id, files));
  return box;
}

function moreButton(label) {
  const more = el('button', 'myai-pv-more');
  more.type = 'button';
  more.innerHTML = svg('more');
  more.setAttribute('aria-label', label);
  more.setAttribute('aria-haspopup', 'menu');
  return more;
}

function fileRow(file) {
  const row = el('li', 'myai-pv-file');
  row.dataset.fileId = file.id;
  row.dataset.kind = file.kind;
  row.draggable = true;
  const open = el('button', 'myai-pv-file-open');
  open.type = 'button';
  open.innerHTML = `${svg(file.kind)}<span class="myai-pv-file-name"></span><small></small>`;
  open.querySelector('.myai-pv-file-name').textContent = file.title;
  // Eine Tabelle sagt unter dem Namen, wie es um sie steht („Nur auf diesem PC · 38 MB“), sonst die Art.
  open.querySelector('small').textContent = file.note || KIND_LABEL[file.kind] || 'Datei';
  open.setAttribute('aria-label', `${KIND_LABEL[file.kind] || 'Datei'} „${file.title}“ ansehen`);
  const missing = file.kind === 'file' && file.state === 'fehlt';
  if (missing) {
    // Ablage B: im MyAI-Ordner gelöscht oder hinausgeschoben. Der Eintrag bleibt; MyAI löscht nichts.
    row.classList.add('is-missing');
    open.querySelector('small').textContent = 'Datei fehlt';
    open.setAttribute('aria-label', `„${file.title}“: Datei fehlt – zuordnen`);
  } else if (file.kind === 'file' && file.state === 'geändert') {
    open.querySelector('small').textContent = 'Im Ordner geändert';
  }
  open.addEventListener('click', () => void (missing ? assignFile(file) : openProjectFile(file)));
  const more = moreButton(`Mehr zu „${file.title}“`);
  more.addEventListener('click', event => {
    event.stopPropagation();
    const choices = [];
    if (missing) { void missingMenu(more, file); return; }
    if (state.data.folders.length) choices.push({label: 'Verschieben nach …', run: () => moveMenu(more, file)});
    if (file.kind === 'file') {
      choices.push({label: 'Herunterladen', run: () => saveUrl(`/api/upload/${encodeURIComponent(file.upload)}`, file.title).catch(() => {})});
      // Ablage: the file lies in the person's MyAI-Ordner on this PC.
      if (state.inFolder) choices.push({label: 'Im Ordner zeigen', run: () => library().then(place => place.showInFolder(file.upload))});
    }
    // One entry for both: a file changed in the MyAI-Ordner (here or on another device) and a table replaced with
    // „Daten aktualisieren“ show only their newest version; the earlier one opens from here.
    if (file.earlier) choices.push({label: 'Frühere Fassung öffnen', run: () => openProjectFile(file.earlier)});
    choices.push({label: 'Aus dem Projekt entfernen', run: () => remove(file)});
    choiceMenu(more, choices, {label: `„${file.title}“`});
  });
  row.addEventListener('dragstart', event => {
    event.dataTransfer.setData(DRAG_TYPE, file.id);
    event.dataTransfer.effectAllowed = 'move';
    row.classList.add('is-dragging');
  });
  row.addEventListener('dragend', () => row.classList.remove('is-dragging'));
  if (missing) {
    const assign = el('button', 'myai-project-btn myai-pv-assign', 'Datei zuordnen');
    assign.type = 'button';
    assign.addEventListener('click', () => void assignFile(file));
    row.append(open, assign, more);
    return row;
  }
  row.append(open, more);
  return row;
}

// ---------------------------------------------------------------- Ablage B: Änderungen im MyAI-Ordner

const LIBRARY = '/api/library';
const pause = ms => new Promise(resolve => { setTimeout(resolve, ms); });

/** What MyAI followed in the MyAI-Ordner, one note after the other; with „Rückgängig“ where it can be undone. */
async function sayNotices(notices) {
  const {showToast, showUndoToast} = await ui();
  for (const [at, notice] of notices.entries()) {
    if (at) await pause(3500);
    if (!notice.undo) { showToast(notice.text, 5000); continue; }
    showUndoToast(notice.text, async () => {
      try {
        await call(`${LIBRARY}/undo`, {method: 'POST', body: {token: notice.undo}});
        await loadFiles();
        await tell('Rückgängig gemacht.');
      } catch (error) { await fail(error); }
    });
  }
}

/** The „⋯“ of a missing file. „Wieder holen“ only while MyAI still keeps its own copy. */
async function missingMenu(more, file) {
  let restorable = false;
  try {
    restorable = (await call(`${LIBRARY}/missing/${encodeURIComponent(file.upload)}`)).restorable;
  } catch { /* Ohne Antwort bleibt „Wieder holen“ weg. */ }
  const choices = [{label: 'Datei zuordnen …', run: () => assignFile(file)}];
  if (restorable) choices.push({label: 'Wieder holen', run: () => fetchBack(file)});
  choices.push({label: 'Aus MyAI entfernen', run: () => remove(file)});
  choiceMenu(more, choices, {label: `„${file.title}“`});
}

/** „Datei zuordnen“: MyAI sucht zuerst selbst im MyAI-Ordner, sonst wählt man die Datei. */
async function assignFile(file) {
  const {styledConfirm} = await ui();
  const where = `${LIBRARY}/missing/${encodeURIComponent(file.upload)}`;
  try {
    const found = await call(where);
    const first = found.found?.[0];
    if (first) {
      const answer = await styledConfirm(`Gefunden unter ${first.display}. Diese Datei übernehmen?`, {
        title: `„${file.title}“ zuordnen`, confirmText: 'Übernehmen', alternateText: 'Andere Datei wählen …',
      });
      if (answer === true) {
        await call(`${where}/assign`, {method: 'POST', body: {path: first.path}});
        await loadFiles();
        await tell(`„${file.title}“ ist wieder da.`);
        return;
      }
      if (answer !== 'alternate') return;
    }
    pickOne(chosen => void assignChosen(file, chosen));
  } catch (error) { await fail(error); }
}

function pickOne(done) {
  const input = el('input');
  input.type = 'file';
  input.hidden = true;
  input.addEventListener('change', () => {
    const [chosen] = [...input.files];
    input.remove();
    if (chosen) done(chosen);
  });
  document.body.append(input);
  input.click();
}

async function assignChosen(file, chosen) {
  const where = `${LIBRARY}/missing/${encodeURIComponent(file.upload)}`;
  try {
    const form = new FormData();
    form.append('files', chosen);
    form.append('chat_context', 'myai');
    const stored = await call('/api/upload', {method: 'POST', form});
    const id = stored.files?.[0]?.id;
    if (!id) throw new Error('Die Datei ließ sich nicht speichern.');
    if (id === file.upload) {
      // Dieselbe Datei: MyAI legt sie zurück an ihren Platz.
      await call(`${where}/restore`, {method: 'POST'});
    } else {
      const ok = await (await ui()).styledConfirm('Das ist eine andere Fassung. Trotzdem nehmen?', {
        title: `„${file.title}“ zuordnen`, confirmText: 'Trotzdem nehmen',
      });
      if (ok !== true) return;
      await call(`${where}/assign`, {method: 'POST', body: {upload: id}});
    }
    await loadFiles();
    await tell(`„${file.title}“ ist wieder da.`);
  } catch (error) { await fail(error); }
}

/** „Wieder holen“: MyAI legt seine eigene Kopie zurück in den Ordner. */
async function fetchBack(file) {
  try {
    await call(`${LIBRARY}/missing/${encodeURIComponent(file.upload)}/restore`, {method: 'POST'});
    await loadFiles();
    await tell(`„${file.title}“ ist wieder da.`);
  } catch (error) { await fail(error); }
}

function dropTarget(node, folderId) {
  node.addEventListener('dragover', event => {
    if (!event.dataTransfer.types.includes(DRAG_TYPE)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = 'move';
    node.classList.add('is-drop');
  });
  node.addEventListener('dragleave', () => node.classList.remove('is-drop'));
  node.addEventListener('drop', event => {
    node.classList.remove('is-drop');
    const id = event.dataTransfer.getData(DRAG_TYPE);
    if (!id) return;
    event.preventDefault();
    const file = state.data?.files.find(item => item.id === id);
    if (file && (file.folder || null) !== (folderId || null)) void move(file, folderId);
  });
}

// ---------------------------------------------------------------- Ansehen

// A CSV or Excel file of a project opens as a table (14a); everything else as before.
export async function openProjectFile(file, project = state.project) {
  if (file.kind === 'table') {
    try {
      if (project && await openTableFile(project, file)) return;
      await fail(new Error('Diese Tabelle lässt sich gerade nicht öffnen.'));
    } catch (error) { await fail(error); }
    return;
  }
  if (file.kind === 'file') {
    // A picture of a Vorhaben (an ad kept by its add-on) is shown, never downloaded.
    if (!file.version && /\.(?:png|jpe?g|webp|gif)$/i.test(String(file.upload || ''))) {
      window.chatModule?.openAttachment?.({id: file.upload, name: file.title}, true);
      return;
    }
    // An earlier version (``version``: its title and line) opens as what it is, never as a new table of the Vorhaben.
    if (!file.version) {
      try {
        if (project && await openTableFile(project, file)) return;
      } catch (error) { await fail(error); return; }
    }
    window.chatModule?.openAttachment?.({id: file.upload, name: file.title, version: file.version}, false);
    return;
  }
  void window.documentModule?.loadDocument?.(file.id);
}

// ---------------------------------------------------------------- Verschieben

function moveMenu(anchor, file) {
  const choices = state.data.folders.filter(folder => folder.id !== file.folder)
    .map(folder => ({label: folder.name, run: () => move(file, folder.id)}));
  if (file.folder) choices.unshift({label: 'Ohne Ordner (oben)', run: () => move(file, null)});
  choiceMenu(anchor, choices, {label: `„${file.title}“ verschieben nach`});
}

async function place(id, folderId) {
  await call(`${base()}/files/${encodeURIComponent(id)}/folder`, {method: 'PUT', body: {folder: folderId || null}});
}

async function move(file, folderId) {
  const before = file.folder || null;
  try {
    await place(file.id, folderId);
  } catch (error) { await fail(error); await loadFiles(); return; }
  await loadFiles();
  const where = folderId ? `Liegt jetzt in „${folderName(folderId)}“.` : 'Liegt jetzt oben, ohne Ordner.';
  (await ui()).showUndoToast(where, async () => {
    try { await place(file.id, before); await loadFiles(); await tell('Wieder wie vorher.'); } catch (error) { await fail(error); }
  });
}

// ---------------------------------------------------------------- Hochladen

function pickFiles(folderId) {
  const input = el('input');
  input.type = 'file';
  input.multiple = true;
  input.hidden = true;
  input.id = 'myai-pv-file-input';
  input.accept = '.pdf,.docx,.pptx,.xlsx,.odt,.odp,.ods,.txt,.md,.csv,.json,.xml,.log';
  input.addEventListener('change', () => {
    const picked = [...input.files];
    input.remove();
    if (picked.length) void upload(picked, folderId);
  });
  document.getElementById('myai-pv-file-input')?.remove();
  document.body.append(input);
  input.click();
}

export async function upload(files, folderId = null) {
  const project = state.project;
  if (!project) return;
  const big = files.filter(file => file.size > MAX_UPLOAD_BYTES);
  if (big.length) {
    await fail(new Error(`Zu groß (höchstens 4 MB): ${big.map(file => file.name).join(', ')}`));
    files = files.filter(file => file.size <= MAX_UPLOAD_BYTES);
    if (!files.length) return;
  }
  await tell(files.length === 1 ? 'Die Datei wird hinzugefügt …' : `${files.length} Dateien werden hinzugefügt …`);
  let added = 0;
  const errors = [];
  for (const file of files) {
    try {
      const form = new FormData();
      form.append('files', file);
      form.append('chat_context', 'myai');
      const stored = await call('/api/upload', {method: 'POST', form});
      const id = stored.files?.[0]?.id;
      if (!id) throw new Error('Die Datei ließ sich nicht speichern.');
      await call(`/api/projects/${encodeURIComponent(project.id)}/sources`, {
        method: 'POST', body: {kind: 'file', reference: id, ...(folderId ? {folder: folderId} : {})},
      });
      added += 1;
    } catch (error) {
      errors.push(`${file.name}: ${error.message}`);
    }
  }
  if (project === state.project) await loadFiles();
  if (errors.length) await fail(new Error(errors.join(' ')));
  if (added) {
    const into = folderId && folderName(folderId) ? ` in „${folderName(folderId)}“` : '';
    await tell(added === 1 ? `Eine Datei hinzugefügt${into}.` : `${added} Dateien hinzugefügt${into}.`);
    window.dispatchEvent(new CustomEvent('myai:project-files-changed', {detail: {project: project.id}}));
  }
}

// ---------------------------------------------------------------- Ordner

async function askName(title, value = '') {
  const {styledPrompt} = await ui();
  const name = await styledPrompt('Wie soll der Ordner heißen?', {title, defaultValue: value, confirmText: value ? 'Umbenennen' : 'Anlegen', maxLength: 80});
  return String(name || '').trim().replace(/\s+/gu, ' ');
}

async function newFolder() {
  const name = await askName('Neuer Ordner');
  if (!name) return;
  try {
    await call(`${base()}/folders`, {method: 'POST', body: {name}});
    await loadFiles();
    await tell(`Ordner „${name}“ angelegt. Zieh Dateien hinein oder nimm „Verschieben nach …“.`);
  } catch (error) { await fail(error); }
}

async function renameFolder(folder) {
  const name = await askName('Ordner umbenennen', folder.name);
  if (!name || name === folder.name) return;
  try {
    await call(`${base()}/folders/${encodeURIComponent(folder.id)}`, {method: 'PATCH', body: {name}});
    await loadFiles();
    await tell(`Heißt jetzt „${name}“.`);
  } catch (error) { await fail(error); }
}

async function removeFolder(folder) {
  let gone;
  try {
    gone = await call(`${base()}/folders/${encodeURIComponent(folder.id)}`, {method: 'DELETE'});
  } catch (error) { await fail(error); return; }
  await loadFiles();
  const text = gone.items.length ? `Ordner „${gone.name}“ gelöscht. Seine Dateien liegen jetzt oben.` : `Ordner „${gone.name}“ gelöscht.`;
  (await ui()).showUndoToast(text, async () => {
    try {
      await call(`${base()}/folders`, {method: 'POST', body: {name: gone.name, id: gone.id, items: gone.items}});
      await loadFiles();
      await tell(`Ordner „${gone.name}“ ist wieder da.`);
    } catch (error) { await fail(error); }
  });
}

// ---------------------------------------------------------------- Entfernen

async function fileDocument(id, projectId) {
  await call(`/api/document/${encodeURIComponent(id)}/project`, {method: 'POST', body: {project_id: projectId || null}});
  window.dispatchEvent(new CustomEvent('myai:document-filed', {detail: {id, project: projectId || ''}}));
}

async function remove(file) {
  const project = state.project;
  let undo;
  try {
    if (file.kind === 'table') {
      // Die Tabelle geht aus dem Projekt; ihre Datei bleibt einen Tag für „Rückgängig“ auf diesem Gerät.
      await call(`${base()}/tables/${encodeURIComponent(file.id)}`, {method: 'DELETE'});
      // Ihr Platz im Ordner bleibt dabei stehen.
      undo = () => call(`/api/projects/${encodeURIComponent(project.id)}/tables/${encodeURIComponent(file.id)}/restore`, {method: 'POST'});
    } else if (file.kind === 'file') {
      // Die hochgeladene Datei geht aus dem Projekt; der Server hebt sie für „Rückgängig“ noch auf.
      const removed = await call(`${base()}/sources/${encodeURIComponent(file.id)}`, {method: 'DELETE'});
      if (!removed.kind) { await loadFiles(); return; }
      undo = () => call(`/api/projects/${encodeURIComponent(project.id)}/sources`, {
        method: 'POST', body: {kind: removed.kind, reference: removed.reference, ...(removed.folder ? {folder: removed.folder} : {})},
      });
    } else {
      // Ein Dokument bleibt unter „Dokumente“, nur ohne Projekt.
      await fileDocument(file.id, null);
      undo = async () => {
        await fileDocument(file.id, project.id);
        if (file.folder) await call(`/api/projects/${encodeURIComponent(project.id)}/files/${encodeURIComponent(file.id)}/folder`,
          {method: 'PUT', body: {folder: file.folder}}).catch(() => {});
      };
    }
  } catch (error) { await fail(error); return; }
  await loadFiles();
  const text = file.kind === 'document' || file.kind === 'note'
    ? `„${file.title}“ liegt jetzt ohne Projekt unter Dokumente.` : `„${file.title}“ aus dem Projekt entfernt.`;
  (await ui()).showUndoToast(text, async () => {
    try {
      await undo();
      if (project === state.project) await loadFiles();
      await tell(`„${file.title}“ ist wieder im Projekt.`);
    } catch (error) { await fail(error); }
  });
}

// ---------------------------------------------------------------- Literatur (nur wenn das Projekt welche hat)

// Dieselbe Übersicht bei jedem Zeichnen: Die Literatur liest ihre Liste nur nach einem neuen Laden neu.
const literatureSources = new WeakMap();

function literature(data) {
  if (!literatureSources.has(data)) literatureSources.set(data, {project: {id: state.project.id}, literature: data.literature});
  return literatureSection(literatureSources.get(data), {
    note: (text, failed) => { if (text) void (failed ? fail(new Error(text)) : tell(text)); },
    off: false,
    // Die Notiz-Eingabe erscheint erst beim neuen Zeichnen; danach wird nicht mehr neu gezeichnet, bis sie zu ist.
    lock: () => { state.writing = false; render(); state.writing = true; },
    unlock: () => { state.writing = false; render(); },
    changed: () => void loadFiles(),
    undo: async (text, run) => (await ui()).showUndoToast(text, run),
  });
}

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener(LITERATURE_CHANGED, () => { if (state.host?.isConnected) void loadFiles(); });
}
