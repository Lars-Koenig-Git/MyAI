// U4: the assistant's name in one place. The person can call MyAI whatever
// they like; the interface, answers, voice and notices take the name from here.
let current = 'MyAI';
const listeners = new Set();

// Interface parts that may say the name. People's own content (chats, mails,
// documents, memories) is never rewritten.
const CHROME = [
  '.sidebar-brand-title', '.welcome-name', '.welcome-screen', '#myai-primary-nav', '#settings-modal',
  '#myai-automations-modal', '#myai-terminal-modal', '.myai-live-activity', '#myai-assistant-status', '.chat-input-bar',
  '#myai-mode-menu', '#myai-context-menu', '.myai-chat-home', '#myai-project-view', '#memory-modal .memory-desc',
  '.myai-protocol', '.myai-mail-draft-card small', '.myai-perspectives small', '.myai-area-hint',
  '#memory-modal .myai-says', '#myai-brain [data-brain-page="rules"]', '#myai-brain-head', '.myai-brain-box', '.myai-brain-tabs', '.myai-brain-note',
  '.myai-connector-copy', '.myai-workspace-assistant-trigger', '[data-myai-assistant-heading]',
  '[data-card-action="ask"]', '.search-popup-heading', '#search-input', '#sidebar-search-btn', '#rail-search-btn',
];
// What the person wrote or named inside those parts: messages, chat and project
// titles, search hits, history lists, file names and their own settings entries.
const CONTENT = [
  '#chat-history .msg', '.msg-content', '.myai-live-question', '#doc-editor-textarea', '.myai-mail-reader article',
  '.memory-item', '.skill-card', '.myai-way-card', 'textarea', '[contenteditable="true"]', '#current-meta',
  '.myai-prompt-former pre',
  '[data-chat-id]', '[data-session-id]', '[data-project-name]', '[data-sidebar-project-name]', '.session-item',
  '.myai-pv-heading h1', '.myai-board-chat', '.myai-board-row', '.myai-pv-file', '.myai-pv-folder-head', '#myai-pv-sources',
  '#myai-pv-document-matches', '#myai-pv-name', '#search-results', '#myai-context-project-title',
  '.thumb', '[data-snapshot]', '[data-account]', '.myai-protocol-summary', '.myai-confirmation-quote',
  '.myai-schedule-title', '.myai-schedule-what', '#myai-persona-now p', '.myai-persona-form-title',
].join(', ');
const ATTRIBUTES = ['placeholder', 'title', 'aria-label'];

export function assistantName() {
  return current;
}

export function onAssistantName(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function replaceIn(root, from, to) {
  if (!root || from === to) return;
  const pattern = new RegExp(`\\b${from.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\b`, 'g');
  const element = root.nodeType === Node.ELEMENT_NODE ? root : root.parentElement;
  if (element?.closest?.(CONTENT)) return;
  if (root.nodeType === Node.TEXT_NODE) {
    if (pattern.test(root.nodeValue)) root.nodeValue = root.nodeValue.replace(pattern, () => to);
    return;
  }
  for (const name of ATTRIBUTES) {
    const value = root.getAttribute?.(name);
    if (value && pattern.test(value)) root.setAttribute(name, value.replace(pattern, () => to));
  }
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
    acceptNode: node => (node.nodeType === Node.ELEMENT_NODE && node.matches(CONTENT)
      ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
  });
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (node.nodeType === Node.TEXT_NODE) {
      if (pattern.test(node.nodeValue)) node.nodeValue = node.nodeValue.replace(pattern, () => to);
    } else {
      for (const name of ATTRIBUTES) {
        const value = node.getAttribute(name);
        if (value && pattern.test(value)) node.setAttribute(name, value.replace(pattern, () => to));
      }
    }
  }
}

// The chat title is the person's, except the default title of a new chat.
const DEFAULT_TITLE = /^(?:MyAI|Odysseus) Chat$/;
let defaultTitle = '';
function renameDefaultTitle() {
  const meta = document.querySelector('#current-meta');
  if (!meta || window.sessionModule?.getCurrentSessionId?.()) return;
  const text = meta.textContent;
  if ((DEFAULT_TITLE.test(text) || text === defaultTitle) && text !== `${current} Chat`) {
    defaultTitle = meta.textContent = `${current} Chat`;
  }
}

function applyAll(from, to) {
  document.title = document.title.replace(/\bMyAI\b/g, () => to).replace(new RegExp(`\\b${from}\\b`, 'g'), () => to);
  for (const selector of CHROME) {
    for (const root of document.querySelectorAll(selector)) replaceIn(root, from, to);
  }
  // The message box is a text field (its text is the person's); only its hint says the name.
  const box = document.querySelector('#message');
  if (box?.placeholder) box.placeholder = box.placeholder.replace(new RegExp(`\\b(?:MyAI|${from})\\b`, 'g'), () => to);
  // Sender lines above answers carry the name in their own element.
  for (const sender of document.querySelectorAll('.myai-sender-name')) sender.textContent = to;
  renameDefaultTitle();
}

let observer = null;
function watch() {
  if (observer || current === 'MyAI') return;
  // New interface parts (dialogs, cards, status lines) appear later; rename them as they come.
  observer = new MutationObserver(records => {
    for (const record of records) {
      for (const node of record.addedNodes) {
        const element = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
        if (!element) continue;
        if (CHROME.some(selector => element.closest(selector))) {
          replaceIn(node, 'MyAI', current);
          continue;
        }
        // Only the interface parts inside a new block; the rest may be the person's text.
        if (node.nodeType !== Node.ELEMENT_NODE) continue;
        for (const selector of CHROME) {
          for (const root of node.querySelectorAll(selector)) replaceIn(root, 'MyAI', current);
        }
      }
      if (record.target.id === 'current-meta') renameDefaultTitle();
    }
  });
  observer.observe(document.body, {childList: true, subtree: true, characterData: false});
  const box = document.querySelector('#message');
  if (box) {
    new MutationObserver(() => {
      if (current !== 'MyAI' && /\bMyAI\b/.test(box.placeholder)) box.placeholder = box.placeholder.replace(/\bMyAI\b/g, () => current);
    }).observe(box, {attributes: true, attributeFilter: ['placeholder']});
  }
}

export function setAssistantName(value) {
  const name = typeof value === 'string' && value.trim() ? value.trim() : 'MyAI';
  const previous = current;
  current = name;
  applyAll(previous === name ? 'MyAI' : previous, name);
  if (name !== 'MyAI') watch();
  for (const listener of listeners) listener(name);
  return current;
}

export async function loadAssistantName(fetchImpl = (...args) => fetch(...args)) {
  try {
    const response = await fetchImpl('/api/myai/assistant/name', {cache: 'no-store'});
    if (response.ok) setAssistantName((await response.json()).name);
  } catch { /* the default name stays */ }
  return current;
}

export async function saveAssistantName(value, fetchImpl = (...args) => fetch(...args)) {
  const response = await fetchImpl('/api/myai/assistant/name', {method: 'PUT',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify({name: value})});
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Der Name ließ sich nicht speichern.');
  return setAssistantName(result.name);
}
