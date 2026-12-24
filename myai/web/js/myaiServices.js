// Einstellungen → Verbindungen: the hand-picked services (Notion, Todoist …) and an own connection by address.
// Each row has one main button (connect or connect again); „⋯“ holds „Was darf MyAI?“ and „Trennen“.
import { secretField } from './myaiSecretField.js?v=20261223v52';

const API = '/api/myai/assistant/mcp';
const MODES = {
  read: 'Liest ohne Nachfrage',
  ask: 'Fragt jedes Mal',
  off: 'Aus',
};

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function button(text, className, handler) {
  const node = el('button', className, text);
  node.type = 'button';
  if (handler) node.addEventListener('click', handler);
  return node;
}

// What the row says about its connection, in everyday words.
export function serviceState(connection) {
  if (!connection) return {state: 'none', text: 'Nicht verbunden'};
  if (connection.state === 'reconnect') return {state: 'error', text: 'Bitte neu verbinden'};
  if (connection.resting) {
    return {state: 'off', text: connection.resting === 1 ? '1 Neuerung wartet auf dich' : `${connection.resting} Neuerungen warten auf dich`};
  }
  return {state: 'ok', text: 'Verbunden'};
}

// The sign-in page a service names: https, or this device for an own local connection.
export function safeSignInUrl(value) {
  try {
    const url = new URL(value);
    if (url.protocol === 'https:') return url.href;
    if (url.protocol === 'http:' && ['127.0.0.1', 'localhost'].includes(url.hostname)) return url.href;
  } catch {}
  return '';
}

