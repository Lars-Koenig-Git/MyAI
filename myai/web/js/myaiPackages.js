import { accessQuestion, extensions, openArea, refreshExtensions, setAccess } from './myaiExtensions.js';
import uiModule from './ui.js?v=20261223v51';
const el = id => document.getElementById(id);
const extensionsRoot = '/api/myai/extensions';
let packageLoad = 0;
let offered = [];
let messageTimer;
let fetching = false;
let busy = false; // installing, updating or removing: the rows stay as they are until it is done
// Deleted package data the server still keeps (P/extensions.py UNDO_SECONDS = 600, counted from its answer):
// package id → {token, until}. The row offers „Zurückholen“ for exactly that time, also after the message has gone.
const UNDO_KEPT_MS = 600 * 1000 - 15 * 1000;
const restorable = new Map();
let restoreTimer;
let drawn = ''; // what the rows on screen were drawn from
// What the list itself says in the status line. Anything else there answers an action of the person and stays when the
// list is drawn again, for example because the fetched list arrives only afterwards.
const LOAD_FAILED = 'Erweiterungen konnten nicht geladen werden.';
const LOADING = 'Angebote werden geladen …';
const NOTHING = 'Es gibt noch keine Erweiterungen.';
const listNote = text => !text || [LOAD_FAILED, LOADING, NOTHING].includes(text);
export async function loadPackages() {
  const list = el('myai-packages-list');
  const status = el('myai-packages-status');
  const tab = document.querySelector('[data-settings-tab="packages"]');
  if (!list || !status || !tab || busy) return;
  const request = ++packageLoad;
  if (!window._isAdmin) {
    showEntry(false);
    list.replaceChildren();
    status.textContent = '';
    return;
  }
  showEntry(true);
  try {
    const [response, stored] = await Promise.all([
      fetch('/api/myai/packages', {credentials:'same-origin', cache:'no-store'}), storedEntries(),
    ]);
    if (!response.ok) throw new Error(LOAD_FAILED);
    const data = await response.json();
    if (request !== packageLoad || busy) return;
    const items = Array.isArray(data.items) ? data.items : [];
    offered = items;
    for (const [id, kept] of restorable) if (kept.until <= Date.now()) restorable.delete(id);
    // The fetched list arrives after the page is shown. Unless it changes something, the rows stay, and with them an
    // open menu. Rows with blocked buttons are drawn again in any case.
    const from = JSON.stringify([items, stored, [...restorable.keys()]]);
    if (from === drawn && list.childElementCount && !list.querySelector('[data-package-action]:disabled')) return;
    drawn = from;
    list.replaceChildren();
    if (listNote(status.textContent)) status.textContent = '';
    // A service that another add-on brings along is named under its „Details“, not as an entry of its own.
    const main = items.filter(item => !(item.art === 'dienst' && item.genutzt_von?.length));
    for (const item of main) list.appendChild(packageRow(item, stored[item.id]?.entries || 0, stored[item.id]?.projects || 0));
    // Data of an add-on nobody offers any more stays visible, so that it can be deleted.
    const known = new Set(items.map(item => item.id));
    const left = [...new Set([...Object.keys(stored).filter(id => stored[id].entries || stored[id].projects), ...restorable.keys()])].filter(id => !known.has(id));
    for (const id of left) list.appendChild(packageRow({id, name: id, left: true, error: 'Wird nicht mehr angeboten.'},
      stored[id]?.entries || 0, stored[id]?.projects || 0));
    if (!main.length && !left.length && listNote(status.textContent)) status.textContent = fetching ? LOADING : NOTHING;
    clearTimeout(restoreTimer);
    const next = Math.min(...[...restorable.values()].map(kept => kept.until));
    if (Number.isFinite(next)) restoreTimer = setTimeout(() => void loadPackages(), Math.max(0, next - Date.now()) + 50);
  } catch (_) {
    if (request !== packageLoad || busy) return;
    status.textContent = LOAD_FAILED;
  }
}

/** Opening „Erweiterungen“ is the one occasion on which MyAI fetches the list of add-ons. */
export async function openPackages() {
  if (!window._isAdmin || fetching) return;
  fetching = true;
  let problem = '';
  const status = el('myai-packages-status');
  clearTimeout(messageTimer);
  if (status) status.textContent = '';
  try {
    await loadPackages();
    const response = await fetch('/api/myai/packages/list', {method:'POST', credentials:'same-origin'});
    if (!response.ok) throw new Error('list');
    problem = String((await response.json()).error || '');
  } catch (_) {
    problem = 'Die Liste ließ sich gerade nicht laden. Prüfe deine Internetverbindung.';
  } finally {
    fetching = false;
  }
  await loadPackages();
  if (problem && !busy && listNote(status.textContent)) status.textContent = problem;
}

