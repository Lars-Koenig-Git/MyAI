/**
 * Gallery Module — photo backup + AI-generated image library.
 */

import uiModule from './ui.js?v=20261223v51';
import spinnerModule from './spinner.js?v=20261205v2';
import { makeWindowDraggable } from './windowDrag.js?v=20261223v51';
import { bindMenuDismiss, dismissOrRemove, escCloses } from './escMenuStack.js?v=20261223v51';
import { topPortalZ } from './toolWindowZOrder.js?v=20261210v10';
import { choiceMenu, saveUrl } from './myaiDownload.js?v=20261223v51';
import sessionModule from './sessions.js?v=20261224v56';
import fileHandlerModule from './fileHandler.js?v=20261223v51';
import { emptyHtml } from './myaiEmpty.js?v=20261223v51';
import { findSha, openExtras, showEvents, showPhotoText } from './myaiPhotoExtras.js?v=20261223v51';

const API_BASE = window.location.origin;
const NATIVE_MYAI_GALLERY = /\bMyAIAndroid\b/.test(navigator.userAgent || '');
const MYAI_GALLERY_MAX_BYTES = 10 * 1024 * 1024;
const GALLERY_FILE_ACCEPT = 'image/png,image/jpeg,image/webp,image/gif';
let _open = false;
let _galleryResizeHandler = null;

// Ablage D: back from the file manager (pictures laid into „Bilder“, deleted, moved), an open gallery shows how it is
// now; its list looks at the MyAI-Ordner first. At most every few seconds.
let _focusedAt = 0;
window.addEventListener('focus', () => {
  if (!_open || Date.now() - _focusedAt < 5000) return;
  _focusedAt = Date.now();
  _fetchAlbums();
  _fetchLibrary(false);
});

// Auto-refresh gallery when new image is generated
window.addEventListener('gallery-refresh', (e) => {
  if (e?.detail?.source === 'chat-upload' && _sort !== 'recent') {
    _sort = 'recent';
    const sortSel = document.getElementById('gallery-sort');
    if (sortSel) sortSel.value = 'recent';
  }
  if (_open) _fetchLibrary(false);
});
let _items = [];
let _total = 0;
let _search = '';
// Stack of active tag filters. Multiple tags AND together — the user
// builds this up by clicking tag chips or by hitting Enter in the
// search box, and tears it down with the × on each pill.
let _activeTags = [];
let _activeModel = null;
let _activeAlbum = null;
let _galleryCascaded = false;   // play the domino-in cascade once per open
let _favoritesOnly = false;
let _sort = 'recent';
let _shuffleSeed = Math.floor(Math.random() * 2 ** 31);
let _offset = 0;
// Page size — computed from the grid's visible area so taller / wider
// windows (fullscreen) fetch enough photos to fill the screen instead
// of leaving blank space below a fixed 24-photo page. Capped at the
// backend's max (100).
let _limit = 24;
function _computeFetchLimit() {
  const grid = document.getElementById('gallery-grid');
  const COL_W = 168; // 160px min column + 8px gap
  const ROW_H = 200; // ~160px image + caption + gap
  const gridW = (grid && grid.clientWidth) || Math.min(window.innerWidth * 0.9, 1100);
  const cols = Math.max(2, Math.floor(gridW / COL_W));
  // The grid scroll viewport is max-height:60vh.
  const gridH = window.innerHeight * 0.6;
  const rows = Math.ceil(gridH / ROW_H) + 2; // +2 buffer rows for scroll
  return Math.min(100, Math.max(24, cols * rows));
}
let _searchDebounce = null;
let _escHandler = null;
let _albums = [];
// Albums tab — search filter + multi-select state. Mirrors what the
// Photos tab does (_search, _selectMode) but scoped to the albums grid.
let _albumSearch = '';
let _photoWords = '';  // GA2: the field's words for „Fotos“ and „Fotoordner“ while „Alben“ shows its own
let _albumSelectMode = false;
const _albumSelected = new Set();

// ---- API helpers ----

async function _fetchLibrary(append) {
  // Recompute the page size each fetch so resizing / fullscreening the
  // window between loads pulls the right number of photos.
  _limit = _computeFetchLimit();
  // First load with nothing on screen → show skeleton tiles instead of a blank
  // grid that then snaps to full. BUT: if the last successful load returned
  // zero items, skip the skeleton entirely — otherwise empty accounts flash
  // 8-20 placeholder tiles for ~200ms before snapping to the "No photos yet"
  // message, which read as glitchy.
  if (!append && _items.length === 0) {
    let _knownEmpty = false;
    try { _knownEmpty = localStorage.getItem('gallery-known-empty') === '1'; } catch (_) {}
    if (!_knownEmpty) _renderSkeletons(_limit);
  }
  if (!append) {
    _offset = 0;
    // Leave _items untouched until the response arrives — that's the
    // stale-while-revalidate trick that lets the gallery feel instant on
    // re-open. The new list replaces _items on success below; if the fetch
    // fails, the previous photos stay visible.
  }
  const params = new URLSearchParams({ sort: _sort, offset: _offset, limit: _limit });
  if (_sort === 'shuffle') params.set('seed', String(_shuffleSeed));
  if (_search) params.set('search', _search);
  if (_activeTags.length) params.set('tag', _activeTags.join(','));
  if (_activeModel) params.set('model', _activeModel);
  if (_activeAlbum) params.set('album', _activeAlbum);
  if (_favoritesOnly) params.set('favorites', 'true');
  try {
    const res = await fetch(`${API_BASE}/api/gallery/library?${params}`, { credentials: 'same-origin' });
    const data = await res.json();
    if (append) {
      _items = _items.concat(data.items || []);
    } else {
      _items = data.items || [];
    }
    // Cache an "empty" verdict so the next open of an empty gallery doesn't
    // flash skeleton tiles before the real "No photos yet" message.
    try {
      if (_noFilters()) {
        if (_items.length === 0) localStorage.setItem('gallery-known-empty', '1');
        else localStorage.removeItem('gallery-known-empty');
      }
    } catch (_) {}
    _total = data.total || 0;
    _folderPhotos = !_items.length ? await _folderPhotoCount() : 0;
    _renderGrid();
    _renderTags(data.tags || []);
    _renderModels(data.models || []);
    _renderStats();
    if (!append) void _sayNotices(data.notices || []);
  } catch (e) {
    console.error('Gallery fetch error:', e);
  }
}

// ---- Ablage B/D: what MyAI followed in the MyAI-Ordner (new pictures in „Bilder“, renamed, moved, changed) ----

const LIBRARY = `${API_BASE}/api/library`;
const _pause = ms => new Promise(resolve => { setTimeout(resolve, ms); });

