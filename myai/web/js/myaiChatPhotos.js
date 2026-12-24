// Fotosuche im Chat: „/fotos Urlaub am See“ and „Zeig mir Bilder vom Hund“. The chat keeps only the words; this card
// looks them up each time it is shown, so deleted photos are simply gone. The pictures come from this PC alone.

const SHOWN = 8;
const MOST_WORDS = 8;
const gallery = () => import('./gallery.js?v=20261224v56');
const photoSearch = () => import('./photoSearch.js?v=20261224v56');
/** What such a message says above its card (the stored text is for devices without the pictures). */
export const HEADING = 'Deine Fotosuche:';

/** The words of a „/fotos“ message, or ''. */
export function savedSearch(message) {
  const query = message?.role === 'assistant' ? message.metadata?.photo_search?.query : '';
  return typeof query === 'string' ? query.trim().slice(0, 300) : '';
}

/** Every photo search of an answer: the saved one, or those MyAI made on request (at most three, each once). */
export function photoSearches(message) {
  const events = Array.isArray(message?.metadata?.tool_events) ? message.metadata.tool_events : [];
  const asked = events.filter(event => event?.tool === 'search_photos' && event.exit_code === 0 && event.chat_cards?.kind === 'photos')
    .map(event => event.chat_cards.query).filter(query => typeof query === 'string' && query.trim()).map(query => query.trim().slice(0, 300));
  return [...new Set([savedSearch(message), ...asked].filter(Boolean))].slice(-3);
}

const openDevices = async () => {
  (await import('./settings.js?v=20261223v51')).open('data');
  document.getElementById('myai-account-devices-open')?.click();
};

/** Why the paired PC cannot answer: {text, label} with retry: true („Nochmal versuchen“) or open(). */
export function remoteProblem(state, message = '') {
  const again = text => ({text, label: 'Nochmal versuchen', retry: true});
  const devices = text => ({text, label: 'Geräte öffnen', open: openDevices});
  if (state === 'no_pc') return devices('Noch ist kein PC verbunden. Deine Fotos sucht der PC für dich.');
  if (state === 'unreachable') return again('Dein PC ist gerade nicht erreichbar. Ist er an und MyAI dort geöffnet?');
  if (state === 'not_ready') return again('Am PC ist die Fotosuche noch nicht eingerichtet. Öffne dort die Galerie.');
  if (state === 'busy') return again('Dein PC ist gerade beschäftigt.');
  return again(message || 'Das hat nicht geklappt.');
}

/** Why photos cannot be searched here: null, or {text, label, open or retry}. ``status``: /api/photos/status, on the
 * phone /api/photos/remote/status. */
export function photosMissing(status, {phone = /\bMyAIAndroid\b/.test(globalThis.navigator?.userAgent || '')} = {}) {
  const open = async () => (await gallery()).openGallery();
  if (phone) {
    if (status?.state !== 'ok') return remoteProblem(status?.state);
    if (!status.ready) return remoteProblem('not_ready');
    if (!status.folders && !status.photos) {
      return {text: 'Am PC ist noch kein Fotoordner ausgewählt. Öffne dort die Galerie und „Suchen“.', label: 'Nochmal versuchen', retry: true};
    }
    return null;
  }
  if (!status) return {text: 'Die Fotosuche ist gerade nicht erreichbar.', label: 'Galerie öffnen', open};
  if (!status.ready) return {text: 'Die Fotosuche ist auf diesem PC noch nicht eingerichtet.', label: 'Galerie öffnen', open};
  if (!status.folders?.length && !status.photos) {
    return {text: 'Wähle zuerst einen Ordner mit deinen Fotos aus.', label: 'Fotoordner hinzufügen',
      open: async () => (await gallery()).openGallerySearch('')};
  }
  return null;
}

const onPhone = () => /\bMyAIAndroid\b/.test(globalThis.navigator?.userAgent || '');
const remoteView = () => import('./myaiRemotePhotos.js?v=20261224v56');

async function photoStatus(fetchImpl) {
  try {
    const response = await fetchImpl(onPhone() ? '/api/photos/remote/status' : '/api/photos/status', {credentials: 'same-origin'});
    return response.ok ? await response.json() : null;
  } catch { return null; }
}

/** „/fotos …“: keeps the search in the chat and returns its id, or says why there is nothing to search ({missing}). */
export async function savePhotoSearch(text, {sessionId = null, project = '', fetchImpl = (...args) => fetch(...args)} = {}) {
  const missing = photosMissing(await photoStatus(fetchImpl));
  if (missing) return {missing};
  const response = await fetchImpl('/api/myai/assistant/photos', {method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify({text, ...(sessionId ? {session_id: sessionId} : {}), ...(project ? {project} : {})})});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === 'string' ? data.detail : data.detail?.message;
    throw new Error(detail || 'Die Fotosuche hat nicht geklappt. Bitte versuche es noch einmal.');
  }
  return {sessionId: data.session_id};
}

