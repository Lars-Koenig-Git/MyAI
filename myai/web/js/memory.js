const assistantContextPreferences = new Set([
  'memory_enabled', 'skills_enabled', 'myai_memory_semantic', 'myai_skill_learning',
]);

function contextPrefURL(key) {
  return assistantContextPreferences.has(key)
    ? `${window.location.origin}/api/myai/assistant/context/preferences/${key}`
    : `${window.location.origin}/api/prefs/${key}`;
}
// This module handles all memory-related operations

import uiModule from './ui.js?v=20261223v51';
import sessionModule from './sessions.js?v=20261224v56';
import spinnerModule from './spinner.js?v=20261205v2';
import { makeWindowDraggable } from './windowDrag.js?v=20261223v51';
import { topPortalZ } from './toolWindowZOrder.js?v=20261210v10';
import { dismissOrRemove, registerMenuDismiss } from './escMenuStack.js?v=20261223v51';
import { memoriesText, saveFile } from './myaiDownload.js?v=20261223v51';
import { assistantName } from './myaiName.js?v=20261223v51';
import { load as loadAboutMe } from './myaiAboutMe.js?v=20261223v51';

let memories = [];
let activeCategory = 'all';
let sortOrder = 'newest';
let selectMode = false;
let selectedIds = new Set();
let memoriesLoading = false;
let loadsRunning = 0;  // loadMemories() calls still waiting for the list


const MEMORY_CATEGORIES = ['fact', 'identity', 'preference', 'contact', 'project', 'goal', 'task'];
// Stored values stay English; the selection shows German names.
const MEMORY_CATEGORY_LABELS = {
  fact: 'Fakt', identity: 'Über mich', preference: 'Vorliebe', contact: 'Kontakt',
  project: 'Projekt', goal: 'Ziel', task: 'Aufgabe',
};

// Sort-option icons for the custom Memory sort picker (and Skills picker
// once it reuses the same markup). Each value maps to a 13px Feather-style
// SVG so the icon visually distinguishes Newest / Oldest / A-Z / Most used.
const _MEMORY_SORT_ICONS = {
  newest: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>',
  oldest: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><polyline points="3 3 3 8 8 8"/><polyline points="12 7 12 12 16 14"/></svg>',
  alpha:  '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 4h6"/><path d="M3 10h6"/><path d="M3 16h4"/><path d="M14 4l4 12"/><path d="M16 12h4"/><polyline points="17 18 21 14 17 10"/><line x1="21" y1="14" x2="13" y2="14"/></svg>',
  uses:   '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z"/></svg>',
};

function _memorySortIcon(value) {
  return _MEMORY_SORT_ICONS[value] || _MEMORY_SORT_ICONS.newest;
}

function _renderMemorySortPickerCurrent() {
  const sel = document.getElementById('memory-sort');
  const btn = document.getElementById('memory-sort-btn');
  if (!sel || !btn) return;
  const value = sel.value || 'newest';
  const opt = sel.querySelector(`option[value="${CSS.escape(value)}"]`);
  const label = opt ? opt.textContent : value;
  const iconWrap = btn.querySelector('.memory-sort-icon-cur');
  const labelEl = btn.querySelector('.memory-sort-label');
  if (iconWrap) iconWrap.innerHTML = _memorySortIcon(value);
  if (labelEl) labelEl.textContent = label;
}

function _initMemorySortPicker() {
  const sel = document.getElementById('memory-sort');
  const picker = document.getElementById('memory-sort-picker');
  const btn = document.getElementById('memory-sort-btn');
  const menu = document.getElementById('memory-sort-menu');
  if (!sel || !picker || !btn || !menu || picker._wired) return;
  picker._wired = true;

  const items = Array.from(sel.children)
    .filter(o => o.tagName === 'OPTION')
    .map(o => ({ value: o.value, label: o.textContent }));

  menu.innerHTML = items.map(it => `
    <button type="button" role="option" class="memory-sort-item" data-value="${it.value}">
      <span class="memory-sort-item-icon">${_memorySortIcon(it.value)}</span>
      <span class="memory-sort-item-label">${it.label}</span>
    </button>
  `).join('');

  const close = () => { menu.hidden = true; btn.setAttribute('aria-expanded', 'false'); };
  const open  = () => { menu.hidden = false; btn.setAttribute('aria-expanded', 'true'); };

  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    if (menu.hidden) open(); else close();
  });
  menu.addEventListener('click', (e) => {
    const item = e.target.closest('.memory-sort-item');
    if (!item) return;
    sel.value = item.dataset.value;
    sel.dispatchEvent(new Event('change', { bubbles: true }));
    _renderMemorySortPickerCurrent();
    close();
  });
  document.addEventListener('click', (e) => {
    if (!menu.hidden && !picker.contains(e.target)) close();
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !menu.hidden) {
      e.stopPropagation();
      close();
    }
  }, { capture: true });

  _renderMemorySortPickerCurrent();
}