async function _library(path, options = {}) {
  const res = await fetch(`${LIBRARY}${path}`, {
    credentials: 'same-origin',
    ...options,
    headers: options.body ? { 'Content-Type': 'application/json' } : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || 'Das hat gerade nicht geklappt.');
  return data;
}

// One note after the other; with „Rückgängig“ where it can be undone (as under a project's „Dateien“).
async function _sayNotices(notices) {
  for (const [at, notice] of notices.entries()) {
    if (at) await _pause(3500);
    if (!notice.undo) { uiModule.showToast(notice.text, 5000); continue; }
    uiModule.showUndoToast(notice.text, async () => {
      try {
        await _library('/undo', { method: 'POST', body: JSON.stringify({ token: notice.undo }) });
        await _fetchAlbums();
        await _fetchLibrary(false);
        uiModule.showToast('Rückgängig gemacht.');
      } catch (error) { uiModule.showError(error.message); }
    });
  }
}

// The „⋯“ of a picture missing in the MyAI-Ordner (the tile says „Fehlt im Ordner“): „Datei zuordnen …“ when MyAI finds the same picture there,
// „Wieder holen“ while MyAI still keeps its own copy, „Aus der Galerie entfernen“.
async function _missingMenu(button, img) {
  const where = `/missing/${encodeURIComponent(img.id)}?kind=image`;
  let found = null;
  let restorable = false;
  try {
    const answer = await _library(where);
    found = answer.found?.[0] || null;
    restorable = !!answer.restorable;
  } catch (_) { /* Ohne Antwort bleibt nur „Aus der Galerie entfernen“. */ }
  const name = (img.prompt || '').trim() || 'Dieses Foto';
  const back = async (path, body) => {
    try {
      await _library(`/missing/${encodeURIComponent(img.id)}/${path}?kind=image`, { method: 'POST', body });
      await _fetchAlbums();
      await _fetchLibrary(false);
      uiModule.showToast(`„${name}“ ist wieder da.`);
    } catch (error) { uiModule.showError(error.message); }
  };
  const choices = [];
  if (found) {
    choices.push({ label: 'Datei zuordnen …', run: async () => {
      const ok = await uiModule.styledConfirm(`Gefunden unter ${found.display}. Dieses Bild übernehmen?`,
        { title: `„${name}“ zuordnen`, confirmText: 'Übernehmen', cancelText: 'Abbrechen' });
      if (ok === true) await back('assign', JSON.stringify({ path: found.path }));
    } });
  }
  if (restorable) choices.push({ label: 'Wieder holen', run: () => back('restore') });
  choices.push({ label: 'Aus der Galerie entfernen', run: () => _removeMissing(img) });
  // Am Handy ein Blatt von unten: es verdeckt das Bild nicht, um das es geht.
  choiceMenu(button, choices, { label: button.getAttribute('aria-label'), title: `„${name}“`, sheet: true });
}

function _noFilters() {
  return !_search && !_activeTags.length && !_activeModel && !_activeAlbum && !_favoritesOnly;
}

// Laien-Klicktest G1: photos of the chosen photo folder are found under „Fotoordner“. While this tab
// has none of its own, it names them instead of „0 Fotos – Noch keine Fotos“.
let _folderPhotos = 0;
// GA2: the tab „Fotoordner“ (sentence search in the photo folders) exists where folders can be chosen or are chosen
// (on the PC); elsewhere the one field only filters the photos here. Until the answer comes, the tab stays.
let _folderSearch = true;
async function _folderPhotoCount() {
  try {
    const res = await fetch(`${API_BASE}/api/photos/status`, { credentials: 'same-origin' });
    const status = res.ok ? await res.json() : null;
    // Am Handy sucht der gekoppelte PC: „Suchen“ ist immer da.
    if (status) _setFolderSearch(/\bMyAIAndroid\b/.test(navigator.userAgent) || Boolean(status.can_choose_folders || status.folders?.length));
    return (status?.folders || []).reduce((sum, folder) => sum + (folder.missing ? 0 : folder.photos || 0), 0);
  } catch (_) {
    return 0;
  }
}

function _setFolderSearch(available) {
  _folderSearch = available;
  const tab = document.querySelector('#gallery-modal .gallery-tab[data-tab="search"]');
  if (tab) tab.hidden = !available;
  if (!available && tab?.classList.contains('active')) document.querySelector('#gallery-modal .gallery-tab[data-tab="images"]')?.click();
}

// GA2: one search field above the tabs. Typing filters the photos here by their words (under „Alben“ the albums by name);
// Enter searches with a sentence in the photo folders under „Fotoordner“ and shows the hits there.
function _activeTab() {
  return document.querySelector('#gallery-modal .gallery-tab.active')?.dataset.tab || 'images';
}

function _showSearchPlaceholder() {
  const input = document.getElementById('gallery-search');
  if (input) input.placeholder = _activeTab() === 'albums' ? 'Alben suchen' : 'Suchen, z. B. Berge im Schnee';
}

// The sentence search under „Fotoordner“, started with the words typed in the one field.
function _searchFolders(text) {
  _photoSearch().then(m => {
    m.setSearchText(text);
    const tab = document.querySelector('#gallery-modal .gallery-tab[data-tab="search"]');
    if (tab?.classList.contains('active')) m.searchNow();
    else tab?.click();
  });
}

function _folderPhotosText() {
  return `${_folderPhotos.toLocaleString('de-DE')} ${_folderPhotos === 1 ? 'Foto' : 'Fotos'} aus deinem Fotoordner`;
}

async function _fetchAlbums() {
  try {
    const res = await fetch(`${API_BASE}/api/gallery/albums`, { credentials: 'same-origin' });
    const data = await res.json();
    _albums = data.albums || [];
    _renderAlbums();
  } catch (e) { console.error('Albums fetch error:', e); }
}


// v2 review HIGH-7: return a boolean so callers can stop showing
// "Tags saved" / "Photo deleted" toasts when the server actually
// returned 4xx/5xx. The previous swallow-and-return-undefined caused
// silent UI lies on permission failures.
async function _patchImage(id, patch) {
  try {
    const r = await fetch(`${API_BASE}/api/gallery/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify(patch),
    });
    if (!r.ok) {
      console.warn('Gallery patch returned', r.status);
      return false;
    }
    return true;
  } catch (e) {
    console.error('Gallery patch error:', e);
    return false;
  }
}

async function _deleteImage(id) {
  try {
    const r = await fetch(`${API_BASE}/api/gallery/${id}`, {
      method: 'DELETE',
      credentials: 'same-origin',
    });
    if (!r.ok) {
      console.warn('Gallery delete returned', r.status);
      return false;
    }
    return true;
  } catch (e) {
    console.error('Gallery delete error:', e);
    return false;
  }
}

// A picture whose file is missing in the MyAI-Ordner leaves the gallery (on every device, so it asks first).
async function _removeMissing(img) {
  const name = (img.prompt || '').trim() || 'Dieses Foto';
  if (!await uiModule.styledConfirm(`„${name}“ aus der Galerie entfernen? Auch auf deinen anderen Geräten.`,
    { title: 'Aus der Galerie entfernen', confirmText: 'Entfernen', cancelText: 'Abbrechen', danger: true })) return;
  if (!await _deleteImage(img.id)) {
    uiModule.showError('Das Foto ließ sich gerade nicht entfernen.');
    return;
  }
  _items = _items.filter(i => i.id !== img.id);
  _total = Math.max(0, _total - 1);
  _renderGrid();
  _renderStats();
  uiModule.showToast(`„${name}“ ist nicht mehr in der Galerie.`);
}

// ---- Bulk upload with progress ----

// Accepts either File[] (uploads all into fallbackAlbumId) or
// {file, albumId}[] (per-file album targeting — used for folder drops).
async function _bulkUpload(filesOrItems, fallbackAlbumId) {
  const bar = document.getElementById('gallery-upload-bar');
  const progress = document.getElementById('gallery-upload-progress');
  const status = document.getElementById('gallery-upload-status');
  if (!bar) return;

  let items = filesOrItems.map(it =>
    it instanceof File ? { file: it, albumId: fallbackAlbumId } : it
  );
  const skipped = [];
  const supported = items.filter(({ file }) => _isMediaFile(file));
  const unsupportedCount = items.length - supported.length;
  items = supported.filter(({ file }) => file.size <= MYAI_GALLERY_MAX_BYTES);
  const oversizeCount = supported.length - items.length;
  if (unsupportedCount) skipped.push(`${unsupportedCount}× nicht unterstütztes Format (PNG, JPEG, WebP oder GIF wählen)`);
  if (oversizeCount) skipped.push(`${oversizeCount}× zu groß (max. 10 MiB je Bild)`);
  if (!items.length) {
    if (skipped.length) uiModule.showError(skipped.join(' · '));
    return;
  }

  bar.style.display = '';
  let done = 0, dupes = 0, errors = 0;
  const total = items.length;

  // Concurrency pool — N workers pulling from the queue. 4 is a reasonable
  // default for a local server: enough to overlap network + EXIF + disk
  // without flooding SQLite (which serializes writes anyway). Videos in
  // particular benefit because they're large enough to be I/O-bound.
  const CONCURRENCY = 4;
  let cursor = 0;
  async function worker() {
    while (true) {
      const idx = cursor++;
      if (idx >= items.length) return;
      const it = items[idx];
      const fd = new FormData();
      fd.append('file', it.file);
      if (it.albumId) fd.append('album_id', it.albumId);
      try {
        const res = await fetch(`${API_BASE}/api/gallery/upload`, {
          method: 'POST', body: fd, credentials: 'same-origin',
        });
        const data = await res.json();
        if (data.duplicate) dupes++;
        else if (!data.ok) errors++;
      } catch (e) { errors++; }
      done++;
      if (progress) progress.style.width = `${(done / total) * 100}%`;
      if (status) status.textContent = `${done}/${total}${dupes ? ` (${dupes} doppelt)` : ''}`;
    }
  }
  await Promise.all(Array.from({ length: Math.min(CONCURRENCY, total) }, worker));

  const msg = `${done - dupes - errors} importiert` +
    (dupes ? `, ${dupes} doppelte übersprungen` : '') +
    (errors ? `, ${errors} fehlgeschlagen` : '') +
    (skipped.length ? ` · ${skipped.join(' · ')}` : '');
  if (status) status.textContent = msg;
  uiModule.showToast(msg);
  setTimeout(() => { bar.style.display = 'none'; }, 3000);
  // Auto-switch to Recent so the just-uploaded photos are immediately
  // visible at the top (otherwise Shuffle would scatter them).
  if (done - dupes - errors > 0 && _sort !== 'recent') {
    _sort = 'recent';
    const sortSel = document.getElementById('gallery-sort');
    if (sortSel) sortSel.value = 'recent';
  }
  _fetchLibrary(false);
  _fetchAlbums();
}

// True if this File / filename should be uploaded — images and common videos.
function _isMediaFile(f) {
  const t = (f?.type || '').toLowerCase();
  const name = f?.name || '';
  return /\.(?:png|jpe?g|webp|gif)$/i.test(name) || (!name.includes('.') && t === 'image/png');
  // Some Linux file managers and older browsers leave .type blank; fall
  // back to the extension.
}

// True if a URL/filename refers to a video — used to pick <video> vs <img>.
function _isVideoUrl(url) {
  const ext = (url || '').toLowerCase().split('?')[0].split('.').pop();
  return ['mp4','mov','webm','mkv','m4v'].includes(ext);
}

// Recursively walk a webkit FileSystemEntry, returning all media Files under it.
async function _walkEntryForImages(entry) {
  if (entry.isFile) {
    return new Promise(res => {
      entry.file(
        f => res(_isMediaFile(f) ? [f] : []),
        () => res([])
      );
    });
  }
  if (!entry.isDirectory) return [];
  const reader = entry.createReader();
  const out = [];
  while (true) {
    const batch = await new Promise(res => reader.readEntries(res, () => res([])));
    if (!batch.length) break;
    const subs = await Promise.all(batch.map(_walkEntryForImages));
    subs.forEach(s => out.push(...s));
  }
  return out;
}

// Handle a native drop: split into folders (→ new/existing albums) and loose files
// (→ current album). Returns when the whole upload is complete.
async function _handleGalleryDrop(e) {
  const dtItems = [...(e.dataTransfer?.items || [])];
  const entries = dtItems
    .map(it => (typeof it.webkitGetAsEntry === 'function' ? it.webkitGetAsEntry() : null))
    .filter(Boolean);

  const uploadItems = [];
  let sawFolderEntry = false;

  for (const entry of entries) {
    if (entry.isDirectory) {
      sawFolderEntry = true;
      let album = _albums.find(a => a.name === entry.name);
      if (!album) {
        try {
          const res = await fetch(`${API_BASE}/api/gallery/albums`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'same-origin',
            body: JSON.stringify({ name: entry.name }),
          });
          const data = await res.json();
          if (data && data.id) album = { id: data.id, name: data.name || entry.name };
        } catch (err) { console.error('Failed to create album for', entry.name, err); }
      }
      if (!album) continue;
      const files = await _walkEntryForImages(entry);
      files.forEach(f => uploadItems.push({ file: f, albumId: album.id }));
    } else if (entry.isFile) {
      const f = await new Promise(res => entry.file(res, () => res(null)));
      if (f && _isMediaFile(f)) {
        uploadItems.push({ file: f, albumId: _activeAlbum });
      }
    }
  }

  // Fallback: some drag sources (Linux file managers like Thunar/Nautilus,
  // or older browsers) don't populate FileSystemEntry but DO populate
  // dataTransfer.files for loose files. Pick those up too.
  if (!uploadItems.length) {
    const files = [...(e.dataTransfer?.files || [])].filter(_isMediaFile);
    files.forEach(f => uploadItems.push({ file: f, albumId: _activeAlbum }));
  }

  if (uploadItems.length) {
    await _bulkUpload(uploadItems);
    return;
  }

  // Nothing usable — either an empty folder, an unreadable folder URI, or a
  // non-image drop. If the dataTransfer types hint at a folder/URI drop,
  // explain the limitation and point at the Upload album button.
  const types = [...(e.dataTransfer?.types || [])];
  const looksLikeFolderUri = !sawFolderEntry && (
    types.includes('text/uri-list') ||
    types.includes('text/x-moz-url') ||
    dtItems.some(it => it.kind === 'string')
  );
  if (looksLikeFolderUri) {
    uiModule.showError('Ganze Ordner kann der Browser so nicht lesen. Nimm unter „Alben“ die Kachel „Ordner hochladen“.');
  } else if (entries.length || dtItems.length) {
    uiModule.showToast('PNG, JPEG, WebP oder GIF zum Importieren auswählen.');
  }
}

// ---- Render helpers ----

function _renderStats() {
  const el = document.getElementById('gallery-stats');
  if (el) el.textContent = !_total && _folderPhotos ? _folderPhotosText() : `${_total} ${_total !== 1 ? 'Fotos' : 'Foto'}`;
}

function _renderTags(tags) {
  // The global "every tag in the gallery" chip row under the search is gone —
  // it just piled up every user-added tag with no way to remove it. Filter by
  // tapping a tag on a photo (→ a removable pill in the header) or via search.
  const container = document.getElementById('gallery-tag-chips');
  if (!container) return;
  container.innerHTML = '';
  container.style.display = 'none';
}

function _renderModels(models) {
  const sel = document.getElementById('gallery-model-filter');
  if (!sel) return;
  let html = '<option value="">Jede Herkunft</option>';
  models.forEach(m => {
    const selected = _activeModel === m ? ' selected' : '';
    html += `<option value="${_esc(m)}"${selected}>${m === 'imported' ? 'Hochgeladen' : _esc(m)}</option>`;
  });
  sel.innerHTML = html;
  // With one source there is nothing to choose.
  sel.hidden = models.length < 2 && !_activeModel;
}

function _renderAlbums() {
  const container = document.getElementById('gallery-album-chips');   // above search: active-filter indicators
  const filterC = document.getElementById('gallery-filter-chips');    // below search: All / Favorites
  if (!container && !filterC) return;
  // Below the search bar: the All / Favorites filters PLUS any active tag chips
  // (so a tag you searched/clicked sits right next to All and the heart).
  if (filterC) {
    // Order: All, then the heart, then any active tag chips (to the right of
    // both), then the active-album chip. No favorites-within-an-album view, so
    // the heart is hidden while an album is active.
    let fhtml = `<button class="gallery-chip${!_activeAlbum && !_favoritesOnly ? ' active' : ''}" data-album="">Alle</button>`;
    if (!_activeAlbum) {
      fhtml += `<button class="gallery-chip gallery-chip-fav${_favoritesOnly ? ' active' : ''}" data-fav="true" title="Favoriten">&#9829;</button>`;
    }
    _activeTags.forEach(t => {
      fhtml += `<span class="gallery-chip gallery-chip-active-album" title="Nach Stichwort gefiltert, × entfernt den Filter"><span>#${_esc(t)}</span><button class="gallery-chip-clear" data-clear-tag="${_esc(t)}" aria-label="Stichwort-Filter entfernen">&times;</button></span>`;
    });
    if (_activeAlbum) {
      const a = _albums.find(x => x.id === _activeAlbum);
      if (a) {
        fhtml += `<span class="gallery-chip gallery-chip-active-album" title="Zeigt nur dieses Album, × zeigt wieder alle"><span>${_esc(a.name)}</span><button class="gallery-chip-clear" data-clear="album" aria-label="Album-Filter entfernen">&times;</button></span>`;
      }
    }
    filterC.innerHTML = fhtml;
    filterC.querySelector('.gallery-chip[data-album=""]')?.addEventListener('click', () => {
      _favoritesOnly = false;
      _activeAlbum = null;
      _activeTags = [];
      _fetchLibrary(false);
      _renderAlbums();
    });
    filterC.querySelector('.gallery-chip-fav')?.addEventListener('click', () => {
      _favoritesOnly = !_favoritesOnly;
      _activeAlbum = null;
      _fetchLibrary(false);
      _renderAlbums();
    });
    filterC.querySelector('.gallery-chip-clear[data-clear="album"]')?.addEventListener('click', (e) => {
      e.stopPropagation();
      _activeAlbum = null;
      _fetchLibrary(false);
      _renderAlbums();
    });
    filterC.querySelectorAll('.gallery-chip-clear[data-clear-tag]').forEach(x => {
      x.addEventListener('click', (e) => {
        e.stopPropagation();
        const tag = x.dataset.clearTag;
        _activeTags = _activeTags.filter(t => t !== tag);
        _fetchLibrary(false);
        _renderAlbums();
      });
    });
  }
  // The above-search row is no longer used — all filter chips live below now.
  if (container) container.innerHTML = '';
}

// Albums tab — renders the album list as a grid of cover-thumbnailed cards.
// Clicking an album switches to the Photos tab filtered by that album.
//
// Structure mirrors the Photos tab: persistent toolbar (Select) and bulk bar built once, only the inner
// #gallery-albums-grid-wrap re-renders. The one search field above the tabs filters the albums by name (GA2).
function _renderAlbumsTab() {
  const container = document.getElementById('gallery-albums-container');
  if (!container) return;
  _ensureAlbumsToolbar(container);
  _renderAlbumsGrid();
  // Saved photo searches (photoSearch.js) sit above the Galerie albums.
  _photoSearch().then(m => m.renderAlbums(container.querySelector('#gallery-photo-albums'), _albumSearch));
}

// The photo search ("Suchen" tab, search albums) loads on first use.
function _photoSearch() {
  return import('./photoSearch.js?v=20261224v56');
}

function _filteredAlbums() {
  const q = _albumSearch.trim().toLowerCase();
  if (!q) return _albums;
  return _albums.filter(a => (a.name || '').toLowerCase().includes(q));
}

function _ensureAlbumsToolbar(container) {
  if (container.querySelector('#gallery-albums-toolbar')) return;
  container.innerHTML = `
    <div class="gallery-toolbar" id="gallery-albums-toolbar">
      <button class="gallery-select-btn gallery-toolbar-action" id="gallery-albums-select-btn" title="Mehrere auswählen" style="position:relative;top:2px;"><span style="position:relative;top:1px;">Auswählen</span></button>
    </div>
    <div class="memory-bulk-bar hidden" id="gallery-albums-bulk-bar">
      <label class="memory-bulk-check-all" style="position:relative;top:-1px;"><input type="checkbox" id="gallery-albums-bulk-all"> Alle</label>
      <span id="gallery-albums-bulk-count" style="position:relative;top:-1px;">0 ausgewählt</span>
      <button class="memory-toolbar-btn" id="gallery-albums-bulk-delete" title="Ausgewählte löschen" style="margin-left:auto;color:var(--color-error, #f44);position:relative;top:-3px;"><svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-1px;margin-right:3px;"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>Löschen</button>
      <button class="memory-toolbar-btn" id="gallery-albums-bulk-cancel" title="Abbrechen (Esc)" style="margin-left:4px;padding:3px 6px;position:relative;top:-3px;"><svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
    </div>
    <div id="gallery-photo-albums"></div>
    <div id="gallery-albums-grid-wrap"></div>
  `;

  // Wire Select + bulk bar — Cancel restores the normal click-to-open
  // behavior; Actions opens a dropdown anchored on the button.
  container.querySelector('#gallery-albums-select-btn').addEventListener('click', () => {
    _setAlbumSelectMode(!_albumSelectMode);
  });
  container.querySelector('#gallery-albums-bulk-cancel').addEventListener('click', () => {
    _setAlbumSelectMode(false);
  });
  container.querySelector('#gallery-albums-bulk-all').addEventListener('change', (e) => {
    const on = e.target.checked;
    const list = _filteredAlbums();
    if (on) list.forEach(a => _albumSelected.add(a.id));
    else _albumSelected.clear();
    _renderAlbumsGrid();
  });
  container.querySelector('#gallery-albums-bulk-delete').addEventListener('click', (e) => {
    e.stopPropagation();
    if (!_albumSelected.size) { uiModule.showToast('Wähle zuerst Alben aus'); return; }
    _bulkDeleteAlbums([..._albumSelected]);
  });
}

function _setAlbumSelectMode(on) {
  _albumSelectMode = on;
  if (!on) _albumSelected.clear();
  const container = document.getElementById('gallery-albums-container');
  container.querySelector('#gallery-albums-select-btn span').textContent = on ? 'Abbrechen' : 'Auswählen';
  container.querySelector('#gallery-albums-select-btn').classList.toggle('active', on);
  container.querySelector('#gallery-albums-bulk-bar').classList.toggle('hidden', !on);
  _renderAlbumsGrid();
}

function _updateAlbumBulkCount() {
  const container = document.getElementById('gallery-albums-container');
  if (!container) return;
  const sel = _albumSelected.size;
  const cnt = container.querySelector('#gallery-albums-bulk-count');
  if (cnt) cnt.textContent = sel + ' ausgewählt';
  const all = container.querySelector('#gallery-albums-bulk-all');
  const total = _filteredAlbums().length;
  if (all) { all.checked = total > 0 && sel === total; all.indeterminate = sel > 0 && sel < total; }
  const del = container.querySelector('#gallery-albums-bulk-delete');
  if (del) del.style.opacity = sel > 0 ? '1' : '0.5';
}

function _renderAlbumsGrid() {
  const container = document.getElementById('gallery-albums-container');
  if (!container) return;
  const wrap = container.querySelector('#gallery-albums-grid-wrap');
  if (!wrap) return;

  const albums = _filteredAlbums();
  if (!_albums.length) {
    wrap.innerHTML = `
      <div class="gallery-albums-empty">
        <p>Noch keine Alben.</p>
        <button class="gallery-select-btn" id="gallery-albums-new">+ Neues Album</button>
      </div>`;
    _wireAlbumsEvents(wrap);
    return;
  }
  if (!albums.length) {
    wrap.innerHTML = `<div class="gallery-albums-empty"><p>Kein Album passt zu „${_esc(_albumSearch)}“.</p></div>`;
    return;
  }

  let html = '<div class="gallery-albums-grid">';
  // Action tiles (New / Upload) — hidden in select mode so they don't
  // visually compete with the selection dots and can't be accidentally
  // toggled like real albums.
  if (!_albumSelectMode) {
    html += `
      <div class="gallery-album-card gallery-album-card-add" id="gallery-albums-new">
        <div class="gallery-album-cover">
          <div class="gallery-album-placeholder">+</div>
        </div>
        <div class="gallery-album-info">
          <div class="gallery-album-name">Neues Album</div>
        </div>
      </div>
      <div class="gallery-album-card gallery-album-card-add" id="gallery-albums-upload">
        <div class="gallery-album-cover">
          <div class="gallery-album-placeholder">
            <svg width="42" height="42" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
          </div>
        </div>
        <div class="gallery-album-info">
          <div class="gallery-album-name">Ordner hochladen</div>
          <div class="gallery-album-count">Wird ein neues Album</div>
        </div>
      </div>`;
  }
  albums.forEach(a => {
    // Empty albums get the placeholder icon even if cover_url is set —
    // a stale cover from before the album was emptied looks like the
    // album still has photos in it.
    const cover = (a.cover_url && a.count > 0)
      ? `<img src="${_esc(a.cover_url)}" alt="" loading="lazy" />`
      : `<div class="gallery-album-placeholder">
           <svg width="42" height="42" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/></svg>
         </div>`;
    const isSel = _albumSelected.has(a.id);
    const dot = _albumSelectMode
      ? `<span class="gallery-select-dot${isSel ? ' selected' : ''}" style="display:flex;"></span>`
      : '';
    const cls = 'gallery-album-card' + (_albumSelectMode ? ' gallery-card-selectable' : '') + (isSel ? ' selected' : '');
    html += `
      <div class="${cls}" data-album="${_esc(a.id)}">
        ${dot}
        <button class="gallery-album-menu-btn" data-album="${_esc(a.id)}" title="Optionen" aria-label="Album-Optionen"${_albumSelectMode ? ' style="display:none"' : ''}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" style="position:relative;top:2px;"><circle cx="12" cy="5" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="12" cy="19" r="2"/></svg>
        </button>
        <div class="gallery-album-menu-pop dropdown" data-album="${_esc(a.id)}" hidden>
          <div class="dropdown-item-compact" data-action="upload">
            <span class="dropdown-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg></span>
            <span>Hierher hochladen</span>
          </div>
          <div class="dropdown-item-compact" data-action="rename">
            <span class="dropdown-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/></svg></span>
            <span>Umbenennen</span>
          </div>
          <div class="dropdown-item-compact dropdown-item-danger" data-action="delete">
            <span class="dropdown-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/></svg></span>
            <span>Löschen</span>
          </div>
        </div>
        <div class="gallery-album-cover">${cover}</div>
        <div class="gallery-album-info">
          <div class="gallery-album-name">${_esc(a.name)}</div>
          <div class="gallery-album-count">${a.count} photo${a.count === 1 ? '' : 's'}</div>
        </div>
      </div>`;
  });
  html += '</div>';
  wrap.innerHTML = html;
  _updateAlbumBulkCount();
  _wireAlbumsEvents(wrap);
}

// Per-card / per-popmenu event wiring — extracted so both the empty
// state and the real grid can reuse it.
function _wireAlbumsEvents(scope) {
  const container = document.getElementById('gallery-albums-container');
  if (!container) return;

  container.querySelectorAll('.gallery-album-card[data-album]').forEach(card => {
    card.addEventListener('click', (e) => {
      // Clicks on the menu button or any pop-menu item are handled below;
      // don't navigate into the album in that case.
      if (e.target.closest('.gallery-album-menu-btn')) return;
      if (e.target.closest('.gallery-album-menu-pop')) return;
      // In select mode, clicking a card toggles its selection instead
      // of opening it. Mirrors the Photos tab's behaviour.
      if (_albumSelectMode) {
        const id = card.dataset.album;
        if (_albumSelected.has(id)) _albumSelected.delete(id);
        else _albumSelected.add(id);
        const dot = card.querySelector('.gallery-select-dot');
        if (dot) dot.classList.toggle('selected', _albumSelected.has(id));
        card.classList.toggle('selected', _albumSelected.has(id));
        _updateAlbumBulkCount();
        return;
      }
      _activeAlbum = card.dataset.album || null;
      _favoritesOnly = false;
      // Hide any open photo detail before swapping context — otherwise the
      // previously-viewed photo lingers on top when the user lands back on
      // the Photos tab.
      const _detail = document.getElementById('gallery-detail');
      if (_detail) _detail.style.display = 'none';
      _renderAlbums();
      _fetchLibrary(false);
      // Switch back to the Photos tab so they immediately see the contents.
      const modal = document.getElementById('gallery-modal');
      const photosTab = modal?.querySelector('.gallery-tab[data-tab="images"]');
      photosTab?.click();
    });
  });

  // Hover menu: toggle the per-card pop on ⋯ click, close any others.
  container.querySelectorAll('.gallery-album-menu-btn').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const id = btn.dataset.album;
      const pop = container.querySelector(`.gallery-album-menu-pop[data-album="${CSS.escape(id)}"]`);
      const wasOpen = pop && !pop.hidden;
      container.querySelectorAll('.gallery-album-menu-pop').forEach(p => { p.hidden = true; });
      if (pop && !wasOpen) {
        pop.hidden = false;
        escCloses(pop, () => { pop.hidden = true; btn.focus(); }, () => !pop.hidden);
      }
    });
  });
  // Click anywhere else closes any open pop.
  if (!container._popDismissWired) {
    document.addEventListener('click', (e) => {
      if (e.target.closest('.gallery-album-menu-btn')) return;
      if (e.target.closest('.gallery-album-menu-pop')) return;
      container.querySelectorAll('.gallery-album-menu-pop').forEach(p => { p.hidden = true; });
    });
    container._popDismissWired = true;
  }

  container.querySelectorAll('.gallery-album-menu-pop').forEach(pop => {
    const id = pop.dataset.album;
    pop.querySelector('[data-action="upload"]')?.addEventListener('click', (e) => {
      e.stopPropagation();
      pop.hidden = true;
      // Spawn an ephemeral file picker scoped to this album.
      const picker = document.createElement('input');
      picker.type = 'file';
      picker.accept = GALLERY_FILE_ACCEPT;
      picker.multiple = true;
      picker.style.display = 'none';
      picker.addEventListener('change', async () => {
        const files = [...(picker.files || [])];
        if (files.length) await _bulkUpload(files, id);
        picker.remove();
      });
      document.body.appendChild(picker);
      picker.click();
    });
    pop.querySelector('[data-action="rename"]')?.addEventListener('click', async (e) => {
      e.stopPropagation();
      pop.hidden = true;
      const album = _albums.find(a => a.id === id);
      const newName = prompt('Neuer Name für das Album:', album?.name || '');
      if (!newName || !newName.trim() || newName.trim() === album?.name) return;
      const r = await fetch(`${API_BASE}/api/gallery/albums/${id}`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin', body: JSON.stringify({ name: newName.trim() }),
      });
      if (r.ok) {
        await _fetchAlbums();
        _renderAlbumsTab();
        if (uiModule) uiModule.showToast('Album umbenannt');
      } else if (uiModule) {
        uiModule.showError('Umbenennen hat nicht geklappt');
      }
    });
    pop.querySelector('[data-action="delete"]')?.addEventListener('click', async (e) => {
      e.stopPropagation();
      pop.hidden = true;
      const album = _albums.find(a => a.id === id);
      const ok = await uiModule.styledConfirm(
        `Album „${album?.name || ''}“ löschen? Die Fotos darin bleiben in deiner Galerie.`,
        { title: 'Album löschen', confirmText: 'Löschen', cancelText: 'Abbrechen', danger: true },
      );
      if (!ok) return;
      const r = await fetch(`${API_BASE}/api/gallery/albums/${id}`, {
        method: 'DELETE', credentials: 'same-origin',
      });
      if (r.ok) {
        if (_activeAlbum === id) _activeAlbum = null;
        await _fetchAlbums();
        _renderAlbumsTab();
        _renderAlbums();
        if (uiModule) uiModule.showToast('Album gelöscht');
      } else if (uiModule) {
        uiModule.showError('Löschen hat nicht geklappt');
      }
    });
  });

  document.getElementById('gallery-albums-new')?.addEventListener('click', async () => {
    const name = (uiModule.styledPrompt
      ? await uiModule.styledPrompt('Wie soll das neue Album heißen?', { title: 'Neues Album', placeholder: 'z. B. Urlaub 2026', confirmText: 'Anlegen', cancelText: 'Abbrechen' })
      : prompt('Name des Albums:'));
    if (!name?.trim()) return;
    await fetch(`${API_BASE}/api/gallery/albums`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin', body: JSON.stringify({ name: name.trim() }),
    });
    await _fetchAlbums();
    _renderAlbumsTab();
  });

  document.getElementById('gallery-albums-upload')?.addEventListener('click', () => {
    // <input webkitdirectory> picks a folder; we create an album with the
    // folder name and upload every image inside.
    const picker = document.createElement('input');
    picker.type = 'file';
    picker.multiple = true;
    picker.webkitdirectory = true;
    picker.style.display = 'none';
    picker.addEventListener('change', async () => {
      const all = [...(picker.files || [])];
      const images = all.filter(_isMediaFile);
      picker.remove();
      if (!images.length) {
        if (uiModule) uiModule.showToast('In diesem Ordner sind keine PNG-, JPEG-, WebP- oder GIF-Bilder.');
        return;
      }
      // Derive folder name from the first file's relative path (e.g.
      // "MyTrip/photo.jpg" → "MyTrip"). Fall back to a prompt.
      const rel = images[0].webkitRelativePath || '';
      let folderName = rel.split('/')[0] || '';
      if (!folderName) {
        folderName = prompt('Name des Albums für diese Fotos:') || '';
        if (!folderName.trim()) return;
      }
      // Reuse an existing album with the same name; otherwise create one.
      let album = _albums.find(a => a.name === folderName);
      if (!album) {
        const r = await fetch(`${API_BASE}/api/gallery/albums`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          credentials: 'same-origin', body: JSON.stringify({ name: folderName }),
        });
        const data = await r.json().catch(() => ({}));
        if (data?.id) {
          album = { id: data.id, name: folderName, count: 0 };
          _albums.push(album);
        }
      }
      if (!album) {
        if (uiModule) uiModule.showError('Album konnte nicht angelegt werden');
        return;
      }
      await _bulkUpload(images, album.id);
      await _fetchAlbums();
      _renderAlbumsTab();
    });
    document.body.appendChild(picker);
    picker.click();
  });
}

