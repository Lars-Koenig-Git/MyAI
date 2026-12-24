// What MyAI costs: under each answer, per chat (⋯), before a research or an automation as an estimate, and
// with the OpenRouter credit under Einstellungen → Modelle; a note above the input box when the credit
// runs low. The server asks OpenRouter at most every five minutes and counts only numbers; this page
// shows checked numbers and nothing else of the answer.

import { bindMenuDismiss } from './escMenuStack.js?v=20261223v51';

const API = '/api/myai/assistant/costs';
const HIDDEN_KEY = 'myai-credit-note-hidden';
const twoDigits = new Intl.NumberFormat('de-DE', {minimumFractionDigits: 2, maximumFractionDigits: 2});

function amount(value) {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

// The one way MyAI writes an amount (the server: usage_costs.in_words): „unter 1 Cent“, „12 Cent“, „7,20 $“.
export function money(value) {
  const number = amount(value);
  if (number === null) return '';
  const cents = Math.floor(number * 100 + 0.5);
  if (number > 0 && cents < 1) return 'unter 1 Cent';
  return cents < 100 ? `${cents} Cent` : `${twoDigits.format(number)} $`;
}

// „etwa 12 Cent“: no cost is exact to the last part of a cent.
export function about(value) {
  const text = money(value);
  return !text || text.startsWith('unter') ? text : `etwa ${text}`;
}

function count(value) {
  return Number.isInteger(value) && value >= 0 ? value : 0;
}

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text) element.textContent = text;
  return element;
}

const PAGES = {credits: 'https://openrouter.ai/settings/credits', keys: 'https://openrouter.ai/settings/keys'};

function openRouterLink(page, text) {
  // Only OpenRouter's own pages: a normal link opens a new tab, in the Android app the system browser.
  const link = node('a', 'myai-costs-link', text);
  link.href = PAGES[page];
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  return link;
}
const topUp = () => openRouterLink('credits', 'Guthaben aufladen ↗');
const raiseLimit = () => openRouterLink('keys', 'Limit bei OpenRouter erhöhen ↗');

// One sentence about the automation's month for its card in the automation list.
export function automationCost(cost) {
  if (!cost || typeof cost !== 'object') return '';
  const requests = count(cost.answers);
  const unknown = Math.min(count(cost.unknown), requests);
  const usd = amount(cost.usd);
  if (!requests || usd === null) return '';
  if (unknown === requests) return 'Kosten diesen Monat: unbekannt – der Anbieter nennt keinen Preis.';
  const known = usd > 0 ? `Hat diesen Monat ${about(usd)} gekostet` : 'Hat diesen Monat nichts gekostet';
  return unknown ? `${known}; bei ${unknown} von ${requests} Anfragen ist der Preis unbekannt.` : `${known}.`;
}

function freeLine(account) {
  const free = account.free_requests;
  if (free && count(free.limit)) {
    return `Du nutzt OpenRouter kostenlos: heute noch ${count(free.remaining)} von ${count(free.limit)} Anfragen an kostenlose Modelle.`;
  }
  return 'Du nutzt OpenRouter kostenlos: bis zu 50 Anfragen am Tag an kostenlose Modelle, mit mindestens 10 $ Guthaben 1000.';
}

const NO_CREDIT = 'Bei OpenRouter ist kein Guthaben mehr. Bezahlte Modelle antworten erst wieder, wenn du Guthaben aufgeladen hast.';

// EI1: one number in sight; how it is counted and the tips sit under „Details“.
function accountLines(data, more) {
  const account = data?.openrouter;
  const lines = [];
  if (data?.payment_required) {
    const line = node('p', 'myai-costs-credit is-low', NO_CREDIT + ' ');
    line.append(topUp());
    lines.push(line);
  }
  if (!account) return lines;
  if (account.state !== 'ok') {
    lines.push(node('p', 'myai-costs-error', typeof account.message === 'string' ? account.message : 'OpenRouter antwortet gerade nicht.'));
    return lines;
  }
  const remaining = amount(account.remaining);
  const limit = amount(account.limit);
  if (account.free_tier) {
    const line = node('p', account.free_low ? 'myai-costs-credit is-low' : 'myai-costs-credit', freeLine(account) + ' ');
    line.append(topUp());
    lines.push(line);
  } else if (remaining !== null) {
    // limit_remaining belongs to the key's own limit, not to the account's credit.
    const line = node('p', account.low || account.empty ? 'myai-costs-credit is-low' : 'myai-costs-credit');
    line.append(node('strong', 'myai-costs-amount', account.empty ? 'Das Limit dieses Schlüssels ist erreicht.'
      : `Noch ${money(remaining)} bis zum Limit dieses Schlüssels`));
    if (limit !== null && !account.empty) line.append(` (Limit ${money(limit)}).`);
    line.append(' ', raiseLimit());
    lines.push(line);
    more.push(node('p', 'small myai-costs-tip',
      'Das Limit legst du bei OpenRouter für diesen Schlüssel fest. Dein Guthaben dort kann kleiner sein; ist es leer, sagt MyAI es dir.'));
  } else {
    const line = node('p', 'myai-costs-credit');
    line.append(openRouterLink('credits', 'Guthaben bei OpenRouter ansehen ↗'));
    lines.push(line);
    more.push(node('p', 'small myai-costs-tip',
      'Dein OpenRouter-Schlüssel hat kein Limit, deshalb nennt OpenRouter keinen Restbetrag. Ist dein Guthaben leer, sagt MyAI es dir hier und über dem Eingabefeld.'),
    node('p', 'small myai-costs-tip',
      'Tipp: Gib dem Schlüssel bei OpenRouter ein Limit, zum Beispiel 10 $. Dann zeigt MyAI, wie viel davon noch übrig ist, und warnt rechtzeitig.'));
  }
  const month = amount(account.month);
  if (month !== null) lines.push(node('p', 'myai-costs-month', `Diesen Monat bei OpenRouter verbraucht: ${money(month)} (alle Geräte mit diesem Schlüssel).`));
  return lines;
}

