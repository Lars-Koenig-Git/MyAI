// One header for every area (B2 #13): left the title with its sign (and a count where the area has
// one), right „MyAI fragen“ and „Zurück zum Chat“. The ✕ stays in the page for Escape and the shell, but a PC
// does not show it while the area is open from the sidebar (myai.css); the phone has its bar at the bottom.
// A consistent "Ask MyAI" handoff from Mail, Contacts, Calendar, Documents, To-dos, the Gehirn and Automationen.
// The user reviews the prompt in the main chat before sending. Only an opaque,
// owner-resolved item pointer crosses the workspace boundary.

const MODALS = {
  mail: { id: 'email-lib-modal', close: 'email-lib-close', label: 'Mail' },
  contacts: { id: 'myai-contacts-modal', close: 'myai-contacts-close', label: 'Kontakte' },
  calendar: { id: 'calendar-modal', close: 'cal-close', label: 'Kalender' },
  documents: { id: 'doclib-modal', close: 'doclib-close', label: 'Dokumente' },
  tasks: { id: 'myai-organizer-modal', close: 'myai-organizer-close', label: 'To-dos' },
  // The chat cannot look at photos, so the Galerie offers no „MyAI fragen“ that could not help.
  gallery: { id: 'gallery-modal', close: 'gallery-close', label: 'Galerie', ask: false },
  brain: { id: 'memory-modal', close: 'close-memory-modal', label: 'Wissen und Verhalten' },
  automations: { id: 'myai-automations-modal', close: 'myai-automations-close', label: 'Automationen' },
  // MyAI liest im Terminal nicht mit, also gibt es dort nichts zu fragen.
  terminal: { id: 'myai-terminal-modal', close: 'myai-terminal-close', label: 'Terminal', ask: false },
};

const SUGGESTIONS = {
  mail: [
    ['Fass das zusammen', 'chat'],
    ['Was muss ich tun?', 'chat'],
    ['Schreib eine Antwort', 'work'],
  ],
  contacts: [
    ['Schreib dieser Person eine Mail', 'chat'],
    ['Hilf mir, ein Gespräch vorzubereiten', 'chat'],
    ['Plane, wie ich nachfasse', 'work'],
  ],
  calendar: [
    ['Hilf mir, mich vorzubereiten', 'chat'],
    ['Erklär mir diesen Termin', 'chat'],
    ['Verschieb den Termin', 'work'],
  ],
  documents: [
    ['Fass das zusammen', 'chat'],
    ['Was sind die nächsten Schritte?', 'chat'],
    ['Verbessere dieses Dokument', 'work'],
  ],
  tasks: [
    ['Hilf mir, das zu durchdenken', 'chat'],
    ['Mach klare nächste Schritte daraus', 'chat'],
    ['Hilf mir, das zu erledigen', 'work'],
  ],
  brain: [
    ['Was weißt du über mich?', 'chat'],
    ['Was sollte ich dir noch über mich sagen?', 'chat'],
    ['Merk dir etwas für mich', 'work'],
  ],
  automations: [
    ['Was könnte MyAI regelmäßig für mich erledigen?', 'chat'],
    ['Jeden Montag um 8: Was steht diese Woche an?', 'work'],
    ['Beobachte eine Webseite für mich', 'work'],
  ],
};

const byId = id => document.getElementById(id);

function currentWorkspaceContext(workspace = document.body.dataset.myaiWorkspace) {
  try {
    if (workspace === 'contacts') {
      return window.myaiContacts?.activeContext?.() || null;
    }
    if (workspace === 'calendar') {
      const uid = byId('cal-body')?.dataset.myaiEventUid;
      if (uid) return { kind: 'calendar', id: uid, label: 'Gewählter Termin' };
    }
    if (workspace === 'documents') {
      const id = window.documentModule?.getCurrentDocId?.();
      if (id) {
        const title = byId('doc-title-input')?.value?.trim();
        return { kind: 'document', id: String(id), label: title ? `Dokument: ${title}` : 'Geöffnetes Dokument' };
      }
    }
    if (workspace === 'tasks') {
      return window.myaiOrganizer?.activeContext?.() || null;
    }
  } catch (_) {}
  return null;
}

