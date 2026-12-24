// MyAI global search — Ctrl+K across the owner's local workspaces.

import { excerpt } from './myaiShortText.js?v=20261222v20';
import uiModule from './ui.js?v=20261223v51';
import sessionModule from './sessions.js?v=20261224v56';
import { isTask } from './myaiOrganizer.js?v=20261223v51';
import { pdfSource, pdfText } from './myaiPdfModel.js?v=20261210v10';
import { listUrls, mergeMessages } from './myaiMiniMail.js?v=20261206v1';
import { nextToolWindowZ } from './toolWindowZOrder.js?v=20261210v10';
import { areaMark } from './myaiExtensions.js';

let API_BASE = '';
let debounceTimer = null;
let requestGeneration = 0;
let selectedIndex = -1;
let results = [];
// K5: a newer search (or closing) cancels the requests of the older one.
let activeSearch = null;
const MAILBOXES_SEARCHED = 4;
const SOURCE_ORDER = ['chat', 'document', 'task', 'calendar', 'mail', 'contact', 'memory'];
const SOURCE_LABELS = {
  chat: 'Chats',
  document: 'Dokumente',
  task: 'To-dos',
  calendar: 'Termine',
  mail: 'Mail',
  contact: 'Kontakte',
  memory: 'Erinnerungen',
};
const MAIL_ACCOUNT_ID = /^mail-[a-f0-9]{64}$/;
const SHOWN = 8;
// Im Kalender heißt der eigene Kalender „Privat“ (SU2, wie myaiChatCalendarCards.js).
const calendarName = name => name === 'Personal' ? 'Privat' : name;

function el(id) { return document.getElementById(id); }
const escapeHtml = uiModule.esc;

function hideMobileSidebarForSearch() {
  if (window.innerWidth >= 768) return;
  const sidebar = el('sidebar');
  if (sidebar && !sidebar.classList.contains('hidden')) {
    sidebar.classList.add('hidden');
    if (typeof window.syncRailSide === 'function') {
      try { window.syncRailSide(); } catch (_) {}
    }
  }
}

// ``query``: „/suche …“ im Chat (CA2a) sucht gleich danach.
export function openSearch(query = '') {
  hideMobileSidebarForSearch();
  const overlay = el('search-overlay');
  if (!overlay) return;
  // AU10: the search lies over an open area (Gehirn, Mail …) instead of behind it, so „Suche“ in the side
  // menu always shows something.
  overlay.style.zIndex = String(nextToolWindowZ());
  overlay.classList.remove('hidden');
  const input = el('search-input');
  if (input) { input.value = typeof query === 'string' ? query : ''; input.focus(); }
  selectedIndex = -1;
  results = [];
  // The heading above the input says where MyAI searches (K6).
  el('search-results').innerHTML = '<div class="search-empty">Mindestens zwei Zeichen eingeben.</div>';
  if (input?.value) handleInput({target: input});
}

export function closeSearch() {
  const overlay = el('search-overlay');
  if (!overlay) return;
  requestGeneration++;
  activeSearch?.abort();
  activeSearch = null;
  overlay.classList.add('hidden');
  el('search-results').innerHTML = '';
  selectedIndex = -1;
  results = [];
}

export function isOpen() {
  const overlay = el('search-overlay');
  return !!(overlay && !overlay.classList.contains('hidden'));
}

function highlightMatch(text, query) {
  const escaped = escapeHtml(String(text || ''));
  if (!query) return escaped;
  const escapedQuery = query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return escaped.replace(new RegExp(`(${escapedQuery})`, 'gi'), '<mark class="search-highlight">$1</mark>');
}

// Saved chats, documents and notes carry UTC times; older servers send them
// without a zone, which browsers would read as local time.
function utc(value) {
  return typeof value === 'string' && /^\d{4}-\d\d-\d\dT[\d:.]+$/.test(value) ? `${value}Z` : value;
}

export function formatTimestamp(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  // SU1: today the time; any other day its date, so a „Mi.“ of last week never reads like today.
  const now = new Date();
  if (d.toDateString() === now.toDateString()) return d.toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' });
  return d.toLocaleDateString('de-DE', { day: 'numeric', month: 'short', ...(d.getFullYear() === now.getFullYear() ? {} : { year: 'numeric' }) });
}

function noteSnippet(note) {
  if (note.content) return note.content;
  if (Array.isArray(note.items)) return note.items.map(item => item?.text || '').filter(Boolean).join(' · ');
  return note.label || '';
}