// The month on this device split up; KS2: learning and mail rules named inside the automations.
export function deviceSplit(device) {
  const chats = money(amount(device.chats?.usd) ?? 0);
  const plans = money(amount(device.automations?.usd) ?? 0);
  const parts = [['Aufträge', device.jobs], ['Automatisch lernen', device.learn], ['Mailregeln', device.mail]]
    .filter(([, part]) => (amount(part?.usd) ?? 0) > 0)
    .map(([label, part]) => `${label} ${money(amount(part.usd))}`);
  const inside = parts.length ? ` (davon ${parts.join(', ')})` : '';
  return `Auf diesem Gerät diesen Monat ${about(amount(device.all?.usd) ?? 0)}: Chats ${chats}, Automationen ${plans}${inside}.`;
}

function deviceLines(device) {
  const all = device?.all;
  const requests = count(all?.answers);
  if (!requests) return [node('p', 'myai-costs-device', 'Auf diesem Gerät gab es diesen Monat noch keine Anfrage an einen Anbieter im Internet.')];
  const lines = [];
  const unknown = Math.min(count(all.unknown), requests);
  const total = amount(all.usd) ?? 0;
  if (unknown < requests && total <= 0) {
    lines.push(node('p', 'myai-costs-device', 'Auf diesem Gerät hat diesen Monat noch keine Anfrage etwas gekostet.'));
  } else if (unknown < requests) {
    lines.push(node('p', 'myai-costs-device', deviceSplit(device)));
  }
  if (unknown) {
    const names = Object.values(device.providers || {})
      .filter(item => count(item?.unknown) && typeof item.label === 'string' && item.label)
      .map(item => item.label);
    const who = names.length > 1 ? `nennen die Anbieter (${names.join(', ')})`
      : `nennt der Anbieter${names.length ? ` (${names[0]})` : ''}`;
    lines.push(node('p', 'small myai-costs-unknown', unknown === 1
      ? `Bei 1 Anfrage ${who} keinen Preis. Was sie gekostet hat, siehst du in deinem Konto dort.`
      : `Bei ${unknown} Anfragen ${who} keinen Preis. Was sie gekostet haben, siehst du in deinem Konto dort.`));
  }
  return lines;
}

// A cost as the server counts it ({usd, requests, unknown …}, of an answer or a whole chat) in a few words.
export function costWords(cost) {
  if (!cost || typeof cost !== 'object') return '';
  const usd = amount(cost.usd);
  if (usd === null) return '';
  const requests = count(cost.requests);
  const unknown = Math.min(count(cost.unknown), requests);
  if (unknown && unknown === requests) return '';  // nothing known: say nothing
  const known = usd > 0 ? about(usd) : 'kostenlos';
  return unknown ? `${known}, Rest unbekannt` : known;
}

// The sentences behind a tap on the cost of an answer.
export function costSentences(cost, usage) {
  const words = costWords(cost);
  if (!words) return [];
  const requests = count(cost.requests);
  const unknown = Math.min(count(cost.unknown), requests);
  const estimated = Math.min(count(cost.estimated), requests);
  const expected = amount(cost.expected);
  const lines = [`Diese Antwort: ${words}`];
  if (expected > 0) lines.push(`Geschätzt waren ${about(expected)}.`);
  if (!requests) lines.push('Das Modell läuft bei dir.');
  if (requests > 1) lines.push(`Zusammen ${requests} Anfragen: Antwort, Suche und Zwischenschritte.`);
  if (estimated) {
    lines.push(`${estimated < requests - unknown ? 'Zum Teil berechnet' : 'Berechnet'} aus der Textmenge und dem Listenpreis des Anbieters.`);
  }
  if (unknown) {
    lines.push(`Bei ${unknown} von ${requests} Anfragen nennt der Anbieter keinen Preis. Die Kosten siehst du in deinem Konto dort.`);
    const [read, written] = [count(usage?.input_tokens), count(usage?.output_tokens)];
    if (read && written) lines.push(`Textmenge: ${read.toLocaleString('de-DE')} Wortteile gelesen, ${written.toLocaleString('de-DE')} geschrieben.`);
  }
  return lines;
}

