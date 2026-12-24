// Nachdenken: „Schnell“ oder „Gründlich“, eine Auswahl für alle Modelle und Chats, gemerkt auf diesem Gerät.
// Sie steht im Menü am Eingabefeld und gilt für den normalen Chat.

const KEY = 'myai-thinking';
const NAMES = {quick: 'Schnell', thorough: 'Gründlich'};
const shown = {mode: 'standard', name: 'Chat'};

export function thinking() {
  try { return localStorage.getItem(KEY) === 'thorough' ? 'thorough' : 'quick'; } catch (_) { return 'quick'; }
}

/** Name the mode and, in the normal chat, how long MyAI thinks. */
export function renderThinking(mode = shown.mode, name = shown.name) {
  Object.assign(shown, {mode, name});
  const chosen = thinking();
  const applies = mode === 'standard';
  const label = document.getElementById('myai-thinking-label');
  if (label) label.textContent = applies ? NAMES[chosen] : '';
  const trigger = document.getElementById('myai-mode-trigger');
  if (trigger) {
    trigger.title = `Chatmodus: ${name}${applies ? `, ${NAMES[chosen]}` : ''}`;
    trigger.setAttribute('aria-label', trigger.title);
    trigger.classList.toggle('is-thorough', applies && chosen === 'thorough');
  }
  const choice = document.getElementById('myai-thinking-choice');
  if (choice) choice.hidden = !applies;
  for (const button of document.querySelectorAll('[data-myai-thinking]')) {
    const selected = button.dataset.myaiThinking === chosen;
    button.classList.toggle('active', selected);
    button.setAttribute('aria-checked', String(selected));
  }
}

export function initThinking(done) {
  for (const button of document.querySelectorAll('[data-myai-thinking]')) {
    button.addEventListener('click', () => {
      try { localStorage.setItem(KEY, button.dataset.myaiThinking); } catch (_) { /* gilt dann bis zum Neuladen nicht */ }
      renderThinking();
      done?.();
      document.getElementById('message')?.focus();
    });
  }
  renderThinking();
}