function _ensureNewMemoryCategorySelect() {
  const sel = document.getElementById('new-memory-category');
  if (!sel || sel.dataset.wired === '1') return;
  sel.dataset.wired = '1';
  MEMORY_CATEGORIES.forEach(cat => {
    const opt = document.createElement('option');
    opt.value = cat;
    opt.textContent = MEMORY_CATEGORY_LABELS[cat] || cat;
    if (cat === 'fact') opt.selected = true;
    sel.appendChild(opt);
  });
}

function _readNewMemoryCategory() {
  _ensureNewMemoryCategorySelect();
  const sel = document.getElementById('new-memory-category');
  const cat = sel?.value || 'fact';
  return MEMORY_CATEGORIES.includes(cat) ? cat : 'fact';
}

let _memoryDragWired = false;
function _wireMemoryDrag() {
  if (_memoryDragWired) return;
  const modal = document.getElementById('memory-modal');
  const content = modal && modal.querySelector('.modal-content');
  const header = modal && modal.querySelector('.modal-header');
  if (!modal || !content || !header) return;
  _memoryDragWired = true;
  makeWindowDraggable(modal, {
    content,
    header,
    skipSelector: 'button, input, select, label',
    snap: 'dock',
  });
}

function relativeTime(timestamp) {
  const now = Math.floor(Date.now() / 1000);
  const diff = now - timestamp;
  if (diff < 60) return 'gerade eben';
  const ago = (n, one, many) => `vor ${n} ${n === 1 ? one : many}`;
  if (diff < 3600) return ago(Math.floor(diff / 60), 'Minute', 'Minuten');
  if (diff < 86400) return ago(Math.floor(diff / 3600), 'Stunde', 'Stunden');
  if (diff < 604800) return ago(Math.floor(diff / 86400), 'Tag', 'Tagen');
  if (diff < 2592000) return ago(Math.floor(diff / 604800), 'Woche', 'Wochen');
  if (diff < 31536000) return ago(Math.floor(diff / 2592000), 'Monat', 'Monaten');
  return ago(Math.floor(diff / 31536000), 'Jahr', 'Jahren');
}

function buildCategoryChips() {
  const container = document.getElementById('memory-category-filters');
  if (!container) return;

  // Hide the chip row entirely when there are no memories — no point showing
  // an "all" chip with nothing to filter.
  if (!memories.length) { container.innerHTML = ''; return; }

  const cats = new Set(memories.map(m => m.category || 'fact'));
  const sorted = ['all', ...Array.from(cats).sort()];

  container.innerHTML = '';
  sorted.forEach(cat => {
    const btn = document.createElement('button');
    btn.className = 'memory-cat-chip' + (cat === activeCategory ? ' active' : '');
    btn.dataset.cat = cat;
    btn.textContent = cat === 'all' ? 'Alle' : (MEMORY_CATEGORY_LABELS[cat] || cat);
    btn.addEventListener('click', () => {
      activeCategory = cat;
      container.querySelectorAll('.memory-cat-chip').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      renderMemoryList();
    });
    container.appendChild(btn);
  });
}

async function syncToggles() {
  await syncPrefToggle('myai-memory-semantic-toggle', 'myai_memory_semantic', 'Lokale Bedeutungssuche eingeschaltet', 'Wortsuche eingeschaltet', false);
  const status = document.getElementById('myai-memory-semantic-status');
  try {
    const res = await fetch('/api/myai/assistant/context/preferences/semantic-status');
    if (!res.ok) throw new Error('status');
    const data = await res.json();
    status.textContent = data.ready
      ? 'Suchmodell bereit. Die Suche läuft nur auf diesem Gerät.'
      : 'Das Suchmodell muss einmal auf diesem Gerät eingerichtet werden. Bis dahin sucht MyAI nach Wörtern.';
  } catch (_) {
    status.textContent = 'Status der lokalen Bedeutungssuche konnte nicht geprüft werden.';
  }
}

function syncToggleDim(toggle) {
  const card = toggle.closest('.admin-card');
  if (!card) return;
  const toggleRow = toggle.closest('div[style*="justify-content"]');
  let sibling = toggleRow ? toggleRow.nextElementSibling : null;
  while (sibling) {
    sibling.style.opacity = toggle.checked ? '' : '0.35';
    sibling.style.pointerEvents = toggle.checked ? '' : 'none';
    sibling = sibling.nextElementSibling;
  }
}

export async function syncPrefToggle(elementId, prefKey, onMsg, offMsg, dimBelow = true) {
  const toggle = document.getElementById(elementId);
  if (!toggle) return;
  if (!assistantContextPreferences.has(prefKey)) {
    toggle.checked = false; toggle.disabled = true;
    toggle.title = 'Die automatische Hintergrundverarbeitung ist noch nicht mit dem gewählten Modell verbunden.';
    return;
  }
  const turn = toggle.dataset.turn;
  try {
    const res = await fetch(contextPrefURL(prefKey));
    if (res.ok) {
      const data = await res.json();
      // A click meanwhile counts, not the value asked for before it.
      if (toggle.dataset.turn === turn) toggle.checked = data.value !== false;
    }
  } catch (e) {
    console.error(`Failed to load ${prefKey} pref:`, e);
  }
  if (dimBelow) syncToggleDim(toggle);
  if (!toggle.dataset.bound) {
    toggle.dataset.bound = '1';
    toggle.addEventListener('change', async () => {
      toggle.dataset.turn = String(Number(toggle.dataset.turn || 0) + 1);
      if (dimBelow) syncToggleDim(toggle);
      try {
        const res = await fetch(contextPrefURL(prefKey), {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ value: toggle.checked })
        });
        if (!res.ok) {
          console.error(`PUT ${prefKey} returned ${res.status}`);
          toggle.checked = !toggle.checked; // revert
          if (dimBelow) syncToggleDim(toggle);
          const data = await res.json().catch(() => ({}));
          showError(typeof data.detail === 'string' ? data.detail : 'Einstellung konnte nicht gespeichert werden');
          return;
        }
        showToast(toggle.checked ? onMsg : offMsg);
      } catch (e) {
        console.error(`Failed to save ${prefKey} pref:`, e);
        toggle.checked = !toggle.checked; // revert
        if (dimBelow) syncToggleDim(toggle);
        showError('Einstellung konnte nicht gespeichert werden');
      }
    });
  }
}

