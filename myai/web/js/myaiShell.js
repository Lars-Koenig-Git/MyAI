// MyAI shell adapter: keeps upstream compatibility IDs behind a simpler,
// workspace navigation and exposes Research/Perspectives as modes of
// the main chat instead of separate destinations.

import Modals from './modalManager.js?v=20261210v10';
import { getMyAIProfile, openProviderSetup } from './myaiProviderSetup.js?v=20261223v52';
import myaiOrganizer from './myaiOrganizer.js?v=20261223v51';
import { initThinking, renderThinking } from './myaiThinking.js?v=20261210v10';
import { handleMailOauthRedirect, openManagedMail } from './myaiWorkspaceOnboarding.js?v=20261224v56';
import { handleCalendarOauthRedirect } from './myaiCalendarConnector.js?v=20261224v56';
import { openCalendar } from './calendar.js?v=20261224v56';
import { openGallery } from './gallery.js?v=20261224v56';
import { showBrainSurface } from './myaiBrain.js?v=20261224v56';

// Kontakte stehen hinter Mail: sind beide offen (Kontakte aus der Mail heraus), bleibt der Bereich „Mail“.
const WORKSPACE_MODAL_IDS = {
  mail: 'email-lib-modal',
  contacts: 'myai-contacts-modal',
  calendar: 'calendar-modal',
  documents: 'doclib-modal',
  gallery: 'gallery-modal',
  tasks: 'myai-organizer-modal',
  brain: 'memory-modal',
  automations: 'myai-automations-modal',
  terminal: 'myai-terminal-modal',
};

const WORKSPACE_CLOSE_IDS = {
  mail: 'email-lib-close',
  contacts: 'myai-contacts-close',
  calendar: 'cal-close',
  documents: 'doclib-close',
  gallery: 'gallery-close',
  tasks: 'myai-organizer-close',
  brain: 'close-memory-modal',
  automations: 'myai-automations-close',
  terminal: 'myai-terminal-close',
};

const MODE_LABELS = {
  mail: 'E-Mail',
  standard: 'Chat',
  work: 'Aufträge',
  research: 'Deep Research',
  literature: 'Literaturrecherche',
  perspectives: 'Perspektiven',
};

let activeWorkspace = 'chat';
let activeMode = 'standard';
let workspaceTransitionUntil = 0;
let workspaceSyncTimer = 0;

function byId(id) {
  return document.getElementById(id);
}

// The area of an installed package („package:<id>“) is a workspace like Mail; its page belongs to myaiExtensions.js.
const PACKAGE = 'package:';
const packageArea = () => window.myaiExtensionArea?.shown?.() || '';

function isVisible(element) {
  if (!element || element.classList.contains('hidden')) return false;
  return getComputedStyle(element).display !== 'none';
}

function setWorkspaceState(workspace) {
  const changed = activeWorkspace !== workspace
    || document.body.dataset.myaiWorkspace !== workspace;
  activeWorkspace = workspace;
  if (document.body.dataset.myaiWorkspace !== workspace) {
    document.body.dataset.myaiWorkspace = workspace;
  }
  // Ein Bereich mit eigenen Reitern bleibt markiert, auch wenn gerade ein Dokument darin vorn steht. Eine Anwendung im
  // Reiter eines Chats gehört zum Chat. Im Projekt ist das Projekt markiert (myaiProjectPlace.js).
  let shown = document.body.dataset.myaiArea || (document.body.dataset.myaiEmbedded ? 'chat' : workspace);
  if (shown === 'chat' && document.body.dataset.myaiProject) shown = document.body.dataset.myaiProjectArea || 'project';
  const allChats = byId('chats-library-btn');
  if (shown === 'chats') allChats?.setAttribute('aria-current', 'page');
  else allChats?.removeAttribute('aria-current');
  document.querySelectorAll('.myai-primary-nav [data-myai-workspace]').forEach(button => {
    const selected = button.dataset.myaiWorkspace === shown;
    if (button.classList.contains('active') !== selected) {
      button.classList.toggle('active', selected);
    }
    if (selected && button.getAttribute('aria-current') !== 'page') {
      button.setAttribute('aria-current', 'page');
    } else if (!selected && button.hasAttribute('aria-current')) {
      button.removeAttribute('aria-current');
    }
  });
  // The workspace observer also sees the class and style changes made by
  // workspace children. Re-announcing an unchanged destination would make
  // listeners such as Mail onboarding refetch on every render mutation.
  if (!changed) return;
  try {
    window.dispatchEvent(new CustomEvent('myai:workspace-changed', { detail: { workspace } }));
  } catch (_) {}
}

