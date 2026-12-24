// Calendar accounts: connect, choose the calendars MyAI reads, CalDAV, calendar addresses, sync and the way back
// from a provider sign-in.

import { byId, providerIcon, readCalendarResponse } from './myaiConnectorShared.js?v=20261208v13';
import { calendarGuide, ICLOUD_ACCOUNT } from './myaiCalendarGuide.js?v=20261224v56';
import { stepTitle } from './myaiMailGuide.js?v=20261222v15';
import { takeoverNotes, takeoverSummary } from './myaiCalendarTakeover.js?v=20261224v56';
import { SECRET_FIELD } from './myaiSecretField.js?v=20261223v52';

let calendarRequest = 0;
export let calendarDialog = null;
// configured: MyAI has a registration; offered: and the sign-in may be shown (approved, or the device's own).
let calendarReadiness = { google: { configured: false, offered: false }, microsoft: { configured: false, offered: false } };
let calendarAccounts = [];
let calendarPlatform = 'desktop';
let selectionRequest = 0;
let calDavRequest = 0;
let addressRequest = 0;
let guideState = { guide: null, index: 0 };

function ensureCalendarDialog() {
  if (calendarDialog?.isConnected) return calendarDialog;
  calendarDialog = document.createElement('div');
  calendarDialog.id = 'myai-calendar-connector';
  calendarDialog.className = 'modal myai-connector-modal hidden';
  calendarDialog.setAttribute('aria-hidden', 'true');
  calendarDialog.innerHTML = `
    <div class="modal-content myai-connector-dialog" role="dialog" aria-modal="true" aria-labelledby="myai-calendar-connector-title">
      <div class="modal-header myai-connector-header">
        <h4 id="myai-calendar-connector-title">Kalenderkonten</h4>
        <button type="button" class="close-btn" data-myai-calendar-close aria-label="Schließen">✕</button>
      </div>
      <div class="modal-body myai-connector-body">
        <section class="myai-calendar-accounts" data-myai-calendar-accounts hidden>
          <div class="myai-calendar-accounts-heading">
            <span><strong>Verbundene Konten</strong><small>Ausgewählte Kalender werden gelesen.</small></span>
            <button type="button" data-calendar-action="sync">Jetzt aktualisieren</button>
          </div>
          <div class="myai-calendar-account-list" data-myai-calendar-account-list></div>
        </section>
        <form class="myai-calendar-accounts myai-caldav-form" data-myai-calendar-caldav hidden>
          <p class="myai-mail-steps-hint" data-caldav-hint hidden></p>
          <label>Serveradresse<input name="url" type="url" placeholder="https://…" required maxlength="1024"></label>
          <label>Benutzername<input name="username" type="text" autocomplete="off" required maxlength="1024"></label>
          <label>App-Passwort<input name="password" required maxlength="1024" ${SECRET_FIELD}></label>
          <div>
            <button type="submit" class="myai-calendar-account-action">Verbinden</button>
            <button type="button" class="myai-calendar-account-action" data-calendar-action="close-caldav">Abbrechen</button>
            <button type="button" class="myai-calendar-account-action" data-calendar-action="own-address">Stattdessen eine Kalender-Adresse einfügen</button>
          </div>
        </form>
        <form class="myai-mail-ask" data-myai-calendar-steps hidden>
          <div class="myai-mail-steps-top"><button type="button" class="myai-provider-secondary" data-cal-steps-back>Zurück</button>
            <span data-cal-steps-name></span></div>
          <h3 tabindex="-1" data-cal-steps-title></h3>
          <label data-cal-steps-address hidden><span></span> <input name="address" maxlength="2048" ${SECRET_FIELD}></label>
          <div class="myai-mail-steps-buttons"><a target="_blank" rel="noopener noreferrer" data-cal-steps-link></a>
            <button type="submit" data-cal-steps-next></button></div>
          <p class="myai-mail-steps-hint" data-cal-steps-hint></p>
        </form>
        <form class="myai-calendar-accounts" data-myai-calendar-selection hidden>
          <fieldset class="myai-calendar-account-list">
            <legend>Kalender auswählen</legend>
            <div data-myai-calendar-options></div>
          </fieldset>
          <button type="submit" class="myai-calendar-account-action">Auswahl speichern</button>
          <button type="button" class="myai-calendar-account-action" data-calendar-action="close-selection">Abbrechen</button>
        </form>
        <div class="myai-connector-section-label" data-myai-calendar-add-label>Konto verbinden</div>
        <div class="myai-connector-grid">
          <button type="button" class="myai-connector-card" data-calendar-provider="google">
            ${providerIcon('google')}<span><strong>Google Kalender</strong><small>Google-Konto und Google Workspace</small></span><span class="myai-connector-arrow">→</span>
          </button>
          <button type="button" class="myai-connector-card" data-calendar-provider="microsoft">
            ${providerIcon('microsoft')}<span><strong>Microsoft Kalender</strong><small>Outlook.com und Microsoft 365</small></span><span class="myai-connector-arrow">→</span>
          </button>
          <button type="button" class="myai-connector-card" data-calendar-provider="icloud">
            <span class="myai-connector-mark" data-provider="other">i</span><span><strong>iCloud Kalender</strong><small>Apple-Konto</small></span><span class="myai-connector-arrow">→</span>
          </button>
          <button type="button" class="myai-connector-card" data-calendar-provider="caldav">
            <span class="myai-connector-mark" data-provider="other">C</span><span><strong>Andere Kalender</strong><small>z. B. Nextcloud, Posteo, GMX</small></span><span class="myai-connector-arrow">→</span>
          </button>
        </div>
        <div class="myai-connector-status" id="myai-calendar-connector-status" aria-live="polite"></div>
      </div>
    </div>`;
  document.body.appendChild(calendarDialog);
  calendarDialog.querySelector('[data-myai-calendar-close]')?.addEventListener('click', closeCalendarDialog);
  calendarDialog.querySelector('[data-myai-calendar-selection]').addEventListener('submit', saveCalendarSelection);
  calendarDialog.querySelector('[data-myai-calendar-caldav]').addEventListener('submit', saveCalDavAccount);
  const steps = calendarDialog.querySelector('[data-myai-calendar-steps]');
  steps.addEventListener('submit', submitCalendarStep);
  steps.querySelector('[data-cal-steps-back]').addEventListener('click', backCalendarStep);
  steps.querySelector('[data-cal-steps-link]').addEventListener('click', () => markCalendarMainButton(steps, true));
  calendarDialog.addEventListener('click', event => {
    if (event.target === calendarDialog) closeCalendarDialog();
    const action = event.target.closest('[data-calendar-action]');
    if (action) {
      const kind = action.dataset.calendarAction;
      if (kind === 'sync') syncCalendarAccounts();
      if (kind === 'disconnect') disconnectCalendarAccount(action.dataset.accountId, action.dataset.accountLabel);
      if (kind === 'takeover') takeOverCalendar(action.dataset.accountId, action.dataset.accountLabel);
      if (kind === 'select') chooseCalendarSelection(action.dataset.accountId);
      if (kind === 'close-selection') closeCalendarSelection();
      if (kind === 'close-caldav') closeCalDavForm();
      if (kind === 'own-address') {
        const way = calendarDialog.querySelector('[data-myai-calendar-caldav]').dataset.way || 'other';
        closeCalDavForm();
        openCalendarSteps(way);
      }
      return;
    }
    const button = event.target.closest('[data-calendar-provider]');
    if (button && !button.disabled) connectCalendarProvider(button.dataset.calendarProvider);
  });
  return calendarDialog;
}