export async function loadMemories() {
  void loadAboutMe();  // O1 Paket 2: the page „Über dich“ above the single entries
  _ensureNewMemoryCategorySelect();
  memoriesLoading = true;
  // The list says while it is being loaded again (screen readers, and checks that wait until it is done).
  let counted = false;
  const listBusy = busy => {
    if (busy === counted) return;
    counted = busy;
    loadsRunning += busy ? 1 : -1;
    document.getElementById('memory-list')?.setAttribute('aria-busy', String(loadsRunning > 0));
  };
  listBusy(true);
  renderMemoryList();
  try {
    const response = await fetch(`${window.location.origin}/api/memory`);

    if (!response.ok) {
      console.error('Memory fetch failed with status:', response.status);
      memories = [];
      memoriesLoading = false;
      buildCategoryChips();
      renderMemoryList();
      listBusy(false);
      syncToggles();
      return;
    }

    const data = await response.json();

    if (data && data.memory) {
      memories = data.memory;
    } else if (Array.isArray(data)) {
      memories = data;
    } else {
      memories = [];
    }

    memoriesLoading = false;
    buildCategoryChips();
    renderMemoryList();
  } catch (error) {
    console.error('Failed to load memories:', error);
    memories = [];
    memoriesLoading = false;
    buildCategoryChips();
    renderMemoryList();
  }
  listBusy(false);
  // Always wire toggles, even if memory API failed
  syncToggles();
}

// ---- Bulk select mode ----

const _SELECT_BTN_DOT_SVG = '<svg class="memory-select-btn-icon" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:3px;"><circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="3" fill="currentColor" stroke="none"/></svg>';
const _SELECT_BTN_X_SVG = '<svg class="memory-select-btn-icon" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" style="vertical-align:-2px;margin-right:3px;"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';

function enterSelectMode() {
  selectMode = true;
  selectedIds.clear();
  const bulkBar = document.getElementById('memory-bulk-bar');
  const selectBtn = document.getElementById('memory-select-btn');
  if (bulkBar) bulkBar.classList.remove('hidden');
  if (selectBtn) { selectBtn.classList.add('active'); selectBtn.innerHTML = _SELECT_BTN_X_SVG + 'Abbrechen'; }
  updateBulkCount();
  renderMemoryList();
}

function exitSelectMode() {
  selectMode = false;
  selectedIds.clear();
  const bulkBar = document.getElementById('memory-bulk-bar');
  const selectBtn = document.getElementById('memory-select-btn');
  const selectAll = document.getElementById('memory-select-all');
  if (bulkBar) bulkBar.classList.add('hidden');
  if (selectBtn) { selectBtn.classList.remove('active'); selectBtn.innerHTML = _SELECT_BTN_DOT_SVG + 'Auswählen'; }
  if (selectAll) selectAll.checked = false;
  renderMemoryList();
}

function toggleSelectItem(id) {
  if (selectedIds.has(id)) {
    selectedIds.delete(id);
  } else {
    selectedIds.add(id);
  }
  updateBulkCount();
}

function updateBulkCount() {
  const countEl = document.getElementById('memory-selected-count');
  const deleteBtn = document.getElementById('memory-bulk-delete');
  if (countEl) countEl.textContent = `${selectedIds.size} ausgewählt`;
  if (deleteBtn) deleteBtn.disabled = selectedIds.size === 0;
}

function toggleSelectAll() {
  const selectAllEl = document.getElementById('memory-select-all');
  if (!selectAllEl) return;

  if (selectAllEl.checked) {
    // Select all currently visible/filtered items
    const visible = getFilteredMemories();
    visible.forEach(m => selectedIds.add(m.id));
  } else {
    selectedIds.clear();
  }
  updateBulkCount();
  renderMemoryList();
}

// M2: „Vergessen“ acts at once; „Rückgängig“ in the message brings the memories back unchanged.
async function forgetMemories(ids) {
  const forgotten = [];
  for (const id of ids) {
    try {
      const res = await fetch(`${window.location.origin}/api/memory/${encodeURIComponent(id)}`, { method: 'DELETE' });
      if (res.ok) forgotten.push(id);
    } catch (e) {
      console.error('Failed to forget memory:', id, e);
    }
  }
  return forgotten;
}

