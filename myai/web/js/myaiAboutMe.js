// „Über dich“ auf der Seite „Wissen und Verhalten“ (myaiBrain.js): was die Person geschrieben hat, was MyAI im Hintergrund über sie
// lernt (myai/about_me.py), und was es sich merken soll. Jede Zeile lässt sich ändern oder löschen, MyAI schreibt
// nicht darüber; „Was ist neu?“ zeigt MyAIs letzten Blick mit „Rückgängig“. Vor einer neuen Zeile oder Erinnerung
// fragt MyAI („Darf ich mir das merken?“: eine Liste auf der Seite und einmal gesammelt im Chat); je Thema wählt die
// Person Fragen, Automatisch oder Nie. „Nichts über mich mitgeben“ gilt je Chat (Menü des Chats, Gehirn am
// Eingabefeld). Ohne Modell für „Automatisch lernen“ steht dort „Modell wählen“ (myaiLearn.js). Alle Texte werden nur
// als Text eingesetzt.

import { choiceMenu } from './myaiDownload.js?v=20261223v51';
import { ago, changeText } from './myaiProjectSheet.js?v=20261223v51';
import { learnChooser } from './myaiLearn.js?v=20261223v51';

const ui = () => import('./ui.js?v=20261223v51');
const API = '/api/myai/about-me';
const MORE = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="5" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="19" cy="12" r="1.4"/></svg>';
const SWITCHES = [
  ['use', 'Was du geschrieben hast'],
  ['learn', 'Aus deinen Nachrichten lernen'],
  ['projects', 'In Chats von Projekten mitgeben'],
];
// Ohne Modell für „Automatisch lernen“.
const NO_MODEL = 'Damit MyAI auch von selbst aus deinen Chats lernt, wähle ein Modell dafür.';
const MODES = [['ask', 'Fragen'], ['auto', 'Automatisch'], ['never', 'Nie']];

// Was „Nichts über mich mitgeben“ bedeutet, genau so wie der Server es hält (myai/assistant.py, myai/about_me.py,
// myai/project_sheet.py): nichts davon geht mit, MyAI merkt sich nichts daraus.
export const QUIET_TEXT = 'Was MyAI über dich weiß und das Projektblatt gehen nicht mit. MyAI merkt sich aus diesem Chat nichts.';
const QUIET_ON = `Nichts über mich mitgeben: ${QUIET_TEXT}`;

// Chats mit „Nichts über mich mitgeben“, für das Menü der Chats und das Gehirn am Eingabefeld.
const quietChats = new Set();
window.__myaiQuietChats = quietChats;

let data = null;
let turn = 0;

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

async function call(url, {method = 'GET', body = null} = {}) {
  const response = await fetch(url, {
    method, cache: 'no-store', credentials: 'same-origin',
    ...(body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {}),
  });
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(typeof answer.detail === 'string' ? answer.detail : 'Das hat gerade nicht geklappt. Bitte noch einmal versuchen.');
  }
  return answer;
}

async function tell(text) { (await ui()).showToast(text); }
async function fail(error) { (await ui()).showError(error?.message || String(error)); }
async function undoable(text, back) {
  (await ui()).showUndoToast(text, async () => {
    try { await back(); await load(); await tell('Wieder wie vorher.'); } catch (error) { await fail(error); }
  });
}

function moreButton(label) {
  const button = el('button', 'myai-pv-more');
  button.type = 'button';
  button.innerHTML = MORE;
  button.setAttribute('aria-label', label);
  return button;
}

/** Lädt die Seite und zeichnet beide Teile und die Schalter neu. */
export async function load() {
  const mine = ++turn;
  try {
    data = await call(API);
  } catch (_) {
    return;  // ohne Recht darauf bleibt die Seite leer
  }
  if (mine !== turn) return;
  quietChats.clear();
  for (const id of data.quiet) quietChats.add(id);
  render();
  renderQuestions();
  renderSettings();
  window.dispatchEvent(new CustomEvent('myai:about-changed'));
}

