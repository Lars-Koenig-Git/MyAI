// Projektordner (Programmieren, 10.2): die Karte unter „Für Entwickler“ – Ordner verwalten, eine Datei lesen und
// ändern (erst Vorschau, dann Übernehmen, dann Rückgängig) und nur lesende Prüfungen ansehen. Alles geschieht auf dem
// Server (myai/coding_routes.py); wer dort 403 bekommt, sieht die Karte nicht. Dateiinhalte, Unterschiede und
// Ausgaben landen nur als Text im DOM (textContent, value), nie als HTML.

export const CODING_API = '/api/myai/coding';
export const CODING_CSS = '/static/css/coding.css?v=20261222v2';

const MAX_FILES = 1000;
const HIDDEN_MARK = 'Passwörter oder Schlüssel sind verdeckt ([entfernt]).';
export const CHECKS = [
  {key: 'status', label: 'Stand (git status)', argv: ['git', 'status']},
  {key: 'diff', label: 'Änderungen (git diff)', argv: ['git', 'diff']},
  {key: 'log', label: 'Letzte 10 Einträge (git log)', argv: ['git', 'log', '-n', '10', '--oneline']},
  {key: 'ruff', label: 'Code prüfen (ruff check)', argv: ['ruff', 'check']},
];

const seconds = new Intl.NumberFormat('de-DE', {maximumFractionDigits: 1});
const lines = count => (count === 1 ? '1 Zeile' : `${count} Zeilen`);

// A text field only knows „\n“; a file with Windows line ends keeps them when it is written.
const toField = text => text.replace(/\r\n?/g, '\n');
const toFile = (text, crlf) => (crlf ? toField(text).replace(/\n/g, '\r\n') : toField(text));

// The unified diff as the lines to show: the two file headers go, „@@“ becomes a plain place.
export function diffLines(diff) {
  const all = String(diff).split('\n');
  if (all.at(-1) === '') all.pop();
  const body = all[0]?.startsWith('--- ') && all[1]?.startsWith('+++ ') ? all.slice(2) : all;
  return body.map(line => {
    const hunk = line.match(/^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
    if (hunk) return {kind: 'place', text: `… ab Zeile ${Math.max(1, Number(hunk[1]))}`};
    if (line.startsWith('+')) return {kind: 'added', text: line};
    if (line.startsWith('-')) return {kind: 'removed', text: line};
    if (line.startsWith('\\')) return {kind: 'place', text: 'Am Ende fehlt ein Zeilenumbruch.'};
    return {kind: 'same', text: line};
  });
}

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  const {attrs, dataset, on, ...plain} = props;
  Object.assign(node, plain);
  for (const [name, value] of Object.entries(attrs || {})) node.setAttribute(name, value);
  Object.assign(node.dataset, dataset || {});
  for (const [type, handler] of Object.entries(on || {})) node.addEventListener(type, handler);
  node.append(...children.filter(child => child !== null && child !== undefined));
  return node;
}

const button = (key, text, onClick, kind = '') => el('button', {
  type: 'button', className: `coding-button${kind ? ` coding-${kind}` : ''}`, textContent: text,
  dataset: {key}, on: {click: onClick},
});

let stylesAdded = false;
function addStyles() {
  if (stylesAdded || !document.head) return;
  stylesAdded = true;
  document.head.append(el('link', {id: 'myai-coding-styles', rel: 'stylesheet', href: CODING_CSS}));
}