function contextCopy(workspace) {
  if (workspace === 'brain') return '<strong>Wissen und Verhalten</strong><span>Frag MyAI, was es über dich weiß, oder sag, was es sich merken soll.</span>';
  if (workspace === 'automations') return '<strong>Deine Automationen</strong><span>Sag in deinen Worten, was MyAI wann für dich tun soll, zum Beispiel „Jeden Montag um 8: Was steht diese Woche an?“</span>';
  const context = currentWorkspaceContext(workspace);
  if (context) return `<strong>${escapeHtml(context.label)}</strong><span>MyAI nutzt das für deine Frage. Es wird nicht von selbst zur Erinnerung.</span>`;
  return `<strong>Nichts ausgewählt</strong><span>Öffne zuerst eine Mail, einen Kontakt, Termin, ein Dokument oder eine Aufgabe, wenn du genau danach fragen willst. Eine allgemeine Frage geht auch so.</span>`;
}

function escapeHtml(value) {
  const node = document.createElement('div');
  node.textContent = String(value || '');
  return node.innerHTML;
}

function assistantDrawer(workspace, modal) {
  let drawer = modal.querySelector(':scope > .modal-content > .myai-workspace-assistant');
  if (drawer) return drawer;
  drawer = document.createElement('aside');
  drawer.className = 'myai-workspace-assistant';
  drawer.hidden = true;
  drawer.dataset.workspace = workspace;
  drawer.innerHTML = `
    <div class="myai-workspace-assistant-head">
      <div><span class="myai-brain-eyebrow">Frage an MyAI</span><strong data-myai-assistant-heading></strong></div>
      <button type="button" data-myai-assistant-close aria-label="Schließen">×</button>
    </div>
    <div class="myai-workspace-assistant-body">
      <div class="myai-workspace-context-card" data-myai-assistant-context></div>
      <div class="myai-workspace-mode-choice" aria-label="Chat oder Erledigen wählen">
        <button type="button" class="active" data-assistant-mode="chat"><strong>Chat</strong><small>Erklären oder Ideen entwerfen</small></button>
        <button type="button" data-assistant-mode="work"><strong>Erledigen</strong><small>MyAI macht Schritte, Änderungen gibst du frei</small></button>
      </div>
      <div class="myai-workspace-suggestions"></div>
      <label class="myai-workspace-question"><span>Wobei soll MyAI helfen?</span><textarea rows="4" placeholder="Frag einfach in deinen Worten …"></textarea></label>
    </div>
    <div class="myai-workspace-assistant-footer">
      <button type="button" class="myai-provider-primary myai-workspace-continue">Im Chat weiter</button>
      <small class="myai-workspace-review-note">Deine Nachricht erscheint im Chat, damit du sie vor dem Senden prüfen kannst.</small>
    </div>`;
  modal.querySelector(':scope > .modal-content')?.appendChild(drawer);

  const modeButtons = Array.from(drawer.querySelectorAll('[data-assistant-mode]'));
  modeButtons.forEach(button => button.addEventListener('click', () => {
    modeButtons.forEach(item => item.classList.toggle('active', item === button));
  }));
  drawer.querySelector('[data-myai-assistant-close]')?.addEventListener('click', () => { drawer.hidden = true; });
  drawer.querySelector('.myai-workspace-suggestions')?.addEventListener('click', event => {
    const button = event.target.closest('[data-suggestion]');
    if (!button) return;
    drawer.querySelector('textarea').value = button.dataset.suggestion || '';
    modeButtons.forEach(item => item.classList.toggle('active', item.dataset.assistantMode === button.dataset.mode));
    drawer.querySelector('textarea').focus();
  });
  drawer.querySelector('.myai-workspace-continue')?.addEventListener('click', async () => {
    const message = drawer.querySelector('textarea')?.value?.trim();
    if (!message) {
      drawer.querySelector('textarea')?.focus();
      return;
    }
    const mode = drawer.querySelector('[data-assistant-mode].active')?.dataset.assistantMode || 'chat';
    const context = currentWorkspaceContext(drawer.dataset.workspace);
    if (context) {
      window.__myaiWorkspaceContextHandoff = { ...context, createdAt: Date.now(),
        sessionId: window.sessionModule?.getCurrentSessionId?.() || null };
      window.__myaiEnableCurrentItemContext?.();
    } else {
      window.__myaiWorkspaceContextHandoff = null;
    }
    drawer.hidden = true;
    document.querySelector('[data-myai-workspace="chat"]')?.click();
    await window.__myaiSelectMode?.(mode === 'work' ? 'work' : 'standard');
    const input = byId('message');
    if (input) {
      input.value = message;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.focus();
    }
  });
  return drawer;
}