/** Was der Server zuletzt gesagt hat, oder null. */
export const aboutData = () => data;

function render() {
  document.getElementById('myai-about-me').replaceChildren(learnedPart());
}

/** „Was du geschrieben hast“: ein Feld, ein Knopf. MyAI ändert daran nichts. */
export function minePart() {
  if (!data) return [];
  const field = el('textarea', 'myai-about-text');
  field.id = 'myai-about-mine-text';
  field.rows = 4;
  field.maxLength = 2000;
  // Was die Person gerade schreibt, bleibt stehen, wenn die Seite neu gezeichnet wird.
  const before = document.getElementById('myai-about-mine-text');
  field.defaultValue = data.mine;
  if (before && before.value !== before.defaultValue) field.value = before.value;
  field.placeholder = 'Zum Beispiel: Ich bin Lehrerin. Duz mich und antworte kurz.';
  field.setAttribute('aria-label', 'Was MyAI über dich wissen soll');
  const save = el('button', 'confirm-btn confirm-btn-primary', 'Speichern');
  save.type = 'button';
  save.id = 'myai-about-mine-save';
  save.addEventListener('click', async () => {
    save.disabled = true;
    try {
      const answer = await call(`${API}/mine`, {method: 'PUT', body: {text: field.value}});
      field.defaultValue = field.value;
      await load();
      await undoable('Gespeichert.', () => call(`${API}/mine`, {method: 'PUT', body: {text: answer.before}}));
    } catch (error) { await fail(error); save.disabled = false; }
  });
  return [field, el('p', '', 'Das liegt auf diesem Gerät und geht mit jeder Nachricht an das Modell, das antwortet.'), save];
}

// Teil 2: MyAIs Zeilen, je mit ⋯; darunter „Was ist neu?“.
function learnedPart() {
  const part = el('div', 'myai-about-part');
  part.id = 'myai-about-learned';
  const head = el('div', 'myai-pv-sheet-head');
  const more = moreButton('Mehr zu „Was MyAI von dir gelernt hat“');
  more.id = 'myai-about-more';
  head.append(el('h3', 'myai-about-title', 'Was MyAI von dir gelernt hat'), more);
  const status = el('p', 'myai-pv-status');
  status.id = 'myai-about-status';
  status.setAttribute('role', 'status');
  status.textContent = !data.switches.learn ? 'MyAI lernt gerade nichts dazu.'
    : data.busy ? 'MyAI sieht gerade nach …'
    : !data.model ? NO_MODEL
    : data.updated ? `Zuletzt aktualisiert ${ago(data.updated)}`
    : '';
  part.append(head, status);
  if (data.switches.learn && !data.model) part.append(modelButton('myai-about-learn-on'));
  if (!data.lines.length) {
    if (data.model) part.append(el('p', 'myai-pv-none', 'Hier steht bald, was MyAI aus deinen Nachrichten über dich weiß.'));
  } else {
    const list = el('ul', 'myai-pv-sheet-list');
    for (const line of data.lines) list.append(row(line));
    part.append(list);
  }
  if (data.changes.length) part.append(changes());
  more.addEventListener('click', event => {
    event.stopPropagation();
    choiceMenu(more, [
      ...(data.switches.learn ? [{label: 'Jetzt aktualisieren', run: refresh}] : []),
      {label: data.switches.learn ? 'Nichts mehr dazulernen' : 'Wieder dazulernen', run: () => setAboutSwitch('learn', !data.switches.learn)},
    ], {label: 'Was MyAI von dir gelernt hat'});
  });
  return part;
}

// O1 Paket 5a: ohne Modell gleich hier eines wählen, mit einer kleinen Auswahl (myaiLearn.js).
function modelButton(id, label = 'Modell wählen') {
  const on = el('button', `myai-project-btn${data.model ? '' : ' is-primary'} myai-learn-open`, label);
  on.type = 'button';
  on.id = id;
  on.addEventListener('click', () => {
    on.replaceWith(learnChooser({where: 'about', onDone: () => { void load(); }}));
  });
  return on;
}

