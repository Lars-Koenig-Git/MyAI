// static/js/document.js
/**
 * Document editor module — multi-document tabbed panel alongside chat.
 * Supports multiple open documents with tab switching, per-doc state,
 * and theme-aware styling.
 */


import uiModule from './ui.js?v=20261223v51';
import sessionModule from './sessions.js?v=20261224v56';
import emojiPicker from './emojiPicker.js?v=20261210v10';
import markdownModule from './markdown.js?v=20261223v51';
import codeRunnerModule from './codeRunner.js?v=20261223v51';
import { langIcon } from './langIcons.js';
import spinnerModule from './spinner.js?v=20261205v2';
import { openLibrary, closeLibrary, isLibraryOpen, initLibrary, getLibraryView, setLibraryView, openLibraryDocument, showDocumentActions, downloadDocument } from './documentLibrary.js?v=20261224v56';
import { pdfSource } from './myaiPdfModel.js?v=20261210v10';
import { deleteDocumentWithUndo } from './myaiDocumentRemove.js?v=20261223v51';
import { choiceMenu } from './myaiDownload.js?v=20261223v51';
import { topPortalZ } from './toolWindowZOrder.js?v=20261210v10';
import { createDocumentCollaboration } from './documentCollaboration.js?v=20261223v51';
import { createEditorRecovery } from './documentRecovery.js';
import { assistantName } from './myaiName.js?v=20261223v51';
import { createRichEditor } from './myaiDocumentRichEditor.js?v=20261206v2';
import { belegDaten, openViewLink, parseViewLink, stellenAktualisieren, viewLink } from './myaiExtensions.js';
import { belegBedarf, hinweise, vorlage } from './documentForm.js';
import { computeLineDiff, ladeDokumentText, vergleichsBloecke } from './documentCompare.js';
import { notifyFormChanged, openHintSheet, syncHintButton, syncPicks } from './documentFormUi.js';
import * as documentImages from './myaiDocumentImages.js?v=20261205v1';

  let API_BASE = '';
  let isOpen = false;
  let _hlDebounce = null;
  let _autoDetectDebounce = null;
  let _autoTitleDebounce = null;
  let _autoSaveDebounce = null;
  let _lastAutoSaveErrorAt = 0;
  let _htmlPreviewActive = false;   // true when inline HTML preview iframe is showing
  let _documentCollaboration = null;
  let _editorRecovery = null;
  // MyAI: the readable writing view for text documents (myaiDocumentRichEditor.js).
  let _richEditor = null;
  let _richDocKey = undefined;
  let _richSourceView = false;
  let _richWindowHooks = false;
  const _documentSaveQueues = new Map();
  const _documentSaveRevisions = new Map();
  const _documentSaveEpochs = new Map();
  // Diff mode state
  let _diffModeActive = false;
  let _diffOldContent = null;
  let _diffNewContent = null;
  let _diffChunks = [];          // [{id, oldLines, newLines, startLine, resolved, accepted}]
  let _diffUnresolvedCount = 0;
  let _mdPreviewClickTimes = [];
  let _mdPreviewHintLastAt = 0;

  // Language auto-detection config
  const AUTO_DETECT_DELAY = 500;
  const AUTO_DETECT_MIN_CHARS = 30;
  // Languages rendered in the sandboxed preview iframe. SVG and XML markup
  // render as inline content in an HTML document, so they share the HTML
  // "Run / Preview" path. (hljs maps detected `xml` → `html` already; this also
  // covers the doc being explicitly typed svg/xml.)
  const _isRenderLang = (l) => ['html', 'svg', 'xml'].includes((l || '').toLowerCase());
  // Languages that get the segmented Code / Run-or-View toggle in the toolbar
  // (the same UX as markdown's Edit / Preview switch). CSV's "run" view is the
  // table; Python/JS/etc.'s is the code-run output; HTML/SVG/XML render via
  // the iframe preview.
  const _hasViewToggle = (l) => {
    const lang = (l || '').toLowerCase();
    return [
      'csv', 'python', 'javascript', 'typescript', 'bash', 'sh', 'shell',
      'php', 'ruby', 'sql', 'java', 'go', 'rust',
      'c', 'cpp', 'c++', 'csharp', 'c#',
      'yaml', 'json', 'css',
      'ini', 'toml',
    ].includes(lang) || _isRenderLang(lang);
  };

  // Multi-document state
  let activeDocId = null;           // currently visible doc
  let _lastSessionId = '';          // session context for "+" button
  const docs = new Map();           // docId -> { id, title, language, content, version, sessionId }
  const _docOpenKey = (sessionId) => 'odysseus-doc-open-' + sessionId;

  function _markDocVisibleState(sessionId, state) {
    if (!sessionId) return;
    if (state === 'open') localStorage.setItem(_docOpenKey(sessionId), '1');
    else localStorage.removeItem(_docOpenKey(sessionId));
  }

  /** Switch chat to agent mode if not already */
  function _ensureAgentMode() {
    const ab = document.getElementById('mode-agent-btn');
    const cb = document.getElementById('mode-chat-btn');
    if (ab && !ab.classList.contains('active')) {
      ab.click();
    }
  }

  function getDocumentCollaboration() {
    if (_documentCollaboration) return _documentCollaboration;
    _documentCollaboration = createDocumentCollaboration({
      apiBase: API_BASE,
      getContext: () => {
        const doc = docs.get(activeDocId);
        if (!activeDocId || !doc) return null;
        return {
          id: activeDocId, revision: String(doc.revision || ''),
          content: document.getElementById('doc-editor-textarea')?.value ?? doc.content ?? '',
          savedContent: doc.savedContent,
          language: document.getElementById('doc-language-select')?.value || doc.language || 'markdown',
        };
      },
      getDocumentState: (docId) => {
        const doc = docs.get(docId);
        if (!doc) return null;
        return {
          id: docId, revision: String(doc.revision || ''),
          content: activeDocId === docId
            ? (document.getElementById('doc-editor-textarea')?.value ?? doc.content ?? '')
            : (doc.content ?? ''),
          savedContent: doc.savedContent,
        };
      },
      save: (opts) => saveDocument(opts),
      getLegacySuggestions: (docId) => {
        try {
          const value = localStorage.getItem('odysseus-suggestions-' + docId);
          const parsed = value == null ? [] : JSON.parse(value);
          return Array.isArray(parsed) ? parsed : [];
        } catch { return []; }
      },
      discardLegacySuggestion: (docId, item, index) => {
        try {
          const key = 'odysseus-suggestions-' + docId;
          const items = JSON.parse(localStorage.getItem(key) || '[]');
          if (!Array.isArray(items) || index < 0 || index >= items.length || JSON.stringify(items[index]) !== JSON.stringify(item)) return false;
          items.splice(index, 1);
          if (items.length) localStorage.setItem(key, JSON.stringify(items));
          else localStorage.removeItem(key);
          return true;
        } catch { return false; }
      },
      acceptLegacySuggestion: (replacement, expected) => _enqueueDocumentOperation(expected.id, async () => {
        const doc = docs.get(expected.id);
        const textarea = document.getElementById('doc-editor-textarea');
        if (activeDocId !== expected.id || !doc || !expected.revision || doc.revision !== expected.revision
          || textarea?.value !== expected.content || doc.savedContent !== expected.content) return false;
        const saved = await _saveDocumentSnapshot(expected.id, replacement, expected.revision, {silent:true});
        if (!saved || doc.savedContent !== replacement || doc.revision === expected.revision) return false;
        _recordReviewedDocumentRevision(expected.id, doc.revision);
        if (docs.get(expected.id) !== doc) return false;
        // Never overwrite typing or a different tab while the save was in flight.
        if (activeDocId === expected.id && textarea.isConnected && textarea.value === expected.content) {
          doc.content = replacement;
          textarea.value = replacement;
          textarea.dispatchEvent(new Event('input', {bubbles:true}));
          syncHighlighting();
          _syncTextSaveStatus();
        } else if (activeDocId !== expected.id && doc.content === expected.content) doc.content = replacement;
        else return false;
        return true;
      }),
      // In the writing view suggestions sit in the text; returns the ids shown there.
      showInText: (docId, located) => (_richEditor?.active && activeDocId === docId ? _richEditor.setProposals(located) : null),
      writingView: () => !!_richEditor?.active,
      apply: (doc, docId, proposal) => {
        const content = doc.current_content ?? doc.content ?? '';
        const target = docs.get(docId);
        if (!target) return;
        target.content = content;
        target.savedContent = content;
        target.keptContent = content;
        target.saveState = '';
        target.revision = String(doc.revision ?? target.revision ?? '');
        _recordReviewedDocumentRevision(docId, target.revision);
        target.version = doc.version_count || target.version || 1;
        if (activeDocId !== docId) return;
        const ta = document.getElementById('doc-editor-textarea');
        if (ta && ta.value !== content && (!proposal || _richEditor?.active)) {
          // All suggestions at once, or the writing view: the new text replaces the old one.
          ta.value = content;
          ta.dispatchEvent(new Event('input', { bubbles: true }));
        } else if (ta && ta.value !== content) {
          const { start, end, replacement } = proposal;
          if (ta.value.slice(0, start) + replacement + ta.value.slice(end) === content) {
            _replaceRange(ta, start, end, replacement);
          } else {
            _replaceRange(ta, 0, ta.value.length, content);
          }
        }
        syncHighlighting();
        _syncTextSaveStatus();
        const badge = document.getElementById('doc-version-badge');
        if (badge) { badge.textContent = `v${target.version}`; badge.style.display = target.version > 1 ? '' : 'none'; }
      },
    });
    return _documentCollaboration;
  }

  // ── MyAI writing view ──
  // Text documents are written in their formatted form. The textarea keeps the
  // Markdown and stays the source for saving, drafts, versions and suggestions.
  function _richWanted() {
    if (!isOpen || !_richEditor || _diffModeActive || _richSourceView) return false;
    if (!activeDocId) return true;
    const doc = docs.get(activeDocId);
    return !!doc && ['', 'markdown', 'md'].includes((doc.language || '').toLowerCase());
  }

  function _developerSourceView() {
    try { return localStorage.getItem('myai-doc-source-view') === '1'; } catch { return false; }
  }

  function _syncRichEditor() {
    if (!_richEditor) return;
    const pane = document.getElementById('doc-editor-pane');
    const want = _richWanted();
    const key = activeDocId || 'new';
    pane?.classList.toggle('doc-rich-active', want);
    const toggle = document.getElementById('doc-source-toggle');
    if (toggle) {
      const doc = docs.get(activeDocId);
      const text = !activeDocId || (doc && ['', 'markdown', 'md'].includes((doc.language || '').toLowerCase()));
      toggle.hidden = !_developerSourceView() || !text;
      toggle.setAttribute('aria-pressed', String(_richSourceView));
      toggle.textContent = _richSourceView ? 'Schreibansicht' : 'Quelltext';
    }
    if (!want) {
      _richEditor.setActive(false);
      _richDocKey = undefined;
      return;
    }
    if (!_richEditor.active) {
      // The writing view replaces the source and the old preview (both hidden by CSS).
      _richEditor.setActive(true);
      _richDocKey = key;
      if (activeDocId) void getDocumentCollaboration().onDocumentChange();
    } else if (_richDocKey !== key) {
      _richEditor.load();
      _richDocKey = key;
    }
  }

  function _initRichEditor() {
    _richEditor = null;
    _richDocKey = undefined;
    const textarea = document.getElementById('doc-editor-textarea');
    const host = document.getElementById('doc-rich-editor');
    if (!textarea || !host) return;
    _richEditor = createRichEditor({
      textarea, host, assistantName, images: documentImages,
      onNotice: message => uiModule?.showToast(message),
      onSelection: selection => {
        if (activeDocId) getDocumentCollaboration().setSelection(activeDocId, selection);
      },
      onProposal: (action, id) => getDocumentCollaboration().decide(action, id),
      onTextReplaced: () => { if (activeDocId) getDocumentCollaboration().relocate(); },
    });
    host.addEventListener('click', _viewLinkClick);
    document.getElementById('doc-source-toggle')?.addEventListener('click', () => {
      _richSourceView = !_richSourceView;
      _syncHeaderActions();
    });
    if (_richWindowHooks) return;
    _richWindowHooks = true;
    const settingChanged = () => {
      if (!_developerSourceView()) _richSourceView = false;
      if (isOpen) _syncHeaderActions();
    };
    window.addEventListener('storage', event => { if (event.key === 'myai-doc-source-view') settingChanged(); });
    window.addEventListener('myai:doc-source-setting', settingChanged);
    // „Aussehen von Word und PDF“ gehört dem Projekt des Dokuments: wer ein Dokument ablegt oder verschiebt, ändert, was sein Menü zeigt.
    window.addEventListener('myai:document-filed', event => {
      const open = docs.get(event.detail?.id);
      if (open) open.projectId = event.detail.project || '';
    });
  }

  function _isMyaiTextDoc(doc) {
    return !!doc && !doc.isPdf && ['', 'markdown', 'md', 'plaintext', 'text'].includes(doc.language || '');
  }

  function _checkpointEditor(doc, options) {
    if (_isMyaiTextDoc(doc)) return _editorRecovery?.checkpoint(doc, options);
  }

  function _syncRecoveryButton(doc) {
    const button = document.getElementById('doc-recovery-open-btn');
    if (button) button.hidden = !_isMyaiTextDoc(doc) || !(doc.hasRecovery || doc.saveState === 'conflict');
  }

  async function _refreshRecovery(doc) {
    if (!_isMyaiTextDoc(doc) || !doc.revision) return;
    try {
      doc.hasRecovery = (await _editorRecovery.list(doc)).length > 0;
      if (docs.get(activeDocId) === doc) _syncRecoveryButton(doc);
    } catch {
      // Normal document reading and saving are independent of the draft list.
    }
  }

  async function _openRecovery() {
    const doc = docs.get(activeDocId);
    if (!_isMyaiTextDoc(doc) || document.getElementById('doc-recovery-dialog')) return;
    const dialog = document.createElement('dialog');
    dialog.id = 'doc-recovery-dialog';
    dialog.className = 'doc-recovery-dialog';
    dialog.setAttribute('aria-labelledby', 'doc-recovery-heading');
    dialog.innerHTML = `
      <h3 id="doc-recovery-heading">Entwürfe auf diesem Gerät</h3>
      <div class="doc-proposal-actions" data-recovery-list role="group" aria-label="Gesicherte Entwürfe"></div>
      <textarea aria-label="Text des Entwurfs" readonly rows="8"></textarea>
      <p role="status"></p>
      <div class="doc-proposal-actions">
        <button type="button" data-recover>In Editor übernehmen</button>
        <button type="button" data-copy>Kopieren</button>
        <button type="button" data-discard>Verwerfen</button>
        <form method="dialog"><button autofocus>Schließen</button></form>
      </div>`;
    const choices = dialog.querySelector('[data-recovery-list]');
    const preview = dialog.querySelector('textarea');
    const status = dialog.querySelector('[role=status]');
    const restore = dialog.querySelector('[data-recover]');
    const discard = dialog.querySelector('[data-discard]');
    let selected;
    let view = 0;
    const current = () => dialog.open && dialog.isConnected && docs.get(activeDocId) === doc;
    let shownId;
    const load = async id => {
      const version = ++view;
      shownId = id;
      for (const button of choices.children) {
        button.setAttribute('aria-pressed', String(button.dataset.editor === id));
      }
      selected = null;
      preview.value = '';
      restore.disabled = discard.disabled = true;
      status.textContent = 'Entwurf wird geladen …';
      if (!id) { status.textContent = 'Keine Entwürfe vorhanden.'; return; }
      try {
        const draft = await _editorRecovery.read(doc, id);
        if (!current() || version !== view) return;
        selected = draft;
        preview.value = draft.content;
        const ready = doc.content === doc.savedContent && doc.revision === draft.current_revision;
        restore.disabled = !ready;
        discard.disabled = false;
        status.textContent = !ready ? 'Kopiere den Entwurf oder lade die Seite neu, um den aktuellen Stand zu öffnen.'
          : draft.revision === draft.current_revision ? 'Du kannst den Entwurf im Editor weiterbearbeiten.'
          : 'Der gespeicherte Text hat sich seit diesem Entwurf geändert. Prüfe beide Fassungen vor dem Speichern.';
      } catch {
        if (current() && version === view) status.textContent = 'Der Entwurf konnte nicht geöffnet werden.';
      }
    };
    restore.disabled = discard.disabled = true;
    status.textContent = 'Entwürfe werden geladen …';
    const close = () => {
      selected = null;
      preview.value = '';
      dialog.remove();
    };
    dialog.addEventListener('close', close, { once: true });
    document.body.appendChild(dialog);
    dialog.showModal();
    dialog.querySelector('[data-copy]').onclick = () => {
      preview.focus();
      preview.select();
      if (preview.value) void uiModule.copyToClipboard(preview.value);
    };
    restore.onclick = async () => {
      if (!selected || !current() || doc.content !== doc.savedContent || doc.revision !== selected.current_revision) return;
      const recovered = selected;
      const textarea = document.getElementById('doc-editor-textarea');
      if (!textarea || textarea.value !== doc.savedContent || textarea.readOnly) return;
      textarea.value = recovered.content;
      doc.content = recovered.content;
      doc.recoveredForReview = true;
      dialog.close();
      syncHighlighting();
      updateLineNumbers(textarea.value);
      _syncTextSaveStatus();
      // Keep the source checkpoint until the working copy is also durable.
      if (await _checkpointEditor(doc, { immediate: true })) {
        try { await _editorRecovery.discard(doc, recovered); } catch {}
        void _refreshRecovery(doc);
      }
    };
    discard.onclick = async () => {
      if (!selected || !current() || !await window.styledConfirm('Diesen Entwurf verwerfen?', {confirmText: 'Verwerfen', danger: true})) return;
      const draft = selected;
      discard.disabled = true;
      try {
        await _editorRecovery.discard(doc, draft);
        if (current()) dialog.close();
        void _refreshRecovery(doc);
      } catch {
        if (current()) await load(shownId);
      }
    };
    try {
      const drafts = await _editorRecovery.list(doc);
      if (!current()) return;
      for (const draft of drafts) {
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.editor = draft.id;
        button.textContent = new Date(draft.updated_at).toLocaleString('de-DE');
        button.addEventListener('click', () => void load(draft.id));
        choices.appendChild(button);
      }
      await load(drafts[0]?.id);
    } catch {
      if (current()) status.textContent = 'Entwürfe konnten nicht geladen werden.';
    }
  }

  function _syncTextSaveStatus() {
    const status = document.getElementById('doc-text-save-status');
    if (!status) return;
    const doc = docs.get(activeDocId);
    status.hidden = !_isMyaiTextDoc(doc);
    _syncRecoveryButton(doc);
    _syncHintButton(doc);
    const saveRecovery = document.getElementById('doc-recovery-save-btn');
    if (saveRecovery) {
      saveRecovery.hidden = status.hidden || !doc.recoveredForReview || doc.content === doc.savedContent;
      saveRecovery.disabled = doc?.saveState === 'saving';
    }
    document.getElementById('doc-editor-wrap')?.classList.toggle('doc-writing-text', !status.hidden);
    _syncKeepVersionButton();
    if (status.hidden) return;
    status.dataset.state = doc.saveState || '';
    const recovery = _editorRecovery?.status(doc);
    // One plain word: typing is saved by itself a moment later.
    const message = { failed: 'Speichern fehlgeschlagen', conflict: 'Dokument wurde woanders geändert' }[doc.saveState]
      || (doc.saveState !== 'saving' && doc.content === doc.savedContent ? 'Gespeichert' : 'Wird gespeichert …');
    const detail = recovery === 'failed' ? ' · Entwurfssicherung fehlgeschlagen' : '';
    if (status.textContent !== message + detail) status.textContent = message + detail;
  }

  // "Fassung merken" keeps the current text as a version. It is only
  // available after a change since the last kept version.
  function _canKeepVersion() {
    const doc = docs.get(activeDocId);
    const live = doc && activeDocId ? (document.getElementById('doc-editor-textarea')?.value ?? doc.content) : '';
    return Boolean(doc) && doc.saveState !== 'saving' && live !== (doc.keptContent ?? doc.savedContent);
  }

  function _syncKeepVersionButton() {
    const button = document.getElementById('doc-footer-copy-btn');
    if (button?.dataset.mode === 'save') button.disabled = !_canKeepVersion();
  }

  // No title yet: empty, the server's „Ohne Titel“, or „Untitled“ from older documents.
  function _placeholderTitle(title) {
    return !title || title === 'Ohne Titel' || title === 'Untitled';
  }

  // The working title stays visible above the text and can be changed there.
  function _syncTitleField() {
    const field = document.getElementById('doc-title-field');
    if (!field || document.activeElement === field) return;
    const doc = docs.get(activeDocId);
    field.value = doc ? (_placeholderTitle(doc.title) ? '' : doc.title) : _newDocTitle;
  }

  function _syncWritingActions() {
    const writingActions = document.getElementById('doc-writing-actions');
    if (!writingActions) return;
    const doc = docs.get(activeDocId);
    const lang = (document.getElementById('doc-language-select')?.value || '').toLowerCase();
    // A new, not yet stored document already shows its title field.
    writingActions.hidden = doc ? !['', 'markdown', 'plaintext', 'text'].includes(lang) : !(isOpen);
    // Ein Text braucht keine Fußzeile: seine Aktionen stehen im ⋯ seines Reiters.
    document.getElementById('doc-actions-footer').hidden = !writingActions.hidden;
    const proposal = document.getElementById('doc-proposal-open-btn');
    if (proposal) proposal.hidden = !doc;
    for (const id of ['doc-download-open-btn', 'doc-more-btn']) {
      const button = document.getElementById(id);
      if (button) button.hidden = !doc;
    }
    _syncTitleField();
    _syncFormPicks();
  }

  // Paket 18: im leeren neuen Dokument die vier Vorlagen (Analyse, Plan, Arbeitsauftrag, Erfolgsbericht). Eine Wahl füllt
  // das leere Dokument mit dem Gerüst und legt es ab (wie das erste Tippen), mit „Rückgängig“.
  function _syncFormPicks() {
    const empty = !(document.getElementById('doc-editor-textarea')?.value || '').trim();
    syncPicks(document.getElementById('doc-form-picks'), Boolean(_activeDraft) && !activeDocId && empty, _pickForm);
  }

  function _pickForm(art) {
    const draft = _activeDraft;
    const textarea = document.getElementById('doc-editor-textarea');
    if (!draft || activeDocId || !textarea || textarea.value.trim()) return;
    const form = vorlage(art);
    draft.content = textarea.value = form.text;
    draft.title = _newDocTitle = form.title;
    const field = document.getElementById('doc-title-field');
    if (field) field.value = form.title;
    window.myaiTabs?.renameDocument?.(draft.id, form.title);
    _richEditor?.load();
    syncHighlighting();
    _syncFormPicks();
    void _storeNewDocument(draft);
  }

  // Paket 18: „Hinweise“ über dem Text – aus dem gespeicherten Text (nie vor dem Speichern), nur mit dem Aufbau.
  // Paket 18, Bauteil B: dazu die Hinweise aus Daten (Quelle, Zahl): die Seite liest, was ``ansicht`` zum Vergleich und zu den
  // Ansichten des Vorhabens sagt (nur lesen, nur die eigenen), und documentForm.js rechnet daraus die Hinweise. Neu gelesen
  // wird nach jedem Speichern, nie davor.
  const _ohneDaten = text => hinweise(text);
  const _hinweiseVon = doc => doc?._sammeln || _ohneDaten;

  function _syncHintButton(doc) {
    const text = _isMyaiTextDoc(doc) ? doc.savedContent : null;
    syncHintButton(document.getElementById('doc-form-hints-btn'), text, _hinweiseVon(doc));
    if (typeof text === 'string') void _readBelege(doc, text);
  }

  async function _projectOf(doc) {
    if (doc.projectId) return doc.projectId;
    const found = await fetch(`/api/document/${encodeURIComponent(doc.id)}`, { credentials: 'same-origin', cache: 'no-store' }).catch(() => null);
    const row = found?.ok ? await found.json().catch(() => ({})) : {};
    doc.projectId = row.project_id || '';
    return doc.projectId;
  }

  async function _readBelege(doc, text) {
    if (doc._belegFuer === text) return;
    doc._belegFuer = text;
    const need = belegBedarf(text);
    const before = doc._sammeln;
    doc._sammeln = null;
    if (need) {
      const daten = await belegDaten(await _projectOf(doc), need);
      if (doc._belegFuer !== text) return;  // saved again meanwhile: that text reads its own data
      if (daten) doc._sammeln = candidate => hinweise(candidate, daten);
    }
    if (!doc._sammeln && !before) return;
    if (docs.get(activeDocId) === doc) syncHintButton(document.getElementById('doc-form-hints-btn'), doc.savedContent, _hinweiseVon(doc));
    notifyFormChanged(doc.id);
  }

  // „Zur Stelle“: die Stelle im Schreibfeld zeigen (Absatz, Listenpunkt oder Grafik gleichen Wortlauts), sonst die Zeile im Quelltext.
  function _goToStelle(stelle) {
    const flat = text => String(text || '').replace(/\s+/g, ' ').trim();
    const needle = flat(stelle.text).slice(0, 40);
    const rich = document.querySelector('#doc-rich-editor:not([hidden]) .rt-editor');
    const hit = rich && needle && [...rich.querySelectorAll('p, li, img, h1, h2, h3, h4')]
      .find(node => (node.tagName === 'IMG' ? flat(node.alt) === flat(stelle.text) : flat(node.textContent).includes(needle)));
    if (hit) {
      hit.scrollIntoView({ block: 'center', behavior: 'smooth' });
      hit.classList.add('doc-form-flash');
      setTimeout(() => hit.classList.remove('doc-form-flash'), 2200);
      return;
    }
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea || textarea.offsetParent === null) return;
    const before = textarea.value.split('\n').slice(0, stelle.zeile).join('\n').length + (stelle.zeile ? 1 : 0);
    textarea.focus({ preventScroll: true });
    textarea.setSelectionRange(before, before);
    textarea.scrollTop = Math.max(0, (stelle.zeile - 3) * (parseFloat(getComputedStyle(textarea).lineHeight) || 20));
  }

  export function init(apiBase) {
    API_BASE = apiBase;
    if (!_editorRecovery) {
      _editorRecovery = createEditorRecovery(apiBase, doc => {
        if (docs.get(activeDocId) === doc) _syncTextSaveStatus();
      });
      const flush = () => _checkpointEditor(docs.get(activeDocId), { immediate: true, keepalive: true });
      window.addEventListener('pagehide', flush);
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') flush();
      });
    }
    function _esc(s) {
      return (s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    }
    initLibrary({
      apiBase,
      esc: _esc,
      getDocs: () => docs,
      createDocument,
      newDocument,
      loadDocument,
      renameDocument,
      injectFreshDoc,
    });
    const sidebarNewDocBtn = document.getElementById('library-new-doc-btn');
    if (sidebarNewDocBtn && !sidebarNewDocBtn.dataset.docNewWired) {
      sidebarNewDocBtn.dataset.docNewWired = '1';
      sidebarNewDocBtn.addEventListener('click', async (e) => {
        e.preventDefault();
        e.stopPropagation();
        try {
          await newDocument();
        } catch (err) {
          console.error('Failed to create document from sidebar button:', err);
          if (uiModule) uiModule.showError('Das Dokument konnte nicht angelegt werden.');
        }
      });
    }
    _maybeOpenDocFromHash();
    window.addEventListener('hashchange', _maybeOpenDocFromHash);
  }

  /** Update overflow-doc-btn accent indicator, toolbar indicator, and session list icon */
  function _syncDocIndicator() {
    const btn = document.getElementById('overflow-doc-btn');
    // Has docs = at least one non-empty doc in the map
    const hasDocs = docs.size > 0;
    if (btn) btn.classList.toggle('has-docs', hasDocs);
    // Show/hide the toolbar doc indicator when docs exist
    const indicator = document.getElementById('doc-indicator-btn');
    if (indicator) indicator.classList.toggle('visible', hasDocs);
    // Hide overflow menu item when indicator is shown outside
    if (btn) btn.style.display = hasDocs ? 'none' : '';
    // Update session list icon
    const sid = sessionModule?.getCurrentSessionId();
    if (sid && sessionModule.setSessionHasDocs) {
      sessionModule.setSessionHasDocs(sid, hasDocs);
    }
    document.dispatchEvent(new Event('myai:rail-sync'));
  }

  // ---- Tab bar rendering ----

  function _wireSwipeDismiss(el) {
    if (!el) return;
    const DISMISS_THRESHOLD = 50;    // px
    const VELOCITY_THRESHOLD = 0.3;  // px/ms — fast flick dismisses below threshold
    const RUBBER_RESISTANCE = 0.35;  // resistance when dragging up past origin
    let startY = 0, startX = 0, lastY = 0, lastT = 0, velocity = 0;
    let dragging = false, cancelled = false;
    const getPane = () => document.getElementById('doc-editor-pane');
    let pane = null;

    el.addEventListener('touchstart', (e) => {
      if (window.innerWidth > 768 || e.touches.length !== 1) return;
      pane = getPane();
      if (!pane) return;
      const t = e.touches[0];
      startY = t.clientY; startX = t.clientX; lastY = startY; lastT = e.timeStamp;
      velocity = 0; dragging = false; cancelled = false;
    }, { passive: true });

    el.addEventListener('touchmove', (e) => {
      if (cancelled || !pane || window.innerWidth > 768) return;
      const t = e.touches[0];
      const dx = Math.abs(t.clientX - startX);
      const dy = t.clientY - startY;
      if (!dragging) {
        if (dx > 40 && dx > Math.abs(dy) * 2) { cancelled = true; return; } // horizontal → tab scroll
        if (Math.abs(dy) > 8) {
          dragging = true;
          // Clear the open animation — its `both` fill-mode otherwise pins
          // transform and overrides our inline finger-following transform.
          pane.style.animation = 'none';
          pane.style.transition = 'none';
          pane.style.willChange = 'transform';
        } else return;
      }
      const dt = e.timeStamp - lastT;
      if (dt > 0) velocity = velocity * 0.6 + ((t.clientY - lastY) / dt) * 0.4;
      lastY = t.clientY; lastT = e.timeStamp;
      e.preventDefault();
      pane.style.transform = dy > 0 ? `translateY(${dy}px)` : `translateY(${dy * RUBBER_RESISTANCE}px)`;
    }, { passive: false });

    const endSwipe = () => {
      if (!dragging || !pane) { pane = null; return; }
      const p = pane; pane = null; dragging = false;
      p.style.willChange = '';
      const dy = lastY - startY;
      const shouldDismiss = dy > DISMISS_THRESHOLD || (dy > 20 && velocity > VELOCITY_THRESHOLD);
      if (shouldDismiss) {
        closePanel('down');
      } else {
        p.style.transition = 'transform 0.25s cubic-bezier(0.2, 0.9, 0.3, 1.05)';
        p.style.transform = '';
        setTimeout(() => { p.style.transition = ''; }, 260);
      }
    };
    el.addEventListener('touchend', endSwipe, { passive: true });
    el.addEventListener('touchcancel', endSwipe, { passive: true });
  }

  function showEmptyState() {
    activeDocId = null;
    const textarea = document.getElementById('doc-editor-textarea');
    const langSelect = document.getElementById('doc-language-select');
    const badge = document.getElementById('doc-version-badge');

    if (textarea) textarea.value = '';
    if (textarea) textarea.placeholder = 'Schreib los. Unter Dokumente abgelegt wird erst, wenn hier Text steht.';
    if (textarea) textarea.disabled = false;
    // MyAI: every new document is a text document.
    if (langSelect) langSelect.value = 'markdown';
    if (badge) badge.textContent = '';
    _hideLoadingOverlay();
    syncHighlighting();
    _syncWritingActions();
    _syncTextSaveStatus();
    _syncRichEditor();
  }

  let _loadingSpinner = null;
  function _showLoadingOverlay() {
    const wrap = document.getElementById('doc-editor-wrap');
    if (!wrap) return;
    let overlay = wrap.querySelector('.doc-loading-overlay');
    if (!overlay) {
      overlay = document.createElement('div');
      overlay.className = 'doc-loading-overlay';
      wrap.appendChild(overlay);
    }
    overlay.innerHTML = '';
    overlay.style.display = '';
    _loadingSpinner = spinnerModule.create('', 'clean', 'whirlpool');
    const el = _loadingSpinner.createElement();
    overlay.appendChild(el);
    _loadingSpinner.start();
  }

  function _hideLoadingOverlay() {
    if (_loadingSpinner) { _loadingSpinner.destroy(); _loadingSpinner = null; }
    const overlay = document.querySelector('.doc-loading-overlay');
    if (overlay) overlay.style.display = 'none';
  }

  const _isPdfDoc = doc => !!pdfSource(doc && (doc.current_content ?? doc.content));
  const _pdfTabs = new Map();
  let _activePdf = null;
  let _tabRequest = 0;

  function _hidePdfTab() {
    if (!_activePdf) return;
    _activePdf.removeAttribute('id');
    _activePdf.hidden = true;
    _activePdf = null;
  }

  // sign: the person came with „Unterschreiben“, the tool is ready at once.
  function _showPdfTab(doc, { sign = false } = {}) {
    if (_activePdf?.dataset.documentId === doc.id) {
      if (sign) _pdfTabs.get(doc.id)?.controls?.sign();
      return;
    }
    _removeTextEditor();
    _hidePdfTab();
    if (!window.myaiTabs?.openDocument) {
      void import('./myaiPdf.js?v=20261224v56').then(view => view.openPdfDocument(doc, { sign })).catch(() => {
        uiModule?.showError('Das PDF ließ sich nicht öffnen.');
      });
      return;
    }
    let pdf = _pdfTabs.get(doc.id);
    if (pdf) {
      if (sign) pdf.controls?.sign();
    } else {
      const host = document.createElement('div');
      host.className = 'doc-pdf-pane';
      host.dataset.documentId = doc.id;
      document.body.append(host);
      pdf = { host };
      _pdfTabs.set(doc.id, pdf);
      const onClose = () => {
        _forgetPdfTab(doc.id);
        window.myaiTabs?.closeDocument?.(doc.id);
      };
      void import('./myaiPdf.js?v=20261224v56')
        .then(view => view.openPdfDocument(doc, { host, sign, onClose, onReady: controls => { pdf.controls = controls; } }))
        .catch(() => {
          onClose();
          uiModule?.showError('Das PDF ließ sich nicht öffnen.');
        });
    }
    const { host } = pdf;
    _activePdf = host;
    host.id = 'doc-pdf-pane';
    host.hidden = false;
  }

  // Force the on-screen keyboard down on touch. Firefox mobile ignores a plain
  // blur, so use the readonly trick (a readonly field shows no keyboard), then
  // drop readonly so the user can type again.
  function _dismissDocKb() {
    if (!(('ontouchstart' in window) || (navigator.maxTouchPoints || 0) > 0)) return;
    const ta = document.getElementById('doc-editor-textarea');
    const ae = document.activeElement;
    const el = (ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA')) ? ae : ta;
    if (!el) return;
    try {
      el.setAttribute('readonly', 'readonly');
      el.blur();
      setTimeout(() => { try { el.removeAttribute('readonly'); } catch (_) {} }, 120);
    } catch (_) { try { el.blur(); } catch (_) {} }
  }

  function _syncDocViewControls() {
    const button = document.getElementById('doc-view-fullscreen-btn');
    if (!button) return;
    const fullscreen = document.getElementById('doc-editor-pane')?.classList.contains('doc-fullscreen');
    button.dataset.mode = fullscreen ? 'restore' : 'expand';
    const label = fullscreen ? 'Wieder neben dem Chat' : 'Größer anzeigen';
    button.title = label;
    button.setAttribute('aria-label', label);
  }

  // Hide the top header bar when nothing in it is visible. With Undo + the type
  // picker moved to the footer, a plain doc on mobile would otherwise show an
  // empty bar (the "second footer"). Reflow-free (reads inline display only) so
  // it's safe to call from _syncHeaderActions on every stream patch. On desktop
  // the bar always shows (it still hosts Fullscreen + the version badge); on
  // mobile it shows only when a contextual control is active.
  function _syncHeaderBarVisibility() {
    const hdr = document.getElementById('doc-editor-actions');
    if (!hdr) return;
    const vis = (id) => {
      const e = document.getElementById(id);
      if (!e || !e.parentElement) return false;
      // Only count items still LIVING in the header itself — the runtime
      // rearrangement (~line 3217) moves several buttons into the footer, and
      // we don't want a button parked elsewhere to keep this top row alive.
      if (!hdr.contains(e)) return false;
      return e.style.display !== 'none';
    };
    // Hide the whole header when nothing visible lives here anymore. Without
    // this every desktop view rendered an empty doc-editor-header above the
    // real action footer — a duplicate row.
    const visible = vis('doc-stream-indicator')
      || vis('doc-version-badge');
    hdr.style.display = visible ? '' : 'none';
  }

  function _syncHeaderActions() {
    _syncRichEditor();
    const actionBtn = document.getElementById('doc-header-preview-btn');
    if (!actionBtn) return;

    const lang = (document.getElementById('doc-language-select')?.value || '').toLowerCase();
    _syncWritingActions();
    _syncTextSaveStatus();
    const canPreview = ['markdown', 'csv'].includes(lang) || _isRenderLang(lang);
    const canRun = ['javascript', 'js'].includes(lang);

    const _eyeIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>';
    const _penIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/></svg>';
    const _playIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" stroke="none"><polygon points="5 3 19 12 5 21 5 3"/></svg>';
    const _codeIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>';

    // Check active states
    const _mdPreview = document.getElementById('doc-md-preview');
    const _csvPreview = document.getElementById('doc-csv-preview');
    const _htmlPreview = document.getElementById('doc-html-preview');
    const _outputPanel = document.getElementById('doc-run-output');
    const _mdActive = _mdPreview && _mdPreview.style.display !== 'none';
    const _csvActive = _csvPreview && _csvPreview.style.display !== 'none';
    const _htmlActive = _htmlPreview && _htmlPreview.style.display !== 'none';
    const _outputActive = _outputPanel && _outputPanel.style.display !== 'none';

    let show = false;
    actionBtn.classList.remove('active');

    // The markdown Edit/Preview toggle is a two-icon switch; other modes use
    // the single dynamic preview button.
    const mdToggle = document.getElementById('doc-md-view-toggle');
    if (mdToggle) mdToggle.style.display = (lang === 'markdown') ? 'inline-flex' : 'none';
    const renderToggle = document.getElementById('doc-render-view-toggle');
    if (renderToggle) {
      renderToggle.style.display = _hasViewToggle(lang) ? 'inline-flex' : 'none';
      // Swap the "run" side's icon to match what the language actually does:
      //   CSV → 4-quadrant grid (table view)
      //   HTML / SVG / XML → eye (rendered preview)
      //   Python / JS / TS / bash → play triangle (run code)
      const runBtn = renderToggle.querySelector('[data-renderview="run"]');
      if (runBtn) {
        let icon, title;
        if (lang === 'csv') {
          icon = '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" stroke="none"><rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/></svg>';
          title = 'Table view';
        } else if (_isRenderLang(lang)) {
          icon = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>';
          title = 'Preview';
        } else {
          icon = '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" stroke="none"><polygon points="5 3 19 12 5 21 5 3"/></svg>';
          title = 'Run';
        }
        if (runBtn.dataset.lastIcon !== lang) {
          runBtn.innerHTML = icon;
          runBtn.title = title;
          runBtn.dataset.lastIcon = lang;
        }
      }
      // Swap the "code" side's icon too — CSV's "code" really means "edit
      // the underlying spreadsheet text", so a pencil reads better than the
      // </> brackets used for actual code.
      const codeBtn = renderToggle.querySelector('[data-renderview="code"]');
      if (codeBtn) {
        const codeIco = (lang === 'csv')
          ? '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/></svg>'
          : '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>';
        const codeTitle = (lang === 'csv') ? 'Edit' : 'Edit code';
        if (codeBtn.dataset.lastIcon !== lang) {
          codeBtn.innerHTML = codeIco;
          codeBtn.title = codeTitle;
          codeBtn.dataset.lastIcon = lang;
        }
      }
      // Reflect which side is currently active so the toggle shows the same
      // visual feedback markdown's Edit/Preview switch does (background tint
      // + the "punch" pop animation from .md-view-toggle .md-view-opt.active).
      // For CSV the run side = table view; for HTML/SVG/XML = iframe preview;
      // for runnable langs = output panel open.
      let _viewActive = false;
      if (lang === 'csv') _viewActive = _csvActive;
      else if (_isRenderLang(lang)) _viewActive = _htmlActive;
      else _viewActive = _outputActive;
      const _codeBtn2 = renderToggle.querySelector('[data-renderview="code"]');
      const _runBtn2 = renderToggle.querySelector('[data-renderview="run"]');
      _codeBtn2?.classList.toggle('active', !_viewActive);
      _runBtn2?.classList.toggle('active', _viewActive);
    }

    if (lang === 'markdown') {
      show = false;
      if (mdToggle) {
        mdToggle.querySelector('[data-mdview="edit"]')?.classList.toggle('active', !_mdActive);
        mdToggle.querySelector('[data-mdview="preview"]')?.classList.toggle('active', _mdActive);
        mdToggle.classList.toggle('is-preview-active', !!_mdActive);
      }
    } else if (lang === 'csv') {
      show = true;
      actionBtn.innerHTML = _csvActive ? _penIco : '<span style="font-size:12px;font-weight:600;">⊞</span>';
      actionBtn.title = _csvActive ? 'Edit' : 'Table View';
      if (_csvActive) actionBtn.classList.add('active');
    } else if (_isRenderLang(lang)) {
      // SVG/HTML/XML use the segmented Code </> | Run ▶ light-switch toggle
      // (like markdown's edit/preview switch) instead of the single button.
      show = false;
      if (renderToggle) {
        renderToggle.querySelector('[data-renderview="code"]')?.classList.toggle('active', !_htmlActive);
        renderToggle.querySelector('[data-renderview="run"]')?.classList.toggle('active', _htmlActive);
      }
    } else if (canRun) {
      show = true;
      actionBtn.innerHTML = _outputActive ? _codeIco : _playIco;
      actionBtn.title = _outputActive ? 'Hide output' : 'Run';
      if (_outputActive) actionBtn.classList.add('active');
    }

    // The unified segmented Code/Run-or-View toggle (`#doc-render-view-toggle`)
    // covers CSV / Python / JS / bash / HTML / SVG / XML. When it's shown,
    // suppress the single morph button to avoid two redundant controls.
    if (_hasViewToggle(lang)) show = false;
    actionBtn.style.display = show ? '' : 'none';
    document.querySelectorAll('.md-toolbar-edit-only').forEach(el => {
      el.style.display = (lang === 'markdown' && _mdActive) ? 'none' : '';
    });
    const fsBtn = document.getElementById('doc-fontsize-btn');
    if (fsBtn) fsBtn.style.display = (lang === 'markdown' && _mdActive) ? 'none' : '';
    const mdToolbar = document.getElementById('doc-md-toolbar');
    if (mdToolbar) {
      mdToolbar.classList.toggle('md-preview-active', lang === 'markdown' && !!_mdActive);
      mdToolbar.classList.toggle('md-write-active', lang === 'markdown' && !_mdActive);
    }
    if (_mdPreview) _mdPreview.classList.toggle('md-preview-active', lang === 'markdown' && !!_mdActive);
    if (mdToolbar && mdToolbar._syncOverflow) requestAnimationFrame(mdToolbar._syncOverflow);

    // Now that the contextual buttons' visibility is settled, collapse the bar
    // if it ended up empty (the common plain-doc-on-mobile case).
    _syncHeaderBarVisibility();
  }

  function _isMarkdownImageFile(file) {
    if (!file) return false;
    if ((file.type || '').toLowerCase().startsWith('image/')) return true;
    return /\.(avif|bmp|gif|jpe?g|png|svg|webp)$/i.test(file.name || '');
  }

  function _markdownImageAlt(name) {
    const base = String(name || 'image').replace(/\.[^.]+$/, '').trim() || 'image';
    return base.replace(/[\[\]\n\r]/g, ' ').replace(/\s+/g, ' ').trim() || 'image';
  }

  function _activeDocLanguage() {
    const doc = activeDocId && docs.get(activeDocId);
    return ((doc && doc.language) || document.getElementById('doc-language-select')?.value || '').toLowerCase();
  }

  function _scheduleMarkdownImageAutosave(ta) {
    updateLineNumbers(ta.value);
    const codeEl = document.getElementById('doc-editor-code');
    if (codeEl && !codeEl.dataset.hasDiff) {
      codeEl.textContent = ta.value + '\n';
      codeEl.style.minHeight = ta.scrollHeight + 'px';
    }
    clearTimeout(_hlDebounce);
    _hlDebounce = setTimeout(syncHighlighting, 80);
    clearTimeout(_autoTitleDebounce);
    _autoTitleDebounce = setTimeout(() => autoTitleFromContent(ta.value), 600);
    clearTimeout(_autoSaveDebounce);
    _autoSaveDebounce = setTimeout(() => { saveDocument({ silent: true }); }, 800);
  }

  function _insertMarkdownImages(uploadedFiles) {
    const ta = document.getElementById('doc-editor-textarea');
    if (!ta) return;
    const files = Array.isArray(uploadedFiles) ? uploadedFiles : [];
    if (!files.length) return;

    const start = ta.selectionStart || 0;
    const end = ta.selectionEnd || start;
    const before = ta.value.slice(0, start);
    const after = ta.value.slice(end);
    const lines = files.map(file => {
      const id = encodeURIComponent(file.id || file.file_id || '');
      const alt = _markdownImageAlt(file.name || file.filename);
      return id ? `![${alt}](/api/upload/${id})` : '';
    }).filter(Boolean);
    if (!lines.length) return;

    const prefix = before && !before.endsWith('\n') ? '\n' : '';
    const suffix = after && !after.startsWith('\n') ? '\n' : '';
    const insert = `${prefix}${lines.join('\n\n')}${suffix}`;
    _replaceRange(ta, start, end, insert);
    const caret = start + insert.length;
    ta.selectionStart = caret;
    ta.selectionEnd = caret;
    ta.focus();
    _scheduleMarkdownImageAutosave(ta);
    _refreshMarkdownPreviewIfVisible(activeDocId, ta.value);
  }

  // MyAI: pictures go through the same checked and cleaned store as in the writing view.
  async function _uploadMyaiMarkdownImages(files) {
    const saved = [];
    for (const file of documentImages.imageFiles(files)) {
      try {
        const image = await documentImages.uploadImage(file);
        saved.push({ id: image.url.slice('/api/upload/'.length), name: file.name });
      } catch (err) {
        if (uiModule) uiModule.showError(err.message);
      }
    }
    if (saved.length) _insertMarkdownImages(saved);
  }

  async function _uploadMarkdownImages(files) {
    return _uploadMyaiMarkdownImages(files);

  }

  async function _handleMarkdownImageUpload(e) {
    const files = e.target.files;
    e.target.value = '';
    await _uploadMarkdownImages(files);
  }

  function switchToDoc(docId) {
    if (!docs.has(docId)) return;
    _hideLoadingOverlay();
    if (activeDocId !== docId) _leaveEditorDocument();
    else saveCurrentToMap();

    activeDocId = docId;
    clearSelection();
    const doc = docs.get(docId);

    // Populate editor
    const titleInput = document.getElementById('doc-title-input');
    const textarea = document.getElementById('doc-editor-textarea');
    const langSelect = document.getElementById('doc-language-select');
    const badge = document.getElementById('doc-version-badge');

    if (titleInput) titleInput.value = doc.title || '';
    if (textarea) textarea.value = doc.content || '';
    if (langSelect) langSelect.value = doc.language || 'markdown';
    if (badge) { const _v = doc.version || 1; badge.textContent = `v${_v}`; badge.style.display = _v > 1 ? '' : 'none'; }
    { const _v = doc.version || 1; const _dbtn = document.getElementById('doc-diff-toggle-btn'); if (_dbtn) _dbtn.style.display = _v > 1 ? '' : 'none'; }
    syncHighlighting();
    // Deferred re-sync: ensure minHeight is correct after browser layout
    requestAnimationFrame(() => {
      const ta2 = document.getElementById('doc-editor-textarea');
      const code2 = document.getElementById('doc-editor-code');
      const pre2 = document.getElementById('doc-editor-highlight');
      if (ta2 && code2 && pre2) {
        code2.style.minHeight = ta2.scrollHeight + 'px';
        pre2.scrollTop = ta2.scrollTop;
      }
    });

    // Auto-detect language for docs with no language set
    if (!doc.userSetLanguage && !doc.language) {
      setTimeout(attemptAutoDetect, 100);
    }

    const mdToolbar = document.getElementById('doc-md-toolbar');
    if (mdToolbar) {
      // Show for every doc type so users always have access to font-size /
      // diff toggle / language-specific controls. Items inside the toolbar
      // gate their own visibility on language (md edit/preview toggle, etc).
      mdToolbar.style.display = '';
      if (mdToolbar._syncOverflow) requestAnimationFrame(mdToolbar._syncOverflow);
    }
    // Exit CSV preview when switching docs, or auto-show for CSV
    const isCsv = doc.language === 'csv';
    const csvPreview = document.getElementById('doc-csv-preview');
    if (!isCsv) {
      if (csvPreview) csvPreview.style.display = 'none';
    } else {
      // Auto-show table view for CSV documents
      requestAnimationFrame(() => toggleCsvPreview());
    }

    // Exit HTML preview on switch
    exitHtmlPreview();

    const wantsMarkdownPreview = (doc.language || 'markdown') === 'markdown' && doc._markdownPreviewActive === true;
    _setMarkdownPreviewActive(wantsMarkdownPreview, { remember: false });

    // Hide version panel on switch
    const vp = document.getElementById('doc-version-panel');
    if (vp) vp.classList.add('hidden');

    _syncHeaderActions();

    // Waiting suggestions for a text document show up when it is opened.
    if (_isMyaiTextDoc(doc)) void getDocumentCollaboration().onDocumentChange();
    else _documentCollaboration?.onDocumentChange();
    void _refreshRecovery(doc);
    window.dispatchEvent(new CustomEvent('myai:document-activated', {
      detail: {id:docId, sessionId:doc.sessionId},
    }));
    _syncRichEditor();

  }

  const _drafts = new Map();
  let _activeDraft = null;
  let _newDocTitle = '';

  function _captureDraft(draft) {
    if (draft !== _activeDraft) return;
    draft.content = document.getElementById('doc-editor-textarea')?.value || '';
    draft.title = _newDocTitle;
  }

  async function _createFromDraft(draft) {
    const { id, sessionId, project, projectName, content } = draft;
    const title = draft.title.trim() || _titleFromContent(content) || 'Neues Dokument';
    try {
      const res = await fetch(`${API_BASE}/api/document`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({
          session_id: sessionId, title, content, language: 'markdown',
          ...(project === undefined ? {} : { project_id: project }),
        }),
      });
      if (!res.ok) throw new Error(`Document create failed: HTTP ${res.status}`);
      const created = await res.json();
      const visible = draft === _activeDraft;
      _captureDraft(draft);
      addDocToTabs(created, sessionId);
      const doc = docs.get(created.id);
      doc.content = draft.content;
      if (visible) {
        _activeDraft = null;
        _newDocTitle = '';
        activeDocId = doc.id;
        const titleInput = document.getElementById('doc-title-input');
        if (titleInput) titleInput.value = doc.title;
        if (_richDocKey === 'new') _richDocKey = doc.id;
        syncHighlighting();
        _syncHeaderActions();
      }
      clearTimeout(draft.timer);
      _drafts.delete(id);
      if (!draft.closing) window.myaiTabs?.replaceDocument?.(id, doc.id, doc.title);
      if (doc.content !== doc.savedContent) void saveDocument({ silent: true, docId: doc.id });
      if (draft.title.trim() && draft.title.trim() !== title) void updateTitle(doc.id, draft.title.trim());
      _syncDocIndicator();
      const place = projectName ? `im Projekt „${projectName}“` : 'in Dokumente';
      uiModule?.showUndoToast(`Als „${doc.title}“ ${place} abgelegt`, () => void _undoNewDocument(doc.id));
      return doc.id;
    } catch (error) {
      console.error('Failed to create document:', error);
      uiModule?.showError('Das Dokument konnte nicht abgelegt werden. Dein Entwurf ist noch geöffnet.');
      return null;
    }
  }

  function _storeNewDocument(draft = _activeDraft) {
    if (!draft) return Promise.resolve(null);
    clearTimeout(draft.timer);
    _captureDraft(draft);
    if (!draft.content.trim()) return Promise.resolve(null);
    draft.saving ||= _createFromDraft(draft).finally(() => { draft.saving = null; });
    return draft.saving;
  }

  function _startNewDocument(sessionId, { project, projectName = '' } = {}) {
    ++_tabRequest;
    const id = `draft:${crypto.randomUUID()}`;
    const draft = { id, sessionId: sessionId || null, project, projectName, title: '', content: '' };
    _drafts.set(id, draft);
    _showDraft(draft);
    window.myaiTabs?.openDocument?.(id, 'Neues Dokument');
    (document.querySelector('#doc-rich-editor .rt-editor') || document.getElementById('doc-editor-textarea'))?.focus();
    return true;
  }

  function _showDraft(draft) {
    if (isOpen && _activeDraft === draft) return;
    _hidePdfTab();
    _ensureDocPaneMounted();
    _leaveEditorDocument();
    _activeDraft = draft;
    _newDocTitle = draft.title;
    showEmptyState();
    document.getElementById('doc-editor-textarea').value = draft.content;
    _richEditor?.load();
    syncHighlighting();
  }

  function _scheduleNewDocument() {
    if (!_activeDraft) {
      const id = `draft:${crypto.randomUUID()}`;
      _activeDraft = { id, sessionId: _lastSessionId || sessionModule?.getCurrentSessionId(), title: _newDocTitle, content: '' };
      _drafts.set(id, _activeDraft);
      window.myaiTabs?.openDocument?.(id, _newDocTitle.trim() || 'Neues Dokument');
    }
    const draft = _activeDraft;
    clearTimeout(draft.timer);
    draft.timer = setTimeout(() => { void _storeNewDocument(draft); }, 2000);
  }

  function _leaveEditorDocument() {
    const field = document.activeElement;
    if (field?.closest('#doc-editor-pane')) field.blur();
    if (_diffModeActive) exitDiffMode(true);
    if (_activeDraft) {
      void _storeNewDocument();
      _activeDraft = null;
      _newDocTitle = '';
    }
    const doc = docs.get(activeDocId);
    if (!doc) return;
    saveCurrentToMap();
    clearTimeout(_autoSaveDebounce);
    if (_placeholderTitle(doc.title)) autoTitleFromContent(doc.content, doc.id);
    clearTimeout(_autoTitleDebounce);
    document.getElementById('doc-recovery-dialog')?.close();
    if (!_isMyaiTextDoc(doc) || _textDocumentNeedsSave(doc.id, doc)) {
      void saveDocument({ silent: true, docId: doc.id });
    }
  }

  // "Rückgängig" after the first save: the document is not kept in the list.
  // It is removed the same recoverable way as "Löschen".
  // Soft delete only while the stored text is still what this tab expects (MyAI or another
  // device may have written meanwhile); the server's revision guard closes the remaining gap.
  async function _deleteIfUnchanged(docId, expectedContent) {
    const read = await fetch(`${API_BASE}/api/document/${docId}`, { cache: 'no-store' });
    if (!read.ok) return read;
    const current = await read.json();
    if ((current.current_content || '') !== expectedContent) return new Response(null, { status: 409 });
    return fetch(`${API_BASE}/api/document/${docId}/user-delete`, {
      method: 'DELETE', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ expected_revision: current.revision }),
    });
  }

  async function _undoNewDocument(docId) {
    if (!docs.has(docId)) return;
    clearTimeout(_autoSaveDebounce);
    await saveDocument({ silent: true, docId });
    try {
      const res = await _deleteIfUnchanged(docId, docs.get(docId)?.content || '');
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
    } catch (e) {
      if (uiModule) uiModule.showError('Das Dokument konnte nicht entfernt werden.');
      return;
    }
    forgetTabDocument(docId);
    if (uiModule) uiModule.showToast('Nicht abgelegt.');
  }

  /** Save current editor state back into the docs map */
  function saveCurrentToMap() {
    if (!activeDocId || !docs.has(activeDocId)) return;
    const doc = docs.get(activeDocId);
    const textarea = document.getElementById('doc-editor-textarea');
    const titleInput = document.getElementById('doc-title-input');
    const langSelect = document.getElementById('doc-language-select');
    if (titleInput) doc.title = titleInput.value;
    if (langSelect) doc.language = langSelect.value;
    if (textarea) doc.content = textarea.value;
  }

  // ---- Panel open/close ----

  export function openPanel() {
    if (isOpen) return;
    // Clear any pane/divider still sliding out from a just-fired close so we
    // don't end up with two #doc-editor-pane nodes (and a stale close stripping
    // doc-view). Paired with the isOpen guard in _finishClose above.
    document.getElementById('doc-editor-pane')?.remove();
    document.getElementById('doc-divider')?.remove();
    // The version list moves to <body> when shown; the one of an earlier pane would take the new list's entries.
    _closeVersionPanel();
    document.getElementById('doc-version-panel')?.remove();
    const container = document.getElementById('chat-container');
    if (!container) return;

    isOpen = true;
    // Doc was opened last → it goes in front of the email windows (clears the
    // email-front flag; the doc/email z-index alternation lives in CSS).
    document.body.classList.remove('email-front');
    _ensureAgentMode();
    _markDocVisibleState(_lastSessionId, 'open');

    document.body.classList.add('doc-view');
    document.dispatchEvent(new Event('myai:rail-sync'));

    // Sync toggle button state
    const toggleBtn = document.getElementById('overflow-doc-btn');
    if (toggleBtn) toggleBtn.classList.add('active');
    const docInd = document.getElementById('doc-indicator-btn');
    if (docInd) docInd.classList.add('active');

    // Create the drag-to-resize divider. View actions live in the document
    // tab bar, where expanding the pane cannot move them away from the user.
    const divider = document.createElement('div');
    divider.className = 'doc-divider';
    divider.id = 'doc-divider';

    // Create the editor pane
    const pane = document.createElement('div');
    pane.id = 'doc-editor-pane';
    pane.className = 'doc-editor-pane';
    // ── Mobile: make toolbar/footer buttons work on the FIRST tap with the
    // keyboard up ──
    // Normally a tap while the keyboard is open is eaten by the OS keyboard
    // dismissal and the button's click never fires ("nothing triggers"). Keep
    // the field focused through the press so the tap isn't consumed, then
    // re-dispatch the click on release so the action fires on the first tap.
    // The action handler itself decides whether to then drop the keyboard
    // (Undo/Export/Close do; Format/Copy keep it). Touch only — desktop is
    // untouched.
    {
      let _kbBtn = null;
      pane.addEventListener('pointerdown', (e) => {
        _kbBtn = null;
        if (e.pointerType !== 'touch') return;
        const btn = e.target.closest && e.target.closest('button');
        if (!btn) return;
        const ae = document.activeElement;
        if (!(ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA'))) return;
        e.preventDefault();   // keep focus; this cancels the native touch click
        _kbBtn = btn;
      }, true);
      pane.addEventListener('pointerup', (e) => {
        const btn = _kbBtn; _kbBtn = null;
        if (!btn) return;
        if (e.target.closest && e.target.closest('button') === btn) {
          btn.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
        }
      }, true);
      pane.addEventListener('pointercancel', () => { _kbBtn = null; }, true);
    }
    pane.innerHTML = `
      <input type="hidden" id="doc-title-input" value="" />
      <div class="doc-mobile-grabber" id="doc-mobile-grabber" aria-hidden="true"></div>
      <div class="doc-editor-header" id="doc-editor-actions" style="display:none">
        <button id="doc-undo-btn" class="doc-action-icon-btn" title="Rückgängig (Strg+Z)" style="gap:4px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/></svg><span style="font-size:11px;">Rückgängig</span></button>
        <button id="doc-header-preview-btn" class="doc-action-icon-btn" title="Ausführen / Vorschau" style="display:none;opacity:0.85;gap:4px;"></button>
        <span id="doc-stream-indicator" class="doc-stream-indicator" style="display:none"><span class="doc-stream-dot"></span> editing</span>
        <button type="button" id="doc-version-badge" class="doc-version-badge" title="Frühere Fassungen" aria-label="Frühere Fassungen" style="display:none">v1</button>
        <span style="flex:1"></span>
        <select id="doc-language-select" class="doc-language-select">
          <option value="python">python</option>
          <option value="javascript">javascript</option>
          <option value="typescript">typescript</option>
          <option value="html">html</option>
          <option value="css">css</option>
          <option value="markdown">Text</option>
          <option value="plaintext">plaintext</option>
          <option value="json">json</option>
          <option value="yaml">yaml</option>
          <option value="bash">bash</option>
          <option value="sql">sql</option>
          <option value="rust">rust</option>
          <option value="go">go</option>
          <option value="java">java</option>
          <option value="c">c</option>
          <option value="cpp">c++</option>
          <option value="csharp">c#</option>
          <option value="xml">xml</option>
          <option value="svg">svg</option>
          <option value="toml">toml</option>
          <option value="ini">ini</option>
          <option value="ruby">ruby</option>
          <option value="php">php</option>
          <option value="csv">csv</option>
        </select>
        <!-- Close + Copy/Export moved to the bottom action footer (#doc-actions-footer)
             so regular docs match the email footer layout. -->
      </div>
      <div class="doc-view-controls" role="group" aria-label="Ansicht des Dokuments">
      <button type="button" class="doc-view-control-btn doc-view-fullscreen-btn" id="doc-view-fullscreen-btn" data-mode="expand" title="Größer anzeigen" aria-label="Größer anzeigen">
        <svg class="doc-view-expand-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/></svg>
        <svg class="doc-view-restore-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="4 14 10 14 10 20"/><polyline points="20 10 14 10 14 4"/><line x1="10" y1="14" x2="3" y2="21"/><line x1="14" y1="10" x2="21" y2="3"/></svg>
      </button>
      <button type="button" class="doc-view-control-btn doc-view-close-btn" id="doc-view-close-btn" title="Editor schließen" aria-label="Editor schließen"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
    </div>
      <input type="file" id="doc-md-image-input" accept="image/*" multiple style="display:none" />
      <div class="doc-md-toolbar" id="doc-md-toolbar" style="display:none">
        <div class="md-toolbar-items" id="md-toolbar-items">
          <span class="md-view-toggle" id="doc-md-view-toggle" style="display:none" role="group" aria-label="Schreiben oder Ansicht">
            <button type="button" class="md-view-opt" data-mdview="edit" title="Schreiben (Strg+Alt+M wechselt)"><span class="md-view-label">Schreiben</span><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg></button>
            <button type="button" class="md-view-opt" data-mdview="preview" title="Ansicht (Strg+Alt+M wechselt)"><span class="md-view-label">Ansicht</span><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg></button>
          </span>
          <span class="md-view-toggle" id="doc-render-view-toggle" style="display:none" role="group" aria-label="Code oder ausführen">
            <button type="button" class="md-view-opt" data-renderview="code" title="Code bearbeiten"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg></button>
            <button type="button" class="md-view-opt" data-renderview="run" title="Ausführen / Vorschau"><svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" stroke="none"><polygon points="5 3 19 12 5 21 5 3"/></svg></button>
          </span>
          <button id="doc-fontsize-btn" class="doc-action-icon-btn" title="Schriftgröße" style="position:relative;width:28px;height:26px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="opacity:0.7;"><path d="M4 7V4h16v3"/><path d="M12 4v16"/><path d="M8 20h8"/></svg><span class="doc-fontsize-levels"><i data-sz="s">S</i><i data-sz="m">M</i><i data-sz="l">L</i></span></button>
          <button id="doc-diff-toggle-btn" class="doc-action-icon-btn" title="Änderungen vergleichen" style="opacity:0.7;display:none;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v18"/><path d="M5 12H2l5-5 5 5H9"/><path d="M19 12h3l-5 5-5-5h3"/></svg></button>
          <span class="md-toolbar-sep md-toolbar-edit-only"></span>
          <button type="button" class="md-toolbar-edit-only" data-md="bold" title="Fett (Strg+B)"><b>B</b></button>
          <button type="button" class="md-toolbar-edit-only" data-md="italic" title="Kursiv (Strg+I)"><i>I</i></button>
          <button type="button" class="md-toolbar-edit-only" data-md="strike" title="Durchgestrichen"><s>S</s></button>
          <span class="md-toolbar-sep md-toolbar-edit-only"></span>
          <button type="button" class="md-dd-toggle md-toolbar-edit-only" data-dd="heading" title="Überschrift"><b>H</b><svg width="8" height="8" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg></button>
          <button type="button" class="md-dd-toggle md-toolbar-edit-only" data-dd="list" title="Liste"><span style="font-variant-numeric:tabular-nums;">1.</span><svg width="8" height="8" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg></button>
          <span class="md-toolbar-sep md-toolbar-edit-only"></span>
          <button type="button" class="md-toolbar-edit-only" data-md="link" title="Link"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg></button>
          <button type="button" id="md-toolbar-attach-btn" class="md-toolbar-attach-btn md-toolbar-edit-only" title="Bild einfügen"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 17.93 8.8l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg></button>
          <button type="button" class="md-dd-toggle md-toolbar-edit-only" data-dd="code" title="Code">\`<svg width="8" height="8" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg></button>
          <span class="md-toolbar-sep md-toolbar-edit-only"></span>
          <span id="md-toolbar-emoji-slot" class="md-toolbar-edit-only"></span>
        </div>
        <div class="md-toolbar-overflow-wrapper" id="md-toolbar-overflow-wrapper" style="display:none">
          <button class="md-toolbar-overflow-toggle" id="md-toolbar-overflow-toggle" title="Weitere Formatierung"><svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="12" cy="19" r="2"/></svg></button>
          <div class="md-toolbar-overflow-menu" id="md-toolbar-overflow-menu"></div>
        </div>
        <button type="button" class="md-scroll-arrow md-scroll-left" id="md-scroll-left" title="Nach links blättern" style="display:none"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"/></svg></button>
        <button type="button" class="md-scroll-arrow md-scroll-right" id="md-scroll-right" title="Nach rechts blättern" style="display:none"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg></button>
      </div>
      <div id="doc-find-bar" class="doc-find-bar" style="display:none">
        <input id="doc-find-input" class="doc-find-input" type="text" placeholder="Suchen …" />
        <span id="doc-find-count" class="doc-find-count"></span>
        <button id="doc-find-prev" class="doc-find-nav" title="Vorheriger Treffer">&uarr;</button>
        <button id="doc-find-next" class="doc-find-nav" title="Nächster Treffer">&darr;</button>
        <button id="doc-find-close" class="doc-find-close" title="Schließen">&times;</button>
      </div>
      <div id="doc-writing-actions" class="doc-writing-actions" hidden>
        <input id="doc-title-field" class="doc-title-field" type="text" maxlength="200" aria-label="Titel" title="Titel ändern" placeholder="Titel" autocomplete="off" />
        <button id="doc-proposal-open-btn" class="doc-action-icon-btn" type="button">
          <span aria-hidden="true">✦</span> Änderung vorschlagen
        </button>
        <button id="doc-form-hints-btn" class="doc-action-icon-btn" type="button" hidden aria-haspopup="dialog"></button>
        <button id="doc-recovery-open-btn" class="doc-action-icon-btn" type="button" hidden>Entwürfe</button>
        <button id="doc-source-toggle" class="doc-action-icon-btn" type="button" hidden aria-pressed="false">Quelltext</button>
        <button id="doc-recovery-save-btn" class="doc-action-icon-btn" type="button" hidden>Speichern</button>
        <span id="doc-text-save-status" class="doc-text-save-status" role="status" hidden></span>
        <button id="doc-download-open-btn" class="doc-action-icon-btn" type="button" hidden title="Herunterladen" aria-label="Herunterladen"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg><span>Herunterladen</span></button>
        <button id="doc-more-btn" class="doc-action-icon-btn doc-more-btn" type="button" hidden aria-haspopup="menu" aria-label="Weitere Aktionen" title="Weitere Aktionen">⋯</button>
      </div>
      <div id="doc-form-picks" class="doc-form-picks" role="group" aria-label="Vorlagen" hidden></div>
      <div id="doc-editor-wrap" class="doc-editor-wrap">
        <div id="doc-line-numbers" class="doc-line-numbers">1</div>
        <pre id="doc-editor-highlight" class="doc-editor-highlight"><code id="doc-editor-code"></code></pre>
        <textarea id="doc-editor-textarea" class="doc-editor-textarea" aria-label="Dokumenttext" placeholder="Text …" spellcheck="false"></textarea>
      </div>
      <div id="doc-rich-editor" class="doc-rich-editor" hidden></div>
      <div id="doc-md-preview" class="doc-md-preview" style="display:none"></div>
      <div id="doc-csv-preview" class="doc-csv-preview" style="display:none"></div>
      <iframe id="doc-html-preview" class="doc-html-preview" sandbox="allow-scripts allow-modals" style="display:none"></iframe>
      <!-- Action footer sits AFTER all the content/preview panes so it stays
           pinned to the bottom no matter which pane (editor / md-preview /
           csv / html) is the one growing to fill. -->
      <div id="doc-actions-footer" class="doc-email-actions">
        <button type="button" id="doc-footer-copy-btn" class="email-send-btn" title="Diesen Stand als Fassung im Verlauf merken" data-mode="save"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/></svg>Fassung merken</button>
      </div>
      <div id="doc-version-panel" class="doc-version-panel hidden">
        <div class="doc-version-header">
          <span>Frühere Fassungen</span>
          <button id="doc-version-close" class="doc-action-icon-btn" title="Schließen"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
        </div>
        <div id="doc-version-list" class="doc-version-list"></div>
        <pre id="doc-version-preview" class="doc-version-preview" aria-label="Vorschau der Fassung"></pre>
      </div>
      <div id="doc-mobile-footer" class="doc-mobile-footer">
        <button id="doc-mobile-close" class="doc-mobile-footer-btn" type="button">Lösen</button>
        <span style="flex:1"></span>
        <button id="doc-mobile-copy" class="doc-mobile-footer-btn" type="button">Kopieren</button>
      </div>
    `;
    // Consolidate into a SINGLE action bar: move Undo + the type picker out of
    // the top header into the bottom footer (left side, next to Close) so a
    // regular doc shows one bar, not two. The rest of the header (run/preview,
    // fullscreen, version) stays put; the header hides itself when nothing
    // in it is visible — see _syncHeaderBarVisibility().
    // Note: `#doc-render-view-toggle` (code↔run for SVG/HTML) intentionally
    // stays in the top header so it matches `#doc-md-view-toggle` (markdown
    // edit↔preview) — both view toggles live in the same place.
    {
      const _footer = pane.querySelector('#doc-actions-footer');
      const _split = _footer && _footer.querySelector('#doc-footer-copy-btn');
      const _undo = pane.querySelector('#doc-undo-btn');
      const _lang = pane.querySelector('#doc-language-select');
      const _preview = pane.querySelector('#doc-header-preview-btn');  // single Run ▶ for python/bash/js/csv
      if (_footer && _split) {
        // Footer order (left → right): Undo, Run/Preview, Lang, …, Fassung merken.
        // The X close was here too but is now redundant with the per-tab close
        // button in the title strip — removed.
        if (_undo) _footer.insertBefore(_undo, _footer.firstChild);
        const _anchor = _undo;
        if (_preview && _anchor) _anchor.after(_preview);
        if (_lang) _split.before(_lang);
        // Pull every remaining header-only control into the footer so we
        // only ever render ONE bottom action row. The standalone top header
        // was leaving a duplicate row above (with fullscreen + version badge
        // + stream indicator). Each item keeps its own display: toggling.
        const _streamInd = pane.querySelector('#doc-stream-indicator');
        const _versionBadge = pane.querySelector('#doc-version-badge');
        if (_split) {
          if (_versionBadge) _split.before(_versionBadge);
          if (_streamInd)    _split.before(_streamInd);
        }
      }
      // iOS keeps the soft keyboard up when you tap a <button> (it doesn't blur
      // the focused textarea), so it lingers after you've typed. Dismiss it on
      // any footer control tap.
      if (_footer) _footer.addEventListener('pointerdown', (e) => {
        if (!e.target.closest('button, select')) return;
        const _ta = document.getElementById('doc-editor-textarea');
        if (_ta && document.activeElement === _ta) _ta.blur();
      });
    }

    // Insert after chat-container (appears on right by default)
    // If sidebar is on the right, insert before chat-container instead
    const sidebar = document.getElementById('sidebar');
    const isRight = sidebar && sidebar.classList.contains('right-side');
    if (isRight) {
      pane.classList.add('doc-left');
      container.parentNode.insertBefore(pane, container);
      container.parentNode.insertBefore(divider, container);
    } else {
      pane.classList.remove('doc-left');
      container.after(divider);
      divider.after(pane);
    }

    // Slide-in animation from the correct side
    const fromLeft = pane.classList.contains('doc-left');
    pane.style.transform = fromLeft ? 'translateX(-40px)' : 'translateX(40px)';
    pane.style.opacity = '0';
    requestAnimationFrame(() => {
      pane.style.transition = 'transform 0.15s cubic-bezier(0.22,1,0.36,1), opacity 0.12s ease-out';
      pane.style.transform = 'translateX(0)';
      pane.style.opacity = '1';
      pane.addEventListener('transitionend', () => {
        pane.style.transition = '';
        pane.style.transform = '';
        pane.style.opacity = '';
      }, { once: true });
    });

    // Wire up divider drag to resize
    initDividerDrag(divider, pane, isRight);

    // Mobile grab handle — swipe down to dismiss (like the other sheet windows).
    _wireSwipeDismiss(document.getElementById('doc-mobile-grabber'));
    document.getElementById('doc-view-fullscreen-btn')?.addEventListener('click', toggleFullscreen);
    document.getElementById('doc-view-close-btn')?.addEventListener('click', closeEditorView);
    _syncDocViewControls();
    document.getElementById('doc-mobile-grabber')?.addEventListener('click', closeEditorView);

    // Wire up events
    document.getElementById('doc-proposal-open-btn')?.addEventListener('click', () => getDocumentCollaboration().open());
    document.getElementById('doc-download-open-btn')?.addEventListener('click', event => void _downloadActive(event.currentTarget));
    document.getElementById('doc-more-btn')?.addEventListener('click', event => {
      event.stopPropagation();
      if (activeDocId) documentTabMenu(activeDocId, event.currentTarget);
    });
    document.getElementById('doc-form-hints-btn')?.addEventListener('click', event => {
      const id = activeDocId;
      if (!id) return;
      openHintSheet({ id, opener: event.currentTarget, getText: () => docs.get(id)?.savedContent ?? '', goTo: _goToStelle,
        sammeln: text => _hinweiseVon(docs.get(id))(text),
        aktualisieren: async liste => {
          const doc = docs.get(id);
          return stellenAktualisieren(await _projectOf(doc), id, liste.map(hinweis => ({ kachel: hinweis.aktualisieren.kachel,
            ziel: { zeile: hinweis.stelle.zeile, text: hinweis.stelle.text, href: viewLink(doc.projectId, hinweis.aktualisieren.kachel) } })));
        } });
    });
    const proposalTextarea = document.getElementById('doc-editor-textarea');
    ['select', 'keyup', 'mouseup', 'touchend'].forEach((eventName) => {
      proposalTextarea?.addEventListener(eventName, () => getDocumentCollaboration().rememberSelection());
    });
    document.getElementById('doc-close-btn')?.addEventListener('click', closeEditorView);
    document.getElementById('doc-footer-close-btn')?.addEventListener('click', closeEditorView);
    document.getElementById('doc-import-btn')?.addEventListener('click', () => openLibrary());
    document.getElementById('doc-footer-copy-btn')?.addEventListener('click', () => {
      void _keepVersion();
    });
    const titleField = document.getElementById('doc-title-field');
    titleField?.addEventListener('input', () => {
      if (activeDocId) return;
      _newDocTitle = titleField.value;
      if (_activeDraft) window.myaiTabs?.renameDocument?.(_activeDraft.id, _newDocTitle.trim() || 'Neues Dokument');
    });
    titleField?.addEventListener('change', () => {
      const value = titleField.value.trim();
      if (!activeDocId) { _newDocTitle = value; return; }
      const doc = docs.get(activeDocId);
      if (!doc || !value || value === doc.title) { titleField.value = doc?.title || ''; return; }
      doc.title = value;
      const hiddenTitle = document.getElementById('doc-title-input');
      if (hiddenTitle) hiddenTitle.value = value;
      void updateTitle(activeDocId, value);
    });
    titleField?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); titleField.blur(); }
      else if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        titleField.value = docs.get(activeDocId)?.title || _newDocTitle;
        titleField.blur();
      }
    });
    // Mobile footer: Close the current doc + Copy its content (replaces the
    // per-tab × on small screens, mirroring the email reader's Close footer).
    document.getElementById('doc-mobile-close')?.addEventListener('click', closeEditorView);
    document.getElementById('doc-mobile-copy')?.addEventListener('click', () => copyDocument());
    // Save, copy, run, export, delete, preview toggles are now in per-tab context menu
    // Reflect the current language as a small icon left of the type select.
    const _syncLangIcon = () => {
      const iconEl = document.getElementById('doc-language-icon');
      const v = document.getElementById('doc-language-select')?.value || '';
      if (iconEl) iconEl.innerHTML = v ? langIcon(v, 14, { style: 'opacity:0.75;' }) : '';
    };
    // Intercept programmatic `langSelect.value = …` so the icon updates without
    // having to instrument every set-site in this file.
    (function _interceptLangSelectValue() {
      const ls = document.getElementById('doc-language-select');
      if (!ls) return;
      const desc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
      if (!desc || !desc.set) return;
      Object.defineProperty(ls, 'value', {
        configurable: true,
        get() { return desc.get.call(this); },
        set(v) { desc.set.call(this, v); _syncLangIcon(); _syncLangPicker(); },
      });
      _syncLangIcon();  // initial paint
    })();

    // ── Custom language picker ────────────────────────────────────────────
    // Native <option> can't render SVG. So we build a custom dropdown that
    // shows each language's icon + label, while keeping the underlying
    // <select> in place as the source of truth (all existing code that
    // reads/writes langSelect.value keeps working). The native select is
    // visually-hidden but still focusable for accessibility / keyboard.
    let _syncLangPicker = () => {};
    (function _initLangPicker() {
      const ls = document.getElementById('doc-language-select');
      if (!ls || ls.dataset.pickerWired === '1') return;
      ls.dataset.pickerWired = '1';

      const trigger = document.createElement('button');
      trigger.type = 'button';
      trigger.id = 'doc-langpicker-trigger';
      trigger.className = 'doc-langpicker-trigger';
      trigger.setAttribute('aria-haspopup', 'listbox');
      trigger.setAttribute('aria-expanded', 'false');

      const menu = document.createElement('div');
      menu.id = 'doc-langpicker-menu';
      menu.className = 'doc-langpicker-menu';
      menu.setAttribute('role', 'listbox');
      menu.style.display = 'none';

      // Build the menu rows from the <select>'s real <option>s — single
      // source of truth, future additions to the select auto-propagate.
      const _buildMenu = () => {
        menu.innerHTML = '';
        for (const opt of ls.options) {
          const row = document.createElement('button');
          row.type = 'button';
          row.className = 'doc-langpicker-item';
          row.dataset.value = opt.value;
          row.setAttribute('role', 'option');
          const ic = opt.value
            ? langIcon(opt.value, 14, { style: 'opacity:0.85;' })
            // Empty value = the "type" placeholder option — small dot so the
            // row still aligns with the others (and the picker shows _some_
            // mark when no type is set yet).
            : '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" style="opacity:0.5;"><circle cx="12" cy="12" r="3"/></svg>';
          row.innerHTML = ic +
                          `<span class="doc-langpicker-label">${uiModule.esc(opt.textContent || opt.value)}</span>`;
          row.addEventListener('click', (e) => {
            e.stopPropagation();
            if (ls.value !== opt.value) {
              ls.value = opt.value;
              ls.dispatchEvent(new Event('change', { bubbles: true }));
            }
            _close();
          });
          menu.appendChild(row);
        }
      };
      _buildMenu();

      _syncLangPicker = () => {
        const v = ls.value || '';
        const sel = Array.from(ls.options).find(o => o.value === v) || ls.options[0];
        const ic = v
          ? langIcon(v, 14, { style: 'opacity:0.85;flex-shrink:0;' })
          // No language picked yet → small dot mark so the trigger isn't bare.
          : '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" style="opacity:0.5;flex-shrink:0;"><circle cx="12" cy="12" r="3"/></svg>';
        trigger.innerHTML = ic +
          `<span class="doc-langpicker-label">${uiModule.esc(sel?.textContent || 'type')}</span>` +
          '<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" style="margin-left:4px;opacity:0.6;"><polyline points="6 9 12 15 18 9"/></svg>';
        // Highlight the current row in the open menu.
        menu.querySelectorAll('.doc-langpicker-item').forEach(r => {
          r.classList.toggle('is-selected', r.dataset.value === v);
        });
      };

      const _close = () => {
        menu.style.display = 'none';
        trigger.setAttribute('aria-expanded', 'false');
        document.removeEventListener('click', _outsideClick, true);
        document.removeEventListener('keydown', _escKey, true);
      };
      const _outsideClick = (e) => {
        if (!menu.contains(e.target) && e.target !== trigger) _close();
      };
      const _escKey = (e) => {
        if (e.key !== 'Escape' || menu.style.display === 'none') return;
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation?.();
        _close();
      };

      trigger.addEventListener('click', (e) => {
        e.stopPropagation();
        const open = menu.style.display !== 'none';
        if (open) { _close(); return; }
        // Position the menu under the trigger (fixed so it escapes any
        // overflow-clipped ancestor like the footer).
        const r = trigger.getBoundingClientRect();
        menu.style.display = 'block';
        menu.style.position = 'fixed';
        menu.style.left = r.left + 'px';
        menu.style.top = (r.bottom + 4) + 'px';
        menu.style.minWidth = r.width + 'px';
        // If it would overflow the bottom of the viewport, flip above.
        requestAnimationFrame(() => {
          const mr = menu.getBoundingClientRect();
          if (mr.bottom > window.innerHeight - 8) {
            menu.style.top = Math.max(8, r.top - mr.height - 4) + 'px';
          }
        });
        trigger.setAttribute('aria-expanded', 'true');
        document.addEventListener('click', _outsideClick, true);
        document.addEventListener('keydown', _escKey, true);
      });

      // Hide the native select but keep it in the layout for screen readers
      // / programmatic value sets / focus management. The icon span next to
      // it is removed since the trigger now carries the current icon.
      ls.classList.add('doc-langpicker-native-hidden');
      const iconSpan = document.getElementById('doc-language-icon');
      if (iconSpan) iconSpan.remove();
      ls.parentNode.insertBefore(trigger, ls);
      // Menu is body-mounted so position:fixed coords work cleanly.
      document.body.appendChild(menu);

      _syncLangPicker();
    })();
    document.getElementById('doc-language-select').addEventListener('change', () => {
      _syncLangIcon();
      _syncLangPicker();
      const val = document.getElementById('doc-language-select').value;
      // Mark user explicitly chose a language — stop auto-detection
      if (activeDocId && docs.has(activeDocId)) {
        docs.get(activeDocId).userSetLanguage = (val !== '');
      }
      updateLanguage();
      syncHighlighting();
      // Show/hide markdown toolbar
      const lang = document.getElementById('doc-language-select').value;
      const mdToolbar = document.getElementById('doc-md-toolbar');
      if (mdToolbar) {
        // Toolbar stays visible for every type now; only the items inside
        // gate themselves on language.
        mdToolbar.style.display = '';
        if (mdToolbar._syncOverflow) requestAnimationFrame(mdToolbar._syncOverflow);
      }
      // If switching away from markdown, exit preview
      if (lang !== 'markdown') {
        _setMarkdownPreviewActive(false);
      }
      // If switching away from CSV, exit table preview
      if (lang !== 'csv') {
        const csvPreview = document.getElementById('doc-csv-preview');
        const wrap2 = document.getElementById('doc-editor-wrap');
        if (csvPreview) csvPreview.style.display = 'none';
        if (wrap2) wrap2.style.display = '';
      }
      // If switching away from html, exit HTML preview
      if (!_isRenderLang(lang)) exitHtmlPreview();
      // Sync header action buttons for new language
      _syncHeaderActions();
    });

    // Inject emoji picker button into markdown toolbar
    const emojiSlot = document.getElementById('md-toolbar-emoji-slot');
    if (emojiSlot && !emojiSlot.querySelector('.emoji-picker-btn')) {
      emojiSlot.appendChild(emojiPicker.createEmojiButton(
        () => document.getElementById('doc-editor-textarea')
      ));
    }

    // Ctrl+Alt+M (and Cmd+Opt+M on mac) flips Edit ↔ Preview on a markdown
    // doc. Bound once globally; gated on the doc panel being open and the
    // active doc being markdown so it doesn't fire while the user is typing
    // in a non-markdown context.
    if (!window._docMdToggleBound) {
      window._docMdToggleBound = true;
      document.addEventListener('keydown', (e) => {
        if ((e.ctrlKey || e.metaKey) && e.altKey && !e.shiftKey && (e.key === 'm' || e.key === 'M' || e.code === 'KeyM')) {
          if (!isOpen) return;
          const doc = activeDocId && docs.get(activeDocId);
          const lang = (doc?.language || 'markdown').toLowerCase();
          if (lang !== 'markdown') return;
          e.preventDefault();
          toggleMarkdownPreview();
          _syncHeaderActions();
        }
      });
    }
    // Attachments
    document.getElementById('md-toolbar-attach-btn')?.addEventListener('click', (e) => {
      document.getElementById('doc-md-image-input')?.click();
    });
    document.getElementById('doc-md-image-input')?.addEventListener('change', _handleMarkdownImageUpload);

    // Header unified action button (preview or run depending on language)
    document.getElementById('doc-header-preview-btn').addEventListener('click', () => {
      const lang = (document.getElementById('doc-language-select')?.value || '').toLowerCase();
      if (lang === 'markdown') toggleMarkdownPreview();
      else if (lang === 'csv') toggleCsvPreview();
      else if (_isRenderLang(lang)) toggleHtmlPreview();
      else {
        // Runnable language — toggle output
        const outputPanel = document.getElementById('doc-run-output');
        if (outputPanel && outputPanel.style.display !== 'none') {
          outputPanel.style.display = 'none';
        } else {
          runDocument();
        }
      }
      _syncHeaderActions();
    });

    // Markdown Edit/Preview two-icon switch — click a side to go to that view.
    document.getElementById('doc-md-view-toggle')?.addEventListener('click', (e) => {
      const opt = e.target.closest('.md-view-opt');
      if (!opt) return;
      const wantPreview = opt.dataset.mdview === 'preview';
      const mdPrev = document.getElementById('doc-md-preview');
      const isPreview = mdPrev && mdPrev.style.display !== 'none';
      if (wantPreview !== isPreview) toggleMarkdownPreview();
      _syncHeaderActions();
    });
    document.getElementById('doc-md-preview')?.addEventListener('click', _handleMarkdownPreviewClickHint);
    document.getElementById('doc-md-preview')?.addEventListener('click', _viewLinkClick);

    // Unified Code / Run-or-View two-icon switch — language-aware: CSV flips
    // between code and the table view, Python/JS/etc. between code and run
    // output, HTML/SVG/XML between code and the iframe preview.
    document.getElementById('doc-render-view-toggle')?.addEventListener('click', (e) => {
      const opt = e.target.closest('.md-view-opt');
      if (!opt) return;
      const wantRun = opt.dataset.renderview === 'run';
      const lang = (document.getElementById('doc-language-select')?.value || '').toLowerCase();
      if (lang === 'csv') {
        const csv = document.getElementById('doc-csv-preview');
        const isOn = csv && csv.style.display !== 'none';
        if (wantRun !== isOn) toggleCsvPreview();
      } else if (_isRenderLang(lang)) {
        const htmlPrev = document.getElementById('doc-html-preview');
        const isOn = htmlPrev && htmlPrev.style.display !== 'none';
        if (wantRun !== isOn) toggleHtmlPreview();
      } else {
        // Runnable language (python / js / ts / bash …) — clicking Run is
        // a one-shot execute; clicking Code dismisses the output pane.
        if (wantRun) {
          document.getElementById('doc-header-preview-btn')?.click();
        } else {
          const out = document.getElementById('doc-run-output');
          if (out) out.style.display = 'none';
        }
      }
      _syncHeaderActions();
    });

    // Font size toggle (S → M → L)
    const fontBtn = document.getElementById('doc-fontsize-btn');
    const editorWrap = document.getElementById('doc-editor-wrap');
    const _fontSizes = ['s', 'm', 'l'];
    const _iconSizes = [12, 14, 16];
    let _fontIdx = parseInt(localStorage.getItem('odysseus-doc-fontsize') || '0', 10);
    if (!(_fontIdx >= 0 && _fontIdx < 3)) _fontIdx = 0;
    function _applyDocFont() {
      [editorWrap].filter(Boolean).forEach(el => {
        el.classList.remove('doc-font-s', 'doc-font-m', 'doc-font-l');
        if (_fontSizes[_fontIdx] !== 's') el.classList.add('doc-font-' + _fontSizes[_fontIdx]);
      });
      if (fontBtn) {
        fontBtn.dataset.size = _fontSizes[_fontIdx];
        // Keep the original behaviour: the icon itself grows with the size.
        const svg = fontBtn.querySelector('svg');
        if (svg) { const sz = _iconSizes[_fontIdx]; svg.setAttribute('width', sz); svg.setAttribute('height', sz); }
        // Show only the active size letter (just S, or just M, or just L).
        fontBtn.querySelectorAll('.doc-fontsize-levels [data-sz]').forEach(el => {
          const active = el.dataset.sz === _fontSizes[_fontIdx];
          el.classList.toggle('active', active);
          el.style.display = active ? '' : 'none';
        });
      }
      localStorage.setItem('odysseus-doc-fontsize', _fontIdx);
    }
    _applyDocFont();
    // Click cycles through the sizes (S → M → L → S).
    if (fontBtn) fontBtn.addEventListener('click', () => {
      _fontIdx = (_fontIdx + 1) % 3;
      _applyDocFont();
      syncHighlighting();
      _scheduleSelRerender();
    });

    // Undo button in header
    const docUndoBtn = document.getElementById('doc-undo-btn');
    if (docUndoBtn) docUndoBtn.addEventListener('click', () => {
      const ta = document.getElementById('doc-editor-textarea');
      if (ta) {
        ta.focus();   // execCommand('undo') needs the textarea focused
        document.execCommand('undo');
        _dismissDocKb();   // then force the keyboard back down on touch
      }
    });

    // Diff toggle button — compare current content against previous version
    const diffToggleBtn = document.getElementById('doc-diff-toggle-btn');
    if (diffToggleBtn) diffToggleBtn.addEventListener('click', async () => {
      if (_diffModeActive) {
        exitDiffMode(true);
        return;
      }
      if (!activeDocId) return;
      const ta = document.getElementById('doc-editor-textarea');
      if (!ta) return;
      const current = ta.value;

      // Fetch version history and compare against previous version
      try {
        const res = await fetch(`${API_BASE}/api/document/${activeDocId}/versions`);
        if (!res.ok) throw new Error('Failed');
        const versions = await res.json();
        if (versions.length < 2) {
          if (uiModule) uiModule.showToast('Keine frühere Fassung zum Vergleichen');
          return;
        }
        // versions are sorted desc — [0] is latest, [1] is previous
        const prevContent = versions[1].content || '';
        if (prevContent === current) {
          if (uiModule) uiModule.showToast('Keine Änderung zur vorigen Fassung');
          return;
        }
        enterDiffMode(prevContent, current);
      } catch {
        if (uiModule) uiModule.showError('Die früheren Fassungen konnten nicht geladen werden.');
      }
    });

    // Markdown formatting toolbar
    initMdToolbar();
    _initRichEditor();

    // Wire highlighting sync
    const ta = document.getElementById('doc-editor-textarea');
    const pre = document.getElementById('doc-editor-highlight');
    document.getElementById('doc-recovery-open-btn')?.addEventListener('click', _openRecovery);
    document.getElementById('doc-recovery-save-btn')?.addEventListener('click', () => void saveDocument());
    if (ta && pre) {
      ta.addEventListener('input', () => {
        // Typing invalidates any pinned selection highlight
        if (_selections.length) clearSelection();
        if (!activeDocId) {
          if (ta.value.trim()) _scheduleNewDocument();
          else clearTimeout(_activeDraft?.timer);
          _syncFormPicks();
        }
        // Sync text content immediately (prevents visual duplication from scroll desync)
        const codeEl = document.getElementById('doc-editor-code');
        if (codeEl && !codeEl.dataset.hasDiff) {
          codeEl.textContent = ta.value + '\n';
          codeEl.style.minHeight = ta.scrollHeight + 'px';
        }
        if (pre) {
          pre.scrollTop = ta.scrollTop;
          pre.scrollLeft = ta.scrollLeft;
        }
        const doc = docs.get(activeDocId);
        if (doc) {
          doc.content = ta.value;
          if (!_diffModeActive) _checkpointEditor(doc);
          _syncTextSaveStatus();
        }
        updateLineNumbers(ta.value);
        // Debounce expensive operations (syntax highlighting, auto-detect, auto-save)
        clearTimeout(_hlDebounce);
        _hlDebounce = setTimeout(syncHighlighting, 80);
        clearTimeout(_autoDetectDebounce);
        _autoDetectDebounce = setTimeout(attemptAutoDetect, AUTO_DETECT_DELAY);
        clearTimeout(_autoTitleDebounce);
        _autoTitleDebounce = setTimeout(() => autoTitleFromContent(ta.value), 600);
        clearTimeout(_autoSaveDebounce);
        _autoSaveDebounce = setTimeout(() => { saveDocument({ silent: true }); }, 2000);

      });
      ta.addEventListener('paste', (e) => {
        if (_activeDocLanguage() !== 'markdown') return;
        const files = Array.from(e.clipboardData?.files || []).filter(_isMarkdownImageFile);
        if (!files.length) return;
        e.preventDefault();
        _uploadMarkdownImages(files);
      });
      ta.addEventListener('dragover', (e) => {
        if (_activeDocLanguage() !== 'markdown') return;
        const items = Array.from(e.dataTransfer?.items || []);
        if (!items.some(item => item.kind === 'file' && /^image\//i.test(item.type || ''))) return;
        e.preventDefault();
      });
      ta.addEventListener('drop', (e) => {
        if (_activeDocLanguage() !== 'markdown') return;
        const files = Array.from(e.dataTransfer?.files || []).filter(_isMarkdownImageFile);
        if (!files.length) return;
        e.preventDefault();
        _uploadMarkdownImages(files);
      });
      ta.addEventListener('scroll', () => {
        const code = document.getElementById('doc-editor-code');
        if (code) code.style.minHeight = ta.scrollHeight + 'px';
        pre.scrollTop = ta.scrollTop;
        pre.scrollLeft = ta.scrollLeft;
        syncGutterScroll();
        syncSelectionOverlay();
        // Re-position find rects so they track the textarea on scroll.
        if (_findMatches && _findMatches.length) {
          const _q = document.getElementById('doc-find-input')?.value || '';
          if (_q) renderFindRects(_findMatches.map(s => [s, s + _q.length]), _findIdx);
        }
      });
      // Tab indents code. In writing documents it moves focus normally.
      ta.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
          if (_diffModeActive) { exitDiffMode(true); return; }
          // First Esc clears any pinned selection without closing the
          // panel. Second Esc (no selection left) minimises the panel
          // to a dock chip. The previous all-in-one path made one Esc
          // press both clear and close, which was annoying because the
          // user lost their working doc by hitting Esc to dismiss a
          // mistaken highlight.
          if (_selections.length > 0) {
            clearSelection();
            e.preventDefault();
            e.stopPropagation();
            return;
          }
          // No pinned selection — Esc closes the panel, like the close button.
          e.preventDefault();
          e.stopPropagation();
          closePanel('down');
          return;
        }
        const lang = document.getElementById('doc-language-select')?.value;
        if (e.key === 'Tab' && !e.shiftKey && !_isMyaiTextDoc(docs.get(activeDocId))) {
          e.preventDefault();
          document.execCommand('insertText', false, '\t');
        }
        // Markdown shortcuts (only when language is markdown)
        if (lang === 'markdown' && (e.ctrlKey || e.metaKey)) {
          if (e.key === 'b') { e.preventDefault(); applyMdFormat('bold'); }
          else if (e.key === 'i') { e.preventDefault(); applyMdFormat('italic'); }
          else if (e.key === 'k') { e.preventDefault(); applyMdFormat('link'); }
        }
      });

      // ── In-document find (Ctrl+F) ──
      let _findMatches = [];
      let _findIdx = -1;

      function _openFindBar() {
        const bar = document.getElementById('doc-find-bar');
        if (!bar) return;
        bar.style.display = 'flex';
        // The highlight overlay is normally display:none (single-layer
        // rendering — textarea owns the visible text). Find marks live
        // inside that overlay, so we have to re-show it while find is
        // active. The body class lets a CSS rule un-hide it without
        // touching every per-language stylesheet path.
        document.body.classList.add('doc-find-active');
        const inp = document.getElementById('doc-find-input');
        if (inp) { inp.focus(); inp.select(); }
      }
      function _closeFindBar() {
        const bar = document.getElementById('doc-find-bar');
        if (bar) bar.style.display = 'none';
        document.body.classList.remove('doc-find-active');
        _findMatches = [];
        _findIdx = -1;
        const cnt = document.getElementById('doc-find-count');
        if (cnt) cnt.textContent = '';
        const codeEl = document.getElementById('doc-editor-code');
        if (codeEl) {
          delete codeEl.dataset.findQuery;
          delete codeEl.dataset.findCurrent;
          applyFindMarks(codeEl);
        }
        renderFindRects([], -1);
        ta.focus();
      }
      function _doFind(dir, focusTextarea) {
        const inp = document.getElementById('doc-find-input');
        const cnt = document.getElementById('doc-find-count');
        if (!inp) return;
        const q = inp.value;
        const codeEl = document.getElementById('doc-editor-code');
        if (!q) {
          _findMatches = []; _findIdx = -1;
          if (cnt) cnt.textContent = '';
          if (codeEl) { delete codeEl.dataset.findQuery; delete codeEl.dataset.findCurrent; applyFindMarks(codeEl); }
          return;
        }
        const text = ta.value;
        const lq = q.toLowerCase();
        const lt = text.toLowerCase();
        _findMatches = [];
        let pos = 0;
        while (true) {
          const i = lt.indexOf(lq, pos);
          if (i < 0) break;
          _findMatches.push(i);
          pos = i + 1;
        }
        if (_findMatches.length === 0) {
          _findIdx = -1;
          if (cnt) cnt.textContent = '0 Treffer';
          if (codeEl) { codeEl.dataset.findQuery = q; delete codeEl.dataset.findCurrent; applyFindMarks(codeEl); }
          renderFindRects([], -1);
          return;
        }
        if (dir === 'next') {
          _findIdx = _findIdx < _findMatches.length - 1 ? _findIdx + 1 : 0;
        } else if (dir === 'prev') {
          _findIdx = _findIdx > 0 ? _findIdx - 1 : _findMatches.length - 1;
        } else {
          _findIdx = 0;
        }
        if (cnt) cnt.textContent = `${_findIdx + 1} / ${_findMatches.length}`;
        const matchPos = _findMatches[_findIdx];
        // Highlight the match in the textarea without stealing focus from the input
        ta.setSelectionRange(matchPos, matchPos + q.length);
        const linesBefore = text.slice(0, matchPos).split('\n').length;
        const lineH = parseFloat(getComputedStyle(ta).lineHeight) || 18;
        ta.scrollTop = Math.max(0, (linesBefore - 3) * lineH);
        if (codeEl) {
          codeEl.dataset.findQuery = q;
          codeEl.dataset.findCurrent = String(_findIdx);
          applyFindMarks(codeEl);
        }
        // Dedicated overlay rects on top of the textarea — bulletproof
        // visibility across markdown / email / code modes.
        renderFindRects(_findMatches.map(s => [s, s + q.length]), _findIdx);
        if (focusTextarea) ta.focus();
      }

      document.getElementById('doc-find-close')?.addEventListener('click', _closeFindBar);
      document.getElementById('doc-find-next')?.addEventListener('click', () => _doFind('next', true));
      document.getElementById('doc-find-prev')?.addEventListener('click', () => _doFind('prev', true));
      document.getElementById('doc-find-input')?.addEventListener('input', () => _doFind('first', false));
      document.getElementById('doc-find-input')?.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') { e.preventDefault(); _closeFindBar(); }
        else if (e.key === 'Enter') { e.preventDefault(); _doFind(e.shiftKey ? 'prev' : 'next', false); }
      });

      // Intercept Ctrl+F on the editor pane
      pane.addEventListener('keydown', (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's' && !activeDocId) {
          e.preventDefault();
          e.stopPropagation();
          void _storeNewDocument();
          return;
        }
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's' && _isMyaiTextDoc(docs.get(activeDocId))) {
          e.preventDefault();
          e.stopPropagation();
          if (_diffModeActive) return;
          clearTimeout(_autoSaveDebounce);
          void saveDocument();
          return;
        }
        if ((e.ctrlKey || e.metaKey) && e.key === 'f' && !_richEditor?.active) {
          e.preventDefault();
          e.stopPropagation();
          _openFindBar();
        }
      });

      // Delete (or Backspace) over the doc PANEL itself (not while typing in
      // a field) deletes the active document. Matches the email-reader Delete
      // behavior so the keyboard shortcut is consistent across surfaces.
      document.addEventListener('keydown', (e) => {
        if (e.key !== 'Delete' && e.key !== 'Backspace') return;
        if (!isPanelOpen()) return;
        const t = e.target;
        if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
        if (t?.closest?.('.rt-shell, .doc-proposal-panel')) return;
        e.preventDefault();
        deleteActiveDocument();
      });

      // Track selection for AI-assisted editing
      ta.addEventListener('mouseup', () => {
        setTimeout(updateSelectionState, 50);
      });
      ta.addEventListener('keyup', (e) => {
        if (e.shiftKey) updateSelectionState();
      });
      // ESC clears any pinned selections — matches the badge's clear
      // button so users have a keyboard shortcut for the same action.
      ta.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && _selections.length > 0) {
          e.preventDefault();
          e.stopPropagation();
          clearSelection();
        }
      });
    }


    // If no docs loaded, show empty state with helpful placeholder
    if (docs.size === 0 || !activeDocId) {
      showEmptyState();
    }
  }

  /** Apply markdown formatting to the textarea selection */
  let _lastMdFormat = { action: null, t: 0 };
  function applyMdFormat(action) {
    // Guard against a duplicate/"ghost" click firing the same toggle twice in
    // quick succession — that would wrap then immediately unwrap, so the
    // markers appear for a split second and vanish.
    const _now = Date.now();
    if (_lastMdFormat.action === action && _now - _lastMdFormat.t < 350) return;
    _lastMdFormat = { action, t: _now };
    const ta = document.getElementById('doc-editor-textarea');
    if (!ta) return;
    const start = ta.selectionStart;
    const end = ta.selectionEnd;
    const val = ta.value;
    const sel = val.substring(start, end);
    const before = val.substring(0, start);
    const after = val.substring(end);

    // Inline wrap toggles: bold, italic, strike, code
    const wrapMarks = { bold: '**', italic: '*', strike: '~~', code: '`' };
    if (wrapMarks[action]) {
      const m = wrapMarks[action];
      _applyWrapToggle(ta, before, sel, after, start, end, m, action);
      return;
    }

    // Numbered list — special handling for incrementing numbers
    if (action === 'ol') {
      _applyOrderedList(ta, start, end);
      return;
    }

    // Headings get their own toggle so applying the same level removes it and
    // a different level switches cleanly (rather than stacking # markers).
    if (action === 'h1' || action === 'h2' || action === 'h3') {
      _applyHeadingToggle(ta, start, { h1: '# ', h2: '## ', h3: '### ' }[action]);
      return;
    }

    // Line prefix toggles: quote, lists, checkbox
    const prefixMap = { quote: '> ', ul: '- ', check: '- [ ] ' };
    if (prefixMap[action]) {
      _applyLinePrefixToggle(ta, start, end, prefixMap[action]);
      return;
    }

    // Non-toggle actions
    let insert = '';
    let sS = start, sE = start;
    switch (action) {
      case 'link':
        if (sel) {
          insert = `[${sel}](url)`;
          sS = start + 1; sE = start + 1 + sel.length;
        } else {
          insert = '[text](url)';
          sS = start + 1; sE = start + 5;
        }
        break;
      case 'codeblock': {
        // Toggle: find if current line/selection is inside a ``` block
        const linesBefore = val.substring(0, start).split('\n');
        const linesAfter = val.substring(end).split('\n');
        // Look backward for opening ```
        let openIdx = -1;
        for (let i = linesBefore.length - 1; i >= 0; i--) {
          if (/^```/.test(linesBefore[i].trimEnd())) { openIdx = i; break; }
        }
        // Look forward for closing ```
        let closeIdx = -1;
        for (let i = 0; i < linesAfter.length; i++) {
          if (/^```\s*$/.test(linesAfter[i].trimEnd())) { closeIdx = i; break; }
        }
        if (openIdx >= 0 && closeIdx >= 0) {
          // Unwrap: remove the opening and closing fence lines
          const openLineStart = linesBefore.slice(0, openIdx).join('\n').length + (openIdx > 0 ? 1 : 0);
          const openLineEnd = openLineStart + linesBefore[openIdx].length + 1; // +1 for \n
          const closeLineStart = end + linesAfter.slice(0, closeIdx).join('\n').length + (closeIdx > 0 ? 1 : 0);
          const closeLineEnd = closeLineStart + linesAfter[closeIdx].length + (closeIdx < linesAfter.length - 1 ? 1 : 0);
          // Remove closing first (so indices stay valid), then opening
          _replaceRange(ta, closeLineStart, closeLineEnd, '');
          _replaceRange(ta, openLineStart, openLineEnd, '');
          const inner = val.substring(openLineEnd, closeLineStart);
          ta.selectionStart = openLineStart;
          ta.selectionEnd = openLineStart + inner.length;
          return;
        }
        // Wrap in code block
        const nl = before.length > 0 && !before.endsWith('\n') ? '\n' : '';
        insert = nl + '```\n' + (sel || '') + '\n```\n';
        sS = start + nl.length + 4;
        sE = sS + (sel ? sel.length : 0);
        break;
      }
      case 'hr': {
        const nl = before.length > 0 && !before.endsWith('\n') ? '\n' : '';
        insert = `${nl}---\n`;
        sE = sS = start + insert.length;
        break;
      }
      default: return;
    }
    _replaceRange(ta, start, end, insert);
    ta.selectionStart = sS;
    ta.selectionEnd = sE;
  }

  /** Replace a range in the textarea using execCommand to preserve undo stack */
  function _replaceRange(ta, from, to, text) {
    if (_richEditor?.active && ta.id === 'doc-editor-textarea') {
      // The source is hidden behind the writing view: never type into whatever has focus.
      const value = ta.value;
      ta.value = value.slice(0, from) + text + value.slice(to);
      ta.dispatchEvent(new Event('input', { bubbles: true }));
      return;
    }
    ta.focus();
    ta.selectionStart = from;
    ta.selectionEnd = to;
    const before = ta.value;
    let ok = false;
    try {
      ok = text ? document.execCommand('insertText', false, text)
        : from !== to && document.execCommand('delete');
    } catch (_) { ok = false; }
    // execCommand('insertText') keeps native undo working. It silently no-ops on
    // some mobile browsers though — so ONLY when it changed nothing do we splice
    // the value directly (using the pre-edit value + original range, so we never
    // double-insert). execCommand fires its own input event; the splice path
    // dispatches one manually.
    if (!ok && ta.value === before) {
      ta.value = before.slice(0, from) + text + before.slice(to);
      ta.selectionStart = ta.selectionEnd = from + text.length;
      ta.dispatchEvent(new Event('input', { bubbles: true }));
    }
  }

  /** Toggle inline wrap markers (**, *, ~~, `) */
  function _applyWrapToggle(ta, before, sel, after, start, end, mark, action) {
    const mLen = mark.length;

    // Case 1: selection is wrapped inside — e.g. selected "**bold**" → unwrap to "bold"
    if (sel.startsWith(mark) && sel.endsWith(mark) && sel.length > mLen * 2) {
      const inner = sel.slice(mLen, -mLen);
      _replaceRange(ta, start, end, inner);
      ta.selectionStart = start;
      ta.selectionEnd = start + inner.length;
      return;
    }

    // Case 2: markers are outside selection — e.g. **|bold|** → unwrap
    if (before.endsWith(mark) && after.startsWith(mark)) {
      _replaceRange(ta, start - mLen, end + mLen, sel);
      ta.selectionStart = start - mLen;
      ta.selectionEnd = end - mLen;
      return;
    }

    // Case 3: wrap — add markers. With no selection, insert empty markers and
    // drop the cursor between them (don't inject the action name as text).
    const inner = sel;
    const wrapped = mark + inner + mark;
    _replaceRange(ta, start, end, wrapped);
    ta.selectionStart = start + mLen;
    ta.selectionEnd = start + mLen + inner.length;
  }

  // Heading toggle for the markdown textarea: strips any existing leading
  // `#{1,6} `, then removes it (toggle off) if it was the same level, or applies
  // the new level otherwise.
  function _applyHeadingToggle(ta, caret, prefix) {
    const val = ta.value;
    const lineStart = val.lastIndexOf('\n', caret - 1) + 1;
    const nlIdx = val.indexOf('\n', caret);
    const lineEnd = nlIdx === -1 ? val.length : nlIdx;
    const line = val.substring(lineStart, lineEnd);
    const m = line.match(/^(#{1,6}) /);
    let newLine;
    if (m && m[1].length === prefix.trim().length) {
      newLine = line.slice(m[0].length);            // same level → toggle off
    } else if (m) {
      newLine = prefix + line.slice(m[0].length);   // different level → switch
    } else {
      newLine = prefix + line;                       // none → add
    }
    _replaceRange(ta, lineStart, lineEnd, newLine);
    const delta = newLine.length - line.length;
    const pos = Math.max(lineStart, caret + delta);
    ta.selectionStart = ta.selectionEnd = pos;
    ta.focus();
  }

  function _applyLinePrefixToggle(ta, start, end, prefix) {
    const val = ta.value;
    const sel = val.substring(start, end);
    const lineStart = val.lastIndexOf('\n', start - 1) + 1;

    if (sel) {
      // Multi-line: toggle prefix on each line
      const lines = sel.split('\n');
      const nonEmpty = lines.filter(l => l.trim());
      const allPrefixed = nonEmpty.length > 0 && nonEmpty.every(l => l.startsWith(prefix));
      const result = allPrefixed
        ? lines.map(l => l.startsWith(prefix) ? l.slice(prefix.length) : l).join('\n')
        : lines.map(l => l.trim() ? prefix + l : l).join('\n');
      _replaceRange(ta, start, end, result);
      ta.selectionStart = start;
      ta.selectionEnd = start + result.length;
    } else {
      // No selection: toggle prefix on the current line
      const lineBefore = val.substring(lineStart, start);

      if (lineBefore.startsWith(prefix)) {
        // Remove prefix
        _replaceRange(ta, lineStart, lineStart + prefix.length, '');
      } else {
        // Add prefix at line start
        _replaceRange(ta, lineStart, lineStart, prefix);
      }
    }
  }

  /** Toggle ordered list with incrementing numbers */
  function _applyOrderedList(ta, start, end) {
    const val = ta.value;
    const sel = val.substring(start, end);
    const lineStart = val.lastIndexOf('\n', start - 1) + 1;

    if (sel) {
      const lines = sel.split('\n');
      const nonEmpty = lines.filter(l => l.trim());
      const allNumbered = nonEmpty.length > 0 && nonEmpty.every(l => /^\d+\.\s/.test(l));
      const result = allNumbered
        ? lines.map(l => l.replace(/^\d+\.\s/, '')).join('\n')
        : (() => { let n = 0; return lines.map(l => l.trim() ? `${++n}. ${l}` : l).join('\n'); })();
      _replaceRange(ta, start, end, result);
      ta.selectionStart = start;
      ta.selectionEnd = start + result.length;
    } else {
      const lineBefore = val.substring(lineStart, start);
      if (/^\d+\.\s/.test(lineBefore)) {
        const prefixLen = lineBefore.match(/^\d+\.\s/)[0].length;
        _replaceRange(ta, lineStart, lineStart + prefixLen, '');
      } else {
        // Find the previous numbered line to continue the sequence
        const prevText = val.substring(0, lineStart);
        const prevMatch = prevText.match(/(\d+)\.\s[^\n]*\n$/);
        const num = prevMatch ? parseInt(prevMatch[1]) + 1 : 1;
        _replaceRange(ta, lineStart, lineStart, `${num}. `);
      }
    }
  }

  /** Wire up the markdown formatting toolbar */
  // Grouped formatting dropdown (headings / code / lists). Menu is appended to
  // <body> so the draggable panel's transform can't clip its fixed position.
  let _mdDdOpenedAt = 0;
  function _showMdDropdown(toggleBtn) {
    const kind = toggleBtn.dataset.dd;
    const now = Date.now();
    const existing = document.getElementById('doc-md-dd-menu');
    // Mobile fires a duplicate/ghost click right after the real one. If it lands
    // on the same toggle it would re-toggle the menu shut the instant it opened.
    // Ignore a same-kind re-invocation within 400ms so the menu stays up.
    if (existing && existing.dataset.dd === kind && (now - _mdDdOpenedAt) < 400) return;
    const prevKind = existing && existing.dataset.dd;
    if (existing) existing.remove();
    if (existing && prevKind === kind) return; // same toggle clicked → just close
    _mdDdOpenedAt = now;

    const groups = {
      heading: [['h1', 'Heading 1', 'H1'], ['h2', 'Heading 2', 'H2'], ['h3', 'Heading 3', 'H3']],
      code: [['code', 'Inline code', '`'], ['codeblock', 'Code block', '```']],
      list: [['ul', 'Bullet list', '•'], ['ol', 'Numbered list', '1.']],
    };
    const items = groups[kind];
    if (!items) return;

    const rect = toggleBtn.getBoundingClientRect();
    const menu = document.createElement('div');
    menu.id = 'doc-md-dd-menu';
    menu.dataset.dd = kind;
    menu.className = 'doc-overflow-menu open';
    menu.style.position = 'fixed';
    menu.style.top = (rect.bottom + 4) + 'px';
    menu.style.left = rect.left + 'px';
    menu.style.zIndex = String(topPortalZ()); // above the editor, also as a sheet on the phone (P16)
    items.forEach(([md, label, ico]) => {
      const it = document.createElement('button');
      it.className = 'doc-overflow-item';
      const icoSpan = document.createElement('span');
      icoSpan.className = 'md-dd-ico';
      icoSpan.textContent = ico;
      const lbl = document.createElement('span');
      lbl.textContent = label;
      it.append(icoSpan, lbl);
      // Don't let the menu item steal focus from the editor (preserve selection).
      it.addEventListener('mousedown', (ev) => ev.preventDefault());
      it.addEventListener('click', (ev) => { ev.stopPropagation(); menu.remove(); applyMdFormat(md); });
      menu.appendChild(it);
    });
    document.body.appendChild(menu);

    const close = (ev) => {
      if (ev && ev.type === 'keydown') {
        if (ev.key !== 'Escape') return;
        ev.preventDefault();
        ev.stopPropagation();
        ev.stopImmediatePropagation?.();
      }
      if (ev && ev.type === 'click') {
        // Ignore the ghost/duplicate click mobile fires right after opening.
        if (Date.now() - _mdDdOpenedAt < 400) return;
        if (menu.contains(ev.target) || toggleBtn.contains(ev.target)) return;
      }
      menu.remove();
      document.removeEventListener('click', close, true);
      document.removeEventListener('keydown', close, true);
      window.removeEventListener('scroll', close, true);
      window.removeEventListener('resize', close, true);
    };
    setTimeout(() => {
      document.addEventListener('click', close, true);
      document.addEventListener('keydown', close, true);
      window.addEventListener('scroll', close, true);
      window.addEventListener('resize', close, true);
    }, 0);
  }

  function initMdToolbar() {
    const toolbar = document.getElementById('doc-md-toolbar');
    if (!toolbar) return;

    const itemsWrap = document.getElementById('md-toolbar-items');
    const overflowWrapper = document.getElementById('md-toolbar-overflow-wrapper');
    const overflowToggle = document.getElementById('md-toolbar-overflow-toggle');
    const overflowMenu = document.getElementById('md-toolbar-overflow-menu');
    const undoBtn = document.getElementById('md-toolbar-undo');

    // Click handler for format buttons + the grouped dropdown toggles. The menu
    // is appended to <body> (not nested in the toolbar) so the draggable panel's
    // CSS transform doesn't reparent its fixed positioning or clip it.
    // Keep the editor's focus + selection when a format button / dropdown
    // toggle is pressed. Without this the button steals focus on press, which
    // collapses the textarea selection (so B/I/S apply to nothing) and, on
    // mobile, drops the keyboard — whose viewport resize then instantly closes
    // any dropdown that just opened. Preventing the default mousedown keeps the
    // textarea focused, so formatting hits the live selection and menus stay up.
    toolbar.addEventListener('mousedown', (e) => {
      if (e.target.closest('[data-md], .md-dd-toggle, .emoji-picker-btn, .md-toolbar-attach-btn')) e.preventDefault();
    });

    toolbar.addEventListener('click', (e) => {
      const dd = e.target.closest('.md-dd-toggle');
      if (dd) { e.preventDefault(); _showMdDropdown(dd); return; }
      const btn = e.target.closest('[data-md]');
      if (!btn) return;
      e.preventDefault();
      applyMdFormat(btn.dataset.md);
    });

    // Undo button
    if (undoBtn) {
      undoBtn.addEventListener('click', (e) => {
        e.preventDefault();
        const ta = document.getElementById('doc-editor-textarea');
        if (ta) { ta.focus(); document.execCommand('undo'); }
      });
    }

    // Overflow collapse logic
    let _mdMenuOpen = false;
    // Horizontal-scroll affordance: the toolbar scrolls its icons; edge arrows
    // appear when there's more off either side and smoothly scroll to that edge.
    const scrollLeftBtn = document.getElementById('md-scroll-left');
    const scrollRightBtn = document.getElementById('md-scroll-right');
    function updateScrollArrows() {
      if (!itemsWrap || !scrollLeftBtn || !scrollRightBtn) return;
      const maxScroll = itemsWrap.scrollWidth - itemsWrap.clientWidth;
      const overflowing = maxScroll > 2;
      scrollLeftBtn.style.display = (overflowing && itemsWrap.scrollLeft > 1) ? 'flex' : 'none';
      scrollRightBtn.style.display = (overflowing && itemsWrap.scrollLeft < maxScroll - 1) ? 'flex' : 'none';
    }
    scrollLeftBtn?.addEventListener('click', () => itemsWrap.scrollTo({ left: 0, behavior: 'smooth' }));
    scrollRightBtn?.addEventListener('click', () => itemsWrap.scrollTo({ left: itemsWrap.scrollWidth, behavior: 'smooth' }));
    itemsWrap?.addEventListener('scroll', updateScrollArrows, { passive: true });
    if (itemsWrap) {
      let swipeStartX = 0;
      let swipeStartY = 0;
      let swipeStartScroll = 0;
      itemsWrap.addEventListener('touchstart', (e) => {
        const t = e.touches && e.touches[0];
        if (!t) return;
        swipeStartX = t.clientX;
        swipeStartY = t.clientY;
        swipeStartScroll = itemsWrap.scrollLeft;
      }, { passive: true });
      itemsWrap.addEventListener('touchend', (e) => {
        const t = e.changedTouches && e.changedTouches[0];
        if (!t) return;
        const dx = t.clientX - swipeStartX;
        const dy = t.clientY - swipeStartY;
        if (Math.abs(dx) < 42 || Math.abs(dx) < Math.abs(dy) * 1.4) return;
        const maxScroll = Math.max(0, itemsWrap.scrollWidth - itemsWrap.clientWidth);
        const page = Math.max(90, Math.round(itemsWrap.clientWidth * 0.75));
        const nextLeft = Math.max(0, Math.min(maxScroll, swipeStartScroll - Math.sign(dx) * page));
        itemsWrap.scrollTo({ left: nextLeft, behavior: 'smooth' });
      }, { passive: true });
    }
    if (window.ResizeObserver && itemsWrap) {
      new ResizeObserver(updateScrollArrows).observe(itemsWrap);
    }

    function syncMdOverflow() {
      if (overflowWrapper) overflowWrapper.style.display = 'none';
      updateScrollArrows();
    }

    function closeMdMenu() {
      _mdMenuOpen = false;
      if (overflowMenu) overflowMenu.classList.remove('open');
    }

    if (overflowToggle) {
      overflowToggle.addEventListener('click', (e) => {
        e.stopPropagation();
        _mdMenuOpen = !_mdMenuOpen;
        if (_mdMenuOpen) {
          document.body.appendChild(overflowMenu);
          const rect = overflowToggle.getBoundingClientRect();
          overflowMenu.style.position = 'fixed';
          overflowMenu.style.top = (rect.bottom + 2) + 'px';
          overflowMenu.style.right = (window.innerWidth - rect.right) + 'px';
          overflowMenu.style.left = 'auto';
        } else {
          overflowWrapper.appendChild(overflowMenu);
        }
        overflowMenu.classList.toggle('open', _mdMenuOpen);
      });
    }
    document.addEventListener('click', () => {
      if (_mdMenuOpen) { closeMdMenu(); overflowWrapper.appendChild(overflowMenu); }
    });

    // Re-check overflow on resize
    let _mdResizeTimer;
    window.addEventListener('resize', () => {
      clearTimeout(_mdResizeTimer);
      _mdResizeTimer = setTimeout(syncMdOverflow, 100);
    });

    // Show toolbar if language is already markdown
    const lang = document.getElementById('doc-language-select')?.value;
    if (lang === 'markdown') toolbar.style.display = '';

    // Initial sync after layout
    requestAnimationFrame(syncMdOverflow);
    // Expose for external calls (e.g. after fullscreen toggle)
    toolbar._syncOverflow = syncMdOverflow;
  }

  /** Divider drag to resize the editor pane */
  function initDividerDrag(divider, pane, isRight) {
    let dragging = false;
    divider.addEventListener('mousedown', (e) => {
      dragging = true;
      document.body.style.cursor = 'col-resize';
      document.body.style.userSelect = 'none';
      e.preventDefault();
    });
    document.addEventListener('mousemove', (e) => {
      if (!dragging) return;
      const width = isRight
        ? e.clientX
        : window.innerWidth - e.clientX;
      pane.style.width = Math.max(250, Math.min(width, window.innerWidth * 0.7)) + 'px';
      pane.style.flex = 'none';
    });
    document.addEventListener('mouseup', () => {
      if (dragging) {
        dragging = false;
        document.body.style.cursor = '';
        document.body.style.userSelect = '';
        // Re-sync highlighting and line numbers after resize
        syncHighlighting();
        const ta = document.getElementById('doc-editor-textarea');
        if (ta) updateLineNumbers(ta.value);
      }
    });
  }

  function _removeTextEditor() {
    if (!isOpen) return;
    _leaveEditorDocument();
    const closingId = activeDocId;
    _finishTypingVersion(closingId, docs.get(closingId));
    isOpen = false;
    activeDocId = null;
    _markDocVisibleState(_lastSessionId, 'closed');
    document.body.classList.remove('doc-view');
    document.getElementById('chat-container')?.style.removeProperty('display');
    document.getElementById('doc-editor-pane')?.remove();
    document.getElementById('doc-divider')?.remove();
    document.getElementById('overflow-doc-btn')?.classList.remove('active');
    document.getElementById('doc-indicator-btn')?.classList.remove('active');
    document.dispatchEvent(new Event('myai:rail-sync'));
  }

  export function closePanel() {
    if (!isOpen) return;
    closeEditorView();
  }

  async function closeEditorView() {
    const closingId = activeDocId || _activeDraft?.id;
    if (closingId && !await releaseTabDocument(closingId)) return;
    hideTabEditor();
    if (closingId) window.myaiTabs?.closeDocument?.(closingId);
  }

  /** Swap doc panel side (called when sidebar side changes) */
  export function swapSide() {
    if (!isOpen) return;
    const pane = document.getElementById('doc-editor-pane');
    const divider = document.getElementById('doc-divider');
    const container = document.getElementById('chat-container');
    if (!pane || !divider || !container) return;

    const sidebar = document.getElementById('sidebar');
    const isRight = sidebar && sidebar.classList.contains('right-side');

    if (isRight) {
      // Sidebar moved right → doc goes left (before chat)
      pane.classList.add('doc-left');
      container.parentNode.insertBefore(pane, container);
      container.parentNode.insertBefore(divider, container);
    } else {
      // Sidebar moved left → doc goes right (after chat)
      pane.classList.remove('doc-left');
      container.after(divider);
      divider.after(pane);
    }

    // Re-init divider drag for the new side
    initDividerDrag(divider, pane, isRight);
  }

  // ---- Document CRUD ----

  /** Create a new document for the current session */
  export async function newDocument(options = {}) {
    return _startNewDocument(docs.get(activeDocId)?.sessionId || null, options);
  }

  export async function createDocument(sessionId) {
    return _startNewDocument(sessionId);
  }

  function _showStoredDocument(doc, { sign = false } = {}) {
    if (_isPdfDoc(doc)) {
      _showPdfTab(doc, { sign });
      return;
    }
    _hidePdfTab();
    _ensureDocPaneMounted();
    if (activeDocId !== doc.id) switchToDoc(doc.id);
  }

  // The create response is already complete and may arrive before the first GET can read it.
  export function injectFreshDoc(doc) {
    if (!doc?.id) return;
    ++_tabRequest;
    addDocToTabs(doc, doc.session_id);
    _showStoredDocument(docs.get(doc.id));
    window.myaiTabs?.openDocument?.(doc.id, doc.title || 'Ohne Titel');
  }

  function _ensureDocPaneMounted() {
    if (!isOpen || !document.getElementById('doc-editor-pane')) {
      isOpen = false;
      activeDocId = null;
      openPanel();
    }
  }

  export async function loadDocument(docId, { isCurrent = () => true, signal, notify = true, sign = false } = {}) {
    // Beim Laden der Seite (ein Link auf ein Dokument) gibt es die Reiter noch nicht.
    if (!window.myaiTabs && document.readyState !== 'complete') {
      await new Promise(resolve => {
        document.addEventListener('DOMContentLoaded', resolve, { once: true });
        window.addEventListener('load', resolve, { once: true });
      });
    }
    if (!isCurrent()) return;
    const request = ++_tabRequest;
    const current = () => request === _tabRequest && isCurrent();
    const cached = docs.get(docId);
    if (cached) {
      if (activeDocId === docId) saveCurrentToMap();
      if (cached.content === cached.savedContent) cached.keptContent = cached.savedContent;
      _showStoredDocument(cached, { sign });
      if (notify) window.myaiTabs?.openDocument?.(docId, cached.title || 'Ohne Titel');
      if (!_isMyaiTextDoc(cached) || _textDocumentNeedsSave(docId, cached)) return;
    }
    const opened = cached && { revision: cached.revision, title: cached.title, language: cached.language || 'markdown' };
    try {
      const res = await fetch(`${API_BASE}/api/document/${encodeURIComponent(docId)}`, { signal });
      if (!res.ok) throw new Error(res.status === 404 ? 'not-found' : `HTTP ${res.status}`);
      const doc = await res.json();
      if (!current()) return;
      if (cached) {
        if (!isOpen || activeDocId !== docId || _diffModeActive || docs.get(docId) !== cached || cached.revision !== opened.revision
            || doc.revision === opened.revision) return;
        saveCurrentToMap();
        if (_textDocumentNeedsSave(docId, cached) || cached.title !== opened.title || cached.language !== opened.language) return;
      }
      addDocToTabs(doc, doc.session_id);
      if (cached) {
        docs.get(docId)._markdownPreviewActive = cached._markdownPreviewActive;
        populateEditor(doc);
        switchToDoc(docId);
        _richEditor?.load();
      } else {
        _showStoredDocument(docs.get(docId), { sign });
      }
      if (!cached && notify) window.myaiTabs?.openDocument?.(docId, doc.title || 'Ohne Titel');
      else window.myaiTabs?.renameDocument?.(docId, doc.title || 'Ohne Titel');
    } catch (error) {
      if (error.name === 'AbortError' || !current()) return;
      console.error('Failed to load document:', error);
      uiModule?.showError(error.message === 'not-found'
        ? 'Dieses Dokument gibt es nicht mehr.' : 'Das Dokument konnte nicht geöffnet werden.');
      if (error.message === 'not-found') window.myaiTabs?.closeDocument?.(docId);
    }
  }

  export function showTabDocument(docId) {
    if ((isOpen && activeDocId === docId) || _activeDraft?.id === docId || _activePdf?.dataset.documentId === docId) return;
    const draft = _drafts.get(docId);
    if (draft) {
      ++_tabRequest;
      _showDraft(draft);
      return;
    }
    // Bis es geladen ist, steht unter seinem Reiter kein anderes Dokument.
    if (!docs.has(docId)) hideTabEditor();
    return loadDocument(docId, { notify: false });
  }

  export function hideTabEditor() {
    ++_tabRequest;
    _hidePdfTab();
    _removeTextEditor();
  }

  function _forgetPdfTab(docId) {
    const pdf = _pdfTabs.get(docId);
    if (!pdf) return;
    if (_activePdf === pdf.host) _hidePdfTab();
    pdf.controls?.discard();
    pdf.host.remove();
    _pdfTabs.delete(docId);
    window.dispatchEvent(new CustomEvent('myai:pdf-closed', { detail: { id: docId } }));
  }

  export async function releaseTabDocument(docId) {
    const pdf = _pdfTabs.get(docId);
    if (pdf?.controls && !await pdf.controls.leave()) return false;
    _forgetPdfTab(docId);

    const draft = _drafts.get(docId);
    if (draft) {
      _captureDraft(draft);
      draft.closing = true;
      if (draft.content.trim() && !await _storeNewDocument(draft)) {
        draft.closing = false;
        return false;
      }
      if (_activeDraft === draft) _activeDraft = null;
      _drafts.delete(docId);
    }

    const doc = docs.get(docId);
    if (doc && !doc.isPdf) {
      if (activeDocId === docId) {
        const field = document.activeElement;
        if (field?.closest('#doc-editor-pane')) field.blur();
        saveCurrentToMap();
      }
      if (_textDocumentNeedsSave(docId, doc) && !await _flushTextDocument(docId)) return false;
    }
    return true;
  }

  export function forgetTabDocument(docId) {
    if (activeDocId === docId) {
      activeDocId = null;
      _removeTextEditor();
    }
    _forgetPdfTab(docId);
    docs.delete(docId);
    _syncDocIndicator();
    window.myaiTabs?.closeDocument?.(docId);
  }

  // „Mit anderem Dokument vergleichen“: die offene Fassung gegen ein Dokument desselben Vorhabens, im
  // Vergleichsmodus (alt: das andere, neu: dieses). Kopien und Namensvettern stehen oben.
  async function compareWithDocument(docId, anchor) {
    const projectKey = docs.get(docId)?.projectId || 'none';
    let others;
    try {
      const res = await fetch(`${API_BASE}/api/documents/library?${new URLSearchParams({ project: projectKey, limit: '50' })}`,
        { credentials: 'same-origin', cache: 'no-store' });
      if (!res.ok) throw new Error('Failed');
      others = ((await res.json()).documents || []).filter(item => item.id !== docId && item.language !== 'pdf');
    } catch {
      uiModule?.showError('Die Dokumente ließen sich nicht laden.');
      return;
    }
    if (!others.length) {
      uiModule?.showToast('Kein anderes Dokument in diesem Vorhaben');
      return;
    }
    const root = t => String(t || '').replace(/\s*\(\d+\)$/, '');
    const own = root(docs.get(docId)?.title);
    others.sort((a, b) => Number(root(b.title) === own) - Number(root(a.title) === own)
      || String(a.title || '').localeCompare(String(b.title || ''), 'de'));
    choiceMenu(anchor, others.map(item => ({ label: item.title || 'Ohne Titel', run: () => void compareAgainst(docId, item) })),
      { title: 'Mit welchem Dokument vergleichen?' });
  }

  async function compareAgainst(docId, other) {
    const ta = document.getElementById('doc-editor-textarea');
    if (activeDocId !== docId || !ta) return;
    try {
      const alt = await ladeDokumentText(API_BASE, other.id);
      if (activeDocId !== docId) return;
      showCompareView(alt, { title: docs.get(docId)?.title || 'Ohne Titel', text: ta.value });
    } catch {
      uiModule?.showError('Das andere Dokument ließ sich nicht laden.');
    }
  }

  // Nur zum Lesen: beide Titel, die Unterschiede und „Schließen“. Keine Übernehmen- oder Verwerfen-Knöpfe, nichts
  // wird gespeichert; der Text im Editor bleibt, wie er ist.
  function showCompareView(alt, neu) {
    document.getElementById('doc-compare')?.remove();
    const wrap = document.getElementById('doc-editor-wrap');
    if (!wrap) return;
    const panel = document.createElement('div');
    panel.id = 'doc-compare';
    const bar = document.createElement('div');
    bar.className = 'diff-toolbar';
    const head = document.createElement('span');
    head.className = 'diff-toolbar-status';
    head.textContent = `Vergleich: „${neu.title}“ gegenüber „${alt.title}“`;
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'diff-toolbar-btn';
    close.textContent = 'Schließen';
    close.addEventListener('click', () => panel.remove());
    bar.append(head, close);
    panel.append(bar);

    const body = document.createElement('pre');
    body.className = 'diff-pre';
    body.style.maxHeight = '40vh';
    body.style.overflow = 'auto';
    const blocks = vergleichsBloecke(computeLineDiff(alt.text, neu.text));
    if (!blocks.length) {
      body.textContent = 'Die Dokumente sind gleich.';
    }
    const zeile = (klasse, text) => {
      const span = document.createElement('span');
      span.className = klasse;
      span.textContent = text || ' ';
      return span;
    };
    for (const block of blocks) {
      const altLabel = document.createElement('span');
      altLabel.className = 'diff-hunk';
      altLabel.textContent = `Nur in „${alt.title}“:`;
      body.append(altLabel, ...block.alt.map(text => zeile('diff-del', text)));
      const neuLabel = document.createElement('span');
      neuLabel.className = 'diff-hunk';
      neuLabel.textContent = `Nur in „${neu.title}“:`;
      body.append(neuLabel, ...block.neu.map(text => zeile('diff-add', text)));
    }
    panel.append(body);
    wrap.parentNode.insertBefore(panel, wrap);
  }

  // „Herunterladen“ über dem Text: erst sichern, dann dieselbe Auswahl (PDF, Word …) wie im Menü.
  async function _downloadActive(anchor) {
    const docId = activeDocId;
    const cached = docs.get(docId);
    if (!cached) return;
    saveCurrentToMap();
    if (_textDocumentNeedsSave(docId, cached) && !await _flushTextDocument(docId)) {
      uiModule?.showError('Speichere zuerst deine Änderungen.');
      return;
    }
    void downloadDocument({ ...cached, session_id: cached.sessionId }, anchor);
  }

  export function documentTabMenu(docId, anchor) {
    const draft = _drafts.get(docId);
    if (draft) {
      choiceMenu(anchor, [{ label: 'Schließen', run: () => window.myaiTabs?.closeDocument?.(docId) }]);
      return;
    }
    const cached = docs.get(docId);
    if (!cached) return;
    const extra = [];
    if (activeDocId === docId && !cached.isPdf) {
      extra.push({ label: 'Frühere Fassungen', icon: 'history', action: toggleVersionHistory });
      if (_canKeepVersion()) extra.push({ label: 'Fassung merken', icon: 'keep', action: _keepVersion });
      extra.push({ label: 'Mit anderem Dokument vergleichen', icon: 'compare', action: () => compareWithDocument(docId, anchor) });
    }
    showDocumentActions({ ...cached, session_id: cached.sessionId }, anchor, {
      extra,
      prepare: async () => {
        if (cached.isPdf) return cached;
        if (activeDocId === docId) saveCurrentToMap();
        if (_textDocumentNeedsSave(docId, cached) && !await _flushTextDocument(docId)) {
          uiModule?.showError('Speichere zuerst deine Änderungen.');
          return null;
        }
        return { ...cached, session_id: cached.sessionId };
      },
    });
  }

  // Deep-link: #document-<id> opens that document on load / URL-bar nav.
  // Clicks on in-chat document anchors are handled separately (they call
  // preventDefault, so they don't change the hash); this covers refresh
  // and pasted/typed document URLs, which previously did nothing.
  // Paket 15 Weg C: #ansicht-<Vorhaben>-<acht Ziffern> (the source line of a text put into a document) opens that kept
  // view's tab, in the person's own Vorhaben only (openViewLink); nothing else is read from such an address. The
  // address is cleared again so that the same link works a second time.
  function _maybeOpenDocFromHash() {
    const hash = window.location.hash || '';
    const m = hash.match(/^#document-(.+)$/);
    if (m) loadDocument(m[1]);
    else if (parseViewLink(hash)) {
      window.history.replaceState(null, '', window.location.pathname + window.location.search);
      void openViewLink(hash);
    }
  }

  // The source line in a document (editor or reading view) is a link; a tap opens the view instead of moving the caret.
  function _viewLinkClick(event) {
    const href = event.target.closest?.('a[href^="#ansicht-"]')?.getAttribute('href');
    if (!parseViewLink(href)) return;
    event.preventDefault();
    void openViewLink(href);
  }

  /** Load all documents for a session into tabs */
  export async function loadSessionDocs(sessionId, opts = {}) {
    _lastSessionId = sessionId;
    const restoreMode = !!opts.restoreMode;
    const shouldRestoreOpen = localStorage.getItem(_docOpenKey(sessionId)) === '1';
    // The workspace owns open tabs. Loading a chat must not change its visible document.
    if (window.myaiTabs?.openDocument && !opts.forceOpen) return;

    // Show loading state while fetching
    if (isOpen) _showLoadingOverlay();

    try {
      const res = await fetch(`${API_BASE}/api/documents/${sessionId}`);
      const allDocs = await res.json();
      _hideLoadingOverlay();
      // Only load active docs; a PDF has its own view and no tab here
      const activeDocs = allDocs.filter(d => d.is_active);
      if (activeDocs.length === 0) {
        // Noch keins: ein leeres Dokument mit eigenem Reiter; gespeichert wird es, sobald Text darin steht.
        if (!restoreMode || shouldRestoreOpen) _startNewDocument(sessionId);
        return;
      }
      for (const doc of activeDocs) {
        if (!docs.has(doc.id)) {
          addDocToTabs(doc, sessionId);
        }
      }
      _syncDocIndicator();
      // Switch to the most recently active one (or first)
      const target = activeDocs[0];
      if (restoreMode && !shouldRestoreOpen) {
        // Coming back to a chat with documents does not steal half the screen;
        // the editor reopens only when this session left it open.
        if (isOpen) {
          activeDocId = target.id;
          try { switchToDoc(target.id); } catch (e) { console.error('Switching to the restored doc failed:', e); }
          closePanel();
        }
        return;
      }
      _markDocVisibleState(sessionId, 'open');
      if (!isOpen) openPanel();
      _showStoredDocument(docs.get(target.id));
      window.myaiTabs?.openDocument?.(target.id, target.title || 'Ohne Titel');
    } catch (e) {
      _hideLoadingOverlay();
      console.error('Failed to load session documents:', e);
      // Open empty panel on error too
      if (!isOpen) openPanel();
      showEmptyState();
    }
  }

  // Documents the old Odysseus mail draft saved with language 'email' have no
  // entry in the language list any more. They are shown (and handled) like
  // "Text"; the stored value stays untouched until the person picks a language.
  const _LEGACY_TEXT_LANGUAGES = new Set(['email']);
  function _displayLanguage(language) {
    return _LEGACY_TEXT_LANGUAGES.has(String(language || '').toLowerCase()) ? 'markdown' : (language || '');
  }

  /** Add a document to the tabs map */
  function addDocToTabs(doc, sessionId) {
    const revision = String(doc.revision || '');
    const serverContent = doc.current_content ?? doc.content ?? '';
    if (revision) _documentSaveRevisions.set(doc.id, revision);
    else _documentSaveRevisions.delete(doc.id);
    docs.set(doc.id, {
      id: doc.id,
      title: doc.title || '',
      language: _displayLanguage(doc.language),
      content: serverContent,
      savedContent: revision ? serverContent : null,
      keptContent: serverContent,
      version: doc.version_count || 1,
      revision,
      sessionId: sessionId || doc.session_id,
      archived: !!doc.archived,
      isPdf: _isPdfDoc(doc),
      userSetLanguage: !!doc.language,
      projectId: doc.project_id || '',
      _skipLocalDraftOnce: !!doc._skipLocalDraftOnce,
      // Provenance for the "Send signed reply" flow
    });
  }

  /** Populate the editor with document data (used internally) */
  function populateEditor(doc) {
    const titleInput = document.getElementById('doc-title-input');
    const textarea = document.getElementById('doc-editor-textarea');
    const langSelect = document.getElementById('doc-language-select');
    const badge = document.getElementById('doc-version-badge');

    if (titleInput) titleInput.value = doc.title || '';
    if (textarea) textarea.value = doc.current_content || doc.content || '';
    if (langSelect) langSelect.value = _displayLanguage(doc.language) || 'markdown';
    if (badge) { const _v = doc.version_count || doc.version || 1; badge.textContent = `v${_v}`; badge.style.display = _v > 1 ? '' : 'none'; }
    { const _v = doc.version_count || doc.version || 1; const _dbtn = document.getElementById('doc-diff-toggle-btn'); if (_dbtn) _dbtn.style.display = _v > 1 ? '' : 'none'; }
    syncHighlighting();
  }

  /** Post-process hljs markdown output: colorize [brackets] and heading # markers */
  function _postProcessMarkdown(codeEl) {
    const walker = document.createTreeWalker(codeEl, NodeFilter.SHOW_TEXT);
    const textNodes = [];
    while (walker.nextNode()) textNodes.push(walker.currentNode);
    for (const node of textNodes) {
      const text = node.textContent;
      // Skip nodes already inside hljs spans (like [link text] which is .hljs-string)
      if (node.parentElement !== codeEl && node.parentElement.className &&
          /hljs-(string|link|code|section)/.test(node.parentElement.className)) continue;
      // Match standalone [bracketed text] not followed by (url)
      if (/\[[^\]]+\](?!\()/.test(text)) {
        const frag = document.createDocumentFragment();
        let last = 0;
        const re = /\[([^\]]+)\](?!\()/g;
        let m;
        while ((m = re.exec(text)) !== null) {
          if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)));
          const span = document.createElement('span');
          span.className = 'md-bracket';
          span.textContent = m[0];
          frag.appendChild(span);
          last = re.lastIndex;
        }
        if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
        if (last > 0) node.parentNode.replaceChild(frag, node);
      }
    }
    // Colorize heading # markers inside .hljs-section spans
    codeEl.querySelectorAll('.hljs-section').forEach(span => {
      const text = span.textContent;
      const hashMatch = text.match(/^(#{1,6})\s/);
      if (hashMatch) {
        const marker = document.createElement('span');
        marker.className = 'md-heading-marker';
        marker.textContent = hashMatch[1] + ' ';
        span.textContent = text.slice(hashMatch[0].length);
        span.prepend(marker);
      }
    });
  }

  // Find-result rectangles drawn ON TOP of the textarea — bypasses
  // the syntax-highlight overlay entirely so visibility works in
  // markdown, email, and any other mode regardless of single-layer-
  // rendering quirks. Same mirror-measurement approach as pinned
  // selections so wrap matches the textarea exactly.
  //
  // `matches` is an array of [start, end] offsets; `currentIdx` is
  // the focused one (gets brighter accent). Pass empty matches to
  // clear all rects.
  function renderFindRects(matches, currentIdx) {
    const wrap = document.getElementById('doc-editor-wrap');
    if (!wrap) return;
    wrap.querySelectorAll('.doc-find-rect').forEach(el => el.remove());
    if (!matches || matches.length === 0) return;
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea) return;
    const text = textarea.value;
    const style = getComputedStyle(textarea);
    const paddingTop = parseFloat(style.paddingTop) || 10;
    const paddingLeft = parseFloat(style.paddingLeft) || 48;
    const lineHeight = parseFloat(style.lineHeight) || (parseFloat(style.fontSize) * 1.45);

    let mirror = document.getElementById('doc-find-rect-mirror');
    if (!mirror) {
      mirror = document.createElement('div');
      mirror.id = 'doc-find-rect-mirror';
      mirror.style.cssText = 'position:absolute;top:0;left:0;right:0;visibility:hidden;pointer-events:none;' +
        'white-space:pre-wrap;word-wrap:break-word;overflow-wrap:break-word;overflow:hidden;box-sizing:border-box;';
      wrap.appendChild(mirror);
    }
    mirror.style.font = style.font;
    mirror.style.padding = style.padding;
    mirror.style.borderWidth = style.borderWidth;
    mirror.style.borderStyle = 'solid';
    mirror.style.borderColor = 'transparent';
    mirror.style.width = textarea.clientWidth + 'px';
    mirror.style.tabSize = style.tabSize;
    mirror.style.letterSpacing = style.letterSpacing;
    mirror.style.wordSpacing = style.wordSpacing;
    mirror.style.textIndent = style.textIndent;

    const scrollTop = textarea.scrollTop;
    for (let i = 0; i < matches.length; i++) {
      const [s, e] = matches[i];
      // Line-band style: highlight the FULL visual row containing the
      // match. Cheap, always-visible, doesn't need character-precise
      // mirror measurement that varies across email/markdown/code modes.
      mirror.textContent = text.substring(0, s);
      const startTop = mirror.scrollHeight - paddingTop;
      // Find the wrap-row's end by measuring with one extra char beyond
      // the match end and stepping back to the last whitespace boundary.
      mirror.textContent = text.substring(0, e);
      const endHeight = mirror.scrollHeight - paddingTop;
      mirror.textContent = '';

      const top = paddingTop + startTop - scrollTop;
      const height = Math.max(endHeight - startTop, lineHeight);
      const rect = document.createElement('div');
      rect.className = 'doc-find-rect' + (i === currentIdx ? ' current' : '');
      rect.style.cssText =
        `position:absolute;left:${paddingLeft}px;right:8px;` +
        `top:${top}px;height:${height}px;` +
        `pointer-events:none;z-index:6;border-radius:var(--radius-s);`;
      wrap.appendChild(rect);
    }
  }

  /** Wrap find-matches in the syntax-highlighted overlay with <mark> spans.
   * Walks text nodes so existing hljs spans are preserved. Matches that cross
   * syntax tokens are skipped (rare for user searches). */
  function applyFindMarks(codeEl) {
    if (!codeEl) return;
    // Remove prior find marks (unwrap)
    codeEl.querySelectorAll('mark.doc-find-mark').forEach(m => {
      const parent = m.parentNode;
      while (m.firstChild) parent.insertBefore(m.firstChild, m);
      parent.removeChild(m);
      parent.normalize();
    });
    const q = codeEl.dataset.findQuery || '';
    if (!q) return;
    const currentIdx = parseInt(codeEl.dataset.findCurrent || '-1', 10);
    const lq = q.toLowerCase();
    let occurrence = 0;
    const walker = document.createTreeWalker(codeEl, NodeFilter.SHOW_TEXT, null);
    const nodes = [];
    let n;
    while ((n = walker.nextNode())) nodes.push(n);
    for (const node of nodes) {
      const val = node.nodeValue || '';
      const lv = val.toLowerCase();
      if (!lv.includes(lq)) continue;
      const frag = document.createDocumentFragment();
      let i = 0;
      while (i < val.length) {
        const hit = lv.indexOf(lq, i);
        if (hit < 0) { frag.appendChild(document.createTextNode(val.slice(i))); break; }
        if (hit > i) frag.appendChild(document.createTextNode(val.slice(i, hit)));
        const mark = document.createElement('mark');
        mark.className = 'doc-find-mark' + (occurrence === currentIdx ? ' current' : '');
        mark.textContent = val.slice(hit, hit + q.length);
        frag.appendChild(mark);
        occurrence++;
        i = hit + q.length;
      }
      node.parentNode.replaceChild(frag, node);
    }
  }

  /** Sync highlighted overlay with textarea content */
  function syncHighlighting() {
    const textarea = document.getElementById('doc-editor-textarea');
    const codeEl = document.getElementById('doc-editor-code');
    const pre = document.getElementById('doc-editor-highlight');
    if (!textarea || !codeEl) return;

    // Don't overwrite inline diff markers
    if (codeEl.dataset.hasDiff) return;

    const text = textarea.value;
    // Trailing newline prevents scroll mismatch on last line
    codeEl.textContent = text + '\n';

    const lang = document.getElementById('doc-language-select')?.value;
    // hljs has no 'svg' grammar — highlight it as xml (the dropdown value stays
    // 'svg' so the preview/run routing still treats it as renderable markup).
    const _hlLang = lang === 'svg' ? 'xml' : lang;
    codeEl.className = _hlLang ? `language-${_hlLang}` : '';
    if (window.hljs && _hlLang) {
      codeEl.removeAttribute('data-highlighted');
      window.hljs.highlightElement(codeEl);
    }
    // Markdown post-processing: colorize standalone [brackets] and heading markers
    if (lang === 'markdown') {
      _postProcessMarkdown(codeEl);
    }

    // Reapply find highlights after hljs rewrote the DOM
    if (codeEl.dataset.findQuery) applyFindMarks(codeEl);

    // Keep scroll in sync
    if (pre) {
      codeEl.style.minHeight = textarea.scrollHeight + 'px';
      pre.scrollTop = textarea.scrollTop;
      pre.scrollLeft = textarea.scrollLeft;
    }

    // Update line numbers
    updateLineNumbers(text);
  }

  /** Update the line number gutter */
  let _lineNumberResizeObserver = null;
  let _lineNumberObservedTextarea = null;
  let _lineNumberResizeRaf = null;

  function _lineNumberContentEl(gutter) {
    let inner = gutter.querySelector('.doc-line-number-content');
    if (!inner) {
      inner = document.createElement('div');
      inner.className = 'doc-line-number-content';
      gutter.textContent = '';
      gutter.appendChild(inner);
    }
    return inner;
  }

  function _lineNumberStyleSignature(style) {
    return [
      style.fontFamily,
      style.fontSize,
      style.fontWeight,
      style.fontStyle,
      style.lineHeight,
      style.letterSpacing,
      style.tabSize,
      style.fontFeatureSettings,
      style.fontVariantLigatures,
      style.fontKerning,
    ].join('|');
  }

  function _textareaTextWidth(textarea, style) {
    const paddingLeft = parseFloat(style.paddingLeft) || 0;
    const paddingRight = parseFloat(style.paddingRight) || 0;
    return Math.max(0, textarea.clientWidth - paddingLeft - paddingRight);
  }

  function _lineHeightPx(style) {
    const parsed = parseFloat(style.lineHeight);
    if (Number.isFinite(parsed) && parsed > 0) return parsed;
    const fontSize = parseFloat(style.fontSize) || 11;
    return fontSize * 1.45;
  }

  function _lineNumberMeasureEl(textarea) {
    const wrap = document.getElementById('doc-editor-wrap') || textarea.parentElement || document.body;
    let probe = wrap.querySelector('.doc-line-number-measure');
    if (!probe) {
      probe = document.createElement('textarea');
      probe.className = 'doc-line-number-measure';
      probe.setAttribute('aria-hidden', 'true');
      probe.tabIndex = -1;
      probe.readOnly = true;
      probe.wrap = 'soft';
      wrap.appendChild(probe);
    }
    return probe;
  }

  function _syncLineNumberMeasureStyle(probe, style, textWidth) {
    probe.style.width = textWidth + 'px';
    probe.style.fontFamily = style.fontFamily;
    probe.style.fontSize = style.fontSize;
    probe.style.fontWeight = style.fontWeight;
    probe.style.fontStyle = style.fontStyle;
    probe.style.lineHeight = style.lineHeight;
    probe.style.letterSpacing = style.letterSpacing;
    probe.style.tabSize = style.tabSize;
    probe.style.fontFeatureSettings = style.fontFeatureSettings;
    probe.style.fontVariantLigatures = style.fontVariantLigatures;
    probe.style.fontKerning = style.fontKerning;
    probe.style.textRendering = style.textRendering;
    probe.style.whiteSpace = style.whiteSpace;
    probe.style.wordWrap = style.wordWrap;
    probe.style.overflowWrap = style.overflowWrap;
  }

  function _measureLineNumberHeights(textarea, lines, textWidth, style) {
    const probe = _lineNumberMeasureEl(textarea);
    _syncLineNumberMeasureStyle(probe, style, textWidth);
    const lineHeight = _lineHeightPx(style);
    return lines.map(line => {
      probe.value = line || ' ';
      const visualRows = Math.max(1, Math.round(probe.scrollHeight / lineHeight));
      return visualRows * lineHeight;
    });
  }

  function _renderLineNumberRows(inner, heights) {
    const frag = document.createDocumentFragment();
    for (let i = 0; i < heights.length; i++) {
      const row = document.createElement('div');
      row.className = 'doc-line-number-row';
      row.style.height = `${heights[i]}px`;

      const label = document.createElement('span');
      label.className = 'doc-line-number-label';
      label.textContent = String(i + 1);
      row.appendChild(label);
      frag.appendChild(row);
    }
    inner.textContent = '';
    inner.appendChild(frag);
  }

  function _scheduleLineNumberRerender() {
    if (_lineNumberResizeRaf) return;
    const run = () => {
      _lineNumberResizeRaf = null;
      const textarea = document.getElementById('doc-editor-textarea');
      if (textarea) updateLineNumbers(textarea.value, true);
    };
    if (typeof requestAnimationFrame === 'function') {
      _lineNumberResizeRaf = requestAnimationFrame(run);
    } else {
      run();
    }
  }

  function _ensureLineNumberResizeObserver(textarea) {
    if (typeof ResizeObserver === 'undefined') return;
    if (!_lineNumberResizeObserver) {
      _lineNumberResizeObserver = new ResizeObserver(_scheduleLineNumberRerender);
    }
    if (_lineNumberObservedTextarea === textarea) return;
    if (_lineNumberObservedTextarea) {
      _lineNumberResizeObserver.unobserve(_lineNumberObservedTextarea);
    }
    _lineNumberObservedTextarea = textarea;
    _lineNumberResizeObserver.observe(textarea);
  }

  if (typeof window !== 'undefined') {
    window.addEventListener('resize', _scheduleLineNumberRerender);
  }

  function updateLineNumbers(text, force = false) {
    const textarea = document.getElementById('doc-editor-textarea');
    const gutter = document.getElementById('doc-line-numbers');
    if (!textarea || !gutter) return;

    const value = text || '';
    const lines = value.split('\n');
    const inner = _lineNumberContentEl(gutter);
    const style = getComputedStyle(textarea);
    const textWidth = _textareaTextWidth(textarea, style);
    const styleSig = _lineNumberStyleSignature(style);

    _ensureLineNumberResizeObserver(textarea);
    if (
      !force &&
      inner._lineNumberText === value &&
      inner._lineNumberWidth === textWidth &&
      inner._lineNumberStyleSig === styleSig
    ) {
      syncGutterScroll();
      return;
    }

    const heights = _measureLineNumberHeights(textarea, lines, textWidth, style);
    _renderLineNumberRows(inner, heights);
    inner._lineNumberText = value;
    inner._lineNumberWidth = textWidth;
    inner._lineNumberStyleSig = styleSig;
    syncGutterScroll();
  }

  /** Sync line number gutter scroll with textarea */
  function syncGutterScroll() {
    const textarea = document.getElementById('doc-editor-textarea');
    const gutter = document.getElementById('doc-line-numbers');
    if (textarea && gutter) {
      _lineNumberContentEl(gutter).style.transform = `translateY(${-textarea.scrollTop}px)`;
    }
  }

  /** Attempt language auto-detection using hljs.highlightAuto() */
  /** Quick heuristic check for markdown before falling back to hljs */
  function _looksLikeMarkdown(text) {
    const lines = text.slice(0, 2000).split('\n');
    let score = 0;
    for (const line of lines) {
      if (/^#{1,6}\s/.test(line)) score += 3;         // headings
      else if (/^\s*[-*+]\s/.test(line)) score += 1;  // list items
      else if (/^\s*\d+\.\s/.test(line)) score += 1;  // ordered list
      else if (/^\s*>/.test(line)) score += 1;         // blockquote
      else if (/\[.+\]\(.+\)/.test(line)) score += 2; // links
      else if (/^```/.test(line)) score += 2;          // fenced code
      else if (/\*\*.+\*\*/.test(line)) score += 1;   // bold
      else if (/^---\s*$/.test(line)) score += 1;      // horizontal rule
    }
    return score >= 3;
  }

  function attemptAutoDetect() {
    if (!window.hljs || !activeDocId) return;
    const doc = docs.get(activeDocId);
    if (!doc || doc.userSetLanguage) return;

    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea) return;

    const text = textarea.value;
    if (text.length < AUTO_DETECT_MIN_CHARS) return;

    // SVG heuristic — a standalone <svg> root (optionally after an XML decl /
    // doctype). hljs would tag this generic "xml"; we want it labeled svg so it
    // routes to the preview iframe with a correct type.
    if (/^\s*(<\?xml[^>]*>\s*)?(<!doctype[^>]*>\s*)?<svg[\s>]/i.test(text)) {
      const langSelect = document.getElementById('doc-language-select');
      if (langSelect && langSelect.value !== 'svg') {
        langSelect.value = 'svg';
        doc.language = 'svg';
        updateLanguage();
        syncHighlighting();
        _syncHeaderActions();
      }
      return;
    }

    // Markdown heuristic first — hljs often fails to detect it
    if (_looksLikeMarkdown(text)) {
      const langSelect = document.getElementById('doc-language-select');
      if (langSelect && langSelect.value !== 'markdown') {
        langSelect.value = 'markdown';
        doc.language = 'markdown';
        updateLanguage();
        syncHighlighting();
        _syncHeaderActions();
        const mdToolbar = document.getElementById('doc-md-toolbar');
        if (mdToolbar) { mdToolbar.style.display = ''; if (mdToolbar._syncOverflow) requestAnimationFrame(mdToolbar._syncOverflow); }
      }
      return;
    }

    // MyAI: a text never turns into program code by guessing; the language
    // picker stays available for that.
    return;





  }

  // ---- Selection-based AI editing ----

  // Tracked selection state — when set, the next chat message auto-includes this context
  let _selections = [];  // [{ text, startLine, endLine, start, end }, ...]

  // Pinned-selection overlays are positioned in pixel coords measured
  // against the textarea's current size. When the window shrinks (or
  // the sidebar collapses, or the panel resizes), the text wraps to
  // more rows but the overlay rectangles stay where they were —
  // visibly drifting off the real highlighted text. Re-render on any
  // size change so the overlays follow the new wrap. Debounced via
  // rAF to coalesce the rapid-fire ResizeObserver pulses during a
  // drag-resize.
  let _selResizeScheduled = false;
  function _scheduleSelRerender() {
    if (_selResizeScheduled || _selections.length === 0) return;
    _selResizeScheduled = true;
    requestAnimationFrame(() => {
      _selResizeScheduled = false;
      try { renderAllSelectionHighlights(); } catch (_) {}
    });
  }
  if (typeof window !== 'undefined') {
    window.addEventListener('resize', _scheduleSelRerender);
  }
  // Observe the textarea itself so internal layout changes (sidebar
  // collapse, panel snap, mobile keyboard show/hide) also trigger a
  // re-render. The observer attaches lazily on first selection so we
  // don't churn before the editor mounts.
  let _selResizeObserver = null;
  function _ensureSelResizeObserver() {
    if (_selResizeObserver || typeof ResizeObserver === 'undefined') return;
    const ta = document.getElementById('doc-editor-textarea');
    if (!ta) return;
    _selResizeObserver = new ResizeObserver(_scheduleSelRerender);
    _selResizeObserver.observe(ta);
  }

  /** Update selection tracking, show badge + persistent highlight.
   *  Each new selection is added (pinned). Click without selecting to clear all. */
  function updateSelectionState() {
    // The mirror measurement below uses the textarea's live computed metrics,
    // so pinned selections remain valid with wrapped lines, larger font sizes,
    // mobile widths, and non-fullscreen panes. Older code disabled selection
    // whenever wrapping was detected; increasing the document font made that
    // path fire constantly, so selecting text appeared to stop working.
    _ensureSelResizeObserver();
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea) return;

    const start = textarea.selectionStart;
    const end = textarea.selectionEnd;

    if (start === end) {
      // Simple click — don't clear, user might be clicking into chat
      return;
    }

    const text = textarea.value;
    const selectedText = text.substring(start, end);
    const startLine = text.substring(0, start).split('\n').length;
    const endLine = text.substring(0, end).split('\n').length;

    // Check for overlap with existing selection — replace if overlapping
    const overlapIdx = _selections.findIndex(s =>
      (start >= s.start && start <= s.end) || (end >= s.start && end <= s.end) ||
      (start <= s.start && end >= s.end)
    );
    const entry = { text: selectedText, startLine, endLine, start, end };
    if (overlapIdx >= 0) {
      _selections[overlapIdx] = entry;
    } else {
      _selections.push(entry);
    }

    showSelectionBadge();
    renderAllSelectionHighlights();
  }

  /** Show a selection indicator badge with count + clear button */
  function showSelectionBadge() {
    let badge = document.getElementById('doc-selection-badge');
    if (!badge) {
      badge = document.createElement('span');
      badge.id = 'doc-selection-badge';
      badge.className = 'doc-selection-badge';
      badge.title = 'Markierte Stellen – schreib im Chat, was sich ändern soll';
      // Sits directly under the formatting toolbar so it reads as part
      // of the toolbar row, not buried in the page header. Falls back
      // to the editor header if the toolbar isn't on screen.
      const toolbar = document.getElementById('doc-md-toolbar');
      if (toolbar && toolbar.parentNode) {
        toolbar.insertAdjacentElement('afterend', badge);
      } else {
        const header = document.querySelector('.doc-editor-header');
        if (header) header.insertBefore(badge, header.firstChild);
      }
    }
    if (_selections.length === 0) {
      badge.style.display = 'none';
      return;
    }
    const labels = _selections.map(s =>
      s.startLine === s.endLine ? `L${s.startLine}` : `L${s.startLine}-${s.endLine}`
    );
    const label = _selections.length === 1
      ? `${labels[0]} selected`
      : `${_selections.length} selections (${labels.join(', ')})`;
    badge.innerHTML = `${label}<button class="doc-selection-clear" title="Alle Markierungen aufheben">&times;</button>`;
    badge.style.display = '';
    badge.querySelector('.doc-selection-clear').addEventListener('click', (e) => {
      e.stopPropagation();
      clearSelection();
    });
  }

  /** Markdown / prose docs get character-precise highlights (like a
   *  normal browser selection but persistent). Code docs get line-based
   *  highlights — when working in code you usually operate on whole
   *  lines, and the character-based version reads as jittery against
   *  monospace alignment. */
  function _isCodeDoc() {
    const lang = (document.getElementById('doc-language-select')?.value || '').toLowerCase();
    if (!lang) return false;
    // Prose / preview types that should get character-precise highlights.
    const prose = new Set(['markdown', 'md', 'text', 'txt', 'html', 'csv']);
    return !prose.has(lang);
  }

  /** Measure the visual x,y position of a character index inside the
   *  mirror element by inserting a zero-width marker span there and
   *  reading its bounding rect. Returns {x, y} relative to the mirror's
   *  content-box origin. */
  function _measurePos(mirror, text, pos) {
    mirror.innerHTML = '';
    if (pos > 0) mirror.appendChild(document.createTextNode(text.substring(0, pos)));
    const marker = document.createElement('span');
    marker.textContent = '​';
    mirror.appendChild(marker);
    const r = marker.getBoundingClientRect();
    const m = mirror.getBoundingClientRect();
    return { x: r.left - m.left, y: r.top - m.top };
  }

  /** Render persistent highlight overlays for all selections */
  // Re-anchor pinned selections against the live textarea content. After
  // an undo or any other path that shrinks/shifts the text, captured
  // {start, end} positions can point at unrelated content (or past the
  // end of the buffer). We:
  //   1. Verify the captured text still sits at [start, end].
  //   2. If not, look for the captured text elsewhere in the doc and
  //      re-anchor. Prefers the nearest occurrence to the old position.
  //   3. If the captured text is gone entirely, drop the selection.
  //   4. Refresh derived fields (startLine/endLine) when re-anchored.
  // Cheap O(N) per selection; only runs when _selections is non-empty.
  function _validateSelections(text) {
    if (_selections.length === 0) return;
    const survivors = [];
    for (const s of _selections) {
      const captured = s.text || '';
      if (!captured) continue;
      // Fast path: still at the same offsets.
      if (text.substring(s.start, s.end) === captured) {
        survivors.push(s);
        continue;
      }
      // Re-anchor: find the captured text and pick the occurrence
      // nearest to the old start so multi-match docs don't snap to the
      // wrong one. indexOf scans are cheap for typical doc sizes.
      let best = -1, bestDist = Infinity;
      let from = 0;
      while (true) {
        const idx = text.indexOf(captured, from);
        if (idx === -1) break;
        const dist = Math.abs(idx - s.start);
        if (dist < bestDist) { best = idx; bestDist = dist; }
        from = idx + 1;
      }
      if (best === -1) continue;  // text gone entirely → drop
      const newStart = best;
      const newEnd = best + captured.length;
      survivors.push({
        ...s,
        start: newStart,
        end: newEnd,
        startLine: text.substring(0, newStart).split('\n').length,
        endLine: text.substring(0, newEnd).split('\n').length,
      });
    }
    _selections = survivors;
  }

  function renderAllSelectionHighlights() {
    const wrap = document.getElementById('doc-editor-wrap');
    if (!wrap) return;
    // Remove old overlays
    wrap.querySelectorAll('.doc-selection-overlay').forEach(el => el.remove());

    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea || _selections.length === 0) return;

    const text = textarea.value;
    // Pre-render guard: re-anchor or drop selections whose text has
    // shifted (undo, programmatic edits, etc.) so the overlays never
    // draw on the wrong region.
    _validateSelections(text);
    if (_selections.length === 0) return;
    const style = getComputedStyle(textarea);
    const paddingTop = parseFloat(style.paddingTop) || 10;
    const paddingLeft = parseFloat(style.paddingLeft) || 48;
    const lineHeight = parseFloat(style.lineHeight) || (parseFloat(style.fontSize) * 1.45);

    // Shared mirror for measurement — same box model as the textarea
    // so any measurement we take lines up 1:1 with the rendered text.
    let mirror = document.getElementById('doc-selection-mirror');
    if (!mirror) {
      mirror = document.createElement('div');
      mirror.id = 'doc-selection-mirror';
      // box-sizing:border-box is critical — without it the mirror's
      // actual box width = (width prop) + horizontal padding, which is
      // wider than the textarea's text-render area. Text wraps at a
      // different column inside the mirror, so every measured y-offset
      // drifts from where the real text sits. border-box makes
      // mirror.box = textarea.clientWidth exactly.
      mirror.style.cssText = 'position:absolute;top:0;left:0;right:0;visibility:hidden;pointer-events:none;' +
        'white-space:pre-wrap;word-wrap:break-word;overflow-wrap:break-word;overflow:hidden;box-sizing:border-box;';
      wrap.appendChild(mirror);
    }
    mirror.style.font = style.font;
    mirror.style.padding = style.padding;
    mirror.style.borderWidth = style.borderWidth;
    mirror.style.borderStyle = 'solid';
    mirror.style.borderColor = 'transparent';
    mirror.style.width = textarea.clientWidth + 'px';
    mirror.style.tabSize = style.tabSize;
    mirror.style.letterSpacing = style.letterSpacing;
    mirror.style.wordSpacing = style.wordSpacing;
    mirror.style.textIndent = style.textIndent;

    const codeDoc = _isCodeDoc();
    const scrollTop = textarea.scrollTop;

    for (const sel of _selections) {
      if (codeDoc) {
        // Line-based: span every line that contains any selected char.
        const beforeStart = text.substring(0, sel.start);
        const lastNewline = beforeStart.lastIndexOf('\n');
        const startLineBegin = lastNewline + 1;
        mirror.textContent = text.substring(0, startLineBegin);
        const startTop = mirror.scrollHeight - paddingTop;

        const afterEnd = text.indexOf('\n', sel.end);
        const endLineEnd = afterEnd === -1 ? text.length : afterEnd;
        mirror.textContent = text.substring(0, endLineEnd);
        const endBottom = mirror.scrollHeight - paddingTop;

        mirror.textContent = '';

        const top = paddingTop + startTop - scrollTop;
        const height = endBottom - startTop || lineHeight;
        const overlay = document.createElement('div');
        overlay.className = 'doc-selection-overlay';
        overlay.style.top = top + 'px';
        overlay.style.left = paddingLeft + 'px';
        overlay.style.right = '0';
        overlay.style.height = height + 'px';
        wrap.appendChild(overlay);
      } else {
        // Character-precise: measure the actual selection start/end via
        // a marker span. Render one rect for single-line selections, or
        // three rects (first partial, middle full, last partial) for
        // multi-line selections.
        const startPos = _measurePos(mirror, text, sel.start);
        const endPos = _measurePos(mirror, text, sel.end);
        mirror.innerHTML = '';

        const addRect = (top, left, width, height) => {
          const overlay = document.createElement('div');
          overlay.className = 'doc-selection-overlay';
          overlay.style.top = (paddingTop + top - scrollTop) + 'px';
          overlay.style.left = (paddingLeft + left) + 'px';
          if (width != null) overlay.style.width = width + 'px';
          else overlay.style.right = '0';
          overlay.style.height = height + 'px';
          wrap.appendChild(overlay);
        };

        if (Math.abs(endPos.y - startPos.y) < 1) {
          // Single visual line.
          addRect(startPos.y, startPos.x, endPos.x - startPos.x, lineHeight);
        } else {
          // First line: from selection start to right edge.
          addRect(startPos.y, startPos.x, null, lineHeight);
          // Middle lines (if any): full-width band between the two.
          const middleTop = startPos.y + lineHeight;
          const middleHeight = endPos.y - middleTop;
          if (middleHeight > 0) addRect(middleTop, 0, null, middleHeight);
          // Last line: from left edge to selection end.
          addRect(endPos.y, 0, endPos.x, lineHeight);
        }
      }
    }
  }

  /** Sync all selection highlight positions on scroll */
  function syncSelectionOverlay() {
    if (_selections.length === 0) return;
    renderAllSelectionHighlights();
  }

  /** Clear all selections, badge, and highlights */
  function clearSelection() {
    _selections = [];
    const badge = document.getElementById('doc-selection-badge');
    if (badge) badge.style.display = 'none';
    const wrap = document.getElementById('doc-editor-wrap');
    if (wrap) wrap.querySelectorAll('.doc-selection-overlay').forEach(el => el.remove());
  }

  // ---- Diff mode (line-level review) ----

  /** Group diff entries into chunks (contiguous change blocks) */
  function _buildDiffChunks(entries) {
    const chunks = [];
    let chunkId = 0;
    let lineIdx = 0;
    let i = 0;
    while (i < entries.length) {
      const e = entries[i];
      if (e.type === 'equal') {
        lineIdx++;
        i++;
      } else {
        // Gather contiguous non-equal entries into a chunk
        const startLine = lineIdx;
        const oldLines = [], newLines = [];
        while (i < entries.length && entries[i].type !== 'equal') {
          if (entries[i].type === 'delete') oldLines.push(entries[i].line);
          else newLines.push(entries[i].line);
          i++;
        }
        chunks.push({
          id: chunkId++,
          oldLines,
          newLines,
          startLine,
          resolved: false,
          accepted: false,
        });
        lineIdx += oldLines.length + newLines.length;
      }
    }
    return chunks;
  }

  /** Enter diff mode — show line-level diff for review */
  function enterDiffMode(oldContent, newContent) {
    if (_diffModeActive) exitDiffMode(true);

    _diffModeActive = true;
    _diffOldContent = oldContent;
    _diffNewContent = newContent;

    const entries = computeLineDiff(oldContent, newContent);
    _diffChunks = _buildDiffChunks(entries);
    _diffUnresolvedCount = _diffChunks.length;

    if (_diffChunks.length === 0) {
      _diffModeActive = false;
      if (uiModule) uiModule.showToast('Keine Änderungen');
      return;
    }

    const textarea = document.getElementById('doc-editor-textarea');
    if (textarea) textarea.readOnly = true;
    const wrap = document.getElementById('doc-editor-wrap');
    if (wrap) wrap.classList.add('diff-mode');

    _renderDiffOverlay(entries);
    _renderDiffToolbar();
    _renderDiffGutter();
    requestAnimationFrame(() => _scrollToDiffChunk(_diffChunks[0]?.id));

    // Update header button
    const diffBtn = document.getElementById('doc-diff-toggle-btn');
    if (diffBtn) diffBtn.classList.add('active');
  }

  /** Render the line-level diff into the code highlight element */
  function _renderDiffOverlay(entries) {
    const codeEl = document.getElementById('doc-editor-code');
    const gutter = document.getElementById('doc-line-numbers');
    if (!codeEl) return;

    codeEl.innerHTML = '';
    let gutterHtml = '';
    let oldNum = 0, newNum = 0;

    // Pre-assign chunk IDs to entries by walking chunks and entries together
    let chunkIdx = 0;
    let entryIdx = 0;
    const entryChunkMap = new Array(entries.length).fill(-1);
    while (entryIdx < entries.length) {
      if (entries[entryIdx].type === 'equal') {
        entryIdx++;
      } else {
        // This is the start of a change block — assign all contiguous non-equal entries to the current chunk
        const cid = chunkIdx < _diffChunks.length ? _diffChunks[chunkIdx].id : -1;
        while (entryIdx < entries.length && entries[entryIdx].type !== 'equal') {
          entryChunkMap[entryIdx] = cid;
          entryIdx++;
        }
        chunkIdx++;
      }
    }

    for (let i = 0; i < entries.length; i++) {
      const e = entries[i];
      if (e.type === 'equal') {
        oldNum++; newNum++;
        const el = document.createElement('span');
        el.className = 'diff-line-equal';
        el.textContent = e.line + '\n';
        codeEl.appendChild(el);
        gutterHtml += newNum + '\n';
      } else if (e.type === 'delete') {
        oldNum++;
        const el = document.createElement('span');
        el.className = 'diff-line-del';
        if (entryChunkMap[i] >= 0) el.dataset.chunkId = entryChunkMap[i];
        el.textContent = e.line + '\n';
        codeEl.appendChild(el);
        gutterHtml += '−\n';
      } else {
        newNum++;
        const el = document.createElement('span');
        el.className = 'diff-line-add';
        if (entryChunkMap[i] >= 0) el.dataset.chunkId = entryChunkMap[i];
        el.textContent = e.line + '\n';
        codeEl.appendChild(el);
        gutterHtml += '+\n';
      }
    }

    if (gutter) gutter.textContent = gutterHtml;
    codeEl.dataset.hasDiff = '1';

    // Sync textarea to show the combined view (old + new interleaved) for scroll sizing
    const textarea = document.getElementById('doc-editor-textarea');
    if (textarea) {
      const allLines = entries.map(e => e.line);
      textarea.value = allLines.join('\n') + '\n';
    }
  }

  /** Render the diff toolbar above the editor */
  function _renderDiffToolbar() {
    let toolbar = document.getElementById('doc-diff-toolbar');
    if (toolbar) toolbar.remove();

    toolbar = document.createElement('div');
    toolbar.id = 'doc-diff-toolbar';
    toolbar.className = 'diff-toolbar';

    const status = document.createElement('span');
    status.className = 'diff-toolbar-status';
    status.id = 'diff-toolbar-status';
    _updateDiffStatus(status);

    const acceptAll = document.createElement('button');
    acceptAll.className = 'diff-toolbar-btn diff-toolbar-btn-accept';
    acceptAll.textContent = 'Alle übernehmen';
    acceptAll.addEventListener('click', () => _resolveAllChunks(true));

    const rejectAll = document.createElement('button');
    rejectAll.className = 'diff-toolbar-btn diff-toolbar-btn-reject';
    rejectAll.textContent = 'Alle verwerfen';
    rejectAll.addEventListener('click', () => _resolveAllChunks(false));

    toolbar.appendChild(status);
    toolbar.appendChild(acceptAll);
    toolbar.appendChild(rejectAll);

    const wrap = document.getElementById('doc-editor-wrap');
    if (wrap) wrap.parentNode.insertBefore(toolbar, wrap);
  }

  /** Render per-chunk accept/reject buttons in a gutter overlay */
  function _renderDiffGutter() {
    let gutterEl = document.getElementById('doc-diff-gutter');
    if (gutterEl) gutterEl.remove();

    gutterEl = document.createElement('div');
    gutterEl.id = 'doc-diff-gutter';
    gutterEl.className = 'diff-gutter';

    const codeEl = document.getElementById('doc-editor-code');
    if (!codeEl) return;

    // Insert chunk action buttons directly next to the first changed line of each chunk
    // This way they scroll naturally with the content
    requestAnimationFrame(() => {
      for (const chunk of _diffChunks) {
        if (chunk.resolved) continue;
        const firstEl = codeEl.querySelector(`[data-chunk-id="${chunk.id}"]`);
        if (!firstEl) continue;

        const actions = document.createElement('span');
        actions.className = 'diff-chunk-actions';
        actions.dataset.chunkId = chunk.id;

        const acceptBtn = document.createElement('button');
        acceptBtn.className = 'diff-chunk-btn diff-chunk-btn-accept';
        acceptBtn.title = 'Änderung übernehmen';
        acceptBtn.innerHTML = '✓';
        acceptBtn.addEventListener('click', (e) => { e.stopPropagation(); _resolveChunk(chunk.id, true); });

        const rejectBtn = document.createElement('button');
        rejectBtn.className = 'diff-chunk-btn diff-chunk-btn-reject';
        rejectBtn.title = 'Änderung verwerfen';
        rejectBtn.innerHTML = '✗';
        rejectBtn.addEventListener('click', (e) => { e.stopPropagation(); _resolveChunk(chunk.id, false); });

        actions.appendChild(acceptBtn);
        actions.appendChild(rejectBtn);

        // Insert at the start of the first line span
        firstEl.style.position = 'relative';
        firstEl.appendChild(actions);
      }
    });
  }

  /** Update the toolbar status text */
  function _updateDiffStatus(statusEl) {
    const el = statusEl || document.getElementById('diff-toolbar-status');
    if (!el) return;
    const resolved = _diffChunks.length - _diffUnresolvedCount;
    el.textContent = `${resolved} / ${_diffChunks.length} Änderungen erledigt`;
  }

  function _scrollToDiffChunk(chunkId) {
    if (chunkId == null) return;
    const firstEl = document.querySelector(`[data-chunk-id="${chunkId}"]`);
    const highlight = document.getElementById('doc-editor-highlight');
    const textarea = document.getElementById('doc-editor-textarea');
    if (!firstEl || !highlight) return;
    const target = Math.max(0, firstEl.offsetTop - 80);
    highlight.scrollTop = target;
    if (textarea) textarea.scrollTop = target;
    const gutter = document.getElementById('doc-line-numbers');
    const lineNums = gutter && _lineNumberContentEl(gutter);
    if (lineNums) lineNums.style.transform = `translateY(${-target}px)`;
  }

  /** Resolve a single chunk */
  function _resolveChunk(chunkId, accept) {
    const chunk = _diffChunks.find(c => c.id === chunkId);
    if (!chunk || chunk.resolved) return;

    chunk.resolved = true;
    chunk.accepted = accept;
    _diffUnresolvedCount--;

    // Fade resolved lines in the overlay
    const codeEl = document.getElementById('doc-editor-code');
    if (codeEl) {
      codeEl.querySelectorAll(`[data-chunk-id="${chunkId}"]`).forEach(el => {
        el.classList.add('diff-chunk-resolved');
      });
    }

    // Remove the gutter buttons for this chunk
    const gutterActions = document.querySelector(`.diff-chunk-actions[data-chunk-id="${chunkId}"]`);
    if (gutterActions) gutterActions.remove();

    _updateDiffStatus();

    // Persist partial progress so refresh doesn't lose individually-resolved chunks
    _applyResolvedChunksToTextarea();
    saveDocument({ silent: true });

    if (_diffUnresolvedCount === 0) {
      setTimeout(() => exitDiffMode(false), 300);
    } else {
      const nextChunk = _diffChunks.find(c => !c.resolved);
      requestAnimationFrame(() => _scrollToDiffChunk(nextChunk?.id));
    }
  }

  /** Compute current content from old + resolved chunk decisions; unresolved chunks
   *  default to the original (rejected) until the user decides. Updates textarea. */
  function _applyResolvedChunksToTextarea() {
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea) return;
    const entries = computeLineDiff(_diffOldContent || '', _diffNewContent || '');
    const result = [];
    let chunkIdx = 0;
    let i = 0;
    while (i < entries.length) {
      if (entries[i].type === 'equal') {
        result.push(entries[i].line);
        i++;
      } else {
        const chunk = _diffChunks[chunkIdx++];
        const chunkOld = [], chunkNew = [];
        while (i < entries.length && entries[i].type !== 'equal') {
          if (entries[i].type === 'delete') chunkOld.push(entries[i].line);
          else chunkNew.push(entries[i].line);
          i++;
        }
        // Resolved+accepted → use new; resolved+rejected OR unresolved → keep old
        if (chunk && chunk.resolved && chunk.accepted) {
          result.push(...chunkNew);
        } else {
          result.push(...chunkOld);
        }
      }
    }
    textarea.value = result.join('\n');
  }

  /** Resolve all chunks at once */
  function _resolveAllChunks(accept) {
    for (const chunk of _diffChunks) {
      if (!chunk.resolved) {
        chunk.resolved = true;
        chunk.accepted = accept;
      }
    }
    _diffUnresolvedCount = 0;
    exitDiffMode(false);
  }

  /** Exit diff mode and apply resolved changes */
  function exitDiffMode(discard) {
    if (!_diffModeActive) return;
    _diffModeActive = false;
    const acceptedAnyDiffChunk = !discard && _diffChunks.some(chunk => chunk && chunk.resolved && chunk.accepted);

    const textarea = document.getElementById('doc-editor-textarea');
    const codeEl = document.getElementById('doc-editor-code');
    const wrap = document.getElementById('doc-editor-wrap');
    if (wrap) wrap.classList.remove('diff-mode');

    if (discard) {
      // Reject all — restore original content
      if (textarea) textarea.value = _diffOldContent || '';
    } else {
      // Build final content from resolved chunks
      const oldLines = (_diffOldContent || '').split('\n');
      const newLines = (_diffNewContent || '').split('\n');
      const entries = computeLineDiff(_diffOldContent || '', _diffNewContent || '');

      const result = [];
      let chunkIdx = 0;
      let i = 0;
      while (i < entries.length) {
        if (entries[i].type === 'equal') {
          result.push(entries[i].line);
          i++;
        } else {
          // Find the matching chunk
          const chunk = _diffChunks[chunkIdx++];
          // Skip all entries belonging to this chunk
          const chunkOld = [], chunkNew = [];
          while (i < entries.length && entries[i].type !== 'equal') {
            if (entries[i].type === 'delete') chunkOld.push(entries[i].line);
            else chunkNew.push(entries[i].line);
            i++;
          }
          if (chunk && chunk.accepted) {
            result.push(...chunkNew);
          } else {
            result.push(...chunkOld);
          }
        }
      }
      if (textarea) textarea.value = result.join('\n');
    }

    // Restore editor state
    if (textarea) textarea.readOnly = false;
    if (codeEl) delete codeEl.dataset.hasDiff;

    // Clean up toolbar and any remaining chunk action buttons
    const toolbar = document.getElementById('doc-diff-toolbar');
    if (toolbar) toolbar.remove();
    document.querySelectorAll('.diff-chunk-actions').forEach(el => el.remove());

    // Reset state
    _diffOldContent = null;
    _diffNewContent = null;
    _diffChunks = [];
    _diffUnresolvedCount = 0;

    const diffBtn = document.getElementById('doc-diff-toggle-btn');
    if (diffBtn) diffBtn.classList.remove('active');

    syncHighlighting();
    updateLineNumbers(textarea ? textarea.value : '');
    saveDocument({ silent: true });
    if (acceptedAnyDiffChunk) {
      const lang = ((docs.get(activeDocId)?.language) || document.getElementById('doc-language-select')?.value || '').toLowerCase();
      if (lang === 'markdown') {
        requestAnimationFrame(() => _setMarkdownPreviewActive(true, { remember: true }));
      }
    }
  }

  /** Run the document's code using the in-browser code runner */
  function runDocument() {
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea || !textarea.value.trim()) return;

    const code = textarea.value;
    const langSelect = document.getElementById('doc-language-select');
    const lang = (langSelect ? langSelect.value : '').toLowerCase();

    // Get or create the output panel below the editor
    let outputPanel = document.getElementById('doc-run-output');
    if (!outputPanel) {
      outputPanel = document.createElement('div');
      outputPanel.id = 'doc-run-output';
      outputPanel.className = 'doc-run-output';
      const editorWrap = document.getElementById('doc-editor-wrap');
      if (editorWrap) editorWrap.after(outputPanel);
    }
    outputPanel.style.display = 'block';
    outputPanel.innerHTML = '';

    if (_isRenderLang(lang)) {
      // HTML / SVG / XML — render inline in the sandboxed preview iframe.
      outputPanel.style.display = 'none';
      toggleHtmlPreview();
      return;
    }

    if (!codeRunnerModule) {
      outputPanel.innerHTML = '<pre class="doc-run-error">Ausführen ist gerade nicht verfügbar.</pre>';
      setTimeout(() => { if (outputPanel) outputPanel.style.display = 'none'; }, 5000);
      return;
    }

    if (lang === 'javascript' || lang === 'js') {
      codeRunnerModule.runJavaScript(code, outputPanel);
      return;
    }

    outputPanel.innerHTML = '<pre class="doc-run-error">Ausführen geht nur für JavaScript und HTML.</pre>';
    setTimeout(() => { if (outputPanel) outputPanel.style.display = 'none'; }, 5000);
  }

  /** Copy document content to clipboard */
  async function copyDocument() {
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea || !textarea.value) return;
    if (uiModule && uiModule.copyToClipboard) {
      await uiModule.copyToClipboard(textarea.value);
    } else {
      try {
        await navigator.clipboard.writeText(textarea.value);
      } catch (e) { /* ignore */ }
    }
    if (uiModule) uiModule.showToast('In die Zwischenablage kopiert');
  }

  /* ---- Per-tab context menu ---- */

  async function _keepVersion() {
    const docId = activeDocId;
    const doc = docs.get(docId);
    if (!doc) {
      void _storeNewDocument();
      return false;
    }
    saveCurrentToMap();
    const kept = doc.content;
    if (kept === (doc.keptContent ?? doc.savedContent)) {
      _syncKeepVersionButton();
      return false;
    }
    const ok = await saveDocument({ silent: false, forceVersion: true });
    if (ok && docs.get(docId) === doc) doc.keptContent = kept;
    _syncKeepVersionButton();
    return ok;
  }

  // Closing a document ends its current typing version: the next change
  // starts a new entry in the history (at most one per ten minutes otherwise).
  function _finishTypingVersion(docId, doc) {
    if (!docId || !_isMyaiTextDoc(doc) || !doc._typingVersion || doc.content !== doc.savedContent || !doc.revision) return;
    doc._typingVersion = false;
    const body = JSON.stringify({ content: doc.savedContent, force_version: true, summary: 'Editing finished',
      expected_revision: String(doc.revision) });
    void _enqueueDocumentOperation(docId, () => fetch(`${API_BASE}/api/document/${docId}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin', keepalive: true, body,
    }).catch(() => {}));
  }

  /** Save manual edits */
  function _recordReviewedDocumentRevision(docId, revision) {
    _documentSaveEpochs.set(docId, (_documentSaveEpochs.get(docId) || 0) + 1);
    _documentSaveRevisions.set(docId, revision);
  }

  function _enqueueDocumentOperation(docId, operation) {
    const pending = _documentSaveQueues.get(docId) || Promise.resolve();
    const task = pending.catch(() => {}).then(operation);
    _documentSaveQueues.set(docId, task);
    return task.finally(() => {
      if (_documentSaveQueues.get(docId) === task) _documentSaveQueues.delete(docId);
    });
  }

  export async function saveDocument({ silent = false, forceVersion = false, docId: overrideDocId } = {}) {
    const savingDocId = overrideDocId || activeDocId;
    if (!savingDocId) return false;
    if (activeDocId === savingDocId) saveCurrentToMap();
    const sourceDoc = docs.get(savingDocId);
    if (!sourceDoc) return false;
    const contentSnapshot = sourceDoc.content ?? '';
    _checkpointEditor(sourceDoc);
    const initialRevision = String(sourceDoc.revision ?? '');
    const epoch = _documentSaveEpochs.get(savingDocId);
    return _enqueueDocumentOperation(savingDocId, () => {
      // A queued snapshot from before a reviewed edit or restore cannot use
      // the new revision to write its older text.
      if (_documentSaveEpochs.get(savingDocId) !== epoch) return false;
      const current = docs.get(savingDocId);
      // A debounce can run after an earlier flush and an edit in another
      // view. A clean editor must not submit its older revision again.
      if (silent && !forceVersion && _isMyaiTextDoc(current) && contentSnapshot === current.savedContent) return true;
      const revision = _documentSaveRevisions.get(savingDocId) ?? current?.revision ?? initialRevision;
      return _saveDocumentSnapshot(savingDocId, contentSnapshot, String(revision ?? ''), { silent, forceVersion });
    });
  }

  function _textDocumentNeedsSave(docId, doc) {
    return doc.content !== doc.savedContent || _documentSaveQueues.has(docId);
  }

  async function _flushTextDocument(docId) {
    const doc = docs.get(docId);
    return await saveDocument({ silent: true, docId }) && docs.get(docId) === doc
      && doc.content === doc.savedContent;
  }

  async function flushDocumentForChat(docId) {
    const doc = docs.get(docId);
    if (!doc) return true;
    if (activeDocId === docId) saveCurrentToMap();
    if (!_textDocumentNeedsSave(docId, doc)) return true;
    return _flushTextDocument(docId);
  }

  async function _saveDocumentSnapshot(savingDocId, contentToSave, expectedRevision, { silent = false, forceVersion = false } = {}) {
    const localDoc = docs.get(savingDocId);
    const textDocument = _isMyaiTextDoc(localDoc);
    const previousSaved = localDoc?.savedContent;
    if (textDocument && (forceVersion || contentToSave !== localDoc.savedContent)) {
      localDoc.saveState = 'saving';
      _syncTextSaveStatus();
    }

    try {
      const saveBody = {
        content: contentToSave,
        force_version: !!forceVersion,
        summary: forceVersion ? 'Saved version' : undefined,
      };
      if (expectedRevision) saveBody.expected_revision = expectedRevision;
      const res = await fetch(`${API_BASE}/api/document/${savingDocId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify(saveBody),
      });
      if (res.status === 404) {
        if (textDocument) throw new Error('Document no longer exists');

        // Streaming/empty email drafts can leave a local tab pointing at a temp
        // or already-deleted document. Do not keep surfacing autosave errors for
        // a document the backend no longer knows about.
        if (docs.has(savingDocId)) docs.delete(savingDocId);
        if (activeDocId === savingDocId) {
          activeDocId = null;
        }
        _syncDocIndicator();
        if (!silent && uiModule) uiModule.showError('Dieses Dokument gibt es nicht mehr.');
        return false;
      }
      if (res.status === 409) {
        if (textDocument) localDoc.saveState = 'conflict';
        const now = Date.now();
        if (uiModule && (!silent || now - _lastAutoSaveErrorAt > 10000)) {
          uiModule.showError('Das Dokument wurde woanders geändert. Prüfe deinen Entwurf, bevor du den aktuellen Stand neu öffnest.');
          _lastAutoSaveErrorAt = now;
        }
        return false;
      }
      if (!res.ok) throw new Error(`Document save failed: HTTP ${res.status}`);
      const doc = await res.json();
      if (activeDocId === savingDocId) {
        const badge = document.getElementById('doc-version-badge');
        if (badge) { const _v = doc.version_count || 1; badge.textContent = `v${_v}`; badge.style.display = _v > 1 ? '' : 'none'; }
      }
      // Update map
      if (docs.has(savingDocId)) {
        const current = docs.get(savingDocId);
        current.version = doc.version_count || 1;

        current.revision = String(doc.revision ?? current.revision ?? '');
        current.savedContent = doc.current_content ?? contentToSave;
        // Typing went into the current typing version; "Fassung merken" ends it.
        if (forceVersion) current._typingVersion = false;
        else if (contentToSave !== previousSaved) current._typingVersion = true;
        current.saveState = '';
        current.recoveredForReview = false;
        _documentSaveRevisions.set(savingDocId, current.revision);
        const liveTextarea = activeDocId === savingDocId ? document.getElementById('doc-editor-textarea') : null;
        if (current.content === contentToSave && (!liveTextarea || liveTextarea.value === contentToSave)) current.content = contentToSave;
        _checkpointEditor(current);
        if (current.hasRecovery) void _refreshRecovery(current);
      } else if (doc.revision) {
        _documentSaveRevisions.set(savingDocId, String(doc.revision));
      }
      _syncDocIndicator();
      if (!silent && uiModule) uiModule.showToast(forceVersion ? 'Fassung gemerkt' : 'Gespeichert');
      return true;
    } catch (e) {
      if (textDocument) localDoc.saveState = 'failed';
      console.error('Failed to save document:', e);
      const now = Date.now();
      if (uiModule && (!silent || now - _lastAutoSaveErrorAt > 10000)) {
        uiModule.showError(silent ? 'Automatisches Speichern fehlgeschlagen' : 'Speichern fehlgeschlagen');
        _lastAutoSaveErrorAt = now;
      }
      return false;
    } finally {
      if (textDocument) _syncTextSaveStatus();
    }
  }

  /** Delete the active document: at once, the message offers „Rückgängig“ (D6). */
  async function deleteActiveDocument() {
    const docId = activeDocId;
    if (!docId) return;
    const doc = docs.get(docId);
    clearTimeout(_autoSaveDebounce);
    // Saved first, so „Rückgängig“ brings back exactly what the tab showed.
    await saveDocument({ silent: true, docId });
    try {
      const read = await fetch(`${API_BASE}/api/document/${docId}`, { cache: 'no-store', credentials: 'same-origin' });
      if (!read.ok) throw new Error('Das Dokument ließ sich nicht löschen.');
      const current = await read.json();
      await deleteDocumentWithUndo({ id: docId, revision: current.revision, title: current.title || doc?.title }, {
        onRestored: async () => { openPanel(); await loadDocument(docId); },
      });
    } catch (e) {
      console.error('Failed to delete document:', e);
      if (uiModule) uiModule.showError(e.message || 'Das Dokument ließ sich nicht löschen.');
      return;
    }
    forgetTabDocument(docId);
  }

  /** Toggle fullscreen on doc editor pane */
  function toggleFullscreen() {
    const pane = document.getElementById('doc-editor-pane');
    const container = document.getElementById('chat-container');
    if (!pane) return;
    if (pane.classList.contains('doc-fullscreen')) {
      pane.classList.remove('doc-fullscreen');
      if (container) container.style.display = '';
    } else {
      pane.classList.add('doc-fullscreen');
      if (container) container.style.display = 'none';
    }
    _syncDocViewControls();
    // Re-check md toolbar overflow after layout change
    const mdToolbar = document.getElementById('doc-md-toolbar');
    if (mdToolbar?._syncOverflow) requestAnimationFrame(mdToolbar._syncOverflow);
  }

  /** Toggle markdown preview */
  function _setMarkdownPreviewActive(active, { remember = true } = {}) {
    const preview = document.getElementById('doc-md-preview');
    const wrap = document.getElementById('doc-editor-wrap');
    const textarea = document.getElementById('doc-editor-textarea');
    if (!preview || !wrap || !textarea) return;

    if (active) {
      const md = textarea.value || '';
      if (markdownModule && markdownModule.mdToHtml) {
        preview.innerHTML = markdownModule.mdToHtml(md, { shortcodes: false }); // doc preview: keep :shortcodes: literal
      } else {
        preview.innerHTML = md.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/\n/g, '<br>');
      }
      if (window.hljs) {
        preview.querySelectorAll('pre code').forEach(b => window.hljs.highlightElement(b));
      }
      preview.style.display = '';
      wrap.style.display = 'none';
    } else {
      preview.style.display = 'none';
      preview.innerHTML = '';
      wrap.style.display = '';
    }
    if (remember && activeDocId && docs.has(activeDocId)) {
      docs.get(activeDocId)._markdownPreviewActive = !!active;
    }
    _syncHeaderActions();
  }

  function toggleMarkdownPreview() {
    const preview = document.getElementById('doc-md-preview');
    _setMarkdownPreviewActive(!(preview && preview.style.display !== 'none'));
  }

  /** Parse CSV text into a 2D array (handles quoted fields) */
  function parseCSV(text) {
    const rows = [];
    let row = [];
    let field = '';
    let inQuotes = false;
    for (let i = 0; i < text.length; i++) {
      const ch = text[i];
      if (inQuotes) {
        if (ch === '"' && text[i + 1] === '"') { field += '"'; i++; }
        else if (ch === '"') { inQuotes = false; }
        else { field += ch; }
      } else {
        if (ch === '"') { inQuotes = true; }
        else if (ch === ',') { row.push(field); field = ''; }
        else if (ch === '\n' || (ch === '\r' && text[i + 1] === '\n')) {
          if (ch === '\r') i++;
          row.push(field); field = '';
          if (row.some(c => c.trim())) rows.push(row);
          row = [];
        } else { field += ch; }
      }
    }
    row.push(field);
    if (row.some(c => c.trim())) rows.push(row);
    return rows;
  }

  /** Escape a CSV field (quote if it contains comma, quote, or newline) */
  function csvEscapeField(val) {
    if (val.includes(',') || val.includes('"') || val.includes('\n')) {
      return '"' + val.replace(/"/g, '""') + '"';
    }
    return val;
  }

  /** Rebuild CSV text from the live table DOM */
  function syncTableToTextarea(preview, textarea) {
    const table = preview.querySelector('.csv-table');
    if (!table) return;
    const lines = [];
    // Header
    const ths = table.querySelectorAll('thead th');
    if (ths.length) lines.push([...ths].map(th => csvEscapeField(th.textContent)).join(','));
    // Body
    table.querySelectorAll('tbody tr').forEach(tr => {
      const cells = [...tr.querySelectorAll('td')].map(td => csvEscapeField(td.textContent));
      lines.push(cells.join(','));
    });
    textarea.value = lines.join('\n') + '\n';
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
  }

  /** Toggle CSV table preview */
  function toggleCsvPreview() {
    const preview = document.getElementById('doc-csv-preview');
    const wrap = document.getElementById('doc-editor-wrap');
    const textarea = document.getElementById('doc-editor-textarea');
    if (!preview || !wrap || !textarea) return;

    if (preview.style.display === 'none') {
      const rows = parseCSV(textarea.value || '');
      if (rows.length === 0) {
        // Re-route the "no data" message to the shared run-output block so
        // every doc type surfaces errors/empty-state in the same place
        // (instead of stamping it inside the table view itself).
        let outputPanel = document.getElementById('doc-run-output');
        if (!outputPanel) {
          outputPanel = document.createElement('div');
          outputPanel.id = 'doc-run-output';
          outputPanel.className = 'doc-run-output';
          const editorWrap = document.getElementById('doc-editor-wrap');
          if (editorWrap) editorWrap.after(outputPanel);
        }
        outputPanel.style.display = 'block';
        outputPanel.innerHTML = '<pre class="doc-run-error">No data — CSV is empty or unparseable.</pre>';
        return;
      } else {
        const esc = s => s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
        const colCount = Math.max(...rows.map(r => r.length));
        let html = '<div class="csv-table-wrap"><table class="csv-table"><thead><tr>';
        for (let j = 0; j < colCount; j++) {
          html += `<th contenteditable="true">${esc(rows[0][j] || '')}</th>`;
        }
        html += '</tr></thead><tbody>';
        for (let i = 1; i < rows.length; i++) {
          html += '<tr>';
          for (let j = 0; j < colCount; j++) {
            html += `<td contenteditable="true">${esc(rows[i][j] || '')}</td>`;
          }
          html += '</tr>';
        }
        html += '</tbody></table>';
        html += '</div>';
        preview.innerHTML = html;

        // Sync edits back to textarea
        const table = preview.querySelector('.csv-table');
        if (table) {
          table.addEventListener('input', () => syncTableToTextarea(preview, textarea));
          // Prevent Enter from creating <br> inside cells
          table.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              // Move to next row, same column
              const cell = e.target.closest('td,th');
              if (!cell) return;
              const colIdx = [...cell.parentElement.children].indexOf(cell);
              const nextRow = cell.parentElement.nextElementSibling;
              if (nextRow && nextRow.children[colIdx]) {
                nextRow.children[colIdx].focus();
              }
            } else if (e.key === 'Tab') {
              e.preventDefault();
              const cell = e.target.closest('td,th');
              if (!cell) return;
              const next = e.shiftKey ? cell.previousElementSibling : cell.nextElementSibling;
              if (next) next.focus();
            }
          });
        }

        // Add row button
        const addBtn = preview.querySelector('.csv-add-row-btn');
        if (addBtn && table) {
          addBtn.addEventListener('click', () => {
            const tbody = table.querySelector('tbody');
            const tr = document.createElement('tr');
            for (let j = 0; j < colCount; j++) {
              const td = document.createElement('td');
              td.contentEditable = 'true';
              tr.appendChild(td);
            }
            tbody.appendChild(tr);
            tr.children[0].focus();
            syncTableToTextarea(preview, textarea);
          });
        }
      }
      preview.style.display = '';
      wrap.style.display = 'none';
    } else {
      preview.style.display = 'none';
      wrap.style.display = '';
    }
    // Update the segmented Code/Run toggle's active class so the icon
    // highlights match the new state — without this, opening a CSV that
    // auto-shows the table view left the Edit (code) side wrongly marked
    // active and the user had to flip the toggle to resync.
    _syncHeaderActions();
  }

  /** Toggle inline HTML preview (iframe) */
  function toggleHtmlPreview() {
    const iframe = document.getElementById('doc-html-preview');
    const wrap = document.getElementById('doc-editor-wrap');
    const textarea = document.getElementById('doc-editor-textarea');
    if (!iframe || !wrap || !textarea) return;

    if (!_htmlPreviewActive) {
      // Show preview — hide markdown preview if active
      const mdPreview = document.getElementById('doc-md-preview');
      if (mdPreview) mdPreview.style.display = 'none';
      const code = textarea.value || '';
      iframe.srcdoc = code;
      iframe.style.display = '';
      wrap.style.display = 'none';
      _htmlPreviewActive = true;
    } else {
      exitHtmlPreview();
    }
  }

  /** Exit HTML preview back to code view */
  function exitHtmlPreview() {
    const iframe = document.getElementById('doc-html-preview');
    const wrap = document.getElementById('doc-editor-wrap');
    if (!_htmlPreviewActive) return;
    _htmlPreviewActive = false;
    if (iframe) { iframe.style.display = 'none'; iframe.srcdoc = ''; }
    if (wrap) wrap.style.display = '';
  }

  // ---- Streaming animation engine ----

  // --- Streaming helpers: open panel & feed content as AI generates ---
  let _streamDocId = null;

  function _isMarkdownPreviewVisible() {
    const preview = document.getElementById('doc-md-preview');
    return !!(preview && preview.style.display !== 'none');
  }

  function _handleMarkdownPreviewClickHint() {
    if (!_isMarkdownPreviewVisible()) return;
    const lang = ((docs.get(activeDocId)?.language) || document.getElementById('doc-language-select')?.value || '').toLowerCase();
    if (lang !== 'markdown') return;

    const now = Date.now();
    _mdPreviewClickTimes = _mdPreviewClickTimes.filter(ts => now - ts < 2500);
    _mdPreviewClickTimes.push(now);
    if (_mdPreviewClickTimes.length < 3 || now - _mdPreviewHintLastAt < 5000) return;

    _mdPreviewHintLastAt = now;
    _mdPreviewClickTimes = [];
    if (uiModule?.showToast) {
      uiModule.showToast('In der Ansicht wird nur gelesen. Zum Ändern auf „Schreiben“ wechseln.', {
        duration: 5000,
        action: 'Schreiben',
        onAction: () => _setMarkdownPreviewActive(false, { remember: true }),
      });
    }
  }

  function _refreshMarkdownPreviewIfVisible(docId, content) {
    if (!_isMarkdownPreviewVisible()) return false;
    const doc = docs.get(docId);
    const lang = ((doc && doc.language) || document.getElementById('doc-language-select')?.value || '').toLowerCase();
    if (lang !== 'markdown') return false;
    const textarea = document.getElementById('doc-editor-textarea');
    if (textarea) textarea.value = content;
    syncHighlighting();
    _setMarkdownPreviewActive(true, { remember: false });
    return true;
  }

  /** Toggle version history panel */
  let _versionClickOutside = null;
  window.addEventListener('click', event => {
    const control = event.target.closest?.(
      '#doc-version-badge, #doc-version-close, #doc-version-list [data-version], #doc-version-list [data-older-versions]');
    if (!control || control.disabled) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (control.matches('#doc-version-badge')) {
      const docId = control.dataset.docId;
      if (docId && docId !== activeDocId) switchToDoc(docId);
      void toggleVersionHistory();
    }
    else if (control.id === 'doc-version-close') _closeVersionPanel();
    else if (control.hasAttribute('data-older-versions')) {
      control.disabled = true;
      void loadVersionHistory(Number(control.dataset.olderVersions));
    } else if (control.classList.contains('doc-version-restore')) {
      void restoreVersion(Number(control.dataset.version));
    } else {
      document.querySelector('#doc-version-list .doc-version-item.active')?.classList.remove('active');
      control.classList.add('active');
      void previewVersion(Number(control.dataset.version));
    }
  }, true);

  async function toggleVersionHistory() {
    const panel = document.getElementById('doc-version-panel');
    if (!panel || !activeDocId) return;

    if (panel.classList.contains('hidden')) {
      const preview = panel.querySelector('#doc-version-preview');
      if (preview) preview.textContent = '';

      // Move panel to body so it's not clipped by doc pane overflow
      if (panel.parentElement !== document.body) {
        document.body.appendChild(panel);
      }

      panel.classList.remove('hidden');
      await loadVersionHistory();
      // Close on click outside
      setTimeout(() => {
        _versionClickOutside = (e) => {
          if (!panel.contains(e.target) && e.target.id !== 'doc-version-badge') {
            _closeVersionPanel();
          }
        };
        document.addEventListener('click', _versionClickOutside, true);
      }, 0);
    } else {
      _closeVersionPanel();
    }
  }

  function _closeVersionPanel() {
    const panel = document.getElementById('doc-version-panel');
    if (panel) panel.classList.add('hidden');
    if (_versionClickOutside) {
      document.removeEventListener('click', _versionClickOutside, true);
      _versionClickOutside = null;
    }
  }

  function _escHtml(s) {
    return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
  }

  // Version history in plain words. Times are UTC from the server and shown locally.
  function _versionLabel(v) {
    if (v.summary === 'Saved version') return 'Gemerkte Fassung';
    if (v.version_number === 1 || v.summary === 'Initial version') return 'Erste Fassung';
    if (v.source === 'ai') return `Änderung von ${assistantName()}`;
    if (/^Restored/i.test(v.summary || '')) return 'Wiederhergestellt';
    return 'Eigene Änderung';
  }

  function _versionTime(value) {
    if (!value) return '';
    const stamp = /(?:Z|[+-]\d\d:\d\d)$/.test(value) ? value : value + 'Z';
    const date = new Date(stamp);
    if (Number.isNaN(date.getTime())) return '';
    const time = date.toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' });
    const days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(date).setHours(0, 0, 0, 0)) / 86400000);
    if (days === 0) return `Heute, ${time}`;
    if (days === 1) return `Gestern, ${time}`;
    return `${date.toLocaleDateString('de-DE', { day: 'numeric', month: 'long', year: 'numeric' })}, ${time}`;
  }

  /** Load version history list */
  async function loadVersionHistory(offset = 0) {
    if (!activeDocId) return;
    const requestedDocId = activeDocId;
    const list = document.getElementById('doc-version-list');
    if (!list) return;

    try {
      const pageSize = 40;
      const res = await fetch(`${API_BASE}/api/document/${requestedDocId}/versions?metadata_only=true&limit=${pageSize}&offset=${offset}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const payload = await res.json();
      if (activeDocId !== requestedDocId) return;
      const versions = Array.isArray(payload) ? payload : (payload.versions || []);

      if (!offset) list.replaceChildren();
      list.querySelector('[data-older-versions]')?.remove();
      list.insertAdjacentHTML('beforeend', versions.map((v, i) => `
        <div class="doc-version-item" data-version="${v.version_number}">
          <div class="doc-version-info">
            <span class="doc-version-time">${_versionTime(v.created_at)}</span>
            ${i + offset === 0 ? '<span class="doc-version-latest">Aktuell</span>' : ''}
          </div>
          <div class="doc-version-summary">${_escHtml(_versionLabel(v))}</div>
          ${i + offset > 0 ? `<button type="button" class="doc-version-restore" data-version="${v.version_number}">Wiederherstellen</button>` : ''}
        </div>
      `).join(''));
      if (versions.length === pageSize) {
        list.insertAdjacentHTML('beforeend', `<button type="button" data-older-versions="${offset + pageSize}">Ältere Fassungen zeigen</button>`);
      }
    } catch (e) {
      if (activeDocId !== requestedDocId) return;
      if (!offset) list.textContent = 'Die Fassungen konnten nicht geladen werden.';
      const older = list.querySelector('[data-older-versions]');
      if (older) older.disabled = false;
    }
  }

  /** Preview a specific version in the editor (without saving) */
  async function previewVersion(num) {
    if (!activeDocId) return;
    const previewDocId = activeDocId;
    try {
      const res = await fetch(`${API_BASE}/api/document/${previewDocId}/version/${num}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const ver = await res.json();
      if (activeDocId !== previewDocId) return;
      const preview = document.getElementById('doc-version-preview');
      if (preview) preview.textContent = ver.content || '';
    } catch (e) {
      console.error('Failed to preview version:', e);
    }
  }

  /** Restore an old version (creates new version) */
  async function restoreVersion(num, { undo = false } = {}) {
    if (!activeDocId) return;
    const when = document.querySelector(`#doc-version-list .doc-version-item[data-version="${num}"] .doc-version-time`)?.textContent || '';
    const restoringDocId = activeDocId;
    clearTimeout(_autoSaveDebounce);
    const flushed = await saveDocument({ silent: true, docId: restoringDocId });
    if (!flushed || activeDocId !== restoringDocId) {
      if (uiModule) uiModule.showError('Speichere zuerst den aktuellen Text.');
      return;
    }
    const base = docs.get(restoringDocId);
    const savedBeforeRestore = base?.savedContent;
    const expectedRevision = String(base?.revision || '');
    // „Rückgängig“ holt die Fassung zurück, die vor dem Wiederherstellen die aktuelle war.
    const before = Number(document.querySelector('#doc-version-list .doc-version-item')?.dataset.version || base?.version || 0);
    try {
      const res = await fetch(`${API_BASE}/api/document/${activeDocId}/restore/${num}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ expected_revision: expectedRevision }),
      });
      if (res.status === 409) throw new Error('Das Dokument wurde in einem anderen Tab geändert. Der aktuelle Text blieb erhalten.');
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const doc = await res.json();
      const current = docs.get(restoringDocId);
      const textarea = activeDocId === restoringDocId ? document.getElementById('doc-editor-textarea') : null;
      const unchangedDuringRestore = current?.revision === expectedRevision
        && (textarea?.value ?? current?.content) === savedBeforeRestore;
      if (unchangedDuringRestore && activeDocId === restoringDocId) populateEditor(doc);
      // Update the cache only if the editor buffer did not change while the
      // restore request was in flight. Otherwise leave it stale so the next
      // optimistic save reports a conflict instead of erasing local typing.
      if (unchangedDuringRestore && docs.has(restoringDocId)) {
        const d = docs.get(restoringDocId);
        d.content = doc.current_content || '';
        d.savedContent = d.content;
        d.keptContent = d.content;
        d.saveState = '';
        d.version = doc.version_count || 1;
        d.revision = String(doc.revision ?? d.revision ?? '');
        _recordReviewedDocumentRevision(restoringDocId, d.revision);
        _syncTextSaveStatus();
      }
      if (activeDocId === restoringDocId) await loadVersionHistory();
      if (!unchangedDuringRestore) {
        uiModule?.showToast('Die Fassung ist wiederhergestellt. Was du gerade getippt hast, bleibt stehen.');
      } else if (undo || !before || before === num) {
        uiModule?.showToast(undo ? 'Wieder wie vorher' : 'Fassung wiederhergestellt');
      } else {
        uiModule?.showUndoToast(when ? `Fassung von ${when.replace(/^[HG]/, c => c.toLowerCase())} wiederhergestellt` : 'Fassung wiederhergestellt',
          () => { if (activeDocId === restoringDocId) void restoreVersion(before, { undo: true }); });
      }
    } catch (e) {
      console.error('Failed to restore version:', e);
      if (uiModule) uiModule.showError(e.message || 'Die Fassung konnte nicht wiederhergestellt werden.');
    }
  }

  /** Update document title via PATCH */
  async function updateTitle(overrideDocId, overrideTitle) {
    const docId = overrideDocId || activeDocId;
    if (!docId) return;
    const title = overrideTitle || document.getElementById('doc-title-input')?.value;
    if (!title) return;
    try {
      if (!await saveDocument({ silent: true, docId })) return;
      await _enqueueDocumentOperation(docId, async () => {
        const current = docs.get(docId);
        const expectedRevision = String(current?.revision || '');
        const body = { title };
        if (expectedRevision) body.expected_revision = expectedRevision;
        const res = await fetch(`${API_BASE}/api/document/${docId}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        if (res.status === 409) throw new Error('Das Dokument wurde in einem anderen Tab geändert.');
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const updated = await res.json().catch(() => ({}));
        if (docs.has(docId)) {
          docs.get(docId).title = title;
          window.myaiTabs?.renameDocument?.(docId, title);
          if (String(docs.get(docId).revision || '') === expectedRevision && updated.revision) {
            docs.get(docId).revision = String(updated.revision);
            _documentSaveRevisions.set(docId, String(updated.revision));
          }
        }
      });
    } catch (e) {
      console.error('Failed to update title:', e);
      if (uiModule) uiModule.showError(e.message || 'Titel konnte nicht gespeichert werden.');
    }
  }

  // „Umbenennen“ in der Dokumentenliste bei offenem Dokument: derselbe Weg wie das Titelfeld.
  async function renameDocument(docId, title) {
    await updateTitle(docId, title);
    _syncTitleField();
    return docs.get(docId)?.revision;
  }

  /** Auto-detect title from content while it has none („Ohne Titel“) */
  function autoTitleFromContent(content, docId) {
    const id = docId || activeDocId;
    if (!id) return;
    const doc = docs.get(id);
    if (!doc || !_placeholderTitle(doc.title)) return;
    const title = _titleFromContent(content);
    if (!title) return;

    updateTitle(id, title);
    const titleInput = document.getElementById('doc-title-input');
    if (titleInput && id === activeDocId) titleInput.value = title;
  }

  function _titleFromContent(content) {
    // A picture is not a title: ![Beschreibung](/api/upload/…) is left out.
    const text = (content || '').replace(/!\[[^\]\n]*\]\([^)\n]*\)/g, '').trimStart();
    if (!text) return '';

    let title = null;

    // Markdown header: # Title
    const mdMatch = text.match(/^#{1,3}\s+(.+)/m);
    if (mdMatch) {
      title = mdMatch[1].trim();
    }

    // HTML heading: <h1>Title</h1>
    if (!title) {
      const htmlMatch = text.match(/<h[1-3][^>]*>([^<]+)<\/h[1-3]>/i);
      if (htmlMatch) title = htmlMatch[1].trim();
    }

    // First non-empty line as fallback (only if short enough to be a title)
    if (!title) {
      const firstLine = text.split('\n').find(l => l.trim().length > 0);
      if (firstLine) {
        const cleaned = firstLine.trim();
        if (cleaned.length <= 60 && cleaned.length >= 2) {
          title = cleaned;
        }
      }
    }

    if (!title) return '';

    // Clean up: strip trailing punctuation like : or ...
    title = title.replace(/[:#*`]+$/g, '').trim();
    if (title.length > 50) title = title.slice(0, 48) + '...';
    return title;
  }

  /** Update document language via PATCH */
  async function updateLanguage() {
    if (!activeDocId) return;
    const select = document.getElementById('doc-language-select');
    if (!select) return;
    try {
      const docId = activeDocId;
      if (!await saveDocument({ silent: true, docId })) return;
      const newLanguage = select.value;
      await _enqueueDocumentOperation(docId, async () => {
        const current = docs.get(docId);
        const expectedRevision = String(current?.revision || '');
        const body = { language: newLanguage };
        if (expectedRevision) body.expected_revision = expectedRevision;
        const res = await fetch(`${API_BASE}/api/document/${docId}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        if (res.status === 409) throw new Error('Das Dokument wurde in einem anderen Tab geändert.');
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const updated = await res.json().catch(() => ({}));
        if (docs.has(docId)) {
          docs.get(docId).language = newLanguage;
          if (String(docs.get(docId).revision || '') === expectedRevision && updated.revision) {
            docs.get(docId).revision = String(updated.revision);
            _documentSaveRevisions.set(docId, String(updated.revision));
          }
        }
      });
    } catch (e) {
      console.error('Failed to update language:', e);
      if (uiModule) uiModule.showError(e.message || 'Dokumentsprache konnte nicht gespeichert werden.');
    }
  }

  export function isPanelOpen() {
    return isOpen;
  }

  export function getCurrentDocId() {
    return activeDocId;
  }

  // A suggestion MyAI made in the chat shows up in the open document at once.
  export function showMyaiProposals(docId) {
    if (!isOpen || !docId || activeDocId !== docId || !_isMyaiTextDoc(docs.get(docId))) return false;
    return getDocumentCollaboration().show(docId);
  }

  export function openMyaiProposal(instruction = '', options) {
    if (!activeDocId) return false;
    _ensureDocPaneMounted();
    openPanel();
    return getDocumentCollaboration().open(instruction, options);
  }

const documentModule = {
  init,
  openPanel,
  closePanel,
  swapSide,
  newDocument,
  loadDocument,
  injectFreshDoc,
  showTabDocument,
  hideTabEditor,
  releaseTabDocument,
  documentTabMenu,
  forgetTabDocument,
  loadSessionDocs,
  createDocument,
  saveDocument,
  flushDocumentForChat,
  isPanelOpen,
  isDocumentOpen: docId => docs.has(docId),
  openMyaiProposal,
  showMyaiProposals,
  getCurrentDocId,
  clearSelection,
  openLibrary,
  closeLibrary,
  getLibraryView,
  setLibraryView,
  openLibraryDocument, showDocumentActions,
};

export default documentModule;
window.documentModule = documentModule;
