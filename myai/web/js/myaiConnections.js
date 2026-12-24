// Einstellungen → Verbindungen (N1 e): which services MyAI can use, what for, and whether they are set up.
// This page only reads what the existing settings already know (mail, calendar, Drive backup, web search,
// Fachliteratur) and leads to the place where each is set up or removed. It holds no keys or sign-in logic.
import { secretField } from './myaiSecretField.js?v=20261223v52';

const DATA_SERVICES = '/api/myai/assistant/data-services';
const SOURCES = {
  mail: '/api/myai/mail/accounts',
  calendar: '/api/myai/calendar/connectors',
  drive: '/api/myai/assistant/backup/google',
  search: '/api/myai/assistant/search',
  literature: '/api/myai/assistant/search/literature',
};

const count = (number, one, many) => `${number} ${number === 1 ? one : many}`;
const list = value => (Array.isArray(value?.accounts) ? value.accounts : []);

// Each reader turns what a settings endpoint says into {state, text, items?}.
// state: ok (connected), none (not set up), off (set up, but switched off), error (needs attention).
export const READERS = {
  mail(data) {
    const accounts = list(data);
    if (!accounts.length) return {state: 'none', text: 'Nicht verbunden'};
    const items = accounts.map(account => account.read_reconnect
      ? {label: String(account.label || 'Postfach'), state: 'error', text: 'Bitte neu anmelden'}
      : {label: String(account.label || 'Postfach'), state: 'ok', text: 'Verbunden'});
    const broken = items.filter(item => item.state === 'error').length;
    return {state: broken ? 'error' : 'ok', items,
      text: broken ? count(broken, 'Postfach braucht eine neue Anmeldung', 'Postfächer brauchen eine neue Anmeldung')
        : count(items.length, 'Postfach verbunden', 'Postfächer verbunden')};
  },
  calendar(data) {
    const accounts = list(data).filter(account => account.enabled !== false);
    if (!accounts.length) return {state: 'none', text: 'Nicht verbunden'};
    const items = accounts.map(account => {
      const label = String(account.label || account.account_email || 'Kalender');
      return account.last_sync_error
        ? {label, state: 'error', text: 'Abgleich hat nicht geklappt'}
        : {label, state: 'ok', text: 'Verbunden'};
    });
    const broken = items.filter(item => item.state === 'error').length;
    return {state: broken ? 'error' : 'ok', items,
      text: broken ? count(broken, 'Kalender hat ein Problem', 'Kalender haben ein Problem')
        : count(items.length, 'Kalender verbunden', 'Kalender verbunden')};
  },
  drive(data) {
    if (data?.connected) return {state: 'ok', text: data.account_email ? `Verbunden (${data.account_email})` : 'Verbunden'};
    return {state: 'none', text: 'Nicht verbunden'};
  },
  search(data) {
    if (!data?.active) return {state: 'none', text: 'Nicht verbunden'};
    if (data.verification && data.verification.ok === false) return {state: 'error', text: 'Verbindung nicht bestätigt'};
    return data.web_enabled ? {state: 'ok', text: 'Verbunden'} : {state: 'off', text: 'Verbunden, Webzugriff ist aus'};
  },
  literature(data) {
    if (!data?.configured) return {state: 'none', text: 'Nicht verbunden'};
    if (data.verification && data.verification.ok === false) return {state: 'error', text: 'Verbindung nicht bestätigt'};
    return data.web_enabled ? {state: 'ok', text: 'Verbunden'} : {state: 'off', text: 'Verbunden, Webzugriff ist aus'};
  },
};

const UNKNOWN = {state: 'unknown', text: 'Gerade nicht abrufbar'};

// Also used by the catalog „Datenquellen“ (myaiDataSources.js) for the accesses that live in the normal settings.
export async function readSource(key, fetchImpl = (...args) => fetch(...args)) {
  try {
    const response = await fetchImpl(SOURCES[key], {cache: 'no-store', credentials: 'same-origin'});
    if (!response.ok) return UNKNOWN;
    return READERS[key](await response.json());
  } catch {
    return UNKNOWN;
  }
}

