// Kleine Mailliste im Chat (AF2): wenn MyAI Mails sucht oder liest, steht im Verlauf die echte Mailliste in klein.
// Die Karte im Verlauf merkt sich nur, wo und was gesucht wurde; die Mails selbst kommen jedes Mal frisch vom Postfach
// (dieselben Wege wie im Mailbereich), und Mailtext wird nur als Text eingesetzt.

import { mailRow } from './myaiMailRow.js?v=20261205v6';
import { MINI_EVENTS, enlargeButton, registerMini } from './myaiMiniLive.js?v=20261205v7';

const BASE = '/api/myai/mail';
const ACCOUNT_ID = /^mail-[a-f0-9]{64}$/;
const MAX_CARDS = 3;
const BODY_SHOWN = 1200;

export function mailCards(toolEvents) {
  const cards = [];
  for (const event of Array.isArray(toolEvents) ? toolEvents : []) {
    const card = event?.exit_code === 0 && event.chat_cards?.kind === 'mail' ? event.chat_cards : null;
    if (!card) continue;
    if (card.open && ACCOUNT_ID.test(card.open.account_id || '') && typeof card.open.message_id === 'string' && card.open.message_id) {
      cards.push({open: {account_id: card.open.account_id, message_id: card.open.message_id.slice(0, 250)}});
      continue;
    }
    const accounts = (Array.isArray(card.accounts) ? card.accounts : [])
      .filter(item => item && ACCOUNT_ID.test(item.id || '')).slice(0, 4)
      .map(item => ({id: item.id, name: String(item.name || 'Postfach').slice(0, 80)}));
    if (!accounts.length) continue;
    const filters = card.filters && typeof card.filters === 'object' ? card.filters : {};
    const limit = Number.isInteger(card.limit) && card.limit >= 1 && card.limit <= 10 ? card.limit : 5;
    cards.push({accounts, limit, filters: {
      query: String(filters.query || '').slice(0, 300), sender: String(filters.sender || '').slice(0, 320),
      folder: ['inbox', 'sentitems', 'all'].includes(filters.folder) ? filters.folder : 'all',
      unread: filters.unread === true, since: /^\d{4}-\d{2}-\d{2}$/.test(filters.since || '') ? filters.since : '',
    }});
  }
  return cards.slice(-MAX_CARDS);
}

// Eine Anfrage je Postfach, mit den Suchwörtern der Karte.
export function listUrls(card, timezone = 'UTC') {
  const {filters, limit} = card;
  return card.accounts.map(account => {
    const params = new URLSearchParams({limit: String(limit), folder: filters.folder, tz: timezone});
    for (const name of ['query', 'sender', 'since']) if (filters[name]) params.set(name, filters[name]);
    if (filters.unread) params.set('unread', 'true');
    return {account, url: `${BASE}/accounts/${encodeURIComponent(account.id)}/messages?${params}`};
  });
}

// Alle Postfächer in eine Liste, neueste zuerst.
export function mergeMessages(lists, limit) {
  const stamp = message => {
    const time = new Date(message.received || message.date || '').getTime();
    return Number.isNaN(time) ? 0 : time;
  };
  return lists.flatMap(({account, messages}) => (messages || []).map(message => ({...message, accountId: account.id, accountName: account.name})))
    .sort((a, b) => stamp(b) - stamp(a)).slice(0, limit);
}

// Was „Vergrößern“ im Mailbereich einstellt: dieselbe Suche, im Postfach der Treffer.
export function bigView(card, {accountId = '', messageId = ''} = {}) {
  if (card.open) return {account: card.open.account_id, folder: 'all', open: {account: card.open.account_id, id: card.open.message_id}};
  const {filters} = card;
  const view = {account: accountId || card.accounts?.[0]?.id || '', folder: filters.folder, query: filters.query, sender: filters.sender,
    since: filters.since, unread: filters.unread};
  if (messageId) view.open = {account: view.account, id: messageId};
  return view;
}