async function getJson(path) {
  try {
    const response = await fetch(path, {credentials: 'same-origin', cache: 'no-store'});
    return response.ok ? await response.json() : null;
  } catch {
    return null;
  }
}

// „Dieser Chat bisher: etwa 12 Cent“; '' without a chat or before its first counted answer.
async function chatCost(sessionId) {
  if (!sessionId) return '';
  const total = await getJson(`/api/myai/assistant/sessions/${encodeURIComponent(sessionId)}/costs`);
  const words = total?.answers ? costWords(total) : '';
  return words ? `Dieser Chat bisher: ${words}` : '';
}
const openChat = () => window.sessionModule?.getCurrentSessionId?.();

// The quiet words beside an answer's buttons; a tap says more. null when nothing was counted for it.
export function answerCost(cost, usage) {
  const words = costWords(cost);
  if (!words) return null;
  const expected = amount(cost.expected);
  const shown = node('button', 'myai-answer-cost', expected > 0 ? `${words} (geschätzt ${money(expected)})` : words);
  shown.type = 'button';
  shown.title = 'Was diese Antwort gekostet hat';
  shown.setAttribute('aria-haspopup', 'dialog');
  let close = null;
  shown.addEventListener('click', event => {
    event.stopPropagation();
    if (close) { close(); return; }
    const popup = node('div', 'ctx-popup myai-cost-popup');
    popup.setAttribute('role', 'dialog');
    popup.setAttribute('aria-label', 'Kosten');
    popup.append(...costSentences(cost, usage).map(line => node('p', '', line)));
    const place = () => {
      popup.style.left = '0';  // measured with all the width there is
      const at = shown.getBoundingClientRect();
      const size = popup.getBoundingClientRect();
      const above = at.bottom + size.height + 12 > window.innerHeight;
      popup.style.top = `${Math.max(8, above ? at.top - size.height - 4 : at.bottom + 4)}px`;
      popup.style.left = `${Math.max(8, Math.min(at.left, window.innerWidth - size.width - 8))}px`;
    };
    document.body.append(popup);
    place();
    const dismissed = bindMenuDismiss(popup, () => { popup.remove(); close = null; },
      ({target}) => !popup.contains(target) && target !== shown);
    close = dismissed;
    void chatCost(openChat()).then(text => {
      if (!text || !popup.isConnected) return;
      popup.append(node('p', 'myai-cost-chat', text));
      place();
    });
  });
  return shown;
}

// What a research or one run of an automation (``what``) will probably cost, as a sentence before it starts.
export async function estimateOf(what, query) {
  const found = await getJson(`${API}/estimate?${new URLSearchParams(query)}`);
  if (!found) return '';
  const usd = amount(found.usd);
  if (usd === null) return 'Was das kostet, ist vorher nicht bekannt.';
  return usd > 0 ? `${what} kostet ${about(usd)} (Schätzung, kann deutlich abweichen).`
    : `${what} kostet nichts${found.free === true ? ': Das Modell läuft bei dir' : ''}.`;
}

// The note above the input box: [text, link] or null.
function noteFor(data) {
  if (data?.payment_required) return [NO_CREDIT, topUp];
  const account = data?.openrouter;
  if (!account || account.state !== 'ok') return null;
  if (account.empty && !account.free_tier) {
    return ['Dein OpenRouter-Schlüssel hat sein Limit erreicht. Bezahlte Modelle antworten erst wieder, wenn du es bei OpenRouter erhöhst.', raiseLimit];
  }
  if (account.low) return [`Bis zum Limit deines OpenRouter-Schlüssels sind es noch ${money(account.remaining)}.`, raiseLimit];
  if (account.free_low) {
    const left = count(account.free_requests?.remaining);
    return [`Heute ${left === 1 ? 'nur noch 1 kostenlose Anfrage' : `noch ${left} kostenlose Anfragen`} bei OpenRouter. `
      + 'Morgen geht es wieder; mit mindestens 10 $ Guthaben sind es 1000 am Tag.', topUp];
  }
  return null;
}