function closePrimaryWorkspace(workspace, modalId) {
  // Kontakte, die aus der Mail heraus offen sind, gehen mit ihr; Kontakte als eigener Bereich oder Reiter bleiben.
  if (workspace === 'mail' && document.body.classList.contains('myai-mail-contacts-open')) {
    const contacts = byId('myai-contacts-modal');
    contacts?.classList.add('hidden');
    contacts?.setAttribute('aria-hidden', 'true');
    document.body.classList.remove('myai-mail-contacts-open');
  }
  const modal = byId(modalId);
  if (!modal || !isVisible(modal)) return;
  const closeButton = byId(WORKSPACE_CLOSE_IDS[workspace]);
  if (closeButton) {
    closeButton.click();
    // Primary destinations switch like pages. Some upstream close handlers
    // animate a former floating modal for 250 ms; hide that old surface
    // immediately so it cannot flash above the destination the user chose.
    modal.classList.add('hidden');
    modal.style.display = 'none';
    return;
  }
  try { Modals.close(modalId); } catch (_) {}
}

function closeWorkspace(workspace) {
  if (workspace.startsWith(PACKAGE) && packageArea() === workspace.slice(PACKAGE.length)) window.myaiExtensionArea.close();
  const modalId = WORKSPACE_MODAL_IDS[workspace];
  if (modalId) closePrimaryWorkspace(workspace, modalId);
}

// Angeheftete Fenster (Reiter in einem Chat, rechts neben dem Chat) bleiben, wenn daneben etwas anderes aufgeht.
const pinnedWorkspaces = () => (document.body.dataset.myaiPane || '').split(' ').filter(Boolean);

function workspaceOpen(workspace) {
  if (workspace.startsWith(PACKAGE)) return packageArea() === workspace.slice(PACKAGE.length);
  return Boolean(WORKSPACE_MODAL_IDS[workspace]) && isVisible(byId(WORKSPACE_MODAL_IDS[workspace]));
}

function closeOtherPrimaryWorkspaces(except = '', keep = []) {
  const pinned = pinnedWorkspaces();
  Object.entries(WORKSPACE_MODAL_IDS).forEach(([workspace, modalId]) => {
    if (workspace === except || pinned.includes(workspace) || keep.includes(workspace)) return;
    closePrimaryWorkspace(workspace, modalId);
  });
  if (packageArea() && except !== PACKAGE + packageArea()) window.myaiExtensionArea.close();
}