export function mountCoding(panel, {fetchImpl = (...args) => fetch(...args), noteMs = 6000} = {}) {
  addStyles();
  const state = {folders: [], loaded: false, folder: null, files: [], truncated: false, file: null, proposal: null,
    undo: new Map(), drafts: new Map(), busy: false};
  let listTurn = 0;
  let folderTurn = 0;
  let fileTurn = 0;
  const timers = new Map();

  async function call(path, {method = 'GET', body} = {}) {
    try {
      const response = await fetchImpl(CODING_API + path, {
        method, credentials: 'same-origin', cache: 'no-store',
        ...(body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {}),
      });
      const data = await response.json().catch(() => null);
      const detail = typeof data?.detail === 'string' ? data.detail : typeof data?.message === 'string' ? data.message : '';
      return {ok: response.ok, status: response.status, data: response.ok ? data : null,
        error: response.ok ? '' : detail || 'Das hat nicht geklappt. Bitte versuche es noch einmal.'};
    } catch {
      return {ok: false, status: 0, data: null, error: 'MyAI ist gerade nicht erreichbar.'};
    }
  }

  // One short line of feedback in a fixed place; good news goes away again, refusals stay.
  function say(slot, text, {error = false, action = null} = {}) {
    clearTimeout(timers.get(slot));
    slot.className = `coding-note${error ? ' coding-error' : ''}`;
    slot.replaceChildren(...(text ? [el('span', {textContent: text})] : []),
      ...(action ? [button(action.key, action.label, action.run, 'quiet')] : []));
    slot.hidden = !text;
    if (text && !error && noteMs) {
      const timer = setTimeout(() => say(slot, ''), action ? noteMs * 3 : noteMs);
      timer?.unref?.();
      timers.set(slot, timer);
    }
  }
  const note = () => el('p', {className: 'coding-note', hidden: true, attrs: {role: 'status', 'aria-live': 'polite'}});

  // ------------------------------------------------------------ Folders

  const folderList = el('ul', {className: 'coding-folders'});
  const folderNote = note();
  const empty = el('div', {className: 'coding-empty', hidden: true},
    el('p', {textContent: 'Noch kein Projektordner. Füge einen hinzu, dann kann MyAI dort Dateien zeigen und ändern.'}),
    button('first-add', 'Ordner hinzufügen', () => showForm(true), 'primary'));
  const more = button('add', 'Ordner hinzufügen', () => showForm(true), 'quiet');
  more.hidden = true;
  const nameField = el('input', {type: 'text', className: 'coding-input', maxLength: 80, autocomplete: 'off',
    placeholder: 'z. B. Webseite', dataset: {key: 'label'}});
  const pathField = el('input', {type: 'text', className: 'coding-input', maxLength: 4096, autocomplete: 'off',
    spellcheck: false, placeholder: '/home/name/mein-projekt', dataset: {key: 'path'}});
  pathField.setAttribute('autocapitalize', 'off');
  const formError = el('p', {className: 'coding-note coding-error', hidden: true, attrs: {role: 'alert'}});
  const submit = el('button', {type: 'submit', className: 'coding-button coding-primary', textContent: 'Ordner hinzufügen',
    dataset: {key: 'save-folder'}});
  const form = el('form', {className: 'coding-form', hidden: true, noValidate: true,
    on: {submit: event => { event.preventDefault(); void addFolder(); }}},
  el('label', {}, el('span', {textContent: 'Name'}), nameField),
  el('label', {}, el('span', {textContent: 'Ordner auf diesem Gerät (ganzer Pfad)'}), pathField),
  formError,
  el('div', {className: 'coding-actions'}, submit, button('cancel-folder', 'Abbrechen', () => showForm(false), 'quiet')));

  function showForm(open) {
    form.hidden = !open;
    formError.hidden = true;
    if (!open) { nameField.value = ''; pathField.value = ''; }
    renderFolders();
    if (open) nameField.focus();
  }

  function renderFolders() {
    folderList.replaceChildren(...state.folders.map(folder => {
      const open = button(`folder-${folder.id}`, '', () => void openFolder(folder), 'folder');
      open.append(el('strong', {textContent: folder.label}), el('small', {textContent: folder.path}));
      if (state.folder?.id === folder.id) open.setAttribute('aria-current', 'true');
      const remove = button(`remove-${folder.id}`, 'Entfernen', () => void removeFolder(folder), 'quiet');
      remove.setAttribute('aria-label', `„${folder.label}“ entfernen`);
      return el('li', {}, open, remove);
    }));
    folderList.hidden = !state.folders.length;
    empty.hidden = !state.loaded || state.folders.length > 0 || !form.hidden;
    more.hidden = !state.folders.length || !form.hidden;
  }

  async function addFolder() {
    if (submit.disabled) return;
    const body = {label: nameField.value.trim(), path: pathField.value.trim()};
    if (!body.label || !body.path) {
      formError.textContent = 'Bitte gib einen Namen und den Ordner an.';
      formError.hidden = false;
      return;
    }
    submit.disabled = true;
    const result = await call('/workspaces', {method: 'POST', body});
    submit.disabled = false;
    if (!result.ok) {
      formError.textContent = result.error;
      formError.hidden = false;
      return;
    }
    state.folders = [...state.folders, result.data];
    showForm(false);
    say(folderNote, `„${result.data.label}“ hinzugefügt.`);
    await openFolder(result.data);
  }

  async function removeFolder(folder) {
    if (state.busy) return;
    state.busy = true;
    const result = await call(`/workspaces/${encodeURIComponent(folder.id)}`, {method: 'DELETE'});
    state.busy = false;
    if (!result.ok && result.status !== 404) {
      say(folderNote, result.error, {error: true});
      return;
    }
    state.folders = state.folders.filter(item => item.id !== folder.id);
    state.undo.delete(folder.id);
    if (state.folder?.id === folder.id) closeFolder();
    renderFolders();
    say(folderNote, `„${folder.label}“ entfernt. Dateien auf der Festplatte bleiben unberührt.`,
      {action: {key: 'restore-folder', label: 'Rückgängig', run: () => void restoreFolder(folder)}});
  }

  async function restoreFolder(folder) {
    say(folderNote, '');
    const result = await call('/workspaces', {method: 'POST', body: {label: folder.label, path: folder.path}});
    if (!result.ok) {
      say(folderNote, result.error, {error: true});
      return;
    }
    state.folders = [...state.folders, result.data];
    renderFolders();
    say(folderNote, `„${result.data.label}“ ist wieder da.`);
  }

  // ------------------------------------------------------------ Files of one folder

  const folderTitle = el('h3', {className: 'coding-title'});
  const search = el('input', {type: 'search', className: 'coding-input', placeholder: 'Datei suchen', autocomplete: 'off',
    dataset: {key: 'search'}, attrs: {'aria-label': 'Datei suchen'}, on: {input: () => renderFiles()}});
  const fileList = el('ul', {className: 'coding-files', attrs: {'aria-label': 'Dateien'}});
  const fileNote = note();
  const reload = button('reload', 'Liste neu laden', () => void loadFiles(), 'quiet');

  // ------------------------------------------------------------ One file

  const fileTitle = el('h4', {className: 'coding-filename'});
  const fileHint = el('p', {className: 'coding-note', hidden: true});
  const field = el('textarea', {className: 'coding-text', rows: 16, spellcheck: false, dataset: {key: 'content'},
    on: {input: () => { dropProposal(); say(editorNote, ''); renderEditor(); }}});
  field.setAttribute('wrap', 'off');
  field.setAttribute('autocapitalize', 'off');
  field.setAttribute('autocomplete', 'off');
  const check = button('check', 'Änderung prüfen', () => void propose(), 'primary');
  const previewTitle = el('p', {className: 'coding-preview-title'});
  const diffBox = el('div', {className: 'coding-diff', tabIndex: 0, attrs: {role: 'region', 'aria-label': 'Unterschied'}});
  const accept = button('apply', 'Übernehmen', () => void apply(), 'primary');
  const preview = el('div', {className: 'coding-preview', hidden: true}, previewTitle, diffBox,
    el('div', {className: 'coding-actions'}, accept, button('discard', 'Verwerfen', () => discard(), 'quiet')));
  const editorNote = note();
  const undoText = el('span', {className: 'coding-undo-text'});
  const undoButton = button('undo', 'Rückgängig', () => void undo());
  const undoBar = el('div', {className: 'coding-undo', hidden: true}, undoText, undoButton);
  const editor = el('div', {className: 'coding-editor', hidden: true}, fileTitle, fileHint, field,
    el('div', {className: 'coding-actions'}, check), preview);

  // ------------------------------------------------------------ Checks

  const output = el('div', {className: 'coding-output', hidden: true, attrs: {'aria-live': 'polite'}});
  const checkButtons = CHECKS.map(item => button(`run-${item.key}`, item.label, () => void run(item)));

  const work = el('div', {className: 'coding-work', hidden: true},
    el('section', {className: 'coding-section', attrs: {'aria-label': 'Dateien und Änderungen'}},
      el('div', {className: 'coding-head'}, folderTitle, reload), search, fileList, fileNote, editor, editorNote, undoBar),
    el('section', {className: 'coding-section', attrs: {'aria-label': 'Prüfungen'}},
      el('h3', {className: 'coding-title', textContent: 'Prüfungen (nur lesend)'}),
      el('div', {className: 'coding-checks'}, ...checkButtons),
      el('p', {className: 'coding-hint', textContent: 'Tests werden hier nicht gestartet, weil sie Projektcode ausführen.'}),
      output));

  const card = el('div', {className: 'admin-card coding-card', hidden: true},
    el('h2', {textContent: 'Projektordner (Programmieren)'}), folderList, empty, more, form, folderNote, work);
  panel.append(card);

  const where = () => `/workspaces/${encodeURIComponent(state.folder.id)}`;
  const draftKey = (folder, path) => `${folder}\n${path}`;
  const dirty = () => Boolean(state.file) && field.value !== toField(state.file.content);

  // Typed but not yet written text is not lost by looking at another file.
  function keepDraft() {
    if (!state.file) return;
    const key = draftKey(state.folder.id, state.file.path);
    if (dirty()) state.drafts.set(key, {text: field.value, content: state.file.content});
    else state.drafts.delete(key);
  }

  function closeFile() {
    keepDraft();
    fileTurn += 1;
    state.file = null;
    dropProposal();
    editor.hidden = true;
  }

  function closeFolder() {
    closeFile();
    folderTurn += 1;
    state.folder = null;
    work.hidden = true;
  }

  async function openFolder(folder) {
    if (state.folder?.id !== folder.id) {
      closeFolder();
      state.folder = folder;
      state.files = [];
      search.value = '';
      say(editorNote, '');
      output.hidden = true;
      output.replaceChildren();
    }
    work.hidden = false;
    folderTitle.textContent = `Dateien & Änderungen: ${folder.label}`;
    renderFolders();
    renderUndo();
    await loadFiles();
  }

  async function loadFiles() {
    const turn = ++folderTurn;
    say(fileNote, '');
    fileList.replaceChildren(el('li', {className: 'coding-hint', textContent: 'Lädt …'}));
    const result = await call(`${where()}/files?max_entries=${MAX_FILES}`);
    if (turn !== folderTurn) return;
    if (!result.ok) {
      state.files = [];
      fileList.replaceChildren();
      say(fileNote, result.error, {error: true});
      return;
    }
    state.files = result.data.files;
    state.truncated = result.data.truncated;
    renderFiles();
  }

  function renderFiles() {
    const wanted = search.value.trim().toLowerCase();
    const shown = state.files.filter(path => path.toLowerCase().includes(wanted));
    fileList.replaceChildren(...shown.map(path => {
      const open = button(`file-${path}`, path, () => void openFile(path), 'file');
      if (state.file?.path === path) open.setAttribute('aria-current', 'true');
      return el('li', {}, open);
    }));
    if (!shown.length) {
      fileList.append(el('li', {className: 'coding-hint',
        textContent: state.files.length ? 'Keine Datei passt zur Suche.' : 'Hier sind keine Dateien, die MyAI zeigen darf.'}));
    } else if (state.truncated) {
      fileList.append(el('li', {className: 'coding-hint', textContent: `Nur die ersten ${state.files.length} Dateien werden gezeigt.`}));
    }
  }

  async function openFile(path, {message = '', action = null} = {}) {
    closeFile();
    const turn = fileTurn;
    const folder = state.folder;
    say(editorNote, 'Lädt …');
    const result = await call(`${where()}/read`, {method: 'POST', body: {rel_path: path}});
    if (turn !== fileTurn || state.folder !== folder) return;
    if (!result.ok) {
      say(editorNote, result.error, {error: true});
      renderFiles();
      return;
    }
    const {content, redacted} = result.data;
    state.file = {path, content, redacted, crlf: content.includes('\r\n')};
    fileTitle.textContent = path;
    field.value = toField(content);
    field.readOnly = redacted;
    field.setAttribute('aria-label', `Inhalt von ${path}`);
    const mixed = toFile(content, state.file.crlf) !== content;
    fileHint.textContent = redacted
      ? `${HIDDEN_MARK} Diese Datei lässt sich hier nur ansehen.`
      : mixed ? 'Diese Datei hat gemischte Zeilenenden. Beim Speichern werden sie vereinheitlicht.' : '';
    fileHint.hidden = !fileHint.textContent;
    const key = draftKey(folder.id, path);
    const draft = state.drafts.get(key);
    state.drafts.delete(key);
    let restored = '';
    if (draft && draft.text !== field.value) {
      field.value = draft.text;
      restored = draft.content === content
        ? 'Dein noch nicht gespeicherter Text ist wieder da.'
        : 'Die Datei wurde inzwischen geändert. „Änderung prüfen“ zeigt den Unterschied zu deinem Text.';
    }
    editor.hidden = false;
    say(editorNote, message || restored, {action});
    renderFiles();
    renderEditor();
    editor.scrollIntoView?.({block: 'nearest'});
  }

  function renderEditor() {
    check.hidden = Boolean(state.proposal) || Boolean(state.file?.redacted);
    check.disabled = state.busy || !dirty();
    accept.disabled = state.busy;
    preview.hidden = !state.proposal;
  }

  function dropProposal() {
    state.proposal = null;
    preview.hidden = true;
    diffBox.replaceChildren();
  }

  async function propose() {
    if (state.busy || !state.file || !dirty()) return;
    const turn = fileTurn;
    const {path, crlf} = state.file;
    const typed = field.value;
    const content = toFile(typed, crlf);
    state.busy = true;
    say(editorNote, '');
    renderEditor();
    const result = await call(`${where()}/propose`, {method: 'POST', body: {rel_path: path, new_content: content}});
    state.busy = false;
    // Typed on or looked elsewhere in the meantime: this preview is no longer the text in the field.
    if (turn !== fileTurn || field.value !== typed) return renderEditor();
    if (!result.ok) {
      say(editorNote, result.error, {error: true});
      return renderEditor();
    }
    const {before_sha256: before, existed, diff, added_lines: added, removed_lines: removed, redacted} = result.data;
    state.proposal = {path, content, before, existed};
    previewTitle.textContent = `Vorschau, noch nicht gespeichert: ${lines(added)} neu, ${lines(removed)} weg.${
      redacted ? ` ${HIDDEN_MARK} Gespeichert wird genau dein Text.` : ''}`;
    diffBox.replaceChildren(...diffLines(diff).map(line => el('div', {className: `coding-line coding-line-${line.kind}`,
      textContent: line.text})));
    renderEditor();
    preview.scrollIntoView?.({block: 'nearest'});
  }

  function discard() {
    const typed = field.value;
    field.value = toField(state.file.content);
    dropProposal();
    renderEditor();
    say(editorNote, 'Änderung verworfen.', {action: {key: 'bring-back', label: 'Rückgängig', run: () => bringBack(typed)}});
  }

  function bringBack(text) {
    field.value = text;
    dropProposal();
    say(editorNote, '');
    renderEditor();
  }

  async function apply() {
    const proposal = state.proposal;
    if (state.busy || !proposal) return;
    const folder = state.folder;
    const base = where();
    state.busy = true;
    renderEditor();
    const result = await call(`${base}/apply`, {method: 'POST', body: {rel_path: proposal.path,
      expected_before_sha256: proposal.before, expected_new_content: proposal.content, existed: proposal.existed}});
    state.busy = false;
    renderEditor();
    const here = state.folder === folder && state.file?.path === proposal.path;
    if (!result.ok) {
      if (!here) return say(folderNote, `${proposal.path}: ${result.error}`, {error: true});
      dropProposal();
      renderEditor();
      const action = result.status === 409
        ? {key: 'load-current', label: 'Datei neu laden', run: () => void loadCurrent()} : null;
      return say(editorNote, result.error, {error: true, action});
    }
    if (!state.undo.has(folder.id)) state.undo.set(folder.id, []);
    state.undo.get(folder.id).push({id: result.data.undo_id, path: proposal.path});
    renderUndo();
    if (!here) return undefined;
    state.file.content = proposal.content;
    dropProposal();
    return openFile(proposal.path, {message: 'Gespeichert.'});
  }

  // After a conflict: show the file as it is now; the typed text can be brought back.
  async function loadCurrent() {
    const typed = field.value;
    const path = state.file.path;
    field.value = toField(state.file.content);
    await openFile(path, {message: 'Jetziger Stand der Datei geladen.',
      action: {key: 'bring-back', label: 'Meinen Text zurückholen', run: () => bringBack(typed)}});
  }

  function renderUndo() {
    const last = state.undo.get(state.folder?.id)?.at(-1);
    undoBar.hidden = !last;
    undoText.textContent = last ? `Zuletzt gespeichert: ${last.path}` : '';
    undoButton.disabled = false;
  }

  async function undo() {
    const folder = state.folder;
    const stack = state.undo.get(folder?.id);
    const last = stack?.at(-1);
    if (state.busy || !last) return;
    state.busy = true;
    undoButton.disabled = true;
    say(editorNote, '');
    const result = await call(`${where()}/undo`, {method: 'POST', body: {undo_id: last.id}});
    state.busy = false;
    undoButton.disabled = false;
    // 404: too old or already taken back, so there is nothing left to offer. After 409 the person may set the file back.
    if (result.ok || result.status === 404) stack.splice(stack.indexOf(last), 1);
    if (state.folder !== folder) return;
    renderUndo();
    renderEditor();
    if (!result.ok) {
      const action = result.status === 409
        ? {key: 'load-changed', label: 'Datei ansehen', run: () => void openFile(last.path)} : null;
      say(editorNote, result.error, {error: true, action});
    } else if (result.data.removed) {
      if (state.file?.path === last.path) closeFile();
      say(editorNote, `Rückgängig gemacht: ${last.path} gibt es wieder nicht.`);
      await loadFiles();
    } else if (state.file?.path === last.path) {
      const typed = dirty();
      await openFile(last.path, {message: typed
        ? 'Rückgängig gemacht. Dein noch nicht gespeicherter Text steht weiter im Feld.' : 'Rückgängig gemacht.'});
    } else {
      say(editorNote, `Rückgängig gemacht: ${last.path}`);
    }
  }

  async function run(item) {
    const folder = state.folder;
    for (const one of checkButtons) one.disabled = true;
    output.hidden = false;
    output.replaceChildren(el('p', {className: 'coding-hint', textContent: `${item.argv.join(' ')} läuft …`}));
    const result = await call(`${where()}/command`, {method: 'POST', body: {argv: item.argv}});
    for (const one of checkButtons) one.disabled = false;
    if (state.folder !== folder) return;
    const name = item.argv.join(' ');
    if (!result.ok) {
      output.replaceChildren(el('p', {className: 'coding-note coding-error', textContent: `${name}: ${result.error}`}));
      return;
    }
    const {exit_code: code, timed_out: late, stdout, stderr, duration_ms: ms} = result.data;
    const outcome = late ? 'abgebrochen, weil es zu lange dauerte' : `fertig mit Code ${code}`;
    const parts = [el('p', {className: 'coding-preview-title', textContent: `${name}: ${outcome} (${seconds.format(ms / 1000)} s)`})];
    for (const [title, text] of [['Ausgabe', stdout], ['Meldungen', stderr]]) {
      if (text) parts.push(el('pre', {textContent: text, tabIndex: 0, attrs: {'aria-label': title}}));
    }
    if (!stdout && !stderr) parts.push(el('p', {className: 'coding-hint', textContent: 'Keine Ausgabe.'}));
    output.replaceChildren(...parts);
  }

  // Without the right to run commands the card never shows; asked again each time the page is opened.
  async function load() {
    const turn = ++listTurn;
    const result = await call('/workspaces');
    if (turn !== listTurn) return;
    if (result.status === 401 || result.status === 403) {
      card.hidden = true;
      return;
    }
    card.hidden = false;
    if (!result.ok) {
      say(folderNote, result.error, {error: true, action: {key: 'retry', label: 'Neu laden', run: () => void load()}});
      return;
    }
    if (folderNote.className.includes('coding-error')) say(folderNote, '');
    state.loaded = true;
    state.folders = result.data.workspaces;
    if (state.folder && !state.folders.some(item => item.id === state.folder.id)) closeFolder();
    renderFolders();
  }

  return {card, load, ready: load()};
}
