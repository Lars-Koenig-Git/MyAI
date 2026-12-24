// Projektordner im Chat (Programmieren, 10.2): die Karte zu einem Änderungsvorschlag aus myai/coding_tool.py.
// Geschrieben wird erst mit „Übernehmen“, auf dem Server (myai/coding_routes.py) und nur, wenn die Datei noch so ist wie
// beim Vorschlag; danach steht „Rückgängig“ da. Alle Texte landen nur als Text im DOM (textContent), nie als HTML.
import {CODING_API, CODING_CSS, diffLines} from './myaiCoding.js?v=20261222v2';

const FAILED = 'Das hat nicht geklappt. Bitte versuche es noch einmal.';
const OFFLINE = 'MyAI ist gerade nicht erreichbar.';
const CONFLICT = 'Es wurde nichts überschrieben. Bitte MyAI um einen neuen Vorschlag.';
const DAMAGED = 'Dieser Vorschlag ist nicht mehr vollständig. Bitte MyAI um einen neuen.';
const HIDDEN = 'Passwörter oder Schlüssel sind in der Ansicht verdeckt ([entfernt]).';

// What was answered on which card, so a chat that is opened again does not ask again ------------------------------

const ANSWERED = 'myai-coding-cards';

function answered() {
  try {
    const list = JSON.parse(globalThis.localStorage?.getItem(ANSWERED) || '[]');
    return Array.isArray(list) ? list.filter(item => typeof item?.id === 'string') : [];
  } catch {
    return [];
  }
}

function remember(id, state, undoId = null) {
  const others = answered().filter(item => item.id !== id);
  try {
    globalThis.localStorage?.setItem(ANSWERED,
      JSON.stringify([...others, ...(state ? [{id, state, undoId}] : [])].slice(-100)));
  } catch { /* without storage the card asks again after a reload */ }
}

// -----------------------------------------------------------------------------------------------------------------

function node(tag, className, text = '') {
  const element = document.createElement(tag);
  element.className = className;
  element.textContent = text;
  return element;
}

function button(key, text, onClick, kind = '') {
  const element = node('button', `coding-button${kind ? ` coding-${kind}` : ''}`, text);
  element.type = 'button';
  element.dataset.key = key;
  element.addEventListener('click', onClick);
  return element;
}

function addStyles() {
  if (!document.head || document.getElementById?.('myai-coding-styles')) return;
  const link = node('link', '');
  link.id = 'myai-coding-styles';
  link.rel = 'stylesheet';
  link.href = CODING_CSS;
  document.head.append(link);
}

function complete(proposal) {
  return Boolean(proposal) && typeof proposal === 'object'
    && ['workspace_id', 'workspace_label', 'rel_path', 'diff', 'after_sha256', 'new_content']
      .every(key => typeof proposal[key] === 'string')
    && typeof proposal.existed === 'boolean'
    && (proposal.existed ? typeof proposal.before_sha256 === 'string' : proposal.before_sha256 === null);
}

// Active requests by proposal id, so a card remounted mid-apply stays busy and receives the final state/undoId.
const IN_FLIGHT = new Map();
const LIVE_CARDS = new Map();

function notify(id, fn) {
  const subs = LIVE_CARDS.get(id);
  if (subs) for (const sub of [...subs]) sub(fn);
}

// Whether the text is still the one the proposal was made with; fail closed if crypto.subtle is unavailable.
async function intact(proposal) {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) return false;
  try {
    const hash = await subtle.digest('SHA-256', new TextEncoder().encode(proposal.new_content));
    return [...new Uint8Array(hash)].map(byte => byte.toString(16).padStart(2, '0')).join('') === proposal.after_sha256;
  } catch {
    return false;
  }
}