async function restoreMemories(ids) {
  const back = await Promise.all(ids.map(id => fetch(`${window.location.origin}/api/memory/${encodeURIComponent(id)}/restore`,
    { method: 'POST' }).then(res => res.ok, () => false)));
  await loadMemories();
  if (back.every(Boolean)) showToast(ids.length === 1 ? 'Die Erinnerung ist wieder da' : `${ids.length} Erinnerungen sind wieder da`);
  else showError('Das ließ sich nicht mehr ganz rückgängig machen.');
}

function offerUndo(ids, message) {
  uiModule.showUndoToast(message, () => void restoreMemories(ids));
}

async function bulkDelete() {
  if (selectedIds.size === 0) return;
  const forgotten = await forgetMemories([...selectedIds]);
  await animateMemoryRemoval(forgotten);
  exitSelectMode();
  await loadMemories();
  if (!forgotten.length) { showError('Erinnerungen konnten nicht vergessen werden'); return; }
  offerUndo(forgotten, forgotten.length === 1 ? '1 Erinnerung vergessen' : `${forgotten.length} Erinnerungen vergessen`);
}

// ---- Tidy (audit) ----

function sleep(ms) {
  return new Promise(r => setTimeout(r, ms));
}

async function animateMemoryRemoval(ids) {
  const idSet = new Set([...ids].map(id => String(id)));
  const memoryList = document.getElementById('memory-list');
  if (!memoryList || !idSet.size) return;
  const items = Array.from(memoryList.querySelectorAll('.memory-item[data-memory-id]'))
    .filter(el => idSet.has(String(el.dataset.memoryId)));
  if (!items.length) return;
  for (const el of items) {
    el.style.maxHeight = `${Math.max(el.getBoundingClientRect().height, el.scrollHeight)}px`;
    el.classList.add('memory-tidy-removing');
  }
  await sleep(520);
}

// ---- Filtering helper ----

function getFilteredMemories() {
  const searchTerm = document.getElementById('memory-search')?.value?.toLowerCase().trim() || '';

  let filtered = searchTerm
    ? memories.filter(m => m.text && m.text.toLowerCase().includes(searchTerm))
    : [...memories];

  if (activeCategory !== 'all') {
    filtered = filtered.filter(m => (m.category || 'fact') === activeCategory);
  }

  const sortSelect = document.getElementById('memory-sort');
  const sort = sortSelect ? sortSelect.value : sortOrder;
  if (sort === 'newest') {
    filtered.sort((a, b) => (b.timestamp || 0) - (a.timestamp || 0));
  } else if (sort === 'oldest') {
    filtered.sort((a, b) => (a.timestamp || 0) - (b.timestamp || 0));
  } else if (sort === 'alpha') {
    filtered.sort((a, b) => (a.text || '').localeCompare(b.text || ''));
  } else if (sort === 'uses') {
    filtered.sort((a, b) => (b.uses || 0) - (a.uses || 0) || (b.timestamp || 0) - (a.timestamp || 0));
  }

  // Pinned always float to top
  filtered.sort((a, b) => (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0));

  return filtered;
}

/** Was gemerkt ist, für die Seite „Wissen und Verhalten“ (myaiBrain.js). */
export const savedMemories = () => memories.filter(memory => memory.text);

// Das Suchfeld gilt auch für die Zeilen darüber (myaiAboutMe.js).
function filterLearned() {
  const term = document.getElementById('memory-search').value.toLowerCase().trim();
  const lines = [...document.querySelectorAll('#myai-about-me .myai-pv-sheet-line')];
  for (const line of lines) line.hidden = !line.textContent.toLowerCase().includes(term);
  document.getElementById('myai-about-me').hidden = Boolean(term) && lines.every(line => line.hidden);
}
window.addEventListener('myai:about-changed', filterLearned);

// ---- Render ----