async function _bulkDeleteAlbums(ids) {
  if (!ids.length) return;
  const ok = await uiModule.styledConfirm(
    `${ids.length} ${ids.length > 1 ? 'Alben' : 'Album'} löschen? Die Fotos darin bleiben in deiner Galerie.`,
    { title: 'Alben löschen', confirmText: 'Löschen', cancelText: 'Abbrechen', danger: true },
  );
  if (!ok) return;
  let failed = 0;
  for (const id of ids) {
    const r = await fetch(`${API_BASE}/api/gallery/albums/${id}`, {
      method: 'DELETE', credentials: 'same-origin',
    });
    if (!r.ok) failed++;
    else if (_activeAlbum === id) _activeAlbum = null;
  }
  if (failed) uiModule.showError(`${failed} von ${ids.length} Alben konnten nicht gelöscht werden`);
  else if (uiModule) uiModule.showToast(`${ids.length} ${ids.length > 1 ? 'Alben' : 'Album'} gelöscht`);
  _setAlbumSelectMode(false);
  await _fetchAlbums();
  _renderAlbumsTab();
  _renderAlbums();
}

// Wire the first-tile Upload affordance in the Photos grid. Opens the same
// multi-file picker the old Import button used.
function _wireUploadTile() {
  const tile = document.getElementById('gallery-upload-tile');
  if (!tile) return;
  tile.addEventListener('click', () => {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = GALLERY_FILE_ACCEPT;
    input.multiple = true;
    input.addEventListener('change', async () => {
      if (!input.files.length) return;
      await _bulkUpload([...input.files], _activeAlbum);
      return;
    });
    input.click();
  });
}