async function readJsonBase(url, signal) {
  const response = await fetch(`${API_BASE}${url}`, { credentials: 'same-origin', signal });
  if (!response.ok) { const error = new Error(`HTTP ${response.status}`); error.status = response.status; throw error; }
  return response.json();
}

function settle(calls, settled) {
  return {
    items: settled.flatMap(result => result.status === 'fulfilled' ? result.value : []),
    failed: settled.flatMap((result, index) => result.status === 'rejected'
      ? [{ type: calls[index][0], status: result.reason?.status }] : []),
  };
}

// K5: the hits on this device come at once (onLocal); mail asks the mailboxes and follows.
async function searchAll(query, { signal, onLocal } = {}) {
  const encoded = encodeURIComponent(query);
  const readJson = (url) => readJsonBase(url, signal);
  const calls = [
    ['chat', readJson(`/api/myai/assistant/conversations/search?q=${encoded}&limit=8`).then(data => (data || []).map(item => ({
      type: 'chat', id: item.session_id, title: item.session_name || 'Chat ohne Titel',
      snippet: excerpt(item.content_snippet), earlier: Boolean(item.earlier_version), area: item.area || '',
      timestamp: utc(item.timestamp), meta: { session_id: item.session_id, version_id: item.version_id || '' },
    })))],
    ['document', readJson(`/api/documents/library?search=${encoded}&limit=8`).then(data => (data.documents || []).map(item => ({
      type: 'document', id: item.id, title: item.title || 'Dokument ohne Titel',
      // A PDF document starts with its internal pointer line; the hit shows its readable text.
      snippet: excerpt(pdfSource(item.preview) ? pdfText(item.preview) : item.preview), timestamp: utc(item.updated_at),
      meta: { document_id: item.id }, area: item.project_area || '', areaProject: item.project_name || '',
    })))],
    ['task', readJson(`/api/notes?q=${encoded}&limit=8`).then(data => (data.notes || [])
      .filter(isTask).map(item => ({
        type: 'task', id: item.id, title: item.title || 'To-do ohne Titel',
        snippet: excerpt(noteSnippet(item)), timestamp: utc(item.updated_at), meta: {note_id: item.id}})))],
    ['calendar', readJson(`/api/calendar/search?q=${encoded}&limit=8`).then(data => (data.events || []).map(item => ({
      type: 'calendar', id: item.uid, title: item.summary || 'Termin ohne Titel',
      snippet: [item.description, item.location, calendarName(item.calendar)].filter(Boolean).join(' · '),
      timestamp: item.dtstart, meta: { uid: item.uid, dtstart: item.dtstart },
    })))],
    ['contact', readJson(`/api/myai/contacts?q=${encoded}`).then(data => (data.results || []).slice(0, SHOWN).map(item => ({
      type: 'contact', id: item.id, title: item.name || (item.emails || [])[0] || 'Kontakt ohne Namen',
      snippet: [...(item.emails || []), ...(item.phones || [])].slice(0, 2).join(' · '), timestamp: '',
      meta: { contact_id: item.id },
    })))],
    ['memory', readJson('/api/memory').then(data => {
      const needle = query.toLowerCase();
      return (data.memory || []).filter(item => String(item.text || '').toLowerCase().includes(needle)).slice(0, SHOWN)
        .map(item => ({ type: 'memory', id: item.id, title: item.text, snippet: '',
          timestamp: item.timestamp ? new Date(Number(item.timestamp) * (item.timestamp < 1e12 ? 1000 : 1)).toISOString() : '',
          meta: { memory_id: item.id, query } }));
    })],
  ];
  const mail = searchMail(query, signal);
  mail.catch(() => {});
  const local = settle(calls, await Promise.allSettled(calls.map(([, promise]) => promise)));
  if (signal?.aborted) return { ...local, notes: [] };
  onLocal?.({ ...local, notes: [] });
  const [mailResult] = await Promise.allSettled([mail]);
  const found = settle([['mail']], [mailResult.status === 'fulfilled'
    ? { status: 'fulfilled', value: mailResult.value.items } : mailResult]);
  const notes = mailResult.status === 'fulfilled' && mailResult.value.limited
    ? [`Mail: nur die ersten ${MAILBOXES_SEARCHED} Postfächer durchsucht.`] : [];
  return { items: [...local.items, ...found.items], failed: [...local.failed, ...found.failed], notes };
}