export function renderMemoryList() {
  const memoryList = document.getElementById('memory-list');
  if (!memoryList) {
    console.error('Memory list element not found');
    return;
  }

  const filtered = getFilteredMemories();
  memoryList.innerHTML = '';
  filterLearned();
  window.dispatchEvent(new CustomEvent('myai:memories-changed'));

  if (filtered.length === 0) {
    const selectBtn = document.getElementById('memory-select-btn');
    if (selectBtn) selectBtn.disabled = true;
    if (selectMode) exitSelectMode();
    if (memoriesLoading) {
      const row = spinnerModule.createLoadingRow('Erinnerungen werden geladen …', 14);
      row.classList.add('memory-empty');
      memoryList.replaceChildren(row);
      return;
    }
    const searchTerm = document.getElementById('memory-search')?.value?.trim() || '';
    const _smiley = '<span style="vertical-align:-3px;margin-left:6px;">' + uiModule.emptyStateIcon('smiley') + '</span>';
    if (searchTerm || activeCategory !== 'all') {
      memoryList.innerHTML = `<div class="memory-empty">Nichts gefunden.</div>`;
    } else {
      memoryList.innerHTML = `<div class="memory-empty" style="display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;">
        <span>Noch keine Erinnerungen${_smiley}</span>
        <span style="opacity:0.7;display:block;">Schreib oben einen Satz oder sag im Chat „Merke dir …“.</span>
      </div>`;
    }
    return;
  }

  const selectBtn = document.getElementById('memory-select-btn');
  if (selectBtn) selectBtn.disabled = false;

  filtered.forEach(memory => {
    const item = document.createElement('div');
    item.className = 'memory-item';
    item.dataset.memoryId = String(memory.id);

    // Checkbox for select mode
    if (selectMode) {
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.className = 'memory-select-cb';
      cb.checked = selectedIds.has(memory.id);
      cb.addEventListener('change', () => {
        toggleSelectItem(memory.id);
        const selectAllEl = document.getElementById('memory-select-all');
        if (selectAllEl) selectAllEl.checked = filtered.every(m => selectedIds.has(m.id));
      });
      item.appendChild(cb);
      item.style.cursor = 'pointer';
      item.addEventListener('click', (e) => {
        if (e.target === cb) return;
        cb.checked = !cb.checked;
        cb.dispatchEvent(new Event('change'));
      });
    }

    // Content: text + metadata
    const content = document.createElement('div');
    content.className = 'memory-item-content';

    const textSpan = document.createElement('span');
    textSpan.className = 'memory-item-text';
    textSpan.textContent = memory.text;

    const meta = document.createElement('div');
    meta.className = 'memory-item-meta';

    if (memory.superseded_by) {
      const badge = document.createElement('span');
      badge.className = 'memory-cat-badge';
      badge.textContent = 'Ersetzt';
      meta.appendChild(badge);
    }

    if (memory.pinned) {
      const pinBadge = document.createElement('span');
      pinBadge.className = 'memory-cat-badge memory-cat-pinned';
      pinBadge.textContent = 'angeheftet';
      meta.appendChild(pinBadge);
    }

    const catBadge = document.createElement('span');
    const cat = memory.category || 'fact';
    catBadge.className = 'memory-cat-badge memory-cat-' + cat;
    catBadge.textContent = MEMORY_CATEGORY_LABELS[cat] || cat;
    meta.appendChild(catBadge);

    const srcSpan = document.createElement('span');
    srcSpan.className = 'memory-item-source';
    srcSpan.textContent = memory.source === 'auto' ? 'automatisch' : 'von dir';
    meta.appendChild(srcSpan);

    if (memory.timestamp) {
      const timeSpan = document.createElement('span');
      timeSpan.className = 'memory-item-time';
      timeSpan.textContent = relativeTime(memory.timestamp);
      timeSpan.title = new Date(memory.timestamp * 1000).toLocaleString('de-DE');
      meta.appendChild(timeSpan);
    }

    content.appendChild(textSpan);
    content.appendChild(meta);

    if (memory.pinned) item.classList.add('memory-pinned');

    item.appendChild(content);

    // Double-click text to edit (not in select mode)
    if (!selectMode) {
      textSpan.addEventListener('dblclick', (e) => {
        e.stopPropagation();
        startInlineEdit(item, memory);
      });
      textSpan.style.cursor = 'text';
    }

    // Menu button (hidden in select mode)
    if (!selectMode) {
      const menuBtn = document.createElement('button');
      menuBtn.className = 'memory-menu-btn';
      menuBtn.type = 'button';
      menuBtn.innerHTML = '\u22EE';
      menuBtn.title = 'Aktionen';
      menuBtn.setAttribute('aria-label', 'Aktionen für diese Erinnerung');
      menuBtn.setAttribute('aria-haspopup', 'menu');

      const dropdown = document.createElement('div');
      dropdown.className = 'memory-item-dropdown';
      dropdown.setAttribute('role', 'menu');
      dropdown.setAttribute('aria-label', 'Aktionen für diese Erinnerung');
      // O1 GE1: real buttons, so Tab, Enter and the arrow keys work like everywhere else.
      const menuItem = className => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = className;
        button.setAttribute('role', 'menuitem');
        return button;
      };
      // Esc closes the menu first (the app's Esc order), not the page behind it.
      let unregisterEsc = () => {};
      // A click anywhere else closes the menu; the listener lives only while the menu is open (it used to be
      // added once per entry on every drawing of the list and never removed).
      const closeOutside = () => closeDropdown();
      const closeDropdown = () => {
        unregisterEsc(); unregisterEsc = () => {};
        document.removeEventListener('click', closeOutside);
        if (dropdown.parentNode) dropdown.remove();
      };
      dropdown._dismiss = closeDropdown;
      dropdown.addEventListener('keydown', (e) => {
        const items = [...dropdown.querySelectorAll('[role="menuitem"]')].filter(node => node.offsetParent !== null);
        const at = items.indexOf(document.activeElement);
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          e.preventDefault();
          items[(at + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length]?.focus();
        } else if (e.key === 'Tab') closeDropdown();
      });

      // Pin / Unpin — bookmark icon matches the chat-session "Favorite" SVG.
      // Filled when pinned, outlined when not.
      const _bookmarkPath = '<path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/>';
      const _pinSvg = memory.pinned
        ? `<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${_bookmarkPath}</svg>`
        : `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${_bookmarkPath}</svg>`;
      const pinItem = menuItem('dropdown-item-compact');
      pinItem.innerHTML = `<span class="dropdown-icon">${_pinSvg}</span><span>${memory.pinned ? 'Nicht mehr anheften' : 'Anheften'}</span>`;
      pinItem.addEventListener('click', () => { dropdown.style.display = 'none'; togglePin(memory.id, !memory.pinned); });

      const editItem = menuItem('dropdown-item-compact');
      editItem.textContent = '✎ Bearbeiten';
      editItem.addEventListener('click', () => { dropdown.style.display = 'none'; startInlineEdit(item, memory); });

      const deleteItem = menuItem('dropdown-item-compact memory-dropdown-delete');
      deleteItem.textContent = '✕ Vergessen';
      deleteItem.addEventListener('click', () => { dropdown.style.display = 'none'; deleteMemory(memory.id); });

      // Select — enters bulk-select mode and pre-selects this memory. Same
      // pattern as the email/documents/skills Select item.
      const selectItem = menuItem('dropdown-item-compact');
      selectItem.innerHTML = '<span class="dropdown-icon"><span style="font-size:16px;line-height:1;">●</span></span><span>Auswählen</span>';
      selectItem.addEventListener('click', (e) => {
        e.stopPropagation();
        closeDropdown();
        if (!selectMode) enterSelectMode();
        selectedIds.add(memory.id);
        updateBulkCount();
        renderMemoryList();
      });

      // Mobile-only Cancel — mirrors the email/documents popup pattern. CSS
      // hides `.dropdown-cancel-mobile` on desktop where outside-click already
      // dismisses cleanly.
      const cancelItem = menuItem('dropdown-item-compact dropdown-cancel-mobile');
      cancelItem.textContent = '✕ Abbrechen';
      cancelItem.addEventListener('click', (e) => { e.stopPropagation(); closeDropdown(); });

      dropdown.appendChild(pinItem);
      dropdown.appendChild(selectItem);
      dropdown.appendChild(editItem);
      dropdown.appendChild(deleteItem);
      dropdown.appendChild(cancelItem);

      menuBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        // Close any other open dropdowns
        document.querySelectorAll('.memory-item-dropdown').forEach(d => dismissOrRemove(d));
        const rect = menuBtn.getBoundingClientRect();
        dropdown.style.position = 'fixed';
        dropdown.style.top = rect.bottom + 2 + 'px';
        dropdown.style.right = (window.innerWidth - rect.right) + 'px';
        dropdown.style.left = 'auto';
        // Portaled to <body>, so it must outrank the Brain modal it belongs to.
        // Tool modals get a monotonically increasing z-index from modalManager's
        // bring-to-front counter, which climbs unbounded over a long session —
        // once it passed the old hardcoded 10001 the menu rendered behind the
        // panel (#4720). topPortalZ() derives the value from the live tool-window
        // stack so the menu always sits just above, however high it has climbed.
        dropdown.style.zIndex = String(topPortalZ());
        dropdown.style.display = 'block';
        document.body.appendChild(dropdown);
        // Keep on-screen (mobile): flip above the button if it overflows the
        // bottom, clamp the left edge, cap height as a last resort.
        const dr = dropdown.getBoundingClientRect();
        if (dr.bottom > window.innerHeight - 6) {
          dropdown.style.top = Math.max(6, rect.top - dr.height - 2) + 'px';
        }
        if (dr.left < 6) {
          dropdown.style.right = Math.max(6, window.innerWidth - 6 - dr.width) + 'px';
        }
        const dr2 = dropdown.getBoundingClientRect();
        if (dr2.bottom > window.innerHeight - 6) {
          dropdown.style.maxHeight = Math.max(80, window.innerHeight - 12 - dr2.top) + 'px';
          dropdown.style.overflowY = 'auto';
        }

        // Swipe-down-to-dismiss — mirrors the documents library popup gesture.
        // Drag the popup down past ~60px and release to close; release earlier
        // and it snaps back. Vertical-only; horizontal flicks fall through.
        let _sw = null;
        let _swDy = 0;
        const _onTS = (ev) => {
          if (ev.touches.length !== 1) return;
          _sw = { x: ev.touches[0].clientX, y: ev.touches[0].clientY };
          _swDy = 0;
          dropdown.style.transition = '';
        };
        const _onTM = (ev) => {
          if (!_sw || ev.touches.length !== 1) return;
          const dx = ev.touches[0].clientX - _sw.x;
          const dy = ev.touches[0].clientY - _sw.y;
          if (Math.abs(dy) < Math.abs(dx)) { _sw = null; return; }
          if (dy > 0) {
            _swDy = dy;
            dropdown.style.transform = 'translateY(' + dy + 'px)';
            dropdown.style.opacity = String(Math.max(0.3, 1 - dy / 240));
          }
        };
        const _onTE = () => {
          if (!_sw) return;
          _sw = null;
          if (_swDy > 60) {
            dropdown.style.transition = 'transform 0.15s ease, opacity 0.15s ease';
            dropdown.style.transform = 'translateY(120px)';
            dropdown.style.opacity = '0';
            setTimeout(closeDropdown, 160);
          } else {
            dropdown.style.transition = 'transform 0.18s ease, opacity 0.18s ease';
            dropdown.style.transform = '';
            dropdown.style.opacity = '';
          }
        };
        dropdown.addEventListener('touchstart', _onTS, { passive: true });
        dropdown.addEventListener('touchmove', _onTM, { passive: true });
        dropdown.addEventListener('touchend', _onTE);
        unregisterEsc();
        unregisterEsc = registerMenuDismiss(() => { closeDropdown(); menuBtn.focus(); });
        document.removeEventListener('click', closeOutside);
        document.addEventListener('click', closeOutside);
        dropdown.querySelector('[role="menuitem"]')?.focus({ preventScroll: true });
      });

      item.appendChild(menuBtn);

      // Long-press anywhere on the card opens the same dropdown — mirrors the
      // documents library pattern. Skip when the touch starts on the kebab,
      // checkbox, or another button (those have their own click handlers).
      {
        let hold = null;
        let start = null;
        const _lpCancel = () => { if (hold) { clearTimeout(hold); hold = null; } start = null; };
        item.addEventListener('pointerdown', (e) => {
          if (e.target.closest('.memory-menu-btn, .memory-select-cb, button, input')) return;
          start = { x: e.clientX, y: e.clientY };
          hold = setTimeout(() => {
            hold = null;
            item._suppressNextClick = true;
            setTimeout(() => { item._suppressNextClick = false; }, 400);
            if (navigator.vibrate) try { navigator.vibrate(15); } catch {}
            menuBtn.click();
          }, 500);
        });
        item.addEventListener('pointermove', (e) => {
          if (!start) return;
          if (Math.hypot(e.clientX - start.x, e.clientY - start.y) > 10) _lpCancel();
        });
        item.addEventListener('pointerup', _lpCancel);
        item.addEventListener('pointercancel', _lpCancel);
      }

    }

    memoryList.appendChild(item);
  });

}