// keep: Anwendungen, die neben dieser offen bleiben (die Reiter eines Chats zeigen zwei zugleich).
// activate: false öffnet einen Bereich nur als Nebenfenster, ohne data-myai-workspace umzuschalten.
async function openWorkspace(workspace, { focusComposer = true, keep = [], project = '', projectArea = '', activate = true } = {}) {
  const organizer = workspace === 'tasks';
  const area = workspace.startsWith(PACKAGE) ? workspace.slice(PACKAGE.length) : '';
  if (!organizer && !area && !Object.prototype.hasOwnProperty.call(WORKSPACE_MODAL_IDS, workspace)
      && workspace !== 'chat' && workspace !== 'chats') return;
  workspaceTransitionUntil = Date.now() + 450;
  if (activate) setWorkspaceState(workspace);

  // OR1: der Bereich „Chats“ nutzt dieselbe Fläche wie „Dokumente“, nur mit der Chatliste.
  if (workspace === 'chats') {
    closeOtherPrimaryWorkspaces('', keep);
    const open = byId('doclib-modal');
    if (open) {
      window.documentModule?.closeLibrary?.();
      open.remove();
    }
    window.documentModule?.openLibrary?.({ tab: 'chats', chatHistoryOnly: true, project, area: projectArea });
    if (activate) setWorkspaceState('chats');
    return;
  }

  if (workspace === 'chat') {
    closeOtherPrimaryWorkspaces('', keep);
    if (activate) setWorkspaceState('chat');
    if (focusComposer && activeMode !== 'mail') byId('message')?.focus();
    return;
  }

  if (area) {
    closeOtherPrimaryWorkspaces(workspace, keep);
    if (!window.myaiExtensionArea?.show(area)) {
      if (activate) setWorkspaceState('chat');
      return;
    }
    if (activate) setWorkspaceState(workspace);
    return;
  }

  if (organizer) {
    closeOtherPrimaryWorkspaces('tasks', keep);
    await myaiOrganizer.open({view: 'todos'});
    return;
  }

  closeOtherPrimaryWorkspaces(workspace, keep);
  const modalId = WORKSPACE_MODAL_IDS[workspace];
  // closePrimaryWorkspace() hid this surface inline when the person switched
  // away; opening it again must not stay invisible behind that (Gehirn
  // after "Ausführen" on the phone).
  if (byId(modalId)?.style.display === 'none') byId(modalId).style.display = '';
  const contactsStay = keep.includes('contacts') || pinnedWorkspaces().includes('contacts');
  if (workspace === 'mail' && !contactsStay) window.myaiContacts?.close?.();
  if (workspace === 'documents') {
    const openDocumentSurface = byId(modalId);
    if (isVisible(openDocumentSurface) && openDocumentSurface?.dataset.myaiSurface !== 'documents') {
      window.documentModule?.closeLibrary?.();
      openDocumentSurface.remove();
    }
  }
  // A Gehirn that is just closing counts as closed: opening it again keeps it open.
  const closing = workspace === 'brain' && byId(modalId)?.querySelector('.modal-closing');
  if (closing || !isVisible(byId(modalId))) {
    if (workspace === 'mail') {
      openManagedMail();
    }
    if (workspace === 'calendar') openCalendar();
    if (workspace === 'gallery') openGallery();
    if (workspace === 'contacts') await window.myaiContacts?.open?.();
    if (workspace === 'documents') {
      if (window.documentModule?.openLibrary) {
        window.documentModule.openLibrary({ tab: 'documents', documentsOnly: true });
      }
      else window.setTimeout(() => {
        window.documentModule?.openLibrary?.({ tab: 'documents', documentsOnly: true });
      }, 100);
    }
    if (workspace === 'brain') showBrainSurface('main');
    if (workspace === 'automations') window.myaiAutomationsArea?.open();
    if (workspace === 'terminal') window.myaiTerminalArea?.open();
  }
  if (activate) setWorkspaceState(workspace);
}

// Die Dokumentfläche zeigt entweder „Dokumente“ oder „Chats“ (OR1).
function surfaceWorkspace(workspace) {
  if (workspace === 'documents' && byId('doclib-modal')?.dataset.myaiSurface === 'chats') return 'chats';
  return workspace;
}

function syncWorkspaceFromVisibleModals() {
  if (Date.now() < workspaceTransitionUntil) {
    // A user can close a workspace while its opening transition is still in
    // progress. The close mutation is then the last mutation we receive, so
    // schedule one guaranteed reconciliation after the transition window.
    window.clearTimeout(workspaceSyncTimer);
    workspaceSyncTimer = window.setTimeout(() => {
      workspaceSyncTimer = 0;
      syncWorkspaceFromVisibleModals();
    }, Math.max(0, workspaceTransitionUntil - Date.now()) + 16);
    return;
  }
  const pinned = pinnedWorkspaces();
  const visible = Object.entries(WORKSPACE_MODAL_IDS).find(([workspace, id]) => {
    const modal = byId(id);
    return !pinned.includes(workspace) && isVisible(modal);
  });
  setWorkspaceState(surfaceWorkspace(visible?.[0]) || (packageArea() ? PACKAGE + packageArea() : 'chat'));
}

function closeModeMenu() {
  byId('myai-mode-menu')?.classList.add('hidden');
  byId('myai-mode-picker')?.classList.remove('open');
  byId('myai-mode-trigger')?.setAttribute('aria-expanded', 'false');
}

function renderMode(mode) {
  activeMode = mode;
  const name = MODE_LABELS[mode] || MODE_LABELS.standard;
  const label = byId('myai-mode-label');
  if (label) label.textContent = name;
  renderThinking(mode, name);
  document.querySelectorAll('[data-myai-chat-mode][role="menuitemradio"]').forEach(button => {
    const selected = button.dataset.myaiChatMode === mode;
    button.classList.toggle('active', selected);
    button.setAttribute('aria-checked', selected ? 'true' : 'false');
  });
  try {
    window.dispatchEvent(new CustomEvent('myai:chat-mode-changed', { detail: { mode } }));
  } catch (_) {}
}

// Other MyAI modules (context receipts and workspace assistants) need the
// public product mode, not the legacy internal agent/chat toggle.
window.__myaiGetMode = () => activeMode;
window.myaiOpenChats = () => openWorkspace('chats', { focusComposer: false });
window.__myaiOpenWorkspace = openWorkspace;
window.__myaiSelectMode = selectMode;

