// Session Management Functions
// This module handles all session-related operations

import Storage from './storage.js?v=20261205v1';
import uiModule, { autoResize, styledPrompt } from './ui.js?v=20261223v51';
import chatRenderer from './chatRenderer.js?v=20261224v56';
import { deleteChatsWithUndo } from './myaiTrash.js?v=20261223v51';
import { CHATS_CHANGED, openChats } from './myaiOpenChats.js?v=20261210v1';
import { areaOf, packageIcon } from './myaiExtensions.js';

const API_BASE = window.location.origin;

export async function fetchAssistantSessionsPage(before, signal, ids = []) {
  const query = new URLSearchParams({limit:'100'});
  if (before) query.set('before', before);
  for (const id of ids) query.append('ids', id);
  const response = await fetch(`${API_BASE}/api/myai/assistant/sessions?${query}`, {signal});
  if (!response.ok) throw new Error('Chats konnten nicht geladen werden.');
  return response.json();
}

export async function fetchAssistantHistory(id, {limit, before, signal} = {}) {
  const query = new URLSearchParams();
  if (limit) query.set('limit', limit);
  if (before) query.set('before', before);
  const suffix = query.size ? '?' + query : '';
  const response = await fetch(`${API_BASE}/api/myai/assistant/sessions/${encodeURIComponent(id)}${suffix}`, {signal});
  if (!response.ok) throw new Error('Gespräch konnte nicht geladen werden.');
  return response.json();
}

let sessions = [];
let assistantSessionsVersion = 0;
let currentSessionId = null;
let _sessionNavToken = 0;
let _skipAutoSelect = false;
let _suppressNextSessionLoading = false;
const _INCOGNITO_SESSIONS_KEY = 'ody-incognito-sessions'; // sessionStorage key for incognito session IDs
const _isMac = /Mac|iPhone|iPad/.test(navigator.platform);
const _mod = _isMac ? '⌘' : 'Ctrl';
function _shouldPreserveStartupComposer(msgInput) {
  if (!msgInput || !msgInput.value) return false;
  if (window.__odysseusComposerUserEdited) return true;
  return !!document.getElementById('app-loader') && document.activeElement === msgInput;
}

function _clearComposerUnlessStartupTyped(msgInput) {
  if (!msgInput) return;
  if (_shouldPreserveStartupComposer(msgInput)) {
    msgInput.disabled = false;
    autoResize(msgInput);
    return;
  }
  msgInput.value = '';
}

function _getIncognitoIds() {
  try { return JSON.parse(sessionStorage.getItem(_INCOGNITO_SESSIONS_KEY) || '[]'); } catch { return []; }
}
function _markIncognito(sid) {
  const ids = _getIncognitoIds();
  if (!ids.includes(sid)) { ids.push(sid); sessionStorage.setItem(_INCOGNITO_SESSIONS_KEY, JSON.stringify(ids)); }
}
function _isIncognitoSession(sid) { return _getIncognitoIds().includes(sid); }

// Session list keyboard navigation state
let _sessionListFocused = false;

/** Clear current session from UI (after delete/archive). */
function _deselectCurrentSession(sid) {
  if (currentSessionId !== sid) return;
  currentSessionId = null;
  window.dispatchEvent(new CustomEvent('myai:session-changed', {detail: {id: null}}));
  uiModule.el('chat-history').innerHTML = '';
  uiModule.el('current-meta').textContent = 'MyAI Chat';
  Storage.remove('lastSessionId');
  history.replaceState(null, '', window.location.pathname);
  if (window.chatModule && window.chatModule.showWelcomeScreen) {
    window.chatModule.showWelcomeScreen();
  }
  // Reset send button to idle state
  const submitBtn = document.querySelector('.send-btn');
  if (submitBtn) {
    submitBtn.dataset.mode = '';
    delete submitBtn.dataset.phase;
    submitBtn.classList.remove('recording');
  }
  if (window._updateSendBtnIcon) window._updateSendBtnIcon();
}

// Wichtige Chats (mit Stern) bleiben, bis der Stern weg ist (wie der Server sagt).
const STARRED = 'Wichtige Chats (mit Stern) lassen sich nicht löschen. Nimm zuerst den Stern weg.';

// Papierkorb: wherever a chat was deleted (sidebar, Alle Chats, Archiv), it leaves this list and, if it
// was open, the chat area. „Rückgängig“ loads the list again.
window.addEventListener('myai-chats-trashed', event => {
  const ids = (event.detail?.ids || []).map(String);
  if (ids.includes(String(currentSessionId))) {
    _skipAutoSelect = true;
    _deselectCurrentSession(currentSessionId);
  }
  ids.forEach(id => {
    _removeSessionFromLocalState(id);
  });
  renderSessionList();
});

function _removeSessionFromLocalState(sid) {
  if (!sid) return;
  const id = String(sid);
  sessions = sessions.filter(s => String(s.id) !== id);
  visitedRows.delete(id);
  document.querySelectorAll('.list-item[data-session-id]').forEach(el => {
    if (String(el.dataset.sessionId) === id) el.remove();
  });
  _deselectCurrentSession(id);
}

function _normalizeSessionsList(fetched) {
  if (!Array.isArray(fetched)) return [];
  const seen = new Set();
  const unique = [];
  for (const session of fetched) {
    if (!session || session.id == null) continue;
    const id = String(session.id);
    if (seen.has(id)) continue;
    seen.add(id);
    unique.push(session);
  }
  return unique;
}

// Initialize dependencies from app.js (no-op: dependencies now imported directly)
export function initDependencies() {}

