// Fotosuche (Stufe 1, 7.12.): the "Suchen" tab of the Galerie and the search albums in "Alben". Its words come from
// the Galerie's one search field above the tabs (GA2, gallery.js): Enter there searches here with a sentence.
// Photos from the person's own folders and from the Galerie are found with a sentence
// ("Berge im Schnee"); everything is computed on this PC (myai/photos). Folders can only be chosen
// in the browser on this PC; the server enforces that too. An album is a saved search: new photos join
// it by themselves, wrong ones are taken out with "Aus diesem Album entfernen".

import { saveUrl } from './myaiDownload.js?v=20261223v51';
import { showPhotoText } from './myaiPhotoExtras.js?v=20261223v51';

// ui.js is the app's (set on window by app.js); not imported, so the pure helpers below load in node --test.
const uiModule = {
  showToast: (...args) => window.uiModule?.showToast(...args),
  showUndoToast: (...args) => window.uiModule?.showUndoToast(...args),
  styledPrompt: (...args) => window.uiModule.styledPrompt(...args),
};

// A few photos are ready within seconds; a whole folder takes long, so look less often.
const statusEvery = (status, waiting) => (Math.max(status.waiting, waiting) > 64 || status.scanning ? 5000 : 1500);
const state = {
  root: null,
  status: null,
  text: '',
  filters: {},
  exactOnly: false,
  album: null,       // the open album {id, name, query, filters}
  items: [],
  total: 0,
  waiting: 0,        // photos this search could not look at yet
  version: null,     // which state of the search index the shown hits come from
  request: 0,
};
let styles = null;
let poll = null;

export function loadStyles() {
  styles ||= new Promise(resolve => {
    const link = document.createElement('link');
    link.id = 'myai-photo-styles';
    link.rel = 'stylesheet';
    link.href = '/static/css/photos.css?v=20261223v51';
    link.addEventListener('load', resolve);
    link.addEventListener('error', resolve);
    document.head.append(link);
  });
  return styles;
}

const ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
export const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ESCAPES[char]);

async function api(path, options = {}) {
  const init = { credentials: 'same-origin', ...options };
  if (options.body !== undefined) {
    init.method ||= 'POST';
    init.headers = { 'Content-Type': 'application/json' };
    init.body = JSON.stringify(options.body);
  }
  const response = await fetch(path, init);
  let data = null;
  try { data = await response.json(); } catch (_) { data = null; }
  if (!response.ok) throw new Error(data?.detail || 'Das hat nicht geklappt. Bitte versuche es noch einmal.');
  return data;
}

export function plural(count, one, many) {
  return `${count.toLocaleString('de-DE')} ${count === 1 ? one : many}`;
}

// The status line under the search: what is still being prepared and what MyAI cannot read yet.
export function statusText(status) {
  if (!status) return '';
  const parts = [];
  if (!status.ready && status.photos) parts.push('Die Suche mit Sätzen ist auf diesem Gerät noch nicht eingerichtet.');
  else if (status.paused && status.waiting) parts.push(`Vorbereitung pausiert – ${plural(status.waiting, 'Foto wartet', 'Fotos warten')}.`);
  else if (status.paused && status.folders?.length) parts.push('Vorbereitung pausiert.');
  else if (status.scanning) parts.push('Fotoordner werden durchgesehen …');
  else if (status.waiting === 1) parts.push('1 Foto wird vorbereitet.');
  else if (status.waiting) parts.push(`${plural(status.waiting, 'Foto', 'Fotos')} werden vorbereitet – sie erscheinen nach und nach in der Suche.`);
  if (status.not_yet) parts.push(`${plural(status.not_yet, 'Datei kann', 'Dateien kann')} MyAI noch nicht lesen (zum Beispiel Videos oder HEIC).`);
  return parts.join(' ');
}

// What the empty result says. Photos still being prepared may yet fit, so it never says „kein passendes Foto“ then.
export function emptyText(status, { waiting = 0, searching = true, album = false, exactOnly = false } = {}) {
  if (onPause(status, waiting)) return 'Die Vorbereitung deiner Fotos ist pausiert.';
  if (waiting || status?.waiting || status?.scanning) return 'Einen Moment noch: Passende Fotos erscheinen hier von selbst.';
  if (album) return 'In diesem Album ist gerade kein Foto.';
  if (exactOnly && searching) return 'Dazu habe ich kein Foto mit genau diesem Text oder Stichwort gefunden.';
  return searching ? 'Dazu habe ich kein passendes Foto gefunden.' : 'Hier sind noch keine Fotos.';
}

function onPause(status, waiting) {
  return Boolean(status?.paused && (waiting || status.waiting || (!status.photos && status.folders?.length)));
}

// Filters from the three selects: year, place ("p:<name>" or "c:<code>") and kind.
export function filtersFrom(year, place, kind) {
  const filters = {};
  if (/^\d{4}$/.test(year || '')) Object.assign(filters, { from: `${year}-01-01`, to: `${year}-12-31` });
  if (place?.startsWith('p:')) filters.place = place.slice(2);
  else if (place?.startsWith('c:')) filters.country = place.slice(2);
  if (kind === 'photo' || kind === 'screenshot') filters.kind = kind;
  return filters;
}