function setResearchEnabled(enabled) {
  const checkbox = byId('research-toggle');
  const indicator = byId('research-toggle-btn');
  if (checkbox) {
    checkbox.checked = enabled;
    checkbox.dispatchEvent(new Event('change', { bubbles: true }));
  }
  if (indicator) {
    indicator.style.display = enabled ? 'inline-flex' : 'none';
    indicator.classList.toggle('active', enabled);
  }
}

async function selectMode(mode) {
  if (!Object.prototype.hasOwnProperty.call(MODE_LABELS, mode)) mode = 'standard';
  closeModeMenu();
  // B1: Perspektiven run in MyAI's own comparison, not Odysseus' compare module.
  if (mode === 'work') mode = 'standard';
  // The current assistant carries this choice in its own authenticated turn.
  setResearchEnabled(false);
  renderMode(mode);
  if (mode !== 'mail') byId('message')?.focus();
}

function refreshModelSetup() {
  window.dispatchEvent(new Event('myai:refresh-provider-display'));
}

function mirrorNotificationDots() {
  const pairs = [
    [byId('email-unread-dot'), byId('myai-mail-dot')],
    [byId('assistant-notif-dot'), byId('myai-tasks-dot')],
  ];
  pairs.forEach(([source, target]) => {
    if (!target) return;
    const visible = source && getComputedStyle(source).display !== 'none';
    target.classList.toggle('visible', Boolean(visible));
  });
}

/* Composer tools carry engineering names ("RAG", "Prompt", "Workspace") that
   mean nothing to someone who just wants to ask a question. Rename them in the
   everyday MyDL surface; the tools themselves are unchanged. */
const COMPOSER_TOOL_LABELS = Object.freeze({
  'overflow-rag-btn': 'In meinen Dateien suchen',
});

const COMPOSER_TOOL_TITLES = Object.freeze({
  'rag-indicator-btn': 'Sucht in deinen Dateien – zum Ausschalten klicken',
});

function applyPublicLabels() {
  const meta = byId('current-meta');
  if (meta && (!meta.textContent || meta.textContent === 'Odysseus Chat')) meta.textContent = 'MyAI Chat';
  document.querySelectorAll('#settings-modal [data-settings-tab="email"] span').forEach(node => {
    if (node.textContent.trim() === 'Email') node.textContent = 'Mail';
  });
  Object.entries(COMPOSER_TOOL_LABELS).forEach(([id, label]) => {
    const span = byId(id)?.querySelector('span:not(.overflow-active-dot)');
    if (span) span.textContent = label;
  });
  Object.entries(COMPOSER_TOOL_TITLES).forEach(([id, title]) => {
    const button = byId(id);
    if (!button) return;
    button.title = title;
    button.setAttribute('aria-label', title);
  });
}

// O1 Paket 5a: the model is a small net symbol top right in the input box. Its name shows on hover (title), to
// screen readers („Modell: <Name>“) and on a long press; a tap opens the choice as before (myaiAssistant.js).
function initModelSymbol() {
  const button = byId('model-picker-btn');
  const label = byId('model-picker-label');
  if (!button || !label) return;
  const describe = () => {
    const name = label.textContent.trim();
    const chosen = name && !document.body.classList.contains('myai-needs-provider');
    const text = chosen ? `Modell: ${name}` : name || 'Modell wählen';
    if (button.title !== text) button.title = text;
    if (button.getAttribute('aria-label') !== text) button.setAttribute('aria-label', text);
  };
  new MutationObserver(describe).observe(label, {childList: true, characterData: true, subtree: true});
  window.addEventListener('myai:chat-model-state', describe);
  describe();

  let timer = 0;
  let pressed = false;
  const stop = () => { window.clearTimeout(timer); timer = 0; };
  button.addEventListener('pointerdown', event => {
    if (event.pointerType === 'mouse') return;
    pressed = false;
    stop();
    timer = window.setTimeout(() => {
      timer = 0;
      pressed = true;
      describe();
      import('./ui.js?v=20261223v51').then(ui => ui.showToast(button.title)).catch(() => {});
    }, 550);
  });
  for (const name of ['pointerup', 'pointercancel', 'pointerleave']) button.addEventListener(name, stop);
  button.addEventListener('contextmenu', event => event.preventDefault());
  // After a long press the finger lifts: that is no tap, so the choice stays closed.
  window.addEventListener('click', event => {
    if (!pressed || !event.target.closest?.('#model-picker-btn')) return;
    pressed = false;
    event.preventDefault();
    event.stopImmediatePropagation();
  }, true);
}

