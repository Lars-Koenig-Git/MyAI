// static/js/documentLibrary.js
/**
 * Document and history surfaces. Legacy callers may still use the combined
 * tabs, while MyAI opens dedicated Documents or Chat history views.
 * Extracted from document.js to reduce file size.
 */

import { relativeTime } from './myaiShortText.js?v=20261222v20';
import { topPortalZ } from './toolWindowZOrder.js?v=20261210v10';
import uiModule from './ui.js?v=20261223v51';
import sessionModule, { fetchAssistantHistory, fetchAssistantSessionsPage, pendingChats, showChatState, showChatStates } from './sessions.js?v=20261224v56';
import spinnerModule from './spinner.js?v=20261205v2';
import { langIcon } from './langIcons.js';
import { areaMark, areaOf, packageIcon } from './myaiExtensions.js';
import { pdfSource, pdfText } from './myaiPdfModel.js?v=20261210v10';
import { registerMenuDismiss, dismissOrRemove } from './escMenuStack.js?v=20261223v51';
import { chatMenu, documentMenu, documentPdf, downloadMenu, downloadName, isMarkdown, saveFile, storedFormat, tellSaved } from './myaiDownload.js?v=20261223v51';
import { alsArt, formArt, kopieTitel, naechsteArt } from './documentForm.js';
import { deleteDocumentWithUndo, removeDocument, restoreDocument } from './myaiDocumentRemove.js?v=20261223v51';
import { canTakePhotos } from './fileHandler.js?v=20261223v51';
import { daysLeftText, deleteChatsWithUndo, restoreChat } from './myaiTrash.js?v=20261223v51';
import {
  ALL as FOLDER_ALL, NONE as FOLDER_NONE, RECENT as FOLDER_RECENT, chooseProject, emptyFolderText, fileItem,
  loadProjects, movedText, projectName, projectTag, renderFolders, validFolder,
} from './myaiProjectFolders.js?v=20261223v51';

// ── Injected references from documentModule ──
let API_BASE = '';
let _esc;          // HTML-escape function
let _getDocs;      // () => Map of open docs
let _createDocument;
let _newDocument;
let _injectFreshDoc;
let _loadDocument;
let _renameDocument;

export function initLibrary(config) {
  API_BASE        = config.apiBase;
  _esc            = config.esc;
  _getDocs        = config.getDocs;
  _createDocument = config.createDocument;
  _newDocument = config.newDocument;
  _loadDocument   = config.loadDocument;
  _renameDocument = config.renameDocument;
  _injectFreshDoc = config.injectFreshDoc;
}

// ── Library state ──
let _libraryOpen = false;
let _libraryChatsRequest;
// Track which tabs have already played their domino-in cascade so we only
// animate the *first* time content loads per page session — tab swaps and
// re-renders after that are instant.
const _libraryCascadedTabs = new Set();
function _maybeCascadeGrid(grid, tabKey) {
  if (!grid || !tabKey || _libraryCascadedTabs.has(tabKey)) return;
  _libraryCascadedTabs.add(tabKey);
  grid.classList.add('doclib-just-opened');
  setTimeout(() => grid.classList.remove('doclib-just-opened'), 900);
}
let _libraryDocs = [];
// The files uploaded into the open project folder (kind „Datei“), shown before its documents (O1, P1).
let _libraryFiles = [];
let _libraryTotal = 0;
let _libraryOffset = 0;
let _docsVisibleLimit = 50;  // shown rows; more come while scrolling
let _librarySessionCount = 0;
let _librarySort = 'recent';
let _librarySearch = '';
let _librarySearchDebounce = null;
// Folders (MyAI): "recent", "all", "none" or a project id; remembered per browser.
const _FOLDER_KEY = 'myai-documents-folder';
let _libraryFolder = (() => { try { return localStorage.getItem(_FOLDER_KEY) || FOLDER_ALL; } catch { return FOLDER_ALL; } })();
let _libraryFolders = null;
let _libraryProjects = [];

