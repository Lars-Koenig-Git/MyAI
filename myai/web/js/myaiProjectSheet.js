// Projektblatt, Teil C „Von MyAI gepflegt“ (O1 Paket 2) im Reiter „Wissen“ der Ansicht „Projekt“: worum es geht,
// Themen, die Dateien und Chats mit je einer Zeile. MyAI hält die Zeilen im Hintergrund aktuell (myai/project_sheet.py);
// jede Zeile lässt sich ändern oder löschen, MyAI schreibt nicht darüber. „Was hat sich geändert“ zeigt MyAIs letzten
// Blick mit „Rückgängig“. Alle Texte sind fremde Daten: sie werden nur als Text eingesetzt.

import { choiceMenu, saveUrl } from './myaiDownload.js?v=20261223v51';
import { LEARN_NAME, learnChooser } from './myaiLearn.js?v=20261223v51';

const ui = () => import('./ui.js?v=20261223v51');
const MORE = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="5" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="19" cy="12" r="1.4"/></svg>';

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

async function call(url, {method = 'GET', body = null} = {}) {
  const response = await fetch(url, {
    method, cache: 'no-store', credentials: 'same-origin',
    ...(body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {}),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(typeof data.detail === 'string' ? data.detail : 'Das hat gerade nicht geklappt. Bitte noch einmal versuchen.');
  }
  return data;
}

async function tell(text) { (await ui()).showToast(text); }
async function fail(error) { (await ui()).showError(error?.message || String(error)); }

/** „vor 5 Min.“, „vor 2 Std.“, „gestern“, „am 3.12.“ */
export function ago(iso, now = Date.now()) {
  const then = Date.parse(iso || '');
  if (!Number.isFinite(then)) return '';
  const minutes = Math.max(0, Math.round((now - then) / 60000));
  if (minutes < 1) return 'gerade eben';
  if (minutes < 60) return `vor ${minutes} Min.`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `vor ${hours} Std.`;
  if (hours < 48) return 'gestern';
  const day = new Date(then);
  return `am ${day.getDate()}.${day.getMonth() + 1}.`;
}

/** Was der letzte Blick an einer Zeile änderte, in Alltagsworten. */
export function changeText(change) {
  if (!change.before) return `Neu: ${change.name} – ${change.after}`;
  if (!change.after) return `Entfernt: ${change.name} – ${change.before}`;
  return `Geändert: ${change.name} – ${change.after}`;
}

const path = (project, rest = '') => `/api/projects/${encodeURIComponent(project.id)}${rest}`;
const linePath = (project, key) => path(project, `/sheet/lines/${encodeURIComponent(key)}`);

// Der Teil C als eigener Abschnitt; lädt sich selbst und lädt nach jeder Änderung neu. onData bekommt jedes Mal die ganze
// Übersicht des Projekts (etwa für die Termine).
export function sheetPart(project, {current = () => project, onData = null} = {}) {
  const part = el('section', 'myai-pv-part myai-pv-sheet');
  part.id = 'myai-pv-sheet';
  const head = el('div', 'myai-pv-sheet-head');
  const title = el('h4', '', 'Von MyAI gepflegt');
  const more = el('button', 'myai-pv-more');
  more.type = 'button';
  more.id = 'myai-pv-sheet-more';
  more.innerHTML = MORE;
  more.setAttribute('aria-label', 'Mehr zu „Von MyAI gepflegt“');
  head.append(title, more);
  const status = el('p', 'myai-pv-status');
  status.id = 'myai-pv-sheet-status';
  status.setAttribute('role', 'status');
  // O1 Paket 5a: ohne Modell für „Automatisch lernen“ einschalten gleich hier (myaiLearn.js).
  const learn = el('div', 'myai-pv-sheet-learn');
  const body = el('div', 'myai-pv-sheet-body');
  part.append(head, status, learn, body);
  let data = null;
  let turn = 0;

  const alive = () => part.isConnected && current() === project;

  async function load() {
    const mine = ++turn;
    try {
      data = await call('/api/projects/overview', {method: 'POST', body: {project_id: project.id,
        timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || null}});
    } catch (error) {
      if (mine === turn) { status.textContent = error.message; body.replaceChildren(); }
      return;
    }
    if (mine !== turn || !part.isConnected) return;
    render();
    onData?.(data);
  }

  function render() {
    const sheet = data.sheet;
    status.textContent = sheet.busy ? 'MyAI aktualisiert gerade …'
      : sheet.updated ? `Zuletzt aktualisiert ${ago(sheet.updated)}`
      : sheet.model ? 'MyAI fasst hier zusammen, sobald es etwas Neues gibt.'
      : `${LEARN_NAME} ist aus: MyAI zeigt hier nur die Listen.`;
    if (sheet.model) learn.replaceChildren();
    else if (!learn.childElementCount) {
      const on = el('button', 'myai-project-btn is-primary myai-learn-open', 'Lernen einschalten');
      on.type = 'button';
      on.id = 'myai-pv-sheet-learn-on';
      on.addEventListener('click', () => {
        on.replaceWith(learnChooser({where: 'project', onDone: turnedOn => {
          learn.replaceChildren();
          if (turnedOn) void load(); else render();
        }}));
      });
      learn.append(on);
    }
    body.replaceChildren();
    const lines = el('div', 'myai-pv-sheet-lines');
    for (const [key, label] of [['about', 'Worum es geht'], ['topics', 'Themen']]) {
      const line = sheet[key];
      if (line.text || line.gone) lines.append(row(line, label, line.text, {plain: key === 'about'}));
    }
    for (const [key, label] of [['files', 'Dateien'], ['chats', 'Chats']]) {
      if (!sheet[key].length) continue;
      const group = el('div', 'myai-pv-sheet-group');
      group.dataset.sheetGroup = key;
      group.append(el('h5', '', label));
      const list = el('ul', 'myai-pv-sheet-list');
      for (const item of sheet[key]) list.append(row(item, item.title, item.gone ? '' : item.text, {item: true}));
      group.append(list);
      lines.append(group);
    }
    if (!lines.childElementCount) {
      body.append(el('p', 'myai-pv-none', 'Sobald es Dateien oder Chats gibt, schreibt MyAI hier, worum es geht.'));
    } else body.append(lines);
    if (sheet.changes.length) body.append(changes(sheet));
  }

  // Eine Zeile: Name und Text, dahinter ⋯ mit „Ändern“, „Löschen“ und, wo die Person etwas festlegte, „MyAI darf wieder“.
  function row(line, label, text, {plain = false, item = false} = {}) {
    const node = el(item ? 'li' : 'div', 'myai-pv-sheet-line');
    node.dataset.sheetKey = line.key;
    if (line.by === 'you') node.classList.add('is-yours');
    if (line.gone) node.classList.add('is-gone');
    const words = el('p', 'myai-pv-sheet-text');
    if (plain && text) words.textContent = text;
    else {
      words.append(el('strong', '', label));
      if (text) words.append(` – ${text}`);
    }
    if (line.by === 'you') words.append(' ', el('small', '', 'von dir'));
    if (line.gone) words.append(' ', el('small', '', 'Zeile gelöscht'));
    const menu = el('button', 'myai-pv-more');
    menu.type = 'button';
    menu.innerHTML = MORE;
    menu.setAttribute('aria-label', `Mehr zu „${label}“`);
    menu.addEventListener('click', event => {
      event.stopPropagation();
      const choices = [];
      if (!line.gone) choices.push({label: 'Ändern', run: () => edit(node, words, line, label, text)});
      if (!line.gone && (text || line.by)) choices.push({label: 'Löschen', run: () => change(line, label, {state: 'gone'})});
      if (line.by === 'you' || line.gone) choices.push({label: 'MyAI darf wieder schreiben', run: () => change(line, label, {state: 'off'})});
      choiceMenu(menu, choices, {label: `„${label}“`});
    });
    node.append(words, menu);
    return node;
  }

  function edit(node, words, line, label, text) {
    const form = el('form', 'myai-pv-sheet-edit');
    const input = el('textarea');
    input.rows = 2;
    input.maxLength = 400;
    input.value = text || '';
    input.setAttribute('aria-label', `Neue Zeile für „${label}“`);
    const save = el('button', 'myai-project-btn is-primary', 'Speichern');
    save.type = 'submit';
    const cancel = el('button', 'myai-project-btn', 'Abbrechen');
    cancel.type = 'button';
    const actions = el('div', 'myai-pv-sheet-actions');
    actions.append(save, cancel);
    form.append(input, actions);
    words.replaceWith(form);
    node.querySelector('.myai-pv-more').hidden = true;
    input.focus();
    cancel.addEventListener('click', () => render());
    input.addEventListener('keydown', event => {
      if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); form.requestSubmit(); }
      if (event.key === 'Escape') render();
    });
    form.addEventListener('submit', event => {
      event.preventDefault();
      const value = input.value.trim();
      if (!value) { input.focus(); return; }
      save.disabled = true;
      void change(line, label, {state: 'set', text: value});
    });
  }

  async function change(line, label, wanted) {
    let answer;
    try {
      answer = await call(linePath(project, line.key), {method: 'PUT', body: wanted});
    } catch (error) { await fail(error); render(); return; }
    await load();
    const said = wanted.state === 'set' ? `„${label}“ geändert. MyAI schreibt nicht darüber.`
      : wanted.state === 'gone' ? `Zeile „${label}“ gelöscht. MyAI schreibt sie nicht wieder.`
      : `MyAI schreibt die Zeile „${label}“ wieder selbst.`;
    (await ui()).showUndoToast(said, async () => {
      try {
        await call(`${linePath(project, line.key)}/back`, {method: 'POST', body: {before: answer.before}});
        if (alive()) await load();
        await tell('Wieder wie vorher.');
      } catch (error) { await fail(error); }
    });
  }

  function changes(sheet) {
    const box = el('details', 'myai-pv-sheet-changes');
    box.id = 'myai-pv-sheet-changes';
    const summary = el('summary', '', `Was hat sich geändert (${sheet.changes.length})`);
    const list = el('ul');
    for (const item of sheet.changes) list.append(el('li', '', changeText(item)));
    const undo = el('button', 'myai-project-btn', 'Rückgängig');
    undo.type = 'button';
    undo.id = 'myai-pv-sheet-undo';
    undo.addEventListener('click', async () => {
      undo.disabled = true;
      try {
        await call(path(project, '/sheet/undo'), {method: 'POST', body: {at: sheet.change_at}});
        await load();
        await tell('Die letzte Aktualisierung ist rückgängig gemacht.');
      } catch (error) { await fail(error); undo.disabled = false; }
    });
    box.append(summary, list, undo);
    return box;
  }

  async function refresh() {
    status.textContent = 'MyAI aktualisiert gerade …';
    try {
      const done = await call(path(project, '/sheet/refresh'), {method: 'POST'});
      if (alive()) await load();
      await tell(!done.model ? 'Nur die Listen sind aktuell. Mit „Lernen einschalten“ fasst MyAI hier zusammen.'
        : done.changed ? 'Das Projektblatt ist aktualisiert.' : 'Schon aktuell, nichts hat sich geändert.');
    } catch (error) {
      if (alive()) await load();
      await fail(error);
    }
  }

  more.addEventListener('click', event => {
    event.stopPropagation();
    choiceMenu(more, [
      {label: 'Jetzt aktualisieren', run: refresh},
      {label: 'Als Datei speichern', run: () => saveUrl(path(project, '/sheet.md'), '').catch(() => {})},
    ], {label: 'Von MyAI gepflegt'});
  });

  void load();
  part.reload = load;
  return part;
}