// „Erweiterungen“ in the side menu (Handy: „Mehr“), only for people who may install.
function showEntry(shown) {
  const button = el('myai-nav-extensions');
  const tab = document.querySelector('[data-settings-tab="packages"]');
  if (tab) tab.hidden = !shown;
  if (!button || button.hidden === !shown) return;
  button.hidden = !shown;
  window.dispatchEvent(new Event('myai:extension-entry'));
}

/** Shows the entry once MyAI knows who is signed in; the list itself loads when the page opens. */
export function showPackageEntry() {
  if (window._isAdmin) showEntry(true);
}

// How many values and Vorhaben the signed-in person keeps for each package, also for packages that are not installed.
async function storedEntries() {
  try {
    const response = await fetch(`${extensionsRoot}/data`, {credentials:'same-origin', cache:'no-store'});
    if (!response.ok) return {};
    const data = await response.json();
    const count = value => (Number.isInteger(value) && value > 0 ? value : 0);
    return Object.fromEntries((Array.isArray(data.items) ? data.items : [])
      .map(entry => [entry.id, {entries: count(entry.entries), projects: count(entry.projects)}]));
  } catch (_) { return {}; }
}

const entriesText = count => count === 1 ? '1 gespeicherter Eintrag' : `${count.toLocaleString('de-DE')} gespeicherte Einträge`;
const clock = time => new Date(time).toLocaleTimeString('de-DE', {hour: '2-digit', minute: '2-digit'});
const keptText = (entries, projects) => [entries ? entriesText(entries) : '', projects ? `${projects.toLocaleString('de-DE')} Vorhaben` : '']
  .filter(Boolean).join(' · ');

function line(parent, text) {
  const small = document.createElement('small');
  small.textContent = text;
  parent.appendChild(small);
  return small;
}

function packageRow(item, entries, projects = 0) {
  const row = document.createElement('div');
  row.className = 'myai-package-row';
  const info = document.createElement('div');
  info.className = 'myai-package-info';
  const name = document.createElement('strong');
  name.textContent = String(item.name || item.id || 'Erweiterung');
  info.appendChild(name);
  if (item.nutzen) line(info, String(item.nutzen));
  if (item.error) line(info, String(item.error)).className = 'myai-package-error';
  // Version, what comes along, kind and who uses it are details.
  const along = (Array.isArray(item.braucht) ? item.braucht : [])
    .map(dep => dep.nutzen ? `${dep.name} (${String(dep.nutzen).replace(/\.$/, '')})` : dep.name);
  const facts = [
    along.length ? `Dabei: ${along.join(' und ')}.` : '',
    !item.error && Number.isInteger(item.version) && item.version > 0 ? `Version ${item.version} installiert` : '',
    item.art === 'dienst' ? 'Dienst, den andere Erweiterungen nutzen' : '',
    Array.isArray(item.genutzt_von) && item.genutzt_von.length ? `Genutzt von: ${item.genutzt_von.join(', ')}` : '',
  ].filter(Boolean);
  if (facts.length) {
    const details = document.createElement('details');
    details.className = 'myai-package-details';
    const summary = document.createElement('summary');
    summary.textContent = 'Details';
    details.appendChild(summary);
    for (const fact of facts) line(details, fact);
    info.appendChild(details);
  }
  const installed = Boolean(item.installed);
  if (entries || projects) {
    const stored = document.createElement('small');
    stored.dataset.packageEntries = String(entries);
    stored.dataset.packageProjects = String(projects);
    stored.textContent = installed || item.left ? keptText(entries, projects)
      : `${keptText(entries, projects)} · Beim erneuten Installieren sind sie wieder da.`;
    info.appendChild(stored);
  }
  const label = String(item.name || item.id || 'Erweiterung');
  const kept = restorable.get(item.id);
  if (kept) {
    const note = document.createElement('small');
    note.dataset.packageRestorable = '';
    note.textContent = `Daten gelöscht · bis ${clock(kept.until)} zurückholbar`;
    info.appendChild(note);
  }
  row.appendChild(info);
  // One main action per row: install, or open the package's area; checking for a new version lives in „⋯“.
  const area = installed ? extensions().find(entry => entry.id === item.id) : undefined;
  const primary = (action, text) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'myai-package-primary';
    button.dataset.packageAction = action;
    button.dataset.packageId = String(item.id || '');
    button.textContent = text;
    row.appendChild(button);
  };
  if (kept) primary('restore', 'Zurückholen');
  else if (!installed && !item.error) primary('install', 'Installieren');
  else if (item.update) primary('update', 'Aktualisieren');
  else if (area && !item.error && item.art !== 'dienst') primary('open', `${area.area.name} öffnen`);
  if (installed || entries || (kept && !installed)) {
    const menu = document.createElement('details');
    menu.className = 'myai-package-menu';
    const menuButton = document.createElement('summary');
    menuButton.dataset.packageMenu = '';
    menuButton.setAttribute('aria-label', `Aktionen für ${label}`);
    menuButton.textContent = '⋯';
    const choices = document.createElement('div');
    choices.className = 'myai-package-menu-items';
    const choice = (action, text) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.packageAction = action;
      button.dataset.packageId = String(item.id || '');
      button.textContent = text;
      return button;
    };
    if (kept && !installed && !item.error) choices.appendChild(choice('install', 'Installieren'));
    if (installed) choices.appendChild(choice('remove', 'Von diesem Gerät entfernen'));
    if (entries) {
      const erase = choice('erase', 'Daten in allen Vorhaben löschen');
      erase.dataset.packageName = label;
      erase.dataset.packageCount = String(entries);
      choices.appendChild(erase);
    }
    menu.append(menuButton, choices);
    row.appendChild(menu);
  }
  return row;
}

