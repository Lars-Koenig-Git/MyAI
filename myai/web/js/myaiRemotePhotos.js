// Fotosuche am Handy: the paired PC searches with its index, the phone asks and shows. Looks like the tab „Suchen“
// on the PC (photoSearch.js). The hits and their small pictures live only in this page's memory; the large picture
// comes when it is tapped, the original only for „Herunterladen“. No model gets a picture.

import { photosMissing, remoteProblem } from './myaiChatPhotos.js?v=20261224v56';
import { saveUrl } from './myaiDownload.js?v=20261223v51';
import { caption, emptyText, esc, filtersFrom, intoChat, loadStyles, photoTitle, plural } from './photoSearch.js?v=20261224v56';

const PAGE = 12;
// While the PC is still reading photos, look again this often.
const AGAIN = 5000;
const state = {root: null, status: null, text: '', filters: {}, exactOnly: false, items: [], total: 0, next: null,
  waiting: 0, version: null, request: null, poll: null, problem: null};

const imageUrl = (item, size) => `/api/photos/remote/image?id=${encodeURIComponent(item.key)}&size=${size}`;
const busy = () => Boolean(state.request);
const visible = () => Boolean(state.root?.isConnected && state.root.offsetParent !== null);

async function api(path, options = {}) {
  const response = await fetch(path, {credentials: 'same-origin', cache: 'no-store', ...options});
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) throw new Error(data?.detail || 'Das hat nicht geklappt. Bitte versuche es noch einmal.');
  return data;
}

export async function showRemoteSearch(container, text = '') {
  if (!container) return;
  await loadStyles();
  if (!container.querySelector('.photo-remote')) build(container);
  state.root = container.querySelector('.photo-remote');
  state.text = text;
  await start();
}

export function searchRemote(text) {
  state.text = String(text || '').trim();
  if (state.root?.isConnected) void start();
}

/** The Galerie was closed: nothing of the hits stays in memory. */
export function forgetRemote() {
  cancel();
  clearTimeout(state.poll);
  Object.assign(state, {items: [], total: 0, next: null, waiting: 0, version: null, problem: null, status: null});
  state.root?.querySelector('.photo-search-grid')?.replaceChildren();
}

function build(container) {
  container.innerHTML = `
    <div class="photo-search photo-remote">
      <div class="photo-search-bar">
        <div class="photo-search-filters" hidden>
          <select class="photo-filter-year" aria-label="Jahr"><option value="">Alle Jahre</option></select>
          <select class="photo-filter-place" aria-label="Ort"><option value="">Alle Orte</option></select>
          <select class="photo-filter-kind" aria-label="Art">
            <option value="">Fotos und Bildschirmfotos</option>
            <option value="photo">Nur Fotos</option>
            <option value="screenshot">Nur Bildschirmfotos</option>
          </select>
        </div>
        <label class="photo-filter-exact" hidden><input type="checkbox" class="photo-filter-exact-box"> Nur exakter Text</label>
      </div>
      <p class="photo-search-status" role="status"></p>
      <div class="photo-remote-busy" hidden><span role="status">Ich suche auf deinem PC …</span><button type="button" class="photo-remote-cancel">Abbrechen</button></div>
      <div class="photo-search-head"></div>
      <div class="photo-search-grid" aria-live="polite"></div>
      <button type="button" class="photo-remote-more" hidden>Mehr Fotos</button>
      <div class="photo-search-empty" hidden></div>
    </div>`;
  const root = container.querySelector('.photo-remote');
  root.querySelectorAll('select').forEach(select => select.addEventListener('change', () => {
    state.filters = filtersFrom(root.querySelector('.photo-filter-year').value,
      root.querySelector('.photo-filter-place').value, root.querySelector('.photo-filter-kind').value);
    void search();
  }));
  root.querySelector('.photo-filter-exact-box').addEventListener('change', event => {
    state.exactOnly = event.target.checked;
    void search();
  });
  root.querySelector('.photo-remote-cancel').addEventListener('click', () => { cancel(); render(); });
  root.querySelector('.photo-remote-more').addEventListener('click', () => void search({more: true}));
  // More hits as the person scrolls to the button.
  if (globalThis.IntersectionObserver) {
    new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting) && state.next !== null && !busy() && !state.problem) void search({more: true});
    }, {rootMargin: '200px'}).observe(root.querySelector('.photo-remote-more'));
  }
}

function cancel() {
  state.request?.abort();
  state.request = null;
}

async function status(signal) {
  return api('/api/photos/remote/status', {signal});
}

async function start() {
  cancel();
  clearTimeout(state.poll);
  const control = state.request = new AbortController();
  state.problem = null;
  render();
  try {
    state.status = await status(control.signal);
  } catch (_) {
    if (control !== state.request) return;
    state.status = null;
  }
  if (control !== state.request) return;
  state.request = null;
  state.problem = photosMissing(state.status, {phone: true});
  renderFacets();
  if (state.problem) { render(); return; }
  await search();
}