function dateText(iso) {
  if (!iso) return '';
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleDateString('de-DE', { day: 'numeric', month: 'long', year: 'numeric' });
}

export function caption(item) {
  return [dateText(item.taken_at), item.place || item.country, item.source].filter(Boolean).join(' · ');
}

// Laien-Klicktest G2: where the photo lies in its folder, „Urlaub / berge_schnee-01.jpg“.
export function photoTitle(item) {
  return String(item?.name || '').split('/').filter(Boolean).join(' / ');
}

// The original as it lies in the folder (a Galerie picture is its own file already) and its name.
export function photoOriginal(item) {
  const key = String(item?.key || '');
  if (key.startsWith('f:')) {
    return { url: `/api/photos/file/${encodeURIComponent(key.slice(2))}/original`, name: String(item.name || '').split('/').pop() };
  }
  return { url: item?.url || '', name: String(item?.url || '').split('/').pop() || 'Bild' };
}

// Stichwörter: as the server keeps them (trimmed, single spaces, lower case, no leading #).
export const labelKey = text => String(text ?? '').normalize('NFC').trim().replace(/^#+/, '').split(/\s+/).filter(Boolean).join(' ').toLowerCase();

// What „Ähnliche Bilder“ says instead of a grid.
export function similarNote(result) {
  if (result?.waiting) return 'Dieses Foto wird noch vorbereitet. Gleich geht es.';
  return result?.items?.length ? '' : 'Dazu habe ich keine ähnlichen Fotos gefunden.';
}

// ---- the tab ----

// Am Handy sucht der gekoppelte PC (myaiRemotePhotos.js).
export const onPhone = () => /\bMyAIAndroid\b/.test(globalThis.navigator?.userAgent || '');
const remote = () => import('./myaiRemotePhotos.js?v=20261224v56');

export async function showSearch(container) {
  if (!container) return;
  if (onPhone()) { await (await remote()).showRemoteSearch(container, state.text); return; }
  await loadStyles();
  if (!container.querySelector('.photo-search')) build(container);
  state.root = container.querySelector('.photo-search');
  await refreshStatus();
  runSearch();
}

// The gallery's one search field hands over its words (O1 G4, GA2: one photo search).
export function setSearchText(text) {
  state.text = String(text || '').trim();
}

// The chat shows its hits in the whole search, not in an album that was left open.
export function leaveAlbum() {
  state.album = null;
}

// Search again with the words handed over, while the tab is shown (Enter or typing in the field above).
export function searchNow() {
  if (onPhone()) { void remote().then(m => m.searchRemote(state.text)); return; }
  if (!state.root?.isConnected) return;
  runSearch();
  refreshStatus();
}

// O1 GA4: the chooser names a place as a person would, „Persönlicher Ordner › Bilder › Urlaub“,
// never as a system path. points: the starting points the server named.
export function readablePlace(path, points = []) {
  if (!path) return '';
  const parts = value => String(value).split(/[\\/]+/).filter(Boolean);
  const within = points.filter(point => {
    const base = parts(point.path), here = parts(path);
    return base.length <= here.length && base.every((part, at) => part === here[at]);
  }).sort((a, b) => parts(b.path).length - parts(a.path).length)[0];
  const rest = within ? parts(path).slice(parts(within.path).length) : parts(path);
  return [within?.name, ...rest].filter(Boolean).join(' › ');
}

export function hideSearch() {
  clearTimeout(poll);
  poll = null;
  if (onPhone()) void remote().then(m => m.forgetRemote());
}

function build(container) {
  container.innerHTML = `
    <div class="photo-search">
      <div class="photo-search-bar">
        <div class="photo-search-filters">
          <select class="photo-filter-year" aria-label="Jahr"><option value="">Alle Jahre</option></select>
          <select class="photo-filter-place" aria-label="Ort"><option value="">Alle Orte</option></select>
          <select class="photo-filter-kind" aria-label="Art">
            <option value="">Fotos und Bildschirmfotos</option>
            <option value="photo">Nur Fotos</option>
            <option value="screenshot">Nur Bildschirmfotos</option>
          </select>
        </div>
        <label class="photo-filter-exact" hidden><input type="checkbox" class="photo-filter-exact-box"> Nur exakter Text</label>
        <button type="button" class="photo-search-more" aria-label="Fotoordner und weitere Möglichkeiten" aria-haspopup="menu">⋯</button>
        <div class="photo-search-menu" role="menu" hidden></div>
      </div>
      <p class="photo-search-status" role="status"></p>
      <div class="photo-search-head"></div>
      <div class="photo-search-grid" aria-live="polite"></div>
      <div class="photo-search-empty" hidden></div>
    </div>`;
  const root = container.querySelector('.photo-search');
  state.filters = {};
  state.exactOnly = false;
  root.querySelectorAll('.photo-search-filters select').forEach(select => select.addEventListener('change', () => {
    state.filters = filtersFrom(
      root.querySelector('.photo-filter-year').value,
      root.querySelector('.photo-filter-place').value,
      root.querySelector('.photo-filter-kind').value,
    );
    runSearch();
  }));
  root.querySelector('.photo-filter-exact-box').addEventListener('change', event => {
    state.exactOnly = Boolean(event.target.checked);
    runSearch();
  });
  root.querySelector('.photo-search-more').addEventListener('click', event => {
    event.stopPropagation();
    toggleMenu();
  });
  document.addEventListener('click', event => {
    const menu = state.root?.querySelector('.photo-search-menu');
    if (menu && !menu.hidden && !event.target.closest('.photo-search-menu')) menu.hidden = true;
  });
}

async function refreshStatus() {
  clearTimeout(poll);
  try {
    state.status = await api('/api/photos/status');
  } catch (error) {
    state.status = null;
  }
  renderStatus();
  renderFacets();
  if (!state.status || !state.root?.isConnected || state.root.offsetParent === null) { planLook(); return; }
  // More photos are ready than the shown hits know of: look again, without the person doing anything.
  if (state.version !== null && state.status.version !== state.version) await runSearch({ quiet: true });
  else showEmpty();
  planLook();
}

// Look again soon while photos are being prepared: hits that come later then appear by themselves.
export function looksAgain(status, waiting) {
  if (!status) return waiting > 0;
  return Boolean(status.ready && !status.paused && (status.waiting || status.scanning || waiting));
}

function planLook() {
  clearTimeout(poll);
  poll = null;
  if (!state.root?.isConnected || state.root.offsetParent === null || !looksAgain(state.status, state.waiting)) return;
  poll = setTimeout(refreshStatus, state.status ? statusEvery(state.status, state.waiting) : 5000);
}

function renderStatus() {
  if (!state.root) return;
  state.root.querySelector('.photo-search-status').textContent = statusText(
    state.status && { ...state.status, waiting: Math.max(state.status.waiting, state.waiting) });
  // The Galerie heading counts the photos this tab searches; the tab „Fotos“ puts its own number back.
  const heading = document.getElementById('gallery-stats');
  if (heading && state.status && state.root.offsetParent !== null) heading.textContent = searchCount(state.status);
}

export function searchCount(status) {
  return `${plural(status.photos || 0, 'Foto', 'Fotos')} in der Suche`;
}

function renderFacets() {
  const facets = state.status?.facets;
  if (!state.root || !facets) return;
  const year = state.root.querySelector('.photo-filter-year');
  const place = state.root.querySelector('.photo-filter-place');
  const keepYear = year.value, keepPlace = place.value;
  year.innerHTML = '<option value="">Alle Jahre</option>'
    + facets.years.map(value => `<option value="${value}">${value}</option>`).join('');
  const countries = facets.countries.map(entry => `<option value="c:${esc(entry.code)}">${esc(entry.name)}</option>`).join('');
  const places = facets.places.map(entry => `<option value="p:${esc(entry.name)}">${esc(entry.name)}</option>`).join('');
  place.innerHTML = '<option value="">Alle Orte</option>'
    + (countries ? `<optgroup label="Länder">${countries}</optgroup>` : '')
    + (places ? `<optgroup label="Orte">${places}</optgroup>` : '');
  year.value = [...year.options].some(option => option.value === keepYear) ? keepYear : '';
  place.value = [...place.options].some(option => option.value === keepPlace) ? keepPlace : '';
  state.root.querySelector('.photo-search-filters').hidden = !facets.years.length && !facets.places.length && !facets.countries.length;
}

async function runSearch({ quiet = false } = {}) {
  if (!state.root) return;
  const ticket = ++state.request;
  const grid = state.root.querySelector('.photo-search-grid');
  if (!quiet) grid.classList.add('photo-search-loading');
  try {
    const result = state.album
      ? await api(`/api/photos/albums/${encodeURIComponent(state.album.id)}`)
      : await api('/api/photos/search', {
        body: { text: state.text, filters: state.filters, ...(state.text && state.exactOnly ? { exact_only: true } : {}) },
      });
    if (ticket !== state.request) return;
    const before = state.items.map(item => item.key).join();
    state.items = result.items || [];
    state.waiting = result.waiting || 0;
    state.version = result.version ?? null;
    state.total = state.album ? state.items.length : (result.total || 0);
    if (state.album) Object.assign(state.album, { name: result.name, count: result.count });
    if (quiet && before && before === state.items.map(item => item.key).join()) { renderStatus(); planLook(); return; }
  } catch (error) {
    if (ticket !== state.request || quiet) return;
    state.items = [];
    state.total = 0;
    // Not set up yet: the status line above already says so, a second message would only repeat it.
    if (state.status?.ready !== false) uiModule.showToast(error.message, 4000);
  } finally {
    if (ticket === state.request) grid.classList.remove('photo-search-loading');
  }
  renderStatus();
  renderHead();
  renderGrid();
  planLook();
}

function renderHead() {
  const head = state.root.querySelector('.photo-search-head');
  const bar = state.root.querySelector('.photo-search-bar');
  const filters = state.root.querySelector('.photo-search-filters');
  bar.hidden = Boolean(state.album);
  if (state.album) {
    filters.hidden = true;
    head.innerHTML = `
      <button type="button" class="photo-search-back" aria-label="Zurück zur Suche">←</button>
      <h3 class="photo-album-title">${esc(state.album.name)}</h3>
      <span class="photo-search-count">${plural(state.items.length, 'Foto', 'Fotos')}</span>
      <button type="button" class="photo-search-more photo-album-more" aria-label="Weitere Möglichkeiten" aria-haspopup="menu">⋯</button>
      <div class="photo-search-menu photo-album-menu" role="menu" hidden>
        <button type="button" role="menuitem" data-action="rename">Umbenennen</button>
        <button type="button" role="menuitem" data-action="delete">Album löschen</button>
      </div>`;
    head.querySelector('.photo-search-back').addEventListener('click', () => closeAlbum());
    head.querySelector('.photo-album-more').addEventListener('click', event => {
      event.stopPropagation();
      const menu = head.querySelector('.photo-album-menu');
      menu.hidden = !menu.hidden;
    });
    head.querySelector('[data-action="rename"]').addEventListener('click', renameAlbum);
    head.querySelector('[data-action="delete"]').addEventListener('click', deleteAlbum);
    return;
  }
  renderFacets();
  const exactToggle = state.root.querySelector('.photo-filter-exact');
  if (exactToggle) {
    exactToggle.hidden = !state.text;
    const box = exactToggle.querySelector('input');
    if (box) box.checked = state.exactOnly;
  }
  const searching = Boolean(state.text || Object.keys(state.filters).length);
  if (!state.items.length) { head.innerHTML = ''; return; }
  const count = state.total > state.items.length
    ? `${state.items.length.toLocaleString('de-DE')} von ${plural(state.total, 'Foto', 'Fotos')}`
    : plural(state.total, 'Foto', 'Fotos');
  head.innerHTML = `<span class="photo-search-count">${count}</span>`
    + (searching ? '<button type="button" class="photo-search-save">Als Album speichern</button>' : '');
  head.querySelector('.photo-search-save')?.addEventListener('click', saveAlbum);
}

function tileMarkup(item, position) {
  const detail = item.ocr_text ? ` · ${item.ocr_text}` : '';
  return `
    <figure class="photo-tile" data-position="${position}">
      <button type="button" class="photo-tile-open" aria-label="${esc(caption(item) || 'Foto')} groß zeigen"${detail ? ` title="${esc(item.ocr_text)}"` : ''}>
        <img src="${esc(item.thumb)}" alt="" loading="lazy" decoding="async">
      </button>
      ${state.album ? '<button type="button" class="photo-tile-out" aria-label="Aus diesem Album entfernen" title="Aus diesem Album entfernen">×</button>' : ''}
    </figure>`;
}

function renderGrid() {
  const grid = state.root.querySelector('.photo-search-grid');
  const exact = [], visual = [];
  if (state.text && !state.album) {
    state.items.forEach((item, position) => {
      if (item.match === 'exact') exact.push(tileMarkup(item, position));
      else if (item.match === 'visual') visual.push(tileMarkup(item, position));
    });
  }
  if (exact.length && visual.length) {
    grid.innerHTML = `<h4 class="photo-search-group">Text / Stichwort passt (${exact.length})</h4>`
      + exact.join('')
      + `<h4 class="photo-search-group">Ähnliche Bilder (${visual.length})</h4>`
      + visual.join('');
  } else {
    grid.innerHTML = state.items.map((item, position) => tileMarkup(item, position)).join('');
  }
  grid.querySelectorAll('.photo-tile').forEach(tile => {
    const item = state.items[Number(tile.dataset.position)];
    tile.querySelector('.photo-tile-open').addEventListener('click', () => showPhoto(item));
    tile.querySelector('.photo-tile-out')?.addEventListener('click', () => excludePhoto(item));
  });
  showEmpty();
}

function showEmpty() {
  const empty = state.root.querySelector('.photo-search-empty');
  empty.hidden = state.items.length > 0;
  if (empty.hidden) return;
  const status = state.status;
  const nothing = status && !status.folders.length && !status.photos;
  if (nothing && !state.album) {
    empty.innerHTML = status.can_choose_folders
      ? '<p>Füge einen Fotoordner hinzu. Dann findest du deine Fotos mit einem Satz, zum Beispiel „Berge im Schnee“. Alles bleibt auf diesem PC.</p><button type="button" class="photo-primary photo-add-folder">Fotoordner hinzufügen</button>'
      : '<p>Fotoordner lassen sich am PC auswählen. Danach findest du deine Fotos hier mit einem Satz.</p>';
    empty.querySelector('.photo-add-folder')?.addEventListener('click', () => chooseFolder());
  } else if (status && !status.ready && status.photos) {
    empty.innerHTML = ''; // the status line explains that the search is not set up yet
  } else {
    const searching = Boolean(state.text || Object.keys(state.filters).length);
    const text = emptyText(status, { waiting: state.waiting, searching, album: Boolean(state.album), exactOnly: state.exactOnly });
    empty.innerHTML = `<p>${esc(text)}</p>`
      + (onPause(status, state.waiting) ? '<button type="button" class="photo-primary photo-resume">Vorbereitung fortsetzen</button>' : '');
    empty.querySelector('.photo-resume')?.addEventListener('click', () => setPaused(false));
  }
}

// ---- menu: folders, pause, delete index ----

function toggleMenu() {
  const menu = state.root.querySelector('.photo-search-bar .photo-search-menu');
  if (!menu.hidden) { menu.hidden = true; return; }
  const status = state.status || { folders: [] };
  const rows = [];
  if (status.can_choose_folders) {
    rows.push('<button type="button" role="menuitem" data-action="add">Fotoordner hinzufügen</button>');
    status.folders.forEach(folder => rows.push(
      `<button type="button" role="menuitem" data-action="remove" data-folder="${esc(folder.id)}" title="${esc(folder.path)}">Ordner „${esc(folder.name)}“ entfernen</button>`,
    ));
  }
  if (status.folders.length || status.photos) {
    rows.push(status.paused
      ? '<button type="button" role="menuitem" data-action="resume">Vorbereitung fortsetzen</button>'
      : '<button type="button" role="menuitem" data-action="pause">Vorbereitung pausieren</button>');
    rows.push('<button type="button" role="menuitem" data-action="delete-index">Suchindex löschen</button>');
  }
  if (!rows.length) rows.push('<p class="photo-menu-note">Fotoordner lassen sich am PC auswählen.</p>');
  menu.innerHTML = rows.join('');
  menu.hidden = false;
  menu.querySelectorAll('[data-action]').forEach(button => button.addEventListener('click', async () => {
    menu.hidden = true;
    const action = button.dataset.action;
    if (action === 'add') chooseFolder();
    else if (action === 'remove') removeFolder(status.folders.find(folder => folder.id === button.dataset.folder));
    else if (action === 'pause' || action === 'resume') setPaused(action === 'pause');
    else if (action === 'delete-index') deleteIndex();
  }));
}

async function setPaused(paused) {
  try {
    await api('/api/photos/index/pause', { body: { paused } });
    uiModule.showUndoToast(paused ? 'Vorbereitung pausiert' : 'Vorbereitung läuft weiter', () => setPaused(!paused));
  } catch (error) { uiModule.showToast(error.message, 4000); }
  await refreshStatus();
}

async function deleteIndex() {
  try {
    await api('/api/photos/index/delete', { method: 'POST' });
    uiModule.showToast('Suchindex gelöscht. Die Vorbereitung ist pausiert.', {
      duration: 8000, action: 'Neu vorbereiten', onAction: () => setPaused(false),
    });
  } catch (error) { uiModule.showToast(error.message, 4000); }
  await refreshStatus();
  runSearch();
}

async function addFolder(path, elsewhere) {
  const folder = await api('/api/photos/folders', { body: { path, elsewhere } });
  await refreshStatus();
  runSearch();
  return folder;
}

async function removeFolder(folder) {
  if (!folder) return;
  try {
    await api(`/api/photos/folders/${encodeURIComponent(folder.id)}`, { method: 'DELETE' });
    uiModule.showUndoToast(`Ordner „${folder.name}“ entfernt. Die Fotos darin bleiben, wo sie sind.`,
      () => addFolder(folder.path, true).catch(error => uiModule.showToast(error.message, 4000)));
  } catch (error) { uiModule.showToast(error.message, 4000); }
  await refreshStatus();
  runSearch();
}

// The folder chooser: starting points, then one level at a time. Only on this PC. Shared with „Deine Dateien“
// (myaiLibraryPlace.js): ``browse`` is the server's listing, ``take(path, elsewhere)`` runs on „take“ and closes
// the dialog when it resolves; a thrown error is shown and the dialog stays.
export async function chooseFolder({
  title = 'Fotoordner hinzufügen', question = 'Wo liegen deine Fotos?', browse = '/api/photos/folders/browse',
  takeLabel = 'Diesen Ordner nehmen', take = null,
} = {}) {
  await loadStyles();
  const dialog = document.createElement('dialog');
  dialog.className = 'photo-dialog photo-folder-dialog';
  dialog.innerHTML = `
    <header><h3>${esc(title)}</h3><button type="button" class="photo-dialog-close" aria-label="Schließen">×</button></header>
    <p class="photo-folder-where"></p>
    <ul class="photo-folder-list"></ul>
    <p class="photo-folder-note" hidden>Dieser Ordner liegt außerhalb deines Benutzerordners.</p>
    <footer><button type="button" class="photo-primary photo-folder-take" disabled>${esc(takeLabel)}</button></footer>`;
  document.body.append(dialog);
  const where = dialog.querySelector('.photo-folder-where');
  const list = dialog.querySelector('.photo-folder-list');
  const button = dialog.querySelector('.photo-folder-take');
  let current = null, elsewhere = false, points = [];

  async function open(path, outside) {
    try {
      const params = new URLSearchParams({ path: path || '', elsewhere: outside ? 'true' : 'false' });
      const data = await api(`${browse}?${params}`);
      current = data.path;
      elsewhere = Boolean(outside);
      if (!current) points = data.folders;
      where.textContent = current ? readablePlace(current, points) : question;
      button.disabled = !current;
      dialog.querySelector('.photo-folder-note').hidden = !(current && elsewhere);
      const rows = [];
      if (current) rows.push({ name: '← Zurück', path: data.parent, elsewhere, back: true });
      data.folders.forEach(folder => rows.push({ ...folder, elsewhere: folder.elsewhere ?? elsewhere }));
      list.innerHTML = rows.map((row, position) => `<li><button type="button" data-position="${position}"${row.back ? ' class="photo-folder-back"' : ''}>${esc(row.name)}</button></li>`).join('')
        || '<li class="photo-folder-none">Keine Unterordner</li>';
      list.querySelectorAll('button').forEach(item => item.addEventListener('click', () => {
        const row = rows[Number(item.dataset.position)];
        open(row.path, row.elsewhere);
      }));
    } catch (error) { uiModule.showToast(error.message, 4000); }
  }

  dialog.querySelector('.photo-dialog-close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => dialog.remove());
  button.addEventListener('click', async () => {
    button.disabled = true;
    try {
      await (take || addPhotoFolder)(current, elsewhere);
      dialog.close();
    } catch (error) {
      button.disabled = false;
      uiModule.showToast(error.message, 5000);
    }
  });
  dialog.showModal();
  open('', false);
}

async function addPhotoFolder(path, elsewhere) {
  const folder = await addFolder(path, elsewhere);
  uiModule.showToast(`Ordner „${folder.name}“ hinzugefügt. Die Fotos werden jetzt vorbereitet.`, 4000);
}

// ---- one photo ----

// A photo the chat found: the same large view, paging through the chat's own hits.
export async function showFoundPhoto(item, items) {
  await loadStyles();
  showPhoto(item, { items, album: null });
}

function showPhoto(item, shown = state) {
  const dialog = document.createElement('dialog');
  dialog.className = 'photo-dialog photo-view';
  const title = photoTitle(item);
  // O1 G2: page through the hits (also with ← and →) and take a photo into the chat.
  // (by key: new hits arriving meanwhile bring new objects for the same photos)
  const position = shown.items.findIndex(other => other.key === item.key);
  const neighbour = step => (position < 0 ? null : shown.items[position + step]) || null;
  dialog.innerHTML = `
    <header><div class="photo-view-head">${title ? `<h3>${esc(title)}</h3>` : ''}<p>${esc(caption(item))}</p></div>
      <button type="button" class="photo-view-chat">In den Chat</button>
      <button type="button" class="photo-view-download">Herunterladen</button>
      <button type="button" class="photo-dialog-close" aria-label="Schließen">×</button></header>
    <div class="photo-view-stage">
      <button type="button" class="photo-view-step" data-step="-1" aria-label="Vorheriges Foto"${neighbour(-1) ? '' : ' hidden'}>‹</button>
      <img src="${esc(item.url)}" alt="">
      <button type="button" class="photo-view-step" data-step="1" aria-label="Nächstes Foto"${neighbour(1) ? '' : ' hidden'}>›</button>
    </div>
    <section class="photo-view-words">
      <ul class="photo-view-labels" aria-label="Stichwörter"></ul>
      <form class="photo-view-label-add">
        <input type="text" maxlength="40" placeholder="Stichwort" aria-label="Stichwort hinzufügen" autocomplete="off" enterkeyhint="done">
        <button type="submit">Hinzufügen</button>
      </form>
      <button type="button" class="photo-view-similar">Ähnliche Bilder</button>
    </section>
    <div class="photo-view-text"></div>
    <section class="photo-view-similar-list" hidden>
      <div class="photo-view-similar-head"><button type="button" class="photo-view-similar-back">‹ Zurück zum Foto</button><h4>Ähnliche Bilder</h4></div>
      <p class="photo-view-similar-note" role="status"></p>
      <div class="photo-view-similar-grid"></div>
    </section>
    <footer><p class="photo-view-status" role="status"></p>${shown.album ? '<button type="button" class="photo-view-out">Aus diesem Album entfernen</button>' : ''}</footer>`;
  document.body.append(dialog);
  const step = direction => {
    const next = neighbour(direction);
    if (!next) return;
    dialog.close();
    showPhoto(next, shown);
  };
  dialog.querySelectorAll('.photo-view-step').forEach(button => button.addEventListener('click', () => step(Number(button.dataset.step))));
  dialog.addEventListener('keydown', event => {
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') { event.preventDefault(); step(event.key === 'ArrowLeft' ? -1 : 1); }
  });
  wireWords(dialog, item);
  wireText(dialog, item);
  wireSimilar(dialog, item);
  // The large view, not the original: MyAI made it itself, without the place stored in the photo.
  dialog.querySelector('.photo-view-chat').addEventListener('click', event => {
    void intoChat(event.currentTarget, dialog, item.url, photoOriginal(item).name);
  });
  dialog.querySelector('.photo-dialog-close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', event => { if (event.target === dialog) dialog.close(); });
  dialog.addEventListener('close', () => dialog.remove());
  dialog.querySelector('.photo-view-out')?.addEventListener('click', () => { dialog.close(); excludePhoto(item); });
  dialog.querySelector('.photo-view-download')?.addEventListener('click', event => {
    const button = event.currentTarget;
    const original = photoOriginal(item);
    button.disabled = true;
    // The dialog lies above the page's messages; it says itself where the file went.
    const status = dialog.querySelector('.photo-view-status');
    // Short, like the toast: it goes again after five seconds.
    const tell = text => {
      status.textContent = text;
      setTimeout(() => { if (status.textContent === text) status.textContent = ''; }, 5000);
    };
    saveUrl(original.url, original.name, { tell })
      .catch(() => {}).finally(() => { button.disabled = false; });
  });
  dialog.showModal();
}

// „In den Chat“: the large view lies in the chat's input, ready to be asked about.
/** ``source`` is the picture itself or its address at this MyAI. */
export async function intoChat(button, dialog, source, original) {
  button.disabled = true;
  try {
    let blob = source;
    if (!(source instanceof Blob)) {
      const response = await fetch(source, { credentials: 'same-origin' });
      if (!response.ok) throw new Error();
      blob = await response.blob();
    }
    const name = `${(original || 'Foto').replace(/\.[^.]+$/, '')}.jpg`;
    const files = await import('./fileHandler.js?v=20261223v51');
    dialog.close();
    document.getElementById('gallery-close')?.click();
    await files.addFiles([new File([blob], name, { type: 'image/jpeg' })], { skipCrop: true });
    document.getElementById('message')?.focus();
  } catch (_) {
    button.disabled = false;
    dialog.querySelector('.photo-view-status').textContent = 'Das Foto ließ sich nicht in den Chat legen.';
  }
}

// The person's own words for the photo: chips with ×, a field to add one; „Rückgängig“ after taking one off.
function wireWords(dialog, item) {
  const list = dialog.querySelector('.photo-view-labels');
  const status = dialog.querySelector('.photo-view-status');
  const draw = () => {
    list.innerHTML = (item.labels || []).map(word => `
      <li><span>${esc(word)}</span><button type="button" data-word="${esc(word)}" aria-label="Stichwort „${esc(word)}“ entfernen">×</button></li>`).join('');
    list.hidden = !(item.labels || []).length;
  };
  const change = async (path, word) => {
    status.textContent = '';
    try {
      item.labels = (await api(path, { body: { sha256: item.sha256, label: word } })).labels;
      draw();
      return true;
    } catch (error) {
      status.textContent = error.message;
      return false;
    }
  };
  list.addEventListener('click', async event => {
    const word = event.target.closest('button[data-word]')?.dataset.word;
    if (!word || !await change('/api/photos/labels/remove', word)) return;
    uiModule.showUndoToast('Stichwort entfernt', async () => {
      if (await change('/api/photos/labels', word)) status.textContent = '';
    });
  });
  const form = dialog.querySelector('.photo-view-label-add');
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const field = form.querySelector('input');
    const word = labelKey(field.value);
    if (!word) return;
    if ((item.labels || []).includes(word)) { field.value = ''; return; }
    if (await change('/api/photos/labels', word)) {
      field.value = '';
      uiModule.showToast(`Stichwort „${word}“ gespeichert`, 2500);
    }
  });
  draw();
  if (item.labels === undefined) {
    item.labels = [];
    draw();
    api(`/api/photos/labels/${encodeURIComponent(item.sha256)}`).then(data => { item.labels = data.labels; draw(); }).catch(() => {});
  }
}