function openAssistant(workspace, modal) {
  const drawer = assistantDrawer(workspace, modal);
  drawer.dataset.workspace = workspace;
  drawer.querySelector('[data-myai-assistant-heading]').textContent = `MyAI fragen: ${MODALS[workspace].label}`;
  drawer.querySelector('[data-myai-assistant-context]').innerHTML = contextCopy(workspace);
  drawer.querySelector('.myai-workspace-suggestions').innerHTML = (SUGGESTIONS[workspace] || [])
    .map(([label, mode]) => `<button type="button" data-suggestion="${escapeHtml(label)}" data-mode="${mode}">${escapeHtml(label)}</button>`)
    .join('');
  drawer.hidden = false;
  drawer.querySelector('textarea')?.focus();
}

// The area's own explanation ([data-myai-hint]) stays behind the small „?“ next to the title; „Verstanden“ closes it.
function mountHint(modal, title) {
  const hint = modal.querySelector('[data-myai-hint]');
  if (!hint || !title) return;
  const help = document.createElement('button');
  help.type = 'button';
  help.className = 'myai-area-help';
  help.textContent = '?';
  help.title = 'Kurz erklärt';
  help.setAttribute('aria-label', `Kurz erklärt: ${title.textContent.trim()}`);
  const show = visible => {
    hint.hidden = !visible;
    help.hidden = visible;
  };
  show(false);
  help.addEventListener('click', () => {
    show(true);
    hint.querySelector('[data-myai-hint-done]')?.focus();
  });
  hint.querySelector('[data-myai-hint-done]')?.addEventListener('click', () => show(false));
  title.after(help);
}

function areaIcon(workspace) {
  const icon = document.querySelector(`.myai-primary-nav [data-myai-workspace="${workspace}"] svg`)?.cloneNode(true);
  if (!icon) return null;
  icon.removeAttribute('class');
  icon.classList.add('myai-area-icon');
  icon.setAttribute('aria-hidden', 'true');
  return icon;
}

function decorate(workspace, config) {
  const modal = byId(config.id);
  if (!modal || modal.dataset.myaiAssistantDecorated === '1') return;
  const header = modal.querySelector(':scope > .modal-content > .modal-header');
  if (!header) return;
  modal.dataset.myaiAssistantDecorated = '1';
  header.classList.add('myai-area-head');
  const title = header.querySelector('h4');
  if (title) {
    title.classList.add('myai-area-title');
    // Every area title carries the sign of its place in the sidebar, like Kalender and Dokumente already did.
    if (!title.querySelector('svg')) {
      const icon = areaIcon(workspace);
      if (icon) title.prepend(icon);
    }
  }
  mountHint(modal, title?.parentElement === header ? title : title?.closest('.modal-header > *'));
  const back = document.createElement('button');
  back.type = 'button';
  back.className = 'myai-workspace-back';
  back.innerHTML = '<span aria-hidden="true">←</span><span>Zurück zum Chat</span>';
  back.title = 'Zurück zum Chat';
  back.addEventListener('click', () => {
    document.querySelector('.myai-primary-nav [data-myai-workspace="chat"]')?.click();
  });
  // Keep workspace actions together even when a mature header wraps its
  // close button in a controls group (Mail does this, for example).
  const close = byId(config.close);
  const controls = close?.parentElement;
  const actionHost = controls && controls !== header ? controls : header;
  // OR1: im Bereich „Chats“ ist jede Frage an MyAI einfach ein neuer Chat; dort gibt es kein „MyAI fragen“.
  if (modal.dataset.myaiSurface !== 'chats' && config.ask !== false) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'myai-workspace-assistant-trigger';
    // A phone shows the short word (where there is room), a PC the whole one.
    button.innerHTML = '<span aria-hidden="true">✦</span><span class="myai-trigger-short" aria-hidden="true">Fragen</span><span>MyAI fragen</span>';
    button.title = `MyAI fragen: ${config.label}`;
    // On a phone only the ✦ shows; screen readers and the tooltip still name it.
    button.setAttribute('aria-label', 'MyAI fragen');
    button.addEventListener('click', () => openAssistant(workspace, modal));
    actionHost.insertBefore(button, close || null);
  }
  // „Zurück zum Chat“ always last on the right, where a window has its ✕.
  actionHost.insertBefore(back, close || null);
}

function decorateAll() {
  Object.entries(MODALS).forEach(([workspace, config]) => decorate(workspace, config));
}

function init() {
  window.__myaiGetActiveWorkspaceContext = currentWorkspaceContext;
  window.__myaiOpenWorkspaceAssistant = workspace => {
    const config = MODALS[workspace];
    const modal = config ? byId(config.id) : null;
    if (modal) openAssistant(workspace, modal);
  };
  decorateAll();
  const observer = new MutationObserver(decorateAll);
  observer.observe(document.body, { childList: true, subtree: true });
  window.addEventListener('myai:workspace-changed', decorateAll);
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
else init();

export { currentWorkspaceContext };