/** Move a session to a folder via the API. */
async function moveToFolder(sessionId, folderName) {
  const fd = new FormData();
  fd.append('folder', folderName || '');
  try {
    const result = await fetch(`${API_BASE}/api/session/${encodeURIComponent(sessionId)}`, { method: 'PATCH', body: fd });
    if (!result.ok) {
      const detail = (await result.json().catch(() => ({}))).detail;
      throw new Error(typeof detail === 'string' ? detail : 'Gespräch konnte nicht verschoben werden.');
    }
  } catch (error) {
    uiModule.showError(error.message);
    return false;
  }
  // Update local data
  const s = sessions.find(x => x.id === sessionId);
  if (s) s.folder = folderName || null;
  renderSessionList();
  window.dispatchEvent(new CustomEvent('myai:sessions-updated', {detail: {count: sessions.length}}));
  if (currentSessionId === sessionId) await selectSession(sessionId);
  return true;
}

/** Build the "Move to folder" submenu for a session dropdown. */
function buildFolderSubmenu(sessionId, currentFolder, dropdown) {
  const moveItem = document.createElement('div');
  moveItem.className = 'dropdown-item-compact';
  moveItem.style.position = 'relative';
  const _folderIcon = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>';
  moveItem.innerHTML = '<span class="dropdown-icon">' + _folderIcon + '</span><span>In ein Projekt verschieben</span>';

  const sub = document.createElement('div');
  sub.className = 'dropdown session-folder-submenu';

  // "No folder" option
  const noneOpt = document.createElement('div');
  noneOpt.className = 'dropdown-item-compact';
  if (!currentFolder) noneOpt.style.opacity = '0.5';
  noneOpt.textContent = '(Kein Projekt)';
  noneOpt.addEventListener('click', async (e) => {
    e.stopPropagation();
    if (!await moveToFolder(sessionId, '')) return;
    dropdown.style.display = 'none';
    sub.style.display = 'none';
  });
  sub.appendChild(noneOpt);

  function projectOption(f) {
    const opt = document.createElement('div');
    opt.className = 'dropdown-item-compact';
    if (f === currentFolder) opt.style.opacity = '0.5';
    opt.textContent = f;
    opt.addEventListener('click', async (e) => {
      e.stopPropagation();
      if (!await moveToFolder(sessionId, f)) return;
      dropdown.style.display = 'none';
      sub.style.display = 'none';
    });
    return opt;
  }

  // "New folder" option
  const newOpt = document.createElement('div');
  newOpt.className = 'dropdown-item-compact';
  newOpt.style.color = 'var(--accent-primary)';
  newOpt.textContent = '+ Neues Projekt';
  newOpt.addEventListener('click', async (e) => {
    e.stopPropagation();
    const name = await styledPrompt('Wie soll das Projekt heißen?', {
      title: 'Neues Projekt',
      placeholder: 'z. B. Arbeit, Urlaub, Umzug',
      confirmText: 'Anlegen',
    });
    if (!name || !name.trim()) return;
    let folder = name.trim();
    folder = folder.replace(/\s+/gu, ' ');
    try {
      const res = await fetch(`${API_BASE}/api/projects`);
      if (!res.ok) throw new Error('Projekte konnten nicht geladen werden.');
      const projects = await res.json();
      if (!projects.some(project => project.name === folder && project.id)) {
        const created = await fetch(`${API_BASE}/api/projects`, {
          method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({name: folder}),
        });
        if (!created.ok) throw new Error('Projekt konnte nicht angelegt werden.');
        folder = (await created.json()).name;
      }
    } catch (error) {
      uiModule.showError(error.message);
      return;
    }
    if (!await moveToFolder(sessionId, folder)) return;
    window.dispatchEvent(new Event('myai:projects-updated'));
    dropdown.style.display = 'none';
    sub.style.display = 'none';
  });
  sub.appendChild(newOpt);

  moveItem.addEventListener('click', async (e) => {
    e.stopPropagation();
    if (sub.style.display === 'block') {
      sub.style.display = 'none';
    } else {
      let folders;
      try {
        const response = await fetch(`${API_BASE}/api/projects`);
        if (!response.ok) throw new Error('Projekte konnten nicht geladen werden.');
        folders = (await response.json()).filter(project => project.id).map(project => project.name);
      } catch (error) {
        uiModule.showError(error.message);
        return;
      }
      if (!moveItem.isConnected || dropdown.style.display === 'none') return;
      sub.replaceChildren(noneOpt, ...folders.map(projectOption), newOpt);
      const rect = moveItem.getBoundingClientRect();
      const isMobile = window.innerWidth <= 768;
      sub.style.top = '-9999px';
      sub.style.display = 'block';
      const subRect = sub.getBoundingClientRect();

      if (isMobile) {
        // On mobile: position below the dropdown, centered
        const ddRect = dropdown.getBoundingClientRect();
        sub.style.left = Math.max(8, ddRect.left) + 'px';
        sub.style.width = Math.min(ddRect.width, window.innerWidth - 16) + 'px';
        const topBelow = ddRect.bottom + 4;
        if (topBelow + subRect.height > window.innerHeight) {
          sub.style.top = Math.max(8, ddRect.top - subRect.height - 4) + 'px';
        } else {
          sub.style.top = topBelow + 'px';
        }
      } else {
        // Desktop: to the right
        sub.style.left = rect.right + 2 + 'px';
        sub.style.width = '';
        if (rect.top + subRect.height > window.innerHeight) {
          sub.style.top = Math.max(2, window.innerHeight - subRect.height - 4) + 'px';
        } else {
          sub.style.top = rect.top + 'px';
        }
        // Clamp right edge
        if (rect.right + 2 + subRect.width > window.innerWidth - 8) {
          sub.style.left = Math.max(8, rect.left - subRect.width - 2) + 'px';
        }
      }
    }
  });

  sub.addEventListener('click', (e) => e.stopPropagation());
  document.addEventListener('click', () => { sub.style.display = 'none'; });
  document.body.appendChild(sub);

  return moveItem;
}