// O1 ST4: der Kopf eines Chats zeigt dessen Titel. Ein neuer Chat hat den Standardtitel („MyAI Chat“, mit
// eigenem Namen der Assistenz entsprechend, myaiName.js).
let shownTitle = '';
function showChatTitle() {
  const meta = byId('current-meta');
  if (!meta || meta.querySelector('input')) return;
  const id = window.sessionModule?.getCurrentSessionId?.();
  const name = id
    ? String(window.sessionModule?.getSessions?.()?.find(session => String(session.id) === String(id))?.name || '').trim()
    : '';
  if (name) {
    if (meta.textContent !== name) meta.textContent = name;
    shownTitle = name;
  } else if (!id && shownTitle && meta.textContent === shownTitle) {
    meta.textContent = 'MyAI Chat';
    shownTitle = '';
  }
}

function init() {
  document.body.dataset.myaiWorkspace = 'chat';
  getMyAIProfile()
    .then(profile => {
      document.documentElement.dataset.myaiProfileVersion = String(profile.schema_version || '');
    })
    .catch(() => {});
  applyPublicLabels();
  initModelSymbol();
  renderMode('standard');
  refreshModelSetup();
  mirrorNotificationDots();

  // Scope this to the actual navigation. The body also carries
  // data-myai-workspace as state; treating it as a button made every click in
  // Mail bubble into openWorkspace('mail'), including the close button.
  // One listener for the fixed areas and those of installed packages (added later by myaiExtensions.js).
  byId('myai-primary-nav')?.addEventListener('click', event => {
    const button = event.target.closest('[data-myai-workspace]');
    if (button) openWorkspace(button.dataset.myaiWorkspace);
  });

  byId('myai-mode-trigger')?.addEventListener('click', event => {
    event.stopPropagation();
    const menu = byId('myai-mode-menu');
    const willOpen = menu?.classList.contains('hidden');
    menu?.classList.toggle('hidden', !willOpen);
    byId('myai-mode-picker')?.classList.toggle('open', Boolean(willOpen));
    byId('myai-mode-trigger')?.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
  });
  document.querySelectorAll('[data-myai-chat-mode]').forEach(button => {
    button.addEventListener('click', () => selectMode(button.dataset.myaiChatMode));
  });
  initThinking(closeModeMenu);
  byId('research-toggle-btn')?.addEventListener('click', () => {
    window.setTimeout(() => {
      if (!byId('research-toggle')?.checked) renderMode('standard');
    }, 0);
  });

  byId('myai-connect-provider-btn')?.addEventListener('click', openProviderSetup);
  byId('model-picker-btn')?.addEventListener('click', event => {
    if (!event.currentTarget.classList.contains('myai-needs-provider')) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    openProviderSetup();
  }, true);
  byId('model-picker-add-models-btn')?.addEventListener('click', event => {
    event.preventDefault();
    event.stopImmediatePropagation();
    closeModeMenu();
    openProviderSetup();
  }, true);

  document.addEventListener('click', event => {
    if (!event.target.closest('#myai-mode-picker')) closeModeMenu();
  });
  // Mature workspace modules own their close behavior. Observe those existing
  // buttons in the capture phase so a modal that removes itself immediately
  // (Mail) still returns the product shell to Chat. Delayed close animations
  // get a second reconciliation without overriding a newly chosen workspace.
  document.addEventListener('click', event => {
    const match = Object.entries(WORKSPACE_CLOSE_IDS)
      .find(([, closeId]) => event.target.closest?.(`#${closeId}`));
    if (!match) return;
    const [workspace] = match;
    const reconcileClosedWorkspace = () => {
      // „Chats“ schließt über denselben Knopf wie „Dokumente“.
      if (activeWorkspace !== workspace && !(activeWorkspace === 'chats' && workspace === 'documents')) return;
      if (!isVisible(byId(WORKSPACE_MODAL_IDS[workspace]))) setWorkspaceState('chat');
    };
    window.setTimeout(reconcileClosedWorkspace, 0);
    window.setTimeout(reconcileClosedWorkspace, 320);
  }, true);
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') closeModeMenu();
  });

  window.addEventListener('odysseus:modal-opened', event => {
    const match = Object.entries(WORKSPACE_MODAL_IDS).find(([, id]) => id === event.detail?.id);
    if (match && pinnedWorkspaces().includes(match[0])) return;
    if (match?.[0] === 'tasks') {
      closeOtherPrimaryWorkspaces('tasks');
      setWorkspaceState('tasks');
    } else if (match) setWorkspaceState(surfaceWorkspace(match[0]));
  });
  window.addEventListener('myai:model-configuration-changed', refreshModelSetup);
  window.addEventListener('myai:sessions-updated', refreshModelSetup);
  window.addEventListener('myai:session-changed', refreshModelSetup);
  window.addEventListener('myai:session-changed', showChatTitle);
  window.addEventListener('myai:sessions-updated', showChatTitle);
  window.addEventListener('myai:session-changed', event => {
    // Die Reiter eines Chats räumen ihre Anwendung selbst weg und merken sich vorher die Ansicht.
    if ((event.detail?.id || event.detail?.shown) && !document.body.dataset.myaiEmbedded
        && (packageArea() || Object.values(WORKSPACE_MODAL_IDS).some(id => isVisible(byId(id))))) {
      void openWorkspace('chat', {focusComposer: false});
    }
  });

  let observerFrame = 0;
  const observer = new MutationObserver(() => {
    if (observerFrame) return;
    observerFrame = window.requestAnimationFrame(() => {
      observerFrame = 0;
      syncWorkspaceFromVisibleModals();
      mirrorNotificationDots();
      // Ein neuer Chat (ohne Ereignis, myaiAssistant.js) zeigt wieder den Standardtitel.
      showChatTitle();
    });
  });
  observer.observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['class', 'style', 'data-myai-project', 'data-myai-project-area', 'data-myai-area'] });
  void handleMailOauthRedirect(async () => openWorkspace('mail'));
  void handleCalendarOauthRedirect(() => openWorkspace('calendar'));
}

