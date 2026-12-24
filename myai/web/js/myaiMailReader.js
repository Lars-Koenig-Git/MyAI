// The mail area: mailboxes, list, open mail, MyAI help, signature and rights.

import { bindDetailsMenu } from './escMenuStack.js?v=20261223v51';
import { mountMailRights, readMailRight } from './myaiMailRights.js?v=20261209v6';
import { forwardSubject, mailHtml } from './myaiMailText.js?v=20261210v11';
import { createRichEditor } from './myaiDocumentRichEditor.js?v=20261206v2';
import { blocksToMarkdown, htmlToBlocks } from './myaiRichText.js?v=20261205v1';
import { mailAvatar, mailRow, mailSender } from './myaiMailRow.js?v=20261205v6';
import { saveUrl } from './myaiDownload.js?v=20261223v51';
import { readCalendarResponse } from './myaiConnectorShared.js?v=20261208v13';
import { managedMailWorkflows } from './myaiMailWorkflowRules.js?v=20261224v56';
import { hideMailNeed, managedMailMarkup, showMailHtml, showMailNeed } from './myaiMailReaderView.js?v=20261223v51';
import {
  connectAndroidMailProvider, MAIL, managedMailPlatform, openConnectorDialog, prepareDesktopMailRead,
  rememberMailLogin, rememberTidyHint, setManagedMailPlatform, tidyHintShown,
} from './myaiMailConnector.js?v=20261224v56';
import { areaMailWindow, openAreaMailWindow } from './myaiMailAreaCompose.js?v=20261224v56';

// The mailbox last looked at: Mail closes when another area opens (Automationen, Kalender …) and opens there again.
let lastAccount = '';
// What was loaded last, in this window only: a list or a mail shows at once, the list is then brought up to date.
// It ends with the page (signing out loads a new one).
const keptLists = new Map();  // address of the list -> {messages}
const keptMails = new Map();  // address of the mail -> the mail
function keep(store, key, value) {
  store.delete(key);
  store.set(key, value);
  if (store.size > 250) store.delete(store.keys().next().value);
}
// ⋯ → „So viele Mails auf einmal laden“: 50 unless the person chose another number on this device.
const COUNT_KEY = 'myai-mail-count';
const INBOX_REFRESH_MS = 30_000;
const savedCount = () => { try { return localStorage.getItem(COUNT_KEY); } catch (_) { return null; } };
function forgetKept() {
  keptLists.clear();
  keptMails.clear();
}

