// Ein zweiter Chat neben dem ersten: man liest ihn mit und schreibt in beiden. Die Seite hat nur eine Eingabe; wer hier
// ins Feld geht, tauscht sie an diese Stelle (die Chats bleiben, wo sie stehen). Erst wenn dieser Chat wirklich vorn
// ist, wandert das Getippte hinüber; so kann nichts in den falschen Chat geraten.

import markdownModule from './markdown.js?v=20261223v51';
import { splitQuote } from './myaiChatQuote.js?v=20261210v1';
import { CHATS_CHANGED, openChats } from './myaiOpenChats.js?v=20261210v1';
import { fetchAssistantHistory } from './sessions.js?v=20261224v56';

const PANE = 'myai-side-chat';
const SEND = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5M5 12l7-7 7 7"/></svg>';
const shown = {key: '', session: '', busy: false, turn: 0, choose: null, draft: '', send: false};
let pane = null;
let list = null;
let field = null;
let taking = 0;
let arriving = null;

function el(tag, className = '', text = '') {
  const made = document.createElement(tag);
  if (className) made.className = className;
  if (text) made.textContent = text;
  return made;
}

// Nur die Worte der Nachricht: der Text mitgeschickter Dateien gehört nicht ins Bild.
function ownWords(content) {
  return splitQuote(String(content || '')).question
    .split(/\n*(?:=== File: |\[PDF content\]:|\[Image: |\[Image attached: |\[Attached )/u)[0].trim();
}

function bubble(message) {
  const mine = message.role === 'user';
  const text = mine ? ownWords(message.content) : typeof message.content === 'string' ? message.content.trim() : '';
  if (!text) return null;
  const box = el('div', `msg ${mine ? 'msg-user' : 'msg-ai'}`);
  const words = el('div', 'body');
  words.innerHTML = markdownModule.processWithThinking(markdownModule.squashOutsideCode(text));
  box.append(words);
  return box;
}

function ensure() {
  if (pane) return;
  pane = el('section', 'myai-side-chat');
  pane.id = PANE;
  pane.hidden = true;
  list = el('div', 'myai-side-chat-list');
  const form = el('form', 'myai-side-chat-write');
  field = el('textarea', 'myai-side-chat-input');
  field.rows = 1;
  field.maxLength = 20000;
  field.placeholder = document.getElementById('message')?.placeholder || 'Nachricht …';
  field.setAttribute('aria-label', 'Nachricht');
  const go = el('button', 'myai-side-chat-go');
  go.type = 'submit';
  go.setAttribute('aria-label', 'Senden');
  go.innerHTML = SEND;
  form.append(field, go);
  field.addEventListener('focus', take);
  field.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); form.requestSubmit(); }
  });
  window.addEventListener('keydown', enterWhileArriving, true);
  form.addEventListener('submit', event => {
    event.preventDefault();
    if (arriving) return;
    shown.send = true;
    take();
  });
  pane.append(list, form);
  document.body.append(pane);
  window.addEventListener(CHATS_CHANGED, () => {
    if (pane.hidden) return;
    if (taking && inFront()) { arrive(); return; }
    if (isBusy() !== shown.busy) void load(); else showTurn();
  });
}

const inFront = () => {
  const front = openChats.shown();
  return Boolean(front) && (shown.session ? front.id === shown.session : front.key === shown.key);
};

// Die Eingabe soll hierher: dieser Chat kommt nach vorn.
function take() {
  if (taking || arriving) return;
  taking = window.setTimeout(() => { taking = 0; shown.send = false; }, 8000);
  if (inFront()) arrive();
  else if (shown.session) void window.sessionModule?.selectSession(shown.session);
  else window.__myaiShowChat?.(shown.key);
}