export function initPackageActions(modalEl) {
  modalEl.addEventListener('click', async event => {
    const button = event.target.closest('[data-package-action]');
    if (!button || !modalEl.contains(button)) return;
    const action = button.dataset.packageAction;
    const id = button.dataset.packageId;
    if (!['install', 'update', 'remove', 'erase', 'restore', 'open'].includes(action) || !id) return;
    button.closest('details')?.removeAttribute('open');
    if (action === 'open') { await openPackageArea(id); return; }
    if (action === 'erase') { await eraseEntries(modalEl, id, button.dataset); return; }
    if (action === 'restore') { await restoreEntries(modalEl, id); return; }
    const offer = offered.find(item => item.id === id);
    // One question says what it may do; after that it is installed and allowed for this person. A new version needs
    // the permission again: whoever had allowed it is asked before it is fetched, also when the old version no longer fits
    // this MyAI and is therefore not among the loaded ones.
    const allowed = action === 'install' || (action === 'update' && (extensions().find(entry => entry.id === id)?.granted ?? true));
    const asks = allowed && offer?.art === 'erweiterung';
    const verb = action === 'update' ? 'aktualisieren' : 'installieren';
    if (asks && !(await uiModule.styledConfirm(
      accessQuestion({area: {name: offer.name}, tables: offer.tabellen}),
      {title: `${offer.name} ${verb}?`, confirmText: action === 'update' ? 'Aktualisieren' : 'Installieren'},
    ))) return;
    const status = el('myai-packages-status');
    clearTimeout(messageTimer);
    for (const control of modalEl.querySelectorAll('[data-package-action]')) control.disabled = true;
    const working = {install: 'Wird installiert …', update: 'Wird aktualisiert …', remove: 'Wird entfernt …'}[action];
    if (button.classList.contains('myai-package-primary')) { button.textContent = working; button.setAttribute('aria-busy', 'true'); }
    status.textContent = working;
    let message;
    let success = false;
    busy = true;
    try {
      const response = await fetch(`/api/myai/packages/${encodeURIComponent(id)}/${action}`, {
        method:'POST', credentials:'same-origin',
      });
      let result = {};
      try { result = await response.json(); } catch (_) {}
      if (!response.ok) throw new Error(result.detail || 'Die Änderung ist fehlgeschlagen.');
      success = true;
      message = String(result.message || 'Änderung abgeschlossen.');
    } catch (error) {
      message = String(error.message || 'Die Änderung ist fehlgeschlagen.');
    }
    // The area of a freshly installed package is known first, so its row can offer „<Bereich> öffnen“ at once.
    if (success) await refreshExtensions();
    const added = asks && success ? extensions().find(entry => entry.id === id) : undefined;
    if (added && !added.granted) {
      try { await setAccess(added, true, {shown: true}); }
      catch (_) {
        message = `${added.name} ist ${action === 'update' ? 'aktualisiert' : 'installiert'}, aber noch nicht erlaubt. Öffne ${added.area.name} und wähle „Erlauben“.`;
        success = false;
      }
    }
    busy = false;
    await loadPackages();
    status.textContent = message;
    if (success) messageTimer = setTimeout(() => { status.textContent = ''; }, 4000);
  });
}