// ---- Inline edit with category picker ----

function startInlineEdit(item, memory) {
  item.innerHTML = '';
  item.className = 'memory-item memory-item-editing';

  const editRow = document.createElement('div');
  editRow.className = 'memory-edit-row';

  const input = document.createElement('input');
  input.type = 'text';
  input.className = 'memory-item-edit-input';
  input.value = memory.text;
  input.setAttribute('aria-label', 'Text der Erinnerung');

  const catSelect = document.createElement('select');
  catSelect.className = 'memory-edit-cat-select';
  catSelect.setAttribute('aria-label', 'Art');
  MEMORY_CATEGORIES.forEach(cat => {
    const opt = document.createElement('option');
    opt.value = cat;
    opt.textContent = MEMORY_CATEGORY_LABELS[cat] || cat;
    if (cat === (memory.category || 'fact')) opt.selected = true;
    catSelect.appendChild(opt);
  });

  editRow.appendChild(input);
  editRow.appendChild(catSelect);

  const actions = document.createElement('div');
  actions.className = 'memory-item-actions';
  actions.style.opacity = '1';

  const saveBtn = document.createElement('button');
  saveBtn.type = 'button';
  saveBtn.className = 'memory-item-btn save';
  saveBtn.textContent = 'Speichern';
  saveBtn.addEventListener('click', () => saveInlineEdit(memory.id, input.value, catSelect.value));

  const cancelBtn = document.createElement('button');
  cancelBtn.type = 'button';
  cancelBtn.className = 'memory-item-btn';
  cancelBtn.textContent = 'Abbrechen';
  cancelBtn.addEventListener('click', () => renderMemoryList());

  actions.appendChild(saveBtn);
  actions.appendChild(cancelBtn);

  item.appendChild(editRow);
  item.appendChild(actions);

  input.focus();
  input.select();

  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') saveInlineEdit(memory.id, input.value, catSelect.value);
    if (e.key === 'Escape') {
      e.stopPropagation();
      e.stopImmediatePropagation();
      renderMemoryList();
    }
  });
}