export function initServices(panel, {
  fetchImpl = (...args) => fetch(...args),
  modal = document.querySelector('#settings-modal'),
  confirm = async () => true,
  toast = () => {},
  go = url => window.location.assign(url),
} = {}) {
  const list = panel?.querySelector('#myai-services-list');
  const ownList = panel?.querySelector('#myai-services-own');
  const ownForm = panel?.querySelector('#myai-services-own-form');
  const status = panel?.querySelector('#myai-services-status');
  if (!list || !ownList || !ownForm) return null;
  const open = new Set(); // connections whose „Was darf MyAI?“ is shown
  let android = false;

  let fading = 0;
  const say = (text, isError = false) => {
    status.textContent = text;
    status.dataset.state = isError ? 'error' : 'ok';
    clearTimeout(fading);
    if (!isError) fading = setTimeout(() => { status.textContent = ''; }, 5000);
  };

  async function call(path, method = 'GET', body) {
    const response = await fetchImpl(API + path, {
      method, credentials: 'same-origin', cache: 'no-store',
      ...(body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {}),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Das ging nicht.');
    return data;
  }

  async function start(path, body, note) {
    note.textContent = 'Wird verbunden …';
    try {
      const data = await call(path, 'POST', body);
      if (data.confirm_host) {
        // The sign-in runs somewhere else than the address the person typed: name it and ask.
        note.textContent = `Die Anmeldung läuft bei ${data.confirm_host}. Nur weiter, wenn du das kennst. `;
        note.append(button(`Bei ${data.confirm_host} anmelden`, 'myai-connection-action',
          () => void start(path, {...body, allow_host: data.confirm_host}, note)));
        return;
      }
      if (data.authorization_url) {
        const url = safeSignInUrl(data.authorization_url);
        if (!url) throw new Error('Die Anmeldeseite des Dienstes ist nicht sicher.');
        note.textContent = 'Die Anmeldeseite öffnet sich …';
        go(url);
        return;
      }
      note.textContent = '';
      say(`${data.connection.name} ist verbunden.`);
      await load();
    } catch (error) {
      note.textContent = error.message;
    }
  }

  function keyForm(service, path, note) {
    const form = el('form', 'myai-connection-form');
    form.hidden = true;
    const label = el('label', '', `Persönlicher Schlüssel von ${service.name}`);
    const input = el('input');
    secretField(input);
    input.required = true;
    label.append(input);
    form.append(label);
    if (service.key_page) {
      const link = el('a', 'myai-connection-help', `So bekommst du ihn bei ${service.name}`);
      link.href = service.key_page;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      form.append(link);
    }
    const actions = el('div', 'myai-connection-form-actions');
    const save = el('button', 'btn-primary', 'Verbinden');
    save.type = 'submit';
    actions.append(save, button('Abbrechen', 'btn-secondary', () => { form.hidden = true; }));
    form.append(actions);
    form.addEventListener('submit', event => {
      event.preventDefault();
      const key = input.value.trim();
      input.value = '';
      void start(path, path === '/connect' ? {service: service.id, key} : {key}, note);
    });
    return {form, show() { form.hidden = false; input.focus(); }};
  }

  // A switch like under Automationen: the box, then in words what is in force.
  function toggle(label, on, state, change) {
    const node = el('label', 'myai-auto-switch');
    const input = el('input');
    input.type = 'checkbox';
    input.setAttribute('role', 'switch');
    input.setAttribute('aria-label', label);
    input.checked = on;
    input.addEventListener('change', () => change(input.checked));
    node.append(input, el('span', 'myai-auto-state', state));
    return node;
  }

  async function save(connection, note, path, method, body) {
    try {
      await call(`/${connection.id}${path}`, method, {revision: connection.revision, ...body});
      await load();
      say('Gespeichert.');
    } catch (error) {
      note.textContent = error.message;
      await load();
    }
  }

  function toolRow(connection, tool, note) {
    const li = el('li', 'myai-tool');
    const info = el('div', 'myai-tool-text');
    info.append(el('strong', '', tool.title));
    const more = el('details', 'myai-tool-more');
    more.append(el('summary', '', 'Details'), el('p', '', `Beim Dienst: ${tool.name}`));
    if (tool.description) more.append(el('p', '', tool.description));
    info.append(...changeLines(tool), more);
    li.append(info);
    const set = (path, method, body) => save(connection, note, path, method, {tool: tool.name, ...body});
    if (tool.mode === 'new') {
      li.append(el('span', 'myai-tool-resting', 'Neu oder geändert – ruht'),
        button('Erlauben', 'myai-connection-action', () => set('/agree', 'POST', {})));
      return li;
    }
    const on = tool.mode !== 'off';
    // „auto“ is the rule itself: reading tools read, the others ask.
    li.append(toggle(`MyAI darf: ${tool.title}`, on, MODES[tool.mode],
      checked => void set('/tools', 'PUT', {mode: checked ? 'auto' : 'off'})));
    if (tool.reads && on) {
      const ask = tool.mode === 'ask';
      more.append(button(ask ? 'Ohne Nachfrage lesen' : 'Hier immer fragen', 'myai-connection-action',
        () => void set('/tools', 'PUT', {mode: ask ? 'auto' : 'ask'})));
    }
    return li;
  }

  function changeLines(tool) {
    const change = tool.change;
    if (!change) return [];
    const lines = [];
    if (change.before === null) lines.push('Neu dazugekommen.');
    if (change.before) lines.push(`Vorher: ${change.before}`, `Jetzt: ${tool.description}`);
    if (change.added.length) lines.push(`Neue Angaben: ${change.added.join(', ')}`);
    if (change.removed.length) lines.push(`Weggefallen: ${change.removed.join(', ')}`);
    if (change.other) lines.push('Der Dienst hat Einzelheiten dazu geändert.');
    return lines.map(line => el('p', 'myai-tool-change', line));
  }

  function rights(connection, note) {
    const box = el('div', 'myai-connection-rights');
    const own = !connection.service;
    box.append(el('p', 'myai-connection-note', own && connection.unasked !== true
      ? 'MyAI fragt im Chat, bevor es bei diesem Dienst etwas tut.'
      : 'Lesen geht meist ohne Nachfrage. Vor dem Ändern oder Senden fragt MyAI im Chat.'));
    if (typeof connection.unasked === 'boolean') {
      const line = el('div', 'myai-tool');
      line.append(el('strong', 'myai-tool-text', 'Lesen ohne Nachfrage'),
        toggle('Lesen ohne Nachfrage', connection.unasked, connection.unasked ? 'An' : 'Aus',
          on => void save(connection, note, '/reading', 'PUT', {on})));
      box.append(line);
    }
    const tools = el('ul', 'myai-tools');
    tools.append(...connection.tools.map(tool => toolRow(connection, tool, note)));
    box.append(connection.tools.length ? tools : el('p', 'myai-connection-note', 'Der Dienst bietet nichts an.'));
    if (own) {
      const address = el('details', 'myai-tool-more');
      address.append(el('summary', '', 'Adresse anzeigen'), el('p', '', connection.endpoint));
      box.append(address);
    }
    return box;
  }

  async function disconnect(connection) {
    if (!await confirm(`${connection.name} trennen? MyAI vergisst die Anmeldung.`, {confirmText: 'Trennen', danger: true})) return;
    try {
      await call(`/${connection.id}`, 'DELETE');
      open.delete(connection.id);
      say(`${connection.name} ist getrennt.`);
    } catch (error) {
      say(error.message, true);
    }
    await load();
  }

  async function showRights(connection) {
    if (open.has(connection.id)) {
      open.delete(connection.id);
      await load();
      return;
    }
    open.add(connection.id);
    try {
      await call(`/${connection.id}`); // the service's tools as they are now
    } catch (error) {
      say(error.message, true);
    }
    await load();
  }

  function row(service, connection) {
    const li = el('li', 'myai-connection myai-service');
    li.dataset.service = service ? service.id : connection.id;
    const info = el('div', 'myai-connection-text');
    info.append(el('strong', '', service ? service.name : connection.name),
      el('small', '', service ? service.about : 'Eigene Verbindung.'));
    const {state, text} = serviceState(connection);
    const stateNode = el('span', 'myai-connection-state', text);
    stateNode.dataset.state = state;
    stateNode.setAttribute('role', 'status');
    const note = el('small', 'myai-connection-note');
    note.setAttribute('role', 'status');
    const path = connection ? `/${connection.id}/reconnect` : '/connect';
    const keyed = service?.sign_in.includes('key');
    const keys = keyed ? keyForm(service, path, note) : null;
    const viaBrowser = !service || service.sign_in.includes('oauth');
    const connect = () => {
      if (keys && (android || !viaBrowser || connection?.sign_in === 'key')) keys.show();
      else void start(path, service ? {service: service.id} : {}, note);
    };
    const main = el('div', 'myai-connection-main');
    if (!connection && service && !service.here) {
      main.append(el('small', 'myai-connection-note', 'Am PC verbinden'));
    } else if (!connection || connection.state === 'reconnect') {
      main.append(button(connection ? 'Neu verbinden' : 'Verbinden', 'myai-connection-action myai-connection-primary', connect));
    }
    const menu = el('details', 'myai-connection-menu');
    const summary = el('summary', 'myai-connection-action', '⋯');
    summary.setAttribute('aria-label', `Mehr zu ${service ? service.name : connection.name}`);
    const items = el('div', 'myai-connection-menu-items');
    const item = (label, handler) => items.append(button(label, 'myai-connection-menu-item', () => {
      menu.open = false;
      handler();
    }));
    if (connection) {
      item('Was darf MyAI?', () => void showRights(connection));
      if (connection.state === 'ok') item('Neu verbinden', connect);
      item('Trennen', () => void disconnect(connection));
    } else if (keys && viaBrowser && service.here && !android) {
      item('Mit persönlichem Schlüssel verbinden', () => keys.show());
    }
    menu.append(summary, items);
    if (items.childElementCount) main.append(menu);
    li.append(info, stateNode, main, note);
    if (keys) li.append(keys.form);
    if (connection && open.has(connection.id)) li.append(rights(connection, note));
    return li;
  }

  let generation = 0;
  async function load() {
    const current = ++generation;
    let data;
    try {
      data = await call('');
    } catch (error) {
      if (current === generation) say(error.message, true);
      return;
    }
    if (current !== generation) return;
    android = data.android;
    list.replaceChildren(...data.services.map(service => row(service, service.connection)));
    ownList.replaceChildren(...data.own.map(connection => row(null, connection)));
    ownList.hidden = !data.own.length;
  }

  ownForm.addEventListener('submit', event => {
    event.preventDefault();
    const fields = ownForm.elements;
    const body = {name: fields.name.value.trim(), endpoint: fields.endpoint.value.trim(), key: fields.key.value.trim()};
    fields.key.value = '';
    const note = ownForm.querySelector('[data-own-note]');
    void start('/connect', body, note).then(() => {
      if (!note.textContent) ownForm.reset();
    });
  });
  modal?.addEventListener('myai:settings-tab', event => {
    if (event.detail === 'connections') void load();
    else generation++;
  });
  return {load};
}

// After the service's sign-in page: say how it went and show the page again.
export function handleServiceReturn(openSettings, toast, location = window.location, history = window.history) {
  const params = new URLSearchParams(location.search);
  const connected = params.has('service_connected');
  if (!connected && !params.has('service_error')) return false;
  params.delete('service_connected');
  params.delete('service_error');
  history.replaceState(null, '', location.pathname + (params.size ? `?${params}` : '') + location.hash);
  openSettings('connections');
  toast(connected ? 'Verbunden.' : 'Die Anmeldung hat nicht geklappt. Versuche es noch einmal.');
  return true;
}
