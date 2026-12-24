// One mail window everywhere (U5 Nr. 36): Neue Mail, Antworten, Allen antworten and
// Weiterleiten in the mail area and the mail the chat prepared all open in this window.
// The window is the preview: it shows the mail as it leaves, signature included. MyAI never sends by
// itself: „Senden“ lets the server fix the exact mail (recipients, subject, files, text), the window
// shows whom it goes to and repeats the text only if the server's differs from the window's; the
// person then clicks „Jetzt senden“ and the server sends only that confirmed mail (confirm_mail).
// „Nicht wieder fragen“ there skips this question from then on, but only for a mail the person wrote
// alone: the server says so (myai/mail_compose.py), and the mail it fixed must be the one shown here.
// The text is written with the document editor (myaiDocumentRichEditor.js): the hidden [data-body]
// field holds its Markdown, and „Senden“ sends the HTML of mailHtml (myaiMailText.js). The server
// cleans that HTML and makes the text part itself (myai/mail_html.py).
import { bindDetailsMenu } from './escMenuStack.js?v=20261223v51';
import { createMailVoiceCapture } from './myaiMailVoice.js?v=20261222v13';
import { recognitionMode } from './myaiVoiceChoice.js?v=20261222v13';
import { initComposerDrafts } from './myaiComposerDrafts.js?v=20261210v9';
import { readMailRight, saveSendQuestion } from './myaiMailRights.js?v=20261209v6';
import { FORWARD_MARKER, MAX_BODY, MAX_HTML, REPLY_MARKER, chatMailStart, mailHtml, missingFilesNote, plainToMarkdown, quoteMail, replySubject, sameMailAsShown, shownMailHtml, startsAsOwn } from './myaiMailText.js?v=20261210v11';
import { createRichEditor } from './myaiDocumentRichEditor.js?v=20261206v2';
import { htmlToBlocks, renderBlocks } from './myaiRichText.js?v=20261205v1';

const BASE = '/api/myai/mail';
const LOCAL_READ_TIMEOUT = 8000;
const RECIPIENTS_TIMEOUT = 20000;
const MAX_FILES = 8;
const MAX_FILE_BYTES = 2 * 1024 * 1024;
const sendPath = id => `${BASE}/send-approvals/${encodeURIComponent(id)}`;
const AGAIN = 'Klicke noch einmal auf „Senden“.';
// MA2: while the question „Diese Mail jetzt senden?“ is open, no extra status line under it.
const states = {pending:'', executing:'Der Versand läuft.',
  sent:'Gesendet. Der Mailanbieter hat die Mail angenommen.', failed:'Der Mailanbieter hat den Versand abgelehnt.',
  unavailable:'Versandstatus nicht erreichbar. Bitte aktualisiere den Status.',
  unknown:'Versandstatus unklar. Prüfe den Gesendet-Ordner, bevor du erneut sendest.', cancelled:'Versand abgebrochen.'};
const sendStatus = approval => approval.reason === 'send_grant_changed'
  ? `Die Erlaubnis zum Senden hat sich geändert. Dein Entwurf ist noch da. ${AGAIN}`
  : approval.status in states ? states[approval.status] : 'Versandstatus ist unbekannt.';
const TITLES = {new:'Neue Mail', reply:'Antworten', replyAll:'Allen antworten', forward:'Weiterleiten'};

// HTML from the server (a signature, the mail it fixed) shown through the editor's own reading:
// only the kinds of text a mail holds come back, nothing else of the markup.
// Links there never take the app page away: they open in a new tab. With targets, a link whose
// words are not its address shows the address behind them, as in the text part („Text <Ziel>“).
function showHtml(element, html, {targets = false} = {}) {
  element.innerHTML = html ? renderBlocks(htmlToBlocks(html), {numbered:false}) : '';
  guardLinks(element, {targets});
}
function guardLinks(element, {targets = false} = {}) {
  for (const link of mailLinks(element)) {
    link.element.target = '_blank';
    link.element.rel = 'noopener noreferrer';
    if (targets && link.hidden) link.element.after(` <${link.target}>`);
  }
}
// Each link with its address; hidden: the words shown are not the address.
function mailLinks(root) {
  return [...root.querySelectorAll('a[href]')].map(element => {
    const href = element.getAttribute('href'), target = /^mailto:/i.test(href) ? href.slice(7) : href;
    const label = element.textContent.trim();
    return {element, label, target, hidden:!!label && label !== target && label !== href};
  });
}

function encodeFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener('load', () => typeof reader.result === 'string' && reader.result.includes(',')
      ? resolve({name:file.name, content:reader.result.slice(reader.result.indexOf(',') + 1)})
      : reject(new Error('Die Datei konnte nicht gelesen werden.')), {once:true});
    reader.addEventListener('error', () => reject(new Error('Die Datei konnte nicht gelesen werden.')), {once:true});
    reader.readAsDataURL(file);
  });
}

// Address suggestions for the last entry of a comma list: contacts, then senders seen in the mail list.
let contactAddresses = null;
async function knownAddresses() {
  if (!contactAddresses) {
    contactAddresses = fetch('/api/myai/contacts').then(response => response.ok ? response.json() : {contacts: []})
      .then(data => (data.contacts || []).flatMap(contact => (contact.emails || []).map(email => ({name: contact.name || '', email}))))
      .catch(() => []);
  }
  const seen = [...document.querySelectorAll('.myai-mail-from')].map(item => ({name: item.textContent, email: item.title}))
    .map(({name, email}) => ({name, email: (email.match(/<([^>]+)>/)?.[1] || email).trim()}))
    .filter(({email}) => email.includes('@'));
  const unique = new Map();
  for (const entry of [...await contactAddresses, ...seen]) {
    const key = entry.email.toLowerCase();
    if (!unique.has(key)) unique.set(key, entry);
  }
  return [...unique.values()];
}

function addressSuggestions(input) {
  const box = document.createElement('div');
  box.className = 'myai-mail-suggest';
  box.hidden = true;
  input.after(box);
  input.setAttribute('autocomplete', 'off');
  input.addEventListener('focus', () => { contactAddresses = null; });
  input.addEventListener('input', async () => {
    const parts = input.value.split(',');
    const term = parts.at(-1).trim().toLowerCase();
    const hits = term ? (await knownAddresses())
      .filter(entry => `${entry.name} ${entry.email}`.toLowerCase().includes(term)).slice(0, 6) : [];
    box.replaceChildren(...hits.map(hit => {
      const option = document.createElement('button');
      option.type = 'button';
      option.textContent = hit.name && hit.name !== hit.email ? `${hit.name} <${hit.email}>` : hit.email;
      option.addEventListener('mousedown', event => {
        event.preventDefault();
        parts[parts.length - 1] = (parts.length > 1 ? ' ' : '') + hit.email;
        input.value = parts.join(',') + ', ';
        box.hidden = true;
        input.dispatchEvent(new Event('input', {bubbles: true}));
        input.focus();
      });
      return option;
    }));
    box.hidden = !hits.length;
  });
  input.addEventListener('blur', () => { box.hidden = true; });
}

