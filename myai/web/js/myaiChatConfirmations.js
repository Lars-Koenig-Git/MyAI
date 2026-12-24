// A change the model prepared waits for the person's click (A1), e.g. deleting a memory.
// U5 B: the first change of a kind asks „Darf ich … künftig direkt …?“, and every
// change card in the chat offers „Rückgängig“ through the protocol's undo.
import { mountTodoCards } from './myaiChatTodoCards.js?v=20261222v20';
import { mountCalendarCards } from './myaiChatCalendarCards.js?v=20261223v51';
import { mountFileCards } from './myaiChatFiles.js?v=20261223v51';

const API = '/api/myai/assistant/protocol/';
const entryId = /^[a-f0-9]{32}$/;
const NO_TEXT = 'Nicht gemacht. Ab jetzt nur lesen, nichts ändern; umstellen kannst du das unter Einstellungen → Protokoll.';
const REFUSED = 'Nein: nur lesen';
export const ANSWERS = [
  ['always', 'Ja, künftig ohne Fragen', 'myai-permission-always'],
  ['once', 'Nur dieses Mal', 'myai-permission-once'],
  ['no', 'Nein', 'myai-permission-no'],
];

// The whole old and new text, never shortened: read content must not hide behind "…".
// It comes from the protocol while the request waits and is not kept in the chat.
export function detailQuotes(details) {
  if (Array.isArray(details?.fields)) return callWording(details);
  const quotes = [];
  for (const [label, value] of [['Bisher', details?.old], ['Neu', details?.new]]) {
    if (typeof value !== 'string' || !value) continue;
    const quote = document.createElement('blockquote');
    quote.className = 'myai-confirmation-quote';
    quote.textContent = typeof details.new === 'string' ? `${label}: ${value}` : value;
    quotes.push(quote);
  }
  return quotes;
}

// What a connected service would get: each input on its own, so that no value can pose as another.
function callWording(details) {
  const list = document.createElement('dl');
  list.className = 'myai-confirmation-quote myai-confirmation-fields';
  for (const field of details.fields) {
    const name = document.createElement('dt');
    name.textContent = field.label;
    const value = document.createElement('dd');
    value.textContent = field.value;
    list.append(name, value);
  }
  const more = document.createElement('details');
  more.className = 'myai-confirmation-details';
  const summary = document.createElement('summary');
  summary.textContent = 'Details';
  const tool = document.createElement('p');
  tool.textContent = `Beim Dienst: ${details.service_tool}`;
  more.append(summary, tool);
  return [list, more];
}

// A card stays locked until its own request and its whole wording are loaded.
export const NOT_LOADED = 'Wortlaut nicht geladen – unter Einstellungen → Protokoll entscheiden.';

// Sprachmodus E1: the voice reads a ready card with its whole wording
// and a clear „Ja“ right after it answers through the same route as the button.
// Deleting, giving a lasting right and sending mail stay with the button.
export const SPOKEN_MAX = 500;
export const BY_VOICE = {yes: 'per Sprache bestätigt', no: 'per Sprache abgelehnt'};
export const HINTS = {
  delete: 'Zum Löschen tippe bitte auf „Löschen“.',
  send: 'Zum Senden öffne den Entwurf und tippe bitte auf „Senden“.',
  long: 'Der Text ist zu lang zum Vorlesen. Bitte lies ihn im Chat und tippe dort auf den Knopf.',
  button: 'Dafür tippe bitte auf den Knopf auf der Karte.',
  waiting: 'Im Chat wartet eine Karte auf deine Entscheidung. Bitte tippe dort auf den Knopf.',
};
const said = text => String(text || '').trim().replace(/[\s.:]+$/u, '');
const removes = text => /\blösch|\bentfern/iu.test(text);