async function search({more = false} = {}) {
  cancel();
  clearTimeout(state.poll);
  if (more && state.next === null) return;
  const control = state.request = new AbortController();
  if (!more) Object.assign(state, {items: [], total: 0, next: null, problem: null});
  render();
  let found;
  try {
    found = await api('/api/photos/remote/search', {method: 'POST', signal: control.signal,
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({text: state.text, filters: state.filters, exact_only: Boolean(state.text && state.exactOnly),
        offset: more ? state.next : 0, limit: PAGE})});
  } catch (error) {
    if (control !== state.request) return;
    found = {state: 'error', message: error.message};
  }
  if (control !== state.request) return;
  state.request = null;
  if (found.state !== 'ok') {
    state.problem = remoteProblem(found.state, found.message);
    state.next = null;
  } else {
    const known = new Set(state.items.map(item => item.key));
    state.items.push(...found.items.filter(item => !known.has(item.key)));
    Object.assign(state, {total: found.total, next: found.next, waiting: found.waiting, version: found.version});
  }
  render();
  planLook();
}

/** While the PC reads photos, ask again; new hits then appear by themselves. */
function planLook() {
  clearTimeout(state.poll);
  const reading = state.status && !state.status.paused && (state.status.waiting || state.status.scanning || state.waiting);
  if (!reading || !visible()) return;
  state.poll = setTimeout(async () => {
    if (!visible() || busy()) return;
    const known = state.version;
    let now;
    try { now = await status(); } catch (_) { return; }
    if (now.state !== 'ok') return;
    state.status = now;
    renderFacets();
    if (known !== null && now.version !== known) await search();
    else { render(); planLook(); }
  }, AGAIN);
}

function statusLine() {
  const status = state.status;
  if (status?.state !== 'ok') return '';
  if (status.paused && status.waiting) return `Am PC ist das Vorbereiten pausiert: ${plural(status.waiting, 'Foto wartet', 'Fotos warten')}.`;
  if (status.scanning) return 'Dein PC sieht die Fotoordner gerade durch …';
  const waiting = Math.max(status.waiting || 0, state.waiting);
  if (waiting) return `Dein PC liest noch ${plural(waiting, 'Foto', 'Fotos')} ein. Sie kommen nach und nach dazu.`;
  return '';
}

function renderFacets() {
  const facets = state.status?.facets;
  const filters = state.root?.querySelector('.photo-search-filters');
  if (!filters) return;
  filters.hidden = !facets || (!facets.years.length && !facets.places.length && !facets.countries.length);
  if (!facets) return;
  const year = state.root.querySelector('.photo-filter-year');
  const place = state.root.querySelector('.photo-filter-place');
  const keep = [year.value, place.value];
  year.innerHTML = '<option value="">Alle Jahre</option>' + facets.years.map(value => `<option value="${esc(value)}">${esc(value)}</option>`).join('');
  const countries = facets.countries.map(entry => `<option value="c:${esc(entry.code)}">${esc(entry.name)}</option>`).join('');
  const places = facets.places.map(entry => `<option value="p:${esc(entry.name)}">${esc(entry.name)}</option>`).join('');
  place.innerHTML = '<option value="">Alle Orte</option>' + (countries ? `<optgroup label="Länder">${countries}</optgroup>` : '')
    + (places ? `<optgroup label="Orte">${places}</optgroup>` : '');
  year.value = [...year.options].some(option => option.value === keep[0]) ? keep[0] : '';
  place.value = [...place.options].some(option => option.value === keep[1]) ? keep[1] : '';
}

function render() {
  const root = state.root;
  if (!root) return;
  root.querySelector('.photo-search-status').textContent = statusLine();
  root.querySelector('.photo-remote-busy').hidden = !busy();
  const exact = root.querySelector('.photo-filter-exact');
  exact.hidden = !state.text || Boolean(state.problem);
  root.querySelector('.photo-search-bar').hidden = Boolean(state.problem);
  root.querySelector('.photo-search-head').innerHTML = state.items.length
    ? `<span class="photo-search-count">${state.total > state.items.length
      ? `${state.items.length.toLocaleString('de-DE')} von ${plural(state.total, 'Foto', 'Fotos')}`
      : plural(state.total, 'Foto', 'Fotos')}</span>`
    : '';
  renderGrid();
  root.querySelector('.photo-remote-more').hidden = state.next === null || Boolean(state.problem) || busy();
  renderEmpty();
  const heading = document.getElementById('gallery-stats');
  if (heading && state.status?.state === 'ok' && visible()) heading.textContent = `${plural(state.status.photos || 0, 'Foto', 'Fotos')} am PC`;
}