function row(line) {
  const node = el('li', 'myai-pv-sheet-line');
  node.dataset.aboutKey = line.key;
  if (line.by === 'you') node.classList.add('is-yours');
  if (line.gone) node.classList.add('is-gone');
  const words = el('p', 'myai-pv-sheet-text');
  words.append(el('strong', '', line.name));
  if (line.text) words.append(` – ${line.text}`);
  if (line.by === 'you') words.append(' ', el('small', '', 'von dir'));
  // Nur, wo ein gespeichertes Datum da ist: von dir „geändert“, von MyAI „gelernt“.
  const when = line.at ? ago(line.at) : '';
  if (when) words.append(' ', el('small', 'myai-about-line-at', `${line.by === 'you' ? 'geändert' : 'gelernt'} ${when}`));
  if (line.gone) words.append(' ', el('small', '', 'Zeile gelöscht'));
  const menu = moreButton(`Mehr zu „${line.name}“`);
  menu.addEventListener('click', event => {
    event.stopPropagation();
    const choices = [];
    if (!line.gone) choices.push({label: 'Ändern', run: () => edit(node, words, line)});
    if (!line.gone) choices.push({label: 'Löschen', run: () => change(line, {state: 'gone'})});
    if (line.by === 'you' || line.gone) choices.push({label: 'MyAI darf wieder schreiben', run: () => change(line, {state: 'off'})});
    choiceMenu(menu, choices, {label: `„${line.name}“`});
  });
  node.append(words, menu);
  return node;
}

function edit(node, words, line) {
  const form = el('form', 'myai-pv-sheet-edit');
  const input = el('textarea');
  input.rows = 2;
  input.maxLength = 160;
  input.value = line.text || '';
  input.setAttribute('aria-label', `Neue Zeile für „${line.name}“`);
  const save = el('button', 'myai-project-btn is-primary', 'Speichern');
  save.type = 'submit';
  const cancel = el('button', 'myai-project-btn', 'Abbrechen');
  cancel.type = 'button';
  const actions = el('div', 'myai-pv-sheet-actions');
  actions.append(save, cancel);
  form.append(input, actions);
  words.replaceWith(form);
  node.querySelector('.myai-pv-more').hidden = true;
  input.focus();
  cancel.addEventListener('click', render);
  input.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); form.requestSubmit(); }
    if (event.key === 'Escape') render();
  });
  form.addEventListener('submit', event => {
    event.preventDefault();
    const value = input.value.trim();
    if (!value) { input.focus(); return; }
    save.disabled = true;
    void change(line, {state: 'set', text: value});
  });
}

async function change(line, wanted) {
  let answer;
  try {
    answer = await call(`${API}/lines/${encodeURIComponent(line.key)}`, {method: 'PUT', body: wanted});
  } catch (error) { await fail(error); render(); return; }
  await load();
  const said = wanted.state === 'set' ? `„${line.name}“ geändert. MyAI schreibt nicht darüber.`
    : wanted.state === 'gone' ? `„${line.name}“ gelöscht. MyAI schreibt es nicht wieder.`
    : `MyAI schreibt „${line.name}“ wieder selbst.`;
  await undoable(said, () => call(`${API}/lines/${encodeURIComponent(line.key)}/back`, {method: 'POST', body: {before: answer.before}}));
}

function changes() {
  const box = el('details', 'myai-pv-sheet-changes');
  box.id = 'myai-about-changes';
  const list = el('ul');
  for (const item of data.changes) list.append(el('li', '', changeText(item)));
  const undo = el('button', 'myai-project-btn', 'Rückgängig');
  undo.type = 'button';
  undo.id = 'myai-about-undo';
  undo.addEventListener('click', async () => {
    undo.disabled = true;
    try {
      await call(`${API}/undo`, {method: 'POST', body: {at: data.change_at}});
      await load();
      await tell('Was MyAI zuletzt gelernt hat, ist rückgängig gemacht.');
    } catch (error) { await fail(error); undo.disabled = false; }
  });
  box.append(el('summary', '', `Was ist neu? (${data.changes.length})`), list, undo);
  return box;
}