/** Create a single session list-item element. */
function createSessionItem(s) {
  const div = document.createElement('div');
  div.className = 'list-item session-item';
  div.setAttribute('role', 'option');
  div.tabIndex = 0;
  div.setAttribute('data-session-id', s.id);
  const icon = document.createElement('span');
  icon.className = 'session-icon';
  // A chat of a Vorhaben shows the sign of its package's area instead of the chat sign.
  const area = areaOf(s);
  if (area) icon.replaceChildren(packageIcon(area)); else icon.innerHTML = CHAT_ICON;
  icon.setAttribute('aria-hidden', 'true');
  div.appendChild(icon);
  const span = document.createElement('span');
  span.className = 'grow';
  const chatTitle = s.name || 'Chat ohne Titel';
  span.textContent = chatTitle;
  span.title = area ? `${area.area.name} · ${chatTitle}` : chatTitle;
  if (area) div.setAttribute('aria-label', span.title);
  span.classList.add('text-ellipsis');

  // Double-click to rename (only when session is already selected)
  {
    span.addEventListener('dblclick', (e) => {
      if (currentSessionId !== s.id) return; // must be selected first
      e.stopPropagation();
      const input = document.createElement('input');
      input.type = 'text';
      input.value = s.name || '';
      input.className = 'session-rename-input';
      span.replaceWith(input);
      input.focus();
      input.select();
      const commit = async () => {
        const newName = input.value.trim();
        if (newName && newName !== s.name) {
          const fd = new FormData();
          fd.append('name', newName);
          if (await renameFromSidebar(s.id, fd)) s.name = newName;
        }
        renderSessionList();
      };
      input.addEventListener('blur', commit);
      input.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter') { ev.preventDefault(); input.blur(); }
        if (ev.key === 'Escape') { input.removeEventListener('blur', commit); input.blur(); renderSessionList(); }
      });
    });
  }

  div.addEventListener('click', event => {
    if (!event.target.closest('button, input')) void selectSession(s.id);
  });

  // Create a dropdown menu button
  const menuBtn = document.createElement('button');
  menuBtn.innerHTML = '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><circle cx="5" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="19" cy="12" r="1.5"/></svg>';
  menuBtn.type = 'button';
  menuBtn.title = 'Chat-Aktionen';
  menuBtn.className = 'hamburger session-menu-btn';

  // Create dropdown menu
  const dropdown = document.createElement('div');
  dropdown.className = 'dropdown session-dropdown session-dropdown-menu';

  // Create menu items
  const _icon = (svg) => `<span class="dropdown-icon">${svg}</span>`;
  const _renameIcon = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/></svg>';
  const _archiveIcon = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="5" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"/><path d="M10 12h4"/></svg>';
  const _deleteIcon = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/></svg>';

  const renameItem = document.createElement('div');
  renameItem.className = 'dropdown-item-compact';
  renameItem.innerHTML = _icon(_renameIcon) + '<span>Umbenennen</span>';

  const archiveItem = document.createElement('div');
  archiveItem.className = 'dropdown-item-compact';
  archiveItem.innerHTML = _icon(_archiveIcon) + '<span>Archivieren</span>';

  const deleteItem = document.createElement('div');
  deleteItem.className = 'dropdown-item-compact dropdown-item-danger';
  deleteItem.innerHTML = _icon(_deleteIcon) + '<span>Löschen</span><span class="dropdown-shortcut">' + _mod + '+Alt+D</span>';



  dropdown.appendChild(renameItem);

  // Star/Unstar item
  {
    const _favIcon = s.is_important
      ? '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/></svg>'
      : '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/></svg>';
    const starItem = document.createElement('div');
    starItem.className = 'dropdown-item-compact';
    starItem.innerHTML = _icon(_favIcon) + '<span>' + (s.is_important ? 'Stern entfernen' : 'Mit Stern markieren') + '</span><span class="dropdown-shortcut">' + _mod + '+Alt+F</span>';
    starItem.addEventListener('click', async (e) => {
      e.stopPropagation();
      const newVal = !s.is_important;
      const fd = new FormData();
      fd.append('important', newVal);
      await fetch(`${API_BASE}/api/session/${s.id}/important`, { method: 'POST', body: fd });
      s.is_important = newVal;
      dropdown.style.display = 'none';
      renderSessionList();
    });
    dropdown.appendChild(starItem);
    // O1 Paket 2: „Nichts über mich mitgeben“ – memories, „Über dich“ and the project sheet do not go along, and MyAI
    // keeps nothing from this chat (no memories or suggestions, no working styles, not in „Über dich“ or the
    // project sheet). The chat's own history still goes along. The full sentence is window.__myaiQuietText.
    if (window.__myaiSetQuietChat) {
      const quiet = Boolean(window.__myaiQuietChats?.has(s.id));
      const quietItem = document.createElement('div');
      quietItem.className = 'dropdown-item-compact';
      quietItem.dataset.quietChat = quiet ? 'on' : 'off';
      quietItem.title = window.__myaiQuietText || '';
      quietItem.innerHTML = _icon('<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5a3 3 0 1 0-5.997.125 4 4 0 0 0-2.526 5.77 4 4 0 0 0 .556 6.588A4 4 0 1 0 12 18Z"/><path d="M12 5a3 3 0 1 1 5.997.125 4 4 0 0 1 2.526 5.77 4 4 0 0 1-.556 6.588A4 4 0 1 1 12 18Z"/></svg>')
        + '<span>' + (quiet ? 'Wieder etwas über mich mitgeben' : 'Nichts über mich mitgeben') + '</span>';
      quietItem.addEventListener('click', async (e) => {
        e.stopPropagation();
        dropdown.style.display = 'none';
        await window.__myaiSetQuietChat(s.id, !quiet);
        renderSessionList();
      });
      dropdown.appendChild(quietItem);
    }
  }

  const folderItem = buildFolderSubmenu(s.id, s.folder, dropdown);
  dropdown.appendChild(folderItem);

  // Separator before destructive actions
  const _sep = document.createElement('div');
  _sep.style.cssText = 'height:1px;margin:3px 0;background:color-mix(in srgb,var(--border) 40%,transparent)';
  dropdown.appendChild(_sep);

  dropdown.appendChild(archiveItem);
  dropdown.appendChild(deleteItem);

  // Add event listeners
  menuBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    // Close any other open dropdowns
    document.querySelectorAll('.dropdown').forEach(d => {
      if (d !== dropdown) d.style.display = 'none';
    });
    // Toggle this dropdown
    if (dropdown.style.display === 'block') {
      dropdown.style.display = 'none';
    } else {
      // Position the dropdown using viewport coords
      const rect = menuBtn.getBoundingClientRect();
      dropdown.style.left = '';
      dropdown.style.right = (window.innerWidth - rect.right) + 'px';
      // Show off-screen first to measure height
      dropdown.style.top = '-9999px';
      dropdown.style.display = 'block';
      const ddRect = dropdown.getBoundingClientRect();
      // Flip above if not enough room below
      if (rect.bottom + 2 + ddRect.height > window.innerHeight) {
        dropdown.style.top = Math.max(2, rect.top - ddRect.height - 2) + 'px';
      } else {
        dropdown.style.top = rect.bottom + 2 + 'px';
      }
    }
  });

  renameItem.addEventListener('click', () => {
    dropdown.style.display = 'none';
    // Find the session row's name span and start inline editing
    const sessionEl = document.querySelector(`.list-item[data-session-id="${s.id}"]`);
    if (!sessionEl) return;
    const span = sessionEl.querySelector('.grow');
    if (!span || sessionEl.querySelector('.session-rename-input')) return;
    const input = document.createElement('input');
    input.type = 'text';
    input.value = s.name || '';
    input.className = 'session-rename-input';
    span.replaceWith(input);
    input.focus();
    input.select();
    const commit = async () => {
      const newName = input.value.trim();
      if (newName && newName !== s.name) {
        const fd = new FormData();
        fd.append('name', newName);
        if (await renameFromSidebar(s.id, fd)) s.name = newName;
      }
      renderSessionList();
    };
    input.addEventListener('blur', commit);
    input.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') { ev.preventDefault(); input.blur(); }
      if (ev.key === 'Escape') { input.removeEventListener('blur', commit); input.blur(); renderSessionList(); }
    });
  });

  deleteItem.addEventListener('click', async () => {
    if (s.is_important) {
      uiModule.showToast(STARRED);
      dropdown.style.display = 'none';
      return;
    }
    dropdown.style.display = 'none';
    // Papierkorb: at once, no question; the message offers „Rückgängig“.
    await deleteChatsWithUndo([s], { onChange: loadSessions });
  });

  archiveItem.addEventListener('click', async () => {
    dropdown.style.display = 'none';
    try {
      const response = await fetch(`${API_BASE}/api/session/${s.id}/archive`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' }
      });
      if (response.ok) {
        await loadSessions();
        dropdown.style.display = 'none';
        uiModule.showToast('Chat archiviert');
      } else {
        throw new Error('Archivieren hat nicht geklappt');
      }
    } catch (error) {
      console.error('Error archiving session:', error);
      uiModule.showError('Archivieren hat nicht geklappt');
    }
  });

  // Dropdowns are closed by the shared global listener (_initDropdownDismiss)

  // Prevent dropdown from closing when clicking inside it
  dropdown.addEventListener('click', (e) => {
    e.stopPropagation();
  });

  div.appendChild(span);

  const marker = document.createElement('span');
  marker.className = 'session-star';
  marker.dataset.sessionId = s.id;
  div.appendChild(marker);
  showChatState(marker, openChats.stateOf(s.id));

  div.appendChild(menuBtn);
  dropdown.addEventListener('click', (e) => e.stopPropagation());
  document.body.appendChild(dropdown);
  div._sessionDropdown = dropdown;

  return div;
}