function renderGrid() {
  const grid = state.root.querySelector('.photo-search-grid');
  const drawn = grid.querySelectorAll('.photo-tile').length;
  if (drawn > state.items.length || (drawn && grid.querySelector('.photo-tile')?.dataset.key !== state.items[0]?.key)) grid.replaceChildren();
  const from = grid.querySelectorAll('.photo-tile').length;
  for (const item of state.items.slice(from)) {
    const figure = document.createElement('figure');
    figure.className = 'photo-tile';
    figure.dataset.key = item.key;
    figure.innerHTML = `<button type="button" class="photo-tile-open" aria-label="${esc(caption(item) || 'Foto')} groß zeigen"><img src="${esc(item.thumb)}" alt="" decoding="async"></button>`;
    figure.querySelector('button').addEventListener('click', () => showRemotePhoto(item, state.items));
    grid.append(figure);
  }
}

function renderEmpty() {
  const empty = state.root.querySelector('.photo-search-empty');
  const nothing = !state.items.length && !busy();
  empty.hidden = !state.problem && !nothing;
  if (empty.hidden) { empty.replaceChildren(); return; }
  if (state.problem) {
    const problem = state.problem;
    empty.innerHTML = `<p>${esc(problem.text)}</p>`
      + (problem.label ? `<button type="button" class="photo-primary photo-remote-act">${esc(problem.label)}</button>` : '');
    empty.querySelector('button')?.addEventListener('click', () => {
      if (problem.retry) void start();
      else void problem.open();
    });
    return;
  }
  const searching = Boolean(state.text || Object.keys(state.filters).length);
  empty.innerHTML = `<p>${esc(emptyText(state.status, {waiting: state.waiting, searching, exactOnly: state.exactOnly}))}</p>`;
}

/** One photo large; „‹ ›“ page through ``items``. */
export async function showRemotePhoto(item, items) {
  await loadStyles();
  const dialog = document.createElement('dialog');
  dialog.className = 'photo-dialog photo-view photo-remote-view';
  const title = photoTitle(item);
  const position = items.findIndex(other => other.key === item.key);
  const neighbour = step => (position < 0 ? null : items[position + step]) || null;
  dialog.innerHTML = `
    <header><div class="photo-view-head">${title ? `<h3>${esc(title)}</h3>` : ''}<p>${esc(caption(item))}</p></div>
      <button type="button" class="photo-view-chat">In den Chat</button>
      <button type="button" class="photo-view-download">Herunterladen</button>
      <button type="button" class="photo-dialog-close" aria-label="Schließen">×</button></header>
    <div class="photo-view-stage">
      <button type="button" class="photo-view-step" data-step="-1" aria-label="Vorheriges Foto"${neighbour(-1) ? '' : ' hidden'}>‹</button>
      <img src="${esc(item.thumb)}" alt="">
      <button type="button" class="photo-view-step" data-step="1" aria-label="Nächstes Foto"${neighbour(1) ? '' : ' hidden'}>›</button>
    </div>
    ${item.labels?.length ? `<section class="photo-view-words"><p>Deine Stichwörter: ${esc(item.labels.join(' · '))}</p></section>` : ''}
    <footer><p class="photo-view-status" role="status">Das große Foto wird vom PC geholt …</p></footer>`;
  document.body.append(dialog);
  const note = dialog.querySelector('.photo-view-status');
  const control = new AbortController();
  let large = null;
  let loaded = null;
  dialog.addEventListener('close', () => {
    control.abort();
    if (large) URL.revokeObjectURL(large);
    dialog.remove();
  });
  const step = direction => {
    const next = neighbour(direction);
    if (!next) return;
    dialog.close();
    void showRemotePhoto(next, items);
  };
  dialog.querySelectorAll('.photo-view-step').forEach(button => button.addEventListener('click', () => step(Number(button.dataset.step))));
  dialog.addEventListener('keydown', event => {
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') { event.preventDefault(); step(event.key === 'ArrowLeft' ? -1 : 1); }
  });
  dialog.querySelector('.photo-dialog-close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', event => { if (event.target === dialog) dialog.close(); });
  dialog.querySelector('.photo-view-chat').addEventListener('click', event => {
    void intoChat(event.currentTarget, dialog, loaded || imageUrl(item, 'large'), item.name);
  });
  dialog.querySelector('.photo-view-download').addEventListener('click', event => {
    const button = event.currentTarget;
    button.disabled = true;
    note.textContent = 'Das Original wird vom PC geholt …';
    const tell = text => { note.textContent = text; };
    saveUrl(imageUrl(item, 'original'), item.name, {tell})
      .then(() => { if (note.textContent === 'Das Original wird vom PC geholt …') note.textContent = ''; })
      .catch(() => {}).finally(() => { button.disabled = false; });
  });
  dialog.showModal();
  try {
    const response = await fetch(imageUrl(item, 'large'), {credentials: 'same-origin', cache: 'no-store', signal: control.signal});
    if (!response.ok) throw new Error((await response.json().catch(() => null))?.detail || 'Das Foto ließ sich nicht holen.');
    large = URL.createObjectURL(loaded = await response.blob());
    if (control.signal.aborted) { URL.revokeObjectURL(large); return; }
    dialog.querySelector('.photo-view-stage img').src = large;
    note.textContent = '';
  } catch (error) {
    if (!control.signal.aborted) note.textContent = error.message;
  }
}