async function refresh() {
  const status = document.getElementById('myai-about-status');
  if (status) status.textContent = 'MyAI sieht gerade nach …';
  try {
    const done = await call(`${API}/refresh`, {method: 'POST'});
    await load();
    await tell(!done.model ? NO_MODEL
      : done.asked ? 'Aktualisiert. Oben fragt MyAI, was es sich merken darf.'
      : done.changed ? 'Aktualisiert.' : 'Schon aktuell, nichts Neues.');
  } catch (error) { await load(); await fail(error); }
}

/** Schaltet „Was du geschrieben hast“, das Lernen oder die Projekte, mit Rückgängig. */
export async function setAboutSwitch(key, on) {
  if (!data) await load();
  try {
    const answer = await call(`${API}/switches/${encodeURIComponent(key)}`, {method: 'PUT', body: {on}});
    await load();
    await undoable(`${SWITCHES.find(([id]) => id === key)[1]}: ${on ? 'an' : 'aus'}.`,
      () => call(`${API}/switches/${encodeURIComponent(key)}`, {method: 'PUT', body: {on: answer.before}}));
  } catch (error) { await fail(error); await load(); }
}

async function setMode({key, name}, mode) {
  const url = `${API}/modes/${encodeURIComponent(key)}`;
  try {
    const answer = await call(url, {method: 'PUT', body: {mode}});
    await load();
    await undoable(`${name}: ${MODES.find(([id]) => id === mode)[1]}.`,
      // Rückgängig bringt auch zurück, was mit „Nie“ verschwunden ist.
      () => call(url, {method: 'PUT', body: {mode: answer.before, back: answer.went, back_asked: answer.asked}}));
  } catch (error) { await fail(error); await load(); }
}

// „Darf ich mir das merken?“: oben in „Was MyAI sich gemerkt hat“ je Frage ein Satz, seit wann sie wartet und zwei Knöpfe,
// dazu der Punkt am Gehirn im Seitenmenü. Auf der Startseite steht sie unter „Wartet auf dich“ (myaiWaiting.js).
function renderQuestions() {
  const count = data.asked.length;
  document.getElementById('myai-about-asked')?.replaceChildren(...data.asked.map(asked => {
    const node = question(asked);
    node.querySelector('.memory-item-text').after(el('small', 'myai-about-asked-at', `Gefragt ${ago(new Date(asked.at / 1000).toISOString())}`));
    return node;
  }));
  const section = document.getElementById('myai-about-questions');
  if (section) section.hidden = !count;
  document.getElementById('myai-brain-dot')?.classList.toggle('visible', count > 0);
}

// Eine Frage mit „Merken“ und „Nein“; `done(accept)`, wenn sie beantwortet ist.
function question(asked, done = () => {}) {
  const node = el('article', 'memory-suggestion-item');
  node.dataset.askedKey = asked.key;
  const words = el('p', 'memory-item-text');
  words.append(el('strong', '', asked.name), ` – ${asked.text}`);
  const buttons = el('div', 'memory-suggestion-actions');
  for (const [accept, label] of [[true, 'Merken'], [false, 'Nein']]) {
    const button = el('button', accept ? 'memory-item-btn save' : 'memory-item-btn', label);
    button.type = 'button';
    button.addEventListener('click', async () => {
      for (const other of buttons.children) other.disabled = true;
      try {
        await call(`${API}/asked/${encodeURIComponent(asked.key)}`, {method: 'POST', body: {accept, text: asked.text}});
        done(accept);
        await tell(accept ? 'Gemerkt.' : 'Nicht gemerkt.');
        if (accept) window.memoryModule?.loadMemories();
      } catch (error) {
        for (const other of buttons.children) other.disabled = false;
        await fail(error);
      }
      await load();
    });
    buttons.append(button);
  }
  node.append(words, buttons);
  return node;
}