// show: the account to select once the list is loaded, e.g. a mailbox just connected.
export async function renderManagedMail(modal, {show = ''} = {}) {
  modal.classList.add('myai-needs-onboarding');
  const previous = modal.querySelector('.myai-mail-empty');
  previous?.dispatchEvent(new Event('myai:mail-dispose'));
  previous?.remove();
  const panel = document.createElement('section');
  panel.className = 'myai-mail-empty myai-mail-reader';
  panel.innerHTML = managedMailMarkup();
  modal.querySelector('.modal-content').append(panel);
  panel.querySelector('[data-mail-start-connect]').addEventListener('click', () => void openConnectorDialog());
  // The ⋯ menu: more mailboxes, signature and rights; in a narrow view also the filter, in a tab also
  // Kontakte and „MyAI fragen“ (there the header with these two buttons is not shown).
  const toolbarMenu = panel.querySelector('.myai-mail-account-menu');
  const filterMenu = panel.querySelector('.myai-mail-filters');
  bindDetailsMenu(toolbarMenu);
  bindDetailsMenu(filterMenu);
  const menuLink = (name, run) => panel.querySelector(name).addEventListener('click', () => {
    toolbarMenu.open = false;
    run();
  });
  menuLink('[data-myai-add-mail]', () => void openConnectorDialog());
  menuLink('[data-mail-menu-contacts]', () => void window.myaiContacts?.open?.({ fromMail: true }));
  menuLink('[data-mail-menu-ask]', () => modal.querySelector('.myai-workspace-assistant-trigger')?.click());
  menuLink('[data-mail-menu-filter]', () => {
    filterMenu.open = true;
    filterMenu.querySelector('select, input')?.focus();
  });
  const status = panel.querySelector('[role="status"]');
  const readReconnect = panel.querySelector('[data-mail-read-reconnect]');
  const easier = panel.querySelector('[data-mail-easier]');
  const form = panel.querySelector('form');
  const count = panel.querySelector('[data-mail-count]');
  if ([...count.options].some(option => option.value === savedCount())) count.value = savedCount();
  count.addEventListener('change', () => {
    try { localStorage.setItem(COUNT_KEY, count.value); } catch (_) {}
    void browse();
  });
  const list = panel.querySelector('[data-mail-matches]');
  const more = panel.querySelector('[data-mail-more]');
  const view = panel.querySelector('article');
  // Small screens show the list or the open mail, like a phone mail app.
  view.querySelector('[data-mail-back]').addEventListener('click', () => {
    readId++;
    cancelAnalysis();
    view.hidden = true;
  });
  const summary = view.querySelector('[data-mail-summary-text]');
  const question = view.querySelector('[data-mail-question]');
  const answer = view.querySelector('[data-mail-answer]');
  const draftLink = view.querySelector('[data-mail-draft-link]');
  const saveAnswer = view.querySelector('[data-mail-save-answer]');
  let requestId = 0;
  let readId = 0;
  let loading = false;
  let notice = '';
  let selectedMessage;
  let analysis = null;
  let page;
  let inboxReadAt = 0;
  let inboxRefresh = null;
  const lifecycle = new AbortController();
  const seen = new Set();
  const cancelAnalysis = () => {
    analysis?.abort();
    analysis = null;
    if (selectedMessage) panel.dispatchEvent(new Event('myai:mail-source-changed'));
    selectedMessage = null;
    delete panel.dataset.openMessage;
    delete panel.dataset.openAccount;
  };
  panel.addEventListener('myai:mail-dispose', () => {
    requestId++;
    readId++;
    cancelAnalysis();
    lifecycle.abort();
    inboxRefresh?.abort();
  }, {once:true});
  const read = async (path, options) => readCalendarResponse(await fetch(`${MAIL}${path}`, options));
  const accountPath = () => `/accounts/${encodeURIComponent(form.elements.account.value)}`;
  const pickWorkflowAccount = managedMailWorkflows(panel, read, openMessage, showWorkflowReadAccessRequired);
  let mailAccounts = new Map();
  let mailProviders = {};
  let accountsLoaded = false;
  let pendingSource;
  let workflowsAvailable = false;
  // Writing happens in the shared mail window; it learns about changed rights here.
  // „Neue Mail“ is the big button on the top left; a narrow view has it round on the bottom right.
  const compose = [...panel.querySelectorAll('[data-mail-compose]')];
  const updateSendAccount = () => {
    for (const button of compose) button.hidden = !form.elements.account.value;
    void areaMailWindow?.refreshAccounts();
    updateModify();
  };
  const writeMail = values => openAreaMailWindow({accountId:form.elements.account.value, ...values});
  for (const button of compose) button.addEventListener('click', () => { void writeMail({mode:'new'}); });
  // „E-Mail schreiben“ at a contact: only the person's click gets here, so the mail is their own.
  window.__myaiComposeEmailTo = address => writeMail({to:String(address || ''), own:true});
  // M4e: archive, delete, mark unread need the right "Aufräumen" (U5 E).
  const undo = panel.querySelector('[data-mail-undo]');
  const actionsRow = view.querySelector('.myai-mail-actions');
  let selectedRow = null;
  let undoTarget = null;
  const currentAccount = () => mailAccounts.get(form.elements.account.value);
  const modifyAllowed = () => Boolean(currentAccount()?.modify_enabled);
  // ⋯ → „Was darf MyAI?“: the one place to change the three ticks for this mailbox.
  const rightsBox = panel.querySelector('[data-mail-rights-box]');
  let pendingRights = null;
  // Ticks set before signing in stay offered until saved or closed, even when the
  // mailbox list loads again meanwhile and the box is drawn anew.
  let offeredRights = null;
  async function showRights(values = null) {
    const account = currentAccount();
    if (values) offeredRights = {id: account?.id, values};
    else if (offeredRights?.id === account?.id) values = offeredRights.values;
    const mount = rightsBox.querySelector('[data-mail-rights-mount]');
    let read = true;
    try { read = await readMailRight(); } catch (_) {}
    if (currentAccount() !== account) return;
    const shown = mountMailRights(mount, {account, read, values, platform:managedMailPlatform,
      onSaved: () => { offeredRights = null; hideMailNeed(panel); void areaMailWindow?.refreshAccounts(); }});
    if (values) shown.status.textContent = 'Tippe auf „Speichern“. Der Anbieter fragt dann noch einmal nach deiner Erlaubnis.';
  }
  rightsBox.addEventListener('toggle', () => {
    if (rightsBox.open) void showRights();
    else offeredRights = null;
  });
  // Once the person changes a tick, the box shows what is saved again when it is drawn anew.
  rightsBox.addEventListener('change', () => { offeredRights = null; });
  function offerPendingRights() {
    const rights = pendingRights;
    pendingRights = null;
    const account = currentAccount();
    if (!rights || managedMailPlatform !== 'android' || !account) return;
    if ((!rights.send || account.send_enabled) && (!rights.modify || account.modify_enabled)) return;
    toolbarMenu.open = true;
    rightsBox.open = true;
    void showRights(rights);
  }
  panel.addEventListener('myai:mail-rights', event => {
    pendingRights = event.detail;
    if (accountsLoaded) offerPendingRights();
  });
  function updateModify() {
    hideMailNeed(panel);
    if (rightsBox.open) void showRights();
    // Before U5 E an IMAP mailbox could always tidy up; say once that this is now a tick.
    const account = currentAccount();
    if (account?.provider === 'imap' && !account.modify_enabled && !tidyHintShown(account.id)) {
      rememberTidyHint(account.id);
      panel.dispatchEvent(new CustomEvent('myai:mail-notice',
        {detail:'Aufräumen ist jetzt aus – unter ⋯ → „Was darf MyAI?“ einschalten.'}));
    }
  }
  const changeRequest = (path, id, action, origin) => read(`${path}/messages/change`, {method:'POST',
    headers:{'Content-Type':'application/json'}, body:JSON.stringify({message_id:id, action, ...(origin ? {origin} : {})})});
  const changeButtons = [...view.querySelectorAll('[data-mail-change]')];
  const offerModify = account => showMailNeed(panel, actionsRow,
    account?.provider === 'imap' ? 'Zum Archivieren, Löschen und Markieren braucht MyAI einmal deine Erlaubnis.'
      : `Zum Archivieren, Löschen und Markieren braucht MyAI einmal deine Erlaubnis bei ${account?.provider === 'google' ? 'Google' : 'Microsoft'}.`,
    {label:'Aufräumen erlauben', run:grantModify});
  const done = {archive:'Archiviert.', delete:'In den Papierkorb verschoben.', unread:'Als ungelesen markiert.'};
  view.querySelectorAll('[data-mail-change]').forEach(button => button.addEventListener('click', async () => {
    if (!selectedMessage) return;
    const action = button.dataset.mailChange;
    const account = currentAccount();
    if (!account?.modify_enabled || account.modify_reconnect) {
      if (!account?.modify_available) {
        showMailNeed(panel, actionsRow, 'Archivieren und Löschen kommt für dieses Postfach auf dem Handy später.');
        return;
      }
      offerModify(account);
      return;
    }
    const {message, path} = selectedMessage;
    const row = selectedRow;
    undo.hidden = true;
    status.textContent = 'Wird geändert …';
    changeButtons.forEach(item => { item.disabled = true; });
    try {
      const data = await changeRequest(path, message.id, action);
      if (!data.changed) {
        status.textContent = action === 'archive' ? 'Diese Mail liegt nicht im Posteingang.' : 'Diese Mail liegt schon im Papierkorb.';
        return;
      }
      if (action === 'unread') {
        row?.classList.remove('read');
        row?.classList.add('unread');
        message.unread = true;
      } else {
        row?.remove();
        readId++;
        cancelAnalysis();
        view.hidden = true;
        undoTarget = data.undo ? {path, ...data.undo} : null;
        undo.hidden = !undoTarget;
      }
      listsChanged();
      status.textContent = done[action];
    } catch (error) {
      if (error.message.includes('Aufräumen')) {
        offerModify(account);
        account.modify_enabled = false;
      } else status.textContent = error.message;
    } finally { changeButtons.forEach(item => { item.disabled = false; }); }
  }));
  undo.addEventListener('click', async () => {
    if (!undoTarget) return;
    const target = undoTarget;
    undoTarget = null;
    undo.hidden = true;
    try {
      await changeRequest(target.path, target.message_id, 'restore', target.origin);
      listsChanged();
      await browse();
      status.textContent = 'Wieder dort, wo die Mail vorher lag.';
    } catch (error) { status.textContent = error.message; }
  });
  async function grantModify() {
    const account = currentAccount();
    if (!account) return;
    if (managedMailPlatform === 'android' && ['google', 'microsoft'].includes(account.provider)
        && /^mail-[a-f0-9]{64}$/.test(account.id)) {
      // The Android app starts its sign-in only from the tap itself.
      rememberMailLogin({send: account.id});
      window.location.assign(`/myai/android/mail-${account.provider}-modify/${account.id}`);
      return;
    }
    try {
      const data = await read(`${accountPath()}/modify-access`, {method:'POST'});
      if (typeof data.android_path === 'string' && /^\/myai\/android\/mail-(google|microsoft)-modify\/mail-[a-f0-9]{64}$/.test(data.android_path)) {
        rememberMailLogin({send: account.id});
        window.location.assign(data.android_path);
      } else if (data.authorization_url) {
        rememberMailLogin({send: account.id});
        window.location.assign(data.authorization_url);
      } else if (data.modify_enabled) {
        account.modify_enabled = true;
        updateModify();
        status.textContent = 'Aufräumen ist für dieses Postfach jetzt erlaubt.';
      }
    } catch (error) { status.textContent = error.message; }
  }
  // Signature per mailbox, added by MyAI when the preview is built (M4f).
  const signature = panel.querySelector('[data-mail-signature]');
  const signatureStatus = panel.querySelector('[data-mail-signature-status]');
  // Written with the same editor as mails and documents; stored as the HTML a mail holds.
  const signatureEditor = createRichEditor({textarea:signature, host:panel.querySelector('[data-mail-signature-editor]'),
    label:'Signatur für dieses Postfach', placeholder:'z. B. Viele Grüße, Jonas',
    onNotice: message => { signatureStatus.textContent = message; }, onFiles: () => {
      signatureStatus.textContent = 'Dateien gehören nicht in die Signatur. Hänge sie an die Mail an.'; }});
  signatureEditor.setActive(true);
  const showSignature = html => {
    signature.value = html ? blocksToMarkdown(htmlToBlocks(html)) : '';
    signatureEditor.load();
  };
  const loadSignature = async () => {
    const account = form.elements.account.value;
    signatureStatus.textContent = '';
    showSignature('');
    if (!account) return;
    try {
      const data = await read(`${accountPath()}/signature`);
      if (form.elements.account.value === account) showSignature(data.html);
    } catch (error) { signatureStatus.textContent = error.message; }
  };
  panel.querySelector('[data-mail-signature-save]').addEventListener('click', async () => {
    try {
      const data = await read(`${accountPath()}/signature`, {method:'PUT', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({html:mailHtml(signature.value)})});
      showSignature(data.html);
      void areaMailWindow?.refreshAccounts();
      signatureStatus.textContent = data.text ? 'Gespeichert. Sie steht ab jetzt unter jeder Mail.' : 'Signatur entfernt.';
    } catch (error) { signatureStatus.textContent = error.message; }
  });

  function updateReadReconnect() {
    const account = mailAccounts.get(form.elements.account.value);
    const androidGoogle = managedMailPlatform === 'android' && account?.provider === 'google';
    const canReconnect = account?.read_reconnect && mailProviders[account.provider];
    readReconnect.hidden = !androidGoogle && !canReconnect;
    // Google may end its sign-in again and again (test registration); an app password stays. A mailbox with a
    // password offers the same steps once its provider refuses that password.
    const refused = account?.password_refused === true;
    easier.hidden = !refused && (readReconnect.hidden || account?.provider !== 'google');
    easier.textContent = refused ? 'Neu verbinden' : 'Mit eigenem Passwort verbinden';
    if (account?.read_reconnect) status.textContent = easier.hidden ? 'Bitte die Lesefreigabe für dieses Postfach erneuern.'
      : 'Google hat die Anmeldung für dieses Postfach beendet. Erneuere sie. Passiert das immer wieder, verbinde es mit eigenem Passwort.';
  }
  easier.addEventListener('click', () => {
    const account = currentAccount();
    const address = String(account?.label || '').split(' ')[0];
    void openConnectorDialog(address.includes('@') ? {address, provider: account.provider === 'google' ? 'gmail' : '', ownPassword: true} : {});
  });
  function showWorkflowReadAccessRequired() {
    const account = mailAccounts.get(form.elements.account.value);
    if (!account) return;
    account.workflows_waiting_for_read = account.read_reconnect = true;
    updateReadReconnect();
  }
  function showReadReconnectAfterError(error) {
    const account = mailAccounts.get(form.elements.account.value);
    if (!account || !error.mailReconnect) return;
    if (error.mailReconnect === 'read') account.read_reconnect = true;
    else account.password_refused = true;
    updateReadReconnect();
  }
  readReconnect.addEventListener('click', async () => {
    const account = mailAccounts.get(form.elements.account.value);
    if (readReconnect.hidden || !account) return;
    if (managedMailPlatform === 'android') { connectAndroidMailProvider(account.provider); return; }
    readReconnect.disabled = true;
    status.textContent = 'Anmeldung für dieses Postfach wird vorbereitet …';
    const current = () => panel.isConnected && !modal.classList.contains('hidden')
      && form.elements.account.value === account.id;
    try {
      const url = await prepareDesktopMailRead(account.provider, account.id);
      if (!current()) return;
      rememberMailLogin({read:account.id});
      window.location.assign(url);
    } catch (error) {
      if (current()) status.textContent = error.status === 409
        ? 'Die Anmeldung für diesen Anbieter muss in MyAI eingerichtet werden. Öffne „Mailkonto verbinden“.'
        : 'Die Anmeldung konnte nicht gestartet werden. Versuche es erneut.';
    } finally {
      readReconnect.disabled = false;
    }
  });

  function revealSource({accountId, messageId, draft}) {
    if (!accountsLoaded) {
      pendingSource = {accountId, messageId, draft};
      return;
    }
    if (!mailAccounts.has(accountId)) {
      status.textContent = 'Dieses Postfach ist nicht mehr verbunden.';
      return;
    }
    if (form.elements.account.value !== accountId) {
      form.elements.account.value = accountId;
      form.elements.account.dispatchEvent(new Event('change'));
    }
    void openMessage(accountPath(), messageId, draft);
  }
  panel.addEventListener('myai:mail-source', event => revealSource(event.detail));
  // A message after a sign-in; while the list loads it waits for the list.
  panel.addEventListener('myai:mail-notice', event => {
    notice = String(event.detail || '');
    status.textContent = notice;
    if (accountsLoaded && !loading) notice = '';
  });

  async function openMessage(path, id, prepared = '') {
    const turn = ++readId;
    cancelAnalysis();
    hideMailNeed(panel);
    view.hidden = true;
    status.textContent = 'Nachricht wird geöffnet …';
    try {
      const address = mailAddress(path, id);
      // A draft can change elsewhere; a mail that came or went stays as it is.
      const draft = form.elements.folder.value === 'drafts';
      const opened = (!draft && keptMails.get(address)) || await read(address);
      if (turn !== readId || !panel.isConnected) return;
      if (!draft) keep(keptMails, address, opened);
      view.querySelector('h3').textContent = opened.subject || '(Ohne Betreff)';
      const sender = mailSender(opened);
      const avatar = mailAvatar(sender);
      avatar.dataset.mailAvatar = '';
      view.querySelector('[data-mail-avatar]').replaceWith(avatar);
      view.querySelector('[data-mail-from-name]').textContent = sender;
      const from = String(opened.from || '').match(/<([^>]+)>/)?.[1] || '';
      view.querySelector('[data-mail-from]').textContent = from === sender ? '' : from;
      const sent = new Date(opened.date || '');
      view.querySelector('[data-mail-when]').textContent = Number.isNaN(sent.getTime()) ? String(opened.date || '')
        : sent.toLocaleString('de-DE', {day:'numeric', month:'short', year:'numeric', hour:'2-digit', minute:'2-digit'});
      view.querySelector('pre').textContent = opened.body;
      showMailHtml(view, opened.body_html);
      summary.textContent = '';
      question.value = '';
      answer.textContent = '';
      view.querySelector('[data-mail-question-box]').open = false;
      attachmentPanel.open = false;
      attachmentPanel.hidden = true;
      attachmentList.replaceChildren();
      attachmentStatus.textContent = '';
      draftLink.hidden = true;
      saveAnswer.hidden = true;
      selectedMessage = {path, message: opened, accountId: form.elements.account.value};
      void loadAttachments(selectedMessage);
      panel.dataset.openMessage = opened.id || id;
      panel.dataset.openAccount = form.elements.account.value;
      view.hidden = false;
      view.scrollTop = 0;
      status.textContent = opened.truncated ? 'Der Nachrichtentext wird gekürzt angezeigt.' : '';
      // A reply the chat prepared for this mail opens in the mail window.
      if (prepared) void writeAnswer('reply', prepared);
    } catch (error) {
      if (turn === readId) {
        status.textContent = error.message;
        showReadReconnectAfterError(error);
      }
    }
  }

  const attachmentPanel = view.querySelector('[data-mail-attachments]');
  const attachmentList = attachmentPanel.querySelector('ul');
  const attachmentStatus = attachmentPanel.querySelector('[role="status"]');
  // Antworten, Allen antworten and Weiterleiten open the mail window with the quoted mail below
  // (U5 Nr. 36). The server takes recipients and thread of a reply from the original mail.
  // text: a reply MyAI prepared; only the buttons, which give none, start the person's own mail.
  function writeAnswer(mode, text) {
    if (!selectedMessage) return Promise.resolve(false);
    const {message, accountId} = selectedMessage;
    return openAreaMailWindow({mode, accountId, source:message, body:text || '', own:text === undefined});
  }
  view.querySelector('[data-mail-reply]').addEventListener('click', () => { void writeAnswer('reply'); });
  view.querySelector('[data-mail-reply-all]').addEventListener('click', () => { void writeAnswer('replyAll'); });
  // Weiterleiten brings the original files along.
  view.querySelector('[data-mail-forward]').addEventListener('click', async () => {
    if (!selectedMessage) return;
    const selection = selectedMessage;
    const {message, path, accountId} = selection;
    const files = [];
    status.textContent = 'Anhänge werden für die Weiterleitung geladen …';
    try {
      const params = new URLSearchParams({message_id: message.id});
      const base = `${path}/messages/attachments`;
      const data = await read(`${base}?${params}`);
      for (const item of data.attachments || []) {
        if (!item.downloadable) continue;
        const download = new URLSearchParams(params);
        download.set('attachment_id', item.id);
        const response = await fetch(`${MAIL}${base}/download?${download}`);
        if (!response.ok) throw new Error(`Anhang „${item.name}“ konnte nicht geladen werden.`);
        files.push(new File([await response.blob()], item.name));
      }
    } catch (error) {
      if (selection === selectedMessage) status.textContent = `${error.message} Die Weiterleitung geht ohne Anhänge weiter.`;
    }
    if (selection !== selectedMessage) return;
    if (status.textContent.startsWith('Anhänge werden')) status.textContent = '';
    void openAreaMailWindow({mode:'forward', accountId, subject:forwardSubject(message.subject), source:message, files, own:true});
  });

  // MA1: „Anhänge“ shows only for a mail that has some, with their number; they are listed right away
  // (closed). If the list cannot be loaded, „Anhänge“ stays and opening it tries again.
  const attachmentSummary = attachmentPanel.querySelector('summary');
  let attachmentsOf = null;
  attachmentPanel.addEventListener('toggle', () => {
    if (attachmentPanel.open && selectedMessage && attachmentsOf !== selectedMessage) void loadAttachments(selectedMessage);
  });

  async function loadAttachments(selection) {
    const params = new URLSearchParams({message_id:selection.message.id});
    const base = `${selection.path}/messages/attachments`;
    attachmentsOf = null;
    attachmentList.replaceChildren();
    attachmentStatus.textContent = attachmentPanel.open ? 'Anhänge werden geladen …' : '';
    try {
      const data = await read(`${base}?${params}`);
      if (selection !== selectedMessage || !panel.isConnected) return;
      attachmentsOf = selection;
      attachmentSummary.textContent = data.attachments.length > 1 ? `Anhänge (${data.attachments.length})` : 'Anhang';
      attachmentPanel.hidden = !data.attachments.length;
      for (const item of data.attachments) {
        const row = document.createElement('li');
        if (item.downloadable) {
          const link = document.createElement('a');
          const download = new URLSearchParams(params);
          download.set('attachment_id', item.id);
          link.href = `${MAIL}${base}/download?${download}`;
          link.download = '';
          link.textContent = item.name;
          // Daten verwalten, Paket 2: the attachment says where it went (in the Android app as well).
          link.addEventListener('click', event => {
            event.preventDefault();
            saveUrl(link.href, item.name).catch(() => {});
          });
          row.append(link);
          if (/\.pdf$/i.test(item.name || '')) row.append(' ', pdfButton(item, link.href, selection));
        } else row.textContent = `${item.name} · Herunterladen nicht möglich`;
        if (typeof item.size === 'number') row.append(` · ${Math.ceil(item.size / 1024)} KB`);
        attachmentList.append(row);
      }
      attachmentStatus.textContent = '';
    } catch (error) {
      if (selection !== selectedMessage) return;
      attachmentSummary.textContent = 'Anhänge';
      attachmentPanel.hidden = false;
      attachmentStatus.textContent = error.message;
    }
  }

  // A PDF attachment opens in MyAI: look at it, fill it, sign it. „Per Mail zurückschicken“ there
  // opens the answer to this mail with the filled copy attached; nothing is sent without „Senden“.
  function pdfButton(item, href, selection) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'myai-mail-attachment-open';
    button.dataset.mailPdf = '';
    button.textContent = 'Öffnen';
    button.setAttribute('aria-label', `${item.name} öffnen`);
    button.addEventListener('click', async () => {
      const shown = () => selection === selectedMessage && panel.isConnected;
      button.disabled = true;
      attachmentStatus.textContent = 'PDF wird geöffnet …';
      try {
        const response = await fetch(href);
        if (!response.ok) throw new Error(`Anhang „${item.name}“ konnte nicht geladen werden.`);
        const file = new File([await response.blob()], item.name, {type:'application/pdf'});
        const {message, accountId} = selection;
        const view = await import('./myaiPdf.js?v=20261224v56');
        if (shown()) attachmentStatus.textContent = '';
        await view.openPdfFile(file, {
          reply: filled => openAreaMailWindow({mode:'reply', accountId, source:message, files:[filled], own:true}),
        });
      } catch (error) {
        if (shown()) attachmentStatus.textContent = /^(Das|Der|Die|Anhang) /.test(error.message || '') ? error.message : 'Das PDF ließ sich nicht öffnen.';
      } finally { button.disabled = false; }
    });
    return button;
  }

  // The unfinished mail of the mail window also shows under „Entwürfe“, above the provider's drafts.
  async function showLocalDraft(seq) {
    let draft = null;
    try {
      const response = await fetch('/api/myai/assistant/composer-draft?kind=mailbox', {cache:'no-store'});
      const stored = response.ok ? await response.json() : {};
      draft = stored.text ? JSON.parse(stored.text) : null;
    } catch (_) { return; }
    if (seq !== requestId || !panel.isConnected || !draft || form.elements.folder.value !== 'drafts') return;
    list.querySelector('.myai-mail-local-draft')?.remove();
    const row = mailRow({from_name:'Entwurf in MyAI', subject:draft.reply?.subject || draft.subject || '(Ohne Betreff)',
      preview:String(draft.body || '').trim().slice(0, 120)});
    row.classList.add('myai-mail-local-draft');
    row.addEventListener('click', () => { void openAreaMailWindow({}); });
    list.prepend(row);
  }
  const draftWatch = new AbortController();
  panel.addEventListener('myai:mail-dispose', () => draftWatch.abort(), {once:true});
  window.addEventListener('myai:mail-draft-changed', () => {
    if (panel.isConnected && form.elements.folder.value === 'drafts' && !loading) void browse();
  }, {signal:draftWatch.signal});
  const mailAddress = (path, id) => `${path}/messages/read?${new URLSearchParams({message_id:id})}`;
  // The listed mails are fetched too, one after the other, so that opening one need not wait. Only from Google and
  // Microsoft: an own mail server would see a new sign-in for every mail.
  async function readAhead(turn, path, messages) {
    if (!['google', 'microsoft'].includes(currentAccount()?.provider) || form.elements.folder.value === 'drafts'
        || navigator.connection?.saveData) return;
    for (const {id} of messages) {
      const address = mailAddress(path, id);
      if (keptMails.has(address)) continue;
      if (turn !== requestId || !panel.isConnected) return;
      try {
        const mail = await read(address);
        if (panel.isConnected) keep(keptMails, address, mail);
      } catch (_) { return; }
    }
  }
  let changes = 0;
  // A mail was moved here: the lists kept so far, and one still on its way, show it in its old place.
  function listsChanged() {
    keptLists.clear();
    changes += 1;
  }
  // renew: the rows shown so far are from the last time; the mail that is open stays open.
  function showRows(path, messages, {renew = false} = {}) {
    if (renew) {
      const chosen = selectedRow?.isConnected ? selectedRow.dataset.mailId : '';
      list.querySelectorAll('.myai-mail-row[data-mail-id]').forEach(row => row.remove());
      seen.clear();
      for (const row of addRows(path, messages)) if (chosen && row.dataset.mailId === chosen) {
        row.classList.add('selected', 'read');
        selectedRow = row;
      }
    } else addRows(path, messages);
  }
  function addRows(path, messages) {
    const rows = [];
    for (const message of messages) {
      if (seen.has(message.id)) continue;
      seen.add(message.id);
      const button = mailRow(message);
      button.dataset.mailId = message.id;
      button.addEventListener('click', async () => {
        list.querySelector('.myai-mail-row.selected')?.classList.remove('selected');
        button.classList.add('selected', 'read');
        selectedRow = button;
        await openMessage(path, message.id);
        // Like a mail program: opening marks it read, once "Mails ändern" is allowed.
        if (message.unread && modifyAllowed() && selectedMessage?.message?.id === message.id) {
          changeRequest(path, message.id, 'read').then(() => { message.unread = false; }).catch(() => {});
        }
      });
      list.append(button);
      rows.push(button);
    }
    return rows;
  }
  async function browse(append = false) {
    if (append && (!page?.cursor || more.disabled)) return;
    const seq = ++requestId;
    inboxRefresh?.abort();
    const next = append ? page.cursor : '';
    if (!append) {
      readId++;
      cancelAnalysis();
      undo.hidden = true;
      list.replaceChildren();
      seen.clear();
      view.hidden = true;
      const params = new URLSearchParams();
      const fields = new FormData(form);
      for (const [name, value] of fields) {
        if (name !== 'account' && value) params.set(name, value);
      }
      params.set('limit', count.value);
      params.set('tz', Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC');
      page = {path: accountPath(), params, cursor:'', first:[], older:[]};
      more.hidden = true;
      if (form.elements.folder.value === 'drafts') void showLocalDraft(seq);
    }
    more.disabled = true;
    loading = true;
    const {path, params} = page;
    inboxReadAt = Date.now();
    const query = new URLSearchParams(params);
    if (next) query.set('cursor', next);
    const address = `${path}/messages?${query}`;
    const kept = append ? null : keptLists.get(address);
    if (kept) showRows(path, kept.messages);
    status.textContent = kept ? '' : 'Nachrichten werden geladen …';
    try {
      let before;
      let data;
      do {
        before = changes;
        data = await read(address);
        if (seq !== requestId || !panel.isConnected) return;
      } while (before !== changes);
      const account = mailAccounts.get(form.elements.account.value);
      if (account?.read_reconnect && !account.workflows_waiting_for_read) {
        account.read_reconnect = false;
        updateReadReconnect();
      }
      if (account?.password_refused) {
        account.password_refused = false;
        updateReadReconnect();
      }
      const same = kept && JSON.stringify(kept.messages) === JSON.stringify(data.messages);
      if (append) page.older.push(...data.messages);
      else page.first = data.messages;
      if (!same) {
        if (!append) keep(keptLists, address, {messages:data.messages});
        showRows(path, data.messages, {renew:Boolean(kept)});
      }
      page.cursor = data.next_cursor;
      more.hidden = !page.cursor;
      status.textContent = [notice, seen.size ? '' :
        page.cursor ? 'Auf dieser Seite sind keine Treffer. Weitere Seiten sind verfügbar.' : 'Keine Nachrichten gefunden.']
        .filter(Boolean).join(' ');
      notice = '';
      void readAhead(seq, path, data.messages);
    } catch (error) {
      if (seq === requestId) {
        status.textContent = [notice, error.message].filter(Boolean).join(' ');
        notice = '';
        showReadReconnectAfterError(error);
      }
    }
    finally {
      if (seq === requestId) {
        more.disabled = false;
        loading = false;
      }
    }
  }
  const inboxVisible = () => panel.isConnected && panel.checkVisibility() && document.visibilityState === 'visible'
    && window.__myaiAndroidForeground !== false;
  async function refreshInbox() {
    if (!inboxVisible() || loading || inboxRefresh || !page || page.params.get('folder') !== 'inbox'
        || currentAccount()?.read_reconnect || currentAccount()?.password_refused
        || Date.now() - inboxReadAt < INBOX_REFRESH_MS) return;
    const target = page;
    const turn = requestId;
    const revision = changes;
    inboxReadAt = Date.now();
    inboxRefresh = new AbortController();
    const address = `${target.path}/messages?${target.params}`;
    try {
      const {messages, next_cursor: next} = await read(address, {signal: inboxRefresh.signal, cache:'no-store'});
      if (turn !== requestId || revision !== changes || !inboxVisible()) return;
      if (JSON.stringify(target.first) !== JSON.stringify(messages)) {
        const scroll = list.scrollTop;
        const focused = list.contains(document.activeElement) ? document.activeElement?.dataset.mailId : '';
        target.first = messages;
        keep(keptLists, address, {messages});
        showRows(target.path, [...messages, ...target.older], {renew:true});
        list.scrollTop = scroll;
        if (focused) list.querySelector(`[data-mail-id="${CSS.escape(focused)}"]`)?.focus({preventScroll:true});
        if (seen.size && status.textContent.startsWith('Keine Nachrichten gefunden.')) status.textContent = '';
        if (!seen.size) status.textContent = 'Keine Nachrichten gefunden.';
      }
      if (!target.older.length) target.cursor = next;
      more.hidden = !target.cursor;
    } catch (error) {
      if (turn === requestId && revision === changes && inboxVisible()) showReadReconnectAfterError(error);
    } finally {
      inboxRefresh = null;
    }
  }
  const timer = window.setInterval(() => {
    if (panel.isConnected) void refreshInbox();
    else lifecycle.abort();
  }, INBOX_REFRESH_MS);
  lifecycle.signal.addEventListener('abort', () => window.clearInterval(timer), {once:true});
  const wakeInbox = () => {
    if (inboxVisible()) void refreshInbox();
    else inboxRefresh?.abort();
  };
  const whileOpen = {signal: lifecycle.signal};
  document.addEventListener('visibilitychange', wakeInbox, whileOpen);
  window.addEventListener('focus', wakeInbox, whileOpen);
  window.addEventListener('myai:android-foreground', wakeInbox, whileOpen);
  async function assist(action) {
    if (!selectedMessage || analysis) return;
    const turn = readId;
    const controller = new AbortController();
    analysis = controller;
    status.textContent = 'MyAI arbeitet …';
    try {
      const {message, path} = selectedMessage;
      const data = await read(`${path}/assist`, {method:'POST', signal:controller.signal,
        headers:{'Content-Type':'application/json'}, body: JSON.stringify({message_id: message.id, action})});
      if (turn !== readId || !panel.isConnected) return;
      if (action === 'summary') summary.textContent = data.text;
      status.textContent = '';
      // The drafted reply opens in the mail window, ready to check and change.
      if (action === 'draft') void writeAnswer('reply', data.text);
    } catch (error) {
      if (turn === readId && error.name !== 'AbortError') status.textContent = error.message;
    } finally { if (analysis === controller) analysis = null; }
  }
  view.querySelector('[data-mail-summary]').addEventListener('click', () => assist('summary'));
  view.querySelector('[data-mail-draft]').addEventListener('click', () => assist('draft'));
  view.querySelector('[data-mail-ask]').addEventListener('click', async () => {
    if (!selectedMessage || analysis) return;
    const text = question.value.trim();
    if (!text) { status.textContent = 'Bitte eine Frage eingeben.'; return; }
    const turn = readId;
    const controller = new AbortController();
    analysis = controller;
    answer.textContent = '';
    saveAnswer.hidden = true;
    status.textContent = 'MyAI arbeitet …';
    try {
      const {message, path} = selectedMessage;
      const data = await read(`${path}/chat`, {method:'POST', signal:controller.signal,
        headers:{'Content-Type':'application/json'}, body: JSON.stringify({message_ids:[message.id], question:text})});
      if (turn !== readId || !panel.isConnected) return;
      answer.textContent = data.text;
      saveAnswer.disabled = false;
      saveAnswer.hidden = !answer.textContent.trim();
      status.textContent = '';
    } catch (error) {
      if (turn === readId && error.name !== 'AbortError') status.textContent = error.message;
    } finally { if (analysis === controller) analysis = null; }
  });
  async function saveMailDocument(button, kind, content) {
    if (!selectedMessage || !content.trim()) return;
    const turn = readId;
    button.disabled = true;
    try {
      const response = await fetch('/api/document', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({title:`${kind} · ${selectedMessage.message.subject || 'Ohne Betreff'}`,
          language:'text', content})});
      const result = await readCalendarResponse(response);
      if (turn !== readId || !panel.isConnected) return;
      draftLink.href = `#document-${encodeURIComponent(result.id)}`;
      draftLink.hidden = false;
      status.textContent = 'In Dokumente gespeichert.';
    } catch (error) {
      if (turn === readId) { status.textContent = error.message; button.disabled = false; }
    }
  }
  saveAnswer.addEventListener('click', () => saveMailDocument(saveAnswer, 'Mailnotiz', answer.textContent));
  // Folder tabs above the list, the same choice as the folder filter.
  const folders = panel.querySelectorAll('[data-mail-folder]');
  const showFolder = () => folders.forEach(tab => tab.setAttribute('aria-pressed', String(tab.dataset.mailFolder === form.elements.folder.value)));
  folders.forEach(tab => tab.addEventListener('click', () => {
    form.elements.folder.value = tab.dataset.mailFolder;
    showFolder();
    void browse();
  }));
  form.elements.folder.addEventListener('change', showFolder);
  showFolder();
  // Reiter in einem Chat: Suche, Ordner, Filter und die geöffnete Mail lassen sich lesen und wieder einsetzen.
  let pendingView = null;
  const readView = () => ({
    account: form.elements.account.value,
    query: form.elements.query.value,
    folder: form.elements.folder.value,
    sender: form.elements.sender.value,
    subject: form.elements.subject.value,
    since: form.elements.since.value,
    until: form.elements.until.value,
    unread: form.elements.unread.checked,
    attachments: form.elements.attachments.checked,
    open: selectedMessage?.message?.id ? {account: selectedMessage.accountId, id: selectedMessage.message.id} : null,
  });
  const applyView = async (view = {}) => {
    for (const name of ['query', 'sender', 'subject', 'since', 'until']) form.elements[name].value = String(view[name] || '').slice(0, 320);
    form.elements.folder.value = ['inbox', 'all', 'sentitems', 'drafts'].includes(view.folder) ? view.folder : 'inbox';
    form.elements.unread.checked = view.unread === true;
    form.elements.attachments.checked = view.attachments === true;
    showFolder();
    if (view.account && mailAccounts.has(view.account) && form.elements.account.value !== view.account) {
      form.elements.account.value = view.account;
      form.elements.account.dispatchEvent(new Event('change'));
    } else void browse();
    const opened = view.open;
    if (opened?.id && opened.account === form.elements.account.value) void openMessage(accountPath(), String(opened.id));
  };
  // Bevor die Konten geladen sind, zeigt das Formular nur die Standardwerte: der Reiter bekommt dann nichts zurück und
  // behält die gemerkte Ansicht.
  panel.myaiView = {get: () => (accountsLoaded ? readView() : null),
    set: view => { if (accountsLoaded) void applyView(view); else pendingView = view; }};
  form.addEventListener('submit', event => {
    event.preventDefault();
    filterMenu.open = false;
    // Like Gmail: a search term looks in all mail, not only the open folder.
    if (form.elements.query.value.trim()) form.elements.folder.value = 'all';
    showFolder();
    void browse();
  });
  more.addEventListener('click', () => { void browse(true); });
  form.querySelector('[data-mail-clear-filters]').addEventListener('click', () => {
    const account = form.elements.account.value;
    form.reset();
    form.elements.account.value = account;
    showFolder();
    void browse();
  });
  form.elements.account.addEventListener('change', () => {
    lastAccount = form.elements.account.value;
    updateReadReconnect();
    updateSendAccount();
    void loadSignature();
    pickWorkflowAccount(workflowsAvailable && accountPath(), managedMailPlatform);
    void browse();
  });
  // What goes together with a mailbox, in words; '' when nothing runs there.
  async function runningHere(account) {
    try {
      const [{rules}, {away}] = await Promise.all([read('/rules'), read('/away')]);
      const number = rules.filter(rule => rule.account_id === account).length;
      return [number && (number === 1 ? 'eine Mailregel' : `${number} Mailregeln`),
        away.some(item => item.account_id === account && !item.over) && 'deine Abwesenheit'].filter(Boolean).join(' und ');
    } catch (_) { return 'deine Mailregeln und deine Abwesenheit'; }
  }
  form.querySelector('[data-mail-disconnect]').addEventListener('click', async () => {
    const path = accountPath();
    const lost = await runningHere(form.elements.account.value);
    if (path !== accountPath() || !await window.styledConfirm('Mailkonto auf diesem Gerät trennen?'
      + (lost ? ` Gelöscht wird dabei auch, was über dieses Postfach läuft: ${lost}.` : ''), {confirmText:'Trennen'})) return;
    readId++;
    cancelAnalysis();
    try { await read(path, {method:'DELETE'}); forgetKept(); await renderManagedMail(modal); }
    catch (error) { status.textContent = error.message; }
  });
  try {
    const data = await read('/accounts');
    if (!panel.isConnected) return;
    setManagedMailPlatform(data.platform === 'android' ? 'android' : 'desktop');
    mailProviders = data.providers || {};
    mailAccounts = new Map(data.accounts.map(item => [item.id, item]));
    accountsLoaded = true;
    for (const item of data.accounts) form.elements.account.add(new Option(item.label, item.id));
    const wanted = show || lastAccount;
    if (wanted && mailAccounts.has(wanted)) form.elements.account.value = wanted;
    lastAccount = form.elements.account.value;
    form.hidden = data.accounts.length === 0;
    // No mailbox yet: one clear way to connect one instead of an empty list.
    panel.classList.toggle('myai-mail-none', form.hidden);
    // With one mailbox a narrow view needs no mailbox choice.
    panel.classList.toggle('myai-mail-one-account', data.accounts.length === 1);
    panel.querySelector('[data-mail-start]').hidden = !form.hidden;
    workflowsAvailable = data.workflows_available && !form.hidden;
    pickWorkflowAccount(workflowsAvailable && accountPath(), managedMailPlatform);
    updateSendAccount();
    updateReadReconnect();
    offerPendingRights();
    if (!form.hidden) void loadSignature();
    if (!form.hidden) {
      const startView = pendingView;
      pendingView = null;
      const browsing = startView ? applyView(startView) : browse();
      if (pendingSource) {
        revealSource(pendingSource);
        pendingSource = null;
      }
      await browsing;
    }
  } catch (error) { status.textContent = error.message; }
}
