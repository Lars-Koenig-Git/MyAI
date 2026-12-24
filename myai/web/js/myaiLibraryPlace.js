// Ablage (myai/library): wo deine Dateien liegen. „Deine Dateien“ in Einstellungen → Daten (Pfad, „Im Ordner zeigen“,
// im „⋯“ „Ort ändern …“ und „Alle Dateien als Ordner speichern …“; am Handy „Alle Dateien speichern“), die eine Zeile
// beim ersten Start und der Umzug mit Fortschritt und „Abbrechen“. Wählen, Umziehen und Zeigen gehen nur am PC selbst; das prüft auch der Server.
// Pfade und Namen sind fremde Daten: sie werden nur als Text eingesetzt.

import { choiceMenu } from './myaiDownload.js?v=20261223v51';

const API = '/api/library';
const ui = () => window.uiModule;
const state = {place: null, card: null, poll: null};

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

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function button(text, className = '') {
  const node = el('button', className, text);
  node.type = 'button';
  return node;
}

function loadStyles() {
  if (document.getElementById('myai-library-styles')) return;
  const link = document.createElement('link');
  link.id = 'myai-library-styles';
  link.rel = 'stylesheet';
  link.href = '/static/css/library.css?v=20261222v30';
  document.head.append(link);
}

const tell = text => ui()?.showToast?.(text, 5000);
const number = value => Number(value || 0).toLocaleString('de-DE');

/** Where the files lie now (the server's answer), read again. */
export async function libraryPlace() {
  state.place = await call(`${API}/place`);
  return state.place;
}

// ---- „Deine Dateien“ in Einstellungen → Daten ----

export function initLibraryPlace(panel) {
  if (!panel) return;
  loadStyles();
  const card = el('div', 'admin-card myai-library');
  card.id = 'myai-library-card';
  card.hidden = true; // only for the person who manages this device, once the server said where the files lie
  panel.querySelector('.settings-panel-intro')?.after(card);
  state.card = card;
  document.getElementById('settings-modal')?.addEventListener('myai:settings-tab', event => {
    if (event.detail === 'data' && state.place?.job?.state !== 'läuft') void refresh();
  });
  void refresh();
}

async function refresh() {
  try { await libraryPlace(); } catch (_) { return; }
  render();
  const job = state.place.job;
  if (job?.state === 'läuft') follow();
}

function render() {
  const card = state.card, place = state.place;
  if (!card || !place) return;
  card.hidden = false;
  card.replaceChildren();
  card.append(el('h2', '', 'Deine Dateien'));
  if (place.on_phone) {
    // Ablage F: the phone keeps its files in MyAI; one tap puts a copy of all into Documents/MyAI.
    card.append(el('p', 'myai-library-where', 'Auf dem Handy liegen deine Dateien in MyAI.'));
    const actions = el('div', 'myai-library-actions');
    const all = button('Alle Dateien speichern', 'myai-library-primary');
    all.addEventListener('click', () => void saveAllOnPhone(all));
    actions.append(all);
    card.append(actions);
    return;
  }
  if (!place.can_choose) {
    let where = 'Deine Dateien liegen auf deinem PC in MyAI.';
    if (place.kind === 'ordner') where = `Deine Dateien liegen auf deinem PC in: ${place.display}`;
    card.append(el('p', 'myai-library-where', where));
    return;
  }
  const where = el('p', 'myai-library-where');
  where.append('Deine Dateien liegen in: ', el('strong', 'myai-library-path', place.display));
  card.append(where);
  const job = place.job;
  if (job?.state === 'läuft') {
    card.append(progress(job));
    return;
  }
  if (place.state !== 'da') {
    const alert = el('div', 'myai-library-alert');
    alert.setAttribute('role', 'alert');
    alert.append(el('p', '', place.message));
    const again = button('Erneut versuchen', 'myai-library-primary');
    again.addEventListener('click', retry);
    const other = button('Anderen Ort wählen');
    other.addEventListener('click', () => void openChoice());
    alert.append(again, other);
    card.append(alert);
    return;
  }
  if (place.problem) tell(place.problem);
  const actions = el('div', 'myai-library-actions');
  const main = place.kind === 'ordner' ? button('Im Ordner zeigen', 'myai-library-primary') : button('Ort ändern …', 'myai-library-primary');
  main.addEventListener('click', () => (place.kind === 'ordner' ? void showFolder() : void openChoice()));
  const more = button('⋯', 'myai-library-more');
  more.setAttribute('aria-label', 'Mehr zu deinen Dateien');
  more.setAttribute('aria-haspopup', 'menu');
  more.addEventListener('click', event => {
    event.stopPropagation();
    const choices = [];
    if (place.kind === 'ordner') choices.push({label: 'Ort ändern …', run: () => openChoice()});
    choices.push({label: 'Alle Dateien als Ordner speichern …', run: () => openCopy()});
    choiceMenu(more, choices, {label: 'Deine Dateien'});
  });
  actions.append(main, more);
  card.append(actions);
  if (place.kind === 'ordner' && place.counts?.waiting) {
    card.append(el('p', 'myai-library-note', `${number(place.counts.waiting)} Dateien warten noch in MyAI und kommen gleich in den Ordner.`));
  }
}