// Im Chat: was MyAI inzwischen fragt, einmal gesammelt unter der Antwort. Nicht in einem Chat mit „Nichts über mich mitgeben“.
const SHOWN = 'myai-asked-in-chat';
const IN_CHAT = 3;
function askInChat() {
  const box = document.getElementById('chat-history');
  const id = window.sessionModule?.getCurrentSessionId?.();
  if (!data?.asked.length || !box?.checkVisibility() || quietChats.has(id) || document.getElementById('incognito-toggle')?.checked) return;
  let shown = [];
  try { shown = JSON.parse(localStorage.getItem(SHOWN)) || []; } catch (_) { /* dann fragt MyAI noch einmal */ }
  const mark = asked => `${asked.key}@${asked.at}`;
  const fresh = data.asked.filter(asked => !shown.includes(mark(asked)));
  if (!fresh.length) return;
  try { localStorage.setItem(SHOWN, JSON.stringify(data.asked.map(mark))); } catch (_) { return; }
  const card = el('section', 'myai-chat-card myai-memory-ask');
  card.append(el('strong', '', 'Darf ich mir das merken?'));
  for (const asked of fresh.slice(0, IN_CHAT)) {
    const node = question(asked, accept => {
      node.querySelector('.memory-suggestion-actions').replaceWith(el('small', 'myai-chat-card-meta', accept ? 'Gemerkt.' : 'Nicht gemerkt.'));
    });
    card.append(node);
  }
  if (fresh.length > IN_CHAT) {
    const all = el('button', '', `Alle ${data.asked.length} Fragen ansehen`);
    all.type = 'button';
    all.addEventListener('click', openPage);
    card.append(all);
  }
  box.append(card);
  card.scrollIntoView?.({block: 'nearest'});
}

function openPage() {
  window.__myaiOpenBrain?.('memory');
}

// Seite „Was MyAI sich merken soll“: lernen oder nicht, das eigene Feld, die Themen und das Modell dazu.
function renderSettings() {
  const root = document.getElementById('myai-about-me-settings');
  if (!root || !data) return;
  const card = el('div', 'admin-card myai-about-settings');
  const learn = el('label', 'myai-about-switch');
  learn.dataset.aboutSwitch = 'learn';
  const box = el('span', 'admin-switch');
  const input = el('input');
  input.type = 'checkbox';
  input.id = 'myai-about-switch-learn';
  input.checked = data.switches.learn;
  input.addEventListener('change', () => setAboutSwitch('learn', input.checked));
  box.append(input, el('span', 'admin-slider'));
  learn.append(el('span', '', SWITCHES.find(([key]) => key === 'learn')[1]), box);
  card.append(learn, ...modelPart(), ...wishPart());
  card.append(el('h3', 'myai-about-settings-sub', 'Darf MyAI sich das merken?'),
    el('p', 'admin-toggle-sub', 'Lege für jedes Thema fest, ob MyAI dich vorher fragt, es sich automatisch merkt oder nie.'));
  for (const place of data.modes) {
    const line = el('label', 'myai-about-mode');
    line.dataset.aboutMode = place.key;
    const choice = el('select', 'myai-brain-choice');
    for (const [value, name] of MODES) choice.append(new Option(name, value, false, value === place.mode));
    choice.addEventListener('change', () => setMode(place, choice.value));
    line.append(el('span', '', place.name), choice);
    card.append(line);
  }
  const never = el('details', 'myai-about-never');
  never.id = 'myai-about-never';
  never.append(el('summary', '', 'Was MyAI sich nie von selbst merkt'));
  const list = el('ul');
  for (const item of data.never) list.append(el('li', '', item));
  never.append(list);
  card.append(never);
  root.replaceChildren(card);
}

// Wer im Hintergrund mitliest. Ohne Modell liest niemand mit: das steht hier, mit dem Knopf dazu.
function modelPart() {
  if (!data.switches.learn) return [];
  const on = modelButton('myai-about-learn-model', data.model ? 'Anderes Modell wählen' : 'Modell wählen');
  return [el('p', 'admin-toggle-sub', data.model ? 'Ein Modell liest im Hintergrund mit und schlägt vor, was MyAI sich merken könnte.' : NO_MODEL), on];
}