function arrive() {
  window.clearTimeout(taking);
  taking = 0;
  const {choose} = shown;
  const base = shown.draft;
  const typed = field.value === base ? null : field.value;
  const target = openChats.shown();
  const input = document.getElementById('message');
  const coming = arriving = {send: shown.send};
  shown.send = false;
  choose?.();
  // Ab jetzt ist das Feld hier das des anderen Chats: keine Taste darf mehr hineinfallen.
  input?.focus();
  // Der gespeicherte Entwurf lädt vielleicht noch.
  window.setTimeout(async () => {
    let more = false;
    const typing = event => { more ||= event.isTrusted; };
    try {
      if (!input) return;
      input.focus();
      input.addEventListener('input', typing);
      await window.__myaiComposer?.ready();
      if (openChats.shown() !== target) return;
      if (typed !== null) {
        // Was dort schon steht, bleibt: eben Weitergetipptes oder ein Entwurf, der hier noch nicht zu sehen war.
        const there = input.value;
        const all = [base, typed, ''].includes(there) ? typed
          : more ? typed + (there.startsWith(base) ? there.slice(base.length) : there) : there + '\n' + typed;
        input.value = all;
        input.dispatchEvent(new Event('input', {bubbles: true}));
        input.setSelectionRange(all.length, all.length);
      }
      // Gesendet wird nur, was hier zu sehen war.
      if (arriving === coming && coming.send && (more || (typed ?? base).trim()) && input.value.trim() && !openChats.busy(target)) document.querySelector('.send-btn')?.click();
    } finally {
      input?.removeEventListener('input', typing);
      if (arriving === coming) arriving = null;
      if (document.activeElement === field) take();
    }
  });
  window.setTimeout(() => { if (arriving === coming) arriving = null; }, 4000);
}

// Wer schon Enter drückt, während die Eingabe noch wandert, meint das eben Getippte: es geht mit, sobald es da ist.
function enterWhileArriving(event) {
  if (!arriving || event.key !== 'Enter' || event.shiftKey || event.isComposing) return;
  if (event.target !== field && event.target?.id !== 'message') return;
  event.preventDefault();
  event.stopImmediatePropagation();
  arriving.send = true;
}

const chat = () => openChats.byId(shown.session) || openChats.byKey(shown.key);
const isBusy = () => { const open = chat(); return Boolean(open) && openChats.busy(open); };

// Eine Antwort, die hier entsteht, wächst vor den Augen.
function showTurn() {
  const turn = chat()?.run?.turn;
  if (!turn || list.querySelector('.myai-live-turn')) return;
  turn.show(list);
}

async function showDraft() {
  const {choose} = shown;
  const draft = await window.__myaiComposer?.peek(chat(), shown.session) || '';
  if (choose !== shown.choose || field.value) return;
  field.value = shown.draft = draft;
}

async function load() {
  const turn = ++shown.turn;
  const open = chat();
  shown.session ||= open?.id || '';
  shown.busy = isBusy();
  let rows = [];
  if (shown.session) {
    try { rows = (await fetchAssistantHistory(shown.session, {limit: 50})).messages; } catch (_) {
      if (turn === shown.turn) list.replaceChildren(el('p', 'myai-side-chat-hint', 'Der Chat ließ sich gerade nicht laden.'));
      return;
    }
    if (turn !== shown.turn) return;
  }
  const run = chat()?.run;
  const parts = (run ? run.before(rows) : rows).map(bubble).filter(Boolean);
  if (!parts.length && !run) parts.push(el('p', 'myai-side-chat-hint', 'Noch leer.'));
  list.replaceChildren(...parts);
  list.scrollTop = list.scrollHeight;
  showTurn();
  // Wer sie hier liest, braucht keinen Hinweis mehr auf sie.
  if (open?.mark === 'new' && !document.hidden) openChats.mark(open, '');
}

/** Show this chat beside the one in front; ``choose`` runs when the person wants to write in it. */
export function showSideChat({session = '', key = '', label = '', choose}) {
  ensure();
  window.clearTimeout(taking);
  taking = 0;
  Object.assign(shown, {session, key, choose, draft: '', send: false});
  field.value = '';
  pane.setAttribute('aria-label', label);
  pane.hidden = false;
  list.replaceChildren();
  const loading = load();
  void showDraft();
  return loading;
}

export function hideSideChat() {
  if (!pane || pane.hidden) return;
  window.clearTimeout(taking);
  taking = 0;
  shown.turn += 1;
  shown.choose = null;
  pane.hidden = true;
  list.replaceChildren();
}