function calendarProviderName(provider) {
  if (provider === 'microsoft') return 'Microsoft Kalender';
  if (provider === 'google') return 'Google Kalender';
  if (provider === 'ics') return 'Kalender-Adresse';
  return 'Kalender-Konto';
}

function calendarSyncLabel(account) {
  if (account.last_sync_error) return String(account.last_sync_error).slice(0, 140);
  if (account.selectable && !account.enabled) return 'Kalender auswählen';
  if (!account.last_synced_at) return account.provider === 'caldav' ? 'Älteres Kalender-Konto' : 'Wird geladen';
  const value = String(account.last_synced_at);
  const parsed = new Date(/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`);
  if (Number.isNaN(parsed.getTime())) return 'Aktualisiert';
  return `Aktualisiert ${new Intl.DateTimeFormat('de', { dateStyle: 'medium', timeStyle: 'short' }).format(parsed)}`;
}

function renderCalendarConnectorAccounts(accounts) {
  calendarAccounts = Array.isArray(accounts) ? accounts : [];
  if (!calendarDialog?.isConnected) return;
  const section = calendarDialog.querySelector('[data-myai-calendar-accounts]');
  const list = calendarDialog.querySelector('[data-myai-calendar-account-list]');
  const addLabel = calendarDialog.querySelector('[data-myai-calendar-add-label]');
  if (!section || !list) return;
  section.hidden = calendarAccounts.length === 0;
  addLabel?.toggleAttribute('hidden', calendarAccounts.length === 0);
  list.replaceChildren();
  for (const account of calendarAccounts) {
    const provider = ['google', 'microsoft', 'caldav', 'ics'].includes(account.provider) ? account.provider : 'caldav';
    const other = provider === 'caldav' || provider === 'ics';
    const legacyCalDav = provider === 'caldav' && !account.selectable;
    const row = document.createElement('div');
    row.className = 'myai-calendar-account';
    row.dataset.syncState = account.last_sync_error ? 'error' : 'ready';
    row.innerHTML = `
      ${other ? `<span class="myai-connector-mark" data-provider="other">${provider === 'ics' ? 'K' : 'C'}</span>` : providerIcon(provider)}
      <span class="myai-calendar-account-copy"><strong></strong><small></small><em></em></span>
      <span data-calendar-buttons>${legacyCalDav ? '' : '<button type="button" class="myai-calendar-account-action" data-calendar-action="disconnect"></button>'}</span>`;
    const identity = provider === 'ics'
      ? (account.display_name || account.label || calendarProviderName(provider))
      : account.account_email || account.display_name || account.label || calendarProviderName(provider);
    row.querySelector('strong').textContent = identity;
    // A calendar address shows only its end („…/basic.ics“); the address itself never leaves the device.
    row.querySelector('small').textContent = provider === 'ics'
      ? `Kalender-Adresse · nur lesen · ${account.account_email || '…'}`
      : provider === 'caldav' && account.selectable
        ? `Kalender-Konto · ${account.label || ''}` : calendarProviderName(provider);
    row.querySelector('em').textContent = calendarSyncLabel(account);
    const action = row.querySelector('[data-calendar-action]');
    if (action) {
      action.textContent = 'Trennen';
      action.dataset.accountId = account.id || '';
      action.dataset.accountLabel = identity;
    }
    if (account.takeover) {
      const take = document.createElement('button');
      take.type = 'button';
      take.className = 'myai-calendar-account-action';
      take.dataset.calendarAction = 'takeover';
      take.dataset.accountId = account.id;
      take.dataset.accountLabel = identity;
      take.textContent = 'Ganz in MyAI übernehmen';
      row.querySelector('[data-calendar-buttons]').prepend(take);
    }
    if (account.selectable) {
      const choose = document.createElement('button');
      choose.type = 'button';
      choose.className = 'myai-calendar-account-action';
      choose.dataset.calendarAction = 'select';
      choose.dataset.accountId = account.id;
      choose.textContent = 'Kalender auswählen';
      row.querySelector('[data-calendar-buttons]').prepend(choose);
    }
    list.appendChild(row);
  }
}

function setCalendarConnectorStatus(message, kind = '') {
  const status = byId('myai-calendar-connector-status');
  if (!status) return;
  status.textContent = message || '';
  status.dataset.kind = kind;
}

export async function openCalendarDialog() {
  const dialog = ensureCalendarDialog();
  setCalendarConnectorStatus('');
  renderCalendarConnectorAccounts(calendarAccounts);
  for (const button of dialog.querySelectorAll('[data-calendar-provider]')) {
    button.disabled = true;
    button.lastElementChild.textContent = 'Wird geprüft …';
  }
  closeCalendarSteps();
  dialog.classList.remove('hidden');
  dialog.setAttribute('aria-hidden', 'false');
  document.body.classList.add('myai-connector-open');
  await refreshCalendarWorkspace();
  if (dialog.classList.contains('hidden') || dialog.contains(document.activeElement)) return;
  const firstControl = calendarAccounts.length
    ? dialog.querySelector('[data-calendar-action="sync"]')
    : dialog.querySelector('[data-calendar-provider]:enabled');
  (firstControl || dialog.querySelector('[data-myai-calendar-close]'))?.focus();
}

export function closeCalendarDialog() {
  if (!calendarDialog) return;
  closeCalendarSelection();
  closeCalDavForm();
  closeCalendarSteps();
  calendarDialog.classList.add('hidden');
  calendarDialog.setAttribute('aria-hidden', 'true');
  document.body.classList.remove('myai-connector-open');
}

function closeCalendarSelection() {
  selectionRequest += 1;
  const form = calendarDialog?.querySelector('[data-myai-calendar-selection]');
  if (form) form.hidden = true;
}

async function chooseCalendarSelection(accountId, { suggestSingle = false } = {}) {
  closeCalDavForm();
  closeCalendarSteps();
  const form = calendarDialog.querySelector('[data-myai-calendar-selection]');
  const options = form.querySelector('[data-myai-calendar-options]');
  const submit = form.querySelector('[type="submit"]');
  const seq = ++selectionRequest;
  form.hidden = false;
  form.dataset.accountId = accountId;
  submit.disabled = true;
  options.replaceChildren();
  setCalendarConnectorStatus('Kalender werden geladen …', 'loading');
  try {
    const data = await readCalendarResponse(await fetch(
      `/api/myai/calendar/connectors/${encodeURIComponent(accountId)}/selection`, { credentials: 'same-origin' },
    ));
    if (seq !== selectionRequest) return;
    const calendars = Array.isArray(data.calendars) ? data.calendars : [];
    for (const calendar of calendars) {
      const label = document.createElement('label');
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.name = 'calendar';
      checkbox.value = calendar.id;
      checkbox.checked = calendar.selected || (suggestSingle && calendars.length === 1);
      label.append(checkbox, document.createTextNode(calendar.name));
      options.appendChild(label);
    }
    if (calendars.length === 0) options.textContent = 'Dieses Konto hat keine verfügbaren Kalender.';
    submit.disabled = false;
    setCalendarConnectorStatus('');
    form.scrollIntoView({ block: 'nearest' });
    form.querySelector('input')?.focus();
  } catch (error) {
    if (seq === selectionRequest) setCalendarConnectorStatus(error.message, 'error');
  }
}

async function saveCalendarSelection(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const seq = selectionRequest;
  const submit = form.querySelector('[type="submit"]');
  if (submit.disabled) return;
  submit.disabled = true;
  const ids = new FormData(form).getAll('calendar');
  setCalendarConnectorStatus('Auswahl wird gespeichert …', 'loading');
  try {
    const data = await readCalendarResponse(await fetch(
      `/api/myai/calendar/connectors/${encodeURIComponent(form.dataset.accountId)}/selection`, {
        method: 'PUT', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({calendar_ids: ids}),
      },
    ));
    window.dispatchEvent(new CustomEvent('myai:calendar-synced'));
    if (seq === selectionRequest) {
      closeCalendarSelection();
      const message = data.ok
        ? (ids.length ? 'Ausgewählte Kalender wurden aktualisiert.' : 'Alle Kalender dieses Kontos wurden abgewählt.')
        : `Auswahl gespeichert. ${data.error || 'Der Abruf wird beim nächsten Aktualisieren erneut versucht.'}`;
      setCalendarConnectorStatus(message, data.ok ? 'success' : 'error');
    }
    await refreshCalendarWorkspace();
  } catch (error) {
    if (seq === selectionRequest) setCalendarConnectorStatus(error.message, 'error');
  } finally {
    if (seq === selectionRequest) submit.disabled = false;
  }
}

async function connectCalendarProvider(provider) {
  // Google and Microsoft: the sign-in where it is offered or where this account is connected already (it signs in
  // again); else the steps to the calendar address.
  const connected = calendarAccounts.some(account => account.provider === provider);
  if (provider === 'icloud' && !calendarReadiness?.caldav?.configured) {
    openCalendarSteps('icloud');  // without the app-password way only the public link is left
    return;
  }
  if (provider === 'icloud' || provider === 'caldav') {
    openCalDavForm(provider === 'icloud' ? ICLOUD_ACCOUNT : null);
    return;
  }
  if (['google', 'microsoft'].includes(provider) && !connected && !calendarReadiness?.[provider]?.offered) {
    openCalendarSteps(provider);
    return;
  }
  setCalendarConnectorStatus(`Anmeldung bei ${provider === 'microsoft' ? 'Microsoft' : 'Google'} wird geöffnet …`, 'loading');
  if (calendarPlatform === 'android') {
    window.location.assign(`/myai/android/calendar-${provider}`);
    return;
  }
  window.location.assign(`/api/myai/calendar/oauth/${provider}/authorize`);
}

// The form for a calendar account with a server address and an app password; `preset` fills in a provider's way (iCloud).
function openCalDavForm(preset) {
  if (!calendarReadiness?.caldav?.configured) {
    setCalendarConnectorStatus('Andere Kalender sind in dieser Installation noch nicht verfügbar.', 'error');
    return;
  }
  closeCalendarSelection();
  closeCalendarSteps();
  const form = calendarDialog.querySelector('[data-myai-calendar-caldav]');
  form.reset();
  form.dataset.way = preset ? 'icloud' : 'other';
  form.elements.url.value = preset?.url || '';
  const hint = form.querySelector('[data-caldav-hint]');
  hint.textContent = preset?.hint || '';
  hint.hidden = !preset;
  form.querySelector('[data-calendar-action="own-address"]').textContent = preset
    ? 'Stattdessen den öffentlichen Link einfügen' : 'Stattdessen eine Kalender-Adresse einfügen';
  form.hidden = false;
  form.scrollIntoView({ block: 'nearest' });
  (preset ? form.elements.username : form.elements.url).focus();
  setCalendarConnectorStatus('');
}

function closeCalDavForm() {
  calDavRequest += 1;
  const form = calendarDialog?.querySelector('[data-myai-calendar-caldav]');
  if (!form) return;
  form.reset();
  form.hidden = true;
  form.querySelector('[type="submit"]').disabled = false;
}

async function saveCalDavAccount(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const submit = form.querySelector('[type="submit"]');
  if (submit.disabled) return;
  submit.disabled = true;
  const seq = ++calDavRequest;
  const body = JSON.stringify(Object.fromEntries(new FormData(form)));
  form.elements.password.value = '';
  setCalendarConnectorStatus('Verbindung wird geprüft …', 'loading');
  try {
    const data = await readCalendarResponse(await fetch('/api/myai/calendar/connectors/caldav', {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body,
    }));
    if (seq !== calDavRequest) return;
    await chooseCalendarSelection(data.account_id, { suggestSingle: true });
    await refreshCalendarWorkspace();
  } catch (error) {
    if (seq === calDavRequest) setCalendarConnectorStatus(error.message, 'error');
  } finally {
    if (seq === calDavRequest) submit.disabled = false;
  }
}

// ── The steps to a calendar address (myaiCalendarGuide.js) ──
const stepsForm = () => calendarDialog.querySelector('[data-myai-calendar-steps]');

function markCalendarMainButton(form, next) {
  const link = form.querySelector('[data-cal-steps-link]'), button = form.querySelector('[data-cal-steps-next]');
  link.className = next ? 'myai-provider-secondary' : 'myai-provider-primary';
  button.className = next ? 'myai-provider-primary' : 'myai-provider-secondary';
}

function openCalendarSteps(provider) {
  closeCalendarSelection();
  closeCalDavForm();
  const form = stepsForm();
  form.reset();
  guideState = { guide: calendarGuide(provider), index: 0 };
  form.querySelector('[data-cal-steps-name]').textContent = guideState.guide.name;
  form.hidden = false;
  calendarDialog.dataset.stepsOpen = '1';  // the steps are the one thing to do: the other ways wait behind „Zurück“
  setCalendarConnectorStatus('');
  showCalendarStep(0);
  form.scrollIntoView({ block: 'nearest' });
}

function showCalendarStep(index) {
  const form = stepsForm();
  const { guide } = guideState;
  const step = guide.steps[guideState.index = index];
  const title = form.querySelector('[data-cal-steps-title]');
  title.textContent = stepTitle(guide, index);
  const link = form.querySelector('[data-cal-steps-link]');
  link.hidden = !step.link;
  link.textContent = step.link?.label || '';
  if (step.link) link.href = step.link.href;
  else link.removeAttribute('href');
  form.querySelector('[data-cal-steps-next]').textContent = step.address ? 'Verbinden' : 'Weiter';
  markCalendarMainButton(form, !step.link);
  const field = form.querySelector('[data-cal-steps-address]');
  field.hidden = !step.address;
  field.querySelector('span').textContent = step.address || '';
  const hint = form.querySelector('[data-cal-steps-hint]');
  hint.textContent = step.hint || '';
  hint.hidden = !step.hint;
  (step.address ? form.elements.address : title).focus({ preventScroll: true });
}

function backCalendarStep() {
  setCalendarConnectorStatus('');
  if (guideState.index) showCalendarStep(guideState.index - 1);
  else closeCalendarSteps();
}

function closeCalendarSteps() {
  addressRequest += 1;
  const form = calendarDialog?.querySelector('[data-myai-calendar-steps]');
  if (!form) return;
  delete calendarDialog.dataset.stepsOpen;
  form.reset();  // a typed address does not stay behind
  form.hidden = true;
  form.querySelector('[data-cal-steps-next]').disabled = false;
}

function submitCalendarStep(event) {
  event.preventDefault();
  const step = guideState.guide.steps[guideState.index];
  if (step.address) void saveCalendarAddress(event.currentTarget);
  else {
    setCalendarConnectorStatus('');
    showCalendarStep(guideState.index + 1);
  }
}

async function saveCalendarAddress(form) {
  const submit = form.querySelector('[data-cal-steps-next]');
  const address = form.elements.address.value.trim();
  if (submit.disabled) return;
  if (!address) {
    setCalendarConnectorStatus('Hier fehlt noch die Kalender-Adresse.', 'error');
    form.elements.address.focus();
    return;
  }
  submit.disabled = true;
  const seq = ++addressRequest;
  form.elements.address.value = '';
  setCalendarConnectorStatus('Kalender wird geladen …', 'loading');
  try {
    const data = await readCalendarResponse(await fetch('/api/myai/calendar/connectors/ics', {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: address }),
    }));
    if (seq !== addressRequest) return;
    closeCalendarSteps();
    const skipped = Number(data?.skipped || 0);
    const left = skipped === 1 ? ' Ein Termin konnte nicht gelesen werden.' : skipped ? ` ${skipped} Termine konnten nicht gelesen werden.` : '';
    setCalendarConnectorStatus(`Kalender verbunden. Er wird etwa alle 15 Minuten neu geladen.${left}`, skipped ? 'error' : 'success');
    window.dispatchEvent(new CustomEvent('myai:calendar-synced'));
    await refreshCalendarWorkspace();
  } catch (error) {
    if (seq === addressRequest) {
      form.elements.address.value = address;
      setCalendarConnectorStatus(error.message, 'error');
    }
  } finally {
    if (seq === addressRequest) submit.disabled = false;
  }
}

function calendarSyncSummary(data) {
  const caldavEvents = Number(data?.caldav?.events || 0);
  const imported = Number(data?.imported || 0);
  const updated = Number(data?.updated || 0);
  const deleted = Number(data?.deleted || 0);
  const changes = [];
  if (imported) changes.push(`${imported} hinzugefügt`);
  if (updated) changes.push(`${updated} aktualisiert`);
  if (caldavEvents && !imported && !updated) changes.push(`${caldavEvents} aktualisiert`);
  if (deleted) changes.push(`${deleted} entfernt`);
  return changes.length ? changes.join(', ') : 'Kalender sind aktuell.';
}

function calendarSyncErrors(data) {
  const errors = [...(Array.isArray(data?.caldav?.errors) ? data.caldav.errors : [])]
    .filter(message => !String(message).toLowerCase().includes('caldav is not configured'));
  for (const account of (data?.cloud?.accounts || [])) {
    if (!account?.ok && account?.error) errors.push(account.error);
  }
  return errors;
}

async function syncCalendarAccounts() {
  const dialog = ensureCalendarDialog();
  const buttons = dialog.querySelectorAll('[data-calendar-action="sync"]');
  buttons.forEach(button => { button.disabled = true; });
  setCalendarConnectorStatus('Kalender werden aktualisiert …', 'loading');
  try {
    const response = await fetch('/api/calendar/sync', { method: 'POST', credentials: 'same-origin' });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || data.error || `HTTP ${response.status}`);
    const errors = calendarSyncErrors(data);
    setCalendarConnectorStatus(errors.length ? errors[0] : calendarSyncSummary(data), errors.length ? 'error' : 'success');
    window.dispatchEvent(new CustomEvent('myai:calendar-synced', { detail: data }));
    await refreshCalendarWorkspace();
  } catch (error) {
    setCalendarConnectorStatus(`Kalenderabruf fehlgeschlagen. ${error.message || error}`, 'error');
  } finally {
    buttons.forEach(button => { button.disabled = false; });
  }
}

// „Ganz in MyAI übernehmen“: copy everything, say what arrived, then offer to end the connection.
async function takeOverCalendar(accountId, accountLabel, untitled = false) {
  const buttons = calendarDialog.querySelectorAll('[data-calendar-action="takeover"], [data-calendar-action="disconnect"]');
  buttons.forEach(button => { button.disabled = true; });
  setCalendarConnectorStatus('Alle Termine werden übernommen. Das kann einen Moment dauern …', 'loading');
  try {
    const data = await readCalendarResponse(await fetch(`/api/myai/calendar/connectors/${encodeURIComponent(accountId)}/takeover`, {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ zone: Intl.DateTimeFormat().resolvedOptions().timeZone || '', untitled }),
    }));
    if (data.untitled) {
      setCalendarConnectorStatus('Noch nichts übernommen: Die Titel der Termine fehlen.', 'error');
      const anyway = await window.styledConfirm(
        'Der Anbieter schickt keine Titel mit, überall steht nur „Beschäftigt“.\n\nVeröffentliche den Kalender dort noch einmal und wähle '
          + '„Kann alle Details anzeigen“. Trenne ihn dann hier, verbinde ihn mit der neuen Adresse und übernimm ihn.',
        { title: 'Titel fehlen', confirmText: 'Ohne Titel', cancelText: 'Abbrechen' },
      );
      if (anyway) await takeOverCalendar(accountId, accountLabel, true);
      return;
    }
    const calendars = data.calendars || [];
    const notes = calendars.flatMap(takeoverNotes);
    const done = takeoverSummary(calendars);
    const arrived = calendars.some(item => Number(item.imported || 0) + Number(item.skipped || 0));
    setCalendarConnectorStatus([done, ...notes].join(' '), notes.length ? 'error' : 'success');
    window.dispatchEvent(new CustomEvent('myai:calendar-synced', { detail: data }));
    if (!arrived) return;
    const end = await window.styledConfirm(
      [done, ...notes, `Sie gehören jetzt dir und bleiben. Solange „${accountLabel}“ verbunden ist, siehst du sie doppelt. `
        + 'Beim Trennen bleibt beim Anbieter alles, wie es ist.'].join('\n\n'),
      { title: notes.length ? 'Fast alles übernommen' : 'Termine übernommen', confirmText: 'Jetzt trennen', cancelText: 'Noch behalten' },
    );
    if (end) await disconnectCalendarAccount(accountId, accountLabel, { asked: true });
    else await refreshCalendarWorkspace();
  } catch (error) {
    setCalendarConnectorStatus(error.message, 'error');
  } finally {
    buttons.forEach(button => { button.disabled = false; });
  }
}

async function disconnectCalendarAccount(accountId, accountLabel, { asked = false } = {}) {
  if (!accountId) return;
  const question = `${accountLabel || 'Kalenderkonto'} trennen? MyAI entfernt die lokalen Kopien. Beim Anbieter bleiben die Termine erhalten.`;
  const confirmed = asked || await window.styledConfirm(question, { confirmText: 'Trennen', danger: true });
  if (!confirmed) return;
  setCalendarConnectorStatus('Kalenderkonto wird getrennt …', 'loading');
  try {
    const response = await fetch(`/api/myai/calendar/connectors/${encodeURIComponent(accountId)}`, {
      method: 'DELETE', credentials: 'same-origin',
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || data.error || `HTTP ${response.status}`);
    closeCalendarSelection();
    setCalendarConnectorStatus('Kalenderkonto getrennt.', 'success');
    window.dispatchEvent(new CustomEvent('myai:calendar-synced', { detail: { disconnected: true } }));
    await refreshCalendarWorkspace();
  } catch (error) {
    setCalendarConnectorStatus(`Das Konto konnte nicht getrennt werden. ${error.message || error}`, 'error');
  }
}

function decorateCalendarWorkspace(modal, accounts) {
  const headerActions = modal.querySelector('.modal-header');
  if (headerActions && !headerActions.querySelector('[data-myai-add-calendar]')) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'memory-toolbar-btn myai-calendar-add-account';
    button.dataset.myaiAddCalendar = '1';
    button.innerHTML = '<span aria-hidden="true">＋</span><span>Kalenderkonten</span>';
    button.title = 'Kalenderkonten verbinden und verwalten';
    // On a phone only the ＋ shows; screen readers and the tooltip still name it.
    button.setAttribute('aria-label', 'Kalenderkonten');
    button.addEventListener('click', openCalendarDialog);
    headerActions.insertBefore(button, byId('cal-close'));
  }
  let banner = modal.querySelector('.myai-calendar-onboarding');
  if (accounts.length) {
    banner?.remove();
    return;
  }
  if (!banner) {
    banner = document.createElement('section');
    banner.className = 'myai-calendar-onboarding';
    banner.innerHTML = `
      <div><strong>Externe Kalender anzeigen</strong><span>Google, Microsoft und andere Kalender, z. B. iCloud oder Nextcloud.</span></div>
      <button type="button" data-myai-add-calendar>Konto verbinden</button>`;
    banner.querySelector('[data-myai-add-calendar]')?.addEventListener('click', openCalendarDialog);
    // The calendar body sits in a row with the small month on wide screens.
    const before = byId('cal-body')?.closest('.cal-layout') || byId('cal-body');
    modal.querySelector('.modal-content')?.insertBefore(banner, before);
  }
}

// Der Kalender ist zu sehen: als ganze Ansicht, als Reiter oder als Fenster neben dem Chat.
function calendarShown() {
  const data = document.body.dataset;
  return data.myaiWorkspace === 'calendar' || data.myaiEmbedded === 'calendar' || (data.myaiPane || '').split(' ').includes('calendar');
}

export async function refreshCalendarWorkspace() {
  const seq = ++calendarRequest;
  let modal = byId('calendar-modal');
  const dialogOpen = calendarDialog && !calendarDialog.classList.contains('hidden');
  for (let attempt = 0; !modal && !dialogOpen && attempt < 30; attempt += 1) {
    await new Promise(resolve => window.setTimeout(resolve, 20));
    modal = byId('calendar-modal');
  }
  if (!dialogOpen && (!modal || !calendarShown())) return;
  try {
    const response = await fetch('/api/myai/calendar/connectors', { credentials: 'same-origin' });
    if (seq !== calendarRequest) return;
    if (!response.ok) throw new Error('Kalenderkonten konnten nicht geladen werden.');
    const data = await response.json();
    calendarReadiness = data.readiness || calendarReadiness;
    calendarPlatform = data.platform || calendarPlatform;
    calendarAccounts = Array.isArray(data.accounts) ? data.accounts : [];
    renderCalendarConnectorAccounts(calendarAccounts);
    if (calendarDialog?.isConnected) {
      for (const button of calendarDialog.querySelectorAll('[data-calendar-provider]')) {
        // Google, Microsoft and iCloud always have a way: the sign-in, or the calendar address.
        const kind = button.dataset.calendarProvider;
        button.disabled = kind === 'caldav' && !calendarReadiness?.caldav?.configured
          || (kind === 'icloud' || kind === 'google' || kind === 'microsoft') && !calendarReadiness?.ics?.configured;
        button.lastElementChild.textContent = button.disabled ? 'Auf diesem Gerät nicht verfügbar' : 'Verbinden';
      }
    }
    if (modal && calendarShown()) decorateCalendarWorkspace(modal, calendarAccounts);
  } catch (_) {
    if (dialogOpen && seq === calendarRequest) {
      for (const button of calendarDialog.querySelectorAll('[data-calendar-provider]')) {
        button.disabled = true;
        button.lastElementChild.textContent = 'Verfügbarkeit unbekannt';
      }
      setCalendarConnectorStatus('Kalenderkonten konnten nicht geladen werden.', 'error');
    }
  }
}

export async function handleCalendarOauthRedirect(openCalendar) {
  const params = new URLSearchParams(window.location.search);
  if (!params.has('calendar_oauth_success') && !params.has('calendar_oauth_error')) return;
  const success = params.has('calendar_oauth_success');
  const account = params.get('calendar_oauth_account');
  const error = params.get('calendar_oauth_error') || '';
  ['calendar_oauth_success', 'calendar_oauth_error', 'calendar_oauth_provider', 'calendar_oauth_account', 'myai_workspace'].forEach(key => params.delete(key));
  window.history.replaceState(null, '', window.location.pathname + (params.toString() ? `?${params}` : '') + window.location.hash);
  await openCalendar();
  await openCalendarDialog();
  if (success && calendarAccounts.some(item => item.id === account)) {
    await chooseCalendarSelection(account, { suggestSingle: true });
  } else {
    const message = error === 'services_unavailable'
      ? 'Google-Kalender benötigt aktuelle Google Play-Dienste auf diesem Gerät.'
      : error === 'provider_error' ? 'Die Kalenderfreigabe wurde abgebrochen.'
        : 'Die Kalenderanmeldung konnte nicht abgeschlossen werden.';
    setCalendarConnectorStatus(success ? 'Konto verbunden. Jetzt Kalender auswählen.' : message,
      success ? 'success' : 'error');
  }
}