// Android „Zurück“ (platforms/android/HostWebView.goBack asks here first): close the topmost open
// thing – a question, a window, a menu or sheet, the side bar – one per press. Only when nothing is
// open does the app go back or into the background, as on every Android app.
const BACK_MENUS = [
  ['#model-picker-menu', 'hidden'], ['#myai-mode-menu', 'hidden'], ['#myai-context-menu', 'hidden'],
  ['#overflow-menu', 'hidden'], ['#export-dropdown-menu', 'open'],
];

function shown(element) {
  return !!element && element.getClientRects().length > 0 && getComputedStyle(element).visibility !== 'hidden';
}

function openMenu([selector, how]) {
  const menu = document.querySelector(selector);
  if (!menu || menu.classList.contains('closing') || !shown(menu)) return null;
  return (how === 'open' ? menu.classList.contains('open') : !menu.classList.contains('hidden')) ? menu : null;
}

function tapOutside() {
  // The menus close like on a tap next to them; their own handlers tidy up.
  const target = document.documentElement;
  target.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, cancelable: true}));
  target.dispatchEvent(new MouseEvent('mousedown', {bubbles: true, cancelable: true}));
  target.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true}));
}

export function closeTopmost() {
  for (const name of ['confirm', 'prompt']) {
    const overlay = byId(`styled-${name}-overlay`);
    if (isVisible(overlay) && shown(overlay)) { byId(`styled-${name}-cancel`)?.click(); return true; }
  }
  const dialog = [...document.querySelectorAll('dialog[open]')].filter(item => item.matches(':modal')).at(-1);
  if (dialog) {
    if (typeof dialog.requestClose === 'function') dialog.requestClose(); else dialog.close();
    return true;
  }
  const menus = BACK_MENUS.map(openMenu).filter(Boolean);
  if (menus.length) {
    tapOutside();
    for (const [selector, how] of BACK_MENUS) {
      const menu = openMenu([selector, how]);
      if (menu) menu.classList[how === 'open' ? 'remove' : 'add'](how);
    }
    return true;
  }
  const mailWindow = document.querySelector('#myai-chat-mail:not([hidden]) [data-close]');
  if (mailWindow && shown(mailWindow)) { mailWindow.click(); return true; }
  // Windows (Einstellungen, Mail, Kalender, Dokumente …) and registered menus: the app's own
  // Escape order closes exactly one and marks the key as handled.
  const escape = new KeyboardEvent('keydown', {key: 'Escape', code: 'Escape', bubbles: true, cancelable: true});
  return !document.body.dispatchEvent(escape);
}
window.__myaiBack = closeTopmost;

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
else init();

export { closeWorkspace, openWorkspace, selectMode, workspaceOpen };