/** The person's own words (Stichwörter) of one hit, as plain strings. */
export function wordsOf(item) {
  return Array.isArray(item?.labels) ? item.labels.filter(word => typeof word === 'string' && word.trim()).map(word => word.trim()) : [];
}

/** One calm line for a row of hits: their words, each once, at most MOST_WORDS; '' when nobody labelled them. */
export function wordsLine(items) {
  const all = [...new Set(items.flatMap(wordsOf))];
  if (!all.length) return '';
  const more = all.length - MOST_WORDS;
  return `Deine Stichwörter: ${all.slice(0, MOST_WORDS).join(' · ')}${more > 0 ? ` und ${more} weitere` : ''}`;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function actionButton(label, action) {
  const button = element('button', label);
  button.type = 'button';
  button.addEventListener('click', () => { void action(); });
  return button;
}

async function fill(card, query, {isActive, fetchImpl}) {
  const line = text => element('p', text, 'myai-chat-card-meta');
  let missing = photosMissing(await photoStatus(fetchImpl));
  let found = null;
  if (!missing) {
    try {
      const response = await fetchImpl(onPhone() ? '/api/photos/remote/search' : '/api/photos/search', {method: 'POST',
        credentials: 'same-origin', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({text: query, limit: SHOWN})});
      found = response.ok ? await response.json() : null;
      if (found && onPhone() && found.state !== 'ok') { missing = remoteProblem(found.state); found = null; }
    } catch { found = null; }
  }
  if (!isActive()) return;
  card.querySelector('.myai-photo-status')?.remove();
  if (missing) {
    const note = line(missing.text);
    const act = actionButton(missing.label, async () => {
      if (!missing.retry) return missing.open();
      note.remove();
      act.remove();
      card.append(element('p', 'Fotos werden gesucht …', 'myai-chat-card-meta myai-photo-status'));
      return fill(card, query, {isActive, fetchImpl});
    });
    card.append(note, act);
    return;
  }
  const everything = label => actionButton(label, async () => (await gallery()).openGallerySearch(query));
  if (!found) { card.append(line('Die Fotos ließen sich gerade nicht laden.'), everything('In der Galerie suchen')); return; }
  const items = (Array.isArray(found.items) ? found.items : []).slice(0, SHOWN);
  const total = Number.isInteger(found.total) ? found.total : items.length;
  if (!items.length) {
    card.append(line(found.waiting ? 'Noch nichts gefunden: Deine Fotos werden noch vorbereitet.' : 'Keine passenden Fotos gefunden.'),
      everything('In der Galerie suchen'));
    return;
  }
  const row = element('div', '', 'myai-photo-row');
  items.forEach((item, index) => {
    const tile = element('button', '', 'myai-photo-tile');
    tile.type = 'button';
    const words = wordsOf(item).join(', ');
    tile.setAttribute('aria-label', `Foto ${index + 1} von ${items.length} groß zeigen${words ? `, Stichwörter: ${words}` : ''}`);
    if (words) tile.title = words;
    const image = element('img');
    image.alt = '';
    image.loading = 'lazy';
    image.decoding = 'async';
    // A photo that was moved or deleted a moment ago is simply not there.
    image.addEventListener('error', () => tile.remove());
    image.src = item.thumb;
    tile.append(image);
    tile.addEventListener('click', async () => (onPhone()
      ? (await remoteView()).showRemotePhoto(item, items)
      : (await photoSearch()).showFoundPhoto(item, items)));
    row.append(tile);
  });
  card.append(row);
  const words = wordsLine(items);
  if (words) card.append(line(words));
  if (found.waiting) card.append(line('Weitere Fotos werden noch vorbereitet.'));
  card.append(everything(total > items.length ? `Alle ${total.toLocaleString('de-DE')} ansehen` : 'In der Galerie ansehen'));
}

/** The small row of pictures under an answer, one per search. */
export function mountPhotoCards(wrap, message, {isActive = () => true, fetchImpl = (...args) => fetch(...args)} = {}) {
  for (const query of photoSearches(message)) {
    const card = element('section', '', 'myai-chat-card myai-photo-card');
    card.setAttribute('aria-label', 'Gefundene Fotos');
    card.append(element('strong', `Fotos: „${query}“`), element('p', 'Fotos werden gesucht …', 'myai-chat-card-meta myai-photo-status'));
    wrap.append(card);
    void fill(card, query, {isActive, fetchImpl});
  }
}