// Mail: dieselbe Suche wie die kleine Mailliste im Chat, je Postfach höchstens fünf Treffer.
// Ohne verbundenes Postfach gibt es einfach keine Mailtreffer.
async function searchMail(query, signal) {
  const data = await readJsonBase('/api/myai/mail/accounts', signal);
  const all = (data.accounts || []).filter(item => MAIL_ACCOUNT_ID.test(item?.id || ''));
  const accounts = all.slice(0, MAILBOXES_SEARCHED)
    .map(item => ({ id: item.id, name: String(item.label || 'Postfach').slice(0, 80) }));
  if (!accounts.length) return { items: [], limited: false };
  const card = { accounts, limit: 5, filters: { query, sender: '', folder: 'all', unread: false, since: '' } };
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const lists = await Promise.all(listUrls(card, timezone).map(async ({ account, url }) => {
    try { return { account, messages: (await readJsonBase(url, signal)).messages }; }
    catch (error) { return { account, messages: [], error }; }
  }));
  if (lists.every(item => item.error)) throw lists[0].error;
  const items = mergeMessages(lists, SHOWN).map(message => ({
    type: 'mail', id: message.id, title: message.subject || 'Mail ohne Betreff',
    snippet: [message.from, message.preview].filter(Boolean).join(' · '),
    timestamp: message.received || message.date || '',
    meta: { account_id: message.accountId, message_id: message.id },
  }));
  return { items, limited: all.length > MAILBOXES_SEARCHED };
}

function renderResults(data, query, failedSources = [], { pending = false, notes = [] } = {}) {
  const container = el('search-results');
  if (!container) return;
  // Mail follows the local hits; they keep their place, so a marked line stays marked.
  const keep = pending || selectedIndex < 0 ? -1 : selectedIndex;
  results = [];
  selectedIndex = keep;
  // The heading above the input already says where MyAI searches (O1, SU1); no second sentence.
  let html = '';
  if (failedSources.length) {
    const names = failedSources.map(source => SOURCE_LABELS[source.type]).join(', ');
    const auth = failedSources.some(source => source.status === 401 || source.status === 403);
    html += `<div class="search-empty">${auth ? 'Anmeldung prüfen. ' : ''}Nicht verfügbar: ${escapeHtml(names)}.</div>`;
  }
  for (const note of notes) html += `<div class="search-empty">${escapeHtml(note)}</div>`;
  const pendingLine = pending ? '<div class="search-empty search-pending">Mail wird noch durchsucht …</div>' : '';
  if (!data.length) {
    const nothingSearched = failedSources.length === SOURCE_ORDER.length;
    html += pending ? pendingLine
      : `<div class="search-empty">${nothingSearched ? 'Suche derzeit nicht verfügbar.' : 'Nichts gefunden.'}</div>`;
    container.innerHTML = html;
    return;
  }
  SOURCE_ORDER.forEach(type => {
    const items = data.filter(item => item.type === type);
    if (!items.length) return;
    const label = SOURCE_LABELS[type];
    html += `<div class="search-group-header">${escapeHtml(label)}</div>`;
    items.forEach(item => {
      html += `<div class="search-result-item" data-index="${results.length}" role="button" tabindex="-1">
        <div class="search-result-role">${escapeHtml(label)}</div>
        <div class="search-result-snippet"><strong>${highlightMatch(item.title, query)}</strong>${item.earlier ? '<span class="search-result-earlier">In einer früheren Fassung</span>' : ''}${item.snippet ? `<span>${highlightMatch(item.snippet, query)}</span>` : ''}</div>
        <div class="search-result-time">${escapeHtml(formatTimestamp(item.timestamp))}</div>
      </div>`;
      results.push(item);
    });
  });
  container.innerHTML = html + pendingLine;
  container.querySelectorAll('.search-result-item').forEach(item => {
    const result = results[Number(item.dataset.index)];
    item.addEventListener('click', () => navigateToResult(result));
    // A hit in a Vorhaben carries its package's area (sign and name), as the lists do.
    const mark = result.area && areaMark(result.area, result.areaProject);
    if (mark) item.querySelector('.search-result-snippet strong').after(mark);
  });
  if (selectedIndex >= results.length) selectedIndex = -1;
  if (selectedIndex >= 0) updateSelection();
}