function showState(row, result) {
  const state = row.querySelector('[data-connection-state]');
  state.dataset.state = result.state;
  state.textContent = result.text;
  const accounts = row.querySelector('[data-connection-accounts]');
  if (accounts) {
    accounts.replaceChildren(...(result.items || []).map(item => {
      const line = document.createElement('li');
      line.dataset.state = item.state;
      const name = document.createElement('span');
      name.textContent = item.label;
      const status = document.createElement('span');
      status.textContent = item.text;
      line.append(name, status);
      return line;
    }));
    accounts.hidden = !(result.items || []).length;
  }
  const action = row.querySelector('[data-connection-action]');
  if (action) action.textContent = result.state === 'none' ? 'Verbinden' : 'Ändern';
  row.dataset.connectionState = result.state;
}

export function serviceSummary(service) {
  if (!service?.configured) return {state: 'none', text: 'Nicht verbunden'};
  if (service.verification?.ok === false) return {state: 'error', text: String(service.verification.message || 'Verbindung nicht bestätigt')};
  if (service.limit && !service.month?.limit) return {state: 'none', text: 'Monatsgrenze fehlt'};
  return service.web_enabled === false ? {state: 'off', text: 'Verbunden, Webzugriff aus'} : {state: 'ok', text: 'Verbunden'};
}

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function serviceRow(service, {fetchImpl, reload}) {
  const li = el('li', 'myai-connection');
  li.dataset.dataService = service.id;
  const info = el('div', 'myai-connection-text');
  info.append(el('strong', '', service.name || service.id));
  if (service.description) info.append(el('small', '', service.description));
  if (Array.isArray(service.used_by) && service.used_by.length) {
    info.append(el('small', '', `Genutzt von: ${service.used_by.join(', ')}`));
  }
  if (service.month) {
    const line = service.month.limit
      ? `Dieser Monat: ${service.month.spent} von ${service.month.limit}`
      : 'Noch keine Monatsgrenze festgelegt';
    info.append(el('small', '', line));
  }
  const summary = serviceSummary(service);
  const state = el('span', 'myai-connection-state', summary.text);
  state.dataset.connectionState = '';
  state.dataset.state = summary.state;
  state.setAttribute('role', 'status');
  const button = el('button', 'myai-connection-action', summary.state === 'none' ? 'Verbinden' : 'Ändern');
  button.type = 'button';
  const form = el('form', 'myai-connection-form');
  form.hidden = true;
  const inputs = {};
  const fields = Array.isArray(service.fields) && service.fields.length
    ? service.fields
    : [{name: 'api_key', label: 'Zugangsschlüssel', secret: true}];
  for (const field of fields) {
    const label = el('label', '', field.label);
    const input = el('input');
    if (field.secret) secretField(input);
    else { input.type = 'text'; input.autocomplete = 'off'; }
    input.placeholder = service.configured ? 'Neu eingeben zum Ändern' : '';
    label.append(input);
    form.append(label);
    inputs[field.name] = input;
  }
  let limitInput = null;
  if (service.limit) {
    const label = el('label', '', 'Monatsgrenze ($)');
    limitInput = el('input');
    limitInput.type = 'text';
    limitInput.inputMode = 'decimal';
    limitInput.value = service.month?.limit_value || '';
    limitInput.placeholder = 'z. B. 5';
    label.append(limitInput);
    form.append(label);
  }
  const note = el('small', 'myai-connection-note', '');
  note.setAttribute('role', 'status');
  const actions = el('div', 'myai-connection-form-actions');
  const save = el('button', 'btn-primary', 'Speichern und prüfen');
  save.type = 'submit';
  const cancel = el('button', 'btn-secondary', 'Schließen');
  cancel.type = 'button';
  actions.append(save, cancel);
  if (service.configured) {
    const test = el('button', 'btn-secondary', 'Prüfen');
    test.type = 'button';
    test.addEventListener('click', async () => {
      note.textContent = 'Wird geprüft …';
      try {
        const res = await fetchImpl(`${DATA_SERVICES}/${encodeURIComponent(service.id)}/test`, {method: 'POST', credentials: 'same-origin'});
        const body = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(body.detail || 'Prüfung hat nicht geklappt.');
        await reload();
      } catch (err) { note.textContent = err.message; }
    });
    const remove = el('button', 'btn-secondary', 'Entfernen');
    remove.type = 'button';
    remove.addEventListener('click', async () => {
      note.textContent = 'Wird entfernt …';
      try {
        const res = await fetchImpl(`${DATA_SERVICES}/${encodeURIComponent(service.id)}`, {method: 'DELETE', credentials: 'same-origin'});
        if (!res.ok) throw new Error('Entfernen hat nicht geklappt.');
        await reload();
      } catch (err) { note.textContent = err.message; }
    });
    actions.append(test, remove);
  }
  form.append(actions, note);
  button.addEventListener('click', () => { form.hidden = !form.hidden; });
  cancel.addEventListener('click', () => { form.hidden = true; });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const body = {};
    for (const field of fields) body[field.name] = inputs[field.name].value;
    const onlyLimit = service.configured && limitInput && fields.every(field => !body[field.name].trim());
    note.textContent = 'Wird gespeichert …';
    try {
      const url = onlyLimit
        ? `${DATA_SERVICES}/${encodeURIComponent(service.id)}/limit`
        : `${DATA_SERVICES}/${encodeURIComponent(service.id)}`;
      const payload = onlyLimit ? {grenze: limitInput.value} : (limitInput ? {...body, grenze: limitInput.value} : body);
      const res = await fetchImpl(url, {
        method: onlyLimit ? 'PUT' : 'POST',
        credentials: 'same-origin',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload),
      });
      const answer = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(answer.detail || 'Speichern hat nicht geklappt.');
      await reload();
    } catch (err) { note.textContent = err.message; }
  });
  li.append(info, state, button, form);
  return li;
}

