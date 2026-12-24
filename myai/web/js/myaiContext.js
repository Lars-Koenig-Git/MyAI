// Menü „Wissen und Verhalten“ am Eingabefeld: die kurze Fassung der Seite „Wissen und Verhalten“ (myaiBrain.js zeichnet ihre Zeilen), dazu was nur
// für diesen Chat gilt: was gerade geöffnet ist und „Nichts über mich mitgeben“. Hier steht auch, was eine Nachricht
// mitschickt; ein kleiner Punkt am Gehirn sagt, dass etwas anders ist als sonst.

import { getWebEnabled } from './myaiWebToggle.js?v=20261205v1';

const byId = id => document.getElementById(id);
const state = {currentItem: true, mode: 'standard', prefs: {}, pendingQuiet: false};

try { state.currentItem = sessionStorage.getItem('myai-context-item') !== 'off'; } catch (_) {}

function chooseItem(on) {
  state.currentItem = on;
  try { sessionStorage.setItem('myai-context-item', on ? 'on' : 'off'); } catch (_) {}
  render();
}

function activeContextItem() {
  try {
    const sessionId = window.sessionModule?.getCurrentSessionId?.() || null;
    const handoff = window.__myaiWorkspaceContextHandoff;
    if (handoff?.kind && Date.now() - Number(handoff.createdAt || 0) <= 10 * 60 * 1000
        && handoff.sessionId === sessionId) {
      return handoff;
    }
    const contextual = window.__myaiGetActiveWorkspaceContext?.();
    if (contextual && ['calendar', 'task', 'note'].includes(contextual.kind)) return contextual;
    const linked = window.__myaiChatDocument?.();
    if (linked && linked.sessionId === sessionId) return {kind:'document', id:linked.id};
    return null;
  } catch (_) {}
  return null;
}

function isNobody() {
  return Boolean(byId('incognito-toggle')?.checked);
}

function activeProjectName() {
  try {
    const pending = window.sessionModule?.getPendingChat?.();
    if (pending?.project) return String(pending.project).trim();
    const sessionId = window.sessionModule?.getCurrentSessionId?.();
    const session = (window.sessionModule?.getSessions?.() || []).find(item => item.id === sessionId);
    const name = String(session?.folder || '').trim();
    if (name && !['Assistant', 'Tasks'].includes(name)) return name;
  } catch (_) {}
  return '';
}

function hasSavedChat() {
  try {
    const sessionId = window.sessionModule?.getCurrentSessionId?.();
    return Boolean(sessionId && !window.sessionModule?.getPendingChat?.());
  } catch (_) {
    return false;
  }
}

// „Nichts über mich mitgeben“ gilt je Chat (myaiAboutMe.js) – auch schon vor der ersten Nachricht.
function quietChat() {
  try {
    if (!hasSavedChat()) return state.pendingQuiet;
    const sessionId = window.sessionModule?.getCurrentSessionId?.();
    return Boolean(sessionId && window.__myaiQuietChats?.has(sessionId));
  } catch (_) {
    return false;
  }
}

function publicMode() {
  try {
    return window.__myaiGetMode?.() || state.mode || 'standard';
  } catch (_) {
    return state.mode || 'standard';
  }
}

const ITEMS = {
  email: 'Die geöffnete Mail oder der Entwurf', document: 'Das geöffnete Dokument', calendar: 'Der gewählte Termin',
  task: 'Die gewählte Aufgabe', note: 'Die gewählte Notiz', contact: 'Der gewählte Kontakt',
};

/** Was die nächste Nachricht mitschickt. Was der Server nicht darf, lässt er ohnehin weg. */
function effectiveSelection() {
  const nobody = isNobody();
  const mode = publicMode();
  const item = activeContextItem();
  const projectName = activeProjectName();
  const on = key => state.prefs[key] !== false;
  return {
    chatHistory: !nobody,
    memories: !nobody && on('memory_enabled') && !quietChat(),
    skills: !nobody && mode === 'standard' && on('skills_enabled'),
    currentItem: !nobody && state.currentItem && Boolean(item),
    currentItemKind: item?.kind || '',
    item: !nobody && state.currentItem ? item : null,
    project: !nobody && Boolean(projectName),
    projectName,
    mode,
    quiet: !nobody && quietChat(),
    private: nobody,
  };
}