async function saveInlineEdit(id, newText, newCategory) {
  newText = newText.trim();
  if (!newText) return;

  const memory = memories.find(m => m.id === id);
  const catChanged = newCategory && newCategory !== (memory?.category || 'fact');
  if (!memory || (newText === memory.text && !catChanged)) {
    renderMemoryList();
    return;
  }

  try {
    const params = new URLSearchParams({ text: newText });
    if (newCategory) params.append('category', newCategory);

    const response = await fetch(`${window.location.origin}/api/memory/${id}`, {
      method: 'PUT',
      body: params
    });

    if (response.ok) {
      await loadMemories();
      showToast('Erinnerung geändert');
    } else {
      const errorData = await response.json();
      throw new Error(errorData.detail || 'Erinnerung konnte nicht geändert werden');
    }
  } catch (error) {
    console.error('Error updating memory:', error);
    showError('Erinnerung konnte nicht geändert werden');
  }
}

export async function addNewMemory() {
  const input = document.getElementById('new-memory-input');
  const save = document.getElementById('new-memory-save');
  const status = document.getElementById('new-memory-status');
  const text = input.value.trim();
  const category = _readNewMemoryCategory();
  const say = message => { if (status) status.textContent = message; };

  if (!text) {
    say('Bitte zuerst den Text der Erinnerung eingeben.');
    input.focus();
    return;
  }
  if (save?.disabled) return;
  if (save) save.disabled = true;
  say('Wird gespeichert …');
  try {
    const response = await fetch(`${window.location.origin}/api/memory/add`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        text: text,
        category: category,
      })
    });

    if (!response.ok) {
      const errorData = await response.json().catch(() => ({}));
      console.error('Server error details:', errorData);
      throw new Error(errorData.detail || `HTTP ${response.status}`);
    }
    input.value = '';
    say('Gemerkt. Die Erinnerung steht jetzt in der Liste.');
    await loadMemories();
  } catch (error) {
    console.error('Error adding memory:', error);
    say('Nicht gespeichert. Bitte erneut versuchen.');
  } finally {
    if (save) save.disabled = false;
  }
}