// Shows one ``coding_proposal`` in ``container``; returns the card, or null for something that is no whole proposal.
export function mountCodingProposal(container, {proposal, fetchImpl = (...args) => fetch(...args), onToast} = {}) {
  if (!complete(proposal)) return null;
  addStyles();
  const id = typeof proposal.proposal_id === 'string' ? proposal.proposal_id
    : [proposal.workspace_id, proposal.rel_path, proposal.before_sha256, proposal.after_sha256].join('\n');
  const isBusy = () => IN_FLIGHT.has(id);
  if (IN_FLIGHT.has(id)) {
    const active = IN_FLIGHT.get(id).card;
    container.append(active);
    return active;
  }

  const card = node('div', 'coding-card coding-preview');
  card.setAttribute('role', 'group');
  card.setAttribute('aria-label', `Änderungsvorschlag für ${proposal.rel_path}`);
  const title = node('p', 'coding-filename', proposal.rel_path);
  const place = node('p', 'coding-hint', `Projektordner: ${proposal.workspace_label}`);
  const summary = node('p', 'coding-preview-title', typeof proposal.summary === 'string' ? proposal.summary : '');
  const hidden = node('p', 'coding-hint', HIDDEN);
  hidden.hidden = proposal.redacted !== true;
  const diff = node('div', 'coding-diff');
  diff.tabIndex = 0;
  diff.setAttribute('role', 'region');
  diff.setAttribute('aria-label', 'Unterschied');
  diff.append(...diffLines(proposal.diff).map(line => node('div', `coding-line coding-line-${line.kind}`, line.text)));
  const status = node('p', 'coding-note');
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  const actions = node('div', 'coding-actions');
  card.append(title, place, summary, hidden, diff, status, actions);

  function say(text, error = false) {
    status.className = `coding-note${error ? ' coding-error' : ''}`;
    status.textContent = text;
    status.hidden = !text;
  }

  // The answered card stays as one quiet line; only an open one shows the change.
  function show(text, {open = false, error = false, buttons = []} = {}) {
    for (const part of [summary, diff]) part.hidden = !open;
    hidden.hidden = !open || proposal.redacted !== true;
    say(text, error);
    actions.replaceChildren(...buttons);
    actions.hidden = !buttons.length;
  }

  const discardButton = () => button('discard', 'Verwerfen', discard, 'quiet');
  const showOpen = () => show('', {open: true, buttons: [button('apply', 'Übernehmen', apply, 'primary'), discardButton()]});
  const showApplied = undoId => show('Übernommen.', {buttons: [button('undo', 'Rückgängig', () => undo(undoId))]});
  const showDiscarded = () => show('Verworfen, nichts gespeichert.', {buttons: [button('bring-back', 'Rückgängig', () => {
    remember(id, null);
    showOpen();
  }, 'quiet')]});

  async function post(action, body) {
    try {
      const response = await fetchImpl(
        `${CODING_API}/workspaces/${encodeURIComponent(proposal.workspace_id)}/${action}`, {
          method: 'POST', credentials: 'same-origin', cache: 'no-store',
          headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
        });
      const data = await response.json().catch(() => null);
      if (response.ok && data) return {ok: true, status: response.status, data};
      return {ok: false, status: response.status, error: typeof data?.detail === 'string' ? data.detail : FAILED};
    } catch {
      return {ok: false, status: 0, error: OFFLINE};
    }
  }

  function syncFromState() {
    const before = answered().find(item => item.id === id);
    if (before?.state === 'applied') {
      if (typeof before.undoId === 'string') showApplied(before.undoId);
      else show('Übernommen.');
    } else if (before?.state === 'undone') show('Rückgängig gemacht.');
    else if (before?.state === 'discarded') showDiscarded();
    else showOpen();
    if (isBusy()) for (const one of actions.children) one.disabled = true;
  }

  // One request at a time per proposal id, surviving remounts so a double tap cannot write twice.
  async function once(work) {
    if (isBusy()) return;
    const job = (async () => {
      notify(id, view => {
        view.say('');
        for (const one of view.actions.children) one.disabled = true;
      });
      try {
        await work();
      } finally {
        IN_FLIGHT.delete(id);
        notify(id, view => {
          for (const one of view.actions.children) one.disabled = false;
        });
      }
    })();
    IN_FLIGHT.set(id, {job, card});
    await job;
  }

  function apply() {
    return once(async () => {
      if (!await intact(proposal)) {
        notify(id, view => view.show(DAMAGED, {open: true, error: true, buttons: [view.discardButton()]}));
        return;
      }
      const result = await post('apply', {rel_path: proposal.rel_path, expected_before_sha256: proposal.before_sha256,
        expected_new_content: proposal.new_content, existed: proposal.existed});
      if (result.ok) {
        remember(id, 'applied', result.data.undo_id);
        notify(id, view => view.showApplied(result.data.undo_id));
        onToast?.(`Gespeichert: ${proposal.rel_path}`);
      } else if (result.status === 409) {
        notify(id, view => view.show(`${result.error} ${CONFLICT}`, {open: true, error: true, buttons: [view.discardButton()]}));
      } else {
        notify(id, view => view.say(result.error, true));
      }
    });
  }

  function undo(undoId) {
    return once(async () => {
      const result = await post('undo', {undo_id: undoId});
      if (result.ok) {
        remember(id, 'undone');
        notify(id, view => view.show('Rückgängig gemacht.'));
        onToast?.(`Rückgängig gemacht: ${proposal.rel_path}`);
      } else if (result.status === 404) {
        remember(id, 'applied'); // too old or already taken back: nothing left to offer
        notify(id, view => view.show(result.error, {error: true}));
      } else {
        notify(id, view => view.say(result.error, true)); // 409: the person may set the file back and try again
      }
    });
  }

  function discard() {
    if (isBusy()) return;
    remember(id, 'discarded');
    notify(id, view => view.showDiscarded());
  }

  const handle = fn => fn({say, show, showApplied, showDiscarded, discardButton, actions});
  const subs = LIVE_CARDS.get(id) || new Set();
  subs.add(handle);
  LIVE_CARDS.set(id, subs);
  syncFromState();
  container.append(card);
  return card;
}