const CHAT_ICON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>';
const CHAT_VISITS_KEY = 'myai-chat-visits';
const today = () => new Date().toDateString();
const storedVisits = Storage.getJSON(CHAT_VISITS_KEY, {});
const storedChatVisits = storedVisits?.day === today() && Array.isArray(storedVisits.chats) ? storedVisits.chats : [];
const chatVisits = new Map(storedChatVisits.filter(entry => Array.isArray(entry) && typeof entry[0] === 'string'
  && Number.isFinite(entry[1])));
const visitedRows = new Map();
let completeSessions = false;
let visitsVersion = 0;
const pendingVisits = new Map();
let visitDay = today();
let shownKey;
let shownUse;
let reloadListTimer;
let renderFrame;
let renderLater;
let lastPending = '';
const pendingText = (pending = unsavedChats()) => pending.map(({chat}) => chat.key + openChats.state(chat)).join();

function saveChatVisits() {
  Storage.setJSON(CHAT_VISITS_KEY, {
    day: visitDay, chats: [...chatVisits].sort((a, b) => b[1] - a[1]).slice(0, 30),
  });
}

function updateChatVisits() {
  if (visitDay !== today()) {
    visitDay = today();
    chatVisits.clear();
    pendingVisits.clear();
    visitedRows.clear();
    saveChatVisits();
  }
  const current = openChats.shown();
  if (current && (shownKey !== current.key || shownUse !== current.used)) {
    shownKey = current.key;
    shownUse = current.used;
    if (current.id && !_isIncognitoSession(current.id)) {
      chatVisits.set(current.id, Date.now());
      saveChatVisits();
    } else {
      pendingVisits.set(current.key, Date.now());
    }
  }
  const byKey = new Map(openChats.all().map(chat => [chat.key, chat]));
  for (const [key, time] of pendingVisits) {
    const chat = byKey.get(key);
    if (!chat || chat.id) pendingVisits.delete(key);
    if (chat?.id && !_isIncognitoSession(chat.id) && !chatVisits.has(chat.id)) {
      chatVisits.set(chat.id, time);
      saveChatVisits();
    }
  }
}