async function openPackageArea(id) {
  const settings = await import('./settings.js?v=20261223v51');
  settings.close({immediate: true});
  await openArea(id);
}

const sendData = (id, method, body) => fetch(`${extensionsRoot}/${encodeURIComponent(id)}/data${body ? '/restore' : ''}`, {
  method, credentials:'same-origin', cache:'no-store',
  ...(body ? {headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)} : {}),
});

async function failure(response, text) {
  let detail = '';
  try { detail = (await response.json()).detail; } catch (_) {}
  uiModule.showError(typeof detail === 'string' && detail ? detail : text);
}

// Deleting reaches every Vorhaben and, with the next sync, the other devices: it asks first and says what stays.
// Afterwards the row offers „Zurückholen“ as long as the server keeps the copy; the message offers „Rückgängig“.
async function eraseEntries(modalEl, id, {packageName: name = 'Erweiterung', packageCount}) {
  const count = Number(packageCount) || 0;
  const ok = await uiModule.styledConfirm(
    `Alles, was „${name}“ gespeichert hat (${entriesText(count)}), wird in allen Vorhaben gelöscht, `
    + 'auch auf deinen anderen Geräten. '
    + 'Die Vorhaben selbst mit ihren Chats, Dokumenten und Dateien bleiben, die Erweiterung auch. '
    + `Bis ${clock(Date.now() + UNDO_KEPT_MS)} kannst du die Daten hier zurückholen. Die Möglichkeit endet, wenn du diese Seite schließt oder neu lädst, MyAI neu startet oder neue Daten hinzukommen.`,
    {title: 'Daten löschen?', confirmText: 'Daten löschen', danger: true},
  );
  if (!ok) return;
  for (const control of modalEl.querySelectorAll('[data-package-action]')) control.disabled = true;
  try {
    const response = await sendData(id, 'DELETE');
    if (!response.ok) { await failure(response, 'Das Löschen hat nicht geklappt. Deine Daten bleiben unverändert.'); return; }
    const { undo, erased } = await response.json();
    window.dispatchEvent(new CustomEvent('myai:extension-values', {detail: {id}}));
    if (!undo) { uiModule.showToast('Es sind keine gespeicherten Daten da.'); return; }
    restorable.set(id, {token: undo, erased, until: Date.now() + UNDO_KEPT_MS});
    uiModule.showUndoToast(`Gespeicherte Daten von „${name}“ gelöscht.`, () => restoreEntries(modalEl, id));
  } catch (_) {
    uiModule.showError('Das Löschen hat nicht geklappt. Bitte versuche es später erneut.');
  } finally {
    await loadPackages();
  }
}

export function restoredText(restored, erased) {
  if (!Number.isInteger(restored) || restored <= 0) return 'Es konnten keine Einträge zurückgeholt werden.';
  if (restored === erased) return 'Die gespeicherten Daten sind wieder da.';
  return `${restored} von ${erased} Einträgen zurückgeholt.`;
}

async function restoreEntries(modalEl, id) {
  const kept = restorable.get(id);
  if (!kept) { uiModule.showError('Das lässt sich nicht mehr rückgängig machen.'); return; }
  for (const control of modalEl.querySelectorAll('[data-package-action]')) control.disabled = true;
  try {
    const back = await sendData(id, 'POST', {token: kept.token});
    // Brought back, or refused for good (time over, newer data): either way the offer ends.
    if (back.ok || back.status === 409 || back.status === 404) restorable.delete(id);
    if (!back.ok) await failure(back, 'Das ließ sich nicht mehr rückgängig machen.');
    else {
      const {restored} = await back.json();
      const message = restoredText(restored, kept.erased);
      if (restored > 0) uiModule.showToast(message);
      else uiModule.showError(message);
    }
    window.dispatchEvent(new CustomEvent('myai:extension-values', {detail: {id}}));
  } catch (_) {
    uiModule.showError('Das Zurückholen hat nicht geklappt. Bitte versuche es gleich noch einmal.');
  } finally {
    await loadPackages();
  }
}