// Highlight the active search terms inside a plain string. Escapes first,
// then wraps each whitespace-separated term in <mark>. Multi-term, matching
// the backend's per-term search, so every word that matched is marked.
function _hlSearch(text) {
  const esc = _esc(text || '');
  const q = (_librarySearch || '').trim();
  if (!q) return esc;
  const toks = [...new Set(q.split(/\s+/).filter(Boolean))]
    .sort((a, b) => b.length - a.length)             // prefer longer matches
    .map(t => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  if (!toks.length) return esc;
  try {
    return esc.replace(new RegExp(`(${toks.join('|')})`, 'gi'),
                       '<mark class="doclib-search-hl">$1</mark>');
  } catch { return esc; }
}

let _libraryEscHandler = null;
let _librarySelectMode = false;
let _librarySelectedIds = new Set();
// Auswahl über das Kästchen einer Zeile (endet mit dem letzten Kästchen) statt über „Auswählen“.
let _librarySelectImplicit = false;
let _libraryAnchorId = null;
let _libraryDragIds = null;
let _libraryKeepScroll = false;
let _libraryImportMode = false;
let _libScrollBound = false;   // infinite-scroll listener attached once
let _libraryArchivedView = false;   // Documents tab showing archived docs?

  // Fetch a chat's full history and serialize as plain-text transcript,
  // then write to the clipboard. Same User: / Assistant: format the chat
  // header's "Copy Chat" button uses, but works for any session ID — the
  // library doesn't need the chat to be loaded in the UI first.
  async function _copyChatById(sessionId) {
    try {
      const history = (await fetchAssistantHistory(sessionId)).messages;
      const lines = [];
      for (const m of history) {
        if (m.role !== 'user' && m.role !== 'assistant') continue;
        const label = m.role === 'user' ? 'User' : 'Assistant';
        const body = (m.content || '')
          .replace(/<think>[\s\S]*?<\/think>/g, '')
          .replace(/<think>[\s\S]*$/, '')
          .trim();
        if (body) lines.push(`${label}: ${body}`);
      }
      const text = lines.join('\n\n');
      if (uiModule && uiModule.copyToClipboard) {
        await uiModule.copyToClipboard(text);
      } else {
        await navigator.clipboard.writeText(text);
      }
    } catch (err) {
      if (uiModule && uiModule.showError) uiModule.showError('Chat konnte nicht kopiert werden');
    }
  }

  // Long-press a list card to open its actions menu. `menuSelector` resolves
  // the existing ••• button on the card; on hold we trigger its click so the
  // dropdown opens in its usual spot. Moved finger >10px or release before
  // 500ms cancels.
  function _attachLongPressMenu(card, menuSelector) {
    let hold = null;
    let start = null;
    const cancel = () => { if (hold) { clearTimeout(hold); hold = null; } start = null; };
    card.addEventListener('pointerdown', (e) => {
      if (e.target.closest(menuSelector + ', .memory-select-cb, button')) return;
      start = { x: e.clientX, y: e.clientY };
      hold = setTimeout(() => {
        hold = null;
        card._suppressNextClick = true;
        setTimeout(() => { card._suppressNextClick = false; }, 400);
        if (navigator.vibrate) try { navigator.vibrate(15); } catch {}
        const btn = card.querySelector(menuSelector);
        if (btn) btn.click();
      }, 500);
    });
    card.addEventListener('pointermove', (e) => {
      if (!start) return;
      if (Math.hypot(e.clientX - start.x, e.clientY - start.y) > 10) cancel();
    });
    card.addEventListener('pointerup', cancel);
    card.addEventListener('pointercancel', cancel);
  }

  // Inline icons used by the chats/archive dropdown rows. Match the
  // ones used by the documents-tab card menu so the visual language stays
  // consistent across tabs.
  const _LIB_DD_ICONS = {
    download: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>',
    project: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h6l2 2h10v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>',
    open: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>',
    archive: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="21 8 21 21 3 21 3 8"/><rect x="1" y="3" width="22" height="5"/><line x1="10" y1="12" x2="14" y2="12"/></svg>',
    restore: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 9-9"/><polyline points="3 4 3 9 8 9"/></svg>',
    delete: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>',
    sign: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 4l5 5L9 19H4v-5z"/><line x1="13" y1="21" x2="21" y2="21"/></svg>',
    clone: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
    rename: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>',
    watch: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15.5 14"/></svg>',
    look: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 7 4 4 20 4 20 7"/><line x1="9" y1="20" x2="15" y2="20"/><line x1="12" y1="4" x2="12" y2="20"/></svg>',
    compare: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="7" height="16" rx="1"/><rect x="14" y="4" width="7" height="16" rx="1"/></svg>',
    keep: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/></svg>',
    history: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7"/><polyline points="3 4 3 9 8 9"/><polyline points="12 8 12 12 15 14"/></svg>',
    copy: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
  };

  // What the open „⋯“ of a row was made for: a list that reloads in the background leaves it open while that is still true.
  const documentRowState = id => `${id} ${_libraryDocs.find(doc => doc.id === id)?.revision}`;
  // The same „⋯“ in the list as it is now, after a reload drew the rows anew.
  const currentAnchor = (anchor, id) => (anchor.isConnected ? anchor
    : document.querySelector(`#doclib-grid .doclib-card[data-doc-id="${CSS.escape(id)}"] .doclib-card-menu-wrap > button`) || anchor);

  function _showLibDropdown(anchor, items, opts) {
    opts = opts || {};
    document.querySelectorAll('._lib-dd').forEach(dismissOrRemove);
    const dd = document.createElement('div');
    dd.className = 'dropdown session-dropdown-menu _lib-dd';
    for (const item of items) {
      const row = document.createElement('button');
      row.type = 'button';
      row.className = 'dropdown-item-compact' + (item.danger ? ' dropdown-item-danger' : '');
      row.dataset.label = item.label;
      const iconKey = item.icon || item.label.toLowerCase();
      const iconSvg = _LIB_DD_ICONS[iconKey] || '';
      row.innerHTML = (iconSvg ? '<span class="dropdown-icon">' + iconSvg + '</span>' : '') + '<span>' + item.label + '</span>';
      row.addEventListener('click', (e) => { e.stopPropagation(); teardown(); item.action(); });
      dd.appendChild(row);
    }
    if (typeof opts.onSelect === 'function') {
      const sel = document.createElement('div');
      sel.className = 'dropdown-item-compact';
      sel.innerHTML =
        '<span class="dropdown-icon"><span style="font-size:16px;line-height:1;position:relative;top:-2px;">●</span></span>'
        + '<span>Auswählen</span>';
      sel.addEventListener('click', (e) => { e.stopPropagation(); teardown(); opts.onSelect(); });
      dd.appendChild(sel);
    }
    const cancel = document.createElement('div');
    cancel.className = 'dropdown-item-compact dropdown-cancel-mobile';
    cancel.innerHTML =
      '<span class="dropdown-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></span>'
      + '<span>Abbrechen</span>';
    cancel.addEventListener('click', (e) => { e.stopPropagation(); teardown(); if (typeof opts.onCancel === 'function') opts.onCancel(); });
    dd.appendChild(cancel);
    document.body.appendChild(dd);
    if (anchor.closest('#doclib-grid')) dd._documentRow = documentRowState(anchor.closest('.doclib-card')?.dataset.docId || '');
    // opts.at: a right click opens the menu at the pointer instead of under its button.
    const rect = opts.at ? new DOMRect(opts.at.x, opts.at.y, 0, 0) : anchor.getBoundingClientRect();
    dd.style.display = 'block';
    dd.style.right = Math.max(8, window.innerWidth - rect.right - (opts.at ? dd.offsetWidth : 0)) + 'px';
    dd.style.top = (rect.bottom + 2) + 'px';
    dd.style.zIndex = String(topPortalZ());
    requestAnimationFrame(() => {
      const mr = dd.getBoundingClientRect();
      if (mr.bottom > window.innerHeight - 8) {
        dd.style.top = (rect.top - mr.height - 2) + 'px';
      }
      if (mr.left < 8) { dd.style.left = '8px'; dd.style.right = 'auto'; }
    });
    // Single idempotent teardown shared by every dismissal path (item click,
    // outside click, swipe, and the Escape arbiter via registerMenuDismiss).
    let _unreg = () => {};
    const teardown = () => {
      _unreg(); _unreg = () => {};
      document.removeEventListener('click', close);
      dd.remove();
    };
    const close = (e) => { if (!dd.contains(e.target)) teardown(); };
    setTimeout(() => { if (dd.isConnected) document.addEventListener('click', close); }, 0);
    _unreg = registerMenuDismiss(teardown);
    dd._dismiss = teardown;   // let bulk removers (reopen sweep) tear down cleanly

    // Swipe-down-to-dismiss (mobile). Mirrors the bottom-sheet feel — drag the
    // popup down and release past the threshold to close. Below threshold,
    // snap back. Vertical-only; horizontal flicks fall through to scrolling.
    let _swipeStart = null;
    let _swipeDy = 0;
    dd.addEventListener('touchstart', (e) => {
      if (e.touches.length !== 1) return;
      _swipeStart = { x: e.touches[0].clientX, y: e.touches[0].clientY };
      _swipeDy = 0;
      dd.style.transition = '';
    }, { passive: true });
    dd.addEventListener('touchmove', (e) => {
      if (!_swipeStart || e.touches.length !== 1) return;
      const dx = e.touches[0].clientX - _swipeStart.x;
      const dy = e.touches[0].clientY - _swipeStart.y;
      if (Math.abs(dy) < Math.abs(dx)) { _swipeStart = null; return; }
      if (dy > 0) {
        _swipeDy = dy;
        dd.style.transform = 'translateY(' + dy + 'px)';
        dd.style.opacity = String(Math.max(0.3, 1 - dy / 240));
      }
    }, { passive: true });
    dd.addEventListener('touchend', () => {
      if (!_swipeStart) return;
      _swipeStart = null;
      if (_swipeDy > 60) {
        dd.style.transition = 'transform 0.15s ease, opacity 0.15s ease';
        dd.style.transform = 'translateY(120px)';
        dd.style.opacity = '0';
        // Unregister + drop the outside-click listener now; defer the DOM
        // removal so the slide-out animation can play.
        _unreg(); _unreg = () => {};
        document.removeEventListener('click', close);
        setTimeout(() => dd.remove(), 160);
      } else {
        dd.style.transition = 'transform 0.18s ease, opacity 0.18s ease';
        dd.style.transform = '';
        dd.style.opacity = '';
      }
    });
  }

  // ---- Document Library ----

  async function libraryFetch(append) {
    if (!append) _libraryOffset = 0;
    // Bump page size to the backend max (50) so fullscreen doesn't leave
    // empty space below the loaded rows — same idea as emailLibrary's
    // limit=100, but documents_library validates `le=50` so we have to
    // cap at that. Auto-fill loop below picks up any remaining gap.
    const params = new URLSearchParams({
      sort: _librarySort,
      offset: String(_libraryOffset),
      limit: '50',
    });
    if (_librarySearch) params.set('search', _librarySearch);
    if (_libraryArchivedView) params.set('archived', 'true');
    // A search always looks through every document ("Alle").
    if (!_librarySearch && _libraryFolder === FOLDER_RECENT) params.set('recent', 'true');
    else if (!_librarySearch && _libraryFolder !== FOLDER_ALL) params.set('project', _libraryFolder);

    try {
      const res = await fetch(`${API_BASE}/api/documents/library?${params}`);
      if (!res.ok) throw new Error(res.statusText);
      const data = await res.json();

      if (append) {
        _libraryDocs = _libraryDocs.concat(data.documents);
      } else {
        _libraryDocs = data.documents;
        _libraryFiles = Array.isArray(data.files) ? data.files : [];
        _docsVisibleLimit = 50;  // reset chunk on a fresh load / search / sort
      }
      _libraryTotal = data.total;
      _librarySessionCount = data.session_count;
      _libraryFolders = data.folders || null;

      libraryRenderStats();
      libraryRenderFolders();
      _libraryKeepScroll = !!append;
      libraryRenderGrid();
    } catch (e) {
      console.error('Library fetch error:', e);
    }
  }

  function libraryRenderStats() {
    const el = document.getElementById('doclib-stats');
    if (!el) return;
    const count = _librarySearch || _libraryFolder !== FOLDER_ALL ? _libraryTotal + _libraryFiles.length : Number(_libraryFolders?.all || 0);
    el.textContent = _librarySearch ? `${count} Treffer` : `${count} ${count !== 1 ? 'Dokumente' : 'Dokument'}`;
  }

  // The folder list (Zuletzt, Alle, projects, Ohne Projekt) replaces the
  // former file-type chips: one way to narrow the list, in plain words.
  function libraryRenderFolders() {
    const host = document.getElementById('doclib-folders');
    if (!host) return;
    const counts = _libraryFolders || { all: 0, recent: 0, none: 0, projects: {} };
    const shown = _librarySearch ? FOLDER_ALL : _libraryFolder;
    renderFolders(host, {
      selected: shown,
      counts,
      projects: _libraryProjects,
      kind: 'Dokumente',
      onSelect: librarySelectFolder,
    });
    // Ziehen: eine Zeile (oder die Auswahl) auf ein Projekt oder „Ohne Projekt“ legen verschiebt sie dorthin.
    host.querySelectorAll('.myai-folder[data-folder]').forEach(button => {
      const key = button.dataset.folder;
      if (key === FOLDER_ALL || key === FOLDER_RECENT) return;
      libraryDropTarget(button, docs => libraryMove(docs, key === FOLDER_NONE ? null : key));
    });
  }

  function librarySelectFolder(key) {
    _libraryFolder = validFolder(key, _libraryProjects);
    try { localStorage.setItem(_FOLDER_KEY, _libraryFolder); } catch {}
    const search = document.getElementById('doclib-search');
    if (_librarySearch && search) {
      search.value = '';
      _librarySearch = '';
    }
    if (_librarySelectMode) libraryExitSelectMode();
    libraryFetch(false);
  }

  async function libraryLoadProjects() {
    try {
      _libraryProjects = await loadProjects();
    } catch {
      _libraryProjects = [];
    }
    _libraryFolder = validFolder(_libraryFolder, _libraryProjects);
  }

  // The project chosen for "Neu" and imports: the open project folder,
  // explicitly none in "Ohne Projekt", otherwise MyAI decides (chat project).
  function libraryNewItemProject() {
    if (_librarySearch || _libraryFolder === FOLDER_ALL || _libraryFolder === FOLDER_RECENT) return undefined;
    return _libraryFolder === FOLDER_NONE ? null : _libraryFolder;
  }

  async function libraryMoveToProject(docs) {
    const list = docs.filter(Boolean);
    if (!list.length) return;
    const current = list.length === 1 ? (list[0].project_id || null) : undefined;
    const chosen = await chooseProject({
      current,
      projects: _libraryProjects,
      itemName: list.length === 1 ? libraryTitle(list[0]) : `${list.length} Dokumente`,
    });
    if (chosen === undefined) return;
    await libraryMove(list, chosen);
  }

  // Verschieben wirkt sofort; „Rückgängig“ legt jedes Dokument dorthin zurück, wo es lag.
  async function libraryMove(docs, target) {
    const list = docs.filter(doc => doc && (doc.project_id || null) !== (target || null));
    const moved = [];
    try {
      for (const doc of list) {
        await fileItem('document', doc.id, target);
        moved.push([doc.id, doc.project_id || null]);
      }
    } catch (e) {
      if (uiModule) uiModule.showError(e.message || 'Verschieben hat nicht geklappt.');
    }
    await libraryLoadProjects();
    if (_librarySelectMode) libraryExitSelectMode();
    await libraryFetch(false);
    if (!moved.length || !uiModule) return;
    uiModule.showUndoToast(movedText(target, _libraryProjects), async () => {
      try {
        for (const [id, before] of moved) await fileItem('document', id, before);
      } catch (e) {
        uiModule.showError(e.message || 'Zurücklegen hat nicht geklappt.');
      }
      await libraryLoadProjects();
      await libraryFetch(false);
    });
  }

  function libraryRemoveDocumentFromState(docId) {
    const removed = _libraryDocs.find(d => String(d.id) === String(docId));
    _libraryDocs = _libraryDocs.filter(d => String(d.id) !== String(docId));
    _librarySelectedIds.delete(docId);
    _libraryTotal = Math.max(0, _libraryTotal - 1);

    const folders = _libraryFolders;
    if (removed && folders) {
      const less = value => Math.max(0, Number(value || 0) - 1);
      folders.all = less(folders.all);
      if (removed.project_id && folders.projects?.[removed.project_id]) {
        folders.projects[removed.project_id] = less(folders.projects[removed.project_id]);
      } else {
        folders.none = less(folders.none);
      }
      const changed = Date.parse(removed.updated_at || '');
      if (Date.now() - changed < (folders.recent_days || 30) * 86400000) folders.recent = less(folders.recent);
    }

    libraryRenderStats();
    libraryRenderFolders();
    libraryUpdateBulkCount();
  }

  function libraryRenderGrid() {
    const grid = document.getElementById('doclib-grid');
    if (!grid) return;
    for (const menu of document.querySelectorAll('._lib-dd')) {
      const id = menu._documentRow?.split(' ')[0];
      if (id !== undefined && (!_libraryDocs.some(doc => doc.id === id) || documentRowState(id) !== menu._documentRow)) dismissOrRemove(menu);
    }
    // A new list (search, folder, sort) starts at the top; a longer or changed one stays where the person is.
    const top = _libraryKeepScroll ? grid.scrollTop : 0;
    const focused = document.activeElement?.closest?.('#doclib-grid .doclib-card')?.dataset.docId;
    _libraryKeepScroll = true;
    grid.innerHTML = '';

    for (const file of _libraryFiles) grid.appendChild(libraryFileCard(file));
    if (_libraryDocs.length === 0 && _libraryFiles.length) return;
    if (_libraryDocs.length === 0) {
      const empty = document.createElement('div');
      empty.className = 'doclib-empty';
      const folderEmpty = !_librarySearch && _libraryFolders?.all
        ? emptyFolderText(_libraryFolder, _libraryProjects, 'Dokumente') : '';
      if (_librarySearch) {
        empty.textContent = `Nichts gefunden für „${_librarySearch}“.`;
      } else if (folderEmpty) {
        empty.classList.add('doclib-folder-empty');
        empty.textContent = folderEmpty;
      } else {
        // Leerer Zustand: ein Satz und die Hauptaktion (AGENTS Oberfläche 3).
        empty.classList.add('doclib-empty-start');
        empty.innerHTML = '<span class="doclib-empty-icon" aria-hidden="true">❡</span><h2>Noch keine Dokumente</h2><p>Hier liegen deine Texte, PDFs und Tabellen.</p>'
          + '<button type="button" class="doclib-action doclib-action-main" data-doclib-first>Erstes Dokument schreiben</button>';
        empty.querySelector('[data-doclib-first]').addEventListener('click', () => document.getElementById('doclib-create-btn')?.click());
      }
      grid.appendChild(empty);
      return;
    }
    _maybeCascadeGrid(grid, 'documents');

    const shown = _libraryDocs.slice(0, _docsVisibleLimit);
    for (const doc of shown) {
      grid.appendChild(libraryCreateCard(doc));
    }
    // More rows come by themselves near the end of the list (scroll listener below); the button is the same
    // step for keyboard and screen reader, at the end of the list, never over it.
    const shownCount = shown.length;
    if (shownCount < _libraryTotal) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'doclib-more doclib-inline-load-more';
      btn.id = 'doclib-docs-load-more';
      btn.textContent = `Weitere zeigen (${shownCount} von ${_libraryTotal})`;
      btn.addEventListener('click', async () => {
        _docsVisibleLimit += 50;
        // Need more than we've fetched? pull the next server page first.
        if (_docsVisibleLimit > _libraryDocs.length && _libraryDocs.length < _libraryTotal) {
          _libraryOffset = _libraryDocs.length;
          await libraryFetch(true);  // appends + re-renders
        } else {
          libraryRenderGrid();
        }
      });
      grid.appendChild(btn);
    }
    grid.scrollTop = top;
    libraryFocusRow(focused);
  }

  // Infinite scroll for the library (mobile + desktop), covering EVERY tab —
  // Documents, Chats, Archive all render a `.doclib-inline-load-more`
  // button (regenerated fresh each render). A capture-phase scroll listener
  // catches whichever element actually scrolls and, when the visible button
  // nears the viewport bottom, clicks it — reusing each tab's own load logic.
  // We mark a button once clicked so the SAME instance can't double-fire (the
  // next render makes a fresh, unmarked one), which is safe for both the sync
  // reveal tab (Chats) and the async fetch tabs (Documents/Archive).
  if (!_libScrollBound) {
    _libScrollBound = true;
    let _tick = false;
    const _maybeAutoLoad = () => {
      _tick = false;
      if (!_libraryOpen) return;
      for (const btn of document.querySelectorAll('.doclib-inline-load-more')) {
        if (btn.dataset.autoLoaded) continue;
        if (!btn.offsetParent) continue;   // inactive tab (hidden)
        if (btn.getBoundingClientRect().top > window.innerHeight + 600) continue;
        btn.dataset.autoLoaded = '1';
        btn.click();
        break;   // one load per scroll tick
      }
    };
    document.addEventListener('scroll', () => {
      if (_tick) return;
      _tick = true;
      requestAnimationFrame(_maybeAutoLoad);
    }, true);
  }

  // A file of the project: tapping shows it like a chat attachment; it stays a file, no document is made.
  function libraryFileCard(file) {
    const card = document.createElement('button');
    card.type = 'button';
    card.className = 'doclib-card memory-item doclib-row doclib-file-card';
    card.dataset.fileId = file.id;
    card.setAttribute('role', 'listitem');
    card.innerHTML = `<span class="doclib-row-main"><span class="doclib-row-icon" data-kind="file">${_rowIcon(_SHEET)}</span><span class="memory-item-title"></span></span>`
      + '<small class="doclib-file-kind doclib-row-place">Datei</small>';
    card.querySelector('.memory-item-title').textContent = file.title;
    card.setAttribute('aria-label', `Datei „${file.title}“ ansehen`);
    card.addEventListener('click', () => window.chatModule?.openAttachment?.({id: file.upload_id, name: file.title}, false));
    return card;
  }

  // Wie in üblichen Dateiablagen: am PC ein Kästchen je Zeile, Strg/Umschalt-Klick, Rechtsklick und Ziehen;
  // am Handy tippen zum Öffnen, lange drücken für das Menü.
  const _fineMouse = () => !!window.matchMedia?.('(hover: hover) and (pointer: fine)').matches;
  const _rowIcon = paths => `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
  const _SHEET = '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/>';
  const _ROW_ICONS = {
    text: _rowIcon(_SHEET + '<line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="14" y2="17"/>'),
    pdf: _rowIcon(_SHEET + '<path d="M8 17v-4h1.5a1.2 1.2 0 0 1 0 2.4H8"/><path d="M13 13v4"/><path d="M16 17v-4h2"/>'),
    table: _rowIcon('<rect x="3" y="4" width="18" height="16" rx="2"/><line x1="3" y1="10" x2="21" y2="10"/><line x1="3" y1="15" x2="21" y2="15"/><line x1="10" y1="4" x2="10" y2="20"/>'),
    code: _rowIcon(_SHEET + '<polyline points="10 13 8 15 10 17"/><polyline points="14 13 16 15 14 17"/>'),
    chat: _rowIcon('<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>'),
  };

  // Art eines Dokuments in Alltagsworten; Text ist der Normalfall und braucht kein Wort.
  function libraryKind(doc) {
    if (pdfSource(doc.preview)) return { icon: 'pdf', label: 'PDF' };
    if (doc.language === 'csv') return { icon: 'table', label: 'Tabelle' };
    if (!doc.language || ['text', 'markdown'].includes(doc.language)) return { icon: 'text', label: '' };
    return { icon: 'code', label: doc.language };
  }

  // „vor 2 Tagen“ in der ersten Woche, danach das Datum.
  function libraryWhen(iso) {
    const date = new Date(iso);
    if (!iso || Number.isNaN(date.getTime())) return { short: '', full: '' };
    const full = date.toLocaleString('de-DE', { day: 'numeric', month: 'long', year: 'numeric', hour: '2-digit', minute: '2-digit' });
    if (Date.now() - date.getTime() < 7 * 86400000) return { short: relativeTime(iso), full };
    const sameYear = date.getFullYear() === new Date().getFullYear();
    return { short: date.toLocaleDateString('de-DE', { day: 'numeric', month: 'short', ...(sameYear ? {} : { year: 'numeric' }) }), full };
  }

  const libraryTitle = doc => (doc.title && doc.title !== 'Untitled' ? doc.title : 'Ohne Titel');
  const librarySelectedDocs = () => _libraryDocs.filter(doc => _librarySelectedIds.has(doc.id));

  // Auswahl einer Zeile: das erste Kästchen schaltet die Auswahl ein, das letzte wieder aus (außer nach „Auswählen“).
  function librarySetSelected(id, on, { range = false } = {}) {
    if (!_librarySelectMode) libraryEnterSelectMode({ implicit: true });
    const ids = _libraryDocs.slice(0, _docsVisibleLimit).map(doc => doc.id);
    const from = ids.indexOf(_libraryAnchorId), to = ids.indexOf(id);
    if (range && from >= 0 && to >= 0) {
      for (const each of ids.slice(Math.min(from, to), Math.max(from, to) + 1)) _librarySelectedIds.add(each);
    } else if (on) {
      _librarySelectedIds.add(id);
    } else {
      _librarySelectedIds.delete(id);
    }
    _libraryAnchorId = id;
    if (!_librarySelectedIds.size && _librarySelectImplicit) { libraryExitSelectMode(); return; }
    libraryUpdateBulkCount();
    libraryRenderGrid();
  }

  // Eine Zeile in „Alle Chats“, Archiv und Papierkorb, gebaut wie eine Dokumentzeile.
  function libraryRow({ kind, title, place = [], date = '', checked = null, onCheck, open, menu, buttons = [] }) {
    const card = document.createElement('div');
    card.className = 'memory-item doclib-row doclib-chat-row';
    card.setAttribute('role', 'listitem');
    let box = null;
    if (checked !== null) {
      box = document.createElement('input');
      box.type = 'checkbox';
      box.className = 'memory-select-cb';
      box.checked = checked;
      box.setAttribute('aria-label', `„${title}“ auswählen`);
      box.addEventListener('click', event => event.stopPropagation());
      box.addEventListener('change', () => onCheck(box.checked));
      card.appendChild(box);
    }
    const content = document.createElement('div');
    content.className = 'doclib-row-main';
    content.tabIndex = 0;
    content.setAttribute('role', 'button');
    content.innerHTML = `<span class="doclib-row-icon" data-kind="${kind}">${_ROW_ICONS[kind]}</span><span class="memory-item-title"></span>`;
    content.querySelector('.memory-item-title').textContent = title;
    card.appendChild(content);
    const meta = document.createElement('div');
    meta.className = 'memory-item-meta doclib-row-place';
    place.filter(Boolean).forEach((piece, index) => {
      if (index) meta.append(' · ');
      const span = document.createElement('span');
      span.append(piece);
      meta.append(span);
    });
    const when = document.createElement('span');
    when.className = 'doclib-row-date';
    when.textContent = date;
    const actions = document.createElement('div');
    actions.className = 'memory-item-actions doclib-card-menu-wrap';
    const more = document.createElement('button');
    more.type = 'button';
    more.className = 'memory-item-btn';
    more.title = 'Aktionen';
    more.setAttribute('aria-label', `Aktionen für „${title}“`);
    more.textContent = '⋯';
    if (menu) {
      more.addEventListener('click', event => { event.stopPropagation(); menu(more); });
      actions.append(...buttons, more);
    } else actions.append(...buttons);
    card.append(meta, when, actions);
    const activate = () => {
      if (box) { box.checked = !box.checked; onCheck(box.checked); }
      else open(more);
    };
    card.addEventListener('click', event => {
      if (card._suppressNextClick) { card._suppressNextClick = false; return; }
      if (event.target.closest('.memory-item-actions, input')) return;
      event.stopPropagation();  // a menu that this click opens must not be closed by it
      activate();
    });
    content.addEventListener('keydown', event => {
      if (!['Enter', ' '].includes(event.key)) return;
      event.preventDefault();
      activate();
    });
    if (menu) {
      card.addEventListener('contextmenu', event => {
        if (event.target.closest('input, a')) return;
        event.preventDefault();
        menu(more, { x: event.clientX, y: event.clientY });
      });
      _attachLongPressMenu(card, '.memory-item-btn');
    }
    return card;
  }

  function libraryEmpty(grid, text) {
    const empty = document.createElement('div');
    empty.className = 'doclib-empty';
    empty.textContent = text;
    grid.replaceChildren(empty);
  }

  function libraryCreateCard(doc) {
    const card = document.createElement('div');
    card.className = 'doclib-card memory-item doclib-row';
    card.dataset.docId = doc.id;
    card.setAttribute('role', 'listitem');
    const title = libraryTitle(doc);
    const selected = _librarySelectedIds.has(doc.id);
    card.classList.toggle('selected', selected);

    if (_librarySelectMode || _fineMouse()) {
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.className = 'memory-select-cb';
      cb.checked = selected;
      cb.setAttribute('aria-label', `„${title}“ auswählen`);
      cb.addEventListener('click', event => {
        event.stopPropagation();
        librarySetSelected(doc.id, cb.checked, { range: event.shiftKey });
      });
      card.appendChild(cb);
    }

    const kind = libraryKind(doc);
    const content = document.createElement('div');
    content.className = 'doclib-row-main';
    content.tabIndex = 0;
    content.setAttribute('role', 'button');
    content.innerHTML = `<span class="doclib-row-icon" data-kind="${kind.icon}">${_ROW_ICONS[kind.icon]}</span>`
      + `<span class="memory-item-title">${_hlSearch(title)}</span>`;
    card.appendChild(content);

    // Wo es liegt und was es ist: Bereich oder Projekt, Chat, aus dem es stammt, Art.
    const meta = document.createElement('div');
    meta.className = 'memory-item-meta doclib-row-place';
    const _esc = (s) => uiModule.esc(String(s || ''));
    const pieces = [];
    if (doc.session_name && doc.created_in_chat) pieces.push(`<span title="Von MyAI in diesem Chat geschrieben">${_esc(doc.session_name)}</span>`);
    if (kind.label) pieces.push(`<span>${_esc(kind.label)}</span>`);
    meta.innerHTML = pieces.join('<span class="doclib-row-dot">\u00b7</span>');
    const tag = projectTag(doc.project_id, _libraryProjects, _librarySearch ? FOLDER_ALL : _libraryFolder);
    if (tag) meta.insertAdjacentHTML('afterbegin', tag);
    // A document of a Vorhaben carries its package's area (sign and name), never a project mark.
    const area = doc.project_area && areaMark(doc.project_area, doc.project_name);
    if (area) meta.prepend(area);
    card.appendChild(meta);

    const when = libraryWhen(doc.updated_at);
    const date = document.createElement('span');
    date.className = 'doclib-row-date';
    date.textContent = when.short;
    date.title = when.full ? `Zuletzt geändert: ${when.full}` : '';
    card.appendChild(date);

    const actions = document.createElement('div');
    actions.className = 'memory-item-actions doclib-card-menu-wrap';
    const menuBtn = document.createElement('button');
    menuBtn.type = 'button';
    menuBtn.className = 'memory-item-btn';
    menuBtn.title = 'Aktionen';
    menuBtn.setAttribute('aria-label', `Aktionen für „${title}“`);
    menuBtn.textContent = '⋯';
    const openMenu = at => showDocumentActions(doc, menuBtn, {
      archived: _libraryArchivedView,
      at,
      onSelect: () => librarySetSelected(doc.id, true),
    });
    menuBtn.addEventListener('click', event => {
      event.stopPropagation();
      openMenu();
    });
    actions.append(menuBtn);
    card.append(actions);
    // Ablage Teil E: the copy in the MyAI-Ordner (code only) was changed outside MyAI.
    if (doc.changed_outside) card.appendChild(libraryOutsideLine(doc));

    const open = () => {
      if (_librarySelectMode) librarySetSelected(doc.id, !_librarySelectedIds.has(doc.id));
      else void libraryOpenDocument(doc);
    };
    card.addEventListener('click', event => {
      if (card._suppressNextClick) { card._suppressNextClick = false; return; }
      if (event.shiftKey || event.ctrlKey || event.metaKey) {
        event.preventDefault();
        librarySetSelected(doc.id, event.shiftKey || !_librarySelectedIds.has(doc.id), { range: event.shiftKey });
        return;
      }
      open();
    });
    // Rechtsklick: dasselbe Menü wie „⋯“, an der Maus; auf einer Mehrfachauswahl gilt es für alle gewählten.
    card.addEventListener('contextmenu', event => {
      if (event.target.closest('input, a')) return;
      event.preventDefault();
      const at = { x: event.clientX, y: event.clientY };
      if (_librarySelectedIds.size > 1 && _librarySelectedIds.has(doc.id)) libraryBulkMenu(menuBtn, at);
      else openMenu(at);
    });
    card.addEventListener('keydown', event => {
      if (event.target !== content) return;
      const step = { ArrowDown: 'nextElementSibling', ArrowUp: 'previousElementSibling' }[event.key];
      if (step) {
        event.preventDefault();
        card[step]?.querySelector?.('.doclib-row-main')?.focus();
      } else if (['Enter', ' '].includes(event.key)) {
        event.preventDefault();
        open();
      } else if (event.key === 'Delete') {
        event.preventDefault();
        // Gehört die Zeile zu einer Auswahl, gilt „Entf“ für alle gewählten.
        if (_librarySelectedIds.has(doc.id)) { void libraryBulkDelete(); return; }
        const next = (card.nextElementSibling || card.previousElementSibling)?.dataset?.docId;
        void libraryDeleteSingle(doc).then(() => libraryFocusRow(next));
      } else if (event.key === 'F2') {
        event.preventDefault();
        void libraryRename(doc);
      } else if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) {
        event.preventDefault();
        openMenu();
      }
    });
    if (_fineMouse() && !_libraryArchivedView) {
      card.draggable = true;
      card.addEventListener('dragstart', event => {
        _libraryDragIds = _librarySelectedIds.has(doc.id) ? [..._librarySelectedIds] : [doc.id];
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', _libraryDragIds.length === 1 ? title : `${_libraryDragIds.length} Dokumente`);
        document.getElementById('doclib-modal')?.classList.add('doclib-dragging');
      });
      card.addEventListener('dragend', () => {
        _libraryDragIds = null;
        document.getElementById('doclib-modal')?.classList.remove('doclib-dragging');
        document.querySelectorAll('.doclib-drop').forEach(node => node.classList.remove('doclib-drop'));
      });
    }
    _attachLongPressMenu(card, '.memory-item-btn');
    return card;
  }

  function libraryFocusRow(docId) {
    if (!docId) return;
    document.querySelector(`#doclib-grid .doclib-card[data-doc-id="${CSS.escape(String(docId))}"] .doclib-row-main`)?.focus();
  }

  // Ein Ziel für gezogene Dokumente: ein Projekt, „Ohne Projekt“ oder der Papierkorb.
  function libraryDropTarget(node, onDrop) {
    node.addEventListener('dragover', event => {
      if (!_libraryDragIds) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = 'move';
      node.classList.add('doclib-drop');
    });
    node.addEventListener('dragleave', () => node.classList.remove('doclib-drop'));
    node.addEventListener('drop', event => {
      if (!_libraryDragIds) return;
      event.preventDefault();
      node.classList.remove('doclib-drop');
      const docs = _libraryDocs.filter(doc => _libraryDragIds.includes(doc.id));
      _libraryDragIds = null;
      void onDrop(docs);
    });
  }

  // „Umbenennen“ (auch F2): ein offenes Dokument benennt sein Schreibfenster um, damit dort nichts verloren geht.
  async function libraryRename(doc, onChange = libraryFetch) {
    const old = doc.title && doc.title !== 'Untitled' ? doc.title : '';
    const typed = await uiModule.styledPrompt('', {
      title: 'Umbenennen', defaultValue: old, placeholder: 'Name des Dokuments', confirmText: 'Umbenennen', maxLength: 200,
    });
    const title = (typed || '').trim();
    if (!title || title === old) return;
    const rename = async (name, revision) => {
      if (window.documentModule?.isDocumentOpen?.(doc.id)) return _renameDocument(doc.id, name);
      const res = await fetch(`${API_BASE}/api/document/${encodeURIComponent(doc.id)}`, {
        method: 'PATCH', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: name, ...(revision ? { expected_revision: revision } : {}) }),
      });
      if (res.status === 409) throw new Error('Das Dokument wurde gerade woanders geändert. Bitte noch einmal versuchen.');
      if (!res.ok) throw new Error('Umbenennen hat nicht geklappt.');
      return (await res.json()).revision;
    };
    let revision;
    try {
      revision = await rename(title, doc.revision);
    } catch (e) {
      uiModule.showError(e.message || 'Umbenennen hat nicht geklappt.');
      return;
    }
    await onChange(false);
    uiModule.showUndoToast(`Heißt jetzt „${title}“`, async () => {
      try { await rename(old || 'Ohne Titel', revision); } catch (e) { uiModule.showError(e.message); return; }
      await onChange(false);
    });
  }

  // Reihenfolge wie in üblichen Dateiablagen: erst das Häufige (umbenennen, kopieren, verschieben, herunterladen),
  // dann das Besondere, zuletzt Archivieren und Löschen.
  export function showDocumentActions(doc, anchor, { archived = !!doc.archived, onSelect, extra = [], prepare, onChange, at } = {}) {
    const withCurrent = action => async () => {
      const current = prepare ? await prepare() : doc;
      if (current) return action(current);
    };
    // Paket 18: ein Dokument mit dem gemeinsamen Aufbau führt als Kopie weiter (Analyse → Plan → Arbeitsauftrag → Bericht).
    const next = naechsteArt(formArt(doc.content ?? doc.preview ?? ''));
    const isPdf = !!(doc.isPdf || pdfSource(doc.content ?? doc.preview));
    // „Aussehen von Word und PDF“ gehört dem Projekt: nur Texte, die in einem Projekt oder Vorhaben liegen (kein PDF).
    const look = !isPdf && isMarkdown(doc.language) ? doc.project_id || doc.projectId || '' : '';
    _showLibDropdown(anchor, [
      ...(next ? [{ label: `Als ${next} weiterführen`, action: withCurrent(current => libraryContinueAs(current, next)) }] : []),
      ...(archived ? [] : [{ label: 'Umbenennen', icon: 'rename', action: withCurrent(current => libraryRename(current, onChange)) }]),
      { label: 'Kopie anlegen', icon: 'clone', action: withCurrent(libraryImportDocument) },
      { label: 'In Projekt verschieben', icon: 'project', action: () => libraryMoveToProject([doc]) },
      { label: 'Herunterladen', icon: 'download', action: withCurrent(current => downloadDocument(current, currentAnchor(anchor, doc.id))) },
      ...(archived || !(isPdf || isMarkdown(doc.language)) ? [] : [{ label: isPdf ? 'Unterschreiben' : 'Als PDF unterschreiben', icon: 'sign',
        action: withCurrent(current => (isPdf ? librarySignDocument(current.id) : librarySignText(current))) }]),
      ...(doc.in_folder ? [{ label: 'Im Ordner zeigen', icon: 'open', action: () => libraryShowInFolder(doc) }] : []),
      ...extra,
      // B20: an automation looks at it regularly; the form opens filled in (myaiAutomations.js), nothing is saved yet.
      ...(archived ? [] : [{ label: 'Auf Änderungen achten', icon: 'watch', action: () => {
        closeLibrary();
        window.dispatchEvent(new CustomEvent('myai:watch-item', { detail: { kind: 'document', title: doc.title && doc.title !== 'Untitled' ? doc.title : '' } }));
      } }]),
      ...(look ? [{ label: 'Aussehen von Word und PDF', icon: 'look', action: async () => (await import('./documentLook.js?v=20261223v51')).openLookSheet({ projectId: look }) }] : []),
      { label: archived ? 'Zurückholen' : 'Archivieren', icon: archived ? 'restore' : 'archive',
        action: withCurrent(current => libraryArchiveSingle(current, !archived, onChange)) },
      { label: 'Löschen', icon: 'delete', danger: true, action: withCurrent(current => libraryDeleteSingle(current, onChange)) },
    ], { onSelect, at });
  }

  // „Im Ordner zeigen“ (Ablage Teil E): the system's file manager opens with the document's copy marked.
  async function libraryShowInFolder(doc) {
    const res = await fetch(`${API_BASE}/api/document/${encodeURIComponent(doc.id)}/show`, {
      method: 'POST', credentials: 'same-origin',
    });
    if (res.ok) return;
    const body = await res.json().catch(() => ({}));
    uiModule?.showError(typeof body.detail === 'string' ? body.detail : 'Der Ordner lässt sich nicht öffnen.');
  }

  // „Außerhalb geändert – als neue Fassung übernehmen?“: the copy's text becomes the document's next version;
  // „Rückgängig“ brings back the version from before (its copy in the folder follows).
  function libraryOutsideLine(doc) {
    const line = document.createElement('div');
    line.className = 'doclib-outside';
    line.dataset.outside = doc.id;
    const text = document.createElement('span');
    text.textContent = 'Außerhalb geändert – als neue Fassung übernehmen?';
    const take = document.createElement('button');
    take.type = 'button';
    take.className = 'myai-project-btn';
    take.textContent = 'Übernehmen';
    take.addEventListener('click', event => {
      event.stopPropagation();
      void libraryTakeOutside(doc, take);
    });
    line.append(text, take);
    return line;
  }

  async function libraryTakeOutside(doc, button) {
    const post = (path, revision) => fetch(`${API_BASE}/api/document/${encodeURIComponent(doc.id)}/${path}`, {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ expected_revision: revision }),
    });
    button.disabled = true;
    const res = await post('outside', doc.revision);
    const taken = await res.json().catch(() => ({}));
    if (!res.ok) {
      button.disabled = false;
      uiModule?.showError(typeof taken.detail === 'string' ? taken.detail : 'Übernehmen hat nicht geklappt.');
      return;
    }
    await libraryFetch();
    const title = (doc.title || '').trim() || 'Dokument';
    uiModule?.showUndoToast(`„${title}“ hat jetzt die Fassung von außen`, async () => {
      const back = await post(`restore/${encodeURIComponent(taken.undo_version)}`, taken.revision);
      if (!back.ok) { uiModule.showError('Rückgängig hat nicht geklappt.'); return; }
      await libraryFetch();
    });
  }

  async function libraryPdfFile(full) {
    const uploadId = pdfSource(full.current_content);
    if (!uploadId) return null;
    const res = await fetch(`${API_BASE}/api/upload/${encodeURIComponent(uploadId)}`);
    if (!res.ok) throw new Error('Das PDF ließ sich nicht laden');
    return { blob: await res.blob(), name: `${downloadName(String(full.title || '').replace(/\.pdf$/i, ''), 'Dokument')}.pdf` };
  }

  // „Herunterladen“ (Daten verwalten, Paket 2): Word, PDF or Text; a PDF document as its PDF or its text.
  export async function downloadDocument(doc, anchor) {
    let full;
    try {
      const res = await fetch(`${API_BASE}/api/document/${encodeURIComponent(doc.id)}`);
      if (!res.ok) throw new Error('Hat nicht geklappt');
      full = await res.json();
    } catch {
      if (uiModule) uiModule.showError('Das Dokument konnte nicht heruntergeladen werden.');
      return;
    }
    const title = full.title && full.title !== 'Untitled' ? full.title : '';
    if (pdfSource(full.current_content)) {
      downloadMenu(anchor, [
        { label: 'PDF', run: async () => { const pdf = await libraryPdfFile(full); saveFile(pdf.blob, pdf.name); } },
        { label: 'Text', run: () => saveFile(new Blob([pdfText(full.current_content) + '\n'], { type: 'text/plain;charset=utf-8' }),
          `${downloadName(title.replace(/\.pdf$/i, ''), 'Dokument')}.txt`) },
      ]);
      return;
    }
    documentMenu(anchor, () => ({ title, content: full.current_content || '', language: full.language,
      fassung: full.version_count, datum: full.updated_at, projectId: full.project_id || '' }), full.language);
  }

  window.addEventListener('myai:pdf-saved', () => { if (_libraryOpen) void libraryFetch(false); });
  // „Alle Chats“ lists the unsent new chats too (sessions.js); it draws again when they change.
  let _redrawChats = null;
  window.addEventListener('myai:pending-chats', () => { if (_libraryOpen) _redrawChats?.(); });

  // Das Dokument bekommt seinen Reiter; die Liste bleibt als Reiter daneben (myaiTabs.js).
  function libraryOpenDocument(doc) {
    return _loadDocument(doc.id);
  }

  // A PDF becomes a document: the server keeps the file and its readable text as one; „Öffnen“ shows it for
  // filling and signing. project: the open project folder (libraryNewItemProject).
  async function libraryImportPdf(file, project) {
    const form = new FormData();
    form.append('file', file, file.name);
    if (project) form.append('project_id', project);
    const res = await fetch(`${API_BASE}/api/documents/import-pdf`, { method: 'POST', body: form });
    const data = await res.json().catch(() => null);
    if (!res.ok || !data?.id) throw new Error(typeof data?.detail === 'string' ? data.detail : 'Das PDF konnte nicht gelesen werden.');
    return data;
  }

  // „Scannen“: the pages become a document right here, no chat needed; then MyAI offers to sign it.
  async function libraryScan() {
    const project = libraryNewItemProject();
    try {
      const { openScan } = await import('./myaiScan.js?v=20261223v51');
      await openScan({
        camera: canTakePhotos(),
        save: file => libraryImportPdf(file, project),
        onSaved: async doc => {
          if (_libraryOpen) void libraryFetch(false);
          if (await uiModule.styledConfirm('Jetzt unterschreiben?', {
            title: `„${doc.title}“ gespeichert`, confirmText: 'Unterschreiben', cancelText: 'Fertig',
          })) librarySignDocument(doc.id);
        },
      });
    } catch {
      uiModule.showError('Scannen konnte nicht geöffnet werden. Bitte die Seite neu laden.');
    }
  }

  function librarySignDocument(id) {
    return _loadDocument(id, { sign: true });
  }

  // „Als PDF unterschreiben“: aus dem Text wird ein PDF, das sich gleich zum Unterschreiben öffnet. Bleiben soll nur die
  // unterschriebene Kopie; das PDF dazwischen geht beim Schließen in den Papierkorb. Der Text bleibt, wie er ist.
  const _signDrafts = new Map();
  async function librarySignText(doc) {
    try {
      const res = await fetch(`${API_BASE}/api/document/${encodeURIComponent(doc.id)}`, { cache: 'no-store' });
      if (!res.ok) throw new Error('Das Dokument ließ sich nicht laden.');
      const full = await res.json();
      const { blob, name } = await documentPdf(() => ({ title: full.title && full.title !== 'Untitled' ? full.title : '', content: full.current_content || '',
        language: full.language, fassung: full.version_count, datum: full.updated_at, projectId: full.project_id || '' }), full.language);
      const pdf = await libraryImportPdf(new File([blob], name, { type: 'application/pdf' }), full.project_id || '');
      _signDrafts.set(pdf.id, pdf.revision);
      librarySignDocument(pdf.id);
    } catch (e) {
      uiModule.showError(e.message || 'Daraus ließ sich kein PDF machen.');
    }
  }
  window.addEventListener('myai:pdf-closed', ({ detail }) => {
    if (!_signDrafts.has(detail.id)) return;
    const revision = _signDrafts.get(detail.id);
    _signDrafts.delete(detail.id);
    removeDocument(detail.id, revision).catch(() => {}).finally(() => { if (_libraryOpen) void libraryFetch(false); });
  });

  // „Als Plan weiterführen“: eine Kopie in der nächsten Art; die Vorlage bleibt als Beleg lesbar, alle Stellen und
  // Quellenzeilen gehen unverändert mit (documentForm.js, alsArt).
  async function libraryContinueAs(doc, art) {
    try {
      const read = await fetch(`${API_BASE}/api/document/${encodeURIComponent(doc.id)}`, { credentials: 'same-origin', cache: 'no-store' });
      if (!read.ok) throw new Error('Das Dokument ließ sich nicht laden');
      const src = await read.json();
      const copy = alsArt(src.current_content || '', art, { titel: src.title });
      const res = await fetch(`${API_BASE}/api/document`, {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: copy.title, language: 'markdown', content: copy.text,
          ...(src.project_id ? { project_id: src.project_id } : {}), ...(src.session_id ? { session_id: src.session_id } : {}) }),
      });
      if (!res.ok) throw new Error('Das Dokument ließ sich nicht anlegen');
      _injectFreshDoc(await res.json());
      uiModule?.showToast(`${art} „${copy.title}“ angelegt. Das Original bleibt.`);
      return true;
    } catch (e) {
      console.error('Failed to continue document:', e);
      uiModule?.showError(`Das Dokument ließ sich nicht als ${art} weiterführen.`);
      return false;
    }
  }

  // Namen der Dokumente im selben Vorhaben (none: ohne Vorhaben), die zum Stamm passen. Fehler: keine Namen,
  // der Name bleibt dann nur gegen die Sitzung geprüft.
  async function libraryTitlesIn(projectId, root) {
    try {
      const params = new URLSearchParams({ project: projectId || 'none', search: root, limit: '50' });
      const res = await fetch(`${API_BASE}/api/documents/library?${params}`, { credentials: 'same-origin', cache: 'no-store' });
      if (!res.ok) return [];
      const data = await res.json();
      return (data.documents || []).map(item => item.title).filter(Boolean);
    } catch {
      return [];
    }
  }

  /** Copy a document: into the open chat, otherwise on its own. A copy never needs a chat of its own. */
  async function libraryImportDocument(doc) {
    const sessionId = sessionModule?.getCurrentSessionId() || null;
    try {
      // Fetch full content of the source document
      const srcRes = await fetch(`${API_BASE}/api/document/${doc.id}`);
      if (!srcRes.ok) throw new Error('Das Dokument ließ sich nicht laden');
      const src = await srcRes.json();

      // „Plan Plakate (2)“: der Name ist im selben Vorhaben frei (oder in der Chat-Sitzung, wie bisher).
      const sourceTitle = src.title || doc.title || 'Ohne Titel';
      const existingTitles = new Set([sourceTitle]);
      for (const [, d] of _getDocs()) {
        if (d.sessionId === sessionId && d.title) existingTitles.add(d.title);
      }
      const sameProject = await libraryTitlesIn(src.project_id, sourceTitle.replace(/\s*\(\d+\)$/, ''));
      sameProject.forEach(title => existingTitles.add(title));
      const baseTitle = kopieTitel(sourceTitle, existingTitles);

      const res = await fetch(`${API_BASE}/api/document`, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          session_id: sessionId,
          // The copy stays in the source's Vorhaben (none stays none), whatever chat it lands in.
          project_id: src.project_id || null,
          title: baseTitle,
          // Preserve the source's type; default to markdown when unknown
          // (the backend also sniffs, but this keeps the tab label correct).
          language: src.language || doc.language || 'markdown',
          content: src.current_content || '',
        }),
      });
      if (!res.ok) throw new Error('Das Dokument ließ sich nicht anlegen');
      const created = await res.json();
      _injectFreshDoc(created);
      if (uiModule) uiModule.showToast(sessionId ? 'Kopie im Chat angelegt' : 'Kopie angelegt');
      return true;
    } catch (e) {
      console.error('Failed to import document:', e);
      if (uiModule) uiModule.showError('Dokument konnte nicht übernommen werden');
      return false;
    }
  }

  // ---- Library bulk operations ----

  function libraryEnterSelectMode({ implicit = false } = {}) {
    _librarySelectMode = true;
    _librarySelectImplicit = implicit;
    _librarySelectedIds.clear();
    const bulkBar = document.getElementById('doclib-bulk-bar');
    const selectBtn = document.getElementById('doclib-select-btn');
    if (bulkBar) bulkBar.classList.remove('hidden');
    if (selectBtn) selectBtn.classList.add('hidden');
    libraryUpdateBulkCount();
    if (!implicit) libraryRenderGrid();
  }

  function libraryExitSelectMode() {
    _librarySelectMode = false;
    _librarySelectImplicit = false;
    _libraryAnchorId = null;
    _librarySelectedIds.clear();
    const bulkBar = document.getElementById('doclib-bulk-bar');
    const selectBtn = document.getElementById('doclib-select-btn');
    const selectAll = document.getElementById('doclib-select-all');
    if (bulkBar) bulkBar.classList.add('hidden');
    if (selectBtn) selectBtn.classList.remove('hidden');
    if (selectAll) selectAll.checked = false;
    libraryRenderGrid();
  }

  function libraryToggleSelectAll() {
    const selectAllEl = document.getElementById('doclib-select-all');
    if (!selectAllEl) return;
    if (selectAllEl.checked) {
      _libraryDocs.forEach(d => _librarySelectedIds.add(d.id));
    } else {
      _librarySelectedIds.clear();
    }
    _librarySelectImplicit = false;
    libraryUpdateBulkCount();
    libraryRenderGrid();
  }

  function libraryUpdateBulkCount() {
    const count = _librarySelectedIds.size;
    const countEl = document.getElementById('doclib-selected-count');
    if (countEl) countEl.textContent = `${count} ausgewählt`;
    const selectAll = document.getElementById('doclib-select-all');
    if (selectAll) selectAll.checked = count > 0 && _libraryDocs.every(doc => _librarySelectedIds.has(doc.id));
    document.querySelectorAll('#doclib-bulk-bar .doclib-bulk-buttons button:not(#doclib-bulk-cancel)').forEach(button => { button.disabled = !count; });
  }

  // Was für die Auswahl sonst noch geht (das Häufige steht als Knopf in der Leiste).
  function libraryBulkMenu(anchor, at) {
    _showLibDropdown(anchor, [
      { label: 'In Projekt verschieben', icon: 'project', action: () => libraryMoveToProject(librarySelectedDocs()) },
      { label: 'Herunterladen', icon: 'download', action: libraryBulkExport },
      { label: 'Kopie anlegen', icon: 'clone', action: libraryBulkClone },
      { label: _libraryArchivedView ? 'Zurückholen' : 'Archivieren', icon: _libraryArchivedView ? 'restore' : 'archive', action: libraryBulkArchive },
      { label: 'Löschen', icon: 'delete', danger: true, action: libraryBulkDelete },
    ], { at });
  }

  // What was typed last in an open document is stored before it leaves; false: that did not work, so it stays.
  async function storeOpenDocument(doc) {
    const documents = window.documentModule;
    if (!documents?.isDocumentOpen?.(doc.id)) return doc;
    if (!await documents.releaseTabDocument(doc.id)) return false;
    const read = await fetch(`${API_BASE}/api/document/${doc.id}`, { cache: 'no-store', credentials: 'same-origin' });
    return read.ok ? { ...doc, revision: (await read.json()).revision } : false;
  }

  // Laien-Klicktest D6: „Löschen“ acts at once; the message offers „Rückgängig“.
  async function libraryDeleteSingle(doc, onChange = libraryFetch) {
    if (!doc?.id || !doc.revision) {
      if (uiModule) uiModule.showError('Bitte die Dokumentliste neu laden und dann löschen.');
      return;
    }
    const stored = await storeOpenDocument(doc).catch(() => false);
    if (!stored) {
      uiModule?.showError('Deine letzten Änderungen ließen sich nicht speichern. Das Dokument bleibt da.');
      return;
    }
    try {
      await deleteDocumentWithUndo(stored, { onRestored: () => onChange(false) });
    } catch (e) {
      if (uiModule) uiModule.showError(e.message);
      return;
    }
    window.documentModule?.forgetTabDocument(doc.id);
    libraryRemoveDocumentFromState(doc.id);
    libraryRenderGrid();
    if (onChange !== libraryFetch) onChange();
  }

  // „Archivieren“ or, in the archived view, „Zurückholen“ of one card; archiving offers „Rückgängig“.
  async function libraryArchiveSingle(doc, toArchived, onChange = libraryFetch) {
    const setArchived = archived => fetch(`${API_BASE}/api/document/${doc.id}/archive?archived=${archived}`, {
      method: 'POST', credentials: 'same-origin',
    }).then(res => { if (!res.ok) throw new Error(`HTTP ${res.status}`); });
    try {
      if (!await storeOpenDocument(doc)) throw new Error('not stored');
      await setArchived(toArchived);
    } catch {
      if (uiModule) uiModule.showError(toArchived ? 'Archivieren hat nicht geklappt.' : 'Zurückholen hat nicht geklappt.');
      return;
    }
    if (toArchived) window.documentModule?.forgetTabDocument(doc.id);
    // Drop it from the current view (it no longer belongs here) and refresh.
    libraryRemoveDocumentFromState(doc.id);
    libraryRenderGrid();
    if (onChange !== libraryFetch) onChange();
    if (!uiModule) return;
    const title = (doc.title || '').trim() || 'Dokument';
    if (!toArchived) { uiModule.showToast(`„${title}“ ist zurück in der Liste`); return; }
    uiModule.showUndoToast(`„${title}“ archiviert`, async () => {
      try { await setArchived(false); } catch { uiModule.showError('Zurückholen hat nicht geklappt.'); return; }
      await onChange(false);
    });
  }

  // Several at once: removed at once as well, „Rückgängig“ brings back every one that went (D6).
  async function libraryBulkDelete() {
    if (_librarySelectedIds.size === 0) return;
    const removed = [];
    let failed = 0;
    for (const id of _librarySelectedIds) {
      const doc = _libraryDocs.find(item => item.id === id);
      try {
        const stored = doc?.revision && await storeOpenDocument(doc);
        if (!stored) throw new Error('stale');
        removed.push({ id, revision: (await removeDocument(id, stored.revision)).revision });
        window.documentModule?.forgetTabDocument(id);
      } catch {
        failed++;
      }
    }

    for (const { id } of removed) {
      const card = document.querySelector(`.doclib-card[data-doc-id="${CSS.escape(String(id))}"]`);
      if (card) card.classList.add('doclib-card-deleting');
    }
    if (removed.length) await new Promise(r => setTimeout(r, 320));
    libraryExitSelectMode();
    await libraryFetch(false);
    if (!uiModule) return;
    const count = removed.length;
    const msg = `${count} ${count !== 1 ? 'Dokumente' : 'Dokument'} gelöscht` + (failed ? ` · ${failed} nicht (inzwischen geändert)` : '');
    if (!count) { uiModule.showError(msg); return; }
    uiModule.showUndoToast(msg, async () => {
      const back = await Promise.all(removed.map(({ id, revision }) => restoreDocument(id, revision).then(() => true, () => false)));
      await libraryFetch(false);
      const missing = back.filter(ok => !ok).length;
      if (missing) uiModule.showError(`${missing} ${missing !== 1 ? 'Dokumente sind' : 'Dokument ist'} inzwischen geändert und liegt im Papierkorb.`);
      else uiModule.showToast(count !== 1 ? `${count} Dokumente sind wieder da` : 'Das Dokument ist wieder da');
    });
  }

  async function libraryBulkArchive() {
    if (_librarySelectedIds.size === 0) return;
    const toArchived = !_libraryArchivedView;
    const ids = [..._librarySelectedIds];
    const setArchived = (id, archived) => fetch(`${API_BASE}/api/document/${id}/archive?archived=${archived}`, {
      method: 'POST', credentials: 'same-origin',
    }).then(res => res.ok, () => false);
    const results = await Promise.all(ids.map(async id => await storeOpenDocument({ id }).catch(() => false) && setArchived(id, toArchived)));
    const changed = ids.filter((_, index) => results[index]);
    if (toArchived) for (const id of changed) window.documentModule?.forgetTabDocument(id);
    const failed = ids.length - changed.length;
    libraryExitSelectMode();
    await libraryFetch(false);
    if (!uiModule) return;
    const verb = toArchived ? 'archiviert' : 'zurückgeholt';
    const msg = failed > 0 ? `${changed.length} ${verb} · ${failed} fehlgeschlagen` : `${changed.length} ${changed.length !== 1 ? 'Dokumente' : 'Dokument'} ${verb}`;
    if (failed > 0 || !toArchived) { (failed > 0 ? uiModule.showError : uiModule.showToast)(msg); return; }
    uiModule.showUndoToast(msg, async () => {
      await Promise.all(changed.map(id => setArchived(id, false)));
      await libraryFetch(false);
    });
  }

  // Bulk "Clone" — reuse libraryImportDocument for each selected doc.
  // It handles session resolution + a possible new-session creation once
  // (subsequent calls in the loop see the now-resolved session).
  async function libraryBulkClone() {
    if (_librarySelectedIds.size === 0) return;
    const ids = [..._librarySelectedIds];
    let done = 0, failed = 0;
    for (const id of ids) {
      const doc = _libraryDocs.find(d => d.id === id);
      if (!doc) { failed++; continue; }
      try {
        const ok = await libraryImportDocument(doc);
        if (ok === false) failed++; else done++;
      } catch { failed++; }
    }
    libraryExitSelectMode();
    if (uiModule) {
      const msg = failed > 0
        ? `${done} kopiert · ${failed} fehlgeschlagen`
        : `${done} ${done !== 1 ? 'Dokumente' : 'Dokument'} kopiert`;
      (failed > 0 ? uiModule.showError : uiModule.showToast)(msg);
    }
  }

  // Several documents at once: each in the format it is stored in, a PDF as its PDF; one message at the end.
  async function libraryBulkExport() {
    if (_librarySelectedIds.size === 0) return;
    const docs = await Promise.all([..._librarySelectedIds].map(async id => {
      try {
        const res = await fetch(`${API_BASE}/api/document/${encodeURIComponent(id)}`);
        return res.ok ? await res.json() : null;
      } catch (e) {
        console.error('Failed to export document:', id, e);
        return null;
      }
    }));
    const names = [];
    for (const doc of docs) {
      if (!doc) continue;
      const pdf = await libraryPdfFile(doc).catch(() => null);
      const [extension] = storedFormat(doc.language);
      const title = doc.title && doc.title !== 'Untitled' ? doc.title : '';
      names.push(pdf ? saveFile(pdf.blob, pdf.name, { quiet: true })
        : saveFile(new Blob([doc.current_content || ''], { type: 'text/plain;charset=utf-8' }), `${downloadName(title, 'Dokument')}${extension}`, { quiet: true }));
      // The browser may drop downloads that start in the same moment.
      await new Promise(resolve => setTimeout(resolve, 250));
    }
    if (names.length) tellSaved(names);
    else if (uiModule) uiModule.showError('Die Dokumente konnten nicht heruntergeladen werden.');
  }

  /** Lazy-load SheetJS for spreadsheet parsing */
  let _xlsxReady = null;
  function ensureXLSX() {
    if (_xlsxReady) return _xlsxReady;
    if (window.XLSX) return (_xlsxReady = Promise.resolve());
    _xlsxReady = new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = '/static/lib/xlsx.full.min.js';
      s.onload = resolve;
      s.onerror = () => reject(new Error('Die Excel-Unterstützung ließ sich nicht laden'));
      document.head.appendChild(s);
    });
    return _xlsxReady;
  }

  let _mammothReady = null;
  function ensureMammoth() {
    if (_mammothReady) return _mammothReady;
    if (window.mammoth) return (_mammothReady = Promise.resolve());
    _mammothReady = new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = '/static/lib/mammoth.browser.min.js';
      s.onload = resolve;
      s.onerror = () => reject(new Error('Die Word-Unterstützung ließ sich nicht laden'));
      document.head.appendChild(s);
    });
    return _mammothReady;
  }

  /** Convert HTML from mammoth to clean markdown */
  function htmlToMarkdown(html) {
    const doc = new DOMParser().parseFromString(html, 'text/html');
    let md = '';
    function walk(node) {
      if (node.nodeType === 3) { md += node.textContent; return; }
      if (node.nodeType !== 1) return;
      const tag = node.tagName.toLowerCase();
      if (tag === 'h1') { md += '\n# '; walkChildren(node); md += '\n'; }
      else if (tag === 'h2') { md += '\n## '; walkChildren(node); md += '\n'; }
      else if (tag === 'h3') { md += '\n### '; walkChildren(node); md += '\n'; }
      else if (tag === 'h4') { md += '\n#### '; walkChildren(node); md += '\n'; }
      else if (tag === 'strong' || tag === 'b') { md += '**'; walkChildren(node); md += '**'; }
      else if (tag === 'em' || tag === 'i') { md += '*'; walkChildren(node); md += '*'; }
      else if (tag === 'a') { md += '['; walkChildren(node); md += `](${node.href || ''})`; }
      else if (tag === 'br') { md += '\n'; }
      else if (tag === 'p') { md += '\n'; walkChildren(node); md += '\n'; }
      else if (tag === 'ul' || tag === 'ol') { md += '\n'; walkChildren(node); }
      else if (tag === 'li') {
        const parent = node.parentElement?.tagName?.toLowerCase();
        if (parent === 'ol') {
          const idx = Array.from(node.parentElement.children).indexOf(node) + 1;
          md += `${idx}. `;
        } else { md += '- '; }
        walkChildren(node);
        md += '\n';
      }
      else if (tag === 'table') { md += '\n'; convertTable(node); md += '\n'; }
      else if (tag === 'img') {
        // Skip embedded base64 images — they produce huge unreadable blobs
        const src = node.src || '';
        if (!src.startsWith('data:')) {
          md += `![${node.alt || ''}](${src})`;
        } else if (node.alt) {
          md += `*[image: ${node.alt}]*`;
        }
      }
      else { walkChildren(node); }
    }
    function walkChildren(node) { for (const child of node.childNodes) walk(child); }
    function convertTable(table) {
      const rows = table.querySelectorAll('tr');
      rows.forEach((tr, i) => {
        const cells = tr.querySelectorAll('th, td');
        md += '| ' + Array.from(cells).map(c => c.textContent.trim()).join(' | ') + ' |\n';
        if (i === 0) md += '| ' + Array.from(cells).map(() => '---').join(' | ') + ' |\n';
      });
    }
    walkChildren(doc.body);
    return md.replace(/\n{3,}/g, '\n\n').trim();
  }

  /** Read file contents — handles text, spreadsheet, and DOCX formats */
  async function readFileContent(file) {
    const name = file.name.toLowerCase();
    const isSpreadsheet = name.endsWith('.xlsx') || name.endsWith('.xls') || name.endsWith('.ods');
    const isDocx = name.endsWith('.docx');

    if (isSpreadsheet) {
      await ensureXLSX();
      const buf = await file.arrayBuffer();
      const wb = window.XLSX.read(buf, { type: 'array' });
      // Convert each sheet to CSV, join with a header per sheet
      const parts = [];
      for (const sheetName of wb.SheetNames) {
        if (wb.SheetNames.length > 1) parts.push(`# Sheet: ${sheetName}`);
        parts.push(window.XLSX.utils.sheet_to_csv(wb.Sheets[sheetName]));
      }
      return parts.join('\n\n');
    }

    if (isDocx) {
      await ensureMammoth();
      const buf = await file.arrayBuffer();
      const result = await window.mammoth.convertToHtml({ arrayBuffer: buf });
      return htmlToMarkdown(result.value);
    }

    // Plain text
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(reader.error);
      reader.readAsText(file);
    });
  }

  /** Import files from disk into the document library */
  async function libraryImportFiles(fileList) {
    const EXT_TO_LANG = {
      '.py': 'python', '.js': 'javascript', '.ts': 'typescript',
      '.html': 'html', '.htm': 'html', '.css': 'css', '.md': 'markdown',
      '.json': 'json', '.yml': 'yaml', '.yaml': 'yaml', '.sh': 'bash',
      '.bash': 'bash', '.sql': 'sql', '.rs': 'rust', '.go': 'go',
      '.java': 'java', '.c': 'c', '.cpp': 'cpp', '.h': 'c', '.hpp': 'cpp',
      '.rb': 'ruby', '.php': 'php', '.xml': 'xml',
      '.toml': 'toml', '.ini': 'ini', '.txt': '', '.log': '',
      '.cfg': 'ini', '.conf': 'ini', '.env': '', '.jsx': 'javascript',
      '.tsx': 'typescript', '.vue': 'html', '.svelte': 'html',
      '.scss': 'css', '.sass': 'css', '.less': 'css',
      '.csv': 'csv', '.tsv': 'csv',
      '.xlsx': 'csv', '.xls': 'csv', '.ods': 'csv',
      '.docx': 'markdown', '.doc': 'markdown',
    };

    let imported = 0;
    let failed = 0;
    let firstFailed = null;
    // Imported into an open project folder (or "Ohne Projekt"): they land there.
    const project = libraryNewItemProject();
    const projectField = project === undefined ? {} : { project_id: project };

    // Library imports aren't tied to a chat — the backend now accepts a
    // session-less "library" document, so no session_id is sent.
    for (const file of fileList) {
      try {
        const name = file.name;
        const dotIdx = name.lastIndexOf('.');
        const ext = dotIdx >= 0 ? name.slice(dotIdx).toLowerCase() : '';
        const baseTitle = dotIdx > 0 ? name.slice(0, dotIdx) : name;
        const language = EXT_TO_LANG[ext] !== undefined ? EXT_TO_LANG[ext] : null;

        const isSpreadsheet = ['.xlsx', '.xls', '.ods'].includes(ext);
        const isPdf = ext === '.pdf';

        if (isPdf) {
          await libraryImportPdf(file, project);
          imported++;
          continue;
        }

        if (isSpreadsheet) {
          // Multi-sheet: create one document per sheet
          await ensureXLSX();
          const buf = await file.arrayBuffer();
          const wb = window.XLSX.read(buf, { type: 'array' });
          for (const sheetName of wb.SheetNames) {
            const csv = window.XLSX.utils.sheet_to_csv(wb.Sheets[sheetName]);
            if (!csv.trim()) continue;
            const sheetTitle = wb.SheetNames.length > 1
              ? `${baseTitle} - ${sheetName}` : baseTitle;
            const res = await fetch(`${API_BASE}/api/document`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ title: sheetTitle, language: 'csv', content: csv, ...projectField }),
            });
            if (!res.ok) throw new Error('Server error');
          }
          imported++;
        } else {
          const content = await readFileContent(file);
          const res = await fetch(`${API_BASE}/api/document`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ title: baseTitle, language, content, ...projectField }),
          });
          if (!res.ok) throw new Error('Server error');
          imported++;
        }
      } catch (e) {
        console.error('Failed to import file:', file.name, e);
        // Der Grund in Alltagsworten (z. B. „Das PDF ist beschädigt …“); die erste Datei, die nicht ging, wird genannt.
        if (!failed) firstFailed = { name: file.name, reason: e?.message && e.message !== 'Server error' ? e.message : 'Die Datei ließ sich nicht speichern.' };
        failed++;
      }
    }

    const count = `${imported} ${imported !== 1 ? 'Dateien' : 'Datei'} hochgeladen`;
    const msg = !failed ? count
      : failed === 1 && !imported ? `„${firstFailed.name}“ wurde nicht hochgeladen: ${firstFailed.reason}`
        : `${count}, ${failed} nicht hochgeladen: ${firstFailed.reason}`;
    if (failed && uiModule) uiModule.showError(msg);
    else if (uiModule) uiModule.showToast(msg);
    await libraryFetch(false);
  }

  export function openLibrary(opts) {
    // OR1: Chats und Dokumente sind zwei getrennte Bereiche; die Fläche zeigt immer nur einen davon.
    const _singleSurface = opts?.chatHistoryOnly || opts?.tab === 'chats' ? 'chats' : 'documents';
    // A workspace switch can close the previous surface with an animation.
    // Remove that stale shell before mounting a dedicated Documents/History
    // view so duplicate #doclib-modal nodes cannot coexist for 250 ms.
    const staleModal = document.getElementById('doclib-modal');
    if (!_libraryOpen && staleModal) staleModal.remove();
    if (_libraryOpen) {
      // Recover from stuck state: the swipe-to-dismiss in ui.js adds .hidden
      // to the modal without calling closeLibrary, so _libraryOpen can stay
      // true even though the modal is gone or invisible. Detect and reset.
      const existing = document.getElementById('doclib-modal');
      if (!existing || existing.classList.contains('hidden')) {
        if (existing) existing.remove();
        _libraryOpen = false;
      } else if (existing.dataset.myaiSurface !== _singleSurface) {
        closeLibrary();
        existing.remove();
      } else {
        return;
      }
    }
    _libraryOpen = true;
    _libraryImportMode = !!(opts && opts.import);
    _librarySelectMode = false;
    _librarySelectedIds.clear();
    _librarySearch = '';
    _librarySort = 'recent';
    _libraryOffset = 0;
    _libraryDocs = [];
    _libraryFiles = [];
    const _initialProjectFilter = opts?.chatHistoryOnly ? String(opts?.project || '').trim() : '';
    // The chats of a Vorhaben: the header carries its package's area instead of „Projekt“.
    const _initialArea = _initialProjectFilter ? areaOf({area: opts?.area}) : undefined;

    // Create modal
    const modal = document.createElement('div');
    modal.className = 'modal';
    modal.id = 'doclib-modal';
    modal.dataset.myaiSurface = _singleSurface;
    modal.innerHTML = `
      <div class="modal-content doclib-modal-content" style="width:min(640px, 92vw);background:var(--bg);">
        <div class="modal-header">
          <!-- Header title + icon mirror the currently-active sub-tab (Chats /
               Documents / Archive) so the user sees ONE icon at
               the top representing the section they're in, with the tab
               strip below as sub-navigation. _switchLibTab() updates this. -->
          <h4 id="doclib-header-title"><span id="doclib-header-icon" style="vertical-align:-2px;margin-right:4px;display:inline-flex;"></span><span id="doclib-header-text">Dokumente</span></h4>
          <button type="button" class="memory-toolbar-btn" id="doclib-new-chat" hidden>Neuer Chat</button>
          <button class="close-btn" id="doclib-close">\u2716</button>
        </div>
        <div class="modal-body" style="display:flex;flex-direction:column;gap:10px;overflow:hidden;">
          <div id="doclib-panel-chats" data-doclib-panel="chats" class="admin-card" style="display:none;flex:1;flex-direction:column;overflow:hidden;">
            <div class="doclib-head">
              <input type="search" id="doclib-chats-search" placeholder="Chats durchsuchen" aria-label="Chats durchsuchen" class="memory-search-input" autocomplete="off" />
            </div>
            <div class="doclib-listhead">
              <span id="doclib-chats-stats" class="doclib-count" aria-live="polite"></span>
              <label class="doclib-sort-field"><span aria-hidden="true">Sortiert nach</span>
                <select id="doclib-chats-sort" aria-label="Sortiert nach">
                  <option value="recent">Neueste</option>
                  <option value="oldest">Älteste zuerst</option>
                  <option value="most-messages">Meiste Nachrichten</option>
                  <option value="alpha">Name (A\u2013Z)</option>
                </select>
              </label>
              <button type="button" class="doclib-quiet-btn" id="doclib-chats-select-btn" title="Mehrere Chats auswählen">Auswählen</button>
              <button type="button" class="doclib-quiet-btn" id="doclib-chats-tidy-btn" title="Aufräumen: leere Chats löschen und ähnliche Chats in Projekte sortieren">Aufräumen</button>
            </div>
            <div id="doclib-chats-chips" class="doclib-lang-chips"></div>
            <div id="doclib-chats-bulk" class="doclib-bulk hidden">
              <label class="doclib-bulk-all"><input type="checkbox" id="doclib-chats-select-all" class="memory-select-cb" /> <span>Alle</span></label>
              <span id="doclib-chats-selected-count" class="doclib-bulk-count" aria-live="polite">0 ausgewählt</span>
              <span class="doclib-bulk-buttons">
                <button type="button" class="doclib-quiet-btn" id="doclib-chats-bulk-archive">Archivieren</button><button type="button" class="doclib-quiet-btn danger" id="doclib-chats-bulk-delete">Löschen</button>
                <button type="button" class="doclib-quiet-btn doclib-bulk-done" id="doclib-chats-bulk-cancel" title="Auswahl aufheben (Esc)">Fertig</button>
              </span>
            </div>
            <div id="doclib-chats-grid" class="doclib-grid doclib-list" role="list"></div>
            <div class="doclib-places">
              <button type="button" class="myai-folder" data-doclib-open="archive" title="Archivierte Chats und Dokumente"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="21 8 21 21 3 21 3 8"/><rect x="1" y="3" width="22" height="5"/><line x1="10" y1="12" x2="14" y2="12"/></svg><span class="myai-folder-name">Archiv</span></button>
              <button type="button" class="myai-folder" data-doclib-open="trash" title="Gelöschte Chats und Dokumente, 30 Tage lang"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg><span class="myai-folder-name">Papierkorb</span></button>
            </div>
          </div>
          <div id="doclib-panel-archive" data-doclib-panel="archive" class="admin-card" style="display:none;flex:1;flex-direction:column;overflow:hidden;">
            <div class="doclib-head">
              <input type="search" id="doclib-arc-search" placeholder="Archiv durchsuchen" aria-label="Archiv durchsuchen" class="memory-search-input" autocomplete="off" />
            </div>
            <div class="doclib-listhead">
              <button type="button" class="doclib-quiet-btn doclib-back-btn" id="doclib-archive-back-btn" title="Zurück">Dokumente</button>
              <span id="doclib-arc-stats" class="doclib-count" aria-live="polite"></span>
              <label class="doclib-sort-field"><span aria-hidden="true">Sortiert nach</span>
                <select id="doclib-arc-sort" aria-label="Sortiert nach">
                  <option value="recent">Neueste</option>
                  <option value="oldest">Älteste zuerst</option>
                  <option value="most-messages">Meiste Nachrichten</option>
                  <option value="alpha">Name (A\u2013Z)</option>
                </select>
              </label>
              <button type="button" class="doclib-quiet-btn" id="doclib-arc-select-btn" title="Mehrere Einträge auswählen">Auswählen</button>
            </div>
            <div id="doclib-arc-chips" class="doclib-lang-chips"></div>
            <div id="doclib-arc-bulk" class="doclib-bulk hidden">
              <label class="doclib-bulk-all"><input type="checkbox" id="doclib-arc-select-all" class="memory-select-cb" /> <span>Alle</span></label>
              <span id="doclib-arc-selected-count" class="doclib-bulk-count" aria-live="polite">0 ausgewählt</span>
              <span class="doclib-bulk-buttons">
                <button type="button" class="doclib-quiet-btn" id="doclib-arc-bulk-restore">Zurückholen</button><button type="button" class="doclib-quiet-btn danger" id="doclib-arc-bulk-delete">Löschen</button>
                <button type="button" class="doclib-quiet-btn doclib-bulk-done" id="doclib-arc-bulk-cancel" title="Auswahl aufheben (Esc)">Fertig</button>
              </span>
            </div>
            <div id="doclib-arc-grid" class="doclib-grid doclib-list" role="list"></div>
            <div class="doclib-places">
              <button type="button" class="myai-folder" data-doclib-open="trash" title="Gelöschte Chats und Dokumente, 30 Tage lang"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg><span class="myai-folder-name">Papierkorb</span></button>
            </div>
          </div>
          <div id="doclib-panel-trash" data-doclib-panel="trash" class="admin-card" style="display:none;flex:1;flex-direction:column;overflow:hidden;">
            <div class="doclib-listhead">
              <button type="button" class="doclib-quiet-btn doclib-back-btn" id="doclib-trash-back-btn" title="Zurück">Dokumente</button>
              <span id="doclib-trash-stats" class="doclib-count" aria-live="polite"></span>
              <button type="button" class="doclib-quiet-btn danger hidden" id="doclib-trash-empty-btn">Papierkorb leeren</button>
            </div>
            <p class="doclib-note">Gelöschtes verschwindet nach 30 Tagen.</p>
            <div id="doclib-trash-grid" class="doclib-grid doclib-list" role="list"></div>
            <div class="doclib-places">
              <button type="button" class="myai-folder" data-doclib-open="archive" title="Archivierte Chats und Dokumente"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="21 8 21 21 3 21 3 8"/><rect x="1" y="3" width="22" height="5"/><line x1="10" y1="12" x2="14" y2="12"/></svg><span class="myai-folder-name">Archiv</span></button>
            </div>
          </div>
          <div data-doclib-panel="documents" class="admin-card" style="flex:1;display:flex;flex-direction:column;overflow:hidden;">
            <div class="doclib-head">
              <input type="search" id="doclib-search" placeholder="Dokumente durchsuchen" aria-label="Dokumente durchsuchen" class="memory-search-input" autocomplete="off" />
              <div class="doclib-actions">
              <button type="button" class="doclib-action doclib-action-main" id="doclib-create-btn" title="Neues Dokument schreiben"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg><span>Neu</span></button>
              <button type="button" class="doclib-action" id="doclib-import-file-btn" title="Dateien von diesem Gerät hochladen"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="7 9 12 4 17 9"/><line x1="12" y1="4" x2="12" y2="16"/><path d="M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3"/></svg><span>Hochladen</span></button>
              <button type="button" class="doclib-action" id="doclib-scan-btn" title="Papier mit der Kamera oder aus Fotos als PDF speichern"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 8V5a1 1 0 0 1 1-1h3"/><path d="M16 4h3a1 1 0 0 1 1 1v3"/><path d="M20 16v3a1 1 0 0 1-1 1h-3"/><path d="M8 20H5a1 1 0 0 1-1-1v-3"/><line x1="4" y1="12" x2="20" y2="12"/></svg><span>Scannen</span></button>
              </div>
            </div>
            <div class="doclib-folder-layout">
            <div id="doclib-folders" class="myai-folders-host"></div>
            <div class="doclib-folder-main">
            <div class="doclib-listhead">
              <span id="doclib-stats" class="doclib-count" aria-live="polite"></span>
              <label class="doclib-sort-field"><span aria-hidden="true">Sortiert nach</span>
                <select id="doclib-sort" aria-label="Sortiert nach">
                  <option value="recent">Zuletzt geändert</option>
                  <option value="oldest">Älteste zuerst</option>
                  <option value="alpha">Name (A\u2013Z)</option>
                </select>
              </label>
              <button type="button" class="doclib-quiet-btn" id="doclib-select-btn" title="Mehrere Dokumente auswählen">Auswählen</button>
            </div>
            <input type="file" id="doclib-file-input" multiple style="display:none" />
            <div id="doclib-bulk-bar" class="doclib-bulk hidden">
              <label class="doclib-bulk-all"><input type="checkbox" id="doclib-select-all" class="memory-select-cb" /> <span>Alle</span></label>
              <span id="doclib-selected-count" aria-live="polite">0 ausgewählt</span>
              <span class="doclib-bulk-buttons">
                <button type="button" class="doclib-quiet-btn" id="doclib-bulk-move"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h6l2 2h10v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg><span>Verschieben</span></button>
                <button type="button" class="doclib-quiet-btn" id="doclib-bulk-download"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg><span>Herunterladen</span></button>
                <button type="button" class="doclib-quiet-btn" id="doclib-bulk-delete"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg><span>Löschen</span></button>
                <button type="button" class="doclib-quiet-btn" id="doclib-bulk-actions" aria-label="Mehr für die Auswahl" title="Mehr">⋯</button>
                <button type="button" class="doclib-quiet-btn" id="doclib-bulk-cancel" title="Auswahl aufheben (Esc)">Fertig</button>
              </span>
            </div>
            <div class="doclib-grid doclib-list" id="doclib-grid" role="list"></div>
            </div>
            <div class="doclib-places">
              <button type="button" class="myai-folder" data-doclib-open="archive" title="Archivierte Chats und Dokumente"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="21 8 21 21 3 21 3 8"/><rect x="1" y="3" width="22" height="5"/><line x1="10" y1="12" x2="14" y2="12"/></svg><span class="myai-folder-name">Archiv</span></button>
              <button type="button" class="myai-folder" data-doclib-open="trash" title="Gelöschte Chats und Dokumente, 30 Tage lang"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg><span class="myai-folder-name">Papierkorb</span></button>
            </div>
            </div>
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(modal);
    if (_initialProjectFilter) document.getElementById('doclib-chats-tidy-btn')?.classList.add('hidden');

    // OR1: Chats und Dokumente sind Bereiche, die die Fläche füllen; sie werden nicht verschoben. Eine früher
    // gemerkte Fensterlage würde am Handy die Leiste verdecken.
    try { localStorage.removeItem('doclib-pos'); } catch {}

    // Wire events
    document.getElementById('doclib-close').addEventListener('click', closeLibrary);
    document.getElementById('doclib-new-chat').addEventListener('click', () => {
      closeLibrary({ immediate: true });
      document.getElementById('sidebar-new-chat-btn')?.click();
    });

    // Tab switching — Chats / Documents / Archive
    let _activeLibTab = _singleSurface;
    const _tabPanels = modal.querySelectorAll('[data-doclib-panel]');

    // Client-side pagination for tabs whose API returns everything at once
    // (chats/archive). Render only this many initially; the
    // load-more button reveals more in chunks.
    const _LIB_PAGE_SIZE = 20;
    let _chatsVisibleLimit = _LIB_PAGE_SIZE;
    let _arcVisibleLimit = _LIB_PAGE_SIZE;

    function _appendInlineLoadMore(grid, totalCount, currentLimit, onClick) {
      if (!grid || !grid.parentElement) return;
      // Drop the previous instance (if any) — we re-render the list from
      // scratch each pass, so the button is regenerated alongside it.
      grid.parentElement.querySelectorAll(':scope > .doclib-inline-load-more').forEach(b => b.remove());
      if (totalCount <= currentLimit) return;
      const btn = document.createElement('button');
      btn.className = 'doclib-load-more doclib-inline-load-more';
      btn.textContent = `Mehr laden (${currentLimit} von ${totalCount})`;
      btn.addEventListener('click', onClick);
      grid.parentElement.appendChild(btn);
    }

    // SVG markup + label for each tab — used to keep the modal header
    // in sync with whichever sub-tab the user is on.
    const _TAB_HEADERS = {
      chats: {
        label: _initialArea ? `${_initialArea.area.name} · ${_initialProjectFilter}`
          : _initialProjectFilter ? `Projekt · ${_initialProjectFilter}` : 'Chats',
        node: _initialArea ? () => packageIcon(_initialArea) : null,
        svg: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
      },
      documents: {
        label: 'Dokumente',
        svg: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/></svg>',
      },
      archive: {
        label: 'Archiv',
        svg: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="21 8 21 21 3 21 3 8"/><rect x="1" y="3" width="22" height="5"/><line x1="10" y1="12" x2="14" y2="12"/></svg>',
      },
      trash: {
        label: 'Papierkorb',
        svg: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>',
      },
    };
    // Archiv and Papierkorb are reached from Chats or Dokumente; „Zurück“ leads there again.
    let _libReturnTab = _singleSurface === 'chats' ? 'chats' : 'documents';

    function _switchLibTab(tab) {
      const previous = _activeLibTab;
      _activeLibTab = tab;
      modal.querySelector('#doclib-new-chat').hidden = tab !== 'chats';
      _tabPanels.forEach(p => {
        if (p.dataset.doclibPanel === tab) {
          p.style.display = 'flex';
        } else {
          p.style.display = 'none';
        }
      });
      // Sync the modal header icon + label to match the active sub-tab.
      const hdr = _TAB_HEADERS[tab];
      if (hdr) {
        const ico = document.getElementById('doclib-header-icon');
        const txt = document.getElementById('doclib-header-text');
        if (ico && hdr.node) ico.replaceChildren(hdr.node()); else if (ico) ico.innerHTML = hdr.svg;
        if (txt) txt.textContent = hdr.label;
      }
      if (tab === 'chats' || tab === 'documents') _libReturnTab = tab;
      // Zurück aus Archiv oder Papierkorb: was dort zurückgeholt wurde, steht wieder in der Liste.
      if (tab === 'documents' && previous !== 'documents' && _libraryOpen) void libraryFetch(false);
      document.querySelectorAll('#doclib-modal .doclib-back-btn').forEach(button => {
        button.textContent = _libReturnTab === 'chats' ? 'Chats' : 'Dokumente';
      });
      if (tab === 'chats') _renderLibChats();
      else if (tab === 'archive') _renderLibArchive();
      else if (tab === 'trash') _renderLibTrash();
    }

    // ── Chats tab state ──
    let _chatsSessions = [];
    let _chatsSearch = '';
    let _chatsSort = 'recent';
    let _chatsSelectMode = false;
    const _chatsSelected = new Set();
    let _chatsModelFilter = _initialProjectFilter;

    async function _renderLibChats() {
      const grid = document.getElementById('doclib-chats-grid');
      if (!grid) return;
      _libraryChatsRequest?.abort();
      const request = new AbortController();
      _libraryChatsRequest = request;
      _redrawChats = null;
      grid.innerHTML = '';
      grid.appendChild(spinnerModule.createLoadingRow('Wird geladen …'));
      try {
        // Search and sort apply to the full library. Only metadata is read;
        // a chat's messages are fetched when its preview is opened.
        const chats = new Map();
        let before;
        do {
          const page = await fetchAssistantSessionsPage(before, request.signal);
          page.sessions.forEach(chat => chats.set(chat.id, chat));
          if (page.next_before && page.next_before === before) throw new Error('Chat history cursor did not advance.');
          before = page.next_before;
        } while (before);
        if (request.signal.aborted || !modal.isConnected) return;
        _chatsSessions = [...chats.values()];
        _redrawChats = _renderChatsGrid;
        _renderChatsGrid();
        _renderChatsChips();
      } catch {
        if (!request.signal.aborted && modal.isConnected) grid.innerHTML = '<div class="doclib-empty">Konnte nicht geladen werden</div>';
      }
    }

    function _openChat(session) {
      closeLibrary();
      window.sessionModule?.selectSession(session.id);
    }

    function _renderChatsGrid() {
      const grid = document.getElementById('doclib-chats-grid');
      if (!grid) return;
      const _csb = document.getElementById('doclib-chats-select-btn');
      if (_csb) { _csb.classList.toggle('active', _chatsSelectMode); _csb.textContent = _chatsSelectMode ? 'Abbrechen' : 'Auswählen'; }
      const q = _chatsSearch.toLowerCase();
      let filtered = _chatsSessions.slice();
      if (q) filtered = filtered.filter(s => (s.name || '').toLowerCase().includes(q) || (s.model || '').toLowerCase().includes(q));
      if (_chatsModelFilter) filtered = filtered.filter(s => s.folder === _chatsModelFilter);
      if (_chatsSort === 'oldest') filtered.sort((a, b) => (a.updated_at || '') > (b.updated_at || '') ? 1 : -1);
      else if (_chatsSort === 'most-messages') filtered.sort((a, b) => (b.message_count || 0) - (a.message_count || 0));
      else if (_chatsSort === 'alpha') filtered.sort((a, b) => (a.name || '').localeCompare(b.name || ''));
      else filtered.sort((a, b) => (b.updated_at || '') > (a.updated_at || '') ? 1 : -1);
      // New chats without an id yet: their first answer is being written, or their text waits in the input.
      const project = _initialProjectFilter || _chatsModelFilter;
      const pending = pendingChats().filter(chat => (!q || chat.label.toLowerCase().includes(q))
        && (!project || chat.project === project));

      const count = filtered.length + pending.length;
      const stats = document.getElementById('doclib-chats-stats');
      if (stats) stats.textContent = count + ' ' + (count !== 1 ? 'Chats' : 'Chat');

      if (!count) {
        libraryEmpty(grid, q ? 'Nichts gefunden.' : 'Noch keine Chats.');
        _appendInlineLoadMore(grid, 0, _chatsVisibleLimit, () => {});
        return;
      }
      const total = filtered.length;
      const visible = filtered.slice(0, _chatsVisibleLimit);
      grid.innerHTML = '';
      _maybeCascadeGrid(grid, 'chats');
      for (const chat of pending) {
        const card = libraryRow({ kind: 'chat', title: chat.label, date: 'noch nicht gesendet', open: () => {
          closeLibrary();
          window.__myaiShowChat?.(chat.key);
        } });
        card.classList.add('myai-pending-chat');
        card.dataset.chatKey = chat.key;
        const star = document.createElement('span');
        star.className = 'session-star';
        showChatState(star, chat.state);
        card.querySelector('.memory-item-title').append(' ', star);
        if (chat.state) card.querySelector('.doclib-row-date').textContent = '';
        grid.appendChild(card);
      }
      for (const s of visible) {
        const messages = s.message_count || 0;
        // A chat of a Vorhaben names its package's area (not in the list of one Vorhaben itself).
        const mark = !_initialProjectFilter && s.area && areaMark(s.area, s.folder);
        const toggle = on => { if (on) _chatsSelected.add(s.id); else _chatsSelected.delete(s.id); _updateChatsCount(); };
        const card = libraryRow({
          kind: 'chat', title: s.name || 'Ohne Titel', date: relativeTime(s.updated_at),
          place: [mark, messages ? `${messages} ${messages === 1 ? 'Nachricht' : 'Nachrichten'}` : ''],
          checked: _chatsSelectMode ? _chatsSelected.has(s.id) : null, onCheck: toggle,
          open: () => _openChat(s),
          menu: (anchor, at) => _showLibDropdown(anchor, [
            { label: 'Öffnen', action: () => _openChat(s) },
            { label: 'Kopieren', action: () => _copyChatById(s.id) },
            { label: 'Herunterladen', icon: 'download', action: () => chatMenu(anchor, s.id) },
            { label: 'Archivieren', action: async () => { await fetch(API_BASE + '/api/session/' + s.id + '/archive', { method: 'POST', headers: {'Content-Type':'application/json'} }); _renderLibChats(); } },
            { label: 'Löschen', action: () => deleteChatsWithUndo([s], { onChange: _renderLibChats }), danger: true },
          ], { at, onSelect: () => {
            _chatsSelectMode = true;
            _chatsSelected.add(s.id);
            document.getElementById('doclib-chats-bulk')?.classList.remove('hidden');
            _renderChatsGrid();
          } }),
        });
        card.dataset.sid = s.id;
        card.querySelector('.memory-item-btn').classList.add('_chat-menu');
        const star = document.createElement('span');
        star.className = 'session-star';
        star.dataset.sessionId = s.id;
        card.querySelector('.memory-item-title').append(' ', star);
        grid.appendChild(card);
      }
      _appendInlineLoadMore(grid, total, _chatsVisibleLimit, () => {
        _chatsVisibleLimit += _LIB_PAGE_SIZE;
        _renderChatsGrid();
      });
      showChatStates();
    }

    function _renderChatsChips() {
      const el = document.getElementById('doclib-chats-chips');
      if (!el) return;
      if (_initialProjectFilter) { el.innerHTML = ''; return; }
      const counts = {};
      // Chats of a Vorhaben belong to its package's area, not to a project chip.
      _chatsSessions.forEach(s => { const f = s.folder; if (f && !s.area) counts[f] = (counts[f] || 0) + 1; });
      const folders = Object.keys(counts).sort();
      if (folders.length < 1) { el.innerHTML = ''; return; }
      el.innerHTML = '';
      const mk = (label, val, count) => { const c = document.createElement('button'); c.className = 'memory-cat-chip' + (_chatsModelFilter === val ? ' active' : ''); c.textContent = label + ' (' + count + ')'; c.addEventListener('click', () => { _chatsModelFilter = _chatsModelFilter === val ? '' : val; _renderChatsGrid(); _renderChatsChips(); }); el.appendChild(c); };
      mk('Alle', '', _chatsSessions.length);
      folders.forEach(f => mk(f, f, counts[f]));
    }

    function _updateChatsCount() { const el = document.getElementById('doclib-chats-selected-count'); if (el) el.textContent = _chatsSelected.size + ' ausgewählt'; }

    // Chats event listeners
    document.getElementById('doclib-chats-sort').addEventListener('change', (e) => { _chatsSort = e.target.value; _renderChatsGrid(); });
    document.getElementById('doclib-chats-search').addEventListener('input', (e) => { _chatsSearch = e.target.value.trim(); _renderChatsGrid(); });
    document.getElementById('doclib-chats-select-btn').addEventListener('click', () => { _chatsSelectMode = !_chatsSelectMode; _chatsSelected.clear(); document.getElementById('doclib-chats-bulk').classList.toggle('hidden', !_chatsSelectMode); _renderChatsGrid(); });
    document.getElementById('doclib-chats-bulk-cancel')?.addEventListener('click', () => {
      _chatsSelectMode = false; _chatsSelected.clear();
      document.getElementById('doclib-chats-bulk').classList.add('hidden');
      _renderChatsGrid();
    });
    function _chatsToggleAll() {
      const allCb = document.getElementById('doclib-chats-select-all');
      const newState = _chatsSelected.size < _chatsSessions.length;
      if (allCb) allCb.checked = newState;
      document.querySelectorAll('#doclib-chats-grid .memory-select-cb').forEach(cb => { cb.checked = newState; });
      _chatsSessions.forEach(s => { if (newState) _chatsSelected.add(s.id); else _chatsSelected.delete(s.id); });
      _updateChatsCount();
    }
    document.getElementById('doclib-chats-select-all').addEventListener('change', _chatsToggleAll);
    document.getElementById('doclib-chats-bulk').addEventListener('click', (e) => {
      if (e.target.closest('button') || e.target.closest('input')) return;
      _chatsToggleAll();
    });
    document.getElementById('doclib-chats-bulk-archive').addEventListener('click', async () => {
      const count = _chatsSelected.size;
      if (!count) return;
      const ids = [..._chatsSelected];
      const results = await Promise.all(
        ids.map(sid => fetch(API_BASE + '/api/session/' + sid + '/archive', { method: 'POST', headers: {'Content-Type':'application/json'} })
          .then(r => ({ sid, ok: r.ok }))
          .catch(() => ({ sid, ok: false }))
        )
      );
      const failed = results.filter(r => !r.ok).length;
      if (failed && window.uiModule) window.uiModule.showError(`${failed} von ${ids.length} Chats konnten nicht archiviert werden`);
      _chatsSelected.clear();
      _chatsSelectMode = false;
      document.getElementById('doclib-chats-bulk').classList.add('hidden');
      _renderLibChats();
    });
    // Löschen of several: into the Papierkorb at once, „Rückgängig“ brings back every one that went.
    document.getElementById('doclib-chats-bulk-delete').addEventListener('click', async () => {
      if (!_chatsSelected.size) return;
      const chats = [..._chatsSelected].map(id => ({ id }));
      _chatsSelected.clear();
      _chatsSelectMode = false;
      document.getElementById('doclib-chats-bulk').classList.add('hidden');
      await deleteChatsWithUndo(chats, { onChange: _renderLibChats });
      _renderLibChats();
    });

    // Tidy button — AI cleanup + organize into folders
    document.getElementById('doclib-chats-tidy-btn').addEventListener('click', async () => {
      const tidyBtn = document.getElementById('doclib-chats-tidy-btn');
      const origHTML = tidyBtn.innerHTML;
      tidyBtn.disabled = true;
      tidyBtn.classList.add('spinning');
      tidyBtn.textContent = '';
      // Silent whirlpool, nudged up to line up with the surrounding button
      // text in the Chats header. The previous version checked
      // `window.spinnerModule` (never bound) and always fell through to a
      // plain "Tidying..." label.
      const sp = spinnerModule.create('', 'clean', 'whirlpool');
      const el = sp.createElement();
      el.style.position = 'relative';
      el.style.top = '1px';
      tidyBtn.appendChild(el);
      sp.start();
      try {
        const res = await fetch(API_BASE + '/api/sessions/auto-sort', { method: 'POST', credentials: 'same-origin' });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Aufräumen hat nicht geklappt');
        if (data.status === 'ok') {
          if (window.uiModule) window.uiModule.showToast(data.updated + ' Chats in ' + data.folders.length + ' Projekte sortiert');
          if (window.sessionModule) await window.sessionModule.loadSessions();
          _renderLibChats();
        } else {
          if (window.uiModule) window.uiModule.showToast(data.reason || 'Nichts aufzuräumen');
        }
      } catch (e) {
        if (window.uiModule) window.uiModule.showError('Aufräumen: ' + e.message);
      } finally {
        tidyBtn.disabled = false;
        tidyBtn.classList.remove('spinning');
        tidyBtn.innerHTML = origHTML;
      }
    });

    // ── Archive tab state ──
    let _arcSessions = [];
    let _arcDocs = [];        // archived documents
    let _arcSearch = '';
    let _arcSort = 'recent';
    let _arcSelectMode = false;
    const _arcSelected = new Set();
    let _arcModelFilter = '';
    let _arcTypeFilter = '';   // '', 'chats', 'documents'

    function _renderLibArchive() {
      const grid = document.getElementById('doclib-arc-grid');
      if (!grid) return;
      grid.innerHTML = '';
      grid.appendChild(spinnerModule.createLoadingRow('Wird geladen …'));
      // Archive tab is the home for ALL archived items — chats and documents —
      // each rendered with its own icon. Load them in parallel.
      Promise.all([
        fetch(API_BASE + '/api/sessions/archived?limit=100&sort=recent', { credentials: 'same-origin' }).then(r => r.json()).catch(() => ({})),
        fetch(API_BASE + '/api/documents/library?archived=true&limit=50', { credentials: 'same-origin' }).then(r => r.json()).catch(() => ({})),
      ]).then(([s, d]) => {
        // These are all archived by definition — flag them so the expanded
        // chat preview hides its (redundant) "Archive" button.
        _arcSessions = (s.sessions || []).map(x => ({ ...x, archived: true }));
        _arcDocs = d.documents || [];
        _renderArcGrid();
        _renderArcChips();
      }).catch(() => { grid.innerHTML = '<div class="doclib-empty">Konnte nicht geladen werden</div>'; });
    }

    function _renderArcGrid() {
      const grid = document.getElementById('doclib-arc-grid');
      if (!grid) return;
      const _asb = document.getElementById('doclib-arc-select-btn');
      if (_asb) { _asb.classList.toggle('active', _arcSelectMode); _asb.textContent = _arcSelectMode ? 'Abbrechen' : 'Auswählen'; }
      let filtered = _arcSessions.slice();
      if (_arcSearch) {
        const q = _arcSearch.toLowerCase();
        filtered = filtered.filter(s => (s.name || '').toLowerCase().includes(q) || (s.model || '').toLowerCase().includes(q));
      }
      if (_arcModelFilter) filtered = filtered.filter(s => (s.model || '').split('/').pop() === _arcModelFilter);
      if (_arcSort === 'oldest') filtered.sort((a, b) => (a.updated_at || '') > (b.updated_at || '') ? 1 : -1);
      else if (_arcSort === 'most-messages') filtered.sort((a, b) => (b.message_count || 0) - (a.message_count || 0));
      else if (_arcSort === 'alpha') filtered.sort((a, b) => (a.name || '').localeCompare(b.name || ''));
      else filtered.sort((a, b) => (b.updated_at || '') > (a.updated_at || '') ? 1 : -1);

      // Archived documents also live here — filter them by the same search.
      const _aq = (_arcSearch || '').toLowerCase();
      let filtDocs = _aq ? _arcDocs.filter(d => (d.title || '').toLowerCase().includes(_aq)) : _arcDocs;

      // Type filter chips (Chats / Documents) zero out the others.
      const _showChats = !_arcTypeFilter || _arcTypeFilter === 'chats';
      const _showDocs = !_arcTypeFilter || _arcTypeFilter === 'documents';
      if (!_showChats) filtered = [];
      if (!_showDocs) filtDocs = [];

      const stats = document.getElementById('doclib-arc-stats');
      if (stats) stats.textContent = (filtered.length + filtDocs.length) + ' im Archiv';

      if (!filtered.length && !filtDocs.length) {
        libraryEmpty(grid, _aq ? 'Nichts gefunden.' : 'Nichts im Archiv.');
        _appendInlineLoadMore(grid, 0, _arcVisibleLimit, () => {});
        return;
      }
      const total = filtered.length;
      const visible = filtered.slice(0, _arcVisibleLimit);
      grid.innerHTML = '';
      _maybeCascadeGrid(grid, 'archive');
      const arcRow = (key, options) => {
        const card = libraryRow({
          ...options,
          checked: _arcSelectMode ? _arcSelected.has(key) : null,
          onCheck: on => { if (on) _arcSelected.add(key); else _arcSelected.delete(key); _updateArcCount(); },
        });
        card.dataset.arckey = key;
        const box = card.querySelector('.memory-select-cb');
        if (box) box.dataset.arckey = key;
        return card;
      };
      const select = key => () => {
        _arcSelectMode = true;
        _arcSelected.add(key);
        document.getElementById('doclib-arc-bulk')?.classList.remove('hidden');
        _renderArcGrid();
      };
      for (const s of visible) {
        const card = arcRow('chats:' + s.id, {
          kind: 'chat', title: s.name || 'Ohne Titel', place: ['Chat'], date: relativeTime(s.updated_at),
          open: () => _openChat(s),
          menu: (anchor, at) => _showLibDropdown(anchor, [
            { label: 'Öffnen', action: () => _openChat(s) },
            { label: 'Kopieren', action: () => _copyChatById(s.id) },
            { label: 'Herunterladen', icon: 'download', action: () => chatMenu(anchor, s.id) },
            { label: 'Zurückholen', icon: 'restore', action: async () => { await fetch(API_BASE + '/api/session/' + s.id + '/unarchive', { method: 'POST' }); _renderLibArchive(); } },
            { label: 'Löschen', action: () => deleteChatsWithUndo([s], { onChange: _renderLibArchive }), danger: true },
          ], { at, onSelect: select('chats:' + s.id) }),
        });
        card.dataset.sid = s.id;
        card.querySelector('.memory-item-btn').classList.add('_arc-menu');
        grid.appendChild(card);
      }
      for (const d of filtDocs) {
        const card = arcRow('documents:' + d.id, {
          kind: libraryKind(d).icon, title: d.title || 'Ohne Titel', place: ['Dokument'], date: relativeTime(d.updated_at),
          open: () => void libraryOpenDocument(d),
          menu: (anchor, at) => showDocumentActions(d, anchor, {
            archived: true, at, onSelect: select('documents:' + d.id), onChange: _renderLibArchive,
          }),
        });
        card.dataset.docId = d.id;
        card.querySelector('.memory-item-btn').classList.add('_arc-doc-menu');
        grid.appendChild(card);
      }
      _appendInlineLoadMore(grid, total, _arcVisibleLimit, () => {
        _arcVisibleLimit += _LIB_PAGE_SIZE;
        _renderArcGrid();
      });
    }

    function _renderArcChips() {
      const el = document.getElementById('doclib-arc-chips');
      if (!el) return;
      // Type filters: All / Chats / Documents (only the ones present).
      el.innerHTML = '';
      const mk = (label, val, count) => {
        const c = document.createElement('button');
        c.className = 'memory-cat-chip' + (_arcTypeFilter === val ? ' active' : '');
        c.textContent = label + ' (' + count + ')';
        c.addEventListener('click', () => { _arcTypeFilter = _arcTypeFilter === val ? '' : val; _renderArcGrid(); _renderArcChips(); });
        el.appendChild(c);
      };
      const total = _arcSessions.length + _arcDocs.length;
      if (!total) return;
      mk('Alle', '', total);
      if (_arcSessions.length) mk('Chats', 'chats', _arcSessions.length);
      if (_arcDocs.length) mk('Dokumente', 'documents', _arcDocs.length);
    }

    function _updateArcCount() { const el = document.getElementById('doclib-arc-selected-count'); if (el) el.textContent = _arcSelected.size + ' ausgewählt'; }

    // Archive event listeners
    document.getElementById('doclib-arc-sort').addEventListener('change', (e) => { _arcSort = e.target.value; _renderArcGrid(); });
    document.getElementById('doclib-arc-search').addEventListener('input', (e) => { _arcSearch = e.target.value.trim(); _renderArcGrid(); });
    document.getElementById('doclib-arc-select-btn').addEventListener('click', () => { _arcSelectMode = !_arcSelectMode; _arcSelected.clear(); document.getElementById('doclib-arc-bulk').classList.toggle('hidden', !_arcSelectMode); _renderArcGrid(); });
    document.getElementById('doclib-arc-bulk-cancel')?.addEventListener('click', () => {
      _arcSelectMode = false; _arcSelected.clear();
      document.getElementById('doclib-arc-bulk').classList.add('hidden');
      _renderArcGrid();
    });
    // Select-all toggles EVERY visible archived card (chats + docs),
    // keyed by the card's composite "type:id" data-arckey.
    function _arcToggleAll() {
      const cbs = document.querySelectorAll('#doclib-arc-grid .memory-select-cb');
      const newState = _arcSelected.size < cbs.length;
      const allCb = document.getElementById('doclib-arc-select-all');
      if (allCb) allCb.checked = newState;
      cbs.forEach(cb => {
        cb.checked = newState;
        const k = cb.dataset.arckey;
        if (k) { if (newState) _arcSelected.add(k); else _arcSelected.delete(k); }
      });
      _updateArcCount();
    }
    document.getElementById('doclib-arc-select-all').addEventListener('change', _arcToggleAll);
    document.getElementById('doclib-arc-bulk').addEventListener('click', (e) => {
      if (e.target.closest('button') || e.target.closest('input')) return;
      _arcToggleAll();
    });
    // Route a composite "type:id" key to the right restore / delete endpoint.
    function _arcRestoreOne(key) {
      const i = key.indexOf(':'), type = key.slice(0, i), id = key.slice(i + 1);
      if (type === 'documents') {
        return fetch(API_BASE + '/api/document/' + id + '/archive?archived=false', { method: 'POST', credentials: 'same-origin' });
      }
      return fetch(API_BASE + '/api/session/' + id + '/unarchive', { method: 'POST', credentials: 'same-origin' });
    }
    document.getElementById('doclib-arc-bulk-restore').addEventListener('click', async () => {
      if (!_arcSelected.size) return;
      const results = await Promise.all([..._arcSelected].map(key => _arcRestoreOne(key).then(r => r.ok).catch(() => false)));
      const failed = results.filter(ok => !ok).length;
      _arcSelected.clear(); _arcSelectMode = false;
      document.getElementById('doclib-arc-bulk').classList.add('hidden');
      if (failed && window.uiModule) window.uiModule.showError(`${results.length - failed} wiederhergestellt · ${failed} fehlgeschlagen`);
      _renderLibArchive();
    });
    // Löschen of several: into the Papierkorb at once, „Rückgängig“ brings back every one that went.
    document.getElementById('doclib-arc-bulk-delete').addEventListener('click', async () => {
      if (!_arcSelected.size) return;
      const keys = [..._arcSelected];
      _arcSelected.clear();
      _arcSelectMode = false;
      document.getElementById('doclib-arc-bulk').classList.add('hidden');
      const chats = keys.filter(key => key.startsWith('chats:')).map(key => ({ id: key.slice(6) }));
      const docs = keys.filter(key => key.startsWith('documents:')).map(key => _arcDocs.find(item => item.id === key.slice(10))).filter(Boolean);
      if (chats.length) await deleteChatsWithUndo(chats, { onChange: _renderLibArchive });
      for (const doc of docs) await _arcDeleteDocument(doc);
      _renderLibArchive();
    });

    // ── Papierkorb: gelöschte Chats und Dokumente, 30 Tage lang (myai/trash.py) ──
    let _trashItems = [];
    const _trashJson = url => fetch(API_BASE + url, { credentials: 'same-origin' })
      .then(r => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))));

    function _renderLibTrash() {
      const grid = document.getElementById('doclib-trash-grid');
      if (!grid) return;
      grid.innerHTML = '';
      grid.appendChild(spinnerModule.createLoadingRow('Wird geladen …'));
      Promise.all([_trashJson('/api/myai/trash/chats'), _trashJson('/api/documents/library/removed')]).then(([c, d]) => {
        _trashItems = [
          ...(c.chats || []).map(x => ({ kind: 'chat', id: x.id, title: x.name, deletedAt: x.deleted_at, daysLeft: x.days_left })),
          ...(d.documents || []).map(x => ({ kind: 'document', id: x.id, title: x.title, deletedAt: x.deleted_at, daysLeft: x.days_left, revision: x.revision })),
        ].sort((a, b) => (b.deletedAt || '').localeCompare(a.deletedAt || ''));
        _renderTrashGrid();
      }).catch(() => { grid.innerHTML = '<div class="doclib-empty">Konnte nicht geladen werden</div>'; });
    }

    async function _trashRestore(item) {
      try {
        if (item.kind === 'chat') await restoreChat(item.id);
        else await restoreDocument(item.id, item.revision);
        uiModule.showToast(`„${item.title || 'Ohne Titel'}“ ist wieder da`);
        if (item.kind === 'chat') window.sessionModule?.loadSessions?.();
      } catch (error) {
        uiModule.showError(error.message);
      }
      _renderLibTrash();
    }

    // Unumkehrbar, darum mit Rückfrage; sie sagt ehrlich, was beim Chat mitgeht und was bleibt.
    async function _trashPurge(item) {
      const name = `„${item.title || 'Ohne Titel'}“`;
      let message = `${name} wird endgültig gelöscht. Das lässt sich nicht rückgängig machen.`;
      if (item.kind === 'chat') {
        try {
          const what = await _trashJson('/api/myai/trash/chats/' + encodeURIComponent(item.id));
          const parts = [];
          if (what.attachments) parts.push(what.attachments === 1 ? '1 Anhang' : `${what.attachments} Anhänge`);
          if (what.pictures) parts.push(what.pictures === 1 ? '1 Bild' : `${what.pictures} Bilder`);
          if (parts.length) message += ` ${parts.join(' und ')} ${what.attachments + what.pictures === 1 ? 'wird' : 'werden'} auch gelöscht.`;
          if (what.documents) message += ' Dokumente, die du daraus gespeichert hast, bleiben.';
        } catch {
          uiModule.showError('Das liegt nicht mehr im Papierkorb.');
          _renderLibTrash();
          return;
        }
      }
      if (!await window.styledConfirm(message, { title: 'Endgültig löschen', confirmText: 'Endgültig löschen', cancelText: 'Abbrechen', danger: true })) return;
      const path = item.kind === 'chat' ? '/api/myai/trash/chats/' : '/api/myai/trash/documents/';
      const response = await fetch(API_BASE + path + encodeURIComponent(item.id), { method: 'DELETE', credentials: 'same-origin' });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) uiModule.showError(typeof data.detail === 'string' ? data.detail : 'Das hat nicht geklappt.');
      else uiModule.showToast(`${name} ist endgültig gelöscht`);
      _renderLibTrash();
    }

    function _renderTrashGrid() {
      const grid = document.getElementById('doclib-trash-grid');
      if (!grid) return;
      const stats = document.getElementById('doclib-trash-stats');
      if (stats) stats.textContent = _trashItems.length ? `${_trashItems.length} ${_trashItems.length === 1 ? 'Eintrag' : 'Einträge'}` : '';
      document.getElementById('doclib-trash-empty-btn')?.classList.toggle('hidden', !_trashItems.length);
      if (!_trashItems.length) {
        libraryEmpty(grid, 'Der Papierkorb ist leer.');
        return;
      }
      grid.innerHTML = '';
      for (const item of _trashItems) {
        const restore = document.createElement('button');
        restore.type = 'button';
        restore.className = 'doclib-quiet-btn _trash-restore';
        restore.textContent = 'Zurückholen';
        restore.addEventListener('click', event => { event.stopPropagation(); void _trashRestore(item); });
        const menu = (anchor, at) => _showLibDropdown(anchor, [
          { label: 'Zurückholen', icon: 'restore', action: () => _trashRestore(item) },
          { label: 'Endgültig löschen', icon: 'delete', danger: true, action: () => _trashPurge(item) },
        ], { at });
        const card = libraryRow({
          kind: item.kind === 'chat' ? 'chat' : 'text', title: item.title || 'Ohne Titel', buttons: [restore],
          place: [item.kind === 'chat' ? 'Chat' : 'Dokument'], date: daysLeftText(item.daysLeft),
          open: menu, menu,
        });
        card.classList.add('doclib-trash-row');
        card.dataset.trashKind = item.kind;
        card.dataset.trashId = item.id;
        card.querySelector('.memory-item-btn').classList.add('_trash-menu');
        grid.appendChild(card);
      }
    }

    document.getElementById('doclib-trash-empty-btn')?.addEventListener('click', async () => {
      const count = _trashItems.length;
      if (!count) return;
      if (!await window.styledConfirm(`${count === 1 ? 'Der Eintrag' : `Alle ${count} Einträge`} im Papierkorb ${count === 1 ? 'wird' : 'werden'} endgültig gelöscht, mit ihren Anhängen. Das lässt sich nicht rückgängig machen.`, { title: 'Papierkorb leeren', confirmText: 'Papierkorb leeren', cancelText: 'Abbrechen', danger: true })) return;
      const response = await fetch(API_BASE + '/api/myai/trash/empty', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm: 'LEEREN' }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) uiModule.showError(typeof data.detail === 'string' ? data.detail : 'Das hat nicht geklappt.');
      else if (data.kept) uiModule.showError(`${data.deleted} endgültig gelöscht. ${data.kept} ${data.kept === 1 ? 'blieb' : 'blieben'}, weil gerade daran gearbeitet wird.`);
      else uiModule.showToast('Der Papierkorb ist leer');
      _renderLibTrash();
    });

    // Shared dropdown for chats/archive menus — defined at module scope below
    // (was here originally; hoisted so libraryCreateCard's mobile kebab
    // handler — which lives outside openLibrary's closure — can call it).

    // Switch to the initial tab. Always call this — even when the
    // default ('documents') matches — so the modal header's icon + label
    // sync from "Library" to the active sub-tab on first open.
    _switchLibTab(_activeLibTab);

    const searchInput = document.getElementById('doclib-search');
    searchInput.addEventListener('input', () => {
      clearTimeout(_librarySearchDebounce);
      _librarySearchDebounce = setTimeout(() => {
        _librarySearch = searchInput.value.trim();
        libraryFetch(false);
      }, 300);
    });

    document.getElementById('doclib-sort').addEventListener('change', (e) => {
      _librarySort = e.target.value;
      libraryFetch(false);
    });

    // „Hochladen“: der Knopf und das Ablegen von Dateien aus dem Dateimanager auf die Liste.
    const importFileBtn = document.getElementById('doclib-import-file-btn');
    const fileInput = document.getElementById('doclib-file-input');
    const uploadFiles = async files => {
      if (!files.length || importFileBtn.disabled) return;
      importFileBtn.disabled = true;
      importFileBtn.classList.add('doclib-busy');
      try {
        await libraryImportFiles(files);
      } finally {
        importFileBtn.classList.remove('doclib-busy');
        importFileBtn.disabled = false;
      }
    };
    importFileBtn.addEventListener('click', () => fileInput.click());
    fileInput.addEventListener('change', () => {
      const files = Array.from(fileInput.files);
      fileInput.value = '';
      void uploadFiles(files);
    });
    const docsPanel = modal.querySelector('[data-doclib-panel="documents"]');
    const carriesFiles = event => !_libraryDragIds && [...(event.dataTransfer?.types || [])].includes('Files');
    docsPanel.addEventListener('dragover', event => {
      if (!carriesFiles(event)) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = 'copy';
      docsPanel.classList.add('doclib-file-drop');
    });
    docsPanel.addEventListener('dragleave', event => {
      if (!docsPanel.contains(event.relatedTarget)) docsPanel.classList.remove('doclib-file-drop');
    });
    docsPanel.addEventListener('drop', event => {
      if (!carriesFiles(event)) return;
      event.preventDefault();
      docsPanel.classList.remove('doclib-file-drop');
      void uploadFiles(Array.from(event.dataTransfer.files));
    });
    libraryDropTarget(docsPanel.querySelector('.doclib-places [data-doclib-open="trash"]'), async docs => {
      if (docs.length === 1) return libraryDeleteSingle(docs[0]);
      if (!_librarySelectMode) libraryEnterSelectMode({ implicit: true });
      docs.forEach(doc => _librarySelectedIds.add(doc.id));
      return libraryBulkDelete();
    });

    document.getElementById('doclib-scan-btn').addEventListener('click', () => { void libraryScan(); });

    // Create button — new blank document
    const createBtn = document.getElementById('doclib-create-btn');
    if (createBtn) {
      createBtn.addEventListener('click', async () => {
        createBtn.disabled = true;
        try {
          const project = libraryNewItemProject();
          const created = _newDocument
            ? await _newDocument({ project, projectName: project ? projectName(project, _libraryProjects) : '' })
            : await _createDocument(sessionModule?.getCurrentSessionId?.());
          if (!created) return;
        } catch (e) {
          console.error('Failed to create document:', e);
          if (uiModule) uiModule.showError('Dokument konnte nicht angelegt werden');
        } finally {
          createBtn.disabled = false;
        }
      });
    }

    modal.querySelectorAll('[data-doclib-open]').forEach(button => {
      button.addEventListener('click', () => _switchLibTab(button.dataset.doclibOpen));
    });
    modal.querySelectorAll('.doclib-back-btn').forEach(button => {
      button.addEventListener('click', () => _switchLibTab(_libReturnTab));
    });

    // Select mode
    document.getElementById('doclib-select-btn').addEventListener('click', () => libraryEnterSelectMode());
    document.getElementById('doclib-select-all').addEventListener('change', libraryToggleSelectAll);
    document.getElementById('doclib-bulk-move').addEventListener('click', () => libraryMoveToProject(librarySelectedDocs()));
    document.getElementById('doclib-bulk-download').addEventListener('click', () => { void libraryBulkExport(); });
    document.getElementById('doclib-bulk-delete').addEventListener('click', () => { void libraryBulkDelete(); });
    document.getElementById('doclib-bulk-actions').addEventListener('click', event => {
      event.stopPropagation();
      libraryBulkMenu(event.currentTarget);
    });
    document.getElementById('doclib-bulk-cancel').addEventListener('click', libraryExitSelectMode);

    // Close on click outside modal content
    modal.addEventListener('click', (e) => {
      if (uiModule.isTouchInsideModal()) return;
      if (e.target === modal) closeLibrary();
    });

    _libraryEscHandler = (event) => {
      const typing = event.target?.closest?.('input, textarea, select, [contenteditable="true"]');
      // Esc hebt zuerst eine Auswahl auf; Strg+A wählt alle Zeilen der Liste.
      if (event.key === 'Escape' && _librarySelectMode && _activeLibTab === 'documents') { libraryExitSelectMode(); return; }
      if (event.key === 'Escape') closeLibrary();
      else if (event.key.toLowerCase() === 'a' && (event.ctrlKey || event.metaKey) && !typing && _activeLibTab === 'documents'
        && docsPanel.checkVisibility?.() && _libraryDocs.length) {
        event.preventDefault();
        if (!_librarySelectMode) libraryEnterSelectMode({ implicit: true });
        _libraryDocs.forEach(doc => _librarySelectedIds.add(doc.id));
        _librarySelectImplicit = false;
        libraryUpdateBulkCount();
        libraryRenderGrid();
      }
    };
    document.addEventListener('keydown', _libraryEscHandler);

    // Toggle active on tool button
    const btn = document.getElementById('tool-doclib-btn');
    if (btn) btn.classList.add('active');

    void libraryLoadProjects().then(() => { if (_libraryOpen) libraryFetch(false); });
    if (window.innerWidth >= 768) searchInput.focus();
  }

  export function closeLibrary({ immediate = false } = {}) {
    if (!_libraryOpen) return;
    _libraryOpen = false;
    _libraryChatsRequest?.abort();
    _librarySelectMode = false;
    _librarySelectedIds.clear();
    _libraryImportMode = false;
    clearTimeout(_librarySearchDebounce);

    const modal = document.getElementById('doclib-modal');
    if (modal) {
      const content = modal.querySelector('.modal-content, .doclib-modal-content');
      if (content && !immediate) {
        content.classList.add('modal-closing');
        content.addEventListener('animationend', () => modal.remove(), { once: true });
        setTimeout(() => { if (modal.parentElement) modal.remove(); }, 250);
      } else {
        modal.remove();
      }
    }

    if (_libraryEscHandler) {
      document.removeEventListener('keydown', _libraryEscHandler);
      _libraryEscHandler = null;
    }

    const btn = document.getElementById('tool-doclib-btn');
    if (btn) btn.classList.remove('active');
  }

  export function isLibraryOpen() {
    return _libraryOpen;
  }

  // Reiter in einem Chat: Suche, Ordner und Sortierung der Dokumentenliste lassen sich lesen und wieder einsetzen.
  // Die Handy-Leiste öffnet ein zuletzt benutztes Dokument genau wie die Liste.
  export function openLibraryDocument(doc) {
    return libraryOpenDocument(doc);
  }

  export function getLibraryView() {
    return { search: _librarySearch, folder: _libraryFolder, sort: _librarySort };
  }

  export function setLibraryView(view = {}) {
    if (!_libraryOpen) return;
    _librarySearch = String(view.search || '').slice(0, 300);
    if (typeof view.folder === 'string' && view.folder) {
      _libraryFolder = _libraryProjects.length ? validFolder(view.folder, _libraryProjects) : view.folder;
    }
    if (['recent', 'oldest', 'edits', 'alpha'].includes(view.sort)) _librarySort = view.sort;
    const search = document.getElementById('doclib-search');
    if (search) search.value = _librarySearch;
    const sort = document.getElementById('doclib-sort');
    if (sort) sort.value = _librarySort;
    libraryFetch(false);
  }