function sidebarChats() {
  const byId = new Map([...visitedRows, ...sessions.map(session => [session.id, session])]);
  // Hier geöffnet oder heute benutzt (etwa am Handy).
  const start = new Date().setHours(0, 0, 0, 0);
  const visits = new Map(chatVisits);
  for (const session of byId.values()) {
    const used = Date.parse(session.last_message_at || session.created_at || '');
    if (used >= start && !visits.has(session.id)) visits.set(session.id, used);
  }
  return [...visits].flatMap(([id, visitedAt]) => {
    const session = byId.get(id);
    if (!session || ['Assistant', 'Tasks'].includes(session.folder)
        || ['Nobody', 'Incognito'].includes(session.name?.trim()) || _isIncognitoSession(id)) return [];
    return [{session, visitedAt}];
  });
}

async function refreshVisitedRows() {
  const request = ++visitsVersion;
  const listed = new Set(sessions.map(session => session.id));
  const missing = completeSessions ? [] : [...chatVisits].sort((a, b) => b[1] - a[1]).slice(0, 30)
    .map(([id]) => id).filter(id => !listed.has(id));
  try {
    const data = missing.length ? await fetchAssistantSessionsPage(null, null, missing) : {sessions: []};
    if (request !== visitsVersion) return;
    visitedRows.clear();
    for (const session of _normalizeSessionsList(data.sessions)) visitedRows.set(session.id, session);
    renderSessionList();
    if (visitedRows.size) window.dispatchEvent(new CustomEvent('myai:sessions-updated', {detail: {count: sessions.length}}));
  } catch (_) { /* Die zuletzt geladene Liste bleibt sichtbar. */ }
}

// Neue Chats ohne Kennung: ihre erste Antwort entsteht noch, oder ihre Frage ist nicht abgeschickt und wartet im Eingabefeld.
function unsavedChats() {
  return openChats.all().filter(chat => !chat.id && (chat.question ? openChats.busy(chat) || chat.unsent : chat.detached && chat.unsent))
    .map(chat => ({chat, visitedAt: pendingVisits.get(chat.key) || chat.begun || 0}));
}

function pendingRow(chat) {
  const row = document.createElement('button');
  row.type = 'button';
  row.className = 'list-item session-item myai-pending-chat';
  row.dataset.chatKey = chat.key;
  row.classList.toggle('active-session', chat === openChats.shown());
  row.innerHTML = `<span class="session-icon" aria-hidden="true">${CHAT_ICON}</span>
    <span class="grow text-ellipsis"></span><span class="session-star"></span>`;
  row.querySelector('.grow').textContent = openChats.label(chat);
  showChatState(row.querySelector('.session-star'), openChats.state(chat));
  row.addEventListener('click', () => {
    if (chat === openChats.shown()) {
      window.documentModule?.closeLibrary?.();
    } else {
      window.__myaiShowChat?.(chat.key);
    }
  });
  return row;
}

/** The new chats without an id, for „Alle Chats“: {key, label, state, project}. */
export function pendingChats() {
  return unsavedChats().sort((a, b) => b.visitedAt - a.visitedAt)
    .map(({chat}) => ({key: chat.key, label: openChats.label(chat), state: openChats.state(chat), project: chat.pending?.project || ''}));
}

export function renderSessionList() {
  if (renderFrame) cancelAnimationFrame(renderFrame);
  renderFrame = requestAnimationFrame(() => {
    renderFrame = 0;
    const shown = openChats.shown();
    const openedMissing = shownUse !== shown?.used && shown?.id && !sessions.some(session => session.id === shown.id);
    updateChatVisits();
    if (openedMissing && !completeSessions) void refreshVisitedRows();
    const list = uiModule.el('session-list');
    if (!list) return;
    // Ein offenes Menü oder ein Name, der gerade getippt wird, bleibt stehen; danach zeichnet sich die Liste neu.
    if (document.activeElement?.matches('#session-list .session-rename-input') ||
        [...document.querySelectorAll('.session-dropdown, .session-folder-submenu')].some(menu => menu.checkVisibility())) {
      clearTimeout(renderLater);
      renderLater = setTimeout(renderSessionList, 400);
      return;
    }
    const pending = unsavedChats();
    const changed = pendingText(pending) !== lastPending;
    lastPending = pendingText(pending);
    const rows = [...sidebarChats(), ...pending].sort((a, b) => b.visitedAt - a.visitedAt).slice(0, 3);
    const focusedId = document.activeElement?.closest('#session-list [data-session-id]')?.dataset.sessionId;
    document.querySelectorAll('.session-dropdown, .session-folder-submenu').forEach(dropdown => dropdown.remove());
    list.replaceChildren(...rows.map(({session, chat}) => session ? createSessionItem(session) : pendingRow(chat)));
    const active = list.querySelector(`[data-session-id="${CSS.escape(currentSessionId || '')}"]`);
    active?.classList.add('active-session');
    const focused = focusedId && list.querySelector(`[data-session-id="${CSS.escape(focusedId)}"]`);
    if (_sessionListFocused && !focused?.contains(document.activeElement)) (focused || active)?.focus({preventScroll: true});
    _initKeyboardNav(list);
    if (changed) window.dispatchEvent(new Event('myai:pending-chats'));
    showChatStates();
  });
}

function scheduleNextDay() {
  clearTimeout(reloadListTimer);
  const next = new Date();
  next.setHours(24, 0, 0, 0);
  reloadListTimer = setTimeout(() => {
    renderSessionList();
    scheduleNextDay();
  }, next.getTime() - Date.now());
}

window.addEventListener('focus', () => {
  if (visitDay !== today()) renderSessionList();
  scheduleNextDay();
});
scheduleNextDay();

function _initKeyboardNav(list) {
  if (!list._kbInit) {
    list._kbInit = true;
    list.addEventListener('keydown', _onSessionListKeydown);
    list.addEventListener('focusin', () => { _sessionListFocused = true; });
    list.addEventListener('focusout', (e) => {
      if (!list.contains(e.relatedTarget)) _sessionListFocused = false;
    });
  }
}

