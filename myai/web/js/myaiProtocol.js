// Protokoll (A1): what MyAI changed or prepared, newest first, with undo for local changes.
import { BY_VOICE, ANSWERS, detailQuotes } from './myaiChatConfirmations.js?v=20261223v51';
import { renderMailRightsSettings } from './myaiMailRights.js?v=20261209v6';
const API = '/api/myai/assistant/protocol';

function when(value) {
  const date = new Date(value && !/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value + 'Z' : value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString('de-DE', {dateStyle: 'short', timeStyle: 'short'});
}

export function initMyaiProtocol(panel, { fetchImpl = (...args) => fetch(...args) } = {}) {
  if (!panel) return null;
  const list = panel.querySelector('#myai-protocol-list');
  const status = panel.querySelector('#myai-protocol-status');

  async function load() {
    status.textContent = 'Lädt …';
    let entries;
    try {
      const response = await fetchImpl(API);
      if (!response.ok) throw new Error(String(response.status));
      entries = (await response.json()).entries || [];
    } catch {
      status.textContent = 'Das Protokoll konnte nicht geladen werden.';
      return;
    }
    list.replaceChildren(...entries.map(row));
    status.textContent = entries.length ? '' : 'Noch keine Änderungen durch MyAI.';
  }

  async function decide(button, path, body) {
    button.disabled = true;
    const entry = button.closest('.myai-protocol-entry').dataset.entryId;
    let message = '';
    let data = {};
    try {
      const response = await fetchImpl(`${API}/${encodeURIComponent(entry)}/${path}`, body ? {method: 'POST',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {method: 'POST'});
      data = (await response.json().catch(() => ({}))) || {};
      if (!response.ok) message = data.detail || 'Das ging nicht.';
    } catch {
      message = 'Das ging nicht.';
    }
    if (!message && data.package_changed) window.dispatchEvent(new CustomEvent('myai:extension-values', {detail: {}}));
    if (!message && data.board_changed) window.dispatchEvent(new CustomEvent('myai:board-changed'));
    await load();
    // An answer can change a right; the list above shows it at once.
    if (path === 'answer') void loadRights();
    if (!message) return;
    // The reason belongs to the entry it is about, not to the end of the list.
    const item = [...list.querySelectorAll('.myai-protocol-entry')].find(row => row.dataset.entryId === entry);
    if (!item) { status.textContent = message; return; }
    const note = document.createElement('p');
    note.className = 'myai-protocol-message';
    note.setAttribute('role', 'status');
    note.textContent = message;
    item.append(note);
  }

  function row(entry) {
    const item = document.createElement('li');
    item.className = 'myai-protocol-entry';
    item.dataset.entryId = entry.id;
    const text = document.createElement('span');
    text.className = 'myai-protocol-summary';
    text.textContent = entry.question && entry.can_answer ? `${entry.question} Jetzt: ${entry.summary}` : entry.summary;
    const meta = document.createElement('span');
    meta.className = 'myai-protocol-meta';
    // Sprachmodus E1: a spoken answer is noted next to the outcome.
    const spoken = entry.by_voice ? (['abgebrochen', 'Nein: nur lesen', 'nicht übernommen'].includes(entry.status) ? BY_VOICE.no : BY_VOICE.yes) : '';
    meta.textContent = [when(entry.at), entry.status, spoken].filter(Boolean).join(' · ');
    item.append(text, meta, ...detailQuotes(entry.details));
    // EI6: „unsicher“ says what to do next.
    if (entry.status === 'unsicher') {
      const hint = document.createElement('span');
      hint.className = 'myai-protocol-hint';
      hint.textContent = /mail/.test(entry.area || '')
        ? 'Ob die Mail angekommen ist, weiß MyAI nicht. Sieh im Ordner „Gesendet“ deines Postfachs nach, bevor du sie noch einmal sendest.'
        : /calendar/.test(entry.area || '')
          ? 'Ob die Änderung im Kalender angekommen ist, weiß MyAI nicht. Sieh im Kalender nach, bevor du es noch einmal versuchst.'
          : 'Ob das geklappt hat, weiß MyAI nicht. Sieh im Bereich nach, bevor du es noch einmal versuchst.';
      item.append(hint);
    }
    for (const [allowed, path, label] of [[entry.can_confirm, 'confirm', 'Bestätigen'], [entry.can_confirm, 'cancel', 'Abbrechen']]) {
      if (!allowed) continue;
      const button = document.createElement('button');
      button.type = 'button';
      button.className = `myai-protocol-${path}`;
      button.textContent = label;
      button.addEventListener('click', () => decide(button, path));
      item.append(button);
    }
    // U5 B: the same three answers as on the chat card.
    for (const [choice, label, className] of entry.can_answer ? ANSWERS : []) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = className;
      button.textContent = label;
      button.addEventListener('click', () => decide(button, 'answer', {choice}));
      item.append(button);
    }
    if (entry.can_undo) {
      const undo = document.createElement('button');
      undo.type = 'button';
      undo.className = 'myai-protocol-undo';
      undo.textContent = 'Rückgängig';
      undo.addEventListener('click', () => decide(undo, 'undo'));
      item.append(undo);
    }
    return item;
  }

  const rights = panel.querySelector('#myai-rights');
  const PREFS = '/api/myai/assistant/context/preferences/';
  const AREAS = [
    ['myai_allow_todos', 'Aufgaben anlegen, ändern und löschen'],
    ['myai_allow_calendar', 'Termine im lokalen Kalender anlegen, ändern und löschen'],
    ['myai_allow_documents', 'Dokumente anlegen'],
    ['myai_memory_writes', 'Erinnerungen speichern; Ändern und Löschen erst nach Klick'],
    ['myai_allow_schedules', 'Zeitpläne anlegen und löschen'],
    ['myai_allow_contacts', 'Kontakte nachschlagen und auf deinen Auftrag anlegen'],
    ['myai_web_enabled', 'Im Web suchen und Seiten lesen'],
  ];

  // U5 B: these three ask at the first change until the person answers; the choice stays changeable here.
  const ASKED = new Set(['myai_allow_todos', 'myai_allow_calendar', 'myai_allow_documents']);
  // Missing = ask, true = may change, 'read' = read only (what „Nein“ sets), false = not at all.
  const STATES = [['ask', 'Fragt beim ersten Mal', null], ['yes', 'Darf ändern', true], ['read', 'Nur lesen', 'read'],
    ['no', 'Gar nicht', false]];
  const shownState = value => STATES.find(item => item[2] === value)?.[0] || 'no';

  async function save(key, value) {
    try {
      const response = await fetchImpl(PREFS + key, {method: 'PUT', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({value})});
      return response.ok;
    } catch { return false; }
  }

  // The rows show at once, disabled until their value arrives: a slow answer for one right
  // never hides the others (rows used to appear only after every request had finished).
  function rightRow(key, label) {
    const row = document.createElement('label');
    const choice = ASKED.has(key);
    row.className = choice ? 'myai-rights-row myai-rights-choice' : 'myai-rights-row';
    row.dataset.state = 'loading';
    row.setAttribute('aria-busy', 'true');
    const text = document.createElement('span');
    text.textContent = label;
    let control;
    if (choice) {
      control = document.createElement('select');
      control.setAttribute('aria-label', label);
      for (const [value, name] of STATES) control.append(new Option(name, value));
      control.value = 'ask';
      row.append(text, control);
    } else {
      control = document.createElement('input');
      control.type = 'checkbox';
      row.append(control, text);
    }
    control.dataset.pref = key;
    control.disabled = true;
    return {row, control, choice};
  }

  async function fillRight({row, control, choice}, version) {
    const key = control.dataset.pref;
    let saved;
    let renewed = false;
    try {
      const response = await fetchImpl(PREFS + key);
      if (!response.ok) throw new Error(String(response.status));
      const data = await response.json();
      const value = data.value;
      saved = choice ? shownState(value) : value !== false;
      renewed = data.renewed === true;
    } catch {
      if (version !== rightsVersion) return;
      row.dataset.state = 'error';
      row.removeAttribute('aria-busy');
      row.title = 'Diese Einstellung konnte nicht geladen werden.';
      return;
    }
    if (version !== rightsVersion) return;
    if (choice) control.value = saved; else control.checked = saved;
    if (renewed) {
      // The card now names more than before („löschen“); what was allowed under the old wording asks again once.
      const note = document.createElement('small');
      note.className = 'myai-rights-renewed';
      note.style.display = 'block';
      note.textContent = 'Du hattest das früher erlaubt. Weil MyAI jetzt auch das Löschen nennt, fragt es einmal neu.';
      row.firstElementChild.append(note);
    }
    control.disabled = false;
    row.dataset.state = 'ready';
    row.removeAttribute('aria-busy');
    control.addEventListener('change', async () => {
      control.disabled = true;
      const wanted = choice ? STATES.find(item => item[0] === control.value)[2] : control.checked;
      if (await save(key, wanted)) { saved = choice ? control.value : control.checked; row.querySelector('.myai-rights-renewed')?.remove(); }
      else {
        if (choice) control.value = saved; else control.checked = saved;
        status.textContent = 'Die Einstellung konnte nicht gespeichert werden.';
      }
      control.disabled = false;
    });
  }

  let rightsVersion = 0;
  async function loadRights() {
    if (!rights) return;
    const version = ++rightsVersion;
    const rows = AREAS.map(([key, label]) => rightRow(key, label));
    // Mail: the same three ticks as under ⋯ → „Was darf MyAI?“ in the mail window (U5 E).
    const mail = document.createElement('div');
    mail.className = 'myai-rights-mail';
    rights.replaceChildren(...rows.map(item => item.row), mail);
    await Promise.all([...rows.map(item => fillRight(item, version)), renderMailRightsSettings(mail, fetchImpl)]);
  }

  // Load whenever the panel opens, whichever way it was opened (tab click, search, a link).
  let shown = false;
  function opened() {
    const visible = !panel.classList.contains('hidden');
    if (visible && !shown) { void loadRights(); void load(); }
    shown = visible;
  }
  new MutationObserver(opened).observe(panel, {attributes: true, attributeFilter: ['class']});
  opened();
  document.querySelectorAll('[data-settings-tab="protocol"]').forEach(button => button.addEventListener('click', () => {
    // Already open: a second click reloads; the observer covers the first opening.
    if (!shown) return;
    void loadRights();
    void load();
  }));
  return { load, loadRights };
}