async function read(url, options) {
  const response = await fetch(url, {cache: 'no-store', credentials: 'same-origin', ...options});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Die Mails ließen sich nicht laden.');
  return data;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function title(card) {
  if (card.open) return 'Mail';
  const {query, sender, unread} = card.filters;
  if (query) return `Mails: „${query}“`;
  if (sender) return `Mails von ${sender}`;
  if (unread) return 'Ungelesene Mails';
  return card.filters.folder === 'inbox' ? 'Neueste Mails' : 'Mails';
}

// reply({accountId, messageId, subject}): „Antworten“ geht denselben Weg wie im Mailfenster; ohne Angabe fehlt der Knopf.
export function mountMiniMail(wrap, toolEvents, {isActive = () => true, reply = null} = {}) {
  const cards = mailCards(toolEvents);
  for (const card of cards) mountOne(wrap, card, {isActive, reply});
  return cards.length > 0;
}

// Die Suche aus einer Anfrage wie „Suche in meinen Mails nach Klara“ (ohne Modell): alle Postfächer, dieselbe Liste.
export function mountMiniMailSearch(wrap, query, {isActive = () => true, reply = null, openAccounts = null} = {}) {
  const terms = String(query || '').trim().slice(0, 300);
  mountOne(wrap, {accounts: null, limit: 10, filters: {query: terms, sender: '', folder: terms ? 'all' : 'inbox', unread: false, since: ''}},
    {isActive, reply, openAccounts});
  return true;
}

// AF3: eine im Chat geöffnete Mail steht im Reiter „Projekt“ dieses Chats (Absender und Betreff). Der Server merkt
// sie sich nur in einem Projekt-Chat und nur mit „Mails lesen“; die Mail öffnet sich auch, wenn das nicht klappt.
async function rememberOpened(accountId, messageId) {
  const chat = globalThis.window?.sessionModule?.getCurrentSessionId?.();
  if (!chat) return;
  try {
    const response = await fetch(`${BASE}/accounts/${encodeURIComponent(accountId)}/messages/opened`, {
      method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({message_id: messageId, chat}),
    });
    const data = response.ok ? await response.json() : null;
    if (data?.remembered) window.dispatchEvent?.(new CustomEvent(MINI_EVENTS.opened, {detail: {chat}}));
  } catch (_) { /* Die Projektlage zeigt die Mail dann nicht; im Chat ändert sich nichts. */ }
}

function mountOne(wrap, card, {isActive, reply, openAccounts = null}) {
  const root = element('section', '', 'myai-chat-card myai-mini myai-mini-mail');
  root.dataset.miniApp = 'mail';
  const head = element('div', '', 'myai-mini-head');
  head.append(element('strong', title(card)));
  const status = element('p', 'Mails werden geladen …', 'myai-chat-card-meta');
  status.setAttribute('role', 'status');
  const list = element('div', '', 'myai-mini-list');
  const opened = element('article', '', 'myai-mini-open');
  opened.hidden = true;
  root.append(head, status, list, opened);
  wrap.append(root);

  // shownMessage: die Mail, die gerade offen ist (leer = die Liste ist zu sehen).
  let shownAccount = card.open ? card.open.account_id : '';
  let shownMessage = card.open ? card.open.message_id : '';
  let turn = 0;
  const live = () => isActive() && root.isConnected;
  head.append(enlargeButton('mail', () => bigView(card, {accountId: shownAccount, messageId: shownMessage}), {
    isActive,
    offerLabel: () => (card.filters?.query ? `Suche auf „${card.filters.query}“ setzen` : 'Mails von MyAI anzeigen'),
  }));

  async function openMessage(accountId, messageId, row) {
    const mine = ++turn;
    shownAccount = accountId;
    shownMessage = messageId;
    status.textContent = 'Mail wird geöffnet …';
    try {
      const params = new URLSearchParams({message_id: messageId});
      const message = await read(`${BASE}/accounts/${encodeURIComponent(accountId)}/messages/read?${params}`);
      void rememberOpened(accountId, messageId);
      if (mine !== turn || !live()) return;
      status.textContent = '';
      list.querySelector('.selected')?.classList.remove('selected');
      row?.classList.add('selected', 'read');
      const text = String(message.body || '').trim();
      const actions = element('div', '', 'myai-chat-card-actions');
      if (!card.open) actions.append(action('← Zur Liste', () => { closeMessage(); void load(); }));
      if (typeof reply === 'function') {
        actions.append(action('Antworten', async button => {
          button.disabled = true;
          try { await reply({accountId, messageId, subject: message.subject || ''}); }
          catch (error) { status.textContent = error?.message || 'Die Antwort ließ sich nicht öffnen.'; }
          finally { button.disabled = false; }
        }));
      }
      opened.replaceChildren(element('h3', message.subject || '(Ohne Betreff)'),
        element('p', [message.from, message.date].filter(Boolean).join(' · '), 'myai-chat-card-meta'),
        element('pre', text ? text.slice(0, BODY_SHOWN) + (text.length > BODY_SHOWN || message.truncated ? ' …' : '') : 'Kein lesbarer Text vorhanden.'),
        actions);
      if (typeof reply === 'function') {
        opened.append(element('small', 'Gesendet wird erst, wenn du im Mailfenster auf „Senden“ klickst.', 'myai-chat-card-meta'));
      }
      opened.hidden = false;
      list.hidden = true;
    } catch (error) {
      if (mine === turn && root.isConnected) status.textContent = error.message;
    }
  }

  function action(label, run) {
    const button = element('button', label);
    button.type = 'button';
    button.addEventListener('click', () => { if (live()) void run(button); });
    return button;
  }

  function closeMessage() {
    turn++;
    shownMessage = '';
    opened.hidden = true;
    opened.replaceChildren();
    list.hidden = false;
  }

  async function load() {
    if (!live()) return;
    if (card.open) { await openMessage(card.open.account_id, card.open.message_id, null); return; }
    // Liest jemand gerade eine Mail, bleibt sie stehen; die Liste dahinter lädt beim Zurückgehen neu.
    if (shownMessage) return;
    const mine = ++turn;
    if (!card.accounts) {
      try {
        const data = await read(`${BASE}/accounts`);
        if (mine !== turn || !live()) return;
        card.accounts = (Array.isArray(data.accounts) ? data.accounts : []).filter(item => ACCOUNT_ID.test(item?.id || ''))
          .slice(0, 4).map(item => ({id: item.id, name: String(item.label || 'Postfach').slice(0, 80)}));
      } catch (error) {
        if (mine === turn && live()) status.textContent = error.message;
        return;
      }
      if (!card.accounts.length) {
        card.accounts = null;
        status.textContent = 'Verbinde zuerst ein Mailkonto.';
        if (typeof openAccounts === 'function' && !list.children.length) {
          const connect = action('Mailkonten öffnen', () => openAccounts());
          list.replaceChildren(connect);
        }
        return;
      }
    }
    const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
    const lists = await Promise.all(listUrls(card, timezone).map(async ({account, url}) => {
      try { return {account, messages: (await read(url)).messages}; }
      catch (error) { return {account, messages: [], error}; }
    }));
    if (mine !== turn || !live()) return;
    const merged = mergeMessages(lists, card.limit);
    list.replaceChildren(...merged.map(message => {
      const row = mailRow(message);
      row.addEventListener('click', () => { if (live()) void openMessage(message.accountId, message.id, row); });
      return row;
    }));
    const failed = lists.filter(item => item.error);
    status.textContent = merged.length
      ? (failed.length ? `Nicht erreichbar: ${failed.map(item => item.account.name).join(', ')}` : '')
      : (failed.length === lists.length ? failed[0].error.message : 'Keine passenden Mails gefunden.');
  }

  registerMini(root, load, 'mail');
  void load();
}