// Shimmer placeholder tiles shown while the FIRST page loads, so the grid
// doesn't pop from empty → full (re-opens keep the old photos via
// stale-while-revalidate, so skeletons only show when there's nothing yet).
function _renderSkeletons(n) {
  const grid = document.getElementById('gallery-grid');
  if (!grid) return;
  const count = Math.max(8, Math.min(n || 12, 20));
  let html = '';
  for (let i = 0; i < count; i++) html += '<div class="gallery-card gallery-card-skeleton" aria-hidden="true"></div>';
  grid.innerHTML = html;
  const lm = document.getElementById('gallery-load-more');
  if (lm) lm.style.display = 'none';
}

function _renderGrid() {
  const grid = document.getElementById('gallery-grid');
  const loadMore = document.getElementById('gallery-load-more');
  if (!grid) return;

  // First tile: always-visible "Upload" affordance. Mirrors the Upload album
  // tile in the Albums tab so the upload entry point is consistent across
  // both grids.
  const uploadTile = `
    <div class="gallery-card gallery-card-upload" id="gallery-upload-tile" title="Bilder importieren (PNG, JPEG, WebP, GIF, bis 10 MiB)">
      <div class="gallery-card-upload-inner">
        <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
        <div class="gallery-card-upload-label">Hochladen</div>
      </div>
    </div>`;

  // O1 G4: without photos of its own the tab shows no search of its own; the one under „Fotoordner“ is it.
  document.getElementById('gallery-modal')?.toggleAttribute('data-no-own-photos', _items.length === 0 && _noFilters());
  // O1 G4: one photo search. Found nothing here: the same words in the photo folders, one click away.
  if (_items.length === 0 && _folderPhotos && !_noFilters()) {
    grid.innerHTML = `<div class="gallery-empty gallery-empty-folder"><p>Hier nichts gefunden.</p>
      ${_search ? `<button type="button" class="gallery-open-search">„${_esc(_search)}“ in deinen Fotoordnern suchen</button>` : ''}</div>`;
    grid.querySelector('.gallery-open-search')?.addEventListener('click', () => _searchFolders(_search));
    if (loadMore) loadMore.style.display = 'none';
    return;
  }
  if (_items.length === 0 && _folderPhotos) {
    grid.innerHTML = uploadTile + `<div class="gallery-empty gallery-empty-folder"><p>${_folderPhotosText()} – unter „Fotoordner“.</p>
      <button type="button" class="gallery-open-search">Fotos ansehen</button></div>`;
    grid.querySelector('.gallery-open-search').addEventListener('click', () => document.querySelector('#gallery-modal .gallery-tab[data-tab="search"]')?.click());
    _wireUploadTile();
    if (loadMore) loadMore.style.display = 'none';
    return;
  }
  if (_items.length === 0) {
    // GA2: the empty Galerie says once what the field above does (short enough for four lines at 390 px).
    grid.innerHTML = _noFilters()
      ? emptyHtml({ icon: '▣', title: 'Noch keine Fotos', action: 'Fotos hochladen', attrs: 'id="gallery-upload-tile"',
        text: _folderSearch ? 'Lade Fotos hoch – oder such oben, mit Enter auch in deinen Fotoordnern.' : 'Lade Fotos hoch oder zieh Bilder hierher.' })
      : uploadTile + '<div class="gallery-empty">Hier nichts gefunden.</div>';
    _wireUploadTile();
    if (loadMore) loadMore.style.display = 'none';
    return;
  }

  let html = uploadTile;
  _items.forEach(img => {
    const date = img.taken_at
      ? new Date(img.taken_at).toLocaleDateString('de-DE')
      : (img.created_at ? new Date(img.created_at).toLocaleDateString('de-DE') : '');
    // Card label: prefer the prompt (which doubles as the user-editable
    // name for uploaded photos). Fall back to a cleaned filename so
    // imported photos with empty prompts still show something useful
    // instead of a blank row.
    const fallbackName = (img.filename || '')
      .replace(/^\d{4,}[_-]/, '')   // drop date-prefix on uploads
      .replace(/\.[^.]+$/, '')       // drop extension
      .replace(/[_-]+/g, ' ')
      .trim();
    const labelText = (img.caption || '').trim() || (img.prompt || '').trim() || fallbackName || 'Foto';
    const promptPreview = labelText.length > 60 ? labelText.substring(0, 58) + '...' : labelText;
    const favCls = img.favorite ? ' gallery-fav-active' : '';
    if (img.missing) {
      // Ablage: the picture's file is gone from the MyAI-Ordner (deleted or moved out of it there). MyAI never
      // deletes it for that; the ⋯ takes it out of the gallery.
      html += `
      <div class="gallery-card gallery-card-missing" data-id="${_esc(img.id)}" data-missing="">
        <div class="gallery-card-missing-box" role="status">
          <svg class="gallery-card-missing-icon" width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="1.6"/><path d="M21 16l-5-5-6 6"/><path d="M3 3l18 18"/></svg>
          <span>Fehlt im Ordner</span>
        </div>
        <button type="button" class="gallery-missing-more" data-id="${_esc(img.id)}" aria-haspopup="menu"
          aria-label="Mehr zu „${_esc(labelText)}“"><span aria-hidden="true">&#8943;</span></button>
        <div class="gallery-card-info">
          <div class="gallery-card-prompt">${_esc(promptPreview)}</div>
          <div class="gallery-card-meta"><span class="gallery-card-date">${date}</span></div>
        </div>
      </div>`;
      return;
    }
    html += `
      <div class="gallery-card" data-id="${_esc(img.id)}">
        <span class="gallery-select-dot" style="display:none;"></span>
        <button class="gallery-fav-btn${favCls}" data-id="${_esc(img.id)}" title="Favorit">&#9829;</button>
        ${_galleryDownloadControl(img.url, `class="gallery-dl-btn" data-id="${_esc(img.id)}" data-url="${_esc(img.url)}" data-filename="${_esc(img.filename || '')}" title="Herunterladen" aria-label="Herunterladen"`,
          '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>')}
        ${_isVideoUrl(img.url)
          ? `<video src="${_esc(img.url)}" preload="metadata" muted playsinline></video>
             <span class="gallery-card-play" aria-hidden="true">
               <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>
             </span>`
          : `<img src="${_esc(img.url)}" alt="${_esc(img.prompt)}" loading="lazy" />`}
        <div class="gallery-card-info">
          <div class="gallery-card-prompt">${_esc(promptPreview)}</div>
          <div class="gallery-card-meta">
            ${img.model && img.model !== 'imported' ? `<span class="gallery-card-model">${_esc(img.model)}</span>` : ''}
            <span class="gallery-card-date">${date}</span>
          </div>
        </div>
      </div>`;
  });
  grid.innerHTML = html;
  _wireUploadTile();

  // Domino-in cascade the first render after opening (not on filter/sort/
  // load-more re-renders) — mirrors the document library.
  if (!_galleryCascaded) {
    _galleryCascaded = true;
    grid.classList.add('gallery-just-opened');
    setTimeout(() => grid.classList.remove('gallery-just-opened'), 900);
  }

  if (loadMore) {
    loadMore.style.display = _items.length < _total ? 'block' : 'none';
  }

  grid.querySelectorAll('.gallery-missing-more').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const img = _items.find(i => i.id === btn.dataset.id);
      if (img) void _missingMenu(btn, img);
    });
  });

  // Card click → detail (skip the upload tile, it has its own handler)
  grid.querySelectorAll('.gallery-card[data-id]:not([data-missing])').forEach(card => {
    card.addEventListener('click', (e) => {
      if (e.target.closest('.gallery-fav-btn')) return;
      if (e.target.closest('.gallery-dl-btn')) return;
      const selectBtn = document.getElementById('gallery-select-btn');
      if (selectBtn && selectBtn.classList.contains('active')) return;
      const img = _items.find(i => i.id === card.dataset.id);
      if (img) _openDetail(img);
    });
  });

  // Download buttons
  grid.querySelectorAll('.gallery-dl-btn').forEach(btn => {
    btn.addEventListener('click', async (e) => {
      e.stopPropagation();
      if (btn.matches('a')) return;
      const url = btn.dataset.url;
      const filename = btn.dataset.filename || `image-${btn.dataset.id}.png`;
      _downloadImage(url, filename);
      return;
    });
  });

  // Favorite buttons
  grid.querySelectorAll('.gallery-fav-btn').forEach(btn => {
    btn.addEventListener('click', async (e) => {
      e.stopPropagation();
      const id = btn.dataset.id;
      const res = await fetch(`${API_BASE}/api/gallery/${id}/favorite`, {
        method: 'POST', credentials: 'same-origin',
      });
      const data = await res.json();
      if (data.ok) {
        btn.classList.toggle('gallery-fav-active', data.favorite);
        const item = _items.find(i => i.id === id);
        if (item) item.favorite = data.favorite;
      }
    });
  });
}

// ---- Detail overlay ----

function _galleryDownloadControl(url, attributes, content) {
  const name = NATIVE_MYAI_GALLERY && /^\/api\/generated-image\/([a-z0-9][a-z0-9._-]{0,122}\.(?:png|jpe?g|gif|webp))$/i.exec(url)?.[1];
  if (name) return `<a ${attributes} href="/myai/android/gallery-save/${name}">${content}</a>`;
  return `<button type="button" ${attributes}>${content}</button>`;
}

function _downloadImage(url, filename) {
  saveUrl(url, filename).catch(() => {});
}

