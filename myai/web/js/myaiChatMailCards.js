// Mail previews use the existing account-bound, local-model mailbox workflow.
// Message content is always inserted as text, never as HTML.
import { mountMiniMailSearch } from './myaiMiniMail.js?v=20261206v1';

const BASE = '/api/myai/mail';

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  if (className) element.className = className;
  return element;
}
function button(text, callback) {
  const element = node('button', text);
  element.type = 'button';
  element.addEventListener('click', callback);
  return element;
}
async function read(url, options) {
  const response = await fetch(url, options);
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Die Mailanfrage ist fehlgeschlagen.');
  return result;
}

export function mountMailCards(wrap, message, {mailRequest = '', isActive = () => true, editDraft, openMail, chatModel, replyMail = null} = {}) {
  if (message.role !== 'assistant' || message.metadata?.research || message.metadata?.stopped
      || message.metadata?.response_status === 'incomplete') return false;
  const query = message.metadata?.mail_query;
  if (query && typeof query.question === 'string' && query.question.trim()) {
    // A plain search („Suche in meinen Mails nach Klara“) needs no model: the small live mail list shows it (AF2).
    if (typeof query.query === 'string') {
      return mountMiniMailSearch(wrap, query.query, {isActive, reply: replyMail, openAccounts: openMail ? () => openMail() : null});
    }
    const question = query.question.trim().slice(0, 1500);
    const card = node('section', '', 'myai-chat-card');
    const heading = node('strong', 'Mails durchsuchen');
    const status = node('p', '', 'myai-chat-card-meta');
    status.setAttribute('role', 'status');
    const controls = node('div', '', 'myai-chat-card-actions');
    const results = node('div', '', 'myai-chat-card-list');
    const select = document.createElement('select');
    select.setAttribute('aria-label', 'Postfach');
    let pending = false, generation = 0;
    const start = button('Postfächer laden', loadAccounts);
    controls.append(start);
    card.append(heading, status, controls, results);
    wrap.append(card);

    async function loadAccounts() {
      if (pending || !isActive()) return;
      pending = true; start.disabled = true; status.textContent = 'Postfächer werden geladen …';
      try {
        const data = await read(`${BASE}/accounts`, {cache:'no-store'});
        if (!isActive()) return;
        const accounts = Array.isArray(data.accounts) ? data.accounts : [];
        select.replaceChildren(new Option('Postfach auswählen', ''));
        for (const account of accounts) select.add(new Option(account.label, account.id));
        if (accounts.length === 1) select.value = accounts[0].id;
        controls.replaceChildren(select, search);
        status.textContent = accounts.length ? 'Wähle das Postfach für diese Suche.' : 'Verbinde zuerst ein Mailkonto.';
        if (!accounts.length && openMail) controls.append(button('Mailkonten öffnen', () => { if (isActive()) openMail(); }));
      } catch (error) { if (isActive()) status.textContent = error.message; }
      finally { pending = false; start.disabled = false; }
    }
    const search = button('Mails suchen', () => run());
    select.addEventListener('change', () => { generation++; results.replaceChildren(); status.textContent = ''; });
    async function run(messageId, purpose) {
      if (pending || !isActive()) return;
      const accountId = select.value;
      if (!accountId) { status.textContent = 'Bitte ein Postfach auswählen.'; return; }
      const turn = ++generation;
      pending = true; search.disabled = true; select.disabled = true;
      status.textContent = 'Postfach wird durchsucht …';
      try {
        const value = {account_id:accountId, question};
        if (['de', 'en', 'auto'].includes(query.language)) value.language = query.language;
        if (messageId) { value.message_id = messageId; value.purpose = purpose; }
        // Mail follows the chat's model unless another one is chosen for mail.
        const model = chatModel?.();
        if (model) value.chat_model = model;
        const data = await read('/api/myai/assistant/mail-query', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(value)});
        if (!isActive() || turn !== generation) return;
        results.replaceChildren();
        status.textContent = data.text && !['answer', 'draft'].includes(data.kind) ? data.text : '';
        if (['answer', 'draft'].includes(data.kind) && data.text) {
          results.append(node('p', data.kind === 'draft' ? 'Antwortentwurf' : 'Antwort'));
          results.append(node('p', data.text));
          if (data.kind === 'draft' && (openMail || editDraft)) {
            const source = data.sources?.[0];
            const recipient = source?.from?.match(/[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}/i)?.[0] || '';
            results.append(button('Entwurf bearbeiten', () => {
              if (!isActive()) return;
              if (openMail && source?.id) openMail(accountId, source.id, data.text);
              else editDraft?.({text:data.text, recipient});
            }));
          }
        }
        for (const source of Array.isArray(data.sources) ? data.sources : []) {
          const item = node('section', '', 'myai-chat-card');
          item.append(node('strong', source.subject || '(Kein Betreff)'));
          item.append(node('p', [source.from, source.date].filter(Boolean).join(' · '), 'myai-chat-card-meta'));
          if (data.kind === 'choose') {
            const purpose = data.purpose === 'draft' ? 'draft' : 'answer';
            item.append(button(purpose === 'draft' ? 'Antwort entwerfen' : 'Diese Mail auswerten', () => run(source.id, purpose)));
          }
          const excerpt = node('p', '', 'myai-chat-card-meta');
          const preview = button('Vorschau lesen', async () => {
            if (!isActive() || preview.disabled) return;
            preview.disabled = true;
            excerpt.textContent = 'Nachricht wird geladen …';
            try {
              const params = new URLSearchParams({message_id:source.id});
              const message = await read(`${BASE}/accounts/${encodeURIComponent(accountId)}/messages/read?${params}`, {cache:'no-store'});
              if (isActive() && turn === generation) excerpt.textContent = (message.body || 'Kein lesbarer Text vorhanden.').slice(0, 500) +
                (message.body?.length > 500 || message.truncated ? ' …' : '');
            } catch (error) { if (isActive() && turn === generation) excerpt.textContent = error.message; }
            finally { preview.disabled = false; }
          });
          item.append(preview, excerpt);
          if (openMail) item.append(button('Mail öffnen', () => { if (isActive()) openMail(accountId, source.id); }));
          results.append(item);
        }
      } catch (error) { if (isActive() && turn === generation) status.textContent = error.message; }
      finally { pending = false; search.disabled = false; select.disabled = false; }
    }
    void loadAccounts();
    return true;
  }
  if (!mailRequest || typeof message.content !== 'string' || !message.content.trim() || !editDraft) return false;
  const recipient = mailRequest.match(/\b(?:an|to)\s+([A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,})/i)?.[1];
  const card = node('section', '', 'myai-chat-card');
  card.append(node('strong', 'Mailentwurf'));
  if (recipient) card.append(node('p', `An: ${recipient}`, 'myai-chat-card-meta'));
  const preview = message.content.trim();
  card.append(node('p', preview.slice(0, 300) + (preview.length > 300 ? ' …' : '')));
  const actions = node('div', '', 'myai-chat-card-actions');
  actions.append(button('Als Mailentwurf verwenden', () => {
    if (isActive()) editDraft({text:message.content, recipient});
  }));
  card.append(actions); wrap.append(card);
  return true;
}
