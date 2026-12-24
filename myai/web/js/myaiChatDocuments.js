// ``getChat()``: the chat on screen (myaiOpenChats.js). Writing belongs to its chat: ``chat.writing`` is its job. A new
// draft goes on while another chat is on screen; work in the open editor ends when the chat leaves the screen.
export function initChatDocuments({input, getModel, getChat, ensureSession, showWritingResult, showStatus, canRoute, onWritingChange}) {
  const getSessionId = () => getChat().id;

  const linkedOpen = document.createElement('button');
  linkedOpen.id = 'myai-linked-documents-open';
  linkedOpen.className = 'chat-context-pill';
  linkedOpen.type = 'button';
  linkedOpen.textContent = 'Dokumente';
  linkedOpen.setAttribute('aria-label', 'Dokumente im Gespräch');
  linkedOpen.setAttribute('aria-haspopup', 'dialog');
  linkedOpen.setAttribute('aria-controls', 'myai-linked-documents');
  linkedOpen.hidden = true;
  document.querySelector('.chat-meta-overlay')?.append(linkedOpen);
  const linked = document.createElement('dialog');
  linked.id = 'myai-linked-documents';
  linked.setAttribute('aria-labelledby', 'myai-linked-documents-heading');
  linked.innerHTML = `
    <h2 id="myai-linked-documents-heading">Dokumente im Gespräch</h2>
    <div id="myai-linked-document-list" class="myai-context-details"></div>
    <button type="button" id="myai-linked-documents-close">Schließen</button>`;
  document.body.append(linked);
  const linkedList = linked.querySelector('#myai-linked-document-list');
  function openLinkedDocuments() {
    if (linked.open) return;
    linked.showModal();
    if (!getSessionId()) {
      linkedList.textContent = 'Dieses Gespräch hat noch keine Dokumente.';
    } else if (!linkedList.childElementCount) {
      void refreshLinkedDocuments(getSessionId());
    }
  }
  linkedOpen.addEventListener('click', openLinkedDocuments);
  // Dasselbe im Menü „Wissen und Verhalten“ am Eingabefeld.
  const linkedInMenu = document.getElementById('myai-context-documents-open');
  linkedInMenu?.addEventListener('click', openLinkedDocuments);
  function showLinkedOpen(shown) {
    linkedOpen.hidden = !shown;
    if (linkedInMenu) linkedInMenu.hidden = !shown;
  }
  linked.querySelector('#myai-linked-documents-close').addEventListener('click', () => linked.close());

  let conversationRevision = 0;
  let opening = 0;
  let listing = 0;
  let listingSessionId = null;
  let linkedSessionId = null;
  let linkedIds = new Set();
  const selectedBySession = new Map();

  function setWriting(chat, job) {
    chat.writing = job;
    onWritingChange(chat);
  }

  function stopWriting(chat = getChat()) {
    chat.writing?.abort();
    setWriting(chat, null);
  }

  /** The chat leaves the screen. */
  function leaveChat(chat) {
    conversationRevision++;
    if (chat.writing && !chat.writing.isDraft) stopWriting(chat);
  }

  function rememberDocument(sessionId, id) {
    selectedBySession.set(sessionId, id);
    try { localStorage.setItem(`myai-selected-document:${sessionId}`, id); } catch (_) {}
  }

  function rememberedDocument(sessionId) {
    if (selectedBySession.has(sessionId)) return selectedBySession.get(sessionId);
    try { return localStorage.getItem(`myai-selected-document:${sessionId}`); } catch (_) { return null; }
  }

  window.addEventListener('myai:document-activated', ({detail}) => {
    const sessionId = getSessionId();
    if (detail?.sessionId === sessionId && linkedSessionId === sessionId && linkedIds.has(detail.id)) {
      rememberDocument(sessionId, detail.id);
      window.__myaiRefreshContext?.();
    }
  });

  async function read(response, fallback) {
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : fallback);
    return data;
  }

  async function openDraft(text) {
    const chat = getChat();
    if (chat.writing) return;
    const instructionText = text.trim();
    if (!instructionText) { showStatus('Bitte einen Schreibauftrag eingeben.', chat); return; }
    const job = Object.assign(new AbortController(), {isDraft: true});
    setWriting(chat, job);
    const originalInput = input?.value;
    const stopped = () => job.signal.aborted;
    const onScreen = () => !stopped() && chat === getChat();
    try {
      if (!chat.draftToSave || chat.draftToSave.chat_draft.instruction !== originalInput) {
        chat.draftToSave = null;
        const {label, ...model} = await getModel(job.signal);
        if (stopped()) return;
        showStatus(`Deinen Schreibauftrag erhält ${label} · ${model.model} (${model.base_url}). Dokument wird erstellt …`, chat, true);
        const response = await fetch('/api/myai/documents/drafts', {method:'POST',
          headers:{'Content-Type':'application/json'},
          body:JSON.stringify({...model, instruction:instructionText}), signal:job.signal,
        });
        const draft = await read(response, 'Der Entwurf konnte nicht erstellt werden.');
        if (stopped()) return;
        if (!draft.content?.trim()) throw new Error('Das Modell hat keinen Dokumenttext zurückgegeben.');
        const title = draft.content.match(/^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$/m)?.[1]?.trim().slice(0, 120) || 'Entwurf';
        if (!chat.id) await ensureSession(chat, title, model, job.signal);
        if (stopped()) return;
        chat.draftToSave = {title, content:draft.content, language:'markdown', session_id:chat.id,
          chat_draft:{instruction:originalInput, turn_id:crypto.randomUUID()}};
      }
      const saved = await fetch('/api/document', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify(chat.draftToSave), signal:job.signal,
      });
      const doc = await read(saved, 'Der Entwurf konnte nicht gespeichert werden.');
      if (stopped()) return;
      chat.draftToSave = null;
      rememberDocument(chat.id, doc.id);
      await showWritingResult(chat, originalInput);
      if (onScreen()) await window.documentModule?.loadDocument(doc.id, {isCurrent: onScreen, signal:job.signal});
    } catch (error) {
      if (!stopped()) showStatus(chat.draftToSave && error instanceof TypeError
        ? 'Speicherbestätigung fehlt. Sende denselben Schreibauftrag erneut, um das Dokument zu öffnen.'
        : error.message, chat);
    } finally {
      if (chat.writing === job) setWriting(chat, null);
    }
  }

  function getLinkedDocument() {
    const active = window.documentModule?.getCurrentDocId?.();
    const sessionId = getSessionId();
    if (!sessionId || linkedSessionId !== sessionId) return null;
    const id = rememberedDocument(sessionId);
    if (id && linkedIds.has(id)) return {id, sessionId};
    if (active && linkedIds.has(active)) {
      rememberDocument(sessionId, active);
      return {id:active, sessionId};
    }
    return linkedIds.size === 1 ? {id: linkedIds.values().next().value, sessionId} : null;
  }

  async function openSelection(text, wholeDocument = false) {
    const chat = getChat();
    if (chat.writing) return;
    const job = new AbortController();
    setWriting(chat, job);
    const sessionId = getSessionId();
    const revision = conversationRevision;
    const isCurrent = () => !job.signal.aborted && revision === conversationRevision && sessionId === getSessionId();
    const activeDocument = () => window.documentModule?.getCurrentDocId?.();
    const active = activeDocument();
    const remembered = sessionId ? rememberedDocument(sessionId) : null;
    const sameSelection = () => isCurrent() && active === activeDocument()
      && remembered === rememberedDocument(sessionId);
    const selectionChanged = 'Die Dokumentauswahl hat sich geändert. Prüfe das Ziel und sende den Auftrag erneut.';
    try {
      if (!sessionId) throw new Error('In diesem Gespräch ist noch kein Dokument verknüpft.');
      const response = await fetch(`/api/documents/${encodeURIComponent(sessionId)}?metadata_only=true`, {signal:job.signal});
      const items = await read(response, 'Dokumente konnten nicht geladen werden.');
      if (!isCurrent()) return;
      if (!sameSelection()) { showStatus(selectionChanged, chat); return; }
      const ids = new Set(items.map(item => item.id));
      let id = ids.has(active) && (!wholeDocument || !ids.has(remembered)) ? active : remembered;
      if (!ids.has(id)) {
        if (items.length !== 1) throw new Error('Öffne zuerst das gewünschte Dokument dieses Gesprächs.');
        id = items[0].id;
      }
      if (id !== active) await window.documentModule?.loadDocument(id, {isCurrent:sameSelection, signal:job.signal});
      if (!isCurrent()) return;
      if (activeDocument() !== id) { showStatus(selectionChanged, chat); return; }
      rememberDocument(sessionId, id);
      if (wholeDocument) {
        const editor = document.getElementById('doc-editor-textarea');
        if (!editor?.value) throw new Error('Das Dokument enthält noch keinen Text.');
        editor.setSelectionRange(0, editor.value.length);
      }
      if (!window.documentModule?.openMyaiProposal) throw new Error('Bitte zuerst ein Dokument öffnen und Text markieren.');
      const opened = await window.documentModule.openMyaiProposal(text, {
        generateNow:true, isCurrent, signal:job.signal,
      });
      if (isCurrent() && opened === false) showStatus('Bitte zuerst Text im geöffneten Dokument markieren.', chat);
    } catch (error) {
      if (isCurrent()) showStatus(error.message, chat);
    } finally {
      if (chat.writing === job) setWriting(chat, null);
    }
  }

  // The inherited shell can consume clicks during its own editor/dashboard
  // handling. These explicit MyAI actions belong to the restricted assistant.
  window.addEventListener('click', event => {
    const control = event.target.closest?.('#doc-proposal-open-btn');
    if (!control || control.disabled) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    window.documentModule?.openMyaiProposal('');
  }, true);
  async function refreshLinkedDocuments(id) {
    const revision = ++listing;
    if (linked.open && id !== listingSessionId) linked.close();
    listingSessionId = id;
    showLinkedOpen(false);
    linkedSessionId = null;
    linkedIds = new Set();
    linkedList.textContent = id && linked.open ? 'Dokumente werden geladen …' : '';
    if (!id) return;
    try {
      const response = await fetch(`/api/documents/${encodeURIComponent(id)}?metadata_only=true`);
      const items = await read(response, 'Dokumente konnten nicht geladen werden.');
      if (revision !== listing || id !== getSessionId()) return;
      linkedSessionId = id;
      linkedIds = new Set(items.map(item => item.id));
      linkedList.replaceChildren();
      if (!items.length) {
        if (linked.open) linkedList.textContent = 'Dieses Gespräch hat keine verknüpften Dokumente.';
        return;
      }
      for (const item of items) {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = item.title || 'Dokument';
        button.addEventListener('click', () => {
          if (id !== getSessionId()) return;
          linked.close();
          const attempt = ++opening;
          const current = conversationRevision;
          rememberDocument(id, item.id);
          window.__myaiRefreshContext?.();
          void window.documentModule?.loadDocument(item.id, {
            isCurrent: () => attempt === opening && current === conversationRevision && id === getSessionId(),
          });
        });
        linkedList.append(button);
      }
      showLinkedOpen(true);
    } catch (_) {
      if (revision === listing && id === getSessionId() && linked.open) {
        linkedList.textContent = 'Die Dokumentliste konnte nicht geladen werden.';
      }
    }
  }

  // Requests in ordinary words to change the open document stay here (send() asks first); „/entwurf“ and
  // „/überarbeiten“ are chat commands (myaiChatCommands.js) and call ``write`` below. New documents
  // requested in ordinary language go through chat so the model can resolve references before writing.
  function routeWriting(text) {
    if (!canRoute()) return false;
    const message = text.trim();
    if (/^(?:bitte\s+)?überarbeite\s+(?:(?:bitte|mir)\s+)?(?:den|die|das)\s+markierte[nms]?\s+(?:absatz|text(?:stelle)?|stelle)\b/iu.test(message)) {
      void openSelection(message);
      return true;
    }
    if (/^(?:bitte\s+)?(?:überarbeite|ändere|ergänze|kürze|erweitere|verbessere|formuliere)\s+(?:(?:bitte|mir|dieses|das|den|die|mein|meinen|meine)\s+){0,3}(?:dokument|entwurf|text)\b/iu.test(message)) {
      void openSelection(message, true);
      return true;
    }
    return false;
  }
  // The commands „/entwurf …“ (a new document) and „/überarbeiten …“ (the marked passage of the open one).
  // False when nothing can be written now (a running answer or writing, a saved Auftrag, research).
  function write(kind, text) {
    if (!canRoute()) return false;
    void (kind === 'entwurf' ? openDraft(text) : openSelection(text));
    return true;
  }
  return {routeWriting, write, refreshLinkedDocuments, getLinkedDocument, leaveChat, stopWriting};
}