export async function editMemory(id) {
  const memory = memories.find(m => m.id === id);
  if (!memory) return;

  const newText = prompt('Erinnerung bearbeiten:', memory.text);
  if (!newText || newText === memory.text) return;

  await saveInlineEdit(id, newText);
}

async function togglePin(id, pinned) {
  try {
    const res = await fetch(`${window.location.origin}/api/memory/${id}/pin`, {
      method: 'POST',
      body: new URLSearchParams({ pinned: pinned.toString() })
    });
    if (res.ok) {
      const mem = memories.find(m => m.id === id);
      if (mem) mem.pinned = pinned;
      renderMemoryList();
      showToast(pinned ? 'Angeheftet: MyAI nutzt sie immer' : 'Nicht mehr angeheftet');
    }
  } catch (e) {
    console.error('Failed to toggle pin:', e);
    showError('Anheften hat nicht geklappt');
  }
}

export async function deleteMemory(id) {
  const memory = memories.find(m => m.id === id);
  if (!memory) return;
  const forgotten = await forgetMemories([id]);
  if (!forgotten.length) { showError('Erinnerung konnte nicht vergessen werden'); return; }
  await animateMemoryRemoval(forgotten);
  await loadMemories();
  const text = memory.text.length > 40 ? `${memory.text.slice(0, 39)}…` : memory.text;
  offerUndo(forgotten, `„${text}“ vergessen`);
}

// ---- Export ----

// Daten verwalten, Paket 2: every memory as readable text in the download folder.
export function exportMemories() {
  if (!memories || memories.length === 0) {
    showToast('Noch keine Erinnerungen');
    return;
  }
  const text = memoriesText(memories, MEMORY_CATEGORY_LABELS, { name: assistantName() });
  saveFile(new Blob([text], { type: 'text/plain;charset=utf-8' }), 'Erinnerungen.txt');
}

// Utility aliases (canonical implementations live in uiModule)
var showToast = uiModule.showToast;
var showError = uiModule.showError;

// Event listeners
document.addEventListener('DOMContentLoaded', () => {
  _wireMemoryDrag();

  const sortSelect = document.getElementById('memory-sort');
  if (sortSelect) {
    sortSelect.addEventListener('change', () => {
      sortOrder = sortSelect.value;
      renderMemoryList();
    });
  }
  _initMemorySortPicker();

  const selectBtn = document.getElementById('memory-select-btn');
  if (selectBtn) selectBtn.addEventListener('click', () => {
    if (selectMode) exitSelectMode();
    else enterSelectMode();
  });

  const selectAll = document.getElementById('memory-select-all');
  if (selectAll) selectAll.addEventListener('change', toggleSelectAll);

  const bulkBar = document.getElementById('memory-bulk-bar');
  if (bulkBar) bulkBar.addEventListener('click', (e) => {
    if (e.target.closest('button') || e.target === selectAll) return;
    selectAll.checked = !selectAll.checked;
    selectAll.dispatchEvent(new Event('change'));
  });

  const bulkDeleteBtn = document.getElementById('memory-bulk-delete');
  if (bulkDeleteBtn) bulkDeleteBtn.addEventListener('click', bulkDelete);

  const bulkCancelBtn = document.getElementById('memory-bulk-cancel');
  if (bulkCancelBtn) bulkCancelBtn.addEventListener('click', exitSelectMode);

  _ensureNewMemoryCategorySelect();
  document.getElementById('new-memory-form')?.addEventListener('submit', (event) => {
    event.preventDefault();
    addNewMemory();
  });

  const exportBtn = document.getElementById('memory-export-btn');
  exportBtn?.addEventListener('click', exportMemories);

  window.addEventListener('memory-refresh', () => {
    loadMemories();
  });
});

export function openMemoryModal() {
  const modal = document.getElementById('memory-modal');
  if (!modal) return;
  modal.querySelector('.modal-content')?.classList.remove('modal-closing');
  modal.style.display = '';
  modal.classList.remove('hidden');
  // Memories saved in chat or on another device must show on every open,
  // not only after the delayed startup warmup.
  loadMemories().catch(() => {});
}

const memoryModule = {
  loadMemories,
  openMemoryModal,
  renderMemoryList,
  addNewMemory,
  editMemory,
  deleteMemory,
  buildCategoryChips,
  exportMemories
};

export default memoryModule;
window.memoryModule = memoryModule;