function render() {
  state.mode = publicMode();
  const selected = effectiveSelection();

  byId('myai-context-item').hidden = !selected.currentItemKind;
  byId('myai-context-item-toggle').checked = state.currentItem;
  byId('myai-context-item-help').textContent = ITEMS[selected.currentItemKind] || '';

  const quiet = byId('myai-context-quiet-toggle');
  const saved = hasSavedChat();
  const canQuiet = !selected.private && (!saved || Boolean(window.__myaiSetQuietChat));
  quiet.checked = quietChat();
  quiet.disabled = !canQuiet;
  byId('myai-context-quiet-help').textContent = selected.private ? 'Ein privater Chat gibt ohnehin nichts über dich mit.'
    : !saved && state.pendingQuiet ? 'Gilt schon ab der ersten Nachricht dieses Chats.'
    : !saved ? 'Auch schon vor der ersten Nachricht wählbar.'
    : window.__myaiQuietText || '';

  const off = key => state.prefs[key] === false;
  const different = selected.private || quietChat() || window.__myaiAboutUse?.() === false || !getWebEnabled()
    || off('memory_enabled') || off('myai_previous_chats')
    || Boolean(selected.currentItemKind && !state.currentItem) || Boolean(window.__myaiPersona?.());
  byId('myai-context-dot').hidden = !different;
  const trigger = byId('myai-context-trigger');
  const label = different ? 'Wissen und Verhalten – etwas ist anders als sonst' : 'Wissen und Verhalten';
  if (trigger.getAttribute('aria-label') !== label) {
    trigger.setAttribute('aria-label', label);
    trigger.title = label;
  }
}

function closeMenu() {
  byId('myai-context-menu').classList.add('hidden');
  byId('myai-context-picker')?.classList.remove('open');
  byId('myai-context-trigger').setAttribute('aria-expanded', 'false');
}

function init() {
  const menu = byId('myai-context-menu');
  byId('myai-context-item-toggle').addEventListener('change', event => chooseItem(event.target.checked));
  byId('myai-context-quiet-toggle').addEventListener('change', async event => {
    const on = Boolean(event.target.checked);
    if (hasSavedChat()) {
      const sessionId = window.sessionModule?.getCurrentSessionId?.();
      if (sessionId && window.__myaiSetQuietChat) await window.__myaiSetQuietChat(sessionId, on);
    } else {
      state.pendingQuiet = on;
    }
    render();
  });

  // Auf der Startseite steht das Eingabefeld in der Mitte: die Liste ist nur so hoch wie der Platz darüber.
  function fitMenu() {
    const bar = menu.closest('.chat-input-bar');
    if (!bar || menu.classList.contains('hidden')) return;
    menu.style.maxHeight = `min(64dvh, 38rem, ${Math.max(140, Math.round(bar.getBoundingClientRect().top) - 18)}px)`;
  }
  window.addEventListener('resize', fitMenu);

  byId('myai-context-trigger').addEventListener('click', () => {
    if (!menu.classList.contains('hidden')) { closeMenu(); return; }
    menu.classList.remove('hidden');
    byId('myai-context-picker')?.classList.add('open');
    byId('myai-context-trigger').setAttribute('aria-expanded', 'true');
    fitMenu();
    window.dispatchEvent(new CustomEvent('myai:brain-menu'));
    render();
  });
  byId('myai-context-brain-link').addEventListener('click', () => { closeMenu(); window.__myaiOpenBrain?.(); });
  // Ein Knopf öffnet etwas anderes (Dokumente des Chats, Postfach verbinden): das Menü schließt sich.
  for (const part of ['myai-context-documents-open', 'myai-context-you', 'myai-context-model']) {
    byId(part).addEventListener('click', event => {
      if (event.target.closest('button')) window.setTimeout(closeMenu, 0);
    });
  }
  document.addEventListener('click', event => {
    if (!event.target.closest('#myai-context-picker')) closeMenu();
  }, true);
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') closeMenu();
  });
  // „Neue Persönlichkeit …“ in der Auswahl öffnet das Formular: das Menü steht nicht davor.
  window.addEventListener('myai:open-personas', closeMenu);
  window.addEventListener('myai:chat-mode-changed', event => {
    state.mode = event.detail?.mode || 'standard';
    render();
  });
  window.addEventListener('myai:brain-changed', event => {
    state.prefs = event.detail;
    render();
  });
  window.addEventListener('myai:session-changed', () => {
    if (hasSavedChat()) state.pendingQuiet = false;
    render();
  });
  for (const name of ['myai:sessions-updated', 'myai:project-chat-started', 'myai:persona-changed',
    'myai:about-changed', 'myai:projects-updated', 'myai:web-access']) window.addEventListener(name, render);
  byId('incognito-toggle')?.addEventListener('change', render);

  window.__myaiGetContextSelection = effectiveSelection;
  window.__myaiRefreshContext = render;
  window.__myaiEnableCurrentItemContext = () => chooseItem(true);
  window.__myaiIsPendingQuiet = () => state.pendingQuiet;
  window.__myaiClearPendingQuiet = () => { state.pendingQuiet = false; render(); };
  render();
  window.setInterval(render, 1500);
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
else init();