function progress(job) {
  const box = el('div', 'myai-library-progress');
  const words = job.what === 'kopie' ? 'MyAI speichert eine Kopie' : 'MyAI zieht um';
  box.append(el('p', '', `${words} … ${number(job.done)} von ${number(job.total)} Dateien`));
  const bar = el('progress');
  bar.max = Math.max(1, job.total);
  bar.value = job.done;
  const stop = button('Abbrechen');
  stop.addEventListener('click', async () => {
    stop.disabled = true;
    try { await call(`${API}/move`, {method: 'DELETE'}); } catch (error) { tell(error.message); }
  });
  box.append(bar, stop);
  return box;
}

function follow() {
  clearTimeout(state.poll);
  state.poll = setTimeout(async () => {
    let job;
    try { job = await call(`${API}/move`); } catch (_) { return; }
    if (job.state === 'läuft') {
      if (state.place) state.place.job = job;
      render();
      follow();
      return;
    }
    if (job.message) tell(job.message);
    await refresh();
  }, 400);
}

async function retry() {
  try {
    const answer = await call(`${API}/retry`, {method: 'POST'});
    if (answer.state !== 'da') tell(answer.message);
  } catch (error) { tell(error.message); }
  await refresh();
}

// „Alle Dateien speichern“ am Handy: MyAI names the files, the app takes them one after the other and says
// how far it got („MyAI speichert 12 Dateien …“, then where they lie).
// „Bleiben in MyAI: „seite.html“ und 2 weitere.“ – what „Alle Dateien speichern“ does not hand out (pages as they
// came, files too large for the phone or not on it).
export function stayingText(names, count) {
  if (!count) return '';
  const shown = names.slice(0, 3).map(name => `„${name}“`);
  if (count > shown.length) shown.push(`${(count - shown.length).toLocaleString('de-DE')} weitere`);
  const listed = shown.length > 1 ? `${shown.slice(0, -1).join(', ')} und ${shown.at(-1)}` : shown[0];
  return `Bleiben in MyAI: ${listed}.`;
}

async function saveAllOnPhone(all) {
  all.disabled = true;
  try {
    const series = await call('/api/myai/assistant/downloads/all', {method: 'POST'});
    const staying = stayingText(series.left_out || [], series.left_out_count || 0);
    if (!series.count) { tell(staying || 'Hier sind noch keine Dateien.'); return; }
    const handed = await fetch(`/myai/android/save-all/${encodeURIComponent(series.id)}`, {cache: 'no-store', credentials: 'same-origin'})
      .catch(() => null);
    // An app without this way (an older version) leaves the request to MyAI, which does not know it.
    if (handed?.status !== 202) throw new Error('Die Dateien ließen sich nicht speichern. Bitte MyAI aktualisieren.');
    if (staying) tell(staying);
  } catch (error) {
    tell(error.message);
  } finally {
    all.disabled = false;
  }
}

async function showFolder(upload = null) {
  try {
    await call(`${API}/show`, {method: 'POST', body: upload ? {upload} : {}});
  } catch (error) { tell(error.message); }
}

/** „Im Ordner zeigen“ for one upload, in the „⋯“ of a project file: only when its folder is on this PC. */
export async function canShowInFolder() {
  try {
    const place = state.place || await libraryPlace();
    return place.can_choose && place.kind === 'ordner' && place.state === 'da';
  } catch (_) { return false; }
}