export function initMyaiCosts(card, notices, {researchModel} = {}) {
  const body = card?.querySelector('#myai-costs-body');
  const note = node('p', 'myai-assistant-status myai-credit-note');
  note.id = 'myai-credit-note';
  note.setAttribute('role', 'status');
  note.hidden = true;
  notices?.prepend(note);
  let request = 0;

  // „Recherche“ is chosen: what one will probably cost with the model it uses.
  const before = node('p', 'small myai-research-cost');
  before.id = 'myai-research-cost';
  before.hidden = true;
  notices?.append(before);
  let asked = '';
  async function showEstimate() {
    const model = window.__myaiGetMode?.() === 'research' ? researchModel?.() : null;
    const query = model?.model ? {kind: 'research', provider: model.provider || '', model: model.model, base_url: model.base_url || ''} : null;
    const key = query ? JSON.stringify(query) : '';
    if (key === asked) return;
    asked = key;
    before.hidden = true;
    if (!query) return;
    const text = await estimateOf('Eine Recherche', query);
    if (asked !== key) return;
    before.textContent = text;
    before.hidden = !text;
  }
  for (const name of ['myai:chat-mode-changed', 'myai:chat-model-state']) window.addEventListener(name, () => void showEstimate());

  // The ⋯ of the chat: what it has cost so far.
  const chatLine = document.querySelector('#myai-chat-cost');
  document.querySelector('#export-dl-btn')?.addEventListener('click', async () => {
    const chat = openChat();
    if (chatLine.dataset.chat !== chat) chatLine.hidden = true;
    const text = await chatCost(chat);
    if (chat !== openChat()) return;
    chatLine.dataset.chat = chat || '';
    chatLine.textContent = text;
    chatLine.hidden = !text;
  });

  function showNote(data) {
    const found = noteFor(data);
    const text = found?.[0] || '';
    let hidden = '';
    try { hidden = sessionStorage.getItem(HIDDEN_KEY) || ''; } catch { /* private window: always show */ }
    note.replaceChildren();
    note.hidden = !text || hidden === text;
    if (note.hidden) return;
    note.append(text + ' ', found[1]());
    const close = node('button', 'btn-secondary myai-credit-note-close', 'Ausblenden');
    close.type = 'button';
    close.addEventListener('click', () => {
      try { sessionStorage.setItem(HIDDEN_KEY, text); } catch { /* hides until the page reloads */ }
      note.hidden = true;
    });
    note.append(close);
  }

  const modelsOpen = () => !!document.querySelector('#settings-modal:not(.hidden) [data-settings-panel="ai"]:not(.hidden)');

  // MyAI asks OpenRouter by itself only while OpenRouter is in use (the server decides);
  // with Einstellungen → Modelle open it asks in any case.
  async function load() {
    const mine = ++request;
    const query = new URLSearchParams();
    if (modelsOpen()) query.set('open', 'true');
    const chat = window.__myaiModelTarget?.()?.provider;
    if (typeof chat === 'string' && /^[a-z0-9_-]{1,40}$/.test(chat)) query.set('chat', chat);
    let data;
    try {
      const response = await fetch(`${API}?${query}`, {credentials: 'same-origin', cache: 'no-store'});
      if (!response.ok) throw new Error(String(response.status));
      data = await response.json();
    } catch {
      if (mine === request && body) body.replaceChildren(node('p', 'myai-costs-error', 'Guthaben und Verbrauch lassen sich gerade nicht laden.'));
      return;
    }
    if (mine !== request) return;
    showNote(data);
    if (!body) return;
    const more = [];
    const lines = accountLines(data, more);
    // With OpenRouter's month in sight, this device's share is a detail, not a second number below it.
    const device = deviceLines(data?.device);
    if (lines.some(line => line.classList.contains('myai-costs-month'))) more.unshift(...device);
    else lines.push(...device);
    more.push(node('p', 'small myai-costs-hint', 'Gezählt werden nur Beträge, keine Inhalte. Alle Beträge sind in US-Dollar und Cent, wie bei den Anbietern.'
      + (data?.openrouter ? ' Bei OpenRouter fragt MyAI höchstens alle fünf Minuten nach, und nur, während du OpenRouter nutzt oder diese Seite öffnest.' : '')));
    const details = node('details', 'myai-costs-more');
    details.append(node('summary', '', 'Details'), ...more);
    body.replaceChildren(...lines, details);
  }

  document.querySelector('#settings-modal [data-settings-tab="ai"]')?.addEventListener('click', () => void load());
  document.querySelector('#user-bar-settings')?.addEventListener('click', () => {
    window.setTimeout(() => void load(), 0);
  });
  window.addEventListener('myai:model-configuration-changed', () => void load());
  window.addEventListener('myai:reply-finished', () => void load());
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') void load();
  });
  void load();
  return {load};
}
