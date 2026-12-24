// Ehrliche Auskunft über MyAI selbst (Marktprüfung 3.12., Liste 1 Nr. 9 und 11).
// „Was hast du heute gemacht?“ and „Worauf hast du Zugriff?“ get a fixed card built from the
// protocol and the settings, never worded by the model. The chat saves only which card and which
// time span (metadata.self_report, written by the server); the card loads the data when shown.
// Everything is inserted as text, so nothing in an entry can turn into a control.
import { undoControl } from './myaiChatConfirmations.js?v=20261223v51';
import { modelDisplayName } from './myaiModelName.js?v=20261210v11';

const API = '/api/myai/assistant/self/';
const SPAN_TITLE = {today: 'heute', yesterday: 'gestern', recent: 'in den letzten 7 Tagen'};
const MOMENT = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z$/;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function button(text, className, onClick) {
  const node = element('button', className, text);
  node.type = 'button';
  node.addEventListener('click', onClick);
  return node;
}

async function load(fetchImpl, path) {
  const response = await fetchImpl(API + path, {cache: 'no-store', credentials: 'same-origin'});
  if (!response.ok) throw new Error(String(response.status));
  return response.json();
}

// The time, and the date as well when it is not today.
function clock(value, now = new Date()) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  const today = date.toDateString() === now.toDateString();
  return date.toLocaleString('de-DE', today ? {hour: '2-digit', minute: '2-digit'}
    : {day: 'numeric', month: 'numeric', hour: '2-digit', minute: '2-digit'}) + ' Uhr';
}

const yes = value => (value ? 'ja' : 'nein');

function row(list, label, value) {
  const item = element('li', 'myai-self-row');
  item.append(element('span', 'myai-self-label', label), element('span', 'myai-self-value', value));
  list.append(item);
  return item;
}

function section(card, title) {
  const box = element('section', 'myai-self-section');
  box.append(element('h4', '', title));
  const list = element('ul', 'myai-self-list');
  box.append(list);
  card.append(box);
  return list;
}

// The access card: rights with their four states, mailboxes and calendars, web, memory, models
// and what leaves the device. Only names and switches; the server never sends keys or mail text.
export function renderAccess(card, data, {openSettings} = {}) {
  const name = typeof data?.name === 'string' && data.name ? data.name : 'MyAI';
  card.replaceChildren(element('strong', 'myai-self-title', `Was ${name} darf`),
    element('small', 'myai-self-source', 'Direkt aus deinen Einstellungen, nicht von der KI formuliert.'));
  const rights = section(card, 'Selbst ändern');
  for (const right of data.rights || []) row(rights, right.label, right.text).dataset.state = right.state;
  row(rights, 'Mails senden, Termine in verbundenen Kalendern',
    'Nur nach deinem Klick (Mails: außer einer Abwesenheit, die du einrichtest)');

  const mail = section(card, 'Mails');
  const accounts = data.mail?.accounts || [];
  if (!accounts.length) row(mail, 'Postfach', 'Keins verbunden');
  for (const account of accounts) {
    row(mail, `${account.label} (${account.provider})`,
      // Drafts need only reading; sending is its own right and waits for a click (or is an Abwesenheit set up).
      `Lesen: ${yes(data.mail.read)} · Antworten vorbereiten: ${yes(data.mail.read)} · `
      + `Senden: ${account.send ? 'nur nach deinem Klick oder als deine Abwesenheit' : 'nicht freigegeben'} · Aufräumen: ${yes(account.tidy)}`);
  }

  const calendars = section(card, 'Verbundene Kalender');
  if (!(data.calendars || []).length) row(calendars, 'Kalender', 'Keiner verbunden');
  for (const calendar of data.calendars || []) {
    row(calendars, `${calendar.label} (${calendar.provider})`,
      `Lesen: ja · Termine eintragen nach deinem Klick: ${yes(calendar.prepare)}`);
  }

  const more = section(card, 'Web und Erinnerungen');
  row(more, 'Im Web suchen und Seiten lesen', data.web?.on ? (data.web.search ? 'an' : 'an (noch kein Suchdienst eingerichtet)') : 'aus');
  row(more, 'Erinnerungen nutzen', data.memory ? 'an' : 'aus');

  const models = section(card, 'KI-Modell');
  if (!(data.models || []).length) row(models, 'KI', 'Noch keine verbunden');
  for (const model of data.models || []) {
    // EI2: der lesbare Modellname wie in der Modellwahl („Gemini Synthetic Flash (OpenRouter)“), die Kennung im Tooltip.
    const name = model.model ? `${modelDisplayName(model.model)} (${model.label})` : model.label;
    const line = row(models, model.use && model.use !== 'Chat' ? `${model.use}: ${name}` : name, model.where_text);
    if (model.model) line.title = model.model;
  }

  if ((data.services || []).length) {
    const services = section(card, 'Verbundene Dienste');
    for (const service of data.services) {
      row(services, service.label, service.granted
        ? `darf ${service.rights.join(', ')} · ändern und senden erst nach deinem Klick` : 'nichts freigegeben');
    }
  }
  if ((data.devices || []).length) {
    const devices = section(card, 'Verbundene Geräte');
    row(devices, data.devices.join(', '), 'Daten und Schlüssel werden abgeglichen');
  }

  const leaves = section(card, 'Was dein Gerät verlässt');
  for (const line of data.leaves || []) leaves.append(element('li', 'myai-self-line', line));
  if (openSettings) {
    // Which services are connected, and where to set them up, is the page „Verbindungen“.
    card.append(button('Alle Verbindungen ansehen', 'myai-self-open', () => openSettings('connections')),
      button('Einstellungen öffnen', 'myai-self-open', () => openSettings('protocol')));
  }
  return card;
}