export function showInFolder(upload) {
  return showFolder(upload);
}

// ---- „Wo sollen deine Dateien liegen?“ ----

async function chooser(options) {
  const photos = await import('./photoSearch.js?v=20261224v56');
  return photos.chooseFolder({browse: `${API}/folders/browse`, question: 'Wo sollen deine Dateien liegen?', ...options});
}

export async function openChoice() {
  loadStyles();
  const place = await libraryPlace();
  const offers = place.suggestions || (await call(`${API}/suggestions`)).suggestions;
  const dialog = el('dialog', 'myai-library-dialog');
  dialog.setAttribute('aria-labelledby', 'myai-library-choice-title');
  const title = el('h3', '', 'Wo sollen deine Dateien liegen?');
  title.id = 'myai-library-choice-title';
  const form = el('form');
  form.method = 'dialog';
  const list = el('div', 'myai-library-choices');
  const choices = [];

  function option(value, heading, path, notes, checked) {
    const label = el('label', 'myai-library-choice');
    const input = el('input');
    input.type = 'radio';
    input.name = 'myai-library-where';
    input.value = value;
    input.checked = checked;
    const text = el('span', 'myai-library-choice-text');
    text.append(el('strong', '', heading));
    if (path) text.append(el('span', 'myai-library-choice-path', path));
    notes.forEach(note => text.append(el('small', '', note)));
    label.append(input, text);
    list.append(label);
    choices.push({input, value});
    return {label, text};
  }

  const folders = offers.filter(offer => !(place.kind === 'ordner' && offer.path === place.path));
  let picked = folders[0] || null;
  const first = option('folder-0', 'In einem Ordner auf diesem PC', picked?.display || '', picked?.notes || [], true);
  folders.slice(1).forEach((offer, at) => option(`folder-${at + 1}`, 'Oder hier', offer.display, offer.notes, false));
  const other = button('Anderen Ordner wählen …', 'myai-library-other');
  first.text.append(other);
  const internal = place.kind === 'intern' && place.chosen
    ? null
    : option('intern', 'Nur in MyAI', '', [place.internal_note], false);
  const take = button('Übernehmen', 'myai-library-primary');
  take.type = 'submit';
  const close = button('Abbrechen');
  close.addEventListener('click', () => dialog.close());
  const footer = el('footer');
  footer.append(close, take);
  form.append(list, footer);
  dialog.append(title, form);
  document.body.append(dialog);
  dialog.addEventListener('close', () => dialog.remove());

  other.addEventListener('click', event => {
    event.preventDefault();
    void chooser({
      title: 'Ordner für deine Dateien', takeLabel: 'Diesen Ordner nehmen',
      take: async (path, elsewhere) => {
        const target = await call(`${API}/check`, {method: 'POST', body: {path, elsewhere}});
        picked = {...target, elsewhere};
        const text = first.text;
        text.querySelector('.myai-library-choice-path').textContent = target.display;
        text.querySelectorAll('small').forEach(note => note.remove());
        target.notes.forEach(note => text.insertBefore(el('small', '', note), other));
        choices[0].input.checked = true;
      },
    });
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const chosen = choices.find(choice => choice.input.checked)?.value;
    take.disabled = true;
    try {
      let body;
      if (chosen === 'intern') body = {kind: 'intern'};
      else {
        const offer = chosen === 'folder-0' ? picked : folders[Number(chosen.split('-')[1])];
        body = {kind: 'ordner', path: offer.path, elsewhere: Boolean(offer.elsewhere)};
      }
      const job = await call(`${API}/move`, {method: 'POST', body});
      dialog.close();
      if (job.state !== 'läuft' && job.message) tell(job.message);
      await refresh();
    } catch (error) {
      take.disabled = false;
      tell(error.message);
    }
  });
  dialog.showModal();
  if (!internal && !folders.length) other.click();
}

async function openCopy() {
  await chooser({
    title: 'Alle Dateien als Ordner speichern', takeLabel: 'Hier speichern',
    take: async (path, elsewhere) => {
      await call(`${API}/copy`, {method: 'POST', body: {path, elsewhere}});
      tell('MyAI speichert eine Kopie deiner Dateien. Die Kopie ist nicht geschützt.');
      await refresh();
    },
  });
}