async function loadAssistantSessions() {
  const version = ++assistantSessionsVersion;
  const data = await fetchAssistantSessionsPage();
  if (version !== assistantSessionsVersion) return;
  sessions = _normalizeSessionsList(data.sessions);
  renderSessionList();
  // `chatIds` nennt die Kennungen nur, wenn die Liste sicher vollständig ist.
  const complete = Array.isArray(data.sessions) && data.next_before === null;
  completeSessions = complete;
  void refreshVisitedRows();
  window.dispatchEvent(new CustomEvent('myai:sessions-updated', {detail: {count: sessions.length, ...(complete ? {chatIds: sessions.map(chat => chat.id)} : {})}}));
}

async function renameFromSidebar(id, fields) {
  try {
    const response = await fetch(`${API_BASE}/api/session/${id}`, {method: 'PATCH', body: fields});
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(typeof body.detail === 'string' ? body.detail : 'Gespräch konnte nicht umbenannt werden.');
    }
    uiModule.showToast('Gespräch umbenannt');
    return true;
  } catch (error) {
    uiModule.showError(error.message);
    return false;
  }
}

export async function loadSessions() {
  try {
    await loadAssistantSessions();
  } catch (error) {
    console.error('Error in loadSessions:', error);
    uiModule.showError('Chats konnten nicht geladen werden: ' + error.message);
  }
}

export async function selectSession(id, { keepSidebar = false, showLoading = true, immediateLoading = false, fromReference = false } = {}) {
  const navToken = ++_sessionNavToken;
  if (fromReference) {
    try {
      const response = await fetch(`/api/myai/assistant/sessions/${encodeURIComponent(id)}`, {method: 'HEAD'});
      if (navToken !== _sessionNavToken) return;
      if (!response.ok) {
        uiModule.showToast('Dieses Gespräch ist auf diesem Gerät nicht verfügbar.');
        return;
      }
    } catch {
      if (navToken === _sessionNavToken) uiModule.showError('Gespräch konnte nicht geöffnet werden.');
      return;
    }
  }
  window.documentModule?.closeLibrary?.();
  if (!keepSidebar && window.innerWidth <= 768) {
    document.getElementById('sidebar')?.classList.add('hidden');
    window.syncRailSide?.();
  }
  currentSessionId = id;
  document.querySelectorAll('.list-item.active-session').forEach(el => el.classList.remove('active-session'));
  document.querySelector(`.list-item[data-session-id="${CSS.escape(id)}"]`)?.classList.add('active-session');
  window.dispatchEvent(new CustomEvent('myai:session-changed', {detail: {id}}));
}

// Pending session — stored locally until the first message is sent
let _pendingChat = null; // { url, modelId, endpointId, project }
let _pendingMaterializePromise = null;

export function createDirectChat(url, modelId, endpointId, opts = {}) {
  const incomingSource = opts.source || 'manual';
  if (
    _pendingChat &&
    _pendingChat.modelId &&
    _pendingChat.source === 'manual' &&
    incomingSource !== 'manual'
  ) {
    // Starting a Project chat must preserve a model the user already picked,
    // while still attaching the deferred chat to that Project.
    if (incomingSource === 'project' && String(opts.project || '').trim()) {
      _pendingChat.project = String(opts.project).trim();
      window.__myaiRefreshContext?.();
    }
    updateModelPicker();
    return;
  }
  _sessionNavToken++;
  // Don't hit the API — just store the model info and prepare the UI
  _pendingChat = {
    url,
    modelId,
    endpointId,
    source: incomingSource,
    project: String(opts.project || '').trim(),
  };
  _pendingMaterializePromise = null;
  _skipAutoSelect = true;
  _suppressNextSessionLoading = true;
  currentSessionId = null;
  try { window.__odysseusLastSelectedSessionId = ''; } catch (_) {}
  Storage.remove('lastSessionId');
  history.replaceState(null, '', window.location.pathname);
  document.querySelectorAll('.list-item.active-session, .session-item.active').forEach(el => {
    el.classList.remove('active-session', 'active');
  });

  const docBtn = document.getElementById('overflow-doc-btn');
  if (docBtn) {
    docBtn.classList.remove('active', 'has-docs');
    docBtn.style.display = ''; // show in overflow menu again
  }
  const docInd = document.getElementById('doc-indicator-btn');
  if (docInd) docInd.classList.remove('visible', 'active');
  document.dispatchEvent(new Event('myai:rail-sync'));

  // Clear chat area and show welcome
  const box = document.getElementById('chat-history');
  if (box) box.innerHTML = '';
  if (window.chatModule && window.chatModule.showWelcomeScreen) {
    window.chatModule.showWelcomeScreen();
  }

  // Update model picker to show the pending model
  updateModelPicker();
  try {
    window.dispatchEvent(new CustomEvent('myai:session-changed', {
      detail: { id: null, project: _pendingChat.project || '' },
    }));
  } catch (_) {}
  if (window.refreshChatContextHeader) window.refreshChatContextHeader('new-chat');

  // Update current-meta header
  const metaEl = document.getElementById('current-meta');
  if (metaEl) {
    metaEl.textContent = 'Neuer Chat';
  }

  // Enable input
  const msgInput = document.getElementById('message');
  if (msgInput) {
    msgInput.disabled = false;
    _clearComposerUnlessStartupTyped(msgInput);
    msgInput.focus();
  }
}