async function showEarlierVersion(sessionId, versionId) {
  const failed = 'Die frühere Fassung ließ sich nicht zeigen. Bitte versuche es noch einmal.';
  try {
    const response = await fetch(`${API_BASE}/api/myai/assistant/sessions/${encodeURIComponent(sessionId)}/versions/${encodeURIComponent(versionId)}/show`,
      { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      uiModule.showToast(typeof data.detail === 'string' ? data.detail : failed);
    }
  } catch (_) {
    uiModule.showToast(failed);
  }
}

async function navigateToResult(result) {
  if (!result) return;
  closeSearch();
  if (result.type === 'chat') {
    // A hit from an earlier version (Fassung) shows exactly that version first.
    if (result.meta.version_id) await showEarlierVersion(result.meta.session_id, result.meta.version_id);
    await sessionModule?.selectSession?.(result.meta.session_id);
  } else if (result.type === 'document') {
    await window.documentModule?.loadDocument?.(result.meta.document_id);
  } else if (result.type === 'task') {
    await import('./notes.js?v=20261223v51').then(mod => mod.openNote(result.meta.note_id));
  } else if (result.type === 'calendar') {
    const calendar = await import('./calendar.js?v=20261224v56');
    await calendar.openCalendarTo(result.meta.uid || result.meta.dtstart);
  } else if (result.type === 'mail') {
    const mail = await import('./myaiWorkspaceOnboarding.js?v=20261224v56');
    mail.openManagedMailSource(result.meta.account_id, result.meta.message_id);
  } else if (result.type === 'contact') {
    document.querySelector('.myai-primary-nav [data-myai-workspace="contacts"]')?.click();
    await window.myaiContacts?.open?.({ contactId: result.meta.contact_id });
  } else if (result.type === 'memory') {
    document.querySelector('.myai-primary-nav [data-myai-workspace="brain"]')?.click();
    const search = el('memory-search');
    if (search) { search.value = result.meta.query; search.dispatchEvent(new Event('input')); }
  }
}

function updateSelection() {
  const items = el('search-results')?.querySelectorAll('.search-result-item') || [];
  items.forEach((item, index) => item.classList.toggle('selected', index === selectedIndex));
  items[selectedIndex]?.scrollIntoView({ block: 'nearest' });
}

function handleKeydown(event) {
  if (!isOpen()) return;
  const count = results.length;
  if (event.key === 'ArrowDown') {
    event.preventDefault();
    selectedIndex = count ? Math.min(selectedIndex + 1, count - 1) : -1;
    updateSelection();
  } else if (event.key === 'ArrowUp') {
    event.preventDefault();
    selectedIndex = count ? Math.max(selectedIndex - 1, 0) : -1;
    updateSelection();
  } else if (event.key === 'Enter' && selectedIndex >= 0) {
    event.preventDefault();
    navigateToResult(results[selectedIndex]);
  }
}

function handleInput(event) {
  const query = event.target.value.trim();
  if (debounceTimer) clearTimeout(debounceTimer);
  const generation = ++requestGeneration;
  activeSearch?.abort();
  activeSearch = null;
  if (query.length < 2) {
    results = [];
    el('search-results').innerHTML = '<div class="search-empty">Mindestens zwei Zeichen eingeben.</div>';
    return;
  }
  debounceTimer = setTimeout(async () => {
    const container = el('search-results');
    if (container) container.innerHTML = '<div class="search-empty">Suche läuft …</div>';
    const search = new AbortController();
    activeSearch = search;
    try {
      const response = await searchAll(query, { signal: search.signal, onLocal: local => {
        if (generation === requestGeneration) renderResults(local.items, query, local.failed, { pending: true });
      } });
      if (generation !== requestGeneration) return;
      renderResults(response.items, query, response.failed, { notes: response.notes });
    } catch (_) {
      if (activeSearch === search) activeSearch = null;
      if (generation === requestGeneration && container) container.innerHTML = '<div class="search-empty">Suche derzeit nicht verfügbar. Verbindung und Anmeldung prüfen.</div>';
    }
  }, 250);
}

export function init(apiBase) {
  API_BASE = apiBase || '';
  const input = el('search-input');
  if (input && input.dataset.globalSearchWired !== '1') {
    input.dataset.globalSearchWired = '1';
    input.addEventListener('input', handleInput);
    input.addEventListener('keydown', handleKeydown);
  }
  const overlay = el('search-overlay');
  if (overlay && overlay.dataset.globalSearchWired !== '1') {
    overlay.dataset.globalSearchWired = '1';
    overlay.addEventListener('click', event => { if (event.target === overlay) closeSearch(); });
  }
}

const searchChatModule = { init, openSearch, closeSearch, isOpen };
export default searchChatModule;