// panel: the settings page; actions: where each „Verbinden“/„Ändern“ leads (the existing places).
export function initConnections(panel, actions, {fetchImpl = (...args) => fetch(...args), modal = document.querySelector('#settings-modal')} = {}) {
  if (!panel) return null;
  const rows = [...panel.querySelectorAll('[data-connection]')];
  const servicesCard = panel.querySelector?.('#myai-connections-services-card');
  const servicesList = panel.querySelector?.('#myai-connections-services');
  const last = {};
  let generation = 0;
  async function loadServices(current) {
    if (!servicesCard || !servicesList) return;
    try {
      const response = await fetchImpl(DATA_SERVICES, {cache: 'no-store', credentials: 'same-origin'});
      if (!response.ok || current !== generation) return;
      const entries = Object.values((await response.json()).services || {});
      servicesList.replaceChildren(...entries.map(service => serviceRow(service, {fetchImpl, reload: load})));
      servicesCard.classList.toggle('hidden', !entries.length);
    } catch {
      if (current === generation) servicesCard.classList.add('hidden');
    }
  }
  async function load() {
    const current = ++generation;
    panel.setAttribute('aria-busy', 'true');
    await Promise.all([
      ...rows.map(async row => {
        const key = row.dataset.connection;
        const result = await readSource(key, fetchImpl);
        if (current !== generation) return;
        last[key] = result;
        showState(row, result);
      }),
      loadServices(current),
    ]);
    if (current === generation) panel.removeAttribute('aria-busy');
  }
  for (const row of rows) {
    const key = row.dataset.connection;
    row.querySelector('[data-connection-action]').addEventListener('click', () => actions[key]?.(last[key]));
  }
  modal?.addEventListener('myai:settings-tab', event => {
    if (event.detail === 'connections') void load();
    else generation++;
  });
  return {load};
}