/** Actually create the session in the DB. Called on first message send. */
export async function materializePendingSession() {
  if (_pendingMaterializePromise) return _pendingMaterializePromise;
  const pending = _pendingChat;
  if (!pending) return false;

  const materializePromise = (async () => {

    const incognitoChk = document.getElementById('incognito-toggle');
    const isIncognito = incognitoChk && incognitoChk.checked;
    const base = (pending.modelId || 'model').split('/').pop();
    const name = isIncognito ? 'Nobody' : `${base} ${new Date().toLocaleTimeString('de-DE')}`;

    const fd = new FormData();
    fd.append('name', name);
    fd.append('endpoint_url', pending.url || '');
    fd.append('model', pending.modelId || '');
    if (pending.url && pending.modelId) {
      fd.append('skip_validation', 'true');
    }
    if (pending.endpointId) {
      fd.append('endpoint_id', pending.endpointId);
    }
    if (!isIncognito && pending.project) {
      fd.append('folder', pending.project);
    }

    let res;
    try {
      res = await fetch(`${API_BASE}/api/session`, { method: 'POST', body: fd });
    } catch (e) {
      uiModule.showError('MyAI ist gerade nicht erreichbar: ' + e);
      return false;
    }

    let payload;
    try {
      payload = await res.json();
    } catch {
      payload = { detail: await res.text() };
    }

    if (!res.ok) {
      uiModule.showError(`Der Chat ließ sich nicht anlegen (${res.status}) ${payload.detail || JSON.stringify(payload)}`);
      return false;
    }

    // The user may have opened an existing chat while this deferred default
    // session was being created. Do not let a stale response steal
    // currentSessionId and make the next send land in a brand-new chat.
    if (_pendingChat !== pending) {
      if (payload.id) {
        fetch(`${API_BASE}/api/session/${encodeURIComponent(payload.id)}`, { method: 'DELETE' }).catch(() => {});
      }
      return false;
    }

    if (isIncognito && payload.id) {
      _markIncognito(payload.id);
    }

    // Clear any leftover document text selection from the previous session
    if (window.documentModule?.clearSelection) {
      try { window.documentModule.clearSelection(); } catch {}
    }
    _pendingChat = null;
    currentSessionId = payload.id;
    if (!isIncognito) {
      Storage.set('lastSessionId', payload.id);
    }

    // Reload the sidebar in the background. Awaiting this used to block the first
    // prompt in a new/pending chat behind startup fetches and slow /api/sessions
    // calls, so the user's message could sit for 20s+ before streaming began.
    _suppressNextSessionLoading = true;
    if (window.refreshChatContextHeader) window.refreshChatContextHeader('materialize-session');
    loadSessions().catch(() => {});
    return true;
  })();
  _pendingMaterializePromise = materializePromise;

  try {
    return await materializePromise;
  } finally {
    if (_pendingMaterializePromise === materializePromise) {
      _pendingMaterializePromise = null;
    }
  }
}

export function preMaterializePendingSession() {
  if (!_pendingChat || _pendingMaterializePromise) return;
  const incognitoChk = document.getElementById('incognito-toggle');
  if (incognitoChk && incognitoChk.checked) return;
  setTimeout(() => {
    const chk = document.getElementById('incognito-toggle');
    if (chk && chk.checked) return;
    if (_pendingChat && !_pendingMaterializePromise) {
      materializePendingSession().catch(() => {});
    }
  }, 250);
}

export function hasPendingChat() { return !!_pendingChat; }
export function getPendingChat() { return _pendingChat; }
// Getters for external access
export function getCurrentSessionId() {
  return currentSessionId;
}

// Die neuesten Chats, dazu ältere, die heute geöffnet wurden.
export function getSessions() {
  const listed = new Set(sessions.map(session => session.id));
  return [...sessions, ...[...visitedRows.values()].filter(session => !listed.has(session.id))];
}

/** Nicht alle Chats stehen in der Liste: ältere lädt erst „Alle Chats“. */
export const sessionsComplete = () => completeSessions;

export function getCurrentModel() {
  const sess = sessions.find(x => x.id === currentSessionId);
  if (sess && sess.model) return sess.model;
  if (_pendingChat && _pendingChat.modelId) return _pendingChat.modelId;
  return null;
}

/** Endpoint URL serving the current (or pending) session's model. Used to
 *  decide whether a model is local (free) vs a billable cloud provider. */
export function getCurrentEndpointUrl() {
  const sess = sessions.find(x => x.id === currentSessionId);
  if (sess && sess.endpoint_url) return sess.endpoint_url;
  if (_pendingChat && _pendingChat.url) return _pendingChat.url;
  return null;
}

export function setCurrentSessionId(id, {clearPending = false, pending = null} = {}) {
  _sessionNavToken++;
  if (id || clearPending) {
    _pendingChat = id ? null : pending;
    _pendingMaterializePromise = null;
  }
  currentSessionId = id;
  try { window.__odysseusLastSelectedSessionId = id || ''; } catch (_) {}
  if (!id) {
    _suppressNextSessionLoading = true;
    Storage.remove('lastSessionId');
    history.replaceState(null, '', window.location.pathname);
    document.querySelectorAll('.list-item.active-session, .session-item.active').forEach(el => {
      el.classList.remove('active-session', 'active');
    });
  }
}

export async function deleteCurrentSessionFromTopMenu() {
  const sid = currentSessionId;
  if (!sid) {
    uiModule.showToast('Kein Chat zum Löschen');
    return false;
  }
  const session = sessions.find(s => String(s.id) === String(sid));
  if (session?.is_important) {
    uiModule.showToast(STARRED);
    return false;
  }
  // Papierkorb: at once, no question; the message offers „Rückgängig“.
  return (await deleteChatsWithUndo([session || { id: sid }], { onChange: loadSessions })).length > 0;
}