// The activity card: each change from the protocol with its own „Rückgängig“.
// Where each kind of waiting request is decided.
const WAITING = [
  ['protocol', 'Im Protokoll entscheiden', 'protocol'],
  ['mail', 'Zu den Mails', 'mail'],
  ['device', 'Neues Gerät ansehen', 'account'],
];

export function renderActivity(card, data, report, {openSettings, openMail, isActive = () => true, fetchImpl} = {}) {
  const span = SPAN_TITLE[report.span] ? report.span : 'recent';
  card.replaceChildren(element('strong', 'myai-self-title', `Was ich ${SPAN_TITLE[span]} für dich erledigt habe`),
    element('small', 'myai-self-source', `Aus dem Protokoll, Stand ${clock(report.until)}.`));
  const items = Array.isArray(data?.items) ? data.items : [];
  const list = element('ul', 'myai-self-list myai-activity-items');
  for (const item of items.slice(0, 30)) {
    const line = element('li', 'myai-activity-item');
    line.dataset.myaiItem = String(item.id || '');
    const text = element('span', 'myai-activity-text');
    text.append(element('span', 'myai-activity-when', clock(item.at)),
      document.createTextNode(' ' + String(item.text || '')));
    line.append(text);
    if (item.status && item.status !== 'ausgeführt' && !item.undone) line.append(element('span', 'myai-activity-status', item.status));
    if (/^[a-f0-9]{32}$/.test(item.id || '') && (item.can_undo || item.undone)) {
      line.append(undoControl(item.id, {isActive, fetchImpl, undone: !item.can_undo}));
    }
    list.append(line);
  }
  if (!items.length) list.append(element('li', 'myai-self-line', 'Keine Änderungen in dieser Zeit.'));
  card.append(list);
  const waiting = data?.waiting && typeof data.waiting === 'object' ? data.waiting : {};
  const total = Number(waiting.total) || 0;
  if (total) {
    const box = element('div', 'myai-self-waiting');
    box.append(element('p', '', total === 1 ? 'Eine Anfrage wartet auf deine Freigabe.' : `${total} Anfragen warten auf deine Freigabe.`));
    const actions = element('div', 'myai-self-actions');
    for (const [kind, label, target] of WAITING) {
      if (!Number(waiting[kind])) continue;
      const go = target === 'mail' ? openMail : openSettings && (() => openSettings(target));
      if (go) actions.append(button(label, 'myai-self-open myai-self-waiting-open', go));
    }
    box.append(actions);
    card.append(box);
  }
  if (openSettings) card.append(button('Ganzes Protokoll öffnen', 'myai-self-open', () => openSettings('protocol')));
  return card;
}

// A valid self_report saved by the server, or null; anything else shows no card.
export function savedReport(message) {
  const report = message?.role === 'assistant' ? message.metadata?.self_report : null;
  if (!report || typeof report !== 'object') return null;
  if (report.kind === 'access') return {kind: 'access'};
  if (report.kind === 'activity' && MOMENT.test(report.since || '') && MOMENT.test(report.until || '')) {
    return {kind: 'activity', span: SPAN_TITLE[report.span] ? report.span : 'recent', since: report.since, until: report.until};
  }
  return null;
}

export function mountSelfReport(wrap, message, {isActive = () => true, fetchImpl = (...args) => fetch(...args), openSettings,
  openMail} = {}) {
  const report = savedReport(message);
  if (!wrap || !report) return null;
  const card = element('section', `myai-chat-card myai-self-card myai-self-${report.kind}`);
  card.dataset.selfReport = report.kind;
  card.append(element('p', 'myai-self-loading', 'Wird geladen …'));
  wrap.append(card);
  const path = report.kind === 'access' ? 'access'
    : `activity?${new URLSearchParams({since: report.since, until: report.until})}`;
  void load(fetchImpl, path).then(data => {
    if (!isActive()) return;
    if (report.kind === 'access') renderAccess(card, data, {openSettings});
    else renderActivity(card, data, report, {openSettings, openMail, isActive, fetchImpl});
  }).catch(() => {
    if (!isActive()) return;
    card.replaceChildren(element('p', 'myai-self-loading',
      'Konnte gerade nicht geladen werden. Alles steht auch unter Einstellungen → Protokoll und Rechte.'));
  });
  return card;
}

// „Was MyAI darf“ from Einstellungen → Protokoll und Rechte: the same card in a window, also without a chat model.
export async function showAccess(body, {fetchImpl = (...args) => fetch(...args), openSettings, title} = {}) {
  if (!body) return;
  const card = element('section', 'myai-self-card myai-self-access');
  card.dataset.selfReport = 'access';
  card.append(element('p', 'myai-self-loading', 'Wird geladen …'));
  body.replaceChildren(card);
  try {
    const data = await load(fetchImpl, 'access');
    renderAccess(card, data, {openSettings});
    if (title && data?.name) title.textContent = `Was ${data.name} darf`;
  } catch {
    card.replaceChildren(element('p', 'myai-self-loading', 'Konnte gerade nicht geladen werden. Bitte gleich noch einmal versuchen.'));
  }
}