// „Text im Bild“ and „Beschreibung“ as at a Galerie picture, only when there is something. Leaving the photo stops it.
function wireText(dialog, item) {
  const left = new AbortController();
  dialog.addEventListener('close', () => left.abort());
  void showPhotoText(dialog.querySelector('.photo-view-text'), item.sha256, { signal: left.signal });
}

// „Ähnliche Bilder“: the photos closest to this one, in place of the large photo; a click opens one of them.
function wireSimilar(dialog, item) {
  const list = dialog.querySelector('.photo-view-similar-list');
  const parts = ['.photo-view-stage', '.photo-view-words', '.photo-view-text'].map(part => dialog.querySelector(part));
  const note = list.querySelector('.photo-view-similar-note');
  const grid = list.querySelector('.photo-view-similar-grid');
  const show = on => { list.hidden = !on; parts.forEach(part => { part.hidden = on; }); };
  dialog.querySelector('.photo-view-similar-back').addEventListener('click', () => show(false));
  dialog.querySelector('.photo-view-similar').addEventListener('click', async event => {
    const button = event.currentTarget;
    button.disabled = true;
    note.textContent = 'Ich suche ähnliche Fotos …';
    grid.innerHTML = '';
    show(true);
    try {
      const result = await api(`/api/photos/similar/${encodeURIComponent(item.sha256)}`);
      note.textContent = similarNote(result);
      grid.innerHTML = result.items.map((other, position) => `
        <figure class="photo-tile" data-position="${position}">
          <button type="button" class="photo-tile-open" aria-label="${esc(caption(other) || 'Foto')} groß zeigen">
            <img src="${esc(other.thumb)}" alt="" loading="lazy" decoding="async">
          </button>${other.similarity === 'near' ? '<span class="photo-tile-near">Fast gleich</span>' : ''}
        </figure>`).join('');
      grid.querySelectorAll('.photo-tile-open').forEach((open, position) => open.addEventListener('click', () => {
        dialog.close();
        showPhoto(result.items[position], { items: result.items, album: null });
      }));
    } catch (error) {
      note.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
}

// ---- albums ----

async function saveAlbum() {
  const name = await uiModule.styledPrompt('Wie soll das Album heißen?', {
    title: 'Als Album speichern', defaultValue: state.text || 'Mein Album', confirmText: 'Speichern', maxLength: 200,
  });
  if (!name?.trim()) return;
  try {
    const album = await api('/api/photos/albums', { body: { name: name.trim(), query: state.text, filters: state.filters } });
    uiModule.showToast(`Album „${album.name}“ gespeichert. Neue passende Fotos kommen von selbst dazu.`, {
      duration: 6000, action: 'Öffnen', onAction: () => openAlbum(album.id),
    });
  } catch (error) { uiModule.showToast(error.message, 4000); }
}

export async function openAlbum(id) {
  const tab = document.querySelector('#gallery-modal .gallery-tab[data-tab="search"]');
  state.album = { id, name: '' };
  if (tab && !tab.classList.contains('active')) tab.click();
  else await showSearch(document.getElementById('gallery-search-container'));
}

function closeAlbum() {
  state.album = null;
  runSearch();
}

async function excludePhoto(item) {
  const album = state.album;
  if (!album) return;
  try {
    await api(`/api/photos/albums/${encodeURIComponent(album.id)}/exclude`, { body: { sha256: item.sha256 } });
    uiModule.showUndoToast('Aus dem Album entfernt', async () => {
      await api(`/api/photos/albums/${encodeURIComponent(album.id)}/include`, { body: { sha256: item.sha256 } });
      if (state.album?.id === album.id) runSearch({ quiet: true });
    });
  } catch (error) { uiModule.showToast(error.message, 4000); }
  runSearch({ quiet: true });
}

async function renameAlbum() {
  const album = state.album;
  const name = await uiModule.styledPrompt('Neuer Name für das Album', {
    title: 'Umbenennen', defaultValue: album.name, confirmText: 'Speichern', maxLength: 200,
  });
  if (!name?.trim() || name.trim() === album.name) return;
  try {
    await api(`/api/photos/albums/${encodeURIComponent(album.id)}`, { method: 'PATCH', body: { name: name.trim() } });
    album.name = name.trim();
    renderHead();
  } catch (error) { uiModule.showToast(error.message, 4000); }
}

async function deleteAlbum() {
  const album = state.album;
  try {
    await api(`/api/photos/albums/${encodeURIComponent(album.id)}`, { method: 'DELETE' });
    uiModule.showUndoToast(`Album „${album.name}“ gelöscht. Die Fotos bleiben.`, async () => {
      await api(`/api/photos/albums/${encodeURIComponent(album.id)}/restore`, { method: 'POST' });
      openAlbum(album.id);
    });
  } catch (error) { uiModule.showToast(error.message, 4000); }
  closeAlbum();
}

// Search albums as cards in the Alben tab (same look as the Galerie albums).
// words: what the Galerie's search field says in „Alben“ (GA2); only albums with it in their name show.
export async function renderAlbums(target, words = '') {
  if (!target) return;
  await loadStyles();
  let albums = [];
  try { albums = (await api('/api/photos/albums')).albums || []; } catch (_) { albums = []; }
  // With search albums the Galerie's „Noch keine Alben.“ would be wrong; its „+ Neues Album“ stays.
  target.parentElement?.classList.toggle('has-photo-albums', albums.length > 0);
  const wanted = String(words || '').trim().toLowerCase();
  if (wanted) albums = albums.filter(album => String(album.name || '').toLowerCase().includes(wanted));
  if (!albums.length) { target.innerHTML = ''; return; }
  target.innerHTML = `
    <h3 class="photo-albums-title">Suchalben</h3>
    <div class="gallery-albums-grid">${albums.map(album => `
      <div class="gallery-album-card photo-album-card" data-photo-album="${esc(album.id)}" role="button" tabindex="0">
        <div class="gallery-album-cover">${album.cover ? `<img src="${esc(album.cover)}" alt="" loading="lazy">` : '<div class="gallery-album-placeholder">⌕</div>'}</div>
        <div class="gallery-album-info">
          <div class="gallery-album-name">${esc(album.name)}</div>
          <div class="gallery-album-count">${plural(album.count, 'Foto', 'Fotos')}</div>
        </div>
      </div>`).join('')}</div>`;
  target.querySelectorAll('[data-photo-album]').forEach(card => {
    const open = () => openAlbum(card.dataset.photoAlbum);
    card.addEventListener('click', open);
    card.addEventListener('keydown', event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); open(); } });
  });
}