// What the voice reads for a loaded card: its question and the whole wording, never shortened.
export function spokenOffer(entry, {question, label} = {}) {
  const quotes = [];
  for (const [name, value] of [['Bisher', entry?.details?.old], ['Neu', entry?.details?.new]]) {
    if (typeof value === 'string' && value) quotes.push(typeof entry.details.new === 'string' ? `${name}: ${value}` : value);
  }
  for (const field of entry?.details?.fields || []) quotes.push(`${field.label}: ${field.value}`);
  const ask = typeof entry?.question === 'string' && entry.question;
  const head = ask ? `Soll ich das machen: ${said(entry.summary)}?` : said(question || entry?.summary) + '?';
  const prompt = [head.replace(/\?\?$/, '?'), ...quotes.map(quote => said(quote) + '.')].join(' ');
  const deleting = label === 'Löschen' || removes(entry?.summary) || removes(question);
  let hint = '';
  if (entry?.voice !== true) hint = deleting ? HINTS.delete : HINTS.button;
  else if (prompt.length > SPOKEN_MAX) hint = HINTS.long;
  return {prompt: hint === HINTS.long ? said(ask ? entry.summary : question || entry?.summary) + '.' : prompt,
    voice: !hint, hint};
}

// A card whose request or wording did not load waits for a click: the voice only says so.
const unloaded = () => ({voice: false, prompt: '', hint: HINTS.waiting, isReady: () => false});

function offerReady(card) {
  let settle;
  card.__myaiOffer = new Promise(resolve => { settle = resolve; });
  return settle;
}

// The cards of exactly one turn, found by the ids in its tool events (and its mail drafts),
// each once loaded (or after `timeout`). A card of the turn that is missing or did not load
// in time counts as waiting for a click, so nothing is read without its wording.
export async function spokenOffers(root, events, timeout = 4000) {
  const list = Array.isArray(events) ? events : [];
  const ids = list.map(event => event?.confirmation?.id).filter(id => typeof id === 'string' && entryId.test(id));
  const drafts = list.filter(event => event?.tool === 'manage_mail' && event.mail_draft).map(event => event.mail_draft);
  if (!root || (!ids.length && !drafts.length)) return [];
  const all = [...root.querySelectorAll('.myai-chat-card')].filter(card => card.__myaiOffer);
  const sameDraft = (a, b) => a && b && a.body === b.body && a.to === b.to && a.subject === b.subject;
  const cards = [];
  for (const id of new Set(ids)) cards.push(all.findLast(card => card.dataset?.entryId === id) || null);
  for (const draft of drafts) cards.push(all.findLast(card => sameDraft(card.__myaiDraft, draft)) || null);
  const late = new Promise(resolve => setTimeout(() => resolve(undefined), timeout));
  const offers = await Promise.all(cards.map(card => (card ? Promise.race([card.__myaiOffer, late]) : undefined)));
  return offers.filter(offer => offer !== null).map(offer => offer === undefined ? unloaded() : offer)
    .filter(offer => offer.voice ? offer.isReady() : true);
}

// Every card in the chat that waits for a spoken answer right now, whenever it appeared (also
// one the person typed for): only cards the voice may answer, still open and loaded.
export async function openOffers(root, timeout = 1500) {
  if (!root) return [];
  const cards = [...root.querySelectorAll('.myai-chat-card')].filter(card => card.__myaiOffer && card.isConnected);
  const late = new Promise(resolve => setTimeout(() => resolve(undefined), timeout));
  const offers = await Promise.all(cards.map(card => Promise.race([card.__myaiOffer, late])));
  return offers.filter(offer => offer?.voice === true && offer.isReady());
}

// The card's own request by id, whatever its age; null when it cannot be read.
async function loadEntry(fetchImpl, id) {
  for (const wait of [0, 300]) {
    if (wait) await new Promise(resolve => setTimeout(resolve, wait));
    try {
      const response = await fetchImpl(API + id);
      const data = response.ok ? await response.json() : null;
      if (data?.entry?.id === id) return data.entry;
    } catch {}
  }
  return null;
}