// „Was soll MyAI sich merken und was nicht?“: das sagt die Person dem Modell, das im Hintergrund mitliest.
function wishPart() {
  const title = el('h3', 'myai-about-settings-sub', 'Was soll MyAI sich merken und was nicht?');
  title.id = 'myai-about-wish-title';
  const field = el('textarea', 'myai-about-text');
  field.id = 'myai-about-wish';
  field.rows = 3;
  field.maxLength = 1000;
  field.placeholder = 'Zum Beispiel: Alles zu meiner Forschung, nichts über Nachbarn.';
  field.setAttribute('aria-labelledby', title.id);
  const before = document.getElementById('myai-about-wish');
  field.defaultValue = data.wish;
  if (before && before.value !== before.defaultValue) field.value = before.value;
  const save = el('button', 'confirm-btn confirm-btn-primary', 'Speichern');
  save.type = 'button';
  save.id = 'myai-about-wish-save';
  save.addEventListener('click', async () => {
    save.disabled = true;
    try {
      const answer = await call(`${API}/wish`, {method: 'PUT', body: {text: field.value}});
      field.defaultValue = field.value;
      await load();
      await undoable('Gespeichert.', () => call(`${API}/wish`, {method: 'PUT', body: {text: answer.before}}));
    } catch (error) { await fail(error); save.disabled = false; }
  });
  // Themen hier, die Arbeitsweise dort.
  const note = el('p', 'admin-toggle-sub', 'Hier nennst du Themen. Wie MyAI daraus Sätze macht, steht unter „Weitere Anweisungen“: ');
  const there = el('button', 'myai-brain-link', 'Merken aus deinen Chats →');
  there.type = 'button';
  there.id = 'myai-about-wish-prompt';
  there.addEventListener('click', () => window.__myaiOpenPrompt?.('learn'));
  note.append(there);
  return [title, note, field, save];
}

/** „Nichts über mich mitgeben“ für einen Chat an- oder ausschalten, mit Rückgängig. */
export async function setQuietChat(sessionId, on) {
  try {
    const answer = await call(`${API}/chats/${encodeURIComponent(sessionId)}`, {method: 'PUT', body: {on}});
    const mark = value => {
      if (value) quietChats.add(sessionId); else quietChats.delete(sessionId);
      window.__myaiRefreshContext?.();
    };
    mark(on);
    await undoable(on ? QUIET_ON : 'In diesem Chat geht wieder mit, was MyAI über dich weiß.', async () => {
      await call(`${API}/chats/${encodeURIComponent(sessionId)}`, {method: 'PUT', body: {on: answer.before}});
      mark(answer.before);
    });
  } catch (error) { await fail(error); }
}
window.__myaiSetQuietChat = setQuietChat;
window.__myaiMarkQuietChat = (sessionId, on) => {
  if (!sessionId) return;
  if (on) quietChats.add(sessionId); else quietChats.delete(sessionId);
  window.__myaiRefreshContext?.();
};
window.__myaiQuietText = QUIET_TEXT;
// Der Punkt am Gehirn (myaiContext.js).
window.__myaiAboutUse = () => data?.switches.use;

document.getElementById('myai-memory-asking')?.addEventListener('click', () => window.__myaiOpenBrain?.('rules'));
// Nach einer Antwort nachsehen, ob MyAI inzwischen etwas fragt.
window.addEventListener('myai:reply-finished', async () => {
  if (!data) return;
  await load();
  askInChat();
});
// Auf der Startseite nachsehen, ob MyAI inzwischen etwas fragt; nicht, während die Seite selbst offen ist.
window.addEventListener('myai:welcome-shown', () => {
  if (data && !document.getElementById('myai-about-me')?.checkVisibility()) void load();
});
// Beim Start schon wissen, in welchen Chats nichts mitgeht (Menü der Chats, Gehirn am Eingabefeld) und was MyAI fragt.
void load();