// mount: where the window lives. Options:
//   id: element id; draftKind: 'mail' (per chat conversation) or 'mailbox' (the mail area);
//   getScope(): the chat conversation (null for the mail area); getModel(): the model for
//   „Mit MyAI überarbeiten“; isBusy(): the host is working; getLanguage(): for dictation;
//   allowSend(account, platform, isCurrent): „Senden erlauben“; renewSend(account): Android
//   renewal; canRenewSend(account, platform); openAccounts(): connect a mailbox; onClose().
export function createMailWindow(mount, {
  id = '', className = '', draftKind = 'mail', getScope = () => null, getModel = async () => { throw new Error('Kein Modell eingerichtet.'); },
  isBusy = () => false, getLanguage = () => 'de', allowSend = null, renewSend = null, canRenewSend = () => false,
  openAccounts = null, onClose = null, confirm = null, toggleDock = null,
} = {}) {
  const panel = document.createElement('section');
  if (id) panel.id = id;
  panel.className = `myai-mail-window ${className}`.trim();
  panel.hidden = true;
  panel.setAttribute('aria-label', 'Mailfenster');
  panel.innerHTML = `
    <div class="myai-mail-window-header"><strong data-title>Neue Mail</strong><div class="myai-mail-window-header-actions">${toggleDock ? '<button type="button" class="myai-mail-window-dock" data-dock-toggle></button>' : ''}<button type="button" data-close aria-label="Mail schließen">×</button></div></div>
    <div class="myai-mail-need" data-need hidden><p></p><button type="button" data-need-action></button></div>
    <label class="myai-mail-window-line">Von <select data-account aria-label="Postfach"></select></label>
    <p class="myai-mail-window-reply" data-reply-line hidden><span data-reply-to></span>
      <label><input type="checkbox" data-reply-all> Allen antworten</label></p>
    <p class="myai-mail-window-reply-note" data-reply-note hidden></p>
    <div class="myai-mail-window-addresses" data-addresses>
      <label class="myai-mail-window-line">An <input data-to maxlength="8000" placeholder="Adressen mit Komma trennen" autocomplete="off"></label>
      <details class="myai-mail-copy"><summary>Cc / Bcc</summary><label class="myai-mail-window-line">Cc <input data-cc maxlength="8000"></label>
        <label class="myai-mail-window-line">Bcc <input data-bcc maxlength="8000"></label></details>
    </div>
    <label class="myai-mail-window-line">Betreff <input data-subject maxlength="998"></label>
    <textarea data-body hidden aria-hidden="true" tabindex="-1"></textarea>
    <div class="myai-mail-window-editor" data-editor></div>
    <div class="myai-mail-window-signature" data-signature aria-label="Deine Signatur" hidden></div>
    <details class="myai-mail-window-quote" data-quote-box hidden><summary data-quote-title>Ursprüngliche Nachricht</summary>
      <pre data-quote></pre></details>
    <ul class="myai-mail-window-files" data-file-list hidden></ul>
    <p class="myai-mail-window-missing" data-missing hidden></p>
    <div class="myai-mail-window-tools">
      <label class="myai-mail-window-attach">Datei anhängen<input type="file" data-files multiple></label>
      <button type="button" data-polish hidden>Mit MyAI überarbeiten</button>
      <details class="myai-mail-window-help" data-model-help hidden><summary aria-label="Was bekommt MyAI beim Überarbeiten?" title="Was bekommt MyAI beim Überarbeiten?">?</summary>
        <p class="myai-mail-window-model" data-model></p></details>
      <button type="button" data-voice hidden>Text sprechen</button>
    </div>
    <section data-proposal hidden>
      <strong>Vorschlag von MyAI</strong>
      <div class="myai-mail-window-proposal rt-editor" data-proposal-text></div>
      <p data-proposal-stale role="status" hidden>Dein Mailtext hat sich geändert. Lass die aktuelle Fassung erneut überarbeiten.</p>
      <button type="button" data-accept>Vorschlag übernehmen</button><button type="button" data-discard>Vorschlag verwerfen</button></section>
    <p role="status" data-status></p><p role="status" data-draft-notice hidden></p>
    <button type="button" data-load-draft hidden>Mailentwurf erneut laden</button>
    <section class="myai-mail-window-confirm" data-confirm-box hidden>
      <strong data-confirm-title>Diese Mail jetzt senden?</strong>
      <p data-why hidden></p>
      <pre data-snapshot tabindex="-1"></pre>
      <div class="myai-mail-window-sent rt-editor" data-snapshot-body hidden></div>
      <label class="myai-mail-window-never" data-never-row hidden><input type="checkbox" data-never> Nicht wieder fragen</label>
      <div class="myai-mail-window-actions">
        <button type="button" class="myai-mail-send-primary" data-confirm hidden>Jetzt senden</button>
        <button type="button" data-cancel hidden>Abbrechen</button>
      </div>
    </section>
    <div class="myai-mail-window-actions">
      <button type="button" class="myai-mail-send-primary" data-send>Senden</button>
      <button type="button" data-refresh hidden>Erneut nachsehen</button>
      <button type="button" data-resume hidden>Gesendet-Ordner geprüft · Entwurf weiterbearbeiten</button>
      <button type="button" data-save>Entwurf speichern</button>
      <button type="button" data-clear hidden>Neu beginnen</button>
    </div>
    <details class="myai-mail-window-recent" data-recent-box hidden><summary>Zuletzt gesendet</summary>
      <label>Mail auswählen <select data-recent></select></label></details>`;
  mount.append(panel);
  const $ = name => panel.querySelector(`[data-${name}]`);
  bindDetailsMenu($('model-help'));
  const account = $('account'), body = $('body'), status = $('status'), snapshot = $('snapshot');
  // The same editor as for documents; files dropped or pasted into it are attached.
  const editor = createRichEditor({textarea:body, host:$('editor'), label:'Text der Mail', placeholder:'Schreib hier deine Mail …',
    onNotice: message => { status.textContent = message; }, onFiles: added => addFiles(added)});
  editor.setActive(true);
  // A new mail, a loaded draft: its own undo history.
  const showText = markdown => { body.value = markdown; editor.load(); };
  const draftFields = ['to', 'cc', 'bcc', 'subject', 'body'];
  const addresses = name => $(name).value.split(',').map(value => value.trim()).filter(Boolean);
  for (const name of ['to', 'cc', 'bcc']) addressSuggestions($(name));
  let visible = false, task = null, generation = 0, revision = 0, approval = null, voiceAllowed = true;
  let accounts = [], platform = 'desktop', modelChoice = null, readAllowed = false, confirming = false;
  let loadingAccounts = false, wantedAccount = '', accountsTurn = 0, accountsReady = Promise.resolve();
  let proposalSource = null, proposalText = '';
  // Kurz nach dem Erscheinen der Rückfrage zählt „Jetzt senden“ noch nicht: ein schneller zweiter Klick auf die Stelle,
  // an der eben „Senden“ war, schickt die Mail sonst ungelesen ab.
  let confirmPauseUntil = 0;
  // reply: {message_id, all, label, subject} while the window answers a mail; files: attachments;
  // quote: the quoted mail, kept apart from the own text; missing: files to attach again;
  // pendingStart: a mail asked for while a draft was open, started with „Neu beginnen“.
  let reply = null, files = [], mode = 'new', quote = '', missing = [], pendingStart = null;
  // composeId: the server's id for a mail the person started themselves; the server marks it when
  // MyAI changes the text, and only an unmarked id may be sent without the question. A mail MyAI
  // filled in has no id. asked: what the server said about the mail it just fixed; direct: that mail
  // goes without the question; recipients: whom an answer goes to; helped: only for the line that
  // says why the question comes (the server decides without it).
  let composeId = '', composeTurn = 0, composeAsked = false, asked = null, direct = false, recipients = null, recipientsAsked = '';
  let helped = false;
  const proposalMatchesBody = () => proposalSource !== null && proposalSource === body.value;
  const storedInput = document.createElement('input');
  const notice = $('draft-notice');
  const drafts = initComposerDrafts({input:storedInput, notice, kind:draftKind, request: (url, options) =>
    fetch(url, options.method ? options : {...options, signal:AbortSignal.timeout(LOCAL_READ_TIMEOUT)})});
  let draftScope, draftReady = Promise.resolve(false), draftAccount = '', recordingEdit = false, trackedSend = null;
  let draftLoaded = false, loadingDraft = false, shownScope;

  const hasContent = () => draftFields.some(name => $(name).value.trim()) || files.length > 0 || !!reply || !!quote
    || missing.length > 0;
  const fileNames = () => [...new Set([...files.map(file => file.name.slice(0, 180)), ...missing])].filter(Boolean).slice(0, 8);
  function recordDraft() {
    const fields = Object.fromEntries(draftFields.map(name => [name, $(name).value]));
    const names = fileNames();
    const value = trackedSend || hasContent() ? JSON.stringify({account:draftAccount || account.value,
      ...fields, body_format:'markdown', mode, ...(reply ? {reply} : {}), ...(quote ? {quote} : {}), ...(names.length ? {attachment_names:names} : {}),
      ...(trackedSend ? {send_approval_id:trackedSend} : {}), ...(composeId ? {compose_id:composeId} : {})}) : '';
    if (value === storedInput.value) return;
    storedInput.value = value;
    recordingEdit = true;
    try { storedInput.dispatchEvent(new Event('input')); }
    finally { recordingEdit = false; }
  }
  storedInput.addEventListener('input', () => {
    if (recordingEdit) return;
    let value = {};
    try { if (storedInput.value) value = JSON.parse(storedInput.value); } catch (_) { return; }
    for (const name of draftFields) $(name).value = value[name] || '';
    // A draft from before the editor is plain text: shown as exactly that text.
    showText(value.body_format === 'markdown' ? body.value : plainToMarkdown(body.value));
    draftAccount = value.account || '';
    if (draftAccount) account.value = draftAccount;
    // A mailbox that is gone shows „Postfach auswählen“, never another one.
    if (account.selectedIndex < 0) account.value = '';
    reply = value.reply && typeof value.reply.message_id === 'string' ? value.reply : null;
    mode = reply ? (reply.all ? 'replyAll' : 'reply') : value.mode === 'forward' ? 'forward' : 'new';
    quote = typeof value.quote === 'string' ? value.quote : '';
    // The browser cannot keep files with a saved draft; their names say what to attach again.
    files = [];
    missing = Array.isArray(value.attachment_names) ? value.attachment_names.filter(name => typeof name === 'string') : [];
    trackedSend = value.send_approval_id || null;
    // The id belongs to the draft. A draft without one (an older draft) asks before sending.
    dropCompose(typeof value.compose_id === 'string' ? value.compose_id : '');
    if (!hasContent() && !trackedSend) newCompose();
    showMode();
    controls();
  });
  const json = value => ({method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(value)});
  const read = async (url, options) => {
    const response = await fetch(url, options);
    const result = await response.json().catch(() => ({}));
    options?.signal?.throwIfAborted();
    if (!response.ok) throw Object.assign(new Error(typeof result.detail === 'string' ? result.detail : 'Die Anfrage ist fehlgeschlagen.'), {status:response.status});
    return result;
  };
  const readSendStatus = (approvalId, signal) => read(sendPath(approvalId), {
    signal:AbortSignal.any([signal, AbortSignal.timeout(LOCAL_READ_TIMEOUT)]), cache:'no-store',
  });
  const selectedAccount = () => accounts.find(item => item.id === account.value);
  // A mail the person starts now gets its id. The request says nothing about the mail. Until the
  // id is here, and if it never comes, the mail has none and „Senden“ asks.
  function newCompose() {
    const turn = ++composeTurn;
    composeId = '';
    composeAsked = true;
    read(`${BASE}/compose`, json({})).then(result => {
      if (turn !== composeTurn || typeof result.id !== 'string') return;
      composeId = result.id;
      recordDraft();
    }).catch(() => {}).finally(() => { if (turn === composeTurn) composeAsked = false; });
  }
  function dropCompose(id = '') {
    composeTurn++;
    composeId = id;
    composeAsked = false;
  }
  // An answer goes to the people the server takes from the original mail; the window shows them.
  const recipientsKey = () => reply && selectedAccount()?.send_enabled
    ? [selectedAccount().id, reply.message_id, reply.all ? 1 : 0].join('\n') : '';
  const shownRecipients = () => recipients && recipients.key === recipientsKey() ? recipients : null;
  function loadRecipients() {
    const key = recipientsKey();
    if (!key || key === recipientsAsked) return;
    recipientsAsked = key;
    const query = new URLSearchParams({message_id:reply.message_id, reply_all:String(!!reply.all)});
    read(`${BASE}/accounts/${encodeURIComponent(selectedAccount().id)}/reply-recipients?${query}`,
      {cache:'no-store', signal:AbortSignal.timeout(RECIPIENTS_TIMEOUT)}).then(result => {
      if (key !== recipientsKey() || !Array.isArray(result.to) || !Array.isArray(result.cc)) return;
      recipients = {key, to:result.to, cc:result.cc, subject:String(result.subject ?? '')};
      showMode();
    }).catch(() => {});
  }
  // The mail as this window shows it, to compare with the one the server fixed.
  function shownMail(chosen) {
    const answer = reply ? shownRecipients() : null;
    return {account:selectedAccount()?.id, reply:reply ? {message_id:reply.message_id, all:!!reply.all} : null,
      to:reply ? answer?.to ?? null : addresses('to'), cc:reply ? answer?.cc ?? null : addresses('cc'),
      bcc:reply ? [] : addresses('bcc'), subject:reply ? answer?.subject ?? null : $('subject').value,
      html:shownMailHtml(body.value, selectedAccount()?.signature, quote), files:chosen.map(file => [file.name, file.size])};
  }

  function showMode() {
    $('title').textContent = TITLES[mode] || TITLES.new;
    $('reply-line').hidden = !reply;
    $('addresses').hidden = !!reply;
    $('reply-all').checked = !!reply?.all;
    if (reply) {
      const answer = shownRecipients();
      $('reply-to').textContent = answer
        ? [`An: ${answer.to.join(', ')}`, answer.cc.length && `Cc: ${answer.cc.join(', ')}`].filter(Boolean).join('\n')
        : reply.all ? `An: ${reply.label} und alle anderen Empfänger` : `An: ${reply.label}`;
      $('subject').value = answer ? answer.subject : reply.subject;
      // MA2: when the sender asked for answers to another address, say so instead of switching quietly.
      const sender = String(reply.label || '');
      const senderAddress = (sender.match(/<([^>]+)>/)?.[1] || sender).trim().toLowerCase();
      const elsewhere = !!answer && !reply.all && senderAddress.includes('@')
        && !answer.to.some(address => address.toLowerCase().includes(senderAddress));
      const senderName = sender.replace(/<[^>]*>/, '').replace(/"/g, '').trim() || senderAddress;
      $('reply-note').hidden = !elsewhere;
      $('reply-note').textContent = elsewhere ? `${senderName} möchte Antworten an diese Adresse bekommen.` : '';
      loadRecipients();
    } else $('reply-note').hidden = true;
    $('subject').readOnly = !!reply;
    $('quote-box').hidden = !quote;
    $('quote-title').textContent = mode === 'forward' ? 'Weitergeleitete Nachricht' : 'Ursprüngliche Nachricht';
    $('quote').textContent = quote.replace(/^\n+/, '');
  }
  function showFiles() {
    $('missing').textContent = missingFilesNote(missing);
    $('missing').hidden = !missing.length;
    const list = $('file-list');
    list.hidden = !files.length;
    list.replaceChildren(...files.map((file, index) => {
      const item = document.createElement('li');
      const name = document.createElement('span');
      name.textContent = `${file.name} · ${Math.max(1, Math.ceil(file.size / 1024))} KB`;
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.textContent = '×';
      remove.setAttribute('aria-label', `Anhang ${file.name} entfernen`);
      remove.disabled = !!trackedSend || !draftLoaded || !!task;
      remove.addEventListener('click', () => { files.splice(index, 1); showFiles(); edited(); });
      item.append(name, remove);
      return item;
    }));
  }
  // What is missing before this mail can be sent, with the button that fixes it.
  function showNeed() {
    const need = $('need'), action = $('need-action'), mailbox = selectedAccount();
    let text = '', label = '', run = null;
    if (draftAccount && !loadingAccounts && accounts.length && !accounts.some(item => item.id === draftAccount) && hasContent()) {
      // A draft of a mailbox that is gone keeps no other one by itself.
      text = reply ? 'Das Postfach dieser Antwort ist nicht mehr verbunden. Beginne neu, um aus einem anderen Postfach zu schreiben.'
        : 'Das Postfach dieses Entwurfs ist nicht mehr verbunden. Wähle unter „Von“ ein anderes.';
    } else if (!accounts.length && !loadingAccounts) {
      text = 'Verbinde zuerst ein Postfach.';
      if (openAccounts) { label = 'Postfach verbinden'; run = () => openAccounts(); }
    } else if (mailbox?.send_reconnect) {
      text = 'Die Erlaubnis zum Senden ist abgelaufen. Erneuere sie vor dem Senden.';
      if (renewSend) { label = 'Erlaubnis zum Senden erneuern'; run = () => renew(mailbox); }
    } else if (mailbox && !mailbox.send_enabled) {
      if (allowSend && mailbox.send_available !== false) {
        text = 'Zum Senden braucht MyAI einmal deine Erlaubnis. Gesendet wird trotzdem nur nach deinem Klick.';
        label = 'Senden erlauben';
        run = () => grant(mailbox);
      } else text = 'Senden ist für dieses Postfach nicht eingerichtet.';
    } else if (mailbox && renewSend && canRenewSend(mailbox, platform)) {
      label = 'Erlaubnis zum Senden erneuern';
      run = () => renew(mailbox);
    }
    need.hidden = !text && !label;
    need.querySelector('p').textContent = text;
    need.querySelector('p').hidden = !text;
    action.hidden = !label;
    action.textContent = label;
    action.onclick = run;
    action.disabled = !!task;
  }
  function controls() {
    const busy = !!task;
    const locked = !!trackedSend || !draftLoaded;
    const mailbox = selectedAccount();
    for (const name of [...draftFields, 'files', 'reply-all']) $(name).disabled = locked;
    editor.setDisabled(locked);
    $('accept').disabled = busy || locked || !proposalMatchesBody();
    $('proposal-stale').hidden = $('proposal').hidden || proposalMatchesBody();
    // „Mit MyAI überarbeiten“ only with a model and the right to let MyAI read mail (U5 E).
    $('polish').hidden = !modelChoice || !readAllowed;
    $('model-help').hidden = $('polish').hidden;
    $('polish').disabled = busy || locked || isBusy();
    $('voice').hidden = !voiceAllowed;
    $('voice').disabled = busy || locked || isBusy();
    $('send').disabled = busy || locked || !mailbox?.send_enabled;
    const pending = approval?.status === 'pending' && !direct;
    $('send').hidden = pending;
    $('confirm').hidden = $('cancel').hidden = !pending;
    // „Nicht wieder fragen“ only under a mail the person wrote alone. Whoever switched the question
    // off and is asked all the same reads why.
    const said = pending && asked?.id === approval.id ? asked : null;
    $('never-row').hidden = !said || said.written !== 'own' || !said.askOwn;
    $('never').disabled = busy;
    $('why').hidden = !said || said.askOwn;
    $('why').textContent = said?.written === 'myai' || helped ? 'MyAI hat an dieser Mail mitgeschrieben, deshalb die Rückfrage.'
      : 'Bitte prüfe diese Mail noch einmal, bevor sie rausgeht.';
    $('refresh').hidden = (!approval && !trackedSend) || approval?.status === 'pending';
    $('resume').hidden = !trackedSend || approval?.status !== 'unknown';
    $('confirm').disabled = $('cancel').disabled = $('refresh').disabled = $('resume').disabled = busy || !draftLoaded;
    if (Date.now() < confirmPauseUntil) $('confirm').disabled = true;
    $('save').disabled = $('clear').disabled = busy || locked;
    $('save').hidden = pending;
    $('clear').hidden = pending || (!hasContent() && !pendingStart);
    $('recent').disabled = busy;
    $('load-draft').hidden = draftLoaded || loadingDraft;
    account.disabled = busy || locked || !!reply || !accounts.length || (accounts.length === 1 && !!mailbox);
    // The signature stands under the text, so the window shows the whole mail.
    const signature = mailbox?.signature || '';
    if ($('signature').dataset.shown !== signature) {
      showHtml($('signature'), signature ? `<p>-- </p>${signature}` : '');
      $('signature').dataset.shown = signature;
    }
    $('signature').hidden = !signature;
    showSnapshot();
    showNeed();
    showFiles();
  }
  // The mail as the server fixed it. Whom it goes to always comes from the server; its text is
  // repeated only when it is not what the window shows (or the mail is no longer the open one).
  function showSnapshot() {
    const item = direct ? null : approval?.snapshot;
    const sent = $('snapshot-body');
    $('confirm-box').hidden = !item;
    if (!item) { snapshot.textContent = ''; sent.hidden = true; sent.replaceChildren(); return; }
    const pending = approval.status === 'pending';
    const shown = pending && typeof item.html === 'string' && item.html === shownMailHtml(body.value, selectedAccount()?.signature, quote);
    $('confirm-title').hidden = !pending;
    snapshot.textContent = [item.reply && (item.reply.all ? 'Antwort an alle im bestehenden Mailverlauf' : 'Antwort im bestehenden Mailverlauf'),
      approval.sender && `Von: ${approval.sender}`, `An: ${item.to.join(', ')}`,
      item.cc.length && `Cc: ${item.cc.join(', ')}`, item.bcc.length && `Bcc: ${item.bcc.join(', ')}`,
      `Betreff: ${item.subject}`, ...(item.attachments || []).map(file => `Anhang: ${file.name} (${file.size} Bytes)`),
      // The window shows a link by its words only; the question names where it leads.
      ...(shown ? mailLinks(new DOMParser().parseFromString(item.html, 'text/html').body)
        .filter(link => link.hidden).map(link => `Link „${link.label}“ führt zu: ${link.target}`) : []),
      shown && quote && `Darunter: „${$('quote-title').textContent}“ (im Fenster eingeklappt).`]
      .filter(Boolean).join('\n') + (shown || typeof item.html === 'string' ? '' : '\n\n' + item.body);
    // Not what the window shows: the mail as it leaves, formatted as the recipient sees it.
    const html = !shown && typeof item.html === 'string' ? item.html : '';
    if (sent.dataset.shown !== html) { showHtml(sent, html, {targets:true}); sent.dataset.shown = html; }
    sent.hidden = !html;
  }
  function showApproval(value) {
    approval = value;
    if (value) status.textContent = sendStatus(value);
    controls();
  }
  function addRecent(value) {
    const select = $('recent');
    if ([...select.options].some(option => option.value === value.id)) return;
    select.add(new Option(value.snapshot?.subject || '(Ohne Betreff)', value.id), 1);
    $('recent-box').hidden = false;
  }
  async function loadRecent() {
    const select = $('recent'), mailbox = selectedAccount();
    select.replaceChildren(new Option('Auswählen', ''));
    $('recent-box').hidden = true;
    if (!mailbox?.send_enabled) return;
    try {
      const {approvals} = await read(`${BASE}/accounts/${encodeURIComponent(mailbox.id)}/send-approvals`, {cache:'no-store'});
      if (selectedAccount() !== mailbox) return;
      for (const item of approvals || []) select.add(new Option(item.snapshot?.subject || '(Ohne Betreff)', item.id));
      $('recent-box').hidden = select.options.length < 2;
    } catch (_) {}
  }
  function settleSend(result) {
    if (trackedSend === result.id && ['sent', 'failed', 'cancelled'].includes(result.status)) {
      trackedSend = null;
      const item = result.snapshot;
      const matchesDraft = item?.account_id === (draftAccount || account.value)
        && (item.reply ? item.reply.message_id === reply?.message_id : !reply && item.subject === $('subject').value
          && ['to', 'cc', 'bcc'].every(name => JSON.stringify(item[name]) === JSON.stringify(addresses(name))));
      if (result.status === 'sent' && matchesDraft) clearDraft();
      else { recordDraft(); void drafts.saveNow(); }
    }
    showApproval(result);
  }
  function refreshSend() {
    const approvalId = trackedSend || approval?.id;
    if (!approvalId || task) return;
    status.textContent = 'Versandstatus wird geprüft …';
    void run(async signal => {
      try { return await readSendStatus(approvalId, signal); }
      catch (error) {
        signal.throwIfAborted();
        if (error.status === 404 && trackedSend === approvalId) return {...approval, id:approvalId, status:'unknown'};
        throw new Error(states.unavailable);
      }
    }, settleSend);
  }
  function edited() {
    revision++;
    recordDraft();
    if (approval?.status === 'pending') { showApproval(null); status.textContent = `Die Mail wurde geändert. ${AGAIN}`; }
    else controls();
  }
  const voice = createMailVoiceCapture({getLanguage, getRecognitionMode: recognitionMode,
    getScope: () => visible && !trackedSend && !task && !isBusy() ? {scope:getScope(), revision} : null,
    isCurrent: scope => visible && scope.scope === getScope() && scope.revision === revision,
    onTranscript: (text, scope) => {
      if (!visible || trackedSend || scope.scope !== getScope() || scope.revision !== revision) return;
      body.value = [body.value.trim(), plainToMarkdown(text)].filter(Boolean).join(' ').slice(0, MAX_BODY);
      body.dispatchEvent(new Event('input', {bubbles:true})); editor.focus();
    },
    onState: message => { status.textContent = message; $('voice').textContent = message.startsWith('Aufnahme läuft')
      ? 'Aufnahme stoppen' : message.startsWith('Sprache wird ') ? 'Erkennung abbrechen' : 'Text sprechen'; },
  });
  async function run(operation, consume) {
    if (task) return;
    const controller = new AbortController(), turn = generation;
    task = controller; controls();
    try {
      const result = await operation(controller.signal);
      if (task === controller && turn === generation && visible) consume(result);
    } catch (error) {
      if (task === controller && turn === generation && visible && error.name !== 'AbortError') status.textContent = error.message;
    } finally { if (task === controller) { task = null; confirming = false; controls(); } }
  }
  function loadAccounts() {
    accountsReady = fetchAccounts();
    return accountsReady;
  }
  async function fetchAccounts() {
    const turn = ++accountsTurn;
    loadingAccounts = true;
    status.textContent = 'Postfächer werden geladen …';
    try {
      const result = await read(`${BASE}/accounts`, {cache:'no-store'});
      if (turn !== accountsTurn || !visible) return;
      platform = result.platform === 'android' ? 'android' : 'desktop';
      accounts = result.accounts || [];
      const current = wantedAccount || draftAccount || account.value;
      account.replaceChildren(new Option('Postfach auswählen', ''));
      for (const item of accounts) account.add(new Option(item.label, item.id));
      if (current && accounts.some(item => item.id === current)) account.value = current;
      // A mail the chat prepared keeps its mailbox; never quietly another one.
      else if (accounts.length === 1 && !wantedAccount && !draftAccount) account.value = accounts[0].id;
      if (status.textContent === 'Postfächer werden geladen …') status.textContent = approval ? sendStatus(approval) : '';
      void loadSignature();
      void loadRecent();
    } catch (error) { if (turn === accountsTurn && visible) status.textContent = error.message; }
    finally { if (turn === accountsTurn) { loadingAccounts = false; loadRecipients(); controls(); } }
  }
  async function loadSignature() {
    const mailbox = selectedAccount();
    if (!mailbox || 'signature' in mailbox) return;
    try {
      const data = await read(`${BASE}/accounts/${encodeURIComponent(mailbox.id)}/signature`, {cache:'no-store'});
      mailbox.signature = String(data.html || '');
      controls();
    } catch (_) {}
  }
  async function loadModel() {
    const turn = generation;
    modelChoice = null;
    controls();
    try {
      const [choice, allowed] = await Promise.all([getModel(), readMailRight().catch(() => false)]);
      if (turn !== generation || !visible) return;
      const {label, ...rest} = choice;
      modelChoice = rest;
      readAllowed = allowed;
      $('model').textContent = `Beim Überarbeiten bekommt ${label} · ${rest.model} nur deinen eigenen Text, nicht die zitierte Mail.`;
      controls();
    } catch (_) { if (turn === generation && visible) controls(); }
  }
  function loadDraft(scope) {
    const turn = generation;
    loadingDraft = true;
    // Reopening reads the saved draft again, so a draft changed elsewhere does not stay locked here.
    draftReady = shownScope === scope ? drafts.reload() : drafts.show(scope);
    shownScope = scope;
    const waiting = 'Mailentwurf wird geladen …';
    notice.textContent = waiting;
    notice.hidden = false;
    controls();
    void draftReady.then(loaded => {
      if (!visible || turn !== generation) return;
      loadingDraft = false;
      draftLoaded = loaded;
      if (notice.textContent === waiting) {
        notice.textContent = '';
        notice.hidden = true;
      }
      // An empty window is a mail that starts now.
      if (loaded && !composeId && !composeAsked && !hasContent() && !trackedSend) newCompose();
      controls();
      if (loaded && trackedSend) refreshSend();
    });
  }
  function setVisible(value, {voice: allowVoice = voiceAllowed} = {}) {
    voiceAllowed = allowVoice;
    if (!!value === visible) { controls(); return; }
    visible = !!value; panel.hidden = !visible;
    if (visible) {
      draftLoaded = false;
      recipientsAsked = '';
      const scope = getScope();
      if (draftScope !== scope) {
        draftScope = scope;
        trackedSend = null;
        clearDraft({persist:false});
        storedInput.value = '';
        draftAccount = '';
        account.value = '';
        showApproval(null);
      }
      void loadAccounts();
      void loadModel();
      loadDraft(scope);
    } else {
      generation++; revision++; accountsTurn++;
      wantedAccount = '';
      pendingStart = null;
      direct = false;
      void drafts.saveNow();
      if (task && confirming && approval) showApproval({...approval, status:'unavailable'});
      task?.abort(); task = null; confirming = false; voice.cancel(); controls();
    }
  }
  function close() { setVisible(false); }
  function clearDraft({persist = true} = {}) {
    for (const name of [...draftFields, 'files']) $(name).value = '';
    editor.load();
    $('proposal-text').replaceChildren();
    proposalText = '';
    files = [];
    reply = null;
    quote = '';
    missing = [];
    mode = 'new';
    showMode();
    $('proposal').hidden = true;
    proposalSource = null;
    revision++;
    // The next mail is a new one: the old id goes with the old text.
    dropCompose();
    helped = false;
    // A finished send goes with the draft; an open confirmation or a send in progress stays visible.
    if (approval && !trackedSend && approval.status !== 'pending') showApproval(null);
    if (persist) { newCompose(); recordDraft(); void drafts.saveNow(); }
    controls();
  }
  const ask = (question, confirmText) => confirm ? confirm(question, confirmText) : window.styledConfirm(question, {confirmText});
  // Start a mail. values: {mode, accountId, to, cc, bcc, subject, body, files, source, replyTo, own}.
  // own: the person started this mail themselves and MyAI filled in nothing (startsAsOwn).
  // source (reply/forward): {id, from, date, subject, body}; replyTo: only the id (a reply the chat
  // prepared), the window then loads the original. The server takes recipients and thread from it.
  async function open(values = {}) {
    setVisible(true);
    const turn = generation;
    const [ready] = await Promise.all([draftReady, accountsReady]);
    if (turn !== generation || !visible || !ready) return false;
    if (values.accountId && !accounts.some(item => item.id === values.accountId)) {
      status.textContent = 'Das Postfach dieser Mail ist nicht mehr verbunden.';
      return false;
    }
    if (trackedSend || task) { status.textContent = 'Warte, bis der laufende Versand fertig ist.'; return false; }
    // „Neue Mail“ shows a draft as it is; a reply, forward or prepared mail starts a new one.
    const fresh = (values.mode && values.mode !== 'new') || ['to', 'subject', 'body'].some(name => values[name])
      || values.files?.length;
    if (!fresh) {
      // An empty window starts in the mailbox that is open in the mail area.
      if (values.accountId && !hasContent() && account.value !== values.accountId) selectAccount(values.accountId);
      pendingStart = null;
      controls();
      focusFirst();
      return true;
    }
    if (hasContent()) {
      // The draft stays in front; only „Neu beginnen“ asks before deleting it.
      pendingStart = values;
      status.textContent = 'Du hast noch einen Mailentwurf, er steht hier. „Neu beginnen“ löscht ihn und beginnt die neue Mail.';
      controls();
      focusFirst();
      return false;
    }
    return start(values);
  }
  async function start(values) {
    pendingStart = null;
    clearDraft({persist:false});
    if (approval) showApproval(null);
    status.textContent = '';
    const next = values.mode || 'new';
    const accountId = values.accountId || '';
    if (accountId) selectAccount(accountId);
    if (next === 'reply' || next === 'replyAll') {
      let source = values.source;
      if (!source && values.replyTo) {
        const turn = generation;
        status.textContent = 'Die Originalmail wird geladen …';
        try {
          source = await read(`${BASE}/accounts/${encodeURIComponent(accountId)}/messages/read?${new URLSearchParams({message_id:values.replyTo})}`,
            {cache:'no-store'});
          if (source.id !== values.replyTo) source = null;
          status.textContent = '';
        } catch (_) {
          status.textContent = 'Die Originalmail ließ sich nicht laden. Die Antwort geht trotzdem in ihren Mailverlauf.';
        }
        if (turn !== generation || !visible || hasContent()) return false;
        // Without the original the model's address is not shown as the recipient; the server takes the real one.
        source ||= {id:values.replyTo, from:'Absender der Originalmail', subject:values.subject || ''};
      }
      reply = {message_id:source.id, all:next === 'replyAll', label:String(source.from || '').slice(0, 1000) || 'Absender',
        subject:replySubject(source.subject).slice(0, 998)};
      quote = 'body' in source ? quoteMail(source, REPLY_MARKER).slice(0, MAX_BODY) : '';
      showText(String(values.body || '').slice(0, MAX_BODY));
    } else {
      $('to').value = values.to || '';
      $('cc').value = values.cc || '';
      $('bcc').value = values.bcc || '';
      $('subject').value = String(values.subject || '').slice(0, 998);
      showText(String(values.body || '').slice(0, MAX_BODY));
      quote = next === 'forward' && values.source ? quoteMail(values.source, FORWARD_MARKER).slice(0, MAX_BODY) : '';
    }
    // Files a mail starts with: the originals of a forward, a filled PDF going back in a reply.
    files = [...(values.files || [])];
    mode = next;
    // Decided here, in one step with the filling: nothing else can give a filled-in mail an id.
    if (startsAsOwn(values)) newCompose();
    else dropCompose();
    helped = !!body.value.trim();
    showMode();
    edited();
    if (values.note) status.textContent = values.note;
    focusFirst();
    return true;
  }
  function selectAccount(accountId) {
    account.value = wantedAccount = draftAccount = accountId;
    void loadSignature();
    void loadRecent();
    controls();
  }
  function focusFirst() {
    if (!reply && !$('to').value) $('to').focus({preventScroll:true});
    else editor.element.focus({preventScroll:true});
    panel.scrollIntoView?.({block:'nearest'});
  }
  // A2: a mail the chat prepared (or a chat answer used as mail); the person checks and sends.
  async function fillChatDraft(draft) {
    // The mailbox the chat chose, or nothing: never quietly another one.
    if (draft.body !== undefined && !draft.accountId) { status.textContent = 'Das Postfach dieses Entwurfs ist nicht mehr verbunden.'; return false; }
    return open(chatMailStart(draft));
  }
  // The mail of a new chat goes on with that chat: ``scope`` takes the place of ``from`` (null: the new chat).
  function rescope(from, scope) {
    if (draftScope === from) draftScope = scope;
    if (shownScope === from) shownScope = scope;
  }
  function adoptConversation(scope, from = null) {
    drafts.move(from, scope);
    rescope(from, scope);
  }
  // That chat is still without an id when the next new one begins: until then its mail has a place of its own (key).
  function setAside(key) {
    drafts.detach(key);
    rescope(null, key);
  }
  // Before going to the provider's sign-in the draft is saved. On Android the app's own sign-in
  // must start as a direct result of the tap, so an unsaved draft is saved first and the person taps again.
  async function saveBeforeLeaving(mailbox) {
    recordDraft();
    if (platform === 'android' && mailbox.provider !== 'imap' && !drafts.isSaved()) {
      status.textContent = 'Dein Entwurf wird gesichert …';
      status.textContent = await drafts.saveNow() ? 'Entwurf gesichert. Tippe noch einmal auf den Knopf.'
        : 'Der Entwurf konnte nicht gesichert werden. Versuche es erneut.';
      return false;
    }
    if (platform !== 'android' && !await drafts.saveNow()) {
      status.textContent = 'Der Entwurf konnte nicht gesichert werden. Versuche es erneut.';
      return false;
    }
    return true;
  }
  async function grant(mailbox) {
    if (!allowSend || task || !await saveBeforeLeaving(mailbox)) return;
    const turn = generation;
    const pending = allowSend(mailbox, platform, () => visible && turn === generation);
    await run(() => pending, result => {
      if (result?.send_enabled) {
        mailbox.send_enabled = true;
        loadRecipients();
        status.textContent = 'Senden ist für dieses Postfach jetzt erlaubt. Gesendet wird nur nach deinem Klick.';
        void loadRecent();
      }
    });
  }
  async function renew(mailbox) {
    if (!await saveBeforeLeaving(mailbox)) return;
    if (!renewSend?.(mailbox)) status.textContent = 'Die Erlaubnis zum Senden kann für dieses Postfach nicht erneuert werden.';
  }
  panel.addEventListener('input', event => {
    if (event.target.matches('[data-to], [data-cc], [data-bcc], [data-subject], [data-body]')) edited();
  });
  function addFiles(added) {
    if (trackedSend || !draftLoaded || task || !added.length) return;
    files.push(...added);
    missing = missing.filter(name => !files.some(file => file.name.slice(0, 180) === name));
    status.textContent = added.length === 1 ? `Angehängt: ${added[0].name}` : `${added.length} Dateien angehängt.`;
    edited();
  }
  $('files').addEventListener('change', () => {
    const added = [...$('files').files];
    $('files').value = '';
    addFiles(added);
  });
  $('reply-all').addEventListener('change', () => {
    if (!reply) return;
    reply = {...reply, all:$('reply-all').checked};
    mode = reply.all ? 'replyAll' : 'reply';
    showMode();
    edited();
  });
  account.addEventListener('change', () => {
    draftAccount = wantedAccount = account.value;
    edited(); voice.cancel();
    status.textContent = '';
    void loadSignature();
    void loadRecent();
    controls();
  });
  // The toggle shows a sign: make the window small, or show it in the right pane again. Its name says which.
  const dockSign = path => `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${path}</svg>`;
  function setDocked(value) {
    const docked = Boolean(value);
    panel.classList.toggle('is-docked', docked);
    const button = $('dock-toggle');
    if (button) {
      button.innerHTML = dockSign(docked ? '<path d="M14 4v6h6M20 4l-6 6M10 20v-6H4M4 20l6-6"/>' : '<path d="M14 4h6v6M20 4l-6 6M10 20H4v-6M4 20l6-6"/>');
      button.setAttribute('aria-label', docked ? 'Als kleines Fenster anzeigen' : 'Im rechten Bereich öffnen');
      button.title = docked ? 'Als kleines Fenster anzeigen' : 'Im rechten Bereich öffnen';
    }
  }
  $('dock-toggle')?.addEventListener('click', () => toggleDock?.());
  $('close').addEventListener('click', () => { close(); onClose?.(); });
  $('load-draft').addEventListener('click', () => { if (visible && !loadingDraft && !draftLoaded) loadDraft(getScope()); });
  $('voice').addEventListener('click', () => void (voice.busy() ? voice.stop() : voice.start()));
  window.addEventListener('myai:voice-capture-start', () => { if (voice.busy()) { revision++; voice.cancel('Andere Sprachaufnahme gestartet. Mailaufnahme verworfen.'); } });
  $('polish').addEventListener('click', () => {
    const source = body.value;
    // Only the person's own text; the quoted mail stays apart and never goes to the model.
    const text = source.trim();
    const prefix = 'Überarbeite den folgenden Mailtext sprachlich, ohne seinen Inhalt zu verändern. Behalte die Formatierung (Markdown: fett, kursiv, Listen, Links) bei. Gib nur den fertigen Mailtext aus.\n\n';
    if (!text) { status.textContent = 'Schreib zuerst einen Mailtext.'; editor.focus(); return; }
    if (prefix.length + text.length > 4000) { status.textContent = 'Zum Überarbeiten darf der Mailtext höchstens ' + (4000 - prefix.length) + ' Zeichen lang sein.'; return; }
    if (!modelChoice || !readAllowed) return;
    status.textContent = 'MyAI überarbeitet den Text …';
    $('proposal').hidden = true;
    proposalSource = null;
    // The server marks this mail before it asks the model. An id still on its way is dropped.
    const marked = composeId;
    if (!marked) dropCompose();
    helped = true;
    void run(signal => read(`${BASE}/compose/polish`, {...json({...modelChoice, instruction:prefix + text,
      ...(marked ? {compose_id:marked} : {})}), signal}), result => {
      proposalSource = source;
      proposalText = String(result.content || '').slice(0, MAX_BODY);
      // The proposal as it would look in the mail; it goes through the same serializer.
      $('proposal-text').innerHTML = mailHtml(proposalText);
      guardLinks($('proposal-text'));
      $('proposal').hidden = false;
      status.textContent = proposalMatchesBody() ? 'Prüfe den Vorschlag und übernimm ihn bei Bedarf.' : '';
    });
  });
  $('accept').addEventListener('click', () => {
    if (trackedSend || !draftLoaded || task || !proposalMatchesBody()) return;
    body.value = proposalText;
    $('proposal').hidden = true;
    proposalSource = null;
    body.dispatchEvent(new Event('input', {bubbles:true}));
    status.textContent = 'Vorschlag übernommen. Du kannst den Text weiter bearbeiten. „Rückgängig“ holt deinen Text zurück.';
    editor.focus();
  });
  $('discard').addEventListener('click', () => {
    $('proposal').hidden = true;
    proposalSource = null;
    status.textContent = 'Vorschlag verworfen.';
    controls();
  });
  $('send').addEventListener('click', () => {
    if (trackedSend) return;
    const mailbox = selectedAccount();
    if (!mailbox?.send_enabled) { showNeed(); return; }
    const html = mailHtml(body.value);
    if (html.length > MAX_HTML) { status.textContent = 'Der Text ist zu lang. Bitte kürzen.'; return; }
    const value = reply ? {reply_to_message_id:reply.message_id, html, quote, reply_all:!!reply.all}
      : {to:addresses('to'), cc:addresses('cc'), bcc:addresses('bcc'), subject:$('subject').value, html, quote};
    if (composeId) value.compose_id = composeId;
    if (!reply && !value.to.length) { status.textContent = 'Gib eine Empfängeradresse ein.'; $('to').focus(); return; }
    if (reply && !body.value.trim()) { status.textContent = 'Schreib zuerst einen Antworttext.'; editor.focus(); return; }
    const chosen = [...files], turn = revision;
    if (chosen.length > MAX_FILES || chosen.reduce((sum, file) => sum + file.size, 0) > MAX_FILE_BYTES) {
      status.textContent = 'Wähle höchstens acht Dateien mit zusammen bis zu 2 MiB.';
      return;
    }
    status.textContent = 'Die Mail wird vorbereitet …';
    void run(async signal => {
      if (chosen.length) value.attachments = await Promise.all(chosen.map(encodeFile));
      if (revision !== turn) throw new Error(`Die Mail wurde geändert. ${AGAIN}`);
      return read(`${BASE}/accounts/${encodeURIComponent(mailbox.id)}/send-approvals`, {...json(value), signal});
    }, result => {
      addRecent(result);
      if (revision !== turn) { status.textContent = `Die Mail wurde geändert. ${AGAIN}`; return; }
      $('recent').value = result.id;
      $('never').checked = false;
      const question = result.question || {};
      asked = {id:result.id, written:question.written, askOwn:question.ask_own !== false};
      // Without the question: only if the server says so (the person's own mail, after „Nicht wieder
      // fragen“) and it fixed exactly the mail this window shows. Everything else asks as before.
      direct = question.ask === false && question.written === 'own' && sameMailAsShown(result.snapshot, shownMail(chosen));
      if (direct) { showApproval(result); return; }
      confirmPauseUntil = Date.now() + 600;
      window.setTimeout(controls, 650);
      showApproval(result);
      // Whom the mail goes to and „Jetzt senden“ right below it come into view together.
      snapshot.focus({preventScroll:true});
      $('confirm').scrollIntoView?.({block:'nearest'});
    }).then(() => {
      // If the mail cannot go at once, the question comes after all.
      if (direct && !confirmSend()) { direct = false; controls(); }
    });
  });
  // The server sends the mail it fixed. The step is the same with and without the question.
  function confirmSend() {
    if (task || approval?.status !== 'pending') return false;
    const chosen = approval, path = sendPath(chosen.id);
    const never = !$('never-row').hidden && $('never').checked;
    trackedSend = chosen.id;
    voice.cancel();
    recordDraft();
    confirming = true;
    void run(async signal => {
      if (!await drafts.saveNow()) {
        if (!signal.aborted) {
          trackedSend = null;
          recordDraft();
        }
        throw new Error('Der Versandstatus konnte nicht lokal gesichert werden. Dein Entwurf ist noch da.');
      }
      signal.throwIfAborted();
      status.textContent = states.executing;
      try { return await read(`${path}/confirm`, {...json({digest:chosen.digest}), signal}); }
      catch (error) {
        signal.throwIfAborted();
        // A lost reply must not cause the browser to submit another send.
        try {
          const actual = await readSendStatus(chosen.id, signal);
          if (actual.status !== 'pending') return actual;
        } catch (_) {
          signal.throwIfAborted();
          return {...chosen, status:'unavailable'};
        }
        throw error;
      }
    }, result => {
      settleSend(result);
      // „Nicht wieder fragen“ counts once the mail it was ticked for has gone out. If saving it
      // fails, the next mail simply asks again.
      if (never && result.status === 'sent') {
        void saveSendQuestion(false).then(() => {
          if (approval?.id === result.id) status.textContent = `${sendStatus(result)} Mails, die du selbst schreibst, gehen ab jetzt ohne Rückfrage raus. Ändern: Einstellungen → „Mail und Kalender“.`.trim();
        }, () => {});
      }
    }).finally(() => { if (direct) { direct = false; controls(); } });
    return true;
  }
  $('confirm').addEventListener('click', () => { if (Date.now() >= confirmPauseUntil) confirmSend(); });
  $('cancel').addEventListener('click', () => { const chosen = approval; if (chosen) void run(signal => read(sendPath(chosen.id), {method:'DELETE', signal}), result => settleSend({...chosen, ...result})); });
  $('refresh').addEventListener('click', refreshSend);
  $('resume').addEventListener('click', () => {
    if (!trackedSend || approval?.status !== 'unknown' || task) return;
    trackedSend = null;
    recordDraft();
    void drafts.saveNow();
    showApproval(null);
    status.textContent = 'Entwurf wieder zur Bearbeitung geöffnet.';
  });
  $('recent').addEventListener('change', () => {
    const chosen = $('recent').value;
    if (!chosen) { if (approval?.id !== trackedSend) showApproval(null); return; }
    void run(signal => read(sendPath(chosen), {signal, cache:'no-store'}), showApproval);
  });
  $('save').addEventListener('click', async () => {
    if (task || trackedSend || !draftLoaded) return;
    recordDraft();
    status.textContent = await drafts.saveNow()
      ? (files.length ? 'Entwurf gespeichert. Anhänge musst du nach dem Schließen neu anhängen.' : 'Entwurf gespeichert. Er ist beim nächsten Öffnen wieder da.')
      : 'Der Entwurf konnte nicht gespeichert werden.';
  });
  $('clear').addEventListener('click', async () => {
    if (task || trackedSend || !draftLoaded) return;
    if (hasContent() && !await ask('Deinen Mailentwurf löschen und neu beginnen?', 'Löschen und neu beginnen')) return;
    const next = pendingStart;
    clearDraft();
    if (next) void start(next);
    else { status.textContent = 'Entwurf gelöscht. Du kannst neu beginnen.'; focusFirst(); }
  });
  return {setVisible, close, open, fillChatDraft, adoptConversation, setAside, aside: drafts.aside, setDocked, refreshAccounts: () => visible && loadAccounts(),
    busy:() => !!task, visible:() => visible, element:panel};
}