// Session list keyboard navigation: arrows to move, Delete to delete
async function _onSessionListKeydown(e) {
  const item = e.target.closest('.list-item[data-session-id]');
  if (!item || e.target.closest('button, input')) return;

  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault();
    // Get all visible session items across all containers
    const allItems = Array.from(document.querySelectorAll('#session-list .list-item[data-session-id]'));
    const idx = allItems.indexOf(item);
    if (idx < 0) return;
    const next = e.key === 'ArrowDown' ? allItems[idx + 1] : allItems[idx - 1];
    if (next) {
      next.focus();
      const sid = next.dataset.sessionId;
      if (sid) selectSession(sid);
    }
    return;
  }

  if (e.key === 'Delete' || e.key === 'Backspace') {
    if (item.querySelector('.session-rename-input')) return;
    e.preventDefault();
    const sid = item.dataset.sessionId;
    const s = sessions.find(x => x.id === sid);
    if (!s) return;
    if (s.is_important) {
      uiModule.showToast(STARRED);
      return;
    }
    _sessionListFocused = true;
    void deleteChatsWithUndo([s], { onChange: loadSessions });
    return;
  }

  if (e.key === 'Enter') {
    e.preventDefault();
    const sid = item.dataset.sessionId;
    if (sid) selectSession(sid);
    return;
  }
}

window.addEventListener('hashchange', () => {
  const hashId = window.location.hash.replace('#', '');
  if (/^(document|note|image|email|event|task|skill|research)-/.test(hashId) || /^open=notes&note=/.test(hashId)) return;
  if (hashId && hashId !== currentSessionId) {
    const target = sessions.find(s => s.id === hashId && !s.archived);
    if (target) selectSession(hashId);
  }
});

const CHAT_STATES = {running: 'Antwortet gerade …', new: 'Neue Antwort', waiting: 'Wartet auf dich', error: 'Das hat nicht geklappt'};

export function showChatState(star, state) {
  const news = Boolean(state) && state !== 'running';
  star.classList.toggle('processing', state === 'running');
  star.classList.toggle('notify', news);
  star.style.opacity = state ? '1' : '';
  star.title = CHAT_STATES[state] || '';
  if (state) { star.setAttribute('role', 'img'); star.setAttribute('aria-label', CHAT_STATES[state]); }
  else { star.removeAttribute('role'); star.removeAttribute('aria-label'); }
  star.closest('.list-item')?.classList.toggle('stream-complete', news);
}

export function showChatStates() {
  document.querySelectorAll('.session-star[data-session-id]').forEach(star => showChatState(star, openChats.stateOf(star.dataset.sessionId)));
  const news = openChats.all().find(chat => chat.id && chat.mark);
  const rail = document.getElementById('rail-chats');
  if (rail) {
    const shown = Boolean(news) && document.getElementById('sidebar')?.classList.contains('hidden');
    rail.classList.toggle('rail-notify', shown);
    rail.classList.toggle('rail-notify-success', shown);
    if (news) rail.dataset.targetSession = news.id;
    else delete rail.dataset.targetSession;
  }
  window._syncRailDynamic?.();
}
window.addEventListener('myai:extensions-changed', () => renderSessionList());
window.addEventListener(CHATS_CHANGED, () => {
  // A streaming update only changes the marker, leaving menus and keyboard focus in place.
  const id = openChats.shown()?.id;
  if (shownUse !== openChats.shown()?.used || (id && !chatVisits.has(id))
      || openChats.all().some(chat => pendingVisits.has(chat.key) && chat.id)
      || pendingText() !== lastPending) {
    renderSessionList();
  } else {
    showChatStates();
  }
});

// The model picker itself is MyAI's (myaiAssistant.js); this tells it to redraw.
export function updateModelPicker() {
  window.dispatchEvent(new Event('myai:refresh-provider-display'));
}

// Initialize dropdowns once DOM is ready
function _initAllDropdowns() {
  _initDropdownDismiss();
}
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', _initAllDropdowns);
} else {
  _initAllDropdowns();
}

// Shared global listener to close all session dropdowns on click-away or Escape
function _initDropdownDismiss() {
  document.addEventListener('click', (e) => {
    if (e.target.closest('.session-dropdown, .session-folder-submenu')) return;
    document.querySelectorAll('.session-dropdown, .session-folder-submenu').forEach(d => d.style.display = 'none');
  });
  // Watch the sidebar — when it's hidden (any path: hamburger, swipe, mobile
  // collapse), close any open session dropdowns so they don't orphan over
  // the page.
  const _sb = document.getElementById('sidebar');
  if (_sb) {
    new MutationObserver(() => {
      if (_sb.classList.contains('hidden')) {
        document.querySelectorAll('.session-dropdown, .session-folder-submenu').forEach(d => d.style.display = 'none');
      }
    }).observe(_sb, { attributes: true, attributeFilter: ['class'] });
  }
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    // Esc must dismiss both the parent dropdown AND the Move-to-folder
    // submenu in one keypress — previously only the dropdown closed and
    // the submenu was left orphaned on screen.
    document.querySelectorAll('.session-dropdown, .session-folder-submenu').forEach(d => d.style.display = 'none');
  });
}

// ──────────────────────────────────────────────
// Shared: positioned dropdown menu
// ──────────────────────────────────────────────


// MyAI shows the chat/document library in documentLibrary.js.
export function openLibrary(defaultTab) {
  window.documentModule?.openLibrary?.({ tab: defaultTab || 'documents' });
}

/** Update has_documents flag for a session and re-render the sidebar icon */
export function setSessionHasDocs(sessionId, hasDocs) {
  const s = sessions.find(s => s.id === sessionId);
  if (s && s.has_documents !== hasDocs) {
    s.has_documents = hasDocs;
    renderSessionList();
  }
}

// Export all functions to window for use in main app
const sessionModule = {
  initDependencies,
  renderSessionList,
  loadSessions,
  selectSession,
  createDirectChat,
  materializePendingSession,
  preMaterializePendingSession,
  hasPendingChat,
  getPendingChat,
  getCurrentSessionId,
  getSessions,
  sessionsComplete,
  getCurrentModel,
  getCurrentEndpointUrl,
  setCurrentSessionId,
  updateModelPicker,
  openLibrary,
  setSessionHasDocs,
  deleteCurrentSessionFromTopMenu,
  moveToFolder
};


export default sessionModule;