function _openDetail(img) {
  const detail = document.getElementById('gallery-detail');
  if (!detail) return;
  // Drop any face-overlay resize listener from the previous photo
  // before the new render attaches its own.

  const _dateSrc = img.taken_at || img.created_at || null;
  const _dateObj = _dateSrc ? new Date(_dateSrc) : null;
  const _relAgo = (d) => {
    if (!d || isNaN(d.getTime())) return '';
    const secs = (Date.now() - d.getTime()) / 1000;
    if (secs < 0) return '';
    if (secs < 60) return 'gerade eben';
    if (secs < 3600) { const m = Math.floor(secs / 60); return `vor ${m} ${m !== 1 ? 'Minuten' : 'Minute'}`; }
    if (secs < 86400) { const h = Math.floor(secs / 3600); return `vor ${h} ${h !== 1 ? 'Stunden' : 'Stunde'}`; }
    if (secs < 86400 * 7) { const d2 = Math.floor(secs / 86400); return `vor ${d2} ${d2 !== 1 ? 'Tagen' : 'Tag'}`; }
    if (secs < 86400 * 30) { const w = Math.floor(secs / (86400 * 7)); return `vor ${w} ${w !== 1 ? 'Wochen' : 'Woche'}`; }
    if (secs < 86400 * 365) { const mo = Math.floor(secs / (86400 * 30)); return `vor ${mo} ${mo !== 1 ? 'Monaten' : 'Monat'}`; }
    const y = Math.floor(secs / (86400 * 365));
    return `vor ${y} ${y !== 1 ? 'Jahren' : 'Jahr'}`;
  };
  const date = _dateObj
    ? `${_dateObj.toLocaleString('de-DE')}<span class="gallery-date-rel"> (${_relAgo(_dateObj)})</span>`
    : 'Unbekannt';
  const userTags = img.user_tags || img.tags || '';
  const dims = img.width && img.height ? `${img.width} × ${img.height}` : (img.size || 'Unbekannt');
  const fileSize = img.file_size ? _humanSize(img.file_size) : '';
  // "Edited" row: only show when updated_at is meaningfully later than
  // created_at (>10s). Every photo bumps updated_at on insert via the
  // ORM timestamp mixin, so the gap filters out the trivial case.
  let editedHtml = '';
  if (img.updated_at && img.created_at) {
    const u = new Date(img.updated_at);
    const c = new Date(img.created_at);
    if (!isNaN(u) && !isNaN(c) && (u.getTime() - c.getTime() > 10000)) {
      editedHtml = `<div class="gallery-detail-section"><label>Bearbeitet</label><div>${u.toLocaleString('de-DE')}<span class="gallery-date-rel"> (${_relAgo(u)})</span></div></div>`;
    }
  }

  detail.innerHTML = `
    <div class="gallery-detail-header">
      <button class="gallery-detail-back" id="gallery-detail-back">&larr; Zurück</button>
      <div style="flex:1"></div>
      ${img.session_id ? `<button class="gallery-detail-back" id="gallery-chat-photo-btn" title="${img.session_id ? 'Chat öffnen, aus dem das Foto stammt' : 'Neuen Chat mit diesem Foto beginnen'}" aria-label="${img.session_id ? 'Chat öffnen, aus dem das Foto stammt' : 'Über das Foto sprechen'}" style="display:inline-flex;align-items:center;gap:4px;">
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a4 4 0 0 1-4 4H8l-5 3V7a4 4 0 0 1 4-4h10a4 4 0 0 1 4 4z"/></svg>
        ${img.session_id ? 'Chat öffnen' : 'Darüber sprechen'}
      </button>` : ''}
      <button class="gallery-detail-back gallery-detail-fav-header${img.favorite ? ' active' : ''}" id="gallery-detail-fav-header" title="${img.favorite ? 'Kein Favorit mehr' : 'Als Favorit merken'}" aria-label="Favorit" aria-pressed="${img.favorite ? 'true' : 'false'}" style="display:inline-flex;align-items:center;justify-content:center;padding:4px 8px;">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="${img.favorite ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"/></svg>
      </button>
      <div class="gallery-detail-menu-wrap">
        <button class="gallery-detail-action gallery-detail-menu-btn" id="gallery-detail-menu-btn" title="Aktionen" aria-label="Aktionen für dieses Foto">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="12" cy="19" r="2"/></svg>
        </button>
        <div class="gallery-detail-menu dropdown" id="gallery-detail-menu" hidden>
          <button class="dropdown-item-compact" id="gallery-fav-detail">
            <span class="dropdown-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="${img.favorite ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"/></svg></span>
            ${img.favorite ? 'Favorit' : 'Als Favorit merken'}
          </button>
          ${_galleryDownloadControl(img.url, 'class="dropdown-item-compact" id="gallery-download-btn"', `
            <span class="dropdown-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg></span>
            Herunterladen
          `)}
          ${img.album_id ? `<button class="dropdown-item-compact" id="gallery-set-cover-btn">
            <span class="dropdown-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg></span>
            Als Albumbild nehmen
          </button>` : ''}
          <button class="dropdown-item-compact dropdown-item-danger" id="gallery-delete-btn">
            <span class="dropdown-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/></svg></span>
            Löschen
          </button>
        </div>
      </div>
    </div>
    <div class="gallery-detail-body">
      <div class="gallery-detail-image" id="gallery-detail-image-wrap" style="position:relative">
        <button class="gallery-detail-nav gallery-detail-nav-prev" id="gallery-detail-prev" title="Vorheriges (←)" aria-label="Vorheriges Foto">
          <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"/></svg>
        </button>
        <div class="gallery-detail-img-frame">
          ${_isVideoUrl(img.url)
            ? `<video id="gallery-detail-img" src="${_esc(img.url)}" controls preload="metadata" playsinline></video>`
            : `<img id="gallery-detail-img" src="${_esc(img.url)}" alt="${_esc(img.prompt)}" />`}
          <div id="gallery-detail-face-overlay" style="position:absolute;top:0;left:0;width:100%;height:100%;pointer-events:none"></div>
        </div>
        <button class="gallery-detail-nav gallery-detail-nav-next" id="gallery-detail-next" title="Nächstes (→)" aria-label="Nächstes Foto">
          <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>
        </button>
      </div>
      <div class="gallery-detail-sidebar">
        <div class="gallery-detail-section">
          <label>Name</label>
          <div class="gallery-name-wrap">
            <input type="text" class="gallery-detail-name-input" id="gallery-detail-name-input"
              value="${_esc(img.prompt || '')}" placeholder="Ohne Namen (Enter speichert)" />
            <svg class="gallery-name-enter" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 10 4 15 9 20"/><path d="M20 4v7a4 4 0 0 1-4 4H4"/></svg>
          </div>
        </div>
        ${img.caption ? `<div class="gallery-detail-section"><label>Erkannter Text</label><div class="gallery-detail-prompt">${_esc(img.caption)}</div></div>` : ''}
        ${img.prompt && img.model !== 'imported' ? `<div class="gallery-detail-section"><label>Beschreibung</label><div class="gallery-detail-prompt">${_esc(img.prompt)}</div></div>` : ''}
        <div id="gallery-detail-extras"></div>
        <div class="gallery-detail-section gallery-detail-section-date">
          <label>Datum</label>
          <div>${date}</div>
        </div>
        ${editedHtml}
        <div class="gallery-detail-section">
          <label>Größe</label>
          <div>${dims}${fileSize ? ` (${fileSize})` : ''}</div>
        </div>
        ${img.camera ? `<div class="gallery-detail-section"><label>Kamera</label><div>${_esc(img.camera)}</div></div>` : ''}
        ${img.gps ? `<div class="gallery-detail-section"><label>Ort</label><div>${img.gps.lat}, ${img.gps.lng}</div></div>` : ''}
        ${img.model ? `<div class="gallery-detail-section"><label>Quelle</label><div>${img.model === 'imported' ? 'Hochgeladen' : _esc(img.model)}</div></div>` : ''}
        ${img.session_name ? `<div class="gallery-detail-section"><label>Chat</label><div>${_esc(img.session_name)}</div></div>` : ''}
        <div class="gallery-detail-section">
          <label>Stichwörter</label>
          <div class="gallery-ai-tags" id="gallery-user-tag-chips">${userTags.split(',').map(t => t.trim()).filter(Boolean).map(t => `<button class="gallery-ai-chip gallery-user-chip" data-tag-filter="${_esc(t)}" title="Alle Fotos mit „${_esc(t)}“ zeigen">${_esc(t)}<span class="gallery-tag-x" title="Stichwort entfernen" aria-label="Stichwort entfernen">×</span></button>`).join('')}</div>
          <div class="gallery-tag-input-wrap">
            <input type="text" class="gallery-tag-input" id="gallery-tag-input"
              value="" placeholder="Stichwort hinzufügen" title="Stichwort eingeben und Enter drücken" />
            <span class="gallery-tag-enter-hint" aria-hidden="true">↵</span>
          </div>
        </div>
        <div class="gallery-detail-section">
          <label>Album</label>
          <select id="gallery-detail-album" class="gallery-tag-input" style="padding:4px 6px;">
            <option value="">Kein Album</option>
            ${_albums.map(a => `<option value="${a.id}" ${img.album_id === a.id ? 'selected' : ''}>${_esc(a.name)}</option>`).join('')}
          </select>
        </div>
        <div class="gallery-detail-section" id="gallery-detail-people-section" style="display:none">
          <label>Personen auf diesem Foto</label>
          <div id="gallery-detail-people-list" class="gallery-detail-people"></div>
        </div>
      </div>
    </div>
  `;
  detail.style.display = 'flex';
  // Escape does what „Zurück“ does: the photo closes, the gallery stays.
  escCloses(detail, () => document.getElementById('gallery-detail-back')?.click());

  if (!_isVideoUrl(img.url)) {
    void showPhotoText(document.getElementById('gallery-detail-extras'), findSha(img), {
      skip: img.caption || '',
      captionTitle: img.prompt && img.model !== 'imported' ? 'Automatische Beschreibung' : 'Beschreibung',
    });
  }

  document.getElementById('gallery-detail-back').addEventListener('click', () => {
    detail.style.display = 'none';
  });

  document.getElementById('gallery-chat-photo-btn')?.addEventListener('click', async () => {
    if (img.session_id) {
      closeGallery();
      try {
        await sessionModule.selectSession(img.session_id);
      } catch (e) {
        console.error('Open source chat failed:', e);
        uiModule.showError && uiModule.showError('Der Chat konnte nicht geöffnet werden');
      }
      return;
    }

    try {
      const dcRes = await fetch('/api/default-chat', { credentials: 'same-origin' });
      const dc = await dcRes.json();
      if (!dc?.endpoint_url || !dc?.model) {
        uiModule.showError && uiModule.showError('Richte zuerst ein Chatmodell ein');
        return;
      }
      sessionModule.createDirectChat(dc.endpoint_url, dc.model, dc.endpoint_id);
      closeGallery();
      const res = await fetch(img.url, { credentials: 'same-origin' });
      if (!res.ok) throw new Error('image fetch ' + res.status);
      const blob = await res.blob();
      const name = img.filename || 'gallery-photo.jpg';
      const file = new File([blob], name, { type: blob.type || 'image/jpeg' });
      fileHandlerModule.addFiles([file]);
      const input = document.getElementById('message');
      if (input) {
        input.value = 'Lass uns über dieses Foto sprechen.';
        input.dispatchEvent(new Event('input'));
        input.focus();
      }
    } catch (e) {
      console.error('Discuss photo failed:', e);
      uiModule.showError && uiModule.showError('Der Chat mit dem Foto konnte nicht starten');
    }
  });

  // Clickable tag chips — both AI Tags and User Tags. Clicking a chip
  // closes the detail, sets the tag filter on the main grid, and
  // re-fetches so the user sees other photos with that tag.
  // Remove a user tag from this photo (the × on a tag chip).
  const _removeUserTag = async (tag, chip) => {
    const existing = (img.user_tags || img.tags || '').split(',').map(t => t.trim()).filter(Boolean);
    const remaining = existing.filter(e => e.toLowerCase() !== String(tag).toLowerCase());
    const cleaned = remaining.join(', ');
    const ok = await _patchImage(img.id, { tags: cleaned });
    if (!ok) { if (uiModule) uiModule.showError('Stichwort konnte nicht entfernt werden'); return; }
    img.tags = cleaned;
    img.user_tags = cleaned;
    chip.remove();
  };
  detail.querySelectorAll('[data-tag-filter]').forEach(chip => {
    chip.addEventListener('click', (e) => {
      e.stopPropagation();
      // × removes the tag (user chips only) instead of filtering.
      if (e.target.closest('.gallery-tag-x')) { _removeUserTag(chip.dataset.tagFilter, chip); return; }
      const tag = chip.dataset.tagFilter;
      if (!tag) return;
      if (!_activeTags.includes(tag)) _activeTags.push(tag);
      _activeAlbum = null;
      _favoritesOnly = false;
      detail.style.display = 'none';
      // Ensure we're looking at the Photos tab.
      const photosTab = document.querySelector('#gallery-modal .gallery-tab[data-tab="images"]');
      photosTab?.click();
      _fetchLibrary(false);
      _renderAlbums();
    });
  });

  // Overflow menu — single ⋮ button on the right that hosts all the action
  // items. Clicking any item closes the menu (per-item handlers also fire).
  const menuBtn = document.getElementById('gallery-detail-menu-btn');
  const menu = document.getElementById('gallery-detail-menu');
  if (menuBtn && menu) {
    // `.dropdown { display:none }` isn't tied to [hidden] — set inline display.
    const _setMenu = (show) => {
      menu.hidden = !show;
      menu.style.display = show ? 'block' : 'none';
      if (show) escCloses(menu, () => { _setMenu(false); menuBtn.focus(); }, () => !menu.hidden);
      else menu._escRelease?.();
    };
    _setMenu(false);
    menuBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      _setMenu(menu.hidden);
    });
    menu.addEventListener('click', () => { _setMenu(false); });
    // Click outside closes the menu.
    document.addEventListener('click', (e) => {
      if (!menu.hidden && !menu.contains(e.target) && e.target !== menuBtn) _setMenu(false);
    });
  }

  const _toggleDetailFavorite = async () => {
    const res = await fetch(`${API_BASE}/api/gallery/${img.id}/favorite`, {
      method: 'POST', credentials: 'same-origin',
    });
    const data = await res.json();
    if (!data.ok) return;
    img.favorite = data.favorite;
    const menuItem = document.getElementById('gallery-fav-detail');
    if (menuItem) menuItem.innerHTML = data.favorite ? '&#9829; Favorit' : '&#9825; Als Favorit merken';
    const headerBtn = document.getElementById('gallery-detail-fav-header');
    if (headerBtn) {
      headerBtn.setAttribute('aria-pressed', data.favorite ? 'true' : 'false');
      headerBtn.setAttribute('title', data.favorite ? 'Kein Favorit mehr' : 'Als Favorit merken');
      const svg = headerBtn.querySelector('svg');
      if (svg) svg.setAttribute('fill', data.favorite ? 'currentColor' : 'none');
    }
  };
  document.getElementById('gallery-fav-detail').addEventListener('click', _toggleDetailFavorite);
  document.getElementById('gallery-detail-fav-header')?.addEventListener('click', _toggleDetailFavorite);

  document.getElementById('gallery-download-btn').addEventListener('click', async event => {
    if (event.currentTarget.matches('a')) return;
    _downloadImage(img.url, img.filename || `image-${img.id}.png`);
    return;
  });

  // Whirlpool while the (newly opened/navigated) image loads — cached images
  // report `complete` immediately, so no spinner flash for those.
  const _imgEl = document.getElementById('gallery-detail-img');
  const _frame = detail.querySelector('.gallery-detail-img-frame');
  if (_imgEl && _frame && _imgEl.tagName === 'IMG' && !_imgEl.complete) {
    const ld = document.createElement('div');
    ld.style.cssText = 'position:absolute;inset:0;display:flex;align-items:center;justify-content:center;background:color-mix(in srgb, var(--bg) 40%, transparent);z-index:4;pointer-events:none;border-radius:var(--radius-m);';
    let _sp = null;
    try { _sp = spinnerModule.createWhirlpool(34); _sp.element.style.cssText = 'width:34px;height:34px;margin:0;'; ld.appendChild(_sp.element); } catch (_) {}
    _frame.appendChild(ld);
    const _done = () => { try { _sp?.destroy?.(); } catch {} ld.remove(); };
    _imgEl.addEventListener('load', _done, { once: true });
    _imgEl.addEventListener('error', _done, { once: true });
  }

  // Prev/Next navigation
  const curIdx = _items.findIndex(i => i.id === img.id);
  const prevBtn = document.getElementById('gallery-detail-prev');
  const nextBtn = document.getElementById('gallery-detail-next');
  if (curIdx <= 0) prevBtn.classList.add('gallery-detail-nav-disabled');
  if (curIdx < 0 || curIdx >= _items.length - 1) nextBtn.classList.add('gallery-detail-nav-disabled');

  prevBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    if (curIdx > 0) _openDetail(_items[curIdx - 1]);
  });
  nextBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    if (curIdx >= 0 && curIdx < _items.length - 1) _openDetail(_items[curIdx + 1]);
  });

  // Mobile swipe — horizontal one-finger swipe across the image wrap moves
  // between photos. Skips multi-touch (pinch-zoom) and lets the video
  // controls handle their own touches.
  const wrap = document.getElementById('gallery-detail-image-wrap');
  if (wrap) {
    let sx = 0, sy = 0, st = 0, tracking = false;
    wrap.addEventListener('touchstart', (e) => {
      if (e.touches.length !== 1) { tracking = false; return; }
      if (e.target.closest('video, button')) { tracking = false; return; }
      const t = e.touches[0];
      sx = t.clientX; sy = t.clientY; st = Date.now();
      tracking = true;
    }, { passive: true });
    wrap.addEventListener('touchend', (e) => {
      if (!tracking) return;
      tracking = false;
      const t = e.changedTouches[0];
      const dx = t.clientX - sx;
      const dy = t.clientY - sy;
      const dt = Date.now() - st;
      // Horizontal flick: > 40px, dominantly horizontal, under 800ms.
      if (dt > 800) return;
      if (Math.abs(dx) < 40) return;
      if (Math.abs(dx) < Math.abs(dy) * 1.2) return;
      if (dx < 0 && curIdx < _items.length - 1) _openDetail(_items[curIdx + 1]);
      else if (dx > 0 && curIdx > 0) _openDetail(_items[curIdx - 1]);
    }, { passive: true });
  }


  // Set as album cover — only present if the photo is currently in an album.
  document.getElementById('gallery-set-cover-btn')?.addEventListener('click', async () => {
    if (!img.album_id) return;
    try {
      const r = await fetch(`${API_BASE}/api/gallery/albums/${img.album_id}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ cover_id: img.id }),
      });
      if (r.ok) {
        uiModule.showToast('Albumbild geändert');
        await _fetchAlbums();
      } else {
        uiModule.showError('Albumbild konnte nicht geändert werden');
      }
    } catch (e) {
      uiModule.showError('Albumbild konnte nicht geändert werden');
    }
  });

  document.getElementById('gallery-delete-btn').addEventListener('click', async () => {
    if (!await uiModule.styledConfirm('Dieses Foto löschen? Das lässt sich nicht rückgängig machen.', { title: 'Foto löschen', confirmText: 'Löschen', cancelText: 'Abbrechen', danger: true })) return;
    const ok = await _deleteImage(img.id);
    if (!ok) {
      uiModule.showError('Foto konnte nicht gelöscht werden');
      return;
    }
    detail.style.display = 'none';
    _items = _items.filter(i => i.id !== img.id);
    _total = Math.max(0, _total - 1);
    _renderGrid();
    _renderStats();
    if (uiModule) uiModule.showToast('Foto gelöscht');
  });

  // Tag input — Enter saves; also strips a leading '#' from each tag so
  // typing "#person, #beach" stores as "person, beach".
  // Rename input — saves to the prompt column on Enter/blur via the
  // dedicated rename endpoint.
  const _nameInput = document.getElementById('gallery-detail-name-input');
  if (_nameInput) {
    const _saveName = async () => {
      const newName = _nameInput.value.trim();
      if (newName === (img.prompt || '')) return;
      try {
        const r = await fetch(`${API_BASE}/api/gallery/${img.id}/rename`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'same-origin',
          body: JSON.stringify({ name: newName }),
        });
        if (!r.ok) throw new Error('Hat nicht geklappt');
        img.prompt = newName;
        if (uiModule) uiModule.showToast('Umbenannt');
        window.dispatchEvent(new CustomEvent('gallery-refresh'));
      } catch {
        if (uiModule) uiModule.showError('Umbenennen hat nicht geklappt');
      }
    };
    _nameInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); _saveName(); _nameInput.blur(); }
    });
    _nameInput.addEventListener('blur', _saveName);
  }
  const _tagInput = document.getElementById('gallery-tag-input');
  if (_tagInput) {
    // Wire a tag chip's click-to-filter (same behavior as the chips rendered at
    // open) so chips we add live still work.
    const _wireTagChip = (chip) => {
      chip.addEventListener('click', (e) => {
        e.stopPropagation();
        if (e.target.closest('.gallery-tag-x')) { _removeUserTag(chip.dataset.tagFilter, chip); return; }
        const tag = chip.dataset.tagFilter;
        if (!tag) return;
        if (!_activeTags.includes(tag)) _activeTags.push(tag);
        _activeAlbum = null;
        _favoritesOnly = false;
        detail.style.display = 'none';
        document.querySelector('#gallery-modal .gallery-tab[data-tab="images"]')?.click();
        _fetchLibrary(false);
        _renderAlbums();
      });
    };
    // The input is an ADD field: type a tag, press Enter → it's appended to the
    // photo's tags, the field clears, and a chip appears immediately. No re-render.
    const _addTags = async () => {
      const newTags = _tagInput.value.split(',').map(t => t.trim().replace(/^#+/, '').trim()).filter(Boolean);
      _tagInput.value = '';
      if (!newTags.length) return;
      const existing = (img.user_tags || img.tags || '').split(',').map(t => t.trim()).filter(Boolean);
      const merged = existing.slice();
      const added = [];
      for (const t of newTags) {
        if (!merged.some(e => e.toLowerCase() === t.toLowerCase())) { merged.push(t); added.push(t); }
      }
      if (!added.length) return;
      const cleaned = merged.join(', ');
      const ok = await _patchImage(img.id, { tags: cleaned });
      if (!ok) { if (uiModule) uiModule.showError('Stichwörter konnten nicht gespeichert werden'); return; }
      img.tags = cleaned;
      img.user_tags = cleaned;
      const chips = document.getElementById('gallery-user-tag-chips');
      if (chips) {
        added.forEach(t => {
          const b = document.createElement('button');
          b.className = 'gallery-ai-chip gallery-user-chip';
          b.dataset.tagFilter = t;
          b.title = `Filter to photos tagged “${t}”`;
          b.textContent = t;
          const x = document.createElement('span');
          x.className = 'gallery-tag-x';
          x.title = 'Stichwort entfernen';
          x.setAttribute('aria-label', 'Stichwort entfernen');
          x.textContent = '×';
          b.appendChild(x);
          chips.appendChild(b);
          _wireTagChip(b);
        });
      }
    };
    _tagInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); _addTags(); }
    });
    // Tap-away on mobile still adds whatever's typed.
    _tagInput.addEventListener('blur', () => { if (_tagInput.value.trim()) _addTags(); });
  }

  document.getElementById('gallery-detail-album').addEventListener('change', async (e) => {
    const albumId = e.target.value;
    const ok = await _patchImage(img.id, { album_id: albumId || '' });
    if (!ok) { uiModule.showError('Album konnte nicht geändert werden'); return; }
    img.album_id = albumId || null;
    uiModule.showToast(albumId ? 'Zum Album hinzugefügt' : 'Aus dem Album entfernt');
  });
}


function _makeGalleryDraggable(content) {
  if (!content) return;
  const header = content.querySelector('.modal-header');
  if (!header) return;
  const modal = content.closest('.modal') || content;
  makeWindowDraggable(modal, { content, header });
}

// ---- Open / Close ----

import * as Modals from './modalManager.js?v=20261210v10';

export function openGallery() {
  if (_open) return;
  _open = true;
  _galleryCascaded = false;   // replay the domino-in cascade on each open
  let _freshChatUpload = false;
  try {
    const ts = Number(localStorage.getItem('gallery-fresh-chat-upload') || '0');
    _freshChatUpload = ts > 0 && Date.now() - ts < 5 * 60 * 1000;
    if (_freshChatUpload) localStorage.removeItem('gallery-fresh-chat-upload');
  } catch (_) {}
  if (_freshChatUpload) _sort = 'recent';
  // State is preserved across close/reopen — filters, album, sort, items,
  // albums, people — so reopening the gallery feels instant. Use the search
  // input or "All" chip to clear the active filter.
  // Exception: when sort is shuffle, regenerate the seed every open so the
  // user gets a fresh order each visit (the whole point of shuffle). Also
  // CLEAR the cached items so the user doesn't see the stale random order
  // flash up and then swap to the new order when the fetch resolves —
  // skeletons during the brief refetch read as intentional, the swap doesn't.
  if (_sort === 'shuffle') {
    _shuffleSeed = Math.floor(Math.random() * 2 ** 31);
    _items = [];
  }

  // Eine Galerie, die nach dem Schließen noch ausblendet (bis zu 250 ms), geht jetzt: sonst gäbe es #gallery-modal
  // zweimal, und wer sie über die Kennung sucht (Fenster neben dem Chat, ModalManager), fände die alte, verborgene.
  document.getElementById('gallery-modal')?.remove();
  const modal = document.createElement('div');
  modal.className = 'modal';
  modal.id = 'gallery-modal';
  modal.innerHTML = `
    <div class="modal-content gallery-modal-content">
      <div class="modal-header">
        <h4><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:6px"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/></svg>Galerie <span id="gallery-stats" class="memory-count" style="font-size:0.6em;opacity:0.6;font-weight:normal;margin-left:8px"></span></h4>
        <button class="modal-close" id="gallery-close" aria-label="Galerie schließen">&times;</button>
      </div>
      <div class="gallery-top-search">
        <input type="search" class="gallery-search" id="gallery-search" maxlength="300" enterkeyhint="search" autocomplete="off"
               placeholder="Suchen, z. B. Berge im Schnee" aria-label="Fotos suchen" />
      </div>
      <div class="gallery-tabs">
        <button class="gallery-tab active" data-tab="images">
          <span class="gallery-tab-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/></svg></span>
          <span class="gallery-tab-label">Fotos</span>
        </button>
        <button class="gallery-tab" data-tab="search"${_folderSearch ? '' : ' hidden'}>
          <span class="gallery-tab-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg></span>
          <span class="gallery-tab-label">Fotoordner</span>
        </button>
        <button class="gallery-tab" data-tab="albums">
          <span class="gallery-tab-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/></svg></span>
          <span class="gallery-tab-label">Alben</span>
        </button>
        <button class="gallery-tab" data-tab="events">
          <span class="gallery-tab-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="17" rx="2"/><path d="M8 2v4M16 2v4M3 10h18"/></svg></span>
          <span class="gallery-tab-label">Ereignisse</span>
        </button>
      </div>
      <div class="modal-body">
        <div id="gallery-upload-bar" style="display:none;padding:4px 8px 0;">
          <div style="background:var(--border);border-radius:var(--radius-s);overflow:hidden;height:6px;">
            <div id="gallery-upload-progress" style="height:100%;background:var(--accent, var(--red));width:0%;transition:width 0.2s;"></div>
          </div>
          <div id="gallery-upload-status" style="font-size:10px;opacity:0.5;margin-top:2px;"></div>
        </div>
        <div class="gallery-images-container" id="gallery-images-container" style="margin-top:2px">
        <div class="gallery-album-chips" id="gallery-album-chips"></div>
        <div class="gallery-album-chips gallery-people-chips" id="gallery-people-chips" style="display:none"></div>
        <div class="gallery-toolbar">
          <select class="gallery-model-filter" id="gallery-model-filter" aria-label="Herkunft" hidden>
            <option value="">Jede Herkunft</option>
          </select>
          <select class="gallery-sort" id="gallery-sort" aria-label="Sortierung">
            <option value="shuffle"${_sort === 'shuffle' ? ' selected' : ''}>↭ Zufällig</option>
            <option value="recent"${_sort === 'recent' ? ' selected' : ''}>↓ Neueste zuerst</option>
            <option value="oldest"${_sort === 'oldest' ? ' selected' : ''}>↑ Älteste zuerst</option>
          </select>
          <button class="gallery-select-btn gallery-toolbar-action" id="gallery-select-btn" title="Mehrere auswählen"><span style="position:relative;top:1px;">Auswählen</span></button>
          <button class="gallery-select-btn gallery-toolbar-action" id="gallery-extras-btn" type="button"><span style="position:relative;top:1px;">Personen und Texte</span></button>
          <button class="gallery-select-btn gallery-toolbar-action" id="gallery-more-btn" type="button" aria-haspopup="menu" aria-label="Mehr" title="Mehr">⋯</button>
        </div>
        <div class="gallery-album-chips" id="gallery-filter-chips" style="margin-top:0;"></div>
        <div class="memory-bulk-bar hidden" id="gallery-bulk-bar" style="margin-bottom:4px;">
          <label class="memory-bulk-check-all" style="position:relative;top:-1px;"><input type="checkbox" id="gallery-bulk-select-all"> Alle</label>
          <span id="gallery-bulk-count" style="position:relative;top:-1px;">0 ausgewählt</span>
          <button class="memory-toolbar-btn" id="gallery-bulk-actions" style="position:relative;top:-3px;"><svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-1px;margin-right:3px;"><line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/></svg>Aktionen <span style="opacity:0.55;font-size:9px;">▼</span></button>
          <button class="memory-toolbar-btn" id="gallery-bulk-cancel" title="Abbrechen (Esc)" style="margin-left:4px;padding:3px 6px;position:relative;top:-3px;"><svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
        </div>
        <div class="gallery-tag-chips" id="gallery-tag-chips"></div>
        <div class="gallery-grid" id="gallery-grid"></div>
        <button class="gallery-load-more" id="gallery-load-more" style="display:none">Mehr laden</button>
        <div class="gallery-detail" id="gallery-detail" style="display:none"></div>
        </div>
        <div class="gallery-search-container" id="gallery-search-container" style="display:none;"></div>
        <div class="gallery-albums-container" id="gallery-albums-container" style="display:none;"></div>
        <div class="gallery-events-container" id="gallery-events-container" style="display:none;"></div>
      </div>
    </div>
  `;
  document.body.appendChild(modal);
  Modals.register('gallery-modal', { closeFn: () => _doCloseGallery() });

  // Wire header drag via windowDrag (skipped for shell-managed workspace surfaces).
  _makeGalleryDraggable(modal.querySelector('.modal-content'));

  document.getElementById('gallery-close').addEventListener('click', () => closeGallery());

  // ── Tab switching ──
  modal.querySelectorAll('.gallery-tab').forEach(tab => {
    tab.addEventListener('click', () => {
      const before = _activeTab();
      modal.querySelectorAll('.gallery-tab').forEach(t => t.classList.remove('active'));
      tab.classList.add('active');
      const target = tab.dataset.tab;
      // Always close the photo detail when changing tabs — leaving it open
      // means it pops back the next time the user returns to Photos.
      const _detail = document.getElementById('gallery-detail');
      if (_detail) _detail.style.display = 'none';
      const imagesContainer = document.getElementById('gallery-images-container');
      const albumsContainer = document.getElementById('gallery-albums-container');
      if (imagesContainer) imagesContainer.style.display = target === 'images' ? '' : 'none';
      if (albumsContainer) albumsContainer.style.display = target === 'albums' ? '' : 'none';
      const searchContainer = document.getElementById('gallery-search-container');
      if (searchContainer) searchContainer.style.display = target === 'search' ? '' : 'none';
      const eventsContainer = document.getElementById('gallery-events-container');
      if (eventsContainer) eventsContainer.style.display = target === 'events' ? '' : 'none';
      // Events are picked from their cards, the one search field has nothing to do there.
      const topSearch = modal.querySelector('.gallery-top-search');
      if (topSearch) topSearch.style.display = target === 'events' ? 'none' : '';
      if (target === 'events') void showEvents(eventsContainer);
      _showSearchPlaceholder();
      // The words in the one field apply to whichever tab is shown. „Fotos“ and „Fotoordner“ share them (Enter carries
      // them over); album names are another search, so „Alben“ keeps its own words and gives the photo words back.
      const field = document.getElementById('gallery-search');
      if (field && (before === 'albums') !== (target === 'albums')) {
        if (before === 'albums') { _albumSearch = field.value.trim(); field.value = _photoWords; }
        else { _photoWords = field.value; field.value = _albumSearch; }
      }
      const words = field?.value.trim() || '';
      if (target === 'albums') { _albumSearch = words; _renderAlbumsTab(); }
      if (target === 'images' && words !== _search) { _search = words; _fetchLibrary(false); }
      if (target === 'search') {
        _photoSearch().then(m => { m.setSearchText(words); return m.showSearch(searchContainer); });
      } else _renderStats();
      // A photo folder chosen under „Fotoordner“ meanwhile: the empty tab names its photos.
      if (target === 'images' && !_items.length && _noFilters()) {
        _folderPhotoCount().then(count => { _folderPhotos = count; _renderGrid(); _renderStats(); });
      }
    });
  });

  const searchInput = document.getElementById('gallery-search');
  searchInput.addEventListener('input', () => {
    clearTimeout(_searchDebounce);
    const tab = _activeTab();
    _searchDebounce = setTimeout(() => {
      const words = searchInput.value.trim();
      if (tab === 'albums') { _albumSearch = words; _renderAlbumsTab(); return; }
      if (tab === 'search') { _searchFolders(words); return; }
      _search = words;
      _fetchLibrary(false);
    }, tab === 'search' ? 500 : 300);
  });
  searchInput.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter') return;
    e.preventDefault();
    clearTimeout(_searchDebounce);
    const words = searchInput.value.trim();
    if (_activeTab() === 'albums') { _albumSearch = words; _renderAlbumsTab(); return; }
    if (_folderSearch && words) { _searchFolders(words); return; }
    // Without photo folders (the phone) Enter just filters at once and puts the keyboard away.
    _search = words;
    _fetchLibrary(false);
    if (window.matchMedia('(pointer: coarse)').matches) searchInput.blur();
  });

  document.getElementById('gallery-sort').addEventListener('change', (e) => {
    _sort = e.target.value;
    // New shuffle session each time the user picks Shuffle so it actually
    // re-shuffles, not just re-renders the same seeded order.
    if (_sort === 'shuffle') _shuffleSeed = Math.floor(Math.random() * 2 ** 31);
    _fetchLibrary(false);
  });

  document.getElementById('gallery-model-filter').addEventListener('change', (e) => {
    _activeModel = e.target.value || null;
    _fetchLibrary(false);
  });

  document.getElementById('gallery-extras-btn').addEventListener('click', () => openExtras());
  // At phone width „Auswählen“ and „Personen und Texte“ sit behind „⋯“.
  document.getElementById('gallery-more-btn').addEventListener('click', (event) => {
    event.stopPropagation();
    const button = event.currentTarget;
    choiceMenu(button, ['gallery-select-btn', 'gallery-extras-btn'].map(id => {
      const target = document.getElementById(id);
      return { label: target.textContent.trim(), run: () => target.click() };
    }), { label: 'Mehr', sheet: true });
  });

  document.getElementById('gallery-load-more').addEventListener('click', () => {
    _offset = _items.length;
    _fetchLibrary(true);
  });

  // Infinite scroll: auto-load the next page when the Load-more button nears the
  // bottom of the gallery's scroll area. The button stays as a manual fallback.
  // Infinite scroll. A capture-phase scroll listener on document catches scroll
  // from WHICHEVER element actually scrolls (desktop modal-body or the mobile
  // scroll wrapper — IntersectionObserver's root was unreliable across the two).
  // We just test the Load-more button against the viewport bottom.
  let _loadingMore = false;
  let _scrollTick = false;
  const _maybeAutoLoad = () => {
    _scrollTick = false;
    if (!_open || _loadingMore || _items.length >= _total) return;
    const btn = document.getElementById('gallery-load-more');
    if (!btn || btn.style.display === 'none' || !btn.offsetParent) return;  // hidden / nothing more
    const r = btn.getBoundingClientRect();
    if (r.top <= window.innerHeight + 600) {   // within 600px of the viewport bottom
      _loadingMore = true;
      _offset = _items.length;
      Promise.resolve(_fetchLibrary(true)).finally(() => { _loadingMore = false; });
    }
  };
  document.addEventListener('scroll', () => {
    if (_scrollTick) return;
    _scrollTick = true;
    requestAnimationFrame(_maybeAutoLoad);
  }, true);

  // When the window grows (e.g. entering fullscreen), the visible grid
  // can hold more photos than the last page fetched — top up so there's
  // no blank space. Debounced; only fires when the freshly-computed
  // page size exceeds what's loaded and the server has more to give.
  let _resizeTopUpTimer = null;
  const _onGalleryResize = () => {
    clearTimeout(_resizeTopUpTimer);
    _resizeTopUpTimer = setTimeout(() => {
      if (!_open) return;
      if (_items.length >= _total) return;        // already have everything
      if (_computeFetchLimit() <= _items.length) return; // viewport not bigger than current load
      _offset = _items.length;
      _fetchLibrary(true);
    }, 300);
  };
  window.addEventListener('resize', _onGalleryResize);
  // Remember the handler so closeGallery can detach it.
  _galleryResizeHandler = _onGalleryResize;

  // ── Import images ──




  // ── Select mode + bulk delete ──
  let _selectMode = false;
  const selectBtn = document.getElementById('gallery-select-btn');
  const bulkBar = document.getElementById('gallery-bulk-bar');

  const _selectedDots = () => [...document.querySelectorAll('.gallery-select-dot.selected')];
  const _selectedIds = () => _selectedDots().map(d => d.closest('.gallery-card')?.dataset.id).filter(Boolean);

  function _updateBulkCount() {
    const sel = document.querySelectorAll('.gallery-select-dot.selected').length;
    const total = document.querySelectorAll('.gallery-select-dot').length;
    const el = document.getElementById('gallery-bulk-count');
    if (el) el.textContent = sel + ' ausgewählt';
    const all = document.getElementById('gallery-bulk-select-all');
    if (all) { all.checked = total > 0 && sel === total; all.indeterminate = sel > 0 && sel < total; }
    // When something's selected, brighten Actions to the same full --fg color as
    // the "N selected" count (the button is a dimmer 60% --fg by default).
    const actions = document.getElementById('gallery-bulk-actions');
    if (actions) actions.style.color = sel > 0 ? 'var(--fg)' : '';
  }

  function _setSelectMode(on) {
    _selectMode = on;
    selectBtn.classList.toggle('active', on);
    // The Select button doubles as Cancel while active (mirrors the library).
    selectBtn.textContent = on ? 'Abbrechen' : 'Auswählen';
    bulkBar.classList.toggle('hidden', !on);
    // Body-level signal so the CSS rule that hides per-thumbnail overlay
    // buttons (favorite/download) applies to every card — including cards
    // rendered after select mode was already on (load-more etc).
    document.body.classList.toggle('gallery-selecting', on);
    document.querySelectorAll('.gallery-select-dot').forEach(d => {
      d.style.display = on ? '' : 'none';
      if (!on) d.classList.remove('selected');
      d.closest('.gallery-card')?.classList.toggle('gallery-card-selectable', on);
    });
    if (!on) document.querySelectorAll('.gallery-bulk-menu').forEach(m => m.remove());
    _updateBulkCount();
  }

  function _exitSelectMode() { _setSelectMode(false); }

  selectBtn.addEventListener('click', () => _setSelectMode(!_selectMode));
  document.getElementById('gallery-bulk-cancel')?.addEventListener('click', () => _exitSelectMode());

  // Select all / none.
  document.getElementById('gallery-bulk-select-all')?.addEventListener('change', (e) => {
    const on = e.target.checked;
    document.querySelectorAll('.gallery-select-dot').forEach(d => d.classList.toggle('selected', on));
    _updateBulkCount();
  });

  document.getElementById('gallery-grid').addEventListener('click', (e) => {
    if (!_selectMode) return;
    const card = e.target.closest('.gallery-card');
    if (!card) return;
    e.stopPropagation();
    const dot = card.querySelector('.gallery-select-dot');
    if (dot) { dot.classList.toggle('selected'); _updateBulkCount(); }
  });

  // Mobile: long-press on a thumbnail enters select mode and marks that
  // thumbnail as the first selection. Cancelled by movement (so vertical
  // scrolling still works) or by lifting before the timer fires.
  if ('ontouchstart' in window) {
    const gridEl = document.getElementById('gallery-grid');
    let lpTimer = null;
    let lpCard = null;
    let lpStartX = 0, lpStartY = 0;
    let lpFired = false;
    const LONG_PRESS_MS = 380;
    const MOVE_CANCEL_PX = 10;
    const cancel = () => { clearTimeout(lpTimer); lpTimer = null; lpCard = null; };
    gridEl.addEventListener('touchstart', (e) => {
      const card = e.target.closest('.gallery-card');
      if (!card) return;
      const t = e.touches[0];
      lpCard = card;
      lpStartX = t.clientX; lpStartY = t.clientY;
      lpFired = false;
      lpTimer = setTimeout(() => {
        if (!lpCard) return;
        lpFired = true;
        try { if (navigator.vibrate) navigator.vibrate(15); } catch {}
        if (!_selectMode) _setSelectMode(true);
        const dot = lpCard.querySelector('.gallery-select-dot');
        if (dot && !dot.classList.contains('selected')) {
          dot.classList.add('selected');
          _updateBulkCount();
        }
      }, LONG_PRESS_MS);
    }, { passive: true });
    gridEl.addEventListener('touchmove', (e) => {
      if (!lpCard) return;
      const t = e.touches[0];
      if (Math.abs(t.clientX - lpStartX) > MOVE_CANCEL_PX
        || Math.abs(t.clientY - lpStartY) > MOVE_CANCEL_PX) cancel();
    }, { passive: true });
    gridEl.addEventListener('touchend', (e) => {
      if (lpFired) {
        // Swallow the synthesized click that follows the long-press so the
        // tap doesn't immediately toggle the same dot back off.
        e.preventDefault();
      }
      cancel();
    });
    gridEl.addEventListener('touchcancel', cancel);
  }

  // Drag-and-drop import
  const grid = document.getElementById('gallery-grid');
  const imagesContainer = document.getElementById('gallery-images-container');
  ['dragenter', 'dragover'].forEach(ev => {
    imagesContainer.addEventListener(ev, (e) => { e.preventDefault(); e.stopPropagation(); grid.classList.add('gallery-dragover'); });
  });
  ['dragleave', 'drop'].forEach(ev => {
    imagesContainer.addEventListener(ev, (e) => { e.preventDefault(); e.stopPropagation(); grid.classList.remove('gallery-dragover'); });
  });
  imagesContainer.addEventListener('drop', (e) => {
    _handleGalleryDrop(e).catch(err => console.error('Gallery drop error:', err));
  });

  // Same drop handling on the Albums tab: dropped folders become new albums,
  // loose files go into whatever album is currently active (or stay loose).
  const albumsContainer = document.getElementById('gallery-albums-container');
  if (albumsContainer) {
    ['dragenter', 'dragover'].forEach(ev => {
      albumsContainer.addEventListener(ev, (e) => {
        e.preventDefault(); e.stopPropagation();
        albumsContainer.classList.add('gallery-dragover');
      });
    });
    ['dragleave', 'drop'].forEach(ev => {
      albumsContainer.addEventListener(ev, (e) => {
        e.preventDefault(); e.stopPropagation();
        albumsContainer.classList.remove('gallery-dragover');
      });
    });
    albumsContainer.addEventListener('drop', (e) => {
      _handleGalleryDrop(e)
        .then(() => _renderAlbumsTab())
        .catch(err => console.error('Gallery drop error:', err));
    });
  }


  // ── Bulk actions menu (Favorite / Add tag / Delete on the selection) ──
  // Built dynamically like the email library's _showBulkActionsMenu so it
  // shares the exact same dropdown style/behaviour.
  const _bulkActionsBtn = document.getElementById('gallery-bulk-actions');
  function _showGalleryBulkMenu(anchor) {
    document.querySelectorAll('.gallery-bulk-menu').forEach(dismissOrRemove);
    // Standard Odysseus dropdown (.dropdown + dropdown-item-compact) so it
    // matches every other menu in the app. Positioned fixed at the button.
    const dropdown = document.createElement('div');
    dropdown.className = 'dropdown gallery-bulk-menu';
    const rect = anchor.getBoundingClientRect();
    const left = Math.min(rect.left, window.innerWidth - 200);
    // Inline the standard dropdown look so it renders correctly even where the
    // `.dropdown` rule is scoped out (e.g. hover-only media queries on mobile).
    dropdown.style.cssText = `position:fixed;display:block;z-index:${topPortalZ()};top:${rect.bottom + 6}px;left:${Math.max(8, left)}px;right:auto;min-width:180px;background:var(--panel,var(--bg));border:1px solid var(--border);border-radius:var(--radius-m);box-shadow:0 8px 24px rgba(0,0,0,0.3);padding:6px;font-size:11px;`;
    const _favIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M12 21s-6.7-4.35-9.33-8.04C.9 10.3 1.4 6.9 4.1 5.6c1.9-.9 4 .03 5 1.7 1-1.67 3.1-2.6 5-1.7 2.7 1.3 3.2 4.7 1.43 7.36C18.7 16.65 12 21 12 21z"/></svg>';
    const _tagIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20.59 13.41 13.42 20.58a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"/><line x1="7" y1="7" x2="7.01" y2="7"/></svg>';
    const _dlIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';
    const _delIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>';
    const _cancelIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
    const items = [
      { label: 'Als Favorit merken', icon: _favIco, action: () => _bulkFavorite(_selectedIds()) },
      { label: 'Stichwort hinzufügen …', icon: _tagIco, action: () => _bulkTag(_selectedIds()) },
      { label: 'Löschen', icon: _delIco, danger: true, action: () => _bulkDelete(_selectedIds()) },
      { separator: true },
      { label: 'Abbrechen', icon: _cancelIco, action: () => _exitSelectMode() },
    ];
    for (const a of items) {
      if (a.separator) {
        const sep = document.createElement('div');
        sep.className = 'dropdown-divider';
        sep.style.cssText = 'height:1px;background:var(--border);margin:4px 4px;';
        dropdown.appendChild(sep);
        continue;
      }
      const it = document.createElement('div');
      it.className = 'dropdown-item-compact' + (a.danger ? ' dropdown-item-danger' : '');
      it.innerHTML = `<span class="dropdown-icon">${a.icon}</span><span>${a.label}</span>`;
      it.addEventListener('click', (e) => { e.stopPropagation(); close(); a.action(); });
      dropdown.appendChild(it);
    }
    document.body.appendChild(dropdown);
    const close = bindMenuDismiss(dropdown, () => { dropdown.remove(); }, (ev) => !dropdown.contains(ev.target) && ev.target !== anchor);
  }

  _bulkActionsBtn?.addEventListener('click', (e) => {
    e.stopPropagation();
    // Toggle: clicking the Actions button while its dropdown is already open
    // should close it. The outside-click handler explicitly skips clicks on
    // the anchor, so the button itself has to do its own dismiss.
    const existing = document.querySelector('.gallery-bulk-menu');
    if (existing) { dismissOrRemove(existing); return; }
    if (!_selectedIds().length) { uiModule.showToast('Wähle zuerst Fotos aus'); return; }
    _showGalleryBulkMenu(e.currentTarget);
  });

  async function _bulkDelete(ids) {
    if (!ids.length) return;
    if (!await uiModule.styledConfirm(`${ids.length} ${ids.length > 1 ? 'Fotos' : 'Foto'} löschen? Das lässt sich nicht rückgängig machen.`, { title: 'Fotos löschen', confirmText: 'Löschen', cancelText: 'Abbrechen', danger: true })) return;
    const deleted = [], failed = [];
    for (const id of ids) { const ok = await _deleteImage(id); (ok ? deleted : failed).push(id); }
    if (failed.length) uiModule.showError(`${failed.length} von ${ids.length} Fotos konnten nicht gelöscht werden`);
    _items = _items.filter(i => !deleted.includes(i.id));
    _total = Math.max(0, _total - deleted.length);
    _exitSelectMode();
    if (uiModule) uiModule.showToast(`${deleted.length} ${deleted.length > 1 ? 'Fotos' : 'Foto'} gelöscht`);
    // If we just emptied a FILTERED view (e.g. deleted every photo under a tag),
    // drop the filters and reload the full library so the user isn't stranded on
    // a blank screen with a now-empty tag/album/favorites filter still active.
    if (_items.length === 0 && (_activeTags.length || _activeAlbum || _favoritesOnly)) {
      _activeTags = [];
      _activeAlbum = null;
      _favoritesOnly = false;
      _fetchLibrary(false);
      _renderAlbums();
      return;
    }
    _renderGrid(); _renderStats();
  }

  async function _bulkFavorite(ids) {
    let n = 0;
    for (const id of ids) {
      if (await _patchImage(id, { favorite: true })) {
        n++;
        const it = _items.find(i => i.id === id); if (it) it.favorite = true;
      }
    }
    _renderGrid(); _exitSelectMode();
    if (uiModule) uiModule.showToast(`${n} ${n > 1 ? 'Fotos' : 'Foto'} als Favorit gemerkt`);
  }

  async function _bulkTag(ids) {
    const tag = (await uiModule.styledPrompt('', { title: 'Stichwort für die Auswahl', placeholder: 'Stichwort', confirmText: 'Hinzufügen', cancelText: 'Abbrechen', maxLength: 60 }) || '').trim().replace(/^#+/, '').trim();
    if (!tag) return;
    let n = 0;
    for (const id of ids) {
      const it = _items.find(i => i.id === id);
      const existing = (it?.user_tags || it?.tags || '').split(',').map(t => t.trim()).filter(Boolean);
      if (existing.includes(tag)) { continue; }
      const merged = [...existing, tag].join(', ');
      if (await _patchImage(id, { tags: merged })) {
        n++;
        if (it) { it.tags = merged; it.user_tags = merged; }
      }
    }
    _exitSelectMode();
    if (uiModule) uiModule.showToast(`${n} ${n === 1 ? 'Foto' : 'Fotos'} mit „${tag}“ versehen`);
  }

  modal.addEventListener('click', (e) => {
    if (uiModule.isTouchInsideModal()) return;
    if (e.target === modal) closeGallery();
  });

  _escHandler = (e) => {
    if (e.key === 'Escape') {
      // O1 GA3: an open photo or folder choice in front closes first (its own Esc, see ui.js).
      if (document.querySelector('dialog[open]:modal')) return;
      closeGallery();
      return;
    }
    // Arrow-key navigation inside detail view (ignore when typing in inputs)
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    const detail = document.getElementById('gallery-detail');
    if (!detail || detail.style.display === 'none') return;
    const tag = (e.target?.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select' || e.target?.isContentEditable) return;
    const btn = document.getElementById(e.key === 'ArrowLeft' ? 'gallery-detail-prev' : 'gallery-detail-next');
    if (btn && !btn.classList.contains('gallery-detail-nav-disabled')) {
      e.preventDefault();
      btn.click();
    }
  };
  // Capture phase + stopImmediatePropagation (see _escHandler) so app.js's
  // generic dynamic-modal Esc dismiss doesn't close the whole gallery before
  // we get a chance to close just the photo detail.
  document.addEventListener('keydown', _escHandler, true);

  const btn = document.getElementById('tool-gallery-btn');
  if (btn) btn.classList.add('active');

  // 1) Paint cached state immediately so the user sees photos instantly.
  //    Filters, sort, search box, album chips, and the grid all come from
  //    module-scope state that we no longer reset on open.
  if (_items.length || _albums.length) {
    if (_search) searchInput.value = _search;
    const sortSel = document.getElementById('gallery-sort');
    if (sortSel) sortSel.value = _sort;
    _renderAlbums();
    _renderGrid();
    _renderStats();
  }
  // 2) Refresh in the background so the cache stays close-to-fresh. If the
  //    fetch fails or takes a moment, the cached view sticks around.
  _fetchAlbums();
  _fetchLibrary(false);
  // GA2: whether this device searches photo folders (tab „Fotoordner“) is known after this answer.
  void _folderPhotoCount();
  if (!window.matchMedia('(pointer: coarse), (max-width: 600px)').matches) searchInput.focus();
}

function _showImagesTab() {
  const modal = document.getElementById('gallery-modal');
  if (!modal) return;
  modal.querySelectorAll('.gallery-tab').forEach(t => t.classList.remove('active'));
  modal.querySelector('.gallery-tab[data-tab="images"]')?.classList.add('active');
  const imagesContainer = document.getElementById('gallery-images-container');
  const albumsContainer = document.getElementById('gallery-albums-container');
  if (imagesContainer) imagesContainer.style.display = '';
  if (albumsContainer) albumsContainer.style.display = 'none';
  const searchContainer = document.getElementById('gallery-search-container');
  if (searchContainer) searchContainer.style.display = 'none';
  const eventsContainer = document.getElementById('gallery-events-container');
  if (eventsContainer) eventsContainer.style.display = 'none';
  const topSearch = modal.querySelector('.gallery-top-search');
  if (topSearch) topSearch.style.display = '';
}

export async function openGalleryImage(imageId) {
  if (!imageId) {
    openGallery();
    return;
  }
  openGallery();
  _showImagesTab();
  _search = '';
  _activeTags = [];
  _activeModel = null;
  _activeAlbum = null;
  _favoritesOnly = false;
  _sort = 'recent';
  const searchInput = document.getElementById('gallery-search');
  if (searchInput) searchInput.value = '';
  const sortSel = document.getElementById('gallery-sort');
  if (sortSel) sortSel.value = 'recent';
  const detail = document.getElementById('gallery-detail');
  if (detail) detail.style.display = 'none';

  try {
    await _fetchLibrary(false);
    let img = _items.find(i => String(i.id) === String(imageId));
    if (!img) {
      const res = await fetch(`${API_BASE}/api/gallery/${encodeURIComponent(imageId)}`, { credentials: 'same-origin' });
      if (res.ok) {
        const data = await res.json();
        img = data.image || data;
      }
    }
    if (!img || !img.id) {
      uiModule.showToast?.('Foto nicht in der Galerie gefunden', 3000);
      return;
    }
    _openDetail(img);
    const card = document.querySelector(`.gallery-card[data-id="${CSS.escape(String(imageId))}"]`);
    if (card) {
      card.scrollIntoView({ block: 'center', behavior: 'smooth' });
      card.classList.add('gallery-card-focus');
      setTimeout(() => card.classList.remove('gallery-card-focus'), 1600);
    }
  } catch (err) {
    console.error('[gallery] open image failed', err);
    uiModule.showToast?.('Foto konnte nicht geöffnet werden', 3000);
  }
}

// The chat shows all hits of its photo search here („Alle 23 ansehen“).
export async function openGallerySearch(words = '') {
  openGallery();
  _showImagesTab();
  _photoWords = words;
  const field = document.getElementById('gallery-search');
  if (field) field.value = words;
  (await _photoSearch()).leaveAlbum();
  _searchFolders(words);
}

function _doCloseGallery() {
  _open = false;
  clearTimeout(_searchDebounce);
  // Am Handy bleiben die Treffer des PCs nur bis hierher im Speicher.
  _photoSearch().then(m => m.hideSearch());
  if (_galleryResizeHandler) {
    window.removeEventListener('resize', _galleryResizeHandler);
    _galleryResizeHandler = null;
  }

  const modal = document.getElementById('gallery-modal');
  if (modal) {
    const content = modal.querySelector('.modal-content, .gallery-modal-content');
    if (content) {
      content.classList.add('modal-closing');
      content.addEventListener('animationend', () => modal.remove(), { once: true });
      setTimeout(() => { if (modal.parentElement) modal.remove(); }, 250);
    } else {
      modal.remove();
    }
  }

  if (_escHandler) {
    document.removeEventListener('keydown', _escHandler, true);
    _escHandler = null;
  }

  const btn = document.getElementById('tool-gallery-btn');
  if (btn) btn.classList.remove('active');
}

export function closeGallery() {
  if (!_open) return;
  if (Modals.isRegistered('gallery-modal')) {
    Modals.close('gallery-modal');
  } else {
    _doCloseGallery();
  }
}

export function isGalleryOpen() {
  return _open;
}

// ---- Utilities ----

function _esc(str) {
  if (!str) return '';
  const d = document.createElement('div');
  d.textContent = str;
  return d.innerHTML;
}

function _humanSize(bytes) {
  if (!bytes) return '';
  const units = ['B', 'KB', 'MB', 'GB'];
  let i = 0;
  let size = bytes;
  while (size >= 1024 && i < units.length - 1) { size /= 1024; i++; }
  return `${size.toFixed(i > 0 ? 1 : 0)} ${units[i]}`;
}

const galleryModule = {
  openGallery,
  openGalleryImage,
  openGallerySearch,
  closeGallery,
  isGalleryOpen,
};

export default galleryModule;