// Shows the request's text; true only if everything the server keeps for it is shown.
function showWording(quotes, entry) {
  const shown = detailQuotes(entry.details);
  quotes.replaceChildren(...shown);
  return entry.details === undefined || shown.length > 0;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

// One protocol read for all cards of a chat that open together. A card whose
// entry is missing from a read made before the card opened reads once more:
// the change may have been made since, and must not show without its text.
let cached = null;
function readEntries(fetchImpl) {
  const entries = fetchImpl(API.slice(0, -1) + '?limit=100')
    .then(response => (response.ok ? response.json() : null))
    .then(data => data?.entries || null)
    .catch(() => null);
  cached = {at: Date.now(), entries};
  return cached;
}
export async function protocolEntries(fetchImpl = (...args) => fetch(...args), ids = []) {
  const asked = Date.now();
  const first = cached && asked - cached.at <= 1500 ? cached : readEntries(fetchImpl);
  const entries = await first.entries;
  if (first.at >= asked || ids.every(id => entries?.some(item => item.id === id))) return entries;
  return (cached && cached.at >= asked ? cached : readEntries(fetchImpl)).entries;
}
function forgetEntries() { cached = null; }

async function post(fetchImpl, path, body) {
  const response = await fetchImpl(API + path, body === undefined ? {method: 'POST'}
    : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const data = await response.json().catch(() => ({}));
  forgetEntries();
  return {response, data};
}

// „Rückgängig“ for one logged change; afterwards the card says so.
export function undoControl(id, {isActive = () => true, fetchImpl = (...args) => fetch(...args), undone = false} = {}) {
  const box = element('span', '', 'myai-undo');
  const status = element('span', undone ? 'Rückgängig gemacht' : '', 'myai-undo-status');
  status.setAttribute('role', 'status');
  if (!undone) {
    const button = element('button', 'Rückgängig', 'myai-undo-button');
    button.type = 'button';
    button.addEventListener('click', async () => {
      button.disabled = true;
      try {
        const {response, data} = await post(fetchImpl, id + '/undo');
        if (!isActive()) return;
        if (response.ok) {
          button.remove(); status.textContent = 'Rückgängig gemacht';
          if (data.package_changed) window.dispatchEvent(new CustomEvent('myai:extension-values', {detail: {}}));
          if (data.board_changed) window.dispatchEvent(new CustomEvent('myai:board-changed'));
          return;
        }
        status.textContent = data.detail || 'Das ging nicht.';
        if (response.status === 409) button.remove(); else button.disabled = false;
      } catch {
        if (isActive()) { status.textContent = 'Das ging nicht.'; button.disabled = false; }
      }
    });
    box.append(button);
  }
  box.append(status);
  return box;
}

const wasUndone = entry => entry?.status === 'rückgängig gemacht';

// Each logged change gets its undo at its own card row, or on a small card of its own.
export function mountUndo(wrap, logs, {isActive = () => true, fetchImpl = (...args) => fetch(...args)} = {}) {
  const items = (logs || []).filter(log => log && entryId.test(log.id || '') && typeof log.summary === 'string').slice(0, 8);
  if (!wrap || !items.length) return;
  void protocolEntries(fetchImpl, items.map(log => log.id)).then(entries => {
    if (!entries || !isActive()) return;
    for (const log of items) {
      const entry = entries.find(item => item.id === log.id);
      if (!entry || (!entry.can_undo && !wasUndone(entry))) continue;
      const control = undoControl(log.id, {isActive, fetchImpl, undone: !entry.can_undo});
      // The row of the change itself: the last one for this item, after rows that only show what was found.
      const host = typeof log.item === 'string' && log.item
        ? [...wrap.querySelectorAll('[data-myai-item]')].findLast(node => node.dataset.myaiItem === log.item) : null;
      if (host) { host.append(control); continue; }
      const card = element('section', '', 'myai-chat-card myai-change-card');
      card.dataset.entryId = log.id;
      card.append(element('p', log.summary, 'myai-change-summary'), control);
      wrap.append(card);
    }
  });
}

export function mountChangeUndo(wrap, toolEvents, options = {}) {
  // A file card carries its own „Rückgängig“ (myaiChatFiles.js).
  mountUndo(wrap, (toolEvents || []).filter(event => event?.exit_code === 0 && event.chat_cards?.kind !== 'file')
    .map(event => event.myai_log), options);
}

function showResults(box, results, cards, options) {
  let logs = results;
  if (Array.isArray(cards) && cards.length) {
    const events = cards.map(chat_cards => ({exit_code: 0, chat_cards}));
    mountTodoCards(box, events, {isActive: options.isActive});
    mountCalendarCards(box, events, {isActive: options.isActive});
    // A new file: its card (once per page; a reloaded answer has it already) with its own „Rückgängig“.
    const files = cards.filter(card => card?.kind === 'file');
    mountFileCards(box, files.filter(card => !document.querySelector(`[data-file-id="${card.id}"]`))
      .map(card => ({exit_code: 0, chat_cards: card, myai_log: (results || []).find(log => log?.item === card.id)})),
    {isActive: options.isActive});
    logs = (results || []).filter(log => !files.some(card => card.id === log?.item));
  }
  mountUndo(box, logs, options);
}

// The line under the answer and a job's card stop saying that this one waits.
function announceDecided(card, id) {
  card.dispatchEvent(new CustomEvent('myai:question-answered', {bubbles: true, detail: {id}}));
}

// „Darf ich … künftig direkt …?“ with three answers; nothing changes before the click.
export function mountQuestion(parent, request, {isActive = () => true, fetchImpl = (...args) => fetch(...args)} = {}) {
  const card = element('section', '', 'myai-chat-card myai-confirmation myai-permission-question');
  card.dataset.entryId = request.id;
  const question = element('p', request.summary, 'myai-confirmation-text myai-permission-text');
  const action = element('p', request.action ? `Jetzt: ${request.action}` : '', 'myai-chat-card-meta myai-permission-action');
  const quotes = element('div');
  const buttons = element('div', '', 'myai-confirmation-actions');
  const status = element('p', '', 'myai-chat-card-meta myai-permission-status');
  status.setAttribute('role', 'status');
  const results = element('div', '', 'myai-permission-results');
  const options = {isActive, fetchImpl};
  let ready = false;
  const offer = offerReady(card);
  // A job's change is one change: „Ja“ or „Nein“, nothing for the time to come.
  const answers = request.once ? [['once', 'Ja, machen', 'myai-permission-once'], ['no', 'Nein', 'myai-permission-no']] : ANSWERS;
  for (const [choice, label, className] of answers) {
    const button = element('button', label, className);
    button.type = 'button';
    button.disabled = true;
    button.addEventListener('click', () => answer(choice));
    buttons.append(button);
  }
  card.append(question, action, quotes, buttons, status, results);
  parent.append(card);

  // `heard`: the words a spoken answer was taken from; the card shows them, so the person sees what the voice did.
  async function answer(choice, via, heard, lasting) {
    if (!ready || buttons.children[0]?.disabled) return {ok: false, text: 'Das ging nicht.'};
    for (const button of buttons.children) button.disabled = true;
    try {
      const {response, data} = await post(fetchImpl, request.id + '/answer', via ? {choice, via} : {choice});
      if (!isActive()) return {ok: false, text: ''};
      if (response.ok) {
        buttons.remove();
        quotes.replaceChildren();
        status.textContent = choice === 'no' ? (data.message || NO_TEXT) : (data.message || data.status || '');
        if (via) {
          const how = choice === 'no' ? BY_VOICE.no : BY_VOICE.yes;
          status.textContent += ` (${how}${heard ? `: „${heard}“` : ''})`;
          if (lasting) status.textContent += ' Dauerhaft erlauben geht nur von Hand: Einstellungen → Protokoll und Rechte.';
        }
        showResults(results, data.results, data.cards, options);
        announceDecided(card, request.id);
        return {ok: true, text: choice === 'no' ? 'In Ordnung, nichts geändert.' : (data.status === 'fehlgeschlagen'
          ? 'Das hat nicht geklappt. Details stehen im Chat.' : 'Erledigt.')};
      }
      status.textContent = data.detail || 'Das ging nicht.';
      if (response.status === 409 || response.status === 404) buttons.remove();
      else for (const button of buttons.children) button.disabled = false;
      return {ok: false, text: data.detail || 'Das ging nicht.'};
    } catch {
      if (!isActive()) return {ok: false, text: ''};
      status.textContent = 'Das ging nicht.';
      for (const button of buttons.children) button.disabled = false;
      return {ok: false, text: 'Das ging nicht.'};
    }
  }

  // An answer given earlier (here, in the protocol or on another card) shows without buttons.
  void loadEntry(fetchImpl, request.id).then(entry => {
    if (!isActive() || !buttons.isConnected) return offer(null);
    if (!entry) { status.textContent = NOT_LOADED; return offer(unloaded()); }
    if (entry.can_answer) {
      if (!showWording(quotes, entry)) { status.textContent = NOT_LOADED; return offer(unloaded()); }
      ready = true;
      for (const button of buttons.children) button.disabled = false;
      const isReady = () => ready && isActive() && buttons.isConnected && !buttons.children[0]?.disabled;
      // A spoken answer is always „Nur dieses Mal“ (also „Ja, künftig“): the lasting right stays with the button / the settings.
      const spoken = spokenOffer(entry);
      return offer({id: request.id, ...spoken, isReady, asksRight: true,
        ...(spoken.voice ? {decide: (yes, how = {}) => answer(yes ? 'once' : 'no', 'voice', how.heard, how.lasting)} : {})});
    }
    offer(null);
    quotes.replaceChildren();
    buttons.remove();
    announceDecided(card, request.id);
    const told = [entry.status, entry.error].filter(Boolean).join(': ');
    status.textContent = entry.status === REFUSED ? NO_TEXT : told.charAt(0).toUpperCase() + told.slice(1);
    if (entry.by_voice) status.textContent += ` (${[REFUSED, 'nicht übernommen'].includes(entry.status) ? BY_VOICE.no : BY_VOICE.yes})`;
    showResults(results, entry.results, entry.cards, options);
  }, () => offer(null));
  return card;
}

// A sign-in that ran out: one sentence and the way to renew it.
function mountReconnect(wrap, toolEvents) {
  const names = new Set((toolEvents || []).map(event => event?.reconnect?.service).filter(name => typeof name === 'string'));
  for (const name of names) {
    const card = element('section', '', 'myai-chat-card myai-confirmation');
    const button = element('button', 'Neu verbinden', 'myai-confirmation-yes');
    button.type = 'button';
    button.addEventListener('click', () => window.dispatchEvent(new CustomEvent('myai:open-connections')));
    const buttons = element('div', '', 'myai-confirmation-actions');
    buttons.append(button);
    card.append(element('p', `Die Anmeldung bei ${name} ist abgelaufen.`, 'myai-confirmation-text'), buttons);
    wrap.append(card);
  }
}

export function mountConfirmations(wrap, toolEvents, {isActive, fetchImpl = (...args) => fetch(...args)} = {}) {
  mountReconnect(wrap, toolEvents);
  const requests = (toolEvents || []).map(event => event.confirmation)
    .filter(item => item && entryId.test(item.id || '') && typeof item.summary === 'string');
  for (const request of requests.slice(0, 4)) {
    if (request.kind === 'ask') { mountQuestion(wrap, request, {isActive, fetchImpl}); continue; }
    const card = document.createElement('section');
    card.className = 'myai-chat-card myai-confirmation';
    card.dataset.entryId = request.id;
    const text = document.createElement('p');
    text.className = 'myai-confirmation-text';
    text.textContent = request.summary;
    const status = document.createElement('p');
    status.className = 'myai-chat-card-meta';
    status.setAttribute('role', 'status');
    const buttons = document.createElement('div');
    buttons.className = 'myai-confirmation-actions';
    const yes = document.createElement('button');
    yes.type = 'button';
    yes.className = 'myai-confirmation-yes';
    yes.textContent = ['Ändern', 'Löschen', 'Anlegen', 'Ergänzen', 'Senden'].includes(request.label) ? request.label : 'Bestätigen';
    const no = document.createElement('button');
    no.type = 'button';
    no.className = 'myai-confirmation-no';
    no.textContent = 'Abbrechen';
    yes.disabled = no.disabled = true;
    let ready = false;
    const offer = offerReady(card);
    buttons.append(yes, no);
    const quotes = document.createElement('div');
    card.append(text, quotes, buttons, status);
    wrap.append(card);
    const offerUndo = undone => card.append(undoControl(request.id, {isActive, fetchImpl, undone}));

    async function decide(path, done, undo, via) {
      if (!ready || yes.disabled) return {ok: false, text: 'Das ging nicht.'};
      yes.disabled = no.disabled = true;
      try {
        const {response, data: body} = await post(fetchImpl, request.id + path, via ? {via} : undefined);
        if (!isActive()) return {ok: false, text: ''};
        if (response.ok) {
          buttons.remove();
          // A connected service says itself where it ran and, for a confirmed search, what came back.
          status.textContent = (body.message || done) + (via ? ` (${undo ? BY_VOICE.yes : BY_VOICE.no})` : '');
          if (typeof body.result_text === 'string') quotes.replaceChildren(...detailQuotes({old: body.result_text}));
          announceDecided(card, request.id);
          // What a service did cannot be taken back from here.
          if (undo && !body.message) offerUndo(false);
          return {ok: true, text: undo ? 'Erledigt.' : 'In Ordnung, nichts geändert.'};
        }
        status.textContent = body.detail || 'Das ging nicht.';
        if (response.status !== 409) yes.disabled = no.disabled = false; else buttons.remove();
        return {ok: false, text: body.detail || 'Das ging nicht.'};
      } catch {
        if (isActive()) { status.textContent = 'Das ging nicht.'; yes.disabled = no.disabled = false; }
        return {ok: false, text: 'Das ging nicht.'};
      }
    }
    yes.addEventListener('click', () => decide('/confirm', 'Erledigt.', true));
    no.addEventListener('click', () => decide('/cancel', 'Abgebrochen. Nichts geändert.', false));
    // A decision made earlier (here or in the protocol) shows without buttons.
    void loadEntry(fetchImpl, request.id).then(entry => {
      if (!isActive() || !buttons.isConnected) return offer(null);
      if (!entry) { status.textContent = NOT_LOADED; return offer(unloaded()); }
      if (entry.can_confirm) {
        if (!showWording(quotes, entry)) { status.textContent = NOT_LOADED; return offer(unloaded()); }
        ready = true;
        yes.disabled = no.disabled = false;
        const isReady = () => ready && isActive() && buttons.isConnected && !yes.disabled;
        const spoken = spokenOffer(entry, {question: request.summary, label: request.label});
        // Only a card the voice may answer gets a way to decide; deleting stays with the button.
        return offer({id: request.id, ...spoken, isReady, ...(spoken.voice ? {decide: agreed => agreed
          ? decide('/confirm', 'Erledigt.', true, 'voice') : decide('/cancel', 'Abgebrochen. Nichts geändert.', false, 'voice')} : {})});
      }
      offer(null);
      buttons.remove();
      announceDecided(card, request.id);
      status.textContent = entry.status + (entry.by_voice
        ? ` (${entry.status === 'abgebrochen' ? BY_VOICE.no : BY_VOICE.yes})` : '');
      if (entry.can_undo || wasUndone(entry)) offerUndo(!entry.can_undo);
    }, () => offer(null));
  }
}

// Questions an automation left while nobody was at the screen appear above the input (U5 B).
export async function showWaitingQuestions(container, {fetchImpl = (...args) => fetch(...args)} = {}) {
  if (!container) return;
  let questions = [];
  try {
    const response = await fetchImpl(API + 'questions');
    if (response.ok) questions = (await response.json()).questions || [];
  } catch {}
  const box = element('div', '', 'myai-permission-waiting');
  box.id = 'myai-permission-waiting';
  const shown = questions.filter(item => entryId.test(item.id || '')).slice(0, 3);
  if (shown.length) {
    box.append(element('p', 'Eine Automation wartet auf deine Erlaubnis:', 'myai-permission-waiting-title'));
    for (const item of shown) {
      mountQuestion(box, {id: item.id, summary: item.question, action: item.summary}, {
        isActive: () => box.isConnected, fetchImpl});
    }
  }
  container.querySelector('#myai-permission-waiting')?.remove();
  if (shown.length) container.append(box);
}
